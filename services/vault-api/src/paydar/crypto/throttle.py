"""Persistent exponential backoff throttle for failed vault unlock attempts."""

from __future__ import annotations

import json
import math
import os
import secrets
from datetime import timedelta
from pathlib import Path
from typing import Any

from paydar_contracts.clock import Clock, SystemClock, parse_ts, utc_ts

FREE_FAILURES = 5
BASE_BACKOFF_SECONDS = 30
MAX_BACKOFF_SECONDS = 900


class UnlockThrottled(Exception):
    """Raised when an unlock attempt occurs during an active backoff window."""

    def __init__(self, retry_after_seconds: int) -> None:
        self.retry_after_seconds = retry_after_seconds
        super().__init__(f"unlock throttled; retry after {retry_after_seconds} seconds")


class UnlockThrottle:
    """Tracks failed unlock attempts in vault.state.json with exponential backoff.

    Schedule:
      - First 5 failures: 0s delay (failures 1..4) and on the 5th failure (n=5) backoff
        begins at min(900, 30 * 2**(n - 5)) = 30s, then 60s, 120s, 240s, 480s, capped at 900s.
    """

    def __init__(self, state_path: Path, clock: Clock | None = None) -> None:
        self._state_path = state_path
        self._clock = clock or SystemClock()

    def _load(self) -> tuple[int, str | None]:
        if not self._state_path.exists():
            return 0, None
        try:
            raw = json.loads(self._state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return 0, None
        if not isinstance(raw, dict):
            return 0, None
        failures = int(raw.get("failures", 0))
        locked_until = raw.get("locked_until")
        if locked_until is not None and not isinstance(locked_until, str):
            locked_until = None
        return max(0, failures), locked_until

    def _save(self, failures: int, locked_until: str | None) -> None:
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {
            "failures": failures,
            "locked_until": locked_until,
        }
        data = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
        tmp_path = self._state_path.parent / f".{self._state_path.name}.{secrets.token_hex(6)}.tmp"
        fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, self._state_path)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise

    @property
    def failures(self) -> int:
        count, _ = self._load()
        return count

    def check(self) -> None:
        """Raise UnlockThrottled if the vault is currently in a backoff window."""
        _, locked_until_str = self._load()
        if not locked_until_str:
            return
        locked_until = parse_ts(locked_until_str)
        now = self._clock.now()
        if locked_until > now:
            remaining = math.ceil((locked_until - now).total_seconds())
            raise UnlockThrottled(max(1, remaining))

    def record_failure(self) -> int:
        """Record a failed unlock attempt and return the backoff delay in seconds."""
        failures, _ = self._load()
        n = failures + 1
        if n < FREE_FAILURES:
            delay = 0
            locked_until: str | None = None
        else:
            delay = min(MAX_BACKOFF_SECONDS, BASE_BACKOFF_SECONDS * (2 ** (n - FREE_FAILURES)))
            locked_until = utc_ts(self._clock.now() + timedelta(seconds=delay))
        self._save(n, locked_until)
        return delay

    def record_success(self) -> int:
        """Reset failure state after a successful unlock; return prior failure count."""
        failures, _ = self._load()
        self._save(0, None)
        return failures
