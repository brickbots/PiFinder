"""The mount command that follows a catalog object which moves.

A comet moves against the stars. The mount process follows it (see
mount_client/target_follow.py) from a ``follow_target`` command. The command
has all the data of the target, because the mount process has no catalogs:
position samples of the comet.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Optional

from PiFinder import calc_utils, comets
from PiFinder.mount_client.target_follow import FollowPoint, wrap_degrees

logger = logging.getLogger("FollowCommand")

# Samples of a comet: this many, this far apart.
SAMPLE_COUNT = 5
SAMPLE_STEP = timedelta(minutes=30)
# A comet slower than this gets a normal goto: it stays in a
# high power field for hours.
FOLLOW_MIN_ARCSEC_PER_HOUR = 60.0


def follow_command(obj, dt: Optional[datetime]) -> Optional[dict]:
    """The follow_target command for ``obj``, or None for an object that
    needs a normal goto."""
    if dt is None:
        return None
    try:
        if getattr(obj, "catalog_code", "") == "CM":
            return _samples_command(obj, dt, comets.comet_track)
    except Exception:
        # Element files change with each download: a goto is better than
        # no move.
        logger.exception("No follow samples for %s", obj.display_name)
    return None


def _samples_command(obj, dt: datetime, track) -> Optional[dict]:
    key = obj.names[0]
    times = [dt + SAMPLE_STEP * index for index in range(SAMPLE_COUNT)]
    positions = track(key, times)
    if len(positions) != len(times):
        return None
    samples = []
    for when, (ra, dec) in zip(times, positions):
        ra_now, dec_now = calc_utils.j2000_to_jnow(ra, dec, when)
        samples.append((when.timestamp(), float(ra_now), float(dec_now)))
    if _speed(samples[0], samples[1]) * 3600.0**2 < FOLLOW_MIN_ARCSEC_PER_HOUR:
        return None
    return {
        "type": "follow_target",
        "kind": "samples",
        "name": obj.names[0] if obj.names else obj.display_name,
        "samples": samples,
    }


def _speed(first, second) -> float:
    """The motion on the sky between two samples, in degrees per second."""
    (t0, ra0, dec0), (t1, ra1, dec1) = first, second
    seconds = t1 - t0
    rates = wrap_degrees(ra1 - ra0) / seconds, (dec1 - dec0) / seconds
    return FollowPoint(ra0, dec0, *rates, alt=0.0).speed
