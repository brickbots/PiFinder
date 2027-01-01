#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
The first screen of Start > Connect: gets a phone, tablet or computer onto the
WiFi of the PiFinder. In AP mode it shows a QR code that a phone camera can join
with, or the name and the password as text. In Client mode it shows the
network that the PiFinder uses. The text also has the address of the PiFinder,
such as "pifinder.local". RIGHT opens the next step, Web Login.
"""

import time
from typing import TYPE_CHECKING, Any, List, Optional, Tuple

from PiFinder import utils
from PiFinder.ui.marking_menus import MarkingMenu, MarkingMenuOption
from PiFinder.ui.value_screen import UIValueScreen
from PiFinder.ui.web_login import UIWebLogin

if TYPE_CHECKING:

    def _(a) -> Any:
        return a


sys_utils = utils.get_sys_utils()

# Seconds between two reads of the WiFi state from the system.
REFRESH_SECONDS = 2.0


def wifi_qr_text(ssid: str, passphrase: Optional[str]) -> str:
    """The text of a WiFi QR code. No passphrase: an open network."""

    def escape(value: str) -> str:
        return "".join(f"\\{c}" if c in '\\;,:"' else c for c in value)

    if passphrase is None:
        return f"WIFI:T:nopass;S:{escape(ssid)};;"
    return f"WIFI:T:WPA;S:{escape(ssid)};P:{escape(passphrase)};;"


class UIWiFiConnect(UIValueScreen):
    """
    Shows how to connect to the WiFi of the PiFinder
    """

    __title__ = "WIFI"
    __help_name__ = "wifi_connect"
    private_screen = True
    _display_mode_list = ["qr", "text"]

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.net = sys_utils.Network()
        self._read_time = 0.0
        self.wifi_mode = ""
        self.ap_name = ""
        self.ap_passphrase: Optional[str] = None
        self.connected_to = ""
        self.local_name = ""

        self.marking_menu = MarkingMenu(
            left=MarkingMenuOption(),
            right=MarkingMenuOption(),
            # TRANSLATORS: Quick Menu option that opens the WiFi Mode menu,
            # at most 8 characters
            down=MarkingMenuOption(label=_("Mode"), menu_jump="wifi_mode"),
        )

    def active(self):
        self._read_time = 0.0

    def key_right(self):
        self.add_to_stack({"name": _("Web Login"), "class": UIWebLogin})

    def _read_network(self) -> None:
        """Reads the WiFi state again after REFRESH_SECONDS."""
        now = time.monotonic()
        if self._read_time and now - self._read_time < REFRESH_SECONDS:
            return
        self._read_time = now
        self.wifi_mode = self.net.wifi_mode()
        self.local_name = self.net.get_local_name()
        if self.wifi_mode == "AP":
            self.ap_name = self.net.get_ap_name()
            self.ap_passphrase = self.net.get_ap_passphrase()
        else:
            self.connected_to = self.net.get_active_label()

    def _draw_with_address(self, pairs: List[Tuple[str, str]]) -> None:
        """
        Draws the pairs and the address of the PiFinder. Without the address
        if a long password needs its room: Web Login has it too.
        """
        next_text = _("Web Login")
        scroll = (_("Connected to"), _("Address"))
        with_address = [*pairs, (_("Address"), self.local_name)]
        if self._pairs_fit(with_address, self.fonts.base, next_text, scroll):
            pairs = with_address
        self._draw_pairs(pairs, next_text, scroll)

    def update(self, force=False):
        self._read_network()
        self.clear_screen()
        if self.wifi_mode != "AP":
            pairs = [
                (_("WiFi Mode"), _("Client")),
                (_("Connected to"), self.connected_to or _("No network")),
            ]
            if self.connected_to:
                self._draw_with_address(pairs)
            else:
                self._draw_pairs(pairs)
        elif self.ap_passphrase == "":
            self.draw_gate_message(_("Password\nnot available"))
        elif self.display_mode == "qr":
            self._draw_qr(
                wifi_qr_text(self.ap_name, self.ap_passphrase),
                legend=[
                    (None, _("Scan to join the WiFi")),
                    ("right", _("Web Login")),
                    # TRANSLATORS: SQUARE shows the values as text
                    ("square", _("Text")),
                ],
                next_arrow=True,
            )
        else:
            self._draw_with_address(
                [
                    (_("Network"), self.ap_name),
                    (_("Password"), self.ap_passphrase or _("None")),
                ]
            )
        return self.screen_update()
