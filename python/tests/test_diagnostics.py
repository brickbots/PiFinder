"""Diagnostics records (PiFinder.diagnostics, ADR 0038)."""

from datetime import datetime, timezone

import pytest

from PiFinder import diagnostics


@pytest.mark.unit
def test_records_are_newest_first_and_other_files_are_ignored(tmp_path):
    for name in (
        "20261201-100000-update-failed.txt",
        "20261202-080000-app-not-starting.txt",
        ".20261203-000000-trial-rollback.txt.tmp",
        "notes.txt",
        "20261399-000000-bad-date.txt",
    ):
        (tmp_path / name).write_text("x")

    found = diagnostics.records(tmp_path)

    assert [r.event for r in found] == ["app-not-starting", "update-failed"]
    assert found[0].time == datetime(2026, 12, 2, 8, 0, tzinfo=timezone.utc)
    assert diagnostics.newest(tmp_path) == found[0]


@pytest.mark.unit
def test_no_folder_means_no_records(tmp_path):
    assert diagnostics.records(tmp_path / "missing") == []
    assert diagnostics.newest(tmp_path / "missing") is None
