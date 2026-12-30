"""The PiFinder pointing model learns from each goto.

The learner holds the terms of the model (pointing_model.PointingModel) and
how sure it is of each one (the covariance). A plate solve after a goto is a
new point. It changes a term only as far as the point shows that term, so
many gotos to one part of the sky do not change the other parts. The terms
become less sure with the time, so a new point counts more than an old one.
This is an extended Kalman filter.

A manual move that ends with a plate solve gives a point too (accept_manual).

The tilt and the zero points belong to the setup of the mount: they are new
after the mount moved (new_setup). The other terms belong to the mount and
stay. The cone error is between them: it changes when the camera or the tube
comes off the mount.

A model from an earlier night is stale. The first solve tells if the mount
still stands as it was. If it does, the model stays, but is less sure.
"""

import copy
import json
import logging
import math
import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Optional, Sequence

import numpy as np

from PiFinder.mount_client.pointing_model import ALTAZ, Point, PointingModel, wrap180

logger = logging.getLogger("MountControl")

FILE_NAME = "pointing_model.json"
# After this time without a point, the model is stale.
MAX_AGE_S = 12 * 3600.0
# A model with fewer points than this, or a larger expected error, still
# learns.
READY_POINTS = 3
READY_DEG = 0.25


@dataclass(frozen=True)
class _Term:
    """``usual`` is the usual size in degrees. ``drift`` is its change in one
    hour. ``setup`` is True for a term that is new after the mount moved."""

    name: str
    usual: float
    drift: float
    setup: bool = False


_TERMS = (
    _Term("index_a", 1000.0, 0.05, setup=True),
    _Term("index_b", 90.0, 0.05, setup=True),
    _Term("tilt_x", 5.0, 0.03, setup=True),
    _Term("tilt_y", 5.0, 0.03, setup=True),
    _Term("shift_b", 2.0, 0.01, setup=True),
    _Term("cone", 2.0, 0.005),
    _Term("axes", 0.3, 0.003),
    _Term("bend", 0.12, 0.002),
    _Term("level", 0.08, 0.002),
    _Term("gear_sin", 0.08, 0.002),
    _Term("gear_cos", 0.08, 0.002),
    _Term("gear2_sin", 0.08, 0.002),
    _Term("gear2_cos", 0.08, 0.002),
    _Term("wave_sin", 0.05, 0.002),
    _Term("wave_cos", 0.05, 0.002),
)
_NAMES = tuple(term.name for term in _TERMS)
_USUAL = np.array([term.usual for term in _TERMS])
_DRIFT = np.array([term.drift for term in _TERMS])
_SETUP = [i for i, term in enumerate(_TERMS) if term.setup]
_ZEROS = [_NAMES.index("index_a"), _NAMES.index("index_b")]
_TILTS = [_NAMES.index("tilt_x"), _NAMES.index("tilt_y")]
_CONE = _NAMES.index("cone")

# The noise of one point: the plate solve, the play of the gears, and errors
# that no term describes.
_NOISE_DEG = 0.04
# A point is a surprise when its squared distance from the model is more than
# this many times the expected one: the mount moved, or it restarted.
_SURPRISE = 25.0
# The tilt can then have changed by this angle.
_MOVED_TILT_DEG = 1.0
# Above this, the model is a little off: a small bump, or the camera moved.
# The terms can then have changed by these angles. The error must also be
# larger than this many times the usual error of the mount, which is large with
# much play in the gears.
_DOUBT = 9.0
_DOUBT_RMS = 3.0
_DOUBT_SETUP_DEG = 0.25
_DOUBT_CONE_DEG = 0.25
# A stale model stays when the first solve is this near to it.
_STALE_FIT_DEG = 0.5
# The cone error can change by this angle between two nights.
_NIGHT_CONE_DEG = 0.3
# A solve nearer than this to the last point, and sooner, is no new point.
_NEAR_DEG = 2.0
_NEAR_S = 600.0
# Nearer than this to a pole of the axes (the zenith of an alt-az mount), a small
# tilt changes the angle a by any amount. A solve there is no point.
_POLE_DEG = 5.0
# The last points, for the RMS distance.
_KEPT_POINTS = 20
# The first points of a setup are fitted together. The slopes of the terms
# depend on the terms, and the first guess can be some degrees off. After this
# many points the slopes are good, and each new point is a single update.
_EARLY_POINTS = 12
_FIT_ROUNDS = 12
# With this many early points, one wrong point shows. It goes when the squared
# error of the fit is large, and is this many times smaller without the point.
_CHECK_POINTS = 5
_WRONG_COST = 100.0
_WRONG_RATIO = 4.0
# With this many points, the model knows the mount: a point that does not fit is
# wrong, or the mount moved.
_KNOWN_POINTS = _CHECK_POINTS - 1
# Two points after manual moves show the same change when their errors differ by
# less than this part of the error, or by less than this angle.
_SAME_PART = 0.25
_SAME_DEG = 0.12
# The places for the expected error: a and b in degrees.
_GRID_ALTAZ = [(a, b) for a in (-180, -90, 0, 90) for b in (30.0, 50.0, 68.0)]
# For a site north of the equator. The declinations change their sign south.
_GRID_EQ = [(a, b) for a in (-70, -25, 25, 70) for b in (-10.0, 25.0, 60.0)]
_STEP_DEG = 1e-4


class ModelLearner:
    """The model of one mount, and how sure it is."""

    def __init__(self, altaz: bool, lat: float, noise_deg: float = _NOISE_DEG):
        self.altaz = altaz
        self.lat = lat
        self._noise_deg = noise_deg
        # The kind of the mount that the solves show (mount_kind.py), or "",
        # and what the driver reported then.
        self.kind = ""
        self.driver_altaz = altaz
        self._x = np.zeros(len(_TERMS))
        self._cov = np.diag(_USUAL**2)
        # The points since the last new setup.
        self.points = 0
        # The unix time of the last point.
        self.learned = 0.0
        self._last: list[Point] = []
        # The terms and the covariance before the early points, and these
        # points. None after a load or after the last early point.
        self._before: Optional[tuple[np.ndarray, np.ndarray]] = None
        self._early: list[Point] = []
        self._start_early()
        self._expected: Optional[float] = None
        # A point after a manual move that does not fit the model, or None.
        self._waiting: Optional[Point] = None
        # How far the mount moved (degrees), from the last point that showed it.
        # The caller sets it to None again.
        self.moved_deg: Optional[float] = None

    def copy(self) -> "ModelLearner":
        return copy.deepcopy(self)

    @property
    def model(self) -> PointingModel:
        return self._model(self._x)

    def _model(self, values: np.ndarray) -> PointingModel:
        terms = dict(zip(_NAMES, (float(v) for v in values)))
        return PointingModel(self.altaz, lat=self.lat, points=self.points, **terms)

    def rms_deg(self) -> float:
        """The RMS distance of the last points from the model."""
        if not self._last:
            return 0.0
        model = self.model
        total = sum(model.residual_deg(point) ** 2 for point in self._last)
        return math.sqrt(total / len(self._last))

    def expected_deg(self) -> float:
        """The expected error of a goto, at the place in the sky where the
        model is the least sure."""
        if self._expected is None:
            grid = _GRID_ALTAZ if self.altaz else _GRID_EQ
            worst = 0.0
            for a, b in grid:
                if not self.altaz and self.lat < 0:
                    b = -b
                side = -1 if not self.altaz and a < 0 and self._both_sides() else 1
                _off, slope = self._compare(self._x, Point(a, b, a, b, side))
                worst = max(worst, float(np.trace(slope @ self._cov @ slope.T)))
            self._expected = math.sqrt(worst)
        return self._expected

    def _both_sides(self) -> bool:
        return any(point.side == -1 for point in self._last)

    def ready(self) -> bool:
        return self.points >= READY_POINTS and self.expected_deg() <= READY_DEG

    def stale(self, now: float) -> bool:
        """The last point is from an earlier night, or the clock changed."""
        return self.points > 0 and not 0.0 <= now - self.learned <= MAX_AGE_S

    def accept_manual(self, point: Point, now: float) -> bool:
        """True when the model can learn from this point after a manual move.

        The model needs enough points to find a wrong one. A point that does
        not fit waits for the next point at another place. With the same error
        there, the mount moved, and the model learns from both. With another
        error, the first one goes."""
        if self.points < _KNOWN_POINTS or self.stale(now) or not self.can_learn(point):
            return False
        waiting = self._waiting
        off, distance = self._off(point, self._cov_at(now))
        if distance <= _DOUBT or (distance <= _SURPRISE and not self._is_unusual(off)):
            self._waiting = None
            return True
        if waiting is not None and self._distance(point, waiting) < _NEAR_DEG:
            return False
        self._waiting = point
        if waiting is None or not self._same_error(waiting, point):
            return False
        self.learn(waiting, now)
        return True

    def _same_error(self, first: Point, second: Point) -> bool:
        """The two axes are off by about the same angles at both points."""
        model = self.model
        shifts = [model.shift_at(point) for point in (first, second)]
        scales = [math.cos(math.radians(point.b)) for point in (first, second)]
        size = min(math.hypot(a * c, b) for (a, b), c in zip(shifts, scales))
        d_a = wrap180(shifts[0][0] - shifts[1][0]) * min(scales)
        difference = math.hypot(d_a, shifts[0][1] - shifts[1][1])
        return difference < max(_SAME_DEG, _SAME_PART * size)

    @staticmethod
    def can_learn(point: Point) -> bool:
        """False for a bad number and for a point near a pole of the axes."""
        values = (point.a, point.b, point.mount_a, point.mount_b)
        return (
            all(math.isfinite(v) for v in values) and abs(point.b) <= 90.0 - _POLE_DEG
        )

    def _cov_at(self, now: float) -> np.ndarray:
        """The covariance at the time ``now``: the terms change slowly."""
        hours = max(0.0, now - self.learned) / 3600.0 if self.points else 0.0
        return self._cov + np.diag((_DRIFT * hours) ** 2)

    def _off(self, point: Point, cov: np.ndarray) -> tuple[np.ndarray, float]:
        """The distance of a point from the model (degrees on the sky), and
        its square relative to the expected one."""
        off, slope = self._compare(self._x, point)
        spread = slope @ cov @ slope.T + self._noise()
        return off, float(off @ np.linalg.solve(spread, off))

    def _noise(self) -> np.ndarray:
        return np.eye(2) * self._noise_deg**2

    @staticmethod
    def _distance(point: Point, other: Point) -> float:
        """The angle between two points. Points on two sides of the pier are
        far apart."""
        if point.side != other.side:
            return 180.0
        d_a = wrap180(point.a - other.a) * math.cos(math.radians(point.b))
        return math.hypot(d_a, point.b - other.b)

    def new_setup(self) -> None:
        """The mount moved: forget the tilt and the zero points."""
        self._cov[_CONE, _CONE] += _NIGHT_CONE_DEG**2
        self._reopen(_SETUP, _USUAL[_SETUP])
        self._x[_SETUP] = 0.0
        self.points = 0
        self._last = []
        self._start_early()
        self._expected = None
        self._waiting = None

    def shift_zero_points(self, d_a: float, d_b: float) -> None:
        """A sync moved the zero points of the mount by this angle. The
        points before the sync move too, so the model does not lose them."""

        def move(point: Point) -> Point:
            return replace(
                point,
                mount_a=wrap180(point.mount_a + d_a),
                mount_b=point.mount_b + d_b,
            )

        terms = [self._x] if self._before is None else [self._x, self._before[0]]
        for values in terms:
            values[_ZEROS] += (d_a, d_b)
            values[_ZEROS[0]] = wrap180(values[_ZEROS[0]])
        self._early = [move(point) for point in self._early]
        self._last = [move(point) for point in self._last]
        self._waiting = None

    def forget_early(self) -> None:
        """Go back to the terms before the early points."""
        if self._before is not None:
            self._x, self._cov = self._before[0].copy(), self._before[1].copy()

    def _start_early(self) -> None:
        """The next points are early points: fit them together."""
        self._before = (self._x.copy(), self._cov.copy())
        self._early = []

    def _reopen(self, terms: list[int], size: np.ndarray) -> None:
        """Make terms unsure by ``size``, without a link to other terms."""
        self._cov[terms, :] = 0.0
        self._cov[:, terms] = 0.0
        self._cov[terms, terms] = size**2

    def _compare(self, values: np.ndarray, point: Point):
        """The distance of a point from the model (degrees on the sky), and
        how the model position changes with each term."""
        scale = math.cos(math.radians(point.b))

        def off(v: np.ndarray) -> np.ndarray:
            a, b = self._model(v).to_mount(point.a, point.b, point.side)
            return np.array([wrap180(point.mount_a - a) * scale, point.mount_b - b])

        here = off(values)
        slope = np.empty((2, len(values)))
        for i in range(len(values)):
            moved = values.copy()
            moved[i] += _STEP_DEG
            slope[:, i] = (here - off(moved)) / _STEP_DEG
        return here, slope

    def learn(self, point: Point, now: float) -> bool:
        """Learn from a point at the unix time ``now``. False when it is at
        the place of the last point and tells nothing new, or near a pole of
        the axes."""
        if not self.can_learn(point):
            return False
        if self.stale(now):
            self._new_night(point)
            self.learned = now
        cov = self._cov_at(now)
        if self.points == 0:
            self._x[_ZEROS] = 0.0
            self._x[_ZEROS] = self.model.shift_at(point)
        off, distance = self._off(point, cov)
        if distance <= _SURPRISE and self._is_near(point, now):
            return False
        self._cov = cov
        if distance > _SURPRISE:
            if self.points >= _KNOWN_POINTS:
                self.moved_deg = self.model.residual_deg(point)
            self._moved(point)
        elif distance > _DOUBT and self._is_unusual(off):
            self._cov[_SETUP, _SETUP] += _DOUBT_SETUP_DEG**2
            self._cov[_CONE, _CONE] += _DOUBT_CONE_DEG**2
            self._start_early()
        self._update(point)
        self._fit_early(point)
        self.points += 1
        self.learned = now
        self._waiting = None
        self._last = [*self._last, point][-_KEPT_POINTS:]
        self._expected = None
        return True

    def log_density(self, point: Point) -> float:
        """How well the model predicts a point, before it learns from it: the
        log of the density. It is for a comparison with another model of the
        same mount."""
        off, slope = self._compare(self._x, point)
        spread = slope @ self._cov @ slope.T + self._noise()
        _sign, size = np.linalg.slogdet(spread)
        return -0.5 * (float(off @ np.linalg.solve(spread, off)) + float(size))

    def _is_unusual(self, off: np.ndarray) -> bool:
        if len(self._last) < READY_POINTS:
            return False
        return float(np.hypot(*off)) > _DOUBT_RMS * self.rms_deg()

    def _is_near(self, point: Point, now: float) -> bool:
        if not self._last or not 0.0 <= now - self.learned < _NEAR_S:
            return False
        return self._distance(point, self._last[-1]) < _NEAR_DEG

    def _new_night(self, point: Point) -> None:
        """The model is stale. A mount that did not move is still near the
        old model, but a mount that moved can also be there by chance. So
        the old values stay, and the next points must confirm them."""
        if self.model.residual_deg(point) > _STALE_FIT_DEG:
            logger.info("Pointing model: a new setup of the mount")
            self.new_setup()
            return
        logger.info("Pointing model: the mount stands as in the last night")
        self._reopen(_SETUP, np.full(len(_SETUP), _MOVED_TILT_DEG))
        self._cov[_CONE, _CONE] += _NIGHT_CONE_DEG**2
        self.points = 0
        self._last = []
        self._start_early()
        self._expected = None

    def _moved(self, point: Point) -> None:
        """The mount moved or restarted, or the solve is wrong. Move only the
        zero points to the point. The tilt is less sure: the next points
        tell if it changed. The next solve corrects a wrong one.

        With only some early points, one of them can be wrong, and it can have
        spoiled each term. The model then starts again from the terms before
        them. More points confirm each other (_fit_early)."""
        if self._before is not None and len(self._early) < _CHECK_POINTS:
            logger.info("Pointing model: the early points do not fit, new start")
            self.forget_early()
            self.new_setup()
            self._x[_ZEROS] += self.model.shift_at(point)
            self._x[_ZEROS[0]] = wrap180(self._x[_ZEROS[0]])
            return
        shift = self.model.shift_at(point)
        logger.info("Pointing model: the mount moved, %.2f° %.2f°", *shift)
        self._x[_ZEROS] += shift
        self._x[_ZEROS[0]] = wrap180(self._x[_ZEROS[0]])
        tilt = np.sqrt(np.diag(self._cov)[_TILTS] + _MOVED_TILT_DEG**2)
        self._reopen(_ZEROS, _USUAL[_ZEROS])
        self._reopen(_TILTS, tilt)
        self._last = []
        self._start_early()

    def _update(self, point: Point) -> None:
        noise = self._noise()
        start = self._x.copy()
        x = start.copy()
        for _round in range(5):
            off, slope = self._compare(x, point)
            spread = slope @ self._cov @ slope.T + noise
            gain = np.linalg.solve(spread, slope @ self._cov).T
            better = start + gain @ (off - slope @ (start - x))
            change = float(np.max(np.abs(better - x)))
            x = better
            if change < _STEP_DEG:
                break
        rest = np.eye(len(x)) - gain @ slope
        self._x = x
        self._cov = rest @ self._cov @ rest.T + gain @ noise @ gain.T

    def _fit_early(self, point: Point) -> None:
        """Fit the early points together, with the terms before them. The
        slopes are then those of the result, not those of each first guess."""
        if self._before is None:
            return
        self._early.append(point)
        if len(self._early) > _EARLY_POINTS:
            self._before = None
            self._early = []
            return
        if len(self._early) < 2:
            return
        cost, x, normal = self._fit_points(self._early)
        if cost > _WRONG_COST and len(self._early) >= _CHECK_POINTS:
            trials = []
            for wrong in self._early:
                rest = [p for p in self._early if p is not wrong]
                trials.append((*self._fit_points(rest), wrong))
            trial = min(trials, key=lambda t: t[0])
            if trial[0] < cost / _WRONG_RATIO:
                _cost, x, normal, wrong = trial
                logger.info("Pointing model: a wrong early point is out")
                self._early = [p for p in self._early if p is not wrong]
                self._last = [p for p in self._last if p is not wrong]
                self.points -= 1
        self._x = x
        self._x[_ZEROS[0]] = wrap180(self._x[_ZEROS[0]])
        self._cov = np.linalg.inv(normal)

    def _fit_points(self, points: list[Point]) -> tuple[float, np.ndarray, np.ndarray]:
        """The best fit of these points with the terms before them: the cost,
        the terms and the normal matrix."""
        assert self._before is not None
        start, cov = self._before
        weight = np.linalg.inv(cov)
        # A first point near a pole of the axes can give a wrong azimuth: the
        # second start uses the point that is the farthest from a pole.
        sure = min(points, key=lambda p: abs(p.b))
        guess = start.copy()
        guess[_ZEROS] += self._model(guess).shift_at(sure)
        starts = (self._x, guess)
        fits = [self._fit(points, x, start, weight) for x in starts]
        return min(fits, key=lambda fit: fit[0])

    def _fit(
        self,
        points: list[Point],
        x: np.ndarray,
        start: np.ndarray,
        weight: np.ndarray,
    ) -> tuple[float, np.ndarray, np.ndarray]:
        """Least squares from the guess ``x``: the cost, the terms and the
        normal matrix."""
        for _round in range(_FIT_ROUNDS):
            normal = weight.copy()
            away = x - start
            away[_ZEROS[0]] = wrap180(away[_ZEROS[0]])
            side = -weight @ away
            cost = float(away @ weight @ away)
            for point in points:
                off, slope = self._compare(x, point)
                normal += slope.T @ slope / self._noise_deg**2
                side += slope.T @ off / self._noise_deg**2
                cost += float(off @ off) / self._noise_deg**2
            step = np.linalg.solve(normal, side)
            if float(np.max(np.abs(step))) < _STEP_DEG:
                break
            x = x + step
        return cost, x, normal

    def to_dict(self) -> dict:
        return {
            "altaz": self.altaz,
            "lat": self.lat,
            "kind": self.kind,
            "driver_altaz": self.driver_altaz,
            "terms": dict(zip(_NAMES, (float(v) for v in self._x))),
            "covariance": self._cov.tolist(),
            "points": self.points,
            "learned": self.learned,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ModelLearner":
        """Raises KeyError, TypeError or ValueError for bad data."""
        learner = cls(data["altaz"] is True, float(data["lat"]))
        learner._x = np.array([float(data["terms"][name]) for name in _NAMES])
        cov = np.array(data["covariance"], dtype=float)
        if cov.shape != learner._cov.shape:
            raise ValueError("covariance has a bad shape")
        # A file from before the measured kind has none.
        kind = str(data.get("kind", ""))
        if kind and (kind == ALTAZ) == learner.altaz:
            learner.kind = kind
            learner.driver_altaz = data.get("driver_altaz") is True
        learner.points = int(data["points"])
        learner.learned = float(data["learned"])
        if not (
            np.isfinite(learner._x).all()
            and np.isfinite(cov).all()
            and (np.diag(cov) > 0.0).all()
            and math.isfinite(learner.lat)
            and math.isfinite(learner.learned)
        ):
            raise ValueError("values are not finite")
        learner._cov = cov
        if learner.points:
            learner._before = None
        else:
            learner._start_early()
        return learner


def learner_of(
    points: Sequence[Point], known: ModelLearner, now: float
) -> ModelLearner:
    """The learner after a build: a new setup of a mount whose other terms
    are known, with these points. The points of a build are better than the
    first points of the setup before it, so those do not count.

    With wrong known terms, a point can look like a moved mount, and the
    learner drops the points before it. A learner without the known terms then
    keeps more points, and it is the result."""
    learner = known.copy()
    learner.forget_early()
    learner.new_setup()
    fresh = ModelLearner(known.altaz, known.lat, known._noise_deg)
    fresh.kind, fresh.driver_altaz = known.kind, known.driver_altaz
    for point in points:
        learner.learn(point, now)
        fresh.learn(point, now)
    return fresh if fresh.points > learner.points else learner


class ModelStore:
    """The file with the model. Without a path it stays in memory."""

    def __init__(self, path: Optional[Path] = None):
        self.path = path
        self._memory: dict = {}

    def load(self, mount: str) -> Optional[ModelLearner]:
        """The learner of this mount (its model name), or None."""
        data = self._memory
        if self.path is not None:
            try:
                data = json.loads(self.path.read_text())
            except FileNotFoundError:
                return None
            except (OSError, ValueError) as e:
                logger.warning("Cannot read %s: %s", self.path, e)
                return None
        if not isinstance(data, dict) or data.get("mount") != mount:
            return None
        try:
            return ModelLearner.from_dict(data["learner"])
        except (KeyError, TypeError, ValueError) as e:
            logger.warning("Bad pointing model in %s: %s", self.path, e)
            return None

    def save(self, mount: str, learner: ModelLearner) -> None:
        self._write({"mount": mount, "learner": learner.to_dict()})

    def _write(self, data: dict) -> None:
        self._memory = data
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps(data, indent=2))
            os.replace(temporary, self.path)
        except OSError as e:
            logger.warning("Cannot write %s: %s", self.path, e)
