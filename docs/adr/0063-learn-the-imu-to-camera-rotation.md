# PiFinder learns the rotation from the IMU to the camera

Status: accepted

Between two plate solves, the IMU gives the position. This needs the rotation from the IMU to the camera. A fixed rotation for each screen direction differs by some degrees from the real one, so the position is wrong after a push of the telescope, until the next solve. In recordings of two devices, one device was 4° off in each of five nights.

## Decision

`ImuCameraAngle` (`pointing_model/imu_camera_angle.py`) learns the rotation from the plate solves. The integrator gives it each solve, and uses its rotation from that solve on.

- **A push** is one place where the telescope stands still, and then another one, more than 2° away and less than 60 s later. A solve during a move does not count: the exposure and the IMU sample are not at the same time.
- **The fit** is a robust least-squares fit with a pull to the fixed rotation. A bad push has little weight. The fit goes to the nearest solution, so it has two starts: the fixed rotation, and the direct solution (SVD), which needs no start value and finds errors up to 180°. The result with the least loss counts. The pull is weak for a large correction. Before, the fit had only the first start and a constant pull, and it failed from an error of about 45°.
- **The pushes in the fit** are 60 at most. When there are more, PiFinder drops the push that tells the least, and not the oldest one. The last 10 always stay. A big push tells more than a small one. An old push counts less, but only as far as later pushes tell as much, so many small pushes do not replace the big ones.
- **The proof.** The correction predicts each push before it learns from it. The gain is the error with the fixed rotation minus the error with the correction, over the last 30 pushes (at least 5).
- **The blend.** PiFinder starts with the fixed rotation and adds a part of the correction, from 0 to 1. The part follows the proof: it starts when the mean gain is 1.5 times its uncertainty, and is complete at 3 times. It grows by 0.1 for each push at most.
- **The stop.** The part goes to 0 at once when the last four pushes together show no gain, or when the large errors (80th percentile) grew.
- **The setting is the truth.** The fixed rotation comes from **PiFinder Type**. PiFinder corrects up to 10° from it. A larger error means a wrong type or a camera that was tilted: PiFinder keeps the fixed rotation and shows **Camera angle 25° off, Check PiFinder Type**, once for each start, after 5 pushes. The fit gives the number in the message, but does not decide about it: with pushes around one axis, many rotations fit. The angle between the turn of the camera and the turn of the IMU is never larger than the error, so its median over the last 10 pushes gives a safe lower limit.
- **A camera that turned.** When the last 6 pushes fit their own correction clearly better than the correction of the older pushes, PiFinder drops the older ones and goes back to the fixed rotation. The new correction must prove itself again.
- **A push with a wrong size.** A push where the IMU and the camera turned by a different size does not count.
- The state is in `imu_camera_angle.json` in the data directory. A replay and the sky simulator use the fixed rotation and teach nothing.

## Result

The recordings of two devices (465 moves of more than 1°), each move predicted before it was learned:

| Move | Fixed rotation: typical / worst 10 % | Learned |
|---|---|---|
| All | 0.71° / 3.7° | 0.54° / 2.1° |
| 10° to 30° | 1.5° / 5.9° | 0.9° / 5.3° |
| More than 30° | 4.2° / 6.9° | 1.9° / 6.5° |

The gain is from one device. The other device had almost no gain, and no move got more than 1° worse. The limits were set with the same recordings.

A simulation of 300 devices for each case, with the push errors of the recordings, checked that the rule does no harm. The table shows the part of the nights (15 pushes each) that got more than 5 % worse, and the mean gain.

| Device | Nights more than 5 % worse | Mean error |
|---|---|---|
| Needs no correction | 0.1 % | the same |
| The same, with an IMU that is twice as bad | 0.1 % | the same |
| 2° off | 0.8 % | 4 % smaller |
| 4° off | 0.4 % | 18 % smaller |
| The camera turns by about 4° | 2.7 % | 10 % smaller |

A second simulation checked the large errors and the restart. The message came in 0 % of the devices with an error of 8° or less, in 54 % at 15°, in 99 % at 25° and in all from 45°. It came in 0.3 % of the devices with an IMU that is twice as bad. When the camera turned by 8°, the mean error was 5 % smaller with the restart than without it. For a turn of 4° it was 2 % smaller.

A third comparison checked the two starts of the fit and the choice of the pushes against the version before (one start, the last 60 pushes). The simulation uses the push errors of the recordings:

| Case | Before | Now |
|---|---|---|
| Error of the learned angle, device 4° off, after 20 big pushes | 1.1° | 1.2° |
| The same, after 120 more small pushes | 2.0° | 1.3° |
| The same, device 8° off | 3.1° | 1.3° |
| Mean error on the recordings (465 moves) | 1.073° | 1.079° |

The recordings show no gain, because they have no long series of small pushes. The small loss comes from the choice of the pushes and not from the second start. A device that is exactly at the limit of 10° gets less correction (mean error 1.88°, before 1.64°), because the old fit made each large correction too small.

## Gravity as a second reference

The largest errors after a push come from the tilt of the IMU. The dead reckoning takes the tilt from the last solve. When the IMU tilt was wrong at that solve, the position is wrong after the next push.

The IMU measures the direction "up". On the ground this is always the same point, so the solves at other places tell if the last one is wrong. `GravityReference` (`pointing_model/gravity_reference.py`) keeps the last places (30 at most, 20 minutes at most) and gives `ImuDeadReckoning` a tilt correction:

- **It starts slowly.** At a difference of 3° between the last solve and the mean, half of the correction is in use. Below 1.5° there is almost none.
- **It grows with the push** (63 % after 15°), so the position does not jump when the telescope starts to move.
- **Limits.** There is no correction with fewer than 4 places, with a difference above 20° (the IMU started again), or when the places do not agree (a wrong PiFinder Type).

A replay of the recordings in time order (18,562 predictions, with the learned rotation):

| Move | Typical error | Worst 10 % | Better / worse by more than 0.5° |
|---|---|---|---|
| Less than 2° | 0.01° → 0.01° | the same | 0.0 % / 0.0 % |
| 2° to 10° | 0.46° → 0.47° | 1.7° → 1.6° | 0.6 % / 0.0 % |
| More than 10° (150 moves) | 1.12° → 1.14° | 5.8° → 4.6° | 8.7 % / 1.3 % |

The gain comes from 13 moves in 7 sessions, and the limits were chosen with the same recordings. Without the limit of 20°, two sessions with a new IMU frame got errors up to 22° larger.

These ideas gave no clear gain on the same recordings: a scale error of the gyro (2 %), an offset of the accelerometer, a model of the acceleration during a push, and an IMU sample from another time.

## Considered options

- **The code of https://github.com/brickbots/PiFinder/pull/484** (Tak Kaneko) solves the same equation, and found the same rotation on these recordings. It takes solves during a move too, and starts from zero for each fit, so many of its results were far off.
- **A calibration by the user.** It asks for work, and the camera can turn later.
- **One constant for each device model.** The two devices have different errors.
- **RANSAC or a cut of the outliers (MAD).** On the recordings, neither the typical nor the worst errors were clearly smaller than with this fit. With pushes around one axis only, they were worse than the fixed rotation, because they have no start value.
- **On or off, without a blend.** It helps later, and is worse in more nights on a device that is 4° off (1.1 % against 0.4 %).
