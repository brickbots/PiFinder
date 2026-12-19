"""Upgrade result report (ADR 0057).

When the user sets Upd Report to On, the device tells the delta server how an
upgrade ended. A report has the version before the upgrade, the target
version and the result. It has no device identifier.

The upgrade runner writes REPORT_FILE when an upgrade starts (begin). A
failure before the reboot sets the result there (finish) and sends the
report. After the reboot, pifinder-upgrade-report.service runs main(): it
reads the result from the running system and sends the report. The file
stays until the server answers, so a device without a network sends the
report at a later boot.

Standard library only: the upgrade runner imports it.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

from PiFinder import utils

logger = logging.getLogger("PiFinder.upgrade_report")

REPORT_FILE = Path("/var/lib/pifinder/upgrade-report.json")
# The systems that the boot watchdog confirmed, one store path on each line.
CONFIRMED_FILE = Path("/var/lib/pifinder/confirmed-generations")

OK = "ok"
FAILED = "failed"
NO_SPACE = "no-space"
ROLLED_BACK = "rolled-back"
RESULTS = (OK, FAILED, NO_SPACE, ROLLED_BACK)

SEND_TIMEOUT = 15
# The server limits the requests of one address.
HTTP_TOO_MANY_REQUESTS = 429


def report_url() -> Optional[str]:
    """The address that takes the reports, or None on a build without a delta
    server."""
    base = os.environ.get("PIFINDER_DELTA_URL", "").rstrip("/")
    return f"{base}/update-result" if base else None


def load() -> dict:
    """The recorded upgrade, or {} when there is none."""
    try:
        data = json.loads(REPORT_FILE.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _store(report: dict) -> None:
    try:
        REPORT_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = REPORT_FILE.with_name(f".{REPORT_FILE.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(report, sort_keys=True) + "\n")
        os.replace(tmp, REPORT_FILE)
    except OSError as exc:
        logger.warning("Could not store the upgrade report: %s", exc)


def clear() -> None:
    try:
        REPORT_FILE.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Could not delete the upgrade report: %s", exc)


def begin(from_version: str, to_version: str, target: str) -> None:
    """Record an upgrade that starts now. `target` is the store path of the
    new system; it stays on the device. Never raises."""
    _store({"from": from_version, "to": to_version, "target": target})


def finish(result: str) -> None:
    """Set the result of the recorded upgrade. Without a record, do nothing."""
    report = load()
    if report:
        report["result"] = result
        _store(report)


def result_after_boot(report: dict) -> Optional[str]:
    """The result that the running system shows, or None when it is not known.

    The target runs and the boot watchdog confirmed it: OK. Another system
    runs: the watchdog or U-Boot went back to it. The target runs without a
    confirmation: the watchdog has not decided, or it found no system to go
    back to.
    """
    running = utils.running_system_store_path()
    if running is None:
        return None
    if not utils.build_is_running(report.get("target")):
        return ROLLED_BACK
    try:
        confirmed = CONFIRMED_FILE.read_text().splitlines()
    except OSError:
        confirmed = []
    return OK if running in confirmed else None


def send_pending(timeout: int = SEND_TIMEOUT) -> bool:
    """Send the recorded upgrade when it has a result, then delete the record.

    Returns False when a later try can succeed: no network, or a server that
    is busy. A server that refuses the report gets no second try.
    """
    report = load()
    if report.get("result") not in RESULTS:
        return True
    url = report_url()
    if url is None:
        clear()
        return True
    body = {key: report.get(key) for key in ("from", "to", "result")}
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"content-type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout):
            pass
    except urllib.error.HTTPError as exc:
        if exc.code >= 500 or exc.code == HTTP_TOO_MANY_REQUESTS:
            logger.warning("The server did not take the upgrade report: %s", exc)
            return False
        logger.warning("The server refused the upgrade report: %s", exc)
    except (OSError, ValueError) as exc:
        logger.warning("Could not send the upgrade report: %s", exc)
        return False
    clear()
    return True


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    report = load()
    if not report:
        return 0
    if report.get("result") not in RESULTS:
        result = result_after_boot(report)
        if result is None:
            logger.info("The result of the upgrade is not known yet")
            return 0
        finish(result)
    return 0 if send_pending() else 1


if __name__ == "__main__":
    raise SystemExit(main())
