"""The debug logging switch and the live reload of the logging config."""

import json
import logging
import logging.handlers
import multiprocessing
import os
import threading
from unittest.mock import MagicMock

import pytest

# Installs the _() gettext builtin the UI modules rely on; must precede ui imports.
import PiFinder.i18n  # noqa: F401
from PiFinder import location_log, multiproclogging, utils
from PiFinder.ui import callbacks

pytestmark = pytest.mark.unit


def config(root, **loggers):
    return json.dumps(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "loggers": {
                "": {"level": root},
                **{name: {"level": level} for name, level in loggers.items()},
            },
        }
    )


@pytest.fixture
def presets(monkeypatch, tmp_path):
    shipped = tmp_path / "shipped"
    shipped.mkdir()
    (shipped / "logconf_default.json").write_text(config("WARNING"))
    (shipped / "logconf_debug.json").write_text(config("DEBUG", Camera="DEBUG"))
    (tmp_path / "run").mkdir()
    monkeypatch.setattr(utils, "logconf_dir", shipped)
    monkeypatch.setattr(utils, "user_logconf_dir", tmp_path / "user")
    monkeypatch.setattr(utils, "_active_logconf_file", tmp_path / "log_config")
    monkeypatch.setattr(utils, "run_dir", tmp_path / "run")
    monkeypatch.setattr(multiproclogging, "_configured_loggers", set())
    root = logging.getLogger()
    saved = (root.level, root.handlers[:], location_log.location_logger.handlers)
    yield shipped
    root.setLevel(saved[0])
    root.handlers[:] = saved[1]
    location_log.location_logger.handlers = saved[2]
    logging.getLogger("Camera").setLevel(logging.NOTSET)


def test_the_switch_is_a_file_in_run(presets, tmp_path):
    assert not utils.debug_logging_on()
    utils.set_debug_logging(True)
    assert (tmp_path / "run" / "pifinder-debug-logging").exists()
    assert utils.effective_logconf_path() == presets / "logconf_debug.json"
    utils.set_debug_logging(False)
    utils.set_debug_logging(False)
    assert utils.effective_logconf_path() == presets / "logconf_default.json"


def test_debug_on_and_off_without_a_restart(presets):
    queue: multiprocessing.Queue = multiprocessing.Queue()
    root, camera = logging.getLogger(), logging.getLogger("Camera")

    multiproclogging._apply_config(queue)
    assert root.level == logging.WARNING
    state = multiproclogging._config_state()

    utils.set_debug_logging(True)
    assert multiproclogging._config_state() != state
    multiproclogging._apply_config(queue)
    assert root.level == logging.DEBUG and camera.level == logging.DEBUG

    utils.set_debug_logging(False)
    multiproclogging._apply_config(queue)
    # The default config does not name Camera: it follows the root again.
    assert root.level == logging.WARNING and camera.level == logging.NOTSET
    assert not camera.isEnabledFor(logging.INFO)
    queue_handlers = [
        h for h in root.handlers if isinstance(h, logging.handlers.QueueHandler)
    ]
    assert len(queue_handlers) == 1


def test_a_reload_keeps_the_position_on_the_queue(presets):
    first: multiprocessing.Queue = multiprocessing.Queue()
    multiproclogging._apply_config(first)
    second: multiprocessing.Queue = multiprocessing.Queue()
    multiproclogging._apply_config(second)
    (handler,) = location_log.location_logger.handlers
    assert handler.queue is second


def test_a_changed_preset_file_is_a_change(presets):
    queue: multiprocessing.Queue = multiprocessing.Queue()
    multiproclogging._apply_config(queue)
    state = multiproclogging._config_state()
    path = presets / "logconf_default.json"
    path.write_text(config("ERROR"))
    stamp = state[1] + 10
    os.utime(path, (stamp, stamp))
    assert multiproclogging._config_state() != state


def test_bad_config_keeps_queue_handler_and_configured_loggers(presets):
    queue: multiprocessing.Queue = multiprocessing.Queue()
    utils.set_debug_logging(True)
    multiproclogging._apply_config(queue)
    assert logging.getLogger("Camera").level == logging.DEBUG
    prev_configured = set(multiproclogging._configured_loggers)

    # Bad config that fails inside dictConfig (invalid handler reference on root).
    bad = json.dumps(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "loggers": {
                "": {"level": "INFO", "handlers": ["does_not_exist"]},
            },
        }
    )
    (presets / "logconf_debug.json").write_text(bad)
    with pytest.raises(ValueError):
        multiproclogging._apply_config(queue)

    # Configured loggers were not clobbered, and QueueHandler is still attached.
    assert multiproclogging._configured_loggers == prev_configured
    assert logging.getLogger("Camera").level == logging.DEBUG
    logging.getLogger("Camera").error("still delivered")
    record = queue.get(timeout=2)
    assert record.getMessage() == "still delivered"

    # Bad config with invalid level also keeps QueueHandler intact.
    bad_level = json.dumps(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "loggers": {
                "": {"level": "NOT_A_REAL_LEVEL"},
            },
        }
    )
    (presets / "logconf_debug.json").write_text(bad_level)
    with pytest.raises(ValueError):
        multiproclogging._apply_config(queue)

    logging.getLogger("Camera").error("still delivered after bad level")
    record2 = queue.get(timeout=2)
    assert record2.getMessage() == "still delivered after bad level"


def test_configurer_watch_false_defers_reloader_thread(presets, monkeypatch):
    started = []

    class FakeThread:
        def __init__(self, target=None, name=None, daemon=None):
            self.name = name

        def start(self):
            started.append(self.name)

    monkeypatch.setattr(multiproclogging, "_reload_pid", None)
    monkeypatch.setattr(threading, "Thread", FakeThread)

    queue: multiprocessing.Queue = multiprocessing.Queue()
    multiproclogging.MultiprocLogging.configurer(queue, watch=False)
    assert started == []

    multiproclogging.MultiprocLogging.start_config_reloader()
    assert started == ["LogConfigReload"]
    # Second call in same PID is a no-op.
    multiproclogging.MultiprocLogging.start_config_reloader()
    assert started == ["LogConfigReload"]


def test_debug_logging_fallback_uses_per_uid_path(monkeypatch, tmp_path):
    monkeypatch.setattr(utils, "run_dir", tmp_path / "missing-run")
    xdg_dir = tmp_path / "xdg"
    xdg_dir.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(xdg_dir))
    assert (
        utils.debug_logging_file() == xdg_dir / f"pifinder-debug-logging-{os.getuid()}"
    )

    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    assert utils.debug_logging_file().name == f"pifinder-debug-logging-{os.getuid()}"


def test_debug_logging_callbacks_handle_oserror(monkeypatch):
    ui = MagicMock()

    def fail(_on):
        raise OSError("read-only filesystem")

    monkeypatch.setattr(utils, "set_debug_logging", fail)
    callbacks.debug_logging_on(ui)
    ui.message.assert_called_once()
    ui.remove_from_stack.assert_not_called()

    ui.reset_mock()
    callbacks.debug_logging_off(ui)
    ui.message.assert_called_once()
    ui.remove_from_stack.assert_not_called()
