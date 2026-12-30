# VM test of the clean-up of old versions at the end of an update
# (nixos_upgrade.cleanup_old_generations) with the real Nix:
# - The 3 newest generations stay. The older ones and their paths go.
# - The status goes from "cleaning" to "cleaning <n>/<n>". The figures come
#   from the position of Nix in /nix/store/.links, so this test finds a Nix
#   version that reads that folder in another way.
#
#   nix build -L .#checks.x86_64-linux.update-cleanup
{ pkgs, pifinderEnv }:
let
  pythonSrc = "${import ../../pkgs/pifinder-src.nix { inherit pkgs; }}/python";
  # Runs the clean-up on the store in /mnt and prints each status.
  run = pkgs.writeText "run-cleanup.py" ''
    from pathlib import Path
    from PiFinder import nixos_upgrade

    # The disk of the VM is fast.
    nixos_upgrade.POLL_SECONDS = 0.005
    nixos_upgrade.STORE_LINKS = Path("/mnt/nix/store/.links")
    nixos_upgrade.SYSTEM_PROFILE = "/mnt/nix/var/nix/profiles/system"
    nixos_upgrade.write_status = lambda status: print(status, flush=True)
    nixos_upgrade.cleanup_old_generations()
  '';
in
{
  name = "update-cleanup";

  nodes.machine = {
    # A store on btrfs, as on the SD card.
    virtualisation.emptyDiskImages = [ 2048 ];
    virtualisation.memorySize = 2048;
    boot.supportedFilesystems = [ "btrfs" ];
    nix.settings.auto-optimise-store = true;
  };

  testScript = ''
    NIX = "export NIX_REMOTE='local?root=/mnt'; "
    PROFILE = "/mnt/nix/var/nix/profiles/system"
    LINKS = "/mnt/nix/store/.links"

    machine.wait_for_unit("multi-user.target")
    machine.succeed("mkfs.btrfs -q /dev/vdb && mkdir -p /mnt && mount /dev/vdb /mnt")

    def add(name, files):
        machine.succeed(
            f"mkdir -p /tmp/{name} && cd /tmp/{name} && "
            f"for i in $(seq {files}); do echo {name} $i > $i; done"
        )
        path = machine.succeed(f"{NIX} nix-store --add /tmp/{name}").strip()
        machine.succeed(f"mkdir -p $(dirname {PROFILE}); {NIX} nix-env -p {PROFILE} --set {path}")
        return path

    def links():
        return int(machine.succeed(f"ls -U {LINKS} | wc -l"))

    paths = [add(f"gen{n}", 6000) for n in range(5)]
    before = links()
    assert before >= 30000, before

    out = machine.succeed(
        f"{NIX} PYTHONPATH=${pythonSrc} ${pifinderEnv}/bin/python ${run}"
    ).splitlines()
    print(out)
    kept = [machine.execute(f"test -e /mnt{p}")[0] == 0 for p in paths]
    assert kept == [False, False, True, True, True], kept
    assert links() <= before - 12000
    assert out[0] == "cleaning", out
    figures = [tuple(map(int, s.split()[1].split("/"))) for s in out if "/" in s]
    assert figures, out
    assert figures == sorted(figures), out
    assert all(0 < done <= total for done, total in figures), out
  '';
}
