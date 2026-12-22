# PiFinder learns the rotation from the IMU to the camera

Status: accepted

Between two plate solves, the IMU gives the position. This needs the rotation from the IMU to the camera. A fixed rotation for each screen direction differs by some degrees from the real one, so the position is wrong after a push of the telescope, until the next solve. In recordings of two devices, one device was 4° off in each of five nights.

## Decision

`ImuCameraAngle` (`pointing_model/imu_camera_angle.py`) learns the rotation from the plate solves. The integrator gives it each solve, and uses its rotation from that solve on.

- **A push** is one place where the telescope stands still, and then another one, more than 2° away and less than 60 s later. A solve during a move does not count: the exposure and the IMU sample are not at the same time.
- **The fit** is over the last 60 pushes. It starts from the fixed rotation. Old pushes count less, so PiFinder learns again after the camera turned in its holder.
- **The proof.** The correction predicts each push before it learns from it. It is in use only when it was clearly better than the fixed rotation in the last 30 pushes (at least 10):
  - the typical error is 10 % smaller or more,
  - the mean gain is more than 2.5 times its uncertainty,
  - the large errors (80th percentile) did not grow,
  - the last four pushes together show a gain. A correction that becomes wrong thus stops after some pushes.
- **Limits.** A correction above 10° is not in use. A push where the IMU and the camera turned by a different size does not count.
- The state is in `imu_camera_angle.json` in the data directory. A replay and the sky simulator use the fixed rotation and teach nothing.

## Result

The recordings of two devices (465 moves of more than 1°), each move predicted before it was learned:

| Move | Fixed rotation: typical / worst 10 % | Learned |
|---|---|---|
| All | 0.71° / 3.7° | 0.53° / 2.1° |
| 10° to 30° | 1.5° / 5.9° | 0.9° / 5.3° |
| More than 30° | 4.2° / 6.9° | 1.8° / 6.6° |

The gain is from one device. The other device had no clear gain, so it kept the fixed rotation the whole time. The limits were set with the same recordings.

A simulation of 300 devices for each case, with the push errors of the recordings, checked that the rule does no harm. On devices that need no correction, no night of 15 pushes got more than 5 % worse (of 1800 nights), also with an IMU that is twice as bad. On devices that are 4° off, 0.7 % of the nights got more than 5 % worse. A first version of the rule (5 pushes, no check of the uncertainty) made 2.7 % of the nights worse on devices that need no correction.

## Considered options

- **The code of https://github.com/brickbots/PiFinder/pull/484** (Tak Kaneko) solves the same equation, and found the same rotation on these recordings. It takes solves during a move too, and starts from zero for each fit, so many of its results were far off.
- **A calibration by the user.** It asks for work, and the camera can turn later.
- **One constant for each device model.** The two devices have different errors.
