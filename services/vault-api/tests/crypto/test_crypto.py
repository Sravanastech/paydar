"""Tests for paydar.crypto (envelope, keyfile, throttle, lockstate) and paydar.logs."""

from __future__ import annotations

import json
import logging
import secrets
import stat
from pathlib import Path

import pytest
from paydar.crypto.envelope import (
    KEY_LEN,
    SALT_LEN,
    InvalidPassphrase,
    KdfParams,
    KeyfileError,
    RecoveryKeyInvalid,
    decrypt_bytes,
    derive_kek,
    encrypt_bytes,
    unwrap_dek,
    wrap_dek,
)
from paydar.crypto.keyfile import (
    create_keyfile,
    unlock_with_passphrase,
    unlock_with_recovery,
)
from paydar.crypto.lockstate import KeyHolder, VaultLocked
from paydar.crypto.throttle import UnlockThrottle, UnlockThrottled
from paydar.logs import ALLOWED_FIELDS, log_event
from paydar_contracts.clock import FakeClock


def test_argon2id_wrap_unwrap_and_aad_binding() -> None:
    salt = secrets.token_bytes(SALT_LEN)
    dek = bytearray(secrets.token_bytes(KEY_LEN))
    kek = derive_kek("correct-horse-battery", salt, KdfParams.TEST)
    wrong_kek = derive_kek("wrong-passphrase", salt, KdfParams.TEST)

    blob = wrap_dek(kek, dek, vault_id="V1", wrap_type="passphrase")
    recovered = unwrap_dek(kek, blob, vault_id="V1", wrap_type="passphrase")
    assert recovered == dek

    with pytest.raises(InvalidPassphrase):
        unwrap_dek(wrong_kek, blob, vault_id="V1", wrap_type="passphrase")

    # Wrong AAD (vault_id or wrap_type mismatch) must fail authentication
    with pytest.raises(InvalidPassphrase):
        unwrap_dek(kek, blob, vault_id="V2", wrap_type="passphrase")
    with pytest.raises(InvalidPassphrase):
        unwrap_dek(kek, blob, vault_id="V1", wrap_type="recovery")


def test_encrypt_decrypt_bytes_roundtrip_and_tamper() -> None:
    dek = secrets.token_bytes(KEY_LEN)
    aad = b"paydar-vault-db|v1|test"
    plaintext = b"sensitive ledger payload 12345"

    ct = encrypt_bytes(dek, plaintext, aad=aad)
    assert plaintext not in ct
    assert decrypt_bytes(dek, ct, aad=aad) == plaintext

    # Tampered ciphertext fails
    tampered = bytearray(ct)
    tampered[-1] ^= 0xFF
    with pytest.raises(InvalidPassphrase):
        decrypt_bytes(dek, bytes(tampered), aad=aad)

    # Wrong AAD fails
    with pytest.raises(InvalidPassphrase):
        decrypt_bytes(dek, ct, aad=b"other-aad")


def test_keyfile_create_unlock_passphrase_and_recovery(tmp_path: Path) -> None:
    kf_path = tmp_path / "vault.keyfile.json"
    created = create_keyfile(kf_path, "my-secret-passphrase", params=KdfParams.TEST)

    # Permissions must be 0600
    mode = stat.S_IMODE(kf_path.stat().st_mode)
    assert mode == 0o600

    # Format check on recovery key: 8 groups of 4 uppercase chars
    groups = created.recovery_key.split("-")
    assert len(groups) == 8
    assert all(len(g) == 4 and g.isupper() for g in groups)

    # JSON metadata structure
    raw = json.loads(kf_path.read_text(encoding="utf-8"))
    assert raw["format"] == "paydar-keyfile"
    assert raw["version"] == 1
    assert raw["vault_id"] == created.vault_id
    assert raw["kdf"]["alg"] == "argon2id"
    assert "passphrase_wrap" in raw
    assert "recovery_wrap" in raw

    # Passphrase unlock succeeds
    vid, dek = unlock_with_passphrase(kf_path, "my-secret-passphrase")
    assert vid == created.vault_id
    assert dek == created.dek

    # Wrong passphrase rejected
    with pytest.raises(InvalidPassphrase):
        unlock_with_passphrase(kf_path, "wrong-passphrase")

    # Recovery unlock succeeds (exact and case/hyphen-insensitive)
    r_vid, r_dek = unlock_with_recovery(kf_path, created.recovery_key)
    assert r_vid == created.vault_id
    assert r_dek == created.dek

    r_vid2, r_dek2 = unlock_with_recovery(kf_path, created.recovery_key.lower().replace("-", " "))
    assert r_vid2 == created.vault_id
    assert r_dek2 == created.dek

    # Wrong recovery key rejected
    bad_key = "AAAA-AAAA-AAAA-AAAA-AAAA-AAAA-AAAA-AAAA"
    if bad_key == created.recovery_key:
        bad_key = "BBBB-BBBB-BBBB-BBBB-BBBB-BBBB-BBBB-BBBB"
    with pytest.raises(RecoveryKeyInvalid):
        unlock_with_recovery(kf_path, bad_key)

    with pytest.raises(RecoveryKeyInvalid):
        unlock_with_recovery(kf_path, "too-short")

    with pytest.raises(KeyfileError):
        unlock_with_passphrase(tmp_path / "missing.json", "pw")


def test_throttle_schedule_cap_and_persistence(tmp_path: Path) -> None:
    state_path = tmp_path / "vault.state.json"
    clock = FakeClock()
    throttle = UnlockThrottle(state_path, clock=clock)

    # First 4 failures incur 0s delay (5 free attempts before lockout)
    for expected_failures in range(1, 5):
        throttle.check()
        delay = throttle.record_failure()
        assert delay == 0
        assert throttle.failures == expected_failures

    # 5th failure triggers 30s backoff; doubling schedule capped at 900s
    expected_delays = [30, 60, 120, 240, 480, 900, 900]
    for expected_delay in expected_delays:
        throttle.check()
        delay = throttle.record_failure()
        assert delay == expected_delay

        # Immediately checking raises UnlockThrottled
        with pytest.raises(UnlockThrottled) as exc_info:
            throttle.check()
        assert exc_info.value.retry_after_seconds == expected_delay

        # New instance reading persisted vault.state.json enforces the same lockout
        restarted = UnlockThrottle(state_path, clock=clock)
        with pytest.raises(UnlockThrottled) as restarted_exc:
            restarted.check()
        assert restarted_exc.value.retry_after_seconds == expected_delay

        # Advance clock past lockout window
        clock.advance(expected_delay)

    # Success resets failure count and returns prior failures
    prior = throttle.record_success()
    assert prior == 4 + len(expected_delays)
    assert throttle.failures == 0
    throttle.check()


def test_keyholder_idle_timeout_and_zeroisation() -> None:
    clock = FakeClock()
    holder = KeyHolder(clock=clock, idle_lock_minutes=15)

    assert holder.is_expired() is True
    with pytest.raises(VaultLocked):
        holder.get()

    dek = bytearray(b"\xab" * KEY_LEN)
    holder.set(dek, vault_id="V1")
    assert holder.is_unlocked is True
    assert holder.get() == bytearray(b"\xab" * KEY_LEN)

    # Advancing 10 minutes and touching extends the idle window
    clock.advance(600)
    holder.touch()
    assert holder.is_expired() is False

    # Advancing another 15 minutes expires and zeroises DEK in place
    clock.advance(900)
    assert holder.is_expired() is True
    with pytest.raises(VaultLocked):
        holder.get()
    assert dek == bytearray(KEY_LEN)


def test_log_event_allowlist_drops_sensitive_fields(caplog: pytest.LogCaptureFixture) -> None:
    logger = logging.getLogger("paydar.test.logs")
    clock = FakeClock()
    with caplog.at_level(logging.INFO, logger=logger.name):
        log_event(
            logger,
            "tx_imported",
            level="info",
            clock=clock,
            service="vault-api",
            request_id="req-123",
            entity_id="stmt-1",
            count=42,
            duration_ms=17,
            status="ok",
            # Sensitive / disallowed fields MUST be dropped
            description="WHOLE FOODS MARKET #102",
            amount=12345,
            account_number="4111-1111-1111-4242",
            **{"passphrase": "not-a-real-secret"},
        )

    assert len(caplog.records) == 1
    payload = json.loads(caplog.records[0].getMessage())
    assert set(payload.keys()).issubset(ALLOWED_FIELDS)
    assert payload["event"] == "tx_imported"
    assert payload["service"] == "vault-api"
    assert payload["count"] == 42
    assert "description" not in payload
    assert "amount" not in payload
    assert "passphrase" not in payload
    assert "account_number" not in payload
