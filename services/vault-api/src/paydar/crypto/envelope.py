"""Argon2id KEK derivation, AES-256-GCM DEK wrapping, and authenticated byte encryption."""

from __future__ import annotations

import base64
import binascii
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, ClassVar

from argon2.low_level import Type, hash_secret_raw
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

KEY_LEN = 32
NONCE_LEN = 12
SALT_LEN = 16
GCM_TAG_LEN = 16


class CryptoError(Exception):
    """Base exception for Paydar cryptographic operations."""


class InvalidPassphrase(CryptoError):
    """Raised when passphrase unwrapping or authenticated decryption fails."""


class KeyfileError(CryptoError):
    """Raised when a vault keyfile is missing, malformed, or unsupported."""


class RecoveryKeyInvalid(CryptoError):
    """Raised when a recovery key is malformed or fails to unwrap the DEK."""


@dataclass(frozen=True, slots=True)
class KdfParams:
    """Argon2id parameters (memory in KiB, iterations, parallelism)."""

    m_kib: int = 262_144
    t: int = 3
    p: int = 1

    LITE: ClassVar[KdfParams]
    TEST: ClassVar[KdfParams]

    def to_dict(self) -> dict[str, int]:
        return {"m_kib": self.m_kib, "t": self.t, "p": self.p}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> KdfParams:
        try:
            m_kib = int(data["m_kib"])
            t = int(data["t"])
            p = int(data["p"])
        except (KeyError, TypeError, ValueError) as exc:
            raise KeyfileError("invalid kdf parameters in keyfile") from exc
        if m_kib <= 0 or t <= 0 or p <= 0:
            raise KeyfileError("kdf parameters must be positive integers")
        return cls(m_kib=m_kib, t=t, p=p)


KdfParams.LITE = KdfParams(65_536, 3, 1)
KdfParams.TEST = KdfParams(64, 1, 1)


def zeroise(buf: bytearray) -> None:
    """Overwrite a mutable bytearray with zero bytes in place."""
    for idx in range(len(buf)):
        buf[idx] = 0


def derive_kek(passphrase: str, salt: bytes, params: KdfParams) -> bytearray:
    """Derive a 256-bit key-encryption key using Argon2id."""
    if len(salt) < SALT_LEN:
        raise KeyfileError("salt must be at least 16 bytes")
    raw = hash_secret_raw(
        secret=passphrase.encode("utf-8"),
        salt=salt,
        time_cost=params.t,
        memory_cost=params.m_kib,
        parallelism=params.p,
        hash_len=KEY_LEN,
        type=Type.ID,
    )
    return bytearray(raw)


def _wrap_aad(vault_id: str, wrap_type: str) -> bytes:
    return f"paydar-dek-wrap|v1|{vault_id}|{wrap_type}".encode()


def wrap_dek(
    kek: bytes | bytearray,
    dek: bytes | bytearray,
    *,
    vault_id: str,
    wrap_type: str,
) -> dict[str, str]:
    """Wrap a 32-byte DEK with a 32-byte KEK using AES-256-GCM."""
    if len(kek) != KEY_LEN:
        raise CryptoError("KEK must be 32 bytes")
    if len(dek) != KEY_LEN:
        raise CryptoError("DEK must be 32 bytes")

    nonce = secrets.token_bytes(NONCE_LEN)
    aad = _wrap_aad(vault_id, wrap_type)
    ct = AESGCM(bytes(kek)).encrypt(nonce, bytes(dek), aad)
    return {
        "alg": "AES-256-GCM",
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ciphertext": base64.b64encode(ct).decode("ascii"),
    }


def unwrap_dek(
    kek: bytes | bytearray,
    blob: Mapping[str, str],
    *,
    vault_id: str,
    wrap_type: str,
) -> bytearray:
    """Unwrap a 32-byte DEK using AES-256-GCM; raises InvalidPassphrase on auth failure."""
    if len(kek) != KEY_LEN:
        raise CryptoError("KEK must be 32 bytes")
    try:
        nonce = base64.b64decode(blob["nonce"], validate=True)
        ct = base64.b64decode(blob["ciphertext"], validate=True)
    except (KeyError, ValueError, binascii.Error) as exc:
        raise KeyfileError("malformed DEK wrap blob") from exc

    if len(nonce) != NONCE_LEN or len(ct) < GCM_TAG_LEN:
        raise KeyfileError("invalid nonce or ciphertext length in wrap blob")

    aad = _wrap_aad(vault_id, wrap_type)
    try:
        raw = AESGCM(bytes(kek)).decrypt(nonce, ct, aad)
    except InvalidTag as exc:
        raise InvalidPassphrase("invalid passphrase or corrupted key wrap") from exc
    return bytearray(raw)


def encrypt_bytes(dek: bytes | bytearray, plaintext: bytes, *, aad: bytes) -> bytes:
    """Encrypt arbitrary bytes with AES-256-GCM (12-byte random nonce prefix + ciphertext + tag)."""
    if len(dek) != KEY_LEN:
        raise CryptoError("DEK must be 32 bytes")
    nonce = secrets.token_bytes(NONCE_LEN)
    ct = AESGCM(bytes(dek)).encrypt(nonce, plaintext, aad)
    return nonce + ct


def decrypt_bytes(dek: bytes | bytearray, ciphertext: bytes, *, aad: bytes) -> bytes:
    """Decrypt bytes produced by encrypt_bytes; raises InvalidPassphrase on authentication failure."""
    if len(dek) != KEY_LEN:
        raise CryptoError("DEK must be 32 bytes")
    if len(ciphertext) < NONCE_LEN + GCM_TAG_LEN:
        raise CryptoError("ciphertext too short")
    nonce = ciphertext[:NONCE_LEN]
    body = ciphertext[NONCE_LEN:]
    try:
        return AESGCM(bytes(dek)).decrypt(nonce, body, aad)
    except InvalidTag as exc:
        raise InvalidPassphrase("ciphertext authentication failed") from exc
