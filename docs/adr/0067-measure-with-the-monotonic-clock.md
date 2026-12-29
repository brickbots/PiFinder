# Measure with the monotonic clock

All timers, ages and timeouts use `time.monotonic()`. The times of camera frames, plate solves, IMU samples and mount reports use it too. This changes the clock of [ADR-0013](./0013-pointing-estimate-timing.md), but not the meaning of its fields.

## Context

A PiFinder has no battery for its clock. The system clock jumps when it gets the time from the network or from the GPS. With `time.time()`, each age and each timeout is wrong after a jump. The mount code compares the time of a plate solve with the time of the last move. After a jump it can refuse good solves, or accept a solve from before the move.

## Decision

- The code measures with `time.monotonic()`. On Linux it is one clock for all processes, so the camera, the IMU, the solver and the mount process can compare their times.
- A time that leaves the processes is unix time: the telemetry, the web API and a time of day on a page. `PiFinder.clock.unix_time()` converts it at that point.
- The replay of a recording moves its times to the monotonic clock of the replay.
- `time.time()` is in one function only, `PiFinder.clock.unix_time_not_for_timers()`. A record, a file name or a comparison with the time of a file calls it. `tests/test_clock_use.py` fails on any other `time.time()`.
- `PiFinder/timez.py` has the only `datetime.now()`, for a time of day. The same test checks this.
- The civil datetime ([ADR-0018](./0018-civil-datetime-stored-utc-aware.md)) does not change.

## Consequences

- `estimate_time`, `last_solve_attempt`, `last_solve_success`, `exposure_end`, `ImuSample.timestamp` and the times in `MountStatus` and `MountInfo` are not unix time. Do not show or store them without a conversion.
- A timer that starts at 0 is not always "long ago": soon after the start of the Pi, `time.monotonic()` is small. Use `float("-inf")` where the first use must not wait.
