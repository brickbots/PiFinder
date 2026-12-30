# The movement of the mount gives the position during a goto

Status: accepted

Between two plate solves, the IMU gives the position. The IMU (BNO055, IMUPLUS mode) loses a steady turn. In recordings of an AZ-GTi, its turn rate fell to zero in about 10 seconds while the mount still turned. After the stop it reported a turn in the opposite direction, for about 3 seconds after the mount reported the stop. The raw gyroscope values show the same, so a different calculation from them does not help. The probable cause is the automatic zero correction of the sensor. The data sheet says that it cannot be switched off in a fusion mode.

## Decision

`MountDeadReckoning` (`pointing_model/mount_dead_reckoning.py`) gives the position while a motor turns the telescope. The integrator uses it in place of the IMU.

- **The position** is the last estimate plus the movement that the mount reports since then. The movement is a turn around the axes of the mount: azimuth and altitude, or RA and Dec. So it also gives the roll. An alt-az mount needs a location and a time.
- **The mount turns** when its status says so (goto, step, held arrow), or when its position changes by more than 0.1° per second.
- **After the stop** the mount stays in use for 5 seconds. The IMU then starts again from the estimate at that moment.
- **A plate solve** always replaces the estimate. The movement counts from the time of its frame.
- **While the mount stands still**, the IMU works as without a mount, and sees a push by hand. The next goto starts from that estimate.
- **A sync** changes the position of the mount without a movement, and does not count.
- **The IMU stays in use** without a connected mount, without a time, with an alt-az mount without a location, and when a moving mount gives no new position for 3 seconds.
- A replay and the sky simulator do not use the mount.

## Result

Four recordings of one AZ-GTi, the error before the first plate solve after a move:

| Move | Moves | IMU: typical / largest | Mount: typical / largest |
|---|---|---|---|
| 30° or more | 12 | 24° / 68° | 2.7° / 5.1° |
| 2° to 30° | 18 | 0.6° / 7.5° | 0.6° / 2.4° |

The recordings have no location. The test calculated it from the IMU and the plate solves. A location that is 2° to 3° off changes the typical error by less than 0.4°.

The rest of the error comes from the mount: its own position was 2° to 6° off the sky, and this difference changed during a long move.

## Alternatives

- **The absolute position of the mount.** It needs a sync, and its error stays.
- **The offset of each mount axis in place of one turn.** 2.4° in place of 2.8° typical, with the same largest error. Not worth a second method.
- **The BNO055 without fusion.** This can correct the IMU itself, also for a push by hand. It needs a measurement on the device first.
