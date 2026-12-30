"""The automatic syncs, the altitude limit and the park of the mount state
machine (mount_client/control.py)."""

import datetime
import math
import time
from queue import Queue
from typing import Optional
from unittest.mock import Mock

import pytest

from PiFinder.mount_client import control
from PiFinder.mount_client.control import (
    GOTO_SYNC_MAX_AGE_S,
    MOVING_COMMANDS,
    MountControlBase,
    MountControlPhases,
)
from PiFinder.state import Location, SharedStateObj

pytestmark = pytest.mark.unit


def _mount(solve=None) -> MountControlBase:
    """A mount whose hardware methods are mocks. ``solve`` is what
    latest_solve returns: (ra, dec, exposure end) or None."""
    mount = MountControlBase(Queue(), Queue(), Mock(spec=SharedStateObj))
    mount.notify = Mock()
    mount.init_mount = Mock(return_value=True)
    mount.sync_mount = Mock(return_value=True)
    mount.stop_mount = Mock(return_value=True)
    mount.move_mount_to_target = Mock(return_value=True)
    mount.move_mount_offset = Mock(return_value=True)
    mount.start_motion = Mock(return_value=True)
    mount.stop_motion = Mock(return_value=True)
    mount.park_mount = Mock(return_value=True)
    mount.unpark_mount = Mock(return_value=True)
    mount.latest_solve = Mock(return_value=solve)
    return mount


def _run(gen) -> None:
    for _step in gen:
        pass


def _warnings(mount) -> list:
    return [m for m in mount.console_queue.queue if m[0] == "WARNING"]


def _connect(mount) -> None:
    mount.state = MountControlPhases.MOUNT_INIT_TELESCOPE
    _run(mount._process_phase())
    assert mount.state == MountControlPhases.MOUNT_TRACKING


class TestSyncAfterInit:
    def test_init_says_connected(self):
        mount = _mount()
        _connect(mount)
        mount.notify.assert_called_with("Mount connected")

    def test_first_solve_after_the_init_syncs_once(self):
        mount = _mount()
        _connect(mount)
        mount.latest_solve.return_value = (10.0, 20.0, time.monotonic() + 1)
        _run(mount._process_phase())
        mount.sync_mount.assert_called_once_with(10.0, 20.0)
        mount.notify.assert_called_with("Mount synced")
        # Only once: the next solve does not sync.
        mount.latest_solve.return_value = (11.0, 21.0, time.monotonic() + 2)
        _run(mount._process_phase())
        mount.sync_mount.assert_called_once()

    def test_a_solve_from_before_the_init_does_not_sync(self):
        mount = _mount((10.0, 20.0, time.monotonic() - 30))
        _connect(mount)
        _run(mount._process_phase())
        mount.sync_mount.assert_not_called()

    def test_no_sync_while_the_mount_moves(self):
        mount = _mount()
        _connect(mount)
        mount.latest_solve.return_value = (10.0, 20.0, time.monotonic() + 1)
        mount.slew_active = Mock(return_value=True)
        _run(mount._process_phase())
        mount._motion_started = time.monotonic()
        mount.slew_active.return_value = False
        _run(mount._process_phase())
        mount.sync_mount.assert_not_called()
        # The sync comes when the mount stands still.
        mount._motion_started = None
        _run(mount._process_phase())
        mount.sync_mount.assert_called_once_with(10.0, 20.0)

    def test_no_sync_without_an_init(self):
        mount = _mount((10.0, 20.0, time.monotonic() + 1))
        mount.state = MountControlPhases.MOUNT_TRACKING
        _run(mount._process_phase())
        mount.sync_mount.assert_not_called()

    def test_a_stop_ends_the_wait_for_the_first_solve(self):
        mount = _mount()
        _connect(mount)
        _run(mount._process_command({"type": "stop_movement"}))
        mount.latest_solve.return_value = (10.0, 20.0, time.monotonic() + 1)
        _run(mount._process_phase())
        mount.sync_mount.assert_not_called()

    def test_a_failed_sync_warns_and_does_not_repeat(self):
        mount = _mount()
        _connect(mount)
        mount.sync_mount.return_value = False
        mount.latest_solve.return_value = (10.0, 20.0, time.monotonic() + 1)
        _run(mount._process_phase())
        _run(mount._process_phase())
        mount.sync_mount.assert_called_once()
        assert _warnings(mount) == [["WARNING", "Cannot sync mount!"]]


class TestSyncBeforeGoto:
    def test_a_fresh_solve_syncs_before_the_goto(self):
        mount = _mount((10.0, 20.0, time.monotonic() - 1))
        calls = Mock()
        mount.sync_mount.side_effect = lambda *a: calls.sync(*a) or True
        mount.move_mount_to_target.side_effect = lambda *a: calls.goto(*a) or True
        _run(mount._process_command({"type": "goto_target", "ra": 50.0, "dec": 5.0}))
        assert [c[0] for c in calls.mock_calls] == ["sync", "goto"]
        mount.sync_mount.assert_called_once_with(10.0, 20.0)
        # No message for this sync.
        assert "Mount synced" not in [c.args[0] for c in mount.notify.call_args_list]

    def test_an_old_solve_does_not_sync(self):
        mount = _mount((10.0, 20.0, time.monotonic() - GOTO_SYNC_MAX_AGE_S - 1))
        _run(mount._process_command({"type": "goto_target", "ra": 50.0, "dec": 5.0}))
        mount.sync_mount.assert_not_called()
        mount.move_mount_to_target.assert_called_once_with(50.0, 5.0)

    def test_a_solve_from_before_the_last_move_does_not_sync(self):
        mount = _mount((10.0, 20.0, time.monotonic() - 2))
        mount._last_motion = time.monotonic() - 1
        _run(mount._process_command({"type": "goto_target", "ra": 50.0, "dec": 5.0}))
        mount.sync_mount.assert_not_called()
        mount.move_mount_to_target.assert_called_once_with(50.0, 5.0)

    def test_a_failed_sync_does_not_block_the_goto(self):
        mount = _mount((10.0, 20.0, time.monotonic()))
        mount.sync_mount.return_value = False
        _run(mount._process_command({"type": "goto_target", "ra": 50.0, "dec": 5.0}))
        mount.move_mount_to_target.assert_called_once_with(50.0, 5.0)
        assert mount.state == MountControlPhases.MOUNT_TARGET_ACQUISITION_MOVE
        assert _warnings(mount) == []

    def test_no_sync_while_a_slew_runs(self):
        mount = _mount((10.0, 20.0, time.monotonic()))
        mount.slew_active = Mock(return_value=True)
        _run(mount._process_command({"type": "goto_target", "ra": 50.0, "dec": 5.0}))
        mount.sync_mount.assert_not_called()

    def test_a_goto_ends_the_wait_for_the_first_solve(self):
        mount = _mount()
        _connect(mount)
        _run(mount._process_command({"type": "goto_target", "ra": 50.0, "dec": 5.0}))
        assert mount._sync_after_init is None


def _limited(min_alt: float, altitudes: dict) -> MountControlBase:
    """A mount with an altitude limit. ``altitudes`` maps a Dec to its
    altitude: the tests move the mount in Dec only."""
    mount = _mount()
    mount.altitude_limit = Mock(return_value=min_alt)
    mount.altitude_deg = Mock(side_effect=lambda _ra, dec: altitudes.get(round(dec)))
    mount.current_ra, mount.current_dec = 100.0, 0.0
    mount.state = MountControlPhases.MOUNT_TRACKING
    return mount


def _limited_above(max_alt: float, altitudes: dict) -> MountControlBase:
    """A connected mount with only a maximum altitude."""
    mount = _limited(0.0, altitudes)
    mount.altitude_limit = Mock(return_value=None)
    mount.max_altitude = Mock(return_value=max_alt)
    mount.mount_connected = Mock(return_value=True)
    mount.set_tracking = Mock(return_value=True)
    return mount


class TestMaximumAltitude:
    def _go_to(self, mount, altitudes: dict, *values: float) -> None:
        for value in values:
            altitudes[0] = value
            mount.check_altitude_ahead()

    def test_goto_above_the_maximum_is_refused(self):
        mount = _limited_above(70.0, {80: 75.0})
        _run(mount._process_command({"type": "goto_target", "ra": 50.0, "dec": 80.0}))
        mount.move_mount_to_target.assert_not_called()
        assert _warnings(mount) == [["WARNING", "Target too high"]]

    @pytest.mark.parametrize(
        "now, target, refused",
        [(68.0, 73.0, True), (75.0, 80.0, True), (80.0, 75.0, False)],
    )
    def test_a_step_up_above_the_maximum_is_refused(self, now, target, refused):
        mount = _limited_above(70.0, {0: now, 5: target})
        _run(
            mount._process_command(
                {"type": "manual_movement", "offset": (1.0, 0.0), "step_size": 5.0}
            )
        )
        assert mount.move_mount_offset.called != refused
        assert _warnings(mount) == ([["WARNING", "Altitude limit"]] if refused else [])

    def test_a_mount_that_tracks_up_stops_once_with_tracking_off(self):
        altitudes: dict = {}
        mount = _limited_above(70.0, altitudes)
        self._go_to(mount, altitudes, 69.98, 70.01, 70.02)
        assert mount._take_urgent() is None
        self._go_to(mount, altitudes, 70.04, 70.07, 70.1, 70.2)
        stop = mount._take_urgent()
        assert mount._take_urgent() is None
        _run(mount._process_command(stop))
        mount.stop_mount.assert_called_once()
        mount.set_tracking.assert_called_once_with(False)
        assert _warnings(mount) == [["WARNING", "Altitude limit"]]

    def test_the_stop_drops_a_waiting_goto(self):
        altitudes: dict = {}
        mount = _limited_above(70.0, altitudes)
        self._go_to(mount, altitudes, 69.0, 71.0)
        assert mount._take_urgent()["type"] == "stop_movement"

    def test_a_mount_above_the_maximum_can_go_down_and_not_up_again(self):
        altitudes: dict = {}
        mount = _limited_above(70.0, altitudes)
        self._go_to(mount, altitudes, 80.0, 78.0, 75.0, 74.0)
        assert mount._take_urgent() is None
        self._go_to(mount, altitudes, 74.2)
        assert mount._take_urgent() is not None

    def test_a_sync_that_moves_the_position_up_does_not_stop_the_mount(self):
        altitudes: dict = {}
        mount = _limited_above(70.0, altitudes)
        self._go_to(mount, altitudes, 75.0)
        mount.mount_synced()
        self._go_to(mount, altitudes, 76.0)
        mount._climb_check_from = 0.0
        self._go_to(mount, altitudes, 76.0, 75.9)
        assert mount._take_urgent() is None

    def test_a_mount_that_does_not_track_or_move_is_not_checked(self):
        altitudes: dict = {}
        mount = _limited_above(70.0, altitudes)
        mount.mount_tracks = Mock(return_value=False)
        self._go_to(mount, altitudes, 71.0, 72.0)
        assert mount._take_urgent() is None
        mount.slew_active = Mock(return_value=True)
        self._go_to(mount, altitudes, 72.0, 73.0)
        assert mount._take_urgent() is not None

    def test_a_stop_of_the_user_keeps_the_tracking(self):
        mount = _limited_above(70.0, {0: 50.0})
        _run(mount._process_command({"type": "stop_movement"}))
        mount.set_tracking.assert_not_called()

    def test_a_mount_that_stops_below_the_maximum_tracks_on(self, monkeypatch):
        climber = _Climber(monkeypatch, alt=60.0, speed=3.3)
        climber.held_arrow()
        assert climber.move_until_stop() is not None
        climber.mount.stop_motion.assert_called_once()
        assert climber.mount._take_urgent() is None
        assert _warnings(climber.mount) == [["WARNING", "Altitude limit"]]


class _Climber:
    """A mount with the maximum altitude 70° in simulated time. The altitude
    is the Dec. The driver reports the position once a second, and the main
    loop runs ten times a second."""

    def __init__(self, monkeypatch, alt: float, speed: float, altaz: bool = True):
        self.now = 1000.0
        monkeypatch.setattr(
            control, "time", Mock(wraps=time, monotonic=lambda: self.now)
        )
        self.mount = mount = _limited_above(70.0, {})
        mount.altitude_deg = Mock(side_effect=lambda _ra, dec: dec)
        mount.is_altaz = Mock(return_value=altaz)
        mount.slew_active = Mock(return_value=True)
        mount.continuous_motion = Mock(return_value=True)
        mount.start_motion = Mock(return_value=True)
        self.alt, self.speed, self.target = alt, speed, None
        self._report()
        mount.check_altitude_ahead()

    def _report(self) -> None:
        self.mount.mount_current_position(100.0, self.alt)

    def held_arrow(self, north: float = 1.0) -> None:
        """Hold the arrow at the speed that the driver gives."""
        self.mount.held_speed = Mock(return_value=self.speed)
        _run(
            self.mount._process_command(
                {"type": "motion_start", "north": north, "east": 0.0}
            )
        )
        self.speed = math.copysign(self.speed, north)

    def goto(self, alt: float) -> None:
        self.target = alt
        self.mount.slew_target = Mock(return_value=(100.0, alt))

    def move_until_stop(self) -> Optional[float]:
        """The altitude at the stop, or None without a stop in 60 s."""
        for tick in range(1, 601):
            self.now += 0.1
            self.alt += 0.1 * self.speed
            if self.target is not None:
                self.alt = min(self.alt, self.target)
            if tick % 10 == 7:
                self._report()
            self.mount.check_altitude_ahead()
            if self.mount.stop_motion.called or self.mount._take_urgent():
                return self.alt
        return None


# The speeds (degrees per second) of the slew rates of a SkyWatcher mount.
SPEEDS = [n * 0.004178 for n in (1, 2, 4, 8, 16, 32, 64, 128, 600, 800)]


class _RateClimber(_Climber):
    """A mount with slew rates. It needs ``slowing`` seconds to stop, and it
    does a new start after that. ``period`` is the time between two reports,
    in tenths of a second."""

    def __init__(self, monkeypatch, alt, slowing=0.0, period=10):
        super().__init__(monkeypatch, alt, 0.0)
        self.slowing, self.period = slowing, period
        self.starts: list[float] = []
        self._next, self._change_at, self._braking = 0.0, 0.0, 0.0
        last = len(SPEEDS) - 1
        mount = self.mount
        mount.held_rates = Mock(return_value=[n / last for n in range(last, -1, -1)])
        mount.held_speed = Mock(side_effect=lambda rate: SPEEDS[round(rate * last)])
        mount.start_motion = Mock(side_effect=self._start)
        mount.stop_motion = Mock(side_effect=self._stop)

    def _start(self, north, _east, rate) -> bool:
        self._next = math.copysign(self.mount.held_speed(rate), north)
        self.starts.append(abs(self._next))
        return True

    def _stop(self) -> bool:
        self._braking = self.speed / self.slowing if self.slowing else 0.0
        self._change_at, self._next = self.now + self.slowing, 0.0
        return True

    def hold(self, north: float = 1.0, rate: float = 1.0) -> None:
        _run(
            self.mount._process_command(
                {"type": "motion_start", "north": north, "east": 0.0, "rate": rate}
            )
        )

    def tick(self, count: int) -> None:
        self.now += 0.1
        if self.now >= self._change_at:
            self.speed = self._next
        else:
            self.speed -= 0.1 * self._braking
        self.alt += 0.1 * self.speed
        if count % self.period == 0:
            self._report()
        self.mount.check_altitude_ahead()

    def altitude_at_rest(self) -> float:
        count = 0
        while self.mount._motion_started is not None:
            count += 1
            assert count < 1200
            self.tick(count)
        for count in range(1, 31):
            self.tick(count)
        assert self.speed == 0.0
        return self.alt


class TestSlowDownNearTheLimit:
    @pytest.mark.parametrize("period", [3, 10])
    @pytest.mark.parametrize("slowing", [0.0, 0.5, 1.5])
    @pytest.mark.parametrize("start", [40.0, 55.3, 62.0, 66.0, 69.0])
    @pytest.mark.parametrize("rate", [1.0, 0.9, 0.7])
    def test_a_held_arrow_stops_close_to_the_maximum(
        self, monkeypatch, rate, start, slowing, period
    ):
        climber = _RateClimber(monkeypatch, start, slowing, period)
        climber.hold(rate=rate)
        room = 70.0 - climber.altitude_at_rest()
        assert 0.0 < room < 0.35
        assert climber.starts == sorted(climber.starts, reverse=True)
        assert _warnings(climber.mount) == [["WARNING", "Altitude limit"]]

    @pytest.mark.parametrize("start", [40.0, 14.0, 11.0])
    def test_a_held_arrow_stops_close_to_the_minimum(self, monkeypatch, start):
        climber = _RateClimber(monkeypatch, start, 0.5, 3)
        climber.mount.altitude_limit = Mock(return_value=10.0)
        climber.hold(north=-1.0)
        assert 10.0 < climber.altitude_at_rest() < 10.35

    def test_the_mount_slows_down_in_steps(self, monkeypatch):
        climber = _RateClimber(monkeypatch, 40.0)
        climber.hold()
        climber.altitude_at_rest()
        assert climber.starts == [SPEEDS[n] for n in (9, 7, 6, 5)]

    def test_far_from_the_limit_the_speed_stays(self, monkeypatch):
        climber = _RateClimber(monkeypatch, 20.0)
        climber.hold()
        for count in range(1, 100):
            climber.tick(count)
        assert climber.starts == [SPEEDS[9]]
        assert not climber.mount._near_limit

    def test_a_fast_arrow_near_the_limit_starts_slower(self, monkeypatch):
        climber = _RateClimber(monkeypatch, 68.0)
        climber.hold()
        assert climber.starts == [SPEEDS[7]]

    def test_a_fast_arrow_away_from_the_limit_starts_fast(self, monkeypatch):
        climber = _RateClimber(monkeypatch, 69.0)
        climber.hold(north=-1.0)
        for count in range(1, 20):
            climber.tick(count)
        assert climber.starts == [SPEEDS[9]]
        assert not climber.mount._near_limit

    def test_an_arrow_at_the_limit_does_not_start(self, monkeypatch):
        climber = _RateClimber(monkeypatch, 69.9)
        climber.hold()
        assert climber.starts == []
        assert _warnings(climber.mount) == [["WARNING", "Altitude limit"]]

    def test_the_mount_is_near_the_limit_only_during_the_move(self, monkeypatch):
        climber = _RateClimber(monkeypatch, 40.0)
        climber.hold()
        near = []
        count = 0
        while climber.mount._motion_started is not None:
            count += 1
            climber.tick(count)
            near.append((climber.alt, climber.mount._near_limit))
        first = next(alt for alt, is_near in near if is_near)
        assert 54.0 < first < 62.0
        # The last pass stops the move.
        assert all(is_near for alt, is_near in near[:-1] if alt >= first)
        climber.tick(1)
        assert not climber.mount._near_limit

    def test_a_release_after_a_slow_down_ends_the_move(self, monkeypatch):
        climber = _RateClimber(monkeypatch, 40.0)
        climber.hold()
        count = 0
        while len(climber.starts) < 2:
            count += 1
            climber.tick(count)
        _run(climber.mount._process_command({"type": "motion_stop"}))
        for count in range(1, 30):
            climber.tick(count)
        assert len(climber.starts) == 2
        assert climber.speed == 0.0
        assert not climber.mount._near_limit

    def test_a_failed_slow_down_stops_the_mount(self, monkeypatch):
        climber = _RateClimber(monkeypatch, 40.0)
        climber.hold()
        climber.mount.start_motion = Mock(return_value=False)
        climber.altitude_at_rest()
        assert climber.mount._motion_started is None
        assert climber.alt < 70.0
        assert _warnings(climber.mount) == [["WARNING", "Mount did not move!"]]

    def test_the_time_limit_of_the_move_starts_with_the_arrow(self, monkeypatch):
        climber = _RateClimber(monkeypatch, 40.0)
        climber.hold()
        started = climber.mount._motion_started
        count = 0
        while len(climber.starts) < 2:
            count += 1
            climber.tick(count)
        assert climber.mount._motion_started == started


class TestStopBeforeTheMaximum:
    @pytest.mark.parametrize("start", [20.0, 55.0, 60.3, 64.9])
    @pytest.mark.parametrize("speed", [0.004, 0.5, 2.5, 3.3])
    def test_a_held_arrow_stops_before_the_maximum(self, monkeypatch, start, speed):
        climber = _Climber(monkeypatch, start, speed)
        climber.held_arrow()
        stopped = climber.move_until_stop()
        if start + 60 * speed < 70:
            assert stopped is None
            return
        assert stopped is not None
        # The mount needs time to stop. A slow move goes close to the limit.
        room = 70.0 - stopped
        assert speed * 1.3 < room < speed * 1.8

    @pytest.mark.parametrize("start", [60.0, 25.1, 15.2])
    @pytest.mark.parametrize("speed", [0.5, 2.5, 3.3])
    def test_a_held_arrow_stops_before_the_minimum(self, monkeypatch, start, speed):
        climber = _Climber(monkeypatch, start, speed)
        climber.mount.altitude_limit = Mock(return_value=10.0)
        climber.held_arrow(north=-1.0)
        stopped = climber.move_until_stop()
        if start - 60 * speed > 10:
            assert stopped is None
            return
        assert stopped is not None
        assert speed * 1.3 < stopped - 10.0 < speed * 1.8
        climber.mount.stop_motion.assert_called_once()
        assert _warnings(climber.mount) == [["WARNING", "Altitude limit"]]

    def test_the_minimum_does_not_stop_a_park(self, monkeypatch):
        """The park position of many mounts is level."""
        climber = _Climber(monkeypatch, 40.0, -3.3)
        climber.mount.altitude_limit = Mock(return_value=10.0)
        assert climber.move_until_stop() is None

    def test_a_fast_arrow_near_the_maximum_does_not_start(self, monkeypatch):
        climber = _Climber(monkeypatch, 67.0, 3.3)
        climber.held_arrow()
        climber.mount.start_motion.assert_not_called()
        assert _warnings(climber.mount) == [["WARNING", "Altitude limit"]]

    def test_a_slow_arrow_near_the_maximum_starts(self, monkeypatch):
        climber = _Climber(monkeypatch, 69.0, 0.1)
        climber.held_arrow()
        climber.mount.start_motion.assert_called_once()
        assert 69.8 < (climber.move_until_stop() or 0.0) < 69.9

    def test_a_fast_arrow_down_near_the_maximum_runs(self, monkeypatch):
        climber = _Climber(monkeypatch, 69.0, 3.3)
        climber.held_arrow(north=-1.0)
        climber.mount.start_motion.assert_called_once()
        assert climber.move_until_stop() is None

    @pytest.mark.parametrize("altaz", [True, False])
    def test_a_goto_to_just_below_the_maximum_ends_there(self, monkeypatch, altaz):
        climber = _Climber(monkeypatch, 40.0, 3.3, altaz)
        climber.goto(69.9)
        assert climber.move_until_stop() is None
        assert climber.alt == 69.9

    def test_a_goto_with_a_path_above_the_maximum_stops_before_it(self, monkeypatch):
        climber = _Climber(monkeypatch, 40.0, 3.3, altaz=False)
        climber.goto(80.0)
        assert 63.0 < (climber.move_until_stop() or 0.0) < 70.0

    def test_a_park_stops_before_the_maximum(self, monkeypatch):
        climber = _Climber(monkeypatch, 40.0, 3.3)
        assert 63.0 < (climber.move_until_stop() or 0.0) < 70.0


class TestAltitudeLimit:
    def test_goto_below_the_limit_is_refused(self):
        mount = _limited(10.0, {-40: -5.0})
        mount.target_ra, mount.target_dec = 1.0, 2.0
        _run(mount._process_command({"type": "goto_target", "ra": 50.0, "dec": -40.0}))
        mount.move_mount_to_target.assert_not_called()
        assert (mount.target_ra, mount.target_dec) == (1.0, 2.0)
        assert _warnings(mount) == [["WARNING", "Target too low"]]
        assert mount.state == MountControlPhases.MOUNT_TRACKING

    def test_goto_above_the_limit_runs(self):
        mount = _limited(10.0, {40: 35.0})
        _run(mount._process_command({"type": "goto_target", "ra": 50.0, "dec": 40.0}))
        mount.move_mount_to_target.assert_called_once_with(50.0, 40.0)

    def test_goto_above_the_upper_limit_of_the_mount_is_refused(self):
        mount = _limited(10.0, {80: 87.0})
        mount.upper_altitude_limit = Mock(return_value=85.0)
        _run(mount._process_command({"type": "goto_target", "ra": 50.0, "dec": 80.0}))
        mount.move_mount_to_target.assert_not_called()
        assert _warnings(mount) == [["WARNING", "Target too high"]]
        assert mount.state == MountControlPhases.MOUNT_TRACKING

    def test_goto_below_the_upper_limit_of_the_mount_runs(self):
        mount = _limited(10.0, {70: 84.0})
        mount.upper_altitude_limit = Mock(return_value=85.0)
        _run(mount._process_command({"type": "goto_target", "ra": 50.0, "dec": 70.0}))
        mount.move_mount_to_target.assert_called_once_with(50.0, 70.0)

    def test_upper_limit_without_a_lower_limit(self):
        mount = _limited(10.0, {80: 87.0})
        mount.altitude_limit = Mock(return_value=None)
        mount.upper_altitude_limit = Mock(return_value=85.0)
        _run(mount._process_command({"type": "goto_target", "ra": 50.0, "dec": 80.0}))
        mount.move_mount_to_target.assert_not_called()
        assert _warnings(mount) == [["WARNING", "Target too high"]]

    def test_a_step_down_below_the_limit_is_refused(self):
        # Dec 0 is at 12°, Dec -5 at 7°: below the limit and lower.
        mount = _limited(10.0, {0: 12.0, -5: 7.0})
        _run(
            mount._process_command(
                {"type": "manual_movement", "offset": (-1.0, 0.0), "step_size": 5.0}
            )
        )
        mount.move_mount_offset.assert_not_called()
        assert _warnings(mount) == [["WARNING", "Altitude limit"]]

    def test_a_step_up_below_the_limit_is_allowed(self):
        # The mount is at 2°, the step goes to 7°: still below, but up.
        mount = _limited(10.0, {0: 2.0, 5: 7.0})
        _run(
            mount._process_command(
                {"type": "manual_movement", "offset": (1.0, 0.0), "step_size": 5.0}
            )
        )
        mount.move_mount_offset.assert_called_once_with(1.0, 0.0, 5.0)
        assert _warnings(mount) == []

    def test_a_held_arrow_step_is_checked_too(self):
        mount = _limited(10.0, {0: 12.0, -5: 7.0})
        mount.continuous_motion = Mock(return_value=False)
        mount.step_size = 5.0
        _run(mount._process_command({"type": "motion_start", "north": -1.0, "east": 0}))
        mount.move_mount_offset.assert_not_called()
        assert _warnings(mount) == [["WARNING", "Altitude limit"]]

    def test_a_continuous_move_stops_when_it_goes_down_below_the_limit(self):
        altitudes = {0: 12.0}
        mount = _limited(10.0, altitudes)
        _run(mount._process_command({"type": "motion_start", "north": -1.0, "east": 0}))
        assert mount._motion_started is not None
        mount.check_altitude_limit()
        # Down, but still above the limit.
        altitudes[-1] = 11.0
        mount.current_dec = -1.0
        mount.check_altitude_limit()
        assert mount._motion_started is not None
        # Down below the limit: the move stops.
        altitudes[-3] = 9.0
        mount.current_dec = -3.0
        mount.check_altitude_limit()
        assert mount._motion_started is None
        mount.stop_motion.assert_called_once()
        assert _warnings(mount) == [["WARNING", "Altitude limit"]]

    def test_a_continuous_move_up_below_the_limit_runs(self):
        altitudes = {0: 2.0, 1: 3.0}
        mount = _limited(10.0, altitudes)
        _run(mount._process_command({"type": "motion_start", "north": 1.0, "east": 0}))
        mount.check_altitude_limit()
        mount.current_dec = 1.0
        mount.check_altitude_limit()
        assert mount._motion_started is not None
        mount.stop_motion.assert_not_called()

    def test_a_continuous_move_down_below_the_limit_does_not_start(self):
        mount = _limited(10.0, {0: 12.0, -5: 7.0})
        mount.step_size = 5.0
        _run(mount._process_command({"type": "motion_start", "north": -1.0, "east": 0}))
        mount.start_motion.assert_not_called()
        assert mount._motion_started is None
        assert _warnings(mount) == [["WARNING", "Altitude limit"]]

    def test_the_turn_of_the_sky_does_not_stop_a_continuous_move(self):
        """The mount reports no new position between two checks. The
        altitude of the same position goes down with the time: that is
        not a move down."""
        altitudes = {0: 9.0}
        mount = _limited(10.0, altitudes)
        _run(mount._process_command({"type": "motion_start", "north": 1.0, "east": 0}))
        mount.check_altitude_limit()
        altitudes[0] = 8.0
        mount.check_altitude_limit()
        assert mount._motion_started is not None
        mount.stop_motion.assert_not_called()

    def test_a_move_along_the_horizon_below_the_limit_runs(self):
        """A new position that is lower by less than the turn of the sky
        gives is not a move down."""
        mount = _limited(10.0, {})
        mount.altitude_deg = Mock(side_effect=lambda ra, _dec: 9.0 - (ra - 100.0))
        mount._motion_started = time.monotonic()
        mount.check_altitude_limit()
        position, at = mount._motion_position
        mount._motion_position = (position, at - 10.0)
        # 10 seconds later the position is 0.01° lower.
        mount.current_ra = 100.01
        mount.check_altitude_limit()
        assert mount._motion_started is not None
        # The next position is 1° lower in the same time: a move down.
        position, at = mount._motion_position
        mount._motion_position = (position, at - 10.0)
        mount.current_ra = 101.01
        mount.check_altitude_limit()
        assert mount._motion_started is None
        assert _warnings(mount) == [["WARNING", "Altitude limit"]]

    def test_no_check_without_a_location(self):
        mount = _mount()
        mount.altitude_limit = Mock(return_value=10.0)
        mount.shared_state.location.return_value = Location()
        mount.shared_state.datetime.return_value = datetime.datetime.now(
            datetime.timezone.utc
        )
        assert mount.altitude_deg(50.0, -80.0) is None
        _run(mount._process_command({"type": "goto_target", "ra": 50.0, "dec": -80.0}))
        mount.move_mount_to_target.assert_called_once()

    def test_altitude_from_the_location_and_time(self):
        mount = _mount()
        mount.shared_state.location.return_value = Location(
            lat=50.0, lon=4.0, altitude=0.0, lock=True
        )
        mount.shared_state.datetime.return_value = datetime.datetime(
            2026, 12, 17, 22, 0, tzinfo=datetime.timezone.utc
        )
        # The celestial pole is at the height of the latitude.
        assert mount.altitude_deg(0.0, 90.0) == pytest.approx(50.0, abs=0.1)
        assert mount.altitude_deg(0.0, -80.0) < 0.0
        mount.shared_state.datetime.return_value = None
        assert mount.altitude_deg(0.0, 90.0) is None

    def test_no_check_without_a_limit(self):
        mount = _mount()
        mount.altitude_deg = Mock(return_value=-50.0)
        _run(mount._process_command({"type": "goto_target", "ra": 50.0, "dec": -80.0}))
        mount.move_mount_to_target.assert_called_once()
        mount.altitude_deg.assert_not_called()


class TestPark:
    def test_park_stops_the_drift_compensation_and_says_parking(self):
        mount = _mount()
        mount.state = MountControlPhases.MOUNT_DRIFT_COMPENSATION
        mount.drift_solve_times.append(1.0)
        _run(mount._process_command({"type": "park"}))
        mount.park_mount.assert_called_once()
        assert mount.state == MountControlPhases.MOUNT_STOPPED
        assert mount.drift_solve_times == []
        assert mount.mount_parked()
        mount.notify.assert_called_with("Parking")
        status = mount.mount_status()
        assert status.parked and status.text == "Parked"

    def test_park_ends_a_continuous_move(self):
        mount = _mount()
        mount._motion_started = time.monotonic()
        _run(mount._process_command({"type": "park"}))
        mount.stop_motion.assert_called_once()
        assert mount._motion_started is None

    def test_a_failed_park(self):
        mount = _mount()
        mount.park_mount.return_value = False
        _run(mount._process_command({"type": "park"}))
        assert not mount.mount_parked()
        assert _warnings(mount) == [["WARNING", "Cannot park"]]

    def test_a_mount_without_a_park(self):
        mount = _mount()
        mount.can_park = Mock(return_value=False)
        _run(mount._process_command({"type": "park"}))
        mount.park_mount.assert_not_called()
        assert _warnings(mount) == [["WARNING", "Mount has no park"]]

    @pytest.mark.parametrize(
        "command",
        [
            {"type": "goto_target", "ra": 50.0, "dec": 5.0},
            {"type": "manual_movement", "offset": (1.0, 0.0)},
            {"type": "manual_movement", "direction": "north"},
            {"type": "motion_start", "north": 1.0, "east": 0.0},
        ],
    )
    def test_a_parked_mount_does_not_move(self, command):
        mount = _mount()
        mount.move_mount_manual = Mock(return_value=True)
        _run(mount._process_command({"type": "park"}))
        _run(mount._process_command(command))
        mount.move_mount_to_target.assert_not_called()
        mount.move_mount_offset.assert_not_called()
        mount.move_mount_manual.assert_not_called()
        mount.start_motion.assert_not_called()
        assert _warnings(mount) == [["WARNING", "Mount parked"]]

    def test_unpark_tracks_again(self):
        mount = _mount()
        _run(mount._process_command({"type": "park"}))
        _run(mount._process_command({"type": "unpark"}))
        mount.unpark_mount.assert_called_once()
        assert not mount.mount_parked()
        assert mount.state == MountControlPhases.MOUNT_TRACKING
        mount.notify.assert_called_with("Unparked")
        _run(mount._process_command({"type": "goto_target", "ra": 50.0, "dec": 5.0}))
        mount.move_mount_to_target.assert_called_once()

    def test_unpark_counts_as_a_move_for_the_settle_time(self):
        mount = _mount()
        _run(mount._process_command({"type": "park"}))
        mount._last_motion = 0.0
        before = time.monotonic()
        _run(mount._process_command({"type": "unpark"}))
        assert mount._last_motion >= before

    def test_a_stop_during_the_park_aborts_it(self):
        mount = _mount()
        _run(mount._process_command({"type": "park"}))
        _run(mount._process_command({"type": "stop_movement"}))
        mount.stop_mount.assert_called_once()
        assert not mount.mount_parked()

    def test_a_stop_drops_a_waiting_park(self):
        assert "park" in MOVING_COMMANDS
        mount = _mount()
        mount.mount_queue.put({"type": "park"})
        mount.mount_queue.put({"type": "stop_movement"})
        assert mount._take_urgent() == {"type": "stop_movement"}
        assert not mount._pending

    def test_a_stop_drops_a_waiting_unpark(self):
        mount = _mount()
        mount.mount_queue.put({"type": "unpark"})
        mount.mount_queue.put({"type": "stop_movement"})
        assert mount._take_urgent() == {"type": "stop_movement"}
        assert not mount._pending

    def test_park_needs_a_connected_mount(self):
        mount = _mount()
        mount.mount_connected = Mock(return_value=False)
        _run(mount._process_command({"type": "park"}))
        _run(mount._process_command({"type": "unpark"}))
        mount.park_mount.assert_not_called()
        mount.unpark_mount.assert_not_called()
        assert _warnings(mount) == [["WARNING", "Mount not connected"]] * 2

    def test_the_park_state_changes_the_status_at_once(self, monkeypatch):
        mount = _mount()
        monkeypatch.setattr(
            "PiFinder.mount_client.control.time.monotonic", lambda: 100.0
        )
        mount.state = MountControlPhases.MOUNT_STOPPED
        mount.publish_status()
        mount._parked = True
        mount.publish_status()
        assert mount.shared_state.set_mount_status.call_count == 2
        assert mount.shared_state.set_mount_status.call_args.args[0].parked


class TestSyncCommand:
    def test_a_parked_mount_gets_no_sync(self):
        mount = _mount((10.0, 22.0, time.monotonic()))
        _run(mount._process_command({"type": "park"}))
        _run(mount._process_command({"type": "sync"}))
        mount.sync_mount.assert_not_called()
        assert _warnings(mount) == [["WARNING", "Mount parked"]]
