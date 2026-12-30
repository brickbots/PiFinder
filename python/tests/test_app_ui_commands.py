"""The ui queue of the main loop (PiFinder.app.handlers.ui_commands): the
commands of each pass, the string commands, the tuple commands of the sky
simulator page, the shutdown chokepoint and the commands that do nothing.
forward_dev_command has its tests in test_server_dev."""

import queue
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from PiFinder.app.handlers import ui_commands as ui_module
from PiFinder.app.handlers.ui_commands import MOUNT_UI_COMMANDS, UiCommands
from PiFinder.types.sound import Earcon, PlayEarcon, SetVolume

pytestmark = pytest.mark.unit


class FakeConfig:
    def __init__(self, **options) -> None:
        self.options = dict(options)
        self.loaded = 0

    def get_option(self, name, default=None):
        return self.options.get(name, default)

    def set_option(self, name, value):
        self.options[name] = value

    def load_config(self):
        self.loaded += 1

    def active_target_pixel(self):
        return (256, 256)


def queued(q: queue.Queue) -> list:
    items = []
    while not q.empty():
        items.append(q.get_nowait())
    return items


@pytest.fixture
def rig(monkeypatch):
    events: list = []
    monkeypatch.setattr(
        ui_module,
        "time",
        SimpleNamespace(sleep=lambda s: events.append(("sleep", s))),
    )
    sys_utils = Mock()
    monkeypatch.setattr(ui_module.utils, "get_sys_utils", lambda: sys_utils)
    test_mode_calls: list = []
    monkeypatch.setattr(
        ui_module,
        "apply_test_mode_gps",
        lambda shared_state, location, console: test_mode_calls.append(location),
    )
    ui_queue: queue.Queue = queue.Queue()
    integrator: queue.Queue = queue.Queue()
    mount: queue.Queue = queue.Queue()
    sound: queue.Queue = queue.Queue()
    cfg = FakeConfig(sound_volume=40, goto_name_lookup=True)
    owner = SimpleNamespace(location="location-1")
    deps = dict(
        ui_queue=ui_queue,
        integrator_queue=integrator,
        mount_queue=mount,
        sound_queue=sound,
        command_queues={"ui_queue": ui_queue},
        shared_state=Mock(),
        ui_state=Mock(),
        cfg=cfg,
        console=Mock(),
        menu_manager=Mock(),
        catalogs=Mock(),
        backlight=Mock(),
        location_owner=owner,
        platform="Pi",
    )
    return SimpleNamespace(
        make=lambda **changes: UiCommands(**{**deps, **changes}),
        handler=UiCommands(**deps),
        events=events,
        sys_utils=sys_utils,
        test_mode_calls=test_mode_calls,
        owner=owner,
        **deps,
    )


def send(rig, command, handler=None):
    rig.ui_queue.put(command)
    (handler or rig.handler).tick()


def test_the_string_commands_are_in_the_table(rig):
    assert sorted(rig.handler.commands) == sorted(
        [
            "set_brightness",
            "push_object",
            "reload_config",
            "test_mode",
            "set_volume",
            "play_shutdown_sound",
            "low_battery_shutdown",
            *MOUNT_UI_COMMANDS,
        ]
    )
    assert sorted(rig.handler.tuple_commands) == [
        "align_on_radec",
        "load_obslist",
        "push_target",
    ]


def test_a_pass_runs_the_commands_that_are_in_the_queue(rig):
    for _ in range(3):
        rig.ui_queue.put("push_object")
    rig.handler.tick()
    assert rig.menu_manager.jump_to_label.call_count == 3
    assert rig.ui_queue.empty()


def test_a_pass_runs_at_most_a_limit_of_commands(rig):
    for _ in range(ui_module.MAX_COMMANDS_EACH_PASS + 2):
        rig.ui_queue.put("push_object")
    rig.handler.tick()
    assert rig.menu_manager.jump_to_label.call_count == (
        ui_module.MAX_COMMANDS_EACH_PASS
    )
    assert rig.ui_queue.qsize() == 2


def test_a_command_that_a_command_puts_runs_on_the_next_pass(rig):
    # The final low battery warning shows on one frame before the shutdown.
    rig.ui_queue.put("low_battery_shutdown")
    rig.handler.tick()
    rig.sys_utils.shutdown.assert_not_called()
    assert queued(rig.ui_queue) == ["play_shutdown_sound"]


def test_an_empty_queue_does_nothing(rig):
    rig.handler.tick()
    assert rig.menu_manager.mock_calls == []


@pytest.mark.parametrize("command", ["unknown", 7, None, ""])
def test_an_unknown_command_does_nothing(rig, command):
    send(rig, command)
    assert rig.menu_manager.mock_calls == []
    assert rig.shared_state.mock_calls == []
    assert rig.mount_queue.empty()


@pytest.mark.parametrize(
    "command",
    [["set_brightness"], {"type": "x"}, (), ("unknown", 1, 2), ({"a": 1}, 1, 2)],
)
def test_a_bad_command_is_logged_and_skipped(rig, caplog, command):
    rig.ui_queue.put(command)
    rig.ui_queue.put("push_object")
    rig.handler.tick()
    assert "Skipped a ui command" in caplog.text
    rig.menu_manager.jump_to_label.assert_called_once_with("recent")
    assert rig.integrator_queue.empty() and rig.mount_queue.empty()


def test_set_brightness_applies_the_user_level(rig):
    send(rig, "set_brightness")
    rig.backlight.apply.assert_called_once_with(rig.cfg)


def test_push_object_shows_the_recent_list(rig):
    send(rig, "push_object")
    rig.menu_manager.jump_to_label.assert_called_once_with("recent")


@pytest.mark.parametrize("command, mount_type", sorted(MOUNT_UI_COMMANDS.items()))
def test_park_and_unpark_go_to_the_mount(rig, command, mount_type):
    send(rig, command)
    assert queued(rig.mount_queue) == [{"type": mount_type}]


def test_reload_config(rig):
    send(rig, "reload_config")
    assert rig.cfg.loaded == 1
    assert queued(rig.mount_queue) == [{"type": "reload_config"}]
    rig.shared_state.set_target_pixel.assert_called_once_with((256, 256))


def test_test_mode_on_uses_the_location_of_its_owner(rig):
    rig.owner.location = "location-2"
    send(rig, "test_mode")
    assert rig.cfg.options["test_mode"] is True
    rig.shared_state.set_test_mode.assert_called_once_with(True)
    assert rig.test_mode_calls == ["location-2"]
    rig.menu_manager.message.assert_called_once_with("Test Mode ON\nfake cam+GPS", 2)


def test_test_mode_off(rig):
    rig.cfg.options["test_mode"] = True
    send(rig, "test_mode")
    assert rig.cfg.options["test_mode"] is False
    rig.shared_state.set_test_mode.assert_called_once_with(False)
    assert rig.test_mode_calls == []
    rig.menu_manager.message.assert_called_once_with("Test Mode\nOFF", 2)


def test_set_volume_sends_the_level(rig):
    send(rig, "set_volume")
    assert queued(rig.sound_queue) == [SetVolume(40)]


def test_set_volume_without_a_sound_process_does_nothing(rig):
    send(rig, "set_volume", rig.make(sound_queue=None))
    assert rig.sound_queue.empty()


def test_the_shutdown_sound_plays_and_waits_before_the_shutdown(rig):
    rig.sys_utils.shutdown.side_effect = lambda: rig.events.append("shutdown")
    send(rig, "play_shutdown_sound")
    (cue,) = queued(rig.sound_queue)
    assert isinstance(cue, PlayEarcon) and cue.earcon is Earcon.SHUTDOWN
    wait = ui_module.sound.total_duration_ms(Earcon.SHUTDOWN) / 1000.0 + 0.5
    assert rig.events == [("sleep", wait), "shutdown"]


def test_the_shutdown_happens_without_a_sound_process(rig):
    send(rig, "play_shutdown_sound", rig.make(sound_queue=None))
    rig.sys_utils.shutdown.assert_called_once_with()
    assert rig.events == []


def test_low_battery_on_a_pi_routes_to_the_shutdown_chokepoint(rig, caplog):
    send(rig, "low_battery_shutdown")
    rig.console.write.assert_called_once_with("Low battery: shutting down")
    rig.menu_manager.message.assert_called_once_with("Low battery\nShutting down", 10)
    assert queued(rig.ui_queue) == ["play_shutdown_sound"]
    assert "Low battery: shutting down (ADC blind floor)" in caplog.text
    rig.sys_utils.shutdown.assert_not_called()


def test_low_battery_on_fake_hardware_does_not_shut_down(rig, caplog):
    send(rig, "low_battery_shutdown", rig.make(platform="Fake"))
    assert rig.ui_queue.empty()
    assert "Fake hardware platform: skipping OS shutdown" in caplog.text


def test_load_obslist_opens_the_list(rig, monkeypatch):
    opened: list = []
    monkeypatch.setattr(
        ui_module, "open_observing_list", lambda *args: opened.append(args)
    )
    send(rig, ("load_obslist", "/tmp/tour.skylist"))
    assert opened == [
        (
            "/tmp/tour.skylist",
            rig.catalogs,
            rig.ui_state,
            rig.menu_manager.message,
            rig.menu_manager.add_to_stack,
        )
    ]


def test_a_tuple_goes_to_the_dev_commands(rig):
    send(rig, ("sky_sim_start", {"name": "clouds"}))
    send(rig, ("mount_stop", None))
    send(rig, ({"not": "hashable"}, None))
    assert queued(rig.integrator_queue) == [("sky_sim_start", {"name": "clouds"})]
    assert queued(rig.mount_queue) == [{"type": "stop_movement"}]


def test_a_goto_tuple_shows_the_target(rig, monkeypatch):
    # The shape that the LX200 server and the INDI device put.
    monkeypatch.setattr(
        ui_module.goto_target,
        "target_object",
        lambda *args, lookup: SimpleNamespace(display_name="M 42"),
    )
    send(rig, ("push_target", 83.8, -5.4))
    recent = rig.shared_state.ui_state.return_value
    assert recent.add_recent.call_args.args[0].display_name == "M 42"
    rig.menu_manager.jump_to_label.assert_called_once_with("recent")
    assert rig.integrator_queue.empty() and rig.mount_queue.empty()


def test_an_align_tuple_aligns(rig, monkeypatch):
    # The shape that the INDI device puts.
    sent: list = []
    monkeypatch.setattr(ui_module, "align_on_radec", lambda *args: sent.append(args))
    send(rig, ("align_on_radec", 83.8, -5.4))
    assert sent == [(83.8, -5.4, rig.command_queues, rig.cfg, rig.shared_state)]
    assert rig.integrator_queue.empty() and rig.mount_queue.empty()


def test_push_target_shows_the_object_at_the_position(rig, monkeypatch):
    made: list = []

    def target_object(catalogs, ra, dec, sequence, lookup):
        made.append((catalogs, ra, dec, sequence, lookup))
        return SimpleNamespace(display_name=f"Pushed {sequence}")

    monkeypatch.setattr(ui_module.goto_target, "target_object", target_object)
    rig.handler.push_target(("push_target", 10.0, 20.0))
    rig.handler.push_target(("push_target", 11.0, 21.0))
    assert made == [
        (rig.catalogs, 10.0, 20.0, 1, True),
        (rig.catalogs, 11.0, 21.0, 2, True),
    ]
    assert rig.handler.push_sequence == 2
    recent = rig.shared_state.ui_state.return_value
    assert recent.add_recent.call_args_list[-1].args[0].display_name == "Pushed 2"
    recent.set_new_pushto.assert_called_with(True)
    rig.menu_manager.jump_to_label.assert_called_with("recent")


@pytest.mark.parametrize(
    "aligned, message",
    [(True, call("Aligned!", 1)), (False, call("Alignment failed", 2))],
)
def test_align_shows_the_result(rig, monkeypatch, aligned, message):
    sent: list = []

    def align(ra, dec, command_queues, cfg, shared_state):
        sent.append((ra, dec, command_queues, cfg, shared_state))
        return aligned

    monkeypatch.setattr(ui_module, "align_on_radec", align)
    rig.handler.align(("align_on_radec", 10.0, 20.0))
    assert sent == [(10.0, 20.0, rig.command_queues, rig.cfg, rig.shared_state)]
    assert rig.menu_manager.message.call_args_list == [message]
