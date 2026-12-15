"""Generic natural-language ledger query engine: semantic domain rollups, time filters, and merchant totals."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Literal

from paydar.advisor.transactions import TransactionView

_CENTS_PER_DOLLAR = 100
_MIN_TOKEN_LEN = 3
_MAX_MATCHED_ROWS = 25
_TOP_MERCHANTS_LIMIT = 12
_DAYS_30 = 30
_DAYS_7 = 7
_DAYS_90 = 90
_DECEMBER = 12

_MONTH_NAMES: dict[str, int] = {
    "january": 1,
    "jan": 1,
    "february": 2,
    "feb": 2,
    "march": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "may": 5,
    "june": 6,
    "jun": 6,
    "july": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sept": 9,
    "sep": 9,
    "october": 10,
    "oct": 10,
    "november": 11,
    "nov": 11,
    "december": 12,
    "dec": 12,
}

_STOPWORDS = frozenset(
    {
        "what",
        "were",
        "was",
        "are",
        "is",
        "my",
        "the",
        "for",
        "how",
        "much",
        "many",
        "did",
        "does",
        "spend",
        "spent",
        "spending",
        "pay",
        "paid",
        "paying",
        "cost",
        "costs",
        "transactions",
        "transaction",
        "purchases",
        "purchase",
        "charges",
        "charge",
        "expenses",
        "expense",
        "last",
        "recent",
        "latest",
        "show",
        "list",
        "give",
        "tell",
        "about",
        "this",
        "that",
        "those",
        "these",
        "from",
        "with",
        "have",
        "been",
        "total",
        "grand",
        "all",
        "any",
        "every",
        "everything",
        "include",
        "including",
        "belongs",
        "belong",
        "category",
        "categories",
        "when",
        "say",
        "month",
        "year",
        "days",
        "week",
        "time",
        "where",
        "most",
        "which",
        "money",
        "dollars",
    }
)


@dataclass(frozen=True, slots=True)
class SemanticDomain:
    """Natural-language financial topic mapping to taxonomy categories and cross-category merchant keywords."""

    name: str
    triggers: frozenset[str]
    category_ids: frozenset[str]
    merchant_keywords: frozenset[str] = frozenset()
    specific: bool = False


SEMANTIC_DOMAINS: tuple[SemanticDomain, ...] = (
    SemanticDomain(
        name="Coffee & Cafes",
        triggers=frozenset(
            {
                "coffee",
                "cafe",
                "cafes",
                "latte",
                "espresso",
                "cappuccino",
                "matcha",
                "boba",
                "starbucks",
                "dunkin",
                "peets",
                "blue bottle",
                "philz",
                "dutch bros",
            }
        ),
        category_ids=frozenset({"coffee_bars"}),
        merchant_keywords=frozenset(
            {
                "starbucks",
                "dunkin",
                "peet",
                "blue bottle",
                "philz",
                "dutch bros",
                "tim hortons",
                "caribou",
                "coffee",
                "cafe",
                "espresso",
                "roaster",
                "boba",
                "kung fu tea",
                "gong cha",
            }
        ),
        specific=True,
    ),
    SemanticDomain(
        name="Eating Out",
        triggers=frozenset(
            {
                "eat out",
                "eating out",
                "dining out",
                "bought outside",
                "outside",
                "takeout",
                "take-out",
                "ready to eat",
                "restaurant",
                "restaurants",
                "fast food",
            }
        ),
        category_ids=frozenset({"restaurants_dining", "food_delivery", "coffee_bars"}),
        specific=True,
    ),
    SemanticDomain(
        name="Food & Dining",
        triggers=frozenset(
            {
                "food",
                "eat",
                "eating",
                "meal",
                "meals",
                "dining",
                "delivery",
                "drink",
                "drinks",
                "groceries",
                "grocery",
                "lunch",
                "dinner",
                "breakfast",
                "snack",
                "snacks",
                "bar",
                "bars",
            }
        ),
        category_ids=frozenset({"groceries", "restaurants_dining", "food_delivery", "coffee_bars"}),
    ),
    SemanticDomain(
        name="Housing & Home",
        triggers=frozenset(
            {
                "housing",
                "rent",
                "mortgage",
                "hoa",
                "home",
                "apartment",
                "utilities",
                "utility",
                "electric",
                "water",
                "internet",
                "phone",
                "wifi",
            }
        ),
        category_ids=frozenset(
            {
                "housing_rent",
                "housing_hoa",
                "home_improvement",
                "utilities_bills",
                "internet_phone",
                "sub_smart_home",
            }
        ),
    ),
    SemanticDomain(
        name="Travel & Transportation",
        triggers=frozenset(
            {
                "travel",
                "flight",
                "flights",
                "airline",
                "hotel",
                "lodging",
                "uber",
                "lyft",
                "taxi",
                "rideshare",
                "gas",
                "fuel",
                "ev",
                "charging",
                "parking",
                "transit",
                "toll",
                "tolls",
                "car",
                "auto",
                "vehicle",
                "commute",
            }
        ),
        category_ids=frozenset(
            {
                "travel_flights_lodging",
                "travel_rideshare_taxi",
                "travel_fuel",
                "travel_parking_transit",
                "travel_ev_charging",
                "auto_loan_payment",
                "auto_maintenance",
                "auto_tolls",
            }
        ),
    ),
    SemanticDomain(
        name="Shopping & Lifestyle",
        triggers=frozenset(
            {
                "shopping",
                "shop",
                "clothes",
                "clothing",
                "apparel",
                "electronics",
                "hardware",
                "personal care",
                "gift",
                "gifts",
                "donation",
                "donations",
                "retail",
            }
        ),
        category_ids=frozenset(
            {
                "shopping_lifestyle",
                "clothing_apparel",
                "electronics_tech",
                "personal_care",
                "gifts_donations",
            }
        ),
    ),
    SemanticDomain(
        name="Subscriptions & Tech",
        triggers=frozenset(
            {
                "subscription",
                "subscriptions",
                "software",
                "cloud",
                "membership",
                "memberships",
                "streaming",
                "news",
                "media",
                "saas",
            }
        ),
        category_ids=frozenset(
            {
                "sub_ai_tools",
                "sub_software_cloud",
                "sub_memberships",
                "sub_news_media",
                "sub_smart_home",
                "ent_streaming",
            }
        ),
    ),
    SemanticDomain(
        name="Entertainment",
        triggers=frozenset(
            {
                "entertainment",
                "movie",
                "movies",
                "event",
                "events",
                "concert",
                "concerts",
                "game",
                "games",
                "gaming",
                "leisure",
            }
        ),
        category_ids=frozenset({"ent_streaming", "ent_movies_events", "ent_games"}),
    ),
    SemanticDomain(
        name="Health & Wellness",
        triggers=frozenset(
            {
                "health",
                "healthcare",
                "medical",
                "doctor",
                "pharmacy",
                "dental",
                "vision",
                "gym",
                "fitness",
                "wellness",
            }
        ),
        category_ids=frozenset({"healthcare", "fitness_wellness"}),
    ),
    SemanticDomain(
        name="P2P & Remittances",
        triggers=frozenset(
            {
                "zelle",
                "venmo",
                "cashapp",
                "paypal",
                "p2p",
                "remittance",
                "remittances",
                "international",
                "xoom",
            }
        ),
        category_ids=frozenset(
            {
                "p2p_zelle",
                "p2p_venmo",
                "p2p_cashapp_paypal",
                "p2p_remittances",
                "p2p_reimbursement",
            }
        ),
    ),
    SemanticDomain(
        name="Debt & Fees",
        triggers=frozenset(
            {
                "debt",
                "loan",
                "loans",
                "bnpl",
                "student loan",
                "interest",
                "fee",
                "fees",
            }
        ),
        category_ids=frozenset(
            {
                "fees_interest",
                "loans_debt_payment",
                "bnpl_installments",
                "student_loans",
                "auto_loan_payment",
            }
        ),
    ),
    SemanticDomain(
        name="Investments & Savings",
        triggers=frozenset(
            {
                "invest",
                "investment",
                "investments",
                "crypto",
                "401k",
                "brokerage",
                "dividend",
                "dividends",
            }
        ),
        category_ids=frozenset({"inv_contributions", "inv_crypto", "inv_dividends_interest"}),
    ),
)


@dataclass(frozen=True, slots=True)
class NaturalQueryMatch:
    """Structured result of matching a natural-language question against ledger transactions."""

    label: str
    period_label: str
    transactions: tuple[TransactionView, ...]
    total_spent_cents: int
    total_inflow_cents: int
    net_cents: int
    category_breakdown: tuple[tuple[str, int, int], ...]  # (category_name, count, spent_cents)


def format_usd(cents: int) -> str:
    """Format exact integer cents as a USD string without floating-point arithmetic."""
    sign = "-" if cents < 0 else ""
    mag = abs(cents)
    dollars = mag // _CENTS_PER_DOLLAR
    rem = mag % _CENTS_PER_DOLLAR
    return f"{sign}${dollars:,}.{rem:02d}"


def _parse_iso_date(value: str) -> date | None:
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


_MIN_STEM_IES_LEN = 4
_MIN_STEM_S_LEN = 3


def _stem_token(token: str) -> str:
    if len(token) > _MIN_STEM_IES_LEN and token.endswith("ies"):
        return f"{token[:-3]}y"
    if (
        len(token) > _MIN_STEM_IES_LEN
        and token.endswith("es")
        and token[-3] in {"s", "x", "z", "h"}
    ):
        return token[:-2]
    if len(token) > _MIN_STEM_S_LEN and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def _resolve_month_prefix(q: str, dates: Sequence[date], latest_date: date) -> str | None:
    ym_match = re.search(r"\b(20\d{2}-\d{2})\b", q)
    if ym_match:
        return ym_match.group(1)

    for name, month_num in _MONTH_NAMES.items():
        m = re.search(rf"\b{re.escape(name)}(?:\s+(20\d{{2}}))?\b", q)
        if m:
            year_str = m.group(1)
            if year_str:
                return f"{year_str}-{month_num:02d}"
            matching_years = sorted(
                {d.year for d in dates if d.month == month_num},
                reverse=True,
            )
            target_year = matching_years[0] if matching_years else latest_date.year
            return f"{target_year}-{month_num:02d}"
    return None


def _resolve_relative_period(
    q: str,
    latest_date: date,
) -> tuple[str, str, bool] | None:
    """Return (label, value, is_prefix) for relative date phrases, or None."""
    result: tuple[str, str, bool] | None = None
    if "this month" in q:
        prefix = f"{latest_date.year}-{latest_date.month:02d}"
        result = (f"this month ({prefix})", prefix, True)
    elif "last month" in q or "previous month" in q:
        prev_year = latest_date.year - 1 if latest_date.month == 1 else latest_date.year
        prev_month = _DECEMBER if latest_date.month == 1 else latest_date.month - 1
        prefix = f"{prev_year}-{prev_month:02d}"
        result = (f"last month ({prefix})", prefix, True)
    elif "last 7 days" in q or "past 7 days" in q or "this week" in q:
        result = ("last 7 days", (latest_date - timedelta(days=_DAYS_7)).isoformat(), False)
    elif "last 30 days" in q or "past 30 days" in q:
        result = ("last 30 days", (latest_date - timedelta(days=_DAYS_30)).isoformat(), False)
    elif "last 90 days" in q or "past 90 days" in q or "last 3 months" in q:
        result = ("last 90 days", (latest_date - timedelta(days=_DAYS_90)).isoformat(), False)
    elif "this year" in q or "ytd" in q or "year to date" in q:
        result = (f"{latest_date.year}", f"{latest_date.year}-", True)
    else:
        year_match = re.search(r"\bin\s+(20\d{2})\b", q)
        if year_match:
            yr = year_match.group(1)
            result = (yr, f"{yr}-", True)
    return result


def extract_period_filter(
    question: str,
    all_txs: Sequence[TransactionView],
) -> tuple[str, list[TransactionView]]:
    """Extract an optional natural-language date filter (e.g., 'October', '2026-10', 'last 30 days')."""
    if not all_txs:
        return "all time", []

    q = question.lower()
    dates = [d for tx in all_txs if (d := _parse_iso_date(tx.tx_date)) is not None]
    latest_date = max(dates) if dates else date.today()

    month_prefix = _resolve_month_prefix(q, dates, latest_date)
    if month_prefix is not None:
        return month_prefix, [tx for tx in all_txs if tx.tx_date.startswith(month_prefix)]

    rel = _resolve_relative_period(q, latest_date)
    if rel is not None:
        label, value, is_prefix = rel
        if is_prefix:
            return label, [tx for tx in all_txs if tx.tx_date.startswith(value)]
        return label, [tx for tx in all_txs if tx.tx_date >= value]

    return "all time", list(all_txs)


def _match_domains(q_lower: str, words: set[str]) -> list[SemanticDomain]:
    matched: list[SemanticDomain] = []
    stemmed_words = {_stem_token(w) for w in words}
    for domain in SEMANTIC_DOMAINS:
        hit = False
        for trig in domain.triggers:
            if " " in trig:
                if trig in q_lower:
                    hit = True
                    break
            elif trig in words or _stem_token(trig) in stemmed_words:
                hit = True
                break
        if hit:
            matched.append(domain)

    # If a specific domain (e.g. Eating Out or Coffee & Cafes) matched alongside Food & Dining,
    # prefer the specific domain unless the user explicitly asked for "food" or "groceries".
    specific_hits = [d for d in matched if d.specific]
    if (
        specific_hits
        and "food" not in words
        and "groceries" not in words
        and "grocery" not in words
    ):
        return specific_hits
    return matched


_EXCLUSION_RE = re.compile(r"\b(?:without|excluding|except|minus|not)\s+([a-z0-9\s]{2,40})")


def _apply_exclusions(
    txs: list[TransactionView],
    q_lower: str,
) -> tuple[list[TransactionView], str]:
    """Remove transactions matching 'without/excluding/except <term>' from matched rows."""
    excl_terms: list[str] = []
    for match in _EXCLUSION_RE.finditer(q_lower):
        chunk = match.group(1).strip()
        for tok in re.findall(r"[a-z0-9]{3,}", chunk):
            if tok not in _STOPWORDS:
                excl_terms.append(tok)
    if not excl_terms:
        return txs, ""

    needles = {t for t in excl_terms} | {_stem_token(t) for t in excl_terms}
    kept = [
        tx
        for tx in txs
        if not any(
            st in tx.category_id.lower()
            or st in tx.category_name.lower()
            or st in tx.normalized_merchant.lower()
            or st in tx.raw_description.lower()
            for st in needles
        )
    ]
    return kept, f" (excluding {', '.join(dict.fromkeys(excl_terms))})"


@dataclass(frozen=True, slots=True)
class LedgerQueryPlan:
    """Structured read-only filter plan produced by the local LLM for exact-cent execution."""

    needs_transaction_query: bool
    label: str
    include_categories: tuple[str, ...] = ()
    exclude_categories: tuple[str, ...] = ()
    include_merchants: tuple[str, ...] = ()
    exclude_merchants: tuple[str, ...] = ()
    period: str = "all"
    direction: Literal["all", "outflow", "inflow"] = "outflow"


def _as_str_tuple(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, list):
        return ()
    return tuple(str(item).strip() for item in raw if isinstance(item, str) and item.strip())


def parse_query_plan(raw: dict[str, Any]) -> LedgerQueryPlan | None:
    """Validate and convert raw JSON from the local LLM planner into a frozen LedgerQueryPlan."""
    needs = bool(raw.get("needs_transaction_query", False))
    if not needs:
        return LedgerQueryPlan(needs_transaction_query=False, label="")

    label_raw = raw.get("label")
    label = str(label_raw).strip() if isinstance(label_raw, str) and label_raw.strip() else "Query"
    period_raw = raw.get("period")
    period = (
        str(period_raw).strip() if isinstance(period_raw, str) and period_raw.strip() else "all"
    )
    dir_raw = str(raw.get("direction", "outflow")).strip().lower()
    direction: Literal["all", "outflow", "inflow"] = (
        dir_raw if dir_raw in {"all", "outflow", "inflow"} else "outflow"  # type: ignore[assignment]
    )

    return LedgerQueryPlan(
        needs_transaction_query=True,
        label=label[:80],
        include_categories=_as_str_tuple(raw.get("include_categories")),
        exclude_categories=_as_str_tuple(raw.get("exclude_categories")),
        include_merchants=_as_str_tuple(raw.get("include_merchants")),
        exclude_merchants=_as_str_tuple(raw.get("exclude_merchants")),
        period=period[:40],
        direction=direction,
    )


def _matches_cat_list(tx: TransactionView, cats: tuple[str, ...]) -> bool:
    cid = tx.category_id.lower()
    cname = tx.category_name.lower()
    return any(c.lower() in {cid, cname} or c.lower() in cname for c in cats)


def _matches_merch_list(tx: TransactionView, merchants: tuple[str, ...]) -> bool:
    haystack = f"{tx.normalized_merchant} {tx.raw_description}".lower()
    return any(m.lower() in haystack for m in merchants)


def execute_query_plan(
    all_txs: Sequence[TransactionView],
    plan: LedgerQueryPlan,
) -> NaturalQueryMatch | None:
    """Deterministically execute a LedgerQueryPlan in exact integer cents."""
    if not plan.needs_transaction_query or not all_txs:
        return None
    if not plan.include_categories and not plan.include_merchants and plan.period.lower() == "all":
        return None

    period_label = "all time"
    scoped_txs: list[TransactionView] = list(all_txs)
    if plan.period.lower() not in {"all", "all time", "overall"}:
        period_label, scoped_txs = extract_period_filter(plan.period, all_txs)

    matched: list[TransactionView] = []
    for tx in scoped_txs:
        if tx.category_id == "internal_transfer":
            continue
        if plan.direction == "outflow" and tx.user_amount_cents >= 0:
            continue
        if plan.direction == "inflow" and tx.user_amount_cents <= 0:
            continue

        has_include = bool(plan.include_categories or plan.include_merchants)
        if has_include:
            cat_ok = bool(plan.include_categories) and _matches_cat_list(
                tx, plan.include_categories
            )
            merch_ok = bool(plan.include_merchants) and _matches_merch_list(
                tx, plan.include_merchants
            )
            if not (cat_ok or merch_ok):
                continue

        if plan.exclude_categories and _matches_cat_list(tx, plan.exclude_categories):
            continue
        if plan.exclude_merchants and _matches_merch_list(tx, plan.exclude_merchants):
            continue

        matched.append(tx)

    if not matched:
        return None
    return _build_match_summary(plan.label, period_label, matched)


def _tx_matches_domain(tx: TransactionView, domain: SemanticDomain) -> bool:
    if tx.category_id in domain.category_ids:
        return True
    if domain.merchant_keywords:
        haystack = f"{tx.normalized_merchant} {tx.raw_description}".lower()
        return any(kw in haystack for kw in domain.merchant_keywords)
    return False


def _build_match_summary(
    label: str,
    period_label: str,
    matched: list[TransactionView],
) -> NaturalQueryMatch:
    spent_cents = sum(abs(tx.user_amount_cents) for tx in matched if tx.user_amount_cents < 0)
    inflow_cents = sum(tx.user_amount_cents for tx in matched if tx.user_amount_cents > 0)
    net_cents = sum(tx.user_amount_cents for tx in matched)

    cat_totals: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for tx in matched:
        cat_totals[tx.category_name][0] += 1
        if tx.user_amount_cents < 0:
            cat_totals[tx.category_name][1] += abs(tx.user_amount_cents)

    breakdown = tuple(
        sorted(
            ((name, counts[0], counts[1]) for name, counts in cat_totals.items()),
            key=lambda item: (-item[2], -item[1], item[0]),
        )
    )
    return NaturalQueryMatch(
        label=label,
        period_label=period_label,
        transactions=tuple(matched),
        total_spent_cents=spent_cents,
        total_inflow_cents=inflow_cents,
        net_cents=net_cents,
        category_breakdown=breakdown,
    )


def _match_by_domains(
    txs: Sequence[TransactionView],
    domains: Sequence[SemanticDomain],
) -> tuple[list[str], list[TransactionView]]:
    seen_ids: set[str] = set()
    matched: list[TransactionView] = []
    labels: list[str] = []
    for dom in domains:
        labels.append(dom.name)
        for tx in txs:
            if tx.tx_id not in seen_ids and _tx_matches_domain(tx, dom):
                seen_ids.add(tx.tx_id)
                matched.append(tx)
    return labels, matched


def _match_named_merchants(
    txs: Sequence[TransactionView],
    q_lower: str,
) -> tuple[list[str], list[TransactionView]]:
    """Merchants the question names as whole words ("Whole Foods", "Netflix").

    A named merchant is more specific than a topic word inside it ("foods" is not food).
    """
    labels: list[str] = []
    for merch in sorted({tx.normalized_merchant.lower() for tx in txs}, key=len, reverse=True):
        if len(merch) < _MIN_TOKEN_LEN or any(merch in label for label in labels):
            continue
        if re.search(rf"(?<![a-z0-9]){re.escape(merch)}(?![a-z0-9])", q_lower):
            labels.append(merch)
    matched = [tx for tx in txs if tx.normalized_merchant.lower() in labels]
    return labels, matched


def _match_exact_entities(
    txs: Sequence[TransactionView],
    q_lower: str,
) -> tuple[list[str], list[TransactionView]]:
    seen_ids: set[str] = set()
    matched: list[TransactionView] = []
    labels: list[str] = []

    merchants = sorted(
        {tx.normalized_merchant for tx in txs if len(tx.normalized_merchant) >= _MIN_TOKEN_LEN},
        key=len,
        reverse=True,
    )
    for merch in merchants:
        if merch.lower() in q_lower:
            labels.append(merch)
            for tx in txs:
                if tx.tx_id not in seen_ids and tx.normalized_merchant.lower() == merch.lower():
                    seen_ids.add(tx.tx_id)
                    matched.append(tx)

    categories = sorted(
        {tx.category_name for tx in txs if len(tx.category_name) >= _MIN_TOKEN_LEN},
        key=len,
        reverse=True,
    )
    for cat in categories:
        if cat.lower() in q_lower:
            labels.append(cat)
            for tx in txs:
                if tx.tx_id not in seen_ids and tx.category_name.lower() == cat.lower():
                    seen_ids.add(tx.tx_id)
                    matched.append(tx)

    return labels, matched


def _match_stemmed_tokens(
    txs: Sequence[TransactionView],
    q_lower: str,
) -> tuple[list[str], list[TransactionView]]:
    seen_ids: set[str] = set()
    matched: list[TransactionView] = []
    labels: list[str] = []
    month_words = set(_MONTH_NAMES.keys())
    significant = [
        tok
        for tok in re.findall(r"[a-z0-9]{3,}", q_lower)
        if tok not in _STOPWORDS and tok not in month_words and not tok.isdigit()
    ]
    for tok in significant:
        stem = _stem_token(tok)
        tok_hits = [
            tx
            for tx in txs
            if tx.tx_id not in seen_ids
            and (
                stem in tx.normalized_merchant.lower()
                or stem in tx.raw_description.lower()
                or stem in tx.category_name.lower()
            )
        ]
        if tok_hits:
            labels.append(tok)
            for tx in tok_hits:
                seen_ids.add(tx.tx_id)
                matched.append(tx)
    return labels, matched


def match_transactions_nl(  # noqa: PLR0911 - one return per matching tier, most specific first
    all_txs: Sequence[TransactionView],
    question: str,
    *,
    history: Sequence[tuple[str, str]] = (),
) -> NaturalQueryMatch | None:
    """Match transactions using semantic domains, merchant/category names, stems, and date filters."""
    if not all_txs:
        return None

    period_label, scoped_txs = extract_period_filter(question, all_txs)
    non_transfer_txs = [tx for tx in scoped_txs if tx.category_id != "internal_transfer"]

    q_lower = question.lower()
    words = set(re.findall(r"[a-z0-9]+", q_lower))
    domains = _match_domains(q_lower, words)

    if not domains and history:
        for role, content in reversed(history):
            if role == "user":
                prev_lower = content.lower()
                domains = _match_domains(prev_lower, set(re.findall(r"[a-z0-9]+", prev_lower)))
                break

    named_labels, named = _match_named_merchants(non_transfer_txs, q_lower)
    if named:
        return _build_match_summary(", ".join(named_labels), period_label, named)

    if domains:
        labels, matched = _match_by_domains(non_transfer_txs, domains)
        if matched:
            filtered, excl_suffix = _apply_exclusions(matched, q_lower)
            if filtered:
                return _build_match_summary(
                    f"{' + '.join(labels)}{excl_suffix}",
                    period_label,
                    filtered,
                )

    entity_labels, entity_matched = _match_exact_entities(non_transfer_txs, q_lower)
    if entity_matched:
        return _build_match_summary(
            ", ".join(dict.fromkeys(entity_labels)),
            period_label,
            entity_matched,
        )

    tok_labels, tok_matched = _match_stemmed_tokens(non_transfer_txs, q_lower)
    if tok_matched:
        return _build_match_summary(
            ", ".join(dict.fromkeys(tok_labels)),
            period_label,
            tok_matched,
        )

    if period_label != "all time" and non_transfer_txs:
        return _build_match_summary(
            f"All activity ({period_label})", period_label, non_transfer_txs
        )

    return None


def compute_top_merchants(
    all_txs: Sequence[TransactionView],
    *,
    limit: int = _TOP_MERCHANTS_LIMIT,
) -> tuple[tuple[str, int, int], ...]:
    """Aggregate exact integer-cent outflow totals by normalized merchant."""
    totals: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for tx in all_txs:
        if tx.category_id == "internal_transfer" or tx.user_amount_cents >= 0:
            continue
        totals[tx.normalized_merchant][0] += 1
        totals[tx.normalized_merchant][1] += abs(tx.user_amount_cents)

    ordered = sorted(
        ((merch, vals[0], vals[1]) for merch, vals in totals.items() if vals[1] > 0),
        key=lambda item: (-item[2], -item[1], item[0]),
    )
    return tuple(ordered[:limit])


def format_match_facts(match: NaturalQueryMatch) -> list[str]:
    """Render a NaturalQueryMatch into exact-cent, ADR-11 groundable fact lines."""
    lines: list[str] = [
        (
            f"Query match '{match.label}' ({match.period_label}): "
            f"{len(match.transactions)} transaction(s), "
            f"grand total spent {format_usd(match.total_spent_cents)}, "
            f"total inflow {format_usd(match.total_inflow_cents)}"
        )
    ]
    if match.category_breakdown:
        cat_parts = ", ".join(
            f"{name} {format_usd(spent)} ({cnt} tx)"
            for name, cnt, spent in match.category_breakdown
        )
        lines.append(f"Category breakdown for '{match.label}' ({match.period_label}): {cat_parts}")
    for tx in match.transactions[:_MAX_MATCHED_ROWS]:
        if tx.direction == "transfer":
            amt = f"transfer {format_usd(abs(tx.user_amount_cents))}"
        elif tx.user_amount_cents > 0:
            amt = f"+{format_usd(tx.user_amount_cents)}"
        else:
            amt = format_usd(tx.user_amount_cents)
        lines.append(
            f"{tx.tx_date} | {tx.normalized_merchant} | {amt} | "
            f"{tx.category_name} | {tx.account_label}"
        )
    return lines
