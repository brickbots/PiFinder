"""Who asked for a shutdown or a restart.

The journal is in RAM, so it is gone after a restart. Each part of the app
that can stop the system calls :func:`note` first. ``pifinder-stop-log``
(``nixos/stop-log.nix``) puts these lines in the stop record that it writes to
the SD card when the system stops.

Standard library only, and it never raises: a stop must not fail on its log.
"""

import logging
import time
from pathlib import Path

logger = logging.getLogger("StopRequest")

# In RAM (tmpfs), empty at each boot. nixos/services.nix creates the folder.
REQUEST_FILE = Path("/run/pifinder/stop-requests")
# The records that pifinder-stop-log writes. stop-1.txt is the newest.
RECORD_DIR = Path("/var/lib/pifinder/stop-logs")


def note(source: str) -> None:
    """Add a line with the time since boot and `source`."""
    logger.warning("Stop request: %s", source)
    try:
        uptime = time.clock_gettime(time.CLOCK_BOOTTIME)
        with REQUEST_FILE.open("a") as f:
            f.write(f"{uptime:.1f} s after boot: {source}\n")
    except (OSError, AttributeError):
        # No /run/pifinder (a development computer) or no CLOCK_BOOTTIME.
        logger.debug("Stop request not saved", exc_info=True)


def records(record_dir: Path = RECORD_DIR) -> list[Path]:
    """The stop records, newest first."""
    return sorted(record_dir.glob("stop-[0-9].txt"))
