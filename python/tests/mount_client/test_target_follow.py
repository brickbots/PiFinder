"""Follow of a moving target: the plan and the mount control phase, with a
fake mount."""

import datetime
import math
import time
from typing import Optional
from unittest.mock import Mock

import pytest

from PiFinder.mount_client import target_follow
from PiFinder.mount_client import track_rates
from PiFinder.calc_utils import FastAltAz
from PiFinder.keypad import HOLD_START_S
from PiFinder.mount_client.control import MountControlPhases
from PiFinder.mount_client.target_follow import (
    BodyTarget,
    FollowStage,
    SampledTarget,
    TargetFollow,
    angular_distance,
)
from mount_fake import LOCATION, FakeMount

pytestmark = pytest.mark.unit


def utc(unix_time: float) -> datetime.datetime:
    return datetime.datetime.fromtimestamp(unix_time, datetime.timezone.utc)


def high_time(ra: float, dec: float) -> float:
    """A unix time at which this position is on the meridian of LOCATION."""
    start = 1_800_000_000.0
    return max(
        (start + 600.0 * step for step in range(144)),
        key=lambda t: FastAltAz(LOCATION.lat, LOCATION.lon, utc(t)).radec_to_altaz(
            ra, dec, alt_only=True
        )[0],
    )


# A fast target: it crosses the meridian of LOCATION at FAST_T0, high in
# the sky, and moves 0.2 degrees a second east and 0.05 south. It goes down
# in the east.
FAST_RA, FAST_DEC = 60.0, 30.0
FAST_RA_RATE, FAST_DEC_RATE = 0.2, -0.05
FAST_T0 = high_time(FAST_RA, FAST_DEC)


def fast_samples() -> list:
    return [
        (
            FAST_T0 + seconds,
            (FAST_RA + FAST_RA_RATE * seconds) % 360.0,
            FAST_DEC + FAST_DEC_RATE * seconds,
        )
        for seconds in range(-900, 901, 60)
    ]


def fast_target() -> SampledTarget:
    return SampledTarget("FAST", fast_samples(), LOCATION.lat, LOCATION.lon)


def samples_command(name: str, samples: list) -> dict:
    return {
        "type": "follow_target",
        "kind": "samples",
        "name": name,
        "samples": samples,
    }


def follow_command() -> dict:
    return samples_command("FAST", fast_samples())


def low_time(alt: float) -> float:
    """The first time after FAST_T0 at which the fast target is lower than
    ``alt`` degrees."""
    target = fast_target()
    when = FAST_T0
    while target.point(when).alt >= alt:
        when += 5.0
    return when


def start_follow(
    now: float, rates_ok: bool = True, command: Optional[dict] = None
) -> FakeMount:
    """A mount that starts a follow at ``now``, of the fast target by
    default."""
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


def test_lead_learns_the_slew_time():
    start = FAST_T0
    follow = TargetFollow(fast_target(), start)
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
    mount = start_follow(FAST_T0 - 90.0)
    assert mount.state == MountControlPhases.MOUNT_TARGET_FOLLOW
    follow = mount._follow
    assert follow is not None and follow.stage == FollowStage.AIM
    aim_ra, aim_dec = mount.move_mount_to_target.call_args.args
    expected = follow.point(mount.now + target_follow.DEFAULT_LEAD_S)
    assert (aim_ra, aim_dec) == pytest.approx((expected.ra, expected.dec))
    assert mount.status_text() == "Follow slew"

    # The slew ends after 8 s, before the target arrives.
    mount.now += 8.0
    mount.target_reached = True
    mount.phase()
    assert follow.stage == FollowStage.WAIT
    assert mount.status_text().startswith("Follow in")

    # The target arrives: the mount tracks at its rates.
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
    mount = start_follow(FAST_T0 - 90.0)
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
    mount = start_follow(FAST_T0 - 120.0, rates_ok=False)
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
    # Some seconds later the target is past: the next goto ahead.
    mount.now += 10.0
    mount.phase()
    assert mount.move_mount_to_target.call_count == gotos + 1
    assert follow.stage == FollowStage.AIM


def test_follow_ends_when_the_target_sets_or_on_another_command():
    mount = start_follow(FAST_T0)
    mount.now = low_time(target_follow.MIN_ALT_DEG) + 60.0
    mount.phase()
    assert mount._follow is None
    mount.stop_mount.assert_called()
    mount.restore_sidereal_tracking.assert_called()

    mount = start_follow(FAST_T0)
    mount.shared_state.datetime.return_value = None
    mount.command({"type": "set_step_size", "step_size": 0.5})
    assert mount._follow is not None
    mount.command({"type": "stop_movement"})
    assert mount._follow is None


def test_parked_mount_does_not_follow():
    mount = FakeMount()
    mount._parked = True
    mount.now = FAST_T0
    mount.command(follow_command())
    assert mount._follow is None
    mount.move_mount_to_target.assert_not_called()
    assert ["WARNING", "Mount parked"] in console_messages(mount)


def test_follow_goto_below_the_altitude_limit_is_refused():
    mount = FakeMount()
    mount.altitude_limit = Mock(return_value=89.0)
    mount.now = FAST_T0
    mount.command(follow_command())
    assert mount._follow is None
    mount.move_mount_to_target.assert_not_called()
    assert ["WARNING", "Target too low"] in console_messages(mount)


def test_follow_ends_below_the_altitude_limit():
    """A target that goes down below the limit, but not yet below
    MIN_ALT_DEG, ends the follow and stops the mount."""
    limit = 30.0
    mount = FakeMount()
    mount.altitude_limit = Mock(return_value=limit)
    mount.now = FAST_T0
    mount.command(follow_command())
    follow = mount._follow
    assert follow is not None
    low = low_time(limit)
    assert follow.point(low).alt > target_follow.MIN_ALT_DEG
    mount.now = low
    mount.phase()
    assert mount._follow is None
    mount.stop_mount.assert_called()
    assert ["WARNING", "Altitude limit"] in console_messages(mount)


def test_follow_goto_above_the_maximum_altitude_is_refused():
    mount = FakeMount()
    mount.max_altitude = Mock(return_value=1.0)
    mount.now = FAST_T0
    mount.command(follow_command())
    assert mount._follow is None
    mount.move_mount_to_target.assert_not_called()
    assert ["WARNING", "Target too high"] in console_messages(mount)


def test_follow_ends_above_the_maximum_altitude():
    mount = FakeMount()
    mount.now = FAST_T0
    mount.command(follow_command())
    follow = mount._follow
    assert follow is not None
    mount.max_altitude = Mock(return_value=follow.point(FAST_T0).alt - 1.0)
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
    mount.now = FAST_T0 - 60.0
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
    assert follow.offset_north == pytest.approx(0.5)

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
    """A follow of the fast target with a step size of 0.5 degrees."""
    mount = start_follow(FAST_T0 - 60.0)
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
    """A mount that tracks the fast target from ``now``, on the target."""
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


def test_a_press_changes_the_track_rates_in_the_same_loop_pass():
    mount = start_tracking(FAST_T0 - 90.0)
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


def test_a_new_follow_ends_the_running_one():
    """Key 5 on a second moving object during a follow: the first follow
    ends as with a stop."""
    mount = start_follow(FAST_T0 - 60.0)
    first = mount._follow
    mount.command(follow_command())
    assert mount._follow is not None and mount._follow is not first
    mount.restore_sidereal_tracking.assert_called()


@pytest.mark.parametrize(
    "phase",
    [MountControlPhases.MOUNT_INIT_TELESCOPE, MountControlPhases.MOUNT_STOPPED],
)
def test_a_follow_that_loses_its_phase_ends_with_the_tracking_setting(phase):
    """A lost connection or a reconnect (INIT), and a "Goto interrupted" or
    an alert of the driver (STOPPED, from mount_stopped) change the phase.
    The main loop then ends the follow: the tracking setting comes back."""
    now = FAST_T0 - 60.0
    mount = untracked(FakeMount(rates_ok=True))
    mount.now = now
    mount.command(follow_command())
    follow = mount._follow
    assert follow is not None
    mount.set_tracking.assert_called_once_with(True)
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
    # An arrow key now moves the mount, not the path of a follow.
    mount.move_mount_offset = Mock(return_value=True)
    mount.state = MountControlPhases.MOUNT_TRACKING
    mount.command({"type": "manual_movement", "offset": (1.0, 0.0), "step_size": 0.5})
    mount.move_mount_offset.assert_called_once()


def test_a_follow_in_its_phase_goes_on():
    mount = start_follow(FAST_T0 - 60.0)
    follow = mount._follow
    assert mount.state == MountControlPhases.MOUNT_TARGET_FOLLOW
    mount.check_follow_phase()
    assert mount._follow is follow


def test_plate_solve_before_the_pass_gives_a_pointing_offset(monkeypatch):
    mount = start_follow(FAST_T0 - 90.0)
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


def ground_fixed_samples(start: float) -> list:
    """A target fixed in alt-az: the RA grows at the sidereal rate."""
    return [
        (start + 600.0 * i, 80.0 + SIDEREAL_DEG_S * 600.0 * i, 5.0) for i in range(4)
    ]


def test_ground_fixed_finds_a_target_fixed_in_alt_az():
    geo = target_follow.FollowPoint(80.0, 5.0, SIDEREAL_DEG_S, 0.0, 30.0)
    assert target_follow.ground_fixed(geo)
    drifting = target_follow.FollowPoint(80.0, 5.0, SIDEREAL_DEG_S, 0.001, 30.0)
    assert not target_follow.ground_fixed(drifting)
    star = target_follow.FollowPoint(80.0, 5.0, 0.0, 0.0, 30.0)
    assert not target_follow.ground_fixed(star)


def test_ground_fixed_follow_without_custom_rates_turns_tracking_off():
    now = high_time(80.0, 5.0)
    command = samples_command("FIXED", ground_fixed_samples(now))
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


def test_ground_fixed_follow_turns_tracking_off_after_each_goto():
    """Many drivers track again at the end of a goto. The follow turns
    tracking off again after each new aim, not only after the first."""
    now = high_time(80.0, 5.0)
    command = samples_command("FIXED", ground_fixed_samples(now))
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
    mount.command(samples_command("FIXED", ground_fixed_samples(now)))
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
        command=samples_command("FIXED", ground_fixed_samples(now)),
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
    follow = TargetFollow(fast_target(), FAST_T0)
    plain = follow.point(FAST_T0)
    # The target is on the meridian: 4° south is 4° lower.
    follow.nudge(-4.0, 0.0, FAST_T0)
    corrected = follow.point(FAST_T0)
    assert corrected.dec == pytest.approx(plain.dec - 4.0)
    assert corrected.alt == pytest.approx(plain.alt - 4.0, abs=0.1)


def test_a_follow_checks_the_rate_signs_at_each_step_of_its_track():
    mount = start_tracking(FAST_T0 - 90.0)
    mount.check_track_rate_signs = Mock()
    sends = mount.set_track_rates.call_count
    # A step before the next rate update is due.
    mount.now += 0.01
    mount.phase()
    assert mount.set_track_rates.call_count == sends
    mount.check_track_rate_signs.assert_called_once()


def test_no_rate_sign_check_before_the_track():
    mount = start_follow(FAST_T0 - 90.0)
    mount.check_track_rate_signs = Mock()
    mount.now += 1.0
    mount.phase()
    assert mount._follow.stage == FollowStage.AIM
    mount.check_track_rate_signs.assert_not_called()


def test_the_end_of_the_process_ends_a_follow():
    mount = start_tracking(FAST_T0 - 90.0)
    mount.restore_sidereal_tracking.reset_mock()
    mount.shutdown()
    assert mount._follow is None
    mount.restore_sidereal_tracking.assert_called_once()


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
    mount.now = FAST_T0 - 60.0
    mount.command(follow_command())
    assert mount._follow is None
    mount.move_mount_to_target.assert_not_called()
    assert console_messages(mount) == [["WARNING", "Mount not connected"]]


def test_bad_follow_command_is_refused():
    mount = FakeMount(rates_ok=True)
    mount.command({"type": "follow_target", "kind": "ufo"})
    assert mount._follow is None
    assert mount.console_queue.get_nowait() == ["WARNING", "Bad target data"]
