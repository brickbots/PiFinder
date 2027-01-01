"""The base of the pages that start a task of the mount process with SQUARE,
show its progress, and stop it with 0: Build model and Align Nexus."""

import textwrap
import time
from typing import Generic, Optional, TypeVar, Union

from PiFinder.types.mount import BUILD_RUNNING, ModelBuild, MountStatus, NexusAlign
from PiFinder.ui.base import UIModule

# Without an answer of the mount process after this time, the page asks again.
ANSWER_SECS = 5.0

Task = TypeVar("Task", bound=Union[ModelBuild, NexusAlign])


class UIMountTask(UIModule, Generic[Task]):
    # The mount command that starts the task.
    COMMAND = ""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # The time and the fault count of the last start command.
        self._sent: Optional[float] = None
        self._sent_faults = 0
        # Why the last start command did not start the task.
        self._refusal = ""
        # True after this page showed a running task.
        self._was_running = False

    def _status(self) -> Optional[MountStatus]:
        """The mount status, or None when the task cannot start."""
        raise NotImplementedError

    def _task_of(self, status: MountStatus) -> Optional[Task]:
        """The last task in the status."""
        raise NotImplementedError

    def _draw_ask(self) -> None:
        raise NotImplementedError

    def _draw_running(self, task: Task) -> None:
        raise NotImplementedError

    def _draw_end(self, task: Task) -> None:
        raise NotImplementedError

    def _task(self) -> Optional[Task]:
        """The task to show: a running one, or the end of one that this
        page showed. None: the page asks."""
        status = self._status()
        task = None if status is None else self._task_of(status)
        if task is not None and task.state == BUILD_RUNNING:
            self._sent = None
            self._was_running = True
            return task
        return task if self._was_running else None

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

    def _wrap(self, reason: str) -> list[str]:
        """A reason of the mount process, in lines that fit the screen."""
        chars = (self.display_class.resX - 10) // self.fonts.base.width
        return textwrap.wrap(reason, chars)

    def _hint(self, text: str) -> None:
        y = self.display_class.resY - self.fonts.base.height - 2
        self.draw.text(
            (10, y), text, font=self.fonts.base.font, fill=self.colors.get(255)
        )

    def update(self, force=False):
        self.clear_screen()
        task = self._task()
        if task is None:
            if self._waiting():
                self._lines(_("Starting"), [_("Please wait")])
                self._hint(_("0 STOP"))
            else:
                if self._refusal:
                    self._lines(_("Not started"), self._wrap(self._refusal))
                else:
                    self._draw_ask()
                # TRANSLATORS: hint bar; {icon} is the SQUARE button glyph
                self._hint(_("{icon} START  0 CANCEL").format(icon=self._SQUARE_))
        elif task.state == BUILD_RUNNING:
            self._draw_running(task)
            self._hint(_("0 STOP"))
        else:
            self._draw_end(task)
            # TRANSLATORS: hint bar; {icon} is the SQUARE button glyph
            self._hint(_("{icon} BACK").format(icon=self._SQUARE_))
        return self.screen_update()

    def _send(self, command: str) -> None:
        queue = self.command_queues.get("mountcontrol")
        if queue is not None:
            queue.put({"type": command})

    def _close(self) -> None:
        if self.remove_from_stack:
            self.remove_from_stack()

    def key_square(self):
        task = self._task()
        if task is not None:
            if task.state != BUILD_RUNNING:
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
        self._send(self.COMMAND)
        self.update(force=True)

    def key_number(self, number):
        if number != 0:
            return
        task = self._task()
        if self._waiting() or (task is not None and task.state == BUILD_RUNNING):
            self._send("stop_movement")
        else:
            self._close()
