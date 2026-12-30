"""The target of a GoTo from a planetarium app.

SkySafari and Stellarium send only the RA and Dec of a GoTo, over LX200
(pos_server) and over INDI (indi_device), not the name of the object. The
main process finds the catalog object at those coordinates, so that the
PiFinder shows the object by name. With no catalog object there, the target
is a pushed object with only the coordinates.
"""

import sys
from typing import Optional

import numpy as np

from PiFinder.calc_utils import sf_utils
from PiFinder.composite_object import CompositeObject, MagnitudeObject, SizeObject
from PiFinder.nearby import CATALOG_PRECEDENCE
from PiFinder.object_sequence import ObjectSequence

# An object matches a GoTo when its catalog position is this close. The
# catalogs of the planetarium app and of the PiFinder differ by much less.
MATCH_RADIUS_DEG = 0.1
# Objects closer together than this are at the same place: the catalog
# precedence (M, then NGC, then the rest) decides, so M 31 wins over NGC 224.
SAME_PLACE_DEG = 0.5 / 60


def separations_deg(
    ra_deg: np.ndarray, dec_deg: np.ndarray, ra0_deg: float, dec0_deg: float
) -> np.ndarray:
    """The great-circle distance of each position to (ra0, dec0), in degrees
    (haversine, exact at small distances)."""
    ra, dec = np.deg2rad(ra_deg), np.deg2rad(dec_deg)
    ra0, dec0 = np.deg2rad(ra0_deg), np.deg2rad(dec0_deg)
    hav = (
        np.sin((dec - dec0) / 2) ** 2
        + np.cos(dec) * np.cos(dec0) * np.sin((ra - ra0) / 2) ** 2
    )
    return np.rad2deg(2 * np.arcsin(np.sqrt(np.clip(hav, 0.0, 1.0))))


def find_catalog_object(
    objects: ObjectSequence,
    ra_deg: float,
    dec_deg: float,
    radius_deg: float = MATCH_RADIUS_DEG,
) -> Optional[CompositeObject]:
    """The catalog object at the J2000 position (ra, dec), or None when no
    object is within `radius_deg`. The nearest object wins. Of objects at the
    same place, the one of the catalog with the highest precedence wins."""
    if not len(objects):
        return None
    separation = separations_deg(
        objects.column("ra"), objects.column("dec"), ra_deg, dec_deg
    )
    # NaN (an object with no position now) is never within the radius.
    near = np.flatnonzero(separation <= radius_deg)
    if not len(near):
        return None
    codes = objects.column("catalog_code")[near]
    precedence = np.array([CATALOG_PRECEDENCE.get(code, 0) for code in codes])
    place = np.floor(separation[near] / SAME_PLACE_DEG)
    # lexsort sorts by the last key first.
    best = near[np.lexsort((separation[near], -precedence, place))[0]]
    return objects[int(best)]


def pushed_object(ra_deg: float, dec_deg: float, sequence: int) -> CompositeObject:
    """A target with no catalog object: only the J2000 position."""
    return CompositeObject.from_dict(
        {
            "id": -1,
            "object_id": sys.maxsize - sequence,
            "obj_type": "",
            "ra": ra_deg,
            "dec": dec_deg,
            "const": sf_utils.radec_to_constellation(ra_deg, dec_deg),
            "size": SizeObject([]),
            "mag": MagnitudeObject([]),
            "catalog_code": "PUSH",
            "sequence": sequence,
            # Either planetarium app can push, so don't name one of them here.
            "description": f"Pushed object nr {sequence}",
        }
    )


def target_object(
    catalogs, ra_deg: float, dec_deg: float, sequence: int, lookup: bool = True
) -> CompositeObject:
    """The object to show for a GoTo to the J2000 position (ra, dec): the
    catalog object there, from all catalogs and with no filter, else a
    pushed object. With `lookup` off (Advanced > GoTo Names), always a
    pushed object."""
    if lookup:
        found = find_catalog_object(
            catalogs.get_objects(only_selected=False, filtered=False),
            ra_deg,
            dec_deg,
        )
        if found is not None:
            return found
    return pushed_object(ra_deg, dec_deg, sequence)
