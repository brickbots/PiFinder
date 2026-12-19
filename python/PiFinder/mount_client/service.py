"""The system side of mount control: the indiserver service and the USB
port of the mount.

Two marker files in MARKER_DIR tell the system what mount control needs.
They persist, so the state also holds at boot, before PiFinder starts:

- ENABLED_FILE: mount control is on. indiserver.service runs only while
  this file exists (nixos/indi.nix). PiFinder starts or stops the service
  when the setting changes.
- USB_FILE: mount control is on with a USB connection. The file holds the
  mount port, for example /dev/ttyUSB0, or "auto". A udev rule keeps gpsd
  hotplug off the tty with that name or link, so gpsd does not probe the
  mount controller. A GPS on any other port still goes to gpsd. With
  "auto", the rule keeps gpsd off every USB serial tty except a u-blox GPS
  (nixos/indi.nix). udev applies the rule at plug-in, so a device that is
  plugged in needs a replug after a change.
"""

import logging
import os
import subprocess
from pathlib import Path
from typing import Callable, Optional

from PiFinder.mount_client.settings import AUTO_PORT, auto_port_candidates

logger = logging.getLogger("MountControl.Service")

MARKER_DIR = Path("/var/lib/pifinder/mount")
ENABLED_FILE = "enabled"
USB_FILE = "usb"
SERVICE = "indiserver.service"


def _read_marker(marker: Path) -> Optional[str]:
    """The first line of the marker, or None if it does not exist."""
    try:
        return marker.read_text().strip()
    except OSError:
        return None


def _set_marker(marker: Path, content: Optional[str]) -> bool:
    """Write the marker, or remove it for None. Return True if this
    changed it."""
    if _read_marker(marker) == content:
        return False
    try:
        if content is None:
            marker.unlink()
        else:
            marker.write_text(content + "\n")
    except OSError as e:
        logger.warning("Cannot update %s: %s", marker, e)
        return False
    logger.info("%s: %s", marker, content)
    return True


def _systemctl(action: str, run: Callable[..., subprocess.CompletedProcess]) -> bool:
    try:
        result = run(
            ["sudo", "-n", "systemctl", action, SERVICE],
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as e:
        logger.warning("Cannot %s %s: %s", action, SERVICE, e)
        return False
    if result.returncode != 0:
        logger.warning("Cannot %s %s: %s", action, SERVICE, result.stderr)
        return False
    return True


def _port_present(port: str, candidates: Callable[[], list[str]]) -> bool:
    """True if the port exists now. For "auto": a device that the auto
    port can use exists now."""
    if port == AUTO_PORT:
        return bool(candidates())
    return os.path.exists(port)


def apply(
    enabled: bool,
    usb_port: Optional[str],
    marker_dir: Path = MARKER_DIR,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    candidates: Callable[[], list[str]] = auto_port_candidates,
) -> bool:
    """Write the markers, and start or stop indiserver. usb_port is the
    mount port with a USB connection, else None. Does nothing where the
    marker directory does not exist (not the NixOS image).

    Return True if the gpsd rule changed for a port that exists now: that
    device needs a replug. ``candidates`` gives the devices of the auto
    port (mount_settings.auto_port_candidates)."""
    if not marker_dir.is_dir():
        return False
    usb_file = marker_dir / USB_FILE
    old_port = _read_marker(usb_file)
    new_port = usb_port if enabled else None
    _set_marker(marker_dir / ENABLED_FILE, "" if enabled else None)
    changed = _set_marker(usb_file, new_port)
    _systemctl("start" if enabled else "stop", run)
    return changed and any(
        port is not None and _port_present(port, candidates)
        for port in (old_port, new_port)
    )
