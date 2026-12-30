"""The child processes of the main process.

`build_process_specs` gives one table: how each process starts and how it
stops. The `Supervisor` starts the processes in the order of the table,
and stops them in the order of STOP_ORDER.
"""

import contextlib
import enum
import logging
import queue
import time
from dataclasses import dataclass, field
from multiprocessing import Process
from typing import (
    Any,
    Callable,
    Dict,
    Generic,
    Iterator,
    List,
    Optional,
    Sequence,
    Tuple,
    TypeVar,
    Union,
    cast,
)

import PiFinder.sound as sound
from PiFinder import lazy_import, utils
from PiFinder.app.hardware import HardwareProfile
from PiFinder.app.queues import Queues
from PiFinder.keyboard_interface import KeyboardInterface
from PiFinder.types.sound import Earcon, SetVolume

logger = logging.getLogger("main")

# Only the child processes use these modules. Each child loads its own module,
# so the main process does not load tetra3, grpc or flask.
run_web_server = lazy_import.lazy_function("PiFinder.server", "run_server")
run_solver = lazy_import.lazy_function("PiFinder.solver", "solver")
run_pos_server = lazy_import.lazy_function(
    "PiFinder.telescope_server.lx200", "run_server"
)
run_mount_control = lazy_import.lazy_function(
    "PiFinder.mount_client.control_indi", "run"
)
run_indi_device = lazy_import.lazy_function(
    "PiFinder.telescope_server.indi_device", "run"
)

# The order in which stop_all() stops the processes. The Script process
# puts keys on the keyboard queue, so it stops before the Keyboard process.
STOP_ORDER = (
    "Script",
    "Keyboard",
    "Webserver",
    "SkySafariServer",
    "MountControl",
    "IndiDevice",
    "GPS",
    "Camera",
    "IMU",
    "Battery",
    "Integrator",
    "Solver",
    "Sound",
)


class Stop(enum.Enum):
    """How stop_all() stops a process."""

    # Wait until the process ends.
    JOIN = "join"
    # Send SIGTERM and do not wait.
    TERMINATE = "terminate"
    # Send SIGTERM, then wait until the process ends.
    TERMINATE_JOIN = "terminate+join"
    # Take every message from `stop_queue`, then wait until the process ends.
    DRAIN_JOIN = "drain+join"
    # Put `exit_message` on `stop_queue` and wait `exit_timeout` seconds.
    # If the process still runs, send SIGTERM and wait until it ends.
    EXIT_JOIN = "exit+join"


T = TypeVar("T")


class Lazy(Generic[T]):
    """Makes a value on the first call, and gives the same value on each
    later call."""

    def __init__(self, make: Callable[[], T]) -> None:
        self._make = make
        self._made = False
        self._value: Optional[T] = None

    def __call__(self) -> T:
        if not self._made:
            self._value = self._make()
            self._made = True
        return cast(T, self._value)


Args = Union[Tuple[Any, ...], Callable[[], Tuple[Any, ...]]]


@dataclass
class ProcessSpec:
    """How one child process starts and stops.

    `label` goes to the console and the log before the start; with None
    nothing is written. `args` is a tuple, or a function that gives the
    tuple just before the start. `target` is None when the selected
    hardware has no module for the process: start_all() then raises.
    `after_start` runs in the main process just after the start.
    With `stop` None, stop_all() does not stop the process.
    """

    name: str
    label: Optional[str]
    target: Optional[Callable[..., Any]]
    args: Args = ()
    kwargs: Dict[str, Any] = field(default_factory=dict)
    enabled: bool = True
    after_start: Optional[Callable[[], None]] = None
    stop: Optional[Stop] = None
    stop_label: str = ""
    stop_queue: Optional[Any] = None
    exit_message: Any = None
    exit_timeout: float = 5.0


class Supervisor:
    """Starts and stops the child processes of a table of ProcessSpec."""

    def __init__(
        self,
        specs: Sequence[ProcessSpec],
        stop_order: Sequence[str] = STOP_ORDER,
        make_process: Callable[..., Any] = Process,
    ) -> None:
        self.specs = list(specs)
        self.stop_order = tuple(stop_order)
        self._make_process = make_process
        # The started processes, by name.
        self.processes: Dict[str, Any] = {}

    def start_all(self, console: Any) -> None:
        """Start each enabled process, in the order of the table."""
        for spec in self.specs:
            if not spec.enabled:
                continue
            if spec.label is not None:
                console.write(spec.label)
                logger.info(spec.label)
                console.update()
            args = spec.args() if callable(spec.args) else spec.args
            if spec.target is None:
                raise RuntimeError(f"No module for the {spec.name} process")
            process = self._make_process(
                name=spec.name, target=spec.target, args=args, kwargs=spec.kwargs
            )
            process.start()
            self.processes[spec.name] = process
            if spec.after_start is not None:
                spec.after_start()

    def stop_all(self) -> None:
        """Stop the started processes in the order of `stop_order`."""
        specs = {spec.name: spec for spec in self.specs}
        for name in self.stop_order:
            process = self.processes.get(name)
            spec = specs.get(name)
            if process is None or spec is None or spec.stop is None:
                continue
            logger.info(spec.stop_label)
            stop_process(process, spec)

    def terminate_all(self, timeout: float = 5.0) -> None:
        """Stop each started process that still runs: send SIGTERM to all
        of them, wait at most `timeout` seconds in all, then send SIGKILL
        to the processes that still run."""
        running = [p for p in self.processes.values() if p.is_alive()]
        for process in running:
            process.terminate()
        deadline = time.monotonic() + timeout
        for process in running:
            process.join(timeout=max(0.0, deadline - time.monotonic()))
        for process in running:
            if process.is_alive():
                process.kill()
                process.join()

    @contextlib.contextmanager
    def terminate_on_error(self) -> Iterator[None]:
        """On an exception in the block, terminate the started processes
        (terminate_all), then raise the exception again. Without this the
        child processes run on after the main process ends. A
        KeyboardInterrupt or a SystemExit does not terminate them: the
        shutdown of the main process stops them."""
        try:
            yield
        except Exception:
            logger.error("Fault in the main process: stopping the child processes")
            self.terminate_all()
            raise


def stop_process(process: Any, spec: ProcessSpec) -> None:
    """Stop one process as its spec says."""
    if spec.stop is Stop.JOIN:
        process.join()
    elif spec.stop is Stop.TERMINATE:
        process.terminate()
    elif spec.stop is Stop.TERMINATE_JOIN:
        process.terminate()
        process.join()
    elif spec.stop is Stop.DRAIN_JOIN:
        assert spec.stop_queue is not None
        try:
            while True:
                spec.stop_queue.get(block=False)
        except queue.Empty:
            process.join()
    elif spec.stop is Stop.EXIT_JOIN:
        assert spec.stop_queue is not None
        spec.stop_queue.put(spec.exit_message)
        process.join(timeout=spec.exit_timeout)
        if process.is_alive():
            process.terminate()
            process.join()


def build_process_specs(
    profile: HardwareProfile,
    queues: Queues,
    shared_state: Any,
    camera_image: Callable[[], Any],
    solve_image: Callable[[], Any],
    console: Any,
    cfg: Any,
    display_resolution: Any,
    script_name: Optional[str] = None,
    verbose: bool = False,
    sky_sim: Optional[str] = None,
) -> List[ProcessSpec]:
    """The table of the child processes, in their start order.

    `camera_image` gives the shared camera image and `solve_image` the full
    frame for the plate solve. The camera process makes them at its start,
    and the solver gets the same images.
    """
    capabilities = profile.capabilities

    def gps_started() -> None:
        console.set_shared_state(shared_state)

    def camera_started() -> None:
        time.sleep(1)

    def imu_started() -> None:
        for part in capabilities.degraded_parts():
            queues.console.put(f"DEGRADED_OPS {part}")

    def sound_started() -> None:
        sound_queue = queues.sound
        assert sound_queue is not None
        # Push the configured level (applied silently), then the startup
        # cue. Restarts are intentionally not distinguished. Every boot
        # plays STARTUP.
        sound_queue.put(SetVolume(cfg.get_option("sound_volume")))
        sound.request(sound_queue, Earcon.STARTUP)

    script_args: Tuple[Any, ...] = ()
    if script_name:
        script_path = str(utils.pifinder_dir / "scripts" / f"{script_name}.pfs")
        script_args = (script_path, queues.keyboard, queues.keyboard_log)

    # A bad or absent IMU can hold the I2C bus, so the IMU process
    # does not read it. The warning after the start names the part.
    imu_kwargs = {} if capabilities.imu_usable else {"use_sensor": False}

    return [
        ProcessSpec(
            name="GPS",
            label="   GPS",
            target=profile.gps_monitor.gps_monitor,
            args=(queues.gps, queues.console, queues.gps_log),
            after_start=gps_started,
            stop=Stop.TERMINATE,
            stop_label="\tGPS...",
        ),
        ProcessSpec(
            name="Keyboard",
            label="   Keyboard",
            target=getattr(profile.keyboard, "run_keyboard", None),
            args=(queues.keyboard, shared_state, queues.keyboard_log),
            stop=Stop.DRAIN_JOIN,
            stop_label="\tKeyboard...",
            stop_queue=queues.keyboard,
        ),
        ProcessSpec(
            name="Script",
            label=None,
            target=KeyboardInterface.run_script,
            args=script_args,
            enabled=bool(script_name),
            # The script can wait in a sleep; it has no stop message.
            stop=Stop.TERMINATE_JOIN,
            stop_label="\tScript...",
        ),
        ProcessSpec(
            name="Webserver",
            label="   Webserver",
            target=run_web_server,
            args=(
                queues.keyboard,
                queues.ui,
                queues.gps,
                shared_state,
                queues.server_log,
                verbose,
                display_resolution,
            ),
            stop=Stop.JOIN,
            stop_label="\tServer...",
        ),
        ProcessSpec(
            name="Camera",
            label="   Camera",
            target=getattr(profile.camera, "get_images", None),
            args=lambda: (
                shared_state,
                camera_image(),
                solve_image(),
                queues.camera_command,
                queues.console,
                queues.camera_log,
            ),
            after_start=camera_started,
            stop=Stop.JOIN,
            stop_label="\tImaging...",
        ),
        ProcessSpec(
            name="IMU",
            label="   IMU",
            target=profile.imu.imu_monitor,
            args=(shared_state, queues.console, queues.imu_log),
            kwargs=imu_kwargs,
            after_start=imu_started,
            stop=Stop.JOIN,
            stop_label="\tIMU...",
        ),
        # Battery monitor (rev4 BQ25895 only; read-only telemetry)
        ProcessSpec(
            name="Battery",
            label="   Battery",
            target=getattr(profile.battery, "battery_monitor", None),
            args=(shared_state, queues.console, queues.ui, queues.battery_log),
            enabled=capabilities.has_bq25895,
            # Read-only telemetry in a sleep loop: SIGTERM is safe.
            stop=Stop.TERMINATE_JOIN,
            stop_label="\tBattery...",
        ),
        # Sound / earcons (rev4 buzzer only; real hardware only: there is no
        # PWM to drive under -fh, so dev stays silent and the sound queue is
        # None). request() no-ops on the None queue (see PiFinder.sound).
        ProcessSpec(
            name="Sound",
            label="   Sound",
            target=sound.sound_monitor,
            args=lambda: (queues.open_sound(), shared_state, queues.sound_log),
            enabled=capabilities.has_buzzer and profile.platform == "Pi",
            after_start=sound_started,
            # SIGTERM -> the player's finally silences/releases the buzzer.
            stop=Stop.TERMINATE_JOIN,
            stop_label="\tSound...",
        ),
        ProcessSpec(
            name="Solver",
            label="   Solver",
            target=run_solver,
            args=lambda: (
                shared_state,
                queues.solver,
                camera_image(),
                solve_image(),
                queues.console,
                queues.solver_log,
                queues.align_command,
                queues.align_response,
                queues.camera_command,  # For raw SQM capture
                verbose,
            ),
            stop=Stop.JOIN,
            stop_label="\tSolver...",
        ),
        ProcessSpec(
            name="Integrator",
            label="   Integrator",
            target=profile.integrator.integrator,
            args=(
                shared_state,
                queues.solver,
                queues.console,
                queues.integrator_log,
                verbose,
            ),
            kwargs={
                "command_queue": queues.integrator_command,
                "camera_command_queue": queues.camera_command,
                "sky_sim": sky_sim,
            },
            stop=Stop.JOIN,
            stop_label="\tIntegrator...",
        ),
        ProcessSpec(
            name="SkySafariServer",
            label="  POS Server",
            target=run_pos_server,
            args=(shared_state, queues.ui, queues.posserver_log),
            stop=Stop.JOIN,
            stop_label="\tPos Server...",
        ),
        # Mount control (INDI). The process reads its settings from the
        # config, is idle while mount control is off, and applies changed
        # settings on reload_config.
        ProcessSpec(
            name="MountControl",
            label="  Mount Control",
            target=run_mount_control,
            args=(
                queues.mountcontrol,
                queues.console,
                shared_state,
                queues.mountcontrol_log,
            ),
            stop=Stop.EXIT_JOIN,
            stop_label="\tMount Control...",
            stop_queue=queues.mountcontrol,
            exit_message={"type": "exit"},
            exit_timeout=5,
        ),
        # The PiFinder INDI device for INDI clients such as SkySafari 7.
        ProcessSpec(
            name="IndiDevice",
            label="  INDI Device",
            target=run_indi_device,
            args=(shared_state, queues.mountcontrol, queues.ui, queues.indidevice_log),
            stop=Stop.TERMINATE,
            stop_label="\tINDI Device...",
        ),
    ]
