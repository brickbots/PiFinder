import os
import errno
import fcntl
import socket
import tempfile
import time
import logging
import json
from pathlib import Path
from typing import Optional
import importlib

from PiFinder.clock import optional_unix_time

logger = logging.getLogger("Utils")


home_dir = Path.home()
# Repo root, anchored on this file (python/PiFinder/utils.py) so paths
# resolve regardless of cwd. All other modules derive paths from here.
pifinder_dir = Path(__file__).resolve().parents[2]
assert (pifinder_dir / "astro_data").is_dir(), f"repo root not at {pifinder_dir}"
astro_data_dir = pifinder_dir / "astro_data"
data_dir = Path(Path.home(), "PiFinder_data")
pifinder_db = astro_data_dir / "pifinder_objects.db"
observations_db = data_dir / "observations.db"
# The device's single identity file. The image build writes the store path
# (and the version, for a release image). Every upgrade rewrites it with the
# version, label and channel from the update manifest, which maps store paths
# to versions.
current_build_json = Path("/var/lib/pifinder/current-build.json")
# Version labels by store path. The upgrade writes the label of each build it
# installs and of the build it leaves (nixos_upgrade.remember_build_label).
# A rollback removes current_build_json, and get_version then finds the label
# of the running build here.
build_labels_json = Path("/var/lib/pifinder/build-labels.json")
# Part of the store path name of every PiFinder system (networking.hostName is
# "pifinder"). A NixOS development computer also has /run/current-system, but
# its system name does not contain this text.
pifinder_system_marker = "-nixos-system-pifinder"
# The booted system's own toplevel — ground truth for "what is actually
# running". current_build_json is written at upgrade time, before the reboot,
# so it can outlive a failed boot or a rollback; this symlink cannot.
running_system_link = Path("/run/current-system")


def sd_notify(state: str) -> None:
    """Send a systemd service notification (e.g. "READY=1").

    The app's readiness signal is what the boot watchdog's health check keys
    off (pifinder.service is Type=notify). Outside systemd — development
    runs, tests — NOTIFY_SOCKET is unset and this is a silent no-op; a
    notification failure must never be able to break the app itself.
    """
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    if addr.startswith("@"):
        # Abstract-namespace socket (leading @ in the env var)
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.connect(addr)
            sock.sendall(state.encode())
    except OSError as e:
        logger.warning("sd_notify failed (harmless outside systemd): %s", e)


def running_system_store_path() -> Optional[str]:
    """Store path the system is actually running, or None when unavailable.

    Reflects the booted generation, so it stays correct across a failed reboot,
    a manual rollback, or a watchdog revert — cases where current_build_json,
    written before the reboot, still names the build that was merely selected.
    None off-device (no /run/current-system symlink into the Nix store).
    """
    try:
        if not running_system_link.is_symlink():
            return None
        resolved = os.path.realpath(running_system_link)
    except OSError:
        return None
    return resolved if resolved.startswith("/nix/store/") else None


def build_is_running(store_path: Optional[str]) -> bool:
    """Whether store_path is the running system, directly or as the base of the
    running camera specialisation.

    A camera specialisation boots <base>/specialisation/<cam> — a different
    store path from the recorded base — so a plain equality check would flag
    every specialised device as stale. When the running path can't be read
    (e.g. off-device), assume a match rather than cry stale.
    """
    if not store_path:
        return False
    running = running_system_store_path()
    if running is None:
        return True
    if os.path.realpath(store_path) == running:
        return True
    spec_dir = os.path.join(store_path, "specialisation")
    try:
        specs = os.listdir(spec_dir)
    except OSError:
        return False
    return any(
        os.path.realpath(os.path.join(spec_dir, name)) == running for name in specs
    )


def _store_path_hash(store_path: str) -> str:
    """The 8-char store-hash prefix of a build, or "Unknown"."""
    name = store_path.rsplit("/", 1)[-1]
    return name.split("-", 1)[0][:8] if name else "Unknown"


def _running_pifinder_system() -> Optional[str]:
    """Store path of the running system when it is a PiFinder system, else None.

    None in development runs: off NixOS there is no /run/current-system, and on
    a NixOS development computer the running system is not a PiFinder build.
    """
    running = running_system_store_path()
    if running and pifinder_system_marker in running.rsplit("/", 1)[-1]:
        return running
    return None


def _read_current_build() -> dict:
    """The contents of current_build_json, or {} when it is absent or invalid."""
    try:
        with open(current_build_json, "r") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _remembered_label() -> Optional[str]:
    """The label that build_labels_json has for the running build, or None.

    The labels are keyed by the base store path. build_is_running also matches
    a running camera specialisation of that base. The newest entry is last.
    """
    try:
        labels = json.loads(build_labels_json.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(labels, dict):
        return None
    for store_path, label in reversed(list(labels.items())):
        if isinstance(label, str) and label and build_is_running(store_path):
            return label
    return None


def get_version() -> str:
    """Best available version string for the running build.

    The upgrade service writes an explicit version, and a release SD image
    records its version at image build. An image without a version only knows
    its store path, so it shows the hash prefix of that path.

    current_build_json is written before the reboot, so its label can be stale
    (failed boot, rollback), and a rollback removes the file. When the file
    does not describe the running system, use the label that the upgrade kept
    for the running build (build_labels_json). Without such a label, report
    the hash prefix of the running build. Never report a version that the
    device does not run.
    """
    data = _read_current_build()
    store_path = data.get("store_path") or ""
    recorded_is_running = bool(store_path) and build_is_running(store_path)
    version = data.get("version")
    if version and (recorded_is_running or not store_path):
        return str(version)
    running = _running_pifinder_system()
    if running:
        label = _remembered_label()
        if label:
            return label
    if recorded_is_running:
        return _store_path_hash(store_path)
    return _store_path_hash(running) if running else "Unknown"


debug_dump_dir = data_dir / "solver_debug_dumps"
comet_file = data_dir / "comets.txt"
asteroid_data_dir = data_dir / "asteroids"
satellite_data_dir = data_dir / "satellites"

# Logging-config presets ship read-only in the source tree. Presets that the
# user uploads go to a writable directory in the data dir. The active selection
# is stored in the data dir as a bare filename, so it stays valid after an
# upgrade (no immutable store path is stored).
logconf_dir = pifinder_dir / "python"
user_logconf_dir = data_dir / "log_configs"
_active_logconf_file = data_dir / "log_config"
DEFAULT_LOGCONF = "logconf_default.json"
DEBUG_LOGCONF = "logconf_debug.json"
# The debug logging switch. /run is a RAM disk, so the switch is off again at
# the next boot. Without /run/pifinder (a development machine), the temp
# folder has the same effect.
run_dir = Path("/run/pifinder")


def is_logconf_name(name: str) -> bool:
    """True if name is a bare logconf_*.json filename with no directory part."""
    return (
        name.startswith("logconf_")
        and name.endswith(".json")
        and os.path.basename(name) == name
    )


def find_logconf(name: str) -> Optional[Path]:
    """Path of the named preset, shipped presets first, or None if not found."""
    if not is_logconf_name(name):
        return None
    for directory in (logconf_dir, user_logconf_dir):
        path = directory / name
        if path.is_file():
            return path
    return None


def _valid_logconf_name(name: str) -> bool:
    return find_logconf(name) is not None


def active_logconf_name() -> str:
    """Name of the active logging-config preset (defaults to logconf_default.json)."""
    try:
        name = _active_logconf_file.read_text().strip()
    except OSError:
        return DEFAULT_LOGCONF
    return name if _valid_logconf_name(name) else DEFAULT_LOGCONF


def active_logconf_path() -> Path:
    """Absolute path to the active logging-config file."""
    return find_logconf(active_logconf_name()) or logconf_dir / DEFAULT_LOGCONF


def debug_logging_file() -> Path:
    if run_dir.is_dir():
        return run_dir / "pifinder-debug-logging"
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    fallback = Path(xdg) if xdg and Path(xdg).is_dir() else Path(tempfile.gettempdir())
    return fallback / f"pifinder-debug-logging-{os.getuid()}"


def debug_logging_on() -> bool:
    return debug_logging_file().exists()


def set_debug_logging(on: bool) -> None:
    """Debug logging for all processes until the next boot."""
    path = debug_logging_file()
    if on:
        path.touch()
    else:
        path.unlink(missing_ok=True)


def effective_logconf_path() -> Path:
    """The logging config that the processes use: debug while the switch is on."""
    if debug_logging_on():
        return logconf_dir / DEBUG_LOGCONF
    return active_logconf_path()


def available_logconfs() -> list:
    """Sorted bare filenames of the shipped and the uploaded logconf_*.json presets."""
    names: set = set()
    for directory in (logconf_dir, user_logconf_dir):
        names.update(p.name for p in directory.glob("logconf_*.json") if p.is_file())
    return sorted(names)


def set_active_logconf(name: str) -> None:
    """Persist the chosen logging-config preset name to the writable data dir."""
    if not _valid_logconf_name(name):
        raise ValueError(f"Invalid log config: {name}")
    _active_logconf_file.parent.mkdir(parents=True, exist_ok=True)
    _active_logconf_file.write_text(name + "\n")


def create_dir(adir: str):
    create_path(Path(adir))


def create_path(apath: Path):
    os.makedirs(apath, exist_ok=True)


# Held open for the whole process lifetime: the flock lives on this open file
# description, so the kernel drops it the moment the process exits.
_instance_lock_file = None


def runtime_lock_dir() -> Optional[Path]:
    """RAM-backed dir for the single-instance lock, or None if none exists.

    Prefer /dev/shm (tmpfs on Linux/Raspberry Pi OS, already used for the cedar
    image buffer) so the lock never wears the SD card and is cleared on reboot.
    We deliberately do NOT fall back to the SD-card data dir: if no writable
    tmpfs is available we skip locking entirely (see
    :func:`acquire_single_instance_lock`) rather than wear the card.
    """
    shm = Path("/dev/shm")
    if shm.is_dir() and os.access(shm, os.W_OK):
        return shm
    return None


def acquire_single_instance_lock(
    lock_name: str = "pifinder.lock", lock_dir: Optional[Path] = None
) -> bool:
    """Best-effort guard so only one PiFinder runs at a time.

    Uses an advisory ``fcntl.flock`` on a tmpfs lock file (see
    :func:`runtime_lock_dir`), so it costs no SD-card writes. The kernel
    releases the lock when this process exits for ANY reason — clean shutdown,
    crash, ``kill -9``, or power loss — so an unclean stop never leaves a stale
    lock that blocks the next boot. A leftover lock *file* is harmless; only a
    live lock-holder blocks.

    The guard fails OPEN: it returns False (caller should not start) ONLY when
    another instance is confirmed to be holding the lock. Anything that breaks
    the locking mechanism itself — no tmpfs, an unopenable file, flock
    unsupported on the filesystem — is logged and treated as success, so a
    missing lock can never stop PiFinder from starting.
    """
    global _instance_lock_file
    log = logging.getLogger("utils")
    if lock_dir is None:
        lock_dir = runtime_lock_dir()
    if lock_dir is None:
        log.warning("No tmpfs lock dir available; starting without instance lock.")
        return True

    try:
        lock_file = open(lock_dir / lock_name, "a+")
    except OSError as e:
        log.warning("Could not open instance lock (%s); starting without it.", e)
        return True

    try:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        if e.errno in (errno.EWOULDBLOCK, errno.EAGAIN):
            # Held by a live process -> a genuine second instance.
            lock_file.seek(0)
            holder = lock_file.read().strip() or "unknown"
            lock_file.close()
            log.error(
                "Another PiFinder instance is already running (pid %s); not starting.",
                holder,
            )
            return False
        # Any other error means the lock mechanism is unavailable, not that a
        # duplicate is running -> fail open so startup is never hindered.
        log.warning("Instance lock unavailable (%s); starting without it.", e)
        lock_file.close()
        return True

    # Record our pid so a later blocked instance can name the holder.
    lock_file.seek(0)
    lock_file.truncate(0)
    lock_file.write(f"{os.getpid()}\n")
    lock_file.flush()
    _instance_lock_file = lock_file
    return True


def serialize_solution(solution) -> str:
    """
    Render a :class:`PointingEstimate` to a JSON string for observation
    logging. The output captures the published aligned-axis pointing,
    horizontal coords, source/timing, diagnostics, and the camera-axis
    solve cell.
    """
    from PiFinder.types.positioning import PointingEstimate

    if solution is None:
        return json.dumps({})

    if not isinstance(solution, PointingEstimate):
        # Defensive: if anything still passes a dict, emit it directly
        # so we don't crash. Strip non-JSON-friendly types like before.
        out_dict = {}
        for k, v in solution.items():
            if "uint16" in str(type(v)):
                v = int(v)
            if "numpy.float" in str(type(v)):
                v = float(v)
            if "quaternion" in str(type(v)):
                v = v.components.tolist()
            out_dict[k] = v
        return json.dumps(out_dict)

    aligned = solution.pointing.aligned.estimate
    camera_solve = solution.pointing.camera.solve
    imu_anchor = solution.imu_anchor
    out_dict = {
        "RA": aligned.RA if aligned else None,
        "Dec": aligned.Dec if aligned else None,
        "Roll": aligned.Roll if aligned else None,
        "Alt": solution.Alt,
        "Az": solution.Az,
        "camera_solve": {
            "RA": camera_solve.RA if camera_solve else None,
            "Dec": camera_solve.Dec if camera_solve else None,
            "Roll": camera_solve.Roll if camera_solve else None,
        },
        "imu_quat": imu_anchor.components.tolist() if imu_anchor else None,
        "solve_source": solution.solve_source.value if solution.solve_source else None,
        "estimate_time": optional_unix_time(solution.estimate_time),
        "last_solve_attempt": optional_unix_time(solution.last_solve_attempt),
        "last_solve_success": optional_unix_time(solution.last_solve_success),
        "constellation": solution.constellation,
        "Matches": solution.diagnostics.Matches,
        "RMSE": solution.diagnostics.RMSE,
        "Prob": solution.diagnostics.Prob,
        "FOV": solution.diagnostics.FOV,
        "T_solve": solution.diagnostics.T_solve,
        "T_extract": solution.diagnostics.T_extract,
    }
    return json.dumps(out_dict)


_sys_utils_module = None


# Set to 1, true or yes to use the fake sys_utils on any machine.
FAKE_SYS_UTILS_ENV = "PIFINDER_USE_FAKE_SYS_UTILS"


def get_sys_utils():
    global _sys_utils_module
    if _sys_utils_module is not None:
        return _sys_utils_module

    if os.environ.get(FAKE_SYS_UTILS_ENV, "").lower() in ("1", "true", "yes"):
        logger.info("%s is set: using the fake sys_utils", FAKE_SYS_UTILS_ENV)
        _sys_utils_module = importlib.import_module("PiFinder.sys_utils_fake")
        return _sys_utils_module

    try:
        _sys_utils_module = importlib.import_module("PiFinder.sys_utils")
    except Exception as exc:
        logger.info(
            "Running without on-device system controls (%s). This is normal "
            "on a desktop/dev machine: WiFi/AP/hostname/reboot options are "
            "stubbed out, everything else works as usual. On the PiFinder "
            "hardware these controls are available automatically.",
            exc,
        )
        logger.debug("PiFinder.sys_utils import failed", exc_info=True)
        _sys_utils_module = importlib.import_module("PiFinder.sys_utils_fake")

    return _sys_utils_module


def get_os_info():
    import platform

    platform_system = platform.system()

    # Get the architecture (e.g., '64bit', 'ARM')
    architecture = platform.machine()

    # For more details, including the specific distribution on Linux
    if platform_system == "Linux":
        lib = "N/A"
        version = "N/A"
        libc_ver = (lib, version)
        try:
            libc_ver = platform.libc_ver(lib=lib, version=version)
        except AttributeError:
            pass
        os_detail = f"{platform_system} ({libc_ver[0]} {libc_ver[1]})"
    elif platform_system == "Darwin":
        os_detail = f"macOS ({platform.mac_ver()[0]})"
    elif platform_system == "Windows":
        os_detail = f"Windows ({platform.win32_ver()})"
    else:
        os_detail = "N/A"
    return os_detail, platform_system, architecture


class Timer:
    """
    Time multiple code blocks using a context manager.
    Usage:
        with Timer("deduplicate_objects 1"):
            results1 = deduplicate_objects(results*10)
        with Timer("deduplicate_objects 2"):
            results2 = deduplicate_objects(results*10)
    """

    def __init__(self, name):
        self.name = name
        self.start_time = None
        self.logger = logging.getLogger("Utils.Timer")

    def __enter__(self):
        self.start_time = time.monotonic()

    def __exit__(self, exc_type, exc_value, traceback):
        end_time = time.monotonic()
        elapsed_time = end_time - self.start_time
        self.logger.debug("%s: %.6f seconds", self.name, elapsed_time)


def is_number(s):
    """Check if a string can be converted to a float"""
    try:
        float(s)
        return True
    except (ValueError, TypeError):
        return False
