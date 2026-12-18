"""The Diagnostics screen: the summary text and the QR pages for a photo."""

import random
from itertools import cycle
from unittest.mock import MagicMock

import pytest
from PIL import Image, ImageDraw

# Installs the _() gettext builtin the UI modules rely on; must precede ui imports.
import PiFinder.i18n  # noqa: F401

from PiFinder import diag_decode, diag_qr, diag_report
from PiFinder.displays import DisplayHeadless, DisplayHeadless176, DisplayHeadless320
from PiFinder.ui import diagnostics as diagnostics_module
from PiFinder.ui.diagnostics import UIDiagnostics
from PiFinder.ui.help import content as help_content

pytestmark = pytest.mark.unit

DISPLAYS = [DisplayHeadless, DisplayHeadless176, DisplayHeadless320]


def report(log_count=200):
    rng = random.Random(1)
    return diag_report.Report(
        ["PiFinder diagnostics", "Version: 3.1.3"],
        [
            # Not a log, so fit keeps all of it: more than one page.
            (
                "Failed services",
                [f"unit-{rng.getrandbits(64):x}.service" for _i in range(300)],
                diag_report.TEXT,
            ),
            (
                "App log warnings and errors",
                [
                    f"t Solver-Solver:WARNING:no solve {rng.getrandbits(64):x}"
                    for _i in range(log_count)
                ],
                diag_report.PROBLEMS,
            ),
            (
                "App log, last records",
                [f"t Camera-Camera:INFO:frame {i}" for i in range(3000)],
                diag_report.TAIL,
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
    screen._display_mode_cycle = cycle(UIDiagnostics._display_mode_list)
    screen.display_mode = next(screen._display_mode_cycle)
    screen._gen = 0
    screen._qr = None
    screen._qr_page = -1
    screen._page = 0
    screen._scroll = 0
    screen._pages = []
    screen._frames = []
    screen._video_error = None
    screen._video_start = 0.0
    screen._lines = None
    screen._hint_lines = 0
    monkeypatch.setattr(diagnostics_module.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        diagnostics_module.diag_report,
        "collect",
        lambda state, log_lines, tail_lines: report(log_count),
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
    text = diag_qr.decode_frames(found)
    assert text.startswith("PiFinder diagnostics\nVersion: 3.1.3")
    assert "no solve" in text
    assert "App log, last records" not in text


def big(screen):
    return screen.screen.resize(
        (screen.screen.width * 4, screen.screen.height * 4), Image.Resampling.NEAREST
    )


@pytest.mark.parametrize("display_cls", DISPLAYS)
def test_the_video_on_the_screen_gives_more_of_the_log(display_cls, monkeypatch):
    screen = make_screen(display_cls, monkeypatch)
    assert len(screen._frames) == diag_qr.VIDEO_FRAMES
    screen.key_square()
    screen.key_square()
    assert screen.display_mode == "video" and screen.keep_awake
    now = 1000.0
    monkeypatch.setattr(diagnostics_module.time, "monotonic", lambda: now)
    found = []
    # One loop, and the phone loses every 8th frame.
    numbers = [n for n in range(diag_qr.VIDEO_FRAMES) if n % 8 != 3]
    for number in numbers:
        screen._video_start = now - (number + 0.5) / diag_qr.VIDEO_FPS
        screen.update()
        found += diag_decode.read_image(big(screen))
    assert len(set(found)) == len(numbers)
    text = diag_qr.decode_frames(found)
    assert "== App log, last records ==" in text
    assert "Camera-Camera:INFO:frame 2999" in text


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
    assert not screen.keep_awake
    screen.key_square()
    screen.key_right()
    screen.key_square()
    assert screen.display_mode == "video" and screen._page == 0
    assert screen.key_left() is False and screen.display_mode == "text"
    screen.key_square()
    screen.key_square()
    screen.key_square()
    assert screen.display_mode == "text"


def test_the_video_waits_for_its_frames(monkeypatch):
    screen = make_screen(DisplayHeadless, monkeypatch)
    screen._frames = []
    screen._show("video")
    screen.update()


def test_a_failed_report_shows_the_error(monkeypatch):
    screen = make_screen(DisplayHeadless, monkeypatch)

    def fail(state, log_lines, tail_lines):
        raise RuntimeError("no journal")

    monkeypatch.setattr(diagnostics_module.diag_report, "collect", fail)
    screen._collect()
    assert screen._lines == ["Error: no journal"]
    assert screen._pages == []
    assert screen._hint_lines == 0
    screen.update()

    # Long errors wrap to fit the 128x128 screen width.
    def fail_long(state, log_lines, tail_lines):
        raise RuntimeError("something went terribly wrong while collecting logs")

    monkeypatch.setattr(diagnostics_module.diag_report, "collect", fail_long)
    screen._collect()
    assert len(screen._lines) > 1
    assert all(len(line) <= screen._per_line() for line in screen._lines)


def test_a_failed_video_keeps_the_text_and_the_photo_pages(monkeypatch):
    def fail(*args):
        raise RuntimeError("no memory for the frames")

    monkeypatch.setattr(UIDiagnostics, "_make_video", fail)
    screen = make_screen(DisplayHeadless, monkeypatch)
    assert screen._hint_lines > 0
    hint = " ".join(screen._lines[: screen._hint_lines])
    assert screen._SQUARE_ in hint and str(len(screen._pages)) in hint
    assert screen._pages and screen._frames == []
    assert screen._video_error == "no memory for the frames"
    screen.key_square()
    assert screen.display_mode == "qr" and screen.keep_awake
    screen.key_square()
    assert screen.display_mode == "video" and not screen.keep_awake
    messages = []
    monkeypatch.setattr(screen, "draw_gate_message", messages.append)
    screen.update()
    assert messages and messages[0].startswith("Error:")
    assert "frames" in messages[0] and "Preparing" not in messages[0]
    assert all(len(line) <= 30 for line in messages[0].split("\n"))
    assert screen.key_left() is False and screen.display_mode == "text"


def test_the_screen_stays_on_only_for_a_code(monkeypatch):
    screen = make_screen(DisplayHeadless, monkeypatch)
    assert not screen.keep_awake
    screen._show("qr")
    assert screen.keep_awake
    screen._show("video")
    assert screen.keep_awake
    screen._frames = []
    assert screen.keep_awake  # preparing
    screen._video_error = "x"
    assert not screen.keep_awake


def test_collecting(monkeypatch):
    screen = make_screen(DisplayHeadless, monkeypatch)
    screen._lines = None
    screen._pages = []
    screen.update()
    # Pressing SQUARE while collecting or after error stays in text mode so LEFT works.
    screen.key_square()
    assert screen.display_mode == "text"
    assert screen.key_left() is True


def test_private_screen_and_help_privacy_note():
    assert UIDiagnostics.private_screen is True
    pages = help_content.diagnostics()
    text = "\n".join(getattr(p, "text", "") for p in pages)
    assert "location" in text.lower()
    assert "network" in text.lower()


def test_active_resets_state_and_stale_gen_cannot_overwrite(monkeypatch):
    screen = make_screen(DisplayHeadless, monkeypatch)
    screen.key_square()
    screen.update()
    assert screen.display_mode == "qr"
    assert screen._qr is not None

    started = []
    monkeypatch.setattr(
        diagnostics_module.threading,
        "Thread",
        lambda target, args=(), daemon=True: type(
            "T", (), {"start": lambda self: started.append((target, args))}
        )(),
    )
    old_gen = screen._gen
    screen.active()
    assert screen._gen == old_gen + 1
    assert screen.display_mode == "text"
    assert screen._qr is None
    assert screen._hint_lines == 0
    assert screen._video_start == 0.0
    assert len(started) == 1

    # A stale collection from old_gen must not overwrite state.
    screen._collect(gen=old_gen)
    assert screen._lines is None
    assert screen._pages == []

    # Leaving the screen via inactive() cancels in-flight frame generation too.
    current_gen = screen._gen
    screen.inactive()
    assert screen._gen == current_gen + 1
    screen._collect(gen=current_gen)
    assert screen._lines is None


def test_video_start_stamps_on_first_rendered_frame(monkeypatch):
    screen = make_screen(DisplayHeadless, monkeypatch)
    saved_frames = screen._frames
    screen._frames = []
    clock = [100.0]
    monkeypatch.setattr(diagnostics_module.time, "monotonic", lambda: clock[0])

    screen.key_square()  # qr
    screen.key_square()  # video (frames not ready yet)
    assert screen.display_mode == "video"
    assert screen._video_start == 0.0
    screen.update()  # shows "Preparing the video..."
    assert screen._video_start == 0.0

    # Later, frames finish and the first frame renders at t=115.0.
    clock[0] = 115.0
    screen._frames = saved_frames
    screen.update()
    assert screen._video_start == 115.0
