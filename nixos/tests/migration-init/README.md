# migration-init

Tests `python/scripts/nixos_migration_init.sh`, the script that a Pi OS
device runs from the migration initramfs (ADR 0039). The script changes the
card from Pi OS to NixOS, and a fault in it can leave a card that does not
start.

The script runs in a chroot with busybox, on a second disk of the VM with a
small Pi OS card: a FAT partition and an ext4 root. Each tool in the chroot
goes through a hook. The test tells the hook to stop at a command, to do a
part of the work of a command, or to make a command fail.

| Case | Expected result |
| --- | --- |
| A run with no fault | The card is NixOS: each file of the tarball, each file of `PiFinder_data` and each setting is in place. No Pi OS file and no work file is left. |
| The tarball has a wrong size or a wrong checksum | Pi OS starts again. The card is as before, with a report on the FAT partition. |
| The check of the ext4 fails, or the root has too little free space | Pi OS starts again. |
| A fault after the conversion | The script stops with a message. The next run continues and gives a correct card. |
| The firmware files cannot be written | The Pi OS files go back on the FAT partition. The next run continues and gives a correct card. |
| The FAT partition cannot be formatted | The display shows that the card needs a new image. |
| A power loss after the conversion (14 places) | The VM stops without a clean shutdown. After the start of the VM the script runs again and gives a correct card. |

    nix build -L .#checks.x86_64-linux.migration-init

The test does not cover the Pi OS versions of the tools (btrfs-progs 5.10,
busybox 1.30) and the firmware of the Pi. [migration-e2e](../migration-e2e/)
has these. It also does not cover a power loss during the write of the FAT
partition: for these few seconds the card has no firmware that starts.
