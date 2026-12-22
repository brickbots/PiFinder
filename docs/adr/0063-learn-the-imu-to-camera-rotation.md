# PiFinder learns the rotation from the IMU to the camera

Status: accepted

Between two plate solves, the IMU gives the position. This needs the rotation from the IMU to the camera. A fixed rotation for each screen direction differs by some degrees from the real one, so the position is wrong after a push of the telescope, until the next solve. In recordings of two devices, one device was 4° off in each of five nights.

## Decision

`ImuCameraAngle` (`pointing_model/imu_camera_angle.py`) learns the rotation from the plate solves. The integrator gives it each solve, and uses its rotation from that solve on.

- **A push** is one place where the telescope stands still, and then another one, more than 2° away and less than 60 s later. A solve during a move does not count: the exposure and the IMU sample are not at the same time.
- **The fit** is over the last 60 pushes. It starts from the fixed rotation. Old pushes count less, so PiFinder learns again after the camera turned in its holder.
- **The proof.** The correction predicts each push before it learns from it. The gain is the error with the fixed rotation minus the error with the correction, over the last 30 pushes (at least 5).
- **The blend.** PiFinder starts with the fixed rotation and adds a part of the correction, from 0 to 1. The part follows the proof: it starts when the mean gain is 1.5 times its uncertainty, and is complete at 3 times. It grows by 0.1 for each push at most.
- **The stop.** The part goes to 0 at once when the last four pushes together show no gain, or when the large errors (80th percentile) grew.
- **Limits.** A correction above 10° is not in use. A push where the IMU and the camera turned by a different size does not count.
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

## Considered options

- **The code of https://github.com/brickbots/PiFinder/pull/484** (Tak Kaneko) solves the same equation, and found the same rotation on these recordings. It takes solves during a move too, and starts from zero for each fit, so many of its results were far off.
- **A calibration by the user.** It asks for work, and the camera can turn later.
- **One constant for each device model.** The two devices have different errors.
- **On or off, without a blend.** It helps later, and is worse in more nights on a device that is 4° off (1.1 % against 0.4 %).
