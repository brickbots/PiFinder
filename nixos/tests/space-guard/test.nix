# VM test of nixos/pkgs/space-guard.nix:
# - With enough free space, the guard deletes nothing.
# - On a full card, it deletes a store path that no root holds and the delta
#   work files, keeps a store path that a profile holds, and writes a
#   diagnostics record.
# The test gives the free-space limit on the command line, so that it needs
# no full disk.
#
#   nix build -L .#checks.x86_64-linux.space-guard
{ pkgs, ... }:
let
  guard = import ../../pkgs/space-guard.nix {
    inherit pkgs;
    lowSpaceBytes = 256 * 1024 * 1024;
    diagnostics = import ../../pkgs/diagnostics.nix { inherit pkgs; };
  };
in
{
  name = "space-guard";

  nodes.machine = {
    environment.systemPackages = [ guard ];
    nix.settings.experimental-features = [ "nix-command" ];
  };

  testScript = ''
    machine.wait_for_unit("multi-user.target")

    # A path that no root holds (a failed download leaves such paths) and a
    # path that a profile holds (a generation).
    dead = machine.succeed("echo dead > /tmp/dead && nix-store --add /tmp/dead").strip()
    kept = machine.succeed("echo kept > /tmp/kept && nix-store --add /tmp/kept").strip()
    machine.succeed(f"nix-env -p /nix/var/nix/profiles/test --set {kept}")
    machine.succeed("mkdir -p /var/lib/pifinder/delta-work/pifinder-delta.x")

    with subtest("enough free space: nothing is deleted"):
        machine.succeed("pifinder-space-guard 1")
        machine.succeed(f"test -e {dead}")
        machine.fail("test -e /var/lib/pifinder/diagnostics")
        machine.succeed("test -d /var/lib/pifinder/delta-work")

    with subtest("a full card: unused paths and delta files are deleted"):
        out = machine.succeed("pifinder-space-guard 999999999999999")
        assert "SD card full" in out, out
        machine.fail(f"test -e {dead}")
        machine.succeed(f"test -e {kept}")
        machine.fail("test -e /var/lib/pifinder/delta-work")
        machine.succeed("ls /var/lib/pifinder/diagnostics | grep -- '-space-freed.txt$'")

    with subtest("a second run with nothing to delete writes no duplicate record"):
        before = machine.succeed("ls /var/lib/pifinder/diagnostics").split()
        machine.succeed("pifinder-space-guard 999999999999999")
        after = machine.succeed("ls /var/lib/pifinder/diagnostics").split()
        assert after == before, (before, after)
  '';
}
