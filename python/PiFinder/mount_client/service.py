"""The system side of mount control: the indiserver service and the USB
port of the mount.

Two marker files in MARKER_DIR tell the system what mount control needs.
They persist, so the state also holds at boot, before PiFinder starts:

- ENABLED_FILE: mount control is on. indiserver.service runs only while
  this file exists (nixos/indi.nix). PiFinder starts or stops the service
  when the setting changes.
- USB_FILE: mount control is on with a USB connection. The file holds the
  mount port, for example /dev/ttyUSB0, or "auto". After a good connect,
  it holds the link of the mount device (known_port.py). A udev rule keeps gpsd
  hotplug off the tty with that name or link, so gpsd does not probe the
  mount controller. A GPS on any other port still goes to gpsd. With
  "auto", the rule keeps gpsd off every USB serial tty except a named GPS
  (nixos/indi.nix). udev applies the rule at plug-in. gpsd can already
  hold the mount port, for example after a boot with mount control off.
  Then PiFinder tells gpsd to close the mount port (gpsdctl remove). When
  PiFinder finds a GPS during the search for the mount, it gives the GPS
  to gpsd (gpsdctl add).
"""

import logging
import os
import re
import subprocess
from pathlib import Path
from typing import Callable, Optional

from PiFinder.mount_client.known_port import KnownPort, uses_known_port
from PiFinder.mount_client.settings import AUTO_PORT, auto_port_candidates

logger = logging.getLogger("MountControl.Service")

MARKER_DIR = Path("/var/lib/pifinder/mount")
ENABLED_FILE = "enabled"
USB_FILE = "usb"
SERVICE = "indiserver.service"
# The sudo rules in nixos/indi.nix permit only "add /dev/tty*" and
# "remove /dev/tty*".
GPSDCTL = "/run/current-system/sw/sbin/gpsdctl"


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


def _devices(port: Optional[str], candidates: Callable[[], list[str]]) -> set[str]:
    """The devices of the port that exist now, for "auto" the devices
    that the auto port can use."""
    if port is None:
        return set()
    paths = candidates() if port == AUTO_PORT else [port]
    return {os.path.realpath(path) for path in paths if os.path.exists(path)}


def _gpsdctl(
    action: str, device: str, run: Callable[..., subprocess.CompletedProcess]
) -> bool:
    try:
        result = run(
            ["sudo", "-n", GPSDCTL, action, device],
            capture_output=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as e:
        logger.warning("Cannot %s %s in gpsd: %s", action, device, e)
        return False
    if result.returncode != 0:
        output = (result.stderr or result.stdout or b"").strip()
        logger.info("gpsd did not %s %s: %s", action, device, output)
        return False
    logger.info("gpsd: %s %s", action, device)
    return True


def release_from_gpsd(
    device: str, run: Callable[..., subprocess.CompletedProcess] = subprocess.run
) -> bool:
    """Tell gpsd to close the device. gpsd replies with an error for a
    device that it does not have."""
    return _gpsdctl("remove", device, run)


def give_to_gpsd(
    device: str, run: Callable[..., subprocess.CompletedProcess] = subprocess.run
) -> None:
    """Tell gpsd to use the GPS. Only for a device that the gpsd udev rules
    know: they give it a gpsN link. The device then also goes to gpsd at
    the next boot."""
    try:
        result = run(
            ["udevadm", "info", "-q", "symlink", "-n", device],
            capture_output=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as e:
        logger.warning("Cannot read the links of %s: %s", device, e)
        return
    links = (result.stdout or b"").decode(errors="replace").split()
    if any(re.fullmatch(r"gps[0-9]+", link) for link in links):
        _gpsdctl("add", device, run)
    else:
        logger.info("gpsd has no rule for %s", device)


def apply(
    enabled: bool,
    usb_port: Optional[str],
    marker_dir: Path = MARKER_DIR,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    candidates: Callable[[], list[str]] = auto_port_candidates,
    known: Optional[KnownPort] = None,
) -> set[str]:
    """Write the markers, and start or stop indiserver. usb_port is the
    mount port with a USB connection, else None. Does nothing where the
    marker directory does not exist (not the NixOS image).

    ``known`` is the mount device of an earlier connect with these
    settings. Then the marker holds its link. gpsd closes the known device,
    or the port of the setting if that names one device. For the other
    settings, the connect finds the port (port_search.py).

    Return the devices that were a mount port and are not now, without the
    known mount. One of them can be a GPS. ``candidates`` gives the devices
    of the auto port (mount_settings.auto_port_candidates)."""
    if not marker_dir.is_dir():
        return set()
    usb_file = marker_dir / USB_FILE
    old_port = _read_marker(usb_file)
    new_port = usb_port if enabled else None
    if new_port is not None and known is not None:
        new_port = known.link
    _set_marker(marker_dir / ENABLED_FILE, "" if enabled else None)
    changed = _set_marker(usb_file, new_port)
    found = known.find() if known is not None else None
    mount = {os.path.realpath(found)} if found is not None else set()
    if known is None and not uses_known_port(new_port):
        mount = _devices(new_port, candidates)
    if new_port is not None:
        for device in sorted(mount):
            release_from_gpsd(device, run)
    _systemctl("start" if enabled else "stop", run)
    if not changed:
        return set()
    return _devices(old_port, candidates) - _devices(new_port, candidates) - mount


def set_mount_port(known: KnownPort, marker_dir: Path = MARKER_DIR) -> None:
    """After a good connect: write the link of the mount device, so that
    the udev rule keeps gpsd off only that device."""
    usb_file = marker_dir / USB_FILE
    if usb_file.exists():
        _set_marker(usb_file, known.link)
