# Large data ships as data packs outside the system: shards in an S3 pack cache, one profile per pack, updated by the differ

**Status:** decided 2026-12-05, built 2026-12-05 (plan steps B1 to B8), not yet tested on a Pi. This version replaces the design of 2026-09-26: the differ ([ADR 0036](./0036-delta-updates-on-demand-differ.md)) replaces the Attic chunk transfer, and each system build pins the pack versions. Changed 2026-12-06: the packs are in a public S3 bucket, not in Attic.

PiFinder has large data sets. The catalog images are 4.0 GB, and a Gaia deep chart catalog is on the `deepchart` branch. They do not belong in the system closure: the first boot after the migration would then wait for gigabytes, a failed data download would fail the system update, and no user could leave the data out.

## What is and is not a pack

- **System data stays in the system.** Data that the app cannot work without is part of the closure: the object database, Hipparcos, the solver database and the ephemeris (216 MB). The code and that data always match.
- **Daily data is not a pack.** Comets, and later satellites and asteroids, change every day. The app downloads them itself and shows their status in their own list.
- **A data pack is large, optional data that changes rarely.** The first pack is the catalog images. Gaia can become a pack too. The `deepchart` branch decides that before it merges into `nixos`.

## Shards and packs

**A shard is a fixed-output store path below 256 MiB.** Its store path comes from the hash of its content, so the same files always give the same store path, and an unchanged shard never downloads again. The 256 MiB limit is the patch window of the differ.

**A pack is a small store path that joins its shards** into one folder tree, with symlinks to the files. CI builds the shards and the pack, and uploads them to the pack cache.

**The packs have their own fixed nixpkgs**, the flake input `nixpkgs-packs`. The store path of a pack depends on the nixpkgs that builds it. With the fixed commit, a NixOS update does not change the path, so the pack in the cache stays valid. The system does not use this input.

**CI checks that the pack cache has the packs of a build.** `check_packs.sh` gets the path of each pack and shard from the flake and looks for it in the bucket. The `nox` workflow runs it on each PR, and the device build of a PR stops when a path is missing.

## The pack cache

**The pack cache is a public S3 bucket**, `pifinder-packs` in `us-west-1`, in the same AWS account as the chunk store of Attic. It is a plain Nix binary cache, signed with its own key `pifinder-packs-1`.

- **Devices download the packs from the bucket directly.** No pack data goes through the server. The bucket is the last substituter of the device, so a system update asks it only for paths that the other caches do not have.
- **The differ reads the bucket too.** For a changed shard, it fetches the old and the new shard from the bucket one time, and keeps the patch for all devices. A pack update thus costs the server about two shards of traffic for each changed shard, one time in total.
- **CI uploads with `nix copy`.** It checks the narinfo of each pack in the bucket first, and builds and uploads only a new pack. The build gets the shards that the bucket has from the bucket, so it fetches only new shards from `files.pifinder.eu`.
- **The bucket keeps a pack until we delete it, and we delete only test packs.** A test pack is a version of a pack that we upload while we develop it, before a release uses it. The manual run "Delete data packs" (`delete-packs.yml`) deletes the packs that we name, and each shard of them that no other pack uses. The manual run "List data packs" (`list-packs.yml`) shows each pack with its format version, shards and sizes. A pack of a released system stays for ever: a device that runs that release, or rolls back to it, downloads the pack from the bucket, and a deleted pack cannot be downloaded again.
- Without a pack key in the device configuration, the device does not use the bucket.

**The catalog image pack** holds the POSS images only: 17,614 files, 4.0 GB. The SDSS images are not used. The pack has the same layout as the old folder, `<last character of the name>/<name>_POSS.jpg`, so `0` to `9` at the top. Each of these 10 folders is about 408 MiB, so each folder is cut into 4 shards: 40 shards of about 102 MiB. A file goes to the shard `int(sha256(file name)[:8], 16) % 4` of its folder, so a new image always goes to the same shard. Each shard leaves about 154 MiB to grow before it reaches the patch window.

Each shard is fetched from a fixed-hash `tar.zst` on `files.pifinder.eu`, the same way as the Gaia bands on `deepchart`. The source is the image tarball on `files.pifinder.eu`, which has the same bytes as the CloudFront CDN. [DATA-PACKS.md](../../nixos/DATA-PACKS.md) has the steps to change the files of a pack. Shard names stay the same from one version to the next (`catalog-images-<folder>-<n>`), so the differ finds the old shard as the patch base.

**Each pack has a format version.** The app refuses a format that it does not know. The format of the catalog image pack includes the folder layout.

## The pack list is pinned in the system

Each system build has a small pack list, `/etc/pifinder/packs.json`: for each pack its name, format version, sizes, store path, the flag `inFullImage`, and each shard with its store path, NAR hash and NAR size. The store paths are written without a Nix reference, so the packs stay outside the system closure.

- The code always gets the pack versions that it was tested with.
- A system rollback brings back the old list, and the service then goes back to the old pack version.
- A new pack version is a new system build in which only the list changes. Its delta is small.

## On the device

**One profile per pack**, for example `/nix/var/nix/profiles/packs/catalog-images`. A profile is a garbage-collection root, so Nix keeps the pack and its shards. The app reads a pack only through its profile link, so a switch to a new pack version is atomic for the app.

**A root service, `pifinder-packs`, makes the profiles match the pack list and the selection** in `/var/lib/pifinder/pack-selection.json`. It is event-driven with no periodic timer: it runs once at boot (after `pifinder-watchdog`, so cold start and trial confirmation are not slowed), when NetworkManager brings a client network up while a selected pack is pending or failed, and when the app restarts it after a user action. A device switches to a new system with a reboot, so the boot run also follows each system update. The app writes a new selection to `/run/pifinder/pack-selection-request.json` and restarts the service with sudo. The service accepts only the packs of the running system and copies them to the selection file. A restart also stops a download, so "Delete" takes effect at once. An OS upgrade stops `pifinder-packs` first so the two never compete for disk space or delta work files.

- **Install or update:** check the free space, then `nix build <pack> --max-jobs 0`, then `nix-env -p /nix/var/nix/profiles/packs/<name> --set <pack>`. Before the download, the differ fetches patches for shards that changed, from the old shard of the same name. The pack is the target of its own differ session. All shards have the same stem, so the device names the base of each shard. Any failure of the differ falls back to a normal download of that shard.
- **Delete:** remove the profile, then delete the pack and its shards with `nix-store --delete`. No system generation refers to a pack, so the space comes free at once. There is no full garbage collection, because it checks the whole store and deletes other paths too.
- **Retired:** a pack that is no longer in the pack list. The service keeps it while a kept system generation still lists it, so a rollback still works. Then it removes the profile and the space comes free. There is no "deprecated" state until a pack replaces another.
- **Progress:** the service writes `/run/pifinder/packs-status.json`: for each pack the state, the bytes done, the total bytes and the error. It reads the bytes from `nix build --log-format internal-json`. The states are off, queued, adopting, checking, downloading, installing, installed, needs-space, failed and removing. For needs-space, the total is the space the pack needs.

A pack shows its files only when it is complete: the profile is set after the last shard is in the store. Display shard by shard is possible later, with a folder of shard links that are garbage-collection roots.

**When a pack downloads:**

- **Lean card:** nothing downloads before the user chooses "Download".
- **Installed pack:** a new version downloads at the first run after the system update, without "Download". A system update is expected on good internet. A failed pack download does not stop the system update, and the old version stays until the new one is complete.

## The three kinds of cards

| Card | Catalog images |
|---|---|
| **Full image** | The packs with `inFullImage` are in the store, with their profiles and the selection set. |
| **Lean image** | No packs. Each pack waits for "Download". |
| **Migrated card** | The kept images become the pack on the first NixOS boot, without a download (below). |

## Adoption of the images on a migrated card

A migrated card keeps `PiFinder_data/catalog_images` ([ADR 0039](./0039-card-layout-and-migration.md)). The 2.6.3 release image holds all 17,614 POSS images. All but two have the same bytes as CloudFront. `3/IC1413_POSS.jpg` and `4/SaM454_POSS.jpg` have bit flips in one 4 KiB block each, in the published 2.6.0 and 2.6.3 images. The app carries the two good blocks (`kept_file_repairs.py`), and the adoption writes them before step 1 when the sha256 of the file is that of the damaged file. So the kept files give the same shards as CI, and a card from these images adopts all 40 shards.

The first run of `pifinder-packs` on a migrated card does the adoption, before it downloads anything. It runs once. The Raspbian side cannot do it, because it has no Nix. For each shard:

1. Compute the NAR hash and NAR size of the kept files in the shape of the shard, and compare them with the shard in the pack list. The service computes the NAR from the files themselves, so it needs no copy. The pack list also has the earlier versions of a changed shard, and files that match one of them are adopted as that version. If nothing matches, stop here: that shard downloads later.
2. In a private mount namespace with `/nix/store` writable, copy the files to the shard's store path with a reflink. Set the owner, permissions and file times that Nix expects. A shared lock on `gc.lock` keeps a garbage collection out until the path is registered.
3. Register the path with `nix-store --register-validity`, with its hash and size.
4. Run `nix-store --verify-path`. Nothing uses the shard before this check passes.
5. Make a garbage-collection root for the shard in `/nix/var/nix/gcroots/pifinder-packs`.
6. Delete the original files of that shard.

On any failure, the service deletes the copy and keeps the originals, and the shard downloads later. When a shard is adopted, the pack is selected. The pack path, a small tree of links, and the shards that were not adopted then download like an update. Until the pack is installed, the app reads an adopted shard through its root. The service deletes the roots when the pack is installed or deleted.

An adopted earlier version is the base of the patch to the listed version, so a migrated card also downloads only the changed images. `make_pack_shards.py` keeps the hash of each earlier version in the shard list (`earlier`), and Nix calculates the store path from the hash. The service deletes the earlier version when the pack is installed.

After the shards, the adoption deletes the kept files that are not in the pack: the SDSS images (8,713 files, 622 MB on the 2.6.3 release image) and stray files. The app reads only POSS images. When the pack is installed, the service deletes the folder `PiFinder_data/catalog_images` with the files that are left. These are the POSS images of shards that did not match. Until then, the app shows them from that folder.

A reflink shares the disk blocks with the originals, so adoption uses no extra space. This matters because of the snapshots of `PiFinder_data`, see "Considered options".

## User interface

There are no pop-ups in the observing tool, and no web UI for packs for now.

- **Tools > Data packs** is the only place to download or delete a pack. It shows packs only, not daily data. The packs are in a list like a menu. A check mark in front of a pack shows that it is installed. An hourglass shows that it downloads or is deleted. Other states have no mark, and the screen of the pack shows them.
- **The screen of a pack** opens with RIGHT. It shows the size, the free space and the state: "Not installed", "37% of 4.0 GB", "Installed", "Failed: offline", or "Needs <size>" when the pack does not fit. Below are the actions that apply: "Download", "Retry" or "Delete".
- **No Image screen.** The image view of an object without an image shows "No image" and "Hold ■ then → : Data packs". The marking menu of the object screen has "Packs" in its right slot, which opens Data packs. The slot fits 8 characters. During a download the screen shows "Downloading 37%" in place of these lines.
- "Delete" asks first: "Frees 4.0 GB. To use it again, download 4.0 GB." The focus starts on "Cancel". This holds also on a migrated card that adopted its images. The question comes only from the user's own action on this screen.
- Both screens read the status file at most once per second.
- The app reads an image from the pack first, then from an adopted shard, then from the old `PiFinder_data/catalog_images`. So a migrated card shows its images before adoption is done, after adoption and before the pack is installed, and when a shard fails adoption. There is no download per object.

## Considered options

- **Data in the system closure, rejected.** A rollback is automatic, but the first boot and each update wait for all data, a failed data download fails the update, and no user can leave the data out.
- **The pack list in the update manifest, rejected.** A data update then needs no system build. But code and data can go out of step, and a rollback does not bring back the old list.
- **The packs in Attic (`pifinder-release`), rejected 2026-12-06.** Attic stores a NAR as chunks of about 64 KiB in S3. For a NAR of more than one chunk, the server fetches the chunks from S3, joins them and sends the NAR. A download of all packs costs the server about 4 GB in and 4 GB out for each device, and the CI upload sends 4 GB through it too. This can make the server stop responding.
- **Attic without chunks, rejected.** Attic then redirects a download to S3. But the setting is for the whole Attic server, the upload still goes through the server, and the differ loses its ranking by chunks.
- **Cloudflare R2 for the pack cache, rejected.** R2 has no charge for downloads, but it is a new account and new keys. S3 is in the account that Attic already uses.
- **A pack cache without the differ, rejected.** One changed image would cost a download of the whole shard, about 102 MB.
- **Transfer by Attic chunks (the 2026-09-26 design), rejected.** It needs a compiled FastCDC helper on the Pi, a new server endpoint and an exact copy of Attic's chunk settings. The differ already patches paths below 256 MiB. Images change rarely, and an image with other bytes shares little with any chunk.
- **A whole download of each changed shard, rejected as the only way.** 10 new images would cost 102 MB. It stays as the fallback of the differ.
- **20 shards of about 204 MiB, rejected.** Each shard leaves only about 52 MiB to grow, and a shard that passes the patch window must be cut again and downloads in full.
- **One shard per catalog, rejected.** The sizes are not equal, and NGC alone is above 256 MiB.
- **Adoption with `nix-store --add-fixed`, rejected.** It uses only standard Nix commands, but it writes a real copy. The upgrade keeps the last two snapshots of `PiFinder_data`, and they hold the originals, so the card holds 8 GB of images until two more upgrades. On a 16 GB card that can fill the disk.
- **No adoption, rejected.** A migrated card would download 4 GB that it already has.
- **Automatic download on a lean card, rejected.** The PiFinder connects mostly through a phone hotspot. NetworkManager marks an Android hotspot as metered, but not every hotspot, so "home WiFi only" cannot be detected reliably.
- **A download per object from the CDN, rejected.** It needs internet at the telescope, new code in the app, and many requests to the CDN of brickbots. A user at home downloads all images with one "Download". `get_images.py` stays a manual tool.
- **Classes "default", "optional", "required" and "daily", rejected.** After the rules above, the only difference between packs is whether the full image includes them, so one flag is enough.
- **One shared data profile for all packs, rejected.** Combining packs into one profile needs a Nix build on the Pi. One profile per pack needs only `nix-env --set`.
- **Daily data on the Data packs screen, rejected for now.** Each source would need its own row. Revisit when satellites and asteroids are on `nixos`.
- **A download prompt at the first internet connection, rejected.** No pop-ups in the observing tool.
- **A title-bar icon during a download, rejected.** The title bar has no free space.

## Consequences

- Each pack update opens its own differ session, with the pack as the target. The server sizes the budget from the pack closure, so it needs no change.
- CI uploads the shards and the packs to the pack cache. Each upload job runs in the GitHub environment `packs`. It gets write access to the bucket through GitHub OIDC (the AWS role `pifinder-packs-ci`, ARN in the environment variable `PACKS_AWS_ROLE_ARN`), so no AWS key is stored. The signing key `PACKS_SIGNING_KEY` is a secret of that environment. Without it the release does not upload the packs. Only two workflows upload: the release, and the manual run "Upload data packs" (`packs.yml`) for a branch or a reviewed PR commit. The manual run "Delete data packs" (`delete-packs.yml`) uses the same role, so the role needs `s3:DeleteObject` too. Both use the upload script from their own repository and commit, never the copy in the code they build. A testable PR build does not upload packs and gets none of these secrets, because it runs code from the PR.
- Each download from S3 has a charge, about $0.09 for each GB. A full download of the catalog images is about $0.36.
- The bucket allows public reads and public listing. With the listing, a missing narinfo gives 404, not 403, so the device can tell "not in the cache" from "offline".
- A new image means: build the new `tar.zst` of its shard, upload it to `files.pifinder.eu`, and change the hash in Nix. A shard that passes 256 MiB must be cut again, and its new shards download in full.
- A patch needs about twice the shard size of free disk, about 200 MB.
- The app must work with a pack that is missing, incomplete or older.
- Adoption writes the Nix database by hand. It must be tested in the e2e harness, with a card that has all images, one that misses some, and one with other bytes.
- When a pack version changes, the old and the new version of each changed shard stay on the card while a kept system generation lists the old version.
- The full SD image is about 4 GB larger than the lean image, above the 2 GiB limit of a GitHub release file. The release builds it only on request, and its place of publication is not decided.
