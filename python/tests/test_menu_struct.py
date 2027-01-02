import pytest

import PiFinder.i18n  # noqa: F401
from PiFinder.ui import menu_structure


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

    assert "Planets" in catalog_names
    assert "Comets" in catalog_names
    assert "NGC" in catalog_names
    assert "Messier" in catalog_names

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


def _find_item(items, predicate):
    """Depth-first search of a menu tree for the first item matching predicate."""
    for item in items:
        if predicate(item):
            return item
        found = _find_item(item.get("items", []), predicate)
        if found is not None:
            return found
    return None


def _catalog_entries(menu, group=()):
    """Flatten a catalog menu into (group path, name, catalog code) tuples.

    Sub-menus such as "DSO..." and "Stars..." become part of the group path,
    so the comparison also checks that each catalog sits in the same group.
    """
    entries = []
    for item in menu["items"]:
        if "items" in item:
            entries.extend(_catalog_entries(item, group + (item["name"],)))
        elif "value" in item:
            entries.append((group, item["name"], item["value"]))
    return entries


@pytest.mark.smoke
def test_catalog_filter_matches_by_catalog_menu():
    """Every catalog in Objects > By Catalog is also in Set Filters > Catalogs.

    The two menus are maintained by hand. When a catalog is added to one and
    not the other, it can be browsed but not filtered (or the other way round).
    Both menus must list the same catalogs, with the same names, in the same
    groups and order.
    """
    menu_items = menu_structure.pifinder_menu["items"]

    by_catalog = _find_item(menu_items, lambda i: i.get("name") == "By Catalog")
    assert by_catalog is not None, "Objects > By Catalog menu not found"

    catalog_filter = _find_item(
        menu_items,
        lambda i: i.get("config_option") == "filter.selected_catalogs" and "items" in i,
    )
    assert catalog_filter is not None, "Set Filters > Catalogs menu not found"

    browse_entries = _catalog_entries(by_catalog)
    filter_entries = _catalog_entries(catalog_filter)

    assert browse_entries, "By Catalog menu lists no catalogs"
    assert filter_entries == browse_entries
