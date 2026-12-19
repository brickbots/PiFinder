"""The mount status page: what the mount process knows about the mount,
grouped under headers, one short line per value. Up and down scroll."""

from PiFinder.i18n import N_
from PiFinder.mount_client.report import Row, report_sections
from PiFinder.mount_client.settings import MountSettings
from PiFinder.ui.base import UIModule
from PiFinder.ui.layout import rows_below_titlebar
from PiFinder.ui.ui_utils import SectionedTextLayouter


def row_lines(row: Row, width: int) -> list[str]:
    """The text lines of a row, ``width`` characters wide: the label and
    the value right-aligned on one line, or on two lines when they do not
    fit together."""
    label, value = row
    if not label or not value:
        return [label or value]
    if len(label) + 1 + len(value) <= width:
        return [label + value.rjust(width - len(label))]
    return [label, value.rjust(width) if len(value) <= width else value]


class UIMountStatus(UIModule):
    """The mount status page (mount_report.report_sections)."""

    __title__ = N_("Mount status")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._draw_pos = (0, self.display_class.titlebar_height)
        self.text_layout = SectionedTextLayouter(
            "",
            draw=self.draw,
            color=self.colors.get(192),
            colors=self.colors,
            font=self.fonts.base,
            available_lines=rows_below_titlebar(self.display_class, gap=1).max_visible,
        )

    def sections(self):
        local_now = self.snapshot.local_datetime()
        return report_sections(
            self.snapshot.mount_status(),
            self.snapshot.mount_info(),
            MountSettings.from_config(self.config_object),
            self.snapshot.location(),
            self.snapshot.utc_datetime(),
            None if local_now is None else local_now.tzinfo,
        )

    def update(self, force=False):
        # One character less than the line: the scroll bar is at the right.
        width = self.fonts.base.line_length - 1
        self.text_layout.set_sections(
            [
                (
                    header or None,
                    "\n".join(line for row in rows for line in row_lines(row, width)),
                )
                for header, rows in self.sections()
            ],
            reset_pointer=False,
        )
        self.clear_screen()
        self.text_layout.draw(pos=self._draw_pos)
        return self.screen_update()

    def key_up(self):
        self.text_layout.previous()

    def key_down(self):
        self.text_layout.next()
