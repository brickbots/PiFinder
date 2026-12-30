#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
Base for screens that show a few values to copy by hand, such as a network
name or a password, or the same values in a QR code.
"""

import textwrap
from typing import List, Optional, Sequence, Tuple

import qrcode
from PIL import Image
from qrcode.util import QRData

from PiFinder.ui.base import UIModule
from PiFinder.ui.fonts import Font

# Empty modules around a QR code. The standard asks for 4. Phones also read a
# code with 2, and bigger modules help more on a small screen.
QR_QUIET_ZONES = (4, 3, 2)

# With this much free width next to the QR code, the code moves to the left
# and a legend goes on its right. Smaller screens get only an arrow.
LEGEND_MIN_WIDTH = 90

# A legend line: a key ("right", "square" or None) and its text.
LegendLine = Tuple[Optional[str], str]


def break_text(text: str, per_line: int) -> List[str]:
    """
    Splits text into lines of at most ``per_line`` characters. Text in groups
    of 4 with a dash, as the PiFinder makes its passwords, keeps its groups.
    """
    if per_line >= 5 and len(text) > 4 and set(text[4::5]) == {"-"}:
        per_line -= per_line % 5
    per_line = max(1, per_line)
    return [text[i : i + per_line] for i in range(0, len(text), per_line)]


def qr_image(text: str, width: int, height: int) -> Image.Image:
    """
    The largest QR code that fits, as a mask: 255 is a light module. The
    quiet zone is part of the image. Each module is a whole number of pixels.
    """
    code = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_L, border=0)
    code.add_data(text)
    code.make(fit=True)
    modules = code.get_matrix()
    side = min(width, height)

    def scale_for(quiet: int) -> int:
        return side // (len(modules) + 2 * quiet)

    quiet = max(QR_QUIET_ZONES, key=lambda q: (scale_for(q), q))
    return _matrix_image(modules, quiet, max(1, scale_for(quiet)))


def qr_fixed_image(text: str, version: int, scale: int, quiet: int) -> Image.Image:
    """
    A QR code of one version, in alphanumeric mode at ECC M, as a mask like
    qr_image(). ``text`` has only QR alphanumeric characters (Base45).
    """
    code = qrcode.QRCode(
        version=version, error_correction=qrcode.constants.ERROR_CORRECT_M, border=0
    )
    # One segment. Base45 text is all alphanumeric, so QRData picks that mode.
    code.add_data(QRData(text))
    code.make(fit=False)
    return _matrix_image(code.get_matrix(), quiet, scale)


def _matrix_image(modules: List[List[bool]], quiet: int, scale: int) -> Image.Image:
    size = len(modules) + 2 * quiet
    image = Image.new("L", (size, size), 255)
    for y, row in enumerate(modules):
        for x, dark in enumerate(row):
            if dark:
                image.putpixel((x + quiet, y + quiet), 0)
    return image.resize((size * scale, size * scale), Image.Resampling.NEAREST)


class UIValueScreen(UIModule):
    """
    Draws (label, value) pairs as large as the screen permits, or a QR code.
    """

    _qr_text = ""
    _qr: Optional[Image.Image] = None

    def _draw_qr(
        self,
        text: str,
        legend: Sequence[LegendLine] = (),
        next_arrow: bool = False,
    ) -> None:
        """
        Draws a QR code of ``text`` under the title bar, with the legend on
        its right if the screen is wide enough. Else the code is in the
        middle, and ``next_arrow`` draws a RIGHT arrow at the edge.
        """
        top = self.display_class.titlebar_height
        width, height = self.display_class.resX, self.display_class.resY - top
        if self._qr is None or text != self._qr_text:
            self._qr_text = text
            self._qr = qr_image(text, width, height)
        side = width - self._qr.width
        with_legend = bool(legend) and side >= LEGEND_MIN_WIDTH
        x = 0 if with_legend else side // 2
        y = top + (height - self._qr.height) // 2
        # Light modules are lit, so phones see a normal dark-on-light code.
        self.screen.paste(
            self.colors.get(255),
            (x, y, x + self._qr.width, y + self._qr.height),
            self._qr,
        )
        if with_legend:
            self._draw_legend(self._qr.width + 6, top, side - 8, height, legend)
        elif next_arrow:
            self.draw.text(
                (width - (side - side // 2) // 2, top + height // 2),
                self._RIGHT_ARROW,
                font=self.fonts.base.font,
                fill=self.colors.get(255),
                anchor="mm",
            )

    def _draw_legend(
        self, x: int, top: int, width: int, height: int, legend: Sequence[LegendLine]
    ) -> None:
        """Draws the legend lines in the middle of the given area."""
        font = self.fonts.base
        line_height = int(font.height) + 1
        icon_width = int(font.height)
        blocks = []
        for key, text in legend:
            indent = icon_width if key else 0
            per_line = max(1, (width - indent) // font.width)
            blocks.append((key, indent, textwrap.wrap(text, per_line)))
        total = sum(len(lines) * line_height + 4 for _k, _i, lines in blocks) - 4
        y = top + max(0, (height - total) // 2)
        for key, indent, lines in blocks:
            if key:
                icon = self._RIGHT_ARROW if key == "right" else self._SQUARE_
                self.draw.text((x, y), icon, font=font.font, fill=self.colors.get(255))
            for line in lines:
                self.draw.text(
                    (x + indent, y), line, font=font.font, fill=self.colors.get(192)
                )
                y += line_height
            y += 4

    def _draw_lines(self, y: int, lines: List[str], font: Font, level: int) -> int:
        """Draws lines from ``y`` down. Returns the position after them."""
        for line in lines:
            self.draw.text((2, y), line, font=font.font, fill=self.colors.get(level))
            y += int(font.height) + 1
        return y

    def _draw_next(self, text: str) -> int:
        """
        Draws the hint for the screen that RIGHT opens, on the bottom line:
        ``text``, and the arrow at the right edge. Returns the height that
        this takes.
        """
        font = self.fonts.base
        self.draw.text(
            (self.display_class.resX, self.display_class.resY - 1),
            f"{text} {self._RIGHT_ARROW}",
            font=font.font,
            fill=self.colors.get(255),
            anchor="rd",
        )
        return int(font.height) + 5

    def _draw_pairs(
        self, pairs: Sequence[Tuple[str, str]], next_text: str = ""
    ) -> None:
        """
        Draws (label, value) pairs, with the values in the largest font that
        fits on the screen. A value goes to a smaller font if its last line
        would have only 1 to 3 characters. ``next_text`` names the screen
        that RIGHT opens.
        """
        width = self.display_class.resX - 4
        top = self.display_class.titlebar_height + 2
        label_font = self.fonts.base
        space = self.display_class.resY - top - len(pairs) * (label_font.height + 5)
        if next_text:
            space -= self._draw_next(next_text)
        fonts = (self.fonts.large, self.fonts.bold, self.fonts.base)
        for number, font in enumerate(fonts):
            lines = [break_text(value, width // font.width) for _label, value in pairs]
            if sum(map(len, lines)) * (font.height + 1) <= space:
                break
        y: int = top
        for (label, value), value_lines in zip(pairs, lines):
            value_font = font
            for smaller in fonts[number + 1 :]:
                if len(value_lines) <= 1 or len(value_lines[-1]) > 3:
                    break
                value_font = smaller
                value_lines = break_text(value, width // smaller.width)
            y = self._draw_lines(y, [label], label_font, 128)
            y = self._draw_lines(y, value_lines, value_font, 255)
            y += 4
