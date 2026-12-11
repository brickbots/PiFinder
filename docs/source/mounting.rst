Mounting
========

The PiFinder slides into a finder shoe, the same way an optical finder does. A finder shoe
is the small bracket that holds a finder on the telescope. It has a dovetail slot, and screws
that clamp the foot of the PiFinder in the slot. Most telescopes have a finder shoe. This
page also covers a telescope without a finder shoe, other kinds of base, and where to put
the PiFinder.

.. figure:: images/mounting/finder_shoe_empty.jpg
   :width: 70%
   :alt: An empty black finder shoe on the upper cage of a Dobsonian. The dovetail slot is
         open at the top, and two knurled screws stick out of its side.

   An empty finder shoe on a Dobsonian. Look at the dovetail slot, and the two knurled
   screws on its side that clamp the foot.

For the short version, see :ref:`step 5 of the Quick Start <mounting>`.

What the PiFinder needs
-----------------------

* **A standard finder shoe.** The foot of the PiFinder is a 32 mm dovetail in the Synta and
  Vixen style. It fits the standard finder shoe on most telescopes. The base of the foot
  measures about 31 mm across, so you can measure a finder shoe against it.
* **A place that moves with the telescope.** Mount the PiFinder on the optical tube
  assembly (the OTA), the part that moves when you point the telescope. Do not put it on the
  mount, or on the rocker box of a Dobsonian (the box that the tube swings in).
* **A rigid fit.** The camera must stay fixed against the telescope. The alignment corrects
  a fixed offset between the camera and the telescope. It cannot correct an offset that
  changes. A little give at the rotation joint of the body is normal. The PiFinder must not
  sag under its own weight.
* **A clear view of the sky.** The camera must see past the front of the telescope. See
  :ref:`mounting:how much the telescope can block`.
* **Point it roughly where the telescope points.** The camera sees about 10° of sky. The view
  in your eyepiece is much smaller and sits somewhere inside it. Point the camera close
  enough that the eyepiece view is inside the camera view. The
  :ref:`alignment <user_guide:alignment>` takes up the rest.

Any mounting angle works in software 2.6.0 and above, including upside down. The PiFinder
works out its own orientation, so it does not need to be level. Set the angle that makes the
screen easy to read.

Your telescope has a finder shoe
--------------------------------

1. Turn the body to the position that suits your telescope, and set the PiFinder Type to
   match. See :ref:`user_guide:positions and pifinder type`.
2. Slide the foot of the PiFinder into the finder shoe.
3. Tighten the screws on the shoe.
4. Set the tilt of the foot, as described below.
5. Align the PiFinder with the telescope, on a star after dark or on a distant object in
   daylight. See :ref:`user_guide:alignment`.

Align again each time you put the PiFinder back on the telescope, the same as any finder.

Set the tilt
~~~~~~~~~~~~

.. figure:: images/quick_start/rev4_foot_bolt.jpeg
   :width: 70%
   :alt: The foot of a rev4 PiFinder clamped in a black finder shoe. Two knurled screws
         stick out of the side of the shoe. Above the shoe, a bolt with a Phillips head sits
         in the round hinge of the foot.

   The foot of the PiFinder in a finder shoe. Look at the bolt head in the round hinge
   above the shoe.

The foot tilts, so you can set a comfortable angle for the screen even when the finder shoe
is not on top of the tube. The foot of a rev4 tilts up to 45° each way from upright. If your
finder shoe points out sideways, see :ref:`mounting:a side-mounted finder shoe`.

One M5 bolt with a Phillips head runs through the round hinge of the foot. The head of the
bolt is on the side opposite the camera.

1. Loosen the bolt a turn or two.
2. Tilt the PiFinder to the angle you want.
3. Tighten the bolt only enough to hold that angle.

.. PHOTO NEEDED: a close-up of the tilt bolt on a rev4 foot, from the side opposite the
   camera, with a screwdriver on the bolt.

.. note::
   On v3 and v2.5 PiFinders the body does not rotate. Some have an earlier foot that tilts
   on two M2.5 screws instead of one M5 bolt.
   |v3_docs|

Your telescope has no finder shoe
---------------------------------

Check your telescope first. If it came with a finder, look at how the finder attaches. If
the finder slides into a standard shoe in the Synta or Vixen style, the PiFinder fits the
same shoe. Meade and Explore Scientific shoes are narrower. See
:ref:`mounting:meade and explore scientific finder shoes`.

If there is no shoe, add one. Ask for a finder shoe in the Synta or Vixen style. Shops also
call it a finder base or a dovetail base. See :ref:`mounting:suggested parts`.

A finder shoe usually fixes with two screws or bolts through holes in the tube or ring. Many
telescopes already have the holes. When the shoe is on the telescope, follow the steps in
:ref:`mounting:your telescope has a finder shoe`.

If a shoe cannot go on the tube, one of the other bases below can help.

Other bases
-----------

Meade and Explore Scientific finder shoes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Meade and Explore Scientific finder shoes have a narrower profile. The foot of the PiFinder
does not fit them. An adapter clamps into that shoe and gives you a standard shoe in the
Synta style. You do not need to drill. See :ref:`mounting:suggested parts`.

A Telrad base
~~~~~~~~~~~~~

A printed Telrad-to-Synta adapter drops into a Telrad base. The print includes the finder
shoe, so you do not need to buy one. A Telrad base held on with its foam tape is rigid enough
for the PiFinder with this adapter. See :ref:`mounting:suggested parts`.

Round tubes and truss poles
~~~~~~~~~~~~~~~~~~~~~~~~~~~

Printable tube clamps carry a standard finder shoe on a round tube. They fit tubes with an
outside diameter of 22, 25, 30, 32 or 38 mm. Each size has a top file and a bottom file.
Measure your tube before you print.

The clamps suit tubes that run parallel to the light path. On a truss Dobsonian, put the
clamp on a handle or on a counterweight tube. If the upper end has two rings, a tube between
the rings also works.

Each clamp needs four 1/4-20 bolts, four 1/4-20 threaded inserts and two M4 threaded
inserts. It also needs a finder shoe. The files are in the
`case/accessories folder <https://github.com/brickbots/PiFinder/tree/release/case/accessories>`_
of the PiFinder repository. Their names start with ``tube_shoe_mount_``.

.. figure:: images/mounting/tube_clamp_truss_pole.jpg
   :width: 80%
   :alt: A two-part printed clamp around a carbon tube. A finder shoe sits on the clamp,
         and the foot of a PiFinder sits in the shoe.

   A printed clamp on a carbon tube. Look at the finder shoe screwed to the clamp. The
   PiFinder in this photo is an older model.

A side-mounted finder shoe
~~~~~~~~~~~~~~~~~~~~~~~~~~

On some telescopes the finder shoe points out sideways. A printed 90° dovetail fits in that
shoe and carries a second shoe at 90° to the first. It needs two M4 threaded inserts and a
finder shoe. The file is
`90_degree_dovetail.stl <https://github.com/brickbots/PiFinder/blob/release/case/accessories/90_degree_dovetail.stl>`_,
in the same folder.

A 1/4-inch camera bolt
~~~~~~~~~~~~~~~~~~~~~~

A finder base with a 1/4-inch threaded hole fits on a 1/4-inch camera bolt. The PiFinder
then slides into that base. One use is a binocular telescope with a Picatinny rail. An
adapter plate on the rail carries the 1/4-inch bolt. See :ref:`mounting:suggested parts`.

Where to put it
---------------

On most telescopes, put the PiFinder near the eyepiece, the same as a finder. Then you can
read the screen and use the keypad while you observe.

* **A Dobsonian.** Most owners turn the screen toward the focuser side.
* **A telescope you focus from the rear**, such as a refractor or a Schmidt-Cassegrain. Use
  the Straight position. It leans the screen back at 45°, so it faces up toward you as you
  stand behind the telescope.

See :ref:`user_guide:positions and pifinder type` for each position.

On a large Dobsonian, the eyepiece can be high above the ground. You have two choices:

* Mount the PiFinder low, on the mirror box (the lower box that holds the main mirror). The
  mirror box moves with the telescope. Check that the camera still sees the sky. See
  :ref:`mounting:how much the telescope can block`.
* Mount the PiFinder near the eyepiece, and use a phone as a remote screen and keypad. The
  :ref:`connectivity:web interface` shows the screen and keypad of the PiFinder on your
  phone.

How much the telescope can block
--------------------------------

The camera sees a narrow cone of sky, about 10° across. At 2.4 m (8 feet) from the camera,
the cone is a circle about 45 cm (18 inches) across.

On a rev4, the center of the lens is about 4.5 cm above the bottom of the foot. Add the
height of your finder shoe to get the height of the lens above the telescope.

When the camera points along the tube, the lower edge of its view slopes down toward the
tube. For each 1 cm that the camera sits above a solid tube, the lower edge meets the tube
about 11 cm further along. With a rev4 on its own foot, in a low finder shoe, the tube does
not enter the view until about 55 cm (22 inches) in front of the camera.

A partly blocked view still works. The PiFinder matches stars anywhere in the frame.

To see what the camera sees, select Align (Day) in the Start menu in daylight. The screen
shows a live view from the camera. Look for the telescope at the edge of the view. See
:ref:`user_guide:daytime alignment`.

If the telescope blocks a lot of the view, raise the PiFinder or move it toward the front of
the telescope.

What not to use
---------------

* **Do not use double-sided tape.** The contact area is small, and the PiFinder works as a
  long lever on it.
* **Do not use Velcro.** It is not rigid.

Both let the camera move against the telescope. A Telrad base on its own foam tape is the
exception. See :ref:`mounting:a telrad base`.

Suggested parts
---------------

.. important::
   These parts are suggestions. They may not fit every telescope. Check that a part fits
   your telescope before you buy it or print it.

.. list-table::
   :header-rows: 1

   * - What you have, and the part to get
   * - **No finder shoe**

       | `Agena cross-slot base <https://agenaastro.com/agena-cross-slot-dovetail-mounting-base-finder-xfurb.html>`_
       | `William Optics mini base <https://agenaastro.com/william-optics-mini-vixen-style-dovetail-mounting-base-shoe-for-finders-bafm-st001ii.html>`_
       | `Agena Takahashi flat base <https://agenaastro.com/agena-dovetail-mounting-finder-base-takahashi-flat-base-black.html>`_
       | `Synta-style bracket <https://makerworld.com/en/models/1497227-synta-style-finderscope-bracket-with-screws>`_ (printed)
   * - **A Meade or Explore Scientific shoe**

       | `ScopeStuff S2ES adapter <https://www.scopestuff.com/ss_s2es.htm>`_
   * - **A Telrad base**

       | `Telrad-to-Synta adapter <https://www.printables.com/model/729461-telrad-synta-adaptor>`_ (printed)
   * - **A round tube**

       | `Tube clamps <https://github.com/brickbots/PiFinder/tree/release/case/accessories>`_ (printed)
   * - **A side-mounted finder shoe**

       | `90° dovetail <https://github.com/brickbots/PiFinder/blob/release/case/accessories/90_degree_dovetail.stl>`_ (printed)
   * - **A 1/4-inch camera bolt**

       | `Finder base with a 1/4-inch hole <https://www.amazon.com/dp/B09VYCJG84>`_

The first three shoes in the table come from Agena. They differ only in the base and its
mounting hole pattern. Get the one whose base suits your telescope.

Print the parts marked (printed) in PETG, not PLA. PLA degrades in sunlight.

Examples
--------

.. PHOTO NEEDED: a rev4 on a refractor or a Schmidt-Cassegrain in the Straight position,
   and a rev4 on a telescope in the Left position.

.. figure:: images/mounting/dob_straight_cross_slot_shoe.jpg
   :width: 80%
   :alt: A rev4 PiFinder on a 12-inch Dobsonian, in a finder shoe beside the focuser. The
         screen and keypad face the camera that took the photo.

   A rev4 in the Straight position on a 12-inch Dobsonian, in a cross-slot finder shoe
   beside the focuser. The camera points along the tube, and the screen faces back, away
   from the aperture.

.. figure:: images/quick_start/rev4_mounting.jpeg
   :width: 80%
   :alt: A rev4 PiFinder seen from behind, with its lens toward the viewer, in a finder
         shoe on the upper end of a truss Dobsonian.

   A rev4 on a truss Dobsonian, seen from the camera side. Look at the finder shoe under
   the foot. A metal bracket on the lower ring of the upper tube assembly carries it.

.. figure:: images/quick_start/rev4_on_scope.jpeg
   :width: 80%
   :alt: A rev4 PiFinder in the Right position on the upper end of a truss Dobsonian, at
         the upper left. The focuser and an eyepiece are at the lower right. The screen shows
         the main menu.

   A rev4 in the Right position on the upper end of a truss Dobsonian. Look at the screen at
   the upper left, and the focuser and an eyepiece at the lower right.
