"""Request-level test for /logs/download.

RotatingFileHandler keeps pifinder.log.1 to pifinder.log.5 next to
pifinder.log. The zip took only names that end in ".log", so the
backups were not in it.
"""

import io
import zipfile

import pytest

from PiFinder import location_log
from PiFinder import server as server_module


@pytest.fixture
def logs_client(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(server_module.diagnostics, "records", lambda: [])
    monkeypatch.setattr(server_module.indi_drivers, "server_journal", lambda: "")

    server = server_module.Server()
    server.app.testing = True
    client = server.app.test_client()
    with client.session_transaction() as session:
        session["authenticated"] = True
    return client, tmp_path / "PiFinder_data"


@pytest.mark.unit
def test_log_zip_includes_rotated_logs(logs_client):
    client, data_dir = logs_client
    data_dir.mkdir()
    names = ["pifinder.log", "pifinder.log.1", "pifinder.log.5"]
    for name in names:
        (data_dir / name).write_text(f"{name}\n")
    (data_dir / "config.json").write_text("{}")
    (data_dir / "pifinder.log.tmp").write_text("partial")
    # The position of the observer stays on the device.
    (data_dir / location_log.FILE_NAME).write_text("lat")

    response = client.get("/logs/download")

    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.data)) as zipf:
        assert sorted(zipf.namelist()) == names
        assert zipf.read("pifinder.log.5") == b"pifinder.log.5\n"


@pytest.mark.unit
def test_log_zip_includes_the_indiserver_journal(logs_client, monkeypatch):
    client, data_dir = logs_client
    data_dir.mkdir()
    (data_dir / "pifinder.log").write_text("log\n")
    monkeypatch.setattr(
        server_module.indi_drivers, "server_journal", lambda: "FIFO: start\n"
    )

    response = client.get("/logs/download")

    with zipfile.ZipFile(io.BytesIO(response.data)) as zipf:
        assert sorted(zipf.namelist()) == ["indiserver-journal.txt", "pifinder.log"]
        assert zipf.read("indiserver-journal.txt") == b"FIFO: start\n"
