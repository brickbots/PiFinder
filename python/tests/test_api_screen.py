"""/image and /api/screen serve the PiFinder screen through one helper.

/api/screen takes ``scale=N`` (1..8) and enlarges each screen pixel to an
N x N block. The blank frame before the first screen has the display size.
"""

import io

import numpy as np
import pytest
from flask import Flask
from PIL import Image

from PiFinder import server as server_module
from PiFinder.api_extensions import register_api_routes, screen_png


def _screen(size=(128, 128)):
    """A screen with a different value in each pixel, so a test sees any
    change to the pixel grid."""
    w, h = size
    rng = np.random.default_rng(0)
    return Image.fromarray(rng.integers(0, 256, (h, w, 3), dtype=np.uint8), "RGB")


class _FakeSharedState:
    def __init__(self, screen=None, error=None):
        self._screen = screen
        self._error = error

    def screen(self):
        if self._error is not None:
            raise self._error
        return self._screen


class _FakeServer:
    def __init__(self, shared_state, display_resolution=(128, 128)):
        self.shared_state = shared_state
        self.display_resolution = display_resolution


def _api_client(server):
    app = Flask(__name__)
    register_api_routes(app, server, require_auth=False)
    return app.test_client()


def _png(data):
    return Image.open(io.BytesIO(data))


@pytest.mark.unit
@pytest.mark.parametrize(
    "scale,expected",
    [("1", 128), ("4", 512), ("8", 1024), ("0", 128), ("-3", 128), ("99", 1024)],
)
def test_scale_sets_the_size_and_clamps(scale, expected):
    client = _api_client(_FakeServer(_FakeSharedState(_screen())))

    resp = client.get(f"/api/screen?scale={scale}")

    assert resp.status_code == 200
    assert resp.content_type == "image/png"
    assert _png(resp.data).size == (expected, expected)


@pytest.mark.unit
def test_bad_scale_gives_the_plain_screen():
    client = _api_client(_FakeServer(_FakeSharedState(_screen())))

    resp = client.get("/api/screen?scale=big")

    assert _png(resp.data).size == (128, 128)


@pytest.mark.unit
def test_scale_keeps_each_pixel():
    screen = _screen((176, 176))
    client = _api_client(_FakeServer(_FakeSharedState(screen), (176, 176)))

    big = np.asarray(_png(client.get("/api/screen?scale=3").data).convert("RGB"))

    small = np.asarray(screen)
    assert big.shape == (528, 528, 3)
    np.testing.assert_array_equal(big[::3, ::3], small)
    np.testing.assert_array_equal(big[2::3, 1::3], small)


@pytest.mark.unit
def test_scale_1_is_the_same_bytes_as_no_scale():
    state = _FakeSharedState(_screen())
    client = _api_client(_FakeServer(state))

    plain = client.get("/api/screen").data

    assert client.get("/api/screen?scale=1").data == plain
    assert plain == screen_png(state)


@pytest.mark.unit
def test_image_and_api_screen_give_the_same_png(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    state = _FakeSharedState(_screen((320, 240)))
    server = server_module.Server(shared_state=state, display_resolution=(320, 240))
    client = server.app.test_client()

    image = client.get("/image")
    api = client.get("/api/screen")

    assert image.status_code == 200
    assert image.mimetype == "image/png"
    assert image.data == api.data == screen_png(state)


@pytest.mark.unit
@pytest.mark.parametrize("size", [(128, 128), (176, 176), (320, 240)])
def test_blank_frame_follows_the_display(size):
    client = _api_client(_FakeServer(_FakeSharedState(None), size))

    img = _png(client.get("/api/screen").data)

    assert img.size == size
    assert img.convert("L").getextrema() == (0, 0)


@pytest.mark.unit
def test_image_blank_frame_follows_the_display(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    state = _FakeSharedState(error=BrokenPipeError())
    server = server_module.Server(shared_state=state, display_resolution=(176, 176))

    resp = server.app.test_client().get("/image")

    assert resp.status_code == 200
    assert _png(resp.data).size == (176, 176)
