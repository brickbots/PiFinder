"""The keyboard queue: the wake-up rule, the key beep and the tables of key
codes to the methods of the menu manager."""

import logging
import queue
from typing import Any, Callable, Dict

import PiFinder.sound as sound
from PiFinder.app.backlight import Backlight
from PiFinder.keyboard_interface import KeyboardInterface
from PiFinder.types.sound import Earcon
from PiFinder.ui.base import UIModule

logger = logging.getLogger("main")

# Hold codes of the keypad scanner -> arrow direction.
HOLD_DIRECTIONS = {
    KeyboardInterface.HOLD_UP: "up",
    KeyboardInterface.HOLD_DOWN: "down",
    KeyboardInterface.HOLD_LEFT: "left",
    KeyboardInterface.HOLD_RIGHT: "right",
}

# Long press codes of the number keys -> (number, held). A HOLD_ code comes
# while the key is down (keypad), and HOLD_END follows at the release.
LONG_NUMBER_CODES = {
    code: (number, held)
    for number, (long_code, hold_code) in KeyboardInterface.LONG_NUMBER_KEYS.items()
    for code, held in ((long_code, False), (hold_code, True))
}

# No beep for POWER_BTN (which opens shutdown — that path has its own
# SHUTDOWN cue), and for the hold codes: the press already beeped.
SILENT_CODES = (
    KeyboardInterface.POWER_BTN,
    KeyboardInterface.HOLD_UP,
    KeyboardInterface.HOLD_DOWN,
    KeyboardInterface.HOLD_LEFT,
    KeyboardInterface.HOLD_RIGHT,
    KeyboardInterface.HOLD_END,
)

# Codes above this value go to the table of the long, hold and ALT codes.
LONG_CODE_FLOOR = 99


class BrightnessKeys:
    """ALT_PLUS and ALT_MINUS: step the user brightness and keep it in the
    config."""

    def __init__(self, backlight: Backlight, cfg: Any, console: Any) -> None:
        self.backlight = backlight
        self.cfg = cfg
        self.console = console

    def __call__(self, keycode: int) -> None:
        backlight = self.backlight
        backlight.level = Backlight.step(
            backlight.level, keycode == KeyboardInterface.ALT_PLUS
        )
        backlight.apply(self.cfg)
        self.cfg.set_option("display_brightness", backlight.level)
        self.console.write("Brightness: " + str(backlight.level))
        logger.info("Brightness: %s", backlight.level)


class Screenshot:
    """ALT_0: save a screenshot."""

    def __init__(self, menu_manager: Any, console: Any) -> None:
        self.menu_manager = menu_manager
        self.console = console

    def __call__(self, keycode: int) -> None:
        self.menu_manager.screengrab()
        self.console.write("Screenshot saved")
        logger.info("Screenshot saved")


class KeyDispatcher:
    """Takes every key from the keyboard queue each pass. The last key
    wins; each key shows on the display device (show_key).

    A key that wakes the PiFinder does nothing else. `long_keys` maps the
    codes above LONG_CODE_FLOOR to an action that gets the code.
    `short_keys` maps the other codes to a menu manager method; a code
    below 10 is a number key.
    """

    def __init__(
        self,
        keyboard_queue: Any,
        display_device: Any,
        power_manager: Any,
        menu_manager: Any,
        sound_queue: Any,
        brightness: Callable[[int], None],
        screenshot: Callable[[int], None],
        debug_dump: Callable[[int], None],
    ) -> None:
        self.keyboard_queue = keyboard_queue
        self.display_device = display_device
        self.power_manager = power_manager
        self.menu_manager = menu_manager
        self.sound_queue = sound_queue
        menu = menu_manager
        K = KeyboardInterface

        self.long_keys: Dict[int, Callable[[int], None]] = {
            # Long left is return to top
            K.LNG_LEFT: lambda keycode: menu.key_long_left(),
            # Long right is return to last observed object
            K.LNG_RIGHT: lambda keycode: menu.key_long_right(),
            # An arrow held down, and its release
            **{
                code: lambda keycode: menu.arrow_hold(HOLD_DIRECTIONS[keycode])
                for code in HOLD_DIRECTIONS
            },
            K.HOLD_END: lambda keycode: menu.arrow_hold_end(),
            # Long square is marking menu
            K.LNG_SQUARE: lambda keycode: menu.key_long_square(),
            # A long press of a number key: HOLD_<n> while the key is down
            # (keypad), LNG_<n> from the other backends.
            **{code: self.long_number for code in LONG_NUMBER_CODES},
            # Power button: jump to / confirm shutdown
            K.POWER_BTN: lambda keycode: menu.key_power(),
            K.ALT_PLUS: brightness,
            K.ALT_MINUS: brightness,
            K.ALT_0: screenshot,
            K.ALT_LEFT: debug_dump,
            K.ALT_RIGHT: debug_dump,
        }
        self.short_keys: Dict[int, Callable[[], None]] = {
            K.PLUS: lambda: menu.key_plus(),
            K.MINUS: lambda: menu.key_minus(),
            K.SQUARE: lambda: menu.key_square(),
            K.LEFT: lambda: menu.key_left(),
            K.UP: lambda: menu.key_up(),
            K.DOWN: lambda: menu.key_down(),
            K.RIGHT: lambda: menu.key_right(),
        }

    def long_number(self, keycode: int) -> None:
        number, held = LONG_NUMBER_CODES[keycode]
        self.menu_manager.key_long_number(number, held=held)

    def tick(self) -> None:
        keycode = None
        hold_ended = False
        try:
            while True:
                keycode = self.keyboard_queue.get(block=False)
                self.display_device.show_key(keycode)
                if keycode in HOLD_DIRECTIONS:
                    UIModule.arrow_held = True
                elif keycode == KeyboardInterface.HOLD_END:
                    UIModule.arrow_held = False
                    hold_ended = True
        except queue.Empty:
            pass

        # Register activity here will return True if the power
        # state changes.  If so, we DO NOT process this keystroke
        woke_up = False
        if keycode is not None:
            woke_up = self.power_manager.register_activity()
            if hold_ended and keycode != KeyboardInterface.HOLD_END:
                # The release that a later key replaced in the queue.
                self.menu_manager.log_key(KeyboardInterface.HOLD_END, woke_up)
            self.menu_manager.log_key(keycode, woke_up)

        # A release always ends a hold (a held arrow moves the
        # mount), also when it woke the screen or a later key
        # replaced it in the queue.
        if hold_ended and (woke_up or keycode != KeyboardInterface.HOLD_END):
            self.menu_manager.arrow_hold_end()

        if keycode is not None and not woke_up:
            # Beep on accepted keys, except the wake-up press (handled
            # above) and SILENT_CODES.
            if keycode not in SILENT_CODES:
                sound.request(self.sound_queue, Earcon.KEYPRESS)
            self.dispatch(keycode)

    def dispatch(self, keycode: int) -> None:
        """Run the action of one key."""
        if keycode > LONG_CODE_FLOOR:
            action = self.long_keys.get(keycode)
            if action is not None:
                action(keycode)
        elif keycode < 10:
            self.menu_manager.key_number(keycode)
        else:
            short_action = self.short_keys.get(keycode)
            if short_action is not None:
                short_action()
