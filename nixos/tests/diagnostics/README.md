# diagnostics

Tests `nixos/pkgs/diagnostics.nix` (ADR 0038). A diagnostics record must go
to `/var/lib/pifinder/diagnostics`, to `PIFINDER-DIAG.TXT` on the FAT
partition and to the data folder. Each place keeps the 5 newest records. The
script must not fail when it cannot write.

    nix build -L .#checks.x86_64-linux.diagnostics
