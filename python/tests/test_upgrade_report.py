import hashlib
import json
import urllib.error

import pytest

from PiFinder import diagnostics, upgrade_report, utils


TARGET = "/nix/store/abc123-nixos-system-pifinder"
OTHER = "/nix/store/def456-nixos-system-pifinder"
URL = "https://deltas.example"


def _set_option(value, **options):
    upgrade_report.CONFIG_FILE.write_text(json.dumps({"reports": value, **options}))


def _boot(boot_id):
    upgrade_report.BOOT_ID_FILE.write_text(boot_id + "\n")


@pytest.fixture(autouse=True)
def _device(monkeypatch, tmp_path):
    """A rev3 PiFinder that sends reports, in its first boot."""
    for name in (
        "REPORT_DIR",
        "CONFIRMED_FILE",
        "ROLLBACK_CAUSE_FILE",
        "BOOT_ID_FILE",
        "CONFIG_FILE",
    ):
        monkeypatch.setattr(upgrade_report, name, tmp_path / name)
    monkeypatch.setattr(diagnostics, "DIAG_DIR", tmp_path / "diagnostics")
    monkeypatch.setenv("PIFINDER_DELTA_URL", URL + "/")
    monkeypatch.setattr(
        upgrade_report.hardware_detect, "board_model", lambda: "Raspberry Pi 4 Model B"
    )
    monkeypatch.setattr(
        upgrade_report.hardware_detect, "is_compute_module", lambda: False
    )
    _set_option("upgrades")
    _boot("boot-1")


@pytest.fixture
def clock(monkeypatch):
    """The monotonic clock of the module. A test sets clock[0]."""
    now = [100.0]
    monkeypatch.setattr(upgrade_report.time, "monotonic", lambda: now[0])
    return now


class _Resp:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _server(monkeypatch, outcome=None, route=""):
    """Replace urlopen. `outcome` is an exception to raise for the requests to
    `route`, or None for a 204. Returns the list of the requests."""
    requests = []

    def _open(request, timeout=None):
        requests.append(request)
        if outcome is not None and request.full_url.endswith(route):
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


def _begin(target=TARGET):
    return upgrade_report.begin("v3.1.2", "v3.1.3", target, "imx462")


def _diagnose(name, text="the logs"):
    """Write a diagnostics record."""
    diagnostics.DIAG_DIR.mkdir(exist_ok=True)
    (diagnostics.DIAG_DIR / f"{name}.txt").write_text(text)


def _routes(requests):
    return [request.full_url.removeprefix(URL) for request in requests]


def _results():
    return [record.result for record in upgrade_report.records()]


@pytest.mark.unit
def test_server_url(monkeypatch):
    assert upgrade_report.server_url() == URL
    monkeypatch.delenv("PIFINDER_DELTA_URL")
    assert upgrade_report.server_url() is None


@pytest.mark.unit
@pytest.mark.parametrize(
    "config, expected",
    [
        ('{"reports": "upgrades"}', True),
        ('{"reports": "full"}', True),
        ('{"reports": "off"}', False),
        ("{}", False),
        ("[]", False),
        ("not json", False),
        (None, False),
    ],
)
def test_enabled_needs_the_setting(config, expected):
    upgrade_report.CONFIG_FILE.unlink()
    if config is not None:
        upgrade_report.CONFIG_FILE.write_text(config)
    assert upgrade_report.enabled() is expected


@pytest.mark.unit
def test_enabled_needs_a_delta_server(monkeypatch):
    monkeypatch.delenv("PIFINDER_DELTA_URL")
    assert upgrade_report.enabled() is False


@pytest.mark.unit
def test_report_has_only_the_listed_fields(clock):
    record = _begin()
    clock[0] += 12.4
    record.step(upgrade_report.STEP_DOWNLOAD)
    record.add(new_bytes=1000, patched_bytes=400)
    clock[0] += 60
    record.finish(upgrade_report.FAILED)

    (stored,) = upgrade_report.records()
    assert stored.report == {
        "v": 1,
        "from": "v3.1.2",
        "to": "v3.1.3",
        "model": "Raspberry Pi 4 Model B",
        "rev4": False,
        "camera": "imx462",
        "step": "download",
        "seconds": {"check": 12, "download": 60},
        "new_bytes": 1000,
        "patched_bytes": 400,
        "result": "failed",
    }
    assert stored.target == TARGET
    assert stored.boot_id == "boot-1"


@pytest.mark.unit
def test_each_step_is_stored_when_it_starts():
    record = _begin()
    assert upgrade_report.records()[0].report["step"] == "check"
    record.step(upgrade_report.STEP_ACTIVATE)
    assert upgrade_report.records()[0].report["step"] == "activate"


@pytest.mark.unit
def test_a_record_without_a_path_stores_nothing():
    record = upgrade_report.UpgradeReport()
    record.step(upgrade_report.STEP_CHECK)
    record.finish(upgrade_report.FAILED)
    record.delete()
    assert not upgrade_report.REPORT_DIR.exists()


@pytest.mark.unit
def test_a_record_that_cannot_be_stored_does_not_raise():
    upgrade_report.REPORT_DIR.write_text("a file")
    record = upgrade_report.UpgradeReport(upgrade_report.REPORT_DIR / "1.json")
    record.step(upgrade_report.STEP_CHECK)
    record.finish(upgrade_report.FAILED)


@pytest.mark.unit
@pytest.mark.parametrize("content", ["", "not json", "[1, 2]", "{}", '{"report": 1}'])
def test_records_deletes_a_bad_file(content):
    upgrade_report.REPORT_DIR.mkdir()
    path = upgrade_report.REPORT_DIR / "1.json"
    path.write_text(content)
    assert upgrade_report.records() == []
    assert not path.exists()


@pytest.mark.unit
@pytest.mark.parametrize(
    "step, running, confirmed, cause, result",
    [
        # The target runs and the watchdog confirmed it.
        ("reboot", TARGET, [OTHER, TARGET], None, "ok"),
        # The power went off after the switch, and the target started.
        ("activate", TARGET, [TARGET], None, "ok"),
        # The target runs, and the watchdog has not confirmed it.
        ("reboot", TARGET, [OTHER], None, None),
        ("reboot", TARGET, None, None, None),
        # The old system runs again.
        ("reboot", OTHER, [OTHER], "trial", "rolled-back"),
        ("activate", OTHER, [OTHER], "boot counter", "rolled-back"),
        ("reboot", OTHER, [OTHER], None, "rolled-back"),
        # The power went off before the switch.
        ("download", OTHER, [OTHER], None, "interrupted"),
        # /run/current-system cannot be read.
        ("reboot", None, [TARGET], None, None),
    ],
)
def test_settle_after_a_boot(monkeypatch, step, running, confirmed, cause, result):
    record = _begin()
    record.step(step)
    _boot("boot-2")
    _running(monkeypatch, running)
    if confirmed is not None:
        upgrade_report.CONFIRMED_FILE.write_text("\n".join(confirmed) + "\n")
    if cause is not None:
        upgrade_report.ROLLBACK_CAUSE_FILE.write_text(cause + "\n")

    (record,) = upgrade_report.records()
    upgrade_report.settle(record)

    assert record.result == result
    expected = (cause or "unknown") if result == "rolled-back" else None
    assert record.report.get("cause") == expected


@pytest.mark.unit
def test_settle_waits_for_an_upgrade_of_this_boot(monkeypatch):
    _running(monkeypatch, OTHER)
    record = _begin()
    upgrade_report.settle(record)
    assert record.result is None


@pytest.mark.unit
def test_begin_settles_the_upgrades_before_it(monkeypatch):
    _running(monkeypatch, OTHER)
    # The new system of this upgrade ran, and nothing confirmed it.
    _begin(OTHER).step(upgrade_report.STEP_REBOOT)
    _boot("boot-2")
    # The runner of this upgrade stopped, in the same boot.
    _begin()
    _begin()

    assert _results() == ["unconfirmed", "interrupted", None]


@pytest.mark.unit
def test_begin_deletes_the_cause_of_an_earlier_rollback():
    upgrade_report.ROLLBACK_CAUSE_FILE.write_text("trial\n")
    _begin()
    assert not upgrade_report.ROLLBACK_CAUSE_FILE.exists()


@pytest.mark.unit
def test_begin_keeps_the_newest_records(monkeypatch):
    monkeypatch.setattr(upgrade_report, "MAX_RECORDS", 3)
    for number in range(5):
        _begin().finish(f"result-{number}")
    assert _results() == ["result-2", "result-3", "result-4"]


@pytest.mark.unit
def test_send_pending_posts_the_reports_in_order(monkeypatch):
    requests = _server(monkeypatch)
    _begin().finish(upgrade_report.UNREACHABLE)
    record = _begin()
    record.finish(upgrade_report.OK)
    running = _begin()

    assert upgrade_report.send_pending() is True

    assert [json.loads(r.data)["result"] for r in requests] == ["unreachable", "ok"]
    # The store path and the boot id stay on the device.
    assert json.loads(requests[1].data) == record.report
    assert requests[0].full_url == URL + "/update-result"
    assert requests[0].get_method() == "POST"
    # The upgrade without a result stays.
    assert [r.path for r in upgrade_report.records()] == [running.path]


@pytest.mark.unit
@pytest.mark.parametrize(
    "outcome",
    [
        urllib.error.URLError("no network"),
        TimeoutError(),
        _http_error(404),
        _http_error(429),
        _http_error(503),
    ],
)
def test_send_pending_keeps_the_reports_for_a_later_try(monkeypatch, outcome):
    requests = _server(monkeypatch, outcome)
    _begin().finish(upgrade_report.FAILED)
    _begin().finish(upgrade_report.NO_SPACE)

    assert upgrade_report.send_pending() is False

    # The first failure ends the try.
    assert len(requests) == 1
    assert _results() == ["failed", "no-space"]


@pytest.mark.unit
@pytest.mark.parametrize("code", [400, 413])
def test_send_pending_does_not_repeat_a_refused_report(monkeypatch, code):
    _server(monkeypatch, _http_error(code))
    _begin().finish(upgrade_report.FAILED)

    assert upgrade_report.send_pending() is True

    assert upgrade_report.records() == []


@pytest.mark.unit
def test_a_nickname_goes_with_each_report(monkeypatch):
    requests = _server(monkeypatch)
    _begin().finish(upgrade_report.FAILED)
    # The nickname at the time of the send counts, not the one at the start.
    _set_option("upgrades", report_nickname="mike")

    assert upgrade_report.send_pending() is True

    assert json.loads(requests[0].data)["nickname"] == "mike"


@pytest.mark.unit
def test_a_report_without_a_nickname_has_no_such_field(monkeypatch):
    requests = _server(monkeypatch)
    _set_option("upgrades", report_nickname="")
    _begin().finish(upgrade_report.FAILED)

    assert upgrade_report.send_pending() is True

    assert "nickname" not in json.loads(requests[0].data)


@pytest.mark.unit
@pytest.mark.parametrize(
    "result, event",
    [
        ("failed", "update-failed"),
        ("no-space", "update-nospace"),
        ("rolled-back", "trial-rollback"),
        ("rolled-back", "boot-fallback"),
        ("rolled-back", "recovery-failed"),
    ],
)
def test_full_sends_the_diagnostics_record_before_the_report(
    monkeypatch, result, event
):
    requests = _server(monkeypatch)
    _set_option("full")
    record = _begin()
    _diagnose(f"20261224-100000-{event}", "the logs")
    # A record of another event does not hide the one of this upgrade.
    _diagnose("20261224-100001-space-freed", "other")
    record.set_result(result)

    assert upgrade_report.send_pending() is True

    assert _routes(requests) == ["/update-diagnostics", "/update-result"]
    assert requests[0].data == b"the logs"
    report = json.loads(requests[1].data)
    assert report["diagnostics"] == hashlib.sha256(b"the logs").hexdigest()
    assert upgrade_report.records() == []


@pytest.mark.unit
@pytest.mark.parametrize("result", ["ok", "unreachable", "unavailable", "interrupted"])
def test_full_sends_the_report_alone_for_another_result(monkeypatch, result):
    requests = _server(monkeypatch)
    _set_option("full")
    record = _begin()
    _diagnose("20261224-100000-app-not-starting")
    record.finish(result)

    assert upgrade_report.send_pending() is True

    assert _routes(requests) == ["/update-result"]
    assert "diagnostics" not in json.loads(requests[0].data)


@pytest.mark.unit
def test_the_diagnostics_record_of_an_earlier_upgrade_does_not_go(monkeypatch):
    requests = _server(monkeypatch)
    _set_option("full")
    _diagnose("20261224-100000-update-failed")
    _begin().finish(upgrade_report.FAILED)

    assert upgrade_report.send_pending() is True

    assert _routes(requests) == ["/update-result"]


@pytest.mark.unit
def test_each_report_that_waits_keeps_its_own_diagnostics_record(monkeypatch):
    requests = _server(monkeypatch)
    _set_option("full")
    for number in range(2):
        record = _begin()
        _diagnose(f"20261224-10000{number}-update-failed", f"logs {number}")
        record.finish(upgrade_report.FAILED)

    assert upgrade_report.send_pending() is True

    assert [r.data for r in requests[::2]] == [b"logs 0", b"logs 1"]


@pytest.mark.unit
def test_a_change_from_full_to_upgrades_keeps_the_logs_on_the_device(monkeypatch):
    requests = _server(monkeypatch)
    _set_option("full")
    record = _begin()
    _diagnose("20261224-100000-update-failed")
    record.finish(upgrade_report.FAILED)
    _set_option("upgrades")

    assert upgrade_report.send_pending() is True

    assert _routes(requests) == ["/update-result"]
    assert "diagnostics" not in json.loads(requests[0].data)


@pytest.mark.unit
@pytest.mark.parametrize("code", [400, 413, None])
def test_the_report_goes_without_a_refused_or_deleted_diagnostics_record(
    monkeypatch, code
):
    _set_option("full")
    record = _begin()
    _diagnose("20261224-100000-update-failed")
    record.finish(upgrade_report.FAILED)
    if code is None:
        (diagnostics.DIAG_DIR / "20261224-100000-update-failed.txt").unlink()
        requests = _server(monkeypatch)
    else:
        requests = _server(monkeypatch, _http_error(code), "/update-diagnostics")

    assert upgrade_report.send_pending() is True

    assert _routes(requests)[-1] == "/update-result"
    assert "diagnostics" not in json.loads(requests[-1].data)
    assert upgrade_report.records() == []


@pytest.mark.unit
def test_the_report_waits_for_its_diagnostics_record(monkeypatch):
    requests = _server(monkeypatch, _http_error(503), "/update-diagnostics")
    _set_option("full")
    record = _begin()
    _diagnose("20261224-100000-update-failed")
    record.finish(upgrade_report.FAILED)

    assert upgrade_report.send_pending() is False

    assert _routes(requests) == ["/update-diagnostics"]
    assert _results() == ["failed"]


@pytest.mark.unit
def test_main_reports_a_confirmed_upgrade(monkeypatch):
    requests = _server(monkeypatch)
    _running(monkeypatch, TARGET)
    upgrade_report.CONFIRMED_FILE.write_text(TARGET + "\n")
    _begin().step(upgrade_report.STEP_REBOOT)
    _boot("boot-2")

    assert upgrade_report.main() == 0

    assert json.loads(requests[0].data)["result"] == "ok"
    assert upgrade_report.records() == []


@pytest.mark.unit
def test_main_fails_when_a_report_does_not_go(monkeypatch):
    _server(monkeypatch, urllib.error.URLError("no network"))
    _begin().finish(upgrade_report.NO_SPACE)

    assert upgrade_report.main() == 1

    assert _results() == ["no-space"]


@pytest.mark.unit
def test_main_with_reports_off_deletes_what_waits(monkeypatch):
    requests = _server(monkeypatch)
    _begin().finish(upgrade_report.FAILED)
    _set_option("off")

    assert upgrade_report.main() == 0

    assert requests == []
    assert upgrade_report.records() == []
