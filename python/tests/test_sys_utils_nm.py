"""Unit tests for the NetworkManager parts of PiFinder.sys_utils.

The test environment has no gi or dbus module. The fixture puts stub modules
in sys.modules, imports sys_utils against them, and removes the import after
the test. The tests use a fake NM.Client with a fake GLib main context.
"""

import importlib
import sys
import types
from unittest.mock import MagicMock

import pytest

import PiFinder

AP = "PiFinder-AP"


class FakeContext:
    """A GLib main context that runs one queued event per iteration."""

    def __init__(self):
        self.pending = []
        self.iterations = 0

    def iteration(self, may_block):
        assert may_block is False
        self.iterations += 1
        if not self.pending:
            return False
        self.pending.pop(0)()
        return True


class FakeActiveConnection:
    def __init__(self, conn_id):
        self._id = conn_id

    def get_id(self):
        return self._id


class FakeDevice:
    def __init__(self, device_type, active=None):
        self._type = device_type
        self._active = active

    def get_device_type(self):
        return self._type

    def get_active_connection(self):
        return self._active


class FakeBytes:
    def __init__(self, data):
        self._data = data

    def get_data(self):
        return self._data


class FakeConnection:
    def __init__(self, conn_id):
        self._id = conn_id

    def get_id(self):
        return self._id

    def get_uuid(self):
        return f"uuid-{self._id}"

    def get_setting_wireless(self):
        return None


class FakeWifiConnection(FakeConnection):
    """A saved WiFi client profile."""

    def __init__(self, conn_id, ssid):
        super().__init__(conn_id)
        self.wifi = MagicMock(name="SettingWireless")
        self.wifi.get_ssid.return_value = FakeBytes(ssid)

    def get_setting_wireless(self):
        return self.wifi

    def delete_async(self, *args):
        raise AssertionError("tests call this through _nm_run_async")


class FakeClient:
    """The cached state of an NM.Client. Tests change it directly."""

    def __init__(self):
        self.context = FakeContext()
        self.active = []
        self.devices = []
        self.connections = [FakeConnection(AP)]
        self.wlan0 = object()

    def get_main_context(self):
        return self.context

    def get_active_connections(self):
        return list(self.active)

    def get_devices(self):
        return list(self.devices)

    def get_connections(self):
        return list(self.connections)

    def get_device_by_iface(self, iface):
        return self.wlan0 if iface == "wlan0" else None

    def add_connection_async(self, *args):
        raise AssertionError("tests call this through _nm_run_async")

    def activate_connection_async(self, *args):
        raise AssertionError("tests call this through _nm_run_async")

    def deactivate_connection_async(self, *args):
        raise AssertionError("tests call this through _nm_run_async")


@pytest.fixture
def sys_utils(monkeypatch):
    """Import PiFinder.sys_utils with stub gi, dbus and pam modules."""
    gi = types.ModuleType("gi")
    gi.require_version = lambda *_args: None
    repository = types.ModuleType("gi.repository")
    repository.GLib = MagicMock(name="GLib")
    repository.NM = MagicMock(name="NM")
    gi.repository = repository
    monkeypatch.setitem(sys.modules, "gi", gi)
    monkeypatch.setitem(sys.modules, "gi.repository", repository)
    monkeypatch.setitem(sys.modules, "dbus", MagicMock(name="dbus"))
    monkeypatch.setitem(sys.modules, "pam", MagicMock(name="pam"))

    had_attr = hasattr(PiFinder, "sys_utils")
    old_attr = getattr(PiFinder, "sys_utils", None)
    old_module = sys.modules.pop("PiFinder.sys_utils", None)
    try:
        yield importlib.import_module("PiFinder.sys_utils")
    finally:
        sys.modules.pop("PiFinder.sys_utils", None)
        if old_module is not None:
            sys.modules["PiFinder.sys_utils"] = old_module
        if had_attr:
            PiFinder.sys_utils = old_attr
        elif hasattr(PiFinder, "sys_utils"):
            del PiFinder.sys_utils


@pytest.fixture
def client():
    return FakeClient()


@pytest.fixture
def calls(sys_utils, client, monkeypatch):
    """Record each _nm_run_async call as (method name, args)."""
    recorded = []
    added = FakeConnection("new")

    def fake_run(async_fn, *args):
        name = async_fn.__name__
        recorded.append((name, args))
        if name == "add_connection_async":
            return added
        if name == "deactivate_connection_async":
            client.active.remove(args[0])
        if name == "delete_async":
            client.connections.remove(async_fn.__self__)
        if name == "activate_connection_async":
            client.active.append(FakeActiveConnection(args[0].get_id()))
        return None

    monkeypatch.setattr(sys_utils, "_nm_run_async", fake_run)
    return recorded


@pytest.fixture
def net(sys_utils, client, monkeypatch, tmp_path):
    monkeypatch.setenv("PIFINDER_DATA", str(tmp_path))
    monkeypatch.setattr(sys_utils, "AP_NAME_FILE", tmp_path / "ap_name")
    monkeypatch.setattr(sys_utils, "HOSTNAME_FILE", tmp_path / "hostname")
    monkeypatch.setattr(sys_utils, "_nm_client", lambda: client)
    return sys_utils.Network()


def _names(calls):
    return [name for name, _args in calls]


def _ap_comes_up_later(client):
    """Queue the D-Bus signal that the net_policy AP fallback causes."""
    client.context.pending.append(
        lambda: client.active.append(FakeActiveConnection(AP))
    )


@pytest.mark.unit
class TestCacheRefresh:
    def test_wifi_mode_applies_pending_signals(self, net, client):
        assert net.wifi_mode() == "Client"
        _ap_comes_up_later(client)
        assert net.wifi_mode() == "AP"

    def test_refresh_does_not_iterate_when_nothing_is_pending(self, net, client):
        client.context.iterations = 0
        net.wifi_mode()
        assert client.context.iterations == 1

    def test_refresh_has_an_iteration_limit(self, sys_utils, client):
        calls = []
        client.get_main_context = lambda: types.SimpleNamespace(
            iteration=lambda may_block: calls.append(may_block) or True
        )
        sys_utils._nm_refresh(client)
        assert len(calls) == sys_utils.NM_REFRESH_MAX_ITERATIONS
        assert set(calls) == {False}

    def test_is_wired_connected_applies_pending_signals(self, sys_utils, net, client):
        assert net.is_wired_connected() is False
        ethernet = FakeDevice(sys_utils.NM.DeviceType.ETHERNET, object())
        client.context.pending.append(lambda: client.devices.append(ethernet))
        assert net.is_wired_connected() is True


@pytest.mark.unit
class TestLocalIp:
    def test_uses_the_live_mode_not_the_stored_field(self, net, client):
        net._wifi_mode = "Client"
        _ap_comes_up_later(client)
        assert net.local_ip() == "10.10.10.1"


@pytest.mark.unit
class TestSetWifiMode:
    def test_client_after_ap_fallback_stops_the_ap(self, net, client, calls):
        _ap_comes_up_later(client)
        assert net._wifi_mode == "Client"
        net.set_wifi_mode("Client")
        assert _names(calls) == ["deactivate_connection_async"]
        assert net.wifi_mode() == "Client"

    def test_client_writes_the_mode_file(self, net, calls, tmp_path):
        net.set_wifi_mode("Client")
        assert (tmp_path / "wifi_mode").read_text() == "Client"
        assert calls == []

    def test_ap_when_ap_is_already_active_keeps_it_up(
        self, net, client, calls, tmp_path
    ):
        client.active.append(FakeActiveConnection(AP))
        net.set_wifi_mode("AP")
        assert calls == []
        assert (tmp_path / "wifi_mode").read_text() == "AP"

    def test_ap_from_client_activates_the_ap(self, net, client, calls, tmp_path):
        net.set_wifi_mode("AP")
        assert _names(calls) == ["activate_connection_async"]
        assert calls[0][1][0].get_id() == AP
        assert (tmp_path / "wifi_mode").read_text() == "AP"
        assert net.wifi_mode() == "AP"


@pytest.mark.unit
class TestAddWifiNetwork:
    def test_ap_mode_only_saves_the_profile(self, net, client, calls):
        client.active.append(FakeActiveConnection(AP))
        net.add_wifi_network("Home", "WPA-PSK", "password123")
        assert _names(calls) == ["add_connection_async"]
        assert net.wifi_mode() == "AP"

    def test_ap_fallback_after_init_only_saves_the_profile(self, net, client, calls):
        _ap_comes_up_later(client)
        net.add_wifi_network("Home", "WPA-PSK", "password123")
        assert _names(calls) == ["add_connection_async"]

    def test_client_mode_saves_and_activates(self, net, client, calls):
        net.add_wifi_network("Home", "WPA-PSK", "password123")
        assert _names(calls) == ["add_connection_async", "activate_connection_async"]
        conn, device = calls[1][1][0], calls[1][1][1]
        assert conn.get_id() == "new"
        assert device is client.wlan0

    def test_client_mode_without_activate_only_saves(self, net, client, calls):
        net.add_wifi_network("Home", "WPA-PSK", "password123", activate=False)
        assert _names(calls) == ["add_connection_async"]

    def test_failed_save_does_not_activate(self, sys_utils, net, monkeypatch):
        names = []

        def failing_run(async_fn, *args):
            names.append(async_fn.__name__)
            raise RuntimeError("no NetworkManager")

        monkeypatch.setattr(sys_utils, "_nm_run_async", failing_run)
        net.add_wifi_network("Home", "WPA-PSK", "password123")
        assert names == ["add_connection_async"]

    def test_a_network_saved_again_replaces_its_old_profile(self, net, client, calls):
        client.active.append(FakeActiveConnection(AP))
        old = FakeWifiConnection("Home", b"Home")
        other = FakeWifiConnection("Cafe", b"Cafe")
        new = FakeWifiConnection("new", b"Home")  # NM lists the new profile too
        client.connections += [old, other, new]
        net.add_wifi_network("Home", "WPA-PSK", "password123")
        assert _names(calls) == ["add_connection_async", "delete_async"]
        assert client.connections[1:] == [other, new]

    def test_failed_replacement_keeps_the_old_profile(
        self, sys_utils, net, client, monkeypatch
    ):
        client.active.append(FakeActiveConnection(AP))
        old = FakeWifiConnection("Home", b"Home")
        client.connections.append(old)
        names = []

        def failing_run(async_fn, *args):
            names.append(async_fn.__name__)
            raise RuntimeError("save failed")

        monkeypatch.setattr(sys_utils, "_nm_run_async", failing_run)
        net.add_wifi_network("Home", "WPA-PSK", "password123")
        assert names == ["add_connection_async"]
        assert old in client.connections

    def test_open_network_adds_no_wireless_security_setting(
        self, sys_utils, net, client, calls
    ):
        client.active.append(FakeActiveConnection(AP))
        sys_utils.NM.SettingWirelessSecurity.new.reset_mock()
        net.add_wifi_network("Cafe", "NONE", "")
        assert _names(calls) == ["add_connection_async"]
        sys_utils.NM.SettingWirelessSecurity.new.assert_not_called()


LATIN1 = "Café".encode("iso-8859-1")


@pytest.mark.unit
class TestSsidBytes:
    """A saved SSID keeps its bytes. A name that is not UTF-8 is shown as text."""

    def _saved_property(self, setting, name):
        return {
            call.args[0]: call.args[1] for call in setting.set_property.call_args_list
        }[name]

    @pytest.mark.parametrize(
        "ssid, saved, conn_id",
        [
            ("Café", "Café".encode(), "Café"),
            (b" Home ", b" Home ", " Home "),
            (LATIN1, LATIN1, "Café"),
            (b"\xff\x00", b"\xff\x00", "\u00ff\ufffd"),
        ],
    )
    def test_the_profile_gets_the_ssid_bytes(
        self, sys_utils, net, client, calls, ssid, saved, conn_id
    ):
        client.active.append(FakeActiveConnection(AP))
        sys_utils.GLib.Bytes.new.reset_mock()
        sys_utils.NM.SettingConnection.new.reset_mock()
        net.add_wifi_network(ssid, "NONE", "")
        sys_utils.GLib.Bytes.new.assert_called_once_with(saved)
        s_con = sys_utils.NM.SettingConnection.new.return_value
        assert self._saved_property(s_con, sys_utils.NM.SETTING_CONNECTION_ID) == (
            conn_id
        )

    def test_only_the_profile_with_the_same_bytes_is_replaced(self, net, client, calls):
        client.active.append(FakeActiveConnection(AP))
        latin1 = FakeWifiConnection("Café", LATIN1)
        utf8 = FakeWifiConnection("Café 2", "Café".encode())
        client.connections += [latin1, utf8]
        net.add_wifi_network(LATIN1, "WPA-PSK", "password123")
        assert _names(calls) == ["add_connection_async", "delete_async"]
        assert latin1 not in client.connections and utf8 in client.connections

    def test_saved_networks_have_the_text_and_the_bytes(self, net, client):
        client.connections += [
            FakeWifiConnection("Home", b"Home"),
            FakeWifiConnection("Café", LATIN1),
        ]
        networks = net.get_wifi_networks()
        assert [(n["ssid"], n["ssid_hex"]) for n in networks] == [
            ("Home", b"Home".hex()),
            ("Café", LATIN1.hex()),
        ]

    def test_a_connected_ssid_that_is_not_utf8(self, net, client, monkeypatch):
        conn = FakeWifiConnection("Café", LATIN1)
        active = MagicMock(name="ActiveConnection")
        active.get_connection.return_value = conn
        wlan0 = MagicMock(name="wlan0")
        wlan0.get_active_connection.return_value = active
        client.wlan0 = wlan0
        monkeypatch.setattr(net, "wifi_mode", lambda: "Client")
        assert net.get_connected_ssid() == "Café"

    def test_an_ap_name_that_is_not_utf8(self, net, client):
        ap = FakeWifiConnection(AP, LATIN1)
        client.connections = [ap]
        assert net.get_ap_name() == "Café"


class FakeSecureWifiConnection(FakeWifiConnection):
    """A saved WiFi client profile with a password, or an open one."""

    def __init__(self, conn_id, ssid, key_mgmt="wpa-psk", psk="password123"):
        super().__init__(conn_id, ssid)
        self.psk = psk
        if key_mgmt is None:
            self.security = None
        else:
            self.security = MagicMock(name="SettingWirelessSecurity")
            self.security.get_key_mgmt.return_value = key_mgmt

    def get_setting_wireless_security(self):
        return self.security

    def get_secrets_async(self, *args):
        raise AssertionError("tests call this through _nm_run_async")


@pytest.mark.unit
class TestWifiSecrets:
    @pytest.fixture
    def secrets_run(self, sys_utils, monkeypatch):
        section = sys_utils.NM.SETTING_WIRELESS_SECURITY_SETTING_NAME

        def fake_run(async_fn, *args):
            conn = async_fn.__self__
            if conn.psk is None:
                raise RuntimeError("no secrets")
            result = MagicMock(name="Variant")
            result.unpack.return_value = {section: {"psk": conn.psk}}
            return result

        monkeypatch.setattr(sys_utils, "_nm_run_async", fake_run)

    def test_the_saved_networks_with_their_passwords(self, net, client, secrets_run):
        client.connections = [
            FakeConnection(AP),
            FakeSecureWifiConnection("Home", b"Home", psk="home-pass-1"),
            FakeSecureWifiConnection("Caf\xe9", b"Caf\xe9", psk="a" * 64),
            FakeSecureWifiConnection("Open", b"Open", key_mgmt=None),
        ]
        assert net.get_wifi_secrets() == [
            {"ssid_hex": b"Home".hex(), "key_mgmt": "WPA-PSK", "psk": "home-pass-1"},
            {"ssid_hex": b"Caf\xe9".hex(), "key_mgmt": "WPA-PSK", "psk": "a" * 64},
            {"ssid_hex": b"Open".hex(), "key_mgmt": "NONE", "psk": ""},
        ]

    def test_other_networks_are_not_in_the_list(self, net, client, secrets_run):
        client.connections = [
            FakeSecureWifiConnection("Work", b"Work", key_mgmt="wpa-eap"),
            FakeSecureWifiConnection("NoSecret", b"NoSecret", psk=None),
            FakeSecureWifiConnection("Hidden", b"\0\0"),
            FakeSecureWifiConnection("Long", b"x" * 33),
        ]
        assert net.get_wifi_secrets() == []


class FakeApConnection(FakeConnection):
    """The PiFinder-AP profile, with or without a passphrase."""

    def __init__(self, protected):
        super().__init__(AP)
        self._ssid = FakeBytes(b"PiFinderAP")
        self.wifi = MagicMock(name="SettingWireless")
        self.wifi.get_ssid.side_effect = lambda: self._ssid

        def _set_prop(_prop, value):
            self._ssid = value

        self.wifi.set_property.side_effect = _set_prop
        self.security = object() if protected else None
        self.added = []
        self.removed = []

    def get_setting_wireless(self):
        return self.wifi

    def get_setting_wireless_security(self):
        return self.security

    def add_setting(self, setting):
        self.added.append(setting)
        self.security = setting

    def remove_setting(self, setting_type):
        self.removed.append(setting_type)
        self.security = None

    def get_secrets_async(self, *args):
        raise AssertionError("tests call this through _nm_run_async")

    def commit_changes_async(self, *args):
        raise AssertionError("tests call this through _nm_run_async")


@pytest.mark.unit
class TestAccessPoint:
    """The VM test nixos/tests/ap-security covers the real NetworkManager."""

    @pytest.fixture(autouse=True)
    def passphrase_file(self, sys_utils, monkeypatch, tmp_path):
        path = tmp_path / "passphrase"
        monkeypatch.setattr(sys_utils, "AP_PASSPHRASE_FILE", path)
        return path

    def _use(self, client, protected):
        conn = FakeApConnection(protected)
        client.connections = [conn]
        return conn

    def test_an_open_ap_has_no_passphrase(self, net, client, calls):
        self._use(client, protected=False)
        assert net.get_ap_passphrase() is None
        assert calls == []

    def test_a_failed_read_is_not_an_open_ap(self, sys_utils, net, client, monkeypatch):
        self._use(client, protected=True)

        def failing_run(async_fn, *args):
            raise RuntimeError("no secrets")

        monkeypatch.setattr(sys_utils, "_nm_run_async", failing_run)
        assert net.get_ap_passphrase() == ""

    def test_no_change_does_not_commit(self, net, client, calls):
        self._use(client, protected=True)
        assert net.set_access_point("PiFinderAP") is True
        assert calls == []

    def test_a_new_name_keeps_the_passphrase(
        self, net, client, calls, tmp_path, passphrase_file
    ):
        conn = self._use(client, protected=True)
        assert net.set_access_point("Dob") is True
        assert _names(calls) == ["commit_changes_async"]
        assert conn.added == []
        assert (tmp_path / "ap_name").read_text() == "Dob\n"
        assert not passphrase_file.exists()

    def test_name_and_passphrase_restart_a_live_ap_once(
        self, net, client, calls, passphrase_file
    ):
        conn = self._use(client, protected=False)
        client.active.append(FakeActiveConnection(AP))
        assert net.set_access_point("Dob", "pass word#1") is True
        assert _names(calls) == ["commit_changes_async", "activate_connection_async"]
        assert len(conn.added) == 1
        assert passphrase_file.read_text() == "pass word#1\n"
        assert passphrase_file.stat().st_mode & 0o777 == 0o600

    @pytest.mark.parametrize("passphrase", ["", "short", "x" * 64, "pass\nword1"])
    def test_a_wrong_passphrase_changes_nothing(
        self, net, client, calls, passphrase, passphrase_file
    ):
        self._use(client, protected=True)
        assert net.set_access_point("Dob", passphrase) is False
        assert calls == []
        assert not passphrase_file.exists()

    def test_a_failed_commit_saves_nothing(
        self, sys_utils, net, client, monkeypatch, tmp_path, passphrase_file
    ):
        self._use(client, protected=True)

        def failing_run(async_fn, *args):
            raise RuntimeError("no NetworkManager")

        monkeypatch.setattr(sys_utils, "_nm_run_async", failing_run)
        assert net.set_access_point("Dob", "password123") is False
        assert not passphrase_file.exists()
        assert not (tmp_path / "ap_name").exists()

    def test_a_failed_commit_keeps_the_old_files(
        self, sys_utils, net, client, monkeypatch, tmp_path, passphrase_file
    ):
        self._use(client, protected=True)
        (tmp_path / "ap_name").write_text("Old\n")
        passphrase_file.write_text("old-pass-word\n")

        def failing_run(async_fn, *args):
            raise RuntimeError("no NetworkManager")

        monkeypatch.setattr(sys_utils, "_nm_run_async", failing_run)
        assert net.set_access_point("Dob", "password123") is False
        assert (tmp_path / "ap_name").read_text() == "Old\n"
        assert passphrase_file.read_text() == "old-pass-word\n"

    def test_a_failed_save_does_not_commit(
        self, sys_utils, net, client, calls, monkeypatch, tmp_path
    ):
        conn = self._use(client, protected=False)
        # The folder of the passphrase file does not exist.
        missing = tmp_path / "missing" / "passphrase"
        monkeypatch.setattr(sys_utils, "AP_PASSPHRASE_FILE", missing)
        assert net.set_access_point("Dob", "password123") is False
        assert calls == []
        assert not (tmp_path / "ap_name").exists()
        assert net.get_ap_name() == "PiFinderAP"
        assert conn.get_setting_wireless_security() is None

    def test_a_failed_commit_reverts_in_memory_connection(
        self, sys_utils, net, client, monkeypatch, tmp_path, passphrase_file
    ):
        conn = self._use(client, protected=False)
        sys_utils.GLib.Bytes.new.side_effect = FakeBytes

        def failing_run(async_fn, *args):
            raise RuntimeError("no NetworkManager")

        monkeypatch.setattr(sys_utils, "_nm_run_async", failing_run)
        assert net.set_access_point("Dob", "password123") is False
        assert net.get_ap_name() == "PiFinderAP"
        assert conn.get_setting_wireless_security() is None

    def test_reactivate_false_skips_activating_live_ap(
        self, net, client, calls, passphrase_file
    ):
        self._use(client, protected=False)
        client.active.append(FakeActiveConnection(AP))
        assert net.set_access_point("Dob", "pass word#1", reactivate=False) is True
        assert _names(calls) == ["commit_changes_async"]


@pytest.fixture
def password_file(sys_utils, monkeypatch, tmp_path):
    """A device where only the password "current" is correct."""
    monkeypatch.setattr(sys_utils, "PASSWORD_FILE", tmp_path / "password")
    monkeypatch.setattr(
        sys_utils, "verify_password", lambda _user, password: password == "current"
    )
    run = MagicMock(return_value=MagicMock(returncode=0))
    monkeypatch.setattr(sys_utils.subprocess, "run", run)
    return tmp_path / "password"


@pytest.mark.unit
@pytest.mark.parametrize(
    "text,expected", [("current\n", "current"), ("old\n", None), ("", None)]
)
def test_the_known_password_must_work(sys_utils, password_file, text, expected):
    password_file.write_text(text)
    assert sys_utils.get_known_password() == expected
    assert sys_utils.has_default_password_hint() is False


@pytest.mark.unit
def test_without_a_password_file_the_default_is_checked(
    sys_utils, password_file, monkeypatch
):
    assert sys_utils.has_default_password_hint() is True
    assert sys_utils.get_known_password() is None
    monkeypatch.setattr(sys_utils, "DEFAULT_PASSWORD", "current")
    assert sys_utils.get_known_password() == "current"


@pytest.mark.unit
def test_a_password_change_clears_the_file(sys_utils, password_file):
    password_file.write_text("current\n")
    assert sys_utils.change_password("pifinder", "wrong", "new") is False
    assert password_file.read_text() == "current\n"
    assert sys_utils.change_password("pifinder", "current", "new") is True
    assert password_file.read_text() == ""


@pytest.mark.unit
def test_a_failed_password_change_keeps_the_file(sys_utils, password_file):
    password_file.write_text("current\n")
    sys_utils.subprocess.run.return_value.returncode = 1
    assert sys_utils.change_password("pifinder", "current", "new") is False
    assert password_file.read_text() == "current\n"


@pytest.mark.unit
def test_the_share_gets_the_login_password_on_stdin(sys_utils, monkeypatch):
    run = MagicMock(return_value=MagicMock(returncode=0))
    monkeypatch.setattr(sys_utils.subprocess, "run", run)
    sys_utils.sync_share_password("secret")
    assert run.call_args.args[0] == ["sudo", "pifinder-share-password", "sync"]
    assert run.call_args.kwargs["input"] == "secret\n"


@pytest.mark.unit
@pytest.mark.parametrize("error", [OSError("no sudo"), None])
def test_a_share_fault_does_not_stop_the_login(sys_utils, monkeypatch, error):
    run = MagicMock(side_effect=error, return_value=MagicMock(returncode=1))
    monkeypatch.setattr(sys_utils.subprocess, "run", run)
    sys_utils.sync_share_password("secret")
    run.assert_called_once()


@pytest.mark.unit
class TestHostName:
    """The hostname file is outside PiFinder_data (nixos/networking.nix)."""

    @pytest.fixture(autouse=True)
    def run(self, sys_utils, monkeypatch):
        run = MagicMock(return_value=MagicMock(returncode=0))
        monkeypatch.setattr(sys_utils.subprocess, "run", run)
        return run

    def test_a_new_hostname_goes_to_its_file(self, net, tmp_path, monkeypatch):
        monkeypatch.setattr(net, "get_host_name", lambda: "pifinder")
        net.set_host_name(" dob-12 ")
        assert (tmp_path / "hostname").read_text() == "dob-12\n"
        assert not (tmp_path / "PiFinder_data" / "hostname").exists()

    @pytest.mark.parametrize("name", ["", "-dob", "dob_12", "a" * 64, "dob\nx"])
    def test_a_wrong_hostname_changes_nothing(self, net, tmp_path, run, name):
        net.set_host_name(name)
        assert not (tmp_path / "hostname").exists()
        run.assert_not_called()

    def test_a_failed_write_does_not_raise(self, sys_utils, net, tmp_path, monkeypatch):
        monkeypatch.setattr(net, "get_host_name", lambda: "pifinder")
        monkeypatch.setattr(sys_utils, "HOSTNAME_FILE", tmp_path / "no" / "name")
        net.set_host_name("dob")
