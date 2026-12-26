Machine-readable API
====================

PiFinder exposes a set of optional JSON and image endpoints under ``/api/`` for
automation and external tools. They are registered on the same web server that
serves the PiFinder web interface, and by default they require **no
authentication**, so any client on the same network can call them.

Everything is served relative to the PiFinder's address, for example
``http://pifinder.local/api/status``. JSON endpoints return
``application/json``; image endpoints return ``image/png``. When the data a call
needs isn't ready yet — no GPS lock, no plate solve, no IMU or SQM reading — that
endpoint returns HTTP ``503`` with a short JSON ``note`` explaining why, rather
than failing outright.

Status and data
---------------

These endpoints return JSON. ``/api/status`` is the convenient one-shot call; the
rest let you fetch a single value on demand.

GET /api/status
    Aggregated snapshot, fetching everything in one call: ``power_state``,
    ``solve_state``, ``camera_type``, ``location``, ``solution``, ``datetime``
    (both ``utc`` and ``local``), ``imu``, ``sqm`` and ``software_version``.

    The PiFinder reads each value on its own. If a read fails, that field is
    ``null`` and an ``error`` object gives the field name and the error
    message. The other fields still have their values, and the status code is
    ``200``. When all reads succeed, the response has no ``error`` key.

GET /api/time
    The current ``utc`` and ``local`` time plus the active ``timezone``.

GET /api/location
    The current GPS location (latitude, longitude, altitude, timezone and lock
    state). The GPS cache is refreshed before responding, and the call returns
    ``503`` if GPS is not locked.

GET /api/solution
    The current plate-solve solution — RA, Dec, Roll, field of view and the
    matched-star statistics. ``Alt`` and ``Az`` are added when a location and
    time are available. Returns ``503`` if there is no valid solve yet.

GET /api/imu
    The current IMU data (orientation and movement state). Returns ``503`` when
    no IMU is present or no reading is available.

GET /api/sqm
    The latest Sky Quality Meter estimate of sky brightness. Returns ``503``
    when no reading is available.

GET /api/visible_stars
    Re-renders the star field for the current pointing and returns the visible
    stars as structured data, optionally with the rendered chart as a base64
    PNG. It uses the camera solve (RA / Dec / Roll) so the result isn't shifted
    by IMU dead-reckoning.

    The response carries the solve ``source`` and pointing, the ``filters`` that
    were applied, a ``count`` and ``label_count``, and a ``visible_stars`` array.
    Each star includes its catalog fields, a ``display_name``, and a ``label``
    flag (with ``label_reason``) marking the stars suggested for on-screen
    labelling. Rendered star positions are returned in the coordinate system set
    by ``render_size``.

Query parameters for ``/api/visible_stars``:

``render_mag_limit``
    Magnitude limit for the stars returned for rendering. Default: ``5.5``. The
    legacy name ``mag_limit`` is still accepted.

``label_mag_limit``
    Magnitude limit for the stars suggested for labelling. Default: ``2.5``.

``max_labels``
    Maximum number of suggested labels, clamped to 0–30. Default: ``5``. If too
    few stars fall within ``label_mag_limit``, the brightest stars in the field
    are added to reach this count.

``use_camera_solve``
    Prefer the camera solve over the integrated, IMU-corrected solution.
    Default: ``true``.

``fov``
    Rendering field of view in degrees. Default: the solve's FOV, or ``10.2``.

``render_size``
    Output resolution in pixels, clamped to 128–4096. Star positions are
    returned in this coordinate system. Default: ``1088``.

``constellation_brightness``
    Brightness of the constellation lines (0–255). Default: ``32``.

``shade_frustrum``
    Whether to shade the camera frustum. Default: ``true``.

``include_image``
    Include the rendered star chart in the response as a base64-encoded PNG.
    Default: ``false``.

Images
------

These endpoints return a PNG directly, which makes them easy to embed in a
browser or save to a file. The camera endpoints need the web interface login.

GET /api/screen
    The current screen as a PNG. This is the image the screen shows, at the
    screen resolution, for example 176×176 on rev4 and 128×128 on v3. Before the
    PiFinder shows its first screen, you get a black image of the same size.

    Add ``scale=N`` to enlarge each screen pixel to an N×N block. ``N`` is an
    integer from 1 to 8. A smaller value gives 1 and a larger value gives 8.
    The enlarged image keeps sharp pixel edges, so it is good for
    documentation. ``scale=1`` gives the same image as no ``scale``.

GET /api/camera/raw
    The raw CMOS camera image as a 16-bit grayscale PNG, when one is
    available; otherwise ``503``. The pixel values are the sensor values
    (10 or 12 bits), so the image looks dark in a normal image viewer.
    This image is the cropped square of the sensor.

GET /api/camera/rawfull
    One full camera frame as a 16-bit grayscale PNG. The frame has all the
    sensor pixels, with the margins that ``/api/camera/raw`` crops off.

    A full frame is about 4 MB, so the camera makes one only when you ask.
    The call waits for the next camera capture and returns that frame. With a
    long exposure this takes some seconds. If no frame comes in 15 seconds,
    the call returns ``504``. This also happens in sleep mode, because the
    camera then captures only every 30 seconds. The debug camera, no camera
    and Test Mode give no full frame, and the call returns ``503``.

GET /api/camera/debug
    The most recent solver debug frame from the debug-dump directory, as a PNG;
    ``503`` if none have been written.

Control
-------

These endpoints accept a POST with a JSON body and change the state of the
PiFinder, so use them with care.

POST /api/key
    Simulate a keypad press. JSON body: ``{"button": "UP"}`` (a button name) or
    ``{"button": 1}`` (a raw key code).

POST /api/stop
    Cleanly shut down the entire PiFinder application, reproducing a terminal
    Ctrl-C. Optional JSON body ``{"delay": <seconds>}`` (default ``0.5``, capped
    at ``5``) sets how long to wait before signalling, so the HTTP response can
    flush first.

Example
-------

.. code-block:: bash

    # One-shot status, then individual values
    curl http://pifinder.local/api/status
    curl http://pifinder.local/api/solution
    curl http://pifinder.local/api/sqm

    # Visible stars, with the rendered chart embedded as a base64 PNG
    curl "http://pifinder.local/api/visible_stars?render_mag_limit=5.5&include_image=true"

    # Save the current screen to a file
    curl http://pifinder.local/api/screen -o screen.png

    # Save the screen at 4 times its size, for documentation
    curl "http://pifinder.local/api/screen?scale=4" -o screen_x4.png

    # Simulate pressing the UP button
    curl -X POST http://pifinder.local/api/key \
         -H "Content-Type: application/json" \
         -d '{"button": "UP"}'

Sky simulator
-------------

These endpoints drive the sky simulator (see "Simulating the sky" in the
developer guide). Unlike the ``/api/`` endpoints, they need the web interface
login: post the password to ``/login`` once and send the session cookie. A
command goes to the PiFinder process through a queue, so the state shows the
change about half a second later.

GET /dev/skysim/api/state
    ``sim``: the running simulator, or ``null``. It has ``name``, ``source``,
    ``started`` (epoch seconds), ``tracking``, ``position`` (J2000 RA/Dec of
    the simulated telescope), ``target`` (the stop that the telescope is at
    or moves to: ``stop``, ``name``, ``ra``, ``dec``), ``moving``,
    ``duration`` (of one round of a path), ``at_end``, ``done`` and
    ``select``. ``run``: the settings of the running simulator.
    ``pointing``: the J2000 RA/Dec of the PiFinder (the solves). ``mount``:
    ``connected``, ``parked``, ``text`` (the mount phase, for example
    "Slewing" or "On target"), ``error`` (the last fault, for example
    "Target too low") and its J2000 ``ra``/``dec``. ``location``,
    ``utc`` and ``now``.

GET /dev/skysim/api/tours
    The tours and scenarios: ``id``, ``name``, ``kind`` (``tour`` or
    ``scenario``), ``origin``, ``description``, ``sky_sim``, ``deletable``,
    and ``objects`` for a tour.

POST /dev/skysim/api/start
    Start a scenario or tour by name with its own settings:
    ``{"name": "clouds"}``. Add ``"tracking": false`` for a telescope that
    does not track. Or start your own settings:
    ``{"name": "label", "settings": {...}}``, with the settings of a
    ``sky_sim`` object.

POST /dev/skysim/api/start_tour
    Start a tour, load its list on the PiFinder:
    ``{"tour": "repo:tour_winter.pifinder", "settings": {...},
    "dwell_s": 20, "slew_deg_s": 1.5}``. ``settings`` can have
    ``at_end`` (``hold``, ``loop``, ``bounce``, ``stop``), ``tracking``,
    ``select_objects`` and the other settings. The ``sky_sim`` object of the
    tour wins over them, except ``tracking`` and ``select_objects``.

POST /dev/skysim/api/stop
    Stop the simulator. The solves come from the camera again.

POST /dev/skysim/api/goto
    A GoTo of the connected mount to a J2000 position: ``{"ra": 83.82,
    "dec": -5.39}``. The mount syncs on the current solve first. Returns
    ``409`` without a connected mount.

POST /dev/skysim/api/mount_stop
    Stop the mount.

POST /dev/skysim/api/tours
    Save a tour: ``{"name": "my_tour", "objects": [{"ra": 10.0, "dec":
    20.0}, ...], "sky_sim": {"slew_deg_s": 2, "dwell_s": 10}}``.

DELETE /dev/skysim/api/tours/NAME
    Delete a saved tour.

GET /dev/api/sky
    The sky map data: stars, constellation lines, named stars and Messier
    objects, in J2000 degrees.

On a desktop, ``python/scripts/sky_sim.sh --mount`` starts PiFinder with the
INDI telescope simulator. Then:

.. code-block:: bash

    # Log in once
    curl -c /tmp/pf -d password=solveit http://localhost:8080/login

    # Follow the INDI mount, with clouds
    curl -b /tmp/pf -H "Content-Type: application/json" \
         -d '{"name": "clouds"}' http://localhost:8080/dev/skysim/api/start

    # A GoTo to M42, then follow the mount: Slewing, Refining, On target
    curl -b /tmp/pf -H "Content-Type: application/json" \
         -d '{"ra": 83.82, "dec": -5.39}' http://localhost:8080/dev/skysim/api/goto
    curl -b /tmp/pf http://localhost:8080/dev/skysim/api/state

    # A tour that goes back through its objects, 10 s on each
    curl -b /tmp/pf -H "Content-Type: application/json" \
         -d '{"tour": "repo:tour_winter.pifinder", "dwell_s": 10,
              "settings": {"at_end": "bounce"}}' \
         http://localhost:8080/dev/skysim/api/start_tour
