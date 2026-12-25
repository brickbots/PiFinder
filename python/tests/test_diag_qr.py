"""The diagnostics QR pages, and a read of each screen QR code with zxing-cpp."""

import lzma
import random
import string
import subprocess
import sys
import zlib

import pytest
from PIL import Image

# Installs the _() gettext builtin the UI modules rely on; must precede ui imports.
import PiFinder.i18n  # noqa: F401

from PiFinder import diag_decode, diag_qr, login_code
from PiFinder.displays import DisplayHeadless, DisplayHeadless176, DisplayHeadless320
from PiFinder.ui.value_screen import qr_fixed_image, qr_image
from PiFinder.ui.wifi_connect import wifi_qr_text

pytestmark = pytest.mark.unit

DISPLAYS = [DisplayHeadless, DisplayHeadless176, DisplayHeadless320]


def report_text(size, seed=1):
    """Log-like text that does not compress to nothing."""
    rng = random.Random(seed)
    words = ["camera", "solver", "GPS", "IMU", "timeout", "error", "frame", "lock"]
    lines = []
    while sum(map(len, lines)) < size:
        number = "".join(rng.choices(string.digits, k=6))
        lines.append(f"2026-12-15 10:{number[:2]} {' '.join(rng.choices(words, k=6))}")
    return "\n".join(lines)


@pytest.mark.parametrize(
    "data, text",
    [(b"AB", "BB8"), (b"Hello!!", "%69 VD92EX0"), (b"base-45", "UJCLQE7W581")],
)
def test_base45_examples_of_rfc_9285(data, text):
    assert diag_qr.b45encode(data) == text
    assert diag_qr.b45decode(text) == data


@pytest.mark.parametrize("text", ["GGW", "a", "ZZZZ", "abc"])
def test_wrong_base45(text):
    with pytest.raises(ValueError):
        diag_qr.b45decode(text)


def test_a_changed_byte_fails_the_check():
    data = bytearray(diag_qr.pack("report"))
    data[-1] ^= 1
    with pytest.raises(ValueError):
        diag_qr.unpack(bytes(data))


def test_unpack_rejects_corrupt_lzma_with_valid_crc():
    body = b"not valid lzma2 stream"
    data = zlib.crc32(body).to_bytes(4, "big") + body
    with pytest.raises(ValueError, match="corrupt compressed data"):
        diag_qr.unpack(data)


def test_unpack_rejects_decompression_bomb():
    bomb = lzma.compress(
        b"\x00" * (diag_qr.MAX_UNPACKED_BYTES + 1024),
        format=lzma.FORMAT_RAW,
        filters=diag_qr._FILTERS,
    )
    data = zlib.crc32(bomb).to_bytes(4, "big") + bomb
    with pytest.raises(ValueError, match="exceeds limit"):
        diag_qr.unpack(data)


def test_malformed_frames_and_bundle_collisions():
    # count == 0 and empty payload frames are ignored.
    zero_count = f"{diag_qr.MAGIC}ABC0000BB8"
    empty_payload = f"{diag_qr.MAGIC}ABC0100"
    with pytest.raises(ValueError, match="no PiFinder"):
        diag_qr.decode_frames([zero_count, empty_payload])

    # Direct _solve with mismatched sizes raises ValueError, never OverflowError.
    with pytest.raises(ValueError, match="inconsistent frame sizes"):
        diag_qr._solve(2, {0: diag_qr.b45encode(b"AAAA"), 1: diag_qr.b45encode(b"BB")})
    with pytest.raises(ValueError, match="invalid frame count"):
        diag_qr._solve(0, {})

    # Two valid bundles sharing a 3-char bundle ID but different sizes/counts do not collide.
    text_a = report_text(500, seed=10)
    text_b = report_text(4000, seed=11)
    frames_a = diag_qr.frames(diag_qr.split(text_a, 10), len(diag_qr.split(text_a, 10)))
    frames_b = diag_qr.frames(diag_qr.split(text_b, 16), len(diag_qr.split(text_b, 16)))
    # Force identical 3-char bundle prefix.
    same_id = frames_a[0][3:6]
    frames_b = [f"{f[:3]}{same_id}{f[6:]}" for f in frames_b]
    assert diag_qr.decode_frames(frames_a + frames_b) == text_b


def test_fit_terminates_on_tiny_version():
    # Version 1 has 6 data bytes per piece, so even empty text needs > 1 piece.
    pieces = diag_qr.fit(lambda _step: "hello world", [(0, 0)], version=1, max_pieces=1)
    assert len(pieces) >= 1


def test_video_frames_caps_duration_and_resolves_path(monkeypatch, tmp_path):
    called = []

    def fake_run(cmd, check=False):
        called.append((cmd, check))

    monkeypatch.setattr(diag_decode.subprocess, "run", fake_run)
    video = tmp_path / "-weird:name.mp4"
    video.write_bytes(b"")
    diag_decode.video_frames(video, tmp_path)
    assert len(called) == 1
    cmd, check = called[0]
    assert check is True
    assert "-t" in cmd and cmd[cmd.index("-t") + 1] == str(
        diag_decode.MAX_VIDEO_SECONDS
    )
    assert cmd[cmd.index("-i") + 1] == str(video.resolve())


def test_diag_decode_main_handles_errors_cleanly(monkeypatch, tmp_path):
    # Missing file -> OSError -> SystemExit with message (exit code 1).
    monkeypatch.setattr(sys, "argv", ["diag_decode", str(tmp_path / "missing.png")])
    with pytest.raises(SystemExit, match="Cannot make the report:"):
        diag_decode.main()

    # Corrupt image -> UnidentifiedImageError -> SystemExit with message.
    bad_img = tmp_path / "bad.png"
    bad_img.write_text("not an image")
    monkeypatch.setattr(sys, "argv", ["diag_decode", str(bad_img)])
    with pytest.raises(SystemExit, match="Cannot make the report:"):
        diag_decode.main()

    # ffmpeg failure -> CalledProcessError -> SystemExit with message.
    bad_vid = tmp_path / "bad.mp4"
    bad_vid.write_bytes(b"")
    monkeypatch.setattr(
        diag_decode.subprocess,
        "run",
        lambda *a, **kw: (_ for _ in ()).throw(
            subprocess.CalledProcessError(1, ["ffmpeg"])
        ),
    )
    monkeypatch.setattr(sys, "argv", ["diag_decode", str(bad_vid)])
    with pytest.raises(SystemExit, match="Cannot make the report:"):
        diag_decode.main()


@pytest.mark.parametrize(
    "size, video, expected",
    [
        ((128, 128), False, (1, 25)),
        ((176, 176), False, (1, 37)),
        ((320, 240), False, (2, 24)),
        ((128, 128), True, (2, 10)),
        ((176, 176), True, (2, 16)),
        ((320, 240), True, (3, 14)),
    ],
)
def test_layout(size, video, expected):
    assert diag_qr.layout(*size, video=video) == expected


def test_pages_in_any_order_and_twice():
    text = report_text(20000)
    pieces = diag_qr.split(text, 10)
    pages = diag_qr.frames(pieces, len(pieces))
    assert len(pages) > 2
    shuffled = pages[::-1] + pages[:1]
    assert diag_qr.decode_frames(shuffled) == text


def test_a_missing_page():
    pieces = diag_qr.split(report_text(20000), 10)
    pages = diag_qr.frames(pieces, len(pieces))
    with pytest.raises(ValueError, match=f"missing pages: \\[2\\] of {len(pages)}"):
        diag_qr.decode_frames(pages[:1] + pages[2:])
    with pytest.raises(ValueError, match="no PiFinder"):
        diag_qr.decode_frames(["WIFI:S:Home;;"])


def test_of_two_reports_the_longer_complete_one():
    short, long = report_text(2000), report_text(20000, seed=2)
    pieces = diag_qr.split(short, 10)
    photos = diag_qr.frames(pieces, len(pieces))
    video = diag_qr.frames(diag_qr.split(long, 10), 40)
    assert diag_qr.decode_frames(photos + video) == long
    assert diag_qr.decode_frames(photos + video[:3]) == short


def test_the_video_gives_the_data_with_lost_frames():
    text = report_text(30000)
    pieces = diag_qr.split(text, 10)
    count = len(pieces)
    video = diag_qr.frames(pieces, 2 * count)
    rng = random.Random(3)
    # Most of the pieces themselves are lost: the mixed frames give them.
    kept = video[: count // 4] + rng.sample(video[count:], count - count // 4 + 3)
    rng.shuffle(kept)
    assert diag_qr.decode_frames(kept) == text
    with pytest.raises(ValueError, match="the video must be longer"):
        diag_qr.decode_frames(video[count : 2 * count - 5])


def test_a_frame_of_only_fill_can_be_drawn():
    """qrcode fails on a block of zero bits. The fill must not make one."""
    version = 16
    text = "x"
    pieces = diag_qr.split(text, version)
    assert pieces[0].endswith(diag_qr._FILL * 100)
    for frame in diag_qr.frames(pieces, 3):
        qr_fixed_image(frame, version, 1, diag_qr.QUIET_MODULES)


def test_fit_uses_fewer_log_lines():
    asked = []

    def make_text(step):
        asked.append(step)
        return report_text(400 * step[0] + 200)

    pieces = diag_qr.fit(make_text, diag_qr.PHOTO_STEPS, 25, 2)
    assert len(pieces) <= 2
    assert asked[0] == diag_qr.PHOTO_STEPS[0] and len(asked) > 1


def test_fit_cuts_a_text_that_is_too_long():
    pieces = diag_qr.fit(lambda step: report_text(50000), [(0, 0)], 10, 2)
    assert len(pieces) <= 2
    assert report_text(50000).startswith(
        diag_qr.decode_frames(diag_qr.frames(pieces, 2))
    )


def screen_image(mask, scale=4):
    """The screen as the camera sees it: red light modules, then larger."""
    screen = Image.new("RGB", (mask.width + 8, mask.height + 8))
    screen.paste((255, 0, 0), (4, 4, 4 + mask.width, 4 + mask.height), mask)
    return screen.resize(
        (screen.width * scale, screen.height * scale), Image.Resampling.NEAREST
    )


@pytest.mark.parametrize("video", [False, True])
@pytest.mark.parametrize("display_cls", DISPLAYS)
def test_each_diagnostics_frame_is_readable(display_cls, video):
    display = display_cls()
    scale, version = diag_qr.layout(display.resX, display.resY, video)
    pieces = diag_qr.split(report_text(3000), version)
    found = []
    for frame in diag_qr.frames(pieces, len(pieces) + video):
        mask = qr_fixed_image(frame, version, scale, diag_qr.QUIET_MODULES)
        assert mask.width <= display.resX
        assert mask.height <= display.resY - diag_qr.BAR_PIXELS
        found += diag_decode.read_image(screen_image(mask))
    assert len(found) == len(pieces) + video
    assert diag_qr.decode_frames(found) == report_text(3000)


@pytest.mark.parametrize("video", [False, True])
@pytest.mark.parametrize("display_cls", DISPLAYS)
def test_a_full_frame_fits_its_version(display_cls, video):
    display = display_cls()
    scale, version = diag_qr.layout(display.resX, display.resY, video)
    text = diag_qr.B45[:45] * 100
    frame = diag_qr.MAGIC + text[: diag_qr.CAPACITY_M[version - 1] - 3]
    mask = qr_fixed_image(frame, version, scale, diag_qr.QUIET_MODULES)
    assert diag_decode.read_image(screen_image(mask)) == [frame]


@pytest.mark.parametrize("display_cls", DISPLAYS)
@pytest.mark.parametrize(
    "text",
    [
        wifi_qr_text("PiFinder-AB12", "abcd-efgh-jkmn"),
        login_code.login_url("10.10.10.1", ("x" * 16, 0.0)),
    ],
)
def test_the_wifi_and_web_login_codes_are_readable(display_cls, text):
    display = display_cls()
    top = display.titlebar_height
    mask = qr_image(text, display.resX, display.resY - top)
    assert diag_decode.read_image(screen_image(mask, scale=2)) == [text]
