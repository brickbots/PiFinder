# One Mount Type, in Equipment > Mount

Status: accepted. Changes the setting of [ADR 0069](0069-the-user-tells-the-mount-setup.md).

PiFinder had three settings for the same fact, Alt/Az or Equatorial: one for the Push-To numbers (Settings), one for the mount (Experimental > Mount Control), and one in each telescope, which nothing used. A tester saw two of them and did not know which one to set. One telescope stands in one way, so the correct answer is always the same.

## Decision

- **One setting, `mount_type`.** The Push-To numbers, the driver and the gotos use it. A change applies at once, without a restart.
- **Equipment has three separate parts: Telescope, Eyepiece and Mount.** The telescope and the eyepiece give the magnification and the field of view. The mount does not change when the user selects another telescope.
- **Mount Type is the first line of the Mount menu, Mount Control is the second.** The other lines have no effect while Mount Control is off. They are dark and tell the user to turn it on.
- **The name is Mount Control, not Motors.** A mount can have motors while the user drives it with its own hand controller. The switch tells only if PiFinder drives the mount.
- **PiFinder still asks.** Alt/Az is the default for Push-To, so the value is not proof that the user selected it. `mount_type_answered` is true after the user selects a type, and false after the user selects another mount. Without an answer PiFinder does not connect, and the menu shows no check mark.

## Old settings

`Config` reads `mount_control_setup` of an older file. An answer for the mount becomes the Mount Type. Without an answer the Push-To type stays. The next save removes the old key, so an older version asks again.

The `mount_type` of a telescope stays in the file, because an older version cannot load a telescope without it. The web form does not show it.

## Not done

There is no list of saved mounts on the PiFinder. The presets of the web page do that.
