#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
This module is used at runtime
to handle catalog image loading
"""

import math
import os
import time
from pathlib import Path, PurePosixPath
from typing import List, Optional, Sequence, Tuple
from PIL import Image, ImageChops, ImageDraw
from PiFinder import data_packs
from PiFinder import image_util
from PiFinder import utils
import PiFinder.ui.ui_utils as ui_utils
import logging

BASE_IMAGE_PATH = f"{utils.data_dir}/catalog_images"
CATALOG_PATH = f"{utils.astro_data_dir}/pifinder_objects.db"
# Seconds between two checks of the catalog-images pack. A pack that becomes
# installed then shows without an app restart.
PACK_ROOT_CHECK_SECONDS = 5.0


logger = logging.getLogger("Catalog.Images")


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


def rotation_radians(image_rotate: float) -> float:
    """Image rotation as a y-down pixel-space angle, in radians.

    PIL's Image.rotate() turns the image counterclockwise, which in
    y-down pixel coordinates is a rotation by the negated angle.
    """
    return math.radians(-image_rotate)


def cardinal_vectors(
    image_rotate: float, fx: int = 1, fy: int = 1
) -> Tuple[Tuple[float, float], Tuple[float, float]]:
    """Return (nx, ny), (ex, ey) unit vectors for North and East.

    image_rotate: degrees the POSS image was rotated (180 + roll).
    fx, fy: -1 to mirror that axis (flip/flop), +1 otherwise.
    """
    theta = rotation_radians(image_rotate)
    n = (fx * math.sin(theta), fy * -math.cos(theta))
    e = (-fx * math.cos(theta), -fy * math.sin(theta))
    return n, e


def size_overlay_points(
    extents: List[float],
    pa: float,
    image_rotate: float,
    px_per_arcsec: float,
    cx: float,
    cy: float,
    fx: int = 1,
    fy: int = 1,
) -> Optional[List[Tuple[float, float]]]:
    """Compute outline points for the size overlay.

    Returns a list of (x, y) tuples.
    For 1 extent returns None (caller should use native ellipse).
    """
    if not extents or len(extents) == 1:
        return None

    theta = rotation_radians(image_rotate) - math.radians(pa + 90)
    cos_t = math.cos(theta)
    sin_t = math.sin(theta)

    points = []
    if len(extents) == 2:
        rx = extents[0] * px_per_arcsec / 2
        ry = extents[1] * px_per_arcsec / 2
        for i in range(36):
            t = 2 * math.pi * i / 36
            x = rx * math.cos(t)
            y = ry * math.sin(t)
            points.append(
                (cx + fx * (x * cos_t - y * sin_t), cy + fy * (x * sin_t + y * cos_t))
            )
    else:
        step = 2 * math.pi / len(extents)
        for i, ext in enumerate(extents):
            angle = i * step - math.pi / 2
            r = ext * px_per_arcsec / 2
            x = r * math.cos(angle)
            y = r * math.sin(angle)
            points.append(
                (cx + fx * (x * cos_t - y * sin_t), cy + fy * (x * sin_t + y * cos_t))
            )
    return points


def vertex_overlay_points(
    vertices: List[List[float]],
    obj_ra: float,
    obj_dec: float,
    image_rotate: float,
    px_per_arcsec: float,
    cx: float,
    cy: float,
    fx: int = 1,
    fy: int = 1,
) -> List[Tuple[float, float]]:
    """Project RA/Dec vertex pairs to pixel coords via gnomonic projection.

    vertices: list of [ra, dec] pairs in degrees.
    obj_ra, obj_dec: object center in degrees.
    Returns list of (x, y) pixel tuples.
    """
    theta = rotation_radians(image_rotate)
    cos_t = math.cos(theta)
    sin_t = math.sin(theta)

    ra0 = math.radians(obj_ra)
    dec0 = math.radians(obj_dec)
    cos_dec0 = math.cos(dec0)
    sin_dec0 = math.sin(dec0)

    points = []
    for ra_deg, dec_deg in vertices:
        ra = math.radians(ra_deg)
        dec = math.radians(dec_deg)
        cos_dec = math.cos(dec)
        sin_dec = math.sin(dec)
        dra = ra - ra0

        cos_c = sin_dec0 * sin_dec + cos_dec0 * cos_dec * math.cos(dra)
        if cos_c <= 0:
            continue
        # gnomonic: xi points East, eta points North (radians)
        xi = (cos_dec * math.sin(dra)) / cos_c
        eta = (cos_dec0 * sin_dec - sin_dec0 * cos_dec * math.cos(dra)) / cos_c

        # convert to arcsec offsets then pixels
        dx_arcsec = -xi * 206264.806  # negate: East is left on POSS
        dy_arcsec = -eta * 206264.806  # negate: North is up, pixel y is down

        dx_px = dx_arcsec * px_per_arcsec
        dy_px = dy_arcsec * px_per_arcsec

        # apply image rotation
        rx = dx_px * cos_t - dy_px * sin_t
        ry = dx_px * sin_t + dy_px * cos_t

        points.append((cx + fx * rx, cy + fy * ry))
    return points


def _orient_image(return_image, roll, flip_image, flop_image):
    """
    Orient a source survey image to match the eyepiece view.

    Applies the fixed 180° baseline rotation (plus the live solve roll),
    then the active telescope's flip/flop mirrors:
        flip_image -> top-to-bottom (vertical) mirror
        flop_image -> left-to-right (horizontal) mirror

    Mirrors are applied AFTER the rotation so a mirrored optical train
    (e.g. a refractor/SCT with a star diagonal) correctly reverses the
    apparent sense of roll. See ADR 0003.
    """
    # rotate for roll / newtonian orientation
    image_rotate = 180
    if roll is not None:
        image_rotate += roll
    return_image = return_image.rotate(image_rotate)

    if flip_image:
        return_image = return_image.transpose(Image.FLIP_TOP_BOTTOM)
    if flop_image:
        return_image = return_image.transpose(Image.FLIP_LEFT_RIGHT)

    return return_image


def get_display_image(
    catalog_object,
    eyepiece_text,
    fov,
    roll,
    display_class,
    burn_in=True,
    magnification=None,
    show_nsew=True,
    show_bbox=True,
    flip_image=False,
    flop_image=False,
    no_image_lines=None,
):
    """
    Returns a 128x128 image buffer for
    the catalog object/source
    Resizing/cropping as needed to achieve FOV
    in degrees
        fov: 1-.125
    roll:
        degrees
    no_image_lines: the text for an object without an image. The first line
        is in the large font, the others in the base font.
    """
    object_image_path = resolve_image_name(catalog_object, source="POSS")
    logger.debug("object_image_path = %s", object_image_path)
    if not os.path.exists(object_image_path):
        return_image = Image.new("RGB", display_class.resolution)
        ri_draw = ImageDraw.Draw(return_image)
        if burn_in:
            if no_image_lines is None:
                no_image_lines = [_("No image")]
            _draw_no_image(ri_draw, display_class, no_image_lines)
    else:
        return_image = Image.open(object_image_path)

        image_rotate = 180
        if roll is not None:
            image_rotate += roll

        # Orient to match the eyepiece view (see ADR 0003)
        return_image = _orient_image(return_image, roll, flip_image, flop_image)

        # FOV
        fov_size = int(1024 * fov / 2)
        return_image = return_image.crop(
            (
                512 - fov_size,
                512 - fov_size,
                512 + fov_size,
                512 + fov_size,
            )
        )
        return_image = return_image.resize(
            (display_class.fov_res, display_class.fov_res), Image.LANCZOS
        )

        # RED
        return_image = image_util.make_red(return_image, display_class.colors)

        if burn_in:
            # circle
            _circle_dim = Image.new(
                "RGB",
                (display_class.fov_res, display_class.fov_res),
                display_class.colors.get(127),
            )
            _circle_draw = ImageDraw.Draw(_circle_dim)
            _circle_draw.ellipse(
                [2, 2, display_class.fov_res - 2, display_class.fov_res - 2],
                fill=display_class.colors.get(255),
            )
            return_image = ImageChops.multiply(return_image, _circle_dim)

            ri_draw = ImageDraw.Draw(return_image)
            ri_draw.ellipse(
                [2, 2, display_class.fov_res - 2, display_class.fov_res - 2],
                outline=display_class.colors.get(64),
                width=1,
            )

            cx = display_class.fov_res / 2
            cy = display_class.fov_res / 2
            fx = -1 if flop_image else 1
            fy = -1 if flip_image else 1

            # NSEW cardinal labels — show the leftmost and rightmost of the
            # four cardinals, out at the FOV ring. Clamped clear of the
            # titlebar and footer text (drawn later, full brightness) so
            # both letters always stay visible.
            if show_nsew:
                (nx, ny), (ex, ey) = cardinal_vectors(image_rotate, fx, fy)
                label_font = display_class.fonts.base
                label_color = display_class.colors.get(128)
                r_label = display_class.fov_res / 2 - 2
                top_limit = display_class.titlebar_height + label_font.height
                bottom_limit = display_class.fov_res - label_font.height * 2
                candidates = [
                    ("N", nx, ny),
                    ("S", -nx, -ny),
                    ("E", ex, ey),
                    ("W", -ex, -ey),
                ]
                by_x = sorted(candidates, key=lambda c: c[1])
                for label, dx, dy in (by_x[0], by_x[-1]):
                    lx = cx + dx * r_label - label_font.width / 2
                    ly = cy + dy * r_label - label_font.height / 2
                    lx = max(0, min(lx, display_class.fov_res - label_font.width))
                    ly = max(top_limit, min(ly, bottom_limit))
                    ui_utils.shadow_outline_text(
                        ri_draw,
                        (lx, ly),
                        label,
                        font=label_font,
                        align="left",
                        fill=label_color,
                        shadow_color=display_class.colors.get(0),
                        outline=1,
                    )

            # Size overlay
            extents = catalog_object.size.extents
            if show_bbox and extents and fov > 0:
                px_per_arcsec = display_class.fov_res / (fov * 3600)
                overlay_color = display_class.colors.get(100)

                if catalog_object.size.is_vertices:
                    points = vertex_overlay_points(
                        extents,
                        catalog_object.ra,
                        catalog_object.dec,
                        image_rotate,
                        px_per_arcsec,
                        cx,
                        cy,
                        fx,
                        fy,
                    )
                    if len(points) >= 2:
                        ri_draw.line(points, fill=overlay_color, width=1)
                elif len(extents) == 1:
                    r = extents[0] * px_per_arcsec / 2
                    ri_draw.ellipse(
                        [cx - r, cy - r, cx + r, cy + r],
                        outline=overlay_color,
                        width=1,
                    )
                else:
                    points = size_overlay_points(
                        extents,
                        catalog_object.size.position_angle,
                        image_rotate,
                        px_per_arcsec,
                        cx,
                        cy,
                        fx,
                        fy,
                    )
                    if points:
                        ri_draw.polygon(points, outline=overlay_color)

        # Pad out image if needed
        if display_class.fov_res != display_class.resX:
            pad_image = Image.new("RGB", display_class.resolution)
            pad_image.paste(
                return_image,
                (
                    int((display_class.resX - display_class.fov_res) / 2),
                    0,
                ),
            )
            return_image = pad_image
            ri_draw = ImageDraw.Draw(return_image)
        if display_class.fov_res != display_class.resY:
            pad_image = Image.new("RGB", display_class.resolution)
            pad_image.paste(
                return_image,
                (
                    0,
                    int((display_class.resY - display_class.fov_res) / 2),
                ),
            )
            return_image = pad_image
            ri_draw = ImageDraw.Draw(return_image)

    if burn_in:
        # Top text - FOV on left, magnification on right
        ui_utils.shadow_outline_text(
            ri_draw,
            (1, display_class.titlebar_height - 1),
            f"{fov:0.2f}°",
            font=display_class.fonts.base,
            align="left",
            fill=display_class.colors.get(254),
            shadow_color=display_class.colors.get(0),
            outline=2,
        )

        magnification_text = (
            f"{magnification:.0f}x" if magnification and magnification > 0 else "?x"
        )
        ui_utils.shadow_outline_text(
            ri_draw,
            (
                display_class.resX - (display_class.fonts.base.width * 4),
                display_class.titlebar_height - 1,
            ),
            magnification_text,
            font=display_class.fonts.base,
            align="right",
            fill=display_class.colors.get(254),
            shadow_color=display_class.colors.get(0),
            outline=2,
        )

        # Bottom text - only eyepiece information
        ui_utils.shadow_outline_text(
            ri_draw,
            (1, display_class.resY - (display_class.fonts.base.height * 1.1)),
            eyepiece_text,
            font=display_class.fonts.base,
            align="left",
            fill=display_class.colors.get(128),
            shadow_color=display_class.colors.get(0),
            outline=2,
        )

    return return_image


def _draw_no_image(ri_draw, display_class, lines: Sequence[str]) -> None:
    """Centred text for an object without an image: the first line in the
    large font, the others in the base font, each wrapped to the screen."""
    margin = 4
    width = display_class.resX - 2 * margin
    fonts = display_class.fonts
    placed = []
    for index, line in enumerate(lines):
        font = fonts.large if index == 0 else fonts.base
        for part in ui_utils.wrap_to_width(line, font.font.getlength, width):
            placed.append((part, font, 128 if index == 0 else 192))
    line_gap = 2
    block_height = sum(font.height + line_gap for _part, font, _fill in placed)
    y = max(
        display_class.titlebar_height + 12,
        (display_class.resY - block_height) // 2,
    )
    for part, font, fill in placed:
        x = max(0, (display_class.resX - font.font.getlength(part)) // 2)
        ri_draw.text((x, y), part, font=font.font, fill=display_class.colors.get(fill))
        y += font.height + line_gap


def resolve_image_name(catalog_object, source):
    """
    returns the image path for this object

    For each name of the object, the catalog-images pack comes first. Before
    the pack is installed, a migrated card has its adopted shards. The old
    folder BASE_IMAGE_PATH comes last. The pack holds only POSS images.
    """
    pack_root = catalog_pack_root.get() if source == "POSS" else None

    def find_image(image_name) -> Optional[str]:
        relative = f"{str(image_name)[-1]}/{image_name}_{source}.jpg"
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
