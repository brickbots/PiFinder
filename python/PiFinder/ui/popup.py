"""A popup box that a screen draws over its own content on each frame.

UIModule.message draws a popup in the same style, and holds the frame for a
time. This box holds nothing: it shows for as long as the screen draws it.
"""

from dataclasses import dataclass
from typing import Any

from PiFinder.ui.ui_utils import wrap_words_to_width

# The popup box has the style of UIModule.message: a box 5 px in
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
    """The width in pixels of a line of text in a popup box."""
    return display_class.resX - 2 * POPUP_X - 2 * POPUP_AIR


@dataclass(frozen=True)
class PopupBox:
    """A popup box over the screen: a bright text, and a dimmer hint with the
    keys to press."""

    text: str
    hint: str

    def lines(self, draw, fonts, width: int) -> list[tuple[str, Any]]:
        """(text, font) of each line of the popup, each at most ``width``
        pixels. The text uses the bold font, as the messages do. The
        hint uses the base font when it fits on one line, else the small
        font. A line wider than the box goes on to the next line at a
        space, or inside a word wider than the box."""
        hint_font = fonts.base
        if draw.textlength(self.hint, font=fonts.base.font) > width:
            hint_font = fonts.small
        out: list[tuple[str, Any]] = []
        for text, font in ((self.text, fonts.bold), (self.hint, hint_font)):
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
            # The text is bright, the hint dimmer.
            fill = colors.get(255) if font is fonts.bold else colors.get(192)
            text_w = draw.textlength(text, font=font.font)
            x = box[0] + (box[2] - box[0] - text_w) / 2
            draw.text((x, y), text, font=font.font, fill=fill)
            y += font.height + POPUP_LINE_GAP
        return box
