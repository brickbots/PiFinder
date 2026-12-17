"""The live mount control status that the mount process publishes."""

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


@dataclass(frozen=True)
class MountStatus:
    """What the mount does now, for the screen and the web page.

    ``text`` is the short phase text ("Slewing", "Refining 2/3"), already
    translated by the mount process. ``distance_deg`` is the angle from the
    mount position to the goto target, or None without a target. ``error``
    is the last fault ("Mount not found"), empty after a good init.
    ``parked`` is True while the mount is parked or parks.
    ``sync_offset_deg`` is the angle between the mount position and a fresh
    plate solve while the mount stands still, else None.

    ``ra_deg`` and ``dec_deg`` are the mount position of date, or None
    before the first report. ``rotation_id`` is the id of the last
    rotate_ra command and ``rotation`` is its state (ROTATION_*), empty
    before the first one. ``altaz`` is True when the driver reports an
    alt-az mount.
    """

    phase: str
    text: str
    distance_deg: Optional[float]
    step_deg: float
    model: str
    updated: float
    error: str = ""
    parked: bool = False
    sync_offset_deg: Optional[float] = None
    ra_deg: Optional[float] = None
    dec_deg: Optional[float] = None
    rotation_id: int = 0
    rotation: str = ""
    altaz: bool = False

    def is_stale(self, now: Optional[float] = None) -> bool:
        now = time.time() if now is None else now
        return now - self.updated > STATUS_MAX_AGE_S


# Phases in which the distance to the target means something. In TRACKING
# it tells how far a manual move took the mount from the goto target.
DISTANCE_PHASES = (
    "MOUNT_TARGET_ACQUISITION_MOVE",
    "MOUNT_TARGET_ACQUISITION_REFINE",
    "MOUNT_DRIFT_COMPENSATION",
    "MOUNT_TRACKING",
    "MOUNT_TARGET_FOLLOW",
)

# Phases in which the PiFinder must not sleep: a follow of a moving target,
# with its wait at the meet point. A key press that wakes the PiFinder does
# nothing else, so a sleep would lose the "I see it" press.
AWAKE_PHASES = ("MOUNT_TARGET_FOLLOW",)


def keeps_awake(status: Optional[MountStatus], now: Optional[float] = None) -> bool:
    """True when the mount status says that the PiFinder must stay awake."""
    return (
        status is not None and not status.is_stale(now) and status.phase in AWAKE_PHASES
    )


# The screen offers a sync when the mount position and the plate solve
# differ by at least this angle (degrees). A smaller difference is the
# normal pointing error, and each goto corrects it (REFINE).
SYNC_OFFSET_SHOW_DEG = 1.0

# Phases without a connected mount.
UNCONNECTED_PHASES = ("MOUNT_UNKNOWN", "MOUNT_INIT_TELESCOPE")


def is_connected(status: Optional[MountStatus], now: Optional[float] = None) -> bool:
    """True when the mount process has a connected mount and its status is
    current."""
    now = time.time() if now is None else now
    return (
        status is not None
        and not status.is_stale(now)
        and status.phase not in UNCONNECTED_PHASES
    )


def needs_sync(status: Optional[MountStatus], now: Optional[float] = None) -> bool:
    """True when a connected mount points SYNC_OFFSET_SHOW_DEG or more away
    from the plate solve, and is not parked."""
    return (
        is_connected(status, now)
        and status is not None
        and not status.parked
        and status.sync_offset_deg is not None
        and status.sync_offset_deg >= SYNC_OFFSET_SHOW_DEG
    )


def format_offset(offset_deg: float, whole: bool = False) -> str:
    """A sync offset: one decimal below 10°, whole degrees from 10°, or
    always whole degrees with ``whole``."""
    if whole or round(offset_deg, 1) >= 10.0:
        return f"{offset_deg:.0f}°"
    return f"{offset_deg:.1f}°"


def format_step(step_deg: float) -> str:
    """An angle in the unit that fits it: degrees, arcminutes or arcseconds."""
    if step_deg >= 1.0:
        return f"{step_deg:.1f}°"
    if step_deg >= 1 / 60:
        return f"{step_deg * 60:.1f}'"
    return f'{step_deg * 3600:.0f}"'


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
