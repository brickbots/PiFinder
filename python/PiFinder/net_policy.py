"""Network policy daemon: wired -> wifi client -> access point.

Event-driven via NetworkManager's GObject API (libnm) — the same API
sys_utils uses — plus a slow tick for the time-based rules. Replaces the
nmcli-parsing shell fallback, whose "wifi connected" check matched the AP
itself, so once the AP was up nothing ever retried the client network.

The decision logic lives in net_policy_core (pure, unit-tested); this module
only observes NetworkManager and executes the returned actions.
"""

from __future__ import annotations

import logging
import os
import subprocess
import time
from pathlib import Path
from typing import Optional

import gi

gi.require_version("NM", "1.0")
from gi.repository import GLib, NM  # noqa: E402

from PiFinder import wifi_scan  # noqa: E402
from PiFinder.net_policy_core import (  # noqa: E402
    AP_DOWN,
    AP_UP,
    SCAN,
    SCAN_WAIT_SECONDS,
    PolicyState,
    Snapshot,
    decide,
)

logger = logging.getLogger("NetPolicy")

AP_CONNECTION_NAME = "PiFinder-AP"
WIFI_MODE_FILE = (
    Path(os.environ.get("PIFINDER_DATA", "/home/pifinder/PiFinder_data")) / "wifi_mode"
)

# Safety-net re-evaluation cadence; NM signals are the primary trigger.
TICK_SECONDS = 10
# Collapse bursts of NM signals into one evaluation.
DEBOUNCE_SECONDS = 2
# NM80211Mode is exposed by PyGObject as "80211Mode" (not a valid Python
# identifier; its INFRA member has value 2).
_NM_80211_MODE = getattr(NM, "80211Mode", None)
WIFI_MODE_INFRA = _NM_80211_MODE.INFRA if _NM_80211_MODE is not None else 2


def _read_forced_ap() -> bool:
    try:
        return WIFI_MODE_FILE.read_text().strip() == "AP"
    except OSError:
        return False


def _count_ap_stations(iface: str) -> int:
    """Associated stations on the AP interface, via `iw` (libnm has no API
    for AP client lists). Errs toward "occupied" so a counting failure never
    causes the retry logic to yank a possibly-used AP."""
    try:
        out = subprocess.run(
            ["iw", "dev", iface, "station", "dump"],
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return 1
    return sum(1 for line in out.splitlines() if line.startswith("Station"))


class NetPolicyDaemon:
    def __init__(self) -> None:
        self._client = NM.Client.new(None)
        self._state = PolicyState()
        self._debounce_id: Optional[int] = None

        self._client.connect("notify::active-connections", self._on_change)
        self._client.connect("device-added", self._on_device_added)
        self._client.connect("device-removed", self._on_change)
        for dev in self._client.get_devices():
            self._hook_device(dev)
        # Save a scan from before the daemon started at once. It can be old,
        # so the first AP still waits for a new scan.
        wifi = self._wifi_device()
        if wifi is not None:
            self._save_scan(wifi)

        GLib.timeout_add_seconds(TICK_SECONDS, self._on_tick)
        self._evaluate()

    # -- NM signal plumbing --------------------------------------------------

    def _hook_device(self, dev: NM.Device) -> None:
        dev.connect("state-changed", self._on_change)
        if dev.get_device_type() == NM.DeviceType.WIFI:
            dev.connect("notify::last-scan", self._on_scan)

    def _on_scan(self, dev, _pspec) -> None:
        # libnm can send this notification before it updates the list of
        # access points. The idle callback runs after the pending updates.
        GLib.idle_add(self._on_scan_idle, dev)

    def _on_scan_idle(self, dev) -> bool:
        if self._save_scan(dev):
            self._set_scan_ready()
        return False  # one-shot

    def _on_device_added(self, _client, dev) -> None:
        self._hook_device(dev)
        self._schedule_evaluate()

    def _on_change(self, *_args) -> None:
        self._schedule_evaluate()

    def _on_tick(self) -> bool:
        self._evaluate()
        return True  # keep the tick alive

    def _schedule_evaluate(self) -> None:
        if self._debounce_id is not None:
            GLib.source_remove(self._debounce_id)
        self._debounce_id = GLib.timeout_add_seconds(
            DEBOUNCE_SECONDS, self._debounced_evaluate
        )

    def _debounced_evaluate(self) -> bool:
        self._debounce_id = None
        self._evaluate()
        return False  # one-shot

    # -- state observation ---------------------------------------------------

    def _active_ap(self) -> Optional[NM.ActiveConnection]:
        """The AP connection, also while it activates or deactivates."""
        for ac in self._client.get_active_connections():
            if ac.get_id() == AP_CONNECTION_NAME:
                return ac
        return None

    def _wifi_device(self) -> Optional[NM.Device]:
        for dev in self._client.get_devices():
            if dev.get_device_type() == NM.DeviceType.WIFI:
                return dev
        return None

    def _wifi_iface(self) -> Optional[str]:
        dev = self._wifi_device()
        return dev.get_iface() if dev is not None else None

    def _snapshot(self) -> Snapshot:
        eth_connected = False
        wifi_client_active = False
        ap_active = False

        for ac in self._client.get_active_connections():
            if ac.get_state() != NM.ActiveConnectionState.ACTIVATED:
                continue
            conn_type = ac.get_connection_type()
            if conn_type == "802-3-ethernet":
                eth_connected = True
            elif conn_type == "802-11-wireless":
                if ac.get_id() == AP_CONNECTION_NAME:
                    ap_active = True
                else:
                    wifi_client_active = True

        ap_stations = 0
        if ap_active:
            iface = self._wifi_iface()
            ap_stations = _count_ap_stations(iface) if iface else 1

        return Snapshot(
            forced_ap=_read_forced_ap(),
            eth_connected=eth_connected,
            wifi_client_active=wifi_client_active,
            ap_active=ap_active,
            ap_stations=ap_stations,
        )

    # -- actions ---------------------------------------------------------------

    def _evaluate(self) -> None:
        snap = self._snapshot()
        action = decide(snap, self._state, time.monotonic())
        if action == AP_UP:
            logger.info("no connectivity after grace period — bringing AP up")
            self._ap_up()
        elif action == SCAN:
            self._request_scan()
        elif action == AP_DOWN:
            reason = (
                "wired connectivity present"
                if snap.eth_connected
                else ("idle AP — retrying client network")
            )
            logger.info("%s — bringing AP down", reason)
            self._ap_down()

    # -- WiFi scan for the Network page --------------------------------------

    def _save_scan(self, dev: NM.Device) -> bool:
        """Saves the networks of the last scan. False if there is none."""
        # -1: no scan yet. In AP mode, NetworkManager does not scan and the
        # list of access points is not valid.
        if dev.get_last_scan() <= 0 or self._active_ap() is not None:
            return False
        access_points = []
        for ap in dev.get_access_points():
            # Only infrastructure APs can be joined by our saved profiles
            # (which set 802-11-wireless.mode = infrastructure); skip Ad-Hoc.
            if ap.get_mode() != WIFI_MODE_INFRA:
                continue
            ssid = ap.get_ssid()
            access_points.append(
                (
                    ssid.get_data() if ssid else None,
                    ap.get_strength(),
                    int(ap.get_flags()),
                    int(ap.get_wpa_flags()),
                    int(ap.get_rsn_flags()),
                )
            )
        try:
            wifi_scan.save(wifi_scan.seen_networks(access_points))
        except OSError as e:
            logger.warning("could not save the WiFi scan: %s", e)
            return False
        return True

    def _set_scan_ready(self) -> None:
        """The first AP of a boot can come up. decide() makes the check."""
        if not self._state.scan_ready:
            self._state.scan_ready = True
            self._evaluate()

    def _request_scan(self) -> None:
        dev = self._wifi_device()
        if dev is None:
            logger.info("no WiFi device yet; waiting before the AP comes up")
            # Let device-added / notify::last-scan or the SCAN_WAIT_SECONDS
            # timeout finish the wait instead of giving up at once.
            GLib.timeout_add_seconds(SCAN_WAIT_SECONDS + 1, self._evaluate_once)
            return
        logger.info("scanning for WiFi networks before the AP comes up")
        dev.request_scan_async(None, self._on_scan_requested, None)
        # decide() gives AP_UP when the wait is over. +1: the timer is not exact.
        GLib.timeout_add_seconds(SCAN_WAIT_SECONDS + 1, self._evaluate_once)

    def _on_scan_requested(self, dev, result, _data) -> None:
        try:
            dev.request_scan_finish(result)
        except GLib.Error as e:
            # NetworkManager refuses a scan, for example while it connects or
            # while a scan is already running. If NM already has a scan, save
            # it and move on; otherwise keep waiting for notify::last-scan or
            # the SCAN_WAIT_SECONDS timeout.
            logger.warning("WiFi scan request failed: %s", e.message)
            if self._save_scan(dev):
                self._set_scan_ready()

    def _evaluate_once(self) -> bool:
        self._evaluate()
        return False  # one-shot

    def _ap_up(self) -> None:
        conn = None
        for c in self._client.get_connections():
            if c.get_id() == AP_CONNECTION_NAME:
                conn = c
                break
        if conn is None:
            logger.error("AP connection %r not found", AP_CONNECTION_NAME)
            return
        self._client.activate_connection_async(
            conn, None, None, None, self._on_action_done, "activate"
        )

    def _ap_down(self) -> None:
        ac = self._active_ap()
        if ac is not None:
            self._client.deactivate_connection_async(
                ac, None, self._on_action_done, "deactivate"
            )

    def _on_action_done(self, client, result, verb) -> None:
        try:
            if verb == "activate":
                client.activate_connection_finish(result)
            else:
                client.deactivate_connection_finish(result)
        except GLib.Error as e:
            logger.warning("AP %s failed: %s", verb, e.message)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")
    NetPolicyDaemon()
    GLib.MainLoop().run()


if __name__ == "__main__":
    main()
