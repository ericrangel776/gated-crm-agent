"""ULIDs and timestamps, with no dependency.

A ULID is 48 bits of Unix milliseconds then 80 random bits, written as 26 Crockford
base32 characters. Sorting ULIDs as strings sorts them by creation time.
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime

CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_MAX_MS = (1 << 48) - 1
_MAX_RAND = (1 << 80) - 1


def new_ulid(now: datetime | None = None, rand: int | None = None) -> str:
    """Return a new ULID for `now` (default: current UTC time)."""
    moment = datetime.now(UTC) if now is None else now
    if moment.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    ms = int(moment.timestamp() * 1000)
    if not 0 <= ms <= _MAX_MS:
        raise ValueError("timestamp out of ULID range")
    bits = secrets.randbits(80) if rand is None else rand
    if not 0 <= bits <= _MAX_RAND:
        raise ValueError("rand must fit in 80 bits")
    value = (ms << 80) | bits
    chars = []
    for _ in range(26):
        chars.append(CROCKFORD[value & 31])
        value >>= 5
    return "".join(reversed(chars))


def utc_iso(dt: datetime) -> str:
    """ISO-8601 UTC with milliseconds and a Z suffix: 2026-12-21T15:04:05.123Z."""
    if dt.tzinfo is None:
        raise ValueError("dt must be timezone-aware")
    utc = dt.astimezone(UTC)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond // 1000:03d}Z"
