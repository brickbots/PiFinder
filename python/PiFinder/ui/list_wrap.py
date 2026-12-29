"""UP and DOWN at the ends of a list.

The first press at an end does not move: it shows a hint with the lines at the
other end. A second press while the hint shows goes there. A held arrow stops at the end.
"""

import time
from typing import TYPE_CHECKING, Any, Callable, NamedTuple, Optional

from PiFinder.ui.base import UIModule
from PiFinder.ui.ui_utils import draw_text_cached

if TYPE_CHECKING:

    def _(a) -> Any:
        return a


# How long the hint shows, and how long a second press goes to the other end.
END_HINT_S = 2.0

# The hint shows this many lines of the other end, dimmer than the selected line.
PREVIEW_LINES = 2
PREVIEW_BRIGHTNESS = (150, 90)
DIVIDER_BRIGHTNESS = 220


class _EndHint(NamedTuple):
    direction: int  # 1: the end of the list, -1: the start
    at: int  # the index of the end
    until: float  # time.monotonic()


class ListWrap(UIModule):
    """A screen that steps through a list with UP and DOWN."""

    _end_hint: Optional[_EndHint] = None

    def step_index(self, index: int, direction: int, count: int) -> int:
        """The index after one press: DOWN is direction 1, UP is -1."""
        # The list can be shorter than at the last press.
        index = max(0, min(index, count - 1))
        if 0 <= index + direction < count:
            self._end_hint = None
            return index + direction
        if count < 2:
            return index
        if self.end_hint_direction(index) == direction and not UIModule.arrow_held:
            self._end_hint = None
            return 0 if direction > 0 else count - 1
        self._end_hint = _EndHint(direction, index, time.monotonic() + END_HINT_S)
        return index

    def end_hint_direction(self, index: int) -> int:
        """1 or -1 while the hint shows at this index, 0 without a hint."""
        hint = self._end_hint
        if hint is None or hint.at != index or time.monotonic() >= hint.until:
            return 0
        return hint.direction

    @staticmethod
    def end_hint_lines(direction: int) -> tuple:
        if direction > 0:
            return _("End of list"), _("Again: to top")
        return _("Start of list"), _("Again: to end")

    def draw_end_hint(
        self, index: int, count: int, layout, line_text: Callable[[int], str]
    ) -> None:
        """Draw the hint in the free space after the last line, or before the
        first line: a divider, then the lines that the next press goes to.
        ``layout`` has the ``selection_box`` and the ``text_x`` of the list.
        ``line_text`` gives the text of the line at an index."""
        direction = self.end_hint_direction(index)
        if not direction:
            return
        width = self.display_class.resX
        box_top, box_bottom = layout.selection_box[1], layout.selection_box[3]
        # An object list has its sort order in the space before the first line.
        if direction > 0:
            free = (0, box_bottom + 1, width, self.display_class.resY)
        else:
            free = (0, self.display_class.titlebar_height + 1, width, box_top - 1)
        self.draw.rectangle(free, fill=self.colors.get(0))

        divider, font = self.fonts.small, self.fonts.base
        gap = max(2, font.height // 4)
        y = box_bottom + gap + 1
        if direction < 0:
            y = box_top - gap - divider.height
        self._draw_divider(self.end_hint_lines(direction)[0], y)

        # Not the selected line again, in a short list.
        for row in range(min(PREVIEW_LINES, count - 1)):
            if direction > 0:
                line = row
                row_y = y + divider.height + gap + row * (font.height + gap)
            else:
                line = count - 1 - row
                row_y = y - (row + 1) * (font.height + gap)
            draw_text_cached(
                self.screen,
                (layout.text_x, row_y),
                line_text(line),
                font.font,
                self.colors.get(PREVIEW_BRIGHTNESS[row]),
            )

    def _draw_divider(self, text: str, y: int) -> None:
        """A text in the middle, with a line at each side."""
        font, width = self.fonts.small, self.display_class.resX
        text_w = round(font.font.getlength(text))
        left = (width - text_w) // 2
        draw_text_cached(
            self.screen, (left, y), text, font.font, self.colors.get(DIVIDER_BRIGHTNESS)
        )
        middle = y + font.height // 2 + 1
        for x0, x1 in ((4, left - 4), (left + text_w + 3, width - 5)):
            if x1 > x0:
                self.draw.line((x0, middle, x1, middle), fill=self.colors.get(128))
