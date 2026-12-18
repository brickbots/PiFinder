#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
The Diagnostics screen (Tools > Diagnostics > Report): the diagnostics
report as text, as QR pages for photos, or as a QR video (ADR 0056).

SQUARE goes from the text to the photo pages, then to the video, then back to
the text. The user sends the photos, or a video of 10 seconds, which holds
more of the log. This works with no network. The web interface has the full
diagnostics file.
"""

import logging
import textwrap
import threading
import time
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
# log lines (diag_qr.fit).
MAX_PAGES = 6
# The space of the line between the QR code instructions and the report.
SEPARATOR_PIXELS = 4


class UIDiagnostics(UIModule):
    """
    Shows the diagnostics report, its QR pages for photos and its QR video
    """

    __title__ = "DIAG"
    __help_name__ = "diagnostics"
    # Diagnostics logs can contain location/network details, and QR video
    # renders at 8 FPS — don't expose over unauthenticated /image or pickle
    # full frames over SyncManager IPC.
    private_screen = True
    _display_mode_list = ["text", "qr", "video"]

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._gen = 0
        self._lines: Optional[List[str]] = None
        self._hint_lines = 0
        self._pages: List[str] = []
        self._page = 0
        self._scroll = 0
        self._qr: Optional[Image.Image] = None
        self._qr_page = -1
        self._frames: List[Image.Image] = []
        self._video_error: Optional[str] = None
        self._video_start = 0.0
        # Only the Help option.
        self.marking_menu = MarkingMenu(
            left=MarkingMenuOption(),
            right=MarkingMenuOption(),
            down=MarkingMenuOption(),
        )

    def active(self):
        self._gen += 1
        gen = self._gen
        self._show("text")
        self._lines = None
        self._hint_lines = 0
        self._pages = []
        self._frames = []
        self._video_error = None
        self._page = 0
        self._scroll = 0
        self._qr = None
        self._qr_page = -1
        self._video_start = 0.0
        # The report runs journalctl and nmcli, so it must not stop the UI.
        threading.Thread(target=self._collect, args=(gen,), daemon=True).start()

    def inactive(self):
        self._gen += 1

    def _per_line(self) -> int:
        return max(8, (self.display_class.resX - 4) // self.fonts.base.width)

    def _collect(self, gen: Optional[int] = None) -> None:
        if gen is None:
            gen = self._gen
        try:
            report = self._make_report(gen)
        except Exception as e:  # noqa: BLE001 - show the fault on the screen
            logger.exception("Cannot make the diagnostics report")
            if gen != self._gen:
                return
            self._pages = []
            self._frames = []
            self._hint_lines = 0
            self._lines = textwrap.wrap(
                _("Error: {error}").format(error=e), self._per_line()
            )
            return
        if report is None:
            return
        # A fault in the video keeps the text and the photo pages.
        try:
            self._make_video(gen, report)
        except Exception as e:  # noqa: BLE001 - show the fault on the screen
            logger.exception("Cannot make the diagnostics video")
            if gen == self._gen:
                self._video_error = str(e)

    def _make_report(self, gen: int) -> Optional[diag_report.Report]:
        """The text and the photo pages. None if the screen closed."""
        report = diag_report.collect(self.shared_state, *diag_qr.VIDEO_STEPS[0])
        if gen != self._gen:
            return None
        width, height = self.display_class.resX, self.display_class.resY
        _scale, version = diag_qr.layout(width, height)
        pieces = diag_qr.fit(
            lambda step: report.text(*step), diag_qr.PHOTO_STEPS, version, MAX_PAGES
        )
        pages = diag_qr.frames(pieces, len(pieces))
        per_line = self._per_line()
        lines: List[str] = []
        for sentence in self._instructions(len(pages)):
            lines += textwrap.wrap(sentence, per_line)
        hint_lines = len(lines)
        for line in report.text(*diag_qr.PHOTO_STEPS[0]).splitlines():
            lines += textwrap.wrap(line, per_line) or [""]
        if gen != self._gen:
            return None
        self._pages = pages
        self._hint_lines = hint_lines
        self._lines = lines
        return report

    def _instructions(self, count: int) -> List[str]:
        """The QR code instructions above the report, one sentence a line."""
        keys = {"square": self._SQUARE_, "right": self._RIGHT_ARROW, "count": count}
        if count == 1:
            sentences = [
                _("Take a photo of the QR code. Send the photo."),
                # TRANSLATORS: keep {square}. It shows the SQUARE key.
                _("{square}: show the QR code."),
            ]
        else:
            sentences = [
                _("Take a photo of each of the {count} QR codes. Send all photos."),
                # TRANSLATORS: keep {square} and {right}: the SQUARE and RIGHT keys.
                _("{square}: show QR code 1. {right}: next QR code."),
            ]
        # TRANSLATORS: keep {square}. It shows the SQUARE key.
        sentences.append(_("Or {square} {square}: a QR video of 10 s."))
        return [s.format(**keys) for s in sentences]

    def _make_video(self, gen: int, report: diag_report.Report) -> None:
        """The video frames. They take some seconds on a Pi, so the text and
        the photo pages come first."""
        width, height = self.display_class.resX, self.display_class.resY
        scale, version = diag_qr.layout(width, height, video=True)
        pieces = diag_qr.fit(
            lambda step: report.text(*step),
            diag_qr.VIDEO_STEPS,
            version,
            diag_qr.VIDEO_PIECES,
        )
        frames: List[Image.Image] = []
        for text in diag_qr.frames(pieces, diag_qr.VIDEO_FRAMES):
            if gen != self._gen:
                return
            frames.append(qr_fixed_image(text, version, scale, diag_qr.QUIET_MODULES))
            time.sleep(0.005)
        if gen != self._gen:
            return
        self._frames = frames

    def _visible_lines(self) -> int:
        top = self.display_class.titlebar_height + 2
        return (self.display_class.resY - top) // (int(self.fonts.base.height) + 1)

    @property
    def keep_awake(self) -> bool:  # type: ignore[override]
        """The screen stays on while it shows a QR code for a photo or a film."""
        if self.display_mode == "qr":
            return bool(self._pages)
        if self.display_mode == "video":
            return self._video_error is None
        return False

    def update(self, force=False):
        self.clear_screen()
        if self._lines is None:
            self.draw_gate_message(_("Collecting..."))
            return self.screen_update()
        if self.display_mode == "qr" and self._pages:
            self._draw_page()
            return self.screen_update(title_bar=False, button_hints=False)
        if self.display_mode == "video":
            if self._frames:
                self._draw_video()
                return self.screen_update(title_bar=False, button_hints=False)
            if self._video_error is not None:
                error = _("Error: {error}").format(error=self._video_error)
                per_line = max(
                    8, (self.display_class.resX - 4) // self.fonts.bold.width
                )
                self.draw_gate_message("\n".join(textwrap.wrap(error, per_line)))
            else:
                self.draw_gate_message(_("Preparing the video..."))
            return self.screen_update()
        self._draw_text()
        return self.screen_update()

    def _draw_text(self) -> None:
        """The QR code instructions bright at the top, a line, then the
        report."""
        assert self._lines is not None
        font = self.fonts.base
        y = self.display_class.titlebar_height + 2
        first = self._scroll
        for number, line in enumerate(
            self._lines[first : first + self._visible_lines()], start=first
        ):
            if number == self._hint_lines and number > 0:
                self.draw.line(
                    [2, y + 1, self.display_class.resX - 3, y + 1],
                    fill=self.colors.get(255),
                )
                y += SEPARATOR_PIXELS
            if y + int(font.height) > self.display_class.resY:
                break
            level = 255 if number < self._hint_lines else 160
            self.draw.text((2, y), line, font=font.font, fill=self.colors.get(level))
            y += int(font.height) + 1

    def _paste_code(self, code: Image.Image) -> None:
        """A QR code in the middle of the screen, above the bar."""
        width, height = self.display_class.resX, self.display_class.resY
        x = (width - code.width) // 2
        y = max(0, (height - diag_qr.BAR_PIXELS - code.height) // 2)
        # Light modules are lit, so a phone sees a dark-on-light code.
        self.screen.paste(
            self.colors.get(255), (x, y, x + code.width, y + code.height), code
        )

    def _draw_bar(self, start: int, end: int, level: int) -> None:
        top = self.display_class.resY - diag_qr.BAR_PIXELS + 1
        self.draw.rectangle(
            [start, top, end, self.display_class.resY - 1],
            fill=self.colors.get(level),
        )

    def _draw_page(self) -> None:
        """The QR code of a page, with a bar of the pages under it."""
        if self._qr is None or self._qr_page != self._page:
            scale, version = diag_qr.layout(
                self.display_class.resX, self.display_class.resY
            )
            self._qr = qr_fixed_image(
                self._pages[self._page], version, scale, diag_qr.QUIET_MODULES
            )
            self._qr_page = self._page
        self._paste_code(self._qr)
        # One part for each page, the current page is bright.
        part = self.display_class.resX // len(self._pages)
        for page in range(len(self._pages)):
            level = 255 if page == self._page else 64
            self._draw_bar(page * part + 1, (page + 1) * part - 2, level)

    def _draw_video(self) -> None:
        """The frame of this moment of the loop. The bar fills once in each
        loop, so the user films until the bar is full again."""
        now = time.monotonic()
        if self._video_start == 0.0:
            self._video_start = now
        elapsed = now - self._video_start
        number = int(elapsed * diag_qr.VIDEO_FPS) % len(self._frames)
        self._paste_code(self._frames[number])
        width = self.display_class.resX
        self._draw_bar(0, width - 1, 64)
        self._draw_bar(0, (number + 1) * width // len(self._frames) - 1, 255)

    def _show(self, mode: str) -> None:
        while self.display_mode != mode:
            self.cycle_display_mode()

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
        """In the QR pages, LEFT goes back one page, then to the text. In the
        video, LEFT goes to the text."""
        if self.display_mode == "text":
            return True
        if self.display_mode == "qr" and self._page > 0:
            self._page -= 1
        else:
            self._show("text")
        return False

    def key_square(self):
        if not self._pages:
            return
        self._page = 0
        self.cycle_display_mode()
        if self.display_mode == "video":
            self._video_start = 0.0
        self.update()
