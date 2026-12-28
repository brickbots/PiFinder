"""UP and DOWN at the ends of a list.

The first press at an end does not move: it shows a hint. A second press while
the hint shows goes to the other end. A held arrow stops at the end.
"""

import time
from typing import TYPE_CHECKING, Any, NamedTuple, Optional

from PiFinder.ui.base import UIModule
from PiFinder.ui.ui_utils import draw_text_cached

if TYPE_CHECKING:

    def _(a) -> Any:
        return a


# How long the hint shows, and how long a second press goes to the other end.
END_HINT_S = 2.0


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

    def draw_end_hint(self, index: int, layout) -> None:
        """Draw the hint in the two rows next to the focus row. They have no
        items at an end of the list."""
        direction = self.end_hint_direction(index)
        if not direction:
            return
        first = layout.center_index + (1 if direction > 0 else -2)
        for row, text in zip(layout.rows[first:], self.end_hint_lines(direction)):
            draw_text_cached(
                self.screen,
                (layout.text_x, row.y),
                text,
                self.fonts.base.font,
                self.colors.get(192),
            )
