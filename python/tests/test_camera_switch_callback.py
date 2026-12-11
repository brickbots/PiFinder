"""The camera switch menu callbacks.

A camera switch reboots into the new camera. When the switch script fails,
a reboot boots the same camera, so the callback shows a message and does
not restart.
"""

from unittest import mock

import pytest

# Installs the ``_()`` gettext builtin that PiFinder.ui modules rely on.
import PiFinder.i18n  # noqa: F401

from PiFinder.ui import callbacks


def _messages(ui_module):
    return [call.args[0] for call in ui_module.message.call_args_list]


@pytest.mark.unit
@pytest.mark.parametrize(
    "callback, switch",
    [
        (callbacks.switch_cam_imx296, "switch_cam_imx296"),
        (callbacks.switch_cam_imx462, "switch_cam_imx462"),
        (callbacks.switch_cam_imx477, "switch_cam_imx477"),
    ],
)
class TestSwitchCam:
    def test_restarts_after_a_switch(self, callback, switch):
        ui_module = mock.MagicMock()
        sys_utils = mock.MagicMock()
        getattr(sys_utils, switch).return_value = True
        with mock.patch.object(callbacks, "sys_utils", sys_utils):
            callback(ui_module)

        getattr(sys_utils, switch).assert_called_once_with()
        sys_utils.restart_system.assert_called_once_with()
        assert "Cam switch\nfailed" not in _messages(ui_module)

    def test_a_failed_switch_shows_a_message_and_does_not_restart(
        self, callback, switch
    ):
        ui_module = mock.MagicMock()
        sys_utils = mock.MagicMock()
        getattr(sys_utils, switch).return_value = False
        with mock.patch.object(callbacks, "sys_utils", sys_utils):
            callback(ui_module)

        sys_utils.restart_system.assert_not_called()
        assert _messages(ui_module)[-1] == "Cam switch\nfailed"
