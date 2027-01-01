#!/usr/bin/python
# -*- coding:utf-8 -*-
# mypy: ignore-errors
"""
This module contains all the UI code for the object details screen

"""

from PiFinder.i18n import N_
from PiFinder.object_images import get_display_image, has_display_image
from PiFinder.object_images.image_base import ImageType
from PiFinder.object_images.image_utils import (
    create_no_image_placeholder,
    extent_perimeter_polylines,
    eyepiece_image_rotation,
    project_radec_to_chart,
)
from PiFinder.object_images.star_catalog import CatalogState
from PiFinder.object_sequence import ObjectSequence, listing_keys
from PiFinder.composite_object import MagnitudeObject
from PiFinder.ui.marking_menus import MarkingMenuOption, MarkingMenu, help_option
from PiFinder.catalog_names import designation_prefix
from PiFinder.obj_types import OBJ_TYPES
from PiFinder.ui.align import align_on_radec
from PiFinder.ui.base import CurrentSnapshot
from PiFinder.ui.data_packs import catalog_images_status, no_image_lines
from PiFinder.ui.list_wrap import END_HINT_S, ListWrap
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
from PiFinder import satellite_catalog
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
from PIL import Image
import logging
import numpy as np
import time
from typing import Optional

from PiFinder.lazy_import import lazy_module

pds = lazy_module("pydeepskylog")
pds_exceptions = lazy_module("pydeepskylog.exceptions")

logger = logging.getLogger("PiFinder.UIObjectDetails")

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
DM_IMAGE = 2  # Display mode for images (POSS or Gaia chart)
DM_POSS = 2  # Display mode for POSS (alias of DM_IMAGE)
DM_SDSS = 3  # Display mode for SDSS
DM_CONTRAST = 4  # Display mode for Contrast Reserve explanation
DM_MOUNT = 5  # Display mode for the mount control keys
# Seconds between position updates of a satellite on the screen.
SATELLITE_UPDATE_SECONDS = 0.2


class EyepieceInput:
    """
    Handles custom eyepiece focal length input (1-99mm)
    """

    def __init__(self):
        self.focal_length_mm = 0
        self.digits = []
        self.last_input_time = 0

    def append_digit(self, digit: int) -> bool:
        """
        Append a digit to the input.
        Returns True if input is complete (2 digits or auto-timeout)
        """
        import time

        self.digits.append(digit)
        self.last_input_time = time.monotonic()

        # Update focal length
        if len(self.digits) == 1:
            self.focal_length_mm = digit
        else:
            self.focal_length_mm = self.digits[0] * 10 + self.digits[1]

        # Auto-complete after 2 digits
        return len(self.digits) >= 2

    def is_complete(self) -> bool:
        """Check if input has timed out (1.5 seconds)"""
        import time

        if len(self.digits) == 0:
            return False
        if len(self.digits) >= 2:
            return True
        return time.monotonic() - self.last_input_time > 1.5

    def reset(self):
        """Clear the input"""
        self.digits = []
        self.focal_length_mm = 0
        self.last_input_time = 0

    def has_input(self) -> bool:
        """Check if any digits have been entered"""
        return len(self.digits) > 0

    def __str__(self):
        """Return display string for popup"""
        if len(self.digits) == 0:
            return "__"
        elif len(self.digits) == 1:
            return f"{self.digits[0]}_"
        else:
            return f"{self.digits[0]}{self.digits[1]}"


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
        self._satellite_update_time = 0.0
        self.screen_direction = self.config_object.get_option("screen_direction")
        self._chart_gen = None  # Cached chart generator instance
        self.object = self.item_definition["object"]
        self.object_list = self.item_definition["object_list"]
        # The cursor's slot in object_list. A caller that knows it passes
        # "object_index"; see _listing_index for why it is kept.
        self.object_index = _listing_index(
            self.object_list, self.object, self.item_definition.get("object_index")
        )
        self.object_display_mode = DM_LOCATE
        self.object_image = None
        self._chart_generator = None  # Active generator for progressive chart updates
        self._is_showing_loading_chart = (
            False  # Track if showing "Loading..." for Gaia chart
        )
        self._force_gaia_chart = (
            False  # Toggle: force Gaia chart even if POSS image exists
        )
        # Geometry (center, fov, rotation, flip/flop) the current Gaia chart was
        # rendered with; used to align the per-frame extent-mark overlay.
        self._chart_geom = None
        self.eyepiece_input = EyepieceInput()  # Custom eyepiece input handler
        self.eyepiece_input_display = False  # Show eyepiece input popup
        self._mount_page_state = MountPageState()
        # The object has no image and no chart: the image view shows text in
        # their place.
        self._image_missing = False
        self._no_image_lines: list = []
        self._image_checked = 0.0

        # Default Marking Menu
        self._default_marking_menu = self._default_menu(MarkingMenuOption())
        # On a POSS image of an object that also has a Gaia chart: CHART
        # shows the chart.
        self._poss_marking_menu = self._default_menu(
            # TRANSLATORS: Quick Menu label, at most 8 characters (a Chinese character counts as two)
            MarkingMenuOption(label=_("CHART"), callback=self.mm_toggle_chart)
        )
        # The user selected the chart and no chart shows (it loads, or the
        # Gaia data is not there): IMAGE shows the image again.
        self._no_chart_marking_menu = self._default_menu(
            # TRANSLATORS: Quick Menu label, at most 8 characters (a Chinese character counts as two)
            MarkingMenuOption(label=_("IMAGE"), callback=self.mm_toggle_chart)
        )
        # On the mount page: a sync, the mount status, the mount settings
        # and the help of the mount page. The labels are short, as they sit
        # on the ring of the marking menu.
        self._mount_marking_menu = MarkingMenu(
            # TRANSLATORS: Quick Menu label, at most 8 characters (a Chinese character counts as two)
            up=MarkingMenuOption(label=_("SYNC"), callback=self.mm_sync),
            left=help_option(),
            # TRANSLATORS: Quick Menu label, at most 8 characters (a Chinese character counts as two)
            right=MarkingMenuOption(label=_("SETUP"), menu_jump="mount_settings"),
            # TRANSLATORS: Quick Menu label, at most 8 characters (a Chinese character counts as two)
            down=MarkingMenuOption(label=_("STATUS"), menu_jump="mount_status"),
        )

        # Gaia Chart Marking Menu - Settings access
        self._gaia_chart_marking_menu = self._chart_menu(
            # TRANSLATORS: Quick Menu label, at most 8 characters (a Chinese character counts as two)
            MarkingMenuOption(label=_("LM"), menu_jump="obj_chart_lm")
        )
        # The chart that the user selected in place of the POSS image: IMAGE
        # shows the image again. The LM setting is in SETTINGS.
        self._selected_chart_marking_menu = self._chart_menu(
            # TRANSLATORS: Quick Menu label, at most 8 characters (a Chinese character counts as two)
            MarkingMenuOption(label=_("IMAGE"), callback=self.mm_toggle_chart)
        )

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

    def _default_menu(self, left: MarkingMenuOption) -> MarkingMenu:
        """The marking menu of the views that show no chart, with its left
        option."""
        return MarkingMenu(
            left=left,
            # TRANSLATORS: Quick Menu label, at most 8 characters (a Chinese character counts as two)
            right=MarkingMenuOption(label=_("Packs"), menu_jump="data_packs"),
            down=MarkingMenuOption(
                # TRANSLATORS: Quick Menu label, at most 8 characters (a Chinese character counts as two)
                label=_("ALIGN"),
                callback=MarkingMenu(
                    up=MarkingMenuOption(),
                    # TRANSLATORS: Quick Menu label, at most 8 characters (a Chinese character counts as two)
                    left=MarkingMenuOption(label=_("CANCEL"), callback=self.mm_cancel),
                    down=MarkingMenuOption(),
                    # TRANSLATORS: Quick Menu label, at most 8 characters (a Chinese character counts as two)
                    right=MarkingMenuOption(label=_("ALIGN"), callback=self.mm_align),
                ),
            ),
        )

    def _chart_menu(self, left: MarkingMenuOption) -> MarkingMenu:
        """The marking menu of the Gaia chart, with its left option."""
        return MarkingMenu(
            # TRANSLATORS: Quick Menu label, at most 8 characters (a Chinese character counts as two)
            up=MarkingMenuOption(label=_("SETTINGS"), menu_jump="obj_chart_settings"),
            # TRANSLATORS: Quick Menu label, at most 8 characters (a Chinese character counts as two)
            right=MarkingMenuOption(label=_("ANIM"), menu_jump="obj_chart_crosshair"),
            # TRANSLATORS: Quick Menu label, at most 8 characters (a Chinese character counts as two)
            down=MarkingMenuOption(label=_("MARK"), menu_jump="obj_chart_mark"),
            left=left,
        )

    @property
    def marking_menu(self):
        """
        Return appropriate marking menu based on current view mode. On the
        image view the left option changes between the POSS image and the
        Gaia chart, for an object that has the two.
        """
        if self.object_display_mode == DM_MOUNT:
            return self._mount_marking_menu
        if self.object_display_mode != DM_IMAGE:
            return self._default_marking_menu
        if self._is_gaia_chart:
            if self._force_gaia_chart:
                return self._selected_chart_marking_menu
            return self._gaia_chart_marking_menu
        if self._force_gaia_chart:
            return self._no_chart_marking_menu
        if not self._image_missing and has_display_image(self.object, True):
            return self._poss_marking_menu
        return self._default_marking_menu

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
        # Clear this before generator consumption to prevent recursive update()
        # calls while a chart image is being loaded.
        self._is_showing_loading_chart = False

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

        solution = self.snapshot.solution()
        roll = 0
        if solution and solution.has_pointing():
            roll = solution.pointing.aligned.estimate.Roll

        # Calculate magnification and TFOV using current active eyepiece (custom or configured)
        magnification = self.config_object.equipment.calc_magnification()
        tfov = self.config_object.equipment.calc_tfov()
        eyepiece_text = str(self.config_object.equipment.active_eyepiece)
        flip_image, flop_image = (
            self.config_object.equipment.active_telescope_image_orientation()
        )

        # Capture the exact geometry the Gaia chart is rendered with, so the
        # per-frame extent overlay projects onto the same pixels as the baked
        # stars (which don't re-rotate as the live solution drifts). Mirrors
        # GaiaChartGenerator uses the fixed parity-preserving 180° baseline.
        image_rotate = eyepiece_image_rotation(roll)
        self._chart_geom = {
            "center_ra": self.object.ra,
            "center_dec": self.object.dec,
            "fov": tfov,
            "image_rotate": image_rotate,
            "flip": flip_image,
            "flop": flop_image,
        }

        if self.config_object.equipment.typed_eyepiece is not None:
            logger.info(
                f">>> Using typed eyepiece: {eyepiece_text}, tfov={tfov}, mag={magnification}"
            )
        else:
            logger.info(
                f">>> Using configured eyepiece: {eyepiece_text}, tfov={tfov}, mag={magnification}"
            )

        # Only regenerate the display image when in image mode.
        # DM_DESC/DM_LOCATE only need text info, not the image.
        # Regenerating in non-image modes creates a generator that sets
        # object_image=None, causing a black screen until consumed.
        if self.object_display_mode == DM_IMAGE:
            self._check_image_missing()
            if self._image_missing:
                self._chart_generator = None
                self.object_image = create_no_image_placeholder(
                    self.display_class, lines=self._no_image_lines
                )
                return

            # Get or create chart generator (owned by UI layer)
            logger.info(">>> Getting chart generator...")
            chart_gen = self._get_gaia_chart_generator()
            logger.info(
                f">>> Chart generator obtained, state: {chart_gen.get_catalog_state() if chart_gen else 'None'}"
            )

            logger.info(
                f">>> Calling get_display_image with force_gaia_chart={self._force_gaia_chart}"
            )

            # get_display_image returns either an image directly (POSS) or a generator (Gaia chart)
            result = get_display_image(
                self.object,
                eyepiece_text,
                tfov,
                roll,
                self.display_class,
                burn_in=True,
                magnification=magnification,
                show_nsew=self.config_object.get_option("image_nsew", True),
                show_bbox=self.config_object.get_option("image_bbox", True),
                flip_image=flip_image,
                flop_image=flop_image,
                config_object=self.config_object,
                shared_state=CurrentSnapshot(),
                chart_generator=chart_gen,  # Pass our chart generator to object_images
                force_chart=self._force_gaia_chart,  # Toggle state
            )

            # Check if it's a generator (progressive Gaia chart) or direct image (POSS)
            if hasattr(result, "__iter__") and hasattr(result, "__next__"):
                # It's a generator - store it for progressive consumption by update()
                logger.info(
                    ">>> get_display_image returned GENERATOR, storing for progressive updates..."
                )
                self._chart_generator = result
                self.object_image = None  # Will be set by first yield
            else:
                # Direct image (POSS)
                logger.info(
                    f">>> get_display_image returned direct image: {type(result)}"
                )
                self._chart_generator = None
                self.object_image = result

            logger.info(
                f">>> update_object_info() complete, self.object_image is now: {type(self.object_image)}"
            )

            # Track if we're showing a "Loading..." placeholder for chart
            self._is_showing_loading_chart = (
                self.object_image is not None
                and hasattr(self.object_image, "image_type")
                and self.object_image.image_type == ImageType.LOADING
            )

    def _check_image_missing(self):
        """Find out if the object has no image and no chart. Then the image
        view shows the text of the No image screen."""
        self._image_missing = not has_display_image(self.object, self._force_gaia_chart)
        self._no_image_lines = (
            no_image_lines(catalog_images_status(), self._SQUARE_, self._RIGHT_ARROW)
            if self._image_missing
            else []
        )
        self._image_checked = time.monotonic()

    def _refresh_missing_image(self):
        """Once per second, while the image view shows no image: load the
        image or chart when a data pack has it, and show the download
        progress of the catalog-images pack."""
        if not self._image_missing:
            return
        now = time.monotonic()
        if now - self._image_checked < 1.0:
            return
        self._image_checked = now
        lines = no_image_lines(
            catalog_images_status(), self._SQUARE_, self._RIGHT_ARROW
        )
        if lines != self._no_image_lines or has_display_image(
            self.object, self._force_gaia_chart
        ):
            self.update_object_info()

    @property
    def _is_gaia_chart(self):
        """Check if currently displaying a Gaia chart"""
        return (
            self.object_image is not None
            and hasattr(self.object_image, "image_type")
            and self.object_image.image_type == ImageType.GAIA_CHART
        )

    # Below this on-screen span (px) an extent is just a dot; the marker glyph
    # carries the position instead of an unreadable blob.
    _MIN_EXTENT_PX = 4

    def _object_has_visible_extent(self) -> bool:
        """True when this object has a known extent big enough to outline.

        An extent is worth drawing only if it spans more than a few pixels at
        the current FOV; otherwise the marker glyph is used instead.
        """
        size = getattr(self.object, "size", None)
        if not size or not size.extents:
            return False
        fov = self.config_object.equipment.calc_tfov()
        if fov <= 0:
            return False
        px_per_arcsec = self.display_class.fov_res / (fov * 3600.0)
        return size.max_extent_arcsec * px_per_arcsec >= self._MIN_EXTENT_PX

    def _draw_object_mark(self):
        """Draw the object mark on the Gaia chart per the MARK / ANIM settings.

        ANIM (``obj_chart_crosshair``): off / on / pulse / fade -- how the mark
        animates. ``off`` draws nothing.

        MARK (``obj_chart_mark_source``): what to draw --
          * ``standard`` -- the object's extent outline; the ``simple`` glyph
            when the object has no resolvable extent.
          * ``fallback`` -- the extent outline; the configured glyph
            (``obj_chart_crosshair_style``) when there is no extent.
          * ``custom``   -- always the configured glyph, never the extent.
        """
        mode = self.config_object.get_option("obj_chart_crosshair")
        if mode == "off":
            return

        source = self.config_object.get_option("obj_chart_mark_source", "standard")
        use_extent = source in ("standard", "fallback") and (
            self._object_has_visible_extent()
        )

        if use_extent:
            if self._draw_extent_mark(mode):
                return
            # Extent couldn't be projected (e.g. no chart geometry yet); fall
            # through to a glyph so the object is still marked.

        if source == "standard":
            style = "simple"
        else:
            style = self.config_object.get_option("obj_chart_crosshair_style")

        style_methods = {
            "simple": self._draw_crosshair_simple,
            "circle": self._draw_crosshair_circle,
            "bullseye": self._draw_crosshair_bullseye,
            "brackets": self._draw_crosshair_brackets,
            "dots": self._draw_crosshair_dots,
            "cross": self._draw_crosshair_cross,
        }
        style_methods.get(style, self._draw_crosshair_simple)(mode=mode)

    def _extent_mark_intensity(self, mode: str) -> int:
        """Red intensity for the extent outline under the given ANIM mode.

        The extent keeps its true angular size, so pulse/fade throb the
        *brightness* rather than the size (shrinking it would misstate the
        object's real extent).
        """
        if mode == "pulse":
            _, _, color_intensity = self._get_pulse_factor()
            return color_intensity
        if mode == "fade":
            return self._get_fade_factor()
        return 160  # solid ("on")

    def _draw_extent_mark(self, mode: str) -> bool:
        """Outline the object's extent on the chart, aligned to the baked stars.

        Returns True if it drew (or intentionally drew nothing this frame, e.g.
        fully faded), False if the chart geometry isn't available so the caller
        can fall back to a glyph.
        """
        geom = self._chart_geom
        if not geom or geom.get("fov", 0) <= 0:
            return False

        polylines = extent_perimeter_polylines(
            geom["center_ra"], geom["center_dec"], self.object.size
        )
        if not polylines:
            return False

        fov_res = self.display_class.fov_res
        pad_x = (self.display_class.resX - fov_res) / 2.0
        pad_y = (self.display_class.resY - fov_res) / 2.0
        flip = geom["flip"]
        flop = geom["flop"]

        def to_screen(ra, dec):
            x, y = project_radec_to_chart(
                ra,
                dec,
                geom["center_ra"],
                geom["center_dec"],
                geom["fov"],
                fov_res,
                fov_res,
                geom["image_rotate"],
            )
            # Reproduce the render's flip/flop transpose (mirror about center).
            if flop:
                x = (fov_res - 1) - x
            if flip:
                y = (fov_res - 1) - y
            return (x + pad_x, y + pad_y)

        intensity = self._extent_mark_intensity(mode)
        color = (intensity, 0, 0)
        for polyline in polylines:
            pts = [to_screen(ra, dec) for ra, dec in polyline]
            if len(pts) >= 2:
                self.draw.line(pts, fill=color, width=1)
        return True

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
        # Regenerate object info when returning to this screen
        # This ensures config changes (like LM) are applied
        self.update_object_info()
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

    def _get_pulse_factor(self):
        """
        Calculate current pulse factor for animations
        Returns tuple: (pulse_factor, size_multiplier, color_intensity)
        - pulse_factor: 0.0 to 1.0 sine wave
        - size_multiplier: factor to multiply sizes by (0.6 to 1.0 for smoother animation)
        - color_intensity: brightness value (48 to 128 for more visible change)
        """
        import time

        # Get pulse period from config (default 2.0 seconds)
        pulse_period = float(
            self.config_object.get_option("obj_chart_crosshair_speed", "2.0")
        )

        t = time.monotonic() % pulse_period
        # Sine wave for smooth pulsation (0.0 to 1.0 range)
        pulse_factor = 0.5 + 0.5 * np.sin(2 * np.pi * t / pulse_period)

        # Size multiplier: 0.6 to 1.0 (smaller range, smoother looking)
        size_multiplier = 0.6 + 0.4 * pulse_factor

        # Color intensity: 48 to 128 (brighter and more visible)
        color_intensity = int(48 + 80 * pulse_factor)

        return pulse_factor, size_multiplier, color_intensity

    def _get_fade_factor(self):
        """
        Calculate current fade factor for animations
        Returns color_intensity that fades from 0 to 128
        - Crosshair stays at minimum size
        - Only brightness changes
        """
        import time

        # Get fade period from config (default 2.0 seconds)
        fade_period = float(
            self.config_object.get_option("obj_chart_crosshair_speed", "2.0")
        )

        t = time.monotonic() % fade_period
        # Sine wave for smooth fading (0.0 to 1.0 range)
        fade_factor = 0.5 + 0.5 * np.sin(2 * np.pi * t / fade_period)

        # Color intensity: 0 to 128 (fade from invisible to half brightness)
        # Use round instead of int for better distribution
        color_intensity = round(128 * fade_factor)

        return color_intensity

    def _draw_crosshair_simple(self, mode="off"):
        """
        Draw simple crosshair with 4 lines and center gap using inverted pixels

        Args:
            mode: Animation mode - "off", "pulse", or "fade" (fade not supported for inverted pixels)
        """

        width, height = self.display_class.resolution
        cx, cy = int(width / 2.0), int(height / 2.0)

        if mode == "pulse":
            pulse_factor, _, _ = self._get_pulse_factor()
            # Size pulsates from 7 down to 4 pixels (inverted - more steps)
            outer = int(
                7.0 - (3.0 * pulse_factor)
            )  # 7.0 down to 4.0 (smooth animation)
        else:
            # Fixed size (fade mode not supported for inverted pixels)
            outer = 5

        inner = 3  # Fixed gap (slightly larger center hole)

        # Get screen buffer as numpy array for pixel manipulation
        pixels = np.array(self.screen)

        # Invert crosshair pixels (red channel only) for visibility
        # Horizontal lines (left and right of center)
        for x in range(max(0, cx - outer), max(0, cx - inner)):
            if 0 <= x < width and 0 <= cy < height:
                pixels[cy, x, 0] = 255 - pixels[cy, x, 0]
        for x in range(min(width, cx + inner), min(width, cx + outer)):
            if 0 <= x < width and 0 <= cy < height:
                pixels[cy, x, 0] = 255 - pixels[cy, x, 0]

        # Vertical lines (top and bottom of center)
        for y in range(max(0, cy - outer), max(0, cy - inner)):
            if 0 <= y < height and 0 <= cx < width:
                pixels[y, cx, 0] = 255 - pixels[y, cx, 0]
        for y in range(min(height, cy + inner), min(height, cy + outer)):
            if 0 <= y < height and 0 <= cx < width:
                pixels[y, cx, 0] = 255 - pixels[y, cx, 0]

        # Write the inverted pixels back into the *existing* screen buffer.
        # We must not rebind self.screen/self.draw here: the text layouters
        # (designator, type/const, mag/size, aka, description, contrast
        # interpretation) captured this module's original ImageDraw in
        # __init__. Replacing self.draw would orphan them onto a discarded
        # image, so all layouter-drawn text would silently vanish on every
        # screen that follows the chart view (e.g. the black DESC screen).
        self.screen.paste(Image.fromarray(pixels, mode="RGB"))

    def _draw_crosshair_circle(self, mode="off"):
        """
        Draw circle reticle

        Args:
            mode: Animation mode - "off", "pulse", or "fade"
        """
        width, height = self.display_class.resolution
        cx, cy = width / 2.0, height / 2.0

        if mode == "pulse":
            pulse_factor, _, color_intensity = self._get_pulse_factor()
            radius = 8.0 - (4.0 * pulse_factor)  # 8.0 down to 4.0 (smooth animation)
        elif mode == "fade":
            color_intensity = self._get_fade_factor()
            radius = 4  # Fixed minimum size
        else:
            color_intensity = 64
            radius = 4  # Smaller fixed size

        # Draw directly on screen
        marker_color = (color_intensity, 0, 0)
        bbox = [cx - radius, cy - radius, cx + radius, cy + radius]
        self.draw.ellipse(bbox, outline=marker_color, width=1)

    def _draw_crosshair_bullseye(self, mode="off"):
        """
        Draw concentric circles (bullseye)

        Args:
            mode: Animation mode - "off", "pulse", or "fade"
        """
        width, height = self.display_class.resolution
        cx, cy = width / 2.0, height / 2.0

        if mode == "pulse":
            pulse_factor, _, color_intensity = self._get_pulse_factor()
            # Pulsate from larger to smaller (smooth animation)
            radii = [
                4.0 - (2.0 * pulse_factor),
                8.0 - (4.0 * pulse_factor),
                12.0 - (6.0 * pulse_factor),
            ]  # 4→2, 8→4, 12→6
        elif mode == "fade":
            color_intensity = self._get_fade_factor()
            radii = [2, 4, 6]  # Fixed minimum radii
        else:
            color_intensity = 64
            radii = [2, 4, 6]  # Smaller fixed radii

        # Draw directly on screen
        marker_color = (color_intensity, 0, 0)
        for radius in radii:
            bbox = [cx - radius, cy - radius, cx + radius, cy + radius]
            self.draw.ellipse(bbox, outline=marker_color, width=1)

    def _draw_crosshair_brackets(self, mode="off"):
        """
        Draw corner brackets (frame corners)

        Args:
            mode: Animation mode - "off", "pulse", or "fade"
        """
        width, height = self.display_class.resolution
        cx, cy = int(width / 2.0), int(height / 2.0)

        if mode == "pulse":
            pulse_factor, _, color_intensity = self._get_pulse_factor()
            size = int(8.0 - (4.0 * pulse_factor))  # 8.0 down to 4.0 (smooth animation)
            length = int(
                5.0 - (2.0 * pulse_factor)
            )  # 5.0 down to 3.0 (smooth animation)
        elif mode == "fade":
            color_intensity = self._get_fade_factor()
            size = 4  # Fixed minimum size
            length = 3  # Fixed minimum length
        else:
            color_intensity = 64
            size = 4  # Smaller distance from center to bracket corner
            length = 3  # Shorter bracket arms

        # Draw directly on screen
        marker_color = (color_intensity, 0, 0)

        # Top-left bracket
        self.draw.line(
            [cx - size, cy - size, cx - size + length, cy - size],
            fill=marker_color,
            width=1,
        )
        self.draw.line(
            [cx - size, cy - size, cx - size, cy - size + length],
            fill=marker_color,
            width=1,
        )

        # Top-right bracket
        self.draw.line(
            [cx + size - length, cy - size, cx + size, cy - size],
            fill=marker_color,
            width=1,
        )
        self.draw.line(
            [cx + size, cy - size, cx + size, cy - size + length],
            fill=marker_color,
            width=1,
        )

        # Bottom-left bracket
        self.draw.line(
            [cx - size, cy + size, cx - size + length, cy + size],
            fill=marker_color,
            width=1,
        )
        self.draw.line(
            [cx - size, cy + size - length, cx - size, cy + size],
            fill=marker_color,
            width=1,
        )

        # Bottom-right bracket
        self.draw.line(
            [cx + size - length, cy + size, cx + size, cy + size],
            fill=marker_color,
            width=1,
        )
        self.draw.line(
            [cx + size, cy + size - length, cx + size, cy + size],
            fill=marker_color,
            width=1,
        )

    def _draw_crosshair_dots(self, mode="off"):
        """
        Draw four corner dots

        Args:
            mode: Animation mode - "off", "pulse", or "fade"
        """
        width, height = self.display_class.resolution
        cx, cy = width / 2.0, height / 2.0

        if mode == "pulse":
            pulse_factor, _, color_intensity = self._get_pulse_factor()
            distance = 8.0 - (4.0 * pulse_factor)  # 8 down to 4 (smooth animation)
            dot_size = 3.0 - (1.5 * pulse_factor)  # 3 down to 1 (smooth animation)
        elif mode == "fade":
            color_intensity = self._get_fade_factor()
            distance = 4  # Fixed minimum distance
            dot_size = 1  # Fixed minimum size
        else:
            color_intensity = 64
            distance = 4  # Smaller distance from center to dots
            dot_size = 1  # Smaller dot radius

        # Draw directly on screen
        marker_color = (color_intensity, 0, 0)

        # Four corner dots
        positions = [
            (cx - distance, cy - distance),  # Top-left
            (cx + distance, cy - distance),  # Top-right
            (cx - distance, cy + distance),  # Bottom-left
            (cx + distance, cy + distance),  # Bottom-right
        ]

        for x, y in positions:
            bbox = [x - dot_size, y - dot_size, x + dot_size, y + dot_size]
            self.draw.ellipse(bbox, fill=marker_color)

    def _draw_crosshair_cross(self, mode="off"):
        """
        Draw full cross (lines extend across entire screen)

        Args:
            mode: Animation mode - "off", "pulse", or "fade"
        """
        width, height = self.display_class.resolution
        cx, cy = width / 2.0, height / 2.0

        if mode == "pulse":
            _, _, color_intensity = self._get_pulse_factor()
        elif mode == "fade":
            color_intensity = self._get_fade_factor()
        else:
            color_intensity = 64

        # Draw directly on screen
        marker_color = (color_intensity, 0, 0)

        # Horizontal line
        self.draw.line([0, cy, width, cy], fill=marker_color, width=1)
        # Vertical line
        self.draw.line([cx, 0, cx, height], fill=marker_color, width=1)

    def _draw_fov_circle(self):
        """
        Draw FOV circle to show eyepiece field of view boundary
        Matches the POSS view circular crop
        """
        width, height = self.display_class.resolution
        cx, cy = width / 2.0, height / 2.0

        # Use slightly smaller than screen to show the boundary
        # Screen is typically 128x128, so use radius that fits within screen
        radius = min(width, height) / 2.0 - 2  # Leave 2 pixel margin

        # Draw subtle circle
        marker_color = self.colors.get(32)  # Very dim, just to show boundary
        bbox = [cx - radius, cy - radius, cx + radius, cy + radius]
        self.draw.ellipse(bbox, outline=marker_color, width=1)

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

    def _get_gaia_chart_generator(self):
        """Get the global chart generator singleton"""
        from PiFinder.object_images.gaia_chart import get_gaia_chart_generator
        import logging

        logger = logging.getLogger("ObjectDetails")

        chart_gen = get_gaia_chart_generator(self.config_object, CurrentSnapshot())
        logger.info(f">>> _get_gaia_chart_generator returning: {chart_gen}")
        return chart_gen

    def _apply_custom_eyepiece(self):
        """Apply the typed eyepiece focal length and update display"""
        # Capture the focal length before resetting
        focal_length = self.eyepiece_input.focal_length_mm

        # Reset input state FIRST to prevent recursion in update()
        self.eyepiece_input.reset()
        self.eyepiece_input_display = False

        if focal_length > 0:
            eyepiece = self.config_object.equipment.use_typed_eyepiece(focal_length)
            logger.info(f">>> Typed {focal_length}mm, active eyepiece: {eyepiece}")
            self.update_object_info()
            self.update()
        else:
            logger.warning(f">>> Invalid focal length: {focal_length}mm, not applying")

    def _follow_satellite(self) -> None:
        """A satellite moves up to a degree per second: move the object to
        its position now, so the pointing arrows follow it."""
        if not satellite_catalog.is_satellite(self.object):
            return
        now = time.monotonic()
        if now - self._satellite_update_time < SATELLITE_UPDATE_SECONDS:
            return
        self._satellite_update_time = now
        dt = self.snapshot.datetime()
        if dt is None:
            return
        radec = satellite_catalog.live_radec(self.object, dt)
        if radec is not None:
            self.object.ra, self.object.dec = radec

    def update(self, force=True):
        import logging

        logger = logging.getLogger("ObjectDetails")

        self._follow_satellite()

        # Check for eyepiece input timeout
        if self.eyepiece_input_display and self.eyepiece_input.is_complete():
            # Auto-complete the input
            self._apply_custom_eyepiece()

        # If we have a chart generator, consume one yield to get the next progressive update
        if hasattr(self, "_chart_generator") and self._chart_generator is not None:
            try:
                next_image = next(self._chart_generator)
                # logger.debug(f">>> update(): Consumed next chart yield: {type(next_image)}")
                self.object_image = next_image

            except StopIteration:
                logger.info(">>> update(): Chart generator exhausted")
                self._chart_generator = None  # Generator exhausted

        # Update loading flag based on current image
        if self.object_image is not None:
            self._is_showing_loading_chart = (
                hasattr(self.object_image, "image_type")
                and self.object_image.image_type == ImageType.LOADING
            )

        # Check if we're showing "Loading..." for a Gaia chart
        # and if catalog is now ready, regenerate the image
        if self._is_showing_loading_chart:
            try:
                # Use cached chart generator to preserve catalog state
                chart_gen = self._get_gaia_chart_generator()
                state = chart_gen.get_catalog_state()
                # logger.debug(f">>> Update check: catalog state = {state}")

                if state == CatalogState.READY:
                    # Catalog ready! Regenerate display
                    # logger.info(">>> Catalog READY! Regenerating image...")
                    self._is_showing_loading_chart = False
                    self.update_object_info()
            except Exception as e:
                logger.error(f">>> Update check failed: {e}", exc_info=True)
                pass
        if self.object_display_mode == DM_IMAGE:
            self._refresh_missing_image()
        # Clear screen
        self.draw.rectangle(
            [0, 0, self.display_class.resX, self.display_class.resY],
            fill=self.colors.get(0),
        )

        if self.object_display_mode == DM_IMAGE and self.object_image:
            self.screen.paste(self.object_image)

            # If showing Gaia chart, draw crosshair based on config
            is_chart = (
                self.object_image is not None
                and hasattr(self.object_image, "image_type")
                and self.object_image.image_type == ImageType.GAIA_CHART
            )
            if is_chart:
                self._draw_object_mark()

        if self.object_display_mode == DM_DESC or self.object_display_mode == DM_LOCATE:
            # catalog and entry field i.e. NGC-311
            self.refresh_designator()
            desc_available_lines = 4
            # Header lines sit just below the title bar; type/const stacks one
            # large-font line below the designator (derived so they track res).
            desig_y = self.display_class.titlebar_height + 3
            typeconst_y = desig_y + self.fonts.large.height
            desig = self.texts.get("designator")
            if desig:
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

        # Display eyepiece input popup if active
        if self.eyepiece_input_display:
            self.message(
                f"{str(self.eyepiece_input)}mm",
                0.1,
                [30, 10, 93, 40],
            )

        result = self.screen_update()
        return result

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
        self.update_object_info()
        self.update()

    def _open_mount_page(self) -> None:
        self.object_display_mode = DM_MOUNT
        self._mount_page_state.open()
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

    def mm_toggle_chart(self, _marking_menu, _menu_item) -> bool:
        """Show the Gaia chart in place of the POSS image, or the image
        again."""
        self._toggle_chart()
        return True

    def _toggle_chart(self) -> None:
        self._force_gaia_chart = not self._force_gaia_chart
        self.update_object_info()
        self.update()

    def mm_toggle_crosshair(self, _marking_menu, _menu_item) -> bool:
        """
        Cycle through crosshair modes: off -> on -> pulse -> off
        """
        current_mode = self.config_object.get_option("obj_chart_crosshair")
        modes = ["off", "on", "pulse"]
        current_index = modes.index(current_mode) if current_mode in modes else 0
        next_index = (current_index + 1) % len(modes)
        self.config_object.set_option("obj_chart_crosshair", modes[next_index])
        return False  # Don't exit, just update

    def mm_cycle_style(self, _marking_menu, _menu_item) -> bool:
        """
        Cycle through crosshair styles
        """
        current_style = self.config_object.get_option("obj_chart_crosshair_style")
        styles = ["simple", "circle", "bullseye", "brackets", "dots", "cross"]
        current_index = styles.index(current_style) if current_style in styles else 0
        next_index = (current_index + 1) % len(styles)
        self.config_object.set_option("obj_chart_crosshair_style", styles[next_index])
        return False  # Don't exit, just update

    def mm_toggle_lm_mode(self, _marking_menu, _menu_item) -> bool:
        """
        Toggle between auto and fixed LM mode
        """
        current_mode = self.config_object.get_option("obj_chart_lm_mode")
        new_mode = "fixed" if current_mode == "auto" else "auto"
        self.config_object.set_option("obj_chart_lm_mode", new_mode)
        # If switching to auto, regenerate the chart with new calculation
        if new_mode == "auto":
            self.update_object_info()
        return False  # Don't exit, just update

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
        When right is pressed, move to logging screen
        Or, if eyepiece input is active, complete the input.
        On the connection screen it selects the item.
        """
        # If eyepiece input is active, complete it
        if self.eyepiece_input_display:
            self._apply_custom_eyepiece()
            return True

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
        """
        Change field of view by cycling eyepieces.
        After a typed focal length, go to the nearest configured eyepiece.
        """
        eyepiece = self.config_object.equipment.cycle_eyepieces(direction)
        logger.info(f">>> Cycle to: {eyepiece}")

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
        """Number keys: eyepiece entry on the image, mount keys elsewhere.
        With mount control on, key 0 is STOP on the image too. It is a
        digit only during an eyepiece entry, which the user started with a
        key from 1 to 9."""
        if self.object_display_mode != DM_IMAGE:
            return self._key_number_mount(number)
        if number == 0 and self.mount_control and not self.eyepiece_input_display:
            return self._key_number_mount(number)
        return self._key_number_image(number)

    def _key_number_mount(self, number):
        """Mount control keys."""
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
        satellite), and watch the slew and correct it on the mount page."""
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

    def _key_number_image(self, number):
        """
        Handle number key presses
        When viewing image (DM_IMAGE):
        - 0: Toggle between POSS image and Gaia chart (only if no input
          active, and only with mount control off: see key_number)
        - 1-9: Start custom eyepiece input
        - After first digit, 0-9 adds second digit or completes input
        """
        logger.info(f">>> key_number({number}) called")

        # Only handle custom eyepiece input in image display modes
        if self.object_display_mode != DM_IMAGE:
            return

        # Special case: 0 when no input is active toggles POSS/chart
        if number == 0 and not self.eyepiece_input_display:
            self._toggle_chart()
            return True

        # Handle custom eyepiece input (1-9 to start, 0-9 for second digit)
        if number >= 1 or (number == 0 and self.eyepiece_input_display):
            logger.info(f">>> Adding digit {number} to eyepiece input")
            is_complete = self.eyepiece_input.append_digit(number)
            self.eyepiece_input_display = True
            logger.info(
                f">>> After adding digit: focal_length={self.eyepiece_input.focal_length_mm}mm, complete={is_complete}, display='{self.eyepiece_input}'"
            )

            if is_complete:
                # Two digits entered, apply immediately
                logger.info(
                    f">>> Input complete, applying {self.eyepiece_input.focal_length_mm}mm"
                )
                self._apply_custom_eyepiece()
            else:
                # Show popup with current input
                logger.info(">>> Input incomplete, showing popup")
                self.update()

            return True
