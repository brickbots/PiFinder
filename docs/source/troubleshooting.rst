Troubleshooting & FAQ
=====================

.. note::
   This page applies to rev4, v3 and v2.5 PiFinders running software |min_software| or above.  If
   you're on older software, updating is often the fix in itself.  See
   :ref:`user_guide:update software`.

   Not sure which you have?  See :ref:`troubleshooting:which pifinder do i have?` below.

Most PiFinder problems have a quick fix.  The cause is usually something simple, such as focus
or a settings mismatch, rather than a fault.  This page is organised by *symptom*.  Find the
line that matches what you're seeing and follow it to the fix.  If your symptom isn't listed,
or a fix doesn't work, the PiFinder community on the
`Discord server <https://discord.gg/Nk5fHcAtWD>`_ is quick to help.


The PiFinder won't turn on
--------------------------

Power is the button marked **PWR**, on the front below the keypad.  Press and hold it for
about two seconds to turn the PiFinder on.  The **PWR** label gives two short flashes, then
stays on.  It goes out after the welcome screen appears.  Press and hold the button while the
PiFinder is running to bring up the shutdown confirmation.  The **SQUARE** key never controls
power.

Things to check:

- **Is the battery charged?**  Plug a USB-C cable into the **POWER** port and charge for a
  few minutes.  The printed letters **CHG** glow red while the battery charges.  Then press
  and hold **PWR** for about two seconds.  Once the PiFinder is running, the title bar shows
  roughly how much longer it will run.  See :ref:`user_guide:the battery indicator`.
- **Try a different cable and supply.**  Some USB-C cables cannot reliably carry the current
  the PiFinder draws.  If the PiFinder runs on external power but not on battery, the fault
  is in the battery, not the computer.

If the **CHG** letters do not light, or none of that helps, press and hold the **PWR** button
for more than **14 seconds**, let go, then try again to turn it on.  This resets the power
system itself rather than the software.  It cuts power to a PiFinder whose software has hung
and will not shut down.  It also lets a PiFinder turn on again when something is stopping it
from starting normally.  This is a hard cut rather than a clean shutdown, so keep it for when
the PiFinder is genuinely unresponsive.

.. note::
   On v3 and v2.5 PiFinders, power is a small white **slide switch**.  It slides side to side
   and is not a push button.  Facing the screen, slide right for on, left for off.  A v3 has
   no battery indicator, so plug in to charge if you're unsure.  The charging light glows
   blue while charging and green when full.  The port closest to the keypad powers the
   PiFinder *immediately, regardless of switch position*, which is a quick way to tell a flat
   battery or a failed switch from a dead computer.  If you built your own PiFinder and it
   won't turn on at all, double-check the connections to the PiSugar battery board.
   |v3_docs|


The screen is blank, or it won't finish booting
-----------------------------------------------

Rule out the simple explanations first:

- **Brightness turned all the way down.**  If you last used the PiFinder at a dark site, the
  screen may be dimmed to nothing.  Hold **SQUARE** and press **+** several times to bring it
  back.
- **Give it time on the first boot.**  A normal boot reaches the welcome screen in about
  20 seconds.  The *first* boot after re-imaging takes a minute or two and restarts itself
  several times while it sets up.  This is expected.  Wait a full five minutes before
  deciding something is wrong.

If the screen is still blank, the keypad backlight tells you where the problem is:

- **No keypad light and no screen**: this is almost always **SD card corruption**, the most
  common hardware issue.  A faint red LED inside the case means the Pi has power but is not
  booting.  Re-image the card with the latest release, or request a fresh one.  :doc:`sd_card`
  covers getting at the card on each revision.  SD card faults are all-or-nothing.  They stop
  the PiFinder booting rather than causing subtle misbehaviour, so don't re-image to explain
  slow solves or the occasional position jump.
- **Keypad lights up, but the screen is blank or garbled**: this points to the screen's
  connection, not the software.  Confirm it through the
  :ref:`web interface <connectivity:web interface>`.  If the remote screen looks correct
  there, the software is fine and the physical screen connection needs attention.  On DIY
  builds that usually means a solder reflow.

For re-imaging instructions, see :ref:`user_guide:update software` and the
:doc:`software` page.


The PiFinder fails to start after an update
-------------------------------------------

If an update does not start, the PiFinder goes back to the last version that worked.  The
screen then shows **Update failed** and **Rolled back**.  If the screen shows **HOLD SQUARE AT
POWER ON FOR RECOVERY**, use recovery mode.

Recovery mode starts only the software update screen.  It does not start the camera, the
solver or the GPS, so it works when the normal software does not.  To start it:

1. Turn the PiFinder off.
2. Press and hold **SQUARE**.
3. Turn the PiFinder on, and keep **SQUARE** held.
4. Release **SQUARE** when the screen shows **RECOVERY MODE**.  This takes 10 to 20 seconds.

The screen shows the **Rollback** list first.  It contains the versions that are on the
PiFinder.  A check mark shows a version that started correctly before.  The version with
**>** and "boots now" is the one that the PiFinder starts at the moment.  Select a version and
then **Install**.  The PiFinder restarts with that version, and it keeps that version for
the next starts.  A rollback needs no internet.  With WiFi in Client mode, the other update
channels are also available.  To leave recovery mode without a change, turn the PiFinder off
and on again.  If recovery mode itself does not start, the PiFinder goes back to the last
version that worked and shows **Recovery failed**.  Recovery mode needs a software version
that shows the **Rollback** channel in Software Upd.


The SD card is full
-------------------

An update needs free space on the SD card for the download.  Before the download, the
PiFinder compares the free space with the size of the update.  When the space is too small,
it first deletes files that no version uses, then old versions except the two newest.  The
screen shows **Freeing space** while it does this.  If the space is still too small, the
screen shows **SD card full** with the space that the update needs and the free space.  The
update then makes no change, and the current version stays.

If the screen shows **SD CARD FULL** at the start, the PiFinder could not free enough space.
Use recovery mode to go back to an earlier version, or copy your observations from the
PiFinder and install the software again on a larger card.

At each start, when the card is almost full, the PiFinder deletes the files that no version
uses before the software starts.  The start then takes longer.


Sending diagnostics to the PiFinder team
----------------------------------------

When you ask for help, send the diagnostics of your PiFinder.  They contain the version,
the state of the parts and the last errors.  They contain no passwords.  The logs can
contain your location.  Select the way that works on your PiFinder:

- **With the web interface.**  Open the Tools page of the
  :ref:`web interface <connectivity:web interface>` and click **Download Diagnostics**.
  Send the file by email or on Discord.  This also works when the screen of the PiFinder
  is broken.  It does not need the internet: the phone can be on the WiFi of the PiFinder.
- **With the screen, and no network.**  Select **Tools > Diagnostics > Report**.  The
  screen shows a summary.  Press **SQUARE** for QR codes.  Take a photo of each page from
  about 20 cm, and press **RIGHT** for the next page.
- **A video of the screen.**  Press **SQUARE** again for the QR video.  It contains more of
  the log than the photos.  Film the screen from about 15 cm for 10 seconds, until the bar
  under the code is full again.  Hold the phone still.
- **With the SD card in a computer.**  See the next section.

Send the original photos or video by email or on Discord.  Some chat apps, such as
WhatsApp, make photos and videos smaller, and the codes then cannot be read.

For more detail, set **Debug logging** on before you make the fault happen again (see
:ref:`connectivity:logging configuration`).

The PiFinder team reads the photos or the video with this command, from the ``python``
folder of the repository.  For a video, it needs ``ffmpeg``.

.. code-block:: bash

   uv run python -m PiFinder.diag_decode photo1.jpg photo2.jpg
   uv run python -m PiFinder.diag_decode video.mp4


Getting the details of a failure
--------------------------------

Each time an update fails, the PiFinder rolls back, or the software does not start, the
PiFinder writes a **diagnostics record**.  It is a text file with the cause, the free space
and the last log lines.  Send it to the PiFinder team when you ask for help.  There are
three ways to get it:

- **With the SD card in a computer.**  Turn the PiFinder off and put the SD card in a card
  reader.  The computer shows a drive named **FIRMWARE**.  Open **PIFINDER-DIAG.TXT** for the
  newest record, or the **diagnostics** folder on the same drive for the 5 newest records.
  This works with no network, also when the PiFinder does not start.
- **Over the network, also when the software does not start.**  Open the SMB share of the
  PiFinder (see :ref:`connectivity:shared data access`), then the **diagnostics** folder.
  It contains the 5 newest records.
- **When the software runs.**  Use **Download Diagnostics** on the Tools page of the
  :ref:`web interface <connectivity:web interface>`.  The download contains the 5 newest
  records.  With mount control on, it also contains the journal of the mount INDI server
  since the last boot (``indiserver-journal.txt``).

If the PiFinder stops or restarts by itself, use **Download Diagnostics** too.  The folder
**stop-logs** in the download has a record of each of the last 5 shutdowns and restarts.
**stop-1.txt** is the newest.  It shows what asked for the stop.  A loss of power leaves no
record.

In recovery mode, the second line of the screen shows the newest record as **Last fault**,
with its time.


The camera view is blank or black
---------------------------------

The Focus screen opens on its magnified star tiles, which stay black whenever the PiFinder
detects no stars.  A perfectly healthy camera therefore looks dead there in daylight or under
cloud.  Don't judge the camera by that screen.

To see what the camera sees, open the Start menu and select Align (Day).  It switches the
camera to a short daytime exposure and shows a full live image, which is the quickest way to
tell whether the camera works at all.  Point the PiFinder at something bright and you should
get a recognisable picture.  Even with the lens cap on you should see faint noise rather than
pure black.

If Align (Day) shows nothing whatsoever, the **Camera Type** setting probably doesn't match
the camera in your PiFinder.

- From the main menu, select Settings, scroll down to Advanced, then select Camera Type and
  try a different option.  A rev4 PiFinder takes ``v3 - imx462``.  There is no separate rev4
  entry, and that one is correct.  The v3 sensors are ``v3 - imx462`` and ``v3 - imx296``,
  and older v2 cameras are ``v2 - imx477``.  Trying each one does no harm.
- **After changing Camera Type, turn the PiFinder fully off and on again.**  A software
  restart alone does not apply it.
- A software update can quietly reset this setting, so re-check it after you update.


It won't plate solve ("can't find stars")
------------------------------------------

Plate solving is how the PiFinder works out where it points.  See
:ref:`user_guide:focus`.  When it won't solve, **focus is the cause far
more often than anything else**.  Stars that look fine at normal zoom are often not tight
enough.

Work through these in order:

- **Focus, properly.**  On the Focus screen, rotate the lens until the four magnified stars
  are as small as possible and the central HFD reaches its lowest value.  The difference
  between fair and good focus is less than half a turn.  Work in steps of an eighth to a
  quarter of a turn, and pause after each step for vibration to settle.  Judge by the HFD
  rather than the camera icon, which lags a second or so behind each change of the lens.
  Tight focus matters *even more* under bright, light-polluted skies, where slightly soft dim
  stars vanish into the background.  If you start from far off, set the lens to the starting
  point in :ref:`user_guide:focus`.
- **Lens cap off, and hold still.**  The PiFinder can only solve a sharp, stationary
  image.
- **Exposure.**  The PiFinder defaults to **AUTO** and sets the exposure itself from each
  solve.  Leave it there unless you have a reason not to.  To set it by hand, select Settings
  from the main menu, then select Camera Exp.  0.2 s suits most skies, bright urban skies want
  0.4 s, and dark skies solve well at 0.1 s.  The Focus screen holds the exposure steady while
  it is open, so it reads ``HOLD`` there even on **AUTO**.  The **UP** and **DOWN** steps on
  that screen change the exposure for the visit only, and the PiFinder does not save them.
  Software older than 2.2 has no AUTO option, which is another reason to update.
- **High, thin cloud.**  An invisible drifting cloudbank stops solves at an otherwise perfect
  site.  If solves come and go while the telescope is dead still, suspect the sky before the
  hardware.
- **Did you fit a different lens?**  The PiFinder cannot see which lens is on the front, so it
  works from the Lens setting.  A setting that names the wrong lens stops solving completely
  rather than making it worse, because the PiFinder then looks for a patch of sky the wrong
  size.  This looks like an exposure problem.  On **AUTO** the PiFinder keeps working its way
  up and down the exposure range and still never solves.  Check the Lens setting before you
  spend more time on the exposure.  Select Settings from the main menu, scroll down to
  Advanced, then select Lens.  Set the focal length printed on the lens barrel.  The PiFinder
  restarts when you change it.

.. note::
   You only need to set the Lens by hand if you fitted the lens yourself.  A PiFinder still
   set to the lens it shipped with works this out on its own.  It allows for every lens it
   might have come with, then records the one it measures after its first few solves.

.. note::
   On older v2 cameras the lens has two rings, a focus ring and an aperture ring.  The
   **aperture must be fully open** for the PiFinder to see enough stars to solve.


The GPS never locks
-------------------

A first lock takes several minutes, and often longer.  The receiver has to download orbit
data from the satellites before it can fix a position, and that download runs at a fixed
slow rate whatever the sky is like.  Most reports of a dead GPS turn out to be a wait that
was cut short.

- **Open the Start menu and select GPS Status, then leave the PiFinder there.**  The screen
  turns the camera off to help the receiver, and shows **Lock boost on** while it does.
- **"Sats seen/used: 0/0" is not a progress bar.**  It sits at 0/0 for most of the wait and
  then climbs quickly near the end.
- **Don't turn the PiFinder off and on again to check.**  A restart throws away the partial
  download and starts over.  Repeated restarts can stop a lock arriving at all.
- **Get the receiver under open sky.**  It does not work indoors or under a roof.
- **Don't compare it with your phone.**  Phones use assisted GPS over the mobile network, so
  they lock in seconds.  That comparison says nothing about your PiFinder or your sky.

One setting can stop a lock outright.  On a v3 or v2.5 PiFinder running a freshly imaged
card, check the **GPS Baud Rate**.  The release image sets ``115200 (UBlox-10)``, which
suits the rev4 receiver.  The older receiver in these PiFinders needs ``9600 (standard)``.
At the wrong baud rate the GPS never locks, no matter how long you wait.

The :ref:`user_guide:status screen` shows this problem directly.  Its GPS MSG row names
the last message from the GPS receiver, with how long ago it arrived.  From the main menu,
select Tools, then Status, and scroll down to GPS MSG.  Watch it for a few seconds.  On a
healthy link the names change constantly and the age stays under a second.  Names that
start with ``?`` mean data is arriving that the PiFinder can't decode.  That is the sign
of a wrong baud rate.  To fix it, from the main menu select Settings, scroll down to
Advanced, select GPS Settings, then select GPS Baud Rate.

If you would rather not wait, enter your location and time by hand and start observing.  See
:ref:`user_guide:place & time`.  For what the lock types mean, see
:ref:`user_guide:getting a gps lock`.

.. note::
   Push-To and the Planets and Comets catalogs need a location and a time.  They do not
   need the GPS receiver to supply them.  Entering your location and time by hand works
   just as well as a lock.  With no lock and nothing entered by hand, Push-To shows
   **Searching for GPS** in place of directions, and the two catalogs stay empty.  The
   Focus and Align screens work either way, because neither depends on where or when you
   are.


An object has "disappeared" from a list (for example, M45)
----------------------------------------------------------

The PiFinder never deletes objects.  If something you expect is missing, an active **filter**
is hiding it.  The filters cover magnitude, altitude, type, observed status, and which
catalogs are selected.  To bring everything back, open the Filter menu and select
**Reset All**.  See :ref:`user_guide:filters` for what each filter does.


The chart or Push-To directions look backwards
----------------------------------------------

**Reversed Push-To directions are the classic sign that the PiFinder Type setting doesn't
match your hardware.**  You push the telescope the way the arrows point, and the object moves
further away instead of closer.  A mirrored star chart is the same fault showing itself
somewhere else.  One setting drives both.

On rev4, suspect this first.  The body rotates between the Left, Right and Straight positions
without tools, so it's easy to reposition the PiFinder for a different telescope and leave the
setting describing where the screen used to face.  Set it to match under Settings, as
described in :ref:`user_guide:positions and pifinder type`.

The PiFinder can also find this fault by itself.  After some pushes of the telescope between
plate solves, it shows **Camera angle 90° off, Check PiFinder Type** (with the angle that it
measured).  If the type is correct, check if the camera is tilted in its holder.  The PiFinder
corrects an angle of up to 10° without a message.

.. note::
   You can also configure the clockwise / counter-clockwise Push-To arrows to suit how you
   picture turning your telescope.  If only the left/right (azimuth) direction feels reversed,
   change that preference in Settings rather than the PiFinder Type.


"Is this normal?"
-----------------

A few PiFinder behaviours surprise people into thinking something is broken.  These are
all expected:

- **The alignment reticle isn't centred.**  The Telrad-style reticle on the Align screen shows
  where your telescope points *within* the camera's wide 10° view.  It is not meant to sit in
  the middle, and a reticle off to one side is normal.  See :ref:`user_guide:alignment`.
- **The star chart is "zenith up", not eyepiece-matched.**  The on-screen chart is a naked-eye
  view, oriented as you'd see the sky looking up, so it won't match the flipped or rotated
  view through your eyepiece.  The object *image* previews, by contrast, are rotated to match
  the eyepiece.
- **Push-To numbers dim while you move the telescope.**  While you move, the PiFinder
  estimates position from its motion sensor and dims the numbers to say so.  The instant you
  stop, it takes a fresh photo, the numbers brighten, and the position is exact again.  This
  is separate from the whole screen dimming in power-save mode.
- **The CHG letters stay lit near the end of a charge.**  Near a full charge the current
  tapers off, so the **CHG** letters can stay lit for a while after the battery is nearly
  full.  That's normal, not a fault.  On a v3 or v2.5 PiFinder the charging light takes a
  while to go from blue to green for the same reason.


Which PiFinder do I have?
-------------------------

Some fixes on this page differ between rev4, v3 and v2.5 PiFinders.  You can tell them apart
without opening anything.  In the photo below, a v3 is on the left and a rev4 is on the
right.

.. image:: images/quick_start/v3_vs_rev4_front.jpeg
   :alt: A v3 PiFinder on the left and a rev4 PiFinder on the right, seen from the front.

**The directional control.**  rev4 has one joystick that you move up, down, left and right.
v3 and v2.5 have four separate arrow buttons in a row along the bottom of the keypad.  This
is the quickest way to tell them apart.

**The screen.**  The rev4 screen is 1.91" across and 176 pixels square.  The v3 and v2.5
screen is 1.5" across and 128 pixels square.  Below is the same main menu on each, in the
same order as the photo above.

.. list-table::

   * - .. figure:: images/quick_start/main_menu_v3_docs.png
          :alt: The main menu on the 128 pixel screen of a v3.

          v3 / v2.5: 1.5", 128 px

     - .. figure:: images/quick_start/main_menu_rev4_docs.png
          :alt: The same main menu on the 176 pixel screen of a rev4.

          rev4: 1.91", 176 px

**The SD card slot.**  rev4 has a spring-loaded card slot in the left side of the case as you
face the screen.  You reach it from the outside.  On v3 and v2.5 the card sits inside, behind
three screws.

Other differences follow from these.  rev4 turns on and off with a power button, not a slide
switch.  It charges from an on-board charger and shows a battery indicator in the title bar.
It has a small buzzer with its own Volume setting.  Where the revisions differ, this manual
describes rev4 and gives the v3 and v2.5 differences in a note.

The :doc:`quick_start` covers rev4 only.  If you have a v3 or v2.5 PiFinder, use the
`v3 Quick Start <https://pifinder.readthedocs.io/en/v3_hardware/quick_start.html>`_.


Frequently Asked Questions
--------------------------

**It's cloudy.  Can I still learn my way around?**
   Yes.  Test Mode solves a saved star image from disk and supplies a stand-in location, so
   the PiFinder behaves as though it is pointed at the sky.  You can explore the menus,
   catalogs, filters and Push-To indoors.  From the main menu, select Tools, then select Test
   Mode.  It stays on until you restart the PiFinder, and it blocks real observing while it
   runs, so restart before you go out.

**Do I still need a finder scope or Telrad?**
   Not for finding objects.  Once aligned to your telescope, the PiFinder replaces a
   traditional finder.  A zero-power finder, such as a red dot or a Telrad, is handy for the
   *initial* alignment, because that step asks you to put a bright star in your eyepiece to
   select it on the PiFinder's chart.

**Does it work in light-polluted skies?**
   Yes, very well.  Leave the exposure on **AUTO** and the PiFinder adapts it to the sky.  If
   you set it by hand, a longer 0.4 s helps pull stars out under heavy light pollution.  Good
   focus matters most of all here.

**How do I update the software?**
   Connect the PiFinder to a WiFi network with internet access (Client mode).  From the main
   menu, select Tools, then select Software Upd.  If the version reads "unknown", the PiFinder
   can't reach the internet to check.  That is a connectivity issue, not a reason to re-image.
   Full details are in :ref:`user_guide:update software`.

**What's the password for the web interface?**
   Select **Start > Connect** on the PiFinder, press **RIGHT**, and then press **SQUARE**.  Or scan its QR code
   to log in without the password.  A new SD card has a random password.  A
   PiFinder that you updated keeps its password.  The default there was ``solveit``, all
   lowercase, one word.  You can view the home screen without the password.  The other pages
   require it.  You can change it on the web interface's Tools page.

**How long does the battery last?**
   About ten hours, and that is a floor.  It was measured with the camera solving
   continuously, the screen at full brightness and sleep off, so ordinary observing runs
   longer.  Runtime depends heavily on what you do.  Sitting on a single object lets the
   PiFinder drop into a lower-power mode and stretches the runtime, while a fast tour through
   many objects shortens it.  You don't have to guess.  The title bar's
   :ref:`battery indicator <user_guide:the battery indicator>` shows how much longer it
   will run, and the PiFinder warns at 10% and 5% before it performs
   :ref:`an orderly shutdown <user_guide:low-battery warnings and automatic shutdown>`
   rather than cutting out.  For long sessions keep a USB-C power bank handy.  You can
   hot-plug it while the PiFinder is running.

   .. note::
      A v3 or v2.5 PiFinder with the PiSugar battery runs for four to five hours, has no
      battery indicator, and shuts off abruptly when the cell is empty.
      |v3_docs|

**Where are my saved observations and images?**
   On the PiFinder's network share, reachable at ``//pifinder.local/shared``
   (name ``pifinder``, with the password of the web interface).  See :ref:`connectivity:shared data access`.

**Can I connect SkySafari?**
   Yes.  The PiFinder talks to SkySafari and other planetarium apps over WiFi.  See the
   :doc:`skysafari` page for setup.

**Can I enter my own coordinates?**
   Yes.  You can type an RA/Dec of your own for objects that aren't in the built-in catalogs,
   which is handy for asteroids, comets, or newly discovered objects.  You can also send
   objects from SkySafari.  See :ref:`user_guide:custom targets` for how.

**I rotated my PiFinder to fit a different telescope.  Do I need to change anything?**
   Yes.  One rev4 PiFinder covers all three positions, because its body rotates between Left,
   Right and Straight, and the software has to know which one you moved it to.  Skip that step
   and the **Push-To directions come out reversed**.  You push the telescope the way the
   arrows point, and the object moves further away.  Set **PiFinder Type** under Settings to
   match, as described in :ref:`user_guide:positions and pifinder type`.

**Can I use the PiFinder on an EQ mount?**
   Yes.  The PiFinder works with any mount, and plate solving behaves the same whatever the
   mount type.  Open Tools, then :doc:`Equipment <equipment>`, then Mount, and set "Mount
   Type" to Equatorial.  Push-To then shows its distances in RA/Dec instead of Alt/Az.

   An equatorial *platform* is the exception.  Leave "Mount Type" on Alt/Az when you put an
   alt-az telescope, such as a Dobsonian, on a tracking platform.  You still move the
   telescope in altitude and azimuth, and the PiFinder corrects for the platform's rotation
   on its own.  Setting EQ mode there is what makes the Push-To corrections jump around.

   On software 2.5.0 and earlier the accelerometer tracking doesn't work correctly in EQ
   mode, so the Push-To numbers are unreliable while you move the telescope.  Once you stop
   and the camera solves, the correct distances appear.  Version 2.6.0 and later support EQ
   mode fully, with accelerometer tracking.

**Can I control my motorized (GoTo) mount with the PiFinder?**
   Yes, as an experimental feature of the NixOS image.  The PiFinder moves the mount
   through INDI, so your mount needs an INDI driver.  Check INDI's supported-mount list at
   http://drivers.indilib.org/mounts/.  See :doc:`mount_control`.

**The operating system clock is wrong.  Does that matter?**
   No.  The PiFinder runs standalone without internet, and the Raspberry Pi has no real-time
   clock, so it can't keep accurate time on its own.  It saves the time at shutdown and reads
   it back at startup as a rough estimate.  That estimate can be off by days if the PiFinder
   has been turned off for a while.  The software doesn't trust the system clock.  It uses GPS
   time for everything except log-file timestamps.

   On the NixOS image, chrony already syncs the system clock.  It uses GPS time as soon as
   the GPS has a fix, and internet NTP servers when they are available.  To see the time
   sources, run ``chronyc sources`` in a terminal on the PiFinder.

   On a Raspberry Pi OS install, to sync the system clock to GPS time, run these commands in
   a terminal on the PiFinder:

   .. code-block:: bash

      sudo apt update
      sudo apt install chrony

   Then add the following to ``/etc/chrony/chrony.conf`` before the ``pool`` directive:

   .. code-block:: text

      refclock SHM 0 poll 3 refid gps1

   This lets chrony use GPS time as a reference.  In WiFi client mode chrony usually prefers
   internet NTP servers over GPS, so the OS time may still be a second or two off.  When
   running off-grid, the system clock stays inaccurate until you get a GPS lock.

Have another question?  Send it to `info@PiFinder.io <mailto:info@pifinder.io>`_ and I'll do
my best to help, and maybe add it here.  Better yet, fork the repo and contribute the answer
in a pull request.
