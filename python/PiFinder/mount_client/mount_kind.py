"""Measure the kind of a mount from the plate solves.

A driver can report a wrong mount type, or none. The errors of a mount fit a
small set of terms only in the frame of its own axes. So one model learns the
points as an alt-az mount, and another one as an equatorial mount. Each model
predicts the next point before it learns from it. The kind with the clearly
better predictions is the right one.

A German mount turns its telescope to the other side of the pier in the east,
and some errors then change their sign. When the driver reports no pier side,
a third model calculates the side from the hour angle.

With small errors, more than one model predicts well. The kind then stays open.
A model of each kind gives good gotos there.
"""

from dataclasses import dataclass, replace
from typing import Optional

from PiFinder.mount_client.learning_model import ModelLearner
from PiFinder.mount_client.pointing_model import (
    ALTAZ,
    EQUATORIAL,
    EQUATORIAL_FLIPS,
    Point,
    wrap180,
)

# The last points of the setup, for a new model of another kind.
_MOST_POINTS = 12
_LEAST_POINTS = 3
# A kind is clear when its score is larger by this. The score is the sum of the
# log densities of the predictions.
_CLEAR = 12.0
# The lowest score of one prediction: one wrong solve cannot decide.
_WORST = -4.0
# A kind stays this near to the best one, so the kind can change when the
# user puts the mount in another mode.
_MOST_BEHIND = 3.0 * _CLEAR
# Nearer than this to a pole of the axes of one kind, a small tilt changes an
# angle by any amount.
_POLE_DEG = 5.0
# The noise of one point here. It is larger than in the model, so play in the
# gears does not look like another kind.
_NOISE_DEG = 0.15


def side_of(hour_angle: float) -> int:
    """The usual side of a German mount at an hour angle: -1 in the east."""
    return -1 if hour_angle < 0.0 else 1


@dataclass(frozen=True)
class _Pair:
    """One point in both frames. ``reported`` tells if the side of the
    equatorial point comes from the driver."""

    altaz: Point
    equatorial: Point
    reported: bool

    def point(self, kind: str) -> Point:
        if kind == ALTAZ:
            return self.altaz
        if kind == EQUATORIAL_FLIPS and not self.reported:
            return replace(self.equatorial, side=side_of(self.equatorial.a))
        return self.equatorial


def _moved(point: Point, shift: tuple[float, float]) -> Point:
    return replace(
        point,
        mount_a=wrap180(point.mount_a + shift[0]),
        mount_b=point.mount_b + shift[1],
    )


class KindFinder:
    """The points of this setup, and the kind that they show."""

    def __init__(self) -> None:
        self.clear()

    def clear(self) -> None:
        self._pairs: list[_Pair] = []
        self._count = 0
        self._side_reported = False
        self._learners: dict[str, ModelLearner] = {}
        self._scores = dict.fromkeys((ALTAZ, EQUATORIAL, EQUATORIAL_FLIPS), 0.0)

    def points(self, kind: str) -> list[Point]:
        return [pair.point(kind) for pair in self._pairs]

    def add(
        self, altaz: Point, equatorial: Point, reported: bool, lat: float, now: float
    ) -> None:
        """Take a point at the unix time ``now``. ``reported`` tells if the
        driver reports the side of the equatorial point."""
        if max(abs(altaz.b), abs(equatorial.b)) > 90.0 - _POLE_DEG:
            return
        known = self.find()
        pair = _Pair(altaz, equatorial, reported)
        self._pairs = [*self._pairs, pair][-_MOST_POINTS:]
        self._count += 1
        self._side_reported = self._side_reported or reported
        if not self._learners:
            self._learners = {
                kind: ModelLearner(kind == ALTAZ, lat, _NOISE_DEG)
                for kind in self._scores
            }
        for kind, learner in self._learners.items():
            point = pair.point(kind)
            if learner.points:
                self._scores[kind] += max(learner.log_density(point), _WORST)
            learner.learn(point, now)
        best = max(self._scores.values())
        self._scores = {
            kind: max(score - best, -_MOST_BEHIND)
            for kind, score in self._scores.items()
        }
        if known is not None and self.find() is None:
            # The last points are against the known kind. The user can have put
            # the mount in another mode, so the earlier points do not count.
            self.clear()

    def shift(
        self, altaz: tuple[float, float], equatorial: tuple[float, float]
    ) -> None:
        """A sync moved the position of the mount by these angles, in the
        frame of each kind."""
        self._pairs = [
            replace(
                pair,
                altaz=_moved(pair.altaz, altaz),
                equatorial=_moved(pair.equatorial, equatorial),
            )
            for pair in self._pairs
        ]
        for learner in self._learners.values():
            learner.shift_zero_points(*(altaz if learner.altaz else equatorial))

    def find(self) -> Optional[str]:
        """The kind that the points show clearly, or None."""
        if self._count < _LEAST_POINTS:
            return None
        flips = self._scores[EQUATORIAL_FLIPS]
        if self._side_reported or flips - self._scores[EQUATORIAL] <= _CLEAR:
            equatorial = EQUATORIAL
        else:
            equatorial = EQUATORIAL_FLIPS
        best = self._scores[EQUATORIAL]
        if not self._side_reported:
            best = max(best, flips)
        lead = self._scores[ALTAZ] - best
        if lead > _CLEAR:
            return ALTAZ
        return equatorial if lead < -_CLEAR else None
