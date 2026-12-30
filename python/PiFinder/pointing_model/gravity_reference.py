"""
Gravity as a second reference for the tilt of the IMU.

ImuDeadReckoning takes the tilt of the IMU frame from the last plate solve. A
fast push can make the tilt of the IMU some degrees wrong for a time. A solve in
that time stores the wrong tilt, and the position is wrong after the next push.

The IMU measures the direction "up" with its accelerometer. Each solve tells
where that direction is on the sky. For the ground this is always the same
point, so the solves at other places tell if the last one is wrong. The turn
around the vertical has no such reference and still comes from the last solve.

See docs/adr/0063-learn-the-imu-to-camera-rotation.md.
"""

import math
from collections import deque
from typing import Optional

import numpy as np
import quaternion

import PiFinder.pointing_model.quaternion_transforms as qt
from PiFinder.pointing_model.imu_camera_angle import STILL_DEG
from PiFinder.types.coordinates import RaDecRoll

# The places in the mean: the last MAX_PLACES of the last MAX_AGE_S seconds,
# each NEW_PLACE_DEG or more from the place before. With fewer than MIN_PLACES
# there is no correction.
MAX_PLACES = 30
MIN_PLACES = 4
MAX_AGE_S = 1200.0
NEW_PLACE_DEG = 1.0
# Two solves with more time between them do not show that the telescope stood
# still.
MAX_GAP_S = 60.0
# The usual error of "up" at one place.
USUAL_DEG = 0.7
# The difference to the mean at which the correction is half: this number, or
# SCATTER_PART times the median difference of the places when that is larger.
HALF_DEG = 3.0
SCATTER_PART = 2.0
# A larger difference is not a tilt error of the IMU: the IMU started again, or
# the telescope has a new place. Places that scatter more do not agree on "up":
# the PiFinder Type is wrong.
MAX_DIFFERENCE_DEG = 20.0
MAX_SCATTER_DEG = 3.0

_UP = np.array([0.0, 0.0, 1.0])


def _angle_deg(a: np.ndarray, b: np.ndarray) -> float:
    return math.degrees(math.atan2(float(np.linalg.norm(np.cross(a, b))), float(a @ b)))


class GravityReference:
    """Finds the tilt error of the last solve from the solves before it."""

    def __init__(self) -> None:
        # For each place: the time, the camera on the ground frame, the IMU.
        self._places: deque = deque(maxlen=MAX_PLACES)
        self._last: Optional[tuple] = None

    def reset(self) -> None:
        self._places.clear()
        self._last = None

    def tilt(
        self,
        camera: RaDecRoll,
        q_x2imu: Optional[quaternion.quaternion],
        timestamp: float,
        q_imu2cam: quaternion.quaternion,
    ) -> np.ndarray:
        """Add a plate solve with its IMU sample. The result is the turn on the
        sky (rotation vector, EQ frame) that corrects the tilt of this solve.
        It is zero without a reference."""
        none = np.zeros(3)
        if q_x2imu is None or not camera.valid:
            return none
        parts = quaternion.as_float_array(q_x2imu)
        if not np.all(np.isfinite(parts)) or np.linalg.norm(parts) < 0.5:
            return none
        # The ground turns with the sky time.
        q_eq2ground = quaternion.from_rotation_vector(
            _UP * qt.SIDEREAL_RAD_S * timestamp
        )
        q_ground2cam = q_eq2ground.conj() * qt.radec2q_eq(
            camera.ra, camera.dec, camera.roll
        )
        now = (timestamp, q_ground2cam, q_x2imu.normalized())
        if self._last is not None and timestamp <= self._last[0]:
            self.reset()
        while self._places and timestamp - self._places[0][0] > MAX_AGE_S:
            self._places.popleft()
        self._add_place(now)
        if len(self._places) < MIN_PLACES:
            return none
        ups = np.array([self._up(place, q_imu2cam) for place in self._places])
        turn = self._turn(self._up(now, q_imu2cam), ups)
        return quaternion.as_rotation_matrix(q_eq2ground) @ turn

    def _add_place(self, now: tuple) -> None:
        last, self._last = self._last, now
        if last is None or now[0] - last[0] > MAX_GAP_S:
            return
        if self._apart_deg(last, now) >= STILL_DEG:
            return
        if not self._places or self._apart_deg(self._places[-1], now) > NEW_PLACE_DEG:
            self._places.append(now)

    @staticmethod
    def _apart_deg(a: tuple, b: tuple) -> float:
        return _angle_deg(*(quaternion.as_rotation_matrix(p[1])[:, 2] for p in (a, b)))

    @staticmethod
    def _up(place: tuple, q_imu2cam: quaternion.quaternion) -> np.ndarray:
        """The direction "up" of the IMU, in the ground frame."""
        _timestamp, q_ground2cam, q_x2imu = place
        q_ground2x = q_ground2cam * (q_x2imu * q_imu2cam).conj()
        return quaternion.as_rotation_matrix(q_ground2x.normalized()) @ _UP

    @staticmethod
    def _turn(up: np.ndarray, ups: np.ndarray) -> np.ndarray:
        """The turn from ``up`` to the mean of ``ups``, as far as their
        difference is larger than usual."""
        middle = np.median(ups, axis=0)
        middle /= np.linalg.norm(middle)
        off = np.degrees(np.linalg.norm(ups - middle, axis=1))
        mean = np.average(ups, axis=0, weights=1.0 / (USUAL_DEG**2 + off**2))
        axis = np.cross(up, mean)
        size = float(np.linalg.norm(axis))
        difference = _angle_deg(up, mean)
        scatter = float(np.median(off))
        if size < 1e-9 or difference > MAX_DIFFERENCE_DEG or scatter > MAX_SCATTER_DEG:
            return np.zeros(3)
        half = max(HALF_DEG, SCATTER_PART * scatter)
        part = difference**4 / (difference**4 + half**4)
        return axis / size * math.radians(difference) * part
