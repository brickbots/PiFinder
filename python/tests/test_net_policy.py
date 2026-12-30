import importlib
import sys
import types
from unittest.mock import MagicMock

import pytest

import PiFinder
from PiFinder.net_policy_core import (
    AP_DOWN,
    AP_UP,
    CLIENT_RETRY_SECONDS,
    GRACE_SECONDS,
    SCAN,
    SCAN_WAIT_SECONDS,
    PolicyState,
    Snapshot,
    decide,
)


def _snap(**overrides):
    snap = Snapshot(
        forced_ap=False,
        eth_connected=False,
        wifi_client_active=False,
        ap_active=False,
        ap_stations=0,
    )
    for key, value in overrides.items():
        setattr(snap, key, value)
    return snap


@pytest.mark.unit
class TestForcedAp:
    def test_brings_ap_up(self):
        state = PolicyState(scan_ready=True)
        assert decide(_snap(forced_ap=True), state, 100.0) == AP_UP

    def test_noop_when_already_up(self):
        snap = _snap(forced_ap=True, ap_active=True)
        assert decide(snap, PolicyState(), 100.0) is None

    def test_forced_ap_wins_over_ethernet(self):
        snap = _snap(forced_ap=True, eth_connected=True, ap_active=True)
        assert decide(snap, PolicyState(), 100.0) is None


@pytest.mark.unit
class TestWiredPriority:
    def test_ap_dropped_when_wired(self):
        snap = _snap(eth_connected=True, ap_active=True)
        assert decide(snap, PolicyState(), 100.0) == AP_DOWN

    def test_noop_when_wired_and_no_ap(self):
        assert decide(_snap(eth_connected=True), PolicyState(), 100.0) is None

    def test_wired_resets_grace_timer(self):
        state = PolicyState(disconnected_since=50.0)
        decide(_snap(eth_connected=True), state, 100.0)
        assert state.disconnected_since is None


@pytest.mark.unit
class TestWifiClient:
    def test_noop_when_client_connected(self):
        snap = _snap(wifi_client_active=True)
        assert decide(snap, PolicyState(), 100.0) is None

    def test_client_resets_grace_timer(self):
        state = PolicyState(disconnected_since=50.0)
        decide(_snap(wifi_client_active=True), state, 100.0)
        assert state.disconnected_since is None


@pytest.mark.unit
class TestGraceFallback:
    def test_no_immediate_ap(self):
        state = PolicyState()
        assert decide(_snap(), state, 100.0) is None
        assert state.disconnected_since == 100.0

    def test_ap_up_after_grace(self):
        state = PolicyState(scan_ready=True)
        decide(_snap(), state, 100.0)
        assert decide(_snap(), state, 100.0 + GRACE_SECONDS) == AP_UP

    def test_no_ap_before_grace(self):
        state = PolicyState()
        decide(_snap(), state, 100.0)
        assert decide(_snap(), state, 100.0 + GRACE_SECONDS - 1) is None

    def test_reconnect_within_grace_cancels_fallback(self):
        state = PolicyState()
        decide(_snap(), state, 100.0)
        decide(_snap(wifi_client_active=True), state, 110.0)
        # Disconnect again much later: the grace clock must restart.
        assert decide(_snap(), state, 500.0) is None
        assert state.disconnected_since == 500.0


@pytest.mark.unit
class TestIdleApClientRetry:
    def _aged_state(self, now):
        """State as it looks after the AP has been up for a while."""
        return PolicyState(
            last_client_retry=now - CLIENT_RETRY_SECONDS, scan_ready=True
        )

    def test_idle_ap_retries_client(self):
        now = 1000.0
        snap = _snap(ap_active=True, ap_stations=0)
        assert decide(snap, self._aged_state(now), now) == AP_DOWN

    def test_occupied_ap_never_dropped(self):
        now = 1000.0
        snap = _snap(ap_active=True, ap_stations=2)
        assert decide(snap, self._aged_state(now), now) is None

    def test_no_retry_before_interval(self):
        now = 1000.0
        state = PolicyState(last_client_retry=now - CLIENT_RETRY_SECONDS + 5)
        assert decide(_snap(ap_active=True), state, now) is None

    def test_first_observation_arms_but_does_not_retry(self):
        # An externally-activated AP (e.g. at boot) must not be dropped on
        # the daemon's first look; the retry clock starts then.
        state = PolicyState()
        assert decide(_snap(ap_active=True), state, 1000.0) is None
        assert state.last_client_retry == 1000.0

    def test_retry_then_fallback_restores_ap(self):
        # Full cycle: idle AP dropped for a retry, no client appears,
        # grace expires, AP comes back.
        now = 1000.0
        state = self._aged_state(now)
        assert decide(_snap(ap_active=True, ap_stations=0), state, now) == AP_DOWN
        assert decide(_snap(), state, now + GRACE_SECONDS) == AP_UP

    def test_retry_then_client_joins(self):
        now = 1000.0
        state = self._aged_state(now)
        assert decide(_snap(ap_active=True, ap_stations=0), state, now) == AP_DOWN
        assert decide(_snap(wifi_client_active=True), state, now + 10) is None
        assert state.disconnected_since is None


@pytest.mark.unit
class TestScanBeforeFirstAp:
    """NetworkManager does not scan while the AP is up."""

    def test_forced_ap_scans_first_and_waits(self):
        state = PolicyState()
        snap = _snap(forced_ap=True)
        assert decide(snap, state, 100.0) == SCAN
        assert decide(snap, state, 100.0 + SCAN_WAIT_SECONDS - 1) is None
        assert decide(snap, state, 100.0 + SCAN_WAIT_SECONDS) == AP_UP
        assert state.scan_ready

    def test_a_saved_scan_ends_the_wait(self):
        state = PolicyState()
        assert decide(_snap(forced_ap=True), state, 100.0) == SCAN
        state.scan_ready = True
        assert decide(_snap(forced_ap=True), state, 101.0) == AP_UP

    def test_grace_scans_first_and_keeps_the_grace_clock(self):
        state = PolicyState()
        decide(_snap(), state, 100.0)
        assert decide(_snap(), state, 100.0 + GRACE_SECONDS) == SCAN
        assert state.disconnected_since == 100.0
        later = 100.0 + GRACE_SECONDS + SCAN_WAIT_SECONDS
        assert decide(_snap(), state, later) == AP_UP
        assert state.disconnected_since is None
        assert state.last_client_retry == later

    def test_a_connection_during_the_wait_stops_the_ap(self):
        state = PolicyState()
        decide(_snap(), state, 100.0)
        assert decide(_snap(), state, 100.0 + GRACE_SECONDS) == SCAN
        later = 100.0 + GRACE_SECONDS + SCAN_WAIT_SECONDS
        assert decide(_snap(wifi_client_active=True), state, later) is None
        assert decide(_snap(eth_connected=True), state, later) is None

    def test_only_one_scan_for_each_boot(self):
        state = PolicyState()
        snap = _snap(forced_ap=True)
        decide(snap, state, 100.0)
        decide(snap, state, 100.0 + SCAN_WAIT_SECONDS)
        assert decide(snap, state, 500.0) == AP_UP

    @pytest.mark.parametrize(
        "connected",
        [{"eth_connected": True}, {"wifi_client_active": True}],
    )
    def test_connectivity_during_scan_wait_resets_scan_requested_at(self, connected):
        state = PolicyState()
        decide(_snap(), state, 100.0)
        assert decide(_snap(), state, 100.0 + GRACE_SECONDS) == SCAN
        assert state.scan_requested_at == 100.0 + GRACE_SECONDS

        # Connectivity arrives before any scan finished.
        assert decide(_snap(**connected), state, 100.0 + GRACE_SECONDS + 2) is None
        assert state.scan_requested_at is None
        assert not state.scan_ready

        # Later connectivity drops: after grace, a fresh scan must run instead
        # of immediately treating the stale scan_requested_at as expired.
        assert decide(_snap(), state, 500.0) is None
        assert decide(_snap(), state, 500.0 + GRACE_SECONDS) == SCAN
        assert state.scan_requested_at == 500.0 + GRACE_SECONDS


class _FakeGLibError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class _FakeBytes:
    def __init__(self, data: bytes):
        self._data = data

    def get_data(self) -> bytes:
        return self._data


class _FakeAP:
    def __init__(self, ssid: bytes, strength: int, mode: int, rsn_flags: int = 0):
        self._ssid = _FakeBytes(ssid)
        self._strength = strength
        self._mode = mode
        self._rsn_flags = rsn_flags

    def get_ssid(self):
        return self._ssid

    def get_strength(self) -> int:
        return self._strength

    def get_mode(self) -> int:
        return self._mode

    def get_flags(self) -> int:
        return 0

    def get_wpa_flags(self) -> int:
        return 0

    def get_rsn_flags(self) -> int:
        return self._rsn_flags


class _FakeWifiDevice:
    def __init__(self, dev_type, last_scan=-1, aps=None):
        self._type = dev_type
        self.last_scan = last_scan
        self.aps = list(aps or [])
        self.scan_error = None
        self.scan_requests = []

    def connect(self, *_args):
        return 1

    def get_device_type(self):
        return self._type

    def get_iface(self):
        return "wlan0"

    def get_last_scan(self):
        return self.last_scan

    def get_access_points(self):
        return list(self.aps)

    def request_scan_async(self, cancellable, callback, user_data):
        self.scan_requests.append((cancellable, callback, user_data))

    def request_scan_finish(self, _result):
        if self.scan_error is not None:
            raise self.scan_error
        return True


class _FakeClient:
    def __init__(self, devices=None):
        self.devices = list(devices or [])
        self.active = []
        self.connections = []

    def connect(self, *_args):
        return 1

    def get_devices(self):
        return list(self.devices)

    def get_active_connections(self):
        return list(self.active)

    def get_connections(self):
        return list(self.connections)


@pytest.fixture
def net_policy_mod(monkeypatch):
    """Import PiFinder.net_policy with stub GLib and NM modules."""
    gi = types.ModuleType("gi")
    gi.require_version = lambda *_args: None
    repository = types.ModuleType("gi.repository")

    glib = types.SimpleNamespace(
        Error=_FakeGLibError,
        timeout_add_seconds=MagicMock(return_value=1),
        idle_add=MagicMock(return_value=1),
        source_remove=MagicMock(),
    )
    nm = types.SimpleNamespace(
        Client=MagicMock(name="NM.Client"),
        Device=object,
        ActiveConnection=object,
        DeviceType=types.SimpleNamespace(WIFI=2, ETHERNET=1),
        ActiveConnectionState=types.SimpleNamespace(ACTIVATED=2),
    )
    setattr(
        nm,
        "80211Mode",
        types.SimpleNamespace(UNKNOWN=0, ADHOC=1, INFRA=2, AP=3, MESH=4),
    )
    repository.GLib = glib
    repository.NM = nm
    gi.repository = repository

    monkeypatch.setitem(sys.modules, "gi", gi)
    monkeypatch.setitem(sys.modules, "gi.repository", repository)

    had_attr = hasattr(PiFinder, "net_policy")
    old_attr = getattr(PiFinder, "net_policy", None)
    old_module = sys.modules.pop("PiFinder.net_policy", None)
    try:
        yield importlib.import_module("PiFinder.net_policy")
    finally:
        sys.modules.pop("PiFinder.net_policy", None)
        if old_module is not None:
            sys.modules["PiFinder.net_policy"] = old_module
        if had_attr:
            PiFinder.net_policy = old_attr
        elif hasattr(PiFinder, "net_policy"):
            del PiFinder.net_policy


@pytest.mark.unit
class TestNetPolicyDaemon:
    def _make_daemon(self, mod, monkeypatch, devices=None, forced_ap=False):
        client = _FakeClient(devices=devices)
        mod.NM.Client.new.return_value = client
        monkeypatch.setattr(mod, "_read_forced_ap", lambda: forced_ap)
        daemon = mod.NetPolicyDaemon()
        return daemon, client

    def test_scan_error_without_cached_scan_keeps_waiting(
        self, net_policy_mod, monkeypatch
    ):
        dev = _FakeWifiDevice(net_policy_mod.NM.DeviceType.WIFI, last_scan=-1)
        dev.scan_error = _FakeGLibError("Scanning not allowed right now")
        daemon, _ = self._make_daemon(
            net_policy_mod, monkeypatch, devices=[dev], forced_ap=True
        )
        assert len(dev.scan_requests) == 1
        assert not daemon._state.scan_ready

        daemon._on_scan_requested(dev, object(), None)
        assert not daemon._state.scan_ready

    def test_scan_error_with_cached_scan_saves_and_sets_ready(
        self, net_policy_mod, monkeypatch
    ):
        saved = []
        monkeypatch.setattr(
            net_policy_mod.wifi_scan, "save", lambda nets: saved.append(nets)
        )
        mode = getattr(net_policy_mod.NM, "80211Mode")
        dev = _FakeWifiDevice(
            net_policy_mod.NM.DeviceType.WIFI,
            last_scan=-1,
            aps=[_FakeAP(b"Home", 80, mode.INFRA)],
        )
        dev.scan_error = _FakeGLibError("Already scanning")
        daemon, _ = self._make_daemon(
            net_policy_mod, monkeypatch, devices=[dev], forced_ap=True
        )
        # NM now has a cached scan by the time request_scan_finish errors.
        dev.last_scan = 12345
        daemon._on_scan_requested(dev, object(), None)
        assert daemon._state.scan_ready
        assert saved == [
            [
                {
                    "ssid": "Home",
                    "ssid_hex": b"Home".hex(),
                    "signal": 80,
                    "password": False,
                }
            ]
        ]

    def test_request_scan_without_wifi_device_waits_for_timeout(
        self, net_policy_mod, monkeypatch
    ):
        daemon, _ = self._make_daemon(
            net_policy_mod, monkeypatch, devices=[], forced_ap=True
        )
        assert not daemon._state.scan_ready
        timeout_calls = net_policy_mod.GLib.timeout_add_seconds.call_args_list
        assert any(
            call.args == (SCAN_WAIT_SECONDS + 1, daemon._evaluate_once)
            for call in timeout_calls
        )

    def test_save_scan_skips_adhoc_and_non_infra_access_points(
        self, net_policy_mod, monkeypatch
    ):
        saved = []
        monkeypatch.setattr(
            net_policy_mod.wifi_scan, "save", lambda nets: saved.append(nets)
        )
        mode = getattr(net_policy_mod.NM, "80211Mode")
        dev = _FakeWifiDevice(
            net_policy_mod.NM.DeviceType.WIFI,
            last_scan=100,
            aps=[
                _FakeAP(b"Home", 75, mode.INFRA),
                _FakeAP(b"AdHocPeer", 90, mode.ADHOC),
                _FakeAP(b"MeshNet", 85, mode.MESH),
                _FakeAP(b"UnknownMode", 80, mode.UNKNOWN),
            ],
        )
        daemon, _ = self._make_daemon(net_policy_mod, monkeypatch, devices=[dev])
        saved.clear()
        assert daemon._save_scan(dev) is True
        assert saved == [
            [
                {
                    "ssid": "Home",
                    "ssid_hex": b"Home".hex(),
                    "signal": 75,
                    "password": False,
                }
            ]
        ]
