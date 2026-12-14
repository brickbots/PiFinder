"""
The WiFi networks that the PiFinder saw in its last scan.

NetworkManager does not scan while the access point is up. The network policy
daemon (net_policy.py) saves each scan to SCAN_FILE while the access point is
down. The Network page of the web interface reads it, so that the user can
select the home network in AP mode. No NetworkManager dependency here.
"""

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Iterable, List, Optional, Tuple, TypedDict

SCAN_FILE = Path("/run/pifinder/wifi-scan.json")


class SeenNetwork(TypedDict):
    ssid: str
    signal: int  # 0 to 100
    secure: bool


class Scan(TypedDict):
    time: float  # time.time() of the scan
    networks: List[SeenNetwork]


def seen_networks(
    access_points: Iterable[Tuple[Optional[bytes], int, bool]],
) -> List[SeenNetwork]:
    """
    (SSID, signal, secure) of each access point, to one entry for each name,
    strongest first. Hidden networks (no name) are left out.
    """
    best: dict = {}
    for ssid_bytes, signal, secure in access_points:
        ssid = (ssid_bytes or b"").decode("utf-8", "replace")
        if not ssid.strip("\0 "):
            continue
        if ssid not in best or signal > best[ssid]["signal"]:
            best[ssid] = SeenNetwork(ssid=ssid, signal=int(signal), secure=secure)
    return sorted(best.values(), key=lambda n: (-n["signal"], n["ssid"].lower()))


def save(networks: List[SeenNetwork], path: Path = SCAN_FILE) -> None:
    """Replaces the file in one step, so that a reader never sees half of it."""
    scan = Scan(time=time.time(), networks=networks)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(scan, f)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except OSError:
        Path(tmp).unlink(missing_ok=True)
        raise


def load(path: Path = SCAN_FILE) -> Optional[Scan]:
    """The last scan, or None if there is none or the file is not valid."""
    try:
        scan = json.loads(path.read_text())
        networks = [
            SeenNetwork(
                ssid=str(n["ssid"]), signal=int(n["signal"]), secure=bool(n["secure"])
            )
            for n in scan["networks"]
        ]
        return Scan(time=float(scan["time"]), networks=networks)
    except (OSError, ValueError, KeyError, TypeError):
        return None
