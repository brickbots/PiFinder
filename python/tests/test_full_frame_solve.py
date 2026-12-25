"""End-to-end check that a full-frame solve agrees with the square-crop solve.

The first tests take a real 512x512 test frame that the square-crop pipeline
solves, embed it into a larger canvas standing in for the full sensor, and
solve that instead. The pointing must come out the same, and the solver's
coordinate projection must put the matched stars back where the square-crop
solve found them.

The later tests render a synthetic sky through the real camera pipelines at
every quarter turn, and optionally use real full-sensor frames. They check
the target pixel, where a wrong map shows as a fixed offset.
"""

import os
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from PiFinder import utils
from PiFinder.camera_interface import rotate_solve_frame
from PiFinder.camera_pi import CameraPI
from PiFinder.optics import OpticalTrainResolver
from PiFinder.solve_geometry import (
    DISPLAY_FRAME_SIZE,
    OpticalCalibration,
    SolveGeometry,
    build_geometry,
    identity_geometry,
)
from PiFinder.solver import project_solution_to_display
from PiFinder.sqm import get_camera_profile

tetra3 = pytest.importorskip("tetra3")

TEST_IMAGE = utils.pifinder_dir / "test_images" / "pifinder_debug_02.png"
# Resolve the database next to whichever tetra3 actually got imported, rather
# than assuming the submodule layout.
DATABASE = Path(tetra3.__file__).parent / "data" / "default_database.npz"

# Dimensions of the stand-in "full sensor". Deliberately not square and not a
# multiple of the display frame, so a mapping that only works for tidy numbers
# fails here.
SOLVE_WIDTH = 723
SOLVE_HEIGHT = 941


def _embedding_geometry():
    """Geometry for a display frame sitting centred in a larger solve frame.

    The offsets floor to whole pixels to match where the canvas paste below
    actually lands; the real pipelines are concentric to sub-pixel precision.
    """
    offset_x = float((SOLVE_WIDTH - DISPLAY_FRAME_SIZE) // 2)
    offset_y = float((SOLVE_HEIGHT - DISPLAY_FRAME_SIZE) // 2)
    return SolveGeometry(
        solve_width=SOLVE_WIDTH,
        solve_height=SOLVE_HEIGHT,
        display_to_solve_matrix=np.array(
            [[1.0, 0.0, offset_x], [0.0, 1.0, offset_y], [0.0, 0.0, 1.0]]
        ),
        full_frame=True,
    )


@pytest.fixture(scope="module")
def solver_db():
    if not DATABASE.exists():
        pytest.skip("tetra3 database not available (submodule not initialised)")
    return tetra3.Tetra3(str(DATABASE))


@pytest.fixture(scope="module")
def display_image():
    if not TEST_IMAGE.exists():
        pytest.skip(f"missing test image {TEST_IMAGE}")
    return np.asarray(Image.open(TEST_IMAGE).convert("L"), dtype=np.uint8)


def _solve(db, image, size, **kwargs):
    centroids = tetra3.get_centroids_from_image(image)
    return centroids, db.solve_from_centroids(
        centroids,
        size,
        match_max_error=0.005,
        return_matches=True,
        solve_timeout=10000,
        **kwargs,
    )


@pytest.fixture(scope="module")
def crop_solve(solver_db, display_image):
    _, solution = _solve(
        solver_db,
        display_image,
        (DISPLAY_FRAME_SIZE, DISPLAY_FRAME_SIZE),
        fov_estimate=12.0,
        fov_max_error=4.0,
    )
    if solution.get("RA") is None:
        pytest.skip(f"reference image did not solve: {solution.get('status')}")
    return solution


@pytest.fixture(scope="module")
def full_frame_solve(solver_db, display_image, crop_solve):
    geometry = _embedding_geometry()
    canvas = np.zeros((SOLVE_HEIGHT, SOLVE_WIDTH), dtype=np.uint8)
    top = (SOLVE_HEIGHT - DISPLAY_FRAME_SIZE) // 2
    left = (SOLVE_WIDTH - DISPLAY_FRAME_SIZE) // 2
    canvas[top : top + DISPLAY_FRAME_SIZE, left : left + DISPLAY_FRAME_SIZE] = (
        display_image
    )

    estimate = geometry.solve_fov(crop_solve["FOV"])
    _, solution = _solve(
        solver_db,
        canvas,
        geometry.solve_size,
        fov_estimate=estimate,
        fov_max_error=1.0,
        distortion=0,
    )
    if solution.get("RA") is None:
        pytest.skip(f"full-frame image did not solve: {solution.get('status')}")
    return geometry, solution


@pytest.mark.integration
def test_full_frame_solve_points_where_the_crop_solve_points(
    crop_solve, full_frame_solve
):
    """Both frames are concentric, so they share a centre on the sky."""
    _, solution = full_frame_solve

    assert solution["RA"] == pytest.approx(crop_solve["RA"], abs=0.05)
    assert solution["Dec"] == pytest.approx(crop_solve["Dec"], abs=0.05)
    assert solution["Roll"] == pytest.approx(crop_solve["Roll"], abs=0.5)


@pytest.mark.integration
def test_projected_fov_matches_the_crop_solve(crop_solve, full_frame_solve):
    """display_fov() must undo the widening, or SQM's plate scale goes wrong."""
    geometry, solution = full_frame_solve

    projected = project_solution_to_display(solution, geometry)

    assert solution["FOV"] > crop_solve["FOV"]
    assert projected["FOV"] == pytest.approx(crop_solve["FOV"], rel=0.02)


@pytest.mark.integration
def test_projected_centroids_land_inside_the_display_frame(full_frame_solve):
    geometry, solution = full_frame_solve

    projected = project_solution_to_display(solution, geometry)
    centroids = np.array(projected["matched_centroids"])

    assert len(centroids) > 0
    assert (centroids >= 0).all()
    assert (centroids < DISPLAY_FRAME_SIZE).all()


@pytest.mark.integration
def test_projected_centroids_sit_on_the_same_stars(crop_solve, full_frame_solve):
    """Projected stars must land on the stars the crop solve matched.

    Not every one of them will: the full-frame solve matches strictly more
    stars, and the ones the crop solve missed have no counterpart to compare
    against. What the mapping owes us is that the stars in common coincide to
    well under a pixel, and that most of them are in common at all.
    """
    geometry, solution = full_frame_solve

    projected = project_solution_to_display(solution, geometry)
    projected_centroids = np.array(projected["matched_centroids"])
    crop_centroids = np.array(crop_solve["matched_centroids"])

    distances = np.array(
        [
            np.min(np.linalg.norm(crop_centroids - centroid, axis=1))
            for centroid in projected_centroids
        ]
    )
    coincident = distances < 1.0

    assert coincident.mean() > 0.5, "too few stars shared with the crop solve"
    assert np.median(distances[coincident]) < 0.5


@pytest.mark.integration
def test_target_pixel_round_trips_through_the_solve(solver_db, crop_solve):
    """A display-frame target must come back as the same sky coordinate."""
    geometry = _embedding_geometry()
    target_display = (200.0, 320.0)

    mapped = geometry.display_to_solve(target_display)

    assert geometry.solve_to_display(mapped) == pytest.approx(target_display)
    assert 0 <= mapped[0] < SOLVE_HEIGHT
    assert 0 <= mapped[1] < SOLVE_WIDTH


# --- Synthetic sky through the real camera pipelines -----------------------
#
# The tests above embed the 512 test frame in a blank canvas: no scale, no
# turn, and so no test of the composed map. The tests below render catalogue
# stars onto a raw sensor frame, run that frame through CameraPI's display and
# solve paths and the camera loop's rotations, and solve both. The display
# pixel that the target pixel shows must come out at the same place on the
# sky either way.

# Orion: a field rich enough to solve on the crop at every rotation.
SKY_RA_DEG = 83.8
SKY_DEC_DEG = -5.4
SKY_ROLL_DEG = 17.0
# Off-centre on both axes, so a bias on either axis shows.
TARGET_PIXEL = (180.0, 330.0)
# One display pixel is about 72 arcsec on the imx462 crop. The fault this
# guards against moved the target by half a display pixel; a correct map
# leaves only the centroid noise of the two solves.
MAX_TARGET_ERROR_DISPLAY_PX = 0.2

SYNTHETIC_CAMERAS = {
    # camera type: (lens focal length in mm, star amplitude in raw ADU)
    "imx462": (16.0, 3000.0),
    "imx296": (16.0, 700.0),
}


class _FakeRequest:
    """A picamera2 request that returns a prepared raw frame."""

    def __init__(self, raw):
        self._raw = raw

    def make_array(self, name):
        # picamera2 returns the 16-bit raw as a uint8 byte array.
        return np.ascontiguousarray(self._raw).view(np.uint8)

    def get_metadata(self):
        return {"ExposureTime": 100000, "AnalogueGain": 1.0}

    def release(self):
        pass


def _pi_camera(camera_type):
    """A CameraPI without picamera2, fed by :class:`_FakeRequest`."""
    cam = object.__new__(CameraPI)
    cam.camera = SimpleNamespace(capture_request=lambda: cam._request)
    cam.camera_type = camera_type
    cam.profile = get_camera_profile(camera_type)
    cam.exposure_time = 100000
    cam.gain = 0
    cam._radiometer_sequence = 0
    cam._raw_full = None
    cam._frame_optical_black = None
    return cam


def _camera_frames(cam, raw, rotation):
    """Display and solve frames of one raw frame, as the camera loop makes them."""
    cam._request = _FakeRequest(raw)
    display, solve = cam.capture_pair()
    display = display.convert("L").rotate(rotation)
    solve = rotate_solve_frame(solve.convert("L"), rotation)
    return np.asarray(display, dtype=np.uint8), np.asarray(solve, dtype=np.uint8)


def _render_sky(db, profile, focal_mm, amplitude):
    """A raw frame of the catalogue sky, with a pinhole lens and no distortion.

    tetra3's camera frame: boresight ``i``, ``j`` to the left and ``k`` up,
    with centroid ``x = W/2 - f j/i`` and ``y = H/2 - f k/i`` in pixel-edge
    coordinates.
    """
    width, height = profile.raw_size
    focal_px = focal_mm * 1000.0 / profile.pixel_pitch_um
    ra, dec, roll = np.radians([SKY_RA_DEG, SKY_DEC_DEG, SKY_ROLL_DEG])
    boresight = np.array(
        [np.cos(dec) * np.cos(ra), np.cos(dec) * np.sin(ra), np.sin(dec)]
    )
    up = np.array([0.0, 0.0, 1.0]) - np.sin(dec) * boresight
    up /= np.linalg.norm(up)
    left = np.cross(up, boresight)
    j_axis = np.cos(roll) * left + np.sin(roll) * up
    k_axis = -np.sin(roll) * left + np.cos(roll) * up

    vectors = db.star_table[:, 2:5]
    magnitudes = db.star_table[:, 5]
    depth = vectors @ boresight
    front = depth > 0.9
    x = width / 2 - focal_px * (vectors[front] @ j_axis) / depth[front]
    y = height / 2 - focal_px * (vectors[front] @ k_axis) / depth[front]
    mags = magnitudes[front]
    margin = 6
    on_sensor = (
        (x > margin) & (x < width - margin) & (y > margin) & (y < height - margin)
    )

    rng = np.random.default_rng(7)
    background = profile.bias_offset + 300.0 / max(profile.digital_gain, 1.0)
    image = rng.normal(background, 4.0, (height, width))
    sigma = 1.3
    for sx, sy, mag in zip(x[on_sensor], y[on_sensor], mags[on_sensor]):
        flux = amplitude * 10 ** (-0.4 * (mag - 4.0))
        r0, r1 = int(sy) - 5, int(sy) + 6
        c0, c1 = int(sx) - 5, int(sx) + 6
        rows, cols = np.mgrid[r0:r1, c0:c1]
        image[r0:r1, c0:c1] += flux * np.exp(
            -((rows + 0.5 - sy) ** 2 + (cols + 0.5 - sx) ** 2) / (2 * sigma**2)
        )
    full_scale = 2**profile.bit_depth - 1
    return np.clip(image, 0, full_scale).astype(np.uint16)


def _solve_frame(db, image, geometry, calibration, **kwargs):
    centroids = tetra3.get_centroids_from_image(image)
    return db.solve_from_centroids(
        centroids,
        geometry.solve_size,
        match_max_error=0.005,
        return_matches=True,
        solve_timeout=5000,
        **calibration.solver_args(),
        **kwargs,
    )


def _target_offset_display_px(db, cam, raw, rotation, train):
    """Crop vs full frame at the target pixel, in display pixels ``(dy, dx)``.

    The crop solve gives the sky position of the target pixel. The full-frame
    solve is asked where that sky position is, and the answer is projected
    onto the display frame. A correct map returns the target pixel.
    """
    crop_geometry = identity_geometry()
    full_geometry = build_geometry(cam.profile, rotation, full_frame=True)
    display, solve = _camera_frames(cam, raw, rotation)

    crop = _solve_frame(
        db,
        display,
        crop_geometry,
        OpticalCalibration.for_train(crop_geometry, train),
        target_pixel=TARGET_PIXEL,
    )
    if crop.get("RA") is None:
        return None
    full = _solve_frame(
        db,
        solve,
        full_geometry,
        OpticalCalibration.for_train(full_geometry, train),
        target_pixel=full_geometry.display_to_solve(TARGET_PIXEL),
        target_sky_coord=[[crop["RA_target"], crop["Dec_target"]]],
    )
    assert full.get("RA") is not None, "full frame failed where the crop solved"
    projected = project_solution_to_display(full, full_geometry)
    assert projected["y_target"] is not None
    return (
        projected["y_target"] - TARGET_PIXEL[0],
        projected["x_target"] - TARGET_PIXEL[1],
    )


@pytest.mark.integration
@pytest.mark.parametrize("camera_type", sorted(SYNTHETIC_CAMERAS))
@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_full_frame_and_crop_agree_at_the_target_pixel(
    solver_db, camera_type, rotation
):
    focal_mm, amplitude = SYNTHETIC_CAMERAS[camera_type]
    cam = _pi_camera(camera_type)
    train = OpticalTrainResolver().resolve(camera_type, f"{focal_mm:.0f}mm")
    raw = _render_sky(solver_db, cam.profile, focal_mm, amplitude)

    offset = _target_offset_display_px(solver_db, cam, raw, rotation, train)

    assert offset is not None, "the crop did not solve the synthetic sky"
    assert abs(offset[0]) < MAX_TARGET_ERROR_DISPLAY_PX
    assert abs(offset[1]) < MAX_TARGET_ERROR_DISPLAY_PX


# --- Real full-sensor frames, when available ----------------------------------
#
# Set PIFINDER_RAWFULL_DIR to a folder of full-sensor raw TIFFs, as written by
# an exposure sweep (img_*_rawfull*.tiff) or /api/camera/rawfull. The frames
# are too large to keep in the repository. Optional settings:
# PIFINDER_RAWFULL_CAMERA (imx462), PIFINDER_RAWFULL_LENS (16mm),
# PIFINDER_RAWFULL_ROTATION (90) and PIFINDER_RAWFULL_LIMIT (40).

RAWFULL_DIR = os.environ.get("PIFINDER_RAWFULL_DIR")


@pytest.mark.integration
@pytest.mark.skipif(not RAWFULL_DIR, reason="PIFINDER_RAWFULL_DIR is not set")
def test_real_frames_show_no_target_pixel_bias(solver_db):
    """On real sky the two solves differ by noise, not by a fixed offset.

    Lens distortion and centroid noise move single frames apart. A wrong map
    moves them all the same way, so the median offset per axis shows it.
    """
    camera_type = os.environ.get("PIFINDER_RAWFULL_CAMERA", "imx462")
    lens = os.environ.get("PIFINDER_RAWFULL_LENS", "16mm")
    rotation = int(os.environ.get("PIFINDER_RAWFULL_ROTATION", "90"))
    limit = int(os.environ.get("PIFINDER_RAWFULL_LIMIT", "40"))
    paths = sorted(Path(RAWFULL_DIR).rglob("*rawfull*.tif*"))[:limit]
    if not paths:
        pytest.skip(f"no *rawfull*.tif* files under {RAWFULL_DIR}")
    cam = _pi_camera(camera_type)
    train = OpticalTrainResolver().resolve(camera_type, lens)

    offsets = []
    for path in paths:
        raw = np.asarray(Image.open(path))
        if cam.profile.is_full_sensor(raw):
            offset = _target_offset_display_px(solver_db, cam, raw, rotation, train)
            if offset is not None:
                offsets.append(offset)
    if len(offsets) < 5:
        pytest.skip(f"only {len(offsets)} frames solved on the crop")

    median_dy, median_dx = np.median(np.array(offsets), axis=0)
    print(
        f"{len(offsets)} frames: median target offset dy {median_dy:+.3f}, "
        f"dx {median_dx:+.3f} display px"
    )
    assert abs(median_dy) < 0.15
    assert abs(median_dx) < 0.15
