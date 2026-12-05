# Large data ships as data packs outside the system: shards in Attic, one profile per pack, updated by the differ

**Status:** decided 2026-12-05, not built. This version replaces the design of 2026-09-26: the differ ([ADR 0036](./0036-delta-updates-on-demand-differ.md)) replaces the Attic chunk transfer, and each system build pins the pack versions.

PiFinder has large data sets. The catalog images are 4.0 GB, and a Gaia deep chart catalog is on the `deepchart` branch. They do not belong in the system closure: the first boot after the migration would then wait for gigabytes, a failed data download would fail the system update, and no user could leave the data out.

## What is and is not a pack

- **System data stays in the system.** Data that the app cannot work without is part of the closure: the object database, Hipparcos, the solver database and the ephemeris (216 MB). The code and that data always match.
- **Daily data is not a pack.** Comets, and later satellites and asteroids, change every day. The app downloads them itself and shows their status in their own list.
- **A data pack is large, optional data that changes rarely.** The first pack is the catalog images. Gaia can become a pack too. The `deepchart` branch decides that before it merges into `nixos`.

## Shards and packs

**A shard is a fixed-output store path below 256 MiB.** Its store path comes from the hash of its content, so the same files always give the same store path, and an unchanged shard never downloads again. The 256 MiB limit is the patch window of the differ.

**A pack is a small store path that joins its shards** into one folder tree, with symlinks to the files. CI builds the shards and the pack, and pushes them to the `pifinder-release` cache.

**The catalog image pack** holds the POSS images only: 17,614 files, 4.0 GB. The SDSS images are not used. The pack has the same layout as the old folder, `<last character of the name>/<name>_POSS.jpg`, so `0` to `9` at the top. Each of these 10 folders is about 408 MiB, so each folder is cut into 4 shards: 40 shards of about 102 MiB. A file goes to the shard `int(sha256(file name)[:8], 16) % 4` of its folder, so a new image always goes to the same shard. Each shard leaves about 154 MiB to grow before it reaches the patch window.

Each shard is fetched from a fixed-hash `tar.zst` on `files.pifinder.eu`, the same way as the Gaia bands on `deepchart`. The source is the image tarball on `files.pifinder.eu`, which has the same bytes as the CloudFront CDN. Shard names stay the same from one version to the next (`catalog-images-<folder>-<n>`), so the differ finds the old shard as the patch base.

**Each pack has a format version.** The app refuses a format that it does not know. The format of the catalog image pack includes the folder layout.

## The pack list is pinned in the system

Each system build has a small pack list, `/etc/pifinder/packs.json`: for each pack its name, format version, size, store path and the flag `inFullImage`. The store paths are written without a Nix reference, so the packs stay outside the system closure.

- The code always gets the pack versions that it was tested with.
- A system rollback brings back the old list, and the service then goes back to the old pack version.
- A new pack version is a new system build in which only the list changes. Its delta is small.

## On the device

**One profile per pack**, for example `/nix/var/nix/profiles/packs/catalog-images`. A profile is a garbage-collection root, so Nix keeps the pack and its shards. The app reads a pack only through its profile link, so a switch to a new pack version is atomic for the app.

**A root service, `pifinder-packs`, makes the profiles match the pack list and the selection** in `/var/lib/pifinder/pack-selection.json`. It runs when the selection changes, after each system switch, and at boot when the network is up.

- **Install or update:** check the free space, then `nix build <pack> --max-jobs 0`, then `nix-env -p /nix/var/nix/profiles/packs/<name> --set <pack>`. Before the download, the differ fetches patches for shards that changed, from the old shard of the same name. Any failure of the differ falls back to a normal download of that shard.
- **Off:** remove the profile, then delete the pack and its shards with `nix-store --delete`. No system generation refers to a pack, so the space comes free at once. There is no full garbage collection, because it checks the whole store and deletes other paths too.
- **Retired:** a pack that is no longer in the pack list. The service keeps it while a kept system generation still lists it, so a rollback still works. Then it removes the profile and the space comes free. There is no "deprecated" state until a pack replaces another.
- **Progress:** the service writes `/run/pifinder/packs-status.json`: for each pack the state, the bytes done, the total bytes and the error. It reads the bytes from `nix build --log-format internal-json`.

A pack shows its files only when it is complete: the profile is set after the last shard is in the store. Display shard by shard is possible later, with a folder of shard links that are garbage-collection roots.

**When a pack downloads:**

- **Lean card:** nothing downloads before the user presses "Get".
- **Installed pack:** a new version downloads with the system update, without "Get". A system update is expected on good internet. A failed pack download does not stop the system update.

## The three kinds of cards

| Card | Catalog images |
|---|---|
| **Full image** | The packs with `inFullImage` are in the store, with their profiles and the selection set. |
| **Lean image** | No packs. Each pack waits for "Get". |
| **Migrated card** | The kept images become the pack on the first NixOS boot, without a download (below). |

## Adoption of the images on a migrated card

A migrated card keeps `PiFinder_data/catalog_images` ([ADR 0039](./0039-card-layout-and-migration.md)). The 2.6.3 release image holds all 17,614 POSS images, and a sample of 30 has the same bytes as CloudFront. So the kept files give the same shards as CI.

A one-time service runs on the first NixOS boot, before `pifinder-packs` downloads anything. The Raspbian side cannot do it, because it has no Nix. For each shard:

1. Make a temporary folder of hard links to the kept files, in the shape of the shard. A hard link writes no data.
2. Compute the hash with `nix-hash` and compare it with the shard in the pack list. If it does not match, stop here: that shard downloads later.
3. In a private mount namespace with `/nix/store` writable, copy the folder to the shard's store path with `cp --reflink=always`. Set the permissions and file times that Nix expects.
4. Register the path with `nix-store --register-validity`, with its hash and size.
5. Run `nix-store --verify-path`. Nothing uses the shard before this check passes.
6. Delete the original files of that shard.

On any failure, the service deletes the copy and keeps the originals, and the shard downloads later. When all shards are adopted, the service sets the profile. When some shards are missing, the pack counts as installed, and the missing shards download like an update.

A reflink shares the disk blocks with the originals, so adoption uses no extra space. This matters because of the snapshots of `PiFinder_data`, see "Considered options".

## User interface

There are no pop-ups in the observing tool, and no web UI for packs for now.

- **Tools > Data packs** is the only place to get a pack. It shows packs only, not daily data. For each pack: the size, the free space and the state: "Get", "37% of 4.0 GB", "Installed", or "Needs <size>" when the pack does not fit.
- **No Image screen.** The image view of an object without an image shows "No image" and "Hold ■ then → : Data packs". The marking menu of the object screen has "Data packs" in its right slot. During a download the screen shows "Downloading 37%" in place of these lines.
- "Off" asks first: "Frees 4.0 GB. Getting it back downloads 4.0 GB." This holds also on a migrated card that adopted its images. The question comes only from the user's own action on this screen.
- Both screens read the status file at most once per second.
- The app reads an image from the pack first, then from the old `PiFinder_data/catalog_images`. So a migrated card shows its images before adoption is done, and when a shard fails adoption. There is no download per object.

## Considered options

- **Data in the system closure, rejected.** A rollback is automatic, but the first boot and each update wait for all data, a failed data download fails the update, and no user can leave the data out.
- **The pack list in the update manifest, rejected.** A data update then needs no system build. But code and data can go out of step, and a rollback does not bring back the old list.
- **Transfer by Attic chunks (the 2026-09-26 design), rejected.** It needs a compiled FastCDC helper on the Pi, a new server endpoint and an exact copy of Attic's chunk settings. The differ already patches paths below 256 MiB. Images change rarely, and an image with other bytes shares little with any chunk.
- **A whole download of each changed shard, rejected as the only way.** 10 new images would cost 102 MB. It stays as the fallback of the differ.
- **20 shards of about 204 MiB, rejected.** Each shard leaves only about 52 MiB to grow, and a shard that passes the patch window must be cut again and downloads in full.
- **One shard per catalog, rejected.** The sizes are not equal, and NGC alone is above 256 MiB.
- **Adoption with `nix-store --add-fixed`, rejected.** It uses only standard Nix commands, but it writes a real copy. The upgrade keeps the last two snapshots of `PiFinder_data`, and they hold the originals, so the card holds 8 GB of images until two more upgrades. On a 16 GB card that can fill the disk.
- **No adoption, rejected.** A migrated card would download 4 GB that it already has.
- **Automatic download on a lean card, rejected.** The PiFinder connects mostly through a phone hotspot. NetworkManager marks an Android hotspot as metered, but not every hotspot, so "home WiFi only" cannot be detected reliably.
- **A download per object from the CDN, rejected.** It needs internet at the telescope, new code in the app, and many requests to the CDN of brickbots. A user at home gets all images with one "Get". `get_images.py` stays a manual tool.
- **Classes "default", "optional", "required" and "daily", rejected.** After the rules above, the only difference between packs is whether the full image includes them, so one flag is enough.
- **One shared data profile for all packs, rejected.** Combining packs into one profile needs a Nix build on the Pi. One profile per pack needs only `nix-env --set`.
- **Daily data on the Data packs screen, rejected for now.** Each source would need its own row. Revisit when satellites and asteroids are on `nixos`.
- **A download prompt at the first internet connection, rejected.** No pop-ups in the observing tool.
- **A title-bar icon during a download, rejected.** The title bar has no free space.

## Consequences

- The differ session must also cover the pack paths that the target system lists. Today the server sizes the request budget from the target system closure only.
- CI pushes the shards and the packs to `pifinder-release`. A pack path is not in any system closure, so the short-retention cache would collect it while a stable system still lists it.
- A new image means: build the new `tar.zst` of its shard, upload it to `files.pifinder.eu`, and change the hash in Nix. A shard that passes 256 MiB must be cut again, and its new shards download in full.
- A patch needs about twice the shard size of free disk, about 200 MB.
- The app must work with a pack that is missing, incomplete or older.
- Adoption writes the Nix database by hand. It must be tested in the e2e harness, with a card that has all images, one that misses some, and one with other bytes.
- When a pack version changes, the old and the new version of each changed shard stay on the card while a kept system generation lists the old version.
