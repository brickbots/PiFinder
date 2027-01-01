#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
The Web Login screen: a QR code that opens the web interface on a phone and
logs it in, or the name, the IP address and the password as text.

The QR code holds a short-lived code, not the password (login_code.py). The
screen keeps a valid code in the shared state while it is open.
"""

import logging
import threading
import time
from typing import TYPE_CHECKING, Any, Optional

from PiFinder import login_code, utils
from PiFinder.login_code import LoginCode
from PiFinder.ui.marking_menus import MarkingMenu, MarkingMenuOption
from PiFinder.ui.value_screen import UIValueScreen

if TYPE_CHECKING:

    def _(a) -> Any:
        return a


logger = logging.getLogger("UIWebLogin")
sys_utils = utils.get_sys_utils()

# Seconds between two reads of the address from the system.
REFRESH_SECONDS = 2.0


class UIWebLogin(UIValueScreen):
    """
    Shows how to log in to the web interface
    """

    __title__ = "WEB"
    __help_name__ = "web_login"
    private_screen = True
    _display_mode_list = ["qr", "text"]

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.net = sys_utils.Network()
        self._read_time = 0.0
        self._address = ""
        self._local_name = ""
        self._code: Optional[LoginCode] = None
        self._password_ready = False
        self._password: Optional[str] = None
        self._password_gen = 0
        # Only the Help option.
        self.marking_menu = MarkingMenu(
            left=MarkingMenuOption(),
            right=MarkingMenuOption(),
            down=MarkingMenuOption(),
        )

    def active(self):
        self._read_time = 0.0
        self._password_ready = False
        self._password_gen += 1
        gen = self._password_gen
        # The system waits about 2 seconds before it refuses a password, so
        # the check must not stop the UI.
        threading.Thread(target=self._read_password, args=(gen,), daemon=True).start()

    def _read_password(self, gen: int) -> None:
        try:
            password = sys_utils.get_known_password()
        except Exception as e:
            logger.warning("Failed to check known password: %s", e)
            password = None
        if gen == self._password_gen:
            self._password = password
            self._password_ready = True

    def _read_address(self) -> None:
        """Reads the name and the IP address again after REFRESH_SECONDS."""
        now = time.monotonic()
        if self._read_time and now - self._read_time < REFRESH_SECONDS:
            return
        self._read_time = now
        address = self.net.local_ip()
        self._address = "" if address == "NONE" else address
        self._local_name = self.net.get_local_name()

    def _renew_code(self) -> None:
        now = time.monotonic()
        if login_code.needs_renewal(self._code, now):
            self._code = login_code.new_code(now)
            self.shared_state.set_login_code(self._code)

    def update(self, force=False):
        self._read_address()
        self.clear_screen()
        if not self._address:
            self.draw_gate_message(_("No network"))
        elif self.display_mode == "qr":
            self._renew_code()
            assert self._code is not None
            self._draw_qr(
                login_code.login_url(self._address, self._code),
                legend=[
                    (None, _("Scan to open the web interface")),
                    # TRANSLATORS: SQUARE shows the values as text
                    ("square", _("Text")),
                ],
            )
        else:
            password_text = (
                (self._password or _("Set by you"))
                if self._password_ready
                else _("Checking...")
            )
            self._draw_pairs(
                [
                    (_("Address"), self._local_name),
                    (_("IP Address"), self._address),
                    (_("Password"), password_text),
                ],
                scroll=(_("Address"),),
            )
        return self.screen_update()
