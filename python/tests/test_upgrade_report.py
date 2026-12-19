import json
import urllib.error

import pytest

from PiFinder import upgrade_report, utils


TARGET = "/nix/store/abc123-nixos-system-pifinder"
OTHER = "/nix/store/def456-nixos-system-pifinder"
URL = "https://deltas.example"


@pytest.fixture(autouse=True)
def _files(monkeypatch, tmp_path):
    monkeypatch.setattr(upgrade_report, "REPORT_FILE", tmp_path / "upgrade-report.json")
    monkeypatch.setattr(upgrade_report, "CONFIRMED_FILE", tmp_path / "confirmed")
    monkeypatch.setenv("PIFINDER_DELTA_URL", URL + "/")


class _Resp:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _server(monkeypatch, outcome=None):
    """Replace urlopen. `outcome` is an exception to raise, or None for a 204.
    Returns the list of the requests."""
    requests = []

    def _open(request, timeout=None):
        requests.append(request)
        if outcome is not None:
            raise outcome
        return _Resp()

    monkeypatch.setattr(upgrade_report.urllib.request, "urlopen", _open)
    return requests


def _http_error(code):
    return urllib.error.HTTPError(
        url=URL + "/update-result", code=code, msg="x", hdrs=None, fp=None
    )


def _running(monkeypatch, store_path):
    monkeypatch.setattr(utils, "running_system_store_path", lambda: store_path)
    monkeypatch.setattr(utils, "build_is_running", lambda path: path == store_path)


@pytest.mark.unit
def test_report_url(monkeypatch):
    assert upgrade_report.report_url() == URL + "/update-result"
    monkeypatch.delenv("PIFINDER_DELTA_URL")
    assert upgrade_report.report_url() is None


@pytest.mark.unit
def test_begin_and_finish_keep_the_record():
    upgrade_report.begin("v3.1.2", "v3.1.3", TARGET)
    assert upgrade_report.load() == {"from": "v3.1.2", "to": "v3.1.3", "target": TARGET}

    upgrade_report.finish(upgrade_report.FAILED)
    assert upgrade_report.load()["result"] == "failed"

    upgrade_report.clear()
    assert upgrade_report.load() == {}


@pytest.mark.unit
def test_finish_without_a_record_writes_nothing():
    upgrade_report.finish(upgrade_report.FAILED)
    assert not upgrade_report.REPORT_FILE.exists()


@pytest.mark.unit
@pytest.mark.parametrize("content", ["", "not json", "[1, 2]"])
def test_load_ignores_a_bad_file(content):
    upgrade_report.REPORT_FILE.write_text(content)
    assert upgrade_report.load() == {}


@pytest.mark.unit
@pytest.mark.parametrize(
    "running, confirmed, result",
    [
        # The target runs and the watchdog confirmed it.
        (TARGET, [OTHER, TARGET], "ok"),
        # The target runs, and the watchdog has not confirmed it.
        (TARGET, [OTHER], None),
        (TARGET, None, None),
        # The old system runs again.
        (OTHER, [OTHER], "rolled-back"),
        # /run/current-system cannot be read.
        (None, [TARGET], None),
    ],
)
def test_result_after_boot(monkeypatch, running, confirmed, result):
    _running(monkeypatch, running)
    if confirmed is not None:
        upgrade_report.CONFIRMED_FILE.write_text("\n".join(confirmed) + "\n")
    report = {"from": "a", "to": "b", "target": TARGET}
    assert upgrade_report.result_after_boot(report) == result


@pytest.mark.unit
def test_send_pending_posts_the_report_without_the_store_path(monkeypatch):
    requests = _server(monkeypatch)
    upgrade_report.begin("v3.1.2", "PR-700-381c91f", TARGET)
    upgrade_report.finish(upgrade_report.OK)

    assert upgrade_report.send_pending() is True

    (request,) = requests
    assert request.full_url == URL + "/update-result"
    assert request.get_method() == "POST"
    assert json.loads(request.data) == {
        "from": "v3.1.2",
        "to": "PR-700-381c91f",
        "result": "ok",
    }
    assert not upgrade_report.REPORT_FILE.exists()


@pytest.mark.unit
def test_send_pending_without_a_result_sends_nothing(monkeypatch):
    requests = _server(monkeypatch)
    upgrade_report.begin("a", "b", TARGET)

    assert upgrade_report.send_pending() is True

    assert requests == []
    assert upgrade_report.REPORT_FILE.exists()


@pytest.mark.unit
def test_send_pending_without_a_server_deletes_the_record(monkeypatch):
    requests = _server(monkeypatch)
    monkeypatch.delenv("PIFINDER_DELTA_URL")
    upgrade_report.begin("a", "b", TARGET)
    upgrade_report.finish(upgrade_report.FAILED)

    assert upgrade_report.send_pending() is True

    assert requests == []
    assert not upgrade_report.REPORT_FILE.exists()


@pytest.mark.unit
@pytest.mark.parametrize(
    "outcome",
    [
        urllib.error.URLError("no network"),
        TimeoutError(),
        _http_error(503),
        _http_error(429),
    ],
)
def test_send_pending_keeps_the_record_for_a_later_try(monkeypatch, outcome):
    _server(monkeypatch, outcome)
    upgrade_report.begin("a", "b", TARGET)
    upgrade_report.finish(upgrade_report.FAILED)

    assert upgrade_report.send_pending() is False

    assert upgrade_report.load()["result"] == "failed"


@pytest.mark.unit
@pytest.mark.parametrize("code", [400, 404])
def test_send_pending_does_not_repeat_a_refused_report(monkeypatch, code):
    _server(monkeypatch, _http_error(code))
    upgrade_report.begin("a", "b", TARGET)
    upgrade_report.finish(upgrade_report.FAILED)

    assert upgrade_report.send_pending() is True

    assert not upgrade_report.REPORT_FILE.exists()


@pytest.mark.unit
def test_main_without_a_record(monkeypatch):
    requests = _server(monkeypatch)
    assert upgrade_report.main() == 0
    assert requests == []


@pytest.mark.unit
def test_main_reports_a_confirmed_upgrade(monkeypatch):
    requests = _server(monkeypatch)
    _running(monkeypatch, TARGET)
    upgrade_report.CONFIRMED_FILE.write_text(TARGET + "\n")
    upgrade_report.begin("v3.1.2", "v3.1.3", TARGET)

    assert upgrade_report.main() == 0

    assert json.loads(requests[0].data)["result"] == "ok"
    assert not upgrade_report.REPORT_FILE.exists()


@pytest.mark.unit
def test_main_reports_a_rollback(monkeypatch):
    requests = _server(monkeypatch)
    _running(monkeypatch, OTHER)
    upgrade_report.begin("v3.1.2", "v3.1.3", TARGET)

    assert upgrade_report.main() == 0

    assert json.loads(requests[0].data)["result"] == "rolled-back"


@pytest.mark.unit
def test_main_waits_for_the_watchdog(monkeypatch):
    requests = _server(monkeypatch)
    _running(monkeypatch, TARGET)
    upgrade_report.begin("v3.1.2", "v3.1.3", TARGET)

    assert upgrade_report.main() == 0

    assert requests == []
    assert "result" not in upgrade_report.load()


@pytest.mark.unit
def test_main_sends_a_result_from_before_the_reboot(monkeypatch):
    requests = _server(monkeypatch)
    upgrade_report.begin("v3.1.2", "v3.1.3", TARGET)
    upgrade_report.finish(upgrade_report.NO_SPACE)

    assert upgrade_report.main() == 0

    assert json.loads(requests[0].data)["result"] == "no-space"


@pytest.mark.unit
def test_main_fails_when_the_report_does_not_go(monkeypatch):
    _server(monkeypatch, urllib.error.URLError("no network"))
    _running(monkeypatch, TARGET)
    upgrade_report.CONFIRMED_FILE.write_text(TARGET + "\n")
    upgrade_report.begin("v3.1.2", "v3.1.3", TARGET)

    assert upgrade_report.main() == 1

    # The result stays, so the next start sends it without a new check.
    assert upgrade_report.load()["result"] == "ok"
