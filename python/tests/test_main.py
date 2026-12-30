"""The entry point of the main process (PiFinder.main): the imports and the
order of the first startup steps."""

import queue
from types import SimpleNamespace

import pytest

from PiFinder import main as main_module


@pytest.mark.smoke
def test_smoke():
    """
    If we get here, all the imports in main work
    """
    assert True


class StopStartup(Exception):
    """Ends main() at the display, after the first startup steps."""


class FakeLogHelper:
    def __init__(self, events: list) -> None:
        self.events = events

    def get_queue(self) -> queue.Queue:
        return queue.Queue()

    def start(self) -> None:
        self.events.append("log sink start")


@pytest.mark.unit
def test_the_data_folders_exist_before_the_log_sink_starts(monkeypatch):
    # The log sink opens PiFinder_data/pifinder.log at its start.
    events: list = []
    monkeypatch.setattr(main_module.utils, "acquire_single_instance_lock", lambda: True)
    monkeypatch.setattr(main_module, "setup_dirs", lambda: events.append("dirs"))

    def get_display(name):
        events.append("display")
        raise StopStartup

    monkeypatch.setattr(main_module, "get_display", get_display)
    with pytest.raises(StopStartup):
        main_module.main(
            FakeLogHelper(events),  # type: ignore[arg-type]
            SimpleNamespace(display_hardware="headless"),  # type: ignore[arg-type]
        )
    assert events == ["dirs", "log sink start", "display"]


@pytest.mark.unit
@pytest.mark.parametrize("argv", [["--camera", "asi"], ["-k", "server"]])
def test_an_option_without_a_module_fails_at_the_parse(argv, capsys):
    with pytest.raises(SystemExit):
        main_module.build_parser().parse_args(argv)
    assert "invalid choice" in capsys.readouterr().err


@pytest.mark.unit
def test_the_camera_and_keyboard_options():
    parse = main_module.build_parser().parse_args
    assert (parse([]).camera, parse([]).keyboard) == (None, "pi")
    args = parse(["--camera", "Debug", "--keyboard", "NONE"])
    assert (args.camera, args.keyboard) == ("debug", "none")


@pytest.mark.unit
@pytest.mark.parametrize("console_only", [False, True])
def test_a_missing_log_configuration_stops_with_a_clear_message(
    monkeypatch, tmp_path, console_only
):
    # Each process reads the log configuration, so PiFinder cannot run
    # without it.
    missing = tmp_path / "logconf_default.json"
    monkeypatch.setattr(main_module.utils, "run_dir", tmp_path)
    monkeypatch.setattr(main_module.utils, "active_logconf_path", lambda: missing)
    with pytest.raises(SystemExit) as stop:
        main_module.make_log_helper(console_only)
    assert str(missing) in str(stop.value.code)


@pytest.mark.unit
@pytest.mark.parametrize("option", ["--notmp", "-n", "--log", "-l"])
def test_the_options_without_an_effect_are_gone(option, capsys):
    with pytest.raises(SystemExit):
        main_module.build_parser().parse_args([option])
    assert "unrecognized arguments" in capsys.readouterr().err


@pytest.mark.unit
def test_the_startup_profile_option():
    parse = main_module.build_parser().parse_args
    assert parse([]).profile_startup is False
    assert parse(["--profile-startup"]).profile_startup is True
