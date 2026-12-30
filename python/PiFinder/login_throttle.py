#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
Slows down password guessing on the web interface.
"""

import math
import threading
import time
from typing import Callable, Dict, Tuple

# Incorrect passwords in a row before a client must wait.
FREE_ATTEMPTS = 5
FIRST_WAIT_SECONDS = 15.0
LONGEST_WAIT_SECONDS = 300.0
# A client without attempts for this time starts again.
FORGET_SECONDS = 3600.0
# Bound memory if many distinct client addresses hit the endpoint.
MAX_CLIENTS = 1024


class LoginThrottle:
    """
    Counts the incorrect passwords of each client address. After
    FREE_ATTEMPTS, each incorrect password starts a wait, two times as long
    as the one before. Other clients do not wait, so an attacker cannot lock
    out the owner.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        # address -> (attempts, time of the last attempt, end of the wait)
        self._clients: Dict[str, Tuple[int, float, float]] = {}

    def start_attempt(self, address: str) -> int:
        """
        Call before the password check. Returns 0 if the client can try, or
        the seconds to wait. The attempt counts as incorrect until success(),
        so requests at the same time do not get free attempts.
        """
        with self._lock:
            now = self._clock()
            self._clients = {
                key: value
                for key, value in self._clients.items()
                if now - value[1] < FORGET_SECONDS
            }
            if address not in self._clients and len(self._clients) >= MAX_CLIENTS:
                oldest = min(self._clients, key=lambda key: self._clients[key][1])
                del self._clients[oldest]
            attempts, _last, wait_end = self._clients.get(address, (0, now, 0.0))
            if now < wait_end:
                return math.ceil(wait_end - now)
            attempts += 1
            wait = 0.0
            if attempts >= FREE_ATTEMPTS:
                doublings = min(attempts - FREE_ATTEMPTS, 16)
                wait = min(FIRST_WAIT_SECONDS * 2**doublings, LONGEST_WAIT_SECONDS)
            self._clients[address] = (attempts, now, now + wait)
            return 0

    def success(self, address: str) -> None:
        """Call after a correct password."""
        with self._lock:
            self._clients.pop(address, None)
