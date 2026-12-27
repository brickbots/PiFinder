"""Unit tests for the inactive() calls that MenuManager makes when screens
leave the stack. A screen restores what it changed (a camera exposure, for
example) in inactive(), so each removed screen must get the call."""

from unittest.mock import MagicMock

import pytest

from PiFinder.ui.menu_manager import MAX_SCREENS, MenuManager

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
    menu_manager._stack_anim_end = 0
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


def test_a_new_screen_ends_the_arrow_hold_of_the_screen_below():
    """The release of a held arrow goes to the top screen. A screen that
    comes on top during the hold must not leave the hold of the screen
    below open: that screen would keep a mount moving."""
    menu_manager = _menu_manager(2)
    for name in (
        "display_class",
        "camera_image",
        "shared_state",
        "command_queues",
        "catalogs",
    ):
        setattr(menu_manager, name, MagicMock())
    below = menu_manager.stack[-1]
    new_screen = MagicMock(name="new", holds_arrows=False)

    menu_manager.add_to_stack({"class": MagicMock(return_value=new_screen)})

    below.arrow_hold_end.assert_called_once()
    below.inactive.assert_called_once()
    assert menu_manager.stack[-1] is new_screen
    menu_manager.arrow_hold_end()
    new_screen.arrow_hold_end.assert_called_once()


def test_a_full_stack_drops_the_oldest_screen_above_the_main_menu():
    menu_manager = _menu_manager(MAX_SCREENS)
    root, oldest, *others = menu_manager.stack
    new = MagicMock(name="new")

    menu_manager.add_to_stack({"state": new})

    assert menu_manager.stack == [root, *others, new]
    oldest.inactive.assert_called_once()
    root.inactive.assert_not_called()
    new.active.assert_called_once()
    new.inactive.assert_not_called()


def test_a_new_screen_calls_inactive_on_the_screen_that_it_covers():
    menu_manager = _menu_manager(2)
    root, covered = menu_manager.stack
    order = []
    covered.inactive.side_effect = lambda: order.append("covered")
    new = MagicMock(name="new")
    new.active.side_effect = lambda: order.append("new")
    for name in ("display_class", "camera_image", "shared_state", "command_queues"):
        setattr(menu_manager, name, MagicMock())
    menu_manager.catalogs = MagicMock()

    menu_manager.add_to_stack({"class": MagicMock(return_value=new)})

    assert order == ["covered", "new"]
    assert menu_manager.stack == [root, covered, new]
    root.inactive.assert_not_called()


def test_a_dropped_screen_that_is_also_on_top_stays_active():
    menu_manager = _menu_manager(MAX_SCREENS)
    chart = menu_manager.stack[1]

    menu_manager.add_to_stack({"state": chart})

    assert menu_manager.stack[-1] is chart
    chart.inactive.assert_not_called()


@pytest.mark.parametrize("direction", [1, -1])
def test_animation_survives_a_change_of_its_setting(direction):
    menu_manager = _menu_manager(2)
    menu_manager.marking_menu_stack = []
    menu_manager.display_class = MagicMock(resolution=(128, 128))
    menu_manager._stack_top_image = MagicMock()
    menu_manager.update_screen = MagicMock()
    menu_manager.config_object.get_option.return_value = 60
    menu_manager._start_animation(direction)
    menu_manager.config_object.get_option.return_value = 0  # Off

    menu_manager.update()

    bottom = menu_manager.stack[-1 if direction == 1 else -2].screen
    frame = bottom.copy.return_value
    (_image, (position, _y)), _kwargs = frame.paste.call_args
    assert 0 <= position <= 128
