import os
import subprocess
from types import SimpleNamespace

import pytest

from PiFinder import card_health

pytestmark = pytest.mark.unit

UUID = "0a1b2c3d-0000-4000-8000-123456789abc"
DEVICE = "/dev/mmcblk0p2"
GIB = 1024**3
MIB = 1024**2

ROOT_BTRFS = (
    "25 1 0:22 /@root / rw,noatime shared:1 - btrfs /dev/mmcblk0p2 "
    "rw,compress=zstd:1,space_cache=v2,subvolid=256,subvol=/@root"
)
OTHER_MOUNT = "30 25 0:27 / /run rw,nosuid,nodev shared:2 - tmpfs tmpfs rw,mode=755"


class Card:
    """A copy of the kernel files of one card, in a temporary directory."""

    def __init__(self, monkeypatch, tmp_path):
        self.monkeypatch = monkeypatch
        self.mountinfo = tmp_path / "mountinfo"
        self.sysfs = tmp_path / "btrfs"
        self.fs = self.sysfs / UUID
        monkeypatch.setattr(card_health, "MOUNTINFO", self.mountinfo)
        monkeypatch.setattr(card_health, "SYSFS_BTRFS", self.sysfs)
        self.mount(ROOT_BTRFS)
        self.free(17 * GIB)
        # The sysfs directory that each kernel with btrfs has.
        (self.sysfs / "features").mkdir(parents=True)
        self.write("label", "PIFINDER_SD\n")
        self.device("mmcblk0p2", devid=1, sectors=30 * GIB // 512)
        self.allocation("data", used=9 * GIB, total=12 * GIB, disk=12 * GIB)
        self.allocation("metadata", used=410 * MIB, total=GIB, disk=2 * GIB)
        self.allocation("system", used=16384, total=8 * MIB, disk=16 * MIB)

    def write(self, name, text):
        path = self.fs / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def mount(self, *lines):
        self.mountinfo.write_text("\n".join((OTHER_MOUNT,) + lines) + "\n")

    def free(self, size):
        stat = SimpleNamespace(f_bavail=size // 4096, f_frsize=4096)
        self.monkeypatch.setattr(card_health.os, "statvfs", lambda path: stat)

    def device(self, name, devid, sectors, **errors):
        self.write(f"devices/{name}/size", f"{sectors}\n")
        self.errors(devid, **errors)

    def errors(self, devid=1, **errors):
        lines = [f"{name} {errors.get(name, 0)}" for name in card_health.COUNTERS]
        self.write(f"devinfo/{devid}/error_stats", "\n".join(lines) + "\n")

    def allocation(self, kind, used, total, disk):
        self.write(f"allocation/{kind}/bytes_used", f"{used}\n")
        self.write(f"allocation/{kind}/total_bytes", f"{total}\n")
        self.write(f"allocation/{kind}/disk_total", f"{disk}\n")


@pytest.fixture
def card(monkeypatch, tmp_path):
    return Card(monkeypatch, tmp_path)


def test_a_good_card(card):
    health = card_health.read()

    assert health.verdict == card_health.OK
    assert health.faults == []
    assert health.warnings == []
    assert health.fstype == "btrfs"
    assert health.device == DEVICE
    assert health.label == "PIFINDER_SD"
    assert health.read_only is False
    assert health.errors == dict.fromkeys(card_health.COUNTERS, 0)
    assert (health.data_used, health.data_total) == (9 * GIB, 12 * GIB)
    assert (health.metadata_used, health.metadata_total) == (410 * MIB, GIB)
    assert health.size == 30 * GIB
    assert health.unallocated == 30 * GIB - 12 * GIB - 2 * GIB - 16 * MIB
    assert health.free == 17 * GIB
    assert health.kernel_errors is None


@pytest.mark.parametrize(
    "counter, verdict, cause",
    [
        ("write_errs", card_health.WARN, "write errors"),
        ("read_errs", card_health.WARN, "read errors"),
        ("flush_errs", card_health.WARN, "flush errors"),
        ("corruption_errs", card_health.FAULT, "corruption errors"),
        ("generation_errs", card_health.FAULT, "generation errors"),
    ],
)
def test_each_error_counter(card, counter, verdict, cause):
    card.errors(**{counter: 3})

    health = card_health.read()

    assert health.verdict == verdict
    assert health.faults + health.warnings == [cause]
    assert health.errors[counter] == 3


def test_a_fault_is_stronger_than_a_warning(card):
    card.errors(read_errs=1, corruption_errs=2)

    health = card_health.read()

    assert health.verdict == card_health.FAULT
    assert health.faults == ["corruption errors"]
    assert health.warnings == ["read errors"]


@pytest.mark.parametrize(
    "line",
    [
        # The mount is read-only.
        ROOT_BTRFS.replace("/ rw,noatime", "/ ro,noatime"),
        # The kernel made the file system read-only after an error.
        ROOT_BTRFS.replace("p2 rw,compress", "p2 ro,compress"),
    ],
)
def test_a_read_only_card_is_a_fault(card, line):
    card.mount(line)

    health = card_health.read()

    assert health.read_only is True
    assert health.verdict == card_health.FAULT
    assert health.faults == ["read-only mount"]


def test_low_free_space_is_a_warning(card):
    card.free(card_health.LOW_FREE_BYTES - 4096)
    assert card_health.read().verdict == card_health.WARN
    assert card_health.read().warnings == ["low free space"]

    card.free(card_health.LOW_FREE_BYTES)
    assert card_health.read().verdict == card_health.OK


def test_the_last_mount_on_the_root_counts(card):
    card.mount("1 0 0:2 / / rw - rootfs rootfs rw", ROOT_BTRFS)
    assert card_health.read().fstype == "btrfs"


def test_another_mount_point(card, monkeypatch):
    """The root is ext4 and the btrfs file system is on /mnt/card."""
    asked = []

    def _statvfs(path):
        asked.append(path)
        return SimpleNamespace(f_bavail=GIB // 4096, f_frsize=4096)

    monkeypatch.setattr(card_health.os, "statvfs", _statvfs)
    card.mount(
        "25 1 179:2 / / rw,relatime shared:1 - ext4 /dev/sda1 rw",
        ROOT_BTRFS.replace("/@root / rw", "/@root /mnt/card rw"),
    )

    assert card_health.read().fstype == "ext4"

    health = card_health.read(mount_point="/mnt/card/")

    assert health.fstype == "btrfs"
    assert health.device == DEVICE
    assert health.verdict == card_health.OK
    assert health.free == GIB
    assert asked == ["/", "/mnt/card"]


def test_a_mount_point_with_no_mount(card):
    health = card_health.read(mount_point="/mnt/none")

    assert health.fstype is None
    assert health.errors is None
    assert health.verdict == card_health.UNKNOWN


def test_the_counters_of_all_devices_are_added(card):
    card.errors(devid=1, read_errs=1)
    card.device("sda1", devid=2, sectors=GIB // 512, read_errs=2, write_errs=4)

    health = card_health.read()

    assert health.errors["read_errs"] == 3
    assert health.errors["write_errs"] == 4
    assert health.size == 31 * GIB


def test_a_link_to_the_device(card, tmp_path):
    link = tmp_path / "PIFINDER_SD"
    os.symlink(card.fs / "devices" / "mmcblk0p2", link)
    card.mount(ROOT_BTRFS.replace(DEVICE, str(link)))

    assert card_health.read().verdict == card_health.OK


def test_another_btrfs_file_system_is_not_the_card(card):
    card.mount(ROOT_BTRFS.replace(DEVICE, "/dev/sda1"))

    health = card_health.read()

    assert health.fstype == "btrfs"
    assert health.errors is None
    assert health.verdict == card_health.UNKNOWN


def test_an_ext4_card_has_no_verdict(card):
    card.mount("25 1 179:2 / / rw,relatime - ext4 /dev/mmcblk0p2 rw")

    health = card_health.read()

    assert health.fstype == "ext4"
    assert health.errors is None
    assert health.size is None
    assert health.free == 17 * GIB
    assert health.verdict == card_health.UNKNOWN


def test_an_ext4_card_still_shows_read_only_and_low_space(card):
    card.mount("25 1 179:2 / / ro,relatime - ext4 /dev/mmcblk0p2 ro")
    assert card_health.read().verdict == card_health.FAULT

    card.mount("25 1 179:2 / / rw,relatime - ext4 /dev/mmcblk0p2 rw")
    card.free(MIB)
    assert card_health.read().verdict == card_health.WARN


def test_a_kernel_without_counters_has_no_verdict(card):
    (card.fs / "devinfo" / "1" / "error_stats").unlink()

    health = card_health.read()

    assert health.errors is None
    assert health.verdict == card_health.UNKNOWN
    # The other values do not need the counters.
    assert health.data_used == 9 * GIB


def test_no_kernel_files(monkeypatch, tmp_path):
    monkeypatch.setattr(card_health, "MOUNTINFO", tmp_path / "none")
    monkeypatch.setattr(card_health, "SYSFS_BTRFS", tmp_path / "none")

    def _fail(path):
        raise OSError("no statvfs")

    monkeypatch.setattr(card_health.os, "statvfs", _fail)

    health = card_health.read()

    assert health == card_health.CardHealth()
    assert health.verdict == card_health.UNKNOWN


def test_bad_file_content_does_not_raise(card):
    card.mountinfo.write_text("no separator\n - \n25 1 0:22 / /\n" + ROOT_BTRFS + "\n")
    card.write("devinfo/1/error_stats", "read_errs x\nother 5\n\ncorruption_errs 2\n")
    card.write("allocation/data/bytes_used", "many\n")
    card.write("devices/mmcblk0p2/size", "")

    health = card_health.read()

    assert health.errors["corruption_errs"] == 2
    assert health.errors["read_errs"] == 0
    assert health.data_used is None
    assert health.size is None
    assert health.unallocated is None


@pytest.mark.parametrize(
    "size, text, short",
    [
        (0, "0 MiB", "0M"),
        (410 * MIB, "410 MiB", "410M"),
        (GIB, "1.0 GiB", "1.0G"),
        (17 * GIB + 922 * MIB, "17.9 GiB", "17.9G"),
    ],
)
def test_format_size(size, text, short):
    assert card_health.format_size(size) == text
    assert card_health.format_size(size, short=True) == short


def test_report_of_a_good_card(card):
    health = card_health.read()

    assert card_health.report(health) == "\n".join(
        [
            "Card health: OK",
            "device        /dev/mmcblk0p2 (PIFINDER_SD)",
            "file system   btrfs",
            "mount         read-write",
            "errors        write 0  read 0  flush 0  corruption 0  generation 0",
            "data          9.0 GiB used of 12.0 GiB allocated",
            "metadata      410 MiB used of 1.0 GiB allocated",
            "unallocated   16.0 GiB of 30.0 GiB",
            "free          17.0 GiB",
        ]
    )


def test_report_of_a_bad_card(card, monkeypatch):
    card.mount(ROOT_BTRFS.replace("p2 rw,compress", "p2 ro,compress"))
    card.errors(read_errs=1, corruption_errs=3)
    message = "BTRFS error (device mmcblk0p2): bdev /dev/mmcblk0p2 errs: corrupt 3"
    monkeypatch.setattr(card_health, "kernel_errors", lambda device: (message,))

    lines = card_health.report(card_health.read(kernel_log=True)).splitlines()

    assert lines[0] == (
        "Card health: FAULT (read-only mount, corruption errors, read errors)"
    )
    assert "mount         read-only" in lines
    assert "errors        write 0  read 1  flush 0  corruption 3  generation 0" in lines
    assert lines[-2:] == ["kernel log    BTRFS errors in this boot:", "  " + message]


def test_report_without_btrfs(card):
    card.mount("25 1 179:2 / / rw,relatime - ext4 /dev/mmcblk0p2 rw")

    assert card_health.report(card_health.read()).splitlines() == [
        "Card health: --",
        "device        /dev/mmcblk0p2",
        "file system   ext4",
        "mount         read-write",
        "errors        no counters",
        "free          17.0 GiB",
    ]


def test_report_with_a_clean_kernel_log(card, monkeypatch):
    monkeypatch.setattr(card_health, "kernel_errors", lambda device: ())

    text = card_health.report(card_health.read(kernel_log=True))

    assert text.splitlines()[-1] == "kernel log    no BTRFS error in this boot"


def _journal(monkeypatch, stdout="", returncode=0, error=None):
    """Replace the journalctl call. Returns the list of the commands."""
    commands = []

    def _run(command, **kwargs):
        commands.append(command)
        if error is not None:
            raise error
        return subprocess.CompletedProcess(command, returncode, stdout=stdout)

    monkeypatch.setattr(card_health.subprocess, "run", _run)
    return commands


JOURNAL = "\n".join(
    [
        "mmc0: error -110 whilst initialising SD card",
        "BTRFS error (device loop0): bdev /dev/loop0 errs: wr 0, rd 0, corrupt 1",
        "BTRFS error (device mmcblk0p2): bdev /dev/mmcblk0p2 errs: wr 0, rd 1",
        "BTRFS critical (device mmcblk0p2 state EA): corrupt leaf",
        "BTRFS error (device mmcblk0p21): other device",
    ]
)


def test_kernel_errors_reads_the_kernel_messages_of_this_boot(monkeypatch):
    commands = _journal(monkeypatch, JOURNAL)

    lines = card_health.kernel_errors()

    assert commands == [
        ["journalctl", "-k", "-b", "-p", "err", "-o", "cat", "--no-pager"]
    ]
    assert len(lines) == 4
    assert all(line.startswith("BTRFS") for line in lines)


def test_kernel_errors_of_one_device(monkeypatch):
    _journal(monkeypatch, JOURNAL)

    assert card_health.kernel_errors(DEVICE) == (
        "BTRFS error (device mmcblk0p2): bdev /dev/mmcblk0p2 errs: wr 0, rd 1",
        "BTRFS critical (device mmcblk0p2 state EA): corrupt leaf",
    )


def test_kernel_errors_keeps_the_newest_lines(monkeypatch):
    _journal(monkeypatch, "\n".join(f"BTRFS error {n}" for n in range(9)))

    assert card_health.kernel_errors(limit=2) == ("BTRFS error 7", "BTRFS error 8")


@pytest.mark.parametrize(
    "outcome",
    [
        {"error": FileNotFoundError("journalctl")},
        {"error": subprocess.TimeoutExpired("journalctl", 10)},
        {"returncode": 1},
    ],
)
def test_kernel_errors_without_a_journal(monkeypatch, outcome):
    _journal(monkeypatch, **outcome)

    assert card_health.kernel_errors() is None


def test_main_prints_the_report(card, monkeypatch, capsys):
    _journal(monkeypatch, "")

    assert card_health.main([]) == 0

    out = capsys.readouterr().out.splitlines()
    assert out[0] == "Card health: OK"
    assert out[-1] == "kernel log    no BTRFS error in this boot"


def test_main_with_a_mount_point(card, monkeypatch, capsys):
    _journal(monkeypatch, "")
    card.mount(ROOT_BTRFS.replace("/@root / rw", "/@root /mnt/card rw"))

    assert card_health.main(["/mnt/card"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == "Card health: OK"

    assert card_health.main([]) == 0
    assert capsys.readouterr().out.splitlines()[0] == "Card health: --"
