#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
The Diagnostics screen (Tools > Diagnostics > Report): the diagnostics
summary as text, or as QR codes for a photo (ADR 0056).

The user takes a photo of each QR page and sends the photos. This works with
no network. The web interface has the full diagnostics file.
"""

import logging
import textwrap
import threading
from typing import TYPE_CHECKING, Any, List, Optional

from PIL import Image

from PiFinder import diag_qr, diag_report
from PiFinder.ui.base import UIModule
from PiFinder.ui.marking_menus import MarkingMenu, MarkingMenuOption
from PiFinder.ui.value_screen import qr_fixed_image

if TYPE_CHECKING:

    def _(a) -> Any:
        return a


logger = logging.getLogger("UI.Diagnostics")

# The device shows at most this many QR pages. A longer report gets fewer
# log lines (diag_qr.fit_pages).
MAX_PAGES = 6


class UIDiagnostics(UIModule):
    """
    Shows the diagnostics summary, and its QR pages for a photo
    """

    __title__ = "DIAG"
    __help_name__ = "diagnostics"
    _display_mode_list = ["text", "qr"]

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._lines: Optional[List[str]] = None
        self._hint_lines = 0
        self._pages: List[str] = []
        self._page = 0
        self._scroll = 0
        self._qr: Optional[Image.Image] = None
        self._qr_page = -1
        # Only the Help option.
        self.marking_menu = MarkingMenu(
            left=MarkingMenuOption(),
            right=MarkingMenuOption(),
            down=MarkingMenuOption(),
        )

    def active(self):
        self._lines = None
        self._pages = []
        self._page = 0
        self._scroll = 0
        self._qr_page = -1
        # The report runs journalctl and nmcli, so it must not stop the UI.
        threading.Thread(target=self._collect, daemon=True).start()

    def _collect(self) -> None:
        try:
            self._make_report()
        except Exception as e:  # noqa: BLE001 - show the fault on the screen
            logger.exception("Cannot make the diagnostics report")
            self._lines = [_("Error: {error}").format(error=e)]

    def _make_report(self) -> None:
        report = diag_report.collect(self.shared_state)
        _scale, version = diag_qr.layout(
            self.display_class.resX, self.display_class.resY
        )
        self._pages = diag_qr.fit_pages(report.text, version, MAX_PAGES)
        per_line = max(8, (self.display_class.resX - 4) // self.fonts.base.width)
        # TRANSLATORS: keep {square}. It shows the SQUARE key.
        hint = _("{square} QR codes for a photo").format(square=self._SQUARE_)
        self._hint_lines = len(textwrap.wrap(hint, per_line))
        lines = textwrap.wrap(hint, per_line)
        for line in report.text(diag_qr.LOG_LINE_STEPS[0]).splitlines():
            lines += textwrap.wrap(line, per_line) or [""]
        self._lines = lines

    def _visible_lines(self) -> int:
        top = self.display_class.titlebar_height + 2
        return (self.display_class.resY - top) // (int(self.fonts.base.height) + 1)

    def update(self, force=False):
        self.clear_screen()
        if self._lines is None:
            self.draw_gate_message(_("Collecting..."))
            return self.screen_update()
        if self.display_mode == "qr" and self._pages:
            self._draw_page()
            return self.screen_update(title_bar=False, button_hints=False)
        self._draw_text()
        return self.screen_update()

    def _draw_text(self) -> None:
        """The report, with the SQUARE hint bright at the top."""
        assert self._lines is not None
        font = self.fonts.base
        y = self.display_class.titlebar_height + 2
        first = self._scroll
        for number, line in enumerate(
            self._lines[first : first + self._visible_lines()], start=first
        ):
            level = 255 if number < self._hint_lines else 192
            self.draw.text((2, y), line, font=font.font, fill=self.colors.get(level))
            y += int(font.height) + 1

    def _draw_page(self) -> None:
        """The QR code of a page on the full screen, with a page bar under it."""
        width, height = self.display_class.resX, self.display_class.resY
        if self._qr is None or self._qr_page != self._page:
            scale, version = diag_qr.layout(width, height)
            self._qr = qr_fixed_image(
                self._pages[self._page], version, scale, diag_qr.QUIET_MODULES
            )
            self._qr_page = self._page
        x = (width - self._qr.width) // 2
        y = max(0, (height - diag_qr.BAR_PIXELS - self._qr.height) // 2)
        # Light modules are lit, so a phone sees a dark-on-light code.
        self.screen.paste(
            self.colors.get(255),
            (x, y, x + self._qr.width, y + self._qr.height),
            self._qr,
        )
        # The bar: one part for each page, the current page is bright.
        count = len(self._pages)
        part = width // count
        bar_y = height - diag_qr.BAR_PIXELS + 1
        for page in range(count):
            level = 255 if page == self._page else 64
            self.draw.rectangle(
                [page * part + 1, bar_y, (page + 1) * part - 2, height - 1],
                fill=self.colors.get(level),
            )

    def key_up(self):
        if self.display_mode == "text":
            self._scroll = max(0, self._scroll - self._visible_lines() // 2)

    def key_down(self):
        if self.display_mode == "text" and self._lines is not None:
            last = max(0, len(self._lines) - self._visible_lines())
            self._scroll = min(last, self._scroll + self._visible_lines() // 2)

    def key_right(self):
        if self.display_mode == "qr" and self._page < len(self._pages) - 1:
            self._page += 1

    def key_left(self) -> bool:
        """In the QR pages, LEFT goes back one page, then to the text."""
        if self.display_mode != "qr":
            return True
        if self._page > 0:
            self._page -= 1
        else:
            self.key_square()
        return False

    def key_square(self):
        self._page = 0
        super().key_square()
