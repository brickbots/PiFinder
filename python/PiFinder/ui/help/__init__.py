"""On-device help: page content per screen and the renderer that draws it."""

from typing import Dict, List, Optional, Tuple

from PIL import Image

from PiFinder.ui.help import render
from PiFinder.ui.help.content import HELP

_cache: Dict[Tuple, List[Image.Image]] = {}


def help_screens(name: str, display_class, lang: str) -> Optional[List[Image.Image]]:
    """The help screens of ``name`` (a key of ``content.HELP``) drawn for a
    display, or None if there is no such help. Screens are drawn once per
    help, language and display."""
    pages_for = HELP.get(name)
    if pages_for is None:
        return None
    key = (name, lang, display_class.resolution, id(display_class.fonts))
    if key not in _cache:
        _cache[key] = render.render(pages_for(), display_class)
    return _cache[key]
