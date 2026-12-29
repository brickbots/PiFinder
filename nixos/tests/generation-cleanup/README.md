# generation-cleanup

Tests `nixos/generation-cleanup.nix`. After an upgrade and a restart, the
service must keep the 3 newest generations and delete the older ones with
their store paths. It must wait for the watchdog. It must delete nothing when
another system runs, when the system is not confirmed, or in recovery mode.

    nix build -L .#checks.x86_64-linux.generation-cleanup
