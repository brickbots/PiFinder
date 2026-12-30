"""
Unit tests for the log screen: it logs also without a known time and says
that the time is uncertain, and it never says "Logged!" for an observation
that the database did not save.
"""

import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

# Installs the _() gettext builtin the UI modules rely on; must precede ui imports.
import PiFinder.i18n  # noqa: F401

from PiFinder import obslog
from PiFinder.ui.base import UIModule
from PiFinder.ui.log import UILog

pytestmark = pytest.mark.unit

LOCATION = SimpleNamespace(lat=51.05, lon=3.72, timezone="Europe/Brussels")
NOW = datetime.datetime(2026, 12, 20, 21, 0, tzinfo=datetime.timezone.utc)


class Snapshot:
    def __init__(self, local_datetime, location=LOCATION):
        self._local_datetime = local_datetime
        self._location = location

    def local_datetime(self):
        return self._local_datetime

    def location(self):
        return self._location

    def solve_state(self):
        return True

    def solution(self):
        return None

    def sqm(self):
        return None

    def sqm_details(self):
        return None


def make_log(monkeypatch, snapshot):
    monkeypatch.setattr(UIModule, "snapshot", snapshot)
    screen = UILog.__new__(UILog)
    screen.menu_index = 0
    screen.log_observability = 0
    screen.log_appeal = 0
    screen.object = SimpleNamespace(catalog_code="M", sequence=31)
    screen.config_object = MagicMock()
    screen.config_object.equipment.active_eyepiece = None
    screen.shared_state = MagicMock()
    screen.catalogs = MagicMock()
    screen.messages = []
    screen.message = screen.messages.append
    screen.remove_from_stack = MagicMock()
    screen.reset_config = MagicMock()
    return screen


def test_no_time_logs_and_says_the_time_is_uncertain(monkeypatch):
    session = MagicMock()
    session.return_value.log_object.return_value = ("uuid", 1)
    monkeypatch.setattr(obslog, "Observation_session", session)
    screen = make_log(monkeypatch, Snapshot(local_datetime=None))

    screen.key_right()

    session.return_value.log_object.assert_called_once()
    screen.catalogs.mark_logged.assert_called_once_with(screen.object)
    screen.remove_from_stack.assert_called_once()
    assert screen.messages == ["Logged!\nTime uncertain"]


def test_failed_log_is_not_marked_as_logged(monkeypatch):
    session = MagicMock()
    session.return_value.log_object.return_value = False
    monkeypatch.setattr(obslog, "Observation_session", session)
    screen = make_log(monkeypatch, Snapshot(local_datetime=NOW))

    screen.key_right()

    screen.catalogs.mark_logged.assert_not_called()
    assert screen.messages == ["Not Logged"]


def test_log_with_time_and_location(monkeypatch):
    session = MagicMock()
    session.return_value.log_object.return_value = ("uuid", 1)
    monkeypatch.setattr(obslog, "Observation_session", session)
    screen = make_log(monkeypatch, Snapshot(local_datetime=NOW))

    screen.key_right()

    screen.catalogs.mark_logged.assert_called_once_with(screen.object)
    screen.remove_from_stack.assert_called_once()
    assert screen.messages == ["Logged!"]
