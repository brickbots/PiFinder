"""
The pages of an on-device help. Content functions in ``content.py`` build
them, and ``render.py`` draws them for one display.

The pages hold text only. The renderer measures it, so a page that does not
fit on the display continues on the next screen.
"""

from dataclasses import dataclass
from typing import Tuple, Union


@dataclass(frozen=True)
class Key:
    """One row of a key page: a key icon and what the key does.

    ``glyph`` names the icon (see ``render.KEY_ICONS``) or is a digit range
    such as ``"0-9"``. It is not translated.
    """

    glyph: str
    label: str


@dataclass(frozen=True)
class KeyPage:
    """A page with the help title in the title bar and one row per key.

    ``text`` is optional text under the keys.
    """

    title: str
    keys: Tuple[Key, ...]
    text: str = ""


@dataclass(frozen=True)
class TextPage:
    """A page of text. ``{name}`` placeholders in the text show a key icon.

    ``icon`` names a picture under the text (``"heart"``), and ``center``
    centres each line.
    """

    text: str
    icon: str = ""
    center: bool = False


Page = Union[KeyPage, TextPage]
