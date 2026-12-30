"""
The object list keeps the sort order the user chose. A new list opens in it,
also after a restart, and Nearest stays chosen while there is no solve. A
catalog with a sort order of its own (satellites) opens in that order.
"""

from types import SimpleNamespace

import pytest

# Installs the ``_()`` gettext builtin that PiFinder.ui modules rely on.
import PiFinder.i18n  # noqa: F401
from PiFinder.composite_object import CompositeObject
from PiFinder.object_sequence import ObjectSequence
from PiFinder.ui.object_list import (
    SORT_ORDER_OPTION,
    SortOrder,
    UIObjectList,
    _saved_sort_order,
)

pytestmark = pytest.mark.unit


class FakeConfig:
    def __init__(self, options=None):
        self.options = dict(options or {})
        self.writes = 0

    def get_option(self, option, default=None):
        return self.options.get(option, default)

    def set_option(self, option, value):
        self.options[option] = value
        self.writes += 1


def _object_list(config, has_pointing=False, catalog_code=None):
    module = object.__new__(UIObjectList)
    module.config_object = config
    module.item_definition = (
        {"objects": "catalog", "value": catalog_code} if catalog_code else {}
    )
    module.catalogs = SimpleNamespace(
        catalog_filter=None, get_catalog_by_code=lambda code: None
    )
    module.current_sort = module._open_sort()
    module._menu_items = ObjectSequence.from_objects(
        [
            CompositeObject(object_id=1, sequence=1, ra=30.0),
            CompositeObject(object_id=2, sequence=2, ra=10.0),
        ]
    )
    module._menu_items_sorted = module._menu_items
    module._current_item_index = 1
    module.nearby = SimpleNamespace(set_items=lambda items: None)
    module._nearby_index_key = object()
    module.snapshot = SimpleNamespace(
        solution=lambda: SimpleNamespace(has_pointing=lambda: has_pointing)
    )
    module.messages = []
    module.message = lambda text, timeout=2: module.messages.append(text)
    module.update = lambda *args, **kwargs: None
    return module


def _choose(module, sort_order):
    marking_menu = SimpleNamespace(select_none=lambda: None)
    menu_item = SimpleNamespace(value=sort_order, selected=False)
    assert module.mm_change_sort(marking_menu, menu_item)


def test_a_list_opens_in_catalog_order_with_no_saved_choice():
    assert _saved_sort_order(FakeConfig()) == SortOrder.CATALOG_SEQUENCE
    assert _object_list(FakeConfig()).current_sort == SortOrder.CATALOG_SEQUENCE


def test_an_unknown_saved_value_opens_in_catalog_order():
    config = FakeConfig({SORT_ORDER_OPTION: "SIZE"})
    assert _saved_sort_order(config) == SortOrder.CATALOG_SEQUENCE


def test_the_chosen_sort_is_saved_for_the_next_list():
    config = FakeConfig()
    _choose(_object_list(config), SortOrder.NEAREST)
    assert config.options[SORT_ORDER_OPTION] == "NEAREST"

    next_list = _object_list(config)
    assert next_list.current_sort == SortOrder.NEAREST

    _choose(next_list, SortOrder.CATALOG_SEQUENCE)
    assert _object_list(config).current_sort == SortOrder.CATALOG_SEQUENCE


def test_the_same_choice_again_does_not_write_the_config():
    config = FakeConfig({SORT_ORDER_OPTION: "NEAREST"})
    _choose(_object_list(config), SortOrder.NEAREST)
    assert config.writes == 0


def test_a_saved_order_that_the_sort_menu_does_not_have_opens_in_catalog_order():
    # The Sort menu of the asteroid list has OPP in place of RA.
    config = FakeConfig({SORT_ORDER_OPTION: "RA"})
    assert _object_list(config).current_sort == SortOrder.RA
    assert (
        _object_list(config, catalog_code="MP").current_sort
        == SortOrder.CATALOG_SEQUENCE
    )


def test_a_catalog_sort_order_comes_before_the_saved_choice():
    config = FakeConfig({SORT_ORDER_OPTION: "NEAREST"})
    satellites = _object_list(config, catalog_code="SA")
    assert satellites.current_sort == SortOrder.NEXT_PASS

    # A choice in such a list is not kept for the next list.
    _choose(satellites, SortOrder.BRIGHTEST)
    assert satellites.current_sort == SortOrder.BRIGHTEST
    assert config.options[SORT_ORDER_OPTION] == "NEAREST"
    assert config.writes == 0


def test_nearest_without_a_solve_stays_chosen_and_shows_catalog_order():
    config = FakeConfig()
    module = _object_list(config)
    _choose(module, SortOrder.NEAREST)

    assert module.current_sort == SortOrder.NEAREST
    assert config.options[SORT_ORDER_OPTION] == "NEAREST"
    assert [obj.sequence for obj in module._menu_items_sorted] == [1, 2]
    assert module._current_item_index == 0
    assert _("No Solve Yet") in module.messages


def test_a_list_that_opens_in_nearest_without_a_solve_shows_no_popup():
    module = _object_list(FakeConfig({SORT_ORDER_OPTION: "NEAREST"}))
    module.sort()

    assert module.current_sort == SortOrder.NEAREST
    assert [obj.sequence for obj in module._menu_items_sorted] == [1, 2]
    assert module.messages == []
