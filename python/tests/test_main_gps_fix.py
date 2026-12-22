"""A GPS fix in the main loop (PiFinder.main.apply_gps_fix): which location
the fix updates, and the lock that sends it to the shared state.

The fake shared state gives a copy of its location on each call, as the
manager proxy does.
"""

import copy
import datetime
from unittest.mock import Mock

import pytest

from PiFinder import main as main_module
from PiFinder.state import Location

pytestmark = pytest.mark.unit


class FakeSharedState:
    def __init__(self) -> None:
        self.stored = Location()
        self.calls: list = []
        self.now = None

    def location(self):
        return copy.copy(self.stored)

    def set_location(self, location):
        self.calls.append(("set_location", copy.copy(location)))
        self.stored = copy.copy(location)

    def datetime(self):
        return self.now


def fix(lat=50.0, lon=4.0, err=10.0, **extra):
    content = {
        "lat": lat,
        "lon": lon,
        "altitude": 12.0,
        "source": "GPS",
        "error_in_m": err,
    }
    content.update(extra)
    return content


@pytest.fixture
def sky(monkeypatch):
    sky = Mock()
    monkeypatch.setattr(main_module, "sf_utils", sky)
    return sky


def test_a_lock_goes_to_the_shared_state_and_skyfield(sky):
    shared_state = FakeSharedState()
    shared_state.now = datetime.datetime(
        2026, 1, 2, 21, 30, 15, tzinfo=datetime.timezone.utc
    )
    console = Mock()
    location = main_module.apply_gps_fix(
        fix(lock=True), Location(), shared_state, console
    )
    assert location.source == "GPS"
    assert shared_state.stored.last_gps_lock == "21:30:15"
    console.write.assert_called_once_with("GPS: Location 50.0 4.0 12.0 10.0")
    sky.set_location.assert_called_once_with(50.0, 4.0, 12.0)


# (-30, 30) is in South Africa: lat + lon is 0 there.
@pytest.mark.parametrize("lat, lon", [(50.0, 4.0), (-30.0, 30.0), (0.0, 12.0)])
def test_a_fix_with_a_position_takes_the_location_of_the_shared_state(sky, lat, lon):
    shared_state = FakeSharedState()
    shared_state.stored.source = "WEB"
    own = Location()
    location = main_module.apply_gps_fix(
        fix(lat=lat, lon=lon, lock=True), own, shared_state, Mock()
    )
    assert location is not own
    assert location.source == "WEB"
    assert shared_state.calls == []
    sky.set_location.assert_not_called()


def test_a_fix_at_zero_zero_keeps_the_own_location(sky):
    own = Location()
    location = main_module.apply_gps_fix(
        fix(lat=0.0, lon=0.0, err=3.0), own, FakeSharedState(), Mock()
    )
    assert location is own
    assert own.source == "GPS"
    assert own.error_in_m == 3.0
