"""The ui queue of the main loop (PiFinder.main.take_ui_commands): the
commands that one pass runs."""

import queue

import pytest

from PiFinder import main as main_module

pytestmark = pytest.mark.unit


def filled(count: int) -> queue.Queue:
    ui_queue: queue.Queue = queue.Queue()
    for i in range(count):
        ui_queue.put(f"command {i}")
    return ui_queue


def test_a_pass_takes_the_commands_that_are_in_the_queue():
    ui_queue = filled(3)
    assert main_module.take_ui_commands(ui_queue) == [
        "command 0",
        "command 1",
        "command 2",
    ]
    assert ui_queue.empty()


def test_a_pass_takes_at_most_a_limit_of_commands():
    ui_queue = filled(main_module.MAX_COMMANDS_EACH_PASS + 2)
    commands = main_module.take_ui_commands(ui_queue)
    assert len(commands) == main_module.MAX_COMMANDS_EACH_PASS
    assert ui_queue.qsize() == 2


def test_an_empty_queue_gives_no_command():
    assert main_module.take_ui_commands(queue.Queue()) == []


def test_a_command_that_a_command_puts_runs_on_the_next_pass():
    # The final low battery warning shows on one frame before the shutdown.
    ui_queue = filled(1)
    for _ in main_module.take_ui_commands(ui_queue):
        ui_queue.put("play_shutdown_sound")
    assert main_module.take_ui_commands(ui_queue) == ["play_shutdown_sound"]
