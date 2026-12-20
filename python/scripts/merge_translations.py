#!/usr/bin/env python3
"""
Resolve merge conflicts in the translation catalogs, then compile them.

    python scripts/merge_translations.py

Run it from python/ after a merge that has conflicts in locale/*/LC_MESSAGES.
Two branches that add translations put them at the same place in each .po
file, so nearly every merge conflicts there, and the .mo files are binary.

For each messages.po with conflict markers, the result has the messages of
both sides. A message that both sides have keeps the text of the first side
(ours), and the script lists it. An obsolete entry (#~) whose message is in
use again is removed. Then each messages.po is compiled to its messages.mo,
also where only the .mo file had a conflict.

A merge can also give a message twice with no conflict: both branches add
it, at different places in the file. Babel reads such a file without an
error, so the script also removes each later copy of a message, in each
messages.po, and lists a copy with a different translation.

It reads the conflict markers of git (also the diff3 and zdiff3 styles) and
the snapshot and diff markers of other version control tools. Check the
result with git diff, then mark the files as resolved.
"""

import io
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from babel.messages.catalog import Catalog
from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po, write_po

LOCALE_DIR = Path(__file__).resolve().parent.parent / "locale"

_START = re.compile(r"^<{7,}( |$)")
_END = re.compile(r"^>{7,}( |$)")
_GIT_BASE = re.compile(r"^\|{7,}( |$)")
_GIT_SPLIT = re.compile(r"^={7,}$")
_SNAPSHOT = re.compile(r"^\+{7,}( |$)")
_SNAPSHOT_BASE = re.compile(r"^-{7,}( |$)")
_DIFF = re.compile(r"^%{7,}( |$)")
_DIFF_TO = re.compile(r"^\\{7,}( |$)")


def has_conflict(text: str) -> bool:
    return any(_START.match(line) for line in text.splitlines())


def _sides_of_block(block: List[str]) -> List[str]:
    """The text of each side of one conflict block, without its base."""
    if any(_GIT_SPLIT.match(line) for line in block):
        ours: List[str] = []
        theirs: List[str] = []
        part = ours
        for line in block:
            if _GIT_BASE.match(line):
                part = []  # the base of diff3: not a side
            elif _GIT_SPLIT.match(line):
                part = theirs
            else:
                part.append(line)
        return ["".join(ours), "".join(theirs)]

    sides: List[str] = []
    part: List[str] = []
    kind = None
    for line in block:
        if _SNAPSHOT.match(line) or _SNAPSHOT_BASE.match(line) or _DIFF.match(line):
            if kind in ("snapshot", "diff"):
                sides.append("".join(part))
            part = []
            if _SNAPSHOT.match(line):
                kind = "snapshot"
            elif _DIFF.match(line):
                kind = "diff"
            else:
                kind = "base"
        elif kind == "diff" and _DIFF_TO.match(line):
            continue
        elif kind == "diff":
            # A diff from the base to a side: the side is its context and
            # its added lines.
            if line[:1] in (" ", "+"):
                part.append(line[1:])
            elif line in ("\n", ""):
                part.append(line)
        elif kind == "snapshot":
            part.append(line)
    if kind in ("snapshot", "diff"):
        sides.append("".join(part))
    return sides


def split_sides(text: str) -> Tuple[str, str]:
    """The file as the first side and as the second side of each conflict."""
    first: List[str] = []
    second: List[str] = []
    block: List[str] = []
    in_block = False
    for line in text.splitlines(keepends=True):
        if not in_block and _START.match(line):
            in_block, block = True, []
        elif in_block and _END.match(line):
            in_block = False
            sides = _sides_of_block(block)
            if len(sides) != 2:
                raise ValueError(f"a conflict with {len(sides)} sides")
            first.append(sides[0])
            second.append(sides[1])
        elif in_block:
            block.append(line)
        else:
            first.append(line)
            second.append(line)
    if in_block:
        raise ValueError("a conflict marker with no end")
    return "".join(first), "".join(second)


def union(ours: Catalog, theirs: Catalog) -> List[str]:
    """Add the messages of theirs that ours does not have. Return the
    messages that both have with a different translation."""
    differ = []
    for message in theirs:
        if not message.id:
            continue
        mine = ours.get(message.id, message.context)
        if mine is None:
            ours[message.id] = message
        elif mine.string != message.string:
            differ.append(str(message.id))
    for key in list(ours.obsolete):
        if ours.get(key) is not None:
            del ours.obsolete[key]
    return differ


def merge_po(text: str) -> Tuple[bytes, List[str]]:
    """The merged .po file of a text with conflict markers."""
    first, second = split_sides(text)
    ours = read_po(io.StringIO(first))
    theirs = read_po(io.StringIO(second))
    differ = union(ours, theirs)
    out = io.BytesIO()
    write_po(out, ours)
    return out.getvalue(), differ


_FIELD = re.compile(r'^(msgctxt|msgid|msgstr) ((?:".*"(?:\n|$))+)', re.M)


def _fields(entry: str) -> Dict[str, str]:
    """The msgctxt, msgid and msgstr of one entry, as written in the file
    (the quoted lines joined, escapes not decoded)."""
    return {
        m.group(1): "".join(re.findall(r'"(.*)"', m.group(2)))
        for m in _FIELD.finditer(entry)
    }


def _key(entry: str) -> Optional[Tuple[str, str]]:
    """(msgctxt, msgid) of an active message; None for the header, an
    obsolete entry (#~) or a block that is not a message."""
    if all(line.startswith("#~") for line in entry.splitlines() if line):
        return None
    fields = _fields(entry)
    if not fields.get("msgid"):
        return None
    return fields.get("msgctxt", ""), fields["msgid"]


def remove_duplicates(text: str) -> Tuple[str, List[str], List[str]]:
    """The .po text with only the first entry of each message. Return the
    text, the removed messages and the removed messages that had another
    translation than the entry that stays."""
    kept: List[str] = []
    first: Dict[Tuple[str, str], str] = {}
    removed: List[str] = []
    differ: List[str] = []
    for entry in text.split("\n\n"):
        key = _key(entry)
        if key is None:
            kept.append(entry)
            continue
        if key not in first:
            first[key] = entry
            kept.append(entry)
            continue
        removed.append(key[1])
        if _fields(entry).get("msgstr") != _fields(first[key]).get("msgstr"):
            differ.append(key[1])
    return "\n\n".join(kept), removed, differ


def compile_mo(po_path: Path) -> None:
    with open(po_path, "rb") as f:
        catalog = read_po(f)
    with open(po_path.with_suffix(".mo"), "wb") as f:
        write_mo(f, catalog)


def main() -> int:
    for po_path in sorted(LOCALE_DIR.glob("*/LC_MESSAGES/messages.po")):
        lang = po_path.parent.parent.name
        text = po_path.read_text(encoding="utf-8")
        if has_conflict(text):
            merged, differ = merge_po(text)
            po_path.write_bytes(merged)
            print(f"{lang}: merged the conflicts")
            for message_id in differ:
                print(f"  kept the first translation of: {message_id!r}")
            text = po_path.read_text(encoding="utf-8")
        text, removed, differ = remove_duplicates(text)
        if removed:
            po_path.write_text(text, encoding="utf-8")
            print(f"{lang}: removed {len(removed)} duplicate messages")
            for message_id in differ:
                print(f"  kept the first translation of: {message_id!r}")
        compile_mo(po_path)
        print(f"{lang}: compiled messages.mo")
    return 0


if __name__ == "__main__":
    sys.exit(main())
