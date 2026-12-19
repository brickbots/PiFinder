"""The catalog object of a GoTo from a planetarium app (PiFinder.telescope_server.goto_target)."""

import math
import sys

import pytest

from PiFinder.telescope_server import goto_target
from PiFinder.composite_object import CompositeObject
from PiFinder.object_sequence import ObjectSequence

pytestmark = pytest.mark.unit

# M 52 (J2000).
M52_RA, M52_DEC = 351.2, 61.59


def _obj(object_id, ra, dec, catalog_code="NGC", sequence=1):
    return CompositeObject(
        object_id=object_id,
        ra=ra,
        dec=dec,
        catalog_code=catalog_code,
        sequence=sequence,
    )


def _find(objects, ra, dec):
    return goto_target.find_catalog_object(
        ObjectSequence.from_objects(objects), ra, dec
    )


def test_the_object_at_the_goto_position_is_found():
    m52 = _obj(1, M52_RA, M52_DEC, "M", 52)
    star = _obj(2, M52_RA + 1.0, M52_DEC)
    # The app's position is 1 arcminute off the PiFinder catalog.
    assert _find([star, m52], M52_RA, M52_DEC + 1 / 60) is m52


def test_the_nearest_object_wins():
    far = _obj(1, M52_RA, M52_DEC + 0.05, "M", 52)
    near = _obj(2, M52_RA, M52_DEC + 0.01, "NGC", 7654)
    assert _find([far, near], M52_RA, M52_DEC) is near


def test_at_the_same_place_the_messier_listing_wins():
    ngc = _obj(1, 10.6847, 41.2690, "NGC", 224)
    messier = _obj(1, 10.6850, 41.2692, "M", 31)
    other = _obj(1, 10.6846, 41.2689, "Abl", 3)
    assert _find([ngc, other, messier], 10.6847, 41.2690) is messier


def test_no_object_within_the_radius_gives_none():
    m52 = _obj(1, M52_RA, M52_DEC, "M", 52)
    assert _find([m52], M52_RA, M52_DEC + 0.2) is None
    assert _find([], M52_RA, M52_DEC) is None


def test_an_object_with_no_position_is_skipped():
    unknown = _obj(1, math.nan, math.nan, "SA", 1)
    assert _find([unknown], M52_RA, M52_DEC) is None


def test_the_match_works_across_ra_zero():
    obj = _obj(1, 359.99, 10.0, "NGC", 7814)
    assert _find([obj], 0.02, 10.0) is obj


def test_a_pushed_object_has_only_the_position():
    pushed = goto_target.pushed_object(M52_RA, M52_DEC, 7)
    assert pushed.catalog_code == "PUSH"
    assert (pushed.ra, pushed.dec) == (M52_RA, M52_DEC)
    assert pushed.object_id == sys.maxsize - 7
    assert pushed.const == "Cas"


class _Catalogs:
    def __init__(self, objects):
        self.objects = objects
        self.calls = []

    def get_objects(self, only_selected=True, filtered=True):
        self.calls.append((only_selected, filtered))
        return ObjectSequence.from_objects(self.objects)


def test_target_object_searches_all_catalogs_with_no_filter():
    m52 = _obj(1, M52_RA, M52_DEC, "M", 52)
    catalogs = _Catalogs([m52])
    assert goto_target.target_object(catalogs, M52_RA, M52_DEC, 1) is m52
    assert catalogs.calls == [(False, False)]


def test_target_object_is_a_pushed_object_in_empty_sky():
    catalogs = _Catalogs([_obj(1, M52_RA, M52_DEC, "M", 52)])
    pushed = goto_target.target_object(catalogs, 100.0, -20.0, 3)
    assert pushed.catalog_code == "PUSH"
    assert pushed.sequence == 3


def test_target_object_with_the_lookup_off_is_a_pushed_object():
    catalogs = _Catalogs([_obj(1, M52_RA, M52_DEC, "M", 52)])
    pushed = goto_target.target_object(catalogs, M52_RA, M52_DEC, 4, lookup=False)
    assert pushed.catalog_code == "PUSH"
    assert catalogs.calls == []
