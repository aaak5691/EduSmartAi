"""Slows down one address that tries many accounts. The lock on each account does not see that.

Kept in memory, so each API process counts for itself. Many families can share one address on a
mobile network, so only failures count and the limit is generous.
"""

import ipaddress
from collections import deque
from datetime import datetime, timedelta

from fastapi import HTTPException, status

from app.security import now

MAX_FAILURES = 50
WINDOW = timedelta(minutes=15)
MAX_ADDRESSES = 10_000

_failures: dict[str, deque[datetime]] = {}


def _is_countable(ip_address: str | None) -> bool:
    """A private address is the hosting's own proxy, and limiting it would lock everyone out."""
    try:
        return ip_address is not None and ipaddress.ip_address(ip_address).is_global
    except ValueError:
        return False


def check(ip_address: str | None) -> None:
    if ip_address is None or ip_address not in _failures:
        return
    times = _failures[ip_address]
    while times and times[0] <= now() - WINDOW:
        times.popleft()
    if not times:
        del _failures[ip_address]
    elif len(times) >= MAX_FAILURES:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many failed attempts from your network. Try again in 15 minutes.",
        )


def count(ip_address: str | None) -> None:
    if ip_address is None or not _is_countable(ip_address):
        return
    if ip_address not in _failures and len(_failures) >= MAX_ADDRESSES:
        _failures.pop(next(iter(_failures)))
    _failures.setdefault(ip_address, deque(maxlen=MAX_FAILURES)).append(now())
