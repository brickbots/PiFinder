"""The web routes of the diagnostics: the live log, the download, the switch."""

import io
import zipfile

import pytest

from PiFinder import diag_report, utils
from PiFinder import server as server_module

pytestmark = pytest.mark.unit


@pytest.fixture
def web(monkeypatch, tmp_path):
    data = tmp_path / "PiFinder_data"
    data.mkdir()
    (tmp_path / "run").mkdir()
    monkeypatch.setattr(utils, "data_dir", data)
    monkeypatch.setattr(utils, "run_dir", tmp_path / "run")
    monkeypatch.setattr(diag_report.diagnostics, "records", lambda: [])
    monkeypatch.setattr(diag_report, "run", lambda args, timeout=0: "output\n")
    server = server_module.Server()
    server.app.testing = True
    client = server.app.test_client()
    with client.session_transaction() as session:
        session["authenticated"] = True
    return client, data


def stream(client, position=0):
    return client.get(f"/logs/stream?position={position}").get_json()


def test_the_first_answer_is_the_end_of_the_log(web, monkeypatch):
    client, data = web
    monkeypatch.setattr(server_module, "STREAM_TAIL_BYTES", 100)
    lines = [f"line {i:04d}" for i in range(100)]
    (data / "pifinder.log").write_text("\n".join(lines) + "\n")
    answer = stream(client)
    # Only whole lines: the tail starts in a line.
    assert answer["logs"] == lines[-9:]
    assert answer["reset"] is True
    assert answer["position"] == (data / "pifinder.log").stat().st_size


def test_the_next_answers_have_only_new_whole_lines(web):
    client, data = web
    log = data / "pifinder.log"
    log.write_text("one\n")
    position = stream(client)["position"]
    with open(log, "a") as f:
        f.write("two\nthree (not yet whole")
    answer = stream(client, position)
    assert answer == {"logs": ["two"], "position": position + 4, "reset": False}
    with open(log, "a") as f:
        f.write(")\n")
    assert stream(client, answer["position"])["logs"] == ["three (not yet whole)"]


def test_a_cut_utf8_character_does_not_stop_the_stream(web, monkeypatch):
    client, data = web
    # 10 bytes from the end is the second byte of the first "°".
    monkeypatch.setattr(server_module, "STREAM_TAIL_BYTES", 10)
    (data / "pifinder.log").write_bytes("a\nalt 45°\nnext °\n".encode())
    assert stream(client)["logs"] == ["next °"]


def test_a_rotated_log_starts_again(web):
    client, data = web
    (data / "pifinder.log").write_text("new\n")
    answer = stream(client, 10_000)
    assert answer["reset"] is True and answer["logs"] == ["new"]


def test_a_line_longer_than_one_answer(web, monkeypatch):
    client, data = web
    monkeypatch.setattr(server_module, "STREAM_MAX_BYTES", 10)
    (data / "pifinder.log").write_text("start\n")
    position = stream(client)["position"]
    with open(data / "pifinder.log", "a") as f:
        f.write("x" * 25 + "\n")
    answer = stream(client, position)
    assert answer["logs"] == ["x" * 10] and answer["position"] == position + 10


def test_no_log_file(web):
    client, _data = web
    assert stream(client)["file_not_found"] is True


@pytest.mark.parametrize("url", ["/diagnostics/download", "/logs/download"])
def test_the_download_is_the_diagnostics_zip(web, url):
    client, data = web
    for name in ("pifinder.log", "pifinder.log.1", "pifinder.log.5"):
        (data / name).write_text(f"{name}\n")
    response = client.get(url)
    assert response.status_code == 200
    assert "pifinder-diagnostics-" in response.headers["Content-Disposition"]
    with zipfile.ZipFile(io.BytesIO(response.data)) as zipf:
        names = zipf.namelist()
        assert "summary.txt" in names
        assert {
            "logs/pifinder.log",
            "logs/pifinder.log.1",
            "logs/pifinder.log.5",
        } <= set(names)
    response.close()
    # The temporary file has no name in the data folder.
    assert sorted(p.name for p in data.iterdir()) == [
        "pifinder.log",
        "pifinder.log.1",
        "pifinder.log.5",
    ]


def test_the_debug_switch(web):
    client, _data = web
    assert 'id="debugLogging" >' in client.get("/tools").get_data(as_text=True)
    assert client.post("/diagnostics/debug", data={"on": "1"}).get_json() == {
        "debug_logging": True
    }
    assert utils.debug_logging_on()
    assert 'id="debugLogging" checked' in client.get("/tools").get_data(as_text=True)
    assert 'id="debugLogging" checked' in client.get("/logs").get_data(as_text=True)
    client.post("/diagnostics/debug", data={"on": "0"})
    assert not utils.debug_logging_on()
