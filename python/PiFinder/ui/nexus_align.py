"""The Align Nexus page: the user pushes the telescope to two places, and a
plate solve at each one aligns a Nexus DSC (mount_client/nexus.py)."""

from typing import TYPE_CHECKING, Any, Optional

from PiFinder.i18n import N_
from PiFinder.mount_client import nexus
from PiFinder.types.mount import (
    BUILD_DONE,
    BUILD_FAILED,
    WAIT_LOWER,
    WAIT_PUSH,
    WAIT_SOLVE,
    MountStatus,
    NexusAlign,
)
from PiFinder.ui.mount_task import UIMountTask

if TYPE_CHECKING:

    def _(a) -> Any:
        return a


class UINexusAlign(UIMountTask[NexusAlign]):
    """Align a Nexus DSC. SQUARE starts it, 0 stops it."""

    __title__ = N_("ALIGN NEXUS")
    COMMAND = "align_nexus"

    def _status(self) -> Optional[MountStatus]:
        """The mount is not connected before and during the alignment."""
        status = self.snapshot.mount_status()
        return None if status is None or status.is_stale() else status

    def _task_of(self, status: MountStatus) -> Optional[NexusAlign]:
        return status.nexus_align

    def _draw_ask(self) -> None:
        self._lines(
            _("PUSH BY HAND"),
            [
                _("To 2 places"),
                _("Any stars"),
                _("First: about 45°"),
                _("above horizon"),
            ],
        )

    def _draw_running(self, task: NexusAlign) -> None:
        # Place 3 comes only with an alignment method of three stars.
        total = max(task.place, nexus.NORMAL_PLACES)
        lines = {
            WAIT_SOLVE: [_("Plate solve"), _("Please wait")],
            WAIT_LOWER: [_("Too high"), _("Point lower")],
            WAIT_PUSH: [_("Push sideways"), _("60° or more")],
        }.get(task.wait, [_("Hold still")])
        if task.place > 1:
            lines.append(_("Now: {n}°").format(n=task.azimuth_deg))
        self._lines(_("Place {n}/{total}").format(n=task.place, total=total), lines)

    def _draw_end(self, task: NexusAlign) -> None:
        if task.state == BUILD_DONE:
            if not task.place:
                self._lines(
                    _("Already aligned"), [_("To do it again:"), _("restart Nexus")]
                )
            elif task.confirmed:
                self._lines(_("Nexus aligned"), [_("Gotos can start")])
            else:
                # This Nexus does not tell if it is aligned.
                self._lines(_("2 syncs sent"), [_("Check position"), _("on the Nexus")])
        elif task.state == BUILD_FAILED:
            self._lines(_("Failed"), self._wrap(task.reason))
        else:
            self._lines(_("Stopped"), [_("Not aligned")])
