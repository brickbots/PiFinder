"""The Build model page: it asks before the telescope moves, shows how far
the build is and how long it still takes, and shows the result."""

import math
import time
from typing import TYPE_CHECKING, Any, Optional

from PiFinder.i18n import N_
from PiFinder.mount_client import pointing_model
from PiFinder.mount_client.report import model_name, model_state_text
from PiFinder.mount_client.settings import MountSettings
from PiFinder.types.mount import (
    BUILD_DONE,
    BUILD_FAILED,
    BUILD_RUNNING,
    MODEL_LEARNING,
    ModelBuild,
    MountStatus,
    format_distance,
    is_connected,
)
from PiFinder.ui.base import UIModule

if TYPE_CHECKING:

    def _(a) -> Any:
        return a


# Without an answer of the mount process after this time, the page asks again.
ANSWER_SECS = 5.0
# Nearer to the place than this, the mount waits for the plate solve.
AT_PLACE_DEG = 1.0


def minutes_left(seconds: float) -> int:
    """Whole minutes, rounded up, and at least one."""
    return max(1, math.ceil(seconds / 60.0))


class UIPointModel(UIModule):
    """Build the point model. SQUARE starts it, 0 stops the mount."""

    __title__ = N_("BUILD MODEL")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # The time and the fault count of the last start command.
        self._sent: Optional[float] = None
        self._sent_faults = 0
        # Why the last start command did not start a build.
        self._refusal = ""
        # True after this page showed a running build.
        self._was_running = False

    def _status(self) -> Optional[MountStatus]:
        status = self.snapshot.mount_status()
        return status if is_connected(status) else None

    def _build(self) -> Optional[ModelBuild]:
        """The build to show: a running one, or the end of one that this
        page showed. None: the page asks."""
        status = self._status()
        build = None if status is None else status.build
        if build is not None and build.state == BUILD_RUNNING:
            self._sent = None
            self._was_running = True
            return build
        return build if self._was_running else None

    def _waiting(self) -> bool:
        """True from the start command until the mount process answers."""
        status = self._status()
        if self._sent is None or status is None:
            return False
        if status.error_count != self._sent_faults:
            # It refused. The message with the reason goes away after a few
            # seconds, so the page keeps the reason.
            self._sent = None
            self._refusal = status.error
            return False
        return time.monotonic() - self._sent < ANSWER_SECS

    def _lines(self, title: str, lines: list[str]) -> int:
        """Draw a bold title and lines below it. Return the y below them."""
        y = self.display_class.titlebar_height + 4
        self.draw.text(
            (10, y), title, font=self.fonts.bold.font, fill=self.colors.get(255)
        )
        y += self.fonts.bold.height + 4
        for line in lines:
            self.draw.text(
                (10, y), line, font=self.fonts.base.font, fill=self.colors.get(192)
            )
            y += self.fonts.base.height + 2
        return y

    def _hint(self, text: str) -> None:
        y = self.display_class.resY - self.fonts.base.height - 2
        self.draw.text(
            (10, y), text, font=self.fonts.base.font, fill=self.colors.get(255)
        )

    def _draw_ask(self) -> None:
        places = pointing_model.PLAN_POINTS
        minutes = minutes_left(places * pointing_model.PLACE_SECS)
        if self._refusal:
            self._lines(_("Not started"), [self._refusal])
        else:
            self._lines(
                _("SCOPE WILL MOVE"),
                [
                    _("To {n} places").format(n=places),
                    _("around the sky"),
                    _("About {n} min").format(n=minutes),
                    _("Check cables"),
                ],
            )
        # TRANSLATORS: hint bar; {icon} is the SQUARE button glyph
        self._hint(_("{icon} START  0 CANCEL").format(icon=self._SQUARE_))

    def _draw_running(self, build: ModelBuild) -> None:
        status = self._status()
        if build.point:
            title = _("Point {n}/{total}").format(n=build.point, total=build.total)
        else:
            title = _("Starting")
        distance = None if status is None else status.distance_deg
        if not build.point:
            action = _("Please wait")
        elif distance is not None and distance > AT_PLACE_DEG:
            action = _("Moving {angle}").format(angle=format_distance(distance))
        else:
            action = _("Plate solve")
        left = minutes_left(build.ends_at - time.monotonic())
        lines = [
            action,
            _("{n} min left").format(n=left),
            _("Solved: {n}").format(n=build.solved),
        ]
        y = self._lines(title, lines) + 4
        right = self.display_class.resX - 10
        done = (build.point - 1) / build.total if build.point else 0.0
        height = self.fonts.base.height // 2
        self.draw.rectangle((10, y, right, y + height), outline=self.colors.get(128))
        if done > 0:
            self.draw.rectangle(
                (10, y, 10 + round((right - 10) * done), y + height),
                fill=self.colors.get(192),
            )
        self._hint(_("0 STOP"))

    def _draw_end(self, build: ModelBuild) -> None:
        name = model_name(MountSettings.from_config(self.config_object).pointing_model)
        if build.state == BUILD_DONE:
            info = self.snapshot.mount_info()
            lines = [_("Solved: {n}").format(n=build.solved)]
            if info is not None:
                lines.insert(0, model_state_text(info))
                if info.pointing_model is not None:
                    lines.append(_("Error") + f" {info.pointing_model.rms_deg:.2f}°")
                if info.model_state == MODEL_LEARNING:
                    # The model learns from each goto.
                    lines.append(_("Do more gotos"))
            self._lines(name, lines)
        elif build.state == BUILD_FAILED:
            lines = [_("Failed"), _("Solved: {n}").format(n=build.solved)]
            if build.reason:
                lines.append(build.reason)
            if build.solved < pointing_model.MIN_POINTS:
                # Trees or clouds: too few places had a plate solve.
                lines.append(_("Try an open place"))
            self._lines(name, lines)
        else:
            self._lines(_("Stopped"), [_("No new model")])
        # TRANSLATORS: hint bar; {icon} is the SQUARE button glyph
        self._hint(_("{icon} BACK").format(icon=self._SQUARE_))

    def update(self, force=False):
        self.clear_screen()
        build = self._build()
        if build is None:
            if self._waiting():
                self._lines(_("Starting"), [_("Please wait")])
                self._hint(_("0 STOP"))
            else:
                self._draw_ask()
        elif build.state == BUILD_RUNNING:
            self._draw_running(build)
        else:
            self._draw_end(build)
        return self.screen_update()

    def _send(self, command: str) -> None:
        queue = self.command_queues.get("mountcontrol")
        if queue is not None:
            queue.put({"type": command})

    def _close(self) -> None:
        if self.remove_from_stack:
            self.remove_from_stack()

    def key_square(self):
        build = self._build()
        if build is not None:
            if build.state != BUILD_RUNNING:
                self._close()
            return
        if self._waiting():
            return
        status = self._status()
        if status is None:
            self.message(_("Not connected"), 2)
            return
        self._refusal = ""
        self._sent = time.monotonic()
        self._sent_faults = status.error_count
        self._send("build_model")
        self.update(force=True)

    def key_number(self, number):
        if number != 0:
            return
        build = self._build()
        if self._waiting() or (build is not None and build.state == BUILD_RUNNING):
            self._send("stop_movement")
        else:
            self._close()
