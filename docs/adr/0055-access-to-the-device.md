# Each new device has its own passwords, and an update never changes them

A new SD image makes a random WiFi passphrase and a random login password at the first boot, and only the screen of the PiFinder shows them. Until now, the access point was open and every device had the login password `solveit`.

## Context

The login password is the password of the `pifinder` user. It opens the web interface, SSH and sudo. On a WiFi network with other people, anybody who knows the PiFinder knew it.

In the EU, the Radio Equipment Directive has cybersecurity rules for radio equipment that can use the internet (Delegated Regulation (EU) 2022/30, from 1 August 2025; the Cyber Resilience Act replaces it on 11 December 2027). EN 18031-1 is the harmonised standard for them. These requirements apply here:

- **AUM-5-1:** a factory default password is unique for each device and strong, or the user must change it before or on the first use.
- **AUM-6:** authentication resists password guessing.
- **Restriction in Decision (EU) 2025/138:** the standard gives no presumption of conformity if the user can choose to have no password.

This is our reading of the standard, not a legal assessment. The person who sells the devices in the EU must confirm it.

## Decision

1. **The first boot makes the passwords.** Every copy of an SD image is the same, so the image cannot contain them. The passphrase has 16 random characters (79 bits) and the login password has 12 (59 bits), without characters that look the same.
2. **A marker file starts this, once.** The lean and the full SD image contain `ap-provision` and `password-provision` in `/var/lib/pifinder`. Each service saves its value, applies it, and then deletes its marker. After a power loss, the next boot uses the same value.
3. **An update or a migration changes nothing.** There is no marker, so an open access point stays open and `solveit` stays. The `pifinder-migration` image has no marker either: it has no screen that shows the values.
4. **The values are not in `PiFinder_data`,** because that folder is a guest Samba share. They are in `/var/lib/pifinder/ap` and `/var/lib/pifinder/login`, for the `pifinder` user only. The names of the device are not secret, but they are also not in `PiFinder_data`: the AP name is in `/var/lib/pifinder/ap/name` and the hostname in `/var/lib/pifinder/host/name`. A boot service reads them as root, and a guest could replace a file in the share with a link to a root file, for example `/etc/shadow`. The service would then send its first line over the air as the WiFi name or the hostname. Older versions, and the Pi OS migration of software 2.6.x, write `PiFinder_data/hostname` and `PiFinder_data/ap_name`. A boot service that runs as the `pifinder` user moves these files once and does not follow a link. The user backup has the user files of `PiFinder_data`, the two names, the WiFi country and the data pack selection. A restore writes only these user files, and applies the other settings through the checks of the Network page. The web interface makes the backup and reads an upload in memory, so neither touches the share. The web download also has the AP passphrase and the saved WiFi networks with their passwords, because the user logged in for it. The Tools page tells the user to keep the file in a safe place. **Tools > Backup** on the PiFinder writes the backup to the share, because the PiFinder has no other way to give it to the user. That backup has no WiFi passwords, and the PiFinder says so when it writes it. No backup has the login password: the device keeps only its hash.
5. **Only the display shows the values.** The web interface shows the PiFinder screen without a login, and screenshots go to the guest share. A module with `private_screen = True` is replaced there by a notice. Each new screen that shows a secret must set it.
6. **The web interface cannot remove the WiFi password.** It can only change it, and it does not show the current one.
7. **The login page limits guessing for each client address.** After 5 incorrect passwords, the wait starts at 15 seconds and doubles up to 5 minutes.
8. **A QR code on the display logs a phone in to the web interface.** Web Login shows `http://<address>/login?code=<code>`. The code has 96 random bits, and it is valid for 3 minutes. The screen makes a new code while it is open. The code is not the password, so the browser history keeps nothing of use. A code works more than once until it expires, because some phones open a link to make a preview. The QR code also works after the user sets their own password: a person at the display is trusted (decision 5). A web session gives no SSH or sudo access.
9. **An ethernet cable is the recovery for a lost WiFi password.** The Network page then sets a new one. It needs the login password. If both are lost and the display does not work, write the SD card again.

## Considered options

- **Tokens in the SSID, as in brickbots/PiFinder#311 and the draft in #634 (rejected for NixOS).** The name `PiFinder-CHANGEME-ENCRYPTME` is its own marker in `hostapd.conf`. On NixOS, each activation writes the access point profile again, so the profile cannot hold that state. A marker file also works for the login password.
- **Make the user change `solveit` at the first login (rejected).** The standard permits it, but until that login everybody has access, also over SSH.
- **One password for WiFi and login (rejected).** Everybody who gets the WiFi password, for example to use SkySafari, would also get sudo.
- **Set new passwords on devices in use (rejected).** It breaks the saved WiFi connection and the login of each user without a warning.
- **One limit for all clients together (rejected).** An attacker could then lock out the owner.
- **The password in the Web Login QR code (rejected).** It would go into the browser history, and it is also the SSH and sudo password.
- **A code that works only once (rejected).** A link preview on the phone can use it before the browser opens it.
- **The PiFinder camera reads a WiFi QR code from the phone, as a GoPro does (rejected).** The lens is 16 mm f/2, focused at infinity. The blur of a near object is f / (N × module size) = 16 / (2 × 1.67 mm) = 4.8 modules at all distances. A decoder needs less than about 0.5 module.

## Open gaps

These are known, and this decision does not close them:

- **Devices in use** can still have an open access point and `solveit`. Nothing asks the user to change them.
- **HTTP (SCM-1).** The web interface has no encryption of its own. On our access point, WPA2 protects the traffic over the air. On another network, people on that network can possibly read the login password. A possible solution is a public certificate for each device, with HTTP as the fallback without internet.
- **Samba (ACM-1, GEC-2).** A guest on the network can read and write `PiFinder_data`.
- **SSH and Samba are always on (GEC-3).** The user cannot turn them off in the PiFinder menus or in the web interface.
- **Access without a login.** SkySafari (port 4030) and the read-only `/api` endpoints need no password. `/api/location` gives the location of the user. EN 18031-2 is about personal data, and we did not read it yet.
- **SSH** has the limits of OpenSSH only.
- **Password strength.** An assessor can ask for more than 12 characters for the login password.

## Tests

- VM tests `ap-security` and `first-password`: a boot with and without the marker, a later boot, a power loss (login password only), and a client that connects with the correct and with a wrong passphrase.
- `sd-image-e2e` checks the values on a complete image.
- `test_web_login.py` checks that a private screen does not go to the web interface or to a file, and that the screen keeps a valid code.
- `test_login_code.py` checks the code and the login with it.
