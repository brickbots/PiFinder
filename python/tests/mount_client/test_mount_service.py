"""The mount control markers and the indiserver start and stop
(mount_client/service.py)."""

import subprocess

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


def test_apply_returns_the_devices_that_are_not_the_mount_now(tmp_path):
    markers = tmp_path / "markers"
    markers.mkdir()
    port = tmp_path / "ttyUSB0"
    port.touch()
    other = str(tmp_path / "ttyUSB1")
    run = FakeRun()

    def apply(enabled, setting, known=None):
        return mount_service.apply(
            enabled, setting, markers, run, lambda: [str(port)], known
        )

    assert apply(True, str(port)) == set()
    assert apply(True, str(port)) == set()
    assert apply(True, other) == {str(port)}
    # The old port was not plugged in.
    assert apply(True, "auto") == set()
    assert apply(True, str(port)) == set()
    assert apply(False, None) == {str(port)}
    # The known mount keeps its port.
    assert apply(True, "auto") == set()
    assert apply(True, "auto", KnownPort(by_id=str(port))) == set()
    # A mount on WiFi.
    assert apply(True, None) == {str(port)}


@pytest.mark.parametrize(
    "links, added", [(b"serial/by-id/x gps0", True), (b"x", False)]
)
def test_gpsd_gets_a_gps_that_its_rules_know(links, added):
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, links, b"")

    mount_service.give_to_gpsd("/dev/ttyUSB1", run)
    add = ["sudo", "-n", mount_service.GPSDCTL, "add", "/dev/ttyUSB1"]
    assert (add in calls) is added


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


def test_gpsd_keeps_the_devices_until_the_search(tmp_path):
    """With "auto" or a port number, the connect finds the mount. The
    device can be a GPS."""
    markers = tmp_path / "markers"
    markers.mkdir()
    run = FakeRun()
    for setting in ("auto", "/dev/ttyUSB0"):
        mount_service.apply(True, setting, markers, run, lambda: [str(tmp_path)])
    assert run.removed == []


def test_no_gpsd_command_for_a_missing_port(tmp_path):
    run = FakeRun()
    mount_service.apply(True, str(tmp_path / "ttyUSB0"), tmp_path, run)
    assert run.removed == []
    assert run.calls == ["start"]


def test_a_failed_gpsd_command_still_starts_indiserver(tmp_path):
    markers = tmp_path / "markers"
    markers.mkdir()
    device = tmp_path / "usb-A"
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
