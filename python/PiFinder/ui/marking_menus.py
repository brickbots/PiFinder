#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
This module contains classes and utilities
related to the marking menu system

"""

import unicodedata
from math import pi
from typing import TYPE_CHECKING, Any, Union

from PIL import Image, ImageDraw, ImageChops
from PiFinder.ui.fonts import Font
from dataclasses import dataclass, field
from PiFinder.displays import DisplayBase

if TYPE_CHECKING:

    def _(a) -> Any:
        return a


# The widest label that fits a quarter of the ring on the 128 pixel
# display, in character cells.
MAX_LABEL_CELLS = 8
# The part of a quarter that a label can fill, in degrees.
LABEL_ARC = 86


def _char_cells(char: str) -> int:
    """A wide character, for example a Chinese one, fills two cells."""
    return 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1


def label_cells(label: str) -> int:
    """The width of a label on the ring, in character cells."""
    return sum(_char_cells(char) for char in label.upper())


@dataclass
class MarkingMenuOption:
    enabled: bool = True  # Should this item be enabled/clickable
    # Selecting this option shows the screen's help. The menu manager reads
    # this flag, not the label, because the label is translated.
    is_help: bool = False
    label: str = ""
    selected: bool = False  # shade bg?
    callback: Any = None
    menu_jump: Union[None, str] = None
    value: Any = None

    def __str__(self):
        return self.label

    def __repr__(self):
        return self.label


def help_option() -> MarkingMenuOption:
    """The HELP option, the default ``up`` of every marking menu."""
    # TRANSLATORS: Quick Menu label that shows the help of the screen, at most 8 characters (a Chinese character counts as two)
    return MarkingMenuOption(label=_("HELP"), is_help=True)


@dataclass
class MarkingMenu:
    down: MarkingMenuOption
    left: MarkingMenuOption
    right: MarkingMenuOption
    up: MarkingMenuOption = field(default_factory=help_option)

    def select_none(self):
        self.up.selected = False
        self.down.selected = False
        self.left.selected = False
        self.right.selected = False


def render_marking_menu(
    bg_image: Image.Image,
    menu: MarkingMenu,
    display_class: DisplayBase,
    radius: int,
    highlight: Union[None, MarkingMenuOption] = None,
) -> Image.Image:
    """
    Renders the full marking menu on top of the BG image
    """

    _UP_ARROW = ""
    menu_items = [menu.up, menu.right, menu.down, menu.left]

    # Dim BG Image
    bg_draw = ImageDraw.Draw(bg_image, mode="RGBA")
    bg_draw.rectangle(
        [
            0,
            display_class.titlebar_height,
            display_class.resolution[0],
            display_class.resolution[1],
        ],
        fill=(0, 0, 0, 128),
    )

    # we need some padding here
    outer_radius = radius + display_class.fonts.large.height - 1
    inner_radius = radius - 3

    display_center = (
        display_class.resolution[0] / 2,
        display_class.resolution[1] / 2,
    )
    offset_center = (
        display_center[0],
        display_center[1] + int(display_class.titlebar_height / 2),
    )

    # cut circle out of BG image
    cutter = Image.new("RGB", display_class.resolution, (255, 255, 255))
    cutter_draw = ImageDraw.Draw(cutter)
    cutter_draw.circle(offset_center, outer_radius, outline=(0, 0, 0), fill=(0, 0, 0))
    cutter_draw.circle(
        offset_center, inner_radius, outline=(255, 255, 255), fill=(255, 255, 255)
    )
    bg_image = ImageChops.multiply(cutter, bg_image)

    # Draw menu
    menu_image = Image.new("RGB", display_class.resolution)

    # Pie slices....
    for i, menu_item in enumerate(menu_items):
        menu_draw = ImageDraw.Draw(menu_image)
        start_angle = i * 90 - 135
        end_angle = i * 90 + 90 - 135
        fill_color = display_class.colors.get(0)
        text_color = display_class.colors.get(255)
        if menu_item.selected:
            fill_color = display_class.colors.get(64)

        if menu_item == highlight:
            fill_color = display_class.colors.get(128)

        menu_draw.pieslice(
            [
                display_center[0] - outer_radius,
                display_center[1] - outer_radius,
                display_center[0] + outer_radius,
                display_center[1] + outer_radius,
            ],
            start_angle,
            end_angle,
            fill_color,
            display_class.colors.get(128),
            1,
        )

        menu_text = render_menu_item(
            menu_item,
            i,
            display_class.fonts.large,
            text_color,
            display_class.resolution,
            radius,
        )
        menu_image = ImageChops.add(menu_image, menu_text)

    # offset menu text down to center of menu area
    offset_menu_image = Image.new("RGB", display_class.resolution)
    offset_menu_image.paste(menu_image, (0, int(display_class.titlebar_height / 2)))

    # Inner Circle
    menu_draw = ImageDraw.Draw(offset_menu_image)
    menu_draw.circle(
        offset_center,
        inner_radius,
        outline=display_class.colors.get(128),
        fill=display_class.colors.get(0),
    )

    # Arrows
    arrow_image = Image.new("RGB", display_class.resolution)
    arrow_draw = ImageDraw.Draw(arrow_image)
    arrow_draw.text(
        (
            offset_center[0] - int(display_class.fonts.huge.width / 2),
            offset_center[1]
            - inner_radius
            - int(display_class.fonts.huge.height / 2)
            + 2,
        ),
        _UP_ARROW,
        font=display_class.fonts.huge.font,
        fill=display_class.colors.get(128),
    )
    offset_menu_image = ImageChops.add(offset_menu_image, arrow_image)
    base_arrow_image = arrow_image.copy()
    offset_menu_image = ImageChops.add(
        offset_menu_image, arrow_image.rotate(90, center=offset_center)
    )
    arrow_image = base_arrow_image.copy()
    offset_menu_image = ImageChops.add(
        offset_menu_image, arrow_image.rotate(180, center=offset_center)
    )
    arrow_image = base_arrow_image.copy()
    offset_menu_image = ImageChops.add(
        offset_menu_image, arrow_image.rotate(270, center=offset_center)
    )

    return ImageChops.add(bg_image, offset_menu_image)


def render_menu_item(
    menu_item: MarkingMenuOption,
    position: int,
    font_obj: Font,
    color: tuple[int, int, int],
    resolution: tuple[int, int],
    radius: int,
) -> Image.Image:
    """
    Takes menu text and renders a curved
    version.

    text: string to render
    position: integer reprenting MM position
        0 = top, 1 = right, 2 = bottom, 3 = left
    radius: inside radius of curve
    """
    base_angle = 90 * position
    text = menu_item.label.upper()
    cells = label_cells(text)

    # The angle of one cell. A label that is too wide for its quarter gets
    # a smaller angle, so the characters move nearer to each other.
    cell_angle = 360 / ((radius * pi * 2) / font_obj.width) - 1.5
    if cells:
        cell_angle = min(cell_angle, LABEL_ARC / cells)
    total_angle = cell_angle * cells
    start_angle = base_angle - (total_angle / 2)
    char_y_pos = int((resolution[1] / 2) - radius) - font_obj.height

    if position == 2:
        # Bottom, we want text upright
        cell_angle = cell_angle * -1
        start_angle = total_angle / 2
        char_y_pos = int((resolution[1] / 2) + radius - 4)

    return_image = Image.new("RGB", resolution)

    cells_done = 0
    for char_to_render in text:
        char_cells = _char_cells(char_to_render)
        # The centre of the character is the centre of its cells.
        this_angle = (start_angle + cell_angle * (cells_done + char_cells / 2)) * -1
        cells_done += char_cells
        char_x_pos = int((resolution[0] / 2) - (font_obj.width * char_cells / 2)) + 1
        char_image = Image.new("RGB", resolution)
        char_draw = ImageDraw.Draw(char_image)

        char_draw.text(
            (char_x_pos, char_y_pos), char_to_render, font=font_obj.font, fill=color
        )
        return_image = ImageChops.add(return_image, char_image.rotate(this_angle))

    # char_draw = ImageDraw.Draw(return_image)
    # char_draw.line((0, resolution[1] / 2, resolution[0], resolution[1] / 2), fill=color)
    # char_draw.line((resolution[0] / 2, 0, resolution[0] / 2, resolution[1]), fill=color)
    return return_image
