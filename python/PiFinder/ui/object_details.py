#!/usr/bin/python
# -*- coding:utf-8 -*-
# mypy: ignore-errors
"""
This module contains all the UI code for the object details screen

"""

from PiFinder.i18n import N_
from PiFinder import cat_images
from PiFinder.object_sequence import ObjectSequence, listing_keys
from PiFinder.composite_object import MagnitudeObject
from PiFinder.ui.marking_menus import MarkingMenuOption, MarkingMenu, help_option
from PiFinder.catalog_names import designation_prefix
from PiFinder.obj_types import OBJ_TYPES
from PiFinder.ui.align import align_on_radec
from PiFinder.ui.list_wrap import END_HINT_S, ListWrap
from PiFinder.ui.data_packs import (
    catalog_images_status,
    no_image_lines,
    pack_busy,
)
from PiFinder.ui.log import UILog
from PiFinder.ui.ui_utils import (
    TextLayouterScroll,
    TextLayouter,
    TextLayouterSimple,
    SectionedTextLayouter,
    SpaceCalculatorFixed,
    name_deduplicate,
    draw_pointing_instructions,
)
from PiFinder import calc_utils
from PiFinder.mount_client import track_rates
from PiFinder.mount_client.follow_command import follow_command
from PiFinder.mount_client.settings import AUTO_PORT, OPTIONS, MountSettings
from PiFinder.ui.mount_page import (
    ask_mount_type,
    ARROW_KEYS,
    CONNECT_ITEM,
    GOTO_KEY,
    NEXT_KEY,
    PARK_KEY,
    MountPageState,
    MountSetup,
    draw_connect_page,
    compass_letter,
    draw_mount_page,
    is_connected,
    sky_directions,
    step_command,
)
import functools

from PiFinder.db.observations_db import ObservationsDatabase
from PiFinder.db.objects_db import ObjectsDatabase
import time
from typing import Optional

import numpy as np

from PiFinder.lazy_import import lazy_module

pds = lazy_module("pydeepskylog")
pds_exceptions = lazy_module("pydeepskylog.exceptions")


# Read-only handle to the catalog DB, opened once and shared across detail
# views. Used by _other_catalog_descriptions() to pull an object's listings in
# its *other* catalogs (this always runs on the description view). Like the
# ObservationsDatabase below, this read connection lives for the life of the UI
# process and is closed when that process exits.
_objects_db = None


def _catalog_db() -> ObjectsDatabase:
    global _objects_db
    if _objects_db is None:
        _objects_db = ObjectsDatabase()
    return _objects_db


# Handle to the observations DB, opened once and shared across detail views.
# Constructing one builds the observed-objects cache, so a per-view instance
# rebuilds that cache on every entry into this screen.
_observations_db = None


def _obs_db() -> ObservationsDatabase:
    global _observations_db
    if _observations_db is None:
        _observations_db = ObservationsDatabase()
    return _observations_db


def _listing_index(object_list, listing, hint: Optional[int] = None) -> Optional[int]:
    """
    Where ``listing`` sits in ``object_list`` (an ObjectSequence or a list),
    or None if it isn't there.

    Matched by catalog listing, never by ``==``: CompositeObject equality
    compares object_id, and several catalog listings can share one sky object
    (M 31 and NGC 224), so ``list.index`` or ``ObjectSequence.index`` finds
    whichever sibling listing comes first.

    ``hint`` is the caller's own idea of the position. It wins when that slot
    holds this listing, which is the only way to tell apart a listing that
    appears twice (an observing list naming M 31 twice). Otherwise the first
    slot holding this instance, then the first holding this listing's
    (catalog_code, sequence). An ObjectSequence is searched on its
    listing_key column, so no objects are built for the search.
    """
    key = (listing.catalog_code, listing.sequence)
    if hint is not None and 0 <= hint < len(object_list):
        candidate = object_list[hint]
        candidate_key = (candidate.catalog_code, candidate.sequence)
        if candidate is listing or candidate_key == key:
            return hint
    if isinstance(object_list, ObjectSequence):
        wanted = listing_keys(
            np.array([listing.catalog_code]), np.array([listing.sequence])
        )[0]
        hits = np.flatnonzero(object_list.column("listing_key") == wanted)
        return int(hits[0]) if len(hits) else None
    for index, candidate in enumerate(object_list):
        if candidate is listing:
            return index
    for index, candidate in enumerate(object_list):
        if (candidate.catalog_code, candidate.sequence) == key:
            return index
    return None


# Constants for display modes
DM_DESC = 0  # Display mode for description
DM_LOCATE = 1  # Display mode for LOCATE
DM_POSS = 2  # Display mode for POSS
DM_SDSS = 3  # Display mode for SDSS
DM_CONTRAST = 4  # Display mode for Contrast Reserve explanation
DM_MOUNT = 5  # Display mode for the mount control keys


class UIObjectDetails(ListWrap):
    """
    Shows details about an object
    """

    __help_name__ = "object_details"
    __title__ = N_("OBJECT")
    __ACTIVATION_TIMEOUT = 10

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.contrast = None
        self.screen_direction = self.config_object.get_option("screen_direction")
        self.object = self.item_definition["object"]
        self.object_list = self.item_definition["object_list"]
        # The cursor's slot in object_list. A caller that knows it passes
        # "object_index"; see _listing_index for why it is kept.
        self.object_index = _listing_index(
            self.object_list, self.object, self.item_definition.get("object_index")
        )
        self.object_display_mode = DM_LOCATE
        self.object_image = None
        self._mount_page_state = MountPageState()
        # The object has no image: the image view shows text in its place.
        self._image_missing = False
        self._no_image_lines: list = []
        self._image_checked = 0.0
        # The installed pack has no image of the object: no check again.
        self._image_absent_from_pack = False

        self._object_marking_menu = MarkingMenu(
            left=MarkingMenuOption(),
            right=MarkingMenuOption(label=_("Packs"), menu_jump="data_packs"),
            down=MarkingMenuOption(
                label=_("ALIGN"),
                callback=MarkingMenu(
                    up=MarkingMenuOption(),
                    left=MarkingMenuOption(label=_("CANCEL"), callback=self.mm_cancel),
                    down=MarkingMenuOption(),
                    right=MarkingMenuOption(label=_("ALIGN"), callback=self.mm_align),
                ),
            ),
        )
        # On the mount page: a sync, the mount status, the mount settings
        # and the help of the mount page. The labels are short, as they sit
        # on the ring of the marking menu.
        self._mount_marking_menu = MarkingMenu(
            up=MarkingMenuOption(label=_("SYNC"), callback=self.mm_sync),
            left=help_option(),
            right=MarkingMenuOption(label=_("SETUP"), menu_jump="mount_settings"),
            down=MarkingMenuOption(label=_("STATUS"), menu_jump="mount_status"),
        )
        self.marking_menu = self._object_marking_menu

        # Used for displaying observation counts
        self.observations_db = _obs_db()

        self.simpleTextLayout = functools.partial(
            TextLayouterSimple,
            draw=self.draw,
            color=self.colors.get(255),
            font=self.fonts.base,
        )
        self.descTextLayout: TextLayouter = SectionedTextLayouter(
            "",
            draw=self.draw,
            color=self.colors.get(160),  # body text dimmer; rules drawn at 255
            colors=self.colors,
            font=self.fonts.base,
        )
        self.ScrollTextLayout = functools.partial(
            TextLayouterScroll,
            draw=self.draw,
            color=self.colors.get(255),
            font=self.fonts.base,
        )
        self.space_calculator = SpaceCalculatorFixed(18)
        self.texts = {
            "type-const": self.simpleTextLayout(
                _("No Object Found"),
                font=self.fonts.bold,
                color=self.colors.get(255),
            ),
        }

        # Two-line status messages ("No solve", "Searching for GPS"...) shown in
        # place of the az/alt readout; positions derive from resolution + font.
        msg_x = round(self.display_class.resX * 10 / 128)
        msg_y1 = round(self.display_class.resY * 70 / 128)
        self._pointing_msg_anchor_1 = (msg_x, msg_y1)
        self._pointing_msg_anchor_2 = (msg_x, msg_y1 + self.fonts.large.height + 2)
        self._elipsis_count = 0

        self.active()  # fill in activation time
        self.update_object_info()

    def _layout_designator(self):
        """
        Generates designator layout object
        If there is a selected object which
        is in the catalog, but not in the filtered
        catalog, dim the designator out
        """
        designator_color = 255
        if not self.object.last_filtered_result:
            designator_color = 128

        # layout the name - contrast reserve line
        space_calculator = SpaceCalculatorFixed(14)

        _, typeconst = space_calculator.calculate_spaces(
            self.object.display_name, self.contrast
        )
        return self.simpleTextLayout(
            typeconst,
            font=self.fonts.large,
            color=self.colors.get(designator_color),
        )

    def refresh_designator(self):
        self.texts["designator"] = self._layout_designator()

    def _get_scrollspeed_config(self):
        scroll_dict = {
            "Off": 0,
            "Fast": TextLayouterScroll.FAST,
            "Med": TextLayouterScroll.MEDIUM,
            "Slow": TextLayouterScroll.SLOW,
        }
        scrollspeed = self.config_object.get_option("text_scroll_speed", "Med")
        return scroll_dict[scrollspeed]

    def update_config(self):
        if self.texts.get("aka"):
            self.texts["aka"].set_scrollspeed(self._get_scrollspeed_config())

    def _other_catalog_descriptions(self) -> dict:
        """
        Descriptions from the object's *other* catalog listings (an object can
        live in NGC, M, Collinder, ...), keyed by designation and ordered as
        stored in the DB.  Empty for virtual objects (planets, comets,
        coordinate list entries), which have no DB row.
        """
        if self.object.object_id is None or self.object.object_id < 0:
            return {}
        rows = _catalog_db().get_catalog_objects_by_object_id(self.object.object_id)
        out: dict = {}
        for row in sorted(rows, key=lambda r: r["id"]):
            if (
                row["catalog_code"] == self.object.catalog_code
                and row["sequence"] == self.object.sequence
            ):
                continue  # the home listing is shown first, unlabeled
            desc = (row["description"] or "").strip()
            if desc:
                out[f"{designation_prefix(row['catalog_code'])} {row['sequence']}"] = (
                    desc
                )
        return out

    @property
    def mount_type(self) -> str:
        """The Mount Type setting, which can change while this page is open."""
        return self.config_object.get_option("mount_type")

    def update_object_info(self):
        """
        Generates object text and loads object images
        """
        # Mirror the just-selected object into UIState as the chart/telemetry
        # "target" (see docs/ax/ui/CONTEXT.md). This is the single chokepoint
        # where the displayed object is (re)set -- open, scroll, eyepiece cycle
        # and display-mode cycle all route through here -- so the chart's target
        # cross and the telemetry poller track the last-viewed object.
        self.ui_state.set_target(self.object)

        # Title...
        self.title = self.object.display_name

        # text stuff....

        self.texts = {}
        # Type / Constellation
        object_type = OBJ_TYPES.get(self.object.obj_type, self.object.obj_type)

        # layout the type - constellation line
        discarded, typeconst = self.space_calculator.calculate_spaces(  # noqa: F841
            object_type, self.object.const
        )
        self.texts["type-const"] = self.simpleTextLayout(
            _(typeconst),
            font=self.fonts.bold,
            color=self.colors.get(255),
        )
        # Magnitude / Size
        # try to get object mag to float
        obj_mag = self.object.mag_str

        size = str(self.object.size).strip()
        size = "-" if size == "" else size
        # Only construct mag/size if at least one is present
        magsize = ""
        if size != "-" or obj_mag != "-":
            spaces, magsize = self.space_calculator.calculate_spaces(
                _("Mag:{obj_mag}").format(
                    obj_mag=obj_mag
                ),  # TRANSLATORS: object info magnitude
                _("Sz:{size}").format(size=size),  # TRANSLATORS: object info size
            )
            if spaces == -1:
                spaces, magsize = self.space_calculator.calculate_spaces(
                    _("Mag:{obj_mag}").format(obj_mag=obj_mag), size
                )
            if spaces == -1:
                spaces, magsize = self.space_calculator.calculate_spaces(obj_mag, size)

        self.texts["magsize"] = self.simpleTextLayout(
            magsize, font=self.fonts.bold, color=self.colors.get(255)
        )

        if self.object.names:
            # first deduplicate the aka's
            dedups = name_deduplicate(self.object.names, [self.object.display_name])
            self.texts["aka"] = self.ScrollTextLayout(
                ", ".join(dedups),
                font=self.fonts.base,
                scrollspeed=self._get_scrollspeed_config(),
            )

        # Get the SQM from the shared state
        sqm = self.snapshot.get_sky_brightness()

        # Check if a telescope and eyepiece are set
        if (
            self.config_object.equipment.active_eyepiece is None
            or self.config_object.equipment.active_eyepiece is None
        ):
            self.contrast = ""
        else:
            # Calculate contrast reserve. The object diameters are given in arc seconds.
            magnification = self.config_object.equipment.calc_magnification(
                self.config_object.equipment.active_telescope,
                self.config_object.equipment.active_eyepiece,
            )
            mag = self.object.mag
            magnitude = (
                mag.filter_mag
                if mag is not None and mag.filter_mag != MagnitudeObject.UNKNOWN_MAG
                else None
            )
            if magnitude is None:
                self.contrast = ""
            else:
                try:
                    size = self.object.size
                    if (
                        size
                        and size.extents
                        and not size.is_vertices
                        and not size.is_segments
                    ):
                        # SizeObject.extents are stored in arcseconds.
                        if len(size.extents) >= 2:
                            diameter1 = float(size.extents[0])
                            diameter2 = float(size.extents[1])
                        else:
                            diameter1 = diameter2 = float(size.extents[0])
                    else:
                        diameter1 = diameter2 = None

                    if (
                        diameter1 is None
                        or diameter2 is None
                        or diameter1 <= 0
                        or diameter2 <= 0
                    ):
                        # No usable object size (none, or a size of 0 in the
                        # catalog): pydeepskylog can't compute a
                        # contrast reserve without diameters — it logs an ERROR
                        # and *returns* (doesn't raise), so the except below
                        # can't suppress it. Skip the call and leave the
                        # contrast line blank.
                        self.contrast = ""
                    else:
                        self.contrast = pds.contrast_reserve(
                            sqm=sqm,
                            telescope_diameter=self.config_object.equipment.active_telescope.aperture_mm,
                            magnification=magnification,
                            surf_brightness=None,
                            magnitude=magnitude,
                            object_diameter1=diameter1,
                            object_diameter2=diameter2,
                        )
                except (
                    ValueError,
                    TypeError,
                    pds_exceptions.InvalidParameterError,
                ) as e:
                    # mag_str / size are not always plain numbers: double stars
                    # carry component mags like "7.0/9.5", asterisms a size like
                    # "3°", and some objects have no magnitude. float() then
                    # raises ValueError/TypeError; treat it like the "-"
                    # magnitude case above and skip the contrast calc.
                    print(f"Error calculating contrast reserve: {e}")
                    self.contrast = ""
        if self.contrast is not None and self.contrast != "":
            self.contrast = f"{self.contrast: .1f}"
        else:
            self.contrast = ""

        # Add contrast reserve line to details with interpretation
        if self.contrast:
            contrast_val = float(self.contrast)
            if contrast_val < -0.2:
                contrast_str = "Object is not visible"
            elif -0.2 <= contrast_val < 0.1:
                contrast_str = "Questionable detection"
            elif 0.1 <= contrast_val < 0.35:
                contrast_str = "Difficult to see"
            elif 0.35 <= contrast_val < 0.5:
                contrast_str = "Quite difficult to see"
            elif 0.5 <= contrast_val < 1.0:
                contrast_str = "Easy to see"
            elif contrast_val >= 1.0:
                contrast_str = "Very easy to see"
            else:
                contrast_str = ""
            self.texts["contrast_reserve"] = self.ScrollTextLayout(
                contrast_str,
                font=self.fonts.base,
                color=self.colors.get(255),
                scrollspeed=self._get_scrollspeed_config(),
            )

        # Home description (plus other-catalog and observing list descriptions).
        logs = self.observations_db.get_logs_for_object(self.object)
        sections = [
            (label, text.replace("\t", " "))  # I18N: descriptions not translated
            for label, text in self.object.composed_sections(
                extra_descriptions=self._other_catalog_descriptions()
            )
        ]
        if len(logs) == 0:
            sections.append((None, _("  Not Logged")))
        else:
            sections.append((None, _("  {logs} Logs").format(logs=len(logs))))

        self.descTextLayout.set_sections(sections)
        self.texts["desc"] = self.descTextLayout

        self._load_image()

    def _load_image(self):
        """Loads the image of the object, or the text of the No image screen."""
        self._image_missing = not cat_images.resolve_image_name(self.object, "POSS")
        self._no_image_lines = []
        self._image_absent_from_pack = False
        if self._image_missing:
            entry = catalog_images_status()
            installed = cat_images.catalog_pack_root.get() is not None
            self._no_image_lines = no_image_lines(
                entry, self._SQUARE_, self._RIGHT_ARROW, installed=installed
            )
            self._image_absent_from_pack = installed and not pack_busy(entry)
        self._image_checked = time.monotonic()

        solution = self.snapshot.solution()
        roll = 0
        if solution and solution.has_pointing():
            roll = solution.pointing.aligned.estimate.Roll

        magnification = self.config_object.equipment.calc_magnification()
        flip_image, flop_image = (
            self.config_object.equipment.active_telescope_image_orientation()
        )
        self.object_image = cat_images.get_display_image(
            self.object,
            str(self.config_object.equipment.active_eyepiece),
            self.config_object.equipment.calc_tfov(),
            roll,
            self.display_class,
            burn_in=self.object_display_mode in [DM_POSS, DM_SDSS],
            magnification=magnification,
            show_nsew=self.config_object.get_option("image_nsew", True),
            show_bbox=self.config_object.get_option("image_bbox", True),
            flip_image=flip_image,
            flop_image=flop_image,
            no_image_lines=self._no_image_lines,
        )

    def _refresh_missing_image(self):
        """Once per second, while the image view shows no image: load the
        image when the catalog-images pack has it, and show the download
        progress of the pack. No check when the installed pack has no image
        of the object."""
        if not self._image_missing or self._image_absent_from_pack:
            return
        now = time.monotonic()
        if now - self._image_checked < 1.0:
            return
        self._image_checked = now
        lines = no_image_lines(
            catalog_images_status(),
            self._SQUARE_,
            self._RIGHT_ARROW,
            installed=cat_images.catalog_pack_root.get() is not None,
        )
        if lines != self._no_image_lines or cat_images.resolve_image_name(
            self.object, "POSS"
        ):
            self._load_image()

    def inactive(self):
        # Every way off this screen passes here: LEFT, long LEFT, a jump.
        # Leaving the screen ends a continuous move and a park confirmation,
        # and records the object on the recent list.
        self.arrow_hold_end()
        self._mount_page_state.cancel()
        self.maybe_add_to_recents()
        super().inactive()

    def active(self):
        self.activation_time = time.monotonic()
        self.set_mount_step_from_fov()

    def _check_catalog_initialized(self):
        code = self.object.catalog_code
        if code in ["PUSH", "USER", "OBS"]:
            # In-memory objects with no backing catalog: pushed from a
            # planetarium app such as SkySafari or Stellarium (PUSH),
            # user-created (USER), or observing-list coordinate objects (OBS).
            # They're always "ready"; there's no catalog to initialize.
            return True
        catalog = self.catalogs.get_catalog_by_code(code)
        return catalog and catalog.initialized

    def _render_pointing_instructions(self):
        # Pointing Instructions
        if not self.snapshot.solution().has_pointing():
            self.draw.text(
                self._pointing_msg_anchor_1,
                _("No solve"),  # TRANSLATORS: No solve yet... (Part 1/2)
                font=self.fonts.large.font,
                fill=self.colors.get(255),
            )
            self.draw.text(
                self._pointing_msg_anchor_2,
                _("yet{elipsis}").format(
                    elipsis="." * int(self._elipsis_count / 10)
                ),  # TRANSLATORS: No solve yet... (Part 2/2)
                font=self.fonts.large.font,
                fill=self.colors.get(255),
            )
            self._elipsis_count += 1
            if self._elipsis_count > 39:
                self._elipsis_count = 0
            return

        if not self.snapshot.altaz_ready():
            self.draw.text(
                self._pointing_msg_anchor_1,
                _("Searching"),  # TRANSLATORS: Searching for GPS (Part 1/2)
                font=self.fonts.large.font,
                fill=self.colors.get(255),
            )
            self.draw.text(
                self._pointing_msg_anchor_2,
                _("for GPS{elipsis}").format(
                    elipsis="." * int(self._elipsis_count / 10)
                ),  # TRANSLATORS: Searching for GPS (Part 2/2)
                font=self.fonts.large.font,
                fill=self.colors.get(255),
            )
            self._elipsis_count += 1
            if self._elipsis_count > 39:
                self._elipsis_count = 0
            return

        if not self._check_catalog_initialized():
            self.draw.text(
                self._pointing_msg_anchor_1,
                _("Calculating"),
                font=self.fonts.large.font,
                fill=self.colors.get(255),
            )
            self.draw.text(
                self._pointing_msg_anchor_2,
                _("positions") + "." * int(self._elipsis_count / 10),
                font=self.fonts.large.font,
                fill=self.colors.get(255),
            )
            self._elipsis_count += 1
            if self._elipsis_count > 39:
                self._elipsis_count = 0
            return

        indicator_color = 255 if self._unmoved else 128
        point_az, point_alt = calc_utils.aim_degrees(
            self.snapshot,
            self.mount_type,
            self.screen_direction,
            self.object,
        )

        # Check if aim_degrees returned valid values
        if point_az is None or point_alt is None:
            # No valid pointing data available
            self.draw.text(
                self._pointing_msg_anchor_1,
                _("Calculating"),
                font=self.fonts.large.font,
                fill=self.colors.get(255),
            )
            self.draw.text(
                self._pointing_msg_anchor_2,
                _("position") + "." * int(self._elipsis_count / 10),
                font=self.fonts.large.font,
                fill=self.colors.get(255),
            )
            self._elipsis_count += 1
            if self._elipsis_count > 39:
                self._elipsis_count = 0
            return

        draw_pointing_instructions(
            self, point_az, point_alt, indicator_color, self.mount_type
        )

    def update(self, force=True):
        # Clear Screen
        self.clear_screen()

        # paste image
        if self.object_display_mode in [DM_POSS, DM_SDSS]:
            self._refresh_missing_image()
            self.screen.paste(self.object_image)

        if self.object_display_mode == DM_DESC or self.object_display_mode == DM_LOCATE:
            # catalog and entry field i.e. NGC-311
            self.refresh_designator()
            desc_available_lines = 4
            # Header lines sit just below the title bar; type/const stacks one
            # large-font line below the designator (derived so they track res).
            desig_y = self.display_class.titlebar_height + 3
            typeconst_y = desig_y + self.fonts.large.height
            desig = self.texts["designator"]
            desig.draw((0, desig_y))

            # Object TYPE and Constellation i.e. 'Galaxy    PER'
            typeconst = self.texts.get("type-const")
            if typeconst:
                typeconst.draw((0, typeconst_y))

        if self.object_display_mode == DM_LOCATE:
            self._render_pointing_instructions()

        elif self.object_display_mode == DM_DESC:
            # Object Magnitude and size i.e. 'Mag:4.0   Sz:7"'
            magsize = self.texts.get("magsize")
            # Start just below the type/const header (derived; 52 on the 128
            # panel, lower on taller panels so it doesn't crowd the header).
            posy = typeconst_y + self.fonts.bold.height + 3
            if magsize and magsize.text.strip():
                if self.object:
                    # check for visibility and adjust mag/size text color
                    obj_altitude = calc_utils.calc_object_altitude(
                        self.snapshot, self.object
                    )

                    if obj_altitude:
                        if obj_altitude < 10:
                            # Not really visible
                            magsize.set_color = self.colors.get(128)
                magsize.draw((0, posy))
                posy += 17
            else:
                posy += 3
                desc_available_lines += 1  # extra lines for description

            # Common names for this object, i.e. M13 -> Hercules cluster
            aka = self.texts.get("aka")
            if aka and aka.text.strip():
                aka.draw((0, posy))
                posy += 11
            else:
                desc_available_lines += 1  # extra lines for description

            # Remaining lines with object description
            desc = self.texts.get("desc")
            if desc:
                desc.set_available_lines(desc_available_lines)
                desc.draw((0, posy))

        elif self.object_display_mode == DM_MOUNT:
            if self.mount_control:
                self._render_mount_keys()
            else:
                # Mount control was turned off while the page was open.
                self.object_display_mode = DM_LOCATE
                self.marking_menu = self._object_marking_menu
                self._mount_page_state.cancel()

        elif self.object_display_mode == DM_CONTRAST:
            # Display contrast reserve explanation page
            y_pos = 20

            # Title
            self.draw.text(
                (0, y_pos),
                _("Contrast Reserve"),
                font=self.fonts.base.font,
                fill=self.colors.get(255),
            )
            y_pos += 14

            # Display the contrast value
            contrast = self.texts.get("contrast_reserve")

            if self.contrast:
                contrast_display = f"CR: {self.contrast}"
                self.draw.text(
                    (0, y_pos),
                    contrast_display,
                    font=self.fonts.bold.font,
                    fill=self.colors.get(255),
                )
                y_pos += 17

                # Display the interpretation
                if contrast and contrast.text.strip():
                    contrast.draw((0, y_pos))
                    y_pos += 17
            else:
                self.draw.text(
                    (0, y_pos),
                    _("No contrast data"),
                    font=self.fonts.base.font,
                    fill=self.colors.get(128),
                )
                y_pos += 14

            # Add explanation about what CR means
            explanation_lines = [
                _(
                    "CR measures object"
                ),  # TRANSLATORS: Contrast reserve explanation line 1
                _(
                    "visibility based on"
                ),  # TRANSLATORS: Contrast reserve explanation line 2
                _(
                    "sky brightness,"
                ),  # TRANSLATORS: Contrast reserve explanation line 3
                _(
                    "telescope, and EP."
                ),  # TRANSLATORS: Contrast reserve explanation (EP = entrance pupil) line 4
            ]

            for line in explanation_lines:
                self.draw.text(
                    (0, y_pos),
                    line,
                    font=self.fonts.base.font,
                    fill=self.colors.get(200),
                )
                y_pos += 11

        return self.screen_update()

    def cycle_display_mode(self):
        """
        Cycle through available display modes
        for a module.  Invoked when the square
        key is pressed
        """
        # On the mount page the square key confirms a park, an unpark or a
        # GOTO.
        confirm = self._mount_page_state.confirming()
        self._mount_page_state.cancel()
        if self.object_display_mode == DM_MOUNT and confirm == "goto":
            self._goto_object()
            self.update()
            return
        if self.object_display_mode == DM_MOUNT and confirm is not None:
            self._mount_command({"type": confirm})
            self._mount_page_state.press(PARK_KEY)
            self.update()
            return
        # Leaving the mount page ends a continuous move.
        self.arrow_hold_end()
        # Cycle: LOCATE -> POSS -> DESC -> CONTRAST -> (MOUNT) -> LOCATE
        if self.object_display_mode == DM_LOCATE:
            self.object_display_mode = DM_POSS
        elif self.object_display_mode == DM_POSS:
            self.object_display_mode = DM_DESC
        elif self.object_display_mode == DM_DESC:
            self.object_display_mode = DM_CONTRAST
        elif self.object_display_mode == DM_CONTRAST and self.mount_control:
            self._open_mount_page()
            return
        else:  # DM_CONTRAST, DM_MOUNT or any other mode
            self.object_display_mode = DM_LOCATE
        self.marking_menu = self._object_marking_menu
        self.update_object_info()
        self.update()

    def _open_mount_page(self) -> None:
        self.object_display_mode = DM_MOUNT
        self._mount_page_state.open()
        self.marking_menu = self._mount_marking_menu
        self.update_object_info()
        self.update()

    def maybe_add_to_recents(self):
        if self.activation_time < time.monotonic() - self.__ACTIVATION_TIMEOUT:
            self.ui_state.add_recent(self.object)
            self.active()  # reset activation time

    def scroll_object(self, direction: int) -> None:
        current_index = _listing_index(self.object_list, self.object, self.object_index)
        if current_index is None:
            # Not in the list it was opened with: nothing to step from.
            return
        hint_shows = self.end_hint_direction(current_index) != 0
        new_index = self.step_index(current_index, direction, len(self.object_list))
        if at_end := self.end_hint_direction(new_index):
            self.message("\n".join(self.end_hint_lines(at_end)), END_HINT_S)
            return
        if hint_shows:
            # The hint must not cover the new object.
            self.clear_message()

        self.object_index = new_index
        self.object = self.object_list[new_index]
        self.update_object_info()
        self.update()

    def mm_cancel(self, _marking_menu, _menu_item) -> bool:
        """
        Do nothing....
        """
        return True

    def mm_align(self, _marking_menu, _menu_item) -> bool:
        """
        Called from marking menu to align on curent object
        """
        self.message(_("Aligning..."), 0.1)
        if align_on_radec(
            self.object.ra,
            self.object.dec,
            self.command_queues,
            self.config_object,
            self.shared_state,
        ):
            self.message(_("Aligned!"), 1)
        else:
            self.message(_("Too Far"), 2)

        return True

    def _on_connection_screen(self) -> bool:
        """The mount page without a connected mount: a menu with Connect
        and Settings. UP and DOWN move the selection, RIGHT selects."""
        return (
            self.object_display_mode == DM_MOUNT
            and self.mount_control
            and not is_connected(self.snapshot.mount_status())
        )

    def _scroll_connect_menu(self, direction: int) -> None:
        self._mount_page_state.cancel()
        self._mount_page_state.scroll_connect_menu(direction)

    def _select_connect_item(self) -> None:
        """RIGHT on the connection screen: Connect starts the connect,
        Settings opens the mount settings."""
        self._mount_page_state.cancel()
        if self._mount_page_state.connect_item == CONNECT_ITEM:
            if not ask_mount_type(self):
                self._mount_command({"type": "init"})
        else:
            self.jump_to_label("mount_settings")

    def _arrows_move_mount(self) -> bool:
        """On the mount page with a connected mount, the arrows (and the rev 4
        joystick) move the mount. Leave the page with the square key."""
        return (
            self.object_display_mode == DM_MOUNT
            and self.mount_control
            and is_connected(self.snapshot.mount_status())
        )

    @property
    def holds_arrows(self) -> bool:
        """The menu manager leaves long LEFT/RIGHT to this screen: on the
        mount page a held arrow moves the mount."""
        return self._arrows_move_mount()

    def _confirming_goto(self) -> bool:
        """True during the GOTO confirmation after Next or Prev."""
        return (
            self.object_display_mode == DM_MOUNT
            and self._mount_page_state.confirming() == "goto"
        )

    def arrow_hold(self, direction: str) -> None:
        """A held arrow moves the mount until the release. During a park
        confirmation it only cancels the confirmation. During a GOTO
        confirmation it makes one step in the list (up and down) or
        nothing (left and right). In a confirmation the repeats and the
        release of the arrow do nothing (step_held)."""
        if not self._arrows_move_mount():
            return
        if self._confirming_goto():
            self._mount_page_state.step_held = True
            if direction in ("up", "down"):
                self._step_list(1 if direction == "down" else -1)
            return
        if self._mount_page_state.confirming() is not None:
            self._mount_page_state.cancel()
            self._mount_page_state.step_held = True
            return
        key = {"up": 8, "down": 2, "left": 4, "right": 6}[direction]
        north, east = self._sky_directions()[key]
        self._mount_command({"type": "motion_start", "north": north, "east": east})
        self._mount_page_state.held_key = key

    def arrow_hold_end(self) -> None:
        """A held arrow or a held long press ended."""
        state = self._mount_page_state
        state.release()
        state.step_held = False
        if state.held_key is None:
            return
        self._mount_command({"type": "motion_stop"})
        state.held_key = None

    def _holding(self) -> bool:
        # The scanner repeats UP/DOWN and sends a release key during a hold;
        # those are not steps.
        state = self._mount_page_state
        return state.held_key is not None or state.step_held

    def _arrow_in_confirmation(self, direction: int) -> bool:
        """During a GOTO confirmation: up and down (direction -1 and 1)
        step through the list, left and right (0) do nothing. Return True
        when the arrow was used here."""
        if not self._confirming_goto():
            return False
        if direction:
            self._step_list(direction)
        return True

    def key_down(self):
        if self._holding():
            return
        if self._on_connection_screen():
            self._scroll_connect_menu(1)
            return
        if self._arrow_in_confirmation(1):
            return
        if self._arrows_move_mount():
            self.key_number(2)
            return
        self.maybe_add_to_recents()
        self.scroll_object(1)

    def key_up(self):
        if self._holding():
            return
        if self._on_connection_screen():
            self._scroll_connect_menu(-1)
            return
        if self._arrow_in_confirmation(-1):
            return
        if self._arrows_move_mount():
            self.key_number(8)
            return
        self.maybe_add_to_recents()
        self.scroll_object(-1)

    def key_left(self):
        if self._holding():
            return False
        if self._arrow_in_confirmation(0):
            return False
        if self._arrows_move_mount():
            self.key_number(4)
            return False
        return True

    def key_right(self):
        """
        When right is pressed, move to
        logging screen. On the connection screen it selects the item.
        """
        if self._holding():
            return
        if self._on_connection_screen():
            self._select_connect_item()
            return
        if self._arrow_in_confirmation(0):
            return
        if self._arrows_move_mount():
            self.key_number(6)
            return
        if not self.snapshot.solution().has_pointing():
            return
        # An object worth a log entry is worth a place on the recent list.
        self.ui_state.add_recent(self.object)
        object_item_definition = {
            "name": _("LOG"),
            "class": UILog,
            "object": self.object,
        }
        self.add_to_stack(object_item_definition)

    def change_fov(self, direction):
        self.config_object.equipment.cycle_eyepieces(direction)
        self.set_mount_step_from_fov()
        self.update_object_info()
        self.update()

    @property
    def mount_control(self) -> bool:
        """Mount control setting, read at each use: it can change while the
        screen is open."""
        return bool(self.config_object.get_option("mount_control", False))

    def help_name(self) -> str:
        """The help of the mount page on the mount page."""
        if self.object_display_mode == DM_MOUNT:
            return "mount"
        return super().help_name()

    @property
    def shows_mount_status(self) -> bool:
        """True on the mount page: it shows the mount progress itself, so
        the main loop does not cover it with progress messages."""
        return self.object_display_mode == DM_MOUNT

    def _mount_setup(self) -> MountSetup:
        cfg = self.config_object
        return MountSetup(
            model=cfg.get_option("mount_control_model", ""),
            connection=cfg.get_option("mount_control_connection", "usb"),
            port=cfg.get_option("mount_control_port", AUTO_PORT),
            baud=cfg.get_option("mount_control_baud", 9600),
            address=cfg.get_option("mount_control_address", ""),
        )

    def _render_mount_keys(self):
        """The keypad map with a connected mount, else the connection
        screen."""
        status = self.snapshot.mount_status()
        if is_connected(status):
            letters = {
                key: compass_letter(*move)
                for key, move in self._sky_directions().items()
            }
            draw_mount_page(
                self.draw,
                self.display_class,
                self.fonts,
                self.colors,
                status,
                self._mount_page_state,
                letters=letters,
            )
        else:
            draw_connect_page(
                self.draw,
                self.display_class,
                self.fonts,
                self.colors,
                status,
                self._mount_setup(),
                self._mount_page_state,
            )

    def _key_feedback(self, number: int, text: str) -> None:
        """Flash the key on the mount page; elsewhere show a short message."""
        if self.object_display_mode == DM_MOUNT:
            self._mount_page_state.press(number)
        elif text:
            self.message(text, 0.5)

    def _mount_command(self, command: dict) -> None:
        mount_queue = self.command_queues.get("mountcontrol")
        if self.mount_control and mount_queue is not None:
            mount_queue.put(command)

    def set_mount_step_from_fov(self):
        """Set the manual move step from the true field of view."""
        command = step_command(self.config_object.equipment.calc_tfov())
        if command is not None:
            self._mount_command(command)

    def key_number(self, number):
        """Mount control keys, in every display mode."""
        if not self.mount_control:
            # The goto and park keys say why they do nothing.
            if number in (GOTO_KEY, PARK_KEY):
                self.message(_("Mount control off"), 1)
            return
        # During a confirmation any key cancels it, and does nothing else.
        # STOP still stops. During a GOTO confirmation key 1 steps on in
        # the list.
        confirm = self._mount_page_state.confirming()
        if confirm is not None:
            self._mount_page_state.cancel()
            if number != 0 and not (confirm == "goto" and number == NEXT_KEY):
                return
        # STOP works on every screen, also while the status is not
        # "connected": a goto can still run then.
        if number == 0:
            self._mount_command({"type": "stop_movement"})
            self._key_feedback(number, _("Stop mount"))
            return
        if self._on_connection_screen():
            # The connection screen is a menu: the arrows select its items.
            # The number keys other than STOP do nothing.
            return
        if number == NEXT_KEY:
            # A connected mount: the next object, and a GOTO to it after a
            # confirmation. Else connect. The Reconnect item of the mount
            # settings connects again.
            if is_connected(self.snapshot.mount_status()):
                self._mount_page_state.press(number)
                self._step_list(1)
            elif not ask_mount_type(self):
                self._mount_command({"type": "init"})
                self._key_feedback(number, _("Init mount"))
        elif number == GOTO_KEY:
            self._goto_object()
        elif number == PARK_KEY:
            self._ask_park()
        elif number == 3:
            self._mount_command({"type": "reduce_step_size"})
            self._key_feedback(number, "")
        elif number == 9:
            self._mount_command({"type": "increase_step_size"})
            self._key_feedback(number, "")
        elif number in ARROW_KEYS:
            north, east = self._sky_directions()[number]
            self._mount_command(
                {
                    "type": "manual_movement",
                    "offset": (north, east),
                    "label": compass_letter(north, east),
                }
            )
            self._key_feedback(number, "")

    def key_long_number(self, number: int, held: bool = False) -> None:
        """A long press of key 1 with a connected mount: the previous
        object, and a GOTO to it after a confirmation. A long press of key
        7: tracking on or off (_toggle_tracking). ``held``: the key is still
        down, and its cell shows the word of the long press bright until
        the release. A long press never runs the short press of the key."""
        if number not in (NEXT_KEY, PARK_KEY):
            return
        if not self.mount_control:
            # The tracking key says why it does nothing, as key_number does.
            if number == PARK_KEY:
                self.message(_("Mount control off"), 1)
            return
        confirm = self._mount_page_state.confirming()
        if confirm is not None and not (confirm == "goto" and number == NEXT_KEY):
            # A confirmation ends, and the long press does nothing else.
            # During a GOTO confirmation a long press of 1 steps back.
            self._mount_page_state.cancel()
            return
        if number == PARK_KEY:
            self._toggle_tracking(held)
            return
        if not is_connected(self.snapshot.mount_status()):
            return
        self._mount_page_state.long_press(number, held)
        self._step_list(-1)

    def _toggle_tracking(self, held: bool) -> None:
        """Turn the tracking setting on or off at once, with no
        confirmation, as the Tracking item of the mount settings does: the
        config changes and the mount process applies it. A parked mount
        gets the setting at the unpark. Without a connected mount nothing
        changes, as for a short press of key 7."""
        status = self.snapshot.mount_status()
        if not is_connected(status):
            self._key_feedback(PARK_KEY, _("Mount not connected"))
            return
        option = OPTIONS["tracking"]
        on = not self.config_object.get_option(option, MountSettings.tracking)
        self.config_object.set_option(option, on)
        # The mount process applies the new setting at once.
        self._mount_command({"type": "reload_config"})
        if self.object_display_mode == DM_MOUNT:
            self._mount_page_state.long_press(PARK_KEY, held)
        text = _("Tracking on") if on else _("Tracking off")
        if status.parked:
            text += "\n" + _("After unpark")
        self.message(text, 1.5)

    def _step_list(self, direction: int) -> None:
        """Show the next (1) or the previous (-1) object of the list, and
        ask for the square key that starts the GOTO to it. At an end of the
        list: a message, and no confirmation."""
        state = self._mount_page_state
        index = _listing_index(self.object_list, self.object, self.object_index)
        if index is None or not 0 <= index + direction < len(self.object_list):
            state.cancel()
            self.message(_("End of list") if direction > 0 else _("Start of list"), 1)
            return
        self.maybe_add_to_recents()
        if self.object_display_mode != DM_MOUNT:
            self._open_mount_page()
        self.scroll_object(direction)
        # A moving object gets a follow: the popup says so, and shows no
        # altitude, because the object moves.
        follow = follow_command(self.object, self.snapshot.datetime()) is not None
        state.ask(
            "goto",
            name=self.object.display_name,
            back=direction < 0,
            altitude=None if follow else self._object_altitude(),
            follow=follow,
        )
        self.update()

    def _object_altitude(self) -> Optional[float]:
        """The altitude of the object on the screen (degrees), or None while
        the location or the time is not known."""
        if not self.snapshot.altaz_ready():
            return None
        location = self.snapshot.location()
        altaz = calc_utils.FastAltAz(
            location.lat, location.lon, self.snapshot.datetime()
        )
        altitude, _az = altaz.radec_to_altaz(
            self.object.ra, self.object.dec, alt_only=True
        )
        return altitude

    def _goto_object(self) -> None:
        """GOTO the object on the screen, or follow it when it moves (a
        comet), and watch the slew and correct it on the mount page."""
        follow = follow_command(self.object, self.snapshot.datetime())
        if follow is not None:
            # The mount process computes the position of a moving target
            # itself, ten times a second.
            self._mount_command(follow)
            self._key_feedback(GOTO_KEY, _("Follow"))
        else:
            # Catalog coordinates are J2000; the mount process converts them.
            self._mount_command(
                {
                    "type": "goto_target",
                    "ra": self.object.ra,
                    "dec": self.object.dec,
                    "epoch": "J2000",
                    "track_rate": track_rates.rate_for_object(
                        self.config_object.get_option(
                            track_rates.OPTION, track_rates.AUTO
                        ),
                        self.object,
                    ),
                }
            )
            self._key_feedback(GOTO_KEY, _("Goto"))
        if self.object_display_mode != DM_MOUNT:
            self._open_mount_page()

    def _ask_park(self) -> None:
        """Key 7: open the mount page and ask for the square key, which then
        parks the mount, or unparks a parked mount."""
        status = self.snapshot.mount_status()
        if not is_connected(status):
            self._key_feedback(PARK_KEY, _("Mount not connected"))
            return
        if self.object_display_mode != DM_MOUNT:
            self._open_mount_page()
        self._mount_page_state.ask("unpark" if status.parked else "park")
        self.update()

    def _sky_directions(self) -> dict[int, tuple[float, float]]:
        """The sky move of each direction key, from the arrow setting, the
        solve roll and the telescope's mirrors."""
        solution = self.snapshot.solution()
        roll = None
        if solution and solution.has_pointing():
            roll = solution.pointing.aligned.estimate.Roll
        flip, flop = self.config_object.equipment.active_telescope_image_orientation()
        mode = self.config_object.get_option("mount_control_arrows", "eyepiece")
        return sky_directions(mode, roll, flip, flop)

    def mm_sync(self, _marking_menu, _menu_item) -> bool:
        """Sync the mount to the last plate solve (the mount process refuses
        it on a parked mount)."""
        if not is_connected(self.snapshot.mount_status()):
            self.message(_("Mount not connected"), 1)
            return True
        # Without coordinates the mount process syncs to the last solve.
        self._mount_command({"type": "sync"})
        self.message(_("Sync mount"), 0.5)
        return True

    def key_plus(self):
        # Any key cancels a confirmation.
        self._mount_page_state.cancel()
        if self.object_display_mode == DM_DESC:
            self.descTextLayout.next()
            typeconst = self.texts.get("type-const")
            if typeconst and isinstance(typeconst, TextLayouter):
                typeconst.next()
        else:
            self.change_fov(1)

    def key_minus(self):
        # Any key cancels a confirmation.
        self._mount_page_state.cancel()
        if self.object_display_mode == DM_DESC:
            self.descTextLayout.previous()
            typeconst = self.texts.get("type-const")
            if typeconst and isinstance(typeconst, TextLayouter):
                typeconst.previous()
        else:
            self.change_fov(-1)

    def serialize_ui_state(self) -> dict:
        """
        Serialize the current state of the object details for inter-process communication
        """
        try:
            # Get display mode name
            display_modes = {
                DM_DESC: "description",
                DM_LOCATE: "locate",
                DM_POSS: "poss_image",
                DM_SDSS: "sdss_image",
                DM_CONTRAST: "contrast",
                DM_MOUNT: "mount",
            }

            # Serialize the object information safely
            object_info = {}
            if self.object:
                object_info = {
                    "display_name": getattr(
                        self.object, "display_name", str(self.object)
                    ),
                    "object_type": getattr(self.object, "obj_type", "Unknown"),
                    "catalog": getattr(self.object, "catalog", "Unknown"),
                    "sequence": getattr(self.object, "sequence", ""),
                    "ra": getattr(self.object, "ra", None),
                    "dec": getattr(self.object, "dec", None),
                    "magnitude": str(getattr(self.object, "magnitude", "Unknown")),
                    "size": str(getattr(self.object, "size", "Unknown")),
                    "const": getattr(self.object, "const", "Unknown"),
                }

            # Get observation count safely
            observation_count = 0
            try:
                if hasattr(self, "observations_db") and self.object:
                    observation_count = (
                        self.observations_db.get_observation_count(
                            self.object.catalog, self.object.sequence
                        )
                        if hasattr(self.object, "catalog")
                        and hasattr(self.object, "sequence")
                        else 0
                    )
            except Exception:
                observation_count = 0

            # Get pointing instructions based on mount type
            pointing_info = {}
            try:
                if self.object:
                    point_val1, point_val2 = calc_utils.aim_degrees(
                        self.snapshot,
                        self.mount_type,
                        self.screen_direction,
                        self.object,
                    )

                    if point_val1 is not None and point_val2 is not None:
                        if self.mount_type == "Alt/Az":
                            pointing_info = {
                                "point_az": round(point_val1, 2),
                                "point_alt": round(point_val2, 2),
                                "mount_type": "Alt/Az",
                            }
                        else:  # EQ Mount
                            pointing_info = {
                                "point_ra": round(point_val1, 2),
                                "point_dec": round(point_val2, 2),
                                "mount_type": "EQ",
                            }
            except Exception:
                pointing_info = {"error": "Could not calculate pointing instructions"}

            return {
                "object": object_info,
                "display_mode": display_modes.get(self.object_display_mode, "unknown"),
                # `is not None`, not truthiness: a Nearby-sorted list arrives as
                # the NumPy object array get_closest_objects returns, and
                # bool() on a multi-element array raises. The raise was caught
                # below, so every object opened from a Nearby list serialised
                # as an error instead of state.
                "object_list_length": len(self.object_list)
                if self.object_list is not None
                else 0,
                "observation_count": observation_count,
                "has_image": self.object_image is not None,
                "screen_direction": self.screen_direction,
                "mount_type": self.mount_type,
                "pointing": pointing_info,
            }
        except Exception as e:
            return {"error": f"Failed to serialize object details state: {str(e)}"}
