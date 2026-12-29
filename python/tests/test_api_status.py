"""/api/status reads each shared state value on its own.

A read that fails gives null for that field and an entry in the ``error``
map. The other fields stay. A healthy read has no ``error`` key.
"""

import datetime

import pytest
from flask import Flask

from PiFinder.api_extensions import register_api_routes
from PiFinder.state import SQM, Location
from PiFinder.types.positioning import PointingEstimate

UTC = datetime.datetime(2026, 12, 9, 21, 30, tzinfo=datetime.timezone.utc)


class _FakeSharedState:
    def __init__(self, broken=()):
        self.broken = set(broken)

    def _value(self, name, value):
        if name in self.broken:
            raise BrokenPipeError(f"{name} pipe closed")
        return value

    def power_state(self):
        return self._value("power_state", 1)

    def solve_state(self):
        return self._value("solve_state", True)

    def camera_type(self):
        return self._value("camera_type", "imx296")

    def location(self):
        return self._value("location", Location(lat=51.0, lon=3.7, lock=True))

    def solution(self):
        return self._value("solution", PointingEstimate())

    def datetime(self):
        return self._value("datetime", UTC)

    def local_datetime(self):
        return self._value("datetime.local", UTC)

    def imu(self):
        return self._value("imu", None)

    def sqm(self):
        return self._value("sqm", SQM())


class _FakeServer:
    def __init__(self, shared_state):
        self.shared_state = shared_state


def _status(shared_state):
    app = Flask(__name__)
    register_api_routes(app, _FakeServer(shared_state), require_auth=False)
    return app.test_client().get("/api/status")


@pytest.mark.unit
def test_healthy_status_has_no_error_key():
    resp = _status(_FakeSharedState())

    assert resp.status_code == 200
    data = resp.get_json()
    assert "error" not in data
    assert set(data) == {
        "power_state",
        "solve_state",
        "camera_type",
        "location",
        "solution",
        "datetime",
        "imu",
        "sqm",
        "software_version",
    }
    assert data["camera_type"] == "imx296"
    assert data["location"]["lat"] == 51.0
    assert data["datetime"]["utc"] == UTC.isoformat()
    assert data["imu"] is None


@pytest.mark.unit
def test_broken_reads_give_partial_data_and_an_error_map():
    resp = _status(_FakeSharedState(broken={"location", "solution", "sqm"}))

    assert resp.status_code == 200
    data = resp.get_json()
    assert data["location"] is None
    assert data["solution"] is None
    assert data["sqm"] is None
    assert data["camera_type"] == "imx296"
    assert data["datetime"]["utc"] == UTC.isoformat()
    assert data["error"] == {
        "location": "location pipe closed",
        "solution": "solution pipe closed",
        "sqm": "sqm pipe closed",
    }


@pytest.mark.unit
def test_broken_datetime_skips_local_time():
    data = _status(_FakeSharedState(broken={"datetime"})).get_json()

    assert data["datetime"] == {"utc": None, "local": None}
    assert list(data["error"]) == ["datetime"]


@pytest.mark.unit
def test_broken_local_time_keeps_utc():
    data = _status(_FakeSharedState(broken={"datetime.local"})).get_json()

    assert data["datetime"] == {"utc": UTC.isoformat(), "local": None}
    assert list(data["error"]) == ["datetime.local"]
