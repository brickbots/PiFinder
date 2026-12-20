"""The display and keypad brightness: the keypad PWM, the keypad offsets
and the range limit of the duty cycle."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from PiFinder import main

pytestmark = pytest.mark.unit


class FakeConfig:
    def __init__(self, keypad_brightness: str = "0") -> None:
        self.keypad_brightness = keypad_brightness

    def get_option(self, name, default=None):
        assert name == "keypad_brightness"
        return self.keypad_brightness


@pytest.fixture
def light(monkeypatch):
    display = Mock()
    pwm = Mock()
    monkeypatch.setattr(main, "display_device", display)
    monkeypatch.setattr(main, "keypad_pwm", pwm)
    return SimpleNamespace(
        display=display,
        pwm=pwm,
        set_brightness=main.set_brightness,
        set_keypad=main.set_keypad_brightness,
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


def test_without_a_keypad_pwm_only_the_display_changes(light, monkeypatch):
    monkeypatch.setattr(main, "keypad_pwm", None)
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


def test_the_keypad_pwm_starts_dark_on_a_pi(monkeypatch):
    made = []

    class FakePWM:
        def __init__(self, pwm_channel, hz):
            made.append((pwm_channel, hz))
            self.started = []

        def start(self, duty):
            self.started.append(duty)

    monkeypatch.setattr(main, "keypad_pwm", None)
    monkeypatch.setattr(main, "hardware_platform", "Pi")
    monkeypatch.setattr(main, "HardwarePWM", FakePWM, raising=False)
    main.init_keypad_pwm()
    assert made == [(1, 120)]
    assert main.keypad_pwm.started == [0]


def test_fake_hardware_has_no_keypad_pwm(monkeypatch):
    monkeypatch.setattr(main, "keypad_pwm", None)
    monkeypatch.setattr(main, "hardware_platform", "Fake")
    main.init_keypad_pwm()
    assert main.keypad_pwm is None
