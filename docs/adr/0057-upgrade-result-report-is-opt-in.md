# The upgrade result report is opt-in

The server logs show how many upgrades start (`POST /update-start` on the differ). They do not show how an upgrade ends: a failed download, a full disk and a rollback after the reboot occur on the device only. Without that number, a release that fails on some devices looks the same as a good release.

## Decision

- **A device reports its upgrades only when the user sets Settings > User Pref... > Reports to Upgrades.** The default is Off (`"reports": "off"` in `default_config.json`). The value is text, so a later version can add a level that sends more.
- **The choice shows what it does.** When the user selects Upgrades, a page shows what the device sends, when it sends it, and what it does not send. When the user selects Off, a message says that nothing is sent.
- **The report is automatic.** There is no button to send it. The runner sends the report of a failed upgrade at once. `pifinder-upgrade-report.service` sends the report of a good upgrade or a rollback after the reboot.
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
- **The report has no error text, no log, no location, no WiFi data and no device identifier.** The differ stores each report with its time and without the internet address. As with each download, the Caddy access log keeps the internet address for 30 days.
- **The differ accepts each JSON object up to 4 KB.** It stores the full object, so a new field needs no server change and no data is lost. It counts the results that it knows and counts each other result as `other`.
- **Each upgrade has one file in `/var/lib/pifinder/upgrade-reports/`.** The runner writes the file again at each step, so a power-off leaves the last step. The file also holds the store path of the target and the boot identifier. These two stay on the device. The device keeps the 20 newest files.
- **A file stays until the server takes the report.** A server that does not answer, or answers with an error such as 404 or 503, gets the report again later. The device deletes a report only when the server refuses its content (400 or 413).
- **The report code reads the consent from the config file of the user before it stores or sends a report.** With Reports set to Off, the next upgrade or the next start deletes the reports that wait.
- **A report that fails does not change the upgrade.** Each step of the report catches its own errors.

## Considered options

- **On by default, with an opt-out (rejected).** A device then sends data that the user did not ask for.
- **A button that sends a report (rejected).** Users who have no problem do not press it, so the count of good upgrades is wrong.
- **Find the result on the server (rejected).** The server sees the downloads, but not the activation, the reboot or the rollback.
- **Send the diagnostics record with this level (rejected).** A diagnostics record ([ADR 0038](0038-boot-watchdog-and-recovery.md)) has logs of the device, which can hold WiFi names and addresses. That needs a separate level and a separate consent.
- **A random number for each device (rejected).** It lets the server count devices, but it also connects the reports of one device. The count of results does not need it.

## Consequences

- The numbers come only from devices with Reports set to Upgrades, so they are a sample.
- A device that goes back to a system without `pifinder-upgrade-report.service` sends the report after a later upgrade.
- The differ needs the `/update-result` route (mrosseel/pifinder-server). Without it, the reports wait on the device.
