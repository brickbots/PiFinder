# PiFinder measures the mount type from the plate solves

Status: superseded by [ADR 0069](0069-the-user-tells-the-mount-setup.md)

The point model (ADR 0060) needs the type of the mount: its errors fit a small set of terms only in the frame of its own axes. The driver reports the type. Some drivers report a wrong one, or none. A tester had an OnStep mount in alt-az mode that the driver reported as equatorial. The point model started again 12 times in one night. A list of drivers and names does not cover each mount.

## Decision

`KindFinder` (`mount_client/mount_kind.py`) gives each plate solve of the point model to one model for each kind:

- **alt-az**
- **equatorial**, with the pier side when the driver reports it
- **equatorial with a flip**: a German mount turns its telescope to the other side of the pier, and the cone error then changes its sign. When the driver reports no pier side, this model calculates the side from the hour angle.

Each model predicts the next point before it learns from it.

- **The score** of a kind is the sum of the log densities of its predictions. A model that is not sure gets a low score for a wide prediction, so more terms or a wrong start do not help a kind.
- **A kind is clear** when its score is 12 larger, after at least 3 points. The flip needs 12 more than the plain equatorial kind.
- **One wrong plate solve does not decide**: one prediction costs 4 at most.
- **The result can change.** A kind stays at most 36 behind. When the points go against a clear kind, the search starts again without the earlier points.
- **The measured type wins over the driver.** Until it is clear, PiFinder uses the type of the driver. When the type changes, PiFinder makes the model again from the last points of this setup, up to 12.
- **It is stored with the model.** It ends when the driver reports another type than at the measurement, because the user can put a mount in another mode. With Point model at Off or Mount, the driver tells the type.
- A point nearer than 5° to a pole of one of the frames does not count.

## Result

In a simulation with usual errors (tilt 0.9°, cone 0.5°), the type was clear after 5 to 9 gotos, and no result was wrong. With very small errors it stays open, and a model of each type then gives good gotos. In the recording of the tester, alt-az was clear at point 9.

The three models need about 9 ms for each point on a desktop computer, and some kilobytes of memory. A point comes only at the end of a goto.

## Limit

A German mount without a reported pier side can track past the meridian without a flip. The flip kind then has the wrong side until the next goto.
