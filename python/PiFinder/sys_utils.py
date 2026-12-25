import glob
import json
import re
import subprocess
import time
from typing import Dict, Any

import pam
import requests
import sh
from sh import wpa_cli, unzip, passwd

import socket
from PiFinder import utils
import logging

BACKUP_PATH = "/home/pifinder/PiFinder_data/PiFinder_backup.zip"

logger = logging.getLogger("SysUtils")

BLUETOOTHCTL_COMMAND = "bluetoothctl"
BLUETOOTH_DEVICE_RE = re.compile(
    r"(?:\[[^\]]+\]\s*)?Device\s+([0-9A-Fa-f:]{17})\s+(.+)"
)
BLUETOOTH_DEVICE_FIELD_RE = re.compile(
    r"(?:\[[^\]]+\]\s*)?Device\s+([0-9A-Fa-f:]{17})\s+([^:]+):\s+(.+)"
)
BLUETOOTH_MAC_RE = re.compile(r"^[0-9A-Fa-f:]{17}$")
ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


class Network:
    """
    Provides wifi network info
    """

    def __init__(self):
        self.wifi_txt = f"{utils.pifinder_dir}/wifi_status.txt"
        with open(self.wifi_txt, "r") as wifi_f:
            self._wifi_mode = wifi_f.read()

        self.populate_wifi_networks()

    def populate_wifi_networks(self) -> None:
        wpa_supplicant_path = "/etc/wpa_supplicant/wpa_supplicant.conf"
        self._wifi_networks = []
        try:
            with open(wpa_supplicant_path, "r") as wpa_conf:
                contents = wpa_conf.readlines()
        except IOError as e:
            logger.error(f"Error reading wpa_supplicant.conf: {e}")
            return

        self._wifi_networks = Network._parse_wpa_supplicant(contents)

    @staticmethod
    def _parse_wpa_supplicant(contents: list[str]) -> list:
        """
        Parses wpa_supplicant.conf to get current config
        """
        wifi_networks = []
        network_dict: Dict[str, Any] = {}
        network_id = 0
        in_network_block = False
        for line in contents:
            line = line.strip()
            if line.startswith("network={"):
                in_network_block = True
                network_dict = {
                    "id": network_id,
                    "ssid": None,
                    "psk": None,
                    "key_mgmt": None,
                }

            elif line == "}" and in_network_block:
                in_network_block = False
                wifi_networks.append(network_dict)
                network_id += 1

            elif in_network_block:
                match = re.match(r"(\w+)=(.+)", line)
                if match:
                    key, value = match.groups()
                    if key in network_dict:
                        network_dict[key] = value.strip('"')

        return wifi_networks

    def get_wifi_networks(self):
        return self._wifi_networks

    def delete_wifi_network(self, network_id):
        """
        Immediately deletes a wifi network
        """
        self._wifi_networks.pop(network_id)

        with open("/etc/wpa_supplicant/wpa_supplicant.conf", "r") as wpa_conf:
            wpa_contents = list(wpa_conf)

        with open("/etc/wpa_supplicant/wpa_supplicant.conf", "w") as wpa_conf:
            in_networks = False
            for line in wpa_contents:
                if not in_networks:
                    if line.startswith("network={"):
                        in_networks = True
                    else:
                        wpa_conf.write(line)

            for network in self._wifi_networks:
                ssid = network["ssid"]
                key_mgmt = network["key_mgmt"]
                psk = network["psk"]

                wpa_conf.write("\nnetwork={\n")
                wpa_conf.write(f'\tssid="{ssid}"\n')
                if key_mgmt == "WPA-PSK":
                    wpa_conf.write(f'\tpsk="{psk}"\n')
                wpa_conf.write(f"\tkey_mgmt={key_mgmt}\n")

                wpa_conf.write("}\n")

        self.populate_wifi_networks()

    def add_wifi_network(self, ssid, key_mgmt, psk=None):
        """
        Add a wifi network
        """
        with open("/etc/wpa_supplicant/wpa_supplicant.conf", "a") as wpa_conf:
            wpa_conf.write("\nnetwork={\n")
            wpa_conf.write(f'\tssid="{ssid}"\n')
            if key_mgmt == "WPA-PSK":
                wpa_conf.write(f'\tpsk="{psk}"\n')
            wpa_conf.write(f"\tkey_mgmt={key_mgmt}\n")

            wpa_conf.write("}\n")

        self.populate_wifi_networks()
        if self._wifi_mode == "Client":
            # Restart the supplicant
            wpa_cli("reconfigure")

    def get_ap_name(self):
        with open("/etc/hostapd/hostapd.conf", "r") as conf:
            for line in conf:
                if line.startswith("ssid="):
                    return line[5:-1]
        return "UNKN"

    def set_ap_name(self, ap_name):
        if ap_name == self.get_ap_name():
            return
        with open("/tmp/hostapd.conf", "w") as new_conf:
            with open("/etc/hostapd/hostapd.conf", "r") as conf:
                for line in conf:
                    if line.startswith("ssid="):
                        line = f"ssid={ap_name}\n"
                    new_conf.write(line)
        sh.sudo("cp", "/tmp/hostapd.conf", "/etc/hostapd/hostapd.conf")

    def get_host_name(self):
        return socket.gethostname()

    def get_connected_ssid(self) -> str:
        """
        Returns the SSID of the connected wifi network or
        None if not connected or in AP mode
        """
        if self.wifi_mode() == "AP":
            return ""
        # get output from iwgetid
        try:
            iwgetid = sh.Command("iwgetid")
            _t = iwgetid(_ok_code=(0, 255)).strip()
            return _t.split(":")[-1].strip('"')
        except sh.CommandNotFound:
            return "ssid_not_found"

    def set_host_name(self, hostname) -> None:
        if hostname == self.get_host_name():
            return
        _result = sh.sudo("hostnamectl", "set-hostname", hostname)
        self._update_etc_hosts(hostname)

    @staticmethod
    def _rewrite_hosts(contents: str, new_hostname: str) -> str:
        """
        Rewrite the Debian-convention ``127.0.1.1`` line in /etc/hosts to point
        at ``new_hostname``. Preserves indentation, the IP, and any trailing
        aliases/comments. If no ``127.0.1.1`` line exists, appends one so that
        ``sudo`` can still resolve the host.
        """
        lines = contents.splitlines(keepends=True)
        pattern = re.compile(r"^(\s*127\.0\.1\.1\s+)\S+(.*)$")
        replaced = False
        for i, line in enumerate(lines):
            match = pattern.match(line)
            if match:
                eol = "\n" if line.endswith("\n") else ""
                lines[i] = f"{match.group(1)}{new_hostname}{match.group(2)}{eol}"
                replaced = True
                break
        if not replaced:
            if lines and not lines[-1].endswith("\n"):
                lines[-1] += "\n"
            lines.append(f"127.0.1.1\t{new_hostname}\n")
        return "".join(lines)

    def _update_etc_hosts(self, new_hostname: str) -> None:
        try:
            with open("/etc/hosts", "r") as hosts_f:
                contents = hosts_f.read()
        except IOError as e:
            logger.error(f"Error reading /etc/hosts: {e}")
            return
        new_contents = Network._rewrite_hosts(contents, new_hostname)
        with open("/tmp/hosts", "w") as new_hosts:
            new_hosts.write(new_contents)
        sh.sudo("cp", "/tmp/hosts", "/etc/hosts")

    def wifi_mode(self):
        return self._wifi_mode

    def set_wifi_mode(self, mode):
        if mode == self._wifi_mode:
            return
        if mode == "AP":
            go_wifi_ap()

        if mode == "Client":
            go_wifi_cli()

    def local_ip(self):
        if self._wifi_mode == "AP":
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


def go_wifi_ap():
    logger.info("SYS: Switching to AP")
    sh.sudo("/home/pifinder/PiFinder/switch-ap.sh")
    return True


def go_wifi_cli():
    logger.info("SYS: Switching to Client")
    sh.sudo("/home/pifinder/PiFinder/switch-cli.sh")
    return True


def _clean_bluetoothctl_output(output: str) -> str:
    output = ANSI_ESCAPE_RE.sub("", output)
    return output.replace("\r", "\n")


def _bluetoothctl(commands: list[str], timeout: int = 20) -> str:
    script = "\n".join(commands + ["quit"]) + "\n"
    result = subprocess.run(
        [BLUETOOTHCTL_COMMAND],
        input=script,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    return _clean_bluetoothctl_output(result.stdout + result.stderr)


def _parse_bluetooth_bool(value: str) -> bool:
    return value.strip().lower() == "yes"


def _new_bluetooth_device(address: str, name: str = "") -> dict[str, Any]:
    return {
        "address": address,
        "name": name,
        "paired": False,
        "trusted": False,
        "connected": False,
        "blocked": False,
        "icon": "",
    }


def _has_bluetooth_name(device: dict[str, Any]) -> bool:
    name = str(device.get("name", "")).strip()
    return bool(name) and not BLUETOOTH_MAC_RE.match(name)


def _merge_bluetooth_device_name(device: dict[str, Any], name: str) -> None:
    name = name.strip()
    if not name or BLUETOOTH_MAC_RE.match(name):
        return
    if not _has_bluetooth_name(device):
        device["name"] = name


def _parse_bluetooth_devices(output: str) -> dict[str, dict[str, Any]]:
    devices: dict[str, dict[str, Any]] = {}
    for line in _clean_bluetoothctl_output(output).splitlines():
        field_match = BLUETOOTH_DEVICE_FIELD_RE.search(line)
        if field_match:
            address = field_match.group(1).upper()
            field = field_match.group(2).strip().lower()
            value = field_match.group(3).strip()
            device = devices.setdefault(address, _new_bluetooth_device(address))
            if field in ["name", "alias"]:
                _merge_bluetooth_device_name(device, value)
                continue
            elif field in ["paired", "trusted", "connected", "blocked"]:
                device[field] = _parse_bluetooth_bool(value)
                continue
            elif field == "icon":
                device["icon"] = value
                continue
            elif field in ["rssi", "txpower", "uuids", "servicesresolved"]:
                continue

        match = BLUETOOTH_DEVICE_RE.search(line)
        if not match:
            continue
        address = match.group(1).upper()
        name = match.group(2).strip()
        device = devices.setdefault(address, _new_bluetooth_device(address))
        _merge_bluetooth_device_name(device, name)
    return devices


def _parse_bluetooth_info(output: str) -> dict[str, Any]:
    info: dict[str, Any] = {}
    for raw_line in _clean_bluetoothctl_output(output).splitlines():
        line = raw_line.strip()
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        value = value.strip()
        if key in ["Name", "Alias", "Icon"]:
            info[key.lower()] = value
        elif key in ["Paired", "Trusted", "Connected", "Blocked"]:
            info[key.lower()] = _parse_bluetooth_bool(value)
    return info


def is_bluetooth_keyboard(device: dict[str, Any]) -> bool:
    """
    Best-effort keyboard detection for reconnect filtering.
    """
    name = str(device.get("name", "")).lower()
    icon = str(device.get("icon", "")).lower()
    return "keyboard" in name or "keys" in name or icon == "input-keyboard"


def list_bluetooth_devices(scan_output: str = "") -> list[dict[str, Any]]:
    """
    Return cached Bluetooth devices with paired/trusted/connected status.
    """
    logger.info("SYS: Listing Bluetooth devices")
    devices = _parse_bluetooth_devices(scan_output)
    output = _bluetoothctl(["power on", "devices", "devices Paired"], timeout=12)
    for address, scanned_device in _parse_bluetooth_devices(output).items():
        device = devices.setdefault(address, _new_bluetooth_device(address))
        _merge_bluetooth_device_name(device, str(scanned_device.get("name", "")))

    for address, device in devices.items():
        info = _parse_bluetooth_info(_bluetoothctl([f"info {address}"], timeout=8))
        for key, value in info.items():
            if key in ["name", "alias"]:
                _merge_bluetooth_device_name(device, str(value))
            else:
                device[key] = value
        device["address"] = address
        device["name"] = device.get("name") or device.get("alias") or address

    return sorted(
        devices.values(),
        key=lambda item: (
            not bool(item.get("connected")),
            not bool(item.get("paired")),
            str(item.get("name", "")).lower(),
        ),
    )


def scan_bluetooth_devices(scan_seconds: int = 12) -> list[dict[str, Any]]:
    """
    Scan for nearby Bluetooth devices and return the refreshed cached device list.
    """
    logger.info("SYS: Scanning for Bluetooth devices for %s seconds", scan_seconds)
    process = subprocess.Popen(
        [BLUETOOTHCTL_COMMAND],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert process.stdin is not None
    scan_output = ""
    try:
        for command in [
            "power on",
            "agent KeyboardDisplay",
            "default-agent",
            "pairable on",
            "scan on",
        ]:
            process.stdin.write(command + "\n")
            process.stdin.flush()

        time.sleep(scan_seconds)

        for command in ["scan off", "devices", "devices Paired", "quit"]:
            process.stdin.write(command + "\n")
            process.stdin.flush()
        scan_output, _ = process.communicate(timeout=8)
    except subprocess.TimeoutExpired:
        process.kill()
        scan_output, _ = process.communicate()
    finally:
        if process.poll() is None:
            process.terminate()

    return list_bluetooth_devices(scan_output)


def connect_bluetooth_device(address: str, timeout: int = 25) -> str:
    logger.info("SYS: Connecting Bluetooth device %s", address)
    return _bluetoothctl(
        [
            "power on",
            "agent KeyboardDisplay",
            "default-agent",
            f"trust {address}",
            f"connect {address}",
        ],
        timeout=timeout,
    )


def disconnect_bluetooth_device(address: str) -> str:
    logger.info("SYS: Disconnecting Bluetooth device %s", address)
    return _bluetoothctl([f"disconnect {address}"], timeout=15)


def remove_bluetooth_device(address: str) -> str:
    logger.info("SYS: Removing Bluetooth device %s", address)
    return _bluetoothctl([f"remove {address}"], timeout=15)


def reconnect_bluetooth_keyboards(connect_timeout: int = 25) -> int:
    """
    Connect paired keyboard-like devices. If none are identifiable as keyboards,
    try all paired devices so generic HID names still work.
    """
    devices = [
        d for d in list_bluetooth_devices() if d.get("paired") or d.get("trusted")
    ]
    targets = [d for d in devices if is_bluetooth_keyboard(d)] or devices
    count = 0
    for device in targets:
        if device.get("connected"):
            continue
        connect_bluetooth_device(str(device["address"]), timeout=connect_timeout)
        count += 1
    return count


def auto_reconnect_bluetooth_keyboards(
    attempts: int = 12,
    delay_seconds: int = 5,
    connect_timeout: int = 10,
) -> int:
    """
    Retry Bluetooth keyboard reconnection in the background during startup.

    Bluetooth controllers and HID devices can appear a few seconds after the
    PiFinder service starts, especially after a reboot. This helper is designed
    for a daemon thread: it logs failures and keeps retrying without raising.
    """
    total_attempted = 0
    for attempt in range(1, attempts + 1):
        try:
            logger.info(
                "SYS: Bluetooth keyboard reconnect attempt %s/%s",
                attempt,
                attempts,
            )
            total_attempted += reconnect_bluetooth_keyboards(connect_timeout)
            devices = [
                d
                for d in list_bluetooth_devices()
                if d.get("paired") or d.get("trusted")
            ]
            targets = [d for d in devices if is_bluetooth_keyboard(d)] or devices
            if targets and any(d.get("connected") for d in targets):
                logger.info("SYS: Bluetooth keyboard reconnect complete")
                return total_attempted
        except Exception as e:
            logger.warning("SYS: Bluetooth keyboard reconnect failed: %s", e)

        if attempt < attempts:
            time.sleep(delay_seconds)

    logger.info(
        "SYS: Bluetooth keyboard reconnect finished after %s attempts",
        attempts,
    )
    return total_attempted


def remove_backup():
    """
    Removes backup file
    """
    sh.sudo("rm", BACKUP_PATH, _ok_code=(0, 1))


def backup_userdata():
    """
    Back up userdata to a single zip file for later
    restore.  Returns the path to the zip file.

    Backs up:
        config.json
        observations.db
        obslist/*
    """

    remove_backup()

    _zip = sh.Command("zip")
    _zip(
        BACKUP_PATH,
        "/home/pifinder/PiFinder_data/config.json",
        "/home/pifinder/PiFinder_data/observations.db",
        glob.glob("/home/pifinder/PiFinder_data/obslists/*"),
    )

    return BACKUP_PATH


def restore_userdata(zip_path):
    """
    Compliment to backup_userdata
    restores userdata
    OVERWRITES existing data!
    """
    unzip("-d", "/", "-o", zip_path)


def restart_pifinder() -> None:
    """
    Uses systemctl to restart the PiFinder
    service
    """
    logger.info("SYS: Restarting PiFinder")
    sh.sudo("systemctl", "restart", "pifinder")


def restart_system() -> None:
    """
    Restarts the system
    """
    logger.info("SYS: Initiating System Restart")
    sh.sudo("shutdown", "-r", "now")


def shutdown() -> None:
    """
    shuts down the system
    """
    logger.info("SYS: Initiating Shutdown")
    sh.sudo("shutdown", "now")


def update_software():
    """
    Uses systemctl to git pull and then restart
    service
    """
    logger.info("SYS: Running update")
    try:
        sh.bash("/home/pifinder/PiFinder/pifinder_update.sh")
    except sh.ErrorReturnCode as e:
        logger.error(
            "SYS: Software update failed: %s%s",
            e.stdout.decode(errors="replace"),
            e.stderr.decode(errors="replace"),
        )
        return False
    return True


def verify_password(username, password):
    """
    Checks the provided password against the provided user
    password
    """
    p = pam.pam()

    return p.authenticate(username, password)


def change_password(username, current_password, new_password):
    """
    Changes the PiFinder User password
    """
    result = passwd(
        username,
        _in=f"{current_password}\n{new_password}\n{new_password}\n",
        _ok_code=(0, 10),
    )

    if result.exit_code == 0:
        return True
    else:
        return False


def switch_cam_imx477() -> None:
    logger.info("SYS: Switching cam to imx477")
    sh.sudo("python", "-m", "PiFinder.switch_camera", "imx477")


def switch_cam_imx296() -> None:
    logger.info("SYS: Switching cam to imx296")
    sh.sudo("python", "-m", "PiFinder.switch_camera", "imx296")


def switch_cam_imx462() -> None:
    logger.info("SYS: Switching cam to imx462")
    sh.sudo("python", "-m", "PiFinder.switch_camera", "imx462")


def check_and_sync_gpsd_config(baud_rate: int) -> bool:
    """
    Checks if GPSD configuration matches the desired baud rate,
    and updates it only if necessary.

    Args:
        baud_rate: The desired baud rate (9600 or 115200)

    Returns:
        True if configuration was updated, False if already correct
    """
    logger.info(f"SYS: Checking GPSD config for baud rate {baud_rate}")

    try:
        # Read current config
        with open("/etc/default/gpsd", "r") as f:
            content = f.read()

        # Determine expected GPSD_OPTIONS
        if baud_rate == 115200:
            # NOTE: the space before -s in the next line is really needed
            expected_options = 'GPSD_OPTIONS=" -s 115200"'
        else:
            expected_options = 'GPSD_OPTIONS=""'

        # Check if update is needed
        current_match = re.search(r"^GPSD_OPTIONS=.*$", content, re.MULTILINE)
        if current_match:
            current_options = current_match.group(0)
            if current_options == expected_options:
                logger.info("SYS: GPSD config already correct, no update needed")
                return False

        # Update is needed
        logger.info(f"SYS: GPSD config mismatch, updating to {expected_options}")
        update_gpsd_config(baud_rate)
        return True

    except Exception as e:
        logger.error(f"SYS: Error checking/syncing GPSD config: {e}")
        return False


def update_gpsd_config(baud_rate: int) -> None:
    """
    Updates the GPSD configuration file with the specified baud rate
    and restarts the GPSD service.

    Args:
        baud_rate: The baud rate to configure (9600 or 115200)
    """
    logger.info(f"SYS: Updating GPSD config with baud rate {baud_rate}")

    try:
        # Read the current config
        with open("/etc/default/gpsd", "r") as f:
            lines = f.readlines()

        # Update GPSD_OPTIONS line
        updated_lines = []
        for line in lines:
            if line.startswith("GPSD_OPTIONS="):
                if baud_rate == 115200:
                    # NOTE: the space before -s in the next line is really needed
                    updated_lines.append('GPSD_OPTIONS=" -s 115200"\n')
                else:
                    updated_lines.append('GPSD_OPTIONS=""\n')
            else:
                updated_lines.append(line)

        # Write the updated config to a temporary file
        with open("/tmp/gpsd.conf", "w") as f:
            f.writelines(updated_lines)

        # Copy the temp file to the actual location with sudo
        sh.sudo("cp", "/tmp/gpsd.conf", "/etc/default/gpsd")

        # Restart GPSD service
        sh.sudo("systemctl", "restart", "gpsd")

        logger.info("SYS: GPSD configuration updated and service restarted")

    except Exception as e:
        logger.error(f"SYS: Error updating GPSD config: {e}")
        raise


# Raspberry Pi red power LED.  It is a plain gpio-led (on/off only, not
# dimmable), so the brightness file is effectively a boolean.
PWR_LED_PATH = "/sys/class/leds/PWR"


def set_power_led(on: bool) -> None:
    """
    Turn the Raspberry Pi's red PWR LED on or off.

    The LED is not dimmable, so this is strictly on/off.  We set the kernel
    trigger to "none" first, otherwise the firmware's "default-on" trigger
    keeps re-asserting the LED, then write the brightness directly.  Uses
    passwordless sudo, like the other privileged helpers in this module.
    """
    value = "1" if on else "0"
    sh.sudo(
        "sh",
        "-c",
        f"echo none > {PWR_LED_PATH}/trigger; "
        f"echo {value} > {PWR_LED_PATH}/brightness",
    )
    logger.info("SYS: Power LED %s", "on" if on else "off")


# ---------------------------------------------------------------------------
# NixOS migration
# ---------------------------------------------------------------------------

MIGRATION_PROGRESS_FILE = "/tmp/nixos_migration_progress"
MIGRATION_SCRIPT = "/home/pifinder/PiFinder/python/scripts/nixos_migration.sh"

_SHA256_RE = re.compile(r"[0-9a-fA-F]{64}")

# The migration script that this process started, or None.
_migration_process = None


def _fetch_migration_sha256(version_info: dict) -> str:
    """Fetch SHA256 from sidecar URL, falling back to hardcoded value.

    Returns "" when no source gives 64 hex digits. An error page or an
    empty file is not a checksum.
    """
    sha256_url = version_info.get("migration_sha256_url") or ""
    if sha256_url:
        try:
            resp = requests.get(sha256_url, timeout=15)
            if resp.status_code == 200:
                words = resp.text.split()
                if words and _SHA256_RE.fullmatch(words[0]):
                    sha256 = words[0].lower()
                    logger.info(f"SYS: Fetched migration SHA256: {sha256[:16]}...")
                    return sha256
                logger.warning("SYS: SHA256 file does not hold a checksum")
            else:
                logger.warning(f"SYS: SHA256 fetch returned {resp.status_code}")
        except requests.exceptions.RequestException as e:
            logger.warning(f"SYS: Failed to fetch SHA256: {e}")

    sha256 = str(version_info.get("migration_sha256") or "").strip()
    if _SHA256_RE.fullmatch(sha256):
        logger.info("SYS: Using hardcoded migration SHA256")
        return sha256.lower()
    return ""


def migration_running() -> bool:
    """True while the migration script that this process started runs."""
    process = _migration_process
    if process is None:
        return False
    try:
        return bool(process.is_alive())
    except Exception:
        return False


def _write_migration_progress(percent: int, status: str) -> None:
    try:
        with open(MIGRATION_PROGRESS_FILE, "w") as f:
            json.dump({"percent": percent, "status": status}, f)
    except OSError as e:
        logger.error(f"SYS: Cannot write the migration progress: {e}")


def start_nixos_migration(version_info: dict) -> None:
    """
    Start the NixOS migration process in the background.

    Raises ValueError if migration_url or a migration SHA256 cannot be
    obtained — an in-place OS replacement must not run without checksum
    verification.

    Does nothing while a run that this process started is active: the
    progress file then shows that run.
    """
    global _migration_process
    if migration_running():
        logger.warning("SYS: A migration run is active; no second run")
        return
    url = version_info.get("migration_url") or ""
    if not url:
        raise ValueError("Missing migration_url")
    sha256 = _fetch_migration_sha256(version_info)
    if not sha256:
        raise ValueError(
            "No migration SHA256 available (neither migration_sha256_url nor "
            "migration_sha256 produced a value); refusing to migrate without "
            "checksum verification"
        )
    display_class = str(version_info.get("display_class", ""))
    display_resolution_value = version_info.get("display_resolution", "")
    if isinstance(display_resolution_value, (list, tuple)):
        display_resolution = "x".join(str(part) for part in display_resolution_value)
    else:
        display_resolution = str(display_resolution_value)

    logger.info(f"SYS: Starting NixOS migration to {version_info.get('version', '?')}")

    _write_migration_progress(-1, "Starting...")

    def _log_output(line):
        logger.info(f"SYS: migration: {line.strip()}")

    def _log_error(line):
        logger.error(f"SYS: migration: {line.strip()}")

    def _on_done(cmd, success, exit_code):
        if success:
            return
        logger.error(f"SYS: Migration script failed with exit code {exit_code}")
        # The script reports its own failures. A script that was killed
        # cannot, and the screen would show its last step for ever.
        status = str(get_migration_progress().get("status", ""))
        if not status.startswith("FAILED"):
            _write_migration_progress(-1, f"FAILED (exit {exit_code})")

    try:
        _migration_process = sh.bash(
            MIGRATION_SCRIPT,
            url,
            sha256,
            MIGRATION_PROGRESS_FILE,
            display_class,
            display_resolution,
            _bg=True,
            _bg_exc=False,
            _out=_log_output,
            _err=_log_error,
            _done=_on_done,
        )
    except Exception as e:
        logger.error(f"SYS: Migration failed to start: {e}")
        raise


def get_migration_progress() -> Dict[str, Any]:
    """
    Read current migration progress from the progress file.
    """
    try:
        with open(MIGRATION_PROGRESS_FILE, "r") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}
