=============
Mount Control
=============

.. note::

   Mount control is experimental and is only in the NixOS image.  Keep your hand
   controller or app near, and stop the mount with the **0** key or the mount's own
   stop button if something goes wrong.

The PiFinder can move a GoTo mount.  Select an object, press **5**, and the mount
slews to it.  The PiFinder then plate solves, corrects the mount, and moves again
until the object is centered.  The PiFinder talks to the mount through INDI, the
driver library of KStars/Ekos, so it supports most GoTo mounts: OnStep and OnStepX
(for example the MLAstro SAL-33), SkyWatcher (EQMod, AZ-GTi), iOptron, Celestron,
Meade, ZWO AM5 and more.

You do not need a star alignment.  The plate solve tells the mount where it points.


Connect the mount
-----------------

USB
   Connect a USB cable from the mount controller to the PiFinder.  The port is
   **Auto** by default: at each connect, the PiFinder uses the one USB-serial
   device that is not a GPS receiver.  If it finds none, or more than one, it shows
   **Select USB port**.  Then select the port yourself.  It is usually
   ``/dev/ttyUSB0`` (most USB-serial cables and ESP32 boards) or ``/dev/ttyACM0``
   (boards with native USB, such as a Teensy).

WiFi, mount as access point
   The mount makes its own WiFi network.  OnStepX uses ``192.168.0.1``, port
   ``9999``.  The SkyWatcher AZ-GTi uses ``192.168.4.1``, port ``11880``.  Join the
   mount's network from the PiFinder: see :doc:`connectivity` for client mode.

WiFi, mount in station mode
   The mount joins the PiFinder access point.  The **Mount** page of the web
   interface lists the devices on the PiFinder WiFi.  Select the mount there to use
   its address.


Set up the mount
----------------

You can set up the mount on the PiFinder or in the web interface.  The settings
apply at once.  The PiFinder does not restart.

With **Mount Control** off, the PiFinder runs no INDI software, and a USB GPS on
any USB port works as usual.

On the PiFinder
   Open **Tools > Experimental > Mount Control**:

   - **Mount status**: the status page of the mount (see **Mount status**
     below).
   - **Mount Control**: On or Off.
   - **Mount**: select the manufacturer, then the model.
   - **Arrows**: what the direction keys move to, the eyepiece view or the
     compass (see `Use the mount`_).
   - **Reset step**: the step goes back to 20% of the eyepiece field of view.
   - **Tracking**: On (default) or Off (see **Tracking** below).
   - **Track Rate**: Auto (default), Sidereal, Lunar or Solar (see **Track rate**
     below).
   - **Max wait**: the longest wait for a satellite at its meet point.  Values: 15
     min, 30 min (default), 1 h, 2 h (see **Follow a moving object** below).
   - **Connection**: USB or WiFi.
   - **WiFi Address**: the default of a common mount access point, or the driver
     default.  For another address, use the web interface.
   - **Port** and **Baud Rate**: for USB.  **Auto** finds the mount port at each
     connect.  OnStep and most mounts use 9600 baud.
   - **Min altitude**: the lowest altitude for a goto or a manual move (see
     **Altitude limit** below).  Default 0°.
   - **Set mount limit**: On or Off (default).  On: the PiFinder also writes the
     minimum altitude to the mount's own limit.
   - **Reconnect**: connect the mount again.  Use it when the PiFinder shows the
     mount as connected but the mount does not answer.  A parked mount stays parked.

In the web interface
   Open **Mount** in the menu of the web interface.  The page has the same settings
   except **Arrows**.  The two limit settings are **Minimum altitude** and
   **PiFinder overrides mount limits**.  The page also has a free field for the USB
   port (for example a ``/dev/serial/by-id/...`` link), a free field for the WiFi
   address (``host:port``), the **presets**, and a **Park** button (**Unpark** when
   the mount is parked).  The browser asks you to confirm a park or an unpark.

Presets
   A preset sets the mount, the connection, the port, the baud rate and the
   address with one click.  It does not turn mount control on or off.  The PiFinder
   has built-in presets for OnStep (WiFi and USB), the AZ-GTi (WiFi) and the INDI
   telescope simulator.  To make your own preset, set up the mount on the page, type
   a name and click **Save as preset**.  If your preset has the name of a built-in
   preset, your preset replaces it.  Delete your preset to get the built-in preset
   back.


Use the mount
-------------

When mount control is on and the mount is connected, the PiFinder shows **Mount
connected**.  It has sent the GPS location and the time to the mount and started
sidereal tracking.  With **Tracking** Off, it has stopped the tracking instead.  A
parked mount stays parked, with no tracking: unpark it with **7** (see **Park the
mount** below).

The PiFinder syncs the mount to the first plate solve after the connect, while the
mount does not move, and shows **Mount synced**.  Before each goto it syncs the mount
again to the last plate solve, if that solve is at most 5 seconds old.  You do not need
to sync the mount yourself.  To sync it by hand, use **SYNC** in the marking menu of
the mount page.

On an object's detail screen, the number keys control the mount:

===========  ==================================================================
Key          Action
===========  ==================================================================
**1**        Next: show the next object of the list, and ask for the
             **square** key that starts the goto to it (see **Next and
             Prev** below).  Hold **1** for Prev: the previous object.
             Without a connected mount: connect the mount.
**5**        Goto the object on the screen, and open the mount page.
**7**        Park the mount, or unpark a parked mount.  Confirm with the
             **square** key (see **Park the mount** below).  Hold **7**
             to turn tracking on or off (see **Tracking** below).
**0**        Stop the mount.
**8** **2**  Move up or down in the view by one step.
**4** **6**  Move left or right in the view by one step.
**3** **9**  Make the step smaller or larger.  This also sets the speed of a
             held arrow.
===========  ==================================================================

The first step is 20% of the eyepiece field of view.  One press moves the telescope by
one step: with a step of 14.6', the object moves 14.6 arcminutes in the eyepiece.

Directions
   By default the direction keys follow the eyepiece view: **8** moves the telescope
   towards what you see at the top of the eyepiece, and **4** towards what you see on
   the left.  The PiFinder works out the view from the last plate solve and the
   telescope's image settings (flip and flop), the same way it turns the object
   images.  Before the first plate solve, and with the **Arrows** setting at
   **Compass**, the keys use north up and east left.  The mount page shows which
   compass direction each key moves to now, for example **↑ S**.

A goto (**5**) opens the mount page.  You can also press the **square** key until it
shows, or use the marking menu.  Its top band shows what the mount
does now, for example **SLEWING 12.4°** with the distance to the object, the step size,
and a bar that fills while the mount slews.  Below the band is a map of the keypad: each
function is where its key is, with **GOTO** in the middle, the four directions around it
and **STOP** across the bottom.  A key flashes when you press it.

Key **1** shows **Next** bright and **Prev** dim.  Key **7** shows **Park** (or
**Unpark**) bright and **Track** dim.  The dim word is what a long press does.  On
this page the progress messages
do not pop up, because the band shows them; warnings still pop up.  The **Mount** page
of the web interface shows the same status.

Next and Prev
   Press **1** to see the next object of the list.  Hold **1** for about a second to
   see the previous object: while you hold it, **Prev** is bright and **Next** dim.
   The mount does not move yet.  The mount page opens, and for 10 seconds its band
   asks, for example **GOTO NGC 7000?** (or **GOTO NEXT?** when the name is too long),
   and key **5** shows inverted.  Press the **square** key to start the goto, as with
   **5**.

   During this question, **1**, a long press of **1**, and the **down** and **up**
   arrows step on through the list.  Each step shows the new object and starts the 10
   seconds again, so you can skip objects.  A held arrow makes one step.  **Left** and
   **right** do nothing.  Another number key, leaving the page, or 10 seconds without
   a key cancels.  **0** cancels and stops the mount.  At the end or the start of the
   list the PiFinder shows **End of list** or **Start of list**.

   On the keypad, Prev comes when you have held **1** for about a second, and the
   release does not also give Next.  On the web remote, press **Long** and then **1**.
   On a computer keyboard (``--keyboard local``) and in the window of a desktop
   display, **x** is Prev.  The long press of **7** works the same way: hold **7** on
   the keypad, press **Long** and then **7** on the web remote, or press **u** on a
   computer keyboard.

On the mount page the arrow keys (and the rev 4 joystick) move the mount like **8**,
**2**, **4** and **6**: a short press moves one step.  Hold an arrow to move the mount
continuously; it stops when you let go, and after 30 seconds at the latest.  The key
shows inverted while you hold it, and the band shows **MOVING**.  The speed of a held
arrow follows the step: a small step selects a slow slew rate of the mount, a large
step a fast one.  The band shows the rate next to the step, for example **step 12.0' ·
Centering**.  A step of 1' or less uses the slowest rate, a step of 5° or more the
fastest.  A mount without slew rates moves at its own speed.  On an alt-az mount (for
example the AZ-GTi in alt-az mode), holding an arrow moves one step, because INDI
moves these mounts in altitude and azimuth, not in sky directions.  So **LEFT** moves
the mount on this page and does not go back.  To leave the page, press the **square**
key.

Hold the **square** key on the mount page for its marking menu:

- **SYNC** (up): sync the mount to the last plate solve.  A parked mount gets no
  sync: the PiFinder shows **Mount parked**.
- **SETUP** (right): the Mount Control settings.  **Arrows** and **Reset step** are
  there.
- **STATUS** (down): the mount status page (see **Mount status** below).
- **HELP** (left): the help of the mount page.  It shows the keys and the marking
  menu.  **Up** and **down** page through the help, and the other keys close it.

To connect a connected mount again, use **Reconnect** in the Mount Control settings.

Mount status
   The status page shows what the PiFinder knows about the mount.  Open it with
   **STATUS** in the marking menu of the mount page, or with **Mount status** in
   the Mount Control settings.  **Up** and **down** scroll.  Each line has one value,
   in groups:

   - **Connection**: the state (**Connected**, **Not connected**, **Connecting** or
     **Parked**), the time since the connect, the mount, the USB port or the network
     address, and the baud rate of a USB mount.
   - **Driver**: the INDI driver and its version, the firmware name, number and date
     (OnStep), and the mount type (alt-az or equatorial).
   - **Tracking**: tracking on or off as the mount reports it, the track mode
     (sidereal, lunar, solar or a custom rate) and the pier side.
   - **Position**: the RA and Dec of the mount (of date), the altitude and the
     azimuth, the distance to the goto target, and the time and the age of the last
     sync.
   - **Settings**: the minimum altitude, the mount limit, keep centred and the slew
     rate of a held arrow.
   - **Faults**: the last fault and its time.

   A value that the mount driver does not give has no line.  With mount control off,
   the page shows only **Mount control off**.  The **Mount** page of the web interface
   shows the same values in a table.

When no mount is connected, the mount page is a connection screen instead.  It shows
why the mount is not connected (for example **Mount not found** or **No INDI
server**), the mount and the link that are set up, and two actions: **1 Connect** and
**2 Settings**.  **2** opens the Mount Control settings.  **0** still stops the mount,
because a goto can run while the PiFinder connects.  The other number keys do nothing
on this screen, and the arrow keys work as on the other pages of the object.

After each command, the PiFinder shows a short message: **Mount connected**,
**Slewing**, **Target reached**, **Refining 1/3**, **On target**, **Mount synced**,
**Mount stopped**, **Parking**, **Unparked**, **Tracking on**, **Tracking off**, or
the step, for example **North 14.6'**.  These messages show on every screen except the
mount page.  A fault shows as a warning, for example **Mount not found** or **Goto
failed!**.

After a goto, the PiFinder waits for a plate solve that was taken after the mount
stopped.  If the object is more than 0.01° from the center, the PiFinder syncs the
mount and moves again, at most three times.  It then shows **On target** or
**Refine stopped**.
After a manual move the band shows **TRACKING** and the distance to the object,
because the object is no longer in the center.

Keep centred
   With **Keep centred** On (Mount Control settings, or the **Mount** page of the web
   interface), the PiFinder keeps watching the object after **On target**.  When two
   plate solves in a row show the object more than a quarter of the eyepiece field of
   view from the center (0.1° without an eyepiece), the PiFinder shows **Re-centring**,
   syncs the mount and moves it back to the object once.  It does this at most once a
   minute, not while the mount moves or is parked, and not below the altitude limit.
   A manual move, a held arrow or a sync ends it for this object, until the next goto.
   Drift compensation works as before; re-centring is in addition.  The default is
   Off.

Tracking
   With **Tracking** Off (Mount Control settings, or the **Mount** page of the web
   interface), the mount does not track.  The PiFinder stops the tracking after a
   connect, an unpark, a sync and each move, because some mounts start tracking at
   the end of a slew.  The band shows **NO TRACKING** where it shows **TRACKING** or
   **ON TARGET** with tracking on.  Drift compensation and **Keep centred** do not
   work while tracking is off, because the object moves away from the center.

   Hold **7** on an object's detail screen to turn the setting on or off with no
   confirmation.  While you hold it, **Track** is bright.  A short press of **7**
   still parks.  The long press does not park, and during a park or a goto question
   it only cancels the question.  Without a connected mount it does nothing and the
   PiFinder shows **Mount not connected**.  A parked mount gets the setting when you
   unpark it: the PiFinder shows, for example, **Tracking off** and **After unpark**.

   When you change the setting, the mount starts or stops tracking at once and the
   PiFinder shows **Tracking on** or **Tracking off**.  The mount stays connected.
   A parked mount gets the setting when you unpark it.  A follow of a moving object
   controls the tracking itself (see **Follow a moving object** below).  A change
   during a follow applies at its end.  A mount whose INDI driver has no tracking
   switch keeps its own tracking.  The setting does nothing there.  The default is
   On.

Track rate
   Tracking on uses the stored track rate.  A GoTo stores the rate of its object.
   With **Track Rate** at **Auto** (default), the Moon gets the lunar rate, the Sun
   gets the solar rate, and all other objects get the sidereal rate.  **Sidereal**,
   **Lunar** and **Solar** apply at once and to each GoTo.  **Auto** applies at the
   next GoTo.  With tracking off, the PiFinder stores the rate and sends it when
   tracking goes on.  A mount without the lunar or solar mode gets custom rates from
   the PiFinder.  If the mount cannot track at the rate, the PiFinder shows **No
   such track rate**, and the mount tracks at the sidereal rate.  The band shows a
   lunar or solar rate after the state, for example **TRACKING LUNAR**.

Follow a moving object
   Press **5** on a satellite to follow it.  A comet or an asteroid that moves 60
   arcseconds per hour or more also gets a follow.  Other objects, the planets and
   the Moon too, get a normal GoTo.  A follow needs the location and the time.

   A satellite moves fast, so the mount slews to a point ahead of it and waits
   there.  A satellite below the meet altitude gets a meet point on its next pass
   (see **Altitude limit** below).  The band shows the stage of the follow:

   - **FOLLOW SLEW**: the mount slews to the object or to a point ahead of it.
   - **MEET 2:13 20°SE**: the mount waits at the meet point.  The band shows the
     time to the meet, the altitude and the direction.
   - **FOLLOW IN 12S**: the mount waits for a fast object ahead of it.
   - **FOLLOWING**: the mount tracks the object with custom track rates.
   - **FOLLOW PASS**: the mount has no custom track rates.  It holds the aim
     point, and the object crosses the eyepiece.  Then the mount slews ahead again.

   A follow turns tracking on, also with **Tracking** Off.  In **FOLLOW PASS**,
   the PiFinder turns tracking off for an object that stays at one altitude and
   azimuth, such as a geostationary satellite.  At the end of the follow, the mount
   tracks as the **Tracking** setting says.

   During a follow, the arrow keys and **2**, **4**, **6** and **8** move the path
   of the object, not only the mount.  The follow then keeps the object where you
   put it.  The band shows the time correction, for example **FOLLOW +1.2S**.
   During the wait at a meet point, press an arrow when you see the satellite in
   the eyepiece.  The PiFinder then follows it at once and shows the time
   correction, for example **Seen +1.2s**.  More than two minutes before the meet
   time, it shows **Too early**.  At the end of the follow, the PiFinder stores the
   corrected orbit of the satellite and shows **Saved** and its name.

   The follow ends when the object is lower than 5°.  The PiFinder then shows the
   name and **set**, and the mount stops.  **0**, a GoTo, a park, a sync and a
   connect also end the follow.  The step keys **3** and **9** and a change of a
   setting do not end it.

Park the mount
   Press **7** with a connected mount.  The mount page opens.  For 10 seconds its band
   shows **PARK MOUNT?** and key **7** shows inverted.  Press the **square** key to
   park the mount: it moves to its park position, stops tracking, and the band shows
   **PARKED**.  Any other key, leaving the page, or 10 seconds without a key cancels
   the park.  **0** cancels it and stops the mount.  While the mount parks, **0** stops
   it.

   While the mount is parked, key **7** shows **Unpark**.  Press **7** and then the
   **square** key (**UNPARK MOUNT?**) to unpark the mount.  It then tracks again, if
   **Tracking** is On.  A parked mount does not goto or move: the PiFinder shows
   **Mount parked**.  The PiFinder also shows a park that you did with the hand
   controller.  A mount without a park position shows **Mount has no park**.

Altitude limit
   The PiFinder does not move the mount below the **Min altitude** (default 0°).  It
   needs the GPS location and the time for this check.  Without them, there is no
   check.

   - A goto to an object below the limit does not start.  The PiFinder shows
     **Target too low**.
   - A step that goes down to below the limit does not start.  The PiFinder shows
     **Altitude limit**.  A step up is always possible, so you can move the mount up
     when it is below the limit.
   - A held arrow that moves the mount down below the limit stops, with **Altitude
     limit**.
   - A satellite that is below the meet altitude gets a meet point.  The meet
     altitude is 20°.  With a limit of 20° or more, it is 1° above the limit, for
     example 31° for a limit of 30°.  The PiFinder then shows **Meet 31°** and
     **Altitude limit** at the start of the follow.  During the wait, the band
     shows the time, the altitude and the direction of the meet point.  The meet
     must come within **Max wait**.  If no pass reaches the meet altitude in that
     time, the follow does not start.  When the satellite is lower than 5°, the
     PiFinder then shows the next pass.  When the limit raised the meet altitude,
     it shows **Target too low**.
   - A follow ends at the limit.  An aim point below the limit gives **Target too
     low**.  An object that goes down below the limit gives **Altitude limit**, and
     the mount stops.

   This check is in addition to the limits of the mount itself.  With **Set mount
   limit** On, the PiFinder also writes the minimum altitude to the mount's own
   limit, after each connect and when you change the setting.  The PiFinder does this
   for OnStep, LX200 classic, ZWO AM5 and Pegasus NYX-101 mounts.  It uses the
   nearest value that the mount accepts: OnStep and NYX-101 take at most 30° and 0°,
   the AM5 from 0° to 30°.  Other mounts keep their own limit.  When you turn the
   setting Off, or select **Off** as the limit, the PiFinder does not put back the old
   limit of the mount.  Set it again with the hand controller or the mount's app.

What the PiFinder does to keep the mount safe
   - **0** sends a stop to the mount every time you press it, also when the
     PiFinder already shows **Stopped**.
   - When the PiFinder stops or restarts, it stops a slew and a held-arrow move
     first.  The mount keeps tracking.
   - When you change a mount setting or turn mount control off during a slew, the
     PiFinder stops the slew first.
   - When the PiFinder loses the connection to the mount software, it shows
     **Mount connection lost** and connects again.
   - When a stop, a goto or a sync fails three times, the PiFinder does not connect
     again by itself, because a new connection starts tracking.  Press **1** to
     connect again.


Troubleshooting
---------------

**Mount not found**
   Check the cable or the WiFi network, the port and the baud rate.  For WiFi, check
   that the PiFinder is on the mount's network.

**No WiFi in driver**
   The driver of the selected mount has no network connection.  Use USB, or select
   the WiFi model of your mount (for example "AZ-GTi Alt-Az WiFi").

**Mount not connected**
   You pressed **0** or **7**, but no mount is connected.  If the mount moves, use its
   hand controller or its own stop button.

**Select USB port**
   The port is **Auto**, and the PiFinder found no USB-serial device for the mount, or
   more than one.  Check the cable, or select the port of the mount.

**Target too low**, **Altitude limit**
   The goto or the move goes below the **Min altitude**.  See **Altitude limit** above.

**Mount connection lost**
   The mount software restarted, for example after a driver fault.  The PiFinder
   connects again.  Check the mount position before the next goto.

**Replug USB device**
   You turned mount control on or off, or you changed the USB port.  A USB device
   that is already plugged in keeps its old owner (the GPS software or the mount)
   until you plug it in again.

A USB GPS and a USB mount at the same time
   The GPS software takes every USB-serial port except the mount port.  With the port
   **Auto**, every USB-serial port except a u-blox GPS is a mount port, so a USB GPS of
   another make does not work.  Then select the port of the mount.  With two
   USB-serial cables, the numbers ``ttyUSB0`` and ``ttyUSB1`` can change when you
   plug them in.  On the **Mount** page of the web interface, set the port to the
   ``/dev/serial/by-id/...`` link of the mount: it does not change.  The built-in GPS
   of the PiFinder is not affected.

The mount does not go exactly to the object
   Mount controllers such as OnStepX can have their own pointing model.  It can
   disagree with the plate solve.  The refine step corrects small errors.  For large
   errors, clear the pointing model in the mount controller.
