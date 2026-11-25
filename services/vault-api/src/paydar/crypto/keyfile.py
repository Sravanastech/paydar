"""Vault keyfile creation and passphrase / recovery-key unlocking."""

from __future__ import annotations

import base64
import binascii
import json
import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from paydar_contracts.ids import new_ulid

from paydar.crypto.envelope import (
    KEY_LEN,
    SALT_LEN,
    InvalidPassphrase,
    KdfParams,
    KeyfileError,
    RecoveryKeyInvalid,
    derive_kek,
    unwrap_dek,
    wrap_dek,
    zeroise,
)

KEYFILE_FORMAT = "paydar-keyfile"
KEYFILE_VERSION = 1
_RECOVERY_ENTROPY_BYTES = 20  # 160 bits -> 32 base32 chars -> 8 blocks of 4 uppercase chars
_RECOVERY_B32_LEN = 32
_GROUP_SIZE = 4


@dataclass(slots=True)
class CreatedKeyfile:
    """Result of initializing a new vault keyfile."""

    dek: bytearray
    recovery_key: str
    vault_id: str


def _format_recovery_key(raw: bytes) -> str:
    encoded = base64.b32encode(raw).decode("ascii")
    groups = [encoded[i : i + _GROUP_SIZE] for i in range(0, len(encoded), _GROUP_SIZE)]
    return "-".join(groups)


def _parse_recovery_key(recovery_key: str) -> bytes:
    cleaned = recovery_key.replace("-", "").replace(" ", "").strip().upper()
    if len(cleaned) != _RECOVERY_B32_LEN:
        raise RecoveryKeyInvalid("recovery key must contain 32 base32 characters")
    try:
        raw = base64.b32decode(cleaned.encode("ascii"), casefold=False)
    except (ValueError, binascii.Error) as exc:
        raise RecoveryKeyInvalid("invalid recovery key encoding") from exc
    if len(raw) != _RECOVERY_ENTROPY_BYTES:
        raise RecoveryKeyInvalid("invalid recovery key length")
    return raw


def _derive_recovery_kek(raw_recovery: bytes, salt: bytes, vault_id: str) -> bytearray:
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=KEY_LEN,
        salt=salt,
        info=f"paydar-recovery-kek|v1|{vault_id}".encode(),
    )
    return bytearray(hkdf.derive(raw_recovery))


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


def _read_keyfile(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise KeyfileError(f"keyfile not found: {path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise KeyfileError("failed to read or parse keyfile") from exc
    if not isinstance(raw, dict):
        raise KeyfileError("keyfile root must be a JSON object")
    if raw.get("format") != KEYFILE_FORMAT:
        raise KeyfileError("unsupported keyfile format")
    if raw.get("version") != KEYFILE_VERSION:
        raise KeyfileError("unsupported keyfile version")
    vault_id = raw.get("vault_id")
    if not isinstance(vault_id, str) or not vault_id:
        raise KeyfileError("missing vault_id in keyfile")
    return raw


def create_keyfile(
    path: Path,
    passphrase: str,
    *,
    params: KdfParams | None = None,
) -> CreatedKeyfile:
    """Create a new 0600 keyfile wrapping a fresh random 256-bit DEK."""
    kdf = params or KdfParams()
    vault_id = new_ulid()
    dek = bytearray(secrets.token_bytes(KEY_LEN))
    kdf_salt = secrets.token_bytes(SALT_LEN)

    kek = derive_kek(passphrase, kdf_salt, kdf)
    try:
        passphrase_wrap = wrap_dek(kek, dek, vault_id=vault_id, wrap_type="passphrase")
    finally:
        zeroise(kek)

    raw_recovery = secrets.token_bytes(_RECOVERY_ENTROPY_BYTES)
    recovery_key = _format_recovery_key(raw_recovery)
    recovery_salt = secrets.token_bytes(SALT_LEN)
    recovery_kek = _derive_recovery_kek(raw_recovery, recovery_salt, vault_id)
    try:
        recovery_wrap = wrap_dek(recovery_kek, dek, vault_id=vault_id, wrap_type="recovery")
    finally:
        zeroise(recovery_kek)
    recovery_wrap["kdf"] = "hkdf-sha256"
    recovery_wrap["salt"] = base64.b64encode(recovery_salt).decode("ascii")

    payload: dict[str, Any] = {
        "format": KEYFILE_FORMAT,
        "version": KEYFILE_VERSION,
        "vault_id": vault_id,
        "kdf": {
            "alg": "argon2id",
            **kdf.to_dict(),
            "salt": base64.b64encode(kdf_salt).decode("ascii"),
        },
        "passphrase_wrap": passphrase_wrap,
        "recovery_wrap": recovery_wrap,
    }
    encoded = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
    _atomic_write_0600(path, encoded)
    return CreatedKeyfile(dek=dek, recovery_key=recovery_key, vault_id=vault_id)


def unlock_with_passphrase(path: Path, passphrase: str) -> tuple[str, bytearray]:
    """Unwrap and return (vault_id, dek) using the user passphrase."""
    data = _read_keyfile(path)
    vault_id = str(data["vault_id"])

    kdf_obj = data.get("kdf")
    if not isinstance(kdf_obj, dict) or kdf_obj.get("alg") != "argon2id":
        raise KeyfileError("invalid or unsupported KDF block in keyfile")
    params = KdfParams.from_dict(kdf_obj)
    try:
        salt = base64.b64decode(str(kdf_obj["salt"]), validate=True)
    except (KeyError, ValueError, binascii.Error) as exc:
        raise KeyfileError("invalid salt in keyfile") from exc

    wrap_blob = data.get("passphrase_wrap")
    if not isinstance(wrap_blob, dict):
        raise KeyfileError("missing passphrase_wrap in keyfile")

    kek = derive_kek(passphrase, salt, params)
    try:
        dek = unwrap_dek(kek, wrap_blob, vault_id=vault_id, wrap_type="passphrase")
    finally:
        zeroise(kek)
    return vault_id, dek


def unlock_with_recovery(path: Path, recovery_key: str) -> tuple[str, bytearray]:
    """Unwrap and return (vault_id, dek) using the offline recovery key."""
    data = _read_keyfile(path)
    vault_id = str(data["vault_id"])

    wrap_blob = data.get("recovery_wrap")
    if not isinstance(wrap_blob, dict):
        raise KeyfileError("missing recovery_wrap in keyfile")
    try:
        salt = base64.b64decode(str(wrap_blob["salt"]), validate=True)
    except (KeyError, ValueError, binascii.Error) as exc:
        raise KeyfileError("invalid recovery salt in keyfile") from exc

    raw_recovery = _parse_recovery_key(recovery_key)
    recovery_kek = _derive_recovery_kek(raw_recovery, salt, vault_id)
    try:
        dek = unwrap_dek(recovery_kek, wrap_blob, vault_id=vault_id, wrap_type="recovery")
    except InvalidPassphrase as exc:
        raise RecoveryKeyInvalid("recovery key failed to unwrap vault DEK") from exc
    finally:
        zeroise(recovery_kek)
    return vault_id, dek
