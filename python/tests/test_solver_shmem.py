"""Regression tests for cedar_detect shared-memory recovery on restart.

All cedar clients share one hard-coded segment name, so a second client on
the same host (e.g. an offline analysis script) can leave the server's
cached fd pointing at its own frozen image — the live solver then "solves"
that frame forever. A solver restart must always recover: clear whatever
segment exists at startup, and force the server to reopen the fresh one on
the first request. A killed solver similarly leaks its segment; the next
client must clear it instead of dying on FileExistsError on every solve.
"""

import socket
from multiprocessing import shared_memory
from types import SimpleNamespace

import numpy as np
import pytest

import PiFinder.solver as solver_mod
from PiFinder.solver import PFCedarDetectClient


@pytest.mark.unit
def test_clear_stale_shmem_unlinks_leaked_segment(monkeypatch):
    # Unique name so the test never touches a real/live cedar_detect_image.
    name = "/cedar_detect_image_pftest"
    monkeypatch.setattr(solver_mod, "_CEDAR_DETECT_SHMEM_NAME", name)

    # Simulate a leak: created but never unlinked, as a killed solver leaves it.
    leaked = shared_memory.SharedMemory(name, create=True, size=16)
    leaked.close()

    client = object.__new__(PFCedarDetectClient)
    client._shmem = None  # __del__ inspects this attribute
    try:
        client._clear_stale_shmem()
        with pytest.raises(FileNotFoundError):
            shared_memory.SharedMemory(name)
        # Idempotent: clearing again when nothing is present must not raise.
        client._clear_stale_shmem()
    finally:
        try:
            stray = shared_memory.SharedMemory(name)
            stray.close()
            stray.unlink()
        except FileNotFoundError:
            pass


@pytest.mark.unit
def test_alloc_shmem_requests_reopen_on_fresh_segment(monkeypatch):
    # Restart recovery: the first allocation after startup must return True
    # so the request sets reopen_shmem and the server drops a cached fd that
    # may point at another client's (possibly unlinked) segment. Upstream's
    # _alloc_shmem returns False here — only PFCedarDetectClient's override
    # guarantees a restart always resynchronizes solver and server.
    name = "/cedar_detect_image_pftest_fresh"
    monkeypatch.setattr(
        "tetra3.cedar_detect_client.shared_memory",
        SimpleNamespace(
            SharedMemory=lambda _name, create=False, size=0: (
                shared_memory.SharedMemory(name, create=create, size=size)
            )
        ),
    )

    client = object.__new__(PFCedarDetectClient)
    client._shmem = None
    client._shmem_size = 0
    try:
        assert client._alloc_shmem(16) is True  # fresh segment → reopen
        assert client._alloc_shmem(16) is False  # unchanged → no reopen
        assert client._alloc_shmem(32) is True  # resized → reopen
    finally:
        client._del_shmem()


# Frame sizes the solver alternates between: the 512x512 display frame (Test
# Mode, or full frame off) and the imx462 solve frame after a quarter turn.
DISPLAY_SHAPE = (512, 512)
FULL_SHAPE = (1920, 1080)


def _unique_segment(monkeypatch, name):
    """Point tetra3's hard-coded segment name at a test-only one."""
    monkeypatch.setattr(solver_mod, "_CEDAR_DETECT_SHMEM_NAME", name)
    monkeypatch.setattr(
        "tetra3.cedar_detect_client.shared_memory",
        SimpleNamespace(
            SharedMemory=lambda _name, create=False, size=0: (
                shared_memory.SharedMemory(name, create=create, size=size)
            )
        ),
    )


class _RecordingStub:
    """A cedar-detect stub that reads the frame from shared memory.

    It keeps the segment it opened until a request says reopen_shmem, as the
    server does with its cached fd, and records what it read.
    """

    def __init__(self, name):
        self._name = name
        self._segment = None
        self.requests = []

    def ExtractCentroids(self, req):
        image = req.input_image
        if image.reopen_shmem and self._segment is not None:
            self._segment.close()
            self._segment = None
        if self._segment is None:
            self._segment = shared_memory.SharedMemory(self._name)
        pixels = image.width * image.height
        assert pixels <= self._segment.size, "server would read past the segment"
        frame = np.frombuffer(self._segment.buf, dtype=np.uint8, count=pixels)
        self.requests.append(
            (image.reopen_shmem, (image.height, image.width), frame.copy())
        )
        return SimpleNamespace(star_candidates=[])

    def close(self):
        if self._segment is not None:
            self._segment.close()


@pytest.mark.unit
def test_switching_frame_size_keeps_the_server_on_the_current_frame(monkeypatch):
    """Display -> full -> display -> full, as Test Mode or the option switch.

    A larger frame needs a larger segment, and a new segment needs the server
    to reopen it; otherwise it reads the old, unlinked one and solves a frozen
    frame for ever. A smaller frame fits the open segment. Each request must
    show the server the frame it was given.
    """
    name = "/cedar_detect_image_pftest_resize"
    _unique_segment(monkeypatch, name)
    client = object.__new__(PFCedarDetectClient)
    client._subprocess = None
    client._shmem = None
    client._shmem_size = 0
    client._use_shmem = True
    stub = _RecordingStub(name)
    client._stub = stub
    rng = np.random.default_rng(0)
    frames = [
        rng.integers(0, 255, shape, dtype=np.uint8)
        for shape in (DISPLAY_SHAPE, FULL_SHAPE, DISPLAY_SHAPE, FULL_SHAPE)
    ]
    try:
        for frame in frames:
            client.extract_centroids(frame, sigma=8, max_size=10, use_binned=True)
    finally:
        stub.close()
        client._del_shmem()

    assert [reopen for reopen, _, _ in stub.requests] == [True, True, False, False]
    for (_, shape, seen), frame in zip(stub.requests, frames):
        assert shape == frame.shape
        assert np.array_equal(seen, frame.ravel())


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _star_frame(shape, stars):
    """A frame with Gaussian stars at pixel-edge ``(y, x)`` positions."""
    rows, cols = np.mgrid[0 : shape[0], 0 : shape[1]]
    image = np.full(shape, 30.0)
    for y, x in stars:
        image += 200.0 * np.exp(
            -((rows + 0.5 - y) ** 2 + (cols + 0.5 - x) ** 2) / (2 * 1.0**2)
        )
    noise = np.random.default_rng(1).normal(0.0, 3.0, shape)
    return np.clip(image + noise, 0, 255).astype(np.uint8)


@pytest.mark.integration
def test_real_server_follows_frame_size_changes(monkeypatch):
    """The same switch against a real cedar-detect-server.

    Each frame size has its own star pattern. If the server kept a stale
    segment, it would find the stars of an earlier frame.
    """
    if PFCedarDetectClient._find_server_binary() is None:
        pytest.skip("no cedar-detect-server binary")
    name = "/cedar_detect_image_pftest_server"
    _unique_segment(monkeypatch, name)
    display_stars = [(100.5, 200.5), (300.5, 50.5), (400.5, 400.5)]
    full_stars = [(1500.5, 900.5), (60.5, 70.5), (1000.5, 500.5), (1800.5, 100.5)]
    display = _star_frame(DISPLAY_SHAPE, display_stars)
    full = _star_frame(FULL_SHAPE, full_stars)

    client = PFCedarDetectClient(port=_free_port())
    try:
        for frame, stars in [
            (display, display_stars),
            (full, full_stars),
            (display, display_stars),
            (full, full_stars),
            (display, display_stars),
        ]:
            found = client.extract_centroids(
                frame, sigma=8, max_size=10, use_binned=False
            )
            assert len(found) == len(stars)
            for star in stars:
                distances = np.hypot(*(np.asarray(found) - star).T)
                # cedar-detect reports pixel-edge coordinates, like tetra3.
                assert distances.min() < 0.2
    finally:
        client._del_shmem()
        if client._subprocess is not None:
            client._subprocess.kill()
            client._subprocess.wait()
            client._subprocess = None
