"""The first Connect screen: the QR text, and the drawing on each display."""

from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

# Installs the _() gettext builtin the UI modules rely on; must precede ui imports.
import PiFinder.i18n  # noqa: F401

from PiFinder.displays import (
    DisplayHeadless,
    DisplayHeadless176,
    DisplayHeadless320,
)
from PiFinder.ui.menu_manager import find_menu_by_label
from PiFinder.ui.value_screen import break_text, qr_image
from PiFinder.ui.web_login import UIWebLogin
from PiFinder.ui.wifi_connect import UIWiFiConnect, wifi_qr_text

pytestmark = pytest.mark.unit

DISPLAYS = [DisplayHeadless, DisplayHeadless176, DisplayHeadless320]
PASSPHRASE = "abcd-efgh-jkmn-2345"


def make_screen(display_cls, mode="AP", passphrase=PASSPHRASE, label="Home"):
    display = display_cls()
    screen = UIWiFiConnect.__new__(UIWiFiConnect)
    screen.display_class = display
    screen.colors = display.colors
    screen.fonts = display.fonts
    screen.screen = Image.new("RGB", display.resolution)
    screen.draw = ImageDraw.Draw(screen.screen, mode="RGBA")
    screen.net = SimpleNamespace(
        wifi_mode=lambda: mode,
        get_ap_name=lambda: "PiFinder-AB2CD",
        get_ap_passphrase=lambda: passphrase,
        get_active_label=lambda: label,
    )
    screen._read_time = 0.0
    screen.display_mode = "qr"
    screen.screen_update = lambda: None
    return screen


def test_qr_text_of_a_protected_network():
    assert wifi_qr_text("PiFinder-AB2CD", PASSPHRASE) == (
        "WIFI:T:WPA;S:PiFinder-AB2CD;P:abcd-efgh-jkmn-2345;;"
    )


def test_qr_text_of_an_open_network():
    assert wifi_qr_text("PiFinderAP", None) == "WIFI:T:nopass;S:PiFinderAP;;"


def test_qr_text_escapes_special_characters():
    assert (
        wifi_qr_text("a;b", 'c\\d:e,f"g') == 'WIFI:T:WPA;S:a\\;b;P:c\\\\d\\:e\\,f\\"g;;'
    )


@pytest.mark.parametrize("passphrase", [PASSPHRASE, "x" * 63])
@pytest.mark.parametrize("display_cls", DISPLAYS)
def test_qr_fits_with_modules_of_at_least_2_pixels(display_cls, passphrase):
    display = display_cls()
    height = display.resY - display.titlebar_height
    text = wifi_qr_text("PiFinder-AB2CD", passphrase)
    image = qr_image(text, display.resX, height)
    assert image.width <= display.resX and image.height <= height
    # The first finder pattern is 7 modules wide and starts after the quiet zone.
    quiet = next(i for i in range(image.width) if image.getpixel((i, i)) == 0)
    finder = next(
        i for i in range(image.width) if image.getpixel((quiet + i, quiet)) == 255
    )
    assert finder / 7 >= 2
    assert quiet >= 2 * finder / 7


def test_break_text_keeps_the_groups():
    assert break_text(PASSPHRASE, 13) == ["abcd-efgh-", "jkmn-2345"]
    assert break_text("abcdefgh", 5) == ["abcde", "fgh"]
    assert break_text("", 5) == []


@pytest.mark.parametrize("passphrase", [PASSPHRASE, "W" * 63])
@pytest.mark.parametrize("display_cls", DISPLAYS)
def test_text_stays_on_the_screen(display_cls, passphrase, monkeypatch):
    screen = make_screen(display_cls, passphrase=passphrase)
    screen.display_mode = "text"
    boxes, drawn = [], []
    draw_text = screen.draw.text

    def record(xy, text, font=None, fill=None, anchor=None):
        boxes.append(screen.draw.textbbox(xy, text, font=font, anchor=anchor))
        drawn.append(text)
        draw_text(xy, text, font=font, fill=fill, anchor=anchor)

    monkeypatch.setattr(screen.draw, "text", record)
    screen.update()
    assert passphrase in "".join(drawn)
    for _x0, _y0, x1, y1 in boxes:
        assert x1 <= screen.display_class.resX
        assert y1 <= screen.display_class.resY


@pytest.mark.parametrize("display_cls", DISPLAYS)
def test_update_draws_in_every_state(display_cls):
    for kwargs in (
        {},
        {"passphrase": None},
        {"passphrase": ""},
        {"mode": "Client"},
        {"mode": "Client", "label": ""},
    ):
        for display_mode in ("qr", "text"):
            screen = make_screen(display_cls, **kwargs)
            screen.display_mode = display_mode
            screen.update()
            assert screen.screen.getbbox() is not None


def test_the_quick_menu_target_exists():
    assert find_menu_by_label("wifi_mode") is not None


def test_right_opens_web_login():
    screen = make_screen(DisplayHeadless)
    opened = []
    screen.add_to_stack = opened.append
    screen.key_right()
    assert [item["class"] for item in opened] == [UIWebLogin]


@pytest.mark.parametrize("display_cls", DISPLAYS)
@pytest.mark.parametrize(
    "state, hint",
    [
        ({"mode": "Client"}, True),
        ({"mode": "Client", "label": "W" * 32}, True),
        ({"mode": "Client", "label": ""}, False),
        ({"mode": "AP"}, True),
    ],
)
def test_the_text_names_the_screen_that_right_opens(
    display_cls, state, hint, monkeypatch
):
    screen = make_screen(display_cls, **state)
    screen.display_mode = "text"
    boxes = {}
    draw_text = screen.draw.text

    def record(xy, text, font=None, fill=None, anchor=None):
        boxes[text] = screen.draw.textbbox(xy, text, font=font, anchor=anchor)
        draw_text(xy, text, font=font, fill=fill, anchor=anchor)

    monkeypatch.setattr(screen.draw, "text", record)
    screen.update()
    box = next((boxes.pop(t) for t in list(boxes) if t.startswith("Web Login")), None)
    assert (box is not None) is hint
    if box:
        assert box[0] >= 0 and box[3] <= screen.display_class.resY
        assert max(other[3] for other in boxes.values()) <= box[1]
