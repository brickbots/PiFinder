"""The PiFinder pointing model: the tilt and the cone error of a mount.

PiFinder measures where the telescope points (plate solves) and where the
mount says that it points, at some places in the sky. The fit of these
points gives the errors of the mount. A goto then sends the position that
the mount must report to point at the target.

The model needs only the position that the mount reports, so it works with
each INDI driver. It does not change a model inside the mount.

All positions are angles in the frame of the mount axes, in degrees:

- alt-az mount: ``a`` is the azimuth (north through east), ``b`` the altitude;
- equatorial mount: ``a`` is the hour angle, ``b`` the declination.

``side`` is 1, or -1 for a German equatorial mount on the other pier side.
The cone error, the axis error and the index error of ``b`` change their
sign with it.
"""

import json
import logging
import math
import os
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Optional, Sequence

import numpy as np

logger = logging.getLogger("MountControl")

FILE_NAME = "pointing_model.json"
# The values of the setting (mount_control_pointing_model).
OFF = "off"
PIFINDER = "pifinder"
MOUNT = "mount"
CHOICES = (OFF, PIFINDER, MOUNT)

# A build uses at least this many points.
MIN_POINTS = 4
# A point with a larger residual than this can be a wrong solve. The fit
# drops the worst one, one time.
OUTLIER_DEG = 0.25
# A model with a larger RMS residual than this is not usable.
MAX_RMS_DEG = 0.5
# The model loaded from the file is not older than this. A tripod that moves
# has another tilt.
MAX_AGE_S = 12 * 3600.0
# 1/cos(b) and tan(b) use at most this angle: they have no limit at 90°.
MAX_B_DEG = 88.0

# The noise of one point, and the usual size of each term. A term that the
# points do not show stays near zero.
_NOISE_DEG = 0.02
_TERMS = ("index_a", "index_b", "tilt_x", "tilt_y", "cone", "axes", "shift_b")
_USUAL_DEG = np.array([1000.0, 90.0, 5.0, 5.0, 2.0, 0.3, 2.0])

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
# An equatorial mount gets no point nearer than this to the pole or to the
# meridian (degrees of declination and of hour angle).
_POLE_GAP_DEG = 10.0
_MERIDIAN_GAP_DEG = 5.0


def wrap180(angle: float) -> float:
    return (angle + 180.0) % 360.0 - 180.0


def _vector(a: float, b: float) -> np.ndarray:
    ra, rb = math.radians(a), math.radians(b)
    return np.array(
        [math.cos(rb) * math.cos(ra), math.cos(rb) * math.sin(ra), math.sin(rb)]
    )


def _angles(v: np.ndarray) -> tuple[float, float]:
    b = math.degrees(math.asin(max(-1.0, min(1.0, float(v[2])))))
    return math.degrees(math.atan2(float(v[1]), float(v[0]))), b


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
    """

    altaz: bool
    index_a: float = 0.0
    index_b: float = 0.0
    tilt_x: float = 0.0
    tilt_y: float = 0.0
    cone: float = 0.0
    axes: float = 0.0
    shift_b: float = 0.0
    points: int = 0
    rms_deg: float = 0.0
    # The UTC time of the build (unix time).
    created: float = 0.0

    @property
    def tilt_deg(self) -> float:
        return math.hypot(self.tilt_x, self.tilt_y)

    def _tilt(self, v: np.ndarray, sign: float) -> np.ndarray:
        """Turn v by the tilt (sign 1) or back (sign -1)."""
        angle = math.radians(self.tilt_deg)
        if angle == 0.0:
            return v
        axis = np.array([self.tilt_x, self.tilt_y, 0.0]) / self.tilt_deg
        angle *= sign
        return (
            v * math.cos(angle)
            + np.cross(axis, v) * math.sin(angle)
            + axis * float(axis @ v) * (1.0 - math.cos(angle))
        )

    def _side_shift(self, b: float, side: int) -> float:
        """The shift of a from the cone error and the axis error."""
        rb = math.radians(max(-MAX_B_DEG, min(MAX_B_DEG, b)))
        return side * (self.cone / math.cos(rb) + self.axes * math.tan(rb))

    def to_mount(self, a: float, b: float, side: int = 1) -> tuple[float, float]:
        """The position that the mount reports when it points at (a, b)."""
        a1, b1 = _angles(self._tilt(_vector(a, b), 1.0))
        return (
            wrap180(a1 + self.index_a + self._side_shift(b1, side)),
            b1 + side * self.index_b + self.shift_b,
        )

    def to_sky(self, a: float, b: float, side: int = 1) -> tuple[float, float]:
        """Where the mount points when it reports (a, b)."""
        b1 = b - side * self.index_b - self.shift_b
        a1 = a - self.index_a - self._side_shift(b1, side)
        return _angles(self._tilt(_vector(a1, b1), -1.0))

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
    model = _solve(points, altaz)
    if len(points) <= MIN_POINTS:
        return model
    # A wrong point pulls the fit, so its own residual is not always the
    # largest one. Leave out each point in turn.
    if max(model.residual_deg(p) for p in points) <= OUTLIER_DEG:
        return model
    trials = [
        _solve([p for p in points if p is not left_out], altaz) for left_out in points
    ]
    best = min(trials, key=lambda m: m.rms_deg)
    logger.info(
        "Pointing model: one point dropped, RMS %.3f° -> %.3f°",
        model.rms_deg,
        best.rms_deg,
    )
    return best


def usable(model: PointingModel) -> bool:
    return (
        model.points >= MIN_POINTS
        and math.isfinite(model.rms_deg)
        and model.rms_deg <= MAX_RMS_DEG
    )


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
            hour_angle, dec = _swap(az, alt, frame.lat)
            clear = frame.altaz or (
                abs(dec) <= 90.0 - _POLE_GAP_DEG
                and (
                    not german
                    or _MERIDIAN_GAP_DEG <= abs(hour_angle) <= 180.0 - _MERIDIAN_GAP_DEG
                )
            )
            if clear:
                targets.append((az, alt, hour_angle))
                break
    if german and targets:
        first_east = _swap(start_az, (low + high) / 2, frame.lat)[0] < 0
        targets.sort(key=lambda t: (t[2] < 0) != first_east)
    return [(az, alt) for az, alt, _hour_angle in targets]


class PointingModelStore:
    """The file with the last model. Without a path it stays in memory."""

    def __init__(self, path: Optional[Path] = None):
        self.path = path
        self._memory: dict = {}

    def load(self, mount: str) -> Optional[PointingModel]:
        """The model of this mount (its model name), or None."""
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
            values = dict(data["model"])
            altaz, points = values.pop("altaz") is True, int(values.pop("points"))
            model = PointingModel(
                altaz=altaz,
                points=points,
                **{name: float(value) for name, value in values.items()},
            )
        except (KeyError, TypeError, ValueError) as e:
            logger.warning("Bad pointing model in %s: %s", self.path, e)
            return None
        if not all(
            math.isfinite(v) for v in asdict(model).values() if isinstance(v, float)
        ):
            logger.warning("Bad pointing model in %s", self.path)
            return None
        return model

    def save(self, mount: str, model: PointingModel) -> None:
        self._write({"mount": mount, "model": asdict(model)})

    def clear(self) -> None:
        self._write({})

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
