"""The event loop of the main process. See ADR 0059.

The App makes the handlers from the objects of the startup. Each pass of
the loop (tick) calls the handlers in a fixed order, then updates the
menus, the power state and the display device.
"""

from typing import Any, Callable, Optional

from PiFinder.app.backlight import Backlight
from PiFinder.app.handlers.battery import BatteryWatch
from PiFinder.app.handlers.console import ConsoleHandler
from PiFinder.app.handlers.debug_dump import DebugDump
from PiFinder.app.handlers.gps import GpsHandler
from PiFinder.app.handlers.keys import BrightnessKeys, KeyDispatcher, Screenshot
from PiFinder.app.handlers.pygame_input import PygameInput
from PiFinder.app.handlers.sky_sim_tour import SkySimTour
from PiFinder.app.handlers.ui_commands import UiCommands
from PiFinder.app.power import must_stay_awake
from PiFinder.app.queues import Queues
from PiFinder.ui import sat_groups
from PiFinder.ui.base import UIModule


def current_ui_snapshot() -> Any:
    """The shared state snapshot of the current frame."""
    return UIModule.snapshot


def publish_ui_snapshot(snapshot: Any) -> None:
    """Make `snapshot` the snapshot of the frame. Screens read it from
    UIModule.snapshot."""
    UIModule.snapshot = snapshot


class App:
    """The handlers of the event loop, and the loop.

    `location` is the location object of the startup; the GPS handler
    owns it. `pygame_input` is None without a pygame display.
    `current_snapshot` and `publish_snapshot` read and set the snapshot
    of the frame.
    """

    def __init__(
        self,
        *,
        platform: str,
        queues: Queues,
        shared_state: Any,
        ui_state: Any,
        state_reader: Any,
        console: Any,
        cfg: Any,
        catalogs: Any,
        menu_manager: Any,
        power_manager: Any,
        backlight: Backlight,
        camera_image: Any,
        location: Any,
        pygame_input: Optional[PygameInput] = None,
        current_snapshot: Callable[[], Any] = current_ui_snapshot,
        publish_snapshot: Callable[[Any], None] = publish_ui_snapshot,
    ) -> None:
        self.state_reader = state_reader
        self.menu_manager = menu_manager
        self.power_manager = power_manager
        self.display_device = backlight.display_device
        self.current_snapshot = current_snapshot
        self.publish_snapshot = publish_snapshot
        sound_queue = queues.sound

        self.pygame_input = pygame_input
        self.console_handler = ConsoleHandler(
            queues.console, menu_manager, console, current_snapshot
        )
        self.sky_sim_tour = SkySimTour(
            current_snapshot, ui_state, menu_manager, power_manager
        )
        self.gps = GpsHandler(queues.gps, shared_state, console, location)
        self.ui_commands = UiCommands(
            ui_queue=queues.ui,
            integrator_queue=queues.integrator_command,
            mount_queue=queues.mountcontrol,
            sound_queue=sound_queue,
            command_queues=queues.command_queues(),
            shared_state=shared_state,
            ui_state=ui_state,
            cfg=cfg,
            console=console,
            menu_manager=menu_manager,
            catalogs=catalogs,
            backlight=backlight,
            location_owner=self.gps,
            platform=platform,
        )
        self.battery_watch = BatteryWatch(
            shared_state, console, menu_manager, sound_queue
        )
        self.key_dispatcher = KeyDispatcher(
            queues.keyboard,
            self.display_device,
            power_manager,
            menu_manager,
            sound_queue,
            brightness=BrightnessKeys(backlight, cfg, console),
            screenshot=Screenshot(menu_manager, console),
            debug_dump=DebugDump(
                camera_image, menu_manager, shared_state, ui_state, console
            ),
        )

    def tick(self) -> None:
        """One pass of the event loop."""
        # Poll pygame keyboard events
        if self.pygame_input is not None:
            self.pygame_input.tick()

        # Console
        self.console_handler.tick()

        # One read of the shared state for this frame. Screens read
        # it from UIModule.snapshot.
        self.publish_snapshot(self.state_reader.read())

        # A sky simulator tour of an observing list: select the
        # object that the telescope is at or moves to.
        self.sky_sim_tour.tick()

        # GPS
        self.gps.tick()

        # ui queue
        self.ui_commands.tick()

        # A satellite download result waits for the end of the message on the
        # screen, then shows on any screen.
        sat_groups.show_next_message(self.menu_manager)

        # Low-battery warnings (ADR 0021)
        self.battery_watch.tick()

        # Keyboard
        self.key_dispatcher.tick()

        self.menu_manager.update()
        self.power_manager.update(
            keep_awake=must_stay_awake(self.menu_manager, self.current_snapshot())
        )
        self.display_device.tick()

    def run(self) -> None:
        """Run the loop until an exception, such as KeyboardInterrupt."""
        while True:
            self.tick()
