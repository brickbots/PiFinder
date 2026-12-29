# The unit pifinder-generation-cleanup (PiFinder/nixos_upgrade.py --cleanup).
# services.nix and the VM test (tests/generation-cleanup) use it.
{ pkgs, pifinderPythonEnv, recoveryFlag }:
{
  description = "Delete old PiFinder generations after an upgrade";
  # multi-user.target in after: pifinder-watchdog runs after
  # multi-user.target, so naming both avoids an ordering cycle (services.nix).
  after = [ "multi-user.target" "pifinder-watchdog.service" ];
  # The packs start after it: a pack download registers each shard as a root
  # only at its end, and a garbage collection must not delete them before.
  before = [ "pifinder-packs.service" ];
  wantedBy = [ "multi-user.target" ];
  unitConfig.ConditionPathExists = [
    "/var/lib/pifinder/cleanup-pending"
    # Recovery mode (ADR 0038) deletes no generation.
    "!${recoveryFlag}"
  ];
  serviceConfig = {
    Type = "oneshot";
    # Yield CPU and SD-card I/O to live observing (camera, solver, UI).
    Nice = 19;
    IOSchedulingClass = "idle";
    CPUWeight = 20;
    WorkingDirectory = "/home/pifinder/PiFinder/python";
    ExecStart = "${pifinderPythonEnv}/bin/python -m PiFinder.nixos_upgrade --cleanup";
  };
  path = with pkgs; [ nix coreutils ];
}
