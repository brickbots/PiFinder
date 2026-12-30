"""A telemetry recording that goes to a server (PiFinder.telemetry_remote)."""

import json
import re
import socket
from unittest.mock import MagicMock

import pytest

from PiFinder import server as server_module
from PiFinder import telemetry, telemetry_remote, utils
from PiFinder.telemetry import TelemetryRecorder
from PiFinder.telemetry_remote import RemoteSession

pytestmark = pytest.mark.unit


SERVICE_CALLS: list = []


@pytest.fixture
def path(tmp_path, monkeypatch):
    monkeypatch.setattr(telemetry_remote, "SOCKET_PATH", tmp_path / "log.sock")
    monkeypatch.setattr(telemetry, "TELEMETRY_DIR", tmp_path / "telemetry")
    monkeypatch.setattr(telemetry_remote, "ADDRESS_FILE", tmp_path / "server")
    monkeypatch.setattr(telemetry_remote, "_service", SERVICE_CALLS.append)
    assert telemetry_remote.set_server_address("nixtop.local")
    SERVICE_CALLS.clear()
    return tmp_path / "log.sock"


def server(path):
    receiver = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    receiver.bind(str(path))
    receiver.setblocking(False)
    return receiver


def received(receiver):
    messages = []
    while True:
        try:
            messages.append(receiver.recv(65536).decode())
        except BlockingIOError:
            return messages


def test_a_recording_goes_to_the_server_and_not_to_the_card(path):
    receiver = server(path)
    options = {"telemetry_destination": "server"}
    cfg, state = MagicMock(), MagicMock()
    cfg.get_option.side_effect = options.get
    state.datetime.return_value = None
    recorder = TelemetryRecorder()
    recorder.start(cfg, state)
    assert recorder.get_session_dir() is None
    assert not telemetry.TELEMETRY_DIR.exists()
    recorder.stop()
    (message,) = received(receiver)
    head, line = message.split(" event - ", 1)
    assert re.fullmatch(
        r"<134>1 \S+\+00:00 \S+-[0-9a-f]{6} pifinder-telemetry \d{8}_\d{6}", head
    )
    assert json.loads(line)["e"] == "hdr"


def test_lines_wait_until_rsyslog_runs(path):
    session = RemoteSession("s")
    session.writelines(["1\n", "2\n"])
    session.flush()
    receiver = server(path)
    session.writelines(["3\n"])
    session.flush()
    assert [m[-1] for m in received(receiver)] == ["1", "2", "3"]


def test_a_full_socket_does_not_block_or_lose_lines(path):
    receiver = server(path)
    session = RemoteSession("s")
    session.writelines(f"{n}\n" for n in range(3000))
    got = []
    for _flush in range(3000):
        session.flush()
        got += received(receiver)
        if len(got) == 3000:
            break
    assert [int(m.rsplit(" ", 1)[1]) for m in got] == list(range(3000))


def test_the_oldest_lines_go_when_nobody_takes_them(path, caplog):
    session = RemoteSession("s")
    session.writelines("x\n" for _n in range(telemetry_remote.MAX_WAITING + 7))
    session.close()
    assert "7 lines or images lost" in caplog.text
    assert f"{telemetry_remote.MAX_WAITING} lines and 0 images" in caplog.text


def start(destination):
    cfg, state = MagicMock(), MagicMock()
    options = {"telemetry_destination": destination, "telemetry_max_session_mb": 1}
    cfg.get_option.side_effect = options.get
    state.datetime.return_value = None
    state.location.return_value = None
    recorder = TelemetryRecorder()
    recorder.start(cfg, state)
    return recorder


@pytest.mark.parametrize("destination", ["server", "both"])
def test_an_image_arrives_at_the_server(path, tmp_path, destination):
    receiver = server(path)
    recorder = start(destination)
    image = recorder.image_path(12.5)
    data = bytes(range(256)) * 400 + telemetry_remote.PNG_END
    image.write_bytes(data[:5000])
    got = []
    recorder._do_flush()
    got += received(receiver)
    assert not any(" image - " in message for message in got)
    image.write_bytes(data)
    for _flush in range(100):
        recorder._do_flush()
        got += received(receiver)
    recorder._refresh_session_bytes()
    assert recorder.session_bytes > len(data)
    folder = image.parent
    assert image.exists() == (destination == "both")
    recorder.stop()
    assert folder.exists() == (destination == "both")
    lines = [m.split(" image - ")[1] for m in got if " image - " in m]
    assert max(map(len, lines)) < 48000
    lines += ["{cut", json.dumps({"name": "../x", "part": 0, "of": 1, "data": ""})]
    (tmp_path / "images.jsonl").write_text("\n".join(lines))
    assert telemetry_remote.unpack_images(tmp_path) == 1
    assert (tmp_path / "img_12.500.png").read_bytes() == data


def test_both_writes_the_same_lines_to_the_card(path):
    receiver = server(path)
    recorder = start("both")
    card = recorder.get_session_dir() / "session.jsonl"
    recorder.stop()
    (message,) = received(receiver)
    assert card.read_text().rstrip() == message.split(" event - ", 1)[1]


def test_an_image_that_the_camera_did_not_write_does_not_stop_the_next(path):
    receiver = server(path)
    recorder = start("server")
    recorder.image_path(1.0)
    recorder.image_path(2.0).write_bytes(telemetry_remote.PNG_END)
    for _flush in range(3):
        recorder._do_flush()
    assert [m for m in received(receiver) if "img_2.000.png" in m]
    recorder.stop()


@pytest.mark.parametrize(
    "destination, calls",
    [("card", []), ("server", ["start", "stop"]), ("both", ["start", "stop"])],
)
def test_rsyslog_runs_only_during_a_recording_to_a_server(path, destination, calls):
    recorder = start(destination)
    assert SERVICE_CALLS == calls[:1]
    recorder.stop()
    assert SERVICE_CALLS == calls


def test_a_new_address_restarts_only_a_running_rsyslog(path):
    telemetry_remote.set_server_address("pc")
    telemetry_remote.set_server_address("p c")
    assert SERVICE_CALLS == ["try-restart"]


def test_without_an_address_the_recording_goes_to_the_card(path):
    assert telemetry_remote.set_server_address("")
    recorder = start("server")
    assert recorder.get_session_dir().is_dir()
    recorder.stop()


@pytest.mark.parametrize(
    "text, saved",
    [
        (" nixtop.local ", "nixtop.local:5140"),
        ("192.168.5.9:6000", "192.168.5.9:6000"),
        ("", None),
    ],
)
def test_the_address(path, text, saved):
    assert telemetry_remote.set_server_address(text)
    assert telemetry_remote.server_address() == saved


@pytest.mark.parametrize("text", ["a b", "a\nX=1", "-a", "a:0", "a:99999", "a:b", "$x"])
def test_a_wrong_address_changes_nothing(path, text):
    assert not telemetry_remote.set_server_address(text)
    assert telemetry_remote.server_address() == "nixtop.local:5140"


def test_the_web_page_saves_the_address(path, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(utils, "data_dir", tmp_path)
    server_app = server_module.Server().app
    server_app.testing = True
    client = server_app.test_client()
    with client.session_transaction() as session:
        session["authenticated"] = True
    page = client.post("/tools/telemetry_server", data={"telemetry_server": "pc:7000"})
    assert "saved" in page.text and 'value="pc:7000"' in client.get("/tools").text
    page = client.post("/tools/telemetry_server", data={"telemetry_server": "p c"})
    assert "not saved" in page.text and 'value="pc:7000"' in page.text
