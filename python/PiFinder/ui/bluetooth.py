#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
Settings > Bluetooth > Devices: pair, connect and remove keyboards, remotes,
headsets and speakers.

The screen shows the state of a BluetoothSession, which searches for devices
while the screen is open.
"""

from typing import TYPE_CHECKING, List, Optional, Tuple

from PiFinder.bluetooth import OPTION, BluetoothDevice, BluetoothSession, BluetoothState
from PiFinder.i18n import N_
from PiFinder.ui.base import UIModule
from PiFinder.ui.layout import carousel_layout
from PiFinder.ui.ui_utils import TextLayouterScroll, draw_text_cached, wrap_to_width

if TYPE_CHECKING:
    # At runtime PiFinder.i18n gettext-installs _ into builtins.
    def _(message: str) -> str: ...


CONNECT = "connect"
DISCONNECT = "disconnect"
FORGET = "forget"


def action_label(action: str) -> str:
    return {
        CONNECT: _("Connect"),
        DISCONNECT: _("Disconnect"),
        FORGET: _("Forget"),
    }[action]


def device_actions(device: BluetoothDevice) -> Tuple[str, ...]:
    if not device.paired:
        return (CONNECT,)
    return (DISCONNECT if device.connected else CONNECT, FORGET)


def device_status(device: BluetoothDevice, state: BluetoothState) -> str:
    if state.busy == device.path:
        return _("Please wait")
    if state.failed == device.path:
        return _("Failed, try again")
    if device.connected:
        return _("Connected")
    return _("Not connected") if device.paired else _("Not paired")


class UIBluetooth(UIModule):
    """
    Settings > Bluetooth > Devices: the devices in a list like a menu. A check mark shows
    a connected device. RIGHT opens the screen of a device with its actions.
    During a pairing, that screen shows the code to type on the keyboard.
    """

    __title__ = N_("BLUETOOTH")

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._session: Optional[BluetoothSession] = None
        # The focus follows the device, because the search changes the order.
        self._focus: Optional[str] = None
        self._open: Optional[str] = None
        self._action_index = 0
        self._scroller: Optional[Tuple[tuple, TextLayouterScroll]] = None

    def active(self):
        if self._session is None and self._is_on():
            self._session = BluetoothSession()
            self._session.start()

    def inactive(self):
        if self._session is not None:
            self._session.stop()
            self._session = None

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------

    def _is_on(self) -> bool:
        return self.config_object.get_option(OPTION) == "On"

    @property
    def _state(self) -> BluetoothState:
        return BluetoothState() if self._session is None else self._session.state

    def _index(self, devices: Tuple[BluetoothDevice, ...]) -> int:
        for index, device in enumerate(devices):
            if device.path == self._focus:
                return index
        return 0

    def _open_device(self, state: BluetoothState) -> Optional[BluetoothDevice]:
        """The device of the device screen. Back to the list when it is gone."""
        for device in state.devices:
            if device.path == self._open:
                return device
        self._open = None
        return None

    # ------------------------------------------------------------------
    # Drawing
    # ------------------------------------------------------------------

    def _draw_lines(self, y: int, text: str, brightness: int = 192) -> int:
        font = self.fonts.base
        for line in wrap_to_width(text, font.font.getlength, self.display_class.resX):
            self.draw.text(
                (0, y), line, font=font.font, fill=self.colors.get(brightness)
            )
            y += font.height + 1
        return y

    def _draw_scrolling(self, pos, text: str, font, color, chars: int) -> None:
        key = (text, id(font), chars)
        if self._scroller is None or self._scroller[0] != key:
            scroller = TextLayouterScroll(
                text, draw=self.draw, color=color, font=font, width=chars
            )
            self._scroller = (key, scroller)
        self._scroller[1].draw(pos)

    def _draw_list(self, state: BluetoothState) -> None:
        top = self.display_class.titlebar_height + 4
        if self._session is None:
            self._draw_lines(top, _("Bluetooth is off"))
            return
        if state.available is False:
            self._draw_lines(top, _("Bluetooth is not available"))
            return
        if not state.devices:
            y = self._draw_lines(top, _("Searching..."), 255)
            self._draw_lines(y + 4, _("Set the device to pairing mode"))
            return
        layout = carousel_layout(self.display_class)
        half = layout.center_index
        focus = self._index(state.devices)
        self.draw.rectangle(layout.selection_box, outline=self.colors.get(128), width=1)
        for slot, row in enumerate(layout.rows):
            index = focus - half + slot
            if not 0 <= index < len(state.devices):
                continue
            device = state.devices[index]
            color = self.colors.get(row.brightness)
            if slot == half:
                width = self.display_class.resX - layout.text_x
                chars = int(width // row.font.font.getlength("M"))
                self._draw_scrolling(
                    (layout.text_x, row.y), device.name, row.font, color, chars
                )
            else:
                draw_text_cached(
                    self.screen,
                    (layout.text_x, row.y),
                    device.name,
                    row.font.font,
                    color,
                )
            if device.connected:
                draw_text_cached(
                    self.screen,
                    (layout.check_x, row.y),
                    self._CHECKMARK,
                    row.font.font,
                    color,
                )

    def _draw_device(self, state: BluetoothState, device: BluetoothDevice) -> None:
        y = self.display_class.titlebar_height + 2
        bold = self.fonts.bold
        self._draw_scrolling(
            (0, y), device.name, bold, self.colors.get(255), bold.line_length
        )
        y += bold.height + 3
        if state.busy == device.path and state.code is not None:
            y = self._draw_lines(y, _("Type this code on the keyboard, then Enter:"))
            self.draw.text(
                (0, y + 2),
                state.code,
                font=self.fonts.large.font,
                fill=self.colors.get(255),
            )
            return
        y = self._draw_lines(y, device_status(device, state)) + 2
        if state.busy is not None:
            return
        self.draw.line(
            [(0, y), (self.display_class.resX - 1, y)], fill=self.colors.get(64)
        )
        y += 4
        actions = device_actions(device)
        self._action_index = min(self._action_index, len(actions) - 1)
        for index, action in enumerate(actions):
            focused = index == self._action_index
            font = bold if focused else self.fonts.base
            if focused:
                self.draw.text(
                    (0, y),
                    self._RIGHT_ARROW,
                    font=bold.font,
                    fill=self.colors.get(255),
                )
            self.draw.text(
                (10, y),
                action_label(action),
                font=font.font,
                fill=self.colors.get(255 if focused else 192),
            )
            y += bold.height

    def update(self, force=False):
        state = self._state
        self.clear_screen()
        device = self._open_device(state)
        if device is None:
            self._draw_list(state)
        else:
            self._draw_device(state, device)
        return self.screen_update()

    # ------------------------------------------------------------------
    # Keys
    # ------------------------------------------------------------------

    def _move(self, step: int) -> None:
        state = self._state
        device = self._open_device(state)
        if device is not None:
            last = len(device_actions(device)) - 1
            self._action_index = min(last, max(0, self._action_index + step))
        elif state.devices:
            index = self._index(state.devices) + step
            index = min(len(state.devices) - 1, max(0, index))
            self._focus = state.devices[index].path

    def key_up(self):
        self._move(-1)

    def key_down(self):
        self._move(1)

    def key_right(self):
        state = self._state
        device = self._open_device(state)
        if device is not None:
            self._choose(state, device)
        elif state.devices:
            self._focus = self._open = state.devices[self._index(state.devices)].path
            self._action_index = 0

    def _choose(self, state: BluetoothState, device: BluetoothDevice) -> None:
        if self._session is None or state.busy is not None:
            return
        actions: List[str] = list(device_actions(device))
        action = actions[min(self._action_index, len(actions) - 1)]
        if action == CONNECT:
            self._session.connect(device.path)
        elif action == DISCONNECT:
            self._session.disconnect(device.path)
        else:
            self._session.forget(device.path)
        self._action_index = 0

    def key_left(self):
        if self._open is not None:
            self._open = None
            return False
        return True
