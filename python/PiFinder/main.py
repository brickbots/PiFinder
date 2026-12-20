#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
This module is the main entry point for PiFinder it:
* Initializes the display
* Spawns keyboard process
* Sets up time/location via GPS
* Spawns camers/solver process
* then runs the UI loop

"""

import gettext

import os

# skyfield performance fix, see: https://rhodesmill.org/skyfield/accuracy-efficiency.html
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"
import time
import queue
import datetime
import json
import uuid
import sys
import logging
import traceback
import argparse
import pickle
from pathlib import Path
from PIL import Image, ImageOps
from multiprocessing import Process, Queue
from multiprocessing.managers import BaseManager

import PiFinder.i18n  # noqa: F401
from PiFinder.i18n import N_
from PiFinder import config
from PiFinder.telescope_server import goto_target
from PiFinder import utils
from PiFinder import timez
from PiFinder import keyboard_interface
from PiFinder.mount_client import network as mount_network
from PiFinder import lazy_import
import PiFinder.sound as sound
from PiFinder.types.mount import keeps_awake
from PiFinder.types.sound import Earcon, SetVolume
from PiFinder.battery_bq25895 import (
    POLL_INTERVAL as BATTERY_POLL_INTERVAL,
    LowBatteryWarner,
)

from PiFinder.multiproclogging import MultiprocLogging
from PiFinder.catalogs import CatalogBuilder, CatalogFilter, Catalogs
from PiFinder.satellite_catalog import SatelliteCatalog
from PiFinder.calc_utils import sf_utils
from PiFinder.sky_sim import SKY_SIM_COMMANDS, angular_distance
from PiFinder.state_utils import sleep_for_framerate
from PiFinder.state_snapshot import SnapshotBlock, StateReader, attach_writer

from PiFinder.ui.console import UIConsole
from PiFinder.ui.base import CurrentSnapshot, UIModule
from PiFinder.ui.menu_manager import MenuManager
from PiFinder.ui import sat_groups
from PiFinder.ui.obs_list import open_observing_list
from PiFinder.ui.object_details import UIObjectDetails

from PiFinder.state import SharedStateObj, UIState

from PiFinder.image_util import subtract_background

from PiFinder.displays import DisplayBase, get_display

import PiFinder.manager_patch as patch

from typing import Any, Optional, TYPE_CHECKING

# Mypy i8n fix
if TYPE_CHECKING:

    def _(a) -> Any:
        return a


logger = logging.getLogger("main")

# Only the child processes use these modules. Each child loads its own module,
# so the main process does not load tetra3, grpc or flask.
run_web_server = lazy_import.lazy_function("PiFinder.server", "run_server")
run_solver = lazy_import.lazy_function("PiFinder.solver", "solver")
run_pos_server = lazy_import.lazy_function(
    "PiFinder.telescope_server.lx200", "run_server"
)
run_mount_control = lazy_import.lazy_function(
    "PiFinder.mount_client.control_indi", "run"
)
run_indi_device = lazy_import.lazy_function(
    "PiFinder.telescope_server.indi_device", "run"
)
align_on_radec = lazy_import.lazy_function("PiFinder.ui.align", "align_on_radec")

# The UI uses these modules only after it shows the first screen.
UI_PRELOAD_MODULES = [
    "quaternion",
    "pandas",
    "sklearn.neighbors",
    "pydeepskylog",
    "scipy.ndimage",
    "scipy.optimize",
    "PiFinder.plot",
    "PiFinder.nearby",
]

hardware_platform = "Pi"
display_hardware = "SSD1351"
display_device: DisplayBase = DisplayBase()
keypad_pwm = None


def init_keypad_pwm():
    # TODO: Keypad pwm class that can be faked maybe?
    global keypad_pwm
    global hardware_platform
    if hardware_platform == "Pi":
        keypad_pwm = HardwarePWM(pwm_channel=1, hz=120)
        keypad_pwm.start(0)


def set_keypad_brightness(percentage: float):
    """
    keypad brightness between 0-100, although effective range seems 0-12
    """
    global keypad_pwm
    if percentage < 0 or percentage > 100:
        logger.error("Invalid percentage for keypad brightness")
        percentage = max(0, min(100, percentage))
    if keypad_pwm:
        keypad_pwm.change_duty_cycle(percentage)


def set_brightness(level, cfg):
    """
    Sets oled/keypad brightness
    0-255
    """
    global display_device
    display_device.set_brightness(level)

    if keypad_pwm:
        # determine offset for keypad
        keypad_offsets = {
            "+3": 2,
            "+2": 1.6,
            "+1": 1.3,
            "0": 1,
            "-1": 0.75,
            "-2": 0.5,
            "-3": 0.25,
            "-4": 0.13,
            "Off": 0,
        }
        keypad_brightness = cfg.get_option("keypad_brightness")
        set_keypad_brightness(level * 0.05 * keypad_offsets[keypad_brightness])


def apply_test_mode_gps(shared_state, location, console):
    """
    Fake GPS fix + datetime used while test mode is active.
    Called on toggle-ON and at startup when test_mode was persisted,
    so a reboot in test mode comes back fully in test mode.
    """
    dt = timez.utc(2025, 6, 28, 11, 0, 0)
    shared_state.set_datetime(dt)
    location.lat = 41.13
    location.lon = -120.97
    location.altitude = 1315
    location.source = "test"
    location.error_in_m = 5
    location.lock = True
    location.lock_type = 3
    location.last_gps_lock = timez.local_now().time().isoformat()[:8]
    console.write(f"GPS: Location {location.lat} {location.lon} {location.altitude}")
    shared_state.set_location(location)
    sf_utils.set_location(
        location.lat,
        location.lon,
        location.altitude,
    )


# The warning after the start for each part that the startup check or a
# process reports with "DEGRADED_OPS <part>".
DEGRADED_MESSAGES = {
    "IMU": N_("IMU fault\nCheck Status"),
    "BATT": N_("Battery fault\nCheck Status"),
}


def degraded_message(console_msg: str) -> str:
    """The translated warning for a "DEGRADED_OPS <part>" message."""
    part = console_msg.removeprefix("DEGRADED_OPS").strip()
    return _(DEGRADED_MESSAGES.get(part, N_("Degraded\nCheck Status")))


def rollback_cause(notice: Path) -> str:
    """The "by" field of the watchdog's rollback notice, or "" when the
    notice has none or cannot be read."""
    try:
        by = json.loads(notice.read_text()).get("by", "")
    except (OSError, ValueError, AttributeError):
        return ""
    return by if isinstance(by, str) else ""


def setup_dirs():
    utils.create_path(Path(utils.data_dir))
    utils.create_path(Path(utils.data_dir, "captures"))
    utils.create_path(Path(utils.data_dir, "obslists"))
    utils.create_path(Path(utils.data_dir, "screenshots"))
    utils.create_path(Path(utils.data_dir, "solver_debug_dumps"))
    utils.create_path(Path(utils.data_dir, "logs"))
    utils.create_path(Path(utils.data_dir, "telemetry"))
    os.chmod(Path(utils.data_dir), 0o777)


patch.apply()

# GIL switch interval for the UI process, in seconds (Python default 0.005).
UI_SWITCH_INTERVAL = 0.001


class StateManager(BaseManager):
    pass


StateManager.register("SharedState", SharedStateObj)
StateManager.register("UIState", UIState)
StateManager.register("NewImage", Image.new)


class PowerManager:
    def __init__(self, cfg, shared_state, display_device):
        self.cfg = cfg
        self.shared_state = shared_state
        self.display_device = display_device
        self.last_activity = time.time()
        self.sleep_start_time = None
        self.screen_off_start_time = None
        # This class is the only writer of the shared power state, so it
        # keeps the value itself and never reads it back.
        self.power_state = 1

    def register_activity(self):
        """
        Resets idle counter, wakes up systems if needed
        returns True if activity caused wakeup
        """
        self.last_activity = time.time()

        # power states
        # -1 = Screen off
        #  0 = Sleep
        #  1 = Wake
        if self.power_state < 1:
            # wake up
            self.wake_up()
            return True

        return False

    def wake_up(self):
        """
        Do all the wakeup things
        """
        self.last_activity = time.time()
        self.sleep_start_time = None
        self.screen_off_start_time = None
        self.power_state = 1
        self.shared_state.set_power_state(1)
        self.wake_screen()

    def go_to_sleep(self):
        """
        Do all the sleep things
        """
        self.power_state = 0
        self.shared_state.set_power_state(0)
        self.sleep_start_time = time.time()
        self.sleep_screen()

    def update(self, keep_awake: bool = False):
        """
        Check IMU for activity
        go to sleep if needed
        if asleep, Introduce wait state

        keep_awake: the screen on top (e.g. upgrade progress) must not dim.
        """
        if keep_awake or self.get_sleep_timeout() <= 0:
            # Disabled, or held awake
            self.register_activity()
            return

        if self.power_state > 0:
            # We are awake, should we sleep?
            if time.time() - self.last_activity > self.get_sleep_timeout():
                self.go_to_sleep()

        elif self.power_state == 0:
            # We are asleep, should we wake up or go to screen off?
            _imu = UIModule.snapshot.imu()
            if _imu:
                if _imu.moving:
                    self.wake_up()
                    return

            # Check if we should turn screen off
            screen_off_timeout = self.get_screen_off_timeout()
            if (
                screen_off_timeout > 0
                and self.sleep_start_time is not None
                and time.time() - self.sleep_start_time > screen_off_timeout
            ):
                self.screen_off()

        # Screen off mode: LED heartbeat, longer sleep
        if self.power_state == -1:
            _imu = UIModule.snapshot.imu()
            if _imu and _imu.moving:
                self.wake_up()
                return
            self.update_heartbeat()
            time.sleep(1.0)
            return

        # should we pause execution for a bit?
        if self.power_state < 1:
            time.sleep(0.2)

    def get_sleep_timeout(self):
        """
        returns the sleep timeout amount
        """
        sleep_timeout_option = self.cfg.get_option("sleep_timeout")
        sleep_timeout = {
            "Off": -1,
            "10s": 10,
            "20s": 20,
            "30s": 30,
            "1m": 60,
            "2m": 120,
        }[sleep_timeout_option]
        return sleep_timeout

    def get_screen_off_timeout(self):
        """
        returns the screen off timeout amount
        """
        screen_off_option = self.cfg.get_option("screen_off_timeout")
        screen_off = {
            "Off": -1,
            "30s": 30,
            "1m": 60,
            "10m": 600,
            "30m": 1800,
        }[screen_off_option]
        return screen_off

    def wake_screen(self) -> None:
        screen_brightness = self.cfg.get_option("display_brightness")
        set_brightness(screen_brightness, self.cfg)
        self.display_device.device.show()

    def sleep_screen(self):
        screen_brightness = self.cfg.get_option("display_brightness")
        set_brightness(int(screen_brightness / 4), self.cfg)
        self.display_device.device.show()

    def screen_off(self):
        """Completely blank screen and turn off LEDs"""
        self.power_state = -1
        self.shared_state.set_power_state(-1)
        self.screen_off_start_time = time.time()
        self.display_device.device.hide()
        set_keypad_brightness(0)

    def update_heartbeat(self):
        """Pulse all LEDs briefly every hour"""
        if self.screen_off_start_time is None:
            return
        seconds_into_hour = (time.time() - self.screen_off_start_time) % 3600
        if seconds_into_hour < 0.5:
            set_keypad_brightness(2)
        else:
            set_keypad_brightness(0)


def start_profiling():
    """Start profiling for performance analysis"""
    import cProfile

    profiler = cProfile.Profile()
    profiler.enable()
    startup_profile_start = time.time()
    return profiler, startup_profile_start


def stop_profiling(profiler, startup_profile_start):
    """Stop profiling and save results"""
    import pstats

    profiler.disable()
    startup_profile_time = time.time() - startup_profile_start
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


def _build_pygame_keymaps():
    """
    Build the pygame key -> KeyboardInterface keycode maps used when a pygame
    display is active. Returns (key_map, ctrl_key_map).

    Ctrl+key produces the ALT_* keycodes, which emulate the hardware keypad's
    SQUARE-modifier chord (see keyboard_local.py). Pulled out of main() purely
    to keep the event loop readable; see docs/adr/0004 for why pygame keys are
    captured in the main process at all rather than in a keyboard_* subprocess.
    """
    import pygame
    from PiFinder.keyboard_interface import KeyboardInterface

    # +/= and - for PLUS/MINUS, Enter/Space/Z for SQUARE, M for LNG_SQUARE,
    # and LONG_NUMBER_LETTERS for the long presses of the number keys (X for
    # key 1, U for key 7)
    key_map = {
        pygame.K_LEFT: KeyboardInterface.LEFT,
        pygame.K_UP: KeyboardInterface.UP,
        pygame.K_DOWN: KeyboardInterface.DOWN,
        pygame.K_RIGHT: KeyboardInterface.RIGHT,
        pygame.K_EQUALS: KeyboardInterface.PLUS,
        pygame.K_PLUS: KeyboardInterface.PLUS,
        pygame.K_KP_PLUS: KeyboardInterface.PLUS,
        pygame.K_MINUS: KeyboardInterface.MINUS,
        pygame.K_KP_MINUS: KeyboardInterface.MINUS,
        pygame.K_RETURN: KeyboardInterface.SQUARE,
        pygame.K_KP_ENTER: KeyboardInterface.SQUARE,
        pygame.K_SPACE: KeyboardInterface.SQUARE,
        pygame.K_z: KeyboardInterface.SQUARE,
        pygame.K_m: KeyboardInterface.LNG_SQUARE,
        pygame.K_0: 0,
        pygame.K_1: 1,
        pygame.K_2: 2,
        pygame.K_3: 3,
        pygame.K_4: 4,
        pygame.K_5: 5,
        pygame.K_6: 6,
        pygame.K_7: 7,
        pygame.K_8: 8,
        pygame.K_9: 9,
    }
    for number, letter in KeyboardInterface.LONG_NUMBER_LETTERS.items():
        long_code, _hold_code = KeyboardInterface.LONG_NUMBER_KEYS[number]
        key_map[getattr(pygame, f"K_{letter}")] = long_code

    ctrl_key_map = {
        pygame.K_EQUALS: KeyboardInterface.ALT_PLUS,
        pygame.K_PLUS: KeyboardInterface.ALT_PLUS,
        pygame.K_KP_PLUS: KeyboardInterface.ALT_PLUS,
        pygame.K_MINUS: KeyboardInterface.ALT_MINUS,
        pygame.K_KP_MINUS: KeyboardInterface.ALT_MINUS,
        pygame.K_LEFT: KeyboardInterface.ALT_LEFT,
        pygame.K_UP: KeyboardInterface.ALT_UP,
        pygame.K_DOWN: KeyboardInterface.ALT_DOWN,
        pygame.K_RIGHT: KeyboardInterface.ALT_RIGHT,
        pygame.K_0: KeyboardInterface.ALT_0,
    }

    return key_map, ctrl_key_map


def drain_gps_queue(gps_queue, pending: dict) -> list:
    """Take every message from gps_queue into `pending`, one per kind, and
    return the resets ("reset", "reset_datetime") in their order.

    "fix": the fix with the smallest error. One by one, the main loop applied
    only a fix with a smaller error than the one before, so the result was
    the best fix. "time": the newest time; force if any of them was
    time_force. "satellites", "comms": the newest. A reset drops an older
    pending fix, a reset_datetime an older pending time; the caller does the
    resets before it applies what is pending.
    """
    resets = []
    try:
        while True:
            gps_msg, gps_content = gps_queue.get(block=False)
            if gps_msg == "reset":
                pending.pop("fix", None)
                resets.append(gps_msg)
            elif gps_msg == "reset_datetime":
                pending.pop("time", None)
                resets.append(gps_msg)
            elif gps_msg in ("time", "time_force"):
                force = gps_msg == "time_force" or (
                    "time" in pending and pending["time"][1]
                )
                pending["time"] = (gps_content, force)
            elif gps_msg == "fix":
                held = pending.get("fix")
                if held is None or float(gps_content.get("error_in_m", 0) or 0) < float(
                    held.get("error_in_m", 0) or 0
                ):
                    pending["fix"] = gps_content
            elif gps_msg in ("satellites", "comms"):
                pending[gps_msg] = gps_content
    except queue.Empty:
        pass
    return resets


# Hold codes of the keypad scanner -> arrow direction.
HOLD_DIRECTIONS = {
    keyboard_interface.KeyboardInterface.HOLD_UP: "up",
    keyboard_interface.KeyboardInterface.HOLD_DOWN: "down",
    keyboard_interface.KeyboardInterface.HOLD_LEFT: "left",
    keyboard_interface.KeyboardInterface.HOLD_RIGHT: "right",
}


def must_stay_awake(menu_manager, snapshot) -> bool:
    """True while the screen on top or a mount follow must keep the
    PiFinder awake. A key press that wakes the PiFinder does nothing else,
    so a sleep during a follow would lose the "I see it" press at the meet
    point."""
    return menu_manager.keep_awake() or keeps_awake(snapshot.mount_status())


# Long press codes of the number keys -> (number, held). A HOLD_ code comes
# while the key is down (keypad), and HOLD_END follows at the release.
LONG_NUMBER_CODES = {
    code: (number, held)
    for number, (long_code, hold_code) in (
        keyboard_interface.KeyboardInterface.LONG_NUMBER_KEYS.items()
    )
    for code, held in ((long_code, False), (hold_code, True))
}

# A tour object selects the observing list object within this distance.
TOUR_SELECT_DEG = 0.5
# Seconds on screen of a [kind, text] console message, by kind.
STATUS_MESSAGE_SECONDS = {"WARNING": 3.0, "MOUNT": 1.5, "CONFIRM": 2.0}
# Seconds on screen of a console message of three lines or more.
LONG_MESSAGE_SECONDS = 6.0
# ui_queue commands of the web server -> mount process command types.
MOUNT_UI_COMMANDS = {"mount_park": "park", "mount_unpark": "unpark"}
# The tuple commands of the ui queue that the main loop runs itself.
UI_TUPLE_COMMANDS = ("load_obslist", "push_target", "align_on_radec")


def ui_command_route(command: Any) -> Optional[str]:
    """Where the main loop sends a ui queue command that is not a string:
    its name if the name is in UI_TUPLE_COMMANDS, "dev" for another tuple
    of two items (forward_dev_command), None for a command of a bad shape.
    The loop logs and skips a bad command, so that a fault in another
    process does not stop the main process."""
    if not isinstance(command, tuple):
        return None
    name = command[0] if command else None
    if isinstance(name, str) and name in UI_TUPLE_COMMANDS:
        return name
    if len(command) == 2:
        return "dev"
    return None


def forward_dev_command(command, integrator_queue, mount_queue) -> None:
    """Send a (name, argument) command of the sky simulator page on: the
    start and stop of the simulator to the integrator, a GoTo (J2000) and a
    stop to the mount process."""
    name, argument = command
    if name in SKY_SIM_COMMANDS:
        integrator_queue.put(command)
    elif name == "mount_goto":
        mount_queue.put(
            {
                "type": "goto_target",
                "ra": argument["ra"],
                "dec": argument["dec"],
                "epoch": "J2000",
            }
        )
    elif name == "mount_stop":
        mount_queue.put({"type": "stop_movement"})


def select_tour_object(target: dict, ui_state, menu_manager) -> bool:
    """Open the object of the observing list nearest to a sky simulator
    tour target ({"name", "ra", "dec"}, J2000), within TOUR_SELECT_DEG. The
    object screen gets the observing list, so Next and Prev of the mount
    page walk the tour. It replaces an object screen on top of the stack.
    False if no object is near."""
    position = (target["ra"], target["dec"])
    objects = list(ui_state.observing_list() or [])
    best, best_distance = None, TOUR_SELECT_DEG
    for index, obj in enumerate(objects):
        distance = angular_distance((obj.ra, obj.dec), position)
        if distance <= best_distance:
            best, best_distance = index, distance
    if best is None:
        logger.info("Sky simulator: %s is not in the observing list", target["name"])
        return False
    if menu_manager.stack[-1].item_definition.get("label") == "object_details":
        menu_manager.remove_from_stack()
    menu_manager.add_to_stack(
        {
            "name": objects[best].display_name,
            "class": UIObjectDetails,
            "object": objects[best],
            "object_list": objects,
            "object_index": best,
            "label": "object_details",
        }
    )
    return True


def show_status_message(menu_manager, console, message) -> None:
    """Show a [kind, text] message from a worker process on the screen,
    and keep it in the console log. Kinds: "WARNING" (a fault), "MOUNT"
    (mount control progress) and "CONFIRM" (the mount accepted a user
    input, for example "Seen"). The mount page hides "MOUNT" only."""
    kind, text = str(message[0]), str(message[1])
    console.write(f"{kind}: {text}")
    # The mount page shows mount progress in its status band.
    if kind == "MOUNT" and getattr(menu_manager.stack[-1], "shows_mount_status", False):
        return
    seconds = STATUS_MESSAGE_SECONDS.get(kind, 2.0)
    lines = text.count("\n") + 1
    if lines > 2:
        # A longer message gets a larger box and more time.
        size = sat_groups.message_box(menu_manager.stack[-1], lines)
        menu_manager.message(text, max(seconds, LONG_MESSAGE_SECONDS), size=size)
        return
    menu_manager.message(text, seconds)


def main(
    log_helper: MultiprocLogging,
    script_name=None,
    show_fps=False,
    verbose=False,
    profile_startup=False,
    record_path=None,
    record_audio=False,
    sky_sim=None,
) -> None:
    """
    Get this show on the road!
    """
    global display_device, display_hardware

    # init queues
    console_queue: Queue = Queue()
    keyboard_queue: Queue = Queue()
    gps_queue: Queue = Queue()
    camera_command_queue: Queue = Queue()
    solver_queue: Queue = Queue()
    alignment_command_queue: Queue = Queue()
    alignment_response_queue: Queue = Queue()
    ui_queue: Queue = Queue()

    # init queues for logging
    keyboard_logqueue: Queue = log_helper.get_queue()
    gps_logqueue: Queue = log_helper.get_queue()
    camera_logqueue: Queue = log_helper.get_queue()
    solver_logqueue: Queue = log_helper.get_queue()
    server_logqueue: Queue = log_helper.get_queue()
    posserver_logqueue: Queue = log_helper.get_queue()
    integrator_logqueque: Queue = log_helper.get_queue()
    imu_logqueue: Queue = log_helper.get_queue()
    battery_logqueue: Queue = log_helper.get_queue()
    sound_logqueue: Queue = log_helper.get_queue()
    mountcontrol_logqueue: Queue = log_helper.get_queue()
    indidevice_logqueue: Queue = log_helper.get_queue()

    # Refuse to start if another instance is already running. A second copy
    # would otherwise boot and let its subsystems (web/pos-server ports, cedar
    # shmem, hardware devices) silently collide with the live one.
    if not utils.acquire_single_instance_lock():
        return

    # Start log consolidation process first.
    log_helper.start()

    display_device = get_display(display_hardware)
    init_keypad_pwm()
    setup_dirs()

    # Instantiate base keyboard class for keycode
    keyboard_base = keyboard_interface.KeyboardInterface()

    os_detail, platform, arch = utils.get_os_info()
    logger.info("PiFinder running on %s, %s, %s", os_detail, platform, arch)

    # init UI Modes
    integrator_command_queue: Queue = Queue()
    mountcontrol_queue: Queue = Queue()

    command_queues = {
        "camera": camera_command_queue,
        "console": console_queue,
        "ui_queue": ui_queue,
        "align_command": alignment_command_queue,
        "align_response": alignment_response_queue,
        "gps": gps_queue,
        "integrator": integrator_command_queue,
        "mountcontrol": mountcontrol_queue,
    }
    cfg = config.Config()

    # Advanced > Mount Network: the firewall follows the marker file.
    mount_network.set_mount_network(cfg.get_option("mount_network"))

    # init screen
    screen_brightness = cfg.get_option("display_brightness")
    set_brightness(screen_brightness, cfg)

    # Now that the keypad backlights are up, turn off the Raspberry Pi's red
    # power LED — it's a bright, fixed-on light that hurts night vision.  The
    # LED is on/off only (not dimmable).  Best-effort; never block startup.
    try:
        utils.get_sys_utils().set_power_led(False)
    except Exception as e:
        logger.warning("Could not turn off power LED: %s", e)

    if cfg.get_option("screen_direction") in ["as_bloom", "as_heart"]:
        display_device.device.rotate = 2

    # Set user interface language
    lang = cfg.get_option("language", "en")
    langXX = gettext.translation(
        "messages", "locale", languages=[lang], fallback=(lang == "en")
    )
    langXX.install()

    # The manager process writes the most-read shared state into a
    # shared-memory snapshot, which the UI reads without a round trip to the
    # manager (see state_snapshot).
    snapshot_block = SnapshotBlock()
    manager = StateManager()
    manager.start(initializer=attach_writer, initargs=(snapshot_block.spec,))
    with manager:
        shared_state = manager.SharedState()  # type: ignore[attr-defined]
        # BaseManager keeps its process in _process.
        state_reader = StateReader(
            snapshot_block.spec,
            manager_alive=manager._process.is_alive,  # type: ignore[attr-defined]
        )
        location = shared_state.location()
        ui_state = manager.UIState()  # type: ignore[attr-defined]
        show_fps = show_fps or cfg.get_option("show_fps", False)
        ui_state.set_show_fps(show_fps)
        UIModule.frame_rate.visible = show_fps
        ui_state.set_hint_timeout(cfg.get_option("hint_timeout"))
        shared_state.set_ui_state(ui_state)
        shared_state.set_arch(arch)  # Normal
        shared_state.set_hardware(capabilities)
        # Initialize test_mode from config so camera process can read it at startup
        shared_state.set_test_mode(cfg.get_option("test_mode", False))
        logger.debug("Ui state in main is" + str(shared_state.ui_state()))
        console = UIConsole(
            display_device, None, shared_state, command_queues, cfg, Catalogs([])
        )
        if shared_state.test_mode():
            apply_test_mode_gps(shared_state, location, console)
        console.write("Starting....")
        console.update()
        logger.info("Starting ....")

        # One-shot notice from the boot watchdog: a failed upgrade, or a
        # failed recovery mode, was rolled back to this generation.
        upgrade_failed_notice = utils.data_dir / "upgrade_failed.json"
        if upgrade_failed_notice.exists():
            if rollback_cause(upgrade_failed_notice) == "recovery":
                console.write("!! Recovery failed")
            else:
                console.write("!! Update failed")
            console.write("!! Rolled back")
            console.update()
            logger.warning("Previous boot failed; watchdog rolled back")
            try:
                upgrade_failed_notice.unlink()
            except OSError:
                pass

        # spawn gps service....
        console.write("   GPS")
        console.update()
        logger.info("   GPS")
        gps_process = Process(
            name="GPS",
            target=gps_monitor.gps_monitor,
            args=(
                gps_queue,
                console_queue,
                gps_logqueue,
            ),
        )
        gps_process.start()
        console.set_shared_state(shared_state)

        # spawn keyboard service....
        console.write("   Keyboard")
        logger.info("   Keyboard")
        console.update()
        keyboard_process = Process(
            name="Keyboard",
            target=keyboard.run_keyboard,
            args=(keyboard_queue, shared_state, keyboard_logqueue),
        )
        keyboard_process.start()
        if script_name:
            script_path = str(utils.pifinder_dir / "scripts" / f"{script_name}.pfs")
            p = Process(
                name="Script",
                target=keyboard_interface.KeyboardInterface.run_script,
                args=(script_path, keyboard_queue, keyboard_logqueue),
            )
            p.start()

        # Web server
        console.write("   Webserver")
        logger.info("   Webserver")
        console.update()

        server_process = Process(
            name="Webserver",
            target=run_web_server,
            args=(
                keyboard_queue,
                ui_queue,
                gps_queue,
                shared_state,
                server_logqueue,
                verbose,
                display_device.resolution,
            ),
        )
        server_process.start()

        console.write("   Camera")
        logger.info("   Camera")
        console.update()
        camera_image = manager.NewImage("RGB", (512, 512))  # type: ignore[attr-defined]
        image_process = Process(
            name="Camera",
            target=camera.get_images,
            args=(
                shared_state,
                camera_image,
                camera_command_queue,
                console_queue,
                camera_logqueue,
            ),
        )
        image_process.start()
        time.sleep(1)

        # IMU
        console.write("   IMU")
        logger.info("   IMU")
        console.update()
        # A bad or absent IMU can hold the I2C bus, so the IMU process
        # does not read it. The warning below names the part.
        imu_kwargs = {} if capabilities.imu_usable else {"use_sensor": False}
        imu_process = Process(
            name="IMU",
            target=imu.imu_monitor,
            args=(shared_state, console_queue, imu_logqueue),
            kwargs=imu_kwargs,
        )
        imu_process.start()
        for part in capabilities.degraded_parts():
            console_queue.put(f"DEGRADED_OPS {part}")

        # Battery monitor (rev4 BQ25895 only; read-only telemetry)
        if capabilities.has_bq25895:
            console.write("   Battery")
            logger.info("   Battery")
            console.update()
            battery_process = Process(
                name="Battery",
                target=battery.battery_monitor,
                args=(shared_state, console_queue, ui_queue, battery_logqueue),
            )
            battery_process.start()

        # Sound / earcons (rev4 buzzer only; real hardware only — there is no
        # PWM to drive under -fh, so dev stays silent and sound_queue is None).
        # request() no-ops on the None queue (see PiFinder.sound).
        sound_queue: Optional[Queue] = None
        sound_process = None
        if capabilities.has_buzzer and hardware_platform == "Pi":
            console.write("   Sound")
            logger.info("   Sound")
            console.update()
            sound_queue = Queue()
            sound_process = Process(
                name="Sound",
                target=sound.sound_monitor,
                args=(sound_queue, shared_state, sound_logqueue),
            )
            sound_process.start()
            # Push the configured level (applied silently), then the startup
            # cue. Restarts are intentionally not distinguished — every boot
            # plays STARTUP.
            sound_queue.put(SetVolume(cfg.get_option("sound_volume")))
            sound.request(sound_queue, Earcon.STARTUP)

        # Solver
        console.write("   Solver")
        logger.info("   Solver")
        console.update()
        solver_process = Process(
            name="Solver",
            target=run_solver,
            args=(
                shared_state,
                solver_queue,
                camera_image,
                console_queue,
                solver_logqueue,
                alignment_command_queue,
                alignment_response_queue,
                camera_command_queue,  # For raw SQM capture
                verbose,
            ),
        )
        solver_process.start()

        # Integrator
        console.write("   Integrator")
        logger.info("   Integrator")
        console.update()
        integrator_process = Process(
            name="Integrator",
            target=integrator.integrator,
            args=(
                shared_state,
                solver_queue,
                console_queue,
                integrator_logqueque,
                verbose,
            ),
            kwargs={
                "command_queue": integrator_command_queue,
                "camera_command_queue": camera_command_queue,
                "sky_sim": sky_sim,
            },
        )
        integrator_process.start()

        # Server
        console.write("  POS Server")
        logger.info("  POS Server")
        console.update()
        posserver_process = Process(
            name="SkySafariServer",
            target=run_pos_server,
            args=(shared_state, ui_queue, posserver_logqueue),
        )
        posserver_process.start()

        # Mount control (INDI). The process reads its settings from the
        # config, is idle while mount control is off, and applies changed
        # settings on reload_config.
        console.write("  Mount Control")
        logger.info("  Mount Control")
        console.update()
        mountcontrol_process = Process(
            name="MountControl",
            target=run_mount_control,
            args=(
                mountcontrol_queue,
                console_queue,
                shared_state,
                mountcontrol_logqueue,
            ),
        )
        mountcontrol_process.start()

        # The PiFinder INDI device for INDI clients such as SkySafari 7.
        console.write("  INDI Device")
        logger.info("  INDI Device")
        console.update()
        indidevice_process = Process(
            name="IndiDevice",
            target=run_indi_device,
            args=(shared_state, mountcontrol_queue, ui_queue, indidevice_logqueue),
        )
        indidevice_process.start()

        # Initialize Catalogs
        console.write("   Catalogs")
        logger.info("   Catalogs")
        console.update()

        # Start profiling (uncomment to enable performance analysis)
        # profiler, startup_profile_start = start_profiling()

        # The UI thread waits for a shared-state answer many times per frame.
        # After each wait it needs the GIL back, and a busy thread in this
        # process (the catalog loader) keeps it for up to the switch
        # interval. The 5 ms default cut the frame rate to a few FPS while
        # catalogs loaded. All worker processes are already started, so this
        # applies to the UI process only.
        sys.setswitchinterval(UI_SWITCH_INTERVAL)

        # Open the catalogs (numpy columns, see catalog_arrays)
        catalogs: Catalogs = CatalogBuilder().build(shared_state)

        # Establish the common catalog filter object
        _new_filter = CatalogFilter(shared_state=CurrentSnapshot())
        _new_filter.load_from_config(cfg)
        catalogs.set_catalog_filter(_new_filter)

        # The result of a satellite download that the user asked for with
        # "Update now" in the Sat groups menu shows on any screen.
        satellite_catalog = catalogs.get_catalog_by_code("SA")
        if isinstance(satellite_catalog, SatelliteCatalog):
            satellite_catalog.on_refresh_done = sat_groups.downloads.post_result

        # Initialize Gaia chart generator in background to avoid first-use delay
        console.write("   Gaia Charts")
        console.update()
        logger.info("   Initializing Gaia chart generator...")
        from PiFinder.object_images.gaia_chart import get_gaia_chart_generator

        # The generator only reads location and SQM, so it gets the view of
        # the current frame's snapshot, not the shared-state proxy.
        chart_gen = get_gaia_chart_generator(cfg, CurrentSnapshot())
        # Trigger background loading so catalog is ready when needed
        chart_gen.ensure_catalog_loading()
        logger.info("   Gaia chart background loading started")

        # The number of the last GoTo target with no catalog object.
        push_sequence = 0
        console.write("   Menus")
        console.update()

        # Initialize menu manager
        menu_manager = MenuManager(
            display_device,
            camera_image,
            shared_state,
            command_queues,
            cfg,
            catalogs,
        )

        # Initialize power manager
        power_manager = PowerManager(cfg, shared_state, display_device)

        # Start main event loop
        console.write("   Event Loop")
        logger.info("   Event Loop")
        console.update()

        # Everything is constructed and the display is live: declare readiness
        # to systemd. This is the health signal the boot watchdog keys off —
        # a build that dies before this line never reports READY and fails its
        # trial. No-op outside systemd (development runs).
        utils.sd_notify("READY=1")

        # Load the UI modules in the background. All child processes are
        # forked now, so a background import cannot deadlock a child. A start
        # before READY slows the catalog load, because both need the GIL.
        lazy_import.preload(UI_PRELOAD_MODULES)

        # Stop profiling (uncomment to analyze startup performance)
        # stop_profiling(profiler, startup_profile_start)

        # Pygame can only read keyboard events from the process that owns the
        # display window, and pynput/PyHotKey (keyboard_local) can't read the
        # keyboard under Wayland. So when a pygame display is active we capture
        # keys here in the main loop; the spawned keyboard process is the no-op
        # keyboard_none. See docs/adr/0004-pygame-keyboard-in-main-loop.md.
        pygame_events_enabled = display_hardware.startswith("pg_")
        if pygame_events_enabled:
            import pygame

            logger.info("Pygame event polling enabled for keyboard input")
            pygame_key_map, pygame_ctrl_key_map = _build_pygame_keymaps()

        # Start the recording only now: a child process forked after this
        # keeps the ffmpeg pipe open, and the video file does not end.
        if record_path:
            display_device.start_recording(Path(record_path), record_audio)

        # Advisory low-battery warnings (ADR 0021). UI-only: the shutdown
        # trigger lives in the battery monitor and keys on ADC validity,
        # never on this estimate.
        low_battery_warner = LowBatteryWarner()
        last_battery_watch = 0.0
        # The sky simulator tour object that the UI selected last.
        last_tour_target = None

        log_time = True
        # GPS messages waiting to go to the shared state (see the GPS block in
        # the loop), and when satellites and comms last went there.
        gps_pending: dict = {}
        gps_last_push = {"satellites": 0.0, "comms": 0.0}

        # Start of main except handler / loop
        try:
            while True:
                # Poll pygame keyboard events
                if pygame_events_enabled:
                    for event in pygame.event.get():
                        if event.type == pygame.KEYDOWN:
                            ctrl_held = event.mod & pygame.KMOD_CTRL
                            if ctrl_held and event.key in pygame_ctrl_key_map:
                                keyboard_queue.put(pygame_ctrl_key_map[event.key])
                            elif event.key in pygame_key_map:
                                keyboard_queue.put(pygame_key_map[event.key])
                        elif event.type == pygame.MOUSEBUTTONDOWN:
                            # The demo display maps a click on a button
                            # in its photo to that key.
                            clicked = display_device.keycode_for_event(event)
                            if clicked is not None:
                                keyboard_queue.put(clicked)
                        elif event.type == pygame.QUIT:
                            logger.info("Pygame window closed, exiting...")
                            raise KeyboardInterrupt

                # Console
                try:
                    console_msg = console_queue.get(block=False)
                    if isinstance(console_msg, (list, tuple)):
                        show_status_message(menu_manager, console, console_msg)
                    elif console_msg.startswith("DEGRADED_OPS"):
                        menu_manager.message(degraded_message(console_msg), 5)
                        time.sleep(5)
                    else:
                        console.write(console_msg)
                except queue.Empty:
                    # Frame-rate-limit the main loop; sleep_for_framerate also
                    # handles power-save by sleeping longer when asleep.
                    sleep_for_framerate(UIModule.snapshot)

                # One read of the shared state for this frame. Screens read
                # it from UIModule.snapshot.
                UIModule.snapshot = state_reader.read()

                # A sky simulator tour of an observing list: select the
                # object that the telescope is at or moves to.
                sim_status = UIModule.snapshot.sky_sim()
                if sim_status and sim_status.get("moving"):
                    # The simulated telescope moves: on a real PiFinder the
                    # IMU sees that and keeps it awake.
                    power_manager.register_activity()
                tour_target = None
                if sim_status and sim_status.get("select"):
                    tour_target = sim_status.get("target")
                if tour_target != last_tour_target:
                    last_tour_target = tour_target
                    if tour_target and "ra" in tour_target:
                        if select_tour_object(tour_target, ui_state, menu_manager):
                            # A new object on the screen, as after a key.
                            power_manager.register_activity()

                # GPS. The GPS process sends many messages a second, and each
                # one applied is a round trip to the shared state: on a CM4
                # that was about a seventh of the UI thread's time. So drain
                # the queue first and keep the newest message of each kind;
                # reset and reset_datetime still act in their place. The fix
                # and the time go on at once; satellites and comms are
                # display values and go on at most once a second.
                for gps_reset in drain_gps_queue(gps_queue, gps_pending):
                    if gps_reset == "reset":
                        location.reset()
                        shared_state.set_location(location)
                    else:
                        shared_state.reset_datetime()
                if "fix" in gps_pending:
                    gps_content = gps_pending.pop("fix")
                    if gps_content["lat"] + gps_content["lon"] != 0:
                        location = shared_state.location()

                    # Only update GPS fixes, as soon as it's loaded or comes from the WEB it's untouchable
                    # "replay" is protected too: a telemetry replay owns the
                    # location until it ends and restores the original.
                    if (
                        not location.source == "WEB"
                        and not location.source.startswith("CONFIG:")
                        and not location.source == "MANUAL"
                        and not location.source == "replay"
                        and (
                            location.error_in_m == 0
                            or float(gps_content["error_in_m"])
                            < float(location.error_in_m)  # Only if new error is smaller
                        )
                    ):
                        logger.debug(
                            f"Updating GPS location: new content: {gps_content}, old content: {location}"
                        )
                        location.lat = gps_content["lat"]
                        location.lon = gps_content["lon"]
                        location.altitude = gps_content["altitude"]
                        location.source = gps_content["source"]
                        if "error_in_m" in gps_content:
                            location.error_in_m = gps_content["error_in_m"]
                        if "lock" in gps_content:
                            location.lock = gps_content["lock"]
                        if "lock_type" in gps_content:
                            location.lock_type = gps_content["lock_type"]

                        # Update last_gps_lock timestamp when lock is set
                        if "lock" in gps_content and gps_content["lock"]:
                            dt = shared_state.datetime()
                            if dt is None:
                                location.last_gps_lock = "--"
                            else:
                                location.last_gps_lock = dt.time().isoformat()[:8]
                            console.write(
                                f"GPS: Location {location.lat} {location.lon} {location.altitude} {location.error_in_m}"
                            )
                            shared_state.set_location(location)
                            sf_utils.set_location(
                                location.lat,
                                location.lon,
                                location.altitude,
                            )
                if "time" in gps_pending:
                    gps_content, gps_force = gps_pending.pop("time")
                    if isinstance(gps_content, datetime.datetime):
                        gps_dt = gps_content
                    else:
                        gps_dt = gps_content["time"]
                    shared_state.set_datetime(gps_dt, force=gps_force)
                    if log_time:
                        logger.info("GPS Time (logged only once): %s", gps_dt)
                        log_time = False
                gps_now = time.monotonic()
                if (
                    "satellites" in gps_pending
                    and gps_now - gps_last_push["satellites"] >= 1.0
                ):
                    gps_last_push["satellites"] = gps_now
                    shared_state.set_sats(gps_pending.pop("satellites"))
                if "comms" in gps_pending and gps_now - gps_last_push["comms"] >= 1.0:
                    gps_last_push["comms"] = gps_now
                    # The GPS process has no shared_state, so liveness
                    # reaches the STATUS screen only by way of this
                    # queue. Stamp arrival here rather than at the
                    # sending end: the row renders in this process, so
                    # this is the only clock it can safely subtract.
                    shared_state.set_gps_comms((gps_pending.pop("comms"), gps_now))

                # Gaia catalog loading removed - now lazy-loads on first chart view
                # (object_images triggers loading when needed)

                # ui queue
                try:
                    ui_command = ui_queue.get(block=False)
                except queue.Empty:
                    ui_command = None
                if ui_command is not None and not isinstance(ui_command, str):
                    # The commands of the sky simulator page, the GoTo and
                    # the Align. A tuple can hold a dict: route it before
                    # the "in" tests below, which hash the command.
                    ui_route = ui_command_route(ui_command)
                    if ui_route == "load_obslist":
                        # A tour from an observing list: the PiFinder shows
                        # its objects, as the Obs Lists menu does.
                        open_observing_list(
                            ui_command[1],
                            catalogs,
                            ui_state,
                            menu_manager.message,
                            menu_manager.add_to_stack,
                        )
                    elif ui_route == "push_target":
                        # A GoTo from a planetarium app (pos_server,
                        # indi_device): show the catalog object at the J2000
                        # position.
                        _command, push_ra, push_dec = ui_command
                        push_sequence += 1
                        pushed = goto_target.target_object(
                            catalogs,
                            push_ra,
                            push_dec,
                            push_sequence,
                            lookup=cfg.get_option("goto_name_lookup"),
                        )
                        logger.info("GoTo target: %s", pushed.display_name)
                        shared_state.ui_state().add_recent(pushed)
                        shared_state.ui_state().set_new_pushto(True)
                        menu_manager.jump_to_label("recent")
                    elif ui_route == "align_on_radec":
                        # An Align from an INDI client such as SkySafari
                        # (indi_device).
                        _command, align_ra, align_dec = ui_command
                        if align_on_radec(
                            align_ra, align_dec, command_queues, cfg, shared_state
                        ):
                            menu_manager.message(_("Aligned!"), 1)
                        else:
                            menu_manager.message(_("Alignment failed"), 2)
                    elif ui_route == "dev":
                        forward_dev_command(
                            ui_command, integrator_command_queue, mountcontrol_queue
                        )
                    else:
                        logger.warning("Skipped a ui command: %r", ui_command)
                elif ui_command == "set_brightness":
                    set_brightness(screen_brightness, cfg)
                elif ui_command == "push_object":
                    # Another process put an object on the recent list (the
                    # satellite page of the web interface): show it.
                    menu_manager.jump_to_label("recent")
                elif ui_command in MOUNT_UI_COMMANDS:
                    # Park and unpark from the web page.
                    mountcontrol_queue.put({"type": MOUNT_UI_COMMANDS[ui_command]})
                elif ui_command == "reload_config":
                    cfg.load_config()
                    mountcontrol_queue.put({"type": "reload_config"})
                    # The web page may have changed the active telescope,
                    # and each telescope keeps its own alignment point.
                    shared_state.set_target_pixel(cfg.active_target_pixel())
                elif ui_command == "test_mode":
                    # Toggle test mode (store in both shared_state and config).
                    # The camera process follows shared_state.test_mode()
                    # directly, so this is the single point of control.
                    new_test_mode = not cfg.get_option("test_mode", False)
                    shared_state.set_test_mode(new_test_mode)
                    cfg.set_option("test_mode", new_test_mode)
                    if new_test_mode:
                        apply_test_mode_gps(shared_state, location, console)
                        menu_manager.message(_("Test Mode ON\nfake cam+GPS"), 2)
                    else:
                        menu_manager.message(_("Test Mode\nOFF"), 2)
                elif ui_command == "set_volume":
                    # Master volume changed in the menu: re-push the level
                    # (main owns both cfg and sound_queue). The player plays
                    # VOLUME_SAMPLE at the new level as feedback.
                    if sound_queue is not None:
                        sound_queue.put(SetVolume(cfg.get_option("sound_volume")))
                elif ui_command == "play_shutdown_sound":
                    # Shutdown chokepoint. Best-effort delivery can't promise
                    # the cue beats the GPIO14 power latch, so play SHUTDOWN and
                    # wait its catalog duration + margin *before* the OS
                    # shutdown takes the buzzer process down (ADR 0008 / 0007).
                    # callbacks.shutdown routes here because it does not hold
                    # sound_queue; doing the wait + shutdown here guarantees the
                    # ordering. Shutdown still happens with no buzzer.
                    if sound_queue is not None:
                        sound.request(sound_queue, Earcon.SHUTDOWN)
                        time.sleep(
                            sound.total_duration_ms(Earcon.SHUTDOWN) / 1000.0 + 0.5
                        )
                    utils.get_sys_utils().shutdown()
                elif ui_command == "low_battery_shutdown":
                    # ADR 0021: the battery monitor saw sustained ADC-blind
                    # reads on battery — the cell is below the blind floor and
                    # the unwarned hard power cut is due within the hour. Show
                    # the final warning, then route through the user-shutdown
                    # chokepoint above (next loop pass picks it up) so the
                    # SHUTDOWN earcon wait and GPIO14 latch ordering hold.
                    logger.warning("Low battery: shutting down (ADC blind floor)")
                    console.write("Low battery: shutting down")
                    menu_manager.message(_("Low battery\nShutting down"), 10)
                    if hardware_platform == "Pi":
                        ui_queue.put("play_shutdown_sound")
                    else:
                        # -fh: the request came from battery_fake's scripted
                        # blind tail. Show the UX but never power off the
                        # host — it may be a real Pi (docs screenshots over
                        # SSH) or a dev box with a working sys_utils.
                        logger.warning("Fake hardware platform: skipping OS shutdown")

                # Low-battery warnings (ADR 0021): watch the estimated state
                # of charge fall through the advisory thresholds. Sampled at
                # the battery monitor's own cadence — it can't change faster.
                # Monotonic clock: a backwards GPS/NTP time step must not
                # silence the watcher (same reason PlayEarcon stamps
                # monotonic, see ADR 0008).
                # A satellite download result waits for the end of the
                # message on the screen, then shows on any screen.
                sat_groups.show_next_message(menu_manager)
                if time.monotonic() - last_battery_watch >= BATTERY_POLL_INTERVAL:
                    last_battery_watch = time.monotonic()
                    battery_state = shared_state.battery()
                    if battery_state is not None:
                        warn_pct = low_battery_warner.update(
                            battery_state.state_of_charge_pct,
                            battery_state.on_external_power,
                        )
                        if warn_pct is not None:
                            logger.warning(
                                "Low battery: %d%% runtime remaining", warn_pct
                            )
                            console.write(f"Low battery: {warn_pct}%")
                            # NB: keep "%" at the end of the msgid — babel
                            # parses "% l"-like sequences as python-format
                            # placeholders and then rejects the catalogs.
                            menu_manager.message(
                                _("Low battery\nat {pct}%").format(pct=warn_pct), 3
                            )
                            sound.request(sound_queue, Earcon.LOW_BATTERY)

                # Keyboard
                keycode = None
                hold_ended = False
                try:
                    while True:
                        keycode = keyboard_queue.get(block=False)
                        display_device.show_key(keycode)
                        if keycode == keyboard_base.HOLD_END:
                            hold_ended = True
                except queue.Empty:
                    pass

                # Register activity here will return True if the power
                # state changes.  If so, we DO NOT process this keystroke
                woke_up = False
                if keycode is not None:
                    woke_up = power_manager.register_activity()

                # A release always ends a hold (a held arrow moves the
                # mount), also when it woke the screen or a later key
                # replaced it in the queue.
                if hold_ended and (woke_up or keycode != keyboard_base.HOLD_END):
                    menu_manager.arrow_hold_end()

                if keycode is not None and not woke_up:
                    # Beep on accepted keys, except the wake-up press (handled
                    # above) and POWER_BTN (which opens shutdown — that path has
                    # its own SHUTDOWN cue).
                    # No beep for the hold codes: the press already beeped.
                    if keycode not in (
                        keyboard_base.POWER_BTN,
                        keyboard_base.HOLD_UP,
                        keyboard_base.HOLD_DOWN,
                        keyboard_base.HOLD_LEFT,
                        keyboard_base.HOLD_RIGHT,
                        keyboard_base.HOLD_END,
                    ):
                        sound.request(sound_queue, Earcon.KEYPRESS)
                    # ignore keystroke if we have been asleep
                    if keycode > 99:
                        # Long left is return to top
                        if keycode == keyboard_base.LNG_LEFT:
                            menu_manager.key_long_left()

                        # Long right is return to last observed object
                        if keycode == keyboard_base.LNG_RIGHT:
                            menu_manager.key_long_right()

                        # An arrow held down, and its release
                        if keycode in HOLD_DIRECTIONS:
                            menu_manager.arrow_hold(HOLD_DIRECTIONS[keycode])
                        if keycode == keyboard_base.HOLD_END:
                            menu_manager.arrow_hold_end()

                        # Long square is marking menu
                        if keycode == keyboard_base.LNG_SQUARE:
                            menu_manager.key_long_square()

                        # A long press of a number key: HOLD_<n> while
                        # the key is down (keypad), LNG_<n> from the other
                        # backends.
                        if keycode in LONG_NUMBER_CODES:
                            number, held = LONG_NUMBER_CODES[keycode]
                            menu_manager.key_long_number(number, held=held)

                        # Power button: jump to / confirm shutdown
                        if keycode == keyboard_base.POWER_BTN:
                            menu_manager.key_power()

                        # Special codes....
                        if (
                            keycode == keyboard_base.ALT_PLUS
                            or keycode == keyboard_base.ALT_MINUS
                        ):
                            if keycode == keyboard_base.ALT_PLUS:
                                screen_adjust = int(screen_brightness * 0.2)
                                if screen_adjust < 2:
                                    screen_adjust = 2

                                screen_brightness += screen_adjust
                                if screen_brightness > 255:
                                    screen_brightness = 255
                            else:
                                screen_adjust = int(screen_brightness * 0.1)
                                if screen_adjust < 1:
                                    screen_adjust = 1

                                screen_brightness -= screen_adjust
                                if screen_brightness < 0:
                                    screen_brightness = 0

                            set_brightness(screen_brightness, cfg)
                            cfg.set_option("display_brightness", screen_brightness)
                            console.write("Brightness: " + str(screen_brightness))
                            logger.info("Brightness: %s", screen_brightness)

                        if keycode == keyboard_base.ALT_0:
                            # screenshot
                            menu_manager.screengrab()
                            console.write("Screenshot saved")
                            logger.info("Screenshot saved")

                        if (
                            keycode == keyboard_base.ALT_LEFT
                            or keycode == keyboard_base.ALT_RIGHT
                        ):
                            # Image snapshot (ALT_LEFT) or Debug snapshot (ALT_RIGHT)
                            uid = str(uuid.uuid1()).split("-")[0]

                            # wait two seconds for any vibration from
                            # pressing the button to pass.
                            menu_manager.message("Saving: 2", 1)
                            time.sleep(1)
                            menu_manager.message("Saving: 1", 1)
                            time.sleep(1)
                            menu_manager.message("Saving...", 1)
                            time.sleep(1)
                            debug_image = camera_image.copy()

                            # Always save images for both ALT_LEFT and ALT_RIGHT
                            debug_image.save(f"{utils.debug_dump_dir}/{uid}_raw.png")
                            debug_image = subtract_background(debug_image)
                            debug_image = debug_image.convert("RGB")
                            debug_image = ImageOps.autocontrast(debug_image)
                            debug_image.save(f"{utils.debug_dump_dir}/{uid}_sub.png")

                            if keycode == keyboard_base.ALT_RIGHT:
                                # Additional debug information only for ALT_RIGHT
                                # current screen
                                ss = menu_manager.stack[-1].screen.copy()
                                debug_solution = shared_state.solution()
                                debug_location = shared_state.location()
                                debug_dt = shared_state.datetime()

                                ss.save(f"{utils.debug_dump_dir}/{uid}_screenshot.png")

                                with open(
                                    f"{utils.debug_dump_dir}/{uid}_solution.dbg", "w"
                                ) as f:
                                    f.write(str(debug_solution))

                                with open(
                                    f"{utils.debug_dump_dir}/{uid}_location.dgb", "w"
                                ) as f:
                                    f.write(str(debug_location))

                                if debug_dt is not None:
                                    with open(
                                        f"{utils.debug_dump_dir}/{uid}_datetime.json",
                                        "w",
                                    ) as f:
                                        json.dump(debug_dt.isoformat(), f, indent=4)

                                # Dump shared state
                                # shared_state.serialize(
                                #    f"{utils.debug_dump_dir}/{uid}_sharedstate.pkl"
                                # )

                                # Dump UI State
                                with open(
                                    f"{utils.debug_dump_dir}/{uid}_uistate.pkl", "wb"
                                ) as f:
                                    pickle.dump(ui_state, f)

                                console.write(f"Debug dump: {uid}")
                                logger.info(f"Debug dump: {uid}")
                                menu_manager.message("Debug Info Saved", timeout=1)
                            else:
                                # ALT_LEFT - just image saved
                                console.write(f"Image saved: {uid}")
                                logger.info(f"Image saved: {uid}")
                                menu_manager.message("Image Saved", timeout=1)

                    else:
                        if keycode < 10:
                            menu_manager.key_number(keycode)

                        elif keycode == keyboard_base.PLUS:
                            menu_manager.key_plus()

                        elif keycode == keyboard_base.MINUS:
                            menu_manager.key_minus()

                        elif keycode == keyboard_base.SQUARE:
                            menu_manager.key_square()

                        elif keycode == keyboard_base.LEFT:
                            menu_manager.key_left()

                        elif keycode == keyboard_base.UP:
                            menu_manager.key_up()

                        elif keycode == keyboard_base.DOWN:
                            menu_manager.key_down()

                        elif keycode == keyboard_base.RIGHT:
                            menu_manager.key_right()

                menu_manager.update()
                power_manager.update(
                    keep_awake=must_stay_awake(menu_manager, UIModule.snapshot)
                )
                display_device.tick()

        except KeyboardInterrupt:
            logger.info("KeyboardInterrupt received: shutting down.")
            logger.info("SHUTDOWN")
            display_device.stop_recording()
            try:
                logger.debug("\tClearing console queue...")
                while True:
                    console_queue.get(block=False)
            except queue.Empty:
                pass

            logger.info("\tKeyboard...")
            try:
                while True:
                    keyboard_queue.get(block=False)
            except queue.Empty:
                keyboard_process.join()

            logger.info("\tServer...")
            server_process.join()

            logger.info("\tPos Server...")
            posserver_process.join()

            logger.info("\tMount Control...")
            mountcontrol_queue.put({"type": "exit"})
            mountcontrol_process.join(timeout=5)
            if mountcontrol_process.is_alive():
                mountcontrol_process.terminate()
                mountcontrol_process.join()

            logger.info("\tINDI Device...")
            indidevice_process.terminate()

            logger.info("\tGPS...")
            gps_process.terminate()

            logger.info("\tImaging...")
            image_process.join()

            logger.info("\tIMU...")
            imu_process.join()

            logger.info("\tIntegrator...")
            integrator_process.join()

            logger.info("\tSolver...")
            solver_process.join()

            if sound_process is not None:
                logger.info("\tSound...")
                # SIGTERM -> the player's finally silences/releases the buzzer.
                sound_process.terminate()
                sound_process.join()

            state_reader.close()
            snapshot_block.close()
            log_helper.join()
            exit()


if __name__ == "__main__":
    import sys

    debug_no_file_logs = "--debug-no-file-logs" in sys.argv
    if debug_no_file_logs:
        os.environ["PIFINDER_DEBUG_NO_FILE_LOGS"] = "1"

    print("Bootstrap logging configuration ...")
    logging.basicConfig(format="%(asctime)s BASIC %(name)s: %(levelname)s %(message)s")
    rlogger = logging.getLogger()
    rlogger.setLevel(logging.DEBUG if debug_no_file_logs else logging.INFO)

    if debug_no_file_logs:
        log_helper = MultiprocLogging(utils.active_logconf_path(), console_only=True)
        MultiprocLogging.configurer(log_helper.get_queue())
    else:
        log_path = utils.data_dir / "pifinder.log"
        try:
            log_helper = MultiprocLogging(
                utils.active_logconf_path(),
                log_path,
            )
            MultiprocLogging.configurer(log_helper.get_queue())
        except FileNotFoundError:
            rlogger.warning(
                "Cannot find log configuration file, proceeding with basic configuration."
            )
            rlogger.warning("Logs will not be stored on disk, unless you use --log")
            logging.getLogger("PIL.PngImagePlugin").setLevel(logging.WARNING)
            logging.getLogger("tetra3.Tetra3").setLevel(logging.WARNING)
            logging.getLogger("picamera2.picamera2").setLevel(logging.WARNING)

    rlogger.info("Starting PiFinder ...")
    # The device and the Nix dev shell both run Python from the Nix store.
    if not sys.prefix.startswith("/nix/store/"):
        rlogger.warning(
            "Python does not come from the Nix dev shell. Start PiFinder with "
            "./run-dev.sh (or run-dev.ps1 on Windows)."
        )
    parser = argparse.ArgumentParser(description="eFinder")
    parser.add_argument(
        "-fh",
        "--fakehardware",
        help="Use fake hardware for imu, gps",
        default=False,
        action="store_true",
        required=False,
    )
    parser.add_argument(
        "-fb",
        "--fakebattery",
        help="With --fakehardware, run the fake battery monitor "
        "(rev4 has_bq25895 capability, shows the battery indicator)",
        default=False,
        action="store_true",
        required=False,
    )
    parser.add_argument(
        "-c",
        "--camera",
        help="Specify which camera to use: pi, asi, debug or none",
        default=None,
        required=False,
    )
    parser.add_argument(
        "-g",
        "--gps",
        help="Specify which GPS to use: pi, fake",
        default="pi",
        required=False,
    )
    parser.add_argument(
        "-k",
        "--keyboard",
        help="Specify which keyboard to use: pi, local or server",
        default="pi",
        required=False,
    )
    parser.add_argument(
        "--script",
        help="Specify a testing script to run",
        default=None,
        required=False,
    )

    parser.add_argument(
        "-f",
        "--fps",
        help="Display FPS in title bar",
        default=False,
        action="store_true",
        required=False,
    )

    parser.add_argument(
        "--display",
        help="Display Hardware to use",
        default=None,
        required=False,
    )

    parser.add_argument(
        "-n",
        "--notmp",
        help="Don't use the /dev/shm temporary directory.\
                (usefull if not on pi)",
        default=False,
        action="store_true",
        required=False,
    )
    parser.add_argument(
        "-x", "--verbose", help="Set logging to debug mode", action="store_true"
    )
    parser.add_argument("-l", "--log", help="Log to file", action="store_true")
    parser.add_argument(
        "--sky-sim",
        help="Take plate solves from the sky simulator: a tour or scenario "
        "(.pifinder) file, the name of one in sky_sim/ of the repository or "
        "~/PiFinder_data/sky_sim/, a JSON file of settings, or 'default' "
        "(follows the INDI mount). See docs/source/dev_guide.rst",
        default=None,
    )
    parser.add_argument(
        "--debug-no-file-logs",
        help="Debug: log everything at DEBUG level to console only, bypassing log configuration and file output",
        action="store_true",
    )
    parser.add_argument(
        "--lang",
        help="Force user interface language (iso2 code). Changes configuration",
        type=str,
    )
    parser.add_argument(
        "--profile-startup",
        help="Profile startup performance (catalog/menu loading)",
        default=False,
        action="store_true",
        required=False,
    )
    parser.add_argument(
        "--record",
        help="Record the demo display (--display pg_demo) to this MP4 file",
        default=None,
        required=False,
    )
    parser.add_argument(
        "--record-audio",
        help="With --record, add the default microphone to the recording",
        default=False,
        action="store_true",
        required=False,
    )
    args = parser.parse_args()
    # add the handlers to the logger
    if args.verbose:
        rlogger.setLevel(logging.DEBUG)

    import importlib

    if args.fakehardware:
        hardware_platform = "Fake"
        display_hardware = "pg_128"
        imu = importlib.import_module("PiFinder.imu_fake")
        integrator = importlib.import_module("PiFinder.integrator")
        gps_monitor = importlib.import_module("PiFinder.gps_fake")
        # -fh alone emulates rev3 hardware (no battery indicator, keeps
        # docs screenshots consistent); add -fb to emulate the rev4 BQ25895
        # and run the fake battery monitor. has_buzzer is set for
        # consistency, but the sound process is gated on real hardware
        # (hardware_platform == "Pi") and so stays unspawned here — dev has
        # no PWM/buzzer (handoff watch-out #4).
        from PiFinder.types.hardware import HardwareCapabilities

        capabilities = HardwareCapabilities(
            has_bq25895=args.fakebattery, has_buzzer=True, is_rev4=args.fakebattery
        )
        if args.fakebattery:
            battery = importlib.import_module("PiFinder.battery_fake")
    else:
        hardware_platform = "Pi"
        # Probe the real board; the battery monitor only spawns if a
        from PiFinder import hardware_detect

        capabilities = hardware_detect.detect_capabilities()

        if capabilities.has_bq25895:
            # BQ25895 is actually present (rev4 hardware with a battery).
            battery = importlib.import_module("PiFinder.battery_bq25895")
        display_hardware = "ssd1333" if capabilities.is_rev4 else "ssd1351"
        from rpi_hardware_pwm import HardwarePWM

        cfg = config.Config()
        imu = importlib.import_module("PiFinder.imu_pi")
        integrator = importlib.import_module("PiFinder.integrator")

        # verify and sync GPSD baud rate
        try:
            from PiFinder import sys_utils

            baud_rate = cfg.get_option(
                "gps_baud_rate", 9600
            )  # Default to 9600 if not set
            if sys_utils.check_and_sync_gpsd_config(baud_rate):
                logger.info(f"GPSD configuration updated to {baud_rate} baud")
        except Exception as e:
            logger.warning(f"Could not check/sync GPSD configuration: {e}")

        gps_type = cfg.get_option("gps_type")
        if args.gps == "fake":
            gps_monitor = importlib.import_module("PiFinder.gps_fake")
        elif gps_type == "ublox":
            gps_monitor = importlib.import_module("PiFinder.gps_ubx")
        else:
            gps_monitor = importlib.import_module("PiFinder.gps_gpsd")

    if args.display is not None:
        display_hardware = args.display.lower()

    if args.record and not display_hardware.startswith("pg_demo"):
        parser.error("--record needs --display pg_demo or pg_demo_176")

    camera_type = args.camera.lower() if args.camera is not None else None
    if camera_type is None:
        camera_type = "debug" if args.fakehardware else "pi"

    if camera_type == "pi":
        rlogger.info("using pi camera")
        from PiFinder import camera_pi as camera
    elif camera_type == "debug":
        rlogger.info("using debug camera")
        from PiFinder import camera_debug as camera  # type: ignore[no-redef]
    elif camera_type == "asi":
        rlogger.info("using asi camera")
    else:
        rlogger.warn("not using camera")
        from PiFinder import camera_none as camera  # type: ignore[no-redef]

    # When using Pygame display, use built-in event polling (no keyboard subprocess needed)
    if display_hardware in ["pg_128", "pg_320"]:
        from PiFinder import keyboard_none as keyboard

        rlogger.info("using pygame built-in keyboard (no subprocess)")
    elif args.keyboard.lower() == "pi":
        from PiFinder import keyboard_pi as keyboard  # type: ignore[no-redef]

        rlogger.info("using pi keyboard hat")
    elif args.keyboard.lower() == "local":
        if display_hardware.startswith("pg_"):
            from PiFinder import keyboard_none as keyboard

            rlogger.info("using pygame keyboard (main loop captures keys)")
        else:
            from PiFinder import keyboard_local as keyboard  # type: ignore[no-redef]

            rlogger.info("using local keyboard")
    elif args.keyboard.lower() == "none":
        from PiFinder import keyboard_none as keyboard

        rlogger.warning("using no keyboard")

    if args.lang:
        if args.lang.lower() not in ["en", "de", "fr", "es", "zh"]:
            raise Exception(f"Unknown language '{args.lang}' passed via command line.")
        else:
            config.Config().set_option("language", args.lang)

    try:
        main(
            log_helper,
            args.script,
            args.fps,
            args.verbose,
            args.profile_startup,
            args.record,
            args.record_audio,
            args.sky_sim,
        )
    except Exception:
        rlogger.exception("Exception in main(). Aborting program.")
        # Logging is multiprocess (QueueHandler -> listener); os._exit() below
        # can kill this process before the queued traceback is ever written to
        # the log file. Write it straight to stderr (captured by the journal)
        # and flush every handler so the cause is never lost on a hard abort.
        traceback.print_exc()
        sys.stderr.flush()
        logging.shutdown()
        os._exit(1)
