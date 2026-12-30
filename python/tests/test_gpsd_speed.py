"""The GPS Baud Rate menu on NixOS.

The gpsd start script reads gps_baud_rate from config.json and writes the
speed that it gave gpsd to GPSD_SPEED_FILE. The app restarts gpsd only when
the running speed is not the menu choice.
"""

import subprocess
from types import SimpleNamespace

import pytest

# Installs the ``_()`` gettext builtin that PiFinder.ui modules rely on.
import PiFinder.i18n  # noqa: F401

from PiFinder import sys_utils_base
from PiFinder.ui import callbacks


@pytest.fixture
def gpsd(monkeypatch, tmp_path):
    """The speed file and a record of the commands that the app runs."""
    speed_file = tmp_path / "speed"
    commands = []

    def run(cmd, **kwargs):
        commands.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(sys_utils_base, "GPSD_SPEED_FILE", speed_file)
    monkeypatch.setattr(sys_utils_base.subprocess, "run", run)
    return speed_file, commands


RESTART = ["sudo", "-n", "systemctl", "restart", "gpsd.service"]


@pytest.mark.unit
@pytest.mark.parametrize(
    "baud, speed", [(115200, "115200"), (9600, "auto"), (4800, "auto")]
)
def test_gpsd_speed(baud, speed):
    assert sys_utils_base.gpsd_speed(baud) == speed


@pytest.mark.unit
@pytest.mark.parametrize("baud, running", [(115200, "115200"), (9600, "auto")])
def test_no_restart_when_gpsd_has_the_choice(gpsd, baud, running):
    speed_file, commands = gpsd
    speed_file.write_text(running + "\n")
    assert sys_utils_base.check_and_sync_gpsd_config(baud) is False
    assert commands == []


@pytest.mark.unit
@pytest.mark.parametrize("baud, running", [(115200, "auto"), (9600, "115200")])
def test_restart_when_gpsd_has_another_speed(gpsd, baud, running):
    speed_file, commands = gpsd
    speed_file.write_text(running + "\n")
    assert sys_utils_base.check_and_sync_gpsd_config(baud) is True
    assert commands == [RESTART]


@pytest.mark.unit
def test_no_restart_when_gpsd_does_not_run(gpsd):
    _, commands = gpsd
    assert sys_utils_base.check_and_sync_gpsd_config(115200) is False
    assert commands == []


@pytest.mark.unit
def test_a_failed_restart_raises(gpsd, monkeypatch):
    def run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 1, "", "sudo: a password is required")

    monkeypatch.setattr(sys_utils_base.subprocess, "run", run)
    with pytest.raises(RuntimeError):
        sys_utils_base.update_gpsd_config(115200)


@pytest.mark.unit
@pytest.mark.parametrize(
    "result, text",
    [(True, "GPS config\nupdated"), (False, "GPS config\nOK")],
)
def test_menu_callback_message(monkeypatch, result, text):
    messages = []
    ui_module = SimpleNamespace(
        config_object=SimpleNamespace(get_option=lambda _key: 115200),
        message=lambda msg, *args: messages.append(msg),
    )
    monkeypatch.setattr(
        callbacks,
        "sys_utils",
        SimpleNamespace(check_and_sync_gpsd_config=lambda baud: result),
    )
    callbacks.update_gpsd_baud_rate(ui_module)
    assert messages[-1] == text


@pytest.mark.unit
def test_menu_callback_shows_a_failed_restart(monkeypatch):
    messages = []
    ui_module = SimpleNamespace(
        config_object=SimpleNamespace(get_option=lambda _key: 115200),
        message=lambda msg, *args: messages.append(msg),
    )

    def fail(baud):
        raise RuntimeError("gpsd restart failed")

    monkeypatch.setattr(
        callbacks, "sys_utils", SimpleNamespace(check_and_sync_gpsd_config=fail)
    )
    callbacks.update_gpsd_baud_rate(ui_module)
    assert messages[-1] == "GPS config\nfailed"
