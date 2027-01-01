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
    MODEL_LEARNING,
    ModelBuild,
    MountStatus,
    format_distance,
    is_connected,
)
from PiFinder.ui.mount_task import UIMountTask

if TYPE_CHECKING:

    def _(a) -> Any:
        return a


# Nearer to the place than this, the mount waits for the plate solve.
AT_PLACE_DEG = 1.0


def minutes_left(seconds: float) -> int:
    """Whole minutes, rounded up, and at least one."""
    return max(1, math.ceil(seconds / 60.0))


class UIPointModel(UIMountTask[ModelBuild]):
    """Build the point model. SQUARE starts it, 0 stops the mount."""

    __title__ = N_("BUILD MODEL")

    COMMAND = "build_model"

    def _status(self) -> Optional[MountStatus]:
        status = self.snapshot.mount_status()
        return status if is_connected(status) else None

    def _task_of(self, status: MountStatus) -> Optional[ModelBuild]:
        return status.build

    def _draw_ask(self) -> None:
        places = pointing_model.PLAN_POINTS
        minutes = minutes_left(places * pointing_model.PLACE_SECS)
        self._lines(
            _("SCOPE WILL MOVE"),
            [
                _("To {n} places").format(n=places),
                _("around the sky"),
                _("About {n} min").format(n=minutes),
                _("Check cables"),
            ],
        )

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
