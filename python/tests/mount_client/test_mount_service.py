"""The mount control markers and the indiserver start and stop
(mount_client/service.py)."""

import subprocess

import pytest

from PiFinder.mount_client import service as mount_service

pytestmark = pytest.mark.unit


class FakeRun:
    def __init__(self, returncode=0):
        self.calls = []
        self.returncode = returncode

    def __call__(self, args, **kwargs):
        self.calls.append(args[-2])
        return subprocess.CompletedProcess(args, self.returncode, b"", b"")


def _markers(path):
    return {p.name: p.read_text() for p in path.iterdir()}


def test_markers_follow_the_settings(tmp_path):
    run = FakeRun()
    mount_service.apply(True, "/dev/ttyUSB0", tmp_path, run)
    assert _markers(tmp_path) == {"enabled": "\n", "usb": "/dev/ttyUSB0\n"}
    mount_service.apply(True, None, tmp_path, run)
    assert _markers(tmp_path) == {"enabled": "\n"}
    mount_service.apply(False, "/dev/ttyUSB0", tmp_path, run)
    assert _markers(tmp_path) == {}
    assert run.calls == ["start", "start", "stop"]


def test_nothing_without_the_directory(tmp_path):
    run = FakeRun()
    assert not mount_service.apply(True, "/dev/ttyUSB0", tmp_path / "missing", run)
    assert run.calls == []
    assert not (tmp_path / "missing").exists()


def test_a_failed_systemctl_keeps_the_markers(tmp_path):
    mount_service.apply(True, "/dev/ttyUSB0", tmp_path, FakeRun(returncode=1))
    assert set(_markers(tmp_path)) == {"enabled", "usb"}


def test_replug_when_the_rule_changes_for_a_present_port(tmp_path):
    markers = tmp_path / "markers"
    markers.mkdir()
    port = tmp_path / "ttyUSB0"
    port.touch()
    other = str(tmp_path / "ttyUSB1")
    run = FakeRun()
    assert mount_service.apply(True, str(port), markers, run)
    assert not mount_service.apply(True, str(port), markers, run)
    # The old port is present: it goes back to gpsd.
    assert mount_service.apply(True, other, markers, run)
    # Neither the old nor the new port is present.
    assert not mount_service.apply(True, str(tmp_path / "ttyACM0"), markers, run)
    assert not mount_service.apply(False, None, markers, run)


def test_auto_port_marker_and_replug(tmp_path):
    markers = tmp_path / "markers"
    markers.mkdir()
    run = FakeRun()
    devices = []
    # Auto with no USB serial device: nothing to replug.
    assert not mount_service.apply(True, "auto", markers, run, lambda: devices)
    assert _markers(markers)["usb"] == "auto\n"
    # Auto off again, now with a device present: it needs a replug.
    devices.append("/dev/ttyUSB0")
    assert mount_service.apply(True, None, markers, run, lambda: devices)
    assert mount_service.apply(True, "auto", markers, run, lambda: devices)
    # No change: no replug.
    assert not mount_service.apply(True, "auto", markers, run, lambda: devices)
