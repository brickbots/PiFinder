"""
Unit tests for the CARD rows of the STATUS screen: how the health of the card
(ADR 0058) becomes the row values, and a width guard for each display.
"""

import pytest
from PIL import Image, ImageDraw

# Installs the _() gettext builtin the UI modules rely on; must precede ui imports.
import PiFinder.i18n  # noqa: F401

from PiFinder import card_health
from PiFinder.card_health import CardHealth
from PiFinder.displays import get_display
from PiFinder.ui.status import UIStatus, _card_rows
from PiFinder.ui.ui_utils import SpaceCalculatorFixed

pytestmark = pytest.mark.unit

GIB = 1024**3
NO_ERRORS = dict.fromkeys(card_health.COUNTERS, 0)


def make_status(display_hardware):
    """A minimal UIStatus carrying only what _render_row touches, backed by a
    real headless display so the fonts and column width are the real ones."""
    display = get_display(display_hardware)
    s = UIStatus.__new__(UIStatus)
    s.display_class = display
    s.colors = display.colors
    s.fonts = display.fonts
    s.draw = ImageDraw.Draw(Image.new("RGBA", display.resolution), mode="RGBA")
    s.spacecalc = SpaceCalculatorFixed(display.fonts.base.line_length)
    s.value_scrollers = {}
    return s


def test_a_good_card():
    health = CardHealth(fstype="btrfs", errors=NO_ERRORS, free=17 * GIB + GIB // 2)

    assert _card_rows(health) == {
        "CARD": "OK",
        "CARD ERR": "0",
        "CARD FREE": "17.5G",
    }


def test_only_the_counters_that_are_not_zero_show():
    errors = {**NO_ERRORS, "read_errs": 12, "corruption_errs": 3}
    rows = _card_rows(CardHealth(fstype="btrfs", errors=errors, free=GIB))

    assert rows["CARD"] == "FAULT"
    assert rows["CARD ERR"] == "r12 c3"


def test_each_counter_has_its_own_letter():
    errors = dict.fromkeys(card_health.COUNTERS, 1)
    rows = _card_rows(CardHealth(fstype="btrfs", errors=errors))

    assert rows["CARD ERR"] == "w1 r1 f1 c1 g1"


def test_a_read_only_card():
    rows = _card_rows(CardHealth(fstype="btrfs", errors=NO_ERRORS, read_only=True))

    assert rows["CARD"] == "FAULT RO"
    assert rows["CARD ERR"] == "0"


def test_a_card_that_is_almost_full():
    rows = _card_rows(CardHealth(fstype="btrfs", errors=NO_ERRORS, free=200 * 1024**2))

    assert rows["CARD"] == "WARN"
    assert rows["CARD FREE"] == "200M"


def test_a_card_without_counters():
    assert _card_rows(CardHealth(fstype="ext4", free=GIB)) == {
        "CARD": "--",
        "CARD ERR": "--",
        "CARD FREE": "1.0G",
    }
    assert _card_rows(CardHealth()) == {
        "CARD": "--",
        "CARD ERR": "--",
        "CARD FREE": "--",
    }


WIDE_ROWS = [
    # A read-only card with a two-digit count in three counters.
    CardHealth(
        errors={**NO_ERRORS, "write_errs": 12, "read_errs": 34, "corruption_errs": 56},
        read_only=True,
    ),
    # The largest card: 2 TiB free.
    CardHealth(errors=NO_ERRORS, free=2048 * GIB),
]


@pytest.mark.parametrize("display_hardware", ["headless", "headless_176"])
@pytest.mark.parametrize("health", WIDE_ROWS)
def test_the_rows_fit_their_column(display_hardware, health):
    """The rows render statically, without the horizontal scroller. Only a
    card with errors in more counters makes the CARD ERR row scroll."""
    status = make_status(display_hardware)

    for key, value in _card_rows(health).items():
        line = status._render_row(key, value)

        assert len(line) <= status.spacecalc.width
        assert key not in status.value_scrollers
