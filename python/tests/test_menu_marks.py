"""The marks at the right of the menu lines."""

import builtins
import gettext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image, ImageDraw

import PiFinder.i18n  # noqa: F401
from PiFinder.displays import get_display
from PiFinder.ui import menu_marks, menu_structure
from PiFinder.ui.fonts import Fonts
from PiFinder.ui.menu_marks import MAX_CHARS, SHORT_VALUES, Kind, Mark, mark_of
from PiFinder.ui.text_menu import UITextMenu

pytestmark = pytest.mark.unit

ON_OFF = [{"name": "Off", "value": False}, {"name": "On", "value": True}]


def _menu(**options):
    return SimpleNamespace(
        config_object=SimpleNamespace(get_option=lambda key: options.get(key))
    )


def _setting(items, select="single", **extra):
    return {
        "name": "X",
        "select": select,
        "config_option": "x",
        "items": items,
        **extra,
    }


def _all_items(node):
    for item in node.get("items", []):
        yield item
        yield from _all_items(item)


def test_an_on_off_setting_has_a_checkbox():
    item = _setting(ON_OFF)
    assert mark_of(item, _menu(x=True)) == Mark(Kind.CHECKBOX, checked=True)
    assert mark_of(item, _menu(x=False)) == Mark(Kind.CHECKBOX, checked=False)
    # Without a stored value the menu selects the first one.
    assert mark_of(item, _menu()) == Mark(Kind.CHECKBOX, checked=False)


def test_a_setting_without_effect_has_a_dash_and_tells_the_reason():
    item = _setting(ON_OFF, not_used_callback=lambda menu: "Not now")
    assert mark_of(item, _menu(x=True)) == menu_marks.NOT_USED
    menu = UITextMenu.__new__(UITextMenu)
    menu.item_definition = {"items": [item]}
    menu._menu_items = ["X"]
    menu._current_item_index = 0
    menu.message = Mock()
    menu.add_to_stack = Mock()
    menu.key_right()
    menu.message.assert_called_once_with("Not now", 2)
    menu.add_to_stack.assert_not_called()


def test_mount_sync_is_not_used_with_a_point_model():
    item = next(
        i for i in menu_structure.mount_menu["items"] if i["name"] == "Mount sync"
    )
    for model, mark in (
        ("off", Mark(Kind.CHECKBOX, checked=True)),
        ("pifinder", menu_marks.NOT_USED),
        ("mount", menu_marks.NOT_USED),
    ):
        stored = {
            "mount_control": True,
            "mount_control_sync": True,
            "mount_control_pointing_model": model,
        }
        menu = SimpleNamespace(
            config_object=SimpleNamespace(
                get_option=lambda key, default=None: stored.get(key, default)
            )
        )
        assert mark_of(item, menu) == mark


def test_a_choice_shows_its_short_value():
    item = _setting(
        [
            {"name": "Medium", "value": 1},
            {"name": "30s", "value": 0},
            {"name": "A long name", "value": 2},
        ]
    )
    assert mark_of(item, _menu(x=1)) == Mark(Kind.VALUE, "Med")
    assert mark_of(item, _menu(x=0)) == Mark(Kind.VALUE, "30s")
    # No short form, and a value that is not in the list.
    assert mark_of(item, _menu(x=2)) == menu_marks.SELECT
    assert mark_of(item, _menu(x=99)) == menu_marks.SELECT


def test_a_multiple_choice_shows_how_many():
    item = _setting(
        [
            {"name": "A", "value": "a"},
            {"name": "Group", "items": [{"name": "B", "value": "b"}]},
        ],
        select="multi",
    )
    assert mark_of(item, _menu(x=["a", "b"])) == Mark(Kind.VALUE, "All")
    assert mark_of(item, _menu()) == Mark(Kind.VALUE, "All")
    assert mark_of(item, _menu(x=["b", "other"])) == Mark(Kind.VALUE, "1")


def test_a_number_shows_with_its_unit():
    item = {"config_option": "x", "class": object, "off_value": 90, "unit": "°"}
    assert mark_of(item, _menu(x=67)) == Mark(Kind.VALUE, "67°")
    assert mark_of(item, _menu(x=0)) == Mark(Kind.VALUE, "0°")
    assert mark_of(item, _menu(x=90)) == Mark(Kind.VALUE, "Off")


def test_actions_toggles_and_menus():
    assert mark_of({"name": "X", "acts_at_once": True}, _menu()) == Mark(Kind.ACTION)
    toggle = {"name": "X", "checked_callback": lambda menu: True}
    assert mark_of(toggle, _menu()) == Mark(Kind.CHECKBOX, checked=True)
    assert mark_of({"name": "X", "items": [{"name": "Y"}]}, _menu()) is None
    assert mark_of({"name": "X", "class": object}, _menu()) is None
    assert mark_of(_setting(ON_OFF, group=True), _menu(x=True)) is None


def test_the_short_values_of_a_setting_are_different():
    """Two values of one setting with the same short form are not clear."""
    settings = [
        item
        for item in _all_items(menu_structure.pifinder_menu)
        if item.get("select") == "single"
        and ("config_option" in item or "value_callback" in item)
    ]
    assert len(settings) > 20
    for item in settings:
        names = [str(child["name"]) for child in item["items"]]
        shown = [SHORT_VALUES.get(name, name) for name in names]
        shown = [text for text in shown if len(text) <= MAX_CHARS]
        assert len(set(shown)) == len(shown), item["name"]


def test_a_long_translation_is_not_short(monkeypatch):
    monkeypatch.setattr(
        builtins, "_", {"Off": "Apagado", "Med": "Mit"}.get, raising=False
    )
    assert not menu_marks.is_short(Mark(Kind.VALUE, "Off"))
    assert menu_marks.is_short(Mark(Kind.VALUE, "Med"))


class _Config:
    def __init__(self, **options):
        self.options = options

    def get_option(self, key, default=None):
        return self.options.get(key, default)


@pytest.mark.parametrize("hardware", ["headless", "headless_176", "headless_320"])
def test_the_mark_does_not_cover_the_name(hardware, monkeypatch):
    monkeypatch.setattr(builtins, "_", lambda text: text, raising=False)
    display = get_display(hardware)
    menu = UITextMenu.__new__(UITextMenu)
    menu.display_class, menu.fonts = display, display.fonts
    row = SimpleNamespace(font=display.fonts.large)
    value = Mark(Kind.VALUE, "Med")
    assert menu._fits("Lens", row.font, value)
    assert not menu._fits("A name that is much too long", row.font, value)
    # A name that is too wide for the icon too gets a smaller font.
    assert menu._font_beside("Lens", row, menu_marks.SELECT) is display.fonts.large
    font = menu._font_beside("Constellation", row, menu_marks.SELECT)
    assert menu._fits("Constellation", font, menu_marks.SELECT)


def _possible_values(item) -> set:
    """The values that the mark of a setting can show."""
    if "off_value" in item:
        return {"Off", f"90{item['unit']}"}
    if item.get("select") == "multi":
        return {"All", "12"}
    names = {str(child["name"]) for child in item["items"]}
    if names == {"On", "Off"}:
        return set()
    shown = {SHORT_VALUES.get(name, name) for name in names}
    return {text for text in shown if len(text) <= MAX_CHARS}


@pytest.mark.parametrize("hardware", ["headless", "headless_176", "headless_320"])
@pytest.mark.parametrize("lang", ["en", "de", "es", "fr", "zh"])
def test_the_mark_is_the_same_with_and_without_the_focus(hardware, lang, monkeypatch):
    if lang == "en":
        monkeypatch.setattr(builtins, "_", lambda text: text, raising=False)
    else:
        locale = str(Path(__file__).parent.parent / "locale")
        translation = gettext.translation("messages", locale, [lang])
        monkeypatch.setattr(builtins, "_", translation.gettext, raising=False)
    display = get_display(hardware)
    menu = UITextMenu.__new__(UITextMenu)
    menu.display_class, menu.colors = display, display.colors
    menu.fonts = Fonts(
        display.base_font_size,
        display.bold_font_size,
        display.small_font_size,
        display.large_font_size,
        display.huge_font_size,
        display.resX,
        lang=lang,
    )
    monkeypatch.setattr(display, "fonts", menu.fonts)
    menu.screen = Image.new("RGB", (display.resX, display.resY))
    menu.draw = ImageDraw.Draw(menu.screen)
    menu._selected_values = []
    menu._menu_type = "single"
    menu.screen_update = lambda: None
    drawn = []
    menu._draw_mark = lambda mark, middle, brightness: drawn.append(mark)

    lines = {
        (str(item["name"]), value)
        for item in _all_items(menu_structure.pifinder_menu)
        if ("config_option" in item or "value_callback" in item)
        and ("items" in item or "off_value" in item)
        and not item.get("group")
        for value in _possible_values(item)
    }
    assert len(lines) > 60
    for name, value in sorted(lines):
        # Two lines without a mark, to move the focus away from the setting.
        menu.item_definition = {"items": [{"name": name}]}
        menu._menu_items = [name, "", " "]
        menu._mark = lambda item: item and Mark(Kind.VALUE, value)
        drawn.clear()
        for menu._current_item_index in range(3):
            menu.update()
        assert len(drawn) == 3 and len(set(drawn)) == 1, (name, drawn)


def test_a_slow_value_is_read_once_per_opening():
    calls = []

    def value(menu):
        calls.append(1)
        return ["b"]

    item = {
        "name": "X",
        "value_callback": value,
        "items": [{"name": "A", "value": "a"}, {"name": "B", "value": "b"}],
    }
    menu = UITextMenu.__new__(UITextMenu)
    menu.item_definition = {"items": [item]}
    menu.config_object = _Config()
    menu._menu_type = "single"
    menu._live_values = None
    assert menu._mark(item) == Mark(Kind.VALUE, "B")
    assert menu._mark(item) == Mark(Kind.VALUE, "B")
    assert len(calls) == 1
    menu.active()
    menu._mark(item)
    assert len(calls) == 2
