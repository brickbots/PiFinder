# Sleep-mode current test (BRANCH-ONLY — never merge)

Branch `sleep-current-test`, cut from `v2.6.4`. The purpose is to measure
input power with the sleep feature on and off. The ratio of the two numbers,
together with the ~10 h discharge result in
[ADR 0020](docs/adr/0020-soc-as-runtime-fraction.md), gives an estimate of
how a sleep-off default changes rev4 runtime.

## What this branch changes

- **Camera:** the load is the same as in the discharge campaign. The camera
  starts in test mode and makes a real capture at 400 ms / gain 20, with
  auto-exposure off. The software discards the captured frame and gives the
  solver `test_images/pifinder_debug_02.png`, so the unit solves continuously
  on a bench. In sleep, the camera still captures once every 30 s, as it does
  in production.
- **Telemetry:** one CSV row every 5 s goes to
  `~/PiFinder_data/sleep_current/run_<serial>_<stamp>/telemetry.csv`. The
  `power_state` column is `1` when the unit is awake and `0` when it is
  asleep. `load_1min`, `cpu_temp_c` and `solve_attempt_age_s` let you confirm
  the load in each state.
- **Not pinned:** display brightness and the Sleep setting come from the
  device. The **Sleep Time** setting is the switch between the two states.
  (The discharge campaign forced sleep off and brightness to 255.)

## Setup

1. Deploy this branch to the unit and restart PiFinder.
2. Confirm that the console shows `SLEEP CURRENT TEST: camera pinned` and
   `SLEEP CURRENT TEST: logging`.
3. Set brightness to 255 to match the campaign baseline. Hold the ■ key and
   press **+** until the console shows `Brightness: 255`.
4. Power the unit from the **DATA** port through the USB power meter.
   Confirm that the battery does not share the load: disconnect it if the
   board boots without it, or check that its voltage stays flat over several
   minutes.

## Measurements

Average each state over **at least 3 minutes**. Sleep is not a flat load,
because the camera captures every 30 s. Record watts (V × A), not amps.

| # | State | How |
|---|-------|-----|
| A | Awake, solving, brightness 255 | Settings → User Pref… → **Sleep Time: Off**. Wait 1 min, then measure. |
| B | Asleep | **Sleep Time: 30s**. Do not touch the unit. After 30 s the screen dims to a quarter brightness. Measure only while it stays dim. |
| C | *(optional)* Awake at night brightness | Sleep Time: Off. Set brightness to your usual observing level. |

Any key press or IMU motion wakes the unit. If the screen comes back to full
brightness during B, discard that interval. The `power_state` column in the
telemetry shows exactly when the unit was asleep.

## Converting to runtime

With f the fraction of a session spent asleep:

    runtime(f) ≈ 10 h × P_A / ( f·P_B + (1−f)·P_A )

Caveat: DATA-port power does not include the battery-side converter loss.
Converters are less efficient at light load, so the battery-side sleep power
is somewhat higher than P_B suggests, and the sleep-on runtime is an upper
bound. To calibrate this, take one reading in each state with a DMM in
series with the cell, running on battery.
