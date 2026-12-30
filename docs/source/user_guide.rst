======================
PiFinder™ User Manual
======================

.. note::
   This documentation covers rev4, v3 and v2.5 PiFinders running software |min_software| or
   above.  You can see which version you're running in the upper right of the welcome screen.

   Not sure which you have?  See
   :ref:`Which PiFinder do I have? <troubleshooting:which pifinder do i have?>` in
   Troubleshooting.

   This manual follows the current release. Manuals for three earlier releases are kept:
   `2.0.x <https://pifinder.readthedocs.io/en/v2.0.4/index.html>`_, `2.1.x <https://pifinder.readthedocs.io/en/v2.1.1/index.html>`_ and
   `2.6.3 <https://pifinder.readthedocs.io/en/v2.6.3/index.html>`_.

Thanks for your interest in the PiFinder!  This guide describes how to use one.  To build
one, see the :doc:`Build Guide <build_guide>` and the :doc:`Bill of Materials <BOM>`.

The manual has sections you can reach from the links to the left.  Let's dig into what the
PiFinder can do.

How It Works
===============

The PiFinder is a self-contained telescope positioning device.  It tells you where your
telescope is pointed, lets you select an object such as a galaxy or another deep-sky
object, and directs you on how to move the telescope to find it.  It has other useful
features alongside these core functions, but its main purpose is to get interesting objects
into your eyepiece for a look.

To direct you, the PiFinder needs to know where your telescope is pointed.  It works this
out directly.  It photographs the night sky and examines the star patterns to determine
which section of sky it sees.  It does this quickly, up to 20 times per second, and very
accurately.  This only works while the telescope is still, so the PiFinder pairs the camera
with an accelerometer that estimates how far the telescope has moved since the last solve.
The Status screen and the Settings menu call this sensor the IMU.  The estimate carries
some error, but the moment you stop, a fresh photo corrects it.  The PiFinder works out its
own orientation as it solves, so you can mount it at any angle.  It does not need to sit
upright, as long as the camera points the same way as your telescope.

The PiFinder knows where your telescope points and where thousands of interesting objects
sit, so it can show you how to move the telescope to bring any of those objects into your
eyepiece.  Because it measures where the telescope actually points, you can trust its
guidance.

.. note::
   For a step-by-step first night with the PiFinder, read the :doc:`quick_start`.  This
   manual goes deeper into each task.

The Menu System
=====================================

You reach all of the PiFinder's functions through its menu system:

.. image:: images/quick_start/main_menu_01_docs.png


Each menu is a list of items.  A menu item leads to a submenu, a screen, or a set of
options.  Scroll through a menu and select items with these keys:

.. This is the manual's full key list.  The Quick Start no longer repeats it.  Its joystick
   step gives only a short summary, so check that summary if you change the keys here.

- The **UP** and **DOWN** arrows scroll the current menu.  At the end of a menu or an object
  list, the first press shows *End of list*.  Press the arrow again while this text shows to go
  to the other end.  When you hold an arrow, the scroll stops at the end
- The **RIGHT** arrow selects the current menu item, which either sets an option or opens another menu
- The **LEFT** arrow takes you back to the previous menu or screen
- Press and hold **LEFT** for more than a second to jump back to the TOP of the menus
- **RIGHT** is also the confirm key.  On a screen that asks you to confirm, such as
  :ref:`user_guide:shutdown`, **RIGHT** selects the highlighted option and **LEFT** goes back
- **SQUARE** does not confirm.  Press and hold it to open the :ref:`user_guide:quick menu`.
  A short press does whatever the screen you're on uses it for, such as cycling through
  extra information
- Hold **SQUARE** and press **+** or **-** to change the brightness.  See
  :ref:`user_guide:brightness and sleep`

The arrows are the four directions of the joystick.  Pressing the joystick straight in does
the same as the **SQUARE** key, and holding it in opens the Quick Menu.  To confirm, press
**RIGHT**.

.. note::
   On v3 and v2.5 PiFinders the arrows are four separate buttons in a row along the bottom
   of the keypad rather than a joystick.  The key names are the same on both.
   |v3_docs|

The title bar at the top of the screen shows the name of the menu you are in.  Icons at the
right of the title bar show what the PiFinder knows:

- The satellite icon flashes until the PiFinder knows its location and the time.  Then it
  stays on.
- The camera icon shows after the camera solves the view.  It fades out when no new solve
  follows, and it goes away while the telescope moves.  While the telescope moves, the
  PiFinder uses its accelerometer to follow it.
- An X in place of the camera icon shows that the PiFinder has no solve yet.  It shows
  until the first solve.

.. figure:: images/quick_start/status_both.png
   :width: 352px
   :alt: The title bar of the Start menu with the battery icon, the satellite icon and the
         camera icon all on.

   Ready.  The satellite icon and the camera icon are both on.

.. figure:: images/quick_start/status_no_gps.png
   :width: 352px
   :alt: The title bar of the Start menu with the satellite icon dim. On the PiFinder the
         satellite icon flashes while the GPS receiver searches.

   No GPS lock yet.  On the PiFinder the satellite icon flashes.

.. figure:: images/quick_start/status_no_solve.png
   :width: 352px
   :alt: The title bar of the Start menu with an X in the place of the camera icon.

   No solve yet.  An X is in the place of the camera icon.

On rev4 a battery icon sits to the left of these icons.  See
:ref:`user_guide:the battery indicator`.

A mark at the right of a menu item shows what the item does:

- **A checkbox**: a setting that is on or off
- **A short value**, such as Med for Medium: the present value of a setting.  A setting where
  you can select more than one value shows how many are selected
- **Two small triangles**: a setting with a list of values.  You see these when the value is
  too long or does not fit next to the name
- **A flash**: **RIGHT** does the action at once, for example Reset Location
- **A dash**, on a darker line: the setting has no effect now.  Press **RIGHT** to see
  the reason
- **No mark**: the item opens a menu or a screen

For a bird's-eye view of every menu and what each menu item does, see the
:doc:`menu_map`.

Screens
--------

Some menu items, like Camera, lead to a specific screen: a camera preview, a star chart, or
details about a catalog object.  The sections below cover each screen in more detail.

Options
--------

Some menus present a list of options where you select one or more items to control how the
PiFinder operates.  For instance, the Set Filters menu item takes you to a sub-menu of ways
to filter your object lists:


.. image:: images/user_guide/options_menu_01.png
.. image:: images/user_guide/options_menu_02.png

Select Type to see the deep-sky object types you can use to control which objects appear in
your object lists.

.. image:: images/user_guide/options_menu_03.png
.. image:: images/user_guide/options_menu_04.png

Lists that offer selections show a check-mark next to each selected option.  Press
**RIGHT** with an option highlighted to select or de-select it.


.. image:: images/user_guide/options_menu_04.png
.. image:: images/user_guide/options_menu_05.png

In menus that allow only a single selection, such as Altitude, selecting one option
de-selects any others.  Multi-Select menus offer options to select or de-select all items
at once.

When you're done, press **LEFT** to go back to your last menu or screen.


With this simple set of scroll-and-select tools you can reach all of the PiFinder's
features.

Quick Menu
-------------------------------------

You can reach everything through the menu system.  A secondary quick-menu brings some
functions into easier reach.

Press and hold **SQUARE** to open the Quick Menu.

.. image:: images/user_guide/quick_menu_00.png

This menu presents up to four options, one per arrow button.  Press an arrow to select its
item.  The menu changes with the screen you're on, but it often has
:ref:`HELP<user_guide:help system>` at the UP option.

Some Quick Menus have a second layer.  The Object List's Quick Menu, for example, offers
Sort and Filter.  Press **LEFT** for Sort to open a ring of sort orders, with subtle
shading marking the current one.

.. image:: images/user_guide/quick_menu_01.png
   :width: 45%
.. image:: images/user_guide/quick_menu_02.png
   :width: 45%

Select a sort order to apply it.  To exit the Quick Menu at any time, press **SQUARE**
again.

Help System
--------------

Many screens offer help with their button functions, and with other details about how
things work or what a screen is for.

When available, HELP is the UP option in the Quick Menu

.. image:: images/user_guide/quick_menu_00.png

Press **UP** to select help.  Help opens one or more pages.  A prompt at the top or bottom
of the screen shows when more pages are available.  Press **UP** or **DOWN** to scroll
through them.

.. image:: images/user_guide/camera_help_01.png
.. image:: images/user_guide/camera_help_02.png

Focus
=====

The PiFinder compares the stars in each picture from its camera with its star database.
This is called *plate solving*.  It works only when the stars are sharp.  Bad focus is the
most common reason a PiFinder does not solve.  Stars that look sharp by eye are often still
too soft to solve.  Do not judge focus by eye.  Use the HFD number on the Focus screen.

The lens is focused on the bench before the PiFinder ships.  That focus is close, but it is
not the best the lens can do.  Focus the lens under real stars on your first night, then
lock it with the :ref:`lock ring <user_guide:the lock ring>`.  The focus then holds from
night to night.

Focus is the first menu item in the Start menu, at the top of the main menu.  The Start menu
also holds :ref:`Align <user_guide:alignment>`,
:ref:`Align (Day) <user_guide:daytime alignment>` and
:ref:`GPS Status <user_guide:getting a gps lock>`.

.. image:: images/quick_start/start_menu.png
   :alt: The Start menu with Focus selected. Below it are Align, Align (Day) and GPS
         Status.

To focus the lens:

1. Wait until several stars show in the part of the sky the camera sees.  Under light
   pollution that can be full darkness.
2. Take the cap off the lens and push it onto the cap holder.  The cap holder is on the face
   of the body opposite the lens, directly behind the camera.  Point the telescope at a
   bright star.

   .. figure:: images/quick_start/rev4_cap_holder.jpeg
      :width: 360px
      :alt: A rev4 PiFinder seen from behind and above. A lens cap sits on the cap holder,
            directly behind the camera. The lens points out of the opposite face, with no
            cap on it and with its lock ring showing.

      The lens cap on the cap holder, as step 2 leaves it.  The lens points out of the
      opposite face.

3. From the main menu, select Start, then select Focus.
4. If the lock ring is tight, loosen it.  Turn it counterclockwise, seen from the front of
   the lens.  Turn the lens an eighth of a turn either way in the lens holder.  Take your
   hand away, so the vibration settles and the HFD number catches up.
5. Keep turning the lens in small steps in the direction that makes the number smaller.
   When the number starts to rise, turn back to the lowest number.
6. Turn the lock ring by hand, clockwise as seen from the front of the lens, until it is
   tight against the lens holder.  Check the HFD number again.

.. note::
   v3 and v2.5 PiFinders have no cap holder and no lock ring.  On those PiFinders, take the
   cap off the lens in step 2 but skip the cap holder.  Also skip the first two sentences of
   step 4, and step 6.  The starting point below, about 6 mm between the lens holder and the
   aperture ring of the lens, is the same on v3 and v2.5.  Ignore the sentence there about
   the lock ring.
   |v3_docs|

.. image:: images/quick_start/focus_stars_docs.png
   :alt: The Focus screen. Four magnified stars, with the HFD number 5.4 in the center. The
         bar along the bottom shows the exposure at the left and the key hints at the right.

.. image:: images/quick_start/qs_hfd_scale.*
   :width: 520px
   :alt: A scale of HFD numbers on the Focus screen, with a star at each step. Higher
         numbers are softer stars and lower numbers are sharper. Below 6 is good focus.
         About 4.5 is as sharp as it gets, unless the air is very steady.

A smaller HFD number means sharper stars.  Aim for a number below 6.  About 4.5 is as low as
it goes, unless the air is very steady.

From stars too soft to show on the screen to good focus is only a few turns of the lens.  The
difference between fair focus and good focus is less than half a turn.  Turn the lens an
eighth to a quarter of a turn at a time.  A large or continuous turn can take the lens
through best focus before you see it.

If you start from scratch, for example after a new build or after the lens has been moved,
set the lens to a known starting point.  Set about 6 mm between the lens holder and the
aperture ring of the lens.  With the lock ring on the thread, that is the lock ring plus
about 4 mm of thread.  The lens is then close to focus.

.. note::
   If the PiFinder still does not solve when the HFD number is low, see
   :ref:`troubleshooting:it won't plate solve ("can't find stars")`.  That section covers
   the lens cap, the exposure, cloud and the Lens setting.

The Focus Screen
----------------

The Focus screen finds the four brightest stars that the camera sees.  It shows each star
magnified in its own tile, a quarter of the screen.  Each star keeps its tile while you work,
even if the image moves as you handle the lens.  When a star drops out, the next brightest
star takes its place.  The Focus screen does not need a plate solve, so it works however far
out of focus you start.

The tiles show raw camera pixels, cropped and enlarged, with no sharpening or smoothing.
What you see is how tight your stars really are.  Each star is magnified about 10 times.  A
star far out of focus gets a wider view, so its disc is not cut off.  The view tightens
again as the focus improves.  Press **+** and **-** to change the magnification between 4
and 16 times.

At the center of the screen is the **HFD** number.  HFD is the half-flux diameter of the
stars, in camera pixels.  It measures how far the light of each star spreads.  If the screen
shows ``?.?``, the PiFinder could not measure a star in the current image.  Continue to turn
the lens.  The number comes back as the stars get smaller.

A line runs along the divider on each side of the number.  It is a trace of the HFD number
for the last 10 seconds.  A lower line means a lower number.  The trace scales itself to the
recent numbers, so it shows the change, not the size of the number.  As you turn the lens
slowly through best focus, the trace falls and then rises again.  Turn the lens back to the
low point.  Judge focus by the number and all four stars together, not by one bright star.

The Focus screen holds the camera exposure steady while it is open.  On other screens the
PiFinder sets the exposure from the result of each plate solve.  Soft stars stop the
solves.  Without the hold, the exposure would drift while you turn the lens, and the HFD
number would move with it.  With the exposure held, each change on the screen comes from the
lens.

Press **UP** for a longer exposure and **DOWN** for a shorter one.  The steps are the same
values as the Camera Exp setting, from 0.025s to 1s.  The bar along the bottom of the screen
shows the held exposure at the left and the keys that change it at the right.  The
PiFinder does not save the exposure you set here.  When you leave the Focus screen, it
restores your previous exposure setting.  To set an exposure that the PiFinder keeps, from
the main menu select Settings, then select Camera Exp.

Press **SQUARE** to cycle through four views:

* **Stars**: the four magnified stars described above.
* **Single**: the brightest star alone at twice the magnification, with the HFD number and
  the trace along the bottom.
* **Image**: the full camera image, brightened for the screen.
* **Stats**: the HFD number with an FWHM estimate, the number of stars detected, the held
  exposure marked ``HOLD``, the gain, and a histogram of the raw image.  This view shows the
  exposure itself, so it has no bar along the bottom.

.. image:: images/quick_start/focus_single_docs.png
   :width: 45%
   :alt: The Single view. One magnified star, with the HFD number along the bottom.
.. image:: images/quick_start/focus_stats_docs.png
   :width: 45%
   :alt: The Stats view. The HFD number, the FWHM, the number of stars, the held exposure
         marked HOLD, the gain and a histogram.

**+** and **-** change the magnification in the Stars and Single views only.  Press and
hold **SQUARE** in any view to open the :ref:`user_guide:quick menu`, which offers HELP for
this screen.

When the focus is good and the sky is dark enough, the camera icon shows at the right of the
title bar and the title bar shows the current constellation.  The PiFinder then knows where
it points.

To check the focus on a later night, use the HFD number, not the camera icon.  A solve takes
a second or so to follow each turn of the lens, so the icon is always a little late.  The
HFD number changes much faster.

The Lock Ring
-------------

The rev4 lens has a knurled lock ring on its thread, between the lens holder and the
aperture ring of the lens.

.. figure:: images/quick_start/rev4_lock_ring.jpeg
   :width: 360px
   :alt: The lens of a rev4 PiFinder, close up. The knurled lock ring is on the lens,
         tight against the lens holder.

   The lock ring is the knurled ring behind the front of the lens.  Here it is in the
   locked position, tight against the lens holder.

The lock ring ships loose.  Focus first, then lock.  If you tighten the lock ring before
you focus under the stars, you lock in the bench focus, which is good but not sharp.

The lock ring holds the focus through transport, so you do not focus again each time you
move the telescope.  To change the focus later, loosen the lock ring, focus the lens, then
tighten the lock ring again.

Alignment
=========

Align the PiFinder with your telescope to get the most out of it.  The PiFinder uses
*digital* alignment.  You do not adjust the PiFinder by hand to match your telescope.
Instead, you tell the PiFinder where your telescope points inside the view of its camera.

The camera sees about 10° of sky, about 20 full moons across.  The view of your eyepiece is
much smaller and sits somewhere inside it.  When you align, you point your telescope at a
star and select the same star on the PiFinder's chart.  The PiFinder then knows where to
put objects so that they land in the center of your eyepiece.

.. image:: images/quick_start/qs_align.*
   :width: 520px
   :alt: The camera sees about 10° of sky. Your eyepiece sees a small part of it, often
         away from its center, which is normal. Center a bright star in your eyepiece,
         then select the same star on the Align screen.

Alignment needs a plate solve, so do it after you :ref:`focus <user_guide:focus>`.  If the
Align screen shows "Can't plot" and "No Solve Yet", the PiFinder has no solve.  Check the
focus first.  To align in daylight, see :ref:`user_guide:daytime alignment`.

1. Center a star in the eyepiece of your telescope.  Use a star you recognize, for example a
   bright one or one in a constellation you know.  Any naked-eye star works.  You cannot
   align on a planet.
2. From the main menu, select Start, then select Align.  A star chart shows the sky that the
   PiFinder sees, with constellation lines.  A Telrad-style reticle marks the current
   alignment point.  Press **+** and **-** to zoom the chart in and out.
3. Find the star on the chart.  Press **SQUARE** to start.  The hint at the bottom of the
   screen changes from START ALIGN to SELECT STAR, and a small marker replaces the reticle.
4. Press the arrow keys to move the marker onto the same star.  Each press jumps the marker
   to the nearest star in that direction.  The hint changes to SAVE / 0 CANCEL.
5. Look in the eyepiece again and center the star as well as you can.
6. Press **SQUARE** to save.  **SQUARE** saves only after you move the marker with an arrow
   key.  To exit without changing the alignment, press **0**.

.. image:: images/quick_start/align_intro.png
   :width: 30%
   :alt: The Align screen. A star chart with a reticle, and the hint START ALIGN.
.. image:: images/quick_start/align_start.png
   :width: 30%
   :alt: The Align screen with a small marker and the hint SELECT STAR.
.. image:: images/quick_start/align_select.png
   :width: 30%
   :alt: The Align screen with the marker on a star and the hint SAVE / 0 CANCEL.

From left to right, the hint reads START ALIGN, then SELECT STAR, then SAVE / 0 CANCEL.

The PiFinder shows the message "Aligned!".  The reticle comes back at the new alignment
point.  The PiFinder now puts objects wherever that star sits in your eyepiece.

.. note::
   The reticle marks where your telescope points *inside* the camera's 10° view.  It
   usually sits off to one side, not in the center.  This is normal.  It does not mean that
   the PiFinder or its camera is out of line.

The PiFinder saves the alignment for the
:ref:`active telescope <equipment:choosing your active telescope and eyepiece>`.  Align
again each time you put the PiFinder back on the telescope, the same as any finder.  If the
PiFinder stays on the telescope, the alignment holds.  If you move the PiFinder between
telescopes, align it once on each telescope.  When you change the active telescope, the
PiFinder uses the alignment of that telescope.

**SQUARE** starts and saves the alignment on the Align and Align (Day) screens only.  It is
not a general confirm key.  On a screen that asks you to confirm, such as the shutdown
screen, press **RIGHT**.

You can also align on an object.  This helps when an object you found with the PiFinder is
not quite centered.  Center the object in the eyepiece.  On the Object Details screen,
press and hold **SQUARE** to open the Quick Menu, press **DOWN** for ALIGN, then press
**RIGHT** to confirm.  This does not add alignment points, as some digital setting circles
do.  It only moves the point in your eyepiece where the PiFinder puts objects.

Daytime Alignment
-----------------

Alignment on a star needs a plate solve, so it works only when stars show.  To align in
daylight, select Align (Day) in the Start menu.  It gets the same result by hand, with no
solve.  You point the telescope at a distant object, find the object in the camera image,
and mark it.

Use an object far enough away that it is in focus, the same as the stars.  A distant
treetop, chimney or hilltop works.  Do not use an object across the room.

1. Center the distant object in the eyepiece of your telescope.
2. From the main menu, select Start, then select Align (Day).  The camera changes to a
   short daytime exposure, so you see what it points at.

   .. image:: images/quick_start/align_day_start.png
      :alt: The Align (Day) screen. A daylight image of a rooftop antenna, with the hint
            START ALIGN.

3. Press **SQUARE** to start.  A grid divides the image into four quarters, labelled to
   match the corners of the keypad: **7** top left, **9** top right, **1** bottom left and
   **3** bottom right.

   .. image:: images/quick_start/align_day_quad1.png
      :alt: The image divided into four quarters, labelled 7, 9, 1 and 3.

4. Press the key for the quarter that holds the object.  The grid shrinks into that quarter
   and divides it into four again.  Each press puts the marker in a smaller area.  Repeat
   for up to three rounds.

   .. image:: images/quick_start/align_day_quad2.png
      :width: 45%
      :alt: A smaller grid of four quarters inside the top right quarter of the image.
   .. image:: images/quick_start/align_day_quad3.png
      :width: 45%
      :alt: A third, smaller grid around the antenna.

5. Press the arrow keys to move the marker onto the object.  During the quarter selection,
   the first arrow press only ends the selection and does not move the marker.  After the
   third round the selection ends by itself.  After that, each arrow press moves the marker
   one pixel on the screen.

   .. image:: images/quick_start/align_day_fine.png
      :alt: The marker on the antenna, with no grid.

6. Press **SQUARE** to save.  The PiFinder shows the message "Aligned!" and goes back to the
   Start menu.  To exit without changing the alignment, press **0**.

The image can look tilted.  This is normal.  The angle depends on how the PiFinder sits on
your telescope.

.. note::
   In daylight the PiFinder shows the image in grey, not red, because night vision does not
   matter then.  If the image is too bright or too dark, press **+** and **-** to set the
   exposure by hand.  Press and hold **SQUARE** for the Quick Menu.  Exp Auto gives the
   exposure back to the camera, and Center moves the marker back to the middle.

Observing with PiFinder
========================

Out under the stars, you do four basic things in various combinations:

* Curating a list of objects you're interested in
* Viewing details about those objects
* Pushing the telescope to bring them into your eyepiece
* Logging your observations

Everyone observes their own way, so use the features you want and skip the rest.

Object List
--------------------

The Object List is one of the PiFinder's main features.  It presents a collection of
objects you've selected using catalogs, filters, observing lists, and text search.

To start a list, select Objects from the main PiFinder menu, then select one of five menu
items:

.. image:: images/user_guide/objects_menu.png

- **All Filtered**: All objects across all catalogs that meet your
  :ref:`filter criteria<user_guide:filters>`.  This could be thousands of objects, and it
  is most useful with strict filters, such as globulars above 30 degrees altitude and
  brighter than magnitude 10.
- **By Catalog**: All objects from a specific catalog that meet your filter criteria.  Great
  for observing projects and finding the nearest objects in a particular catalog.
- **Recent**: Starts empty and builds a history of the objects you've looked at during
  the current session.
- **Custom**: Enter a right ascension and declination by hand to make a one-off Custom Target.
  See :ref:`user_guide:custom targets`.
- **Name Search**: Search for objects by name with the number keypad.  The Snowball planetary?
  Cat's Eye?  This is the way to find them.

However you build the list, it always displays the same information and offers the same
sorting and selection.

.. image:: images/user_guide/object_list_01_docs.png

A symbol along the left shows each object's type.  Next to it is the designation, usually
the catalog abbreviation and index number, then the distance from your current telescope
position.  Each entry's brightness hints at its magnitude.

Press **SQUARE** to cycle through additional information for the objects on the list.

.. image:: images/user_guide/object_list_02_docs.png

You can see a scrolling list of common names for each object.  The lists of objects that go
by name open with this view: Planets, Comets, and the star, double star, asterism, and
variable star catalogs (Str, Nam, SaA, SaR, SaM, RDS, WDS, TLK).

.. image:: images/user_guide/object_list_03_docs.png

The next press shows the magnitude and size of each object, with a check mark to indicate
whether you've observed and logged it before.

Press and hold **SQUARE** to open the Quick Menu, where you can sort and filter this list.

.. image:: images/user_guide/object_list_radial_docs.png

Press **LEFT** to select SORT

.. image:: images/user_guide/object_list_sort_docs.png

By default, lists use STANDARD order.  That is usually the order the objects appear in the
catalogs.  Press the indicated arrow to select another order such as NEAREST, which puts
the object closest to your current telescope position at the top.

.. image:: images/user_guide/object_list_04_docs.png

If you start typing a number, the Object List jumps to the next object with that index
number.  Press the **UP/DOWN** arrows to step to the next or previous match.  Press
**SQUARE** to exit jump mode and select an object.

Press **RIGHT** to open the details for the selected object.

Object Details
--------------------

Press **RIGHT** from the Object List to open the Object Details screen for the highlighted
object.  This screen shows large Push-To instructions,
:ref:`object images<user_guide:object images>`, and catalog details.

Press **SQUARE** to cycle through the object's information.  Press **UP/DOWN** to move to
the next or previous object in the list.  **LEFT** goes back to the full list, and
**RIGHT** opens the :ref:`Logging<user_guide:logging observations>` interface for the
current object.

.. image:: images/user_guide/object_details_01.png

The Push-To information shows which way, and how far, to move your telescope to put the
object in your eyepiece.  With the default Alt/Az setting, the top number and arrow tell you
how far to turn the telescope left or right.  The bottom number and arrow tell you how far
to move it up or down.  As you move the telescope the numbers dim, which means the
PiFinder is using the accelerometer to estimate where the telescope points.  When you stop,
or move slowly enough, the camera plate solves to give an absolute position and the numbers
brighten again.

When the numbers are near 0.00 the object should be in your eyepiece.  The numbers are the
distance to the object in degrees, so with an eyepiece offering a 0.5 degree true field of
view, getting them below 0.25 (half the true field) should put the object in view.

Closer to zero means more centered.  For a very dim object, knowing it's dead center and
consulting the object image can make all the difference.

.. note::
   By default the Push-To arrows guide you in altitude and azimuth, the way an Alt/Az or
   Dobsonian mount moves.  On an equatorial mount, set Mount Type to Equatorial in the
   :ref:`user_guide:settings menu`.  The guidance then switches to right ascension and
   declination to match your mount's axes.

   Leave Mount Type on Alt/Az if you use an alt-az telescope on an equatorial tracking
   platform.  You still move the telescope in altitude and azimuth, and the PiFinder
   corrects for the platform's rotation on its own.

The number in the upper right is the object's
:ref:`contrast reserve <user_guide:contrast reserve>`.  It estimates how easily the object
should show in your eyepiece tonight.

.. image:: images/user_guide/object_details_02.png

The PiFinder can show images of all the extended objects in its catalogs.  See the section on
:ref:`object images<user_guide:object images>` below for more.

.. image:: images/user_guide/object_details_03.png

Depending on the catalog, the PiFinder may have detailed notes alongside the object's type,
constellation, magnitude, and size.  It gives the size in degrees, arcminutes, or
arcseconds, whichever best suits the object.  Use the **+/-** keys to scroll the notes.

Many objects carry more than one catalog designation, and the notes can gather a description
from each.  A bright horizontal rule labelled with the catalog and number, for example
*NGC 6543*, separates one catalog's notes from the next, so you can see at a glance where
each note comes from.  The notes finish with a count of how many times you've logged the
object, marked by its own rule (it reads *Not Logged* until your first sighting).

What each part of the screen shows
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

The Object Details screen packs a lot in.  These two views label every part.  The first is
the Push-To screen.  The second is the catalog details you reach by pressing **SQUARE**.

.. image:: images/user_guide/object_details_pushto_annotated.png

.. image:: images/user_guide/object_details_notes_annotated.png

Contrast Reserve
^^^^^^^^^^^^^^^^^

The number in the upper right of the Object Details screen is the **contrast reserve**.  It
estimates how easily an object should stand out in your eyepiece.  It weighs the object's
brightness and size against your sky brightness, your telescope's aperture, and the
magnification of your active eyepiece, then compares the result to what the eye can detect.
A higher number means the object should be easier to see.

.. image:: images/user_guide/object_details_contrast.png

Keep pressing **SQUARE** to reach the Contrast Reserve page, which shows the value on its
own with a plain-language reading of what to expect:

.. list-table::
   :header-rows: 1

   * - Contrast reserve
     - What to expect
   * - Below −0.2
     - Object is not visible
   * - −0.2 to 0.1
     - Questionable detection
   * - 0.1 to 0.35
     - Difficult to see
   * - 0.35 to 0.5
     - Quite difficult to see
   * - 0.5 to 1.0
     - Easy to see
   * - 1.0 and above
     - Very easy to see

The contrast reserve appears only when the PiFinder has everything it needs to work it out:
an active :ref:`telescope and eyepiece <equipment:choosing your active telescope and eyepiece>`,
a sky-brightness reading, and an object with a known magnitude and size.  If any of these is
missing, the PiFinder leaves the number off.  A double star has no single magnitude, for
example, and the sky brightness is unknown until the camera has estimated it.

.. note::
   The sky-brightness figure comes from the PiFinder's Sky Quality Meter (SQM), its
   camera-based estimate of how dark your sky is.  The contrast reserve therefore tracks
   your real conditions: the same object reads higher under a dark sky than from town.
   Treat it as a guide rather than a guarantee.  Averted vision, transparency, and how
   dark-adapted you are all play their part at the eyepiece.

Sky Quality Meter
------------------

The PiFinder measures how dark your sky is from its own camera.  It reports the result in
magnitudes per square arcsecond, where higher numbers mean darker skies.  To see the
reading, select SQM from the main menu.

The screen shows the current figure in large digits, along with the Bortle class that
describes the same sky in words.  Press **SQUARE** for a plain-language description of what
you can expect to see under a sky of that class.

There is nothing to set up.  The PiFinder recognises its own camera and starts measuring
when you turn it on.  The reading needs no plate solve, so it keeps updating through thin
cloud and through frames with too few stars to solve.

The :doc:`Sky Quality Meter page <sqm>` covers the screen in full, explains what the number
means, and describes the optional calibration wizard: when you need it, how to run it, and
what it changes.

Star Chart
-------------

The Star Chart, reached from the main PiFinder menu, draws a live map of the sky around
where your telescope points, with constellation lines and markers for nearby objects.  It
redraws as you move the telescope, so it is a quick way to see what is around you and
confirm your aim.  Zoom in and out with the **+/-** keys.

Deep-sky objects show as small symbols, one shape per object type.  Near where you point,
the chart marks the objects your :ref:`filters <user_guide:filters>` allow.  It reveals
fainter ones as you zoom in and keeps only the brightest as you zoom out, so the field never
crowds.  The chart also marks objects on a loaded observing list.  To dim these markers, or
switch them off, use the DSO Display setting under Chart in the
:ref:`user_guide:settings menu`.

A brighter cross marks the object you last opened in :ref:`user_guide:object details`,
wherever you steer.  It is a quick way to see where that object sits relative to your aim.
On the chart the cross carries the object's designation, "M 57" for example.  Once the
object drifts off the edge, an arrow at the rim points the way instead.  The cross stays
bright even with DSO Display turned off.

A line along the bottom of the chart names the center object, the marker nearest the middle
of the chart.  It gives the object's designation and the first other name the catalogs carry
for it, "NGC 7000 North America nebula" for example.  Text too long for the line scrolls
across it.  With RA/DEC Disp. turned on, the
coordinates keep the bottom line and the center object sits just above them.

Press **RIGHT** to open that object's :ref:`user_guide:object details`.  The arrow at the
right of the line is a reminder of that key.  In the details screen, press **LEFT** to come
back to the chart.  Press **UP/DOWN** to step outward through the chart's other markers,
nearest first.

Only markers the chart has drawn can take the line, and only while they are on screen.  The
readout never names something you cannot see.  With DSO Display off, the cross is the only
marker left, so the line goes blank once the cross drifts off the edge.  The readout also
holds its choice until another marker comes clearly closer, so it does not flicker between
two markers as your aim drifts.  To switch the line off, set Center Object to Off under
Chart in the :ref:`user_guide:settings menu`.  **RIGHT** then does nothing on the chart.

You decide how the chart is turned.  Select Coordinate Sys. under Chart in the
:ref:`user_guide:settings menu`:

- **Horizontal** (the default) keeps the horizon level and the zenith up, matching what you
  see with the naked eye.
- **EQ (Auto)** lines the chart up with the celestial pole: north-up in the northern
  hemisphere, south-up in the southern.
- **EQ (North-up)** and **EQ (South-up)** force north-up or south-up wherever you are.

The chart labels what is currently at the top, so you always know how it is oriented.  The
labels are "Zenith up", "NCP up" (north celestial pole), and "SCP up" (south celestial
pole).  The same orientation applies to the Align screen.

.. note::
   The chart works before the PiFinder has a GPS fix.  The Horizontal and EQ (Auto) modes
   need to know where you are to orient themselves.  Until GPS locks, or you
   :ref:`enter your location by hand <user_guide:place & time>`, the chart falls back to
   north-celestial-pole-up.  It marks the label with a leading "!", for example "!NCP up",
   to show that the orientation is temporary and settles once your location is known.

The constellation lines on the chart and on the Align screen come from the Western sky
culture of `Stellarium <https://stellarium.org/>`_, by the Stellarium team.  They are used
under the `CC BY-SA 4.0 <https://creativecommons.org/licenses/by-sa/4.0/>`_ license.

Filters
----------

Every object list aside from :ref:`user_guide:name search` and Recent shows only objects
that meet the filter criteria you've set.  View and adjust your filters from the Set
Filters menu, the last item in the Objects menu.

.. image:: images/user_guide/main_filter_option.png

You can also reach the filter options from the :ref:`user_guide:quick menu` on the Object
List screen.

.. image:: images/user_guide/object_list_radial_docs.png

The Set Filters menu offers several ways to limit which objects appear, plus a Reset All
option to clear every filter.

.. image:: images/user_guide/filter_menu.png

With no filters set, every available object appears.  The All Filtered list then shows over
18,000 objects.

Some filter types take a single value, like Altitude, and some allow multiple selections,
like Object type.  Here's a brief explanation of each:

- **Catalogs**: Limit which catalogs the All Filtered list includes.  This is distinct from
  the catalog-specific object lists, which are a shortcut to one catalog.  Using the
  Catalogs filter, the All Filtered list can show globular clusters across multiple
  catalogs at once.
- **Type**: Limit by object type.  You can select multiple types to include.
- **Altitude**: The current apparent altitude of an object from your observing location.
- **Magnitude**: Limit to objects at least as bright as the selected magnitude.  For a
  double star the filter uses its brightest star, and for a variable star its brightest
  magnitude.
- **Observed**: Include only objects you've logged, never logged, or any logged state.

Catalogs Filter
^^^^^^^^^^^^^^^^^

The PiFinder has many catalogs, so this menu groups them by category.

.. image:: images/user_guide/filter_catalogs.png

Common catalogs appear at the top level for quick reference.  Less common ones sit in
sub-categories marked with an ellipsis (...).

Here's the DSO category as an example:

.. image:: images/user_guide/filter_catalogs_dso.png

Selected catalogs show a check box, and you may see the same catalog, like Messier, in
multiple spots.  Selecting or de-selecting anywhere changes its state everywhere.


Name Search
------------

Name Search is a powerful way to search the PiFinder's large object database.  It finds
objects by their common name, like the Cat's Eye nebula.  To reach the Name Search screen,
select it from the Objects menu:

.. image:: images/user_guide/name_search_01.png

It uses multi-tap text input, like the cellphones from the dawn of text messaging.  The
on-screen keypad shows the letters you get by pressing each number key several times in a
row.

.. image:: images/user_guide/name_search_02.png

Each number key generates its number, then the three or four letters shown, in turn.  Pause
long enough between presses, or press a different key, and the cursor moves to the next
position.

To press each key just once, switch the search input to T9.  Every press enters its digit,
and the PiFinder matches the digit sequence against the letters of each object name, so
``1897`` finds Vega.  Select Multi-Tap or T9 under Search Input in the
:ref:`user_guide:settings menu`.  You can also press and hold **SQUARE** here and select
Input from the :ref:`user_guide:quick menu` to reach the setting directly.

.. image:: images/user_guide/name_search_cat_01.png

As you type, the PiFinder shows how many objects match your search term, to the far right
of your text.

.. image:: images/user_guide/name_search_cat_02.png

The count drops as you add more text.

.. image:: images/user_guide/name_search_cat_03.png

Once you've narrowed the list enough, press **RIGHT** to see the full list of matches.

.. image:: images/user_guide/name_search_results.png

Custom Targets
---------------

Sometimes the object you're after isn't in any catalog: a newly discovered comet, or a
position from a chart or article.  Select Custom from the Objects menu to enter a right
ascension and declination by hand, then push to it like any other object.

.. image:: images/user_guide/custom_radec_entry_docs.png

Type the coordinates with the number keys.  The **UP/DOWN** arrows move between fields, and
**-** deletes the last digit.  Press **SQUARE** to cycle the entry format: full
hours/minutes/seconds (shown above), decimal hours and degrees, or decimal degrees for
both.  The title bar names the active format.  With the declination degrees selected, **+**
flips its sign.  On the EPOCH field, **+** cycles between J2000, JNOW, and B1950.

When the numbers look right, press **RIGHT** to create the target.  The PiFinder makes a
one-off object, opens its :ref:`Object Details<user_guide:object details>` screen with
Push-To guidance, and adds it to the Recent list so you can return to it during the
session.  Press **LEFT** to go back without creating anything.

.. image:: images/user_guide/custom_radec_result_docs.png

Observing Lists
---------------

You can bring a session you planned ahead of time to the eyepiece, whether you built it in
SkySafari or a spreadsheet, or a fellow observer shared it with you.  Copy the list file
into the ``obslists/`` folder of the PiFinder's :ref:`shared data
folder <connectivity:shared data access>`, then load it from Obs Lists in the Objects
menu.

.. image:: images/user_guide/obs_lists_menu_docs.png

The PiFinder reads observing lists in all of these formats.  It recognizes each by its file
extension and, for ``.txt`` files, by the content itself:

.. list-table::
   :header-rows: 1

   * - Format
     - Extension
   * - `SkySafari observing list <https://support.simulationcurriculum.com/hc/en-us/articles/236161107-SkySafari-5-Observing-Lists>`_
     - ``.skylist``
   * - PiFinder native
     - ``.pifinder``
   * - CSV
     - ``.csv``
   * - `Stellarium observing list <https://stellarium.org/guide/>`_
     - ``.sol``
   * - `Autostar / Meade tour <http://www.weasner.com/etx/autostar/as_tours.html>`_
     - ``.txt``, ``.mtf``
   * - `Argo Navis catalog <http://www.wildcard-innovations.com.au/downloads/documentation/argoman10.pdf>`_
     - ``.txt``
   * - `NexTour / Celestron tour <https://www.nexstarsite.com/PCControl/NexRemote.htm>`_
     - ``.hct``
   * - `EQMOD tour <https://eq-mod.sourceforge.net/tour/>`_
     - ``.lst``
   * - `AstroPlanner plan <https://www.ilangainc.com/astroplanner/>`_
     - ``.apd``
   * - Plain text, one object name per line
     - ``.txt``

The Obs Lists screen shows every list it finds, along with any folders.  Folder names appear
in ``[brackets]``, so you can organize lists into subfolders by trip, season, or source.
Scroll with the **UP/DOWN** arrows and press **RIGHT** to open a folder or load a list.

.. image:: images/user_guide/obs_lists_browse_docs.png

When two lists share a name, such as ``Messier Marathon.skylist`` and
``Messier Marathon.csv``, the PiFinder appends the format to tell them apart, as in the
image above.

Loading a list matches each entry against the PiFinder's catalogs, briefly reports how
many objects matched, and opens the result as a regular
:ref:`Object List <user_guide:object list>` you can sort, browse, and push to.

.. image:: images/user_guide/obs_lists_loaded_docs.png

Entries that match a catalog behave exactly like objects you find by browsing.  Images,
descriptions, and your observation logs all come along.  An entry the PiFinder cannot
match, but that includes coordinates, becomes a one-off object under the code OBS, so
nothing on your list is left behind.

.. note::
   The ``.pifinder`` format is the PiFinder's own JSON list format.  Use it when a planning
   tool offers it, because it carries catalog references, magnitudes, object sizes, and
   coordinate epochs that the other formats drop.  The `observing-list formats reference
   <https://github.com/brickbots/PiFinder/blob/main/docs/ax/catalog/obslist-formats/README.md#the-pifinder-format>`__
   documents its fields, JSON schema, and a worked example.

Importing a CSV list
^^^^^^^^^^^^^^^^^^^^^

CSV is the format to reach for when another tool gives you a list as plain columns: a
spreadsheet, an observing planner, or a sky atlas.  The first line is a header naming the
columns.  The PiFinder reads them by name, so their order does not matter and the case is
ignored.  Only ``Name`` is required, plus coordinates so the PiFinder knows where to point:

.. list-table::
   :header-rows: 1

   * - Column
     - Holds
   * - ``Name``
     - A label for the row, e.g. ``M 3`` or ``My comet``.
   * - ``RA`` / ``Dec``
     - Right ascension and declination (see the coordinate forms below).
   * - ``Magnitude``
     - Brightness, optional.
   * - ``Type``
     - Object type such as ``Gx`` or ``PN``, optional.

The PiFinder accepts common spellings of those headers too.  ``ra``, ``dec``, ``mag``,
``RA_deg`` and ``Dec_deg`` all work.  The RA header can also carry the unit: the PiFinder
reads a decimal under ``RA_h`` or ``RA_hours`` as hours, and one under ``RA`` or ``RA_deg``
as degrees.  Write coordinates in any of three forms:

.. list-table::
   :header-rows: 1

   * - Form
     - RA example
     - Dec example
   * - Decimal degrees
     - ``205.8583``
     - ``+28.244``
   * - Colon-separated
     - ``13:43:26``
     - ``+28:14:39``
   * - Sexagesimal
     - ``13h 43m 26s``
     - ``+28° 14' 39"``

The PiFinder reads a decimal right ascension as **degrees** (0–360) unless its header names
hours.  A small list looks like this::

   Name,RA,Dec,Magnitude
   My target,205.8583,28.2442,6.3
   Comet 2024X,250.667,36.411,11.0

Each row resolves the same way as any other observing list.  If its name matches a catalog
object, you get that object with its images, descriptions, and your logs.  Matching ignores
spacing and capitalisation, so ``M 13``, ``M13`` and ``NGC 224`` all work.  If the name
matches nothing, the PiFinder uses the row's own coordinates as an OBS target.  To keep your
exact coordinates for an object the catalog would otherwise recognize, give the row a name
the catalog does not match.  A prefix, as in ``_M 3``, is enough.

For the complete column reference, see the `observing-list formats reference
<https://github.com/brickbots/PiFinder/blob/main/docs/ax/catalog/obslist-formats/README.md#csv-import>`__.
It covers every accepted header spelling, the coordinate forms, and the import notes.

Object Images
---------------

If you have :ref:`downloaded<software:catalog image download>` the catalog images, you can
see what the selected object looks like in sky-survey images.  The prebuilt PiFinder image does
not include the catalog images.  They are a data pack.  To get them, select Data packs from the
:ref:`user_guide:tools` menu, then select Catalog images and Download.  These appear in the background of
the :ref:`user_guide:object details` screen.  Press the **SQUARE** key to cycle through the
pages of information about each object and view the images in full detail.

The PiFinder rotates each image to match the view through your eyepiece at your position and
time, which helps you identify the faintest objects.

Zoom in and out with the **+/-** keys.  The FOV appears at the bottom of the image, so you
can match it to your eyepiece.

As an example, here are the images available for M57


.. image:: ../../images/screenshots/CATALOG_images_002_docs.png
   :target: _images/CATALOG_images_002_docs.png
   :alt: Catalog Image


.. image:: ../../images/screenshots/CATALOG_images_003_docs.png
   :target: _images/CATALOG_images_003_docs.png
   :alt: Catalog Image


These images match the view through your eyepiece for the telescope you're using, pointing
at a specific area of sky from your current location.  By default they are oriented for a
Newtonian reflector.  If you use a refractor, or an SCT with a star diagonal, set the
orientation options for your telescope as described in :doc:`equipment`.  Use the **+** and
**-** keys to switch between the fields of view of the eyepieces you configured in the
:ref:`Web Interface <connectivity:web interface>`.

Two overlays help you read the image.  Letters near the edge of the field mark the cardinal
directions, so you can relate the view to a chart.  You see two of N, S, E, and W,
depending on how the image is rotated.  A thin outline traces the object's cataloged size
and orientation.  When only the bright core shows in the eyepiece, that outline gives you a
feel for the object's full extent.  You can switch both overlays off under Image in the
:ref:`user_guide:settings menu`.

.. image:: images/user_guide/object_image_overlays_docs.png
   :alt: Object image with cardinal-direction letters and size outline

The bottom left of the screen shows the source of the current image, and the left side
shows the current FOV information.

With the star data of a data pack, the PiFinder can also draw a star chart of the same
field.  An object without an image shows this chart.  For an object that has the two,
press and hold **SQUARE** on the image and select CHART from the
:ref:`user_guide:quick menu` to see the chart.  Select IMAGE there to go back to the image.

Logging Observations
-----------------------

Press the **RIGHT** arrow while viewing any object's details to open the logging interface.
There you add context about your observation and save it to your log.

.. image:: images/user_guide/logging_01_docs.png
.. image:: images/user_guide/logging_02_docs.png

Use the **UP/DOWN** arrows to select one of the four context items to change:

- **Observability**: How easy is it to spot and recognize this object
- **Appeal**: Your overall rating.  Would you recommend it to a friend?

Set these first two with a number key from 1 to 5, or press the **RIGHT** arrow to cycle
through the stars.

- **Conditions**...

  - **Transparency**: A relative measure of contrast.

  - **Seeing**: The stillness of the atmosphere.

- **Eyepiece**: Note which of your eyepieces you're using.

When you're done, use the **UP/DOWN** arrows to select **SAVE LOG** and record your
observation.  You can also save straight away, with no context, just to note that you
observed an object.

Logging without a time
^^^^^^^^^^^^^^^^^^^^^^

The PiFinder gets the time from the GPS, or from you in Place & Time.  If you log an object
before it has a time, it still saves the observation.  It shows **Logged! Time uncertain**
and uses the time of its own clock.  The PiFinder keeps no time while it is off, so that
time can be wrong.

To correct the time, open Observations in the web interface.  An observation with the
uncertain time has an orange **time uncertain** mark.  Select the **uncertain times** mark at
the top of the page to see only these observations.  Enter the correct date and time of
each one, in the timezone that the page shows, and select **Save**.  The observation then
moves to the correct night and has the mark **time corrected**.


Observing Projects
--------------------

If you're like me, you may enjoy observing projects, such as working through all the
Messier or Herschel objects.  The PiFinder makes these long-term efforts easy.  Log each
object, and it then shows you only the objects you have left that are visible during a
session.

Combine a :ref:`filter<user_guide:filters>` on observation status with an object list
sorted by NEAREST to work through a collection easily.

Power & Charging
=====================================

Every rev4 PiFinder has an internal battery, good for a full night on a single charge.  You
can also keep one running indefinitely from any USB-C power source.  This section covers the
power button, how charging behaves, what the battery indicator tells you, how long a charge
lasts, and how to look after the cell.  For the first time you turn one on, the
:ref:`Quick Start <powering-the-pifinder>` walks through it step by step.

Power button and shutdown
-------------------------

To turn the PiFinder on, press and hold the button marked **PWR**, on the front below the
keypad, for about two seconds.  Holding it until the **PWR** label stays on does no harm.
The **PWR** label gives two short flashes, then stays on.  The welcome screen appears 15 to
20 seconds after the label stays on.  Then the **PWR** label goes out.  This is normal.  The
PiFinder stays on.

.. image:: images/quick_start/rev4_power.jpeg

To shut down, press and hold the button again for about a second.  The screen goes straight
to the shutdown confirmation.  Press and hold the button once more to confirm, or press the
**RIGHT** arrow.  A tone plays, and the PiFinder turns itself off once it has closed
everything down safely.  In normal use you never need to cut the power by hand.  If the
software ever hangs and will not shut down, press and hold **PWR** for more than 14 seconds
to reset the power system.  See :ref:`troubleshooting:the pifinder won't turn on`.

The menus get you to the same place if your hands are already on the keypad.  See
:ref:`user_guide:shutdown`.

.. note::
   On v3 and v2.5 PiFinders power is a small white **slide** switch above the screen:
   facing the screen, slide it right for on and left for off.  Shut down from the menus
   first, then slide the switch off.
   |v3_docs|

Charging
--------

Two USB-C ports sit on top of the case, each named on the faceplate just below it:

- **POWER** runs the PiFinder and charges the battery.  This is the one to plug a charger
  or a power bank into.
- **DATA** is for connecting accessories and other USB devices.

From empty, a full charge takes about six hours with the PiFinder turned off.  Charging
draws up to **1.5A**, so use a supply that can deliver it.  A weaker source charges
proportionally slower.

You can carry on observing while the battery charges.  There is no need to turn the
PiFinder off first.  Expect the charge to take considerably longer that way, because the
PiFinder consumes much of what the charger supplies.  A long charge that leaves the battery
still low almost always means the PiFinder was running the whole time.

The printed letters **CHG** on the faceplate glow red while the battery charges, the same way
the letters **PWR** light up.  They go out once the battery is full.  The glow is bright
enough to distract you once your eyes are dark adapted.  Know what it is before it appears
beside you at the eyepiece.

.. note::
   The last stretch of charging is slow.  As the cell approaches full the charging current
   tapers off, so the **CHG** letters can stay lit for a while after the battery is nearly
   there.  That's normal, not a fault.

.. note::
   v3 PiFinders charge through the optional **PiSugar S Plus** board rather than an
   on-board charger.  Charge a v3 with the slide switch **off**, because one left running
   barely fills at all.  Use the port nearest the back of the case.  Its indicator glows
   blue while charging and green when full, and a full charge takes roughly three hours.
   The port nearest the keypad runs the PiFinder without charging.  It is wired ahead of
   the slide switch, so plugging into it turns a v3 on regardless of the switch position.
   |v3_docs|

The battery indicator
---------------------

The title bar carries a battery glyph, just left of the GPS and solver icons.

.. image:: images/user_guide/battery_full_docs.png
   :width: 30%
.. image:: images/user_guide/battery_mid_docs.png
   :width: 30%
.. image:: images/user_guide/battery_empty_docs.png
   :width: 30%

It estimates **how much longer the PiFinder will run**, not how much charge is left in the
cell.  Take it as a guide to the rest of the evening rather than a precise figure, and
expect it to err on the cautious side.

The glyph empties in coarse steps rather than counting down smoothly, and shows a hollow
outline for the last stretch.

While the battery is charging, a bolt appears in place of the usual glyph.

.. image:: images/user_guide/battery_charging_docs.png

.. note::
   v3 and v2.5 PiFinders have no battery indicator.  The PiSugar board's charge state isn't
   visible to the PiFinder software, so nothing appears in the title bar.
   |v3_docs|

Low-battery warnings and automatic shutdown
-------------------------------------------

The PiFinder warns you twice as the battery runs down: once when the estimate reaches
**10%**, and again at **5%**.  Each is a brief message on screen with a sound to match.

.. image:: images/user_guide/low_battery_warning_docs.png

Measured on the bench under a continuously solving load, the 10% warning arrives about an
hour and a half before the end, and the 5% warning about half an hour before it.  Lighter
use stretches both.  Each warning appears once per discharge rather than repeating, so it
does not nag you for the rest of the night.  Plugging in re-arms them for next time.

When the battery is nearly flat, the PiFinder shows a final warning, plays the shutdown tone
and shuts itself down cleanly.  It stops deliberately rather than letting the power cut out
on its own.

.. image:: images/user_guide/low_battery_shutdown_docs.png

Battery life
------------

A full charge of the 8,000mAh cell runs the PiFinder for about **ten hours**.  Treat that as
a floor rather than an average.  It was measured with the camera solving continuously, the
screen at full brightness and the screen sleep turned off, which is harder work than a real
night at the eyepiece.  Sitting on one object, or stepping away from the telescope, lets the
PiFinder drop into power-save mode and stretches the time considerably.  Turning the
brightness down helps too.  Hold **SQUARE** and press **+** or **-** to adjust the screen
and keypad at any time.

.. note::
   The PiFinder drops into power-save mode after it has been idle for a while.  It dims the
   screen and slows the camera to save power.  Any key press, or movement of the telescope,
   wakes it.  You can change the idle time, or turn it off entirely.  See
   :ref:`user_guide:brightness and sleep`.

Running on external power
-------------------------

Any USB-C source rated for at least **2A** runs the PiFinder: a wall charger, a USB power
bank, or a portable power station's USB output.  Plug it into the **POWER** port.  The
PiFinder then runs from it and tops the battery up at the same time, and you can add
external power mid-session without restarting.  As a rough guide, about 1,000mAh of
power-bank capacity runs the PiFinder for an hour, so a 10,000mAh bank is good for the
better part of a night.

If you hit power dropouts, suspect the cable first.  Some USB-C cables are unreliable at
the ~2A the PiFinder draws, especially on long runs.

.. note::
   On a v3, the port nearest the keypad runs the PiFinder without charging.  That makes a
   useful trick for stretching a long night.  Plug a power bank into that port and turn the
   battery **off**.  The PiFinder then runs on external power, with the cell held in
   reserve for after you unplug the bank.
   |v3_docs|

.. warning::
   Feed the PiFinder **5V USB-C power only**.  To run it from a telescope's 12V supply, you
   must use a 12V-to-5V step-down (DC-DC) converter with a USB-C output.  Never connect 12V
   directly to the PiFinder.  That will damage it.

Battery safety & care
---------------------

The internal battery is a lithium-polymer (LiPo) cell.  Treat it sensibly and it lasts for
years, but like any lithium battery it deserves a little respect.

.. warning::
   Stop using the battery and disconnect power if it ever becomes **swollen, damaged,
   unusually hot, or develops an odour**.  A puffed-up or punctured LiPo cell can vent or
   catch fire.  Do not continue to charge or use a cell in this condition.  Contact us
   about a replacement.

.. warning::
   Do not **puncture, crush, drop, or open** the battery, and don't open the case to get at
   it.  Keep the PiFinder dry.  The battery and electronics are not waterproof.

A few habits keep the cell healthy:

- **Charge through the POWER port only.**  The PiFinder's own charger looks after the cell,
  so just supply 5V USB-C as described above.  There is no need for an external LiPo
  charger, and you should not connect one.
- **Charge where you can keep an eye on it,** and not on or near anything flammable.  Do not
  charge or leave the PiFinder in extreme heat.  A closed car on a sunny day is the classic
  way to cook a battery.
- **Mind the temperature.**  Observers report using the PiFinder from about -15°C (5°F) to
  45°C (110°F).  That range describes the whole PiFinder in the field, not a separate
  battery rating.  Capacity drops in the cold, though the computer's own heat keeps the cell
  warm enough to work in most conditions.  Do not charge a battery that is below freezing.
- **For long-term storage,** leave the cell partly charged rather than full or empty and keep
  it somewhere cool and dry.  Top it up every few months so it does not discharge completely.
- **Dispose of it responsibly.**  Take a worn-out lithium battery to a battery-recycling
  drop-off, not the household rubbish.

.. note::
   On a v3, the battery and its charger are the optional **PiSugar S Plus 5000mAh** board,
   which is also the only compatible replacement part.  Other PiSugar models share the I2C
   bus with the PiFinder's motion sensor and cause problems, so make sure you fit the
   S Plus.  Don't attempt to disassemble the board itself.
   |v3_docs|

Settings Menu
==============

All user-configurable items live in the Settings Menu, near the bottom of the main
PiFinder menu.

.. image:: images/user_guide/settings_01.png

The top items collect several options under User Preferences, the Chart Screen, and the
:ref:`object image <user_guide:object images>` overlays.  An ellipsis (...) indicates
more options below.

.. image:: images/user_guide/settings_02.png

Below the general UI options are settings for which :ref:`connectivity:wifi` mode your
PiFinder is in, and for its physical configuration.

.. image:: images/user_guide/settings_03.png

The Advanced submenu, near the bottom of the Settings Menu, holds the hardware setup you
normally configure once: PiFinder Type, Camera Type, Lens, and GPS Settings (type and baud
rate).  Opening it shows a brief "Options for DIY PiFinders" reminder, because on a fully
built PiFinder these already match your hardware.  For PiFinder Type, see
:ref:`user_guide:positions and pifinder type`.

Brightness and Sleep
--------------------

Hold **SQUARE** and press **+** to make the screen and keypad brighter.  Hold **SQUARE** and
press **-** to make them dimmer.  This works on any screen.

Press and let go of the first **-** or **+** within about a second of pressing **SQUARE**,
or the Quick Menu opens.  If it opens, press **SQUARE** to exit it, then try again.  After
the first step, you can keep **SQUARE** held for more presses.

Each press gives one step when you let go of the key.  Holding **-** or **+** down does not
repeat it.  To change the brightness a lot, press several times.  A new rev4 PiFinder ships
at full brightness, so the first press of **+** does nothing.  Press **-** first.  The steps
are hard to see in daylight.  At a dark site, turn the brightness right down to protect your
night vision.

The keypad backlight follows the screen.  To set the keys brighter or dimmer than the
screen, from the main menu select Settings, select User Pref, then select Key Bright.

By default, after 30 seconds with no key press, the PiFinder goes to sleep, also called
power-save mode.  It dims the screen and slows the camera and its other work, to save
battery and prevent glare at the eyepiece.  A key press or movement of the PiFinder wakes
it.

Only a key press resets the timer, so slow work at the telescope can dim the screen while
you watch it.  To change the delay, or to turn sleep off, from the main menu select
Settings, select User Pref, then select Sleep Time.  The options are Off, 10s, 20s, 30s, 1m
and 2m.

The Focus screen keeps the PiFinder awake, so the star images and the HFD number keep
updating.

Sounds
------

A rev4 PiFinder has a small buzzer.  It plays a short tone on each key press, at startup
and shutdown, and with every low-battery warning.  The Volume menu item, in User
Preferences, sets how loud they are.  Its options are Off, or 1 through 5.  Selecting a
level plays a sample tone at that level, so you can set it by ear.

.. image:: images/user_guide/volume_setting_docs.png

The tones vary in loudness by design: the buzzer is far louder at some pitches than
others, so a cue pitched away from its loudest note sounds softer.  Set Volume to Off if
you'd rather observe in silence.

.. note::
   v3 and v2.5 PiFinders have no buzzer.  The Volume setting appears on those PiFinders too,
   but nothing sounds.
   |v3_docs|

Positions and PiFinder Type
---------------------------

The rev4 body rotates on its foot to three positions: Left, Right and Straight.  Use the
position that turns the screen toward you when you observe.  The PiFinder Type setting tells
the software which position the body is in.  The star chart and the Push-To directions then
come out the right way round.  A wrong PiFinder Type sends you the wrong way.  You move the
telescope the way the arrows point, and the object moves further away.

A new PiFinder is set to Rev4 Right, and it usually ships in the Right position.  Check the
PiFinder Type each time you rotate the body.

.. image:: images/quick_start/qs_positions.*
   :width: 560px
   :alt: Face the screen. Where does the camera point? Three pictures of the PiFinder
         seen from above. If the camera points to your left, select Rev4 Left. If it
         points away from you, select Rev4 Straight. If it points to your right, select
         Rev4 Right.

To find the right PiFinder Type, face the screen and look at where the camera points:

- The camera points to your left: **Rev4 Left**.
- The camera points to your right: **Rev4 Right**.
- The camera points away from you: **Rev4 Straight**.

On a Dobsonian, most owners turn the screen toward the side with the focuser, so the position
is Left or Right.  A screen that faces back, away from the aperture of the telescope, is
Straight on any telescope.

.. figure:: images/quick_start/rev4_on_scope.jpeg
   :width: 60%
   :alt: A rev4 PiFinder in the Right position on the upper end of a truss Dobsonian. The
         focuser and an eyepiece are below it.

   Rev4 Right on a truss Dobsonian.

.. PHOTO NEEDED: a rev4 on a telescope in the Left position, from where the observer stands.
   Three photos of the positions, each taken facing the screen, are planned.  Until they
   exist, the qs_positions diagram above stands in for them.

.. figure:: images/mounting/dob_straight_cross_slot_shoe.jpg
   :width: 60%
   :alt: A rev4 PiFinder in a finder shoe beside the focuser of a Dobsonian. The screen
         faces the viewer.

   Rev4 Straight on a Dobsonian.  The screen faces back, away from the aperture.

In the Straight position the screen tilts up toward you at 45°.  It leans back, so it faces
up toward you when you stand behind the telescope.  The Straight position suits a telescope
that you focus from the rear, such as a refractor or a Schmidt-Cassegrain.  You read the
angled screen from behind the telescope, where you already stand to observe.  This is why
rev4 has no Flat position.  If the telescope sits above head height, or you point it very
high, turn the body to Left or Right.  The screen is easier to read from the side.

Rotate the body first.  Then set the PiFinder Type to match.

To rotate the body, take hold of it and turn it firmly.  You do not need to loosen anything.
The rotation joint is spring-loaded, and the body drops into each position and stays there.
It can be stiff.

The body turns through 180° only.  If it stops, turn it the other way.  Do not force it.

.. image:: images/quick_start/rev4_convert.gif
   :width: 50%
   :alt: The body of the PiFinder turning on its foot between the three positions.

To set the PiFinder Type:

1. From the main menu, select Settings, scroll down to Advanced, then select PiFinder Type.
   Advanced shows the message "Options for DIY PiFinders" for two seconds as it opens.  The
   message clears by itself.  PiFinder Type applies to every PiFinder, ready-built ones
   included.
2. Scroll to the Rev4 option that matches the position, and press **RIGHT** to select it.
   The three Rev4 options are at the bottom of the list.  A check mark shows the current
   PiFinder Type.
3. The PiFinder software restarts.

The four pictures below show steps 1 and 2 in order.

.. image:: images/quick_start/settings_advanced_select.png
   :width: 45%
   :alt: The Settings menu with Advanced selected.
.. image:: images/user_guide/advanced_message_docs.png
   :width: 45%
   :alt: The message "Options for DIY PiFinders" over the Settings menu.

.. image:: images/quick_start/settings_menu_config.png
   :width: 45%
   :alt: The Advanced menu with PiFinder Type selected.
.. image:: images/quick_start/pifinder_type_select.png
   :width: 45%
   :alt: The PiFinder Type list. Rev4 Left, Rev4 Right and Rev4 Straight are at the bottom.
         A check mark shows Rev4 Right.

The full list of PiFinder Types, from the top: Left, Right, Straight, Flat v3, Flat v2,
AS Bloom, AS Heart, Rev4 Left, Rev4 Right and Rev4 Straight.

**AS Bloom** and **AS Heart** sit just above the Rev4 options.  Each one names a
telescope, not a position.  You can order the Bloom and the Heart telescopes from Analog Sky
with a PiFinder built into the telescope.  If you observe with one of them, select the
option that matches it.

.. note::
   The five options at the top of the list are for v3 and v2.5 PiFinders.  Left, Right
   and Straight mean the same as on rev4, but on those PiFinders the build sets the
   position, not a rotation.  Flat v3 and Flat v2 sit with the lens on top and the screen
   angled back toward you.
   |v3_docs|

Connectivity
==============

The PiFinder hosts its own WiFi network, so your phone or tablet can join it anywhere.
**Start > Connect** shows a QR code to join it.  It can also join your home network instead.  Switch between
the two modes from the :ref:`user_guide:settings menu`, and check the current mode and
address on the :ref:`user_guide:status screen`.  From a connected device the PiFinder
answers at ``http://pifinder.local``.  The :doc:`connectivity` page covers the web
interface, SkySafari and other planetarium apps, and the shared data folder.

Tools
==========================

Near the bottom of the main PiFinder menu, the Tools menu item leads to a set of screens
that aren't observing-related but provide useful information or let you perform actions:
checking the PiFinder's :ref:`status<user_guide:status screen>`, selecting your active
:doc:`telescope and eyepiece <equipment>`, setting your place and time by hand,
:ref:`updating the software<user_guide:update software>`, and
:ref:`shutting down<user_guide:shutdown>` or restarting.

.. image:: images/user_guide/tools_menu_docs.png

For the full tree and a note on what every item does, see the
:ref:`Tools section of the Menu Map<menu_map:tools>`.  The sections below cover the screens
you reach for most often.

Status Screen
----------------------------------

The Status Screen is the central place to check the PiFinder's current state and operation.

.. image:: images/user_guide/status_screen_docs.png

Some of the key information shown:

- The current solver state, as LAST SLV on the top line.  It shows the seconds since the
  last plate solve, the solve type (I for IMU, M for the movement of the mount or C for camera), and, for a camera solve,
  the number of stars matched.
- WiFi information a bit further down, including the current WiFi mode, network name, and
  IP address.
- The GPS rows near the bottom.  The list is longer than the screen, so scroll down to
  see them.  GPS MSG names the last message from the GPS receiver, with how long ago it
  arrived.  On a healthy link the names change constantly and the age stays under a
  second.  A frozen name with a climbing age, or names starting with ``?``, point to a
  GPS problem.  See :ref:`troubleshooting:the gps never locks`.
- IMU and BATT, the check of the IMU and of the battery charger at startup.  If the IMU
  does not answer correctly, IMU shows ``FAULT`` or ``ABSENT``, and the PiFinder shows
  "IMU fault" after the start.  Plate solving still works, but the position changes only
  after each solve, not while you move the telescope.  BATT shows ``OK``, ``FAULT``, or
  ``--`` on a PiFinder without a battery.  After a fault, contact support.
- The CARD rows at the end of the list.  They show the health of the SD card.

  - CARD is ``OK``, ``WARN`` or ``FAULT``.  ``WARN`` means that a read or a write of the
    card failed, or that the card is almost full.  ``FAULT`` means that the card has
    damaged data, or that it is read-only (``RO``).  After a ``FAULT``, make a backup of
    your data in the web interface.  Then write the release to the card again or use a new
    card.  See :doc:`sd_card`.
  - CARD ERR is ``0`` on a good card.  If not, it shows each type of error with its count:
    ``w`` write, ``r`` read, ``f`` flush, ``c`` corruption, ``g`` generation.  The counts
    stay after a restart.
  - CARD FREE is the free space.

  The PiFinder does not read the full card for this check.  ``OK`` means that it found no
  error during normal use.  A card with the ext4 layout of an older release shows ``--``.

Place & Time
----------------------------------

The PiFinder needs to know where and when it is to turn the sky's coordinates into the
directions it gives you.  Its built-in GPS handles this automatically.  You do not have to
wait for a fix, or have GPS at all, to get going.  Open Tools, then Place & Time, to set
everything by hand.

Set Location gathers the ways to manage your observing site:

- **Enter Coords** lets you type your latitude, then longitude, then altitude with the
  number keys.  The **+** key flips the sign for southern latitudes and western longitudes.
- **Load Location** recalls one of your saved sites, and **Save Location** stores the
  current one so you can select it again next time.

Set Time/Date sets the clock when there's no GPS.  Enter the time, and the PiFinder moves on
to a date-entry screen.  The PiFinder protects a time you set by hand, so a later GPS fix
does not overwrite it and your manual clock stays put.  Reset Location and Reset Time/Date
discard what's set, if you'd rather start fresh or hand control back to GPS.

.. note::
   With your location and time set by hand, the PiFinder is fully usable without a GPS
   signal.  You can focus, align, browse objects, and push to them.  The
   :ref:`user_guide:star chart` and Align screens also work before a GPS lock.

Getting a GPS lock
----------------------------------

The PiFinder's GPS receiver takes a few minutes to work out where it is.  This is normal,
and it is the part of the first night that surprises people most.  Knowing what the
receiver is doing saves you from chasing a fault that isn't there.

Before it can fix a position, the receiver has to download orbit data from the satellites
themselves.  That download runs at a slow, fixed rate, so it takes several minutes however
good your sky is.  Expect longer after the PiFinder has been off for a while, or when you
have travelled a distance since the last session.  Later nights at the same site are
quicker, because the PiFinder still holds usable data.

Open the Start menu and select GPS Status to watch progress.  That screen turns the camera
off, which cuts electrical noise and helps the receiver hear more satellites.  It shows
**Lock boost on** while it does this.  Leave the PiFinder on that screen and let it work.
The screen has two views, a large-text summary and a full details view.  Press **SQUARE** to
change between them.  When the lock shows, press **LEFT** to go back.  The camera then turns
on again.

.. image:: images/quick_start/GPS_Status.png
   :width: 45%
   :alt: The GPS Status summary. Lock boost on, Lock Type None, and Sats seen/used 16/0.
.. image:: images/quick_start/GPS_Status_details.png
   :width: 45%
   :alt: The GPS Status details view. Sats seen/used 5/0, the error 57.6 km, Lock No, the
         altitude and the time. The latitude and longitude values are blacked out in this
         picture.

Four things are worth knowing while you wait:

- **"Sats seen/used: 0/0" is not a progress bar.**  It reads 0/0 for most of the wait and
  then climbs quickly near the end.  A long run of zeros does not mean the receiver has
  failed or that the sky is blocked.
- **Leave the PiFinder on.**  Turning it off and on again restarts the download from the
  beginning.  Rebooting every few minutes to check on it is the one reliable way to never
  get a lock.
- **Your phone is not a fair comparison.**  Phones use assisted GPS.  They download the same
  orbit data over the mobile network in seconds and already know roughly where they are.  A
  phone showing dozens of satellites next to your PiFinder tells you nothing about
  conditions.
- **Give the receiver a clear view.**  It needs open sky.  Indoors, under a roof, or hard up
  against a wall all slow it down or stop it.  On every PiFinder the GPS antenna is under the
  top of the case.  On rev4 that is the side with the USB ports.  When your view of the sky
  is limited, point the top of the case at the open sky.

Once the fix arrives, the Lock Type on the GPS Status screen tells you how good it is:

- **Accurate** is a 2D fix.  It gives latitude and longitude without altitude.
- **Precise** is a 3D fix, which adds altitude.

Both are plenty.  The PiFinder only needs a rough position on Earth to point your telescope,
so a night that reads Accurate works exactly as well as one that reads Precise.  **Limited**
and **Basic** appear before a full fix, while the receiver is still settling.

After the first lock, the PiFinder does not go back to no lock.  In sleep, the satellite icon
fades slowly while it flashes, and that can look like a lost lock.  Press a key to wake the
PiFinder, then look at the title bar again.

.. note::
   You do not have to wait.  If the sky is good and you would rather start observing, enter
   your location and time by hand as described above.  Everything works from there.

Update Software
------------------

The PiFinder can download and install software updates directly from its screen and keypad.
To start, select Software Upd from the :ref:`user_guide:tools` menu.

Updates happen on the PiFinder itself, so there is no need to send it anywhere.  New PiFinders
often ship a version or two behind the latest release, so running an update is a normal part
of your first night out.

The PiFinder needs internet access, so put it in Client Mode connected to a WiFi network.
See :ref:`connectivity:connecting to a new wifi network` for details.

The screen shows the installed version at the top, then a channel, then the versions in that
channel.  Press **RIGHT** on the channel to change it:

* **Stable**: tested releases.  Use this channel unless you want to help test.
* **Beta**: test releases of the next version.
* **Rollback**: the versions that were installed on this PiFinder before.  This channel works
  without internet, so you can go back to a version that worked.
* **Unstable**: development builds.  This channel shows only when Dev Mode is on.  To turn
  it on, select Experimental near the bottom of the Tools menu, select Dev Tools, then set
  Dev Mode to On.

.. image:: images/user_guide/software_update_01_docs.png

Press **DOWN** to move into the list of versions.  The selected version shows when it was
built.

.. image:: images/user_guide/software_update_02_docs.png

Press **RIGHT** to select the version.  The next screen shows the version and three options:

.. image:: images/user_guide/software_update_03_docs.png

* **Install** starts the update.  The PiFinder downloads the update, installs it and
  restarts.  This can take several minutes.
* **Notes** shows the release notes of the version.
* **Cancel** goes back to the list.

On battery, **Install** shows only when the battery has 20% charge or more.  Below that, the
screen asks you to plug in USB-C power.  An update keeps the running version until the
switch, so a flat battery during the download leaves the PiFinder as it was.

Press **SQUARE** in the list to check for new versions again.

.. note::
   If the screen says it can't reach the update server, the PiFinder has no internet.  It is
   either in Access Point mode, or its WiFi is not configured.  Put it in Client mode on a
   network with internet access (see :ref:`connectivity:connecting to a new wifi network`).
   Re-imaging the SD card is not the fix for this.  If WiFi is configured but the check still
   fails, move closer to the router or re-enter the network details.

If the PiFinder does not start after an update, use recovery mode.  See
:ref:`troubleshooting:the pifinder fails to start after an update`.

You can also download a pre-built image of any software release and write it to the
PiFinder's SD card.  See our `release page <https://github.com/brickbots/PiFinder/releases>`_
for information about each release and a download link.

Instructions for writing release images to an SD card are on the :doc:`software setup<software>`
page.

Reports
^^^^^^^

You can help the PiFinder project find bad updates.  In the :ref:`user_guide:settings menu`,
select User Pref, then Reports, then Upgrades or Full.  The setting is Off until you change
it.  When you select Upgrades or Full, a page shows what the PiFinder sends and when.

* **Upgrades** sends a short report on each update.
* **Full** sends the same report.  After an update that goes wrong, it also sends the system
  logs.

The PiFinder sends the report automatically.  There is no button to press.

* **A failed update:** the PiFinder sends the report at once.
* **A good update, or a return to the old version:** the PiFinder sends the report after the
  restart.
* **No internet:** the PiFinder keeps the report and sends it at a later start.

The report has these items:

* the version before the update and the version that you selected,
* the result, for example: the update worked, it failed, the SD card was full, or the
  PiFinder went back to the old version,
* the last step of the update, and the cause of a return to the old version,
* the time of each step and the size of the update,
* the Raspberry Pi model, the PiFinder board type and the camera type,
* your nickname, only if you set one.

The nickname is optional.  Select Reports, then Nickname, and type a name of at most 12
characters.  Press **LEFT** to save it.  With a nickname, the PiFinder team can find your reports
when you ask for help.  To remove it, delete the text and press **LEFT**.

The report has no location, no WiFi data, no logs and no number that identifies your
PiFinder.  The server stores the report without your internet address.  As with each download,
the access log of the server keeps the address for 30 days.

With **Full**, the PiFinder also sends its diagnostics record when an update fails, when the SD
card is full, or when the PiFinder goes back to the old version.  The record is a text file of at
most 1 MB with the errors and the system logs.  It helps the PiFinder team to find the cause.
The logs can contain the names of WiFi networks, network addresses and device names.  They do
not contain your WiFi passwords, your pictures or your observing log.  The server deletes the
record after 90 days.  You can read the record first: it is in the folder
**PiFinder_data/diagnostics**.

Set Reports to Off to stop.  At the next start, the PiFinder deletes the reports that it did
not send yet.

Polar Alignment
---------------------------

An equatorial platform or equatorial mount tracks the sky by turning your telescope around a
single axis that's meant to point at the celestial pole.  That axis is the platform's pivot,
or the mount's right ascension axis.  The closer it is to the true pole, the longer objects
stay put in the eyepiece.  The Polar Alignment tool measures how far your axis sits from the
pole and walks you through correcting it.  It works from ordinary plate solves, so you need
no polar scope and no sight of Polaris.

It lives near the bottom of the main menu: open Tools, scroll down to Experimental, and
select Polar Align.

The tool solves the sky at two or three points while you rotate around that axis between
them.  You turn the platform, or slew the mount in right ascension only.  The PiFinder then
works out where the axis points from how the view shifts.  The measurement is only as good
as the solves behind it, so before you start make sure the PiFinder has a GPS lock, is
focused, and is solving reliably.  When you turn the mount or the platform yourself, turn its
sidereal tracking off as well, because the measurement assumes the telescope holds still
except when you rotate it.

The tool has two modes.  In the platform mode you turn the platform or the mount yourself.
In the mount mode an equatorial GoTo mount turns its right ascension axis for you.  The first
screen shows the mode in its title: **PLATFORM PA** or **MOUNT PA**.

The PiFinder chooses the mode when you press **SQUARE** on the first screen.  It uses the
mount mode when mount control is on and an equatorial mount is connected.  Otherwise it uses
the platform mode.  The mode then stays for the whole measurement, and the top right of the
capture screen shows **MOUNT** or **PLATFORM**.  A mount that you connect later does not
change the mode.  To change it, press **-** to cancel, and then press **SQUARE** to start
again.

.. note::
   The PiFinder cannot turn an alt-az mount around the polar axis.  With an alt-az mount
   connected, the PiFinder shows **Alt-az mount: turn by hand** and uses the platform mode.

.. image:: images/user_guide/polar_align_intro_docs.png

.. note::
   This aligns the rotation *axis*, not the PiFinder to your eyepiece.  The one rule that
   matters: between captures, move only *around* that axis.  On a platform, keep the
   telescope clamped to the platform and rotate the platform.  On an equatorial mount, lock
   the declination axis and slew only in right ascension.  During adjustment, move the axis
   itself with your altitude and azimuth adjusters, not by slewing the telescope.

To take a measurement in the platform mode, open Polar Align and press **SQUARE** to begin,
then:

1. Aim the telescope a few degrees away from the pole, not at it.  The screen shows how far
   the live solve is from the pole, for example **Pole 8° OK**.  In the platform mode, aim
   2° to 12° from the pole.  If the line says **far** or **near**, the screen tells you
   which way to move.  Wait for the screen to report a recent solve, and press **SQUARE** to
   capture the first point.  :ref:`user_guide:getting a good measurement` below gives the
   best aim and sweep for each mount.
2. Rotate around the axis by at least 5°, turning the platform or slewing in right
   ascension only.  Wait for a fresh solve, then press **SQUARE** for the second point.
3. For a stronger result, rotate at least 5° farther and capture a third point.  Three
   points let the PiFinder check how well the captures agree.  To stop at two points
   instead, press **0** to solve now.

.. image:: images/user_guide/polar_align_aim_docs.png

In the platform mode, each point must be at least 5° from the point before it.  Thus a
platform with 15° of travel gives 3 points, for example at 0°, 7° and 15°.  If the screen says
'Rotate more', the last capture was too close to the point before it, and the PiFinder
dropped it.  Rotate farther and capture again.  Points at equal steps give the best result.

To take a measurement in the mount mode, open Polar Align and press **SQUARE** to begin,
then:

1. Press **5** for the GoTo start.  The mount moves to a start about 8° from the pole, with
   room for both turns, and the screen shows **The mount moves**.  You can also aim by hand,
   6° to 12° from the pole, until the screen shows **OK**, for example **Pole 8° OK**.  When
   the mount stands still, wait for a recent solve, and press **SQUARE** to capture the
   first point.
2. The mount turns its right ascension axis, and the screen shows **TURNING RA**.  Keep clear
   of the telescope.  When the mount stands still, the PiFinder waits 2 seconds and captures
   the second point by itself.
3. The mount turns again in the same direction and by the same angle.  The PiFinder then
   captures the third point.

Each turn is 30° or less, and at least 11°.  Both turns go in one direction, so your aim is
one end of the sweep.  The PiFinder chooses the direction before the first turn.  When both directions have room, it
turns toward the meridian, because the telescope points higher there.  The turns stay 3°
away from the meridian, and the telescope stays above 15° altitude, or above the altitude
limit of the mount settings when that is higher.  If the mount has no room for the turns,
the screen tells you what to do:

- **Too low: aim higher**.  Only the altitude limit stops the turns.  Aim the telescope
  higher and try again, or press **5** for the GoTo start.
- **No room to turn: press 5**.  Press **5** for the GoTo start, which has room for both
  turns.

A German equatorial mount that tracked past the meridian without a flip has its
counterweight up.  A turn further in that direction can hit the pier.  When the mount reports
its pier side, the PiFinder then turns only toward the meridian.  If that turn has no room,
the screen shows **Flip sides: press 5**.  The GoTo start moves the telescope to the other
side of the mount, and the counterweight goes down.

Press **-** to stop a turn.  If the mount does not finish a turn, the screen says so.  Press
**SQUARE** to turn the rest of the turn, or **-** to cancel.  If the mount turned 11° or more
since the last point, the screen shows the angle, for example **Turned 26°**.  Then press
**SQUARE** to capture the point there, or **5** to turn the rest.  The turns together never
go past the planned sweep.  If a turn went too far, the next turn is shorter.  If no room is
left for the third point, the screen shows **No room to turn**.  Press **0** to solve with
the points so far.  The same applies when the screen shows **Mount
lost** or **Mount did not answer**: press **SQUARE** when the mount is back.  While the mount
is lost, the hint shows only **CANCEL**.  In both cases the PiFinder sends a stop to the
mount.  Thus the mount does not turn by itself when it answers again.

When the PiFinder refuses a key press, the screen tells you what to do, for example **Unpark
the mount**, **Connect the mount** or **Wait for GPS lock**.  The mount also checks each turn.
If it refuses a turn, it shows the cause and the action, for example **Mount slewing: wait**,
**Mount parked: unpark first**, **Flip sides: press 5** or **No room to turn: aim higher**.

The mount tracks during the turns and the captures.  With **Tracking** Off in the mount
settings, the PiFinder turns tracking on before the first turn and shows **Tracking on**.
After the last capture the mount tracks as the setting says again.  A stop, a park, a
cancel, or leaving the tool also ends this tracking.

Once it has enough rotation, the PiFinder switches to a live readout showing how far the
axis is from the pole, as push-to offsets in altitude and azimuth.  Turn your altitude and
azimuth adjusters to follow the arrows until both readings fall to zero.  On a platform
those are the platform's adjusters.  On a mount they are the polar-alignment bolts.  The
readout refreshes with each new solve.  If it shows 'No solve', hold everything still until
the PiFinder solves again.

.. note::
   Before touching the adjusters, lock *both* of the mount's axes.  Right ascension is the
   one everyone forgets, because you unlocked it to rotate between captures.  A clutch that
   slips while you work the adjusters quietly ruins the correction.  On a platform, leave
   the telescope alone entirely and adjust only the platform.

.. note::
   Turn Sleep Time off before you start.  Adjuster knobs move the telescope too slowly for
   the motion sensor to notice, so the screen dims part way through an adjustment even
   though you are working.  Only key presses hold the PiFinder awake, and the longest sleep
   delay is 2 minutes, so **Off** is the setting that suits this job.  Sleep Time sits under
   User Pref.  See :ref:`user_guide:brightness and sleep`.

   The same applies to a motorized mount at guide speed.  A slow slew may not register as
   motion, so the Push-To numbers appear to freeze and then jump when the PiFinder wakes.

.. image:: images/user_guide/polar_align_adjust_docs.png

The top line summarises the measurement: the number of points used, the total sweep, and,
for a three-point solve, a fit rating of ``ok``, ``mid``, or ``bad``.  The rating is an
estimate of the error in the result.  ``ok`` means less than 15 arcminutes, ``mid`` less than
30, and ``bad`` 30 or more.  The rating uses the fit and the sweep together, so the same fit
is worse after a smaller sweep.  A poor fit usually means something moved between captures
that shouldn't have, for example a bump of the telescope.  Redo the measurement.

Press and hold **SQUARE** to open the :ref:`user_guide:quick menu`, which gathers the
advanced actions.  **STATS** opens a read-only detail view.  **REDO PT** drops just the
last point so you can recapture it.  **Roll On/Off** switches between a full three-axis
fit and an RA/Dec-only fit that ignores camera roll, which is useful after a camera flop.
:ref:`user_guide:getting a good measurement` covers which fit suits each mount.  During a
turn and the capture after it, **REDO PT** keeps the points, and **Roll On/Off** changes only
the fit after the last capture.

.. image:: images/user_guide/polar_align_marking_menu_docs.png

The STATS view spells out the correction in both degrees and arcminutes for each axis, the
fitted axis position, the fit quality, and how the captures were spaced in time.  That
detail helps you judge whether a measurement is trustworthy.

.. image:: images/user_guide/polar_align_stats_docs.png

To start a fresh measurement at any time, press **SQUARE**.  To exit the tool, press
**MINUS**.

Getting a good measurement
^^^^^^^^^^^^^^^^^^^^^^^^^^

The connection between the PiFinder and the telescope is never perfectly rigid.  Small
flexures grow with how much the PiFinder's attitude changes between captures, and they show
most strongly in camera roll.  Wider sweeps are better in theory, but in practice the sweet
spot is a moderate sweep taken close to the pole, which keeps the PiFinder's attitude nearly
constant.

On an equatorial mount that you turn yourself, in the platform mode:

- Point the declination axis so the telescope sits roughly 7–10° off the mount's polar axis.
  Measure from wherever that axis points now, not from where the true pole is.
- Sweep roughly 30–45° in right ascension: take the middle capture with the PiFinder's
  screen roughly vertical, and the first and last captures 15–22° either side of it.
- Set Roll Off in the Quick Menu.  Flexure shows up most strongly in roll, so the fit is
  better without it.

On an equatorial mount in the mount mode:

- Point the telescope roughly 7–10° off the mount's polar axis, as above.  The GoTo start
  (key **5**) does this for you.
- The mount sweeps two turns of up to 30° each from your aim, so the first capture is one
  end of the sweep and not the middle.
- The fit starts with Roll On, as every measurement does.  Set Roll Off in the Quick Menu
  for the fit without roll.

On an equatorial platform:

- Aim the telescope close to Polaris, ideally within 5°.
- Keep Roll On.  Aimed this close to the axis, the pointing barely shifts between captures,
  so the roll change carries most of the rotation information.
- Position the PiFinder so its screen is vertical at the middle of the platform's travel.
  That also keeps the altitude and azimuth arrows matching the real directions while you
  adjust.

Expect the result to land within 20–30 arcminutes of the pole.  A very rigid connection
between the PiFinder and the telescope, plus a wider sweep, can bring that down to around
10.  That won't match a polar scope, or a routine that images through a rigidly mounted
telescope with a much smaller field of view.  It is still a solid alignment when the pole is
hidden from your site or you have no polar scope, and it is close enough to put Polaris into
a polar scope's reticle.

Shutdown
---------------------------

You do not strictly have to shut down before you cut the power, but the PiFinder is a
computer and skipping the shutdown risks file corruption.  Some MicroSD cards are more
sensitive than others.

The quickest route is the power button.  Press and hold it for about a second, and the
confirmation below appears from wherever you are.

.. image:: images/quick_start/shutdown_confirm.png

Press and hold the power button again, or press the **RIGHT** arrow, to confirm.  Press the
**LEFT** arrow to go back.  The shutdown takes about 10 seconds.  When the screen and keypad
turn off, the PiFinder is off.

**SQUARE** does not confirm on this screen.  Press and hold it and the Quick Menu opens
instead.  For what each key does, see :ref:`user_guide:the menu system`.

The keypad gets you to the same screen.  The Tools menu offers a Shutdown menu item under
Power, and the Quick Menu is faster:

- Press and hold **LEFT** for more than a second to jump to the main menu
- Press and hold **SQUARE** to open the Quick Menu

.. image:: images/quick_start/main_menu_01_docs.png
   :width: 45%
.. image:: images/quick_start/main_menu_marking.png
   :width: 45%

- Press **DOWN** to select the SHUTDOWN option

.. note::
   On v3 and v2.5 PiFinders there is no power button, so use the keypad route above.  Once
   the screen and keypad turn off it's safe to slide the power switch off or unplug the
   battery.
   |v3_docs|
