"""
NixOS system utilities for PiFinder.

Uses:
- NetworkManager GLib bindings (gi.repository.NM) for WiFi management
- python-pam for password verification
- D-Bus for hostname/reboot/shutdown
- stdlib zipfile for backup/restore
- NixOS specialisations for camera switching
- systemd service for software updates
"""

import os
import re
import json
import subprocess
import tempfile
import logging

from PiFinder import generations, timez, wifi_spec
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple, Union

import dbus
import pam
import gi

gi.require_version("NM", "1.0")
from gi.repository import GLib, NM  # noqa: E402

from PiFinder.sys_utils_base import (  # noqa: E402
    AP_CONNECTION_NAME,
    NetworkBase,
    is_valid_ap_name,
    is_valid_ap_passphrase,
    AP_NAME_FILE,
    BACKUP_PATH,  # noqa: F401
    HOSTNAME_FILE,
    WIFI_COUNTRY_FILE,
    backup_userdata,  # noqa: F401
    write_backup,  # noqa: F401
    restore_userdata,  # noqa: F401
    apply_settings,  # noqa: F401
    restart_pifinder,  # noqa: F401
    check_and_sync_gpsd_config,  # noqa: F401
    update_gpsd_config,  # noqa: F401
)

# Not in PiFinder_data: that folder is an SMB share.
AP_PASSPHRASE_FILE = Path("/var/lib/pifinder/ap/passphrase")
# The password of this device (nixos/first-password.nix). No file: the device
# has the old default password. An empty file: the user set a password.
PASSWORD_FILE = Path("/var/lib/pifinder/login/password")
DEFAULT_PASSWORD = "solveit"

# Upper limit of main-context iterations for one cache refresh.
NM_REFRESH_MAX_ITERATIONS = 100

# Seconds to wait for the SMB share password. The web login waits for it.
SHARE_PASSWORD_TIMEOUT = 10

# Seconds to wait for the answer of avahi. The UI waits for it.
AVAHI_TIMEOUT = 0.5

logger = logging.getLogger("SysUtils.NixOS")


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    """Run a command, logging failures."""
    result = subprocess.run(cmd, capture_output=True, text=True, **kwargs)
    if result.returncode != 0:
        logger.error(
            "Command %s failed (rc=%d): %s",
            cmd,
            result.returncode,
            result.stderr.strip(),
        )
    return result


def _nm_client() -> NM.Client:
    """Create a NetworkManager client (synchronous)."""
    return NM.Client.new(None)


def _nm_refresh(client: NM.Client) -> None:
    """Apply the pending NetworkManager D-Bus signals to the client cache.

    NM.Client changes its cached devices and connections only when its GLib
    main context runs. The UI process and the web server do not run a main
    loop, so this function runs the pending events without blocking. When no
    event is pending, the cost is one non-blocking iteration.
    """
    context = client.get_main_context()
    for _ in range(NM_REFRESH_MAX_ITERATIONS):
        if not context.iteration(False):
            break


def _nm_run_async(async_fn, *args):
    """
    Run an async NM operation synchronously by spinning a local GLib MainLoop.
    """
    loop = GLib.MainLoop.new(None, False)
    state = {"result": None, "error": None}

    def callback(source, async_result, _user_data):
        try:
            method_name = async_fn.__name__.replace("_async", "_finish")
            finish_fn = getattr(source, method_name)
            state["result"] = finish_fn(async_result)
        except Exception as e:
            state["error"] = e
        finally:
            loop.quit()

    async_fn(*args, callback, None)
    loop.run()

    if state["error"]:
        raise state["error"]
    return state["result"]


def _ap_security(passphrase: str) -> NM.SettingWirelessSecurity:
    """WPA2 security for the AP, the same as pifinder-ap-profile sets at boot."""
    s_wsec = NM.SettingWirelessSecurity.new()
    s_wsec.set_property(NM.SETTING_WIRELESS_SECURITY_KEY_MGMT, "wpa-psk")
    s_wsec.add_proto("rsn")
    s_wsec.add_pairwise("ccmp")
    s_wsec.add_group("ccmp")
    s_wsec.set_property(
        NM.SETTING_WIRELESS_SECURITY_PMF, int(NM.SettingWirelessSecurityPmf.DISABLE)
    )
    s_wsec.set_property(NM.SETTING_WIRELESS_SECURITY_PSK, passphrase)
    return s_wsec


def _write_secret(path: Path, text: str) -> None:
    """Replace a file with one that only its owner can read."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except OSError:
        Path(tmp).unlink(missing_ok=True)
        raise


def _read_or_none(path: Path) -> Optional[str]:
    """The text of a file, or None if it does not exist."""
    try:
        return path.read_text()
    except FileNotFoundError:
        return None


def _write_file(path: Path, text: str, secret: bool) -> None:
    if secret:
        _write_secret(path, text)
    else:
        path.write_text(text)


def _restore_files(old: List[Tuple[Path, Optional[str], bool]]) -> None:
    """Gives files their old text again. None: the file did not exist."""
    for path, text, secret in old:
        try:
            if text is None:
                path.unlink(missing_ok=True)
            else:
                _write_file(path, text, secret)
        except OSError as e:
            logger.error("Failed to restore %s: %s", path, e)


def _get_system_bus() -> dbus.SystemBus:
    return dbus.SystemBus()


# ---------------------------------------------------------------------------
# Network class — WiFi management via NM GLib bindings
# ---------------------------------------------------------------------------


class Network(NetworkBase):
    """
    Provides wifi network info via NetworkManager GLib bindings (libnm).
    """

    def __init__(self):
        self._client = _nm_client()
        self._wifi_networks: list[dict] = []
        self._wifi_mode = self._detect_wifi_mode()
        self.populate_wifi_networks()

    def _refresh(self) -> None:
        """Bring the NetworkManager cache up to date before a read."""
        _nm_refresh(self._client)

    def _detect_wifi_mode(self) -> str:
        """Detect whether we're in AP or Client mode."""
        self._refresh()
        for ac in self._client.get_active_connections():
            if ac.get_id() == AP_CONNECTION_NAME:
                return "AP"
        return "Client"

    def _wifi_profiles(self) -> Iterator[Tuple[NM.RemoteConnection, bytes]]:
        """The saved WiFi client profiles with their SSIDs. Not the AP."""
        self._refresh()
        for conn in self._client.get_connections():
            s_wifi = conn.get_setting_wireless()
            if s_wifi is None or conn.get_id() == AP_CONNECTION_NAME:
                continue
            ssid_bytes = s_wifi.get_ssid()
            yield conn, ssid_bytes.get_data() if ssid_bytes else b""

    def populate_wifi_networks(self) -> None:
        """Get saved WiFi connections from NetworkManager."""
        self._wifi_networks = []
        network_id = 0
        for conn, ssid in self._wifi_profiles():
            self._wifi_networks.append(
                {
                    "id": network_id,
                    "uuid": conn.get_uuid(),
                    "ssid": wifi_spec.ssid_text(ssid),
                    "ssid_hex": ssid.hex(),
                    "psk": None,
                    "key_mgmt": "WPA-PSK",
                }
            )
            network_id += 1

    def get_wifi_secrets(self) -> List[Dict[str, str]]:
        """The saved client networks with their passwords. A network with a
        security that is not WPA-PSK, or whose password NetworkManager does
        not give, is not in the list."""
        section = NM.SETTING_WIRELESS_SECURITY_SETTING_NAME
        secrets = []
        for conn, ssid in self._wifi_profiles():
            if not wifi_spec.is_valid_ssid(ssid) or wifi_spec.is_hidden_ssid(ssid):
                continue
            s_wsec = conn.get_setting_wireless_security()
            if s_wsec is None:
                secrets.append({"ssid_hex": ssid.hex(), "key_mgmt": "NONE", "psk": ""})
                continue
            if s_wsec.get_key_mgmt() != "wpa-psk":
                continue
            try:
                result = _nm_run_async(conn.get_secrets_async, section, None)
                psk = result.unpack()[section]["psk"]
            except Exception as e:
                logger.error("Failed to read the password of a network: %s", e)
                continue
            secrets.append({"ssid_hex": ssid.hex(), "key_mgmt": "WPA-PSK", "psk": psk})
        return secrets

    def get_wifi_networks(self):
        """Return the saved networks, re-queried live from NetworkManager.

        The list is not cached: changes made outside this process (the AP/CLI
        switch, another tool, a repair) are reflected on the next read.
        """
        self.populate_wifi_networks()
        return self._wifi_networks

    def wifi_mode(self) -> str:
        """Report the actual current mode from NetworkManager.

        The net_policy AP fallback or another process can change the radio
        after init. This method refreshes the NetworkManager cache and reads
        the active connections each time.
        """
        self._wifi_mode = self._detect_wifi_mode()
        return self._wifi_mode

    def is_wired_connected(self) -> bool:
        """True if an ethernet device has an active connection."""
        try:
            self._refresh()
            for dev in self._client.get_devices():
                if (
                    dev.get_device_type() == NM.DeviceType.ETHERNET
                    and dev.get_active_connection() is not None
                ):
                    return True
        except Exception:
            return False
        return False

    def delete_wifi_network(self, network_id):
        """Delete a saved WiFi connection by its NetworkManager UUID.

        Matching on the UUID (not the connection id or SSID) is what makes this
        robust: a connection's id need not equal its SSID, and corrupt entries
        store unrelated text in the SSID field, so an id/SSID match silently
        fails to delete them.
        """
        if network_id < 0 or network_id >= len(self._wifi_networks):
            logger.error("Invalid network_id: %d", network_id)
            return
        entry = self._wifi_networks[network_id]
        conn = self._client.get_connection_by_uuid(entry["uuid"])
        if conn is None:
            logger.error("Connection uuid %s not found", entry["uuid"])
        else:
            try:
                _nm_run_async(conn.delete_async, None)
            except Exception as e:
                logger.error("Failed to delete connection '%s': %s", entry["ssid"], e)
        self.populate_wifi_networks()

    def add_wifi_network(
        self, ssid: Union[str, bytes], key_mgmt, psk=None, activate: bool = True
    ):
        """Add a WiFi network, and connect to it if `activate`. A str SSID is
        saved as UTF-8."""
        ssid_bytes = ssid if isinstance(ssid, bytes) else ssid.encode("utf-8")
        ssid = wifi_spec.ssid_text(ssid_bytes)
        profile = NM.SimpleConnection.new()

        s_con = NM.SettingConnection.new()
        s_con.set_property(NM.SETTING_CONNECTION_ID, ssid)
        s_con.set_property(NM.SETTING_CONNECTION_TYPE, "802-11-wireless")
        s_con.set_property(NM.SETTING_CONNECTION_AUTOCONNECT, True)
        profile.add_setting(s_con)

        s_wifi = NM.SettingWireless.new()
        s_wifi.set_property(
            NM.SETTING_WIRELESS_SSID,
            GLib.Bytes.new(ssid_bytes),
        )
        s_wifi.set_property(NM.SETTING_WIRELESS_MODE, "infrastructure")
        profile.add_setting(s_wifi)

        if key_mgmt == "WPA-PSK" and psk:
            s_wsec = NM.SettingWirelessSecurity.new()
            s_wsec.set_property(NM.SETTING_WIRELESS_SECURITY_KEY_MGMT, "wpa-psk")
            s_wsec.set_property(NM.SETTING_WIRELESS_SECURITY_PSK, psk)
            profile.add_setting(s_wsec)

        s_ip4 = NM.SettingIP4Config.new()
        s_ip4.set_property(NM.SETTING_IP_CONFIG_METHOD, "auto")
        profile.add_setting(s_ip4)

        # Persist the connection first. Saving must not depend on being able to
        # activate it right now: wlan0 is often unavailable at add time (in AP
        # mode, or out of range of the new network), and add_and_activate would
        # then fail and save nothing.
        try:
            conn = _nm_run_async(self._client.add_connection_async, profile, True, None)
        except Exception as e:
            logger.error("Failed to add WiFi network '%s': %s", ssid, e)
            self.populate_wifi_networks()
            return

        # A network that is saved again replaces its old profile, for example
        # to correct the password. The new profile is saved first, so a
        # failure keeps the old one.
        for old, old_ssid in self._wifi_profiles():
            if old_ssid == ssid_bytes and old.get_uuid() != conn.get_uuid():
                try:
                    _nm_run_async(old.delete_async, None)
                except Exception as e:
                    logger.error(
                        "Failed to delete the old profile of '%s': %s", ssid, e
                    )

        # In AP mode, only save the profile. Activation on wlan0 stops the AP,
        # and a user on the AP loses the connection. NetworkManager uses the
        # saved profile when the unit goes to Client mode.
        if self.wifi_mode() != "Client":
            logger.info("Saved '%s'. AP mode is active, so it is not activated.", ssid)
            self.populate_wifi_networks()
            return
        if not activate:
            self.populate_wifi_networks()
            return

        # Best effort: bring it up now if the radio is available.
        device = self._client.get_device_by_iface("wlan0")
        if device is not None:
            try:
                _nm_run_async(
                    self._client.activate_connection_async, conn, device, None, None
                )
            except Exception as e:
                logger.warning("Saved '%s' but could not activate it now: %s", ssid, e)

        self.populate_wifi_networks()

    def _ap_connection(self):
        """The PiFinder-AP profile, or None when NetworkManager has none."""
        self._refresh()
        for conn in self._client.get_connections():
            if conn.get_id() == AP_CONNECTION_NAME:
                return conn
        return None

    def get_ap_name(self) -> str:
        """Get the current AP SSID from the PiFinder-AP profile."""
        conn = self._ap_connection()
        s_wifi = conn.get_setting_wireless() if conn else None
        ssid_bytes = s_wifi.get_ssid() if s_wifi else None
        if ssid_bytes:
            return wifi_spec.ssid_text(ssid_bytes.get_data())
        return "PiFinderAP"

    def get_ap_passphrase(self) -> Optional[str]:
        """The passphrase in the PiFinder-AP profile, or None for an open AP.

        NetworkManager gives secrets only on request. If it does not give
        the passphrase of a protected AP, the result is "".
        """
        conn = self._ap_connection()
        if conn is None or conn.get_setting_wireless_security() is None:
            return None
        section = NM.SETTING_WIRELESS_SECURITY_SETTING_NAME
        try:
            secrets = _nm_run_async(conn.get_secrets_async, section, None)
            return secrets.unpack()[section]["psk"]
        except Exception as e:
            logger.error("Failed to read the AP passphrase: %s", e)
            return ""

    def set_access_point(
        self,
        ap_name: str,
        passphrase: Optional[str] = None,
        reactivate: bool = True,
    ) -> bool:
        """Change the AP SSID, and the passphrase if one is given.

        Both go into the PiFinder-AP profile in one commit. When the AP is
        the live WiFi mode and ``reactivate`` is True, the connection is
        activated again, so that the change applies without a reboot. Its
        clients must connect again.
        """
        if not is_valid_ap_name(ap_name):
            logger.error("Invalid access point name: %r", ap_name)
            return False
        if passphrase is not None and not is_valid_ap_passphrase(passphrase):
            logger.error("Invalid access point passphrase")
            return False
        new_name = ap_name != self.get_ap_name()
        if not new_name and passphrase is None:
            return True
        conn = self._ap_connection()
        s_wifi = conn.get_setting_wireless() if conn else None
        if conn is None or s_wifi is None:
            logger.error("Connection '%s' not found", AP_CONNECTION_NAME)
            return False

        # NixOS writes the AP profile again at each activation; the
        # pifinder-ap-profile boot service applies these files to it. Persist
        # the files before mutating the cached NM connection so an I/O failure
        # leaves no uncommitted state in memory.
        files: List[Tuple[Path, str, bool]] = []
        if new_name:
            files.append((AP_NAME_FILE, ap_name + "\n", False))
        if passphrase is not None:
            files.append((AP_PASSPHRASE_FILE, passphrase + "\n", True))
        old = [(path, _read_or_none(path), secret) for path, _text, secret in files]
        try:
            for path, text, secret in files:
                _write_file(path, text, secret)
        except OSError as e:
            logger.error("Failed to save the access point settings: %s", e)
            _restore_files(old)
            return False

        old_ssid = s_wifi.get_ssid()
        old_wsec = conn.get_setting_wireless_security()
        if new_name:
            s_wifi.set_property(
                NM.SETTING_WIRELESS_SSID,
                GLib.Bytes.new(ap_name.encode("utf-8")),
            )
        if passphrase is not None:
            conn.add_setting(_ap_security(passphrase))
        try:
            _nm_run_async(conn.commit_changes_async, True, None)
        except Exception as e:
            logger.error("Failed to update the access point: %s", e)
            if new_name and old_ssid is not None:
                s_wifi.set_property(NM.SETTING_WIRELESS_SSID, old_ssid)
            if passphrase is not None:
                if old_wsec is not None:
                    conn.add_setting(old_wsec)
                else:
                    conn.remove_setting(NM.SettingWirelessSecurity)
            _restore_files(old)
            return False

        if reactivate and self.wifi_mode() == "AP":
            self._activate_connection(AP_CONNECTION_NAME)
        return True

    def get_wifi_country(self) -> str:
        try:
            return WIFI_COUNTRY_FILE.read_text().strip()
        except OSError:
            return ""

    def set_wifi_country(self, country: str) -> bool:
        """Apply the WiFi country now and at each boot."""
        if country == self.get_wifi_country():
            return True
        return _run(["sudo", "pifinder-set-wifi-country", country]).returncode == 0

    def get_connected_ssid(self) -> str:
        """Returns the SSID of the connected wifi network."""
        if self.wifi_mode() == "AP":
            return ""
        device = self._client.get_device_by_iface("wlan0")
        if device is None:
            return ""
        ac = device.get_active_connection()
        if ac is None:
            return ""
        conn = ac.get_connection()
        if conn is None:
            return ""
        s_wifi = conn.get_setting_wireless()
        if s_wifi is None:
            return ""
        ssid_bytes = s_wifi.get_ssid()
        if ssid_bytes is None:
            return ""
        return wifi_spec.ssid_text(ssid_bytes.get_data())

    _HOSTNAME_RE = re.compile(r"^[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$")

    def get_local_name(self) -> str:
        """The name that avahi announces. It is not always the hostname: with
        two devices of one name on a network, avahi calls the second one
        "pifinder-2.local"."""
        try:
            avahi = _get_system_bus().get_object(
                "org.freedesktop.Avahi", "/", introspect=False
            )
            return str(
                avahi.GetHostNameFqdn(
                    dbus_interface="org.freedesktop.Avahi.Server",
                    timeout=AVAHI_TIMEOUT,
                )
            )
        except dbus.DBusException as e:
            logger.warning("avahi did not give its name: %s", e)
            return super().get_local_name()

    def set_host_name(self, hostname: str) -> None:
        """Set kernel hostname and update avahi mDNS announcement.

        NixOS makes /etc/hostname read-only (nix store symlink), so we set
        the kernel hostname directly and persist to a file that a boot
        service reads on startup.
        """
        hostname = hostname.strip()
        if not self._HOSTNAME_RE.match(hostname):
            logger.warning("Invalid hostname rejected: %r", hostname)
            return
        if hostname == self.get_host_name():
            return
        subprocess.run(["sudo", "hostname", hostname], check=False)
        result = subprocess.run(["sudo", "avahi-set-host-name", hostname], check=False)
        if result.returncode != 0:
            logger.warning(
                "avahi-set-host-name failed (rc=%d), restarting avahi-daemon",
                result.returncode,
            )
            subprocess.run(
                ["sudo", "systemctl", "restart", "avahi-daemon.service"],
                check=False,
            )
        try:
            HOSTNAME_FILE.write_text(hostname + "\n")
        except OSError as e:
            logger.error("Failed to save the hostname: %s", e)

    def _go_ap(self) -> None:
        """Remember AP mode across reboots and activate the AP connection.

        If the AP is already active, it stays up, so its clients keep the
        connection.
        """
        self._persist_wifi_mode("AP")
        if self.wifi_mode() != "AP":
            self._activate_connection(AP_CONNECTION_NAME)

    def _go_client(self) -> None:
        """Remember Client mode and deactivate the AP connection if it is up.

        NetworkManager then connects wlan0 to a saved client network.
        """
        self._persist_wifi_mode("Client")
        if self.wifi_mode() == "AP":
            self._deactivate_connection(AP_CONNECTION_NAME)

    @staticmethod
    def _persist_wifi_mode(mode: str) -> None:
        """Persist the desired WiFi mode for the boot-time fallback service.

        The PiFinder-AP NetworkManager profile has a low autoconnect priority,
        so a forced AP would otherwise be lost on reboot; the fallback service
        reads this file to restore it.
        """
        data_dir = Path(os.environ.get("PIFINDER_DATA", "/home/pifinder/PiFinder_data"))
        try:
            (data_dir / "wifi_mode").write_text(mode)
        except OSError as e:
            logger.warning("Could not persist WiFi mode %r: %s", mode, e)

    def _activate_connection(self, name: str) -> None:
        """Activate a saved connection by name."""
        conn = None
        for c in self._client.get_connections():
            if c.get_id() == name:
                conn = c
                break
        if conn is None:
            logger.error("Connection '%s' not found", name)
            return
        device = self._client.get_device_by_iface("wlan0")
        try:
            _nm_run_async(
                self._client.activate_connection_async,
                conn,
                device,
                None,
                None,
            )
        except Exception as e:
            logger.error("Failed to activate '%s': %s", name, e)

    def _deactivate_connection(self, name: str) -> None:
        """Deactivate an active connection by name."""
        for ac in self._client.get_active_connections():
            if ac.get_id() == name:
                try:
                    _nm_run_async(
                        self._client.deactivate_connection_async,
                        ac,
                        None,
                    )
                except Exception as e:
                    logger.error("Failed to deactivate '%s': %s", name, e)
                return
        logger.warning("No active connection named '%s' to deactivate", name)


# ---------------------------------------------------------------------------
# Module-level WiFi switching (called by callbacks.py and status.py)
# ---------------------------------------------------------------------------

_network_instance: Optional[Network] = None


def _get_network() -> Network:
    global _network_instance
    if _network_instance is None:
        _network_instance = Network()
    return _network_instance


def go_wifi_ap():
    logger.info("SYS: Switching to AP")
    net = _get_network()
    net.set_wifi_mode("AP")
    return True


def go_wifi_cli():
    logger.info("SYS: Switching to Client")
    net = _get_network()
    net.set_wifi_mode("Client")
    return True


def get_wifi_mode() -> str:
    """The live WiFi mode ("AP" or "Client") from NetworkManager."""
    return _get_network().wifi_mode()


# ---------------------------------------------------------------------------
# System control (systemctl subprocess + D-Bus for reboot/shutdown)
# ---------------------------------------------------------------------------


def restart_system() -> None:
    """Restart the system via D-Bus to login1."""
    logger.info("SYS: Initiating System Restart")
    try:
        bus = _get_system_bus()
        login1 = bus.get_object(
            "org.freedesktop.login1",
            "/org/freedesktop/login1",
        )
        manager = dbus.Interface(login1, "org.freedesktop.login1.Manager")
        manager.Reboot(False)
    except dbus.DBusException as e:
        logger.error("D-Bus reboot failed, falling back to subprocess: %s", e)
        _run(["sudo", "shutdown", "-r", "now"])


def shutdown() -> None:
    """Shut down the system via D-Bus to login1."""
    logger.info("SYS: Initiating Shutdown")
    try:
        bus = _get_system_bus()
        login1 = bus.get_object(
            "org.freedesktop.login1",
            "/org/freedesktop/login1",
        )
        manager = dbus.Interface(login1, "org.freedesktop.login1.Manager")
        manager.PowerOff(False)
    except dbus.DBusException as e:
        logger.error("D-Bus shutdown failed, falling back to subprocess: %s", e)
        _run(["sudo", "shutdown", "now"])


# ---------------------------------------------------------------------------
# Software updates — async upgrade via systemd service
# ---------------------------------------------------------------------------

UPGRADE_REF_FILE = Path("/run/pifinder/upgrade-ref")
UPGRADE_SELECTION_FILE = Path("/run/pifinder/upgrade-selection.json")
UPGRADE_STATUS_FILE = Path("/run/pifinder/upgrade-status")


def _upgrade_service_state() -> str:
    result = subprocess.run(
        ["systemctl", "is-active", "pifinder-upgrade.service"],
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def start_upgrade(ref: str = "release", selection: Optional[dict] = None) -> bool:
    """Start pifinder-upgrade.service with a specific git ref."""
    try:
        UPGRADE_REF_FILE.write_text(ref)
        if selection:
            UPGRADE_SELECTION_FILE.write_text(json.dumps(selection, sort_keys=True))
        else:
            UPGRADE_SELECTION_FILE.unlink(missing_ok=True)
    except OSError as e:
        logger.error("Failed to write upgrade ref file: %s", e)
        return False

    # Clean stale status from previous run
    UPGRADE_STATUS_FILE.unlink(missing_ok=True)

    # reset-failed errors on a unit that isn't loaded, so only clear an
    # actual failed state
    if _upgrade_service_state() == "failed":
        _run(["sudo", "systemctl", "reset-failed", "pifinder-upgrade.service"])
    result = _run(
        [
            "sudo",
            "systemctl",
            "start",
            "--no-block",
            "pifinder-upgrade.service",
        ]
    )
    if result.returncode != 0:
        UPGRADE_STATUS_FILE.write_text("failed")
        return False
    return True


def list_rollback_targets(
    profile_dir: Path = Path("/nix/var/nix/profiles"),
    labels_file: Path = Path("/var/lib/pifinder/build-labels.json"),
    ledger: Path = generations.CONFIRMED_LEDGER,
    include_default: bool = False,
) -> list:
    """On-disk system generations available for rollback (all but the current).

    With include_default, the list also has the generation that the profile
    boots, with "default": True. Recovery mode shows it (ADR 0038).

    The list comes from the generation data: the profile symlinks and the
    store-path names, so it works even when the updater is offline. A store
    path only carries the NixOS version, so the build label ("PR#534-...",
    "v3.1.1-beta") comes from labels_file, which the upgrade writes
    (nixos_upgrade.remember_build_label). Without an entry there, the
    NixOS version is the label. Each entry mirrors a Software-screen version
    entry so the same list UI can render it. "confirmed" is True when the
    generation passed the boot health check once (the watchdog's ledger).
    """
    try:
        current = (profile_dir / "system").resolve()
    except OSError:
        return []
    try:
        known = json.loads(labels_file.read_text())
        if not isinstance(known, dict):
            known = {}
    except (OSError, ValueError):
        known = {}
    confirmed = generations.read_ledger(ledger)

    targets = []
    for link in profile_dir.glob("system-*-link"):
        try:
            generation = int(link.name.split("-")[1])
            store_path = link.resolve()
            mtime = link.lstat().st_mtime
        except (OSError, ValueError, IndexError):
            continue
        is_default = store_path == current
        if is_default and not include_default:
            continue
        marker = "nixos-system-pifinder-"
        name = store_path.name
        label = known.get(str(store_path))
        if not isinstance(label, str) or not label:
            label = name.split(marker, 1)[-1] if marker in name else name
        # Local time for display, via the tz-aware timez helper (DTZ)
        date = timez.utc_from_timestamp(mtime).astimezone().strftime("%d %b %H:%M")
        subtitle = f"gen {generation} · {date}"
        if is_default:
            subtitle = f"boots now · {subtitle}"
        targets.append(
            (
                generation,
                {
                    "ref": str(store_path),
                    "label": label,
                    "version": label,
                    "notes": None,
                    "subtitle": subtitle,
                    "channel": "rollback",
                    "default": is_default,
                    "confirmed": generations.confirmed_system(link, confirmed)
                    is not None,
                },
            )
        )
    targets.sort(key=lambda t: t[0], reverse=True)
    return [entry for _generation, entry in targets]


def get_upgrade_progress() -> dict:
    """Return structured upgrade progress for UI display.

    Returns dict with keys:
      phase: "starting" | "checking" | "freeing" | "patching" | "installing"
             | "downloading" | "activating" | "cleaning" | "rebooting"
             | "success" | "failed" | "unavailable" | "connfail"
             | "nospace" | ""
      done: int (downloaded so far, in `unit`)
      total: int (total to download, in `unit`)
      unit: "bytes" | "paths"
      percent: int (0-100)
      step: "asking" | "waiting" | "applying" | "" (patching phase only)

    The download status line is "downloading <done>/<total>" in bytes;
    a trailing " paths" marks the fallback where byte sizes were not
    available and the figures are path counts instead.

    "nospace <needed> <free>" is a full SD card: done is the free bytes and
    total the bytes that the upgrade needs.
    """
    empty = {
        "phase": "",
        "done": 0,
        "total": 0,
        "unit": "bytes",
        "percent": 0,
        "item": "",
        "step": "",
    }
    try:
        raw = UPGRADE_STATUS_FILE.read_text().strip()
    except FileNotFoundError:
        svc = _upgrade_service_state()
        if svc in ("activating", "active"):
            return {**empty, "phase": "starting"}
        if svc == "failed":
            return {**empty, "phase": "failed"}
        return empty

    svc = _upgrade_service_state()
    if raw.split(" ")[0] in (
        "starting",
        "checking",
        "freeing",
        "patching",
        "installing",
        "downloading",
        "activating",
        "cleaning",
    ):
        if svc in ("failed", "inactive"):
            return {**empty, "phase": "failed"}

    if raw.startswith("downloading "):
        body = raw[len("downloading ") :].strip()
        unit = "bytes"
        if body.endswith(" paths"):
            unit = "paths"
            body = body[: -len(" paths")].strip()
        # body is "<done>/<total>" optionally followed by " <package label>"
        nums, _sep, item = body.partition(" ")
        parts = nums.split("/")
        try:
            done, total = int(parts[0]), int(parts[1])
            pct = int(done * 100 / total) if total > 0 else 0
            pct = max(0, min(100, pct))
            return {
                "phase": "downloading",
                "done": done,
                "total": total,
                "unit": unit,
                "percent": pct,
                "item": item.strip(),
            }
        except (ValueError, IndexError):
            return {**empty, "phase": "downloading"}
    if raw.startswith("installing "):
        # "installing <done>/<total> [<package>]": nix installs the patched
        # paths from the local cache (nixos_upgrade._DownloadProgress).
        nums, _sep, item = raw[len("installing ") :].strip().partition(" ")
        try:
            done_s, total_s = nums.split("/")
            done, total = int(done_s), int(total_s)
        except ValueError:
            return {**empty, "phase": "installing", "unit": "paths"}
        pct = max(0, min(100, int(done * 100 / total))) if total > 0 else 0
        return {
            **empty,
            "phase": "installing",
            "done": done,
            "total": total,
            "unit": "paths",
            "percent": pct,
            "item": item.strip(),
        }
    if raw.startswith(("checking", "freeing", "cleaning")):
        # "<phase> <done>/<total>", or the phase alone when it has no figures:
        # closure paths checked against the local store
        # (nixos_upgrade.estimate_from_closure), or the part of the store that
        # the garbage collection looked at (nixos_upgrade.collect_garbage).
        phase, _sep, nums = raw.partition(" ")
        try:
            done_s, total_s = nums.split("/")
            done, total = int(done_s), int(total_s)
        except ValueError:
            return {**empty, "phase": phase}
        pct = max(0, min(100, int(done * 100 / total))) if total > 0 else 0
        return {
            **empty,
            "phase": phase,
            "done": done,
            "total": total,
            "unit": "paths",
            "percent": pct,
        }
    if raw.startswith("patching "):
        # "patching <step> <done>/<total>", step one of asking, waiting,
        # applying (see delta_updates.prefetch_deltas). An older upgrade
        # service writes "patching <done>/<total>" with no step.
        body = raw[len("patching ") :].strip()
        step, _sep, nums = body.rpartition(" ")
        try:
            done_s, total_s = nums.split("/")
            done, total = int(done_s), int(total_s)
        except ValueError:
            return {**empty, "phase": "patching", "step": step}
        pct = max(0, min(100, int(done * 100 / total))) if total > 0 else 0
        return {
            **empty,
            "phase": "patching",
            "step": step,
            "done": done,
            "total": total,
            "unit": "paths",
            "percent": pct,
        }
    if raw == "starting":
        return {**empty, "phase": "starting"}
    if raw == "activating":
        return {**empty, "phase": "activating"}
    if raw == "rebooting":
        return {**empty, "phase": "rebooting", "percent": 100}
    if raw == "success":
        return {**empty, "phase": "success", "percent": 100}
    if raw == "unavailable":
        return {**empty, "phase": "unavailable"}
    if raw == "connfail":
        return {**empty, "phase": "connfail"}
    if raw.startswith("nospace"):
        try:
            needed_s, free_s = raw[len("nospace") :].split()
            needed, free = int(needed_s), int(free_s)
        except ValueError:
            needed, free = 0, 0
        return {**empty, "phase": "nospace", "done": free, "total": needed}
    if raw == "failed":
        return {**empty, "phase": "failed"}
    return empty


def get_upgrade_log_tail(lines: int = 3) -> str:
    """Last N lines from upgrade journal for UI display."""
    result = _run(
        [
            "journalctl",
            "-u",
            "pifinder-upgrade.service",
            "-n",
            str(lines),
            "--no-pager",
            "-o",
            "cat",
        ]
    )
    return result.stdout.strip() if result.returncode == 0 else ""


def update_software(ref: str = "release", selection: Optional[dict] = None) -> bool:
    """Start the upgrade service (non-blocking).

    The service downloads, sets the boot profile, and reboots.
    UI should poll get_upgrade_progress() for status.
    """
    return start_upgrade(ref=ref, selection=selection)


# ---------------------------------------------------------------------------
# Password management (python-pam + pifinder-set-password)
# ---------------------------------------------------------------------------


def verify_password(username: str, password: str) -> bool:
    """Verify a password against PAM."""
    p = pam.pam()
    return p.authenticate(username, password, service="pifinder")


def has_default_password_hint() -> bool:
    """True if the password can be the old default of all devices."""
    return not PASSWORD_FILE.exists()


def get_known_password() -> Optional[str]:
    """
    The password that the PiFinder can show, or None if the user set their
    own. A change over SSH does not change the file, so this checks it.
    """
    try:
        password = PASSWORD_FILE.read_text().strip()
    except FileNotFoundError:
        password = DEFAULT_PASSWORD
    except OSError as e:
        logger.error("Failed to read the password file: %s", e)
        return None
    if password and verify_password("pifinder", password):
        return password
    return None


def sync_share_password(password: str) -> None:
    """Give the SMB share the login password, which the caller verified.

    Samba has its own copy of the password (nixos/pkgs/share-password.nix). The
    device cannot make that copy when it does not know the password, for example
    after a change over SSH.
    """
    try:
        result = subprocess.run(
            ["sudo", "pifinder-share-password", "sync"],
            input=f"{password}\n",
            capture_output=True,
            text=True,
            timeout=SHARE_PASSWORD_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError) as e:
        logger.error("Failed to set the password of the SMB share: %s", e)
        return
    if result.returncode != 0:
        logger.error("Failed to set the password of the SMB share: %s", result.stderr)


def change_password(username: str, current_password: str, new_password: str) -> bool:
    """Change the pifinder user password via the pifinder-set-password wrapper."""
    if username != "pifinder" or "\n" in new_password:
        return False
    if not verify_password(username, current_password):
        return False
    result = subprocess.run(
        ["sudo", "pifinder-set-password"],
        input=f"{new_password}\n",
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return False
    try:
        _write_secret(PASSWORD_FILE, "")
    except OSError as e:
        # The new password is set. get_known_password() refuses the old text.
        logger.error("Failed to clear the password file: %s", e)
    return True


# ---------------------------------------------------------------------------
# Camera switching (specialisations + reboot)
# ---------------------------------------------------------------------------

CAMERA_TYPE_FILE = "/var/lib/pifinder/camera-type"


def switch_camera(cam_type: str) -> bool:
    """
    Switch camera via NixOS specialisation.
    Requires reboot (dtoverlay change).
    Returns True when the switch script started the reboot.
    """
    logger.info("SYS: Switching camera to %s via specialisation", cam_type)
    result = _run(["sudo", "pifinder-switch-camera", cam_type])
    if result.returncode != 0:
        logger.error("SYS: Camera switch failed: %s", result.stderr)
        return False
    return True


def get_camera_type() -> list[str]:
    try:
        with open(CAMERA_TYPE_FILE) as f:
            return [f.read().strip()]
    except FileNotFoundError:
        return ["imx462"]


def switch_cam_imx477() -> bool:
    logger.info("SYS: Switching cam to imx477")
    return switch_camera("imx477")


def switch_cam_imx296() -> bool:
    logger.info("SYS: Switching cam to imx296")
    return switch_camera("imx296")


def switch_cam_imx462() -> bool:
    logger.info("SYS: Switching cam to imx462")
    return switch_camera("imx462")


# Raspberry Pi red power LED — a plain gpio-led (on/off only, not dimmable).
PWR_LED_PATH = Path("/sys/class/leds/PWR")


def set_power_led(on: bool) -> None:
    """Turn the Raspberry Pi's red PWR LED on or off.

    The kernel trigger is set to "none" first, otherwise the firmware's
    "default-on" trigger keeps re-asserting the LED. Direct sysfs writes —
    pwm-permissions (services.nix) makes these files user-writable at boot,
    so no sudo is needed. A missing LED (dev box, other SBC) raises OSError,
    which the caller treats as non-fatal.
    """
    (PWR_LED_PATH / "trigger").write_text("none")
    (PWR_LED_PATH / "brightness").write_text("1" if on else "0")


def set_bluetooth_power(on: bool) -> None:
    """Turn the Bluetooth chip on or off (docs/adr/0070-bluetooth-devices.md)."""
    action = "start" if on else "stop"
    _run(["sudo", "systemctl", action, "--no-block", "pifinder-bluetooth.service"])
