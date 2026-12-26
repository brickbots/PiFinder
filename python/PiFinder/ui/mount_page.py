"""The mount page of Object Details: a live status band and a map of the
keypad, with each mount function drawn where its key is.

    7 Park   8 N    9 Step+
      Track
    4 W      5 GOTO 6 E
    1 Next   2 S    3 Step-
      Prev
         0 STOP (full width)

Key 7 parks the mount, or unparks a parked mount, after a confirmation with
the square key. A long press of key 7 turns the tracking setting on or off.
Key 1 shows the next object of the list, and a long press of key 1 the
previous one. Then the square key confirms a GOTO to it, as key 5 does.
During that confirmation key 1, its long press and the up and down arrows
step through the list. A confirmation shows as a popup box over the keypad
map (ConfirmPopup). The cells of keys 1 and 7 show the word of the short
press bright and the word of the long press dim. During a long press the
colours change places. When "Unpark" and "Track" do not both fit uncut, the
cell of a parked mount shows "Unpark" alone. Keys 3 and 9 set the step, and with it the slew rate
of a held arrow. The marking menu syncs the mount to the plate solve (SYNC),
and opens the mount status, the mount settings and the help.

The geometry comes from the display resolution and the font metrics, so the
page fits the 128, 176 and 320 pixel screens.
"""

import math
import time
from dataclasses import dataclass, field
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Optional

from PIL import Image, ImageDraw

from PiFinder.object_images.image_utils import cardinal_vectors
from PiFinder.types.mount import (
    DISTANCE_PHASES,
    MountStatus,
    compass_letter,  # noqa: F401 (the screens import it from here)
    format_distance,
    format_step,
    is_connected,  # noqa: F401 (the screens import it from here)
)
from PiFinder.ui.layout import carousel_layout
from PiFinder.ui.ui_utils import wrap_words_to_width

if TYPE_CHECKING:

    def _(a) -> Any:
        return a


# Nerd Font (Font Awesome) icons in the PiFinder fonts.
ICON_UP = ""
ICON_DOWN = ""
ICON_LEFT = ""
ICON_RIGHT = ""
ICON_GOTO = ""
ICON_NEXT = "\uf051"
ICON_INIT = ""
ICON_PLUS = ""
ICON_MINUS = ""
ICON_STOP = ""

# The square key, as other screens name it (UIModule._SQUARE_).
SQUARE_KEY = "\U000f0764"
ICON_PARK = "\uf288"

# The items of the connection screen, top to bottom.
CONNECT_ITEM = 0
SETTINGS_ITEM = 1
# Park or unpark, and with a long press tracking on or off.
PARK_KEY = 7
# Next object, and with a long press the previous object.
NEXT_KEY = 1
GOTO_KEY = 5
# The square key confirms a park, an unpark or a GOTO for this time
# (seconds).
PARK_CONFIRM_S = 10.0

# The direction keys: number key -> screen direction (x right, y down).
ARROW_KEYS = {8: (0.0, -1.0), 2: (0.0, 1.0), 4: (-1.0, 0.0), 6: (1.0, 0.0)}
ARROW_ICONS = {8: ICON_UP, 2: ICON_DOWN, 4: ICON_LEFT, 6: ICON_RIGHT}

# Key -> (row, column) on the keypad. 0 spans the bottom row.
KEY_CELLS = {
    7: (0, 0),
    8: (0, 1),
    9: (0, 2),
    4: (1, 0),
    5: (1, 1),
    6: (1, 2),
    1: (2, 0),
    2: (2, 1),
    3: (2, 2),
}
STOP_KEY = 0
# How long a pressed key shows inverted (seconds).
PRESS_FLASH_S = 0.35
# How long the cells show their key numbers after the page opens (seconds).
KEY_NUMBERS_S = 2.0

# Keys that need a connected mount.
_MOVE_KEYS = (2, 3, 4, 5, 6, 7, 8, 9, 0)

# The manual move step as a part of the true field of view.
STEP_OF_TFOV = 0.2

# Phases that move the mount: the distance bar shows the progress.
_MOVING_PHASES = ("MOUNT_TARGET_ACQUISITION_MOVE", "MOUNT_TARGET_ACQUISITION_REFINE")


def key_labels(
    connected: bool = True,
    letters: Optional[dict[int, str]] = None,
    parked: bool = False,
) -> dict[int, tuple[str, str]]:
    """Key -> (icon, label). The labels are short: a cell is about 40 px.
    ``letters`` is the compass point each direction key moves to now.
    ``parked``: key 7 unparks."""
    letters = letters or {8: _("N"), 2: _("S"), 4: _("W"), 6: _("E")}
    return {
        PARK_KEY: (ICON_PARK, _("Unpark") if parked else _("Park")),
        8: (ICON_UP, letters[8]),
        9: (ICON_PLUS, _("Step")),
        4: (ICON_LEFT, letters[4]),
        5: (ICON_GOTO, _("GOTO")),
        6: (ICON_RIGHT, letters[6]),
        NEXT_KEY: (ICON_NEXT, _("Next")) if connected else (ICON_INIT, _("Connect")),
        2: (ICON_DOWN, letters[2]),
        3: (ICON_MINUS, _("Step")),
        STOP_KEY: (ICON_STOP, _("STOP")),
    }


def long_words() -> dict[int, str]:
    """Key -> the word of its long press, for the keys that have one."""
    return {NEXT_KEY: _("Prev"), PARK_KEY: _("Track")}


def step_command(tfov: Optional[float]) -> Optional[dict]:
    """The mount command that sets the manual move step to STEP_OF_TFOV of
    the true field of view (degrees), or None without a field of view. The
    field of view also sets the keep centred limit."""
    if not tfov:
        return None
    return {"type": "set_step_size", "step_size": tfov * STEP_OF_TFOV, "tfov": tfov}


def step_reset_message() -> str:
    """The message after a reset of the step to STEP_OF_TFOV of the field."""
    # No "%" in the msgid: Babel reads "% o" as a placeholder.
    percent = f"{STEP_OF_TFOV * 100:.0f}%"
    return _("Step reset") + "\n" + _("{percent} of field").format(percent=percent)


@dataclass
class MountPageState:
    """What the page remembers between frames. Its times are from
    time.monotonic(): a change of the system clock (GPS lock) does not
    change how long a confirmation or a key flash shows."""

    pressed_key: Optional[int] = None
    pressed_at: float = 0.0
    # When the page opened: the cells show their key numbers for a moment.
    opened_at: float = 0.0
    # The direction key whose arrow is held down (a continuous move).
    held_key: Optional[int] = None
    # The largest distance of the current slew, for the progress bar.
    slew_start_distance: Optional[float] = None
    last_phase: str = field(default="")
    # The command that the square key confirms ("park", "unpark" or
    # "goto"), and until when (time.monotonic()). For "goto": the name of the
    # object, True when the step went back in the list, and the altitude
    # of the object (degrees, None without the location or the time).
    confirm_command: Optional[str] = None
    confirm_until: float = 0.0
    confirm_name: str = ""
    confirm_back: bool = False
    confirm_altitude: Optional[float] = None
    # The GOTO confirmation starts a follow (a satellite, a comet or an
    # asteroid that moves fast), so the popup says Follow.
    confirm_follow: bool = False
    # A long press of a key: the key, when, and True while the key is still
    # down (a release event follows).
    long_key: Optional[int] = None
    long_at: float = 0.0
    long_held: bool = False
    # An arrow held during a confirmation: it made one step in the list
    # (GOTO) or cancelled the confirmation (park), and its repeats and
    # release do nothing.
    step_held: bool = False
    # The selected item of the connection screen.
    connect_item: int = CONNECT_ITEM

    def press(self, key: int, now: Optional[float] = None) -> None:
        self.pressed_key = key
        self.pressed_at = time.monotonic() if now is None else now

    def flashing(self, key: int, now: float) -> bool:
        if self.held_key == key:
            return True
        return self.pressed_key == key and now - self.pressed_at < PRESS_FLASH_S

    def open(self, now: Optional[float] = None) -> None:
        self.opened_at = time.monotonic() if now is None else now
        self.connect_item = CONNECT_ITEM

    def scroll_connect_menu(self, direction: int) -> None:
        """Move the selection of the connection screen up (-1) or down (1).
        As in a text menu, it stops at the first and at the last item."""
        self.connect_item = min(
            max(self.connect_item + direction, CONNECT_ITEM), SETTINGS_ITEM
        )

    def showing_numbers(self, now: float) -> bool:
        return now - self.opened_at < KEY_NUMBERS_S

    def ask(
        self,
        command: str,
        now: Optional[float] = None,
        name: str = "",
        back: bool = False,
        altitude: Optional[float] = None,
        follow: bool = False,
    ) -> None:
        """Start the confirmation of a park, an unpark, or a GOTO to the
        object ``name`` at ``altitude`` degrees. ``follow``: the GOTO
        follows a moving object."""
        self.confirm_command = command
        self.confirm_until = (time.monotonic() if now is None else now) + PARK_CONFIRM_S
        self.confirm_name = name
        self.confirm_back = back
        self.confirm_altitude = altitude
        self.confirm_follow = follow

    def confirming(self, now: Optional[float] = None) -> Optional[str]:
        """The command that waits for the square key, or None. The
        confirmation ends after PARK_CONFIRM_S."""
        now = time.monotonic() if now is None else now
        if self.confirm_command is not None and now >= self.confirm_until:
            self.confirm_command = None
        return self.confirm_command

    def cancel(self) -> None:
        self.confirm_command = None

    def long_press(self, key: int, held: bool, now: Optional[float] = None) -> None:
        """A long press of key. ``held``: the key is still down."""
        self.long_key = key
        self.long_at = time.monotonic() if now is None else now
        self.long_held = held

    def release(self) -> None:
        """The key of a held long press went up."""
        self.long_held = False

    def showing_long(self, key: int, now: float) -> bool:
        """True while the cell of key shows its long press: while the key
        is down, or for PRESS_FLASH_S after a long press without a release
        event."""
        if self.long_key != key:
            return False
        return self.long_held or now - self.long_at < PRESS_FLASH_S


def sky_directions(
    mode: str, roll: Optional[float], flip: bool, flop: bool
) -> dict[int, tuple[float, float]]:
    """For each direction key, the move on the sky as (north, east) parts.

    "eyepiece": a key moves towards what is in that direction of the
    eyepiece view (8 brings the sky at the top of the view to the centre).
    The view is the POSS image orientation of Object Details: 180° plus the
    solve roll, then the telescope's flip and flop (ADR 0003).
    "compass", or no roll yet: north up and east left.
    """
    if mode == "eyepiece" and roll is not None:
        n, e = cardinal_vectors(180.0 + roll, -1 if flop else 1, -1 if flip else 1)
    else:
        n, e = (0.0, -1.0), (-1.0, 0.0)
    return {
        key: (dx * n[0] + dy * n[1], dx * e[0] + dy * e[1])
        for key, (dx, dy) in ARROW_KEYS.items()
    }


@dataclass(frozen=True)
class MountSetup:
    """The configured mount, for the connection screen."""

    model: str
    connection: str
    port: str
    baud: int
    address: str

    def link_text(self) -> str:
        if self.connection == "wifi":
            return _("WiFi") + " " + (self.address or _("driver default"))
        port = self.port.rsplit("/", 1)[-1]
        return f"USB {port} {self.baud}"


def _wrap(text: str, font, width: int, lines: int) -> list[str]:
    """Split text into at most ``lines`` lines of ``width`` pixels."""
    chars = max(1, width // max(font.width, 1))
    out: list[str] = []
    line = ""
    for word in text.split():
        candidate = f"{line} {word}".strip()
        if len(candidate) <= chars:
            line = candidate
            continue
        out.append(line)
        line = word
    if line:
        out.append(line)
    if len(out) > lines:
        out = out[:lines]
        out[-1] = _fit(out[-1] + " …", font, width)
    return [_fit(x, font, width) for x in out]


def _fit(text: str, font, width: int) -> str:
    """Cut text to the width in pixels (the fonts are monospaced)."""
    chars = max(1, width // max(font.width, 1))
    return text if len(text) <= chars else text[: chars - 1] + "…"


def _split_band(text: str, font, width: int) -> tuple[str, str]:
    """Split text into the words that fit ``width`` pixels and the rest.
    A first word that is too long is cut, and the rest is empty."""
    chars = max(1, width // max(font.width, 1))
    if len(text) <= chars:
        return text, ""
    words = text.split()
    head = ""
    for index, word in enumerate(words):
        candidate = f"{head} {word}".strip()
        if len(candidate) > chars:
            break
        head = candidate
    if not head:
        return _fit(text, font, width), ""
    return head, " ".join(words[index:])


def _cut(text: str, font, width: int) -> str:
    """Cut text to the measured width in pixels, with "…" at the end. It
    also fits wide characters, such as Chinese."""
    if _text_width(text, font) <= width:
        return text
    while text and _text_width(text + "…", font) > width:
        text = text[:-1]
    return text + "…"


def _centered(draw, box, text: str, font, fill) -> None:
    x0, y0, x1, y1 = box
    width = _text_width(text, font)
    draw.text(
        (x0 + (x1 - x0 - width) / 2, y0 + (y1 - y0 - font.height) / 2),
        text,
        font=font.font,
        fill=fill,
    )


# The keypad map: 3 columns, 3 rows of keys and a full-width STOP row.
KEYPAD_GAP = 2
KEYPAD_ROWS = 4


def keypad_top(display_class, fonts) -> int:
    """The y of the keypad map: below the status band and the progress
    bar."""
    top = display_class.titlebar_height + 2
    return top + fonts.bold.height + 2 + fonts.small.height + 3 + 4


def keypad_boxes(display_class, fonts) -> dict[int, tuple[int, int, int, int]]:
    """Key -> (x0, y0, x1, y1) of its cell, the corners included."""
    width = display_class.resX
    height = display_class.resY
    y = keypad_top(display_class, fonts)
    gap, rows = KEYPAD_GAP, KEYPAD_ROWS
    cell_h = (height - y - gap * (rows - 1)) // rows
    cell_w = (width - gap * 2) // 3

    def cell_box(row: int, col: int, span: int = 1) -> tuple[int, int, int, int]:
        x0 = col * (cell_w + gap)
        y0 = y + row * (cell_h + gap)
        x1 = x0 + cell_w * span + gap * (span - 1) - 1
        y1 = y0 + cell_h - 1
        # The last column and row take the pixels the division left over.
        if col + span == 3:
            x1 = width - 1
        if row == rows - 1:
            y1 = height - 1
        return x0, y0, x1, y1

    boxes = {key: cell_box(row, col) for key, (row, col) in KEY_CELLS.items()}
    boxes[STOP_KEY] = cell_box(rows - 1, 0, span=3)
    return boxes


# Pixels between the rows of a cell with two rows.
ROW_GAP = 1

# The page draws the same few labels in each frame, so the functions that
# measure them keep their results. This drawing only measures text. It has
# the image mode of the screens.
_MEASURE = ImageDraw.Draw(Image.new("RGB", (1, 1)))
# A text and its font.
Part = tuple[str, Any]
# The text of one key.
Rows = tuple[tuple[Part, ...], ...]


@lru_cache(maxsize=256)
def _text_width(text: str, font) -> float:
    """The width of a text in pixels."""
    return _MEASURE.textlength(text, font=font.font)


def _gap(fonts) -> int:
    """Pixels between the word and the offset on one row."""
    return max(2, fonts.small.width // 2)


@lru_cache(maxsize=64)
def _row_ink(row: tuple[Part, ...], gap: int) -> tuple[int, int, int, int]:
    """The ink box (left, top, right, bottom) of a row of (text, font) parts
    drawn from x 0 on a baseline at y 0, with ``gap`` pixels between the
    parts."""
    x = 0.0
    left, top, right, bottom = math.inf, math.inf, -math.inf, -math.inf
    for index, (text, font) in enumerate(row):
        if index:
            x += gap
        ink = _MEASURE.textbbox((x, 0), text, font=font.font, anchor="ls")
        left, top = min(left, ink[0]), min(top, ink[1])
        right, bottom = max(right, ink[2]), max(bottom, ink[3])
        x += _text_width(text, font)
    return int(left), int(top), int(math.ceil(right)), int(bottom)


def _rows_size(rows: Rows, gap: int) -> tuple[int, int]:
    """The width and the height of the ink of rows of parts."""
    boxes = [_row_ink(row, gap) for row in rows]
    width = max(box[2] - box[0] for box in boxes)
    height = sum(box[3] - box[1] for box in boxes) + ROW_GAP * (len(rows) - 1)
    return width, height


@lru_cache(maxsize=32)
def two_word_rows(word: str, long_word: str, fonts, room_w: int, room_h: int) -> Rows:
    """The text of a key with a long press: rows of (text, font) parts, the
    word of the short press first ("Next", "Park") and the word of the long
    press second ("Prev", "Track"). The first word uses the base font, as
    the labels of the other keys. The first layout whose ink fits in
    room_w x room_h wins: both words on one row, the second word in the
    small font on that row, the two words on two rows, the second word in
    the small font below, both words in the small font on two rows cut to
    the width. Else both words in the small font on one row, each cut to
    half the width."""
    gap = _gap(fonts)
    first = (word, fonts.base)
    layouts: list[Rows] = [
        ((first, (long_word, fonts.base)),),
        ((first, (long_word, fonts.small)),),
        ((first,), ((long_word, fonts.base),)),
        ((first,), ((long_word, fonts.small),)),
        (
            ((_cut(word, fonts.small, room_w), fonts.small),),
            ((_cut(long_word, fonts.small, room_w), fonts.small),),
        ),
    ]
    for rows in layouts:
        width, height = _rows_size(rows, gap)
        if width <= room_w and height <= room_h:
            return rows
    half = (room_w - gap) // 2
    return (
        (
            (_cut(word, fonts.small, half), fonts.small),
            (_cut(long_word, fonts.small, half), fonts.small),
        ),
    )


def one_word(word: str, fonts, room_w: int) -> Part:
    """(text, font) of a single word in room_w pixels: the base font, the
    small font, or the small font cut to the width."""
    for font in (fonts.base, fonts.small):
        if _text_width(word, font) <= room_w:
            return word, font
    return _cut(word, fonts.small, room_w), fonts.small


def _draw_rows(draw, box, rows: Rows, fonts, fills) -> None:
    """Draw rows of (text, font) parts with their ink centred in the box.
    ``fills`` has the colour of each part, in reading order."""
    gap = _gap(fonts)
    x0, y0, x1, y1 = box
    inks = [_row_ink(row, gap) for row in rows]
    _width, height = _rows_size(rows, gap)
    top = y0 + (y1 - y0 + 1 - height) // 2
    colours = iter(fills)
    for row, (left, ink_top, right, ink_bottom) in zip(rows, inks):
        x = x0 + (x1 - x0 + 1 - (right - left)) // 2 - left
        baseline = top - ink_top
        for index, (text, font) in enumerate(row):
            if index:
                x += gap
            fill = next(colours)
            draw.text((x, baseline), text, font=font.font, fill=fill, anchor="ls")
            x += _text_width(text, font)
        top += ink_bottom - ink_top + ROW_GAP


def goto_question(
    draw, name: str, altitude: Optional[float], font, width: int, follow: bool = False
) -> str:
    """The question of a GOTO confirmation, "GoTo <name>?" or, for a
    follow, "Follow <name>?", and the altitude of the object when it is
    known ("GoTo M 31? 42°"). The name is cut with "…" until the question
    fits in width pixels."""
    if follow:
        # TRANSLATORS: question in the mount confirmation popup; {name} is a
        # moving object (a satellite) that the mount follows.
        template = _("Follow {name}?")
    else:
        # TRANSLATORS: question in the mount confirmation popup; {name} is
        # the object. The altitude follows it, for example "GoTo M 31? 42°".
        template = _("GoTo {name}?")
    suffix = "" if altitude is None else f" {round(altitude):d}°"
    question = template.format(name=name) + suffix
    cut = name
    while cut and draw.textlength(question, font=font.font) > width:
        cut = cut[:-1]
        question = template.format(name=cut.rstrip() + "…") + suffix
    return question


# The confirmation popup has the style of UIModule.message: a box 5 px in
# from the screen sides, a black shadow 5 px down and right, an outline in
# colour 128, and 4 px of air at each side of the text.
POPUP_X = 5
POPUP_AIR = 4
POPUP_SHADOW = 5
# Pixels between the text and the top and the bottom of the box, and
# between two lines.
POPUP_PAD_Y = 5
POPUP_LINE_GAP = 2


def popup_text_width(display_class) -> int:
    """The width in pixels of a line of text in the confirmation popup."""
    return display_class.resX - 2 * POPUP_X - 2 * POPUP_AIR


@dataclass(frozen=True)
class ConfirmPopup:
    """A mount confirmation: the question and a hint with the keys that
    answer it. It draws as a popup box over the keypad map."""

    question: str
    hint: str

    def lines(self, draw, fonts, width: int) -> list[tuple[str, Any]]:
        """(text, font) of each line of the popup, each at most ``width``
        pixels. The question uses the bold font, as the messages do. The
        hint uses the base font when it fits on one line, else the small
        font. A line wider than the box goes on to the next line at a
        space, or inside a word wider than the box."""
        hint_font = fonts.base
        if draw.textlength(self.hint, font=fonts.base.font) > width:
            hint_font = fonts.small
        out: list[tuple[str, Any]] = []
        for text, font in ((self.question, fonts.bold), (self.hint, hint_font)):
            for line in wrap_words_to_width(text, font.font.getlength, width):
                out.append((line, font))
        return out

    def draw(self, draw, display_class, fonts, colors, top: int) -> tuple:
        """Draw the popup centred over the area from y ``top`` to the bottom
        of the screen, below the title bar. Return the box (x0, y0, x1,
        y1)."""
        lines = self.lines(draw, fonts, popup_text_width(display_class))
        text_h = sum(font.height for _text, font in lines)
        text_h += POPUP_LINE_GAP * (len(lines) - 1)
        # The height of a message box, or more for more lines.
        box_h = max(round(display_class.resY * 40 / 128), text_h + 2 * POPUP_PAD_Y)
        y0 = top + (display_class.resY - top - box_h) // 2
        y0 = max(y0, display_class.titlebar_height + 1)
        box = (POPUP_X, y0, display_class.resX - POPUP_X, y0 + box_h)
        draw.rectangle(
            (
                box[0] + POPUP_SHADOW,
                box[1] + POPUP_SHADOW,
                box[2] + POPUP_SHADOW,
                box[3] + POPUP_SHADOW,
            ),
            fill=colors.get(0),
        )
        draw.rectangle(box, fill=colors.get(0), outline=colors.get(128))
        y = y0 + (box_h - text_h) // 2
        for text, font in lines:
            # The question is bright, the hint dimmer.
            fill = colors.get(255) if font is fonts.bold else colors.get(192)
            text_w = draw.textlength(text, font=font.font)
            x = box[0] + (box[2] - box[0] - text_w) / 2
            draw.text((x, y), text, font=font.font, fill=fill)
            y += font.height + POPUP_LINE_GAP
        return box


def confirm_popup(
    draw, state: MountPageState, command: Optional[str], width: int, font
) -> Optional[ConfirmPopup]:
    """The popup of the confirmation ``command``, or None. ``width`` and
    ``font`` are the room and the font of the question."""
    if command == "goto":
        question = goto_question(
            draw,
            state.confirm_name,
            state.confirm_altitude,
            font,
            width,
            follow=state.confirm_follow,
        )
        if state.confirm_follow:
            # TRANSLATORS: hint in the mount confirmation popup of a follow.
            # {square} is the square key, {up}{down} are the arrow keys that
            # step through the list.
            hint = _("{square} Follow, {up}{down} list")
        else:
            # TRANSLATORS: hint in the mount confirmation popup. {square} is
            # the square key, {up}{down} are the arrow keys that step through
            # the list.
            hint = _("{square} GoTo, {up}{down} list")
        hint = hint.format(square=SQUARE_KEY, up=ICON_UP, down=ICON_DOWN)
        return ConfirmPopup(question, hint)
    if command in ("park", "unpark"):
        question = _("Unpark mount?") if command == "unpark" else _("Park mount?")
        # TRANSLATORS: {square} is the square key. Keep it short (128 px).
        hint = _("{square} yes, other key no").format(square=SQUARE_KEY)
        return ConfirmPopup(question, hint)
    return None


def _status_texts(
    status: Optional[MountStatus], now: float
) -> tuple[str, str, str, bool, bool]:
    """(phase, distance, detail, live, connected) for the status band."""
    if status is None or status.is_stale(now):
        return _("NO STATUS"), "", _("No answer yet"), False, False
    if status.phase == "MOUNT_UNKNOWN":
        detail = status.error or _("Press 1 to connect")
        return _("NOT CONNECTED"), "", detail, True, False
    if status.phase == "MOUNT_INIT_TELESCOPE":
        return _("CONNECTING"), "", status.model, True, False
    distance = ""
    if status.distance_deg is not None and status.phase in DISTANCE_PHASES:
        distance = format_distance(status.distance_deg)
    detail = _("step") + " " + format_step(status.step_deg)
    if status.refine_stopped:
        # The next action comes first, in the place of the slew rate.
        # TRANSLATORS: the 5 is the key that starts the goto again. Keep it
        # short (128 px, with the step after it).
        detail = _("5 try again") + " · " + detail
    elif status.slew_rate:
        detail += " · " + status.slew_rate
    return status.text.upper(), distance, detail, True, True


def _distance_width(draw, fonts, distance: str) -> int:
    """The width of the distance in the band. A margin of 2 px: textlength
    cuts the right edge of some glyphs."""
    if not distance:
        return 0
    return int(draw.textlength(distance, font=fonts.bold.font)) + 2


def band_texts(
    draw, fonts, width: int, status: Optional[MountStatus], now: float
) -> tuple[str, str, str, str, bool, bool]:
    """(phase, distance, rest, detail, live, connected) as the band draws
    them. ``rest`` holds the words of the phase that do not fit the band,
    in their own case. The line under the band shows them before the
    detail."""
    phase, distance, detail, live, connected = _status_texts(status, now)
    room = width - _distance_width(draw, fonts, distance) - 4
    phase, rest = _split_band(phase, fonts.bold, room)
    if rest and status is not None:
        rest = " ".join(status.text.split()[-len(rest.split()) :])
    line = _fit(f"{rest}  {detail}" if rest else detail, fonts.small, width)
    rest = line[: len(rest)]
    return phase, distance, rest, line[len(rest) :], live, connected


def _progress(state: MountPageState, status: Optional[MountStatus]) -> Optional[float]:
    """The slew progress 0..1, or None when the mount does not slew."""
    if status is None or status.phase not in _MOVING_PHASES:
        state.slew_start_distance = None
        return None
    if status.distance_deg is None:
        return None
    if status.phase != state.last_phase or state.slew_start_distance is None:
        state.slew_start_distance = status.distance_deg
    state.slew_start_distance = max(state.slew_start_distance, status.distance_deg)
    if state.slew_start_distance <= 0:
        return 1.0
    return 1.0 - status.distance_deg / state.slew_start_distance


def draw_mount_page(
    draw,
    display_class,
    fonts,
    colors,
    status: Optional[MountStatus],
    state: MountPageState,
    now: Optional[float] = None,
    letters: Optional[dict[int, str]] = None,
) -> None:
    # The mount status has wall clock times, the page state monotonic ones.
    page_now = time.monotonic() if now is None else now
    now = time.time() if now is None else now
    width = display_class.resX
    top = display_class.titlebar_height + 2
    bright, mid, dim, faint = (
        colors.get(255),
        colors.get(160),
        colors.get(96),
        colors.get(40),
    )

    # Status band: the phase and the distance, then the step.
    phase, distance, rest, detail, live, connected = band_texts(
        draw, fonts, width, status, now
    )
    confirm = state.confirming(page_now)
    draw.text((0, top), phase, font=fonts.bold.font, fill=bright if live else dim)
    if distance:
        distance_w = _distance_width(draw, fonts, distance)
        draw.text(
            (width - distance_w, top), distance, font=fonts.bold.font, fill=bright
        )
    y = top + fonts.bold.height + 2
    # The rest of the phase is brighter than the step after it.
    draw.text((0, y), rest, font=fonts.small.font, fill=mid)
    draw.text(
        (fonts.small.width * len(rest), y), detail, font=fonts.small.font, fill=dim
    )
    y += fonts.small.height + 3

    # Progress bar of a slew: a faint track, the done part bright.
    progress = _progress(state, status)
    state.last_phase = status.phase if status is not None else ""
    if progress is not None:
        draw.rectangle((0, y, width - 1, y + 1), fill=faint)
        done = int((width - 1) * max(0.0, min(1.0, progress)))
        if done > 0:
            draw.rectangle((0, y, done, y + 1), fill=bright)
    y += 4

    # Keypad map: 3 columns, 3 rows of keys and a full-width STOP row.
    boxes = keypad_boxes(display_class, fonts)
    parked = status is not None and status.parked
    labels = key_labels(connected, letters, parked)
    long_labels = long_words()
    if not connected:
        # Key 1 is Connect, with no long press.
        del long_labels[NEXT_KEY]
    numbers = state.showing_numbers(page_now)
    # The next step is the highlighted key: GOTO, or Connect without a mount.
    primary_key = GOTO_KEY if connected else NEXT_KEY
    # The key that a confirmation runs flashes: Park, or GOTO.
    confirm_key = {None: None, "goto": GOTO_KEY}.get(confirm, PARK_KEY)

    def draw_cell(
        key: int, box, primary: bool = False, outline: Optional[tuple] = None
    ) -> None:
        icon, label = labels[key]
        flash = state.flashing(key, page_now) or key == confirm_key
        filled = primary or flash
        if filled:
            draw.rectangle(box, fill=bright if flash else mid)
        else:
            draw.rectangle(box, outline=outline or faint)
        usable = live and (connected or key not in _MOVE_KEYS)
        ink = colors.get(0) if filled else (bright if usable else dim)
        room = box[2] - box[0] - 2
        if key in long_labels and not numbers:
            # "Next" and "Prev", "Park" and "Track". The word of a long
            # press is bright.
            long = state.showing_long(key, page_now)
            short_ink, long_ink = (dim, ink) if long else (ink, dim)
            if filled:
                short_ink = long_ink = ink
            # Inside the outline, with one pixel of air at each side.
            room_w, room_h = box[2] - box[0] - 3, box[3] - box[1] - 1
            rows = two_word_rows(label, long_labels[key], fonts, room_w, room_h)
            words = (label, long_labels[key])
            cut = any(text not in words for row in rows for text, _font in row)
            if key == PARK_KEY and parked and cut:
                # "Unpark" and "Track" do not both fit: "Unpark" alone.
                rows = ((one_word(label, fonts, room_w),),)
                _draw_rows(draw, box, rows, fonts, (short_ink,))
                return
            _draw_rows(draw, box, rows, fonts, (short_ink, long_ink))
            return
        # Just after the page opens, the key number takes the icon's place.
        lead = str(key) if numbers else icon
        # Too wide: drop the icon, then use the small font, then cut the
        # label.
        for text, font in (
            (f"{lead} {label}", fonts.base),
            (label, fonts.base),
            (label, fonts.small),
        ):
            if _text_width(text, font) <= room:
                break
        else:
            text = _fit(label, fonts.small, room)
        _centered(draw, box, text, font, ink)

    for key in KEY_CELLS:
        draw_cell(key, boxes[key], primary=(key == primary_key))
    draw_cell(STOP_KEY, boxes[STOP_KEY], outline=dim)

    # A confirmation: the popup with the question, over the keypad map.
    popup = confirm_popup(
        draw, state, confirm, popup_text_width(display_class), fonts.bold
    )
    if popup is not None:
        popup.draw(draw, display_class, fonts, colors, keypad_top(display_class, fonts))


def draw_connect_page(
    draw,
    display_class,
    fonts,
    colors,
    status: Optional[MountStatus],
    setup: MountSetup,
    state: MountPageState,
    now: Optional[float] = None,
) -> None:
    """The mount page without a connected mount: why, what is set up, and
    a menu with two items, Connect and Settings."""
    now = time.time() if now is None else now
    width = display_class.resX
    height = display_class.resY
    top = display_class.titlebar_height + 2
    bright, mid, dim = colors.get(255), colors.get(160), colors.get(96)
    connecting = status is not None and status.phase == "MOUNT_INIT_TELESCOPE"
    answering = status is not None and not status.is_stale(now)

    # Title: what is wrong, or that it is working on it.
    if connecting:
        title = _("CONNECTING") + "." * (1 + int(now * 2) % 3)
    elif answering:
        title = _("NOT CONNECTED")
    else:
        title = _("NO STATUS")
    draw.text(
        (0, top), _fit(title, fonts.bold, width), font=fonts.bold.font, fill=bright
    )
    y = top + fonts.bold.height + 3

    # Why: the last fault, or the next step.
    if connecting:
        reason = _("Starting the driver and the mount")
    elif not answering:
        reason = _("Mount control does not answer")
    elif status is not None and status.error:
        reason = status.error
    elif not setup.model:
        reason = _("No mount selected")
    else:
        reason = _("Ready to connect")
    for line in _wrap(reason, fonts.base, width, 2):
        draw.text((0, y), line, font=fonts.base.font, fill=mid)
        y += fonts.base.height + 1
    y += 3

    # What is set up: the mount and the link. The label column fits the
    # longest translated label, and at most half the screen.
    labels = (_("Mount"), _("Link"))
    label_w = min(fonts.small.width * (max(len(t) for t in labels) + 1), width // 2)
    link = setup.link_text()
    if setup.connection == "wifi" and setup.address:
        # An address says WiFi already; drop the word if the line is full.
        if len(link) * fonts.small.width > width - label_w:
            link = setup.address
    for label, value in zip(labels, (setup.model or "-", link)):
        draw.text((0, y), label, font=fonts.small.font, fill=dim)
        draw.text(
            (label_w, y),
            _fit(value, fonts.small, width - label_w),
            font=fonts.small.font,
            fill=mid,
        )
        y += fonts.small.height + 2

    # The items, as in a text menu: the selected item in the large font
    # between the lines of the selection box, the other item in the bold
    # font. A selected item too long for the large font uses the bold
    # font. Connect is dim while it cannot connect.
    layout = carousel_layout(display_class)
    box_h = layout.selection_box[3] - layout.selection_box[1] + 1
    room = width - layout.text_x
    gap = 2
    items = (
        (_("Connect"), not connecting and bool(setup.model)),
        (_("Settings"), True),
    )
    box_y = height - len(items) * box_h - (len(items) - 1) * gap
    for index, (label, enabled) in enumerate(items):
        if index == state.connect_item:
            draw.rectangle(
                (-1, box_y, width, box_y + box_h - 1), outline=colors.get(128)
            )
            font, ink = fonts.large, colors.get(256)
            if len(label) * font.width > room:
                font = fonts.bold
        else:
            font, ink = fonts.bold, colors.get(192)
        if not enabled:
            ink = dim
        draw.text(
            (layout.text_x, box_y + (box_h - font.height) // 2),
            _fit(label, font, room),
            font=font.font,
            fill=ink,
        )
        box_y += box_h + gap
