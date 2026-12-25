"""Diagnostics records (ADR 0038).

Each failure path of the device (the upgrade, the boot watchdog, the space
guard) writes one record through ``pifinder-diagnostics``
(``nixos/pkgs/diagnostics.nix``). A record is a text file named
``YYYYmmdd-HHMMSS-<event>.txt`` (UTC) in DIAG_DIR. This module reads the
records for the recovery screen and the web log download.

Standard library only: the upgrade runner imports it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

DIAG_DIR = Path("/var/lib/pifinder/diagnostics")
# The program that writes a record: EVENT [DETAIL] [ATTACHMENT].
WRITER = "pifinder-diagnostics"

_NAME_RE = re.compile(r"^(\d{8}-\d{6})-([a-z-]+)\.txt$")


@dataclass(frozen=True)
class Record:
    path: Path
    time: datetime  # UTC
    event: str


def parse_name(path: Path) -> Optional[Record]:
    """The record that `path` names, or None for another file."""
    match = _NAME_RE.match(path.name)
    if match is None:
        return None
    try:
        time = datetime.strptime(match.group(1), "%Y%m%d-%H%M%S").replace(
            tzinfo=timezone.utc
        )
    except ValueError:
        return None
    return Record(path, time, match.group(2))


def records(diag_dir: Path = DIAG_DIR) -> list[Record]:
    """The records in `diag_dir`, newest first. Empty when the folder cannot
    be read."""
    try:
        paths = list(diag_dir.iterdir())
    except OSError:
        return []
    found = [r for r in (parse_name(p) for p in paths) if r is not None]
    return sorted(found, key=lambda r: r.time, reverse=True)


def newest(diag_dir: Path = DIAG_DIR) -> Optional[Record]:
    found = records(diag_dir)
    return found[0] if found else None
