"""
The diagnostics report for support (ADR 0065).

- collect(): the data of a short text report. The device shows it, and as QR
  codes for photos or a video. The video also gets the last lines of the app
  log.
- write_bundle(): a zip for the web download, with the summary, the app logs,
  the journal, the kernel log, the diagnostics records and the config.

The report runs as the pifinder user, which is in the systemd-journal group.
Each command has a time limit. A failed command puts its error into the text,
so that one fault does not stop the report.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import re
import shutil
import socket
import subprocess
import time
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, Any, List, Optional, Sequence, Tuple

from PiFinder import diagnostics, generations, stop_request, utils
from PiFinder.mount_client import indi_drivers
from PiFinder.sys_utils_base import AP_CONNECTION_NAME, WIFI_COUNTRY_FILE

logger = logging.getLogger("Diagnostics")

COMMAND_SECONDS = 15
# The app log files: pifinder.log and its rotated copies.
LOG_FILE_RE = re.compile(r"^pifinder.*\.log(\.\d+)?$")
# The bundle gets the newest app log text up to this size. The zip is then
# about 6 MB, below the 10 MB limit of Discord, and a Pi 4 makes it fast.
BUNDLE_LOG_BYTES = 40 * 1024 * 1024
# The report reads the records from the end of pifinder.log.
LOG_TAIL_BYTES = 1024 * 1024
# A record of the app log starts with its time. Other lines, such as the lines
# of a traceback, belong to the record before them.
_RECORD_RE = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(,\d+)? ")
_PROBLEM_RE = re.compile(r":(WARNING|ERROR|CRITICAL):")
# The time at the start of a journal line (journalctl -o short-iso).
_JOURNAL_TIME_RE = re.compile(r"^\S+ ")
# The kinds of report sections. Report.text() can show fewer lines of a log.
TEXT, PROBLEMS, TAIL = "text", "problems", "tail"
# Config keys with a position. The bundle rounds them to 1 degree (111 km).
_POSITION_KEYS = {"lat", "lon", "latitude", "longitude"}
THROTTLED_FILE = Path("/sys/devices/platform/soc/soc:firmware/get_throttled")
PERSISTENT_JOURNAL_DIR = Path("/var/log/journal")
RFKILL_DIR = Path("/sys/class/rfkill")
# The last journal lines of the network services, at every level: a failed
# WiFi login or a DHCP timeout is often an info line.
NETWORK_JOURNAL_LINES = 20
# A colon that nmcli -t did not escape separates two fields.
_NMCLI_FIELD_RE = re.compile(r"(?<!\\):")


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


def _link(path: str) -> str:
    """The target of a symlink, or ? when there is no such link."""
    try:
        return os.readlink(path)
    except OSError:
        return "?"


def _uptime() -> str:
    try:
        seconds = float(_read(Path("/proc/uptime")).split()[0])
    except (ValueError, IndexError):
        return "?"
    return f"{seconds / 3600:.1f} h"


def _stdout(args: List[str]) -> Optional[str]:
    """The output of a command, or None when it cannot run or fails."""
    try:
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=COMMAND_SECONDS,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


def _nmcli_fields(line: str) -> List[str]:
    """The fields of one line of nmcli -t, without the escapes."""
    return [f.replace("\\:", ":") for f in _NMCLI_FIELD_RE.split(line)]


def _address_lines() -> List[str]:
    """The IPv4 addresses and the gateway of each network device."""
    text = _stdout(
        [
            "nmcli",
            "-t",
            "-f",
            "GENERAL.DEVICE,IP4.ADDRESS,IP4.GATEWAY",
            "device",
            "show",
        ]
    )
    if text is None:
        return ["IPv4: ?"]
    devices: List[Tuple[str, List[str], str]] = []
    for line in text.splitlines():
        key, _, value = line.partition(":")
        if key == "GENERAL.DEVICE":
            devices.append((value, [], ""))
        elif devices and key.startswith("IP4.ADDRESS"):
            devices[-1][1].append(value)
        elif devices and key == "IP4.GATEWAY" and value:
            name, addresses, _gateway = devices[-1]
            devices[-1] = (name, addresses, value)
    lines = []
    for name, addresses, gateway in devices:
        if name == "lo" or not addresses:
            continue
        line = f"IPv4 {name}: {', '.join(addresses)}"
        lines.append(line + (f", gateway {gateway}" if gateway else ""))
    return lines or ["IPv4: no address"]


def _wifi_line() -> str:
    """The WiFi mode, and the network or access point of that mode."""
    active = _stdout(["nmcli", "-t", "-f", "NAME", "connection", "show", "--active"])
    if active is None:
        return "WiFi: ?"
    if AP_CONNECTION_NAME in active.splitlines():
        text = _stdout(
            [
                "nmcli",
                "-t",
                "-f",
                "802-11-wireless.ssid,802-11-wireless.band,802-11-wireless.channel",
                "connection",
                "show",
                AP_CONNECTION_NAME,
            ]
        )
        values = dict(line.partition(":")[::2] for line in (text or "").splitlines())
        return (
            f"WiFi: access point, SSID {values.get('802-11-wireless.ssid') or '?'}"
            f", band {values.get('802-11-wireless.band') or 'auto'}"
            f", channel {values.get('802-11-wireless.channel') or 'auto'}"
        )
    text = _stdout(
        [
            "nmcli",
            "-t",
            "-f",
            "ACTIVE,SSID,CHAN,SIGNAL,SECURITY",
            "device",
            "wifi",
            "list",
            "--rescan",
            "no",
        ]
    )
    for line in (text or "").splitlines():
        fields = _nmcli_fields(line)
        if len(fields) == 5 and fields[0] == "yes":
            _active, ssid, channel, signal, security = fields
            return (
                f"WiFi: client, SSID {ssid}, channel {channel}, signal {signal} %"
                f", security {security or 'none'}"
            )
    return "WiFi: client, not connected"


def _country_line() -> str:
    """The WiFi country in the settings, and the one that the chip uses."""
    configured = _read(WIFI_COUNTRY_FILE, "") or "?"
    active = "?"
    for line in (_stdout(["iw", "reg", "get"]) or "").splitlines():
        match = re.match(r"country (\w+):", line)
        if match:
            active = match.group(1)
            break
    return f"WiFi country: setting {configured}, active {active}"


def _rfkill_line() -> str:
    """Whether a radio switch (rfkill) blocks the WiFi."""
    blocks = []
    try:
        switches = sorted(RFKILL_DIR.iterdir())
    except OSError:
        return "WiFi block (rfkill): ?"
    for switch in switches:
        if _read(switch / "type") != "wlan":
            continue
        for kind in ("soft", "hard"):
            if _read(switch / kind) == "1":
                blocks.append(f"{_read(switch / 'name')} {kind}")
    return f"WiFi block (rfkill): {', '.join(blocks) or 'none'}"


def network_lines() -> List[str]:
    """The network state: devices, addresses, WiFi mode, country, blocks."""
    return [
        f"Hostname: {socket.gethostname()}",
        *run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device"])
        .rstrip()
        .splitlines(),
        *_address_lines(),
        _wifi_line(),
        _country_line(),
        _rfkill_line(),
    ]


def _section(title: str, body: str) -> str:
    return f"\n== {title} ==\n{body.rstrip()}\n"


def log_files(data_dir: Path) -> List[Path]:
    """The app log files, newest first."""
    try:
        paths = [p for p in data_dir.iterdir() if LOG_FILE_RE.match(p.name)]
    except OSError:
        return []
    stamped: List[Tuple[float, Path]] = []
    for path in paths:
        try:
            stamped.append((path.stat().st_mtime, path))
        except OSError:
            continue
    stamped.sort(key=lambda item: item[0], reverse=True)
    return [path for _mtime, path in stamped]


def _has_persistent_journal() -> bool:
    """True when systemd-journald stores logs on disk across boots."""
    try:
        return PERSISTENT_JOURNAL_DIR.is_dir() and any(PERSISTENT_JOURNAL_DIR.iterdir())
    except OSError:
        return False


def collapse(entries: List[str], time_re: "re.Pattern[str]") -> List[str]:
    """
    The entries, with a repeat in a row as one entry and a count. Two entries
    are the same if they are the same after the time that `time_re` finds.
    """
    # [first entry, key, count, time of the last repeat]
    groups: List[list] = []
    for entry in entries:
        match = time_re.match(entry)
        key = entry[match.end() :] if match else entry
        if groups and groups[-1][1] == key:
            groups[-1][2] += 1
            groups[-1][3] = match.group(0).strip() if match else ""
        else:
            groups.append([entry, key, 1, ""])
    return [
        entry if count == 1 else f"{entry}\n  ({count} times, the last at {last})"
        for entry, _key, count, last in groups
    ]


def _parse_log_records(text: str) -> List[str]:
    records: List[List[str]] = []
    for line in text.splitlines():
        if _RECORD_RE.match(line):
            records.append([line])
        elif records:
            records[-1].append(line)
    entries = []
    for head, *rest in records:
        lines = [line.strip() for line in rest if line.strip()]
        if any(line.startswith("Traceback") for line in lines):
            head += "\n  " + lines[-1]
        entries.append(head)
    return entries


def _log_records(
    log_paths: Sequence[Path], max_bytes: int = LOG_TAIL_BYTES
) -> List[str]:
    """
    The records at the end of the app logs (across rotated files up to
    `max_bytes`), in chronological order. A record with a traceback gets its
    last line, the exception.
    """
    budget = max_bytes
    chunks: List[List[str]] = []
    for log_file in log_paths:
        if budget <= 0:
            break
        try:
            with open(log_file, "rb") as f:
                size = f.seek(0, os.SEEK_END)
                start = max(0, size - budget)
                f.seek(start)
                data = f.read(budget)
        except OSError:
            continue
        chunks.append(_parse_log_records(data.decode("utf-8", "replace")))
        budget -= len(data)
    entries: List[str] = []
    for chunk in reversed(chunks):
        entries.extend(chunk)
    return entries


def _is_problem(record: str) -> bool:
    return bool(_PROBLEM_RE.search(record.split("\n", 1)[0]))


def _system_lines() -> List[str]:
    current = _link("/run/current-system")
    booted = _link("/run/booted-system")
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
        f"Uptime: {_uptime()}",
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
            # "CONFIG: <name>" has the name of a saved location.
            lambda s: f"{s.location().lock} ({s.location().source.split(':')[0]})",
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
    """The collected data of a report. text() makes the report text."""

    head: List[str]
    # (title, entries, kind). An entry can have more than one line.
    sections: List[Tuple[str, List[str], str]] = field(default_factory=list)

    def text(self, log_lines: Optional[int] = None, tail_lines: int = 0) -> str:
        """The text, with at most `log_lines` entries of each warning and error
        section, and `tail_lines` entries of the last app log records."""
        out = "\n".join(self.head) + "\n"
        for title, entries, kind in self.sections:
            if kind == TAIL:
                if not tail_lines:
                    continue
                entries = entries[-tail_lines:]
            elif kind == PROBLEMS and log_lines is not None:
                entries = entries[-log_lines:] if log_lines else []
            out += f"\n== {title} ==\n" + "\n".join(entries) + "\n"
        return out


def _journal_entries(args: List[str]) -> List[str]:
    return collapse(run(args).rstrip().splitlines(), _JOURNAL_TIME_RE)


def collect(
    shared_state: Any = None, log_lines: int = 40, tail_lines: int = 0
) -> Report:
    """Collects the report data, with at most `log_lines` entries of each
    warning and error section, and the last `tail_lines` app log records."""
    report = Report(
        ["PiFinder diagnostics", *_system_lines(), *app_lines(shared_state)]
    )

    def add(title: str, entries: List[str], kind: str = TEXT) -> None:
        report.sections.append((title, entries, kind))

    def add_text(title: str, text: str) -> None:
        add(title, text.rstrip().splitlines())

    add("Network", network_lines())
    add_text(
        "Failed services", run(["systemctl", "--failed", "--no-legend", "--plain"])
    )
    add("Diagnostics records", [r.path.name for r in diagnostics.records()] or ["none"])
    logs = log_files(utils.data_dir)
    records = _log_records(logs) if logs else []
    problems = collapse([r for r in records if _is_problem(r)], _RECORD_RE)
    add(
        "App log warnings and errors",
        problems[-log_lines:] if logs else ["no log"],
        PROBLEMS,
    )
    add(
        "Journal warnings, this boot",
        _journal_entries(_journal("-b", "-p", "warning", "-n", str(log_lines))),
        PROBLEMS,
    )
    add(
        "NetworkManager and wpa_supplicant, last lines",
        _journal_entries(
            _journal(
                "-b",
                "-u",
                "NetworkManager",
                "-u",
                "wpa_supplicant",
                "-n",
                str(NETWORK_JOURNAL_LINES),
            )
        ),
        PROBLEMS,
    )
    if _has_persistent_journal():
        add(
            "Journal errors, previous boot",
            _journal_entries(_journal("-b", "-1", "-p", "err", "-n", str(log_lines))),
            PROBLEMS,
        )
    tail = collapse(records, _RECORD_RE)[-tail_lines:] if tail_lines else []
    add("App log, last records", tail, TAIL)
    return report


def summary(shared_state: Any = None, log_lines: int = 40) -> str:
    return collect(shared_state, log_lines).text()


def _journal(*args: str) -> List[str]:
    return ["journalctl", "--no-pager", "-q", "-o", "short-iso", *args]


def redact_config(text: str) -> str:
    """The config with each position rounded to 1 degree and location names redacted."""
    try:
        config = json.loads(text)
    except ValueError:
        return "[config.json is not valid JSON]\n"

    def walk(value: Any, in_locations: bool = False) -> Any:
        if isinstance(value, dict):
            out: dict[str, Any] = {}
            for k, v in value.items():
                if (
                    k in _POSITION_KEYS
                    and isinstance(v, (int, float))
                    and not isinstance(v, bool)
                ):
                    out[k] = round(v)
                elif in_locations and k == "name" and isinstance(v, str):
                    out[k] = "<redacted>"
                else:
                    out[k] = walk(v, in_locations=in_locations or k == "locations")
            return out
        if isinstance(value, list):
            if in_locations:
                out_list = []
                for i, item in enumerate(value):
                    redacted = walk(item, in_locations=True)
                    if isinstance(redacted, dict) and "name" in redacted:
                        redacted["name"] = f"location-{i + 1}"
                    out_list.append(redacted)
                return out_list
            return [walk(v, in_locations=False) for v in value]
        return value

    return json.dumps(walk(config), indent=2)


def _zip_info_for_fd(arcname: str, fd: int) -> zipfile.ZipInfo:
    st = os.fstat(fd)
    # The Pi has no real-time clock: a file can have a date before 1980.
    date_time = time.localtime(st.st_mtime)[0:6]
    if date_time[0] < 1980:
        date_time = (1980, 1, 1, 0, 0, 0)
    info = zipfile.ZipInfo(arcname, date_time)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = (st.st_mode & 0xFFFF) << 16
    return info


def _write_logs(zipf: zipfile.ZipFile, data_dir: Path) -> None:
    """The newest BUNDLE_LOG_BYTES of the app logs. Of a larger file, the end."""
    budget = BUNDLE_LOG_BYTES
    for path in log_files(data_dir):
        if budget <= 0:
            break
        try:
            with open(path, "rb") as src:
                size = src.seek(0, os.SEEK_END)
                info = _zip_info_for_fd(f"logs/{path.name}", src.fileno())
                if size > budget:
                    # Start at a whole line: read on to the end of the line in
                    # which the cut is. One byte back for a cut at a line start.
                    src.seek(size - budget - 1)
                    src.readline()
                else:
                    src.seek(0)
                with zipf.open(info, "w") as dst:
                    shutil.copyfileobj(src, dst)
        except OSError:
            continue
        budget -= size


def write_bundle(f: IO[bytes], shared_state: Any = None) -> None:
    """Writes the diagnostics zip to the open file `f`."""
    data_dir = utils.data_dir
    with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as zipf:
        zipf.writestr("summary.txt", summary(shared_state, log_lines=200))
        journal_files = [("journal-this-boot.txt", _journal("-b", "-n", "20000"))]
        if _has_persistent_journal():
            journal_files.append(
                ("journal-previous-boot.txt", _journal("-b", "-1", "-n", "10000"))
            )
        journal_files.append(("kernel.txt", _journal("-k", "-b")))
        for name, args in journal_files:
            zipf.writestr(name, run(args, timeout=60))
        mount_journal = indi_drivers.server_journal()
        if mount_journal:
            zipf.writestr("indiserver-journal.txt", mount_journal)
        zipf.writestr(
            "system.txt",
            "".join(
                _section(" ".join(args), run(args))
                for args in (
                    ["systemctl", "list-units", "--all", "--no-pager", "pifinder*"],
                    ["nmcli", "general"],
                    ["nmcli", "-f", "NAME,TYPE,AUTOCONNECT", "connection", "show"],
                    ["nmcli", "device", "wifi", "list", "--rescan", "no"],
                    ["iw", "dev"],
                    ["iw", "reg", "get"],
                    ["ip", "address"],
                    ["df", "-h"],
                    ["lsblk", "-f"],
                    ["free", "-m"],
                )
            ),
        )
        _write_logs(zipf, data_dir)
        records = [("diagnostics", r.path) for r in diagnostics.records()]
        records += [("stop-logs", path) for path in stop_request.records()]
        for folder, path in records:
            try:
                zipf.write(path, f"{folder}/{path.name}")
            except OSError:
                continue
        notice = data_dir / "upgrade_failed.json"
        try:
            if notice.is_file():
                zipf.write(notice, "upgrade_failed.json")
        except OSError:
            pass
        config = data_dir / "config.json"
        try:
            if config.is_file():
                zipf.writestr("config.json", redact_config(_read(config, "")))
        except OSError:
            pass


def bundle_name() -> str:
    return f"pifinder-diagnostics-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}.zip"
