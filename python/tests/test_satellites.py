"""Satellite element parsing, positions, magnitudes, passes and catalog."""

import dataclasses
import datetime
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from sgp4.io import compute_checksum
from skyfield.api import wgs84

import PiFinder.satellites as satellites
import PiFinder.satellite_catalog as satellite_catalog
import PiFinder.web_satellites as web_satellites
from PiFinder.calc_utils import sf_utils
from PiFinder.catalog_base import CatalogState
from PiFinder.catalog_arrays import name_to_t9_digits
from PiFinder.catalogs import Catalog, Catalogs
from PiFinder.state import Location
from PiFinder.ui.fonts import Font
from PiFinder.ui.object_list import UIObjectList
from PiFinder.utils import pifinder_dir
from satellite_helpers import (
    DECAYED_NORAD,
    GEO_TLE,
    ISS_NORAD,
    NOW,
    SAT_DATA as DATA,
    FakeDownloads,
    SatSharedState,
    decaying_elements,
    iss_elements,
    make_catalog,
    make_old,
    seed_groups,
    system_now,
)

ISS_FORMATS = ("tle", "3le", "2le", "json", "csv", "xml", "kvn")
BRUSSELS = wgs84.latlon(50.85, 4.35, 50.0)


@pytest.mark.unit
@pytest.mark.parametrize("suffix", ISS_FORMATS)
def test_every_format_gives_the_same_iss_elements(suffix):
    results, errors = satellites.parse_elements((DATA / f"25544.{suffix}").read_text())
    assert errors == []
    assert len(results) == 1
    element = results[0]
    assert element.norad_id == ISS_NORAD
    reference = iss_elements()
    assert abs((element.epoch - reference.epoch).total_seconds()) < 1e-3
    sat = satellites.TrackedSatellite.from_elements(element)
    ref_sat = satellites.TrackedSatellite.from_elements(reference)
    ra, dec = satellites.radec_at(sat, BRUSSELS, NOW)
    ref_ra, ref_dec = satellites.radec_at(ref_sat, BRUSSELS, NOW)
    assert ra == pytest.approx(ref_ra, abs=1e-3)
    assert dec == pytest.approx(ref_dec, abs=1e-3)


@pytest.mark.unit
def test_name_line_is_used_and_zero_prefix_is_removed():
    lines = (DATA / "25544.2le").read_text().strip().splitlines()
    text = "0 MY STATION\n" + "\n".join(lines)
    results, _errors = satellites.parse_elements(text)
    assert results[0].name == "MY STATION"
    no_name, _errors = satellites.parse_elements("\n".join(lines))
    assert no_name[0].name == f"NORAD {ISS_NORAD}"


@pytest.mark.unit
def test_many_sets_and_bad_checksum_are_reported_per_set():
    text = (DATA / "visual.tle").read_text()
    good, errors = satellites.parse_elements(text, "celestrak")
    assert len(good) == len(text.strip().splitlines()) // 3
    assert errors == []

    element = iss_elements()
    broken_digit = "1" if element.line2[68] != "1" else "2"
    broken = element.line2[:68] + broken_digit
    results, errors = satellites.parse_elements(
        f"BROKEN\n{element.line1}\n{broken}\n" + element.to_tle()
    )
    assert [r.name for r in results] == ["ISS (ZARYA)"]
    assert len(errors) == 1 and "checksum" in errors[0]


@pytest.mark.unit
def test_empty_or_unreadable_text_raises():
    with pytest.raises(satellites.ElementParseError):
        satellites.parse_elements("   ")
    with pytest.raises(satellites.ElementParseError):
        satellites.parse_elements("just some words")
    with pytest.raises(satellites.ElementParseError):
        satellites.parse_elements("{not json")


@pytest.mark.unit
@pytest.mark.parametrize(
    "number, norad", [("25544", 25544), ("A0001", 100001), ("Z9999", 339999)]
)
def test_alpha5_catalog_numbers(number, norad):
    results, errors = satellites.parse_elements(renumbered_tle(number))
    assert errors == []
    assert results[0].norad_id == norad


@pytest.mark.unit
def test_standard_magnitude_is_the_value_at_1000_km_and_90_degrees():
    assert satellites.apparent_magnitude(2.0, 1000.0, 90.0) == pytest.approx(2.0)
    # Twice the distance is 1.5 mag fainter; a fuller phase is brighter.
    assert satellites.apparent_magnitude(2.0, 2000.0, 90.0) == pytest.approx(
        3.505, abs=1e-3
    )
    assert satellites.apparent_magnitude(2.0, 1000.0, 30.0) < 2.0
    assert satellites.apparent_magnitude(2.0, 1000.0, 150.0) > 2.0


@pytest.mark.unit
def test_magnitude_table_has_the_iss():
    assert satellites.std_magnitude(ISS_NORAD) == pytest.approx(-1.3)
    assert satellites.std_magnitude(999999999) == satellites.DEFAULT_STD_MAG


@pytest.mark.unit
def test_cylindrical_shadow():
    sun = np.array([1.5e8, 0.0, 0.0])
    assert satellites.in_sunlight(np.array([7000.0, 0.0, 0.0]), sun)
    assert not satellites.in_sunlight(np.array([-7000.0, 0.0, 0.0]), sun)
    assert satellites.in_sunlight(np.array([-7000.0, 7000.0, 0.0]), sun)
    many = np.array([[7000.0, -7000.0], [0.0, 0.0], [0.0, 0.0]])
    assert list(satellites.in_sunlight(many, sun)) == [True, False]


@pytest.mark.unit
def test_look_gives_consistent_geometry_and_rates():
    sat = satellites.TrackedSatellite.from_elements(iss_elements())
    now = satellites.look(sat, BRUSSELS, NOW)
    later = satellites.look(sat, BRUSSELS, NOW + datetime.timedelta(seconds=1))
    (many,) = satellites.look_many([sat], BRUSSELS, NOW)
    assert (now.ra, now.dec, now.alt, now.mag) == (
        many.ra,
        many.dec,
        many.alt,
        many.mag,
    )
    assert -90 <= now.alt <= 90 and 0 <= now.az < 360
    # The ISS orbits about 420 km up: its range is never below that.
    assert now.range_km > 380
    ra_step = (later.ra - now.ra + 540) % 360 - 180
    assert now.ra_rate == pytest.approx(ra_step, abs=1e-3)
    assert now.dec_rate == pytest.approx(later.dec - now.dec, abs=1e-3)
    assert (now.mag is None) == (not now.sunlit)


@pytest.mark.unit
def test_passes_rise_culminate_and_set_in_order():
    sat = satellites.TrackedSatellite.from_elements(iss_elements())
    passes = satellites.find_passes(sat, BRUSSELS, NOW, hours=48)
    # The ISS passes over Brussels several times a day.
    assert len(passes) >= 4
    for item in passes:
        assert item.rise <= item.culmination <= item.set
        assert item.max_alt >= 10.0
        assert (item.set - item.rise).total_seconds() < 15 * 60
        if item.visible:
            assert item.rise <= item.visible_start <= item.visible_end <= item.set
            assert item.min_mag is not None
            # A visible pass needs a dark sky at the start of the visible part.
            sun = satellites.sun_context(BRUSSELS, item.visible_start)
            assert sun.sun_alt < satellites.DARK_SUN_ALT_DEG
    first = passes[0].to_dict()
    json.dumps(first)
    assert set(first) >= {"rise", "max_alt", "visible", "min_mag"}


# ---------------------------------------------------------------------------
# Pass search against Skyfield's find_events
# ---------------------------------------------------------------------------


def reference_passes(sat, topos, start, hours, min_alt=10.0):
    """Passes from Skyfield's find_events, with rise, culmination and set
    only. A pass that is in progress at the start or the end of the window
    is left out."""
    ts = sf_utils.ts
    t0 = ts.from_datetime(start)
    t1 = ts.from_datetime(start + datetime.timedelta(hours=hours))
    times, events = sat.satellite.find_events(topos, t0, t1, altitude_degrees=min_alt)
    difference = sat.satellite - topos
    passes = []
    rise = culmination = None
    for t, event in zip(times, events):
        if event == 0:
            rise, culmination = t, None
        elif event == 1 and rise is not None:
            culmination = t
        elif event == 2 and rise is not None and culmination is not None:
            alt = difference.at(culmination).altaz()[0].degrees
            passes.append(
                (
                    rise.utc_datetime(),
                    culmination.utc_datetime(),
                    t.utc_datetime(),
                    float(alt),
                )
            )
            rise = culmination = None
    return passes


@pytest.mark.unit
def test_pass_search_agrees_with_find_events():
    sats = visual_satellites() + [
        satellites.TrackedSatellite.from_elements(iss_elements())
    ]
    found = satellites.find_passes_many(sats, BRUSSELS, NOW, hours=24)
    total = 0
    for sat, passes in zip(sats, found):
        inside = [
            item
            for item in passes
            if item.rise > NOW and item.set < NOW + datetime.timedelta(hours=24)
        ]
        expected = reference_passes(sat, BRUSSELS, NOW, 24)
        assert len(inside) == len(expected), sat.name
        for item, (rise, culmination, set_time, max_alt) in zip(inside, expected):
            assert abs((item.rise - rise).total_seconds()) < 3, sat.name
            assert abs((item.set - set_time).total_seconds()) < 3, sat.name
            assert abs((item.culmination - culmination).total_seconds()) < 3
            assert item.max_alt == pytest.approx(max_alt, abs=0.1)
        total += len(inside)
    assert total > 30


@pytest.mark.unit
def test_one_satellite_search_is_the_many_satellite_search():
    sats = visual_satellites()[:4]
    many = satellites.find_passes_many(sats, BRUSSELS, NOW, hours=12)
    for sat, passes in zip(sats, many):
        # The grid of a chunk has the smallest step of its satellites, so the
        # times differ a little.
        alone = satellites.find_passes(sat, BRUSSELS, NOW, hours=12)
        assert len(alone) == len(passes)
        for one, other in zip(alone, passes):
            for key in ("rise", "culmination", "set"):
                gap = getattr(one, key) - getattr(other, key)
                assert abs(gap.total_seconds()) < 1
            assert one.max_alt == pytest.approx(other.max_alt, abs=0.02)
            assert one.visible == other.visible


@pytest.mark.unit
def test_pass_visibility_follows_the_sun_and_the_shadow():
    sat = satellites.TrackedSatellite.from_elements(iss_elements())
    passes = satellites.find_passes(sat, BRUSSELS, NOW, hours=48)
    assert any(item.visible for item in passes)
    for item in passes:
        if not item.visible:
            continue
        for moment in (item.visible_start, item.visible_end):
            (look,) = satellites.look_many([sat], BRUSSELS, moment)
            # The samples are 10 s apart; the look is at a sample time.
            assert look.visible
            # min_mag is the brightest magnitude of the visible part.
            assert look.mag >= item.min_mag - 0.01


@pytest.mark.unit
def test_geostationary_satellite_has_one_pass_for_the_full_window():
    results, _errors = satellites.parse_elements(GEO_TLE)
    sat = satellites.TrackedSatellite.from_elements(results[0])
    below = wgs84.subpoint_of(sat.satellite.at(sf_utils.ts.from_datetime(NOW)))
    topos = wgs84.latlon(45.0, below.longitude.degrees, 0.0)
    passes = satellites.find_passes(sat, topos, NOW, hours=24)
    assert len(passes) == 1
    item = passes[0]
    assert item.rise == NOW
    assert item.set == NOW + datetime.timedelta(hours=24)
    assert NOW <= item.culmination <= item.set
    highest = max(
        satellites.look(sat, topos, NOW + datetime.timedelta(minutes=m)).alt
        for m in range(0, 24 * 60 + 1, 10)
    )
    assert 30 < item.max_alt == pytest.approx(highest, abs=0.05)


@pytest.mark.unit
def test_passes_in_progress_at_the_start_and_at_the_end_of_the_window():
    sat = satellites.TrackedSatellite.from_elements(iss_elements())
    first = satellites.find_passes(sat, BRUSSELS, NOW, hours=24)[0]
    # The window starts after the culmination and ends before the next one.
    start = first.culmination + datetime.timedelta(seconds=60)
    following = satellites.find_passes(sat, BRUSSELS, start, hours=24)[1]
    hours = (following.culmination - start).total_seconds() / 3600.0 - 0.01
    end = start + datetime.timedelta(hours=hours)
    passes = satellites.find_passes(sat, BRUSSELS, start, hours=hours)

    head, tail = passes[0], passes[-1]
    assert head.rise == head.culmination == start
    assert abs((head.set - first.set).total_seconds()) < 1
    assert head.max_alt == pytest.approx(
        satellites.look(sat, BRUSSELS, start).alt, abs=0.05
    )
    assert tail.culmination == tail.set == end
    assert abs((tail.rise - following.rise).total_seconds()) < 1
    assert tail.max_alt == pytest.approx(
        satellites.look(sat, BRUSSELS, end).alt, abs=0.05
    )


@pytest.mark.unit
def test_element_set_that_sgp4_cannot_propagate_is_skipped(caplog):
    bad = satellites.TrackedSatellite.from_elements(decaying_elements())
    iss = satellites.TrackedSatellite.from_elements(iss_elements())
    with caplog.at_level("WARNING", logger="Satellites"):
        found = satellites.find_passes_many([bad, iss], BRUSSELS, NOW, hours=24)
    assert found[0] == []
    assert len(found[1]) >= 2
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1 and "DECAYED" in warnings[0].getMessage()


@pytest.mark.unit
def test_a_decayed_satellite_has_no_position():
    decayed = satellites.TrackedSatellite.from_elements(decaying_elements(24.0))
    look = satellites.look(decayed, BRUSSELS, NOW)
    assert not look.valid
    assert np.isnan([look.alt, look.az, look.range_km]).all()
    assert satellites.compass(look.az) == ""
    assert satellites.radec_at(decayed, BRUSSELS, NOW) is None
    # The same satellite before it decays.
    before = NOW - datetime.timedelta(hours=12)
    assert satellites.look(decayed, BRUSSELS, before).valid


@pytest.mark.unit
def test_a_decayed_satellite_has_no_position_in_the_catalog(catalog, tmp_path):
    satellites.save_user_elements([decaying_elements(24.0)], tmp_path)
    catalog.do_timed_task()
    obj = next(o for o in catalog._get_objects() if o.sequence == DECAYED_NORAD)
    assert obj.description == "No position\nElements not usable"
    assert catalog.radec_of(DECAYED_NORAD, NOW) is None
    # A satellite that had a position before: its next pass goes too.
    obj.next_pass_ts = NOW.timestamp()
    sat = catalog.tracked(DECAYED_NORAD)
    look = satellites.look(sat, BRUSSELS, NOW)
    catalog._update_object(obj, sat, look, datetime.timezone.utc, None)
    assert obj.next_pass_ts is None
    assert catalog.list_info_text(obj) == "--"

    detail = web_satellites.satellite_detail(
        DECAYED_NORAD, NOW, SatSharedState(NOW).location(), directory=tmp_path
    )
    assert detail["no_position"] and detail["now"] is None
    assert detail["passes"] == []


@pytest.mark.unit
def test_pass_grid_step_is_a_fraction_of_the_orbit():
    iss = satellites.TrackedSatellite.from_elements(iss_elements()).satellite.model
    # 92.9 minute orbit: 1/20 of it.
    assert satellites._grid_step_seconds(iss) == pytest.approx(279, abs=2)
    results, _errors = satellites.parse_elements(GEO_TLE)
    geo = satellites.TrackedSatellite.from_elements(results[0]).satellite.model
    assert satellites._grid_step_seconds(geo) == satellites.PASS_GRID_MAX_SECONDS


@pytest.mark.unit
def test_user_elements_are_saved_replaced_and_deleted(tmp_path):
    element = iss_elements()
    satellites.save_user_elements([element], tmp_path)
    renamed = satellites.SatElements(
        "STATION", element.norad_id, element.line1, element.line2
    )
    satellites.save_user_elements([renamed], tmp_path)
    stored = satellites.load_user_elements(tmp_path)
    assert [(e.name, e.source) for e in stored] == [("STATION", "user")]
    assert satellites.delete_element("user", ISS_NORAD, tmp_path)
    assert not satellites.delete_element("user", ISS_NORAD, tmp_path)
    assert satellites.load_user_elements(tmp_path) == []


@pytest.mark.unit
def test_all_elements_merge_groups_and_drop_old_sets(tmp_path):
    seed_groups(tmp_path)
    group_count = len(satellites.read_tle_file(tmp_path / "visual.tle", "celestrak"))
    merged = satellites.load_all_elements(NOW, tmp_path)
    ids = [e.norad_id for e in merged]
    assert len(ids) == len(set(ids))
    assert ISS_NORAD in ids
    assert len(merged) >= group_count
    far_future = NOW + datetime.timedelta(days=satellites.MAX_ELEMENT_AGE_DAYS + 5)
    assert satellites.load_all_elements(far_future, tmp_path) == []


def old_iss_elements() -> satellites.SatElements:
    """The ISS set with an older epoch (day 300.5 of 2026) and its own name."""
    element = iss_elements()
    line1 = element.line1[:18] + "26300.50000000" + element.line1[32:68]
    line1 += str(compute_checksum(line1))
    results, errors = satellites.parse_elements(f"OLD ISS\n{line1}\n{element.line2}\n")
    assert errors == [], errors
    return results[0]


@pytest.mark.unit
def test_an_older_user_set_does_not_replace_a_newer_download(tmp_path):
    (tmp_path / "stations.tle").write_text(iss_elements().to_tle())
    satellites.save_user_elements([old_iss_elements()], tmp_path)
    merged = {e.norad_id: e for e in satellites.load_all_elements(NOW, tmp_path)}
    assert merged[ISS_NORAD].source == "celestrak"


@pytest.mark.unit
@pytest.mark.parametrize(
    "old_group, new_group", [("visual", "stations"), ("stations", "visual")]
)
def test_the_newer_set_of_a_satellite_in_two_groups_is_used(
    tmp_path, old_group, new_group
):
    """The groups download at different times, so their sets of one
    satellite can have different epochs."""
    seed_groups(tmp_path, [], ["visual", "stations"])
    (tmp_path / f"{old_group}.tle").write_text(old_iss_elements().to_tle())
    (tmp_path / f"{new_group}.tle").write_text(iss_elements().to_tle())
    merged = {e.norad_id: e for e in satellites.load_all_elements(NOW, tmp_path)}
    assert merged[ISS_NORAD].epoch == iss_elements().epoch


@pytest.mark.unit
def test_group_download_is_needed_only_when_old(tmp_path):
    now = datetime.datetime.now(datetime.timezone.utc)
    assert satellites.group_download_needed("visual", now, tmp_path)[0]
    (tmp_path / "visual.tle").write_text("x")
    assert not satellites.group_download_needed("visual", now, tmp_path)[0]
    later = now + datetime.timedelta(hours=satellites.DOWNLOAD_INTERVAL_HOURS + 1)
    assert satellites.group_download_needed("visual", later, tmp_path)[0]


# ---------------------------------------------------------------------------
# Catalog
# ---------------------------------------------------------------------------


def sync_table(directory: Path) -> web_satellites.PassTable:
    """A web pass table that computes in the calling thread."""
    return web_satellites.PassTable(directory, start_thread=lambda run: run())


def web_rows(kind: str, directory: Path) -> list:
    """The web rows of the user sets of ``kind``."""
    tracked = satellites.load_tracked(NOW, directory)
    return web_satellites.own_rows(kind, NOW, tracked, directory)


def web_passes(directory: Path, visible_only: bool = False, **kwargs):
    return web_satellites.upcoming_passes(
        NOW,
        SatSharedState(NOW).location(),
        visible_only,
        directory,
        table=sync_table(directory),
        **kwargs,
    )


@pytest.fixture
def catalog(tmp_path):
    seed_groups(tmp_path)
    return make_catalog(tmp_path)


@pytest.mark.unit
def test_catalog_builds_objects_with_norad_sequences(catalog):
    assert catalog.initialized
    assert catalog.get_status().current == CatalogState.READY
    iss = catalog.get_object_by_sequence(ISS_NORAD)
    assert iss is not None
    assert iss.obj_type == "Sat"
    assert iss.catalog_code == "SA"
    assert iss.names == ["ISS (ZARYA)"]
    assert "NORAD 25544" in iss.description
    assert iss.mag.filter_mag < 5


@pytest.mark.unit
def test_catalog_updates_objects_in_place(catalog):
    iss = catalog.get_object_by_sequence(ISS_NORAD)
    first = (iss.ra, iss.dec)
    catalog.shared_state.dt = NOW + datetime.timedelta(minutes=5)
    catalog.do_timed_task()
    assert catalog.get_object_by_sequence(ISS_NORAD) is iss
    assert (iss.ra, iss.dec) != first


@pytest.mark.unit
def test_live_radec_follows_the_satellite(catalog):
    iss = catalog.get_object_by_sequence(ISS_NORAD)
    later = NOW + datetime.timedelta(seconds=30)
    ra, dec = satellite_catalog.live_radec(iss, later)
    sat = catalog.tracked(ISS_NORAD)
    assert (ra, dec) == pytest.approx(satellites.radec_at(sat, BRUSSELS, later))
    assert satellite_catalog.live_radec(object(), later) is None


@pytest.mark.unit
def test_web_pass_table_lists_the_passes(catalog):
    rows, info = web_passes(catalog.data_directory)
    assert info["state"] == "ready"
    assert info["timezone"] == "Europe/Brussels"
    assert rows and {"rise_local", "rise_dir"} <= set(rows[0])
    assert ISS_NORAD in {row["norad_id"] for row in rows}
    rises = [row["rise"] for row in rows]
    assert rises == sorted(rises)
    assert len(rows) <= web_satellites.PASS_TABLE_ROWS
    iss = catalog.get_object_by_sequence(ISS_NORAD)
    assert iss.next_pass_ts is None or iss.next_pass_ts > 0


@pytest.mark.unit
def test_web_entry_is_picked_up_by_the_catalog(catalog):
    found, errors = web_satellites.add_elements(
        "", name="", norad="", directory=catalog.data_directory
    )
    assert found == [] and errors == []
    record = json.loads((DATA / "25544.json").read_text())[0]
    record["NORAD_CAT_ID"] = 99901
    record["OBJECT_NAME"] = "TEST SAT"
    found, errors = web_satellites.add_elements(
        json.dumps(record), name="My test", directory=catalog.data_directory
    )
    assert errors == [] and [e.name for e in found] == ["My test"]
    catalog.do_timed_task()
    obj = catalog.get_object_by_sequence(99901)
    assert obj is not None and obj.names == ["My test"]
    assert "web entry" in obj.description


@pytest.mark.unit
def test_satellite_detail_for_the_web_page(catalog):
    detail = web_satellites.satellite_detail(
        ISS_NORAD,
        NOW,
        catalog.shared_state.location(),
        days=1.0,
        directory=catalog.data_directory,
    )
    assert detail["name"] == "ISS (ZARYA)"
    assert detail["now"]["range_km"] > 380
    assert detail["now"]["rate_arcmin_s"] > 0
    assert detail["passes"]


@pytest.mark.unit
def test_object_id_stays_the_same_after_a_rebuild(catalog):
    iss = catalog.get_object_by_sequence(ISS_NORAD)
    # No file times: the next update builds the objects again.
    catalog._file_mtimes = {}
    catalog.do_timed_task()
    again = catalog.get_object_by_sequence(ISS_NORAD)
    assert again is not iss and again == iss
    # A virtual id: the object is not in the object database.
    assert iss.object_id < 0
    assert iss == satellites.make_object(ISS_NORAD, "ISS")


@pytest.mark.unit
def test_satellite_detail_finds_a_satellite_of_any_selected_group(tmp_path):
    seed_groups(tmp_path, ["amateur"], ["amateur"])
    detail = web_satellites.satellite_detail(ISS_NORAD, NOW, None, directory=tmp_path)
    assert detail is not None and detail["enabled"]
    web_satellites.set_enabled("group", "amateur", False, tmp_path)
    detail = web_satellites.satellite_detail(ISS_NORAD, NOW, None, directory=tmp_path)
    assert detail is not None and not detail["enabled"]


@pytest.mark.unit
def test_user_standard_magnitude_replaces_the_table(catalog):
    found, errors = web_satellites.add_elements(
        (DATA / "25544.3le").read_text(),
        std_mag="0.5",
        directory=catalog.data_directory,
    )
    assert errors == [] and found
    catalog.do_timed_task()
    assert catalog.tracked(ISS_NORAD).std_mag == pytest.approx(0.5)
    satellites.save_user_mag(ISS_NORAD, None, catalog.data_directory)
    catalog.do_timed_task()
    assert catalog.tracked(ISS_NORAD).std_mag == pytest.approx(-1.3)


@pytest.mark.unit
def test_bright_pass_filter(catalog):
    every, _info = web_passes(catalog.data_directory, True)
    bright, _info = web_passes(catalog.data_directory, True, max_mag=3.0)
    assert len(bright) <= len(every)
    assert all(row["min_mag"] <= 3.0 for row in bright)


# ---------------------------------------------------------------------------
# Many satellites at one time
# ---------------------------------------------------------------------------


def visual_satellites() -> list:
    elements, _errors = satellites.parse_elements((DATA / "visual.tle").read_text())
    return [satellites.TrackedSatellite.from_elements(e) for e in elements]


def renumbered_tle(norad_id, name: str = "HAND MADE") -> str:
    """The ISS element set with another catalog number, as a typed TLE.
    A text number, for example "A0001", is used as it is."""
    element = iss_elements()
    number = norad_id if isinstance(norad_id, str) else f"{norad_id:05d}"
    lines = []
    for line in (element.line1, element.line2):
        line = line[:2] + number + line[7:68]
        lines.append(line + str(compute_checksum(line)))
    return f"{name}\n{lines[0]}\n{lines[1]}\n"


def skyfield_look(sat, topos, dt) -> SimpleNamespace:
    """The position and the brightness of a satellite from Skyfield, one
    satellite at a time: the reference of look_many."""
    sun = satellites.sun_context(topos, dt)
    topocentric = (sat.satellite - topos).at(sun.t)
    alt, az, distance = topocentric.altaz()
    ra, dec, _ = topocentric.radec()
    sat_km = sat.satellite.at(sun.t).position.km
    sunlit = bool(satellites.in_sunlight(sat_km, sun.sun_geocentric_km))
    mag = None
    if sunlit:
        phase = satellites.phase_angle_deg(
            sat_km, sun.sun_geocentric_km, topos.at(sun.t).position.km
        )
        mag = satellites.apparent_magnitude(sat.std_mag, distance.km, float(phase))
    return SimpleNamespace(
        alt=alt.degrees,
        az=az.degrees,
        ra=ra._degrees,
        dec=dec.degrees,
        range_km=distance.km,
        sunlit=sunlit,
        mag=mag,
    )


@pytest.mark.unit
def test_look_many_agrees_with_skyfield():
    """look_many gives RA/Dec in GCRS and Skyfield in ICRS, without light
    time. The two agree to a few arcseconds."""
    sats = visual_satellites()
    assert len(sats) > 10
    many = satellites.look_many(sats, BRUSSELS, NOW)
    for sat, fast in zip(sats, many):
        slow = skyfield_look(sat, BRUSSELS, NOW)
        assert fast.alt == pytest.approx(slow.alt, abs=1e-3)
        assert (fast.az - slow.az + 180) % 360 - 180 == pytest.approx(0, abs=1e-2)
        assert (fast.ra - slow.ra + 180) % 360 - 180 == pytest.approx(0, abs=1e-2)
        assert fast.dec == pytest.approx(slow.dec, abs=1e-3)
        assert fast.range_km == pytest.approx(slow.range_km, rel=1e-5)
        assert fast.sunlit == slow.sunlit
        assert (fast.mag is None) == (slow.mag is None)
        if fast.mag is not None:
            assert fast.mag == pytest.approx(slow.mag, abs=1e-3)
    assert satellites.look_many([], BRUSSELS, NOW) == []


@pytest.mark.unit
def test_seconds_until_set_is_the_horizon_crossing():
    iss = satellites.TrackedSatellite.from_elements(iss_elements())
    moment = satellites.find_passes(iss, BRUSSELS, NOW, hours=24)[0].culmination
    sats = visual_satellites() + [iss]
    looks = satellites.look_many(sats, BRUSSELS, moment)
    waits = satellites.seconds_until_set(sats, BRUSSELS, moment)
    assert waits[-1] is not None
    checked = 0
    for sat, now, wait in zip(sats, looks, waits):
        if now.alt <= 0:
            assert wait is None
            continue
        if wait is None:
            continue
        before = moment + datetime.timedelta(seconds=max(wait - 2, 0))
        after = moment + datetime.timedelta(seconds=wait + 2)
        assert satellites.look(sat, BRUSSELS, before).alt > 0
        assert satellites.look(sat, BRUSSELS, after).alt < 0
        checked += 1
    assert checked > 0


@pytest.mark.unit
def test_seconds_until_set_of_a_satellite_that_stays_up_is_none():
    iss = satellites.TrackedSatellite.from_elements(iss_elements())
    moment = satellites.find_passes(iss, BRUSSELS, NOW, hours=24)[0].culmination
    # The ISS sets some minutes after its culmination: not in one minute.
    assert satellites.seconds_until_set([iss], BRUSSELS, moment, 60.0) == [None]
    assert satellites.seconds_until_set([iss], BRUSSELS, moment)[0] > 60.0
    results, _errors = satellites.parse_elements(GEO_TLE)
    geo = satellites.TrackedSatellite.from_elements(results[0])
    below = wgs84.subpoint_of(geo.satellite.at(sf_utils.ts.from_datetime(NOW)))
    topos = wgs84.latlon(45.0, below.longitude.degrees, 0.0)
    assert satellites.seconds_until_set([geo], topos, NOW) == [None]
    assert satellites.seconds_until_set([], BRUSSELS, NOW) == []


@pytest.mark.unit
def test_epoch_is_computed_once():
    element = iss_elements()
    assert element.epoch is element.epoch


# ---------------------------------------------------------------------------
# User data: magnitudes and the selection
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_delete_removes_the_magnitude_and_the_selection_entry(tmp_path):
    satellites.save_user_elements([iss_elements()], tmp_path)
    satellites.save_user_mag(ISS_NORAD, 1.5, tmp_path)
    satellites.set_enabled("user", ISS_NORAD, False, tmp_path)
    assert satellites.delete_element("user", ISS_NORAD, tmp_path)
    assert satellites.load_user_mags(tmp_path) == {}
    assert satellites.load_selection(tmp_path).enabled("user", ISS_NORAD)


@pytest.mark.unit
def test_selection_is_stored_and_filters_the_elements(tmp_path):
    (tmp_path / "visual.tle").write_text((DATA / "visual.tle").read_text())
    web_satellites.add_elements(renumbered_tle(90001), directory=tmp_path)
    every = {e.norad_id for e in satellites.load_all_elements(NOW, tmp_path)}
    assert 90001 in every and len(every) > 10

    satellites.set_group_enabled("visual", False, tmp_path)
    assert json.loads((tmp_path / satellites.SELECTION_FILE_NAME).read_text())
    ids = {e.norad_id for e in satellites.load_all_elements(NOW, tmp_path)}
    assert ids == {90001}
    stored = satellites.load_all_elements(NOW, tmp_path, include_disabled=True)
    assert {e.norad_id for e in stored} == every

    satellites.set_enabled("user", 90001, False, tmp_path)
    assert satellites.load_all_elements(NOW, tmp_path) == []
    assert [e.norad_id for e in satellites.load_user_elements(tmp_path)] == [90001]

    satellites.set_group_enabled("visual", True, tmp_path)
    satellites.set_enabled("user", 90001, True, tmp_path)
    assert {e.norad_id for e in satellites.load_all_elements(NOW, tmp_path)} == every
    with pytest.raises(ValueError):
        satellites.set_group_enabled("no-such-group", False, tmp_path)


@pytest.mark.unit
def test_web_rows_show_the_selection(tmp_path):
    web_satellites.add_elements(renumbered_tle(90001), directory=tmp_path)
    web_satellites.set_enabled("group", "stations", False, tmp_path)
    web_satellites.set_enabled("user", "90001", False, tmp_path)
    groups = {
        r["group"]: r["enabled"] for r in web_satellites.group_status(NOW, tmp_path)
    }
    assert [name for name, enabled in groups.items() if enabled] == ["visual"]
    assert list(groups) == list(satellites.CELESTRAK_GROUPS)
    assert [r["enabled"] for r in web_rows("user", tmp_path)] == [False]
    with pytest.raises(ValueError):
        web_satellites.set_enabled("other", "1", True, tmp_path)
    with pytest.raises(ValueError):
        web_satellites.set_enabled("user", "abc", True, tmp_path)


@pytest.mark.unit
def test_hand_made_tle_outside_every_group_enters_the_catalog(catalog):
    directory = catalog.data_directory
    assert catalog.get_object_by_sequence(90001) is None
    found, errors = web_satellites.add_elements(
        renumbered_tle(90001, "USA 999"), directory=directory
    )
    assert errors == [] and [e.norad_id for e in found] == [90001]
    catalog.do_timed_task()
    obj = catalog.get_object_by_sequence(90001)
    assert obj is not None and obj.names == ["USA 999"]
    assert 90001 in catalog._passes
    detail = web_satellites.satellite_detail(
        90001, NOW, catalog.shared_state.location(), days=0.0, directory=directory
    )
    assert detail["enabled"] and detail["source"] == "user"


@pytest.mark.unit
def test_catalog_follows_the_selection_without_a_restart(catalog):
    directory = catalog.data_directory
    web_satellites.add_elements(renumbered_tle(90001), directory=directory)
    catalog.do_timed_task()
    count = len(catalog.get_objects())
    assert catalog.get_object_by_sequence(90001) is not None

    web_satellites.set_enabled("user", "90001", False, directory)
    web_satellites.set_enabled("group", "visual", False, directory)
    catalog.do_timed_task()
    # The stations group stays, and it holds only the ISS.
    assert [obj.sequence for obj in catalog.get_objects()] == [ISS_NORAD]
    assert list(catalog._passes) == [ISS_NORAD]
    rows, _info = web_passes(directory)
    assert {row["norad_id"] for row in rows} == {ISS_NORAD}
    detail = web_satellites.satellite_detail(
        90001, NOW, catalog.shared_state.location(), days=0.0, directory=directory
    )
    assert detail is not None and not detail["enabled"]

    web_satellites.set_enabled("user", "90001", True, directory)
    web_satellites.set_enabled("group", "visual", True, directory)
    catalog.do_timed_task()
    assert len(catalog.get_objects()) == count


@pytest.mark.unit
def test_web_pass_table_follows_the_selection(catalog):
    directory = catalog.data_directory
    table = sync_table(directory)
    location = catalog.shared_state.location()
    before, _info = web_satellites.upcoming_passes(
        NOW, location, False, directory, table=table
    )
    assert any(row["norad_id"] != ISS_NORAD for row in before)
    # The catalog did not run after this change. The web table computes again.
    web_satellites.set_enabled("group", "visual", False, directory)
    after, _info = web_satellites.upcoming_passes(
        NOW, location, False, directory, table=table
    )
    assert after and {row["norad_id"] for row in after} == {ISS_NORAD}


# ---------------------------------------------------------------------------
# Web form checks
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_norad_number_messages(tmp_path, monkeypatch):
    def no_elements(norad):
        raise satellites.ElementParseError("no element sets found")

    monkeypatch.setattr(satellites, "fetch_by_norad", no_elements)
    _found, errors = web_satellites.add_elements("", norad="99999", directory=tmp_path)
    assert errors == ["CelesTrak has no elements for NORAD 99999"]
    for text in ("abc", "-4", "0"):
        _found, errors = web_satellites.add_elements("", norad=text, directory=tmp_path)
        assert errors == [f"not a NORAD number: {text}"]

    def network_down(norad):
        raise OSError("no route")

    monkeypatch.setattr(satellites, "fetch_by_norad", network_down)
    _found, errors = web_satellites.add_elements("", norad="25544", directory=tmp_path)
    assert errors == ["CelesTrak: no route"]


@pytest.mark.unit
@pytest.mark.parametrize("text", ["nan", "inf", "-inf", "bright"])
def test_magnitude_must_be_a_finite_number(tmp_path, text):
    found, errors = web_satellites.add_elements(
        (DATA / "25544.3le").read_text(), std_mag=text, directory=tmp_path
    )
    assert found and errors == [f"not a magnitude: {text}"]
    assert satellites.load_user_mags(tmp_path) == {}


# ---------------------------------------------------------------------------
# Downloads
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_forced_download_is_refused_a_short_time_after_a_download(
    tmp_path, monkeypatch
):
    downloads = FakeDownloads()
    monkeypatch.setattr(satellites, "download_group", downloads)
    first = satellites.refresh_groups(system_now(), True, tmp_path)
    assert first.status == "downloaded" and first.ok
    assert downloads.groups == list(satellites.DEFAULT_GROUPS)

    again = satellites.refresh_groups(system_now(), True, tmp_path)
    assert again.status == "too_soon" and not again.ok
    assert 0 < again.wait_seconds <= satellites.MIN_FORCED_DOWNLOAD_SECONDS
    assert len(downloads.groups) == len(satellites.DEFAULT_GROUPS)
    assert again.wait_seconds > satellites.MIN_FORCED_DOWNLOAD_SECONDS - 60
    assert "Wait 2 h 00 min" in web_satellites.refresh_message(again)[1]

    # One second before the end of the 2 h the download is still refused.
    almost = system_now() + datetime.timedelta(
        seconds=satellites.MIN_FORCED_DOWNLOAD_SECONDS - 1
    )
    assert satellites.refresh_groups(almost, True, tmp_path).status == "too_soon"
    assert len(downloads.groups) == len(satellites.DEFAULT_GROUPS)

    later = system_now() + datetime.timedelta(
        seconds=satellites.MIN_FORCED_DOWNLOAD_SECONDS + 1
    )
    assert satellites.refresh_groups(later, True, tmp_path).status == "downloaded"
    assert satellites.refresh_groups(later, False, tmp_path).status == "current"


@pytest.mark.unit
@pytest.mark.parametrize(
    "seconds, text",
    [
        (5.0, "Wait 1 min"),
        (300.0, "Wait 5 min"),
        (3540.0, "Wait 59 min"),
        (3541.0, "Wait 1 h 00 min"),
        (6300.0, "Wait 1 h 45 min"),
        (7199.5, "Wait 2 h 00 min"),
    ],
)
def test_refused_group_message_shows_hours_from_60_min(seconds, text):
    result = satellites.GroupRefresh(
        "too_soon", wait_seconds=seconds, refused=(("visual", seconds),)
    )
    _message, error = web_satellites.refresh_message(result)
    assert error == f"Brightest: the last download is too recent. {text}."


@pytest.mark.unit
def test_only_one_download_runs_at_a_time(tmp_path, monkeypatch):
    results = []

    def download_during_a_download(group, directory=None, progress_callback=None):
        results.append(satellites.refresh_groups(system_now(), True, tmp_path))
        return satellites.DownloadResult(True, None, None)

    monkeypatch.setattr(satellites, "download_group", download_during_a_download)
    assert satellites.refresh_groups(system_now(), True, tmp_path).status == (
        "downloaded"
    )
    assert results and {result.status for result in results} == {"busy"}
    assert web_satellites.refresh_message(results[0])[1]


@pytest.mark.unit
def test_failed_download_is_tried_again_soon_and_shows_an_error(tmp_path, monkeypatch):
    downloads = FakeDownloads(success=False)
    monkeypatch.setattr(satellites, "download_group", downloads)
    cat = make_catalog(tmp_path, sync_passes=False, build=False)
    assert cat.get_status().current == CatalogState.CALCULATING
    result = cat._refresh_sources()
    assert result.status == "failed"
    assert result.failed == satellites.DEFAULT_GROUPS
    first_wait = satellites.FAILED_RETRY_SECONDS[0]
    assert cat._download_wait_seconds(result) == pytest.approx(first_wait, abs=5)
    # Without files the catalog is built empty, and the status tells why.
    cat.do_timed_task()
    status = cat.get_status()
    assert status.current == CatalogState.ERROR
    assert status.data == {
        "reason": "failed",
        "groups": list(satellites.DEFAULT_GROUPS),
    }
    assert "Download failed" in web_satellites.refresh_message(result)[1]

    downloads.success = True
    result = cat._refresh_sources(force=True)
    assert result.status == "downloaded"
    assert cat._download_wait_seconds(result) == cat.DOWNLOAD_RETRY_SECONDS
    cat.do_timed_task()
    assert cat.get_status().current == CatalogState.READY


@pytest.mark.unit
def test_device_refresh_is_refused_after_a_recent_download(catalog, monkeypatch):
    # The fixture wrote the group files a moment ago.
    downloads = FakeDownloads()
    monkeypatch.setattr(satellites, "download_group", downloads)
    wait = catalog.refresh()
    assert wait is not None and 0 < wait <= satellites.MIN_FORCED_DOWNLOAD_SECONDS
    assert downloads.groups == []


# A file age that permits a forced download, below the automatic age.
OLDER_THAN_FORCED_WAIT_HOURS = satellites.MIN_FORCED_DOWNLOAD_SECONDS / 3600.0 + 1


@pytest.mark.unit
def test_group_list_has_the_small_groups_and_marks_the_large_groups():
    names = satellites.CELESTRAK_GROUPS
    assert len(names) == len(set(names))
    for name in ("visual", "stations", "amateur", "weather", "gps-ops", "geo"):
        assert name in names
    large = {group.name for group in satellites.AVAILABLE_GROUPS if group.large}
    assert large == {"active", "starlink", "oneweb", "kuiper"}
    assert not large & set(satellites.DEFAULT_GROUPS)
    assert all(group.label for group in satellites.AVAILABLE_GROUPS)


@pytest.mark.unit
def test_selection_default_is_visual_and_stations(tmp_path):
    assert satellites.selected_groups(tmp_path) == ("visual", "stations")
    # A file without the "groups" key gives the default groups.
    (tmp_path / satellites.SELECTION_FILE_NAME).write_text(
        json.dumps({"disabled_user": [90001]})
    )
    selection = satellites.load_selection(tmp_path)
    assert selection.groups == frozenset(satellites.DEFAULT_GROUPS)
    assert not selection.enabled("user", 90001)


@pytest.mark.unit
def test_selected_groups_are_stored_and_unknown_names_are_ignored(tmp_path):
    satellites.set_group_enabled("amateur", True, tmp_path)
    satellites.set_group_enabled("visual", False, tmp_path)
    data = json.loads((tmp_path / satellites.SELECTION_FILE_NAME).read_text())
    assert data["groups"] == ["amateur", "stations"]
    assert "disabled_groups" not in data
    assert satellites.selected_groups(tmp_path) == ("stations", "amateur")

    data["groups"] = ["amateur", "no-such-group", 7]
    (tmp_path / satellites.SELECTION_FILE_NAME).write_text(json.dumps(data))
    assert satellites.selected_groups(tmp_path) == ("amateur",)
    satellites.set_group_enabled("amateur", False, tmp_path)
    assert satellites.selected_groups(tmp_path) == ()
    with pytest.raises(ValueError):
        satellites.set_group_enabled("no-such-group", True, tmp_path)


@pytest.mark.unit
def test_unselected_group_is_not_downloaded_and_not_loaded(tmp_path, monkeypatch):
    (tmp_path / "visual.tle").write_text((DATA / "visual.tle").read_text())
    make_old(tmp_path / "visual.tle", satellites.DOWNLOAD_INTERVAL_HOURS + 1)
    visual_ids = {
        e.norad_id for e in satellites.read_tle_file(tmp_path / "visual.tle", "x")
    }
    satellites.set_group_enabled("visual", False, tmp_path)
    satellites.set_group_enabled("stations", False, tmp_path)
    satellites.set_group_enabled("amateur", True, tmp_path)
    downloads = FakeDownloads()
    monkeypatch.setattr(satellites, "download_group", downloads)

    assert satellites.refresh_groups(system_now(), False, tmp_path).downloaded == (
        "amateur",
    )
    later = system_now() + datetime.timedelta(
        seconds=satellites.MIN_FORCED_DOWNLOAD_SECONDS + 1
    )
    assert satellites.refresh_groups(later, True, tmp_path).downloaded == ("amateur",)
    assert downloads.groups == ["amateur", "amateur"]

    # The file of the unselected group stays, but it is not read.
    assert (tmp_path / "visual.tle").exists()
    loaded = {e.norad_id for e in satellites.load_all_elements(NOW, tmp_path)}
    assert loaded == {ISS_NORAD}
    every = satellites.load_all_elements(NOW, tmp_path, include_disabled=True)
    assert visual_ids <= {e.norad_id for e in every}


@pytest.mark.unit
def test_download_atomic_is_not_called_for_an_unselected_group(tmp_path, monkeypatch):
    urls = []

    def download_atomic(url, path, progress_callback=None, validator=None):
        urls.append(url)
        return satellites.DownloadResult(False, None, None)

    monkeypatch.setattr(satellites, "download_atomic", download_atomic)
    satellites.set_group_enabled("visual", False, tmp_path)
    result = satellites.refresh_groups(system_now(), True, tmp_path)
    assert result.failed == ("stations",)
    assert urls == [satellites.CELESTRAK_GROUP_URL.format(group="stations")]

    satellites.set_group_enabled("stations", False, tmp_path)
    result = satellites.refresh_groups(system_now(), True, tmp_path)
    assert result.status == "no_groups" and result.ok
    assert web_satellites.refresh_message(result)[1] == "No group is selected."
    assert len(urls) == 1


@pytest.mark.unit
def test_forced_download_wait_applies_to_each_group(tmp_path, monkeypatch):
    downloads = FakeDownloads()
    monkeypatch.setattr(satellites, "download_group", downloads)
    satellites.set_group_enabled("amateur", True, tmp_path)
    seed_groups(tmp_path)
    make_old(tmp_path / "stations.tle", OLDER_THAN_FORCED_WAIT_HOURS)

    result = satellites.refresh_groups(system_now(), True, tmp_path)
    assert result.status == "downloaded"
    assert result.downloaded == ("stations", "amateur")
    assert [group for group, _seconds in result.refused] == ["visual"]
    message, error = web_satellites.refresh_message(result)
    assert message == "Downloaded: Space stations, Amateur radio."
    assert error == "Brightest: the last download is too recent. Wait 2 h 00 min."

    result = satellites.refresh_groups(system_now(), True, tmp_path, groups=["visual"])
    assert result.status == "too_soon" and result.downloaded == ()
    assert "Brightest" in web_satellites.refresh_message(result)[1]
    assert downloads.groups == ["stations", "amateur"]


@pytest.mark.unit
def test_group_status_shows_the_count_and_the_age(tmp_path, monkeypatch):
    rows = {row["group"]: row for row in web_satellites.group_status(NOW, tmp_path)}
    assert rows["visual"]["age_hours"] is None and rows["visual"]["count"] == 0
    assert rows["starlink"]["large"] and not rows["visual"]["large"]
    assert rows["stations"]["label"] == "Space stations"

    monkeypatch.setattr(satellites, "download_group", FakeDownloads())
    satellites.refresh_groups(system_now(), True, tmp_path, groups=["stations"])
    rows = {
        row["group"]: row for row in web_satellites.group_status(system_now(), tmp_path)
    }
    assert rows["stations"]["count"] == 1
    assert 0 <= rows["stations"]["age_hours"] < 0.1
    assert rows["visual"]["age_hours"] is None


@pytest.mark.unit
def test_device_refresh_downloads_the_selected_groups_only(catalog, monkeypatch):
    directory = catalog.data_directory
    downloads = FakeDownloads()
    monkeypatch.setattr(satellites, "download_group", downloads)
    satellites.set_group_enabled("stations", False, directory)
    satellites.set_group_enabled("amateur", True, directory)
    make_old(directory / "visual.tle", OLDER_THAN_FORCED_WAIT_HOURS)
    make_old(directory / "stations.tle", OLDER_THAN_FORCED_WAIT_HOURS)

    finished = threading.Event()
    refresh_sources = catalog._refresh_sources

    def refresh_and_report(force=False, wait=False):
        try:
            return refresh_sources(force, wait=wait)
        finally:
            finished.set()

    catalog._refresh_sources = refresh_and_report
    assert catalog.refresh() is None
    assert finished.wait(10)
    assert sorted(downloads.groups) == ["amateur", "visual"]
    paths = {path.name for path in catalog._element_files()}
    assert "amateur.tle" in paths and "stations.tle" not in paths


# ---------------------------------------------------------------------------
# Catalog updates
# ---------------------------------------------------------------------------


class CountingSharedState(SatSharedState):
    def __init__(self, dt):
        super().__init__(dt)
        self.calls = {"altaz_ready": 0, "datetime": 0, "location": 0}

    def altaz_ready(self):
        self.calls["altaz_ready"] += 1
        return True

    def datetime(self):
        self.calls["datetime"] += 1
        return self.dt

    def location(self):
        self.calls["location"] += 1
        return self._location


@pytest.mark.unit
def test_one_update_reads_the_shared_state_once(tmp_path):
    (tmp_path / "visual.tle").write_text((DATA / "visual.tle").read_text())
    shared_state = CountingSharedState(NOW)
    cat = make_catalog(tmp_path, shared_state)
    assert len(cat.get_objects()) > 10
    assert shared_state.calls == {"altaz_ready": 1, "datetime": 1, "location": 1}

    shared_state.dt = NOW + datetime.timedelta(seconds=5)
    cat.do_timed_task()
    assert shared_state.calls == {"altaz_ready": 2, "datetime": 2, "location": 2}

    # The first use updates the positions once.
    cat.touch()
    assert shared_state.calls == {"altaz_ready": 3, "datetime": 3, "location": 3}
    obj = cat.get_objects()[0]
    for second in range(10):
        moment = shared_state.dt + datetime.timedelta(seconds=second)
        assert satellite_catalog.live_radec(obj, moment) is not None
    assert shared_state.calls == {"altaz_ready": 3, "datetime": 3, "location": 3}


@pytest.mark.unit
def test_position_update_does_not_make_the_lists_build_again(catalog):
    invalidations = []
    invalidate = catalog.invalidate_filter_cache
    catalog.invalidate_filter_cache = lambda: (
        invalidations.append(catalog.shared_state.dt),
        invalidate(),
    )
    iss = catalog.get_object_by_sequence(ISS_NORAD)
    position = (iss.ra, iss.dec)
    # The same time again: no satellite crosses the horizon.
    catalog.do_timed_task()
    assert invalidations == []

    # Updates five seconds apart. The positions change on each update. The
    # lists build again only when the set of satellites above the horizon
    # changes.
    up_sets = [catalog._list_state[1]]
    for step in range(1, 55):
        catalog.shared_state.dt = NOW + datetime.timedelta(seconds=5 * step)
        catalog.do_timed_task()
        up_sets.append(catalog._list_state[1])
    assert (iss.ra, iss.dec) != position
    changes = sum(1 for a, b in zip(up_sets, up_sets[1:]) if a != b)
    assert len(invalidations) == changes
    assert changes < 54

    # A change of the object set makes the lists build again.
    before = len(invalidations)
    web_satellites.set_enabled("group", "visual", False, catalog.data_directory)
    catalog.do_timed_task()
    assert len(invalidations) == before + 1


@pytest.mark.unit
def test_new_pass_data_makes_the_lists_build_again(catalog):
    catalog.do_timed_task()
    marker = catalog.last_filtered = 123.0
    catalog.do_timed_task()
    assert catalog.last_filtered == marker
    catalog._update_passes(
        NOW + datetime.timedelta(seconds=1), catalog.shared_state.location()
    )
    catalog.do_timed_task()
    assert catalog.last_filtered == 0


@pytest.mark.unit
def test_pass_request_during_a_run_causes_one_more_run(catalog):
    location = catalog.shared_state.location()
    spawned = []
    runs = []
    catalog._spawn_pass_worker = lambda: spawned.append(True)
    first = NOW + datetime.timedelta(minutes=1)
    second = NOW + datetime.timedelta(minutes=2)
    third = NOW + datetime.timedelta(minutes=3)

    def update_passes(dt, place):
        runs.append((dt, sorted(catalog._tracked)))
        if dt == first:
            # Two requests arrive while this run is busy. The newest one wins.
            del catalog._tracked[ISS_NORAD]
            catalog._start_pass_update(second, location)
            catalog._start_pass_update(third, location)

    catalog._update_passes = update_passes
    catalog._start_pass_update(first, location)
    assert spawned == [True]
    catalog._run_pass_updates()
    assert spawned == [True]
    assert [dt for dt, _ids in runs] == [first, third]
    assert ISS_NORAD in runs[0][1] and ISS_NORAD not in runs[1][1]
    assert not catalog._pass_running

    catalog._start_pass_update(first, location)
    assert spawned == [True, True]


@pytest.mark.unit
def test_pass_worker_stays_usable_after_an_error(catalog):
    location = catalog.shared_state.location()

    def fail(dt, place):
        raise RuntimeError("no passes")

    catalog._update_passes = fail
    catalog._start_pass_update(NOW, location)
    assert not catalog._pass_running


@pytest.mark.unit
def test_slow_pass_run_does_not_cause_a_request_on_each_update(catalog):
    requests = []
    catalog._spawn_pass_worker = lambda: requests.append(catalog.shared_state.dt)
    catalog.shared_state.dt = NOW + datetime.timedelta(
        seconds=satellites.PASS_GOOD_SECONDS + 1
    )
    catalog.do_timed_task()
    assert len(requests) == 1
    # The run is not complete. The next updates do not ask again.
    for second in (5, 10, 15):
        catalog.shared_state.dt += datetime.timedelta(seconds=second)
        catalog.do_timed_task()
    assert len(requests) == 1
    assert catalog._pass_request is not None


# ---------------------------------------------------------------------------
# In the sky now
# ---------------------------------------------------------------------------


def time_with_iss_up() -> datetime.datetime:
    sat = satellites.TrackedSatellite.from_elements(iss_elements())
    passes = satellites.find_passes(sat, BRUSSELS, NOW, hours=24)
    return passes[0].culmination


@pytest.mark.unit
def test_description_starts_with_altitude_and_azimuth_when_up(catalog):
    catalog.shared_state.dt = time_with_iss_up()
    catalog.do_timed_task()
    iss = catalog.get_object_by_sequence(ISS_NORAD)
    sat = catalog.tracked(ISS_NORAD)
    now = satellites.look(sat, BRUSSELS, catalog.shared_state.dt)
    assert now.alt >= 10
    first_line = iss.description.splitlines()[0]
    assert first_line == (
        f"Alt {now.alt:.0f}° Az {now.az:.0f}° {satellites.compass(now.az)}"
    )
    down = [
        obj
        for obj in catalog.get_objects()
        if obj.description.startswith("Below horizon")
    ]
    assert down


@pytest.mark.unit
def test_next_pass_sort_puts_satellites_above_the_horizon_first(catalog):
    catalog.shared_state.dt = time_with_iss_up()
    catalog.do_timed_task()
    objects = catalog.get_objects()
    up = [obj for obj in objects if obj.description.startswith("Alt ")]
    down = [obj for obj in objects if not obj.description.startswith("Alt ")]
    assert up and down
    assert all(obj.next_pass_ts < 0 for obj in up)
    assert all(obj.next_pass_ts is None or obj.next_pass_ts > 0 for obj in down)
    # The object list sorts by this key and puts None last.
    key = lambda obj: np.inf if obj.next_pass_ts is None else obj.next_pass_ts  # noqa: E731
    ordered = sorted(objects, key=key)
    assert set(map(id, ordered[: len(up)])) == set(map(id, up))
    altitudes = [-obj.next_pass_ts for obj in ordered[: len(up)]]
    assert altitudes == sorted(altitudes, reverse=True)


@pytest.mark.unit
def test_sky_now_lists_the_satellites_above_the_horizon(catalog):
    moment = time_with_iss_up()
    location = catalog.shared_state.location()
    directory = catalog.data_directory
    rows = web_satellites.sky_now(
        moment, location, satellites.load_tracked(moment, directory)
    )
    assert rows
    altitudes = [row["alt"] for row in rows]
    assert altitudes == sorted(altitudes, reverse=True)
    assert all(alt > 0 for alt in altitudes)
    iss = next(row for row in rows if row["norad_id"] == ISS_NORAD)
    sat = satellites.TrackedSatellite.from_elements(iss_elements())
    now = satellites.look(sat, BRUSSELS, moment)
    assert iss["alt"] == pytest.approx(now.alt, abs=0.01)
    assert iss["az"] == pytest.approx(now.az, abs=0.05)
    assert iss["dir"] == satellites.compass(now.az)
    assert iss["sunlit"] == now.sunlit
    assert (iss["mag"] is None) == (now.mag is None)
    # The ISS is at the top of a pass, so it sets in a few minutes.
    assert 60 < iss["sets_in_seconds"] < 600
    assert "min" in iss["sets_in"]

    everything = satellites.load_all_elements(moment, directory)
    assert len(rows) < len(everything)

    web_satellites.set_enabled("group", "visual", False, directory)
    web_satellites.set_enabled("group", "stations", False, directory)
    tracked = satellites.load_tracked(moment, directory)
    assert web_satellites.sky_now(moment, location, tracked) == []
    assert web_satellites.sky_now(moment, None, tracked) is None


def shifted_iss(minutes: float) -> satellites.SatElements:
    """The ISS set with another mean anomaly and the same epoch."""
    element = iss_elements()
    body = element.line2[:43] + f"{float(element.line2[43:51]) + minutes:8.4f}"
    body += element.line2[51:68]
    return satellites.SatElements(
        element.name,
        element.norad_id,
        element.line1,
        body + str(compute_checksum(body)),
    )


@pytest.mark.unit
def test_corrected_name_has_the_mark_and_the_time():
    when = datetime.datetime(2026, 11, 13, 21, 4, 30, tzinfo=datetime.timezone.utc)
    assert satellites.corrected_name("ISS (ZARYA)", when) == (
        "ISS (ZARYA) corr 2026-11-13 21:04"
    )
    again = satellites.corrected_name("ISS (ZARYA) corr 2026-11-12 20:00", when)
    assert again == "ISS (ZARYA) corr 2026-11-13 21:04"


@pytest.mark.unit
def test_a_corrected_set_replaces_its_base_until_a_newer_download(tmp_path):
    (tmp_path / "stations.tle").write_text(iss_elements().to_tle())
    when = NOW
    satellites.save_corrected_element(shifted_iss(0.5), when, tmp_path)
    satellites.save_corrected_element(shifted_iss(1.0), when, tmp_path)
    stored = satellites.load_corrected_elements(tmp_path)
    assert len(stored) == 1 and stored[0].source == "corrected"
    assert stored[0].line2 == shifted_iss(1.0).line2
    merged = {e.norad_id: e for e in satellites.load_all_elements(NOW, tmp_path)}
    assert merged[ISS_NORAD].source == "corrected"
    assert merged[ISS_NORAD].name.startswith("ISS")
    assert satellites.CORRECTED_MARK in merged[ISS_NORAD].name

    # A newer download replaces the correction.
    element = iss_elements()
    line1 = element.line1[:18] + "26330.50000000" + element.line1[32:68]
    line1 += str(compute_checksum(line1))
    newer = satellites.SatElements(element.name, ISS_NORAD, line1, element.line2)
    (tmp_path / "stations.tle").write_text(newer.to_tle())
    later = newer.epoch + datetime.timedelta(days=1)
    merged = {e.norad_id: e for e in satellites.load_all_elements(later, tmp_path)}
    assert merged[ISS_NORAD].source == "celestrak"


@pytest.mark.unit
def test_corrected_sets_can_be_disabled_and_deleted(tmp_path):
    (tmp_path / "stations.tle").write_text(iss_elements().to_tle())
    satellites.save_corrected_element(shifted_iss(0.5), NOW, tmp_path)
    satellites.set_enabled("user", 90001, False, tmp_path)
    web_satellites.set_enabled("corrected", str(ISS_NORAD), False, tmp_path)
    selection = satellites.load_selection(tmp_path)
    assert not selection.enabled("corrected", ISS_NORAD)
    assert not selection.enabled("user", 90001)
    merged = {e.norad_id: e for e in satellites.load_all_elements(NOW, tmp_path)}
    assert merged[ISS_NORAD].source == "celestrak"
    rows = web_rows("corrected", tmp_path)
    assert [(r["enabled"], r["in_use"]) for r in rows] == [(False, False)]

    web_satellites.set_enabled("corrected", str(ISS_NORAD), True, tmp_path)
    rows = web_rows("corrected", tmp_path)
    assert [(r["enabled"], r["in_use"]) for r in rows] == [(True, True)]

    web_satellites.set_enabled("corrected", str(ISS_NORAD), False, tmp_path)
    assert satellites.delete_element("corrected", ISS_NORAD, tmp_path)
    assert not satellites.delete_element("corrected", ISS_NORAD, tmp_path)
    selection = satellites.load_selection(tmp_path)
    assert selection.enabled("corrected", ISS_NORAD)
    assert not selection.enabled("user", 90001)


# ---------------------------------------------------------------------------
# Work only while in use
# ---------------------------------------------------------------------------


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def idle_catalog(tmp_path):
    """A catalog that nobody used yet, with a clock that the test moves."""
    seed_groups(tmp_path)
    clock = FakeClock()
    cat = make_catalog(tmp_path, build=False, clock=clock)
    cat.updates = []
    cat.pass_runs = []
    task = cat.do_timed_task
    cat.do_timed_task = lambda: (cat.updates.append(clock()), task())
    run_passes = cat._run_pass_updates
    cat._spawn_pass_worker = lambda: (cat.pass_runs.append(clock()), run_passes())
    return cat, clock


@pytest.mark.unit
def test_catalog_does_no_work_before_the_first_use(idle_catalog):
    cat, clock = idle_catalog
    for _step in range(5):
        clock.now += cat.POSITION_UPDATE_SECONDS
        assert cat._update_step() is None
    assert cat.updates == [] and cat.pass_runs == []
    assert not cat.initialized and not cat.in_use()


@pytest.mark.unit
def test_name_search_finds_a_satellite_in_an_unused_catalog(idle_catalog):
    cat, _clock = idle_catalog
    catalogs = Catalogs([cat])
    found = catalogs.search_by_text("iss")
    assert [obj.names for obj in found] == [["ISS (ZARYA)"]]
    assert found[0].sequence == ISS_NORAD
    assert cat.initialized and cat.in_use()
    assert len(cat.updates) == 1
    # The keypad search finds it too, and builds nothing again.
    found = catalogs.search_by_t9(name_to_t9_digits("ISS"))
    assert [obj.sequence for obj in found] == [ISS_NORAD]
    assert len(cat.updates) == 1


@pytest.mark.unit
def test_name_search_without_a_location_finds_no_satellite(idle_catalog):
    cat, _clock = idle_catalog
    cat.shared_state.altaz_ready = lambda: False
    assert len(Catalogs([cat]).search_by_text("iss")) == 0
    assert not cat.initialized


@pytest.mark.unit
def test_first_use_builds_the_catalog_in_the_update_thread(idle_catalog):
    cat, clock = idle_catalog
    cat.touch()
    # Nothing to update yet: the update thread builds the objects.
    assert cat.updates == []
    assert cat._update_wake.is_set() and cat._download_wake.is_set()
    assert cat._update_step() == cat.POSITION_UPDATE_SECONDS
    assert cat.initialized and len(cat.updates) == 1
    assert cat.pass_runs == [clock.now]


@pytest.mark.unit
def test_catalog_stops_after_the_idle_time_and_restarts_on_use(idle_catalog):
    cat, clock = idle_catalog
    cat.touch()
    cat._update_step()
    iss = cat.get_object_by_sequence(ISS_NORAD)
    # The update thread steps on the update interval while the catalog is in use.
    clock.now += 1
    assert cat._update_step() == pytest.approx(cat.POSITION_UPDATE_SECONDS - 1)
    assert len(cat.updates) == 1
    clock.now += cat.POSITION_UPDATE_SECONDS
    assert cat._update_step() == cat.POSITION_UPDATE_SECONDS
    assert len(cat.updates) == 2

    # No use for the idle time: the thread stops and does no more work.
    clock.now += cat.IDLE_SECONDS + 1
    assert cat._update_step() is None
    assert not cat._active and not cat.in_use()
    updates, pass_runs = len(cat.updates), len(cat.pass_runs)
    old = (iss.ra, iss.dec)
    for _step in range(5):
        clock.now += satellites.PASS_GOOD_SECONDS
        cat.shared_state.dt += datetime.timedelta(seconds=satellites.PASS_GOOD_SECONDS)
        assert cat._update_step() is None
    assert len(cat.updates) == updates and len(cat.pass_runs) == pass_runs
    # The object stays, with its old position.
    assert cat.get_object_by_sequence(ISS_NORAD) is iss
    assert (iss.ra, iss.dec) == old

    # The next use updates the position at once and predicts the passes again.
    cat.touch()
    assert len(cat.updates) == updates + 1
    assert len(cat.pass_runs) == pass_runs + 1
    topos = wgs84.latlon(50.85, 4.35, 50.0)
    now = satellites.look(cat.tracked(ISS_NORAD), topos, cat.shared_state.dt)
    assert (iss.ra, iss.dec) == pytest.approx((now.ra, now.dec))
    assert cat._update_wake.is_set()
    # The update thread continues on the interval, without a second update now.
    assert cat._update_step() == pytest.approx(cat.POSITION_UPDATE_SECONDS)
    assert len(cat.updates) == updates + 1


@pytest.mark.unit
def test_short_idle_time_keeps_the_passes(idle_catalog):
    cat, clock = idle_catalog
    cat.touch()
    cat._update_step()
    clock.now += cat.IDLE_SECONDS + 1
    cat.shared_state.dt += datetime.timedelta(seconds=cat.IDLE_SECONDS + 1)
    assert cat._update_step() is None
    cat.touch()
    # The passes are less than PASS_UPDATE_SECONDS old.
    assert len(cat.pass_runs) == 1


@pytest.mark.unit
def test_each_access_counts_as_a_use(idle_catalog):
    cat, clock = idle_catalog
    satellite_catalog.active_catalog()
    assert cat.in_use()
    cat._update_step()
    for access in (
        lambda: satellite_catalog.active_catalog(),
        lambda: cat.tracked(ISS_NORAD),
        lambda: satellite_catalog.live_radec(
            cat.get_object_by_sequence(ISS_NORAD), NOW
        ),
        cat.touch,
    ):
        clock.now += cat.IDLE_SECONDS + 1
        assert not cat.in_use()
        access()
        assert cat.in_use()
        clock.now += cat.IDLE_SECONDS - 1
        assert cat.in_use()


@pytest.mark.unit
def test_tracked_builds_a_catalog_that_has_no_objects(idle_catalog):
    cat, _clock = idle_catalog
    sat = cat.tracked(ISS_NORAD)
    assert sat is not None and sat.norad_id == ISS_NORAD
    assert cat.initialized


@pytest.mark.unit
def test_object_list_touches_the_catalogs_it_shows(idle_catalog):
    cat, _clock = idle_catalog
    plain = Catalog("XX", "Plain")
    screen = SimpleNamespace(_source_catalogs=lambda: [plain, cat])
    UIObjectList._touch_sources(screen)
    assert cat.in_use()


@pytest.mark.unit
def test_downloads_run_only_while_in_use(idle_catalog):
    cat, clock = idle_catalog
    calls = []
    current = satellites.GroupRefresh("current")
    cat._refresh_sources = lambda force=False, groups=None: (
        calls.append(clock()),
        current,
    )[1]
    assert cat._download_step() is None
    assert calls == []

    cat.touch()
    assert cat._download_step() == cat.DOWNLOAD_RETRY_SECONDS
    assert len(calls) == 1
    # The file ages are checked once each DOWNLOAD_RETRY_SECONDS.
    clock.now += 60
    assert cat._download_step() == cat.DOWNLOAD_RETRY_SECONDS - 60
    assert len(calls) == 1

    clock.now += cat.IDLE_SECONDS + cat.DOWNLOAD_RETRY_SECONDS
    assert cat._download_step() is None
    assert len(calls) == 1
    cat.touch()
    cat._download_step()
    assert len(calls) == 2


@pytest.mark.unit
def test_boot_downloads_only_the_selected_groups_without_a_file(
    idle_catalog, monkeypatch
):
    cat, _clock = idle_catalog
    calls = []

    def refresh_groups(now, force=False, directory=None, groups=None, **kwargs):
        calls.append((force, groups))
        return satellites.GroupRefresh("current")

    monkeypatch.setattr(satellites, "refresh_groups", refresh_groups)
    cat._download_missing()
    assert calls == []
    satellites.group_file("stations", cat.data_directory).unlink()
    cat._download_missing()
    assert calls == [(False, ("stations",))]


# ---------------------------------------------------------------------------
# The pass table of the web server
# ---------------------------------------------------------------------------


class CountingCompute:
    """Counts the computations of a pass table."""

    def __init__(self):
        self.calls = []

    def __call__(self, now, location, directory):
        self.calls.append((now, location.lat, location.lon))
        return web_satellites.compute_pass_table(now, location, directory)


def pass_location(lat=50.85, lon=4.35):
    return Location(lat=lat, lon=lon, altitude=50.0, lock=True, timezone="UTC")


@pytest.fixture
def web_table(tmp_path):
    seed_groups(tmp_path)
    compute = CountingCompute()
    table = web_satellites.PassTable(
        tmp_path, start_thread=lambda run: run(), compute=compute
    )
    return table, compute, tmp_path


@pytest.mark.unit
def test_web_pass_table_is_kept_for_the_good_time(web_table):
    table, compute, _directory = web_table
    state, first = table.get(NOW, pass_location())
    assert state == "ready" and first is not None
    later = NOW + datetime.timedelta(seconds=satellites.PASS_GOOD_SECONDS - 1)
    assert table.get(later, pass_location()) == ("ready", first)
    assert len(compute.calls) == 1
    too_late = NOW + datetime.timedelta(seconds=satellites.PASS_GOOD_SECONDS + 1)
    state, again = table.get(too_late, pass_location())
    assert state == "ready" and again is not first
    assert len(compute.calls) == 2


@pytest.mark.unit
def test_web_pass_table_follows_a_file_change(web_table):
    table, compute, directory = web_table
    table.get(NOW, pass_location())
    web_satellites.add_elements(renumbered_tle(90001), directory=directory)
    state, result = table.get(NOW, pass_location())
    assert state == "ready" and len(compute.calls) == 2
    assert 90001 in {row.norad_id for row in result.rows}
    satellites.save_user_mag(90001, 2.0, directory)
    table.get(NOW, pass_location())
    assert len(compute.calls) == 3


@pytest.mark.unit
def test_web_pass_table_follows_the_selection_change(web_table):
    table, compute, directory = web_table
    table.get(NOW, pass_location())
    satellites.set_group_enabled("visual", False, directory)
    state, result = table.get(NOW, pass_location())
    assert state == "ready" and len(compute.calls) == 2
    assert {row.norad_id for row in result.rows} == {ISS_NORAD}


@pytest.mark.unit
def test_web_pass_table_follows_a_location_move(web_table):
    table, compute, _directory = web_table
    table.get(NOW, pass_location())
    table.get(NOW, pass_location(lat=50.85 + 0.4, lon=4.35 - 0.4))
    assert len(compute.calls) == 1
    table.get(NOW, pass_location(lat=50.85 + 0.6))
    assert len(compute.calls) == 2
    table.get(NOW, pass_location(lat=50.85 + 0.6, lon=4.35 + 0.6))
    assert len(compute.calls) == 3


@pytest.mark.unit
def test_web_pass_table_runs_one_computation_at_a_time(web_table):
    _table, compute, directory = web_table
    started = []
    table = web_satellites.PassTable(
        directory, start_thread=started.append, compute=compute
    )
    assert table.get(NOW, pass_location()) == ("calculating", None)
    assert table.get(NOW, pass_location(lat=10.0)) == ("calculating", None)
    assert len(started) == 1 and compute.calls == []
    started[0]()
    assert len(compute.calls) == 1
    state, result = table.get(NOW, pass_location())
    assert state == "ready" and result is not None


@pytest.mark.unit
def test_web_pass_table_runs_in_a_thread(web_table):
    _table, compute, directory = web_table
    gate = threading.Event()

    def slow(now, location, place):
        gate.wait(10)
        return compute(now, location, place)

    table = web_satellites.PassTable(directory, compute=slow)
    assert table.get(NOW, pass_location())[0] == "calculating"
    assert table.get(NOW, pass_location())[0] == "calculating"
    gate.set()
    for _attempt in range(200):
        state, _result = table.get(NOW, pass_location())
        if state == "ready":
            break
        threading.Event().wait(0.05)
    assert state == "ready" and len(compute.calls) == 1


@pytest.mark.unit
def test_web_pass_table_reports_a_failure_once(web_table):
    _table, _compute, directory = web_table
    calls = []

    def fail(now, location, place):
        calls.append(now)
        raise RuntimeError("no passes")

    table = web_satellites.PassTable(
        directory, start_thread=lambda run: run(), compute=fail
    )
    assert table.get(NOW, pass_location()) == ("error", None)
    assert table.get(NOW, pass_location()) == ("error", None)
    assert len(calls) == 1
    later = NOW + datetime.timedelta(seconds=satellites.PASS_GOOD_SECONDS + 1)
    table.get(later, pass_location())
    assert len(calls) == 2


@pytest.mark.unit
def test_web_pass_table_keeps_the_rows_that_a_page_can_show(monkeypatch):
    def row(minutes, visible=False, norad=1):
        rise = NOW + datetime.timedelta(minutes=minutes)
        item = satellites.SatPass(
            rise,
            rise + datetime.timedelta(minutes=2),
            rise + datetime.timedelta(minutes=4),
            0.0,
            45.0,
            90.0,
            180.0,
            visible_start=rise if visible else None,
            visible_end=rise + datetime.timedelta(minutes=4) if visible else None,
            min_mag=3.0 if visible else None,
        )
        return web_satellites.PassRow(norad, "SAT", item)

    monkeypatch.setattr(web_satellites, "PASS_TABLE_ROWS", 3)
    rows = [row(minutes) for minutes in range(0, 120, 5)]
    rows.append(row(600, visible=True))
    kept = web_satellites._rows_to_keep(list(reversed(rows)), NOW)
    rises = [r.item.rise for r in kept]
    assert rises == sorted(rises)
    # The table is good for 30 min. Passes that end after that start at
    # 30 min, so the three after that rise at 30, 35 and 40 min.
    assert [round((r.item.rise - NOW).total_seconds() / 60) for r in kept] == [
        0,
        5,
        10,
        15,
        20,
        25,
        30,
        35,
        40,
        600,
    ]
    # At each time of the good time, the first rows are the same as with all rows.
    for minutes in range(0, 31):
        moment = NOW + datetime.timedelta(minutes=minutes)
        full = [
            r for r in sorted(rows, key=lambda r: r.item.rise) if r.item.set >= moment
        ][:3]
        part = [r for r in kept if r.item.set >= moment][:3]
        assert part == full


@pytest.mark.unit
def test_geostationary_elements_are_found():
    geo = satellites.parse_elements(GEO_TLE)[0][0]
    assert geo.geostationary
    assert geo.revs_per_day == pytest.approx(1.0027, abs=1e-4)
    assert geo.inclination == pytest.approx(0.8523)
    assert not iss_elements().geostationary


@pytest.mark.unit
def test_an_inclined_geosynchronous_satellite_is_not_geostationary():
    """An orbit of one day at 55 degrees to the equator (BeiDou IGSO): the
    satellite moves 55 degrees north and south each day, so it has passes."""
    geo = satellites.parse_elements(GEO_TLE)[0][0]
    line2 = geo.line2[:8] + " 55.0000" + geo.line2[16:]
    inclined = dataclasses.replace(geo, line2=line2, parsed=None)
    assert inclined.inclination == 55.0
    assert not inclined.geostationary


@pytest.mark.unit
def test_a_geostationary_satellite_has_no_passes_and_a_fixed_text(catalog, tmp_path):
    satellites.save_user_elements(satellites.parse_elements(GEO_TLE)[0], tmp_path)
    catalog.do_timed_task()
    geo = next(obj for obj in catalog._get_objects() if obj.sequence == 29055)
    assert "Geostationary\nFixed in the sky" in geo.description
    assert catalog._passes.get(29055, []) == []

    location = SatSharedState(NOW).location()
    table = web_satellites.compute_pass_table(NOW, location, tmp_path)
    assert all(row.norad_id != 29055 for row in table.rows)
    detail = web_satellites.satellite_detail(29055, NOW, location, directory=tmp_path)
    assert detail["geostationary"] and detail["passes"] == []
    assert detail["now"]["alt"] > 0


# The description font and the width of each screen, as in displays.py.
DESCRIPTION_SCREENS = ((10, 128), (12, 176), (16, 320))


def _description_cases(catalog):
    """Descriptions of the longest kind for each state of a satellite."""
    iss = satellites.TrackedSatellite.from_elements(iss_elements())
    web = satellites.TrackedSatellite.from_elements(
        dataclasses.replace(iss_elements(), source="user")
    )
    geo = satellites.TrackedSatellite.from_elements(
        satellites.parse_elements(GEO_TLE)[0][0]
    )

    def look(alt, mag, sun_alt=-20.0):
        return satellites.SatLook(
            NOW, 10.0, 20.0, alt, 359.0, 38888.0, mag is not None, sun_alt, mag
        )

    a_pass = satellites.SatPass(
        rise=NOW,
        culmination=NOW,
        set=NOW,
        rise_az=247.0,
        max_alt=89.0,
        max_alt_az=0.0,
        set_az=67.0,
        visible_start=NOW,
        min_mag=-3.9,
    )
    cases = [
        catalog._describe(iss, look(89.0, -3.9), a_pass),
        catalog._describe(web, look(89.0, -3.9, sun_alt=5.0), a_pass),
        catalog._describe(iss, look(45.0, None), None),
        catalog._describe(iss, look(-10.0, None), a_pass),
        catalog._describe(geo, look(30.0, 11.5), None),
        catalog._describe(geo, look(-30.0, None), None),
    ]
    catalog._pass_time = None
    cases.append(catalog._describe(iss, look(-10.0, None), None))
    catalog._pass_time = NOW
    cases.append(catalog._describe(iss, look(-10.0, None), None))
    return cases


@pytest.mark.unit
@pytest.mark.parametrize("size, width", DESCRIPTION_SCREENS)
def test_every_description_line_fits_the_screen(catalog, size, width):
    """The details screen draws each line from x 0 and the scroll bar on the
    last pixel column, so a line must fit in width - 1 pixels."""
    font = Font(
        str(pifinder_dir / "fonts" / "RobotoMonoNerdFontMono-Bold.ttf"), size, width
    )
    for description in _description_cases(catalog):
        for line in description.split("\n"):
            assert len(line) <= font.line_length, line
            assert font.font.getlength(line) <= width - 1, line
