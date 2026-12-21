"""The console queue of the main loop (PiFinder.main.console_tick): one
message each pass, the DEGRADED_OPS warning and the hold after it, a
message of a bad type, and the frame-rate wait on an empty queue."""

import queue
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from PiFinder import main as main_module
from PiFinder.main import console_tick

pytestmark = pytest.mark.unit


@pytest.fixture
def rig(monkeypatch):
    events: list = []
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(
        main_module,
        "time",
        SimpleNamespace(
            sleep=lambda s: events.append(("sleep", s)),
            monotonic=lambda: clock.now,
        ),
    )
    monkeypatch.setattr(
        main_module,
        "sleep_for_framerate",
        lambda snapshot: events.append(("framerate", snapshot)),
    )
    monkeypatch.setattr(main_module.UIModule, "snapshot", "frame-1")
    messages: queue.Queue = queue.Queue()
    menu_manager = Mock()
    console = Mock()
    # The time.monotonic() at which a DEGRADED_OPS warning ends.
    hold = SimpleNamespace(until=0.0)

    def tick() -> None:
        hold.until = console_tick(messages, console, menu_manager, hold.until)

    return SimpleNamespace(
        tick=tick,
        messages=messages,
        menu_manager=menu_manager,
        console=console,
        events=events,
        clock=clock,
    )


def test_plain_text_goes_to_the_console(rig):
    rig.messages.put("   GPS")
    rig.tick()
    rig.console.write.assert_called_once_with("   GPS")
    rig.menu_manager.message.assert_not_called()
    assert rig.events == []


def test_one_message_each_pass(rig):
    rig.messages.put("one")
    rig.messages.put("two")
    rig.tick()
    rig.console.write.assert_called_once_with("one")
    assert rig.messages.qsize() == 1


def test_degraded_ops_shows_the_warning_without_a_wait(rig):
    rig.messages.put("DEGRADED_OPS IMU")
    rig.tick()
    rig.menu_manager.message.assert_called_once_with("IMU fault\nCheck Status", 5)
    assert rig.events == []
    rig.console.write.assert_not_called()


def test_the_next_message_waits_until_the_degraded_warning_ends(rig):
    # Each part shows for DEGRADED_SECONDS, and the loop runs meanwhile.
    rig.messages.put("DEGRADED_OPS IMU")
    rig.messages.put("DEGRADED_OPS BATT")
    rig.tick()
    rig.clock.now += main_module.DEGRADED_SECONDS - 0.1
    rig.tick()
    assert rig.menu_manager.message.call_count == 1
    assert rig.messages.qsize() == 1
    assert rig.events == [("framerate", "frame-1")]
    rig.clock.now += 0.1
    rig.tick()
    assert rig.menu_manager.message.call_args_list[-1].args == (
        "Battery fault\nCheck Status",
        5,
    )


def test_an_empty_queue_waits_for_the_frame_rate(rig):
    rig.tick()
    assert rig.events == [("framerate", "frame-1")]
    rig.console.write.assert_not_called()


@pytest.mark.parametrize("message", [7, None, b"bytes", ["WARNING"], ()])
def test_a_bad_message_is_logged_and_skipped(rig, caplog, message):
    rig.messages.put(message)
    rig.messages.put("next")
    rig.tick()
    assert "Skipped a console message" in caplog.text
    rig.menu_manager.message.assert_not_called()
    rig.console.write.assert_not_called()
    rig.tick()
    rig.console.write.assert_called_once_with("next")
