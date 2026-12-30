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


def _distorted_frame(rust, fov, distortion, size):
    """Centroids of the 30 brightest catalog stars of one field, through a lens.
    The field centre is Dec 60, RA 25 and the sky north is image up."""
    ra0, dec0 = np.radians((25.0, 60.0))
    east = np.array([-np.sin(ra0), np.cos(ra0), 0])
    axis = np.array(
        [np.cos(dec0) * np.cos(ra0), np.cos(dec0) * np.sin(ra0), np.sin(dec0)]
    )
    stars = [rust._db.get_star(i) for i in range(rust._db.num_stars)]
    ra, dec = np.radians([(s.ra_deg, s.dec_deg) for s in stars]).T
    sky = np.stack([np.cos(dec) * np.cos(ra), np.cos(dec) * np.sin(ra), np.sin(dec)], 1)
    depth = sky @ axis
    ahead = depth > 0.9
    sky, depth = sky[ahead], depth[ahead]
    magnitude = np.array([s.magnitude for s in stars])[ahead]
    # Image right is west, image down is south.
    straight = np.stack([-(sky @ east), -(sky @ np.cross(axis, east))], 1)
    straight /= depth[:, None] * np.tan(np.radians(fov / 2))
    radius = np.hypot(*straight.T)
    # Cedar's lens: straight = seen * (1 - k * seen**2) / (1 - k).
    seen = radius.copy()
    for _ in range(50):
        seen = radius * (1 - distortion) / (1 - distortion * seen**2)
    height, width = size
    yx = (straight * (seen / radius)[:, None] * width / 2)[:, ::-1]
    yx += (height / 2, width / 2)
    inside = np.all((yx > 0) & (yx < size), axis=1) & (radius < 2)
    return yx[inside][np.argsort(magnitude[inside])][:30]


@pytest.mark.unit
@pytest.mark.parametrize("distortion", [-0.012, 0.008])
@pytest.mark.parametrize("size", [(512, 512), (512, 900)])
def test_a_solve_measures_the_lens_as_cedar_does(cedar, rust, distortion, size):
    stars = _distorted_frame(rust, 10.5, distortion, size)
    first = rust.solve_from_centroids(stars, size, **GATE)
    theirs = cedar.solve_from_centroids(stars, size, match_max_error=0.005, **GATE)
    assert first["distortion"] == pytest.approx(theirs["distortion"], abs=0.002)
    assert first["distortion"] == pytest.approx(distortion, abs=0.002)
    assert first["FOV"] == pytest.approx(10.5, abs=0.01)

    # The next solve starts with the measured lens.
    second = rust.solve_from_centroids(
        stars,
        size,
        fov_estimate=first["FOV"],
        fov_max_error=0.5,
        distortion=first["distortion"],
        target_pixel=(size[0] / 2, size[1] / 2),
    )
    assert second["distortion"] == pytest.approx(distortion, abs=0.0005)
    assert second["FOV"] == pytest.approx(10.5, abs=0.002)
    assert second["RMSE"] < 2
    assert _separation((second["RA"], second["Dec"]), (25, 60)) < 0.001
    assert _separation((second["RA_target"], second["Dec_target"]), (25, 60)) < 0.001


@pytest.mark.unit
def test_the_measured_lens_moves_a_target_near_the_corner(rust):
    """The sky position of a pixel includes the lens."""
    stars = _distorted_frame(rust, 10.5, -0.012, SIZE)
    lens = {"fov_estimate": 10.5, "fov_max_error": 0.5, "distortion": -0.012}
    first = rust.solve_from_centroids(stars, SIZE, **lens)
    corner, (ra, dec, _) = max(
        zip(first["matched_centroids"], first["matched_stars"]),
        key=lambda match: np.hypot(match[0][0] - 256, match[0][1] - 256),
    )
    solution = rust.solve_from_centroids(stars, SIZE, target_pixel=corner, **lens)
    target = (solution["RA_target"], solution["Dec_target"])
    # Without the lens, the position is wrong by more than 100 arcsec.
    assert _separation(target, (ra, dec)) * 3600 < 30


@pytest.mark.unit
def test_a_failed_tetra3rs_solve_has_no_position(rust):
    stars = np.random.default_rng(1).uniform(5, 507, (12, 2))
    assert rust.solve_from_centroids(stars, SIZE, **GATE)["RA"] is None


@pytest.mark.unit
@pytest.mark.parametrize("name", ["tetra3rs", "tetra3rs_hint"])
@pytest.mark.parametrize("count", range(6))
def test_few_stars_are_not_an_error(cedar, name, count):
    selector = SolverSelector(cedar, name)
    assert selector.solve(_stars("pifinder_debug.png"), SIZE, **GATE)["RA"]
    stars = np.random.default_rng(1).uniform(5, 507, (count, 2)).tolist()
    assert selector.solve(stars, SIZE, **GATE)["RA"] is None
    # An error selects Cedar.
    assert selector.name == name


@pytest.mark.unit
def test_a_sky_target_outside_the_image_has_no_pixel(rust):
    solution = rust.solve_from_centroids(
        _stars("pifinder_debug.png"), SIZE, target_sky_coord=[[24.9, 60.0]], **GATE
    )
    assert solution["RA"] is not None
    assert solution.get("x_target") is None


@pytest.mark.unit
def test_the_packaged_database_covers_the_fields_of_cedar(rust):
    # The usual camera has 10.4 degrees: it must not be close to the limit.
    assert rust._db.min_fov_deg == pytest.approx(8.8)
    assert rust._db.min_fov_deg < DB_MIN_FOV
    assert rust._db.max_fov_deg == pytest.approx(DB_MAX_FOV)


@pytest.fixture
def few_stars(rust):
    """A frame that solves, and 4 of its stars: too few without a hint."""
    rust.forget_last_solve()
    stars = _stars("pifinder_debug.png")
    solution = rust.solve_from_centroids(stars, SIZE, **GATE)
    yield stars, solution["matched_centroids"][:4], solution
    rust.forget_last_solve()


@pytest.mark.unit
def test_the_last_solve_solves_a_frame_with_few_stars(rust, few_stars):
    _, few, first = few_stars
    assert first["Hinted"] is False
    assert rust.solve_from_centroids(few, SIZE, **GATE)["RA"] is None
    solution = rust.solve_from_centroids(few, SIZE, use_hint=True, **GATE)
    assert solution["Hinted"] is True
    assert (
        _separation((solution["RA"], solution["Dec"]), (first["RA"], first["Dec"]))
        < 0.05
    )
    assert solution["Roll"] == pytest.approx(first["Roll"], abs=0.5)


@pytest.mark.unit
def test_a_solve_with_few_stars_keeps_the_lens(rust, few_stars):
    _, few, first = few_stars
    lens = {"fov_estimate": first["FOV"], "distortion": first["distortion"]}
    solution = rust.solve_from_centroids(
        few, SIZE, use_hint=True, fov_max_error=0.5, **lens
    )
    assert solution["Hinted"] is True
    assert solution["distortion"] == first["distortion"]
    assert solution["FOV"] == pytest.approx(first["FOV"], rel=0.005)


@pytest.mark.unit
def test_a_hint_from_another_place_does_no_harm(rust, few_stars):
    _, _, first = few_stars
    # The last solve is now another part of the sky.
    other = rust.solve_from_centroids(_stars("orion_bad.png"), SIZE, **GATE)
    assert other["RA"] is not None
    stars = _stars("pifinder_debug.png")
    solution = rust.solve_from_centroids(stars, SIZE, use_hint=True, **GATE)
    assert solution["Hinted"] is False
    assert (solution["RA"], solution["Dec"]) == pytest.approx(
        (first["RA"], first["Dec"])
    )


@pytest.mark.unit
def test_no_hint_from_a_frame_of_another_size(rust, few_stars):
    _, few, _ = few_stars
    solution = rust.solve_from_centroids(few, (512, 600), use_hint=True, **GATE)
    assert solution["RA"] is None


@pytest.mark.unit
def test_a_new_selection_forgets_the_last_solve(cedar, few_stars):
    stars, few, _ = few_stars
    selector = SolverSelector(cedar, "tetra3rs_hint")
    assert selector.solve(few, SIZE, **GATE)["RA"] is None
    assert selector.solve(stars, SIZE, **GATE)["Hinted"] is False
    assert selector.solve(few, SIZE, **GATE)["Hinted"] is True
    selector.select("tetra3rs_hint")
    assert selector.solve(few, SIZE, **GATE)["RA"] is None


@pytest.mark.unit
def test_plain_tetra3rs_uses_no_hint(cedar, few_stars):
    stars, few, _ = few_stars
    selector = SolverSelector(cedar, "tetra3rs")
    assert selector.solve(stars, SIZE, **GATE)["RA"] is not None
    assert selector.solve(few, SIZE, **GATE)["RA"] is None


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

    def test_a_second_try_without_stars_keeps_the_first(self):
        (solution, stars, *_), solved = _attempt("tetra3rs", {8: 1, 5: 0}, 6)
        assert (solution["RA"], len(stars), solved) == (None, 1, [1])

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
