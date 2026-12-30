"""Follow of a moving target: the plan and the mount control phase, with a
fake mount."""

import dataclasses
import datetime
import math
import time
from functools import lru_cache
from pathlib import Path
from typing import Optional
from unittest.mock import Mock

import pytest
from skyfield.api import wgs84

import PiFinder.satellites as satellites
from PiFinder.app.handlers.console import show_status_message
from PiFinder.mount_client import target_follow
from PiFinder.mount_client import track_rates
from PiFinder.calc_utils import FastAltAz
from PiFinder.keypad import HOLD_START_S
from PiFinder.mount_client.control import (
    MountControlBase,
    MountControlPhases,
    meet_text,
    next_pass_text,
)
from PiFinder.mount_client.target_follow import (
    BodyTarget,
    FollowStage,
    SampledTarget,
    SatelliteTarget,
    TargetFollow,
    angular_distance,
)
from mount_fake import LOCATION, FakeMount

pytestmark = pytest.mark.unit

DATA = Path(__file__).parents[1] / "data" / "satellites"


@lru_cache(maxsize=None)
def iss_elements() -> satellites.SatElements:
    return satellites.parse_elements((DATA / "25544.3le").read_text())[0][0]


@lru_cache(maxsize=None)
def iss_pass() -> satellites.SatPass:
    """A high pass of the ISS over Brussels after the fixture epoch."""
    element = iss_elements()
    sat = satellites.TrackedSatellite.from_elements(element)
    topos = wgs84.latlon(LOCATION.lat, LOCATION.lon, LOCATION.altitude)
    passes = satellites.find_passes(sat, topos, element.epoch, hours=24)
    return max(passes, key=lambda item: item.max_alt)


def iss_target() -> SatelliteTarget:
    return SatelliteTarget(iss_elements(), LOCATION.lat, LOCATION.lon, 50.0)


def follow_command() -> dict:
    element = iss_elements()
    return {
        "type": "follow_target",
        "kind": "satellite",
        "norad_id": element.norad_id,
        "name": element.name,
        "line1": element.line1,
        "line2": element.line2,
    }


@pytest.fixture(autouse=True)
def corrected_directory(tmp_path, monkeypatch):
    """Corrected element sets go to a temporary directory."""
    monkeypatch.setattr(MountControlBase, "corrected_directory", tmp_path)


def start_follow(
    now: float, rates_ok: bool = True, command: Optional[dict] = None
) -> FakeMount:
    """A mount that starts a follow at ``now``, of the ISS by default."""
    mount = FakeMount(rates_ok=rates_ok)
    mount.now = now
    mount.command(follow_command() if command is None else command)
    return mount


def console_messages(mount: FakeMount) -> list:
    """The [kind, text] messages in the console queue of the mount."""
    messages = []
    while not mount.console_queue.empty():
        messages.append(mount.console_queue.get_nowait())
    return messages


def fast_samples(high: float) -> list:
    """Samples of a fast target without elements. At ``high`` it is at RA
    60 and Dec 30, the position of high_time(60.0, 30.0). It moves 0.2
    degrees a second east and 0.05 south."""
    return [
        (high + seconds, 60.0 + 0.2 * seconds, 30.0 - 0.05 * seconds)
        for seconds in range(-900, 901, 60)
    ]


def samples_command(name: str, samples: list) -> dict:
    return {
        "type": "follow_target",
        "kind": "samples",
        "name": name,
        "samples": samples,
    }


def test_follow_point_gives_jnow_position_and_rates():
    culmination = iss_pass().culmination.timestamp()
    follow = iss_target()
    now = follow.point(culmination)
    later = follow.point(culmination + 1.0)
    assert now.alt > 30
    assert now.ra_rate == pytest.approx((later.ra - now.ra + 540) % 360 - 180, abs=1e-3)
    assert now.dec_rate == pytest.approx(later.dec - now.dec, abs=1e-3)
    # The ISS high in the sky moves about a degree per second.
    assert abs(now.ra_rate) + abs(now.dec_rate) > 0.2


def test_lead_learns_the_slew_time():
    start = iss_pass().culmination.timestamp()
    follow = TargetFollow(iss_target(), start)
    assert follow.fast
    follow.aim(1000.0)
    assert follow.aim_time == 1000.0 + target_follow.DEFAULT_LEAD_S
    follow.slew_done(1010.0)
    assert follow.lead_s == pytest.approx(10.0 * target_follow.LEAD_MARGIN)
    assert follow.stage == FollowStage.WAIT
    follow.aim(2000.0)
    follow.slew_done(2001.0)
    assert follow.lead_s == target_follow.MIN_LEAD_S


def test_follow_with_custom_rates_aims_waits_and_tracks():
    mount = start_follow(iss_pass().culmination.timestamp() - 90.0)
    assert mount.state == MountControlPhases.MOUNT_TARGET_FOLLOW
    follow = mount._follow
    assert follow is not None and follow.stage == FollowStage.AIM
    aim_ra, aim_dec = mount.move_mount_to_target.call_args.args
    expected = follow.point(mount.now + target_follow.DEFAULT_LEAD_S)
    assert (aim_ra, aim_dec) == pytest.approx((expected.ra, expected.dec))
    assert mount.status_text() == "Follow slew"

    # The slew ends after 8 s, before the satellite arrives.
    mount.now += 8.0
    mount.target_reached = True
    mount.phase()
    assert follow.stage == FollowStage.WAIT
    assert mount.status_text().startswith("Follow in")

    # The satellite arrives: the mount tracks at its rates.
    mount.now = follow.aim_time + 0.1
    mount.current_ra, mount.current_dec = aim_ra, aim_dec
    mount.phase()
    assert follow.stage == FollowStage.TRACK
    ra_rate, dec_rate = mount.set_track_rates.call_args.args
    point = follow.point(mount.now)
    assert (ra_rate, dec_rate) == pytest.approx((point.ra_rate, point.dec_rate))

    # The rates update once a second.
    calls = mount.set_track_rates.call_count
    mount.now += 1.1
    mount.current_ra, mount.current_dec = (
        follow.point(mount.now).ra,
        follow.point(mount.now).dec,
    )
    mount.phase()
    assert mount.set_track_rates.call_count == calls + 1
    assert mount.mount_status().distance_deg == pytest.approx(0.0, abs=1e-6)

    # The mount falls behind: aim again.
    gotos = mount.move_mount_to_target.call_count
    mount.now += 1.1
    mount.current_ra = (mount.current_ra + 2.0) % 360
    mount.phase()
    assert mount.move_mount_to_target.call_count == gotos + 1
    assert follow.stage == FollowStage.AIM


def count_points(follow: TargetFollow) -> list:
    """Count the computed points of the target of ``follow``."""
    calls: list = []
    target = follow.target
    real = target.point

    def point(unix_time: float):
        calls.append(unix_time)
        return real(unix_time)

    target.point = point
    return calls


def test_follow_computes_one_point_a_second_in_wait_and_track(monkeypatch):
    mount = start_follow(iss_pass().culmination.timestamp() - 90.0)
    follow = mount._follow
    mount.now += 8.0
    mount.target_reached = True
    mount.phase()
    assert follow.stage == FollowStage.WAIT
    # WAIT: only the altitude check, once a second.
    calls = count_points(follow)
    for _step in range(20):
        mount.now += 0.1
        mount.phase()
    assert 1 <= len(calls) <= 2

    # TRACK: one point a second, at the time of the position report.
    mount.now = follow.aim_time + 0.1
    point = follow.point(mount.now)
    mount.current_ra, mount.current_dec = point.ra, point.dec
    mount.phase()
    assert follow.stage == FollowStage.TRACK
    reported = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: reported + 0.4)
    mount.current_time = reported
    calls.clear()
    for _step in range(10):
        mount.now += 0.11
        mount.phase()
    assert calls == [pytest.approx(mount.now - 0.4)]
    assert follow.stage == FollowStage.TRACK
    # The status target is that point, moved on to now.
    now_point = follow.point(mount.now)
    assert (
        angular_distance(mount.target_ra, mount.target_dec, now_point.ra, now_point.dec)
        < 0.01
    )


def test_follow_without_custom_rates_repeats_gotos_ahead():
    mount = start_follow(iss_pass().culmination.timestamp() - 120.0, rates_ok=False)
    follow = mount._follow
    mount.now += 5.0
    mount.target_reached = True
    mount.phase()
    mount.now = follow.aim_time + 0.1
    mount.phase()
    assert follow.stage == FollowStage.PASS
    gotos = mount.move_mount_to_target.call_count
    # Still near the aim point: hold.
    mount.phase()
    assert mount.move_mount_to_target.call_count == gotos
    # Some seconds later the satellite is past: the next goto ahead.
    mount.now += 10.0
    mount.phase()
    assert mount.move_mount_to_target.call_count == gotos + 1
    assert follow.stage == FollowStage.AIM


def test_follow_ends_when_the_satellite_sets_or_on_another_command():
    pass_ = iss_pass()
    mount = start_follow(pass_.culmination.timestamp())
    mount.now = pass_.set.timestamp() + 60.0
    mount.phase()
    assert mount._follow is None
    mount.stop_mount.assert_called()
    mount.restore_sidereal_tracking.assert_called()

    mount = start_follow(pass_.culmination.timestamp())
    mount.shared_state.datetime.return_value = None
    mount.command({"type": "set_step_size", "step_size": 0.5})
    assert mount._follow is not None
    mount.command({"type": "stop_movement"})
    assert mount._follow is None


def test_parked_mount_does_not_follow():
    mount = FakeMount()
    mount._parked = True
    mount.now = iss_pass().culmination.timestamp()
    mount.command(follow_command())
    assert mount._follow is None
    mount.move_mount_to_target.assert_not_called()
    assert ["WARNING", "Mount parked"] in console_messages(mount)


def test_follow_goto_below_the_altitude_limit_is_refused():
    pass_ = iss_pass()
    mount = FakeMount()
    mount.altitude_limit = Mock(return_value=pass_.max_alt + 1.0)
    mount.now = pass_.culmination.timestamp()
    mount.command(follow_command())
    assert mount._follow is None
    mount.move_mount_to_target.assert_not_called()
    assert ["WARNING", "Target too low"] in console_messages(mount)


def test_follow_ends_below_the_altitude_limit():
    """A satellite that goes down below the limit, but not yet below
    MIN_ALT_DEG, ends the follow and stops the mount."""
    pass_ = iss_pass()
    limit = 30.0
    mount = FakeMount()
    mount.altitude_limit = Mock(return_value=limit)
    mount.now = pass_.culmination.timestamp()
    mount.command(follow_command())
    follow = mount._follow
    assert follow is not None
    low = mount.now
    while follow.point(low).alt >= limit:
        low += 5.0
    assert follow.point(low).alt > target_follow.MIN_ALT_DEG
    mount.now = low
    mount.phase()
    assert mount._follow is None
    mount.stop_mount.assert_called()
    assert ["WARNING", "Altitude limit"] in console_messages(mount)


def test_follow_goto_above_the_maximum_altitude_is_refused():
    mount = FakeMount()
    mount.max_altitude = Mock(return_value=1.0)
    mount.now = iss_pass().culmination.timestamp()
    mount.command(follow_command())
    assert mount._follow is None
    mount.move_mount_to_target.assert_not_called()
    assert ["WARNING", "Target too high"] in console_messages(mount)


def test_follow_ends_above_the_maximum_altitude():
    mount = FakeMount()
    mount.now = iss_pass().culmination.timestamp()
    mount.command(follow_command())
    follow = mount._follow
    assert follow is not None
    mount.max_altitude = Mock(return_value=follow.point(mount.now).alt - 1.0)
    mount.phase()
    assert mount._follow is None
    mount.stop_mount.assert_called()
    assert ["WARNING", "Altitude limit"] in console_messages(mount)


def test_stop_drops_a_waiting_follow():
    mount = FakeMount()
    mount.mount_queue.put(follow_command())
    mount.mount_queue.put({"type": "stop_movement"})
    assert mount._take_urgent() == {"type": "stop_movement"}
    assert not mount._pending


def test_follow_without_a_meet_in_the_wait_tells_the_next_pass():
    mount = start_follow(iss_pass().set.timestamp() + 300.0)
    assert mount._follow is None
    mount.move_mount_to_target.assert_not_called()
    kind, text = mount.console_queue.get_nowait()
    item = target_follow.find_pass(iss_target(), mount.now, 24 * 60.0)
    assert item is not None
    wait = target_follow.meet_time(item) - mount.now
    assert wait > target_follow.MEET_SEARCH_MINUTES * 60.0
    assert kind == "WARNING"
    assert text == next_pass_text(item, mount.now, "UTC")
    lines = text.split("\n")
    assert len(lines) == 3 and all(len(line) <= 16 for line in lines)
    assert lines[0].startswith("Next pass ")
    assert lines[1].startswith("in ")
    assert lines[2].startswith("max ")


def test_follow_refuses_a_comet_below_the_horizon():
    now = 1_800_000_000.0
    samples = [(now, 0.0, -80.0), (now + 3600.0, 0.1, -80.0)]
    mount = start_follow(now, command=samples_command("Low", samples))
    assert mount._follow is None
    mount.move_mount_to_target.assert_not_called()
    assert mount.console_queue.get_nowait() == ["WARNING", "Target too low"]


def test_follow_needs_the_time():
    mount = FakeMount(rates_ok=True)
    mount.clock = lambda: None
    mount.command(follow_command())
    assert mount._follow is None
    assert mount.console_queue.get_nowait() == ["WARNING", "No time"]


def test_trusted_time_is_the_pifinder_time_not_the_system_clock():
    mount = FakeMount(rates_ok=True)
    mount.shared_state.datetime.return_value = None
    assert mount._trusted_time() is None
    gps = datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc)
    mount.shared_state.datetime.return_value = gps
    assert mount._trusted_time() == pytest.approx(gps.timestamp(), abs=1.0)


def test_shift_elements_moves_the_satellite_along_its_track():
    elements = iss_elements()
    culmination = iss_pass().culmination.timestamp()
    shifted = target_follow.shift_elements(elements, 3.0)
    assert shifted.line1 == elements.line1
    assert shifted.line2 != elements.line2
    # The new lines are valid elements with a good checksum.
    satellites.parse_elements(shifted.to_tle())
    early = SatelliteTarget(shifted, LOCATION.lat, LOCATION.lon, 50.0).point(
        culmination
    )
    # The shifted satellite is now about where the original is 3 s later.
    # The rest is the motion of the observer with the Earth in 3 s.
    later = iss_target().point(culmination + 3.0)
    original = iss_target().point(culmination)
    moved = angular_distance(original.ra, original.dec, later.ra, later.dec)
    assert moved > 1.0
    assert angular_distance(early.ra, early.dec, later.ra, later.dec) < 0.2


def test_nudge_along_the_track_becomes_a_time_offset():
    now = iss_pass().culmination.timestamp()
    follow = TargetFollow(iss_target(), now)
    follow.aim(now)
    aim_time = follow.aim_time
    point = follow.point(now)
    # 2 s of motion along the track.
    north, east = (
        2.0 * point.dec_rate,
        2.0 * point.ra_rate * math.cos(math.radians(point.dec)),
    )
    follow.nudge(north, east, now)
    assert follow.time_offset_s == pytest.approx(2.0, abs=0.01)
    assert follow.cross_deg == pytest.approx(0.0, abs=1e-6)
    assert follow.aim_time == pytest.approx(aim_time - 2.0, abs=0.01)
    ahead = iss_target().point(now + 2.0)
    corrected = follow.point(now)
    assert angular_distance(corrected.ra, corrected.dec, ahead.ra, ahead.dec) < 0.15
    # The offset stays later in the pass: this is the path adjustment.
    ahead = iss_target().point(now + 32.0)
    corrected = follow.point(now + 30.0)
    assert angular_distance(corrected.ra, corrected.dec, ahead.ra, ahead.dec) < 0.15
    assert follow.corrected_elements().line2 != iss_elements().line2


def test_nudge_across_the_track_keeps_the_time():
    now = iss_pass().culmination.timestamp()
    follow = TargetFollow(iss_target(), now)
    point = follow.point(now)
    cos_dec = math.cos(math.radians(point.dec))
    # 0.2 degrees at a right angle to the motion.
    north = 0.2 * point.ra_rate * cos_dec / point.speed
    east = -0.2 * point.dec_rate / point.speed
    follow.nudge(north, east, now)
    assert follow.time_offset_s == pytest.approx(0.0, abs=1e-6)
    assert follow.cross_deg == pytest.approx(0.2)
    for seconds in (0.0, 30.0):
        base = iss_target().point(now + seconds)
        corrected = follow.point(now + seconds)
        distance = angular_distance(corrected.ra, corrected.dec, base.ra, base.dec)
        assert distance == pytest.approx(0.2, abs=0.01)
    assert follow.corrected_elements() is None


@pytest.mark.parametrize("jump_s", [20.0, 86400.0, -3600.0])
def test_a_jump_of_the_system_clock_does_not_move_the_follow(monkeypatch, jump_s):
    """The GPS or NTP can set the system clock during a follow."""
    clock = {"time": 1.8e9, "monotonic": 1000.0}
    monkeypatch.setattr(time, "time", lambda: clock["time"])
    monkeypatch.setattr(time, "monotonic", lambda: clock["monotonic"])
    mount = FakeMount(rates_ok=True)
    gps = datetime.datetime(2026, 12, 25, tzinfo=datetime.timezone.utc)
    mount.shared_state.datetime.return_value = gps
    assert mount._trusted_time() == pytest.approx(gps.timestamp(), abs=0.01)
    clock["time"] += jump_s + 1.0
    clock["monotonic"] += 1.0
    assert mount._trusted_time() == pytest.approx(gps.timestamp() + 1.0, abs=0.01)


def test_arrow_during_a_follow_corrects_the_path_and_keeps_the_follow():
    mount = FakeMount(rates_ok=True)
    mount.move_mount_offset = Mock(return_value=True)
    mount.start_motion = Mock(return_value=True)
    mount.now = iss_pass().culmination.timestamp() - 60.0
    mount.command(follow_command())
    follow = mount._follow
    before = follow.point(mount.now)
    mount.command({"type": "manual_movement", "offset": (1.0, 0.0), "step_size": 0.5})
    assert mount._follow is follow
    mount.move_mount_offset.assert_not_called()
    after = follow.point(mount.now)
    assert angular_distance(before.ra, before.dec, after.ra, after.dec) == (
        pytest.approx(0.5, abs=0.05)
    )
    assert follow.time_offset_s or follow.cross_deg

    # A held arrow moves the path one step size per second.
    mount.step_size = 0.1
    mount.command({"type": "motion_start", "north": 0.0, "east": 1.0})
    mount.start_motion.assert_not_called()
    mount.now += 2.0
    at = mount.now
    held = follow.point(at)
    mount.phase()
    mount.command({"type": "motion_stop"})
    moved = follow.point(at)
    assert angular_distance(held.ra, held.dec, moved.ra, moved.dec) == (
        pytest.approx(0.2, abs=0.03)
    )
    mount.now += 2.0
    mount.phase()
    still = follow.point(at)
    assert angular_distance(still.ra, still.dec, moved.ra, moved.dec) < 1e-6


def client_press(north: float, east: float) -> dict:
    """The start of an arrow press of a client, as the PiFinder INDI device
    sends it."""
    return {"type": "motion_start", "north": north, "east": east, "rate": 1.0}


def stepping_follow() -> tuple[FakeMount, TargetFollow]:
    """A follow of a fast target without elements, with a step size of 0.5
    degrees: an arrow moves the north and east offsets."""
    high = high_time(60.0, 30.0)
    command = samples_command("FAST", fast_samples(high))
    mount = start_follow(high - 60.0, command=command)
    mount.start_motion = Mock(return_value=True)
    mount.step_size = 0.5
    mount.notify.reset_mock()
    follow = mount._follow
    assert follow is not None
    return mount, follow


def hold(mount: FakeMount, seconds: float) -> None:
    """Run the phase loop for this time, 10 passes a second."""
    for _pass in range(round(seconds * 10)):
        mount.now += 0.1
        mount.phase()


def test_short_client_press_during_a_follow_is_one_step():
    mount, follow = stepping_follow()
    mount.command(client_press(1.0, 0.0))
    hold(mount, HOLD_START_S - 0.1)
    assert follow.offset_north == 0.0
    mount.command({"type": "motion_stop"})
    assert follow.offset_north == pytest.approx(0.5, abs=0.01)
    assert follow.offset_east == 0.0
    # The message of a step with an arrow key.
    mount.notify.assert_called_once_with("N 30.0'")
    mount.start_motion.assert_not_called()
    # The press is over: the path stays.
    hold(mount, 1.0)
    assert follow.offset_north == pytest.approx(0.5, abs=0.01)


def test_held_client_press_during_a_follow_moves_the_path_after_the_hold_start():
    mount, follow = stepping_follow()
    mount.command(client_press(0.0, -1.0))
    hold(mount, HOLD_START_S + 2.0)
    mount.command({"type": "motion_stop"})
    # One step size for each second of the hold, and no step at its end.
    assert follow.offset_east == pytest.approx(-1.0, abs=0.01)
    assert follow.offset_north == 0.0
    mount.notify.assert_not_called()
    mount.start_motion.assert_not_called()


def test_second_client_arrow_during_a_press_keeps_its_hold_start():
    mount, follow = stepping_follow()
    mount.command(client_press(1.0, 0.0))
    hold(mount, 0.2)
    # The second arrow: the device sends the two directions together.
    mount.command(client_press(1.0, 1.0))
    hold(mount, HOLD_START_S - 0.2 + 1.0)
    assert follow.offset_north == pytest.approx(0.5, abs=0.01)
    assert follow.offset_east == pytest.approx(0.5, abs=0.01)
    # The release of one arrow: the hold continues with the other one.
    mount.command(client_press(1.0, 0.0))
    hold(mount, 0.2)
    mount.command({"type": "motion_stop"})
    assert follow.offset_north == pytest.approx(0.6, abs=0.01)
    assert follow.offset_east == pytest.approx(0.5, abs=0.01)
    mount.notify.assert_not_called()


def test_held_arrow_key_during_a_follow_moves_the_path_from_its_start():
    """The keypad sends motion_start when its hold starts."""
    mount, follow = stepping_follow()
    mount.command({"type": "motion_start", "north": 1.0, "east": 0.0})
    hold(mount, 0.2)
    mount.command({"type": "motion_stop"})
    assert follow.offset_north == pytest.approx(0.1, abs=0.01)
    mount.notify.assert_not_called()


def start_tracking(now: float) -> FakeMount:
    """A mount that tracks the ISS from ``now``, on the target."""
    mount = start_follow(now)
    follow = mount._follow
    mount.now += 8.0
    mount.target_reached = True
    mount.phase()
    mount.now = follow.aim_time + 0.1
    point = follow.point(mount.now)
    mount.current_ra, mount.current_dec = point.ra, point.dec
    mount.phase()
    assert follow.stage == FollowStage.TRACK
    return mount


def count_shifts(monkeypatch) -> list:
    """Count the new targets of a time offset."""
    calls: list = []
    real = SatelliteTarget.shifted

    def shifted(self, seconds):
        calls.append(seconds)
        return real(self, seconds)

    monkeypatch.setattr(SatelliteTarget, "shifted", shifted)
    return calls


def test_a_press_changes_the_track_rates_in_the_same_loop_pass():
    mount = start_tracking(iss_pass().culmination.timestamp() - 90.0)
    follow = mount._follow
    mount.now += 0.2
    point = follow.point(mount.now)
    mount.current_ra, mount.current_dec = point.ra, point.dec
    calls = mount.set_track_rates.call_count
    # A press 0.05 degrees north, then the phase of the same loop pass.
    mount.command({"type": "manual_movement", "offset": (1.0, 0.0), "step_size": 0.05})
    mount.phase()
    assert mount.set_track_rates.call_count == calls + 1
    _ra_rate, dec_rate = mount.set_track_rates.call_args.args
    assert dec_rate - point.dec_rate == pytest.approx(
        0.05 / target_follow.CORRECTION_S, abs=2e-3
    )


def test_held_arrow_makes_new_elements_once_a_second(monkeypatch):
    mount = start_tracking(iss_pass().culmination.timestamp() - 90.0)
    follow = mount._follow
    shifts = count_shifts(monkeypatch)
    mount.step_size = 0.5
    point = follow.point(mount.now)
    cos_dec = math.cos(math.radians(point.dec))
    along = (point.dec_rate / point.speed, point.ra_rate * cos_dec / point.speed)
    mount.command({"type": "motion_start", "north": along[0], "east": along[1]})
    mount.now += 0.1
    mount.phase()
    # The status shows the correction at once.
    assert mount.status_text().startswith("Follow +")
    first = mount.status_text()
    for _step in range(19):
        mount.now += 0.1
        mount.phase()
    assert mount.status_text() != first
    assert len(shifts) <= 2
    held = follow.time_offset_s
    mount.command({"type": "motion_stop"})
    # The release makes the elements of the full correction.
    assert shifts[-1] == pytest.approx(held)
    assert len(shifts) <= 3
    ahead = iss_target().point(mount.now + held)
    corrected = follow.point(mount.now)
    assert angular_distance(corrected.ra, corrected.dec, ahead.ra, ahead.dec) < 0.15


def test_a_corrected_follow_stores_its_elements(tmp_path):
    mount = start_follow(iss_pass().culmination.timestamp() - 60.0)
    follow = mount._follow
    follow.nudge(0.0, 0.0, mount.now)
    mount.command({"type": "stop_movement"})
    assert satellites.load_corrected_elements(tmp_path) == []

    mount.command(follow_command())
    mount._follow.nudge(0.5, 0.5, mount.now)
    assert mount._follow.corrected_elements() is not None
    mount.command({"type": "stop_movement"})
    stored = satellites.load_corrected_elements(tmp_path)
    assert len(stored) == 1
    assert stored[0].norad_id == iss_elements().norad_id
    assert stored[0].line2 != iss_elements().line2
    when = datetime.datetime.fromtimestamp(mount.now, datetime.timezone.utc)
    assert stored[0].name == satellites.corrected_name(iss_elements().name, when)
    notes = [call.args[0] for call in mount.notify.call_args_list]
    assert any(note.startswith("Saved") for note in notes), notes


def test_a_new_follow_ends_the_running_one_and_stores_its_elements(tmp_path):
    """Key 5 on a second satellite during a follow: the first follow ends
    as with a stop, so its corrected elements are stored."""
    mount = start_follow(iss_pass().culmination.timestamp() - 60.0)
    first = mount._follow
    first.nudge(0.5, 0.5, mount.now)
    assert first.corrected_elements() is not None
    mount.command(follow_command())
    assert mount._follow is not None and mount._follow is not first
    assert len(satellites.load_corrected_elements(tmp_path)) == 1


@pytest.mark.parametrize(
    "phase",
    [MountControlPhases.MOUNT_INIT_TELESCOPE, MountControlPhases.MOUNT_STOPPED],
)
def test_a_follow_that_loses_its_phase_ends_with_the_tracking_setting(tmp_path, phase):
    """A lost connection or a reconnect (INIT), and a "Goto interrupted" or
    an alert of the driver (STOPPED, from mount_stopped) change the phase.
    The main loop then ends the follow: the tracking setting comes back and
    the corrected elements are stored."""
    now = iss_pass().culmination.timestamp() - 60.0
    mount = untracked(FakeMount(rates_ok=True))
    mount.now = now
    mount.command(follow_command())
    follow = mount._follow
    assert follow is not None
    mount.set_tracking.assert_called_once_with(True)
    follow.nudge(0.5, 0.5, mount.now)
    if phase == MountControlPhases.MOUNT_STOPPED:
        mount.mount_stopped()
    else:
        mount.state = phase
    # The phase change alone does not end the follow: the main loop does.
    assert mount._follow is follow
    mount.check_follow_phase()
    assert mount._follow is None
    assert mount.state == phase
    assert mount.set_tracking.call_args_list[-1].args == (False,)
    assert len(satellites.load_corrected_elements(tmp_path)) == 1
    # An arrow key now moves the mount, not the path of a follow.
    mount.move_mount_offset = Mock(return_value=True)
    mount.state = MountControlPhases.MOUNT_TRACKING
    mount.command({"type": "manual_movement", "offset": (1.0, 0.0), "step_size": 0.5})
    mount.move_mount_offset.assert_called_once()


def test_a_follow_in_its_phase_goes_on():
    mount = start_follow(iss_pass().culmination.timestamp() - 60.0)
    follow = mount._follow
    assert mount.state == MountControlPhases.MOUNT_TARGET_FOLLOW
    mount.check_follow_phase()
    assert mount._follow is follow


def test_plate_solve_before_the_pass_gives_a_pointing_offset(monkeypatch):
    mount = start_follow(iss_pass().culmination.timestamp() - 90.0)
    follow = mount._follow
    aim_ra, aim_dec = mount.move_mount_to_target.call_args.args
    mount.now += 8.0
    mount.target_reached = True
    mount.current_ra, mount.current_dec = aim_ra, aim_dec
    mount.phase()
    assert follow.stage == FollowStage.WAIT
    # The camera solves 0.2 degrees north of the mount position, after the
    # mount came to rest.
    solved = time.monotonic() + 2.0
    mount.latest_solve = Mock(return_value=(aim_ra, aim_dec + 0.2, solved))
    monkeypatch.setattr(time, "monotonic", lambda: solved + 0.5)
    mount.phase()
    assert mount._follow_offset == pytest.approx((0.0, 0.2))
    assert mount._follow_pointing() == pytest.approx((aim_ra, aim_dec + 0.2))

    # In TRACK the rates pull the telescope 0.2 degrees south.
    mount.now = follow.aim_time + 0.1
    mount.phase()
    assert follow.stage == FollowStage.TRACK
    mount.now += 1.1
    point = follow.point(mount.now)
    mount.current_ra, mount.current_dec = point.ra, point.dec
    mount.phase()
    _ra_rate, dec_rate = mount.set_track_rates.call_args.args
    assert dec_rate == pytest.approx(
        point.dec_rate - 0.2 / target_follow.CORRECTION_S, abs=1e-3
    )
    # The next goto takes the offset into account.
    mount.now += 1.1
    mount.current_ra = (mount.current_ra + 2.0) % 360
    mount.phase()
    _goto_ra, goto_dec = mount.move_mount_to_target.call_args.args
    expected = follow.point(follow.aim_time)
    assert goto_dec == pytest.approx(expected.dec - 0.2)


def comet_samples(start: float) -> list:
    """A comet that moves 0.01 degrees a minute east and half of it north."""
    return [(start + 600.0 * i, 80.0 + 0.1 * i, 30.0 + 0.05 * i) for i in range(4)]


def start_comet_follow(rates_ok: bool) -> FakeMount:
    """The follow of a slow comet high over LOCATION."""
    now = high_time(80.0, 30.0)
    command = samples_command("C/2026 A1", comet_samples(now))
    return start_follow(now, rates_ok=rates_ok, command=command)


def test_sampled_target_interpolates_and_continues_after_the_last_sample():
    target = SampledTarget("C/2026 A1", comet_samples(1000.0), 50.85, 4.35)
    point = target.point(1300.0)
    assert (point.ra, point.dec) == pytest.approx((80.05, 30.025))
    assert point.ra_rate == pytest.approx(0.1 / 600.0)
    assert point.dec_rate == pytest.approx(0.05 / 600.0)
    after = target.point(1000.0 + 2400.0)
    assert (after.ra, after.dec) == pytest.approx((80.4, 30.2))
    with pytest.raises(ValueError):
        SampledTarget("one", comet_samples(0.0)[:1], 50.85, 4.35)


def test_body_target_gives_the_motion_of_the_moon():
    now = datetime.datetime(2026, 11, 12, 22, tzinfo=datetime.timezone.utc)
    point = BodyTarget("moon", 50.85, 4.35, 50.0).point(now.timestamp())
    assert 10 / 86400 < point.ra_rate < 18 / 86400
    with pytest.raises(ValueError):
        BodyTarget("vulcan", 50.85, 4.35, 50.0)


def test_follow_of_a_slow_target_has_no_lead_and_no_wait():
    # A time at which RA 80, Dec 30 is high over Brussels.
    mount = start_comet_follow(rates_ok=True)
    follow = mount._follow
    assert follow is not None and not follow.fast and follow.lead_s == 0.0
    assert mount.move_mount_to_target.call_args.args == pytest.approx((80.0, 30.0))
    mount.now += 12.0
    mount.target_reached = True
    mount.phase()
    mount.phase()
    assert follow.stage == FollowStage.TRACK
    ra_rate, dec_rate = mount.set_track_rates.call_args.args
    assert (ra_rate, dec_rate) == pytest.approx((0.1 / 600.0, 0.05 / 600.0))
    assert mount.status_text() == "Following"

    # An arrow moves a slow target by a fixed angle.
    mount.command({"type": "manual_movement", "offset": (0.0, 1.0), "step_size": 0.1})
    point = follow.point(mount.now)
    base = follow.target.point(mount.now)
    assert point.dec == pytest.approx(base.dec)
    assert (point.ra - base.ra) * math.cos(math.radians(base.dec)) == (
        pytest.approx(0.1, abs=1e-3)
    )


def test_slow_target_without_custom_rates_gets_a_goto_after_a_small_motion():
    mount = start_comet_follow(rates_ok=False)
    follow = mount._follow
    mount.target_reached = True
    mount.phase()
    mount.phase()
    assert follow.stage == FollowStage.PASS
    gotos = mount.move_mount_to_target.call_count
    mount.now += 30.0
    mount.phase()
    assert mount.move_mount_to_target.call_count == gotos
    # After two minutes the comet is 0.02 degrees away: a new goto.
    mount.now += 120.0
    mount.phase()
    assert mount.move_mount_to_target.call_count == gotos + 1


SIDEREAL_DEG_S = target_follow.SIDEREAL_DEG_PER_DAY / 86400.0


def geostationary_samples(start: float) -> list:
    """A target fixed in alt-az: the RA grows at the sidereal rate."""
    return [
        (start + 600.0 * i, 80.0 + SIDEREAL_DEG_S * 600.0 * i, 5.0) for i in range(4)
    ]


def test_ground_fixed_finds_a_geostationary_target():
    geo = target_follow.FollowPoint(80.0, 5.0, SIDEREAL_DEG_S, 0.0, 30.0)
    assert target_follow.ground_fixed(geo)
    drifting = target_follow.FollowPoint(80.0, 5.0, SIDEREAL_DEG_S, 0.001, 30.0)
    assert not target_follow.ground_fixed(drifting)
    star = target_follow.FollowPoint(80.0, 5.0, 0.0, 0.0, 30.0)
    assert not target_follow.ground_fixed(star)


def test_geostationary_follow_without_custom_rates_turns_tracking_off():
    now = high_time(80.0, 5.0)
    command = samples_command("ASTRA 1KR", geostationary_samples(now))
    mount = start_follow(now, rates_ok=False, command=command)
    mount.set_tracking = Mock(return_value=True)
    follow = mount._follow
    mount.target_reached = True
    mount.phase()
    mount.phase()
    assert follow.stage == FollowStage.PASS
    mount.set_tracking.assert_called_once_with(False)
    # With tracking off the mount stays on the target: no new goto.
    start = follow.point(mount.now)
    mount.current_ra, mount.current_dec = start.ra, start.dec
    gotos = mount.move_mount_to_target.call_count
    for _step in range(10):
        mount.now += 30.0
        mount.current_ra = (mount.current_ra + SIDEREAL_DEG_S * 30.0) % 360.0
        mount.phase()
    assert mount.move_mount_to_target.call_count == gotos
    mount.command({"type": "stop_movement"})
    assert mount.set_tracking.call_args_list[-1].args == (True,)


def test_geostationary_follow_turns_tracking_off_after_each_goto():
    """Many drivers track again at the end of a goto. The follow turns
    tracking off again after each new aim, not only after the first."""
    now = high_time(80.0, 5.0)
    command = samples_command("ASTRA 1KR", geostationary_samples(now))
    mount = start_follow(now, rates_ok=False, command=command)
    mount.set_tracking = Mock(return_value=True)
    follow = mount._follow
    mount.target_reached = True
    mount.phase()
    mount.phase()
    assert follow.stage == FollowStage.PASS
    assert mount.set_tracking.call_args_list == [((False,),)]
    # A new aim, and the end of its goto.
    mount._follow_aim(mount.now)
    assert follow.stage == FollowStage.AIM
    mount.target_reached = True
    mount.phase()
    mount.now = follow.aim_time + 0.1
    mount.phase()
    assert follow.stage == FollowStage.PASS
    assert mount.set_tracking.call_args_list == [((False,),), ((False,),)]
    # More pass steps without a goto send nothing.
    mount.phase()
    assert mount.set_tracking.call_count == 2


def test_comet_follow_without_custom_rates_keeps_tracking():
    mount = start_comet_follow(rates_ok=False)
    mount.set_tracking = Mock(return_value=True)
    mount.target_reached = True
    mount.phase()
    mount.phase()
    mount.set_tracking.assert_not_called()


def untracked(mount: FakeMount) -> FakeMount:
    """The mount with the tracking setting off and a tracking switch."""
    mount.tracking_enabled = Mock(return_value=False)
    mount.can_set_tracking = Mock(return_value=True)
    mount.set_tracking = Mock(return_value=True)
    return mount


def test_a_follow_with_tracking_off_tracks_and_restores_the_setting():
    now = high_time(80.0, 30.0)
    mount = untracked(FakeMount(rates_ok=True))
    mount.now = now
    mount.command(samples_command("C/2026 A1", comet_samples(now)))
    assert mount._follow is not None
    # Custom rates need tracking on.
    mount.set_tracking.assert_called_once_with(True)
    mount.command({"type": "stop_movement"})
    assert mount._follow is None
    assert mount.set_tracking.call_args_list[-1].args == (False,)


def test_a_ground_fixed_follow_ends_with_the_tracking_setting():
    now = high_time(80.0, 5.0)
    mount = untracked(FakeMount(rates_ok=False))
    mount.now = now
    mount.command(samples_command("ASTRA 1KR", geostationary_samples(now)))
    mount.target_reached = True
    mount.phase()
    mount.phase()
    assert [c.args for c in mount.set_tracking.call_args_list] == [(True,), (False,)]
    mount.command({"type": "stop_movement"})
    assert mount.set_tracking.call_args_list[-1].args == (False,)
    # With the setting on, the end turns tracking on again.
    mount = start_follow(
        now,
        rates_ok=False,
        command=samples_command("ASTRA 1KR", geostationary_samples(now)),
    )
    mount.set_tracking = Mock(return_value=True)
    mount.target_reached = True
    mount.phase()
    mount.phase()
    mount.command({"type": "stop_movement"})
    assert mount.set_tracking.call_args_list[-1].args == (True,)


def test_a_tracking_change_during_a_follow_waits_for_its_end():
    mount = start_comet_follow(rates_ok=True)
    mount.set_tracking = Mock(return_value=True)
    mount.apply_tracking = Mock(return_value=True)
    mount.tracking_enabled = Mock(return_value=False)
    mount.can_set_tracking = Mock(return_value=True)
    mount.tracking_setting_changed()
    mount.apply_tracking.assert_not_called()
    mount.set_tracking.assert_not_called()
    mount.command({"type": "stop_movement"})
    mount.set_tracking.assert_called_once_with(False)


def test_no_track_switch_at_the_slew_ends_of_a_follow():
    mount = untracked(start_comet_follow(rates_ok=False))
    mount.slew_active = Mock(return_value=True)
    mount.check_tracking()
    mount.slew_active.return_value = False
    mount.check_tracking()
    mount.set_tracking.assert_not_called()


def test_tracking_on_applies_the_track_rate():
    mount = FakeMount()
    mount.send_tracking_setting = Mock(return_value=True)
    mount.can_set_tracking = Mock(return_value=True)
    mount.track_rate = track_rates.LUNAR
    mount.tracking_setting_changed()
    mount.apply_track_rate.assert_called_once_with(track_rates.LUNAR)
    assert mount.track_rate == track_rates.LUNAR
    mount.notify.assert_called_with("Tracking on")
    # Off: no track rate.
    mount.apply_track_rate.reset_mock()
    mount.tracking_enabled = Mock(return_value=False)
    mount.tracking_setting_changed()
    mount.apply_track_rate.assert_not_called()
    mount.notify.assert_called_with("Tracking off")
    # The sidereal rate too, when the mount does not report it.
    mount.track_rate = track_rates.SIDEREAL
    mount.tracking_enabled.return_value = True
    mount.tracking_setting_changed()
    mount.apply_track_rate.assert_called_once_with(track_rates.SIDEREAL)
    # A mount that reports the rate gets nothing.
    mount.apply_track_rate.reset_mock()
    mount.reported_track_rate = Mock(return_value=track_rates.SIDEREAL)
    mount.tracking_setting_changed()
    mount.apply_track_rate.assert_not_called()


def test_the_altitude_of_a_corrected_point_is_at_the_corrected_position():
    """The altitude limit is for the place where the mount points."""
    now = high_time(60.0, 30.0)
    target = SampledTarget("FAST", fast_samples(now), LOCATION.lat, LOCATION.lon)
    follow = TargetFollow(target, now)
    plain = follow.point(now)
    # The target is on the meridian: 4° south is 4° lower.
    follow.nudge(-4.0, 0.0, now)
    corrected = follow.point(now)
    assert corrected.dec == pytest.approx(plain.dec - 4.0)
    assert corrected.alt == pytest.approx(plain.alt - 4.0, abs=0.1)


def test_the_altitude_of_a_corrected_satellite_is_at_the_corrected_position():
    now = iss_pass().culmination.timestamp()
    follow = TargetFollow(iss_target(), now)
    plain = follow.point(now)
    # At the culmination the track is level: across the track is up or down.
    follow.cross_deg = 3.0
    corrected = follow.point(now)
    alt, _az = FastAltAz(LOCATION.lat, LOCATION.lon, utc(now)).radec_to_altaz(
        corrected.ra, corrected.dec, alt_only=True
    )
    assert corrected.alt == pytest.approx(alt, abs=0.01)
    assert abs(corrected.alt - plain.alt) > 1.0


def test_a_follow_checks_the_rate_signs_at_each_step_of_its_track():
    mount = start_tracking(iss_pass().culmination.timestamp() - 90.0)
    mount.check_track_rate_signs = Mock()
    sends = mount.set_track_rates.call_count
    # A step before the next rate update is due.
    mount.now += 0.01
    mount.phase()
    assert mount.set_track_rates.call_count == sends
    mount.check_track_rate_signs.assert_called_once()


def test_a_follow_far_off_its_satellite_checks_the_rate_signs_before_the_new_aim():
    """A wrong rate sign moves the mount away from a fast satellite. The
    new aim ends the custom tracking, so the check comes before it."""
    mount = start_tracking(iss_pass().culmination.timestamp() - 90.0)
    calls = Mock()
    mount.check_track_rate_signs = calls.check
    calls.attach_mock(mount.move_mount_to_target, "goto")
    # The next rate update is due, and the mount is 2° off the satellite.
    mount.now += 1.1
    point = mount._follow.point(mount.now)
    mount.current_ra, mount.current_dec = (point.ra + 2.0) % 360, point.dec
    mount.phase()
    assert mount._follow.stage == FollowStage.AIM
    assert [name for name, _args, _kwargs in calls.mock_calls] == ["check", "goto"]


def test_no_rate_sign_check_before_the_track():
    mount = start_follow(iss_pass().culmination.timestamp() - 90.0)
    mount.check_track_rate_signs = Mock()
    mount.now += 1.0
    mount.phase()
    assert mount._follow.stage == FollowStage.AIM
    mount.check_track_rate_signs.assert_not_called()


def test_the_end_of_the_process_ends_a_follow():
    mount = start_tracking(iss_pass().culmination.timestamp() - 90.0)
    mount.restore_sidereal_tracking.reset_mock()
    mount.shutdown()
    assert mount._follow is None
    mount.restore_sidereal_tracking.assert_called_once()


def test_the_end_of_the_process_stores_the_corrected_elements(tmp_path):
    mount = start_tracking(iss_pass().culmination.timestamp() - 90.0)
    mount._follow.nudge(0.5, 0.5, mount.now)
    assert mount._follow.corrected_elements() is not None
    mount.shutdown()
    assert mount._follow is None
    stored = satellites.load_corrected_elements(tmp_path)
    assert [elements.norad_id for elements in stored] == [iss_elements().norad_id]


def test_the_status_of_a_follow_does_not_say_tracking_off():
    """A follow tracks, also with the tracking setting off."""
    now = high_time(80.0, 30.0)
    mount = untracked(FakeMount(rates_ok=True))
    assert mount.mount_status().tracking_off
    mount.now = now
    mount.command(samples_command("C/2026 A1", comet_samples(now)))
    assert mount._follow is not None
    assert not mount.mount_status().tracking_off
    mount.command({"type": "stop_movement"})
    assert mount.mount_status().tracking_off


def test_a_follow_command_for_a_mount_without_connection_is_refused():
    mount = FakeMount(rates_ok=True)
    mount.mount_connected = Mock(return_value=False)
    mount.now = iss_pass().culmination.timestamp() - 60.0
    mount.command(follow_command())
    assert mount._follow is None
    mount.move_mount_to_target.assert_not_called()
    assert console_messages(mount) == [["WARNING", "Mount not connected"]]


def test_bad_follow_command_is_refused():
    mount = FakeMount(rates_ok=True)
    mount.command({"type": "follow_target", "kind": "ufo"})
    assert mount._follow is None
    assert mount.console_queue.get_nowait() == ["WARNING", "Bad target data"]


def high_time(ra: float, dec: float) -> float:
    """A unix time at which this position is on the meridian of LOCATION."""
    start = 1_800_000_000.0
    return max(
        (start + 600.0 * step for step in range(144)),
        key=lambda t: FastAltAz(LOCATION.lat, LOCATION.lon, utc(t)).radec_to_altaz(
            ra, dec, alt_only=True
        )[0],
    )


# -- meet point -------------------------------------------------------------


def utc(unix_time: float) -> datetime.datetime:
    return datetime.datetime.fromtimestamp(unix_time, datetime.timezone.utc)


def fake_pass(rise: float, visible_start=None) -> satellites.SatPass:
    return satellites.SatPass(
        rise=utc(rise),
        culmination=utc(rise + 120.0),
        set=utc(rise + 240.0),
        rise_az=270.0,
        max_alt=60.0,
        max_alt_az=0.0,
        set_az=90.0,
        visible_start=None if visible_start is None else utc(visible_start),
        visible_end=None if visible_start is None else utc(rise + 200.0),
    )


def meet_start() -> float:
    """Ten minutes before the culmination of the high pass: the ISS is
    below the horizon."""
    return iss_pass().culmination.timestamp() - 600.0


def test_meet_is_the_first_visible_time_of_the_pass(monkeypatch):
    now = meet_start()
    calls = []

    def passes(sat, topos, start, hours, min_alt):
        calls.append((start, hours, min_alt))
        return [fake_pass(now + 300.0, visible_start=now + 360.0)]

    monkeypatch.setattr(satellites, "find_passes", passes)
    meet = find_meet(now)
    assert meet is not None and meet.time == pytest.approx(now + 360.0)
    assert calls == [
        (
            utc(now),
            target_follow.MEET_SEARCH_MINUTES / 60.0,
            target_follow.MEET_ALT_DEG,
        )
    ]
    alt, az = iss_target().alt_az(now + 360.0)
    assert (meet.alt, meet.az) == pytest.approx((alt, az))


def test_meet_without_a_visible_part_is_at_the_meet_altitude(monkeypatch):
    now = meet_start()
    monkeypatch.setattr(
        satellites, "find_passes", lambda *args, **kwargs: [fake_pass(now + 300.0)]
    )
    meet = find_meet(now)
    assert meet is not None and meet.time == pytest.approx(now + 300.0)


def test_no_meet_without_a_pass_or_with_a_pass_now(monkeypatch):
    now = meet_start()
    monkeypatch.setattr(satellites, "find_passes", lambda *args, **kwargs: [])
    assert find_meet(now) is None
    monkeypatch.setattr(
        satellites, "find_passes", lambda *args, **kwargs: [fake_pass(now)]
    )
    assert find_meet(now) is None


def test_meet_of_the_fixture_passes():
    # A pass in the Earth shadow: the meet is where the ISS reaches 20°.
    meet = find_meet(meet_start())
    assert meet is not None
    assert meet.alt == pytest.approx(target_follow.MEET_ALT_DEG, abs=0.2)
    assert meet.time == pytest.approx(
        iss_pass().culmination.timestamp() - 133.0, abs=5.0
    )
    # A visible pass in the evening twilight.
    element = iss_elements()
    sat = satellites.TrackedSatellite.from_elements(element)
    topos = wgs84.latlon(LOCATION.lat, LOCATION.lon, LOCATION.altitude)
    visible = [
        item
        for item in satellites.find_passes(
            sat, topos, element.epoch, hours=96, min_alt=target_follow.MEET_ALT_DEG
        )
        if item.visible
    ][0]
    start = visible.rise.timestamp() - 600.0
    meet = find_meet(start)
    assert meet is not None
    assert meet.time == pytest.approx(visible.visible_start.timestamp(), abs=1.0)
    assert meet.alt >= target_follow.MEET_ALT_DEG - 0.2


def find_meet(now: float) -> Optional[target_follow.MeetPoint]:
    """The meet point of the ISS in the default wait from ``now``."""
    target = iss_target()
    item = target_follow.find_pass(target, now, target_follow.MEET_SEARCH_MINUTES)
    return None if item is None else target_follow.meet_point(target, item)


def test_follow_below_the_horizon_slews_to_the_meet_point():
    mount = start_follow(meet_start())
    follow = mount._follow
    assert follow is not None and follow.meet is not None
    meet_time = follow.meet.time
    assert meet_time - mount.now == pytest.approx(467.0, abs=5.0)
    aim_ra, aim_dec = mount.move_mount_to_target.call_args.args
    expected = follow.point(meet_time)
    assert (aim_ra, aim_dec) == pytest.approx((expected.ra, expected.dec))
    assert follow.aim_time == meet_time
    assert mount.status_text() == "Follow slew"

    # The slew ends. The mount waits with the sidereal tracking.
    mount.now += 30.0
    mount.target_reached = True
    mount.current_ra, mount.current_dec = aim_ra, aim_dec
    mount.phase()
    assert follow.stage == FollowStage.WAIT
    seconds = math.ceil(meet_time - mount.now)
    minutes, rest = divmod(seconds, 60)
    compass = satellites.compass(follow.meet.az)
    assert mount.status_text() == f"Meet {minutes}:{rest:02d} 20°{compass}"
    mount.set_track_rates.assert_not_called()

    # The ISS is below the horizon during the wait: the follow stays.
    for _step in range(15):
        mount.now += 20.0
        mount.phase()
        assert mount._follow is follow
    assert mount.move_mount_to_target.call_count == 1
    assert mount.status_text().startswith("Meet 2:")


def test_meet_text_format():
    meet = target_follow.MeetPoint(0.0, 20.4, 135.0)
    assert meet_text(133.0, meet) == "Meet 2:13 20°SE"
    assert meet_text(0.4, meet) == "Meet 0:01 20°SE"


def wait_at_meet(mount: FakeMount) -> TargetFollow:
    follow = mount._follow
    mount.now += 30.0
    mount.target_reached = True
    mount.current_ra, mount.current_dec = mount.move_mount_to_target.call_args.args
    mount.phase()
    assert follow.stage == FollowStage.WAIT
    return follow


def test_without_input_the_follow_tracks_at_the_meet_time():
    mount = start_follow(meet_start())
    follow = wait_at_meet(mount)
    mount.now = follow.meet.time + 0.1
    mount.phase()
    assert follow.stage == FollowStage.TRACK
    point = follow.point(mount.now)
    assert mount.set_track_rates.call_args.args == pytest.approx(
        (point.ra_rate, point.dec_rate)
    )
    assert point.alt == pytest.approx(target_follow.MEET_ALT_DEG, abs=0.5)
    assert mount.status_text() == "Following"


def test_without_custom_rates_the_follow_passes_at_the_meet_time():
    mount = start_follow(meet_start(), rates_ok=False)
    follow = wait_at_meet(mount)
    mount.now = follow.meet.time + 0.1
    mount.phase()
    assert follow.stage == FollowStage.PASS
    mount.now += 10.0
    mount.phase()
    assert follow.stage == FollowStage.AIM
    assert follow.aim_time == pytest.approx(mount.now + follow.lead_s)


def test_click_before_the_meet_time_says_i_see_it():
    mount = start_follow(meet_start())
    follow = wait_at_meet(mount)
    meet_time = follow.meet.time
    aim_ra, aim_dec = follow.aim_ra, follow.aim_dec
    mount.now = meet_time - 40.0
    mount.command({"type": "manual_movement", "offset": (0.0, 1.0), "step_size": 0.5})
    # The offset is the 40 s, and a small part for the Earth rotation.
    assert follow.time_offset_s == pytest.approx(40.0, abs=3.0)
    assert follow.meet is None and not follow.meet_pending(mount.now)
    # The satellite is at the meet point now, and the mount tracks at once.
    point = follow.point(mount.now)
    assert angular_distance(point.ra, point.dec, aim_ra, aim_dec) < 0.005
    assert follow.stage == FollowStage.TRACK
    assert mount.set_track_rates.call_args.args == pytest.approx(
        (point.ra_rate, point.dec_rate)
    )
    # The confirmation goes to the screen as a CONFIRM message. The main
    # loop shows it on the mount page too, for 2 s.
    seen = f"Seen {follow.time_offset_s:+.1f}s"
    messages = console_messages(mount)
    assert ["CONFIRM", seen] in messages
    menu_manager = Mock()
    menu_manager.stack = [Mock(shows_mount_status=True)]
    for message in messages:
        show_status_message(menu_manager, Mock(), message)
    menu_manager.message.assert_called_once_with(seen, 2.0)
    assert mount.status_text() == f"Follow {follow.time_offset_s:+.1f}s"

    # The next arrow corrects the path as before.
    offset = follow.time_offset_s
    mount.now += 1.0
    mount.command({"type": "manual_movement", "offset": (1.0, 0.0), "step_size": 0.2})
    assert follow.time_offset_s != pytest.approx(offset)
    assert follow.stage == FollowStage.TRACK


def test_held_arrow_at_the_meet_point_also_says_i_see_it():
    mount = start_follow(meet_start())
    follow = wait_at_meet(mount)
    mount.now = follow.meet.time - 10.0
    mount.command({"type": "motion_start", "north": 1.0, "east": 0.0})
    offset = follow.time_offset_s
    assert offset == pytest.approx(10.0, abs=1.0)
    assert mount._follow_motion is None
    assert follow.stage == FollowStage.TRACK
    mount.now += 1.0
    mount.phase()
    mount.command({"type": "motion_stop"})
    assert follow.time_offset_s == offset


def test_click_long_before_the_meet_time_is_refused():
    mount = start_follow(meet_start())
    follow = wait_at_meet(mount)
    mount.now = follow.meet.time - target_follow.MAX_TIME_OFFSET_S - 10.0
    mount.command({"type": "manual_movement", "offset": (0.0, 1.0), "step_size": 0.5})
    assert mount.console_queue.get_nowait() == ["WARNING", "Too early"]
    assert follow.time_offset_s == 0.0
    assert follow.stage == FollowStage.WAIT and follow.meet is not None
    # A click inside the limit works.
    mount.now = follow.meet.time - target_follow.MAX_TIME_OFFSET_S + 1.0
    mount.command({"type": "manual_movement", "offset": (0.0, 1.0), "step_size": 0.5})
    assert 100.0 < follow.time_offset_s <= target_follow.MAX_TIME_OFFSET_S
    assert follow.stage == FollowStage.TRACK


def test_click_after_the_meet_time_corrects_the_path():
    mount = start_follow(meet_start())
    follow = wait_at_meet(mount)
    mount.now = follow.meet.time + 0.1
    mount.phase()
    assert follow.stage == FollowStage.TRACK
    mount.now += 1.0
    point = follow.point(mount.now)
    cos_dec = math.cos(math.radians(point.dec))
    # 3 s of motion along the track.
    north, east = 3.0 * point.dec_rate, 3.0 * point.ra_rate * cos_dec
    mount.command({"type": "manual_movement", "offset": (north, east), "step_size": 1})
    assert follow.time_offset_s == pytest.approx(3.0, abs=0.05)
    assert all(kind != "CONFIRM" for kind, _text in console_messages(mount))


def test_click_at_the_meet_point_stores_corrected_elements(tmp_path):
    mount = start_follow(meet_start())
    follow = wait_at_meet(mount)
    meet_time = follow.meet.time
    aim_ra, aim_dec = follow.aim_ra, follow.aim_dec
    mount.now = meet_time - 25.0
    mount.command({"type": "manual_movement", "offset": (0.0, 1.0), "step_size": 0.5})
    mount.command({"type": "stop_movement"})
    stored = satellites.load_corrected_elements(tmp_path)
    assert len(stored) == 1
    # The stored elements have the time offset of the click.
    offset = follow.time_offset_s
    assert offset == pytest.approx(25.0, abs=2.0)
    shifted = target_follow.shift_elements(iss_elements(), offset)
    assert stored[0].line2 == shifted.line2
    # They put the ISS near the meet point at the click. The rest is the
    # correction across the track, which is not in the elements.
    corrected = SatelliteTarget(stored[0], LOCATION.lat, LOCATION.lon, 50.0)
    point = corrected.point(meet_time - 25.0)
    assert angular_distance(point.ra, point.dec, aim_ra, aim_dec) < 0.3


def test_new_pointing_offset_gives_a_goto_before_the_meet_time():
    mount = start_follow(meet_start())
    follow = wait_at_meet(mount)
    meet_time = follow.meet.time
    # No new offset: no goto before the meet time.
    mount.now = meet_time - target_follow.MEET_REFRESH_S + 1.0
    mount.phase()
    assert mount.move_mount_to_target.call_count == 1

    mount = start_follow(meet_start())
    follow = wait_at_meet(mount)
    aim_ra, aim_dec = mount.move_mount_to_target.call_args.args
    # A plate solve during the wait found an offset of 0.3° in Dec.
    mount._follow_offset = (0.0, 0.3)
    mount.now = meet_time - 60.0
    mount.phase()
    assert mount.move_mount_to_target.call_count == 1
    mount.now = meet_time - target_follow.MEET_REFRESH_S + 1.0
    mount.phase()
    assert mount.move_mount_to_target.call_count == 2
    goto_ra, goto_dec = mount.move_mount_to_target.call_args.args
    assert (goto_ra, goto_dec) == pytest.approx((aim_ra, aim_dec - 0.3))
    assert follow.aim_time == meet_time
    # The short slew ends: the wait goes on, with no other goto.
    mount.now += 3.0
    mount.target_reached = True
    mount.phase()
    assert follow.stage == FollowStage.WAIT
    mount.now += 1.0
    mount.phase()
    assert mount.move_mount_to_target.call_count == 2
    assert mount.status_text().startswith("Meet 0:")


def test_satellite_past_its_meet_point_follows_at_once():
    # High in the sky: as before, a goto ahead by the lead.
    mount = start_follow(iss_pass().culmination.timestamp() - 120.0)
    follow = mount._follow
    assert follow.meet is None
    assert follow.aim_time == mount.now + target_follow.DEFAULT_LEAD_S
    # Low and going down after the pass: no meet point, a follow at once.
    mount = FakeMount(rates_ok=True)
    mount.now = iss_pass().culmination.timestamp() + 160.0
    alt = iss_target().point(mount.now).alt
    assert target_follow.MIN_ALT_DEG < alt < target_follow.MEET_ALT_DEG
    mount.command(follow_command())
    follow = mount._follow
    assert follow is not None and follow.meet is None
    assert follow.aim_time == mount.now + target_follow.DEFAULT_LEAD_S


def test_next_pass_text_in_the_local_time():
    rise = datetime.datetime(2026, 11, 14, 20, 43, tzinfo=datetime.timezone.utc)
    now = rise.timestamp() - (2 * 3600 + 5 * 60)
    item = fake_pass(rise.timestamp())
    item.max_alt, item.max_alt_az = 38.4, 135.0
    text = next_pass_text(item, now, "Europe/Brussels")
    assert text == "Next pass 21:43\nin 2h05\nmax 38° SE"
    # The meet time of a pass with a visible part is its visible start.
    item = fake_pass(rise.timestamp(), visible_start=rise.timestamp() + 120.0)
    text = next_pass_text(item, now, "UTC")
    assert text.split("\n")[:2] == ["Next pass 20:45", "in 2h07"]
    # Less than an hour.
    text = next_pass_text(item, rise.timestamp() - 45 * 60.0, "No/Zone")
    assert text.split("\n")[:2] == ["Next pass 20:45", "in 47 min"]
    assert next_pass_text(None, now, "UTC") == "No pass in 24 h"


def test_no_pass_in_24_hours(monkeypatch):
    start = meet_start()
    calls = []

    def passes(sat, topos, start, hours, min_alt):
        calls.append(hours)
        return []

    monkeypatch.setattr(satellites, "find_passes", passes)
    mount = start_follow(start)
    assert mount._follow is None
    mount.move_mount_to_target.assert_not_called()
    assert mount.console_queue.get_nowait() == ["WARNING", "No pass in 24 h"]
    # The wait first, then the hours of the next pass text.
    assert calls == [
        target_follow.MEET_SEARCH_MINUTES / 60.0,
        target_follow.NEXT_PASS_HOURS,
    ]


def test_a_meet_in_the_wait_needs_one_short_search(monkeypatch):
    start = meet_start()
    calls = []

    def passes(sat, topos, start_dt, hours, min_alt):
        calls.append(hours)
        return [fake_pass(start + 300.0)]

    monkeypatch.setattr(satellites, "find_passes", passes)
    mount = start_follow(start)
    assert mount._follow is not None
    assert mount._follow.meet.time == pytest.approx(start + 300.0)
    assert calls == [target_follow.MEET_SEARCH_MINUTES / 60.0]


def test_a_pass_at_the_end_of_the_wait_gets_the_long_search(monkeypatch):
    start = meet_start()
    wait_end = start + target_follow.MEET_SEARCH_MINUTES * 60.0
    calls = []

    def passes(sat, topos, start_dt, hours, min_alt):
        calls.append(hours)
        if hours < target_follow.NEXT_PASS_HOURS:
            # The pass is cut at the end of the window.
            item = fake_pass(wait_end - 60.0)
            return [dataclasses.replace(item, set=utc(wait_end))]
        # Its visible part starts after the wait.
        return [fake_pass(wait_end - 60.0, visible_start=wait_end + 30.0)]

    monkeypatch.setattr(satellites, "find_passes", passes)
    mount = start_follow(start)
    assert calls == [
        target_follow.MEET_SEARCH_MINUTES / 60.0,
        target_follow.NEXT_PASS_HOURS,
    ]
    assert mount._follow is None
    kind, text = mount.console_queue.get_nowait()
    assert kind == "WARNING" and text.startswith("Next pass")


def test_max_wait_setting_decides_on_the_meet(monkeypatch):
    start = meet_start()
    monkeypatch.setattr(
        satellites,
        "find_passes",
        lambda *args, **kwargs: [fake_pass(start + 20 * 60.0)],
    )
    # 15 min: the pass in 20 min is too late. The PiFinder tells it.
    mount = FakeMount(rates_ok=True)
    mount.max_wait_min = 15.0
    mount.now = start
    mount.command(follow_command())
    assert mount._follow is None
    mount.move_mount_to_target.assert_not_called()
    kind, text = mount.console_queue.get_nowait()
    assert kind == "WARNING"
    assert text.split("\n")[1] == "in 20 min"
    # 30 min, the default: the mount waits at the meet point.
    mount = FakeMount(rates_ok=True)
    assert mount.max_wait_min == target_follow.MEET_SEARCH_MINUTES
    mount.now = start
    mount.command(follow_command())
    assert mount._follow is not None
    assert mount._follow.meet.time == pytest.approx(start + 20 * 60.0)
    mount.move_mount_to_target.assert_called_once()


# -- meet altitude and the altitude limit -----------------------------------


def limited_follow(
    limit: Optional[float], connected: bool = True, now: Optional[float] = None
) -> FakeMount:
    """A mount with this altitude limit that starts a follow of the ISS at
    ``now``. The default is ten minutes before its high pass: the ISS is
    below the horizon."""
    mount = FakeMount(rates_ok=True)
    mount.altitude_limit = Mock(return_value=limit)
    mount.mount_connected = Mock(return_value=connected)
    mount.now = meet_start() if now is None else now
    mount.command(follow_command())
    return mount


def confirms(mount: FakeMount) -> list:
    return [text for kind, text in console_messages(mount) if kind == "CONFIRM"]


def test_meet_altitude_from_the_limit():
    assert target_follow.meet_altitude(None) == target_follow.MEET_ALT_DEG
    assert target_follow.meet_altitude(15.0) == target_follow.MEET_ALT_DEG
    assert target_follow.meet_altitude(20.0) == 21.0
    assert target_follow.meet_altitude(30.0) == 31.0


@pytest.mark.parametrize(
    "limit", [None, 0.0, 15.0], ids=["limit off", "limit 0", "limit below the meet"]
)
def test_meet_at_the_normal_altitude(limit):
    mount = limited_follow(limit)
    follow = mount._follow
    assert follow is not None and follow.meet is not None
    assert follow.meet.alt == pytest.approx(target_follow.MEET_ALT_DEG, abs=0.3)
    mount.move_mount_to_target.assert_called_once()
    assert confirms(mount) == []


def test_no_connected_mount_keeps_the_normal_meet_altitude():
    mount = limited_follow(30.0, connected=False)
    assert mount.meet_altitude() == target_follow.MEET_ALT_DEG
    # A mount without a connection refuses the follow command itself.
    assert mount._follow is None
    mount.move_mount_to_target.assert_not_called()
    assert console_messages(mount) == [["WARNING", "Mount not connected"]]


def test_limit_above_the_meet_altitude_raises_it():
    mount = limited_follow(30.0)
    follow = mount._follow
    assert follow is not None and follow.meet is not None
    # The meet is at the limit plus the margin, so the goto is not refused.
    assert follow.meet.alt == pytest.approx(31.0, abs=0.3)
    mount.move_mount_to_target.assert_called_once()
    aim_ra, aim_dec = mount.move_mount_to_target.call_args.args
    expected = follow.point(follow.meet.time)
    assert (aim_ra, aim_dec) == pytest.approx((expected.ra, expected.dec))
    assert expected.alt > 30.0
    # One message at the start, in two short lines, on every screen.
    text = "Meet 31°\nAltitude limit"
    assert confirms(mount) == [text]
    assert all(len(line) <= 16 for line in text.split("\n"))
    menu_manager = Mock()
    menu_manager.stack = [Mock(shows_mount_status=True)]
    show_status_message(menu_manager, Mock(), ["CONFIRM", text])
    menu_manager.message.assert_called_once_with(text, 2.0)

    # The wait shows the raised altitude, and no message comes again.
    follow = wait_at_meet(mount)
    assert mount.status_text().startswith("Meet ")
    assert mount.status_text().split(" ")[2].startswith("31°")
    for _step in range(5):
        mount.now += 20.0
        mount.phase()
    mount.now = follow.meet.time + 0.1
    mount.phase()
    assert follow.stage == FollowStage.TRACK
    assert follow.point(mount.now).alt > 30.0
    assert mount._follow is follow
    assert mount.move_mount_to_target.call_count == 1
    assert confirms(mount) == []


def test_limit_20_raises_the_meet_to_21():
    mount = limited_follow(20.0)
    follow = mount._follow
    assert follow is not None and follow.meet is not None
    assert follow.meet.alt == pytest.approx(21.0, abs=0.3)
    assert confirms(mount) == ["Meet 21°\nAltitude limit"]


def test_pass_lower_than_the_raised_meet_altitude_gets_no_follow(monkeypatch):
    start = meet_start()
    searched = []

    def passes(sat, topos, start_dt, hours, min_alt):
        # The pass reaches 25°: above the normal meet altitude only.
        searched.append(min_alt)
        return [fake_pass(start + 300.0)] if min_alt <= 25.0 else []

    monkeypatch.setattr(satellites, "find_passes", passes)
    mount = limited_follow(30.0)
    assert mount._follow is None
    mount.move_mount_to_target.assert_not_called()
    assert set(searched) == {31.0}
    assert console_messages(mount) == [["WARNING", "No pass in 24 h"]]


def test_satellite_going_down_below_the_raised_meet_altitude_gets_no_follow():
    # Without a limit this satellite gets a follow at once (see
    # test_satellite_past_its_meet_point_follows_at_once).
    mount = FakeMount(rates_ok=True)
    mount.altitude_limit = Mock(return_value=30.0)
    mount.now = iss_pass().culmination.timestamp() + 160.0
    alt = iss_target().point(mount.now).alt
    assert target_follow.MIN_ALT_DEG < alt < 31.0
    mount.command(follow_command())
    assert mount._follow is None
    mount.move_mount_to_target.assert_not_called()
    assert console_messages(mount) == [["WARNING", "Target too low"]]


@pytest.mark.parametrize("before_s", [19.0, 10.0])
def test_satellite_below_the_limit_close_to_the_meet_gets_its_meet_point(before_s):
    limit = 30.0
    assert before_s < target_follow.DEFAULT_LEAD_S
    mount = limited_follow(
        limit, now=limited_follow(limit)._follow.meet.time - before_s
    )
    follow = mount._follow
    assert follow is not None and follow.meet is not None
    assert follow.point(mount.now).alt < limit
    # The pass search finds the meet time to 0.5 s.
    meet_time = follow.meet.time
    assert meet_time - mount.now == pytest.approx(before_s, abs=0.5)
    assert follow.aim_time == meet_time
    assert console_messages(mount) == [["CONFIRM", "Meet 31°\nAltitude limit"]]

    # The satellite is below the limit until the meet time: the follow stays.
    while mount.now + 1.1 < meet_time:
        mount.now += 1.1
        mount.phase()
        assert mount._follow is follow

    # The slew ends after the meet time. The satellite is past the meet
    # point and above the limit: the next goto is ahead of it.
    mount.now = meet_time + 6.0
    mount.target_reached = True
    mount.phase()
    assert mount._follow is follow
    assert mount.move_mount_to_target.call_count == 2
    assert follow.aim_time == mount.now + follow.lead_s
    assert follow.point(follow.aim_time).alt > limit
    assert console_messages(mount) == []


def test_meet_altitude_follows_the_connection_and_the_limit_now():
    mount = FakeMount()
    mount.altitude_limit = Mock(return_value=30.0)
    mount.mount_connected = Mock(return_value=False)
    assert mount.meet_altitude() == target_follow.MEET_ALT_DEG
    # The mount connects: the next follow meets at the raised altitude.
    mount.mount_connected.return_value = True
    assert mount.meet_altitude() == 31.0
    # The limit changes: the next follow uses the new value.
    mount.altitude_limit.return_value = 20.0
    assert mount.meet_altitude() == 21.0
    mount.altitude_limit.return_value = None
    assert mount.meet_altitude() == target_follow.MEET_ALT_DEG
    # The mount disconnects: the normal altitude again.
    mount.altitude_limit.return_value = 30.0
    mount.mount_connected.return_value = False
    assert mount.meet_altitude() == target_follow.MEET_ALT_DEG


def test_connection_change_during_the_wait_keeps_the_meet_point():
    mount = limited_follow(30.0)
    assert confirms(mount) == ["Meet 31°\nAltitude limit"]
    follow = wait_at_meet(mount)
    meet = follow.meet
    for connected in (False, True, False, True):
        mount.mount_connected.return_value = connected
        mount.now += 20.0
        mount.phase()
        assert mount._follow is follow and follow.meet == meet
        assert mount.status_text().split(" ")[2].startswith("31°")
    assert mount.move_mount_to_target.call_count == 1
    assert confirms(mount) == []
    # A new follow after a change of the limit meets at the new altitude,
    # with one new message.
    mount.command({"type": "stop_movement"})
    assert mount._follow is None
    mount.altitude_limit.return_value = 20.0
    mount.now = meet_start()
    mount.command(follow_command())
    assert mount._follow is not None and mount._follow.meet is not None
    assert mount._follow.meet.alt == pytest.approx(21.0, abs=0.3)
    assert confirms(mount) == ["Meet 21°\nAltitude limit"]
