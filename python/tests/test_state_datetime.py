"""Regression tests for the civil-datetime contract on SharedStateObj.

These lock in the behaviour decided in ADR-0018: the civil datetime is stored
timezone-aware in UTC, normalised at the set_datetime() boundary, and read back
through utc_datetime() (UTC) / local_datetime() (the location's zone). The
status-screen bug they guard against ("UTC TM" equal to "LCL TM" at a non-UTC
location) is exactly the kind that only shows up on a non-UTC box.
"""

import datetime

import pytest
import pytz

import PiFinder.state as state_mod
from PiFinder.state import Location, SharedStateObj

UTC = datetime.timezone.utc

# A real place whose zone is unambiguous and offset from UTC in June (CEST,
# +02:00). set_location() derives the zone from lat/lon, so we pick coordinates
# rather than naming the zone directly.
BRUSSELS_LAT, BRUSSELS_LON = 50.85, 4.35


@pytest.fixture
def frozen_clock(monkeypatch):
    """Freeze the monotonic clock state.datetime() uses for elapsed time.

    datetime() returns __datetime + (time.monotonic() - __datetime_time);
    pinning time.monotonic() makes that drift exactly zero so stored ==
    read-back and the assertions below are deterministic instead of off by
    the test's runtime.
    """
    monkeypatch.setattr(state_mod.time, "monotonic", lambda: 10_000.0)


def _state_at(lat=0.0, lon=0.0):
    """A SharedStateObj whose location resolves to the zone at (lat, lon)."""
    shared_state = SharedStateObj()
    assert shared_state.wait_for_timezone_finder(timeout=60)
    location = Location()
    location.lat = lat
    location.lon = lon
    shared_state.set_location(location)
    return shared_state, location


@pytest.mark.unit
def test_naive_input_is_interpreted_as_utc(frozen_clock):
    shared_state = SharedStateObj()
    # Note: linter will refuse naive datetimes, we have to trick it
    # to get past it, make an 'acceptable' datetime then nuke the tzinfo
    shared_state.set_datetime(
        datetime.datetime(2024, 6, 28, 11, 0, 0, tzinfo=UTC).replace(tzinfo=None),
        force=True,
    )

    stored = shared_state.utc_datetime()
    assert stored.utcoffset() == datetime.timedelta(0)
    assert stored == datetime.datetime(2024, 6, 28, 11, 0, 0, tzinfo=UTC)


@pytest.mark.unit
def test_aware_local_input_is_converted_to_utc(frozen_clock):
    shared_state = SharedStateObj()
    # 13:00 in Brussels in June (CEST, +02:00) is the same instant as 11:00 UTC
    # Note: linter will refuse naive datetimes, we have to trick it
    # to get past it, make an 'acceptable' datetime then nuke the tzinfo

    local = pytz.timezone("Europe/Brussels").localize(
        datetime.datetime(2024, 6, 28, 13, 0, 0, tzinfo=UTC).replace(tzinfo=None)
    )

    shared_state.set_datetime(local, force=True)

    assert shared_state.utc_datetime().utcoffset() == datetime.timedelta(0)
    assert shared_state.utc_datetime() == datetime.datetime(
        2024, 6, 28, 11, 0, 0, tzinfo=UTC
    )
    # The fix lives in storage: bare datetime() must already be UTC, so the
    # status screen's datetime().time() cannot print a local clock as "UTC".
    # (utc_datetime() would re-convert and mask a set_datetime() regression.)
    assert shared_state.datetime().utcoffset() == datetime.timedelta(0)
    assert shared_state.datetime().time() == datetime.time(11, 0, 0)


@pytest.mark.unit
def test_utc_and_local_are_one_instant_in_two_zones(frozen_clock):
    # The status-screen regression: at a non-UTC location, UTC TM and LCL TM
    # are the same instant but must NOT print the same wall-clock time-of-day.
    shared_state, _ = _state_at(BRUSSELS_LAT, BRUSSELS_LON)

    shared_state.set_datetime(
        datetime.datetime(2024, 6, 28, 11, 0, 0, tzinfo=UTC), force=True
    )

    utc_dt = shared_state.utc_datetime()
    local_dt = shared_state.local_datetime()

    assert utc_dt == local_dt  # one absolute instant
    assert utc_dt.time().isoformat()[:8] == "11:00:00"
    assert local_dt.time().isoformat()[:8] == "13:00:00"
    assert utc_dt.time() != local_dt.time()


@pytest.mark.unit
def test_local_datetime_falls_back_to_utc_for_unresolvable_timezone(frozen_clock):
    # set_location() always resolves a valid zone from lat/lon, so to exercise
    # the defensive fallback we force an invalid zone on the stored location.
    shared_state, location = _state_at(BRUSSELS_LAT, BRUSSELS_LON)
    location.timezone = "Not/AZone"

    shared_state.set_datetime(
        datetime.datetime(2024, 6, 28, 11, 0, 0, tzinfo=UTC), force=True
    )

    assert shared_state.local_datetime().utcoffset() == datetime.timedelta(0)
    assert shared_state.local_datetime() == shared_state.utc_datetime()


@pytest.mark.unit
def test_set_location_settles_an_unresolvable_zone_to_utc(monkeypatch):
    """timezone_at() returning None must not reach the stored Location.

    Location.timezone is Optional and pytz.timezone(None) raises, so a raw
    None would turn every reader into a guard -- and crash the manual
    time-entry callbacks, which slice and localise it. UTC is already the
    documented fallback for an unknown zone, so set_location settles it there
    and the field stays a usable zone name.
    """
    monkeypatch.setattr(
        state_mod.timezonefinder.TimezoneFinder,
        "timezone_at",
        lambda self, **kwargs: None,
    )

    shared_state, location = _state_at(BRUSSELS_LAT, BRUSSELS_LON)

    assert location.timezone == "UTC"
    assert shared_state.location().timezone == "UTC"


@pytest.mark.unit
def test_accessors_return_none_when_datetime_unset():
    shared_state = SharedStateObj()

    assert shared_state.utc_datetime() is None
    assert shared_state.local_datetime() is None


class _CountingFinder:
    def __init__(self):
        self.calls = 0

    def timezone_at(self, lat, lng):
        self.calls += 1
        return "Europe/Brussels" if lng > 0 else "America/Los_Angeles"


def _state_with_counting_finder():
    shared_state = SharedStateObj()
    assert shared_state.wait_for_timezone_finder(timeout=60)
    finder = _CountingFinder()
    shared_state._SharedStateObj__tz_finder = finder
    return shared_state, finder


def _loc(lat, lon):
    location = Location()
    location.lat = lat
    location.lon = lon
    return location


@pytest.mark.unit
def test_gps_jitter_does_not_look_up_the_zone_again():
    shared_state, finder = _state_with_counting_finder()
    for i in range(10):
        shared_state.set_location(_loc(51.05 + i * 0.001, 3.72))
    assert finder.calls == 1
    assert shared_state.location().timezone == "Europe/Brussels"


@pytest.mark.unit
def test_a_real_move_looks_up_the_zone_again():
    shared_state, finder = _state_with_counting_finder()
    shared_state.set_location(_loc(51.05, 3.72))
    shared_state.set_location(_loc(34.22, -118.22))
    assert finder.calls == 2
    assert shared_state.location().timezone == "America/Los_Angeles"


@pytest.mark.unit
def test_set_location_does_not_wait_for_the_finder_build():
    shared_state = SharedStateObj()
    assert shared_state.wait_for_timezone_finder(timeout=60)
    # As if the build still ran: no lookup, the known zone (UTC) at once,
    # and the zone is filled in when the build ends.
    shared_state._SharedStateObj__tz_ready = False
    shared_state._SharedStateObj__tz_finder = _CountingFinder()
    shared_state.set_location(_loc(51.05, 3.72))
    assert shared_state.location().timezone == "UTC"
    shared_state._SharedStateObj__tz_finder = None
    shared_state._SharedStateObj__build_tz_finder()
    assert shared_state.location().timezone != "UTC"


@pytest.mark.unit
@pytest.mark.parametrize("wall_step_s", [10 * 86400, -10 * 86400])
def test_datetime_survives_system_clock_step(monkeypatch, wall_step_s):
    """A chrony/NTP wall-clock step must not double-step civil datetime or lock
    out subsequent GPS time updates."""
    wall = [1_790_000_000.0]
    mono = [100.0]
    monkeypatch.setattr(state_mod.time, "time", lambda: wall[0])
    monkeypatch.setattr(state_mod.time, "monotonic", lambda: mono[0])

    shared_state = SharedStateObj()
    t0 = datetime.datetime(2026, 12, 7, 22, 0, 0, tzinfo=UTC)
    shared_state.set_datetime(t0)

    # 30s of real time pass, and chrony steps the OS wall clock by wall_step_s.
    wall[0] += wall_step_s + 30.0
    mono[0] += 30.0
    assert shared_state.datetime() == t0 + datetime.timedelta(seconds=30)

    # A fresher GPS tick arriving 5s later (slightly ahead of local monotonic
    # drift) must still be accepted rather than rejected by a corrupted curtime.
    mono[0] += 5.0
    wall[0] += 5.0
    t1 = t0 + datetime.timedelta(seconds=36)
    shared_state.set_datetime(t1)
    assert shared_state.datetime() == t1
