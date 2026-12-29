# VM test of nixos/generation-cleanup.nix (nixos_upgrade --cleanup):
# - After a restart with cleanup-pending, the 3 newest generations stay. The
#   older ones and their store paths go. The service runs after the watchdog,
#   which confirms the system in that same boot.
# - With another system in cleanup-pending (a rollback), nothing is deleted.
# - A system that is not confirmed and recovery mode: nothing is deleted and
#   cleanup-pending stays.
#
#   nix build -L .#checks.x86_64-linux.generation-cleanup
{ pkgs, pifinderEnv }:
let
  recoveryFlag = "/run/pifinder-recovery-mode";
  pythonSrc = "${import ../../pkgs/pifinder-src.nix { inherit pkgs; }}/python";
in
{
  name = "generation-cleanup";

  nodes.machine = { lib, ... }: {
    systemd.services.pifinder-generation-cleanup = lib.mkMerge [
      (import ../../generation-cleanup.nix {
        inherit pkgs recoveryFlag;
        pifinderPythonEnv = pifinderEnv;
      })
      { serviceConfig.WorkingDirectory = lib.mkForce pythonSrc; }
    ];
    # It stands in for the watchdog: it needs some seconds, then it confirms
    # the running system.
    systemd.services.pifinder-watchdog = {
      after = [ "multi-user.target" ];
      wantedBy = [ "multi-user.target" ];
      serviceConfig = { Type = "oneshot"; RemainAfterExit = true; };
      script = ''
        sleep 3
        mkdir -p /var/lib/pifinder
        readlink -f /run/current-system > /var/lib/pifinder/confirmed-generations
      '';
    };
    # The store keeps its changes over a restart.
    virtualisation.writableStore = true;
    virtualisation.writableStoreUseTmpfs = false;
  };

  testScript = ''
    STATE = "/var/lib/pifinder"
    PROFILES = "/nix/var/nix/profiles"
    UNIT = "pifinder-generation-cleanup.service"

    def generations():
        return sorted(machine.succeed(f"ls -d {PROFILES}/system-*-link").split())

    def add(name):
        path = machine.succeed(f"echo {name} > /tmp/{name} && nix-store --add /tmp/{name}").strip()
        machine.succeed(f"nix-env -p {PROFILES}/system --set {path}")
        return path

    def exists(path):
        return machine.execute(f"test -e {path}")[0] == 0

    machine.start(allow_reboot=True)
    machine.wait_for_unit("pifinder-watchdog.service")
    paths = [add(f"gen{n}") for n in range(5)]
    before = generations()
    assert len(before) >= 5, before
    system = machine.succeed("readlink -f /run/current-system").strip()

    with subtest("no request: the service does not run"):
        machine.succeed(f"systemctl start {UNIT}")
        assert generations() == before

    with subtest("another system runs: nothing is deleted"):
        machine.succeed(f"echo {paths[4]} > {STATE}/cleanup-pending")
        machine.succeed(f"systemctl start {UNIT}")
        assert generations() == before
        assert not exists(f"{STATE}/cleanup-pending")

    with subtest("not confirmed, or recovery mode: the request stays"):
        machine.succeed(f"echo {system} > {STATE}/cleanup-pending")
        machine.succeed(f"mv {STATE}/confirmed-generations /tmp/ledger")
        machine.succeed(f"systemctl start {UNIT}")
        assert generations() == before
        machine.succeed(f"mv /tmp/ledger {STATE}/confirmed-generations")
        machine.succeed("touch ${recoveryFlag}")
        machine.succeed(f"systemctl start {UNIT}")
        assert generations() == before
        assert exists(f"{STATE}/cleanup-pending")

    with subtest("after the restart, the 3 newest generations stay"):
        # Only the watchdog of the next boot confirms the system.
        machine.succeed(f"rm {STATE}/confirmed-generations")
        machine.reboot()
        machine.wait_until_fails(f"test -e {STATE}/cleanup-pending", timeout=120)
        machine.succeed(f"test -s {STATE}/confirmed-generations")
        assert generations() == before[-3:], generations()
        assert [exists(p) for p in paths] == [False, False, True, True, True]
        assert "ordering cycle" not in machine.succeed("journalctl -b")
  '';
}
