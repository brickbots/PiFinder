"""The pages and the keys of the user, for the telemetry recording.

The UI process writes them to the shared state, and the recorder reads them
from there. A recording can go to a developer, so it never has typed text: on
a page with ``typed_input`` a key that can change the text is only "typed".
"""

from collections import deque
from typing import Any, Optional

from PiFinder.clock import unix_time_not_for_timers
from PiFinder.keyboard_interface import KeyboardInterface

# More than a user presses between two looks of the recorder.
BATCH_LEN = 100

KEY_NAMES = {
    code: name
    for name, code in vars(KeyboardInterface).items()
    if isinstance(code, int)
}

# The keys that never change typed text.
_NEVER_TYPED = {
    KeyboardInterface.SQUARE,
    KeyboardInterface.LEFT,
    KeyboardInterface.RIGHT,
    KeyboardInterface.LNG_SQUARE,
    KeyboardInterface.LNG_LEFT,
    KeyboardInterface.LNG_RIGHT,
    KeyboardInterface.POWER_BTN,
}


def key_name(keycode: int, typed_input: bool) -> str:
    """The name of a key for the recording."""
    if typed_input and keycode not in _NEVER_TYPED:
        return "typed"
    return KEY_NAMES.get(keycode, str(keycode))


class UiLog:
    """The last pages and keys, in the order of the user."""

    def __init__(self, shared_state: Any) -> None:
        self.shared_state = shared_state
        self._events: deque = deque(maxlen=BATCH_LEN)
        self._page: Optional[str] = None
        self._sequence = 0

    def page(self, name: str) -> None:
        """Note the page on the screen, when it is a new one."""
        if name != self._page:
            self._page = name
            self._add({"e": "ui", "name": name})

    def key(self, keycode: int, typed_input: bool, woke_up: bool) -> None:
        """Note a key, with the page that it was for."""
        event: dict = {
            "e": "key",
            "key": key_name(keycode, typed_input),
            "name": self._page,
        }
        if woke_up:
            event["woke"] = True
        self._add(event)

    def _add(self, event: dict) -> None:
        self._sequence += 1
        self._events.append(
            (self._sequence, {"t": round(unix_time_not_for_timers(), 5), **event})
        )
        self.shared_state.set_ui_events(list(self._events))
