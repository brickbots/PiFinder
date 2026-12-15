"""
The diagnostics report for support (ADR 0056).

- summary(): a short text. The device shows it, and as QR codes for a photo.
- write_bundle(): a zip for the web download, with the summary, the app logs,
  the journal, the kernel log, the diagnostics records and the config.

The report runs as the pifinder user, which is in the systemd-journal group.
Each command has a time limit. A failed command puts its error into the text,
so that one fault does not stop the report.
"""

from __future__ import annotations

import io
import json
import logging
import platform
import re
import shutil
import subprocess
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, Any, List, Optional, Tuple

from PiFinder import diagnostics, generations, utils

logger = logging.getLogger("Diagnostics")

COMMAND_SECONDS = 15
# The app log files: pifinder.log and its rotated copies.
LOG_FILE_RE = re.compile(r"^pifinder.*\.log(\.\d+)?$")
# The bundle gets the newest app log text up to this size. The zip is then
# about 6 MB, below the 10 MB limit of Discord, and a Pi 4 makes it fast.
BUNDLE_LOG_BYTES = 40 * 1024 * 1024
# The summary reads the warnings and errors from the end of pifinder.log.
LOG_TAIL_BYTES = 512 * 1024
_PROBLEM_RE = re.compile(r":(WARNING|ERROR|CRITICAL):|Traceback")
# Config keys with a position. The bundle rounds them to 1 degree (111 km).
_POSITION_KEYS = {"lat", "lon", "latitude", "longitude"}
THROTTLED_FILE = Path("/sys/devices/platform/soc/soc:firmware/get_throttled")


def run(args: List[str], timeout: float = COMMAND_SECONDS) -> str:
    """The output of a command, or its error as text."""
    try:
        result = subprocess.run(
            args, capture_output=True, text=True, errors="replace", timeout=timeout
        )
    except (OSError, subprocess.SubprocessError) as e:
        return f"[{' '.join(args)}: {e}]\n"
    text = result.stdout
    if result.returncode != 0:
        text += f"[exit {result.returncode}] {result.stderr.strip()}\n"
    return text


def _read(path: Path, default: str = "?") -> str:
    try:
        return path.read_text(errors="replace").strip().strip("\0")
    except OSError:
        return default


def _section(title: str, body: str) -> str:
    return f"\n== {title} ==\n{body.rstrip()}\n"


def log_files(data_dir: Path) -> List[Path]:
    """The app log files, newest first."""
    try:
        paths = [p for p in data_dir.iterdir() if LOG_FILE_RE.match(p.name)]
    except OSError:
        return []
    return sorted(paths, key=lambda p: p.stat().st_mtime, reverse=True)


def log_problems(log_file: Path, count: int) -> List[str]:
    """The last `count` warning and error lines of the app log."""
    try:
        with open(log_file, "rb") as f:
            f.seek(max(0, f.seek(0, io.SEEK_END) - LOG_TAIL_BYTES))
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return []
    return [line for line in text.splitlines() if _PROBLEM_RE.search(line)][-count:]


def _system_lines() -> List[str]:
    current = run(["readlink", "/run/current-system"]).strip()
    booted = run(["readlink", "/run/booted-system"]).strip()
    try:
        uptime = float(_read(Path("/proc/uptime"), "0").split()[0])
    except (ValueError, IndexError):
        uptime = 0.0
    disk = shutil.disk_usage("/")
    temperature = _read(Path("/sys/class/thermal/thermal_zone0/temp"))
    if temperature.isdigit():
        temperature = f"{int(temperature) / 1000:.1f} C"
    return [
        f"Time (UTC): {datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S}",
        f"Version: {utils.get_version()}",
        f"System: {current}" + ("" if current == booted else f" (booted {booted})"),
        f"Recovery mode: {'yes' if generations.recovery_mode_active() else 'no'}",
        f"Kernel: {platform.release()}",
        f"Model: {_read(Path('/proc/device-tree/model'))}",
        f"Uptime: {uptime / 3600:.1f} h",
        f"Temperature: {temperature}",
        f"Throttled: {_read(THROTTLED_FILE)}",
        f"Disk /: {disk.free / 1e9:.1f} GB free of {disk.total / 1e9:.1f} GB",
        f"Debug logging: {'on' if utils.debug_logging_on() else 'off'}"
        f" (preset {utils.active_logconf_name()})",
    ]


def app_lines(shared_state: Any) -> List[str]:
    """The state of the app: camera, solver, GPS, IMU. No position."""
    if shared_state is None:
        return []
    lines = []
    for label, read in (
        ("Camera", lambda s: s.camera_type()),
        ("Lens", lambda s: s.camera_lens()),
        ("Solver", lambda s: s.solve_state()),
        ("GPS satellites", lambda s: s.sats()),
        (
            "GPS lock",
            lambda s: f"{s.location().lock} ({s.location().source})",
        ),
        ("IMU", lambda s: "yes" if s.imu() else "no data"),
        ("Hardware", lambda s: s.hardware()),
    ):
        try:
            lines.append(f"{label}: {read(shared_state)}")
        except Exception as e:  # noqa: BLE001 - a report line must not stop it
            lines.append(f"{label}: [{e}]")
    return lines


@dataclass
class Report:
    """The collected data of a summary. text() makes the summary text."""

    head: List[str]
    # (title, lines, is_log). The text can show fewer lines of a log.
    sections: List[Tuple[str, List[str], bool]] = field(default_factory=list)

    def text(self, log_lines: Optional[int] = None) -> str:
        out = "\n".join(self.head) + "\n"
        for title, lines, is_log in self.sections:
            if is_log and log_lines is not None:
                lines = lines[-log_lines:] if log_lines else []
            out += f"\n== {title} ==\n" + "\n".join(lines) + "\n"
        return out


def collect(shared_state: Any = None, log_lines: int = 40) -> Report:
    """Collects the summary data, with at most `log_lines` lines of each log."""
    report = Report(
        ["PiFinder diagnostics", *_system_lines(), *app_lines(shared_state)]
    )

    def add(title: str, text: str, is_log: bool = False) -> None:
        report.sections.append((title, text.rstrip().splitlines(), is_log))

    add("Network", run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device"]))
    add("Failed services", run(["systemctl", "--failed", "--no-legend", "--plain"]))
    add(
        "Diagnostics records",
        "\n".join(r.path.name for r in diagnostics.records()) or "none",
    )
    logs = log_files(utils.data_dir)
    add(
        "App log warnings and errors",
        "\n".join(log_problems(logs[0], log_lines)) if logs else "no log",
        is_log=True,
    )
    add(
        "Journal warnings, this boot",
        run(_journal("-b", "-p", "warning", "-n", str(log_lines))),
        is_log=True,
    )
    add(
        "Journal errors, previous boot",
        run(_journal("-b", "-1", "-p", "err", "-n", str(log_lines))),
        is_log=True,
    )
    return report


def summary(shared_state: Any = None, log_lines: int = 40) -> str:
    return collect(shared_state, log_lines).text()


def _journal(*args: str) -> List[str]:
    return ["journalctl", "--no-pager", "-q", "-o", "short-iso", *args]


def redact_config(text: str) -> str:
    """The config with each position rounded to 1 degree."""
    try:
        config = json.loads(text)
    except ValueError:
        return "[config.json is not valid JSON]\n"

    def walk(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                k: round(v)
                if k in _POSITION_KEYS and isinstance(v, (int, float))
                else walk(v)
                for k, v in value.items()
            }
        if isinstance(value, list):
            return [walk(v) for v in value]
        return value

    return json.dumps(walk(config), indent=2)


def _write_logs(zipf: zipfile.ZipFile, data_dir: Path) -> None:
    """The newest BUNDLE_LOG_BYTES of the app logs. Of a larger file, the end."""
    budget = BUNDLE_LOG_BYTES
    for path in log_files(data_dir):
        if budget <= 0:
            break
        size = path.stat().st_size
        # The Pi has no real-time clock: a file can have a date before 1980.
        info = zipfile.ZipInfo.from_file(
            path, f"logs/{path.name}", strict_timestamps=False
        )
        info.compress_type = zipfile.ZIP_DEFLATED
        with open(path, "rb") as src, zipf.open(info, "w") as dst:
            if size > budget:
                # Start at a whole line: read on to the end of the line in
                # which the cut is. One byte back for a cut at a line start.
                src.seek(size - budget - 1)
                src.readline()
            shutil.copyfileobj(src, dst)
        budget -= size


def write_bundle(f: IO[bytes], shared_state: Any = None) -> None:
    """Writes the diagnostics zip to the open file `f`."""
    data_dir = utils.data_dir
    with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as zipf:
        zipf.writestr("summary.txt", summary(shared_state, log_lines=200))
        for name, args in (
            ("journal-this-boot.txt", _journal("-b", "-n", "20000")),
            ("journal-previous-boot.txt", _journal("-b", "-1", "-n", "10000")),
            ("kernel.txt", _journal("-k", "-b")),
        ):
            zipf.writestr(name, run(args, timeout=60))
        zipf.writestr(
            "system.txt",
            "".join(
                _section(" ".join(args), run(args))
                for args in (
                    ["systemctl", "list-units", "--all", "--no-pager", "pifinder*"],
                    ["nmcli", "general"],
                    ["nmcli", "-f", "NAME,TYPE,AUTOCONNECT", "connection", "show"],
                    ["ip", "address"],
                    ["df", "-h"],
                    ["lsblk", "-f"],
                    ["free", "-m"],
                )
            ),
        )
        _write_logs(zipf, data_dir)
        for record in diagnostics.records():
            zipf.write(record.path, f"diagnostics/{record.path.name}")
        notice = data_dir / "upgrade_failed.json"
        if notice.is_file():
            zipf.write(notice, "upgrade_failed.json")
        config = data_dir / "config.json"
        if config.is_file():
            zipf.writestr("config.json", redact_config(_read(config, "")))


def bundle_name() -> str:
    return f"pifinder-diagnostics-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}.zip"
