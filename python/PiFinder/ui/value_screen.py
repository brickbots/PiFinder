#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
Base for screens that show a few values to copy by hand, such as a network
name or a password.
"""

from typing import List, Sequence, Tuple

from PiFinder.ui.base import UIModule
from PiFinder.ui.fonts import Font


def break_text(text: str, per_line: int) -> List[str]:
    """
    Splits text into lines of at most ``per_line`` characters. Text in groups
    of 4 with a dash, as the PiFinder makes its passwords, keeps its groups.
    """
    if per_line >= 5 and len(text) > 4 and set(text[4::5]) == {"-"}:
        per_line -= per_line % 5
    per_line = max(1, per_line)
    return [text[i : i + per_line] for i in range(0, len(text), per_line)]


class UIValueScreen(UIModule):
    """Draws (label, value) pairs as large as the screen permits."""

    def _draw_lines(self, y: int, lines: List[str], font: Font, level: int) -> int:
        """Draws lines from ``y`` down. Returns the position after them."""
        for line in lines:
            self.draw.text((2, y), line, font=font.font, fill=self.colors.get(level))
            y += int(font.height) + 1
        return y

    def _draw_pairs(self, pairs: Sequence[Tuple[str, str]]) -> None:
        """
        Draws (label, value) pairs, with the values in the largest font that
        fits on the screen. A value goes to a smaller font if its last line
        would have only 1 to 3 characters.
        """
        width = self.display_class.resX - 4
        top = self.display_class.titlebar_height + 2
        label_font = self.fonts.base
        space = self.display_class.resY - top - len(pairs) * (label_font.height + 5)
        fonts = (self.fonts.large, self.fonts.bold, self.fonts.base)
        for number, font in enumerate(fonts):
            lines = [break_text(value, width // font.width) for _label, value in pairs]
            if sum(map(len, lines)) * (font.height + 1) <= space:
                break
        y: int = top
        for (label, value), value_lines in zip(pairs, lines):
            value_font = font
            for smaller in fonts[number + 1 :]:
                if len(value_lines) == 1 or len(value_lines[-1]) > 3:
                    break
                value_font = smaller
                value_lines = break_text(value, width // smaller.width)
            y = self._draw_lines(y, [label], label_font, 128)
            y = self._draw_lines(y, value_lines, value_font, 255)
            y += 4
