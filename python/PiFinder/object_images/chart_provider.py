#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
Gaia chart provider - generates star charts from Gaia catalog
"""

import math
import time
from pathlib import Path
from typing import Generator, Optional
from PIL import ImageChops
from PiFinder import data_packs, utils
from .image_base import ImageProvider, ImageType
import logging

logger = logging.getLogger("PiFinder.ChartProvider")

# Seconds between two checks of the gaia-stars pack. A pack that becomes
# installed then works without an app restart.
PACK_ROOT_CHECK_SECONDS = 5.0


class _GaiaPackRootCache:
    """The folder of the gaia-stars pack (ADR 0040), checked again at most
    every PACK_ROOT_CHECK_SECONDS."""

    def __init__(self) -> None:
        self._root: Optional[Path] = None
        self._checked = -math.inf

    def get(self) -> Optional[Path]:
        now = time.monotonic()
        if now - self._checked >= PACK_ROOT_CHECK_SECONDS:
            self._root = data_packs.pack_root(
                data_packs.GAIA_STARS.name,
                data_packs.load_pack_list(data_packs.PACK_LIST_FILE),
                data_packs.PROFILE_DIR,
            )
            self._checked = now
        return self._root

    def clear(self) -> None:
        self._checked = -math.inf


gaia_pack_root = _GaiaPackRootCache()


def gaia_catalog_dir() -> Optional[Path]:
    """Return the Gaia star catalog directory, or None if not installed.

    The gaia-stars data pack comes first. The local folder
    PiFinder_data/gaia_stars comes second (for desktop development or manual
    installs).
    """
    pack_root = gaia_pack_root.get()
    if pack_root is not None and (pack_root / "metadata.json").exists():
        return pack_root
    local = Path(utils.data_dir, "gaia_stars")
    if (local / "metadata.json").exists():
        return local
    return None


class ChartImageProvider(ImageProvider):
    """
    Provides dynamically generated Gaia star charts

    Uses the GaiaChartGenerator to create on-demand star charts
    from the HEALPix-indexed Gaia star catalog. Returns a generator
    that yields progressive updates as magnitude bands load.
    """

    def __init__(self, config_object, shared_state):
        """
        Initialize chart provider

        Args:
            config_object: PiFinder config object
            shared_state: Shared state object
        """
        self.config_object = config_object
        self.shared_state = shared_state
        self._chart_generator = None

    def can_provide(self, catalog_object, **kwargs) -> bool:
        """
        Check if Gaia chart can be generated

        Returns True if Gaia star catalog exists
        """
        return gaia_catalog_dir() is not None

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
        shared_state=None,
        **kwargs,
    ) -> Generator:
        """
        Generate Gaia star chart

        Yields progressive chart updates as magnitude bands load.
        Each yielded image has an `is_loading_placeholder` attribute
        indicating whether it's a loading screen or actual chart.

        Returns:
            Generator yielding PIL.Image objects
        """
        from .image_utils import create_loading_image, create_no_image_placeholder

        # Get chart generator (singleton)
        if self._chart_generator is None:
            from .gaia_chart import get_gaia_chart_generator

            self._chart_generator = get_gaia_chart_generator(
                self.config_object, self.shared_state
            )

        catalog_dir = gaia_catalog_dir()

        if catalog_dir is None:
            logger.warning("Gaia star catalog not found (pack not installed)")
            placeholder = create_no_image_placeholder(display_class, burn_in=burn_in)
            yield placeholder
            return

        try:
            # Ensure catalog loading started
            logger.debug("Calling chart_generator.ensure_catalog_loading()...")
            self._chart_generator.ensure_catalog_loading()
            logger.debug(f"Catalog state: {self._chart_generator.get_catalog_state()}")

            # Create generator that yields converted images
            for image in self._chart_generator.generate_chart(
                catalog_object,
                (display_class.fov_res, display_class.fov_res),
                burn_in=burn_in,
                display_class=display_class,
                roll=roll,
            ):
                if image is None:
                    # Catalog not ready yet, show "Loading..." with progress
                    if self._chart_generator.catalog:
                        progress_text = self._chart_generator.catalog.load_progress
                        progress_percent = self._chart_generator.catalog.load_percent
                    else:
                        progress_text = "Initializing..."
                        progress_percent = 0

                    loading_image = create_loading_image(
                        display_class,
                        message="Loading...",
                        progress_text=progress_text,
                        progress_percent=progress_percent,
                    )
                    loading_image.image_type = ImageType.LOADING
                    yield loading_image
                else:
                    # Convert chart to red and yield it
                    red_image = ImageChops.multiply(
                        image.convert("RGB"), display_class.colors.red_image
                    )
                    # Mark as Gaia chart image
                    red_image.image_type = ImageType.GAIA_CHART  # type: ignore[attr-defined]
                    yield red_image

        except Exception as e:
            logger.error(f"Gaia chart generation failed: {e}", exc_info=True)
            placeholder = create_no_image_placeholder(display_class, burn_in=burn_in)
            placeholder.image_type = ImageType.ERROR
            yield placeholder
