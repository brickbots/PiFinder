# app-smoke

Runs the full PiFinder app as a systemd service with fake hardware, the
debug camera and a headless display. The test presses keys through the web
remote and sends a GoTo as SkySafari does. It also stops, starts and kills
the app.

    nix build -L .#checks.x86_64-linux.app-smoke

It takes about 3 minutes after the build. No workflow runs it. Run it by
hand after a change to the main process or to the start and stop of the
app.

What other tests cover:

- `sd-image-e2e` and `migration-e2e` boot the real system and check only
  that systemd starts `pifinder.service`. They do not use the app. This test
  has its own service definition.
- The integration tests in `python/tests` open each screen in one process.
  This test opens the main menu items in the complete app.

It does not test the camera, the display, the keypad, the IMU, the GPS or
the speed of a Pi.
