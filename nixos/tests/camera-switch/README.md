# camera-switch

Tests `nixos/pkgs/camera-switch.nix`. The camera switch must make the boot
entry of the selected camera the default entry.

The test uses fake systems with the real extlinux builder. It covers a switch
from the base system and from each camera, a rollback, two builds and an
unknown camera.

    nix build -L .#checks.x86_64-linux.camera-switch
