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
from PiFinder.ui.layout import carousel_layout, list_layout
from PiFinder.ui.text_menu import UITextMenu
from PiFinder.ui.ui_utils import draw_text_cached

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


@pytest.mark.parametrize("make_layout", [carousel_layout, list_layout])
@pytest.mark.parametrize("display", ["headless", "headless_176", "headless_320"])
@pytest.mark.parametrize("lang", ["en", "de", "es", "fr", "zh"])
@pytest.mark.parametrize("count", [2, 3, 5])
@pytest.mark.parametrize("direction", [DOWN, UP])
def test_the_hint_shows_the_other_end(
    screen, monkeypatch, make_layout, display, lang, count, direction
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
    # Every pixel has a colour that the hint does not use.
    other = (0, 0, 9)
    screen.screen = Image.new("RGB", (d.resX, d.resY), other)
    screen.draw = ImageDraw.Draw(screen.screen)
    layout = make_layout(d)
    drawn = []

    def draw_text(image, xy, text, font, fill):
        drawn.append((text, xy, xy[1] + font.getbbox("Mg")[3], font.getlength(text)))
        draw_text_cached(image, xy, text, font, fill)

    monkeypatch.setattr(list_wrap, "draw_text_cached", draw_text)
    end = count - 1 if direction == DOWN else 0

    screen.draw_end_hint(end, count, layout, "line {}".format)
    assert drawn == []  # No press at the end yet.

    screen.step_index(end, direction, count)
    screen.draw_end_hint(end, count, layout, "line {}".format)
    order = list(range(count)) if direction == DOWN else list(range(count))[::-1]
    shown = [f"line {i}" for i in order if i != end][:2]
    assert [text for text, *_rest in drawn] == [
        screen.end_hint_lines(direction)[0],
        *shown,
    ]

    # The text is on the screen, the lines do not overlap, and the selected
    # line and the title bar stay as they are.
    _x0, box_top, _x1, box_bottom = layout.selection_box
    top, bottom = box_bottom + 1, d.resY
    if direction == UP:
        top, bottom = d.titlebar_height + 1, box_top
    rows = sorted((y, y1) for _text, (_x, y), y1, _w in drawn)
    assert top <= rows[0][0] and rows[-1][1] <= bottom, rows
    assert all(a[1] <= b[0] for a, b in zip(rows, rows[1:])), rows
    assert all(x >= 0 and x + w <= d.resX for _text, (x, _y), _y1, w in drawn)
    for y in range(d.resY):
        if not top <= y < bottom:
            assert screen.screen.getpixel((d.resX // 2, y)) == other, y
