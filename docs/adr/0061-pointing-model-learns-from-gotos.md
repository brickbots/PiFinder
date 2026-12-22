# The PiFinder pointing model learns from each goto

[ADR 0060](0060-pifinder-pointing-model.md) gives PiFinder a pointing model from a build of about six points. After the build, the model was fixed. The tilt changes when the tripod moves, and six points are too few to find the bend of the tube and the errors of the gears. Each goto ends with a plate solve, so each goto measures the mount again at no cost.

## Decision

- **An extended Kalman filter holds the model** (`learning_model.py`): the terms, and how sure it is of each one. A new point changes a term only as far as it shows that term.
- **Many gotos to one part of the sky do no harm.** They correct only what they show there. A second solve near the last point, within ten minutes, is no new point.
- **The first 12 points of a setup are fitted together.** The slopes of the terms depend on the terms, and the first guess can be some degrees off. With one update for each point, a first solve near the zenith gave a wrong cone error that a build did not remove.
- **One wrong early point goes.** With five points or more, a fit without it shows it. A surprise with fewer points starts the setup again. A build does not use the points before it.
- **A solve from before a change of the location or the time of the mount is no point.** The position that the mount reports changes with them.
- **A solve within 5° of a pole of the axes is no point.** A small tilt changes the azimuth there by any amount.
- **The terms become less sure with the time.** A new point then counts more than an old one.
- **The model has eight more terms**: the bend of the tube, an error with the sine of the altitude, the gear errors that repeat one and two times in a turn, and a wave of the altitude. Each one has a small usual size, so it stays near zero until the points show it.
- **A solve that does not fit moves the zero points at once and makes the tilt less sure.** The mount moved, or it restarted. The errors of the mount itself do not change. A wrong solve costs one goto, because the next solve corrects it.
- **The tilt and the zero points belong to one setup of the mount, the other terms belong to the mount.** After an RA rotation of the polar alignment, only the setup terms start again.
- **After 12 hours the model is stale: the first solve tells if the mount still stands there.** Within 0.5° of the old model, all terms stay, but the tilt is less sure and the next points must confirm it. Else the setup terms start again. PiFinder uses the stale model only after this solve.
- **The cone error is less sure after a night**, because the camera or the tube can come off the mount.
- **A solve that is a little off makes the tilt and the cone error less sure.** This finds a small bump, for example 0.25°, that is too small for a moved mount.
- **A build stays possible.** It starts a new setup and gives points around the whole sky. Without it, the model learns from the first goto.
- **The status page shows the expected error**, at the place in the sky where the model is the least sure. Below 0.25°, with three points or more, the model is "Ready", else "Learning".

A simulation compared the fixed model with this one, with a bent tube, gear errors and 3' of play. The typical first slew error after ten gotos was 6.5' with the fixed model and 2.6' with this one. After a tripod move, it was 34' and 2.4'. No real mount confirmed these numbers yet.

A second simulation used a stale model. Typical error of the first, the second and the third goto, after a solve at the place where the telescope points:

| Event | Goto 1 | Goto 2 | Goto 3 |
|---|---|---|---|
| Same night, bump of 0.25° | 15' | 3' | 3' |
| Same night, bump of 2° | 151' | 4' | 3' |
| Same night, only the mount restarted | 2' | 3' | 3' |
| Next night, fixed pier | 2' | 3' | 3' |
| Next night, fixed pier, the mount lost its position | 80' | 3' | 3' |
| Next night, new setup | 78' | 3' | 3' |
| Next night, new setup and the camera mounted again | 71' | 14' | 4' |

## Considered options

- **A new setup when the GPS shows another place (rejected).** Each distance is arbitrary: a tripod that moves 2 m needs a new tilt too, and the GPS does not show that. The solve shows each move that matters.
- **A new setup when the sky position jumps without a move of the mount (rejected).** A push of the tube, the hand controller and a new alignment of the PiFinder look the same. Each goto starts with a solve that finds a large bump.
- **All points with a weight that falls with age (rejected).** Many gotos in one part of the sky then remove the knowledge of the rest. The error after a tripod move was much larger.
- **A neural network (rejected).** One night has about 40 points. A network needs far more, gives no useful value where it has no points, and does not tell how sure it is.
- **A second solve before a large change (rejected).** Wrong solves are very rare, because the solver accepts a false match with a chance below 1e-5 and checks the field of view. Waiting makes the recovery after a tripod move slower.

## Consequences

- The model cannot learn the play of the gears: it depends on the direction of the last move.
- The first two gotos after a tripod move can still be far off.
- The model does not correct the tracking.
- The file `pointing_model.json` has a new format. PiFinder ignores an old file.
