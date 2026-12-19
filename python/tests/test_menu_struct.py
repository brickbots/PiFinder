import pytest

import PiFinder.i18n  # noqa: F401
from PiFinder.mount_client import settings as mount_settings
from PiFinder.ui import callbacks, menu_structure


@pytest.mark.smoke
def test_menu_valid():
    assert type(menu_structure.pifinder_menu) is dict


@pytest.mark.smoke
def test_important_top_level_menu_entries_exist():
    """Test that important top-level menu entries exist."""
    menu = menu_structure.pifinder_menu
    menu_items = menu["items"]

    menu_names = [item["name"] for item in menu_items]

    assert "Start" in menu_names
    assert "Chart" in menu_names
    assert "Objects" in menu_names


@pytest.mark.smoke
def test_important_catalog_entries_exist():
    """Test that important catalog entries exist under Objects menu."""
    menu = menu_structure.pifinder_menu

    objects_menu = None
    for item in menu["items"]:
        if item["name"] == "Objects":
            objects_menu = item
            break

    assert objects_menu is not None, "Objects menu not found"

    by_catalog_menu = None
    for item in objects_menu["items"]:
        if item["name"] == "By Catalog":
            by_catalog_menu = item
            break

    assert by_catalog_menu is not None, "By Catalog menu not found"

    catalog_names = [item["name"] for item in by_catalog_menu["items"]]

    assert catalog_names == [
        "Messier",
        "NGC",
        "Planets",
        "DSO...",
        "Stars...",
        "Small bodies...",
        "Satellites...",
    ]
    submenus = {item["name"]: item for item in by_catalog_menu["items"]}
    small_bodies = submenus["Small bodies..."]["items"]
    assert [(i["name"], i["value"]) for i in small_bodies] == [
        ("Comets", "CM"),
        ("Asteroids", "MP"),
    ]
    satellite_items = submenus["Satellites..."]["items"]
    assert [i["name"] for i in satellite_items] == ["Satellites", "Sat groups"]
    assert satellite_items[0]["value"] == "SA"
    # "Update now" is the first item of Sat groups.
    update_now = satellite_items[1]["items"][0]
    assert update_now["name"] == "Update now"
    assert callable(update_now["callback"])
    values = {i.get("value") for i in by_catalog_menu["items"]}
    assert {"M", "NGC", "PL"} <= values

    stars_menu = None
    for item in by_catalog_menu["items"]:
        if item["name"] == "Stars...":
            stars_menu = item
            break

    assert stars_menu is not None, "Stars menu not found"

    star_catalog_names = [item["name"] for item in stars_menu["items"]]

    assert "SAC Doubles" in star_catalog_names
    assert "RASC Doubles" in star_catalog_names


@pytest.mark.smoke
def test_status_and_restart_menu_entries_exist():
    """Test that Status and Restart menu entries exist."""
    menu = menu_structure.pifinder_menu

    tools_menu = None
    for item in menu["items"]:
        if item["name"] == "Tools":
            tools_menu = item
            break

    assert tools_menu is not None, "Tools menu not found"

    tools_menu_names = [item["name"] for item in tools_menu["items"]]

    assert "Status" in tools_menu_names

    power_menu = None
    for item in tools_menu["items"]:
        if item["name"] == "Power":
            power_menu = item
            break

    assert power_menu is not None, "Power menu not found"

    power_menu_names = [item["name"] for item in power_menu["items"]]

    assert "Restart" in power_menu_names


@pytest.mark.smoke
def test_mount_control_menu_has_the_max_wait_setting():
    """Tools > Experimental > Mount Control > Max wait sets the longest wait
    of a satellite follow at its meet point."""
    menu = menu_structure.pifinder_menu
    for name in ("Tools", "Experimental", "Mount Control"):
        menu = next(item for item in menu["items"] if item["name"] == name)
    names = [item["name"] for item in menu["items"]]
    assert names.index("Max wait") == names.index("Track Rate") + 1
    max_wait = menu["items"][names.index("Max wait")]
    assert max_wait["config_option"] == mount_settings.MAX_WAIT_OPTION
    assert [(i["name"], i["value"]) for i in max_wait["items"]] == [
        ("15 min", 15),
        ("30 min", 30),
        ("1 h", 60),
        ("2 h", 120),
    ]
    assert tuple(i["value"] for i in max_wait["items"]) == (
        mount_settings.MAX_WAIT_CHOICES_MIN
    )
    assert max_wait["post_callback"] is callbacks.mount_settings_changed
