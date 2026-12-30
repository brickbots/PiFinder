#!/usr/bin/python
# -*- coding:utf-8 -*-
"""
Short-lived codes that log a phone in to the web interface (ADR 0055).

The Web Login screen shows a code in a QR code. The UI process keeps the
current code in the shared state, and the web server accepts it on /login.
A code is not the password, and it is valid for a few minutes only, so a
copy in a browser history cannot log in later.
"""

import hmac
import secrets
from typing import Iterable, Optional, Tuple

# A code with the monotonic time (time.monotonic()) at which it stops to be valid.
LoginCode = Tuple[str, float]

# A code is valid for this time after it is made.
CODE_SECONDS = 180.0
# The screen makes a new code when less time than this is left, so that a
# scanned code is still valid when the browser opens it.
RENEW_SECONDS = 60.0


def new_code(now: float) -> LoginCode:
    return secrets.token_urlsafe(12), now + CODE_SECONDS


def needs_renewal(code: Optional[LoginCode], now: float) -> bool:
    """True if the screen must show a new code."""
    if code is None:
        return True
    left = code[1] - now
    # More than CODE_SECONDS left: the clock went back.
    return left < RENEW_SECONDS or left > CODE_SECONDS


def is_valid(code: Optional[LoginCode], text: str, now: float) -> bool:
    """True if ``text`` is the current code and the code is not too old."""
    if code is None or not text:
        return False
    current, end = code
    return 0 < end - now <= CODE_SECONDS and hmac.compare_digest(
        current.encode(), text.encode()
    )


def is_valid_any(codes: Iterable[Optional[LoginCode]], text: str, now: float) -> bool:
    """True if ``text`` matches any non-expired code in ``codes``."""
    return any(is_valid(code, text, now) for code in codes)


def login_url(address: str, code: LoginCode) -> str:
    return f"http://{address}/login?code={code[0]}"
