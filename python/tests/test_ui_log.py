"""The pages and the keys that a telemetry recording gets."""

import importlib
import pkgutil
from unittest.mock import MagicMock

import pytest

import PiFinder.ui
from PiFinder.keyboard_interface import KeyboardInterface as K
from PiFinder.ui.base import UIModule
from PiFinder.ui.menu_manager import MenuManager
from PiFinder.ui_log import BATCH_LEN, UiLog, key_name

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "keycode, name", [(5, "5"), (K.UP, "UP"), (K.LNG_RIGHT, "LNG_RIGHT")]
)
def test_the_name_of_a_key(keycode, name):
    assert key_name(keycode, typed_input=False) == name


def test_a_page_with_text_entry_gives_no_text():
    for keycode in (0, 5, 9, K.PLUS, K.MINUS, K.UP, K.DOWN, 999):
        assert key_name(keycode, typed_input=True) == "typed"
    assert key_name(K.LEFT, typed_input=True) == "LEFT"
    assert key_name(K.SQUARE, typed_input=True) == "SQUARE"


def test_each_entry_page_has_typed_input():
    for module in pkgutil.iter_modules(PiFinder.ui.__path__):
        importlib.import_module(f"PiFinder.ui.{module.name}")
    pages, left = set(), [UIModule]
    while left:
        new = left.pop().__subclasses__()
        pages.update(new)
        left.extend(new)
    entry_pages = {page for page in pages if page.__name__.endswith("Entry")}
    assert len(entry_pages) >= 5
    assert [page for page in entry_pages if not page.typed_input] == []


def test_the_log_keeps_only_the_last_events():
    shared_state = MagicMock()
    ui_log = UiLog(shared_state)
    for _ in range(BATCH_LEN + 5):
        ui_log.key(K.UP, False, False)
    events = shared_state.set_ui_events.call_args.args[0]
    assert len(events) == BATCH_LEN
    assert events[-1][0] == BATCH_LEN + 5


@pytest.mark.parametrize(
    "item, name",
    [
        ({"name": "Home"}, "UIPage"),
        ({"name": "Home", "label": "power"}, "UIPage/power"),
        ({"label": "a", "config_option": "point_model"}, "UIPage/point_model"),
    ],
)
def test_the_page_name_has_no_title(item, name):
    menu_manager = MenuManager.__new__(MenuManager)
    menu_manager.marking_menu_stack = []
    page = type("UIPage", (), {"item_definition": item, "title": "Home"})()
    menu_manager.stack = [page]
    assert menu_manager.page_name() == name
    menu_manager.marking_menu_stack = [object()]
    assert menu_manager.page_name() == "UIMarkingMenu"
