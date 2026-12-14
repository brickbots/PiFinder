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

OnStep (version 4) and OnStepX use the same INDI driver, **LX200 OnStep**.  We tested
OnStepX.  The PiFinder sends only standard INDI commands, so OnStep 4 should also
work.  If it does not, send the logs (see :doc:`troubleshooting`).


Connect the mount
-----------------

Use USB if your mount has it.  Then your phone stays on the PiFinder's own WiFi
network, and the PiFinder can stay on your home WiFi for updates.

USB
   Connect a USB cable from the mount controller to the PiFinder.  The port is
   usually ``/dev/ttyUSB0`` (most USB-serial cables and ESP32 boards) or
   ``/dev/ttyACM0`` (boards with native USB, such as a Teensy).  OnStep uses 9600
   baud.

WiFi, mount as access point
   The mount makes its own WiFi network.  OnStep and OnStepX use ``192.168.0.1``,
   port ``9999``.  The SkyWatcher AZ-GTi uses ``192.168.4.1``, port ``11880``.  For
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


Set up the mount
----------------

You can set up the mount on the PiFinder or in the web interface.  The settings
apply at once.  The PiFinder does not restart.

With **Mount Control** off, the PiFinder runs no INDI software, and a USB GPS on
any USB port works as usual.

On the PiFinder
   Open **Tools > Experimental > Mount Control**:

   - **Mount Control**: On or Off.
   - **Mount**: select the manufacturer, then the model.
   - **Arrows**: what the direction keys move to, the eyepiece view or the
     compass (see `Use the mount`_).
   - **Connection**: USB or WiFi.
   - **WiFi Address**: the default of a common mount access point, or the driver
     default.  For another address, use the web interface.
   - **Port** and **Baud Rate**: for USB.  OnStep and most mounts use 9600 baud.

In the web interface
   Open **Mount** in the menu of the web interface.  The page has the same settings
   except **Arrows**.  It also has a free field for the USB port (for example a
   ``/dev/serial/by-id/...`` link), a free field for the WiFi address
   (``host:port``), and the **presets**.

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
ready**.  It has sent the GPS location and the time to the mount, unparked it, and
started sidereal tracking.

Before the first night
   - Set the limits in the mount controller: horizon, overhead and meridian.  The
     PiFinder has no limits for a goto.  It relies on the mount to stop at its
     limits.
   - The goto speed is the setting of the mount controller.  The PiFinder does not
     change it.
   - Set up the mount controller with its own app first if you want, for example
     OnStep Controller 2.  The controller keeps the settings.  Then close the app
     fully, so that it is not connected any more.  An app that stays connected to
     the mount can stop the PiFinder from connecting.

At the start of a night
   1. Put the mount at its home position, as the mount controller expects.  The
      PiFinder does not set the home position, and it does not change the pointing
      model of the mount.
   2. Turn mount control on.  The PiFinder connects, sends the location and the
      time, unparks the mount and starts tracking.
   3. Wait for the first plate solve, then press **7** to sync the mount.  A plate
      solve does not sync the mount by itself.  After each goto, the PiFinder syncs
      the mount again while it centers the object.

On an object's detail screen, the number keys control the mount:

===========  ==================================================================
Key          Action
===========  ==================================================================
**1**        Init: connect the mount again and sync it to the last plate solve.
**5**        Goto the object on the screen, and open the mount page.
**7**        Sync the mount to the last plate solve.
**0**        Stop the mount.
**8** **2**  Move up or down in the view by one step.
**4** **6**  Move left or right in the view by one step.
**3** **9**  Make the step smaller or larger.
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
and **STOP** across the bottom.  A key flashes when you press it.  On this page the
progress messages do not pop up, because the band shows them; warnings still pop up.
The **Mount** page of the web interface shows the same status.

On the mount page the arrow keys (and the rev 4 joystick) move the mount like **8**,
**2**, **4** and **6**: a short press moves one step.  Hold an arrow to move the mount
continuously at a medium slew speed; it stops when you let go, and after 30 seconds at
the latest.  The key shows inverted while you hold it, and the band shows **MOVING**.
On an alt-az mount (for example the AZ-GTi in alt-az mode), holding an arrow moves one
step, because INDI moves these mounts in altitude and azimuth, not in sky
directions.
So **LEFT** moves the mount on this page and does not go back.  To leave the page,
press the **square** key.

Hold the **square** key on the mount page for its marking menu: **CONNECT** (connect
the mount again), **SETUP** (the Mount Control settings), **STEP** (the step goes back
to 20% of the field) and **ARROWS** (switch between the eyepiece view and the compass).

When no mount is connected, the mount page is a connection screen instead.  It shows
why the mount is not connected (for example **Mount not found** or **No INDI
server**), the mount and the link that are set up, and two actions: **1 Connect** and
**2 Settings**.  **2** opens the Mount Control settings.  **0** still stops the mount,
because a goto can run while the PiFinder connects.  The other number keys do nothing
on this screen, and the arrow keys work as on the other pages of the object.

After each command, the PiFinder shows a short message: **Slewing**, **Target
reached**, **Refining 1/3**, **On target**, **Mount synced**, **Mount stopped**, or
the step, for example **North 14.6'**.  A fault shows as a warning, for example
**Mount not found** or **Goto failed!**.

After a goto, the PiFinder waits for a plate solve that was taken after the mount
stopped.  If the object is more than 0.01° from the center, the PiFinder syncs the
mount and moves again, at most three times.  It then shows **On target** or
**Refine stopped**.
After a manual move the band shows **TRACKING** and the distance to the object,
because the object is no longer in the center.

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
     again by itself, because a new connection unparks the mount and starts
     tracking.  Press **1** to connect again.


SkySafari
---------

SkySafari 7 and later can control the mount through the PiFinder over INDI.  A GoTo in
SkySafari moves the mount, and the PiFinder centers the object with its plate solve.
The SkySafari Slew Rate sets the speed of the direction buttons.
See :ref:`skysafari:skysafari with a goto mount (indi)`.

SkySafari connects to the PiFinder, not to the mount.  The PiFinder holds the
connection to the mount.  Do not connect SkySafari or another app to the mount
directly at the same time.

The mount itself is not on the network.  An advanced user who wants to control the mount
directly, for example with KStars/Ekos, can turn on **Settings > Advanced > Mount
Network**.  The INDI server of the mount then accepts clients on port 7625.  A client
there moves the mount without the PiFinder, so the PiFinder does not center the object.


Troubleshooting
---------------

**Mount not found**
   Check the cable or the WiFi network, the port and the baud rate.  For WiFi, check
   that the PiFinder is on the mount's network, and that no other app (for example
   OnStep Controller 2) is still connected to the mount.

SkySafari connects, but the mount does not move
   Look at the **Mount** page of the web interface.  If the mount is not connected,
   the PiFinder has no mount to move.  Close other apps that connect to the mount,
   then press **1** on the PiFinder to connect again.

**No WiFi in driver**
   The driver of the selected mount has no network connection.  Use USB, or select
   the WiFi model of your mount (for example "AZ-GTi Alt-Az WiFi").

**Mount not connected**
   You pressed **0**, but no mount is connected.  If the mount moves, use its hand
   controller or its own stop button.

**Mount connection lost**
   The mount software restarted, for example after a driver fault.  The PiFinder
   connects again.  Check the mount position before the next goto.

**Replug USB device**
   You turned mount control on or off, or you changed the USB port.  A USB device
   that is already plugged in keeps its old owner (the GPS software or the mount)
   until you plug it in again.

A USB GPS and a USB mount at the same time
   The GPS software takes every USB-serial port except the mount port.  With two
   USB-serial cables, the numbers ``ttyUSB0`` and ``ttyUSB1`` can change when you
   plug them in.  On the **Mount** page of the web interface, set the port to the
   ``/dev/serial/by-id/...`` link of the mount: it does not change.  The built-in GPS
   of the PiFinder is not affected.

The mount does not go exactly to the object
   Mount controllers such as OnStepX can have their own pointing model.  It can
   disagree with the plate solve.  The refine step corrects small errors.  For large
   errors, clear the pointing model in the mount controller.
