# migration-e2e

Simulates the full move from a Pi OS 2.6.x card to NixOS (ADR 0039), under
QEMU raspi4b. It uses a released Pi OS image, the Pi OS migration scripts and
the migration tarball and full system of this flake.

    sudo -v
    nixos/tests/migration-e2e/run.sh <PiFinder_2.6.3.img> <Pi OS checkout> [stage]

The Pi OS checkout is a checkout of the brickbots `release` branch, or of
the branch with the migration scripts to test.

| Stage | What it does |
| --- | --- |
| `card` | Copies the image to a small 16 GB card (15.2 × 10⁹ bytes). |
| `prepare` | Adds test settings to the card (an AP name, a WiFi network, an SSH key), builds the tarball and runs `nixos_migration.sh`. |
| `init` | Boots the migration initramfs. The card becomes btrfs. With the scripts of Pi OS 2.6.5 and later, QEMU stops one time during the extraction, as a power loss, and the second boot must continue. |
| `firstboot` | Checks U-Boot, then boots the migration system. First boot switches to the full system. |
| `full` | Boots the full system with fake hardware. The PiFinder app must start, and the boot watchdog must confirm the system. Then it checks the settings that the move carries over, for example the WiFi networks, and that the WiFi repair ran. |
| `packs` | Boots again and checks that the kept catalog images become data packs. |

It takes about 3 hours and needs about 40 GB of free space. Snapshots after
`init` and `firstboot` let you run a later stage again without the long
conversion.

Options:

- `MIGRATION_E2E_TARBALL`: test this tarball, for example from a release.
- `MIGRATION_E2E_SYSTEM`: test this full system.
- `MIGRATION_E2E_DIR`: work files (default `/var/tmp/pifinder-migration-e2e`).

The header of `run.sh` tells what QEMU cannot do and how the script works
around it.
