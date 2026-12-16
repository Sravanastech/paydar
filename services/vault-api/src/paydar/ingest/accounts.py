"""Account resolution and account-class mapping for statement ingestion."""

from __future__ import annotations

from collections.abc import Sequence
from typing import cast

from paydar_contracts.parse import AccountHint, AccountType

from paydar.store.repos import AccountRow, NewAccount, Repos

_LIABILITY_TYPES: frozenset[str] = frozenset({"credit_card", "loan", "mortgage"})


def account_class_for_type(account_type: str) -> str:
    """Return ``'liability'`` for credit_card/loan/mortgage, else ``'asset'``."""
    return "liability" if account_type in _LIABILITY_TYPES else "asset"


def new_account_for(
    display_label: str, institution_key: str, account_type: str, last4: str | None
) -> NewAccount:
    """A NewAccount with class and safe-to-spend inclusion worked out from the type."""
    acct_class = account_class_for_type(account_type)
    return NewAccount(
        display_label=display_label,
        institution_key=institution_key,
        account_class=acct_class,
        account_type=account_type,
        last4=last4,
        include_in_sts=acct_class == "asset",
    )


def build_display_label(hint: AccountHint) -> str:
    """Build a clean human-readable display label from an AccountHint."""
    inst = hint.institution_key.replace("_", " ").title()
    acct_type = hint.account_type.replace("_", " ").title()
    if hint.last4:
        return f"{inst} {acct_type} ••••{hint.last4}"
    return f"{inst} {acct_type}"


GENERIC_INSTITUTION = "pdf_generic"


def can_auto_create(hint: AccountHint, accounts: Sequence[AccountRow]) -> bool:
    """Whether an unmatched hint is specific enough to create a new account from.

    Not when the type is a parser guess, and not when the card/account number is missing
    while that bank already has accounts of this type (it could be any of them).
    """
    if hint.type_source == "default":
        return False
    if hint.last4 is None:
        return not any(
            acct.is_active
            and acct.institution_key == hint.institution_key
            and acct.account_type == hint.account_type
            for acct in accounts
        )
    return True


def _match_guessed_type(
    hint: AccountHint, active: list[AccountRow]
) -> tuple[bool, AccountRow | None]:
    """Rules 0 and 0b for a guessed type; ``(False, None)`` falls through to the rest."""
    acct_class = account_class_for_type(hint.account_type)
    if hint.last4 is not None:
        by_number = [
            acct
            for acct in active
            if acct.institution_key == hint.institution_key
            and acct.last4 == hint.last4
            and acct.account_class == acct_class
        ]
        return (True, by_number[0]) if len(by_number) == 1 else (False, None)
    same_bank = [
        acct
        for acct in active
        if acct.institution_key == hint.institution_key
        and hint.institution_key != GENERIC_INSTITUTION
        and acct.account_class == acct_class
    ]
    return True, same_bank[0] if len(same_bank) == 1 else None


def _match_by_number(hint: AccountHint, active: list[AccountRow]) -> AccountRow | None:
    """Rules 2 and 2b: a printed number, by type, else on the same side at the same bank."""
    by_last4 = [
        acct
        for acct in active
        if acct.account_type == hint.account_type and acct.last4 == hint.last4
    ]
    if by_last4:
        return by_last4[0] if len(by_last4) == 1 else None
    # The owner may have corrected the type: same bank, same number, same side.
    acct_class = account_class_for_type(hint.account_type)
    corrected = [
        acct
        for acct in active
        if acct.institution_key == hint.institution_key
        and acct.last4 == hint.last4
        and acct.account_class == acct_class
    ]
    return corrected[0] if len(corrected) == 1 else None


def resolve_account(hint: AccountHint, accounts: Sequence[AccountRow]) -> AccountRow | None:
    """Resolve an AccountHint to a unique active AccountRow.

    Resolution order:
    0) If the type is only a parser guess (``type_source == "default"``) and ``last4`` is
       ``None``: the unique active account of the same class (asset or liability) at that
       known institution, so the owner's earlier choice is remembered without ever putting a
       bank statement into a card or loan. Never for ``pdf_generic``, which lumps
       unrelated unknown banks together.
    0b) If the type is a guess but ``last4`` is printed: the unique active account at that
       institution with that ``last4`` and the same class, whatever its type.
    1) Exact ``(institution_key, account_type, last4)`` among active accounts.
    2) If ``hint.last4`` is present: unique active ``(account_type, last4)``
       across institutions.
    2b) If ``hint.last4`` is present and no account has that type: the unique active
       account at that institution with that ``last4`` and the same class (a type the
       owner corrected).
    3) If ``hint.last4`` is ``None``: unique active ``(institution_key, account_type)``.
    4) Otherwise ``None``.
    """
    active = [acct for acct in accounts if acct.is_active]

    if hint.type_source == "default":
        decided, acct = _match_guessed_type(hint, active)
        if decided:
            return acct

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
        return _match_by_number(hint, active)

    by_inst_type = [
        acct
        for acct in active
        if acct.institution_key == hint.institution_key and acct.account_type == hint.account_type
    ]
    if len(by_inst_type) == 1:
        return by_inst_type[0]
    return None


class AccountTypeChangeError(ValueError):
    """The new type would move an account between assets and liabilities."""


def change_account_type(repos: Repos, account_id: str, account_type: str) -> AccountRow | None:
    """Correct an account's type; None when there is no such account.

    Only within its class: a statement's balances were read with an asset's or a liability's
    sign, so moving across needs a re-import, not a relabel. A label Paydar built from the
    old type follows the new one; a label the owner chose is kept.
    """
    acct = repos.get_account(account_id)
    if acct is None:
        return None
    if account_class_for_type(account_type) != acct.account_class:
        msg = "An account cannot move between assets and liabilities; re-import it instead."
        raise AccountTypeChangeError(msg)
    old_label = build_display_label(
        AccountHint(
            institution_key=acct.institution_key,
            account_type=cast("AccountType", acct.account_type),
            last4=acct.last4,
        )
    )
    label = None
    if acct.display_label == old_label:
        label = build_display_label(
            AccountHint(
                institution_key=acct.institution_key,
                account_type=cast("AccountType", account_type),
                last4=acct.last4,
            )
        )
    return repos.update_account(account_id, account_type=account_type, display_label=label)
