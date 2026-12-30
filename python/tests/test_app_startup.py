"""The startup helpers of the main process (PiFinder.app.startup): the
rollback notice on the console, the data folders, the state manager and
the startup profiler. rollback_cause has its tests in test_rollback_notice."""

import json
import stat
from unittest.mock import Mock, call

import pytest

from PiFinder.app import startup
from PiFinder.app.startup import (
    StateManager,
    setup_dirs,
    show_rollback_notice,
    start_profiling,
    stop_profiling,
)

pytestmark = pytest.mark.unit


def test_no_notice_shows_nothing(tmp_path):
    console = Mock()
    show_rollback_notice(console, tmp_path / "upgrade_failed.json")
    assert console.mock_calls == []


@pytest.mark.parametrize(
    "by, first", [("recovery", "!! Recovery failed"), ("trial", "!! Update failed")]
)
def test_the_notice_shows_once(tmp_path, caplog, by, first):
    notice = tmp_path / "upgrade_failed.json"
    notice.write_text(json.dumps({"by": by}))
    console = Mock()
    show_rollback_notice(console, notice)
    assert console.mock_calls == [
        call.write(first),
        call.write("!! Rolled back"),
        call.update(),
    ]
    assert "Previous boot failed; watchdog rolled back" in caplog.text
    assert not notice.exists()


def test_a_notice_that_cannot_be_deleted_still_shows(tmp_path, monkeypatch):
    notice = tmp_path / "upgrade_failed.json"
    notice.write_text("{}")

    def refuse(self):
        raise PermissionError

    monkeypatch.setattr(type(notice), "unlink", refuse)
    console = Mock()
    show_rollback_notice(console, notice)
    assert console.write.call_args_list[0] == call("!! Update failed")


def test_setup_dirs_makes_the_data_folders(tmp_path, monkeypatch):
    data = tmp_path / "PiFinder_data"
    monkeypatch.setattr(startup.utils, "data_dir", data)
    setup_dirs()
    assert sorted(p.name for p in data.iterdir()) == [
        "captures",
        "logs",
        "obslists",
        "screenshots",
        "solver_debug_dumps",
        "telemetry",
    ]
    assert stat.S_IMODE(data.stat().st_mode) == 0o777


def test_the_state_manager_has_the_shared_types():
    assert {"SharedState", "UIState", "NewImage"} <= set(StateManager._registry)


def test_the_profiler_writes_its_files(tmp_path, monkeypatch, caplog):
    caplog.set_level("INFO", logger="Main.Profiling")
    monkeypatch.setattr(startup.utils, "data_dir", tmp_path)
    profiler, started = start_profiling()
    sum(range(100))
    stop_profiling(profiler, started)
    assert (tmp_path / "startup_profile.prof").exists()
    summary = (tmp_path / "startup_profile.txt").read_text()
    assert summary.startswith("=== STARTUP PROFILING (")
    assert "Top 30 functions by internal time:" in summary
    assert "Profile saved to:" in caplog.text
