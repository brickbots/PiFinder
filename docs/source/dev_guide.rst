.. _dev_guide:

Contributors Guide
===================

If you'd like to help with developing PiFinder, this is the place 
to start. You don't need to be a developer to help out, as there 
are many ways to contribute to the project. Whether it's improving 
documentation, testing new features, or suggesting ideas, your 
contribution is valuable.

Here are some ways you can get involved:

- **Report Bugs**: If you encounter any issues, report them with detailed steps to reproduce the problem. This helps developers identify and fix bugs quickly.
- **Suggest Enhancements**: Share your ideas for new features or improvements. Your suggestions can help shape the future of PiFinder.
- **Improve Documentation**: Help make the documentation clearer and more comprehensive. If you find something confusing or incomplete, feel free to update it or suggest changes.
- **Translate the user interface**: Since v2.3.0 PiFinder is available in multiple languages. If you want to help with translations, please check the `internationalization`_ section below.
- **Beta Testing**: Try out new features and provide feedback. Testing helps ensure the software is stable and works as expected.
- **Contribute Code**: If you're a developer, you can contribute code by fixing bugs, adding features, or improving existing functionality.

No matter how you choose to contribute, your efforts are greatly appreciated. Join the PiFinder community and help make it even better!

The easiest way to get started is to join the `PiFinder Discord server <https://discord.gg/Nk5fHcAtWD>`_ and ask questions. The community is friendly and always willing to help newcomers. Reporting bugs and suggesting enhancements is also a great way to get involved.

If you have some experience with Unix/Linux and are willing to spend a little more time, you can improve the documentation or be a beta tester. See `beta testing`_ section below for more information.

If you are a developer, like to tinker with the code, troubleshoot your
PiFinder in depth or contribute to the project: this guide helps you to
do all these cool things. 

Submitting issues, bugs and ideas
---------------------------------

Generally the rule applies: if you ask a question or contribute, either 
here in GitHub, via Mail or in the discord channel, the more descriptive
and precise you are, the better. Please always describe exactly what 
you **found**, what you **expected** and how the way is to **reproduce** 
the issue for others. Therefore you can additionally submit error logs, 
show us pictures of the problem or make screenshots. This helps a 
lot to speed up things.

Depending on the complexity of the problem, it is probably wise, 
to discuss the issue on the 
`PiFinder Discord server <https://discord.gg/Nk5fHcAtWD>`_ in advance.  

- If you have a **question**, that is likely to be answered in short, 
  the quickest way is to ask in the 
  `PiFinder Discord server <https://discord.gg/Nk5fHcAtWD>`_ in the 
  section "support-software". There are a lot of users and developers online 
  who can help.

- If you are serious about an **error** or you have seen a **bug**, then 
  please feel free to open a **descriptive issue** here on `GitHub <https://github.com/brickbots/PiFinder/issues/new>`_.  

- Also, if you like to **submit your ideas** or have a wish for the 
  PiFinder, you can use the **issue** page. This helps the developers 
  to sort things out and prioritize. 

Beta Testing
------------

PiFinder updates over the air, right from the device. Open the
:ref:`user_guide:tools` menu and choose Software Upd; the PiFinder downloads a
prebuilt image and switches to it. The update screen is arranged as three
**channels** that you move between on the device:

- **stable** — where Software Upd opens. The production channel of official
  releases, listing the versions you can switch to. The safe choice for ordinary
  observing.
- **beta** — press **RIGHT** from the stable channel to reach it. Pre-release
  builds cut from the development branch, curated with release notes before they
  go stable. This is the channel for most beta testers.
- **unstable** — the bleeding edge: the live tip of development plus individual
  open pull requests, each installable before it's merged. This channel shows
  only when Dev Mode is on. To turn it on, select Tools from the main menu, scroll
  down to Experimental, select Dev Tools, then set Dev Mode to On.

Each version you pick resolves to a build the project's binary cache has already
compiled, so the device only downloads and activates it — it never compiles
anything itself, and the switch takes a couple of minutes. If a build misbehaves
you can switch back to an earlier stable or beta version the same way, since
those are kept in the cache.

The PiFinder needs internet access to reach the cache, so put it in Client Mode
on a WiFi network with a connection. See :ref:`user_guide:update software` for a
full walkthrough of the update screen.

When you hit a problem on a beta or unstable build, report it as described in
`Submitting issues, bugs and ideas`_ above, and say which channel and version
you were running.

Fork me - getting or contributing to the sources with pull request
------------------------------------------------------------------

If you like to alter or contribute new functionalities, fix errors in the code, 
or even just help with the documentation, best is to **fork** the code 
into your own GitHub account. Also, you can communicate your effort in the 
above mentioned `PiFinder Discord server <https://discord.gg/Nk5fHcAtWD>`_ .

Within your fork, you can do all the fancy changes, you like to see in the 
PiFinder, test them locally. Then you can do a **pull request** to the original 
code of the PiFinder project. If you are a programmer you should already know 
the procedure. If not, here is how you do this: 

* `GitHub Docs - About pull requests <https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/proposing-changes-to-your-work-with-pull-requests/about-pull-requests>`_
* `GitHub Docs - Creating a pull request <https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/proposing-changes-to-your-work-with-pull-requests/creating-a-pull-request>`_
* `Youtube - How To Pull Request in 3 Minutes <https://www.youtube.com/watch?v=jRLGobWwA3Y>`_

Documentation
-------------

The `PiFinder documentation <https://pifinder.readthedocs.io/en/release/index.html>`_
is written in `reStructuredText <https://www.sphinx-doc.org/en/master/usage/restructuredtext/basics.html#external-links>`_ . 
The files are located in PiFinders GitHub repository under ``docs/source`` and have 
the ending ``.rst``. The documentation is then published to `readthedocs.io <https://readthedocs.io>`_, when the change is committed 
to the official GitHub repository (using readthedocs's infrastructure). 

Read the Docs rebuilds and publishes the site automatically whenever a change
lands on the official GitHub repository, so you don't have to do anything to
publish. To preview your changes first, build the site locally with the pinned
requirements. The dev shell provides ``uv``, which can run Sphinx in a throwaway
environment without installing anything globally — run this from the ``docs``
directory:

.. code-block::

    UV_PYTHON_DOWNLOADS=automatic \
    uv run --no-project --with-requirements source/requirements.txt --python 3.11 \
        sphinx-build -b html source build/html

The dev shell stops ``uv`` from downloading a Python. ``UV_PYTHON_DOWNLOADS``
lets it download Python 3.11 for this one command.

Then serve the result and open it in your browser:

.. code-block::

    cd build/html; python -m http.server


Reference documentation and AI assistant skills
-----------------------------------------------

Alongside this manual, the repository carries a second layer of documentation
aimed at people working *in* the code rather than reading about the product. It
captures the project's vocabulary and the reasoning behind choices that aren't
obvious from the code alone, and it doubles as guidance for AI coding assistants
working in the repo. Reading the relevant pieces before you change an area saves
you from guessing, and from accidentally renaming a concept the rest of the
codebase depends on.

The domain model
................

PiFinder is split into a handful of *contexts* — distinct slices of the running
system, each with its own vocabulary. This documentation lives under ``docs/`` in
the repository (it is not part of this Sphinx site) and is organised like this:

- ``CONTEXT-MAP.md`` (repository root) — the index of contexts (Catalog,
  Positioning, SQM, Equipment, UI) and how they relate to one another. Start
  here for any cross-context question.
- ``docs/ax/<area>/CONTEXT.md`` — the canonical glossary for each context. These
  define what each domain term means, which words to avoid, and how related
  ideas fit together. When one of these defines a term, prefer it over synonyms
  in your code, comments, commit messages and pull requests.
- ``docs/ax/<area>.md`` — an architecture deep-dive for each context: data flow,
  lifecycle and the gotchas that catch newcomers out. These sit alongside the
  system-wide :doc:`dev_arch` page.
- ``docs/adr/NNNN-*.md`` — short Architecture Decision Records that capture the
  *why* behind a non-obvious or hard-to-reverse choice, so you can tell a
  deliberate decision from an accident.

Keeping everyone on the same words is the point: when the code, the conversation
and the commit history all use the same terms, changes are far easier to discuss
and review. If you find language in the code that conflicts with a ``CONTEXT.md``,
that's worth flagging.

AI assistant skills
...................

If you work with an AI coding assistant such as
`Claude Code <https://www.claude.com/product/claude-code>`_, the repository
bundles a set of *skills* in ``.claude/skills/``. Each one packages a common
PiFinder workflow — the right files, conventions and steps — so the assistant
follows the house way of doing things instead of guessing. They are entirely
optional; you don't need them to contribute, but they save time. Invoke one by
its name (for example ``/docs``):

- **docs** — author and edit this user-facing manual in the house style,
  including building it to check for broken cross-references. See the
  `Documentation`_ section above.
- **grill-with-docs** — stress-test a plan against the domain model described
  above, sharpen the terminology, and update the ``CONTEXT.md`` glossaries and
  ADRs as decisions settle.
- **i18n** — run the translation workflow: mark strings, run the Babel
  extract/update/compile pipeline, and fill in missing translations. See
  `Internationalization`_ below.
- **pifinder-remote** — run PiFinder headlessly and drive it like a user over
  its HTTP API: press keys to navigate the menus, capture the 128×128 screen as
  a PNG, and read live state such as the current solve, location and IMU. Handy
  for reproducing a UI bug or grabbing a screenshot without real hardware.

Internationalization
-----------------------

PiFinder uses ``gettext`` and ``pybabel`` for internationalization.
You can find the information in folder ``python/locale`` in the repository. 
This means that strings that need translation must be 
enclosed in a call to ``_()`` such as ``_("string that needs translation")``. 

As we would like to allow users to switch the language of the user interface from the menu, and with-out restarting PiFinder,
care must be taken, that translations are performed dynamically, i.e. not at load time of python files. 
If you have a variable at package level that needs to be translated, you still need to mark the strings with ``_()``, but make sure 
it is not translated by overriding the ``_()``-function with a local one, that returns the string and then ``del`` that from the context, when you're done.
You can find an example of this in ``menu_structure.py`` at the top and bottom of the file. 

Please also check your unit tests, that these take care of installing ``_()`` into the local context, this can be achieved like this: 

.. code-block::

    import PiFinder.i18n  # noqa: F401

The ``# noqa: F401`` is needed to avoid the linter to remove the line, as the import is not used in the code.

Translating the user interface
.................................................

The translation files are located in the subdirectories in the ``python/locale`` folder. The files that need to be edited are the 
``messages.po`` files, in the respective subfolder with the language code, which is the respective ISO 639-1 code. The
PiFinder software reads compiled ``.mo`` files, which it makes from the ``.po`` files. The ``.mo`` files are not in the repository.

When you edit the files, check for each entry that has a ``msgstr ""`` line, which means the string is not translated yet.
You also need to check the translations of strings marked as "fuzzy". You need to remove the "fuzzy" line, once you have checked the translation.

A label of the Quick Menu has a width limit, because it sits on one quarter of
a ring.  The limit is 8 characters.  A Chinese character counts as two.  Each
of these labels has a ``TRANSLATORS`` comment in the code, and the ``.po`` files
show it as a ``#.`` line above the string.  The test
``tests/test_marking_menu_labels.py`` fails for a label that is wider, and for
a label without the comment.

The Babel toolchain extracts the strings and updates the ``.po`` files. Run it each time
you add or change a string in the code. Run it from ``python/`` inside the
dev shell (see `Step 3: Enter the dev shell`_):

.. code-block::

    cd python
    pybabel extract -F babel.cfg -c TRANSLATORS --add-location=file -o locale/messages.pot ./PiFinder ./views
    pybabel update --ignore-pot-creation-date -i locale/messages.pot -d locale

The options keep line numbers and dates out of the ``.po`` files. Without them, each
change of the code also changes the ``.po`` files, and branches conflict more often.

You do not compile the translations yourself. This happens automatically:

* **On your computer:** the PiFinder software and the tests compile each ``.po`` file that
  changed when they start. Restart the software to see a new translation.
* **In the NixOS build:** the build compiles all languages. A fault in a ``.po`` file stops
  the build.

Please post the changed po files in the Discord channel "translation" and we will include it in the next release.

Merge conflicts in the translations
...................................

Two branches that add strings put their translations at the same place in
each ``.po`` file, so a merge of the two nearly always conflicts there. After
such a merge, run from
``python/``:

.. code-block::

    python scripts/merge_translations.py

For each ``messages.po`` with conflict markers, it keeps the messages of both
sides. When both sides translate the same string differently, it keeps the
first one and lists the string. Check the result with ``git diff`` and mark the files as
resolved.

A merge can also give a string twice with no conflict, when the two branches
added it at different places. The script removes each later copy in every
``messages.po``, also when it found no conflict. Run it after each merge that
changes ``python/locale``. The unit tests fail on a catalog that has a string
twice.

Setup the development environment
---------------------------------

You develop PiFinder on a desktop or laptop computer. The `Nix package manager
<https://nixos.org/download/>`_ installs the exact tools and Python libraries
that the project builds and tests with. You do not install Python or its
libraries by hand.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Your computer
     - Support
   * - Linux, x86_64 or ARM64
     - Full support. This is the main development platform.
   * - Windows 10 or 11
     - Supported through WSL2. You run Nix and PiFinder inside a Linux
       distribution in WSL2, and follow the Linux steps there.
   * - macOS on Apple silicon (M1 or later)
     - Supported, with a smaller dev shell. It does not contain the Linux-only
       libraries for the camera, GPS and network (libcamera, gpsd,
       NetworkManager).
   * - macOS on Intel
     - Not supported. The flake has no dev shell for this system.

Most UI and catalog work needs only your computer. PiFinder emulates the screen
in a window and fakes the camera, IMU and GPS. The flags that do this are in
`Running/Debugging from the command line`_. To test the real camera, IMU and
GPS, you need a PiFinder.

The PiFinder runs an immutable NixOS image, so its software is read-only in the
Nix store. To ship a finished change, you build an image and install it over the
air through the update channels (see `Beta Testing`_). For quick tests against
the real hardware, you can run an editable copy of your code on the PiFinder
without an image build. See `Developing on the PiFinder itself`_.

Step 1: Install Nix
...................

Install Nix with the instructions on the `Nix download page
<https://nixos.org/download/>`_ for your system:

- **Linux**: use the multi-user installation.
- **Windows**: first install WSL2. Open PowerShell as administrator and run
  ``wsl --install``. This installs Ubuntu. Open the Ubuntu terminal and use the
  WSL2 instructions on the Nix download page.
- **macOS**: use the macOS installation.
- **NixOS**: Nix is already installed.

Then configure Nix once. The configuration does two things:

- It turns on *flakes*. The PiFinder dev shell is a flake, and flakes are an
  optional Nix feature.
- It adds the PiFinder binary cache, so Nix downloads prebuilt PiFinder
  packages when they are cached instead of compiling everything from source.

Add the settings to the system-wide Nix configuration file:

.. code-block:: bash

    sudo mkdir -p /etc/nix
    sudo tee -a /etc/nix/nix.conf <<'EOF'
    experimental-features = nix-command flakes
    extra-substituters = https://cache.pifinder.io/pifinder
    extra-trusted-public-keys = pifinder:8UU/O3oLkaJHHUyqEcPGl+9F1m4MqDca39Ewl49jBmE=
    EOF

Then restart the Nix daemon, so that it reads the new settings:

- **Linux and WSL2**: ``sudo systemctl restart nix-daemon``. If you installed
  Nix without a daemon, skip this step.
- **macOS**: ``sudo launchctl kickstart -k system/org.nixos.nix-daemon``.

On NixOS, add the settings to your system configuration instead, then rebuild:

.. code-block:: nix

    nix.settings = {
      experimental-features = [ "nix-command" "flakes" ];
      extra-substituters = [ "https://cache.pifinder.io/pifinder" ];
      extra-trusted-public-keys = [ "pifinder:8UU/O3oLkaJHHUyqEcPGl+9F1m4MqDca39Ewl49jBmE=" ];
    };

Step 2: Get the code
....................

Fork the repository on GitHub, then clone your fork:

.. code-block:: bash

    git clone https://github.com/<your-account>/PiFinder.git
    cd PiFinder

If ``git`` is not installed yet, run ``nix shell nixpkgs#git`` first. The dev
shell supplies ``git`` after that.

.. note::
   On Windows, clone into your Linux home folder in WSL2, for example
   ``~/PiFinder``. Do not clone into a Windows folder under ``/mnt/c``. File
   access there is much slower, and Nix and direnv do not work well on it.

Step 3: Enter the dev shell
...........................

You can enter the dev shell in two ways. Both give you the same shell.

**With direnv (recommended).** `direnv <https://direnv.net/>`_ loads the dev
shell when you change into the checkout, and unloads it when you leave. Set it
up once:

1. Install direnv and add its hook to your shell. The `direnv installation page
   <https://direnv.net/docs/installation.html>`_ shows the hook line for bash,
   zsh and fish.
2. Install `nix-direnv <https://github.com/nix-community/nix-direnv>`_. It
   caches the dev shell, so direnv loads it in about a second. Without it,
   direnv evaluates the shell again each time you enter the checkout.
3. From the repository root, allow the ``.envrc`` file:

   .. code-block:: bash

       direnv allow

direnv reloads the shell when ``flake.nix``, ``flake.lock``,
``python/pyproject.toml`` or ``python/uv.lock`` changes. You do not need to do
anything after you pull new code.

**With nix develop.** If you do not use direnv, enter the shell by hand from the
repository root:

.. code-block:: bash

    nix develop

Type ``exit`` to leave it.

The first time you enter the dev shell, Nix downloads dependencies and compiles
any packages that are not in the binary cache (such as ``cedar-detect-server``),
which can take a few minutes. After the first time, the shell loads from the
Nix store in seconds.

The dev shell puts these on your ``PATH``:

- Python with every PiFinder dependency, including the development tools
  ``pytest`` and ``mypy``. The plate solver (``cedar-solve``, which you import
  as ``tetra3``) is an ordinary Python dependency, so there is no git submodule
  to fetch.
- The ``ruff`` linter and the ``uv`` package manager.
- ``cedar-detect-server``, the star detection process that the solver uses.
- On Linux only: ``libcamera``, ``gpsd`` and the NetworkManager bindings.

.. note::
   The ``.envrc`` file loads the shell through ``shell.nix``. That file
   evaluates the same flake dev shell. It copies only the files that the shell
   needs into the Nix store, which is why direnv reloads are fast. ``nix
   develop`` evaluates the flake directly.

Step 4: Start PiFinder
......................

From the repository root, run:

.. code-block:: bash

    ./run-dev.sh

On Windows, you can also run ``.\run-dev.ps1`` in PowerShell. It starts
``run-dev.sh`` in WSL2.

The script enters the dev shell if you are not in it, starts the star detection
process (``cedar-detect-server -p 50551``), then starts PiFinder with
``-fh --camera debug --keyboard local -x``. Options that you add go to
PiFinder and replace these, for example ``./run-dev.sh --lang de``. Run
``./run-dev.sh --help`` to see all of this.

A window opens and shows the emulated screen. Operate it with your keyboard, as
described in :ref:`dev_guide:-k keyboard, --keyboard keyboard`. Press "Ctrl + C"
in the terminal, or close the window, to stop PiFinder. The script then stops
every process that it started.

The script does not start when ports 50551, 80, 8080 or 4030 are in use. Then
another PiFinder probably runs. Stop it first.

Hipparcos catalog
.................

The `Hipparcos catalog <https://www.cosmos.esa.int/web/hipparcos>`_
(``astro_data/hip_main.dat``) is in the repository, so you do not download it
separately. To refresh it, run:

.. code-block::

    wget -O astro_data/hip_main.dat https://cdsarc.cds.unistra.fr/ftp/cats/I/239/hip_main.dat

Code Quality Automation
-----------------------

PiFinder uses Ruff for linting and formatting, MyPy for type checking, and
PyTest for the test suite. The dev shell supplies all three, with the versions
pinned in ``python/uv.lock``. Run them from the ``python`` directory.

``python/scripts/check.sh`` runs all the checks. It enters the dev shell by
itself when needed. CI and the pre-commit hooks run this same script, so run it
before you open a pull request. From ``python/``:

.. code-block::

    scripts/check.sh          # lint, types, smoke, unit and integration
    scripts/check.sh lint     # one stage: lint, format, types, smoke, unit, integration
    scripts/check.sh indi     # the mount tests with the device's INDI

The unit and integration stages run in parallel, one worker for each CPU. Set
``PYTEST_WORKERS=0`` to run them in one process, for example to debug a test.

The INDI telescope simulator moves in real time. The ``indi`` stage therefore
runs its tests with a clock that is 10 times faster (libfaketime), in 4 workers:
about a minute instead of 20. Set ``INDI_CLOCK_SPEED=1`` for real time, for
example when a test fails only with the fast clock.

Do not use ``uv sync`` or ``uv run`` to make a separate ``.venv``. It installs
manylinux wheels instead of the Nix environment, and on NixOS those wheels fail
to load ``libstdc++``.

Linting and formatting
......................

`Ruff <https://docs.astral.sh/ruff/>`_ handles both. The dev shell has the same
Ruff version as CI, pinned in ``python/pyproject.toml``. From ``python/``:

.. code-block::

    ruff check .     # report common issues (add --fix to repair them)
    ruff format .    # reformat code in the Black style

CI runs ``ruff check`` and ``ruff format --check`` and fails if either reports
anything.

Type checking
.............

`MyPy <https://mypy.readthedocs.io/en/stable/>`_ does static type analysis. The
PiFinder code is not fully typed yet, but new contributions need to be
annotated. From ``python/``:

.. code-block::

    mypy PiFinder

If you've not worked with type hints before we'll help you out, so feel free to
open a PR for non-type-hinted code and we can collaborate.

Tests
.....

`PyTest <https://docs.pytest.org/>`_ runs the test suite. Tests carry markers so
you can run a slice of them. From ``python/``:

.. code-block::

    pytest -m smoke   # fast sanity/syntax checks
    pytest -m unit    # broader unit coverage
    pytest -m web     # browser tests of the web interface (see below)

There is also a UI smoke harness that builds every screen through a real
``MenuManager`` and exercises its key handlers — run it with
``pytest tests/test_ui_modules.py``. It builds the real catalogs and may
download ``hip_main.dat`` on first run, so it's heavier than the unit suite.

Smoke, unit and integration tests run in CI on every push. The web tests need extra setup —
a Selenium Grid and a running PiFinder web server — described next.

Website Tests
.............

The PiFinder web interface can be tested using automated browser tests powered by Selenium.
These tests verify functionality across different viewports (desktop and mobile) and ensure
the web interface works correctly.

The tests exercise the remote control features of PiFinder, changing **the state of the PiFinder** and
therefore should **not be run** against a PiFinder you are actively using for observing.

.. tip::

    Note that the whole test suite runs approximately 20 min.

Running Website Tests locally
_______________________________

You can run ``pytest -m web --browser <browser> --local`` to run the website tests locally. 
This will have Selenium launch a browser on your local machine and run the tests against a locally running instance of PiFinder. 
The respective browsers need to be installed on your machine. Recognized browsers are ``chrome``, ``firefox`` and ``safari``. 

On Linux, the ``web`` dev shell supplies Chromium and chromedriver from the
flake's pinned nixpkgs. It is the default dev shell plus the browser, and CI
runs the web tests in it:

.. code-block:: bash

    nix develop .#web
    cd python
    pytest -m web --local

Note that when running the tests on Safari, you need to enable "Allow Remote Automation" in the Develop menu of Safari. In addition Safari
does not support the "headless" mode, so you will see the browser window when running the tests and you cannot use other windows while the tests are running.

If you want to run the tests against a real PiFinder, set the ``PIFINDER_HOMEPAGE`` environment variable to the URL of your PiFinder instance or 
pass the URL directly as a command line parameter with ``--url``. The PiFinder instance needs to be in the same WiFi as your machine, so that it is 
reachable via the network.

Running Website Tests remotely
________________________________

Using Selenium Grid you can set up servers with different operating systems and different browsers to run your tests in parallel. 
As the PiFinder is designed to have only one client accessing the web interface at a time, we recommend to run one Raspberry Pi per computer 
instance and browser in the grid. You can install the software on bare bones Raspberry Pi and fake the non-existing hardware.  
Or you can test against real PiFinders. 

In the following we describe a simple setup with Selenium Grid running locally and running tests againt a locally running instance of PiFinder. 
You can easily adapt this to more complex setups, e.g. by running the Selenium Grid server on a different machine or testing against a real PiFinder. 

Running against a locally running instance at localhost:8080:

.. code-block:: bash

    cd python
    export SELENIUM_GRID_URL=<your selenium grid url which ends in /wd/hub> # Optional, default is http://localhost:4444/wd/hub
    pytest -m web --local

If you want to test against a real PiFinder, set the ``PIFINDER_HOMEPAGE`` environment variable to the URL of your PiFinder instance:

.. code-block:: bash

    cd python
    export SELENIUM_GRID_URL=<your selenium grid url which ends in /wd/hub> # Optional, default is http://localhost:4444/wd/hub
    export PIFINDER_HOMEPAGE=http://pifinder.local # Change to the URL of your PiFinder, which needs to be in the same WiFi
    pytest -m web

If you run the tests with-out a working Selenium Grid instance, the tests will all be skipped. 
You can also run individual tests with PyTest directly, use ``SELENIUM_GRID_URL=... PIFINDER_HOMEPAGE=... pytest tests/website/test_file.py``.

Note that due to the tests depending on the response times of the PiFinder web server and the Selenium Grid server, there may be occasional timeouts or failures.
If you encounter such issues, simply re-run the tests. We need to strike a balance between test speed and reliability, and this may require some tuning in the future.

Setting up Selenium Grid
___________________________

If you choose to run the website tests using a Selenium Grid server, the easiest way is to download the Selenum Grid server jar 
from the selenium website, see https://www.selenium.dev/downloads/ and run it with Java:

.. code-block:: bash
  
    java -jar selenium-server-<version>.jar standalone

If you run the Selenium Grid server this way, the browsers need to be installed on the same machine. 
You'll have to consult the Selenium documentation for setting up a more complex grid with different machines and browsers.


Running/Debugging from the command line
---------------------------------------

When you installed all the dependencies, you like to develop and test your
code. You like to see debugging information and all verbose messages. You
probably like to save this information into a file. 

Therefore, switch to the ``~/PiFinder/python`` folder and start the PiFinder
python program with the command line parameters you need for the certain use case. 

.. code-block::

    cd /home/pifinder/PiFinder/python
    python3 -m PiFinder.main [command line parameters]

You simply stop the program with "Ctrl + C".

.. note::

   On a Nix development machine, enter the dev shell first (``nix develop``, or
   let direnv load it) and run these commands from the ``python`` folder of your
   own checkout rather than ``/home/pifinder/PiFinder``. Everything you need,
   including ``cedar-detect-server``, is already on your ``PATH``.

**Remember**: PiFinder is designed to automatically start after boot. So a
PiFinder process is likely running. Before you can start a PiFinder process for
testing purposes from the command line, you have to stop all currently running
PiFinder instances. Simply, because you can not run multiple PiFinder instances
in parallel. They would try to access the same hardware, which is not possible.
You can do this e.g. with the following code, which uses awk to kill all running processes of
PiFinder:

.. code-block::

    ps aux | grep PiFinder.main | awk '{system("kill -9  " $2)}'

Running cedar-detect-server
.............................

If your development machine isn't a PiFinder, you need to start the
``cedar-detect`` star-detection process yourself — since v2.4.0 it runs as a
separate process. The Nix dev shell puts ``cedar-detect-server`` on your
``PATH``, so in another terminal window run:

.. code-block::

    cedar-detect-server -p 50551

The ``-p 50551`` port is required — PiFinder looks for the server there.

-h, --help | available command line arguments
.............................................

Run ``PiFinder.main`` with the ``-h`` flag to print every available option:

.. code-block::

    python3 -m PiFinder.main -h

.. note::

   The set of command line flags changes between releases, so rather than
   reproduce the full list here it is best to consult the real output of
   ``-h``.  The flags you'll reach for most often are described in their own
   sections below.

-x, --verbose | debug information
.................................

You enable the debug information output simply by passing the '-x' flag.

.. code-block::

    pifinder@pifinder:~/PiFinder/python $ python3 -m PiFinder.main  -x
    Starting PiFinder ...
    2024-03-17 11:31:26,285 root: DEBUG using pi camera
    2024-03-17 11:31:26,383 PiFinder.manager_patch: DEBUG Patching multiprocessing.managers.AutoProxy to add manager_owned
    2024-03-17 11:31:26,431 root: DEBUG Ui state in main is{'observing_list': [], 'history_list': [], 'active_list': [], 'target': None, 'message_timeout': 0}
    Write: Starting....
    Write:    GPS
    Write:    Keyboard
    2024-03-17 11:31:28,544 root: DEBUG GPS waking
    [...]

--display DISPLAY
..........................

Start the PiFinder software with a particular display device.  This is useful
for developing on a different posix system like MacOS or Linux.  Available options
are:

- ssd1351 - This is the standard 1.5" OLED screen (DEFAULT)
- pg_128 - PyGame emulated 128x128 display.  Use this for developing/testing
  PiFinder code on a laptop or desktop.
- pg_demo, pg_demo_176 - The screen inside a photo of the PiFinder, for
  demo videos. See :ref:`dev_guide:recording demo videos`.


-c CAMERA, --camera CAMERA
..........................

Specify which camera to use: pi, debug or none. ``debug`` plays sample
images, so the PiFinder camera is not physically necessary for testing
purposes. ``none`` runs with no camera. The default is ``pi``, and ``debug``
with ``--fakehardware``. PiFinder does not start with another value.

.. code-block::

    python3 -m PiFinder.main -k local --camera debug -x

-fh, --fakehardware | imu, gps only
...................................

This uses fake hardware for the imu and gps. On its own this emulates
rev3 hardware, with no battery indicator; add ``--fakebattery`` to
emulate rev4.

.. code-block::

    python3 -m PiFinder.main -fh -k local --camera debug -x

-fb, --fakebattery
..................

With ``--fakehardware``, runs the fake battery monitor and enables the
rev4 battery indicator.

.. code-block::

    python3 -m PiFinder.main -fh -fb -k local --camera debug -x


-k KEYBOARD, --keyboard KEYBOARD
................................

Specify which keyboard to use: ``pi`` (the keypad of a real device),
``local`` (the keyboard of the computer, eg a Mac with an emulated screen) or
``none``. The web server always runs, so with ``none`` the keys come from its
remote page only. PiFinder does not start with another value.

.. code-block::

    python3 -m PiFinder.main -fh -k none --camera debug -x

Recording demo videos
.....................

The demo display shows the screen inside a photo of the PiFinder. Each key
you press makes its button glow in the photo. A red glow is a press, an
orange glow is a press and hold, and a blue glow is a **SQUARE** chord. This
makes the key presses easy to follow in an instruction video.

Start it with one command from the root of your checkout:

.. code-block::

    python/scripts/record_demo.sh

The script shows its options and the keys, then starts PiFinder with
``-fh --camera debug --keyboard local --display pg_demo``. Run it with
``-h`` to see only the options. Any other options pass through. Use
``--display pg_demo_176`` for the 176x176 rev4 screen layout.

You can operate the PiFinder in two ways:

- Use the keyboard keys of the pygame display. See
  :ref:`dev_guide:-k keyboard, --keyboard keyboard`.
- Click a button in the photo. A right click is a press and hold. Hold
  **Ctrl** and click to make a **SQUARE** chord.

To record a video, add ``--record``. PiFinder writes the window to an MP4
file at 30 frames per second. Add ``--record-audio`` to record your voice
from the default microphone at the same time. The recording starts when the
main menu shows. It ends when you press "Ctrl + C" or close the window. The
MP4 file is complete when the prompt comes back. A relative file name is
relative to the folder you start the script in.

.. code-block::

    python/scripts/record_demo.sh --record demo.mp4 --record-audio

For a video you can record again with the same key presses, write a key
script and run it with ``--script``. The example ``scripts/demo_tour.pfs``
opens a Messier object and shows the marking menu:

.. code-block::

    python/scripts/record_demo.sh --script demo_tour --record demo_tour.mp4

.. note::

   Recording needs ``ffmpeg`` on your ``PATH``. The Nix dev shell does not
   supply it, because few developers record videos. To add it for one
   session, run ``nix shell nixpkgs#ffmpeg-headless``. The photo and the
   button positions are in ``images/demo_display/``.
   To move a button or the screen area, run
   ``python tools/demo_layout_editor.py`` from the ``python`` folder and drag
   the markers.

Simulating the sky
..................

The sky simulator makes plate solves with no sky and no camera. The
integrator takes its solves from the simulator instead of the solver. The
camera still runs, but PiFinder does not use its solves. Use the simulator to
test the screens that need a position, to test mount control and push-to,
and to record demo videos. It is a developer tool, not a feature for the
users of a PiFinder.

Tours and scenarios
___________________

Tours and scenarios are both ``.pifinder`` observing lists, version 1 (see
``docs/ax/catalog/obslist-formats/``). The simulator settings are in an
optional top-level ``sky_sim`` object. Other readers of the format, and the
Obs Lists menu of the PiFinder, ignore it. So one file is a normal observing
list and a simulator tour at the same time.

- A **tour** is a list with objects. The simulated telescope visits them in
  list order: it stops on each object, then slews to the next one. Its
  ``sky_sim`` object is optional. It can set the stop time ``dwell_s``, the
  slew speed ``slew_deg_s``, and any other setting, such as the noise,
  ``tracking`` or ``events``. It cannot set ``source`` or ``path``, because
  the tour makes the path.
- A **scenario** is a list with no objects (``"objects": []``). Its
  ``sky_sim`` object has all the settings (see `Scenario files`_). Use it for
  what has no objects, such as a telescope that follows the INDI mount, or a
  fixed alt/az.

A tour without ``sky_sim`` settings uses the values of the web page, or the
defaults on the command line: 20 s on each object and 1.5 °/s. The
``sky_sim`` settings win over the values of the page. The two switches of the
page (**Earth turns** and **Select each tour object**) win over the
``sky_sim`` settings.

This is ``pushto_m13.pifinder``:

.. code-block:: json

    {"version": 1, "name": "Push-to M13",
     "description": "A push-to from Vega to M13, faster than the blur limit.",
     "objects": [
       {"name": "Vega", "obj_type": "*", "ra": 279.2347, "dec": 38.7837},
       {"catalog_code": "M", "sequence": 13}],
     "sky_sim": {"slew_deg_s": 3.0, "dwell_s": 15, "blur_deg_s": 2.0,
                 "noise_arcsec": 10, "seed": 1}}

The simulator finds them in three folders:

===============================  ============================================
Folder                           What it holds
===============================  ============================================
``sky_sim/`` in the repository   The built-in tours and scenarios. They come
                                 with the software and are read-only.
``~/PiFinder_data/sky_sim/``     The tours that the web page saves, with
                                 their timing in ``sky_sim``.
``~/PiFinder_data/obslists/``    The observing lists of the user. Each
                                 ``.pifinder`` list with objects is a tour
                                 too. A list with no objects there is not a
                                 scenario.
===============================  ============================================

The built-in tours and scenarios:

- ``tour_summer``: Vega, M57, M13, M92, Albireo and M27.
- ``tour_winter``: M42, Betelgeuse, M1, M35 and M45.
- ``tracking_m31``: one object, M31.
- ``pushto_m13``: Vega and M13, with a slew at 3 °/s in ``sky_sim``. This is
  above the blur limit, so the solves fail while the telescope moves.
- ``clouds`` (scenario): the INDI mount, with clouds from 40 s to 60 s.
- ``dobsonian`` (scenario): a telescope that does not move, at 45° altitude
  to the south.

The built-in tours are in the repository and not in ``obslists``, so they do
not show in the Obs Lists menu of the PiFinder. A tour run from the web page
loads its list on the PiFinder.

Start the simulator
___________________

On a desktop, one script starts all of it:

.. code-block::

    python/scripts/sky_sim.sh --mount --sky-sim clouds

It runs PiFinder with fake hardware and no screen, in a test home folder, so
``~/PiFinder_data`` stays out of it. The web server is on
http://localhost:8080 (password ``solveit``). ``--mount`` also starts
``indiserver`` with the INDI telescope simulator and turns mount control on.
``--sky-sim NAME`` is optional. ``--fresh`` empties the test home folder.
Ctrl+C stops PiFinder and ``indiserver``. Agents and scripts drive it with the
HTTP API: see the "Sky simulator" section of :doc:`api`. Only one PiFinder
runs per user on a computer (an instance lock), and it needs port 8080. When
one runs, also from another session, the script stops with a message.

There are two other ways to start the simulator:

- **The web page** **Dev > Sky simulator** starts and stops the simulator
  while PiFinder runs. This works on any PiFinder, also on a device, with no
  restart.
- **The command line** starts PiFinder with the simulator on:

  .. code-block::

      python3 -m PiFinder.main -fh --camera debug -x --sky-sim tour_summer

  ``--sky-sim`` takes a tour or scenario name (``NAME.pifinder`` in
  ``sky_sim/`` of the repository, then in ``~/PiFinder_data/sky_sim/``), the
  path of a ``.pifinder`` file, the path of a JSON file with only the
  settings, or ``default`` (follow the INDI mount with the default settings).

While the simulator runs, the title bar of the PiFinder shows the hollow
camera icon, as in test mode.

The web page
____________

The **status bar** at the top stays in view when the page scrolls. Its
button starts and stops all runs: grey **Run** while nothing is loaded,
**Run NAME** after a **Load** in the Tours or Trajectory tab, and red
**Stop** while the simulator runs (also a Point run, or a run of
``--sky-sim``). The status tells what runs: "Starting", then "Running" with
the time on the path, the object that the telescope is at or moves to, and
what happens at the end. After the end of a tour that holds, it says "Done"
and the object that the telescope stays on. It also
shows the pointing, the location and the device time. **Set time and place**
opens the GPS page, which sets the date, the time and the location. The
alt/az scenarios, the horizon and **Earth turns** need a location. The fake
GPS of ``-fh`` gives one. After **Stop**, the solves come from the camera
again.

The **sky map** works without internet. It shows stars to magnitude 5.5, the
constellation lines, the Messier objects and the horizon. The red cross is
the pointing (the solves). The orange line and ring are the running tour and
the simulated telescope. The green diamond is the mount. Drag to move the
map. Use the wheel or two fingers to zoom. **Scope** and **Zenith** center
the map. **Follow** keeps the pointing in the center.

**Click on the map** selects what a click does. A line under the options
tells what the next click does now.

- **Nothing**: a click does nothing.
- **Point the simulator**: a telescope that tracks the clicked position.
- **Add a waypoint**: a point for the trajectory.
- **GoTo with the mount**: a GoTo of the connected mount to the clicked
  position. The mount syncs on the current solve, then slews. Each GoTo waits
  for a confirmation, unless **Confirm each GoTo** is off, because the mount
  can be a real telescope. **Stop the mount** stops a slew. The simulated sky
  follows the mount only with a scenario of the ``mount`` source, for example
  ``clouds``.

Above the tabs are the **timing**, the end of a tour and two switches:

- **Slew speed** and **Stop time**: the speed between two objects of a tour,
  and the time on each object. A slew in the Point tab uses the slew speed
  too.
- **At the end**: what the telescope does after the last object. **Stay on
  the last object** (it tracks it until you press **Stop**). **Back to the
  first object, again**: a slew to the first object, then the tour again.
  **Back through all objects, again**: the tour in reverse order to the
  first object, then again. **Stop the simulator**: the solves come from the
  camera again. The map draws the slew back to the first object as a dashed
  line.
- **Earth turns**: the telescope does not track, so the sky drifts through
  the view. The telescope keeps the alt/az that an object has when the
  telescope reaches it. For a scenario it replaces the tracking of the
  scenario.
- **Select each tour object on the PiFinder**: during a tour, the PiFinder
  selects the object that the telescope is at or moves to, as a push from
  SkySafari does. It takes the nearest object of the loaded list, within 0.5°.

The tabs:

- **Tours**: the tours and then the scenarios. **Load** draws one on the map
  and makes it what **Run** at the top starts. A tour also loads its list on
  the PiFinder when it runs. A tour that the web page saved has **Delete**.
  The observing lists of the user have no **Delete**.
- **Point**: point a tracking telescope at a clicked position, or at an RA
  and Dec that you type. **Jump** puts the telescope there at once. **Slew**
  moves it from the current pointing at the slew speed.
- **Trajectory**: click the start point, the waypoints and the end point,
  and give the total duration and the stop time at each point. The time of
  each leg is in proportion to its length. The page tells the speed, and
  tells when it is above the blur limit. **Load** makes it what **Run** at
  the top starts, with the points and timing that the tab has then. **Save**
  writes the points as a tour to ``~/PiFinder_data/sky_sim/``, with the
  timing in ``sky_sim``: the stop time, and the one slew speed that gives the
  total duration. So the saved tour runs with the same timing.
- **Settings**: the noise, the failure rate, the pointing error, the solve
  rate and the blur limit for Point, Trajectory and the tours. The
  ``sky_sim`` settings of a tour or scenario win over them.

Scenario files
______________

The ``sky_sim`` object has the settings below. In a scenario, the
**source** setting tells where the telescope points:

===============  ===============================================================
Source           The telescope
===============  ===============================================================
``mount``        follows an INDI mount, normally the INDI telescope simulator.
                 Goto, sync, refine and drift compensation work as on a real
                 sky. A solve fails while the mount slews or moves with the
                 direction keys.
``fixed_radec``  is on one J2000 position: ``ra_deg``, ``dec_deg``.
``fixed_altaz``  does not move, as a Dobsonian: ``alt_deg``, ``az_deg``. The
                 sky drifts through the view.
``path``         moves along timed waypoints in ``path``. Each waypoint has a
                 time ``t`` in seconds and a J2000 position (``ra``, ``dec``)
                 or an alt/az position (``alt``, ``az``). The telescope moves in
                 a straight line between two waypoints and stays on the last
                 one. A solve fails while the telescope moves faster than
                 ``blur_deg_s``. A tour runs as a ``path``.
===============  ===============================================================

The alt/az sources need the observer location. Set ``lat_deg`` and
``lon_deg``, or the simulator uses the PiFinder location after a GPS lock.

The other settings apply to all sources:

=========================  =========================================================
Setting                    Meaning
=========================  =========================================================
``description``            One line for the list on the web page.
``rate_hz``                Solves per second (default 1).
``offset_ra_deg``,         The pointing error: the telescope points this far from
``offset_dec_deg``         the source position. Mount control must correct it.
``noise_arcsec``           The random error of one solve (default 10).
``failure_rate``           The part of the solves that fail, from 0 to 1.
``roll_deg``               The roll of the solves.
``tracking``               False: a ``fixed_radec`` or ``path`` telescope does not
                           track. It keeps the alt/az of each waypoint from the
                           time it reaches it, and the sky drifts.
``at_end``                 A ``path``: ``hold`` (default), ``loop`` (slew back to
                           the first stop, at the mean speed of the other moves),
                           ``bounce`` (back through the stops) or ``stop``.
``polar_error_alt_deg``,   The polar error: the polar axis of the mount points
``polar_error_az_deg``     this much higher and farther east than the pole. It
                           needs ``latitude_deg`` and ``longitude_deg``, the site
                           of the mount.
``seed``                   The seed of the random numbers, for a repeatable run.
``events``                 Setting changes at a time ``t`` in seconds after the
                           start, for example clouds.
=========================  =========================================================

This is ``clouds.pifinder``:

.. code-block:: json

    {"version": 1, "name": "Clouds", "objects": [],
     "sky_sim": {"source": "mount", "offset_ra_deg": 1.5,
                 "offset_dec_deg": -0.8, "noise_arcsec": 10,
                 "failure_rate": 0.05, "seed": 1,
                 "events": [{"t": 40, "failure_rate": 1.0},
                            {"t": 60, "failure_rate": 0.05}]}}

Testing mount control
_____________________

``python/scripts/sky_sim.sh --mount --sky-sim clouds`` starts PiFinder, the
INDI telescope simulator as the mount, and the ``clouds`` scenario. Then use
**GoTo with the mount** on the map, a GoTo on the PiFinder, or the API
(``/dev/skysim/api/goto``). The state (``/dev/skysim/api/state``) shows the
mount phase: "Slewing", "Refining", "On target". The key script
``scripts/indi_mount_tour.pfs`` records the mount control demo video with the
demo display.

The script does this by hand: build ``.#indi`` (the INDI of the device), make
a FIFO, start ``indiserver -f FIFO`` with the drivers on ``PATH``, and start
PiFinder with ``INDI_FIFO`` and ``INDI_DATA_DIR`` (``<indi>/share/indi``), and
with ``mount_control`` true and ``mount_control_model`` ``"Telescope
Simulator"`` in ``config.json``. See :doc:`mount_control`.

Limits
______

The simulator is not a telemetry replay. A replay plays the solves and IMU
samples of a recorded night. The simulator makes new solves from a model, and
it reacts to the mount. It makes no camera frames, so it does not test the
solver, the SQM or the auto exposure. A simulated IMU follows the telescope
while it moves faster than the blur limit, as the IMU of a PiFinder does when
the solves fail during a slew. It has no noise and no drift, and it does not
test the IMU dead reckoning. The roll does not follow the field rotation of
an alt/az telescope. See
``docs/adr/0056-sky-simulator-is-a-solve-source.md`` and
``docs/adr/0057-sky-simulator-tours-are-observing-lists.md``.


Developing on the PiFinder itself
---------------------------------

Most development happens on your desktop, but the camera, IMU, GPS and the
physical keypad and screen only exist on the device. When a change needs testing
against that real hardware, you can run your own code on the PiFinder directly,
without building and flashing an image for every edit.

The shipped software sits read-only in the Nix store, and
``/home/pifinder/PiFinder`` is a symlink pointing at it. Repoint that symlink at a
writable copy of your code and the app runs your files instead, using the Python
interpreter and libraries already installed on the device. The service follows
the symlink into your checkout, so the loop is just edit, restart, look — no
rebuild.

Connect to the PiFinder over SSH, then:

1. Stop the running app. It starts automatically at boot, and only one instance
   can use the hardware at a time:

   .. code-block:: bash

       sudo systemctl stop pifinder

2. Get a copy of your fork into the ``pifinder`` home directory, under any name
   except ``PiFinder`` itself — that's the symlink you're about to move. The
   device carries ``git`` and ``rsync``, so clone your fork directly:

   .. code-block:: bash

       git clone --depth 1 https://github.com/<your-fork>/PiFinder.git PiFinder-dev

   The checkout includes the bundled catalog data, so it's a few hundred
   megabytes; ``--depth 1`` keeps the Git history lean. If you'd rather edit on
   your desktop, ``rsync`` the changed files over between runs:

   .. code-block:: bash

       rsync -a --exclude .git ./ pifinder@pifinder.local:PiFinder-dev/

3. Note where the symlink currently points, so you can get back to the shipped
   code later, then aim it at your copy:

   .. code-block:: bash

       readlink /home/pifinder/PiFinder                       # save this store path
       ln -sfT /home/pifinder/PiFinder-dev /home/pifinder/PiFinder

4. Start the app again. It now runs your code:

   .. code-block:: bash

       sudo systemctl start pifinder

From here the cycle is quick. Edit a file — ``vi`` is on the device, or re-copy
it from your desktop — then restart the app and follow its log:

.. code-block:: bash

    sudo systemctl restart pifinder
    journalctl -u pifinder -f

For verbose, interactive output (the ``-x`` flag and the other switches above),
stop the service instead and run the app in the foreground from your copy's
``python`` folder, exactly as in `Running/Debugging from the command line`_.

For work that changes Python dependencies or needs development tools, enter the
repository's complete Nix development environment first:

.. code-block:: bash

    cd /home/pifinder/PiFinder-dev
    nix develop

The flake provides this shell for both desktop Linux and the PiFinder's
``aarch64-linux`` system. It uses the checked-in ``flake.lock``,
``python/pyproject.toml`` and ``python/uv.lock`` and supplies the same native
``libcamera`` and GObject bindings as the service. CI puts the dependency closure of the
aarch64 shell in the PiFinder binary cache for testable PRs, releases and each
green push to ``nixos``, ``main`` or ``release``. The x86 shells go to the cache
on the same pushes, so a desktop also downloads the shell and does not build it.

Why ``nix develop`` here instead of the desktop's preferred ``direnv allow``?
The released device does not currently ship direnv. More importantly, the
current dev-shell output still includes the PiFinder project source: editing a
file changes that output's store hash even when none of its dependencies
changed. ``--option max-jobs 0`` would therefore reject an ordinary edited
checkout whose exact source-dependent output cannot already exist in a cache.
The intended end state is to make the shell dependency-only and ship direnv on
the device; at that point ``direnv allow`` can be the identical entry point on
desktop and PiFinder while the editable source remains outside the cached
environment.

.. note::

   This override is deliberately temporary. A reboot or an over-the-air software
   update re-runs the device's activation step, which restores
   ``/home/pifinder/PiFinder`` to the shipped store path. To return to the
   released software at any time, reboot — or repoint the symlink at the path you
   saved with ``readlink``.

.. note::

   Repointing the symlink runs your code against the image's existing Python
   environment, which is the fastest path for pure-Python edits. Use ``nix
   develop`` when changing the environment itself; do not create a separate
   ``uv venv`` on the device, because that omits native bindings supplied by
   Nix. A dependency you intend to keep belongs in ``python/pyproject.toml``
   with an updated ``uv.lock`` and ultimately in a new image (see `Beta
   Testing`_) so every device runs the same tested environment.


Troubleshooting
---------------

Shared Memory location already exists
.......................................

It can happen that during development the shared memory location 
``//cedar_detect_image`` is not cleaned up properly, e.g. because of a crash. 
In this case, you can simply remove the shared memory location with the following command: 

.. code-block:: bash

    sudo rm /dev/shm/cedar_detect_image

on Linux or with the following command on MacOS:

.. code-block:: bash

    python -c "import _posixshmem; _posixshmem.shm_unlink('//cedar_detect_image')"

My app crashes
..............

When crashing, there are many unrelated stack traces running. Search for the
relevant one. The rest is not important, these are the other threads stopping.

Test the IMU
............

First power up the unit and look at the Status page while moving it around. The
status screen is part of the :ref:`user_guide:tools` menu.

.. image:: images/user_guide/status_screen_docs.png

If the IMU section is empty ("- -") or does not move, it is likely, that either
the IMU is defect or you have a problem on your board.

1. Please check, if the board is soldered all pins correctly and did not shorten anything (spurious lead). 
2. If you sourced the parts by you own, it might be, that you bought the wrong
   IMU hardware version. You need the 4646 version. On the non-stemma QT versions,
   the data pins are switched. 
   `See here on Discord <https://discord.com/channels/1087556380724052059/1112859631702781992/1183859911982055525>`_. 
3. The IMU is defect. 

If the IMU is defect, this only can be tested by removing the faulty hardware and replacing it with another one. 

The demo mode - it is cloudy, but I like to test my PiFinder anyways
....................................................................

Using the **demo mode** you will be able to run the PiFinder and almost all it's functionality, but not under the stars. Therefore the PiFinder get's an image of the sky from the disc instead from the camera and uses it. You can use all PiFinder commands, like searching for an object, you see the IMU run and you get a "fake" GPS signal. You also can check the PiFinder keyboard and the complete menu cycle. 

There are a few ways to enter this 'test' (or 'debug') mode.

The easiest is from the menu: open **Tools › Test Mode**. This supplies a fake
GPS lock and time and has the PiFinder solve a stored image from disk instead of
the camera, while still responding to IMU movement, so Push-To and everything
else that needs a solve/lock keeps working.

You can also toggle it from the **Console screen**: open **Tools › Console**,
then press **0** (the display shows "Debug: true"). Press **0** on the Console
screen again to leave it (the display shows "Debug: false").

Finally, you can start straight into this mode from the command line — see the
:ref:`dev_guide:Running/Debugging from the command line` section above.

.. note::

  If you are using the demo-mode and move the PiFinder and telescope around, you will notice, that the picture alway starts at the same "standard demo picture". And it always switch back to the same picture, once you stopped. Do not expect to move through the sky, like you normally would do and get a solve to the newly reached location. You will always be brought back to the same position in the sky.


.. image:: images/user_guide/DEMO_MODE_001_docs.png

.. image:: images/user_guide/DEMO_MODE_002_docs.png
