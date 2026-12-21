"""The stop of the child processes after a fault in the main process
(PiFinder.main.terminate_on_error and terminate_all)."""

from types import SimpleNamespace

import pytest

from PiFinder import main as main_module

pytestmark = pytest.mark.unit


class FakeProcess:
    def __init__(self, events: list, name: str, alive: bool = True) -> None:
        self.events = events
        self.name = name
        self.alive = alive

    def is_alive(self) -> bool:
        self.events.append(("is_alive", self.name))
        return self.alive

    def terminate(self) -> None:
        self.events.append(("terminate", self.name))

    def kill(self) -> None:
        self.events.append(("kill", self.name))

    def join(self, timeout=None) -> None:
        self.events.append(("join", self.name, timeout))


@pytest.fixture
def clock(monkeypatch):
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(
        main_module, "time", SimpleNamespace(monotonic=lambda: clock.now)
    )
    return clock


def test_a_fault_terminates_the_running_processes(clock, caplog):
    events: list = []
    processes = [
        FakeProcess(events, "GPS"),
        FakeProcess(events, "Keyboard", alive=False),
        FakeProcess(events, "Webserver"),
    ]
    with pytest.raises(RuntimeError, match="Camera"):
        with main_module.terminate_on_error(processes):
            raise RuntimeError("No module for the Camera process")
    assert events == [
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
    assert "Fault in the main process: stopping the child processes" in caplog.text


def test_a_process_started_in_the_block_is_terminated(clock):
    # main() adds each process to the list just after its start.
    events: list = []
    processes: list = []
    with pytest.raises(ValueError):
        with main_module.terminate_on_error(processes):
            processes.append(FakeProcess(events, "GPS"))
            raise ValueError
    assert ("terminate", "GPS") in events


@pytest.mark.parametrize("stop", [KeyboardInterrupt, SystemExit])
def test_a_stop_does_not_terminate_the_processes(clock, stop):
    events: list = []
    with pytest.raises(stop):
        with main_module.terminate_on_error([FakeProcess(events, "GPS")]):
            raise stop
    assert events == []


def test_terminate_all_waits_for_all_processes_at_most_the_timeout(clock):
    events: list = []

    class SlowProcess(FakeProcess):
        def join(self, timeout=None):
            super().join(timeout)
            clock.now += 3.0

    processes = [SlowProcess(events, name) for name in ("A", "B", "C")]
    main_module.terminate_all(processes, timeout=5.0)
    joins = [e for e in events if e[0] == "join" and e[2] is not None]
    assert joins == [("join", "A", 5.0), ("join", "B", 2.0), ("join", "C", 0.0)]


class RecordingQueue:
    def __init__(self, events: list, items: list) -> None:
        self.events = events
        self.items = items

    def get(self, block=True):
        if not self.items:
            raise main_module.queue.Empty
        self.events.append(("get", "keyboard queue"))
        return self.items.pop(0)


def test_the_shutdown_order_and_style(caplog):
    caplog.set_level("INFO", logger="main")
    events: list = []
    # The start order of main().
    names = [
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
    ]
    processes = [FakeProcess(events, name) for name in names]
    main_module.stop_child_processes(processes, RecordingQueue(events, [5]))
    assert events == [
        ("terminate", "Script"),
        ("join", "Script", None),
        ("get", "keyboard queue"),
        ("join", "Keyboard", None),
        ("join", "Webserver", None),
        ("join", "SkySafariServer", None),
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
        "\tGPS...",
        "\tImaging...",
        "\tIMU...",
        "\tBattery...",
        "\tIntegrator...",
        "\tSolver...",
        "\tSound...",
    ]


def test_a_process_that_did_not_start_is_skipped(caplog):
    caplog.set_level("INFO", logger="main")
    events: list = []
    processes = [FakeProcess(events, "GPS"), FakeProcess(events, "Solver")]
    main_module.stop_child_processes(processes, RecordingQueue(events, []))
    assert events == [("terminate", "GPS"), ("join", "Solver", None)]
    assert [r.getMessage() for r in caplog.records if r.name == "main"] == [
        "\tGPS...",
        "\tSolver...",
    ]
