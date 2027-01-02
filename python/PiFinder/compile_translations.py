"""
Compile the translations in ``locale`` for gettext.

gettext reads ``messages.mo``, which is made from ``messages.po``. The .mo
files are not in the repository. The NixOS build makes them for the device:

    python -m PiFinder.compile_translations locale

In a checkout, the app and the tests call ``compile_translations()`` at their
start.
"""

import os
import sys
from pathlib import Path

from PiFinder import lazy_import

# Babel loads only when a file must be compiled, so the start stays fast.
mofile = lazy_import.lazy_module("babel.messages.mofile")
pofile = lazy_import.lazy_module("babel.messages.pofile")

LOCALE_DIR = Path(__file__).resolve().parent.parent / "locale"


def compile_translations(locale_dir: Path = LOCALE_DIR) -> None:
    """Make messages.mo for each language where it is missing or older than
    messages.po. A fault in a messages.po raises an exception."""
    for po in sorted(locale_dir.glob("*/LC_MESSAGES/messages.po")):
        mo = po.with_suffix(".mo")
        if mo.exists() and mo.stat().st_mtime_ns >= po.stat().st_mtime_ns:
            continue
        with open(po, "rb") as source:
            catalog = pofile.read_po(
                source, locale=po.parent.parent.name, abort_invalid=True
            )
        # Several test processes can compile at the same time, so the complete
        # file replaces the old one in one step.
        new = mo.with_suffix(f".{os.getpid()}.tmp")
        with open(new, "wb") as target:
            mofile.write_mo(target, catalog)
        new.replace(mo)


if __name__ == "__main__":
    compile_translations(Path(sys.argv[1]))
