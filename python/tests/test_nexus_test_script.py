"""scripts/nexus_test.py, the test of a Nexus DSC with a ServoCat, against a
fake mount."""

import builtins
import threading

import pytest

from scripts import nexus_test
from tests.mount_client.lx200_fake import FakeLx200

pytestmark = pytest.mark.unit


class FakeNexus(FakeLx200):
    """The fake mount, aligned after ``syncs_to_align`` syncs."""

    def __init__(self, syncs_to_align: int = 0, **kwargs):
        self.syncs_left = syncs_to_align
        self.stops = 0
        super().__init__(**kwargs)

    def _reply(self, command: str) -> str:
        if command == "GW":
            return "AN0#" if self.syncs_left else "AT2#"
        if command == "CM":
            self.syncs_left = max(0, self.syncs_left - 1)
        if command == "Q":
            self.stops += 1
        return super()._reply(command)


@pytest.fixture
def run(monkeypatch, tmp_path):
    """Run the script with these answers of the user. Returns the log."""
    monkeypatch.setattr(nexus_test, "STILL_S", 1.0)
    monkeypatch.setattr(nexus_test, "POLL_S", 0.05)
    monkeypatch.setattr(nexus_test, "START_TIMEOUT_S", 1.5)
    monkeypatch.setattr(nexus_test, "REPLY_TIMEOUT_S", 0.3)

    def run_script(fake: FakeNexus, answers: list) -> str:
        left = list(answers)

        def answer(_question: str = "") -> str:
            item = left.pop(0)
            if isinstance(item, threading.Event):
                item.wait(20)
                return ""
            return item

        monkeypatch.setattr(builtins, "input", answer)
        host, port = fake.address.split(":")
        log = tmp_path / "log.txt"
        arguments = ["--host", host, "--port", port, "--log", str(log)]
        try:
            assert nexus_test.main(arguments) == 0
        finally:
            fake.close()
        assert not left
        return log.read_text("utf-8")

    return run_script


def _when(event: threading.Event, condition) -> None:
    """Set the event when the condition is true: the user presses ENTER."""

    def wait() -> None:
        while not condition():
            threading.Event().wait(0.02)
        event.set()

    threading.Thread(target=wait, daemon=True).start()


def test_precession_agrees_with_skyfield():
    # Regulus at J2027.0, from Skyfield (mean equator and equinox of date).
    now = nexus_test.precess(nexus_test.Position(152.0930, 11.9672), 2027.0)
    assert now.ra == pytest.approx(152.4534, abs=0.002)
    assert now.dec == pytest.approx(11.8342, abs=0.002)


@pytest.mark.parametrize(
    "text, value",
    [("05:30:00", 5.5), ("05:30.5", 5.508333), ("-00*30:00", -0.5), ("+20*15", 20.25)],
)
def test_coordinates_of_both_precisions(text, value):
    assert nexus_test.parse_sexagesimal(text) == pytest.approx(value, abs=1e-5)


def test_goto_reports_how_far_it_ended(run):
    fake = FakeNexus(stop_error_deg=0.1)
    enter = threading.Event()
    # The mount stands still: the user presses ENTER after the result.
    original = nexus_test.watch_move

    def watch(*arguments):
        original(*arguments)
        threading.Timer(0.3, enter.set).start()

    nexus_test.watch_move, log = watch, ""
    try:
        log = run(fake, ["3", "Betelgeuse", "GO", enter, "north", "0"])
    finally:
        nexus_test.watch_move = original
    assert "RESULT: the goto ended 6.0'" in log
    assert "-> :MS#" in log
    assert fake.stops == 0


def test_enter_stops_the_telescope(run):
    fake = FakeNexus()
    enter = threading.Event()
    _when(enter, fake.moving)
    log = run(fake, ["3", "Vega", "GO", enter, "", "0"])
    assert fake.stops == 1
    assert "after the stop command" in log


def test_no_goto_without_go_or_without_an_alignment(run):
    fake = FakeNexus()
    run(fake, ["3", "Vega", "yes", "0"])
    assert fake.gotos == 0
    fake = FakeNexus(syncs_to_align=2)
    assert "not aligned" in run(fake, ["3", "0"])
    assert fake.gotos == 0


def test_two_syncs_align(run):
    fake = FakeNexus(syncs_to_align=2)
    log = run(fake, ["2", "Rigel", "y", "2", "Capella", "y", "0"])
    assert "aligned before: False, after: False" in log
    assert "aligned before: False, after: True" in log
