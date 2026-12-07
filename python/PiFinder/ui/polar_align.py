#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
Polar Alignment UI

Guides the user through capturing two or three plate solves while an
equatorial platform is rotated around its polar axis, then shows the
required correction as a live target. During capture, keep the telescope
fixed relative to the platform and rotate only the platform. During
adjustment, use only the platform's altitude and azimuth adjusters until
the displayed push-to offsets reach zero.

With mount control on and an equatorial goto mount connected when the user
leaves the intro, the wizard runs in mount mode: the mount turns its RA
axis between the captures (the rotate_ra command), and the wizard captures
the three points by itself after the first one. The wizard chooses the mode
at the start of a measurement, and the direction and the step one time,
for both rotations. Each turn ends at the plan: the turn to point n + 1
ends n steps from point 1 (_rest_of_turn). With the tracking setting off,
the mount process turns
tracking on for the rotations. The wizard ends that tracking (the
end_rotation_tracking command) after the last capture, at a cancel and
when it leaves the screen.
"""

import math
import time
from datetime import timedelta
from enum import Enum
from typing import Any, List, Optional, Tuple, TYPE_CHECKING

from PiFinder.i18n import N_
from PiFinder import calc_utils
from PiFinder.mount_client.settings import MIN_ALT_OFF, MountSettings
from PiFinder.mount_client.control import (
    RA_ROTATION_MIN_ALT_DEG,
    counterweight_up,
    local_sidereal_deg,
    plan_ra_rotation,
    plan_start_position,
)
from PiFinder.polar_alignment import (
    correction_target,
    fit_error_arcmin,
    get_platform_adjustments,
    step_sweeps,
)
from PiFinder.types.mount import ROTATION_DONE, ROTATION_TURNING, MountStatus
from PiFinder.ui.base import UIModule
from PiFinder.ui.marking_menus import MarkingMenu, MarkingMenuOption
from PiFinder.ui.mount_page import is_connected
from PiFinder.ui.ui_utils import draw_pointing_instructions

if TYPE_CHECKING:

    def _(a) -> Any:
        return a


MAX_POINTS = 3
# A camera solve older than this is considered stale for capture/guidance
SOLVE_FRESH_SECS = 5.0
# An older solve is not used for a capture. The system clock can also have
# changed since the solve.
SOLVE_MAX_AGE_SECS = 60.0
# The minimum sweep between two neighbour points. A capture closer to the
# point before it is dropped, and the user must rotate more. A platform
# turns about 15° in total, so 3 points on a platform need a smaller step
# than the mount turns.
MIN_STEP_MOUNT_DEG = 10.0
MIN_STEP_PLATFORM_DEG = 5.0
# The aim of point 1: the distance of the camera from the celestial pole,
# in degrees. In mount mode the best aim is 7° to 10° from the polar axis.
# A platform also works nearer the pole, but not on it.
AIM_POLE_MOUNT_DEG = (6.0, 12.0)
AIM_POLE_PLATFORM_DEG = (2.0, 12.0)
# The mount phases of a goto. The wizard does not capture while the mount
# moves to a target.
MOUNT_GOTO_PHASES = ("MOUNT_TARGET_ACQUISITION_MOVE", "MOUNT_TARGET_ACQUISITION_REFINE")
# The fit rating: "ok" below FIT_OK_ARCMIN of estimated axis error
# (fit_error_arcmin), "mid" below FIT_MID_ARCMIN, else "bad".
FIT_OK_ARCMIN = 15.0
FIT_MID_ARCMIN = 30.0
# Mount mode: the RA rotation between two captures. The wizard uses a
# smaller angle when the limits of the mount need that, but not less than
# the minimum. The minimum is 1° more than MIN_STEP_MOUNT_DEG: tracking
# turns the RA axis a little between two captures, and the sweep of the fit
# includes that turn.
MOUNT_ROTATION_DEG = 30.0
MOUNT_ROTATION_MIN_DEG = MIN_STEP_MOUNT_DEG + 1.0
# Mount mode: a rest of a turn below this angle is no turn. The mount is
# at the end of the plan for the next point.
MOUNT_REST_MIN_DEG = 1.0
# Mount mode: the capture waits this long after the mount reports that it
# is still, for a sharp frame.
MOUNT_SETTLE_SECS = 2.0
# Mount mode: the mount process answers a rotate_ra command with a status
# that has its id. It sends a status at least every 2 s and at once on a
# change, so without that status after this time the command is lost or
# the mount process hangs.
MOUNT_ANSWER_SECS = 5.0


def wrap180(angle: float) -> float:
    """Wrap angle in degrees to (-180, +180]."""
    return (angle + 180.0) % 360.0 - 180.0


class PAState(Enum):
    """Polar alignment wizard states"""

    INTRO = "intro"  # Explain the procedure
    AIM = "aim"  # Waiting for user to confirm a capture
    WAIT_SOLVE = "wait_solve"  # Waiting for a fresh camera solve
    ROTATE = "rotate"  # Mount mode: the mount turns its RA axis
    ADJUST = "adjust"  # Live target display for the alt/az knobs
    STATS = "stats"  # Read-only detail view of the last result


class UIPolarAlign(UIModule):
    """
    Polar alignment wizard for equatorial platforms.

    Steps:
    1. Aim away from the celestial pole and capture a fresh plate solve
       with SQUARE.
    2. Rotate the equatorial platform by at least about 10 degrees,
       keeping the telescope fixed on the mount, then capture point 2.
    3. Optionally rotate farther and capture point 3, or press 0 after
       point 2 to solve with two points.
    4. Adjust the platform's altitude and azimuth knobs until the live
       push-to arrows read 0,0. Do not use the telescope's normal
       pointing controls during this phase.
    """

    __title__ = N_("POLAR ALIGN")
    __help_name__ = "polar_align"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.state = PAState.INTRO
        self.solves: List[Tuple[float, float, float, float]] = []
        self.capture_request_time = 0.0
        self.result: Optional[dict] = None
        self.target_altaz: Optional[Tuple[float, float]] = None
        # State to return to when leaving the STATS detail view.
        self._stats_return = PAState.ADJUST
        # RA/Dec-only axis fit, ignoring camera roll (e.g. after a camera
        # flop). A session-level preference toggled from the marking menu;
        # only affects three-point solves.
        self.ignore_roll = False
        # Mount mode (True) or platform mode (False) of this measurement,
        # chosen when the wizard leaves the intro (_start). None on the
        # intro.
        self._use_mount: Optional[bool] = None
        # The correction target as a sky position, and the mount RA at
        # each capture (None without a mount). See _target_altaz_at.
        self.target_radec: Optional[Tuple[float, float]] = None
        self._mount_ras: List[Optional[float]] = []
        # Mount mode: the hour angle of the mount at each capture (None
        # without a mount position, the time or a located site).
        self._mount_has: List[Optional[float]] = []
        # Mount mode: the signed angle of each rotation (positive is
        # east), chosen one time for the sequence.
        self._rotation_step: Optional[float] = None
        # Mount mode: the id of the last rotate_ra command, and whether the
        # mount still must do that rotation before the next capture.
        self._rotation_id = 0
        self._rotation_pending = False
        # Mount mode: the time.monotonic() of the last rotate_ra command.
        self._rotation_sent = 0.0
        # Mount mode: True from a rotate_ra command until the wizard sends
        # end_rotation_tracking.
        self._mount_turned = False

        # Marking menu (long-press square): advanced actions. The roll
        # option's label tracks the current state (see _update_roll_label).
        self.marking_menu = MarkingMenu(
            # TRANSLATORS: Quick Menu label, at most 8 characters (a Chinese character counts as two)
            left=MarkingMenuOption(label=_("REDO PT"), callback=self.mm_redo_point),
            down=MarkingMenuOption(callback=self.mm_toggle_roll),
            # TRANSLATORS: Quick Menu label, at most 8 characters (a Chinese character counts as two)
            right=MarkingMenuOption(label=_("STATS"), callback=self.mm_stats),
        )
        self._update_roll_label()

    def active(self):
        self.update(force=True)

    def inactive(self):
        self._end_rotation_tracking()

    def _end_rotation_tracking(self) -> None:
        """Mount mode: the wizard needs no more tracking for its rotations.
        The mount gets the tracking setting again."""
        queue = self.command_queues.get("mountcontrol")
        if self._mount_turned and queue is not None:
            queue.put({"type": "end_rotation_tracking"})
        self._mount_turned = False

    def _reset(self):
        self._end_rotation_tracking()
        self.state = PAState.INTRO
        self._use_mount = None
        self.solves = []
        self._mount_ras = []
        self._mount_has = []
        self.result = None
        self.target_altaz = None
        self.target_radec = None
        self._rotation_step = None
        self._rotation_pending = False

    def _drop_last_point(self) -> None:
        self.solves.pop()
        self._mount_ras.pop()
        self._mount_has.pop()

    def _solve_datetime(self, timestamp: float):
        """UTC datetime of a time.time()-based solve timestamp."""
        dt = self.snapshot.datetime()
        if dt is None:
            return None
        age = time.time() - timestamp
        # Guard against a single-frame wall-clock step between solve and render.
        if not 0 <= age <= SOLVE_MAX_AGE_SECS:
            age = 0.0
        return dt - timedelta(seconds=age)

    def _solve_mono(self, timestamp: float) -> Optional[float]:
        """The time.monotonic() of a time.time()-based solve timestamp. None
        when the solve is too old, or when the system clock changed after it.
        The next solve then has a correct time."""
        age = time.time() - timestamp
        if not 0 <= age <= SOLVE_MAX_AGE_SECS:
            return None
        return time.monotonic() - age

    def _mono_datetime(self, mono_timestamp: float):
        """UTC datetime of a time.monotonic()-based captured solve timestamp."""
        dt = self.snapshot.datetime()
        if dt is None:
            return None
        return dt - timedelta(seconds=time.monotonic() - mono_timestamp)

    def _camera_solve(self):
        """
        Latest camera plate-solve as (Pointing, solve_time), or
        (None, None) if no solve is available.

        ``pointing.camera.solve`` is the camera-axis RA/Dec/Roll from the
        last plate-solve and is never touched by the IMU, so it is the
        right source for polar alignment regardless of mount motion.
        ``last_solve_success`` is its time.time() epoch.
        """
        solution = self.snapshot.solution()
        if not solution or not solution.has_pointing():
            return None, None
        cam = solution.pointing.camera.solve
        solve_time = solution.last_solve_success
        if cam is None or solve_time is None or cam.RA is None:
            return None, None
        return cam, solve_time

    def _cam_solve_age(self) -> Optional[float]:
        _cam, solve_time = self._camera_solve()
        if solve_time is None:
            return None
        return max(0.0, time.time() - solve_time)

    def _try_capture(self):
        """
        In WAIT_SOLVE: capture the first camera solve that completed
        after the user pressed square.
        """
        cam, solve_time = self._camera_solve()
        if cam is None or solve_time is None:
            return
        solve_mono = self._solve_mono(solve_time)
        if solve_mono is not None and solve_mono > self.capture_request_time:
            self.solves.append((cam.RA, cam.Dec, cam.Roll, solve_mono))
            self._mount_ras.append(self._mount_ra())
            self._mount_has.append(self._mount_hour_angle())
            if self._last_step_too_small():
                # The point is too near the point before it.
                self._drop_last_point()
                self._rotation_pending = self._mount_mode()
                self.message(_("Rotate more"), 2)
                self.state = PAState.AIM
            elif len(self.solves) >= MAX_POINTS:
                self._compute()
            elif self._mount_mode():
                self._rotate_mount()
            else:
                self.state = PAState.AIM

    def _min_step_deg(self) -> float:
        """The minimum sweep between two neighbour points in the mode of
        this measurement."""
        return MIN_STEP_MOUNT_DEG if self._mount_mode() else MIN_STEP_PLATFORM_DEG

    def _last_step_too_small(self) -> bool:
        """True when the last point is less than _min_step_deg from the
        point before it."""
        if len(self.solves) < 2:
            return False
        return step_sweeps(self.solves[-2:])[0] < self._min_step_deg()

    def _connected_mount(self) -> Optional[MountStatus]:
        """The status of the connected mount, or None when mount control
        is off or no mount is connected."""
        if not self.config_object.get_option("mount_control", False):
            return None
        if self.command_queues.get("mountcontrol") is None:
            return None
        status = self.snapshot.mount_status()
        return status if is_connected(status) else None

    def _mount_available(self) -> bool:
        """Mount control is on and a mount is connected that is not
        alt-az. An alt-az mount cannot turn about the polar axis."""
        status = self._connected_mount()
        return status is not None and not status.altaz

    def _mount_mode(self) -> bool:
        """True when this measurement runs in mount mode."""
        return bool(self._use_mount)

    def _mount_lost(self) -> bool:
        """Mount mode, and the mount is not connected now."""
        return self._mount_mode() and self._connected_mount() is None

    def _start(self) -> None:
        """Leave the intro. The mode of the measurement is set here and
        stays until the next intro: a mount that connects later does not
        change it."""
        status = self._connected_mount()
        if status is not None and status.altaz:
            self.message(_("Alt-az mount: turn by hand"), 3)
        self._use_mount = self._mount_available()
        self.state = PAState.AIM

    def _mount_ra(self) -> Optional[float]:
        """The RA that the mount reports in mount mode, or None."""
        if not self._mount_mode():
            return None
        status = self._connected_mount()
        return None if status is None else status.ra_deg

    def _mount_hour_angle(self) -> Optional[float]:
        """Mount mode: the hour angle of the mount position in degrees, or
        None without a mount position, the time or a located site."""
        status = self._connected_mount() if self._mount_mode() else None
        dt = self.snapshot.datetime()
        if (
            status is None
            or status.ra_deg is None
            or dt is None
            or not self.snapshot.altaz_ready()
        ):
            return None
        lst = local_sidereal_deg(dt, self.snapshot.location().lon)
        return wrap180(lst - status.ra_deg)

    def _turned_since(self, index: int) -> Optional[float]:
        """Mount mode: the angle in degrees that the RA axis turned since
        the capture `index`, positive in the direction of the plan. The
        hour angle gives it, so tracking counts too: tracking also turns
        the axis, and the fit sees that turn. None without a plan or
        without an hour angle."""
        if self._rotation_step is None or not self._mount_has:
            return None
        start = self._mount_has[index]
        now = self._mount_hour_angle()
        if start is None or now is None:
            return None
        # A turn to the east lowers the hour angle.
        east = -wrap180(now - start)
        return east if self._rotation_step > 0 else -east

    def _rest_of_turn(self) -> Optional[float]:
        """Mount mode: the angle in degrees of the turn to the next point.
        All turns together stay inside the plan: the turn to point n + 1
        ends n steps from point 1. A turn is at most one step. A turn that
        did not finish thus gets only its rest, and a turn past the plan
        (a late stop) makes the next turn smaller. Zero or less when the
        mount is at the end of the plan or past it. None as
        _turned_since."""
        turned = self._turned_since(0)
        if turned is None or self._rotation_step is None:
            return None
        step = abs(self._rotation_step)
        return min(step, len(self.solves) * step - turned)

    def _pending_options(self) -> Optional[Tuple[bool, bool]]:
        """Mount mode, after a turn that did not finish: (capture, turn).
        capture is True when the mount is MOUNT_ROTATION_MIN_DEG or more
        from the last point, so that a capture here is far enough. turn is
        True when the rest of the turn is MOUNT_REST_MIN_DEG or more. None
        without the hour angle."""
        rest = self._rest_of_turn()
        since = self._turned_since(-1)
        if rest is None or since is None:
            return None
        return since >= MOUNT_ROTATION_MIN_DEG, rest >= MOUNT_REST_MIN_DEG

    def _pole_distance(self) -> Optional[float]:
        """The distance in degrees of a fresh camera solve from the
        celestial pole of the site (the north pole without a location), or
        None without a fresh solve. The polar axis of the mount is near
        that pole."""
        cam, solve_time = self._camera_solve()
        if cam is None or solve_time is None or cam.Dec is None:
            return None
        if time.time() - solve_time >= SOLVE_FRESH_SECS:
            return None
        location = self.snapshot.location()
        south = location is not None and location.lock and location.lat < 0
        return 90.0 + cam.Dec if south else 90.0 - cam.Dec

    def _aim_band(self) -> Tuple[float, float]:
        """The good pole distances of point 1 in this mode."""
        return AIM_POLE_MOUNT_DEG if self._mount_mode() else AIM_POLE_PLATFORM_DEG

    def _mount_moves(self) -> bool:
        """Mount mode: True while the mount does a goto."""
        status = self._connected_mount() if self._mount_mode() else None
        return status is not None and status.phase in MOUNT_GOTO_PHASES

    def _aim_lines(self) -> List[Tuple[str, int]]:
        """The guidance of point 1, as (text, fill) lines: what to aim at,
        and the pole distance of the live solve."""
        if self._mount_moves():
            return [(_("The mount moves."), 192), (_("Wait for it."), 192)]
        low, high = self._aim_band()
        distance = self._pole_distance()
        # TRANSLATORS: {low} and {high} are pole distances in degrees
        aim = _("Aim {low}-{high}° from").format(low=f"{low:.0f}", high=f"{high:.0f}")
        lines = [(aim, 192), (_("the pole."), 192)]
        if distance is None:
            return lines
        angle = f"{distance:.0f}"
        if distance > high:
            lines = [(_("Aim nearer the"), 192), (_("pole."), 192)]
            # TRANSLATORS: {angle} is the distance from the pole in degrees
            readout = _("Pole {angle}° far").format(angle=angle)
        elif distance < low:
            lines = [(_("Aim farther from"), 192), (_("the pole."), 192)]
            # TRANSLATORS: {angle} is the distance from the pole in degrees
            readout = _("Pole {angle}° near").format(angle=angle)
        else:
            # TRANSLATORS: {angle} is the distance from the pole in degrees
            readout = _("Pole {angle}° OK").format(angle=angle)
        return lines + [(readout, 255)]

    def _plan_rotation(self) -> bool:
        """Choose the direction and the angle of the remaining rotations
        one time. Show a message and return False if the mount cannot do
        them inside its limits."""
        status = self._connected_mount()
        location = self.snapshot.location()
        dt = self.snapshot.datetime()
        if (
            status is None
            or status.ra_deg is None
            or status.dec_deg is None
            or dt is None
            or not self.snapshot.altaz_ready()
        ):
            self.message(_("Wait for GPS lock"), 2)
            return False
        hour_angle = wrap180(local_sidereal_deg(dt, location.lon) - status.ra_deg)

        def plan(min_alt: float) -> Optional[float]:
            assert status is not None and status.dec_deg is not None
            return plan_ra_rotation(
                hour_angle,
                status.dec_deg,
                location.lat,
                MOUNT_ROTATION_DEG,
                MAX_POINTS - max(1, len(self.solves)),
                MOUNT_ROTATION_MIN_DEG,
                min_alt,
                status.pier_side,
            )

        self._rotation_step = plan(self._rotation_min_alt())
        if self._rotation_step is None:
            # Each text tells the user what to do. The GoTo start (key 5)
            # puts a German equatorial mount on the side with the
            # counterweight down, with room for the turns.
            if counterweight_up(hour_angle, status.pier_side):
                self.message(_("Flip sides: press 5"), 3)
            elif plan(-90.0) is not None:
                # Only the altitude limit stops the turns.
                self.message(_("Too low: aim higher"), 3)
            else:
                self.message(_("No room to turn: press 5"), 3)
            return False
        return True

    def _rotation_min_alt(self) -> float:
        """The lowest altitude at the ends of a rotation: the rotation
        limit of the mount process, or the altitude limit of the mount
        settings when that is higher."""
        min_alt = MountSettings.from_config(self.config_object).min_alt
        if min_alt == MIN_ALT_OFF:
            return RA_ROTATION_MIN_ALT_DEG
        return max(RA_ROTATION_MIN_ALT_DEG, float(min_alt))

    def _rotate_mount(self) -> None:
        if self._mount_lost():
            self.message(_("Mount lost"), 2)
            self._rotation_pending = True
            self.state = PAState.AIM
            return
        if self._rotation_step is None and not self._plan_rotation():
            self.state = PAState.AIM
            return
        rest = self._rest_of_turn()
        if rest is None:
            self.message(_("Wait for GPS lock"), 2)
            self._rotation_pending = True
            self.state = PAState.AIM
            return
        if rest < MOUNT_REST_MIN_DEG:
            # The mount is at the end of the plan for the next point.
            self._rotation_pending = True
            self.state = PAState.AIM
            return
        assert self._rotation_step is not None
        self._rotation_id = time.time_ns() // 1_000_000
        self.command_queues["mountcontrol"].put(
            {
                "type": "rotate_ra",
                "angle_deg": math.copysign(rest, self._rotation_step),
                "id": self._rotation_id,
            }
        )
        self._rotation_pending = True
        self._mount_turned = True
        self._rotation_sent = time.monotonic()
        self.state = PAState.ROTATE

    def _check_rotation(self) -> None:
        """In ROTATE: capture the next point when the mount reports that
        the rotation is done and the mount is still. After any other end
        the wizard waits in AIM, and SQUARE turns the rest of the turn
        (_capture_or_turn). The mount process shows the cause. When the mount is lost, or without
        an answer after MOUNT_ANSWER_SECS, the wizard sends a stop and waits
        in AIM. The mount process then drops a rotate_ra command that waits
        in its queue before the stop, and stops a rotation that runs. So
        the mount does not turn when the mount process comes back."""
        status = self._connected_mount()
        if status is None:
            self._stop_rotation()
            self.message(_("Mount lost"), 2)
            self.state = PAState.AIM
            return
        if status.rotation_id != self._rotation_id:
            if time.monotonic() - self._rotation_sent > MOUNT_ANSWER_SECS:
                self._stop_rotation()
                self.message(_("Mount did not answer"), 2)
                self.state = PAState.AIM
            return
        if status.rotation == ROTATION_TURNING:
            return
        if status.rotation != ROTATION_DONE:
            self.state = PAState.AIM
            return
        self._rotation_pending = False
        # The frame must start after the mount is still.
        self.capture_request_time = time.monotonic() + MOUNT_SETTLE_SECS
        self.state = PAState.WAIT_SOLVE

    def _stop_rotation(self) -> None:
        """Send a stop to the mount process."""
        queue = self.command_queues.get("mountcontrol")
        if queue is not None:
            queue.put({"type": "stop_movement"})

    def _gps_ready(self) -> bool:
        """True when location/time are available to compute a result."""
        if not self.snapshot.altaz_ready():
            return False
        return self._mono_datetime(self.solves[-1][3]) is not None

    def _recompute(self) -> bool:
        """
        Run the polar alignment calculation on the captured solves and build
        the target for the adjustment phase. Sets self.result,
        self.target_altaz and self.target_radec and returns True on success;
        returns False (leaving them unchanged) if GPS isn't ready or the
        rotation is too small to determine an axis. Silent and
        non-destructive: it does not message, change state, or mutate
        self.solves -- callers decide what to do on each failure.
        """
        if not self._gps_ready():
            return False
        location = self.snapshot.location()
        dt_last = self._mono_datetime(self.solves[-1][3])

        calc_utils.sf_utils.set_location(location.lat, location.lon, location.altitude)
        lst_deg = calc_utils.sf_utils.get_lst_hrs(dt_last) * 15.0  # 15 = 360°/24h
        t_last = calc_utils.sf_utils.ts.from_datetime(dt_last)
        jyear = 2000.0 + (t_last.tt - 2451545.0) / 365.25

        dAlt, dAz, sweep, axis_ra, axis_dec, fit_quality = get_platform_adjustments(
            self.solves,
            location.lat,
            lst_deg,
            ignore_roll=self.ignore_roll,
            observation_jyear=jyear,
            min_step_deg=self._min_step_deg(),
        )

        if math.isnan(axis_ra):
            return False

        ra_target, dec_target, _roll_target = correction_target(
            axis_ra,
            axis_dec,
            self.solves[-1][:3],
            location.lat,
            lst_deg,
            observation_jyear=jyear,
        )

        # The correction target as a fixed ground direction at the epoch
        # of the last solve. During adjustment the user moves the boresight
        # to this target with the platform's altitude/azimuth adjusters,
        # not with the telescope's normal pointing controls.
        alt_t, az_t = calc_utils.sf_utils.radec_to_altaz(
            ra_target, dec_target, dt_last, atmos=False
        )
        self.target_altaz = (alt_t, az_t)
        self.target_radec = (ra_target, dec_target)
        self.result = {
            "dAlt": dAlt,
            "dAz": dAz,
            "sweep": sweep,
            "axis_ra": axis_ra,
            "axis_dec": axis_dec,
            "fit_quality": fit_quality,
            "n_points": len(self.solves),
            "ignore_roll": self.ignore_roll,
        }
        return True

    def _compute(self):
        """
        Capture-flow compute: on success move to the live adjustment display;
        if the rotation is too small, drop the last point so the user can
        rotate further and capture it again.
        """
        if self._recompute():
            # The captures are done. The correction view does not need
            # tracking: it follows the RA that the mount reports.
            self._end_rotation_tracking()
            self.state = PAState.ADJUST
        elif not self._gps_ready():
            self.message(_("Wait for GPS lock"), 2)
            self.state = PAState.AIM
        else:
            # Enough GPS, but too little rotation to determine an axis: drop
            # the last point so the user can rotate further and recapture.
            self._drop_last_point()
            self.message(_("Rotate more"), 2)
            self.state = PAState.AIM

    def _target_altaz_at(self, dt_solve) -> Tuple[float, float]:
        """The correction target in the ground frame at the time of a
        solve.

        Without a mount the boresight is fixed to the ground until the
        user turns the adjusters, so the target is fixed too. With a mount
        the RA axis can turn after the last capture: the mount tracks, or
        the user moves it in RA. That turns the boresight about the axis of
        the mount. The adjusters put that axis on the pole, so the target
        turns by the same angle about the pole. The change of the RA that
        the mount reports gives this angle: zero while the mount tracks,
        the sidereal rate while it stands still. The target is thus the
        sky position of the target plus that change, seen at the time of
        the solve.
        """
        assert self.target_altaz is not None
        mount_ra = self._mount_ra()
        capture_ra = self._mount_ras[-1] if self._mount_ras else None
        if self.target_radec is None or mount_ra is None or capture_ra is None:
            return self.target_altaz
        ra_target, dec_target = self.target_radec
        alt_t, az_t = calc_utils.sf_utils.radec_to_altaz(
            (ra_target + mount_ra - capture_ra) % 360.0,
            dec_target,
            dt_solve,
            atmos=False,
        )
        return alt_t, az_t

    def _current_offset(self) -> Optional[Tuple[float, float, float]]:
        """
        Live (point_az, point_alt, solve_age): how far to move the
        boresight with the platform adjusters to reach the correction
        target, in ground-frame degrees (push-to convention:
        target - current). (0, 0) means the platform axis is aligned.
        """
        if self.target_altaz is None:
            return None
        cam, solve_time = self._camera_solve()
        if cam is None or solve_time is None:
            return None
        dt_solve = self._solve_datetime(solve_time)
        if dt_solve is None:
            return None
        alt_c, az_c = calc_utils.sf_utils.radec_to_altaz(
            cam.RA, cam.Dec, dt_solve, atmos=False
        )
        alt_t, az_t = self._target_altaz_at(dt_solve)
        return (
            wrap180(az_t - az_c),
            alt_t - alt_c,
            time.time() - solve_time,
        )

    def update(self, force=False):
        self.clear_screen()

        if self.state == PAState.ROTATE:
            self._check_rotation()
        if self.state == PAState.WAIT_SOLVE:
            self._try_capture()

        if self.state == PAState.INTRO:
            self._draw_intro()
        elif self.state == PAState.AIM:
            self._draw_aim()
        elif self.state == PAState.WAIT_SOLVE:
            self._draw_wait_solve()
        elif self.state == PAState.ROTATE:
            self._draw_rotate()
        elif self.state == PAState.ADJUST:
            self._draw_adjust()
        elif self.state == PAState.STATS:
            self._draw_stats()

        return self.screen_update()

    def _draw_lines(self, y, lines, fill=192):
        for line in lines:
            self.draw.text(
                (10, y),
                line,
                font=self.fonts.base.font,
                fill=self.colors.get(fill),
            )
            y += self.fonts.base.height + 2
        return y

    def _draw_hints(self, line1, line2=None):
        y = self.display_class.resY - self.fonts.base.height - 2
        if line2 is not None:
            self.draw.text(
                (10, y),
                line2,
                font=self.fonts.base.font,
                fill=self.colors.get(128),
            )
            y -= self.fonts.base.height + 2
        self.draw.text(
            (10, y),
            line1,
            font=self.fonts.base.font,
            fill=self.colors.get(255),
        )

    def _draw_intro(self):
        y = self.display_class.titlebar_height + 6
        mount = self._mount_available()
        self.draw.text(
            (10, y),
            _("MOUNT PA") if mount else _("PLATFORM PA"),
            font=self.fonts.bold.font,
            fill=self.colors.get(255),
        )
        y += self.fonts.bold.height + 6
        if mount:
            lines = [
                _("Solve 3 points."),
                _("The mount turns"),
                _("its RA axis"),
                _("between them."),
                _("Equatorial only."),
            ]
        else:
            lines = [
                _("Solve 2-3 points,"),
                _("rotating platform"),
                _("between them."),
                _("Do not move scope"),
                _("on the mount."),
            ]
        y = self._draw_lines(y, lines)
        if not self.snapshot.altaz_ready():
            self._draw_lines(y + 2, [_("GPS: waiting...")], fill=128)
        # TRANSLATORS: hint bar; {icon} is the SQUARE button glyph
        self._draw_hints(_("{icon} START").format(icon=self._SQUARE_))

    def _draw_aim(self):
        point_number = len(self.solves) + 1
        y = self.display_class.titlebar_height + 6
        self.draw.text(
            (10, y),
            _("POINT") + f" {point_number}/{MAX_POINTS}",
            font=self.fonts.bold.font,
            fill=self.colors.get(255),
        )
        # The mode of this measurement, at the right of the title, on the
        # baseline of the title.
        mode = _("MOUNT") if self._mount_mode() else _("PLATFORM")
        ascent, _descent = self.fonts.bold.font.getmetrics()
        self.draw.text(
            (self.display_class.resX - 2, y + ascent),
            mode,
            font=self.fonts.base.font,
            fill=self.colors.get(128),
            anchor="rs",
        )
        y += self.fonts.bold.height + 6

        mount = self._mount_mode()
        pending = mount and self._rotation_pending
        options = self._pending_options() if pending else None
        capture_here, turn = options if options is not None else (False, pending)
        # The second hint line: the number keys.
        number_hints = []
        if self._mount_lost():
            guidance = [
                _("Mount lost."),
                _("Connect it, then"),
                _("try again."),
            ]
        elif capture_here:
            since = self._turned_since(-1) or 0.0
            guidance = [
                # TRANSLATORS: {angle} is the turn in degrees since the last
                # point.
                _("Turned {angle}°.").format(angle=f"{since:.0f}"),
            ]
            if turn:
                guidance += [_("Capture here, or"), _("turn the rest.")]
                number_hints.append(_("5 TURN"))
            else:
                guidance.append(_("Capture here."))
        elif turn:
            guidance = [
                _("The mount did"),
                _("not finish the"),
                _("RA turn."),
            ]
        elif pending:
            guidance = [_("No room to turn.")]
            if point_number > 2:
                guidance += [_("Solve with the"), _("points so far.")]
            else:
                guidance += [_("Cancel and"), _("start again.")]
        elif point_number == 1:
            guidance = []
            for text, fill in self._aim_lines():
                y = self._draw_lines(y, [text], fill=fill)
        elif mount:
            guidance = [
                _("Capture at this"),
                _("position."),
            ]
        elif point_number == 2:
            guidance = [
                _("Rotate platform"),
                # TRANSLATORS: {step} is the minimum rotation in degrees
                _("{step}° or more.").format(step=f"{self._min_step_deg():.0f}"),
            ]
        else:
            guidance = [
                # TRANSLATORS: {step} is the minimum rotation in degrees
                _("Rotate {step}° more").format(step=f"{self._min_step_deg():.0f}"),
                _("or solve now."),
            ]
        y = self._draw_lines(y, guidance)

        age = self._cam_solve_age()
        if age is not None and age < SOLVE_FRESH_SECS:
            solve_text = _("Solve") + f" {age:.0f}s"
            solve_fill = 255
        else:
            solve_text = _("No recent solve")
            solve_fill = 96
        self._draw_lines(y + 4, [solve_text], fill=solve_fill)

        # TRANSLATORS: hint bar; {square} is the SQUARE button glyph, {minus}
        # is the MINUS button glyph.
        capture_hint = _("{square} CAPTURE  {minus} CANCEL").format(
            square=self._SQUARE_,
            minus=self._MINUS_,
        )
        if self._mount_lost():
            # SQUARE does nothing until the mount is back.
            # TRANSLATORS: hint bar; {minus} is the MINUS button glyph
            capture_hint = _("{minus} CANCEL").format(minus=self._MINUS_)
        elif pending and turn and not capture_here:
            # TRANSLATORS: hint bar; {square} is the SQUARE button glyph,
            # {minus} is the MINUS button glyph.
            capture_hint = _("{square} TURN  {minus} CANCEL").format(
                square=self._SQUARE_,
                minus=self._MINUS_,
            )
        elif pending and options is not None and not turn and not capture_here:
            # TRANSLATORS: hint bar; {minus} is the MINUS button glyph
            capture_hint = _("{minus} CANCEL").format(minus=self._MINUS_)
        if point_number == 1 and mount and not self._mount_lost():
            number_hints.append(_("5 GOTO START"))
        if point_number > 2:
            # The short text shares the line with another key.
            number_hints.append(_("0 SOLVE") if number_hints else _("0 SOLVE NOW"))
        self._draw_hints(capture_hint, "  ".join(number_hints) or None)

    def _draw_rotate(self):
        y = self.display_class.titlebar_height + 6
        dots = "." * (int(time.monotonic() * 2) % 4)
        self.draw.text(
            (10, y),
            _("TURNING RA") + dots,
            font=self.fonts.bold.font,
            fill=self.colors.get(255),
        )
        y += self.fonts.bold.height + 6
        self._draw_lines(
            y,
            [
                _("Point") + f" {len(self.solves) + 1}/{MAX_POINTS}",
                _("Keep clear of"),
                _("the telescope."),
            ],
        )
        # TRANSLATORS: hint bar; {icon} is the MINUS button glyph
        self._draw_hints(_("{icon} STOP").format(icon=self._MINUS_))

    def _draw_wait_solve(self):
        y = self.display_class.titlebar_height + 6
        dots = "." * (int(time.monotonic() * 2) % 4)
        self.draw.text(
            (10, y),
            _("CAPTURING") + dots,
            font=self.fonts.bold.font,
            fill=self.colors.get(255),
        )
        y += self.fonts.bold.height + 6
        self._draw_lines(
            y,
            [
                _("Hold still,"),
                _("waiting for"),
                _("camera solve."),
            ],
        )
        # TRANSLATORS: hint bar; {icon} is the MINUS button glyph
        self._draw_hints(_("{icon} BACK").format(icon=self._MINUS_))

    def _fit_verdict(self, fit, sweep) -> str:
        """Plain-language fit-quality assessment, or "" when unavailable
        (two-solve has no residual). Shared by the adjust and stats screens.
        The rating uses the axis error that the fit and the sweep give
        together (fit_error_arcmin): the same fit is worse with a smaller
        sweep."""
        error = fit_error_arcmin(fit, sweep)
        if math.isnan(error):
            return ""
        if error < FIT_OK_ARCMIN:
            return _("ok")
        if error < FIT_MID_ARCMIN:
            return _("mid")
        return _("bad")

    def _draw_adjust(self):
        y = self.display_class.titlebar_height + 4
        if self.result is not None:
            info = f"{self.result['n_points']}" + _("pt")
            info += f" {abs(self.result['sweep']):.0f}°"
            verdict = self._fit_verdict(
                self.result["fit_quality"], self.result["sweep"]
            )
            if verdict:
                info += " " + verdict
            self.draw.text(
                (10, y),
                info,
                font=self.fonts.bold.font,
                fill=self.colors.get(255),
            )
        y += self.fonts.bold.height + 4
        # TRANSLATORS: hint bar; {square} is the SQUARE button glyph, {minus}
        # is the MINUS button glyph.
        redo_hint = _("{square} REDO  {minus} CANCEL").format(
            square=self._SQUARE_,
            minus=self._MINUS_,
        )
        self.draw.text(
            (10, y),
            redo_hint,
            font=self.fonts.base.font,
            fill=self.colors.get(128),
        )

        offset = self._current_offset()
        if offset is None:
            dots = "." * (int(time.monotonic() * 2) % 4)
            self.draw.text(
                (10, self.display_class.resY - (self.fonts.huge.height * 1.5)),
                _("No solve") + dots,
                font=self.fonts.large.font,
                fill=self.colors.get(255),
            )
            return

        point_az, point_alt, age = offset
        brightness = 255 if age < SOLVE_FRESH_SECS else 128
        # Polar correction is always ground-frame Alt/Az: you reach the pole
        # by turning the mount's alt/az polar adjusters (the platform's knobs,
        # or an equatorial head's altitude/azimuth bolts), never the RA/Dec
        # drive axes. So force the Alt/Az arrow branch regardless of the
        # configured mount_type -- otherwise an EQ-mount user would see +/-
        # axis signs here instead of directional arrows. The pushto_az_arrows
        # "Reverse" preference still applies (it lives in the Alt/Az branch).
        draw_pointing_instructions(
            self, point_az, point_alt, brightness, mount_type="Alt/Az"
        )

    def _draw_stats(self):
        """Read-only detail view of the last computed result."""
        y = self.display_class.titlebar_height + 4
        r = self.result
        if r is None:
            self._draw_lines(y, [_("No result yet")])
            # TRANSLATORS: hint bar; {icon} is the SQUARE button glyph
            self._draw_hints(_("{icon} BACK").format(icon=self._SQUARE_))
            return

        # Fit method only applies to three-point solves; for two points it's
        # the basic two-solve estimate, so omit the mode label there.
        mode = ""
        if r["n_points"] >= 3:
            mode = _("RA/Dec") if r["ignore_roll"] else _("3-axis")
        fit = r["fit_quality"]
        fit_txt = (
            "--"
            if math.isnan(fit)
            else f"{fit:.1f} {self._fit_verdict(fit, r['sweep'])}"
        )

        count = f"{r['n_points']}" + _("pt") + f" {abs(r['sweep']):.0f}°"
        lines = [
            count + (f"  {mode}" if mode else ""),
            _("Fit") + f" {fit_txt}",
            _("Alt") + f" {r['dAlt']:+.2f}° {r['dAlt'] * 60:+.0f}'",
            _("Az") + f"  {r['dAz']:+.2f}° {r['dAz'] * 60:+.0f}'",
            _("Axis") + f" {r['axis_ra']:.1f} {r['axis_dec']:+.1f}",
        ]
        y = self._draw_lines(y, lines)

        # Each point's capture time in seconds relative to the first (first =
        # 0); stable between frames and shows how the captures are spread out.
        ts = sorted(s[3] for s in self.solves)
        if ts:
            t0 = ts[0]
            times = "/".join(f"{t - t0:.0f}" for t in ts)
            self._draw_lines(y + 2, [_("time") + f" {times} " + _("sec")], fill=128)

        # TRANSLATORS: hint bar; {icon} is the SQUARE button glyph
        self._draw_hints(_("{icon} BACK").format(icon=self._SQUARE_))

    def key_square(self):
        if self.state == PAState.STATS:
            # Back to wherever stats was opened from.
            self.state = self._stats_return
        elif self.state == PAState.INTRO:
            self._start()
        elif self.state == PAState.AIM:
            self._capture_or_turn()
        elif self.state == PAState.ADJUST:
            self._reset()
            self._start()
        self.update(force=True)

    def _mount_ready(self) -> bool:
        """Mount mode: True when the mount is connected, not parked and
        not in a goto. Else show the cause and return False."""
        status = self._connected_mount()
        if status is None:
            self.message(_("Connect the mount"), 2)
            return False
        if status.parked:
            self.message(_("Unpark the mount"), 2)
            return False
        if status.phase in MOUNT_GOTO_PHASES:
            self.message(_("Wait: mount moves"), 2)
            return False
        return True

    def _goto_start(self) -> None:
        """Key 5 on point 1 in mount mode: send the mount to a start
        position about 8° from the pole, with room for both turns
        (plan_start_position). The user then captures point 1 as usual."""
        if not (self._mount_mode() and not self.solves and self._mount_ready()):
            return
        status = self._connected_mount()
        location = self.snapshot.location()
        dt = self.snapshot.datetime()
        if status is None or dt is None or not self.snapshot.altaz_ready():
            self.message(_("Wait for GPS lock"), 2)
            return
        lst = local_sidereal_deg(dt, location.lon)
        hour_angle = 0.0 if status.ra_deg is None else wrap180(lst - status.ra_deg)
        start = plan_start_position(
            location.lat,
            hour_angle,
            MOUNT_ROTATION_DEG,
            MAX_POINTS - 1,
            MOUNT_ROTATION_MIN_DEG,
            self._rotation_min_alt(),
        )
        if start is None:
            self.message(_("No start found: aim by hand"), 3)
            return
        start_ha, start_dec = start
        # JNow, as the mount position: the goto has no epoch.
        self.command_queues["mountcontrol"].put(
            {
                "type": "goto_target",
                "ra": (lst - start_ha) % 360.0,
                "dec": start_dec,
            }
        )
        self.message(_("GoTo start"), 2)

    def _capture_or_turn(self) -> None:
        """SQUARE in AIM. In mount mode the first capture needs a safe plan
        for the rotations. After a rotation that did not finish, SQUARE
        captures here when the mount is far enough from the last point
        (_pending_options), else it turns the rest. A parked mount does
        not turn."""
        if self._mount_mode():
            if not self._mount_ready():
                return
            if self._rotation_pending:
                options = self._pending_options()
                if options is None:
                    self.message(_("Wait for GPS lock"), 2)
                    return
                capture_here, turn = options
                if not capture_here:
                    if turn:
                        self._rotate_mount()
                    elif len(self.solves) >= 2:
                        self.message(_("No room: press 0 to solve"), 2)
                    else:
                        self.message(_("No room: press - to cancel"), 2)
                    return
                self._rotation_pending = False
            if not self.solves and not self._plan_rotation():
                return
        self.capture_request_time = time.monotonic()
        self.state = PAState.WAIT_SOLVE

    def _turn_rest(self) -> None:
        """Key 5 in AIM, after a rotation that did not finish: turn the
        rest of the turn, also when a capture here is possible."""
        if not (self._mount_mode() and self._rotation_pending):
            return
        if not self._mount_ready():
            return
        options = self._pending_options()
        if options is not None and options[1]:
            self._rotate_mount()

    def key_minus(self):
        if self.state == PAState.ROTATE:
            # Stop the mount at once; the points so far stay.
            self._stop_rotation()
            self.state = PAState.AIM
            self.message(_("Mount stopped"), 1)
            self.update(force=True)
            return
        if self.state == PAState.STATS:
            # Back to wherever stats was opened from, keep the result.
            self.state = self._stats_return
        elif self.state == PAState.WAIT_SOLVE:
            # Abort just this capture, keep earlier points
            self.state = PAState.AIM
        elif self.state != PAState.INTRO:
            self._reset()
            self.message(_("Cancelled"), 1)
        self.update(force=True)

    def key_number(self, number):
        if self.state != PAState.AIM:
            return
        if number == 0 and len(self.solves) >= 2:
            self._compute()
            self.update(force=True)
        elif number == 5:
            if self.solves:
                self._turn_rest()
            else:
                self._goto_start()
            self.update(force=True)

    # ── Marking-menu actions ──────────────────────────────────────────────────

    def mm_stats(self, _marking_menu, _menu_item) -> bool:
        """
        Show the read-only detail view. With two or more points captured but
        no result yet (still aiming), compute one on demand so stats is
        available without first leaving the capture flow. A single point
        carries no axis information, so nothing can be shown.
        """
        if self.result is None and len(self.solves) >= 2:
            self._recompute()
        if self.result is None:
            # Explain why there's nothing to show, matching the capture flow.
            if len(self.solves) < 2:
                self.message(_("Capture 2 points first"), 2)
            elif not self._gps_ready():
                self.message(_("Wait for GPS lock"), 2)
            else:
                self.message(_("Rotate more"), 2)
            return True
        if self.state != PAState.STATS:
            self._stats_return = self.state
        self.state = PAState.STATS
        return True

    def _flow_state(self) -> PAState:
        """The state of the capture flow. In STATS it is the state that
        STATS returns to."""
        return self._stats_return if self.state == PAState.STATS else self.state

    def _update_roll_label(self):
        """Roll option shows the current state: on = roll used in the fit."""
        self.marking_menu.down.label = (
            # TRANSLATORS: Quick Menu label, at most 8 characters (a Chinese character counts as two)
            _("Roll Off")
            if self.ignore_roll
            # TRANSLATORS: Quick Menu label, at most 8 characters (a Chinese character counts as two)
            else _("Roll On")
        )

    def mm_toggle_roll(self, _marking_menu, _menu_item) -> bool:
        """Toggle the RA/Dec-only (ignore camera roll) fit and recompute.
        During a turn or a capture the new fit waits for the compute after
        the last capture: a compute now would end the capture flow."""
        self.ignore_roll = not self.ignore_roll
        self._update_roll_label()
        self.message(_("Roll Off") if self.ignore_roll else _("Roll On"), 1)
        if (
            self.result is not None
            and len(self.solves) >= 2
            and self._flow_state() not in (PAState.ROTATE, PAState.WAIT_SOLVE)
        ):
            self._compute()
        return True

    def mm_redo_point(self, _marking_menu, _menu_item) -> bool:
        """Drop just the last captured point and re-aim it. Not during a
        turn or a capture: the mount turns, or the next capture follows,
        for the point after the last one."""
        flow = self._flow_state()
        if flow == PAState.ROTATE:
            self.message(_("Wait for the turn"), 2)
            return True
        if flow == PAState.WAIT_SOLVE:
            self.message(_("Wait for the capture"), 2)
            return True
        if not self.solves:
            self.message(_("Capture a point first"), 2)
            return True
        self._drop_last_point()
        self.result = None
        self.target_altaz = None
        self.target_radec = None
        self.state = PAState.AIM
        self.message(_("Dropped point"), 1)
        return True
