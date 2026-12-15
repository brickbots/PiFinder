"""The debug logging switch and the live reload of the logging config."""

import json
import logging
import logging.handlers
import multiprocessing
import os

import pytest

from PiFinder import multiproclogging, utils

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
    saved = (root.level, root.handlers[:])
    yield shipped
    root.setLevel(saved[0])
    root.handlers[:] = saved[1]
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


def test_a_changed_preset_file_is_a_change(presets):
    queue: multiprocessing.Queue = multiprocessing.Queue()
    multiproclogging._apply_config(queue)
    state = multiproclogging._config_state()
    path = presets / "logconf_default.json"
    path.write_text(config("ERROR"))
    stamp = state[1] + 10
    os.utime(path, (stamp, stamp))
    assert multiproclogging._config_state() != state
