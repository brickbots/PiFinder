# On-device help is drawn from translatable text

**Status: accepted.**

The help of a screen was a set of hand-made 128×128 PNG images in `help/`. The images were in English only. On the 176 and 320×240 displays they showed small, in the middle of the screen. A change to a screen needed a new image made by hand, so many images were out of date and many screens had no help.

The help is now text in `python/PiFinder/ui/help/content.py`. `ui/help/render.py` draws it when the user opens it, in the design of the old images: a title bar, a column of key icons with labels, grey text, and "more" marks.

## Considered options

- **Keep the PNG images and add one set per language and display (rejected).** It needs 3 displays × 5 languages of hand-made images, and a translator cannot change an image.
- **Text in the code, drawn at run time (chosen).** The text goes through gettext like all UI text. The renderer measures it and moves text that does not fit on to the next screen, so one text works on every display and in every language.
- **The renderer of brickbots/PiFinder#326 (not used).** It drew to fixed 128 positions and loaded content from a dict of dicts. The English text and the page structure of #326 are kept, and its de/es/fr translations filled the help strings that did not change.

## Consequences

- Sizes come from the display (ADR 0009). The key labels use a new knob, `help_key_font_size` (20, 24 and 32 px). The title uses the bold face at `large_font_size`.
- Key icons are simple shapes (square, plus, minus, triangles), so they scale with the font and need no image file. A `{name}` placeholder puts an icon in the text. Translations must keep the placeholders. A test checks this.
- The HELP option of the Quick Menu has the flag `is_help`. Its label is translated, so the menu manager does not compare the label.
- Every screen with a Quick Menu has help, or it is on an allow-list in `tests/test_help.py`.
- The drawn screens are kept per help, language and display, so a second open does not draw again.
