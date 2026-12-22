"""
Learn the rotation from the IMU to the camera.

ImuDeadReckoning uses a fixed rotation for each screen direction. The real
one differs by some degrees from device to device, so the position is wrong
after a push of the telescope, until the next plate solve.

When the telescope stands still before and after a push, two plate solves
give the turn of the camera, and two IMU samples give the turn of the IMU.
Both are the same turn, seen in two frames:

    turn_imu = C * turn_camera      (rotation vectors)

C is the error of the fixed rotation (the correction). A fit over the last
pushes gives C. This is the hand-eye calibration problem. Tak Kaneko solves
it for PiFinder in https://github.com/brickbots/PiFinder/pull/484.

A wrong rotation makes the position worse, so there are four checks:

* The size of a turn does not depend on C. A push where the two sizes differ
  has a wrong IMU sample or a wrong solve, and does not count (_same_size).
* The fit starts from the fixed rotation, and one bad push has little weight.
* A correction above MAX_CORRECTION_DEG is not in use.
* The correction predicts each push before it learns from it. The errors of
  these predictions are the proof. PiFinder starts with the fixed rotation and
  blends the correction in slowly, as far as the proof goes (_proven_part). A
  correction that gets worse stops at once.

See docs/adr/0063-learn-the-imu-to-camera-rotation.md.
"""

import json
import logging
import math
import os
from pathlib import Path
from typing import Optional

import numpy as np
import quaternion

import PiFinder.pointing_model.quaternion_transforms as qt
from PiFinder.types.coordinates import RaDecRoll

logger = logging.getLogger("IMU.CameraAngle")

# Two solves closer than this: the telescope stands still.
STILL_DEG = 0.1
# A push: the telescope moved more than this, in less than this time. The IMU
# drifts during a longer time.
MIN_PUSH_DEG = 2.0
MAX_PUSH_S = 60.0
# The pushes in the fit. An old push counts less: half after HALF_LIFE pushes.
MAX_PUSHES = 60
HALF_LIFE = 20.0
# The usual error of the fixed rotation, and of a push (degrees, and a part of
# the size of the push).
USUAL_CORRECTION_DEG = 3.0
PUSH_NOISE_DEG = 0.4
PUSH_NOISE_PART = 0.01
# The difference in size between the turn of the IMU and of the camera.
SIZE_NOISE_DEG = 1.0
SIZE_NOISE_PART = 0.1
MAX_CORRECTION_DEG = 10.0
# The proof is over the last PROOF_PUSHES, or over all when there are fewer, but
# not fewer than MIN_PROOF.
PROOF_PUSHES = 30
MIN_PROOF = 5
# The mean gain, as a number of times its own uncertainty: the blend starts at
# SURE_START and is complete at SURE_FULL. One push counts for PROOF_CLIP_DEG
# at most.
SURE_START = 1.5
SURE_FULL = 3.0
PROOF_CLIP_DEG = 2.0
# The blend grows by this part for each push.
BLEND_STEP = 0.1
# The gain over this number of the last pushes must not be negative.
STOP_PUSHES = 4

_SIDEREAL_RAD_S = 2.0 * math.pi / 86164.1
_BORESIGHT = np.array([0.0, 0.0, 1.0])


def _turn(v: np.ndarray) -> np.ndarray:
    """The rotation matrix of a rotation vector."""
    return quaternion.as_rotation_matrix(quaternion.from_rotation_vector(v))


def _turn_vector(q: quaternion.quaternion) -> np.ndarray:
    """The rotation vector of the short way (180 degrees or less)."""
    return quaternion.as_rotation_vector(q if q.w >= 0 else -q)


def _same_size(camera: np.ndarray, imu: np.ndarray) -> bool:
    size = math.degrees(float(np.linalg.norm(camera)))
    other = math.degrees(float(np.linalg.norm(imu)))
    return abs(size - other) <= SIZE_NOISE_DEG + SIZE_NOISE_PART * size


def fit_correction(camera: np.ndarray, imu: np.ndarray) -> np.ndarray:
    """The correction (rotation vector, radians) from the turns of the camera
    and of the IMU, one row for each push, the newest last."""
    usual = math.radians(USUAL_CORRECTION_DEG)
    noise = math.radians(PUSH_NOISE_DEG) + PUSH_NOISE_PART * np.linalg.norm(
        camera, axis=1
    )
    age = np.arange(len(camera))[::-1]
    known = 0.5 ** (age / HALF_LIFE) / noise**2
    x = np.zeros(3)
    for _round in range(8):
        matrix = _turn(x)
        turned = camera @ matrix.T
        rest = imu - turned
        # A push far off the others gets less weight (Cauchy).
        weight = known / (1.0 + (np.linalg.norm(rest, axis=1) / noise / 2.0) ** 2)
        # d(turned) = small x turned = -[turned]x small
        slope = np.zeros((len(turned), 3, 3))
        slope[:, 0, 1], slope[:, 0, 2] = turned[:, 2], -turned[:, 1]
        slope[:, 1, 0], slope[:, 1, 2] = -turned[:, 2], turned[:, 0]
        slope[:, 2, 0], slope[:, 2, 1] = turned[:, 1], -turned[:, 0]
        left = np.einsum("k,kia,kib", weight, slope, slope) + np.eye(3) / usual**2
        right = np.einsum("k,kia,ki", weight, slope, rest) - x / usual**2
        x = _turn_vector(
            quaternion.from_rotation_vector(np.linalg.solve(left, right))
            * quaternion.from_rotation_vector(x)
        )
    return x


def push_error_deg(
    correction: np.ndarray, camera: np.ndarray, imu: np.ndarray
) -> float:
    """The distance between the predicted and the real position of the camera
    after a push."""
    predicted = _turn(_turn(correction).T @ imu) @ _BORESIGHT
    real = _turn(camera) @ _BORESIGHT
    return math.degrees(
        math.atan2(
            float(np.linalg.norm(np.cross(predicted, real))), float(predicted @ real)
        )
    )


class ImuCameraAngle:
    """Learns the correction of the fixed IMU to camera rotation."""

    def __init__(
        self,
        fixed: quaternion.quaternion,
        key: str = "",
        path: Optional[Path] = None,
    ):
        """``key`` names the geometry (the screen direction). A stored state of
        another geometry does not count. Without ``path`` nothing is stored."""
        self.fixed = fixed
        self.key = key
        self.path = path
        # The turns of the last pushes: camera and IMU, rotation vectors.
        self._pushes: list[tuple[np.ndarray, np.ndarray]] = []
        # The errors of the last pushes (degrees): fixed, with correction.
        self._proof: list[tuple[float, float]] = []
        self.correction = np.zeros(3)
        # The part of the correction in use, from 0 to 1.
        self.weight = 0.0
        self._last: Optional[tuple] = None
        self._rest: Optional[tuple] = None
        self._load()

    @property
    def pushes(self) -> int:
        return len(self._pushes)

    def correction_deg(self) -> float:
        return math.degrees(float(np.linalg.norm(self.correction)))

    def in_use(self) -> bool:
        return self.weight > 0.0

    def rotation(self) -> quaternion.quaternion:
        """The IMU to camera rotation to use now: the fixed one, with the
        part ``weight`` of the correction."""
        if not self.in_use():
            return self.fixed
        return (
            self.fixed * quaternion.from_rotation_vector(self.weight * self.correction)
        ).normalized()

    def _proven_part(self) -> float:
        """The part of the correction (0 to 1) that the last pushes prove."""
        if len(self._proof) < MIN_PROOF:
            return 0.0
        if self.correction_deg() > MAX_CORRECTION_DEG:
            return 0.0
        fixed, corrected = np.array(self._proof).T
        gain = np.clip(fixed - corrected, -PROOF_CLIP_DEG, PROOF_CLIP_DEG)
        # The gain got negative, or the large errors grew.
        if np.sum(gain[-STOP_PUSHES:]) <= 0.0:
            return 0.0
        if np.percentile(corrected, 80) > np.percentile(fixed, 80):
            return 0.0
        uncertainty = float(np.std(gain, ddof=1)) / math.sqrt(len(gain))
        sure = float(np.mean(gain)) / max(uncertainty, 1e-9)
        return min(1.0, max(0.0, (sure - SURE_START) / (SURE_FULL - SURE_START)))

    def observe(
        self,
        camera: RaDecRoll,
        q_x2imu: Optional[quaternion.quaternion],
        timestamp: float,
    ) -> bool:
        """Add a plate solve with its IMU sample. True for a new push."""
        if q_x2imu is None or not camera.valid:
            return False
        parts = quaternion.as_float_array(q_x2imu)
        if not np.all(np.isfinite(parts)) or np.linalg.norm(parts) < 0.5:
            return False
        q_eq2cam = qt.radec2q_eq(camera.ra, camera.dec, camera.roll)
        if not np.all(np.isfinite(quaternion.as_float_array(q_eq2cam))):
            return False
        now = (timestamp, q_eq2cam, q_x2imu.normalized())
        last, self._last = self._last, now
        if last is None or not 0.0 < timestamp - last[0] < MAX_PUSH_S:
            self._rest = None
            return False
        if self._moved_deg(last, now) >= STILL_DEG:
            return False
        rest, self._rest = self._rest, now
        if (
            rest is None
            or timestamp - rest[0] >= MAX_PUSH_S
            or self._moved_deg(rest, now) < MIN_PUSH_DEG
        ):
            return False
        return self._learn(*self._turns(rest, now))

    def _turns(self, start: tuple, end: tuple) -> tuple[np.ndarray, np.ndarray]:
        """The turn of the camera and of the IMU, both in the camera frame of
        the fixed rotation. The ground turns with the sky time."""
        sky = quaternion.from_rotation_vector(
            np.array([0.0, 0.0, -_SIDEREAL_RAD_S * (end[0] - start[0])])
        )
        camera = _turn_vector(start[1].conj() * sky * end[1])
        imu = _turn_vector(self.fixed.conj() * start[2].conj() * end[2] * self.fixed)
        return camera, imu

    def _moved_deg(self, start: tuple, end: tuple) -> float:
        camera, _imu = self._turns(start, end)
        return math.degrees(math.acos(min(1.0, float((_turn(camera))[2, 2]))))

    def _learn(self, camera: np.ndarray, imu: np.ndarray) -> bool:
        if not _same_size(camera, imu):
            logger.info(
                "Push skipped: camera %.1f°, IMU %.1f°",
                math.degrees(float(np.linalg.norm(camera))),
                math.degrees(float(np.linalg.norm(imu))),
            )
            return False
        fixed = push_error_deg(np.zeros(3), camera, imu)
        corrected = push_error_deg(self.correction, camera, imu)
        if self._pushes:
            self._proof = [*self._proof, (fixed, corrected)][-PROOF_PUSHES:]
        self._pushes = [*self._pushes, (camera, imu)][-MAX_PUSHES:]
        self.correction = fit_correction(
            np.array([push[0] for push in self._pushes]),
            np.array([push[1] for push in self._pushes]),
        )
        self.weight = min(self.weight + BLEND_STEP, self._proven_part())
        logger.info(
            "Push of %.1f°: error %.2f° fixed, %.2f° corrected. "
            "Correction %.1f°, %.0f %% in use",
            math.degrees(float(np.linalg.norm(camera))),
            fixed,
            corrected,
            self.correction_deg(),
            100.0 * self.weight,
        )
        self._save()
        return True

    def _load(self) -> None:
        if self.path is None:
            return
        try:
            data = json.loads(self.path.read_text())
            if data["key"] != self.key:
                return
            pushes = np.array(data["pushes"], dtype=float).reshape(-1, 2, 3)
            proof = np.array(data["proof"], dtype=float).reshape(-1, 2)
            weight = float(data["weight"])
            if not (np.all(np.isfinite(pushes)) and np.all(np.isfinite(proof))):
                raise ValueError("not a number")
        except FileNotFoundError:
            return
        except (OSError, KeyError, TypeError, ValueError) as e:
            logger.warning("Cannot use %s: %s", self.path, e)
            return
        self._pushes = [(push[0], push[1]) for push in pushes[-MAX_PUSHES:]]
        self._proof = [(float(a), float(b)) for a, b in proof[-PROOF_PUSHES:]]
        if self._pushes:
            self.correction = fit_correction(
                pushes[-MAX_PUSHES:, 0], pushes[-MAX_PUSHES:, 1]
            )
        # Not more than the pushes in the file prove.
        self.weight = min(max(weight, 0.0), self._proven_part())

    def _save(self) -> None:
        if self.path is None:
            return
        data = {
            "key": self.key,
            "weight": round(self.weight, 3),
            "pushes": [
                [np.round(camera, 6).tolist(), np.round(imu, 6).tolist()]
                for camera, imu in self._pushes
            ],
            "proof": [[round(a, 4), round(b, 4)] for a, b in self._proof],
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps(data))
            os.replace(temporary, self.path)
        except OSError as e:
            logger.warning("Cannot write %s: %s", self.path, e)
