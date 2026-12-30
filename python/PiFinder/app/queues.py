"""The queues between the main process and the child processes."""

from dataclasses import dataclass
from multiprocessing import Queue
from typing import Any, Callable, Dict, Optional


@dataclass
class Queues:
    """All queues of the main process. Each child process gets the queues
    that it uses as arguments.

    The log queues come from the log helper (MultiprocLogging). Its sink
    process reads only the queues that exist when it starts.
    """

    console: Queue
    keyboard: Queue
    gps: Queue
    camera_command: Queue
    solver: Queue
    align_command: Queue
    align_response: Queue
    ui: Queue
    integrator_command: Queue
    mountcontrol: Queue

    keyboard_log: Queue
    gps_log: Queue
    camera_log: Queue
    solver_log: Queue
    server_log: Queue
    posserver_log: Queue
    integrator_log: Queue
    imu_log: Queue
    battery_log: Queue
    sound_log: Queue
    mountcontrol_log: Queue
    indidevice_log: Queue

    # None when the sound process does not run (no buzzer, or fake
    # hardware). sound.request() does nothing with a None queue.
    sound: Optional[Queue] = None

    @classmethod
    def create(cls, log_helper: Any, make_queue: Callable[[], Any] = Queue) -> "Queues":
        """Make the queues. The log queues come from `log_helper`, in the
        order of the fields."""
        console = make_queue()
        keyboard = make_queue()
        gps = make_queue()
        camera_command = make_queue()
        solver = make_queue()
        align_command = make_queue()
        align_response = make_queue()
        ui = make_queue()
        return cls(
            console=console,
            keyboard=keyboard,
            gps=gps,
            camera_command=camera_command,
            solver=solver,
            align_command=align_command,
            align_response=align_response,
            ui=ui,
            keyboard_log=log_helper.get_queue(),
            gps_log=log_helper.get_queue(),
            camera_log=log_helper.get_queue(),
            solver_log=log_helper.get_queue(),
            server_log=log_helper.get_queue(),
            posserver_log=log_helper.get_queue(),
            integrator_log=log_helper.get_queue(),
            imu_log=log_helper.get_queue(),
            battery_log=log_helper.get_queue(),
            sound_log=log_helper.get_queue(),
            mountcontrol_log=log_helper.get_queue(),
            indidevice_log=log_helper.get_queue(),
            integrator_command=make_queue(),
            mountcontrol=make_queue(),
        )

    def open_sound(self, make_queue: Callable[[], Any] = Queue) -> Queue:
        """Make the sound queue, just before the sound process starts."""
        self.sound = make_queue()
        return self.sound

    def command_queues(self) -> Dict[str, Queue]:
        """The queues of the UI modules (UIModule.command_queues), by name."""
        return {
            "camera": self.camera_command,
            "console": self.console,
            "ui_queue": self.ui,
            "align_command": self.align_command,
            "align_response": self.align_response,
            "gps": self.gps,
            "integrator": self.integrator_command,
            "mountcontrol": self.mountcontrol,
        }
