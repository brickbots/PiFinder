"""
The server end of a telemetry recording (Telemetry > Save to).

The lines go to the local rsyslog as syslog messages. rsyslog runs only during
the recording, and keeps the lines until the server has them
(nixos/telemetry.nix). The server writes the lines of one
session to one file, so the file is the same as ``session.jsonl`` on the card.

An image goes in parts, one JSON line for each part. The server writes them to
``images.jsonl``. This module makes PNG files of them:

    python -m PiFinder.telemetry_remote <session directory>
"""

import base64
import hashlib
import json
import logging
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional

logger = logging.getLogger("Telemetry")

SOCKET_PATH = Path("/run/pifinder-telemetry/log.sock")
SERVICE = "pifinder-telemetry-log.service"
# nixos/telemetry.nix reads this file.
ADDRESS_FILE = Path("/var/lib/pifinder/telemetry/server")
DEFAULT_PORT = 5140
HOST = re.compile(r"[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")
MACHINE_ID_PATH = Path("/etc/machine-id")
APP_NAME = "pifinder-telemetry"
# The message id field of a syslog message tells the server which file it is for.
EVENT, IMAGE = "event", "image"
# Facility local0, severity informational.
PRIORITY = 16 * 8 + 6
# Lines and images that wait here while rsyslog does not take them.
MAX_WAITING = 5000
MAX_IMAGES = 20
# Bytes of an image in one message.
IMAGE_PART = 30000
# Each PNG file ends with these bytes. Without them the camera process still
# writes the file.
PNG_END = b"IEND\xaeB`\x82"
IMAGE_NAME = re.compile(r"img_[0-9.]+\.png")
# Seconds that close() waits for a full socket.
CLOSE_WAIT_S = 1.0


def parse_address(text: str) -> Optional[tuple[str, int]]:
    """The host and the port of "host" or "host:port". None if it is wrong."""
    host, _colon, port = text.strip().partition(":")
    port = port or str(DEFAULT_PORT)
    if not HOST.fullmatch(host) or not re.fullmatch(r"[0-9]{1,5}", port):
        return None
    return (host, int(port)) if 0 < int(port) < 65536 else None


def server_address() -> Optional[str]:
    """The address that the user gave, as "host:port". None without one."""
    try:
        lines = ADDRESS_FILE.read_text().splitlines()
    except OSError:
        return None
    values = dict(line.partition("=")[::2] for line in lines)
    return f"{values.get('TELEMETRY_HOST')}:{values.get('TELEMETRY_PORT')}"


def _service(action: str) -> None:
    """Start, stop or restart the rsyslog that sends the lines."""
    command = ["sudo", "-n", "systemctl", action, "--no-block", SERVICE]
    try:
        result = subprocess.run(command, capture_output=True, timeout=5)
    except (OSError, subprocess.SubprocessError) as e:
        logger.warning("Cannot %s %s: %s", action, SERVICE, e)
        return
    if result.returncode != 0:
        logger.warning("Cannot %s %s: %s", action, SERVICE, result.stderr)


def set_server_address(text: str) -> bool:
    """Save the address for rsyslog. An empty text removes it. Returns False
    for a wrong address, and where the directory does not exist (not the NixOS
    image)."""
    address = parse_address(text)
    try:
        if not text.strip():
            ADDRESS_FILE.unlink(missing_ok=True)
        elif address is None:
            return False
        else:
            # The rename gives rsyslog the full file.
            new = ADDRESS_FILE.with_suffix(".new")
            new.write_text(
                f"TELEMETRY_HOST={address[0]}\nTELEMETRY_PORT={address[1]}\n"
            )
            new.replace(ADDRESS_FILE)
    except OSError as e:
        logger.warning("Cannot save the telemetry server: %s", e)
        return False
    # Without an address, a recording that runs keeps the old one to its end.
    if address:
        _service("try-restart")
    return True


def device_name() -> str:
    """The host name, with a part that is different for each PiFinder: most of
    them have the same host name."""
    try:
        machine = MACHINE_ID_PATH.read_bytes().strip()
    except OSError:
        machine = b""
    return f"{socket.gethostname()}-{hashlib.sha256(machine).hexdigest()[:6]}"


class RemoteSession:
    """Takes the lines and the images of one recording.

    ``writelines``, ``flush`` and ``close`` are the methods of a file.
    ``flush`` never waits, because the integrator loop calls it."""

    def __init__(self, session: str, image_dir: Optional[Path] = None) -> None:
        self._session = session
        self._device = device_name()
        self._waiting: deque = deque()
        self._lost = 0
        self.sent_bytes = 0
        # Without a session directory on the card, the camera process writes
        # the images to /tmp (in memory), and they go when they are sent.
        self._temporary = image_dir is None
        self.image_dir = image_dir or Path(tempfile.mkdtemp(prefix="telemetry-"))
        self._images: deque = deque()
        self._socket = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self._socket.setblocking(False)
        _service("start")

    @property
    def busy(self) -> bool:
        """True while there are lines or images that rsyslog does not have."""
        return bool(self._waiting or self._images)

    def writelines(self, lines: Iterable[str]) -> None:
        for line in lines:
            self._waiting.append(self._message(EVENT, line.rstrip()))
        while len(self._waiting) > MAX_WAITING:
            self._waiting.popleft()
            self._lost += 1

    def add_image(self, path: Path) -> None:
        """Send this file when the camera process has written it."""
        self._images.append(path)
        while len(self._images) > MAX_IMAGES:
            self._remove(self._images.popleft())
            self._lost += 1

    def flush(self) -> None:
        """Give rsyslog the messages that it takes now. The rest waits."""
        self._read_image()
        while self._waiting:
            try:
                self._socket.sendto(self._waiting[0], str(SOCKET_PATH))
            except OSError:
                # The socket is full, or rsyslog does not run.
                break
            self.sent_bytes += len(self._waiting.popleft())
        if self._lost:
            logger.warning("Telemetry server: %d lines or images lost", self._lost)
            self._lost = 0

    def close(self) -> None:
        end = time.monotonic() + CLOSE_WAIT_S
        self.flush()
        while self.busy and SOCKET_PATH.exists() and time.monotonic() < end:
            time.sleep(0.01)
            self.flush()
        if self.busy:
            logger.warning(
                "Telemetry server: %d lines and %d images not sent",
                len(self._waiting),
                len(self._images),
            )
        self._socket.close()
        _service("stop")
        if self._temporary:
            shutil.rmtree(self.image_dir, ignore_errors=True)

    def _read_image(self) -> None:
        """Make messages of the next image, after the messages before it."""
        if not self._images or self._waiting:
            return
        path = self._images[0]
        try:
            data = path.read_bytes()
        except OSError:
            data = b""
        if not data.endswith(PNG_END):
            # A failed save never gives a file, so a later image removes it.
            if len(self._images) > 1:
                self._remove(self._images.popleft())
            return
        self._images.popleft()
        parts = range(0, len(data), IMAGE_PART)
        for number, start in enumerate(parts):
            part = {
                "name": path.name,
                "part": number,
                "of": len(parts),
                "data": base64.b64encode(data[start : start + IMAGE_PART]).decode(),
            }
            self._waiting.append(self._message(IMAGE, json.dumps(part)))
        self._remove(path)

    def _remove(self, path: Path) -> None:
        if self._temporary:
            path.unlink(missing_ok=True)

    def _message(self, kind: str, line: str) -> bytes:
        """One syslog message (RFC 5424). The process id field has the session."""
        now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        return (
            f"<{PRIORITY}>1 {now} {self._device} {APP_NAME} {self._session} {kind} - "
            f"{line}"
        ).encode()


def unpack_images(session_dir: Path) -> int:
    """Write the PNG files of a session from the server. Returns how many."""
    images: dict = {}
    count = 0
    with open(session_dir / "images.jsonl") as lines:
        for line in lines:
            try:
                part = json.loads(line)
                name, number, of = part["name"], part["part"], part["of"]
                data = base64.b64decode(part["data"])
            except (ValueError, KeyError, TypeError):
                continue  # a line that a stop of the server cut
            # The server takes data from each sender, so check the name.
            if not IMAGE_NAME.fullmatch(str(name)):
                continue
            parts = images.setdefault(name, {})
            parts[number] = data
            if len(parts) == of:
                (session_dir / name).write_bytes(
                    b"".join(parts[n] for n in sorted(parts))
                )
                del images[name]
                count += 1
    return count


if __name__ == "__main__":
    for argument in sys.argv[1:]:
        print(f"{argument}: {unpack_images(Path(argument))} images")
