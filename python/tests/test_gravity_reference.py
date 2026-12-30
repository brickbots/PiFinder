"""Gravity as a second reference for the tilt (PiFinder.pointing_model.gravity_reference)."""

import math

import numpy as np
import pytest
import quaternion

import PiFinder.pointing_model.quaternion_transforms as qt
from PiFinder.pointing_model.gravity_reference import (
    MAX_AGE_S,
    MIN_PLACES,
    GravityReference,
)
from PiFinder.pointing_model.imu_dead_reckoning import ImuDeadReckoning
from PiFinder.types.coordinates import RaDecRoll

pytestmark = pytest.mark.unit

IMU2CAM = ImuDeadReckoning._q_imu2cam("left")
# The latitude of the telescope: the direction "up" on the sky.
UP = np.array([math.cos(0.9), 0.0, math.sin(0.9)])


def turn(vector_deg):
    return quaternion.from_rotation_vector(np.radians(vector_deg))


class Telescope:
    """A telescope with an IMU. ``tilt`` is an error of the IMU (degrees)."""

    def __init__(self):
        # The IMU frame has z up. Its turn around z is not known.
        axis = np.cross([0.0, 0.0, 1.0], UP)
        axis *= math.acos(UP[2]) / np.linalg.norm(axis)
        self.ground2x = quaternion.from_rotation_vector(axis) * turn([0, 0, 77.0])
        self.time = 1000.0
        self.rng = np.random.default_rng(4)
        self.point(0.4, 0.8)

    def point(self, ra, dec):
        """``ra`` and ``dec`` on the ground: the sky turns over it."""
        self.ra, self.dec = ra, dec

    def sample(self, tilt=(0.0, 0.0, 0.0)):
        roll = 0.3 + 0.4 * math.sin(self.ra)
        ground2cam = qt.radec2q_eq(self.ra, self.dec, roll)
        x2imu = turn(tilt) * self.ground2x.conj() * ground2cam * IMU2CAM.conj()
        ra = self.ra + qt.SIDEREAL_RAD_S * self.time
        return RaDecRoll(ra, self.dec, roll), x2imu.normalized(), self.time

    def rest(self, gravity, tilt=(0.0, 0.0, 0.0)):
        """Two solves at one place. The result is the correction there."""
        for _solve in range(2):
            self.time += 2.0
            result = gravity.tilt(*self.sample(tilt), IMU2CAM)
        return result

    def visit(self, gravity, places, noise_deg=0.0):
        for _place in range(places):
            self.point(self.rng.uniform(-0.6, 0.6), self.rng.uniform(0.3, 1.2))
            self.time += 10.0
            tilt = self.rng.normal(0, 1, 3) * [noise_deg, noise_deg, 0.0]
            result = self.rest(gravity, tilt)
        return result


def size_deg(vector):
    return math.degrees(float(np.linalg.norm(vector)))


def apart_deg(a, b):
    q = qt.radec2q_eq(a.ra, a.dec, 0.0), qt.radec2q_eq(b.ra, b.dec, 0.0)
    axes = [quaternion.as_rotation_matrix(x)[:, 2] for x in q]
    return math.degrees(math.acos(min(1.0, float(axes[0] @ axes[1]))))


def test_a_good_imu_gets_no_correction():
    gravity, telescope = GravityReference(), Telescope()
    for _place in range(20):
        assert size_deg(telescope.visit(gravity, 1, noise_deg=0.5)) < 0.1


def test_the_turn_around_the_vertical_does_not_count():
    gravity, telescope = GravityReference(), Telescope()
    telescope.visit(gravity, 6)
    telescope.point(0.2, 0.7)
    assert size_deg(telescope.rest(gravity, [0.0, 0.0, 15.0])) < 0.01


@pytest.mark.parametrize("tilt", [[8.0, 0.0, 0.0], [0.0, -12.0, 0.0], [5.0, 6.0, 20.0]])
def test_a_wrong_tilt_at_the_last_solve(tilt):
    """The position after the push is better, without a jump at its start."""
    gravity, telescope = GravityReference(), Telescope()
    telescope.visit(gravity, 8, noise_deg=0.3)
    telescope.point(0.1, 0.6)
    telescope.time += 10.0
    correction = telescope.rest(gravity, tilt)
    camera, imu, _when = telescope.sample(tilt)
    plain, helped = ImuDeadReckoning("left"), ImuDeadReckoning("left")
    helped.tilt = correction
    for reckoner in (plain, helped):
        reckoner.solve(camera, camera, imu)
    assert apart_deg(helped.predict(imu)[0], camera) < 0.001
    # The start of the push: no jump.
    telescope.point(0.1 + math.radians(0.2), 0.6)
    _camera, imu, _when = telescope.sample(tilt)
    assert apart_deg(helped.predict(imu)[0], plain.predict(imu)[0]) < 0.3
    # The end of the push: the tilt of the IMU is good again.
    telescope.point(0.6, 0.9)
    camera, imu, _when = telescope.sample([0.0, 0.0, tilt[2]])
    before = apart_deg(plain.predict(imu)[0], camera)
    after = apart_deg(helped.predict(imu)[0], camera)
    assert before > 2.0
    assert after < 0.4 * before


def test_no_correction_with_few_places():
    gravity, telescope = GravityReference(), Telescope()
    telescope.visit(gravity, MIN_PLACES - 2)
    telescope.point(0.1, 0.6)
    assert not np.any(telescope.rest(gravity, [10.0, 0.0, 0.0]))


def test_old_places_do_not_count():
    gravity, telescope = GravityReference(), Telescope()
    telescope.visit(gravity, 10)
    telescope.time += MAX_AGE_S + 60.0
    telescope.point(0.1, 0.6)
    assert not np.any(telescope.rest(gravity, [10.0, 0.0, 0.0]))


def test_a_clock_step_back_starts_again():
    gravity, telescope = GravityReference(), Telescope()
    telescope.visit(gravity, 10)
    telescope.time -= 500.0
    telescope.point(0.1, 0.6)
    assert not np.any(telescope.rest(gravity, [10.0, 0.0, 0.0]))


def test_a_wrong_type_gives_no_correction():
    """With a wrong PiFinder Type, "up" is at a different point for each
    place, so gravity is no reference."""
    gravity, telescope = GravityReference(), Telescope()
    wrong = IMU2CAM * turn([0.0, 90.0, 0.0])
    used = 0
    for _place in range(40):
        telescope.visit(gravity, 1)
        camera, imu, _when = telescope.sample()
        telescope.time += 1.0
        used += np.any(gravity.tilt(camera, imu, telescope.time, wrong))
    assert used == 0


def test_a_new_imu_frame_is_not_a_tilt_error():
    gravity, telescope = GravityReference(), Telescope()
    telescope.visit(gravity, 10)
    telescope.point(0.1, 0.6)
    assert not np.any(telescope.rest(gravity, [40.0, 0.0, 0.0]))


@pytest.mark.parametrize(
    "imu", [None, quaternion.quaternion(np.nan), quaternion.quaternion(0, 0, 0, 0)]
)
def test_a_bad_sample_gives_no_correction(imu):
    gravity, telescope = GravityReference(), Telescope()
    telescope.visit(gravity, 6)
    camera, _imu, when = telescope.sample()
    assert not np.any(gravity.tilt(camera, imu, when + 1.0, IMU2CAM))
