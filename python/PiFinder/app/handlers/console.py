"""The console queue: the start messages, the warnings of the child
processes and the status messages."""

import logging
import queue
import time
from typing import TYPE_CHECKING, Any, Callable

import PiFinder.i18n  # noqa: F401
from PiFinder.i18n import N_
from PiFinder.state_utils import sleep_for_framerate
from PiFinder.ui import sat_groups

# Mypy i8n fix
if TYPE_CHECKING:

    def _(a) -> Any:
        return a


logger = logging.getLogger("main")

# The warning after the start for each part that the startup check or a
# process reports with "DEGRADED_OPS <part>".
DEGRADED_MESSAGES = {
    "IMU": N_("IMU fault\nCheck Status"),
    "BATT": N_("Battery fault\nCheck Status"),
}
# The warning for each other part. pybabel does not find an N_() inside a _().
DEGRADED_DEFAULT = N_("Degraded\nCheck Status")

# Seconds on screen of a [kind, text] console message, by kind.
STATUS_MESSAGE_SECONDS = {"WARNING": 3.0, "MOUNT": 1.5, "CONFIRM": 2.0, "SETUP": 5.0}
# Seconds on screen of a console message of three lines or more.
LONG_MESSAGE_SECONDS = 6.0

# Seconds on screen of a DEGRADED_OPS warning. The handler reads no other
# console message as long, so the next warning or status message does not
# replace it. The rest of the loop runs.
DEGRADED_SECONDS = 5


def degraded_message(console_msg: str) -> str:
    """The translated warning for a "DEGRADED_OPS <part>" message."""
    part = console_msg.removeprefix("DEGRADED_OPS").strip()
    return _(DEGRADED_MESSAGES.get(part, DEGRADED_DEFAULT))


def show_status_message(menu_manager: Any, console: Any, message: Any) -> None:
    """Show a [kind, text] message from a worker process on the screen,
    and keep it in the console log. Kinds: "WARNING" (a fault), "SETUP" (a
    setting to check), "MOUNT" (mount control progress) and "CONFIRM" (the
    mount accepted a user input, for example "Seen"). The mount page hides
    "MOUNT" only."""
    kind, text = str(message[0]), str(message[1])
    # A line of the console log has no line break.
    console.write(f"{kind}: {text}".replace("\n", " "))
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


class ConsoleHandler:
    """Takes one message from the console queue each pass.

    A [kind, text] list or tuple is a status message. "DEGRADED_OPS <part>"
    shows a warning, and the next message waits DEGRADED_SECONDS. Other text
    goes to the console. A message of another type goes to the log only. With an empty
    queue the pass waits for the frame rate.
    `snapshot` gives the shared state snapshot of the current frame.
    """

    def __init__(
        self,
        console_queue: Any,
        menu_manager: Any,
        console: Any,
        snapshot: Callable[[], Any],
    ) -> None:
        self.console_queue = console_queue
        self.menu_manager = menu_manager
        self.console = console
        self.snapshot = snapshot
        # The time.monotonic() at which a DEGRADED_OPS warning ends.
        self.hold_until = 0.0

    def tick(self) -> None:
        if time.monotonic() < self.hold_until:
            sleep_for_framerate(self.snapshot())
            return
        try:
            console_msg = self.console_queue.get(block=False)
            if isinstance(console_msg, (list, tuple)) and len(console_msg) >= 2:
                show_status_message(self.menu_manager, self.console, console_msg)
            elif not isinstance(console_msg, str):
                # A fault in a child process must not stop the UI.
                logger.warning("Skipped a console message: %r", console_msg)
            elif console_msg.startswith("DEGRADED_OPS"):
                self.menu_manager.message(
                    degraded_message(console_msg), DEGRADED_SECONDS
                )
                self.hold_until = time.monotonic() + DEGRADED_SECONDS
            else:
                self.console.write(console_msg)
        except queue.Empty:
            # Frame-rate-limit the main loop; sleep_for_framerate also
            # handles power-save by sleeping longer when asleep.
            sleep_for_framerate(self.snapshot())
