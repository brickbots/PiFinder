"""The position while the mount turns the telescope (mount_dead_reckoning)."""

import datetime
import math
from types import SimpleNamespace

import numpy as np
import pytest
import quaternion

from PiFinder import calc_utils
from PiFinder.integrator import (
    _advance_with_mount,
    _apply_successful_solve,
    _read_mount,
    _rest_mount,
    _restart_imu,
)
from PiFinder.pointing_model.imu_dead_reckoning import ImuDeadReckoning
from PiFinder.pointing_model.mount_dead_reckoning import (
    REPORT_MAX_AGE_S,
    SETTLE_S,
    MountDeadReckoning,
    Site,
    tube_rotation,
)
from PiFinder.pointing_model.quaternion_transforms import axis_angle2quat
from PiFinder.types.coordinates import RaDecRoll
from PiFinder.types.mount import PIER_EAST, PIER_WEST, MountStatus
from PiFinder.types.positioning import (
    ImuSample,
    Pointing,
    PointingEstimate,
    SolveSource,
    SuccessfulSolve,
)

pytestmark = pytest.mark.unit

UTC = datetime.datetime(2026, 12, 29, 22, 0, tzinfo=datetime.timezone.utc)
SITE = Site(UTC, 50.0, 5.0)
T0 = 1000.0


def _status(ra, dec, at, **values) -> MountStatus:
    return MountStatus(
        **{
            "phase": "MOUNT_TRACKING",
            "text": "",
            "distance_deg": None,
            "step_deg": 1.0,
            "model": "",
            "updated": at,
            "mount_ra_deg": ra,
            "mount_dec_deg": dec,
            "position_at": at,
            **values,
        }
    )


def _site(at, site=SITE) -> Site:
    return site._replace(utc=UTC + datetime.timedelta(seconds=at - T0))


def _report(mount, ra, dec, at, now=None, **values) -> bool:
    now = at if now is None else now
    status = _status(ra, dec, at, **{"updated": now, **values})
    return mount.report(status, _site(now), now)


def _j2000(ra, dec) -> tuple:
    return calc_utils.jnow_to_j2000(ra, dec, UTC)


def _axis(ra, dec, roll=0.0) -> RaDecRoll:
    return RaDecRoll(ra, dec, roll, deg=True)


def _off_deg(axis: RaDecRoll, ra, dec) -> float:
    def vector(a, d):
        return np.array(
            [math.cos(d) * math.cos(a), math.cos(d) * math.sin(a), math.sin(d)]
        )

    u, v = vector(axis.ra, axis.dec), vector(math.radians(ra), math.radians(dec))
    return math.degrees(math.atan2(np.linalg.norm(np.cross(u, v)), u @ v))


def _started(ra=80.0, dec=20.0, **values) -> MountDeadReckoning:
    """A mount that stands still, with the camera on the same point."""
    mount = MountDeadReckoning()
    _report(mount, ra, dec, T0, **values)
    here = _axis(*_j2000(ra, dec), 10.0)
    mount.anchor(here, here, T0)
    return mount


@pytest.mark.parametrize("altaz", [False, True])
def test_the_tube_points_to_the_mount_position(altaz):
    tube = tube_rotation(80.0, 20.0, SITE, altaz)
    assert _off_deg(RaDecRoll.from_quaternion(tube), *_j2000(80.0, 20.0)) < 0.01


@pytest.mark.parametrize("altaz", [False, True])
@pytest.mark.parametrize("target", [(140.0, 55.0), (30.0, -10.0)])
def test_a_long_goto_ends_at_the_target(altaz, target):
    mount = _started(altaz=altaz)
    assert not mount.in_use(T0)
    for step in range(1, 21):
        part = step / 20
        ra = 80.0 + (target[0] - 80.0) * part
        dec = 20.0 + (target[1] - 20.0) * part
        _report(mount, ra, dec, T0 + step, moving=True, altaz=altaz)
    assert mount.in_use(T0 + 20)
    camera, aligned = mount.predict()
    assert _off_deg(camera, *_j2000(*target)) < 0.01
    assert _off_deg(aligned, *_j2000(*target)) < 0.01


def test_an_error_of_the_mount_position_stays_small():
    """The mount is 3 degrees off in RA, before and after the goto. The
    direction of the turn is then a little wrong."""
    mount = MountDeadReckoning()
    _report(mount, 83.0, 20.0, T0)
    here = _axis(*_j2000(80.0, 20.0))
    mount.anchor(here, here, T0)
    _report(mount, 123.0, 50.0, T0 + 1, moving=True)
    assert _off_deg(mount.predict()[0], *_j2000(120.0, 50.0)) < 1.0


def test_an_equatorial_mount_keeps_the_roll_and_an_altaz_mount_does_not():
    """Seen against the pole, only an alt-az mount turns the camera."""
    rolls = {}
    for altaz in (False, True):
        mount = _started(altaz=altaz)
        _report(mount, 140.0, 20.0, T0 + 1, moving=True, altaz=altaz)
        rolls[altaz] = math.degrees(mount.predict()[0].roll) % 360.0
    assert rolls[False] == pytest.approx(10.0, abs=0.5)
    assert abs(rolls[True] - 10.0) > 5.0


def test_a_pier_flip_turns_the_camera_over():
    mount = _started(pier_side=PIER_EAST)
    _report(mount, 140.0, 20.0, T0 + 1, moving=True, pier_side=PIER_WEST)
    camera, _aligned = mount.predict()
    assert math.degrees(camera.roll) % 360.0 == pytest.approx(190.0, abs=0.5)
    assert _off_deg(camera, *_j2000(140.0, 20.0)) < 0.01


def test_the_sky_turns_over_a_still_altaz_mount():
    """Tracking off: the mount reports a new RA for the same direction."""
    mount = _started(altaz=True)
    minute = 60.0
    ra = 80.0 + 360.0 * minute / 86164.1
    _report(mount, ra, 20.0, T0 + minute, altaz=True)
    tube = mount._reports
    turn = tube[-1].tube * tube[0].tube.conj()
    assert 2 * math.degrees(math.acos(min(1.0, abs(turn.w)))) == pytest.approx(
        0.25, abs=0.01
    )


def test_it_stays_in_use_until_the_imu_is_good_again():
    mount = _started()
    _report(mount, 90.0, 20.0, T0 + 1, moving=True)
    _report(mount, 90.0, 20.0, T0 + 2)
    assert mount.in_use(T0 + 1 + SETTLE_S - 0.1)
    assert not mount.in_use(T0 + 2 + SETTLE_S)


def test_a_turn_that_the_mount_does_not_name_counts():
    """The hand controller of the mount, or a follow."""
    mount = _started()
    _report(mount, 81.0, 20.0, T0 + 1)
    assert mount.in_use(T0 + 1)


def test_tracking_is_not_a_turn():
    mount = _started()
    for second in range(1, 10):
        _report(mount, 80.0 + 0.0042 * second, 20.0, T0 + second)
    assert not mount.in_use(T0 + 9)


def test_a_sync_is_not_a_movement():
    mount = _started()
    _report(mount, 85.0, 22.0, T0 + 1, synced_at=T0 + 0.5)
    assert not mount.in_use(T0 + 1)
    assert _off_deg(mount.predict()[0], *_j2000(80.0, 20.0)) < 0.01
    _report(mount, 115.0, 22.0, T0 + 2, synced_at=T0 + 0.5, moving=True)
    assert _off_deg(mount.predict()[0], *_j2000(110.0, 20.0)) < 0.7


def test_a_goto_right_after_a_sync_counts():
    mount = _started()
    synced = T0 + 0.1
    _report(mount, 85.0, 20.0, T0 + 0.2, synced_at=synced, moving=True)
    _report(mount, 88.0, 20.0, T0 + 0.5, synced_at=synced, moving=True)
    assert _off_deg(mount.predict()[0], *_j2000(83.0, 20.0)) < 0.1


def test_a_solve_counts_from_the_time_of_its_frame():
    """The solve arrives after the mount moved on."""
    mount = _started()
    for second in range(1, 5):
        _report(mount, 80.0 + 2 * second, 20.0, T0 + second, moving=True)
    here = _axis(*_j2000(83.0, 20.0))
    mount.anchor(here, here, T0 + 1.5)
    assert _off_deg(mount.predict()[0], *_j2000(88.0, 20.0)) < 0.01


@pytest.mark.parametrize(
    "change",
    [
        {"phase": "MOUNT_UNKNOWN"},
        {"mount_ra_deg": None},
        {"position_at": None},
    ],
)
def test_without_a_mount_position_the_imu_stays(change):
    mount = _started()
    _report(mount, 90.0, 20.0, T0 + 1, moving=True)
    mount.report(
        _status(100.0, 20.0, T0 + 2, **{"moving": True, **change}),
        _site(T0 + 2),
        T0 + 2,
    )
    assert not mount.in_use(T0 + 2)
    assert mount.predict() is None


def test_an_old_position_of_a_moving_mount_is_not_used():
    mount = _started()
    _report(mount, 90.0, 20.0, T0 + 1, moving=True)
    late = T0 + 1 + REPORT_MAX_AGE_S + 0.1
    _report(mount, 90.0, 20.0, T0 + 1, now=late, moving=True)
    assert not mount.in_use(late)


# ── In the integrator ───────────────────────────────────────────────


class _State:
    """The parts of the shared state that the integrator reads."""

    def __init__(self, locked=True):
        self.status = None
        self.utc = UTC
        self.site = SimpleNamespace(lat=50.0, lon=5.0, lock=locked)

    def mount_status(self):
        return self.status

    def datetime(self):
        return self.utc

    def location(self):
        return self.site


def _solve(ra, dec, at, quat) -> SuccessfulSolve:
    here = Pointing(*_j2000(ra, dec), 10.0)
    return SuccessfulSolve(
        camera=here,
        aligned=here,
        imu_anchor=quat,
        last_solve_attempt=at,
        last_solve_success=at,
    )


def test_the_estimate_follows_the_mount_and_then_the_imu():
    """The IMU sees nothing of the goto, and is used again after it."""
    state, mount, idr = _State(), MountDeadReckoning(), ImuDeadReckoning("flat")
    quat = quaternion.one
    estimate = _apply_successful_solve(
        PointingEstimate(), _solve(80.0, 20.0, T0, quat), idr
    )
    state.status = _status(80.0, 20.0, T0 + 0.1, altaz=True)
    assert _read_mount(mount, state, T0 + 0.1)
    _rest_mount(mount, estimate)
    state.status = _status(140.0, 50.0, T0 + 1, altaz=True, moving=True)
    assert _read_mount(mount, state, T0 + 1)
    assert mount.in_use(T0 + 1)

    assert _advance_with_mount(estimate, mount)
    assert not _advance_with_mount(estimate, mount)
    assert estimate.solve_source == SolveSource.MOUNT
    assert estimate.estimate_time == T0 + 1
    aligned = estimate.pointing.aligned.estimate
    assert _off_deg(aligned.as_radecroll(), *_j2000(140.0, 50.0)) < 0.02
    # The last plate solve is still the plate solve.
    assert estimate.pointing.aligned.solve.RA == _j2000(80.0, 20.0)[0]

    turned = axis_angle2quat([0, 0, 1], 0.2)
    _restart_imu(estimate, idr, ImuSample(turned, T0 + 10, 3, False))
    camera, _aligned = idr.predict(turned)
    assert _off_deg(camera, *_j2000(140.0, 50.0)) < 0.02
    assert estimate.imu_anchor == turned


@pytest.mark.parametrize("missing", ["time", "location", "mount"])
def test_the_imu_stays_without_time_location_or_mount(missing):
    state = _State(locked=missing != "location")
    if missing == "time":
        state.utc = None
    if missing != "mount":
        state.status = _status(80.0, 20.0, T0, altaz=True, moving=True)
    mount = MountDeadReckoning()
    assert not _read_mount(mount, state, T0)
    assert not mount.in_use(T0)


def test_an_equatorial_mount_needs_no_location():
    state = _State(locked=False)
    state.status = _status(80.0, 20.0, T0)
    assert _read_mount(MountDeadReckoning(), state, T0)
