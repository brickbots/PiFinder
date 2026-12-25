"""
Completes the WiFi networks of a device that came from Pi OS (ADR 0039).

The migration on Pi OS converts wpa_supplicant.conf to NetworkManager
keyfiles. The converter of release 2.6.4 can get a network wrong: it cuts a
name and a password at the first '#', it escapes ';' and '\\' in a way that
NetworkManager does not read back, and it writes the name and the password
only. So this script writes each network again from the Pi OS files:

- It writes the WiFi country to <state>/wifi-country, which the
  pifinder-wifi-country service applies at each boot, and applies it now.
  Without the country the WiFi chip keeps its default region, which can leave
  out the channel of the network (for example 2.4 GHz channel 12 or 13 in
  Europe), and the network is not visible.
- It writes a keyfile for each network of wpa_supplicant.conf.
- It deletes the connections that the converter made for these networks, and
  the keyfiles that NetworkManager did not load.

pios_wifi.py reads the Pi OS files and makes each keyfile. wifi_spec.py has
the rules for a name and a password. nixos/pkgs/wifi-repair.nix finds the Pi
OS files and starts this script.

Exit code 0: the repair is done. Exit code 75: NetworkManager did not answer,
or no keyfile could be written, and the next start must try again.

Standard library only: the migration system runs it with a Python that has no
packages.
"""

import argparse
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Callable, Dict, List, NamedTuple, Optional, Sequence, Set, Tuple

from PiFinder import pios_wifi, wifi_spec

EXIT_RETRY = 75
NM_WAIT_SECONDS = 30
# The number of connections in one nmcli call.
_DELETE_GROUP = 200

_INT_LIST = re.compile(r"(?:\s*[0-9]{1,3}\s*;)+\s*")
_GLIB_ESCAPES = {"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\"}

Run = Callable[[Sequence[str]], Tuple[int, bytes]]
Log = Callable[[str], None]


def run_command(argv: Sequence[str]) -> Tuple[int, bytes]:
    """The exit code and the output of a command. 127 when it does not start."""
    env = dict(os.environ, LC_ALL="C")
    try:
        done = subprocess.run(
            list(argv),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            check=False,
        )
    except OSError:
        return 127, b""
    return done.returncode, done.stdout


def make_log(log_file: Optional[Path]) -> Log:
    """
    Each message goes to the output and to `log_file`. The journal of the
    migration system is in RAM only, and the file stays on the card.
    """

    def log(message: str) -> None:
        print(f"wifi-repair: {message}", flush=True)
        if log_file is None:
            return
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
        try:
            log_file.parent.mkdir(parents=True, exist_ok=True)
            with open(log_file, "a", encoding="utf-8", errors="replace") as out:
                out.write(f"{stamp} wifi-repair: {message}\n")
        except OSError:
            pass

    return log


class Keyfile(NamedTuple):
    """What the repair must know of a keyfile on the card."""

    uuid: str
    is_wifi: bool
    is_ap: bool
    ssid: Optional[bytes]  # None: no name, or a name that cannot be read


def _keyfile_ssid(value: str) -> Optional[bytes]:
    """
    The SSID of a keyfile, as NetworkManager reads it. Decimal numbers, each
    with a ';' after it, are the bytes. Each other value is the text of the
    name, in which NetworkManager writes a ';' as a backslash and a ';'.
    """
    if _INT_LIST.fullmatch(value):
        numbers = [int(n) for n in re.findall(r"[0-9]+", value)]
        if all(n <= 255 for n in numbers):
            return bytes(numbers)
    text = []
    chars = iter(value)
    for char in chars:
        if char == "\\":
            char = _GLIB_ESCAPES.get(next(chars, ""), "")
            if not char:
                return None
        text.append(char)
    name = "".join(text).replace("\\;", ";")
    return name.encode("utf-8", "surrogateescape") or None


def read_keyfile(data: bytes) -> Keyfile:
    values: Dict[Tuple[str, str], str] = {}
    section = ""
    for raw_line in data.decode("utf-8", "surrogateescape").split("\n"):
        line = raw_line.rstrip("\r").lstrip()
        if not line or line.startswith("#"):
            continue
        header = line.rstrip()
        if header.startswith("[") and header.endswith("]"):
            section = header[1:-1]
        elif "=" in line:
            key, value = line.split("=", 1)
            values.setdefault((section, key.rstrip()), value.lstrip())

    def wifi(key: str) -> str:
        return values.get(("wifi", key), values.get(("802-11-wireless", key), ""))

    return Keyfile(
        uuid=values.get(("connection", "uuid"), "").rstrip(),
        is_wifi=values.get(("connection", "type"), "").rstrip()
        in ("wifi", "802-11-wireless"),
        is_ap=wifi("mode").rstrip() == "ap",
        ssid=_keyfile_ssid(wifi("ssid")),
    )


def set_country(country: str, state: Path, run: Run, log: Log) -> None:
    state.mkdir(parents=True, exist_ok=True)
    (state / "wifi-country").write_text(f"{country}\n", encoding="ascii")
    if run(["iw", "reg", "set", country])[0] != 0:
        log(f"iw reg set {country} failed")
    log(f"WiFi country {country}")


def networkmanager_answers(
    run: Run, sleep: Callable[[float], None] = time.sleep
) -> bool:
    for _ in range(NM_WAIT_SECONDS):
        if run(["nmcli", "-t", "general", "status"])[0] == 0:
            return True
        sleep(1)
    return False


def loaded_uuids(run: Run) -> Set[str]:
    """The connections that NetworkManager has."""
    _, out = run(["nmcli", "-t", "-f", "UUID", "connection", "show"])
    return {line.strip() for line in out.decode("ascii", "replace").split("\n")} - {""}


def repair(
    wpa_conf: Path,
    hostapd_conf: Path,
    state: Path,
    connections: Path,
    log: Log,
    run: Run = run_command,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    wpa = wpa_conf.read_bytes() if wpa_conf.is_file() else None
    hostapd = hostapd_conf.read_bytes() if hostapd_conf.is_file() else b""

    country = pios_wifi.country(wpa or b"", hostapd)
    if country:
        set_country(country, state, run, log)
    if wpa is None:
        return 0

    networks = pios_wifi.client_networks(wpa, log)
    # A connection of the converter has the real name of a network, or the
    # name as release 2.6.4 read it.
    converted = {n.ssid for n in pios_wifi.parse(pios_wifi.decode(wpa))}
    converted.update(pios_wifi.ssids_of_2_6_4(wpa))

    # NetworkManager must be up to change its connections. Without its list
    # of connections, each keyfile on the card would count as not loaded.
    if not networkmanager_answers(run, sleep):
        log("NetworkManager does not answer; the next start tries again")
        return EXIT_RETRY
    loaded = loaded_uuids(run)

    # The client keyfiles on the card: a loaded one that came from a network
    # in the file, and each one that NetworkManager did not load (the
    # converter of release 2.6.4 escapes ';' and '\' in the name too).
    old: List[str] = []
    unread: List[Path] = []
    for path in sorted(connections.glob("*.nmconnection")):
        if not path.is_file():
            continue
        found = read_keyfile(path.read_bytes())
        if not found.is_wifi or found.is_ap:
            continue
        if found.uuid not in loaded:
            unread.append(path)
        elif found.ssid in converted:
            old.append(found.uuid)

    # Write the new keyfiles first. When not one can be written, the
    # converted networks stay.
    written: Dict[str, str] = {}
    for network in networks:
        name = wifi_spec.ssid_text(network.ssid)
        new_uuid = str(uuid.uuid4())
        try:
            fd = os.open(
                connections / f"{new_uuid}.nmconnection",
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
            )
            with os.fdopen(fd, "wb") as out:
                out.write(pios_wifi.keyfile(network, new_uuid))
        except OSError as exc:
            log(f"no keyfile for {name}: {exc}")
            continue
        written[new_uuid] = name
    if networks and not written:
        log(
            f"no keyfile could be written for {len(networks)} networks"
            f" in {connections}; the converted networks stay and the next"
            " start tries again"
        )
        return EXIT_RETRY

    for start in range(0, len(old), _DELETE_GROUP):
        group = old[start : start + _DELETE_GROUP]
        if run(["nmcli", "connection", "delete", *group])[0] != 0:
            log("could not delete the converted connections")
    for path in unread:
        try:
            path.unlink()
        except OSError as exc:
            log(f"could not remove {path.name}: {exc}")
    if run(["nmcli", "connection", "reload"])[0] != 0:
        log("NetworkManager did not read the keyfiles again")
    else:
        loaded = loaded_uuids(run)
        for new_uuid, name in written.items():
            if new_uuid not in loaded:
                log(f"NetworkManager refuses the network {name}")
    log(
        f"replaced {len(old)} converted connections and {len(unread)} unread"
        f" keyfiles with {len(written)} networks"
    )
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Complete the WiFi networks migrated from Pi OS."
    )
    parser.add_argument("--wpa-conf", required=True, type=Path)
    parser.add_argument("--hostapd-conf", required=True, type=Path)
    parser.add_argument(
        "--state", required=True, type=Path, help="Directory of the wifi-country file."
    )
    parser.add_argument(
        "--connections",
        required=True,
        type=Path,
        help="Directory of the NetworkManager keyfiles.",
    )
    parser.add_argument("--log", type=Path, help="File that gets each message.")
    args = parser.parse_args(argv)

    log = make_log(args.log)
    try:
        return repair(
            args.wpa_conf, args.hostapd_conf, args.state, args.connections, log
        )
    except Exception as exc:  # The log file must show why the repair stopped.
        log(f"the repair stopped: {exc!r}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
