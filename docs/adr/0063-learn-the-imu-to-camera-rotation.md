# PiFinder learns the rotation from the IMU to the camera

Status: accepted

Between two plate solves, the IMU gives the position. This needs the rotation from the IMU to the camera. A fixed rotation for each screen direction differs by some degrees from the real one, so the position is wrong after a push of the telescope, until the next solve. In recordings of two devices, one device was 4° off in each of five nights.

## Decision

`ImuCameraAngle` (`pointing_model/imu_camera_angle.py`) learns the rotation from the plate solves. The integrator gives it each solve, and uses its rotation from that solve on.

- **A push** is one place where the telescope stands still, and then another one, more than 2° away and less than 60 s later. A solve during a move does not count: the exposure and the IMU sample are not at the same time.
- **The fit** is over the last 60 pushes. It starts from the fixed rotation. Old pushes count less, so PiFinder learns again after the camera turned in its holder.
- **The proof.** The correction predicts each push before it learns from it. It is in use only when it predicted the last pushes better than the fixed rotation did (at least 5 pushes, and a typical error that is 10 % smaller).
- **Limits.** A correction above 10° is not in use. A push where the IMU and the camera turned by a different size does not count.
- The state is in `imu_camera_angle.json` in the data directory. A replay and the sky simulator use the fixed rotation and teach nothing.

## Result

The recordings of two devices (465 moves of more than 1°), each move predicted before it was learned:

| Move | Fixed rotation: typical / worst 10 % | Learned |
|---|---|---|
| All | 0.71° / 3.7° | 0.53° / 2.1° |
| 10° to 30° | 1.5° / 5.9° | 0.9° / 5.3° |
| More than 30° | 4.2° / 6.9° | 1.8° / 6.6° |

The gain is from one device. On the other device there was no clear gain. The limits were set with the same recordings.

## Considered options

- **The code of https://github.com/brickbots/PiFinder/pull/484** (Tak Kaneko) solves the same equation, and found the same rotation on these recordings. It takes solves during a move too, and starts from zero for each fit, so many of its results were far off.
- **A calibration by the user.** It asks for work, and the camera can turn later.
- **One constant for each device model.** The two devices have different errors.
