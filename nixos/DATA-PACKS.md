# Change the files of a data pack

Use this guide to replace, add or remove catalog images, for example an image
that is wrong. The design is in
[ADR 0040](../docs/adr/0040-data-packs.md).

A data pack is cut into parts, the **shards**. The catalog image pack has
17,614 images in 40 shards of about 100 MB. One changed image changes one
shard. The other shards stay the same, and no PiFinder downloads them again.
So collect the corrections, and make one new version for all of them.

## Who does what

| Step | Who |
| --- | --- |
| 1 to 4: make the images, the shards and the pull request | Everybody |
| 5: put the new shards on `files.pifinder.eu` | Mike, who has access to that server |
| 6 to 8: merge, upload and release | A maintainer with write access to `brickbots/PiFinder` |

## Before you start

You need Linux with Nix, a checkout of the `nixos` branch, and 15 GB of free
space. Run the commands from the root of the checkout.

An image must have:

- the file name `<last character of the name>/<name>_POSS.jpg`, for example
  `1/M31_POSS.jpg`. Upper case and lower case are different.
- JPEG format, greyscale, 1024 x 1024 pixels;
- the object in the center, and a field of 1 degree. The app calculates the
  scale from this.

For a new image, the object must also have this name in the object database
(`object_images`, or one of the names of the object). A replaced image keeps
its name, so it needs no change there.

## Steps

1. **Get the present images.** They come from the pack cache:

   ```sh
   pack=$(nix build --no-link --print-out-paths .#dataPacks.catalog-images \
     --option extra-substituters https://pifinder-packs.s3.us-west-1.amazonaws.com \
     --option extra-trusted-public-keys pifinder-packs-1:QFIQKArux7Ht4WPGDhEv38csFiFyvEZs4M3mIJ5Zk6A=)
   mkdir ~/pack-images
   cp -rL --no-preserve=mode,ownership "$pack/." ~/pack-images/
   ```

   Always start from this full set. If you start from only the new images, the
   script stops, because most shards are then empty.

2. **Put the new images in `~/pack-images`.** Replace a file, add a file or
   delete a file. Look at each new image.

3. **Make the shards.**

   ```sh
   nix develop -c bash -c \
     'cd python && python scripts/make_pack_shards.py catalog-images ~/pack-images ~/pack-out'
   ```

   The script shows "no change" for each shard that stays. `~/pack-out` then
   has a `.tar.zst` file for each changed shard, and the new list
   `catalog-images.json`. In the list, a changed shard has its earlier versions
   under `earlier`. Keep them: a PiFinder that moves from Pi OS needs them to
   get a patch. If more shards changed than you expect, stop and find
   the cause.

4. **Open a pull request to `nixos`** with the new list:

   ```sh
   cp ~/pack-out/catalog-images.json nixos/pkgs/packs/
   ```

   Write in the pull request which images changed and why, and show the old
   and the new image. Add a line to the release notes. Do not change
   `format_version`: it is for a new folder layout, and an app refuses a
   format that it does not know.

5. **Copy the new `.tar.zst` files to `files.pifinder.eu/catalog-images/`.**
   Do not delete or replace a file that is there: each file name has the start
   of its hash, and an older version still uses it. Then check that Nix gets
   the same files:

   ```sh
   nix build --no-link .#dataPacks.catalog-images \
     --option extra-substituters https://pifinder-packs.s3.us-west-1.amazonaws.com \
     --option extra-trusted-public-keys pifinder-packs-1:QFIQKArux7Ht4WPGDhEv38csFiFyvEZs4M3mIJ5Zk6A=
   ```

   This last command needs a builder for `aarch64-linux`.

6. **Merge the pull request into `nixos`.**

   The check "data packs in the cache" fails in this pull request, because the
   new pack is not uploaded yet. This is correct. Look at its log: only the
   changed shards and the pack may be missing.

7. **Upload the pack to the pack cache.** Do this directly after the merge.
   Before the upload, a PiFinder with a build of the new `nixos` shows "not in
   the cache" and keeps its old images.

   ```sh
   gh workflow run packs.yml -R brickbots/PiFinder --ref main \
     -f pr=379 -f sha=<full commit of nixos>
   ```

   `379` is the pull request of the `nixos` branch on `brickbots/PiFinder`.
   Then run "List data packs" (`list-packs.yml`) and check that the new pack is
   there. Run the failed check on `nixos` again. It must pass.

8. **Make a release** ([RELEASE.md](RELEASE.md)). A release also uploads a pack
   that is not in the cache yet. The full SD image gets the new images.

Do not delete the old pack from the cache. A PiFinder that goes back to an
older version needs it, and the server makes the patches from it.

## What a PiFinder downloads

| PiFinder | Download for each changed shard |
| --- | --- |
| Has the pack | A patch from its old shard, about the size of the changed images. In a test, one changed image of 0.34 MB gave a patch of 0.45 MB. If the delta server gives no patch, the full shard. |
| Moves from Pi OS after the change | The same patch. The PiFinder makes the old shard from its own images first. If its images are not those of a released pack, the full shard, about 100 MB. |
| Has no pack | Nothing, until the user selects Download. Then the full pack. |

The new images come after the system update, at the next start with internet.
The old images stay until the new version is complete.

The delta server makes these patches only when
`services.pifinder-differ.packCacheUrls` in its configuration has the address
of the pack cache.

A PiFinder with Pi OS does not use data packs, and does not get the new images.
