"""
Unit tests for ``PiFinder.keypad`` — the keypad matrix wiring shared by the
keyboard scanner and bring-up (see ``docs/ax/bringup/CONTEXT.md``).

Two things are worth guarding here:

* the **population maps**, which say how many switches each board revision
  actually carries. They set bring-up's PASS gate, so an error in either
  direction is expensive: too many expected and PASS never arrives, too few
  and a dead switch passes silently.
* the **extraction itself** — that ``KeyboardPi`` really reads its rows,
  columns and keymaps from this module rather than keeping a private copy that
  can drift.

``keyboard_pi`` imports ``libinput`` and ``RPi.GPIO`` at module scope and can
only be imported on a Pi, so the extraction test stubs both.
"""

import sys
import types
from queue import Queue

import pytest

from PiFinder import keypad
from PiFinder.keyboard_interface import KeyboardInterface as K


@pytest.mark.unit
def test_population_map_sizes():
    """rev3 carries 17 switches, rev4 carries 18."""
    assert len(keypad.REV3_POPULATED) == 17
    assert len(keypad.REV4_POPULATED) == 18


@pytest.mark.unit
def test_rev3_is_the_first_four_columns():
    """rev3 populates cols 0-3 of every row, including the bottom
    directional row, and nothing in col 4."""
    assert all(col < 4 for _, col in keypad.REV3_POPULATED)
    assert {(4, col) for col in range(4)} <= keypad.REV3_POPULATED


@pytest.mark.unit
def test_rev4_populates_all_of_column_four_and_no_bottom_row():
    """rev4 moved the directional cluster into col 4 -- all five rows of it,
    including the centre SQUARE at (4,4) -- and left the rest of the bottom
    row unpopulated."""
    assert {(row, 4) for row in range(5)} <= keypad.REV4_POPULATED
    assert not {(4, col) for col in range(4)} & keypad.REV4_POPULATED


@pytest.mark.unit
def test_rev4_has_two_square_switches():
    """The calculator pad's SQUARE at (3,3) and the cluster's centre SQUARE
    at (4,4) are distinct switches sending the same key."""
    squares = {pos for pos in keypad.REV4_POPULATED if keypad.key_at(*pos) == K.SQUARE}
    assert squares == {(3, 3), (4, 4)}


@pytest.mark.unit
@pytest.mark.parametrize("revision", ["rev3", "rev4"])
def test_every_populated_position_has_a_real_key(revision):
    """A populated position must map to a non-NA keymap entry -- a switch the
    builder is asked to close that the running UI would ignore.

    Honest about its own strength: the maps are *derived* from the keymap
    through the same NA filter, so this restates the derivation rather than
    checking it independently. What makes the pair meaningful is
    ``test_population_map_sizes``, which states 17 and 18 independently of how
    they are computed -- change either table and one of the two fails.

    The reason the maps are derived rather than hand-listed is that the likelier
    error is a keymap edit silently changing which positions count as switches;
    deriving makes that impossible to do quietly. The cost is that a revision
    fitting a switch the UI ignores could not be expressed without also editing
    KEYMAP -- no such revision exists, and if one appears these become explicit
    position sets.
    """
    for row, col in keypad.POPULATION_MAPS[revision]:
        assert keypad.key_at(row, col) != K.NA, f"({row},{col}) is NA in the keymap"


@pytest.mark.unit
def test_keymap_index_is_row_major():
    assert keypad.keymap_index(0, 0) == 0
    assert keypad.keymap_index(1, 0) == len(keypad.MATRIX_COLS)
    assert keypad.keymap_index(4, 4) == len(keypad.KEYMAP) - 1


@pytest.mark.unit
def test_tables_are_all_one_entry_per_matrix_position():
    expected = len(keypad.MATRIX_ROWS) * len(keypad.MATRIX_COLS)
    assert len(keypad.KEYMAP) == expected
    assert len(keypad.ALT_KEYMAP) == expected
    assert len(keypad.LONG_KEYMAP) == expected


@pytest.fixture
def keyboard_pi_module(monkeypatch):
    """Import ``PiFinder.keyboard_pi`` with its Pi-only imports stubbed.

    ``libinput`` and ``RPi.GPIO`` are absent on a dev box; the scanner only
    touches them at construction (``LibInput``/``assign_seat``) and inside
    ``run_keyboard``, which this never calls.
    """
    libinput_stub = types.ModuleType("libinput")

    class _LibInput:
        def __init__(self, context_type=None):
            pass

        def assign_seat(self, seat):
            pass

    libinput_stub.LibInput = _LibInput
    libinput_stub.ContextType = types.SimpleNamespace(UDEV=object())
    libinput_stub.KeyboardEvent = object
    libinput_stub.constant = types.SimpleNamespace(
        KeyState=types.SimpleNamespace(RELEASED=object())
    )

    rpi_stub = types.ModuleType("RPi")
    gpio_stub = types.ModuleType("RPi.GPIO")
    rpi_stub.GPIO = gpio_stub

    monkeypatch.setitem(sys.modules, "libinput", libinput_stub)
    monkeypatch.setitem(sys.modules, "RPi", rpi_stub)
    monkeypatch.setitem(sys.modules, "RPi.GPIO", gpio_stub)
    monkeypatch.delitem(sys.modules, "PiFinder.keyboard_pi", raising=False)

    import PiFinder.keyboard_pi as keyboard_pi

    yield keyboard_pi

    # Leave no half-stubbed module behind for later tests to import.
    sys.modules.pop("PiFinder.keyboard_pi", None)


@pytest.mark.unit
def test_keyboard_pi_sources_its_wiring_from_keypad(keyboard_pi_module):
    """Guards the extraction: the scanner must not keep a private copy."""
    kb = keyboard_pi_module.KeyboardPi(q=None)

    assert kb.rows is keypad.MATRIX_ROWS
    assert kb.cols is keypad.MATRIX_COLS
    assert kb.power_gpio == keypad.POWER_GPIO
    assert kb.keymap is keypad.KEYMAP
    assert kb.alt_keymap is keypad.ALT_KEYMAP
    assert kb.long_keymap is keypad.LONG_KEYMAP


@pytest.mark.unit
def test_keyboard_pi_derived_keycodes_survive_the_extraction(keyboard_pi_module):
    """``square_keycodes`` / ``repeat_keycodes`` are comprehensions over the
    keymap; they must still resolve to the same keymap indices."""
    kb = keyboard_pi_module.KeyboardPi(q=None)

    assert kb.square_keycodes == {
        keypad.keymap_index(3, 3),
        keypad.keymap_index(4, 4),
    }
    assert kb.repeat_keycodes == {
        keypad.keymap_index(0, 4),  # UP, rev4 cluster
        keypad.keymap_index(2, 4),  # DOWN, rev4 cluster
        keypad.keymap_index(4, 1),  # UP, rev3 bottom row
        keypad.keymap_index(4, 2),  # DOWN, rev3 bottom row
    }


# --- HoldTracker -------------------------------------------------------------


def _code_of(key):
    return keypad.KEYMAP.index(key)


@pytest.mark.unit
def test_short_arrow_press_has_no_hold_events():
    tracker = keypad.HoldTracker(keypad.KEYMAP)
    up = _code_of(K.UP)
    tracker.press(up, 10.0)
    assert tracker.tick(10.2) == []
    assert tracker.release(up) == []


@pytest.mark.unit
def test_held_arrow_starts_once_and_ends_on_release():
    tracker = keypad.HoldTracker(keypad.KEYMAP)
    left = _code_of(K.LEFT)
    tracker.press(left, 10.0)
    assert tracker.tick(10.0 + keypad.HOLD_START_S) == [K.HOLD_LEFT]
    assert tracker.tick(12.0) == []
    assert tracker.release(left) == [K.HOLD_END]
    assert tracker.release(left) == []


@pytest.mark.unit
def test_number_keys_and_second_arrows_do_not_hold():
    tracker = keypad.HoldTracker(keypad.KEYMAP)
    five = keypad.KEYMAP.index(5)
    tracker.press(five, 0.0)
    assert tracker.tick(5.0) == []
    up, down = _code_of(K.UP), _code_of(K.DOWN)
    tracker.press(up, 10.0)
    assert tracker.tick(11.0) == [K.HOLD_UP]
    tracker.press(down, 11.0)
    assert tracker.tick(12.0) == []
    assert tracker.release(down) == []
    assert tracker.release(up) == [K.HOLD_END]


@pytest.mark.unit
def test_keyboard_pi_has_a_hold_tracker(keyboard_pi_module):
    kb = keyboard_pi_module.KeyboardPi.__new__(keyboard_pi_module.KeyboardPi)
    keyboard_pi_module.KeyboardPi.__init__(kb, None)
    assert isinstance(kb.holds, keypad.HoldTracker)


@pytest.mark.unit
def test_left_release_at_long_press_tick_still_sends_hold_end(
    keyboard_pi_module, monkeypatch
):
    """Releasing LEFT on the exact 1 s long-press scan tick must still emit
    HOLD_END even though the long-press branch clears pressed."""
    from queue import Queue

    q: Queue = Queue()
    kb = keyboard_pi_module.KeyboardPi(q)
    kb.send_external_keys = lambda: None

    left_idx = _code_of(K.LEFT)
    left_row, left_col = divmod(left_idx, len(keypad.MATRIX_COLS))
    active_row = [None]
    tick = [0]

    class _StopScan(Exception):
        pass

    gpio = keyboard_pi_module.GPIO
    gpio.BCM = 11
    gpio.IN = 1
    gpio.OUT = 0
    gpio.PUD_UP = 22
    gpio.LOW = 0
    gpio.HIGH = 1
    gpio.setmode = lambda _m: None

    def setup(pin, mode, **_kwargs):
        if mode == gpio.OUT and pin in keypad.MATRIX_ROWS:
            active_row[0] = keypad.MATRIX_ROWS.index(pin)
        elif mode == gpio.IN and pin in keypad.MATRIX_ROWS:
            active_row[0] = None

    def read_pin(pin):
        if pin == keypad.POWER_GPIO:
            return gpio.HIGH
        # Hold LEFT through tick 61 (just before the 1 s long-press clears
        # pressed on tick 62), then release it on tick 62.
        if (
            tick[0] < 62
            and active_row[0] == left_row
            and pin == keypad.MATRIX_COLS[left_col]
        ):
            return gpio.LOW
        return gpio.HIGH

    def fake_sleep(_s):
        tick[0] += 1
        if tick[0] > 63:
            raise _StopScan

    gpio.setup = setup
    gpio.input = read_pin
    monkeypatch.setattr(keyboard_pi_module, "sleep", fake_sleep)
    monkeypatch.setattr(keyboard_pi_module, "monotonic", lambda: tick[0] / 60.0)
    monkeypatch.setattr(
        keyboard_pi_module.MultiprocLogging, "configurer", lambda _q: None
    )

    with pytest.raises(_StopScan):
        kb.run_keyboard(None)

    events = []
    while not q.empty():
        events.append(q.get_nowait())
    assert K.HOLD_LEFT in events
    assert K.LNG_LEFT in events
    assert K.HOLD_END in events
    assert kb.holds._holding is None


@pytest.mark.unit
def test_long_press_of_key_one_holds_until_the_release():
    tracker = keypad.HoldTracker(keypad.KEYMAP)
    one = keypad.KEYMAP.index(1)
    assert keypad.LONG_KEYMAP[one] == K.LNG_1
    assert tracker.long_press(one, K.LNG_1) == K.HOLD_1
    assert tracker.release(one) == [K.HOLD_END]
    assert tracker.release(one) == []
    # A key without a long code sends the key itself, with no HOLD_END.
    five = keypad.KEYMAP.index(5)
    assert tracker.long_press(five, K.NA) == 5
    assert tracker.release(five) == []
    # Other long codes stay as they are.
    square = keypad.KEYMAP.index(K.SQUARE)
    assert tracker.long_press(square, K.LNG_SQUARE) == K.LNG_SQUARE


def _scan_key(keyboard_pi_module, monkeypatch, key, release_tick):
    """Run the matrix scanner with ``key`` down until release_tick (60 ticks
    a second), and return the codes it sends."""
    q: Queue = Queue()
    kb = keyboard_pi_module.KeyboardPi(q)
    kb.send_external_keys = lambda: None
    row, col = divmod(keypad.KEYMAP.index(key), len(keypad.MATRIX_COLS))
    active_row = [None]
    tick = [0]

    class _StopScan(Exception):
        pass

    gpio = keyboard_pi_module.GPIO
    gpio.BCM, gpio.IN, gpio.OUT, gpio.PUD_UP, gpio.LOW, gpio.HIGH = 11, 1, 0, 22, 0, 1
    gpio.setmode = lambda _m: None

    def setup(pin, mode, **_kwargs):
        if mode == gpio.OUT and pin in keypad.MATRIX_ROWS:
            active_row[0] = keypad.MATRIX_ROWS.index(pin)
        elif mode == gpio.IN and pin in keypad.MATRIX_ROWS:
            active_row[0] = None

    def read_pin(pin):
        if pin == keypad.POWER_GPIO:
            return gpio.HIGH
        down = tick[0] < release_tick and active_row[0] == row
        return gpio.LOW if down and pin == keypad.MATRIX_COLS[col] else gpio.HIGH

    def fake_sleep(_s):
        tick[0] += 1
        if tick[0] > release_tick + 5:
            raise _StopScan

    gpio.setup = setup
    gpio.input = read_pin
    monkeypatch.setattr(keyboard_pi_module, "sleep", fake_sleep)
    monkeypatch.setattr(keyboard_pi_module, "monotonic", lambda: tick[0] / 60.0)
    monkeypatch.setattr(
        keyboard_pi_module.MultiprocLogging, "configurer", lambda _q: None
    )
    with pytest.raises(_StopScan):
        kb.run_keyboard(None)
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    return events


@pytest.mark.unit
def test_a_short_press_of_one_sends_one(keyboard_pi_module, monkeypatch):
    assert _scan_key(keyboard_pi_module, monkeypatch, 1, 20) == [1]


@pytest.mark.unit
def test_a_long_press_of_one_sends_only_the_hold(keyboard_pi_module, monkeypatch):
    """HOLD_1 while the key is down, HOLD_END at the release, and no 1."""
    events = _scan_key(keyboard_pi_module, monkeypatch, 1, 120)
    assert events == [K.HOLD_1, K.HOLD_END]


@pytest.mark.unit
@pytest.mark.parametrize("key", [0, 5])
def test_a_held_key_without_a_long_code_sends_the_key_once(
    keyboard_pi_module, monkeypatch, key
):
    """A held 5 starts a goto and a held 0 stops the mount: the key goes
    out at the long press, and the release sends nothing more."""
    assert keypad.LONG_KEYMAP[keypad.KEYMAP.index(key)] == K.NA
    assert _scan_key(keyboard_pi_module, monkeypatch, key, 120) == [key]


@pytest.mark.unit
def test_long_press_of_key_seven_holds_until_the_release():
    tracker = keypad.HoldTracker(keypad.KEYMAP)
    seven = keypad.KEYMAP.index(7)
    assert keypad.LONG_KEYMAP[seven] == K.LNG_7
    assert tracker.long_press(seven, K.LNG_7) == K.HOLD_7
    assert tracker.release(seven) == [K.HOLD_END]


@pytest.mark.unit
def test_each_long_number_key_has_a_long_code_and_a_hold_code():
    for number, (long_code, hold_code) in K.LONG_NUMBER_KEYS.items():
        assert keypad.LONG_KEYMAP[keypad.KEYMAP.index(number)] == long_code
        assert keypad.HoldTracker.LONG_HOLD_CODES[long_code] == hold_code
        assert number in K.LONG_NUMBER_LETTERS


@pytest.mark.unit
def test_a_long_press_of_seven_sends_only_the_hold(keyboard_pi_module, monkeypatch):
    """HOLD_7 while the key is down, HOLD_END at the release, and no 7."""
    events = _scan_key(keyboard_pi_module, monkeypatch, 7, 120)
    assert events == [K.HOLD_7, K.HOLD_END]


@pytest.mark.unit
def test_a_short_press_of_seven_sends_seven(keyboard_pi_module, monkeypatch):
    assert _scan_key(keyboard_pi_module, monkeypatch, 7, 20) == [7]
