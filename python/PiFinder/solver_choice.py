"""The plate solvers that Dev Tools > Solver can select.

Every choice gets its stars from the same detector. They differ in the solver,
in its settings, and in the detection thresholds they try.
"""

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import numpy as np

try:
    import tetra3rs
except ImportError:
    # Only the choice that needs it fails, and then Cedar takes over.
    tetra3rs = None  # type: ignore[assignment]

logger = logging.getLogger("Solver")

SOLVE_TIMEOUT_MS = 1000
# A tetra3rs star and a Cedar star closer than this are the same star.
SAME_STAR_ARCSEC = 30.0
# The largest error of a star pattern. The default of tetra3rs (0.001) is too
# strict for real frames. 0.005 solves few frames more, but a frame with only
# false stars then takes five times as long.
TETRA3RS_MATCH_MAX_ERROR = 0.003
# How far the telescope can move from the last solve while the hint still counts.
HINT_UNCERTAINTY_DEG = 0.3
# The field of view and the distortion are fitted to at least this many stars. A
# hint can solve with 3 stars, which are too few to measure a lens.
MIN_LENS_FIT_STARS = 6


@dataclass(frozen=True)
class SolverChoice:
    """One value of the ``solver_choice`` option."""

    use_tetra3rs: bool = False
    # Look for the stars near the last solve first (tetra3rs only).
    use_hint: bool = False
    match_radius: float = 0.01
    # Detection thresholds, tried in turn until one gives a solve.
    sigmas: Tuple[int, ...] = (8,)


DEFAULT_SOLVER = "cedar"
SOLVER_CHOICES: Dict[str, SolverChoice] = {
    DEFAULT_SOLVER: SolverChoice(),
    "cedar_005": SolverChoice(match_radius=0.005),
    "cedar_005_s5": SolverChoice(match_radius=0.005, sigmas=(8, 5)),
    "tetra3rs": SolverChoice(use_tetra3rs=True, sigmas=(8, 5)),
    "tetra3rs_hint": SolverChoice(use_tetra3rs=True, use_hint=True, sigmas=(8, 5)),
}


class Tetra3rsSolver:
    """tetra3rs with the arguments and the result fields of Cedar-Solve.

    tetra3rs identifies stars by Gaia number. SQM and the focus screen need
    Hipparcos numbers and V magnitudes, so each matched star is looked up by
    position in the catalog of ``cedar``, the loaded Cedar-Solve instance.

    With a hint, tetra3rs looks for the catalog stars near the last solve. This
    solves frames with only 3 to 6 stars. The normal search follows when the
    hint gives no solve, so an old or wrong hint does no harm.

    tetra3rs uses a lens distortion but does not measure it. Each solve
    therefore ends with the fit of Cedar-Solve (see ``_fit_lens``).
    """

    def __init__(self, cedar) -> None:
        # The build puts the database in the package, because a Pi needs many
        # seconds to make it. See nixos/pkgs/tetra3rs-database.nix.
        path = Path(tetra3rs.__file__).with_name("pifinder-database.bin")
        self._db = tetra3rs.SolverDatabase.load_from_file(str(path))
        self._cedar = cedar
        # The last solve and its frame size.
        self._last: Optional[Tuple[Any, Tuple[int, int]]] = None

        stars = [self._db.get_star(i) for i in range(self._db.num_stars)]
        vectors = _unit_vectors(
            np.array([s.ra_deg for s in stars]), np.array([s.dec_deg for s in stars])
        )
        distance, rows = cedar.star_kd_tree.query(vectors)
        same = distance < np.radians(SAME_STAR_ARCSEC / 3600)
        self._cedar_rows = {
            star.id: int(row) for star, row, ok in zip(stars, rows, same) if ok
        }

    def forget_last_solve(self) -> None:
        self._last = None

    def _solve(self, stars, size, hint: bool, **kwargs: Any):
        """The tetra3rs result, None when there is no solve, with the time in
        ms and whether the hint gave the result."""
        kwargs.update(image_shape=size, match_max_error=TETRA3RS_MATCH_MAX_ERROR)
        solve_time = 0.0
        attempts = [kwargs]
        if hint and self._last is not None and self._last[1] == size:
            last = self._last[0]
            near = dict(
                kwargs,
                fov_estimate_deg=last.fov_deg,
                attitude_hint=last.rotation_matrix_icrs_to_camera,
                hint_uncertainty_deg=HINT_UNCERTAINTY_DEG,
                strict_hint=True,
            )
            attempts.insert(0, near)
        for attempt in attempts:
            result = self._db.solve_from_centroids(stars, **attempt)
            solve_time += result.solve_time_ms
            # The camera image is never mirrored, so a mirrored match is false.
            if not isinstance(result, tetra3rs.SolveFailure) and not result.parity_flip:
                self._last = (result, size)
                return result, solve_time, attempt is not kwargs
        return None, solve_time, False

    def solve_from_centroids(
        self,
        star_centroids,
        size: Tuple[int, int],
        fov_estimate: Optional[float] = None,
        fov_max_error: Optional[float] = None,
        match_radius: float = 0.01,
        solve_timeout: Optional[int] = None,
        target_pixel=None,
        target_sky_coord=None,
        use_hint: bool = False,
        distortion: Optional[float] = None,
        **_cedar_only: Any,
    ) -> Dict[str, Any]:
        """Solve ``(y, x)`` centroids; see ``Tetra3.solve_from_centroids``."""
        centroids = np.asarray(star_centroids, dtype=float).reshape(-1, 2)
        if fov_estimate is None:
            # tetra3rs has no default: search the range of the database.
            low, high = self._db.min_fov_deg, self._db.max_fov_deg
            fov_estimate, fov_max_error = (low + high) / 2, (high - low) / 2

        # tetra3rs counts (x, y) from the image centre.
        centre_y, centre_x = size[0] / 2, size[1] / 2
        points = centroids[:, ::-1] - (centre_x, centre_y)
        result, solve_time, hinted = self._solve(
            points,
            size,
            use_hint,
            fov_estimate_deg=fov_estimate,
            fov_max_error_deg=fov_max_error,
            camera_model=_camera_model(fov_estimate, distortion, size),
            match_radius=match_radius,
            solve_timeout_ms=solve_timeout,
        )
        if result is None:
            return {"RA": None, "FOV": None, "T_solve": solve_time}

        fov, rmse = result.fov_deg, result.rmse_arcsec
        distortion = distortion or 0.0
        if result.num_matches >= MIN_LENS_FIT_STARS:
            pairs = [
                (int(index), star.ra_deg, star.dec_deg)
                for index, star_id in zip(
                    result.matched_centroids, result.matched_catalog_ids
                )
                if (star := self._db.get_star_by_id(int(star_id))) is not None
            ]
            indexes, ra_deg, dec_deg = zip(*pairs)
            fov, distortion, rmse = _fit_lens(
                points[list(indexes)] / centre_x,
                _unit_vectors(np.array(ra_deg), np.array(dec_deg))
                @ np.asarray(result.rotation_matrix_icrs_to_camera).T,
            )

        # Cedar's roll is the position angle of image up; tetra3rs states it
        # for +Y, which is down.
        solution: Dict[str, Any] = {
            "RA": result.ra_deg,
            "Dec": result.dec_deg,
            "Roll": (180 - result.roll_deg) % 360,
            "FOV": fov,
            "distortion": distortion,
            "RMSE": rmse,
            "Matches": result.num_matches,
            "Prob": result.probability,
            "T_solve": solve_time,
            "Hinted": hinted,
        }
        if target_pixel is not None:
            y, x = target_pixel
            solution["RA_target"], solution["Dec_target"] = result.pixel_to_world(
                float(x - centre_x), float(y - centre_y)
            )
        if target_sky_coord is not None:
            ((ra, dec),) = target_sky_coord
            pixel = result.world_to_pixel(float(ra), float(dec))
            if (
                pixel is not None
                and abs(pixel[0]) < centre_x
                and abs(pixel[1]) < centre_y
            ):
                solution["x_target"] = pixel[0] + centre_x
                solution["y_target"] = pixel[1] + centre_y

        matched = [
            (int(index), self._cedar_rows[int(star_id)])
            for index, star_id in zip(
                result.matched_centroids, result.matched_catalog_ids
            )
            if int(star_id) in self._cedar_rows
        ]
        table = self._cedar.star_table
        solution["matched_centroids"] = [centroids[i].tolist() for i, _ in matched]
        solution["matched_stars"] = [
            [
                float(np.degrees(table[row, 0])),
                float(np.degrees(table[row, 1])),
                float(table[row, 5]),
            ]
            for _, row in matched
        ]
        solution["matched_catID"] = [
            int(self._cedar.star_catalog_IDs[row]) for _, row in matched
        ]
        return solution


class SolverSelector:
    """Gives the solver of the current choice, and Cedar when that one fails."""

    def __init__(self, cedar, name: Optional[str] = None) -> None:
        self._cedar = cedar
        self._tetra3rs: Optional[Tetra3rsSolver] = None
        self.select(name)

    def select(self, name: Optional[str]) -> None:
        if name not in SOLVER_CHOICES:
            name = DEFAULT_SOLVER
        self.name: str = name
        self.choice = SOLVER_CHOICES[name]
        if self._tetra3rs is not None:
            self._tetra3rs.forget_last_solve()
        logger.info("Plate solver: %s, %s", self.name, self.choice)

    def solve(self, centroids, size, **kwargs: Any) -> Dict[str, Any]:
        kwargs.update(
            match_radius=self.choice.match_radius, solve_timeout=SOLVE_TIMEOUT_MS
        )
        if self.choice.use_tetra3rs:
            try:
                if self._tetra3rs is None:
                    self._tetra3rs = Tetra3rsSolver(self._cedar)
                return self._tetra3rs.solve_from_centroids(
                    centroids, size, use_hint=self.choice.use_hint, **kwargs
                )
            except (KeyboardInterrupt, SystemExit):
                raise
            # A Rust panic is not an Exception.
            except BaseException:
                logger.exception("tetra3rs failed; Cedar solves until a new selection")
                self.select(DEFAULT_SOLVER)
                kwargs["match_radius"] = self.choice.match_radius
        return self._cedar.solve_from_centroids(
            centroids, size, match_max_error=0.005, return_matches=True, **kwargs
        )


def _unit_vectors(ra_deg: np.ndarray, dec_deg: np.ndarray) -> np.ndarray:
    ra, dec = np.radians(ra_deg), np.radians(dec_deg)
    return np.stack(
        [np.cos(dec) * np.cos(ra), np.cos(dec) * np.sin(ra), np.sin(dec)], axis=1
    )


def _camera_model(fov: float, distortion: Optional[float], size: Tuple[int, int]):
    """The tetra3rs camera with the FOV and distortion of Cedar, or None when
    there is no distortion.

    Cedar's distortion is the part of the radius that the lens adds at half the
    image width, and its FOV is that of the distorted image.
    """
    if not distortion:
        return None
    half_width = size[1] / 2
    return tetra3rs.CameraModel(
        half_width / np.tan(np.radians(fov / 2)) * (1 - distortion),
        size[1],
        size[0],
        distortion=tetra3rs.RadialDistortion(k1=distortion / half_width**2),
    )


def _fit_lens(points: np.ndarray, stars: np.ndarray) -> Tuple[float, float, float]:
    """The FOV (degrees), the distortion and the RMSE (arcsec) of one solve.

    The same least squares fit as Cedar-Solve. ``points`` are the matched
    centroids from the image centre, in units of half the image width.
    ``stars`` are the unit vectors of their catalog stars in the camera frame,
    with z along the optical axis.
    """
    radius = np.hypot(points[:, 0], points[:, 1])
    tangent = np.hypot(stars[:, 0], stars[:, 1]) / stars[:, 2]
    (focal, distortion), *_ = np.linalg.lstsq(
        np.stack([tangent, radius**3], axis=1), radius, rcond=None
    )
    focal /= 1 - distortion

    straight = points * ((1 - distortion * radius**2) / (1 - distortion))[:, None]
    seen = np.column_stack([straight / focal, np.ones(len(points))])
    seen /= np.linalg.norm(seen, axis=1, keepdims=True)
    errors = 2 * np.arcsin(np.linalg.norm(seen - stars, axis=1) / 2)
    return (
        float(np.degrees(2 * np.arctan(1 / focal))),
        float(distortion),
        float(np.degrees(np.sqrt(np.mean(errors**2))) * 3600),
    )
