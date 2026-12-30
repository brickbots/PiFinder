"""The keys of a pygame window, read in the main process.

Pygame can only read keyboard events from the process that owns the display
window, and pynput/PyHotKey (keyboard_local) can't read the keyboard under
Wayland. So when a pygame display is active we capture keys here in the main
loop; the spawned keyboard process is the no-op keyboard_none. See
docs/adr/0004-pygame-keyboard-in-main-loop.md.

Pygame loads only when a pygame display ("pg_...") is active.
"""

import importlib
import logging
from typing import Any, Callable, Dict, Optional, Tuple

from PiFinder.keyboard_interface import KeyboardInterface

logger = logging.getLogger("main")


def build_pygame_keymaps(pygame: Any) -> Tuple[Dict[int, int], Dict[int, int]]:
    """
    Build the pygame key -> KeyboardInterface keycode maps used when a pygame
    display is active. Returns (key_map, ctrl_key_map).

    Ctrl+key produces the ALT_* keycodes, which emulate the hardware keypad's
    SQUARE-modifier chord (see keyboard_local.py).
    """
    # +/= and - for PLUS/MINUS, Enter/Space/Z for SQUARE, M for LNG_SQUARE,
    # and LONG_NUMBER_LETTERS for the long presses of the number keys (X for
    # key 1, U for key 7)
    key_map = {
        pygame.K_LEFT: KeyboardInterface.LEFT,
        pygame.K_UP: KeyboardInterface.UP,
        pygame.K_DOWN: KeyboardInterface.DOWN,
        pygame.K_RIGHT: KeyboardInterface.RIGHT,
        pygame.K_EQUALS: KeyboardInterface.PLUS,
        pygame.K_PLUS: KeyboardInterface.PLUS,
        pygame.K_KP_PLUS: KeyboardInterface.PLUS,
        pygame.K_MINUS: KeyboardInterface.MINUS,
        pygame.K_KP_MINUS: KeyboardInterface.MINUS,
        pygame.K_RETURN: KeyboardInterface.SQUARE,
        pygame.K_KP_ENTER: KeyboardInterface.SQUARE,
        pygame.K_SPACE: KeyboardInterface.SQUARE,
        pygame.K_z: KeyboardInterface.SQUARE,
        pygame.K_m: KeyboardInterface.LNG_SQUARE,
        pygame.K_0: 0,
        pygame.K_1: 1,
        pygame.K_2: 2,
        pygame.K_3: 3,
        pygame.K_4: 4,
        pygame.K_5: 5,
        pygame.K_6: 6,
        pygame.K_7: 7,
        pygame.K_8: 8,
        pygame.K_9: 9,
    }
    for number, letter in KeyboardInterface.LONG_NUMBER_LETTERS.items():
        long_code, _hold_code = KeyboardInterface.LONG_NUMBER_KEYS[number]
        key_map[getattr(pygame, f"K_{letter}")] = long_code

    ctrl_key_map = {
        pygame.K_EQUALS: KeyboardInterface.ALT_PLUS,
        pygame.K_PLUS: KeyboardInterface.ALT_PLUS,
        pygame.K_KP_PLUS: KeyboardInterface.ALT_PLUS,
        pygame.K_MINUS: KeyboardInterface.ALT_MINUS,
        pygame.K_KP_MINUS: KeyboardInterface.ALT_MINUS,
        pygame.K_LEFT: KeyboardInterface.ALT_LEFT,
        pygame.K_UP: KeyboardInterface.ALT_UP,
        pygame.K_DOWN: KeyboardInterface.ALT_DOWN,
        pygame.K_RIGHT: KeyboardInterface.ALT_RIGHT,
        pygame.K_0: KeyboardInterface.ALT_0,
    }

    return key_map, ctrl_key_map


class PygameInput:
    """Puts the keycode of each key press and each button click of the
    pygame window on the keyboard queue."""

    def __init__(self, keyboard_queue: Any, display_device: Any, pygame: Any) -> None:
        self.keyboard_queue = keyboard_queue
        self.display_device = display_device
        self.pygame = pygame
        self.key_map, self.ctrl_key_map = build_pygame_keymaps(pygame)

    @classmethod
    def for_display(
        cls,
        display_hardware: str,
        keyboard_queue: Any,
        display_device: Any,
        import_module: Callable[[str], Any] = importlib.import_module,
    ) -> Optional["PygameInput"]:
        """A PygameInput for a pygame display ("pg_..."), else None."""
        if not display_hardware.startswith("pg_"):
            return None
        pygame = import_module("pygame")
        logger.info("Pygame event polling enabled for keyboard input")
        return cls(keyboard_queue, display_device, pygame)

    def tick(self) -> None:
        """Read all pygame events. Raises KeyboardInterrupt when the window
        closes."""
        pygame = self.pygame
        for event in pygame.event.get():
            if event.type == pygame.KEYDOWN:
                ctrl_held = event.mod & pygame.KMOD_CTRL
                if ctrl_held and event.key in self.ctrl_key_map:
                    self.keyboard_queue.put(self.ctrl_key_map[event.key])
                elif event.key in self.key_map:
                    self.keyboard_queue.put(self.key_map[event.key])
            elif event.type == pygame.MOUSEBUTTONDOWN:
                # The demo display maps a click on a button
                # in its photo to that key.
                clicked = self.display_device.keycode_for_event(event)
                if clicked is not None:
                    self.keyboard_queue.put(clicked)
            elif event.type == pygame.QUIT:
                logger.info("Pygame window closed, exiting...")
                raise KeyboardInterrupt
