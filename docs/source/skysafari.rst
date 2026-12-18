========================
SkySafari and Stellarium
========================

The PiFinder connects to SkySafari and to Stellarium over the LX200 protocol.  Both apps show
you where the telescope points.  Both can send an object to the PiFinder's observing list.
The setup below covers SkySafari in full.  The :ref:`skysafari:stellarium` section covers what
differs for Stellarium.

SkySafari 7 and later can also connect over INDI.  With a GoTo mount, use INDI: a GoTo in
SkySafari then moves the mount.  See :ref:`skysafari:skysafari with a goto mount (indi)`.


Network Setup
-------------

First, check that your phone or tablet is on the same network as the PiFinder.  See :doc:`connectivity` for changing WiFi modes and finding the PiFinder's IP address.

App Setup
---------

You need a paid version of SkySafari to connect: Plus or Pro, version 6 or later.  The free version has no telescope control.  Set up a telescope profile in the Telescope section of the settings page:


.. image:: images/SkySafari/IMG_4792.jpeg
   :alt: Setup


Select 'Presets', then use the + button at the bottom right to add a new profile.


.. image:: images/SkySafari/IMG_4793.jpeg
   :alt: Type


Select 'Other' as the telescope type.


.. image:: images/SkySafari/IMG_4794.jpeg
   :alt: Setup


Select 'Alt-Az. GoTo' as the mount type, even if your telescope has no GoTo.  The GoTo setting is what lets you send objects from SkySafari to the PiFinder's observing list.


.. image:: images/SkySafari/IMG_4796.jpeg
   :alt: Setup


Select 'Meade LX200 Classic' for the scope type, then select 'Next'.


.. image:: images/SkySafari/IMG_4797.jpeg
   :alt: Setup


Use ``pifinder.local`` for the IP address.  If that does not work, check the Status screen for the numeric IP address.  Set the port to 4030, the SkySafari default.

Select 'Next' to continue.


.. image:: images/SkySafari/IMG_4798.jpeg
   :alt: Setup


The default Readout rate and Timeout are fine.  Name your profile, then select 'Save Preset' to save it and make it active.

Now select the Telescope icon on the main SkySafari screen and connect.  SkySafari then receives position updates from the PiFinder.  Until the first plate solve completes, the PiFinder sends a default location (0 degrees RA/DEC).

Using SkySafari
---------------

After you connect, SkySafari and the PiFinder work together in two main ways:

* **Follow your telescope on the star chart.**  As you move the telescope, the PiFinder
  reports its solved position and SkySafari marks that position on its chart.  The chart gives
  you a large, zoomable view of where the telescope points.  This is most useful near the
  zenith, where the PiFinder's own Push-To numbers become unstable.
* **Send objects to the PiFinder.**  Select an object in SkySafari and send it to the
  PiFinder's observing list, then use Push-To guidance to find it.  This is more comfortable
  than entering objects with the keypad.

A few things are worth knowing about the connection:

* SkySafari sends only the position of the object, not its name.  The PiFinder looks in
  its own catalogs for an object at that position and shows that object, for example
  **M 52**.  When no catalog object is within 0.1 degrees, the PiFinder shows a **PUSH**
  object with only the position.  To turn the name lookup off, select Settings, then
  Advanced, then GoTo Names, and select Off.
* The LX200 connection does **not** move a GoTo mount.  It reads out position and sends
  objects.  To move the mount from SkySafari, use the INDI connection below.
* Only **one** app can connect to the LX200 server at a time.  To connect from a different
  phone, tablet or computer, disconnect the first.

.. note::
   If the PiFinder enters power-save mode, it stops sending position updates.  SkySafari then
   appears to freeze.  When you rely on SkySafari, lengthen the sleep timer or turn it off.
   See :ref:`quick_start:adjusting brightness`.

SkySafari with a GoTo mount (INDI)
----------------------------------

SkySafari 7 and later (Plus or Pro) have an INDI connection.  The PiFinder shows itself as
an INDI telescope with the name **PiFinder**.  Its position is the plate solve, so SkySafari
shows where the telescope really points.  While the mount slews, the PiFinder cannot plate
solve.  SkySafari then shows the mount position, corrected by the last plate solve.

Set up the preset:

1. In the telescope presets, add a preset and select **INDI** as the connection.
2. Use ``pifinder.local`` for the address.  If that does not work, use the numeric IP
   address from the Status screen.  Set the port to **7624**.
3. Let SkySafari look for devices, then select **PiFinder**.
4. Save the preset and connect.

KStars and other INDI clients connect the same way: the PiFinder address, port **7624**
and the device **PiFinder**.

What you can do from SkySafari:

* **GoTo.**  Select an object and press GoTo.  With a connected mount (see
  :ref:`mount_control:connect the mount`), the PiFinder moves the mount to the object,
  plate solves and corrects the mount until the object is centered.  Without a connected
  mount, you use Push-To guidance to find the object.  In both cases the PiFinder puts the
  object on its Recent list and shows it, by name when it is in the PiFinder catalogs.  A
  parked mount does not move: SkySafari shows **Mount parked**.  A GoTo below the **Min
  altitude** of mount control does not start: the PiFinder shows **Target too low** (see
  :ref:`altitude limit <mount-altitude-limit>`).
* **Stop.**  The Stop button stops the mount.
* **Direction buttons.**  The buttons move the mount while you hold them.  The Slew Rate
  that you select in SkySafari sets the speed: **Guide** is the slowest rate of the mount
  and **Max** the fastest.  On an alt-az mount one press moves one step: from 1
  arcminute (Guide) to 5 degrees (Max).  The altitude limit applies to these moves too.
  A held arrow on the PiFinder keeps the rate of its step (see
  :ref:`mount_control:use the mount`).
* **Tracking.**  The Tracking switch sets the **Tracking** setting of mount control (see
  :ref:`tracking <mount-tracking>`).  The mount starts or stops tracking at once.  A
  parked mount gets the setting when you unpark it.  The switch shows On while the polar
  alignment turns tracking on for its RA turns.
* **Track mode.**  Sidereal, Lunar or Solar sets the **Track Rate** setting of mount
  control to that rate, and the mount uses it at once.  With tracking off, the mount
  uses it when tracking goes on.  An INDI client has no **Auto**: select **Auto** on
  the PiFinder.  The app shows the rate that the mount uses now.  With **Auto** that is
  the rate of the last GoTo.  With tracking off, the app shows the rate that tracking
  on uses.  A GoTo from the app uses the **Track Rate** setting, and **Sidereal** with
  **Auto**.
* **Park.**  Park and Unpark do the same as the park and unpark of mount control (see
  :ref:`park the mount <mount-park>`), but the PiFinder asks no confirmation.  The app shows the park state as busy until the
  mount reports it.  Without a mount, or when the mount cannot park, the app shows an
  alert with the reason.
* Without a connected mount, the direction buttons, the Tracking switch, Park and Unpark
  show the alert **No mount**.  On a parked mount the direction buttons show **Mount
  parked**.
* **Align.**  Center an object in the eyepiece, select it in SkySafari and press Align.  The
  PiFinder does its alignment on that object, the same as the Align screen on the PiFinder.
  The PiFinder shows "Aligned!" or "Alignment failed".  The PiFinder needs a plate solve,
  and the object must be less than 5 degrees from the center of the PiFinder camera.
  Otherwise SkySafari shows an alert with the reason, and the PiFinder does not align.  The
  Align does not sync the mount, because the mount takes its position from the plate solve.
* **Lock.**  Lock keeps the chart centered on the telescope position.  It is a SkySafari
  function and needs no setup.

The PiFinder device also shows the GoTo target of date (Slew Target) and the mount type
of the connected mount (alt-az, fork or German equatorial).  KStars and other INDI
clients show these values.  SkySafari uses only some of them.

The INDI connection shows only the PiFinder.  The mount itself is not on the network, so a
GoTo always goes through the PiFinder.  To put the mount on the network as well, see
:ref:`mount_control:skysafari and other indi clients`.  More than one app can connect
over INDI at the same time.

Stellarium
----------

Stellarium connects to the PiFinder the same way SkySafari does.  It uses the same LX200
protocol and the same port, so the network setup above applies unchanged.

In Stellarium's telescope settings, add a telescope and select a Meade LX200 compatible type.
Use ``pifinder.local`` for the address.  If that does not work, check the Status screen for the
numeric IP address.  Set the port to 4030.

After you connect, Stellarium marks the telescope's position on its star chart.  You can also
select an object in Stellarium and send it to the PiFinder's observing list, then use Push-To
guidance to find it.

.. note::
   Stellarium sends the PiFinder its own observing site and clock while it connects.  The
   PiFinder accepts them and then keeps using its own GPS position and time.  Your observing
   location does not change.

The points under :ref:`skysafari:using skysafari` apply to Stellarium as well.  Only one app can
connect at a time, and the PiFinder stops sending position updates in power-save mode.


Troubleshooting
---------------

**SkySafari won't connect, or the connection keeps dropping.**
The usual cause is your phone or tablet leaving the ``PiFinderAP`` network.  That network has
no internet access, so many phones and tablets switch back to cellular or a home network in
the background.  This breaks the link.  Select ``PiFinderAP`` again in your WiFi settings, and
turn off any "smart network switching" or "auto-switch to mobile data" option.

**``pifinder.local`` doesn't resolve.**
Some phones and networks cannot reliably look up the ``.local`` name.  Use the PiFinder's
numeric IP address instead.  The Status screen shows it.  In Access Point mode that address
is ``10.10.10.1``.

**It connects, but the position never updates.**
Until the first plate solve completes, the PiFinder reports 0°/0°, so give it a moment with
the camera focused on the sky.  If the position updated and then froze, the PiFinder is most
likely in power-save mode.  See the note above.

**The connection is intermittent at a star party.**
Two nearby PiFinders using the same network name (SSID) can interfere with each other.  Give
each one a distinct network name to avoid this.

**SkySafari connects over INDI, but the mount does not move.**
Look at the **Mount** page of the web interface.  If the mount is not connected, the
PiFinder has no mount to move.  Close other apps that connect to the mount.  Then press
**1** on an object's detail screen to connect again.  See
:ref:`mount_control:troubleshooting` for the mount messages.
