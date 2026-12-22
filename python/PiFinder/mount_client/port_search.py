"""Find the USB port of the mount among the USB serial devices.

A GPS receiver sends data each second. A mount sends nothing until it gets
a command. PiFinder listens on each device and sends nothing. A device that
sends GPS data goes to gpsd. The other devices can be the mount: the connect
tries them one after the other, and the INDI driver checks the reply.
"""

import logging
import os
import re
import select
import termios
import time
import tty
from typing import Callable, Optional

from PiFinder.mount_client import service
from PiFinder.mount_client.settings import AUTO_PORT, auto_port_candidates

logger = logging.getLogger("MountControl.PortSearch")

# The speeds of GPS receivers, the most usual first.
BAUDS = (
    termios.B9600,
    termios.B4800,
    termios.B38400,
    termios.B115200,
    termios.B57600,
    termios.B19200,
)
# A GPS sends at least once per second at any speed. At the wrong speed, the
# data arrives damaged. A device with no data in this time is silent.
SILENT_S = 2.5
# The listen time for each other speed.
BAUD_S = 1.5
SLICE_S = 0.25
# The time that gpsd gets to close a device.
CLOSE_S = 2.0

GPS = "gps"
SILENT = "silent"
# The device sends data that is not GPS data.
OTHER = "other"
BUSY = "busy"

_NMEA_RE = re.compile(rb"\$((?:G[ABILNPQ]|BD|QZ)[A-Z]{3},[^\r\n*$]*)\*([0-9A-F]{2})")


def has_gps_data(data: bytes) -> bool:
    """True when the data has a complete NMEA sentence or u-blox message
    with a correct checksum. gpsd can set a u-blox receiver to its binary
    protocol."""
    for match in _NMEA_RE.finditer(data):
        checksum = 0
        for byte in match.group(1):
            checksum ^= byte
        if checksum == int(match.group(2), 16):
            return True
    start = data.find(b"\xb5\x62")
    while start >= 0:
        body_end = start + 6 + int.from_bytes(data[start + 4 : start + 6], "little")
        if start + 6 <= body_end and body_end + 2 <= len(data):
            a = b = 0
            for byte in data[start + 2 : body_end]:
                a = (a + byte) & 0xFF
                b = (b + a) & 0xFF
            if data[body_end : body_end + 2] == bytes((a, b)):
                return True
        start = data.find(b"\xb5\x62", start + 1)
    return False


def _set_speed(fd: int, baud: int) -> None:
    tty.setraw(fd, termios.TCSANOW)
    attributes = termios.tcgetattr(fd)
    attributes[2] |= termios.CLOCAL | termios.CREAD
    # Keep the DTR line on after the close. Some mount controllers restart
    # when this line goes on again.
    attributes[2] &= ~termios.HUPCL
    attributes[4] = attributes[5] = baud
    termios.tcsetattr(fd, termios.TCSANOW, attributes)
    termios.tcflush(fd, termios.TCIFLUSH)


def listen(port: str, check: Callable[[], None] = lambda: None) -> str:
    """Listen on the port and say what it is: GPS, SILENT, OTHER, or BUSY
    when PiFinder cannot open it. Sends nothing. ``check`` runs in short
    intervals and can raise an exception to stop."""
    try:
        fd = os.open(port, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
    except OSError as e:
        logger.info("Cannot listen on %s: %s", port, e)
        return BUSY
    try:
        for index, baud in enumerate(BAUDS):
            _set_speed(fd, baud)
            data = b""
            end = time.monotonic() + (SILENT_S if index == 0 else BAUD_S)
            while (left := end - time.monotonic()) > 0:
                if select.select([fd], [], [], min(SLICE_S, left))[0]:
                    block = os.read(fd, 4096)
                    if not block:
                        return BUSY
                    data += block
                    if has_gps_data(data):
                        return GPS
                check()
            if index == 0 and not data:
                return SILENT
        return OTHER
    except (OSError, termios.error) as e:
        # For example, the user unplugs the device.
        logger.info("Cannot listen on %s: %s", port, e)
        return BUSY
    finally:
        os.close(fd)


class PortSearch:
    """Finds the ports that can be the mount, and gives GPS receivers to
    gpsd. Remembers each GPS until it is unplugged, so that a new attempt
    does not interrupt gpsd."""

    def __init__(
        self,
        candidates: Callable[[], list[str]] = auto_port_candidates,
        listen: Callable[[str, Callable[[], None]], str] = listen,
        release: Callable[[str], bool] = service.release_from_gpsd,
        give: Callable[[str], None] = service.give_to_gpsd,
    ):
        self._candidates = candidates
        self._listen = listen
        self._release = release
        self._give = give
        self._gps: set[tuple[str, int]] = set()

    @staticmethod
    def _key(device: str) -> Optional[tuple[str, int]]:
        """udev makes a new device node at each plug-in."""
        try:
            return device, os.stat(device).st_ino
        except OSError:
            return None

    def find(self, setting: str, check: Callable[[], None] = lambda: None) -> list[str]:
        """The ports that can be the mount, the best one first. A port
        number of the setting comes first, then the silent devices."""
        ports = self._candidates()
        if setting != AUTO_PORT and os.path.exists(setting):
            device = os.path.realpath(setting)
            others = [p for p in ports if os.path.realpath(p) != device]
            ports = [setting, *others]
        silent: list[str] = []
        talking: list[str] = []
        for port in ports:
            kind = self._identify(os.path.realpath(port), check)
            logger.info("USB serial device %s: %s", port, kind)
            if kind != GPS:
                (talking if kind == OTHER else silent).append(port)
        return silent + talking

    def _identify(self, device: str, check: Callable[[], None]) -> str:
        key = self._key(device)
        if key in self._gps:
            return GPS
        kind = self._listen(device, check)
        released = False
        try:
            if kind == BUSY and self._release(device):
                released = True
                end = time.monotonic() + CLOSE_S
                while (kind := self._listen(device, check)) == BUSY:
                    if time.monotonic() >= end:
                        break
                    time.sleep(SLICE_S)
                    check()
        except Exception:
            # A command stopped the search.
            if released:
                self._give(device)
            raise
        if kind == GPS:
            if key is not None:
                self._gps.add(key)
            self._give(device)
        return kind

    def give_back(self, devices: set[str]) -> None:
        """Give the devices that are a GPS to gpsd. They are not the mount
        port now."""
        for device in sorted(devices):
            self._identify(device, lambda: None)
