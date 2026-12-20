"""The display and keypad brightness (PiFinder.app.backlight): the keypad
PWM, the keypad offsets, the range limit of the duty cycle and the
brightness keys."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from PiFinder.app.backlight import Backlight

pytestmark = pytest.mark.unit


class FakeConfig:
    def __init__(self, keypad_brightness: str = "0") -> None:
        self.keypad_brightness = keypad_brightness

    def get_option(self, name, default=None):
        assert name == "keypad_brightness"
        return self.keypad_brightness


@pytest.fixture
def light():
    display = Mock()
    pwm = Mock()
    backlight = Backlight(display)
    backlight.keypad_pwm = pwm
    return SimpleNamespace(
        backlight=backlight,
        display=display,
        pwm=pwm,
        set_brightness=backlight.set_brightness,
        set_keypad=backlight.set_keypad_brightness,
    )


@pytest.mark.parametrize(
    "option, offset",
    [
        ("+3", 2),
        ("+2", 1.6),
        ("+1", 1.3),
        ("0", 1),
        ("-1", 0.75),
        ("-2", 0.5),
        ("-3", 0.25),
        ("-4", 0.13),
        ("Off", 0),
    ],
)
def test_the_keypad_follows_the_display_level_and_its_offset(light, option, offset):
    light.set_brightness(200, FakeConfig(option))
    light.display.set_brightness.assert_called_once_with(200)
    light.pwm.change_duty_cycle.assert_called_once_with(200 * 0.05 * offset)


def test_an_unknown_keypad_option_raises(light):
    with pytest.raises(KeyError):
        light.set_brightness(200, FakeConfig("+9"))


def test_without_a_keypad_pwm_only_the_display_changes(light):
    light.backlight.keypad_pwm = None
    light.set_brightness(50, FakeConfig("+9"))
    light.display.set_brightness.assert_called_once_with(50)


@pytest.mark.parametrize(
    "percentage, duty", [(0, 0), (12.5, 12.5), (100, 100), (-5, 0), (150, 100)]
)
def test_the_keypad_duty_cycle_stays_in_range(light, percentage, duty):
    light.set_keypad(percentage)
    light.pwm.change_duty_cycle.assert_called_once_with(duty)


def test_an_out_of_range_duty_cycle_logs_an_error(light, caplog):
    light.set_keypad(101)
    assert "Invalid percentage for keypad brightness" in caplog.text


def test_the_keypad_pwm_starts_dark_on_a_pi():
    made = []

    class FakePWM:
        def __init__(self, pwm_channel, hz):
            made.append((pwm_channel, hz))
            self.started = []

        def start(self, duty):
            self.started.append(duty)

    backlight = Backlight(Mock(), FakePWM)
    assert made == [(1, 120)]
    assert backlight.keypad_pwm.started == [0]


def test_fake_hardware_has_no_keypad_pwm():
    backlight = Backlight(Mock(), None)
    assert backlight.keypad_pwm is None


def test_apply_sets_the_user_level(light):
    light.backlight.level = 80
    light.backlight.apply(FakeConfig("0"))
    light.display.set_brightness.assert_called_once_with(80)
    light.pwm.change_duty_cycle.assert_called_once_with(80 * 0.05)


def test_set_brightness_keeps_the_user_level(light):
    light.backlight.level = 80
    light.set_brightness(20, FakeConfig("0"))
    assert light.backlight.level == 80


@pytest.mark.parametrize(
    "level, up, expected",
    [
        # Up: 20%, at least 2, at most 255.
        (0, True, 2),
        (5, True, 7),
        (10, True, 12),
        (14, True, 16),
        (15, True, 18),
        (100, True, 120),
        (250, True, 255),
        (255, True, 255),
        # Down: 10%, at least 1, at least 0.
        (0, False, 0),
        (1, False, 0),
        (5, False, 4),
        (19, False, 18),
        (20, False, 18),
        (100, False, 90),
        (255, False, 230),
    ],
)
def test_the_brightness_keys_step_the_level(level, up, expected):
    assert Backlight.step(level, up) == expected
