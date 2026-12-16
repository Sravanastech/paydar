"""An account read as the wrong type can be corrected, within assets or within liabilities."""

from __future__ import annotations

from pathlib import Path

import pytest
from paydar.crypto.envelope import KdfParams
from paydar.ingest.accounts import AccountTypeChangeError, change_account_type, new_account_for
from paydar.store.repos import Repos
from paydar.store.vault import Vault
from paydar_contracts.folder import PaydarPaths

_PASS = "account-type-passphrase"  # noqa: S105


def _vault(tmp_path: Path) -> Vault:
    paths = PaydarPaths(tmp_path / "home")
    paths.ensure_layout()
    vault, _ = Vault.init_new(paths, _PASS, kdf=KdfParams(m_kib=8192, t=1, p=1))
    vault.unlock(_PASS)
    return vault


def test_a_checking_guess_becomes_brokerage_and_its_label_follows(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    try:
        with vault.write() as conn:
            repos = Repos(conn)
            acct = repos.create_account(
                new_account_for("Fidelity Checking ••••1234", "fidelity", "checking", "1234")
            )
            changed = change_account_type(repos, acct.account_id, "brokerage")
    finally:
        vault.lock()
    assert changed is not None
    assert (changed.account_type, changed.account_class) == ("brokerage", "asset")
    assert changed.display_label == "Fidelity Brokerage ••••1234"


def test_a_label_the_owner_chose_is_kept(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    try:
        with vault.write() as conn:
            repos = Repos(conn)
            acct = repos.create_account(new_account_for("My Roth", "fidelity", "checking", "1234"))
            changed = change_account_type(repos, acct.account_id, "retirement")
    finally:
        vault.lock()
    assert changed is not None
    assert (changed.account_type, changed.display_label) == ("retirement", "My Roth")


def test_moving_between_asset_and_liability_is_refused(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    try:
        with vault.write() as conn:
            repos = Repos(conn)
            acct = repos.create_account(new_account_for("Card", "chase", "credit_card", None))
            with pytest.raises(AccountTypeChangeError):
                change_account_type(repos, acct.account_id, "checking")
            assert change_account_type(repos, "missing", "checking") is None
            assert repos.get_account(acct.account_id).account_type == "credit_card"  # type: ignore[union-attr]
    finally:
        vault.lock()
