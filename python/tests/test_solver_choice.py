"""The plate solvers of Dev Tools > Solver give the same answer."""

from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest
import tetra3
from PIL import Image

from PiFinder import solver_choice
from PiFinder.solve_geometry import DB_MAX_FOV, DB_MIN_FOV
from PiFinder.solver import _detect_and_solve
from PiFinder.solver_choice import SOLVER_CHOICES, SolverSelector, Tetra3rsSolver
from PiFinder.types.positioning import SelectSolver
from PiFinder.ui import callbacks
from PiFinder.ui.menu_structure import pifinder_menu

IMAGES = Path(__file__).parents[2] / "test_images"
SIZE = (512, 512)
# Off centre in both axes, so a swapped or mirrored axis shows.
TARGET_PIXEL = (100, 400)
GATE = {"fov_estimate": 10.5, "fov_max_error": 1.0, "distortion": 0}


@pytest.fixture(scope="module")
def cedar():
    return tetra3.Tetra3("default_database")


@pytest.fixture(scope="module")
def rust(cedar):
    return Tetra3rsSolver(cedar)


def _stars(name):
    image = np.asarray(Image.open(IMAGES / name).convert("L"), dtype=np.uint8)
    return tetra3.get_centroids_from_image(image)


def _separation(a, b):
    """Angle between two (RA, Dec) points, in degrees."""
    (ra1, dec1), (ra2, dec2) = np.radians(a), np.radians(b)
    cos = np.sin(dec1) * np.sin(dec2) + np.cos(dec1) * np.cos(dec2) * np.cos(ra1 - ra2)
    return np.degrees(np.arccos(np.clip(cos, -1, 1)))


@pytest.mark.unit
@pytest.mark.parametrize(
    "name", ["pifinder_debug.png", "pifinder_debug_02.png", "orion_bad.png"]
)
@pytest.mark.parametrize("gate", [GATE, {"distortion": 0}], ids=["gated", "ungated"])
def test_tetra3rs_gives_the_result_of_cedar(cedar, rust, name, gate):
    stars = _stars(name)
    first = cedar.solve_from_centroids(
        stars,
        SIZE,
        match_max_error=0.005,
        return_matches=True,
        target_pixel=TARGET_PIXEL,
        **GATE,
    )
    sky = [[first["RA_target"], first["Dec_target"]]]
    solution = rust.solve_from_centroids(
        stars, SIZE, target_pixel=TARGET_PIXEL, target_sky_coord=sky, **gate
    )

    centre = (solution["RA"], solution["Dec"])
    assert _separation(centre, (first["RA"], first["Dec"])) < 0.02
    target = (solution["RA_target"], solution["Dec_target"])
    assert _separation(target, sky[0]) < 0.04
    assert abs((solution["Roll"] - first["Roll"] + 180) % 360 - 180) < 0.1
    assert solution["FOV"] == pytest.approx(first["FOV"], rel=0.01)
    assert solution["y_target"] == pytest.approx(TARGET_PIXEL[0], abs=2)
    assert solution["x_target"] == pytest.approx(TARGET_PIXEL[1], abs=2)

    # SQM reads these three lists by index.
    ours = {
        tuple(np.round(yx, 2)): (hip, star[2])
        for yx, star, hip in zip(
            solution["matched_centroids"],
            solution["matched_stars"],
            solution["matched_catID"],
            strict=True,
        )
    }
    theirs = {
        tuple(np.round(yx, 2)): (hip, star[2])
        for yx, star, hip in zip(
            first["matched_centroids"], first["matched_stars"], first["matched_catID"]
        )
    }
    shared = ours.keys() & theirs.keys()
    assert len(shared) >= 0.8 * len(theirs)
    same = sum(ours[k][0] == theirs[k][0] for k in shared)
    assert same >= 0.9 * len(shared)


@pytest.mark.unit
def test_a_failed_tetra3rs_solve_has_no_position(rust):
    stars = np.random.default_rng(1).uniform(5, 507, (12, 2))
    assert rust.solve_from_centroids(stars, SIZE, **GATE)["RA"] is None


@pytest.mark.unit
def test_a_sky_target_outside_the_image_has_no_pixel(rust):
    solution = rust.solve_from_centroids(
        _stars("pifinder_debug.png"), SIZE, target_sky_coord=[[24.9, 60.0]], **GATE
    )
    assert solution["RA"] is not None
    assert solution.get("x_target") is None


@pytest.mark.unit
def test_the_packaged_database_covers_the_fields_of_cedar(rust):
    assert rust._db.min_fov_deg == pytest.approx(DB_MIN_FOV)
    assert rust._db.max_fov_deg == pytest.approx(DB_MAX_FOV)


@pytest.mark.unit
@pytest.mark.parametrize("name, radius", [("cedar", 0.01), ("cedar_005", 0.005)])
def test_cedar_gets_the_match_radius_of_the_choice(name, radius):
    cedar = MagicMock()
    SolverSelector(cedar, name).solve([(1, 2)], SIZE, target_pixel=(3, 4))
    assert cedar.solve_from_centroids.call_args.kwargs == {
        "match_radius": radius,
        "match_max_error": 0.005,
        "return_matches": True,
        "solve_timeout": 1000,
        "target_pixel": (3, 4),
    }


class _Panic(BaseException):
    """As pyo3's PanicException: not an Exception."""


@pytest.mark.unit
@pytest.mark.parametrize("error", [ImportError, _Panic])
def test_cedar_takes_over_when_tetra3rs_fails(monkeypatch, error):
    monkeypatch.setattr(solver_choice, "Tetra3rsSolver", MagicMock(side_effect=error))
    cedar = MagicMock()
    selector = SolverSelector(cedar, "tetra3rs")
    assert selector.solve([], SIZE) is cedar.solve_from_centroids.return_value
    assert selector.name == "cedar"
    assert cedar.solve_from_centroids.call_args.kwargs["match_radius"] == 0.01


@pytest.mark.unit
def test_an_unknown_choice_is_cedar():
    assert SolverSelector(MagicMock(), None).name == "cedar"


def _attempt(name, stars_at, solves_with):
    """Run one frame. ``stars_at`` maps a threshold to its number of stars."""
    selector = SolverSelector(MagicMock(), name)
    solved = []

    def solve(stars, size, **kwargs):
        solved.append(len(stars))
        return {"RA": 1.0 if len(stars) >= solves_with else None, "T_solve": 2.0}

    selector.solve = solve
    result = _detect_and_solve(lambda s: [(0, 0)] * stars_at[s], selector, SIZE)
    return result, solved


@pytest.mark.unit
class TestSecondThreshold:
    def test_a_solved_frame_is_not_tried_again(self):
        (solution, stars, _, sigma), solved = _attempt("tetra3rs", {8: 9}, 6)
        assert (solution["RA"], len(stars), sigma, solved) == (1.0, 9, 8, [9])

    def test_a_failed_frame_is_tried_with_fainter_stars(self):
        (solution, stars, _, sigma), solved = _attempt("tetra3rs", {8: 5, 5: 9}, 6)
        assert (solution["RA"], len(stars), sigma, solved) == (1.0, 9, 5, [5, 9])
        assert solution["T_solve"] == 4.0

    def test_no_new_stars_means_no_new_solve(self):
        (solution, *_), solved = _attempt("tetra3rs", {8: 5, 5: 5}, 6)
        assert (solution["RA"], solved) == (None, [5])

    def test_no_stars_gives_no_solution(self):
        (solution, stars, _, _), solved = _attempt("cedar_005_s5", {8: 0, 5: 0}, 6)
        assert (solution, stars, solved) == ({}, [], [])

    def test_the_normal_solver_has_one_threshold(self):
        _, solved = _attempt("cedar", {8: 5}, 6)
        assert solved == [5]


def _find(menu, option):
    if menu.get("config_option") == option:
        return menu
    found = (_find(item, option) for item in menu.get("items", []))
    return next((item for item in found if item), None)


@pytest.mark.unit
def test_the_menu_offers_every_choice():
    menu = _find(pifinder_menu, "solver_choice")
    assert [item["value"] for item in menu["items"]] == list(SOLVER_CHOICES)


@pytest.mark.unit
def test_the_menu_tells_the_solver():
    module = MagicMock()
    module.config_object.get_option.return_value = "tetra3rs"
    callbacks.apply_solver_choice(module)
    module.command_queues["align_command"].put.assert_called_once_with(
        SelectSolver("tetra3rs")
    )
