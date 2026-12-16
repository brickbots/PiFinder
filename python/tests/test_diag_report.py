"""The diagnostics report: the summary and the zip for the web download."""

import io
import json
import os
import zipfile

import pytest

from PiFinder import diag_report, utils

pytestmark = pytest.mark.unit


@pytest.fixture
def device(monkeypatch, tmp_path):
    """A data folder and fake commands."""
    data = tmp_path / "PiFinder_data"
    data.mkdir()
    journal_dir = tmp_path / "journal"
    journal_dir.mkdir()
    (journal_dir / "machine-id").mkdir()
    monkeypatch.setattr(utils, "data_dir", data)
    monkeypatch.setattr(utils, "run_dir", tmp_path / "run")
    monkeypatch.setattr(utils, "get_version", lambda: "3.1.3")
    monkeypatch.setattr(diag_report, "PERSISTENT_JOURNAL_DIR", journal_dir)
    monkeypatch.setattr(diag_report.diagnostics, "records", lambda: [])
    commands = []

    def fake_run(args, timeout=diag_report.COMMAND_SECONDS):
        commands.append(args)
        return f"output of {' '.join(args[:2])}\n"

    monkeypatch.setattr(diag_report, "run", fake_run)
    return data, commands


LOG = """\
2026-12-15 10:00:00,001 MainProcess-UI:INFO:start
2026-12-15 10:00:01,002 SkySafariServer-pos_server:ERROR:Unexpected server error
Traceback (most recent call last):
  File "pos_server.py", line 10, in run
    sock.accept()
OSError: [Errno 98] Address already in use
2026-12-15 10:00:06,003 SkySafariServer-pos_server:ERROR:Unexpected server error
Traceback (most recent call last):
  File "pos_server.py", line 10, in run
    sock.accept()
OSError: [Errno 98] Address already in use
2026-12-15 10:00:07,004 MainProcess-UI:INFO:key
2026-12-15 10:00:11,005 SkySafariServer-pos_server:ERROR:Unexpected server error
Traceback (most recent call last):
OSError: [Errno 98] Address already in use
2026-12-15 10:00:12,006 Solver-Solver:WARNING:no solve
"""


def test_a_traceback_gives_its_exception_and_repeats_collapse(device):
    data, _commands = device
    (data / "pifinder.log").write_text(LOG)
    report = diag_report.collect(log_lines=40, tail_lines=10)
    problems = dict((title, entries) for title, entries, _kind in report.sections)[
        "App log warnings and errors"
    ]
    assert problems == [
        "2026-12-15 10:00:01,002 SkySafariServer-pos_server:ERROR:Unexpected"
        " server error\n  OSError: [Errno 98] Address already in use"
        "\n  (3 times, the last at 2026-12-15 10:00:11,005)",
        "2026-12-15 10:00:12,006 Solver-Solver:WARNING:no solve",
    ]
    # In all records, an INFO line is between the 2nd and the 3rd error.
    text = report.text(1, 10)
    assert "== App log, last records ==\n2026-12-15 10:00:00,001" in text
    assert text.count("Address already in use") == 2
    assert "(2 times, the last at 2026-12-15 10:00:06,003)" in text
    assert "== App log warnings and errors ==\n2026-12-15 10:00:12,006" in text
    assert "App log, last records" not in report.text(1)


def test_journal_repeats_collapse():
    lines = [
        "2026-12-15T10:00:01+0100 pifinder nmcli[12]: no device",
        "2026-12-15T10:00:02+0100 pifinder nmcli[12]: no device",
        "2026-12-15T10:00:03+0100 pifinder kernel: undervoltage",
    ]
    assert diag_report.collapse(lines, diag_report._JOURNAL_TIME_RE) == [
        lines[0] + "\n  (2 times, the last at 2026-12-15T10:00:02+0100)",
        lines[2],
    ]


def test_the_text_can_have_fewer_log_lines():
    report = diag_report.Report(
        ["head"],
        [
            ("Network", ["wlan0"], diag_report.TEXT),
            ("Log", ["a", "b", "c"], diag_report.PROBLEMS),
        ],
    )
    assert report.text() == "head\n\n== Network ==\nwlan0\n\n== Log ==\na\nb\nc\n"
    assert "== Log ==\nc\n" in report.text(1)
    assert "== Log ==\n\n" in report.text(0)
    assert "wlan0" in report.text(0)


def test_summary(device):
    data, commands = device
    (data / "pifinder.log").write_text("2026-12-15 10:00:00,001 Main-UI:ERROR:boom\n")
    text = diag_report.summary()
    assert "Version: 3.1.3" in text
    assert "Debug logging: off" in text
    assert (
        "== App log warnings and errors ==\n2026-12-15 10:00:00,001 Main-UI:ERROR:boom"
        in text
    )
    assert "App log, last records" not in text
    assert ["systemctl", "--failed", "--no-legend", "--plain"] in commands


def test_the_config_keeps_no_exact_position():
    config = {
        "locations": {
            "locations": [
                {"name": "Home", "latitude": 50.85, "longitude": 4.35},
                {"name": "Backyard", "latitude": 51.2, "longitude": 5.9},
            ]
        },
        "equipment": {"telescopes": [{"name": "Dob 10"}]},
        "gps_lat": 1.5,
        "lat": 50.85,
    }
    redacted = json.loads(diag_report.redact_config(json.dumps(config)))
    assert redacted["locations"]["locations"] == [
        {"name": "location-1", "latitude": 51, "longitude": 4},
        {"name": "location-2", "latitude": 51, "longitude": 6},
    ]
    assert redacted["equipment"]["telescopes"][0]["name"] == "Dob 10"
    assert redacted["lat"] == 51


def test_volatile_journal_skips_previous_boot(device, monkeypatch, tmp_path):
    _data, commands = device
    monkeypatch.setattr(diag_report, "PERSISTENT_JOURNAL_DIR", tmp_path / "no-journal")
    report = diag_report.collect()
    titles = [title for title, _entries, _kind in report.sections]
    assert "Journal errors, previous boot" not in titles
    assert not any("-1" in cmd for cmd in commands)

    buffer = io.BytesIO()
    diag_report.write_bundle(buffer)
    with zipfile.ZipFile(buffer) as zipf:
        assert "journal-previous-boot.txt" not in zipf.namelist()
        assert "journal-this-boot.txt" in zipf.namelist()


def test_log_records_reads_across_rotated_logs(device):
    data, _commands = device
    older = data / "pifinder.log.1"
    newer = data / "pifinder.log"
    older.write_text("2026-12-15 09:59:59,000 Solver-Solver:ERROR:before rotation\n")
    newer.write_text("2026-12-15 10:00:01,000 Main-UI:INFO:after rotation\n")
    os.utime(older, (1_000_000, 1_000_000))
    os.utime(newer, (1_000_100, 1_000_100))
    report = diag_report.collect(log_lines=40, tail_lines=10)
    sections = {title: entries for title, entries, _kind in report.sections}
    assert any(
        "before rotation" in line for line in sections["App log warnings and errors"]
    )
    assert len(sections["App log, last records"]) == 2
    assert "before rotation" in sections["App log, last records"][0]
    assert "after rotation" in sections["App log, last records"][1]


def test_bundle_tolerates_vanishing_rotated_log(device, monkeypatch):
    data, _commands = device
    kept = data / "pifinder.log"
    vanished = data / "pifinder.log.1"
    kept.write_text("alive\n")
    monkeypatch.setattr(diag_report, "log_files", lambda _d: [vanished, kept])
    buffer = io.BytesIO()
    diag_report.write_bundle(buffer)
    with zipfile.ZipFile(buffer) as zipf:
        assert zipf.read("logs/pifinder.log") == b"alive\n"
        assert "logs/pifinder.log.1" not in zipf.namelist()


def test_the_bundle(device):
    data, _commands = device
    for name in ("pifinder.log", "pifinder.log.1", "pifinder.log.tmp"):
        (data / name).write_text(f"{name}\n")
    (data / "config.json").write_text(json.dumps({"latitude": 50.85}))
    (data / "upgrade_failed.json").write_text("{}")
    buffer = io.BytesIO()
    diag_report.write_bundle(buffer)
    with zipfile.ZipFile(buffer) as zipf:
        names = set(zipf.namelist())
        assert {
            "summary.txt",
            "journal-this-boot.txt",
            "journal-previous-boot.txt",
            "kernel.txt",
            "system.txt",
            "logs/pifinder.log",
            "logs/pifinder.log.1",
            "upgrade_failed.json",
            "config.json",
        } == names
        assert json.loads(zipf.read("config.json")) == {"latitude": 51}


def test_the_bundle_takes_the_end_of_the_newest_logs(device, monkeypatch):
    data, _commands = device
    monkeypatch.setattr(diag_report, "BUNDLE_LOG_BYTES", 15)
    names = ("pifinder.log", "pifinder.log.1", "pifinder.log.2")
    for age, name in enumerate(names):
        path = data / name
        path.write_text("".join(f"{name[-1]}{i}\n" for i in range(4)))  # 12 bytes
        stamp = 1_000_000 - age * 100
        os.utime(path, (stamp, stamp))
    buffer = io.BytesIO()
    diag_report.write_bundle(buffer)
    with zipfile.ZipFile(buffer) as zipf:
        assert zipf.read("logs/pifinder.log") == b"g0\ng1\ng2\ng3\n"
        # 3 bytes are left: the end of the older file, from a whole line.
        assert zipf.read("logs/pifinder.log.1") == b"13\n"
        assert "logs/pifinder.log.2" not in zipf.namelist()
