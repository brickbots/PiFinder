"""NixOS upgrade runner for PiFinder.

This module is intentionally small and standard-library only. It is launched by
systemd as root, writes the status file consumed by the UI, and guarantees a
terminal status for every non-reboot exit.
"""

from __future__ import annotations

import argparse
import bisect
import errno
import json
import logging
import os
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable

from PiFinder import (
    delta_updates,
    diagnostics,
    generations,
    timez,
    upgrade_report,
    utils,
)

logger = logging.getLogger("PiFinder.nixos_upgrade")

RUN_DIR = Path("/run/pifinder")
UPGRADE_REF_FILE = RUN_DIR / "upgrade-ref"
UPGRADE_SELECTION_FILE = RUN_DIR / "upgrade-selection.json"
UPGRADE_STATUS_FILE = RUN_DIR / "upgrade-status"
UPGRADE_LOG_FILE = RUN_DIR / "upgrade-nix.log"
CURRENT_BUILD_FILE = Path("/var/lib/pifinder/current-build.json")
# Build labels ("PR#534-38e7075", "v3.1.1-beta") by store path, for the
# rollback list: a generation's store path only carries the NixOS version.
# Display only; sys_utils.list_rollback_targets reads it.
BUILD_LABELS_FILE = Path("/var/lib/pifinder/build-labels.json")
MAX_BUILD_LABELS = 20
CAMERA_TYPE_FILE = Path("/var/lib/pifinder/camera-type")
# The attachment of the diagnostics record of a failed upgrade: the status,
# the store path, the error and the tail of the nix log.
FAILURE_ATTACHMENT = RUN_DIR / "upgrade-failure.txt"
# Sends the upgrade reports (nixos/services.nix).
REPORT_SERVICE = "pifinder-upgrade-report.service"
SYSTEM_PROFILE = "/nix/var/nix/profiles/system"
# Free space that the upgrade keeps on top of the download. The activation,
# the boot loader files and the app need space after the build.
SPACE_RESERVE_BYTES = 512 * 1024**2
NO_SPACE_TEXT = "No space left on device"
# Substrings (lowercase) that indicate a full file system in nix or SQLite
# errors from nix-daemon.
NO_SPACE_TEXTS = ("no space left on device", "database or disk is full")
# Arms pifinder-watchdog: present = the next boot is a trial of an unproven
# generation (roll back on failure); absent = committed system, never touched.
TRIAL_MARKER_FILE = Path("/var/lib/pifinder/trial-generation.json")
# PiFinder_data is a btrfs subvolume on btrfs cards (ADR 0039). Before each
# switch, a read-only snapshot of it goes to SNAPSHOT_DIR, on the same file
# system; the newest SNAPSHOT_KEEP stay. Restore is manual (ADR 0039).
DATA_DIR = Path("/home/pifinder/PiFinder_data")
SNAPSHOT_DIR = Path("/.snapshots")
SNAPSHOT_PREFIX = "PiFinder_data-"
SNAPSHOT_KEEP = 2
# The one-time btrfs balance after the migration (services.nix). An upgrade
# stops it; it starts again at the next boot.
BTRFS_TIDY_UNIT = "pifinder-btrfs-tidy.service"
# Data pack downloads compete with an OS upgrade for disk space, bandwidth and
# GC locks (ADR 0040). An upgrade stops it; it runs again after the reboot.
PACK_SERVICE_UNIT = "pifinder-packs.service"

# Time between two looks at a command that runs.
POLL_SECONDS = 0.5
# Nix keeps one hard link here for each different file in the store.
STORE_LINKS = Path("/nix/store/.links")
# The read position after the last entry of a folder, not a place in it.
END_POSITIONS = (2**31 - 1, 2**63 - 1)

RELEASE_CACHE = "https://cache.pifinder.io/pifinder-release"
DEV_CACHE = "https://cache.pifinder.io/pifinder"
CACHES = (DEV_CACHE, RELEASE_CACHE)
# Attic does not hold the paths that cache.nixos.org has. A patch for such a
# path is staged with its signed narinfo from here.
UPSTREAM_CACHE = "https://cache.nixos.org"

STORE_PATH_RE = re.compile(r"/nix/store/[a-z0-9]+-[A-Za-z0-9._+=?,-]+")
# The characters that a version keeps when it goes to a server. A label such
# as "PR#700-381c91f" has a "#", which starts a comment in a nix.conf value.
_VERSION_UNSAFE_RE = re.compile(r"[^A-Za-z0-9._+-]+")
# The longest version that goes to a server.
MAX_VERSION_TOKEN = 64

# nix's --dry-run prints e.g. "(0.0 KiB download, 894.9 MiB unpacked)". Attic
# narinfos carry no compressed FileSize, so the unpacked figure is the only
# whole-download size nix can report; we use it as the progress denominator.
_UNPACKED_RE = re.compile(r"([\d.]+)\s+(B|KiB|MiB|GiB|TiB)\s+unpacked")
_SIZE_UNITS = {"B": 1, "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3, "TiB": 1024**4}


def parse_unpacked_total(dry_output: str) -> int:
    m = _UNPACKED_RE.search(dry_output)
    if not m:
        return 0
    return int(float(m.group(1)) * _SIZE_UNITS[m.group(2)])


class UpgradeError(RuntimeError):
    """Generic upgrade failure."""


class UnavailableError(UpgradeError):
    """Selected store path is no longer available from configured caches."""


class NoSpaceError(UpgradeError):
    """The SD card has not enough free space for the upgrade."""

    def __init__(self, needed: int, free: int) -> None:
        super().__init__(f"not enough free space: {needed} bytes needed, {free} free")
        self.needed = needed
        self.free = free


@dataclass(frozen=True)
class ProgressEvent:
    action: str
    activity_id: int
    activity_type: int | None
    path: str | None
    done: int | None = None
    expected: int | None = None
    # copyPath (type 100) start: the binary cache the path is copied from.
    source: str | None = None


@dataclass(frozen=True)
class DownloadEstimate:
    paths: tuple[str, ...]
    # nix's dry-run "unpacked" byte total (0 if unknown). Per-path byte progress
    # streams live from the build's internal-json, so we keep no size map here.
    total_bytes: int = 0

    @property
    def path_count(self) -> int:
        return len(self.paths)


def write_status(status: str, status_file: Path = UPGRADE_STATUS_FILE) -> None:
    """Replace the status line in one step. The Software screen reads this
    file every frame; with a truncate-then-write it can read an empty file
    and draw one frame of the default screen, which shows as a flicker."""
    status_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = status_file.with_name(f".{status_file.name}.{os.getpid()}.tmp")
    tmp.write_text(status)
    os.replace(tmp, status_file)


def valid_store_path(ref: str) -> bool:
    return bool(STORE_PATH_RE.fullmatch(ref))


def parse_store_paths(text: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(STORE_PATH_RE.findall(text)))


def parse_progress_event(line: str) -> ProgressEvent | None:
    if not line.startswith("@nix "):
        return None
    try:
        payload = json.loads(line[5:])
    except json.JSONDecodeError:
        return None

    action = payload.get("action")
    activity_id = payload.get("id")
    if not isinstance(activity_id, int):
        return None

    # resProgress (type 105): fields = [done, expected, running, failed]. Used
    # for smooth within-path byte progress (summed over copyPath activities).
    if action == "result" and payload.get("type") == 105:
        fields = payload.get("fields")
        if (
            isinstance(fields, list)
            and len(fields) >= 2
            and isinstance(fields[0], int)
            and isinstance(fields[1], int)
        ):
            return ProgressEvent(
                "result", activity_id, None, None, fields[0], fields[1]
            )
        return None

    if action not in ("start", "stop"):
        return None

    activity_type = payload.get("type")
    if activity_type is not None and not isinstance(activity_type, int):
        activity_type = None

    path = None
    for value in payload.values():
        if isinstance(value, str):
            match = STORE_PATH_RE.search(value)
            if match:
                path = match.group(0)
                break

    # copyPath start: fields = [path, source cache, destination store].
    source = None
    fields = payload.get("fields")
    if (
        action == "start"
        and activity_type == 100
        and isinstance(fields, list)
        and len(fields) >= 2
        and isinstance(fields[1], str)
    ):
        source = fields[1]

    return ProgressEvent(action, activity_id, activity_type, path, source=source)


def _run_with_poll(
    args: list[str], poll: Callable[[int], None], timeout: int | None
) -> subprocess.CompletedProcess[str]:
    end = None if timeout is None else time.monotonic() + timeout
    with subprocess.Popen(
        args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    ) as process:
        while True:
            try:
                out, err = process.communicate(timeout=POLL_SECONDS)
                return subprocess.CompletedProcess(args, process.returncode, out, err)
            except subprocess.TimeoutExpired:
                if end is not None and time.monotonic() > end:
                    process.kill()
                    raise
            poll(process.pid)


def command(
    args: list[str],
    *,
    check: bool = True,
    timeout: int | None = None,
    input_text: str | None = None,
    poll: Callable[[int], None] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a command. ``poll(pid)`` is called each POLL_SECONDS while it runs,
    for a command that reports no progress of its own."""
    if poll is None:
        result = subprocess.run(
            args,
            input=input_text,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    else:
        result = _run_with_poll(args, poll, timeout)
    if check and result.returncode != 0:
        raise UpgradeError(
            f"{args[0]} failed rc={result.returncode}: {result.stderr.strip()}"
        )
    return result


def version_token(version: str) -> str:
    """`version` in the form that the servers get: "PR#700-381c91f" becomes
    "PR-700-381c91f". "Unknown" for a version without a usable character."""
    token = _VERSION_UNSAFE_RE.sub("-", version).strip("-")
    return token[:MAX_VERSION_TOKEN] or "Unknown"


def running_version_token() -> str:
    """version_token of the build that runs now. Never raises: the text is
    for the statistics of the servers only."""
    try:
        return version_token(utils.get_version())
    except Exception as exc:
        logger.warning("Could not read the running version: %s", exc)
        return version_token("")


def user_agent() -> str:
    """The User-Agent text of this device: "PiFinder/<version>", with the
    version of the build that runs now."""
    return f"PiFinder/{running_version_token()}"


def identify_requests() -> None:
    """Put user_agent() on each HTTP request of this process and of the nix
    commands that it starts. The cache and the delta server then log which
    version a device upgrades from. The version is not in nix.conf, because a
    build does not know its own label."""
    agent = user_agent()
    opener = urllib.request.build_opener()
    opener.addheaders = [("User-Agent", agent)]
    urllib.request.install_opener(opener)
    settings = [os.environ.get("NIX_CONFIG", ""), f"user-agent-suffix = {agent}"]
    os.environ["NIX_CONFIG"] = "\n".join(line for line in settings if line)


def path_exists(path: str) -> bool:
    return Path(path).exists()


# Availability of a build on the binary caches, kept distinct on purpose: a
# cache we cannot reach must never be reported as "the build is gone".
AVAILABLE = "available"
ABSENT = "absent"
UNREACHABLE = "unreachable"


def _narinfo_url(store_path: str, cache: str) -> str:
    digest = Path(store_path).name.split("-", 1)[0]
    return f"{cache.rstrip('/')}/{digest}.narinfo"


def classify_store_path(
    store_path: str, caches: Iterable[str] = CACHES, timeout: int = 15
) -> str:
    """Decide whether a build is downloadable, gone, or simply unreachable.

    Probes each cache's narinfo over HTTPS so a network failure is never
    mistaken for a deleted build:
      - AVAILABLE    already in the local store, or a cache serves the narinfo
      - ABSENT       every cache answered and at least one returned 404 — the
                     build really is gone
      - UNREACHABLE  no cache could be reached (offline / DNS / cache down), so
                     availability is unknown and the upgrade should be retried
    """
    if path_exists(store_path):
        return AVAILABLE

    saw_404 = False
    unreachable = False
    for cache in caches:
        url = _narinfo_url(store_path, cache)
        try:
            with urllib.request.urlopen(url, timeout=timeout) as resp:
                if resp.status == 200:
                    return AVAILABLE
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                saw_404 = True
            else:
                # 5xx and friends mean a troubled cache, not a deleted build.
                unreachable = True
        except (urllib.error.URLError, OSError, TimeoutError):
            unreachable = True

    if unreachable:
        return UNREACHABLE
    return ABSENT if saw_404 else UNREACHABLE


def estimate_download(store_path: str) -> DownloadEstimate:
    """Best-effort delta estimate: which paths nix will fetch, plus nix's own
    "unpacked" byte total from a dry-run. We deliberately do NOT query per-path
    sizes — the real byte progress streams live from the build's internal-json.
    An empty estimate must never block the actual build.
    """
    try:
        dry_result = command(
            ["nix-store", "--realise", "--dry-run", store_path],
            check=False,
            timeout=120,
        )
        dry = f"{dry_result.stdout}\n{dry_result.stderr}"
    except (subprocess.TimeoutExpired, OSError):
        return DownloadEstimate(())
    return DownloadEstimate(parse_store_paths(dry), parse_unpacked_total(dry))


# Paths per `nix-store --check-validity` call: one call per status update.
CHECK_BATCH = 100


def estimate_from_closure(
    store_path: str,
    closure: tuple[tuple[str, int], ...],
    progress: Callable[[int, int], None] | None = None,
    batch: int = CHECK_BATCH,
) -> DownloadEstimate | None:
    """The paths of `closure` that this device does not hold, with the sum of
    their NAR sizes: the same figures as the dry run, from a local check.
    `progress(done, total)` follows each batch. None when the closure is not
    the closure of `store_path` or a check fails; the caller then uses the
    dry run."""
    if not any(path == store_path for path, _size in closure):
        return None
    total = len(closure)
    missing: list[str] = []
    total_bytes = 0
    for start in range(0, total, batch):
        chunk = closure[start : start + batch]
        try:
            result = command(
                ["nix-store", "--check-validity", "--print-invalid"]
                + [path for path, _size in chunk],
                check=False,
                timeout=60,
            )
        except (subprocess.TimeoutExpired, OSError):
            return None
        if result.returncode != 0:
            logger.warning("check-validity failed: %s", result.stderr.strip())
            return None
        invalid = set(result.stdout.split())
        for path, size in chunk:
            if path in invalid:
                missing.append(path)
                total_bytes += size
        if progress:
            progress(start + len(chunk), total)
    return DownloadEstimate(tuple(missing), total_bytes)


def _short_pkg(path: str | None) -> str:
    """A screen-friendly package name from a store path: drop the
    /nix/store/<hash>- prefix and trim, e.g.
    '/nix/store/xxx-python3-3.13.11' -> 'python3-3.13.11'."""
    if not path:
        return ""
    return path.rsplit("/", 1)[-1].split("-", 1)[-1][:22]


class _DownloadProgress:
    """Best-effort download progress from nix's internal-json stream.

    Numerator = running sum of bytes copied across copyPath activities (their
    resProgress events); denominator = nix's dry-run "unpacked" total. So the
    bar moves *within* a path, not only when one finishes — and it names the
    package being copied. Status writes are throttled (the stream emits hundreds
    of thousands of events). Best-effort throughout: run_build wraps feed() so a
    bug here can never abort the upgrade.
    """

    def __init__(
        self,
        total_bytes: int,
        total_paths: int,
        status_file: Path,
        local_source: str | None = None,
        local_total: int = 0,
        writer: Callable[[str], None] | None = None,
    ):
        # writer gets each status line. Without one, the line goes to
        # status_file.
        self._writer = writer
        # Copies from local_source (the staged patch cache) are not downloads:
        # they are the "installing" step, counted in paths, not bytes.
        self.local_source = local_source.rstrip("/") if local_source else None
        self.local_total = local_total
        self._local: dict[int, str] = {}  # copyPath id -> short label
        self._local_done = 0
        self.total_bytes = total_bytes
        self.use_bytes = total_bytes > 0
        self.total_paths = total_paths
        self.status_file = status_file
        self._active: dict[int, str] = {}  # copyPath id -> short label
        self._done: dict[int, int] = {}  # copyPath id -> bytes copied
        self._expected: dict[int, int] = {}  # copyPath id -> expected bytes
        self._bytes = 0
        self._paths_seen = 0
        self._paths_done = 0
        self._label = ""
        self._last_written = -1
        # Only rewrite the status file every ~0.5% of the total (or 1 MiB).
        self._step = max(1 << 20, total_bytes // 200) if self.use_bytes else 0

    def feed(self, line: str) -> None:
        event = parse_progress_event(line)
        if event is None:
            return
        if event.action == "result":
            self._on_progress(event)
        elif event.action == "start" and event.activity_type == 100:
            self._on_start(event)
        elif event.action == "stop":
            # nix sends a stop with only the activity id, no type. _on_stop
            # ignores the ids it does not track.
            self._on_stop(event)

    def _on_start(self, event: ProgressEvent) -> None:
        if (
            self.local_source
            and event.source
            and event.source.rstrip("/") == self.local_source
        ):
            self._local[event.activity_id] = _short_pkg(event.path)
            self._write_installing(self._local[event.activity_id])
            return
        self._active[event.activity_id] = _short_pkg(event.path)
        self._paths_seen += 1
        self._label = self._active[event.activity_id] or self._label
        if not self.use_bytes:
            self._write_paths()

    def _on_progress(self, event: ProgressEvent) -> None:
        aid = event.activity_id
        if aid not in self._active:  # only copyPath activities we track
            return
        self._bytes += (event.done or 0) - self._done.get(aid, 0)
        self._done[aid] = event.done or 0
        if event.expected:
            self._expected[aid] = event.expected
        if self.use_bytes:
            pct = min(self._bytes, self.total_bytes)
            if pct - self._last_written >= self._step:
                self._write_bytes()

    def _on_stop(self, event: ProgressEvent) -> None:
        aid = event.activity_id
        if aid in self._local:
            label = self._local.pop(aid)
            self._local_done += 1
            self._write_installing(label)
            return
        if aid not in self._active:
            return
        label = self._active.pop(aid)
        self._paths_done += 1
        if self.use_bytes:
            full = self._expected.get(aid, self._done.get(aid, 0))
            self._bytes += full - self._done.get(aid, 0)
            self._done[aid] = full
            # show something still in flight, else the path that just finished
            self._label = next(iter(self._active.values()), label) or self._label
            self._write_bytes()
        else:
            self._write_paths()

    def _write_bytes(self) -> None:
        pct = min(self._bytes, self.total_bytes)
        self._last_written = pct
        msg = f"downloading {pct}/{self.total_bytes}"
        if self._label:
            msg += f" {self._label}"
        self._emit(msg)

    def _write_installing(self, label: str) -> None:
        total = max(self.local_total, self._local_done)
        msg = f"installing {self._local_done}/{total}"
        if label:
            msg += f" {label}"
        self._emit(msg)

    def _write_paths(self) -> None:
        denom = self.total_paths or self._paths_seen
        self._emit(f"downloading {self._paths_done}/{denom} paths")

    def _emit(self, msg: str) -> None:
        if self._writer is not None:
            self._writer(msg)
        else:
            write_status(msg, self.status_file)


def _log_tail_line(line: str) -> str | None:
    """Extract a diagnostic line from nix's internal-json output, or None for
    high-frequency progress/activity lines that would evict errors from the
    short log tail."""
    stripped = line.rstrip()
    if not stripped.startswith("@nix "):
        return stripped
    try:
        payload = json.loads(stripped[5:])
    except json.JSONDecodeError:
        return stripped
    action = payload.get("action")
    if action == "msg":
        msg = payload.get("msg")
        return msg if isinstance(msg, str) else stripped
    if action in ("result", "start", "stop", "setPhase"):
        return None
    return stripped


def run_build(
    store_path: str,
    estimate: DownloadEstimate,
    *,
    status_file: Path = UPGRADE_STATUS_FILE,
    log_file: Path = UPGRADE_LOG_FILE,
    substituter: str | None = None,
    patched_bytes: int = 0,
    patched_paths: int = 0,
    status_writer: Callable[[str], None] | None = None,
) -> int:
    """Download `store_path` with nix build. Each status line goes to
    status_writer, or to status_file without one."""

    def emit(msg: str) -> None:
        if status_writer is not None:
            status_writer(msg)
        else:
            write_status(msg, status_file)

    # The patched paths come from the local substituter, not the network.
    total_bytes = (
        max(estimate.total_bytes - patched_bytes, 1) if estimate.total_bytes else 0
    )
    total_paths = max(estimate.path_count - patched_paths, 0)
    if patched_paths > 0:
        # nix installs the patched paths from the local cache first.
        emit(f"installing 0/{patched_paths}")
    elif total_bytes > 0:
        emit(f"downloading 0/{total_bytes}")
    else:
        emit(f"downloading 0/{total_paths} paths")

    # Signatures are checked against the trusted-public-keys in the device's
    # Nix config only. A cache key rotation needs a release that trusts the
    # new key first.
    build_args = [
        "nix",
        "--log-format",
        "internal-json",
        "build",
        store_path,
        "--max-jobs",
        "0",
        "--no-link",
    ]
    if substituter:
        # The staged delta cache (delta_updates). Its narinfo is the signed
        # one from the binary cache, so the same signature check applies.
        build_args += ["--option", "extra-substituters", substituter]

    progress = _DownloadProgress(
        total_bytes,
        total_paths,
        status_file,
        local_source=substituter,
        local_total=patched_paths,
        writer=status_writer,
    )
    tail: deque[str] = deque(maxlen=40)
    raw_tail: deque[str] = deque(maxlen=40)

    process = subprocess.Popen(
        build_args,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert process.stdout is not None
    for line in process.stdout:
        raw_tail.append(line.rstrip())
        diag_line = _log_tail_line(line)
        if diag_line is not None:
            tail.append(diag_line)
        # Progress is a nice-to-have: never let an accounting bug stall the
        # stream (which would deadlock the build) or abort the upgrade.
        try:
            progress.feed(line)
        except Exception:
            logger.debug("progress tracking error", exc_info=True)
    return_code = process.wait()

    kept = list(tail or raw_tail)
    # Persist only a short tail for diagnostics — not the ~800k-line stream.
    # Atomic O_EXCL tempfile + replace avoids following a symlink planted in
    # the pifinder-owned /run/pifinder directory.
    try:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=log_file.parent,
                prefix=f".{log_file.name}.",
                suffix=".tmp",
                delete=False,
            ) as fh:
                tmp_path = Path(fh.name)
                fh.write("\n".join(kept) + "\n")
                fh.flush()
                os.fchmod(fh.fileno(), 0o644)
            os.replace(tmp_path, log_file)
            tmp_path = None
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
    except OSError:
        logger.debug("could not write upgrade log tail", exc_info=True)

    if return_code != 0:
        logger.error("nix build failed rc=%s; tail=%s", return_code, kept)
    return return_code


def load_selection(selection_file: Path = UPGRADE_SELECTION_FILE) -> dict:
    try:
        with selection_file.open() as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        pass
    return {}


def remember_build_label(
    store_path: str, label: str, labels_file: Path = BUILD_LABELS_FILE
) -> None:
    """Keep the label of a build for the rollback list (newest last, at most
    MAX_BUILD_LABELS). Never raises: the labels are for display only."""
    try:
        labels = json.loads(labels_file.read_text())
        if not isinstance(labels, dict):
            labels = {}
    except (OSError, ValueError):
        labels = {}
    labels.pop(store_path, None)
    labels[store_path] = label
    while len(labels) > MAX_BUILD_LABELS:
        labels.pop(next(iter(labels)))
    try:
        labels_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = labels_file.with_name(f".{labels_file.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(labels, indent=1) + "\n")
        os.replace(tmp, labels_file)
    except OSError as exc:
        logger.warning("Could not store the build label: %s", exc)


def persist_current_build(store_path: str, selection: dict) -> None:
    """Record the build that the upgrade activates. Display metadata only:
    a write failure logs a warning and never aborts an activated upgrade."""
    try:
        CURRENT_BUILD_FILE.parent.mkdir(parents=True, exist_ok=True)
        # The build this upgrade leaves is the likely rollback target: keep its
        # label before current-build.json names the new one.
        try:
            previous = json.loads(CURRENT_BUILD_FILE.read_text())
            if previous.get("store_path") and previous.get("version"):
                remember_build_label(previous["store_path"], previous["version"])
        except (OSError, ValueError, AttributeError):
            pass
        data = {
            "store_path": store_path,
            "version": selection.get("version") or selection.get("label") or store_path,
            "label": selection.get("label"),
            "channel": selection.get("channel"),
        }
        tmp = CURRENT_BUILD_FILE.with_name(
            f".{CURRENT_BUILD_FILE.name}.{os.getpid()}.tmp"
        )
        tmp.write_text(json.dumps(data, sort_keys=True) + "\n")
        os.replace(tmp, CURRENT_BUILD_FILE)
        remember_build_label(store_path, str(data["version"]))
    except OSError as exc:
        logger.warning("Could not persist current build metadata: %s", exc)


def begin_report(store_path: str, camera: str) -> upgrade_report.UpgradeReport:
    """The record of this upgrade for the result report (upgrade_report).
    When the user does not send reports, the record stores nothing, and the
    records of earlier upgrades go. Never raises."""
    try:
        if not upgrade_report.enabled():
            upgrade_report.clear()
            return upgrade_report.UpgradeReport()
        selection = load_selection()
        target = selection.get("version") or selection.get("label")
        # A build without a label reports the start of its store hash.
        target = target or store_path.rsplit("/", 1)[-1][:8]
        return upgrade_report.begin(
            running_version_token(), version_token(str(target)), store_path, camera
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not record the upgrade report: %s", exc)
        return upgrade_report.UpgradeReport()


def end_report(report: upgrade_report.UpgradeReport, result: str) -> None:
    """Set the result of an upgrade that ends before the reboot, and start the
    service that sends the reports. The runner does not send them itself: while
    it waits for a slow server, the user cannot start the upgrade again. Never
    raises."""
    try:
        report.finish(result)
        if report.path is not None:
            command(["systemctl", "start", "--no-block", REPORT_SERVICE])
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not send the upgrade report: %s", exc)


def fallback_system(
    boot_target: str | Path, running: Path = Path("/run/current-system")
) -> Path:
    """The system that a failed trial of `boot_target` goes back to.

    Normally this is the running system. In recovery mode (ADR 0038) the
    running system can be the one whose app fails, so the fallback is the
    newest confirmed generation that cannot boot `boot_target`. Without one
    it is the running system.
    """
    if generations.recovery_mode_active():
        try:
            confirmed = generations.newest_confirmed(exclude=str(boot_target))
        except OSError as exc:
            logger.warning("cannot read the confirmed generations: %s", exc)
            confirmed = None
        if confirmed is not None:
            return confirmed
    return running


def arm_trial_marker(boot_target: Path) -> None:
    """Arm the boot-health watchdog for the next boot.

    Records the known-good system (fallback_system) and the generation the
    next boot is expected to run, so pifinder-watchdog can roll back if that
    generation fails its first boot. The watchdog deletes the marker once the
    new generation proves healthy (commit); no marker means a committed
    system, which is never auto-rolled-back.

    Best-effort: a marker failure must not block the upgrade — it only means
    this upgrade proceeds without the automatic safety net.
    """
    try:
        previous = fallback_system(boot_target).resolve()
        new = boot_target.resolve()
        TRIAL_MARKER_FILE.parent.mkdir(parents=True, exist_ok=True)
        TRIAL_MARKER_FILE.write_text(
            json.dumps({"previous": str(previous), "new": str(new)}, sort_keys=True)
            + "\n"
        )
    except OSError as exc:
        logger.warning("could not arm trial marker: %s", exc)


def arm_boot_counter(
    previous: Path = Path("/run/current-system"), boot_target: str | None = None
) -> None:
    """Arm the U-Boot boot counter for the trial boot (ADR 0038).

    If the new generation stops before the watchdog runs (in the initrd, or
    with a kernel panic), U-Boot counts the restarts and, after three, boots
    the extlinux entry of `previous`, the system that runs now. In recovery
    mode, with `boot_target` given, it is fallback_system(boot_target). The
    watchdog stops the counter when a boot is healthy.

    Best-effort: without the counter the upgrade still has the watchdog.
    """
    try:
        if boot_target is not None:
            previous = fallback_system(boot_target, previous)
        command(
            ["pifinder-bootcount", "arm", str(previous.resolve())],
            check=False,
        )
    except Exception as exc:  # noqa: BLE001 — must never stop the upgrade
        logger.warning("could not arm the boot counter: %s", exc)


def fstab_root(system: Path) -> tuple[str, str] | None:
    """(device, fs type) of / in the etc/fstab of `system`, or None."""
    try:
        text = (system / "etc" / "fstab").read_text()
    except OSError:
        return None
    for line in text.splitlines():
        fields = line.split()
        if len(fields) >= 3 and not fields[0].startswith("#") and fields[1] == "/":
            return fields[0], fields[2]
    return None


def mounted_root(mounts: Path = Path("/proc/mounts")) -> tuple[str, str]:
    """(device, fs type) of the root file system that is mounted now."""
    root = ("", "")
    for line in mounts.read_text().splitlines():
        fields = line.split()
        if len(fields) >= 3 and fields[1] == "/":
            # The last entry for / is the one on top.
            root = (fields[0], fields[2])
    return root


def check_root_mountable(system: Path) -> None:
    """Raise UpgradeError if `system` cannot mount the root file system.

    A build whose etc/fstab names a root device this device does not have
    (for example a disk label from another image) stops in the initrd before
    anything can roll it back. So refuse it before activation.
    """
    target = fstab_root(system)
    if target is None:
        raise UpgradeError(f"{system} has no root file system in etc/fstab")
    device, fs_type = target
    root_device, root_type = mounted_root()
    if not Path(device).exists() or (
        Path(device).resolve() != Path(root_device).resolve()
    ):
        raise UpgradeError(
            f"{system} mounts / from {device}, but the root file system "
            f"is {root_device}"
        )
    if fs_type != "auto" and fs_type != root_type:
        raise UpgradeError(
            f"{system} mounts / as {fs_type}, but the root file system is {root_type}"
        )


def snapshot_name(store_path: str, now: datetime) -> str:
    """PiFinder_data-<UTC time>-<first 8 of the target hash>. The time comes
    first, so the names sort by age."""
    digest = Path(store_path).name[:8]
    return f"{SNAPSHOT_PREFIX}{now.strftime('%Y%m%dT%H%M%SZ')}-{digest}"


def snapshot_user_data(
    store_path: str,
    data_dir: Path = DATA_DIR,
    snapshot_dir: Path = SNAPSHOT_DIR,
    keep: int = SNAPSHOT_KEEP,
) -> str | None:
    """Take a read-only snapshot of PiFinder_data before the switch and keep
    the newest `keep`. Returns the snapshot path, or None when there is none.
    Every failure only logs a warning: a snapshot must never stop an upgrade.
    """
    try:
        show = command(
            ["btrfs", "subvolume", "show", str(data_dir)], check=False, timeout=30
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        logger.warning("no PiFinder_data snapshot: %s", exc)
        return None
    if show.returncode != 0:
        logger.info("PiFinder_data is not a btrfs subvolume; no snapshot")
        return None

    target = snapshot_dir / snapshot_name(store_path, timez.utc_now())
    try:
        snapshot_dir.mkdir(mode=0o700, exist_ok=True)
        result = command(
            ["btrfs", "subvolume", "snapshot", "-r", str(data_dir), str(target)],
            check=False,
            timeout=60,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        logger.warning("PiFinder_data snapshot failed: %s", exc)
        return None
    if result.returncode != 0:
        logger.warning("PiFinder_data snapshot failed: %s", result.stderr.strip())
        return None
    logger.info("PiFinder_data snapshot: %s", target)

    snapshots = sorted(
        p for p in snapshot_dir.iterdir() if p.name.startswith(SNAPSHOT_PREFIX)
    )
    for old in snapshots[: max(len(snapshots) - keep, 0)]:
        try:
            command(["btrfs", "subvolume", "delete", str(old)], check=False, timeout=60)
        except (subprocess.TimeoutExpired, OSError) as exc:
            logger.warning("cannot delete old snapshot %s: %s", old, exc)
    return str(target)


def stop_btrfs_tidy() -> None:
    """Stop the one-time balance: it must not compete with the download and
    the switch. The stop cancels the balance; it runs again at the next boot."""
    try:
        command(
            ["systemctl", "stop", "--no-ask-password", BTRFS_TIDY_UNIT],
            check=False,
            timeout=120,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        logger.warning("cannot stop %s: %s", BTRFS_TIDY_UNIT, exc)


def stop_pack_service() -> None:
    """Stop any running data-pack download so it does not compete with an OS
    upgrade for disk space, bandwidth or nix-store locks."""
    try:
        command(
            ["systemctl", "stop", "--no-ask-password", PACK_SERVICE_UNIT],
            check=False,
            timeout=120,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        logger.warning("cannot stop %s: %s", PACK_SERVICE_UNIT, exc)


def selected_camera(default_camera: str) -> str:
    """The camera type that the user selected, or `default_camera`."""
    try:
        return CAMERA_TYPE_FILE.read_text().strip()
    except OSError:
        return default_camera


def activate_system(store_path: str, default_camera: str) -> None:
    write_status("activating")
    previous_profile: str | None = None
    try:
        profile_path = Path(SYSTEM_PROFILE)
        if profile_path.exists():
            previous_profile = str(profile_path.resolve(strict=True))
    except OSError:
        previous_profile = None

    command(["nix-env", "-p", SYSTEM_PROFILE, "--set", store_path])

    try:
        camera = selected_camera(default_camera)

        # Whether the chosen camera boots via a specialisation entry is a property
        # of the NEW build, so ask the new store path — never compare against
        # --default-camera, which is the RUNNING generation's base camera. When the
        # two builds disagree about the base (e.g. an imx477-base device upgrading
        # onto an imx462-base build), that comparison concludes "camera is the
        # base, nothing to do" and reboots into the wrong DTB, killing the camera.
        specialisation = (
            Path(store_path) / "specialisation" / camera if camera else None
        )
        if specialisation is not None and specialisation.is_dir():
            # The specialisation has its own toplevel — arm the watchdog with
            # what will actually be running after reboot.
            arm_trial_marker(specialisation)
            command([str(specialisation / "bin/switch-to-configuration"), "boot"])
            set_extlinux_default(camera, store_path)
            return

        arm_trial_marker(Path(store_path))
        command([str(Path(store_path) / "bin/switch-to-configuration"), "boot"])
        set_extlinux_default(camera or default_camera, store_path)
    except Exception:
        # Leave the system profile pointing at the previous generation when
        # bootloader activation fails so a later reboot does not enter a
        # half-activated generation.
        if previous_profile and previous_profile != store_path:
            try:
                command(
                    ["nix-env", "-p", SYSTEM_PROFILE, "--set", previous_profile],
                    check=False,
                )
            except Exception as revert_exc:  # noqa: BLE001
                logger.warning("cannot revert system profile: %s", revert_exc)
        try:
            TRIAL_MARKER_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def set_extlinux_default(camera: str, store_path: str | None = None) -> None:
    """Point the extlinux DEFAULT at the selected camera's boot entry.

    Device-tree overlays load only at boot, and the generic-extlinux builder
    rewrites DEFAULT to the base camera on every activation — so without this an
    upgrade would reboot into the base camera's DTB regardless of the device's
    chosen camera. Best-effort: the helper leaves a bootable DEFAULT in place if
    the entry is missing, so a hiccup here never blocks the upgrade.

    The helper maps camera name -> boot entry using its build's own base-camera
    constant, so it must come from the NEW store path when available: the
    running generation's copy applies the OLD base mapping to the NEW entries
    and picks the wrong one whenever the two builds' base cameras differ.
    """
    helper = "set-extlinux-default"
    if store_path:
        candidate = Path(store_path) / "sw/bin/set-extlinux-default"
        if candidate.exists():
            helper = str(candidate)
    command([helper, camera], check=False)


def free_bytes(path: Path = Path("/nix/store")) -> int:
    """The free bytes on the file system of `path`, for an unprivileged
    process. 0 when the file system cannot be read."""
    try:
        st = os.statvfs(path)
    except OSError as exc:
        logger.warning("cannot read the free space of %s: %s", path, exc)
        return 0
    return st.f_bavail * st.f_frsize


def _folder_marks(folder: Path) -> list[int]:
    """The read positions in a folder, one for each block of entries that the
    kernel gives. The positions go up in btrfs and in ext4, but their steps
    are not equal, so progress is a count of these marks."""
    marks: list[int] = []
    try:
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return marks
    try:
        # scandir reads through a copy of fd, which has the same position.
        with os.scandir(fd) as entries:
            for _entry in entries:
                position = os.lseek(fd, 0, os.SEEK_CUR)
                if position not in END_POSITIONS and position not in marks[-1:]:
                    marks.append(position)
    except OSError as exc:
        logger.warning("cannot read %s: %s", folder, exc)
        return []
    finally:
        os.close(fd)
    return marks


def _read_position(pid: int, folder: Path, proc: Path = Path("/proc")) -> int | None:
    """How far the process is in a folder that it reads now."""
    try:
        for fd in os.listdir(proc / str(pid) / "fd"):
            if os.readlink(proc / str(pid) / "fd" / fd) == str(folder):
                info = (proc / str(pid) / "fdinfo" / fd).read_text()
                return int(info.split()[1])
    except (OSError, ValueError, IndexError):
        # The process closed the file, or it stopped.
        pass
    return None


def collect_garbage(phase: str) -> None:
    """Delete the store paths that no generation uses. These are the paths
    that a failed download left, and the paths of deleted generations.

    Nix reports no progress. It first deletes the paths, for which the status
    is ``phase`` alone. Then it looks at each file in STORE_LINKS, which is
    long on an SD card. For that part the status is "<phase> <done>/<total>".
    """
    write_status(phase)
    marks = _folder_marks(STORE_LINKS)
    last = 0

    def report(pid: int) -> None:
        nonlocal last
        position = _read_position(pid, STORE_LINKS)
        if position is None or not marks:
            return
        done = bisect.bisect_right(marks, position)
        if done > last:
            last = done
            write_status(f"{phase} {done}/{len(marks)}")

    try:
        command(["nix-store", "--gc"], check=False, timeout=1800, poll=report)
    except (subprocess.TimeoutExpired, OSError) as exc:
        logger.warning("nix-store --gc failed: %s", exc)


def _unconfirmed_generation_numbers(
    profile_dir: Path | None = None,
    ledger: Path | None = None,
) -> list[str]:
    """Generation numbers that are neither confirmed nor the current boot
    default, so space cleanup can drop failed trials before touching
    confirmed rollback targets."""
    profile_dir = profile_dir or generations.PROFILE_DIR
    ledger = ledger or generations.CONFIRMED_LEDGER
    confirmed = generations.read_ledger(ledger)
    if not confirmed:
        return []
    try:
        current_default = os.path.realpath(profile_dir / "system")
    except OSError:
        current_default = ""
    drop: list[str] = []
    for number, link in generations.generation_links(profile_dir):
        try:
            target = os.path.realpath(link)
        except OSError:
            continue
        if target == current_default:
            continue
        if generations.confirmed_system(link, confirmed) is None:
            drop.append(str(number))
    return drop


def _prune_pack_profiles(*, keep_rollback: bool) -> int:
    """Unlink old pack profile generations so the next `collect_garbage()`
    can reclaim their shards. Local import avoids a circular dependency with
    `pack_service`."""
    from PiFinder import pack_service

    try:
        return pack_service.prune_all_profiles(
            keep_rollback=keep_rollback, delete=False
        )
    except Exception as exc:
        logger.warning("cannot prune pack profiles: %s", exc)
        return 0


def ensure_space(download_bytes: int) -> None:
    """Make sure that the download and SPACE_RESERVE_BYTES fit on the card.

    When the space is too small, the upgrade prunes orphaned pack profile
    links and deletes unused store paths. Then, outside recovery mode, it
    deletes unconfirmed old generations first (preserving confirmed rollback
    targets), then old generations except the two newest, and finally any
    non-current pack rollback generations, running garbage collection after
    each step. Raises NoSpaceError when the space is still too small.
    """
    needed = download_bytes + SPACE_RESERVE_BYTES
    free = free_bytes()
    if free >= needed:
        return
    logger.warning("%d bytes free, %d needed: freeing space", free, needed)
    _prune_pack_profiles(keep_rollback=True)
    collect_garbage("freeing")
    free = free_bytes()
    if free >= needed:
        return
    # Recovery mode keeps all generations: the newest confirmed one can be
    # older than the two newest (fallback_system).
    if not generations.recovery_mode_active():
        unconfirmed = _unconfirmed_generation_numbers()
        if unconfirmed:
            try:
                command(
                    [
                        "nix-env",
                        "--delete-generations",
                        *unconfirmed,
                        "-p",
                        SYSTEM_PROFILE,
                    ],
                    check=False,
                    timeout=300,
                )
            except (subprocess.TimeoutExpired, OSError) as exc:
                logger.warning("cannot delete unconfirmed generations: %s", exc)
            _prune_pack_profiles(keep_rollback=True)
            collect_garbage("freeing")
            free = free_bytes()
            if free >= needed:
                return
        try:
            command(
                ["nix-env", "--delete-generations", "+2", "-p", SYSTEM_PROFILE],
                check=False,
                timeout=300,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            logger.warning("cannot delete old generations: %s", exc)
        _prune_pack_profiles(keep_rollback=True)
        collect_garbage("freeing")
        free = free_bytes()
        if free >= needed:
            return
        if _prune_pack_profiles(keep_rollback=False) > 0:
            collect_garbage("freeing")
            free = free_bytes()
            if free >= needed:
                return
    raise NoSpaceError(needed, free)


def _mentions_no_space(text: str) -> bool:
    lower = text.lower()
    return any(phrase in lower for phrase in NO_SPACE_TEXTS)


def log_says_no_space(log_file: Path | None = None) -> bool:
    """True when the tail of the nix log reports a full file system."""
    log_file = log_file or UPGRADE_LOG_FILE
    try:
        return _mentions_no_space(log_file.read_text())
    except OSError:
        return False


def is_no_space(exc: BaseException) -> bool:
    """True when `exc` comes from a full file system."""
    if isinstance(exc, NoSpaceError):
        return True
    if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
        return True
    return _mentions_no_space(str(exc))


def write_diagnostics(
    event: str,
    status: str,
    store_path: str,
    exc: BaseException,
    attachment: Path | None = None,
    log_file: Path | None = None,
) -> None:
    """Write the diagnostics record of a failed upgrade (ADR 0038): the
    status, the store path, the error and the tail of the nix log. The
    record stays after a restart, and it is on the FAT partition and the
    Samba share."""
    attachment = attachment or FAILURE_ATTACHMENT
    log_file = log_file or UPGRADE_LOG_FILE
    try:
        tail = log_file.read_text().splitlines()[-40:]
    except OSError:
        tail = []
    text = "\n".join(
        [
            f"Status: {status}",
            f"Store path: {store_path}",
            f"Error: {str(exc)[:2000]}",
            "Nix log, last lines:",
            *tail,
            "",
        ]
    )
    try:
        attachment.parent.mkdir(parents=True, exist_ok=True)
        attachment.write_text(text)
        command(
            [diagnostics.WRITER, event, status, str(attachment)],
            check=False,
            timeout=120,
        )
    except Exception as exc_write:  # noqa: BLE001 — a failure path calls this
        logger.warning("cannot write the diagnostics record: %s", exc_write)


def cleanup_old_generations() -> None:
    # Keep the 3 newest generations: current + 2 rollback targets (surfaced in
    # the Software screen's Rollback channel). Recovery mode deletes none: the
    # newest confirmed generation can be older than the 3 newest, and a failed
    # trial goes back to it (fallback_system).
    if generations.recovery_mode_active():
        logger.info("recovery mode: old generations stay")
        return
    write_status("cleaning")
    command(
        ["nix-env", "--delete-generations", "+3", "-p", SYSTEM_PROFILE],
        check=False,
    )
    collect_garbage("cleaning")


def run_upgrade(ref_file: Path, default_camera: str) -> int:
    terminal = False
    selected_unavailable = False
    store_path = ""
    report = upgrade_report.UpgradeReport()
    try:
        write_status("starting")
        stop_btrfs_tidy()
        stop_pack_service()
        store_path = ref_file.read_text().strip()
        if not valid_store_path(store_path):
            raise UpgradeError(f"invalid store path: {store_path!r}")
        report = begin_report(store_path, selected_camera(default_camera))

        write_status("checking")
        # Open the delta session first: the server starts to patch this step
        # while the device works out which paths are missing. The reply lists
        # the target closure, so a local check with a count replaces the
        # dry run; an older server or a failed check uses the dry run.
        session = delta_updates.open_session(store_path)
        estimate = None
        if session is not None and session.closure:
            estimate = estimate_from_closure(
                store_path,
                session.closure,
                progress=lambda done, total: write_status(f"checking {done}/{total}"),
            )
            if estimate is None:
                write_status("checking")
        if estimate is None:
            estimate = estimate_download(store_path)
        report.add(new_bytes=estimate.total_bytes)
        report.step(upgrade_report.STEP_SPACE)
        ensure_space(estimate.total_bytes)
        report.step(upgrade_report.STEP_PATCH)
        staged = delta_updates.prefetch_deltas(
            store_path,
            estimate.paths,
            CACHES + (UPSTREAM_CACHE,),
            progress=lambda step, done, total: write_status(
                f"patching {step} {done}/{total}"
            ),
            session=session.token if session is not None else None,
            work_root=delta_updates.WORK_ROOT / "upgrade",
        )
        # The staged patches use space on the card. When the build does not
        # fit next to them, the build downloads the full paths.
        if staged.url and free_bytes() < estimate.total_bytes + SPACE_RESERVE_BYTES:
            logger.warning("no space for the build next to the patches")
            staged.cleanup()
            staged = delta_updates.StagedCache()
            ensure_space(estimate.total_bytes)
        report.add(patched_bytes=staged.nar_bytes)
        report.step(upgrade_report.STEP_DOWNLOAD)
        try:
            build_rc = run_build(
                store_path,
                estimate,
                substituter=staged.url,
                patched_bytes=staged.nar_bytes,
                patched_paths=staged.count,
            )
        finally:
            staged.cleanup()
        if build_rc != 0:
            if log_says_no_space():
                raise NoSpaceError(
                    estimate.total_bytes + SPACE_RESERVE_BYTES, free_bytes()
                )
            availability = classify_store_path(store_path)
            if availability == ABSENT:
                selected_unavailable = True
                write_status("unavailable")
                terminal = True
                raise UnavailableError(
                    f"{store_path} is no longer on configured caches"
                )
            if availability == UNREACHABLE:
                # Couldn't reach the caches to download — a connection problem,
                # not a missing build. Retryable, so don't claim it's gone.
                write_status("connfail")
                terminal = True
                raise UpgradeError(f"caches unreachable for {store_path}")
            raise UpgradeError(f"nix build failed rc={build_rc}")

        report.step(upgrade_report.STEP_ACTIVATE)
        selection = load_selection()
        check_root_mountable(Path(store_path))
        snapshot_user_data(store_path)
        activate_system(store_path, default_camera)
        arm_boot_counter(boot_target=store_path)
        persist_current_build(store_path, selection)
        cleanup_old_generations()
        report.step(upgrade_report.STEP_REBOOT)
        write_status("rebooting")
        command(["systemctl", "reboot"])
        terminal = True
        return 0
    except UnavailableError:
        end_report(report, upgrade_report.UNAVAILABLE)
        return 1
    except Exception as exc:
        logger.exception("upgrade failed: %s", exc)
        # A build that is gone or a cache that cannot be reached is not a
        # fault of the device: the status says it, and no record is written.
        if terminal or selected_unavailable:
            end_report(report, upgrade_report.UNREACHABLE)
            return 1
        if is_no_space(exc):
            # Delete what the failed download left, so that the app and the
            # next boot have space.
            collect_garbage("freeing")
            needed = getattr(exc, "needed", 0)
            free = free_bytes()
            status = f"nospace {needed} {free}"
            write_status(status)
            write_diagnostics("update-nospace", status, store_path, exc)
            end_report(report, upgrade_report.NO_SPACE)
            return 1
        write_status("failed")
        write_diagnostics("update-failed", "failed", store_path, exc)
        end_report(report, upgrade_report.FAILED)
        return 1


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ref-file", type=Path, default=UPGRADE_REF_FILE)
    parser.add_argument("--default-camera", default="imx462")
    args = parser.parse_args(list(argv) if argv is not None else None)
    logging.basicConfig(level=logging.INFO)
    identify_requests()
    return run_upgrade(args.ref_file, args.default_camera)


if __name__ == "__main__":
    raise SystemExit(main())
