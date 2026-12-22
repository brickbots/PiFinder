"""The keys of a pygame window (PiFinder.app.handlers.pygame_input): the key
maps, the Ctrl chords, the clicks on the demo display and the window close.
The tests give the handler a fake pygame module with a list of events."""

import queue
from types import SimpleNamespace
from unittest.mock import Mock

import pygame
import pytest

from PiFinder.app.handlers.pygame_input import PygameInput, build_pygame_keymaps
from PiFinder.keyboard_interface import KeyboardInterface as K

pytestmark = pytest.mark.unit


class FakePygame:
    """The constants of pygame, and an event queue that the test fills."""

    def __init__(self) -> None:
        self.events: list = []
        self.event = SimpleNamespace(get=self._get)

    def _get(self) -> list:
        events, self.events = self.events, []
        return events

    def __getattr__(self, name):
        return getattr(pygame, name)


def keydown(key, mod=0):
    return pygame.event.Event(pygame.KEYDOWN, key=key, mod=mod)


@pytest.fixture
def rig():
    fake = FakePygame()
    keys: queue.Queue = queue.Queue()
    display = Mock()
    display.keycode_for_event.return_value = None
    return SimpleNamespace(
        pygame=fake,
        keys=keys,
        display=display,
        input=PygameInput(keys, display, fake),
    )


def queued(q: queue.Queue) -> list:
    items = []
    while not q.empty():
        items.append(q.get_nowait())
    return items


def test_the_keymaps_map_the_keys_of_the_keypad():
    key_map, ctrl_key_map = build_pygame_keymaps(pygame)
    assert key_map[pygame.K_LEFT] == K.LEFT
    assert key_map[pygame.K_RIGHT] == K.RIGHT
    assert key_map[pygame.K_EQUALS] == K.PLUS
    assert key_map[pygame.K_KP_MINUS] == K.MINUS
    assert key_map[pygame.K_SPACE] == K.SQUARE
    assert key_map[pygame.K_z] == K.SQUARE
    assert key_map[pygame.K_m] == K.LNG_SQUARE
    assert [key_map[getattr(pygame, f"K_{n}")] for n in range(10)] == list(range(10))
    assert key_map[pygame.K_x] == K.LNG_1
    assert key_map[pygame.K_u] == K.LNG_7
    assert ctrl_key_map == {
        pygame.K_EQUALS: K.ALT_PLUS,
        pygame.K_PLUS: K.ALT_PLUS,
        pygame.K_KP_PLUS: K.ALT_PLUS,
        pygame.K_MINUS: K.ALT_MINUS,
        pygame.K_KP_MINUS: K.ALT_MINUS,
        pygame.K_LEFT: K.ALT_LEFT,
        pygame.K_UP: K.ALT_UP,
        pygame.K_DOWN: K.ALT_DOWN,
        pygame.K_RIGHT: K.ALT_RIGHT,
        pygame.K_0: K.ALT_0,
    }


def test_a_key_press_goes_on_the_keyboard_queue(rig):
    rig.pygame.events = [keydown(pygame.K_UP), keydown(pygame.K_7)]
    rig.input.tick()
    assert queued(rig.keys) == [K.UP, 7]


def test_ctrl_gives_the_alt_code(rig):
    rig.pygame.events = [keydown(pygame.K_LEFT, pygame.KMOD_LCTRL)]
    rig.input.tick()
    assert queued(rig.keys) == [K.ALT_LEFT]


def test_ctrl_with_a_key_that_has_no_chord_gives_the_plain_code(rig):
    rig.pygame.events = [keydown(pygame.K_z, pygame.KMOD_CTRL)]
    rig.input.tick()
    assert queued(rig.keys) == [K.SQUARE]


def test_an_unknown_key_is_ignored(rig):
    rig.pygame.events = [keydown(pygame.K_q), keydown(pygame.K_q, pygame.KMOD_CTRL)]
    rig.input.tick()
    assert queued(rig.keys) == []


def test_a_click_on_a_demo_button_gives_its_key(rig):
    click = pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=(1, 2))
    miss = pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=(3, 4))
    rig.display.keycode_for_event.side_effect = [K.SQUARE, None]
    rig.pygame.events = [click, miss]
    rig.input.tick()
    assert queued(rig.keys) == [K.SQUARE]
    assert rig.display.keycode_for_event.call_args_list[0].args == (click,)


def test_other_events_are_ignored(rig):
    rig.pygame.events = [pygame.event.Event(pygame.MOUSEMOTION, pos=(1, 1))]
    rig.input.tick()
    assert queued(rig.keys) == []


def test_closing_the_window_stops_the_app(rig, caplog):
    caplog.set_level("INFO", logger="main")
    rig.pygame.events = [keydown(pygame.K_UP), pygame.event.Event(pygame.QUIT)]
    with pytest.raises(KeyboardInterrupt):
        rig.input.tick()
    assert queued(rig.keys) == [K.UP]
    assert "Pygame window closed, exiting..." in caplog.text


def test_only_a_pygame_display_loads_pygame(caplog):
    caplog.set_level("INFO", logger="main")
    imported = []

    def import_module(name):
        imported.append(name)
        return pygame

    assert PygameInput.for_display("ssd1351", Mock(), Mock(), import_module) is None
    assert imported == []
    made = PygameInput.for_display("pg_128", Mock(), Mock(), import_module)
    assert isinstance(made, PygameInput)
    assert imported == ["pygame"]
    assert "Pygame event polling enabled for keyboard input" in caplog.text
