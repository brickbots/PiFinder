# card-health

Tests `python/PiFinder/card_health.py` (ADR 0058) with the files of a real
kernel. The VM has a btrfs file system on a second disk. The test fills it,
changes a data block on the disk and mounts it read-only. Each time the
report must have the correct verdict and the correct counters.

    nix build -L .#checks.x86_64-linux.card-health

The VM has the x86_64 kernel of nixpkgs, not the PiFinder kernel. The test
does not show the Status screen.
