# (C) 2025 Jens Scheidtmann
#
# This file is part of PiFinder.
#
# PiFinder is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

import collections
import dataclasses
import datetime
import logging
import math
from enum import Enum, auto
import queue
from multiprocessing import Queue
import signal
import sys
import threading
import time
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Generator,
    Iterator,
    NamedTuple,
    Optional,
)

from PiFinder import calc_utils, satellites
from PiFinder.clock import unix_time_not_for_timers
from PiFinder.keypad import HOLD_START_S
from PiFinder.location_log import log_position
from PiFinder.observing_nights import zone_for
from PiFinder.mount_client import learning_model
from PiFinder.mount_client import pointing_model
from PiFinder.mount_client import target_follow
from PiFinder.mount_client import track_rates
from PiFinder.mount_client.events import MountEvents
from PiFinder.mount_client.goto_guard import WORSE, GotoGuard
from PiFinder.mount_client.target_follow import (
    SIDEREAL_DEG_PER_DAY,
    FollowStage,
    TargetFollow,
    angular_distance,
)
from PiFinder.state import SharedStateObj
from PiFinder.utils import satellite_data_dir
from PiFinder.types.mount import (
    BUILD_DONE,
    BUILD_FAILED,
    BUILD_RUNNING,
    BUILD_STOPPED,
    ModelBuild,
    PIER_EAST,
    PIER_WEST,
    ROTATION_DONE,
    ROTATION_FAILED,
    ROTATION_REFUSED,
    ROTATION_STALE,
    ROTATION_STOPPED,
    ROTATION_TIMEOUT,
    ROTATION_TURNING,
    MountInfo,
    MountStatus,
    NexusAlign,
    PointingModelInfo,
    MODEL_LEARNING,
    MODEL_NO_LOCATION,
    MODEL_NO_TIME,
    MODEL_READY,
    UNCONNECTED_PHASES,
    compass_letter,
    format_distance,
    format_step,
)

import PiFinder.i18n  # noqa: F401

# Mypy i8n fix
if TYPE_CHECKING:

    def _(a) -> Any:
        return a


logger = logging.getLogger("MountControl")

""" Module for controlling the telescope mount. 

The MountControlBase class provides the main control loop and shared logic for mount control. 
The split of responsibilities between the base class and subclasses is as follows:

- The MountControlBase class manages the MountControlPhase and calls the appropriate methods on the subclass based on the current phase.
- The subclass is responsible for implementing the hardware-specific logic for each phase, such as initializing the mount, moving to a target.
  This also involves handling mount state, such as parked and unparked.

"""


class MountControlPhases(Enum):
    """
    Enumeration representing the various phases and states of controlling the telescope mount.

    States:
        MOUNT_INIT_TELESCOPE:
            Telescope needs to be initialized, connected to, settings need to be set, encoders switched on etc.
        MOUNT_STOPPED:
            The mount is stopped and is not tracking or moving. Basically we wait for user selection of a target.
            This is the state after initialization and before target acquisition.
        MOUNT_TARGET_ACQUISITION_MOVE:
            The user has selected a target and the mount being commanded to move to it. The mount slews to the selected target.
            and we wait for it to finish slewing. This state may be entered from MOUNT_TARGET_ACQUISITION_REFINE multiple times.
        MOUNT_TARGET_ACQUISITION_REFINE:
            The mount believes it has acquired the target, and now we use PiFinder's platesolved position to refine its position and put
            the target into the center of the field of view.
        MOUNT_DRIFT_COMPENSATION:
            We have reached the target and put it in the center of the field of view. The mount is tracking and
            we are compensating for drift (due to polar alignment being off).
        MOUNT_TRACKING:
            The mount is tracking the sky but we are not doing drift compensation. This is entered, if the user moves the telescope manually.
        MOUNT_SPIRAL_SEARCH:
            The mount has been commanded to a spiral search pattern to find a target.
        MOUNT_TARGET_FOLLOW:
            The mount follows a moving target (see mount_client/target_follow.py): a goto ahead
            of the satellite, then custom track rates or repeated gotos.
        MOUNT_RA_ROTATION:
            The mount turns only its RA axis by a set angle, for the polar
            alignment. Then it returns to MOUNT_TRACKING, or to
            MOUNT_STOPPED if it was stopped before.
        MOUNT_MODEL_BUILD:
            The mount goes to some places in the sky, and a plate solve at each
            one gives a point of the pointing model
            (see mount_client/pointing_model.py).
        MOUNT_NEXUS_ALIGN:
            The user pushes the telescope to two places, and a plate solve at
            each one aligns a Nexus DSC (see mount_client/nexus.py). The
            driver is not connected during this phase.

    Note that a user interaction may at any time move the mount back to MOUNT_STOPPED, or put it into MOUNT_TRACKING.
    Once in drift compensation mode, the user may also select a new target, which will move the phase to MOUNT_TARGET_ACQUISITION_MOVE.
    Any error condition should actively abort any movement and set the state to MOUNT_INIT_TELESCOPE.

    This enum is used in the main control loop to decide on what action to take next.
    """

    MOUNT_UNKNOWN = auto()
    MOUNT_INIT_TELESCOPE = auto()
    MOUNT_STOPPED = auto()
    MOUNT_TARGET_ACQUISITION_MOVE = auto()
    MOUNT_TARGET_ACQUISITION_REFINE = auto()
    MOUNT_DRIFT_COMPENSATION = auto()
    MOUNT_TRACKING = auto()
    MOUNT_SPIRAL_SEARCH = auto()
    MOUNT_TARGET_FOLLOW = auto()
    MOUNT_RA_ROTATION = auto()
    MOUNT_MODEL_BUILD = auto()
    MOUNT_NEXUS_ALIGN = auto()


# The phases without a connected mount.
UNCONNECTED_STATES = tuple(MountControlPhases[name] for name in UNCONNECTED_PHASES)


class MountDirections(Enum):
    """Base class for mount directions enumerations."""

    pass


class MountDirectionsAltAz(MountDirections):
    """
    Enumeration representing the possible manual movement directions for an equatorial mount.

    Directions:
        UP: Move the mount upwards (increasing Alt).
        DOWN: Move the mount downwards (decreasing Alt).
        LEFT: Move the mount left (decreasing Azimuth).
        RIGHT: Move the mount right (increasing Azimuth).
    """

    UP = auto()
    DOWN = auto()
    LEFT = auto()
    RIGHT = auto()


class MountDirectionsEquatorial(MountDirections):
    """
    Enumeration representing the possible manual movement directions for an equatorial mount.

    Directions:
        NORTH: Move the mount North (increasing Declination).
        SOUTH: Move the mount South (decreasing Declination).
        EAST: Move the mount East (increasing Right Ascension).
        WEST: Move the mount West (decreasing Right Ascension).
    """

    NORTH = auto()
    SOUTH = auto()
    EAST = auto()
    WEST = auto()


# The mount process writes the status at once when the phase or the step
# changes, at most this often when only the distance changes, and at least
# this often as a sign of life.
STATUS_DISTANCE_PERIOD_S = 1.0
# At most this often when only the mount position or the goto target
# changes: the SkySafari cursor follows the mount while plate solving cannot
# (telescope_server/indi_device.py), and a follow moves the target at each
# rate update.
STATUS_POSITION_PERIOD_S = 0.5
# A continuous move (a held arrow) stops after this time, if the release
# never comes.
MAX_MOTION_S = 30.0
# The altitude limit stops a continuous move only for a fall faster than
# this (degrees per second, two times the sidereal rate). The position of a
# mount that does not track changes at the sidereal rate while it stands
# still.
ALTITUDE_FALL_MIN_DEG_S = 2.0 * target_follow.SIDEREAL_DEG_PER_DAY / 86400.0
# A mount above the maximum altitude stops when it goes up by more than this
# (degrees). The altitude of a mount that stands still changes by less: the
# position comes some time after the clock.
ALTITUDE_CLIMB_DEG = 0.05
# Seconds without that check after a sync and after a stop at the limit.
CLIMB_CHECK_PAUSE_S = 3.0
# The time (seconds) in which a moving mount gets the stop command and stops.
# It stops this time before the maximum altitude.
ALTITUDE_STOP_S = 1.5
# A held arrow slows down near an altitude limit. The next rate has at most
# this part of the speed: a smaller change is not worth the stop between them.
SLOWER_RATE_PART = 0.6
# At this speed (degrees per second) or a lower one, the arrow stops at the
# limit: it is then about 0.2 degrees from it.
LIMIT_END_SPEED = 0.15
# A slower rate than this one takes too long to come to the limit.
LIMIT_SLOWEST_SPEED = 0.03
# The mount reports its position more often this time (seconds) before the
# arrow slows down. The driver needs one normal report period for the change.
FAST_REPORT_LEAD_S = 2.0
# The time (seconds) between two position reports for a measured speed. The
# time of a report is not exact, so a shorter time gives a wrong speed.
CLIMB_REPORT_MIN_S = 0.2
# A move with a smaller part of its speed in altitude goes almost sideways.
SIDEWAYS_CLIMB_PART = 0.1
# An axis this near (degrees) to its target is at the end of the goto.
AXIS_NEAR_TARGET_DEG = 1.0

# The slew rate of a client (0 slowest to 1 fastest) and the step, on a log
# scale from 1 arcminute to 5 degrees: the step of an alt-az mount for the
# rate of a client (rate_step_deg), and the slew rate of a held arrow for the
# step (step_rate).
RATE_STEP_MIN_DEG = 1.0 / 60.0
RATE_STEP_MAX_DEG = 5.0
# Commands that end a slow mount connect, and that a STOP or exit runs
# before the command that runs now.
INTERRUPTING_COMMANDS = ("stop_movement", "exit", "reload_config")
URGENT_COMMANDS = ("stop_movement", "exit")
# Commands that a STOP or exit drops when they wait before it in the queue.
MOVING_COMMANDS = (
    "goto_target",
    "manual_movement",
    "motion_start",
    "sync",
    "init",
    "park",
    "unpark",
    "follow_target",
    "rotate_ra",
    "build_model",
    "align_nexus",
)
# Before a goto, PiFinder syncs the mount to a plate solve that is not older
# than this (seconds).
GOTO_SYNC_MAX_AGE_S = 5.0
STATUS_HEARTBEAT_S = 2.0
# The mount process reads the mount details for MountInfo at most this
# often, and writes them only when one changed.
INFO_PERIOD_S = 1.0
# A goto is on target when the solve is at most this angle (degrees, 3
# arcmin) from it. A goto of an OnStep alt-az mount ends about this close.
REFINE_ON_TARGET_DEG = 0.05
# The part of a solve that the pointing model does not explain is local: it
# stays for gotos nearer than this to the solve.
MODEL_LOCAL_DEG = 15.0
# An alt-az mount gets a sync when its zero points are off by more than this
# (_sync_zero_points). An error of 1° gives a drift of about 0.25"/s.
ZERO_SYNC_DEG = 1.0
# After a sync, the zero points change by more than this only when the mount
# restarted or got a new setup. It then gets one more sync.
ZERO_SYNC_AGAIN_DEG = 5.0
# Above this altitude, a small error of a sync is a large error in azimuth.
ZERO_SYNC_MAX_ALT_DEG = 75.0
# The track rates of the pointing model are the motion of the mount over the
# next step, and they are new after each step.
MODEL_RATE_STEP_S = 60.0
# The Moon and the Sun: an axis that should have moved this far (degrees) tells
# if it turns in the right direction. Many mounts report the RA in steps of one
# second of time (15 arcseconds).
BODY_CHECK_RA_DEG = 45.0 / 3600.0
BODY_CHECK_DEC_DEG = 20.0 / 3600.0
# An alt-az mount whose azimuth is far off needs up to two times the sidereal
# rate. Faster than this (degrees on the sky per second, 40"/s), the rates come
# from a place where the model is not usable, such as a pole of the axes.
MODEL_RATE_MAX_DEG_S = 40.0 / 3600.0
# The sidereal time moves on from the last exact value for this long.
SIDEREAL_REFRESH_S = 600.0
# The points of a model build stay this far inside the altitude limits. A
# point with no solve gets a second try this much higher, for a tree or a
# house.
MODEL_LIMIT_MARGIN_DEG = 5.0
MODEL_RETRY_UP_DEG = 15.0
# An azimuth axis that stopped more than this before its target is blocked, for
# example by a limit of the mount or a cable.
MODEL_BLOCKED_DEG = 5.0
# Keep centred: the target is off centre when a solve is more than this part
# of the true field of view from it, or RECENTER_DEFAULT_DEG without a field
# of view.
RECENTER_TFOV_PART = 0.25
RECENTER_DEFAULT_DEG = 0.1
# This many solves in a row off centre start a re-centre.
RECENTER_OFF_SOLVES = 2
# They must agree within this angle (degrees). Else the telescope still moves,
# for example because of a hand on the eyepiece.
RECENTER_AGREE_DEG = 0.02
# At most one re-centre in this time (seconds).
RECENTER_MIN_INTERVAL_S = 60.0
# Commands that end keep centred for the goto target: a manual move, a sync,
# a new goto, a stop, a park, a connect, a follow, a new track rate and an RA
# rotation of the polar alignment.
RECENTER_ENDING_COMMANDS = (
    "goto_target",
    "manual_movement",
    "motion_start",
    "follow_target",
    "set_track_rate",
    "rotate_ra",
    "build_model",
    "align_nexus",
    "sync",
    "stop_movement",
    "park",
    "unpark",
    "init",
)
# Drift compensation fits a line when the solves span this part of the
# drift window.
DRIFT_WINDOW_FILL = 0.8
# An RA rotation for the polar alignment stops after this time.
RA_ROTATION_TIMEOUT_S = 90.0
# The smallest and the largest RA rotation of one command.
RA_ROTATION_MIN_DEG = 5.0
RA_ROTATION_MAX_DEG = 45.0
# Limits of an RA rotation. The hour angle stays on its side of the
# meridian (no pier flip), this far from the meridian at the end of a turn
# toward it, and at most this far from it.
RA_ROTATION_MERIDIAN_MARGIN_DEG = 3.0
RA_ROTATION_MAX_HA_DEG = 85.0
# The telescope points at least this high at both ends of a rotation, or
# higher with a higher altitude limit.
RA_ROTATION_MIN_ALT_DEG = 15.0
# The mount can turn this much more than the angle before it stands still.
RA_ROTATION_OVERSHOOT_DEG = 6.0
# A rotation stops when the mount sends no position for this time.
RA_ROTATION_STALE_S = 3.0
# A rotation stops when the RA moved this much against the direction.
RA_ROTATION_WRONG_WAY_DEG = 2.0
# After the stop, the mount is still when its RA changed less than
# RA_ROTATION_STILL_DEG for RA_ROTATION_STILL_S. The mount tracks during
# the rotation (_start_rotation_tracking). The wait ends after
# RA_ROTATION_STILL_TIMEOUT_S.
RA_ROTATION_STILL_DEG = 0.01
RA_ROTATION_STILL_S = 2.0
RA_ROTATION_STILL_TIMEOUT_S = 15.0
# While no axis has a significant drift, the drift window grows to this
# length (seconds). Then the data is cleared and a new window starts.
DRIFT_WINDOW_MAX_S = 60.0
# The fit needs at least this many solves.
DRIFT_MIN_SOLVES = 10
# A drift is significant when its slope is at least this many standard
# errors of the slope. The test runs again at each solve while the window
# grows, so the limit is above the usual 3. With 2" noise and no drift,
# about one 60 s window in 30 (1 solve/s) or in 100 (4 solves/s) gives a
# correction, and that correction is below 0.6"/s.
DRIFT_SIGNIFICANCE_SE = 4.0
# A drift on the sky below this (degrees/second, 0.05"/s) gets no
# correction. It does not show in an eyepiece.
DRIFT_MIN_CORRECTION_DEG_S = 0.05 / 3600.0
# A correction cancels this part of the measured drift. A gain below 1
# keeps the noise of the slope from an overshoot.
DRIFT_CORRECTION_GAIN = 0.7
# A new location or time of the mount that moves its reported RA/Dec by
# more than this (degrees) starts the refine rounds of a goto again. It is
# half the on-target tolerance of REFINE.
SITE_SHIFT_RESTART_DEG = 0.005


# The sky direction (north, east) of each fixed direction, for the altitude
# limit of a manual move.
_DIRECTION_VECTORS = {
    MountDirectionsEquatorial.NORTH: (1.0, 0.0),
    MountDirectionsEquatorial.SOUTH: (-1.0, 0.0),
    MountDirectionsEquatorial.EAST: (0.0, 1.0),
    MountDirectionsEquatorial.WEST: (0.0, -1.0),
    MountDirectionsAltAz.UP: (1.0, 0.0),
    MountDirectionsAltAz.DOWN: (-1.0, 0.0),
    MountDirectionsAltAz.RIGHT: (0.0, 1.0),
    MountDirectionsAltAz.LEFT: (0.0, -1.0),
}


def step_rate(step_deg: float) -> float:
    """The slew rate for a step, from 0 (slowest) to 1 (fastest)."""
    if step_deg <= RATE_STEP_MIN_DEG:
        return 0.0
    rate = math.log(step_deg / RATE_STEP_MIN_DEG) / math.log(
        RATE_STEP_MAX_DEG / RATE_STEP_MIN_DEG
    )
    return min(1.0, rate)


def track_rate_label(rate: str) -> str:
    """Short label of a non-sidereal track rate, for the status line."""
    return {track_rates.LUNAR: _("Lunar"), track_rates.SOLAR: _("Solar")}.get(rate, "")


def meet_text(seconds: float, meet: target_follow.MeetPoint) -> str:
    """The wait at a meet point: "Meet 2:13 20°SE". Short, for the status
    band of the 128 px screen."""
    minutes, rest = divmod(int(math.ceil(max(0.0, seconds))), 60)
    return (
        _("Meet")
        + f" {minutes}:{rest:02d} {meet.alt:.0f}°{satellites.compass(meet.az)}"
    )


def next_pass_text(
    item: Optional[satellites.SatPass], now: float, zone: Optional[str]
) -> str:
    """The next pass for a satellite without a meet point in the wait time,
    in three short lines: "Next pass 21:43", "in 2h05", "max 38° SE". The
    time is the meet time, in the time zone of the location."""
    if item is None:
        return _("No pass in 24 h")
    when = target_follow.meet_time(item)
    clock = datetime.datetime.fromtimestamp(when, zone_for(zone)).strftime("%H:%M")
    minutes = max(0, int(round((when - now) / 60.0)))
    hours, rest = divmod(minutes, 60)
    wait = f"{hours}h{rest:02d}" if hours else f"{rest} min"
    return "\n".join(
        (
            _("Next pass") + f" {clock}",
            _("in") + f" {wait}",
            _("max") + f" {item.max_alt:.0f}° {satellites.compass(item.max_alt_az)}",
        )
    )


def _follow_correction(offset_deg: float) -> float:
    """The rate in degrees per second that removes an offset to the target."""
    return target_follow.clamp(
        offset_deg / target_follow.CORRECTION_S, target_follow.MAX_CORRECTION_DEG_S
    )


# Commands that do not end a follow.
FOLLOW_KEEPING_COMMANDS = (
    "reload_config",
    "set_step_size",
    "reduce_step_size",
    "increase_step_size",
)
# During a follow these commands correct the path, they do not move the mount.
FOLLOW_NUDGE_COMMANDS = ("manual_movement", "motion_start", "motion_stop")
# Two solves in a row, or two mount positions, that are nearer than this
# (degrees) show that the telescope stands still after a manual move.
REST_DEG = 0.05
# The status page shows a move of the mount above this angle.
MOVED_NOTE_DEG = 0.5
# The follow reads the trusted time again after this many seconds.
CLOCK_REFRESH_S = 30.0
# A mount position report older than this has no known time.
POSITION_MAX_AGE_S = 5.0
# The follow learns its pointing offset from a plate solve only while the
# mount moves slower than this relative to the stars (degrees per second),
# for at least the settle time. Then solve and mount position are of the
# same moment.
OFFSET_LEARN_MAX_DEG_S = 0.002
OFFSET_SETTLE_S = 1.0
OFFSET_CHECK_S = 1.0
# A larger offset is a wrong solve or a mount that needs a sync.
OFFSET_MAX_DEG = 5.0


def rate_step_deg(rate: float) -> float:
    """The step of an alt-az mount for a slew rate from 0 to 1."""
    rate = max(0.0, min(1.0, rate))
    return RATE_STEP_MIN_DEG * (RATE_STEP_MAX_DEG / RATE_STEP_MIN_DEG) ** rate


def wrap180(angle: float) -> float:
    """Wrap an angle in degrees to [-180, +180)."""
    return (angle + 180.0) % 360.0 - 180.0


class ClimbReport(NamedTuple):
    """A position report: its time.monotonic(), and the pointing and its
    altitude in degrees."""

    at: float
    ra: float
    dec: float
    alt: float


def _axis_move(move: float, to_target: float) -> float:
    """The move of an axis that stops at its target. An axis that moves away
    from a target that is not near takes the long way, so it does not stop
    there."""
    if move * to_target < 0.0 and abs(to_target) > AXIS_NEAR_TARGET_DEG:
        return move
    return math.copysign(min(abs(move), abs(to_target)), to_target)


def local_sidereal_deg(dt: datetime.datetime, lon_deg: float) -> float:
    """The local apparent sidereal time in degrees."""
    t = calc_utils.sf_utils.ts.from_datetime(dt)
    return (float(t.gast) * 15.0 + lon_deg) % 360.0


# The pier side as INDI reports it (TELESCOPE_PIER_SIDE, inditelescope.cpp):
# PIER_WEST is "West (pointing east)", PIER_EAST is "East (pointing west)".
# With the counterweight down, a German equatorial mount on PIER_WEST points
# east of the meridian (hour angle below 0) and on PIER_EAST west of it (hour
# angle above 0). INDI uses only the sign of the hour angle for this
# (Telescope::expectedPierSide), in both hemispheres, and so does this code.
# The other two combinations are the counterweight-up state: the mount
# tracked or moved past the meridian without a flip. An empty pier side (a
# driver without the property, a fork mount) is unknown.


def counterweight_up(hour_angle_deg: float, pier_side: str) -> bool:
    """True when the pier side shows the counterweight-up state."""
    if pier_side == PIER_WEST:
        return hour_angle_deg > 0.0
    if pier_side == PIER_EAST:
        return hour_angle_deg < 0.0
    return False


def _west_of_meridian(hour_angle_deg: float, pier_side: str) -> bool:
    """True when the telescope points west of the meridian. On the
    meridian the pier side decides, and without it the west side."""
    if hour_angle_deg == 0.0:
        return pier_side != PIER_WEST
    return hour_angle_deg > 0.0


def ra_rotation_room(
    hour_angle_deg: float,
    dec_deg: float,
    lat_deg: float,
    min_alt_deg: float = RA_ROTATION_MIN_ALT_DEG,
    pier_side: str = "",
) -> tuple[float, float]:
    """How far the RA axis can turn east and west inside the limits, in
    degrees. East raises the RA and lowers the hour angle. The telescope
    points at least min_alt_deg high at both ends.

    The altitude at a fixed declination falls as the hour angle moves away
    from the meridian. So the lowest altitude of a turn is at one of its
    ends, and the altitude limit is a limit of the hour angle.

    In the counterweight-up state (counterweight_up) only a turn toward the
    meridian has room. An unknown pier side uses only the hour angle.
    """
    lat, dec = math.radians(lat_deg), math.radians(dec_deg)
    sin_min_alt = math.sin(math.radians(min_alt_deg))
    max_ha = RA_ROTATION_MAX_HA_DEG
    across = math.cos(lat) * math.cos(dec)
    along = math.sin(lat) * math.sin(dec)
    if across < 1e-9:
        # At a pole the altitude does not change with the hour angle.
        if along < sin_min_alt:
            return 0.0, 0.0
    else:
        cos_ha = (sin_min_alt - along) / across
        if cos_ha > 1.0:
            return 0.0, 0.0
        if cos_ha > -1.0:
            max_ha = min(max_ha, math.degrees(math.acos(cos_ha)))
    off_meridian = abs(hour_angle_deg)
    if off_meridian > max_ha:
        return 0.0, 0.0
    away = max_ha - off_meridian
    toward = max(0.0, off_meridian - RA_ROTATION_MERIDIAN_MARGIN_DEG)
    if counterweight_up(hour_angle_deg, pier_side):
        away = 0.0
    # West of the meridian east is toward it.
    if _west_of_meridian(hour_angle_deg, pier_side):
        return toward, away
    return away, toward


def plan_ra_rotation(
    hour_angle_deg: float,
    dec_deg: float,
    lat_deg: float,
    step_deg: float,
    count: int,
    min_step_deg: float,
    min_alt_deg: float = RA_ROTATION_MIN_ALT_DEG,
    pier_side: str = "",
) -> Optional[float]:
    """The signed angle of each of `count` RA rotations in one direction
    (positive is east), or None if no direction keeps the limits.
    ``min_alt_deg`` and ``pier_side`` are as in ra_rotation_room.

    The step is at most step_deg and smaller if the room needs that. If
    both directions keep the limits, the direction toward the meridian
    wins: the telescope points higher there.
    """
    east_room, west_room = ra_rotation_room(
        hour_angle_deg, dec_deg, lat_deg, min_alt_deg, pier_side
    )
    toward_is_east = _west_of_meridian(hour_angle_deg, pier_side)
    best: Optional[tuple[tuple[bool, float], float]] = None
    for sign, room in ((1.0, east_room), (-1.0, west_room)):
        step = min(step_deg, room / count - RA_ROTATION_OVERSHOOT_DEG)
        if step < min_step_deg:
            continue
        key = ((sign > 0) == toward_is_east, step)
        if best is None or key > best[0]:
            best = (key, sign * step)
    return None if best is None else best[1]


# The GoTo start of the polar alignment: the pole distances to try, best
# first, and the hour angles from the meridian to try, farthest first.
START_POLE_DISTANCES_DEG = (8.0, 10.0, 7.0, 12.0, 6.0, 15.0, 20.0, 30.0, 45.0, 60.0)
START_HOUR_ANGLES_DEG = (75.0, 65.0, 55.0, 45.0, 35.0, 25.0, 15.0)


def plan_start_position(
    lat_deg: float,
    hour_angle_deg: float,
    step_deg: float,
    count: int,
    min_step_deg: float,
    min_alt_deg: float = RA_ROTATION_MIN_ALT_DEG,
) -> Optional[tuple[float, float]]:
    """A start position (hour angle, declination) in degrees for the polar
    alignment: `count` RA rotations of step_deg fit inside the limits of
    plan_ra_rotation from there. None if no position has room for
    rotations of min_step_deg.

    It tries the pole distances of START_POLE_DISTANCES_DEG in order. For
    each it tries the hour angles of START_HOUR_ANGLES_DEG, first on the
    side of the meridian of hour_angle_deg (a short slew). The first
    position with the full step wins, else the position with the largest
    step. A start far from the meridian gives the turns toward the
    meridian room. A goto there puts a German equatorial mount on the side
    with the counterweight down.
    """
    pole = 1.0 if lat_deg >= 0.0 else -1.0
    side = -1.0 if hour_angle_deg < 0.0 else 1.0
    best: Optional[tuple[float, tuple[float, float]]] = None
    for distance in START_POLE_DISTANCES_DEG:
        dec = pole * (90.0 - distance)
        for sign in (side, -side):
            for offset in START_HOUR_ANGLES_DEG:
                hour_angle = sign * offset
                step = plan_ra_rotation(
                    hour_angle,
                    dec,
                    lat_deg,
                    step_deg,
                    count,
                    min_step_deg,
                    min_alt_deg,
                )
                if step is None:
                    continue
                if abs(step) >= step_deg:
                    return hour_angle, dec
                if best is None or abs(step) > best[0]:
                    best = (abs(step), (hour_angle, dec))
    return None if best is None else best[1]


@dataclasses.dataclass
class RaRotation:
    """The running RA rotation."""

    start_ra: float
    # Positive is east (the RA rises).
    angle_deg: float
    # The phase before the rotation.
    previous: MountControlPhases
    # When the stop went out after the angle, or None while the mount turns.
    stopped_at: Optional[float] = None
    # The RA at the last change, and its time, for the wait until still.
    still_ra: float = 0.0
    still_since: float = 0.0


@dataclasses.dataclass(frozen=True)
class RefineStop:
    """A refine that ended without the target in the center. The distance
    (degrees) is from the last plate solve, None without a plate solve."""

    distance_deg: Optional[float]

    def reason(self) -> str:
        """The phase text of the status line."""
        if self.distance_deg is None:
            return _("No plate solve")
        return _("Off target")


class SiteReader:
    """The location and the time of the shared state for the mount process.

    Each read of the shared state is a call to another process, and many
    steps of the loop need the location and the time. In a loop pass
    (start_pass) the first read of each goes to the shared state, and later
    reads use that value. The time moves on with the monotonic clock. Before
    the first pass each read goes to the shared state."""

    def __init__(self, shared_state: SharedStateObj) -> None:
        self._shared_state = shared_state
        self._in_pass = False
        # The reads of this pass. The value of a read can be None, so each
        # is in a tuple.
        self._location: Optional[tuple[Any]] = None
        # (time, time.monotonic() of the read)
        self._time: Optional[tuple[Optional[datetime.datetime], float]] = None

    def start_pass(self) -> None:
        self._in_pass = True
        self._location = None
        self._time = None

    def location(self) -> Any:
        """The location, or None."""
        if self._location is None:
            location = self._shared_state.location()
            if not self._in_pass:
                return location
            self._location = (location,)
        return self._location[0]

    def datetime(self) -> Optional[datetime.datetime]:
        """The UTC time now, or None."""
        if self._time is None:
            dt = self._shared_state.datetime()
            if not self._in_pass:
                return dt
            self._time = (dt, time.monotonic())
        dt, read_at = self._time
        if dt is None:
            return None
        return dt + datetime.timedelta(seconds=time.monotonic() - read_at)


class WrongPlaceError(Exception):
    """A goto of a model build ended far from its place."""

    def __init__(self, fault: str, distance: float) -> None:
        super().__init__(fault, distance)
        self.fault = fault
        self.distance = distance


class MountControlBase:
    """
    Base class for mount control interfaces.

    This class defines the interface and shared logic for controlling a telescope mount.
    It is intended to be subclassed by specific mount implementations, which must override
    the abstract methods to provide hardware-specific functionality.

    Responsibilities of MountControlBase:
    - Manage shared state, communication queues, and logging for mount control.
    - Define the main control loop (`run`) and initialization sequence.
    - Provide abstract methods for mount initialization, movement, and position retrieval.

    Responsibilities of subclasses:
    - Implement hardware-specific logic of mount.
    - Handle communication with the actual mount hardware or protocol.
    - Call notification methods to inform the base class of mount state changes.

    Abstract methods to override in subclasses:
        init_mount(): Initialize the mount hardware and prepare for operation.
        sync_mount(current_position_radec): Synchronize the mount's pointing state.
        move_mount_to_target(target_position_radec): Move the mount to the specified target position.
        adjust_mount_drift_rates(drift_rate_adjustment_ra, drift_rate_adjustment_dec): Adjust the mount's drift rates.
        spiral_search(center_position_radec, max_radius_deg, step_size_deg): Perform a spiral search.
        move_mount_manual(direction, speed, duration): Move the mount manually in a specified direction and speed.

    Notification methods for subclasses to call:
        mount_current_position(current_mount_position_radec): Report current mount position.
        mount_target_reached(): Notify that the mount has reached the target.
        mount_stopped(): Notify that the mount has stopped moving.

    Methods to override:
        init(): Initialize the mount hardware and prepare for operation.
        disconnect(): Safely disconnect from the mount hardware.
        move_to_position(position): Move the mount to the specified position.
        get_current_position(): Retrieve the current position of the mount.
    Main loop:
        The `run` method manages the main control loop, calling `init` on startup and
        handling graceful shutdown on interruption.
    """

    # The directory where a follow stores corrected element sets.
    corrected_directory: Path = satellite_data_dir

    def __init__(
        self, mount_queue: Queue, console_queue: Queue, shared_state: SharedStateObj
    ):
        """
        Args:
            mount_queue: Queue for receiving target positions or commands.
            console_queue: Queue for sending messages to the user interface or console.
            shared_state: SharedStateObj for inter-process communication with other PiFinder components.

        Attributes:
            state: Current state of the mount (e.g., initialization, tracking).
        """
        self.mount_queue = mount_queue
        self.console_queue = console_queue
        self.shared_state = shared_state
        self.site = SiteReader(shared_state)
        self.events = MountEvents(shared_state)
        # The last solve that latest_solve() converted: what it depends on,
        # and the JNow position.
        self._solve_key: Optional[tuple] = None
        self._solve_jnow = (0.0, 0.0)

        self.current_ra: Optional[float] = (
            None  # Mount current Right Ascension in degrees, or None
        )
        self.current_dec: Optional[float] = (
            None  # Mount current Declination in degrees, or None
        )

        self.target_ra: Optional[float] = (
            None  # Target Right Ascension in degrees, or None
        )
        self.target_dec: Optional[float] = (
            None  # Target Declination in degrees, or None
        )

        self.target_reached = (
            False  # Flag indicating if the target has been reached by th mount
        )

        self.step_size: float = 1.0  # Default step size for manual movements in degrees

        self.init_solve_ra: Optional[float] = None  # Solved RA for mount initialization
        self.init_solve_dec: Optional[float] = (
            None  # Solved Dec for mount initialization
        )

        self.state: MountControlPhases = MountControlPhases.MOUNT_INIT_TELESCOPE

        # The last fault, for the status (cleared by a good init).
        self._last_error = ""
        # A longer text of the last fault for the status page, or "".
        self._fault_detail = ""
        # The number of faults (warn) since the start.
        self._error_count = 0
        # When the running continuous move started (time.monotonic()), or
        # None.
        self._motion_started: Optional[float] = None
        # Commands taken from the queue that wait for the loop.
        self._pending: collections.deque = collections.deque()
        # Set by init_mount when a command ended the connect.
        self.init_interrupted = False
        # Set by init_mount when a new attempt cannot help: the connect
        # then fails with no more attempts.
        self.init_final = False
        # The time.monotonic() of the last good init while the first sync after
        # it waits, else None. The first plate solve after this time syncs
        # the mount.
        self._sync_after_init: Optional[float] = None
        # True after a park, until an unpark or a stop (see mount_parked).
        self._parked = False
        # The last mount position of a continuous move and its
        # time.monotonic(), for the altitude limit.
        self._motion_position: Optional[tuple[tuple[float, float], float]] = None
        # The altitude from which check_altitude_ahead measures a climb.
        self._climb_from: Optional[float] = None
        # The time.monotonic() from which it checks (_pause_climb_check).
        self._climb_check_from = 0.0
        # The move that runs, its time.monotonic() and its last two position
        # reports (_altitude_at_stop).
        self._climb_move: tuple = (None, None)
        self._climb_move_at = 0.0
        self._climb_reports: list[ClimbReport] = []
        # How fast (degrees per second) a held arrow goes up, at most.
        self._held_climb_rate = 0.0
        # The held arrow: its sky direction (north, east) and its slew rate.
        self._held_direction = (0.0, 0.0)
        self._held_rate: Optional[float] = None
        # The altitude and the climb rate at the last change to a slower rate
        # in this move, or None.
        self._slowed_from: Optional[tuple[float, float]] = None
        # True while a held arrow is near an altitude limit.
        self._near_limit = False
        # The time.monotonic() at which the mount last moved: a goto, a step or
        # a continuous move.
        self._last_motion: float = 0.0
        # The time of the last new location or time of the mount, which changes
        # the position that it reports.
        self._site_changed: float = 0.0
        # slew_active() at the last check_tracking.
        self._was_moving = False
        # The last status written to the shared state (publish_status).
        self._status_key: Optional[tuple] = None
        self._status_distance: Optional[float] = None
        self._status_position: tuple = (None, None)
        self._status_target: tuple = (None, None)
        self._status_written: float = 0.0
        # The time.monotonic() of the last good connect, of the last sync, and of
        # the last fault (_fault_text) for MountInfo.
        self._connected_at: Optional[float] = None
        self._synced_at: Optional[float] = None
        self._fault_text = ""
        self._fault_at: Optional[float] = None
        # The last MountInfo written to the shared state (publish_info), and
        # when publish_info last read the details.
        self._info_written: Optional[MountInfo] = None
        self._info_read: float = -math.inf

        # Drift compensation data structures
        self.drift_solve_times: list[float] = []  # Timestamps for each solve
        # RA values of the solves, unwrapped: each value is within 180° of
        # the first value of the window, so a window can cross RA 0.
        self.drift_solve_ra: list[float] = []
        self.drift_solve_dec: list[float] = []  # Dec_target values from solves
        # The shortest drift window in seconds. While no axis has a
        # significant drift, the window grows to DRIFT_WINDOW_MAX_S.
        self.drift_compensation_window: float = 10.0
        # A drift window uses only solves with an exposure that ended after
        # this time (see _start_drift_window).
        self._drift_used_until: Optional[float] = None

        # A failed connect tries again after this many seconds.
        self.connect_retry_delay_s: float = 3.0
        # REFINE uses only a plate solve whose exposure ended this many
        # seconds after the mount reached the target, so the frame has no
        # slew blur.
        self.refine_settle_s: float = 1.0
        # REFINE waits this long for that solve.
        self.refine_solve_timeout_s: float = 15.0
        self._refine_after: float = 0.0
        # Sync-and-move rounds in REFINE before PiFinder stops refining. With
        # the sync setting off, a round sets the pointing offset instead of
        # the sync.
        self.refine_max_iterations: int = 3
        self._refine_count: int = 0
        # The rounds of the current REFINE when they differ from
        # refine_max_iterations: a re-centre has one round.
        self._refine_rounds: Optional[int] = None
        # True when the location or time of the mount changed during this
        # goto after its last sync. The mount then reports the sky in a new
        # frame, so REFINE syncs again even when the solve is on target.
        self._sync_stale: bool = False
        # The pointing offset (RA, Dec degrees): the mount position minus
        # the plate solve. It stays (0, 0) with the sync setting on. With it
        # off, PiFinder never syncs the mount (align), and a goto sends the
        # target plus this offset (to_mount).
        self._pointing_offset: tuple[float, float] = (0.0, 0.0)

        # The pointing model of the mount, or None. It is in use when the
        # setting is on (_active_model). The pointing offset is then the
        # difference at the last solve, for the status only.
        # The track rates of the pointing model that the mount has now (RA and
        # Dec of the mount, degrees/second), and the time of their next
        # update.
        # The rates for the target, and the part that comes from the model.
        self._model_rates: Optional[tuple[float, float]] = None
        self._model_part = (0.0, 0.0)
        # The direction check of the RA and the Dec axis (_check_directions):
        # the time, the position and the rate at its start.
        self._direction_checks: list[Optional[tuple[float, float, float]]] = [
            None,
            None,
        ]
        self._model_rates_due = 0.0
        self.model_store = learning_model.ModelStore()
        # What PiFinder knows of the mount, or None before the first solve.
        self._learner: Optional[learning_model.ModelLearner] = None
        self._goto_guard = GotoGuard()
        # The zero points of the mount after its last zero point sync, or None
        # before the first one (_sync_zero_points).
        self._zeros_after_sync: Optional[tuple[float, float]] = None
        # The local change of the two index errors from the last solve.
        self._model_shift: tuple[float, float] = (0.0, 0.0)
        # The pier side at the last solve in the east (True) and in the west
        # (False) half of the sky.
        self._side_in_east: dict[bool, str] = {}
        # The last exact sidereal time: (time, longitude, degrees).
        self._sidereal: Optional[tuple[datetime.datetime, float, float]] = None
        # True after a manual move until the model used its place, and the last
        # solve and mount position at rest there (_learn_from_manual_move).
        self._moved_manually = False
        self._rest: Optional[tuple[float, float, float, float, float]] = None
        # The point of a running build (from 1), and how many there are.
        self._build_started = 0.0
        self._build_ends_at = 0.0
        # BUILD_*, or empty before the first build.
        self._build_result = ""
        self._build_solved = 0
        # The RMS distance of the points of the last build from its model.
        self._build_rms: Optional[float] = None
        # Why the last build failed, and the time.monotonic() of its end (0: not
        # ended).
        self._build_reason = ""
        self._build_ended = 0.0
        # MountInfo.first_slew_deg.
        self._first_slew_deg: Optional[float] = None
        # MountInfo.moved_at and moved_deg, and True until the model has a point
        # after the first goto of this connection.
        self._moved_at: Optional[float] = None
        self._moved_deg: Optional[float] = None
        self._first_point = True
        # True after the first goto of this connection. A solve before it is a
        # temporary point: a goto takes up the play of the gears, and a mount
        # that did not move yet can be 1° off in altitude. The temporary point
        # gives the zero points for the first goto. _base_learner is the
        # learner without it, and learns from the next point.
        self._goto_sent = False
        self._base_learner: Optional[learning_model.ModelLearner] = None
        self._build_point_number = 0
        self._build_point_count = 0
        # True when the goto of a build point ended without its target.
        self._build_goto_failed = False
        # It ended away from its target.
        self._build_goto_interrupted = False

        # System time of the last position report of the mount, 0 if none.
        self.current_time: float = 0.0
        # The moving target that the mount follows, or None.
        self._follow: Optional[TargetFollow] = None
        # The clock of the follow: unix time or None; tests replace it.
        self.clock: Callable[[], Optional[float]] = self._trusted_time
        self._clock_offset: Optional[float] = None
        self._clock_offset_time = 0.0
        # Pointing offset of the follow (RA, Dec degrees): plate solve minus
        # mount position.
        self._follow_offset: tuple[float, float] = (0.0, 0.0)
        self._follow_solve_time = 0.0
        self._follow_offset_check = 0.0
        # System time since which the mount moves slowly, or None.
        self._follow_quiet_since: Optional[float] = None
        # A pressed arrow during a follow: (north, east, moved to, start).
        # The path has moved for the press up to the time "moved to". That
        # time is later than now until the hold of the press starts.
        self._follow_motion: Optional[tuple[float, float, float, float]] = None
        # True while a follow keeps the tracking of the mount off.
        self._follow_tracking_off = False
        # The aim (TargetFollow.aim_count) after which the follow last turned
        # tracking off. Many drivers track again at the end of a goto.
        self._follow_tracking_off_aim = -1
        # The longest wait at a meet point, in minutes (the setting
        # mount_control_max_wait_min).
        self.max_wait_min: float = target_follow.MEET_SEARCH_MINUTES
        # The pointing offset of the last follow goto.
        self._follow_aim_offset: tuple[float, float] = (0.0, 0.0)
        # The track rate: track_rates.SIDEREAL, LUNAR or SOLAR.
        self.track_rate: str = track_rates.SIDEREAL
        # The track rate of the running goto_target command.
        self._goto_track_rate: str = track_rates.SIDEREAL
        # The time.monotonic() at which the mount sent its last position.
        self._last_position_time: float = 0.0
        # The running RA rotation, or None. Its timer is _motion_started.
        self._rotation: Optional[RaRotation] = None
        # The id and the result (ROTATION_*) of the last rotate_ra command.
        self._rotation_id: int = 0
        self._rotation_result: str = ""
        # True while PiFinder keeps tracking on for the RA rotations of the
        # polar alignment, with the tracking setting off.
        self._rotation_tracking = False

        # Keep centred. The true field of view of the eyepiece (degrees)
        # from the UI, or None.
        self.tfov_deg: Optional[float] = None
        # True from "On target" of a goto until a command of
        # RECENTER_ENDING_COMMANDS.
        self._recenter_armed = False
        # Solves in a row off centre, and the exposure end of the last solve
        # that counted.
        self._recenter_off = 0
        self._recenter_solve: Optional[float] = None
        # The place of the last solve off centre.
        self._recenter_place = (0.0, 0.0)
        # The last refine that ended without the target in the center, None
        # after a command of RECENTER_ENDING_COMMANDS.
        self._refine_stop: Optional[RefineStop] = None
        # The time.monotonic() of the last re-centre.
        self._recenter_at: float = -math.inf

    #
    # Methods to be overridden by subclasses for controlling the specifics of a mount
    #

    def init_mount(
        self,
        solve_ra_deg: Optional[float] = None,
        solve_dec_deg: Optional[float] = None,
    ) -> bool:
        """Initialize the mount, so that we receive updates and can send commands.

        The subclass needs to set up the mount and prepare it for operation.
        This may include connecting to the mount and setting initial parameters.
        It does not unpark a parked mount: only the unpark command does.

        Geographic coordinates and UTC time are now synced from SharedStateObj automatically,
        either during init_mount or via periodic_mount_task().

        If solve_ra_deg and solve_dec_deg are provided, the mount should sync to that position.

        The subclass needs to return a boolean indicating success or failure.
        A failure will cause the main loop to retry initialization after a delay.
        If the mount cannot be initialized, throw an exception to abort the process.
        This will be used to inform the user via the console queue.

        Args:
            solve_ra_deg: Solved Right Ascension in degrees for initial sync. Optional.
            solve_dec_deg: Solved Declination in degrees for initial sync. Optional.

        Returns:
            bool: True if initialization was successful, False otherwise.
        """
        raise NotImplementedError("This method should be overridden by subclasses.")

    def sync_mount(
        self, current_position_ra_deg: float, current_position_dec_deg: float
    ) -> bool:
        """Synchronize the mount's pointing state with the current position PiFinder is looking at.

        The subclass needs to return a boolean indicating success or failure.
        A failure will cause the main loop to retry synchronization after a delay.
        If the mount cannot be synchronized, throw an exception to abort the process.
        This will be used to inform the user via the console queue.

        Args:
            current_position_ra_deg: The current Right Ascension in degrees.
            current_position_dec_deg: The current Declination in degrees.
        Returns:
            bool: True if synchronization was successful, False otherwise.
        """
        raise NotImplementedError("This method should be overridden by subclasses.")

    def sync_enabled(self) -> bool:
        """True when the sync setting is on: PiFinder syncs the mount to the
        plate solves. Off: PiFinder never syncs the mount, and it keeps a
        pointing offset instead (align). Override in subclasses."""
        return True

    def align(self, ra_deg: float, dec_deg: float) -> bool:
        """Take the sky position (JNow degrees) as where the telescope
        points now.

        With the sync setting on, this syncs the mount (sync_mount). With
        it off, it sets the pointing offset from the mount position and
        sends nothing to the mount. Returns False when the sync fails, or
        without a mount position.
        """
        if self.sync_enabled():
            return self.sync_mount(ra_deg, dec_deg)
        if self.current_ra is None or self.current_dec is None:
            logger.warning("No pointing offset: no mount position")
            return False
        self._align_model(ra_deg, dec_deg)
        self._pointing_offset = (
            wrap180(self.current_ra - ra_deg),
            self.current_dec - dec_deg,
        )
        self._pause_climb_check()
        logger.info(
            "Pointing offset RA %+.4f° Dec %+.4f° (mount minus solve)",
            *self._pointing_offset,
        )
        return True

    def _align_fault(self) -> str:
        """The warning for an align that failed."""
        if self.sync_enabled():
            return _("Cannot sync mount!")
        return _("No mount position")

    def to_mount(self, ra_deg: float, dec_deg: float) -> tuple[float, float]:
        """The mount position (JNow degrees) of a sky position: from the
        pointing model, or the sky position plus the pointing offset."""
        active = self._active_model()
        if active is not None:
            model, frame = active
            return self._model_to_mount(
                model.shifted(self._model_shift), frame, ra_deg, dec_deg
            )
        d_ra, d_dec = self._pointing_offset
        if d_ra == 0.0 and d_dec == 0.0:
            return ra_deg, dec_deg
        return (ra_deg + d_ra) % 360.0, max(-90.0, min(90.0, dec_deg + d_dec))

    def to_sky(self, ra_deg: float, dec_deg: float) -> tuple[float, float]:
        """The sky position (JNow degrees) of a mount position: from the
        pointing model, or the mount position minus the pointing offset."""
        active = self._active_model()
        if active is not None:
            model, frame = active
            a, b = model.shifted(self._model_shift).to_sky(
                *frame.from_radec(ra_deg, dec_deg), self._model_side()
            )
            return frame.to_radec(a, b)
        d_ra, d_dec = self._pointing_offset
        if d_ra == 0.0 and d_dec == 0.0:
            return ra_deg, dec_deg
        return (ra_deg - d_ra) % 360.0, max(-90.0, min(90.0, dec_deg - d_dec))

    def pointing(self) -> Optional[tuple[float, float]]:
        """Where the telescope points (JNow degrees): the mount position
        without the pointing offset. None without a mount position."""
        if self.current_ra is None or self.current_dec is None:
            return None
        return self.to_sky(self.current_ra, self.current_dec)

    #
    # Pointing model
    #

    def pointing_model_enabled(self) -> bool:
        """True when the setting is on the PiFinder pointing model. PiFinder
        then does not sync the mount to the solves (sync_enabled), only one
        time for the zero points (_sync_zero_points). Override in
        subclasses."""
        return False

    def sync_zero_points(self, ra_deg: float, dec_deg: float) -> bool:
        """Sync the mount to this position (JNow degrees) and wait until the
        mount reports it. False when the mount did not take the sync.
        Override in subclasses."""
        return False

    def sync_corrects_altitude(self) -> bool:
        """True when the zero point sync of an alt-az mount can correct both
        axes. Override in subclasses."""
        return True

    def clear_sync_points(self) -> int:
        """Delete the sync points in the mount that are not from
        sync_zero_points. Return how many were deleted. Override in
        subclasses."""
        return 0

    def model_build_fault(self) -> str:
        """Why no model build is possible with this setting and this mount,
        or "" if it is possible. Override in subclasses."""
        return "" if self.pointing_model_enabled() else _("Model is off")

    def model_key(self) -> str:
        """The mount that a stored model belongs to. Override in
        subclasses."""
        return ""

    def _mount_frame(self) -> Optional[pointing_model.Frame]:
        """The frame of the mount axes now, or None without a location lock
        or a time."""
        location = self.site.location()
        if location is None or not location.lock:
            return None
        dt = self.site.datetime()
        if dt is None:
            return None
        last = self._sidereal
        if (
            last is None
            or last[1] != location.lon
            or abs((dt - last[0]).total_seconds()) > SIDEREAL_REFRESH_S
        ):
            last = (dt, location.lon, local_sidereal_deg(dt, location.lon))
            self._sidereal = last
        lst = last[2] + (dt - last[0]).total_seconds() * SIDEREAL_DEG_PER_DAY / 86400.0
        return pointing_model.Frame(self.is_altaz(), location.lat, lst % 360.0)

    def _known_model(self) -> Optional[pointing_model.PointingModel]:
        """The model, or None before the first solve of this night."""
        if self._learner is None or self._learner.points == 0:
            return None
        dt = self.site.datetime()
        if dt is not None and self._learner.stale(dt.timestamp()):
            return None
        return self._learner.model

    def _active_model(
        self,
    ) -> Optional[tuple[pointing_model.PointingModel, pointing_model.Frame]]:
        """The pointing model and the frame of the mount, or None when the
        setting is off, or without a model, a location or a time. PiFinder
        then uses the pointing offset."""
        if self._learner is None or not self.pointing_model_enabled():
            return None
        frame = self._mount_frame()
        if frame is None or frame.altaz != self._learner.altaz:
            return None
        model = self._known_model()
        return None if model is None else (model, frame)

    def _german_side(self) -> str:
        """The pier side that a German mount reports, or "". A fork mount can
        report one side for the whole sky."""
        return self.pier_side() if self.mount_type() == "EQ_GEM" else ""

    def _model_side(self, hour_angle: Optional[float] = None) -> int:
        """The side for the pointing model: -1 on PIER_WEST of a German
        equatorial mount, else 1. With an hour angle, the side that the mount
        has after a goto to it: the side that it had there before, else the
        usual side."""
        side = self._german_side()
        if not side:
            return 1
        if hour_angle is not None:
            east = hour_angle < 0
            side = self._side_in_east.get(east, PIER_WEST if east else PIER_EAST)
        return -1 if side == PIER_WEST else 1

    def _model_to_mount(
        self,
        model: pointing_model.PointingModel,
        frame: pointing_model.Frame,
        ra_deg: float,
        dec_deg: float,
    ) -> tuple[float, float]:
        """The mount position (JNow degrees) for a goto to a sky position."""
        a, b = frame.from_radec(ra_deg, dec_deg)
        return frame.to_radec(*model.to_mount(a, b, self._model_side(a)))

    def _target_motion(self) -> Optional[tuple[float, float]]:
        """The motion (degrees/second) of the target in RA and Dec: of the
        Moon or the Sun at their track rate, else zero. None without a
        location or a time."""
        if self.track_rate == track_rates.SIDEREAL:
            return 0.0, 0.0
        location = self.site.location()
        dt = self.site.datetime()
        if location is None or not location.lock or dt is None:
            return None
        return track_rates.body_rates(
            self.track_rate, location.lat, location.lon, location.altitude, dt
        )

    def _target_rates(
        self, motion: tuple[float, float]
    ) -> Optional[tuple[float, float]]:
        """The rates (degrees/second) of the RA and the Dec of the mount that
        keep the telescope on a target with this motion, or None when the
        model is not sure."""
        active = self._active_model()
        if (
            active is None
            or self._learner is None
            or not self._learner.ready()
            or self.target_ra is None
            or self.target_dec is None
        ):
            return None
        model, frame = active
        turn = MODEL_RATE_STEP_S * SIDEREAL_DEG_PER_DAY / 86400.0
        target = (self.target_ra, self.target_dec)
        later = dataclasses.replace(frame, lst=frame.lst + turn)
        ra0, dec0 = self._model_to_mount(model, frame, *target)
        ra1, dec1 = self._model_to_mount(
            model,
            later,
            target[0] + motion[0] * MODEL_RATE_STEP_S,
            target[1] + motion[1] * MODEL_RATE_STEP_S,
        )
        rates = (
            pointing_model.wrap180(ra1 - ra0) / MODEL_RATE_STEP_S,
            (dec1 - dec0) / MODEL_RATE_STEP_S,
        )
        change = (rates[0] - motion[0], rates[1] - motion[1])
        if self._rate_on_sky(change) > MODEL_RATE_MAX_DEG_S:
            return None
        return rates

    def _sky_to_mount_motion(self) -> tuple[tuple[float, float], tuple[float, float]]:
        """How the RA and the Dec of the mount change with the RA and the Dec
        of the sky at the target: (RA by RA, RA by Dec), (Dec by RA, Dec by
        Dec). The directions differ when the zero points of an alt-az mount
        are far off. Without a model they are the same."""
        active = self._active_model()
        if active is None or self.target_ra is None or self.target_dec is None:
            return (1.0, 0.0), (0.0, 1.0)
        step = 0.01
        # Both steps go to the equator, away from a pole.
        dec_step = -step if self.target_dec > 0 else step
        ra0, dec0 = self._model_to_mount(*active, self.target_ra, self.target_dec)
        ra1, dec1 = self._model_to_mount(
            *active, self.target_ra + step, self.target_dec
        )
        ra2, dec2 = self._model_to_mount(
            *active, self.target_ra, self.target_dec + dec_step
        )
        wrap = pointing_model.wrap180
        return (
            (wrap(ra1 - ra0) / step, wrap(ra2 - ra0) / dec_step),
            ((dec1 - dec0) / step, (dec2 - dec0) / dec_step),
        )

    def _rate_on_sky(self, rates: tuple[float, float]) -> float:
        """The size of a motion of the mount on the sky."""
        cos_dec = math.cos(math.radians(self.current_dec or 0.0))
        return math.hypot(rates[0] * cos_dec, rates[1])

    def _track_with_model(self) -> None:
        """Give the mount the track rates of the pointing model for the motion
        of the target: zero for a star, else the motion of the Moon or the
        Sun. Drift compensation then corrects only the rest, and the target
        stays longer without plate solves. Without a sure model, or when the
        mount refuses the rates, it tracks at its own rate."""
        in_use = self._model_rates is not None and self.has_target_rates()
        if in_use and self._check_directions():
            self._model_rates_due = 0.0
        now = time.monotonic()
        if now < self._model_rates_due:
            return
        self._model_rates_due = now + MODEL_RATE_STEP_S
        motion = self._target_motion() if self._active_model() else None
        rates = None if motion is None else self._target_rates(motion)
        if motion is None or rates is None:
            if in_use:
                self._leave_model_rates()
            return
        self._model_part = (rates[0] - motion[0], rates[1] - motion[1])
        if not in_use and (
            self._rate_on_sky(self._model_part) < DRIFT_MIN_CORRECTION_DEG_S
        ):
            return
        old = self._model_rates if in_use and self._model_rates else motion
        assert self._learner is not None
        # The expected error of the tilt gives the error of the rates.
        error = math.radians(self._learner.expected_deg()) * (
            SIDEREAL_DEG_PER_DAY / 86400.0
        )
        if not self.change_target_rates(rates[0] - old[0], rates[1] - old[1], error):
            self._leave_model_rates()
            # Not again for this target.
            self._model_rates_due = math.inf
            return
        self._model_rates = rates
        if not in_use:
            logger.info(
                'Pointing model: %s track rate, changed by RA %+.2f"/s Dec %+.2f"/s',
                self.track_rate,
                self._model_part[0] * 3600.0,
                self._model_part[1] * 3600.0,
            )
            self._start_drift_window(changed=True)
        self._start_direction_checks(rates)

    def _leave_model_rates(self) -> None:
        """The rate of the mount again, without the pointing model."""
        self._model_rates = None
        self._direction_checks = [None, None]
        self.apply_track_rate(self.track_rate)
        self._start_drift_window(changed=True)

    def _start_direction_checks(self, rates: tuple[float, float]) -> None:
        """Check the direction of each axis from now on. Drift compensation
        does this at the sidereal rate."""
        if (
            self.track_rate == track_rates.SIDEREAL
            or self.current_ra is None
            or self.current_dec is None
        ):
            return
        for axis, position in enumerate((self.current_ra, self.current_dec)):
            if self._direction_checks[axis] is None:
                self._direction_checks[axis] = (time.monotonic(), position, rates[axis])

    def _check_directions(self) -> bool:
        """Compare the motion of each axis with its rate. True when an axis
        turned in the wrong direction and the mount needs the rates again."""
        if self.current_ra is None or self.current_dec is None:
            return False
        motion = [0, 0]
        limits = (BODY_CHECK_RA_DEG, BODY_CHECK_DEC_DEG)
        for axis, position in enumerate((self.current_ra, self.current_dec)):
            check = self._direction_checks[axis]
            if check is None:
                continue
            start, position0, rate = check
            expected = rate * (self.current_time - start)
            if self.current_time <= start or abs(expected) < limits[axis]:
                continue
            self._direction_checks[axis] = None
            moved = pointing_model.wrap180(position - position0)
            if abs(moved) > abs(expected) / 2.0:
                motion[axis] = 1 if (moved > 0) == (expected > 0) else -1
        turned = self.measured_directions(*motion)
        if not any(turned) or self._model_rates is None:
            return False
        # A turned axis moved against its rate until now.
        ra_rate, dec_rate = self._model_rates
        self._model_rates = (
            -ra_rate if turned[0] else ra_rate,
            -dec_rate if turned[1] else dec_rate,
        )
        self._direction_checks = [None, None]
        return True

    def _model_rate_in_use(self) -> Optional[float]:
        """The part of the track rate that comes from the pointing model
        (degrees on the sky per second), or None."""
        if (
            self._model_rates is None
            or self.state != MountControlPhases.MOUNT_DRIFT_COMPENSATION
            or not self.has_target_rates()
        ):
            return None
        return self._rate_on_sky(self._model_part)

    def _start_target_tracking(self) -> None:
        """The mount is on the target: the track rates of the model are due."""
        self._model_rates = None
        self._model_rates_due = 0.0
        self._direction_checks = [None, None]

    def _model_point(
        self, frame: pointing_model.Frame, ra_deg: float, dec_deg: float
    ) -> pointing_model.Point:
        """The point of the mount position now and the sky position."""
        assert self.current_ra is not None and self.current_dec is not None
        a, b = frame.from_radec(ra_deg, dec_deg)
        if not frame.altaz and self.pier_side():
            self._side_in_east[a < 0] = self.pier_side()
        return pointing_model.Point(
            a,
            b,
            *frame.from_radec(self.current_ra, self.current_dec),
            self._model_side(),
        )

    def _learn_from_manual_move(self) -> None:
        """Learn from the place where a manual move ended. Two solves in a
        row, and the mount positions with them, must be the same: the
        telescope and the mount then stand still."""
        if (
            not self._moved_manually
            or not self.pointing_model_enabled()
            or self.slew_active()
            or self._motion_started is not None
            or self.mount_parked()
            or self.current_ra is None
            or self.current_dec is None
        ):
            self._rest = None
            return
        latest = self.latest_solve()
        if latest is None or latest[2] <= self._settled_at():
            return
        ra, dec, solve_time = latest
        last = self._rest
        if last is not None and last[4] == solve_time:
            return
        self._rest = (ra, dec, self.current_ra, self.current_dec, solve_time)
        if (
            last is None
            or angular_distance(ra, dec, *last[:2]) > REST_DEG
            or angular_distance(*self._rest[2:4], *last[2:4]) > REST_DEG
        ):
            return
        self._align_model(ra, dec, manual=True)

    def _align_model(self, ra_deg: float, dec_deg: float, manual: bool = False) -> None:
        """Learn from a solve. The rest of its distance from the model applies
        near this place only (_drop_far_shift). ``manual`` is for a solve
        after a manual move: the model can refuse it."""
        self._moved_manually = False
        if self.state != MountControlPhases.MOUNT_MODEL_BUILD:
            self._drop_sync_points()
        self.events.add(
            "point",
            ra=ra_deg,
            dec=dec_deg,
            mount_ra=self.current_ra,
            mount_dec=self.current_dec,
            manual=manual or None,
        )
        if not self.pointing_model_enabled():
            return
        frame = self._mount_frame()
        dt = self.shared_state.datetime()
        if frame is None or dt is None:
            return
        point = self._model_point(frame, ra_deg, dec_deg)
        # A build learns from all its points at its end.
        if self.state != MountControlPhases.MOUNT_MODEL_BUILD:
            learner = self._usable_learner(frame)
            learner.moved_deg = None
            if manual and not learner.accept_manual(point, dt.timestamp()):
                logger.info("Pointing model: no point from this manual move")
                self.events.add("point_refused")
                return
            if learner.can_learn(point):
                if self._base_learner is not None:
                    learner, self._base_learner = self._base_learner, None
                    self._learner = learner
                    learner.lat, learner.moved_deg = frame.lat, None
                if not self._goto_sent:
                    self._base_learner = learner.copy()
            before = learner.model.residual_deg(point) if learner.points else None
            if learner.learn(point, dt.timestamp()) and self._goto_sent:
                self._note_mount_moved(learner.moved_deg)
                self._save_model()
                logger.info(
                    "Pointing model: point %d, %s off before, expected error %.3f°",
                    learner.points,
                    "-" if before is None else f"{before:.3f}°",
                    learner.expected_deg(),
                )
        model = self._known_model()
        if model is not None:
            self._model_shift = model.shift_at(point)
            if self.state != MountControlPhases.MOUNT_MODEL_BUILD:
                self._sync_zero_points(model, frame, point)

    def _save_model(self) -> None:
        """Store the model, without a temporary point."""
        learner = self._base_learner or self._learner
        assert learner is not None
        self.model_store.save(self.model_key(), learner)

    def _note_mount_moved(self, moved_deg: Optional[float]) -> None:
        """Keep the angle for the status page when a point shows that the
        mount moved. There is no message, because the model corrects itself.
        The first point after a connect, and the one after the first goto, do
        not count: the zero points of a mount change with a restart."""
        first, self._first_point = self._first_point, False
        if moved_deg is None or first or moved_deg < MOVED_NOTE_DEG:
            return
        self._moved_at, self._moved_deg = time.monotonic(), moved_deg
        self.events.add("mount_moved", deg=moved_deg)

    def _drop_sync_points(self) -> None:
        """Delete the old sync points of the mount before PiFinder makes its
        own model. Such points change the reported position by another angle in
        each part of the sky, and the model cannot describe that. Without the
        PiFinder model, the points stay."""
        if not self.pointing_model_enabled():
            return
        deleted = self.clear_sync_points()
        if deleted == 0:
            return
        logger.info("Pointing model: %d old sync points deleted", deleted)
        self.events.add("sync_points_deleted", points=deleted)
        # The stored model is from the positions with these points.
        self._forget_setup()

    def _sync_zero_points(
        self,
        model: pointing_model.PointingModel,
        frame: pointing_model.Frame,
        point: pointing_model.Point,
    ) -> None:
        """Sync an alt-az mount one time when its zero points are far off, and
        move the zero points of the model by the same angle.

        An alt-az mount calculates its own track rates from the position that
        it has. With wrong zero points these rates are wrong, and the target
        drifts. The rate of an equatorial mount does not depend on them."""
        if not frame.altaz or point.b > ZERO_SYNC_MAX_ALT_DEG:
            return
        off = (
            model.index_a,
            model.index_b + model.shift_b if self.sync_corrects_altitude() else 0.0,
        )
        last, limit = self._zeros_after_sync, ZERO_SYNC_AGAIN_DEG
        if last is None:
            last, limit = (0.0, 0.0), ZERO_SYNC_DEG
        if max(abs(wrap180(off[0] - last[0])), abs(off[1] - last[1])) < limit:
            return
        shift = (-off[0], -off[1])
        position = frame.to_radec(point.mount_a + shift[0], point.mount_b + shift[1])
        taken = self.sync_zero_points(*position)
        self.events.add(
            "zero_sync",
            taken=taken,
            shift_a=round(wrap180(shift[0]), 3),
            shift_b=round(shift[1], 3),
        )
        if not taken:
            # No second try with the same zero points.
            self._zeros_after_sync = off
            logger.warning("Pointing model: the mount did not take the sync")
            return
        self._zeros_after_sync = (0.0, 0.0)
        for learner in (self._learner, self._base_learner):
            if learner is not None:
                learner.shift_zero_points(*shift)
        self._save_model()
        logger.info("Pointing model: zero points synced, %.2f° %.2f° off", *off)

    def _usable_learner(
        self, frame: pointing_model.Frame
    ) -> learning_model.ModelLearner:
        """The learner for this mount type. A new one when there is none."""
        if self._learner is None or self._learner.altaz != frame.altaz:
            logger.info(
                "Pointing model: new model of an %s mount",
                "alt-az" if frame.altaz else "equatorial",
            )
            self._learner = learning_model.ModelLearner(frame.altaz, frame.lat)
            self.events.add("new_model", altaz=frame.altaz)
        # The solves show a new setup of the mount. The latitude is only for the
        # bend of the tube.
        self._learner.lat = frame.lat
        return self._learner

    def _drop_far_shift(self, ra_deg: float, dec_deg: float) -> None:
        """Before a goto to a distant target: the local change from the last
        solve does not apply there."""
        pointing = self.pointing()
        if (
            pointing is not None
            and angular_distance(*pointing, ra_deg, dec_deg) > MODEL_LOCAL_DEG
        ):
            self._model_shift = (0.0, 0.0)

    def _load_model(self) -> None:
        """Use the stored model of this mount after a connect."""
        self._first_point = True
        self._goto_guard.reset()
        self._goto_sent = False
        self._base_learner = None
        self._moved_at = self._moved_deg = None
        self._model_shift = (0.0, 0.0)
        self._side_in_east = {}
        self._zeros_after_sync = None
        self._learner = self.model_store.load(self.model_key())

    def _forget_setup(self) -> None:
        """The mount gets another tilt: keep only the errors of the mount
        itself."""
        self._model_shift = (0.0, 0.0)
        self._zeros_after_sync = None
        if self._learner is None:
            return
        logger.info("Pointing model: new setup")
        self._learner = self._base_learner or self._learner
        self._base_learner = None
        self._learner.new_setup()
        self.model_store.save(self.model_key(), self._learner)

    def pointing_model_setting_changed(self) -> None:
        """Apply a new pointing model setting at once. A running build
        ends."""
        if self.state == MountControlPhases.MOUNT_MODEL_BUILD:
            if self.slew_active():
                self.stop_mount()
            self.state = MountControlPhases.MOUNT_TRACKING
        self._model_shift = (0.0, 0.0)
        self._zeros_after_sync = None
        logger.info(
            "Pointing model %s", "on" if self.pointing_model_enabled() else "off"
        )
        self.sync_setting_changed()

    def _start_model_build(self) -> None:
        """Check that a build is possible, and start it."""
        fault = self.model_build_fault()
        if fault:
            self.warn(fault)
            return
        location = self.shared_state.location()
        if location is None or not location.lock:
            self.warn(_("No location"))
            return
        if self.shared_state.datetime() is None:
            self.warn(_("No time"))
            return
        latest = self.latest_solve()
        if (
            latest is None
            or self.current_ra is None
            or time.monotonic() - latest[2] > GOTO_SYNC_MAX_AGE_S
        ):
            # The first goto needs a solve: the zero points of the mount can
            # be wrong by any angle.
            self.warn(_("No plate solve"))
            return
        self.update_site()
        self._drop_sync_points()
        self._reset_drift_compensation_data()
        self._sync_after_init = None
        self._set_track_rate(track_rates.SIDEREAL)
        self._build_point_number = 0
        self._build_point_count = 0
        self._build_started = time.monotonic()
        self._build_ends_at = (
            self._build_started + pointing_model.PLAN_POINTS * pointing_model.PLACE_SECS
        )
        # A build that does not get to its end is a stopped one.
        self._build_result = BUILD_STOPPED
        self._build_reason = ""
        self._build_ended = 0.0
        self._build_solved = 0
        self._build_rms = None
        self.events.add("build", state=BUILD_RUNNING)
        # The first point uses a solve from after a new location or time of
        # the mount.
        self._refine_after = time.monotonic()
        self.state = MountControlPhases.MOUNT_MODEL_BUILD
        self.notify(_("Building model"))

    def _wait_build_solve(
        self,
    ) -> Generator[None, None, Optional[tuple[float, float]]]:
        """Wait for a plate solve from after _refine_after, with the mount
        settled after its last move. Return its RA and Dec, or None when no
        solve comes in time."""
        deadline = time.monotonic() + self.refine_solve_timeout_s
        while True:
            solve = self.latest_solve()
            if (
                solve is not None
                and solve[2]
                >= max(
                    self._refine_after,
                    self._settled_at(),
                )
                and not self.is_mount_moving()
            ):
                return solve[0], solve[1]
            if time.monotonic() > deadline:
                return None
            yield

    def _build_goto(
        self, sky: tuple[float, float], position: tuple[float, float]
    ) -> Generator[None, None, bool]:
        """Send a goto of a build and wait for its end. True when the mount
        got to ``position``."""
        self._build_goto_failed = self._build_goto_interrupted = False
        self.target_reached = False
        if not self._send_goto(sky, position):
            return False
        self._last_motion = time.monotonic()
        while (
            not self._build_goto_failed
            and not self.target_reached
            and self.is_mount_moving()
        ):
            yield
        self.target_reached = False
        return not self._build_goto_failed

    def _way_around(
        self, position: tuple[float, float]
    ) -> Optional[tuple[float, float]]:
        """A place on the other way around to ``position``, after an interrupted
        goto of an alt-az mount whose azimuth axis is blocked. It is half of
        that way, so the mount turns away from the block in both gotos. None
        when the azimuth axis is not blocked."""
        frame = self._mount_frame()
        if (
            not self._build_goto_interrupted
            or frame is None
            or not frame.altaz
            or self.current_ra is None
            or self.current_dec is None
        ):
            return None
        stopped = frame.from_radec(self.current_ra, self.current_dec)[0]
        az, alt = frame.from_radec(*position)
        rest = pointing_model.wrap180(az - stopped)
        if abs(rest) < MODEL_BLOCKED_DEG:
            return None
        half = (360.0 - abs(rest)) / 2.0
        return frame.to_radec(stopped - math.copysign(half, rest), alt)

    def _build_visit(
        self,
        az: float,
        alt: float,
        points: Optional[list[pointing_model.Point]] = None,
    ) -> Generator[None, None, Optional[tuple[float, float]]]:
        """Go to one place in the sky and wait for a solve there. Return its
        RA and Dec, or None when the mount does not reach the place, or
        without a solve. With points, their model aims the goto."""
        frame = self._mount_frame()
        if frame is None:
            return None
        horizon = pointing_model.Frame(True, frame.lat, frame.lst)
        self.target_ra, self.target_dec = horizon.to_radec(az, alt)
        target = (self.target_ra, self.target_dec)
        if points:
            model = pointing_model.fit(points, frame.altaz)
            target = self._model_to_mount(model, frame, *target)
        log_position(
            logger, logging.INFO, "Pointing model: goto", {"az": az, "alt": alt}
        )
        sky = (self.target_ra, self.target_dec)
        reached = yield from self._build_goto(sky, target)
        if not reached and (way := self._way_around(target)) is not None:
            logger.warning("Pointing model: the azimuth is blocked, other way around")
            reached = yield from self._build_goto(sky, way)
            if reached:
                reached = yield from self._build_goto(sky, target)
        if not reached:
            return None
        self._refine_after = time.monotonic() + self.refine_settle_s
        solve = yield from self._wait_build_solve()
        if solve is not None:
            self._goto_guard.new_target()
            distance = angular_distance(*solve, self.target_ra, self.target_dec)
            if fault := self._goto_guard.fault(distance):
                raise WrongPlaceError(fault, distance)
        return solve

    def _build_place(
        self,
        places: pointing_model.Places,
        place: tuple[float, float],
        points: Optional[list[pointing_model.Point]] = None,
    ) -> Generator[None, None, Optional[tuple[float, float]]]:
        """The solve at one place (_build_visit). A place of the plan gets a
        second try at a higher altitude."""
        self._show_build_point(places)
        az, alt = place
        tries = {alt}
        if not places.searching:
            tries.add(min(alt + MODEL_RETRY_UP_DEG, places.high))
        for try_alt in sorted(tries):
            solve = yield from self._build_visit(az, try_alt, points)
            places.report((az, try_alt), solve is not None)
            self._build_solved = places.good()
            if solve is not None:
                return solve
            log_position(
                logger,
                logging.WARNING,
                "Pointing model: no point",
                {"az": az, "alt": try_alt},
            )
        places.failed()
        return None

    def _show_build_point(self, places: pointing_model.Places) -> None:
        number, total = places.visited, places.total()
        self._build_point_number, self._build_point_count = number, total
        # The places up to now tell how long the next ones take.
        now = time.monotonic()
        place_s = pointing_model.PLACE_SECS
        if number == 1:
            self._build_started = now
        else:
            place_s = (now - self._build_started) / (number - 1)
        self._build_ends_at = now + place_s * (total - number + 1)
        self.notify(_("Model point {n}/{total}").format(n=number, total=total))

    def _build_altitudes(self) -> tuple[float, float]:
        """The lowest and the highest altitude of the build points."""
        low, high = pointing_model.PLAN_LOW_DEG, pointing_model.PLAN_HIGH_DEG
        limit, upper = self.altitude_limit(), self.upper_altitude_limit()
        if limit is not None:
            low = max(low, limit + MODEL_LIMIT_MARGIN_DEG)
        if upper is not None:
            high = min(high, upper - MODEL_LIMIT_MARGIN_DEG)
        return min(low, high), high

    def _build_model(self) -> Generator[None, None, None]:
        """Measure the points and fit the model. A command or a fault that
        changes the phase ends the build: the last model stays."""
        first = yield from self._wait_build_solve()
        frame = self._mount_frame()
        if first is None or frame is None:
            self._build_result = BUILD_FAILED
            self._build_reason = _("No solve")
            self.warn(self._build_reason)
            self.state = MountControlPhases.MOUNT_TRACKING
            return
        known = self._usable_learner(frame)
        if self._base_learner is not None:
            known = self._base_learner
        temporary = not self._goto_sent
        self.align(*first)
        points = [self._model_point(frame, *first)]
        horizon = pointing_model.Frame(True, frame.lat, frame.lst)
        start = horizon.from_radec(*first)
        low, high = self._build_altitudes()
        german = self.mount_type() == "EQ_GEM"
        places = pointing_model.Places(
            start, frame, low, high, german, start_counts=not temporary
        )
        while (place := places.next()) is not None:
            solve = yield from self._build_place(places, place, points)
            now = self._mount_frame()
            if solve is not None and now is not None:
                self.align(*solve)
                points.append(self._model_point(now, *solve))
        if temporary and len(points) > pointing_model.MIN_POINTS:
            points = points[1:]
        self._learner = learner = known
        model, used = pointing_model.fit_points(points, learner.altaz)
        self._build_rms = model.rms_deg
        logger.info(
            "Pointing model: %d points, RMS %.3f°, tilt %.2f°, cone %.2f°, "
            "distance of each point: %s",
            model.points,
            model.rms_deg,
            model.tilt_deg,
            model.cone,
            " ".join(f"{model.residual_deg(p):.3f}" for p in points),
        )
        # The phase changes last: the status then has the result.
        dt = self.shared_state.datetime()
        if not pointing_model.usable(model) or dt is None:
            self._build_result = BUILD_FAILED
            if model.points < pointing_model.MIN_POINTS:
                self._build_reason = _("Too few solves")
            elif dt is None:
                self._build_reason = _("No time")
            else:
                self._build_reason = _("Error too large")
            self.state = MountControlPhases.MOUNT_TRACKING
            self.warn(_("Model failed"))
            return
        self._learner = learning_model.learner_of(used, learner, dt.timestamp())
        self._base_learner = None
        self._model_shift = (0.0, 0.0)
        self.model_store.save(self.model_key(), self._learner)
        self._build_result = BUILD_DONE
        self.state = MountControlPhases.MOUNT_TRACKING
        self.notify(_("Model built"))

    def sync_setting_changed(self) -> None:
        """Apply a new sync setting at once. The pointing offset goes back
        to zero, keep centred ends for the target, and the first plate
        solve after the change syncs the mount or sets the offset, as
        after a connect."""
        self._pointing_offset = (0.0, 0.0)
        self._end_recenter()
        if self.state not in UNCONNECTED_STATES:
            self._sync_after_init = time.monotonic()
        logger.info("Sync %s", "on" if self.sync_enabled() else "off")

    def stop_mount(self) -> bool:
        """Stop any current movement of the mount.

        The subclass needs to return a boolean indicating success or failure,
        if the command was successfully sent.
        A failure will cause the main loop to retry stopping after a delay.
        If the mount cannot be stopped, throw an exception to abort the process.
        This will be used to inform the user via the console queue.

        You need to call the mount_stopped() method once the mount has actually stopped.

        Returns:
            bool: True if commanding a stop was successful, False otherwise.
        """
        raise NotImplementedError("This method should be overridden by subclasses.")

    def _send_goto(
        self, target: tuple[float, float], position: tuple[float, float]
    ) -> bool:
        """Move the mount to ``position``, its own position (to_mount) for the
        sky position ``target``."""
        sent = self.move_mount_to_target(*position)
        self._goto_sent = self._goto_sent or sent
        self.events.add(
            "goto",
            ra=target[0],
            dec=target[1],
            mount_ra=position[0],
            mount_dec=position[1],
            sent=sent,
        )
        return sent

    def move_mount_to_target(self, target_ra_deg, target_dec_deg) -> bool:
        """Move the mount to the specified target position.

        The subclass needs to return a boolean indicating success or failure,
        if the command was successfully sent.
        A failure will cause the main loop to retry movement after a delay.
        If the mount cannot be moved, throw an exception to abort the process.
        This will be used to inform the user via the console queue.

        Args:
            target_ra_deg: The target right ascension in degrees.
            target_dec_deg: The target declination in degrees.

        Returns:
            bool: True if movement was successful, False otherwise.
        """
        raise NotImplementedError("This method should be overridden by subclasses.")

    def is_mount_moving(self) -> bool:
        """Check if the mount is currently moving.

        The subclass needs to return a boolean indicating whether the mount is moving or not.

        Returns:
            bool: True if the mount is moving, False otherwise.
        """
        raise NotImplementedError("This method should be overridden by subclasses.")

    def adjust_mount_drift_rates(
        self,
        delta_drift_rate_ra: float,
        delta_drift_rate_dec: float,
        ra_se: float = 0.0,
        dec_se: float = 0.0,
    ) -> bool:
        """Cancel a measured drift of the pointing.

        The parameters are the drift that the plate solves show: the RA and
        Dec of the pointing change at these rates. The mount changes its
        tracking so that this drift stops. The drift is measured while the
        earlier adjustments are in effect, so each call is an increment.
        An axis with a value of 0.0 has no significant drift.

        Args:
            delta_drift_rate_ra: RA drift of the pointing in degrees/second
            delta_drift_rate_dec: Dec drift of the pointing in degrees/second
            ra_se: standard error of the RA value (degrees/second)
            dec_se: standard error of the Dec value (degrees/second)

        The subclass needs to return a boolean indicating success or failure,
        if the command was successfully sent.
        A failure will cause the main loop to retry setting the rates after a delay.
        If the mount cannot adjust the drift rates, throw an exception to abort the process.
        This will be used to inform the user via the console queue.

        Returns:
            bool: True if adjusting drift rates was successful, False otherwise.
        """
        raise NotImplementedError("This method should be overridden by subclasses.")

    def has_target_rates(self) -> bool:
        """The mount tracks with rates for the target of the last goto."""
        return False

    def change_target_rates(
        self, ra_rate_deg_s: float, dec_rate_deg_s: float, error_deg_s: float
    ) -> bool:
        """Add these rates to the RA and the Dec motion of the mount
        (degrees/second). ``error_deg_s`` is their expected error on the sky.
        A mount that cannot set custom rates returns False."""
        return False

    def set_track_rates(self, ra_rate_deg_s: float, dec_rate_deg_s: float) -> bool:
        """Track at these absolute rates of RA and Dec (JNow, degrees/second).

        Used to follow a moving target. A mount that cannot set custom rates
        returns False, and the follow uses repeated gotos.
        """
        return False

    def check_track_rate_signs(self) -> None:
        """Compare the motion of the mount with the rates of the last
        set_track_rates, for a mount whose rate signs PiFinder learns. The
        follow calls this at each step while it tracks."""
        return None

    def measured_directions(self, ra: int, dec: int) -> tuple[bool, bool]:
        """The RA and the Dec axis moved with (+1) or against (-1) their
        rates, or were not measured (0). True for an axis that now gets the
        other direction."""
        return False, False

    def restore_sidereal_tracking(self) -> None:
        """Track at the sidereal rate again, after set_track_rates."""
        return None

    def set_tracking(self, on: bool) -> bool:
        """Turn the tracking of the mount on or off.

        Returns False if the mount cannot do it.
        """
        return False

    def mount_tracks(self) -> bool:
        """False when the mount reports that its tracking is off. Override
        in subclasses."""
        return True

    def apply_track_rate(self, rate: str) -> bool:
        """Track at the sidereal, lunar or solar rate (track_rates).

        Returns False if the mount cannot track at that rate.
        """
        return rate == track_rates.SIDEREAL

    def reported_track_rate(self) -> Optional[str]:
        """The track rate (track_rates) that the mount reports now, or None
        when the mount does not report it. Override in subclasses."""
        return None

    def connect_track_rate(self) -> str:
        """The track rate after a connect. Subclasses with a track rate
        setting return its fixed rate."""
        return track_rates.SIDEREAL

    def refresh_track_rate(self) -> None:
        """Called from the main loop. A mount that follows the Moon or the
        Sun with custom rates updates them here."""
        return None

    def move_mount_offset(
        self, north: float, east: float, step_size_deg: float
    ) -> bool:
        """Move by step_size_deg in the sky direction (north, east).
        Override in subclasses."""
        return False

    def start_motion(
        self,
        north: float,
        east: float,
        rate: Optional[float] = None,
        fastest: bool = False,
    ) -> bool:
        """Start moving in the sky direction (north, east) until
        stop_motion. rate is the slew rate from 0 (slowest) to 1 (fastest),
        or None for the rate of the step. fastest selects the fastest rate
        until restore_slew_rate. Override in subclasses."""
        return False

    def stop_motion(self) -> bool:
        """Stop a continuous move. Override in subclasses."""
        return True

    def restore_slew_rate(self) -> None:
        """Set the slew rate again that start_motion(fastest=True)
        replaced. Override in subclasses."""
        pass

    def is_slewing(self) -> bool:
        """True while a goto runs. Override in subclasses."""
        return False

    def is_altaz(self) -> bool:
        """True for a mount in alt-az setup. Override in subclasses."""
        return False

    def pier_side(self) -> str:
        """PIER_EAST or PIER_WEST as the mount reports it, or empty when
        it does not report it. Override in subclasses."""
        return ""

    def continuous_motion(self) -> bool:
        """True if start_motion can move in sky directions now. If False, a
        held arrow makes one step. Override in subclasses."""
        return True

    def check_motion_direction(self) -> None:
        """Correct a continuous move that goes the wrong way. The main loop
        calls this in every phase. Override in subclasses."""
        pass

    def mount_connected(self) -> bool:
        """True if PiFinder can send commands to the mount. Override in
        subclasses."""
        return True

    def slew_active(self) -> bool:
        """True while a goto or a manual step runs. Override in
        subclasses."""
        return False

    def slew_target(self) -> Optional[tuple[float, float]]:
        """The mount position (JNow degrees) at the end of the goto or the
        manual step that runs, or None. Override in subclasses."""
        return None

    def check_connection(self) -> None:
        """Called by the main loop: handle a lost connection. Override in
        subclasses."""
        pass

    def check_slew_end(self) -> None:
        """Called by the main loop: handle the end of a goto that another
        thread saw. Override in subclasses."""
        pass

    def can_park(self) -> bool:
        """True if the mount has a park position. Override in subclasses."""
        return True

    def park_mount(self) -> bool:
        """Send the mount to its park position. Return True if the command
        was sent. Override in subclasses."""
        return False

    def unpark_mount(self) -> bool:
        """Unpark the mount and apply the tracking setting (apply_tracking).
        Return True if the command was sent. Override in subclasses."""
        return False

    def tracking_enabled(self) -> bool:
        """True when the tracking setting is on. Override in subclasses."""
        return True

    def can_set_tracking(self) -> bool:
        """True if the mount can turn its tracking on and off. Override in
        subclasses."""
        return False

    def send_tracking_setting(self) -> bool:
        """Turn the tracking of the mount on or off as the tracking setting
        says. Return True if the mount got the command. Override in
        subclasses."""
        return False

    def apply_tracking(self) -> bool:
        """Turn tracking on or off as the tracking setting says
        (send_tracking_setting). A mount that tracks then gets the stored
        track rate (track_rate). Return True if the mount got the tracking
        command."""
        sent = self.send_tracking_setting()
        self._set_track_rate(self.track_rate)
        return sent

    def tracking_off(self) -> bool:
        """True when the tracking setting is off and the mount can turn its
        tracking off. A mount without a tracking switch keeps its own
        tracking, so the setting does nothing there."""
        return not self.tracking_enabled() and self.can_set_tracking()

    def tracking_setting_changed(self) -> None:
        """Apply a new tracking setting at once.

        A connected mount that is not parked starts or stops tracking now,
        with a mount message. Tracking on uses the stored track rate
        (apply_tracking). A parked mount gets the setting at its unpark, a
        mount that is not connected at its connect, a follow at its end.
        Drift compensation starts a new window. Tracking off ends keep
        centred for the target. The tracking for the RA rotations of the
        polar alignment ends: the new setting applies.
        """
        self._rotation_tracking = False
        if self.state == MountControlPhases.MOUNT_DRIFT_COMPENSATION:
            self._start_drift_window(changed=True)
            self._start_target_tracking()
        if not self.tracking_enabled():
            self._end_recenter()
        if (
            self.state in UNCONNECTED_STATES
            or self._follow is not None
            or not self.mount_connected()
            or self.mount_parked()
        ):
            return
        if self.apply_tracking():
            on = self.tracking_enabled()
            logger.info("Tracking %s", "on" if on else "off")
            self.notify(_("Tracking on") if on else _("Tracking off"))

    def check_tracking(self) -> None:
        """With tracking off, stop the tracking again when a move ends: some
        drivers start tracking at the end of a slew. A follow controls the
        tracking itself. Not while tracking is on for the RA rotations of
        the polar alignment. A disconnect or a park ends that tracking: the
        connect and the unpark apply the tracking setting. With tracking on
        and a lunar or solar track rate, a mount that does not report that
        rate at the end of a move gets it again. The main loop calls
        this."""
        if self._rotation_tracking and (
            not self.mount_connected() or self.mount_parked()
        ):
            logger.info("Tracking for the RA rotations ends")
            self._rotation_tracking = False
        moving = self.slew_active()
        ended = self._was_moving and not moving
        self._was_moving = moving
        if (
            ended
            and self._follow is None
            and self.tracking_off()
            and not self._rotation_tracking
            and self.mount_connected()
            and not self.mount_parked()
        ):
            logger.info("Move ended: tracking stays off")
            self.set_tracking(False)
        if (
            ended
            and self._follow is None
            and self.track_rate != track_rates.SIDEREAL
            and not self.tracking_off()
            and not self._rotation_tracking
            and self.mount_connected()
            and not self.mount_parked()
            and not self._mount_at_rate(self.track_rate)
        ):
            # A goto or a step can put the mount back to the sidereal rate,
            # and a pier flip can turn the signs of custom rates.
            logger.info("Move ended: %s track rate again", self.track_rate)
            self._send_track_rate(self.track_rate)

    def mount_parked(self) -> bool:
        """True while the mount is parked or parks. An init does not change
        it: only the unpark command unparks. Subclasses that can read the
        park state of the mount override this."""
        return self._parked

    def altitude_limit(self) -> Optional[float]:
        """The lowest altitude (degrees) for a goto or a manual move, or
        None for no limit. Override in subclasses."""
        return None

    def max_altitude(self) -> Optional[float]:
        """The highest altitude (degrees) that the user permits, or None for
        no limit. Override in subclasses."""
        return None

    def mount_max_altitude(self) -> Optional[float]:
        """The highest altitude (degrees) of a goto that the mount accepts,
        or None if the mount does not report one. Override in
        subclasses."""
        return None

    def meet_altitude(self) -> float:
        """The meet altitude of a satellite follow (degrees), from the
        altitude limit now. Without a connected mount the limit does not
        count."""
        limit = self.altitude_limit() if self.mount_connected() else None
        return target_follow.meet_altitude(limit)

    def upper_altitude_limit(self) -> Optional[float]:
        """The highest altitude (degrees) of a goto: the lowest one of
        max_altitude and mount_max_altitude, or None for no limit."""
        limits = [self.max_altitude(), self.mount_max_altitude()]
        return min((limit for limit in limits if limit is not None), default=None)

    def altitude_deg(self, ra_deg: float, dec_deg: float) -> Optional[float]:
        """The altitude (degrees) of a JNow position now, or None without a
        location lock or a time."""
        altaz = self.altaz_deg(ra_deg, dec_deg, alt_only=True)
        return None if altaz is None else altaz[0]

    def altaz_deg(
        self, ra_deg: float, dec_deg: float, alt_only: bool = False
    ) -> Optional[tuple[float, Optional[float]]]:
        """The altitude and the azimuth (degrees) of a JNow position now, or
        None without a location lock or a time. ``alt_only`` leaves the azimuth
        out.

        FastAltAz takes coordinates of date, as the mount process has them.
        It ignores nutation and aberration. These are below 0.01°, which
        does not matter for a limit.
        """
        location = self.site.location()
        if location is None or not location.lock:
            return None
        dt = self.site.datetime()
        if dt is None:
            return None
        altaz = calc_utils.FastAltAz(location.lat, location.lon, dt)
        return altaz.radec_to_altaz(ra_deg, dec_deg, alt_only=alt_only)

    def _target_past_limit(
        self, action: str, ra: float, dec: float, altitude: Optional[float] = None
    ) -> bool:
        """Warn and return True if a target (JNow degrees) is below
        altitude_limit or above upper_altitude_limit. ``action`` names the
        refused action in the log. ``altitude`` is the one of the target at
        another time than now. Without a location lock or a time there is no
        check."""
        limit, upper = self.altitude_limit(), self.upper_altitude_limit()
        if limit is None and upper is None:
            return False
        if altitude is None:
            altitude = self.altitude_deg(ra, dec)
        if altitude is None:
            return False
        if limit is not None and altitude < limit:
            level, warning = logging.INFO, _("Target too low")
            text = f"{action}: target below the altitude limit {limit:.0f}°"
        elif upper is not None and altitude > upper:
            # ERROR, so that the default log keeps it.
            level, warning = logging.ERROR, _("Target too high")
            text = f"{action}: target above the altitude limit {upper:.0f}°"
        else:
            return False
        log_position(logger, level, text, {"alt": altitude})
        self.warn(warning)
        return True

    def step_target(
        self, north: float, east: float, step_size_deg: float
    ) -> Optional[tuple[float, float]]:
        """The RA/Dec (JNow degrees) after a step of step_size_deg in the sky
        direction (north, east) from the mount position, or None without a
        position. East is +RA. An RA step grows with 1/cos(Dec)."""
        if self.current_ra is None or self.current_dec is None:
            return None
        dec = max(-90.0, min(90.0, self.current_dec + north * step_size_deg))
        cos_dec = max(math.cos(math.radians(self.current_dec)), 1e-3)
        ra = (self.current_ra + east * step_size_deg / cos_dec) % 360.0
        return ra, dec

    def _refused_while_unconnected(self) -> bool:
        """Warn and return True if PiFinder cannot send commands to the
        mount: a command with retries then fails at once."""
        if not self.mount_connected():
            self.warn(_("Mount not connected"))
            return True
        return False

    def _refused_while_parked(self) -> bool:
        """Warn and return True if the mount is parked: it does not move."""
        if self.mount_parked():
            self.warn(_("Mount parked"))
            return True
        return False

    def _limit_passed(
        self, north: float, east: float, step_size_deg: float
    ) -> Optional[tuple[str, float]]:
        """The side of the altitude limit ("below" or "above") and the
        altitude of a step that goes down to below the altitude limit, or up
        to above the maximum altitude. None for a permitted step. A step back
        to the permitted altitudes is always possible. Without a limit, a
        position, a location lock or a time, there is no check."""
        limit, highest = self.altitude_limit(), self.max_altitude()
        target = self.step_target(north, east, step_size_deg)
        if (limit is None and highest is None) or target is None:
            return None
        assert self.current_ra is not None and self.current_dec is not None
        now_alt = self.altitude_deg(*self.to_sky(self.current_ra, self.current_dec))
        new_alt = self.altitude_deg(*self.to_sky(*target))
        if now_alt is None or new_alt is None:
            return None
        if limit is not None and new_alt < min(limit, now_alt):
            return "below", new_alt
        if highest is not None and new_alt > max(highest, now_alt):
            return "above", new_alt
        return None

    def _step_past_limit(self, north: float, east: float, step_size_deg: float) -> bool:
        """Warn and return True if a step goes past an altitude limit
        (_limit_passed)."""
        passed = self._limit_passed(north, east, step_size_deg)
        if passed is None:
            return False
        side, alt = passed
        log_position(
            logger,
            logging.INFO,
            f"Step refused: {side} the altitude limit",
            {"alt": alt},
        )
        self.warn(_("Altitude limit"))
        return True

    def _rate_near_limit(
        self, north: float, east: float, rate: Optional[float]
    ) -> Optional[float]:
        """The rate for a new held arrow: ``rate``, or near an altitude limit
        the fastest slower one that has the space to stop."""
        while self._limit_passed(
            north, east, self.held_speed(rate) * self._limit_time(rate)
        ):
            slower = self._slower_rate(rate)
            if slower is None:
                break
            rate = slower
        return rate

    def note_motion(self, now: Optional[float] = None) -> None:
        """Keep the time of the last move. The main loop calls this."""
        if self.slew_active() or self._motion_started is not None:
            self._last_motion = time.monotonic() if now is None else now

    def _settled_at(self) -> float:
        """A solve with an exposure that ended after this time belongs to the
        position that the mount reports now."""
        return max(self._last_motion, self._site_changed) + self.refine_settle_s

    def refine_rounds(self) -> int:
        """The sync-and-move rounds of the current REFINE."""
        if self._refine_rounds is not None:
            return self._refine_rounds
        return self.refine_max_iterations

    def recenter_enabled(self) -> bool:
        """True when the keep centred setting is on. Override in
        subclasses."""
        return False

    def held_slew_rate(self) -> str:
        """The name of the slew rate that a held arrow uses at the current
        step, or empty. Override in subclasses."""
        return ""

    def recenter_threshold(self) -> float:
        """The distance (degrees) from the target at which a solve is off
        centre: RECENTER_TFOV_PART of the field of view."""
        if self.tfov_deg:
            return self.tfov_deg * RECENTER_TFOV_PART
        return RECENTER_DEFAULT_DEG

    def _end_recenter(self) -> None:
        """Keep centred stops for this target, until the next goto."""
        self._recenter_armed = False
        self._recenter_off = 0

    def _stop_refine(self, warning: str, distance: Optional[float] = None) -> None:
        """The refine ends without the target in the center. The status
        shows the reason until the next command. ``distance`` is the
        distance of the last plate solve from the target (degrees), or None
        without a plate solve."""
        self.warn(warning)
        self._refine_stop = RefineStop(distance)
        self.state = MountControlPhases.MOUNT_TRACKING
        logger.debug("Phase: -> MOUNT_TRACKING")

    def _warn_wrong_place(self, fault: str, distance: float) -> None:
        """Tell the user how far from the target the mount is. ``fault`` is
        FAR or WORSE. The status page explains more than the message."""
        if fault == WORSE:
            angle = f"{distance:.1f}°"
            # TRANSLATORS: three lines, at most 15 characters each (128 px).
            # A correction of the goto ended farther from the target, at this
            # distance. {angle} is for example 2.9°. "Mount setup" is a menu item.
            text = _("Correction made\nit {angle} worse\nMount setup OK?")
            detail = _("The correction made it {angle} worse.")
        else:
            angle = f"{distance:.0f}°"
            # TRANSLATORS: three lines, at most 15 characters each (128 px).
            # {angle} is for example 24°. "Mount setup" is a menu item.
            text = _("Goto ended {angle}\noff target\nMount setup OK?")
            detail = _("The goto ended {angle} from the target.")
        advice = _(
            "PiFinder stopped its corrections. Mount setup is {setup}. Is that "
            "correct? If yes, check the clutches and start the goto again."
        ).format(setup=_("Alt/Az") if self.is_altaz() else _("Equatorial"))
        self.warn(text.format(angle=angle))
        self._fault_detail = f"{detail.format(angle=angle)} {advice}"

    def _shown_refine_stop(self) -> Optional[RefineStop]:
        """The refine stop that the status shows, or None. Another state of
        the mount is more important."""
        if (
            self.state != MountControlPhases.MOUNT_TRACKING
            or self._motion_started is not None
            or self.mount_parked()
            or self.tracking_off()
        ):
            return None
        return self._refine_stop

    def _waits_to_recenter(self) -> bool:
        """The last plate solve was off centre, and keep centred acts when the
        next ones agree with it."""
        return (
            self._recenter_armed
            and self._recenter_off > 0
            and self.recenter_enabled()
            and not self.tracking_off()
        )

    def _recenter_due(self) -> bool:
        """True when the target needs a re-centre.

        That needs keep centred on, tracking on, an armed target, a mount
        that stands still, does not follow a target and is not parked,
        RECENTER_OFF_SOLVES fresh solves in a row off centre at the same
        place, and no re-centre in the last RECENTER_MIN_INTERVAL_S. A fresh
        solve has an exposure that ended refine_settle_s after the last move.
        A target past an altitude limit ends keep centred.
        """
        if (
            not self._recenter_armed
            or not self.recenter_enabled()
            or self.tracking_off()
        ):
            return False
        if (
            self.slew_active()
            or self._motion_started is not None
            or self._follow is not None
            or self.mount_parked()
            or self.target_ra is None
            or self.target_dec is None
        ):
            return False
        latest = self.latest_solve()
        if latest is None:
            return False
        ra, dec, solve_time = latest
        if (
            solve_time == self._recenter_solve
            or solve_time <= self._last_motion + self.refine_settle_s
        ):
            return False
        self._recenter_solve = solve_time
        off = angular_distance(ra, dec, self.target_ra, self.target_dec)
        if off <= self.recenter_threshold():
            self._recenter_off = 0
            return False
        last, self._recenter_place = self._recenter_place, (ra, dec)
        if angular_distance(ra, dec, *last) > RECENTER_AGREE_DEG:
            self._recenter_off = 0
        self._recenter_off += 1
        if (
            self._recenter_off < RECENTER_OFF_SOLVES
            or time.monotonic() - self._recenter_at < RECENTER_MIN_INTERVAL_S
        ):
            return False
        if self._target_past_limit("No re-centre", self.target_ra, self.target_dec):
            self._end_recenter()
            return False
        return True

    def _start_recenter(self) -> None:
        """Run one refine round on the target with the last solve."""
        logger.info(
            "Re-centre: %d solves more than %.3f° off the target",
            self._recenter_off,
            self.recenter_threshold(),
        )
        self._recenter_at = time.monotonic()
        self._recenter_off = 0
        self._refine_stop = None
        if self.state == MountControlPhases.MOUNT_DRIFT_COMPENSATION:
            self._reset_drift_compensation_data()
        assert self._recenter_solve is not None
        self._refine_after = self._recenter_solve
        self._refine_count = 0
        # The first solve is from before the move.
        self._goto_guard.reset()
        self._refine_rounds = 1
        self._sync_stale = False
        self.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE
        self.notify(_("Re-centring"))

    def check_altitude_limit(self) -> None:
        """Stop a continuous move when the mount is below the altitude limit
        and a new mount position is lower than the last one. For a mount
        above the limit, see check_altitude_ahead.

        The check runs only for a new position, and both altitudes are for
        the same time. The driver reports the position less often than the
        main loop runs. Between two reports the sky turns, so the altitude
        of the same position goes down in the west: that is not a move
        down. A fall slower than ALTITUDE_FALL_MIN_DEG_S is not a move down
        either.
        """
        if self._motion_started is None:
            self._motion_position = None
            return
        limit = self.altitude_limit()
        pointing = self.pointing()
        if limit is None or pointing is None:
            return
        now = time.monotonic()
        if self._motion_position is None:
            self._motion_position = (pointing, now)
            return
        last_pointing, last_time = self._motion_position
        if pointing == last_pointing:
            return
        self._motion_position = (pointing, now)
        alt = self.altitude_deg(*pointing)
        last = self.altitude_deg(*last_pointing)
        if alt is None or last is None:
            return
        fall = last - alt
        if alt < limit and fall > ALTITUDE_FALL_MIN_DEG_S * (now - last_time):
            self._stop_held_arrow(alt)

    def held_speed(self, rate: Optional[float]) -> float:
        """The speed (degrees per second) of a held arrow with the slew rate
        ``rate`` (0 to 1, None: the rate of the step size). Subclasses that
        know the speed override this."""
        step = self.step_size if rate is None else rate_step_deg(rate)
        return step / ALTITUDE_STOP_S

    def held_rates(self) -> list[float]:
        """The slew rates (0 to 1) of a held arrow, fastest first. Empty for a
        mount without a choice of rates. Subclasses override this."""
        return []

    def _slower_rate(self, rate: Optional[float]) -> Optional[float]:
        """The rate that follows ``rate`` when a held arrow slows down near an
        altitude limit, or None when it stops."""
        speed = self.held_speed(rate)
        if speed <= LIMIT_END_SPEED:
            return None
        for slower in self.held_rates():
            part = self.held_speed(slower)
            if LIMIT_SLOWEST_SPEED <= part <= SLOWER_RATE_PART * speed:
                return slower
        return None

    def _limit_time(self, rate: Optional[float]) -> float:
        """The time (seconds) before an altitude limit at which a held arrow
        slows down or stops. After the change to the slower rate, the mount
        needs the space to stop from that rate."""
        slower = self._slower_rate(rate)
        part = (
            0.0 if slower is None else self.held_speed(slower) / self.held_speed(rate)
        )
        return ALTITUDE_STOP_S * (1.0 + part)

    def _start_held_arrow(
        self, north: float, east: float, rate: Optional[float]
    ) -> bool:
        """Start the continuous move of a held arrow, or start it again with
        another rate."""
        if not self.start_motion(north, east, rate):
            return False
        self._held_direction, self._held_rate = (north, east), rate
        self._held_climb_rate = self._climb_direction(north, east) * self.held_speed(
            rate
        )
        return True

    def _restart_held_arrow(self, rate: Optional[float]) -> None:
        """Stop the mount and move on in the same sky direction. A driver
        ignores a second start in the direction of the move, and it reads the
        rate at the start."""
        if not self.stop_motion() or not self._start_held_arrow(
            *self._held_direction, rate
        ):
            self._stop_motion()
            self.warn(_("Mount did not move!"))

    def _climb_direction(self, north: float, east: float) -> int:
        """1 for a move in the sky direction (north, east) that goes up, -1
        for one that goes down, and 0 for one that goes almost sideways."""
        pointing = self.pointing()
        ahead = self.step_target(north, east, RATE_STEP_MIN_DEG)
        if pointing is None or ahead is None:
            return 0
        now_alt = self.altitude_deg(*pointing)
        new_alt = self.altitude_deg(*self.to_sky(*ahead))
        if now_alt is None or new_alt is None:
            return 0
        climb = new_alt - now_alt
        if abs(climb) < SIDEWAYS_CLIMB_PART * RATE_STEP_MIN_DEG:
            return 0
        return 1 if climb > 0 else -1

    def check_altitude_ahead(self) -> None:
        """Stop the mount before it goes past an altitude limit. The main
        loop calls this in every phase. A held arrow slows down before it
        stops (_slow_or_stop).

        The minimum altitude applies to a held arrow. The maximum altitude
        applies to each move, because the telescope can hit the mount: also a
        goto, a park, and a mount that tracks an object that rises.

        A mount above the limit can go down. It stops when it goes up by
        more than ALTITUDE_CLIMB_DEG from its lowest altitude above the
        limit. The STOP command ends all that moves the mount. A held arrow
        that stops below the limit needs no STOP."""
        self._note_climb_move()
        held = self._motion_started is not None and self._rotation is None
        self._near_limit = self._near_limit and held
        lowest = self.altitude_limit() if held else None
        highest = self.max_altitude()
        pointing = self.pointing()
        alt = None
        if (
            (lowest is not None or highest is not None)
            and pointing is not None
            and self.mount_connected()
            and time.monotonic() >= self._climb_check_from
            and (self.slew_active() or self.mount_tracks())
        ):
            alt = self.altitude_deg(*pointing)
        if pointing is None or alt is None:
            self._climb_from = None
            self._climb_reports = []
            return
        stop_alt = self._altitude_at_stop(
            ClimbReport(self._last_position_time, *pointing, alt)
        )
        if held:

            def past_limit(altitude: float) -> bool:
                return (lowest is not None and altitude < lowest <= alt) or (
                    highest is not None and alt <= highest < altitude
                )

            _now_alt, climb = self._held_altitude(alt)
            if past_limit(stop_alt + climb * FAST_REPORT_LEAD_S):
                self._near_limit = True
            if past_limit(stop_alt):
                self._slow_or_stop(alt)
                return
        if highest is None:
            return
        if alt <= highest or self._climb_from is None:
            self._climb_from = alt
            if alt > highest or stop_alt <= highest:
                return
        else:
            self._climb_from = min(self._climb_from, alt)
            if alt - self._climb_from <= ALTITUDE_CLIMB_DEG:
                return
        log_position(
            logger,
            logging.ERROR,
            f"Mount stops: at the maximum altitude {highest:.0f}°",
            {"alt": alt},
        )
        self.warn(_("Altitude limit"))
        self._pause_climb_check()
        self._pending.appendleft({"type": "stop_movement", "tracking_off": True})

    def _slow_or_stop(self, alt: float) -> None:
        """A held arrow comes to an altitude limit: it goes on with a slower
        rate, or it stops."""
        slower = self._slower_rate(self._held_rate)
        if slower is None:
            self._stop_held_arrow(alt)
            return
        now_alt, climb = self._held_altitude(alt)
        if self._slowed_from is not None and not self._climb_reports:
            # No report since the last change: the mount can still have the
            # speed from before it.
            climb = self._slowed_from[1]
        logger.info(
            "Altitude limit near: %.2f°/s in place of %.2f°/s",
            self.held_speed(slower),
            self.held_speed(self._held_rate),
        )
        self._slowed_from = (now_alt, climb)
        self._climb_move_at = time.monotonic()
        self._climb_reports = []
        self._restart_held_arrow(slower)

    def _stop_held_arrow(self, alt: float) -> None:
        """The altitude limit ends a held arrow in the same way as its
        release: the mount tracks on. A STOP ends the tracking of some
        mounts."""
        log_position(
            logger, logging.WARNING, "Held arrow stopped: altitude limit", {"alt": alt}
        )
        self._stop_motion()
        self.warn(_("Altitude limit"))

    def _note_climb_move(self) -> None:
        """A new move, or the end of one, has another speed than the last
        reports. A held arrow gets the check at once, also in the pause."""
        move = (self._motion_started, self.slew_target())
        if move == self._climb_move:
            return
        if self._motion_started not in (None, self._climb_move[0]):
            self._climb_check_from = 0.0
        arrow_ended = self._climb_move[0] is not None and move == (None, None)
        self._climb_move = move
        self._climb_move_at = time.monotonic()
        if arrow_ended:
            # The mount still moves until it stops. That is not a new move.
            self._climb_move_at += ALTITUDE_STOP_S
        self._climb_reports = []
        self._slowed_from = None

    def _held_altitude(self, alt: float) -> tuple[float, float]:
        """The altitude (degrees) of a held arrow now and its climb rate
        (degrees per second). ``alt`` is from the last position report.

        The speed between the last two reports counts. Before the second
        report of a move, the speed of its slew rate counts. After a change to
        a slower rate, the mount has the old speed until a report comes."""
        now, reports = time.monotonic(), self._climb_reports
        if len(reports) > 1:
            first, last = reports
            climb = (last.alt - first.alt) / (last.at - first.at)
            return last.alt + climb * (now - last.at), climb
        if reports:
            since = now - reports[0].at
            return reports[0].alt + self._held_climb_rate * since, self._held_climb_rate
        since = now - self._climb_move_at
        if self._slowed_from is not None:
            slowed_alt, climb = self._slowed_from
            return slowed_alt + climb * since, self._held_climb_rate
        return alt + self._held_climb_rate * since, self._held_climb_rate

    def _altitude_at_stop(self, report: "ClimbReport") -> float:
        """The altitude (degrees) at which the mount stands still after a
        stop command now. For a held arrow that slows down first, it is the
        altitude after that and the stop. ``report`` is the last position
        report.

        The driver reports the position less often than the main loop runs, so
        the speed between the last two reports gives the position now. A goto
        does not go past its target."""
        if not self.slew_active():
            return report.alt
        now = time.monotonic()
        reports = self._climb_reports
        last_at = reports[-1].at + CLIMB_REPORT_MIN_S if reports else 0.0
        if report.at >= max(self._climb_move_at, last_at):
            reports.append(report)
            del reports[:-2]
        if self._motion_started is not None and self._rotation is None:
            now_alt, climb = self._held_altitude(report.alt)
            return now_alt + climb * self._limit_time(self._held_rate)
        if len(reports) < 2:
            return report.alt
        first, last = reports
        part = (now - last.at + ALTITUDE_STOP_S) / (last.at - first.at)
        climbed = last.alt + part * (last.alt - first.alt)
        target = self.slew_target()
        if target is None:
            return climbed
        target_ra, target_dec = self.to_sky(*target)
        if self.is_altaz():
            # The altitude axis goes straight to the altitude of the target.
            target_alt = self.altitude_deg(target_ra, target_dec)
            return climbed if target_alt is None else min(climbed, target_alt)
        ra = last.ra + _axis_move(
            wrap180(last.ra - first.ra) * part, wrap180(target_ra - last.ra)
        )
        dec = last.dec + _axis_move(
            (last.dec - first.dec) * part, target_dec - last.dec
        )
        alt = self.altitude_deg(ra % 360.0, max(-90.0, min(90.0, dec)))
        return report.alt if alt is None else alt

    def check_report_period(self) -> None:
        """Set how often the mount reports its position: more often only
        while a held arrow is near an altitude limit. The main loop calls this
        in every phase. Subclasses with such a setting override this."""

    def _pause_climb_check(self) -> None:
        """No climb check for CLIMB_CHECK_PAUSE_S: a sync moves the reported
        position, and a mount needs time to stop."""
        self._climb_check_from = time.monotonic() + CLIMB_CHECK_PAUSE_S

    def on_manual_init(self) -> None:
        """Called when the user asks to connect/init the mount. Override in
        subclasses."""
        pass

    def close(self) -> None:
        """Release the connection when the process ends. The mount keeps
        tracking. Override in subclasses."""
        pass

    def loop_period(self) -> float:
        """Seconds between two runs of the main loop."""
        return 0.1

    def _stop_motion(self) -> None:
        if self._rotation is not None:
            self._end_rotation(ROTATION_STOPPED)
            return
        if self._motion_started is not None:
            self._motion_started = None
            if not self.stop_motion():
                self.warn(_("Move not stopped!"))

    def check_motion_timeout(self, now: Optional[float] = None) -> None:
        """Stop a continuous move that runs longer than MAX_MOTION_S, and
        check a running RA rotation. The main loop calls this in every
        phase. The time is time.monotonic(), so a clock change does not
        move the limit."""
        now = time.monotonic() if now is None else now
        if self._rotation is not None:
            self._check_rotation(now)
            return
        if (
            self._motion_started is not None
            and now - self._motion_started > MAX_MOTION_S
        ):
            logger.warning("Continuous move ran %.0f s, stopping", MAX_MOTION_S)
            self._stop_motion()
            self.warn(_("Move stopped"))

    def _move_mount_offset(
        self, north: float, east: float, step_size_deg: float
    ) -> bool:
        success = self.move_mount_offset(north, east, step_size_deg)
        if success:
            self._manual_move_done()
        return success

    def _manual_move_done(self) -> None:
        """A manual move takes the mount off the target: the phase is
        TRACKING, and drift compensation stops."""
        if self.state == MountControlPhases.MOUNT_DRIFT_COMPENSATION:
            self._reset_drift_compensation_data()
        if self.state != MountControlPhases.MOUNT_TRACKING:
            logger.debug("Phase: -> MOUNT_TRACKING due to manual movement")
        self.state = MountControlPhases.MOUNT_TRACKING
        self._last_motion = time.monotonic()
        self._moved_manually = True

    def move_mount_manual(
        self, direction: MountDirections, step_size_deg: float
    ) -> bool:
        """Move the mount manually in the specified direction by the specified step size.

        The subclass needs to return a boolean indicating success or failure,
        if the command was successfully sent.
        A failure will be reported back to the user.

        Args:
            direction: The direction to move see MountDirections and its subclasses.
            step_size_deg: Step size in degrees to move the mount.
        Returns:
            bool: True if manual movement command was successful, False otherwise.

        """
        raise NotImplementedError("This method should be overridden by subclasses.")

    def disconnect_mount(self) -> bool:
        """Safely disconnect from the mount hardware.

        The subclass needs to return a boolean indicating success or failure,
        if the command was successfully sent.
        A failure will cause the main loop to retry disconnection after a delay.
        If the mount cannot be disconnected, throw an exception to abort the process.
        This will be used to inform the user via the console queue.

        This should ideally stop any ongoing movements and release any resources, including the
        communication channel to the mount.

        Returns:
            bool: True if disconnection command was sent successfully, False otherwise.
        """
        raise NotImplementedError("This method should be overridden by subclasses.")

    #
    # Methods to be called by subclasses to inform the base class of mount state changes
    #

    def mount_current_position(self, ra_deg, dec_deg) -> None:
        """Receive the current position of the mount from subclasses.

        This method needs to be called by the subclass whenever it receives an update of the position from the mount.
        This will be used to update the target UI and show the current position to the user (i.e. update the arrow display).

        Args:
            ra_deg: Current Right Ascension in degrees.
            dec_deg: Current Declination in degrees.

        """
        logger.debug(f"Mount current position: RA={ra_deg:.4f}°, Dec={dec_deg:.4f}°")
        self.current_ra = ra_deg
        self.current_dec = dec_deg
        self._last_position_time = time.monotonic()

    def mount_target_reached(self) -> None:
        """Notification that the mount has reached the target position and stopped slewing.

        This method needs to be called by the subclass whenever it detects that the mount has reached the target position.
        This will be used to transition to the next phase in the control loop.

        """
        logger.debug(f"Mount target reached {self.state}")
        self.target_reached = True

    def mount_synced(self) -> None:
        """Notification that a sync of the mount succeeded. The mount
        status page shows its time."""
        self._synced_at = time.monotonic()
        self._pause_climb_check()

    def mount_stopped(self) -> None:
        """Notification that the mount has stopped.

        This method needs to be called by the subclass whenever it detects that the mount has stopped and is not moving anymore.
        Even if it has not reached the target position. The mount must not be tracking, too.

        This will be used to transition to the MOUNT_STOPPED phase in the control loop, regardless of the previous phase.
        """
        logger.debug("Phase: -> MOUNT_STOPPED")
        self.state = MountControlPhases.MOUNT_STOPPED

    def mount_site_changed(self, shift_deg: float) -> None:
        """Notification that the mount got a new location or time.

        The subclass calls this when it sends a location or time that
        changes the mount's frame. ``shift_deg`` is the estimate of the
        change of the reported position, in degrees.

        The mount then reports a different RA for the same sky position. A
        sync keeps the sky position in the old frame, so a sync before the
        change is now wrong by the shift. A pointing offset is wrong by the
        shift in the same way. During a goto, the refine rounds
        start again: the count goes back to zero, REFINE uses only a solve
        from after the change, and it syncs again even when that solve is
        on target.
        """
        if shift_deg <= SITE_SHIFT_RESTART_DEG:
            return
        self._site_changed = time.monotonic()
        self.events.add("site", shift=shift_deg)
        if self.state not in (
            MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE,
            MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE,
        ):
            return
        # Without the shift: from a site of 0, 0 it is the site itself.
        logger.info("Mount site changed during a goto: refine starts again")
        self._refine_count = 0
        self._sync_stale = True
        self._refine_after = max(
            self._refine_after, time.monotonic() + self.refine_settle_s
        )

    #
    # Helper methods for drift compensation
    #
    def _compute_linear_fit(
        self, x_values: list[float], y_values: list[float]
    ) -> tuple[float, float, float]:
        """Fit a straight line by least squares.

        Args:
            x_values: List of independent variable values (time).
            y_values: List of dependent variable values (RA or Dec).

        Returns:
            Tuple of (slope, intercept, slope_se). slope_se is the standard
            error of the slope from the residuals of the fit. It is
            infinite with fewer than three values.
        """
        n = len(x_values)
        if n < 3:
            return 0.0, 0.0, math.inf

        x_mean = sum(x_values) / n
        y_mean = sum(y_values) / n
        sxx = sum((x - x_mean) ** 2 for x in x_values)
        if sxx == 0:
            return 0.0, y_mean, math.inf
        sxy = sum((x - x_mean) * (y - y_mean) for x, y in zip(x_values, y_values))
        slope = sxy / sxx
        intercept = y_mean - slope * x_mean

        ss_res = sum(
            (y - (slope * x + intercept)) ** 2 for x, y in zip(x_values, y_values)
        )
        slope_se = math.sqrt(ss_res / (n - 2) / sxx)
        return slope, intercept, slope_se

    def _drift_correction(
        self, slope: float, slope_se: float, sky_scale: float
    ) -> tuple[float, float]:
        """The correction for one axis and its standard error.

        An axis gets a correction only if its slope is significant and its
        drift on the sky (slope times sky_scale) is above the floor. Else
        the correction is (0.0, 0.0).
        """
        if abs(slope) < DRIFT_SIGNIFICANCE_SE * slope_se:
            return 0.0, 0.0
        if abs(slope) * sky_scale < DRIFT_MIN_CORRECTION_DEG_S:
            return 0.0, 0.0
        return DRIFT_CORRECTION_GAIN * slope, DRIFT_CORRECTION_GAIN * slope_se

    def _reset_drift_compensation_data(self) -> None:
        """Reset drift compensation data collection and clear current drift rates."""
        self.drift_solve_times.clear()
        self.drift_solve_ra.clear()
        self.drift_solve_dec.clear()
        self.drift_rates_applied = False

    def _start_drift_window(self, changed: bool = False) -> None:
        """Clear the drift data for a new window. The new window uses only
        solves after the last solve of the old window. ``changed`` says
        that the motion of the mount changed now (new rates, a new tracking
        setting, a slew): then the new window uses only solves with an
        exposure that ended after now."""
        if self.drift_solve_times:
            self._drift_used_until = self.drift_solve_times[-1]
        if changed:
            self._drift_used_until = max(
                self._drift_used_until or 0.0, time.monotonic()
            )
        self._reset_drift_compensation_data()

    #
    # Helper methods to decorate mount control methods with state management
    #
    def status_text(self) -> str:
        """The short phase text of the status line."""
        texts = {
            MountControlPhases.MOUNT_UNKNOWN: _("Not connected"),
            MountControlPhases.MOUNT_INIT_TELESCOPE: _("Connecting"),
            MountControlPhases.MOUNT_TRACKING: _("Tracking"),
            MountControlPhases.MOUNT_STOPPED: _("Stopped"),
            MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE: _("Slewing"),
            MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE: _("Refining"),
            MountControlPhases.MOUNT_DRIFT_COMPENSATION: _("On target"),
            MountControlPhases.MOUNT_SPIRAL_SEARCH: _("Searching"),
            MountControlPhases.MOUNT_RA_ROTATION: _("Turning RA"),
            MountControlPhases.MOUNT_MODEL_BUILD: _("Model"),
            MountControlPhases.MOUNT_NEXUS_ALIGN: _("Aligning"),
        }
        if self._motion_started is not None and self._rotation is None:
            return _("Moving")
        if self.state == MountControlPhases.MOUNT_TARGET_FOLLOW and self._follow:
            return self._follow_status_text()
        if self.mount_parked():
            return _("Parked")
        refine_stop = self._shown_refine_stop()
        if refine_stop is not None:
            return refine_stop.reason()
        text = texts.get(self.state, str(self.state.name))
        if (
            self.tracking_off()
            and not self._rotation_tracking
            and self.state
            in (
                MountControlPhases.MOUNT_TRACKING,
                MountControlPhases.MOUNT_DRIFT_COMPENSATION,
            )
        ):
            text = _("No tracking")
        # The stored track rate, also while tracking is off. The tracking
        # for the RA rotations is sidereal.
        if (
            self.track_rate != track_rates.SIDEREAL
            and not self._rotation_tracking
            and self.state
            in (
                MountControlPhases.MOUNT_TRACKING,
                MountControlPhases.MOUNT_DRIFT_COMPENSATION,
            )
        ):
            text = f"{text} {track_rate_label(self.track_rate)}"
        if self.state == MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE:
            # The round that this check can start. After the last round the
            # check of its solve shows the last round.
            rounds = self.refine_rounds()
            text = f"{text} {min(self._refine_count + 1, rounds)}/{rounds}"
        if (
            self.state == MountControlPhases.MOUNT_MODEL_BUILD
            and self._build_point_number
        ):
            text = f"{text} {self._build_point_number}/{self._build_point_count}"
        return text

    def status_model(self) -> str:
        """The mount model for the status. Override in subclasses."""
        return ""

    def mount_type(self) -> str:
        """The INDI TELESCOPE_MOUNT_TYPE element of the mount ("ALTAZ",
        "EQ_FORK" or "EQ_GEM"), or "" when it is not known. Override in
        subclasses."""
        return ""

    def track_rate_in_use(self) -> str:
        """The track rate (track_rates) of the mount for the status. The
        tracking for the RA rotations is sidereal. With tracking off it is
        the stored rate (track_rate), which tracking on uses. Else it is
        the rate that the mount reports (reported_track_rate), or the
        stored rate when the mount reports none."""
        if self._rotation_tracking:
            return track_rates.SIDEREAL
        if self.tracking_off():
            return self.track_rate
        return self.reported_track_rate() or self.track_rate

    def mount_status(self, now: Optional[float] = None) -> MountStatus:
        now = time.monotonic() if now is None else now
        distance = None
        pointing = self.pointing()
        if (
            self.target_ra is not None
            and self.target_dec is not None
            and pointing is not None
        ):
            distance = angular_distance(*pointing, self.target_ra, self.target_dec)
        refine_stop = self._shown_refine_stop()
        if refine_stop is not None:
            # The mount reports that it is at the target. The plate solve
            # shows where it is.
            distance = refine_stop.distance_deg
        ra, dec = pointing if pointing is not None else (None, None)
        return MountStatus(
            phase=self.state.name,
            text=self.status_text(),
            distance_deg=distance,
            step_deg=self.step_size,
            model=self.status_model(),
            updated=now,
            error=self._last_error,
            error_count=self._error_count,
            parked=self.mount_parked(),
            slew_rate=self.held_slew_rate(),
            tracking_off=self.tracking_off()
            and not self._rotation_tracking
            and self._follow is None,
            track_rate=self.track_rate_in_use(),
            ra_deg=ra,
            dec_deg=dec,
            target_ra_deg=self.target_ra,
            target_dec_deg=self.target_dec,
            mount_type=self.mount_type(),
            rotation_id=self._rotation_id,
            rotation=(
                ROTATION_TURNING
                if self._rotation is not None
                else self._rotation_result
            ),
            altaz=self.is_altaz(),
            pier_side=self.pier_side(),
            build=self._model_build(),
            refine_stopped=refine_stop is not None,
            mount_ra_deg=self.current_ra,
            mount_dec_deg=self.current_dec,
            moving=self.slew_active(),
            event_count=self.events.count,
            position_at=self._last_position_time or None,
            synced_at=self._synced_at,
            nexus_align=self.nexus_align_status(),
            off_centre=self._waits_to_recenter(),
        )

    def start_nexus_align(self) -> None:
        """Start the alignment of a Nexus DSC. Override in subclasses."""
        self.warn(_("Only for a Nexus"))

    def nexus_align(self) -> Iterator[None]:
        """The work of MOUNT_NEXUS_ALIGN. Override in subclasses."""
        yield from ()

    def nexus_align_status(self) -> Optional[NexusAlign]:
        """The last alignment of a Nexus DSC. Override in subclasses."""
        return None

    def _model_build(self) -> Optional[ModelBuild]:
        """The last build of a point model, for the status."""
        if self.state == MountControlPhases.MOUNT_MODEL_BUILD:
            return ModelBuild(
                BUILD_RUNNING,
                self._build_point_number,
                self._build_point_count,
                self._build_ends_at,
                self._build_solved,
            )
        if not self._build_result:
            return None
        return ModelBuild(
            self._build_result,
            solved=self._build_solved,
            ended_at=self._build_ended,
            reason=self._build_reason,
        )

    def model_state(self) -> str:
        """The state of the point model (MODEL_*), empty with the setting
        off. Override in subclasses."""
        if not self.pointing_model_enabled():
            return ""
        if self._active_model() is not None:
            assert self._learner is not None
            return MODEL_READY if self._learner.ready() else MODEL_LEARNING
        location = self.site.location()
        if location is None or not location.lock:
            return MODEL_NO_LOCATION
        if self.site.datetime() is None:
            return MODEL_NO_TIME
        # The next solve is the first point.
        return MODEL_LEARNING

    def publish_status(self) -> None:
        """Write the status to the shared state when it changed (see
        STATUS_DISTANCE_PERIOD_S and STATUS_HEARTBEAT_S)."""
        now = time.monotonic()
        if (
            self._build_result
            and not self._build_ended
            and self.state != MountControlPhases.MOUNT_MODEL_BUILD
        ):
            self._build_ended = now
            self.events.add(
                "build",
                state=self._build_result,
                reason=self._build_reason or None,
                solved=self._build_solved,
                rms=self._build_rms,
            )
        status = self.mount_status(now)
        if status.error != self._fault_text:
            self._fault_text = status.error
            self._fault_at = now if status.error else None
        key = (
            status.phase,
            status.text,
            status.step_deg,
            status.model,
            status.error,
            status.error_count,
            status.parked,
            status.slew_rate,
            status.tracking_off,
            status.track_rate,
            status.mount_type,
            status.rotation_id,
            status.rotation,
            status.altaz,
            status.pier_side,
            status.build,
            status.moving,
            status.event_count,
            status.nexus_align,
            status.off_centre,
        )
        age = now - self._status_written
        # The distance changes at each position update.
        changed = status.distance_deg != self._status_distance
        position = (status.ra_deg, status.dec_deg)
        position_changed = position != self._status_position
        target = (status.target_ra_deg, status.target_dec_deg)
        target_changed = target != self._status_target
        if (
            key == self._status_key
            and not (changed and age >= STATUS_DISTANCE_PERIOD_S)
            and not (
                (position_changed or target_changed) and age >= STATUS_POSITION_PERIOD_S
            )
            and age < STATUS_HEARTBEAT_S
        ):
            return
        self.shared_state.set_mount_status(status)
        self._status_key = key
        self._status_distance = status.distance_deg
        self._status_position = position
        self._status_target = target
        self._status_written = now

    def mount_info(self) -> MountInfo:
        """The details for the mount status page. Subclasses add the
        values of the driver."""
        connected = self.state not in UNCONNECTED_STATES
        offset = None if self.sync_enabled() else self._pointing_offset
        active = self._active_model()
        model = None
        if active is not None and self._learner is not None:
            model = PointingModelInfo(
                points=active[0].points,
                rms_deg=self._learner.rms_deg(),
                tilt_deg=active[0].tilt_deg,
                cone_deg=active[0].cone,
                expected_deg=self._learner.expected_deg(),
                learned=self._learner.learned,
                track_rate_deg_s=self._model_rate_in_use(),
            )
        return MountInfo(
            connected_at=self._connected_at if connected else None,
            synced_at=self._synced_at,
            fault_at=self._fault_at,
            pointing_offset=offset,
            pointing_model=model,
            model_state=self.model_state(),
            first_slew_deg=self._first_slew_deg,
            moved_at=self._moved_at,
            moved_deg=self._moved_deg,
            fault_detail=self._fault_detail,
            tfov_deg=self.tfov_deg,
        )

    def publish_info(self, now: Optional[float] = None) -> None:
        """Write the MountInfo to the shared state when it changed. It
        reads the details at most every INFO_PERIOD_S."""
        now = time.monotonic() if now is None else now
        if now - self._info_read < INFO_PERIOD_S:
            return
        self._info_read = now
        info = self.mount_info()
        if info == self._info_written:
            return
        self.shared_state.set_mount_info(info)
        self._info_written = info

    def warn(self, text: str) -> None:
        """Show a fault on the screen and keep it for the status."""
        self._last_error, self._fault_detail = text, ""
        self._error_count += 1
        self.events.add("fault", text=text)
        self.console_queue.put(["WARNING", text])

    def notify(self, text: str) -> None:
        """Show mount control progress on the PiFinder screen."""
        self.console_queue.put(["MOUNT", text])

    def confirm(self, text: str) -> None:
        """Show that the mount accepted a user input. Each screen shows it,
        the mount page too."""
        self.console_queue.put(["CONFIRM", text])

    def _stop_mount(self) -> bool:
        """Send the stop in every phase: the phase can show STOPPED while
        the mount still moves, for example after a stop that the driver
        did not do."""
        if self.state == MountControlPhases.MOUNT_DRIFT_COMPENSATION:
            self._reset_drift_compensation_data()
        # State is set in mount_stopped() callback
        stopped = self.stop_mount()
        if stopped:
            # A stop ends a park slew: the mount is not at its park position.
            self._parked = False
            self.notify(_("Mount stopped"))
        return stopped

    def _move_mount_manual(
        self, direction: MountDirections, step_size_deg: float
    ) -> bool:
        """Convert string direction to enum and move mount manually."""
        # Convert string to enum if needed (case-insensitive)
        if isinstance(direction, str):
            direction_upper = direction.upper()
            # Try equatorial directions first
            try:
                if direction_upper == "NORTH":
                    direction = MountDirectionsEquatorial.NORTH
                elif direction_upper == "SOUTH":
                    direction = MountDirectionsEquatorial.SOUTH
                elif direction_upper == "EAST":
                    direction = MountDirectionsEquatorial.EAST
                elif direction_upper == "WEST":
                    direction = MountDirectionsEquatorial.WEST
                # Try alt-az directions
                elif direction_upper == "UP":
                    direction = MountDirectionsAltAz.UP
                elif direction_upper == "DOWN":
                    direction = MountDirectionsAltAz.DOWN
                elif direction_upper == "LEFT":
                    direction = MountDirectionsAltAz.LEFT
                elif direction_upper == "RIGHT":
                    direction = MountDirectionsAltAz.RIGHT
                else:
                    logger.warning(f"Unknown direction string: {direction}")
                    return False
            except Exception as e:
                logger.warning(f"Failed to convert direction string '{direction}': {e}")
                return False

        # A refused move has its own warning: True, so the caller adds none.
        if self._refused_while_parked():
            return True
        north, east = _DIRECTION_VECTORS.get(direction, (0.0, 0.0))
        if self._step_past_limit(north, east, step_size_deg):
            return True
        success = self.move_mount_manual(direction, step_size_deg)
        if success:
            self._manual_move_done()
            names = {
                MountDirectionsEquatorial.NORTH: _("North"),
                MountDirectionsEquatorial.SOUTH: _("South"),
                MountDirectionsEquatorial.EAST: _("East"),
                MountDirectionsEquatorial.WEST: _("West"),
                MountDirectionsAltAz.UP: _("Up"),
                MountDirectionsAltAz.DOWN: _("Down"),
                MountDirectionsAltAz.LEFT: _("Left"),
                MountDirectionsAltAz.RIGHT: _("Right"),
            }
            self.notify(f"{names.get(direction, '')} {format_step(step_size_deg)}")
        return success

    def _goto_target(self, target_ra, target_dec) -> bool:
        # The goto uses the frame of the current location and time.
        self.update_site()
        self._drop_far_shift(target_ra, target_dec)
        success = self._send_goto(
            (target_ra, target_dec), self.to_mount(target_ra, target_dec)
        )
        if success:
            self._set_track_rate(self._goto_track_rate)
            # Reset drift compensation when starting a new target acquisition
            if self.state == MountControlPhases.MOUNT_DRIFT_COMPENSATION:
                self._reset_drift_compensation_data()
            # REFINE syncs during the goto: no sync of the first solve after
            # the init.
            self._sync_after_init = None
            self._last_motion = time.monotonic()
            self.target_reached = False
            self._refine_count = 0
            self._goto_guard.new_target()
            self._refine_rounds = None
            self._sync_stale = False
            self.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE
            logger.debug(
                f"Phase: -> MOUNT_TARGET_ACQUISITION_MOVE to RA={target_ra}, DEC={target_dec}"
            )
            self.notify(_("Slewing"))
        return success

    def _set_track_rate(self, rate: str) -> None:
        """Track at this rate (track_rates). With tracking off, PiFinder
        stores the rate only: the mount gets it when tracking goes on
        (apply_tracking)."""
        if rate not in track_rates.TRACK_RATES:
            logger.warning("Unknown track rate %s", rate)
            rate = track_rates.SIDEREAL
        if self.tracking_off():
            self.track_rate = rate
            return
        self._send_track_rate(rate)

    def _send_track_rate(self, rate: str) -> None:
        """Make the mount track at this rate and store it (track_rate). A
        mount that reports this rate gets nothing. A rate that the mount
        cannot do gives a warning and the sidereal rate. The pointing model
        then starts again from this rate."""
        self._start_target_tracking()
        if self._mount_at_rate(rate) or self.apply_track_rate(rate):
            if rate != self.track_rate and rate != track_rates.SIDEREAL:
                self.notify(_("Track rate") + " " + track_rate_label(rate))
            self.track_rate = rate
            return
        self.warn(_("No such track rate"))
        if self._mount_at_rate(track_rates.SIDEREAL) or self.apply_track_rate(
            track_rates.SIDEREAL
        ):
            self.track_rate = track_rates.SIDEREAL

    def _mount_at_rate(self, rate: str) -> bool:
        """True if the mount reports that it tracks at this rate."""
        return self.reported_track_rate() == rate

    #
    # Follow of a moving target
    #

    def _trusted_time(self) -> Optional[float]:
        """Unix time from the time of PiFinder (GPS), or None without it.

        The system clock of a PiFinder without a network can be wrong by
        seconds or more, and a satellite moves a degree in one second. It
        also jumps when it gets the time from the GPS or from NTP, so the
        time between two reads comes from time.monotonic().
        """
        now = time.monotonic()
        if (
            self._clock_offset is None
            or now - self._clock_offset_time > CLOCK_REFRESH_S
        ):
            dt = self.shared_state.datetime()
            if dt is not None:
                self._clock_offset = dt.timestamp() - now
                self._clock_offset_time = now
        return None if self._clock_offset is None else now + self._clock_offset

    def _start_follow(self, command: dict) -> None:
        location = self.shared_state.location()
        if location is None or not location.lock:
            self.warn(_("No location"))
            return
        self._clock_offset = None
        now = self.clock()
        if now is None:
            self.warn(_("No time"))
            return
        try:
            target = target_follow.target_from_command(command, location)
            follow = TargetFollow(target, now)
        except (KeyError, ValueError, TypeError) as exc:
            logger.warning("Bad follow_target command: %s", exc)
            self.warn(_("Bad target data"))
            return
        meet_alt = self.meet_altitude()
        if not self._plan_meet(follow, now, meet_alt):
            return
        # The follow and its pointing offset start in the frame of the
        # current location and time. No site change comes during it.
        self.update_site()
        self._follow = follow
        self._follow_tracking_off_aim = -1
        # The follow offset is solve minus mount: the pointing offset with
        # the other sign.
        d_ra, d_dec = self._pointing_offset
        if self._active_model() is not None:
            # The offset that the model gives where the target is now.
            point = follow.point(now)
            self._drop_far_shift(point.ra, point.dec)
            mount_ra, mount_dec = self.to_mount(point.ra, point.dec)
            d_ra, d_dec = wrap180(mount_ra - point.ra), mount_dec - point.dec
        self._follow_offset = (-d_ra, -d_dec)
        self._follow_solve_time = time.monotonic()
        self._follow_motion = None
        # The follow controls the tracking. Custom track rates need tracking
        # on, also with the tracking setting off. The end of the follow
        # restores the setting.
        if self.tracking_off():
            self.set_tracking(True)
        # A follow starts from sidereal tracking: the mount leaves a lunar
        # or solar track mode.
        self._send_track_rate(track_rates.SIDEREAL)
        self._reset_drift_compensation_data()
        logger.info("Following %s", follow.name)
        self.notify(_("Follow") + " " + follow.name)
        self._follow_aim(now)
        if (
            self._follow is follow
            and follow.meet is not None
            and meet_alt > target_follow.MEET_ALT_DEG
        ):
            # The altitude limit raised the meet altitude. A CONFIRM shows
            # on every screen, the mount page too.
            self.confirm(_("Meet") + f" {follow.meet.alt:.0f}°\n" + _("Altitude limit"))

    def _plan_meet(self, follow: TargetFollow, now: float, meet_alt: float) -> bool:
        """Give a satellite below the meet altitude ``meet_alt`` its meet
        point. False, with a warning, for a target that the mount cannot
        follow now.

        A satellite at the meet altitude or higher is past its meet point.
        The meet point must be in ``max_wait_min``. A satellite that is
        higher than MIN_ALT_DEG but has no meet point gets the follow without
        one. So does a satellite with a meet point closer than the lead, at
        an altitude where a follow continues (``_follow_too_low``): the goto
        ahead by the lead is past the meet point. A satellite below
        MIN_ALT_DEG without a meet point gets no follow: the PiFinder tells
        the next pass in NEXT_PASS_HOURS. With a meet altitude above
        MEET_ALT_DEG (from the altitude limit), a higher satellite without a
        meet point also gets no follow: "Target too low".

        The first search covers only the wait. The search of NEXT_PASS_HOURS
        comes only for the text of the next pass, or for a pass that is not
        over at the end of the wait: its visible part can come later.
        """
        alt = follow.point(now).alt
        target = follow.target
        meet = None
        if isinstance(target, target_follow.SatelliteTarget) and alt < meet_alt:
            long_min = target_follow.NEXT_PASS_HOURS * 60.0
            wait_min = min(self.max_wait_min, long_min)
            item = target_follow.find_pass(target, now, wait_min, meet_alt)
            searched_min = wait_min
            if (
                item is not None
                and wait_min < long_min
                and item.set.timestamp() >= now + wait_min * 60.0 - 1.0
            ):
                item = target_follow.find_pass(target, now, long_min, meet_alt)
                searched_min = long_min
            if item is not None and (
                target_follow.meet_time(item) - now <= self.max_wait_min * 60.0
            ):
                meet = target_follow.meet_point(target, item)
            elif alt < target_follow.MIN_ALT_DEG:
                if searched_min < long_min:
                    item = target_follow.find_pass(target, now, long_min, meet_alt)
                self.warn(self._next_pass_text(item, now))
                return False
            elif meet_alt > target_follow.MEET_ALT_DEG:
                self.warn(_("Target too low"))
                return False
        if meet is not None and (
            self._follow_too_low(alt) or meet.time - now > follow.lead_s
        ):
            follow.set_meet(meet)
            log_position(
                logger,
                logging.INFO,
                f"Follow: meet {follow.name} in {meet.time - now:.0f} s",
                {"alt": meet.alt, "az": meet.az},
            )
            return True
        if alt < target_follow.MIN_ALT_DEG:
            self.warn(_("Target too low"))
            return False
        return True

    def _next_pass_text(self, item: Optional[satellites.SatPass], now: float) -> str:
        location = self.shared_state.location()
        return next_pass_text(item, now, getattr(location, "timezone", None))

    def _follow_aim(self, now: float) -> None:
        """Goto the target: ahead of it if it is fast, or to the meet point.
        An aim point past an altitude limit, at the aim time, ends the
        follow."""
        follow = self._follow
        if follow is None:
            return
        self.restore_sidereal_tracking()
        self._follow_quiet_since = None
        target = follow.aim(now)
        if self._target_past_limit(
            "Follow goto refused", target.ra, target.dec, target.alt
        ):
            self._end_follow()
            return
        self.target_ra, self.target_dec = target.ra, target.dec
        self.target_reached = False
        d_ra, d_dec = self._follow_offset
        self._follow_aim_offset = (d_ra, d_dec)
        if self._send_goto(
            (target.ra, target.dec), ((target.ra - d_ra) % 360.0, target.dec - d_dec)
        ):
            self.state = MountControlPhases.MOUNT_TARGET_FOLLOW
            # The place of a satellite in the sky depends on the site.
            log_position(
                logger,
                logging.DEBUG,
                f"Follow: aim {follow.aim_count}, lead {follow.lead_s:.0f} s",
                {"ra": target.ra, "dec": target.dec},
            )
        else:
            self.warn(_("Goto failed!"))
            self._end_follow()

    def check_follow_phase(self) -> None:
        """End a follow whose phase is gone. A lost connection, a reconnect
        after a settings change, a "Goto interrupted" and an alert of the
        driver change the phase without the end of the follow. The main
        loop calls this, so the end runs in the thread of the mount loop."""
        if (
            self._follow is not None
            and self.state != MountControlPhases.MOUNT_TARGET_FOLLOW
        ):
            logger.info("Follow ends: phase %s", self.state.name)
            self._end_follow()

    def _end_follow(self) -> None:
        follow = self._follow
        if follow is None:
            return
        logger.info("Follow of %s ends", follow.name)
        elements = follow.corrected_elements()
        if elements is not None:
            self._save_corrected(follow, elements)
        self._follow = None
        self._follow_motion = None
        # The follow moved the mount: a plate solve from before this time
        # can show another position.
        self._last_motion = time.monotonic()
        self.restore_sidereal_tracking()
        if self._follow_tracking_off or self.tracking_off():
            # Back to the tracking setting. Tracking on uses the stored
            # track rate.
            self._follow_tracking_off = False
            self.set_tracking(self.tracking_enabled())
            self._set_track_rate(self.track_rate)
        if self.state == MountControlPhases.MOUNT_TARGET_FOLLOW:
            self.state = MountControlPhases.MOUNT_TRACKING

    def _save_corrected(
        self, follow: TargetFollow, elements: satellites.SatElements
    ) -> None:
        """Store the elements with the correction of the user. The catalog
        uses them for the next follow and the next passes."""
        now = self.clock()
        if now is None:
            now = unix_time_not_for_timers()
        when = datetime.datetime.fromtimestamp(now, datetime.timezone.utc)
        logger.info(
            "Follow: %s was %+.1f s ahead of its elements. Corrected:\n%s",
            follow.name,
            follow.time_offset_s,
            elements.to_tle(),
        )
        try:
            saved = satellites.save_corrected_element(
                elements, when, self.corrected_directory
            )
        except OSError as exc:
            logger.warning("Cannot store the corrected elements: %s", exc)
            return
        self.notify(_("Saved") + " " + saved.name)

    def _follow_pointing(self) -> Optional[tuple[float, float]]:
        """Where the telescope points: the mount position plus the offset
        from the last plate solve. None without a mount position."""
        if self.current_ra is None or self.current_dec is None:
            return None
        d_ra, d_dec = self._follow_offset
        return (self.current_ra + d_ra) % 360.0, self.current_dec + d_dec

    def _position_time(self, now: float) -> float:
        """The follow time of the last mount position report."""
        if not self.current_time:
            return now
        age = time.monotonic() - self.current_time
        return now - age if 0.0 <= age <= POSITION_MAX_AGE_S else now

    def _learn_follow_offset(self) -> None:
        """Take the pointing offset from a new plate solve.

        A solve works before a pass, while the mount waits at the aim point,
        and during the follow of a slow target. During a fast pass the stars
        are streaks and no solve arrives: the last offset stays.
        """
        quiet_since = self._follow_quiet_since
        system_now = time.monotonic()
        if quiet_since is None or self.current_ra is None or self.current_dec is None:
            return
        if system_now - self._follow_offset_check < OFFSET_CHECK_S:
            return
        self._follow_offset_check = system_now
        latest = self.latest_solve()
        if latest is None:
            return
        ra, dec, solved = latest
        if solved <= self._follow_solve_time or solved < quiet_since + OFFSET_SETTLE_S:
            return
        self._follow_solve_time = solved
        offset = (
            target_follow.wrap_degrees(ra - self.current_ra),
            dec - self.current_dec,
        )
        if max(abs(offset[0]), abs(offset[1])) > OFFSET_MAX_DEG:
            logger.warning("Follow: solve is %.1f°, %.1f° from the mount", *offset)
            return
        self._follow_offset = offset
        logger.debug("Follow: pointing offset RA %+.3f° Dec %+.3f°", *offset)

    def _follow_set_rates(self, ra_rate: float, dec_rate: float) -> bool:
        """Set the track rates and note if the mount now moves slowly."""
        if not self.set_track_rates(ra_rate, dec_rate):
            return False
        if math.hypot(ra_rate, dec_rate) > OFFSET_LEARN_MAX_DEG_S:
            self._follow_quiet_since = None
        elif self._follow_quiet_since is None:
            self._follow_quiet_since = time.monotonic()
        return True

    def _follow_pass(self, point: target_follow.FollowPoint) -> None:
        """Follow with gotos, for a mount without custom rates.

        A target that is almost fixed in alt-az, as a geostationary
        satellite, stays in view with tracking off. Then a goto is necessary
        only for its small motion.
        """
        follow = self._follow
        if follow is None:
            return
        follow.stage = FollowStage.PASS
        if (
            self._follow_tracking_off_aim != follow.aim_count
            and target_follow.ground_fixed(point)
            and self.set_tracking(False)
        ):
            # Once after each goto: many drivers track again at its end.
            # The follow comes here only after the goto ended.
            self._follow_tracking_off = True
            self._follow_tracking_off_aim = follow.aim_count
            logger.info("Follow: %s is fixed in alt-az, tracking off", follow.name)

    def _follow_step(self, now: Optional[float]) -> None:
        """One step of the follow, from the phase loop (10 times a second)."""
        follow = self._follow
        if follow is None:
            self.state = MountControlPhases.MOUNT_TRACKING
            return
        if now is None:
            self.warn(_("No time"))
            self._end_follow()
            return
        self._follow_held_arrow(follow, now)
        follow.settle(now)
        # The point of the target now, computed at most once in a pass. AIM
        # and WAIT need it only for the altitude check, once per
        # RATE_UPDATE_S. TRACK checks the altitude at its rate update.
        point: Optional[target_follow.FollowPoint] = None
        if follow.stage == FollowStage.PASS or (
            follow.stage != FollowStage.TRACK and follow.alt_check_due(now)
        ):
            point = follow.point(now)
            if self._follow_set(follow, point, now):
                return
        self._learn_follow_offset()

        if follow.stage == FollowStage.AIM:
            if self.target_reached or not self.is_mount_moving():
                self.target_reached = False
                follow.slew_done(now)
                self._follow_quiet_since = time.monotonic()
                if (
                    follow.late(now)
                    and follow.aim_ra is not None
                    and follow.aim_dec is not None
                ):
                    if point is None:
                        point = follow.point(now)
                    if (
                        angular_distance(
                            point.ra, point.dec, follow.aim_ra, follow.aim_dec
                        )
                        > target_follow.TRACK_MAX_ERROR_DEG
                    ):
                        # The slew took longer than the lead and the target
                        # is far past: aim again with the measured slew time.
                        self._follow_aim(now)
            return

        if follow.stage == FollowStage.WAIT:
            if not follow.arrived(now):
                self._follow_meet_refresh(follow, now)
                return
            if point is None:
                point = follow.point(now)
            if self._follow_set_rates(point.ra_rate, point.dec_rate):
                follow.stage = FollowStage.TRACK
                follow.last_rate_update = now
            else:
                self._follow_pass(point)
            return

        pointing = self._follow_pointing()
        if follow.stage == FollowStage.TRACK:
            # Before a new aim: the aim ends the custom tracking, and with
            # it the measurement of the rate signs. A fast target with a
            # wrong sign is too far off before the next rate update.
            self.check_track_rate_signs()
            if not follow.rate_update_due(now):
                return
            # One point: the target at the time of the mount position
            # report, so the delay of the report causes no error. Its rates
            # are the track rates and its position, moved on to now, is the
            # target of the status.
            when = now if pointing is None else self._position_time(now)
            at = follow.point(when)
            if self._follow_set(follow, at, now):
                return
            ahead = now - when
            self.target_ra = (at.ra + at.ra_rate * ahead) % 360.0
            self.target_dec = at.dec + at.dec_rate * ahead
            ra_rate, dec_rate = at.ra_rate, at.dec_rate
            if pointing is not None:
                d_ra = target_follow.wrap_degrees(at.ra - pointing[0])
                d_dec = at.dec - pointing[1]
                error = angular_distance(at.ra, at.dec, *pointing)
                if error > target_follow.TRACK_MAX_ERROR_DEG:
                    logger.info("Follow: %.2f° off, aim again", error)
                    self._follow_aim(now)
                    return
                ra_rate += _follow_correction(d_ra)
                dec_rate += _follow_correction(d_dec)
            if not self._follow_set_rates(ra_rate, dec_rate):
                self._follow_pass(at)
            return

        if point is None:
            return
        self.target_ra, self.target_dec = point.ra, point.dec
        if follow.stage == FollowStage.PASS and follow.arrived(now):
            if (
                pointing is None
                and follow.aim_ra is not None
                and follow.aim_dec is not None
            ):
                pointing = (follow.aim_ra, follow.aim_dec)
            if pointing is None or angular_distance(
                point.ra, point.dec, *pointing
            ) > follow.pass_distance(point):
                self._follow_aim(now)

    def _follow_set(
        self, follow: TargetFollow, point: target_follow.FollowPoint, now: float
    ) -> bool:
        """End the follow when the target is below MIN_ALT_DEG or past an
        altitude limit, and no meet point waits for it. True when the follow
        ended."""
        highest = self.max_altitude()
        too_high = highest is not None and point.alt > highest
        if follow.meet_pending(now) or not (
            too_high or self._follow_too_low(point.alt)
        ):
            return False
        if point.alt < target_follow.MIN_ALT_DEG:
            # TRANSLATORS: the followed object is below the horizon now
            self.notify(_("{name} set").format(name=follow.name))
        else:
            self.warn(_("Altitude limit"))
        self._end_follow()
        self._stop_mount()
        return True

    def _follow_too_low(self, alt: float) -> bool:
        """True for a target altitude where a follow ends without a meet
        point: below MIN_ALT_DEG or below the altitude limit."""
        limit = self.altitude_limit()
        return alt < target_follow.MIN_ALT_DEG or (limit is not None and alt < limit)

    def _follow_meet_refresh(self, follow: TargetFollow, now: float) -> None:
        """Shortly before the meet time, goto the meet point again if a plate
        solve changed the pointing offset during the wait."""
        if (
            follow.meet_refreshed
            or not follow.meet_pending(now)
            or follow.seconds_to_arrival(now) > target_follow.MEET_REFRESH_S
        ):
            return
        follow.meet_refreshed = True
        old, new = self._follow_aim_offset, self._follow_offset
        if max(abs(new[0] - old[0]), abs(new[1] - old[1])) > (
            target_follow.MEET_REFRESH_MIN_DEG
        ):
            logger.info("Follow: goto the meet point with the new offset")
            self._follow_aim(now)

    def _follow_seen(self, follow: TargetFollow, now: float) -> None:
        """The user sees the satellite at the meet point: track it now."""
        if not follow.see_it(now):
            self.warn(_("Too early"))
            return
        logger.info("Follow: seen, %+.1f s ahead", follow.time_offset_s)
        # TRANSLATORS: The user saw the satellite; the time correction follows
        self.confirm(_("Seen") + f" {follow.time_offset_s:+.1f}s")
        self._follow_step(now)

    def _follow_nudge_command(self, command: dict, now: Optional[float]) -> None:
        """An arrow during a follow moves the path, not only the mount: the
        follow then holds the target where the user put it. During the wait
        at a meet point the first arrow says "I see it".

        A short press is one step and a hold moves the path
        (_follow_held_arrow). The keypad measures the press: it sends
        manual_movement for a short press and motion_start when the hold
        starts. A client sends motion_start, with "rate", when the press
        starts: its hold starts HOLD_START_S later, and a motion_stop before
        that time makes the press one step. A motion_start during a press
        changes only the direction. The end of a hold makes the target of
        the time offset."""
        follow = self._follow
        if follow is None or now is None:
            return
        if (
            command["type"] != "motion_stop"
            and follow.stage == FollowStage.WAIT
            and follow.meet_pending(now)
        ):
            self._follow_motion = None
            self._follow_seen(follow, now)
            return
        if command["type"] == "motion_stop":
            press, self._follow_motion = self._follow_motion, None
            if press is None:
                return
            north, east, moved_to, _started = press
            if now >= moved_to:
                follow.shift_now(now)
                return
            step_size, label = self.step_size, compass_letter(north, east)
        else:
            north, east, step_size = self._command_offset(command)
            label = command.get("label", "")
        if command["type"] == "motion_start":
            if self._follow_motion is not None:
                moved_to = self._follow_motion[2]
            else:
                moved_to = now + (HOLD_START_S if "rate" in command else 0.0)
            self._follow_motion = (north, east, moved_to, now)
            return
        follow.nudge(north * step_size, east * step_size, now)
        self._follow_nudged(follow)
        self._notify_step(label, step_size)

    def _command_offset(self, command: dict) -> tuple[float, float, float]:
        """The sky direction (north, east) and the step size of a move
        command: "offset" of manual_movement, or "north" and "east" of
        motion_start."""
        if "offset" in command:
            north, east = command["offset"]
        else:
            north, east = command["north"], command["east"]
        return north, east, command.get("step_size", self.step_size)

    def _notify_step(self, label: str, step_size: float) -> None:
        """Show the move: its name on the screen and the step size."""
        self.notify(f"{label} {format_step(step_size)}".strip())

    def _follow_held_arrow(self, follow: TargetFollow, now: float) -> None:
        """A held arrow moves the path one step size per second."""
        if self._follow_motion is None:
            return
        north, east, moved_to, started = self._follow_motion
        if now - started > MAX_MOTION_S:
            self._follow_motion = None
            follow.shift_now(now)
            return
        if now <= moved_to:
            return
        angle = self.step_size * (now - moved_to)
        follow.nudge(north * angle, east * angle, now)
        self._follow_motion = (north, east, now, started)

    def _follow_nudged(self, follow: TargetFollow) -> None:
        # The mount moves to the new path at the next rate update.
        follow.last_rate_update = 0.0
        logger.debug(
            "Follow: correction %+.1f s, across %+.3f°, N %+.3f° E %+.3f°",
            follow.time_offset_s,
            follow.cross_deg,
            follow.offset_north,
            follow.offset_east,
        )

    def _follow_status_text(self) -> str:
        follow = self._follow
        if follow is None:
            return ""
        if follow.stage == FollowStage.AIM:
            return _("Follow slew")
        correction = ""
        if abs(follow.time_offset_s) >= target_follow.MIN_TIME_OFFSET_S:
            correction = f" {follow.time_offset_s:+.1f}s"
        if follow.stage == FollowStage.WAIT:
            now = self.clock()
            seconds = 0.0 if now is None else follow.seconds_to_arrival(now)
            if follow.meet is not None and now is not None and follow.meet_pending(now):
                return meet_text(seconds, follow.meet)
            return _("Follow in") + f" {seconds:.0f}s" + correction
        if follow.stage == FollowStage.TRACK:
            return _("Follow") + correction if correction else _("Following")
        return _("Follow pass") + correction

    #
    # RA rotation for the polar alignment
    #

    def _hour_angle(self) -> Optional[float]:
        """The hour angle of the mount position in degrees, or None
        without the time, a located site or a mount position."""
        dt = self.site.datetime()
        location = self.site.location()
        if dt is None or location is None or not location.lock:
            return None
        if self.current_ra is None:
            return None
        return wrap180(local_sidereal_deg(dt, location.lon) - self.current_ra)

    def _rotation_fault(self, angle_deg: float) -> str:
        """Why the mount must not turn its RA axis by the signed angle, or
        an empty text if it can. Each text also says what the user does."""
        if self.mount_parked():
            return _("Mount parked: unpark first")
        if self.is_altaz():
            return _("Alt-az mount: turn by hand")
        if self.state in UNCONNECTED_STATES:
            return _("Mount not ready: wait")
        if (
            self.state == MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE
            or self.is_slewing()
        ):
            return _("Mount slewing: wait")
        if self.current_ra is None or self.current_dec is None:
            return _("No mount position: wait")
        hour_angle = self._hour_angle()
        if hour_angle is None:
            return _("Wait for GPS lock")
        limit = self.altitude_limit()
        min_alt = (
            RA_ROTATION_MIN_ALT_DEG
            if limit is None
            else max(RA_ROTATION_MIN_ALT_DEG, limit)
        )
        pier_side = self.pier_side()
        east_room, west_room = ra_rotation_room(
            hour_angle,
            self.current_dec,
            self.shared_state.location().lat,
            min_alt,
            pier_side,
        )
        room = east_room if angle_deg > 0 else west_room
        if room < abs(angle_deg) + RA_ROTATION_OVERSHOOT_DEG:
            if counterweight_up(hour_angle, pier_side):
                return _("Flip sides: press 5")
            return _("No room to turn: aim higher")
        return ""

    def _start_rotation(self, angle_deg: float, rotation_id: int = 0) -> None:
        """Turn the RA axis by the signed angle (positive is east). The
        sender chooses the direction; the limits are checked here."""
        self._rotation_id = rotation_id
        self._rotation_result = ROTATION_REFUSED
        size = max(RA_ROTATION_MIN_DEG, min(RA_ROTATION_MAX_DEG, abs(angle_deg)))
        angle_deg = size if angle_deg > 0 else -size
        fault = self._rotation_fault(angle_deg)
        if fault:
            logger.warning("RA rotation %+.1f° refused: %s", angle_deg, fault)
            self.warn(fault)
            return
        assert self.current_ra is not None
        # The polar alignment changes the tilt of the mount.
        self._forget_setup()
        self._start_rotation_tracking()
        if not self.start_motion(0.0, 1.0 if angle_deg > 0 else -1.0, fastest=True):
            self._rotation_result = ROTATION_FAILED
            self.restore_slew_rate()
            self.warn(_("Mount did not move!"))
            return
        self._motion_started = time.monotonic()
        self._motion_position = None
        self._rotation = RaRotation(self.current_ra, angle_deg, self.state)
        self._reset_drift_compensation_data()
        self.state = MountControlPhases.MOUNT_RA_ROTATION
        logger.info("RA rotation %+.1f° (positive is east)", angle_deg)

    def _start_rotation_tracking(self) -> None:
        """With the tracking setting off, turn tracking on for the RA
        rotations: the sky then stays still in the frame during the
        captures between them. Tracking stays on until the polar alignment
        sends end_rotation_tracking, or until a STOP, a park, a disconnect,
        a connect or a change of the tracking setting. The mount tracks at
        the sidereal rate, also when the stored track rate (track_rate) is
        another one: the stored rate stays for the next tracking on."""
        if self._rotation_tracking or not self.tracking_off():
            return
        if not self.set_tracking(True):
            logger.warning("Tracking for the RA rotations not sent")
            return
        if not (
            self._mount_at_rate(track_rates.SIDEREAL)
            or self.apply_track_rate(track_rates.SIDEREAL)
        ):
            logger.warning("Sidereal rate for the RA rotations not sent")
        self._rotation_tracking = True
        logger.info("Tracking on for the RA rotations")
        self.notify(_("Tracking on"))

    def _end_rotation_tracking(self) -> None:
        """End the tracking of _start_rotation_tracking. A connected mount
        that is not parked gets the tracking setting again."""
        if not self._rotation_tracking:
            return
        self._rotation_tracking = False
        if self.mount_connected() and not self.mount_parked():
            logger.info("Tracking for the RA rotations ends")
            self.set_tracking(self.tracking_enabled())

    def _end_rotation(self, result: str) -> None:
        """End the rotation with a result. Stop the motion if it still
        runs, and set the slew rate from before the rotation again. The
        phase returns to the one before the rotation."""
        rotation = self._rotation
        if rotation is None:
            return
        self._rotation = None
        self._rotation_result = result
        self._motion_started = None
        if rotation.stopped_at is None and not self.stop_motion():
            # The last option: abort all motion of the mount.
            self.warn(_("Move not stopped!"))
            self.stop_mount()
        self.restore_slew_rate()
        if self.state == MountControlPhases.MOUNT_RA_ROTATION:
            # The rotation took the mount off a goto target, so drift
            # compensation and refine do not continue.
            if rotation.previous == MountControlPhases.MOUNT_STOPPED:
                self.state = MountControlPhases.MOUNT_STOPPED
            else:
                self.state = MountControlPhases.MOUNT_TRACKING
        logger.info("RA rotation ended: %s", result)

    def _check_rotation(self, now: float) -> None:
        """Stop the rotation at the angle, on a fault, or when the phase
        changed. Then wait until the mount is still. This does not depend
        on the phase."""
        rotation = self._rotation
        if rotation is None:
            return
        if self.state != MountControlPhases.MOUNT_RA_ROTATION:
            logger.warning("Phase %s during the RA rotation", self.state.name)
            self._end_rotation(ROTATION_STOPPED)
            return
        if self.current_ra is None:
            self._end_rotation(ROTATION_STALE)
            self.warn(_("No mount position"))
            return
        if rotation.stopped_at is not None:
            if abs(wrap180(self.current_ra - rotation.still_ra)) > (
                RA_ROTATION_STILL_DEG
            ):
                rotation.still_ra = self.current_ra
                rotation.still_since = now
            if now - rotation.still_since >= RA_ROTATION_STILL_S:
                self._end_rotation(ROTATION_DONE)
            elif now - rotation.stopped_at > RA_ROTATION_STILL_TIMEOUT_S:
                logger.warning("The mount still moves after the stop")
                self._end_rotation(ROTATION_TIMEOUT)
                self.warn(_("Mount not still"))
                self.stop_mount()
            return
        started = now if self._motion_started is None else self._motion_started
        direction = 1.0 if rotation.angle_deg > 0 else -1.0
        turned = direction * wrap180(self.current_ra - rotation.start_ra)
        if turned >= abs(rotation.angle_deg):
            logger.info("RA rotation reached %.1f°", turned)
            self._motion_started = None
            rotation.stopped_at = now
            rotation.still_ra = self.current_ra
            rotation.still_since = now
            if not self.stop_motion():
                self._end_rotation(ROTATION_FAILED)
                self.warn(_("Move not stopped!"))
                self.stop_mount()
        elif turned <= -RA_ROTATION_WRONG_WAY_DEG:
            logger.warning("RA rotation went the wrong way: %.1f°", turned)
            self._end_rotation(ROTATION_FAILED)
            self.warn(_("Wrong RA direction"))
        elif now - max(self._last_position_time, started) > RA_ROTATION_STALE_S:
            logger.warning("No mount position during the RA rotation")
            self._end_rotation(ROTATION_STALE)
            self.warn(_("No mount position"))
        elif now - started > RA_ROTATION_TIMEOUT_S:
            logger.warning("RA rotation stopped after %.0f s", now - started)
            self._end_rotation(ROTATION_TIMEOUT)
            self.warn(_("Rotation too slow"))

    #
    # Shared logic and main loop
    #

    def set_mount_step_size(self, step_size_deg: float) -> bool:
        """Set the mount's step size for manual movements.

        The subclass needs to return a boolean indicating success or failure,
        if the command was successfully sent.
        A failure will be reported back to the user.

        Args:
            step_size_deg: The new step size to set (degrees)

        Returns:
            bool: True if setting step size was successful, False otherwise.
        """
        self.step_size = step_size_deg
        return True

    def get_mount_step_size(self) -> float:
        """Get the current mount's step size for manual movements.

        Returns:
            float: The current step size (degrees).
        """
        return self.step_size

    def spiral_search(
        self, center_position_radec, max_radius_deg, step_size_deg
    ) -> None:
        """Commands the mount to perform a spiral search around the center position."""
        raise NotImplementedError("Not yet implemented.")

    def reload_settings(self) -> None:
        """Apply changed settings. Override in subclasses that have any."""
        pass

    def update_site(self) -> None:
        """Send a changed location or time to the mount.

        The base class calls this before a goto, before each refine sync
        and at the start of a follow, so these use the frame of the
        current location and time. The gotos inside a follow do not call
        it, and a subclass sends no change while a follow runs. A subclass
        that sends a change calls mount_site_changed(). Default
        implementation does nothing.
        """
        pass

    def _sync_before_goto(self) -> None:
        """Sync the mount (align) to a plate solve that is at most
        GOTO_SYNC_MAX_AGE_S old, so the goto starts from where the telescope
        points. With the sync setting off, this sets the pointing offset.
        Nothing while the mount moves, or with a solve whose exposure
        ended less than refine_settle_s after the last move or the last change
        of the location or time: that solve does not belong to the position
        that the mount reports now. A failed sync does not stop the
        goto: REFINE corrects the position at the end of the slew."""
        if self.slew_active() or self._motion_started is not None:
            logger.debug("No sync before the goto: the mount moves")
            return
        latest = self.latest_solve()
        if latest is None:
            logger.debug("No sync before the goto: no solve")
            return
        ra, dec, solve_time = latest
        if solve_time <= self._settled_at():
            logger.debug("No sync before the goto: the solve is before the last move")
            return
        age = time.monotonic() - solve_time
        if age > GOTO_SYNC_MAX_AGE_S:
            logger.debug("No sync before the goto: the solve is %.1f s old", age)
            return
        if self.align(ra, dec):
            logger.info("Aligned to the solve before the goto")
        else:
            logger.warning("Align before the goto failed")

    def _aligned_text(self) -> str:
        """The mount message after a sync, or after a new pointing offset
        with the sync setting off."""
        return _("Mount synced") if self.sync_enabled() else _("Offset set")

    def _sync_first_solve(self) -> None:
        """Sync the mount (align) once to the first plate solve after a good
        init, while the mount does not move. With the sync setting off, this
        sets the pointing offset."""
        if (
            self._sync_after_init is None
            or self.slew_active()
            or self._motion_started is not None
            or self.mount_parked()
        ):
            return
        latest = self.latest_solve()
        if latest is None or latest[2] <= self._sync_after_init:
            return
        self._sync_after_init = None
        ra, dec, _solve_time = latest
        # The sync uses the frame of the current location and time.
        self.update_site()
        if self.align(ra, dec):
            logger.info("Aligned to the first solve after the connect")
            self.notify(self._aligned_text())
        else:
            logger.warning("Align to the first solve after the connect failed")
            self.warn(self._align_fault())

    def latest_solve(self) -> Optional[tuple[float, float, float]]:
        """The last plate solve of the aligned axis, in JNow degrees.

        Returns (ra_deg, dec_deg, exposure_end) or None. Only a camera solve
        counts, never an IMU estimate. Mounts use the coordinates of date,
        so the J2000 solve is converted with the current datetime. The
        conversion changes by less than 0.2" in a day, so it runs one time
        for each solve and date.
        """
        solution = self.shared_state.solution()
        if solution is None or solution.last_solve_success is None:
            return None
        solve = solution.pointing.aligned.solve
        if solve is None:
            return None
        dt = self.site.datetime()
        if dt is None:
            return None
        key = (solve.RA, solve.Dec, dt.date())
        if key != self._solve_key:
            self._solve_jnow = calc_utils.j2000_to_jnow(solve.RA, solve.Dec, dt)
            self._solve_key = key
        ra, dec = self._solve_jnow
        return ra, dec, solution.last_solve_success

    def periodic_mount_task(self) -> None:
        """Periodic task called every 5 seconds from the main loop.

        Override in subclasses to add periodic tasks (e.g., syncing location/time).
        Default implementation does nothing.
        """
        pass

    def _process_command(
        self, command, retry_count: int = 3, delay: float = 2.0
    ) -> Generator:
        """Process a command received from the mount queue.
        This is a generator function that yields control back to the main loop to allow for mount state processing and retries.
        This function does not call mount control methods directly, but calls internal helper functions that in addition manage state.
        The only exception is when retrying failed and we need to change the state to MOUNT_INIT_TELESCOPE or MOUNT_STOPPED.
        """

        self.events.add_command(command["type"])
        # Any other command ends a continuous move first. Every command
        # ends an RA rotation.
        if command["type"] not in ("motion_start", "motion_stop"):
            self._stop_motion()
        if command["type"] in RECENTER_ENDING_COMMANDS:
            self._end_recenter()
            self._refine_stop = None
        if self._follow is not None and command["type"] in FOLLOW_NUDGE_COMMANDS:
            self._follow_nudge_command(command, self.clock())
            return
        # A command that moves the mount, or stops it, ends a follow.
        if command["type"] not in FOLLOW_KEEPING_COMMANDS:
            self._end_follow()

        # Process the command based on its type
        if command["type"] == "motion_start":
            self._stop_motion()
            if self._refused_while_parked():
                return
            rate = command.get("rate")
            # The step of the move: the slew rate of a client sets it. A
            # continuous move that goes past an altitude limit in this step
            # does not start.
            north, east = command["north"], command["east"]
            step = self.step_size if rate is None else rate_step_deg(rate)
            if self.continuous_motion():
                rate = self._rate_near_limit(north, east, rate)
                # The mount needs this much to stop again.
                step = self.held_speed(rate) * self._limit_time(rate)
            if self._step_past_limit(north, east, step):
                return
            if not self.continuous_motion():
                # One step in the sky direction instead (see
                # continuous_motion).
                if not self._move_mount_offset(north, east, step):
                    self.warn(_("Mount did not move!"))
            elif self._start_held_arrow(north, east, rate):
                self._motion_started = time.monotonic()
                self._motion_position = None
                self._manual_move_done()
            else:
                self.warn(_("Mount did not move!"))

        elif command["type"] == "motion_stop":
            self._stop_motion()

        elif command["type"] == "exit":
            # run() stops a move and a slew on the way out (shutdown).
            logger.info("Mount control exiting on command.")
            sys.exit(0)

        elif command["type"] == "stop_movement":
            logger.debug("Mount: stop command received")
            # After a STOP only a user command reaches the mount: no sync
            # of the first solve.
            self._sync_after_init = None
            if self.state == MountControlPhases.MOUNT_INIT_TELESCOPE:
                # STOP also ends a connect, also between its attempts: run()
                # closed the INIT step, and it must not start again.
                logger.info("Mount connect ended by STOP")
                self.state = MountControlPhases.MOUNT_UNKNOWN
            if self.state == MountControlPhases.MOUNT_NEXUS_ALIGN:
                # No driver is connected, and the telescope moves by hand.
                logger.info("Nexus alignment ended by STOP")
                self.state = MountControlPhases.MOUNT_UNKNOWN
                return
            if not self.mount_connected():
                self.warn(_("Mount not connected"))
                return
            while retry_count > 0 and not self._stop_mount():
                # Wait for delay before retrying
                start_time = time.monotonic()
                while time.monotonic() - start_time <= delay:
                    yield
                retry_count -= 1
                if retry_count == 0:
                    # No new connect: it would start tracking. The user
                    # connects again with Connect.
                    logger.error("Failed to stop mount after retrying.")
                    self.warn(_("Cannot stop mount!"))
                    self.state = MountControlPhases.MOUNT_UNKNOWN
                else:
                    logger.warning(
                        "Retrying to stop mount. Attempts left: %d", retry_count
                    )
                    yield
            # A STOP ends the tracking for the RA rotations.
            self._end_rotation_tracking()
            if command.get("tracking_off"):
                # Some drivers keep tracking after a stop. The next goto
                # starts the tracking again.
                self.set_tracking(False)

        elif command["type"] == "sync":
            logger.debug("Mount: sync command received")
            # A parked mount gets no sync: it does not point at the sky.
            if self._refused_while_unconnected() or self._refused_while_parked():
                return
            if "ra" in command:
                sync_ra = command["ra"]
                sync_dec = command["dec"]
            else:
                # Sync to the last plate solve.
                latest = self.latest_solve()
                if latest is None:
                    self.warn(_("No solve"))
                    return
                sync_ra, sync_dec, _solve_time = latest
            if not self.sync_enabled():
                # No sync: the position sets the pointing offset.
                if self.align(sync_ra, sync_dec):
                    self._sync_after_init = None
                    self.notify(self._aligned_text())
                else:
                    self.warn(self._align_fault())
                return
            logger.debug(f"Mount: Syncing - RA={sync_ra}, DEC={sync_dec}")
            while retry_count > 0 and not self.sync_mount(sync_ra, sync_dec):
                # Wait for delay before retrying
                start_time = time.monotonic()
                while time.monotonic() - start_time <= delay:
                    yield
                retry_count -= 1
                if retry_count == 0:
                    logger.error("Failed to sync mount after retrying.")
                    self.warn(_("Cannot sync mount!"))
                    self.state = MountControlPhases.MOUNT_UNKNOWN
                else:
                    logger.warning(
                        "Retrying to sync mount. Attempts left: %d", retry_count
                    )
                    yield
            if retry_count > 0:
                self._sync_after_init = None
                self.notify(_("Mount synced"))

        elif command["type"] == "follow_target":
            if self._refused_while_unconnected() or self._refused_while_parked():
                return
            self._start_follow(command)

        elif command["type"] == "set_track_rate":
            rate = command.get("rate", track_rates.SIDEREAL)
            if self.mount_parked() and rate in track_rates.TRACK_RATES:
                # A parked mount does not track: it gets the rate at its
                # unpark (apply_tracking).
                self.track_rate = rate
            else:
                self._set_track_rate(rate)

        elif command["type"] == "rotate_ra":
            self._start_rotation(float(command["angle_deg"]), int(command.get("id", 0)))

        elif command["type"] == "build_model":
            if self._refused_while_unconnected() or self._refused_while_parked():
                return
            self._start_model_build()

        elif command["type"] == "align_nexus":
            self.start_nexus_align()

        elif command["type"] == "end_rotation_tracking":
            self._end_rotation_tracking()

        elif command["type"] == "goto_target":
            logger.debug("Mount: goto_target command received")
            if self._refused_while_unconnected() or self._refused_while_parked():
                return
            self._goto_track_rate = command.get("track_rate", track_rates.SIDEREAL)
            target_ra, target_dec = command["ra"], command["dec"]
            if command.get("epoch") == "J2000":
                # Catalog coordinates: the mount uses coordinates of date.
                dt = self.shared_state.datetime()
                if dt is None:
                    self.warn(_("No time"))
                    return
                target_ra, target_dec = calc_utils.j2000_to_jnow(
                    command["ra"], command["dec"], dt
                )
            if self._target_past_limit("Goto refused", target_ra, target_dec):
                return
            self.target_ra, self.target_dec = target_ra, target_dec
            logger.debug(
                f"Mount: Goto target - RA={self.target_ra}, DEC={self.target_dec}"
            )
            # The sync uses the frame of the current location and time.
            self.update_site()
            self._sync_before_goto()
            retry_stop = retry_count  # store for later waits
            while retry_count > 0 and not self._goto_target(
                self.target_ra, self.target_dec
            ):
                # Wait for delay before retrying
                start_time = time.monotonic()
                while time.monotonic() - start_time <= delay:
                    yield
                retry_count -= 1
                if retry_count == 0:
                    logger.error("Failed to command mount to move to target.")
                    self.warn(_("Goto failed!"))
                    # Try to stop the mount.
                    logger.warning(
                        f"Stopping mount after failed goto_target. {retry_stop} retries"
                    )
                    stop_mount_cmd = self._process_command(
                        {"type": "stop_movement"}, retry_stop, delay
                    )
                    yield from stop_mount_cmd
                else:
                    logger.warning(
                        "Retrying to move mount to target. Attempts left: %d",
                        retry_count,
                    )
                    yield

        elif command["type"] == "manual_movement" and "offset" in command:
            # A move in any sky direction: (north, east) parts of a unit
            # vector, from the eyepiece view. "label" names it on screen.
            north, east, step_size = self._command_offset(command)
            if self._refused_while_parked() or self._step_past_limit(
                north, east, step_size
            ):
                return
            if not self._move_mount_offset(north, east, step_size):
                logger.warning("Mount: Manual movement failed")
                self.warn(_("Mount did not move!"))
            else:
                self._notify_step(command.get("label", ""), step_size)

        elif command["type"] == "manual_movement":
            logger.debug("Mount: manual_movement command received")
            direction = command["direction"]
            step_size = command.get("step_size", self.step_size)
            logger.debug(
                f"Mount: Manual movement - direction={direction}, step_size={step_size:.5f}°"
            )
            # Not retrying these.
            if not self._move_mount_manual(direction, step_size):
                logger.warning("Mount: Manual movement failed")
                self.warn(_("Mount did not move!"))

        elif command["type"] == "set_step_size":
            logger.debug("Mount: set_step_size command received")
            # The field of view of the step, for keep centred.
            if command.get("tfov"):
                self.tfov_deg = command["tfov"]
            step_size = command["step_size"]
            if step_size < 1 / 3600 or step_size > 10.0:
                self.warn(_("Step size wrong"))
                logger.warning(
                    "Mount: Step size out of range - %.5f degrees", step_size
                )
                if step_size < 1 / 3600:
                    self.set_mount_step_size(1 / 3600)
                else:
                    self.set_mount_step_size(10.0)
                logger.debug(
                    "Mount: Step size set to limit %.5f degrees",
                    self.get_mount_step_size(),
                )
            else:
                if not self.set_mount_step_size(step_size):
                    self.warn(_("Cannot set step size!"))
                else:
                    self.step_size = step_size
                    logger.debug("Mount: Step size set to %.5f degrees", self.step_size)

        elif command["type"] == "reduce_step_size":
            logger.debug("Mount: reduce_step_size command received")
            self.step_size = max(
                1 / 3600, self.step_size / 2
            )  # Minimum step size of 1 arcsec
            logger.debug(
                "Mount: Reduce step size - new step size = %.5f degrees",
                self.get_mount_step_size(),
            )
            self.notify(_("Step") + " " + format_step(self.step_size))

        elif command["type"] == "increase_step_size":
            logger.debug("Mount: increase_step_size command received")
            self.step_size = min(
                10.0, self.step_size * 2
            )  # Maximum step size of 10 degrees
            logger.debug(
                "Mount: Increase step size - new step size = %.5f degrees",
                self.step_size,
            )
            self.notify(_("Step") + " " + format_step(self.step_size))

        elif command["type"] == "spiral_search":
            logger.debug("Mount: spiral_search command received")
            raise NotImplementedError("Spiral search not yet implemented.")

        elif command["type"] == "reload_config":
            logger.debug("Mount: reload_config command received")
            self.reload_settings()

        elif command["type"] == "park":
            logger.debug("Mount: park command received")
            if not self.mount_connected():
                self.warn(_("Mount not connected"))
            elif not self.can_park():
                self.warn(_("Mount has no park"))
            elif self.park_mount():
                logger.info("Mount parks")
                # The unpark applies the tracking setting.
                self._rotation_tracking = False
                self._reset_drift_compensation_data()
                self._parked = True
                self._sync_after_init = None
                self.state = MountControlPhases.MOUNT_STOPPED
                self.notify(_("Parking"))
            else:
                self.warn(_("Cannot park"))

        elif command["type"] == "unpark":
            logger.debug("Mount: unpark command received")
            if not self.mount_connected():
                self.warn(_("Mount not connected"))
            elif self.unpark_mount():
                logger.info("Mount unparked")
                self._parked = False
                self._last_motion = time.monotonic()
                self.state = MountControlPhases.MOUNT_TRACKING
                self.notify(_("Unparked"))
            else:
                self.warn(_("Cannot unpark"))

        elif command["type"] == "init":
            logger.debug("Mount: init command received")
            self.on_manual_init()
            # Sync to the last plate solve after the init, if there is one.
            latest = self.latest_solve()
            if latest is not None:
                self.init_solve_ra, self.init_solve_dec, _solve_time = latest
            # Set state to MOUNT_INIT_TELESCOPE to trigger re-initialization
            self.state = MountControlPhases.MOUNT_INIT_TELESCOPE

    def _retry(
        self,
        action: Callable[[], bool],
        attempts: int,
        delay: float,
        label: str,
        while_phase: Optional[MountControlPhases] = None,
    ) -> Generator[None, None, bool]:
        """Try action up to attempts times, yielding for delay seconds between
        attempts. Stops early and returns False if self.state leaves
        while_phase."""
        for remaining in range(attempts - 1, -1, -1):
            if while_phase is not None and self.state != while_phase:
                return False
            if action():
                return while_phase is None or self.state == while_phase
            if remaining == 0:
                return False
            logger.warning("Retrying %s. Attempts left: %d", label, remaining)
            deadline = time.monotonic() + delay
            while time.monotonic() <= deadline:
                if while_phase is not None and self.state != while_phase:
                    return False
                yield
        return False

    def _process_phase(
        self, retry_count: int = 3, delay: float = 1.0
    ) -> Iterator[None]:
        """Command the mount based on the current phase

        This is a generator function that yields control back to the main loop to allow for processing of UI commands
        """

        if self.state != MountControlPhases.MOUNT_TRACKING:
            self._moved_manually = False
        if self.state == MountControlPhases.MOUNT_UNKNOWN:
            # Do nothing, until we receive a command to initialize the mount.
            return
        if self.state == MountControlPhases.MOUNT_INIT_TELESCOPE:
            # A connect tracks at the fixed rate of the track rate setting,
            # or at the sidereal rate (init_mount applies the tracking
            # setting with this rate).
            self.track_rate = self.connect_track_rate()
            # The connect applies the tracking setting.
            self._rotation_tracking = False
            self.init_interrupted = False
            self.init_final = False
            # With the sync setting off, the connect sends no sync: the first
            # solve after it sets the pointing offset.
            syncs = self.sync_enabled()
            while retry_count > 0 and not self.init_mount(
                solve_ra_deg=self.init_solve_ra if syncs else None,
                solve_dec_deg=self.init_solve_dec if syncs else None,
            ):
                if self.init_interrupted:
                    # A stop, exit or settings change waits: it decides
                    # what comes next.
                    logger.info("Mount connect ended by a command")
                    if (
                        self.state == MountControlPhases.MOUNT_INIT_TELESCOPE
                        and not self._settings_change_waits()
                    ):
                        self.state = MountControlPhases.MOUNT_UNKNOWN
                    return
                if self.init_final:
                    retry_count = 1
                start_time = (
                    time.monotonic()
                )  # Used for determining timeouts for retries.
                # Wait before retrying. A command can end the connect
                # during the wait.
                init = MountControlPhases.MOUNT_INIT_TELESCOPE
                while time.monotonic() - start_time <= self.connect_retry_delay_s:
                    yield
                    if self.state != init:
                        return
                retry_count -= 1
                if retry_count <= 0:
                    logger.error("Failed to initialize mount.")
                    self.warn(self._last_error or _("Mount no init!"))
                    self.state = MountControlPhases.MOUNT_UNKNOWN
                    if not self.disconnect_mount():
                        logger.error("Failed to disconnect mount.")
                        self.warn(_("Disconnect mount!"))
                    return
                else:
                    logger.warning(
                        "Retrying mount initialization. Attempts left: %d", retry_count
                    )
                    yield
                    if self.state != init:
                        return
            # Clear the init solve coordinates after successful initialization
            self.init_solve_ra = None
            self.init_solve_dec = None
            # A new connect starts without an offset, and with the stored
            # pointing model.
            self._pointing_offset = (0.0, 0.0)
            self._load_model()
            self.state = MountControlPhases.MOUNT_TRACKING
            logger.debug("Phase: -> MOUNT_TRACKING")
            self._last_error = ""
            self._refine_stop = None
            self._connected_at = time.monotonic()
            self.events.add("connect", model=self.status_model())
            # The first plate solve after this time syncs the mount.
            self._sync_after_init = time.monotonic()
            self._end_recenter()
            self.notify(_("Mount connected"))
            return

        elif (
            self.state == MountControlPhases.MOUNT_STOPPED
            or self.state == MountControlPhases.MOUNT_TRACKING
        ):
            # Sync once to the first solve after the connect. Then wait for
            # a user command, for example a goto. A tracking mount can still
            # keep a goto target centred.
            self._sync_first_solve()
            if self.state == MountControlPhases.MOUNT_TRACKING:
                self._learn_from_manual_move()
                if self._recenter_due():
                    self._start_recenter()
            return

        elif self.state == MountControlPhases.MOUNT_TARGET_FOLLOW:
            self._follow_step(self.clock())
            return

        elif self.state == MountControlPhases.MOUNT_RA_ROTATION:
            # check_motion_timeout watches the rotation in every phase.
            return

        elif self.state == MountControlPhases.MOUNT_NEXUS_ALIGN:
            yield from self.nexus_align()
            return

        elif self.state == MountControlPhases.MOUNT_MODEL_BUILD:
            try:
                yield from self._build_model()
            except WrongPlaceError as e:
                logger.error("Pointing model: a goto ended %.1f° off", e.distance)
                self._build_result = BUILD_FAILED
                self._build_reason = _("Mount setup OK?")
                self._warn_wrong_place(e.fault, e.distance)
                self.state = MountControlPhases.MOUNT_TRACKING
            return

        elif self.state == MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE:
            # Wait for mount to reach target
            if self.target_reached:
                logger.debug("Phase: -> MOUNT_TARGET_ACQUISITION_REFINE")
                self.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE
                self._refine_after = time.monotonic() + self.refine_settle_s
                self.target_reached = False
                self.notify(_("Target reached"))
                return
            # If mount is stopped during move, self.state will be changed to MOUNT_STOPPED by the command.

            if not self.is_mount_moving():
                logger.warning(
                    "Phase: Mount is not moving but has not reached target, assuming Refinement needed."
                )
                self.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE
                self._refine_after = time.monotonic() + self.refine_settle_s
                return

        elif self.state == MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE:
            # Mount should not be moving in this state:
            if self.is_mount_moving():
                self.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE
                logger.debug(
                    "Phase: -> MOUNT_TARGET_ACQUISITION_MOVE (mount was still moving)"
                )
                return

            # A new location or time now moves _refine_after (see
            # mount_site_changed), so the sync below is in the new frame.
            self.update_site()

            # Wait for a plate solve taken after the mount settled and
            # after the last change of the mount's location or time.
            wait_start = time.monotonic()
            solve = self.latest_solve()
            while solve is None or solve[2] < self._refine_after:
                if self.is_mount_moving():
                    # A solve taken now would have slew blur, or be at the
                    # wrong place.
                    self.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE
                    logger.debug("Phase REFINE: mount moves, back to MOVE")
                    return
                if self.state != MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE:
                    logger.debug(
                        "PHASE REFINE: State changed to %s, aborting wait for solve.",
                        self.state,
                    )
                    return
                if time.monotonic() - wait_start > self.refine_solve_timeout_s:
                    logger.error(
                        "Phase REFINE: no solve after the move (round %d).",
                        self._refine_count,
                    )
                    if self._refine_count > 0 and not self._sync_stale:
                        # An earlier round synced the mount to a solve: the
                        # mount points near the target.
                        self._stop_refine(_("Refine stopped: no plate solve"))
                    else:
                        self._stop_refine(_("Solve failed!"))
                    return
                yield
                solve = self.latest_solve()

            if self.state != MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE:
                # A command changed the phase during the wait for the solve.
                return

            solve_ra, solve_dec, _solve_time = solve
            assert self.target_ra is not None and self.target_dec is not None
            off_target = angular_distance(
                solve_ra, solve_dec, self.target_ra, self.target_dec
            )
            logger.debug(
                "Phase REFINE: solve RA=%f Dec=%f, %f degrees off the target",
                solve_ra,
                solve_dec,
                off_target,
            )
            if self._refine_count == 0 and self._refine_rounds is None:
                self._first_slew_deg = off_target
            if self._sync_stale:
                # The location or the time of the mount changed.
                self._goto_guard.reset()
            if fault := self._goto_guard.fault(off_target):
                logger.error("Phase REFINE: wrong place, %.1f° off", off_target)
                self._warn_wrong_place(fault, off_target)
                self._refine_stop = RefineStop(off_target)
                self.state = MountControlPhases.MOUNT_TRACKING
                self._end_recenter()
                return
            if off_target <= REFINE_ON_TARGET_DEG and not self._sync_stale:
                # The angle on the sky: an RA difference near a pole is a
                # small angle.
                logger.info(
                    "Phase REFINE: Target acquired within %.2f degrees, starting drift compensation.",
                    REFINE_ON_TARGET_DEG,
                )
                # A goto that needs no correction is a point of the model too.
                self._align_model(solve_ra, solve_dec)
                self.state = MountControlPhases.MOUNT_DRIFT_COMPENSATION
                self._start_target_tracking()
                # Reset drift compensation data when entering this phase
                self._reset_drift_compensation_data()
                # Keep centred watches this target from now on, while the
                # mount tracks. A lunar or solar track rate moves the target
                # off its goto position.
                self._recenter_armed = (
                    self.track_rate == track_rates.SIDEREAL and not self.tracking_off()
                )
                self._recenter_off = 0
                self.notify(_("On target"))
                return
            elif (
                self._refine_count >= self.refine_rounds()
                and self._refine_rounds is not None
                and angular_distance(
                    solve_ra, solve_dec, self.target_ra, self.target_dec
                )
                <= self.recenter_threshold()
            ):
                # A re-centre round that ends inside the threshold: the
                # target is centred again, and keep centred goes on.
                logger.info("Phase REFINE: re-centred")
                self.state = MountControlPhases.MOUNT_DRIFT_COMPENSATION
                self._start_target_tracking()
                self._reset_drift_compensation_data()
                self._recenter_off = 0
                return
            elif self._refine_count >= self.refine_rounds():
                logger.warning(
                    "Phase REFINE: still off target after %d refinements.",
                    self._refine_count,
                )
                self._stop_refine(
                    # TRANSLATORS: {distance} is an angle, such as 12'.
                    _("Refine stopped: {distance} off target").format(
                        distance=format_distance(off_target)
                    ),
                    off_target,
                )
                # A target that the refine cannot reach gets no re-centre.
                self._end_recenter()
                return
            else:
                # The solve is more than REFINE_ON_TARGET_DEG off the target:
                # sync the mount (or set the pointing offset) and move again.
                logger.info(
                    "Phase REFINE: Align to the solved position and move again."
                )
                refine = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE
                synced = yield from self._retry(
                    lambda: self.align(solve_ra, solve_dec),
                    retry_count,
                    delay,
                    "sync mount",
                    while_phase=refine,
                )
                if not synced:
                    if self.state == refine:
                        logger.error(
                            "Phase REFINE: Failed to align after move (after retrying)."
                        )
                        self.warn(self._align_fault())
                        self.state = MountControlPhases.MOUNT_STOPPED
                    return

                logger.info("Phase REFINE: Align successful.")
                self._sync_stale = False

                target = (self.target_ra, self.target_dec)
                position = self.to_mount(*target)
                moved = yield from self._retry(
                    lambda: self._send_goto(target, position),
                    retry_count,
                    delay,
                    "move mount to target",
                    while_phase=refine,
                )
                if not moved:
                    if self.state == refine:
                        logger.error(
                            "Failed to command mount to move to target (after retrying)."
                        )
                        self.warn(_("Cannot move to target!"))
                        self.state = MountControlPhases.MOUNT_TRACKING
                    return

                logger.info("Phase REFINE: Move to target command successful.")
                self._refine_count += 1
                self.notify(
                    _("Refining {n}/{total}").format(
                        n=self._refine_count, total=self.refine_rounds()
                    )
                )
                self.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE
                return

        elif self.state == MountControlPhases.MOUNT_DRIFT_COMPENSATION:
            # Handle drift compensation by collecting solve data over time
            # and applying drift rates based on linear regression.
            # The fit starts when the solves span most of
            # drift_compensation_window. Each new solve repeats the fit.
            # An axis with a slope of at least DRIFT_SIGNIFICANCE_SE
            # standard errors gets DRIFT_CORRECTION_GAIN of its drift as a
            # correction, and a new window starts. Without such an axis the
            # window grows up to DRIFT_WINDOW_MAX_S, then a new window
            # starts.

            ###
            ### Data Collection
            ###

            # The frequency, with which we get here is about 10 times per second (determined by the wait in run())
            #

            # Without tracking the target moves away: no drift
            # compensation and no keep centred.
            if self.tracking_off():
                return
            # A parked mount and a slew, for example from the hand
            # controller, give solves that do not show the drift.
            if self.mount_parked() or self.slew_active():
                self._start_drift_window(changed=True)
                return

            # Keep centred: a target that is off centre gets a refine round.
            if self._recenter_due():
                self._start_recenter()
                return

            self._track_with_model()

            # A lunar or solar track rate moves the mount relative to the
            # stars. A fit of the solves measures that motion as a drift,
            # and its correction brings the mount back to the sidereal rate.
            if self.track_rate != track_rates.SIDEREAL:
                return

            # Check if we have a solution available
            latest = self.latest_solve()
            if latest is None:
                # No solution available yet, wait
                yield
                return

            ra_target, dec_target, solve_time = latest
            if self.drift_solve_times and self.drift_solve_times[-1] == solve_time:
                # No new solve.
                return
            if (
                self._drift_used_until is not None
                and solve_time <= self._drift_used_until
            ):
                # The last window used this solve.
                return
            if self.drift_solve_ra:
                first_ra = self.drift_solve_ra[0]
                ra_target = first_ra + (ra_target - first_ra + 180.0) % 360.0 - 180.0
            self.drift_solve_times.append(solve_time)
            self.drift_solve_ra.append(ra_target)
            self.drift_solve_dec.append(dec_target)

            ###
            ### Data Analysis and Drift Rate Adjustment
            ###

            time_span = self.drift_solve_times[-1] - self.drift_solve_times[0]
            max_window = max(DRIFT_WINDOW_MAX_S, self.drift_compensation_window)
            if (
                len(self.drift_solve_times) < DRIFT_MIN_SOLVES
                or time_span < self.drift_compensation_window * DRIFT_WINDOW_FILL
            ):
                if time_span >= max_window:
                    # Too few solves in the longest window.
                    self._start_drift_window()
                return

            # Times relative to the first solve keep the sums small.
            t0 = self.drift_solve_times[0]
            times = [t - t0 for t in self.drift_solve_times]
            ra_slope, _intercept_ra, ra_se = self._compute_linear_fit(
                times, self.drift_solve_ra
            )
            dec_slope, _intercept_dec, dec_se = self._compute_linear_fit(
                times, self.drift_solve_dec
            )
            logger.debug(
                "Drift compensation: %d solves over %.1fs, "
                'RA %+.2f"/s (SE %.2f), Dec %+.2f"/s (SE %.2f)',
                len(times),
                time_span,
                ra_slope * 3600.0,
                ra_se * 3600.0,
                dec_slope * 3600.0,
                dec_se * 3600.0,
            )
            cos_dec = math.cos(math.radians(self.drift_solve_dec[-1]))
            ra_adjustment, ra_adjustment_se = self._drift_correction(
                ra_slope, ra_se, cos_dec
            )
            dec_adjustment, dec_adjustment_se = self._drift_correction(
                dec_slope, dec_se, 1.0
            )

            if ra_adjustment == 0.0 and dec_adjustment == 0.0:
                if time_span >= max_window:
                    logger.info(
                        "Drift compensation: no significant drift in %.0fs, new window.",
                        time_span,
                    )
                    self._start_drift_window()
                return

            logger.info(
                'Drift compensation: drift RA %+.2f"/s Dec %+.2f"/s over %.1fs, '
                'correction RA %+.2f"/s Dec %+.2f"/s',
                ra_slope * 3600.0,
                dec_slope * 3600.0,
                time_span,
                ra_adjustment * 3600.0,
                dec_adjustment * 3600.0,
            )
            # The solves show the drift on the sky, the rates belong to the
            # axes of the mount.
            (ra_ra, ra_dec), (dec_ra, dec_dec) = self._sky_to_mount_motion()
            mount_ra = ra_ra * ra_adjustment + ra_dec * dec_adjustment
            mount_dec = dec_ra * ra_adjustment + dec_dec * dec_adjustment
            mount_ra_se = math.hypot(
                ra_ra * ra_adjustment_se, ra_dec * dec_adjustment_se
            )
            mount_dec_se = math.hypot(
                dec_ra * ra_adjustment_se, dec_dec * dec_adjustment_se
            )
            drift = MountControlPhases.MOUNT_DRIFT_COMPENSATION
            adjusted = yield from self._retry(
                lambda: self.adjust_mount_drift_rates(
                    mount_ra,
                    mount_dec,
                    ra_se=mount_ra_se,
                    dec_se=mount_dec_se,
                ),
                retry_count,
                delay,
                "adjust drift rates",
                while_phase=drift,
            )
            if not adjusted:
                if self.state == drift:
                    logger.error("Failed to adjust drift rates after retrying.")
                    self.warn(_("Drift failure!"))
                    self.state = MountControlPhases.MOUNT_TRACKING
                    self._start_drift_window()
                return
            # The rates changed: measure the drift again in a new window.
            self._start_drift_window(changed=True)
            return
        elif self.state == MountControlPhases.MOUNT_SPIRAL_SEARCH:
            # Handle spiral search state
            return
        else:
            logger.error(f"Unknown mount state: {self.state}")
            return

    def run(self):
        """Main loop to manage mount control operations.

        This is called in a separate process and manages the main mount control loop.

        The commands that are supported are:
        - Stop Movement
        - Goto Target
        - Manual Movement (in 4 directions)
        - Reduce Step Size
        - Increase Step Size
        - Spiral Search

        """
        logger.info("Starting mount control.")
        old_handler = None
        if threading.current_thread() is threading.main_thread():
            # Process.terminate() sends SIGTERM: leave through shutdown().
            old_handler = signal.signal(signal.SIGTERM, _exit_on_signal)

        try:
            command_step = None
            phase_step = None
            phase_state = self.state
            urgent_running = False
            while True:
                self.site.start_pass()
                self.check_connection()
                self.check_slew_end()
                self.check_follow_phase()
                self.periodic_mount_task()
                self.refresh_track_rate()
                self.check_motion_timeout()
                self.check_motion_direction()
                self.check_altitude_limit()
                self.check_altitude_ahead()
                self.check_report_period()
                self.note_motion()
                self.check_tracking()
                self.publish_status()
                self.publish_info()

                #
                # Process commands from UI
                #
                # A STOP or an exit runs at once, before the command and the
                # phase step that run now.
                urgent = self._take_urgent()
                if urgent is not None:
                    if command_step is not None:
                        command_step.close()
                    if phase_step is not None:
                        phase_step.close()
                        phase_step = None
                    command_step = self._process_command(urgent)
                    urgent_running = True
                try:
                    # Process retries
                    if command_step is not None:
                        try:
                            next(command_step)
                        except StopIteration:
                            command_step = (
                                None  # Finished processing the current command
                            )
                            urgent_running = False

                    # Check for new commands if not currently processing one
                    if command_step is None:
                        command_step = self._process_command(self._next_command())

                except queue.Empty:
                    # No command in queue, continue with state-based processing
                    pass

                #
                # State-based processing
                #

                if not urgent_running:
                    if phase_step is not None and self.state != phase_state:
                        # A step that waits belongs to the phase in which it
                        # stopped. A command, the connection check or the
                        # mount changed the phase: the new phase starts.
                        phase_step.close()
                        phase_step = self._process_phase()
                    if phase_step is not None:
                        try:
                            next(phase_step)
                        except StopIteration:
                            phase_step = (
                                None  # Finished processing the current phase step
                            )

                    if phase_step is None:
                        phase_step = self._process_phase()
                    phase_state = self.state

                time.sleep(self.loop_period())
        except SystemExit:
            # The exit command ends the loop. A return ends the process (or
            # the thread in a test) with no unhandled exception.
            logger.info("Mount control stopped.")
            return
        except KeyboardInterrupt:
            print("Mount control stopped.")
            raise
        finally:
            self.shutdown()
            if old_handler is not None:
                signal.signal(signal.SIGTERM, old_handler)

    def _take_commands(self) -> None:
        """Move the commands in the queue to the pending list."""
        while True:
            try:
                self._pending.append(self.mount_queue.get(block=False))
            except queue.Empty:
                return

    def _next_command(self) -> dict:
        """The next command, or queue.Empty."""
        self._take_commands()
        if not self._pending:
            raise queue.Empty
        return self._pending.popleft()

    def interrupt_requested(self) -> bool:
        """True if a stop, exit or settings change waits. A slow step, for
        example the mount connect, checks this and ends early."""
        self._take_commands()
        return any(c.get("type") in INTERRUPTING_COMMANDS for c in self._pending)

    def _settings_change_waits(self) -> bool:
        """True if a settings change waits and no stop or exit. The connect
        then stays in INIT: a change of only live settings keeps it, and
        other changes start a new connect (reload_settings)."""
        types = [c.get("type") for c in self._pending]
        return "reload_config" in types and not any(t in URGENT_COMMANDS for t in types)

    def _take_urgent(self) -> Optional[dict]:
        """Take the first STOP or exit from the pending commands. The
        commands that move the mount and wait before it are dropped: a
        goto pressed just before STOP must not run after it."""
        self._take_commands()
        for index, command in enumerate(self._pending):
            if command.get("type") in URGENT_COMMANDS:
                before = [self._pending.popleft() for _i in range(index)]
                self._pending.popleft()
                kept = [c for c in before if c.get("type") not in MOVING_COMMANDS]
                self._pending.extendleft(reversed(kept))
                return command
        return None

    def shutdown(self) -> None:
        """Leave the mount safe when the process ends: stop a continuous
        move and a slew, and end a follow. The mount keeps tracking, at the
        rate of the tracking setting."""
        try:
            if self._motion_started is not None:
                self._stop_motion()
            self._end_follow()
            if self.slew_active():
                logger.info("Stopping the slew on exit")
                self.stop_mount()
            self.close()
        except Exception:
            logger.exception("Mount control shutdown failed")


def _exit_on_signal(signum, _frame) -> None:
    raise SystemExit(f"signal {signum}")
