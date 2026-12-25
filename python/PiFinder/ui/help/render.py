"""
Draws help pages for one display.

The look follows the hand-made help images this replaces: a grey title bar
on the first screen, white key icons in a column with grey labels beside
them, grey text, and "more" marks with small triangles at the top and the
bottom when there are screens before or after.

All sizes come from the display (ADR 0009): the font sizes, the
``help_key_font_size`` knob, ``titlebar_height`` and the resolution. Text
wraps by measured pixel width. Chinese text wraps at each character. A page
that does not fit continues on the next screen.

``layout`` returns the drawing operations of each screen, so a test can
check that nothing goes past the screen edge. ``draw`` turns them into
images.
"""

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw

from PiFinder.ui.fonts import Font
from PiFinder.ui.help.model import Key, KeyPage, Page, TextPage

if TYPE_CHECKING:

    def _(a) -> Any:
        return a


# Brightness of each part, as on the old help images.
TITLE_BAR = 64
TITLE_TEXT = 160
KEY_ICON = 255
LABEL = 128
TEXT = 128
MORE = 128

# Icons a ``{name}`` placeholder or a ``Key.glyph`` can name. Each is a row
# of simple shapes, so it scales with the font and needs no image file.
KEY_ICONS = {
    "square": ("square",),
    "plus": ("plus",),
    "minus": ("minus",),
    "plusminus": ("plus", "minus"),
    "up": ("up",),
    "down": ("down",),
    "updown": ("up", "down"),
    "left": ("left",),
    "right": ("right",),
    "leftright": ("left", "right"),
}

# A digit key or a range of digit keys, drawn as text: "0", "0-9".
_DIGITS = re.compile(r"^[0-9](-[0-9])?$")

PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")

# Characters that wrap one at a time and take no space between them: CJK
# ideographs, kana, hangul and their punctuation.
_CJK = (
    "\u2e80-\u2fdf\u3000-\u30ff\u3100-\u31ff\u3200-\u4dbf\u4e00-\u9fff"
    "\uac00-\ud7af\uf900-\ufaff\ufe30-\ufe4f\uff00-\uffef"
)
# Characters a line may break after, inside a word.
_BREAK_AFTER = re.compile(r"[^/-][/-](?=[^/-])")
_BREAK_PIECES = re.compile(r".+?[/-](?=[^/-])|.+")
# CJK punctuation that must not start a line.
_NO_LINE_START = "\u3001\u3002\uff0c\uff0e\uff1a\uff1b\uff01\uff1f\uff09\u300d\u300f\u300b\u3009\u3011"
# A hyphen break leaves at least this many characters on the next line.
_MIN_TAIL = 3
_TOKEN = re.compile(r"(\{[a-z_]+\})|(\s+)|([" + _CJK + r"])|([^\s{" + _CJK + r"]+|\{)")


@dataclass
class Op:
    """One drawing operation. ``box`` is (x0, y0, x1, y1) in pixels.

    ``kind`` is "text", "rect", "heart", "triangle" or an icon shape name.
    For a triangle, ``text`` holds the direction.
    """

    kind: str
    box: Tuple[int, int, int, int]
    fill: int
    text: str = ""
    font: Optional[Font] = None


@dataclass
class Screen:
    """One screen of a help. ``page`` is the index of the help page it
    shows, ``rows`` the number of lines and key rows on it. ``next_fits``
    is True when the first row of the next screen of the same page would
    also fit here: only the balance of a short last screen does that."""

    ops: List[Op] = field(default_factory=list)
    titled: bool = False
    page: int = 0
    rows: int = 0
    key_rows: int = 0
    next_fits: bool = False


class _Metrics:
    """The sizes of one display, derived from its fonts and knobs."""

    def __init__(self, display_class):
        fonts = display_class.fonts
        self.res_x = display_class.resX
        self.res_y = display_class.resY
        self.titlebar = display_class.titlebar_height
        self.title_font = fonts.sized(display_class.large_font_size, bold=True)
        self.title_font_narrow = fonts.bold
        self.key_font = fonts.sized(display_class.help_key_font_size)
        self.key_digit_font = fonts.sized(display_class.help_key_font_size, bold=True)
        self.text_font = fonts.large
        self.fonts = fonts

        self.margin = max(2, fonts.base.width // 2)
        self.key_pitch_gap = max(2, self.key_font.height // 4)
        self.text_pitch = self.text_font.height + max(1, self.text_font.height // 16)

        # The "more" mark sits in a band as high as the English word in the
        # bold font, in every language, so the room for content does not
        # change with the language. The triangles are as high as a
        # lower-case letter.
        band_box = fonts.bold.font.getbbox("more")
        self.more_h = max(3, band_box[3] - band_box[1])
        x_box = fonts.bold.font.getbbox("m")
        self.x_height = max(3, x_box[3] - x_box[1])

        # Content is placed by the top of its capital letters. The bottom
        # leaves room for the "more" mark.
        self.content_top = self.titlebar + max(3, self.titlebar // 5)
        self.content_bottom = self.res_y - self.margin - self.more_h - 2


def _visual_bottom(font: Font) -> int:
    """Height below a line's cap top that the line needs: the cap height and
    half the descent, as descenders are few."""
    top, bottom = _cap_box(font)
    return bottom - top + font.font.getmetrics()[1] // 2


def _cap_box(font: Font) -> Tuple[int, int]:
    """Top and bottom of a capital letter below the y where text is drawn."""
    box = font.font.getbbox("H")
    return int(box[1]), int(box[3])


def _shape_widths(shape: str, unit: int) -> int:
    if shape in ("left", "right"):
        return max(3, round(unit * 0.87))
    return unit


def icon_width(name: str, unit: int) -> int:
    shapes = KEY_ICONS[name]
    gap = max(1, unit // 4)
    return sum(_shape_widths(s, unit) for s in shapes) + gap * (len(shapes) - 1)


def _icon_ops(name: str, x: int, y: int, unit: int, fill: int) -> List[Op]:
    """Ops for icon ``name`` with its top left at (x, y), ``unit`` high."""
    ops = []
    gap = max(1, unit // 4)
    for shape in KEY_ICONS[name]:
        w = _shape_widths(shape, unit)
        ops.append(Op(shape, (x, y, x + w, y + unit), fill))
        x += w + gap
    return ops


def _draw_shape(draw: ImageDraw.ImageDraw, op: Op, color) -> None:
    x0, y0, x1, y1 = op.box
    w = x1 - x0
    h = y1 - y0
    bar = max(2, round(h / 5))
    mid_y = y0 + (h - bar) // 2
    if op.kind == "square":
        draw.rectangle((x0, y0, x1 - 1, y1 - 1), fill=color)
    elif op.kind == "minus":
        draw.rectangle((x0, mid_y, x1 - 1, mid_y + bar - 1), fill=color)
    elif op.kind == "plus":
        mid_x = x0 + (w - bar) // 2
        draw.rectangle((x0, mid_y, x1 - 1, mid_y + bar - 1), fill=color)
        draw.rectangle((mid_x, y0, mid_x + bar - 1, y1 - 1), fill=color)
    elif op.kind in ("up", "down", "left", "right") or op.kind == "triangle":
        direction = op.text if op.kind == "triangle" else op.kind
        r, b = x1 - 1, y1 - 1
        corners: Dict[str, List[Tuple[float, float]]] = {
            "up": [(x0, b), (r, b), ((x0 + r) / 2, y0)],
            "down": [(x0, y0), (r, y0), ((x0 + r) / 2, b)],
            "left": [(r, y0), (r, b), (x0, (y0 + b) / 2)],
            "right": [(x0, y0), (x0, b), (r, (y0 + b) / 2)],
        }
        draw.polygon(corners[direction], fill=color)
    elif op.kind == "heart":
        lobe = w / 4
        draw.ellipse((x0, y0, x0 + 2 * lobe, y0 + 2 * lobe), fill=color)
        draw.ellipse((x0 + 2 * lobe, y0, x1, y0 + 2 * lobe), fill=color)
        tip_y = y0 + lobe * 1.3
        draw.polygon(
            [(x0 + 0.3, tip_y), (x1 - 0.3, tip_y), ((x0 + x1) / 2, y1)],
            fill=color,
        )


# --- Wrapping ---------------------------------------------------------------


@dataclass
class _Word:
    """Parts that stay together on a line: text and ``{icon}`` tokens."""

    parts: List[str]
    space_before: bool


def _tokenize(paragraph: str) -> List[_Word]:
    words: List[_Word] = []
    current: Optional[_Word] = None
    pending_space = False
    for icon, space, cjk, text in _TOKEN.findall(paragraph):
        if space:
            pending_space = True
            current = None
        elif cjk and cjk in _NO_LINE_START and words:
            # CJK closing punctuation stays on the line of the character
            # before it.
            words[-1].parts.append(cjk)
            current = None
        elif cjk:
            words.append(_Word([cjk], pending_space))
            pending_space = False
            current = None
        elif text and _BREAK_AFTER.search(text):
            # A slash or a hyphen is a break point: "Start/Save" may wrap
            # after the "/".
            pieces = _BREAK_PIECES.findall(text)
            for i, piece in enumerate(pieces):
                if current is None or i:
                    current = _Word([], pending_space if i == 0 else False)
                    words.append(current)
                    pending_space = False
                current.parts.append(piece)
        else:
            part = icon or text
            if current is None:
                current = _Word([], pending_space)
                words.append(current)
                pending_space = False
            current.parts.append(part)
    return words


def _part_width(part: str, font: Font, unit: int) -> float:
    match = PLACEHOLDER.fullmatch(part)
    if match and match.group(1) in KEY_ICONS:
        return icon_width(match.group(1), unit)
    return font.font.getlength(part)


def _split_long(word: _Word, font: Font, unit: int, width: float) -> List[_Word]:
    """Breaks a word that is wider than a line, with a hyphen at each break."""
    pieces: List[_Word] = []
    line = ""
    flat: List[str] = []
    for part in word.parts:
        if PLACEHOLDER.fullmatch(part):
            flat.append(part)
        else:
            flat.extend(part)
    first = True
    for item in flat:
        if line and font.font.getlength(line + item + "-") > width:
            pieces.append(_Word([line + "-"], word.space_before if first else False))
            first = False
            line = ""
        if PLACEHOLDER.fullmatch(item):
            if line:
                pieces.append(_Word([line], word.space_before if first else False))
                first = False
                line = ""
            pieces.append(_Word([item], word.space_before if first else False))
            first = False
        else:
            line += item
    if line:
        if (
            len(line) < _MIN_TAIL
            and len(pieces) > 0
            and pieces[-1].parts[-1].endswith("-")
            and len(pieces[-1].parts[-1]) > _MIN_TAIL + 1
        ):
            # Move letters from the line before, so that the next line does
            # not start with one or two letters.
            head = pieces[-1].parts[-1][:-1]
            move = _MIN_TAIL - len(line)
            pieces[-1].parts[-1] = head[:-move] + "-"
            line = head[-move:] + line
        pieces.append(_Word([line], word.space_before if first else False))
    return pieces


def wrap(text: str, font: Font, width: float, unit: int) -> List[List[_Word]]:
    """Splits text into lines no wider than ``width``. A newline in the text
    starts a new line. ``unit`` is the icon height for placeholders."""
    space = font.font.getlength(" ")
    lines: List[List[_Word]] = []
    for paragraph in text.split("\n"):
        line: List[_Word] = []
        used = 0.0
        words: List[_Word] = []
        for word in _tokenize(paragraph):
            w = sum(_part_width(p, font, unit) for p in word.parts)
            if w > width:
                words.extend(_split_long(word, font, unit, width))
            else:
                words.append(word)
        for word in words:
            w = sum(_part_width(p, font, unit) for p in word.parts)
            gap = space if (line and word.space_before) else 0.0
            if line and used + gap + w > width:
                lines.append(line)
                line, used, gap = [], 0.0, 0.0
            line.append(word)
            used += gap + w
        lines.append(line)
    return lines


def _line_width(line: List[_Word], font: Font, unit: int) -> float:
    space = font.font.getlength(" ")
    total = 0.0
    for i, word in enumerate(line):
        if i and word.space_before:
            total += space
        total += sum(_part_width(p, font, unit) for p in word.parts)
    return total


def _line_ops(
    line: List[_Word], x: float, y: int, font: Font, unit: int, fill: int
) -> List[Op]:
    """Ops for one wrapped line drawn at (x, y). Text runs between icons
    become one text op, and icons sit on the baseline at cap height."""
    ops: List[Op] = []
    cap_top = _cap_box(font)[0]
    run = ""
    run_x = x
    cursor = x

    def flush():
        nonlocal run
        if run:
            width = font.font.getlength(run)
            ops.append(
                Op(
                    "text",
                    (round(run_x), y, round(run_x + width), y + font.height),
                    fill,
                    run,
                    font,
                )
            )
            run = ""

    for i, word in enumerate(line):
        if i and word.space_before:
            if not run:
                run_x = cursor
            run += " "
            cursor += font.font.getlength(" ")
        for part in word.parts:
            match = PLACEHOLDER.fullmatch(part)
            if match and match.group(1) in KEY_ICONS:
                flush()
                ops.extend(
                    _icon_ops(
                        match.group(1), round(cursor), y + cap_top, unit, KEY_ICON
                    )
                )
                cursor += icon_width(match.group(1), unit)
            else:
                if not run:
                    run_x = cursor
                run += part
                cursor += font.font.getlength(part)
    flush()
    # A run of spaces before an icon draws nothing, so drop empty runs.
    return [op for op in ops if op.kind != "text" or op.text.strip()]


# --- Layout -------------------------------------------------------------------


@dataclass
class _Block:
    """A unit that is not split across screens: a key row, a line of text
    or the heart. ``ops`` are relative to y = 0 at the cap top of the first
    line. ``height`` is what must fit on the screen, ``advance`` the step to
    the next block."""

    height: int
    advance: int
    ops: List[Op]
    is_key: bool = False


def _shift(ops: Sequence[Op], dy: int) -> List[Op]:
    return [
        Op(
            op.kind,
            (op.box[0], op.box[1] + dy, op.box[2], op.box[3] + dy),
            op.fill,
            op.text,
            op.font,
        )
        for op in ops
    ]


def _key_column(keys: Sequence[Key], m: _Metrics) -> int:
    unit = _cap_box(m.key_font)[1] - _cap_box(m.key_font)[0]
    widest = 3 * m.key_digit_font.width
    for key in keys:
        if key.glyph in KEY_ICONS:
            widest = max(widest, icon_width(key.glyph, unit))
        else:
            widest = max(widest, round(m.key_digit_font.font.getlength(key.glyph)))
    return widest


def _label_x(column: int, m: _Metrics) -> int:
    return m.margin + column + max(2, m.key_font.width // 4)


def _label_room(column: int, m: _Metrics) -> int:
    """Width for a label. It may reach the last pixel column, because the
    advance of the last letter includes its blank right side."""
    return m.res_x - 1 - _label_x(column, m)


def _label_font(keys: Sequence[Key], column: int, m: _Metrics) -> Font:
    """The key size, or the text size when a word of a label does not fit
    at the key size. One size for all labels keeps the rows even."""
    room = _label_room(column, m)
    unit = _cap_box(m.key_font)[1] - _cap_box(m.key_font)[0]
    for key in keys:
        for line in wrap(key.label, m.key_font, room, unit):
            for word in line:
                if len(word.parts) == 1 and word.parts[0].endswith("-"):
                    return m.text_font
    return m.key_font


def _key_block(key: Key, column: int, font: Font, m: _Metrics) -> _Block:
    label_x = _label_x(column, m)
    label_w = _label_room(column, m)
    key_top, key_bottom = _cap_box(m.key_font)
    unit = key_bottom - key_top

    label_cap_top, label_cap_bottom = _cap_box(font)
    lines = wrap(key.label, font, label_w, unit)
    ops: List[Op] = []
    y = -label_cap_top
    for line in lines:
        ops.extend(_line_ops(line, label_x, y, font, unit, LABEL))
        y += int(font.height)
    middle = (label_cap_bottom - label_cap_top) // 2

    if key.glyph in KEY_ICONS:
        width = icon_width(key.glyph, unit)
        x = m.margin + (column - width) // 2
        ops.extend(_icon_ops(key.glyph, x, middle - unit // 2, unit, KEY_ICON))
    elif _DIGITS.match(key.glyph):
        digit_font = m.key_digit_font
        width = round(digit_font.font.getlength(key.glyph))
        x = m.margin + (column - width) // 2
        y_digit = middle - unit // 2 - key_top
        ops.append(
            Op(
                "text",
                (x, y_digit, x + width, y_digit + digit_font.height),
                KEY_ICON,
                key.glyph,
                digit_font,
            )
        )
    else:
        raise ValueError(f"Unknown help key glyph: {key.glyph!r}")

    extra = (len(lines) - 1) * int(font.height)
    height = extra + _visual_bottom(font)
    advance = extra + int(m.key_font.height) + m.key_pitch_gap
    return _Block(max(height, unit), advance, ops, is_key=True)


def _text_blocks(text: str, m: _Metrics, center: bool = False) -> List[_Block]:
    font = m.text_font
    top, bottom = _cap_box(font)
    unit = bottom - top
    width = m.res_x - 2 * m.margin
    blocks = []
    for line in wrap(text, font, width, unit):
        x: float = m.margin
        if center:
            x = (m.res_x - _line_width(line, font, unit)) / 2
        ops = _line_ops(line, x, -top, font, unit, TEXT)
        blocks.append(_Block(_visual_bottom(font), m.text_pitch, ops))
    return blocks


def _heart_block(m: _Metrics) -> _Block:
    size = round(min(m.res_x, m.res_y) * 0.3)
    x = (m.res_x - size) // 2
    top = m.text_pitch // 4
    return _Block(
        top + size, top + size, [Op("heart", (x, top, x + size, top + size), KEY_ICON)]
    )


def _title_ops(title: str, m: _Metrics) -> List[Op]:
    ops = [Op("rect", (0, 0, m.res_x, m.titlebar), TITLE_BAR)]
    x = 2 * m.margin
    room = m.res_x - x - m.margin
    font = m.title_font
    if font.font.getlength(title) > room:
        font = m.title_font_narrow
    while title and font.font.getlength(title) > room:
        title = title[:-2] + "…"
    top, bottom = _cap_box(font)
    y = (m.titlebar - (bottom - top)) // 2 - top
    width = round(font.font.getlength(title))
    ops.append(Op("text", (x, y, x + width, y + font.height), TITLE_TEXT, title, font))
    return ops


def _more_font(word: str, m: _Metrics) -> Font:
    """The largest UI font in which ``word`` is not much higher than the
    band of the "more" mark. Latin ascenders may rise above the band, a
    CJK word gets a smaller font."""
    limit = m.more_h + max(2, m.more_h // 2)
    for font in (m.fonts.bold, m.fonts.base, m.fonts.small):
        box = font.font.getbbox(word)
        if box[3] - box[1] <= limit:
            return font
    return m.fonts.small


def _more_ops(m: _Metrics, at_top: bool) -> List[Op]:
    """The "more" mark: a word between two triangles, centred."""
    word = _("more")
    font = _more_font(word, m)
    word_box = font.font.getbbox(word)
    tri_h = min(m.more_h, m.x_height)
    tri_w = max(3, tri_h * 2 - 1)
    gap = max(1, tri_h // 3)
    word_w = round(font.font.getlength(word))
    total = word_w + 2 * (tri_w + gap)
    x = (m.res_x - total) // 2
    top = m.margin if at_top else m.res_y - m.margin - m.more_h
    direction = "up" if at_top else "down"
    # The word stands on the bottom of the band. The triangles are centred
    # on the word.
    y_text = top + m.more_h - word_box[3]
    tri_top = y_text + (word_box[1] + word_box[3] - tri_h) // 2
    return [
        Op("triangle", (x, tri_top, x + tri_w, tri_top + tri_h), MORE, direction),
        Op(
            "text",
            (x + tri_w + gap, y_text, x + tri_w + gap + word_w, y_text + font.height),
            MORE,
            word,
            font,
        ),
        Op(
            "triangle",
            (x + total - tri_w, tri_top, x + total, tri_top + tri_h),
            MORE,
            direction,
        ),
    ]


def _page_blocks(
    page: Page, m: _Metrics, column: int, label_font: Font
) -> List[_Block]:
    blocks: List[_Block] = []
    if isinstance(page, KeyPage):
        blocks.extend(_key_block(key, column, label_font, m) for key in page.keys)
        if page.text:
            blocks.extend(_text_blocks(page.text, m))
    elif isinstance(page, TextPage):
        blocks.extend(_text_blocks(page.text, m, center=page.center))
        if page.icon == "heart":
            blocks.append(_heart_block(m))
        elif page.icon:
            raise ValueError(f"Unknown help icon: {page.icon!r}")
    return blocks


def _fits(blocks: Sequence[_Block], top: int, bottom: int) -> bool:
    y = top
    for block in blocks:
        if y + block.height > bottom:
            return False
        y += block.advance
    return True


def _split_screens(blocks: Sequence[_Block], m: _Metrics) -> List[List[_Block]]:
    """Fills screens in order. A block goes to the next screen only when it
    does not fit."""
    screens: List[List[_Block]] = [[]]
    y = m.content_top
    for block in blocks:
        if screens[-1] and y + block.height > m.content_bottom:
            screens.append([])
            y = m.content_top
        screens[-1].append(block)
        y += block.advance
    return screens


def _balance(screens: List[List[_Block]], m: _Metrics, last_page: bool) -> None:
    """Keeps a single row from being alone on the last screen of a page.

    On the last screen of the help there is no bottom "more" mark, so the
    row can go up into that band. Otherwise the screen before gives one row
    to the last screen."""
    if len(screens) < 2 or len(screens[-1]) != 1:
        return
    merged = screens[-2] + screens[-1]
    if last_page and _fits(merged, m.content_top, m.res_y - m.margin):
        screens[-2:] = [merged]
    elif len(screens[-2]) >= 3:
        screens[-1].insert(0, screens[-2].pop())


def layout(pages: Sequence[Page], display_class) -> List[Screen]:
    """Places the pages on screens for this display. Each page starts on a
    new screen, and a page that does not fit continues on the next one."""
    m = _Metrics(display_class)
    keys = [key for page in pages if isinstance(page, KeyPage) for key in page.keys]
    column = _key_column(keys, m)
    label_font = _label_font(keys, column, m)

    screens: List[Screen] = []
    carry: List[_Block] = []
    for index, page in enumerate(pages):
        blocks = carry + _page_blocks(page, m, column, label_font)
        groups = _split_screens(blocks, m)
        _balance(groups, m, last_page=index == len(pages) - 1)
        carry = []
        next_page = pages[index + 1] if index + 1 < len(pages) else None
        if (
            len(groups) > 1
            and len(groups[-1]) == 1
            and groups[-1][0].is_key
            and isinstance(next_page, TextPage)
        ):
            # A key row that would be alone on a screen stays there with
            # the text of the next page below it.
            carry = groups.pop()
        for number, blocks in enumerate(groups):
            screen = Screen(page=index, rows=len(blocks))
            screen.key_rows = sum(1 for block in blocks if block.is_key)
            if number + 1 < len(groups):
                screen.next_fits = _fits(
                    blocks + groups[number + 1][:1], m.content_top, m.content_bottom
                )
            screens.append(screen)
            if number == 0 and isinstance(page, KeyPage) and page.title:
                screen.ops.extend(_title_ops(page.title, m))
                screen.titled = True
            y = m.content_top
            for block in blocks:
                screen.ops.extend(_shift(block.ops, y))
                y += block.advance

    for i, screen in enumerate(screens):
        if i > 0 and not screen.titled:
            screen.ops.extend(_more_ops(m, at_top=True))
        if i < len(screens) - 1:
            screen.ops.extend(_more_ops(m, at_top=False))
    return screens


def draw(screen: Screen, display_class) -> Image.Image:
    colors = display_class.colors
    image = Image.new("RGB", display_class.resolution, colors.get(0))
    canvas = ImageDraw.Draw(image)
    for op in screen.ops:
        color = colors.get(op.fill)
        if op.kind == "text":
            assert op.font is not None
            canvas.text((op.box[0], op.box[1]), op.text, font=op.font.font, fill=color)
        elif op.kind == "rect":
            x0, y0, x1, y1 = op.box
            canvas.rectangle((x0, y0, x1 - 1, y1 - 1), fill=color)
        else:
            _draw_shape(canvas, op, color)
    return image


def render(pages: Sequence[Page], display_class) -> List[Image.Image]:
    return [draw(screen, display_class) for screen in layout(pages, display_class)]


def placeholders(text: str) -> List[str]:
    """The ``{name}`` placeholders in a text, in order."""
    return PLACEHOLDER.findall(text)
