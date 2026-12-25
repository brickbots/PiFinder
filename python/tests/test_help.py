"""
The on-device help: every screen with a marking menu has help, every page
draws on every display in every language, and translations keep the key
icon placeholders.
"""

import builtins
import gettext
import importlib
import inspect
import pkgutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from babel.messages.pofile import read_po

# Installs the _() gettext builtin the UI modules rely on; must precede ui imports.
import PiFinder.i18n  # noqa: F401

import PiFinder.ui as ui_pkg
from PiFinder.displays import (
    DisplayHeadless,
    DisplayHeadless176,
    DisplayHeadless320,
)
from PiFinder.ui.base import UIModule
from PiFinder.ui.fonts import Fonts
from PiFinder.ui.help import help_screens, render
from PiFinder.ui.help.content import HELP
from PiFinder.ui.help.model import KeyPage, TextPage
from PiFinder.ui.marking_menus import MarkingMenu, MarkingMenuOption
from PiFinder.ui.menu_manager import MenuManager

LOCALE_DIR = Path(__file__).resolve().parent.parent / "locale"
LANGUAGES = ["en"] + sorted(p.name for p in LOCALE_DIR.iterdir() if p.is_dir())
DISPLAYS = [DisplayHeadless, DisplayHeadless176, DisplayHeadless320]

# Screens with a marking menu that have no help yet. Each entry says why.
NO_HELP: dict = {}


def _ui_classes():
    for mod in pkgutil.iter_modules(ui_pkg.__path__):
        importlib.import_module(f"PiFinder.ui.{mod.name}")
    found = []

    def _recurse(cls):
        for sub in cls.__subclasses__():
            if sub.__module__.startswith("PiFinder.ui"):
                found.append(sub)
            _recurse(sub)

    _recurse(UIModule)
    return found


def _has_marking_menu(cls) -> bool:
    for klass in cls.__mro__:
        if klass is UIModule or not klass.__module__.startswith("PiFinder.ui"):
            continue
        if "self.marking_menu =" in inspect.getsource(klass):
            return True
    return False


@pytest.fixture
def language(request):
    """Installs the translation of ``request.param`` as ``_`` for one test."""
    saved = builtins.__dict__.get("_")
    gettext.translation(
        "messages", str(LOCALE_DIR), languages=[request.param], fallback=True
    ).install()
    yield request.param
    builtins.__dict__["_"] = saved


def _display(display_cls, lang):
    display = display_cls()
    display.fonts = Fonts(
        display.base_font_size,
        display.bold_font_size,
        display.small_font_size,
        display.large_font_size,
        display.huge_font_size,
        display.resolution[0],
        lang=lang,
    )
    return display


@pytest.mark.unit
def test_every_screen_with_a_marking_menu_has_help():
    missing = []
    for cls in _ui_classes():
        if not _has_marking_menu(cls) or cls.__name__ in NO_HELP:
            continue
        if cls.__help_name__ not in HELP:
            missing.append(f"{cls.__name__} ({cls.__help_name__!r})")
    assert missing == []


@pytest.mark.unit
def test_help_names_are_known():
    for cls in _ui_classes():
        assert cls.__help_name__ in HELP or cls.__help_name__ == "", cls


@pytest.mark.unit
@pytest.mark.parametrize("language", LANGUAGES, indirect=True)
def test_pages_use_known_icons_only(language):
    for name, pages_for in HELP.items():
        for page in pages_for():
            texts = [page.text]
            if isinstance(page, KeyPage):
                texts.append(page.title)
                texts += [key.label for key in page.keys]
                for key in page.keys:
                    assert key.glyph in render.KEY_ICONS or key.glyph[0].isdigit()
            for text in texts:
                unknown = set(render.placeholders(text)) - set(render.KEY_ICONS)
                assert not unknown, f"{language} {name}: {text!r}"


@pytest.mark.unit
@pytest.mark.parametrize("display_cls", DISPLAYS)
@pytest.mark.parametrize("language", LANGUAGES, indirect=True)
def test_every_page_fits_the_screen(language, display_cls):
    display = _display(display_cls, language)
    res_x, res_y = display.resolution
    for name, pages_for in HELP.items():
        screens = render.layout(pages_for(), display)
        assert screens, name
        for number, screen in enumerate(screens):
            for op in screen.ops:
                x0, y0, x1, y1 = op.box
                where = f"{language} {display_cls.__name__} {name} #{number} {op}"
                assert 0 <= x0 and x1 <= res_x, where
                assert -res_y < y0 and y1 <= res_y, where
                if op.kind == "text":
                    assert "{" not in op.text, where
        images = [render.draw(screen, display) for screen in screens]
        assert all(image.size == display.resolution for image in images)


@pytest.mark.unit
@pytest.mark.parametrize("display_cls", DISPLAYS)
@pytest.mark.parametrize("language", LANGUAGES, indirect=True)
def test_screens_are_full_and_tails_are_not_alone(language, display_cls):
    """A screen moves on only when the next row does not fit. Only the
    balance of a short last screen leaves room, and it then gives that
    screen at least 2 rows. A key row is never alone on a screen."""
    display = _display(display_cls, language)
    for name, pages_for in HELP.items():
        screens = render.layout(pages_for(), display)
        where = f"{language} {display_cls.__name__} {name}"
        for i, screen in enumerate(screens):
            same_page = [s for s in screens if s.page == screen.page]
            last_of_page = screen is same_page[-1]
            if screen.next_fits:
                after = screens[i + 1]
                assert after is same_page[-1] and after.rows == 2, where
            if last_of_page and len(same_page) > 1 and screen.rows < 2:
                before = same_page[-2]
                assert before.rows < 3, where
            if screen.key_rows:
                assert screen.rows >= 2, where


@pytest.mark.unit
def test_a_short_tail_moves_up_into_the_last_screen():
    """The last screen of a help has no bottom mark, so a single last line
    goes up into that band. Before a later page, the screen before gives
    one line instead."""
    display = _display(DisplayHeadless, "en")
    for words in range(10, 80):
        pages = [TextPage("word " * words)]
        screens = render.layout(pages, display)
        assert screens[-1].rows >= 2 or len(screens) == 1, words
        followed = render.layout(pages + [TextPage("end")], display)
        mine = [s for s in followed if s.page == 0]
        assert mine[-1].rows >= 2 or len(mine) == 1, words


@pytest.mark.unit
@pytest.mark.parametrize("language", LANGUAGES, indirect=True)
def test_four_key_rows_fit_on_the_128_display(language):
    """The band of the "more" mark does not grow with the language font."""
    display = _display(DisplayHeadless, language)
    screens = render.layout(HELP["align"](), display)
    assert screens[0].key_rows == 4


@pytest.mark.unit
def test_long_text_continues_with_more_marks():
    display = _display(DisplayHeadless, "en")
    screens = render.layout([TextPage("word " * 200)], display)
    assert len(screens) > 2
    words = [[op.text for op in s.ops if op.kind == "text"] for s in screens]
    assert all("more" in w for w in words)
    triangles = [[op.text for op in s.ops if op.kind == "triangle"] for s in screens]
    assert "up" not in triangles[0] and "down" in triangles[0]
    assert "up" in triangles[-1] and "down" not in triangles[-1]


@pytest.mark.unit
def test_chinese_wraps_at_characters():
    display = _display(DisplayHeadless, "zh")
    text = "这是一个很长的中文句子用于测试按字符换行的功能是否正常" * 2
    screens = render.layout([TextPage(text)], display)
    lines = [op for op in screens[0].ops if op.kind == "text" and op.text != "more"]
    assert len(lines) > 1
    assert all(op.box[2] <= display.resX for op in lines)


@pytest.mark.unit
def test_screens_are_cached_per_language():
    display = _display(DisplayHeadless, "en")
    first = help_screens("align", display, "en")
    assert first is help_screens("align", display, "en")
    assert help_screens("no such help", display, "en") is None


@pytest.mark.unit
def test_help_option_works_in_another_language():
    """The menu manager finds the help option by its flag, not its label."""

    class German(gettext.NullTranslations):
        def gettext(self, message):
            return "HILFE" if message == "HELP" else message

    saved = builtins.__dict__.get("_")
    German().install()
    try:
        menu = MarkingMenu(
            left=MarkingMenuOption(),
            down=MarkingMenuOption(),
            right=MarkingMenuOption(),
        )
    finally:
        builtins.__dict__["_"] = saved
    assert menu.up.label == "HILFE"

    module = SimpleNamespace(help=lambda: ["page 1", "page 2"])
    shown = []
    manager = SimpleNamespace(
        flash_marking_menu_option=lambda option: None,
        exit_marking_menu=lambda: None,
        stack=[module],
        marking_menu_stack=[menu],
        update_screen=shown.append,
        help_images=None,
    )
    MenuManager.mm_select(manager, menu.up)  # type: ignore[arg-type]
    assert manager.help_images == ["page 1", "page 2"]
    assert shown == ["page 1"]


def _po_files():
    return sorted(LOCALE_DIR.glob("*/LC_MESSAGES/messages.po"))


@pytest.mark.unit
@pytest.mark.parametrize("po_path", _po_files(), ids=lambda p: p.parts[-3])
def test_translations_keep_the_placeholders(po_path):
    with open(po_path, "rb") as f:
        catalog = read_po(f)
    for message in catalog:
        if not message.id or not message.string:
            continue
        if not any("help/content.py" in loc[0] for loc in message.locations):
            continue
        assert sorted(render.placeholders(message.string)) == sorted(
            render.placeholders(message.id)
        ), f"{po_path.parts[-3]}: {message.id!r}"
