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

You can also control the mount from SkySafari and other INDI clients (see
:ref:`mount_control:skysafari and other indi clients`).

OnStep (version 4) and OnStepX use the same INDI driver, **LX200 OnStep**.  We tested
OnStepX.  The PiFinder sends only standard INDI commands, so OnStep 4 should also
work.  If it does not, send the logs (see :doc:`troubleshooting`).

For a problem with the gotos or the point model, also send a telemetry recording.
From the main menu, select Tools, then Experimental, then Dev Tools, then Telemetry.
Start the recording before the gotos.  It has the positions that the mount reports, and
each goto, sync, point of the model and fault.  Your location is in a separate file,
``session.location``.


Connect the mount
-----------------

Use USB if your mount has it.  A USB mount does not use the WiFi.  Your phone can then
stay on the PiFinder's own network at the telescope.  At home the PiFinder can join your
home WiFi for updates.

USB
   Connect a USB cable from the mount controller to the PiFinder.  The port is
   **Auto** by default: the PiFinder finds the USB device of the mount itself, also
   when a USB GPS is plugged in.  You can also select a port.  The PiFinder then uses
   only that port.  It is usually ``/dev/ttyUSB0`` (most USB-serial cables and ESP32
   boards) or ``/dev/ttyACM0`` (boards with native USB, such as a Teensy).  OnStep
   uses 9600 baud.

WiFi, mount as access point
   The mount makes its own WiFi network.  OnStep and OnStepX use ``192.168.0.1``,
   port ``9999``.  The SkyWatcher AZ-GTi uses ``192.168.4.1``, port ``11880``.  The
   Nexus DSC uses ``10.0.0.1``, port ``4060``.  For
   another address, type ``host:port`` on the **Mount** page of the web interface.
   Join the mount's network from the PiFinder: see :doc:`connectivity` for client
   mode.

   In client mode the PiFinderAP network stops.  To use the web interface or
   SkySafari, join your phone to the mount's network too, and use the PiFinder's IP
   address from the Status screen.  The mount's network has no internet, so do
   software updates at home first.

WiFi, mount in station mode
   The mount joins the PiFinder access point.  The **Mount** page of the web
   interface lists the devices on the PiFinder WiFi.  Select the mount there to use
   its address.


ServoCat
~~~~~~~~

.. note::

   We tested the two ways below only with a simulated mount.  Stay near the telescope,
   and send the logs if it does not work (see :doc:`troubleshooting`).

The ServoCat moves the motors.  It does not know where the telescope points.  A digital
setting circle on its **DSC** port, for example a Nexus DSC, tells it the position and the
tracking rates.  So the Nexus stays connected, and it must be aligned before a goto.  The
alignment does not have to be exact: the PiFinder plate solves after each goto and removes
the error.

Before the first goto
   - On the Nexus, select **Find**, then **From Planetarium**.
   - On the hand controller of the ServoCat, turn **Local Sync** off.  It adds its own
     offset to each goto.  This also turns off **AutoLOCK**.

Through the Nexus (try this first)
   The PiFinder sends the goto to the Nexus over WiFi, as SkySafari does.  The Nexus sends
   it to the ServoCat through its USB port.  So two cables are necessary: the serial cable
   to the **DSC** port, and the USB cable from the Nexus to the **PC** port.  Select the
   mount **Nexus DSC**.  The PiFinder can align the Nexus for you: see `Nexus DSC`_.  This
   way has no arrow control: use the hand controller for small moves.  Connect SkySafari to
   the PiFinder, not to the Nexus.  A Nexus DSC Pro possibly accepts only one WiFi device.

Directly to the ServoCat
   Connect the **PC** port of the ServoCat to the PiFinder with USB, at 9600 baud, and
   select the mount **ServoCat** (StellarCAT).  A ServoCat without a USB port needs a
   USB-serial cable.  The ServoCat needs firmware 6.1 or later.  The PC port is then not
   free for the Nexus, so the Nexus cannot send the gotos of SkySafari.  Send them through
   the PiFinder.  The ServoCat has no sync: the PiFinder keeps an offset, as with **Mount
   sync** Off.

In both ways the PiFinder cannot set the track rates, so it cannot follow a satellite.
When an object drifts away, turn on **Keep centred**.


Set up the mount
----------------

You can set up the mount on the PiFinder or in the web interface.  The settings
apply at once.  The PiFinder does not restart.

With **Mount Control** set to Off, the PiFinder runs no INDI software, and a USB GPS on
any USB port works as usual.

On the PiFinder
   From the main menu, select Tools, then Equipment, then Mount.  With **Mount
   Control** set to Off, only the first two items have an effect.  The others are
   dark.  The menu has these items:

   - **Mount Type**: Alt/Az or Equatorial (see **Mount Type** below).
   - **Mount Control**: On or Off.  On: the PiFinder drives the mount.  Leave it Off
     when you push the telescope or drive the mount with its own hand controller.
   - **Mount status**: the status page of the mount (see **Mount status**
     below).
   - **Select mount**: select the manufacturer, then the model.  The PiFinder then
     asks for the **Mount Type**.
   - **Arrows**: what the direction keys move to, the eyepiece view or the
     compass (see `Use the mount`_).
   - **Reset step**: the step goes back to 20% of the eyepiece field of view.
   - **Tracking**: On (default) or Off (see **Tracking** below).
   - **Mount sync**: On (default) or Off.  Off: the PiFinder never syncs the
     mount (see **Mount sync** below).
   - **Point model**: Off (default), PiFinder or OnStep.  A correction of each goto
     for the tilt and the cone error of the mount (see **Point model** below).
   - **Build model**: measure the errors of the mount for the point model.
   - **Align Nexus**: align a Nexus DSC (see `Nexus DSC`_).
   - **Track Rate**: Auto (default), Sidereal, Lunar or Solar (see **Track rate**
     below).
   - **Max wait**: the longest wait for a satellite at its meet point.  Values: 15
     min, 30 min (default), 1 h, 2 h (see **Follow a moving object** below).
   - **Connection**: USB or WiFi.
   - **WiFi Address**: the default of a common mount access point, or the driver
     default.  For another address, use the web interface.
   - **Port** and **Baud Rate**: for USB.  **Auto** finds the mount port at each
     connect.  OnStep and most mounts use 9600 baud.
   - **Reconnect**: connect the mount again.  Use it when the PiFinder shows the
     mount as connected but the mount does not answer.  A parked mount stays parked.
   - **Min altitude**: the lowest altitude for a goto or a manual move (see
     **Altitude limit** below).  Default 0°.
   - **Max altitude**: the highest altitude for the mount (see **Altitude limit**
     below).  Default Off.  Set it when the telescope can hit the mount or the tripod
     at a high altitude.
   - To enter an altitude limit, type the number of degrees, or press **UP** and
     **DOWN** to change it by 1°.  **-** deletes a digit.  An empty number is
     **Off**.  Press **RIGHT** or **SQUARE** to save, or **LEFT** to cancel.  The
     minimum must be below the maximum.
   - **Set mount limit**: On or Off (default).  On: the PiFinder also writes the
     minimum altitude to the mount's own limit.
   - **Keep centred**: On or Off (default).  On: the PiFinder centres the object
     again when it drifts away after a goto (see **Keep centred** below).

Mount Type
   Tell the PiFinder how your telescope stands now:

   - **Alt/Az**: one axis points straight up.
   - **Equatorial**: one axis points at the celestial pole.

   The Push-To numbers use this setting too.  The PiFinder asks for the Mount Type
   when you turn **Mount Control** on or select another mount.  It does not connect the
   mount without an answer.  For a SkyWatcher mount, the answer also selects the INDI driver.  With
   the wrong answer, the mount goes to wrong places.  Change the answer when you put
   the mount in the other position.  Some mounts, for example the OnStep mounts and the
   ZWO AM5, have their own setting for this.  Set it to the same type.

In the web interface
   In the menu of the web interface, open **Observe**, then **Mount**.  The page has the same settings
   except **Arrows**.  It has no **Reset step** and no **Reconnect**.  The limit
   settings are **Minimum altitude**, **Maximum altitude** and **PiFinder overrides mount limits**.  The
   page also has a free field for the USB port (for example a
   ``/dev/serial/by-id/...`` link), a free field for the WiFi address
   (``host:port``) and the **presets**.  With a connected mount, it has a **Park**
   button, or an **Unpark** button when the mount is parked.  The browser asks you
   to confirm a park or an unpark.

Presets
   A preset sets the mount, the connection, the port, the baud rate and the
   address with one click.  It does not turn mount control on or off.  The PiFinder
   has built-in presets for OnStep (WiFi and USB), the AZ-GTi (WiFi), the Nexus DSC (WiFi) and the INDI
   telescope simulator.  To make your own preset, set up the mount on the page, type
   a name and click **Save as preset**.  If your preset has the name of a built-in
   preset, your preset replaces it.  Delete your preset to get the built-in preset
   back.


Use the mount
-------------

Before the first night
   - Set the limits in the mount controller: horizon, overhead and meridian.  The
     PiFinder checks only the **Min altitude** and the **Max altitude** (see
     **Altitude limit** below).  The **Max altitude** is Off until you set it.  For
     the other limits it relies on the mount.
   - The goto speed is the setting of the mount controller.  The PiFinder does not
     change it.
   - Set up the mount controller with its own app first if you want, for example
     OnStep Controller 2.  The controller keeps the settings.  Then close the app
     fully, so that it is not connected any more.  An app that stays connected to
     the mount can stop the PiFinder from connecting.

At the start of a night, put the mount at its home position, as the mount controller
expects.  The PiFinder does not set the home position, and it does not change the
pointing model of the mount.  Then turn mount control on.

The PiFinder connects the mount when you turn mount control on, and when it boots
with mount control on.  When the mount is connected, the PiFinder shows **Mount
connected**.  At the connect, the PiFinder sends the location and the time to the
mount.  It then applies the **Tracking** setting (see **Tracking** below).  With
**Tracking** On, the mount tracks.  With **Tracking** Off, the mount stops tracking.
A connect does not unpark the mount.  A parked mount stays parked and does not
track.  To unpark it, press **7** and then **SQUARE** (see **Park the mount** below).

The PiFinder syncs the mount to the first plate solve after the connect, while the
mount does not move, and shows **Mount synced**.  Before each goto it syncs the mount
again to the last plate solve, if that solve is at most 5 seconds old.  You do not need
to sync the mount yourself.  To sync it by hand, use **SYNC** in the Quick Menu of
the mount page.
With **Mount sync** Off, the PiFinder sends no sync.  It keeps an offset instead
and shows **Offset set** (see **Mount sync** below).

On an object's detail screen, the number keys control the mount:

===========  ==================================================================
Key          Action
===========  ==================================================================
**1**        Next: show the next object of the list, and ask for
             **SQUARE**, which starts the goto to it (see **Next and
             Prev** below).  Press and hold **1** for Prev: the previous
             object.  Without a connected mount, on the other pages of the
             object: connect the mount.
**5**        Goto the object on the screen, and open the mount page.
**7**        Park the mount, or unpark a parked mount.  Confirm with
             **SQUARE** (see **Park the mount** below).  Press and hold
             **7** to turn tracking on or off (see **Tracking** below).
**0**        Stop the mount.
**8** **2**  Move up or down in the view by one step.
**4** **6**  Move left or right in the view by one step.
**3** **9**  Make the step smaller or larger.  This also sets the speed of a
             held arrow.
===========  ==================================================================

The first step is 20% of the eyepiece field of view.  One press moves the telescope by
one step: with a step of 14.6', the object moves 14.6 arcminutes in the eyepiece.
When you select another eyepiece with **+** or **-**, the step goes back to 20% of its
field of view.

The image page of the object is different.  There the keys **1** to **9** start the
entry of an eyepiece focal length, and they do not control the mount.  **0** still stops
the mount.  It is a digit only as the second key of a focal length: **2** then **0** is
a 20 mm eyepiece.

Directions
   By default the direction keys follow the eyepiece view: **8** moves the telescope
   towards what you see at the top of the eyepiece, and **4** towards what you see on
   the left.  The PiFinder works out the view from the last plate solve and the
   telescope's image settings (flip and flop), the same way it turns the object
   images.  Before the first plate solve, and with the **Arrows** setting at
   **Compass**, the keys use north up and east left.  The mount page shows which
   compass direction each key moves to now, for example **↑ S** or **↑ NE**.

The mount page
   A goto (**5**), Next (**1**) and a park (**7**) open the mount page.  You can also
   press **SQUARE** until the mount page shows.  It comes after the contrast page.

   .. image:: images/mount_control/band_slewing.png
      :width: 45%
   .. image:: images/mount_control/band_on_target.png
      :width: 45%

   The top band shows what the mount does now, for example **SLEWING 12.4°** with the
   distance to the object.  The line below it shows the step and the slew rate of a
   held arrow.  While the mount slews, a bar below the line fills.  Below the band is
   a map of the keypad.  Each function is where its key is, with **GOTO** in the
   middle, the four directions around it and **STOP** across the bottom.  A key
   flashes when you press it.

   Key **1** shows **Next** bright and **Prev** dim.  Key **7** shows **Park** (or
   **Unpark**) bright and **Track** dim.  The dim word is what a press and hold does.
   On this page the progress messages do not pop up, because the band shows them.
   Warnings still pop up.  The **Mount** page of the web interface shows the same
   status.

Status band
   The band shows one of these texts:

   =================  ==============================================================
   Band               Meaning
   =================  ==============================================================
   **NOT CONNECTED**  No mount is connected.  The page is the connection screen (see
                      below).
   **CONNECTING**     The PiFinder starts the driver and connects the mount.
   **TRACKING**       The mount is connected and waits for a command.  After a
                      manual move, the band also shows the distance to the object.
   **NO TRACKING**    The same as **TRACKING**, with **Tracking** Off.
   **SLEWING**        The mount moves to the object.  The band shows the distance.
   **REFINING 1/3**   The mount stands still.  The PiFinder waits for a plate solve
                      and then corrects the position.  The number counts the rounds.
   **ON TARGET**      The plate solve shows the object at the center, within 0.01°.
   **MOVING**         You hold an arrow, and the mount moves.
   **STOPPED**        A stop or a fault ended the move.
   **PARKED**         The mount is parked, or it moves to its park position.
   **NO STATUS**      The mount control software does not answer.  The page is the
                      connection screen.
   =================  ==============================================================

   .. image:: images/mount_control/band_tracking.png
      :width: 45%
   .. image:: images/mount_control/band_no_tracking.png
      :width: 45%

   .. image:: images/mount_control/band_refining.png
      :width: 45%
   .. image:: images/mount_control/band_moving.png
      :width: 45%

   The diagram shows how the band changes.  During a move, **0** stops the mount, and
   the band shows **STOPPED**.  On **ON TARGET** and **STOPPED**, the keys work as on
   **TRACKING**.  A fault shows as a warning, and the band then shows
   the state that the fault leaves, for example **TRACKING** after **Refine
   stopped**.

   .. mermaid::
      :caption: The texts of the status band and the events that change them.

      flowchart TD
          NC["NOT CONNECTED"] -->|select Connect, boot, Mount Control On| CON["CONNECTING"]
          CON -->|connect fails, warning| NC
          CON -->|mount connected| TR["TRACKING or NO TRACKING"]
          CON -->|mount is parked| PK["PARKED"]
          TR -->|press 5, or 1 then SQUARE| SL["SLEWING"]
          SL -->|mount at the object| RF["REFINING n/3"]
          RF -->|object off center, sync and move| SL
          RF -->|object at the center| OT["ON TARGET"]
          RF -->|3 rounds or no solve| OF["OFF TARGET or NO PLATE SOLVE"]
          OF -->|press 5| SL
          OT -->|Keep centred, object drifts| RF
          TR -->|hold an arrow| MV["MOVING"]
          MV -->|release the arrow| TR
          SL -->|press 0| ST["STOPPED"]
          ST -->|press 5| SL
          TR -->|press 7 then SQUARE| PK
          PK -->|press 7 then SQUARE| TR
          TR -->|connection lost, warning| CON

Next and Prev
   Press **1** to see the next object of the list.  Press and hold **1** for about a
   second to see the previous object.  While you hold it, **Prev** is bright and
   **Next** dim.  The mount does not move yet.  The mount page opens, and for 10
   seconds a popup box asks, for example **GoTo M 31? 43°**.  The number is the
   altitude of the object.  It shows when the PiFinder knows the location and the
   time.  A long name is cut.  The line below says that **SQUARE** starts the goto
   and that the arrows step through the list.  The band above the box shows the
   status of the mount.  Press **SQUARE** to start the goto, as with **5**.

   .. image:: images/mount_control/goto_question.png
      :width: 45%

   During this question, **1**, a press and hold of **1**, and the **DOWN** and
   **UP** arrows step on through the list.  Each step shows the new object and starts
   the 10 seconds again, so you can skip objects.  A held arrow makes one step.
   **LEFT** and **RIGHT** do nothing.  Another number key, leaving the page, or 10
   seconds without a key cancels the question.  **0** cancels it and stops the
   mount.  At the end or the start of the list the PiFinder shows **End of list** or
   **Start of list**.

   On the keypad, Prev comes when you have held **1** for about a second, and the
   release does not also give Next.  On the web remote, press **Long** and then **1**.
   On a computer keyboard (``--keyboard local``) and in the window of a desktop
   display, **x** is Prev.  The long press of **7** works the same way: hold **7** on
   the keypad, press **Long** and then **7** on the web remote, or press **u** on a
   computer keyboard.

With a connected mount, the arrow keys on the mount page (and the rev4 joystick) move
the mount like **8**, **2**, **4** and **6**.  A short press moves one step.  For this
reason **LEFT** moves the mount on this page and does not go back.  To leave the page,
press **SQUARE**.

Press and hold an arrow to move the mount without a stop.  The mount stops when you
let go, and after 30 seconds at the latest.  The key shows inverted while you hold
it, and the band shows **MOVING**.  The speed of a held arrow follows the step.  A
small step selects a slow slew rate of the mount, a large step a fast one.  A step of
1' or less uses the slowest rate, a step of 5° or more the fastest.  The line below
the band shows the rate next to the step, for example **step 14.6' · 8x**.  A mount
without slew rates moves at its own speed.

An alt-az mount (for example the AZ-GTi in alt-az mode) moves up, down, left, right or
diagonally.  The PiFinder selects the movement that is closest to the direction of the
arrow, so the object can move a little to the side.  With the SkyWatcher alt-az driver
(AZ-GTi), one axis can turn slower than the other, and the movement is closer to the
arrow.  This starts when the PiFinder knows the direction of both axes.  At the first
long press, the mount
can go the wrong way for a moment.  The PiFinder then turns the movement around and
remembers the direction for this mount.  Without a location and a time, a held arrow
moves an alt-az mount one step.

Quick Menu
   Hold **SQUARE** on the mount page to open its Quick Menu:

   - **SYNC** (up): sync the mount to the last plate solve.  A parked mount gets no
     sync: the PiFinder shows **Mount parked**.
   - **SETUP** (right): the Mount Control settings.  **Arrows** and **Reset step**
     are there.
   - **STATUS** (down): the mount status page (see **Mount status** below).
   - **HELP** (left): the help of the mount page.  It shows the keys and the Quick
     Menu.  **UP** and **DOWN** page through the help, and the other keys close it.

   .. image:: images/mount_control/quick_menu.png
      :width: 45%
   .. image:: images/mount_control/help_keys.png
      :width: 45%

To connect a connected mount again, use **Reconnect** in the Mount Control settings.

Mount status
   The status page shows what the PiFinder knows about the mount.  Open it with
   **STATUS** in the Quick Menu of the mount page, or with **Mount status** in
   the Mount Control settings.  It opens as an overview, with one line for each group
   and its state.  A triangle marks each group.  **UP** and **DOWN** select a line, and
   **RIGHT** opens the group.
   **LEFT** closes the group, or leaves the page.  The groups are:

   - **Connection**: the state (**Connected**, **Not connected**, **Connecting** or
     **Parked**), the time since the connect, the mount, the USB port or the network
     address, and the baud rate of a USB mount.
   - **Driver**: the INDI driver and its version, the firmware name, number and date
     (OnStep), and the Mount Type (alt-az or equatorial).
   - **Tracking**: tracking on or off as the mount reports it, the track mode
     (sidereal, lunar, solar or a custom rate) and the pier side.
   - **Position**: the RA and Dec of the mount (of date), the altitude and the
     azimuth, the distance to the goto target, and the time and the age of the last
     sync.  With **Mount sync** Off, the RA and Dec are the sky position (the mount
     position minus the offset), and the offset shows as **Offset RA** and **Offset
     Dec**.
   - **Settings**: the minimum and maximum altitude, the mount limit, keep centred, mount
     sync, the point model and the slew rate of a held arrow.
   - **PiFinder model** or **OnStep model** (**Point model** when it is off): the state,
     for example **Ready**, **Not built**,
     **Learning** (not yet good for the whole sky) or **Not complete** (the mount
     waits for more points).  With the PiFinder model: the number of points, the mean
     error, the expected error, the tilt, the cone error and the time since the last
     point.  With the OnStep model: the tilt that the mount
     reports, and if the mount has stored the new model.  After a build: the result,
     the time, the number of places with a plate solve, and the reason of a failure.
     **First slew** is how far the last goto ended from its target, before a refine
     round.  Compare it with **Point model** on and off to see how much the model
     helps.
   - **Faults**: the last fault and its time.

   A value that the mount driver does not give has no line.  With mount control off,
   the page shows only **Mount control off**.  The **Mount** page of the web interface
   shows the same groups.  **Show all** opens all of them, for a copy of the text.

   .. image:: images/mount_control/status_page_1.png
      :width: 45%
   .. image:: images/mount_control/status_page_2.png
      :width: 45%

Connection screen
   When no mount is connected, the mount page is a connection screen instead.  It
   shows why the mount is not connected (for example **Mount not found** or **No
   INDI server**), the mount and the link that are set up, and a menu with two
   items: **Connect** and **Settings**.  The menu works like the other menus of the
   PiFinder.  **Connect** is selected when the page opens.  Press **UP** and
   **DOWN** to scroll, and **RIGHT** to select.  **Connect** connects the mount, and
   the screen then shows **CONNECTING**.  **Settings** opens the Mount Control
   settings.  **LEFT** goes back.  **0** still stops the mount, because a goto can
   run while the PiFinder connects.  The other number keys do nothing on this
   screen.

   .. image:: images/mount_control/connect_screen.png
      :width: 45%

Messages
   The PiFinder shows short progress messages, for example **Mount connected**,
   **Slewing**, **Target reached**, **Refining 1/3**, **On target**, **Mount
   synced**, **Offset set**, **Re-centring**, **Mount stopped**, **Parking**, **Unparked**,
   **Tracking on** and **Tracking off**.  A step shows the direction and the step,
   for example **N 14.6'**.  A change of the step shows, for example, **Step
   7.3'**.  These messages show on every screen except the mount page.  A fault
   shows as a warning on every screen, for example **Mount not found** or **Goto
   failed!**.

After a goto, the PiFinder waits for a plate solve that was taken after the mount
stopped.  If the object is more than 0.01° from the center, the PiFinder syncs the
mount (or sets the offset, with **Mount sync** Off) and moves again, at most three
times.  It then shows **On target** or
**Refine stopped** with the reason.  On target, the PiFinder corrects the drift of the mount with
the plate solves (drift compensation).

When the refine stops, the mount keeps tracking.  The band of the mount page shows the
reason until the next command to the mount:

- **OFF TARGET** and a distance: the object is this far from the center.  The distance
  is from the last plate solve.
- **NO PLATE SOLVE**: the PiFinder found no plate solve after the mount stopped, for
  example because of clouds or a tree.

Press **5** to try again.  The telescope goes to the object on the screen.

After a manual move the band shows **TRACKING** and the distance to the object,
because the object is no longer in the center.

Keep centred
   With **Keep centred** On (Mount Control settings, or the **Mount** page of the web
   interface), the PiFinder keeps watching the object after **On target**.  When two
   plate solves in a row show the object at the same place, more than a quarter of the
   eyepiece field of view from the center (0.1° without an eyepiece), the PiFinder shows
   **Re-centring**.  The PiFinder does not sleep while the object is off center.
   It then syncs the mount and moves it back to the object in one refine round.  It
   does this at most once a minute, and not while the mount moves or is parked.  When
   the object is below the altitude limit, the PiFinder shows **Target too low** and
   stops to watch the object.  A manual move, a held arrow, a sync, a stop, a park, a
   connect or **Tracking** Off ends it for this object, until the next goto.
   Re-centring works in addition to the drift compensation.  The default is Off.

.. _mount-tracking:

Tracking
   With **Tracking** Off (Mount Control settings, or the **Mount** page of the web
   interface), the mount does not track.  The PiFinder stops the tracking after a
   connect, an unpark, a sync and each move, because some mounts start tracking at
   the end of a slew.  The band shows **NO TRACKING** where it shows **TRACKING** or
   **ON TARGET** with tracking on.  Drift compensation and **Keep centred** do not
   work while tracking is off, because the object moves away from the center.  The
   polar alignment turns tracking on for its RA turns and captures, also with
   **Tracking** Off (see :ref:`user_guide:polar alignment`).

   Press and hold **7** on an object's detail screen to turn the setting on or off
   with no confirmation.  On the mount page, **Track** is bright while you hold the
   key.  A short press of **7** parks.  A press and hold of **7** does not park.
   During a park or a goto question it only cancels the question.  Without a
   connected mount it does nothing.  On a parked mount, the PiFinder shows, for
   example, **Tracking off** and **After unpark**.

   .. image:: images/mount_control/key7_held.png
      :width: 45%

   When you change the setting, the mount starts or stops tracking at once and the
   PiFinder shows **Tracking on** or **Tracking off**.  The mount stays connected.
   A parked mount gets the setting when you unpark it.  A follow of a moving object
   controls the tracking itself (see **Follow a moving object** below).  A change
   during a follow applies at its end.  A mount whose INDI driver has no tracking
   switch keeps its own tracking.  The setting does nothing there.  The default is
   On.

Mount sync
   With **Mount sync** On (default), the PiFinder syncs the mount to the plate
   solves: after the connect, before each goto and in each refine round.

   With **Mount sync** Off (Mount Control settings, or the **Mount** page of the
   web interface), the PiFinder never sends a sync to the mount.  It keeps the
   difference between the position that the mount reports and the plate solve.
   This difference is the **offset**.  The PiFinder adds the offset to each goto
   and to each refine round.  **SYNC** in the Quick Menu sets the offset and
   shows **Offset set**.  The **Mount** status page shows the offset as **Offset
   RA** and **Offset Dec**.

   Use **Mount sync** Off when:

   - the mount has a pointing model that a sync can change, for example TPoint in
     TheSkyX for a Paramount;
   - the INDI driver of the mount does not sync correctly.

   The offset is one shift in RA and Dec.  It is correct near the place of its
   plate solve.  After a goto to a distant object, the refine rounds measure a
   new offset.  When you change the setting, the offset goes back to zero and
   the next plate solve syncs the mount or sets a new offset.  The mount stays
   connected.

Point model
   One sync or one offset is correct near one place in the sky only.  A mount that
   is not level, or a telescope that is not square to the mount (cone error), gives
   another error in each part of the sky.  The point model is a calculation that
   knows these errors.  With it, the first slew ends near the object, and the
   refine rounds have less to do.

   A model can be in three places:

   - The **PiFinder model** is in the PiFinder.  It works with every mount.
   - The **OnStep model** is in the controller of an OnStep or OnStepX mount.
   - The **INDI alignment** is in some INDI drivers.  The driver runs on the PiFinder,
     so this model is not in the mount.

   Use one model only.  Which ones you have depends on the mount:

   - **A mount that calculates its own position**, for example OnStep, OnStepX, iOptron
     or Celestron.  Its controller knows the sky and can have its own model.  With
     OnStep, select **PiFinder** or **OnStep**.  With another mount, select
     **PiFinder**.  Do a star alignment on the mount only when the mount needs one for
     a goto, and do it before the first goto with the PiFinder.
   - **A mount with a motor controller only**, for example the SkyWatcher AZ-GTi.  The
     mount knows only the angle of its motors.  The INDI driver calculates the
     position.  Select **PiFinder**.  The PiFinder then deletes the points of the
     INDI alignment.

   With **Point model** at **PiFinder**, the PiFinder calculates the model and
   applies it to each goto.  It works with every mount that reports its position.
   It does not change a pointing model inside the mount.  The menu then
   shows a dash at **Mount sync**, and the setting has no effect: the PiFinder does
   not sync the mount to each plate solve.  An alt-az mount gets one sync when its
   position is more than 1° off, because it calculates its tracking from that
   position.  The model stays correct after this sync.

   The INDI alignment, for example in the driver of the SkyWatcher AZ-GTi, keeps each
   sync as a **sync point** and changes each goto with these points.  A model
   cannot be correct on top of old sync points.  With **Point model** at
   **PiFinder**, the PiFinder deletes them before it learns or builds its model.
   With **Off** or **OnStep**, the PiFinder does not delete sync points.

   The model uses the **Mount Type**, and each type has its own model.

   This model learns from each goto.  You do not have to build it: after about four
   gotos to different parts of the sky, the first slew ends close.  A build is a
   quick start.  It gives the model points around the whole sky before the first
   goto.

   After four points, the model also learns when you move the mount with the arrow
   keys.  Stop at a place and wait for two plate solves.  The PiFinder uses the place
   only when the mount and the telescope stand still.  A place that does not fit the
   model changes nothing, until a second place shows the same difference.  This
   happens when a clutch slipped.  The model does not learn when you push the
   telescope by hand.

   When the mount moved without a command, the model corrects itself in the next
   gotos.  The **Mount** status page then shows **Mount moved** with the angle on the
   sky and the time.  A clutch that slipped, a tripod that moved, a restart of the
   mount and a sync from another app all look the same.  If it occurs again, tighten
   the clutches.  The page does not show a move below 0.5°.

   To build the model:

   #. Put the mount in its place for the night.  Do the polar alignment first.
   #. Set **Point model** to **PiFinder** or **OnStep**.
   #. Point the telescope at the open sky and wait for a plate solve.
   #. Select **Build model**.  It builds the model that you selected in **Point
      model**.  The page tells how many places the telescope goes to and how long it
      takes.
   #. Press **SQUARE** to start.  The telescope does not move before that.

   When the build cannot start, the page shows **Not started** and the reason, for
   example **No location** or **No plate solve**.  Wait for the GPS or the plate solve
   and press **SQUARE** again.

   .. warning::
      The telescope goes one time around the sky.  Make sure that it can move
      freely and that the cables are long enough.  Press **0** to stop the mount.

   The mount goes to six places between 35° and 65° altitude, and the PiFinder
   takes a plate solve at each one.  The page shows the place (**Point 3/6**), the
   distance to it, the minutes left and the number of places with a solve.  When you leave the page, the build goes on,
   and the band of the mount page shows **MODEL 3/6**.  A place without
   a plate solve, for example behind a tree, gets a second try 15° higher.
   When an alt-az mount stops on its way to a place, for example at a limit of the
   mount, the PiFinder goes there the other way around.

   Trees can hide a large part of the sky.  The PiFinder then looks for other places
   near the ones that had a plate solve, and the total number of places can change.
   An open part of about 60° of azimuth can be enough.  After three places in a row
   without a plate solve, the search ends.  At the
   end the PiFinder shows **PiFinder model** and the state of the model: **Ready**, or
   **Learning** with **Do more gotos**.  With fewer than four good points, or
   when the points do not agree, it shows **Failed** and keeps the last
   model.  With **Try an open place**, start again with the telescope at a more open
   part of the sky.

   The **Mount** status page shows the number of points, the mean error, the tilt
   and the cone error.  **Expected** is the error that you can expect in the part of
   the sky that the model knows least.  The state is **Learning** until the model is
   good enough for the whole sky, then **Ready**.

   With **Point model** at **OnStep**, the mount calculates and keeps the model.  This
   works with OnStep and OnStepX.  With another mount, the PiFinder shows **Mount
   has no model**.  The build differs in these points:

   - The mount first goes to its home position, because OnStep starts its model
     there.  Set the home position correctly before you build.
   - The start removes the old model of the mount.
   - The mount needs all its points.  When too few places have a plate solve, the
     PiFinder goes back to the last good place and gives it again.
   - One minute after the build, the PiFinder stores the model in the mount.  OnStep
     loads a stored model at an unpark.  Park the mount before you switch it off.
   - After a stop or a failed build, the mount has no model.  The gotos work as they
     do without a point model.  The PiFinder sends no syncs while the mount waits for
     more points, also with **Point model** at **Off**.  A new build or a restart of
     the mount ends this.
   - A park stores the model of the mount, also an empty one.  After a build that
     failed, do not park a mount whose old stored model you want to keep.

   These rules apply to the model of the PiFinder:

   - The model stays after a restart of the PiFinder or of the mount.  After 12
     hours, the first plate solve tells if the mount moved.  On a fixed pier the
     model stays.  After a new setup, the tilt starts again.  The PiFinder keeps the
     errors of the mount itself, such as the cone error, for the next nights.
   - Level the mount roughly at each new setup.  The tilt is then small, and the
     first slews end closer while the PiFinder learns it again.
   - Put the telescope and the PiFinder on the mount in the same way each night.  A
     PiFinder that moved on its bracket, or a tube that turned in its rings, changes
     errors that the model keeps, such as the cone error.  The PiFinder then needs
     some gotos to learn them again.  Also align the PiFinder with the eyepiece again
     when it moved on its bracket.
   - After these events, the model does not fit the mount any more:

     - the tripod or the mount moves;
     - you push the telescope while a clutch is loose, or a clutch slips;
     - the mount restarts or loses its power;
     - another app or the hand controller syncs the mount or does a star alignment.

     The screen then shows **Mount moved** (see above).  The first two gotos can be
     far off.  The model then corrects itself.  A new build does this faster.
   - You can move the mount with the arrow keys, with another app or with the hand
     controller.  This does not disturb the model.
   - **Align** in SkySafari does not sync the mount, when SkySafari is connected to
     the PiFinder.  See :doc:`skysafari`.
   - An RA turn of the :ref:`polar alignment <user_guide:polar alignment>` removes
     the tilt from the model, because the polar alignment changes it.
   - The model needs a location and a time.  Without them, the PiFinder uses the
     offset (see **Mount sync** above).
   - When the model is **Ready**, it also corrects the tracking after a goto.  The
     correction starts at once and continues when clouds stop the plate solves.
     Drift compensation corrects the rest.  The mount must accept custom track rates.
     OnStepX accepts them.  OnStep (version 4) does not.
     For the Moon and the Sun, the PiFinder adds the correction to the lunar or the
     solar rate.  There is no drift compensation at these rates.
     **Tracking** on the status page shows the correction.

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
   With **Next** or **Prev**, the popup box asks **Follow ISS?** for such an
   object, with no altitude, and **SQUARE** starts the follow.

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

.. _mount-park:

Park the mount
   Press **7** with a connected mount.  The mount page opens.  For 10 seconds a popup
   box asks **Park mount?**, and key **7** shows inverted.  Press **SQUARE** to park the
   mount.  It moves to its park position, stops tracking, and the band shows
   **PARKED**.  Any other key, leaving the page, or 10 seconds without a key cancels
   the park.  **0** cancels it and stops the mount.  While the mount parks, **0** stops
   it.

   .. image:: images/mount_control/park_question.png
      :width: 45%
   .. image:: images/mount_control/band_parked.png
      :width: 45%

   While the mount is parked, key **7** shows **Unpark**.  Press **7** and then
   **SQUARE** (**Unpark mount?**) to unpark the mount.  It then tracks again, if
   **Tracking** is On.  A parked mount does not goto or move: the PiFinder shows
   **Mount parked**.  The PiFinder also shows a park that you did with the hand
   controller.  A mount without a park position shows **Mount has no park**.

.. _mount-altitude-limit:

Altitude limit
   The PiFinder does not move the mount below the **Min altitude** (default 0°).  It
   needs the GPS location and the time for this check.  Without them, there is no
   check.

   - A goto to an object below the limit does not start.  The PiFinder shows
     **Target too low**.
   - A step that goes down to below the limit does not start.  The PiFinder shows
     **Altitude limit**.  A step up is always possible, so you can move the mount up
     when it is below the limit.
   - A held arrow that moves the mount down stops before the limit, with **Altitude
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

   With a **Max altitude**, the PiFinder also keeps the mount below that altitude.
   Some mounts have no such limit of their own, for example a SkyWatcher alt-az mount.

   - A goto to an object above the limit does not start.  The PiFinder shows
     **Target too high**.  A follow of such an object does not start either.
   - A step up to above the limit does not start.  A move down is always possible.
   - A held arrow that moves the mount up stops before the limit, with **Altitude
     limit**.
   - A goto with a path that goes above the limit stops too.
   - The mount stops at the limit when it tracks or follows an object that rises.  The
     tracking then goes off, so that the mount does not continue.  The next goto
     starts the tracking again.

   A held arrow slows down near a limit.  At the fastest rate, this starts about 6
   degrees before the limit.  The mount then stops about 0.2 degrees before the limit.
   A fast arrow that you press near a limit starts at a slower rate.  A mount without
   slew rates cannot slow down.  It stops earlier, up to 5 degrees before the limit.

   Near a limit, the PiFinder asks the mount for its position four times each second.
   In all other cases, the mount uses its normal rate, about one time each second.

   The PiFinder calculates the distance that the mount needs to stop.  It cannot
   know how fast your mount stops.  Set the limit a few degrees below the altitude
   where the telescope hits the mount, and try it with your hand at the power switch.
   The PiFinder does not write this limit to the mount.

   This check is in addition to the limits of the mount itself.  With **Set mount
   limit** On, the PiFinder also writes the minimum altitude to the mount's own
   limit, after each connect and when you change the setting.  The PiFinder does this
   for OnStep, LX200 classic, ZWO AM5 and Pegasus NYX-101 mounts.  It uses the
   nearest value that the mount accepts.  OnStep takes at most 30°, the NYX-101 at
   most 0°, and the AM5 from 0° to 30°.  Other mounts keep their own limit.  When you turn the
   setting Off, or select **Off** as the limit, the PiFinder does not put back the old
   limit of the mount.  Set it again with the hand controller or the mount's app.

What the PiFinder does to keep the mount safe
   - **0** sends a stop to the mount every time you press it, also when the
     PiFinder already shows **Stopped**.
   - When the PiFinder stops or restarts, it stops a slew and a held-arrow move
     first.  The mount keeps tracking.
   - When you turn mount control off or change the mount, the connection, the port,
     the baud rate or the address during a slew, the PiFinder stops the slew first.
     **Min altitude**, **Max altitude**, **Set mount limit**, **Keep centred** and **Tracking** change
     with no new connect and do not stop the slew.
   - When the PiFinder loses the connection to the mount software, it shows
     **Mount connection lost** and connects again.  This connect does not change
     the tracking of the mount.
   - When a stop or a sync fails three times, the PiFinder shows **Cannot stop
     mount!** or **Cannot sync mount!**.  The band then shows **NOT CONNECTED**, and
     the PiFinder does not connect again by itself.  To connect again, select
     **Connect** on the connection screen.
   - When a goto fails three times, the PiFinder shows **Goto failed!** and stops
     the mount.
   - When the mount refuses a goto, the PiFinder shows the reason that the mount
     gives: **Target too low**, **Target too high**, **Outside mount limits** or
     **Mount parked**.  For another reason it shows **Goto failed!**.  The log keeps
     the message of the mount.


SkySafari and other INDI clients
--------------------------------

SkySafari 7, KStars and other INDI clients can control the mount through the PiFinder.
The setup and what each client function does are in :ref:`skysafari:indi connection`.

The client connects to the PiFinder, not to the mount.  The PiFinder holds the
connection to the mount.  Do not connect SkySafari or another app to the mount
directly at the same time.

The mount itself is not on the network.  To control the mount directly, for example with
KStars/Ekos, turn on Mount Network.  From the main menu, select Settings, then Advanced,
then Mount Network.  While mount control is on, the INDI server of the mount then accepts
clients on port 7625.  A client there moves the mount without the PiFinder, so the
PiFinder does not center the object.


Nexus DSC
---------

The PiFinder sends the goto to the Nexus DSC over WiFi, and the Nexus controls the
`ServoCat`_.  We tested this only with a simulated Nexus.  Stay near the telescope, and
keep a hand on the power switch of the ServoCat.

Before you start
   #. Connect the USB port of the Nexus to the PC port of the ServoCat.  On the Nexus,
      set **Settings > Communications > USB** to ServoCAT, 9600 baud, and the WiFi
      protocol to **LX200** with the epoch **JNow**.
   #. On the Nexus, select an alignment method with two stars and without the altitude
      reference.
   #. On the Nexus, select **Find > From Planetarium**.
   #. Connect the PiFinder to the WiFi of the Nexus (see :doc:`connectivity`).  Close
      SkySafari and the other apps that use the Nexus.
   #. On the PiFinder, open **Select mount** and select **Astro Devices**, then
      **Nexus DSC**.  This also sets the connection to WiFi.

Align the Nexus
   After each start, the Nexus must learn where the telescope points.  The PiFinder does
   this with two plate solves.  You do not have to find or center a star.  The PiFinder
   needs a location and the time.

   #. Point the telescope at about 45° above the horizon.
   #. Open **Align Nexus** and press **SQUARE**.  Do not move the telescope until the
      page shows **Place 2/2**.
   #. Push the telescope sideways by hand, 60° or more.  The page shows the angle.
   #. Hold still.  The page shows **Nexus aligned**, and the PiFinder connects the mount.

   Press **0** to stop.  The PiFinder does not connect a Nexus that is not aligned,
   because a goto would go to a wrong place.  You can also align the Nexus with its own
   menu.  The PiFinder then connects the mount by itself after a few seconds.

   **Already aligned** means that the Nexus has an alignment.  To align it again, restart
   the Nexus.  The page shows **Place 3/3** when the Nexus needs a third place, for example
   with an alignment method of three stars.


Troubleshooting
---------------

**Mount not found**
   Check the cable or the WiFi network, the port and the baud rate.  For WiFi, check
   that the PiFinder is on the mount's network, and that no other app (for example
   OnStep Controller 2) is still connected to the mount.

**Select Mount Type**
   The PiFinder does not know how your mount stands.  Open **Mount Type** and select
   Alt/Az or Equatorial.

**Align the Nexus**
   The Nexus DSC is not aligned, so the PiFinder does not connect it.  Open **Align
   Nexus** (see `Nexus DSC`_), or align the Nexus with its own menu.

**Check Align Method**
   The Nexus is not aligned after three places.  Select another alignment method on the
   Nexus: two stars, without the altitude reference.

**No driver for this setup**
   The INDI driver for this mount in this setup is not installed.

**Goto ended 24° off target**, **Correction made it 2.9° worse**
   A goto ended more than 10° from the object, or a refine round moved the telescope
   more than 1° away from it.  The number is the distance from the object.  The PiFinder stops its
   corrections, and **Mount status** explains the fault.  Check **Mount Type** first.
   If it is correct, check the clutches, then start the goto again.

**No WiFi in driver**
   The driver of the selected mount has no network connection.  Use USB, or select
   the WiFi model of your mount (for example "AZ-GTi Alt-Az WiFi").

**Mount not connected**
   You pressed **0** or **7**, held **7**, or selected **SYNC**, but no mount is
   connected.  If the mount moves, use its hand controller or its own stop button.

**Target too low**, **Altitude limit**
   The goto or the move goes below the **Min altitude**.  See **Altitude limit** above.
   The mount itself can also refuse a goto below its horizon limit.  **Altitude limit**
   also shows when the mount comes to the **Max altitude**.

**Target too high**
   The object is above the **Max altitude** (see **Altitude limit** above), or above
   the highest altitude of the mount itself, for example the overhead
   limit (Elev Max) of an OnStep mount.  The PiFinder reads the limit of OnStep from the mount
   and does not send the goto.  The mount can also refuse the goto itself.  Wait until
   the object is lower, or set a higher limit.

**Outside mount limits**
   The mount refused the goto because of one of its own limits, for example a Dec
   limit, the meridian limit or the limit under the pole.

**Mount connection lost**
   The mount software restarted, for example after a driver fault.  The PiFinder
   connects again.  Check the mount position before the next goto.

A USB GPS and a USB mount at the same time
   You can plug in both.  Use the port **Auto**.  At the first connect, the PiFinder
   listens on each USB-serial device for a few seconds.  A GPS sends data all the time, and a mount does not.  The
   GPS software gets the GPS.  The PiFinder tries the other devices until the mount
   replies.  The built-in GPS of the PiFinder is not affected.

   After a good connect, the PiFinder remembers the USB device of the mount.  It uses
   that device again, also when the numbers ``ttyUSB0`` and ``ttyUSB1`` change.  If
   the mount is not on that device, the PiFinder searches again.

   If you select a port, the PiFinder uses only that port and does not search.  The
   numbers ``ttyUSB0`` and ``ttyUSB1`` can change when two devices are plugged in.
   Then use **Auto**, or select the ``/dev/serial/by-id/...`` link of the mount on the
   web page.

   If the mount and the GPS have two adapters with the same name, keep each one in its
   own USB socket.  If a USB GPS gives no position, check that it has power and sends
   data.  Then press **1** on the mount page to connect again.

The mount does not go exactly to the object
   Mount controllers such as OnStepX can have their own model.  It can disagree with
   the plate solve.  The refine step corrects small errors.  For large errors, clear
   the model in the mount controller.  See **Point model** above for the models and
   for what disturbs them.
