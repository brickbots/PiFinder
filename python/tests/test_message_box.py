"""The message box of the UI modules (UIModule.message)."""

import gettext
from pathlib import Path
from unittest.mock import Mock

import pytest
from PIL import Image, ImageDraw

# Installs the ``_()`` gettext builtin the UI modules rely on. MUST precede any
# ``PiFinder.ui`` import.
import PiFinder.i18n  # noqa: F401

from PiFinder.displays import get_display
from PiFinder.ui.base import UIModule
from PiFinder.ui.fonts import Fonts
from PiFinder.ui.ui_utils import wrap_words_to_width

pytestmark = pytest.mark.unit

LANGUAGES = ["en", "de", "es", "fr", "zh"]
DISPLAYS = ["headless", "headless_176", "headless_320"]
LOCALE = Path(__file__).parent.parent / "locale"


def _translated(lang: str, text: str) -> str:
    if lang == "en":
        return text
    return gettext.translation("messages", str(LOCALE), [lang]).gettext(text)


def _show(display: str, lang: str, text: str, monkeypatch):
    """Show text in the message box. Return the drawn text, its ink box and
    the message box."""
    monkeypatch.setattr(UIModule, "message_until", 0.0)
    d = get_display(display)
    module = UIModule.__new__(UIModule)
    module.display_class = d
    module.fonts = Fonts(
        d.base_font_size,
        d.bold_font_size,
        d.small_font_size,
        d.large_font_size,
        d.huge_font_size,
        d.resX,
        lang=lang,
    )
    module.colors = d.colors
    module.screen = Image.new("RGB", (d.resX, d.resY))
    module.draw = ImageDraw.Draw(module.screen)
    module.display = Mock()
    module.display.mode = "RGB"
    module.shared_state = None
    module.ui_state = Mock()
    drawn = []
    rectangles = []
    real_text, real_rectangle = module.draw.text, module.draw.rectangle

    def draw_text(xy, value, **kwargs):
        drawn.append(
            (value, module.draw.multiline_textbbox(xy, value, font=kwargs["font"]))
        )
        real_text(xy, value, **kwargs)

    def rectangle(box, **kwargs):
        rectangles.append(box)
        real_rectangle(box, **kwargs)

    module.draw.text = draw_text
    module.draw.rectangle = rectangle
    module.message(text, 1)
    # The shadow first, then the box.
    value, ink = drawn[0]
    return value, ink, rectangles[1]


def test_mount_not_connected_goes_on_two_lines(monkeypatch):
    """133 px of text in a 118 px box: the text breaks at a space."""
    value, _ink, _box = _show("headless", "en", "Mount not connected", monkeypatch)
    assert value == "Mount not\nconnected"


def test_a_short_message_stays_on_one_line(monkeypatch):
    value, _ink, _box = _show("headless", "en", "Tracking on", monkeypatch)
    assert value.strip() == "Tracking on"
    assert "\n" not in value


def test_the_lines_of_a_message_stay(monkeypatch):
    value, _ink, _box = _show("headless", "en", "Telemetry\nRecording", monkeypatch)
    assert value == "Telemetry\nRecording"


def test_the_box_grows_for_more_lines(monkeypatch):
    _value, ink, box = _show(
        "headless", "en", "Mount not connected\nAfter unpark", monkeypatch
    )
    assert box[1] < ink[1] and ink[3] < box[3], (ink, box)


@pytest.mark.parametrize("display", DISPLAYS)
@pytest.mark.parametrize("lang", LANGUAGES)
@pytest.mark.parametrize(
    "text",
    [
        "Mount not connected",
        "Mount control off",
        "Tracking on",
        "Tracking off",
        "Tracking on\nAfter unpark",
    ],
)
def test_the_mount_messages_stay_inside_the_box(display, lang, text, monkeypatch):
    message = "\n".join(_translated(lang, line) for line in text.split("\n"))
    _value, ink, box = _show(display, lang, message, monkeypatch)
    assert box[0] < ink[0] and ink[2] < box[2], (message, ink, box)
    assert box[1] < ink[1] and ink[3] < box[3], (message, ink, box)


def test_a_word_wider_than_the_box_breaks_inside(monkeypatch):
    """A Chinese text has no spaces: it breaks between the characters."""
    text = "支架控制已关闭" * 2
    value, _ink, _box = _show("headless", "zh", text, monkeypatch)
    lines = value.split("\n")
    assert len(lines) == 2 and "".join(lines) == text


def test_wrap_words_to_width_breaks_only_a_word_that_is_too_wide():
    # One unit per character.
    assert wrap_words_to_width("ab cd", len, 5) == ["ab cd"]
    assert wrap_words_to_width("ab cd", len, 3) == ["ab", "cd"]
    assert wrap_words_to_width("abcdefg hi", len, 4) == ["abcd", "efg", "hi"]
    assert wrap_words_to_width("abcdef", len, 3) == ["abc", "def"]
