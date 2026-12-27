"""The search of the text entry screen when another screen covers it."""

import threading
from unittest.mock import MagicMock

import pytest

from PiFinder.ui.textentry import UITextEntry

pytestmark = pytest.mark.unit


def _screen(text):
    screen = UITextEntry.__new__(UITextEntry)
    screen.text_entry_mode = False
    screen.config_object = MagicMock()
    screen.config_object.get_option.return_value = "multi_tap"
    screen._text_input_method = "multi_tap"
    screen.current_text = text
    screen._search_timer = None
    screen._search_version = 0
    screen._search_lock = threading.Lock()
    screen._results_updated = False
    screen.search_results = []
    screen.SEARCH_DEBOUNCE_MS = 0
    screen.catalogs = MagicMock()
    screen.catalogs.search_by_text.return_value = ["M 31"]
    return screen


def test_a_search_that_inactive_stopped_starts_again():
    screen = _screen("31")
    screen.SEARCH_DEBOUNCE_MS = 60_000
    screen.update_search_results()
    screen.inactive()

    screen.SEARCH_DEBOUNCE_MS = 0
    screen.active()
    screen._search_timer.join(timeout=5)

    assert screen.search_results == ["M 31"]


def test_an_empty_text_starts_no_search():
    screen = _screen("")

    screen.active()

    assert screen._search_timer is None
