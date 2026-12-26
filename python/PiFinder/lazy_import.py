"""
Keep heavy modules off the startup path.

``lazy_module()`` gives a module that loads on its first attribute access.
``lazy_function()`` gives a process target that loads its module in the
child, so the parent never loads it. ``preload()`` loads modules in a
background thread, so they are ready before the user needs them.

Start ``preload()`` only after the last ``multiprocessing`` fork. A fork while
a thread holds an import lock can deadlock the child.
"""

import importlib
import logging
import sys
import threading
import time
import types
from typing import Any, Callable, Iterable

logger = logging.getLogger("LazyImport")


def import_module(name: str) -> types.ModuleType:
    """Load module ``name``, and keep the handlers and the level of the root
    logger. pydeepskylog calls ``logging.basicConfig(force=True)`` at its
    import: that removes the handler to the log sink, and the main process
    then logs to stderr only."""
    if name in sys.modules:
        return importlib.import_module(name)
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    try:
        return importlib.import_module(name)
    finally:
        if root.handlers != handlers:
            root.handlers[:] = handlers
        if root.level != level:
            root.setLevel(level)


class _LazyModule(types.ModuleType):
    """A module that loads on its first attribute access."""

    def _load(self) -> types.ModuleType:
        return import_module(self.__name__)

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._load(), attr)

    def __setattr__(self, attr: str, value: Any) -> None:
        setattr(self._load(), attr, value)

    def __delattr__(self, attr: str) -> None:
        delattr(self._load(), attr)


def lazy_module(name: str) -> Any:
    """Return a stand-in for module ``name`` that loads on first use."""
    return _LazyModule(name)


class _LazyFunction:
    """A callable that loads its module on the first call.

    A class instance, not a closure, so that it pickles: the ``spawn`` start
    method (the default on macOS) pickles a process target to send it to the
    child. Only the two names travel; the child loads the module.
    """

    def __init__(self, module_name: str, func_name: str) -> None:
        self.module_name = module_name
        self.func_name = func_name
        self.__name__ = func_name
        self.__qualname__ = f"{module_name}.{func_name}"

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        module = importlib.import_module(self.module_name)
        return getattr(module, self.func_name)(*args, **kwargs)

    def __repr__(self) -> str:
        return f"<lazy function {self.__qualname__}>"


def lazy_function(module_name: str, func_name: str) -> Callable[..., Any]:
    """Return a function that loads ``module_name`` and calls ``func_name``."""
    return _LazyFunction(module_name, func_name)


def preload(names: Iterable[str]) -> threading.Thread:
    """Load the modules ``names`` in a background thread."""
    names = list(names)

    def _run() -> None:
        for name in names:
            start = time.monotonic()
            try:
                import_module(name)
            except Exception:
                logger.exception("Preload of %s failed", name)
                continue
            logger.info("Preloaded %s in %.2fs", name, time.monotonic() - start)

    thread = threading.Thread(target=_run, name="Preload", daemon=True)
    thread.start()
    return thread
