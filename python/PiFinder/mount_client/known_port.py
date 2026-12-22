"""The USB device of the mount, remembered after a good connect.

Only for the port setting "auto". A port that the user selects is used as it
is. After a good connect, PiFinder stores the /dev/serial links of the mount
port. The next connect uses that device first, and the udev rule keeps gpsd
off only that device (service.py).

The device belongs to one mount model: after a change of the model, PiFinder
finds the mount port again (port_search.py).
"""

import json
import logging
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

from PiFinder.mount_client.settings import (
    BY_ID_DIR,
    DEV_GLOBS,
    PORT_RE,
    port_links,
    unlinked_devices,
)

logger = logging.getLogger("MountControl.KnownPort")

FILE_NAME = "mount_usb_port.json"
BY_PATH_DIR = "/dev/serial/by-path"


@dataclass(frozen=True)
class KnownPort:
    """The links of the mount port.

    ``by_id`` has the name and the serial number of the USB adapter. It
    stays the same in another USB socket. ``by_path`` is the USB socket.
    With ``shared_id``, another device had the same by-id name, so only the
    socket identifies the mount.
    """

    by_id: str = ""
    by_path: str = ""
    shared_id: bool = False

    @property
    def link(self) -> str:
        """The link that names only the mount, for the udev rule."""
        if self.by_path and (self.shared_id or not self.by_id):
            return self.by_path
        return self.by_id

    def find(self, by_id_dir: str = BY_ID_DIR) -> Optional[str]:
        """The link of the mount port, or None when the mount is not
        plugged in. When two devices have the same by-id name, that link
        goes to only one of them. The other one has no by-id link."""
        if self.link == self.by_path:
            return self.by_path if os.path.exists(self.by_path) else None
        if not os.path.exists(self.by_id):
            return None
        if self.by_path and os.path.exists(self.by_path):
            device = os.path.realpath(self.by_path)
            linked = {os.path.realpath(link) for link in port_links(by_id_dir)}
            if device not in linked:
                return self.by_path
        return self.by_id


def identify(
    port: str,
    by_id_dir: str = BY_ID_DIR,
    by_path_dir: str = BY_PATH_DIR,
    dev_globs: tuple[str, ...] = DEV_GLOBS,
) -> Optional[KnownPort]:
    """The links of a connected port, or None when it has no links."""
    device = os.path.realpath(port)

    def link_in(directory: str) -> str:
        for link in port_links(directory):
            if os.path.realpath(link) == device:
                return link
        return ""

    by_id, by_path = link_in(by_id_dir), link_in(by_path_dir)
    if not by_id and not by_path:
        return None
    return KnownPort(by_id, by_path, bool(unlinked_devices(by_id_dir, dev_globs)))


class KnownPortStore:
    """The file with the known port. Without a path it stays in memory."""

    def __init__(self, path: Optional[Path] = None):
        self.path = path
        self._memory: dict = {}

    def _read(self) -> dict:
        if self.path is None:
            return self._memory
        try:
            data = json.loads(self.path.read_text())
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            logger.warning("Cannot read %s: %s", self.path, e)
            return {}
        return data if isinstance(data, dict) else {}

    def load(self, model: str) -> Optional[KnownPort]:
        """The known port of this model."""
        data = self._read()
        if data.get("model") != model:
            return None
        by_id, by_path = data.get("by_id"), data.get("by_path")
        if not isinstance(by_id, str) or not isinstance(by_path, str):
            return None
        if any(link and not PORT_RE.match(link) for link in (by_id, by_path)):
            return None
        if not by_id and not by_path:
            return None
        return KnownPort(by_id, by_path, data.get("shared_id") is True)

    def save(self, model: str, known: KnownPort) -> KnownPort:
        """Store the known port and return it. In the same USB socket,
        ``shared_id`` stays set when the other device is unplugged."""
        old = self.load(model)
        if old is not None and old.link == old.by_path == known.by_path:
            known = KnownPort(known.by_id, known.by_path, True)
        if known == old:
            return known
        data = {"model": model, **asdict(known)}
        if self.path is None:
            self._memory = data
            return known
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps(data, indent=2))
            os.replace(temporary, self.path)
        except OSError as e:
            logger.warning("Cannot write %s: %s", self.path, e)
        return known
