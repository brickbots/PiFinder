#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
POSS image provider - loads pre-downloaded survey images from disk
"""

import math
import os
import time
from pathlib import Path, PurePosixPath
from typing import Optional
from PIL import Image
from PiFinder import data_packs
from PiFinder import utils
from PiFinder import image_util
from .image_base import ImageProvider, ImageType
from .image_utils import (
    apply_circular_vignette,
    pad_to_display_resolution,
    add_image_overlays,
    add_orientation_overlays,
    eyepiece_image_rotation,
)
import logging

logger = logging.getLogger("PiFinder.POSSProvider")

BASE_IMAGE_PATH = f"{utils.data_dir}/catalog_images"
# Seconds between two checks of the catalog-images pack. A pack that becomes
# installed then shows without an app restart.
PACK_ROOT_CHECK_SECONDS = 5.0


class _PackRootCache:
    """The folder of the catalog-images pack (ADR 0040), checked again at
    most every PACK_ROOT_CHECK_SECONDS. The folder is the profile link, so a
    switch to a new pack version shows at the next image open."""

    def __init__(self) -> None:
        self._root: Optional[Path] = None
        self._checked = -math.inf

    def get(self) -> Optional[Path]:
        now = time.monotonic()
        if now - self._checked >= PACK_ROOT_CHECK_SECONDS:
            self._root = data_packs.pack_root(
                data_packs.CATALOG_IMAGES.name,
                data_packs.load_pack_list(data_packs.PACK_LIST_FILE),
                data_packs.PROFILE_DIR,
            )
            self._checked = now
        return self._root

    def clear(self) -> None:
        self._checked = -math.inf


catalog_pack_root = _PackRootCache()


def resolve_image_name(catalog_object, source: str) -> str:
    """Return the image path for this object, or empty string if not found.

    For each name of the object, the catalog-images pack comes first. Before
    the pack is installed, a migrated card has its adopted shards. The old
    folder BASE_IMAGE_PATH comes last. The pack holds only POSS images.
    """
    pack_root = catalog_pack_root.get() if source == "POSS" else None

    def find_image(image_name: str) -> Optional[str]:
        relative = f"{image_name[-1]}/{image_name}_{source}.jpg"
        candidates = []
        if pack_root is not None:
            candidates.append(str(pack_root / relative))
        elif source == "POSS":
            adopted = data_packs.adopted_file(
                data_packs.CATALOG_IMAGES, PurePosixPath(relative)
            )
            if adopted is not None:
                candidates.append(str(adopted))
        candidates.append(f"{BASE_IMAGE_PATH}/{relative}")
        for image in candidates:
            if os.path.exists(image):
                return image
        return None

    names = [f"{catalog_object.catalog_code}{catalog_object.sequence}"]
    names += ["".join(name.split()) for name in catalog_object.names]
    for image_name in names:
        if not image_name:
            continue
        image = find_image(image_name)
        if image is not None:
            catalog_object.image_name = image
            return image

    return ""


class POSSImageProvider(ImageProvider):
    """
    Provides POSS (Palomar Observatory Sky Survey) images from disk

    POSS images are pre-downloaded 1024x1024 JPG files stored in
    subdirectories by object ID. This provider:
    - Loads image from disk
    - Rotates for telescope orientation
    - Crops to field of view
    - Resizes to display resolution
    - Converts to red
    - Adds circular vignette (optional)
    - Adds text overlays (optional)
    """

    def can_provide(self, catalog_object, **kwargs) -> bool:
        """Check if POSS image exists on disk"""
        image_path = self._resolve_image_name(catalog_object, source="POSS")
        return os.path.exists(image_path)

    def get_image(
        self,
        catalog_object,
        eyepiece_text,
        fov,
        roll,
        display_class,
        burn_in=True,
        magnification=None,
        config_object=None,
        **kwargs,
    ) -> Image.Image:
        """
        Load and process POSS image

        Returns:
            PIL.Image with POSS image processed and overlayed
        """
        # Load image from disk
        image_path = self._resolve_image_name(catalog_object, source="POSS")
        return_image = Image.open(image_path)

        # Rotate the North-up/East-left survey plate into the
        # parity-preserving eyepiece baseline, then apply any mirrors below.
        telescope = None
        if config_object and hasattr(config_object, "equipment"):
            telescope = config_object.equipment.active_telescope

        image_rotate = eyepiece_image_rotation(roll)
        return_image = return_image.rotate(image_rotate)  # type: ignore[assignment]

        # Apply telescope flip/flop transformations
        # flip_image = vertical flip (mirror top to bottom)
        # flop_image = horizontal flip (mirror left to right)
        if telescope:
            if telescope.flip_image:
                return_image = return_image.transpose(Image.Transpose.FLIP_TOP_BOTTOM)  # type: ignore[assignment]
            if telescope.flop_image:
                return_image = return_image.transpose(Image.Transpose.FLIP_LEFT_RIGHT)  # type: ignore[assignment]

        # Crop to FOV
        fov_size = int(1024 * fov / 2)
        return_image = return_image.crop(  # type: ignore[assignment]
            (
                512 - fov_size,
                512 - fov_size,
                512 + fov_size,
                512 + fov_size,
            )
        )

        # Resize to display resolution
        return_image = return_image.resize(  # type: ignore[assignment]
            (display_class.fov_res, display_class.fov_res), Image.Resampling.LANCZOS
        )

        # Convert to red
        return_image = image_util.make_red(return_image, display_class.colors)

        # Add circular vignette if burn_in
        if burn_in:
            return_image = apply_circular_vignette(return_image, display_class)

            # NSEW labels + object size box (image_nsew / image_bbox settings).
            # Drawn on the field image before padding, matching the orientation
            # (image_rotate + flip/flop) the POSS image was rendered with.
            fx = -1 if (telescope and telescope.flop_image) else 1
            fy = -1 if (telescope and telescope.flip_image) else 1
            return_image = add_orientation_overlays(
                return_image,
                display_class,
                catalog_object,
                fov,
                image_rotate,
                fx,
                fy,
                show_nsew=kwargs.get("show_nsew", True),
                show_bbox=kwargs.get("show_bbox", True),
            )

        # Pad to display resolution if needed
        return_image = pad_to_display_resolution(return_image, display_class)

        # Add text overlays if burn_in
        if burn_in:
            # Get eyepiece object for overlay
            if config_object and hasattr(config_object, "equipment"):
                eyepiece_obj = config_object.equipment.active_eyepiece
            else:
                # Create minimal eyepiece object from text
                class FakeEyepiece:
                    def __init__(self, text):
                        self.focal_length_mm = 0
                        self.name = text

                eyepiece_obj = FakeEyepiece(eyepiece_text)

            return_image = add_image_overlays(
                return_image,
                display_class,
                fov,
                magnification,
                eyepiece_obj,
                burn_in=True,
            )

        # Mark as POSS image
        return_image.image_type = ImageType.POSS
        return return_image

    def _resolve_image_name(self, catalog_object, source):
        return resolve_image_name(catalog_object, source)


def create_catalog_image_dirs():
    """
    Checks for and creates catalog_image dirs
    """
    if not os.path.exists(BASE_IMAGE_PATH):
        os.makedirs(BASE_IMAGE_PATH)

    for i in range(0, 10):
        _image_dir = f"{BASE_IMAGE_PATH}/{i}"
        if not os.path.exists(_image_dir):
            os.makedirs(_image_dir)
