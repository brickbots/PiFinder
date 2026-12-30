"""
Mount dead-reckoning: the position while a motor turns the telescope.

The IMU (BNO055) loses a steady turn: its turn rate falls to zero in about 10
seconds. After the stop it reports a turn in the opposite direction for some
seconds. So during a goto the position is the last estimate plus the movement
that the mount reports.

The movement is a turn around the axes of the mount. It turns the camera and the
aligned axis together, so the roll is right too. The mount does not need a sync
or a point model. A mount that is some degrees off gives an error of about that
size after a long move, until the next plate solve.

See docs/adr/0068-mount-position-during-a-goto.md.
"""

import datetime
import math
from collections import deque
from typing import NamedTuple, Optional, Tuple

import erfa  # type: ignore[import-untyped]
import numpy as np
import quaternion

import PiFinder.pointing_model.quaternion_transforms as qt
from PiFinder.types.coordinates import RaDecRoll
from PiFinder.types.mount import PIER_WEST, MountStatus, is_connected

# The IMU reports a false turn for about 3 seconds after the mount says that it
# stopped.
SETTLE_S = 5.0
# A mount position older than this while the mount moves is not usable.
REPORT_MAX_AGE_S = 3.0
# A mount that turns faster than this moves by motor, also when it does not say
# so (a follow, or the hand controller of the mount). Degrees for each second.
TURN_RATE = 0.1
# A driver can report the position of a sync this long after the sync. Not for a
# mount that moves: there only the first report after the sync is the sync.
SYNC_S = 0.5
# The mount positions to keep, for a solve of a frame from some seconds ago.
MAX_REPORTS = 20

_TT_MINUS_UTC_S = 69.2


class Site(NamedTuple):
    """The time, and the location of an alt-az mount."""

    utc: datetime.datetime
    lat_deg: float = 0.0
    lon_deg: float = 0.0


class _Report(NamedTuple):
    time: float
    tube: quaternion.quaternion


def _julian(utc: datetime.datetime, extra_s: float = 0.0) -> Tuple[float, float]:
    return 2440587.5, (utc.timestamp() + extra_s) / 86400.0


def tube_rotation(
    ra_deg: float,
    dec_deg: float,
    site: Site,
    altaz: bool,
    flipped: bool = False,
) -> quaternion.quaternion:
    """The rotation from the J2000 frame to the tube of a mount that points to
    ``ra_deg``, ``dec_deg`` (coordinates of date).

    Its z axis is the direction of the tube. The other axes follow the axes of
    the mount. ``flipped``: an equatorial mount on the other side of the pier.
    """
    tt = _julian(site.utc, _TT_MINUS_UTC_S)
    # The matrix turns a J2000 vector into a vector of date.
    q_j2000_to_date = quaternion.from_rotation_matrix(erfa.pnm06a(*tt)).conj()
    ra, dec = math.radians(ra_deg), math.radians(dec_deg)
    if not altaz:
        tube = qt.axis_angle2quat([0, 0, 1], ra) * qt.axis_angle2quat(
            [0, 1, 0], math.pi / 2 - dec
        )
        if flipped:
            tube = tube * qt.axis_angle2quat([0, 0, 1], math.pi)
        return (q_j2000_to_date * tube).normalized()
    sidereal = erfa.gst06a(*_julian(site.utc), *tt) + math.radians(site.lon_deg)
    # z is the zenith and x is south.
    q_date_to_ground = qt.axis_angle2quat([0, 0, 1], sidereal) * qt.axis_angle2quat(
        [0, 1, 0], math.pi / 2 - math.radians(site.lat_deg)
    )
    sky = np.array(
        [
            math.cos(dec) * math.cos(ra),
            math.cos(dec) * math.sin(ra),
            math.sin(dec),
        ]
    )
    x, y, z = quaternion.as_rotation_matrix(q_date_to_ground).T @ sky
    tube = qt.axis_angle2quat([0, 0, 1], math.atan2(y, x)) * qt.axis_angle2quat(
        [0, 1, 0], math.atan2(math.hypot(x, y), z)
    )
    return (q_j2000_to_date * q_date_to_ground * tube).normalized()


def _direction(q: quaternion.quaternion) -> np.ndarray:
    return quaternion.as_rotation_matrix(q)[:, 2]


def _apart_deg(a: quaternion.quaternion, b: quaternion.quaternion) -> float:
    u, v = _direction(a), _direction(b)
    return math.degrees(math.atan2(float(np.linalg.norm(np.cross(u, v))), float(u @ v)))


class MountDeadReckoning:
    """Moves the last known position along with the mount.

    Call :meth:`report` with each mount status and :meth:`anchor` with each
    plate solve. While the mount does not turn, give :meth:`rest` the estimate:
    the next goto starts from it, with the pushes by hand that the IMU saw.
    """

    def __init__(self) -> None:
        self._reports: deque[_Report] = deque(maxlen=MAX_REPORTS)
        # The tube, the camera and the aligned axis at one moment.
        self._base: Optional[Tuple[quaternion.quaternion, ...]] = None
        self._turning_until = -math.inf
        self._synced_at: Optional[float] = None

    def reset(self) -> None:
        self._reports.clear()
        self._base = None
        self._turning_until = -math.inf

    @property
    def time(self) -> Optional[float]:
        """The time of the last mount position."""
        return self._reports[-1].time if self._reports else None

    def in_use(self, now: float) -> bool:
        """True while the mount turns, and until the IMU is good again."""
        return self._base is not None and now < self._turning_until

    def report(self, status: Optional[MountStatus], site: Site, now: float) -> bool:
        """Read a mount status. ``site.utc`` is the time at ``now``. True for a
        new position."""
        if (
            status is None
            or not is_connected(status, now)
            or status.position_at is None
            or status.mount_ra_deg is None
            or status.mount_dec_deg is None
            or (status.moving and now - status.position_at > REPORT_MAX_AGE_S)
        ):
            self.reset()
            return False
        if status.moving:
            self._turning_until = now + SETTLE_S
        last = self._reports[-1] if self._reports else None
        if last is not None and status.position_at <= last.time:
            return False
        moment = site.utc - datetime.timedelta(seconds=now - status.position_at)
        tube = tube_rotation(
            status.mount_ra_deg,
            status.mount_dec_deg,
            site._replace(utc=moment),
            altaz=status.altaz,
            flipped=status.pier_side == PIER_WEST,
        )
        if last is not None:
            self._check_sync(status, last, tube)
        if self._reports:
            seconds = status.position_at - self._reports[-1].time
            if _apart_deg(self._reports[-1].tube, tube) > TURN_RATE * seconds:
                self._turning_until = now + SETTLE_S
        self._reports.append(_Report(status.position_at, tube))
        return True

    def _check_sync(
        self, status: MountStatus, last: _Report, tube: quaternion.quaternion
    ) -> None:
        """A sync changes the position of the mount without a movement. The
        base then gets the new position of the mount."""
        synced = status.synced_at
        if synced is None or last.time >= synced + (0.0 if status.moving else SYNC_S):
            return
        now = self.predict_rotations()
        self._reports.clear()
        self._base = None if now is None else (tube, *now)

    def anchor(self, camera: RaDecRoll, aligned: RaDecRoll, timestamp: float) -> None:
        """Start again from a plate solve of a frame at ``timestamp``."""
        if not self._reports or not camera.valid or not aligned.valid:
            return
        self._base = (self._tube_at(timestamp), *_rotations(camera, aligned))

    def rest(self, camera: RaDecRoll, aligned: RaDecRoll) -> None:
        """Start again from the estimate now, for a mount that does not turn."""
        if self._reports and camera.valid and aligned.valid:
            self._base = (self._reports[-1].tube, *_rotations(camera, aligned))

    def _tube_at(self, timestamp: float) -> quaternion.quaternion:
        """The tube at that time, between two positions of the mount."""
        after = None
        for report in reversed(self._reports):
            if report.time <= timestamp:
                if after is None:
                    return report.tube
                part = (timestamp - report.time) / (after.time - report.time)
                return quaternion.slerp_evaluate(report.tube, after.tube, part)
            after = report
        assert after is not None
        return after.tube

    def predict_rotations(
        self,
    ) -> Optional[Tuple[quaternion.quaternion, quaternion.quaternion]]:
        if self._base is None or not self._reports:
            return None
        tube, camera, aligned = self._base
        turn = self._reports[-1].tube * tube.conj()
        return (turn * camera).normalized(), (turn * aligned).normalized()

    def predict(self) -> Optional[Tuple[RaDecRoll, RaDecRoll]]:
        """The camera and the aligned axis at the last mount position."""
        rotations = self.predict_rotations()
        if rotations is None:
            return None
        camera, aligned = rotations
        return RaDecRoll.from_quaternion(camera), RaDecRoll.from_quaternion(aligned)


def _rotations(
    camera: RaDecRoll, aligned: RaDecRoll
) -> Tuple[quaternion.quaternion, quaternion.quaternion]:
    return (
        qt.radec2q_eq(camera.ra, camera.dec, camera.roll),
        qt.radec2q_eq(aligned.ra, aligned.dec, aligned.roll),
    )
