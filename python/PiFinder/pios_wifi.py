"""
The WiFi client networks of Pi OS for the migration to NixOS: reads
wpa_supplicant.conf and hostapd.conf, and writes a NetworkManager keyfile for
each network.

The converter on Pi OS (nixos_migration_wifi.py) and the repair on NixOS
(wifi_repair.py) both use it, so the two read and write a network the same
way. The rules for a name and a password are in wifi_spec.py.

- A '#' in a quoted value is part of the value. A comment starts at the first
  '#' after the last double quote of a line. A line with fewer than 2 double
  quotes has its comment at the first '#'.
- A quoted ssid is the name. An ssid without quotes is the name in hexadecimal.
- A quoted psk is a passphrase. A psk without quotes is the key itself.

Standard library only: the migration system of NixOS runs it with a Python
that has no packages. The Python of Pi OS is 3.9.
"""

import re
import uuid
from typing import Callable, Dict, List, NamedTuple, Optional

from PiFinder import wifi_spec

_NETWORK_OPEN = re.compile(r"^\s*network\s*=\s*\{")
_NETWORK_CLOSE = re.compile(r"^\s*\}")
_KEY_VALUE = re.compile(r"^\s*([a-zA-Z0-9_]+)\s*=\s*(.*?)\s*$")
_HEX_BYTES = re.compile(r"(?:[0-9a-fA-F]{2})+")
_INTEGER = re.compile(r"-?[0-9]+")
_WPA_COUNTRY = re.compile(rb"^[ \t]*country=([A-Za-z]{2})", re.MULTILINE)
_HOSTAPD_COUNTRY = re.compile(rb"^[ \t]*country_code=([A-Za-z]{2})", re.MULTILINE)

# NetworkManager refuses a connection with a priority outside this range.
_PRIORITY_MIN = -999
_PRIORITY_MAX = 999


class WpaNetwork(NamedTuple):
    """One network block of wpa_supplicant.conf."""

    ssid: bytes
    # Bytes of the file that are not UTF-8 are surrogates (see decode).
    psk: Optional[str] = None
    hidden: bool = False  # scan_ssid=1
    key_mgmt: str = ""  # the list as in the file, for example "WPA-PSK SAE"
    priority: Optional[int] = None


def decode(data: bytes) -> str:
    """
    The text of wpa_supplicant.conf. This cannot fail. A byte order mark at
    the start is dropped. Bytes that are not UTF-8 become surrogates, and
    text.encode("utf-8", "surrogateescape") gives the same bytes back.
    """
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    return data.decode("utf-8", "surrogateescape")


def _without_comment(line: str) -> str:
    if line.lstrip().startswith("#"):
        return ""
    start = 0
    first = line.find('"')
    if first != -1:
        last = line.rfind('"')
        if last > first:
            start = last
    pos = line.find("#", start)
    return line if pos == -1 else line[:pos]


def _unquote(value: str) -> str:
    if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
        return value[1:-1]
    return value


def _ssid_bytes(value: str) -> bytes:
    if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
        value = value[1:-1]
    elif _HEX_BYTES.fullmatch(value):
        return bytes.fromhex(value)
    return value.encode("utf-8", "surrogateescape")


def parse(text: str, as_release_2_6_4: bool = False) -> List[WpaNetwork]:
    """
    Each network block that has a name, in the sequence of the file.

    `as_release_2_6_4` reads the file as the converter of release 2.6.4 did:
    a comment starts at the first '#' of a line, also in a quoted value.
    """
    found: List[WpaNetwork] = []
    in_network = False
    ssid = b""
    psk: Optional[str] = None
    hidden = False
    key_mgmt = ""
    priority: Optional[int] = None

    # wpa_supplicant ends a line at a line feed only.
    for raw_line in text.splitlines() if as_release_2_6_4 else text.split("\n"):
        if as_release_2_6_4:
            line = raw_line.split("#", 1)[0].strip()
        else:
            line = _without_comment(raw_line).strip()
        if not line:
            continue

        is_open = bool(_NETWORK_OPEN.match(line))
        if is_open or _NETWORK_CLOSE.match(line):
            if in_network and ssid and not is_open:
                found.append(WpaNetwork(ssid, psk, hidden, key_mgmt, priority))
            in_network = is_open
            ssid, psk, hidden, key_mgmt, priority = b"", None, False, "", None
            continue

        if not in_network:
            continue
        match = _KEY_VALUE.match(line)
        if not match:
            continue
        key, value = match.group(1), match.group(2)
        if key == "ssid":
            ssid = _ssid_bytes(value)
        elif key == "psk":
            psk = _unquote(value)
        elif key == "sae_password" and psk is None:
            psk = _unquote(value)
        elif key == "scan_ssid":
            hidden = value == "1"
        elif key == "key_mgmt":
            key_mgmt = value
        elif key == "priority" and _INTEGER.fullmatch(value):
            priority = int(value)

    return found


def uses_password(network: WpaNetwork) -> bool:
    """False for an open network."""
    return bool(network.psk) and "NONE" not in network.key_mgmt.split()


def is_sae_only(network: WpaNetwork) -> bool:
    """True for a network that permits WPA3 (SAE) and not WPA2."""
    kinds = network.key_mgmt.split()
    return "SAE" in kinds and "WPA-PSK" not in kinds


def client_networks(
    data: bytes, report: Callable[[str], None] = lambda message: None
) -> List[WpaNetwork]:
    """
    The client networks of wpa_supplicant.conf that a NetworkManager profile
    can hold, one for each name. When 2 blocks have the same name, the last
    one applies. `report` gets a line for each network that is left out, and
    for each password that is outside IEEE 802.11.

    A network with such a password stays: wpa_supplicant accepts some
    passwords that the standard does not, and Pi OS used them.
    """
    by_ssid: Dict[bytes, WpaNetwork] = {}
    for network in parse(decode(data)):
        name = wifi_spec.ssid_text(network.ssid)
        if wifi_spec.is_hidden_ssid(network.ssid):
            report("a network has a name of zero bytes only; it is left out")
            continue
        if not wifi_spec.is_valid_ssid(network.ssid):
            report(
                f"the name of the network {name} has {len(network.ssid)} bytes,"
                f" more than {wifi_spec.SSID_MAX_BYTES}; it is left out"
            )
            continue
        if (
            network.psk is not None
            and uses_password(network)
            and not is_sae_only(network)
            and not wifi_spec.is_valid_psk(network.psk)
        ):
            report(
                f"the password of the network {name} is not a WPA password"
                f" ({wifi_spec.PASSPHRASE_MIN} to {wifi_spec.PASSPHRASE_MAX} ASCII"
                f" characters, or {wifi_spec.PSK_HEX_DIGITS} hexadecimal digits);"
                " it stays as it is"
            )
        by_ssid[network.ssid] = network
    return list(by_ssid.values())


def ssids_of_2_6_4(data: bytes) -> List[bytes]:
    """The names of the networks as the converter of release 2.6.4 read them."""
    return [network.ssid for network in parse(decode(data), True)]


def country(wpa_conf: bytes = b"", hostapd_conf: bytes = b"") -> str:
    """
    The WiFi country of Pi OS as 2 capital letters, or "". It is country= in
    wpa_supplicant.conf, else country_code= in hostapd.conf.
    """
    match = _WPA_COUNTRY.search(wpa_conf) or _HOSTAPD_COUNTRY.search(hostapd_conf)
    return match.group(1).decode("ascii").upper() if match else ""


def ssid_to_bytelist(ssid: bytes) -> str:
    """
    The SSID as NetworkManager reads it for each value of a byte: decimal
    numbers, each with a ';' after it. NetworkManager takes other forms (for
    example hexadecimal) as the text of the name.
    """
    return "".join(f"{b};" for b in ssid)


def escape_keyfile_value(value: str) -> str:
    """
    A text value as NetworkManager reads it back.

    NetworkManager reads a keyfile with GLib. In a text value GLib reads `\\\\`
    as a backslash, and `\\s`, `\\t`, `\\n` and `\\r` as a space, a tab, a line
    feed and a carriage return. It drops the spaces at the start of a value,
    so a space there is written as `\\s`. A ';' gets no escape: GLib refuses
    `\\;` in a text value, and the value is then lost.
    """
    escaped = (
        value.replace("\\", "\\\\")
        .replace("\t", "\\t")
        .replace("\n", "\\n")
        .replace("\r", "\\r")
    )
    stripped = escaped.lstrip(" ")
    return "\\s" * (len(escaped) - len(stripped)) + stripped


def keyfile(network: WpaNetwork, connection_uuid: Optional[str] = None) -> bytes:
    """
    The NetworkManager keyfile of one network. It has what Pi OS used:
    - hidden for scan_ssid=1. NetworkManager finds a hidden network only then.
    - key-mgmt=sae for a network with WPA3 only.
    - no protected management frames for WPA2, the wpa_supplicant default.
      The NetworkManager default is "optional", which some routers refuse.
    - the priority.
    A network with no password, or with key_mgmt=NONE, is an open network.
    """
    if connection_uuid is None:
        connection_uuid = str(uuid.uuid4())

    lines = [
        "[connection]",
        # The id must be valid UTF-8. The ssid line holds the exact bytes.
        f"id={escape_keyfile_value(wifi_spec.ssid_text(network.ssid))}",
        f"uuid={connection_uuid}",
        "type=wifi",
        "autoconnect=true",
    ]
    if network.priority:
        priority = max(_PRIORITY_MIN, min(_PRIORITY_MAX, network.priority))
        lines.append(f"autoconnect-priority={priority}")
    lines += [
        "",
        "[wifi]",
        "mode=infrastructure",
        f"ssid={ssid_to_bytelist(network.ssid)}",
    ]
    if network.hidden:
        lines.append("hidden=true")
    lines.append("")

    if network.psk is not None and uses_password(network):
        lines.append("[wifi-security]")
        if is_sae_only(network):
            lines.append("key-mgmt=sae")
        else:
            lines += ["key-mgmt=wpa-psk", "pmf=1"]
        lines += [f"psk={escape_keyfile_value(network.psk)}", ""]

    lines += ["[ipv4]", "method=auto", "", "[ipv6]", "method=auto", ""]
    return "\n".join(lines).encode("utf-8", "surrogateescape")
