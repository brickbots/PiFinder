"""Convert wpa_supplicant.conf to NetworkManager keyfiles.

Runs during the pre-migration phase on Debian, before reboot into the
initramfs. Keyfiles get staged into the initramfs build dir and the
init script just copies them into the new rootfs — much safer than
generating them in busybox shell after the rootfs has been formatted.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import uuid
from pathlib import Path
from typing import Callable, Iterable, List, Optional


WPA_NETWORK_OPEN = re.compile(r"^\s*network\s*=\s*\{")
WPA_NETWORK_CLOSE = re.compile(r"^\s*\}")
WPA_KEY_VALUE = re.compile(r"^\s*([a-zA-Z0-9_]+)\s*=\s*(.*?)\s*$")

HEX_PSK_RE = re.compile(r"^[0-9a-fA-F]{64}$")
HEX_STRING_RE = re.compile(r"^(?:[0-9a-fA-F]{2})+$")


class Network:
    __slots__ = ("ssid", "psk", "hidden")

    def __init__(self, ssid: str, psk: Optional[str], hidden: bool = False) -> None:
        self.ssid = ssid
        self.psk = psk
        self.hidden = hidden

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, Network)
            and self.ssid == other.ssid
            and self.psk == other.psk
            and self.hidden == other.hidden
        )

    def __repr__(self) -> str:
        psk_repr = "None" if self.psk is None else f"<{len(self.psk)}c>"
        return f"Network(ssid={self.ssid!r}, psk={psk_repr}, hidden={self.hidden})"


def decode_conf(data: bytes) -> str:
    """Decode the bytes of wpa_supplicant.conf. This cannot fail.

    A byte order mark at the start is dropped. Bytes that are not UTF-8
    become surrogates, and the keyfile gets the same bytes back.
    """
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    return data.decode("utf-8", "surrogateescape")


def _strip_comment(line: str) -> str:
    """Remove a comment the way wpa_supplicant does.

    A '#' in a quoted value is part of the value. The comment starts at the
    first '#' after the last double quote of the line. A line with fewer
    than 2 double quotes has its comment at the first '#'.
    """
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
    """Strip a single surrounding pair of double quotes if present."""
    if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
        return value[1:-1]
    return value


def _parse_ssid(value: str) -> str:
    """Decode a wpa_supplicant ssid value.

    Quoted values are plain strings. Unquoted values are hex-encoded byte
    strings per wpa_supplicant syntax — decode them here, or the network
    name ends up mangled; surrogateescape keeps non-UTF-8 SSID bytes
    round-trippable into the keyfile byte list.
    """
    if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
        return value[1:-1]
    if HEX_STRING_RE.fullmatch(value):
        return bytes.fromhex(value).decode("utf-8", "surrogateescape")
    return value


def parse_wpa_supplicant_conf(text: str) -> List[Network]:
    """Parse the subset of wpa_supplicant.conf we care about.

    Recognises `network={ ... }` blocks containing `ssid=`, `psk=`,
    `sae_password=` and `scan_ssid=`. Quoted values get their outer quotes
    stripped. Unquoted PSKs (the 64-hex-char pre-shared-key form) are kept
    verbatim — NetworkManager accepts both. Networks without an SSID are
    skipped.

    Returns the networks in declaration order.
    """
    networks: List[Network] = []
    in_net = False
    ssid: Optional[str] = None
    psk: Optional[str] = None
    hidden = False

    for raw_line in text.splitlines():
        line = _strip_comment(raw_line).strip()
        if not line:
            continue

        if WPA_NETWORK_OPEN.match(line):
            in_net = True
            ssid = None
            psk = None
            hidden = False
            continue

        if WPA_NETWORK_CLOSE.match(line):
            if in_net and ssid:
                networks.append(Network(ssid=ssid, psk=psk, hidden=hidden))
            in_net = False
            ssid = None
            psk = None
            hidden = False
            continue

        if not in_net:
            continue

        match = WPA_KEY_VALUE.match(line)
        if not match:
            continue
        key, value = match.group(1), match.group(2)
        if key == "ssid":
            ssid = _parse_ssid(value)
        elif key == "psk":
            psk = _unquote(value)
        elif key == "sae_password" and psk is None:
            psk = _unquote(value)
        elif key == "scan_ssid":
            hidden = value == "1"

    return networks


def ssid_to_bytelist(ssid: str) -> str:
    """Encode an SSID as a NetworkManager keyfile byte list (`97;112;...`).

    NM's keyfile format documents exactly two ssid forms: a plain string and
    a semicolon-separated list of DECIMAL byte values. Anything else (hex,
    0x-prefixed or not) is silently kept as a literal-string SSID, mangling
    the network name so the device can never join it. surrogateescape
    restores non-UTF-8 bytes captured from wpa_supplicant's hex ssid form.
    """
    return "".join(f"{b};" for b in ssid.encode("utf-8", "surrogateescape"))


def escape_keyfile_value(value: str) -> str:
    """Escape a string value the way NetworkManager reads it back.

    NetworkManager reads a keyfile with GLib. In a string value GLib reads
    `\\\\` as a backslash, and `\\s`, `\\t`, `\\n` and `\\r` as a space, a tab, a
    newline and a carriage return. It drops the spaces at the start of a
    value, so a space there is written as `\\s`. A ';' needs no escape:
    GLib refuses `\\;` in a string value, and the value is then lost.
    """
    escaped = (
        value.replace("\\", "\\\\")
        .replace("\t", "\\t")
        .replace("\n", "\\n")
        .replace("\r", "\\r")
    )
    stripped = escaped.lstrip(" ")
    return "\\s" * (len(escaped) - len(stripped)) + stripped


_SAFE_FN_CHARS = re.compile(r"[^A-Za-z0-9._-]")


def sanitize_filename(ssid: str) -> str:
    """Build a safe filename for a connection keyfile from an SSID.

    Non-alphanumeric characters (except `.`, `_`, `-`) are replaced with
    `_`. The result is also guarded against the empty string and `.`/`..`
    so a hostile or odd SSID can't escape the connections directory.
    """
    cleaned = _SAFE_FN_CHARS.sub("_", ssid)
    if cleaned in ("", ".", ".."):
        return "wifi"
    return cleaned


def build_keyfile(
    ssid: str,
    psk: Optional[str],
    connection_uuid: Optional[str] = None,
    hidden: bool = False,
) -> str:
    """Build a NetworkManager keyfile body for a single WiFi connection.

    `psk=None` produces an open-network keyfile (no [wifi-security]).
    `connection_uuid=None` generates a fresh v4 UUID.
    `hidden=True` is for a network that does not send its name.
    """
    if connection_uuid is None:
        connection_uuid = str(uuid.uuid4())

    # The id must be valid UTF-8. The ssid line holds the exact bytes.
    id_text = ssid.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
    id_escaped = escape_keyfile_value(id_text)
    ssid_encoded = ssid_to_bytelist(ssid)

    lines = [
        "[connection]",
        f"id={id_escaped}",
        f"uuid={connection_uuid}",
        "type=wifi",
        "autoconnect=true",
        "",
        "[wifi]",
        "mode=infrastructure",
        f"ssid={ssid_encoded}",
    ]
    if hidden:
        lines.append("hidden=true")
    lines.append("")

    if psk is not None and psk != "":
        psk_escaped = escape_keyfile_value(psk)
        lines.extend(
            [
                "[wifi-security]",
                "key-mgmt=wpa-psk",
                f"psk={psk_escaped}",
                "",
            ]
        )

    lines.extend(
        [
            "[ipv4]",
            "method=auto",
            "",
            "[ipv6]",
            "method=auto",
            "",
        ]
    )
    return "\n".join(lines)


def emit_keyfiles(
    networks: Iterable[Network],
    output_dir: Path,
    uuid_factory: Callable[[], str] = lambda: str(uuid.uuid4()),
) -> List[Path]:
    """Write a keyfile per network into `output_dir`.

    Filenames are based on a sanitised SSID; collisions get a numeric
    suffix. Files are mode 0600. A network that cannot be written does not
    stop the others. Returns the list of paths written.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    written: List[Path] = []
    used: set = set()

    for net in networks:
        base = sanitize_filename(net.ssid)
        name = base
        n = 1
        while name in used:
            n += 1
            name = f"{base}_{n}"
        used.add(name)

        path = output_dir / f"{name}.nmconnection"
        try:
            body = build_keyfile(
                net.ssid, net.psk, connection_uuid=uuid_factory(), hidden=net.hidden
            )
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as keyfile:
                keyfile.write(body.encode("utf-8", "surrogateescape"))
            os.chmod(path, 0o600)
        except (OSError, ValueError) as exc:
            print(f"No keyfile for the network {name}: {exc}", file=sys.stderr)
            continue
        written.append(path)

    return written


def _main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Convert wpa_supplicant.conf to NetworkManager keyfiles for "
            "the PiFinder NixOS migration."
        )
    )
    parser.add_argument(
        "--wpa-conf",
        required=True,
        help="Path to the source wpa_supplicant.conf file, or - for stdin.",
    )
    parser.add_argument(
        "--out",
        required=True,
        help="Directory to write the .nmconnection files into (created if absent).",
    )
    args = parser.parse_args(argv)

    if args.wpa_conf == "-":
        data = sys.stdin.buffer.read()
    else:
        src = Path(args.wpa_conf)
        if not src.exists():
            print(f"wpa_supplicant.conf not found at {src}", file=sys.stderr)
            return 0
        data = src.read_bytes()

    networks = parse_wpa_supplicant_conf(decode_conf(data))
    if not networks:
        print(f"No networks parsed from {args.wpa_conf}", file=sys.stderr)
        return 0

    written = emit_keyfiles(networks, Path(args.out))
    print(f"Wrote {len(written)} keyfile(s) to {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(_main())
