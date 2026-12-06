# Plan: btrfs cards, btrfs migration and data packs

The design is in [ADR 0039](../../adr/0039-card-layout-and-migration.md) (card layout and migration) and [ADR 0040](../../adr/0040-data-packs.md) (data packs). This plan lists the work in order. Each step is one PR against `nixos`, unless it says otherwise. A step starts only when the steps it needs are merged.

## Done (2026-09-26)

- #70: the upgrade refuses a build whose root it cannot mount.
- #72: the `nixos` system is btrfs-only, with the root on `/dev/mmcblk0p2`.

## Part A: btrfs cards and migration

**A1. First-boot root check.** `pifinder-first-boot` (`nixos/device.nix`) runs `check_root_mountable` before it switches. Needs nothing. Check: a unit test for the refusal, and a first boot in the e2e harness if possible.

**A2. U-Boot reads btrfs.** Confirm that `ubootSD` (`flake.nix`) has `CONFIG_FS_BTRFS` and that `sysboot mmc 0:2` finds `extlinux.conf` on btrfs. Add the option if it is missing. Needs nothing. Check: build `ubootSD` and read its config; boot a btrfs card.

**A3. Migration system on btrfs.** `mkPifinderMigration` and `nixos/device.nix`: root `/dev/mmcblk0p2` as btrfs, btrfs in the initrd, `btrfs-progs` in the system. Needs A2. Check: `nix eval` of the root; build the initrd and read its file system list.

**A4. SD images on btrfs.** `images.pifinder` and `images.pifinder-migration`: `sdImage.rootFilesystemCreator = make-btrfs-fs.nix`, label `PIFINDER_SD`, the `PiFinder_data` subvolume, and a `fileSystems."/"` override (the sd-image module fixes it to ext4). Needs A2 and A3. Open: does `make-btrfs-fs.nix` create subvolumes, or must a first-boot service create it? Check: build the image, loop-mount it, and read the label, the file system and the subvolumes; boot it on a Pi.

Status (2026-09-27): done in code, not yet booted on a Pi. `nixos/sd-image.nix` makes the root btrfs `PIFINDER_SD`, mounted as `/dev/mmcblk0p2`, and grows it at first boot with `btrfs filesystem resize max` (the nixpkgs service uses `resize2fs`). The open question has an answer: `make-btrfs-fs.nix` makes no subvolumes, so `nixos/pkgs/make-pifinder-btrfs-fs.nix` passes `--subvol rw:home/pifinder/PiFinder_data` and `--compress zstd:1` to `mkfs.btrfs`. `release.yml` publishes the lean image. The full image (`images.pifinder-full`) has the data packs (B8).

**A5. Tarball from the closure.** A derivation that writes `boot/` (firmware, U-Boot, `config.txt`) and `rootfs/` (the migration system's store paths, the registration file, the first-boot target), packed as `.tar.zst`. `release.yml` uses it, with no loop mount. The 800 MB budget and the `.sha256` sidecar stay. Needs A3. Check: compare the file list with a tarball cut from today's image; run the migration init against it in a test (A7).

**A6. Migration init converts in place.** `python/scripts/nixos_migration.sh` and `nixos_migration_init.sh`. This goes to the Raspbian line on `brickbots/PiFinder` `main`, through the migration PR. The steps:
- `btrfs-progs` in the initramfs; `e2fsck`, `resize2fs` and `mke2fs` go.
- `btrfs-convert -L PIFINDER_SD /dev/mmcblk0p2`.
- Create the `PiFinder_data` subvolume and reflink-copy the kept data into it.
- Delete the Raspbian system files, extract the tarball's `rootfs/`, and resize with `btrfs filesystem resize max` if the partition grew.
- Format partition 1 as FAT `FIRMWARE`, copy the firmware, and write `/var/lib/pifinder/camera-type` from the Raspbian `config.txt`.
- Before the point of no return, a failure restores `config.txt` and boots Raspbian. After it, `btrfs-convert -r` can still roll back while `ext2_saved` exists. Decide if the init uses that.
- The preflight in `nixos_migration_calc.py` checks the free space that `btrfs-convert` needs.

Needs A3 and A5. Open: the free space and RAM that `btrfs-convert` needs on a full 16 GB and 32 GB card. Check: A7.

**A7. Migration test on a spare Pi.** A Raspbian card at 2.6.4 with `catalog_images` and observations, then the migration. Check:
- the images and observations are kept;
- the camera is right;
- the first boot switches to the full system;
- a second card that is nearly full;
- the RAM peak on 1.8 GB.

Needs A1 to A6 and a spare Pi. Nothing opens the gate before this passes.

**A8. Cleanup after migration.** Done in two parts. `pifinder-migration-cleanup` deletes `ext2_saved` when the generation is confirmed (#76; its ordering cycle with the watchdog, which made systemd delete the job at each boot, is fixed in this PR). `pifinder-btrfs-tidy` then runs `btrfs balance start -dusage=50 -musage=50 /` once, at idle priority, and logs the duration and the load to `PiFinder_data/logs/btrfs-tidy.log`. No defragment (see ADR 0039). Check: on the A7 card, the free space before and after, and the log.

**A9. Snapshot of user data before an upgrade.** Done. `nixos_upgrade.py` takes a read-only snapshot of `PiFinder_data` into `/.snapshots` before it switches, and keeps the last two. The restore is manual (ADR 0039, "Restore of PiFinder_data from a snapshot"). Check: unit tests; an upgrade on a btrfs card shows the snapshot in `/.snapshots`.

**A10. U-Boot bootcount (ADR 0038 gap).** Built: `BOOTCOUNT_FS` with a file on the FAT partition, `altbootcmd` with the previous generation's entry, reset by the watchdog, and `pifinder-uboot-update` for devices that have an older U-Boot. Needs A2. Check: install a build that stops in the initrd on a test card, and see that the fourth boot starts the previous entry.

## Part B: data packs

Revised 2026-12-05 with ADR 0040. The differ replaces the chunk transfer, so the old steps B1 (chunk format) and B7 (chunk transfer) are gone.

**B1. Catalog image shards in CI.** A script cuts the POSS images of the tarball on `files.pifinder.eu` into 40 shards (4 per folder, by `sha256(file name)`), writes one `tar.zst` per shard and uploads them. Nix fetches each shard as a fixed-output derivation, the same way as `gaia-stars.nix` on `deepchart`, and a small derivation joins them into the pack. CI pushes the shards and the pack to `pifinder-release`. The shards and the cache are on one server, so CI fetches one shard at a time and pushes two at a time. Needs nothing. Check: each shard is below 256 MiB; `nix path-info` on the cache shows them signed. Status (2026-12-05): built (#145). Changed 2026-12-06: CI uploads the shards and the pack to the pack cache, the public S3 bucket `pifinder-packs`, not to Attic. Attic sends each download through the server. The first upload needs the AWS and signing secrets.

**B2. Pack list in the system.** `/etc/pifinder/packs.json` with the name, format version, size, store path and `inFullImage` of each pack, written without a Nix reference. Needs B1. Check: the pack paths are not in `nix path-info -r` of the system; the list has them. Status (2026-12-05): built. The list also has each shard with its NAR hash and NAR size, for B7. The system derivation graph has no pack derivation.

**B3. `pifinder-packs` service.** The selection in `/var/lib/pifinder/pack-selection.json`, one profile per pack, a free-space check, `nix build --max-jobs 0`, `nix-env --set`, "Delete" with `nix-store --delete` of the pack and its shards (no full garbage collection), removal of retired packs when no kept generation lists them, and `/run/pifinder/packs-status.json` with the bytes from `--log-format internal-json`. It runs on a selection change, after each system switch, and at boot when the network is up. Needs B2. Check: unit tests; on a Pi, download and delete a pack and read the free space. Status (2026-12-05): built. The app writes a new selection to `/run/pifinder/pack-selection-request.json` and restarts the service with sudo; the service copies it to the selection file. A timer starts the service 1 minute after boot and each hour. `nixos/tests/packs` checks a download, an update, a delete and the offline case in a VM. Not yet on a Pi.

**B4. Differ for pack shards.** The update session also covers the pack paths of the target system, and the device fetches patches for changed shards from the old shard of the same name. Needs B3. Check: an e2e test like `nixos/tests/delta-e2e`, with a pack where a few images changed; the bytes downloaded. Status (2026-12-05): built in the device code only. The pack is the target of its own differ session, so the server needs no change. All shards have the same stem, so the device names the base of each shard: the old shard of the same name. Not tested against the differ: `delta-e2e` uses the live server.

**B5. App reads images from the pack.** `cat_images.py` reads from `/nix/var/nix/profiles/packs/catalog-images`, then from the old `PiFinder_data/catalog_images`. The image view of an object without an image shows "No image" and "Hold ■ then → : Data packs", or "Downloading 37%" during a download. The marking menu of the object screen gets "Data packs" in its right slot. Needs B3. Check: UI tests for each state. Status (2026-12-05): built. The lookup order is the pack, then an adopted shard (B7), then the old folder. The marking menu label is "Packs": the slot fits 8 characters. The image view checks once per second for the image and the progress. Unit tests for each state. Not yet on a Pi.

**B6. Tools > Data packs screen.** Packs only, in a list like a menu, with a check mark when installed and an hourglass when busy. The screen of a pack shows the size, the free space, "Not installed", "37% of 4.0 GB", "Installed", "Needs <size>", the actions "Download", "Retry" and "Delete", and the question "Frees 4.0 GB. To use it again, download 4.0 GB." before a delete. Nothing downloads before "Download" on a lean card. Needs B3. Check: UI module tests; on a Pi, a lean card. Status (2026-12-05): built. "Delete" during a download asks "Stops the download." first, and the focus of each question starts on Cancel. A failed pack offers Retry and Delete. Unit tests and the UI module sweep pass. Not yet on a Pi.

**B7. Adoption on a migrated card.** A one-time service on the first NixOS boot, before `pifinder-packs` downloads anything. Per shard: hard links in the shape of the shard, `nix-hash`, and only on a match a reflink copy into the store in a private mount namespace, `nix-store --register-validity`, `nix-store --verify-path`, then delete the originals of that shard. Needs B2, B3 and A6. Check: in the e2e harness, a card with all images, one that misses some, and one with other bytes; on the A7 card, the pack installs with no download and no extra space. Status (2026-12-05): built. The first run of `pifinder-packs` does the adoption; it needs no hard links, because the NAR hash is computed from the kept files directly. Each adopted shard gets a root in `/nix/var/nix/gcroots/pifinder-packs`, and the app reads it there until the pack is installed. `nixos/tests/packs` adopts one shard and downloads the other; a unit test checks the reflink copy on btrfs. The A7 card check is open.

**B8. Full and lean SD images.** The full image has the packs with `inFullImage` in its store, their profiles and the selection. The lean image has none. Needs A4 and B1. Check: boot both; the full image shows the pack as installed. Status (2026-12-05): built and evaluated, not booted. The full image is about 4 GB larger, above the 2 GiB limit of a GitHub release file, so `release.yml` builds it only with the `full_image` input. Where to publish it is open.

**B9. Gaia.** On the `deepchart` branch, which decides if Gaia stays in the system or becomes a pack before it merges into `nixos`. Not part of this plan.

## Order

B1 to B8 are built (2026-12-05). The checks on a Pi are open: B3 to B6 on any Pi, B7 after the migration (A6) on the A7 card, B8 after the SD images boot (A4).

## Open questions

- Does `make-btrfs-fs.nix` create subvolumes? (A4)
- How much free space and RAM does `btrfs-convert` need on a full card? (A6, A7)
- Answered 2026-12-05: the images come from the tarball on `files.pifinder.eu`, in 40 shards (ADR 0040). (B1)
- Where does the migration PR on the Raspbian side live: `brickbots/PiFinder` #657, which is on hold? (A6)
- Where is the full SD image published? It is above the 2 GiB limit of a GitHub release file. (B8)
