"""
Draws every on-device help page for each display and language and writes
one contact sheet PNG per display and language.

    cd python
    python scripts/help_preview.py OUT_DIR [--lang en de zh] [--grey]

--grey draws in grey, as the old help images were, in place of red.
"""

import argparse
import gettext
import sys
from pathlib import Path

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PiFinder.compile_translations import compile_translations  # noqa: E402
from PiFinder.displays import (  # noqa: E402
    GREY,
    Colors,
    DisplayHeadless,
    DisplayHeadless176,
    DisplayHeadless320,
)
from PiFinder.ui.fonts import Fonts  # noqa: E402
from PiFinder.ui.help import render  # noqa: E402
from PiFinder.ui.help.content import HELP  # noqa: E402

DISPLAYS = {
    "128": DisplayHeadless,
    "176": DisplayHeadless176,
    "320x240": DisplayHeadless320,
}
LANGUAGES = ["en", "de", "es", "fr", "zh"]


def display_for(display_cls, lang: str, grey: bool):
    display = display_cls()
    display.fonts = Fonts(
        display.base_font_size,
        display.bold_font_size,
        display.small_font_size,
        display.large_font_size,
        display.huge_font_size,
        display.resolution[0],
        lang=lang,
    )
    if grey:
        display.colors = Colors(GREY, display.resolution)
    return display


def contact_sheet(display, scale: int = 2, columns: int = 6) -> Image.Image:
    rows = []
    for name in sorted(HELP):
        screens = render.render(HELP[name](), display)
        rows.append((name, screens))
    w, h = display.resolution
    cell_w, cell_h = w * scale + 8, h * scale + 8
    label_h = 14
    lines = sum((len(s) + columns - 1) // columns for _, s in rows)
    sheet = Image.new(
        "RGB", (columns * cell_w + 8, lines * cell_h + len(rows) * label_h + 8), "#333"
    )
    draw = ImageDraw.Draw(sheet)
    y = 4
    for name, screens in rows:
        draw.text((6, y), name, fill="#ccc")
        y += label_h
        for i, screen in enumerate(screens):
            col = i % columns
            if i and col == 0:
                y += cell_h
            big = screen.resize((w * scale, h * scale), Image.NEAREST)
            sheet.paste(big, (4 + col * cell_w + 4, y + 4))
        y += cell_h
    return sheet


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out_dir", type=Path)
    parser.add_argument("--lang", nargs="+", default=LANGUAGES)
    parser.add_argument("--display", nargs="+", default=list(DISPLAYS))
    parser.add_argument("--grey", action="store_true")
    args = parser.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    compile_translations()
    for lang in args.lang:
        gettext.translation(
            "messages", "locale", languages=[lang], fallback=True
        ).install()
        for size in args.display:
            display = display_for(DISPLAYS[size], lang, args.grey)
            path = args.out_dir / f"help_{lang}_{size}.png"
            contact_sheet(display).save(path)
            print(path)


if __name__ == "__main__":
    main()
