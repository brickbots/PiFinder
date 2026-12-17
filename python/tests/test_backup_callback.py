"""Tools > Backup on the PiFinder: the backup zip goes to PiFinder_data, and
the user copies it from the Samba share."""

from unittest import mock

import pytest

# Installs the ``_()`` gettext builtin that PiFinder.ui modules rely on.
import PiFinder.i18n  # noqa: F401

from PiFinder.ui import callbacks, menu_structure

pytestmark = pytest.mark.unit


def _messages(ui_module):
    return [call.args[0] for call in ui_module.message.call_args_list]


def test_the_backup_goes_to_the_share():
    ui_module = mock.MagicMock()
    ui_module.display_class.resX = 128
    ui_module.display_class.resY = 128
    sys_utils = mock.MagicMock()
    with mock.patch.object(callbacks, "sys_utils", sys_utils):
        callbacks.backup_to_share(ui_module)

    sys_utils.backup_userdata.assert_called_once_with()
    assert _messages(ui_module)[-1] == "In PiFinder_data\nwithout WiFi\npasswords"
    assert ui_module.message.call_args.kwargs["size"] == (5, 34, 123, 94)


def test_a_failed_backup_shows_a_message():
    ui_module = mock.MagicMock()
    sys_utils = mock.MagicMock()
    sys_utils.backup_userdata.side_effect = OSError("disk full")
    with mock.patch.object(callbacks, "sys_utils", sys_utils):
        callbacks.backup_to_share(ui_module)

    assert _messages(ui_module)[-1] == "Backup\nfailed"


def test_the_tools_menu_has_backup():
    tools = next(
        item
        for item in menu_structure.pifinder_menu["items"]
        if item["name"] == "Tools"
    )
    backup = [item for item in tools["items"] if item["name"] == "Backup"]
    assert backup == [{"name": "Backup", "callback": callbacks.backup_to_share}]
