"""
The diagnostics summary as QR codes for a photo (ADR 0056).

The user takes a photo of each page and sends the photos. diag_decode.py
reads them. The device needs no network for this.

- The text is compressed with LZMA. A CRC32 finds a missing or wrong page.
- The bytes are Base45 (RFC 9285), so each page is a QR code in alphanumeric
  mode. Any QR reader reads it.
- Each page starts with a header: "PF1", the bundle ID (3 characters), the
  page index and the page count (1 character each, a Base45 digit).
- Each screen pixel is one module on a small screen. A screen of 200 pixels or
  more has smaller pixels, so it uses 2 pixels for each module.

Standard library only, so that the decoder can import it without the app.
"""

from __future__ import annotations

import lzma
import os
import zlib
from typing import Callable, Dict, Iterable, List, Tuple

B45 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ $%*+-./:"
MAGIC = "PF1"
HEADER_CHARS = len(MAGIC) + 3 + 2
MAX_PAGES = len(B45) - 1
# The QR codes use ECC M (15 %): a photo of a screen can have a reflection.
# Alphanumeric characters in each QR version at ECC M (index 0 is version 1).
CAPACITY_M = (
    20, 38, 61, 90, 122, 154, 178, 221, 262, 311,
    366, 419, 483, 528, 600, 656, 734, 816, 909, 970,
    1035, 1134, 1248, 1326, 1451, 1542, 1637, 1732, 1839, 1994,
    2113, 2238, 2369, 2506, 2632, 2780, 2894, 3054, 3220, 3391,
)  # fmt: skip
QUIET_MODULES = 2
# Under the code, a bar shows the page number.
BAR_PIXELS = 4
# fit_pages() tries these numbers of log lines, the most first.
LOG_LINE_STEPS = (40, 25, 15, 8, 3, 0)
# LZMA2 with a small dictionary: the text is small, and the Pi has little RAM.
_FILTERS = [{"id": lzma.FILTER_LZMA2, "preset": 9, "dict_size": 1 << 20}]


def b45encode(data: bytes) -> str:
    out = []
    for i in range(0, len(data), 2):
        if i + 1 < len(data):
            n = data[i] * 256 + data[i + 1]
            out.append(B45[n % 45] + B45[n // 45 % 45] + B45[n // 2025])
        else:
            n = data[i]
            out.append(B45[n % 45] + B45[n // 45])
    return "".join(out)


def b45decode(text: str) -> bytes:
    try:
        values = [B45.index(c) for c in text]
    except ValueError:
        raise ValueError("not Base45") from None
    out = bytearray()
    for i in range(0, len(values), 3):
        group = values[i : i + 3]
        if len(group) == 3:
            n = group[0] + group[1] * 45 + group[2] * 2025
            if n > 0xFFFF:
                raise ValueError("not Base45")
            out += bytes((n >> 8, n & 0xFF))
        elif len(group) == 2:
            n = group[0] + group[1] * 45
            if n > 0xFF:
                raise ValueError("not Base45")
            out.append(n)
        else:
            raise ValueError("not Base45")
    return bytes(out)


def pack(text: str) -> bytes:
    data = lzma.compress(text.encode(), format=lzma.FORMAT_RAW, filters=_FILTERS)
    return zlib.crc32(data).to_bytes(4, "big") + data


def unpack(data: bytes) -> str:
    crc, body = data[:4], data[4:]
    if len(data) < 4 or zlib.crc32(body).to_bytes(4, "big") != crc:
        raise ValueError("the pages do not fit together (CRC)")
    return lzma.decompress(body, format=lzma.FORMAT_RAW, filters=_FILTERS).decode(
        "utf-8", "replace"
    )


def layout(width: int, height: int) -> Tuple[int, int]:
    """(pixels for each module, QR version) for a screen area."""
    scale = 1 if min(width, height) < 200 else 2
    modules = min(width, height - BAR_PIXELS) // scale - 2 * QUIET_MODULES
    return scale, max(1, min(40, (modules - 17) // 4))


def page_bytes(version: int) -> int:
    """The data bytes on one page. Base45 makes 3 characters of 2 bytes."""
    return (CAPACITY_M[version - 1] - HEADER_CHARS) // 3 * 2


def pages(text: str, version: int) -> List[str]:
    """The QR texts of `text`. More than MAX_PAGES pages is a ValueError."""
    data = pack(text)
    size = page_bytes(version)
    chunks = [data[i : i + size] for i in range(0, len(data), size)]
    if len(chunks) > MAX_PAGES:
        raise ValueError(f"{len(chunks)} pages")
    bundle = b45encode(os.urandom(2))
    count = B45[len(chunks)]
    return [
        f"{MAGIC}{bundle}{B45[i]}{count}{b45encode(chunk)}"
        for i, chunk in enumerate(chunks)
    ]


def fit_pages(
    make_text: Callable[[int], str], version: int, max_pages: int
) -> List[str]:
    """
    The pages of the longest text that fits on `max_pages` pages.
    `make_text(n)` gives the text with n lines of each log.
    """
    for log_lines in LOG_LINE_STEPS:
        try:
            result = pages(make_text(log_lines), version)
        except ValueError:
            continue
        if len(result) <= max_pages:
            return result
    # Without the logs, the text is still too long: cut it.
    text = make_text(0)
    while True:
        text = text[: len(text) * 3 // 4]
        result = pages(text, version)
        if len(result) <= max_pages:
            return result


def join_pages(texts: Iterable[str]) -> str:
    """
    The text of all pages of one bundle, in any order. A page that occurs
    more than once (two photos, or frames of a video) is no problem.
    """
    found: Dict[str, Dict[int, bytes]] = {}
    counts: Dict[str, int] = {}
    for text in texts:
        if not text.startswith(MAGIC) or len(text) < HEADER_CHARS:
            continue
        bundle = text[len(MAGIC) : len(MAGIC) + 3]
        index = B45.index(text[HEADER_CHARS - 2])
        counts[bundle] = B45.index(text[HEADER_CHARS - 1])
        found.setdefault(bundle, {})[index] = b45decode(text[HEADER_CHARS:])
    if not found:
        raise ValueError("no PiFinder diagnostics QR code")
    if len(found) > 1:
        raise ValueError(f"pages of {len(found)} different reports")
    bundle, chunks = found.popitem()
    missing = [i + 1 for i in range(counts[bundle]) if i not in chunks]
    if missing:
        raise ValueError(f"missing pages: {missing} of {counts[bundle]}")
    return unpack(b"".join(chunks[i] for i in range(counts[bundle])))
