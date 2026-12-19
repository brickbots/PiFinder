"""Card health (ADR 0058).

The kernel counts the errors that it finds on a btrfs device and shows the
counters in sysfs. This module reads the counters, the mount state and the
space values of the root file system and makes one verdict from them. A
caller can give another mount point.

read() reads only kernel files (/proc, /sys) and calls statvfs, so it starts
no read and no write on the card. The verdict shows only the errors that the
kernel found during normal operation. Only a scrub finds damage in data that
nothing reads.

Standard library only: a service that runs as root can import it.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

ROOT = "/"
MOUNTINFO = Path("/proc/self/mountinfo")
SYSFS_BTRFS = Path("/sys/fs/btrfs")

OK = "OK"
WARN = "WARN"
FAULT = "FAULT"
# No verdict: the root is not btrfs, or the kernel shows no counters.
UNKNOWN = "--"

# The error counters of a btrfs device, in the sequence of the kernel.
COUNTERS = (
    "write_errs",
    "read_errs",
    "flush_errs",
    "corruption_errs",
    "generation_errs",
)
# These counters show damaged data on the card. The other counters show a
# transfer that failed, which a bad contact or a power fault can also cause.
DAMAGE_COUNTERS = ("corruption_errs", "generation_errs")

# The limit of pifinder-space-guard (lowSpaceBytes in nixos/services.nix).
LOW_FREE_BYTES = 256 * 1024 * 1024
# The unit of a block device size in sysfs.
SECTOR_BYTES = 512

KERNEL_LOG_LINES = 5
KERNEL_LOG_TIMEOUT = 10

_MIB = 1024 * 1024
_GIB = 1024 * _MIB


@dataclass(frozen=True)
class CardHealth:
    """The state of one file system. A value that is not known is None."""

    fstype: Optional[str] = None
    device: Optional[str] = None
    label: Optional[str] = None
    read_only: bool = False
    # The sum of each counter for all devices of the file system.
    errors: Optional[dict[str, int]] = None
    data_used: Optional[int] = None
    data_total: Optional[int] = None
    metadata_used: Optional[int] = None
    metadata_total: Optional[int] = None
    size: Optional[int] = None
    unallocated: Optional[int] = None
    free: Optional[int] = None
    # BTRFS error messages of the kernel in this boot. None: not read.
    kernel_errors: Optional[tuple[str, ...]] = None

    @property
    def faults(self) -> list[str]:
        """The causes of a FAULT verdict."""
        causes = []
        if self.read_only:
            causes.append("read-only mount")
        causes += self._counted(DAMAGE_COUNTERS)
        return causes

    @property
    def warnings(self) -> list[str]:
        """The causes of a WARN verdict."""
        causes = self._counted(
            [name for name in COUNTERS if name not in DAMAGE_COUNTERS]
        )
        if self.free is not None and self.free < LOW_FREE_BYTES:
            causes.append("low free space")
        return causes

    @property
    def verdict(self) -> str:
        if self.faults:
            return FAULT
        if self.warnings:
            return WARN
        return OK if self.errors is not None else UNKNOWN

    def _counted(self, names) -> list[str]:
        errors = self.errors or {}
        return [
            f"{_counter_label(name)} errors" for name in names if errors.get(name, 0)
        ]


def _counter_label(name: str) -> str:
    return name.removesuffix("_errs")


def format_size(size: int, short: bool = False) -> str:
    """`size` bytes as "17.9 GiB" or "410 MiB"; "17.9G" or "410M" when short."""
    if size >= _GIB:
        number, unit = f"{size / _GIB:.1f}", "GiB"
    else:
        number, unit = f"{size / _MIB:.0f}", "MiB"
    return number + unit[0] if short else f"{number} {unit}"


def _read_int(path: Path) -> Optional[int]:
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


def _mount(mount_point: str) -> tuple[Optional[str], Optional[str], bool]:
    """The file system type, the device and the read-only state of the mount
    on `mount_point`.

    A file system that the kernel made read-only after an error can show
    "ro" only in the options of the file system, so both option lists count.
    """
    try:
        lines = MOUNTINFO.read_text().splitlines()
    except OSError:
        return None, None, False
    found: tuple[Optional[str], Optional[str], bool] = (None, None, False)
    for line in lines:
        mount, separator, filesystem = line.partition(" - ")
        mount_fields = mount.split()
        fs_fields = filesystem.split()
        if not separator or len(mount_fields) < 6 or len(fs_fields) < 3:
            continue
        if mount_fields[4] != mount_point:
            continue
        options = mount_fields[5].split(",") + fs_fields[2].split(",")
        # When more than one mount is on the mount point, the last one is in use.
        found = (fs_fields[0], fs_fields[1], "ro" in options)
    return found


def _kernel_name(device: str) -> str:
    """The name that the kernel uses for `device`: mmcblk0p2 for
    /dev/mmcblk0p2 and for a link to it."""
    return os.path.basename(os.path.realpath(device))


def _btrfs_dir(device: str) -> Optional[Path]:
    """The sysfs directory of the btrfs file system that has `device`."""
    name = _kernel_name(device)
    try:
        entries = sorted(SYSFS_BTRFS.iterdir())
    except OSError:
        return None
    for entry in entries:
        if (entry / "devices" / name).exists():
            return entry
    return None


def _error_counters(fs: Path) -> Optional[dict[str, int]]:
    totals = dict.fromkeys(COUNTERS, 0)
    found = False
    for stats in sorted(fs.glob("devinfo/*/error_stats")):
        try:
            text = stats.read_text()
        except OSError:
            continue
        for line in text.splitlines():
            name, _, value = line.partition(" ")
            if name in totals and value.strip().isdigit():
                totals[name] += int(value)
                found = True
    return totals if found else None


def _sum(values: list[Optional[int]]) -> Optional[int]:
    """The sum, or None when the list is empty or a value is not known."""
    known = [value for value in values if value is not None]
    return sum(known) if known and len(known) == len(values) else None


def _btrfs_values(fs: Path) -> dict:
    allocation = fs / "allocation"
    sectors = _sum([_read_int(path) for path in sorted(fs.glob("devices/*/size"))])
    size = None if sectors is None else sectors * SECTOR_BYTES
    allocated = _sum(
        [
            _read_int(allocation / kind / "disk_total")
            for kind in ("data", "metadata", "system")
        ]
    )
    unallocated = None
    if size is not None and allocated is not None:
        unallocated = max(0, size - allocated)
    try:
        label = (fs / "label").read_text().strip() or None
    except OSError:
        label = None
    return {
        "label": label,
        "errors": _error_counters(fs),
        "data_used": _read_int(allocation / "data" / "bytes_used"),
        "data_total": _read_int(allocation / "data" / "total_bytes"),
        "metadata_used": _read_int(allocation / "metadata" / "bytes_used"),
        "metadata_total": _read_int(allocation / "metadata" / "total_bytes"),
        "size": size,
        "unallocated": unallocated,
    }


def _free_bytes(mount_point: str) -> Optional[int]:
    try:
        stat = os.statvfs(mount_point)
    except OSError:
        return None
    return stat.f_bavail * stat.f_frsize


def kernel_errors(
    device: Optional[str] = None, limit: int = KERNEL_LOG_LINES
) -> Optional[tuple[str, ...]]:
    """The newest BTRFS error messages of the kernel in this boot, or None
    when the journal cannot be read. With `device`, only the messages for
    that device.

    This starts journalctl. On the device the journal is in memory, so this
    also starts no read on the card.
    """
    command = ["journalctl", "-k", "-b", "-p", "err", "-o", "cat", "--no-pager"]
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=KERNEL_LOG_TIMEOUT
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    lines = [line for line in result.stdout.splitlines() if "BTRFS" in line]
    if device:
        # "BTRFS error (device mmcblk0p2): ..." or "(device mmcblk0p2 state EA)".
        named = re.compile(rf"\(device {re.escape(_kernel_name(device))}[ )]")
        lines = [line for line in lines if named.search(line)]
    return tuple(lines[-limit:])


def read(kernel_log: bool = False, mount_point: str = ROOT) -> CardHealth:
    """The health of the card now. Never raises.

    With `kernel_log`, also read the kernel messages. That starts a process,
    so a caller that runs many times each minute leaves it off. `mount_point`
    is the path where the file system is mounted. The card is on the root.
    """
    mount_point = os.path.normpath(mount_point)
    fstype, device, read_only = _mount(mount_point)
    values: dict = {}
    if fstype == "btrfs" and device:
        fs = _btrfs_dir(device)
        if fs is not None:
            values = _btrfs_values(fs)
    return CardHealth(
        fstype=fstype,
        device=device,
        read_only=read_only,
        free=_free_bytes(mount_point),
        kernel_errors=kernel_errors(device) if kernel_log else None,
        **values,
    )


def _row(name: str, value: str) -> str:
    return f"{name:<14}{value}"


def report(health: CardHealth) -> str:
    """The health as text for a person. The first line has the verdict."""
    causes = health.faults + health.warnings
    head = f"Card health: {health.verdict}"
    if causes:
        head += f" ({', '.join(causes)})"
    device = health.device or "unknown"
    if health.label:
        device += f" ({health.label})"
    lines = [
        head,
        _row("device", device),
        _row("file system", health.fstype or "unknown"),
        _row("mount", "read-only" if health.read_only else "read-write"),
    ]
    if health.errors is None:
        lines.append(_row("errors", "no counters"))
    else:
        counts = [f"{_counter_label(name)} {health.errors[name]}" for name in COUNTERS]
        lines.append(_row("errors", "  ".join(counts)))
    for name, used, total in (
        ("data", health.data_used, health.data_total),
        ("metadata", health.metadata_used, health.metadata_total),
    ):
        if used is not None and total is not None:
            text = f"{format_size(used)} used of {format_size(total)} allocated"
            lines.append(_row(name, text))
    if health.unallocated is not None and health.size is not None:
        text = f"{format_size(health.unallocated)} of {format_size(health.size)}"
        lines.append(_row("unallocated", text))
    if health.free is not None:
        lines.append(_row("free", format_size(health.free)))
    if health.kernel_errors is not None:
        if health.kernel_errors:
            lines.append(_row("kernel log", "BTRFS errors in this boot:"))
            lines += [f"  {line}" for line in health.kernel_errors]
        else:
            lines.append(_row("kernel log", "no BTRFS error in this boot"))
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Print the health of the card.")
    parser.add_argument(
        "mount_point",
        nargs="?",
        default=ROOT,
        help="the path where the file system is mounted (default: %(default)s)",
    )
    args = parser.parse_args(argv)
    print(report(read(kernel_log=True, mount_point=args.mount_point)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
