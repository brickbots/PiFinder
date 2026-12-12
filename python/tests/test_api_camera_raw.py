"""/api/camera/raw must return the sensor values, not noise.

The camera stores the 10/12-bit sensor frame in uint16. The endpoint
opened it with Image.fromarray(arr, mode="L"), which reads the 16-bit
buffer as 8-bit bytes. The PNG then showed noise.
"""

import io

import numpy as np
import pytest
from flask import Flask
from PIL import Image

from PiFinder.api_extensions import register_api_routes


class _FakeSharedState:
    def __init__(self, frame):
        self.frame = frame

    def cam_raw(self):
        return self.frame


class _FakeServer:
    def __init__(self, frame):
        self.shared_state = _FakeSharedState(frame)


def _get_raw_png(frame):
    app = Flask(__name__)
    app.secret_key = "test"
    register_api_routes(app, _FakeServer(frame), require_auth=False)
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["authenticated"] = True
    resp = client.get("/api/camera/raw")
    assert resp.status_code == 200
    assert resp.content_type == "image/png"
    return Image.open(io.BytesIO(resp.data))


@pytest.mark.unit
def test_camera_raw_keeps_16bit_values():
    frame = np.array(
        [[0, 1, 255, 256], [4095, 2048, 300, 65535], [12, 1023, 4000, 7]],
        dtype=np.uint16,
    )

    img = _get_raw_png(frame)

    np.testing.assert_array_equal(np.asarray(img), frame)
    assert img.mode == "I;16"


@pytest.mark.unit
def test_camera_raw_keeps_8bit_values():
    frame = np.array([[0, 17, 128], [200, 254, 255]], dtype=np.uint8)

    img = _get_raw_png(frame)

    np.testing.assert_array_equal(np.asarray(img.convert("L")), frame)
