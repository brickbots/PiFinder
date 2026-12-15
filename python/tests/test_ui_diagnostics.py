"""The Diagnostics screen: the summary text and the QR pages for a photo."""

import random
from unittest.mock import MagicMock

import pytest
from PIL import Image, ImageDraw

# Installs the _() gettext builtin the UI modules rely on; must precede ui imports.
import PiFinder.i18n  # noqa: F401

from PiFinder import diag_decode, diag_qr, diag_report
from PiFinder.displays import DisplayHeadless, DisplayHeadless176, DisplayHeadless320
from PiFinder.ui import diagnostics as diagnostics_module
from PiFinder.ui.diagnostics import UIDiagnostics

pytestmark = pytest.mark.unit

DISPLAYS = [DisplayHeadless, DisplayHeadless176, DisplayHeadless320]


def report(log_count=200):
    rng = random.Random(1)
    return diag_report.Report(
        ["PiFinder diagnostics", "Version: 3.1.3"],
        [
            # Not a log, so fit_pages keeps all of it: more than one page.
            (
                "Failed services",
                [f"unit-{rng.getrandbits(64):x}.service" for _i in range(300)],
                False,
            ),
            (
                "App log warnings and errors",
                [
                    f"t Solver-Solver:WARNING:no solve {rng.getrandbits(64):x}"
                    for _i in range(log_count)
                ],
                True,
            ),
        ],
    )


def make_screen(display_cls, monkeypatch, log_count=200):
    display = display_cls()
    screen = UIDiagnostics.__new__(UIDiagnostics)
    screen.display_class = display
    screen.display = display.device
    screen.colors = display.colors
    screen.fonts = display.fonts
    screen.screen = Image.new("RGB", display.resolution)
    screen.draw = ImageDraw.Draw(screen.screen, mode="RGBA")
    screen.screen_update = lambda **kwargs: None
    screen.shared_state = MagicMock()
    screen._display_mode_list = ["text", "qr"]
    screen._display_mode_cycle = iter(["qr", "text", "qr", "text"])
    screen.display_mode = "text"
    screen._qr = None
    screen._qr_page = -1
    screen._page = 0
    screen._scroll = 0
    screen._pages = []
    screen._lines = None
    screen._hint_lines = 0
    monkeypatch.setattr(
        diagnostics_module.diag_report, "collect", lambda state: report(log_count)
    )
    screen._collect()
    return screen


@pytest.mark.parametrize("display_cls", DISPLAYS)
def test_the_pages_on_the_screen_give_the_report(display_cls, monkeypatch):
    screen = make_screen(display_cls, monkeypatch)
    assert 1 < len(screen._pages) <= diagnostics_module.MAX_PAGES
    screen.update()
    screen.key_square()
    found = []
    for page in range(len(screen._pages)):
        screen.update()
        image = screen.screen.resize(
            (screen.screen.width * 4, screen.screen.height * 4),
            Image.Resampling.NEAREST,
        )
        found += diag_decode.read_image(image)
        screen.key_right()
    text = diag_qr.join_pages(found)
    assert text.startswith("PiFinder diagnostics\nVersion: 3.1.3")
    assert "no solve" in text


def test_keys(monkeypatch):
    screen = make_screen(DisplayHeadless, monkeypatch)
    screen.key_down()
    assert screen._scroll > 0
    screen.key_up()
    assert screen._scroll == 0
    assert screen.key_left() is True  # text: leave the screen
    screen.key_square()
    assert screen.display_mode == "qr"
    screen.key_right()
    assert screen._page == 1
    assert screen.key_left() is False and screen._page == 0
    assert screen.key_left() is False and screen.display_mode == "text"


def test_a_failed_report_shows_the_error(monkeypatch):
    screen = make_screen(DisplayHeadless, monkeypatch)

    def fail(state):
        raise RuntimeError("no journal")

    monkeypatch.setattr(diagnostics_module.diag_report, "collect", fail)
    screen._collect()
    assert screen._lines == ["Error: no journal"]
    screen._hint_lines = 0
    screen.update()


def test_collecting(monkeypatch):
    screen = make_screen(DisplayHeadless, monkeypatch)
    screen._lines = None
    screen.update()
