#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
This module contains all the UI Module classes

"""

import numpy as np
import copy
from enum import Enum
from typing import Union, Optional, Tuple
from pathlib import Path
import os
import functools
from functools import cached_property
import math as math
import re

from PIL import Image, ImageChops
from itertools import cycle

from PiFinder.i18n import N_
from PiFinder.ui.marking_menus import MarkingMenuOption, MarkingMenu
from PiFinder.obj_types import OBJ_TYPE_MARKERS
from PiFinder.ui.text_menu import UITextMenu
from PiFinder.ui.base import CurrentSnapshot
from PiFinder.ui.layout import list_layout
from PiFinder.ui.object_details import UIObjectDetails

from PiFinder.calc_utils import aim_degrees, pointing_snapshot
from PiFinder import utils
from PiFinder.composite_object import CompositeObject, MagnitudeObject
from PiFinder.nearby import Nearby
from PiFinder.object_sequence import ObjectSequence
from PiFinder.catalogs import CatalogState, default_display_mode_for
from PiFinder.designations import parse_designation
from PiFinder.ui.ui_utils import (
    TextLayouterScroll,
    draw_text_cached,
    name_deduplicate,
    pointing_arrows,
)
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:

    def _(a) -> Any:
        return a


def _largest_sequence(items) -> int:
    """The largest catalog number in a list. An ObjectSequence gives its
    sequence column, so no catalog object is built: iterating builds one
    object per listing, which took seconds on a full catalog."""
    if isinstance(items, ObjectSequence):
        sequences = items.column("sequence")
        return int(sequences.max()) if len(sequences) else 0
    return max((obj.sequence for obj in items), default=0)


class DisplayModes(Enum):
    """
    Enum for the different modes
    """

    LOCATE = 0  # shows distance to the target
    NAME = 1  # shows common names of the target
    INFO = 2  # shows magnitude, size, seen, ...


class SortOrder(Enum):
    """
    Enum for the different sort orders
    """

    CATALOG_SEQUENCE = 0  # By catalog/sequence
    NEAREST = 1  # By Distance to target
    RA = 3  # By RA


# Config key of the sort order the user last chose. Every object list opens
# in it, also after a restart.
SORT_ORDER_OPTION = "object_list_sort"


def _saved_sort_order(config_object) -> SortOrder:
    """The sort order in the config, or CATALOG_SEQUENCE if there is none."""
    name = config_object.get_option(SORT_ORDER_OPTION)
    if name in SortOrder.__members__:
        return SortOrder[name]
    return SortOrder.CATALOG_SEQUENCE


# Sentinel for "the Nearby spatial index has never been built". A plain None
# can't serve: it is a legitimate dirty_time when no filter is configured.
_NEARBY_INDEX_UNBUILT = object()


# PiFinder's own WDS listing ("WDS 4631") and the WDS coordinate designation
# ("WDS J00568+3830"). parse_designation reads neither: "wds" is not a
# catalog code alias.
_WDS_LISTING_RE = re.compile(r"wds\s*\d+", re.IGNORECASE)
_WDS_COORDINATE_RE = re.compile(r"wds\s*j", re.IGNORECASE)


def _name_group(name: str) -> int:
    """
    Where a name goes in the NAME-mode text: 0 for a real name ("Mu And",
    "h 1057", "HD 208526"), 1 for a PiFinder catalog designation ("SaM 25",
    "M15", "WDS 4631"), 2 for a WDS coordinate designation.
    """
    name = name.strip()
    if _WDS_COORDINATE_RE.match(name):
        return 2
    if _WDS_LISTING_RE.fullmatch(name) or parse_designation(name) is not None:
        return 1
    return 0


def _sort_order_label(sort_order: "SortOrder") -> str:
    if sort_order == SortOrder.CATALOG_SEQUENCE:
        return _("Catalog")
    if sort_order == SortOrder.RA:
        return _("RA")
    return _("Nearby")


def _next_target_index(
    new_order,
    old_order,
    old_index: int,
) -> int:
    """
    Where the cursor lands after a list rebuild: on the previously
    selected object if it survived, else on the first of its old
    successors that did (the natural next target once the selection was
    logged or dropped below the altitude filter), clamped as a last
    resort.

    Matches listings by (catalog_code, sequence) — CompositeObject.__eq__
    compares object_id alone, which would land on a *sibling* listing
    (M 31 == NGC 224). Works on the listing-key columns, so no object is
    made.
    """
    if not len(new_order) or not len(old_order):
        return 0
    new_keys = ObjectSequence.of(new_order).column("listing_key")
    old_keys = ObjectSequence.of(old_order).column("listing_key")[max(old_index, 0) :]
    survived = np.flatnonzero(np.isin(old_keys, new_keys))
    if len(survived):
        key = old_keys[survived[0]]
        return int(np.flatnonzero(new_keys == key)[0])
    return min(max(old_index, 0), len(new_order) - 1)


class UIObjectList(UITextMenu):
    """
    Displayes a list of objects
    """

    __help_name__ = "object_list"
    __title__ = N_("OBJECTS")
    checkmark = "󰄵"
    checkmark_no = ""
    sun = "󰖨"
    bulb = "󰛨"
    star = ""
    ruler = ""

    def __init__(self, *args, **kwargs) -> None:
        # hack at our item definition here to allow re-use of UITextMenu
        item_definition = copy.copy(kwargs["item_definition"])
        item_definition["select"] = "single"
        item_definition["items"] = []
        kwargs["item_definition"] = item_definition

        super().__init__(*args, **kwargs)
        self.screen_direction = self.config_object.get_option("screen_direction")

        self._menu_items: ObjectSequence = ObjectSequence()
        self._menu_items_sorted: ObjectSequence = ObjectSequence()
        self.catalog_info_1: str = ""
        self.catalog_info_2: str = ""
        # Filter dirty_time the Nearby spatial index was last built against
        self._nearby_index_key: Any = _NEARBY_INDEX_UNBUILT
        # Filter dirty_time the object list was last built against
        self._list_dirty_time: Any = _NEARBY_INDEX_UNBUILT

        # Init display mode defaults
        self._init_display_mode()

        # Open in the sort order the user last chose
        self.current_sort = _saved_sort_order(self.config_object)

        marker_path = Path(utils.pifinder_dir, "markers")
        self.markers = {}
        render_size = (11, 11)
        for filename in os.listdir(marker_path):
            if filename.startswith("mrk_"):
                marker_code = filename[4:-4]
                _image = Image.new("RGB", render_size)
                _image.paste(
                    Image.open(f"{marker_path}/mrk_{marker_code}.png"),
                    (0, 0),
                )
                self.markers[marker_code] = ImageChops.multiply(
                    _image, Image.new("RGB", render_size, self.colors.get(255))
                )

        self.jump_to_number = CatalogSequence()
        self.jump_input_display = False
        self.ScrollTextLayout = functools.partial(
            TextLayouterScroll, draw=self.draw, color=self.colors.get(255)
        )
        self.last_item_index = -1
        self.item_text_scroll: Union[None, TextLayouterScroll] = None

        # Base marking menu
        marking_menu_down = MarkingMenuOption()

        # Add refresh option for comet catalog only
        if (
            self.item_definition.get("objects") == "catalog"
            and self.item_definition.get("value") == "CM"
        ):
            marking_menu_down = MarkingMenuOption(
                # TRANSLATORS: Quick Menu label, at most 8 characters (a Chinese character counts as two)
                label=_("Refresh"),
                callback=self.mm_refresh_comets,  # TRANSLATORS: Marking menu option to refresh comet catalog
            )

        self.marking_menu = MarkingMenu(
            left=MarkingMenuOption(
                # TRANSLATORS: Quick Menu label, at most 8 characters (a Chinese character counts as two)
                label=_("Sort"),
                callback=MarkingMenu(
                    up=MarkingMenuOption(),
                    left=MarkingMenuOption(
                        # TRANSLATORS: Quick Menu label, at most 8 characters (a Chinese character counts as two)
                        label=_("Nearest"),
                        callback=self.mm_change_sort,
                    ),
                    down=MarkingMenuOption(),
                    right=MarkingMenuOption(
                        # TRANSLATORS: Quick Menu label, at most 8 characters (a Chinese character counts as two)
                        label=_("Standard"),
                        callback=self.mm_change_sort,
                    ),
                ),
            ),
            down=marking_menu_down,
            # TRANSLATORS: Quick Menu label, at most 8 characters (a Chinese character counts as two)
            right=MarkingMenuOption(label=_("Filter"), menu_jump="filter_options"),
        )

        if self.current_sort == SortOrder.CATALOG_SEQUENCE:
            self.marking_menu.left.callback.right.selected = True
        if self.current_sort == SortOrder.NEAREST:
            self.marking_menu.left.callback.left.selected = True
        if self.current_sort == SortOrder.RA:
            self.marking_menu.left.callback.down.selected = True

        # sort() uses the Nearby ranking when the list opens in NEAREST
        self.nearby = Nearby(CurrentSnapshot())

        # Update object list populates self._menu_items
        # Force update because this is the first time and we
        # need to get the object list always
        self.refresh_object_list(force_update=True)

    @property
    def mount_type(self) -> str:
        """The Mount Type setting, which can change while this list is open."""
        return self.config_object.get_option("mount_type")

    def _init_display_mode(self) -> None:
        """
        Start in the default display mode of the list's catalog: NAME for
        catalogs whose objects go by name (planets, stars, doubles), LOCATE
        for the others and for lists that mix catalogs. The cycle is advanced
        to that mode, so SQUARE goes on to the next mode in the usual order.
        """
        start_mode = DisplayModes.LOCATE
        if self.item_definition.get("objects") == "catalog":
            catalog_code = self.item_definition.get("value", "")
            catalog = self.catalogs.get_catalog_by_code(catalog_code)
            start_mode = DisplayModes[
                catalog.default_display_mode
                if catalog is not None
                else default_display_mode_for(catalog_code)
            ]

        self.mode_cycle = cycle(DisplayModes)
        self.current_mode = next(self.mode_cycle)
        while self.current_mode != start_mode:
            self.current_mode = next(self.mode_cycle)

    def refresh_object_list(self, force_update=False):
        """
        Called whenever the object list might need to be updated.
        Updated here means reloaded from filtered catalog sources
        where possible

        force_update ignores filter dirty flag
        """
        catalog_filter = self.catalogs.catalog_filter
        if (
            not force_update
            and not catalog_filter.is_dirty()
            and catalog_filter.dirty_time == self._list_dirty_time
        ):
            return

        # sort() resets the cursor to the top; keep it on the selected
        # object (or its old successor) across the rebuild instead.
        old_order = self._menu_items_sorted
        old_index = self._current_item_index

        # Filter only the catalogs this list shows: a large catalog (WDS has
        # over 130,000 objects) must not slow down opening a small one.
        self.catalogs.filter_catalogs(self._source_catalogs())

        # The object list can display objects from various sources
        # This key of the item definition controls where to get the
        # particular object list
        if self.item_definition["objects"] == "catalogs.filtered":
            self._menu_items = self.catalogs.get_objects(
                only_selected=True, filtered=True
            )

        if self.item_definition["objects"] == "catalog":
            for catalog in self._source_catalogs():
                self._menu_items = catalog.as_sequence(filtered=True)
                age = catalog.get_age()
                self.catalog_info_2 = "" if age is None else str(round(age, 0))

        if self.item_definition["objects"] == "recent":
            self._menu_items = ObjectSequence.of(self.ui_state.recent_list())

        if self.item_definition["objects"] == "custom":
            # item_definition must contain a list of CompositeObjects
            object_list = self.item_definition["object_list"]
            # Opt-in filtering: observing lists honour the active filter
            # (altitude, magnitude, etc); ad-hoc lists like name-search
            # results are shown as-is.
            if self.item_definition.get("filtered", False):
                object_list = self.catalogs.catalog_filter.apply(object_list)
            self._menu_items = ObjectSequence.of(object_list)

        # The header count describes the catalog behind the screen, so it is
        # deliberately the whole filtered set -- not the possibly-shorter list
        # the carousel is currently navigating (see get_nr_of_menu_items).
        self.catalog_info_1 = str(len(self._menu_items))
        self._menu_items_sorted = self._menu_items
        # _menu_items was rebuilt from source, so the spatial index no longer
        # describes it whatever the filter's dirty_time says.
        self._nearby_index_key = _NEARBY_INDEX_UNBUILT
        self.sort()
        self._current_item_index = _next_target_index(
            self._menu_items_sorted, old_order, old_index
        )
        self._list_dirty_time = catalog_filter.dirty_time

    def _source_catalogs(self) -> list:
        """The catalogs whose filtered objects this list shows."""
        source = self.item_definition["objects"]
        if source == "catalogs.filtered":
            return self.catalogs.get_catalogs(only_selected=True)
        if source == "catalog":
            return [
                catalog
                for catalog in self.catalogs.get_catalogs(only_selected=False)
                if catalog.catalog_code == self.item_definition["value"]
            ]
        return []

    def get_nr_of_menu_items(self):
        """
        How many rows the carousel can navigate.

        UITextMenu counts ``_menu_items``, but this screen draws, scrolls,
        opens and serialises ``_menu_items_sorted`` -- which is shorter
        whenever the active sort produces fewer rows than the source list
        (the Nearby sort caps at NEAREST_LIST_CAP, and deduplicates listings
        that share an object_id). Counting the source instead would let the
        cursor address rows that do not exist.

        The catalog's own object count is reported separately, in
        ``catalog_info_1``.
        """
        return len(self._menu_items_sorted)

    def _get_catalog_status_message(self) -> Tuple[Optional[str], Optional[int]]:
        """
        Generate status message explaining why catalog might be empty.
        Returns tuple of (message, progress_percentage).
        Returns (None, None) if catalog is ready (empty is due to filtering).

        Also handles refreshing object list when catalog transitions to READY.
        """
        if self.item_definition.get("objects") != "catalog":
            return (None, None)

        catalog_code = self.item_definition.get("value")
        if not catalog_code:
            return (None, None)

        for catalog in self.catalogs.get_catalogs(only_selected=False):
            if catalog.catalog_code == catalog_code:
                status = catalog.get_status()

                # Handle state transitions - refresh immediately when transitioning to READY
                if (
                    status.previous != CatalogState.READY
                    and status.current == CatalogState.READY
                ):
                    self.refresh_object_list(force_update=True)

                # Extract progress if available
                progress = None
                if status.data and "progress" in status.data:
                    progress = status.data["progress"]

                # Map state to user-facing messages
                if status.current == CatalogState.READY:
                    return (None, None)
                elif status.current == CatalogState.DOWNLOADING:
                    return (
                        _(
                            "Downloading..."
                        ),  # TRANSLATORS: Status when catalog data is downloading
                        progress,
                    )
                elif status.current == CatalogState.NO_GPS:
                    return (
                        _(
                            "No GPS lock"
                        ),  # TRANSLATORS: Status when waiting for GPS position
                        None,
                    )
                elif status.current == CatalogState.CALCULATING:
                    return (
                        _(
                            "Calculating..."
                        ),  # TRANSLATORS: Status when computing object positions
                        progress,
                    )
                elif status.current == CatalogState.ERROR:
                    return (_("Error"), None)  # TRANSLATORS: Generic error status
                else:
                    return (
                        _("Loading..."),
                        None,
                    )  # TRANSLATORS: Generic loading status

        return (None, None)

    def sort(self, announce: bool = False) -> None:
        """
        Sorts the list by ``current_sort``. With ``announce`` (the user chose
        a sort order), a popup names the order first. A list that opens or
        refreshes shows no popup: the popup would cover the menu slide.
        """
        if announce:
            message = _("Sorting by\n{sort_order}").format(
                sort_order=_sort_order_label(self.current_sort)
            )
            self.message(message, 0.1)
            self.update()

        if self.current_sort == SortOrder.NEAREST:
            if self.catalogs.catalog_filter:
                self._menu_items = self.catalogs.catalog_filter.apply(self._menu_items)
            self._build_nearby_index()
            self._current_item_index = 0
            if self.snapshot.solution().has_pointing():
                self.nearby_refresh()
            else:
                # Show catalog order until the first solve. current_sort stays
                # NEAREST, so update() ranks the list when a solve comes in.
                self._menu_items_sorted = self._menu_items
                if announce:
                    self.message(_("No Solve Yet"), 1)

        if self.current_sort == SortOrder.CATALOG_SEQUENCE:
            self._menu_items_sorted = self._menu_items
            self._current_item_index = 0

        if self.current_sort == SortOrder.RA:
            ra = self._menu_items.column("ra")
            self._menu_items_sorted = self._menu_items.take(
                np.argsort(ra, kind="stable")
            )
            self._current_item_index = 0
        self.update()

    def _build_nearby_index(self) -> None:
        """
        (Re)build the Nearby spatial index, skipping the rebuild while both the
        item list and the filter are unchanged -- the same dirty_time guard
        UIChart uses for its nearby-marker index.
        """
        catalog_filter = getattr(self.catalogs, "catalog_filter", None)
        dirty_time = getattr(catalog_filter, "dirty_time", None)
        if (
            self._nearby_index_key is not _NEARBY_INDEX_UNBUILT
            and self._nearby_index_key == dirty_time
        ):
            return
        self.nearby.set_items(self._menu_items)
        self._nearby_index_key = dirty_time

    def nearby_refresh(self):
        if not self.nearby.has_pointing():
            self._menu_items_sorted = self._menu_items
            self.message(_("No Solve Yet"), 1)
            return
        self._menu_items_sorted = self.nearby.refresh()

    def format_az_alt(self, point_az, point_alt):
        az_arrow_symbol, point_az, alt_arrow_symbol, point_alt = pointing_arrows(
            self, point_az, point_alt, self.mount_type
        )

        if point_az > 100:
            point_az = 99

        if point_az < 10:
            az_string = f"{az_arrow_symbol}{point_az:03.1f}"
        else:
            az_string = f"{az_arrow_symbol}{point_az:03.0f}"

        if point_alt < 10:
            alt_string = f"{alt_arrow_symbol}{point_alt:03.1f}"
        else:
            alt_string = f"{alt_arrow_symbol}{point_alt:03.0f}"

        return az_string, alt_string

    def _interpolate_color(self, mag, min_mag=9, max_mag=16):
        """
        choose a color corresponding to the Magnitude
        """
        if mag <= min_mag:
            return 255
        elif mag >= max_mag:
            return 125
        else:
            return int(255 + ((125 - 255) / (16 - 9)) * (mag - 9))

    def create_name_text(self, obj: CompositeObject) -> str:
        """
        The NAME-mode text: real names first, then PiFinder catalog
        designations, then WDS coordinate designations. The names table
        often puts designations first ("SaM 25, Mu And" on SaM 26); the
        observer looks for the name. The order inside each group is kept, and
        the row's own designation is left out.
        """
        dedups = name_deduplicate(obj.names, [f"{obj.catalog_code}{obj.sequence}"])
        # sorted() is stable, so each group keeps the names table's order.
        return ", ".join(sorted(dedups, key=_name_group))

    # Use 3-letter abbreviations for planets instead of PL1, PL2, etc.
    # Falls back to full name if planet is not in the dictionary.
    def create_shortname_text(self, obj: CompositeObject) -> str:
        if obj.catalog_code == "PL" and obj.names:
            planet_abbrevs = {
                "Mercury": "MER",
                "Venus": "VEN",
                "Moon": "MON",
                "Mars": "MAR",
                "Jupiter": "JUP",
                "Saturn": "SAT",
                "Uranus": "URA",
                "Neptune": "NEP",
                "Pluto": "PLU",
            }
            return planet_abbrevs.get(obj.names[0], obj.names[0])
        # Observing-list coordinate objects have no catalog designation; show
        # their name (e.g. "VY Andromedae") instead of "OBS1". Length is capped
        # to fit the row in update() (which knows the per-row font + screen size).
        if obj.catalog_code == "OBS" and obj.names:
            return obj.names[0]
        return f"{obj.catalog_code}{obj.sequence}"

    def create_locate_text(self, obj: CompositeObject, snapshot=None) -> str:
        az, alt = aim_degrees(
            self.snapshot,
            self.mount_type,
            self.screen_direction,
            obj,
            snapshot=snapshot,
        )
        if az:
            az_txt, alt_txt = self.format_az_alt(az, alt)
            distance = f"{az_txt} {alt_txt}"
        else:
            distance = "--- ---"
            # distance = obj.names[0] if obj.names else "--- ---"

        return distance

    def create_aka_text(self, obj: CompositeObject) -> str:
        full_name = f"{','.join(obj.names)}" if obj.names else ""
        return full_name

    def create_info_text(self, obj: CompositeObject) -> str:
        obj_mag = self._safe_obj_mag(obj)
        mag = f"m{obj_mag:2.0f}" if obj_mag != MagnitudeObject.UNKNOWN_MAG else "m--"
        size_str = str(obj.size)
        size = f"{self.ruler}{size_str}" if size_str else ""
        check = f" {self.checkmark}" if obj.logged else ""
        size_logged = f"{mag} {size}{check}"
        if len(size_logged) > 12:
            size_logged = f"{mag}{check}"
        return size_logged

    def _safe_obj_mag(self, obj: CompositeObject) -> float:
        """
        Extract the magnitude safely from the object
        """
        return obj.mag.filter_mag

    def _obj_to_mag_color(self, obj: CompositeObject) -> int:
        """
        Extract the magnitude safely from the object and convert it to a color
        """
        return self._interpolate_color(self._safe_obj_mag(obj))

    def _get_scrollspeed_config(self):
        scroll_dict = {
            "Off": 0,
            "Fast": TextLayouterScroll.FAST,
            "Med": TextLayouterScroll.MEDIUM,
            "Slow": TextLayouterScroll.SLOW,
        }
        scrollspeed = self.config_object.get_option("text_scroll_speed", "Med")
        return scroll_dict[scrollspeed]

    def _draw_scrollbar(self):
        # Draw scrollbar
        sbr_x = self.display.width
        sbr_y_start = self.display_class.titlebar_height + 1
        sbr_y = self.display.height
        total = self.get_nr_of_menu_items()
        if total <= 0:
            # Nothing to scroll through; a bar would divide by zero anyway.
            return
        one_item_height = max(1, int((sbr_y - sbr_y_start) / total))
        box_pos = (sbr_y - sbr_y_start) * (self._current_item_index) / (total)
        # print(f"{sbr_x=} {sbr_y=} {total=} {box_pos=} {one_item_height=}, {sbr_y_start=}, {self._current_item_index=}, {self.get_nr_of_menu_items()=}")

        self.draw.rectangle(
            (sbr_x - 1, sbr_y_start, sbr_x, sbr_y), fill=self.colors.get(128)
        )
        self.draw.rectangle(
            (
                sbr_x - 1,
                sbr_y_start + box_pos - one_item_height // 2,
                sbr_x,
                sbr_y_start + box_pos + one_item_height // 2,
            ),
            fill=self.colors.get(255),
        )

    def get_line_font_color_pos(
        self,
        line_number,
        menu_item,
        is_focus=False,
        sort_order: SortOrder = SortOrder.CATALOG_SEQUENCE,
    ):
        obj_mag_color = self._obj_to_mag_color(menu_item)

        line_font = self.fonts.base
        line_color = int(self.color_modifier(line_number, sort_order) * obj_mag_color)
        line_pos = self.line_position(line_number)

        if is_focus:
            line_color = obj_mag_color
            line_font = self.fonts.bold
        return line_font, line_color, line_pos

    def color_modifier(self, line_number: int, sort_order: SortOrder):
        # Brightness falloff per row, generated for however many rows the
        # display shows (menu_visible_items). Reproduces the legacy 7-row
        # curves exactly and extends them for the taller 176 panel.
        n = self.display_class.menu_visible_items
        center = n // 2
        if sort_order == SortOrder.NEAREST:
            # symmetric fisheye falloff, brightest at the focus (centre) line
            by_distance = [0.8, 0.75, 0.5, 0.38, 0.3]
            return by_distance[min(abs(line_number - center), len(by_distance) - 1)]
        # CATALOG_SEQUENCE / RA: brightest at the top, descending
        descending = [1, 0.75, 0.75, 0.5, 0.5, 0.38, 0.38, 0.3, 0.3]
        return descending[min(line_number, len(descending) - 1)]

    @cached_property
    def _list_layout(self):
        # On the instance, not in a cache with the instance as key: such a
        # cache keeps each object list in memory for ever.
        return list_layout(self.display_class)

    def line_position(self, line_number, title_offset=20):
        # Row y-positions derive from the display resolution, title-bar height
        # and font metrics (see ui.layout.list_layout). title_offset is kept for
        # call-site compatibility but the anchor now comes from the layout.
        return self._list_layout.rows[line_number].y

    def active(self):
        # trigger refilter
        super().active()

        # check for new push_to
        if self.ui_state.new_pushto():
            self.refresh_object_list(force_update=True)
            self.ui_state.set_new_pushto(False)
            self.show_object_details(0)
        else:
            self.refresh_object_list()

    def _second_text(self, obj: CompositeObject, pointing) -> str:
        """The text beside the name of an object, for the display mode."""
        if self.current_mode == DisplayModes.LOCATE:
            return self.create_locate_text(obj, pointing)
        if self.current_mode == DisplayModes.NAME:
            return self.create_name_text(obj)
        if self.current_mode == DisplayModes.INFO:
            return self.create_info_text(obj)
        return ""

    def update(self, force: bool = False) -> None:
        self.clear_screen()

        # Resolution-flexible row layout: y-positions, the focus selection box
        # and text indent all derive from the display resolution, title-bar
        # height and font metrics.
        layout = list_layout(self.display_class)
        half = layout.center_index
        begin_x = layout.text_x

        # Altitude verdicts age out while the screen sits open (the sky
        # rotates); refresh the list when the filter reports staleness.
        # Before the no-objects check so an emptied-by-altitude list can
        # repopulate as objects rise.
        catalog_filter = self.catalogs.catalog_filter
        if catalog_filter is not None and catalog_filter.is_stale():
            self.refresh_object_list()

        # no objects to display
        if self.get_nr_of_menu_items() == 0:
            # Get catalog-specific status message if available
            status_msg, progress = self._get_catalog_status_message()

            # Re-check menu items in case refresh happened during status check
            if self.get_nr_of_menu_items() > 0:
                # Objects were loaded, continue with normal rendering
                pass
            elif status_msg:
                # Display status message on line 2
                self.draw.text(
                    (begin_x, self.line_position(2)),
                    status_msg,
                    font=self.fonts.bold.font,
                    fill=self.colors.get(255),
                )
                # Display progress percentage on line 3 if available
                if progress is not None:
                    self.draw.text(
                        (begin_x, self.line_position(3)),
                        f"{progress}%",
                        font=self.fonts.bold.font,
                        fill=self.colors.get(255),
                    )
                self.screen_update()
                return
            else:
                # No status message, show default "no objects" message
                self.draw.text(
                    (begin_x, self.line_position(2)),
                    _("No objects"),  # TRANSLATORS: no objects in object list (1/2)
                    font=self.fonts.bold.font,
                    fill=self.colors.get(255),
                )
                self.draw.text(
                    (begin_x, self.line_position(3)),
                    _("match filter"),  # TRANSLATORS: no objects in object list (2/2)
                    font=self.fonts.bold.font,
                    fill=self.colors.get(255),
                )
                self.screen_update()
                return

        # should we refresh the nearby list?
        if self.current_sort == SortOrder.NEAREST and self.nearby.should_refresh():
            # A pointing-driven re-rank, not a list rebuild: the user slewed in
            # order to change what is nearest, so while the cursor sits on the
            # top row it keeps following the pointing. Once they have scrolled
            # off the top they are browsing, and the cursor pins to the
            # selected object as it migrates through the ranking.
            parked_at_top = self._current_item_index == 0
            old_order = self._menu_items_sorted
            old_index = self._current_item_index
            self.nearby_refresh()
            self._current_item_index = (
                0
                if parked_at_top
                else _next_target_index(self._menu_items_sorted, old_order, old_index)
            )

        # Draw sorting mode in the empty rows above the focus line
        if self._current_item_index < half:
            intensity: int = int(64 + (((half - 1) - self._current_item_index) * 32.0))
            draw_text_cached(
                self.screen,
                (begin_x, self.line_position(0)),
                _("{catalog_info_1} obj").format(
                    catalog_info_1=self.catalog_info_1
                )  # TRANSLATORS: number of objects in object list
                + _(", {catalog_info_2}d old").format(
                    catalog_info_2=self.catalog_info_2
                )
                if self.catalog_info_2
                else "",  # TRANSLATORS: suffix to number of objects in object list (indicating age of catalog data)
                self.fonts.bold.font,
                self.colors.get(intensity),
            )
            draw_text_cached(
                self.screen,
                (begin_x, self.line_position(1)),
                _("Sort: {sort_order}").format(
                    sort_order=_sort_order_label(self.current_sort)
                ),
                self.fonts.bold.font,
                self.colors.get(intensity),
            )
        # Draw current selection hint
        self.draw.rectangle(layout.selection_box, outline=self.colors.get(128), width=1)
        line_number, line_pos = 0, 0
        line_color = None
        # One read of the pointing state for all rows of this frame.
        pointing = (
            pointing_snapshot(self.snapshot)
            if self.current_mode == DisplayModes.LOCATE
            else None
        )
        for i in range(
            self._current_item_index - half, self._current_item_index + half + 1
        ):
            if i >= 0 and i < len(self._menu_items_sorted):
                _menu_item = self._menu_items_sorted[i]
                is_focus = line_number == half

                item_name = self.create_shortname_text(_menu_item)
                item_text = self._second_text(_menu_item, pointing)

                # figure out line position / color / font
                line_font, line_color, line_pos = self.get_line_font_color_pos(
                    line_number, _menu_item, is_focus=is_focus
                )

                # Cap the label so it can't overrun the second column drawn to
                # its right (push-to / name / info). Width-aware: derives from
                # the real display width and this row's font, so it adapts to
                # 128/176/320. The reserve is sized in base-font units (the
                # second column's content is the same regardless of row font).
                reserve_px = 9 * self.fonts.base.width
                max_name_chars = max(
                    3,
                    (self.display.width - layout.text_x - reserve_px)
                    // line_font.width,
                )
                if len(item_name) > max_name_chars:
                    item_name = item_name[: max_name_chars - 1] + "…"

                # Type Marker
                line_bg = 32 if is_focus else 0
                marker = self.get_marker(_menu_item.obj_type, line_color, line_bg)
                if marker is not None:
                    self.screen.paste(
                        marker, (layout.marker_x, line_pos + layout.marker_dy)
                    )

                # calculate start of both pieces of text
                begin_x = layout.text_x
                begin_x2 = begin_x + (len(item_name) + 1) * line_font.width

                # draw first text
                draw_text_cached(
                    self.screen,
                    (begin_x, line_pos),
                    item_name,  # TODO I18N: Does this need to be translated?
                    line_font.font,
                    self.colors.get(line_color),
                )
                if is_focus:
                    # should scrolling second text be refreshed?
                    if (
                        not self.item_text_scroll
                        or self.last_item_index != self._current_item_index
                        or item_text != self.item_text_scroll.text
                    ):
                        self.last_item_index = self._current_item_index
                        self.item_text_scroll = self.ScrollTextLayout(
                            item_text,  # TODO I18N: Does this need to be translated?
                            font=self.fonts.bold,
                            width=math.floor(
                                (self.display.width - begin_x2) / line_font.width
                            ),
                            scrollspeed=self._get_scrollspeed_config(),
                        )
                    # draw scrolling second text
                    self.item_text_scroll.draw((begin_x2, line_pos))
                else:
                    # draw non-scrolling second text
                    draw_text_cached(
                        self.screen,
                        (begin_x2, line_pos),
                        item_text,  # TODO I18N: Does this need to be translated?
                        line_font.font,
                        self.colors.get(line_color),
                    )

            line_number += 1

        def preview_text(index: int) -> str:
            obj = self._menu_items_sorted[index]
            name = self.create_shortname_text(obj)
            return f"{name} {self._second_text(obj, pointing)}"

        self.draw_end_hint(
            self._current_item_index,
            len(self._menu_items_sorted),
            layout,
            preview_text,
        )
        if self.jump_input_display:
            self.message(
                str(self.jump_to_number),
                0.1,
                [30, 10, 93, 40],
            )
        self._draw_scrollbar()

        self.screen_update()

    def scroll_to_sequence(
        self, sequence: int, start_at_top=True, direction="down"
    ) -> None:
        """
        Scrolls the list to the first item matching
        this number
        """
        if start_at_top:
            self._current_item_index = 0

        hits = np.flatnonzero(self._menu_items_sorted.column("sequence") == sequence)
        if direction == "down":
            hits = hits[hits > self._current_item_index]
        else:
            hits = hits[hits < self._current_item_index - 1][::-1]
        if len(hits):
            self._current_item_index = int(hits[0])

    def get_marker(
        self, obj_type: str, color: int, bgcolor: int
    ) -> Union[Image.Image, None]:
        """
        Returns the right marker for this object
        multiplied by the color

        returns None if no marker is found for this obj type
        """
        marker = OBJ_TYPE_MARKERS.get(obj_type)
        if marker is None:
            return None

        marker_img = self.markers[marker]

        # dim
        _img = Image.new("RGB", marker_img.size, self.colors.get(color))
        marker_img = ImageChops.multiply(marker_img, _img)

        # raise by bg
        _img = Image.new("RGB", marker_img.size, self.colors.get(bgcolor))
        marker_img = ImageChops.add(marker_img, _img)

        return marker_img

    def refresh(self):
        self.last_item_index = -1

    def key_up(self):
        if self.jump_input_display:
            self.scroll_to_sequence(
                self.jump_to_number.object_number, start_at_top=False, direction="up"
            )
        else:
            super().key_up()

    def key_down(self):
        if self.jump_input_display:
            self.scroll_to_sequence(
                self.jump_to_number.object_number, start_at_top=False, direction="down"
            )
        else:
            super().key_down()

    def cycle_display_mode(self):
        """
        Switch display modes
        """
        if self.jump_input_display:
            self.jump_input_display = False
            self.jump_to_number.reset_number()
        else:
            self.current_mode = next(self.mode_cycle)
            self.refresh()

    def show_object_details(self, object_index):
        """
        Adds the object details UI module for the object
        at object_index to the top of the stack.
        """
        _menu_item = self._menu_items_sorted[object_index]

        object_item_definition = {
            "name": _menu_item.display_name,
            "class": UIObjectDetails,
            "object": _menu_item,
            "object_list": self._menu_items_sorted,
            # The row itself: a list can hold one listing twice (an observing
            # list naming it twice), and only the index tells them apart.
            "object_index": object_index,
            "label": "object_details",
        }
        self.add_to_stack(object_item_definition)

    def key_right(self):
        """
        When right is pressed, move to
        object info screen
        """
        nr_menu_items = self.get_nr_of_menu_items()
        if nr_menu_items == 0 or self._current_item_index >= nr_menu_items:
            return

        # turn off input box if it's there
        if self.jump_input_display:
            self.jump_input_display = False
            self.jump_to_number.reset_number()

        self.show_object_details(self._current_item_index)

    def key_number(self, number):
        if not self.jump_input_display:
            # As many digits as the list's largest number: a Named Stars HIP
            # number or a WDS sequence has six.
            largest = _largest_sequence(self._menu_items_sorted)
            self.jump_to_number.width = max(4, len(str(largest)))
        self.jump_to_number.append_number(number)
        if not self.jump_to_number.has_number():
            self.jump_input_display = False
            return

        self.jump_input_display = True

        # Check for match
        self.scroll_to_sequence(self.jump_to_number.object_number)

        self.update()

    def key_long_up(self):
        self.menu_scroll(-1)

    def key_long_down(self):
        self.menu_scroll(999999999999999999999999999)

    def mm_change_sort(self, marking_menu, menu_item):
        """
        Called to change sort order from MM
        """
        marking_menu.select_none()
        menu_item.selected = True

        if menu_item.label == _("Nearest"):
            self._choose_sort(SortOrder.NEAREST)
            return True

        if menu_item.label == _("Standard"):
            self._choose_sort(SortOrder.CATALOG_SEQUENCE)
            return True

        if menu_item.label == _("RA"):
            self._choose_sort(SortOrder.RA)
            return True

    def _choose_sort(self, sort_order: SortOrder) -> None:
        """Sort by the user's choice and keep it for the next object list."""
        self.current_sort = sort_order
        if _saved_sort_order(self.config_object) != sort_order:
            self.config_object.set_option(SORT_ORDER_OPTION, sort_order.name)
        self.sort(announce=True)

    def mm_jump_to_filter(self, marking_menu, menu_item):
        pass

    def serialize_ui_state(self) -> dict:
        """
        Serialize the current state of the object list for inter-process communication
        """
        try:
            # _current_item_index addresses the sorted list, which is what the
            # screen draws -- indexing _menu_items reports a different object
            # under any sort that reorders or shortens the source.
            current_item = None
            if 0 <= self._current_item_index < len(self._menu_items_sorted):
                obj = self._menu_items_sorted[self._current_item_index]
                # For CompositeObject, use display_name which is JSON serializable
                current_item = (
                    obj.display_name if hasattr(obj, "display_name") else str(obj)
                )

            return {
                "current_index": self._current_item_index,
                "current_item": current_item,
                "total_items": len(self._menu_items_sorted),
                "display_mode": self.current_mode.name
                if hasattr(self.current_mode, "name")
                else str(self.current_mode),
                "sort_order": self.current_sort.name
                if hasattr(self.current_sort, "name")
                else str(self.current_sort),
                "catalog_info_1": self.catalog_info_1,
                "catalog_info_2": self.catalog_info_2,
            }
        except Exception as e:
            return {"error": f"Failed to serialize object list state: {str(e)}"}

    def mm_refresh_comets(self, marking_menu, menu_item):
        """Force refresh of comet data from the internet"""
        catalog = self.catalogs.get_catalog_by_code("CM")
        if catalog and hasattr(catalog, "refresh"):
            self.message(
                _("Refreshing..."), 1
            )  # TRANSLATORS: Status message when refreshing comet catalog
            catalog.refresh()
            # Clear the UI object list and refresh to show status
            self.refresh_object_list(force_update=True)
        return True


class CatalogSequence:
    """
    Holds the string that represents the numeric portion
    of a catalog entry
    """

    def __init__(self):
        self.object_number = 0
        self.width = 4
        self.field = self.get_designator()

    def append_number(self, number):
        number_str = str(self.object_number) + str(number)
        if len(number_str) > self.get_catalog_width():
            number_str = number_str[1:]
        self.object_number = int(number_str)
        self.field = self.get_designator()

    def set_number(self, number):
        self.object_number = number
        self.field = self.get_designator()

    def has_number(self):
        return self.object_number > 0

    def reset_number(self):
        self.object_number = 0
        self.field = self.get_designator()

    def increment_number(self):
        self.object_number += 1
        self.field = self.get_designator()

    def decrement_number(self):
        self.object_number -= 1
        self.field = self.get_designator()

    def get_catalog_name(self):
        return self.catalog_name

    def get_catalog_width(self):
        return self.width

    def get_designator(self):
        number_str = str(self.object_number) if self.has_number() else ""
        return f"{number_str:->{self.get_catalog_width()}}"

    def __str__(self):
        return self.field

    def __repr__(self):
        return self.field
