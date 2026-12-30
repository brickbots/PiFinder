"""
The WiFi networks that the PiFinder saw in its last scan.

NetworkManager does not scan while the access point is up. The network policy
daemon (net_policy.py) saves each scan to SCAN_FILE while the access point is
down. The Network page of the web interface reads it, so that the user can
select the home network in AP mode. No NetworkManager dependency here.
"""

import json
import math
import os
import tempfile
import time
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple, TypedDict

from PiFinder import wifi_spec

SCAN_FILE = Path("/run/pifinder-net-policy/wifi-scan.json")

# The flags of an access point in NetworkManager (NM80211ApFlags and
# NM80211ApSecurityFlags).
AP_FLAGS_PRIVACY = 0x1
CIPHER_MASK = 0xFF
KEY_MGMT_PSK = 0x100
# The open part of an OWE transition network. A device without OWE joins it
# as an open network.
KEY_MGMT_OWE_TM = 0x1000


class SeenNetwork(TypedDict):
    ssid: str  # the name to show (wifi_spec.ssid_text)
    ssid_hex: str  # the bytes of the name
    signal: int  # 0 to 100
    password: bool  # True: WPA password, False: open


class Scan(TypedDict):
    # time.monotonic() of the scan. The Pi has no real-time clock, so the wall
    # clock can jump after the scan. SCAN_FILE is in /run, so it is deleted at
    # each boot, and the monotonic clock is valid for its full life.
    time: float
    networks: List[SeenNetwork]


# (SSID, signal, flags, WPA flags, RSN flags) of an access point.
AccessPoint = Tuple[Optional[bytes], int, int, int, int]


def needs_password(flags: int, wpa_flags: int, rsn_flags: int) -> Optional[bool]:
    """
    True for a WPA password network, False for an open network. None for a
    network that the PiFinder cannot save: WEP, WPA3 only, Enterprise or OWE.
    """
    key_mgmt = (wpa_flags | rsn_flags) & ~CIPHER_MASK & ~KEY_MGMT_OWE_TM
    if key_mgmt & KEY_MGMT_PSK:
        return True
    if key_mgmt or flags & AP_FLAGS_PRIVACY:
        return None
    return False


def seen_networks(access_points: Iterable[AccessPoint]) -> List[SeenNetwork]:
    """
    One entry for each SSID, strongest first. Hidden networks and networks
    that the PiFinder cannot save are left out.
    """
    best: Dict[bytes, SeenNetwork] = {}
    for ssid, signal, flags, wpa_flags, rsn_flags in access_points:
        if ssid is None or wifi_spec.is_hidden_ssid(ssid):
            continue
        if not wifi_spec.is_valid_ssid(ssid):
            continue
        password = needs_password(flags, wpa_flags, rsn_flags)
        if password is None:
            continue
        if ssid not in best or signal > best[ssid]["signal"]:
            best[ssid] = SeenNetwork(
                ssid=wifi_spec.ssid_text(ssid),
                ssid_hex=ssid.hex(),
                signal=int(signal),
                password=password,
            )
    return sorted(best.values(), key=lambda n: (-n["signal"], n["ssid"].lower()))


def save(networks: List[SeenNetwork], path: Path = SCAN_FILE) -> None:
    """Replaces the file in one step, so that a reader never sees half of it."""
    scan = Scan(time=time.monotonic(), networks=networks)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(scan, f)
            os.fchmod(f.fileno(), 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def load(path: Path = SCAN_FILE) -> Optional[Scan]:
    """The last scan, or None if there is none or the file is not valid."""
    try:
        scan = json.loads(path.read_text())
        scan_time = float(scan["time"])
        if not math.isfinite(scan_time):
            return None
        networks = []
        for n in scan["networks"]:
            ssid = bytes.fromhex(str(n["ssid_hex"]))
            if wifi_spec.is_hidden_ssid(ssid) or not wifi_spec.is_valid_ssid(ssid):
                return None
            networks.append(
                SeenNetwork(
                    ssid=wifi_spec.ssid_text(ssid),
                    ssid_hex=ssid.hex(),
                    signal=int(n["signal"]),
                    password=bool(n["password"]),
                )
            )
        return Scan(time=scan_time, networks=networks)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def age_minutes(scan: Scan) -> int:
    """The full minutes since the scan."""
    return int(max(0.0, time.monotonic() - scan["time"]) // 60)
