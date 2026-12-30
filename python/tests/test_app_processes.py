"""The child processes of the main process (PiFinder.app.processes): the
start order, the console text, the arguments of each process and the
shutdown. The tests use fake processes, so no process starts."""

import queue
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from PiFinder import utils
from PiFinder.app import processes
from PiFinder.app.hardware import HardwareProfile
from PiFinder.app.processes import (
    STOP_ORDER,
    Lazy,
    ProcessSpec,
    Stop,
    Supervisor,
    build_process_specs,
)
from PiFinder.app.queues import Queues
from PiFinder.keyboard_interface import KeyboardInterface
from PiFinder.types.hardware import CHECK_FAULT, HardwareCapabilities
from PiFinder.types.sound import Earcon, PlayEarcon, SetVolume

pytestmark = pytest.mark.unit

START_ORDER = [
    "GPS",
    "Keyboard",
    "Script",
    "Webserver",
    "Camera",
    "IMU",
    "Battery",
    "Sound",
    "Solver",
    "Integrator",
    "SkySafariServer",
    "MountControl",
    "IndiDevice",
]


class Recorder:
    """One list of the events of the fake processes, console and clock."""

    def __init__(self) -> None:
        self.events: list = []
        self.alive: dict = {}
        self.made: dict = {}

    def make_process(self, name, target, args, kwargs):
        self.events.append(("make", name))
        process = FakeProcess(self, name, target, args, kwargs)
        self.made[name] = process
        return process


class FakeProcess:
    def __init__(self, recorder, name, target, args, kwargs) -> None:
        self.recorder = recorder
        self.name = name
        self.target = target
        self.args = args
        self.kwargs = kwargs

    def start(self):
        self.recorder.events.append(("start", self.name))

    def join(self, timeout=None):
        self.recorder.events.append(("join", self.name, timeout))

    def terminate(self):
        self.recorder.events.append(("terminate", self.name))

    def kill(self):
        self.recorder.events.append(("kill", self.name))

    def is_alive(self):
        self.recorder.events.append(("is_alive", self.name))
        return self.recorder.alive.get(self.name, False)


class FakeConsole:
    def __init__(self, recorder) -> None:
        self.recorder = recorder

    def write(self, text):
        self.recorder.events.append(("write", text))

    def update(self):
        self.recorder.events.append(("update",))

    def set_shared_state(self, shared_state):
        self.recorder.events.append(("set_shared_state", shared_state))


class FakeLogHelper:
    def get_queue(self):
        return queue.Queue()


class FakeConfig:
    def get_option(self, name, default=None):
        return {"sound_volume": 40}.get(name, default)


def module(name, function):
    return SimpleNamespace(**{function: Mock(name=f"{name}.{function}")})


def make_profile(platform="Pi", capabilities=None, **changes) -> HardwareProfile:
    values = dict(
        platform=platform,
        display_hardware="ssd1333",
        capabilities=capabilities
        or HardwareCapabilities(has_bq25895=True, has_buzzer=True, is_rev4=True),
        imu=module("imu", "imu_monitor"),
        integrator=module("integrator", "integrator"),
        gps_monitor=module("gps", "gps_monitor"),
        camera=module("camera", "get_images"),
        keyboard=module("keyboard", "run_keyboard"),
        battery=module("battery", "battery_monitor"),
        keypad_pwm_class=None,
    )
    values.update(changes)
    return HardwareProfile(**values)


@pytest.fixture
def rig(monkeypatch):
    recorder = Recorder()
    monkeypatch.setattr(
        processes,
        "time",
        SimpleNamespace(
            sleep=lambda s: recorder.events.append(("sleep", s)),
            monotonic=lambda: 100.0,
        ),
    )
    queues = Queues.create(FakeLogHelper(), make_queue=queue.Queue)
    monkeypatch.setattr(
        queues,
        "open_sound",
        lambda: setattr(queues, "sound", queue.Queue()) or queues.sound,
    )
    shared_state = Mock(name="shared_state")
    image = Mock(name="camera_image")

    def make_image():
        recorder.events.append(("make_image",))
        return image

    camera_image = Lazy(make_image)
    solve_image = Mock(name="solve_image")
    console = FakeConsole(recorder)

    def build(profile=None, **options):
        specs = build_process_specs(
            profile or make_profile(),
            queues,
            shared_state,
            camera_image,
            lambda: solve_image,
            console,
            FakeConfig(),
            (176, 176),
            **options,
        )
        return Supervisor(specs, make_process=recorder.make_process)

    return SimpleNamespace(
        recorder=recorder,
        queues=queues,
        shared_state=shared_state,
        image=image,
        solve_image=solve_image,
        console=console,
        build=build,
    )


def started(recorder) -> list:
    return [event[1] for event in recorder.events if event[0] == "start"]


def test_a_rev4_pi_starts_every_process_in_order(rig):
    supervisor = rig.build(script_name="test")
    supervisor.start_all(rig.console)
    assert started(rig.recorder) == START_ORDER


def test_fake_hardware_starts_no_battery_and_no_sound(rig):
    profile = make_profile(
        platform="Fake",
        capabilities=HardwareCapabilities(has_buzzer=True),
        battery=None,
    )
    rig.build(profile).start_all(rig.console)
    assert started(rig.recorder) == [
        name for name in START_ORDER if name not in ("Script", "Battery", "Sound")
    ]
    assert rig.queues.sound is None


def test_the_fake_battery_starts_the_battery_monitor(rig):
    profile = make_profile(
        platform="Fake",
        capabilities=HardwareCapabilities(
            has_bq25895=True, has_buzzer=True, is_rev4=True
        ),
    )
    rig.build(profile).start_all(rig.console)
    assert "Battery" in started(rig.recorder)
    assert "Sound" not in started(rig.recorder)


def test_the_console_text_comes_before_each_start(rig, caplog):
    caplog.set_level("INFO", logger="main")
    rig.build(script_name="test").start_all(rig.console)
    labels = [event[1] for event in rig.recorder.events if event[0] == "write"]
    assert labels == [
        "   GPS",
        "   Keyboard",
        "   Webserver",
        "   Camera",
        "   IMU",
        "   Battery",
        "   Sound",
        "   Solver",
        "   Integrator",
        "  POS Server",
        "  Mount Control",
        "  INDI Device",
    ]
    assert [r.getMessage() for r in caplog.records if r.name == "main"] == labels
    events = rig.recorder.events
    index = events.index(("write", "   Webserver"))
    assert events[index : index + 4] == [
        ("write", "   Webserver"),
        ("update",),
        ("make", "Webserver"),
        ("start", "Webserver"),
    ]


def test_the_script_process_has_no_console_text(rig):
    rig.build(script_name="test").start_all(rig.console)
    events = rig.recorder.events
    index = events.index(("start", "Keyboard"))
    assert events[index + 1 : index + 3] == [("make", "Script"), ("start", "Script")]


def test_the_arguments_of_each_process(rig):
    profile = make_profile()
    supervisor = rig.build(profile, script_name="test", verbose=True, sky_sim="tour")
    supervisor.start_all(rig.console)
    made = rig.recorder.made
    q = rig.queues
    state = rig.shared_state

    def check(name, target, args, kwargs=None):
        assert made[name].target is target, name
        assert made[name].args == args, name
        assert made[name].kwargs == (kwargs or {}), name

    check("GPS", profile.gps_monitor.gps_monitor, (q.gps, q.console, q.gps_log))
    check(
        "Keyboard", profile.keyboard.run_keyboard, (q.keyboard, state, q.keyboard_log)
    )
    check(
        "Script",
        KeyboardInterface.run_script,
        (
            str(utils.pifinder_dir / "scripts" / "test.pfs"),
            q.keyboard,
            q.keyboard_log,
        ),
    )
    check(
        "Webserver",
        processes.run_web_server,
        (q.keyboard, q.ui, q.gps, state, q.server_log, True, (176, 176)),
    )
    check(
        "Camera",
        profile.camera.get_images,
        (
            state,
            rig.image,
            rig.solve_image,
            q.camera_command,
            q.console,
            q.camera_log,
        ),
    )
    check("IMU", profile.imu.imu_monitor, (state, q.console, q.imu_log))
    check(
        "Battery",
        profile.battery.battery_monitor,
        (state, q.console, q.ui, q.battery_log),
    )
    check("Sound", processes.sound.sound_monitor, (q.sound, state, q.sound_log))
    check(
        "Solver",
        processes.run_solver,
        (
            state,
            q.solver,
            rig.image,
            rig.solve_image,
            q.console,
            q.solver_log,
            q.align_command,
            q.align_response,
            q.camera_command,
            True,
        ),
    )
    check(
        "Integrator",
        profile.integrator.integrator,
        (state, q.solver, q.console, q.integrator_log, True),
        {
            "command_queue": q.integrator_command,
            "camera_command_queue": q.camera_command,
            "sky_sim": "tour",
        },
    )
    check("SkySafariServer", processes.run_pos_server, (state, q.ui, q.posserver_log))
    check(
        "MountControl",
        processes.run_mount_control,
        (q.mountcontrol, q.console, state, q.mountcontrol_log),
    )
    check(
        "IndiDevice",
        processes.run_indi_device,
        (state, q.mountcontrol, q.ui, q.indidevice_log),
    )


def test_the_camera_image_is_made_once_just_before_the_camera_starts(rig):
    rig.build().start_all(rig.console)
    events = rig.recorder.events
    assert events.count(("make_image",)) == 1
    index = events.index(("make_image",))
    assert events[index - 2 : index + 3] == [
        ("write", "   Camera"),
        ("update",),
        ("make_image",),
        ("make", "Camera"),
        ("start", "Camera"),
    ]


def test_the_camera_start_waits_one_second(rig):
    rig.build().start_all(rig.console)
    events = rig.recorder.events
    index = events.index(("start", "Camera"))
    assert events[index + 1 : index + 3] == [("sleep", 1), ("write", "   IMU")]


def test_the_gps_start_gives_the_console_the_shared_state(rig):
    rig.build().start_all(rig.console)
    events = rig.recorder.events
    index = events.index(("start", "GPS"))
    assert events[index + 1] == ("set_shared_state", rig.shared_state)


def test_a_good_imu_reads_its_sensor(rig):
    rig.build().start_all(rig.console)
    assert rig.recorder.made["IMU"].kwargs == {}
    assert rig.queues.console.empty()


def test_a_faulty_imu_does_not_read_its_sensor_and_warns(rig):
    profile = make_profile(
        capabilities=HardwareCapabilities(
            imu_check=CHECK_FAULT, charger_check=CHECK_FAULT
        )
    )
    supervisor = rig.build(profile)
    supervisor.start_all(rig.console)
    assert rig.recorder.made["IMU"].kwargs == {"use_sensor": False}
    assert rig.queues.console.get_nowait() == "DEGRADED_OPS IMU"
    assert rig.queues.console.get_nowait() == "DEGRADED_OPS BATT"


def test_the_sound_start_sets_the_volume_then_plays_the_startup_cue(rig):
    rig.build().start_all(rig.console)
    sound_queue = rig.queues.sound
    assert rig.recorder.made["Sound"].args[0] is sound_queue
    assert sound_queue.get_nowait() == SetVolume(40)
    startup = sound_queue.get_nowait()
    assert isinstance(startup, PlayEarcon)
    assert startup.earcon == Earcon.STARTUP


def test_a_missing_camera_module_stops_the_start_at_the_camera(rig):
    supervisor = rig.build(make_profile(camera=None))
    with pytest.raises(RuntimeError, match="Camera"):
        supervisor.start_all(rig.console)
    assert started(rig.recorder) == ["GPS", "Keyboard", "Webserver"]
    assert ("make_image",) in rig.recorder.events


def test_a_missing_keyboard_module_stops_the_start_at_the_keyboard(rig):
    supervisor = rig.build(make_profile(keyboard=None))
    with pytest.raises(RuntimeError, match="Keyboard"):
        supervisor.start_all(rig.console)
    assert started(rig.recorder) == ["GPS"]


def stops(recorder) -> list:
    """The events after the last start."""
    events = recorder.events
    last_start = max(i for i, event in enumerate(events) if event[0] == "start")
    return events[last_start + 1 :]


def test_the_shutdown_order_and_style(rig, caplog):
    supervisor = rig.build(script_name="test")
    supervisor.start_all(rig.console)
    rig.queues.keyboard.put(1)
    rig.queues.keyboard.put(2)
    caplog.clear()
    caplog.set_level("INFO", logger="main")
    supervisor.stop_all()
    assert stops(rig.recorder) == [
        ("terminate", "Script"),
        ("join", "Script", None),
        ("join", "Keyboard", None),
        ("join", "Webserver", None),
        ("join", "SkySafariServer", None),
        ("join", "MountControl", 5),
        ("is_alive", "MountControl"),
        ("terminate", "IndiDevice"),
        ("terminate", "GPS"),
        ("join", "Camera", None),
        ("join", "IMU", None),
        ("terminate", "Battery"),
        ("join", "Battery", None),
        ("join", "Integrator", None),
        ("join", "Solver", None),
        ("terminate", "Sound"),
        ("join", "Sound", None),
    ]
    assert [r.getMessage() for r in caplog.records if r.name == "main"] == [
        "\tScript...",
        "\tKeyboard...",
        "\tServer...",
        "\tPos Server...",
        "\tMount Control...",
        "\tINDI Device...",
        "\tGPS...",
        "\tImaging...",
        "\tIMU...",
        "\tBattery...",
        "\tIntegrator...",
        "\tSolver...",
        "\tSound...",
    ]
    # The keyboard queue is empty before the join, and the mount process
    # got its exit message.
    assert rig.queues.keyboard.empty()
    assert rig.queues.mountcontrol.get_nowait() == {"type": "exit"}


def test_a_mount_process_that_does_not_exit_is_terminated(rig):
    supervisor = rig.build()
    supervisor.start_all(rig.console)
    rig.recorder.alive["MountControl"] = True
    supervisor.stop_all()
    events = stops(rig.recorder)
    index = events.index(("join", "MountControl", 5))
    assert events[index : index + 4] == [
        ("join", "MountControl", 5),
        ("is_alive", "MountControl"),
        ("terminate", "MountControl"),
        ("join", "MountControl", None),
    ]


def test_without_sound_the_shutdown_skips_it(rig, caplog):
    profile = make_profile(platform="Fake")
    supervisor = rig.build(profile)
    supervisor.start_all(rig.console)
    caplog.set_level("INFO", logger="main")
    supervisor.stop_all()
    assert "\tSound..." not in caplog.text
    assert "Sound" not in {event[1] for event in stops(rig.recorder)}


def test_each_stopped_process_is_in_the_stop_order(rig):
    specs = rig.build(script_name="test").specs
    assert [spec.name for spec in specs] == START_ORDER
    stopped = {spec.name for spec in specs if spec.stop is not None}
    assert stopped == set(STOP_ORDER)


def test_a_disabled_spec_does_not_start():
    recorder = Recorder()
    supervisor = Supervisor(
        [ProcessSpec(name="X", label="x", target=print, enabled=False)],
        make_process=recorder.make_process,
    )
    supervisor.start_all(FakeConsole(recorder))
    assert recorder.events == []
    supervisor.stop_all()
    assert recorder.events == []


def test_stop_styles():
    recorder = Recorder()
    drain = queue.Queue()
    drain.put("key")
    specs = [
        ProcessSpec(name="A", label=None, target=print, stop=Stop.JOIN),
        ProcessSpec(name="B", label=None, target=print, stop=Stop.TERMINATE),
        ProcessSpec(name="C", label=None, target=print, stop=Stop.TERMINATE_JOIN),
        ProcessSpec(
            name="D", label=None, target=print, stop=Stop.DRAIN_JOIN, stop_queue=drain
        ),
    ]
    supervisor = Supervisor(
        specs, stop_order="DCBA", make_process=recorder.make_process
    )
    supervisor.start_all(FakeConsole(recorder))
    recorder.events.clear()
    supervisor.stop_all()
    assert recorder.events == [
        ("join", "D", None),
        ("terminate", "C"),
        ("join", "C", None),
        ("terminate", "B"),
        ("join", "A", None),
    ]
    assert drain.empty()


def test_lazy_makes_its_value_once():
    calls = []
    lazy = Lazy(lambda: calls.append(1) or len(calls))
    assert lazy() == 1
    assert lazy() == 1
    assert calls == [1]


@pytest.mark.parametrize("module", ["PiFinder.main", "PiFinder.app.app"])
def test_the_main_process_does_not_load_the_child_modules(module):
    code = (
        f"import sys, {module}\n"
        "names = ['PiFinder.server', 'PiFinder.solver',"
        " 'PiFinder.telescope_server.lx200', 'PiFinder.mount_client.control_indi',"
        " 'PiFinder.telescope_server.indi_device', 'tetra3', 'grpc', 'flask']\n"
        "print([n for n in names if n in sys.modules])\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    assert result.stdout.strip().splitlines()[-1] == "[]"


def test_a_fault_after_the_start_terminates_the_running_processes(rig):
    supervisor = rig.build(make_profile(camera=None))
    rig.recorder.alive.update({"GPS": True, "Webserver": True})
    with pytest.raises(RuntimeError, match="Camera"):
        with supervisor.terminate_on_error():
            supervisor.start_all(rig.console)
    process_calls = ("is_alive", "terminate", "join", "kill")
    assert [e for e in stops(rig.recorder) if e[0] in process_calls] == [
        ("is_alive", "GPS"),
        ("is_alive", "Keyboard"),
        ("is_alive", "Webserver"),
        ("terminate", "GPS"),
        ("terminate", "Webserver"),
        ("join", "GPS", 5.0),
        ("join", "Webserver", 5.0),
        ("is_alive", "GPS"),
        ("kill", "GPS"),
        ("join", "GPS", None),
        ("is_alive", "Webserver"),
        ("kill", "Webserver"),
        ("join", "Webserver", None),
    ]


@pytest.mark.parametrize("stop", [KeyboardInterrupt, SystemExit])
def test_a_stop_does_not_terminate_the_processes(rig, stop):
    supervisor = rig.build()
    supervisor.start_all(rig.console)
    rig.recorder.events.clear()
    with pytest.raises(stop):
        with supervisor.terminate_on_error():
            raise stop
    assert rig.recorder.events == []


def test_terminate_all_waits_for_all_processes_at_most_the_timeout(monkeypatch):
    recorder = Recorder()
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(processes, "time", SimpleNamespace(monotonic=lambda: clock.now))

    class SlowProcess(FakeProcess):
        def join(self, timeout=None):
            super().join(timeout)
            clock.now += 3.0

    supervisor = Supervisor([], make_process=recorder.make_process)
    for name in ("A", "B", "C"):
        supervisor.processes[name] = SlowProcess(recorder, name, None, (), {})
        recorder.alive[name] = True
    supervisor.terminate_all(timeout=5.0)
    joins = [e for e in recorder.events if e[0] == "join" and e[2] is not None]
    assert joins == [("join", "A", 5.0), ("join", "B", 2.0), ("join", "C", 0.0)]
