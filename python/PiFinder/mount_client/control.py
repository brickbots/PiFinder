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
from typing import TYPE_CHECKING, Any, Callable, Generator, Iterator, Optional

from PiFinder import calc_utils
from PiFinder.state import SharedStateObj
from PiFinder.types.mount import (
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
        MOUNT_RA_ROTATION:
            The mount turns only its RA axis by a set angle, for the polar
            alignment. Then it returns to MOUNT_TRACKING, or to
            MOUNT_STOPPED if it was stopped before.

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
    MOUNT_RA_ROTATION = auto()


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
# At most this often when only the mount position changes: the SkySafari
# cursor follows the mount while plate solving cannot (telescope_server/indi_device.py).
STATUS_POSITION_PERIOD_S = 0.5
# A continuous move (a held arrow) stops after this time, if the release
# never comes.
MAX_MOTION_S = 30.0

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
    "rotate_ra",
)
# Before a goto, PiFinder syncs the mount to a plate solve that is not older
# than this (seconds).
GOTO_SYNC_MAX_AGE_S = 5.0
STATUS_HEARTBEAT_S = 2.0
# The mount process reads the mount details for MountInfo at most this
# often, and writes them only when one changed.
INFO_PERIOD_S = 1.0
# Keep centred: the target is off centre when a solve is more than this part
# of the true field of view from it, or RECENTER_DEFAULT_DEG without a field
# of view.
RECENTER_TFOV_PART = 0.25
RECENTER_DEFAULT_DEG = 0.1
# This many solves in a row off centre start a re-centre.
RECENTER_OFF_SOLVES = 2
# At most one re-centre in this time (seconds).
RECENTER_MIN_INTERVAL_S = 60.0
# Commands that end keep centred for the goto target: a manual move, a sync,
# a new goto, a stop, a park, a connect and an RA rotation of the polar
# alignment.
RECENTER_ENDING_COMMANDS = (
    "goto_target",
    "manual_movement",
    "motion_start",
    "rotate_ra",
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


def rate_step_deg(rate: float) -> float:
    """The step of an alt-az mount for a slew rate from 0 to 1."""
    rate = max(0.0, min(1.0, rate))
    return RATE_STEP_MIN_DEG * (RATE_STEP_MAX_DEG / RATE_STEP_MIN_DEG) ** rate


def angular_distance(ra1: float, dec1: float, ra2: float, dec2: float) -> float:
    """The angle in degrees between two RA/Dec positions in degrees."""
    r1, d1, r2, d2 = map(math.radians, (ra1, dec1, ra2, dec2))
    cos_d = math.sin(d1) * math.sin(d2) + math.cos(d1) * math.cos(d2) * math.cos(
        r1 - r2
    )
    return math.degrees(math.acos(max(-1.0, min(1.0, cos_d))))


def wrap180(angle: float) -> float:
    """Wrap an angle in degrees to [-180, +180)."""
    return (angle + 180.0) % 360.0 - 180.0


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
        # The number of faults (warn) since the start.
        self._error_count = 0
        # When the running continuous move started (time.monotonic()), or
        # None.
        self._motion_started: Optional[float] = None
        # Commands taken from the queue that wait for the loop.
        self._pending: collections.deque = collections.deque()
        # Set by init_mount when a command ended the connect.
        self.init_interrupted = False
        # The time.time() of the last good init while the first sync after
        # it waits, else None. The first plate solve after this time syncs
        # the mount.
        self._sync_after_init: Optional[float] = None
        # True after a park, until an unpark or a stop (see mount_parked).
        self._parked = False
        # The mount altitude at the last check of a continuous move, for the
        # altitude limit.
        self._motion_alt: Optional[float] = None
        # The time.time() at which the mount last moved: a goto, a step or
        # a continuous move.
        self._last_motion: float = 0.0
        # slew_active() at the last check_tracking.
        self._was_moving = False
        # The last status written to the shared state (publish_status).
        self._status_key: Optional[tuple] = None
        self._status_distance: Optional[float] = None
        self._status_position: tuple = (None, None)
        self._status_written: float = 0.0
        # The time.time() of the last good connect, of the last sync, and of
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
        # The exposure time of the last solve of the last window.
        self._drift_used_until: Optional[float] = None

        # REFINE uses only a plate solve whose exposure ended this many
        # seconds after the mount reached the target, so the frame has no
        # slew blur.
        self.refine_settle_s: float = 1.0
        # REFINE waits this long for that solve.
        self.refine_solve_timeout_s: float = 15.0
        self._refine_after: float = 0.0
        # Sync-and-move rounds in REFINE before PiFinder stops refining.
        self.refine_max_iterations: int = 3
        self._refine_count: int = 0
        # The rounds of the current REFINE when they differ from
        # refine_max_iterations: a re-centre has one round.
        self._refine_rounds: Optional[int] = None
        # True when the location or time of the mount changed during this
        # goto after its last sync. The mount then reports the sky in a new
        # frame, so REFINE syncs again even when the solve is on target.
        self._sync_stale: bool = False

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
        """True when the mount reports that it is alt-az. Override in
        subclasses."""
        return False

    def pier_side(self) -> str:
        """PIER_EAST or PIER_WEST as the mount reports it, or empty when
        it does not report it. Override in subclasses."""
        return ""

    def continuous_motion(self) -> bool:
        """True if start_motion moves in sky directions. If False, a held
        arrow makes one step. Override in subclasses."""
        return True

    def mount_connected(self) -> bool:
        """True if PiFinder can send commands to the mount. Override in
        subclasses."""
        return True

    def slew_active(self) -> bool:
        """True while a goto or a manual step runs. Override in
        subclasses."""
        return False

    def check_connection(self) -> None:
        """Called by the main loop: handle a lost connection. Override in
        subclasses."""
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

    def set_tracking(self, on: bool) -> bool:
        """Turn the tracking of the mount on or off.

        Returns False if the mount cannot do it.
        """
        return False

    def apply_tracking(self) -> bool:
        """Track at the sidereal rate when the tracking setting is on, else
        stop tracking. Return True if the mount got the command. Override
        in subclasses."""
        return False

    def tracking_off(self) -> bool:
        """True when the tracking setting is off and the mount can turn its
        tracking off. A mount without a tracking switch keeps its own
        tracking, so the setting does nothing there."""
        return not self.tracking_enabled() and self.can_set_tracking()

    def tracking_setting_changed(self) -> None:
        """Apply a new tracking setting at once.

        A connected mount that is not parked starts or stops tracking now,
        with a mount message. A parked mount gets the setting at its
        unpark, a mount that is not connected at its connect. Drift
        compensation starts a new window. Tracking off ends keep centred
        for the target. The tracking for the RA rotations of the polar
        alignment ends: the new setting applies.
        """
        self._rotation_tracking = False
        if self.state == MountControlPhases.MOUNT_DRIFT_COMPENSATION:
            self._start_drift_window()
        if not self.tracking_enabled():
            self._end_recenter()
        if (
            self.state
            in (
                MountControlPhases.MOUNT_UNKNOWN,
                MountControlPhases.MOUNT_INIT_TELESCOPE,
            )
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
        drivers start tracking at the end of a slew. Not while tracking is
        on for the RA rotations of the polar alignment. A disconnect or a
        park ends that tracking: the connect and the unpark apply the
        tracking setting. The main loop calls this."""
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
            and self.tracking_off()
            and not self._rotation_tracking
            and self.mount_connected()
            and not self.mount_parked()
        ):
            logger.info("Move ended: tracking stays off")
            self.set_tracking(False)

    def mount_parked(self) -> bool:
        """True while the mount is parked or parks. An init does not change
        it: only the unpark command unparks. Subclasses that can read the
        park state of the mount override this."""
        return self._parked

    def altitude_limit(self) -> Optional[float]:
        """The lowest altitude (degrees) for a goto or a manual move, or
        None for no limit. Override in subclasses."""
        return None

    def altitude_deg(self, ra_deg: float, dec_deg: float) -> Optional[float]:
        """The altitude (degrees) of a JNow position now, or None without a
        location lock or a time.

        FastAltAz takes coordinates of date, as the mount process has them.
        It ignores nutation and aberration. These are below 0.01°, which
        does not matter for a limit.
        """
        location = self.shared_state.location()
        if location is None or not location.lock:
            return None
        dt = self.shared_state.datetime()
        if dt is None:
            return None
        altaz = calc_utils.FastAltAz(location.lat, location.lon, dt)
        alt, _az = altaz.radec_to_altaz(ra_deg, dec_deg, alt_only=True)
        return alt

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

    def _refused_while_parked(self) -> bool:
        """Warn and return True if the mount is parked: it does not move."""
        if self.mount_parked():
            self.warn(_("Mount parked"))
            return True
        return False

    def _step_below_limit(
        self, north: float, east: float, step_size_deg: float
    ) -> bool:
        """Warn and return True if a step goes down to below the altitude
        limit. A step up is always possible, so the user can move the mount
        up out of the low zone. Without a limit, a position, a location
        lock or a time, there is no check."""
        limit = self.altitude_limit()
        target = self.step_target(north, east, step_size_deg)
        if limit is None or target is None:
            return False
        assert self.current_ra is not None and self.current_dec is not None
        now_alt = self.altitude_deg(self.current_ra, self.current_dec)
        new_alt = self.altitude_deg(*target)
        if now_alt is None or new_alt is None:
            return False
        if new_alt < limit and new_alt < now_alt:
            logger.info(
                "Step refused: altitude %.1f° is below the limit %.0f°",
                new_alt,
                limit,
            )
            self.warn(_("Altitude limit"))
            return True
        return False

    def note_motion(self, now: Optional[float] = None) -> None:
        """Keep the time of the last move. The main loop calls this."""
        if self.slew_active() or self._motion_started is not None:
            self._last_motion = time.time() if now is None else now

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

    def _recenter_due(self) -> bool:
        """True when the target needs a re-centre.

        That needs keep centred on, tracking on, an armed target, a mount
        that stands still and is not parked, RECENTER_OFF_SOLVES fresh
        solves in a row off centre, and no re-centre in the last
        RECENTER_MIN_INTERVAL_S. A fresh solve has an exposure that ended
        refine_settle_s after the last move. A target below the altitude
        limit ends keep centred.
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
        self._recenter_off += 1
        if (
            self._recenter_off < RECENTER_OFF_SOLVES
            or time.monotonic() - self._recenter_at < RECENTER_MIN_INTERVAL_S
        ):
            return False
        limit = self.altitude_limit()
        if limit is not None:
            altitude = self.altitude_deg(self.target_ra, self.target_dec)
            if altitude is not None and altitude < limit:
                logger.info(
                    "No re-centre: target altitude %.1f° is below %.0f°",
                    altitude,
                    limit,
                )
                self.warn(_("Target too low"))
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
        if self.state == MountControlPhases.MOUNT_DRIFT_COMPENSATION:
            self._reset_drift_compensation_data()
        assert self._recenter_solve is not None
        self._refine_after = self._recenter_solve
        self._refine_count = 0
        self._refine_rounds = 1
        self._sync_stale = False
        self.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE
        self.notify(_("Re-centring"))

    def check_altitude_limit(self) -> None:
        """Stop a continuous move when the mount is below the altitude limit
        and its altitude went down since the last check."""
        if self._motion_started is None:
            self._motion_alt = None
            return
        limit = self.altitude_limit()
        if limit is None or self.current_ra is None or self.current_dec is None:
            return
        alt = self.altitude_deg(self.current_ra, self.current_dec)
        if alt is None:
            return
        last, self._motion_alt = self._motion_alt, alt
        if last is not None and alt < last and alt < limit:
            logger.warning(
                "Continuous move stopped at altitude %.1f°, limit %.0f°", alt, limit
            )
            self._stop_motion()
            self.warn(_("Altitude limit"))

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
        self._last_motion = time.time()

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
        self._synced_at = time.time()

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
        change is now wrong by the shift. During a goto, the refine rounds
        start again: the count goes back to zero, REFINE uses only a solve
        from after the change, and it syncs again even when that solve is
        on target.
        """
        if shift_deg <= SITE_SHIFT_RESTART_DEG:
            return
        if self.state not in (
            MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE,
            MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE,
        ):
            return
        logger.info(
            "Mount site changed by %.3f° during a goto: refine starts again",
            shift_deg,
        )
        self._refine_count = 0
        self._sync_stale = True
        self._refine_after = max(self._refine_after, time.time() + self.refine_settle_s)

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

    def _start_drift_window(self) -> None:
        """Clear the drift data for a new window. The new window uses only
        solves after the last solve of the old window."""
        if self.drift_solve_times:
            self._drift_used_until = self.drift_solve_times[-1]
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
        }
        if self._motion_started is not None and self._rotation is None:
            return _("Moving")
        if self.mount_parked():
            return _("Parked")
        if (
            self.tracking_off()
            and not self._rotation_tracking
            and self.state
            in (
                MountControlPhases.MOUNT_TRACKING,
                MountControlPhases.MOUNT_DRIFT_COMPENSATION,
            )
        ):
            return _("No tracking")
        text = texts.get(self.state, str(self.state.name))
        if self.state == MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE:
            # The round that this check can start. After the last round the
            # check of its solve shows the last round.
            rounds = self.refine_rounds()
            text = f"{text} {min(self._refine_count + 1, rounds)}/{rounds}"
        return text

    def status_model(self) -> str:
        """The mount model for the status. Override in subclasses."""
        return ""

    def mount_type(self) -> str:
        """The INDI TELESCOPE_MOUNT_TYPE element of the mount ("ALTAZ",
        "EQ_FORK" or "EQ_GEM"), or "" when it is not known. Override in
        subclasses."""
        return ""

    def mount_status(self, now: Optional[float] = None) -> MountStatus:
        now = time.time() if now is None else now
        distance = None
        if (
            self.target_ra is not None
            and self.target_dec is not None
            and self.current_ra is not None
            and self.current_dec is not None
        ):
            distance = angular_distance(
                self.current_ra, self.current_dec, self.target_ra, self.target_dec
            )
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
            tracking_off=self.tracking_off(),
            ra_deg=self.current_ra,
            dec_deg=self.current_dec,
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
        )

    def publish_status(self) -> None:
        """Write the status to the shared state when it changed (see
        STATUS_DISTANCE_PERIOD_S and STATUS_HEARTBEAT_S)."""
        now = time.time()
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
            status.target_ra_deg,
            status.target_dec_deg,
            status.mount_type,
            status.rotation_id,
            status.rotation,
            status.altaz,
            status.pier_side,
        )
        age = now - self._status_written
        # The distance changes at each position update.
        changed = status.distance_deg != self._status_distance
        position = (status.ra_deg, status.dec_deg)
        position_changed = position != self._status_position
        if (
            key == self._status_key
            and not (changed and age >= STATUS_DISTANCE_PERIOD_S)
            and not (position_changed and age >= STATUS_POSITION_PERIOD_S)
            and age < STATUS_HEARTBEAT_S
        ):
            return
        self.shared_state.set_mount_status(status)
        self._status_key = key
        self._status_distance = status.distance_deg
        self._status_position = position
        self._status_written = now

    def mount_info(self) -> MountInfo:
        """The details for the mount status page. Subclasses add the
        values of the driver."""
        connected = self.state not in (
            MountControlPhases.MOUNT_UNKNOWN,
            MountControlPhases.MOUNT_INIT_TELESCOPE,
        )
        return MountInfo(
            connected_at=self._connected_at if connected else None,
            synced_at=self._synced_at,
            fault_at=self._fault_at,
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
        self._last_error = text
        self._error_count += 1
        self.console_queue.put(["WARNING", text])

    def notify(self, text: str) -> None:
        """Show mount control progress on the PiFinder screen."""
        self.console_queue.put(["MOUNT", text])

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
        if self._step_below_limit(north, east, step_size_deg):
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
        success = self.move_mount_to_target(target_ra, target_dec)
        if success:
            # Reset drift compensation when starting a new target acquisition
            if self.state == MountControlPhases.MOUNT_DRIFT_COMPENSATION:
                self._reset_drift_compensation_data()
            # REFINE syncs during the goto: no sync of the first solve after
            # the init.
            self._sync_after_init = None
            self._last_motion = time.time()
            self.target_reached = False
            self._refine_count = 0
            self._refine_rounds = None
            self._sync_stale = False
            self.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE
            logger.debug(
                f"Phase: -> MOUNT_TARGET_ACQUISITION_MOVE to RA={target_ra}, DEC={target_dec}"
            )
            self.notify(_("Slewing"))
        return success

    #
    # RA rotation for the polar alignment
    #

    def _hour_angle(self) -> Optional[float]:
        """The hour angle of the mount position in degrees, or None
        without the time, a located site or a mount position."""
        dt = self.shared_state.datetime()
        location = self.shared_state.location()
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
        if self.state in (
            MountControlPhases.MOUNT_UNKNOWN,
            MountControlPhases.MOUNT_INIT_TELESCOPE,
        ):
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
        self._start_rotation_tracking()
        if not self.start_motion(0.0, 1.0 if angle_deg > 0 else -1.0, fastest=True):
            self._rotation_result = ROTATION_FAILED
            self.restore_slew_rate()
            self.warn(_("Mount did not move!"))
            return
        self._motion_started = time.monotonic()
        self._motion_alt = None
        self._rotation = RaRotation(self.current_ra, angle_deg, self.state)
        self._reset_drift_compensation_data()
        self.state = MountControlPhases.MOUNT_RA_ROTATION
        logger.info("RA rotation %+.1f° (positive is east)", angle_deg)

    def _start_rotation_tracking(self) -> None:
        """With the tracking setting off, turn tracking on for the RA
        rotations: the sky then stays still in the frame during the
        captures between them. Tracking stays on until the polar alignment
        sends end_rotation_tracking, or until a STOP, a park, a disconnect,
        a connect or a change of the tracking setting."""
        if self._rotation_tracking or not self.tracking_off():
            return
        if not self.set_tracking(True):
            logger.warning("Tracking for the RA rotations not sent")
            return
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

        The base class calls this before a goto and before each refine
        sync, so the goto and the sync use the frame of the current
        location and time. A subclass that sends a change calls
        mount_site_changed(). Default implementation does nothing.
        """
        pass

    def _sync_before_goto(self) -> None:
        """Sync the mount to a plate solve that is at most
        GOTO_SYNC_MAX_AGE_S old, so the goto starts from where the telescope
        points. Nothing while the mount moves, or with a solve whose exposure
        ended less than refine_settle_s after the last move: that solve can
        show the position before the move. A failed sync does not stop the
        goto: REFINE corrects the position at the end of the slew."""
        if self.slew_active() or self._motion_started is not None:
            logger.debug("No sync before the goto: the mount moves")
            return
        latest = self.latest_solve()
        if latest is None:
            logger.debug("No sync before the goto: no solve")
            return
        ra, dec, solve_time = latest
        if solve_time <= self._last_motion + self.refine_settle_s:
            logger.debug("No sync before the goto: the solve is before the last move")
            return
        age = time.time() - solve_time
        if age > GOTO_SYNC_MAX_AGE_S:
            logger.debug("No sync before the goto: the solve is %.1f s old", age)
            return
        if self.sync_mount(ra, dec):
            logger.info("Synced to the solve before the goto")
        else:
            logger.warning("Sync before the goto failed")

    def _sync_first_solve(self) -> None:
        """Sync the mount once to the first plate solve after a good init,
        while the mount does not move."""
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
        if self.sync_mount(ra, dec):
            logger.info("Synced to the first solve after the connect")
            self.notify(_("Mount synced"))
        else:
            logger.warning("Sync to the first solve after the connect failed")
            self.warn(_("Cannot sync mount!"))

    def latest_solve(self) -> Optional[tuple[float, float, float]]:
        """The last plate solve of the aligned axis, in JNow degrees.

        Returns (ra_deg, dec_deg, exposure_end) or None. Only a camera solve
        counts, never an IMU estimate. Mounts use the coordinates of date,
        so the J2000 solve is converted with the current datetime.
        """
        solution = self.shared_state.solution()
        if solution is None or solution.last_solve_success is None:
            return None
        solve = solution.pointing.aligned.solve
        if solve is None:
            return None
        dt = self.shared_state.datetime()
        if dt is None:
            return None
        ra, dec = calc_utils.j2000_to_jnow(solve.RA, solve.Dec, dt)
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

        # Any other command ends a continuous move first. Every command
        # ends an RA rotation.
        if command["type"] not in ("motion_start", "motion_stop"):
            self._stop_motion()
        if command["type"] in RECENTER_ENDING_COMMANDS:
            self._end_recenter()

        # Process the command based on its type
        if command["type"] == "motion_start":
            self._stop_motion()
            if self._refused_while_parked():
                return
            rate = command.get("rate")
            if not self.continuous_motion():
                # One step in the sky direction instead (see
                # continuous_motion). The slew rate of a client sets the
                # step.
                step = self.step_size if rate is None else rate_step_deg(rate)
                if self._step_below_limit(command["north"], command["east"], step):
                    return
                if not self._move_mount_offset(command["north"], command["east"], step):
                    self.warn(_("Mount did not move!"))
            elif self.start_motion(command["north"], command["east"], rate):
                self._motion_started = time.monotonic()
                self._motion_alt = None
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
            if self.state == MountControlPhases.MOUNT_INIT_TELESCOPE:
                # STOP also ends a connect, also between its attempts: run()
                # closed the INIT step, and it must not start again.
                logger.info("Mount connect ended by STOP")
                self.state = MountControlPhases.MOUNT_UNKNOWN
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

        elif command["type"] == "sync":
            logger.debug("Mount: sync command received")
            # A parked mount gets no sync: it does not point at the sky.
            if self._refused_while_parked():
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

        elif command["type"] == "rotate_ra":
            self._start_rotation(float(command["angle_deg"]), int(command.get("id", 0)))

        elif command["type"] == "end_rotation_tracking":
            self._end_rotation_tracking()

        elif command["type"] == "goto_target":
            logger.debug("Mount: goto_target command received")
            if self._refused_while_parked():
                return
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
            limit = self.altitude_limit()
            if limit is not None:
                altitude = self.altitude_deg(target_ra, target_dec)
                if altitude is not None and altitude < limit:
                    logger.info(
                        "Goto refused: target altitude %.1f° is below %.0f°",
                        altitude,
                        limit,
                    )
                    self.warn(_("Target too low"))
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
            north, east = command["offset"]
            step_size = command.get("step_size", self.step_size)
            if self._refused_while_parked() or self._step_below_limit(
                north, east, step_size
            ):
                return
            if not self._move_mount_offset(north, east, step_size):
                logger.warning("Mount: Manual movement failed")
                self.warn(_("Mount did not move!"))
            else:
                label = command.get("label", "")
                self.notify(f"{label} {format_step(step_size)}".strip())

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

        if self.state == MountControlPhases.MOUNT_UNKNOWN:
            # Do nothing, until we receive a command to initialize the mount.
            return
        if self.state == MountControlPhases.MOUNT_INIT_TELESCOPE:
            # The connect applies the tracking setting.
            self._rotation_tracking = False
            self.init_interrupted = False
            while retry_count > 0 and not self.init_mount(
                solve_ra_deg=self.init_solve_ra, solve_dec_deg=self.init_solve_dec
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
                start_time = (
                    time.monotonic()
                )  # Used for determining timeouts for retries.
                # Wait for delay before retrying
                while time.monotonic() - start_time <= delay:
                    yield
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
            # Clear the init solve coordinates after successful initialization
            self.init_solve_ra = None
            self.init_solve_dec = None
            self.state = MountControlPhases.MOUNT_TRACKING
            logger.debug("Phase: -> MOUNT_TRACKING")
            self._last_error = ""
            self._connected_at = time.time()
            # The first plate solve after this time syncs the mount.
            self._sync_after_init = time.time()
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
            if self.state == MountControlPhases.MOUNT_TRACKING and self._recenter_due():
                self._start_recenter()
            return

        elif self.state == MountControlPhases.MOUNT_RA_ROTATION:
            # check_motion_timeout watches the rotation in every phase.
            return

        elif self.state == MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE:
            # Wait for mount to reach target
            if self.target_reached:
                logger.debug("Phase: -> MOUNT_TARGET_ACQUISITION_REFINE")
                self.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE
                self._refine_after = time.time() + self.refine_settle_s
                self.target_reached = False
                self.notify(_("Target reached"))
                return
            # If mount is stopped during move, self.state will be changed to MOUNT_STOPPED by the command.

            if not self.is_mount_moving():
                logger.warning(
                    "Phase: Mount is not moving but has not reached target, assuming Refinement needed."
                )
                self.state = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE
                self._refine_after = time.time() + self.refine_settle_s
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
                    logger.error("Phase REFINE: no solve after the move.")
                    self.warn(_("Solve failed!"))
                    self.state = MountControlPhases.MOUNT_TRACKING
                    logger.debug("Phase: -> MOUNT_TRACKING")
                    return
                yield
                solve = self.latest_solve()

            solve_ra, solve_dec, _solve_time = solve
            assert self.target_ra is not None and self.target_dec is not None
            ra_diff = (solve_ra - self.target_ra + 180.0) % 360.0 - 180.0
            dec_diff = solve_dec - self.target_dec
            logger.debug(
                "Phase REFINE: solve RA=%f Dec=%f, off by RA=%f Dec=%f",
                solve_ra,
                solve_dec,
                ra_diff,
                dec_diff,
            )
            if abs(ra_diff) <= 0.01 and abs(dec_diff) <= 0.01 and not self._sync_stale:
                # Within 0.01 degrees (36 arcsec) in both axes, the resolution
                # that the UI shows.
                logger.info(
                    "Phase REFINE: Target acquired within 0.01 degrees on both axes, starting drift compensation."
                )
                self.state = MountControlPhases.MOUNT_DRIFT_COMPENSATION
                # Reset drift compensation data when entering this phase
                self._reset_drift_compensation_data()
                # Keep centred watches this target from now on, while the
                # mount tracks.
                self._recenter_armed = not self.tracking_off()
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
                self._reset_drift_compensation_data()
                self._recenter_off = 0
                return
            elif self._refine_count >= self.refine_rounds():
                logger.warning(
                    "Phase REFINE: still off target after %d refinements.",
                    self._refine_count,
                )
                self.warn(_("Refine stopped"))
                self.state = MountControlPhases.MOUNT_TRACKING
                # A target that the refine cannot reach gets no re-centre.
                self._end_recenter()
                return
            else:
                # We are off by more than 0.01 degrees in at least one axis, so we need to sync the mount and move again.
                logger.info(
                    "Phase REFINE: Sync mount to solved position and move again."
                )
                refine = MountControlPhases.MOUNT_TARGET_ACQUISITION_REFINE
                synced = yield from self._retry(
                    lambda: self.sync_mount(solve_ra, solve_dec),
                    retry_count,
                    delay,
                    "sync mount",
                    while_phase=refine,
                )
                if not synced:
                    if self.state == refine:
                        logger.error(
                            "Phase REFINE: Failed to sync mount after move (after retrying)."
                        )
                        self.warn(_("Cannot sync mount!"))
                        self.state = MountControlPhases.MOUNT_STOPPED
                    return

                logger.info("Phase REFINE: Sync successful.")
                self._sync_stale = False

                moved = yield from self._retry(
                    lambda: self.move_mount_to_target(self.target_ra, self.target_dec),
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

            # Keep centred: a target that is off centre gets a refine round.
            if self._recenter_due():
                self._start_recenter()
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
            drift = MountControlPhases.MOUNT_DRIFT_COMPENSATION
            adjusted = yield from self._retry(
                lambda: self.adjust_mount_drift_rates(
                    ra_adjustment,
                    dec_adjustment,
                    ra_se=ra_adjustment_se,
                    dec_se=dec_adjustment_se,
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
            self._start_drift_window()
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
            urgent_running = False
            while True:
                self.check_connection()
                self.periodic_mount_task()
                self.check_motion_timeout()
                self.check_altitude_limit()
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
                    if phase_step is not None:
                        try:
                            next(phase_step)
                        except StopIteration:
                            phase_step = (
                                None  # Finished processing the current phase step
                            )

                    if phase_step is None:
                        phase_step = self._process_phase()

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
        move and a slew. The mount keeps tracking."""
        try:
            if self._motion_started is not None:
                self._stop_motion()
            if self.slew_active():
                logger.info("Stopping the slew on exit")
                self.stop_mount()
            self.close()
        except Exception:
            logger.exception("Mount control shutdown failed")


def _exit_on_signal(signum, _frame) -> None:
    raise SystemExit(f"signal {signum}")
