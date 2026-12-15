"""Recurring calendar and 30/90-day liquid cash-flow forecast in exact integer cents."""

from __future__ import annotations

import calendar
import datetime as _dt
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

from paydar.insights.goals import add_months
from paydar.insights.safe_to_spend import (
    _LIQUID_ACCOUNT_TYPES,
    _int_median,
    _within_variance,
    compute_safe_to_spend,
    detect_recurring_bills,
    estimate_next_payday,
)
from paydar.store.people import excluded_account_ids
from paydar.store.repos import (
    AccountRow,
    PayrollProfileRow,
    Repos,
    StatementRow,
    TransactionRow,
)
from paydar.store.vault import Vault

Cadence = Literal["weekly", "biweekly", "semimonthly", "monthly", "annual"]

FORECAST_HORIZONS = (30, 90)
DEFAULT_LOW_BALANCE_THRESHOLD_CENTS = 0
_DEFAULT_TRANSFER_CATEGORIES = frozenset({"internal_transfer"})
_WEEKLY = (6, 8)
_BIWEEKLY = (12, 14)
_SEMIMONTHLY = (15, 17)
_MONTHLY = (25, 35)
_ANNUAL = (350, 380)
_MIN_OCCURRENCES = 2
_SEMI_OFFSET = 15
_YEAR_DIGITS = 4
_MONTH_DIGITS = 2
_SEMI_MONTH_END_DAY = 28
_MONTHS_PER_YEAR = 12
_STEP_DAYS: dict[str, int] = {"weekly": 7, "biweekly": 14}
_MONTH_STEPS: dict[str, int] = {"monthly": 1, "annual": _MONTHS_PER_YEAR}
_MAX_STEPS = 100_000
_PAYROLL_CADENCES: dict[str, Cadence] = {
    "weekly": "weekly",
    "biweekly": "biweekly",
    "semimonthly": "semimonthly",
    "monthly": "monthly",
}


@dataclass(frozen=True, slots=True)
class RecurringSeries:
    """A recurring bill or payday with its cadence and anchor occurrence."""

    kind: str
    key: str
    cadence: Cadence
    amount_cents: int
    anchor_date: date
    next_date: date
    category_id: str


@dataclass(frozen=True, slots=True)
class ForecastEvent:
    """One projected bill (negative cents) or payday (positive cents) on a date."""

    date: _dt.date
    kind: str
    label: str
    amount_cents: int
    cadence: str
    category_id: str


@dataclass(frozen=True, slots=True)
class ForecastDay:
    """Projected end-of-day liquid balance."""

    date: _dt.date
    balance_cents: int
    inflow_cents: int
    outflow_cents: int


@dataclass(frozen=True, slots=True)
class Forecast:
    """Daily projected liquid balance over a horizon, with the first low-balance day."""

    as_of: date
    days: int
    start_balance_cents: int
    low_balance_threshold_cents: int
    first_below_threshold: date | None
    min_balance_cents: int
    daily: tuple[ForecastDay, ...]
    events: tuple[ForecastEvent, ...]
    start_balance_notes: tuple[str, ...] = ()


def classify_cadence(cadence_days: int) -> Cadence | None:
    """Map a median gap in days to a named cadence, or None when irregular."""
    bands: tuple[tuple[tuple[int, int], Cadence], ...] = (
        (_WEEKLY, "weekly"),
        (_BIWEEKLY, "biweekly"),
        (_SEMIMONTHLY, "semimonthly"),
        (_MONTHLY, "monthly"),
        (_ANNUAL, "annual"),
    )
    for (low, high), name in bands:
        if low <= cadence_days <= high:
            return name
    return None


def _semimonthly_days(anchor: date) -> tuple[int, int | None]:
    """Return (first day, second day or None for month end) of a semimonthly pair."""
    day = anchor.day
    if day >= _SEMI_MONTH_END_DAY:
        return _SEMI_OFFSET, None
    if day > _SEMI_OFFSET:
        return day - _SEMI_OFFSET, day
    second = day + _SEMI_OFFSET
    return day, (None if second >= _SEMI_MONTH_END_DAY else second)


def _occurrences(cadence: str, anchor: date) -> Iterator[date]:
    """Yield the anchor and every later occurrence (unbounded; callers stop)."""
    if cadence in _STEP_DAYS:
        step = timedelta(days=_STEP_DAYS[cadence])
        current = anchor
        while True:
            yield current
            current = current + step
    if cadence in _MONTH_STEPS:
        months = _MONTH_STEPS[cadence]
        k = 0
        while True:
            yield add_months(anchor, k * months)
            k += 1
    first, second = _semimonthly_days(anchor)
    month_start = anchor.replace(day=1)
    while True:
        last = calendar.monthrange(month_start.year, month_start.month)[1]
        for day in (min(first, last), last if second is None else min(second, last)):
            candidate = month_start.replace(day=day)
            if candidate >= anchor:
                yield candidate
        month_start = add_months(month_start, 1)


def project_dates(series: RecurringSeries, start: date, end: date) -> list[date]:
    """Occurrences of ``series`` (from its anchor onward) within [start, end]."""
    found: list[date] = []
    for steps, occurrence in enumerate(_occurrences(series.cadence, series.anchor_date)):
        if occurrence > end or steps > _MAX_STEPS:
            break
        if occurrence >= start:
            found.append(occurrence)
    return found


def _next_after(cadence: Cadence, anchor: date, as_of: date) -> date:
    for steps, occurrence in enumerate(_occurrences(cadence, anchor)):
        if occurrence > as_of or steps > _MAX_STEPS:
            return occurrence
    return anchor  # pragma: no cover - the generator is unbounded


def is_internal_transfer(tx: TransactionRow, transfer_category_ids: frozenset[str]) -> bool:
    """True for transfers between own accounts (never income or spend)."""
    return (
        tx.direction == "transfer"
        or tx.transfer_status == "matched"
        or tx.category_id in transfer_category_ids
    )


def _outflow_groups(
    transactions: Sequence[TransactionRow],
) -> dict[str, list[tuple[date, int, str]]]:
    grouped: dict[str, list[tuple[date, int, str]]] = {}
    for tx in transactions:
        if tx.status != "posted" or tx.direction != "outflow":
            continue
        merchant = tx.normalized_merchant.strip().upper()
        if not merchant or tx.amount_cents == 0:
            continue
        grouped.setdefault(merchant, []).append(
            (date.fromisoformat(tx.post_date), abs(tx.amount_cents), tx.category_id)
        )
    for entries in grouped.values():
        entries.sort(key=lambda item: item[0])
    return grouped


def detect_recurring_series(
    transactions: Sequence[TransactionRow],
    *,
    as_of: date,
    transfer_category_ids: frozenset[str] = _DEFAULT_TRANSFER_CATEGORIES,
) -> tuple[RecurringSeries, ...]:
    """Recurring bills: the existing 12-35 day detector plus weekly and annual series."""
    txs = [t for t in transactions if not is_internal_transfer(t, transfer_category_ids)]
    grouped = _outflow_groups(txs)
    found: list[RecurringSeries] = []

    for bill in detect_recurring_bills(txs, as_of=as_of):
        cadence = classify_cadence(bill.cadence_days)
        if cadence is None:
            continue
        anchor = grouped[bill.merchant][-1][0]
        found.append(
            RecurringSeries(
                kind="bill",
                key=bill.merchant,
                cadence=cadence,
                amount_cents=bill.expected_cents,
                anchor_date=anchor,
                next_date=_next_after(cadence, anchor, as_of),
                category_id=bill.category_id,
            )
        )

    seen = {s.key for s in found}
    for merchant, entries in grouped.items():
        if merchant in seen or len(entries) < _MIN_OCCURRENCES:
            continue
        amounts = [amt for _, amt, _ in entries]
        gaps = [(entries[i][0] - entries[i - 1][0]).days for i in range(1, len(entries))]
        positive = [g for g in gaps if g > 0]
        if not positive or not _within_variance(amounts):
            continue
        cadence = classify_cadence(_int_median(positive))
        if cadence not in {"weekly", "annual"}:
            continue
        anchor = entries[-1][0]
        found.append(
            RecurringSeries(
                kind="bill",
                key=merchant,
                cadence=cadence,
                amount_cents=_int_median(amounts),
                anchor_date=anchor,
                next_date=_next_after(cadence, anchor, as_of),
                category_id=entries[-1][2],
            )
        )

    found.sort(key=lambda s: (s.next_date, s.key))
    return tuple(found)


def _net_paycheck_cents(profile: PayrollProfileRow) -> int:
    deductions = (
        profile.pre_tax_401k_cents
        + profile.pre_tax_hsa_cents
        + profile.pre_tax_other_cents
        + profile.taxes_withheld_cents
    )
    return max(0, profile.gross_pay_cents - deductions)


def detect_payday_series(
    transactions: Sequence[TransactionRow],
    *,
    as_of: date,
    payroll: PayrollProfileRow | None,
    checking_account_ids: frozenset[str],
) -> RecurringSeries | None:
    """Payday from the existing payday detector; the payroll profile sets cadence and net pay."""
    estimate = estimate_next_payday(
        transactions, as_of=as_of, checking_account_ids=checking_account_ids
    )
    cadence: Cadence | None
    if payroll is not None:
        cadence = _PAYROLL_CADENCES.get(payroll.cadence)
        amount = _net_paycheck_cents(payroll)
    elif estimate.source == "detected":
        cadence = classify_cadence(estimate.cadence_days)
        amount = estimate.expected_paycheck_cents
    else:
        return None
    if cadence is None or amount <= 0:
        return None
    return RecurringSeries(
        kind="payday",
        key="PAYDAY",
        cadence=cadence,
        amount_cents=amount,
        anchor_date=estimate.next_payday,
        next_date=estimate.next_payday,
        category_id="income_paycheck",
    )


def _liquid_accounts(accounts: Sequence[AccountRow]) -> list[AccountRow]:
    return [
        a
        for a in accounts
        if a.is_active
        and a.include_in_sts
        and a.account_class == "asset"
        and a.account_type in _LIQUID_ACCOUNT_TYPES
    ]


def _all_series(
    accounts: Sequence[AccountRow],
    transactions: Sequence[TransactionRow],
    payroll: PayrollProfileRow | None,
    as_of: date,
    transfer_category_ids: frozenset[str],
) -> list[RecurringSeries]:
    liquid = _liquid_accounts(accounts)
    liquid_ids = {a.account_id for a in liquid}
    checking_ids = frozenset(a.account_id for a in liquid if a.account_type == "checking")
    txs = [
        t
        for t in transactions
        if t.account_id in liquid_ids and not is_internal_transfer(t, transfer_category_ids)
    ]
    series = list(
        detect_recurring_series(txs, as_of=as_of, transfer_category_ids=transfer_category_ids)
    )
    payday = detect_payday_series(
        txs, as_of=as_of, payroll=payroll, checking_account_ids=checking_ids
    )
    if payday is not None:
        series.append(payday)
    return series


def _events(series: Sequence[RecurringSeries], start: date, end: date) -> tuple[ForecastEvent, ...]:
    events = [
        ForecastEvent(
            date=on,
            kind=s.kind,
            label=s.key,
            amount_cents=s.amount_cents if s.kind == "payday" else -s.amount_cents,
            cadence=s.cadence,
            category_id=s.category_id,
        )
        for s in series
        for on in project_dates(s, start, end)
    ]
    events.sort(key=lambda e: (e.date, e.kind, e.label))
    return tuple(events)


def build_forecast(  # noqa: PLR0913
    *,
    accounts: Sequence[AccountRow],
    statements: Sequence[StatementRow],
    transactions: Sequence[TransactionRow],
    payroll: PayrollProfileRow | None,
    as_of: date,
    days: int,
    threshold_cents: int = DEFAULT_LOW_BALANCE_THRESHOLD_CENTS,
    transfer_category_ids: frozenset[str] = _DEFAULT_TRANSFER_CATEGORIES,
) -> Forecast:
    """Project the daily liquid balance for ``days`` days after ``as_of``."""
    start = compute_safe_to_spend(
        accounts=accounts, statements=statements, transactions=(), as_of=as_of
    )
    start_balance = start.liquid_balance_cents
    series = _all_series(accounts, transactions, payroll, as_of, transfer_category_ids)
    events = _events(series, as_of + timedelta(days=1), as_of + timedelta(days=days))

    by_day: dict[date, list[ForecastEvent]] = {}
    for event in events:
        by_day.setdefault(event.date, []).append(event)

    balance = start_balance
    first_below: date | None = None
    min_balance = start_balance
    daily: list[ForecastDay] = []
    for offset in range(1, days + 1):
        on = as_of + timedelta(days=offset)
        todays = by_day.get(on, [])
        inflow = sum(e.amount_cents for e in todays if e.amount_cents > 0)
        outflow = -sum(e.amount_cents for e in todays if e.amount_cents < 0)
        balance += inflow - outflow
        min_balance = min(min_balance, balance)
        if first_below is None and balance < threshold_cents:
            first_below = on
        daily.append(
            ForecastDay(date=on, balance_cents=balance, inflow_cents=inflow, outflow_cents=outflow)
        )

    return Forecast(
        as_of=as_of,
        days=days,
        start_balance_cents=start_balance,
        low_balance_threshold_cents=threshold_cents,
        first_below_threshold=first_below,
        min_balance_cents=min_balance,
        daily=tuple(daily),
        events=events,
        start_balance_notes=start.provisional_reasons,
    )


def parse_month(month: str) -> tuple[date, date]:
    """Parse ``YYYY-MM`` into inclusive first/last day bounds (ValueError when invalid)."""
    year_str, sep, month_str = month.partition("-")
    if not sep or len(year_str) != _YEAR_DIGITS or len(month_str) != _MONTH_DIGITS:
        raise ValueError("month must be YYYY-MM")
    first = date(int(year_str), int(month_str), 1)
    last = calendar.monthrange(first.year, first.month)[1]
    return first, first.replace(day=last)


def build_calendar(  # noqa: PLR0913
    *,
    accounts: Sequence[AccountRow],
    transactions: Sequence[TransactionRow],
    payroll: PayrollProfileRow | None,
    as_of: date,
    month: str,
    transfer_category_ids: frozenset[str] = _DEFAULT_TRANSFER_CATEGORIES,
) -> tuple[ForecastEvent, ...]:
    """Recurring bills and paydays falling in ``month`` (YYYY-MM), sorted by date."""
    first, last = parse_month(month)
    series = _all_series(accounts, transactions, payroll, as_of, transfer_category_ids)
    return _events(series, first, last)


@dataclass(frozen=True, slots=True)
class _Inputs:
    accounts: list[AccountRow]
    statements: list[StatementRow]
    transactions: list[TransactionRow]
    payroll: PayrollProfileRow | None
    transfer_ids: frozenset[str]
    threshold_cents: int


def _load(vault: Vault) -> _Inputs:
    with vault.read() as conn:
        repos = Repos(conn)
        excluded = excluded_account_ids(repos)
        accounts = [
            a for a in repos.list_accounts(active_only=True) if a.account_id not in excluded
        ]
        statements = [s for s in repos.list_statements() if s.account_id not in excluded]
        transactions = [t for t in repos.list_transactions() if t.account_id not in excluded]
        payroll = repos.get_payroll_profile()
        transfer_ids = (
            frozenset(
                c.category_id
                for c in repos.list_categories(active_only=False)
                if c.group_key == "transfer"
            )
            | _DEFAULT_TRANSFER_CATEGORIES
        )
        rule = repos.get_alert_rule("low_balance")
    threshold = (
        rule.threshold_cents
        if rule is not None and rule.threshold_cents is not None
        else DEFAULT_LOW_BALANCE_THRESHOLD_CENTS
    )
    return _Inputs(accounts, statements, transactions, payroll, transfer_ids, threshold)


def compute_forecast(vault: Vault, *, today: date, days: int) -> Forecast:
    """Vault-backed forecast; the low-balance threshold comes from alert_rules."""
    data = _load(vault)
    return build_forecast(
        accounts=data.accounts,
        statements=data.statements,
        transactions=data.transactions,
        payroll=data.payroll,
        as_of=today,
        days=days,
        threshold_cents=data.threshold_cents,
        transfer_category_ids=data.transfer_ids,
    )


def compute_calendar(vault: Vault, *, today: date, month: str) -> tuple[ForecastEvent, ...]:
    """Vault-backed recurring calendar for one month."""
    data = _load(vault)
    return build_calendar(
        accounts=data.accounts,
        transactions=data.transactions,
        payroll=data.payroll,
        as_of=today,
        month=month,
        transfer_category_ids=data.transfer_ids,
    )
