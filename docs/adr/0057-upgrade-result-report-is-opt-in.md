# The upgrade result report is opt-in

The server logs show how many upgrades start (`POST /update-start` on the differ). They do not show how an upgrade ends: a failed download, a full disk and a rollback after the reboot occur on the device only. Without that number, a release that fails on some devices looks the same as a good release.

## Decision

- **A device reports its upgrades only when the user sets Settings > User Pref... > Reports to Upgrades or Full.** The default is Off (`"reports": "off"` in `default_config.json`). Upgrades sends the report below. Full also sends the diagnostics record of an upgrade that went wrong.
- **The choice shows what it does.** When the user selects Upgrades or Full, a page shows what the device sends, when it sends it, and what it does not send. When the user selects Off, a message says that nothing is sent.
- **The report is automatic.** There is no button to send it. `pifinder-upgrade-report.service` sends it. The runner starts this service when an upgrade fails, and does not wait for it: the user can then start the upgrade again at once. The service also starts at each boot, for a good upgrade or a rollback.
- **A report is one `POST /update-result` to the differ** (`PIFINDER_DELTA_URL`) with a JSON object:

  | Field | Content |
  |---|---|
  | `v` | The format number, now 1 |
  | `from`, `to` | The version before the upgrade and the target version: only the characters `A-Z a-z 0-9 . _ + -`, at most 64 |
  | `model`, `rev4`, `camera` | The Raspberry Pi model, whether the board is a rev4, and the selected camera |
  | `step` | The last step that started: `check`, `space`, `patch`, `download`, `activate` or `reboot` |
  | `seconds` | The time of each step that ended |
  | `new_bytes`, `patched_bytes` | The size of the files that the device needed, and the part that patches gave |
  | `result` | See the next table |
  | `cause` | Only for `rolled-back`: `trial`, `boot counter` or `recovery` from the boot watchdog, or `unknown` |
  | `nickname` | Only when the user set one: a name of at most 12 characters |
  | `diagnostics` | Only with Full: the SHA-256 of the diagnostics record that the server took |

- **`result` has eight values:**

  | Value | Meaning |
  |---|---|
  | `ok` | The new system runs and the boot watchdog confirmed it. |
  | `rolled-back` | The watchdog or U-Boot went back to the old system ([ADR 0038](0038-boot-watchdog-and-recovery.md)). |
  | `failed` | A step before the reboot failed. |
  | `no-space` | The disk was full. |
  | `unavailable` | The caches do not have the build. |
  | `unreachable` | The device could not reach the caches. |
  | `interrupted` | The upgrade stopped before the switch to the new system, for example because the power went off. |
  | `unconfirmed` | The new system ran, and the next upgrade started before the watchdog confirmed it. |

- **The user can add a nickname (Reports > Nickname).** It is empty by default, and the report then has no such field. With a nickname, the project can see which reports are from a tester who asks for help. The device adds the nickname when it sends the report, so a deleted nickname is not in a report that waits. The nickname connects the reports of one user. The user chooses that. The server does not check who uses a name.
- **The report itself has no error text, no log, no location, no WiFi data and no device identifier.** The differ stores each report with its time and without the internet address. As with each download, the Caddy access log keeps the internet address for 30 days.
- **Full sends the diagnostics record only for `failed`, `no-space` and `rolled-back`.** This is the text file of [ADR 0038](0038-boot-watchdog-and-recovery.md), at most 1 MiB, with the error and the end of the system journal. It shows why an upgrade went wrong. The report shows only that it did.
- **A diagnostics record has private data, and the page of Full says so.** The journal can contain WiFi names, network addresses and device names. The WiFi passwords and the location are not in it. A record of a build that is older than `location_log.py` can contain the location.
- **The device sends the diagnostics record first, with `POST /update-diagnostics`, and then the report.** The differ stores the record under its SHA-256, so a record that the device sends again is still one file. When the differ refuses the record, or the device does not have it any more, the report goes without it.
- **The upgrade finds its own diagnostics record by name.** `pifinder-diagnostics` gives each record a later name than all the others, also when the clock is wrong. The report file holds the newest name at the start of the upgrade. The newest record after it, of an event that explains the result, belongs to this upgrade.
- **The device reads the level when it sends.** After a change from Full to Upgrades, the reports that wait go without a diagnostics record.
- **The differ keeps a diagnostics record for 90 days, and at most 256 MiB in total.** Over that size, it deletes the oldest ones. No route gives a record out.
- **The differ accepts each JSON object up to 4 KB.** It stores the full object, so a new field needs no server change and no data is lost. It counts the results that it knows and counts each other result as `other`.
- **Each upgrade has one file in `/var/lib/pifinder/upgrade-reports/`.** The runner writes the file again at each step, so a power-off leaves the last step. The file also holds the store path of the target, the boot identifier and the names of the diagnostics records. These stay on the device. The device keeps the 20 newest files.
- **A file stays until the server takes the report.** A server that does not answer, or answers with an error such as 404 or 503, gets the report again later. The device deletes a report only when the server refuses its content (400 or 413).
- **The report code reads the consent from the config file of the user before it stores or sends a report.** With Reports set to Off, the next upgrade or the next start deletes the reports that wait.
- **A report that fails does not change the upgrade.** Each step of the report catches its own errors.

## Considered options

- **On by default, with an opt-out (rejected).** A device then sends data that the user did not ask for.
- **A button that sends a report (rejected).** Users who have no problem do not press it, so the count of good upgrades is wrong.
- **Find the result on the server (rejected).** The server sees the downloads, but not the activation, the reboot or the rollback.
- **Send the diagnostics record with Upgrades (rejected).** Its logs hold private data. That needs a separate level and a separate consent.
- **Send the logs after each upgrade (rejected).** The logs of a good upgrade have no use for this purpose, and they hold the same private data.
- **A random number for each device (rejected).** It lets the server count devices, but it also connects the reports of one device. The count of results does not need it.

## Consequences

- The numbers come only from devices with Reports set to Upgrades or Full, so they are a sample.
- A device that goes back to a system without `pifinder-upgrade-report.service` sends the report after a later upgrade.
- The differ needs the `/update-result` and `/update-diagnostics` routes (mrosseel/pifinder-server). Without them, the reports wait on the device.
