"""The power manager: sleep, wake, screen off and the keypad heartbeat.

The tests use a fake clock, a fake display, a fake keypad PWM and a fake
IMU reading. They record the calls to the display, the keypad PWM, the
shared state and the clock.
"""

from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from PiFinder import main
from PiFinder.app.backlight import Backlight
from PiFinder.ui.base import UIModule

pytestmark = pytest.mark.unit

BRIGHTNESS = 100
# The keypad duty cycle for a display level with the keypad option "0".
KEYPAD_FACTOR = 0.05


class FakeClock:
    """Stands in for the time module: time() and sleep()."""

    def __init__(self, now: float = 1000.0) -> None:
        self.now = now
        self.sleeps: list = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)


class FakeConfig:
    def __init__(self, **options) -> None:
        self.options = {
            "sleep_timeout": "30s",
            "screen_off_timeout": "Off",
            "display_brightness": BRIGHTNESS,
            "keypad_brightness": "0",
        }
        self.options.update(options)

    def get_option(self, name, default=None):
        return self.options.get(name, default)


@pytest.fixture
def rig(monkeypatch):
    clock = FakeClock()
    display = Mock()
    pwm = Mock()
    cfg = FakeConfig()
    shared_state = Mock()
    imu = {"value": None}
    monkeypatch.setattr(main, "time", clock)
    monkeypatch.setattr(UIModule, "snapshot", SimpleNamespace(imu=lambda: imu["value"]))
    backlight = Backlight(display)
    backlight.keypad_pwm = pwm
    power_manager = main.PowerManager(cfg, shared_state, backlight)
    return SimpleNamespace(
        pm=power_manager,
        backlight=backlight,
        clock=clock,
        display=display,
        pwm=pwm,
        cfg=cfg,
        shared_state=shared_state,
        imu=imu,
    )


def moving(value: bool) -> SimpleNamespace:
    return SimpleNamespace(moving=value)


def put_to_sleep(rig) -> None:
    rig.clock.now += 31
    rig.pm.update()
    rig.display.reset_mock()
    rig.pwm.reset_mock()
    rig.shared_state.reset_mock()
    rig.clock.sleeps.clear()


def test_a_new_power_manager_is_awake(rig):
    assert rig.pm.power_state == 1
    assert rig.pm.last_activity == 1000.0
    assert rig.pm.sleep_start_time is None
    assert rig.pm.screen_off_start_time is None
    rig.display.set_brightness.assert_not_called()
    rig.shared_state.set_power_state.assert_not_called()


@pytest.mark.parametrize(
    "option, seconds",
    [("Off", -1), ("10s", 10), ("20s", 20), ("30s", 30), ("1m", 60), ("2m", 120)],
)
def test_sleep_timeout_options(rig, option, seconds):
    rig.cfg.options["sleep_timeout"] = option
    assert rig.pm.get_sleep_timeout() == seconds


@pytest.mark.parametrize(
    "option, seconds",
    [("Off", -1), ("30s", 30), ("1m", 60), ("10m", 600), ("30m", 1800)],
)
def test_screen_off_timeout_options(rig, option, seconds):
    rig.cfg.options["screen_off_timeout"] = option
    assert rig.pm.get_screen_off_timeout() == seconds


def test_an_unknown_timeout_option_raises(rig):
    rig.cfg.options["sleep_timeout"] = "5s"
    with pytest.raises(KeyError):
        rig.pm.get_sleep_timeout()


def test_awake_within_the_timeout_does_nothing(rig):
    rig.clock.now += 30
    rig.pm.update()
    assert rig.pm.power_state == 1
    assert rig.clock.sleeps == []
    rig.shared_state.set_power_state.assert_not_called()
    rig.display.set_brightness.assert_not_called()


def test_idle_past_the_timeout_goes_to_sleep(rig):
    rig.clock.now += 31
    rig.pm.update()
    assert rig.pm.power_state == 0
    assert rig.pm.sleep_start_time == 1031.0
    rig.shared_state.set_power_state.assert_called_once_with(0)
    rig.display.set_brightness.assert_called_once_with(BRIGHTNESS // 4)
    rig.pwm.change_duty_cycle.assert_called_once_with((BRIGHTNESS // 4) * KEYPAD_FACTOR)
    rig.display.device.show.assert_called_once_with()
    assert rig.clock.sleeps == [0.2]


def test_sleep_timeout_off_keeps_it_awake(rig):
    rig.cfg.options["sleep_timeout"] = "Off"
    rig.clock.now += 10_000
    rig.pm.update()
    assert rig.pm.power_state == 1
    assert rig.pm.last_activity == rig.clock.now
    assert rig.clock.sleeps == []


def test_keep_awake_holds_it_awake(rig):
    rig.clock.now += 10_000
    rig.pm.update(keep_awake=True)
    assert rig.pm.power_state == 1
    assert rig.pm.last_activity == rig.clock.now
    rig.shared_state.set_power_state.assert_not_called()


def test_keep_awake_wakes_a_sleeping_device(rig):
    put_to_sleep(rig)
    rig.pm.update(keep_awake=True)
    assert rig.pm.power_state == 1
    rig.shared_state.set_power_state.assert_called_once_with(1)
    rig.display.set_brightness.assert_called_once_with(BRIGHTNESS)


def test_asleep_without_motion_waits(rig):
    put_to_sleep(rig)
    rig.imu["value"] = moving(False)
    rig.pm.update()
    assert rig.pm.power_state == 0
    assert rig.clock.sleeps == [0.2]
    rig.shared_state.set_power_state.assert_not_called()


def test_asleep_without_an_imu_reading_waits(rig):
    put_to_sleep(rig)
    rig.pm.update()
    assert rig.pm.power_state == 0
    assert rig.clock.sleeps == [0.2]


def test_motion_wakes_a_sleeping_device(rig):
    put_to_sleep(rig)
    rig.imu["value"] = moving(True)
    rig.clock.now += 5
    rig.pm.update()
    assert rig.pm.power_state == 1
    assert rig.pm.sleep_start_time is None
    assert rig.pm.last_activity == rig.clock.now
    rig.shared_state.set_power_state.assert_called_once_with(1)
    rig.display.set_brightness.assert_called_once_with(BRIGHTNESS)
    rig.pwm.change_duty_cycle.assert_called_once_with(BRIGHTNESS * KEYPAD_FACTOR)
    rig.display.device.show.assert_called_once_with()
    assert rig.clock.sleeps == []


def test_a_key_wakes_a_sleeping_device(rig):
    put_to_sleep(rig)
    assert rig.pm.register_activity() is True
    assert rig.pm.power_state == 1
    rig.shared_state.set_power_state.assert_called_once_with(1)


def test_a_key_while_awake_only_resets_the_idle_time(rig):
    rig.clock.now += 20
    assert rig.pm.register_activity() is False
    assert rig.pm.last_activity == 1020.0
    rig.shared_state.set_power_state.assert_not_called()


def test_screen_off_after_its_timeout(rig):
    rig.cfg.options["screen_off_timeout"] = "30s"
    put_to_sleep(rig)
    rig.clock.now += 30
    rig.pm.update()
    assert rig.pm.power_state == 0
    rig.clock.now += 1
    rig.clock.sleeps.clear()
    rig.pm.update()
    assert rig.pm.power_state == -1
    assert rig.pm.screen_off_start_time == rig.clock.now
    rig.shared_state.set_power_state.assert_called_once_with(-1)
    rig.display.device.hide.assert_called_once_with()
    # Screen off sets the keypad to 0, then the heartbeat of the same call
    # pulses it, because the hour starts now.
    assert rig.pwm.change_duty_cycle.call_args_list == [call(0), call(2)]
    assert rig.clock.sleeps == [1.0]


def test_screen_off_needs_its_option(rig):
    put_to_sleep(rig)
    rig.clock.now += 100_000
    rig.pm.update()
    assert rig.pm.power_state == 0


def screen_off(rig) -> None:
    rig.cfg.options["screen_off_timeout"] = "30s"
    put_to_sleep(rig)
    rig.clock.now += 31
    rig.pm.update()
    rig.display.reset_mock()
    rig.pwm.reset_mock()
    rig.shared_state.reset_mock()
    rig.clock.sleeps.clear()


def test_the_heartbeat_is_dark_during_the_hour(rig):
    screen_off(rig)
    rig.clock.now += 1
    rig.pm.update()
    assert rig.pm.power_state == -1
    rig.pwm.change_duty_cycle.assert_called_once_with(0)
    assert rig.clock.sleeps == [1.0]


def test_the_heartbeat_pulses_each_hour(rig):
    screen_off(rig)
    rig.clock.now += 3600.25
    rig.pm.update()
    rig.pwm.change_duty_cycle.assert_called_once_with(2)


def test_motion_wakes_from_screen_off(rig):
    screen_off(rig)
    rig.imu["value"] = moving(True)
    rig.pm.update()
    assert rig.pm.power_state == 1
    assert rig.pm.screen_off_start_time is None
    rig.shared_state.set_power_state.assert_called_once_with(1)
    rig.display.device.show.assert_called_once_with()
    assert rig.clock.sleeps == []


def test_the_heartbeat_does_nothing_without_a_screen_off_time(rig):
    rig.pm.update_heartbeat()
    rig.pwm.change_duty_cycle.assert_not_called()


def test_no_keypad_pwm_sets_only_the_display(rig):
    rig.backlight.keypad_pwm = None
    put_to_sleep(rig)
    rig.imu["value"] = moving(True)
    rig.pm.update()
    rig.display.set_brightness.assert_called_once_with(BRIGHTNESS)
    rig.pwm.change_duty_cycle.assert_not_called()
