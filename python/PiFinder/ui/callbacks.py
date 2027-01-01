#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
This module holds some callbacks
used by the menu system

Each one takes the current ui module as an argument

"""

import logging
import gettext
import time

import pytz

from typing import Any, Callable, TYPE_CHECKING
from PiFinder.mount_client import indi_drivers, track_rates
from PiFinder import utils, calc_utils
from PiFinder.mount_client import network as mount_network
from PiFinder.mount_client.settings import (
    OPTIONS,
    TYPE_ANSWERED_OPTION,
    MountSettings,
    altitude_limits_fault,
)
from PiFinder import stop_request, timez
from PiFinder.location_log import log_position
from PiFinder.locations import Location as SavedLocation
from PiFinder.optics import resolve_camera_profile, resolve_lens
from PiFinder.state import Location
from PiFinder.ui.base import CurrentSnapshot, UIModule
from PiFinder.ui.mount_page import (
    ask_mount_type,
    step_command,
    step_reset_message,
)
from PiFinder.ui.software import UIReleaseNotes
from PiFinder.ui.textentry import UITextEntry
from PiFinder.catalogs import CatalogFilter
from PiFinder.telemetry_remote import server_address
from PiFinder.types.positioning import SelectSolver
from PiFinder.composite_object import CompositeObject, MagnitudeObject, SizeObject

if TYPE_CHECKING:

    def _(a) -> Any:
        return a


sys_utils = utils.get_sys_utils()


logger = logging.getLogger("UI.Callbacks")


def go_back(ui_module: UIModule) -> None:
    """
    Just removes the current ui module fom the stack
    """
    ui_module.remove_from_stack()
    return


def show_advanced_message(ui_module: UIModule) -> None:
    """
    Show popup message when entering Advanced settings menu
    """
    ui_module.message(_("Options for\nDIY PiFinders"), 2)
    return


def set_obj_chart_mark_fallback(ui_module: UIModule) -> None:
    """Select the 'fallback' obj-chart mark source (entering its shape picker)."""
    ui_module.config_object.set_option("obj_chart_mark_source", "fallback")


def set_obj_chart_mark_custom(ui_module: UIModule) -> None:
    """Select the 'custom' obj-chart mark source (entering its shape picker)."""
    ui_module.config_object.set_option("obj_chart_mark_source", "custom")


def apply_bluetooth_power(ui_module: UIModule) -> None:
    """Turn the Bluetooth radio on or off after a change of the setting."""
    sys_utils.set_bluetooth_power(
        ui_module.config_object.get_option("bluetooth") == "On"
    )


def reset_filters(ui_module: UIModule) -> None:
    """
    Reset all filters to default
    """
    ui_module.config_object.reset_filters()

    new_filter = CatalogFilter(shared_state=CurrentSnapshot())
    new_filter.load_from_config(ui_module.config_object)

    ui_module.catalogs.set_catalog_filter(new_filter)
    ui_module.catalogs.filter_catalogs()
    ui_module.message(_("Filters Reset"))
    ui_module.remove_from_stack()
    return


def activate_debug(ui_module: UIModule) -> None:
    """
    Toggles test mode (fake camera image + fake GPS).
    Main flips shared_state/config; the camera process follows
    shared_state.test_mode() on its own.
    """
    ui_module.command_queues["ui_queue"].put("test_mode")


def test_mode_on(ui_module: UIModule) -> bool:
    """The checkbox of the Test Mode menu line."""
    return bool(ui_module.config_object.get_option("test_mode", False))


def set_exposure(ui_module: UIModule) -> None:
    """
    Sets exposure to current value in config option
    Can be either a numeric value (microseconds) or "auto" for auto-exposure
    """
    new_exposure = ui_module.config_object.get_option("camera_exp")
    if new_exposure == "auto":
        logger.info("Set exposure to auto mode")
    else:
        logger.info("Set exposure %f", new_exposure)
    ui_module.command_queues["camera"].put(f"set_exp:{new_exposure}")


def apply_brightness(ui_module: UIModule) -> None:
    """Re-apply display + keypad brightness from current config."""
    ui_module.command_queues["ui_queue"].put("set_brightness")


def apply_show_fps(ui_module: UIModule) -> None:
    """Show or hide the frame rate in the title bar, from current config."""
    show_fps = ui_module.config_object.get_option("show_fps", False)
    UIModule.frame_rate.visible = show_fps
    ui_module.ui_state.set_show_fps(show_fps)


def apply_solver_full_frame(ui_module: UIModule) -> None:
    """Tell the camera to solve on the whole sensor or on the square crop.

    The camera process reads the option once at start, so the change goes to
    it as a command. It takes effect from the next frame.
    """
    full_frame = ui_module.config_object.get_option("solver_full_frame", True)
    ui_module.command_queues["camera"].put(
        "solver_full_frame:" + ("on" if full_frame else "off")
    )


def apply_solver_choice(ui_module: UIModule) -> None:
    """Tell the solver process which plate solver to use from the next frame."""
    ui_module.command_queues["align_command"].put(
        SelectSolver(ui_module.config_object.get_option("solver_choice"))
    )


def apply_sound_volume(ui_module: UIModule) -> None:
    """Re-push master volume from current config to the buzzer."""
    ui_module.command_queues["ui_queue"].put("set_volume")


def apply_target_pixel(ui_module: UIModule) -> None:
    """Hand the solver the active telescope's alignment point.

    The alignment point belongs to the telescope, so selecting a different
    one must move the point the solver reports ``pointing.aligned`` at.
    Takes effect on the next solve.
    """
    ui_module.shared_state.set_target_pixel(
        ui_module.config_object.active_target_pixel()
    )


def capture_exposure_sweep(ui_module: UIModule) -> None:
    """
    Captures 100 images at different exposures for PID testing/calibration.

    Uses logarithmic spacing from 25ms to 1s for fine-grained analysis.
    Images saved to: ~/PiFinder_data/captures/sweep_YYYYMMDD_HHMMSS/
    Takes approximately 20 seconds to complete.

    Shows real-time progress UI that monitors camera progress messages.
    """
    logger.info("Starting exposure sweep capture")

    # Import the sweep UI module
    from PiFinder.ui.sqm_sweep import UISQMSweep

    # Push the sweep progress UI onto the stack
    # It will handle starting the sweep and showing progress
    sweep_item = {
        "class": UISQMSweep,
        "label": "sqm_sweep_progress",
    }
    ui_module.add_to_stack(sweep_item)


def get_camera_exposure_display(ui_module: UIModule) -> str:
    """
    Returns formatted current camera exposure for display.
    Used to show current value when in auto-exposure mode.
    """
    config_exp = ui_module.config_object.get_option("camera_exp")

    # For auto mode, get actual exposure from metadata
    if config_exp == "auto":
        try:
            metadata = ui_module.snapshot.last_image_metadata()
            if metadata and "exposure_time" in metadata:
                actual_exp = metadata["exposure_time"]
                exp_sec = actual_exp / 1_000_000
                if exp_sec < 0.1:
                    return f" ({int(exp_sec * 1000)}ms)"
                else:
                    return f" ({exp_sec:g}s)"
        except Exception:
            pass
        return ""

    # Format numeric exposure nicely for manual mode
    if isinstance(config_exp, (int, float)):
        exp_sec = config_exp / 1_000_000
        if exp_sec < 0.1:
            return f" ({int(exp_sec * 1000)}ms)"
        else:
            return f" ({exp_sec:g}s)"

    return ""


def shutdown(ui_module: UIModule) -> None:
    """
    Shuts down the Pi.

    Routes through the main loop (``play_shutdown_sound``) instead of calling
    ``sys_utils.shutdown()`` here. This callback runs in the main process but
    does not hold ``sound_queue``; the SHUTDOWN earcon must play and its
    bounded wait elapse *before* the OS cuts power (the GPIO14 latch). The
    main-loop handler plays the cue, waits, then triggers the shutdown — with
    or without a buzzer. See ADR 0008 and the Sound handoff §6.
    """
    stop_request.note("shutdown confirmed in the menu")
    ui_module.message(_("Shutting Down"), 10)
    ui_module.command_queues["ui_queue"].put("play_shutdown_sound")


def mount_settings_changed(ui_module: UIModule) -> None:
    """The mount process applies the new mount settings at once."""
    mount_queue = ui_module.command_queues.get("mountcontrol")
    if mount_queue is not None:
        mount_queue.put({"type": "reload_config"})


def mount_selected(ui_module: UIModule) -> None:
    """The Mount Type belongs to the mount, so the user must tell it for each
    mount that they select. The mount process does not connect before that. A Nexus
    DSC has only one link to the PiFinder, its own WiFi."""
    cfg = ui_module.config_object
    cfg.set_option(TYPE_ANSWERED_OPTION, False)
    if cfg.get_option(OPTIONS["model"]) == indi_drivers.NEXUS:
        cfg.set_option(OPTIONS["connection"], "wifi")
        cfg.set_option(OPTIONS["address"], indi_drivers.NEXUS_ADDRESS)
    mount_settings_changed(ui_module)
    ui_module.jump_to_label("mount_type")


def mount_type_selected(ui_module: UIModule) -> None:
    """The user told how the mount stands: Push-To and the mount use it."""
    ui_module.config_object.set_option(TYPE_ANSWERED_OPTION, True)
    mount_settings_changed(ui_module)


def mount_type_missing(ui_module: UIModule) -> bool:
    """True when the Mount Type has no answer for the selected mount."""
    return MountSettings.from_config(ui_module.config_object).type_missing


def mount_control_is_off(ui_module: UIModule) -> str:
    """Why a mount setting has no effect with Mount Control off, or ""."""
    if ui_module.config_object.get_option(OPTIONS["enabled"]):
        return ""
    # TRANSLATORS: "Mount Control" is a menu item. At most 15 characters on
    # each line (128 px).
    return _("Turn on\nMount Control\nfirst")


def mount_turned_on(ui_module: UIModule) -> None:
    """Mount control on or off, with the Mount Type question when needed."""
    mount_settings_changed(ui_module)
    ask_mount_type(ui_module)


def mount_altitude_fault(ui_module: UIModule, option: str, value: int) -> str:
    """Why the mount cannot use the new altitude limit, or ""."""
    settings = MountSettings.from_config(ui_module.config_object)
    if option == OPTIONS["min_alt"]:
        return altitude_limits_fault(value, settings.max_alt)
    return altitude_limits_fault(settings.min_alt, value)


def mount_sync_not_used(ui_module: UIModule) -> str:
    """Why the Mount sync setting has no effect now, or ""."""
    if reason := mount_control_is_off(ui_module):
        return reason
    if MountSettings.from_config(ui_module.config_object).sync_used:
        return ""
    return _("Not used with\npoint model")


def mount_track_rate_changed(ui_module: UIModule) -> None:
    """A fixed track rate applies at once. Auto tracks at the sidereal rate
    until the next goto selects the rate of its object."""
    rate = ui_module.config_object.get_option(track_rates.OPTION, track_rates.AUTO)
    if rate not in track_rates.TRACK_RATES:
        rate = track_rates.SIDEREAL
    mount_queue = ui_module.command_queues.get("mountcontrol")
    if mount_queue is not None:
        mount_queue.put({"type": "set_track_rate", "rate": rate})


def mount_network_changed(ui_module: UIModule) -> None:
    """Advanced > Mount Network: the firewall follows the marker file."""
    mount_network.set_mount_network(
        bool(ui_module.config_object.get_option("mount_network"))
    )


def mount_reconnect(ui_module: UIModule) -> None:
    """Connect the mount again, for a mount that shows as connected but
    does not answer. A parked mount stays parked."""
    if ask_mount_type(ui_module):
        return
    mount_queue = ui_module.command_queues.get("mountcontrol")
    if mount_queue is not None:
        mount_queue.put({"type": "init"})
    ui_module.message(_("Reconnecting"), 1)


def mount_reset_step(ui_module: UIModule) -> None:
    """Set the manual move step of the mount to 20 % of the true field of
    view of the eyepiece, as the mount page does when it opens."""
    mount_queue = ui_module.command_queues.get("mountcontrol")
    command = step_command(ui_module.config_object.equipment.calc_tfov())
    if mount_queue is not None and command is not None:
        mount_queue.put(command)
    ui_module.message(step_reset_message(), 1.5)


def restart_pifinder(ui_module: UIModule) -> None:
    """
    Uses systemctl to restart the PiFinder
    service
    """
    ui_module.message(_("Restarting..."), 2)
    sys_utils.restart_pifinder()


def restart_system(ui_module: UIModule) -> None:
    """
    Restarts the system
    """
    stop_request.note("restart from the menu, a camera or a WiFi change")
    ui_module.message(_("Restarting..."), 2)
    sys_utils.restart_system()


def _switch_cam(ui_module: UIModule, switch: Callable[[], bool]) -> None:
    """
    Runs a camera switch and restarts the system. When the switch fails,
    shows a message and does not restart: a restart boots the same camera.
    """
    ui_module.message(_("Switching cam"), 2)
    if not switch():
        ui_module.message(_("Cam switch\nfailed"), 5)
        return
    restart_system(ui_module)


def switch_cam_imx477(ui_module: UIModule) -> None:
    _switch_cam(ui_module, sys_utils.switch_cam_imx477)


def switch_cam_imx296(ui_module: UIModule) -> None:
    _switch_cam(ui_module, sys_utils.switch_cam_imx296)


def switch_cam_imx462(ui_module: UIModule) -> None:
    _switch_cam(ui_module, sys_utils.switch_cam_imx462)


def get_camera_lens(ui_module: UIModule) -> list[str]:
    """Lens the device is currently working from.

    Not simply the config value: an install that predates the setting has none
    stored, and which lens that means depends on the detected sensor. Resolve
    it the same way the solver does -- both halves through the tolerant
    resolvers -- so the menu shows what is actually in force rather than an
    arbitrary first entry, and so an unrecognised sensor leaves the lens menu
    openable instead of raising while it is built.

    Both halves come from ``shared_state``: it holds the lens that the solver
    uses now. ``text_menu`` writes the highlighted entry on select, so a wrong
    entry here would state a lens that is not fitted, tighten the FOV gate
    around it, and stop solving for good (self-heal only ever writes into an
    absence, so it cannot undo that). ``shared_state`` is
    seeded from config when it is built and republished by both the menu's own
    ``set_camera_lens`` and self-heal, so it is never behind.
    """
    profile = resolve_camera_profile(ui_module.snapshot.camera_type())
    return [resolve_lens(profile, ui_module.snapshot.camera_lens()).key]


def set_camera_lens(ui_module: UIModule) -> None:
    """Publish a lens change, then restart so the solver rebuilds its state.

    The live values do follow the lens on the next frame -- the solver
    re-resolves the optical train per frame, so the FOV gate, radiometric
    field width and frustum shading all update without a restart. Tetra3's
    pattern cache does not. ``Tetra3._pattern_cache`` is keyed on the pattern
    hash alone, but the value it stores was already pruned against whichever
    FOV gate was in force when it was computed, and nothing invalidates it --
    it is built once per ``Tetra3`` and only ever turns over by LRU eviction.
    A lens change therefore leaves entries pruned for the *old* window in
    place, and those can withhold the very patterns the new window needs, so
    the change looks like it did not take until something restarts the solver.

    Restarting is the honest fix at this layer. The cache is tetra3's and the
    bug is upstream, but this is a once-per-device setting whose immediate
    neighbours in the menu (PiFinder Type, Camera Type) already restart, so
    the cost is one the user is not going to notice for a change they make
    about this often.

    The config is already persisted by the time this runs -- ``text_menu``
    calls ``set_option`` before any ``post_callback`` -- so the restart cannot
    lose the setting. The shared-state publish is kept ahead of it so the
    change still lands when the restart is a no-op, as it is under
    ``sys_utils_fake`` on a development machine.

    If the lens named here is not the one fitted, solving stops outright --
    deliberately, see docs/adr/0027.
    """
    lens_key = ui_module.config_object.get_option("camera_lens")
    ui_module.shared_state.set_camera_lens(lens_key)
    logger.info("Camera lens set to %s; restarting to rebuild solver state", lens_key)
    restart_pifinder(ui_module)


def get_camera_type(ui_module: UIModule) -> list[str]:
    return sys_utils.get_camera_type()


def switch_language(ui_module: UIModule) -> None:
    iso2_code = ui_module.config_object.get_option("language")
    msg = str(f"Language: {iso2_code}")
    ui_module.message(_(msg))
    lang = gettext.translation(
        "messages", "locale", languages=[iso2_code], fallback=(iso2_code == "en")
    )
    lang.install()
    logger.info("Switch Language: %s", iso2_code)
    if iso2_code == "zh":
        # The fonts load once at start. Chinese needs the CJK font, so restart.
        # The CJK font also has Latin glyphs, so a switch away from Chinese
        # shows correct text without a restart.
        restart_pifinder(ui_module)


def go_wifi_ap(ui_module: UIModule) -> None:
    ui_module.message(_("WiFi to AP"), 2)
    sys_utils.go_wifi_ap()
    restart_system(ui_module)


def go_wifi_cli(ui_module: UIModule) -> None:
    ui_module.message(_("WiFi to Client"), 2)
    sys_utils.go_wifi_cli()
    restart_system(ui_module)


def backup_to_share(ui_module: UIModule) -> None:
    """Writes the backup zip to PiFinder_data. The user copies it from the
    Samba share. The zip has no WiFi passwords, and the message says so."""
    ui_module.message(_("Backup..."), 1)
    try:
        sys_utils.backup_userdata()
    except OSError as e:
        logger.warning("Could not write the backup: %s", e)
        ui_module.message(_("Backup\nfailed"), 3)
        return
    ui_module.message(_("In PiFinder_data\nno WiFi pwds"), 4)


def get_debug_logging(ui_module: UIModule) -> list[str]:
    return ["on" if utils.debug_logging_on() else "off"]


def debug_logging_on(ui_module: UIModule) -> None:
    """Debug logging for all processes until the next boot."""
    try:
        utils.set_debug_logging(True)
    except OSError as e:
        logger.warning("Could not enable debug logging: %s", e)
        ui_module.message(_("Debug log\nfailed"), 2)
        return
    # WARNING, so that the default log shows when debug was on.
    logger.warning("Debug logging on")
    ui_module.message(_("Debug log on\nuntil reboot"), 2)
    ui_module.remove_from_stack()


def debug_logging_off(ui_module: UIModule) -> None:
    try:
        utils.set_debug_logging(False)
    except OSError as e:
        logger.warning("Could not disable debug logging: %s", e)
        ui_module.message(_("Debug log\nfailed"), 2)
        return
    logger.warning("Debug logging off")
    ui_module.message(_("Debug log off"), 2)
    ui_module.remove_from_stack()


def get_wifi_mode(ui_module: UIModule) -> list[str]:
    """The live WiFi mode from NetworkManager, as the web UI shows it.
    No mode is selected when NetworkManager does not answer."""
    try:
        return [sys_utils.get_wifi_mode()]
    except Exception as e:  # noqa: BLE001 - the menu must open
        logger.warning("Could not read the WiFi mode: %s", e)
        return []


def set_location(ui_module: UIModule) -> None:
    """
    Sets location from the coordinate entry UI.
    Reads lat, lon, alt from item_definition (passed through the chain).
    """
    lat = ui_module.item_definition.get("lat", 0.0)
    lon = ui_module.item_definition.get("lon", 0.0)
    alt = ui_module.item_definition.get("alt", 0)
    fix = Location.make_fix(lat, lon, alt, "MANUAL")
    log_position(logger, logging.INFO, "Setting location", fix[1])

    ui_module.command_queues["gps"].put(fix)
    ui_module.message(
        _("{lat:.2f}, {lon:.2f}\n{alt}m alt").format(lat=lat, lon=lon, alt=alt),
        2,
    )


def gps_reset(ui_module: UIModule) -> None:
    ui_module.command_queues["gps"].put(("reset", {}))
    ui_module.message(_("Location Reset"), 2)


def datetime_reset(ui_module: UIModule) -> None:
    ui_module.command_queues["gps"].put(("reset_datetime", {}))
    ui_module.message(_("Time/Date Reset"), 2)


def save_location(ui_module: UIModule) -> None:
    """Save current location — prompts for name via text entry."""
    location = ui_module.snapshot.location()
    if not location.lock:
        ui_module.message(_("No location lock"), 2)
        return

    def _save(name):
        new_loc = SavedLocation(
            name=name,
            latitude=location.lat,
            longitude=location.lon,
            height=location.altitude,
            error_in_m=location.error_in_m,
            source=location.source,
        )
        ui_module.config_object.locations.add_location(new_loc)
        ui_module.config_object.save_locations()
        ui_module.message(_("Saved\n{name}").format(name=name), 2)

    num = len(ui_module.config_object.locations.locations) + 1
    item_definition = {
        "name": _("Location Name"),
        "class": UITextEntry,
        "mode": "text_entry",
        "initial_text": _("Loc {number}").format(number=num),
        "callback": _save,
    }
    ui_module.add_to_stack(item_definition)


def set_datetime(ui_module: UIModule, date_str: str) -> None:
    """
    Sets both date and time from the date entry UI.
    Reads the time_str from the item_definition (passed from UITimeEntry).
    """
    time_str = ui_module.item_definition.get("time_str", "00:00:00")
    logger.info(f"Setting datetime to: {date_str} {time_str}")

    # Location.timezone is Optional and pytz.timezone(None) raises, so fall
    # back rather than crash on commit. set_location already settles the zone
    # to UTC when it cannot resolve one; this covers a Location built directly.
    timezone_str = ui_module.snapshot.location().timezone or "UTC"
    timezone = pytz.timezone(timezone_str)

    dt = timez.parse(f"{date_str} {time_str}", "%Y-%m-%d %H:%M:%S")
    dt_with_timezone = timezone.localize(dt)

    ui_module.command_queues["gps"].put(("time_force", {"time": dt_with_timezone}))
    ui_module.message(_("{date}\n{time}").format(date=date_str, time=time_str), 2)


def handle_radec_entry(ui_module: UIModule, ra_deg: float, dec_deg: float) -> None:
    """
    Handles RA/DEC coordinate entry from the coordinate input UI
    Creates a CompositeObject and adds it to recent list for navigation
    """
    from PiFinder.ui.object_details import UIObjectDetails

    logger.info(f"Received coordinates: RA={ra_deg:.6f}°, DEC={dec_deg:.6f}°")

    # Create a CompositeObject from the coordinates
    custom_object = create_custom_object_from_coords(ra_deg, dec_deg, ui_module)

    # Add to recent objects list for immediate navigation
    ui_module.shared_state.ui_state().add_recent(custom_object)

    # Show popup notification that user object was created
    ui_module.message(
        _("User object created\n{name}").format(name=custom_object.display_name),
        timeout=2,
    )

    # Navigate to object details for the created object
    object_item_definition = {
        "name": custom_object.display_name,
        "class": UIObjectDetails,
        "object": custom_object,
        "object_list": [custom_object],  # Single object list
        "label": "object_details",
    }
    ui_module.add_to_stack(object_item_definition)

    logger.info(
        f"Created custom object: {custom_object.display_name} at RA={ra_deg:.6f}°, DEC={dec_deg:.6f}°"
    )


def create_custom_object_from_coords(
    ra_deg: float, dec_deg: float, ui_module: UIModule
):
    """
    Create a CompositeObject from RA/DEC coordinates
    """
    # Generate unique sequence number for custom objects
    # Use negative numbers to distinguish from regular catalog objects
    now_ms = time.monotonic_ns() // 1_000_000
    unique_id = -(now_ms % 1000000)  # Negative ID for custom objects

    # Generate automatic name and get the sequence number from it
    custom_name = generate_custom_object_name(ui_module)
    sequence_num = int(custom_name.split(" ")[1])  # Extract number from "CUSTOM X"

    # Determine constellation
    constellation = calc_utils.sf_utils.radec_to_constellation(ra_deg, dec_deg)

    # Generate description with coordinates in all supported formats
    description = generate_coordinate_description(ra_deg, dec_deg)

    # Create the CompositeObject following the pattern from telescope_server/lx200.py
    custom_object = CompositeObject.from_dict(
        {
            "id": -1,
            "object_id": unique_id,
            "obj_type": "Custom",
            "ra": ra_deg,
            "dec": dec_deg,
            "const": constellation,
            "size": SizeObject([]),
            "mag": MagnitudeObject([]),
            "mag_str": "",
            "catalog_code": "USER",
            "sequence": sequence_num,
            "description": description,
            "names": [custom_name],
            "image_name": "",
            "logged": False,
        }
    )

    return custom_object


def generate_coordinate_description(ra_deg: float, dec_deg: float) -> str:
    """
    Generate a description with coordinates in all supported formats
    """
    # Convert RA from degrees to hours for HMS format
    ra_hours = ra_deg / 15.0

    # Format 1: HMS/DMS (Full format)
    ra_h, ra_m, ra_s = calc_utils.ra_to_hms(ra_deg)
    dec_d, dec_m, dec_s = calc_utils.dec_to_dms(dec_deg)
    dec_sign = "+" if dec_deg >= 0 else "-"
    hms_dms = f"RA: {ra_h:02d}:{ra_m:02d}:{ra_s:02d} DEC: {dec_sign}{abs(dec_d):02d}:{dec_m:02d}:{dec_s:02d}"

    # Format 2: Mixed (Hours/Degrees)
    mixed = f"RA: {ra_hours:.4f}h DEC: {dec_deg:+.4f}°"

    # Format 3: Decimal degrees
    decimal = f"RA: {ra_deg:.4f}° DEC: {dec_deg:+.4f}°"

    return f"User-defined coordinates\n\nHMS/DMS:\n{hms_dms}\n\nMixed:\n{mixed}\n\nDecimal:\n{decimal}"


def generate_custom_object_name(ui_module: UIModule) -> str:
    """
    Generate a unique name for custom objects (CUSTOM 1, CUSTOM 2, etc.)
    """
    # Get current recent list to check for existing custom objects
    recent_list = ui_module.shared_state.ui_state().recent_list()

    # Find highest existing CUSTOM number
    max_num = 0
    for obj in recent_list:
        if hasattr(obj, "catalog_code") and obj.catalog_code == "USER":
            for name in obj.names:
                if name.startswith("CUSTOM "):
                    try:
                        num = int(name.split(" ")[1])
                        max_num = max(max_num, num)
                    except (IndexError, ValueError):
                        pass

    # Return next available number
    return f"CUSTOM {max_num + 1}"


def telemetry_record_toggle(ui_module: UIModule) -> None:
    """Flip telemetry recording on/off in place (inline menu toggle)."""
    enabled = not ui_module.config_object.get_option("telemetry_record")
    ui_module.config_object.set_option("telemetry_record", enabled)
    if "integrator" in ui_module.command_queues:
        if enabled:
            ui_module.command_queues["integrator"].put(("telemetry_record_on", None))
            ui_module.message("Telemetry\nRecording", 2)
        else:
            ui_module.command_queues["integrator"].put(("telemetry_record_off", None))
            ui_module.message("Telemetry\nStopped", 2)
    else:
        ui_module.message("No integrator\nqueue", 2)


def telemetry_record_on(ui_module: UIModule) -> bool:
    """The checkbox of the Record menu line."""
    return bool(ui_module.config_object.get_option("telemetry_record"))


def telemetry_destination_changed(ui_module: UIModule) -> None:
    """A recording that runs continues as a new session at the new place."""
    if (
        ui_module.config_object.get_option("telemetry_destination") != "card"
        and server_address() is None
    ):
        ui_module.message(_("Set address\non web page"), 3)
    if telemetry_record_on(ui_module) and "integrator" in ui_module.command_queues:
        ui_module.command_queues["integrator"].put(("telemetry_record_on", None))


def explain_reports(ui_module: UIModule) -> None:
    """Show what the selected Reports setting sends, and when."""
    level = ui_module.config_object.get_option("reports")
    if level == "off":
        ui_module.message(_("Nothing is\nsent"), 2)
        return
    if level == "full":
        text = _(
            "PiFinder now sends a report automatically after each software "
            "update. After a failure it also sends the system logs.\n"
            "\n"
            "WHEN\n"
            "Failed update: at once. Good update: after the restart. "
            "No internet: at a later start.\n"
            "\n"
            "SENT\n"
            "Old and new version, result, last step, time and size of the "
            "update, Pi model, camera. Your nickname, if you set one.\n"
            "\n"
            "SENT AFTER A FAILURE\n"
            "Failed update or return to the old version: the diagnostics record, "
            "up to 1 MB. It has the errors and the system logs. The logs can "
            "contain WiFi names, network addresses and device names. The server "
            "deletes the record after 90 days.\n"
            "\n"
            "NOT SENT\n"
            "WiFi passwords, pictures, observing log.\n"
            "\n"
            "Set Reports to Off to stop."
        )
    else:
        text = _(
            "PiFinder now sends a short report automatically after each "
            "software update.\n"
            "\n"
            "WHEN\n"
            "Failed update: at once. Good update: after the restart. "
            "No internet: at a later start.\n"
            "\n"
            "SENT\n"
            "Old and new version, result, last step, time and size of the "
            "update, Pi model, camera. Your nickname, if you set one.\n"
            "\n"
            "NOT SENT\n"
            "Location, WiFi, logs, serial number.\n"
            "\n"
            "Set Reports to Off to stop."
        )
    ui_module.add_to_stack(
        {
            "name": _("Reports"),
            "class": UIReleaseNotes,
            "notes_text": text,
        }
    )


def enter_report_nickname(ui_module: UIModule) -> None:
    """Ask for the name that goes with each report. An empty name removes it."""

    def _save(text: str) -> None:
        nickname = text.strip()
        ui_module.config_object.set_option("report_nickname", nickname)
        if nickname:
            ui_module.message(_("Saved\n{name}").format(name=nickname), 2)
        else:
            ui_module.message(_("No nickname"), 2)

    ui_module.add_to_stack(
        {
            "name": _("Nickname"),
            "title": _("Nickname"),
            "class": UITextEntry,
            "mode": "text_entry",
            "initial_text": ui_module.config_object.get_option("report_nickname"),
            "callback": _save,
        }
    )


def telemetry_section_toggle(ui_module: UIModule) -> None:
    """Apply a telemetry section on/off change to any live recording.

    The section flag is already persisted to config by the menu; nudge the
    integrator's recorder to re-read it so the change takes effect mid-session.
    """
    if "integrator" in ui_module.command_queues:
        ui_module.command_queues["integrator"].put(("telemetry_update_sections", None))


def update_gpsd_baud_rate(ui_module: UIModule) -> None:
    """
    Updates the GPSD configuration with the current baud rate setting.
    Always updates GPSD config regardless of current GPS type.
    """
    baud_rate = ui_module.config_object.get_option("gps_baud_rate")

    ui_module.message(_("Checking GPS\nconfig..."), 2)
    logger.info(f"Checking GPSD baud rate {baud_rate}")

    try:
        if sys_utils.check_and_sync_gpsd_config(baud_rate):
            ui_module.message(_("GPS config\nupdated"), 2)
        else:
            ui_module.message(_("GPS config\nOK"), 2)
    except Exception as e:
        logger.error(f"Failed to update GPSD config: {e}")
        ui_module.message(_("GPS config\nfailed"), 3)
