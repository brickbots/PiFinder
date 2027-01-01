"""Keys of an external keyboard as PiFinder keys (PiFinder.external_keyboard)."""

import pytest

from PiFinder.external_keyboard import HOLD_SECONDS, ExternalKeyboard
from PiFinder.keyboard_interface import KeyboardInterface as K

ENTER, UP, LEFT, KEY_0, KEY_5, LETTER_Q = 28, 103, 105, 11, 6, 16


def press(kb, code, start, end):
    """Hold a key from start to end, with a tick each 1/60 s."""
    sent = list(kb.event(code, True, start))
    for step in range(1, int((end - start) * 60)):
        sent += kb.tick(start + step / 60)
    return sent + kb.event(code, False, end)


@pytest.mark.unit
@pytest.mark.parametrize(
    "code,key", [(ENTER, K.SQUARE), (UP, K.UP), (1, K.LEFT), (KEY_0, 0), (KEY_5, 5)]
)
def test_a_short_press_sends_the_key_on_release(code, key):
    kb = ExternalKeyboard()
    assert kb.event(code, True, 10.0) == []
    assert kb.event(code, False, 10.1) == [key]


@pytest.mark.unit
def test_the_keypad_plus_and_minus_have_their_own_sign():
    kb = ExternalKeyboard()
    assert press(kb, 78, 0, 0.1) == [K.PLUS]
    assert press(kb, 74, 1, 1.1) == [K.MINUS]


@pytest.mark.unit
def test_an_unknown_key_sends_nothing():
    assert press(ExternalKeyboard(), LETTER_Q, 0, 2) == []


@pytest.mark.unit
def test_a_hold_sends_the_long_key_once():
    kb = ExternalKeyboard()
    assert press(kb, LEFT, 0, 3) == [K.LNG_LEFT]
    assert press(kb, LEFT, 4, 4.1) == [K.LEFT]


@pytest.mark.unit
def test_up_repeats_during_a_hold():
    sent = press(ExternalKeyboard(), UP, 0, HOLD_SECONDS + 1)
    assert set(sent) == {K.UP}
    assert 10 <= len(sent) <= 16


@pytest.mark.unit
def test_square_with_a_key_sends_only_the_alt_key():
    kb = ExternalKeyboard()
    kb.event(ENTER, True, 0)
    assert press(kb, KEY_0, 0.1, 0.2) == [K.ALT_0]
    assert kb.event(ENTER, False, 0.3) == []
    assert press(kb, ENTER, 1, 1.1) == [K.SQUARE]


@pytest.mark.unit
def test_a_release_without_a_press_sends_nothing():
    """The key was down when the keyboard connected."""
    assert ExternalKeyboard().event(ENTER, False, 0) == []


@pytest.mark.unit
@pytest.mark.parametrize("code, long_key", [(2, K.LNG_1), (8, K.LNG_7)])
def test_a_hold_of_one_and_seven_sends_the_long_key(code, long_key):
    assert press(ExternalKeyboard(), code, 0, 2) == [long_key]


@pytest.mark.unit
def test_a_held_arrow_sends_no_hold_codes():
    """A hold code moves a mount until the release."""
    holds = {K.HOLD_LEFT, K.HOLD_RIGHT, K.HOLD_UP, K.HOLD_DOWN, K.HOLD_END}
    for code in (LEFT, UP):
        assert not holds & set(press(ExternalKeyboard(), code, 0, 3))
