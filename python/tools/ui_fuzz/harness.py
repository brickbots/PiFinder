"""A headless PiFinder UI that the fuzzer drives with key names.

The UI is real: a MenuManager with the real menu tree, real catalogs from the
bundled database, a real Config and a SharedStateObj. Only the boundaries to
hardware, the network and the OS are replaced, as in tests/test_ui_modules.py:
system actions are inert, sleeps return at once, no comet or asteroid
download, no satellite catalog threads and no GitHub version check.

Each run starts from the same state: a fresh Config from the defaults, a
fresh shared state, a fresh MenuManager, and a menu tree with no module
state left from an earlier run.

An input is a key name or an event name. An event (a name that starts with
"@") changes what the other processes give the UI: the GPS fix, the plate
solve, the camera, the battery, the mount. It can also let time pass.
"""

import builtins
import contextlib
import datetime
import gc
import importlib
import io
import json
import logging
import pkgutil
import queue
import shutil
import signal
import socket
import tempfile
import threading
import time
import traceback
import weakref
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Iterator, Optional
from unittest import mock

import numpy as np
from PIL import Image

# Installs the ``_()`` builtin that the UI modules and menu_structure use.
# MUST come before any PiFinder.ui import.
import PiFinder.i18n  # noqa: F401
import PiFinder.asteroids as asteroids
import PiFinder.comets as comets
import PiFinder.config as config_module
import PiFinder.satellites as satellites
from PiFinder import sys_utils_fake, utils
from PiFinder.catalogs import CatalogBuilder, CatalogFilter, Catalogs
from PiFinder.comet_catalog import CometCatalog
from PiFinder.satellite_catalog import SatelliteCatalog
from PiFinder.config import Config
from PiFinder.displays import get_display
from PiFinder.state import Location, SharedStateObj, UIState
from PiFinder.state_snapshot import StateSnapshot
from PiFinder.types.hardware import BatteryState, ChargeStatus, HardwareCapabilities
from PiFinder.types.mount import (
    BUILD_DONE,
    BUILD_FAILED,
    BUILD_RUNNING,
    BUILD_STOPPED,
    MODEL_LEARNING,
    MODEL_NONE,
    ROTATION_DONE,
    ROTATION_FAILED,
    ROTATION_STALE,
    ROTATION_STOPPED,
    ROTATION_TURNING,
    WAIT_PUSH,
    ModelBuild,
    MountInfo,
    MountModelInfo,
    MountStatus,
    NexusAlign,
    PointingModelInfo,
    is_connected,
)
from PiFinder.types.positioning import (
    AlignedResult,
    AlignOnRaDec,
    Pointing,
    PointingAxis,
    PointingEstimate,
    PointingMatrix,
    SolveDiagnostics,
    SolveSource,
)
import PiFinder.ui as ui_pkg
from PiFinder.ui import (
    callbacks,
    console,
    list_wrap,
    menu_structure,
    polar_align,
    sqm_calibration,
)
from PiFinder.ui.base import FrameRate, UIModule
from PiFinder.ui.list_wrap import ListWrap
from PiFinder.ui.menu_manager import MenuManager
from PiFinder.ui.object_details import UIObjectDetails
from PiFinder.ui.text_menu import UITextMenu

logger = logging.getLogger("UIFuzz")

# The keys a user can press, by their KeyboardInterface name (the names a
# .pfs script uses). The ALT_* codes are left out: the main loop handles
# them itself (brightness, screenshots, debug dumps), not the UI.
DIGITS = [str(n) for n in range(10)]
# The keypad sends a hold code while an arrow is down and HOLD_END at the
# release. Between them it repeats the code of UP and DOWN.
HOLD_DIRECTIONS = {
    "HOLD_LEFT": "left",
    "HOLD_UP": "up",
    "HOLD_DOWN": "down",
    "HOLD_RIGHT": "right",
}
KEYS = [
    "LEFT",
    "UP",
    "DOWN",
    "RIGHT",
    "SQUARE",
    "PLUS",
    "MINUS",
    *DIGITS,
    "LNG_LEFT",
    "LNG_UP",
    "LNG_DOWN",
    "LNG_RIGHT",
    "LNG_SQUARE",
    "POWER_BTN",
    *HOLD_DIRECTIONS,
    "HOLD_END",
]

# What the other processes can do to the UI between two keys. The names
# start with "@", so no key script takes one for a key.
EVENTS = [
    "@GPS_FIX",  # a GPS fix and a time
    "@GPS_LOST",  # the location is not known
    "@SOLVE",  # a new camera solve, a few degrees from the last one
    "@SOLVE_LOST",  # no pointing
    "@CAMERA_FAIL",  # the camera gives no frame
    "@CAMERA_OK",
    "@BATTERY_LOW",  # 4 % charge, with the low battery message
    "@BATTERY_CHARGING",
    "@PUSH_OBJECT",  # SkySafari sends a target: the main loop opens "recent"
    "@DEGRADED",  # the main loop shows the degraded message
    "@MOUNT_ON",  # mount control on, with a connected mount that tracks
    "@MOUNT_DONE",  # the goto, the RA rotation or the model build ends well
    "@MOUNT_FAULT",  # the same motion ends with a fault
    "@MOUNT_LOST",  # the mount does not answer any more
    "@WAIT",  # a few seconds without a key: messages and list hints end
]
INPUTS = KEYS + EVENTS

# What a user tries, in order, to go back one level: LEFT, at most three
# times (an entry screen goes back one box for each LEFT); leave a mode with
# SQUARE, then LEFT; cancel with 0, then LEFT. The last one comes after the
# 0: on the mount page 0 cancels a question, SQUARE closes the page, and LEFT
# goes back. And how many presses in all must bring the user back to the top
# menu.
ESCAPE_SEQUENCES: tuple[tuple[str, ...], ...] = (
    ("LEFT",),
    ("LEFT", "LEFT"),
    ("SQUARE", "LEFT"),
    ("0",),
    ("0", "LEFT"),
    ("SQUARE", "LEFT"),
)
ESCAPE_PRESSES = 80
ESCAPE_CHECK_EVERY = 16
# The leak check collects garbage, which is slow, so it runs on every
# LEAK_CHECK_EVERY run.
LEAK_CHECK_EVERY = 64
# The leak check waits for the threads of the screens, but not for a timer
# with an interval above SHORT_TIMER seconds, and for TIMER_WAIT seconds at most.
SHORT_TIMER = 1.0
TIMER_WAIT = 20.0
# A stack deeper than this means a screen keeps pushing screens.
MAX_STACK_DEPTH = 40


class StepTimeout(Exception):
    """A key press or an update took longer than the step time limit."""


@dataclass
class Failure:
    """One way in which a run failed."""

    # exception, logged-error, hang, deep-stack, stuck, blank-screen, leak,
    # slow, list-jump
    kind: str
    signature: str  # equal for failures with the same cause
    message: str
    step: int  # index of the key that caused it; -1 for the escape check
    detail: str = ""  # traceback or other context


@dataclass
class Step:
    """One input of a run and what it gave."""

    screen: str  # the kind of screen that got the input
    key: str
    new_coverage: int
    state: tuple[str, ...]  # the UI state after the input


@dataclass
class RunResult:
    states: set[tuple[str, ...]] = field(default_factory=set)
    failure: Optional[Failure] = None
    steps: int = 0
    # The screen after the last key, and the key lists that open each item
    # of its text menu: taken before the escape check moves the screen.
    # Empty when a key failed.
    end_state: tuple[str, ...] = ()
    menu_targets: list[list[str]] = field(default_factory=list)
    # With a coverage probe: the new coverage of the whole run, and each
    # input with its share.
    new_coverage: int = 0
    trace: list[Step] = field(default_factory=list)
    end_screen: str = ""  # the kind of screen after the last input


def _pifinder_frame(tb: list[traceback.FrameSummary]) -> str:
    """The deepest frame in PiFinder code, as file:line:function."""
    for frame in reversed(tb):
        if "/PiFinder/" in frame.filename:
            name = frame.filename.rsplit("/PiFinder/", 1)[1]
            return f"{name}:{frame.lineno}:{frame.name}"
    frame = tb[-1]
    return f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}"


def _hang_frame(tb: list[traceback.FrameSummary]) -> str:
    """The deepest frame in UI code, as file:function. A wait loop is stopped
    at a different line each time, so the line is not part of the name."""
    for frame in reversed(tb):
        if "/PiFinder/ui/" in frame.filename:
            name = frame.filename.rsplit("/PiFinder/", 1)[1]
            return f"{name}:{frame.name}"
    return _pifinder_frame(tb)


class _ErrorCollector(logging.Handler):
    """Keeps the records logged during a run that show a fault: each ERROR
    and CRITICAL record, and each record with an exception."""

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        if record.levelno >= logging.ERROR or record.exc_info:
            self.records.append(record)


def _forget_console() -> None:
    """Removes the console screen that its singleton keeps. The app has one
    menu manager, so one console is correct there. A console that stays here
    acts on the menu manager of the run that made it."""
    for cell in console.UIConsole.__closure__ or ():
        if isinstance(cell.cell_contents, dict):
            cell.cell_contents.clear()


def _text_args_factory(make: Callable[..., logging.LogRecord]) -> Callable:
    """A log record factory that keeps an exception in the arguments as its
    text. An exception holds the frames of its traceback, and a frame holds
    its screen. The app sends each record through a queue, which makes the
    text at once. A handler that keeps the records (pytest has one) would
    hold the screen, and the leak check would report it."""

    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = make(*args, **kwargs)
        if isinstance(record.args, tuple):
            record.args = tuple(
                str(arg) if isinstance(arg, BaseException) else arg
                for arg in record.args
            )
        return record

    return factory


# Modules whose item name is the name of an object: one state per class,
# not one per object, or every object would be a new state.
_OBJECT_SCREENS = {"UIObjectDetails", "UILog"}


def _screen_name(module: UIModule) -> str:
    """The class of a module, with its menu name: two menus of one class
    are two screens. The coordinate of a location entry and the step of a
    wizard (a ``state`` enum) are part of the name, so each one is a screen."""
    cls = type(module).__name__
    if cls in _OBJECT_SCREENS:
        return cls
    name = module.item_definition.get("label") or module.item_definition.get("name")
    screen = f"{cls}:{name}" if name else cls
    coordinate = module.item_definition.get("coordinate")
    if coordinate:
        screen += f":{coordinate}"
    step = getattr(module, "state", None)
    if isinstance(step, Enum):
        screen += f"/{step.name}"
    return screen


def _clear_module_state(node: Any) -> None:
    """Removes the module instances that stateful items keep in the menu tree."""
    if isinstance(node, dict):
        node.pop("state", None)
        for value in node.values():
            _clear_module_state(value)
    elif isinstance(node, list):
        for item in node:
            _clear_module_state(item)


def _gps_fix(shared_state: SharedStateObj) -> None:
    """Gives the shared state a GPS fix and a time."""
    location = Location()
    location.lat = 34.05
    location.lon = -118.24
    location.altitude = 100.0
    location.lock = True
    location.lock_type = 2
    location.source = "TEST"
    shared_state.set_location(location)
    shared_state.set_datetime(
        datetime.datetime(2024, 1, 1, 12, 0, 0, tzinfo=datetime.timezone.utc),
        force=True,
    )


def _camera_solve(
    shared_state: SharedStateObj, ra: float = 83.82, dec: float = -5.39
) -> None:
    """Gives the shared state a fresh camera solve at that place. Without a time
    and a location there is no altitude and azimuth, as in the app."""
    civil = shared_state.datetime()
    # As in the app, the solve times are times of the system clock.
    now = time.monotonic()
    direction = Pointing(RA=ra, Dec=dec, Roll=0.0)
    shared_state.set_solution(
        PointingEstimate(
            pointing=PointingMatrix(
                camera=PointingAxis(solve=direction, estimate=direction),
                aligned=PointingAxis(solve=direction, estimate=direction),
            ),
            Alt=None if civil is None else 45.0,
            Az=None if civil is None else 120.0,
            solve_source=SolveSource.CAMERA,
            estimate_time=now,
            last_solve_success=now,
            constellation="Ori",
            diagnostics=SolveDiagnostics(Matches=12, RMSE=0.5, FOV=10.2),
        )
    )


class _StubTimezoneFinder:
    def timezone_at(self, **kwargs: Any) -> str:
        return "UTC"


# The raw frame of the camera stub: a small 10-bit frame with the black
# level, dark current and read noise of the imx296 profile.
RAW_FRAME_SHAPE = (128, 128)
RAW_BLACK_LEVEL = 60.0
RAW_DARK_ADU_PER_SECOND = 8.0
RAW_READ_NOISE_ADU = 2.5


class _SkipClock:
    """The ``time`` module for a screen that waits in a loop of sleeps.

    The SQM calibration waits up to 8 seconds for a camera frame, with a
    sleep in each pass. With a camera that gives no frame, each wait would
    take the full 8 seconds. Here a sleep takes no time and moves this clock
    forward, so the wait ends at once and the screen reports its timeout.
    """

    def __init__(self) -> None:
        self._skipped = 0.0

    def monotonic(self) -> float:
        return time.monotonic() + self._skipped

    def sleep(self, seconds: float) -> None:
        self._skipped += seconds

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)


class _StillClock:
    """The ``time`` module for the hint at the end of a list.

    A second press goes to the other end only while the hint shows. With the
    real clock that depends on the speed of the computer, and a finding would
    not replay. This clock moves only with the event @WAIT.
    """

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now


@dataclass
class _ListPlace:
    """Where the cursor of a list is, and which places a key may move it to."""

    module: ListWrap
    index: int
    count: int
    hint: int  # ListWrap.end_hint_direction
    held: bool

    @classmethod
    def of(cls, module: UIModule) -> Optional["_ListPlace"]:
        if getattr(module, "jump_input_display", False):
            # After a number, UP and DOWN go to the next object with it.
            return None
        if isinstance(module, UITextMenu):
            index = module._current_item_index
            count = module.get_nr_of_menu_items()
        elif isinstance(module, UIObjectDetails):
            index = module.object_index
            count = len(module.object_list)
        else:
            return None
        hint = module.end_hint_direction(index)
        return cls(module, index, count, hint, UIModule.arrow_held)

    def allowed_after(self, direction: int) -> set[int]:
        """One press moves one item, or stays. It goes to the other end only
        after the hint, and never while an arrow is held."""
        allowed = {self.index}
        if 0 <= self.index + direction < self.count:
            allowed.add(self.index + direction)
        elif self.hint == direction and not self.held:
            allowed.add(0 if direction > 0 else self.count - 1)
        return allowed


class _CameraQueue(queue.Queue):
    """A camera command queue that answers a capture request at once.

    The camera process is not there, so a screen that waits for a new frame
    (the SQM calibration) would wait until its own time limit. This queue
    does what the camera loop does for ``set_exp*`` and ``capture``: it
    publishes the metadata of a new frame. As on a real camera, the first
    frame after an exposure change still has the old exposure.

    With ``raw_frames`` it also stores a raw frame for each capture, as the
    Pi camera does. Without, there is no raw frame, as with the debug camera.
    """

    def __init__(self, shared_state: SharedStateObj, raw_frames: bool) -> None:
        super().__init__()
        self._shared_state = shared_state
        self._raw_frames = raw_frames
        self._rng = np.random.default_rng(0)
        self._exposure_us = 400000
        self._old_exposure_us: Optional[int] = None
        self._frame_end = time.monotonic()
        self.failed = False  # a failed camera gives no frame

    def put(self, item: Any, *args: Any, **kwargs: Any) -> None:
        super().put(item, *args, **kwargs)
        command = str(item)
        if command.startswith("set_exp"):
            value = command.partition(":")[2]
            if value.isdigit() and int(value) != self._exposure_us:
                self._old_exposure_us = self._exposure_us
                self._exposure_us = int(value)
        elif command.startswith("capture") and command != "capture_exp_sweep":
            if not self.failed:
                self._publish_frame()

    def _publish_frame(self) -> None:
        exposure_us = self._exposure_us
        if self._old_exposure_us is not None:
            exposure_us = self._old_exposure_us
            self._old_exposure_us = None
        if self._raw_frames:
            signal = RAW_BLACK_LEVEL + RAW_DARK_ADU_PER_SECOND * exposure_us / 1e6
            noise = self._rng.normal(0.0, RAW_READ_NOISE_ADU, RAW_FRAME_SHAPE)
            self._shared_state.set_cam_raw(
                np.clip(signal + noise, 0, 1023).astype(np.uint16)
            )
        start = max(time.monotonic(), self._frame_end + 0.001)
        self._frame_end = start + 0.001
        self._shared_state.set_last_image_metadata(
            {
                "exposure_start": start,
                "exposure_end": self._frame_end,
                "imu": None,
                "imu_delta": 0.0,
                "exposure_time": exposure_us,
                "actual_exposure_us": exposure_us if self._raw_frames else None,
                "gain": 10,
                "sensor_temp_c": None,
            }
        )


class _MountQueue(queue.Queue):
    """The queue to the mount process, with a simulated mount.

    The mount connects with connect(). It then takes the commands of the
    UI: a goto, an RA rotation and a model build start at once and go on
    until finish() or a stop command. After each change it publishes the
    status and the details, as the mount process does.
    """

    def __init__(self, shared_state: SharedStateObj) -> None:
        super().__init__()
        self._shared_state = shared_state
        self._status = MountStatus("MOUNT_UNKNOWN", "", None, 1.0, "Simulator", 0.0)
        self._turn_deg = 0.0

    def connect(self) -> None:
        pointing = self._shared_state.solution().pointing.aligned.estimate
        self._shared_state.set_mount_info(
            MountInfo(
                connected_at=time.monotonic(),
                connection="serial",
                port="/dev/ttyUSB0",
                baud="9600",
                driver="Simulator",
                mount_type="equatorial",
                tracking=True,
                model_state=MODEL_LEARNING,
                pointing_model=PointingModelInfo(3, 0.1, 0.5, 0.2),
                mount_model=MountModelInfo(MODEL_NONE),
                first_slew_deg=0.4,
                moved_at=time.monotonic(),
                moved_deg=5.2,
            )
        )
        self._publish(
            phase="MOUNT_TRACKING",
            text="Tracking",
            ra_deg=83.82 if pointing is None else pointing.RA,
            dec_deg=-5.39 if pointing is None else pointing.Dec,
        )

    def lose(self) -> None:
        self._fail_motion(ROTATION_STALE)
        self._publish(phase="MOUNT_INIT_TELESCOPE", text="Connecting")

    def finish(self) -> None:
        """The motion ends at its target. The camera then has a new solve."""
        status = self._status
        align = status.nexus_align
        if align is not None and align.state == BUILD_RUNNING:
            self._publish(
                phase="MOUNT_TRACKING",
                text="Tracking",
                nexus_align=NexusAlign(BUILD_DONE, 2),
            )
            return
        if not is_connected(status):
            return
        ra, dec = status.ra_deg, status.dec_deg
        if status.rotation == ROTATION_TURNING:
            ra = (ra + self._turn_deg) % 360.0
        elif status.phase == "MOUNT_TARGET_ACQUISITION_MOVE":
            ra, dec = status.target_ra_deg, status.target_dec_deg
        _camera_solve(self._shared_state, ra, dec)
        build = status.build
        if build is not None and build.state == BUILD_RUNNING:
            build = ModelBuild(BUILD_DONE, 6, 6, 0.0, 6, time.monotonic())
        self._publish(
            phase="MOUNT_TRACKING",
            text="Tracking",
            distance_deg=0.0 if status.target_ra_deg is not None else None,
            ra_deg=ra,
            dec_deg=dec,
            rotation=ROTATION_DONE if status.rotation else "",
            build=build,
        )

    def fault(self) -> None:
        if not is_connected(self._status):
            return
        self._fail_motion(ROTATION_FAILED)
        self._publish(
            phase="MOUNT_STOPPED",
            text="Stopped",
            error="Goto failed!",
            error_count=self._status.error_count + 1,
        )

    def put(self, item: Any, *args: Any, **kwargs: Any) -> None:
        super().put(item, *args, **kwargs)
        if not is_connected(self._status):
            return
        command = item["type"]
        if command == "align_nexus":
            # The mount stays connected here, so the other screens go on.
            self._publish(nexus_align=NexusAlign(BUILD_RUNNING, 2, WAIT_PUSH, 20))
        elif command == "goto_target":
            self._publish(
                phase="MOUNT_TARGET_ACQUISITION_MOVE",
                text="Slewing",
                distance_deg=20.0,
                target_ra_deg=float(item["ra"]),
                target_dec_deg=float(item["dec"]),
            )
        elif command == "rotate_ra":
            self._turn_deg = item["angle_deg"]
            self._publish(
                phase="MOUNT_RA_ROTATION",
                text="Turning",
                rotation_id=item["id"],
                rotation=ROTATION_TURNING,
            )
        elif command == "build_model":
            self._publish(
                phase="MOUNT_MODEL_BUILD",
                text="Model 1/6",
                build=ModelBuild(BUILD_RUNNING, 1, 6, time.monotonic() + 300.0),
            )
        elif command == "stop_movement":
            self._fail_motion(ROTATION_STOPPED)
            self._publish(phase="MOUNT_STOPPED", text="Stopped")

    def _fail_motion(self, rotation: str) -> None:
        """Ends an RA rotation and a model build without a good result."""
        build = self._status.build
        if build is not None and build.state == BUILD_RUNNING:
            state = BUILD_STOPPED if rotation == ROTATION_STOPPED else BUILD_FAILED
            build = ModelBuild(state, 2, 6, 0.0, 1, time.monotonic(), "Goto failed!")
        if self._status.rotation == ROTATION_TURNING:
            self._status = replace(self._status, rotation=rotation)
        align = self._status.nexus_align
        if align is not None and align.state == BUILD_RUNNING:
            align = NexusAlign(BUILD_STOPPED, 1)
        self._status = replace(self._status, build=build, nexus_align=align)

    def _publish(self, **changes: Any) -> None:
        self._status = replace(self._status, updated=time.monotonic(), **changes)
        self._shared_state.set_mount_status(self._status)


class _AlignQueue(queue.Queue):
    """An align command queue that answers as the solver does.

    The solver process is not there, so the align code would wait until its
    own time limit of 2 seconds for each request. With a solve, the answer
    is the centre of the camera frame. Without, it is the solver's answer
    for a target that is not in the frame.
    """

    def __init__(self, shared_state: SharedStateObj, responses: queue.Queue) -> None:
        super().__init__()
        self._shared_state = shared_state
        self._responses = responses

    def put(self, item: Any, *args: Any, **kwargs: Any) -> None:
        super().put(item, *args, **kwargs)
        if isinstance(item, AlignOnRaDec):
            pixel = 256.0 if self._shared_state.solve_state() else -1.0
            self._responses.put(AlignedResult(y_target=pixel, x_target=pixel))


def _join_thread(thread: threading.Thread, deadline: float) -> None:
    """Waits until the thread ends, or until the time.monotonic() ``deadline``.
    threading.enumerate() also lists a thread that did not start yet. join()
    raises a RuntimeError for it, so wait for its start first."""
    while time.monotonic() < deadline:
        try:
            thread.join(max(0.0, deadline - time.monotonic()))
            return
        except RuntimeError:
            time.sleep(0.001)


def _join_short_threads(known: "weakref.WeakSet[threading.Thread]") -> None:
    """Waits for the short threads that screens started: all threads that are
    not in ``known``, but no timer with an interval above SHORT_TIMER. Such a
    thread holds its screen until it ends (the text entry waits 250 ms, then
    searches all catalogs in the timer thread; the software screen gets the
    manifest in a worker thread). That is not a leak. This is a function of
    its own, so no local name holds a thread after the wait."""
    deadline = time.monotonic() + TIMER_WAIT
    for thread in threading.enumerate():
        if thread in known or thread is threading.current_thread():
            continue
        if isinstance(thread, threading.Timer) and thread.interval > SHORT_TIMER:
            continue
        _join_thread(thread, deadline)


class UIHarness:
    """Runs key sequences against a headless PiFinder UI.

    Use it as a context manager: entering installs the boundary stubs and
    builds the catalogs once; leaving removes them.

    ``ignore_errors`` holds substrings: a logged error whose signature
    contains one of them is not a failure. ``slow_step``, in seconds, makes a
    key that takes longer a failure of kind "slow"; None turns it off,
    because the time depends on the computer. ``coverage`` returns how much
    new coverage there is since its last call (Coverage.take_new); with it,
    a RunResult tells what each input found.
    """

    def __init__(
        self,
        step_timeout: float = 10.0,
        check_escape: bool = True,
        ignore_errors: tuple[str, ...] = (),
        slow_step: Optional[float] = None,
        coverage: Optional[Callable[[], int]] = None,
    ) -> None:
        self.step_timeout = step_timeout
        self.check_escape = check_escape
        self.ignore_errors = ignore_errors
        self.slow_step = slow_step
        self.coverage = coverage
        # End screens from which the escape check got back to the top. The
        # check runs once for each new end screen and on every
        # ESCAPE_CHECK_EVERY run, because it costs up to ESCAPE_PRESSES keys.
        self._escapable: set[tuple[str, ...]] = set()  # module classes
        self._runs = 0
        # The modules made since the last reset.
        self._modules: weakref.WeakSet[UIModule] = weakref.WeakSet()
        # The threads that are not from a screen: they ran before the first key.
        self._known_threads: weakref.WeakSet[threading.Thread] = weakref.WeakSet()
        self._config: Optional[Config] = None
        self._solves = 0
        self._hint_clock = _StillClock()
        self._stack = contextlib.ExitStack()
        self._errors = _ErrorCollector()
        self.display = get_display("headless")
        self.camera_image = Image.new("RGB", (512, 512))
        self.catalogs: Optional[Catalogs] = None
        self.menu_manager: Optional[MenuManager] = None
        self.shared_state: Optional[SharedStateObj] = None
        self._sandbox: Optional[Path] = None
        self._pristine_config: Optional[Path] = None
        self._saved_gettext: Any = None

    # ----------------------------------------------------------------- setup

    def __enter__(self) -> "UIHarness":
        try:
            self._install_stubs()
            self._import_ui_modules()
            self._collect_log_records()
            self._build_catalogs()
        except BaseException:
            self._stack.close()
            raise
        self._known_threads.update(threading.enumerate())
        return self

    def __exit__(self, *exc: object) -> None:
        # The menu tree is a module global. A module instance that stays in
        # it would reach the tests that run after this harness.
        _clear_module_state(menu_structure.pifinder_menu)
        _forget_console()
        if self.catalogs is not None:
            for catalog in self.catalogs.get_catalogs(only_selected=False):
                timer = getattr(catalog, "_timer", None)
                if timer is not None:
                    timer.stop()
        self._stack.close()

    def _install_stubs(self) -> None:
        enter = self._stack.enter_context
        if not utils.pifinder_db.exists():
            raise RuntimeError(
                f"{utils.pifinder_db} not found: run the fuzzer from python/"
            )
        sandbox = Path(enter(tempfile.TemporaryDirectory(prefix="pifinder_fuzz_")))
        for sub in ("cache", "screenshots", "solver_debug_dumps", "run"):
            (sandbox / sub).mkdir()
        self._sandbox = sandbox
        enter(mock.patch.object(utils, "data_dir", sandbox))
        # The debug logging switch is a file in the run folder.
        enter(mock.patch.object(utils, "run_dir", sandbox / "run"))
        enter(mock.patch.object(utils, "observations_db", sandbox / "observations.db"))
        enter(
            mock.patch.object(utils, "debug_dump_dir", sandbox / "solver_debug_dumps")
        )

        # Every run starts from the default config, with no menu animation:
        # an animation depends on wall-clock time, so runs would not repeat.
        defaults = json.loads((utils.pifinder_dir / "default_config.json").read_text())
        defaults["menu_anim_speed"] = 0
        self._pristine_config = sandbox / "pristine_config.json"
        self._pristine_config.write_text(json.dumps(defaults))

        enter(mock.patch("timezonefinder.TimezoneFinder", _StubTimezoneFinder))
        enter(mock.patch("time.sleep", lambda *a, **k: None))
        enter(mock.patch.object(sqm_calibration, "time", _SkipClock()))
        enter(mock.patch.object(list_wrap, "time", self._hint_clock))
        # The simulated mount does not vibrate after a turn.
        enter(mock.patch.object(polar_align, "MOUNT_SETTLE_SECS", 0.0))

        fake_response = mock.Mock(text="1.0.0", status_code=200)
        enter(
            mock.patch("PiFinder.ui.software.requests.get", return_value=fake_response)
        )
        enter(
            mock.patch.object(
                comets, "comet_data_download", return_value=(False, None, None)
            )
        )
        enter(
            mock.patch.object(
                comets,
                "check_if_comet_download_needed",
                return_value=(False, "blocked by the UI fuzzer"),
            )
        )
        # No run may reach the network: it is slow, and the result changes.
        # A blocked connection fails as an offline device does.
        real_connect = socket.socket.connect

        def offline_connect(sock: socket.socket, address: Any) -> Any:
            if sock.family == socket.AF_UNIX:
                return real_connect(sock, address)
            raise OSError("network blocked by the UI fuzzer")

        enter(mock.patch.object(socket.socket, "connect", offline_connect))
        enter(
            mock.patch.object(
                CometCatalog, "_start_background_retry", lambda self: None
            )
        )
        enter(
            mock.patch.object(
                asteroids,
                "check_asteroid_download_needed",
                return_value=(False, "blocked by the UI fuzzer"),
            )
        )
        enter(mock.patch.object(asteroids, "download_asteroid_year"))
        enter(
            mock.patch.object(
                satellites,
                "refresh_groups",
                return_value=satellites.GroupRefresh("failed"),
            )
        )
        # The satellite catalog threads wait with time.sleep, which returns at
        # once here: they would spin and starve the runs. Without them the
        # catalog stays empty, as it is with no downloaded elements.
        enter(mock.patch.object(SatelliteCatalog, "_update_loop", lambda self: None))
        enter(mock.patch.object(SatelliteCatalog, "_download_loop", lambda self: None))

        inert = mock.MagicMock(name="sys_utils")
        # The upgrade screen reads numbers from the progress: a mock gives none.
        inert.get_upgrade_progress.side_effect = sys_utils_fake.get_upgrade_progress
        enter(mock.patch.object(callbacks, "sys_utils", inert))
        enter(mock.patch("PiFinder.ui.software.sys_utils", inert))
        enter(mock.patch("PiFinder.ui.status.sys_utils", inert))
        enter(mock.patch.object(utils, "get_sys_utils", lambda: inert))

        real_open = builtins.open

        def fake_open(path: Any, *args: Any, **kwargs: Any) -> Any:
            if str(path) == "/boot/config.txt":
                return io.StringIO("dtoverlay=imx296\n")
            return real_open(path, *args, **kwargs)

        enter(mock.patch("builtins.open", side_effect=fake_open))
        enter(mock.patch.object(MenuManager, "preload_modules", lambda self: None))
        # The counter runs some lines only once per second of real time, so
        # these lines would count as new code of a random key.
        enter(mock.patch.object(FrameRate, "tick", lambda self: None))

        # One Config object for each run. Each Config() reads and decodes two
        # files, and a new shared state alone makes two.
        real_config = Config

        def run_config() -> Config:
            if self._config is None:
                self._config = real_config()
            return self._config

        enter(mock.patch.object(config_module, "Config", run_config))

        real_init = UIModule.__init__

        def tracked_init(module: UIModule, *args: Any, **kwargs: Any) -> None:
            self._modules.add(module)
            real_init(module, *args, **kwargs)

        enter(mock.patch.object(UIModule, "__init__", tracked_init))

        self._saved_gettext = builtins.__dict__.get("_")
        self._stack.callback(self._restore_gettext)

    def _collect_log_records(self) -> None:
        root = logging.getLogger()
        root.addHandler(self._errors)
        self._stack.callback(root.removeHandler, self._errors)
        make = logging.getLogRecordFactory()
        logging.setLogRecordFactory(_text_args_factory(make))
        self._stack.callback(logging.setLogRecordFactory, make)

    def _restore_gettext(self) -> None:
        if self._saved_gettext is None:
            builtins.__dict__.pop("_", None)
        else:
            builtins.__dict__["_"] = self._saved_gettext

    @staticmethod
    def _import_ui_modules() -> None:
        """Imports every UI module and the solver, which some screens load
        on first use. A first import can take seconds, and that time must
        not count as a hang of the key that loads it.

        Also pydeepskylog: its import removes all root log handlers, so it
        must come before the harness adds its own."""
        for info in pkgutil.iter_modules(ui_pkg.__path__):
            importlib.import_module(f"PiFinder.ui.{info.name}")
        importlib.import_module("PiFinder.solver")
        importlib.import_module("pydeepskylog")

    def _build_catalogs(self) -> None:
        boot_state = SharedStateObj()
        boot_state.set_ui_state(UIState())
        self.catalogs = CatalogBuilder().build(boot_state)

    # ------------------------------------------------------------------- run

    def reset(self, warm: bool) -> None:
        """Puts the UI back to its start state."""
        assert self._sandbox is not None and self._pristine_config is not None
        assert self.catalogs is not None
        self._restore_gettext()
        for name in ("config.json", "observations.db"):
            (self._sandbox / name).unlink(missing_ok=True)
        shutil.copy(self._pristine_config, self._sandbox / "config.json")
        _clear_module_state(menu_structure.pifinder_menu)
        _forget_console()
        UIModule.message_until = 0.0
        UIModule.arrow_held = False
        self._hint_clock.now = 0.0
        self._modules.clear()
        self._solves = 0

        self._config = None
        cfg = config_module.Config()
        shared_state = SharedStateObj()
        shared_state.set_ui_state(UIState())
        if warm:
            _gps_fix(shared_state)
            _camera_solve(shared_state)
        UIModule.snapshot = StateSnapshot.from_state(shared_state)

        catalog_filter = CatalogFilter(shared_state=shared_state)
        catalog_filter.load_from_config(cfg)
        self.catalogs.set_catalog_filter(catalog_filter)

        command_queues: dict[str, queue.Queue] = {
            key: queue.Queue()
            for key in (
                "console",
                "ui_queue",
                "align_response",
                "gps",
            )
        }
        command_queues["align_command"] = _AlignQueue(
            shared_state, command_queues["align_response"]
        )
        command_queues["mountcontrol"] = _MountQueue(shared_state)
        # A warm start has a camera with raw frames; a cold start has none.
        command_queues["camera"] = _CameraQueue(shared_state, raw_frames=warm)
        self.shared_state = shared_state
        self.menu_manager = MenuManager(
            self.display,
            self.camera_image,
            shared_state,
            command_queues,
            cfg,
            self.catalogs,
        )
        self._errors.records.clear()

    def silence_other_log_handlers(self) -> None:
        """Stops the root log handlers that print. The harness reads the
        records with its own handler."""
        for handler in logging.getLogger().handlers:
            if handler is not self._errors:
                handler.setLevel(logging.CRITICAL + 1)

    def _event(self, name: str) -> None:
        """Changes the state as another process does, or does what main.py's
        loop does for a message from another process."""
        mm = self.menu_manager
        state = self.shared_state
        assert mm is not None and state is not None
        camera = mm.command_queues["camera"]
        mount = mm.command_queues["mountcontrol"]
        if name == "@GPS_FIX":
            _gps_fix(state)
        elif name == "@GPS_LOST":
            state.set_location(Location())
        elif name == "@SOLVE":
            self._solves += 1
            _camera_solve(state, ra=(83.82 + 5.0 * self._solves) % 360.0)
        elif name == "@SOLVE_LOST":
            state.set_solution(PointingEstimate())
        elif name == "@CAMERA_FAIL":
            camera.failed = True
        elif name == "@CAMERA_OK":
            camera.failed = False
        elif name == "@BATTERY_LOW":
            state.set_hardware(HardwareCapabilities(has_bq25895=True))
            state.set_battery(
                BatteryState(
                    battery_voltage=3.55,
                    charge_status=ChargeStatus.NOT_CHARGING,
                    on_external_power=False,
                    state_of_charge_pct=4,
                    charge_current_ma=0.0,
                    vbus_voltage=0.0,
                    sys_voltage=3.5,
                    timestamp=time.monotonic(),
                )
            )
            mm.message(_("Low battery\nat {pct}%").format(pct=5), 3)
        elif name == "@BATTERY_CHARGING":
            state.set_hardware(HardwareCapabilities(has_bq25895=True))
            state.set_battery(
                BatteryState(
                    battery_voltage=4.1,
                    charge_status=ChargeStatus.FAST_CHARGING,
                    on_external_power=True,
                    state_of_charge_pct=None,
                    charge_current_ma=1500.0,
                    vbus_voltage=5.0,
                    sys_voltage=4.2,
                    timestamp=time.monotonic(),
                )
            )
        elif name == "@PUSH_OBJECT":
            mm.jump_to_label("recent")
        elif name == "@DEGRADED":
            mm.message(_("Degraded\nCheck Status"), 5)
        elif name == "@MOUNT_ON":
            mm.config_object.set_option("mount_control", True)
            mount.connect()
        elif name == "@MOUNT_DONE":
            mount.finish()
        elif name == "@MOUNT_FAULT":
            mount.fault()
        elif name == "@MOUNT_LOST":
            mount.lose()
        elif name == "@WAIT":
            self._hint_clock.now += 2 * list_wrap.END_HINT_S
            UIModule.message_until = 0.0
        else:
            raise ValueError(f"unknown event {name!r}")

    def press(self, key: str) -> None:
        """Sends one key the way the app sends it, then updates.

        Keep this in step with PiFinder/app/handlers/keys.py: LNG_UP
        and LNG_DOWN reach no handler there, so they do nothing here either.
        """
        mm = self.menu_manager
        assert mm is not None
        if key.startswith("@"):
            self._event(key)
        elif key in DIGITS:
            mm.key_number(int(key))
        elif key == "PLUS":
            mm.key_plus()
        elif key == "MINUS":
            mm.key_minus()
        elif key == "SQUARE":
            mm.key_square()
        elif key == "LEFT":
            mm.key_left()
        elif key == "UP":
            mm.key_up()
        elif key == "DOWN":
            mm.key_down()
        elif key == "RIGHT":
            mm.key_right()
        elif key == "LNG_LEFT":
            mm.key_long_left()
        elif key == "LNG_RIGHT":
            mm.key_long_right()
        elif key == "LNG_SQUARE":
            mm.key_long_square()
        elif key == "POWER_BTN":
            mm.key_power()
        elif key in HOLD_DIRECTIONS:
            UIModule.arrow_held = True
            mm.arrow_hold(HOLD_DIRECTIONS[key])
        elif key == "HOLD_END":
            UIModule.arrow_held = False
            mm.arrow_hold_end()
        elif key in ("LNG_UP", "LNG_DOWN"):
            pass
        else:
            raise ValueError(f"unknown key {key!r}")
        assert self.shared_state is not None
        UIModule.snapshot = StateSnapshot.from_state(self.shared_state)
        mm.update()

    def ui_state(self) -> tuple[str, ...]:
        """A small description of the screen: the stack of module classes,
        and whether a marking menu or the help pages are open."""
        mm = self.menu_manager
        assert mm is not None
        names = tuple(_screen_name(m) for m in mm.stack)
        if mm.marking_menu_stack:
            names += ("<marking-menu>",)
        if mm.help_images is not None:
            names += ("<help>",)
        return names

    def screen_kind(self) -> str:
        """What takes the next key: the class of the module on top, with the
        step of a wizard, or the marking menu, or the help pages."""
        mm = self.menu_manager
        assert mm is not None
        if mm.help_images is not None:
            return "<help>"
        if mm.marking_menu_stack:
            return "<marking-menu>"
        top = mm.stack[-1]
        step = getattr(top, "state", None)
        if isinstance(step, Enum):
            return f"{type(top).__name__}/{step.name}"
        return type(top).__name__

    def menu_targets(self) -> list[list[str]]:
        """Key lists that open each item of the text menu on top, if any.

        This is the menu knowledge: from a text menu, DOWN or UP moves the
        cursor to an item and RIGHT opens it.
        """
        mm = self.menu_manager
        assert mm is not None
        top = mm.stack[-1]
        # Exactly UITextMenu: UIObjectList subclasses it, and its items are
        # catalog objects, not menu items.
        if type(top) is not UITextMenu or mm.marking_menu_stack:
            return []
        current = top._current_item_index
        targets = []
        for index in range(len(top._menu_items)):
            moves = index - current
            keys = ["DOWN"] * moves if moves >= 0 else ["UP"] * -moves
            targets.append(keys + ["RIGHT"])
        return targets

    @contextlib.contextmanager
    def _time_limit(self) -> Iterator[None]:
        def on_alarm(signum: int, frame: Any) -> None:
            raise StepTimeout(f"step took longer than {self.step_timeout}s")

        previous = signal.signal(signal.SIGALRM, on_alarm)
        signal.setitimer(signal.ITIMER_REAL, self.step_timeout)
        try:
            yield
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)

    def _logged_failure(self, step: int) -> Optional[Failure]:
        for record in self._errors.records:
            where = f"{Path(record.pathname).name}:{record.lineno}"
            exc_name = ""
            if record.exc_info and record.exc_info[0] is not None:
                exc_name = f" {record.exc_info[0].__name__}"
            signature = f"logged-error {record.name} {where}{exc_name}"
            if any(part in signature for part in self.ignore_errors):
                continue
            detail = ""
            if record.exc_info:
                detail = "".join(traceback.format_exception(*record.exc_info))
            return Failure(
                kind="logged-error",
                signature=signature,
                message=record.getMessage()[:300],
                step=step,
                detail=detail,
            )
        return None

    def run(self, keys: list[str], warm: bool, force_checks: bool = False) -> RunResult:
        """Resets the UI, presses ``keys`` in turn and checks each step.

        ``force_checks`` runs the escape check even for an end screen that
        passed it before, and the leak check; the minimizer needs that.
        """
        self._runs += 1
        self.reset(warm)
        result = RunResult()
        try:
            self._run_keys(keys, force_checks, result)
            # Here, and not in _run_keys: a local name there keeps the menu
            # manager of the run, and with it the modules, alive.
            if result.failure is None and (
                force_checks or self._runs % LEAK_CHECK_EVERY == 0
            ):
                result.failure = self._leak_check(warm)
        finally:
            if self.coverage is not None:
                result.new_coverage += self.coverage()
        return result

    def _run_keys(self, keys: list[str], force_checks: bool, result: RunResult) -> None:
        mm = self.menu_manager
        assert mm is not None
        probe = self.coverage
        if probe is not None:
            result.new_coverage += probe()
        result.states.add(self.ui_state())
        for step, key in enumerate(keys):
            screen = self.screen_kind()
            # In a marking menu an arrow picks an option, for example a sort.
            place = None if mm.marking_menu_stack else _ListPlace.of(mm.stack[-1])
            failure = self._step(key, step)
            result.steps = step + 1
            if probe is not None:
                gain = probe()
                result.new_coverage += gain
                result.trace.append(Step(screen, key, gain, self.ui_state()))
            if failure is None:
                failure = self._logged_failure(step)
            if failure is None and place is not None:
                failure = self._list_jump(place, key, step)
            if failure is None:
                failure = self._blank_screen(step)
            if failure is None and len(mm.stack) > MAX_STACK_DEPTH:
                failure = Failure(
                    kind="deep-stack",
                    signature=f"deep-stack {self.ui_state()[-1]}",
                    message=f"stack depth {len(mm.stack)}",
                    step=step,
                )
            if failure is not None:
                result.failure = failure
                return
            result.states.add(self.ui_state())
        result.end_state = self.ui_state()
        result.end_screen = self.screen_kind()
        result.menu_targets = self.menu_targets()

        # The escape check depends on what the modules do, not on the menu
        # names, so the classes on the stack are enough to know the end.
        end = tuple(type(m).__name__ for m in mm.stack)
        if self.check_escape and (
            force_checks
            or end not in self._escapable
            or self._runs % ESCAPE_CHECK_EVERY == 0
        ):
            result.failure = self._escape_check()
            if result.failure is None:
                self._escapable.add(end)

    def _list_jump(self, before: _ListPlace, key: str, step: int) -> Optional[Failure]:
        """UP and DOWN may move the cursor only as _ListPlace allows."""
        mm = self.menu_manager
        assert mm is not None
        if key not in ("UP", "DOWN") or mm.stack[-1] is not before.module:
            return None
        after = _ListPlace.of(before.module)
        if after is None or after.count != before.count:
            return None
        if after.index in before.allowed_after(1 if key == "DOWN" else -1):
            return None
        return Failure(
            kind="list-jump",
            signature=f"list-jump {type(before.module).__name__} {key}",
            message=(
                f"{key} on {self.ui_state()[-1]} went from {before.index} to "
                f"{after.index} of {before.count} (hint {before.hint}, "
                f"held {before.held})"
            ),
            step=step,
        )

    def _blank_screen(self, step: int) -> Optional[Failure]:
        """A display with no lit pixel shows the user nothing. The check
        reads the last frame that the display got: during a message, a new
        screen draws nothing and the display keeps the message."""
        mm = self.menu_manager
        assert mm is not None
        if mm.display_class.device.image.getbbox() is not None:
            return None
        return Failure(
            kind="blank-screen",
            signature=f"blank-screen {type(mm.stack[-1]).__name__}",
            message=f"{self.ui_state()[-1]} draws no pixel",
            step=step,
        )

    def _leak_check(self, warm: bool) -> Optional[Failure]:
        """After a reset, no module of the run before may be alive. A module
        that something still holds stays in memory for each time the user
        opens its screen."""
        old = self._modules
        self._modules = weakref.WeakSet()
        self.reset(warm)
        gc.collect()
        if old:
            _join_short_threads(self._known_threads)
            gc.collect()
        leaked = sorted({type(module).__name__ for module in old})
        if not leaked:
            return None
        return Failure(
            kind="leak",
            signature=f"leak {leaked[0]}",
            message=f"modules still in memory after the run: {', '.join(leaked)}",
            step=-1,
        )

    def _step(self, key: str, step: int) -> Optional[Failure]:
        screen_before = self.ui_state()[-1]
        started = time.perf_counter()
        try:
            with self._time_limit():
                self.press(key)
        except StepTimeout as exc:
            tb = traceback.extract_tb(exc.__traceback__)
            return Failure(
                kind="hang",
                signature=f"hang {_hang_frame(tb)}",
                message=str(exc),
                step=step,
                detail="".join(traceback.format_exception(exc)),
            )
        except Exception as exc:
            tb = traceback.extract_tb(exc.__traceback__)
            return Failure(
                kind="exception",
                signature=f"exception {type(exc).__name__} {_pifinder_frame(tb)}",
                message=f"{type(exc).__name__}: {exc}"[:300],
                step=step,
                detail="".join(traceback.format_exception(exc)),
            )
        took = time.perf_counter() - started
        if self.slow_step is not None and took > self.slow_step:
            return Failure(
                kind="slow",
                signature=f"slow {screen_before} {key}",
                message=f"{key} on {screen_before} took {took:.2f}s",
                step=step,
            )
        return None

    def _escape_check(self) -> Optional[Failure]:
        """The user must get back to the top menu with the keys a user tries.

        LEFT goes back. Modal screens leave their mode with another key:
        SQUARE closes a marking menu and leaves align mode, 0 cancels the
        daytime alignment. So at each level the check tries, in order, the
        sequences in ESCAPE_SEQUENCES, and goes on when one of them removes
        a level: a module from the stack, a marking menu, or the help pages.
        LNG_LEFT is not used: it always jumps to the top, so it would hide
        every trap.
        """
        mm = self.menu_manager
        assert mm is not None

        def depth() -> int:
            return (
                len(mm.stack)
                + len(mm.marking_menu_stack)
                + (mm.help_images is not None)
            )

        # A user who wants to go back has released the arrows.
        if UIModule.arrow_held:
            failure = self._step("HOLD_END", -1) or self._logged_failure(-1)
            if failure is not None:
                return failure
        presses = 0
        while depth() > 1 and presses < ESCAPE_PRESSES:
            before = depth()
            sequences: tuple[tuple[str, ...], ...] = ESCAPE_SEQUENCES
            if mm.marking_menu_stack:
                # In a marking menu LEFT picks the left option.
                sequences = (("SQUARE",),) + ESCAPE_SEQUENCES
            for sequence in sequences:
                for key in sequence:
                    failure = self._step(key, -1) or self._logged_failure(-1)
                    presses += 1
                    if failure is not None:
                        return failure
                if depth() < before:
                    break
            else:
                break  # no sequence removed a level
        if depth() == 1:
            return None
        return Failure(
            kind="stuck",
            signature=f"stuck {self.ui_state()[-1]}",
            message=(
                "LEFT, SQUARE and 0 do not reach the top menu; "
                f"stack: {' > '.join(self.ui_state())}"
            ),
            step=-1,
        )
