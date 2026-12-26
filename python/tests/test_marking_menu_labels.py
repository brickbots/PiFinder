"""
The labels of the marking menus: every label fits its quarter of the ring
on the smallest display, in every language, and a label with wide
characters has room for each character.
"""

import ast
import gettext
from pathlib import Path

import numpy as np
import pytest
from babel.messages.pofile import read_po

from PiFinder.displays import DisplayHeadless
from PiFinder.ui.fonts import Fonts
from PiFinder.ui.marking_menus import (
    MAX_LABEL_CELLS,
    MarkingMenuOption,
    label_cells,
    render_menu_item,
)

PYTHON_DIR = Path(__file__).resolve().parent.parent
LOCALE_DIR = PYTHON_DIR / "locale"
LANGUAGES = ["en"] + sorted(p.name for p in LOCALE_DIR.iterdir() if p.is_dir())
WHITE = (255, 255, 255)

pytestmark = pytest.mark.unit


def _strings(expr: ast.expr) -> list[tuple[str, bool]]:
    """The strings of a label expression, each with a flag: is it a
    gettext message?"""
    messages = {
        id(call.args[0])
        for call in ast.walk(expr)
        if isinstance(call, ast.Call)
        and getattr(call.func, "id", "") in ("_", "N_")
        and call.args
    }
    return [
        (node.value, id(node) in messages)
        for node in ast.walk(expr)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]


def _labels_of(path: Path) -> tuple[list[tuple[str, bool]], list[str]]:
    """The marking menu labels of one source file, and the label
    expressions that this test cannot read."""
    tree = ast.parse(path.read_text())
    assigned: dict[str, list[ast.expr]] = {}
    returned: dict[str, list[ast.expr]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    assigned.setdefault(target.id, []).append(node.value)
        elif isinstance(node, ast.FunctionDef):
            returned[node.name] = [
                item.value
                for item in ast.walk(node)
                if isinstance(item, ast.Return) and item.value is not None
            ]

    def strings_of(expr: ast.expr, depth: int = 0) -> list[tuple[str, bool]]:
        """The strings of an expression. An expression without a string
        gets the strings of the variables that it reads and of the
        functions of this file that it calls."""
        found = _strings(expr)
        if found or depth > 3:
            return found
        for node in ast.walk(expr):
            values: list[ast.expr] = []
            if isinstance(node, ast.Name):
                values = assigned.get(node.id, [])
            elif isinstance(node, ast.Call):
                name = getattr(node.func, "id", getattr(node.func, "attr", ""))
                values = returned.get(name, [])
            for value in values:
                found += strings_of(value, depth + 1)
        return found

    expressions = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = getattr(node.func, "id", getattr(node.func, "attr", ""))
            if name == "MarkingMenuOption":
                expressions += [k.value for k in node.keywords if k.arg == "label"]
            elif name == "ObjectLabel":
                # The menu name of a list label: the ID submenu shows it.
                expressions += node.args[1:2]
                expressions += [k.value for k in node.keywords if k.arg == "menu_name"]
        elif isinstance(node, ast.Assign):
            # A label that changes with a state: menu.down.label = ...
            for target in node.targets:
                if (
                    isinstance(target, ast.Attribute)
                    and target.attr == "label"
                    and "marking_menu" in ast.unparse(target)
                ):
                    expressions.append(node.value)

    labels, unknown = [], []
    for expr in expressions:
        if any(getattr(node, "attr", "") == "menu_name" for node in ast.walk(expr)):
            # The menu name of an ObjectLabel, which this scan reads where
            # the ObjectLabel is made.
            continue
        found = strings_of(expr)
        if found:
            labels += found
        else:
            unknown.append(f"{path.name}:{expr.lineno}: {ast.unparse(expr)}")
    return labels, unknown


def _all_labels() -> tuple[list[tuple[str, bool]], list[str]]:
    labels, unknown = [], []
    for path in sorted((PYTHON_DIR / "PiFinder").rglob("*.py")):
        file_labels, file_unknown = _labels_of(path)
        labels += file_labels
        unknown += file_unknown
    return sorted(set(labels)), unknown


def test_label_scan_reads_every_label():
    labels, unknown = _all_labels()
    assert unknown == []
    texts = {text for text, _is_message in labels}
    # A plain label, a label from a variable, a label set after init, a
    # label from a method and the menu name of a list label.
    assert {"HELP", "Shutdown", "Dbg ON", "Roll Off", "OPP", "NORAD"} <= texts


@pytest.mark.parametrize("lang", LANGUAGES)
def test_every_label_fits_its_quarter(lang):
    translation = gettext.translation(
        "messages", str(LOCALE_DIR), languages=[lang], fallback=(lang == "en")
    )
    labels, _unknown = _all_labels()
    too_wide = []
    for text, is_message in labels:
        shown = translation.gettext(text) if is_message else text
        if label_cells(shown) > MAX_LABEL_CELLS:
            too_wide.append((text, shown, label_cells(shown)))
    assert too_wide == []


@pytest.mark.parametrize("lang", [lang for lang in LANGUAGES if lang != "en"])
def test_catalog_tells_the_translator_the_limit(lang):
    with open(LOCALE_DIR / lang / "LC_MESSAGES" / "messages.po", "rb") as f:
        catalog = read_po(f)
    labels, _unknown = _all_labels()
    limit = f"at most {MAX_LABEL_CELLS} characters"
    no_note = [
        text
        for text, is_message in labels
        if is_message and limit not in " ".join(catalog.get(text).auto_comments)
    ]
    assert no_note == []


def test_label_cells_counts_a_wide_character_twice():
    assert label_cells("IMAGE") == 5
    assert label_cells("图像") == 4
    assert label_cells("Bel Auto") == 8
    # The ring shows upper case, and this letter becomes two.
    assert label_cells("ß") == 2
    assert label_cells("") == 0


def _fonts(display, lang) -> Fonts:
    return Fonts(
        display.base_font_size,
        display.bold_font_size,
        display.small_font_size,
        display.large_font_size,
        display.huge_font_size,
        display.resolution[0],
        lang=lang,
    )


def _lit(display, lang, label, position):
    """The pixels that a label lights, for a display of 128 pixels."""
    image = render_menu_item(
        MarkingMenuOption(label=label),
        position,
        _fonts(display, lang).large,
        WHITE,
        display.resolution,
        round(display.resX * 39 / 128),
    )
    return np.array(image.convert("L")) > 0


def _outside_quarter(lit, position) -> int:
    """The number of lit pixels that are not in the quarter of this
    position: 0 is up, then clockwise."""
    height, width = lit.shape
    y, x = np.mgrid[0:height, 0:width]
    angle = np.degrees(np.arctan2(x - width / 2, -(y - height / 2)))
    from_centre = (angle - 90 * position + 180) % 360 - 180
    return int((lit & (np.abs(from_centre) > 45)).sum())


@pytest.mark.parametrize("position", [0, 1, 2, 3])
@pytest.mark.parametrize(
    "lang,label", [("en", "SETTINGS"), ("fr", "RÉGLAGES"), ("zh", "忽略滚转")]
)
def test_widest_label_stays_in_its_quarter(lang, label, position):
    assert label_cells(label) == MAX_LABEL_CELLS
    lit = _lit(DisplayHeadless(), lang, label, position)
    assert lit.any()
    assert _outside_quarter(lit, position) == 0


def test_wide_characters_do_not_print_on_each_other():
    display = DisplayHeadless()
    cell = _fonts(display, "zh").large.width
    lit = _lit(display, "zh", "图像", 0)
    columns = np.flatnonzero(lit.any(axis=0))
    # Two characters of two cells each. Characters on each other fill
    # three cells.
    assert columns[-1] - columns[0] + 1 > 3.5 * cell
