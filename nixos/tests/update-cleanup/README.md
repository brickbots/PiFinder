# update-cleanup

Tests the clean-up of old versions at the end of an update
(`nixos_upgrade.cleanup_old_generations`) with the real Nix, on btrfs as on
the SD card. The 3 newest generations stay, the older ones go, and the status
file goes up to 100%.

    nix build -L .#checks.x86_64-linux.update-cleanup
