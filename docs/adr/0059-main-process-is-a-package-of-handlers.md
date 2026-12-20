# The main process is a package of handlers

**Status: accepted.**

`python/PiFinder/main.py` has about 1900 lines. Its `main()` function has about 1000 lines. It makes the queues, starts the child processes, runs the event loop and stops the processes at the end. The event loop is one block of code for the console messages, the GPS messages, the UI commands, the battery warnings and the keys.

`main()` also reads module globals: the camera, GPS, IMU, keyboard, battery and integrator modules, the hardware capabilities, the platform name, the display name, the display device and the keypad PWM. The `if __name__ == "__main__":` block sets these globals. When a test imports `PiFinder.main`, the globals do not exist. A test thus cannot run a part of `main()`, and the test coverage of the main process is low.

## Decision

- **The queues stay as they are.** Each child process gets its queues as arguments, as before. There is no message bus. The queue protocol and the child processes do not change.
- **The main process code is in the package `PiFinder.app`.** Each module is small, and a test can import it and run it with fakes:

  | Module | Content |
  |---|---|
  | `app/hardware.py` | `select_hardware(args, cfg)` gives a `HardwareProfile`: the platform, the display name, the capabilities, the modules for the camera, GPS, IMU, keyboard, battery and integrator, and a function that makes the keypad PWM. |
  | `app/queues.py` | The `Queues` dataclass holds all queues between the processes. `command_queues()` gives the dict that the UI modules use. |
  | `app/processes.py` | A `ProcessSpec` for each child process: the name, the console text, the target, the arguments, the stop method and a flag for "enabled". One function makes the table of specs. A `Supervisor` starts and stops the processes from the table. |
  | `app/backlight.py` | The `Backlight` class has the display device, the keypad PWM and the brightness level. |
  | `app/power.py` | The `PowerManager` (sleep, wake and screen off). It gets the `Backlight` and the IMU reader by its constructor. |

- **Each block of the event loop becomes a handler class** in `app/handlers/`, and `app/app.py` has an `App` class with a `tick()` method that calls the handlers. Tables, not `if`/`elif` chains, send the UI commands and the keys to their handlers.
- **A handler gets its dependencies by its constructor.** No handler reads a module global.
- **`main.py` keeps the command-line arguments and the logging setup.** Its `main()` function gets the `HardwareProfile` as an argument. `python -m PiFinder.main` and its options do not change, so the systemd unit and the scripts that start PiFinder do not change.
- **The work has two phases.** Phase 1 moves the startup, the shutdown, the hardware selection, the backlight and the power manager into `PiFinder.app`. Phase 2 moves the event loop into the handlers. Each phase keeps the behavior. A test for the old code comes before each move where a test is possible.
- **Phase 3 fixes faults that the first two phases kept.** It changes the behavior in small steps, one fault for each commit. Two changes touch the options: `--camera` takes only `pi`, `debug` or `none`, and `--keyboard` takes only `pi`, `local` or `none`. The options `--notmp` and `--log`, which had no effect, are gone. No launcher of the repository used the removed values.

## Considered options

- **A message bus between the processes (rejected).** It changes every child process and the queue protocol at the same time. The tests then cannot show that the behavior stayed the same.
- **Keep `main.py` and add tests that start the full app (rejected).** Such a test needs the child processes, the catalogs and a display. It is slow, and it cannot easily make a fault such as a missing IMU.
- **Only split `main()` into functions in `main.py` (rejected).** The functions still read the globals of the `__main__` block, so a test still cannot run them.

## Consequences

- A test can make a `HardwareProfile`, a `Queues` object with plain queues and fake processes, and run the startup and the shutdown without hardware.
- The start order of the processes, the console text for each process and the stop method of each process are in one table in `app/processes.py`. A change to the startup is a change to that table.
- The hardware modules (`camera_pi`, `keyboard_pi`, `imu_pi`, `rpi_hardware_pwm`, `hardware_detect`) load only when `select_hardware` selects them, as before.
- Code that imports a name from `PiFinder.main` must import it from `PiFinder.app` when that name moves.
