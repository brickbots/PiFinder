"""The Reports setting (ADR 0057): each value shows what it sends."""

from unittest.mock import MagicMock

import pytest

# Installs the _() gettext builtin the UI modules rely on; must precede ui imports.
import PiFinder.i18n  # noqa: F401
from PiFinder.ui import callbacks
from PiFinder.ui.software import UIReleaseNotes
from PiFinder.ui.textentry import UITextEntry


def _select(value):
    ui_module = MagicMock()
    ui_module.config_object.get_option.return_value = value
    callbacks.explain_reports(ui_module)
    return ui_module


@pytest.mark.unit
def test_upgrades_opens_the_page_with_what_is_sent_and_when():
    ui_module = _select("upgrades")
    (page,) = ui_module.add_to_stack.call_args.args
    assert page["class"] is UIReleaseNotes
    for heading in ("WHEN", "SENT", "NOT SENT"):
        assert f"\n{heading}\n" in page["notes_text"]


@pytest.mark.unit
def test_full_names_the_private_data_in_the_logs():
    ui_module = _select("full")
    (page,) = ui_module.add_to_stack.call_args.args
    sent, not_sent = page["notes_text"].split("\nNOT SENT\n")
    for data in ("WiFi names", "network addresses", "device names"):
        assert data in sent
        assert data not in not_sent


@pytest.mark.unit
def test_off_says_that_nothing_is_sent():
    ui_module = _select("off")
    ui_module.message.assert_called_once()
    ui_module.add_to_stack.assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize("text, saved", [(" mike ", "mike"), ("", ""), ("  ", "")])
def test_the_nickname_is_saved(text, saved):
    ui_module = MagicMock()
    ui_module.config_object.get_option.return_value = "old"
    callbacks.enter_report_nickname(ui_module)
    (page,) = ui_module.add_to_stack.call_args.args
    assert page["class"] is UITextEntry
    assert page["initial_text"] == "old"
    page["callback"](text)
    ui_module.config_object.set_option.assert_called_once_with("report_nickname", saved)
