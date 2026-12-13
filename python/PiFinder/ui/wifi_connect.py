#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
The Connect WiFi screen: gets a phone, tablet or computer onto the WiFi of
the PiFinder. In AP mode it shows a QR code that a phone camera can join
with, or the name and the password as text. In Client mode it shows the
network that the PiFinder uses.
"""

import time
from typing import TYPE_CHECKING, Any, List, Optional

import qrcode
from PIL import Image

from PiFinder import utils
from PiFinder.ui.base import UIModule
from PiFinder.ui.fonts import Font
from PiFinder.ui.marking_menus import MarkingMenu, MarkingMenuOption

if TYPE_CHECKING:

    def _(a) -> Any:
        return a


sys_utils = utils.get_sys_utils()

# Seconds between two reads of the WiFi state from the system.
REFRESH_SECONDS = 2.0

# Empty modules around a QR code. The standard asks for 4. Phones also read a
# code with 2, and bigger modules help more on a small screen.
QR_QUIET_ZONES = (4, 3, 2)


def wifi_qr_text(ssid: str, passphrase: Optional[str]) -> str:
    """The text of a WiFi QR code. No passphrase: an open network."""

    def escape(value: str) -> str:
        return "".join(f"\\{c}" if c in '\\;,:"' else c for c in value)

    if passphrase is None:
        return f"WIFI:T:nopass;S:{escape(ssid)};;"
    return f"WIFI:T:WPA;S:{escape(ssid)};P:{escape(passphrase)};;"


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
    size = len(modules) + 2 * quiet
    image = Image.new("L", (size, size), 255)
    for y, row in enumerate(modules):
        for x, dark in enumerate(row):
            if dark:
                image.putpixel((x + quiet, y + quiet), 0)
    scale = max(1, scale_for(quiet))
    return image.resize((size * scale, size * scale), Image.Resampling.NEAREST)


def break_text(text: str, per_line: int) -> List[str]:
    """
    Splits text into lines of at most ``per_line`` characters. Text in groups
    of 4 with a dash, as the PiFinder makes its passwords, keeps its groups.
    """
    if per_line >= 5 and len(text) > 4 and set(text[4::5]) == {"-"}:
        per_line -= per_line % 5
    per_line = max(1, per_line)
    return [text[i : i + per_line] for i in range(0, len(text), per_line)]


class UIWiFiConnect(UIModule):
    """
    Shows how to connect to the WiFi of the PiFinder
    """

    __title__ = "WIFI"
    __help_name__ = "wifi_connect"
    _display_mode_list = ["qr", "text"]

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.net = sys_utils.Network()
        self._read_time = 0.0
        self._qr_text = ""
        self._qr: Optional[Image.Image] = None
        self.wifi_mode = ""
        self.ap_name = ""
        self.ap_passphrase: Optional[str] = None
        self.connected_to = ""

        self.marking_menu = MarkingMenu(
            left=MarkingMenuOption(),
            right=MarkingMenuOption(),
            # TRANSLATORS: Quick Menu option that opens the WiFi Mode menu
            down=MarkingMenuOption(label=_("Mode"), menu_jump="wifi_mode"),
        )

    def active(self):
        self._read_time = 0.0

    def _read_network(self) -> None:
        """Reads the WiFi state again after REFRESH_SECONDS."""
        now = time.monotonic()
        if self._read_time and now - self._read_time < REFRESH_SECONDS:
            return
        self._read_time = now
        self.wifi_mode = self.net.wifi_mode()
        if self.wifi_mode == "AP":
            self.ap_name = self.net.get_ap_name()
            self.ap_passphrase = self.net.get_ap_passphrase()
        else:
            self.connected_to = self.net.get_active_label()

    def _draw_lines(self, y: int, lines: List[str], font: Font, level: int) -> int:
        """Draws lines from ``y`` down. Returns the position after them."""
        for line in lines:
            self.draw.text((2, y), line, font=font.font, fill=self.colors.get(level))
            y += int(font.height) + 1
        return y

    def _draw_pairs(self, pairs) -> None:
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

    def _draw_qr(self) -> None:
        top = self.display_class.titlebar_height
        width, height = self.display_class.resX, self.display_class.resY - top
        text = wifi_qr_text(self.ap_name, self.ap_passphrase)
        if self._qr is None or text != self._qr_text:
            self._qr_text = text
            self._qr = qr_image(text, width, height)
        x = (width - self._qr.width) // 2
        y = top + (height - self._qr.height) // 2
        # Light modules are lit, so phones see a normal dark-on-light code.
        self.screen.paste(
            self.colors.get(255),
            (x, y, x + self._qr.width, y + self._qr.height),
            self._qr,
        )

    def update(self, force=False):
        self._read_network()
        self.clear_screen()
        if self.wifi_mode != "AP":
            self._draw_pairs(
                [
                    (_("WiFi Mode"), _("Client")),
                    (_("Connected to"), self.connected_to or _("No network")),
                ]
            )
        elif self.ap_passphrase == "":
            self.draw_gate_message(_("Password\nnot available"))
        elif self.display_mode == "qr":
            self._draw_qr()
        else:
            self._draw_pairs(
                [
                    (_("Network"), self.ap_name),
                    (_("Password"), self.ap_passphrase or _("None")),
                ]
            )
        return self.screen_update()
