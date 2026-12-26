"""The PiFinder pointing model: the tilt and the cone error of a mount.

PiFinder measures where the telescope points (plate solves) and where the
mount says that it points, at some places in the sky. The fit of these
points gives the errors of the mount. A goto then sends the position that
the mount must report to point at the target.

The model needs only the position that the mount reports, so it works with
each INDI driver. It does not change a model inside the mount. It learns from
each goto (learning_model.py), and a build gives it points around the sky.

All positions are angles in the frame of the mount axes, in degrees:

- alt-az mount: ``a`` is the azimuth (north through east), ``b`` the altitude;
- equatorial mount: ``a`` is the hour angle, ``b`` the declination.

``side`` is 1, or -1 for a German equatorial mount on the other pier side.
The cone error, the axis error and the index error of ``b`` change their
sign with it.
"""

import logging
import math
from dataclasses import dataclass, replace
from typing import Optional, Sequence

import numpy as np

logger = logging.getLogger("MountControl")

# A build uses at least this many points.
MIN_POINTS = 4
# A point with a larger residual than this can be a wrong solve. The fit
# drops the worst one, one time.
OUTLIER_DEG = 0.25
# A model with a larger RMS residual than this is not usable.
MAX_RMS_DEG = 0.5
# 1/cos(b) and tan(b) use at most this angle: they have no limit at 90°.
MAX_B_DEG = 88.0

# The noise of one point, and the usual size of each term. A term that the
# points do not show stays near zero.
_NOISE_DEG = 0.02
_TERMS = ("index_a", "index_b", "tilt_x", "tilt_y", "cone", "axes", "shift_b")
_USUAL_DEG = np.array([1000.0, 90.0, 5.0, 5.0, 2.0, 0.3, 2.0])

_SKY_ROUNDS = 5

# The points of a build: steps of azimuth from the start, and the part of the
# altitude range (0 is the lowest). At one altitude, a cone error looks the
# same as an index error of the azimuth, so the altitudes differ.
_PLAN = ((30, 0.0), (90, 1.0), (150, 0.5), (210, 0.0), (270, 1.0), (330, 0.5))
PLAN_LOW_DEG = 35.0
PLAN_HIGH_DEG = 65.0
# The number of points, and the usual time for one: the goto, the settle time
# and the plate solve.
PLAN_POINTS = 6
PLACE_SECS = 40.0
# With fewer points than this after the plan, the build looks for more places.
ENOUGH_POINTS = 6
# This many places in a row without a solve end the plan, and then the search.
MAX_FAILS = 3
# The search: the wanted and the smallest distance between two points, and the
# distance from a place without a solve.
_SPREAD_DEG = 14.0
_MIN_APART_DEG = 8.0
_BLOCKED_DEG = 10.0
# An equatorial mount gets no point nearer than this to the pole or to the
# meridian (degrees of declination and of hour angle).
_POLE_GAP_DEG = 10.0
_MERIDIAN_GAP_DEG = 5.0


# The kinds of mounts. The side of the last one changes at the meridian, and the
# driver does not report it.
ALTAZ = "altaz"
EQUATORIAL = "equatorial"
EQUATORIAL_FLIPS = "equatorial_flips"


def wrap180(angle: float) -> float:
    return (angle + 180.0) % 360.0 - 180.0


# Plain numbers: small numpy arrays make a fit about three times slower.
_Vector = tuple[float, float, float]


def _vector(a: float, b: float) -> _Vector:
    ra, rb = math.radians(a), math.radians(b)
    return (math.cos(rb) * math.cos(ra), math.cos(rb) * math.sin(ra), math.sin(rb))


def _angles(v: _Vector) -> tuple[float, float]:
    b = math.degrees(math.asin(max(-1.0, min(1.0, v[2]))))
    return math.degrees(math.atan2(v[1], v[0])), b


def _swap(a: float, b: float, lat: float) -> tuple[float, float]:
    """Between (azimuth, altitude) and (hour angle, declination). The same
    formula works in both directions."""
    ra, rb, rl = math.radians(a), math.radians(b), math.radians(lat)
    x = math.sin(rb) * math.cos(rl) - math.cos(rb) * math.cos(ra) * math.sin(rl)
    y = -math.cos(rb) * math.sin(ra)
    z = math.sin(rb) * math.sin(rl) + math.cos(rb) * math.cos(ra) * math.cos(rl)
    return (
        math.degrees(math.atan2(y, x)),
        math.degrees(math.asin(max(-1.0, min(1.0, z)))),
    )


@dataclass(frozen=True)
class Frame:
    """The frame of the mount axes at one moment: ``lat`` and ``lst`` are the
    latitude and the local sidereal time in degrees."""

    altaz: bool
    lat: float
    lst: float

    def from_radec(self, ra: float, dec: float) -> tuple[float, float]:
        hour_angle = wrap180(self.lst - ra)
        if not self.altaz:
            return hour_angle, dec
        return _swap(hour_angle, dec, self.lat)

    def to_radec(self, a: float, b: float) -> tuple[float, float]:
        # Through a vector: b can be past 90°.
        a, b = _angles(_vector(a, b))
        if self.altaz:
            a, b = _swap(a, b, self.lat)
        return (self.lst - a) % 360.0, b


@dataclass(frozen=True)
class Point:
    """One measured point: the true position (a, b), the position that the
    mount reports, and the pier side."""

    a: float
    b: float
    mount_a: float
    mount_b: float
    side: int = 1


@dataclass(frozen=True)
class PointingModel:
    """The errors of a mount in degrees.

    ``index_a`` and ``index_b`` are the zero points of the axes. ``tilt_x``
    and ``tilt_y`` turn the primary axis away from the vertical (or from the
    pole). ``cone`` is the angle between the telescope and the line that is
    square to the second axis. ``axes`` is the error of the 90° between the
    two axes. ``shift_b`` is an error of the reported b that is the same on
    both pier sides: a driver can keep a sync as a shift of the declination.
    With points on one side only, it is part of ``index_b``.

    The other terms are small. ``bend`` is the weight of the tube: it moves the
    telescope down. ``level`` is an error of b that changes with its sine. The
    ``gear`` terms are errors of a that repeat one time and two times in a
    turn, and the ``wave`` terms are an error of b that repeats two times in a
    turn of a. ``lat`` is the latitude, for the bend of an equatorial mount.
    """

    altaz: bool
    index_a: float = 0.0
    index_b: float = 0.0
    tilt_x: float = 0.0
    tilt_y: float = 0.0
    cone: float = 0.0
    axes: float = 0.0
    shift_b: float = 0.0
    bend: float = 0.0
    level: float = 0.0
    gear_sin: float = 0.0
    gear_cos: float = 0.0
    gear2_sin: float = 0.0
    gear2_cos: float = 0.0
    wave_sin: float = 0.0
    wave_cos: float = 0.0
    lat: float = 0.0
    points: int = 0
    rms_deg: float = 0.0

    @property
    def tilt_deg(self) -> float:
        return math.hypot(self.tilt_x, self.tilt_y)

    def _tilt(self, v: _Vector, sign: float) -> _Vector:
        """Turn v by the tilt (sign 1) or back (sign -1)."""
        size = self.tilt_deg
        if size == 0.0:
            return v
        x, y, z = v
        axis_x, axis_y = self.tilt_x / size, self.tilt_y / size
        cos, sin = math.cos(math.radians(size)), sign * math.sin(math.radians(size))
        along = (axis_x * x + axis_y * y) * (1.0 - cos)
        return (
            x * cos + axis_y * z * sin + axis_x * along,
            y * cos - axis_x * z * sin + axis_y * along,
            z * cos + (axis_x * y - axis_y * x) * sin,
        )

    def _side_shift(self, b: float, side: int) -> float:
        """The shift of a from the cone error and the axis error."""
        rb = math.radians(max(-MAX_B_DEG, min(MAX_B_DEG, b)))
        return side * (self.cone / math.cos(rb) + self.axes * math.tan(rb))

    def _small_terms(self, a: float, b: float) -> tuple[float, float]:
        """The shift of a and b from the tube and the gears at (a, b)."""
        ra = math.radians(a)
        rb = math.radians(max(-MAX_B_DEG, min(MAX_B_DEG, b)))
        sin2, cos2 = math.sin(2 * ra), math.cos(2 * ra)
        d_a = (
            self.gear_sin * math.sin(ra)
            + self.gear_cos * math.cos(ra)
            + self.gear2_sin * sin2
            + self.gear2_cos * cos2
        )
        d_b = self.level * math.sin(rb) + self.wave_sin * sin2 + self.wave_cos * cos2
        if self.altaz:
            return d_a, d_b - self.bend * math.cos(rb)
        rl = math.radians(self.lat)
        d_a += self.bend * math.cos(rl) * math.sin(ra) / math.cos(rb)
        d_b += self.bend * (
            math.cos(rl) * math.cos(ra) * math.sin(rb) - math.sin(rl) * math.cos(rb)
        )
        return d_a, d_b

    def to_mount(self, a: float, b: float, side: int = 1) -> tuple[float, float]:
        """The position that the mount reports when it points at (a, b)."""
        a1, b1 = _angles(self._tilt(_vector(a, b), 1.0))
        d_a, d_b = self._small_terms(a, b)
        return (
            wrap180(a1 + self.index_a + self._side_shift(b1, side) + d_a),
            b1 + side * self.index_b + self.shift_b + d_b,
        )

    def to_sky(self, a: float, b: float, side: int = 1) -> tuple[float, float]:
        """Where the mount points when it reports (a, b)."""
        d_a = d_b = 0.0
        # The small terms belong to the sky position, so each round has a
        # better one.
        for _round in range(_SKY_ROUNDS):
            b1 = b - side * self.index_b - self.shift_b - d_b
            a1 = a - self.index_a - self._side_shift(b1, side) - d_a
            sky = _angles(self._tilt(_vector(a1, b1), -1.0))
            d_a, d_b = self._small_terms(*sky)
        return sky

    def shift_at(self, point: Point) -> tuple[float, float]:
        """The change of the two index errors that puts the model exactly on
        this point."""
        a, b = self.to_mount(point.a, point.b, point.side)
        return wrap180(point.mount_a - a), (point.mount_b - b) * point.side

    def shifted(self, shift: tuple[float, float]) -> "PointingModel":
        return replace(
            self,
            index_a=wrap180(self.index_a + shift[0]),
            index_b=self.index_b + shift[1],
        )

    def residual_deg(self, point: Point) -> float:
        """The angle on the sky between the model and a point."""
        d_a, d_b = self.shift_at(point)
        return math.hypot(d_a * math.cos(math.radians(point.b)), d_b)


def _solve(points: Sequence[Point], altaz: bool) -> PointingModel:
    """The least-squares fit. Each term also has a usual size, so few points
    give a stable result."""
    diffs = [math.radians(p.mount_a - p.a) for p in points]
    x = np.zeros(len(_TERMS))
    x[0] = math.degrees(
        math.atan2(sum(math.sin(d) for d in diffs), sum(math.cos(d) for d in diffs))
    )
    start = x.copy()

    def model(values: np.ndarray) -> PointingModel:
        terms = dict(zip(_TERMS, (float(v) for v in values)))
        return PointingModel(altaz, **terms)  # type: ignore[arg-type]

    def residuals(values: np.ndarray) -> np.ndarray:
        candidate = model(values)
        out = []
        for p in points:
            d_a, d_b = candidate.shift_at(p)
            out += [d_a * math.cos(math.radians(p.b)), d_b]
        return np.concatenate(
            [np.array(out) / _NOISE_DEG, (values - start) / _USUAL_DEG]
        )

    step = 1e-4
    for _round in range(15):
        r = residuals(x)
        jacobian = np.empty((len(r), len(x)))
        for i in range(len(x)):
            moved = x.copy()
            moved[i] += step
            jacobian[:, i] = (residuals(moved) - r) / step
        change = np.linalg.lstsq(jacobian, -r, rcond=None)[0]
        x = x + change
        if float(np.max(np.abs(change))) < 1e-6:
            break
    fitted = model(x)
    rms = math.sqrt(sum(fitted.residual_deg(p) ** 2 for p in points) / len(points))
    return replace(fitted, points=len(points), rms_deg=rms)


def fit(points: Sequence[Point], altaz: bool) -> PointingModel:
    """The model of one or more points. It always returns a model: check
    ``rms_deg`` and ``points`` (see usable)."""
    return fit_points(points, altaz)[0]


def fit_points(
    points: Sequence[Point], altaz: bool
) -> tuple[PointingModel, list[Point]]:
    """The model (fit), and the points that it uses."""
    model = _solve(points, altaz)
    if len(points) <= MIN_POINTS:
        return model, list(points)
    # A wrong point pulls the fit, so its own residual is not always the
    # largest one. Leave out each point in turn.
    if max(model.residual_deg(p) for p in points) <= OUTLIER_DEG:
        return model, list(points)
    trials = []
    for left_out in points:
        rest = [p for p in points if p is not left_out]
        trials.append((_solve(rest, altaz), rest))
    best, used = min(trials, key=lambda trial: trial[0].rms_deg)
    logger.info(
        "Pointing model: one point dropped, RMS %.3f° -> %.3f°",
        model.rms_deg,
        best.rms_deg,
    )
    return best, used


def usable(model: PointingModel) -> bool:
    return (
        model.points >= MIN_POINTS
        and math.isfinite(model.rms_deg)
        and model.rms_deg <= MAX_RMS_DEG
    )


def _reachable(az: float, alt: float, frame: Frame, german: bool) -> bool:
    """False near the pole of an equatorial mount, and near the meridian of
    a German one."""
    if frame.altaz:
        return True
    hour_angle, dec = _swap(az, alt, frame.lat)
    return abs(dec) <= 90.0 - _POLE_GAP_DEG and (
        not german or _MERIDIAN_GAP_DEG <= abs(hour_angle) <= 180.0 - _MERIDIAN_GAP_DEG
    )


def _sky_deg(one: tuple[float, float], two: tuple[float, float]) -> float:
    """The angle between two places in the sky."""
    dot = sum(u * v for u, v in zip(_vector(*one), _vector(*two)))
    return math.degrees(math.acos(max(-1.0, min(1.0, dot))))


class Places:
    """The next place of a build. It starts with the plan around the sky.
    When trees hide much of the sky, it looks for more places near the ones
    that had a plate solve.

    ``start`` is the (azimuth, altitude) of the solve at the start. It is a
    point of the model when ``start_counts`` is True. ``enough`` is the
    number of points at which no more places are necessary after the plan."""

    def __init__(
        self,
        start: tuple[float, float],
        frame: Frame,
        low: float,
        high: float,
        german: bool = False,
        enough: int = ENOUGH_POINTS,
        start_counts: bool = True,
        most: int = PLAN_POINTS,
    ):
        self.frame, self.low, self.high, self.german = frame, low, high, german
        self.enough = enough
        self._plan = plan(start[0], frame, low, high, german)[:most]
        self._open = [start]
        self._good = [start] if start_counts else []
        self._blocked: list[tuple[float, float]] = []
        self._fails = 0
        self.searching = False
        self.visited = 0

    def total(self) -> int:
        """The expected number of places, with the ones up to now."""
        if self.searching:
            return self.visited + max(1, self.enough - len(self._good))
        return self.visited + len(self._plan)

    def good(self) -> int:
        """The number of points up to now."""
        return len(self._good)

    def report(self, place: tuple[float, float], solved: bool) -> None:
        """The result at a place."""
        if solved:
            self._open.append(place)
            self._good.append(place)
            self._fails = 0
        else:
            self._blocked.append(place)

    def failed(self) -> None:
        """The last place of next() gave no point, also at a second try."""
        self._fails += 1

    def next(self) -> Optional[tuple[float, float]]:
        """The next place, or None at the end."""
        if not self.searching and (not self._plan or self._fails >= MAX_FAILS):
            self.searching = True
            self._fails = 0
        if not self.searching:
            place: Optional[tuple[float, float]] = self._plan.pop(0)
        elif len(self._good) >= self.enough or self._fails >= MAX_FAILS:
            place = None
        else:
            place = self._near_an_open_place()
        if place is not None:
            self.visited += 1
        return place

    def _near_an_open_place(self) -> Optional[tuple[float, float]]:
        """The place that is the farthest from the points, up to
        _SPREAD_DEG, and then the nearest to a place that had a solve."""
        best, best_score = None, (0.0, 0.0)
        for az, _alt in self._open:
            for offset in (0, 10, -10, 20, -20, 30, -30, 40, -40):
                for alt in (self.low, (self.low + self.high) / 2, self.high):
                    place = ((az + offset) % 360.0, alt)
                    if any(_sky_deg(place, b) < _BLOCKED_DEG for b in self._blocked):
                        continue
                    if not _reachable(*place, self.frame, self.german):
                        continue
                    apart = min(
                        (_sky_deg(place, g) for g in self._good), default=_SPREAD_DEG
                    )
                    if apart < _MIN_APART_DEG:
                        continue
                    near = min(_sky_deg(place, o) for o in self._open)
                    score = (min(apart, _SPREAD_DEG), -near)
                    if best is None or score > best_score:
                        best, best_score = place, score
        return best


def plan(
    start_az: float, frame: Frame, low: float, high: float, german: bool = False
) -> list[tuple[float, float]]:
    """The (azimuth, altitude) of the points of a build, between the
    altitudes ``low`` and ``high``. The path goes one time around the sky. A
    German equatorial mount gets all points of one side of the meridian
    first, so it flips one time."""
    targets = []
    for step, part in _PLAN:
        alt = low + part * (high - low)
        for extra in (0, 10, -10, 20, -20):
            az = (start_az + step + extra) % 360.0
            if _reachable(az, alt, frame, german):
                targets.append((az, alt, _swap(az, alt, frame.lat)[0]))
                break
    if german and targets:
        first_east = _swap(start_az, (low + high) / 2, frame.lat)[0] < 0
        targets.sort(key=lambda t: (t[2] < 0) != first_east)
    return [(az, alt) for az, alt, _hour_angle in targets]
