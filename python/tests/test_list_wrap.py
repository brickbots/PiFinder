"""UP and DOWN at the ends of a list (PiFinder.ui.list_wrap): stop first, then
go to the other end; a held arrow only stops."""

import gettext
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

import PiFinder.i18n  # noqa: F401  Installs _(), before any PiFinder.ui import.

from PiFinder.displays import get_display
from PiFinder.ui import list_wrap
from PiFinder.ui.base import UIModule
from PiFinder.ui.fonts import Fonts
from PiFinder.ui.list_wrap import END_HINT_S, ListWrap
from PiFinder.ui.popup import PopupBox, popup_text_width
from PiFinder.ui.text_menu import UITextMenu

pytestmark = pytest.mark.unit

DOWN, UP = 1, -1
LOCALE = Path(__file__).parent.parent / "locale"


@pytest.fixture
def clock(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(list_wrap.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(UIModule, "arrow_held", False)
    return now


@pytest.fixture
def screen(clock):
    return ListWrap.__new__(ListWrap)


def test_steps_inside_the_list_show_no_hint(screen):
    assert screen.step_index(0, DOWN, 3) == 1
    assert screen.step_index(1, UP, 3) == 0
    assert screen.end_hint_direction(0) == 0


@pytest.mark.parametrize("end, direction, other", [(4, DOWN, 0), (0, UP, 4)])
def test_first_press_stops_and_second_press_wraps(screen, end, direction, other):
    assert screen.step_index(end, direction, 5) == end
    assert screen.end_hint_direction(end) == direction
    assert screen.step_index(end, direction, 5) == other
    assert screen.end_hint_direction(other) == 0


def test_no_wrap_after_the_hint_is_gone(screen, clock):
    screen.step_index(4, DOWN, 5)
    clock[0] += END_HINT_S
    assert screen.end_hint_direction(4) == 0
    assert screen.step_index(4, DOWN, 5) == 4
    assert screen.end_hint_direction(4) == DOWN


def test_a_held_arrow_stops_and_a_new_press_wraps(screen, monkeypatch):
    monkeypatch.setattr(UIModule, "arrow_held", True)
    assert [screen.step_index(4, DOWN, 5) for _ in range(20)] == [4] * 20
    monkeypatch.setattr(UIModule, "arrow_held", False)
    assert screen.step_index(4, DOWN, 5) == 0


def test_the_other_arrow_removes_the_hint(screen):
    screen.step_index(4, DOWN, 5)
    assert screen.step_index(4, UP, 5) == 3
    assert screen.step_index(3, DOWN, 5) == 4
    assert screen.step_index(4, DOWN, 5) == 4


def test_a_jump_to_another_item_removes_the_hint(screen):
    screen.step_index(4, DOWN, 5)
    assert screen.end_hint_direction(2) == 0


def test_two_items_need_two_presses_at_each_end(screen):
    assert screen.step_index(1, DOWN, 2) == 1
    assert screen.step_index(1, DOWN, 2) == 0
    assert screen.step_index(0, DOWN, 2) == 1


@pytest.mark.parametrize("count", [0, 1])
def test_no_hint_without_another_item(screen, count):
    assert screen.step_index(0, DOWN, count) == 0
    assert screen.step_index(0, UP, count) == 0
    assert screen.end_hint_direction(0) == 0


def test_an_index_after_the_end_of_a_shorter_list(screen):
    assert screen.step_index(9, UP, 3) == 1
    assert screen.step_index(9, DOWN, 3) == 2


def test_text_menu_keys(clock):
    menu = UITextMenu.__new__(UITextMenu)
    menu._menu_items = ["a", "b", "c"]
    menu._current_item_index = 2
    menu.key_down()
    assert menu._current_item_index == 2
    menu.key_down()
    assert menu._current_item_index == 0
    menu.key_up()
    menu.key_up()
    assert menu._current_item_index == 2


@pytest.mark.parametrize("display", ["headless", "headless_176", "headless_320"])
@pytest.mark.parametrize("lang", ["en", "de", "es", "fr", "zh"])
@pytest.mark.parametrize("end, direction", [(4, DOWN), (0, UP)])
def test_the_hint_is_a_box_with_a_border(
    screen, monkeypatch, display, lang, end, direction
):
    if lang != "en":
        translation = gettext.translation("messages", str(LOCALE), [lang])
        monkeypatch.setattr("builtins._", translation.gettext)
    d = get_display(display)
    screen.display_class = d
    screen.colors = d.colors
    screen.fonts = Fonts(
        d.base_font_size,
        d.bold_font_size,
        d.small_font_size,
        d.large_font_size,
        d.huge_font_size,
        d.resX,
        lang=lang,
    )
    screen.screen = Image.new("RGB", (d.resX, d.resY))
    screen.draw = ImageDraw.Draw(screen.screen)
    boxes = []
    real_draw = PopupBox.draw
    monkeypatch.setattr(
        PopupBox, "draw", lambda self, *args: boxes.append(real_draw(self, *args))
    )

    screen.draw_end_hint(end)
    assert boxes == []  # No press at the end yet.

    screen.step_index(end, direction, 5)
    screen.draw_end_hint(end)
    ((x0, y0, x1, y1),) = boxes
    border = d.colors.get(128)
    for corner in ((x0, y0), (x1, y0), (x0, y1), (x1, y1)):
        assert screen.screen.getpixel(corner) == border
    assert d.titlebar_height < y0 and y1 < d.resY
    lines = PopupBox(*screen.end_hint_lines(direction)).lines(
        screen.draw, screen.fonts, popup_text_width(d)
    )
    # A long translation takes more lines, and the box grows to hold them.
    text_h = sum(font.height for _text, font in lines)
    assert text_h < y1 - y0, lines
