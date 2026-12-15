"""Watch the Inbox and scan it once new files have finished arriving.

Polling (no extra dependency): each tick lists the Inbox's statement files with size and
change time. A scan runs only when that list differs from the last scanned one and has
not changed since the previous tick, so a file still being written is never read half-done.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path

from paydar.ingest.absorb import statement_files
from paydar.logs import log_event

_LOG = logging.getLogger("paydar.watcher")

Signature = frozenset[tuple[str, int, int]]


def inbox_signature(inbox: Path) -> Signature:
    """Every statement file in the Inbox as (relative path, size, change time)."""
    if not inbox.exists():
        return frozenset()
    out = set()
    for path in statement_files(inbox):
        try:
            st = path.stat()
        except OSError:
            continue
        out.add((str(path.relative_to(inbox)), st.st_size, st.st_mtime_ns))
    return frozenset(out)


class InboxWatcher:
    """Calls ``scan`` when the Inbox settled on something new; ``ready`` gates every tick."""

    def __init__(
        self,
        inbox: Path,
        *,
        interval_s: float,
        ready: Callable[[], bool],
        scan: Callable[[], object],
    ) -> None:
        self._inbox = inbox
        self._interval_s = interval_s
        self._ready = ready
        self._scan = scan
        self._previous: Signature | None = None
        self._scanned: Signature = frozenset()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def tick(self) -> bool:
        """One poll; True when it ran a scan."""
        if not self._ready():
            self._previous = None
            return False
        current = inbox_signature(self._inbox)
        settled = current == self._previous
        self._previous = current
        if not settled or not current or current == self._scanned:
            return False
        # Remember the Inbox as it was before the scan: a file that lands mid-scan still
        # differs next tick, and a scan that fails waits for the Inbox to change.
        self._scanned = current
        self._scan()
        return True

    def _run(self) -> None:
        while not self._stop.wait(self._interval_s):
            try:
                self.tick()
            except Exception:
                # No traceback: messages from deep in an import can quote statement text.
                log_event(_LOG, "inbox_watch_failed", level="error")

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="paydar-inbox-watcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self._interval_s + 1)
