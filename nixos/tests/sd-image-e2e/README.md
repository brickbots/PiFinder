# sd-image-e2e

Boots a NixOS SD image for the first time, under QEMU raspi4b. U-Boot must
read the boot entries from btrfs. The test checks that:

- the system starts `pifinder.service`;
- the root grows to fill the 16 GB card;
- the store paths of the image are registered;
- `current-build.json` names the image system.

With `full`, it also checks the data packs of a full image.

    sudo -v
    nixos/tests/sd-image-e2e/run.sh <image.img.zst | image.img> [full]

It takes about 15 minutes and needs about 40 GB of free space. Work files:
`$SD_IMAGE_E2E_DIR` (default `/var/tmp/pifinder-sd-image-e2e`).
