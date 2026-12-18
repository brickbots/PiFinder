"""
Observing lists kept in memory: read_list parses a file once while the file
stays the same, and reads the names of each ArrayCatalog once. Resolution
runs at every read, so the result follows changed files and changed catalogs,
and it is the same as a read with nothing kept.
"""

import os
import re
import sqlite3

import numpy as np
import pytest

from PiFinder import catalog_arrays, obslist
from PiFinder.catalogs import ArrayCatalog, Catalog, Catalogs
from PiFinder.composite_object import CompositeObject
from PiFinder.obslist_formats import ObsList, ObsListEntry, write_file
from PiFinder.ui.ui_utils import normalize

pytestmark = pytest.mark.unit

FORMAT_EXTENSIONS = {
    "skylist": ".skylist",
    "csv": ".csv",
    "text": ".txt",
    "stellarium": ".sol",
    "autostar": ".mtf",
    "argo": ".txt",
    "nextour": ".hct",
    "eqmod": ".lst",
    "pifinder": ".pifinder",
}


def _write_db(path):
    """Catalogs M, X and Y. "Shared Name" is in X and in Y, and "M 2-9"
    (in X) and "M 29" (in M) have the same name text."""
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE objects (id INTEGER PRIMARY KEY, obj_type TEXT, ra NUMERIC,
            dec NUMERIC, const TEXT, size TEXT, mag TEXT, surface_brightness NUMERIC);
        CREATE TABLE names (id INTEGER PRIMARY KEY, object_id INTEGER,
            common_name TEXT, origin TEXT);
        CREATE TABLE catalogs (catalog_code TEXT PRIMARY KEY, max_sequence INT,
            desc TEXT);
        CREATE TABLE catalog_objects (id INTEGER PRIMARY KEY, object_id INTEGER,
            catalog_code TEXT, sequence INTEGER, description TEXT);
        INSERT INTO objects VALUES
            (1, 'Gx', 10.7, 41.3, 'And', '', '{"mags": [3.4]}', NULL),
            (2, 'PN', 255.8, -37.0, 'Sco', '', '{"mags": [14.0]}', NULL),
            (3, 'OC', 306.0, 38.5, 'Cyg', '', '{"mags": [6.6]}', NULL),
            (4, 'Gx', 20.7, -0.9, 'Cet', '', '{"mags": [13.0]}', NULL),
            (5, 'D*', 30.0, 10.0, 'Ari', '', '{"mags": [8.0]}', NULL),
            (6, 'OC', 40.0, 20.0, 'Ari', '', '{"mags": [9.0]}', NULL);
        INSERT INTO names (object_id, common_name) VALUES
            (1, 'Andromeda Galaxy'), (1, 'M 31'),
            (2, 'M 2-9'), (2, 'Minkowski''s Butterfly'),
            (3, 'M 29'), (3, 'NGC 6913'),
            (4, 'NGC 0497'),
            (5, 'Shared Name'), (5, 'VY And'),
            (6, 'Shared Name');
        INSERT INTO catalogs VALUES
            ('M', 110, 'Messier'), ('X', 10, 'Test X'), ('Y', 10, 'Test Y');
        INSERT INTO catalog_objects VALUES
            (10, 1, 'M', 31, ''), (11, 3, 'M', 29, ''),
            (12, 2, 'X', 1, ''), (13, 4, 'X', 2, ''), (14, 5, 'X', 3, ''),
            (15, 6, 'Y', 1, '');
        """
    )
    connection.commit()
    connection.close()


@pytest.fixture(scope="module")
def arrays(tmp_path_factory):
    directory = tmp_path_factory.mktemp("obslist_cache")
    _write_db(directory / "objects.db")
    catalog_arrays.build(directory / "objects.db", directory / "arrays")
    return directory / "arrays"


def _catalogs(arrays, extra=()):
    """New ArrayCatalog objects for the arrays, then the catalogs in extra."""
    catalogs = [
        ArrayCatalog(columns, np.zeros(len(columns), dtype=bool))
        for columns in catalog_arrays.open_catalogs(arrays)
    ]
    return Catalogs(catalogs + list(extra))


@pytest.fixture(autouse=True)
def _empty_caches(tmp_path, monkeypatch):
    monkeypatch.setattr(obslist, "OBSLIST_DIR", str(tmp_path))
    monkeypatch.setattr(obslist, "_parsed_lists", {})
    monkeypatch.setattr(
        obslist, "_array_name_indexes", type(obslist._array_name_indexes)()
    )


@pytest.fixture
def counts(monkeypatch):
    """Counts file parses and name-index builds (by catalog code)."""
    counted = {"parse": 0, "index": []}
    read_file = obslist.formats_read_file
    build = obslist._build_name_index

    def counting_read_file(path):
        counted["parse"] += 1
        return read_file(path)

    def counting_build(catalog):
        counted["index"].append(catalog.catalog_code)
        return build(catalog)

    monkeypatch.setattr(obslist, "formats_read_file", counting_read_file)
    monkeypatch.setattr(obslist, "_build_name_index", counting_build)
    return counted


def _comet(name, sequence=1):
    return CompositeObject(
        id=0,
        obj_type="CM",
        ra=50.0,
        dec=5.0,
        const="Tau",
        names=[name],
        catalog_code="CM",
        sequence=sequence,
    )


def _signature(result):
    """What a read resolved to, without the virtual IDs that every read of a
    coordinate object makes new."""
    return [
        (
            obj.catalog_code,
            obj.sequence,
            tuple(obj.names),
            round(float(obj.ra), 4),
            round(float(obj.dec), 4),
        )
        for obj in result["catalog_objects"]
    ]


def _old_name_key(name):
    return (
        re.sub(r"\d+", lambda m: str(int(m.group())), normalize(name)),
        tuple(int(d) for d in re.findall(r"\d+", name)),
    )


def _read_without_cache(catalogs, filepath):
    """read_list's resolution with a fresh parse and one dict of every name
    of every catalog, first name in catalog order wins."""
    index: dict = {}
    for catalog in catalogs.get_catalogs(only_selected=False):
        for obj in catalog.get_objects():
            for name in obj.names:
                key = _old_name_key(name)
                if key[0] and key not in index:
                    index[key] = obj
    obs_list = obslist.formats_read_file(filepath)
    objects = []
    for i, entry in enumerate(obs_list.entries):
        obj = obslist.resolve_entry(entry, catalogs)
        if not obj and entry.name:
            obj = obslist.resolve_by_name(entry.name, index)
        if not obj and (entry.ra or entry.dec):
            obj = obslist._coordinate_object(entry, i)
        if obj:
            objects.append(obj)
    return {"catalog_objects": objects}


def _write_list(tmp_path, filename, names):
    path = tmp_path / filename
    path.write_text("".join(name + "\n" for name in names))
    return path


SAMPLE = ObsList(
    name="sample",
    entries=[
        ObsListEntry(name="M 31", ra=10.7, dec=41.3, catalog_code="M", sequence=31),
        ObsListEntry(name="Andromeda Galaxy", ra=10.7, dec=41.3),
        ObsListEntry(name="M 2-9", ra=255.8, dec=-37.0),
        ObsListEntry(name="NGC 497", ra=20.7, dec=-0.9),
        ObsListEntry(name="Shared Name", ra=30.0, dec=10.0),
        ObsListEntry(name="VY Andromedae", ra=30.0, dec=10.0),
        ObsListEntry(name="Mystery Blob", ra=123.4, dec=-12.5, obj_type="Gx"),
    ],
)


@pytest.mark.parametrize(
    "name",
    [
        "NGC 0497",
        "M 2-9",
        "Sh 2-71",
        "000",
        "a0b",
        "x 007y08",
        "1000",
        "M ٣١",
        "Ｍ ０３１",
        "The Ring",
        "",
    ],
)
def test_name_key_reads_digit_runs_as_numbers(name):
    assert obslist._name_key(name) == _old_name_key(name)


def test_second_read_parses_and_indexes_once(tmp_path, arrays, counts):
    catalogs = _catalogs(arrays)
    _write_list(tmp_path, "list.txt", ["Andromeda Galaxy", "Mystery Blob"])

    first = obslist.read_list(catalogs, "list.txt")
    second = obslist.read_list(catalogs, "list.txt")

    assert counts["parse"] == 1
    assert sorted(counts["index"]) == ["M", "X", "Y"]
    assert _signature(first) == _signature(second)
    assert first["catalog_objects"][0].names == ["Andromeda Galaxy", "M 31"]


def test_name_index_is_built_once_for_two_lists(tmp_path, arrays, counts):
    catalogs = _catalogs(arrays)
    _write_list(tmp_path, "a.txt", ["Andromeda Galaxy"])
    _write_list(tmp_path, "b.txt", ["Shared Name"])

    obslist.read_list(catalogs, "a.txt")
    obslist.read_list(catalogs, "b.txt")

    assert counts["parse"] == 2
    assert sorted(counts["index"]) == ["M", "X", "Y"]


def test_changed_file_is_parsed_again(tmp_path, arrays, counts):
    catalogs = _catalogs(arrays)
    path = _write_list(tmp_path, "list.txt", ["M 2-9"])
    assert _signature(obslist.read_list(catalogs, "list.txt"))[0][:2] == ("X", 1)

    # Same size, new modification time.
    path.write_text("M 29\n")
    stat = os.stat(path)
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    assert _signature(obslist.read_list(catalogs, "list.txt"))[0][:2] == ("M", 29)

    # New size, same modification time.
    mtime = os.stat(path).st_mtime_ns
    path.write_text("NGC 497\n")
    os.utime(path, ns=(mtime, mtime))
    assert _signature(obslist.read_list(catalogs, "list.txt"))[0][:2] == ("X", 2)

    assert counts["parse"] == 3


def test_new_catalog_objects_get_a_new_index(tmp_path, arrays, counts):
    _write_list(tmp_path, "list.txt", ["Andromeda Galaxy"])
    old = _catalogs(arrays)
    obslist.read_list(old, "list.txt")

    new = _catalogs(arrays)
    result = obslist.read_list(new, "list.txt")

    assert sorted(counts["index"]) == ["M", "M", "X", "X", "Y", "Y"]
    messier = new.get_catalog_by_code("M")
    assert result["catalog_objects"][0] is messier.get_object_by_sequence(31)


def test_catalog_changes_at_run_time_are_seen(tmp_path, arrays, counts):
    comets = Catalog("CM", "Comets")
    catalogs = _catalogs(arrays, extra=[comets])
    _write_list(tmp_path, "list.csv", ["Name,RA,Dec", "C/2023 A3,50.0,5.0"])
    _write_list(tmp_path, "shared.txt", ["Shared Name"])

    assert _signature(obslist.read_list(catalogs, "list.csv"))[0][0] == "OBS"

    comets.add_object(_comet("C/2023 A3"))
    assert _signature(obslist.read_list(catalogs, "list.csv"))[0][:2] == ("CM", 1)

    comets.clear_objects()
    assert _signature(obslist.read_list(catalogs, "list.csv"))[0][0] == "OBS"

    # X comes before Y, so X has "Shared Name" first.
    assert _signature(obslist.read_list(catalogs, "shared.txt"))[0][:2] == ("X", 3)
    catalogs.remove("X")
    assert _signature(obslist.read_list(catalogs, "shared.txt"))[0][:2] == ("Y", 1)

    assert counts["parse"] == 2
    assert sorted(counts["index"]) == ["M", "X", "Y"]


@pytest.mark.parametrize("fmt", sorted(FORMAT_EXTENSIONS))
def test_results_match_a_read_without_cache(tmp_path, arrays, fmt):
    comets = Catalog("CM", "Comets")
    comets.add_object(_comet("Mystery Blob"))
    catalogs = _catalogs(arrays, extra=[comets])
    filename = "sample" + FORMAT_EXTENSIONS[fmt]
    write_file(SAMPLE, str(tmp_path / filename), fmt)

    expected = _signature(_read_without_cache(catalogs, str(tmp_path / filename)))
    first = obslist.read_list(catalogs, filename)
    second = obslist.read_list(catalogs, filename)

    assert first["result"] == "success"
    assert _signature(first) == expected
    assert _signature(second) == expected
    assert len(expected) == len(SAMPLE.entries)
