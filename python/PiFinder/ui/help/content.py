"""
The help pages of each screen. A screen names its help with
``__help_name__``, a key of ``HELP``.

Each function translates its text when it runs, so the help follows the
language that is set now. ``{name}`` placeholders in a text show a key icon
(see ``render.KEY_ICONS``). Pages stay short: the renderer moves text that
does not fit on to the next screen.

The English text and the page structure started from brickbots/PiFinder#326.
"""

from typing import TYPE_CHECKING, Any, Callable, Dict, List

from PiFinder.ui.help.model import Key, KeyPage, Page, TextPage

if TYPE_CHECKING:

    def _(a) -> Any:
        return a


def _paragraphs(*paragraphs: str) -> str:
    """Joins paragraphs. Each starts on a new line."""
    return "\n".join(paragraphs)


def align() -> List[Page]:
    return [
        KeyPage(
            _("ALIGN HELP"),
            (
                Key("plusminus", _("Zoom")),
                Key("square", _("Align")),
                Key("0", _("Abort")),
                Key("1", _("Reset")),
            ),
        ),
        TextPage(
            _paragraphs(
                _(
                    "The Align screen tells the PiFinder where in the sky your "
                    "telescope points, so that objects end up in your eyepiece."
                ),
                # TRANSLATORS: keep {square}, {updown}, {left} and {right}. They show key icons.
                _(
                    "Point your telescope at a bright star. Press {square} to start. "
                    "Use {updown} {left} {right} to select the star in your eyepiece. "
                    "Press {square} again to set the alignment."
                ),
            )
        ),
    ]


def align_daytime() -> List[Page]:
    return [
        KeyPage(
            _("ALIGN DAY HELP"),
            (
                Key("square", _("Start/Save")),
                Key("0", _("Cancel")),
                Key("plusminus", _("Exposure")),
            ),
        ),
        TextPage(
            _paragraphs(
                # TRANSLATORS: keep {square}. It shows a key icon.
                _(
                    "In daylight, center a far object in your eyepiece. "
                    "Then press {square} to start."
                ),
                _(
                    "Keys 7, 9, 1 and 3 select a quarter of the image. Do this up "
                    "to three times. Then move the mark with the arrow keys."
                ),
                # TRANSLATORS: keep {square}. It shows a key icon.
                _(
                    "Press {square} to save the point. Hold {square} for Center "
                    "and Exp Auto."
                ),
            )
        ),
    ]


def camera() -> List[Page]:
    return [
        KeyPage(
            _("FOCUS HELP"),
            (
                Key("square", _("Mode")),
                Key("plusminus", _("Zoom")),
                Key("updown", _("Exposure")),
            ),
        ),
        TextPage(
            _paragraphs(
                # TRANSLATORS: keep {square} and {plusminus}. They show key icons.
                _(
                    "Shows the stars large for focusing. {square} cycles Stars, "
                    "Single, Image and Stats. {plusminus} zooms in Stars and Single."
                ),
                # TRANSLATORS: keep {updown}. It shows a key icon.
                _(
                    "{updown} sets a longer or shorter exposure. The exposure "
                    "goes back to normal when you leave."
                ),
            )
        ),
    ]


def chart() -> List[Page]:
    return [
        KeyPage(
            _("CHART HELP"),
            (
                Key("plusminus", _("Zoom")),
                Key("square", _("Reset Zoom")),
                Key("right", _("Details")),
            ),
        ),
        TextPage(
            _paragraphs(
                _("A star chart with constellation lines and DSOs plotted"),
                # TRANSLATORS: keep {right} and {square}. They show key icons.
                _(
                    "{right} opens the object in the center when the center "
                    "object setting is on. Hold {square} for the chart settings."
                ),
            )
        ),
    ]


def equipment() -> List[Page]:
    return [
        KeyPage(
            _("EQUIPMENT"),
            (
                Key("updown", _("Choose")),
                Key("right", _("Select")),
                Key("left", _("Back")),
            ),
        ),
        TextPage(
            _(
                "Telescope and Eyepiece give the magnification and the field of "
                "view. Mount tells how the telescope stands, and if the "
                "PiFinder drives the mount."
            )
        ),
    ]


def gpsstatus() -> List[Page]:
    return [
        KeyPage(
            _("GPS STATUS"),
            (
                Key("square", _("Toggle Details")),
                Key("left", _("Back")),
            ),
        ),
        TextPage(
            _paragraphs(
                _("Shows the GPS fix and the satellites."),
                # TRANSLATORS: keep {square}. It shows a key icon.
                _(
                    "Hold {square} for the Quick Menu. Save stores this location "
                    "with a name. Lock keeps the current location."
                ),
            )
        ),
    ]


def log() -> List[Page]:
    return [
        KeyPage(
            _("LOGGING HELP"),
            (
                Key("updown", _("Choose")),
                Key("right", _("Select")),
                Key("0-5", _("Rating")),
            ),
        ),
        TextPage(
            _(
                "Writes an entry to the log of your observing session. Set "
                "ratings and choose SAVE"
            )
        ),
    ]


def menu() -> List[Page]:
    return [
        KeyPage(
            _("MENU HELP"),
            (
                Key("updown", _("Scroll")),
                Key("right", _("Select")),
                Key("left", _("Back")),
            ),
        ),
        TextPage(
            # TRANSLATORS: keep {square} and {left}. They show key icons.
            _("Hold {square} for the Quick Menu. Hold {left} to go to the top menu.")
        ),
        TextPage(_("Thank you for using a PiFinder"), icon="heart", center=True),
    ]


def mount() -> List[Page]:
    return [
        KeyPage(
            _("MOUNT HELP"),
            (
                Key("0", _("Stop")),
                Key("1", _("Next/Prev")),
                Key("5", _("GoTo")),
                Key("7", _("Park/Track")),
                Key("3", _("Step -")),
                Key("9", _("Step +")),
            ),
        ),
        TextPage(
            _paragraphs(
                _("Hold 1 for the previous object. Hold 7 to turn tracking on or off."),
                # TRANSLATORS: keep {square}. It shows a key icon.
                _("{square} confirms a park or a GoTo."),
                _(
                    "2, 4, 6, 8 and the arrows move the mount one step. Hold an "
                    "arrow to keep it moving. The step sets its speed."
                ),
            )
        ),
        TextPage(
            # TRANSLATORS: keep {square}. It shows a key icon. SYNC, STATUS,
            # SETUP and HELP are the Quick Menu labels: use their translations.
            _(
                "Hold {square} for the Quick Menu. SYNC: sync to the last solve. "
                "STATUS: mount status. SETUP: mount settings. HELP: this help."
            )
        ),
    ]


def object_details() -> List[Page]:
    return [
        KeyPage(
            _("OBJECT DETAILS"),
            (
                Key("updown", _("Prev/Next")),
                Key("right", _("Log")),
                Key("square", _("Switch Info")),
                Key("plusminus", _("Eyepiece")),
            ),
        ),
        TextPage(
            _paragraphs(
                _(
                    "The OBJECT DETAILS page shows info on the currently selected object"
                ),
                # TRANSLATORS: keep {square} and {plusminus}. They show key icons.
                _(
                    "{square} cycles through push-to, image, description and "
                    "contrast. {plusminus} scrolls the description or changes "
                    "the eyepiece."
                ),
                # TRANSLATORS: keep {square}. It shows a key icon.
                _("Hold {square} and select ALIGN to align on this object."),
            )
        ),
    ]


def object_list() -> List[Page]:
    return [
        KeyPage(
            _("OBJECT LIST"),
            (
                Key("updown", _("Scroll")),
                Key("right", _("Select")),
                Key("square", _("Info")),
                Key("0-9", _("Jump To")),
            ),
        ),
        TextPage(
            _paragraphs(
                # TRANSLATORS: keep {square}. It shows a key icon.
                _(
                    "Hold {square} for the Quick Menu. It sorts the list by "
                    "nearest or standard order and sets the filter."
                ),
                # TRANSLATORS: keep {square}. It shows a key icon.
                _(
                    "{square} cycles the object info. Type a number to jump to "
                    "that object. {square} clears the number."
                ),
            )
        ),
    ]


def polar_align() -> List[Page]:
    return [
        KeyPage(
            _("POLAR ALIGN HELP"),
            (
                Key("square", _("Next")),
                Key("minus", _("Cancel")),
                Key("0", _("Solve Now")),
                Key("5", _("GoTo/Turn")),
            ),
        ),
        TextPage(
            _paragraphs(
                _(
                    "Aligns the polar axis of an equatorial platform or mount. "
                    "The first screen shows the mode."
                ),
                _("PLATFORM PA: rotate the platform and take two or three solves."),
                # TRANSLATORS: keep {square}. It shows a key icon. MOUNT PA is
                # the title of the first screen: use its translation.
                _(
                    "MOUNT PA needs mount control on and an equatorial mount. "
                    "5 sends the mount to a good start. "
                    "Press {square} for the first solve. The mount turns its RA "
                    "axis and takes two more solves."
                ),
                # TRANSLATORS: keep {square} and {minus}. They show key icons.
                # TURNING RA is a screen title: use its translation.
                _(
                    "Keep clear of the telescope while TURNING RA shows. "
                    "{minus} stops the turn. {square} turns the rest, or "
                    "captures there after 11° or more. 5 turns the rest."
                ),
                _("Then turn the alt and az knobs until the arrows show 0."),
                # TRANSLATORS: keep {square}. It shows a key icon.
                _("Hold {square} for REDO PT, STATS and Roll."),
            )
        ),
    ]


def search() -> List[Page]:
    return [
        KeyPage(
            _("SEARCH HELP"),
            (
                Key("0-9", _("Letters")),
                Key("plus", _("Space")),
                Key("minus", _("Delete")),
                Key("square", _("Symbols")),
                Key("right", _("Results")),
            ),
        ),
        TextPage(
            _paragraphs(
                _("Press a number key more than once for its letters."),
                # TRANSLATORS: keep {square}. It shows a key icon.
                _("Hold {square} and select Input to change the input method."),
            )
        ),
    ]


def sqm() -> List[Page]:
    return [
        KeyPage(
            _("SQM HELP"),
            (
                Key("square", _("Bortle")),
                Key("plusminus", _("Scroll")),
            ),
        ),
        TextPage(
            _paragraphs(
                _("Shows the sky brightness in mag/arcsec² and the Bortle class."),
                # TRANSLATORS: keep {square}. It shows a key icon.
                _(
                    "Hold {square} for the Quick Menu. CALIB starts the "
                    "calibration wizard. It sets the noise floor and the exposure."
                ),
                _("SWEEP takes test exposures at different camera settings."),
            )
        ),
    ]


def sqm_calibration() -> List[Page]:
    return [
        KeyPage(
            _("SQM CAL HELP"),
            (
                Key("square", _("Next")),
                Key("0", _("Skip/Cancel")),
            ),
        ),
        TextPage(
            _paragraphs(
                _(
                    "Follow the steps on the screen. Put the lens cap on for the "
                    "dark frames. Remove it for the sky frames."
                ),
                # TRANSLATORS: keep {left}. It shows a key icon.
                _("{left} leaves the wizard at any time."),
            )
        ),
    ]


def wifi_connect() -> List[Page]:
    return [
        KeyPage(
            _("CONNECT"),
            (
                Key("square", _("QR / Text")),
                Key("right", _("Web Login")),
                Key("left", _("Back")),
            ),
        ),
        TextPage(
            _paragraphs(
                _(
                    "Point the camera of your phone at the QR code to join the "
                    "WiFi of the PiFinder. Or use the name and the password."
                ),
                # TRANSLATORS: keep {right}. It shows a key icon.
                _("Then press {right} to open the web interface on your phone."),
                # TRANSLATORS: keep {square}. It shows a key icon.
                _(
                    "Hold {square} for the Quick Menu. Mode changes between "
                    "Access Point and Client."
                ),
            )
        ),
    ]


def web_login() -> List[Page]:
    return [
        KeyPage(
            _("WEB LOGIN"),
            (
                Key("square", _("QR / Text")),
                Key("left", _("Back")),
            ),
        ),
        TextPage(
            _paragraphs(
                _(
                    "Point the camera of your phone at the QR code. It opens the "
                    "web interface, and logs you in. Your phone must be on the "
                    "same WiFi."
                ),
                _(
                    "The code in the QR code works for a few minutes only. It is "
                    "not your password."
                ),
                # TRANSLATORS: keep {square}. It shows a key icon.
                _(
                    "Press {square} for the address and the password. You can "
                    "change the password on the Tools page of the web interface. "
                    "It is also the password for SSH."
                ),
            )
        ),
    ]


def diagnostics() -> List[Page]:
    return [
        KeyPage(
            _("DIAGNOSTICS"),
            (
                Key("square", _("Text / photo / video")),
                Key("updown", _("Scroll")),
                Key("right", _("Next page")),
                Key("left", _("Back")),
            ),
        ),
        TextPage(
            _paragraphs(
                _(
                    "This report helps the PiFinder team find a fault. It has "
                    "the version, the state of the parts and the last errors."
                ),
                # TRANSLATORS: keep {square} and {right}. They show key icons.
                _(
                    "Press {square} for QR codes. Take a photo of each page, "
                    "from about 20 cm. Press {right} for the next page."
                ),
                # TRANSLATORS: keep {square}. It shows a key icon.
                _(
                    "Press {square} again for the QR video. It has more of the "
                    "log. Film the screen from about 15 cm for 10 seconds, until "
                    "the bar under the code is full again."
                ),
                _(
                    "Send the photos or the video by email or on Discord. Send "
                    "the original files: some chat apps make them smaller, and "
                    "the codes then cannot be read."
                ),
                _(
                    "The report has no passwords, but the logs can contain your "
                    "location and network names."
                ),
                _(
                    "With a network, the Tools page of the web interface has a "
                    "file with more data."
                ),
            )
        ),
    ]


HELP: Dict[str, Callable[[], List[Page]]] = {
    "align": align,
    "align_daytime": align_daytime,
    "camera": camera,
    "chart": chart,
    "diagnostics": diagnostics,
    "equipment": equipment,
    "gpsstatus": gpsstatus,
    "log": log,
    "menu": menu,
    "mount": mount,
    "object_details": object_details,
    "object_list": object_list,
    "polar_align": polar_align,
    "search": search,
    "sqm": sqm,
    "sqm_calibration": sqm_calibration,
    "web_login": web_login,
    "wifi_connect": wifi_connect,
}
