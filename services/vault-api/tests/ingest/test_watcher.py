"""The Inbox watcher scans only new files that have settled, and only while unlocked."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from paydar.api.http import create_app
from paydar.crypto.envelope import KdfParams
from paydar.ingest.watcher import InboxWatcher
from paydar_contracts.folder import PaydarPaths

_OFX = Path(__file__).resolve().parents[4] / "fixtures/synthetic/synthbank/checking/2026-07.ofx"
_PASS = "watcher-passphrase"  # noqa: S105 - test fixture


def test_scans_once_a_new_file_settles(tmp_path: Path) -> None:
    inbox = tmp_path / "Inbox"
    inbox.mkdir()
    unlocked = [True]
    scans: list[int] = []
    watcher = InboxWatcher(
        inbox, interval_s=1, ready=lambda: unlocked[0], scan=lambda: scans.append(1)
    )
    assert watcher.tick() is False  # empty Inbox
    (inbox / "a.ofx").write_bytes(b"one")
    assert watcher.tick() is False  # just arrived: wait one tick
    assert watcher.tick() is True  # unchanged since: scan
    assert watcher.tick() is False  # nothing new
    (inbox / "a.ofx").write_bytes(b"one, still writing")
    assert watcher.tick() is False
    (inbox / "a.ofx.part").write_bytes(b"ignored download")
    assert watcher.tick() is True  # the grown file settled; the .part file never counts
    unlocked[0] = False
    (inbox / "b.ofx").write_bytes(b"two")
    assert watcher.tick() is False
    assert watcher.tick() is False  # locked: never scans
    assert len(scans) == 2


def test_app_watcher_imports_while_unlocked(tmp_path: Path) -> None:
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    app = create_app(paths, kdf=KdfParams.TEST, watch_seconds=1)
    watcher = app.state.inbox_watcher
    client = TestClient(app, base_url="http://127.0.0.1")
    client.post("/api/v1/init", json={"passphrase": _PASS})
    client.post("/api/v1/unlock", json={"passphrase": _PASS})
    (paths.inbox / "synthbank-2026-07.ofx").write_bytes(_OFX.read_bytes())
    assert watcher.tick() is False
    assert watcher.tick() is True
    assert client.get("/api/v1/dashboard?period=all").json()["files_count"] == 1


def test_no_watcher_unless_asked(tmp_path: Path) -> None:
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    assert getattr(create_app(paths, kdf=KdfParams.TEST).state, "inbox_watcher", None) is None


def test_a_file_that_lands_during_a_scan_is_scanned_next(tmp_path: Path) -> None:
    inbox = tmp_path / "Inbox"
    inbox.mkdir()
    scans: list[list[str]] = []

    def scan() -> None:
        scans.append(sorted(p.name for p in inbox.iterdir()))
        if len(scans) == 1:
            (inbox / "b.ofx").write_bytes(b"arrived mid-scan")

    watcher = InboxWatcher(inbox, interval_s=1, ready=lambda: True, scan=scan)
    (inbox / "a.ofx").write_bytes(b"one")
    for _ in range(4):
        watcher.tick()
    assert scans == [["a.ofx"], ["a.ofx", "b.ofx"]]


def test_a_failing_scan_is_not_retried_until_the_inbox_changes(tmp_path: Path) -> None:
    inbox = tmp_path / "Inbox"
    inbox.mkdir()
    calls: list[int] = []

    def scan() -> None:
        calls.append(1)
        raise RuntimeError("parser crashed")

    watcher = InboxWatcher(inbox, interval_s=1, ready=lambda: True, scan=scan)
    (inbox / "a.ofx").write_bytes(b"one")
    for _ in range(5):
        try:
            watcher.tick()
        except RuntimeError:
            pass
    assert calls == [1]
