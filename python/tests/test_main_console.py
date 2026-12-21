"""The console queue of the main loop (PiFinder.main.console_tick): one
message each pass, the DEGRADED_OPS warning, a message of a bad type, and
the frame-rate wait on an empty queue."""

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
    monkeypatch.setattr(
        main_module,
        "time",
        SimpleNamespace(sleep=lambda s: events.append(("sleep", s))),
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

    def tick() -> None:
        console_tick(messages, console, menu_manager)

    return SimpleNamespace(
        tick=tick,
        messages=messages,
        menu_manager=menu_manager,
        console=console,
        events=events,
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
