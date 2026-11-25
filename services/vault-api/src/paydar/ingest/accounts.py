"""Account resolution and account-class mapping for statement ingestion."""

from __future__ import annotations

from collections.abc import Sequence

from paydar_contracts.parse import AccountHint

from paydar.store.repos import AccountRow

_LIABILITY_TYPES: frozenset[str] = frozenset({"credit_card", "loan", "mortgage"})


def account_class_for_type(account_type: str) -> str:
    """Return ``'liability'`` for credit_card/loan/mortgage, else ``'asset'``."""
    return "liability" if account_type in _LIABILITY_TYPES else "asset"


def build_display_label(hint: AccountHint) -> str:
    """Build a clean human-readable display label from an AccountHint."""
    inst = hint.institution_key.replace("_", " ").title()
    acct_type = hint.account_type.replace("_", " ").title()
    if hint.last4:
        return f"{inst} {acct_type} ••••{hint.last4}"
    return f"{inst} {acct_type}"


def resolve_account(hint: AccountHint, accounts: Sequence[AccountRow]) -> AccountRow | None:
    """Resolve an AccountHint to a unique active AccountRow.

    Resolution order:
    1) Exact ``(institution_key, account_type, last4)`` among active accounts.
    2) If ``hint.last4`` is present: unique active ``(account_type, last4)``
       across institutions.
    3) If ``hint.last4`` is ``None``: unique active ``(institution_key, account_type)``.
    4) Otherwise ``None``.
    """
    active = [acct for acct in accounts if acct.is_active]

    exact = [
        acct
        for acct in active
        if acct.institution_key == hint.institution_key
        and acct.account_type == hint.account_type
        and acct.last4 == hint.last4
    ]
    if len(exact) == 1:
        return exact[0]

    if hint.last4 is not None:
        by_last4 = [
            acct
            for acct in active
            if acct.account_type == hint.account_type and acct.last4 == hint.last4
        ]
        if len(by_last4) == 1:
            return by_last4[0]
        return None

    by_inst_type = [
        acct
        for acct in active
        if acct.institution_key == hint.institution_key and acct.account_type == hint.account_type
    ]
    if len(by_inst_type) == 1:
        return by_inst_type[0]
    return None
