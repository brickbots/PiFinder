"""The mark at the right of a menu line. It tells what the line does.

- An on/off setting has a checkbox.
- A setting with a list of values shows its value, at most MAX_CHARS
  characters. It has the select icon when the value is not known, has no
  short form, or does not fit beside the name.
- A setting with a number shows the number, or Off (``off_value``).
- A line that acts at once (``acts_at_once`` in the menu) has a flash.
- A setting without effect now (``not_used_callback`` gives the reason) has a
  dash, and its line is darker.
- A setting that waits for the answer of the user (``unanswered_callback``) has
  the select icon, and its menu has no check mark.
- A line that opens a menu or a page has no mark. A ``group`` is a menu with
  a part of the values of one setting, so it has no mark too.
"""

from enum import Enum
from typing import TYPE_CHECKING, Any, NamedTuple, Optional

from PiFinder.i18n import N_

if TYPE_CHECKING:

    def _(a) -> Any:
        return a


MAX_CHARS = 3

# The short form of a value, by the name of the value in the menu. A value
# with at most MAX_CHARS characters needs no entry.
SHORT_VALUES = {
    "Low": N_("Lo"),
    "Medium": N_("Med"),
    "High": N_("Hi"),
    "Very Low": N_("VLo"),
    "Fast": N_("Fst"),
    "Slow": N_("Slw"),
    "Auto": N_("Aut"),
    "None": N_("All"),
    "Any": N_("All"),
    "Observed": N_("Yes"),
    "Not Observed": N_("No"),
    "Multi-Tap": N_("Mul"),
    "Default": N_("Def"),
    "Reverse": N_("Rev"),
    "English": "EN",
    "German": "DE",
    "French": "FR",
    "Spanish": "ES",
    "Chinese": "ZH",
    "Horizontal": N_("Hor"),
    "EQ (Auto)": "EQA",
    "EQ (North-up)": "EQN",
    "EQ (South-up)": "EQS",
    "HH:MM": "H:M",
    "Degrees": N_("Deg"),
    "0.1s": ".1s",
    "0.2s": ".2s",
    "0.4s": ".4s",
    "0.8s": ".8s",
    "Client Mode": N_("Cli"),
    "AP Mode": "AP",
    "Alt/Az": "AZ",
    "Equatorial": "EQ",
    "Left": N_("Lft"),
    "Right": N_("Rgt"),
    "Straight": N_("Str"),
    "Flat v3": "Fv3",
    "Flat v2": "Fv2",
    "AS Bloom": "ASB",
    "AS Heart": "ASH",
    "Rev4 Left": "R4L",
    "Rev4 Right": "R4R",
    "Rev4 Straight": "R4S",
    "v2 - imx477": "477",
    "v3 - imx296": "296",
    "v3 - imx462": "462",
    "12mm": "12",
    "16mm": "16",
    "25mm": "25",
    "UBlox": "UBl",
    "GPSD (generic)": "GPD",
    "250 MB": "250",
    "500 MB": "500",
    "1 GB": "1G",
    "2 GB": "2G",
    "4 GB": "4G",
    "8 GB": "8G",
    "Unlimited": N_("Unl"),
    "Standard": N_("Std"),
    "Fallback": N_("Fbk"),
    "Custom": N_("Cus"),
    "Simple": N_("Sim"),
    "Circle": N_("Cir"),
    "Bullseye": N_("Bul"),
    "Brackets": N_("Bra"),
    "Dots": N_("Dot"),
    "Cross": N_("Crs"),
    "Pulse": N_("Pul"),
    "Fade": N_("Fad"),
    "Fast (1s)": "1s",
    "Medium (2s)": "2s",
    "Slow (3s)": "3s",
    "Very Slow (4s)": "4s",
    "Fixed": N_("Fix"),
    "15 min": "15m",
    "30 min": "30m",
    "1 h": "1h",
    "2 h": "2h",
    "Eyepiece view": N_("Eye"),
    "Compass": N_("Cmp"),
    "PiFinder": "PiF",
    "OnStep": "OnS",
    "Sidereal": N_("Sid"),
    "Lunar": N_("Lun"),
    "Solar": N_("Sol"),
    "WiFi": "WiF",
    "Driver default": N_("Def"),
    "OnStep 192.168.0.1": "OnS",
    "SkyWatcher 192.168.4.1": "SkW",
    "Nexus 10.0.0.1": "Nex",
    "/dev/ttyUSB0": "U0",
    "/dev/ttyUSB1": "U1",
    "/dev/ttyACM0": "A0",
    "/dev/ttyACM1": "A1",
    "SD card": "SD",
    "Server": N_("Srv"),
    "Both": N_("Bth"),
}


class Kind(Enum):
    CHECKBOX = "checkbox"
    VALUE = "value"
    SELECT = "select"
    ACTION = "action"
    NOT_USED = "not used"


class Mark(NamedTuple):
    """``text`` is the msgid of a VALUE. ``checked`` is for a CHECKBOX."""

    kind: Kind
    text: str = ""
    checked: bool = False


SELECT = Mark(Kind.SELECT)
NOT_USED = Mark(Kind.NOT_USED)


def shown_text(mark: Mark) -> str:
    """The translated text of a VALUE."""
    return _(mark.text)


def is_short(mark: Mark) -> bool:
    """False when the translation of a VALUE is too long."""
    return len(shown_text(mark)) <= MAX_CHARS


def _leaf_values(item: dict) -> list:
    """The values in a menu with multiple choices and in its groups."""
    values = []
    for child in item.get("items", []):
        if "value" in child:
            values.append(child["value"])
        values += _leaf_values(child)
    return values


def _multi_mark(item: dict, selected: Optional[list]) -> Mark:
    """How many of the values are selected. No list means all of them."""
    values = _leaf_values(item)
    count = (
        len(values) if selected is None else sum(value in selected for value in values)
    )
    if count == len(values):
        return Mark(Kind.VALUE, N_("All"))
    return Mark(Kind.VALUE, str(count))


def _value_mark(item: dict, value: Any) -> Mark:
    names = {str(child["name"]): child.get("value") for child in item["items"]}
    # 0 == False, but they are not the same value.
    name = next(
        (
            n
            for n, v in names.items()
            if v == value and isinstance(v, bool) == isinstance(value, bool)
        ),
        None,
    )
    if set(names) == {"On", "Off"}:
        return Mark(Kind.CHECKBOX, checked=name == "On")
    if name is None:
        return SELECT
    text = SHORT_VALUES.get(name, name)
    return Mark(Kind.VALUE, text) if len(text) <= MAX_CHARS else SELECT


def _number_text(item: dict, value: Any) -> str:
    if value is None or value == item["off_value"]:
        return N_("Off")
    return f"{value}{item['unit']}"


def not_used_reason(item: Optional[dict], menu) -> str:
    """The message that tells why a line has no effect now, or ""."""
    callback = item.get("not_used_callback") if item else None
    return callback(menu) if callback else ""


def is_unanswered(item: dict, menu) -> bool:
    """True when the user must still select the value of a setting."""
    callback = item.get("unanswered_callback")
    return bool(callback and callback(menu))


def has_live_value(item: dict) -> bool:
    """True when only the value_callback of the setting knows its value. It
    can be slow, so a menu calls it once when it opens."""
    return "value_callback" in item and "items" in item


def mark_of(item: dict, menu, live_value: Any = None) -> Optional[Mark]:
    """The mark of a line of ``menu`` (a UITextMenu), or None. ``live_value``
    is the result of the value_callback of the setting."""
    if not_used_reason(item, menu):
        return NOT_USED
    if is_unanswered(item, menu):
        return SELECT
    if checked := item.get("checked_callback"):
        return Mark(Kind.CHECKBOX, checked=bool(checked(menu)))
    if item.get("acts_at_once"):
        return Mark(Kind.ACTION)
    option = item.get("config_option")
    if "off_value" in item:
        return Mark(
            Kind.VALUE, _number_text(item, menu.config_object.get_option(option))
        )
    if not item.get("items") or item.get("group"):
        return None
    if option is None:
        return _value_mark(item, live_value) if has_live_value(item) else None
    stored = menu.config_object.get_option(option)
    if item.get("select") == "multi":
        return _multi_mark(item, stored)
    if live_value is not None:
        stored = live_value
    elif stored is None:
        # The menu itself selects the first value then.
        stored = item["items"][0].get("value")
    return _value_mark(item, stored)
