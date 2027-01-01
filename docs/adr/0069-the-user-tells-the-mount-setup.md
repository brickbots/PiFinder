# The user tells how the mount is set up

Status: accepted. Replaces [ADR 0066](0066-measure-the-mount-type.md). [ADR 0071](0071-one-mount-type-in-equipment.md) changes the name and the place of the setting: Mount setup is **Mount Type**.

Many mounts can stand in alt-az or in equatorial setup. The driver, the pointing model and the direction keys need the correct one. INDI does not always know it. The EQMod driver always calculates for an equatorial mount and reports no type. INDI has a second driver for the same SkyWatcher mounts in alt-az setup. Other drivers report a wrong type.

ADR 0066 measured the type from the plate solves. A tester had a Wave 150i in alt-az setup with the EQMod driver. The measurement corrected only the calculation in PiFinder. The driver still turned the axes for an equatorial mount, the gotos went away from the target, and the telescope pointed below the horizon.

## Decision

- **PiFinder asks.** After the user selects a mount, PiFinder asks for the **Mount setup**: Alt/Az or Equatorial (`mount_control_setup`). There is no default. PiFinder does not connect the mount without an answer. The question is the same for each mount, so there is no list of mounts to keep.
- **The answer is the only source of the type** (`is_altaz`). The driver only tells a fork from a German mount.
- **The answer selects the driver** for the SkyWatcher family (`indi_drivers.model_for_setup`), because only this family has one driver for each setup. Without an installed driver for the setup, PiFinder does not connect.
- **The pointing model and the learned directions are stored for each setup.**
- **A wrong answer stops the mount** (`GotoGuard`). A goto that ends more than 10° from its target, or a refine round that ends more than 1° farther away than the one before, stops the refine or the build and shows the distance and "Mount setup OK?". The first goto after a connect can end far away, because the zero points of the mount are not known. After a stop, the next goto is a first goto again.

## Result

In four recorded nights of an AZ-GTi with 125 gotos, the stop had no false alarm. The largest distance was 3.5°. With the recording of the Wave 150i, the rule finds the wrong gotos.

The limit of a refine round is 1° because a small error corrects itself. A tester adjusted the eyepiece, and the telescope moved 13'. That needs no message.

## Limit

PiFinder does not change the type inside a mount that can change it, for example an AM5. The user does that on the mount.
