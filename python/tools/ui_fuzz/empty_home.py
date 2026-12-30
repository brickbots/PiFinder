"""Gives this process an empty home folder.

Import it before any PiFinder module. Many of them make their paths from
utils.data_dir at import, so a patch of data_dir comes too late for them.
Without this, the fuzzer reads and changes the ~/PiFinder_data of the person
who runs it, and the result depends on the files there.
"""

import os
import tempfile

# Kept in a module global: the folder is removed when the process ends.
_home = tempfile.TemporaryDirectory(prefix="pifinder_fuzz_home_")
os.environ["HOME"] = _home.name
