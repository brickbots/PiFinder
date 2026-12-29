"""/api/camera/rawfull: one uncropped sensor frame, on request.

The API and the camera process meet in shared state. Each request gets an
id. The camera tags its answer with the id it saw, so a request never gets a
frame stored before it. These tests use the real SharedStateObj and a thread
in place of the camera loop.
"""

import io
import threading

import numpy as np
import pytest
from flask import Flask
from PIL import Image

from PiFinder import api_extensions
from PiFinder.api_extensions import register_api_routes
from PiFinder.camera_debug import CameraDebug
from PiFinder.camera_interface import CameraInterface
from PiFinder.state import SharedStateObj

FRAME = np.array(
    [[0, 1, 255, 256], [4095, 2048, 300, 65535], [12, 1023, 4000, 7]],
    dtype=np.uint16,
)


class _FakeServer:
    def __init__(self, shared_state):
        self.shared_state = shared_state


class _FullFrameCamera(CameraInterface):
    """A camera whose last capture is a fixed full-sensor frame."""

    def __init__(self, frame):
        self.frame = frame

    def raw_full_frame(self):
        return self.frame


class _CameraLoop:
    """Serves full-frame requests like the camera loop, on a thread."""

    def __init__(self, camera, shared_state, captured=True):
        self.camera = camera
        self.shared_state = shared_state
        self.captured = captured
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        while not self.stop.wait(0.01):
            self.camera._serve_raw_full(self.shared_state, captured=self.captured)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join()


@pytest.fixture
def fast_poll(monkeypatch):
    monkeypatch.setattr(api_extensions, "RAW_FULL_POLL_S", 0.01)
    monkeypatch.setattr(api_extensions, "RAW_FULL_TIMEOUT_S", 2.0)


def _client(shared_state):
    app = Flask(__name__)
    app.secret_key = "test"
    register_api_routes(app, _FakeServer(shared_state), require_auth=False)
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["authenticated"] = True
    return client


@pytest.mark.unit
def test_request_gets_the_frame_tagged_with_its_id(fast_poll):
    state = SharedStateObj()
    with _CameraLoop(_FullFrameCamera(FRAME), state):
        resp = _client(state).get("/api/camera/rawfull")

    assert resp.status_code == 200
    assert resp.content_type == "image/png"
    img = Image.open(io.BytesIO(resp.data))
    assert img.mode == "I;16"
    np.testing.assert_array_equal(np.asarray(img), FRAME)


@pytest.mark.unit
def test_served_frame_does_not_stay_in_shared_state(fast_poll):
    state = SharedStateObj()
    with _CameraLoop(_FullFrameCamera(FRAME), state):
        assert _client(state).get("/api/camera/rawfull").status_code == 200

    assert state.cam_raw_full_pending() == 0
    assert state.take_cam_raw_full(1) == (True, None)


@pytest.mark.unit
def test_frame_stored_before_the_request_is_not_returned():
    state = SharedStateObj()
    old_id = state.request_cam_raw_full()
    state.set_cam_raw_full(old_id, FRAME)

    new_id = state.request_cam_raw_full()

    assert state.take_cam_raw_full(new_id) == (False, None)
    assert state.cam_raw_full_pending() == new_id
    fresh = FRAME + 1
    state.set_cam_raw_full(new_id, fresh)
    answered, frame = state.take_cam_raw_full(new_id)
    assert answered
    np.testing.assert_array_equal(frame, fresh)


@pytest.mark.unit
def test_answer_for_an_older_request_is_ignored():
    state = SharedStateObj()
    old_id = state.request_cam_raw_full()
    new_id = state.request_cam_raw_full()
    state.set_cam_raw_full(new_id, FRAME)

    state.set_cam_raw_full(old_id, FRAME + 1)

    answered, frame = state.take_cam_raw_full(new_id)
    assert answered
    np.testing.assert_array_equal(frame, FRAME)


@pytest.mark.unit
def test_no_request_means_the_camera_stores_nothing():
    state = SharedStateObj()
    _FullFrameCamera(FRAME)._serve_raw_full(state, captured=True)

    assert state.cam_raw_full_pending() == 0
    assert state.take_cam_raw_full(1) == (False, None)


@pytest.mark.unit
def test_timeout_gives_504_and_drops_a_late_answer(monkeypatch):
    monkeypatch.setattr(api_extensions, "RAW_FULL_POLL_S", 0.01)
    monkeypatch.setattr(api_extensions, "RAW_FULL_TIMEOUT_S", 0.05)
    state = SharedStateObj()

    resp = _client(state).get("/api/camera/rawfull")

    assert resp.status_code == 504
    assert "Timed out" in resp.get_json()["note"]
    # The camera answers after the API gave up: nothing is stored.
    assert state.cam_raw_full_pending() == 0
    state.set_cam_raw_full(1, FRAME)
    assert state.take_cam_raw_full(1) == (True, None)


@pytest.mark.unit
def test_debug_camera_gives_503_with_a_note(fast_poll):
    state = SharedStateObj()
    with _CameraLoop(CameraDebug(exposure_time=10000), state):
        resp = _client(state).get("/api/camera/rawfull")

    assert resp.status_code == 503
    assert "no full-sensor frame" in resp.get_json()["note"]


@pytest.mark.unit
def test_test_mode_gives_503(fast_poll):
    state = SharedStateObj()
    with _CameraLoop(_FullFrameCamera(FRAME), state, captured=False):
        resp = _client(state).get("/api/camera/rawfull")

    assert resp.status_code == 503
