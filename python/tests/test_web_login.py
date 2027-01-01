"""The Web Login screen, and the privacy of screens with a password."""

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
from PiFinder import login_code
from PiFinder.ui.web_login import UIWebLogin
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
    module.item_definition = {}
    return module


def make_login(display_cls, address="10.10.10.1", name="pifinder.local"):
    screen = make_module(UIWebLogin, display_cls())
    screen.net = SimpleNamespace(local_ip=lambda: address, get_local_name=lambda: name)
    screen.shared_state = MagicMock()
    screen._read_time = 0.0
    screen._address = ""
    screen._local_name = ""
    screen._scrollers = {}
    screen._code = None
    screen._password_ready = False
    screen._password = None
    screen._password_gen = 0
    screen.display_mode = "qr"
    return screen


@pytest.mark.parametrize("password", ["abcd-efgh-jkmn", None])
@pytest.mark.parametrize("name", ["pifinder.local", "x" * 63 + ".local"])
@pytest.mark.parametrize("display_cls", DISPLAYS)
def test_the_values_fit_on_the_screen(display_cls, name, password):
    screen = make_login(display_cls, "192.168.100.200", name)
    screen.display_mode = "text"
    screen._password = password
    screen._password_ready = True
    screen.update()
    display = screen.display_class
    _left, _top, right, bottom = screen.screen.getbbox()
    assert right < display.resX and bottom < display.resY


@pytest.mark.parametrize("display_cls", DISPLAYS)
def test_the_text_has_the_name_and_the_ip_address(display_cls, monkeypatch):
    screen = make_login(display_cls, "192.168.100.200")
    screen.display_mode = "text"
    drawn = []
    monkeypatch.setattr(
        screen.draw, "text", lambda _xy, text, **_kwargs: drawn.append(text)
    )
    screen.update()
    assert "pifinder.local" in drawn and "192.168.100.200" in drawn


@pytest.mark.parametrize("display_cls", DISPLAYS)
def test_the_qr_code_has_the_login_link(display_cls):
    screen = make_login(display_cls)
    screen.update()
    code = screen.shared_state.set_login_code.call_args[0][0]
    assert screen._qr_text == login_code.login_url("10.10.10.1", code)
    assert screen._qr_text.startswith("http://10.10.10.1/login?code=")
    assert screen.screen.getbbox() is not None


def test_the_screen_keeps_a_valid_code(monkeypatch):
    screen = make_login(DisplayHeadless)
    now = [1000.0]
    monkeypatch.setattr("PiFinder.ui.web_login.time.monotonic", lambda: now[0])
    screen.update()
    first = screen._code
    now[0] += login_code.CODE_SECONDS - login_code.RENEW_SECONDS - 1
    screen.update()
    assert screen._code == first
    now[0] += 2
    screen.update()
    assert screen._code != first
    assert login_code.is_valid(screen._code, screen._code[0], now[0])
    assert screen.shared_state.set_login_code.call_count == 2


def test_text_mode_makes_no_code():
    screen = make_login(DisplayHeadless)
    screen.display_mode = "text"
    screen.update()
    screen.shared_state.set_login_code.assert_not_called()
    # Even before the PAM check finishes, text mode renders Address + Checking...
    assert screen.screen.getbbox() is not None


def test_no_network():
    screen = make_login(DisplayHeadless, "NONE")
    screen.update()
    screen.shared_state.set_login_code.assert_not_called()
    assert screen.screen.getbbox() is not None


def test_the_system_check_fills_the_password():
    screen = make_login(DisplayHeadless)
    screen._read_password(screen._password_gen)
    assert screen._password == "solveit"
    assert screen._password_ready


def test_failed_password_check_marks_ready_with_none(monkeypatch):
    screen = make_login(DisplayHeadless)
    monkeypatch.setattr(
        "PiFinder.ui.web_login.sys_utils.get_known_password",
        lambda: (_ for _ in ()).throw(RuntimeError("pam error")),
    )
    screen._read_password(screen._password_gen)
    assert screen._password is None
    assert screen._password_ready


def test_empty_value_in_draw_pairs_does_not_crash():
    screen = make_login(DisplayHeadless)
    screen._draw_pairs([("Address", ""), ("Password", "abc")])
    assert screen.screen.getbbox() is not None


@pytest.fixture
def manager(monkeypatch):
    display = DisplayHeadless()
    monkeypatch.setattr(UIModule, "_published_frame", None)
    monkeypatch.setattr(UIModule, "message_until", 0)
    manager = MenuManager.__new__(MenuManager)
    manager.display_class = display
    manager.shared_state = MagicMock()
    manager.ui_log = MagicMock()
    manager.marking_menu_stack = []
    manager._published_ui_state = None
    manager._stack_anim_end = 0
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


@pytest.mark.parametrize("cls", [UIWebLogin, UIWiFiConnect])
def test_a_password_screen_is_not_published_or_saved(manager, cls):
    private = make_module(cls, manager.display_class, 100)
    manager.stack.append(private)
    assert published_after(manager) is False
    notice = private.private_notice().tobytes()
    assert published(manager) == notice
    assert manager.screen_to_save().tobytes() == notice


def test_an_animation_does_not_show_the_password_screen(manager):
    manager._stack_anim_end = time.monotonic() + 60
    # Back to the menu: the private screen moves out.
    manager._stack_top_private = True
    assert published_after(manager) is False
    # Forward to another screen: the private screen is below.
    manager._stack_top_private = False
    private = make_module(UIWebLogin, manager.display_class, 100)
    manager.stack.insert(0, private)
    assert published_after(manager) is False
    manager._stack_anim_end = 0
    assert published_after(manager) is True


def test_a_message_does_not_show_the_password_screen(manager):
    private = make_module(UIWebLogin, manager.display_class, 100)
    private.shared_state = manager.shared_state
    private.ui_state = MagicMock()
    private.message("Saving", 1)
    assert published(manager) == private.private_notice().tobytes()


def test_slide_animation_does_not_taint_non_private_screen(manager):
    private = make_module(UIWebLogin, manager.display_class, 100)
    non_private = manager.stack[0]
    original_bytes = non_private.screen.tobytes()

    manager.help_images = None
    manager.config_object = SimpleNamespace(get_option=lambda _k, default=0: 1.0)
    manager._stack_anim_seconds = 1.0
    manager._stack_anim_end = time.monotonic() + 0.5
    manager._stack_anim_direction = 1
    manager._stack_top_image = private.screen.copy()
    manager._stack_top_private = True
    non_private.update = lambda: None
    non_private.shared_state = manager.shared_state
    non_private.ui_state = MagicMock()

    manager.update()
    # Underlying non-private screen was not mutated in-place by the slide animation.
    assert non_private.screen.tobytes() == original_bytes
    assert published(manager) == non_private.private_notice().tobytes()

    # Popup message during slide-out still respects animation privacy.
    manager.message("Low battery", 1)
    assert published(manager) == non_private.private_notice().tobytes()
