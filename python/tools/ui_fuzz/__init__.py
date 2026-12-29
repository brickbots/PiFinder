"""Coverage-guided fuzzer for the PiFinder UI.

The fuzzer drives a headless PiFinder UI (a real MenuManager with real
catalogs) with sequences of key presses. Sequences that reach new code lines
or new UI screens go into a corpus, and the fuzzer mutates them to go deeper.
A sequence that raises, logs an error, hangs or traps the user is shrunk to
the shortest key list that still fails and saved as a ``.pfs`` key script.

Run it from ``python/``:

    python -m tools.ui_fuzz --minutes 10

``tests/test_ui_fuzz.py`` runs a short, seeded campaign in CI.
"""

from tools.ui_fuzz.fuzzer import Finding, Fuzzer, FuzzStats, TestCase
from tools.ui_fuzz.harness import KEYS, UIHarness

__all__ = ["Finding", "FuzzStats", "Fuzzer", "KEYS", "TestCase", "UIHarness"]
