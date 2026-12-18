"""The mount page of Object Details (ui/mount_page.py)."""

import builtins
import gettext
import time
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from PiFinder.displays import get_display
from PiFinder.mountcontrol_interface import meet_text
from PiFinder.target_follow import MeetPoint
from PiFinder.ui.fonts import Fonts
from PiFinder.types.mount import MountStatus
from PiFinder.ui import mount_page
from PiFinder.ui.base import UIModule
from PiFinder.ui.layout import carousel_layout
from PiFinder.ui.mount_page import (
    CONNECT_ITEM,
    ICON_DOWN,
    ICON_NEXT,
    ICON_UP,
    band_texts,
    PARK_CONFIRM_S,
    PRESS_FLASH_S,
    SETTINGS_ITEM,
    SQUARE_KEY,
    MountPageState,
    _fit,
    _progress,
    MountSetup,
    _status_texts,
    draw_connect_page,
    draw_mount_page,
    is_connected,
    key_labels,
    keypad_boxes,
    long_words,
    one_word,
    step_command,
    step_reset_message,
    two_word_rows,
)

pytestmark = pytest.mark.unit

NOW = 1000.0


def _status(phase="MOUNT_TRACKING", text="Tracking", distance=None):
    return MountStatus(phase, text, distance, 0.25, "SAL-33", NOW)


@pytest.mark.parametrize("display", ["headless", "headless_176", "headless_320"])
@pytest.mark.parametrize(
    "status",
    [
        None,
        _status(),
        _status("MOUNT_TARGET_ACQUISITION_MOVE", "Slewing", 24.6),
        _status("MOUNT_TARGET_ACQUISITION_REFINE", "Refining 2/3", 1.76),
        _status("MOUNT_DRIFT_COMPENSATION", "On target", 0.001),
    ],
)
def test_page_draws_inside_the_screen(display, status):
    d = get_display(display)
    image = Image.new("RGB", (d.resX, d.resY))
    state = MountPageState()
    state.press(5, NOW)
    draw_mount_page(ImageDraw.Draw(image), d, d.fonts, d.colors, status, state, NOW)
    # Something is drawn below the title bar, and the bottom row (STOP) too.
    assert image.crop((0, d.titlebar_height, d.resX, d.resY)).getbbox() is not None
    assert image.crop((0, d.resY - 3, d.resX, d.resY)).getbbox() is not None


def test_key_flash():
    state = MountPageState()
    state.press(8, NOW)
    assert state.flashing(8, NOW + 0.1)
    assert not state.flashing(2, NOW + 0.1)
    assert not state.flashing(8, NOW + PRESS_FLASH_S + 0.01)


def test_progress_of_a_slew():
    state = MountPageState()
    assert _progress(state, _status()) is None
    moving = "MOUNT_TARGET_ACQUISITION_MOVE"
    assert _progress(state, _status(moving, "Slewing", 40.0)) == pytest.approx(0.0)
    state.last_phase = moving
    assert _progress(state, _status(moving, "Slewing", 10.0)) == pytest.approx(0.75)
    # The distance can grow at the start of a slew (a flip): it is the new
    # start distance.
    assert _progress(state, _status(moving, "Slewing", 50.0)) == pytest.approx(0.0)
    # A new slew starts the bar again.
    state.last_phase = "MOUNT_TRACKING"
    assert _progress(state, _status(moving, "Slewing", 5.0)) == pytest.approx(0.0)


def test_fit_cuts_long_text():
    font = get_display("headless").fonts.bold
    assert _fit("ON TARGET", font, 200) == "ON TARGET"
    cut = _fit("REFINING 2/3 WITH A LONG TAIL", font, 60)
    assert cut.endswith("…") and len(cut) * font.width <= 60 + font.width


def test_status_is_live_only_when_fresh(monkeypatch):
    d = get_display("headless")
    old = MountStatus("MOUNT_TRACKING", "Tracking", None, 0.25, "x", time.time() - 60)
    image = Image.new("RGB", (d.resX, d.resY))
    draw_mount_page(ImageDraw.Draw(image), d, d.fonts, d.colors, old, MountPageState())
    fresh = Image.new("RGB", (d.resX, d.resY))
    draw_mount_page(
        ImageDraw.Draw(fresh),
        d,
        d.fonts,
        d.colors,
        MountStatus("MOUNT_TRACKING", "Tracking", None, 0.25, "x", time.time()),
        MountPageState(),
    )
    # The stale page is dimmer: its brightest status pixel is lower.
    band = (0, d.titlebar_height, d.resX, d.titlebar_height + 16)
    assert max(image.crop(band).getextrema()[0]) < max(fresh.crop(band).getextrema()[0])


def test_band_texts_for_each_connection_state():
    assert _status_texts(None, NOW)[:1] == ("NO STATUS",)
    unknown = MountStatus("MOUNT_UNKNOWN", "Not connected", None, 0.25, "SAL-33", NOW)
    phase, _d, detail, live, connected = _status_texts(unknown, NOW)
    assert (phase, detail, live, connected) == (
        "NOT CONNECTED",
        "Press 1 to connect",
        True,
        False,
    )
    failed = MountStatus(
        "MOUNT_UNKNOWN", "Not connected", None, 0.25, "SAL-33", NOW, "Mount not found"
    )
    assert _status_texts(failed, NOW)[2] == "Mount not found"
    connecting = MountStatus(
        "MOUNT_INIT_TELESCOPE", "Connecting", None, 0.25, "SAL-33", NOW
    )
    texts = _status_texts(connecting, NOW)
    assert (texts[0], texts[2], texts[4]) == ("CONNECTING", "SAL-33", False)
    assert _status_texts(_status(), NOW)[4] is True


def test_key_one_is_next_with_a_mount_and_connects_without():
    assert key_labels(True)[1] == (ICON_NEXT, "Next")
    assert key_labels(False)[1][1] == "Connect"


def test_the_step_detail_shows_the_slew_rate():
    status = MountStatus(
        "MOUNT_TRACKING", "Tracking", None, 0.2, "SAL-33", NOW, slew_rate="Centering"
    )
    assert _status_texts(status, NOW)[2] == "step 12.0' · Centering"
    assert _status_texts(_status(), NOW)[2] == "step 15.0'"


@pytest.mark.parametrize("display", ["headless", "headless_176", "headless_320"])
def test_the_step_and_a_long_rate_name_fit_the_band(display):
    d = get_display(display)
    status = MountStatus(
        "MOUNT_TRACKING", "Tracking", None, 0.2, "SAL-33", NOW, slew_rate="Centering"
    )
    detail = _status_texts(status, NOW)[2]
    draw = ImageDraw.Draw(Image.new("RGB", (d.resX, d.resY)))
    assert draw.textlength(detail, font=d.fonts.small.font) <= d.resX


def test_key_seven_parks_or_unparks():
    assert key_labels(True)[7][1] == "Park"
    assert key_labels(True, parked=True)[7][1] == "Unpark"


def test_park_confirmation_times_out_and_cancels():
    state = MountPageState()
    assert state.confirming(NOW) is None
    state.ask("park", NOW)
    assert state.confirming(NOW + PARK_CONFIRM_S - 0.1) == "park"
    assert state.confirming(NOW + PARK_CONFIRM_S + 0.1) is None
    state.ask("unpark", NOW)
    state.cancel()
    assert state.confirming(NOW) is None


def test_square_key_glyph_is_the_one_of_the_other_screens():
    assert SQUARE_KEY == UIModule._SQUARE_


@pytest.mark.parametrize("display", ["headless", "headless_176", "headless_320"])
@pytest.mark.parametrize(
    "command, question", [("park", "PARK MOUNT?"), ("unpark", "UNPARK MOUNT?")]
)
def test_the_band_asks_during_the_confirmation(display, command, question, monkeypatch):
    d = get_display(display)
    drawn = []
    image = Image.new("RGB", (d.resX, d.resY))
    draw = ImageDraw.Draw(image)
    real_text = draw.text

    def text(xy, value, **kwargs):
        drawn.append(value)
        real_text(xy, value, **kwargs)

    monkeypatch.setattr(draw, "text", text)
    state = MountPageState()
    state.ask(command, NOW)
    status = MountStatus(
        "MOUNT_STOPPED", "Parked", None, 0.25, "SAL-33", NOW, parked=True
    )
    draw_mount_page(draw, d, d.fonts, d.colors, status, state, NOW)
    # The line under the band starts with the rest of the phase, which is
    # empty here.
    shown = [value for value in drawn if value]
    assert shown[0] == question
    assert shown[1].startswith(SQUARE_KEY)
    # The second line fits the screen.
    assert d.fonts.small.width * len(shown[1]) <= d.resX
    # Key 7 shows inverted: its cell is the one bright filled box.
    assert _bright_boxes(d, status, state) == 1
    assert _bright_boxes(d, status, MountPageState()) == 0


def _bright_boxes(d, status, state) -> int:
    image = Image.new("RGB", (d.resX, d.resY))
    draw = ImageDraw.Draw(image)
    boxes = []
    real_rectangle = draw.rectangle

    def rectangle(box, **kwargs):
        boxes.append(kwargs.get("fill"))
        real_rectangle(box, **kwargs)

    draw.rectangle = rectangle
    draw_mount_page(draw, d, d.fonts, d.colors, status, state, NOW)
    return boxes.count(d.colors.get(255))


def test_key_numbers_show_after_opening():
    state = MountPageState()
    state.open(NOW)
    assert state.showing_numbers(NOW + 1.0)
    assert not state.showing_numbers(NOW + 2.5)


@pytest.mark.parametrize("display", ["headless", "headless_176", "headless_320"])
@pytest.mark.parametrize(
    "status",
    [
        None,
        MountStatus("MOUNT_UNKNOWN", "", None, 0.25, "SAL-33", NOW, "Mount not found"),
        MountStatus("MOUNT_INIT_TELESCOPE", "", None, 0.25, "SAL-33", NOW),
    ],
)
def test_connect_page_draws_inside_the_screen(display, status):
    d = get_display(display)
    image = Image.new("RGB", (d.resX, d.resY))
    setup = MountSetup("LX200 OnStep", "wifi", "", 9600, "192.168.0.1:9999")
    draw_connect_page(
        ImageDraw.Draw(image),
        d,
        d.fonts,
        d.colors,
        status,
        setup,
        MountPageState(),
        NOW,
    )
    # The last item (Settings) has ink in the bottom slot of the menu.
    box = carousel_layout(d).selection_box
    slot = box[3] - box[1] + 1
    assert image.crop((0, d.resY - slot, d.resX, d.resY)).getbbox() is not None


def _connect_menu(display, item, model="LX200 OnStep", status=None):
    """Draw the connection screen with item selected; return the image."""
    d = get_display(display)
    image = Image.new("RGB", (d.resX, d.resY))
    state = MountPageState()
    state.connect_item = item
    if status is None:
        status = MountStatus("MOUNT_UNKNOWN", "", None, 0.25, "SAL-33", NOW)
    draw_connect_page(
        ImageDraw.Draw(image),
        d,
        d.fonts,
        d.colors,
        status,
        MountSetup(model, "usb", "auto", 9600, ""),
        state,
        NOW,
    )
    return d, image


def _box_lines(d, image) -> list[int]:
    """The rows with a selection-box line: lit at both screen edges in the
    colour of the text-menu selection box."""
    line = d.colors.get(128)
    return [
        y
        for y in range(d.resY)
        if image.getpixel((0, y)) == line and image.getpixel((d.resX - 1, y)) == line
    ]


@pytest.mark.parametrize("display", ["headless", "headless_176", "headless_320"])
def test_connect_menu_draws_the_selection_as_a_text_menu(display):
    d, connect = _connect_menu(display, CONNECT_ITEM)
    _d, settings = _connect_menu(display, SETTINGS_ITEM)
    box = carousel_layout(d).selection_box
    slot = box[3] - box[1] + 1
    # One box, the height of the text-menu selection box, around the
    # selected item: Connect above Settings, Settings at the bottom.
    top_connect, bottom_connect = _box_lines(d, connect)
    top_settings, bottom_settings = _box_lines(d, settings)
    assert bottom_connect - top_connect + 1 == slot
    assert bottom_settings == d.resY - 1
    assert bottom_settings - top_settings + 1 == slot
    assert bottom_connect < top_settings
    # The selected item is at full brightness, the other one is dimmer.
    connect_slot = (0, top_connect + 1, d.resX, bottom_connect)
    settings_slot = (0, top_settings + 1, d.resX, bottom_settings)
    assert connect.crop(connect_slot).getextrema()[0][1] == 255
    assert connect.crop(settings_slot).getextrema()[0][1] < 255
    assert settings.crop(settings_slot).getextrema()[0][1] == 255
    assert settings.crop(connect_slot).getextrema()[0][1] < 255
    # No number labels: the items start at the text indent of the menus.
    indent = carousel_layout(d).text_x
    assert connect.crop((0, top_connect + 1, indent, bottom_connect)).getbbox() is None


def test_connect_menu_shows_connect_dim_without_a_mount():
    d, image = _connect_menu("headless_176", CONNECT_ITEM, model="")
    top, bottom = _box_lines(d, image)
    # Selected, but dim: no mount is selected in the settings.
    brightest = image.crop((0, top + 1, d.resX, bottom)).getextrema()[0][1]
    assert brightest == d.colors.get(96)[0]


def test_connect_menu_selection_stops_at_the_ends_and_resets_at_open():
    state = MountPageState()
    assert state.connect_item == CONNECT_ITEM
    state.scroll_connect_menu(-1)
    assert state.connect_item == CONNECT_ITEM
    state.scroll_connect_menu(1)
    assert state.connect_item == SETTINGS_ITEM
    state.scroll_connect_menu(1)
    assert state.connect_item == SETTINGS_ITEM
    state.open(NOW)
    assert state.connect_item == CONNECT_ITEM


def test_is_connected():
    assert not is_connected(None, NOW)
    assert not is_connected(MountStatus("MOUNT_UNKNOWN", "", None, 0.25, "x", NOW), NOW)
    assert not is_connected(
        MountStatus("MOUNT_INIT_TELESCOPE", "", None, 0.25, "x", NOW), NOW
    )
    assert is_connected(_status(), NOW)
    assert not is_connected(_status(), NOW + 60)


def test_link_text():
    assert MountSetup("x", "usb", "/dev/ttyACM0", 9600, "").link_text() == (
        "USB ttyACM0 9600"
    )
    assert MountSetup("x", "wifi", "", 9600, "10.42.0.23:9998").link_text() == (
        "WiFi 10.42.0.23:9998"
    )
    assert MountSetup("x", "wifi", "", 9600, "").link_text() == "WiFi driver default"


FOLLOW = "MOUNT_TARGET_FOLLOW"
# The band texts of each follow stage, with the distance to the target.
FOLLOW_BANDS = [
    ("slewing", FOLLOW, "Follow slew", 24.6),
    ("slewing far", FOLLOW, "Follow slew", 124.6),
    ("meet wait", FOLLOW, meet_text(453.2, MeetPoint(0.0, 20.0, 225.0)), 0.001),
    ("meet wait far", FOLLOW, meet_text(453.2, MeetPoint(0.0, 20.0, 225.0)), 124.6),
    ("wait", FOLLOW, "Follow in 12s -0.4s", 0.001),
    ("following", FOLLOW, "Following", 0.001),
    ("correction", FOLLOW, "Follow -0.4s", 0.001),
    ("large correction", FOLLOW, "Follow +12.3s", 3.4),
    ("pass", FOLLOW, "Follow pass", 0.001),
    ("pass correction", FOLLOW, "Follow pass -0.4s", 0.001),
    ("pass end", "MOUNT_TRACKING", "Tracking", 0.001),
]


@pytest.mark.parametrize("display", ["headless", "headless_176", "headless_320"])
@pytest.mark.parametrize(
    "phase,text,distance",
    [b[1:] for b in FOLLOW_BANDS],
    ids=[b[0] for b in FOLLOW_BANDS],
)
def test_follow_band_shows_the_whole_status(display, phase, text, distance):
    d = get_display(display)
    image = Image.new("RGB", (d.resX, d.resY))
    draw = ImageDraw.Draw(image)
    status = _status(phase, text, distance)
    band, shown_distance, rest, detail, _live, _connected = band_texts(
        draw, d.fonts, d.resX, status, NOW
    )
    line = rest + detail
    # No ellipsis, and each word of the status is on the band or the line
    # under it, in the same order.
    assert "…" not in band + line
    assert f"{band} {line}".upper().split()[: len(text.split())] == (
        text.upper().split()
    )
    assert shown_distance
    assert line.endswith("step 15.0'")
    # Each line fits the screen width.
    room = d.resX - draw.textlength(shown_distance, font=d.fonts.bold.font) - 2
    assert draw.textlength(band, font=d.fonts.bold.font) <= room
    assert draw.textlength(line, font=d.fonts.small.font) <= d.resX
    draw_mount_page(draw, d, d.fonts, d.colors, status, MountPageState(), NOW)


@pytest.mark.parametrize(
    "text,band,rest",
    [
        ("Meet 7:34 20°SW", "MEET 7:34", "20°SW"),
        ("Follow in 12s -0.4s", "FOLLOW IN 12S", "-0.4s"),
        ("Follow pass -0.4s", "FOLLOW PASS", "-0.4s"),
        ("Follow -0.4s", "FOLLOW -0.4S", ""),
    ],
)
def test_small_screen_puts_the_rest_under_the_band(text, band, rest):
    d = get_display("headless")
    draw = ImageDraw.Draw(Image.new("RGB", (d.resX, d.resY)))
    status = _status(FOLLOW, text, 0.001)
    texts = band_texts(draw, d.fonts, d.resX, status, NOW)
    assert texts[:4] == (band, "<1'", rest, ("  " if rest else "") + "step 15.0'")


def test_a_long_key_label_is_cut_to_its_cell():
    d = get_display("headless")
    drawn = []
    image = Image.new("RGB", (d.resX, d.resY))
    draw = ImageDraw.Draw(image)
    real_text = draw.text

    def text(xy, value, **kwargs):
        drawn.append(value)
        real_text(xy, value, **kwargs)

    draw.text = text
    status = MountStatus("MOUNT_STOPPED", "Parked", None, 0.25, "x", NOW, parked=True)
    labels = {7: ("", "Desaparcar la montura")}
    real_labels = mount_page.key_labels

    def long_labels(*args, **kwargs):
        return {**real_labels(*args, **kwargs), **labels}

    mount_page.key_labels = long_labels
    try:
        draw_mount_page(draw, d, d.fonts, d.colors, status, MountPageState(), NOW)
    finally:
        mount_page.key_labels = real_labels
    cut = [t for t in drawn if t.startswith("Desap")]
    assert cut and cut[0].endswith("…")
    assert len(cut[0]) * d.fonts.small.width <= (d.resX - 4) // 3


def _fonts(d, lang):
    return Fonts(
        d.base_font_size,
        d.bold_font_size,
        d.small_font_size,
        d.large_font_size,
        d.huge_font_size,
        d.resX,
        lang=lang,
    )


def _connected():
    return MountStatus("MOUNT_TRACKING", "Tracking", None, 0.25, "SAL-33", NOW)


def _draw_next_cell(d, fonts, state, monkeypatch, words=None, key=1, status=None):
    """Draw the mount page, and return the texts drawn in the cell of key
    (key 1) with their ink boxes and colours, and the cell."""
    if words is not None:
        monkeypatch.setattr(builtins, "_", lambda text: words.get(text, text))
    image = Image.new("RGB", (d.resX, d.resY))
    draw = ImageDraw.Draw(image)
    real_text = draw.text
    drawn = []

    def text(xy, value, **kwargs):
        font = kwargs["font"]
        anchor = kwargs.get("anchor")
        drawn.append(
            (value, draw.textbbox(xy, value, font=font, anchor=anchor), kwargs["fill"])
        )
        real_text(xy, value, **kwargs)

    draw.text = text
    draw_mount_page(draw, d, fonts, d.colors, status or _connected(), state, NOW)
    box = keypad_boxes(d, fonts)[key]
    inside = [
        t for t in drawn if box[0] <= t[1][0] <= box[2] and box[1] <= t[1][1] <= box[3]
    ]
    return inside, box


LANGUAGES = ["en", "de", "es", "fr", "zh"]


def _translated(lang, word):
    if lang == "en":
        return word
    locale = Path(mount_page.__file__).parent.parent.parent / "locale"
    return gettext.translation("messages", str(locale), [lang]).gettext(word)


@pytest.mark.parametrize("display", ["headless", "headless_176", "headless_320"])
@pytest.mark.parametrize("lang", LANGUAGES + ["long"])
def test_the_next_cell_stays_inside_its_cell(display, lang, monkeypatch):
    d = get_display(display)
    fonts = _fonts(d, "en" if lang == "long" else lang)
    if lang == "long":
        words = {"Next": "Siguiente", "Prev": "Anterior"}
    else:
        words = {w: _translated(lang, w) for w in ("Next", "Prev")}
    inside, box = _draw_next_cell(d, fonts, MountPageState(), monkeypatch, words)
    texts = [t[0] for t in inside]
    assert len(texts) == 2, texts
    # The words, or their cut forms.
    for text, word in zip(texts, (words["Next"], words["Prev"])):
        assert text == word or (text.endswith("…") and word.startswith(text[:-1]))
    # The ink stays inside the outline. The right and the bottom of a
    # Pillow box are exclusive.
    for _text, (x0, y0, x1, y1), _fill in inside:
        assert box[0] < x0 and x1 <= box[2], (texts, box)
        assert box[1] < y0 and y1 <= box[3], (texts, box)


def test_the_default_screen_layouts():
    """On the 128 x 128 screen "Prev" goes below "Next" in the small font.
    On the larger screens both words use the base font."""
    for display, prev_font in (
        ("headless", "small"),
        ("headless_176", "base"),
        ("headless_320", "base"),
    ):
        d = get_display(display)
        draw = ImageDraw.Draw(Image.new("RGB", (d.resX, d.resY)))
        box = keypad_boxes(d, d.fonts)[1]
        rows = two_word_rows(
            draw, "Next", "Prev", d.fonts, box[2] - box[0] - 3, box[3] - box[1] - 1
        )
        words = [[text for text, _font in row] for row in rows]
        assert words in ([["Next"], ["Prev"]], [["Next", "Prev"]]), display
        assert rows[0][0][1] is d.fonts.base
        assert rows[-1][-1][1] is getattr(d.fonts, prev_font), display


def test_next_is_bright_and_prev_dim(monkeypatch):
    d = get_display("headless")
    inside, _box = _draw_next_cell(d, d.fonts, MountPageState(), monkeypatch)
    fills = {text: fill for text, _b, fill in inside}
    assert fills == {"Next": d.colors.get(255), "Prev": d.colors.get(96)}


def test_a_held_long_press_swaps_the_colours(monkeypatch):
    d = get_display("headless")
    state = MountPageState()
    state.long_press(1, held=True, now=NOW - 5)
    inside, _box = _draw_next_cell(d, d.fonts, state, monkeypatch)
    fills = {text: fill for text, _b, fill in inside}
    assert fills == {"Next": d.colors.get(96), "Prev": d.colors.get(255)}
    # The release: the normal colours again.
    state.release()
    inside, _box = _draw_next_cell(d, d.fonts, state, monkeypatch)
    fills = {text: fill for text, _b, fill in inside}
    assert fills["Prev"] == d.colors.get(96)


def _parked():
    return MountStatus(
        "MOUNT_STOPPED", "Parked", None, 0.25, "SAL-33", NOW, parked=True
    )


@pytest.mark.parametrize("display", ["headless", "headless_176", "headless_320"])
@pytest.mark.parametrize("lang", LANGUAGES + ["long"])
@pytest.mark.parametrize("parked", [False, True])
def test_the_park_cell_stays_inside_its_cell(display, lang, parked, monkeypatch):
    """Key 7 shows "Park" (or "Unpark") and "Track", with the fit rules of
    key 1. On a parked mount "Unpark" stands alone when the two words do
    not both fit uncut."""
    d = get_display(display)
    fonts = _fonts(d, "en" if lang == "long" else lang)
    if lang == "long":
        words = {"Park": "Aparcar", "Unpark": "Desaparcar", "Track": "Seguimiento"}
    else:
        words = {w: _translated(lang, w) for w in ("Park", "Unpark", "Track")}
    status = _parked() if parked else None
    inside, box = _draw_next_cell(
        d, fonts, MountPageState(), monkeypatch, words, key=7, status=status
    )
    texts = [t[0] for t in inside]
    first = words["Unpark"] if parked else words["Park"]
    if parked and len(texts) == 1:
        # "Unpark" alone: the two words did not both fit uncut.
        assert texts[0] == first or (
            texts[0].endswith("…") and first.startswith(texts[0][:-1])
        )
    else:
        assert len(texts) == 2, texts
        if parked:
            assert texts == [first, words["Track"]], texts
    for text, word in zip(texts, (first, words["Track"])):
        assert text == word or (text.endswith("…") and word.startswith(text[:-1]))
    for _text, (x0, y0, x1, y1), _fill in inside:
        assert box[0] < x0 and x1 <= box[2], (texts, box)
        assert box[1] < y0 and y1 <= box[3], (texts, box)


def test_park_is_bright_and_track_dim_and_a_hold_swaps_them(monkeypatch):
    d = get_display("headless")
    state = MountPageState()
    inside, _box = _draw_next_cell(d, d.fonts, state, monkeypatch, key=7)
    fills = {text: fill for text, _b, fill in inside}
    assert fills == {"Park": d.colors.get(255), "Track": d.colors.get(96)}
    state.long_press(7, held=True, now=NOW - 5)
    inside, _box = _draw_next_cell(d, d.fonts, state, monkeypatch, key=7)
    fills = {text: fill for text, _b, fill in inside}
    assert fills == {"Park": d.colors.get(96), "Track": d.colors.get(255)}
    # Key 1 keeps its colours.
    inside, _box = _draw_next_cell(d, d.fonts, state, monkeypatch, key=1)
    assert {text: fill for text, _b, fill in inside}["Next"] == d.colors.get(255)
    state.release()
    inside, _box = _draw_next_cell(d, d.fonts, state, monkeypatch, key=7)
    assert {text: fill for text, _b, fill in inside}["Track"] == d.colors.get(96)


def test_the_parked_cell_shows_unpark_and_track(monkeypatch):
    d = get_display("headless")
    inside, _box = _draw_next_cell(
        d, d.fonts, MountPageState(), monkeypatch, key=7, status=_parked()
    )
    assert [t[0] for t in inside] == ["Unpark", "Track"]


@pytest.mark.parametrize(
    "display, lang, shown",
    [
        # Two words cut on 128 px: "Unpark" alone, in full when it fits.
        ("headless", "zh", "解除归位"),
        ("headless", "de", "Entpar…"),
        ("headless", "fr", "Déparq…"),
        ("headless_176", "es", "Desapar…"),
        # Both words fit: both stay.
        ("headless_176", "zh", None),
        ("headless_320", "de", None),
    ],
)
def test_a_parked_cell_shows_unpark_alone_when_both_do_not_fit(
    display, lang, shown, monkeypatch
):
    d = get_display(display)
    words = {w: _translated(lang, w) for w in ("Unpark", "Track")}
    inside, _box = _draw_next_cell(
        d, _fonts(d, lang), MountPageState(), monkeypatch, words, 7, _parked()
    )
    texts = [t[0] for t in inside]
    if shown is None:
        assert texts == [words["Unpark"], words["Track"]]
    else:
        assert texts == [shown]


def test_one_word_uses_the_base_font_then_the_small_font_then_cuts():
    d = get_display("headless")
    draw = ImageDraw.Draw(Image.new("RGB", (d.resX, d.resY)))
    fonts = d.fonts
    assert one_word(draw, "Unpark", fonts, 100) == ("Unpark", fonts.base)
    base_w = draw.textlength("Unpark", font=fonts.base.font)
    small_w = draw.textlength("Unpark", font=fonts.small.font)
    assert small_w < base_w
    assert one_word(draw, "Unpark", fonts, int(small_w)) == ("Unpark", fonts.small)
    text, font = one_word(draw, "Unpark", fonts, int(small_w) - 1)
    assert font is fonts.small and text.endswith("…")


def test_the_long_press_words():
    assert long_words() == {1: "Prev", 7: "Track"}


def test_the_step_command_and_message():
    assert step_command(None) is None
    assert step_command(0.0) is None
    assert step_command(1.0) == {"type": "set_step_size", "step_size": 0.2, "tfov": 1.0}
    assert step_reset_message() == "Step reset\n20% of field"


def test_a_long_press_without_release_shows_for_the_flash_time():
    state = MountPageState()
    state.long_press(1, held=False, now=NOW)
    assert state.showing_long(1, NOW + 0.1)
    assert not state.showing_long(1, NOW + PRESS_FLASH_S + 0.01)
    assert not state.showing_long(5, NOW + 0.1)


def test_a_short_press_flashes_the_whole_cell(monkeypatch):
    d = get_display("headless")
    state = MountPageState()
    state.press(1, NOW)
    inside, _box = _draw_next_cell(d, d.fonts, state, monkeypatch)
    assert {fill for _t, _b, fill in inside} == {d.colors.get(0)}


def _band_texts(d, state, fonts=None):
    drawn = []
    image = Image.new("RGB", (d.resX, d.resY))
    draw = ImageDraw.Draw(image)
    real_text = draw.text

    def text(xy, value, **kwargs):
        drawn.append((value, kwargs["font"]))
        real_text(xy, value, **kwargs)

    draw.text = text
    draw_mount_page(draw, d, fonts or d.fonts, d.colors, _connected(), state, NOW)
    # The band draws the rest of the phase before the detail: empty here.
    drawn = [part for part in drawn if part[0]]
    return drawn[0], drawn[1], draw


@pytest.mark.parametrize("display", ["headless", "headless_176", "headless_320"])
def test_the_band_asks_for_the_goto(display):
    d = get_display(display)
    state = MountPageState()
    state.ask("goto", NOW, name="NGC 7000")
    (question, font), (hint, small), draw = _band_texts(d, state)
    assert question == "GOTO NGC 7000?"
    assert draw.textlength(question, font=font) <= d.resX
    # The hint has the arrows and the square key, and fits the screen.
    assert hint == f"{ICON_UP}{ICON_DOWN} list  {SQUARE_KEY} GOTO"
    assert draw.textlength(hint, font=small) <= d.resX
    # The GOTO key shows inverted: its cell is the one bright filled box.
    assert _bright_boxes(d, _connected(), state) == 1


def test_a_long_name_asks_for_next_or_prev():
    d = get_display("headless")
    state = MountPageState()
    state.ask("goto", NOW, name="Very Long Object Name")
    (question, _font), _hint, _draw = _band_texts(d, state)
    assert question == "GOTO NEXT?"
    state.ask("goto", NOW, name="Very Long Object Name", back=True)
    (question, _font), _hint, _draw = _band_texts(d, state)
    assert question == "GOTO PREV?"


@pytest.mark.parametrize("lang", LANGUAGES)
def test_the_goto_hint_fits_128_px_in_each_language(lang):
    d = get_display("headless")
    fonts = _fonts(d, lang)
    hint = _translated(lang, "{up}{down} list  {square} GOTO").format(
        up=ICON_UP, down=ICON_DOWN, square=SQUARE_KEY
    )
    question = _translated(lang, "GOTO NEXT?")
    draw = ImageDraw.Draw(Image.new("RGB", (d.resX, d.resY)))
    assert draw.textlength(hint, font=fonts.small.font) <= d.resX
    assert draw.textlength(question, font=fonts.bold.font) <= d.resX - 4


@pytest.mark.parametrize("lang", LANGUAGES)
@pytest.mark.parametrize("distance", ["12.3°", "180.0°"])
def test_no_tracking_and_a_distance_fit_128_px_in_each_language(lang, distance):
    d = get_display("headless")
    fonts = _fonts(d, lang)
    phase = _translated(lang, "No tracking").upper()
    draw = ImageDraw.Draw(Image.new("RGB", (d.resX, d.resY)))
    # The room of the phase text in draw_mount_page.
    room = d.resX - (int(draw.textlength(distance, font=fonts.bold.font)) + 2) - 4
    assert draw.textlength(phase, font=fonts.bold.font) <= room
    assert _fit(phase, fonts.bold, room) == phase
