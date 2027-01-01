"""The two-star alignment of a Nexus DSC, with plate solves as the stars.

A Nexus DSC (Astro Devices) knows its position from encoders. After each start
it needs syncs at two places before its position and its gotos are correct.
The INDI driver (LX200 Basic) cannot tell if the Nexus is aligned. So PiFinder
uses its own connection while the driver is disconnected: some models of the
Nexus can accept only one client.

The commands are LX200 commands: ``:Sr``, ``:Sd`` and ``:CM`` for a sync, and
``:GW``. The second letter of its reply is T when the Nexus is aligned. The open
source eFinder aligns a Nexus with the same commands.
"""

import logging
import socket
import time
from dataclasses import dataclass
from typing import Optional

from PiFinder.mount_client.target_follow import angular_distance

logger = logging.getLogger("MountControl.Nexus")

CONNECT_TIMEOUT_S = 3.0
REPLY_TIMEOUT_S = 3.0
# The Nexus calculates its alignment after the sync.
SETTLE_S = 1.0
# The user can also align on the Nexus itself. PiFinder asks a Nexus that was not
# aligned this often, and connects when it is.
ASK_PERIOD_S = 5.0
# The second place must be this far from each earlier place: in azimuth, and
# on the sky. Near the zenith, a large azimuth angle is a small move.
MIN_AZIMUTH_DEG = 60.0
MIN_DISTANCE_DEG = 30.0
# Above this altitude the azimuth of a place is not exact.
MAX_ALTITUDE_DEG = 75.0
# Two places align the Nexus. Its alignment method with three stars needs one
# more.
NORMAL_PLACES = 2
MAX_PLACES = 3


def _sexagesimal(value: float) -> tuple[int, int, int]:
    seconds = round(abs(value) * 3600)
    return seconds // 3600, seconds // 60 % 60, seconds % 60


def ra_text(ra_deg: float) -> str:
    hours, minutes, seconds = _sexagesimal(ra_deg % 360.0 / 15.0)
    return f"{hours % 24:02d}:{minutes:02d}:{seconds:02d}"


def dec_text(dec_deg: float) -> str:
    degrees, minutes, seconds = _sexagesimal(dec_deg)
    return f"{'-' if dec_deg < 0 else '+'}{degrees:02d}*{minutes:02d}:{seconds:02d}"


class NexusLink:
    """A short connection to the Nexus. Each method can raise OSError."""

    def __init__(self, host: str, port: int):
        self._socket = socket.create_connection((host, port), CONNECT_TIMEOUT_S)

    def __enter__(self) -> "NexusLink":
        return self

    def __exit__(self, *_exc) -> None:
        self._socket.close()

    def _ask(self, command: str, size: Optional[int] = None) -> str:
        """The reply up to "#", or ``size`` characters. Empty: no reply."""
        self._socket.sendall(command.encode("ascii"))
        reply = b""
        end = time.monotonic() + REPLY_TIMEOUT_S
        while not reply.endswith(b"#") and len(reply) != size:
            left = end - time.monotonic()
            if left <= 0:
                break
            self._socket.settimeout(left)
            try:
                data = self._socket.recv(1)
            except socket.timeout:
                break
            if not data:
                raise ConnectionError("the Nexus closed the connection")
            reply += data
        logger.info("Nexus: %s %r", command[:3], reply if size else len(reply))
        return reply.decode("latin-1").rstrip("#")

    def aligned(self) -> Optional[bool]:
        """None when the Nexus does not tell it."""
        reply = self._ask(":GW#")
        logger.info("Nexus alignment: %r", reply)
        return reply[1] == "T" if len(reply) >= 2 else None

    def sync(self, ra_deg: float, dec_deg: float) -> bool:
        """Sync to a JNow position. False when the Nexus refuses it."""
        return (
            self._ask(f":Sr{ra_text(ra_deg)}#", 1) == "1"
            and self._ask(f":Sd{dec_text(dec_deg)}#", 1) == "1"
            and self._ask(":CM#") != ""
        )


@dataclass(frozen=True)
class Place:
    """A place in the sky: JNow RA and Dec, altitude and azimuth (degrees)."""

    ra: float
    dec: float
    alt: float
    az: float


def azimuth_from(places: list[Place], place: Place) -> float:
    """The smallest azimuth angle from the places to ``place``, 0 without
    places."""
    return min((abs((place.az - p.az + 180) % 360 - 180) for p in places), default=0.0)


def far_enough(places: list[Place], place: Place) -> bool:
    """True when a sync at ``place`` adds to the syncs at the places."""
    return not places or (
        azimuth_from(places, place) >= MIN_AZIMUTH_DEG
        and all(
            angular_distance(p.ra, p.dec, place.ra, place.dec) >= MIN_DISTANCE_DEG
            for p in places
        )
    )
