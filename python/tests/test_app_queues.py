"""The queues of the main process (PiFinder.app.queues)."""

import queue
from dataclasses import fields

import pytest

from PiFinder.app.queues import Queues

pytestmark = pytest.mark.unit


class FakeLogHelper:
    """Gives numbered log queues and records their order."""

    def __init__(self) -> None:
        self.made: list = []

    def get_queue(self):
        log_queue = queue.Queue()
        self.made.append(log_queue)
        return log_queue


@pytest.fixture
def made():
    log_helper = FakeLogHelper()
    return Queues.create(log_helper, make_queue=queue.Queue), log_helper


def test_each_queue_is_its_own_object(made):
    queues, _log_helper = made
    values = [getattr(queues, f.name) for f in fields(queues) if f.name != "sound"]
    assert len(values) == 22
    assert len({id(v) for v in values}) == 22


def test_the_log_queues_come_from_the_log_helper_in_order(made):
    queues, log_helper = made
    assert log_helper.made == [
        queues.keyboard_log,
        queues.gps_log,
        queues.camera_log,
        queues.solver_log,
        queues.server_log,
        queues.posserver_log,
        queues.integrator_log,
        queues.imu_log,
        queues.battery_log,
        queues.sound_log,
        queues.mountcontrol_log,
        queues.indidevice_log,
    ]


def test_the_sound_queue_is_none_until_it_opens(made):
    queues, _log_helper = made
    assert queues.sound is None
    sound_queue = queues.open_sound(make_queue=queue.Queue)
    assert queues.sound is sound_queue


def test_the_ui_modules_get_the_command_queues_by_name(made):
    queues, _log_helper = made
    assert queues.command_queues() == {
        "camera": queues.camera_command,
        "console": queues.console,
        "ui_queue": queues.ui,
        "align_command": queues.align_command,
        "align_response": queues.align_response,
        "gps": queues.gps,
        "integrator": queues.integrator_command,
        "mountcontrol": queues.mountcontrol,
    }


def test_the_default_queues_are_multiprocessing_queues():
    queues = Queues.create(FakeLogHelper())
    queues.console.put("x")
    assert queues.console.get(timeout=5) == "x"
    assert type(queues.console).__module__ == "multiprocessing.queues"
