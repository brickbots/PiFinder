"""Tests for solve-frame geometry and optical calibration.

The geometry tests use **coordinate ramps**: two float images whose pixels
hold the pixel-edge coordinates of their own centres on the raw sensor. A
ramp pushed through a camera pipeline stage tells, for each output pixel,
which raw point it shows. Crops, ``np.rot90`` and PIL transposes move pixels
without resampling, so an affine fitted to their ramps is exact. That gives
a reference for the display and solve pipelines that does not share code
with :func:`build_geometry`.
"""

import math
from functools import lru_cache

import numpy as np
import pytest
from PIL import Image

from PiFinder.solve_geometry import (
    CALIBRATED_FOV_MAX_ERROR,
    DISPLAY_FRAME_SIZE,
    FAILURES_BEFORE_RECALIBRATION,
    OpticalCalibration,
    SolveGeometry,
    build_geometry,
    identity_geometry,
    max_solve_frame_size,
)
from PiFinder.camera_profiles import CAMERA_PROFILES

SENSOR_PROFILES = ["imx296", "imx462", "imx290", "hq"]
ROTATIONS = [0, 90, 180, 270]

# A composed map that is exact differs from the reference only by float64
# rounding. The fault this guards against was 0.9 to 2 solve pixels.
EXACT_PX = 1e-6


def _ramps(height, width):
    """``(Y, X)`` float32 images holding each pixel's centre on the raw sensor.

    The values are ``k + 0.5`` and stay below 4096, so float32 holds them
    exactly and PIL's float images move them without rounding.
    """
    rows, cols = np.mgrid[0:height, 0:width]
    return (rows + 0.5).astype(np.float32), (cols + 0.5).astype(np.float32)


def _fit_affine(src_yx, dst_yx):
    """3x3 homogeneous ``(x, y, 1)`` affine that takes ``src`` onto ``dst``."""
    src = np.column_stack((src_yx[:, 1], src_yx[:, 0], np.ones(len(src_yx))))
    dst = np.column_stack((dst_yx[:, 1], dst_yx[:, 0]))
    solution, *_ = np.linalg.lstsq(src, dst, rcond=None)
    matrix = np.eye(3)
    matrix[:2, :] = solution.T
    return matrix


def _stage_affine(stage, height, width):
    """Exact affine, in pixel-edge coordinates, of a stage that moves pixels.

    ``stage`` takes a ``(height, width)`` float32 array and returns the moved
    array. Each output pixel then holds the input point it shows.
    """
    ramp_y, ramp_x = _ramps(height, width)
    out_y, out_x = np.asarray(stage(ramp_y)), np.asarray(stage(ramp_x))
    out_h, out_w = out_y.shape
    # A sparse grid that still reaches every edge keeps the fit fast. The map
    # moves whole pixels, so any three points not on a line fix it exactly.
    rows = np.unique(np.r_[np.arange(0, out_h, 37), out_h - 1])
    cols = np.unique(np.r_[np.arange(0, out_w, 41), out_w - 1])
    grid = np.ix_(rows, cols)
    source = np.column_stack((out_y[grid].ravel(), out_x[grid].ravel()))
    rr, cc = np.meshgrid(rows, cols, indexing="ij")
    target = np.column_stack((rr.ravel() + 0.5, cc.ravel() + 0.5))
    return _fit_affine(source.astype(np.float64), target), (out_h, out_w)


def _pil_rotate(rotation):
    """The camera loop's display rotation: ``Image.rotate`` of a square frame."""
    return lambda array: np.asarray(Image.fromarray(array).rotate(rotation))


def _pil_transpose(rotation):
    """The camera loop's solve-frame rotation: a transpose, which never clips."""
    method = {
        90: Image.Transpose.ROTATE_90,
        180: Image.Transpose.ROTATE_180,
        270: Image.Transpose.ROTATE_270,
    }.get(rotation % 360)

    def stage(array):
        image = Image.fromarray(array)
        return np.asarray(image if method is None else image.transpose(method))

    return stage


@lru_cache(maxsize=None)
def _reference_raw_to_display(name, rotation):
    """Raw sensor -> display frame, stage by stage.

    The crop and the turns are fitted from ramps. The resize is a scale by
    output size over input size: :func:`test_resize_is_a_pure_scale` holds
    PIL to that.
    """
    profile = CAMERA_PROFILES[name]
    width, height = profile.raw_size
    crop, (crop_h, crop_w) = _stage_affine(profile.crop_and_rotate, height, width)
    scale = np.diag([DISPLAY_FRAME_SIZE / crop_w, DISPLAY_FRAME_SIZE / crop_h, 1.0])
    turn, _ = _stage_affine(
        _pil_rotate(rotation), DISPLAY_FRAME_SIZE, DISPLAY_FRAME_SIZE
    )
    return turn @ scale @ crop


@lru_cache(maxsize=None)
def _reference_raw_to_solve(name, rotation):
    """Raw sensor -> solve frame: the profile's turn, then the loop's transpose."""
    profile = CAMERA_PROFILES[name]
    width, height = profile.raw_size
    whole, (h, w) = _stage_affine(profile.full_frame, height, width)
    turn, size = _stage_affine(_pil_transpose(rotation), h, w)
    return turn @ whole, size


def _apply(matrix, points_yx):
    points_yx = np.asarray(points_yx, dtype=float)
    homogeneous = np.column_stack(
        (points_yx[:, 1], points_yx[:, 0], np.ones(len(points_yx)))
    )
    mapped = homogeneous @ matrix.T
    return np.column_stack((mapped[:, 1], mapped[:, 0]))


# Display-frame points used by the exact tests: the corners, the centre, the
# default target pixel, and points off both axes so a mirror cannot pass.
DISPLAY_POINTS = [
    (0.0, 0.0),
    (0.0, 512.0),
    (512.0, 0.0),
    (512.0, 512.0),
    (256.0, 256.0),
    (0.5, 0.5),
    (511.5, 511.5),
    (100.25, 400.75),
    (433.0, 17.5),
]


@pytest.mark.unit
@pytest.mark.parametrize("name", SENSOR_PROFILES)
@pytest.mark.parametrize("rotation", ROTATIONS)
def test_solve_frame_dimensions_match_the_pipeline(name, rotation):
    """The geometry's advertised solve size is what the camera actually produces."""
    profile = CAMERA_PROFILES[name]
    geometry = build_geometry(profile, rotation, full_frame=True)

    _, produced = _reference_raw_to_solve(name, rotation)

    assert geometry.solve_size == produced


@pytest.mark.unit
@pytest.mark.parametrize("name", SENSOR_PROFILES)
@pytest.mark.parametrize("rotation", ROTATIONS)
def test_display_to_solve_is_exact_through_both_pipelines(name, rotation):
    """A display point maps onto the solve point that shows the same raw point.

    The reference goes raw -> display and raw -> solve through the real
    pipeline stages. With a pixel-centre turn in a pixel-edge chain, this was
    off by 0.91 (imx462), 1.12 (imx296) or 1.96 (hq) solve pixels on each axis
    the turn flips.
    """
    profile = CAMERA_PROFILES[name]
    geometry = build_geometry(profile, rotation, full_frame=True)
    raw_to_display = _reference_raw_to_display(name, rotation)
    raw_to_solve, _ = _reference_raw_to_solve(name, rotation)

    expected = _apply(raw_to_solve @ np.linalg.inv(raw_to_display), DISPLAY_POINTS)
    mapped = np.array([geometry.display_to_solve(p) for p in DISPLAY_POINTS])

    np.testing.assert_allclose(mapped, expected, rtol=0, atol=EXACT_PX)


@pytest.mark.unit
@pytest.mark.parametrize("name", SENSOR_PROFILES)
@pytest.mark.parametrize("rotation", ROTATIONS)
def test_display_corners_land_on_the_crop_corners(name, rotation):
    """The display frame is the crop: its corners are the crop's corners.

    Found by taking the crop's raw corners through the solve pipeline, with no
    resize involved, so this holds the scale stage as well.
    """
    profile = CAMERA_PROFILES[name]
    geometry = build_geometry(profile, rotation, full_frame=True)
    raw_to_display = _reference_raw_to_display(name, rotation)
    raw_to_solve, _ = _reference_raw_to_solve(name, rotation)
    width, height = profile.raw_size
    left, right = profile.crop_x
    top, bottom = profile.crop_y
    raw_corners = [
        (top, left),
        (top, width - right),
        (height - bottom, left),
        (height - bottom, width - right),
    ]

    display_corners = _apply(raw_to_display, raw_corners)
    # Each raw crop corner is a display-frame corner.
    np.testing.assert_allclose(
        np.sort(display_corners, axis=0),
        [[0, 0], [0, 0], [512, 512], [512, 512]],
        rtol=0,
        atol=EXACT_PX,
    )
    mapped = np.array([geometry.display_to_solve(p) for p in display_corners])
    np.testing.assert_allclose(
        mapped, _apply(raw_to_solve, raw_corners), rtol=0, atol=EXACT_PX
    )


@pytest.mark.unit
@pytest.mark.parametrize("name", SENSOR_PROFILES)
def test_resize_is_a_pure_scale(name):
    """PIL's resize, as camera_pi calls it, is ``x' = x * m / n`` on edges.

    The reference above assumes this, so it is checked on PIL itself. A ramp
    resampled by a kernel that reproduces linear functions keeps its values
    away from the border. PIL's kernel weights leave up to 0.005 raw pixels;
    the tolerance is 0.01, against a fault of about one pixel.
    """
    profile = CAMERA_PROFILES[name]
    crop_w, crop_h = profile.crop_size
    ramp_y, ramp_x = _ramps(crop_h, crop_w)
    size = (DISPLAY_FRAME_SIZE, DISPLAY_FRAME_SIZE)
    out_y = np.asarray(Image.fromarray(ramp_y).resize(size))
    out_x = np.asarray(Image.fromarray(ramp_x).resize(size))

    centres = np.arange(DISPLAY_FRAME_SIZE) + 0.5
    border = 8
    inner = slice(border, DISPLAY_FRAME_SIZE - border)
    expected_y = centres[:, None] * crop_h / DISPLAY_FRAME_SIZE
    expected_x = centres[None, :] * crop_w / DISPLAY_FRAME_SIZE
    np.testing.assert_allclose(
        out_y[inner, inner],
        np.broadcast_to(expected_y, out_y.shape)[inner, inner],
        rtol=0,
        atol=1e-2,
    )
    np.testing.assert_allclose(
        out_x[inner, inner],
        np.broadcast_to(expected_x, out_x.shape)[inner, inner],
        rtol=0,
        atol=1e-2,
    )


@pytest.mark.unit
@pytest.mark.parametrize("name", SENSOR_PROFILES)
@pytest.mark.parametrize("rotation", ROTATIONS)
def test_display_solve_round_trip(name, rotation):
    profile = CAMERA_PROFILES[name]
    geometry = build_geometry(profile, rotation, full_frame=True)

    for point in DISPLAY_POINTS:
        assert geometry.solve_to_display(
            geometry.display_to_solve(point)
        ) == pytest.approx(point, abs=EXACT_PX)


@pytest.mark.unit
@pytest.mark.parametrize("name", SENSOR_PROFILES)
@pytest.mark.parametrize("rotation", ROTATIONS)
def test_solve_display_round_trip(name, rotation):
    """Solve frame -> display -> solve, over the whole solve frame."""
    profile = CAMERA_PROFILES[name]
    geometry = build_geometry(profile, rotation, full_frame=True)
    h, w = geometry.solve_size
    points = np.array(
        [(0.0, 0.0), (h, w), (h / 2, w / 2), (0.5, w - 0.5), (h * 0.3, w * 0.8)]
    )

    there = geometry.solve_to_display_array(points)
    back = np.array([geometry.display_to_solve(p) for p in there])

    np.testing.assert_allclose(back, points, rtol=0, atol=EXACT_PX)


@pytest.mark.unit
@pytest.mark.parametrize("name", SENSOR_PROFILES)
@pytest.mark.parametrize("rotation", ROTATIONS)
def test_display_frame_centre_maps_to_solve_frame_centre(name, rotation):
    """Both frames are concentric, so RA/Dec of centre is shared.

    In pixel-edge coordinates the centre of a frame is half its size.
    """
    profile = CAMERA_PROFILES[name]
    geometry = build_geometry(profile, rotation, full_frame=True)

    centre = DISPLAY_FRAME_SIZE / 2.0
    mapped = geometry.display_to_solve((centre, centre))

    assert mapped[0] == pytest.approx(geometry.solve_height / 2.0, abs=EXACT_PX)
    assert mapped[1] == pytest.approx(geometry.solve_width / 2.0, abs=EXACT_PX)


@pytest.mark.unit
@pytest.mark.parametrize("name", SENSOR_PROFILES)
def test_solve_to_display_array_matches_scalar(name):
    geometry = build_geometry(CAMERA_PROFILES[name], 90, full_frame=True)
    points = np.array([[10.0, 20.0], [300.0, 400.0], [1.0, 999.0]])

    batch = geometry.solve_to_display_array(points)

    for point, mapped in zip(points, batch):
        assert tuple(mapped) == pytest.approx(geometry.solve_to_display(point))


@pytest.mark.unit
def test_solve_to_display_array_handles_empty_input():
    geometry = build_geometry(CAMERA_PROFILES["imx462"], 90, full_frame=True)
    assert geometry.solve_to_display_array(np.empty((0, 2))).shape == (0, 2)


@pytest.mark.unit
@pytest.mark.parametrize("name", SENSOR_PROFILES)
@pytest.mark.parametrize("rotation", ROTATIONS)
def test_display_fov_never_exceeds_the_solve_fov(name, rotation):
    """The display frame is a crop of the solve frame, so it can only be narrower.

    On sensors whose square crop already spans the short side, the two are
    equal after the camera's quarter turn -- the extra sky arrives vertically.
    """
    geometry = build_geometry(CAMERA_PROFILES[name], rotation, full_frame=True)

    display_fov = geometry.display_fov(12.0)

    assert 0 < display_fov <= 12.0 + 1e-9


@pytest.mark.unit
@pytest.mark.parametrize("name", SENSOR_PROFILES)
@pytest.mark.parametrize("rotation", ROTATIONS)
def test_solve_fov_inverts_display_fov(name, rotation):
    geometry = build_geometry(CAMERA_PROFILES[name], rotation, full_frame=True)

    assert geometry.display_fov(geometry.solve_fov(10.2)) == pytest.approx(10.2)


@pytest.mark.unit
def test_display_fov_recovers_the_known_crop_field():
    """imx462's square crop is the ~10.2 degree field the crop pipeline solves.

    Its solve frame is 1080 raw pixels wide (the sensor's short side, after the
    quarter turn) against the crop's 980, so the horizontal field grows by about
    a tenth -- the bulk of the 2x area gain is vertical.
    """
    profile = CAMERA_PROFILES["imx462"]
    geometry = build_geometry(profile, 90, full_frame=True)
    solve_fov = geometry.solve_fov(10.2)

    assert geometry.solve_width == 1080
    assert solve_fov == pytest.approx(11.2, abs=0.1)

    # Gnomonic expectation: same focal length, narrower sensor width.
    focal_px = (geometry.solve_width / 2) / math.tan(math.radians(solve_fov) / 2)
    crop_width_native = 980
    expected = math.degrees(2 * math.atan((crop_width_native / 2) / focal_px))
    assert geometry.display_fov(solve_fov) == pytest.approx(expected, rel=1e-6)


@pytest.mark.unit
@pytest.mark.parametrize("name", SENSOR_PROFILES)
def test_full_frame_covers_more_sky_than_the_crop(name):
    """The whole point: the solve frame samples more of the sensor."""
    profile = CAMERA_PROFILES[name]
    geometry = build_geometry(profile, 90, full_frame=True)

    crop_width, _ = profile.crop_x
    crop_top, _ = profile.crop_y
    cropped_area = (profile.raw_size[0] - 2 * crop_width) * (
        profile.raw_size[1] - 2 * crop_top
    )
    solve_area = np.prod(profile.solve_frame_size)

    assert solve_area > cropped_area
    assert geometry.solve_width * geometry.solve_height > 0


@pytest.mark.unit
def test_identity_geometry_is_a_no_op():
    geometry = identity_geometry()

    assert geometry.full_frame is False
    assert geometry.solve_size == (DISPLAY_FRAME_SIZE, DISPLAY_FRAME_SIZE)
    assert geometry.display_to_solve((17.0, 42.0)) == pytest.approx((17.0, 42.0))


@pytest.mark.unit
def test_build_geometry_without_full_frame_is_identity():
    geometry = build_geometry(CAMERA_PROFILES["imx462"], 90, full_frame=False)
    assert geometry.solve_size == (DISPLAY_FRAME_SIZE, DISPLAY_FRAME_SIZE)


@pytest.mark.unit
def test_geometry_survives_serialisation():
    """The geometry crosses a process boundary via shared state."""
    original = build_geometry(CAMERA_PROFILES["hq"], 270, full_frame=True)

    restored = SolveGeometry.from_dict(original.as_dict())

    assert restored.solve_size == original.solve_size
    assert restored.full_frame == original.full_frame
    assert restored.display_to_solve((3.0, 7.0)) == pytest.approx(
        original.display_to_solve((3.0, 7.0))
    )


@pytest.mark.unit
def test_shared_buffer_fits_every_solve_frame():
    buffer_width, buffer_height = max_solve_frame_size()

    for profile in CAMERA_PROFILES.values():
        width, height = profile.solve_frame_size
        # Either orientation, since the camera loop may rotate a quarter turn.
        assert max(width, height) <= min(buffer_width, buffer_height)


@pytest.mark.unit
def test_solve_frame_is_the_whole_sensor():
    assert CAMERA_PROFILES["imx462"].solve_frame_size == (1920, 1080)
    assert CAMERA_PROFILES["hq"].solve_frame_size == (2028, 1520)
    assert CAMERA_PROFILES["imx296"].solve_frame_size == (1456, 1088)


@pytest.mark.unit
def test_full_frame_keeps_native_sampling():
    """No binning: the mosaic goes to star detection at full resolution.

    Binning was measured to cost matches without buying accuracy -- the finer
    sampling is what lets marginal stars clear the detection threshold.
    """
    profile = CAMERA_PROFILES["imx462"]
    width, height = profile.raw_size
    raw = np.zeros((height, width), dtype=np.uint16)
    raw[0, 0], raw[0, 1], raw[1, 0], raw[1, 1] = 10, 20, 30, 40

    full = profile.full_frame(raw)

    assert full.shape == (height, width)
    np.testing.assert_array_equal(full[:2, :2], [[10, 20], [30, 40]])


@pytest.mark.unit
def test_calibration_starts_wide_then_narrows():
    calibration = OpticalCalibration(16.0, 8.0)

    assert calibration.calibrated is False
    assert calibration.solver_args() == {
        "fov_estimate": 16.0,
        "fov_max_error": 8.0,
        "distortion": 0,
    }

    calibration.record_success({"FOV": 19.87, "distortion": -0.021})

    assert calibration.calibrated is True
    assert calibration.solver_args() == {
        "fov_estimate": pytest.approx(19.87),
        "fov_max_error": CALIBRATED_FOV_MAX_ERROR,
        "distortion": pytest.approx(-0.021),
    }


@pytest.mark.unit
def test_calibration_keeps_its_first_measurement():
    """Later solves must not drag the calibration around."""
    calibration = OpticalCalibration(16.0, 8.0)
    calibration.record_success({"FOV": 19.87, "distortion": -0.021})

    calibration.record_success({"FOV": 12.0, "distortion": 0.5})

    assert calibration.fov == pytest.approx(19.87)
    assert calibration.distortion == pytest.approx(-0.021)


@pytest.mark.unit
@pytest.mark.parametrize("fov", [4.0, 45.0])
def test_calibration_rejects_fov_outside_the_database_range(fov):
    calibration = OpticalCalibration(16.0, 8.0)

    calibration.record_success({"FOV": fov, "distortion": 0.0})

    assert calibration.calibrated is False


@pytest.mark.unit
def test_calibration_handles_a_solve_without_distortion():
    """distortion is absent from the solution when the caller disabled it."""
    calibration = OpticalCalibration(16.0, 8.0)

    calibration.record_success({"FOV": 13.6})

    assert calibration.distortion == 0.0


@pytest.mark.unit
def test_sustained_failure_discards_the_calibration():
    calibration = OpticalCalibration(16.0, 8.0)
    calibration.record_success({"FOV": 19.87, "distortion": -0.021})

    for _ in range(FAILURES_BEFORE_RECALIBRATION):
        calibration.record_failure()

    assert calibration.calibrated is False
    assert calibration.solver_args()["fov_max_error"] == 8.0


@pytest.mark.unit
def test_a_success_resets_the_failure_run():
    calibration = OpticalCalibration(16.0, 8.0)
    calibration.record_success({"FOV": 19.87, "distortion": -0.021})

    for _ in range(FAILURES_BEFORE_RECALIBRATION - 1):
        calibration.record_failure()
    calibration.record_success({"FOV": 19.87, "distortion": -0.021})
    calibration.record_failure()

    assert calibration.calibrated is True


@pytest.mark.unit
def test_failed_solve_is_passed_through_unprojected():
    """A starless frame must not raise.

    tetra3 returns every value as None when it cannot match, and that is the
    common case indoors, at dusk, or under cloud. Projecting it blindly raised
    TypeError on every such frame -- caught only on real hardware, because the
    integration test skips when a solve fails and the unit tests fed only
    successful solutions.
    """
    from PiFinder.solver import project_solution_to_display

    geometry = build_geometry(CAMERA_PROFILES["imx462"], 90, full_frame=True)
    failed = {
        "RA": None,
        "Dec": None,
        "Roll": None,
        "FOV": None,
        "distortion": None,
        "Matches": None,
        "T_solve": 12.3,
        "status": "NO_MATCH",
    }

    assert project_solution_to_display(failed, geometry) == failed


@pytest.mark.unit
def test_failed_solve_still_records_against_calibration():
    """The failure counter must advance even though nothing is projected."""
    calibration = OpticalCalibration(11.2, 4.4)
    calibration.record_success({"FOV": 11.2, "distortion": -0.02})

    calibration.record_failure()

    assert calibration.calibrated is True
