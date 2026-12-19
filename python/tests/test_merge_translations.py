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
