"""The mount status page: what the mount process knows about the mount. It
opens as an overview, with one line per group. RIGHT opens a group in place."""

from typing import NamedTuple

from PiFinder.i18n import N_
from PiFinder.mount_client.report import Row, Section, report_sections
from PiFinder.mount_client.settings import MountSettings
from PiFinder.ui.base import UIModule
from PiFinder.ui.layout import rows_below_titlebar
from PiFinder.ui.ui_utils import wrap_words_to_width


def row_lines(row: Row, width: int) -> list[str]:
    """The text lines of a row, ``width`` characters wide: the label and
    the value right-aligned on one line, or on two lines when they do not
    fit together."""
    label, value = row
    if not label or not value:
        return wrap_words_to_width(label or value, len, width)
    if len(label) + 1 + len(value) <= width:
        return [label + value.rjust(width - len(label))]
    return [label] + [
        line.rjust(width) for line in wrap_words_to_width(value, len, width)
    ]


class Item(NamedTuple):
    """One line, or two, that the cursor can be on: a header (number 0) or a
    row of the open group (from 1)."""

    header: str
    number: int
    lines: list[str]


class UIMountStatus(UIModule):
    """The mount status page (mount_client.report.report_sections). UP and
    DOWN select a line, RIGHT opens or closes a group, LEFT closes the open
    group or leaves the page."""

    __title__ = N_("Mount status")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._rows = rows_below_titlebar(self.display_class, gap=1)
        # The header of the open group, empty when all are closed.
        self._open = ""
        # The header and the number of the selected item: the lines above it
        # can come and go.
        self._selected = ("", 0)
        # The first line on the screen.
        self._top = 0

    def sections(self) -> list[Section]:
        local_now = self.snapshot.local_datetime()
        return report_sections(
            self.snapshot.mount_status(),
            self.snapshot.mount_info(),
            MountSettings.from_config(self.config_object),
            self.snapshot.location(),
            self.snapshot.utc_datetime(),
            None if local_now is None else local_now.tzinfo,
        )

    def items(self) -> list[Item]:
        width = self.fonts.base.line_length - 1
        items = []
        for header, summary, rows in self.sections():
            if header:
                items.append(Item(header, 0, row_lines((header, summary), width)))
            if not header or header == self._open:
                items += [
                    Item(header, number, row_lines(row, width))
                    for number, row in enumerate(rows, 1)
                ]
        return items

    def _cursor(self, items: list[Item]) -> int:
        """The position of the selected item, or of the nearest one above it
        in its group, or 0."""
        header, number = self._selected
        found = [
            at
            for at, item in enumerate(items)
            if item.header == header and item.number <= number
        ]
        return found[-1] if found else 0

    def update(self, force=False):
        items = self.items()
        cursor = self._cursor(items)
        lines = [
            (line, at == cursor, item.header != "" and item.number == 0)
            for at, item in enumerate(items)
            for line in item.lines
        ]
        chosen = [n for n, (_line, selected, _head) in enumerate(lines) if selected]
        shown = self._rows.max_visible
        if chosen:
            self._top = min(self._top, chosen[0])
            self._top = max(self._top, chosen[-1] - shown + 1)
        self._top = max(0, min(self._top, len(lines) - shown))
        self.clear_screen()
        height = self.fonts.base.height
        for y, (line, selected, head) in zip(
            self._rows.rows, lines[self._top : self._top + shown]
        ):
            if selected:
                self.draw.rectangle(
                    (0, y, self.display_class.resX, y + height),
                    fill=self.colors.get(64),
                )
            self.draw.text(
                (2, y),
                line,
                font=self.fonts.base.font,
                fill=self.colors.get(255 if head or selected else 160),
            )
        return self.screen_update()

    def _move(self, step: int) -> None:
        items = self.items()
        at = max(0, min(self._cursor(items) + step, len(items) - 1))
        self._selected = (items[at].header, items[at].number)

    def key_up(self):
        self._move(-1)

    def key_down(self):
        self._move(1)

    def key_right(self):
        items = self.items()
        header = items[self._cursor(items)].header
        self._open = "" if header == self._open else header
        self._selected = (header, 0)

    def key_left(self) -> bool:
        if not self._open:
            return True
        self._selected = (self._open, 0)
        self._open = ""
        return False
