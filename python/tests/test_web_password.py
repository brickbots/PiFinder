"""The Web Password screen, and the privacy of screens with a password."""

import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PIL import Image, ImageDraw

# Installs the _() gettext builtin the UI modules rely on; must precede ui imports.
import PiFinder.i18n  # noqa: F401

from PiFinder.displays import (
    DisplayHeadless,
    DisplayHeadless176,
    DisplayHeadless320,
)
from PiFinder.ui.base import UIModule
from PiFinder.ui.menu_manager import MenuManager
from PiFinder.ui.web_password import UIWebPassword
from PiFinder.ui.wifi_connect import UIWiFiConnect

pytestmark = pytest.mark.unit

DISPLAYS = [DisplayHeadless, DisplayHeadless176, DisplayHeadless320]


def make_module(cls, display, level=0):
    module = cls.__new__(cls)
    module.display_class = display
    module.display = display.device
    module.colors = display.colors
    module.fonts = display.fonts
    module.screen = Image.new("RGB", display.resolution, (level, 0, 0))
    module.draw = ImageDraw.Draw(module.screen, mode="RGBA")
    module.screen_update = lambda: None
    return module


@pytest.mark.parametrize("password", ["abcd-efgh-jkmn", None])
@pytest.mark.parametrize("display_cls", DISPLAYS)
def test_the_values_fit_on_the_screen(display_cls, password):
    display = display_cls()
    screen = make_module(UIWebPassword, display)
    screen._address = "pifinder.local"
    screen._password = password
    screen._ready = True
    screen.update()
    _left, _top, right, bottom = screen.screen.getbbox()
    assert right < display.resX and bottom < display.resY


def test_the_system_check_fills_the_values(monkeypatch):
    screen = make_module(UIWebPassword, DisplayHeadless())
    screen.net = SimpleNamespace(get_host_name=lambda: "dob")
    screen._read()
    assert (screen._address, screen._password) == ("dob.local", "solveit")
    assert screen._ready


@pytest.fixture
def manager(monkeypatch):
    display = DisplayHeadless()
    monkeypatch.setattr(UIModule, "_published_frame", None)
    monkeypatch.setattr(UIModule, "message_until", 0)
    manager = MenuManager.__new__(MenuManager)
    manager.display_class = display
    manager.shared_state = MagicMock()
    manager.marking_menu_stack = []
    manager._published_ui_state = None
    manager._stack_anim_counter = 0
    manager._stack_top_private = False
    manager.stack = [make_module(UIModule, display, 200)]
    return manager


def published(manager):
    return manager.shared_state.set_screen.call_args[0][0].tobytes()


def show(manager):
    image = manager.stack[-1].screen
    manager.update_screen(image)
    return image.convert(manager.display_class.device.mode).tobytes()


def test_a_normal_screen_is_published(manager):
    assert published_after(manager) is True
    assert manager.screen_to_save().tobytes() == manager.stack[-1].screen.tobytes()


def published_after(manager):
    shown = show(manager)
    return published(manager) == shown


@pytest.mark.parametrize("cls", [UIWebPassword, UIWiFiConnect])
def test_a_password_screen_is_not_published_or_saved(manager, cls):
    private = make_module(cls, manager.display_class, 100)
    manager.stack.append(private)
    assert published_after(manager) is False
    notice = private.private_notice().tobytes()
    assert published(manager) == notice
    assert manager.screen_to_save().tobytes() == notice


def test_an_animation_does_not_show_the_password_screen(manager):
    manager._stack_anim_counter = time.time() + 60
    # Back to the menu: the private screen moves out.
    manager._stack_top_private = True
    assert published_after(manager) is False
    # Forward to another screen: the private screen is below.
    manager._stack_top_private = False
    private = make_module(UIWebPassword, manager.display_class, 100)
    manager.stack.insert(0, private)
    assert published_after(manager) is False
    manager._stack_anim_counter = 0
    assert published_after(manager) is True


def test_a_message_does_not_show_the_password_screen(manager):
    private = make_module(UIWebPassword, manager.display_class, 100)
    private.shared_state = manager.shared_state
    private.ui_state = MagicMock()
    private.message("Saving", 1)
    assert published(manager) == private.private_notice().tobytes()
