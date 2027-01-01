import importlib.util
import subprocess
import sys
from unittest import mock

import pytest

import PiFinder

pytestmark = pytest.mark.unit

# PiFinder.sys_utils imports dbus, pam and gi (NetworkManager) at the top.
# These tests do not use them. When a module is not installed (CI, an
# x86_64 dev shell), a mock takes its place during the import.
SYSTEM_MODULES = {"dbus": ["dbus"], "pam": ["pam"], "gi": ["gi", "gi.repository"]}


@pytest.fixture
def sys_utils(monkeypatch):
    missing = [m for m in SYSTEM_MODULES if importlib.util.find_spec(m) is None]
    for module in missing:
        for name in SYSTEM_MODULES[module]:
            monkeypatch.setitem(sys.modules, name, mock.MagicMock())
    # Import a new copy of the module, and remove it after the test, so that
    # other tests never get a sys_utils with mock modules.
    monkeypatch.setitem(sys.modules, "PiFinder.sys_utils", None)
    del sys.modules["PiFinder.sys_utils"]
    monkeypatch.setattr(PiFinder, "sys_utils", None, raising=False)
    return importlib.import_module("PiFinder.sys_utils")


class _Bytes:
    def __init__(self, data):
        self._data = data

    def get_data(self):
        return self._data


class _Wireless:
    def __init__(self, ssid):
        self._ssid = None if ssid is None else _Bytes(ssid)

    def get_ssid(self):
        return self._ssid


class _Connection:
    def __init__(self, conn_id, uuid, ssid=b"", wifi=True):
        self._id = conn_id
        self._uuid = uuid
        self._wireless = _Wireless(ssid) if wifi else None

    def get_id(self):
        return self._id

    def get_uuid(self):
        return self._uuid

    def get_setting_wireless(self):
        return self._wireless


class _MainContext:
    """A GLib main context with no pending event."""

    def iteration(self, may_block):
        return False


class _Client:
    def __init__(self, connections):
        self._connections = connections

    def get_main_context(self):
        return _MainContext()

    def get_connections(self):
        return self._connections


def _network(sys_utils, connections=()):
    """A Network with a fake NetworkManager client and no D-Bus connection."""
    net = sys_utils.Network.__new__(sys_utils.Network)
    net._client = _Client(list(connections))
    net._wifi_networks = []
    return net


def test_wifi_networks_lists_saved_wifi_connections(sys_utils):
    net = _network(
        sys_utils,
        [
            _Connection("Home", "uuid-home", b"My Home Network"),
            _Connection(sys_utils.AP_CONNECTION_NAME, "uuid-ap", b"PiFinderAP"),
            _Connection("Wired", "uuid-eth", wifi=False),
            _Connection("Work", "uuid-work", b"Work Network"),
        ],
    )
    net.populate_wifi_networks()
    assert net._wifi_networks == [
        {
            "id": 0,
            "uuid": "uuid-home",
            "ssid": "My Home Network",
            "ssid_hex": b"My Home Network".hex(),
            "psk": None,
            "key_mgmt": "WPA-PSK",
        },
        {
            "id": 1,
            "uuid": "uuid-work",
            "ssid": "Work Network",
            "ssid_hex": b"Work Network".hex(),
            "psk": None,
            "key_mgmt": "WPA-PSK",
        },
    ]


def test_wifi_networks_bad_or_missing_ssid(sys_utils):
    net = _network(
        sys_utils,
        [
            _Connection("Broken", "uuid-bad", b"caf\xe9"),
            _Connection("Hidden", "uuid-none", None),
        ],
    )
    net.populate_wifi_networks()
    # Not UTF-8: shown as ISO 8859-1, as NetworkManager does.
    assert [n["ssid"] for n in net._wifi_networks] == ["café", ""]
    assert [n["uuid"] for n in net._wifi_networks] == ["uuid-bad", "uuid-none"]


def test_local_name_is_the_name_that_avahi_announces(sys_utils, monkeypatch):
    bus = mock.MagicMock()
    bus.get_object.return_value.GetHostNameFqdn.return_value = "pifinder-2.local"
    monkeypatch.setattr(sys_utils, "_get_system_bus", lambda: bus)
    assert _network(sys_utils).get_local_name() == "pifinder-2.local"


def test_local_name_without_avahi_is_the_hostname(sys_utils, monkeypatch):
    class DBusException(Exception):
        pass

    def no_bus():
        raise DBusException("no answer")

    monkeypatch.setattr(sys_utils.dbus, "DBusException", DBusException)
    monkeypatch.setattr(sys_utils, "_get_system_bus", no_bus)
    net = _network(sys_utils)
    monkeypatch.setattr(net, "get_host_name", lambda: "myscope")
    assert net.get_local_name() == "myscope.local"


@pytest.fixture
def host_name_calls(sys_utils, monkeypatch, tmp_path):
    """Record the commands set_host_name runs and keep its file in tmp_path."""
    calls = []
    results = {}

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, results.get(cmd[1], 0))

    monkeypatch.setattr(sys_utils.subprocess, "run", fake_run)
    monkeypatch.setenv("PIFINDER_DATA", str(tmp_path))
    monkeypatch.setattr(sys_utils, "HOSTNAME_FILE", tmp_path / "hostname")
    return calls, results, tmp_path


@pytest.mark.parametrize("name", ["", "bad_name", "-leading", "trailing-", "a" * 64])
def test_set_host_name_rejects_invalid_names(
    sys_utils, host_name_calls, monkeypatch, name
):
    calls, _results, data_dir = host_name_calls
    net = _network(sys_utils)
    monkeypatch.setattr(net, "get_host_name", lambda: "pifinder")
    net.set_host_name(name)
    assert calls == []
    assert not (data_dir / "hostname").exists()


def test_set_host_name_same_name_does_nothing(sys_utils, host_name_calls, monkeypatch):
    calls, _results, data_dir = host_name_calls
    net = _network(sys_utils)
    monkeypatch.setattr(net, "get_host_name", lambda: "pifinder")
    net.set_host_name(" pifinder ")
    assert calls == []
    assert not (data_dir / "hostname").exists()


def test_set_host_name_sets_kernel_and_avahi_and_persists(
    sys_utils, host_name_calls, monkeypatch
):
    calls, _results, data_dir = host_name_calls
    net = _network(sys_utils)
    monkeypatch.setattr(net, "get_host_name", lambda: "pifinder")
    net.set_host_name(" pf-rich ")
    assert calls == [
        ["sudo", "hostname", "pf-rich"],
        ["sudo", "avahi-set-host-name", "pf-rich"],
    ]
    assert (data_dir / "hostname").read_text() == "pf-rich\n"


def test_set_host_name_restarts_avahi_when_rename_fails(
    sys_utils, host_name_calls, monkeypatch
):
    calls, results, data_dir = host_name_calls
    results["avahi-set-host-name"] = 1
    net = _network(sys_utils)
    monkeypatch.setattr(net, "get_host_name", lambda: "pifinder")
    net.set_host_name("pf-rich")
    assert calls[-1] == ["sudo", "systemctl", "restart", "avahi-daemon.service"]
    assert (data_dir / "hostname").read_text() == "pf-rich\n"


def test_upgrade_progress_missing_status_failed_service(
    sys_utils, tmp_path, monkeypatch
):
    monkeypatch.setattr(sys_utils, "UPGRADE_STATUS_FILE", tmp_path / "missing")
    monkeypatch.setattr(sys_utils, "_upgrade_service_state", lambda: "failed")

    assert sys_utils.get_upgrade_progress()["phase"] == "failed"


def test_upgrade_progress_stale_downloading_failed_service(
    sys_utils, tmp_path, monkeypatch
):
    status = tmp_path / "upgrade-status"
    status.write_text("downloading 1/10 paths")
    monkeypatch.setattr(sys_utils, "UPGRADE_STATUS_FILE", status)
    monkeypatch.setattr(sys_utils, "_upgrade_service_state", lambda: "failed")

    assert sys_utils.get_upgrade_progress()["phase"] == "failed"


def test_upgrade_progress_missing_status_active_service(
    sys_utils, tmp_path, monkeypatch
):
    monkeypatch.setattr(sys_utils, "UPGRADE_STATUS_FILE", tmp_path / "missing")
    monkeypatch.setattr(sys_utils, "_upgrade_service_state", lambda: "active")

    assert sys_utils.get_upgrade_progress()["phase"] == "starting"


def test_upgrade_progress_installing(sys_utils, tmp_path, monkeypatch):
    status = tmp_path / "status"
    monkeypatch.setattr(sys_utils, "UPGRADE_STATUS_FILE", status)
    monkeypatch.setattr(sys_utils, "_upgrade_service_state", lambda: "activating")
    status.write_text("installing 12/45 pifinder-src-0.0.1")
    got = sys_utils.get_upgrade_progress()
    assert got["phase"] == "installing"
    assert (got["done"], got["total"], got["unit"]) == (12, 45, "paths")
    assert got["percent"] == 26
    assert got["item"] == "pifinder-src-0.0.1"


def test_upgrade_progress_full_card(sys_utils, tmp_path, monkeypatch):
    status = tmp_path / "status"
    monkeypatch.setattr(sys_utils, "UPGRADE_STATUS_FILE", status)
    monkeypatch.setattr(sys_utils, "_upgrade_service_state", lambda: "failed")
    status.write_text("nospace 900 100")
    got = sys_utils.get_upgrade_progress()
    assert (got["phase"], got["total"], got["done"]) == ("nospace", 900, 100)
    status.write_text("nospace")
    assert sys_utils.get_upgrade_progress()["phase"] == "nospace"


def test_upgrade_progress_freeing(sys_utils, tmp_path, monkeypatch):
    status = tmp_path / "status"
    monkeypatch.setattr(sys_utils, "UPGRADE_STATUS_FILE", status)
    monkeypatch.setattr(sys_utils, "_upgrade_service_state", lambda: "activating")
    for phase in ("freeing", "cleaning"):
        status.write_text(phase)
        got = sys_utils.get_upgrade_progress()
        assert (got["phase"], got["total"]) == (phase, 0)
        status.write_text(f"{phase} 90/300")
        got = sys_utils.get_upgrade_progress()
        assert (got["phase"], got["total"], got["percent"]) == (phase, 300, 30)
    # A stale status of a service that stopped is a failure.
    monkeypatch.setattr(sys_utils, "_upgrade_service_state", lambda: "failed")
    assert sys_utils.get_upgrade_progress()["phase"] == "failed"


def test_rollback_list_shows_the_boot_default_only_on_request(sys_utils, tmp_path):
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    for gen in (1, 2):
        store = tmp_path / f"store-{gen}-nixos-system-pifinder-26.05"
        store.mkdir()
        (profiles / f"system-{gen}-link").symlink_to(store)
    (profiles / "system").symlink_to(profiles / "system-2-link")
    kwargs = {
        "profile_dir": profiles,
        "labels_file": tmp_path / "labels.json",
        "ledger": tmp_path / "ledger",
    }

    plain = sys_utils.list_rollback_targets(**kwargs)
    assert [e["subtitle"].split(" ·")[0] for e in plain] == ["gen 1"]
    assert plain[0]["default"] is False

    full = sys_utils.list_rollback_targets(include_default=True, **kwargs)
    assert [e["default"] for e in full] == [True, False]
    assert full[0]["subtitle"].startswith("boots now · gen 2")


def test_upgrade_progress_checking_and_patching(sys_utils, tmp_path, monkeypatch):
    status = tmp_path / "status"
    monkeypatch.setattr(sys_utils, "UPGRADE_STATUS_FILE", status)
    monkeypatch.setattr(sys_utils, "_upgrade_service_state", lambda: "activating")
    status.write_text("checking")
    assert sys_utils.get_upgrade_progress()["phase"] == "checking"
    status.write_text("checking 400/1600")
    p = sys_utils.get_upgrade_progress()
    assert (p["phase"], p["done"], p["total"], p["unit"], p["percent"]) == (
        "checking",
        400,
        1600,
        "paths",
        25,
    )
    status.write_text("checking x/y")
    assert sys_utils.get_upgrade_progress()["total"] == 0
    status.write_text("patching 3/12")
    p = sys_utils.get_upgrade_progress()
    assert (p["phase"], p["done"], p["total"], p["unit"], p["percent"]) == (
        "patching",
        3,
        12,
        "paths",
        25,
    )
    status.write_text("patching waiting 5/12")
    p = sys_utils.get_upgrade_progress()
    assert (p["phase"], p["step"], p["done"], p["total"]) == (
        "patching",
        "waiting",
        5,
        12,
    )
    status.write_text("patching applying 2/4")
    p = sys_utils.get_upgrade_progress()
    assert (p["step"], p["done"], p["total"], p["percent"]) == (
        "applying",
        2,
        4,
        50,
    )


@pytest.mark.parametrize("returncode, expected", [(0, True), (1, False)])
def test_switch_camera_returns_the_script_result(
    sys_utils, monkeypatch, returncode, expected
):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, returncode, "", "Unknown camera")

    monkeypatch.setattr(sys_utils, "_run", fake_run)

    assert sys_utils.switch_cam_imx296() is expected
    assert calls == [["sudo", "pifinder-switch-camera", "imx296"]]
