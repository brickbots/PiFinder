"""The remembered USB device of the mount (mount_client/known_port.py)."""

from pathlib import Path
from unittest.mock import Mock

import pytest

from PiFinder.mount_client import control_indi, known_port
from PiFinder.mount_client.known_port import KnownPort, KnownPortStore

pytestmark = pytest.mark.unit

CP2102 = "usb-Silicon_Labs_CP2102_0001-if00-port0"
FTDI = "usb-FTDI_FT232R_A1-if00-port0"


class Usb:
    """The /dev directories. plug() replaces all devices: each one is
    (tty, by-id name, socket). The first device of a name gets its link."""

    def __init__(self, path):
        self.dev = path
        self.by_id = path / "by-id"
        self.by_path = path / "by-path"
        for directory in (self.by_id, self.by_path):
            directory.mkdir()
        self.globs = (str(path / "tty*"),)

    def plug(self, *devices):
        for old in [*self.by_id.iterdir(), *self.by_path.iterdir()]:
            old.unlink()
        for old in self.dev.glob("tty*"):
            old.unlink()
        for tty, name, socket in devices:
            device = self.dev / tty
            device.touch()
            (self.by_path / socket).symlink_to(device)
            if not (self.by_id / name).is_symlink():
                (self.by_id / name).symlink_to(device)

    def identify(self, tty):
        known = known_port.identify(
            str(self.dev / tty), str(self.by_id), str(self.by_path), self.globs
        )
        assert known is not None
        return known

    def find(self, known):
        """The name of the tty that the known port finds."""
        port = known.find(str(self.by_id))
        return port and Path(port).resolve().name


@pytest.fixture
def usb(tmp_path):
    return Usb(tmp_path)


def test_the_mount_is_found_when_the_numbers_change(usb):
    usb.plug(("ttyUSB0", CP2102, "s1"), ("ttyUSB1", FTDI, "s2"))
    known = usb.identify("ttyUSB0")
    assert known.link == str(usb.by_id / CP2102)
    usb.plug(("ttyUSB0", FTDI, "s2"), ("ttyUSB1", CP2102, "s1"))
    assert usb.find(known) == "ttyUSB1"


def test_the_mount_is_found_in_another_socket(usb):
    usb.plug(("ttyUSB0", CP2102, "s1"))
    known = usb.identify("ttyUSB0")
    # The GPS is now in the socket of the mount.
    usb.plug(("ttyUSB0", FTDI, "s1"), ("ttyUSB1", CP2102, "s3"))
    assert usb.find(known) == "ttyUSB1"
    usb.plug(("ttyUSB0", FTDI, "s1"))
    assert usb.find(known) is None


def test_two_adapters_with_the_same_name(usb):
    usb.plug(("ttyUSB0", CP2102, "s2"), ("ttyUSB1", CP2102, "s1"))
    for tty, socket in (("ttyUSB0", "s2"), ("ttyUSB1", "s1")):
        known = usb.identify(tty)
        assert known.link == str(usb.by_path / socket)
        assert usb.find(known) == tty
    # Only the GPS is plugged in: it is not the mount.
    mount = usb.identify("ttyUSB1")
    usb.plug(("ttyUSB0", CP2102, "s2"))
    assert usb.find(mount) is None


def test_a_second_adapter_with_the_same_name_later(usb):
    usb.plug(("ttyUSB0", CP2102, "s1"))
    known = usb.identify("ttyUSB0")
    assert not known.shared_id
    usb.plug(("ttyUSB0", CP2102, "s2"), ("ttyUSB1", CP2102, "s1"))
    assert usb.find(known) == "ttyUSB1"


LINKS = KnownPort("/dev/serial/by-id/usb-A", "/dev/serial/by-path/s1")


def test_the_store_belongs_to_one_model_and_setting(tmp_path):
    path = tmp_path / "port.json"
    KnownPortStore(path).save("OnStep", "auto", LINKS)
    store = KnownPortStore(path)
    assert store.load("OnStep", "auto") == LINKS
    assert store.load("SAL-33", "auto") is None
    assert store.load("OnStep", "/dev/ttyUSB0") is None
    assert store.load("OnStep", None) is None


def test_the_shared_name_stays_in_the_store():
    store = KnownPortStore()
    # The other device has the by-id link.
    store.save("OnStep", "auto", KnownPort("", LINKS.by_path, True))
    # The other device is unplugged: the mount gets the by-id link.
    assert store.save("OnStep", "auto", LINKS).link == LINKS.by_path


@pytest.mark.parametrize(
    "text",
    [
        "no json",
        "[]",
        '{"model": "OnStep", "port": "auto"}',
        '{"model": "OnStep", "port": "auto", "by_id": "/etc/x", "by_path": ""}',
    ],
)
def test_a_bad_file_gives_no_port(tmp_path, text):
    path = tmp_path / "port.json"
    path.write_text(text)
    assert KnownPortStore(path).load("OnStep", "auto") is None


def _control(setting="/dev/ttyUSB0"):
    mount = control_indi.MountControlIndi(
        Mock(),
        Mock(),
        Mock(),
        None,
        control_indi.MountSettings(True, "SAL-33", "usb", setting),
    )
    mount.port_wait_s = 0.0
    return mount


def test_a_connect_uses_the_known_device(tmp_path):
    device = tmp_path / "ttyUSB1"
    device.touch()
    mount = _control()
    known = Mock()
    mount._known_port = lambda: known
    known.find.return_value = str(device)
    assert mount._wait_for_port() == str(device)
    # The mount is not there, for example with a new adapter: search.
    known.find.return_value = None
    mount.port_search = Mock(find=Mock(return_value=[str(tmp_path / "ttyUSB2")]))
    assert mount._wait_for_port() == str(tmp_path / "ttyUSB2")


@pytest.mark.parametrize(
    "setting, stored",
    [("auto", True), ("/dev/ttyUSB0", True), (LINKS.by_id, False)],
)
def test_a_good_connect_stores_the_device(monkeypatch, setting, stored):
    marker = Mock()
    monkeypatch.setattr(control_indi, "identify", lambda port: LINKS)
    monkeypatch.setattr(control_indi.mount_service, "set_mount_port", marker)
    mount = _control(setting)
    mount.client = Mock()
    mount.client.get_value.return_value = "/dev/ttyUSB0"
    mount._remember_port()
    assert (mount._known_port() == LINKS) is stored
    assert marker.called is stored
