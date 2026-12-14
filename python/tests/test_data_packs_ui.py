"""
Tests for the data packs in the UI (ADR 0040): the image path order, the
text of the No image screen and the states of the Data packs screen.
"""

from pathlib import PurePosixPath
from types import SimpleNamespace

import pytest

import PiFinder.i18n  # noqa: F401
from PiFinder import cat_images, data_packs
from PiFinder.data_packs import Pack
from PiFinder.ui import data_packs as ui_packs
from PiFinder.ui import object_details
from PiFinder.ui.ui_utils import wrap_to_width

pytestmark = pytest.mark.unit

GB = 1024 * 1024 * 1024
SIZE = 4 * GB
SQUARE = "[S]"
RIGHT = "[R]"


def _pack(nar_size=SIZE):
    return Pack(
        name="catalog-images",
        format_version=1,
        store_path="/nix/store/" + "a" * 32 + "-pifinder-catalog-images",
        bytes=nar_size,
        nar_size=nar_size,
        in_full_image=False,
        shards=(),
    )


def _view(
    entry=None,
    selected=False,
    requested=None,
    installed=False,
    free=SIZE,
    update_pending=False,
    incompatible=False,
):
    return ui_packs.pack_view(
        _pack(),
        entry,
        selected,
        requested,
        installed,
        free,
        update_pending=update_pending,
        incompatible=incompatible,
    )


# ------------------------------------------------------------ image paths


@pytest.fixture
def image_dirs(monkeypatch, tmp_path):
    pack = tmp_path / "pack"
    old = tmp_path / "old"
    for root in (pack, old):
        (root / "1").mkdir(parents=True)
    monkeypatch.setattr(cat_images, "BASE_IMAGE_PATH", str(old))
    monkeypatch.setattr(data_packs, "pack_root", lambda *args, **kwargs: pack)
    cat_images.catalog_pack_root.clear()
    yield pack, old
    cat_images.catalog_pack_root.clear()


def _object(names=()):
    return SimpleNamespace(catalog_code="NGC", sequence=1, names=list(names))


def test_image_from_the_pack_comes_first(image_dirs):
    pack, old = image_dirs
    (pack / "1" / "NGC1_POSS.jpg").write_bytes(b"pack")
    (old / "1" / "NGC1_POSS.jpg").write_bytes(b"old")
    obj = _object()
    assert cat_images.resolve_image_name(obj, "POSS") == str(pack / "1/NGC1_POSS.jpg")
    assert obj.image_name == str(pack / "1/NGC1_POSS.jpg")


def test_image_from_the_old_folder_when_the_pack_has_none(image_dirs):
    old = image_dirs[1]
    (old / "1" / "NGC1_POSS.jpg").write_bytes(b"old")
    assert cat_images.resolve_image_name(_object(), "POSS") == f"{old}/1/NGC1_POSS.jpg"


def test_image_of_another_name_from_the_pack(image_dirs):
    pack = image_dirs[0]
    (pack / "1" / "IC11_POSS.jpg").write_bytes(b"pack")
    image = cat_images.resolve_image_name(_object(["IC 11"]), "POSS")
    assert image == str(pack / "1/IC11_POSS.jpg")


def test_no_image(image_dirs):
    assert cat_images.resolve_image_name(_object(["", "IC 11"]), "POSS") == ""


def test_sdss_images_are_not_in_the_pack(image_dirs):
    pack = image_dirs[0]
    (pack / "1" / "NGC1_SDSS.jpg").write_bytes(b"pack")
    assert cat_images.resolve_image_name(_object(), "SDSS") == ""


def test_image_from_an_adopted_shard_before_the_pack(monkeypatch, tmp_path):
    # A migrated card adopted its images; the pack is not installed yet.
    shard = data_packs.shard_of(
        data_packs.CATALOG_IMAGES, PurePosixPath("1/NGC1_POSS.jpg")
    )
    adopted = tmp_path / "gcroots" / shard / "1"
    adopted.mkdir(parents=True)
    (adopted / "NGC1_POSS.jpg").write_bytes(b"adopted")
    (tmp_path / "old" / "1").mkdir(parents=True)
    (tmp_path / "old" / "1" / "NGC1_POSS.jpg").write_bytes(b"old")
    monkeypatch.setattr(data_packs, "ADOPTED_ROOT_DIR", tmp_path / "gcroots")
    monkeypatch.setattr(cat_images, "BASE_IMAGE_PATH", str(tmp_path / "old"))
    monkeypatch.setattr(data_packs, "pack_root", lambda *args, **kwargs: None)
    cat_images.catalog_pack_root.clear()
    try:
        image = cat_images.resolve_image_name(_object(), "POSS")
    finally:
        cat_images.catalog_pack_root.clear()
    assert image == str(adopted / "NGC1_POSS.jpg")


def test_old_folder_without_a_pack(monkeypatch, tmp_path):
    (tmp_path / "1").mkdir()
    (tmp_path / "1" / "NGC1_POSS.jpg").write_bytes(b"old")
    monkeypatch.setattr(cat_images, "BASE_IMAGE_PATH", str(tmp_path))
    monkeypatch.setattr(data_packs, "pack_root", lambda *args, **kwargs: None)
    cat_images.catalog_pack_root.clear()
    try:
        image = cat_images.resolve_image_name(_object(), "POSS")
    finally:
        cat_images.catalog_pack_root.clear()
    assert image == f"{tmp_path}/1/NGC1_POSS.jpg"


def test_pack_root_is_read_again_after_the_time_limit(monkeypatch):
    calls = []

    def pack_root(*args, **kwargs):
        calls.append(1)
        return None

    now = [100.0]
    monkeypatch.setattr(data_packs, "pack_root", pack_root)
    monkeypatch.setattr(
        data_packs,
        "load_pack_list",
        lambda *_a, **_k: (_ for _ in ()).throw(
            AssertionError("must not reparse packs.json")
        ),
    )
    cache = data_packs.PackRootCache(
        data_packs.CATALOG_IMAGES.name, clock=lambda: now[0]
    )
    cache.get()
    cache.get()
    assert len(calls) == 1
    now[0] += data_packs.PACK_ROOT_CHECK_SECONDS
    cache.get()
    assert len(calls) == 2


# ------------------------------------------------------------ No image screen


def test_no_image_lines():
    assert ui_packs.no_image_lines(None, SQUARE, RIGHT) == [
        "No image",
        "Hold [S] then [R]:",
        "Data packs",
    ]


@pytest.mark.parametrize(
    "state",
    [
        data_packs.QUEUED,
        data_packs.ADOPTING,
        data_packs.CHECKING,
        data_packs.DOWNLOADING,
        data_packs.INSTALLING,
    ],
)
def test_no_image_lines_during_a_download(state):
    entry = {"state": state, "done": 37, "total": 100, "unit": "bytes"}
    assert ui_packs.no_image_lines(entry, SQUARE, RIGHT) == ["Downloading 37%"]


def test_no_image_lines_without_a_total():
    entry = {"state": data_packs.QUEUED, "done": 0, "total": 0}
    assert ui_packs.no_image_lines(entry, SQUARE, RIGHT) == ["Downloading"]


@pytest.mark.parametrize(
    "state", [data_packs.OFF, data_packs.FAILED, data_packs.NEEDS_SPACE]
)
def test_no_image_lines_without_a_download(state):
    entry = {"state": state, "done": 1, "total": 2, "error": "offline"}
    assert ui_packs.no_image_lines(entry, SQUARE, RIGHT)[0] == "No image"


def test_no_image_lines_with_the_pack_installed():
    entry = {"state": data_packs.INSTALLED, "done": 2, "total": 2}
    assert ui_packs.no_image_lines(entry, SQUARE, RIGHT) == ["No image"]


@pytest.mark.parametrize(
    "entry", [None, {"state": data_packs.OFF}, {"state": data_packs.FAILED}]
)
def test_no_image_lines_with_the_pack_folder_present(entry):
    lines = ui_packs.no_image_lines(entry, SQUARE, RIGHT, installed=True)
    assert lines == ["No image"]


def test_no_image_lines_shows_an_update_of_an_installed_pack():
    entry = {"state": data_packs.DOWNLOADING, "done": 1, "total": 4}
    lines = ui_packs.no_image_lines(entry, SQUARE, RIGHT, installed=True)
    assert lines == ["Downloading 25%"]


# ------------------------------------------------------------ object details


def _details(monkeypatch, entry, pack_root):
    """A UIObjectDetails reduced to the state of the image view."""
    monkeypatch.setattr(object_details, "catalog_images_status", lambda: entry)
    monkeypatch.setattr(cat_images, "resolve_image_name", lambda obj, source: "")
    monkeypatch.setattr(
        cat_images, "catalog_pack_root", SimpleNamespace(get=lambda: pack_root)
    )
    monkeypatch.setattr(cat_images, "get_display_image", lambda *a, **kw: None)
    equipment = SimpleNamespace(
        calc_magnification=lambda: 1.0,
        active_telescope_image_orientation=lambda: (False, False),
        active_eyepiece="eyepiece",
        calc_tfov=lambda: 1.0,
    )
    details = object_details.UIObjectDetails.__new__(object_details.UIObjectDetails)
    details.object = SimpleNamespace()
    details.snapshot = SimpleNamespace(solution=lambda: None)
    details.config_object = SimpleNamespace(
        equipment=equipment, get_option=lambda key, default=None: default
    )
    details.display_class = None
    details.object_display_mode = object_details.DM_POSS
    details._load_image()
    return details


def _poll(monkeypatch, details):
    """Run one poll a second after the last check. True if it read the status."""
    reads = []
    monkeypatch.setattr(
        object_details, "catalog_images_status", lambda: reads.append(1)
    )
    details._image_checked -= 2.0
    details._refresh_missing_image()
    return bool(reads)


def test_object_details_stops_polling_when_the_pack_has_no_image(monkeypatch, tmp_path):
    details = _details(monkeypatch, {"state": data_packs.INSTALLED}, tmp_path)
    assert details._no_image_lines == ["No image"]
    assert not _poll(monkeypatch, details)


def test_object_details_polls_without_the_pack(monkeypatch):
    details = _details(monkeypatch, None, None)
    assert details._no_image_lines[0] == "No image"
    assert len(details._no_image_lines) == 3
    assert _poll(monkeypatch, details)


def test_object_details_polls_during_an_update_of_the_pack(monkeypatch, tmp_path):
    entry = {"state": data_packs.DOWNLOADING, "done": 1, "total": 4}
    details = _details(monkeypatch, entry, tmp_path)
    assert details._no_image_lines == ["Downloading 25%"]
    assert _poll(monkeypatch, details)


def test_status_is_read_at_most_once_per_second(monkeypatch, tmp_path):
    status_file = tmp_path / "status.json"
    data_packs.write_json(status_file, {"catalog-images": {"state": "queued"}})
    monkeypatch.setattr(data_packs, "STATUS_FILE", status_file)
    now = [10.0]
    reader = ui_packs.StatusReader(clock=lambda: now[0])
    assert reader.status()["catalog-images"]["state"] == "queued"
    data_packs.write_json(status_file, {"catalog-images": {"state": "installed"}})
    now[0] += 0.5
    assert reader.status()["catalog-images"]["state"] == "queued"
    now[0] += 0.5
    assert reader.status()["catalog-images"]["state"] == "installed"


# ------------------------------------------------------------ Data packs screen


def test_format_size():
    assert ui_packs.format_size(SIZE) == "4.0 GB"
    assert ui_packs.format_size(int(1.25 * GB)) == "1.2 GB"
    assert ui_packs.format_size(50 * 1024 * 1024) == "50 MB"


def test_not_installed_offers_download():
    view = _view()
    assert view.state == "Not installed"
    assert view.actions == (ui_packs.DOWNLOAD,)


def test_needs_space_before_download():
    view = _view(free=SIZE - 1)
    assert view.state == "Needs 4.0 GB"
    assert view.actions == ()


def test_download_progress():
    entry = {"state": data_packs.DOWNLOADING, "done": 37, "total": 100}
    view = _view(entry, selected=True)
    assert view.state == "37% of 4.0 GB"
    assert view.actions == (ui_packs.DELETE,)
    assert view.question == "Stops the download."


def test_download_progress_in_paths():
    entry = {"state": data_packs.CHECKING, "done": 1, "total": 4, "unit": "paths"}
    assert _view(entry, selected=True).state == "25% of 4.0 GB"


def test_installed():
    view = _view({"state": data_packs.INSTALLED}, selected=True, installed=True)
    assert view.state == "Installed"
    assert view.actions == (ui_packs.DELETE,)
    assert view.question == ui_packs.delete_question(SIZE)


def test_installed_without_a_status():
    assert _view(installed=True, free=0).state == "Installed"


def test_update_pending_shows_update_action_and_keeps_installed_mark():
    view = _view(installed=True, update_pending=True, free=0)
    assert view.state == "Update pending"
    assert view.actions == (ui_packs.UPDATE, ui_packs.DELETE)
    assert view.mark == ui_packs.MARK_INSTALLED
    assert view.question == ui_packs.delete_question(SIZE)


def test_incompatible_pack_shows_update_needed_without_installed_mark():
    view = _view(installed=False, incompatible=True, free=0)
    assert view.state == "Update needed"
    assert view.actions == (ui_packs.UPDATE, ui_packs.DELETE)
    assert view.mark == ui_packs.MARK_NONE
    assert view.question == ui_packs.delete_question(SIZE)


def test_requested_update_on_installed_pack_shows_starting():
    view = _view(
        {"state": data_packs.INSTALLED},
        selected=True,
        requested=True,
        installed=True,
        update_pending=True,
    )
    assert view.state == "Starting"
    assert view.actions == (ui_packs.DELETE,)
    assert view.question == ui_packs.delete_question(SIZE)
    assert view.mark == ui_packs.MARK_BUSY


def test_read_pack_state_detects_update_pending_and_incompatible(monkeypatch, tmp_path):
    store_old = tmp_path / "store" / "old"
    store_new = tmp_path / "store" / "new"
    store_old.mkdir(parents=True)
    store_new.mkdir(parents=True)
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    (profiles / "catalog-images").symlink_to(store_old)

    pack_list_file = tmp_path / "packs.json"
    data_packs.write_json(
        pack_list_file,
        {
            "packs": [
                {
                    "name": "catalog-images",
                    "formatVersion": data_packs.CATALOG_IMAGES.format_version,
                    "storePath": str(store_new),
                    "bytes": SIZE,
                    "narSize": SIZE,
                    "inFullImage": False,
                    "shards": [],
                }
            ]
        },
    )
    monkeypatch.setattr(data_packs, "PACK_LIST_FILE", pack_list_file)
    monkeypatch.setattr(data_packs, "PROFILE_DIR", profiles)
    for name in ("STATUS_FILE", "SELECTION_FILE", "SELECTION_REQUEST_FILE"):
        monkeypatch.setattr(data_packs, name, tmp_path / f"{name}.json")

    # Compatible old version -> usable, update_pending=True, incompatible=False.
    data_packs.write_json(
        store_old / data_packs.PACK_META_FILE,
        {
            "name": "catalog-images",
            "formatVersion": data_packs.CATALOG_IMAGES.format_version,
        },
    )
    state = ui_packs.read_pack_state()
    assert state.installed == {"catalog-images": True}
    assert state.update_pending == {"catalog-images": True}
    assert state.incompatible == {"catalog-images": False}

    # Incompatible old version -> not usable, incompatible=True.
    data_packs.write_json(
        store_old / data_packs.PACK_META_FILE,
        {
            "name": "catalog-images",
            "formatVersion": data_packs.CATALOG_IMAGES.format_version + 1,
        },
    )
    state = ui_packs.read_pack_state()
    assert state.installed == {"catalog-images": False}
    assert state.update_pending == {"catalog-images": False}
    assert state.incompatible == {"catalog-images": True}


def test_needs_space_from_the_service():
    entry = {"state": data_packs.NEEDS_SPACE, "done": GB, "total": int(4.2 * GB)}
    view = _view(entry, selected=True)
    assert view.state == "Needs 4.2 GB"
    assert view.actions == (ui_packs.RETRY, ui_packs.DELETE)


def test_failed():
    entry = {"state": data_packs.FAILED, "done": 0, "total": 0, "error": "offline"}
    view = _view(entry, selected=True)
    assert view.state == "Failed: offline"
    assert view.actions == (ui_packs.RETRY, ui_packs.DELETE)


def test_failed_update_of_an_installed_pack_asks_before_delete():
    entry = {"state": data_packs.FAILED, "error": "offline"}
    view = _view(entry, selected=True, installed=True)
    assert view.question == ui_packs.delete_question(SIZE)


def test_requested_on_shows_starting():
    view = _view({"state": data_packs.OFF}, requested=True)
    assert view.state == "Starting"
    assert view.actions == (ui_packs.DELETE,)


def test_requested_delete_shows_deleting():
    view = _view({"state": data_packs.INSTALLED}, selected=True, requested=False)
    assert view.state == "Deleting"
    assert view.actions == ()


def test_state_removing_shows_deleting():
    assert _view({"state": data_packs.REMOVING}, installed=True).state == "Deleting"


@pytest.mark.parametrize(
    "kwargs, mark",
    [
        ({}, ui_packs.MARK_NONE),
        ({"free": 0}, ui_packs.MARK_NONE),
        ({"installed": True}, ui_packs.MARK_INSTALLED),
        (
            {"entry": {"state": data_packs.DOWNLOADING}, "selected": True},
            ui_packs.MARK_BUSY,
        ),
        ({"requested": True}, ui_packs.MARK_BUSY),
        (
            {"entry": {"state": data_packs.REMOVING}, "installed": True},
            ui_packs.MARK_BUSY,
        ),
        (
            {"entry": {"state": data_packs.FAILED}, "selected": True},
            ui_packs.MARK_NONE,
        ),
        (
            {"entry": {"state": data_packs.NEEDS_SPACE}, "selected": True},
            ui_packs.MARK_NONE,
        ),
    ],
)
def test_mark_in_the_list(kwargs, mark):
    assert _view(**kwargs).mark == mark


def test_delete_question():
    question = ui_packs.delete_question(SIZE).replace("\u00a0", " ")
    assert question == "Frees 4.0 GB. To use it again, download 4.0 GB."


def test_pack_title():
    assert ui_packs.pack_title("catalog-images") == "Catalog images"
    assert ui_packs.pack_title("other") == "other"


def test_no_pack_list(monkeypatch, tmp_path):
    for name in (
        "PACK_LIST_FILE",
        "STATUS_FILE",
        "SELECTION_FILE",
        "SELECTION_REQUEST_FILE",
    ):
        monkeypatch.setattr(data_packs, name, tmp_path / f"{name}.json")
    state = ui_packs.read_pack_state()
    assert state.packs == []
    assert state.free > 0


def test_wrap_to_width():
    assert wrap_to_width("Hold a then b: Data packs", len, 14) == [
        "Hold a then b:",
        "Data packs",
    ]
    assert wrap_to_width("Downloading", len, 4) == ["Downloading"]
    assert wrap_to_width("", len, 4) == []
    assert wrap_to_width("Frees 4.0\u00a0GB.", len, 8) == ["Frees", "4.0\u00a0GB."]


def test_data_packs_screen_has_a_label():
    from PiFinder.ui.menu_manager import find_menu_by_label

    item = find_menu_by_label("data_packs")
    assert item is not None
    assert item["class"] is ui_packs.UIDataPacks


# ------------------------------------------------------------ keys


class _Screen(ui_packs.UIDataPacks):
    """UIDataPacks without a display: only the phases and the requests."""

    def __init__(self, state):  # noqa: D107 - no UIModule setup
        self._state = state
        self._read_at = None
        self._index = 0
        self._phase = "list"
        self._pack_name = None
        self._action_index = 0
        self._confirm_index = 0
        self.requests = []

    def _request(self, name, on):
        self.requests.append((name, on))


def _screen(**kwargs):
    state = ui_packs.PackState(packs=[_pack()], free=SIZE, **kwargs)
    return _Screen(state)


def test_right_opens_the_pack_and_downloads():
    screen = _screen()
    screen.key_right()
    assert screen._phase == "pack"
    assert screen.requests == []
    screen.key_right()
    assert screen.requests == [("catalog-images", True)]
    assert screen._phase == "pack"


def test_delete_asks_and_the_focus_starts_on_cancel():
    screen = _screen(installed={"catalog-images": True})
    screen.key_right()
    screen.key_right()
    assert screen._phase == "confirm"
    screen.key_right()
    assert screen.requests == []
    assert screen._phase == "pack"
    screen.key_right()
    screen.key_up()
    screen.key_right()
    assert screen.requests == [("catalog-images", False)]


def test_right_triggers_update_when_update_pending():
    screen = _screen(
        installed={"catalog-images": True},
        update_pending={"catalog-images": True},
    )
    screen.key_right()
    assert screen._phase == "pack"
    screen.key_right()
    assert screen.requests == [("catalog-images", True)]


def test_left_goes_back_one_screen():
    screen = _screen(installed={"catalog-images": True})
    screen.key_right()
    screen.key_right()
    assert screen.key_left() is False
    assert screen._phase == "pack"
    assert screen.key_left() is False
    assert screen._phase == "list"
    assert screen.key_left() is True
