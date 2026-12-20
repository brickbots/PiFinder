"""The GPS queue in the main loop (PiFinder.app.handlers.gps): the rule for
a fix that replaces the location, the resets, the lock, the time and the
once-a-second pushes of the satellites and the comms. drain_gps_queue has
its tests in test_gps_drain.

The fake shared state gives a copy of its location on each call, as the
manager proxy does.
"""

import copy
import datetime
import queue
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from PiFinder.app.handlers import gps as gps_module
from PiFinder.app.handlers.gps import GpsHandler, apply_test_mode_gps, fix_may_replace
from PiFinder.state import Location

pytestmark = pytest.mark.unit

UTC = datetime.timezone.utc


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

    def set_datetime(self, dt, force=False):
        self.calls.append(("set_datetime", dt, force))

    def reset_datetime(self):
        self.calls.append(("reset_datetime",))

    def set_sats(self, sats):
        self.calls.append(("set_sats", sats))

    def set_gps_comms(self, value):
        self.calls.append(("set_gps_comms", value))


class FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def monotonic(self) -> float:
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
def rig(monkeypatch):
    clock = FakeClock()
    monkeypatch.setattr(gps_module, "time", clock)
    sky = Mock()
    monkeypatch.setattr(gps_module, "sf_utils", sky)
    shared_state = FakeSharedState()
    console = Mock()
    messages: queue.Queue = queue.Queue()
    location = Location()
    handler = GpsHandler(messages, shared_state, console, location)
    return SimpleNamespace(
        handler=handler,
        messages=messages,
        shared_state=shared_state,
        console=console,
        sky=sky,
        clock=clock,
        location=location,
    )


def send(rig, *messages):
    for message in messages:
        rig.messages.put(message)
    rig.handler.tick()


def at(source="GPS", err=0.0):
    location = Location()
    location.source = source
    location.error_in_m = err
    return location


@pytest.mark.parametrize(
    "location, new_err, allowed",
    [
        (at("WEB"), 1, False),
        (at("CONFIG:Home"), 1, False),
        (at("MANUAL"), 1, False),
        (at("replay"), 1, False),
        (at("None"), 1, True),
        (at("GPS", err=0), 50, True),
        (at("GPS", err=20), 10, True),
        (at("GPS", err=20), 20, False),
        (at("GPS", err=20), 30, False),
        (at("test", err=5), 4, True),
        (at("GPS", err=20), "10", True),
    ],
)
def test_the_rule_for_a_fix_that_replaces_the_location(location, new_err, allowed):
    assert fix_may_replace(location, {"error_in_m": new_err}) is allowed


def test_a_location_with_no_error_takes_a_fix_without_an_error():
    assert fix_may_replace(at("GPS", err=0), {})
    with pytest.raises(KeyError):
        fix_may_replace(at("GPS", err=5), {})


def test_a_location_without_a_source_name_raises():
    with pytest.raises(AttributeError):
        fix_may_replace(at(None), {"error_in_m": 1})


def test_a_locked_fix_goes_to_the_shared_state_and_skyfield(rig):
    rig.shared_state.now = datetime.datetime(2026, 1, 2, 21, 30, 15, tzinfo=UTC)
    send(rig, ("fix", fix(lock=True, lock_type=2)))
    ((name, stored),) = rig.shared_state.calls
    assert name == "set_location"
    assert (stored.lat, stored.lon, stored.altitude) == (50.0, 4.0, 12.0)
    assert (stored.source, stored.error_in_m) == ("GPS", 10.0)
    assert (stored.lock, stored.lock_type) == (True, 2)
    assert stored.last_gps_lock == "21:30:15"
    rig.console.write.assert_called_once_with("GPS: Location 50.0 4.0 12.0 10.0")
    rig.sky.set_location.assert_called_once_with(50.0, 4.0, 12.0)


def test_a_lock_with_no_time_has_no_lock_time(rig):
    send(rig, ("fix", fix(lock=True)))
    assert rig.handler.location.last_gps_lock == "--"


# (-30, 30) is in South Africa: lat + lon is 0 there.
@pytest.mark.parametrize("lat, lon", [(50.0, 4.0), (-30.0, 30.0), (0.0, 12.0)])
def test_a_fix_with_a_position_takes_the_location_of_the_shared_state(rig, lat, lon):
    rig.shared_state.stored.source = "WEB"
    send(rig, ("fix", fix(lat=lat, lon=lon, lock=True)))
    assert rig.handler.location is not rig.location
    assert rig.handler.location.source == "WEB"
    assert rig.shared_state.calls == []
    rig.sky.set_location.assert_not_called()


def test_a_fix_at_zero_zero_keeps_the_own_location(rig):
    send(rig, ("fix", fix(lat=0.0, lon=0.0, err=3.0)))
    assert rig.handler.location is rig.location
    assert rig.location.source == "GPS"
    assert rig.location.error_in_m == 3.0


def test_a_fix_without_a_lock_changes_only_the_own_location(rig):
    send(rig, ("fix", fix(err=7.0, lock=False)))
    assert rig.handler.location.error_in_m == 7.0
    assert rig.handler.location.lock is False
    assert rig.shared_state.calls == []
    rig.console.write.assert_not_called()


def test_a_fix_without_optional_fields_keeps_them(rig):
    rig.shared_state.stored.error_in_m = 0
    content = {"lat": 1.0, "lon": 2.0, "altitude": 3.0, "source": "GPS"}
    send(rig, ("fix", content))
    location = rig.handler.location
    assert (location.lat, location.error_in_m, location.lock) == (1.0, 0, False)


def test_a_worse_fix_does_not_replace_the_location(rig):
    rig.shared_state.stored.error_in_m = 5.0
    send(rig, ("fix", fix(err=9.0, lock=True)))
    assert rig.handler.location.lat == 0.0
    assert rig.shared_state.calls == []


def test_reset_clears_the_location_in_its_place(rig):
    rig.location.lat = 33.0
    send(rig, ("reset", None))
    assert rig.location.lat == 0.0
    assert rig.shared_state.calls[0][0] == "set_location"


def test_reset_datetime_goes_to_the_shared_state(rig):
    send(rig, ("time", {"time": "t"}), ("reset_datetime", None))
    assert rig.shared_state.calls == [("reset_datetime",)]


def test_the_time_goes_on_and_only_the_first_one_to_the_log(rig, caplog):
    caplog.set_level("INFO", logger="main")
    first = datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    send(rig, ("time", first))
    send(rig, ("time_force", {"time": "second"}))
    assert rig.shared_state.calls == [
        ("set_datetime", first, False),
        ("set_datetime", "second", True),
    ]
    logged = [r.getMessage() for r in caplog.records if r.name == "main"]
    assert logged == [f"GPS Time (logged only once): {first}"]
    assert rig.handler.log_time is False


def test_satellites_and_comms_go_on_at_most_once_a_second(rig):
    send(rig, ("satellites", (3, 8)), ("comms", 1))
    assert rig.shared_state.calls == [
        ("set_sats", (3, 8)),
        ("set_gps_comms", (1, 100.0)),
    ]
    rig.shared_state.calls.clear()
    rig.clock.now = 100.5
    send(rig, ("satellites", (4, 9)), ("comms", 2))
    assert rig.shared_state.calls == []
    assert rig.handler.pending == {"satellites": (4, 9), "comms": 2}
    rig.clock.now = 101.0
    rig.handler.tick()
    assert rig.shared_state.calls == [
        ("set_sats", (4, 9)),
        ("set_gps_comms", (2, 101.0)),
    ]
    assert rig.handler.pending == {}


def test_an_empty_queue_does_nothing(rig):
    rig.handler.tick()
    assert rig.shared_state.calls == []


def test_test_mode_sets_the_fake_fix_and_time(monkeypatch):
    sky = Mock()
    monkeypatch.setattr(gps_module, "sf_utils", sky)
    shared_state = FakeSharedState()
    console = Mock()
    location = Location()
    apply_test_mode_gps(shared_state, location, console)
    ((name, dt, force), (set_name, stored)) = shared_state.calls
    assert (name, force) == ("set_datetime", False)
    assert dt == datetime.datetime(2025, 6, 28, 11, 0, 0, tzinfo=UTC)
    assert set_name == "set_location"
    assert (location.lat, location.lon, location.altitude) == (41.13, -120.97, 1315)
    assert (location.source, location.error_in_m) == ("test", 5)
    assert (location.lock, location.lock_type) == (True, 3)
    assert len(location.last_gps_lock) == 8
    assert stored.source == "test"
    console.write.assert_called_once_with("GPS: Location 41.13 -120.97 1315")
    sky.set_location.assert_called_once_with(41.13, -120.97, 1315)
