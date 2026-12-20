# A NixOS card is FAT firmware plus a btrfs root; the migration converts the Raspbian root in place

**Status:** decided 2026-09-26, built. The SD images and the migration write the btrfs root `PIFINDER_SD`.

## Card layout

Every NixOS PiFinder card has two partitions:

- **Partition 1:** FAT, label `FIRMWARE`. It holds only what the boot ROM and the GPU firmware must read: `config.txt`, `start*.elf`, the DTBs, the armstub and U-Boot. The boot ROM reads only FAT, so this partition must stay. It is written at install or migration, and again only by a firmware or U-Boot update.
- **Partition 2:** btrfs, label `PIFINDER_SD`. It holds everything else, including `/boot` with `extlinux.conf`, the kernels and the initrds. U-Boot reads them with `sysboot mmc 0:2`.

We use btrfs for the root because:

- it checksums data and metadata, so it finds a corrupt block and does not return it;
- its copy-on-write updates leave a file old or new after a power cut. `/boot` changes on each generation switch, so this matters;
- it gives reflink copies, compression and subvolume snapshots. The migration and the data packs use them ([ADR 0040](./0040-data-packs.md)).

The root is mounted as `/dev/mmcblk0p2`, not by label. The SD card and the eMMC of the Pi 4 and the CM4 are both `mmcblk0`.

`/home/pifinder/PiFinder_data` is its own subvolume. Everything else is on the top level. The system needs no subvolume, because NixOS generations give it rollback.

## Migration

The migration moves a Raspbian PiFinder to NixOS once. A Raspbian card runs ext4 and stays on 2.6.4 until it migrates. So no NixOS system needs ext4.

1. **Trigger:** the Software screen offers the migration when the flag `nixos_migration` in `migration_gate.json` on the upstream `release` branch is true. Pressing square 7 times offers it without the gate. Pi OS up to 2.6.3 reads only the old flag `nixos_for_everyone`, which stays false, so such a Pi must update to a version with the btrfs migration first. Each Pi OS release finds the tarball under its own key pair in the manifest (`nixos/RELEASE.md`). The manifest has no pair for 2.6.4, so such a Pi must update to 2.6.5 first.
2. **Prepare (Raspbian):** download the migration tarball of the chosen release, check its sha256, build a migration initramfs on the boot partition, add it to `config.txt`, and reboot.
3. **Convert (initramfs):** `btrfs-convert` changes partition 2 from ext4 to btrfs in place, so the files stay, `PiFinder_data/catalog_images` included. The initramfs then:
   - creates the `PiFinder_data` subvolume and reflink-copies the kept data into it;
   - deletes the Raspbian system files;
   - extracts the NixOS system from the tarball;
   - grows the file system if the partition was not grown;
   - formats partition 1 as FAT `FIRMWARE` and copies the firmware.

   The partition table stays as it is, so the FAT partition keeps its Raspbian size (256 or 512 MB).

   **Faults and power loss (Pi OS 2.6.5).** Before the conversion, the initramfs checks the tarball (size and sha256), the ext4 and the free space of the ext4. The new system must fit in that free space, because the rollback image keeps each block of Raspbian. A fault there restores the Raspbian boot files and starts Raspbian again, with a report in `nixos_migration_failed.txt` on the FAT partition. After the conversion there is no way back, so the initramfs can continue instead: each step writes a marker in `/.migration-state` on the btrfs, the settings of Raspbian go there before its files are deleted, and the FAT partition is written last. Until then the FAT partition still starts the initramfs. A unit that loses power starts it again, and a run that finds btrfs on partition 2 continues after the last marker. A fault after the conversion shows "Power off+on to retry". The initramfs keeps a copy of the Raspbian files of the FAT partition on the btrfs. If the new files cannot be written, the copy goes back, so the retry is possible. One window stays: a power loss during the write of the FAT partition (a few seconds) leaves a card that does not start.

   **The Raspbian WiFi files.** The first NixOS boot completes the migrated networks from the Raspbian `wpa_supplicant.conf` and `hostapd.conf` (`pifinder-wifi-repair`). The repair and the converter of 2.6.5 read these files and write each NetworkManager keyfile with one Python module, `python/PiFinder/pios_wifi.py`, with the name and password rules of `python/PiFinder/wifi_spec.py`. The migration system has a Python without packages (`python3Minimal`) for it. The repair has three sources, in this order: the copy that the initramfs of 2.6.5 keeps in `/var/lib/pifinder/migrated-wifi`, the ext4 image `/ext2_saved/image`, and a repaired reflink copy of that image. The third is for a fault of `btrfs-convert` 5.10: it stores wrong checksums for some ranges of the image, and a read gives an I/O error. The migration simulation showed this on a 16 GB card on 2026-12-17. Before that date the repair wrote no message for it and marked itself done.
4. **First boot:** a minimal migration system boots. It reads the update manifest, takes the newest entry of the best channel (stable, then beta, then the unstable trunk), downloads that full system, switches to it and reboots. The minimal system carries a built-in target only as a fallback when the manifest cannot be read.
5. **Cleanup:** after the first confirmed generation, a service deletes the `ext2_saved` subvolume that `btrfs-convert` left for rollback. In the same boot a second service runs one balance of the chunks under 50 % use, at idle priority. There is no defragment: the only converted data left is `PiFinder_data`, nearly all JPEGs, which do not compress. The system files were written after the conversion and are btrfs extents with zstd already.

**Tarball.** It holds the minimal migration system, not the full system, so it never goes stale: the full system comes from the manifest. CI builds it straight from the Nix closure (a `boot/` folder with the firmware and a `rootfs/` folder with the store paths), without an SD image and without a loop mount. It is published as an asset with a `.sha256` sidecar on the release that builds it, and the manifest names it per entry as `migration_v2_url` (2.6.3 and older read `migration_url` and must not find a tarball). One tarball serves many releases: a release builds a new one only when the migration itself changes (`new_migration_tarball` in `release.yml`), and the other releases name the newest tarball. `nixos/RELEASE.md` lists when a new tarball is needed.

## Considered options

- **ext4 root (NixOS ADR 0007), superseded.** Atomic renames, but no checksums, reflinks or snapshots.
- **btrfs for everything, rejected.** The boot ROM cannot read btrfs.
- **Subvolumes for `/nix` and the system, rejected.** A snapshot of `/nix` holds gigabytes of old store paths, and generations already cover the system.
- **Root by label, rejected.** A build that names a label the card does not have stops in the initrd, before the watchdog runs. On 2026-09-26 a `NIXOS_SD` build left a `PIFINDER_SD` card with a black screen.
- **Format partition 2 with `mkfs.btrfs`, rejected.** Simpler, but it deletes the catalog images (up to 5 GB). They do not fit in RAM during a format.
- **Tarball cut from a loop-mounted SD image, rejected.** The image is only an intermediate step, and the loop mount needs `sudo` in CI.
- **Tarball with the full system, rejected.** About 1.4 GB per release, and it freezes the migrated version.
- **Tarball built once at a fixed URL, rejected.** It has no version, notes or checksum record.
- **A pinned store path in the tarball, rejected.** In the short-retention cache it is garbage-collected while the tarball is still published. In the retained cache, every test build stays for ever.

## Consequences

- The system supports only btrfs and vfat, and its initrd carries only btrfs. ext4 stays in the kernel config: removing it needs a kernel rebuild for a few kB.
- The upgrade refuses a build whose `etc/fstab` root does not match the mounted root (`check_root_mountable` in `nixos_upgrade.py`). `pifinder-first-boot` must make the same check.
- U-Boot must read btrfs, because `extlinux.conf` and the kernels are on partition 2.
- The SD images must create btrfs `PIFINDER_SD` with the `PiFinder_data` subvolume, so flashed and migrated cards are the same apart from the FAT size.
- The upgrade takes a read-only snapshot of `PiFinder_data` before it switches, into `/.snapshots/PiFinder_data-<UTC time>-<target hash>` on the same file system, and keeps the newest two. A failed snapshot only logs a warning. The restore is manual (below).

## Restore of PiFinder_data from a snapshot

There is no automatic restore: only a person can tell if the data after an upgrade is wrong. As root on the device:

```sh
ls /.snapshots/                      # pick the snapshot before the bad upgrade
systemctl stop pifinder
btrfs subvolume snapshot /.snapshots/PiFinder_data-<time>-<hash> /home/pifinder/PiFinder_data.restore
mv /home/pifinder/PiFinder_data /home/pifinder/PiFinder_data.broken
mv /home/pifinder/PiFinder_data.restore /home/pifinder/PiFinder_data
systemctl start pifinder
btrfs subvolume delete /home/pifinder/PiFinder_data.broken   # when the data is good
```

The snapshot itself stays read-only; the restore makes a writable snapshot of it. A rename of a subvolume on the same file system is instant.
- Anything that reads the tarball must not assume the Raspbian layout: `boot/` is the firmware, and `rootfs/boot` holds the kernels and `extlinux.conf`. On 2026-07-05 the first real migration failed on this.
- The kept `PiFinder_data/catalog_images` become the catalog image pack on the first NixOS boot, by reflink copies and without a download ([ADR 0040](./0040-data-packs.md)). The snapshots of `PiFinder_data` are the reason for reflinks: a real copy would hold the images twice.
- The migration must write `/var/lib/pifinder/camera-type` from the Raspbian `config.txt`. `device.nix` expects it, and no migration code writes it today.
- `btrfs-convert` needs free space and RAM. It must be tested on full cards and on a Pi with 1.8 GB of RAM before the gate opens.

Replaces NixOS ADR 0003 and 0004 (migration tarball) and 0007 (boot on ext4).
