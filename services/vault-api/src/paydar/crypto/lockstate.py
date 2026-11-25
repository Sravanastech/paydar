"""In-memory DEK holder with monotonic idle auto-lock and in-place zeroisation."""

from __future__ import annotations

import threading

from paydar_contracts.clock import Clock, SystemClock

from paydar.crypto.envelope import zeroise


class VaultLocked(Exception):
    """Raised when an operation requires an unlocked vault."""


class KeyHolder:
    """Holds the decrypted DEK in a mutable bytearray with idle expiration."""

    def __init__(self, clock: Clock | None = None, idle_lock_minutes: int = 15) -> None:
        if idle_lock_minutes <= 0:
            raise ValueError("idle_lock_minutes must be positive")
        self._clock = clock or SystemClock()
        self._idle_lock_seconds = float(idle_lock_minutes * 60)
        self._lock = threading.RLock()
        self._dek: bytearray | None = None
        self._vault_id: str | None = None
        self._last_activity: float | None = None

    def set(self, dek: bytearray, *, vault_id: str = "") -> None:
        """Store the active DEK (clearing any prior key) and start the idle timer."""
        with self._lock:
            self.clear()
            self._dek = dek
            self._vault_id = vault_id
            self._last_activity = self._clock.monotonic()

    def is_expired(self) -> bool:
        """Return True if no key is held or the idle timeout has elapsed."""
        with self._lock:
            if self._dek is None or self._last_activity is None:
                return True
            return (self._clock.monotonic() - self._last_activity) >= self._idle_lock_seconds

    def touch(self) -> None:
        """Refresh the idle timer; raise VaultLocked if locked or expired."""
        with self._lock:
            if self._dek is None or self.is_expired():
                self.clear()
                raise VaultLocked("vault is locked")
            self._last_activity = self._clock.monotonic()

    def get(self) -> bytearray:
        """Return the active DEK and refresh the idle timer; raise VaultLocked if unavailable."""
        with self._lock:
            if self._dek is None or self.is_expired():
                self.clear()
                raise VaultLocked("vault is locked")
            self._last_activity = self._clock.monotonic()
            return self._dek

    def clear(self) -> None:
        """Zeroise the DEK in place and clear lock state."""
        with self._lock:
            if self._dek is not None:
                zeroise(self._dek)
                self._dek = None
            self._vault_id = None
            self._last_activity = None

    @property
    def is_unlocked(self) -> bool:
        with self._lock:
            return self._dek is not None and not self.is_expired()

    @property
    def vault_id(self) -> str | None:
        with self._lock:
            if self.is_expired():
                return None
            return self._vault_id
