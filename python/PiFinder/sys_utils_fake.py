import filecmp
import logging
import tempfile
import time
import zipfile
from pathlib import Path
from typing import BinaryIO, Dict, List, Optional, Union

from PiFinder import utils, wifi_scan
from PiFinder.sys_utils_base import (
    NetworkBase,
    BACKUP_SETTINGS_DIR,
    BACKUP_PATH,
    user_files,
)

logger = logging.getLogger("SysUtils.Fake")

# The backup holds the files at their paths on a PiFinder, so that a
# PiFinder can restore a backup that a development computer made.
DEVICE_DATA_DIR = "home/pifinder/PiFinder_data"


class Network(NetworkBase):
    """
    Fake network for testing/development.
    """

    def __init__(self):
        self._wifi_mode = "Client"
        self._wifi_networks: list = []

    def populate_wifi_networks(self) -> None:
        pass

    def delete_wifi_network(self, network_id) -> None:
        pass

    def add_wifi_network(
        self, ssid: Union[str, bytes], key_mgmt, psk=None, activate: bool = True
    ) -> None:
        pass

    def get_wifi_secrets(self) -> List[Dict[str, str]]:
        return []

    def get_last_scan(self) -> Optional[wifi_scan.Scan]:
        return wifi_scan.Scan(
            time=time.monotonic() - 120,
            networks=[
                wifi_scan.SeenNetwork(
                    ssid="Home",
                    ssid_hex=b"Home".hex(),
                    signal=78,
                    password=True,
                ),
                wifi_scan.SeenNetwork(
                    ssid="Neighbour 5G",
                    ssid_hex=b"Neighbour 5G".hex(),
                    signal=41,
                    password=True,
                ),
                wifi_scan.SeenNetwork(
                    ssid="Cafe Guest",
                    ssid_hex=b"Cafe Guest".hex(),
                    signal=22,
                    password=False,
                ),
            ],
        )

    def get_ap_name(self) -> str:
        return "UNKN"

    def get_ap_passphrase(self) -> Optional[str]:
        return "fake-pass-word-2345"

    def set_access_point(
        self,
        ap_name: str,
        passphrase: Optional[str] = None,
        reactivate: bool = True,
    ) -> bool:
        return True

    def get_wifi_country(self) -> str:
        return ""

    def set_wifi_country(self, country: str) -> bool:
        return True

    def get_connected_ssid(self) -> str:
        return "UNKN"

    def set_host_name(self, hostname: str) -> None:
        pass

    def _go_ap(self) -> None:
        logger.info("SYS: Fake switching to AP")

    def _go_client(self) -> None:
        logger.info("SYS: Fake switching to Client")


def write_backup(out: BinaryIO, network: Optional[NetworkBase] = None) -> None:
    """Writes the user files of the data dir to the backup zip in `out`. A
    development computer has no WiFi secrets for the backup."""
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in user_files():
            zf.write(path, f"{DEVICE_DATA_DIR}/{path.relative_to(utils.data_dir)}")


def backup_userdata() -> str:
    """Writes the backup zip to the data dir. Returns its path."""
    with open(BACKUP_PATH, "wb") as out:
        write_backup(out)
    return BACKUP_PATH


def restore_userdata(backup: Union[str, BinaryIO]) -> Dict[str, str]:
    """
    Compares the backup zip with the data dir and writes nothing, so that a
    test of the restore does not change the data of the development computer.

    Raises FileNotFoundError when the zip does not exist. Raises ValueError
    when the zip has no PiFinder data dir, or when a file in the zip is not
    in the data dir or has different content. Returns the settings in the
    zip.
    """
    if isinstance(backup, str) and not Path(backup).exists():
        raise FileNotFoundError(f"Backup file not found: {backup}")

    with tempfile.TemporaryDirectory() as temp_dir:
        with zipfile.ZipFile(backup, "r") as zf:
            zf.extractall(temp_dir)
        backup_dir = Path(temp_dir, DEVICE_DATA_DIR)
        if not backup_dir.is_dir():
            raise ValueError(
                "Invalid backup file: missing expected directory structure"
            )

        for backup_file in sorted(backup_dir.rglob("*")):
            if not backup_file.is_file():
                continue
            name = backup_file.relative_to(backup_dir)
            current_file = utils.data_dir / name
            if not current_file.is_file():
                raise ValueError(f"Backup has {name}, which is not in {utils.data_dir}")
            if not filecmp.cmp(backup_file, current_file, shallow=False):
                raise ValueError(f"Backup file {name} differs from current version")

        settings_dir = Path(temp_dir, BACKUP_SETTINGS_DIR)
        settings = {
            path.name: path.read_text()
            for path in sorted(settings_dir.glob("*"))
            if path.is_file()
        }

    logger.info("SYS: Restore check passed, the backup matches the current data")
    return settings


def apply_settings(network: NetworkBase, settings: Dict[str, str]) -> None:
    logger.info("SYS: Fake apply of the settings %s", sorted(settings))


def shutdown() -> None:
    logger.info("SYS: Initiating Shutdown")


def update_software(ref: str = "release", selection=None):
    logger.info("SYS: Running update (ref=%s)", ref)
    return True


def list_rollback_targets(include_default: bool = False) -> list:
    return []


def get_upgrade_progress() -> dict:
    return {
        "phase": "",
        "done": 0,
        "total": 0,
        "unit": "bytes",
        "percent": 0,
        "item": "",
    }


def restart_pifinder() -> None:
    logger.info("SYS: Restarting PiFinder")


def restart_system() -> None:
    logger.info("SYS: Initiating System Restart")


def go_wifi_ap():
    logger.info("SYS: Switching to AP")
    return True


def go_wifi_cli():
    logger.info("SYS: Switching to Client")
    return True


def get_wifi_mode() -> str:
    return "Client"


def verify_password(username, password):
    return True


def has_default_password_hint():
    return True


def get_known_password():
    return "solveit"


def sync_share_password(password):
    pass


def change_password(username, current_password, new_password):
    return False


def get_camera_type() -> list[str]:
    return ["imx462"]


def switch_cam_imx477() -> bool:
    logger.info("SYS: Switching cam to imx477")
    return True


def switch_cam_imx296() -> bool:
    logger.info("SYS: Switching cam to imx296")
    return True


def switch_cam_imx462() -> bool:
    logger.info("SYS: Switching cam to imx462")
    return True


def check_and_sync_gpsd_config(baud_rate: int) -> bool:
    logger.info("SYS: Checking GPSD config for baud rate %d (fake)", baud_rate)
    return False


def update_gpsd_config(baud_rate: int) -> None:
    logger.info("SYS: Updating GPSD config with baud rate %d (fake)", baud_rate)


def set_power_led(on: bool) -> None:
    """
    Turn the Raspberry Pi's red PWR LED on or off (no-op off-hardware).
    """
    logger.info("SYS: Power LED %s", "on" if on else "off")


def set_bluetooth_power(on: bool) -> None:
    """Leave the Bluetooth adapter of a development machine as it is."""
    logger.info("SYS: Bluetooth power %s", "on" if on else "off")
