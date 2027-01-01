#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
Keys of an external keyboard or remote (USB or Bluetooth) as PiFinder keys.

Import-safe everywhere: no libinput. ``keyboard_pi`` feeds it the key events.

The keys act as on the keypad: a key is sent on release, a hold of one second
sends the long key, UP and DOWN repeat during a hold, and SQUARE with another
key sends the ALT key.

There are no HOLD codes: they move a mount until the release, and a lost
Bluetooth connection can delay the release by seconds.
"""

from typing import Dict, List, Optional

from PiFinder.keyboard_interface import KeyboardInterface as K

HOLD_SECONDS = 1.0
REPEAT_SECONDS = 1 / 15

# Linux key codes (linux/input-event-codes.h) -> PiFinder keys.
KEY_MAP: Dict[int, int] = {
    103: K.UP,
    108: K.DOWN,
    105: K.LEFT,
    106: K.RIGHT,
    1: K.LEFT,  # Esc
    14: K.LEFT,  # Backspace
    158: K.LEFT,  # Back, on a remote
    28: K.SQUARE,  # Enter
    96: K.SQUARE,  # keypad Enter
    57: K.SQUARE,  # Space
    353: K.SQUARE,  # Select, on a remote
    164: K.SQUARE,  # Play/Pause
    12: K.MINUS,
    74: K.MINUS,  # keypad -
    114: K.MINUS,  # Volume down
    13: K.PLUS,  # the = and + key
    78: K.PLUS,  # keypad +
    115: K.PLUS,  # Volume up
    # The number row
    **{code: (code - 1) % 10 for code in range(2, 12)},
    # The number keypad
    82: 0,
    79: 1,
    80: 2,
    81: 3,
    75: 4,
    76: 5,
    77: 6,
    71: 7,
    72: 8,
    73: 9,
}

LONG_MAP: Dict[int, int] = {
    K.LEFT: K.LNG_LEFT,
    K.RIGHT: K.LNG_RIGHT,
    K.SQUARE: K.LNG_SQUARE,
    1: K.LNG_1,
    7: K.LNG_7,
}

ALT_MAP: Dict[int, int] = {
    K.PLUS: K.ALT_PLUS,
    K.MINUS: K.ALT_MINUS,
    K.LEFT: K.ALT_LEFT,
    K.UP: K.ALT_UP,
    K.DOWN: K.ALT_DOWN,
    K.RIGHT: K.ALT_RIGHT,
    0: K.ALT_0,
}

REPEAT_KEYS = (K.UP, K.DOWN)


class ExternalKeyboard:
    """Turns key events into the PiFinder keys to send."""

    def __init__(self) -> None:
        # The PiFinder keys that are down, by key code.
        self._down: Dict[int, int] = {}
        # The code of the newest key that is down: only this key is a hold.
        self._held: Optional[int] = None
        # When the held key sends its long key or its next repeat.
        self._hold_at = 0.0
        # Codes that sent something during the press: no key on release.
        self._used: set = set()

    def event(self, code: int, pressed: bool, now: float) -> List[int]:
        """One press or release. Returns the PiFinder keys to send."""
        if pressed:
            key = KEY_MAP.get(code)
            if key is not None:
                self._down[code] = key
                self._held = code
                self._hold_at = now + HOLD_SECONDS
            return []

        key = self._down.pop(code, None)
        used = code in self._used
        self._used.discard(code)
        if self._held == code:
            self._held = None
        if key is None or used:
            return []
        squares = [c for c, k in self._down.items() if k == K.SQUARE]
        if squares and key != K.SQUARE:
            self._used.update(squares)
            return [ALT_MAP[key]] if key in ALT_MAP else []
        return [key]

    def tick(self, now: float) -> List[int]:
        """Call often. Returns the keys that a hold sends."""
        if self._held is None or now < self._hold_at:
            return []
        key = self._down[self._held]
        if len(self._down) > 1:
            # A chord with SQUARE sends its key on release.
            return []
        if key in REPEAT_KEYS:
            self._used.add(self._held)
            self._hold_at = now + REPEAT_SECONDS
            return [key]
        if key in LONG_MAP:
            self._used.add(self._held)
            self._held = None
            return [LONG_MAP[key]]
        return []
