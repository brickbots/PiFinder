"""scripts/merge_translations.py: the merge of conflicts in .po files."""

import importlib.util
import io
from pathlib import Path

import pytest
from babel.messages.pofile import read_po

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "merge_translations.py"
spec = importlib.util.spec_from_file_location("merge_translations", SCRIPT)
assert spec is not None and spec.loader is not None
merge_translations = importlib.util.module_from_spec(spec)
spec.loader.exec_module(merge_translations)

pytestmark = pytest.mark.unit

HEADER = """msgid ""
msgstr ""
"Content-Type: text/plain; charset=utf-8\\n"

msgid "Old"
msgstr "Alt"

"""


def _entry(msgid, msgstr):
    return f'msgid "{msgid}"\nmsgstr "{msgstr}"\n'


def _messages(po_bytes):
    catalog = read_po(io.BytesIO(po_bytes))
    return {m.id: m.string for m in catalog if m.id}, catalog


def test_git_conflict_keeps_both_sides():
    text = (
        HEADER
        + "<<<<<<< HEAD\n"
        + _entry("Mount", "Montierung")
        + "=======\n"
        + _entry("Sat groups", "Sat-Gruppen")
        + ">>>>>>> feature\n"
    )
    merged, differ = merge_translations.merge_po(text)
    messages, _catalog = _messages(merged)
    assert messages == {
        "Old": "Alt",
        "Mount": "Montierung",
        "Sat groups": "Sat-Gruppen",
    }
    assert differ == []


def test_diff3_base_is_not_a_side():
    text = (
        HEADER
        + "<<<<<<< HEAD\n"
        + _entry("Mount", "Montierung")
        + "||||||| base\n"
        + _entry("Gone", "Weg")
        + "=======\n"
        + _entry("Sky", "Himmel")
        + ">>>>>>> feature\n"
    )
    messages, _catalog = _messages(merge_translations.merge_po(text)[0])
    assert set(messages) == {"Old", "Mount", "Sky"}


def test_diff_style_markers():
    text = (
        HEADER
        + "<<<<<<< conflict 1 of 1\n"
        + "%%%%%%% diff from base\n"
        + "\\\\\\\\\\\\\\        to side #1\n"
        + "+"
        + _entry("Mount", "Montierung").replace("\n", "\n+", 1)
        + "+++++++ side #2\n"
        + _entry("Sky", "Himmel")
        + ">>>>>>> conflict 1 of 1 ends\n"
    )
    messages, _catalog = _messages(merge_translations.merge_po(text)[0])
    assert set(messages) == {"Old", "Mount", "Sky"}


def test_same_message_keeps_the_first_translation():
    text = (
        HEADER
        + "<<<<<<< HEAD\n"
        + _entry("Setup", "Einrichtung")
        + "=======\n"
        + _entry("Setup", "Aufbau")
        + ">>>>>>> feature\n"
    )
    merged, differ = merge_translations.merge_po(text)
    messages, _catalog = _messages(merged)
    assert messages["Setup"] == "Einrichtung"
    assert differ == ["Setup"]


def test_obsolete_entry_in_use_again_is_removed():
    text = (
        HEADER
        + "<<<<<<< HEAD\n"
        + '#~ msgid "Exposure"\n#~ msgstr "Belichtung"\n'
        + "=======\n"
        + _entry("Exposure", "Belichtung")
        + ">>>>>>> feature\n"
    )
    messages, catalog = _messages(merge_translations.merge_po(text)[0])
    assert messages["Exposure"] == "Belichtung"
    assert not catalog.obsolete


def test_unfinished_conflict_is_an_error():
    with pytest.raises(ValueError):
        merge_translations.split_sides(HEADER + "<<<<<<< HEAD\n" + _entry("a", "b"))


def test_catalogs_of_the_repository_have_no_conflict():
    for po_path in merge_translations.LOCALE_DIR.glob("*/LC_MESSAGES/messages.po"):
        assert not merge_translations.has_conflict(po_path.read_text("utf-8"))


def test_duplicate_message_without_conflict_is_removed():
    """Both branches added "a" at another place: no conflict marker, two
    entries. The first entry stays; a different translation is listed."""
    text = (
        HEADER
        + _entry("a", "A1")
        + "\n"
        + _entry("b", "B")
        + "\n"
        + _entry("a", "A2")
        + "\n"
        + '#~ msgid "a"\n#~ msgstr "old"\n'
    )
    result, removed, differ = merge_translations.remove_duplicates(text)
    assert removed == ["a"]
    assert differ == ["a"]
    assert result.splitlines().count('msgid "a"') == 1
    assert 'msgstr "A1"' in result and 'msgstr "A2"' not in result
    # The obsolete entry is not a copy of the active one.
    assert '#~ msgid "a"' in result
    messages, _catalog = _messages(result.encode())
    assert messages["a"] == "A1" and messages["b"] == "B"


def test_multi_line_duplicate_is_found():
    entry = 'msgid ""\n"Two\\n"\n"lines"\nmsgstr ""\n"Zwei\\n"\n"Zeilen"\n'
    text = HEADER + entry + "\n" + entry
    result, removed, differ = merge_translations.remove_duplicates(text)
    assert removed == ["Two\\nlines"]
    assert differ == []
    assert result.count('"Two\\n"') == 1


def test_same_msgid_in_another_context_is_not_a_duplicate():
    text = (
        HEADER
        + 'msgctxt "menu"\n'
        + _entry("a", "A")
        + "\n"
        + 'msgctxt "button"\n'
        + _entry("a", "B")
    )
    _result, removed, _differ = merge_translations.remove_duplicates(text)
    assert removed == []


def test_catalogs_of_the_repository_have_no_duplicate_message():
    """Babel reads a duplicate without an error, so this test reads the
    text of each catalog."""
    for po_path in merge_translations.LOCALE_DIR.glob("*/LC_MESSAGES/messages.po"):
        _text, removed, _differ = merge_translations.remove_duplicates(
            po_path.read_text("utf-8")
        )
        assert removed == [], f"{po_path}: {removed}"
