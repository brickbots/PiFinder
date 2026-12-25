Software Setup
==============

This page tells you how to put PiFinder software 3 on a new SD card.  Software 3 runs on
NixOS, a Linux operating system.  Use this page for a new PiFinder, a new SD card, or a card
that you want to start again from the beginning.

.. note::
   A PiFinder with software 2.6.4 can move to software 3 without a new SD card.  See
   :doc:`nixos_migration`.

Prebuilt Release Image
----------------------

Each software release has an image file.  The image file holds the complete system for the SD
card.

#. Open the `releases page <https://github.com/brickbots/PiFinder/releases>`_.
#. Find a release with a version that starts with 3, for example v3.1.3.  A release with a
   version that starts with 2 has software 2 on Raspberry Pi OS.  This page does not describe
   software 2.
#. Download an image file.  The links are in the section **SD images** at the end of the
   release notes.  ``X.Y.Z`` is the version.  A test release has ``-beta`` after the version.

Each release has two image files:

* **Full image** (about 5 GB): the system and the catalog images.
* **Lite image** (about 1.2 GB): the system only.  The lite image is also under **Assets** on
  the releases page, as ``pifinder-vX.Y.Z.img.zst``.  To get the catalog images later, see
  :ref:`software:catalog image download`.

Each image file has a ``.sha256`` file next to it.  The ``.sha256`` file holds the checksum of
the image.  Use it to check that the download is complete.

Do not use the file ``pifinder-migration-vX.Y.Z.tar.zst``.  It is only for the move from
software 2.

Write the Image to the SD Card
------------------------------

Use an image writer program on your computer, for example Raspberry Pi Imager.

#. The image file is compressed with zstd.  If your image writer cannot read a ``.zst`` file,
   unpack the file first: ``zstd -d pifinder-vX.Y.Z.img.zst``.  This gives the file
   ``pifinder-vX.Y.Z.img``.
#. In the image writer, select the image file.  In Raspberry Pi Imager, click **Choose OS**,
   then **Use Custom**.
#. Select your SD card.
#. Write the image to the card.

.. important::
   Do not use the OS customisation settings of Raspberry Pi Imager.  If the imager asks to
   apply OS customisation settings, select **No**.  The PiFinder software does not read these
   settings.  The PiFinder has its own WiFi network, and you set up WiFi from its web
   interface.

First Boot
----------

#. Put the SD card in the PiFinder.  :doc:`sd_card` shows where the card goes.
#. Turn on the PiFinder.

The first boot takes longer than a normal boot.  The PiFinder makes its file system larger
to fill the SD card.

A new card has no saved WiFi networks.  When the PiFinder has no network, it starts its own
WiFi network.  This is Access Point mode.  The first start makes a random name and a random
password for this network.

Set Up WiFi
-----------

The PiFinder needs internet access for updates and for the catalog images.  Connect it to
your WiFi network from the web interface:

#. On the PiFinder, select **Start > Connect WiFi**.  The screen shows a QR code.
#. Point the camera of your phone or tablet at the code, and join the network.  For a computer,
   press **SQUARE** to see the name and the password.
#. In a web browser, open ``http://pifinder.local``.  If the page does not open, use
   ``http://10.10.10.1``.
#. Click **Setup**, then **Network**.  When the web interface asks for the password, press
   **RIGHT** on the PiFinder to go to **Web Login**, and scan its QR code.  Or press
   **SQUARE** there, and enter the password.
#. Add your WiFi network and set the WiFi mode to **Client**.

:ref:`connectivity:connecting to a new wifi network` gives each step with pictures.  You can
change the password on the Tools page of the web interface.

Match the Settings to Your PiFinder
-----------------------------------

A new SD card starts with these settings:

* **PiFinder Type** is ``Rev4 Right`` on a rev4 PiFinder.  It is ``Right`` on all other
  PiFinders.
* **Camera Type** is ``v3 - imx462``.

Check these settings after the first boot.  From the main menu, select Settings, scroll down
to Advanced, then:

* Select PiFinder Type and select the entry for your PiFinder and its position.  On a rev4
  PiFinder, select ``Rev4 Left``, ``Rev4 Right`` or ``Rev4 Straight``.  A wrong type reverses
  the Push-To directions.  See :ref:`user_guide:positions and pifinder type` for what each
  entry means.
* Select Camera Type and check it.  A rev4 PiFinder uses ``v3 - imx462``, because the rev4
  camera has the same sensor as a v3.  A v3 PiFinder has the ``v3 - imx462`` or the
  ``v3 - imx296`` sensor.  A v2.5 PiFinder with its original camera uses ``v2 - imx477``.
  When you change the camera type, the PiFinder restarts to use the new camera.

If you are not sure which sensor your v3 has, keep ``v3 - imx462``.  A blank camera view
means that you have the other sensor.  See :ref:`troubleshooting:the camera view is blank or
black`.

You do not need to change the GPS Baud Rate.  With the default, ``9600 (standard)``, the
PiFinder finds the speed of the GPS receiver by itself.

Catalog Image Download
----------------------

The catalog images show what an object looks like.  They are a data pack of 4.0 GB.  The full
image has them.  On a card with the lite image, the PiFinder downloads the pack when you ask
for it.

#. Put the PiFinder in Client mode on a network with internet access.
#. Select Data packs from the :ref:`user_guide:tools` menu.
#. Select Catalog images and press **RIGHT**.
#. Select Download and press **RIGHT**.

The screen shows how much of the pack is downloaded.  When the download is complete, the
screen shows Installed.

Updates
-------

You get new software versions on the PiFinder itself.  You do not need to write a new SD
card.  Select Software Upd from the :ref:`user_guide:tools` menu.  The PiFinder needs
internet access, so put it in Client mode first.

The Software Upd screen has these channels:

* **Stable**: tested releases.  Use this channel unless you want to help test.
* **Beta**: test releases of the next version.
* **Rollback**: the versions that were installed on this PiFinder before.
* **Unstable**: development builds.  This channel shows only when Dev Mode is on.

:ref:`user_guide:update software` tells you how to install a version.

Build the Image Yourself
------------------------

.. warning::
   You probably do not need to do this.  These instructions are for developers.  To use
   your PiFinder, download the prebuilt release image.

The repository builds the SD image with Nix.  Set up Nix as the :doc:`dev_guide` tells you,
then run this command in the repository:

.. code-block:: bash

    nix build .#images.pifinder

The image is in ``result/sd-image/``.  The image is for the Raspberry Pi (aarch64), so the
build must run on an aarch64 computer or use one as a builder.
