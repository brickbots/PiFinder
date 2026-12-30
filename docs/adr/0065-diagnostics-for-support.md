# Diagnostics for support: a web download, QR photos or a QR video from the screen, and a debug switch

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
4. **The screen shows the summary as QR codes for photos, or a longer report as a QR video.** The user sends the photos or a video of 10 s, and the PiFinder team decodes them with `python -m PiFinder.diag_decode` (zxing-cpp, a dev dependency, and ffmpeg for a video). The phone only records. There is no decoder web page to keep.
   - The text is compressed with LZMA. A CRC32 finds a wrong result.
   - The data is cut into K pieces. Frame n < K holds piece n. Frame n >= K holds the XOR of a set of pieces that n selects (a random linear fountain code). The decoder solves the equations (Gaussian elimination over GF(2)), so any K independent frames give the data.
   - The photo pages are the frames 0 to K-1. The video is a loop of 80 frames at 8 frames each second, with each piece in it about twice, so a lost or blurred frame does no harm. A bar under the code fills once in each loop.
   - The bytes are Base45 (RFC 9285) in QR alphanumeric mode, at ECC M.
   - Each frame has a header: `PF1`, a bundle ID, K and the frame number.
   - Photos: one screen pixel is one module on the OLED (version 25, about 960 bytes for each page). The 320x240 LCD has smaller pixels, so it uses 2 pixels for each module (version 24, about 880 bytes). At most 6 pages. A longer report gets fewer log lines.
   - Video: a phone video has about 2 MP, not 12 MP, so the modules are bigger: 2 pixels on the OLED (version 10, 200 bytes for each frame on the 128 px screen, 430 bytes on the 176 px screen) and 3 pixels on the LCD (version 14, 340 bytes). The video carries 8 to 17 KB of compressed data. It has the summary with up to 200 warnings and errors, and up to 3000 of the last app log records.
   - The summary gives a traceback with its last line, the exception. A record that repeats in a row becomes one entry with a count.
   - The fill after the data is not zero bytes: qrcode 8.2 fails (`glog(0)`) on a block of only zero bits.
5. **One debug switch for all processes.** It is the file `/run/pifinder/pifinder-debug-logging`. `/run` is a RAM disk, so the switch is off again at the next boot. While it exists, all processes use `logconf_debug.json`.
6. **A changed log config applies at once.** Each process has a thread that checks every 2 seconds if its effective config changed (the switch, the preset, or the preset file). It then applies it again. The levels of the loggers that only the old config named go back to NOTSET, so the change from debug to default lowers them again. The presets stay for developers, under "Advanced" on the Logs page.
7. **The default level is WARNING.** The debug preset sends only errors to the journal, and it keeps `Server.Logs` at WARNING, so that the logs page does not show its own polls.

## Considered options

- **The PiFinder sends a mail.** Each device then needs a mail account and a password. Rejected.
- **An upload to a PiFinder server that gives a short code.** It needs a server, storage and rules for personal data. Not now. The zip download works with no server.
- **An animated QR code, decoded live by a web page on pifinder.eu.** It needs a decoder page with HTTPS and camera access, and the user needs the internet at that time. Rejected: a video file that the team decodes offline gives the same data with no page.
- **Repetition of the frames, with no fountain code.** Simpler, but a piece that the video loses in all its copies loses the report. The fountain code needs any K independent frames.
- **A video of the full zip.** About 6 MB is about 30,000 frames, more than an hour. Rejected.
- **One pixel for each module on the LCD.** About 2.2 KB for each page, but the LCD pixels are 0.13 mm, so the phone must be closer than 10 cm.
- **Live levels with all records sent to the log process, filtered there.** No thread in each process, but each process then sends all debug records through the queues. Too much load on a Pi.

## Measurements

- A simulated phone photo (pixel grid, blur, rotation, noise, JPEG 80) of the OLED page decodes at 3 camera pixels for each screen pixel. That is about 20 cm with a 12 MP phone camera. At 2 camera pixels, only sharp photos decode.
- A simulated phone video (1080p at 30 frames each second, pixel grid, rotation, blur, some shaky frames, frames that change during the exposure, H.264) decodes on all 3 screens. The OLED with 2-pixel modules reads 79 to 80 of 80 frames at 1.2 to 2 camera pixels for each screen pixel, which is about 15 to 25 cm. It also decodes at H.264 CRF 32, which is near the compression of a chat app. The LCD with 3-pixel modules reads 80 of 80 frames. With 1-pixel modules the OLED video fails, and with 2-pixel modules the LCD reads only 59 of 80.
- A 10 s phone video at 1080p is about 10 MB, which is the limit of Discord. The simulated videos are 1.5 to 3 MB.
- Log text compresses 3 to 50 times with LZMA. The summary of a dev run compressed 3.6 times (4.3 KB to 1.2 KB). 4000 lines of a repetitive dev log compressed 47 times (280 KB to 6 KB).
- The QR code of a video frame takes 10 to 18 ms on a PC. A Pi 4 is about 5 times slower, so the 80 frames take some seconds. The screen shows the text and the photo pages first.

## Tests

- `tests/test_diag_qr.py`: Base45 (RFC 9285 examples), the CRC, the pages in any order, a missing page, a video with lost frames, a frame of only fill, the layout of each screen, and a zxing-cpp read of each page and of the WiFi and Web Login codes (ADR 0055) on the 3 screens.
- `tests/test_ui_diagnostics.py`: the screen draws the pages and the video frames, zxing-cpp reads them, and the text is the report. One video loop with lost frames gives the report.
- `tests/test_diag_report.py`, `tests/test_server_diagnostics.py`, `tests/test_log_reload.py`.
- Not tested on a device: the photo and the video with a real phone, the time that the collector and the video frames need on a Pi 4, and the log volume at WARNING.
