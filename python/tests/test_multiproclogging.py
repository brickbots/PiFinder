import pytest
import tempfile
import os
import logging
import signal
import subprocess
import sys
import time
import PiFinder.multiproclogging as mpl

from io import StringIO
from types import SimpleNamespace
from multiprocessing import Queue, Process

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def restore_logging():
    """
    configurer() and read_config() apply a logging config to this process.
    Put back the levels and handlers of all loggers after each test, so that
    later tests (for example caplog tests) see the default logging state.
    """
    loggers = [logging.getLogger()] + [
        lg
        for lg in logging.root.manager.loggerDict.values()
        if isinstance(lg, logging.Logger)
    ]
    saved = {
        lg: (lg.level, lg.handlers[:], lg.propagate, lg.disabled) for lg in loggers
    }
    yield
    new_loggers = [
        lg
        for lg in logging.root.manager.loggerDict.values()
        if isinstance(lg, logging.Logger) and lg not in saved
    ]
    for lg in new_loggers:
        lg.setLevel(logging.NOTSET)
        lg.handlers.clear()
        lg.propagate = True
        lg.disabled = False
    for lg, (level, handlers, propagate, disabled) in saved.items():
        lg.setLevel(level)
        lg.handlers[:] = handlers
        lg.propagate = propagate
        lg.disabled = disabled


def test_mpl_without_config():
    # Should not throw an error.
    mpl.MultiprocLogging()


def test_mpl_with_empty_config():
    empty_config = """
    {
        "version": 1,
        "disable_existing_loggers": false
    }
    """
    f = StringIO(empty_config)
    Mpl = mpl.MultiprocLogging()
    Mpl.read_config(f)


def test_mpl_file_not_found_exception():
    try:
        mpl.MultiprocLogging(log_conf="file_does_not_exist")
        pytest.fail("Should have raised a FileNotFoundError")
    except FileNotFoundError:
        pass


def log_a_thing(q: Queue):
    mpl.MultiprocLogging.configurer(q)
    logging.getLogger().setLevel(logging.DEBUG)
    logging.getLogger("SeparateProcess").info("A thing")


def test_configurer_enqueuing():
    q = Queue()
    logProc = Process(target=log_a_thing, args=(q,))
    logProc.start()
    logProc.join()
    # There should be one log record in the queue:
    rec = q.get_nowait()
    assert rec is not None, "Rec should be an object"
    assert rec.name == "SeparateProcess", "Name in log record is wrong"
    assert rec.levelno == logging.INFO, "Level in log record is wrong"
    assert rec.message == "A thing", "msg in log record is wrong"
    assert q.empty()


def test_mpl_end_to_end():
    with tempfile.TemporaryDirectory() as d:
        logging.getLogger().setLevel(logging.DEBUG)
        log_file = os.path.join(d, "test.log")
        Mpl = mpl.MultiprocLogging(out_file=log_file)
        q = Mpl.get_queue()
        Mpl.start()
        logProc = Process(name="Proc1", target=log_a_thing, args=(q,))
        logProc.start()
        logProc.join()
        Mpl.join()
        str = open(log_file, "r").read()
        assert "SeparateProcess" in str
        assert "INFO" in str
        assert "A thing" in str
        assert "Proc1" in str


def test_mpl_2procs():
    with tempfile.TemporaryDirectory() as d:
        logging.getLogger().setLevel(logging.DEBUG)
        log_file = os.path.join(d, "test.log")
        Mpl = mpl.MultiprocLogging(out_file=log_file)
        q1 = Mpl.get_queue()
        q2 = Mpl.get_queue()
        Mpl.start()
        logProc1 = Process(name="Proc1", target=log_a_thing, args=(q1,))
        logProc2 = Process(name="Proc2", target=log_a_thing, args=(q2,))
        logProc1.start()
        logProc2.start()
        logProc1.join()
        logProc2.join()
        Mpl.join()
        str = open(log_file, "r").read()
        assert "SeparateProcess" in str
        assert "INFO" in str
        assert "A thing" in str
        assert "Proc1" in str
        assert "Proc2" in str
        # print(str)
        # assert False


def log_2things(q: Queue):
    mpl.MultiprocLogging.configurer(q)
    logging.getLogger().setLevel(logging.DEBUG)
    logging.getLogger("SeparateName").info("2 things: first")
    logging.getLogger("OtherName").debug("2 things:second")


def test_2logs_2procs():
    with tempfile.TemporaryDirectory() as d:
        logging.getLogger().setLevel(logging.DEBUG)
        log_file = os.path.join(d, "test.log")
        Mpl = mpl.MultiprocLogging(out_file=log_file)
        q1 = Mpl.get_queue()
        q2 = Mpl.get_queue()
        Mpl.start()
        logProc1 = Process(name="Proc1", target=log_2things, args=(q1,))
        logProc2 = Process(name="Proc2", target=log_2things, args=(q2,))
        logProc1.start()
        logProc2.start()
        logProc1.join()
        logProc2.join()
        Mpl.join()
        str = open(log_file, "r").read()
        assert "SeparateName" in str
        assert "OtherName" in str
        assert "INFO" in str
        assert "2 things" in str
        assert "first" in str
        assert "second" in str
        assert "Proc1" in str
        assert "Proc2" in str
        # print(str)
        # assert False


def test_beforestart():
    with tempfile.TemporaryDirectory() as d:
        log_file = os.path.join(d, "test.log")
        Mpl = mpl.MultiprocLogging(out_file=log_file)

        # Log to the initial queue before starting MultiprocLogging ...
        q = Mpl.get_queue()
        mpl.MultiprocLogging.configurer(q)
        # configurer() applies the active logging config, which sets the root
        # level. Set DEBUG after it, as log_a_thing() does.
        logging.getLogger().setLevel(logging.DEBUG)
        logging.getLogger("before").info("A log message")

        # ... then start the logging process and log something. start() calls
        # configurer() again.
        Mpl.start()
        logging.getLogger().setLevel(logging.DEBUG)
        logging.getLogger("after").info("Another msg")

        # Both messages should now be in the log file.
        Mpl.join()
        str = open(log_file, "r").read()
        assert "before" in str
        assert "after" in str
        assert "A log message" in str
        assert "Another msg" in str
        # print(str)
        # assert False


def test_join_writes_the_last_main_process_records():
    with tempfile.TemporaryDirectory() as d:
        log_file = os.path.join(d, "test.log")
        Mpl = mpl.MultiprocLogging(out_file=log_file)
        q = Mpl.get_queue()
        mpl.MultiprocLogging.configurer(q)
        Mpl.start()
        logging.getLogger().setLevel(logging.DEBUG)
        for i in range(100):
            logging.getLogger("last").info("record %d", i)

        Mpl.join()
        text = open(log_file, "r").read()
        for i in range(100):
            assert f"record {i}\n" in text


def test_stop_before_start_does_nothing():
    mpl.MultiprocLogging().stop()


def test_stop_writes_the_records_and_ends_the_sink():
    with tempfile.TemporaryDirectory() as d:
        log_file = os.path.join(d, "test.log")
        Mpl = mpl.MultiprocLogging(out_file=log_file)
        q = Mpl.get_queue()
        mpl.MultiprocLogging.configurer(q)
        Mpl.start()
        logging.getLogger().setLevel(logging.DEBUG)
        logging.getLogger("fault").error("the last record")
        Mpl.stop(timeout=10)
        assert Mpl._proc is not None and not Mpl._proc.is_alive()
        assert "the last record" in open(log_file).read()


def test_stop_terminates_a_sink_that_does_not_end(monkeypatch):
    Mpl = mpl.MultiprocLogging()
    proc = SimpleNamespace(
        calls=[],
        join=lambda timeout=None: proc.calls.append(("join", timeout)),
        is_alive=lambda: True,
        terminate=lambda: proc.calls.append(("terminate",)),
    )
    Mpl._proc = proc  # type: ignore[assignment]
    Mpl._main_queue = Queue()
    Mpl.stop(timeout=2)
    assert Mpl._main_queue.get(timeout=1) is None
    assert proc.calls == [("join", 2), ("terminate",), ("join", None)]


def test_the_sink_keeps_writing_after_a_sigint():
    # A Ctrl+C reaches the whole process group. The sink must write the
    # shutdown records of the other processes until join().
    with tempfile.TemporaryDirectory() as d:
        log_file = os.path.join(d, "test.log")
        Mpl = mpl.MultiprocLogging(out_file=log_file)
        q = Mpl.get_queue()
        mpl.MultiprocLogging.configurer(q)
        Mpl.start()
        logging.getLogger().setLevel(logging.DEBUG)
        logging.getLogger("before").info("before the sigint")
        time.sleep(0.5)
        assert Mpl._proc is not None
        os.kill(Mpl._proc.pid, signal.SIGINT)
        time.sleep(0.5)
        assert Mpl._proc.is_alive()
        logging.getLogger("after").info("after the sigint")
        Mpl.stop(timeout=10)
        text = open(log_file).read()
        assert "before the sigint" in text and "after the sigint" in text


def test_the_sink_ends_when_its_parent_ends(tmp_path):
    # The parent ends without join(): the sink must not run on as an orphan.
    code = (
        "import os, sys\n"
        "import PiFinder.multiproclogging as mpl\n"
        "m = mpl.MultiprocLogging(out_file=sys.argv[1])\n"
        "m.get_queue()\n"
        "m.start()\n"
        "print(m._proc.pid, flush=True)\n"
        "os._exit(0)\n"
    )
    # The sink keeps the stdout pipe open, so read only the first line.
    parent = subprocess.Popen(
        [sys.executable, "-c", code, str(tmp_path / "test.log")],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert parent.stdout is not None
    with parent.stdout:
        pid = int(parent.stdout.readline())
        assert parent.wait(timeout=60) == 0
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.1)
    os.kill(pid, signal.SIGKILL)
    pytest.fail("the log sink ran on after its parent ended")
