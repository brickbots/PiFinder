"""The note of who asked for a shutdown or a restart (stop_request)."""

import pytest

from PiFinder import stop_request

pytestmark = pytest.mark.unit


def test_note_adds_a_line_for_each_request(tmp_path, monkeypatch):
    path = tmp_path / "stop-requests"
    monkeypatch.setattr(stop_request, "REQUEST_FILE", path)
    stop_request.note("power button")
    stop_request.note("menu")
    lines = path.read_text().splitlines()
    assert [line.split(": ")[1] for line in lines] == ["power button", "menu"]
    assert all(" s after boot" in line for line in lines)


def test_note_does_not_raise_without_the_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(stop_request, "REQUEST_FILE", tmp_path / "no" / "file")
    stop_request.note("menu")


def test_records_are_newest_first(tmp_path):
    for name in ("stop-2.txt", "stop-1.txt", "new.tmp"):
        (tmp_path / name).touch()
    assert [p.name for p in stop_request.records(tmp_path)] == [
        "stop-1.txt",
        "stop-2.txt",
    ]
    assert stop_request.records(tmp_path / "none") == []
