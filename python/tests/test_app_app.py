"""The event loop of the main process (PiFinder.app.app): the handlers that
the App makes, the order of one pass, and the loop. The tests use plain
queues and fakes for the menu manager, the power manager, the display
and the shared state."""

import queue
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from PiFinder.app.app import App, current_ui_snapshot, publish_ui_snapshot
from PiFinder.app.backlight import Backlight
from PiFinder.app import app as app_module
from PiFinder.app.handlers import console as console_module
from PiFinder.app.queues import Queues
from PiFinder.keyboard_interface import KeyboardInterface as K
from PiFinder.ui.base import UIModule

pytestmark = pytest.mark.unit


class FakeLogHelper:
    def get_queue(self):
        return queue.Queue()


class Snapshot:
    def __init__(self, number: int) -> None:
        self.number = number

    def sky_sim(self):
        return None

    def power_state(self):
        return 1

    def mount_status(self):
        return None


@pytest.fixture
def rig(monkeypatch):
    monkeypatch.setattr(console_module, "sleep_for_framerate", Mock())
    queues = Queues.create(FakeLogHelper(), queue.Queue)
    queues.open_sound(queue.Queue)
    frames = iter(range(1, 1000))
    published: list = []
    state_reader = Mock()
    state_reader.read.side_effect = lambda: Snapshot(next(frames))
    shared_state = Mock()
    shared_state.battery.return_value = None
    menu_manager = Mock()
    menu_manager.keep_awake.return_value = False
    menu_manager.stack = [Mock(shows_mount_status=False)]
    power_manager = Mock()
    power_manager.register_activity.return_value = False
    display = Mock()
    backlight = Backlight(display)
    current = {"value": Snapshot(0)}

    def publish(snapshot):
        published.append(snapshot.number)
        current["value"] = snapshot

    app = App(
        platform="Fake",
        queues=queues,
        shared_state=shared_state,
        ui_state=Mock(),
        state_reader=state_reader,
        console=Mock(),
        cfg=Mock(),
        catalogs=Mock(),
        menu_manager=menu_manager,
        power_manager=power_manager,
        backlight=backlight,
        camera_image=Mock(),
        location="location",
        current_snapshot=lambda: current["value"],
        publish_snapshot=publish,
    )
    return SimpleNamespace(
        app=app,
        queues=queues,
        published=published,
        menu_manager=menu_manager,
        power_manager=power_manager,
        display=display,
        shared_state=shared_state,
        backlight=backlight,
    )


def test_the_app_wires_the_handlers(rig):
    app = rig.app
    assert app.pygame_input is None
    assert app.gps.location == "location"
    assert app.ui_commands.location_owner is app.gps
    assert app.ui_commands.ui_queue is rig.queues.ui
    assert app.ui_commands.integrator_queue is rig.queues.integrator_command
    assert app.ui_commands.mount_queue is rig.queues.mountcontrol
    assert app.ui_commands.sound_queue is rig.queues.sound
    assert app.ui_commands.command_queues == rig.queues.command_queues()
    assert app.ui_commands.platform == "Fake"
    assert app.ui_commands.backlight is rig.backlight
    assert app.battery_watch.sound_queue is rig.queues.sound
    assert app.key_dispatcher.keyboard_queue is rig.queues.keyboard
    assert app.key_dispatcher.display_device is rig.display
    assert app.console_handler.console_queue is rig.queues.console
    assert app.gps.gps_queue is rig.queues.gps
    assert app.display_device is rig.display


def test_one_pass_runs_the_handlers_in_order(rig):
    events: list = []
    app = rig.app
    app.pygame_input = Mock(tick=lambda: events.append("pygame"))
    for name in (
        "console_handler",
        "sky_sim_tour",
        "gps",
        "ui_commands",
        "battery_watch",
        "key_dispatcher",
    ):
        setattr(app, name, Mock(tick=lambda name=name: events.append(name)))
    app.publish_snapshot = lambda snapshot: events.append("snapshot")
    rig.menu_manager.update.side_effect = lambda: events.append("menus")
    rig.menu_manager.keep_awake.side_effect = lambda: events.append("keep") or True
    rig.power_manager.update.side_effect = lambda keep_awake: events.append(
        ("power", keep_awake)
    )
    rig.display.tick.side_effect = lambda: events.append("display")
    app.tick()
    assert events == [
        "pygame",
        "console_handler",
        "snapshot",
        "sky_sim_tour",
        "gps",
        "ui_commands",
        "battery_watch",
        "key_dispatcher",
        "menus",
        "keep",
        ("power", True),
        "display",
    ]


def test_a_pass_shows_the_result_of_a_satellite_download(rig, monkeypatch):
    show = Mock()
    monkeypatch.setattr(app_module.sat_groups, "show_next_message", show)
    rig.app.tick()
    show.assert_called_once_with(rig.menu_manager)


def test_a_pass_publishes_one_snapshot(rig):
    rig.app.tick()
    rig.app.tick()
    assert rig.published == [1, 2]


def test_a_pass_takes_the_messages_of_each_queue(rig):
    rig.queues.console.put("one")
    rig.queues.console.put("two")
    rig.queues.ui.put("push_object")
    rig.queues.ui.put("push_object")
    rig.queues.keyboard.put(K.UP)
    rig.queues.keyboard.put(K.DOWN)
    rig.queues.gps.put(("satellites", (1, 2)))
    rig.queues.gps.put(("satellites", (3, 4)))
    rig.app.tick()
    assert rig.queues.console.qsize() == 1
    assert rig.queues.ui.empty()
    assert rig.queues.keyboard.empty()
    assert rig.queues.gps.empty()
    rig.shared_state.set_sats.assert_called_once_with((3, 4))
    assert rig.menu_manager.method_calls[:4] == [
        call.jump_to_label("recent"),
        call.jump_to_label("recent"),
        call.log_key(K.DOWN, False),
        call.key_down(),
    ]
    rig.power_manager.update.assert_called_once_with(keep_awake=False)
    rig.display.tick.assert_called_once_with()


def test_run_loops_until_an_exception(rig):
    passes: list = []

    def tick():
        passes.append(1)
        if len(passes) == 3:
            raise KeyboardInterrupt

    rig.app.tick = tick
    with pytest.raises(KeyboardInterrupt):
        rig.app.run()
    assert len(passes) == 3


def test_the_default_snapshot_functions_use_the_ui_module(monkeypatch):
    monkeypatch.setattr(UIModule, "snapshot", "before")
    assert current_ui_snapshot() == "before"
    publish_ui_snapshot("after")
    assert UIModule.snapshot == "after"
    assert current_ui_snapshot() == "after"
