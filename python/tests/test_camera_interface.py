#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
Unit tests for CameraInterface._capture_with_timeout - the hot-path capture
guard that keeps a wedged V4L2 capture from freezing the camera process
without ever overlapping two captures on a non-thread-safe camera.
"""

import queue
import threading
from typing import Callable, List, Optional

import numpy as np
import pytest
from PIL import Image

from PiFinder import utils
from PiFinder.camera_interface import CameraInterface, rotate_solve_frame
from PiFinder.camera_profiles import CAMERA_PROFILES
from PiFinder.solve_geometry import SolveGeometry, max_solve_frame_size
from PiFinder.state import SharedStateObj


class _ScriptedCamera(CameraInterface):
    """A CameraInterface whose capture() behaviour the test drives.

    capture() optionally blocks on ``gate`` (simulating a wedged driver) and
    counts how many times it was actually entered, so tests can assert that the
    guard never launches an overlapping capture.
    """

    def __init__(self):
        self.capture_calls = 0
        self.gate = threading.Event()  # capture() waits on this when blocking
        self.blocking = False
        self.raise_exc: Optional[Exception] = None

    def capture(self) -> Image.Image:
        self.capture_calls += 1
        if self.raise_exc is not None:
            raise self.raise_exc
        if self.blocking:
            # Simulate a hung capture. The safety timeout means a misbehaving
            # test can never wedge pytest itself.
            self.gate.wait(timeout=5)
        return Image.new("L", (512, 512), 1)


@pytest.mark.unit
class TestCaptureWithTimeout:
    """Tests for the hot-path capture timeout + overlap guard."""

    def test_returns_image_when_capture_completes(self):
        """A capture that returns in time is passed straight through."""
        cam = _ScriptedCamera()
        image = cam._capture_with_timeout(timeout=1)
        assert isinstance(image, Image.Image)
        assert cam.capture_calls == 1
        # Handle is cleared so the next frame starts fresh.
        assert cam._capture_thread is None

    def test_propagates_capture_exception(self):
        """A real capture error surfaces in the caller's thread, not swallowed."""
        cam = _ScriptedCamera()
        cam.raise_exc = ValueError("sensor boom")
        with pytest.raises(ValueError, match="sensor boom"):
            cam._capture_with_timeout(timeout=1)
        # The worker finished (it raised), so nothing is left tracked.
        assert cam._capture_thread is None

    def test_returns_none_on_timeout(self):
        """A wedged capture times out to None (caller uses a blank frame)."""
        cam = _ScriptedCamera()
        cam.blocking = True
        try:
            assert cam._capture_with_timeout(timeout=0.25) is None
            # The stuck capture is kept tracked and still running.
            assert cam._capture_thread is not None
            assert cam._capture_thread.is_alive()
        finally:
            cam.gate.set()
            if cam._capture_thread is not None:
                cam._capture_thread.join(timeout=5)

    def test_guard_prevents_overlapping_capture(self):
        """While one capture is wedged, a second call must not start another.

        This is the core fix: piling concurrent capture_request() calls onto a
        non-thread-safe camera is worse than the freeze the timeout avoids.
        """
        cam = _ScriptedCamera()
        cam.blocking = True
        try:
            # First frame wedges and times out.
            assert cam._capture_with_timeout(timeout=0.25) is None
            wedged_thread = cam._capture_thread
            assert wedged_thread is not None and wedged_thread.is_alive()
            assert cam.capture_calls == 1

            # Second frame, still wedged: returns None immediately WITHOUT
            # entering capture() again (no overlap) and without spawning a
            # new thread.
            assert cam._capture_with_timeout(timeout=0.25) is None
            assert cam.capture_calls == 1
            assert cam._capture_thread is wedged_thread
        finally:
            cam.gate.set()
            if cam._capture_thread is not None:
                cam._capture_thread.join(timeout=5)

    def test_recovers_after_stuck_capture_clears(self):
        """Once the wedged capture returns, normal captures resume."""
        cam = _ScriptedCamera()
        cam.blocking = True
        # Wedge, time out, then let the stuck capture finish.
        assert cam._capture_with_timeout(timeout=0.25) is None
        wedged_thread = cam._capture_thread
        cam.gate.set()
        assert wedged_thread is not None
        wedged_thread.join(timeout=5)

        # gate is now set, so a fresh capture returns immediately. The guard
        # sees the old thread is no longer alive and starts a new capture.
        image = cam._capture_with_timeout(timeout=1)
        assert isinstance(image, Image.Image)
        assert cam.capture_calls == 2
        assert cam._capture_thread is not wedged_thread
        assert cam._capture_thread is None


class _StopLoop(BaseException):
    """Stops get_image_loop. The loop catches Exception, not BaseException."""


class _FrameSteps:
    """A command queue that runs one step after each frame of the camera loop.

    The loop reads the queue once per frame when no command waits. Each read
    runs the next step and reports an empty queue. When no steps remain, the
    read stops the loop.
    """

    def __init__(self, steps: List[Callable[[], None]]):
        self._steps = list(steps)

    def get(self, block=True, timeout=None):
        if not self._steps:
            raise _StopLoop
        self._steps.pop(0)()
        raise queue.Empty


class _NoOptionsConfig:
    """A config with no options set."""

    def get_option(self, option, default=None):
        return default

    def set_option(self, option, value):
        pass


@pytest.mark.unit
class TestTestModeFollowsSharedState:
    """The camera loop republishes the optical train when Test Mode changes.

    Test Mode is a shared-state value (shared_state.test_mode()). The UI
    process sets it, and the camera loop reads it on each frame. The test
    image is about 10.2 deg wide. On an imx296 no lens gives a FOV gate that
    includes 10.2 deg, so the train must be unknown while Test Mode is on
    (issue #712).
    """

    def _run_loop(self, state, steps):
        cam = _ScriptedCamera()
        cam._camera_started = True
        cam.exposure_time = 400000
        cam.gain = 20
        camera_image = Image.new("L", (512, 512))
        solve_image = Image.new("L", (512, 512))
        with pytest.raises(_StopLoop):
            cam.get_image_loop(
                state,
                camera_image,
                solve_image,
                _FrameSteps(steps),
                queue.Queue(),
                _NoOptionsConfig(),
            )

    def test_test_mode_on_at_start_makes_the_train_unknown(self):
        state = SharedStateObj()
        state.set_test_mode(True)
        seen: List[bool] = []

        self._run_loop(state, [lambda: seen.append(state.optical_train_known())])

        assert seen == [False]

    def test_train_follows_test_mode_toggles(self):
        state = SharedStateObj()
        seen: List[bool] = []

        def record_then_set_test_mode(on):
            def step():
                seen.append(state.optical_train_known())
                state.set_test_mode(on)

            return step

        self._run_loop(
            state,
            [
                record_then_set_test_mode(True),
                record_then_set_test_mode(False),
                lambda: seen.append(state.optical_train_known()),
            ],
        )

        assert seen == [True, False, True]


@pytest.mark.unit
class TestOpticalTrainKnown:
    """Which cameras are entitled to a derived FOV gate.

    The default direction is the whole point: a camera has to opt *out*, so a
    new hardware backend inherits the gate rather than silently losing it and
    the mis-solve protection with it. See the third-rung amendment to
    docs/adr/0029-fov-gate-width-follows-lens-confidence.md.
    """

    def test_a_camera_pointed_at_the_sky_defaults_to_known(self):
        assert _ScriptedCamera().optical_train_known() is True

    def test_the_debug_camera_declares_its_train_unknown(self):
        """It replays a recording, so config's lens describes absent glass.

        This is what keeps `--camera debug` solving on a config that states a
        lens -- hq x 16mm gates [14.55, 19.69] and hq x 12mm [17.37, 23.49],
        against frames that are 10.2 deg.
        """
        from PiFinder.camera_debug import CameraDebug

        assert CameraDebug(exposure_time=400000).optical_train_known() is False

    def test_the_debug_camera_still_declares_the_sensor_it_recorded_on(self):
        # Unknown is about the *pairing*, not the sensor: SQM's profile lookup
        # and the Lens menu still need a plausible half to resolve from.
        from PiFinder.camera_debug import CameraDebug

        assert CameraDebug(exposure_time=400000).get_cam_type() == "Debug hq"

    def test_shared_state_assumes_known_before_any_camera_reports(self):
        """The boot window every run passes through must keep its gate.

        The camera process publishes this after the solver is already
        looping, so a False default would drop the FOV gate on real hardware
        for the first few frames of every boot.
        """
        from PiFinder.state import SharedStateObj

        assert SharedStateObj().optical_train_known() is True


@pytest.mark.unit
class TestTestModeOpticalTrain:
    """Test Mode makes the optical train unknown while it is on (issue #712).

    Test Mode replaces live frames with the bundled test image, which is about
    10.2 deg wide. On an imx296 no lens gives a FOV gate that includes 10.2
    deg, so with the live train still published Test Mode could never solve.
    """

    def _state(self):
        from PiFinder.state import SharedStateObj

        return SharedStateObj()

    def test_test_mode_on_makes_a_live_camera_train_unknown(self):
        cam = _ScriptedCamera()
        state = self._state()

        cam._set_test_mode(state, True)

        assert state.optical_train_known() is False

    def test_test_mode_off_restores_a_live_camera_train(self):
        cam = _ScriptedCamera()
        state = self._state()

        cam._set_test_mode(state, True)
        cam._set_test_mode(state, False)

        assert state.optical_train_known() is True

    def test_test_mode_off_keeps_the_debug_camera_train_unknown(self):
        """Turning Test Mode off goes back to the camera's own answer."""
        from PiFinder.camera_debug import CameraDebug

        cam = CameraDebug(exposure_time=400000)
        state = self._state()

        cam._set_test_mode(state, True)
        assert state.optical_train_known() is False
        cam._set_test_mode(state, False)
        assert state.optical_train_known() is False

    def test_test_mode_is_off_until_toggled(self):
        cam = _ScriptedCamera()
        state = self._state()

        assert cam._publish_optical_train_known(state) is True
        assert state.optical_train_known() is True


class _PairCamera(_ScriptedCamera):
    """A camera with a sensor profile, so the loop can solve the full frame.

    The display frame is uniform grey 1. The solve frame is the whole imx462
    sensor with a known gradient, so a test can see which frame went where.
    """

    def __init__(self):
        super().__init__()
        self.profile = CAMERA_PROFILES["imx462"]
        width, height = self.profile.raw_size
        ramp = (np.arange(width * height) % 251).astype(np.uint8)
        self.solve_frame = Image.fromarray(ramp.reshape(height, width))
        self.pair_calls = 0

    def capture_pair(self):
        self.pair_calls += 1
        return self.capture(), self.solve_frame


class _FrameScript:
    """Like _FrameSteps, but a step may return a camera command to send.

    After a command the loop reads the queue again in the same frame, which
    runs the next step at once.
    """

    def __init__(self, steps):
        self._steps = list(steps)

    def get(self, block=True, timeout=None):
        if not self._steps:
            raise _StopLoop
        command = self._steps.pop(0)()
        if command:
            return command
        raise queue.Empty


class _OptionsConfig(_NoOptionsConfig):
    def __init__(self, **options):
        self._options = options

    def get_option(self, option, default=None):
        return self._options.get(option, default)


@pytest.mark.unit
class TestSolveFramePublishing:
    """Which frame the camera loop gives the solver, frame by frame.

    A full solve frame goes to solve_image only when the frame used the
    full-frame mapping, and the metadata says so. Test Mode frames are the
    512x512 test image with no sensor frame behind them, so they must go
    through camera_image as a display frame. Before this, Test Mode with
    full frame on published a blank full-size frame and never solved.
    """

    def _run(self, state, steps, cam=None, **options):
        cam = cam or _PairCamera()
        cam._camera_started = True
        cam.exposure_time = 400000
        cam.gain = 20
        camera_image = Image.new("L", (512, 512))
        solve_image = Image.new("L", max_solve_frame_size(), 7)
        options.setdefault("screen_direction", "right")
        with pytest.raises(_StopLoop):
            cam.get_image_loop(
                state,
                camera_image,
                solve_image,
                _FrameScript(steps),
                queue.Queue(),
                _OptionsConfig(**options),
            )
        return cam, camera_image, solve_image

    @staticmethod
    def _frame_kind(state):
        return state.last_image_metadata()["solve_full_frame"]

    def test_a_live_frame_with_a_profile_is_solved_full_frame(self):
        state = SharedStateObj()
        seen = []

        cam, _, solve_image = self._run(
            state, [lambda: seen.append(self._frame_kind(state))]
        )

        assert seen == [True]
        geometry = SolveGeometry.from_dict(state.solve_geometry())
        assert geometry.full_frame
        # screen_direction "right" turns the frame 90 deg CCW.
        expected = rotate_solve_frame(cam.solve_frame, 90)
        assert geometry.solve_size == (expected.height, expected.width)
        published = solve_image.crop((0, 0, expected.width, expected.height))
        assert np.array_equal(np.asarray(published), np.asarray(expected))

    def test_test_mode_frames_are_display_frames(self):
        state = SharedStateObj()
        seen = []

        def record_then_set_test_mode(on):
            def step():
                seen.append(self._frame_kind(state))
                state.set_test_mode(on)

            return step

        cam, _, _ = self._run(
            state,
            [
                record_then_set_test_mode(True),
                record_then_set_test_mode(False),
                lambda: seen.append(self._frame_kind(state)),
            ],
        )

        assert seen == [True, False, True]
        # Four frames ran (the loop stops on the read after the last step);
        # the Test Mode frame did not read the sensor.
        assert cam.pair_calls == 3

    def test_test_mode_frame_shows_the_test_image(self):
        state = SharedStateObj()
        state.set_test_mode(True)
        test_image = Image.open(
            utils.pifinder_dir / "test_images" / "pifinder_debug_02.png"
        ).convert("L")

        _, camera_image, solve_image = self._run(state, [lambda: None])

        assert state.last_image_metadata()["solve_full_frame"] is False
        assert np.array_equal(np.asarray(camera_image), np.asarray(test_image))
        # The solve buffer is untouched: the solver reads camera_image.
        assert np.all(np.asarray(solve_image) == 7)

    def test_the_option_turns_full_frame_off_at_start(self):
        state = SharedStateObj()
        seen = []

        cam, _, _ = self._run(
            state,
            [lambda: seen.append(self._frame_kind(state))],
            solver_full_frame=False,
        )

        assert seen == [False]
        assert state.solve_geometry() is None
        assert cam.pair_calls == 0

    def test_the_option_switches_at_run_time(self):
        state = SharedStateObj()
        seen = []

        def record():
            seen.append(self._frame_kind(state))

        self._run(
            state,
            [
                record,
                lambda: "solver_full_frame:off",
                lambda: None,
                record,
                lambda: "solver_full_frame:on",
                lambda: None,
                record,
            ],
        )

        assert seen == [True, False, True]

    def test_a_camera_without_a_profile_solves_the_display_frame(self):
        state = SharedStateObj()
        seen = []

        self._run(
            state,
            [lambda: seen.append(self._frame_kind(state))],
            cam=_ScriptedCamera(),
        )

        assert seen == [False]
        assert state.solve_geometry() is None

    @pytest.mark.parametrize("camera_rotation", [45, 30])
    def test_a_rotation_off_the_quarter_turns_solves_the_display_frame(
        self, camera_rotation
    ):
        state = SharedStateObj()
        seen = []

        self._run(
            state,
            [lambda: seen.append(self._frame_kind(state))],
            camera_rotation=camera_rotation,
        )

        assert seen == [False]

    @pytest.mark.parametrize(
        "command, full_frame, full_saved",
        [
            ("save_full_image", True, True),
            ("save_full_image", False, False),
            ("save_image", True, False),
        ],
    )
    def test_the_saved_image_is_the_frame_that_was_asked_for(
        self, tmp_path, command, full_frame, full_saved
    ):
        """A full save without a full solve frame gives the display frame."""
        path = tmp_path / "img_1.000.png"
        camera = _PairCamera()

        _, camera_image, _ = self._run(
            SharedStateObj(),
            [lambda: f"{command}:{path}"],
            cam=camera,
            solver_full_frame=full_frame,
        )

        saved = np.asarray(Image.open(path))
        want = (
            rotate_solve_frame(camera.solve_frame, 90) if full_saved else camera_image
        )
        assert np.array_equal(saved, np.asarray(want))


class _Commands:
    """A command queue with fixed commands. It stops the loop at the end."""

    def __init__(self, commands: List[str]):
        self._commands = list(commands)

    def get(self, block=True, timeout=None):
        if not self._commands:
            raise _StopLoop
        return self._commands.pop(0)


class _NativeCamera(_ScriptedCamera):
    """A camera with a driver auto-exposure that records its settings."""

    def __init__(self):
        super().__init__()
        self._camera_started = True
        self.exposure_time = 400000
        self.gain = 20
        self.settings: List[tuple] = []

    def set_native_ae(self, enabled: bool) -> bool:
        self.settings.append(("native", enabled))
        return True

    def set_camera_config(self, exposure_time, gain):
        self.settings.append((exposure_time, gain))
        return exposure_time, gain


@pytest.mark.unit
class TestLeaveNativeExposure:
    """Start > Align (Day) uses the exposure of the camera driver."""

    def _after(self, commands):
        cam = _NativeCamera()
        with pytest.raises(_StopLoop):
            cam.get_image_loop(
                SharedStateObj(),
                Image.new("L", (512, 512)),
                Image.new("L", max_solve_frame_size()),
                _Commands(commands),
                queue.Queue(),
                _NoOptionsConfig(),
            )
        return cam

    def test_auto_takes_the_exposure_back_from_the_driver_at_once(self):
        cam = self._after(["set_exp:native", "set_exp:auto"])

        assert cam.settings == [("native", True), (400000, 20)]
        assert cam.exposure_mode() == "pid"

    def test_auto_without_native_keeps_the_exposure(self):
        assert self._after(["set_exp:auto"]).settings == []

    @pytest.mark.parametrize(
        "commands, mode",
        [
            (["set_exp:native"], "native"),
            (["set_exp:native", "set_exp:300000"], "manual"),
            (["set_exp:auto", "set_ae_mode:snr"], "snr"),
        ],
    )
    def test_exposure_mode(self, commands, mode):
        assert self._after(commands).exposure_mode() == mode
