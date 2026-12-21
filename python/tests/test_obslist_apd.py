"""
Tests for the AstroPlanner (.apd) observing list reader.

An .apd file is an SQLite database. Each test builds a small one with the
columns of a real AstroPlanner Objects table.
"""

import os
import sqlite3
from contextlib import closing

import pytest

from PiFinder import obslist
from PiFinder.obslist_formats import (
    SUPPORTED_EXTENSIONS,
    read_astroplanner,
    read_file,
)

_OBJECTS_SQL = (
    "CREATE TABLE Objects (Number integer, ID varchar, Name varchar,"
    " Type varchar, RA double, Dec double, Magnitude double, Magnitude2 double,"
    " Catalogue varchar, Notes varchar, CatNotes varchar, SortOrder integer,"
    " primary key(Number))"
)
_PREFS_SQL = (
    "CREATE TABLE Prefs (ID Integer Primary Key Autoincrement, Name text, Value text)"
)

# VY And from a Clear Skies Observing Guide: RA 23.0304 h, Dec 45.8858 deg.
VY_AND = {
    "ID": "CGCS5791",
    "Name": "VY Andromedae",
    "Type": "Carbon",
    "RA": 23.0304163888889,
    "Dec": 45.8858336111111,
    "Magnitude": 9.6,
    "Notes": "Deep red",
}


def _make_apd(path, rows, objects_sql=_OBJECTS_SQL):
    """Write an AstroPlanner-like database with ``rows`` in its Objects table.

    Each row is a dict of column values; Number and SortOrder default to the
    row position.
    """
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(objects_sql)
        conn.execute(_PREFS_SQL)
        conn.execute("INSERT INTO Prefs (Name, Value) VALUES ('Version', '1')")
        for i, row in enumerate(rows):
            row = {"Number": i + 1, "SortOrder": i, "Magnitude2": 999.0, **row}
            columns = ", ".join(row)
            marks = ", ".join("?" for _ in row)
            conn.execute(
                f"INSERT INTO Objects ({columns}) VALUES ({marks})",
                list(row.values()),
            )
        conn.commit()
    return str(path)


@pytest.mark.unit
class TestAstroPlannerFields:
    def test_field_mapping(self, tmp_path):
        obs_list = read_astroplanner(_make_apd(tmp_path / "list.apd", [VY_AND]))
        (entry,) = obs_list.entries
        assert entry.name == "VY Andromedae"
        assert entry.catalog_names == ["CGCS5791", "VY Andromedae"]
        assert entry.obj_type == "*"
        assert entry.mag.mags == [9.6]
        assert entry.description == "Deep red"

    def test_ra_hours_to_degrees(self, tmp_path):
        obs_list = read_astroplanner(_make_apd(tmp_path / "list.apd", [VY_AND]))
        (entry,) = obs_list.entries
        assert entry.ra == pytest.approx(23.0304163888889 * 15.0)
        assert entry.dec == pytest.approx(45.8858336111111)

    def test_id_is_the_catalog_designation(self, tmp_path):
        row = {"ID": "NGC7662", "Name": "NGC7662", "RA": 23.43, "Dec": 42.54}
        (entry,) = read_astroplanner(_make_apd(tmp_path / "l.apd", [row])).entries
        assert (entry.catalog_code, entry.sequence) == ("NGC", 7662)
        assert entry.catalog_names == ["NGC7662"]

    def test_name_alias_gives_the_catalog_designation(self, tmp_path):
        # "B142" is a bare B designation and names nothing; the Name cell
        # holds the full Barnard designation.
        row = {"ID": "B142", "Name": 'Barnard 142 & Barnard 143 - "Barnard\'s E"'}
        (entry,) = read_astroplanner(_make_apd(tmp_path / "l.apd", [row])).entries
        assert entry.name == "Barnard 142"
        assert entry.catalog_names == [
            "B142",
            "Barnard 142",
            "Barnard 143",
            "Barnard's E",
        ]
        assert (entry.catalog_code, entry.sequence) == ("B", 142)

    def test_nickname_is_split_from_the_name(self, tmp_path):
        row = {"ID": "NGC404", "Name": 'NGC404 - "Mirach\'s Ghost"'}
        (entry,) = read_astroplanner(_make_apd(tmp_path / "l.apd", [row])).entries
        assert entry.name == "NGC404"
        assert entry.catalog_names == ["NGC404", "Mirach's Ghost"]

    def test_alias_list_uses_the_id_as_name(self, tmp_path):
        row = {
            "ID": "M110",
            "Name": "Satellite Of Andromeda Galaxy, NGC205, UGC426",
        }
        (entry,) = read_astroplanner(_make_apd(tmp_path / "l.apd", [row])).entries
        assert entry.name == "M110"
        assert entry.catalog_names == [
            "M110",
            "Satellite Of Andromeda Galaxy",
            "NGC205",
            "UGC426",
        ]

    def test_parenthesized_aliases(self, tmp_path):
        row = {"ID": "Holmberg 427", "Name": "Holmberg 427 (NGC4568, NGC4567)"}
        (entry,) = read_astroplanner(_make_apd(tmp_path / "l.apd", [row])).entries
        assert entry.catalog_names == ["Holmberg 427", "NGC4568", "NGC4567"]
        assert (entry.catalog_code, entry.sequence) == ("NGC", 4568)

    def test_empty_name_uses_the_id(self, tmp_path):
        row = {"ID": "Abell 2065", "Name": ""}
        (entry,) = read_astroplanner(_make_apd(tmp_path / "l.apd", [row])).entries
        assert entry.name == "Abell 2065"

    def test_types(self, tmp_path):
        rows = [
            {"ID": "a", "Type": "Galaxy"},
            {"ID": "b", "Type": "P Neb"},
            {"ID": "c", "Type": "DkNeb"},
            {"ID": "d", "Type": "Mult"},
            {"ID": "e", "Type": "NonExist"},
            {"ID": "f", "Type": ""},
        ]
        entries = read_astroplanner(_make_apd(tmp_path / "l.apd", rows)).entries
        assert [e.obj_type for e in entries] == ["Gx", "PN", "DN", "***", "?", ""]

    def test_rtf_notes_become_plain_text(self, tmp_path):
        rtf = (
            "{\\rtf1\\ansi\\ansicpg1252{\\fonttbl{\\f0\\fnil Segoe UI;}}"
            "{\\colortbl\\red0\\green0\\blue0;}\\uc0 \\b Rating:\\b0  EX,"
            " caf\\'e9\\par Period 124 years}"
        )
        row = {"ID": "M31", "Notes": rtf}
        (entry,) = read_astroplanner(_make_apd(tmp_path / "l.apd", [row])).entries
        assert entry.description == "Rating: EX, café\nPeriod 124 years"

    def test_carriage_returns_in_notes(self, tmp_path):
        row = {"ID": "Min 1-100", "Notes": "A.K.A.: Min 1-100;\rTypes: Nebula\r"}
        (entry,) = read_astroplanner(_make_apd(tmp_path / "l.apd", [row])).entries
        assert entry.description == "A.K.A.: Min 1-100;\nTypes: Nebula"

    def test_text_that_is_not_utf8(self, tmp_path):
        path = _make_apd(tmp_path / "l.apd", [{"ID": "x"}])
        with closing(sqlite3.connect(path)) as conn:
            conn.execute(
                "UPDATE Objects SET Name = CAST(? AS TEXT)",
                ["Lyngå 7".encode("cp1252")],
            )
            conn.commit()
        (entry,) = read_astroplanner(path).entries
        assert entry.name == "Lyngå 7"


@pytest.mark.unit
class TestAstroPlannerRows:
    def test_sort_order(self, tmp_path):
        rows = [
            {"ID": "NGC1", "SortOrder": 2},
            {"ID": "NGC2", "SortOrder": 0},
            {"ID": "NGC3", "SortOrder": 1},
        ]
        entries = read_astroplanner(_make_apd(tmp_path / "l.apd", rows)).entries
        assert [e.name for e in entries] == ["NGC2", "NGC3", "NGC1"]

    def test_unknown_magnitude(self, tmp_path):
        rows = [
            {"ID": "a", "Magnitude": 999.0},
            {"ID": "b", "Magnitude": 99.0},
            {"ID": "c", "Magnitude": None},
            {"ID": "d", "Magnitude": -1.4},
        ]
        entries = read_astroplanner(_make_apd(tmp_path / "l.apd", rows)).entries
        assert [e.mag.mags for e in entries] == [[], [], [], [-1.4]]

    def test_missing_or_invalid_coordinates(self, tmp_path):
        rows = [
            {"ID": "a", "RA": None, "Dec": 10.0},
            {"ID": "b", "RA": -999.0, "Dec": -999.0},
            {"ID": "c", "RA": "", "Dec": ""},
        ]
        entries = read_astroplanner(_make_apd(tmp_path / "l.apd", rows)).entries
        assert [(e.ra, e.dec) for e in entries] == [(0.0, 0.0)] * 3

    def test_empty_objects_table(self, tmp_path):
        assert read_astroplanner(_make_apd(tmp_path / "l.apd", [])).entries == []


@pytest.mark.unit
class TestAstroPlannerFile:
    def test_list_name_is_the_file_name(self, tmp_path):
        obs_list = read_file(_make_apd(tmp_path / "Carbon Stars [8-10].apd", [VY_AND]))
        assert obs_list.name == "Carbon Stars [8-10]"

    def test_detected_by_extension(self, tmp_path):
        obs_list = read_file(_make_apd(tmp_path / "PLAN.APD", [VY_AND]))
        assert [e.name for e in obs_list.entries] == ["VY Andromedae"]

    def test_detected_by_sqlite_header(self, tmp_path):
        obs_list = read_file(_make_apd(tmp_path / "plan.txt", [VY_AND]))
        assert [e.name for e in obs_list.entries] == ["VY Andromedae"]

    def test_file_is_not_changed(self, tmp_path):
        path = _make_apd(tmp_path / "list.apd", [VY_AND])
        with open(path, "rb") as f:
            before = f.read()
        mtime = os.stat(path).st_mtime_ns
        read_file(path)
        with open(path, "rb") as f:
            assert f.read() == before
        assert os.stat(path).st_mtime_ns == mtime
        assert sorted(os.listdir(tmp_path)) == ["list.apd"]

    def test_corrupt_file(self, tmp_path):
        path = tmp_path / "broken.apd"
        path.write_bytes(b"this is not a database\x00\xff" * 100)
        with pytest.raises(ValueError, match="Not an AstroPlanner file"):
            read_file(str(path))

    def test_sqlite_file_without_objects_table(self, tmp_path):
        path = tmp_path / "other.apd"
        with closing(sqlite3.connect(path)) as conn:
            conn.execute("CREATE TABLE notes (text varchar)")
            conn.commit()
        with pytest.raises(ValueError, match="Not an AstroPlanner file"):
            read_file(str(path))

    def test_read_list_reports_a_corrupt_file(self, tmp_path, monkeypatch):
        (tmp_path / "broken.apd").write_bytes(b"\x00\x01garbage" * 50)
        monkeypatch.setattr(obslist, "OBSLIST_DIR", str(tmp_path) + "/")
        result = obslist.read_list(catalogs=None, name="broken.apd")
        assert result["result"] == "error"
        assert "Not an AstroPlanner file" in result["message"]
        assert result["catalog_objects"] == []


@pytest.mark.unit
class TestAstroPlannerMenu:
    def test_apd_is_a_supported_extension(self):
        assert ".apd" in SUPPORTED_EXTENSIONS

    def test_menu_lists_apd_files(self, tmp_path, monkeypatch):
        _make_apd(tmp_path / "Andromeda [8-10].apd", [VY_AND])
        (tmp_path / "notes.doc").write_text("not a list")
        monkeypatch.setattr(obslist, "OBSLIST_DIR", str(tmp_path) + "/")
        assert obslist.get_lists() == [
            {
                "name": "Andromeda [8-10]",
                "type": "file",
                "path": "Andromeda [8-10].apd",
            }
        ]
