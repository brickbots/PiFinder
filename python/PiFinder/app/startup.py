"""Helpers of the startup of the main process: the data folders, the
rollback notice of the boot watchdog, the state manager and the startup
profiler."""

import cProfile
import json
import logging
import os
import pstats
import time
from multiprocessing.managers import BaseManager
from pathlib import Path
from typing import Any, Tuple

from PIL import Image

import PiFinder.manager_patch as patch
from PiFinder import utils
from PiFinder.state import SharedStateObj, UIState

logger = logging.getLogger("main")

# The UI uses these modules only after it shows the first screen.
UI_PRELOAD_MODULES = [
    "quaternion",
    "pandas",
    "scipy.spatial",
    "pydeepskylog",
    "scipy.ndimage",
    "scipy.optimize",
    "PiFinder.plot",
    "PiFinder.nearby",
]

# GIL switch interval for the UI process, in seconds (Python default 0.005).
UI_SWITCH_INTERVAL = 0.001


def rollback_cause(notice: Path) -> str:
    """The "by" field of the watchdog's rollback notice, or "" when the
    notice has none or cannot be read."""
    try:
        by = json.loads(notice.read_text()).get("by", "")
    except (OSError, ValueError, AttributeError):
        return ""
    return by if isinstance(by, str) else ""


def show_rollback_notice(console: Any, notice: Path) -> None:
    """One-shot notice from the boot watchdog: a failed upgrade, or a
    failed recovery mode, was rolled back to this generation. Shows it on
    the console and deletes the notice file."""
    if not notice.exists():
        return
    if rollback_cause(notice) == "recovery":
        console.write("!! Recovery failed")
    else:
        console.write("!! Update failed")
    console.write("!! Rolled back")
    console.update()
    logger.warning("Previous boot failed; watchdog rolled back")
    try:
        notice.unlink()
    except OSError:
        pass


def setup_dirs() -> None:
    utils.create_path(Path(utils.data_dir))
    utils.create_path(Path(utils.data_dir, "captures"))
    utils.create_path(Path(utils.data_dir, "obslists"))
    utils.create_path(Path(utils.data_dir, "screenshots"))
    utils.create_path(Path(utils.data_dir, "solver_debug_dumps"))
    utils.create_path(Path(utils.data_dir, "logs"))
    utils.create_path(Path(utils.data_dir, "telemetry"))
    os.chmod(Path(utils.data_dir), 0o777)


# The proxy types of the state manager need the patched AutoProxy, so the
# patch comes before the registration.
patch.apply()


class StateManager(BaseManager):
    pass


StateManager.register("SharedState", SharedStateObj)
StateManager.register("UIState", UIState)
StateManager.register("NewImage", Image.new)


def start_profiling() -> Tuple[cProfile.Profile, float]:
    """Start profiling for performance analysis"""
    profiler = cProfile.Profile()
    profiler.enable()
    startup_profile_start = time.monotonic()
    return profiler, startup_profile_start


def stop_profiling(profiler: cProfile.Profile, startup_profile_start: float) -> None:
    """Stop profiling and save results"""
    profiler.disable()
    startup_profile_time = time.monotonic() - startup_profile_start
    profile_path = utils.data_dir / "startup_profile.prof"
    profiler.dump_stats(str(profile_path))

    logger = logging.getLogger("Main.Profiling")
    logger.info(f"=== Startup Profiling Complete ({startup_profile_time:.2f}s) ===")
    logger.info(f"Profile saved to: {profile_path}")
    logger.info("To analyze, run:")
    logger.info(
        f"  python -c \"import pstats; p = pstats.Stats('{profile_path}'); p.sort_stats('cumulative').print_stats(30)\""
    )

    summary_path = utils.data_dir / "startup_profile.txt"
    with open(summary_path, "w") as f:
        ps = pstats.Stats(profiler, stream=f)
        f.write(f"=== STARTUP PROFILING ({startup_profile_time:.2f}s) ===\n\n")
        f.write("Top 30 functions by cumulative time:\n")
        f.write("=" * 80 + "\n")
        ps.sort_stats("cumulative").print_stats(30)
        f.write("\n" + "=" * 80 + "\n")
        f.write("Top 30 functions by internal time:\n")
        f.write("=" * 80 + "\n")
        ps.sort_stats("time").print_stats(30)
    logger.info(f"Text summary saved to: {summary_path}")
