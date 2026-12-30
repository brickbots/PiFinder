"""The web routes of the diagnostics: the live log, the download, the switch."""

import io
import threading
import zipfile

import pytest

from PiFinder import diag_report, location_log, utils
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
    # The position of the observer stays on the device.
    (data / location_log.FILE_NAME).write_text("lat")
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
        assert not any(location_log.FILE_NAME in name for name in names)
    response.close()
    # The temporary file has no name in the data folder.
    assert sorted(p.name for p in data.iterdir()) == [
        location_log.FILE_NAME,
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


def test_download_rejects_concurrent_request(web, monkeypatch):
    client, _data = web
    entered = threading.Event()
    release = threading.Event()

    def slow_bundle(f, shared_state=None):
        entered.set()
        release.wait(timeout=5)
        with zipfile.ZipFile(f, "w") as zipf:
            zipf.writestr("summary.txt", "ok\n")

    monkeypatch.setattr(diag_report, "write_bundle", slow_bundle)
    first_result = {}

    def run_first():
        with client.application.test_client() as c1:
            with c1.session_transaction() as sess:
                sess["authenticated"] = True
            resp = c1.get("/diagnostics/download")
            first_result["status"] = resp.status_code
            resp.close()

    t = threading.Thread(target=run_first)
    t.start()
    assert entered.wait(timeout=5)
    try:
        resp2 = client.get("/diagnostics/download")
        assert resp2.status_code == 503
        assert resp2.headers.get("Retry-After") == "10"
    finally:
        release.set()
        t.join(timeout=5)
    assert first_result["status"] == 200


def test_download_handles_temp_file_oserror(web, monkeypatch):
    client, _data = web

    def fail_tmp(**kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(server_module.tempfile, "TemporaryFile", fail_tmp)
    resp = client.get("/diagnostics/download")
    assert resp.status_code == 200
    assert "Cannot make the diagnostics file" in resp.get_data(as_text=True)


def test_logs_page_uses_safe_toast_and_updates_line_count(web):
    client, _data = web
    html = client.get("/logs").get_data(as_text=True)
    assert "function toastText(" in html
    assert "M.toast({html: result.message})" not in html
    assert "function updateLineCount(" in html
    assert "function readJson(" in html
