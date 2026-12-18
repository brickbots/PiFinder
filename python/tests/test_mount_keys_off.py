"""The goto and park keys of the object screen with mount control off."""

from unittest.mock import Mock

import pytest

# Installs the ``_()`` gettext builtin the UI modules rely on. MUST precede any
# ``PiFinder.ui`` import.
import PiFinder.i18n  # noqa: F401

from PiFinder.ui.object_details import UIObjectDetails

pytestmark = pytest.mark.unit


def _details() -> UIObjectDetails:
    details = UIObjectDetails.__new__(UIObjectDetails)
    details.config_object = Mock()
    details.config_object.get_option.return_value = False
    details.command_queues = {"mountcontrol": Mock()}
    details.message = Mock()
    # The description view: number keys are mount keys there.
    details.object_display_mode = 0
    return details


@pytest.mark.parametrize("number", [5, 7])
def test_goto_and_park_say_that_mount_control_is_off(number):
    details = _details()
    details.key_number(number)
    details.message.assert_called_once_with("Mount control off", 1)
    details.command_queues["mountcontrol"].put.assert_not_called()


@pytest.mark.parametrize("number", [0, 1, 2, 3, 4, 6, 8, 9])
def test_other_keys_stay_silent(number):
    details = _details()
    details.key_number(number)
    details.message.assert_not_called()
    details.command_queues["mountcontrol"].put.assert_not_called()


@pytest.mark.parametrize("held", [False, True])
def test_a_long_press_of_seven_says_that_mount_control_is_off(held):
    details = _details()
    details.key_long_number(7, held)
    details.message.assert_called_once_with("Mount control off", 1)
    details.config_object.set_option.assert_not_called()


def test_a_long_press_of_one_stays_silent():
    details = _details()
    details.key_long_number(1)
    details.message.assert_not_called()
