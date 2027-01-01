"""The Mount menu of the Equipment screen, and the one Mount Type setting."""

import json
import queue

import pytest
from PIL import Image

import PiFinder.i18n  # noqa: F401
from PiFinder import config
from PiFinder.displays import get_display
from PiFinder.mount_client.settings import MountSettings
from PiFinder.server import replace_telescope, telescope_from_form
from PiFinder.state import SharedStateObj, UIState
from PiFinder.ui import menu_marks, menu_structure
from PiFinder.ui.equipment import UIEquipment
from PiFinder.ui.menu_manager import dyn_menu_equipment, find_menu_by_label
from PiFinder.ui.object_details import UIObjectDetails
from PiFinder.ui.object_list import UIObjectList
from PiFinder.ui.text_menu import UITextMenu

pytestmark = pytest.mark.unit


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setattr(config.utils, "data_dir", tmp_path)
    return config.Config()


def _screen(cls, item, cfg, resolution="headless"):
    display = get_display(resolution)
    queues = {"mountcontrol": queue.Queue()}
    state = SharedStateObj()
    state.set_ui_state(UIState())
    screen = cls(
        display,
        Image.new("RGB", (512, 512)),
        state,
        queues,
        cfg,
        None,
        item_definition=item,
    )
    screen.jumps = []
    screen.jump_to_label = screen.jumps.append
    screen.messages = []
    screen.message = lambda text, *args, **kwargs: screen.messages.append(text)
    screen.opened = []
    screen.add_to_stack = screen.opened.append
    return screen


def _old_file(tmp_path, **settings):
    (tmp_path / "config.json").write_text(json.dumps(settings))
    return config.Config()


# One Mount Type


@pytest.mark.parametrize(
    "push_to, old_setup, mount_type, setup",
    [
        ("Alt/Az", "equatorial", "EQ", "equatorial"),
        ("EQ", "altaz", "Alt/Az", "altaz"),
        ("EQ", "", "EQ", ""),
        ("Alt/Az", "", "Alt/Az", ""),
    ],
)
def test_an_old_file_keeps_the_answer(
    cfg, tmp_path, push_to, old_setup, mount_type, setup
):
    cfg = _old_file(tmp_path, mount_type=push_to, mount_control_setup=old_setup)
    assert cfg.get_option("mount_type") == mount_type
    assert MountSettings.from_config(cfg).setup == setup


def test_the_old_answer_does_not_come_back(cfg, tmp_path):
    cfg = _old_file(tmp_path, mount_type="Alt/Az", mount_control_setup="altaz")
    cfg.set_option("mount_type", "EQ")
    for read in (cfg, config.Config()):
        assert read.get_option("mount_type") == "EQ"
        assert MountSettings.from_config(read).setup == "equatorial"
    saved = json.loads((tmp_path / "config.json").read_text())
    assert "mount_control_setup" not in saved


def test_a_new_mount_type_applies_without_a_restart(cfg):
    menu = _screen(UITextMenu, find_menu_by_label("mount_type"), cfg)
    menu.key_down()
    menu.key_right()
    assert cfg.get_option("mount_type") == "EQ"
    sent = menu.command_queues["mountcontrol"]
    assert sent.get_nowait() == {"type": "reload_config"}
    # The answer is there before the user turns Mount Control on.
    cfg.set_option("mount_control", True)
    cfg.set_option("mount_control_model", "SAL-33")
    assert not MountSettings.from_config(cfg).type_missing


def test_the_question_has_no_check_mark(cfg):
    item = find_menu_by_label("mount_type")
    assert _screen(UITextMenu, item, cfg)._selected_values == ["Alt/Az"]
    cfg.set_option("mount_control", True)
    cfg.set_option("mount_control_model", "SAL-33")
    menu = _screen(UITextMenu, item, cfg)
    assert menu._selected_values == []
    assert menu_marks.mark_of(item, menu) == menu_marks.SELECT
    menu.update()
    # RIGHT on the value of Push-To is an answer too.
    menu.key_right()
    assert menu._selected_values == ["Alt/Az"]
    assert MountSettings.from_config(cfg).setup == "altaz"


# The menu


def test_the_settings_wait_for_mount_control(cfg):
    menu = _screen(UITextMenu, menu_structure.mount_menu, cfg)
    names = [item["name"] for item in menu.item_definition["items"]]
    assert names[:2] == ["Mount Type", "Mount Control"]
    for index, item in enumerate(menu.item_definition["items"]):
        menu._current_item_index = index
        menu.messages.clear()
        menu.opened.clear()
        menu.key_right()
        if index < 2:
            assert menu.opened == [item] and not menu.messages
        else:
            assert menu_marks.mark_of(item, menu) == menu_marks.NOT_USED
            assert menu.messages == ["Turn on\nMount Control\nfirst"]
            assert not menu.opened
    cfg.set_option("mount_control", True)
    for item in menu.item_definition["items"]:
        assert menu_marks.mark_of(item, menu) != menu_marks.NOT_USED


@pytest.mark.parametrize("cls", [UIObjectList, UIObjectDetails])
def test_an_open_object_screen_gets_the_new_mount_type(cfg, cls):
    screen = cls.__new__(cls)
    screen.config_object = cfg
    for mount_type in ("EQ", "Alt/Az"):
        cfg.set_option("mount_type", mount_type)
        assert screen.mount_type == mount_type


def test_there_is_one_place_for_the_mount_type():
    options = []

    def walk(item):
        options.append(item.get("config_option"))
        for child in item.get("items", []):
            walk(child)

    walk(menu_structure.pifinder_menu)
    assert options.count("mount_type") == 1


# The Equipment screen


def test_equipment_opens_the_three_menus(cfg):
    dyn_menu_equipment(cfg)
    screen = _screen(UIEquipment, find_menu_by_label("equipment"), cfg)
    for _press in range(4):
        screen.key_right()
        screen.key_down()
    assert screen.jumps[:3] == ["select_telescope", "select_eyepiece", "mount_settings"]
    assert all(find_menu_by_label(label) for label in screen.jumps)
    for _press in range(4):
        screen.key_up()
    assert screen.menu_index == 0


def test_equipment_shows_the_mount(cfg):
    screen = _screen(UIEquipment, {"name": "Equipment"}, cfg)
    assert screen._info_lines()[-1] == "Alt/Az"
    cfg.set_option("mount_type", "EQ")
    assert screen._info_lines()[-1] == "Equatorial"
    cfg.set_option("mount_control", True)
    assert screen._info_lines()[-1] == "EQ, control on"
    cfg.set_option("mount_control_model", "SAL-33")
    assert screen._info_lines()[-1] == "Mount Type?"
    screen.update()


def test_equipment_without_a_telescope(cfg):
    cfg.equipment.active_telescope_index = None
    screen = _screen(UIEquipment, {"name": "Equipment"}, cfg)
    assert len(screen._info_lines()) == 3
    screen.update()


@pytest.mark.parametrize("name", ["headless", "headless_176", "headless_320"])
def test_the_equipment_lines_do_not_overlap(cfg, name):
    from PiFinder.ui.layout import rows_below_titlebar

    screen = _screen(UIEquipment, {"name": "Equipment"}, cfg, name)
    rows = rows_below_titlebar(screen.display_class, gap=2).rows
    last = rows[len(screen._info_lines()) - 1] + screen.fonts.base.height
    options = len(screen.OPTIONS) * (screen.fonts.bold.height + 2) + 2
    assert last <= screen.display_class.resY - options


def test_an_edit_keeps_the_unused_type_of_a_telescope(cfg):
    cfg.equipment.telescopes[0].mount_type = "equatorial"
    form = {"name": "C11", "aperture": "280", "focal_length_mm": "2800"}
    replace_telescope(cfg.equipment, 0, telescope_from_form(form))
    assert cfg.equipment.telescopes[0].name == "C11"
    assert cfg.equipment.telescopes[0].mount_type == "equatorial"
