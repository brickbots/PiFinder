"""Convert wpa_supplicant.conf to NetworkManager keyfiles.

Runs during the pre-migration phase on Debian, before reboot into the
initramfs. Keyfiles get staged into the initramfs build dir and the
init script just copies them into the new rootfs — much safer than
generating them in busybox shell after the rootfs has been formatted.

pios_wifi.py reads the file and makes each keyfile. wifi_spec.py has the
rules for a name and a password.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import uuid
from pathlib import Path
from typing import Callable, Iterable, List, Optional

from PiFinder import pios_wifi, wifi_spec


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


def emit_keyfiles(
    networks: Iterable[pios_wifi.WpaNetwork],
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
        base = sanitize_filename(wifi_spec.ssid_text(net.ssid))
        name = base
        n = 1
        while name in used:
            n += 1
            name = f"{base}_{n}"
        used.add(name)

        path = output_dir / f"{name}.nmconnection"
        try:
            body = pios_wifi.keyfile(net, connection_uuid=uuid_factory())
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as keyfile:
                keyfile.write(body)
            os.chmod(path, 0o600)
        except (OSError, ValueError) as exc:
            print(f"No keyfile for the network {name}: {exc}", file=sys.stderr)
            continue
        written.append(path)

    return written


def _report(message: str) -> None:
    print(f"WiFi: {message}", file=sys.stderr)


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

    networks = pios_wifi.client_networks(data, _report)
    if not networks:
        print(f"No networks parsed from {args.wpa_conf}", file=sys.stderr)
        return 0

    written = emit_keyfiles(networks, Path(args.out))
    print(f"Wrote {len(written)} keyfile(s) to {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(_main())
