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
import queue
import sys
import logging
import traceback
import argparse
from pathlib import Path

import PiFinder.i18n  # noqa: F401
from PiFinder import config
from PiFinder import utils
from PiFinder.mount_client import network as mount_network
from PiFinder import lazy_import
from PiFinder.compile_translations import compile_translations

from PiFinder.multiproclogging import MultiprocLogging
from PiFinder.catalogs import CatalogBuilder, CatalogFilter, Catalogs
from PiFinder.object_images.gaia_chart import get_gaia_chart_generator
from PiFinder.satellite_catalog import SatelliteCatalog
from PiFinder.state_snapshot import SnapshotBlock, StateReader, attach_writer

from PiFinder.app.app import App
from PiFinder.app.backlight import Backlight
from PiFinder.app.handlers.gps import apply_test_mode_gps
from PiFinder.app.handlers.pygame_input import PygameInput
from PiFinder.app.hardware import (
    CAMERA_CHOICES,
    KEYBOARD_CHOICES,
    HardwareProfile,
    HardwareSelectionError,
    select_hardware,
)
from PiFinder.app.power import PowerManager
from PiFinder.app.processes import Lazy, Supervisor, build_process_specs
from PiFinder.app.queues import Queues
from PiFinder.app.startup import (
    UI_PRELOAD_MODULES,
    UI_SWITCH_INTERVAL,
    StateManager,
    setup_dirs,
    show_rollback_notice,
    start_profiling,
    stop_profiling,
)
from PiFinder.solve_geometry import max_solve_frame_size
from PiFinder.ui import sat_groups
from PiFinder.ui.console import UIConsole
from PiFinder.ui.base import CurrentSnapshot, UIModule
from PiFinder.ui.menu_manager import MenuManager

from PiFinder.displays import get_display


logger = logging.getLogger("main")


def main(
    log_helper: MultiprocLogging,
    profile: HardwareProfile,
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
    # The log sink reads only the log queues that exist when it starts.
    queues = Queues.create(log_helper)

    # Refuse to start if another instance is already running. A second copy
    # would otherwise boot and let its subsystems (web/pos-server ports, cedar
    # shmem, hardware devices) silently collide with the live one.
    if not utils.acquire_single_instance_lock():
        return

    # The log sink opens PiFinder_data/pifinder.log at its start, so the data
    # folders come first. Then the log sink starts, before the other
    # processes.
    setup_dirs()
    log_helper.start()

    backlight = Backlight(
        get_display(profile.display_hardware),
        profile.keypad_pwm_class,
    )
    display_device = backlight.display_device

    os_detail, platform, arch = utils.get_os_info()
    logger.info("PiFinder running on %s, %s, %s", os_detail, platform, arch)

    # init UI Modes
    command_queues = queues.command_queues()
    cfg = config.Config()
    # Before the camera and integrator processes read the config.
    cfg.save_board_screen_direction(profile.capabilities.is_rev4)

    # Advanced > Mount Network: the firewall follows the marker file.
    mount_network.set_mount_network(cfg.get_option("mount_network"))

    # init screen
    backlight.level = cfg.get_option("display_brightness")
    backlight.apply(cfg)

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
    compile_translations()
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
        shared_state.set_hardware(profile.capabilities)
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
        show_rollback_notice(console, utils.data_dir / "upgrade_failed.json")

        # Start the child processes. The shared camera images are made just
        # before the camera process starts.
        shared_image = Lazy(
            lambda: manager.NewImage("RGB", (512, 512))  # type: ignore[attr-defined]
        )
        # Sized for the largest sensor. The camera puts its solve frame into
        # the top-left corner.
        shared_solve_image = Lazy(
            lambda: manager.NewImage("L", max_solve_frame_size())  # type: ignore[attr-defined]
        )
        supervisor = Supervisor(
            build_process_specs(
                profile,
                queues,
                shared_state,
                shared_image,
                shared_solve_image,
                console,
                cfg,
                display_device.resolution,
                script_name=script_name,
                verbose=verbose,
                sky_sim=sky_sim,
            )
        )
        # A fault from here on stops the started child processes, so they
        # do not run on after the main process ends.
        with supervisor.terminate_on_error():
            supervisor.start_all(console)
            camera_image = shared_image()

            # Initialize Catalogs
            console.write("   Catalogs")
            logger.info("   Catalogs")
            console.update()

            # --profile-startup: profile the catalog and menu loading.
            profiling = start_profiling() if profile_startup else None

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

            # Load the Gaia catalog in the background, so the first chart
            # does not wait for it. The generator only reads the location and
            # the SQM, so it gets the snapshot of the current frame.
            console.write("   Gaia Charts")
            console.update()
            logger.info("   Initializing Gaia chart generator...")
            get_gaia_chart_generator(cfg, CurrentSnapshot()).ensure_catalog_loading()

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
            power_manager = PowerManager(
                cfg, shared_state, backlight, lambda: UIModule.snapshot.imu()
            )

            # Start main event loop
            console.write("   Event Loop")
            logger.info("   Event Loop")
            console.update()

            # Everything is constructed and the display is live: declare readiness
            # to systemd. This is the health signal the boot watchdog keys off —
            # a build that dies before this line never reports READY and fails its
            # trial. No-op outside systemd (development runs).
            utils.sd_notify("READY=1")

            # The chip has no power after a boot.
            if cfg.get_option("bluetooth") == "On":
                utils.get_sys_utils().set_bluetooth_power(True)

            # Load the UI modules in the background. All child processes are
            # forked now, so a background import cannot deadlock a child. A start
            # before READY slows the catalog load, because both need the GIL.
            MultiprocLogging.start_config_reloader()
            lazy_import.preload(UI_PRELOAD_MODULES)

            if profiling is not None:
                stop_profiling(*profiling)

            # A pygame window gives its keys to the main loop, see
            # docs/adr/0004-pygame-keyboard-in-main-loop.md.
            pygame_input = PygameInput.for_display(
                profile.display_hardware, queues.keyboard, display_device
            )

            # Start the recording only now: a child process forked after this
            # keeps the ffmpeg pipe open, and the video file does not end.
            if record_path:
                display_device.start_recording(Path(record_path), record_audio)

            app = App(
                platform=profile.platform,
                queues=queues,
                shared_state=shared_state,
                ui_state=ui_state,
                state_reader=state_reader,
                console=console,
                cfg=cfg,
                catalogs=catalogs,
                menu_manager=menu_manager,
                power_manager=power_manager,
                backlight=backlight,
                camera_image=camera_image,
                location=location,
                pygame_input=pygame_input,
            )

            # Start of main except handler / loop
            try:
                app.run()

            except KeyboardInterrupt:
                logger.info("KeyboardInterrupt received: shutting down.")
                logger.info("SHUTDOWN")
                display_device.stop_recording()
                try:
                    logger.debug("\tClearing console queue...")
                    while True:
                        queues.console.get(block=False)
                except queue.Empty:
                    pass

                supervisor.stop_all()

                state_reader.close()
                snapshot_block.close()
                log_helper.join()
                exit()


def make_log_helper(console_only: bool) -> MultiprocLogging:
    """The log helper, with the active log configuration applied to this
    process. With `console_only` the log goes to the console, else to
    PiFinder_data/pifinder.log. Each process reads the log configuration,
    so without it PiFinder stops here with a message."""
    logconf = utils.effective_logconf_path()
    try:
        if console_only:
            log_helper = MultiprocLogging(logconf, console_only=True)
        else:
            log_helper = MultiprocLogging(logconf, utils.data_dir / "pifinder.log")
        MultiprocLogging.configurer(log_helper.get_queue(), watch=False)
    except FileNotFoundError as e:
        raise SystemExit(f"Cannot read the log configuration {logconf}: {e}")
    return log_helper


def build_parser() -> argparse.ArgumentParser:
    """The command-line options of PiFinder.main."""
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
        help="Specify which camera to use: pi, debug or none. "
        "The default is pi, and debug with --fakehardware",
        type=str.lower,
        choices=CAMERA_CHOICES,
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
        help="Specify which keyboard to use: pi, local or none. With none "
        "the keys come from the remote page of the web server only",
        type=str.lower,
        choices=KEYBOARD_CHOICES,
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
        "-x", "--verbose", help="Set logging to debug mode", action="store_true"
    )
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
        help="Profile the catalog and menu loading of the startup. The "
        "results go to PiFinder_data/startup_profile.prof and .txt",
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
    return parser


if __name__ == "__main__":
    debug_no_file_logs = "--debug-no-file-logs" in sys.argv
    if debug_no_file_logs:
        os.environ["PIFINDER_DEBUG_NO_FILE_LOGS"] = "1"

    print("Bootstrap logging configuration ...")
    logging.basicConfig(format="%(asctime)s BASIC %(name)s: %(levelname)s %(message)s")
    rlogger = logging.getLogger()
    rlogger.setLevel(logging.DEBUG if debug_no_file_logs else logging.INFO)

    log_helper = make_log_helper(debug_no_file_logs)

    rlogger.info("Starting PiFinder ...")
    # The device and the Nix dev shell both run Python from the Nix store.
    if not sys.prefix.startswith("/nix/store/"):
        rlogger.warning(
            "Python does not come from the Nix dev shell. Start PiFinder with "
            "./run-dev.sh (or run-dev.ps1 on Windows)."
        )
    parser = build_parser()
    args = parser.parse_args()
    # add the handlers to the logger
    if args.verbose:
        rlogger.setLevel(logging.DEBUG)

    try:
        profile = select_hardware(args)
    except HardwareSelectionError as e:
        parser.error(str(e))

    if args.lang:
        if args.lang.lower() not in ["en", "de", "fr", "es", "zh"]:
            raise Exception(f"Unknown language '{args.lang}' passed via command line.")
        else:
            config.Config().set_option("language", args.lang)

    try:
        main(
            log_helper,
            profile,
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
        # main() stopped the child processes that it started. The log sink
        # writes the queued records, the traceback too, and ends.
        log_helper.stop()
        logging.shutdown()
        os._exit(1)
