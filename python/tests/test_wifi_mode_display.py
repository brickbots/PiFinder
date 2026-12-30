"""The splash and the WiFi Mode menu show the live WiFi mode.

Both read it from sys_utils (NetworkManager). The repository has no
wifi_status.txt file for them to read.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest

# Installs the ``_()`` gettext builtin that PiFinder.ui modules rely on.
import PiFinder.i18n  # noqa: F401

from PiFinder import splash, utils
from PiFinder.ui import callbacks

REPO_ROOT = Path(__file__).resolve().parents[2]


def _fails():
    raise RuntimeError("no dbus")


@pytest.mark.unit
@pytest.mark.parametrize("mode", ["AP", "Client"])
def test_menu_selects_the_live_mode(monkeypatch, mode):
    monkeypatch.setattr(
        callbacks, "sys_utils", SimpleNamespace(get_wifi_mode=lambda: mode)
    )
    assert callbacks.get_wifi_mode(None) == [mode]


@pytest.mark.unit
def test_menu_selects_nothing_when_networkmanager_fails(monkeypatch):
    monkeypatch.setattr(callbacks, "sys_utils", SimpleNamespace(get_wifi_mode=_fails))
    assert callbacks.get_wifi_mode(None) == []


@pytest.mark.unit
def test_splash_shows_the_live_mode(monkeypatch):
    fake = SimpleNamespace(get_wifi_mode=lambda: "AP")
    monkeypatch.setattr(utils, "get_sys_utils", lambda: fake)
    assert splash.read_wifi_mode() == "AP"


@pytest.mark.unit
def test_splash_shows_a_question_mark_when_networkmanager_fails(monkeypatch):
    fake = SimpleNamespace(get_wifi_mode=_fails)
    monkeypatch.setattr(utils, "get_sys_utils", lambda: fake)
    assert splash.read_wifi_mode() == "?"


@pytest.mark.unit
def test_the_static_wifi_status_file_is_gone():
    assert not (REPO_ROOT / "wifi_status.txt").exists()
