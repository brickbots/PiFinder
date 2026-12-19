Quick Start
===========

Congratulations on your new PiFinder. This guide takes you from the box to your first object
in ten steps.

.. _which-pifinder-do-i-have:

This page is for the PiFinder rev4. If you have a v3 or earlier PiFinder, use the
`v3 Quick Start <https://pifinder.readthedocs.io/en/v3_hardware/quick_start.html>`_. If you
are not sure which you have, see :ref:`troubleshooting:which pifinder do i have?`.

The PiFinder takes pictures of the sky and compares the stars with its star database. This
is called *plate solving*. It tells the PiFinder where your telescope points, so the
PiFinder can guide you to any object you select.

Do steps 1 to 5 in daylight. Do steps 6 to 10 outdoors on your first clear night. Indoors
the PiFinder cannot see stars or GPS satellites, so it cannot solve or get a GPS lock there.


At the table
------------

.. _unboxing:

1. Remove the spare lens cap
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. figure:: images/quick_start/rev4_cap_holder.jpeg
   :width: 360px
   :alt: A rev4 PiFinder seen from behind and above, with the two USB-C ports on top of
         the case. Below the case, a lens cap sits on the cap holder, directly behind the
         camera. The lens points out of the opposite face and has no cap on it.

   A lens cap on the cap holder, directly behind the camera. The lens points out of the
   opposite face.

In the box are the PiFinder, a packing slip and some stickers.

#. Find the two lens caps. One is on the lens. The spare is on the cap holder, directly
   behind the camera, on the face opposite the lens.
#. Pull the spare cap off the cap holder and keep it.

When you observe, the cap from the lens goes on the cap holder.


.. _powering-the-pifinder:

2. Charge it and turn it on
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. image:: images/quick_start/qs_faceplate.*
   :width: 560px
   :alt: The rev4 faceplate. The POWER port (charge here) and the DATA port (accessories)
         are on top of the case, POWER on the left. The SD card slot is on the left side.
         The screen is on the left of the faceplate. The keypad, the SQUARE key and the
         joystick are on the right. The CHG label lights red while charging and goes out
         when full. The PWR button is at the bottom right: press and hold.

#. Connect a USB-C charger to the **POWER** port. Any 5 V USB-C supply rated for 2 A or
   more works. The **CHG** label lights red while the battery charges. It goes out when
   the battery is full.
#. Press and hold **PWR** for about two seconds.

.. image:: images/quick_start/qs_power_on.*
   :width: 500px
   :alt: Four panels. 1: press and hold PWR for about 2 seconds. 2: the PWR label lights
         up, with 2 short flashes, then stays on. 3: the welcome screen appears 15 to 20
         seconds after the PWR label stays on. 4: the PWR label goes out, and the PiFinder
         stays on.

From empty, a full charge takes about six hours with the PiFinder off. You can use the
PiFinder while it charges.


.. _using-the-pifinder:

3. Learn the joystick and the brightness
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. image:: images/quick_start/qs_controls.*
   :width: 540px
   :alt: Joystick: UP and DOWN scroll, RIGHT selects, LEFT goes back. Pressed straight in,
         the joystick is the same as the SQUARE key. Brightness: hold SQUARE and press +
         for brighter, or - for dimmer. One press is one step. Press several times.
         Holding + or - down does not repeat.

The joystick does almost everything. Move it **UP** or **DOWN** to scroll, **RIGHT** to
select, and **LEFT** to go back. Press it straight in for **SQUARE**.

.. _adjusting-brightness:

.. admonition:: Brightness

   A new PiFinder is at full brightness. Hold **SQUARE** and press **-** to make the screen
   and keypad dimmer, or **+** to make them brighter. Press and let go of the first **-** or
   **+** within about a second of pressing **SQUARE**, or the Quick Menu opens. Each press
   gives one step when you let go of the key. Holding **-** or **+** down does not repeat
   it. Keep **SQUARE** held and press several times, because the steps are hard to see in
   daylight. At a dark site, turn the brightness right down to protect your night vision.

If you are lost in the menus, press and hold **LEFT** to go back to the main menu.

The PiFinder gets the time, the date and your location from its GPS receiver, so you do not
set them.


.. _configuration-setup:
.. _rotating-the-body:
.. _setting-the-pifinder-type:
.. _pifinder-type-entries:

4. Rotate the body and set the PiFinder Type
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. image:: images/quick_start/rev4_convert.gif
   :width: 240px
   :alt: The body of the PiFinder turning on its foot between the three positions.

.. PHOTO NEEDED: three photos taken facing the screen, one with the camera pointing to the
   left, one to the right and one away. qs_positions stands in until they exist.

.. image:: images/quick_start/qs_positions.*
   :width: 560px
   :alt: Three pictures of the PiFinder seen from above. Face the screen and see where
         the camera points. To your left is Rev4 Left. Away from you is Rev4 Straight. To
         your right is Rev4 Right.

On a Dobsonian, most owners turn the screen toward the focuser side. Straight suits a
telescope you focus from the rear, such as a refractor or SCT. To name the position, face
the screen and look where the camera points. To your left is Rev4 Left, to your right is
Rev4 Right, and away from you is Rev4 Straight.

A new PiFinder is set to Rev4 Right, and it usually ships in the Right position. If the
camera points to your right and that suits your telescope, go to step 5.

#. Hold the foot and turn the body firmly. You do not need to loosen anything. It can be
   stiff.
#. The body turns through 180° only. If it stops, turn it the other way. Do not force it.
#. From the main menu, select Settings, scroll down to Advanced (not Mount Type), then
   select PiFinder Type. Advanced first shows "Options for DIY PiFinders" for two seconds.

   .. image:: images/quick_start/pifinder_type_select.png
      :width: 240px
      :alt: The PiFinder Type list. Rev4 Left, Rev4 Right and Rev4 Straight are at the
            bottom. A check mark shows Rev4 Right.

#. Select the Rev4 option that matches. The three Rev4 options are at the bottom of the
   list. The PiFinder software restarts.

For every PiFinder Type, see :ref:`user_guide:positions and pifinder type`.


.. _mounting:

5. Mount it on the telescope
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. PHOTO NEEDED: the bolt on the foot, close up, from the side opposite the camera, with a
   screwdriver on it. rev4_foot_bolt.jpeg is a stand-in cropped from rev4_power.jpeg.

.. image:: images/quick_start/rev4_mounting.jpeg
   :width: 49%
   :alt: A rev4 PiFinder in the finder shoe of a telescope, seen from the camera side.
.. image:: images/quick_start/rev4_foot_bolt.jpeg
   :width: 49%
   :alt: The foot of a rev4 PiFinder in a finder shoe. A Phillips-head bolt runs through
         the hinge of the foot.

#. Slide the foot into the finder shoe on your telescope. Tighten the screws on the shoe.
   If your telescope has no finder shoe, see :doc:`mounting`.
#. Check that the telescope does not block the camera's view of the sky.
#. To tilt the screen toward you, loosen the bolt in the foot (second photo) a turn or two
   with a Phillips screwdriver. The bolt head is on the side opposite the camera. Set the
   angle, then tighten the bolt just enough to hold it.

Any angle works, as long as the camera points where the telescope points. You align the
PiFinder with the telescope in step 9. Until your first night, turn the PiFinder off. Press
and hold **PWR** for about one second, then press and hold it again.


.. _first-time-out:

Under the stars
---------------

Start when you can see several stars in the part of the sky the PiFinder faces.

6. Turn it on
~~~~~~~~~~~~~

#. If the PiFinder is off, press and hold **PWR** for about two seconds.
#. Pull the cap off the lens and push it onto the cap holder.
#. Turn the brightness down. Hold **SQUARE** and press **-** several times.

The GPS receiver starts to search for your location by itself. Do not wait for it. Go to
step 7.


.. _setting-focus-first-solve:
.. _start-with-the-start-menu:

7. Focus the lens, then lock it
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. image:: images/quick_start/start_menu.png
   :width: 156px
   :alt: The Start menu with Focus selected. Below it are Align, Align (Day) and GPS
         Status.
.. image:: images/quick_start/focus_stars_docs.png
   :width: 156px
   :alt: The Focus screen. Four magnified stars, with the HFD number 5.4 in the center.

.. image:: images/quick_start/qs_hfd_scale.*
   :width: 520px
   :alt: The HFD number on the Focus screen. Higher is softer and lower is sharper. Below 6
         is good focus. About 4.5 is as sharp as it gets, unless the air is very steady.

#. Point the telescope at a bright star. From the main menu, select Start, then select
   Focus.
#. Turn the lens an eighth of a turn. Take your hand away and read the HFD number.
#. If the number goes up, turn the lens the other way. Repeat until the number stops going
   down. Below 6 is good focus. About 4.5 is as good as it gets, unless the air is very
   steady.

   .. PHOTO NEEDED: the lens close up, with the lock ring loose and then tight against the
      lens holder. The qs_lock_ring diagram stands in until the photos exist.

   .. image:: images/quick_start/qs_lock_ring.*
      :width: 330px
      :alt: A sketch, not to scale. 1: focus with the lock ring loose on the thread
            between the lens holder and the lens, and turn the lens. 2: then turn the lock
            ring by hand until it is tight against the lens holder. 3: check the HFD number
            again.

#. The lock ring ships loose. Seen from the front of the lens, turn it clockwise by hand
   until it is tight against the lens holder. Check the HFD number again.

The lock ring holds the focus through transport. To change the focus later, loosen the lock
ring first. For the Focus screen in full, see :ref:`user_guide:focus`.


.. _gps-status:

8. Check the title bar
~~~~~~~~~~~~~~~~~~~~~~

.. figure:: images/quick_start/status_both.png
   :width: 352px
   :alt: The title bar of the PiFinder with the satellite icon and the camera icon both
         on.

   Ready. The satellite icon and the camera icon are both on.

.. figure:: images/quick_start/status_no_gps.png
   :width: 352px
   :alt: The title bar of the PiFinder with the satellite icon dim, part way through a
         flash. On the PiFinder the satellite icon flashes while the GPS receiver searches.

   No GPS lock yet. On the PiFinder the satellite icon flashes.

.. figure:: images/quick_start/status_no_solve.png
   :width: 352px
   :alt: The title bar of the PiFinder with an X in the place of the camera icon.

   No solve yet. An X is in the place of the camera icon.

#. Press **LEFT** to go back to the Start menu.
#. Look at the icons at the right of the title bar. If you see an X, go back to step 7.

If the satellite icon still flashes, leave the PiFinder on. A first lock can take several
minutes. If you turn the PiFinder off and on, the wait starts again. If trees or buildings
block part of the sky, point the top of the case at open sky. The GPS antenna is under the
top, the side with the USB ports. You can align in step 9 while you wait. Step 10 needs the
lock.


.. _alignment:
.. _daytime-alignment:

9. Align it with the telescope
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. figure:: images/quick_start/qs_align.*
   :width: 520px
   :alt: The camera sees about 10° of sky. Your eyepiece sees a small part of it, often
         away from its center, which is normal. 1: center a bright star in your eyepiece.
         2: select the same star on the Align screen.

.. image:: images/quick_start/align_intro.png
   :width: 156px
   :alt: The Align screen. A chart of the stars with a reticle, and the hint START ALIGN.
.. image:: images/quick_start/align_start.png
   :width: 156px
   :alt: The Align screen with a small marker and the hint SELECT STAR.
.. image:: images/quick_start/align_select.png
   :width: 156px
   :alt: The Align screen with the marker on a star and the hint SAVE / 0 CANCEL.

#. Center a bright star in the eyepiece of your telescope. Do not use a planet.
#. In the Start menu, select Align. Press **SQUARE** to start.
#. Press **UP**, **DOWN**, **LEFT** or **RIGHT** to move the marker onto the same star. The
   marker jumps from star to star.
#. Press **SQUARE** to save. To cancel, press **0**.

The reticle on the chart usually sits away from the center. This is normal. Align again
each time you put the PiFinder back on the telescope, as with any finder. To align in
daylight on a distant object, see :ref:`user_guide:daytime alignment`.


.. _find-your-first-object:

10. Find your first object
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. image:: images/quick_start/messier_01.png
   :width: 156px
   :alt: The Messier object list with M 13 selected.
.. image:: images/quick_start/M13_locate.png
   :width: 156px
   :alt: Object Details for M 13. Two large numbers, each with an arrow.

#. From the main menu, select Objects, scroll down to By Catalog, then select Messier.
#. The list also shows objects below the horizon, so scroll to one you know is up. Press
   **RIGHT**. Object Details shows two numbers with arrows. If it shows "Searching for GPS"
   instead, wait for the satellite icon to stay on.
#. Move the telescope the way each arrow points. The top number is left and right. The
   bottom number is up and down.

When both numbers are near zero, the object is in your eyepiece.


The Quick Menu
--------------

.. image:: images/quick_start/main_menu_marking.png
   :width: 240px
   :alt: The Quick Menu open over the main menu. A ring with HELP at the top, SHUTDOWN at
         the bottom, and an arrow for each direction.

Many screens have a Quick Menu with extra options for that screen. Press and hold
**SQUARE** for more than a second to open it. It shows up to four options, one for each
direction. Press **UP**, **DOWN**, **LEFT** or **RIGHT** to select the option on that side.
On most screens the **UP** option is HELP, which explains the screen you are on. Press
**UP** and **DOWN** to scroll the help pages. To exit the Quick Menu or the help, press
**SQUARE**. See :ref:`user_guide:quick menu` and :ref:`user_guide:help system`.


.. _shutting-down-the-pifinder:

When you finish
---------------

.. image:: images/quick_start/shutdown_confirm.png
   :width: 240px
   :alt: The Shutdown screen with Confirm and Cancel.

#. Press and hold **PWR** for about one second. The screen asks you to confirm.
#. Press and hold **PWR** again, or press **RIGHT**. **SQUARE** does not confirm.
#. Pull the cap off the cap holder and push it onto the lens.

The PiFinder turns itself off in about 10 seconds. When the screen and keypad turn off, the
PiFinder is off.

Next, read the :doc:`user_guide`. It covers catalogs, observing lists and logging. To use
the PiFinder from your phone, see :doc:`connectivity`.


If something is not right
-------------------------

The screen is too bright or too dim
   Hold **SQUARE** and press **-** or **+** several times. Press and let go of the first
   **-** or **+** within about a second of pressing **SQUARE**, or the Quick Menu opens. If
   it opens, press **SQUARE** to exit it, then try again. See
   :ref:`step 3 <adjusting-brightness>`.

The screen dims by itself
   Press any key. The PiFinder sleeps after 30 seconds without a key press. See
   :ref:`user_guide:brightness and sleep`.

Nothing happens when you press and hold PWR
   Charge for a few minutes. The **CHG** label lights while the battery charges. Press and
   hold **PWR** for two seconds. If the **CHG** label does not light, or the PiFinder still
   does not turn on, press and hold **PWR** for more than 14 seconds, let go, then try
   again. See :ref:`troubleshooting:the pifinder won't turn on`.

The satellite icon keeps flashing, or Object Details shows "Searching for GPS"
   Stay outdoors and leave the PiFinder on. From the main menu, select Start, then select
   GPS Status. Stay on that screen until it shows "GPS Locked", then press **LEFT**. See
   :ref:`troubleshooting:the gps never locks`.

The X stays and the camera icon never shows
   Check that the lens cap is off, then focus again (step 7). Under a bright city sky,
   select Settings from the main menu, then select Camera Exp, then select 0.4s. Set it
   back to Auto after the first solve. If a new PiFinder never solves, select Settings,
   scroll down to Advanced, then select Lens. Select the size marked on the lens. See
   :ref:`troubleshooting:it won't plate solve ("can't find stars")`.

The Push-To arrows send you the wrong way
   Check the PiFinder Type (:ref:`step 4 <configuration-setup>`). See
   :ref:`troubleshooting:the chart or push-to directions look backwards`.

You are lost in the menus
   Press and hold **LEFT** to go back to the main menu. See
   :ref:`user_guide:the menu system`.
