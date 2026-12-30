"""The ui queue: the commands of the UI callbacks and of the other processes.

A command is a string, or a tuple whose first item is its name. The web
server's sky simulator page puts tuples (name, argument). The INDI device
and the position server put ("push_target", ra, dec) and
("align_on_radec", ra, dec).
"""

import functools
import logging
import queue
import time
from typing import TYPE_CHECKING, Any, Callable, Dict, Protocol

import PiFinder.i18n  # noqa: F401
import PiFinder.sound as sound
from PiFinder import lazy_import, stop_request, utils
from PiFinder.sky_sim import SKY_SIM_COMMANDS
from PiFinder.telescope_server import goto_target
from PiFinder.types.sound import Earcon, SetVolume
from PiFinder.ui.obs_list import open_observing_list
from PiFinder.app.handlers.gps import apply_test_mode_gps

# Mypy i8n fix
if TYPE_CHECKING:

    def _(a) -> Any:
        return a


logger = logging.getLogger("main")

# Loads PiFinder.ui.align at the first call.
align_on_radec = lazy_import.lazy_function("PiFinder.ui.align", "align_on_radec")

# ui_queue commands of the web server -> mount process command types.
MOUNT_UI_COMMANDS = {"mount_park": "park", "mount_unpark": "unpark"}

# The most commands that one pass of the loop runs. While the PiFinder
# sleeps, the loop makes 1 to 5 passes a second.
MAX_COMMANDS_EACH_PASS = 10


class LocationOwner(Protocol):
    """The object that owns the location of the main loop (GpsHandler)."""

    location: Any


def forward_dev_command(command: Any, integrator_queue: Any, mount_queue: Any) -> None:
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


class UiCommands:
    """Each pass runs the commands that are in the ui queue at its start,
    at most MAX_COMMANDS_EACH_PASS. A command that a command puts on the
    queue runs on the next pass, after the display shows the first one.

    `commands` maps a string command to its method. `tuple_commands` maps
    the name of a tuple command to its method; a tuple with another name
    and two items goes to forward_dev_command. A string with no entry does
    nothing.
    """

    def __init__(
        self,
        *,
        ui_queue: Any,
        integrator_queue: Any,
        mount_queue: Any,
        sound_queue: Any,
        command_queues: Dict[str, Any],
        shared_state: Any,
        ui_state: Any,
        cfg: Any,
        console: Any,
        menu_manager: Any,
        catalogs: Any,
        backlight: Any,
        location_owner: LocationOwner,
        platform: str,
    ) -> None:
        self.ui_queue = ui_queue
        self.integrator_queue = integrator_queue
        self.mount_queue = mount_queue
        self.sound_queue = sound_queue
        self.command_queues = command_queues
        self.shared_state = shared_state
        self.ui_state = ui_state
        self.cfg = cfg
        self.console = console
        self.menu_manager = menu_manager
        self.catalogs = catalogs
        self.backlight = backlight
        self.location_owner = location_owner
        self.platform = platform
        # The number of the last GoTo target with no catalog object.
        self.push_sequence = 0

        self.commands: Dict[str, Callable[[], None]] = {
            "set_brightness": self.set_brightness,
            "push_object": self.push_object,
            "reload_config": self.reload_config,
            "test_mode": self.test_mode,
            "set_volume": self.set_volume,
            "play_shutdown_sound": self.play_shutdown_sound,
            "low_battery_shutdown": self.low_battery_shutdown,
        }
        for name, mount_type in MOUNT_UI_COMMANDS.items():
            self.commands[name] = functools.partial(self.mount_command, mount_type)
        self.tuple_commands: Dict[str, Callable[[tuple], None]] = {
            "load_obslist": self.load_obslist,
            "push_target": self.push_target,
            "align_on_radec": self.align,
        }

    def tick(self) -> None:
        commands = []
        for _ in range(MAX_COMMANDS_EACH_PASS):
            try:
                commands.append(self.ui_queue.get(block=False))
            except queue.Empty:
                break
        for ui_command in commands:
            self.run(ui_command)

    def run(self, ui_command: Any) -> None:
        """Run one command. A command of a bad shape goes to the log only:
        a fault in another process must not stop the UI."""
        if isinstance(ui_command, tuple):
            # The commands of the sky simulator page, the GoTo and the
            # Align. A tuple can hold a dict: test it before the table
            # lookup below, which hashes the command.
            name = ui_command[0] if ui_command else None
            handler = self.tuple_commands.get(name) if isinstance(name, str) else None
            if handler is None and len(ui_command) == 2:
                handler = self.forward_dev_command
            if handler is None:
                logger.warning("Skipped a ui command: %r", ui_command)
                return
            handler(ui_command)
            return
        if not isinstance(ui_command, str):
            logger.warning("Skipped a ui command: %r", ui_command)
            return
        action = self.commands.get(ui_command)
        if action is not None:
            action()

    def load_obslist(self, ui_command: tuple) -> None:
        # A tour from an observing list: the PiFinder shows
        # its objects, as the Obs Lists menu does.
        open_observing_list(
            ui_command[1],
            self.catalogs,
            self.ui_state,
            self.menu_manager.message,
            self.menu_manager.add_to_stack,
        )

    def forward_dev_command(self, ui_command: tuple) -> None:
        forward_dev_command(ui_command, self.integrator_queue, self.mount_queue)

    def push_target(self, ui_command: tuple) -> None:
        # A GoTo from a planetarium app (pos_server, indi_device):
        # show the catalog object at the J2000 position.
        _command, push_ra, push_dec = ui_command
        self.push_sequence += 1
        pushed = goto_target.target_object(
            self.catalogs,
            push_ra,
            push_dec,
            self.push_sequence,
            lookup=self.cfg.get_option("goto_name_lookup"),
        )
        logger.info("GoTo target: %s", pushed.display_name)
        self.shared_state.ui_state().add_recent(pushed)
        self.shared_state.ui_state().set_new_pushto(True)
        self.menu_manager.jump_to_label("recent")

    def align(self, ui_command: tuple) -> None:
        # An Align from an INDI client such as SkySafari (indi_device).
        _command, align_ra, align_dec = ui_command
        if align_on_radec(
            align_ra, align_dec, self.command_queues, self.cfg, self.shared_state
        ):
            self.menu_manager.message(_("Aligned!"), 1)
        else:
            self.menu_manager.message(_("Alignment failed"), 2)

    def set_brightness(self) -> None:
        self.backlight.apply(self.cfg)

    def push_object(self) -> None:
        # Another process put an object on the recent list (the
        # satellite page of the web interface): show it.
        self.menu_manager.jump_to_label("recent")

    def mount_command(self, mount_type: str) -> None:
        # Park and unpark from the web page.
        self.mount_queue.put({"type": mount_type})

    def reload_config(self) -> None:
        self.cfg.load_config()
        self.mount_queue.put({"type": "reload_config"})
        # The web page may have changed the active telescope,
        # and each telescope keeps its own alignment point.
        self.shared_state.set_target_pixel(self.cfg.active_target_pixel())

    def test_mode(self) -> None:
        # Toggle test mode (store in both shared_state and config).
        # The camera process follows shared_state.test_mode()
        # directly, so this is the single point of control.
        new_test_mode = not self.cfg.get_option("test_mode", False)
        self.shared_state.set_test_mode(new_test_mode)
        self.cfg.set_option("test_mode", new_test_mode)
        if new_test_mode:
            apply_test_mode_gps(
                self.shared_state, self.location_owner.location, self.console
            )
            self.menu_manager.message(_("Test Mode ON\nfake cam+GPS"), 2)
        else:
            self.menu_manager.message(_("Test Mode\nOFF"), 2)

    def set_volume(self) -> None:
        # Master volume changed in the menu: re-push the level
        # (main owns both cfg and sound_queue). The player plays
        # VOLUME_SAMPLE at the new level as feedback.
        if self.sound_queue is not None:
            self.sound_queue.put(SetVolume(self.cfg.get_option("sound_volume")))

    def play_shutdown_sound(self) -> None:
        # Shutdown chokepoint. Best-effort delivery can't promise
        # the cue beats the GPIO14 power latch, so play SHUTDOWN and
        # wait its catalog duration + margin *before* the OS
        # shutdown takes the buzzer process down (ADR 0008 / 0007).
        # callbacks.shutdown routes here because it does not hold
        # sound_queue; doing the wait + shutdown here guarantees the
        # ordering. Shutdown still happens with no buzzer.
        if self.sound_queue is not None:
            sound.request(self.sound_queue, Earcon.SHUTDOWN)
            time.sleep(sound.total_duration_ms(Earcon.SHUTDOWN) / 1000.0 + 0.5)
        utils.get_sys_utils().shutdown()

    def low_battery_shutdown(self) -> None:
        # ADR 0021: the battery monitor saw sustained ADC-blind
        # reads on battery — the cell is below the blind floor and
        # the unwarned hard power cut is due within the hour. Show
        # the final warning, then route through the user-shutdown
        # chokepoint above (next loop pass picks it up) so the
        # SHUTDOWN earcon wait and GPIO14 latch ordering hold.
        logger.warning("Low battery: shutting down (ADC blind floor)")
        stop_request.note("low battery")
        self.console.write("Low battery: shutting down")
        self.menu_manager.message(_("Low battery\nShutting down"), 10)
        if self.platform == "Pi":
            self.ui_queue.put("play_shutdown_sound")
        else:
            # -fh: the request came from battery_fake's scripted
            # blind tail. Show the UX but never power off the
            # host — it may be a real Pi (docs screenshots over
            # SSH) or a dev box with a working sys_utils.
            logger.warning("Fake hardware platform: skipping OS shutdown")
