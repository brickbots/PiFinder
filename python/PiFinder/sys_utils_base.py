"""
Abstract base for PiFinder system utilities.

Defines the public API contract and shared implementations used by all
platform backends (Debian, NixOS, fake/testing).
"""

import logging
import socket
import subprocess
import zipfile
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Optional, Union

from PiFinder import utils, wifi_scan, wifi_spec

BACKUP_PATH = str(utils.data_dir / "PiFinder_backup.zip")

logger = logging.getLogger("SysUtils")


# ---------------------------------------------------------------------------
# Network ABC — shared + abstract methods
# ---------------------------------------------------------------------------


def is_valid_ap_passphrase(passphrase: str) -> bool:
    """The access point takes a passphrase only. A phone shows it, and the
    user types it, so a 64-digit key is not accepted."""
    return wifi_spec.is_valid_passphrase(passphrase)


def is_valid_ap_name(ap_name: str) -> bool:
    """An SSID that every phone can show: no control characters."""
    return wifi_spec.is_valid_ssid(ap_name.encode("utf-8")) and ap_name.isprintable()


class NetworkBase(ABC):
    """Base class for platform-specific Network implementations."""

    _wifi_mode: str = "Client"
    _wifi_networks: list = []

    def get_host_name(self) -> str:
        return socket.gethostname()

    def is_wired_connected(self) -> bool:
        """True when a wired (ethernet) link is the active uplink. Overridden
        on hardware; the base default assumes no wired link."""
        return False

    def local_ip(self) -> str:
        # In AP mode the only address is the AP's own — unless an ethernet
        # cable is plugged in, in which case the device is really reachable on
        # the wired IP, so fall through to it. wifi_mode() gives the live mode.
        if self.wifi_mode() == "AP" and not self.is_wired_connected():
            return "10.10.10.1"
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("192.255.255.255", 1))
            ip = s.getsockname()[0]
        except Exception:
            ip = "NONE"
        finally:
            s.close()
        return ip

    def get_active_label(self) -> str:
        """Label for the active uplink, for the status display: a wired link
        wins (shown as 'Ethernet'), then the connected client SSID, then the
        AP name; empty if nothing is up."""
        if self.is_wired_connected():
            return "Ethernet"
        ssid = self.get_connected_ssid()
        if ssid:
            return ssid
        if self.wifi_mode() == "AP":
            return self.get_ap_name()
        return ""

    def wifi_mode(self) -> str:
        return self._wifi_mode

    def get_wifi_networks(self):
        return self._wifi_networks

    def set_wifi_mode(self, mode: str) -> None:
        """Apply the WiFi mode. _go_ap() and _go_client() must be safe to call
        when the radio is already in that mode."""
        if mode == "AP":
            self._go_ap()
        elif mode == "Client":
            self._go_client()
        self._wifi_mode = mode

    @abstractmethod
    def _go_ap(self) -> None: ...

    @abstractmethod
    def _go_client(self) -> None: ...

    @abstractmethod
    def populate_wifi_networks(self) -> None: ...

    @abstractmethod
    def delete_wifi_network(self, network_id) -> None: ...

    @abstractmethod
    def add_wifi_network(self, ssid: Union[str, bytes], key_mgmt, psk=None) -> None: ...

    def get_last_scan(self) -> Optional[wifi_scan.Scan]:
        """The networks that the PiFinder saw in its last WiFi scan."""
        return wifi_scan.load()

    @abstractmethod
    def get_ap_name(self) -> str: ...

    @abstractmethod
    def get_ap_passphrase(self) -> Optional[str]:
        """The passphrase of the access point, or None when it is open."""

    @abstractmethod
    def set_access_point(
        self,
        ap_name: str,
        passphrase: Optional[str] = None,
        reactivate: bool = True,
    ) -> bool:
        """Set the name of the access point, and its passphrase if given.

        Without a passphrase, the access point keeps the one it has. Returns
        False if a value is not valid or the change failed."""

    @abstractmethod
    def get_wifi_country(self) -> str:
        """The two-letter WiFi country, or "" when no country is set."""

    @abstractmethod
    def set_wifi_country(self, country: str) -> bool: ...

    @abstractmethod
    def get_connected_ssid(self) -> str: ...

    @abstractmethod
    def set_host_name(self, hostname: str) -> None: ...


# ---------------------------------------------------------------------------
# Backup / restore (stdlib zipfile — portable across all platforms)
# ---------------------------------------------------------------------------


def remove_backup() -> None:
    """Removes backup file."""
    path = Path(BACKUP_PATH)
    if path.exists():
        path.unlink()


def backup_userdata() -> str:
    """
    Back up userdata to a single zip file.

    Backs up:
        config.json
        observations.db
        obslists/*
    """
    remove_backup()

    files = [
        utils.data_dir / "config.json",
        utils.data_dir / "observations.db",
    ]
    for p in utils.data_dir.glob("obslists/*"):
        files.append(p)

    with zipfile.ZipFile(BACKUP_PATH, "w", zipfile.ZIP_DEFLATED) as zf:
        for filepath in files:
            filepath = Path(filepath)
            if filepath.exists():
                zf.write(filepath, filepath.relative_to("/"))

    return BACKUP_PATH


def restore_userdata(zip_path: str) -> None:
    """
    Restore userdata from a zip backup.
    OVERWRITES existing data!
    """
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall("/")


# ---------------------------------------------------------------------------
# Service control (shared across Debian + NixOS)
# ---------------------------------------------------------------------------


def restart_pifinder() -> None:
    """Restart the PiFinder service via systemctl."""
    import subprocess

    logger.info("SYS: Restarting PiFinder")
    # Must be the full unit name: the NixOS sudoers rule allows exactly
    # "systemctl restart pifinder.service", and sudo matches arguments
    # verbatim — "restart pifinder" is refused and the restart silently
    # never happens (the UI shows "Restarting..." but the stale process
    # keeps running, e.g. with the old screen_direction IMU geometry).
    result = subprocess.run(
        ["sudo", "-n", "systemctl", "restart", "pifinder.service"],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        logger.error("SYS: PiFinder restart failed: %s", result.stderr.strip())


# ---------------------------------------------------------------------------
# GPSD serial speed
# ---------------------------------------------------------------------------

# The gpsd start script (nixos/services.nix) reads gps_baud_rate from
# config.json. It writes the speed that it gave gpsd to this file: "115200",
# or "auto" for the autobaud hunt. The file exists while gpsd runs.
GPSD_SPEED_FILE = Path("/run/pifinder-gpsd/speed")


def gpsd_speed(baud_rate: int) -> str:
    """The gpsd speed for a menu choice. Only 115200 sets a fixed speed."""
    return "115200" if baud_rate == 115200 else "auto"


def check_and_sync_gpsd_config(baud_rate: int) -> bool:
    """
    Restarts gpsd when it runs with a speed that is not the menu choice.
    Returns True if gpsd restarted. When gpsd does not run, it reads the
    choice at its next start, so there is nothing to do.
    """
    try:
        running = GPSD_SPEED_FILE.read_text().strip()
    except OSError:
        logger.info("SYS: gpsd does not run, it reads baud %d at start", baud_rate)
        return False
    if running == gpsd_speed(baud_rate):
        logger.info("SYS: gpsd speed %s is correct", running)
        return False
    update_gpsd_config(baud_rate)
    return True


def update_gpsd_config(baud_rate: int) -> None:
    """Restarts gpsd, which then reads the baud rate from config.json."""
    logger.info("SYS: Restarting gpsd for baud rate %d", baud_rate)
    # The NixOS sudoers rule allows exactly this command.
    result = subprocess.run(
        ["sudo", "-n", "systemctl", "restart", "gpsd.service"],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"gpsd restart failed: {result.stderr.strip()}")
