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
    monkeypatch.setattr(utils, "data_dir", data)
    monkeypatch.setattr(utils, "run_dir", tmp_path / "run")
    monkeypatch.setattr(utils, "get_version", lambda: "3.1.3")
    monkeypatch.setattr(diag_report.diagnostics, "records", lambda: [])
    commands = []

    def fake_run(args, timeout=diag_report.COMMAND_SECONDS):
        commands.append(args)
        return f"output of {' '.join(args[:2])}\n"

    monkeypatch.setattr(diag_report, "run", fake_run)
    return data, commands


def test_log_problems_are_the_last_warnings_and_errors(tmp_path):
    log = tmp_path / "pifinder.log"
    lines = [f"t MainProcess-UI:INFO:info {i}" for i in range(5)]
    lines += [f"t Solver-Solver:WARNING:warn {i}" for i in range(5)]
    lines += ["t Main-UI:ERROR:boom", "Traceback (most recent call last):"]
    log.write_text("\n".join(lines) + "\n")
    assert diag_report.log_problems(log, 3) == [
        "t Solver-Solver:WARNING:warn 4",
        "t Main-UI:ERROR:boom",
        "Traceback (most recent call last):",
    ]


def test_the_text_can_have_fewer_log_lines():
    report = diag_report.Report(
        ["head"],
        [("Network", ["wlan0"], False), ("Log", ["a", "b", "c"], True)],
    )
    assert report.text() == "head\n\n== Network ==\nwlan0\n\n== Log ==\na\nb\nc\n"
    assert "== Log ==\nc\n" in report.text(1)
    assert "== Log ==\n\n" in report.text(0)
    assert "wlan0" in report.text(0)


def test_summary(device):
    data, commands = device
    (data / "pifinder.log").write_text("t Main-UI:ERROR:boom\n")
    text = diag_report.summary()
    assert "Version: 3.1.3" in text
    assert "Debug logging: off" in text
    assert "== App log warnings and errors ==\nt Main-UI:ERROR:boom" in text
    assert ["systemctl", "--failed", "--no-legend", "--plain"] in commands


def test_the_config_keeps_no_exact_position():
    config = {
        "locations": {
            "locations": [{"name": "Home", "latitude": 50.85, "longitude": 4.35}]
        },
        "gps_lat": 1.5,
        "lat": 50.85,
    }
    redacted = json.loads(diag_report.redact_config(json.dumps(config)))
    assert redacted["locations"]["locations"][0] == {
        "name": "Home",
        "latitude": 51,
        "longitude": 4,
    }
    assert redacted["lat"] == 51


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
