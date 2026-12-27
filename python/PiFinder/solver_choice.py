"""The plate solvers that Dev Tools > Solver can select.

Every choice gets its stars from the same detector. They differ in the solver,
in its settings, and in the detection thresholds they try.
"""

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import numpy as np

from PiFinder.solve_geometry import DB_MAX_FOV, DB_MIN_FOV

try:
    import tetra3rs
except ImportError:
    # Only the choice that needs it fails, and then Cedar takes over.
    tetra3rs = None  # type: ignore[assignment]

logger = logging.getLogger("Solver")

SOLVE_TIMEOUT_MS = 1000
# A tetra3rs star and a Cedar star closer than this are the same star.
SAME_STAR_ARCSEC = 30.0


@dataclass(frozen=True)
class SolverChoice:
    """One value of the ``solver_choice`` option."""

    use_tetra3rs: bool = False
    match_radius: float = 0.01
    # Detection thresholds, tried in turn until one gives a solve.
    sigmas: Tuple[int, ...] = (8,)


DEFAULT_SOLVER = "cedar"
SOLVER_CHOICES: Dict[str, SolverChoice] = {
    DEFAULT_SOLVER: SolverChoice(),
    "cedar_005": SolverChoice(match_radius=0.005),
    "cedar_005_s5": SolverChoice(match_radius=0.005, sigmas=(8, 5)),
    "tetra3rs": SolverChoice(use_tetra3rs=True, sigmas=(8, 5)),
}


class Tetra3rsSolver:
    """tetra3rs with the arguments and the result fields of Cedar-Solve.

    tetra3rs identifies stars by Gaia number. SQM and the focus screen need
    Hipparcos numbers and V magnitudes, so each matched star is looked up by
    position in the catalog of ``cedar``, the loaded Cedar-Solve instance.
    """

    def __init__(self, cedar) -> None:
        # The build puts the database in the package, because a Pi needs many
        # seconds to make it. See nixos/pkgs/tetra3rs-database.nix.
        path = Path(tetra3rs.__file__).with_name("pifinder-database.bin")
        self._db = tetra3rs.SolverDatabase.load_from_file(str(path))
        self._cedar = cedar

        stars = [self._db.get_star(i) for i in range(self._db.num_stars)]
        vectors = _unit_vectors(
            np.array([s.ra_deg for s in stars]), np.array([s.dec_deg for s in stars])
        )
        distance, rows = cedar.star_kd_tree.query(vectors)
        same = distance < np.radians(SAME_STAR_ARCSEC / 3600)
        self._cedar_rows = {
            star.id: int(row) for star, row, ok in zip(stars, rows, same) if ok
        }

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
        **_cedar_only: Any,
    ) -> Dict[str, Any]:
        """Solve ``(y, x)`` centroids; see ``Tetra3.solve_from_centroids``."""
        centroids = np.asarray(star_centroids, dtype=float)
        if fov_estimate is None:
            # tetra3rs has no default: search the range of the database.
            fov_estimate = (DB_MIN_FOV + DB_MAX_FOV) / 2
            fov_max_error = (DB_MAX_FOV - DB_MIN_FOV) / 2

        # tetra3rs counts (x, y) from the image centre.
        centre_y, centre_x = size[0] / 2, size[1] / 2
        result = self._db.solve_from_centroids(
            centroids[:, ::-1] - (centre_x, centre_y),
            image_shape=size,
            fov_estimate_deg=fov_estimate,
            fov_max_error_deg=fov_max_error,
            match_radius=match_radius,
            solve_timeout_ms=solve_timeout,
        )
        # The camera image is never mirrored, so a mirrored match is false.
        if isinstance(result, tetra3rs.SolveFailure) or result.parity_flip:
            return {"RA": None, "FOV": None, "T_solve": result.solve_time_ms}

        # Cedar's roll is the position angle of image up; tetra3rs states it
        # for +Y, which is down.
        solution: Dict[str, Any] = {
            "RA": result.ra_deg,
            "Dec": result.dec_deg,
            "Roll": (180 - result.roll_deg) % 360,
            "FOV": result.fov_deg,
            "distortion": 0.0,
            "RMSE": result.rmse_arcsec,
            "Matches": result.num_matches,
            "Prob": result.probability,
            "T_solve": result.solve_time_ms,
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
        logger.info("Plate solver: %s, %s", self.name, self.choice)

    def solve(self, centroids, size, **kwargs: Any) -> Dict[str, Any]:
        kwargs.update(
            match_radius=self.choice.match_radius, solve_timeout=SOLVE_TIMEOUT_MS
        )
        if self.choice.use_tetra3rs:
            try:
                if self._tetra3rs is None:
                    self._tetra3rs = Tetra3rsSolver(self._cedar)
                return self._tetra3rs.solve_from_centroids(centroids, size, **kwargs)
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
