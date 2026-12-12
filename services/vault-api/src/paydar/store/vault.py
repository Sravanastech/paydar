"""Encrypted SQLite/SQLCipher vault lifecycle, migrations, and hash-chained audit log."""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import logging
import os
import secrets
import sqlite3
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from paydar_contracts.categories import SEED_CATEGORIES
from paydar_contracts.clock import Clock, SystemClock, utc_ts
from paydar_contracts.folder import PaydarPaths
from paydar_contracts.ids import new_ulid
from paydar_contracts.parse import UnlockReport

from paydar.crypto.envelope import (
    InvalidPassphrase,
    KdfParams,
    decrypt_bytes,
    encrypt_bytes,
    zeroise,
)
from paydar.crypto.keyfile import (
    create_keyfile,
    unlock_with_passphrase,
    unlock_with_recovery,
)
from paydar.crypto.lockstate import KeyHolder, VaultLocked
from paydar.crypto.throttle import UnlockThrottle
from paydar.logs import log_event

_LOGGER = logging.getLogger("paydar.vault")
_MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
GENESIS_HASH = "0" * 64


def _db_aad(vault_id: str) -> bytes:
    return f"paydar-vault-db|v1|{vault_id}".encode()


def _atomic_write_0600(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".{path.name}.{secrets.token_hex(6)}.tmp"
    fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _has_sqlcipher() -> bool:
    return importlib.util.find_spec("sqlcipher3") is not None


def _open_sqlcipher_connection(db_path: Path, dek: bytearray) -> Any:
    sqlcipher = importlib.import_module("sqlcipher3")
    conn = sqlcipher.connect(str(db_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    hex_key = bytes(dek).hex()
    conn.execute(f"PRAGMA key = \"x'{hex_key}'\";")
    conn.execute("PRAGMA cipher_compatibility = 4;")
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def _open_memory_connection(serialized: bytes | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    if serialized is not None:
        conn.deserialize(serialized)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def _discover_migrations() -> list[tuple[int, Path]]:
    found: list[tuple[int, Path]] = []
    if not _MIGRATIONS_DIR.exists():
        return found
    for path in sorted(_MIGRATIONS_DIR.glob("*.sql")):
        prefix = path.name.split("_", 1)[0]
        if prefix.isdigit():
            found.append((int(prefix), path))
    found.sort(key=lambda item: item[0])
    return found


def _apply_migrations(conn: sqlite3.Connection, clock: Clock) -> list[int]:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    applied_rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
    applied_versions = {int(row[0]) for row in applied_rows}
    newly_applied: list[int] = []

    for version, sql_path in _discover_migrations():
        if version in applied_versions:
            continue
        sql_text = sql_path.read_text(encoding="utf-8")
        conn.executescript(sql_text)
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (version, utc_ts(clock.now())),
        )
        newly_applied.append(version)

    return newly_applied


def _seed_categories(conn: sqlite3.Connection) -> None:
    conn.executemany(
        """
        INSERT OR IGNORE INTO categories (
            category_id, name, parent_id, is_container, group_key, sort_order, is_active
        ) VALUES (?, ?, ?, ?, ?, ?, 1)
        """,
        [
            (
                cat.category_id,
                cat.name,
                cat.parent_id,
                1 if cat.is_container else 0,
                cat.group_key,
                cat.sort_order,
            )
            for cat in SEED_CATEGORIES
        ],
    )


def _seed_self_person(conn: sqlite3.Connection, clock: Clock) -> None:
    """Ensure exactly one ``relationship='self'`` person exists (idempotent)."""
    existing = conn.execute("SELECT 1 FROM people WHERE relationship = 'self'").fetchone()
    if existing is not None:
        return
    conn.execute(
        "INSERT INTO people (person_id, display_name, relationship, include_in_totals, created_at)"
        " VALUES (?, 'Me', 'self', 1, ?)",
        (new_ulid(clock), utc_ts(clock.now())),
    )


def _compute_audit_hash(
    *,
    prev_hash: str,
    ts: str,
    event_type: str,
    subject_id: str | None,
    payload_json: str,
) -> str:
    material = f"{prev_hash}|{ts}|{event_type}|{subject_id or ''}|{payload_json}".encode()
    return hashlib.sha256(material).hexdigest()


def _append_audit_row(
    conn: sqlite3.Connection,
    clock: Clock,
    event_type: str,
    *,
    subject_id: str | None = None,
    payload: Mapping[str, Any] | None = None,
) -> str:
    row = conn.execute("SELECT entry_hash FROM audit_events ORDER BY seq DESC LIMIT 1").fetchone()
    prev_hash = str(row[0]) if row is not None else GENESIS_HASH
    ts = utc_ts(clock.now())
    payload_json = json.dumps(payload or {}, sort_keys=True, separators=(",", ":"))
    entry_hash = _compute_audit_hash(
        prev_hash=prev_hash,
        ts=ts,
        event_type=event_type,
        subject_id=subject_id,
        payload_json=payload_json,
    )
    conn.execute(
        """
        INSERT INTO audit_events (ts, event_type, subject_id, payload_json, prev_hash, entry_hash)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (ts, event_type, subject_id, payload_json, prev_hash, entry_hash),
    )
    return entry_hash


class Vault:
    """Encrypted SQLite vault supporting native AES-256-GCM at-rest and optional SQLCipher."""

    def __init__(
        self,
        paths: PaydarPaths,
        *,
        clock: Clock | None = None,
        idle_lock_minutes: int = 15,
        use_sqlcipher: bool | None = None,
    ) -> None:
        self._paths = paths
        self._clock: Clock = clock or SystemClock()
        self._keys = KeyHolder(clock=self._clock, idle_lock_minutes=idle_lock_minutes)
        self._throttle = UnlockThrottle(paths.state_path, clock=self._clock)
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        if use_sqlcipher is None:
            self._use_sqlcipher = _has_sqlcipher() and not paths.enc_db_path.exists()
        else:
            self._use_sqlcipher = use_sqlcipher and _has_sqlcipher()

    @property
    def paths(self) -> PaydarPaths:
        return self._paths

    @classmethod
    def init_new(
        cls,
        paths: PaydarPaths,
        passphrase: str,
        *,
        kdf: KdfParams | None = None,
        clock: Clock | None = None,
        idle_lock_minutes: int = 15,
    ) -> tuple[Vault, str]:
        """Initialize a brand-new encrypted vault, seed categories, and return locked Vault + recovery key."""
        paths.ensure_layout()
        if paths.keyfile_path.exists() or paths.enc_db_path.exists() or paths.db_path.exists():
            raise FileExistsError(f"vault already exists in {paths.vault_dir}")

        clk: Clock = clock or SystemClock()
        created = create_keyfile(paths.keyfile_path, passphrase, params=kdf or KdfParams())
        use_sqlcipher = _has_sqlcipher()
        conn: sqlite3.Connection | None = None
        try:
            if use_sqlcipher:
                conn = _open_sqlcipher_connection(paths.db_path, created.dek)
            else:
                conn = _open_memory_connection()

            _apply_migrations(conn, clk)
            _seed_categories(conn)
            _seed_self_person(conn, clk)
            _append_audit_row(
                conn,
                clk,
                "vault_init",
                subject_id=created.vault_id,
                payload={"backend": "sqlcipher" if use_sqlcipher else "aes256gcm"},
            )
            conn.commit()

            if not use_sqlcipher:
                raw_db = conn.serialize()
                encrypted = encrypt_bytes(created.dek, raw_db, aad=_db_aad(created.vault_id))
                _atomic_write_0600(paths.enc_db_path, encrypted)
        finally:
            if conn is not None:
                conn.close()
            zeroise(created.dek)

        log_event(_LOGGER, "vault_initialized", clock=clk, entity_id=created.vault_id, status="ok")
        vault = cls(
            paths,
            clock=clk,
            idle_lock_minutes=idle_lock_minutes,
            use_sqlcipher=use_sqlcipher,
        )
        return vault, created.recovery_key

    @classmethod
    def open(
        cls,
        paths: PaydarPaths,
        *,
        clock: Clock | None = None,
        idle_lock_minutes: int = 15,
    ) -> Vault:
        """Open an existing vault in the locked state."""
        if not paths.keyfile_path.exists():
            raise FileNotFoundError(f"vault keyfile not found: {paths.keyfile_path}")
        use_sqlcipher = (
            _has_sqlcipher() and paths.db_path.exists() and not paths.enc_db_path.exists()
        )
        return cls(
            paths,
            clock=clock,
            idle_lock_minutes=idle_lock_minutes,
            use_sqlcipher=use_sqlcipher,
        )

    def _persist_locked(self, conn: sqlite3.Connection, dek: bytearray, vault_id: str) -> None:
        if self._use_sqlcipher:
            return
        raw_db = conn.serialize()
        encrypted = encrypt_bytes(dek, raw_db, aad=_db_aad(vault_id))
        _atomic_write_0600(self._paths.enc_db_path, encrypted)

    def _finish_unlock(self, vault_id: str, dek: bytearray, failures_before: int) -> UnlockReport:
        conn: sqlite3.Connection | None = None
        try:
            if self._use_sqlcipher:
                conn = _open_sqlcipher_connection(self._paths.db_path, dek)
            else:
                ciphertext = self._paths.enc_db_path.read_bytes()
                plaintext = decrypt_bytes(dek, ciphertext, aad=_db_aad(vault_id))
                conn = _open_memory_connection(plaintext)

            integrity_row = conn.execute("PRAGMA integrity_check;").fetchone()
            integrity_ok = integrity_row is not None and str(integrity_row[0]).lower() == "ok"
            migrations_applied = _apply_migrations(conn, self._clock)
            _seed_categories(conn)
            _seed_self_person(conn, self._clock)

            self._conn = conn
            self._keys.set(dek, vault_id=vault_id)
            chain_ok, _ = self.verify_chain()

            _append_audit_row(
                conn,
                self._clock,
                "unlock",
                subject_id=vault_id,
                payload={"failures_before": failures_before},
            )
            conn.commit()
            self._persist_locked(conn, dek, vault_id)
        except Exception:
            if conn is not None:
                conn.close()
            self._conn = None
            self._keys.clear()
            zeroise(dek)
            raise

        log_event(_LOGGER, "vault_unlocked", clock=self._clock, entity_id=vault_id, status="ok")
        return UnlockReport(
            failures_before=failures_before,
            migrations_applied=migrations_applied,
            chain_ok=chain_ok,
            integrity_ok=integrity_ok,
        )

    def unlock(self, passphrase: str) -> UnlockReport:
        """Unlock the vault using the user passphrase (with persistent throttle)."""
        with self._lock:
            self._throttle.check()
            try:
                vault_id, dek = unlock_with_passphrase(self._paths.keyfile_path, passphrase)
            except InvalidPassphrase:
                self._throttle.record_failure()
                log_event(
                    _LOGGER,
                    "vault_unlock_failed",
                    level="warning",
                    clock=self._clock,
                    error_code="invalid_passphrase",
                )
                raise
            failures_before = self._throttle.record_success()
            return self._finish_unlock(vault_id, dek, failures_before)

    def unlock_with_recovery(self, recovery_key: str) -> UnlockReport:
        """Unlock the vault using the offline recovery key."""
        with self._lock:
            self._throttle.check()
            vault_id, dek = unlock_with_recovery(self._paths.keyfile_path, recovery_key)
            failures_before = self._throttle.record_success()
            return self._finish_unlock(vault_id, dek, failures_before)

    def lock(self) -> None:
        """Persist if active, close the DB connection, and zeroise the in-memory DEK."""
        with self._lock:
            if self._conn is not None:
                try:
                    if self._keys.is_unlocked and self._keys.vault_id:
                        self._conn.commit()
                        self._persist_locked(self._conn, self._keys.get(), self._keys.vault_id)
                finally:
                    self._conn.close()
                    self._conn = None
            self._keys.clear()

    @property
    def is_unlocked(self) -> bool:
        with self._lock:
            if self._conn is None:
                return False
            if self._keys.is_expired():
                self.lock()
                return False
            return True

    def _require_conn(self) -> tuple[sqlite3.Connection, bytearray, str]:
        if self._conn is None:
            raise VaultLocked("vault is locked")
        try:
            dek = self._keys.get()
        except VaultLocked:
            self._conn.close()
            self._conn = None
            raise
        vault_id = self._keys.vault_id or ""
        return self._conn, dek, vault_id

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        """Yield a read connection while holding the vault lock."""
        with self._lock:
            conn, _, _ = self._require_conn()
            yield conn

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        """Yield a write connection; commit and atomically encrypt to disk on exit."""
        with self._lock:
            conn, dek, vault_id = self._require_conn()
            try:
                yield conn
                conn.commit()
                self._persist_locked(conn, dek, vault_id)
            except Exception:
                conn.rollback()
                raise

    def append_audit(
        self,
        conn: sqlite3.Connection,
        event_type: str,
        *,
        subject_id: str | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> str:
        """Append a hash-chained audit event within an open write transaction."""
        return _append_audit_row(
            conn,
            self._clock,
            event_type,
            subject_id=subject_id,
            payload=payload,
        )

    def verify_chain(self) -> tuple[bool, int | None]:
        """Verify the SHA-256 hash chain across all audit_events rows."""
        with self._lock:
            conn, _, _ = self._require_conn()
            rows = conn.execute(
                """
                SELECT seq, ts, event_type, subject_id, payload_json, prev_hash, entry_hash
                FROM audit_events
                ORDER BY seq ASC
                """
            ).fetchall()
            expected_prev = GENESIS_HASH
            for row in rows:
                seq = int(row["seq"])
                if str(row["prev_hash"]) != expected_prev:
                    return False, seq
                recomputed = _compute_audit_hash(
                    prev_hash=expected_prev,
                    ts=str(row["ts"]),
                    event_type=str(row["event_type"]),
                    subject_id=str(row["subject_id"]) if row["subject_id"] is not None else None,
                    payload_json=str(row["payload_json"]),
                )
                if recomputed != str(row["entry_hash"]):
                    return False, seq
                expected_prev = recomputed
            return True, None
