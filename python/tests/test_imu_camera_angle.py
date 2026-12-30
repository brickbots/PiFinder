"""The learned IMU to camera rotation (PiFinder.pointing_model.imu_camera_angle)."""

import json
import math
import queue
import types
from unittest.mock import Mock

import numpy as np
import pytest
import quaternion

import PiFinder.pointing_model.quaternion_transforms as qt
from PiFinder.integrator import ImuAngleWarning, _update_imu_rotation
from PiFinder.pointing_model.imu_camera_angle import (
    BLEND_STEP,
    MAX_PUSHES,
    MIN_LARGE,
    MIN_PROOF,
    TURN_PUSHES,
    ImuCameraAngle,
    fit_correction,
)
from PiFinder.pointing_model.imu_dead_reckoning import ImuDeadReckoning
from PiFinder.types.coordinates import RaDecRoll

pytestmark = pytest.mark.unit

FIXED = ImuDeadReckoning._q_imu2cam("left")
ERROR = np.radians([0.4, -3.9, 0.5])
SKY = 2 * math.pi / 86164.1


class Device:
    """A telescope with an IMU whose rotation to the camera is ``error`` off."""

    def __init__(self, error=ERROR, seed=1):
        self.real = FIXED * quaternion.from_rotation_vector(np.array(error))
        self.ground = quaternion.from_rotation_vector(np.array([0.3, -0.8, 1.1]))
        self.rng = np.random.default_rng(seed)
        self.time = 1000.0
        self.az, self.alt = 1.0, 0.7

    def solve(self, noise_deg=0.0):
        """A plate solve and its IMU sample. The sky turns with the time."""
        ra, dec = self.az + SKY * self.time, self.alt
        roll = 0.2 + 0.5 * math.sin(self.az)
        q_ground2cam = qt.radec2q_eq(self.az, self.alt, roll)
        noise = quaternion.from_rotation_vector(
            np.radians(self.rng.normal(0, 1, 3) * noise_deg)
        )
        imu = self.ground * q_ground2cam * self.real.conj() * noise
        return RaDecRoll(ra, dec, roll), imu.normalized(), self.time

    def push(self, angle, noise_deg=0.0, seconds=8.0, imu_fault=None):
        """Two solves at rest, a push, and two solves at the new place."""
        for step in range(2):
            self.time += 2.0
            yield self.solve()
        self.az += self.rng.uniform(-1.2, 1.2)
        self.alt = self.rng.uniform(0.3, 1.2)
        self.time += seconds
        camera, imu, when = self.solve(noise_deg)
        if imu_fault is not None:
            imu = imu * imu_fault
        yield camera, imu, when
        self.time += 2.0
        yield camera, imu, self.time


def feed(angle, device, pushes, **kwargs):
    learned = 0
    for _push in range(pushes):
        for sample in device.push(angle, **kwargs):
            learned += angle.observe(*sample)
    return learned


def off_deg(angle, device):
    q = angle.rotation().conj() * device.real
    return math.degrees(qt.get_quat_angular_diff(quaternion.one, q))


def test_learns_the_rotation_of_the_device():
    angle, device = ImuCameraAngle(FIXED), Device()
    assert off_deg(angle, device) == pytest.approx(3.95, abs=0.05)
    feed(angle, device, 25, noise_deg=0.3)
    assert angle.in_use()
    assert off_deg(angle, device) < 0.6


def test_the_position_after_a_push_is_better():
    angle, device = ImuCameraAngle(FIXED), Device()
    feed(angle, device, 25, noise_deg=0.2)
    fixed, learned = ImuDeadReckoning("left"), ImuDeadReckoning("left")
    learned.q_imu2cam = angle.rotation()
    camera, imu, _when = device.solve()
    fixed.solve(camera, camera, imu)
    learned.solve(camera, camera, imu)
    device.az += 0.6
    device.alt -= 0.2
    camera, imu, _when = device.solve()

    def error(reckoner):
        got = reckoner.predict(imu)[0]
        return math.degrees(
            math.hypot(
                (got.ra - camera.ra + math.pi) % (2 * math.pi) - math.pi,
                got.dec - camera.dec,
            )
        )

    assert error(fixed) > 1.0
    assert error(learned) < 0.3


def test_not_in_use_before_the_proof():
    angle, device = ImuCameraAngle(FIXED), Device()
    # The first push has no prediction to compare.
    feed(angle, device, MIN_PROOF)
    assert not angle.in_use()
    assert angle.rotation() == FIXED


def test_the_correction_blends_in_slowly():
    angle, device = ImuCameraAngle(FIXED), Device()
    weights = []
    for _push in range(25):
        feed(angle, device, 1)
        weights.append(angle.weight)
    assert max(np.diff(weights)) <= BLEND_STEP + 1e-9
    assert weights[-1] == 1.0
    half = weights.index(next(w for w in weights if w >= 0.45))
    assert MIN_PROOF < half < 15


def test_a_device_without_an_error_keeps_the_fixed_rotation():
    angle, device = ImuCameraAngle(FIXED), Device(error=[0.0, 0.0, 0.0])
    feed(angle, device, 30, noise_deg=0.5)
    assert off_deg(angle, device) < 0.5


@pytest.mark.parametrize("noise", [0.3, 1.0, 2.0])
def test_a_bad_imu_does_not_get_worse(noise):
    """Devices that need no correction: a noisy IMU gives no proof."""
    used = pushes = 0
    for seed in range(20):
        angle, device = ImuCameraAngle(FIXED), Device([0.0, 0.0, 0.0], seed)
        for _push in range(40):
            used += angle.weight
            pushes += 1
            feed(angle, device, 1, noise_deg=noise)
    assert used / pushes < 0.02


def test_stops_soon_when_the_camera_turned():
    angle, device = ImuCameraAngle(FIXED), Device()
    feed(angle, device, 40, noise_deg=0.2)
    assert angle.in_use()
    # The error is now on the other side: the correction makes it worse.
    device.real = FIXED * quaternion.from_rotation_vector(-ERROR)
    feed(angle, device, 5, noise_deg=0.2)
    assert not angle.in_use()
    assert angle.rotation() == FIXED


def test_a_too_large_correction_is_not_in_use():
    angle, device = ImuCameraAngle(FIXED), Device(error=np.radians([0, 25.0, 0]))
    feed(angle, device, 40)
    assert angle.correction_deg() > 10.0
    assert angle.rotation() == FIXED


@pytest.mark.parametrize("axis", [[1, 0, 0], [0, 1, 0], [0, 0, 1], [1, 1, 0]])
@pytest.mark.parametrize("error", [25.0, 90.0, 120.0, 180.0])
def test_a_wrong_type_is_found_and_not_corrected(axis, error):
    """The fit can stop at a small correction, which must not be in use."""
    axis = np.array(axis) / np.linalg.norm(axis)
    angle, device = ImuCameraAngle(FIXED), Device(error=np.radians(error) * axis)
    for _push in range(30):
        feed(angle, device, 1, noise_deg=0.3)
        assert angle.pushes < MIN_LARGE or not angle.in_use()
    assert angle.large_error_deg() == pytest.approx(error, abs=3.0)


def test_pushes_around_one_axis_give_the_smallest_error():
    camera = np.outer([0.3, -0.5, 0.8, 0.4, -0.6], [0.0, 1.0, 0.0])
    camera += np.random.default_rng(1).normal(0, 0.005, camera.shape)
    turn = quaternion.from_rotation_vector(np.radians([25.0, 0.0, 0.0]))
    imu = camera @ quaternion.as_rotation_matrix(turn).T
    imu += np.random.default_rng(2).normal(0, 0.005, camera.shape)
    correction = np.degrees(np.linalg.norm(fit_correction(camera, imu)))
    assert correction == pytest.approx(25.0, abs=2.0)


def some_pushes(rng, count, smallest, largest):
    turns = rng.normal(size=(count, 3))
    turns /= np.linalg.norm(turns, axis=1)[:, None]
    return turns * np.radians(rng.uniform(smallest, largest, count))[:, None]


def turned(correction, camera, rng, noise_deg=0.3):
    matrix = quaternion.as_rotation_matrix(quaternion.from_rotation_vector(correction))
    return camera @ matrix.T + np.radians(rng.normal(0, noise_deg, camera.shape))


def apart_deg(a, b):
    a, b = (quaternion.from_rotation_vector(v) for v in (a, b))
    return math.degrees(qt.get_quat_angular_diff(a, b))


@pytest.mark.parametrize("error", [0.0, 4.0, 10.0, 30.0, 45.0, 90.0, 150.0, 179.0])
def test_the_fit_finds_an_error_of_each_size(error):
    for seed in range(20):
        rng = np.random.default_rng(seed)
        real = some_pushes(rng, 1, error, error)[0]
        camera = some_pushes(rng, 20, 5.0, 40.0)
        got = fit_correction(camera, turned(real, camera, rng))
        assert apart_deg(got, real) < 1.0


@pytest.mark.parametrize("error", [4.0, 90.0])
def test_bad_pushes_do_not_move_the_fit(error):
    for seed in range(20):
        rng = np.random.default_rng(seed)
        real = some_pushes(rng, 1, error, error)[0]
        camera = some_pushes(rng, 20, 5.0, 40.0)
        imu = turned(real, camera, rng)
        imu[::5] = some_pushes(rng, 4, 20.0, 40.0)
        assert apart_deg(fit_correction(camera, imu), real) < 1.5


def test_small_pushes_do_not_replace_the_big_ones():
    for seed in range(5):
        rng = np.random.default_rng(seed)
        angle = ImuCameraAngle(FIXED)
        camera = np.concatenate(
            [some_pushes(rng, 20, 20.0, 40.0), some_pushes(rng, 120, 2.0, 4.0)]
        )
        for push in zip(camera, turned(ERROR, camera, rng)):
            angle._learn(*push)
        assert angle.pushes == MAX_PUSHES
        assert apart_deg(angle.correction, ERROR) < 0.6


@pytest.mark.parametrize("error", [0.0, 4.0, 8.0])
def test_a_small_error_gives_no_message(error):
    for seed in range(10):
        angle = ImuCameraAngle(FIXED)
        device = Device(error=np.radians([0.0, error, 0.0]), seed=seed)
        for _push in range(20):
            feed(angle, device, 1, noise_deg=0.5)
            assert angle.large_error_deg() is None


def test_one_message_for_each_start(tmp_path):
    path = tmp_path / "angle.json"
    device = Device(error=np.radians([0.0, 90.0, 0.0]))
    for _start in range(2):
        angle = ImuCameraAngle(FIXED, path=path)
        messages: queue.Queue = queue.Queue()
        warning = ImuAngleWarning(messages)
        # The pushes of an earlier start do not count.
        feed(angle, device, MIN_LARGE - 1)
        warning.check(angle)
        assert messages.empty()
        for _push in range(5):
            feed(angle, device, 1)
            warning.check(angle)
        kind, text = messages.get_nowait()
        assert kind == "SETUP"
        assert "90°" in text and "PiFinder Type" in text
        assert messages.empty()


def test_a_camera_that_turned_drops_the_old_pushes():
    angle, device = ImuCameraAngle(FIXED), Device()
    feed(angle, device, 40, noise_deg=0.3)
    assert angle.in_use()
    device.real = FIXED * quaternion.from_rotation_vector(np.radians([0, 4.0, 0]))
    before = angle.pushes
    for _push in range(2 * TURN_PUSHES):
        feed(angle, device, 1, noise_deg=0.3)
        if angle.pushes < before:
            break
    assert angle.pushes == TURN_PUSHES
    # The new correction must prove itself first.
    assert angle.rotation() == FIXED
    feed(angle, device, 20, noise_deg=0.3)
    assert angle.in_use()
    assert off_deg(angle, device) < 1.0


def test_a_camera_that_did_not_turn_keeps_its_pushes():
    for seed in range(10):
        angle, device = ImuCameraAngle(FIXED), Device(seed=seed)
        learned = feed(angle, device, 50, noise_deg=0.5)
        assert angle.pushes == learned


def test_a_push_with_a_wrong_size_does_not_count():
    angle, device = ImuCameraAngle(FIXED), Device()
    feed(angle, device, 10)
    jump = quaternion.from_rotation_vector(np.array([0.0, 1.5, 0.0]))
    pushes = angle.pushes
    device.rng = np.random.default_rng(8)
    assert feed(angle, device, 1, imu_fault=jump) == 0
    assert angle.pushes == pushes


def test_learns_again_after_the_camera_turned():
    angle, device = ImuCameraAngle(FIXED), Device()
    feed(angle, device, 30, noise_deg=0.2)
    device.real = FIXED * quaternion.from_rotation_vector(np.radians([0.4, 2.0, 0.5]))
    feed(angle, device, 60, noise_deg=0.2)
    assert angle.in_use()
    assert off_deg(angle, device) < 0.6
    assert angle.pushes == MAX_PUSHES


@pytest.mark.parametrize("case", ["slow push", "small move", "no rest", "no IMU"])
def test_no_push(case):
    angle, device = ImuCameraAngle(FIXED), Device()
    if case == "slow push":
        assert feed(angle, device, 5, seconds=70.0) == 0
    elif case == "small move":
        for _solve in range(20):
            device.time += 2.0
            device.az += 0.0005
            assert not angle.observe(*device.solve())
    elif case == "no rest":
        for _solve in range(20):
            device.time += 2.0
            device.az += 0.1
            assert not angle.observe(*device.solve())
    else:
        for sample in device.push(angle):
            assert not angle.observe(sample[0], None, sample[2])
            zero = quaternion.quaternion(0, 0, 0, 0)
            assert not angle.observe(sample[0], zero, sample[2])
            nan = quaternion.quaternion(np.nan, 0, 0, 0)
            assert not angle.observe(sample[0], nan, sample[2])
    assert angle.pushes == 0


def test_kept_for_the_next_night(tmp_path):
    path = tmp_path / "angle.json"
    angle, device = ImuCameraAngle(FIXED, "left", path), Device()
    feed(angle, device, 25, noise_deg=0.2)
    again = ImuCameraAngle(FIXED, "left", path)
    assert again.in_use() and again.pushes == angle.pushes
    assert again.weight == pytest.approx(angle.weight, abs=0.01)
    assert np.allclose(again.correction, angle.correction, atol=1e-4)
    # Another geometry does not use it.
    assert ImuCameraAngle(FIXED, "right", path).pushes == 0


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[]",
        "{}",
        '{"key": "left", "weight": 1, "pushes": [[1, 2]], "proof": []}',
        '{"key": "left", "pushes": [], "proof": []}',
        '{"key": "left", "weight": 1, "pushes": [[[1, 2, 3], [NaN, 1, 1]]], "proof": []}',
    ],
)
def test_a_bad_file_gives_the_fixed_rotation(tmp_path, text):
    path = tmp_path / "angle.json"
    path.write_text(text)
    angle = ImuCameraAngle(FIXED, "left", path)
    assert angle.pushes == 0
    assert angle.rotation() == FIXED
    feed(angle, Device(), 2)
    assert len(json.loads(path.read_text())["pushes"]) == 2


def test_a_file_that_cannot_be_written(tmp_path):
    folder = tmp_path / "file"
    folder.write_text("")
    angle = ImuCameraAngle(FIXED, "left", folder / "angle.json")
    assert feed(angle, Device(), 2) == 2


def test_replay_and_simulator_use_the_fixed_rotation():
    angle, device = ImuCameraAngle(FIXED), Device()
    feed(angle, device, 25)
    reckoner, gravity = ImuDeadReckoning("left"), Mock()
    gravity.tilt.return_value = np.ones(3)
    pushes = angle.pushes

    def update(live):
        for camera, imu, when in device.push(angle):
            result = types.SimpleNamespace(
                camera=types.SimpleNamespace(as_radecroll=lambda c=camera: c),
                imu_anchor=imu,
                last_solve_success=when,
            )
            _update_imu_rotation(reckoner, angle, gravity, result, live=live)

    update(live=False)
    assert angle.pushes == pushes
    assert reckoner.q_imu2cam == FIXED
    assert not np.any(reckoner.tilt)
    gravity.reset.assert_called()
    gravity.tilt.assert_not_called()
    update(live=True)
    assert np.all(reckoner.tilt == 1.0)
    assert angle.pushes > pushes
    assert reckoner.q_imu2cam == angle.rotation() != FIXED
