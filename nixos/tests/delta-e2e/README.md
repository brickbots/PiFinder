# delta-e2e

Tests an upgrade with deltas, on an x86_64 or aarch64 dev machine. The
script downloads the base system into a separate test store. Then it runs
the real upgrade steps in bwrap: the dry run, the delta download from
`deltas.pifinder.io` and the build. It does not activate or reboot. Your own
`/nix/store` does not change.

    nixos/tests/delta-e2e/run.sh <base-toplevel> <target-toplevel>

| File | Role |
| --- | --- |
| `run.sh` | Makes the test store and starts the harness in bwrap. |
| `harness.py` | Runs the upgrade steps of `nixos_upgrade.py`. |

Work files: `$DELTA_E2E_DIR` (default `/tmp/pifinder-delta-e2e`).
