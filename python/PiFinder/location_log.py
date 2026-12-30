"""
Keeps the position of the observer out of the log.

People share the log and the diagnostics records to get help. The log gets
the state and the accuracy of a GPS message (quality()). The position goes
through log_position() to a separate file, which the log download leaves out.
"""

import logging
import re
from typing import Any

# The log sink writes the records of this logger to FILE_NAME only.
LOGGER_NAME = "Location"
FILE_NAME = "location.log"

location_logger = logging.getLogger(LOGGER_NAME)
location_logger.propagate = False
location_logger.setLevel(logging.DEBUG)

# The fields that can go to the log. A field that is not in this list does
# not go to the log, so a new field of a receiver cannot show the position.
# The elevation and the azimuth of the satellites are not in the list: with
# the time, they give the position.
_QUALITY_FIELDS = frozenset(
    # The message and the fix
    ("class", "error", "source", "mode", "status", "lock", "lock_type")
    # The accuracy
    + ("error_in_m", "ecefpAcc", "hAcc", "vAcc", "tAcc", "sep", "eph", "epv", "ept")
    + ("hdop", "vdop", "pdop", "pDOP")
    # The time
    + ("time", "valid", "leapSeconds", "leapseconds")
    # The satellites
    + ("numSV", "nSat", "uSat", "satellites", "id", "PRN", "system", "gnssid")
    + ("svid", "signal", "ss", "used", "quality", "health")
)

# The part of a text that gives the site: a word such as "Lat" or "Site
# location", and the text from the first number after it. The local sidereal
# time (LST) gives the longitude.
_SITE_TEXT = re.compile(
    r"(\b(?:lat|latitude|long?|longitude|elevation|location|site|lst)\b\D*?)"
    r"[-+]?\d.*",
    re.IGNORECASE,
)


def quality(msg: Any) -> Any:
    """`msg` with only the fields that do not show the position."""
    if isinstance(msg, dict):
        result = {k: quality(v) for k, v in msg.items() if k in _QUALITY_FIELDS}
        if "source" in result:
            # "CONFIG: <name>" has the name of a saved location.
            result["source"] = str(result["source"]).split(":")[0]
        return result
    if isinstance(msg, (list, tuple)):
        return [quality(item) for item in msg]
    return msg


def without_site(text: str) -> str:
    """A text of a mount driver, without the values of the site."""
    return _SITE_TEXT.sub(r"\1...", text)


def log_position(logger: logging.Logger, level: int, text: str, fix: dict) -> None:
    """Log `fix` in two parts: the quality to `logger`, and all of it to the
    location file. The level of `logger` decides for both. Without a quality
    field in `fix`, `logger` gets only the text."""
    if logger.isEnabledFor(level):
        fields = quality(fix)
        if fields:
            logger.log(level, "%s: %s", text, fields)
        else:
            logger.log(level, "%s", text)
        location_logger.log(level, "%s: %s", text, fix)
