"""The console queue of the main loop (PiFinder.app.handlers.console): one
message each pass, the status messages, the DEGRADED_OPS warning and the
hold after it, and the frame-rate wait on an empty queue."""

import queue
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from PiFinder.app.handlers import console as console_module
from PiFinder.app.handlers.console import ConsoleHandler

pytestmark = pytest.mark.unit


@pytest.fixture
def rig(monkeypatch):
    events: list = []
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(
        console_module,
        "time",
        SimpleNamespace(
            sleep=lambda s: events.append(("sleep", s)),
            monotonic=lambda: clock.now,
        ),
    )
    monkeypatch.setattr(
        console_module,
        "sleep_for_framerate",
        lambda snapshot: events.append(("framerate", snapshot)),
    )
    messages: queue.Queue = queue.Queue()
    menu_manager = Mock()
    menu_manager.stack = [Mock(shows_mount_status=False)]
    console = Mock()
    snapshot = {"value": "frame-1"}
    handler = ConsoleHandler(messages, menu_manager, console, lambda: snapshot["value"])
    return SimpleNamespace(
        handler=handler,
        messages=messages,
        menu_manager=menu_manager,
        console=console,
        events=events,
        snapshot=snapshot,
        clock=clock,
    )


def test_plain_text_goes_to_the_console(rig):
    rig.messages.put("   GPS")
    rig.handler.tick()
    rig.console.write.assert_called_once_with("   GPS")
    rig.menu_manager.message.assert_not_called()
    assert rig.events == []


def test_one_message_each_pass(rig):
    rig.messages.put("one")
    rig.messages.put("two")
    rig.handler.tick()
    rig.console.write.assert_called_once_with("one")
    assert rig.messages.qsize() == 1


@pytest.mark.parametrize("message", [["WARNING", "Goto failed!"], ("MOUNT", "Slew")])
def test_a_list_or_tuple_is_a_status_message(rig, message):
    rig.messages.put(message)
    rig.handler.tick()
    rig.console.write.assert_called_once_with(f"{message[0]}: {message[1]}")
    assert rig.menu_manager.message.call_count == 1


def test_degraded_ops_shows_the_warning_without_a_wait(rig):
    rig.messages.put("DEGRADED_OPS IMU")
    rig.handler.tick()
    rig.menu_manager.message.assert_called_once_with("IMU fault\nCheck Status", 5)
    assert rig.events == []
    rig.console.write.assert_not_called()


def test_the_next_message_waits_until_the_degraded_warning_ends(rig):
    # Each part shows for DEGRADED_SECONDS, and the loop runs meanwhile.
    rig.messages.put("DEGRADED_OPS IMU")
    rig.messages.put("DEGRADED_OPS BATT")
    rig.handler.tick()
    rig.clock.now += console_module.DEGRADED_SECONDS - 0.1
    rig.handler.tick()
    assert rig.menu_manager.message.call_count == 1
    assert rig.messages.qsize() == 1
    assert rig.events == [("framerate", "frame-1")]
    rig.clock.now += 0.1
    rig.handler.tick()
    assert rig.menu_manager.message.call_args_list[-1].args == (
        "Battery fault\nCheck Status",
        5,
    )


def test_an_empty_queue_waits_for_the_frame_rate_with_the_current_snapshot(rig):
    rig.handler.tick()
    rig.snapshot["value"] = "frame-2"
    rig.handler.tick()
    assert rig.events == [("framerate", "frame-1"), ("framerate", "frame-2")]
    rig.console.write.assert_not_called()


@pytest.mark.parametrize("message", [7, None, b"bytes", ["WARNING"], ()])
def test_a_bad_message_is_logged_and_skipped(rig, caplog, message):
    rig.messages.put(message)
    rig.messages.put("next")
    rig.handler.tick()
    assert "Skipped a console message" in caplog.text
    rig.menu_manager.message.assert_not_called()
    rig.console.write.assert_not_called()
    rig.handler.tick()
    rig.console.write.assert_called_once_with("next")
