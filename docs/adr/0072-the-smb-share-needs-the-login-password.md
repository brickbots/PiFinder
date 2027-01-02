# The SMB share needs the login password

Every client logs in to the SMB share as `pifinder` with the login password. There is no guest access.

## Context

The share let everybody on the network read, change and delete `PiFinder_data` without a password. Windows 11 24H2 refuses a guest login and asks for no password, so these users had no access at all (brickbots/PiFinder#687). Users also report that the Files app on iOS opens the share as read-only.

Samba cannot check a password against `/etc/shadow`. It needs its own copy, in a different hash, and only the text of the password can make that copy.

## Decision

1. **One login for all systems:** `pifinder` and the login password, as for SSH and the web interface. An unknown user gets an error, so the client asks for a name and a password.
2. **Each way to set the password also sets the share password.** The web interface uses `pifinder-set-password`, which sets both. A boot service does it for the random password of a new SD image, and for the old default `solveit`.
3. **An old password never stays valid on the share.** A marker holds a checksum of the login hash that the share password belongs to. When `/etc/shadow` changes and the device does not know the new password, the share loses its login. This occurs after `passwd` over SSH.
4. **A web login repairs the share.** It is the only moment when the device sees a password that the user set. The app then gives it to the share.
5. **The share is called `shared`,** as in software 2.x. `PiFinder_data`, the name in software 3.0 and 3.1, still works and is hidden.
6. **The Apple extensions are on** (`fruit`, `streams_xattr`). macOS and iOS store their extra data with the file, and not in `._` files.

## Considered options

- **Keep guest access and add a login (rejected).** Everybody on the network keeps full access. Windows 11 still shows an error and no password prompt.
- **A read-only guest (rejected).** The logs and the configuration contain the location of the user. Windows 11 refuses it too.
- **A separate password for the share (rejected).** The user must then remember one more password.

## Consequences

- After the update, each client asks for the password once. A saved guest connection stops.
- A user who set their own password before the update must log in to the web interface once.
- A client that is connected while the password changes keeps its connection until it disconnects.

## Tests

The VM test `file-share` tests the login, signing and encryption, and each way to change the password. iOS, Android, macOS and Windows clients need a test by hand.
