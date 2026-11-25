"""Structured JSON logging with strict field allowlist (no PII/financial data in logs)."""

from __future__ import annotations

import json
import logging
from typing import Any

from paydar_contracts.clock import Clock, SystemClock, utc_ts

ALLOWED_FIELDS: frozenset[str] = frozenset(
    {
        "ts",
        "level",
        "service",
        "event",
        "request_id",
        "entity_id",
        "count",
        "duration_ms",
        "status",
        "error_code",
    }
)

_LEVEL_MAP: dict[str, int] = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warning": logging.WARNING,
    "warn": logging.WARNING,
    "error": logging.ERROR,
    "critical": logging.CRITICAL,
}


def log_event(
    logger: logging.Logger,
    event: str,
    *,
    level: str = "info",
    clock: Clock | None = None,
    **fields: Any,
) -> None:
    """Emit a single JSON log line containing ONLY allowlisted fields.

    Any extra or sensitive field (e.g. description, amount, passphrase) is dropped.
    """
    norm_level = level.lower()
    level_no = _LEVEL_MAP.get(norm_level, logging.INFO)
    clk = clock or SystemClock()

    record: dict[str, Any] = {
        "ts": utc_ts(clk.now()),
        "level": norm_level,
        "event": event,
    }
    for key, value in fields.items():
        if key in ALLOWED_FIELDS and value is not None:
            record[key] = value

    # Ensure core fields cannot be overwritten by caller kwargs
    record["event"] = event
    record["level"] = norm_level
    if "ts" not in record:
        record["ts"] = utc_ts(clk.now())

    logger.log(level_no, json.dumps(record, separators=(",", ":"), sort_keys=True))
