#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
The data packs in the UI (ADR 0040): the Tools > Data packs screens, and the
text that the No image screen of an object shows.

The pack service owns the packs. The app only reads the pack list, the
selection and the status file, and asks for a new selection through
data_packs.request_selection. Both screens read the status file at most once
per second.
"""

import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Dict,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
)

from PiFinder.i18n import N_
from PiFinder import data_packs, utils
from PiFinder.data_packs import Pack
from PiFinder.ui.base import UIModule
from PiFinder.ui.layout import carousel_layout
from PiFinder.ui.ui_utils import TextLayouterScroll, draw_text_cached, wrap_to_width

if TYPE_CHECKING:
    # At runtime PiFinder.i18n gettext-installs _ into builtins.
    def _(message: str) -> str: ...


# Seconds between two reads of the status file.
READ_INTERVAL = 1.0
# The file systems to report the free space of, in order. /nix/store is the
# card on the device. The others are for a desktop without Nix.
FREE_SPACE_PATHS = (Path("/nix/store"), Path(utils.data_dir), Path("/"))

GIB = 1024 * 1024 * 1024
MIB = 1024 * 1024

# The states in which the service works on a pack.
IN_PROGRESS = (
    data_packs.QUEUED,
    data_packs.ADOPTING,
    data_packs.CHECKING,
    data_packs.DOWNLOADING,
    data_packs.INSTALLING,
)

# The actions on a pack. The UI shows them through action_label.
DOWNLOAD = "download"
UPDATE = "update"
DELETE = "delete"
RETRY = "retry"
CANCEL = "cancel"

# The mark in front of a pack in the list.
MARK_NONE = ""
MARK_INSTALLED = "installed"
MARK_BUSY = "busy"
# The hourglass of the busy mark (Font Awesome in the bundled Nerd Font).
_BUSY_GLYPH = "\uf252"


def pack_title(name: str) -> str:
    """The name of a pack for the user."""
    titles = {
        data_packs.CATALOG_IMAGES.name: _("Catalog images"),
        data_packs.GAIA_STARS.name: _("Gaia stars"),
    }
    return titles.get(name, name)


def action_label(action: str) -> str:
    labels = {
        DOWNLOAD: _("Download"),
        UPDATE: _("Update"),
        DELETE: _("Delete"),
        RETRY: _("Retry"),
        CANCEL: _("Cancel"),
    }
    return labels[action]


def error_text(error: str) -> str:
    """The text of an error from the pack service."""
    errors = {
        "offline": _("offline"),
        "not in the cache": _("not in the cache"),
        "download failed": _("download failed"),
        "cannot check the store": _("cannot check the store"),
        "cannot set the profile": _("cannot set the profile"),
    }
    return errors.get(error, error)


def format_size(nbytes: int) -> str:
    """A size in GB with one decimal, for example "4.0 GB". Below 0.1 GB the
    size is in MB."""
    if nbytes >= GIB // 10:
        return f"{nbytes / GIB:.1f} GB"
    return f"{max(0, round(nbytes / MIB))} MB"


def download_percent(entry: Mapping[str, Any]) -> Optional[int]:
    """The percent done of a status entry. None when it has no total."""
    try:
        done = int(entry.get("done") or 0)
        total = int(entry.get("total") or 0)
    except (TypeError, ValueError):
        return None
    if total <= 0:
        return None
    return max(0, min(100, done * 100 // total))


def needs_text(nbytes: int) -> str:
    return _("Needs {size}").format(size=format_size(nbytes))


def delete_question(nar_size: int) -> str:
    """The question before "Delete" deletes an installed pack."""
    # A no-break space keeps the number and the unit on one line.
    size = format_size(nar_size).replace(" ", "\u00a0")
    return _("Frees {size}. To use it again, download {size}.").format(size=size)


def stop_question() -> str:
    """The question before "Delete" stops a download."""
    return _("Stops the download.")


def pack_busy(entry: Optional[Mapping[str, Any]]) -> bool:
    """True when the pack service works on the pack of the status entry."""
    return entry is not None and entry.get("state") in IN_PROGRESS


def no_image_lines(
    entry: Optional[Mapping[str, Any]],
    square: str,
    right: str,
    installed: bool = False,
) -> List[str]:
    """The text of the image view of an object without an image. `entry` is
    the status of the catalog-images pack. `square` and `right` are the key
    glyphs. `installed` is True when the pack folder is present. When the
    pack is installed, the text does not tell the user to open Data packs."""
    if entry is not None and pack_busy(entry):
        percent = download_percent(entry)
        if percent is None:
            return [_("Downloading")]
        return [_("Downloading {percent}%").format(percent=percent)]
    if installed or (entry is not None and entry.get("state") == data_packs.INSTALLED):
        return [_("No image")]
    return [
        _("No image"),
        # TRANSLATORS: {square} and {right} are the key glyphs; the next
        # line is the name of the Data packs screen
        _("Hold {square} then {right}:").format(square=square, right=right),
        _("Data packs"),
    ]


@dataclass(frozen=True)
class PackView:
    """What the Data packs screens show for one pack."""

    state: str
    # The actions on the screen of the pack. Empty: none.
    actions: Tuple[str, ...] = ()
    # The question before "Delete".
    question: str = ""
    # The mark in front of the pack in the list.
    mark: str = MARK_NONE


def pack_view(
    pack: Pack,
    entry: Optional[Mapping[str, Any]],
    selected: bool,
    requested: Optional[bool],
    installed: bool,
    free: int,
    update_pending: bool = False,
    incompatible: bool = False,
) -> PackView:
    """The state text and the actions of a pack.

    entry: the status of the pack, or None.
    selected: the pack is on in the selection file.
    requested: the request that the service did not apply yet, or None.
    installed: a usable profile of the pack exists.
    free: the free bytes on the card.
    update_pending: the installed profile points to an older store path than
        the running system lists.
    incompatible: a profile exists, but its installed formatVersion does not
        match what this app expects.
    """
    state = entry.get("state") if entry is not None else None
    size = pack.nar_size
    has_profile = installed or incompatible
    if requested is False and (
        has_profile or state in IN_PROGRESS or state == data_packs.INSTALLED
    ):
        return PackView(_("Deleting"), mark=MARK_BUSY)
    if (
        requested is True
        and (not installed or update_pending or incompatible)
        and state not in IN_PROGRESS
    ):
        question = delete_question(size) if has_profile else stop_question()
        return PackView(_("Starting"), (DELETE,), question, MARK_BUSY)
    if state == data_packs.REMOVING:
        return PackView(_("Deleting"), mark=MARK_BUSY)
    if entry is not None and state in IN_PROGRESS:
        percent = download_percent(entry)
        if percent is None:
            text = _("Starting")
        else:
            # TRANSLATORS: {percent} is a percentage with its sign, for
            # example "37%"
            text = _("{percent} of {size}").format(
                percent=f"{percent}%", size=format_size(size)
            )
        question = delete_question(size) if has_profile else stop_question()
        return PackView(text, (DELETE,), question, MARK_BUSY)
    if entry is not None and state == data_packs.NEEDS_SPACE:
        try:
            needed = int(entry.get("total") or 0)
        except (TypeError, ValueError):
            needed = 0
        text = needs_text(needed or size)
        question = delete_question(size) if has_profile else text
        return PackView(text, (RETRY, DELETE), question)
    if entry is not None and state == data_packs.FAILED:
        error = str(entry.get("error") or "")
        if error:
            text = _("Failed: {error}").format(error=error_text(error))
        else:
            text = _("Failed")
        question = delete_question(size) if has_profile else text
        return PackView(text, (RETRY, DELETE), question)
    if incompatible:
        return PackView(
            _("Update needed"), (UPDATE, DELETE), delete_question(size), MARK_NONE
        )
    if installed and update_pending:
        return PackView(
            _("Update pending"),
            (UPDATE, DELETE),
            delete_question(size),
            MARK_INSTALLED,
        )
    if state == data_packs.INSTALLED or installed:
        return PackView(
            _("Installed"), (DELETE,), delete_question(size), MARK_INSTALLED
        )
    if selected:
        return PackView(_("Starting"), (DELETE,), stop_question(), MARK_BUSY)
    if free < size:
        return PackView(needs_text(size))
    return PackView(_("Not installed"), (DOWNLOAD,))


def free_space(paths: Sequence[Path] = FREE_SPACE_PATHS) -> int:
    """The free bytes for an unprivileged process on the first of `paths`
    that exists. 0 when none can be read."""
    for path in paths:
        try:
            st = os.statvfs(path)
        except OSError:
            continue
        return st.f_bavail * st.f_frsize
    return 0


class StatusReader:
    """The status file of the pack service, read at most once per
    `interval` seconds."""

    def __init__(
        self,
        interval: float = READ_INTERVAL,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.interval = interval
        self._clock = clock
        self._read_at: Optional[float] = None
        self._status: Dict[str, Dict[str, Any]] = {}

    def status(self) -> Dict[str, Dict[str, Any]]:
        now = self._clock()
        if self._read_at is None or now - self._read_at >= self.interval:
            self._status = data_packs.load_status(data_packs.STATUS_FILE)
            self._read_at = now
        return self._status

    def refresh(self) -> None:
        """Read the file again at the next call."""
        self._read_at = None


# The status for the No image screen. All object screens share it.
_image_status = StatusReader()


def catalog_images_status() -> Optional[Dict[str, Any]]:
    """The status entry of the catalog-images pack, or None."""
    return _image_status.status().get(data_packs.CATALOG_IMAGES.name)


@dataclass
class PackState:
    """The files of the pack service, as the Data packs screen read them."""

    packs: List[Pack] = field(default_factory=list)
    status: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    selection: Dict[str, bool] = field(default_factory=dict)
    requests: Dict[str, bool] = field(default_factory=dict)
    installed: Dict[str, bool] = field(default_factory=dict)
    update_pending: Dict[str, bool] = field(default_factory=dict)
    incompatible: Dict[str, bool] = field(default_factory=dict)
    free: int = 0

    def view(self, pack: Pack) -> PackView:
        return pack_view(
            pack,
            self.status.get(pack.name),
            bool(self.selection.get(pack.name)),
            self.requests.get(pack.name),
            self.installed.get(pack.name, False),
            self.free,
            update_pending=self.update_pending.get(pack.name, False),
            incompatible=self.incompatible.get(pack.name, False),
        )


def read_pack_state() -> PackState:
    pack_list = data_packs.load_pack_list(data_packs.PACK_LIST_FILE)
    installed: Dict[str, bool] = {}
    update_pending: Dict[str, bool] = {}
    incompatible: Dict[str, bool] = {}
    for name, pack in pack_list.items():
        target = data_packs.installed_store_path(name, data_packs.PROFILE_DIR)
        usable = data_packs.pack_root(name, data_packs.PROFILE_DIR) is not None
        installed[name] = usable
        incompatible[name] = target is not None and not usable
        update_pending[name] = (
            usable and target is not None and target != pack.store_path
        )
    return PackState(
        packs=list(pack_list.values()),
        status=data_packs.load_status(data_packs.STATUS_FILE),
        selection=data_packs.load_selection(data_packs.SELECTION_FILE),
        requests=data_packs.load_selection(data_packs.SELECTION_REQUEST_FILE),
        installed=installed,
        update_pending=update_pending,
        incompatible=incompatible,
        free=free_space(),
    )


def request_pack(name: str, on: bool) -> bool:
    """Ask the pack service to download or delete a pack."""
    return data_packs.request_selection(
        name,
        on,
        data_packs.SELECTION_REQUEST_FILE,
        data_packs.SELECTION_FILE,
    )


class UIDataPacks(UIModule):
    """
    Tools > Data packs: the packs in a list like a menu. A check mark in front
    of a pack shows that it is installed, and an hourglass shows that it
    downloads or is deleted. Other states have no mark. RIGHT opens the
    screen of the pack: its size, the free space, its state and its actions. Nothing downloads before the user chooses
    "Download". "Delete" first asks.

    Phases:
      list    - the packs
      pack    - one pack and its actions
      confirm - the question before "Delete"
    """

    __title__ = N_("DATA PACKS")

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._state = PackState()
        self._read_at: Optional[float] = None
        self._index = 0
        self._phase = "list"
        self._pack_name: Optional[str] = None
        self._action_index = 0
        self._confirm_index = 0
        self._scrollers: Dict[Tuple[str, str], TextLayouterScroll] = {}

    def active(self):
        self._read_at = None

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------

    def _refresh(self) -> None:
        now = time.monotonic()
        if self._read_at is None or now - self._read_at >= READ_INTERVAL:
            self._state = read_pack_state()
            self._read_at = now
            if self._index >= len(self._state.packs):
                self._index = max(0, len(self._state.packs) - 1)

    def _pack(self, name: Optional[str]) -> Optional[Pack]:
        for pack in self._state.packs:
            if pack.name == name:
                return pack
        return None

    def _focused(self) -> Optional[Pack]:
        if not self._state.packs:
            return None
        return self._state.packs[self._index]

    def _open_pack(self) -> Optional[Pack]:
        """The pack of the pack and confirm screens. Back to the list when
        it is no longer in the pack list."""
        pack = self._pack(self._pack_name)
        if pack is None:
            self._phase = "list"
        return pack

    def _request(self, name: str, on: bool) -> None:
        if not request_pack(name, on):
            self.message(_("Request failed"), 2)
        self._read_at = None

    # ------------------------------------------------------------------
    # Drawing
    # ------------------------------------------------------------------

    def _mark_glyph(self, mark: str) -> str:
        glyphs = {
            MARK_INSTALLED: self._CHECKMARK,
            MARK_BUSY: _BUSY_GLYPH,
        }
        return glyphs.get(mark, "")

    def _scroller(
        self, key: str, text: str, font, color, width: Optional[int] = None
    ) -> TextLayouterScroll:
        """A scrolling line for `text`. `width` is in characters; the
        default is one base line."""
        if width is None:
            width = self.fonts.base.line_length - 2
        scroller = self._scrollers.get((key, text))
        if scroller is None:
            scroller = TextLayouterScroll(
                text, draw=self.draw, color=color, font=font, width=width
            )
            self._scrollers = {(key, text): scroller}
        return scroller

    def _draw_separator(self, y: int) -> None:
        self.draw.line(
            [(0, y), (self.display_class.resX - 1, y)], fill=self.colors.get(64)
        )

    def _draw_list(self) -> None:
        if not self._state.packs:
            self.draw.text(
                (10, self.display_class.titlebar_height + 12),
                _("No data packs"),
                font=self.fonts.base.font,
                fill=self.colors.get(128),
            )
            return
        layout = carousel_layout(self.display_class)
        half = layout.center_index
        self.draw.rectangle(layout.selection_box, outline=self.colors.get(128), width=1)
        for slot, row in enumerate(layout.rows):
            index = self._index - half + slot
            if not 0 <= index < len(self._state.packs):
                continue
            pack = self._state.packs[index]
            color = self.colors.get(row.brightness)
            title = pack_title(pack.name)
            if slot == half:
                # The focus line scrolls a name that is too long for it.
                chars = int(
                    (self.display_class.resX - layout.text_x)
                    // row.font.font.getlength("M")
                )
                self._scroller("row", title, row.font, color, chars).draw(
                    (layout.text_x, row.y)
                )
            else:
                draw_text_cached(
                    self.screen, (layout.text_x, row.y), title, row.font.font, color
                )
            glyph = self._mark_glyph(self._state.view(pack).mark)
            if glyph:
                draw_text_cached(
                    self.screen, (layout.check_x, row.y), glyph, row.font.font, color
                )

    def _draw_choices(self, y: int, labels: Sequence[str], focus: int) -> None:
        for index, label in enumerate(labels):
            focused = index == focus
            if focused:
                self.draw.text(
                    (0, y),
                    self._RIGHT_ARROW,
                    font=self.fonts.bold.font,
                    fill=self.colors.get(255),
                )
            self.draw.text(
                (10, y),
                label,
                font=self.fonts.bold.font if focused else self.fonts.base.font,
                fill=self.colors.get(255 if focused else 192),
            )
            y += self.fonts.bold.height

    def _draw_title(self, pack: Pack) -> int:
        """Draw the name of the pack. Returns the y below it."""
        y = self.display_class.titlebar_height + 2
        self.draw.text(
            (0, y),
            pack_title(pack.name),
            font=self.fonts.bold.font,
            fill=self.colors.get(255),
        )
        return y + self.fonts.bold.height + 3

    def _draw_pack(self) -> None:
        pack = self._open_pack()
        if pack is None:
            self._draw_list()
            return
        view = self._state.view(pack)
        self._action_index = min(self._action_index, max(0, len(view.actions) - 1))
        y = self._draw_title(pack)
        row_h = self.fonts.base.height + 1
        for text in (
            _("Size: {size}").format(size=format_size(pack.nar_size)),
            _("Free: {size}").format(size=format_size(self._state.free)),
        ):
            self.draw.text(
                (0, y), text, font=self.fonts.base.font, fill=self.colors.get(128)
            )
            y += row_h
        glyph = self._mark_glyph(view.mark)
        state_x = 0
        if glyph:
            self.draw.text(
                (0, y), glyph, font=self.fonts.base.font, fill=self.colors.get(255)
            )
            state_x = round(self.fonts.base.font.getlength(glyph + " "))
        self._scroller("state", view.state, self.fonts.base, self.colors.get(255)).draw(
            (state_x, y)
        )
        y += row_h + 2
        if not view.actions:
            return
        self._draw_separator(y)
        self._draw_choices(
            y + 4, [action_label(a) for a in view.actions], self._action_index
        )

    def _draw_confirm(self) -> None:
        pack = self._open_pack()
        if pack is None:
            self._draw_list()
            return
        view = self._state.view(pack)
        if DELETE not in view.actions:
            self._phase = "pack"
            self._draw_pack()
            return
        y = self._draw_title(pack)
        width = self.display_class.resX - 2
        for line in wrap_to_width(view.question, self.fonts.base.font.getlength, width):
            self.draw.text(
                (0, y),
                line,
                font=self.fonts.base.font,
                fill=self.colors.get(192),
            )
            y += self.fonts.base.height + 1
        y += 2
        self._draw_separator(y)
        self._draw_choices(
            y + 4,
            [action_label(DELETE), action_label(CANCEL)],
            self._confirm_index,
        )

    def update(self, force=False):
        self._refresh()
        self.clear_screen()
        if self._phase == "confirm":
            self._draw_confirm()
        elif self._phase == "pack":
            self._draw_pack()
        else:
            self._draw_list()
        return self.screen_update()

    # ------------------------------------------------------------------
    # Keys
    # ------------------------------------------------------------------

    def _actions(self) -> Tuple[str, ...]:
        pack = self._pack(self._pack_name)
        return self._state.view(pack).actions if pack is not None else ()

    def key_up(self):
        if self._phase == "confirm":
            self._confirm_index = 0
        elif self._phase == "pack":
            self._action_index = max(0, self._action_index - 1)
        elif self._index > 0:
            self._index -= 1

    def key_down(self):
        if self._phase == "confirm":
            self._confirm_index = 1
        elif self._phase == "pack":
            last = max(0, len(self._actions()) - 1)
            self._action_index = min(last, self._action_index + 1)
        elif self._index < len(self._state.packs) - 1:
            self._index += 1

    def key_right(self):
        if self._phase == "confirm":
            self._choose_confirm()
        elif self._phase == "pack":
            self._choose_action()
        else:
            pack = self._focused()
            if pack is not None:
                self._phase = "pack"
                self._pack_name = pack.name
                self._action_index = 0

    def _choose_action(self) -> None:
        pack = self._pack(self._pack_name)
        if pack is None:
            self._phase = "list"
            return
        actions = self._state.view(pack).actions
        if not 0 <= self._action_index < len(actions):
            return
        action = actions[self._action_index]
        if action == DELETE:
            # "Delete" deletes data: the focus starts on "Cancel", so two
            # presses of RIGHT do not delete a pack.
            self._phase = "confirm"
            self._confirm_index = 1
        elif action in (DOWNLOAD, RETRY, UPDATE):
            self._request(pack.name, True)
            self._action_index = 0

    def _choose_confirm(self) -> None:
        pack = self._pack(self._pack_name)
        self._phase = "pack"
        if pack is not None and self._confirm_index == 0:
            self._request(pack.name, False)
            self._action_index = 0

    def key_left(self):
        if self._phase == "confirm":
            self._phase = "pack"
            return False
        if self._phase == "pack":
            self._phase = "list"
            return False
        return True
