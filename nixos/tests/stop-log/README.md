# stop-log

Tests `nixos/stop-log.nix`. Each shutdown and restart must write a record to
`/var/lib/pifinder/stop-logs`, with the request of the app and the end of the
journal. The 5 newest records stay.

    nix build -L .#checks.x86_64-linux.stop-log
