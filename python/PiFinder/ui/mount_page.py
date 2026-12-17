"""The mount page of Object Details: a live status band and a map of the
keypad, with each mount function drawn where its key is.

    7 Park   8 N    9 Step+
    4 W      5 GOTO 6 E
    1 Sync   2 S    3 Step-
         0 STOP (full width)

Key 7 parks the mount, or unparks a parked mount, after a confirmation with
the square key. Key 1 syncs the mount to the plate solve. It is subdued until
the mount is off the solve by SYNC_OFFSET_SHOW_DEG, and then shows the offset.

The geometry comes from the display resolution and the font metrics, so the
page fits the 128, 176 and 320 pixel screens.
"""

import math
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Optional

from PiFinder.object_images.image_utils import cardinal_vectors
from PiFinder.types.mount import (
    DISTANCE_PHASES,
    MountStatus,
    format_distance,
    format_offset,
    format_step,
    is_connected,  # noqa: F401 (the screens import it from here)
    needs_sync,
)

if TYPE_CHECKING:

    def _(a) -> Any:
        return a


# Nerd Font (Font Awesome) icons in the PiFinder fonts.
ICON_UP = ""
ICON_DOWN = ""
ICON_LEFT = ""
ICON_RIGHT = ""
ICON_GOTO = ""
ICON_SYNC = "\uf021"
ICON_INIT = ""
ICON_PLUS = ""
ICON_MINUS = ""
ICON_STOP = ""

ICON_SETTINGS = "\uf013"
# The square key, as other screens name it (UIModule._SQUARE_).
SQUARE_KEY = "\U000f0764"
ICON_PARK = "\uf288"

# Keys of the connection screen.
CONNECT_KEY = 1
SETTINGS_KEY = 2
# Park or unpark.
PARK_KEY = 7
# Sync the mount to the last plate solve.
SYNC_KEY = 1
# The square key confirms a park or an unpark for this time (seconds).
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
        SYNC_KEY: (ICON_SYNC, _("Sync")) if connected else (ICON_INIT, _("Connect")),
        2: (ICON_DOWN, letters[2]),
        3: (ICON_MINUS, _("Step")),
        STOP_KEY: (ICON_STOP, _("STOP")),
    }


@dataclass
class MountPageState:
    """What the page remembers between frames."""

    pressed_key: Optional[int] = None
    pressed_at: float = 0.0
    # When the page opened: the cells show their key numbers for a moment.
    opened_at: float = 0.0
    # The direction key whose arrow is held down (a continuous move).
    held_key: Optional[int] = None
    # The largest distance of the current slew, for the progress bar.
    slew_start_distance: Optional[float] = None
    last_phase: str = field(default="")
    # The command that the square key confirms ("park" or "unpark"), and
    # until when (time.time()).
    confirm_command: Optional[str] = None
    confirm_until: float = 0.0

    def press(self, key: int, now: Optional[float] = None) -> None:
        self.pressed_key = key
        self.pressed_at = time.time() if now is None else now

    def flashing(self, key: int, now: float) -> bool:
        if self.held_key == key:
            return True
        return self.pressed_key == key and now - self.pressed_at < PRESS_FLASH_S

    def open(self, now: Optional[float] = None) -> None:
        self.opened_at = time.time() if now is None else now

    def showing_numbers(self, now: float) -> bool:
        return now - self.opened_at < KEY_NUMBERS_S

    def ask(self, command: str, now: Optional[float] = None) -> None:
        """Start the confirmation of a park or an unpark."""
        self.confirm_command = command
        self.confirm_until = (time.time() if now is None else now) + PARK_CONFIRM_S

    def confirming(self, now: Optional[float] = None) -> Optional[str]:
        """The command that waits for the square key, or None. The
        confirmation ends after PARK_CONFIRM_S."""
        now = time.time() if now is None else now
        if self.confirm_command is not None and now >= self.confirm_until:
            self.confirm_command = None
        return self.confirm_command

    def cancel(self) -> None:
        self.confirm_command = None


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


def compass_letter(north: float, east: float) -> str:
    """The compass point nearest to a (north, east) move."""
    if abs(north) >= abs(east):
        return _("N") if north > 0 else _("S")
    return _("E") if east > 0 else _("W")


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


def _centered(draw, box, text: str, font, fill) -> None:
    x0, y0, x1, y1 = box
    width = draw.textlength(text, font=font.font)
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


def _gap(fonts) -> int:
    """Pixels between the word and the offset on one row."""
    return max(2, fonts.small.width // 2)


def _row_ink(draw, row: list[tuple[str, Any]], gap: int) -> tuple[int, int, int, int]:
    """The ink box (left, top, right, bottom) of a row of (text, font) parts
    drawn from x 0 on a baseline at y 0, with ``gap`` pixels between the
    parts."""
    x = 0.0
    left, top, right, bottom = math.inf, math.inf, -math.inf, -math.inf
    for index, (text, font) in enumerate(row):
        if index:
            x += gap
        ink = draw.textbbox((x, 0), text, font=font.font, anchor="ls")
        left, top = min(left, ink[0]), min(top, ink[1])
        right, bottom = max(right, ink[2]), max(bottom, ink[3])
        x += draw.textlength(text, font=font.font)
    return int(left), int(top), int(math.ceil(right)), int(bottom)


def _rows_size(draw, rows, gap: int) -> tuple[int, int]:
    """The width and the height of the ink of rows of parts."""
    boxes = [_row_ink(draw, row, gap) for row in rows]
    width = max(box[2] - box[0] for box in boxes)
    height = sum(box[3] - box[1] for box in boxes) + ROW_GAP * (len(rows) - 1)
    return width, height


def sync_cell_rows(
    draw, label: str, offset_deg: float, fonts, room_w: int, room_h: int
) -> list[list[tuple[str, Any]]]:
    """The text of the sync key when the mount is off the plate solve: rows
    of (text, font) parts. The word stays in the base font, as the labels of
    the other keys. The offset uses the small font. The first layout whose
    ink fits in room_w x room_h wins: the word and the offset with one
    decimal below 10° on one row, the word and whole degrees on one row,
    the word above the offset, or the word only."""
    gap = _gap(fonts)
    word = (label, fonts.base)
    offsets = (format_offset(offset_deg), format_offset(offset_deg, whole=True))
    layouts = [[[word, (offset, fonts.small)]] for offset in offsets]
    layouts += [[[word], [(offset, fonts.small)]] for offset in offsets]
    for rows in layouts:
        width, height = _rows_size(draw, rows, gap)
        if width <= room_w and height <= room_h:
            return rows
    return [[word]]


def _draw_rows(draw, box, rows: list[list[tuple[str, Any]]], fonts, fill) -> None:
    """Draw rows of (text, font) parts with their ink centred in the box."""
    gap = _gap(fonts)
    x0, y0, x1, y1 = box
    inks = [_row_ink(draw, row, gap) for row in rows]
    _width, height = _rows_size(draw, rows, gap)
    top = y0 + (y1 - y0 + 1 - height) // 2
    for row, (left, ink_top, right, ink_bottom) in zip(rows, inks):
        x = x0 + (x1 - x0 + 1 - (right - left)) // 2 - left
        baseline = top - ink_top
        for index, (text, font) in enumerate(row):
            if index:
                x += gap
            draw.text((x, baseline), text, font=font.font, fill=fill, anchor="ls")
            x += draw.textlength(text, font=font.font)
        top += ink_bottom - ink_top + ROW_GAP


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
    now = time.time() if now is None else now
    width = display_class.resX
    top = display_class.titlebar_height + 2
    bright, mid, dim, faint = (
        colors.get(255),
        colors.get(160),
        colors.get(96),
        colors.get(40),
    )

    # Status band: the phase and the distance, then the step. During a
    # confirmation: the question, and the keys that answer it.
    phase, distance, rest, detail, live, connected = band_texts(
        draw, fonts, width, status, now
    )
    confirm = state.confirming(now)
    if confirm is not None:
        question = _("UNPARK MOUNT?") if confirm == "unpark" else _("PARK MOUNT?")
        phase = _fit(question, fonts.bold, width - 4)
        # TRANSLATORS: {square} is the square key. Keep it short (128 px).
        answer = _("{square} yes, other key no").format(square=SQUARE_KEY)
        detail = _fit(answer, fonts.small, width)
        distance, rest = "", ""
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
    labels = key_labels(connected, letters, status is not None and status.parked)
    numbers = state.showing_numbers(now)
    # The next step is the highlighted key: GOTO, or Connect without a mount.
    primary_key = 5 if connected else 1
    # With a connected mount, the sync key is subdued until the mount is
    # off the plate solve. Then it shows the offset.
    sync_needed = connected and needs_sync(status, now)

    def draw_cell(
        key: int, box, primary: bool = False, outline: Optional[tuple] = None
    ) -> None:
        icon, label = labels[key]
        flash = state.flashing(key, now) or (key == PARK_KEY and confirm is not None)
        filled = primary or flash
        if filled:
            draw.rectangle(box, fill=bright if flash else mid)
        else:
            draw.rectangle(box, outline=outline or faint)
        usable = live and (connected or key not in _MOVE_KEYS)
        if key == SYNC_KEY and connected and not sync_needed:
            usable = False
        ink = colors.get(0) if filled else (bright if usable else dim)
        room = box[2] - box[0] - 2
        if key == SYNC_KEY and sync_needed and not numbers:
            assert status is not None and status.sync_offset_deg is not None
            # Inside the outline, with one pixel of air at each side.
            rows = sync_cell_rows(
                draw,
                label,
                status.sync_offset_deg,
                fonts,
                box[2] - box[0] - 3,
                box[3] - box[1] - 1,
            )
            _draw_rows(draw, box, rows, fonts, ink)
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
            if draw.textlength(text, font=font.font) <= room:
                break
        else:
            text = _fit(label, fonts.small, room)
        _centered(draw, box, text, font, ink)

    for key in KEY_CELLS:
        draw_cell(key, boxes[key], primary=(key == primary_key))
    draw_cell(STOP_KEY, boxes[STOP_KEY], outline=dim)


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
    two actions: 1 Connect, 2 Settings."""
    now = time.time() if now is None else now
    width = display_class.resX
    height = display_class.resY
    top = display_class.titlebar_height + 2
    bright, mid, dim, faint = (
        colors.get(255),
        colors.get(160),
        colors.get(96),
        colors.get(40),
    )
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
        reason = _("Press 1 to connect")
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

    # Two actions, full width, at the bottom.
    gap = 3
    row_h = min(max(fonts.bold.height + 6, 16), (height - y - gap) // 2)
    actions = (
        (CONNECT_KEY, ICON_INIT, _("Connect"), not connecting and bool(setup.model)),
        (SETTINGS_KEY, ICON_SETTINGS, _("Settings"), True),
    )
    box_y = height - 2 * row_h - gap
    for index, (key, icon, label, enabled) in enumerate(actions):
        box = (0, box_y, width - 1, box_y + row_h - 1)
        flash = state.flashing(key, now)
        primary = index == 0 and enabled
        if flash or primary:
            draw.rectangle(box, fill=bright if flash else mid)
            ink = colors.get(0)
        else:
            draw.rectangle(box, outline=dim if enabled else faint)
            ink = bright if enabled else dim
        draw.text(
            (4, box[1] + (row_h - fonts.bold.height) / 2),
            str(key),
            font=fonts.bold.font,
            fill=ink,
        )
        _centered(draw, box, f"{icon} {label}", fonts.bold, ink)
        box_y += row_h + gap
