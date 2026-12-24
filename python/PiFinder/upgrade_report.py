"""Upgrade result report (ADR 0057).

When the user sets Reports to Upgrades, the device tells the delta server how
an upgrade ended. The list below has each field of a report. A report has no
device identifier, no error text and no logs. It names the user only when the
user set a nickname.

The upgrade runner makes one record file for each upgrade (begin) and stores
each step in it. A failure before the reboot sets the result there (finish).
After a reboot, pifinder-upgrade-report.service runs main(): it finds the
result of an upgrade that has none, and sends the reports. A record stays
until the server takes it, so a device without a network sends it later.

The fields of a report:
  v              format number of the report
  from, to       the version before the upgrade and the target version
  model, rev4    the Raspberry Pi model, and whether it is a rev4 PiFinder
  camera         the camera type
  step           the last step that the upgrade started (a STEP_ value)
  seconds        the time that each step took
  new_bytes      unpacked size of the paths that the device did not have
  patched_bytes  the part of new_bytes that came as patches
  result         how the upgrade ended (OK and the values below it)
  cause          for rolled-back: what went back to the old system
  nickname       the name that the user chose, only when it is set

Standard library only: the upgrade runner imports it.
"""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

from PiFinder import data_packs, hardware_detect, utils

logger = logging.getLogger("PiFinder.upgrade_report")

# One file for each upgrade that has no answer from the server yet.
REPORT_DIR = Path("/var/lib/pifinder/upgrade-reports")
MAX_RECORDS = 20
# The systems that the boot watchdog confirmed, one store path on each line.
CONFIRMED_FILE = Path("/var/lib/pifinder/confirmed-generations")
# The boot watchdog writes the cause of a rollback here: "trial" (the app did
# not start), "boot counter" (the system did not boot) or "recovery".
ROLLBACK_CAUSE_FILE = Path("/var/lib/pifinder/rollback-cause")
BOOT_ID_FILE = Path("/proc/sys/kernel/random/boot_id")
# The settings of the app. The upgrade and the report service run as root, so
# this is not the home directory of the process.
CONFIG_FILE = Path("/home/pifinder/PiFinder_data/config.json")

FORMAT = 1

STEP_CHECK = "check"
STEP_SPACE = "space"
STEP_PATCH = "patch"
STEP_DOWNLOAD = "download"
STEP_ACTIVATE = "activate"
STEP_REBOOT = "reboot"

OK = "ok"
FAILED = "failed"
NO_SPACE = "no-space"
# The build is gone from the caches, or no cache answers.
UNAVAILABLE = "unavailable"
UNREACHABLE = "unreachable"
# The upgrade stopped without a result: a power cut, for example.
INTERRUPTED = "interrupted"
ROLLED_BACK = "rolled-back"
# The new system started, but a new upgrade began before the watchdog
# confirmed it.
UNCONFIRMED = "unconfirmed"

SEND_TIMEOUT = 15
# The server cannot use this report: a second try gets the same answer.
HTTP_REFUSED = (400, 413)


def report_url() -> Optional[str]:
    """The address that takes the reports, or None on a build without a delta
    server."""
    base = os.environ.get("PIFINDER_DELTA_URL", "").rstrip("/")
    return f"{base}/update-result" if base else None


def _setting(name: str) -> object:
    """A setting of the user, or None when it is not readable."""
    try:
        return json.loads(CONFIG_FILE.read_text())[name]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def enabled() -> bool:
    """Whether the user set Reports to Upgrades, on a build with a delta
    server. Without a readable setting, nothing is reported."""
    return report_url() is not None and _setting("reports") == "upgrades"


def _read_text(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


class UpgradeReport:
    """The record of one upgrade. `report` goes to the server. `target` (the
    store path of the new system) and `boot_id` stay on the device. Without a
    path, nothing is stored: the upgrade then has no report."""

    def __init__(self, path: Optional[Path] = None, record: Optional[dict] = None):
        self.path = path
        record = record or {}
        self.report: dict = record.get("report") or {}
        self.target: str = record.get("target") or ""
        self.boot_id: str = record.get("boot_id") or ""
        self._step_start = time.monotonic()

    @property
    def result(self) -> Optional[str]:
        return self.report.get("result")

    def step(self, name: str) -> None:
        """The upgrade starts step `name`: store it, and the time that the
        step before it took."""
        self._end_step()
        self.report["step"] = name
        self._store()

    def add(self, **facts: object) -> None:
        self.report.update(facts)
        self._store()

    def finish(self, result: str) -> None:
        """Set the result at the end of the step that runs now."""
        self._end_step()
        self.add(result=result)

    def delete(self) -> None:
        if self.path is None:
            return
        try:
            self.path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("Could not delete an upgrade report: %s", exc)

    def _end_step(self) -> None:
        now = time.monotonic()
        step = self.report.get("step")
        if step:
            seconds = self.report.setdefault("seconds", {})
            seconds[step] = seconds.get(step, 0) + round(now - self._step_start)
        self._step_start = now

    def _store(self) -> None:
        if self.path is None:
            return
        record = {
            "report": self.report,
            "target": self.target,
            "boot_id": self.boot_id,
        }
        try:
            # On the card before the step starts: a power cut must not lose it.
            data_packs.write_json(self.path, record)
        except OSError as exc:
            logger.warning("Could not store the upgrade report: %s", exc)


def records() -> list[UpgradeReport]:
    """The stored records, oldest first. A file that is not a record is
    deleted."""
    found = []
    for path in sorted(REPORT_DIR.glob("*.json")):
        try:
            record = json.loads(path.read_text())
            if not isinstance(record["report"], dict):
                raise ValueError("no report object")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            logger.warning("%s is not an upgrade report: %s", path, exc)
            UpgradeReport(path).delete()
            continue
        found.append(UpgradeReport(path, record))
    return found


def clear() -> None:
    """Delete the reports that wait, for a user who set Reports to Off."""
    for record in records():
        record.delete()


def begin(
    from_version: str, to_version: str, target: str, camera: str
) -> UpgradeReport:
    """Make the record of an upgrade that starts now. Upgrades before it that
    have no result get one."""
    earlier = records()
    for record in earlier:
        settle(record, new_upgrade=True)
    for record in earlier[: -(MAX_RECORDS - 1)]:
        record.delete()
    # A cause that is there after this upgrade then belongs to this upgrade.
    ROLLBACK_CAUSE_FILE.unlink(missing_ok=True)

    path = REPORT_DIR / f"{time.time_ns():020d}.json"
    record = UpgradeReport(
        path, {"target": target, "boot_id": _read_text(BOOT_ID_FILE)}
    )
    record.report = {
        "v": FORMAT,
        "from": from_version,
        "to": to_version,
        "model": hardware_detect.board_model(),
        "rev4": hardware_detect.is_compute_module(),
        "camera": camera,
    }
    record.step(STEP_CHECK)
    return record


def settle(record: UpgradeReport, new_upgrade: bool = False) -> None:
    """Give `record` the result that the running system shows. Without
    `new_upgrade`, a record of the present boot stays as it is: its upgrade
    can still run. So does a system that the watchdog has not confirmed."""
    if record.result is not None:
        return
    same_boot = record.boot_id == _read_text(BOOT_ID_FILE)
    if same_boot and not new_upgrade:
        return
    running = utils.running_system_store_path()
    if same_boot:
        result = INTERRUPTED
    elif running is None:
        return
    elif utils.build_is_running(record.target):
        if running in _read_text(CONFIRMED_FILE).splitlines():
            result = OK
        elif new_upgrade:
            result = UNCONFIRMED
        else:
            return
    else:
        cause = _read_text(ROLLBACK_CAUSE_FILE)
        # The boot default changes before the last step, so a power cut there
        # can also start the new system.
        if cause or record.report.get("step") == STEP_REBOOT:
            result = ROLLED_BACK
            record.report["cause"] = cause or "unknown"
        else:
            result = INTERRUPTED
    # Not finish(): the time of the last step is not known here.
    record.add(result=result)


def _send(record: UpgradeReport, url: str) -> bool:
    """Send one report. Returns False when a later try can succeed."""
    report = dict(record.report)
    # Read now and not stored in the record: a user who deletes the nickname
    # also removes it from the reports that wait.
    if nickname := _setting("report_nickname"):
        report["nickname"] = nickname
    request = urllib.request.Request(
        url,
        data=json.dumps(report).encode(),
        headers={"content-type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=SEND_TIMEOUT):
            return True
    except urllib.error.HTTPError as exc:
        logger.warning("The server did not take an upgrade report: %s", exc)
        return exc.code in HTTP_REFUSED
    except (OSError, ValueError) as exc:
        logger.warning("Could not send an upgrade report: %s", exc)
        return False


def send_pending() -> bool:
    """Send the reports that have a result, oldest first, and delete them.
    Returns False when a report stays for a later try."""
    url = report_url()
    if url is None:
        return True
    for record in records():
        if record.result is None:
            continue
        if not _send(record, url):
            return False
        record.delete()
    return True


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    if not enabled():
        clear()
        return 0
    for record in records():
        settle(record)
    return 0 if send_pending() else 1


if __name__ == "__main__":
    raise SystemExit(main())
