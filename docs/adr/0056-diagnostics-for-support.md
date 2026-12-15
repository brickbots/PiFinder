# Diagnostics for support: a web download, QR photos from the screen, and a debug switch

A user with a faulty PiFinder can send its diagnostics in each state: with the web interface, with only the screen, or with only the SD card. Debug logging starts and stops with one switch, with no restart.

## Context

A support request often starts with "it does not work" and no data. The data that helps is in places a user cannot find: the app log, the journal of the system services, the kernel log and the diagnostics records (ADR 0038).

The PiFinder can be in different states:

- The software runs and the web interface works. The network can have no internet: the phone is on the WiFi of the PiFinder.
- The screen is broken. The web interface still works.
- The WiFi does not work, or the phone cannot connect. The screen still works.
- Nothing starts. Only the SD card is left (ADR 0038 covers this).

The log level was a preset in the data folder. A change restarted the app, and the preset stayed after each reboot. A user who switched on debug and forgot it filled the SD card with up to 300 MB of logs. The default level was ERROR, so the warnings were not in the log.

## Decision

1. **One collector, `diag_report.py`.** It makes a short summary (version, system, hardware, network, failed services, records, and the last warnings and errors of the app log and the journal), and a zip with the summary, the app logs, the journal of this boot and the boot before, the kernel log, the system state, the records and the config. It runs as the `pifinder` user, which is in the `systemd-journal` group. Each command has a time limit.
2. **No secrets in the zip.** It collects no NetworkManager profiles and no password files. The positions in `config.json` are rounded to 1 degree. The logs can contain a position, and the web page says so.
3. **The web interface downloads the zip** from the Tools page (`/diagnostics/download`). The user sends it by email or on Discord. `/logs/download` gives the same file. The zip is a nameless temporary file in the data folder, because `/tmp` is a 200 MB RAM disk on the device.
4. **The screen shows the summary as QR codes for a photo.** The user sends the photos, and the PiFinder team decodes them with `python -m PiFinder.diag_decode` (zxing-cpp, a dev dependency). There is no decoder web page to keep.
   - The text is compressed with LZMA. A CRC32 finds a missing or wrong page.
   - The bytes are Base45 (RFC 9285) in QR alphanumeric mode, at ECC M.
   - Each page has a header: `PF1`, a bundle ID, the page index and the page count.
   - One screen pixel is one module on the OLED (version 25, about 960 bytes for each page). The 320x240 LCD has smaller pixels, so it uses 2 pixels for each module (version 24, about 880 bytes).
   - At most 6 pages. A longer report gets fewer log lines.
5. **One debug switch for all processes.** It is the file `/run/pifinder/pifinder-debug-logging`. `/run` is a RAM disk, so the switch is off again at the next boot. While it exists, all processes use `logconf_debug.json`.
6. **A changed log config applies at once.** Each process has a thread that checks every 2 seconds if its effective config changed (the switch, the preset, or the preset file). It then applies it again. The levels of the loggers that only the old config named go back to NOTSET, so the change from debug to default lowers them again. The presets stay for developers, under "Advanced" on the Logs page.
7. **The default level is WARNING.** The debug preset sends only errors to the journal, and it keeps `Server.Logs` at WARNING, so that the logs page does not show its own polls.

## Considered options

- **The PiFinder sends a mail.** Each device then needs a mail account and a password. Rejected.
- **An upload to a PiFinder server that gives a short code.** It needs a server, storage and rules for personal data. Not now. The zip download works with no server.
- **An animated QR code with a fountain code, decoded by a web page on pifinder.eu.** It moves more data, but it needs a decoder page with HTTPS and a camera. A photo of a few pages carries the summary, which is the data that helps most.
- **One pixel for each module on the LCD.** About 2.2 KB for each page, but the LCD pixels are 0.13 mm, so the phone must be closer than 10 cm.
- **Live levels with all records sent to the log process, filtered there.** No thread in each process, but each process then sends all debug records through the queues. Too much load on a Pi.

## Measurements

- A simulated phone photo (pixel grid, blur, rotation, noise, JPEG 80) of the OLED page decodes at 3 camera pixels for each screen pixel. That is about 20 cm with a 12 MP phone camera. At 2 camera pixels, only sharp photos decode.
- Log text compresses 5 to 20 times with LZMA, so one page holds about 5 to 15 KB of text.

## Tests

- `tests/test_diag_qr.py`: Base45 (RFC 9285 examples), the CRC, the pages in any order, a missing page, the layout of each screen, and a zxing-cpp read of each page and of the WiFi and Web Login codes (ADR 0055) on the 3 screens.
- `tests/test_ui_diagnostics.py`: the screen draws the pages, zxing-cpp reads them, and the text is the report.
- `tests/test_diag_report.py`, `tests/test_server_diagnostics.py`, `tests/test_log_reload.py`.
- Not tested on a device: the photo with a real phone, the time that the collector needs on a Pi 4, and the log volume at WARNING.
