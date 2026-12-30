# VM test of python/PiFinder/card_health.py (ADR 0058) with the files of a
# real kernel and a real btrfs file system on a second disk:
# - The root of the VM is not btrfs: no verdict.
# - A new btrfs file system: OK.
# - A full file system: WARN.
# - A data block that changed on the disk: the kernel counts a corruption
#   error when it reads the file, and the verdict is FAULT. The report has
#   the kernel message.
# - A read-only mount: FAULT.
# - After `btrfs device stats -z`: OK again.
# The module runs as a file with the plain python3, so the test also shows
# that it needs only the standard library.
#
#   nix build -L .#checks.x86_64-linux.card-health
{ pkgs, ... }:
let
  cardHealth = ../../../python/PiFinder/card_health.py;
in
{
  name = "card-health";

  nodes.machine = {
    environment.systemPackages = [ pkgs.btrfs-progs pkgs.python3 ];
    boot.supportedFilesystems = [ "btrfs" ];
    # /dev/vdb, 2 GiB.
    virtualisation.emptyDiskImages = [ 2048 ];
  };

  testScript = ''
    DISK = "/dev/vdb"
    CARD = "/mnt/card"
    # The text that finds the data block of the test file on the disk.
    MARKER = "CARD-HEALTH-TEST-BLOCK"


    def report(mount_point=CARD):
        return machine.succeed(f"python3 ${cardHealth} {mount_point}")


    def verdict(mount_point=CARD):
        return report(mount_point).splitlines()[0]


    def errors():
        """The counters of the report: {"write": 0, "read": 0, ...}."""
        row = next(line for line in report().splitlines() if line.startswith("errors"))
        words = row.split()[1:]
        return {name: int(count) for name, count in zip(words[::2], words[1::2])}


    machine.wait_for_unit("multi-user.target")
    machine.succeed(f"mkfs.btrfs -L PIFINDER_SD {DISK}")
    machine.succeed(f"mkdir -p {CARD} && mount {DISK} {CARD}")

    with subtest("a root that is not btrfs has no verdict"):
        out = report("/")
        assert out.splitlines()[0] == "Card health: --", out
        assert "errors        no counters" in out, out

    with subtest("a new btrfs file system is OK"):
        out = report()
        assert out.splitlines()[0] == "Card health: OK", out
        assert f"device        {DISK} (PIFINDER_SD)" in out, out
        assert "file system   btrfs" in out, out
        assert "mount         read-write" in out, out
        assert "unallocated   " in out and " of 2.0 GiB" in out, out
        assert "kernel log    no BTRFS error in this boot" in out, out
        assert errors() == dict.fromkeys(
            ["write", "read", "flush", "corruption", "generation"], 0
        ), out

    with subtest("a full file system is a WARN"):
        machine.execute(f"dd if=/dev/zero of={CARD}/fill bs=1M; sync")
        assert verdict() == "Card health: WARN (low free space)", report()
        machine.succeed(f"rm {CARD}/fill && btrfs filesystem sync {CARD}")
        machine.wait_until_succeeds(
            f"python3 ${cardHealth} {CARD} | grep -qx 'Card health: OK'"
        )

    with subtest("a changed data block is a FAULT"):
        # 64 KiB is too large for an inline extent, so the data is in a data
        # block. A file system on one disk keeps one copy of a data block, so
        # the kernel cannot repair it.
        machine.succeed(
            f"(echo {MARKER}; head -c 65536 /dev/urandom) > {CARD}/data.bin"
        )
        machine.succeed(f"umount {CARD}")
        offset = int(
            machine.succeed(f"grep -abo -m1 {MARKER} {DISK} | cut -d: -f1").strip()
        )
        machine.succeed(
            f"printf DAMAGED | dd of={DISK} bs=1 seek={offset} conv=notrunc"
        )
        machine.succeed(f"mount {DISK} {CARD}")
        assert verdict() == "Card health: OK", report()

        # The kernel finds the bad checksum only when something reads the file.
        machine.fail(f"cat {CARD}/data.bin > /dev/null")
        assert verdict() == "Card health: FAULT (corruption errors)", report()
        counters = errors()
        assert counters.pop("corruption") >= 1, report()
        assert not any(counters.values()), report()
        machine.wait_until_succeeds(
            f"python3 ${cardHealth} {CARD} | grep -q 'BTRFS error (device vdb)'"
        )
        assert "kernel log    BTRFS errors in this boot:" in report()

    with subtest("the counters stay after a new mount"):
        machine.succeed(f"umount {CARD} && mount {DISK} {CARD}")
        assert verdict() == "Card health: FAULT (corruption errors)", report()

    with subtest("a read-only mount is a FAULT"):
        machine.succeed(f"mount -o remount,ro {CARD}")
        out = report()
        assert out.splitlines()[0] == (
            "Card health: FAULT (read-only mount, corruption errors)"
        ), out
        assert "mount         read-only" in out, out
        machine.succeed(f"mount -o remount,rw {CARD}")

    with subtest("btrfs device stats -z sets the verdict back to OK"):
        machine.succeed(f"rm {CARD}/data.bin && btrfs device stats -z {CARD}")
        assert verdict() == "Card health: OK", report()
  '';
}
