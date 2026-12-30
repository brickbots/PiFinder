"""The search for the USB port of the mount (mount_client/port_search.py).
A pseudo terminal is the USB serial device."""

import fcntl
import os
import resource
import subprocess
import sys
from pathlib import Path
import threading

import pytest

from PiFinder.mount_client import port_search
from PiFinder.mount_client.port_search import (
    BUSY,
    GPS,
    OTHER,
    SILENT,
    PortSearch,
    has_gps_data,
    listen,
)

pytestmark = pytest.mark.unit

NMEA = b"$GPGLL,4916.45,N,12311.12,W,225444,A,*1D\r\n"
# UBX-MON-VER poll: no payload.
UBX = b"\xb5\x62\x0a\x04\x00\x00\x0e\x34"


@pytest.mark.parametrize(
    "data, gps",
    [
        (NMEA, True),
        (b"noise" + NMEA[:20] + NMEA, True),
        (NMEA.replace(b"4916", b"4917"), False),
        (NMEA[:30], False),
        (UBX, True),
        (b"\xb5\x62" + UBX, True),
        (UBX[:-1] + b"\x00", False),
        (UBX[:7], False),
        (b"\xb5\x62", False),
        (b"rst:0x1 (POWERON_RESET),boot:0x13\r\n", False),
        (b"", False),
    ],
)
def test_gps_data(data, gps):
    assert has_gps_data(data) is gps


@pytest.fixture
def serial(monkeypatch):
    """A pseudo terminal: the fd of the device end, and its path."""
    monkeypatch.setattr(port_search, "SILENT_S", 0.4)
    monkeypatch.setattr(port_search, "BAUD_S", 0.05)
    monkeypatch.setattr(port_search, "SLICE_S", 0.02)
    device, port = os.openpty()
    yield device, os.ttyname(port)
    os.close(port)
    os.close(device)


def _listen_with(serial, data):
    device, path = serial
    timer = threading.Timer(0.1, os.write, (device, data))
    timer.start()
    try:
        return listen(path)
    finally:
        timer.join()


def test_listen_finds_a_gps(serial):
    assert _listen_with(serial, NMEA) == GPS


def test_listen_finds_a_device_that_is_not_a_gps(serial):
    assert _listen_with(serial, b"boot\r\n") == OTHER


def test_listen_works_with_a_high_file_number(serial, monkeypatch):
    """A process with more than 1024 open files gets such a file number."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if hard != resource.RLIM_INFINITY and hard <= 1100:
        pytest.skip("the system permits too few open files")
    real_open = os.open

    def open_high(*args):
        low = real_open(*args)
        try:
            return fcntl.fcntl(low, fcntl.F_DUPFD_CLOEXEC, 1024)
        finally:
            os.close(low)

    resource.setrlimit(resource.RLIMIT_NOFILE, (max(soft, 1100), hard))
    try:
        monkeypatch.setattr(port_search.os, "open", open_high)
        assert _listen_with(serial, NMEA) == GPS
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


def test_listen_sends_nothing(serial):
    device, path = serial
    assert listen(path) == SILENT
    os.set_blocking(device, False)
    with pytest.raises(BlockingIOError):
        os.read(device, 1)


def test_listen_on_a_missing_port(tmp_path):
    assert listen(str(tmp_path / "ttyUSB0")) == BUSY


class Stop(Exception):
    pass


def test_a_command_ends_the_listening(serial):
    def check():
        raise Stop

    with pytest.raises(Stop):
        listen(serial[1], check)


class Bench:
    """USB devices with a kind each. gpsd holds the devices in held."""

    def __init__(self, path, held=(), **kinds):
        self.kinds = {str(path / name): kind for name, kind in kinds.items()}
        for port in self.kinds:
            open(port, "w").close()
        self.held = {str(path / name) for name in held}
        self.listened = []
        self.search = PortSearch(
            lambda: sorted(self.kinds), self.listen, self.release, self.give
        )

    def listen(self, port, check):
        self.listened.append(os.path.basename(port))
        if port in self.held:
            return BUSY
        check()
        return self.kinds[port]

    def release(self, port):
        if port not in self.held:
            return False
        self.held.remove(port)
        return True

    def give(self, port):
        self.held.add(port)

    def find(self, **kwargs):
        return [os.path.basename(p) for p in self.search.find(**kwargs)]

    def gpsd(self):
        return sorted(os.path.basename(p) for p in self.held)


def test_the_gps_goes_to_gpsd_and_the_mount_does_not(tmp_path):
    bench = Bench(tmp_path, held=["ttyUSB0", "ttyUSB1"], ttyUSB0=GPS, ttyUSB1=SILENT)
    assert bench.find() == ["ttyUSB1"]
    assert bench.gpsd() == ["ttyUSB0"]


def test_a_new_search_does_not_interrupt_the_gps(tmp_path):
    bench = Bench(tmp_path, ttyUSB0=GPS, ttyUSB1=SILENT)
    bench.find()
    bench.listened.clear()
    assert bench.find() == ["ttyUSB1"]
    assert bench.listened == ["ttyUSB1"]
    assert bench.gpsd() == ["ttyUSB0"]


def test_another_device_gets_the_number_of_the_gps(tmp_path):
    bench = Bench(tmp_path, ttyUSB0=GPS)
    assert bench.find() == []
    port = tmp_path / "ttyUSB0"
    # Keep the old file, so that the new one gets another inode.
    port.rename(tmp_path / "old")
    port.touch()
    bench.kinds[str(port)] = SILENT
    bench.held.clear()
    assert bench.find() == ["ttyUSB0"]


def test_the_order_of_the_ports(tmp_path):
    bench = Bench(tmp_path, ttyUSB0=OTHER, ttyUSB1=SILENT, ttyUSB2=SILENT)
    assert bench.find() == ["ttyUSB1", "ttyUSB2", "ttyUSB0"]


def test_a_stop_gives_the_device_back_to_gpsd(tmp_path):
    bench = Bench(tmp_path, held=["ttyUSB0"], ttyUSB0=GPS)

    def check():
        raise Stop

    with pytest.raises(Stop):
        bench.find(check=check)
    assert bench.gpsd() == ["ttyUSB0"]


def test_give_back_only_a_gps(tmp_path):
    bench = Bench(tmp_path, ttyUSB0=GPS, ttyUSB1=SILENT)
    bench.search.give_back(set(bench.kinds))
    assert bench.gpsd() == ["ttyUSB0"]


def test_the_port_search_needs_no_numpy():
    """The device test of the port search (nixos/tests) runs it with a Python
    that has only the standard library."""
    code = (
        "import sys; sys.modules['numpy'] = None; "
        "import PiFinder.mount_client.port_search"
    )
    root = Path(__file__).parents[2]
    done = subprocess.run(
        [sys.executable, "-c", code], cwd=root, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr
