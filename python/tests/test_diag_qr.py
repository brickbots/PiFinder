"""The diagnostics QR pages, and a read of each screen QR code with zxing-cpp."""

import random
import string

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


@pytest.mark.parametrize(
    "size, expected",
    [((128, 128), (1, 25)), ((176, 176), (1, 37)), ((320, 240), (2, 24))],
)
def test_layout(size, expected):
    assert diag_qr.layout(*size) == expected


def test_pages_in_any_order_and_twice():
    text = report_text(20000)
    pages = diag_qr.pages(text, 10)
    assert len(pages) > 2
    shuffled = pages[::-1] + pages[:1]
    assert diag_qr.join_pages(shuffled) == text


def test_a_missing_page_or_another_report():
    pages = diag_qr.pages(report_text(20000), 10)
    with pytest.raises(ValueError, match="missing pages: \\[2\\]"):
        diag_qr.join_pages(pages[:1] + pages[2:])
    other = diag_qr.pages(report_text(20000, seed=2), 10)
    with pytest.raises(ValueError, match="different reports"):
        diag_qr.join_pages(pages + other[:1])
    with pytest.raises(ValueError, match="no PiFinder"):
        diag_qr.join_pages(["WIFI:S:Home;;"])


def test_fit_pages_uses_fewer_log_lines():
    asked = []

    def make_text(log_lines):
        asked.append(log_lines)
        return report_text(400 * log_lines + 200)

    pages = diag_qr.fit_pages(make_text, 25, 2)
    assert len(pages) <= 2
    assert asked[0] == diag_qr.LOG_LINE_STEPS[0] and len(asked) > 1


def screen_image(mask, scale=4):
    """The screen as the camera sees it: red light modules, then larger."""
    screen = Image.new("RGB", (mask.width + 8, mask.height + 8))
    screen.paste((255, 0, 0), (4, 4, 4 + mask.width, 4 + mask.height), mask)
    return screen.resize(
        (screen.width * scale, screen.height * scale), Image.Resampling.NEAREST
    )


@pytest.mark.parametrize("display_cls", DISPLAYS)
def test_each_diagnostics_page_is_readable(display_cls):
    display = display_cls()
    scale, version = diag_qr.layout(display.resX, display.resY)
    pages = diag_qr.pages(report_text(3000), version)
    found = []
    for page in pages:
        mask = qr_fixed_image(page, version, scale, diag_qr.QUIET_MODULES)
        assert mask.width <= display.resX
        assert mask.height <= display.resY - diag_qr.BAR_PIXELS
        found += diag_decode.read_image(screen_image(mask))
    assert diag_qr.join_pages(found) == report_text(3000)


@pytest.mark.parametrize("display_cls", DISPLAYS)
def test_a_full_page_fits_its_version(display_cls):
    display = display_cls()
    scale, version = diag_qr.layout(display.resX, display.resY)
    text = diag_qr.B45[:45] * 100
    page = diag_qr.MAGIC + text[: diag_qr.CAPACITY_M[version - 1] - 3]
    mask = qr_fixed_image(page, version, scale, diag_qr.QUIET_MODULES)
    assert diag_decode.read_image(screen_image(mask)) == [page]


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
