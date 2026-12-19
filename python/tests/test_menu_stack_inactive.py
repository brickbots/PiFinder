"""Unit tests for the inactive() calls that MenuManager makes when screens
leave the stack. A screen restores what it changed (a camera exposure, for
example) in inactive(), so each removed screen must get the call."""

from unittest.mock import MagicMock

import pytest

from PiFinder.ui.menu_manager import MenuManager

pytestmark = pytest.mark.unit


def _menu_manager(depth: int) -> MenuManager:
    """A MenuManager with ``depth`` stub screens and no display."""
    menu_manager = MenuManager.__new__(MenuManager)
    menu_manager.stack = [
        MagicMock(name=f"screen{i}", holds_arrows=False) for i in range(depth)
    ]
    menu_manager.help_images = None
    menu_manager.marking_menu_stack = []
    menu_manager.config_object = MagicMock()
    menu_manager.config_object.get_option.return_value = 0
    menu_manager._stack_anim_counter = 0
    return menu_manager


def test_long_left_calls_inactive_on_each_removed_screen():
    menu_manager = _menu_manager(4)
    root, below, middle, top = menu_manager.stack
    order = []
    for screen in (below, middle, top):
        screen.inactive.side_effect = lambda screen=screen: order.append(screen)

    menu_manager.key_long_left()

    assert order == [top, middle, below]
    assert menu_manager.stack == [root]
    root.inactive.assert_not_called()
    root.active.assert_called_once()


def test_left_calls_inactive_one_time():
    menu_manager = _menu_manager(2)
    root, top = menu_manager.stack
    top.key_left.return_value = True

    menu_manager.key_left()

    top.inactive.assert_called_once()
    assert menu_manager.stack == [root]


def test_left_that_the_screen_refuses_keeps_the_screen_active():
    menu_manager = _menu_manager(2)
    top = menu_manager.stack[-1]
    top.key_left.return_value = False

    menu_manager.key_left()

    top.inactive.assert_not_called()
    assert len(menu_manager.stack) == 2
