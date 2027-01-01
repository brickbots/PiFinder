"""The live mount control status that the mount process publishes."""

import math
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Optional

import PiFinder.i18n  # noqa: F401

if TYPE_CHECKING:

    def _(a) -> Any:
        return a


# With mount control on, a status older than this means the mount process
# does not run or hangs.
STATUS_MAX_AGE_S = 5.0

# The state of the last RA rotation (MountStatus.rotation). TURNING lasts
# until the mount is still again. Only DONE permits a capture.
ROTATION_TURNING = "turning"
ROTATION_DONE = "done"
ROTATION_TIMEOUT = "timeout"
ROTATION_STOPPED = "stopped"
ROTATION_REFUSED = "refused"
ROTATION_STALE = "stale"
ROTATION_FAILED = "failed"

# The elements of the INDI property TELESCOPE_PIER_SIDE (MountStatus.pier_side
# and MountInfo.pier_side).
PIER_EAST = "PIER_EAST"
PIER_WEST = "PIER_WEST"

# The state of the last build of a point model (ModelBuild.state).
BUILD_RUNNING = "running"
BUILD_DONE = "done"
BUILD_FAILED = "failed"
BUILD_STOPPED = "stopped"

# The state of the point model (MountInfo.model_state).
MODEL_READY = "ready"
MODEL_NONE = "none"
MODEL_LEARNING = "learning"
MODEL_NO_LOCATION = "no location"
MODEL_NO_TIME = "no time"
# The mount waits for more points, and takes each sync as one.
MODEL_OPEN = "open"
# The mount does not tell if it has a model.
MODEL_UNKNOWN = "unknown"
# The driver has no control for a model in the mount.
MODEL_UNSUPPORTED = "unsupported"


@dataclass(frozen=True)
class ModelBuild:
    """The last build of a point model. ``point`` counts from 1 to
    ``total``, and is 0 before the first goto. ``total`` can change when
    trees hide some places. ``solved`` is the number of points with a plate
    solve. ``ends_at`` is the estimated
    time.monotonic() of the end. After the end, ``ended_at`` is its time.monotonic()
    and ``reason`` tells why the build failed, already translated."""

    state: str
    point: int = 0
    total: int = 0
    ends_at: float = 0.0
    solved: int = 0
    ended_at: float = 0.0
    reason: str = ""


# Why the alignment of a Nexus DSC waits (NexusAlign.wait).
WAIT_SOLVE = "solve"
WAIT_LOWER = "lower"
WAIT_PUSH = "push"
WAIT_STILL = "still"


@dataclass(frozen=True)
class NexusAlign:
    """The last alignment of a Nexus DSC (mount_client.nexus). ``state`` is
    BUILD_*. ``place`` is the place (from 1) that it waits for, and after the
    end the number of syncs: 0 when the Nexus was aligned before.
    ``azimuth_deg`` is the azimuth angle from the nearest earlier place, in
    whole degrees. ``confirmed`` is False when the Nexus does not tell if it
    is aligned. ``reason`` tells why it failed, already translated."""

    state: str
    place: int = 0
    wait: str = WAIT_SOLVE
    azimuth_deg: int = 0
    confirmed: bool = True
    reason: str = ""


@dataclass(frozen=True)
class MountStatus:
    """What the mount does now, for the screen and the web page.

    ``text`` is the short phase text ("Slewing", "Refining 2/3"), already
    translated by the mount process. ``distance_deg`` is the angle from the
    mount position to the goto target, or None without a target. ``error``
    is the last fault ("Mount not found"), empty after a good init.
    ``error_count`` counts the faults, so a new fault with the same text is
    different from the last one.
    ``parked`` is True while the mount is parked or parks.
    ``slew_rate`` is the name of the driver slew rate that a held arrow
    uses at the current step, or empty when a held arrow does not use one.
    ``tracking_off`` is True when the tracking setting is off and the mount
    can turn its tracking off. It is False while tracking is on for the RA
    rotations of the polar alignment. ``track_rate`` is the track rate that
    the mount uses (track_rates.SIDEREAL, LUNAR or SOLAR), with tracking off
    the rate that tracking on uses.

    ``ra_deg`` and ``dec_deg`` are the mount position of date, or None
    before the first report. ``target_ra_deg`` and ``target_dec_deg`` are
    the goto target of date, or None before the first goto.
    ``mount_type`` is the INDI ``TELESCOPE_MOUNT_TYPE`` element of the
    mount ("ALTAZ", "EQ_FORK" or "EQ_GEM"), or empty when it is not known.
    ``rotation_id`` is the id of the last rotate_ra command and
    ``rotation`` is its state (ROTATION_*), empty before the first one.
    ``altaz`` is True for an alt-az mount, from the Mount setup setting.
    ``pier_side`` is PIER_EAST or PIER_WEST, or empty when the driver does
    not report it. ``build`` is the last build of a point model, None
    before the first one. ``refine_stopped`` is True after a goto that ended
    without the target in the center, until the next command. ``text`` is
    then the reason, and ``distance_deg`` the distance of the last plate
    solve, None without one.
    ``mount_ra_deg`` and ``mount_dec_deg`` are the position that the mount
    itself reports, without the point model and the pointing offset.
    ``position_at`` is the time.monotonic() of that report, and ``synced_at``
    of the last sync, which changes the position without a movement.
    ``nexus_align`` is the last alignment of a Nexus DSC, None before one.
    ``moving`` is True during a goto or another slew. ``event_count`` is the
    number of mount events up to now (mount_client.events).
    ``off_centre`` is True while keep centred waits for more plate solves to
    bring the target back to the centre.
    """

    phase: str
    text: str
    distance_deg: Optional[float]
    step_deg: float
    model: str
    updated: float
    error: str = ""
    error_count: int = 0
    parked: bool = False
    slew_rate: str = ""
    tracking_off: bool = False
    track_rate: str = "sidereal"
    ra_deg: Optional[float] = None
    dec_deg: Optional[float] = None
    target_ra_deg: Optional[float] = None
    target_dec_deg: Optional[float] = None
    mount_type: str = ""
    rotation_id: int = 0
    rotation: str = ""
    altaz: bool = False
    pier_side: str = ""
    build: Optional[ModelBuild] = None
    refine_stopped: bool = False
    mount_ra_deg: Optional[float] = None
    mount_dec_deg: Optional[float] = None
    moving: bool = False
    event_count: int = 0
    position_at: Optional[float] = None
    synced_at: Optional[float] = None
    nexus_align: Optional[NexusAlign] = None
    off_centre: bool = False

    def is_stale(self, now: Optional[float] = None) -> bool:
        now = time.monotonic() if now is None else now
        return now - self.updated > STATUS_MAX_AGE_S


@dataclass(frozen=True)
class PointingModelInfo:
    """The PiFinder pointing model in use: the number of its points, the RMS
    distance of the last points from it, the tilt of the mount and the cone
    error (degrees). ``expected_deg`` is the expected error of a goto to a new
    place, and ``learned`` the unix time of the last point. ``track_rate_deg_s``
    is the correction of the tracking by the model, None when not in use."""

    points: int
    rms_deg: float
    tilt_deg: float
    cone_deg: float
    expected_deg: float = 0.0
    learned: float = 0.0
    track_rate_deg_s: Optional[float] = None


@dataclass(frozen=True)
class MountModelInfo:
    """The model inside the mount, as its driver reports it. ``point`` is
    the next point of an open alignment (from 1) and ``total`` the number of
    its points, both 0 when not known. The tilt is in degrees, None when not
    known. ``stored`` tells if the mount has the last built model in its
    memory, None without a build since the connect."""

    state: str
    point: int = 0
    total: int = 0
    tilt_alt_deg: Optional[float] = None
    tilt_az_deg: Optional[float] = None
    stored: Optional[bool] = None


@dataclass(frozen=True)
class MountInfo:
    """Details of the mount for the mount status page, from the mount
    process. They change seldom, so the mount process writes them only
    when one changes. The INDI values are as the driver reports them, and
    empty (or None) when the driver does not have them.

    ``connected_at`` is the time.monotonic() of the last good connect, None
    while no mount is connected. ``connection`` is "serial" or "tcp".
    ``port`` is the serial port or the network address ("host:port"),
    ``baud`` the serial speed. ``driver`` and ``driver_version`` come from
    DRIVER_INFO, the ``firmware_*`` fields from the "Firmware Info"
    property of OnStep and LX200 drivers. ``mount_type`` is "altaz" or
    "equatorial", from the Mount setup setting. ``tracking`` is the TELESCOPE_TRACK_STATE of the mount,
    ``track_mode`` the element that is on in TELESCOPE_TRACK_MODE (for
    example "TRACK_SIDEREAL") and ``track_mode_label`` its driver label.
    ``pier_side`` is "PIER_EAST" or "PIER_WEST". ``synced_at`` is the
    time.monotonic() of the last sync, ``fault_at`` the time of the last fault
    (MountStatus.error), and ``fault_detail`` a longer text of it, or empty.
    ``pointing_offset`` is the mount position minus
    the plate solve (RA, Dec degrees) with the sync setting off, None with
    it on. ``pointing_model`` is None when PiFinder uses no pointing model.
    ``model_state`` is MODEL_*, or empty with the point model setting off.
    ``mount_model`` is None unless the setting is on the model of the mount.
    ``first_slew_deg`` is the distance from the target to the first plate
    solve after the last goto, before a refine round. ``moved_at`` is the
    time.monotonic() when the pointing model found that the mount moved without a
    command, and ``moved_deg`` the angle. ``alignment_points`` is
    the number of sync points that the INDI alignment subsystem of the driver
    has, None for a driver without it. ``tfov_deg`` is the true field of view
    that keep centred uses, None before the first one.
    """

    connected_at: Optional[float] = None
    connection: str = ""
    port: str = ""
    baud: str = ""
    driver: str = ""
    driver_version: str = ""
    firmware_name: str = ""
    firmware_number: str = ""
    firmware_date: str = ""
    mount_type: str = ""
    tracking: Optional[bool] = None
    track_mode: str = ""
    track_mode_label: str = ""
    pier_side: str = ""
    synced_at: Optional[float] = None
    fault_at: Optional[float] = None
    fault_detail: str = ""
    pointing_offset: Optional[tuple[float, float]] = None
    pointing_model: Optional[PointingModelInfo] = None
    model_state: str = ""
    mount_model: Optional[MountModelInfo] = None
    first_slew_deg: Optional[float] = None
    moved_at: Optional[float] = None
    moved_deg: Optional[float] = None
    alignment_points: Optional[int] = None
    tfov_deg: Optional[float] = None


# Phases in which the distance to the target means something. In TRACKING
# it tells how far a manual move took the mount from the goto target.
DISTANCE_PHASES = (
    "MOUNT_TARGET_ACQUISITION_MOVE",
    "MOUNT_TARGET_ACQUISITION_REFINE",
    "MOUNT_DRIFT_COMPENSATION",
    "MOUNT_TRACKING",
    "MOUNT_TARGET_FOLLOW",
)

# Phases without a connected mount.
UNCONNECTED_PHASES = (
    "MOUNT_UNKNOWN",
    "MOUNT_INIT_TELESCOPE",
    "MOUNT_NEXUS_ALIGN",
)


def is_connected(status: Optional[MountStatus], now: Optional[float] = None) -> bool:
    """True when the mount process has a connected mount and its status is
    current."""
    now = time.monotonic() if now is None else now
    return (
        status is not None
        and not status.is_stale(now)
        and status.phase not in UNCONNECTED_PHASES
    )


# Phases in which the PiFinder must not sleep. The camera takes only one frame
# in 30 seconds during a sleep, and a goto, a model build and an alignment wait
# for a plate solve. A key press that wakes the PiFinder does nothing else, so a
# sleep during a follow, with its wait at the meet point, would lose the "I see
# it" press.
AWAKE_PHASES = (
    "MOUNT_TARGET_FOLLOW",
    "MOUNT_TARGET_ACQUISITION_MOVE",
    "MOUNT_TARGET_ACQUISITION_REFINE",
    "MOUNT_MODEL_BUILD",
    "MOUNT_NEXUS_ALIGN",
)


def keeps_awake(status: Optional[MountStatus], now: Optional[float] = None) -> bool:
    """True when the mount status says that the PiFinder must stay awake: in
    AWAKE_PHASES, and while a target is off centre. Keep centred needs two plate
    solves at the same place. With 30 seconds between them, a target that
    drifts fast is never at the same place."""
    return (
        status is not None
        and not status.is_stale(now)
        and (status.phase in AWAKE_PHASES or status.off_centre)
    )


def format_step(step_deg: float) -> str:
    """An angle in the unit that fits it: degrees, arcminutes or arcseconds."""
    if step_deg >= 1.0:
        return f"{step_deg:.1f}°"
    if step_deg >= 1 / 60:
        return f"{step_deg * 60:.1f}'"
    return f'{step_deg * 3600:.0f}"'


def compass_letter(north: float, east: float) -> str:
    """The nearest of the eight compass points to a (north, east) move."""
    points = (_("N"), _("NE"), _("E"), _("SE"), _("S"), _("SW"), _("W"), _("NW"))
    return points[round(math.degrees(math.atan2(east, north)) / 45) % 8]


# A plate solve is good to about 20 arcseconds (the median solve RMSE in
# field telemetry), and the camera alignment adds more. A distance to the
# target therefore shows whole arcminutes at most.
def format_distance(distance_deg: float) -> str:
    """A distance to the target, no finer than the plate solve."""
    if distance_deg >= 1.0:
        return f"{distance_deg:.1f}°"
    if distance_deg >= 1 / 60:
        return f"{distance_deg * 60:.0f}'"
    return "<1'"


def status_lines(
    status: Optional[MountStatus], now: Optional[float] = None
) -> list[str]:
    """The two status lines: the phase with the distance to the target, and
    the step. One line if there is no current status."""
    if status is None or status.is_stale(now):
        return [_("No mount status")]
    first = status.text
    if status.distance_deg is not None and status.phase in DISTANCE_PHASES:
        first = f"{first} {format_distance(status.distance_deg)}"
    return [first, _("Step") + " " + format_step(status.step_deg)]
