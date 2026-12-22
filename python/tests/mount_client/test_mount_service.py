"""The mount control markers and the indiserver start and stop
(mount_client/service.py)."""

import subprocess
from pathlib import Path

import pytest

from PiFinder.mount_client import service as mount_service
from PiFinder.mount_client.known_port import KnownPort

pytestmark = pytest.mark.unit


class FakeRun:
    """Records the systemctl actions in calls and the gpsdctl devices in
    removed."""

    def __init__(self, returncode=0):
        self.calls = []
        self.removed = []
        self.returncode = returncode

    def __call__(self, args, **kwargs):
        if args[2] == mount_service.GPSDCTL:
            assert args[:4] == ["sudo", "-n", mount_service.GPSDCTL, "remove"]
            self.removed.append(args[4])
        else:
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


def test_replug_when_a_present_port_goes_back_to_gpsd(tmp_path):
    markers = tmp_path / "markers"
    markers.mkdir()
    port = tmp_path / "ttyUSB0"
    port.touch()
    other = str(tmp_path / "ttyUSB1")
    run = FakeRun()
    # A new mount port: gpsd closes it, no replug.
    assert not mount_service.apply(True, str(port), markers, run)
    assert not mount_service.apply(True, str(port), markers, run)
    # The old port is present: it goes back to gpsd.
    assert mount_service.apply(True, other, markers, run)
    # The old port is the new port: it does not go back to gpsd.
    assert not mount_service.apply(True, "auto", markers, run, lambda: [str(port)])
    assert not mount_service.apply(True, str(port), markers, run)
    assert mount_service.apply(False, None, markers, run)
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
    device = tmp_path / "ttyUSB0"
    device.touch()
    devices.append(str(device))
    assert mount_service.apply(True, None, markers, run, lambda: devices)
    # Auto again: gpsd closes the device, no replug.
    assert not mount_service.apply(True, "auto", markers, run, lambda: devices)
    # No change: no replug.
    assert not mount_service.apply(True, "auto", markers, run, lambda: devices)


def test_gpsd_closes_the_mount_port(tmp_path):
    """gpsd can hold the mount port from a boot with mount control off.
    When mount control starts, gpsd closes the port, by its device name."""
    markers = tmp_path / "markers"
    markers.mkdir()
    device = tmp_path / "ttyUSB0"
    device.touch()
    link = tmp_path / "usb-Silicon_Labs_CP2102-if00-port0"
    link.symlink_to(device)
    run = FakeRun()
    assert not mount_service.apply(True, str(link), markers, run)
    assert run.removed == [str(device)]
    # Also at each start, with the marker from before.
    assert not mount_service.apply(True, str(link), markers, run)
    assert run.removed == [str(device)] * 2
    # Mount control off: gpsd gets no command.
    mount_service.apply(False, str(link), markers, run)
    assert run.removed == [str(device)] * 2


def test_gpsd_closes_the_only_device_of_the_auto_port(tmp_path):
    markers = tmp_path / "markers"
    markers.mkdir()
    device = tmp_path / "ttyUSB0"
    device.touch()
    run = FakeRun()
    mount_service.apply(True, "auto", markers, run, lambda: [str(device)])
    assert run.removed == [str(device)]


def test_gpsd_keeps_a_usb_gps_next_to_the_mount(tmp_path):
    """A mount and a USB GPS without a GPS name are both plugged in."""
    markers = tmp_path / "markers"
    markers.mkdir()
    mount, gps = str(tmp_path / "ttyUSB0"), str(tmp_path / "ttyUSB1")
    for device in (mount, gps):
        Path(device).touch()
    run = FakeRun()
    # Auto does not know which one is the mount: gpsd keeps both.
    mount_service.apply(True, "auto", markers, run, lambda: [mount, gps])
    assert run.removed == []
    # The user selects the mount port: gpsd closes only that port.
    mount_service.apply(True, mount, markers, run, lambda: [mount, gps])
    assert run.removed == [mount]


def test_no_gpsd_command_for_a_missing_port(tmp_path):
    run = FakeRun()
    mount_service.apply(True, str(tmp_path / "ttyUSB0"), tmp_path, run)
    assert run.removed == []
    assert run.calls == ["start"]


def test_a_failed_gpsd_command_still_starts_indiserver(tmp_path):
    markers = tmp_path / "markers"
    markers.mkdir()
    device = tmp_path / "ttyUSB0"
    device.touch()
    calls = []

    def run(args, **kwargs):
        calls.append(args[2])
        if args[2] == mount_service.GPSDCTL:
            raise subprocess.TimeoutExpired(args, 10)
        return subprocess.CompletedProcess(args, 0, b"", b"")

    mount_service.apply(True, str(device), markers, run)
    assert calls == [mount_service.GPSDCTL, "systemctl"]


def test_the_known_mount_frees_the_other_devices(tmp_path):
    """After a good connect, the marker has the link of the mount. gpsd
    closes only the mount, and keeps a USB GPS without a GPS name."""
    markers = tmp_path / "markers"
    markers.mkdir()
    mount, gps = tmp_path / "ttyUSB1", tmp_path / "ttyUSB0"
    mount.touch()
    gps.touch()
    link = tmp_path / "usb-CP2102-if00-port0"
    link.symlink_to(mount)
    known = KnownPort(by_id=str(link))
    both = [str(mount), str(gps)]
    for setting in ("auto", str(gps)):
        run = FakeRun()
        mount_service.apply(True, setting, markers, run, lambda: both, known)
        assert run.removed == [str(mount)]
        assert _markers(markers)["usb"] == f"{link}\n"
    # The mount is not plugged in: gpsd keeps the only device.
    link.unlink()
    run = FakeRun()
    mount_service.apply(True, "auto", markers, run, lambda: [str(gps)], known)
    assert run.removed == []


def test_set_mount_port_only_with_mount_control_on(tmp_path):
    known = KnownPort(by_id="/dev/serial/by-id/usb-A")
    mount_service.set_mount_port(known, tmp_path)
    assert _markers(tmp_path) == {}
    (tmp_path / "usb").write_text("auto\n")
    mount_service.set_mount_port(known, tmp_path)
    assert _markers(tmp_path) == {"usb": "/dev/serial/by-id/usb-A\n"}
