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

The fixed rotation comes from the PiFinder Type setting, and PiFinder trusts
that setting. It corrects a small error only. A large error means a wrong type
or a tilted camera: PiFinder then keeps the fixed rotation and shows a message.

A wrong rotation makes the position worse, so there are five checks:

* The size of a turn does not depend on C. A push where the two sizes differ
  has a wrong IMU sample or a wrong solve, and does not count (_same_size).
* The fit has a pull to the fixed rotation, and one bad push has little weight.
* A correction above MAX_CORRECTION_DEG is not in use (least_error_deg).
* When the camera turned, the last pushes do not fit the pushes before them.
  PiFinder then drops the older ones and goes back to the fixed rotation, and
  the new correction must prove itself again (_camera_turned).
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
# The pushes in the fit. An old push counts less: half after HALF_LIFE later
# pushes that tell as much (_age_weight).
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
# The check for a larger error is over the last LARGE_PUSHES, but not fewer than
# MIN_LARGE.
LARGE_PUSHES = 10
MIN_LARGE = 5
# The camera turned: the last TURN_PUSHES fit their own correction better than
# the correction of the older pushes, by more than TURN_LOSS (sum of _loss).
TURN_PUSHES = 6
TURN_LOSS = 12.0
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


def _noise(camera: np.ndarray) -> np.ndarray:
    """The usual error of each push (radians)."""
    return math.radians(PUSH_NOISE_DEG) + PUSH_NOISE_PART * np.linalg.norm(
        camera, axis=1
    )


def _cauchy(size: np.ndarray | float) -> np.ndarray:
    """The loss of an error, as a number of times the usual error."""
    return 4.0 * np.log1p((np.asarray(size) / 2.0) ** 2)


def _unusual(correction: np.ndarray) -> float:
    """The size of the correction, as a number of times the usual one."""
    return float(np.linalg.norm(correction)) / math.radians(USUAL_CORRECTION_DEG)


def _loss(
    correction: np.ndarray,
    camera: np.ndarray,
    imu: np.ndarray,
    age: np.ndarray | float = 1.0,
) -> float:
    """How badly the correction fits the pushes."""
    rest = np.linalg.norm(imu - camera @ _turn(correction).T, axis=1)
    return float(np.sum(age * _cauchy(rest / _noise(camera))))


def least_error_deg(camera: np.ndarray, imu: np.ndarray) -> float:
    """The error of the fixed rotation is this large or larger.

    The angle between the turn of the camera and of the IMU is never larger
    than the error. This is also true for pushes around one axis, where many
    corrections fit. It is the median of the pushes, each without the angle
    that its noise can give."""
    size = np.linalg.norm(camera, axis=1)
    cosine = np.sum(camera * imu, axis=1) / size / np.linalg.norm(imu, axis=1)
    angle = np.arccos(np.clip(cosine, -1.0, 1.0))
    return math.degrees(float(np.median(angle - 2.0 * _noise(camera) / size)))


def _information(camera: np.ndarray) -> np.ndarray:
    """How much each push tells about the correction. A big push tells more."""
    return (np.linalg.norm(camera, axis=1) / _noise(camera)) ** 2


def _age_weight(camera: np.ndarray) -> np.ndarray:
    """The weight of each push for its age, from 0 to 1, the newest last.

    A later push makes an older one old only as far as it tells as much. So
    small pushes do not replace a big one."""
    information = _information(camera)
    replaced = np.minimum(1.0, information[None, :] / information[:, None])
    return 0.5 ** (np.sum(np.triu(replaced, 1), axis=1) / HALF_LIFE)


def _start_correction(camera: np.ndarray, imu: np.ndarray) -> np.ndarray:
    """The correction with the least squares, in one step (SVD). It needs no
    start value, so it finds errors up to 180 degrees.

    Pushes around one axis fit many rotations. The small part toward no error
    selects the smallest of them."""
    toward_none = 0.001 * np.sum(camera**2) * np.eye(3)
    u, _s, vt = np.linalg.svd(imu.T @ camera + toward_none)
    u[:, 2] *= np.sign(np.linalg.det(u @ vt))
    return _turn_vector(quaternion.from_rotation_matrix(u @ vt))


def fit_correction(camera: np.ndarray, imu: np.ndarray) -> np.ndarray:
    """The correction (rotation vector, radians) from the turns of the camera
    and of the IMU, one row for each push, the newest last.

    The fit goes to the nearest solution, so there are two starts. Bad pushes
    can move the SVD start. A large error is too far from the fixed rotation.
    The result with the least loss is the correction."""
    age = _age_weight(camera)
    fits = [
        _fit_from(start, camera, imu, age)
        for start in (np.zeros(3), _start_correction(camera, imu))
    ]
    return min(
        fits, key=lambda x: _loss(x, camera, imu, age) + float(_cauchy(_unusual(x)))
    )


def _fit_from(
    start: np.ndarray, camera: np.ndarray, imu: np.ndarray, age: np.ndarray
) -> np.ndarray:
    usual = math.radians(USUAL_CORRECTION_DEG)
    noise = _noise(camera)
    x = start
    for _round in range(8):
        turned = camera @ _turn(x).T
        rest = imu - turned
        # A push far off the others gets less weight (Cauchy).
        weight = (
            age / noise**2 / (1.0 + (np.linalg.norm(rest, axis=1) / noise / 2.0) ** 2)
        )
        # The pull to the fixed rotation is weak for a large correction.
        pull = 1.0 / usual**2 / (1.0 + (_unusual(x) / 2.0) ** 2)
        # d(turned) = small x turned = -[turned]x small
        slope = np.zeros((len(turned), 3, 3))
        slope[:, 0, 1], slope[:, 0, 2] = turned[:, 2], -turned[:, 1]
        slope[:, 1, 0], slope[:, 1, 2] = -turned[:, 2], turned[:, 0]
        slope[:, 2, 0], slope[:, 2, 1] = turned[:, 1], -turned[:, 0]
        left = np.einsum("k,kia,kib", weight, slope, slope) + np.eye(3) * pull
        right = np.einsum("k,kia,ki", weight, slope, rest) - x * pull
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


def _columns(pushes: list) -> tuple[np.ndarray, np.ndarray]:
    """The turns of the camera and of the IMU, one row for each push."""
    both = np.array(pushes)
    return both[:, 0], both[:, 1]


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
        # The pushes since the start of PiFinder.
        self._new = 0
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

    def large_error_deg(self) -> Optional[float]:
        """The error of the fixed rotation when the pushes since the start of
        PiFinder show that it is too large to correct, else None."""
        last = self._pushes[-min(self._new, LARGE_PUSHES) :]
        if self._new < MIN_LARGE or not self._too_large(last):
            return None
        return math.degrees(float(np.linalg.norm(fit_correction(*_columns(last)))))

    @staticmethod
    def _too_large(pushes: list) -> bool:
        return (
            len(pushes) >= MIN_LARGE
            and least_error_deg(*_columns(pushes)) > MAX_CORRECTION_DEG
        )

    @staticmethod
    def _most_useful(pushes: list) -> list:
        """Without the push that tells the least, when there are too many. The
        last LARGE_PUSHES stay, for the checks that need the newest ones."""
        if len(pushes) <= MAX_PUSHES:
            return pushes
        camera, _imu = _columns(pushes)
        use = (_information(camera) * _age_weight(camera))[:-LARGE_PUSHES]
        drop = int(np.argmin(use))
        return pushes[:drop] + pushes[drop + 1 :]

    def _camera_turned(self) -> bool:
        """True when the last pushes do not fit the pushes before them."""
        if len(self._pushes) < 2 * TURN_PUSHES:
            return False
        last = _columns(self._pushes[-TURN_PUSHES:])
        before = fit_correction(*_columns(self._pushes[:-TURN_PUSHES]))
        return _loss(before, *last) - _loss(fit_correction(*last), *last) > TURN_LOSS

    def _proven_part(self) -> float:
        """The part of the correction (0 to 1) that the last pushes prove."""
        if len(self._proof) < MIN_PROOF:
            return 0.0
        if self.correction_deg() > MAX_CORRECTION_DEG or self._too_large(
            self._pushes[-LARGE_PUSHES:]
        ):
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
            np.array([0.0, 0.0, -qt.SIDEREAL_RAD_S * (end[0] - start[0])])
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
        self._pushes = self._most_useful([*self._pushes, (camera, imu)])
        self._new += 1
        if self._camera_turned():
            logger.info(
                "The camera turned: %d old pushes dropped",
                self.pushes - TURN_PUSHES,
            )
            self._pushes = self._pushes[-TURN_PUSHES:]
            self._proof = []
        self.correction = fit_correction(*_columns(self._pushes))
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
            self.correction = fit_correction(*_columns(self._pushes))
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
