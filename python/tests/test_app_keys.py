"""The keyboard queue of the main loop (PiFinder.app.handlers.keys): the
last key wins, the wake-up rule, the end of a hold, the key beep, the key
tables, the brightness keys and the screenshot key."""

import queue
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from PiFinder.app.backlight import Backlight
from PiFinder.app.handlers import keys as keys_module
from PiFinder.app.handlers.keys import (
    HOLD_DIRECTIONS,
    LONG_CODE_FLOOR,
    SILENT_CODES,
    BrightnessKeys,
    KeyDispatcher,
    Screenshot,
)
from PiFinder.keyboard_interface import KeyboardInterface as K
from PiFinder.ui.base import UIModule

pytestmark = pytest.mark.unit


@pytest.fixture
def rig(monkeypatch):
    monkeypatch.setattr(UIModule, "arrow_held", False)
    beeps: list = []
    monkeypatch.setattr(
        keys_module.sound, "request", lambda q, earcon: beeps.append((q, earcon))
    )
    keys: queue.Queue = queue.Queue()
    display = Mock()
    power_manager = Mock()
    power_manager.register_activity.return_value = False
    logged: list = []
    menu = Mock()
    menu.log_key = lambda keycode, woke_up: logged.append((keycode, woke_up))
    brightness, screenshot, debug_dump = Mock(), Mock(), Mock()
    dispatcher = KeyDispatcher(
        keys,
        display,
        power_manager,
        menu,
        "sound-queue",
        brightness=brightness,
        screenshot=screenshot,
        debug_dump=debug_dump,
    )
    return SimpleNamespace(
        dispatcher=dispatcher,
        keys=keys,
        display=display,
        power_manager=power_manager,
        menu=menu,
        brightness=brightness,
        screenshot=screenshot,
        debug_dump=debug_dump,
        beeps=beeps,
        logged=logged,
    )


def press(rig, *codes):
    for code in codes:
        rig.keys.put(code)
    rig.dispatcher.tick()


def test_no_key_does_nothing(rig):
    rig.dispatcher.tick()
    rig.power_manager.register_activity.assert_not_called()
    assert rig.menu.mock_calls == []
    assert rig.beeps == []


def test_every_key_shows_and_the_last_one_wins(rig):
    press(rig, K.UP, K.DOWN, K.RIGHT)
    assert rig.display.show_key.call_args_list == [
        call(K.UP),
        call(K.DOWN),
        call(K.RIGHT),
    ]
    assert rig.menu.mock_calls == [call.key_right()]
    assert rig.keys.empty()
    rig.power_manager.register_activity.assert_called_once_with()


def test_a_key_that_wakes_the_pifinder_does_nothing_else(rig):
    rig.power_manager.register_activity.return_value = True
    press(rig, K.SQUARE)
    assert rig.menu.mock_calls == []
    assert rig.beeps == []


def test_the_recording_gets_the_key(rig):
    press(rig, K.UP)
    rig.power_manager.register_activity.return_value = True
    press(rig, K.SQUARE)
    assert rig.logged == [(K.UP, False), (K.SQUARE, True)]


def test_the_recording_gets_a_release_that_a_later_key_replaced(rig):
    press(rig, K.HOLD_UP)
    press(rig, K.HOLD_END, K.LEFT)
    press(rig, K.HOLD_END)
    assert rig.logged == [
        (K.HOLD_UP, False),
        (K.HOLD_END, False),
        (K.LEFT, False),
        (K.HOLD_END, False),
    ]


def test_an_accepted_key_beeps(rig):
    press(rig, K.SQUARE)
    assert rig.beeps == [("sound-queue", keys_module.Earcon.KEYPRESS)]


@pytest.mark.parametrize("code", SILENT_CODES)
def test_the_power_button_and_the_hold_codes_do_not_beep(rig, code):
    press(rig, code)
    assert rig.beeps == []


def test_a_release_ends_the_hold_when_another_key_follows(rig):
    press(rig, K.HOLD_UP, K.HOLD_END, K.LEFT)
    assert rig.menu.mock_calls == [call.arrow_hold_end(), call.key_left()]


def test_a_release_as_the_last_key_ends_the_hold_once(rig):
    press(rig, K.HOLD_END)
    assert rig.menu.mock_calls == [call.arrow_hold_end()]


def test_a_release_that_wakes_the_pifinder_still_ends_the_hold(rig):
    rig.power_manager.register_activity.return_value = True
    press(rig, K.HOLD_END)
    assert rig.menu.mock_calls == [call.arrow_hold_end()]


@pytest.mark.parametrize("number", range(10))
def test_the_number_keys(rig, number):
    press(rig, number)
    assert rig.menu.mock_calls == [call.key_number(number)]


@pytest.mark.parametrize(
    "code, method",
    [
        (K.PLUS, "key_plus"),
        (K.MINUS, "key_minus"),
        (K.SQUARE, "key_square"),
        (K.LEFT, "key_left"),
        (K.UP, "key_up"),
        (K.DOWN, "key_down"),
        (K.RIGHT, "key_right"),
    ],
)
def test_the_short_keys(rig, code, method):
    press(rig, code)
    assert rig.menu.mock_calls == [getattr(call, method)()]


@pytest.mark.parametrize(
    "code, expected",
    [
        (K.LNG_LEFT, call.key_long_left()),
        (K.LNG_RIGHT, call.key_long_right()),
        (K.LNG_SQUARE, call.key_long_square()),
        (K.POWER_BTN, call.key_power()),
        (K.HOLD_END, call.arrow_hold_end()),
        (K.LNG_1, call.key_long_number(1, held=False)),
        (K.HOLD_1, call.key_long_number(1, held=True)),
        (K.LNG_7, call.key_long_number(7, held=False)),
        (K.HOLD_7, call.key_long_number(7, held=True)),
        *[(code, call.arrow_hold(d)) for code, d in HOLD_DIRECTIONS.items()],
    ],
)
def test_the_long_and_hold_keys(rig, code, expected):
    press(rig, code)
    assert rig.menu.mock_calls == [expected]


@pytest.mark.parametrize(
    "code, unit",
    [
        (K.ALT_PLUS, "brightness"),
        (K.ALT_MINUS, "brightness"),
        (K.ALT_0, "screenshot"),
        (K.ALT_LEFT, "debug_dump"),
        (K.ALT_RIGHT, "debug_dump"),
    ],
)
def test_the_alt_keys_go_to_their_unit(rig, code, unit):
    press(rig, code)
    getattr(rig, unit).assert_called_once_with(code)
    assert rig.menu.mock_calls == []


@pytest.mark.parametrize(
    "code", [K.NA, 50, K.ALT_UP, K.ALT_DOWN, K.ALT_SQUARE, K.LNG_UP, K.LNG_DOWN, 999]
)
def test_a_code_with_no_action_only_beeps(rig, code):
    press(rig, code)
    assert rig.menu.mock_calls == []
    assert len(rig.beeps) == 1


def test_the_long_table_has_only_codes_above_the_floor(rig):
    assert all(code > LONG_CODE_FLOOR for code in rig.dispatcher.long_keys)
    assert all(10 <= code <= LONG_CODE_FLOOR for code in rig.dispatcher.short_keys)


class FakeConfig:
    def __init__(self) -> None:
        self.options = {"keypad_brightness": "0"}

    def get_option(self, name, default=None):
        return self.options.get(name, default)

    def set_option(self, name, value):
        self.options[name] = value


@pytest.mark.parametrize("code, level", [(K.ALT_PLUS, 120), (K.ALT_MINUS, 90)])
def test_the_brightness_keys_step_apply_and_store_the_level(code, level, caplog):
    caplog.set_level("INFO", logger="main")
    display = Mock()
    backlight = Backlight(display)
    backlight.level = 100
    cfg = FakeConfig()
    console = Mock()
    BrightnessKeys(backlight, cfg, console)(code)
    assert backlight.level == level
    display.set_brightness.assert_called_once_with(level)
    assert cfg.options["display_brightness"] == level
    console.write.assert_called_once_with(f"Brightness: {level}")
    assert f"Brightness: {level}" in caplog.text


def test_the_screenshot_key(caplog):
    caplog.set_level("INFO", logger="main")
    menu, console = Mock(), Mock()
    Screenshot(menu, console)(K.ALT_0)
    menu.screengrab.assert_called_once_with()
    console.write.assert_called_once_with("Screenshot saved")
    assert "Screenshot saved" in caplog.text


def test_a_held_arrow_is_known_to_the_screens(rig):
    press(rig, K.HOLD_DOWN)
    assert UIModule.arrow_held
    press(rig, K.DOWN)  # a repeat
    assert UIModule.arrow_held
    press(rig, K.DOWN, K.HOLD_END)  # the release
    assert not UIModule.arrow_held


def test_a_held_arrow_that_wakes_the_screen_is_known(rig):
    rig.power_manager.register_activity.return_value = True
    press(rig, K.HOLD_DOWN)
    rig.menu.arrow_hold.assert_not_called()
    assert UIModule.arrow_held


def test_a_hold_replaced_by_a_later_key_is_known(rig):
    press(rig, K.HOLD_DOWN, K.DOWN)
    assert UIModule.arrow_held
