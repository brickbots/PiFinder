"""The hardware of the main process: the platform, the display and the
modules of the child processes, from the command-line options.

The hardware modules (camera_pi, keyboard_pi, imu_pi, hardware_detect,
rpi_hardware_pwm) load only when they are selected, so a development
computer can run PiFinder without them.
"""

import importlib
import logging
from dataclasses import dataclass
from types import ModuleType
from typing import Any, Callable, Optional

from PiFinder import config
from PiFinder.types.hardware import HardwareCapabilities

logger = logging.getLogger("main")
rlogger = logging.getLogger()


class HardwareSelectionError(Exception):
    """A command-line option does not fit the selected hardware."""


@dataclass
class HardwareProfile:
    """The selected hardware.

    `platform` is "Pi" or "Fake". `camera` is None for "--camera asi",
    which loads no camera module. `keyboard` is None for a keyboard name
    that has no module. `battery` is None when no battery monitor runs.
    `keypad_pwm_class` is HardwarePWM on a Pi, and None on fake hardware.
    """

    platform: str
    display_hardware: str
    capabilities: HardwareCapabilities
    imu: ModuleType
    integrator: ModuleType
    gps_monitor: ModuleType
    camera: Optional[ModuleType]
    keyboard: Optional[ModuleType]
    battery: Optional[ModuleType] = None
    keypad_pwm_class: Optional[Callable[..., Any]] = None


def select_hardware(
    args: Any,
    cfg: Any = None,
    import_module: Callable[[str], Any] = importlib.import_module,
) -> HardwareProfile:
    """Select the hardware from the parsed command-line options `args`.

    On a Pi this probes the board, and syncs the GPSD baud rate with the
    config. `cfg` is the config to read; with None, a Pi loads the config
    and fake hardware reads none. Raises HardwareSelectionError when
    --record has no demo display.
    """
    battery: Optional[ModuleType] = None
    keypad_pwm_class: Optional[Callable[..., Any]] = None
    if args.fakehardware:
        platform = "Fake"
        display_hardware = "pg_128"
        imu = import_module("PiFinder.imu_fake")
        integrator = import_module("PiFinder.integrator")
        gps_monitor = import_module("PiFinder.gps_fake")
        # -fh alone emulates rev3 hardware (no battery indicator, keeps
        # docs screenshots consistent); add -fb to emulate the rev4 BQ25895
        # and run the fake battery monitor. has_buzzer is set for
        # consistency, but the sound process runs only on real hardware
        # (platform "Pi"), so dev has no PWM/buzzer.
        capabilities = HardwareCapabilities(
            has_bq25895=args.fakebattery,
            has_buzzer=True,
            is_rev4=args.fakebattery,
        )
        if args.fakebattery:
            battery = import_module("PiFinder.battery_fake")
    else:
        platform = "Pi"
        # Probe the real board. The battery monitor runs only if a BQ25895
        # answers.
        hardware_detect = import_module("PiFinder.hardware_detect")
        capabilities = hardware_detect.detect_capabilities()

        if capabilities.has_bq25895:
            # BQ25895 is actually present (rev4 hardware with a battery).
            battery = import_module("PiFinder.battery_bq25895")
        display_hardware = "ssd1333" if capabilities.is_rev4 else "ssd1351"
        keypad_pwm_class = import_module("rpi_hardware_pwm").HardwarePWM

        if cfg is None:
            cfg = config.Config()
        imu = import_module("PiFinder.imu_pi")
        integrator = import_module("PiFinder.integrator")

        # verify and sync GPSD baud rate
        try:
            sys_utils = import_module("PiFinder.sys_utils")

            baud_rate = cfg.get_option(
                "gps_baud_rate", 9600
            )  # Default to 9600 if not set
            if sys_utils.check_and_sync_gpsd_config(baud_rate):
                logger.info(f"GPSD configuration updated to {baud_rate} baud")
        except Exception as e:
            logger.warning(f"Could not check/sync GPSD configuration: {e}")

        gps_type = cfg.get_option("gps_type")
        if args.gps == "fake":
            gps_monitor = import_module("PiFinder.gps_fake")
        elif gps_type == "ublox":
            gps_monitor = import_module("PiFinder.gps_ubx")
        else:
            gps_monitor = import_module("PiFinder.gps_gpsd")

    if args.display is not None:
        display_hardware = args.display.lower()

    if args.record and not display_hardware.startswith("pg_demo"):
        raise HardwareSelectionError("--record needs --display pg_demo or pg_demo_176")

    camera_type = args.camera.lower() if args.camera is not None else None
    if camera_type is None:
        camera_type = "debug" if args.fakehardware else "pi"

    camera: Optional[ModuleType] = None
    if camera_type == "pi":
        rlogger.info("using pi camera")
        camera = import_module("PiFinder.camera_pi")
    elif camera_type == "debug":
        rlogger.info("using debug camera")
        camera = import_module("PiFinder.camera_debug")
    elif camera_type == "asi":
        rlogger.info("using asi camera")
    else:
        rlogger.warning("not using camera")
        camera = import_module("PiFinder.camera_none")

    keyboard: Optional[ModuleType] = None
    if args.keyboard.lower() == "pi":
        keyboard = import_module("PiFinder.keyboard_pi")

        rlogger.info("using pi keyboard hat")
    elif args.keyboard.lower() == "local":
        if display_hardware.startswith("pg_"):
            keyboard = import_module("PiFinder.keyboard_none")

            rlogger.info("using pygame keyboard (main loop captures keys)")
        else:
            keyboard = import_module("PiFinder.keyboard_local")

            rlogger.info("using local keyboard")
    elif args.keyboard.lower() == "none":
        keyboard = import_module("PiFinder.keyboard_none")

        rlogger.warning("using no keyboard")

    return HardwareProfile(
        platform=platform,
        display_hardware=display_hardware,
        capabilities=capabilities,
        imu=imu,
        integrator=integrator,
        gps_monitor=gps_monitor,
        camera=camera,
        keyboard=keyboard,
        battery=battery,
        keypad_pwm_class=keypad_pwm_class,
    )
