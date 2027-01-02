# file-share

Tests `nixos/file-share.nix` and `nixos/pkgs/share-password.nix`. A client on
the network needs the login password for the SMB share. The test changes the
password in each possible way. An old password must never work on the share.

    nix build -L .#checks.x86_64-linux.file-share
