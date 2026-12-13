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
4. **The values are not in `PiFinder_data`,** because that folder is a guest Samba share. They are in `/var/lib/pifinder/ap` and `/var/lib/pifinder/login`, for the `pifinder` user only.
5. **Only the display shows the values.** The web interface shows the PiFinder screen without a login, and screenshots go to the guest share. A module with `private_screen = True` is replaced there by a notice. Each new screen that shows a secret must set it.
6. **The web interface cannot remove the WiFi password.** It can only change it, and it does not show the current one.
7. **The login page limits guessing for each client address.** After 5 incorrect passwords, the wait starts at 15 seconds and doubles up to 5 minutes.
8. **An ethernet cable is the recovery for a lost WiFi password.** The Network page then sets a new one. It needs the login password. If both are lost and the display does not work, write the SD card again.

## Considered options

- **Tokens in the SSID, as in brickbots/PiFinder#311 and the draft in #634 (rejected for NixOS).** The name `PiFinder-CHANGEME-ENCRYPTME` is its own marker in `hostapd.conf`. On NixOS, each activation writes the access point profile again, so the profile cannot hold that state. A marker file also works for the login password.
- **Make the user change `solveit` at the first login (rejected).** The standard permits it, but until that login everybody has access, also over SSH.
- **One password for WiFi and login (rejected).** Everybody who gets the WiFi password, for example to use SkySafari, would also get sudo.
- **Set new passwords on devices in use (rejected).** It breaks the saved WiFi connection and the login of each user without a warning.
- **One limit for all clients together (rejected).** An attacker could then lock out the owner.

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
- `test_web_password.py` checks that a private screen does not go to the web interface or to a file.
