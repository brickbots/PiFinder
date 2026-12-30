"""
The diagnostics report as QR codes, for photos or a video (ADR 0065).

The user takes a photo of each page, or films the screen for 10 seconds, and
sends the files. diag_decode.py reads them. The device needs no network.

- The text is compressed with LZMA. A CRC32 finds a wrong result.
- The data is cut into K pieces of the same size. Frame n < K holds piece n.
  Frame n >= K holds the XOR of a set of pieces that n selects (a fountain
  code). The decoder solves these equations, so any K independent frames give
  the data, and a frame that the video lost is no problem.
- The photo pages are the frames 0 to K-1. The video shows a loop of
  VIDEO_FRAMES frames, so each piece is in it about twice.
- The bytes are Base45 (RFC 9285), so each frame is a QR code in alphanumeric
  mode. Any QR reader reads it.
- Each frame starts with a header: "PF1", the bundle ID (3 characters), K and
  the frame number (2 Base45 digits each).
- A photo gets one screen pixel for each module on a small screen, and 2 on a
  screen of 200 pixels or more, which has smaller pixels. A phone video has
  fewer pixels than a photo, so the video uses 2 and 3.

Standard library only, so that the decoder can import it without the app.
"""

from __future__ import annotations

import hashlib
import lzma
import os
import zlib
from typing import Callable, Dict, Iterable, List, Sequence, Tuple, TypeVar

B45 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ $%*+-./:"
MAGIC = "PF1"
HEADER_CHARS = len(MAGIC) + 3 + 2 + 2
# The frame number has 2 Base45 digits.
MAX_FRAMES = len(B45) ** 2
# The QR codes use ECC M (15 %): a photo of a screen can have a reflection.
# Alphanumeric characters in each QR version at ECC M (index 0 is version 1).
CAPACITY_M = (
    20, 38, 61, 90, 122, 154, 178, 221, 262, 311,
    366, 419, 483, 528, 600, 656, 734, 816, 909, 970,
    1035, 1134, 1248, 1326, 1451, 1542, 1637, 1732, 1839, 1994,
    2113, 2238, 2369, 2506, 2632, 2780, 2894, 3054, 3220, 3391,
)  # fmt: skip
QUIET_MODULES = 2
# Under the code, a bar shows the page number or the place in the video loop.
BAR_PIXELS = 4
# The video: VIDEO_FRAMES frames in a loop of 10 s. Each piece is in the loop
# twice, so a video of 10 s gives the data also if it loses frames.
VIDEO_FPS = 8
VIDEO_FRAMES = 80
VIDEO_PIECES = VIDEO_FRAMES // 2
# fit() tries these (warning lines, last log lines) of the report, the most
# first. A photo page holds about 1 KB, the video about 8 to 17 KB.
PHOTO_STEPS = ((40, 0), (25, 0), (15, 0), (8, 0), (3, 0), (0, 0))
VIDEO_STEPS = (
    (200, 3000), (200, 2000), (100, 1200), (100, 800), (40, 500),
    (40, 250), (40, 100), (40, 0), (15, 0), (3, 0), (0, 0),
)  # fmt: skip
# LZMA2 with a small dictionary: the text is small, and the Pi has little RAM.
_FILTERS = [{"id": lzma.FILTER_LZMA2, "preset": 9, "dict_size": 1 << 20}]
# Upper bound on decompressed report size to prevent LZMA decompression bombs.
MAX_UNPACKED_BYTES = 2 * 1024 * 1024
# The fill after the data. qrcode 8.2 fails (glog(0)) on a block of only zero
# bits, so the fill is not zero.
_FILL = b"\xa5"

Step = TypeVar("Step")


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
        raise ValueError("the frames do not fit together (CRC)")
    decompressor = lzma.LZMADecompressor(format=lzma.FORMAT_RAW, filters=_FILTERS)
    try:
        raw = decompressor.decompress(body, max_length=MAX_UNPACKED_BYTES)
    except lzma.LZMAError as e:
        raise ValueError(f"corrupt compressed data ({e})") from None
    if not decompressor.eof:
        raise ValueError("unpacked data exceeds limit")
    return raw.decode("utf-8", "replace")


def layout(width: int, height: int, video: bool = False) -> Tuple[int, int]:
    """(pixels for each module, QR version) for a screen area."""
    scale = (2 if video else 1) + (min(width, height) >= 200)
    modules = min(width, height - BAR_PIXELS) // scale - 2 * QUIET_MODULES
    return scale, max(1, min(40, (modules - 17) // 4))


def piece_bytes(version: int) -> int:
    """The data bytes in one frame. Base45 makes 3 characters of 2 bytes."""
    return (CAPACITY_M[version - 1] - HEADER_CHARS) // 3 * 2


def split(text: str, version: int) -> List[bytes]:
    """The pieces of the packed text, for frames of one QR version."""
    packed = pack(text)
    data = len(packed).to_bytes(3, "big") + packed
    size = piece_bytes(version)
    data += _FILL * (-len(data) % size)
    return [data[i : i + size] for i in range(0, len(data), size)]


def fit(
    make_text: Callable[[Step], str],
    steps: Sequence[Step],
    version: int,
    max_pieces: int,
) -> List[bytes]:
    """The pieces of the longest text, of make_text(step), with at most
    `max_pieces` pieces."""
    for step in steps:
        pieces = split(make_text(step), version)
        if len(pieces) <= max_pieces:
            return pieces
    # The shortest text is still too long: cut it.
    text = make_text(steps[-1])
    while True:
        text = text[: len(text) * 3 // 4]
        pieces = split(text, version)
        if len(pieces) <= max_pieces or not text:
            return pieces


def _num(n: int) -> str:
    return B45[n // 45] + B45[n % 45]


def _unnum(text: str) -> int:
    return B45.index(text[0]) * 45 + B45.index(text[1])


def _mask(number: int, count: int) -> int:
    """The pieces in frame `number` (>= count), as bits. Never 0."""
    digest = b""
    while len(digest) * 8 < count:
        block = len(digest) // 64
        digest += hashlib.blake2b(
            number.to_bytes(4, "big") + block.to_bytes(4, "big"), digest_size=64
        ).digest()
    return int.from_bytes(digest, "big") & ((1 << count) - 1) or 1


def frames(pieces: List[bytes], count: int) -> List[str]:
    """The QR texts of frames 0 to count - 1. The first frames are the pieces."""
    if not 0 < len(pieces) <= count <= MAX_FRAMES:
        raise ValueError(f"{len(pieces)} pieces in {count} frames")
    k = len(pieces)
    values = [int.from_bytes(piece, "big") for piece in pieces]
    bundle = b45encode(os.urandom(2))
    texts = []
    for number in range(count):
        if number < k:
            value = values[number]
        else:
            mask, value = _mask(number, k), 0
            for i in range(k):
                if mask >> i & 1:
                    value ^= values[i]
        data = value.to_bytes(len(pieces[0]), "big")
        texts.append(f"{MAGIC}{bundle}{_num(k)}{_num(number)}{b45encode(data)}")
    return texts


def _solve(count: int, payloads: Dict[int, str]) -> str:
    """The text of the frames of one bundle. Gaussian elimination over GF(2):
    each row is (pieces as bits, XOR of these pieces), with one pivot bit."""
    if count <= 0:
        raise ValueError("invalid frame count")
    rows: Dict[int, Tuple[int, int]] = {}
    size = 0
    for number, payload in payloads.items():
        try:
            data = b45decode(payload)
        except ValueError:
            continue
        if not data:
            continue
        if size == 0:
            size = len(data)
        elif len(data) != size:
            raise ValueError("inconsistent frame sizes")
        mask = 1 << number if number < count else _mask(number, count)
        value = int.from_bytes(data, "big")
        for pivot, (row_mask, row_value) in rows.items():
            if mask >> pivot & 1:
                mask, value = mask ^ row_mask, value ^ row_value
        if not mask:
            continue
        pivot = mask.bit_length() - 1
        for other, (row_mask, row_value) in list(rows.items()):
            if row_mask >> pivot & 1:
                rows[other] = (row_mask ^ mask, row_value ^ value)
        rows[pivot] = (mask, value)
    if len(rows) < count:
        if all(number < count for number in payloads):
            missing = [i + 1 for i in range(count) if i not in payloads]
            raise ValueError(f"missing pages: {missing} of {count}")
        raise ValueError(
            f"{len(rows)} of {count} pieces: the video must be longer or sharper"
        )
    data = b"".join(rows[i][1].to_bytes(size, "big") for i in range(count))
    return unpack(data[3 : 3 + int.from_bytes(data[:3], "big")])


def decode_frames(texts: Iterable[str]) -> str:
    """
    The report of the QR texts of photos or video frames, in any order. A
    frame that occurs more than once is no problem. Of more than one complete
    report, the longest.
    """
    bundles: Dict[Tuple[str, int, int], Dict[int, str]] = {}
    for text in texts:
        if not text.startswith(MAGIC) or len(text) < HEADER_CHARS:
            continue
        try:
            count = _unnum(text[6:8])
            number = _unnum(text[8:10])
            payload = text[HEADER_CHARS:]
            data = b45decode(payload)
        except ValueError:
            continue
        if count <= 0 or not data:
            continue
        bundle = text[len(MAGIC) : len(MAGIC) + 3]
        bundles.setdefault((bundle, count, len(data)), {})[number] = payload
    if not bundles:
        raise ValueError("no PiFinder diagnostics QR code")
    reports, faults = [], []
    for (_bundle, count, _size), payloads in bundles.items():
        try:
            reports.append(_solve(count, payloads))
        except ValueError as e:
            faults.append(str(e))
    if reports:
        return max(reports, key=len)
    raise ValueError("; ".join(faults))
