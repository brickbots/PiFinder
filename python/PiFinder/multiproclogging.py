#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
This module provides a sink process for all logging in PiFinder

Due to `logging` not being compatible out of the box with concurrency using processes, the logging cookbook recommends to use
the approach implemented here: A single process that is fed log records using `Queue`s.
"""

import multiprocessing.queues
import os
import signal
import threading
from pathlib import Path
from multiprocessing import Queue, Process
from queue import Empty
from time import sleep
from typing import TextIO, List, Optional, Set, Tuple
import json5
import logging
import logging.config
import logging.handlers

from PiFinder import location_log, utils

# Each process checks this often if its logging config changed: the debug
# switch, another preset, or a changed preset file. A change applies at once,
# with no restart.
RELOAD_SECONDS = 2.0

# The logging state of this process. configurer() sets it.
_queue: Optional[Queue] = None
_applied: Optional[Tuple[Path, float]] = None  # config file and its mtime
_configured_loggers: Set[str] = set()
_reload_pid: Optional[int] = None


def _config_state() -> Tuple[Path, float]:
    path = utils.effective_logconf_path()
    try:
        return path, path.stat().st_mtime
    except OSError:
        return path, 0.0


def _with_queue_handler(config: dict, queue_handler: logging.Handler) -> dict:
    """Return a copy of `config` with `queue_handler` wired onto the root logger."""
    handlers = config.get("handlers")
    if handlers is None:
        handlers = {}
    elif not isinstance(handlers, dict):
        return config
    patched = {
        **config,
        "handlers": {**handlers, "_pifinder_queue": {"()": lambda: queue_handler}},
    }
    if isinstance(patched.get("root"), dict):
        root_cfg = dict(patched["root"])
        existing = root_cfg.get("handlers")
        if existing is None or isinstance(existing, list):
            root_cfg["handlers"] = [*(existing or ()), "_pifinder_queue"]
            patched["root"] = root_cfg
    elif isinstance(patched.get("loggers"), dict) and isinstance(
        patched["loggers"].get(""), dict
    ):
        loggers = dict(patched["loggers"])
        root_cfg = dict(loggers[""])
        existing = root_cfg.get("handlers")
        if existing is None or isinstance(existing, list):
            root_cfg["handlers"] = [*(existing or ()), "_pifinder_queue"]
            loggers[""] = root_cfg
            patched["loggers"] = loggers
    return patched


def _apply_config(queue: Queue) -> None:
    """Applies the effective logging config and sends the records to `queue`."""
    global _queue, _applied, _configured_loggers
    state = _config_state()
    _queue, _applied = queue, state
    with open(state[0], "r") as logconf:
        config = json5.load(logconf)
    if not isinstance(config, dict):
        raise ValueError("logging config must be a JSON object")
    loggers_cfg = config.get("loggers", {})
    if not isinstance(loggers_cfg, dict):
        raise ValueError("logging config 'loggers' must be a JSON object")
    loggers = set(loggers_cfg) - {""}

    queue_handler = logging.handlers.QueueHandler(queue)
    patched = _with_queue_handler(config, queue_handler)
    root = logging.getLogger()

    with logging._lock:  # type: ignore[attr-defined]
        try:
            prev_root_level = root.level
            try:
                logging.config.dictConfig(patched)
            except Exception:
                root.setLevel(prev_root_level)
                raise
            # dictConfig keeps the level of a logger that the new config does not
            # name. Reset the loggers of the old config, so that the change from
            # debug back to default lowers them again.
            for name in _configured_loggers - loggers:
                logging.getLogger(name).setLevel(logging.NOTSET)
            _configured_loggers = loggers
            if os.environ.get("PIFINDER_DEBUG_NO_FILE_LOGS"):
                root.setLevel(logging.DEBUG)
        finally:
            for h in list(root.handlers):
                if (
                    isinstance(h, logging.handlers.QueueHandler)
                    and h.queue is not queue
                ):
                    root.removeHandler(h)
            if not any(
                isinstance(h, logging.handlers.QueueHandler) and h.queue is queue
                for h in root.handlers
            ):
                root.addHandler(queue_handler)
            # This logger does not propagate, so a console handler of the root
            # logger does not write the position to the system journal.
            location_log.location_logger.handlers = [queue_handler]


def _watch_config() -> None:
    while True:
        sleep(RELOAD_SECONDS)
        if _queue is None or _config_state() == _applied:
            continue
        try:
            _apply_config(_queue)
            logging.getLogger("Logging").info(
                "Applied the logging config %s", _applied[0].name if _applied else ""
            )
        except Exception as e:  # noqa: BLE001 - keep the old config
            logging.getLogger("Logging").error("Bad logging config: %s", e)


class MultiprocLogging:
    """
    Class implementing the approach for multi process logging, explained here:
    https://docs.python.org/dev/howto/logging-cookbook.html#logging-to-a-single-file-from-multiple-processes

    log_conf: the logging configuration file to read in and apply (when instantiating)
    out_file: the log file to write to. The records of the Location logger go to location.log in the same directory.
    formatter: the format specification used to log records to the file.

    Shortcomings
    ------------
     * The implememtation assumes that the log configuration read in is propagated to new processes. **This is not true on Windows!**

    Prerequisite
    ------------
      * You should have all your logging configuration in a single configuration file, that applies to all processes!

    How to use this
    ===============

     0) In the main process of your software, create an instance of this class,
        passing in the location of your logging configuration file and which logfile to use.
     1) Retrieve the needed queues from this instance, using `get_queue()`.
        The respective queues need to be passed on to the processes, see 3)
     2) Before spawning any other processes, `start()` the log storage in a separate process.
     2) when starting up each process, pass in the queues retrieved in step 1)
        This should a different queue for each process.
     3) In the newly running process, call `MultiprocLogging.configurer(queue)`, which then applies the logging configuration to forward
        to the log process writing to the file.

    If you want to also capture all logging before you start the logging process (step 2), you can call configurer() also in the main process
    Note that calls to get_queue() _after_ starting do **not** propagate to the logging process. So you have to create all queues you need beforehand.

    Note that timestamps are generated on creation of the log record (when you call `debug()` and friends), they may not be in order in the log file though.

    Implementation note
    -------------------

    The class calls the respective loggers `handle()`  method, so in order to avoid an endless logging loop (where calling `handle` results in a new entry in the queue),
    all handlers propagated from the main process are discarded in the logging process and only the filehandler is used.
    """

    def __init__(
        self,
        log_conf: Optional[Path] = None,
        out_file: Optional[Path] = None,
        formatter: str = "%(asctime)s %(processName)s-%(name)s:%(levelname)s:%(message)s",
        console_only: bool = False,
    ):
        self._queues: List[Queue] = []
        self._log_conf_file = log_conf
        self._log_output_file = out_file
        self._formatter = formatter
        self._console_only = console_only
        self._proc: Optional[Process] = None
        # The queue that this (main) process logs to after start().
        self._main_queue: Optional[Queue] = None

        self.apply_config()
        if console_only:
            logging.getLogger().setLevel(logging.DEBUG)

    def apply_config(self):
        if self._log_conf_file is not None:
            with open(self._log_conf_file, "r") as f:
                self.read_config(f)

    def start(self, initial_queue: Optional[Queue] = None):
        assert self._proc is None, "You should only start once!"
        assert (
            len(self._queues) >= 1
        ), "No queues in use. You should have requested at least one queue."

        # Create the main-process queue BEFORE starting the sink so the sink
        # receives it in its queue list and monitors it.
        queue = initial_queue if initial_queue is not None else self.get_queue()
        self._main_queue = queue

        self._proc = Process(
            target=self._run_sink,
            args=(
                None if self._console_only else self._log_output_file,
                self._queues,
            ),
        )
        # Start separate process that consumes from the queues.
        self._proc.start()
        # Now in this process we can divert logging to the newly created class.
        # Do not start the reload thread here: the caller typically forks worker
        # processes next, and fork() in a multithreaded process risks deadlock.
        # Call MultiprocLogging.start_config_reloader() once all children are up.
        MultiprocLogging.configurer(queue, watch=False)

    def join(self):
        assert self._proc is not None, "You didn't start first!"
        assert self._main_queue is not None
        # Signal to _run_sink, that it should stop. The end marker goes to the
        # queue that this process logs to, so it comes after the last record
        # of this process.
        self._main_queue.put(None)
        self._proc.join()

    def stop(self, timeout: float = 5.0) -> None:
        """Stop the sink after a fault in the main process. The sink writes
        the records that are in the queues, then ends. A sink that still
        runs after `timeout` seconds gets SIGTERM. Before start() this does
        nothing."""
        if self._proc is None or self._main_queue is None:
            return
        self._main_queue.put(None)
        self._proc.join(timeout)
        if self._proc.is_alive():
            self._proc.terminate()
            self._proc.join()

    def _run_sink(self, output: Optional[Path], queues: List[Queue]):
        """
        This is the process that consumes every log message (sink)

        All log messages send here over queues will be passed by this method to the log handlers that write it out to the single log file.
        This is started in start().
        """

        # A Ctrl+C reaches the whole process group. The sink ignores it and
        # writes the shutdown records of the other processes until the end
        # marker of join() or stop(). It ends too when its parent ends.
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        parent = os.getppid()

        # To avoid an endless loop, remove handlers from root logger.
        # e.g. if a QueueHandler was inherited from the main process,
        rLogger = logging.getLogger()
        hdlrs = rLogger.handlers.copy()
        for hdlr in hdlrs:
            rLogger.removeHandler(hdlr)

        if output is None:
            import sys

            h: logging.Handler = logging.StreamHandler(sys.stderr)
            rLogger.setLevel(logging.DEBUG)
            rLogger.warning("Starting logging process (console only, no file output)")
        else:
            # Set maxBytes to 50MB (50 * 1024 * 1024 bytes) and keep 5 backup files
            h = logging.handlers.RotatingFileHandler(
                output, maxBytes=50 * 1024 * 1024, backupCount=5, encoding="utf-8"
            )
            rLogger.warning("Starting logging process")
            rLogger.warning("Logging to %s", output)
        f = logging.Formatter(self._formatter)
        h.setFormatter(f)
        rLogger.addHandler(h)

        # The position goes to its own file (location_log), or to the console
        # when there is no file.
        if output is not None:
            h = logging.handlers.RotatingFileHandler(
                Path(output).with_name(location_log.FILE_NAME),
                maxBytes=5 * 1024 * 1024,
                backupCount=1,
                encoding="utf-8",
                delay=True,
            )
            h.setFormatter(f)
        location_log.location_logger.handlers = [h]

        # import logging_tree
        # logging_tree.printout()

        # Consume log messages and store them in output log file
        nqueues = len(queues)
        while True:
            empties = 0
            for q in queues:
                try:
                    rec = q.get(block=False)
                    if rec is None:  # Received End Marker
                        self._drain(queues)
                        return
                    logger = logging.getLogger(rec.name)
                    logger.handle(rec)
                except Empty:
                    empties += 1
            if empties == nqueues:
                if os.getppid() != parent:
                    self._drain(queues)
                    return
                sleep(0.1)  # No log messages in any queue, so sleep 100 ms.

    @staticmethod
    def _drain(queues: List[Queue]):
        """
        Write out the records that are still in the queues.

        The other processes have stopped before join(), so their records are
        already in the queues.
        """
        for q in queues:
            while True:
                try:
                    rec = q.get(block=False)
                except Empty:
                    break
                if rec is not None:
                    logging.getLogger(rec.name).handle(rec)

    def get_queue(self):
        """
        Retreive a new queue, for creating another process

        This method will register the queue so that the process that writes out log messages to a single log file, will consume log records from it.
        """

        new_queue = Queue()
        self._queues.append(new_queue)
        return new_queue

    @staticmethod
    def start_config_reloader() -> None:
        """Start the background thread that reloads logging config on change.

        In the main process, call this after all child processes have been
        forked so fork() never inherits a live reloader thread.
        """
        global _reload_pid
        # A forked process has the value of its parent, but not its thread.
        if _reload_pid != os.getpid():
            _reload_pid = os.getpid()
            threading.Thread(
                target=_watch_config, name="LogConfigReload", daemon=True
            ).start()

    @staticmethod
    def configurer(queue: Queue, watch: bool = True):
        """
        Setup the passed queue as target for log messages

        This method needs to be called once in each process, so that log records get forwarded to the single process writing
        log messages. When `watch` is True (the default, for worker processes),
        it also starts the thread that applies a changed logging config.
        """
        assert queue is not None, "You passed a None to configurer! You cannot do that"
        assert isinstance(
            queue, multiprocessing.queues.Queue
        ), "That's not a Queue! You have to pass a queue"

        _apply_config(queue)
        if watch:
            MultiprocLogging.start_config_reloader()

    def set_log_conf_file(self, config: Path) -> None:
        self._log_conf_file = config
        if not self._log_conf_file.exists():
            raise FileNotFoundError(
                "Configuration file passed to set_log_conf_file() does not exist."
            )

        # Read in configuration
        with open(self._log_conf_file, "r") as f:
            self.read_config(f)

    def get_log_conf_file(self) -> Optional[Path]:
        """
        Retrieve the path of the log file, that is used.
        """
        return self._log_conf_file

    def read_config(self, file: TextIO):
        """
        Read logging configuration from the specified file handle and apply it.
        """
        config = json5.load(file)
        logging.config.dictConfig(config)
