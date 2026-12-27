# Telemetry goes to a server through rsyslog

A telemetry recording is on the SD card of the PiFinder. A developer must copy each session by hand. The recording also adds writes to the card.

## Decision

- **The setting Telemetry > Save to has the values SD card (default), Server and Both.** With Server, no line goes to the card while the server can be reached.
- **The server is a computer of the developer.** The Tools page of the web interface has its address. There is no default. Without an address the recording goes to the card.
- **PiFinder gives each line to a local rsyslog, and rsyslog sends it with syslog over TCP.** The code for the queues and the retries is thus standard software. `nixos/telemetry-server.nix` is the receiver.
- **The lines wait in memory.** rsyslog writes them to the card only when the memory queue has 50,000 lines, or when it stops with lines in the queue. A power cut loses the lines in memory.
- **The server gets one file for each session: `<device>/<session>/session.jsonl`.** It is the same file as on the card, so the replay and the analysis tools read it.
- **There is no encryption and no certificate.** The computer is on the same network, or on a VPN. A certificate is work for each user.
- **rsyslog runs only during a recording that goes to a server.** PiFinder starts and stops the systemd service. At a shutdown, systemd stops PiFinder first and rsyslog after it, with a limit of 5 seconds.
- **Images go in parts of 30 kB, as text lines, to `images.jsonl` of the session.** rsyslog has a separate queue for them, so they do not delay the other lines. `python -m PiFinder.telemetry_remote <session directory>` makes PNG files of them. The camera process writes an image to `/tmp`, which is in memory, when nothing goes to the card.
- **The location file is not sent.** The sky position and the time in a recording still show roughly where the PiFinder is. The altitude and azimuth of a target are not in the recording, because they show it exactly.

## Considered options

- **Write to the card and let rsyslog follow the file (rejected).** It loses less data after a power cut, but each line goes to the card.
- **`systemd-journal-upload` (rejected).** It sends only the system journal, and it has no queue of its own, and no images.
- **An upload of the full session to S3 (rejected).** It needs our own code on the device and on the server.

## Consequences

- Lines that wait on the card go to the server during the next recording that goes to a server.
- Anyone on the network can read the data and send data to the server. Do not open the port of the server to the internet.
- After a change of the address, the lines that still wait go to the new server.
- The server can get a line two times after a lost connection. A tool must drop equal lines.
