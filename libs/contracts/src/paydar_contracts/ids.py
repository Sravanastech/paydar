"""Identifier generators (Crockford ULID and hex job ids)."""

from __future__ import annotations

import secrets
import uuid

from paydar_contracts.clock import Clock, SystemClock

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def _encode_base32(value: int, length: int) -> str:
    chars: list[str] = []
    for _ in range(length):
        chars.append(_CROCKFORD[value & 0x1F])
        value >>= 5
    return "".join(reversed(chars))


def new_ulid(clock: Clock | None = None) -> str:
    """Generate a 26-character Crockford Base32 ULID."""
    clk = clock or SystemClock()
    ts_ms = int(clk.now().timestamp() * 1000)
    rand_bits = secrets.randbits(80)
    return _encode_base32(ts_ms, 10) + _encode_base32(rand_bits, 16)


def new_job_id() -> str:
    """Generate a 32-character lowercase hex job identifier."""
    return uuid.uuid4().hex
