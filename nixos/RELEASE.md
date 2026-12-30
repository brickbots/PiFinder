# NixOS releases and the Pi OS migration

How a NixOS release is made and published, how a Pi OS PiFinder moves to
NixOS, and the faults that we know. Read this before you start a release or
change the migration.

Decisions: [ADR 0037](../docs/adr/0037-nixos-builds-cache-and-update-channels.md)
(cache and channels), [ADR 0039](../docs/adr/0039-card-layout-and-migration.md)
(card layout and migration). Terms: [NixOS CONTEXT](../docs/ax/nixos/CONTEXT.md).

> The Pi OS (2.x) release process, the migration gate and the plan for the
> `release` branch are in
> [`release_notes/RELEASE-PLAYBOOK.md`](../release_notes/RELEASE-PLAYBOOK.md).
> The release notes of each version are in `release_notes/`. This file is about
> the NixOS release process.

## Where things are

| Item | Place | Note |
| --- | --- | --- |
| NixOS source | `mrosseel/PiFinder`, branch `nixos` | Releases are built from here. |
| Release workflow | `brickbots/PiFinder`, branches `main` and `release` | Their CI files must be the same as the files on `nixos`. See release rule 4. |
| Update manifest | `brickbots/PiFinder`, branch `nixos-manifest`, `update-manifest.json` | Devices read only this file. A build that is only in the `mrosseel` manifest does not show on a device. |
| Migration gate | `brickbots/PiFinder`, branch `release`, `migration_gate.json` | Flag `nixos_migration`. |
| Release assets | GitHub releases on `brickbots/PiFinder` | Lean SD image, migration tarball, `.sha256` files. |
| Image bucket | S3 `pifinder-images`, served at `https://ddbeeedxfpnp0.cloudfront.net/software/` | All SD images, so every image has a link in the same place. Betas go to `software/beta/`, and S3 deletes them after 60 days. Stable images are kept for ever. |
| Dev cache | `cache.pifinder.io/pifinder` | Beta, PR and trunk builds. Retention 90 days. |
| Release cache | `cache.pifinder.io/pifinder-release` | Stable builds. Kept for ever. |
| Delta server | `deltas.pifinder.io` | Patches between store paths for upgrades. |

Devices also use `cache.nixos.org` for paths that nixpkgs builds.

## What a release makes

| Artifact | Where | Who reads it |
| --- | --- | --- |
| System closure | Attic: `pifinder-release` (stable) or `pifinder` (beta) | Every NixOS device that installs the release. |
| Manifest entry | `nixos-manifest`, first in the `stable` or `beta` list | The Software screen, and Pi OS for the migration target. |
| `pifinder-vX.Y.Z[-beta].img.zst` | Release asset | People who flash a new card (lean image, no data packs). |
| `PiFinder_X.Y.Z[-beta].img.zst` | Image bucket (`software/` or `software/beta/`), with a `.sha256` file | The same lean image, for the link in the release notes. |
| `PiFinder_X.Y.Z[-beta]_full.img.zst` | Image bucket (`software/` or `software/beta/`), with a `.sha256` file | Every stable and beta release (`full_image`, on by default). The image has the data packs, so it is larger than the 2 GiB limit of a release file. |
| `pifinder-migration-vX.Y.Z[-beta].tar.zst` | Release asset | Pi OS 2.6.5, once. Only when `new_migration_tarball` is on. |
| Git tag `vX.Y.Z[-beta]` | `brickbots/PiFinder`, on the built source commit | The workflow makes it, also for a source in `mrosseel/PiFinder`. Tag by hand only after a `Could not tag` warning. |

## Release rules

1. Release only a commit that is merged into `nixos` and has green CI.
2. A **beta** goes to the dev cache, and Attic deletes its closure after the
   90-day retention. A **stable** release goes to
   `pifinder-release`, which keeps it for ever.
3. Open the migration gate only when a **stable** release is in the
   manifest. The migration downloads the newest system at first boot. A beta
   closure can be gone by then.
4. Before each release, compare the CI files on brickbots `main` and
   `release` with `nixos`. Both branches need these files from `nixos`:

   - `.github/workflows/release.yml`
   - `.github/workflows/packs.yml`
   - `.github/workflows/delete-packs.yml`
   - `.github/workflows/list-packs.yml`
   - `.github/scripts/push_packs.sh`
   - `.github/scripts/delete_packs.sh`
   - `.github/scripts/list_packs.py`
   - `.github/scripts/update_manifest.py`

   `main` also needs `.github/scripts/publish_manifest.sh`.

   ```sh
   git fetch https://github.com/mrosseel/PiFinder.git nixos && nixos=$(git rev-parse FETCH_HEAD)
   git fetch https://github.com/brickbots/PiFinder.git main && main=$(git rev-parse FETCH_HEAD)
   git fetch https://github.com/brickbots/PiFinder.git release && release=$(git rev-parse FETCH_HEAD)
   files=(.github/workflows/release.yml .github/workflows/packs.yml
     .github/workflows/delete-packs.yml .github/workflows/list-packs.yml
     .github/scripts/push_packs.sh .github/scripts/delete_packs.sh
     .github/scripts/list_packs.py .github/scripts/update_manifest.py)
   git diff --stat "$main" "$nixos" -- "${files[@]}" .github/scripts/publish_manifest.sh
   git diff --stat "$release" "$nixos" -- "${files[@]}"
   ```

   No output means that the files are the same. If they are different, copy
   the files to that brickbots branch with a pull request before the
   release.
5. Set `new_migration_tarball` only when the migration must change. See
   [When a new tarball is needed](#when-a-new-tarball-is-needed). When it is
   off, the new entry names the tarball of the newest release that has one.
6. Do not delete a release while a manifest entry names its tarball. Many
   entries can name the same tarball.
7. The `release` branch of brickbots holds Pi OS code. Its `version.txt` stays
   a 2.6.x version, because Pi OS units `git pull` that branch.

To change catalog images or another data pack, read
[DATA-PACKS.md](DATA-PACKS.md) first.

## Start a release

A stable release:

```sh
gh workflow run release.yml -R brickbots/PiFinder --ref main \
  -f version=3.1.3 -f type=stable \
  -f source_repository=mrosseel/PiFinder -f source_branch=nixos \
  -f new_migration_tarball=false
```

A beta: the same command with `-f type=beta`.

```sh
gh workflow run release.yml -R brickbots/PiFinder --ref main \
  -f version=3.1.4 -f type=beta \
  -f source_repository=mrosseel/PiFinder -f source_branch=nixos \
  -f new_migration_tarball=false
```

- Release text: the run reads `release_notes/<version>.md` from the source
  commit. A beta such as `3.1.3-beta2` also reads `release_notes/3.1.3.md`.
  Without a file, the run uses `-f notes="..."`. A stable release stops when
  both are empty. The run adds the SD image links under the text. The
  manifest entry gets the text without the links.
- `version`: semver, no `v`. A beta gets the tag `vX.Y.Z-beta`, and GitHub
  marks its release as a pre-release. A second beta of the same version has a
  suffix, for example `3.1.3-beta2`. Its tag is then `v3.1.3-beta2`, without
  one more `-beta`.
- A beta goes first in the `beta` list of the manifest. The Software screen
  shows it only on a device that has the beta channel on.
- While the manifest has only betas, Pi OS migrates to the newest beta. Keep
  one beta that is newer than 90 days, or the migration fails at first boot.
- The run takes about 15 minutes when Attic already has most paths.

Then check:

1. The run ends with `success`.
2. The release has the expected assets and `.sha256` files.
3. In the live manifest, the entry is first in its list, `available` is
   `true`, and it has `migration_v3_url` and `migration_v3_sha256_url`:

   ```sh
   curl -s https://raw.githubusercontent.com/brickbots/PiFinder/nixos-manifest/update-manifest.json \
     | jq '.channels.stable[0], .channels.beta[0]'
   ```

4. The `.sha256` URL of the tarball returns 200. For some minutes after a
   publish, GitHub can return 504 for a new asset.
5. The tag is on the built source commit. If the run log has the warning
   `Could not tag`, the tag is on the head of the default branch. Then move
   the tag by hand to the commit that the run built.

## The migration from Pi OS

### Steps

1. **Offer.** Pi OS 2.6.5 reads `migration_gate.json`. When
   `nixos_migration` is `true`, the Software screen offers the migration.
   Seven presses of square offer it also when the gate is closed. When the
   gate is closed and no one presses square seven times, Pi OS shows no
   version 3 release.
2. **Target.** Pi OS goes through the manifest lists in this order:
   stable, beta, unstable. In each list it goes from the top. It takes the
   first entry with `available: true` and both `migration_v3` keys. The
   order of the list decides, not the version number. Unstable entries have
   no migration keys. An entry without the keys, or with `null` keys, has no
   tarball. When no entry has a tarball, Pi OS does not offer the migration.
3. **Checks.** Pi 4 or CM4, 1800 MB RAM, 4 GB free, WiFi in
   client mode, a supported display, the standard card layout
   (`python/scripts/nixos_migration_calc.py`).
4. **Prepare (Pi OS).** Download the tarball, check its sha256, make a
   migration initramfs on the boot partition, reboot.
5. **Convert (initramfs).** The initramfs checks the tarball (size and
   sha256) and the ext4. Until here a fault starts Pi OS again. Then
   `btrfs-convert` changes partition 2 to btrfs in place. The initramfs makes
   the `PiFinder_data` subvolume, deletes the Pi OS files, extracts the
   tarball, writes the FAT partition, and keeps WiFi, password, SSH keys,
   access point name and camera type. Then it reboots. Each step leaves a
   marker in `/.migration-state` on the btrfs, and the FAT partition is
   written last. A unit that loses power after the conversion starts the
   initramfs again and continues after the last marker.
6. **First boot (minimal system).** It reads the manifest and takes the
   first available `store_path` in stable, then beta, then the `nixos` trunk.
   This is the newest system, not the release of the tarball. It downloads
   that system, activates the camera from Pi OS, switches, deletes the
   minimal system and reboots.
7. **Full system.** It deletes `ext2_saved` and runs one btrfs balance.

All network steps come before the conversion. A failed download leaves Pi OS
as it was.

### The fixed contract with Pi OS

When a Pi OS release is out, these items cannot change for its units:

- the gate URL and the flag `nixos_migration`;
- the manifest URL, the key pair of that release, and the channel order;
- the tarball format: `tar.zst` with a top-level `boot/` (FAT files) and
  `rootfs/` (the btrfs root, with `nix-path-registration` and
  `boot/extlinux/extlinux.conf`).

For a change to this contract, release a new Pi OS version that reads a new
key pair.

| Pi OS release | Manifest keys it reads | State |
|---|---|---|
| 2.6.3 and older | `migration_url`, `migration_sha256_url` | Never write them. 2.6.3 would start its old ext4 migration with a btrfs tarball. Keep `nixos_for_everyone` false. |
| 2.6.4 | `migration_v2_url`, `migration_v2_sha256_url` | Not written. Remove them from the manifest at the 2.6.5 release. |
| 2.6.5 | `migration_v3_url`, `migration_v3_sha256_url` | Current. `update_manifest.py release` writes only this pair. |

A release whose key pair is not in the manifest finds no tarball. It offers
the newest 2.x from `version.txt`, so its user updates Pi OS first. This is
how 2.6.4 is kept from the migration: its conversion cannot continue after a
power loss, and it does not keep the WiFi files for the first boot.

To remove a pair from the entries that the manifest has:

```sh
git fetch origin nixos-manifest && git checkout nixos-manifest
python3 <path to a checkout>/.github/scripts/update_manifest.py drop-keys \
  --manifest update-manifest.json \
  --key migration_v2_url --key migration_v2_sha256_url
git commit -am "chore: remove the migration keys of 2.6.4" && git push
```

`drop-keys` accepts only the keys of older releases. A manifest without them
stays as it is. Remove the pair only after a release with the current pair is
in the manifest: before that, no Pi OS release can migrate.

The first release after a change of the key pair needs
`-f new_migration_tarball=true`. With `false`, the run looks for the newest
entry that has the current pair. When no entry has it, the run gives a
warning and publishes the release with `null` keys.

### When a new tarball is needed

The tarball holds a minimal system that installs the newest release at first
boot. So one tarball serves many releases. Build a new one only when the
migration itself must change:

- a fault in the FAT files: `config.txt`, U-Boot, firmware, device trees;
- a fault in the first-boot step: manifest, download, switch, camera;
- new hardware that the kernel of the tarball cannot use, for example a new
  WiFi chip;
- a change of the card layout, for example the root is not btrfs on
  partition 2.

A change to the app or to the full system does not need a new tarball.
Build a new tarball with a stable release. The tarball has a built-in target
(the system of its own release), which it uses only when it cannot read the
manifest. A stable target stays in `pifinder-release`.

A new tarball needs the migration simulation and a hardware check on a Pi 4
and a rev 4 (CM4) before the manifest names it.

## Known faults

- **The FAT partition does not change after the image or the migration
  wrote it.** FAT holds the boot firmware (`start4.elf`, `fixup4.dat`),
  `config.txt`, the armstub, U-Boot and the device trees that the firmware
  gives to U-Boot. NixOS updates only U-Boot there (`pifinder-uboot-update`).
  A fix in another FAT file reaches new cards and new migrations only. The
  kernel device trees and overlays are not on FAT: each generation has them
  on btrfs (extlinux `FDTDIR`), so an update and a rollback change them. ADR
  0054 has the plan to put FAT under the generations.
- **The FAT partition is 256 MB.** A new SD image has 256 MB, the size of
  the Pi OS boot partition. A migrated card keeps its Pi OS boot partition
  (256 MB on the PiFinder images). The files use about 24 MB.
- **Rev 4 (CM4): GPIO14 is the power-off line** (ADR 0034). A byte on the UART
  TX pin cuts the power. Do not turn on a serial console on the CM4.
  `config.txt` sets `gpio=14=ip,pu` in `[cm4]`, and the CM4 device tree has
  `uart1` disabled.
- **The simulation is a Pi 4B.** QEMU does not test the CM4. A change to the
  boot path needs a rev 4 hardware check.
- **Beta closures expire.** After the 90-day retention, a device cannot
  install the beta. A gate with only betas in the manifest fails at first boot
  after that time.
- **The manifest marks an entry available only when the cache serves its
  narinfo.** A failed Attic push gives `available: false`, and Pi OS skips
  that entry.
- **Read the live manifest.** A local copy of the `nixos-manifest` branch can
  be older than the last release. Use the raw URL in
  [Start a release](#start-a-release).
- **The initrd module list is forced.** `flake.nix` sets
  `boot.initrd.availableKernelModules` with `lib.mkForce`. This also removes
  the modules that NixOS modules add, for example the btrfs checksum modules.
  When a kernel update changes a built-in driver to a module, stage 1 does not
  have it. Kernel 6.18 did this to `crc32c`, and the root did not mount. Add
  each module that stage 1 needs to that list.

## Kernel and package updates

The kernel is the Raspberry Pi vendor kernel. Its tag and hash are fixed in
`nixos/pkgs/pifinder-kernel.nix`, so it changes only when that file changes.
An update of `nixos-hardware` does not change it. An update of nixpkgs
rebuilds it with the new compiler, at the same version.

To update the kernel:

1. Find the newest `stable_YYYYMMDD` tag of `raspberrypi/linux`.
2. Set `tag` and `modDirVersion` in `pifinder-kernel.nix`. `modDirVersion` is
   `VERSION.PATCHLEVEL.SUBLEVEL` from the `Makefile` of that tag.
3. Get the hash:
   `nix store prefetch-file --unpack https://github.com/raspberrypi/linux/archive/refs/tags/<tag>.tar.gz`.
4. Check that `nixos/patches/imx290-optical-black-stream.patch` applies, and
   that the camera overlays are in the new source.
5. Open a PR with the `testable` label. CI compiles the kernel and pushes it to
   Attic.
6. Run the migration simulation. It also boots the full system with the new
   initrd.
7. Test the camera, GPS, display and keypad on a Pi 4 and a rev 4.

To update nixpkgs: `nix flake update nixpkgs`, then steps 5 to 7.
`nixos-hardware` follows our nixpkgs, so the lock has only one nixpkgs.

## Tests

[tests/README.md](tests/README.md) lists all tests. The tests for a release:

| Test | Command | Time |
| --- | --- | --- |
| Migration simulation | `nixos/tests/migration-e2e/run.sh <PiFinder_2.6.3.img> <Pi OS checkout>` | about 3 hours, needs sudo and 40 GB |
| Upgrade simulation | `nixos/tests/delta-e2e/run.sh` | see the script header |
| SD image boot | `nixos/tests/sd-image-e2e/run.sh <image.img.zst> [full]` | about 15 minutes, needs sudo and 40 GB |
| Hardware | migrate a Pi 4 and a rev 4 from a 2.6.5 card | before the gate opens |

## Files

| File | Role |
| --- | --- |
| `.github/workflows/release.yml` | Release workflow (copy it to brickbots `main` and `release`) |
| `.github/workflows/nixos-pr-build.yml` | Testable PR and trunk builds, unstable entries |
| `.github/scripts/update_manifest.py` | Writes manifest entries |
| `.github/scripts/publish_manifest.sh` | Pushes the manifest branch, with retries |
| `flake.nix` (`migrationTarball`) | Builds the migration tarball |
| `nixos/device.nix` (`pifinder-first-boot`) | First boot of the minimal system |
| `nixos/migration.nix` | Migration services in both systems |
| `python/PiFinder/ui/software.py` | Software screen and manifest reader |
| Pi OS line: `python/scripts/nixos_migration*.sh`, `nixos_migration_calc.py` | The Pi OS side of the migration |
