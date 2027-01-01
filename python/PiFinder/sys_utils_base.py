"""
Abstract base for PiFinder system utilities.

Defines the public API contract and shared implementations used by all
platform backends (Debian, NixOS, fake/testing).
"""

import json
import logging
import os
import re
import socket
import subprocess
import tempfile
import zipfile
from abc import ABC, abstractmethod
from pathlib import Path
from typing import BinaryIO, Callable, Dict, List, Optional, Tuple, Union

import pytz

from PiFinder import data_packs, utils, wifi_scan, wifi_spec

BACKUP_PATH = str(utils.data_dir / "PiFinder_backup.zip")
# The names of the device. Not in PiFinder_data: that folder is a guest Samba
# share, and a boot service reads these files as root (ADR 0055).
AP_NAME_FILE = Path("/var/lib/pifinder/ap/name")
HOSTNAME_FILE = Path("/var/lib/pifinder/host/name")
WIFI_COUNTRY_FILE = Path("/var/lib/pifinder/wifi-country")
# The NetworkManager profile of the PiFinder access point.
AP_CONNECTION_NAME = "PiFinder-AP"
# In the backup zip, each setting outside PiFinder_data is an entry of this
# folder.
BACKUP_SETTINGS_DIR = "pifinder-settings"
# The secrets of the WiFi, in the same folder. Only the web download has
# them, because a backup that the PiFinder starts goes to the guest share.
BACKUP_SECRET_KEYS = ("ap_passphrase", "wifi_networks")
# A setting entry that is larger is not restored.
SETTING_MAX_BYTES = 64 * 1024
# The backup zip holds the user files at their paths relative to this folder.
ROOT = Path("/")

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

    def get_local_name(self) -> str:
        """The name that other devices on the network can open, such as
        "pifinder.local"."""
        return f"{self.get_host_name()}.local"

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
    def add_wifi_network(
        self, ssid: Union[str, bytes], key_mgmt, psk=None, activate: bool = True
    ) -> None: ...

    @abstractmethod
    def get_wifi_secrets(self) -> List[Dict[str, str]]:
        """The saved client networks with their passwords, for the backup:
        "ssid_hex", "key_mgmt" ("WPA-PSK" or "NONE") and "psk"."""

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


def _setting_files() -> Dict[str, Path]:
    return {
        "ap_name": AP_NAME_FILE,
        "hostname": HOSTNAME_FILE,
        "wifi_country": WIFI_COUNTRY_FILE,
        "pack_selection": data_packs.SELECTION_FILE,
    }


# The SQM calibration of a camera type. A calibration report has more parts
# (sqm_calibration_report_<camera>_<time>.json) and is not a setting.
_SQM_CALIBRATION = re.compile(r"sqm_calibration_[a-z0-9]+\.json")
# The other files in PiFinder_data that the backup holds.
_DATA_FILES = ("config.json", "observations.db", "wifi_mode")


def _is_data_file(name: str) -> bool:
    return name in _DATA_FILES or _SQM_CALIBRATION.fullmatch(name) is not None


def user_files() -> List[Path]:
    """The files of PiFinder_data that the user made: settings, observations,
    observing lists, WiFi mode and SQM calibrations."""
    data = utils.data_dir
    files = [data / name for name in _DATA_FILES]
    files.extend(sorted(p for p in data.glob("sqm_*") if _is_data_file(p.name)))
    files.extend(sorted(data.glob("obslists/*")))
    return [path for path in files if path.is_file() and not path.is_symlink()]


def _write_atomic(path: Path, write: Callable[[BinaryIO], object]) -> None:
    """Writes a new file and then replaces `path` with it. A reader never sees
    half a file, and a link at `path` is replaced, not followed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as out:
            write(out)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _secrets(network: NetworkBase) -> Dict[str, str]:
    secrets = {"wifi_networks": json.dumps(network.get_wifi_secrets())}
    passphrase = network.get_ap_passphrase()
    if passphrase:
        secrets["ap_passphrase"] = passphrase + "\n"
    return secrets


def write_backup(out: BinaryIO, network: Optional[NetworkBase] = None) -> None:
    """
    Writes the backup zip to `out`.

    Holds:
        the user files (user_files), at their paths on the device
        the settings outside PiFinder_data that the user set: the AP name,
        the hostname, the WiFi country and the data pack selection
        with `network`: the AP passphrase and the saved WiFi networks with
        their passwords
    """
    secrets = _secrets(network) if network is not None else {}
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in user_files():
            zf.write(path, path.relative_to(ROOT))
        for key, path in _setting_files().items():
            try:
                text = path.read_text()
            except (OSError, UnicodeDecodeError):
                continue
            if text.strip():
                zf.writestr(f"{BACKUP_SETTINGS_DIR}/{key}", text)
        for key, text in secrets.items():
            zf.writestr(f"{BACKUP_SETTINGS_DIR}/{key}", text)


def backup_userdata() -> str:
    """Writes the backup zip to PiFinder_data, where the user can copy it
    from the Samba share. Returns its path. Every guest can read the share,
    so the zip has no secrets."""
    _write_atomic(Path(BACKUP_PATH), write_backup)
    return BACKUP_PATH


def _user_file(entry: str) -> Optional[Path]:
    """The device path of a user file in the backup zip. None for any other
    entry, so that a zip cannot write outside the user files."""
    data = utils.data_dir.relative_to(ROOT).as_posix()
    folder, _, name = entry.rpartition("/")
    if folder == data and _is_data_file(name):
        return ROOT / entry
    if folder == f"{data}/obslists" and name not in ("", ".", ".."):
        return ROOT / entry
    return None


def restore_userdata(backup: Union[str, BinaryIO]) -> Dict[str, str]:
    """
    Restore userdata from a zip backup, a path or an open file. OVERWRITES
    existing data!

    Writes only the user files. Returns the text of each setting in the zip.
    apply_settings applies them with the Network methods, which check them.
    """
    settings: Dict[str, str] = {}
    with zipfile.ZipFile(backup, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            folder, _, key = info.filename.rpartition("/")
            if folder == BACKUP_SETTINGS_DIR and (
                key in _setting_files() or key in BACKUP_SECRET_KEYS
            ):
                if info.file_size <= SETTING_MAX_BYTES:
                    settings[key] = zf.read(info).decode("utf-8", "replace")
                continue
            path = _user_file(info.filename)
            if path is None:
                logger.warning("SYS: restore skips %s", info.filename)
                continue
            _write_atomic(path, lambda out: out.write(zf.read(info)))
    return settings


def _first_line(text: str) -> str:
    lines = text.splitlines()
    return lines[0] if lines else ""


def _wifi_networks(text: str) -> List[Tuple[bytes, str, Optional[str]]]:
    """The saved networks of a backup that pass the IEEE 802.11 checks."""
    try:
        entries = json.loads(text)
    except ValueError:
        return []
    networks: List[Tuple[bytes, str, Optional[str]]] = []
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict) or not isinstance(entry.get("ssid_hex"), str):
            continue
        try:
            ssid = bytes.fromhex(entry["ssid_hex"])
        except ValueError:
            continue
        if not wifi_spec.is_valid_ssid(ssid) or wifi_spec.is_hidden_ssid(ssid):
            continue
        psk = entry.get("psk")
        if entry.get("key_mgmt") == "NONE":
            networks.append((ssid, "NONE", None))
        elif (
            entry.get("key_mgmt") == "WPA-PSK"
            and isinstance(psk, str)
            and (wifi_spec.is_valid_passphrase(psk) or wifi_spec.is_valid_psk(psk))
        ):
            networks.append((ssid, "WPA-PSK", psk))
    return networks


def apply_settings(network: NetworkBase, settings: Dict[str, str]) -> None:
    """Applies the settings of a backup. Each one goes through the same check
    as on the web interface. A setting that fails the check is skipped."""
    hostname = _first_line(settings.get("hostname", ""))
    if hostname:
        network.set_host_name(hostname)
    ap_name = _first_line(settings.get("ap_name", ""))
    if not is_valid_ap_name(ap_name):
        ap_name = ""
    passphrase: Optional[str] = _first_line(settings.get("ap_passphrase", ""))
    if not is_valid_ap_passphrase(passphrase or ""):
        passphrase = None
    if ap_name or passphrase is not None:
        network.set_access_point(
            ap_name or network.get_ap_name(), passphrase, reactivate=False
        )
    for ssid, key_mgmt, psk in _wifi_networks(settings.get("wifi_networks", "[]")):
        network.add_wifi_network(ssid, key_mgmt, psk, activate=False)
    country = _first_line(settings.get("wifi_country", "")).strip()
    if country in pytz.country_names:
        network.set_wifi_country(country)
    try:
        selection = json.loads(settings.get("pack_selection", "{}"))
    except ValueError:
        selection = {}
    if isinstance(selection, dict):
        packs = {k: v for k, v in selection.items() if isinstance(v, bool)}
        if packs:
            data_packs.request_selections(packs)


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
