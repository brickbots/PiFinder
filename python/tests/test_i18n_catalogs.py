"""The translation catalogs in python/locale.

Each language must translate every string that pybabel extracts from the
code and the web templates. A translation must keep the placeholders and
the line breaks of the English text.
"""

import builtins
import gettext
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from babel.messages.extract import extract_from_dir
from babel.messages.pofile import read_po

from PiFinder.i18n import N_
from PiFinder.ui import callbacks

PYTHON_DIR = Path(__file__).resolve().parent.parent
LOCALE_DIR = PYTHON_DIR / "locale"
LANGUAGES = ["de", "es", "fr", "zh"]
METHOD_MAP = [("**.py", "python"), ("**.html", "jinja2")]
PLACEHOLDER = re.compile(r"\{[^{}]*\}|%\([^)]*\)s|%s")

pytestmark = pytest.mark.unit


def _catalog(lang):
    with open(LOCALE_DIR / lang / "LC_MESSAGES" / "messages.po", "rb") as f:
        return read_po(f)


def _messages(lang):
    return [m for m in _catalog(lang) if m.id]


@pytest.fixture(scope="module")
def extracted_ids():
    ids = set()
    for folder in ("PiFinder", "views"):
        for _file, _line, message, _comments, _context in extract_from_dir(
            str(PYTHON_DIR / folder), METHOD_MAP
        ):
            ids.add(message if isinstance(message, str) else message[0])
    return ids


@pytest.mark.parametrize("lang", LANGUAGES)
def test_no_empty_translation(lang):
    empty = [m.id for m in _messages(lang) if not m.string]
    assert empty == []


@pytest.mark.parametrize("lang", LANGUAGES)
def test_no_fuzzy_translation(lang):
    fuzzy = [m.id for m in _messages(lang) if m.fuzzy]
    assert fuzzy == []


@pytest.mark.parametrize("lang", LANGUAGES)
def test_catalog_has_every_extracted_string(lang, extracted_ids):
    ids = {m.id for m in _messages(lang)}
    assert sorted(extracted_ids - ids) == []


@pytest.mark.parametrize("lang", LANGUAGES)
def test_translation_keeps_placeholders(lang):
    wrong = [
        (m.id, m.string)
        for m in _messages(lang)
        if sorted(PLACEHOLDER.findall(m.id)) != sorted(PLACEHOLDER.findall(m.string))
    ]
    assert wrong == []


@pytest.mark.parametrize("lang", LANGUAGES)
def test_translation_keeps_line_count(lang):
    wrong = [
        (m.id, m.string)
        for m in _messages(lang)
        if m.id.count("\n") != m.string.count("\n")
    ]
    assert wrong == []


@pytest.mark.parametrize("lang", LANGUAGES)
def test_compiled_catalog_matches_po(lang):
    translation = gettext.translation("messages", str(LOCALE_DIR), languages=[lang])
    stale = [m.id for m in _messages(lang) if translation.gettext(m.id) != m.string]
    assert stale == []


def test_extraction_finds_marked_strings(extracted_ids):
    # Title-bar strings (N_), labels built from a key, and a template string.
    for text in (
        "DATA PACKS",
        "SOFTWARE",
        "NOTES",
        "ALIGN DAY",
        "POLAR ALIGN",
        "SQM CAL",
        "Install",
        "Stable",
        "Rollback",
        "{done}/{total} paths",
        "{title} (invalid build)",
        "ON",
        "OFF",
        "Folder created",
    ):
        assert text in extracted_ids


def test_test_mode_suffix_is_translated(monkeypatch):
    monkeypatch.setattr(builtins, "_", lambda text: f"<{text}>")
    config = SimpleNamespace(get_option=lambda _key, _default=None: True)
    assert callbacks.test_mode_suffix(SimpleNamespace(config_object=config)) == (
        " <ON>"
    )
    config = SimpleNamespace(get_option=lambda _key, _default=None: False)
    assert callbacks.test_mode_suffix(SimpleNamespace(config_object=config)) == (
        " <OFF>"
    )


def test_n_marker_returns_the_string_unchanged():
    assert N_("SQM CAL") == "SQM CAL"
