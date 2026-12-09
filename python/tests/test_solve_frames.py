"""The solver's choice of frame, mapping and calibration for each exposure.

The camera says per frame whether it wrote a full solve frame. Test Mode,
the option and a camera with no sensor profile can change that from one
frame to the next. The solver must follow without mixing up the two
frames' calibrations, and what it hands on must be on the display frame.
"""

from types import SimpleNamespace

import numpy as np
import pytest

from PiFinder.camera_profiles import CAMERA_PROFILES
from PiFinder.optics import OpticalTrainResolver
from PiFinder.solve_geometry import (
    DISPLAY_FRAME_SIZE,
    build_geometry,
    identity_geometry,
)
from PiFinder.solver import (
    SolveFrames,
    centroids_on_display,
    project_solution_to_display,
)

FULL = build_geometry(CAMERA_PROFILES["imx462"], 90, full_frame=True)
TRAIN = OpticalTrainResolver().resolve("imx462", "16mm")
OTHER_TRAIN = OpticalTrainResolver().resolve("imx462", "12mm")


def _state(published):
    return SimpleNamespace(solve_geometry=lambda: published)


@pytest.mark.unit
class TestSolveFrames:
    def test_a_full_frame_uses_the_published_mapping(self):
        frames = SolveFrames()

        geometry, _ = frames.select(
            _state(FULL.as_dict()), {"solve_full_frame": True}, TRAIN, True
        )

        assert geometry.full_frame
        assert geometry.solve_size == FULL.solve_size

    @pytest.mark.parametrize("metadata", [{}, {"solve_full_frame": False}])
    def test_other_frames_use_the_display_frame(self, metadata):
        frames = SolveFrames()

        geometry, _ = frames.select(_state(FULL.as_dict()), metadata, TRAIN, True)

        assert not geometry.full_frame
        assert geometry.solve_size == (DISPLAY_FRAME_SIZE, DISPLAY_FRAME_SIZE)

    def test_a_full_frame_with_no_published_mapping_falls_back(self):
        frames = SolveFrames()

        geometry, _ = frames.select(
            _state(None), {"solve_full_frame": True}, TRAIN, True
        )

        assert not geometry.full_frame

    def test_each_frame_keeps_its_own_calibration(self):
        """Test Mode on and off must not lose the full frame's calibration."""
        frames = SolveFrames()
        state = _state(FULL.as_dict())
        full = {"solve_full_frame": True}
        display = {"solve_full_frame": False}

        _, full_cal = frames.select(state, full, TRAIN, True)
        full_cal.record_success({"FOV": 11.2, "distortion": -0.02})
        _, display_cal = frames.select(state, display, TRAIN, False)
        _, again = frames.select(state, full, TRAIN, True)

        assert display_cal is not full_cal
        assert not display_cal.calibrated
        assert again is full_cal and again.calibrated

    def test_the_display_calibration_follows_whether_the_train_is_known(self):
        """Test Mode frames are not this device's sky: no FOV gate."""
        frames = SolveFrames()
        state = _state(FULL.as_dict())

        _, known = frames.select(state, {}, TRAIN, True)
        _, unknown = frames.select(state, {}, TRAIN, False)

        assert known.gated
        assert not unknown.gated

    def test_a_lens_change_discards_the_calibrations(self):
        frames = SolveFrames()
        state = _state(FULL.as_dict())
        full = {"solve_full_frame": True}

        _, before = frames.select(state, full, TRAIN, True)
        before.record_success({"FOV": 11.2, "distortion": -0.02})
        _, after = frames.select(state, full, OTHER_TRAIN, True)

        assert after is not before
        assert not after.calibrated

    def test_a_new_published_mapping_gets_a_new_calibration(self):
        frames = SolveFrames()
        full = {"solve_full_frame": True}
        other = build_geometry(CAMERA_PROFILES["imx462"], 270, full_frame=True)

        _, before = frames.select(_state(FULL.as_dict()), full, TRAIN, True)
        geometry, after = frames.select(_state(other.as_dict()), full, TRAIN, True)

        assert after is not before
        assert geometry.display_to_solve((10.0, 20.0)) == pytest.approx(
            other.display_to_solve((10.0, 20.0))
        )


@pytest.mark.unit
class TestProjection:
    def _solution(self, centroids):
        n = len(centroids)
        return {
            "RA": 10.0,
            "Dec": 20.0,
            "Roll": 0.0,
            "FOV": 11.2,
            "matched_centroids": centroids,
            "matched_stars": [[float(i), float(i), 5.0] for i in range(n)],
            "matched_catID": [1000 + i for i in range(n)],
        }

    def test_catalogue_ids_follow_the_stars_that_stay(self):
        """SQM reads each star's colour by index from matched_catID.

        A star outside the crop is dropped from the centroids and the stars;
        its ID must go too, or every later star gets the wrong colour.
        """
        inside = list(FULL.display_to_solve((100.0, 100.0)))
        outside = [5.0, 5.0]  # a solve-frame corner, far outside the crop
        also_inside = list(FULL.display_to_solve((400.0, 300.0)))
        solution = self._solution([inside, outside, also_inside])

        projected = project_solution_to_display(solution, FULL)

        assert projected["matched_catID"] == [1000, 1002]
        assert [s[0] for s in projected["matched_stars"]] == [0.0, 2.0]
        np.testing.assert_allclose(
            projected["matched_centroids"], [[100.0, 100.0], [400.0, 300.0]]
        )

    def test_centroids_on_display_maps_and_drops(self):
        centroids = [
            list(FULL.display_to_solve((256.0, 256.0))),
            [3.0, 3.0],
            list(FULL.display_to_solve((0.5, 511.5))),
        ]

        mapped = centroids_on_display(centroids, FULL)

        np.testing.assert_allclose(mapped, [[256.0, 256.0], [0.5, 511.5]])

    def test_centroids_on_display_leaves_display_solves_alone(self):
        centroids = [[1.0, 2.0], [600.0, 3.0]]

        assert centroids_on_display(centroids, identity_geometry()) == centroids
