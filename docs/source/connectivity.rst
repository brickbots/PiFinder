===========================
Connecting to Your PiFinder
===========================

The PiFinder works on its own.  Connect a phone, tablet, or computer and you get more: a web
interface for remote control and configuration, planetarium apps that follow your telescope,
and direct access to your logged observations and images.  This page covers how the
PiFinder's WiFi works and each way to connect.

WiFi
==========================

Access Point and Client Mode
----------------------------------

The PiFinder has two WiFi modes.  In Client mode it connects to an existing network.  In
Access Point (AP) mode it creates its own wireless network for your phone, tablet, or
computer.  Use the :ref:`connectivity:web interface` or the :ref:`user_guide:status screen`
to switch modes and to see which mode is active.

The name and the password of the access point depend on how the PiFinder got its software:

* **A new SD card.**  The first start makes a random name, such as ``PiFinder-7KQ4M``, and a
  random password.  Each PiFinder has its own.
* **An update, or the move from software 2.x.**  The access point does not change.  Usually it
  is called ``PiFinderAP`` and has no password.  You can
  :ref:`set a password<connectivity:access point password>`.

To connect a phone or a tablet, select **Start > Connect** on the PiFinder.  The screen
shows a QR code.  Point the camera of your phone at the code, and join the network that the
phone shows.  Press **SQUARE** to see the name and the password as text.  In Client mode this
screen shows the network that the PiFinder uses.  The text also shows the address of the
PiFinder, such as ``pifinder.local``.

Then press **RIGHT** to go to **Web Login**.  Its QR code opens the web interface on
your phone and logs you in.  The code in this QR code is not your password, and it works for
a few minutes only.  Press **SQUARE** to see the address, the IP address and the
password as text.

To use Client mode, add the WiFi network you want the PiFinder to join.  Add it from the web
interface, as described in :ref:`connectivity:connecting to a new wifi network`.

Access Point Password
---------------------

You can set a password for an open access point, or change the password:

1) Open the :ref:`connectivity:web interface` and click 'Network Setup'.
2) Enter the password in the 'New AP Password' field.  Use 8 to 63 characters: letters without
   accents, digits, spaces and symbols.  If the field is empty, the password does not change.
3) Click the 'UPDATE' button.

The access point restarts with the new password.  Connect your phone, tablet, or computer
again.

The PiFinder does not put this password in the shared data folder or in a backup.

.. note::
   If the screen of the PiFinder does not work and you do not know the password, connect the
   Raspberry Pi to your router with an ethernet cable.  Then open ``http://pifinder.local`` and
   set a new password.

WiFi Country
------------

The WiFi Country on the 'Network Setup' page sets the WiFi channels that the PiFinder can use.
Select your country if the PiFinder does not find your WiFi network.

PiFinder address
-----------------

In most cases you can reach the PiFinder at ``pifinder.local``.  You can change the first part
of this name with 'Host Name' on the 'Network Setup' page.  If two PiFinders on one network
have the same name, the second one gets a number, such as ``pifinder-2.local``.

To see the address, select **Start > Connect** and press **SQUARE** if the screen shows a QR
code.  A name that is too long for the screen scrolls.

On older computers, or those without zeroconf networking, use the IP address.  **Web Login**
and the :ref:`Status<user_guide:status screen>` screen show it.  You can connect via:


* A web browser, for the :ref:`connectivity:web interface` (remote control, WiFi setup, and configuration changes)
* SSH, for shell access (advanced users)
* SMB (Samba), to access saved images, logs, and observing lists
* LX200 protocol, to update a planetarium app such as :doc:`SkySafari or Stellarium <skysafari>` with the telescope's position

Web Interface
==============

The PiFinder's web interface lets you:

* See the PiFinder's current status
* Control the PiFinder remotely with a virtual screen and keypad
* Change network settings and connect to new WiFi networks
* Add and edit your telescopes and eyepieces (see :doc:`equipment`)
* Back up and restore your observing logs, settings, and other data
* Browse, download, upload, and delete the files in the PiFinder's data folder (the Data page)
* View and download your logged observations
* Select or upload a logging configuration to capture detailed logs for a bug report

To reach the web interface for the first time, make sure the PiFinder is in Access Point
mode (see :ref:`user_guide:settings menu`).  New PiFinders start in this mode to make first
setup easy.  Connect your phone, tablet, or computer to the WiFi network of the PiFinder.
**Start > Connect** shows its QR code, name and password.  Then open your browser and visit:
``http://pifinder.local``


.. note::
   If you're connected to the PiFinder's own network and can't load the web interface at
   http://pifinder.local, try http://10.10.10.1 instead.  Some systems don't support the
   network features needed to resolve local computer names.

.. list-table::
   :width: 100%

   * - .. image:: images/user_guide/pf_web_home_fullnav.jpg

     - .. image:: images/user_guide/pf_web_home_hamburger.jpg

The home screen shows general PiFinder status and a live view of the PiFinder's screen.  On
a large screen you see a navigation bar along the top.  On a smaller screen the same options
sit under a 'hamburger' menu in the upper-left.

The home screen needs no password, but most other functions do.  The web interface password
is the same as the ``pifinder`` user's password.  If you change one, you change the other.
A new SD card gets a random password at its first start.  Select **Start > Connect** and press
**RIGHT** for **Web Login**: a QR code that logs your phone in.  Press **SQUARE** to see the address and the password.  You can
change the password from the Tools page of the web interface.  After that, the PiFinder does
not show it, but the QR code still logs you in.

A PiFinder that you updated, or moved from Pi OS, keeps its password.  The default there was
``solveit``.  Change it if you use the PiFinder on a WiFi network with other people.

After five incorrect passwords, the web interface makes you wait before you can try again.

The web interface is available in English, German, French, Spanish, and Chinese.  It follows your
browser's preferred language.  Set the language on your phone or computer, and the web
interface matches it.

Connecting to a new WiFi network
---------------------------------

By default the PiFinder creates its own WiFi network.  Connect to it to configure additional
networks.  To connect the PiFinder to an existing WiFi network with
Internet access, follow these steps:

1) Make sure the PiFinder is in Access Point mode
2) Connect your phone, tablet, or computer to the PiFinder's WiFi network.  **Start > Connect** shows its QR code, name and password.
3) Open http://pifinder.local in your web browser
4) Click 'Setup' in the top bar, then 'Network'.  On a smaller screen, click the three stacked horizontal lines in the upper-left corner and select 'Network' under 'Setup'.
    .. image:: images/user_guide/pf_web_net0.png
5) When prompted, enter the password for your PiFinder.  Select **Start > Connect**, press **RIGHT**, and then press **SQUARE** to see it.
6) Scroll down to the 'Wifi Networks' section and click the + button to add a network.  If no network is saved yet, the form is already open.
    .. image:: images/user_guide/pf_web_net1.jpg
7) The form lists the networks that the PiFinder saw in its last scan.  Select your network, and its name goes into the Name field.  Or type the name (SSID).  Then enter the password.  If your network has no password, leave the Password field blank.  The list shows only the networks that the PiFinder can join: open networks and networks with a WPA password.  To correct a password, add the network again.  The new password replaces the old one.
8) Click the 'SAVE' button to save the new network
9)  The network you added now appears in the 'Wifi Networks' section
10) Scroll up and change the Wifi mode from 'Access Point' to 'Client'
11) Click the 'UPDATE' button.  The PiFinder changes to Client mode at once.  It does not restart.

The PiFinder cannot scan while its own network is on.  It scans at each start, before its own
network starts.  To see the networks of a new place, restart the PiFinder.

In Client mode the PiFinder's own network stops.  Connect your phone, tablet, or computer to your
own network, then open http://pifinder.local again.

To add more WiFi networks, open the Network Setup page of the
:ref:`connectivity:web interface`, click the + button near the WiFi networks list, and
repeat the steps above.

Logging configuration
---------------------

The Logs page of the web interface shows the log of the PiFinder while it runs.  The filter
can show only the warnings and errors.

To record more detail for a bug report, set the **Debug logging** switch on the Logs page or
on the Tools page.  On the PiFinder, select **Tools > Diagnostics > Debug Log**.  Debug
logging starts at once, with no restart.  It stops when you switch off or reboot the
PiFinder.

Under **Advanced: log presets**, you can select a preset for one part of the PiFinder (for
example GPS or webserver), or upload your own.  A preset also applies at once, and it stays
after a reboot.  Select **Default** when you are done.

The logs do not contain your position.  They show the state and the accuracy of the GPS, but
not the latitude, the longitude or the altitude.  The PiFinder writes the position to a separate
file, **location.log**.  **Download All Logs** does not include that file.  Logs from software
before this version can still contain your position.

SkySafari and Planetarium Apps
==============================

The PiFinder can send real-time pointing information to SkySafari, Stellarium and other
planetarium apps over the LX200 protocol.  It also accepts the objects those apps send back.
The :doc:`skysafari` page has the connection settings and takes you through the setup step by
step.

Shared Data Access
===================

The PiFinder creates several data files you may want.  There are two ways to reach them:
the Data page of the web interface, and the SMB share.

**Data page.** Open the :ref:`connectivity:web interface` and click ``Data`` in the top
bar.  The page shows the contents of the data folder.  Shortcut chips at the top jump to
the folders people use most: observing lists, captures, SQM sweeps, SQM calibration runs,
screenshots, solver debug dumps, and logs.  Click a folder to open it.  Use the breadcrumb
trail to go back up.  From here you can:

* download a file, or download a whole folder as a zip file
* upload files into the current folder (use the Upload button, or drop files on the list)
* create a new folder
* delete files and folders, one at a time or several at once (tick the boxes, then
  ``Delete selected``)

This needs no extra setup on your computer.  If you prefer to mount the folder as a
network drive, use the SMB share below.

**SMB share.** The PiFinder shares the same folder over SMB (samba) as ``shared``.  Log in
with this name and password on every system:

* Name: ``pifinder``
* Password: the password of the web interface.  Select **Start > Connect**, press **RIGHT**,
  and then press **SQUARE** to see it.

To connect:

* **Windows:** open ``\\pifinder.local\shared`` in File Explorer.
* **macOS:** in Finder, select Go, then Connect to Server, and enter
  ``smb://pifinder.local/shared``.
* **iPhone and iPad:** in the Files app, select Browse, then the **...** menu, then Connect to
  Server.  Enter ``smb://pifinder.local``, and select Registered User.
* **Android:** use a file manager with SMB support.  Enter the server ``pifinder.local`` and
  the share ``shared``.
* **Linux:** open ``smb://pifinder.local/shared`` in your file manager.

.. note::
   If the share refuses your password, log in to the :ref:`connectivity:web interface` with
   the password once, then try the share again.  This is necessary after you change the
   password over SSH.  It is also necessary once after an update from software 3.1, if you
   set your own password before the update.

Software before 3.2 has no password on the share.  Connect as ``guest`` there.  In software
3.0 and 3.1 the share is called ``PiFinder_data``.  That name also works in newer versions.

In either case, you see:


* ``captures/``\ : The images the PiFinder saves when you log an object.  Each name contains the observation ID from the database.
* ``obslists/``\ : Observing lists.  Copy list files here (subfolders welcome) to load
  them at the telescope.  See :ref:`user_guide:observing lists`.
* ``screenshots/``\ : Screenshots you take while using the PiFinder.  Hold **SQUARE** and
  press **0** to take one.
* ``solver_debug_dumps/``\ : Solver performance information, as a collection of images and json files, if you turn it on.
* ``observations.db``\ : The SQLite database holding all logged observations.
