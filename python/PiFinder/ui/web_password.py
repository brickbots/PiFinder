#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
The Web Password screen: shows the address and the password of the web
interface, until the user sets their own password.
"""

import threading
from typing import TYPE_CHECKING, Any, Optional

from PiFinder import utils
from PiFinder.ui.marking_menus import MarkingMenu, MarkingMenuOption
from PiFinder.ui.value_screen import UIValueScreen

if TYPE_CHECKING:

    def _(a) -> Any:
        return a


sys_utils = utils.get_sys_utils()


class UIWebPassword(UIValueScreen):
    """
    Shows how to log in to the web interface
    """

    __title__ = "WEB"
    __help_name__ = "web_password"
    private_screen = True

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.net = sys_utils.Network()
        self._ready = False
        self._address = ""
        self._password: Optional[str] = None
        # Only the Help option.
        self.marking_menu = MarkingMenu(
            left=MarkingMenuOption(),
            right=MarkingMenuOption(),
            down=MarkingMenuOption(),
        )

    def active(self):
        self._ready = False
        # The system waits about 2 seconds before it refuses a password, so
        # the check must not stop the UI.
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        self._address = f"{self.net.get_host_name()}.local"
        self._password = sys_utils.get_known_password()
        self._ready = True

    def update(self, force=False):
        self.clear_screen()
        if self._ready:
            self._draw_pairs(
                [
                    (_("Address"), self._address),
                    (_("Password"), self._password or _("Set by you")),
                ]
            )
        return self.screen_update()
