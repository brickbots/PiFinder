# The upgrade result report is opt-in

The server logs show how many upgrades start (`POST /update-start` on the differ). They do not show how an upgrade ends: a failed download, a full disk and a rollback after the reboot occur on the device only. Without that number, a release that fails on some devices looks the same as a good release.

## Decision

- **A device reports the result of an upgrade only when the user sets Settings > User Pref... > Upd Report to On.** The default is Off (`upgrade_report` in `default_config.json`).
- **A report is one `POST /update-result` to the differ** (`PIFINDER_DELTA_URL`) with three fields: `from` (the version before the upgrade), `to` (the target version) and `result`. A version has only the characters `A-Z a-z 0-9 . _ + -` and at most 64 of them, the same form as in the `User-Agent`.
- **`result` has four values:**

  | Value | Meaning | Found by |
  |---|---|---|
  | `ok` | The new system runs and the boot watchdog confirmed it. | `pifinder-upgrade-report.service`, after the reboot |
  | `rolled-back` | The new system did not become the confirmed system: the watchdog or U-Boot went back to the old one ([ADR 0038](0038-boot-watchdog-and-recovery.md)). | `pifinder-upgrade-report.service`, after the reboot |
  | `failed` | The upgrade stopped before the reboot. | The upgrade runner |
  | `no-space` | The upgrade stopped before the reboot because the disk was full. | The upgrade runner |

- **No report for a build that the device cannot get.** A build that is gone from the cache, or a cache that the device cannot reach, is not a result of the device.
- **The report has no device identifier,** and the differ does not store one. The differ adds one to a counter for each result and writes one log line with the three fields. As with each download, the server sees the internet address of the device, and the Caddy access log keeps it for 30 days.
- **The app gives the opt-in to the upgrade in the selection file** (`report` in `/run/pifinder/upgrade-selection.json`). The upgrade runs as root and does not read the config file of the user.
- **The pending report is a file,** `/var/lib/pifinder/upgrade-report.json`. It holds the two versions, the store path of the target and, when known, the result. The store path stays on the device. `pifinder-upgrade-report.service` starts only when the file is there. The file stays until the server answers, so a device without a network sends the report at a later boot. A new upgrade replaces or deletes it.
- **A report that fails does not change the upgrade.** Each step of the report catches its own errors.

## Considered options

- **On by default, with an opt-out (rejected).** A device then sends data that the user did not ask for.
- **Find the result on the server (rejected).** The server sees the downloads, but not the activation, the reboot or the rollback.
- **Send the diagnostics record (rejected).** A diagnostics record ([ADR 0038](0038-boot-watchdog-and-recovery.md)) has logs of the device. A count needs only the result.
- **A random number for each device (rejected).** It lets the server count devices, but it also connects the reports of one device. The count of results does not need it.

## Consequences

- The numbers come only from devices with the option set to On, so they are a sample.
- A device that goes back to a system without `pifinder-upgrade-report.service` sends the `rolled-back` report after a later upgrade.
- The differ needs the `/update-result` route (mrosseel/pifinder-server). An older differ answers 404, and the device then deletes the report.
