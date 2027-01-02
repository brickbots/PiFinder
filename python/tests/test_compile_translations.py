"""PiFinder.compile_translations: messages.mo from messages.po."""

import gettext
import os
import subprocess
import sys

import pytest
from babel.messages.pofile import PoFileError

from PiFinder.compile_translations import LOCALE_DIR, compile_translations

pytestmark = pytest.mark.unit

HEADER = 'msgid ""\nmsgstr "Content-Type: text/plain; charset=UTF-8\\n"\n\n'


@pytest.fixture
def po(tmp_path):
    folder = tmp_path / "de" / "LC_MESSAGES"
    folder.mkdir(parents=True)
    path = folder / "messages.po"
    path.write_text(HEADER + 'msgid "Moon"\nmsgstr "Mond"\n')
    return path


def translated(po):
    with open(po.with_suffix(".mo"), "rb") as f:
        return gettext.GNUTranslations(f).gettext("Moon")


def test_a_missing_file_is_made(po, tmp_path):
    compile_translations(tmp_path)
    assert translated(po) == "Mond"
    assert sorted(p.name for p in po.parent.iterdir()) == ["messages.mo", "messages.po"]


def test_an_old_file_is_made_again(po, tmp_path):
    compile_translations(tmp_path)
    po.write_text(HEADER + 'msgid "Moon"\nmsgstr "Der Mond"\n')
    made = po.with_suffix(".mo").stat().st_mtime_ns
    os.utime(po, ns=(made + 1, made + 1))
    compile_translations(tmp_path)
    assert translated(po) == "Der Mond"


def test_a_current_file_stays(po, tmp_path):
    # In the Nix store all files have the same time, and nobody can write there.
    mo = po.with_suffix(".mo")
    mo.write_bytes(b"compiled")
    os.utime(po, (1, 1))
    os.utime(mo, (1, 1))
    compile_translations(tmp_path)
    assert mo.read_bytes() == b"compiled"


def test_a_fault_in_the_po_file_is_an_error(po, tmp_path):
    po.write_text(HEADER + '<<<<<<< ours\nmsgid "Moon"\nmsgstr "Mond"\n')
    with pytest.raises(PoFileError):
        compile_translations(tmp_path)
    assert not po.with_suffix(".mo").exists()


def test_babel_does_not_load_when_all_files_are_current():
    compile_translations()
    code = (
        "import sys; from PiFinder.compile_translations import *; "
        "compile_translations(); sys.exit('babel' in sys.modules)"
    )
    subprocess.run([sys.executable, "-c", code], cwd=LOCALE_DIR.parent, check=True)
