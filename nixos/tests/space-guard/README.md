# space-guard

Tests `nixos/pkgs/space-guard.nix`. On a full card, the guard must delete
store paths that nothing uses and the delta work files. It must keep the
paths of a profile and write a diagnostics record. With enough free space,
it deletes nothing.

    nix build -L .#checks.x86_64-linux.space-guard
