"""The long press of the number keys 1 and 7 in each key backend: the
main loop, the pygame window, the local keyboard, the web remote and
/api/key. The keypad and the demo display have their own tests
(test_keypad, test_demo_display)."""

import queue
import sys
from types import SimpleNamespace

import pygame
import pytest

from PiFinder import utils
from PiFinder import server as server_module
from PiFinder.app.handlers.keys import LONG_NUMBER_CODES
from PiFinder.app.handlers.pygame_input import build_pygame_keymaps
from PiFinder.keyboard_interface import KeyboardInterface as K
from PiFinder.keyboard_local import KeyboardLocal

pytestmark = pytest.mark.unit


def test_the_main_loop_maps_each_long_code_to_its_number():
    assert LONG_NUMBER_CODES == {
        K.LNG_1: (1, False),
        K.HOLD_1: (1, True),
        K.LNG_7: (7, False),
        K.HOLD_7: (7, True),
    }


def test_the_pygame_window_has_x_and_u_for_the_long_presses():
    key_map, _ctrl_key_map = build_pygame_keymaps(pygame)
    assert key_map[pygame.K_x] == K.LNG_1
    assert key_map[pygame.K_u] == K.LNG_7
    assert key_map[pygame.K_7] == 7


def test_the_local_keyboard_has_x_and_u_for_the_long_presses(monkeypatch):
    keys = {}
    hotkeys = SimpleNamespace(
        Key=SimpleNamespace(left="left", up="up", down="down", right="right"),
        keyboard=SimpleNamespace(
            set_magickey_on_release=lambda key, _callback, code: keys.update(
                {key: code}
            )
        ),
    )
    monkeypatch.setitem(sys.modules, "PyHotKey", hotkeys)
    KeyboardLocal(queue.Queue())
    assert keys["x"] == K.LNG_1
    assert keys["u"] == K.LNG_7
    assert keys["7"] == 7


@pytest.fixture
def web(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    # The config file of the test, not the one of the user.
    monkeypatch.setattr(utils, "data_dir", tmp_path)
    server = server_module.Server()
    server.app.testing = True
    client = server.app.test_client()
    with client.session_transaction() as session:
        session["authenticated"] = True
    return server, client


def _keys(server) -> list:
    keys = []
    while True:
        try:
            keys.append(server.keyboard_queue.get(timeout=0.5))
        except queue.Empty:
            return keys


@pytest.mark.parametrize("number, code", [(1, K.LNG_1), (7, K.LNG_7)])
def test_the_web_remote_sends_long_then_the_number(web, number, code):
    """The web remote sends "LNG_<n>" after the Long button."""
    server, client = web
    response = client.post("/key_callback", json={"button": f"LNG_{number}"})
    assert response.status_code == 200
    assert _keys(server) == [code]


@pytest.mark.parametrize("number, code", [(1, K.LNG_1), (7, K.LNG_7)])
def test_the_key_api_sends_the_long_press(web, number, code):
    server, client = web
    response = client.post("/api/key", json={"button": f"LNG_{number}"})
    assert response.status_code == 200
    assert _keys(server) == [code]
