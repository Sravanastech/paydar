"""Reusable local-only Ollama client, ADR-11 number-grounding gate, and grounded Ask Paydar engine."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from paydar.advisor.engine import compute_financial_health
from paydar.advisor.planner import (
    answer_local_question,
    compute_net_worth,
    compute_subscriptions_audit,
    get_budgets_report,
)
from paydar.advisor.transactions import TransactionView, query_transactions
from paydar.insights.safe_to_spend import compute_dashboard_insights
from paydar.store.repos import Repos
from paydar.store.vault import Vault

_ALLOWED_SCHEMES = frozenset({"http", "https"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_STATUS_TIMEOUT_SECONDS = 2
_CENTS_PER_DOLLAR = 100
_TOP_CATEGORIES_LIMIT = 5
_TOP_SUBSCRIPTIONS_LIMIT = 5
_DEFAULT_RECENT_TX_LIMIT = 15
_MAX_RECENT_TX_LIMIT = 25
_TOP_EXPENSES_LIMIT = 8
_MIN_MATCH_LEN = 3
_MAX_HISTORY_TURNS = 6
_MAX_HISTORY_CONTENT_LEN = 1200

_CURRENCY_RE = re.compile(r"\$\d[\d,]*(?:\.\d{1,2})?")
_PERCENT_RE = re.compile(r"\b\d+(?:\.\d+)?%")
_COUNT_RE = re.compile(r"\b(?:last|recent|latest|top|biggest|largest|past|first)\s+(\d{1,2})\b")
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
        "did",
        "spend",
        "spent",
        "spending",
        "pay",
        "paid",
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
        "from",
        "with",
        "have",
        "been",
        "total",
        "all",
        "any",
        "month",
        "year",
    }
)

_SYSTEM_PROMPT = (
    "You are Paydar, a private local financial assistant running 100% offline on the user's device. "
    "Answer the user's question directly, naturally, and concisely using ONLY the verified account "
    "and transaction data provided in the user message.\n"
    "RULES:\n"
    "1. Every dollar amount ($...) and percentage (...%) you write MUST appear verbatim in the "
    "provided data.\n"
    "2. Never invent, estimate, round, or compute new dollar amounts or percentages.\n"
    "3. Never mention internal labels such as 'Ledger Fact Sheet' or 'prompt context' — speak "
    "naturally (e.g., 'Based on your recorded transactions...').\n"
    "4. Use short bullet points when listing multiple transactions or accounts.\n"
    "5. If a specific detail is not present in the provided data, state clearly what is not "
    "recorded without guessing."
)


class OllamaError(RuntimeError):
    """Raised when the local Ollama server returns an error or malformed payload."""


@dataclass(frozen=True, slots=True)
class OllamaConfig:
    """Configuration for a loopback-only local Ollama server."""

    base_url: str = "http://127.0.0.1:11434"
    model: str = "gemma4:e4b-it-qat"
    num_ctx: int = 8192
    timeout_seconds: int = 30

    def __post_init__(self) -> None:
        parsed = urlparse(self.base_url)
        if parsed.scheme not in _ALLOWED_SCHEMES:
            msg = (
                f"OllamaConfig base_url scheme must be http or https; "
                f"got {parsed.scheme!r} from {self.base_url!r}"
            )
            raise ValueError(msg)
        host = (parsed.hostname or "").lower()
        if host not in _LOOPBACK_HOSTS:
            msg = (
                f"OllamaConfig enforces loopback-only hosts ({sorted(_LOOPBACK_HOSTS)}); "
                f"refusing non-loopback host {host!r}"
            )
            raise ValueError(msg)
        if self.num_ctx <= 0:
            raise ValueError("OllamaConfig num_ctx must be positive")
        if self.timeout_seconds <= 0:
            raise ValueError("OllamaConfig timeout_seconds must be positive")


@dataclass(frozen=True, slots=True)
class OllamaStatus:
    """Health and installed-model status of the local Ollama daemon."""

    available: bool
    model: str
    installed_models: tuple[str, ...]
    model_installed: bool
    error: str | None = None


class OllamaClient:
    """Zero-dependency, loopback-only HTTP client for local Ollama (ADR-10 compliant)."""

    def __init__(self, config: OllamaConfig | None = None) -> None:
        self.config = config if config is not None else OllamaConfig()

    def _endpoint(self, path: str) -> str:
        return f"{self.config.base_url.rstrip('/')}/{path.lstrip('/')}"

    def check_status(self) -> OllamaStatus:
        """Probe GET /api/tags with a short timeout to report local Ollama availability."""
        url = self._endpoint("/api/tags")
        req = Request(url, method="GET")  # noqa: S310
        try:
            with urlopen(req, timeout=_STATUS_TIMEOUT_SECONDS) as resp:  # noqa: S310
                raw_body = resp.read().decode("utf-8")
            parsed = json.loads(raw_body)
        except (URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return OllamaStatus(
                available=False,
                model=self.config.model,
                installed_models=(),
                model_installed=False,
                error=str(exc),
            )

        if not isinstance(parsed, dict):
            return OllamaStatus(
                available=False,
                model=self.config.model,
                installed_models=(),
                model_installed=False,
                error="Unexpected /api/tags response format",
            )

        models_raw = parsed.get("models")
        installed: list[str] = []
        if isinstance(models_raw, list):
            for entry in models_raw:
                if isinstance(entry, dict):
                    name = entry.get("name")
                    if isinstance(name, str) and name:
                        installed.append(name)

        installed_tuple = tuple(installed)
        model_installed = (
            self.config.model in installed_tuple or f"{self.config.model}:latest" in installed_tuple
        )
        return OllamaStatus(
            available=True,
            model=self.config.model,
            installed_models=installed_tuple,
            model_installed=model_installed,
            error=None,
        )

    def chat_messages(self, messages: Sequence[dict[str, str]]) -> str:
        """Send a non-streaming, think-disabled, temperature=0 multi-turn chat request."""
        url = self._endpoint("/api/chat")
        payload: dict[str, object] = {
            "model": self.config.model,
            "stream": False,
            "think": False,
            "options": {
                "temperature": 0,
                "num_ctx": self.config.num_ctx,
            },
            "messages": list(messages),
        }
        body = json.dumps(payload).encode("utf-8")
        req = Request(  # noqa: S310
            url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(req, timeout=self.config.timeout_seconds) as resp:  # noqa: S310
                raw_body = resp.read().decode("utf-8")
            parsed = json.loads(raw_body)
        except (URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            msg = f"Local Ollama chat request failed: {exc}"
            raise OllamaError(msg) from exc

        if not isinstance(parsed, dict):
            raise OllamaError("Local Ollama returned a non-object JSON response")

        # ADR-10: strip any "thinking" field from the response before returning content.
        parsed.pop("thinking", None)
        message = parsed.get("message")
        if not isinstance(message, dict):
            raise OllamaError("Local Ollama response missing 'message' object")
        message.pop("thinking", None)

        content = message.get("content")
        if not isinstance(content, str):
            raise OllamaError("Local Ollama response missing string 'message.content'")
        return content.strip()

    def chat(self, system_prompt: str, user_prompt: str) -> str:
        """Send a single-turn, think-disabled, temperature=0 chat request to local Ollama."""
        return self.chat_messages(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ]
        )


class NumberGrounder:
    """ADR-11 verification gate ensuring every currency/percentage token is grounded in facts."""

    @staticmethod
    def normalize_currency(token: str) -> str:
        """Normalize a USD token such as '$1,234.56' -> '1234.56' or '$1,234.00' -> '1234'."""
        cleaned = token.lstrip("$").replace(",", "")
        if cleaned.endswith(".00"):
            return cleaned[:-3]
        return cleaned

    @staticmethod
    def normalize_percentage(token: str) -> str:
        """Normalize a percentage token such as '25.0%' -> '25' or '12.5%' -> '12.5'."""
        cleaned = token.rstrip("%")
        if "." in cleaned:
            cleaned = cleaned.rstrip("0").rstrip(".")
        return cleaned

    @classmethod
    def _extract_allowed_tokens(cls, facts: Sequence[str]) -> tuple[set[str], set[str]]:
        allowed_currency: set[str] = set()
        allowed_percent: set[str] = set()
        for fact in facts:
            for token in _CURRENCY_RE.findall(fact):
                allowed_currency.add(cls.normalize_currency(token))
            for token in _PERCENT_RE.findall(fact):
                allowed_percent.add(cls.normalize_percentage(token))
        return allowed_currency, allowed_percent

    def verify(self, answer: str, facts: Sequence[str]) -> tuple[bool, tuple[str, ...]]:
        """Verify all currency and percentage tokens in answer exist in facts."""
        allowed_currency, allowed_percent = self._extract_allowed_tokens(facts)
        ungrounded: list[str] = []
        seen_ungrounded: set[str] = set()

        for token in _CURRENCY_RE.findall(answer):
            if (
                self.normalize_currency(token) not in allowed_currency
                and token not in seen_ungrounded
            ):
                ungrounded.append(token)
                seen_ungrounded.add(token)

        for token in _PERCENT_RE.findall(answer):
            if (
                self.normalize_percentage(token) not in allowed_percent
                and token not in seen_ungrounded
            ):
                ungrounded.append(token)
                seen_ungrounded.add(token)

        return (len(ungrounded) == 0, tuple(ungrounded))


def verify_number_grounding(answer: str, facts: Sequence[str]) -> tuple[bool, tuple[str, ...]]:
    """Verify every dollar figure and percentage in answer is grounded in facts."""
    return NumberGrounder().verify(answer, facts)


@dataclass(frozen=True, slots=True)
class AskPaydarResult:
    """Result of a grounded Ask Paydar query with engine attribution and fallback metadata."""

    answer: str
    facts_used: tuple[str, ...]
    engine: Literal["ollama", "deterministic"]
    model: str | None
    grounded: bool
    ungrounded_numbers: tuple[str, ...]
    fallback_reason: str | None = None


def _format_usd(cents: int) -> str:
    """Format exact integer cents as a USD string without floating-point math."""
    sign = "-" if cents < 0 else ""
    mag = abs(cents)
    dollars = mag // _CENTS_PER_DOLLAR
    rem = mag % _CENTS_PER_DOLLAR
    return f"{sign}${dollars:,}.{rem:02d}"


def _extract_tx_limit(question: str) -> int:
    match = _COUNT_RE.search(question.lower())
    if not match:
        return _DEFAULT_RECENT_TX_LIMIT
    requested = int(match.group(1))
    return max(_DEFAULT_RECENT_TX_LIMIT, min(_MAX_RECENT_TX_LIMIT, requested))


def _format_tx_fact(tx: TransactionView) -> str:
    if tx.direction == "transfer":
        amt = f"transfer {_format_usd(abs(tx.user_amount_cents))}"
    elif tx.user_amount_cents > 0:
        amt = f"+{_format_usd(tx.user_amount_cents)}"
    else:
        amt = _format_usd(tx.user_amount_cents)
    return (
        f"{tx.tx_date} | {tx.normalized_merchant} | {amt} | {tx.category_name} | {tx.account_label}"
    )


def _find_question_matches(
    all_txs: Sequence[TransactionView],
    question: str,
) -> tuple[str, list[TransactionView]]:
    q_lower = question.lower()
    merchants = sorted(
        {tx.normalized_merchant for tx in all_txs if len(tx.normalized_merchant) >= _MIN_MATCH_LEN},
        key=len,
        reverse=True,
    )
    for merch in merchants:
        if merch.lower() in q_lower:
            return merch, [tx for tx in all_txs if tx.normalized_merchant.lower() == merch.lower()]

    categories = sorted(
        {tx.category_name for tx in all_txs if len(tx.category_name) >= _MIN_MATCH_LEN},
        key=len,
        reverse=True,
    )
    for cat in categories:
        if cat.lower() in q_lower:
            return cat, [tx for tx in all_txs if tx.category_name.lower() == cat.lower()]

    tokens = [tok for tok in re.findall(r"[a-z0-9]{4,}", q_lower) if tok not in _STOPWORDS]
    for tok in tokens:
        matched = [
            tx
            for tx in all_txs
            if tok in tx.normalized_merchant.lower()
            or tok in tx.raw_description.lower()
            or tok in tx.category_name.lower()
        ]
        if matched:
            return tok, matched
    return "", []


def _append_transaction_facts(
    facts: list[str],
    all_txs: Sequence[TransactionView],
    total_count: int,
    question: str,
) -> None:
    if not all_txs:
        return
    recent_limit = _extract_tx_limit(question)
    recent_slice = all_txs[:recent_limit]
    facts.append(f"Recent transactions (newest first, {len(recent_slice)} of {total_count}):")
    facts.extend(_format_tx_fact(tx) for tx in recent_slice)

    outflows = [
        tx for tx in all_txs if tx.direction == "outflow" and tx.category_id != "internal_transfer"
    ]
    outflows.sort(key=lambda tx: (-abs(tx.user_amount_cents), tx.tx_date))
    top_expenses = outflows[:_TOP_EXPENSES_LIMIT]
    if top_expenses:
        facts.append(f"Largest expenses ({len(top_expenses)} highest outflows):")
        facts.extend(_format_tx_fact(tx) for tx in top_expenses)

    match_label, matched = _find_question_matches(all_txs, question)
    if matched:
        spent_cents = sum(abs(tx.user_amount_cents) for tx in matched if tx.user_amount_cents < 0)
        inflow_cents = sum(tx.user_amount_cents for tx in matched if tx.user_amount_cents > 0)
        facts.append(
            f"Matching transactions for '{match_label}': {len(matched)} item(s), "
            f"total spent {_format_usd(spent_cents)}, total inflow {_format_usd(inflow_cents)}"
        )
        facts.extend(_format_tx_fact(tx) for tx in matched[:10])


def build_ledger_fact_sheet(vault: Vault, question: str) -> tuple[str, tuple[str, ...]]:
    """Run read-only ledger tools and build an intent-aware, zero-PII, exact-cent fact sheet."""
    dash_30d = compute_dashboard_insights(vault, period="30d")
    dash_all = compute_dashboard_insights(vault, period="all")
    net_worth = compute_net_worth(vault)
    subs = compute_subscriptions_audit(vault)
    health = compute_financial_health(vault)
    budgets = get_budgets_report(vault, period="30d")

    tx_page = query_transactions(vault, limit=500, offset=0)
    all_txs = tx_page.items

    with vault.read() as conn:
        categories = Repos(conn).list_categories(active_only=False)
    cat_names = {c.category_id: c.name for c in categories}

    facts: list[str] = [
        f"As of date: {dash_30d.as_of}",
        f"Safe-to-Spend: {_format_usd(dash_30d.safe_to_spend_cents)}",
        f"Liquid balance: {_format_usd(dash_30d.liquid_balance_cents)}",
        f"Upcoming bills: {_format_usd(dash_30d.upcoming_bills_cents)}",
        (
            f"30-day cash flow: income {_format_usd(dash_30d.income_cents)}, "
            f"net spend {_format_usd(dash_30d.net_spend_cents)}, "
            f"net cash flow {_format_usd(dash_30d.breakdown.net_cash_flow_cents)}"
        ),
        (
            f"All-time cash flow: income {_format_usd(dash_all.income_cents)}, "
            f"net spend {_format_usd(dash_all.net_spend_cents)}, "
            f"net cash flow {_format_usd(dash_all.breakdown.net_cash_flow_cents)}"
        ),
        (
            f"Net worth (as of {net_worth.as_of}): {_format_usd(net_worth.net_worth_cents)} "
            f"(assets {_format_usd(net_worth.total_assets_cents)}, "
            f"liabilities {_format_usd(net_worth.total_liabilities_cents)}, "
            f"active accounts {len(net_worth.accounts)})"
        ),
    ]

    if net_worth.accounts:
        acct_summary = "; ".join(
            f"{a.display_label} ({a.account_type}) {_format_usd(a.balance_cents)}"
            for a in net_worth.accounts
        )
        facts.append(f"Account balances: {acct_summary}")

    facts.extend(
        [
            (
                f"50/30/20 latest month (income {_format_usd(health.income_cents)}): "
                f"needs {health.needs_pct}% ({_format_usd(health.needs_cents)}), "
                f"wants {health.wants_pct}% ({_format_usd(health.wants_cents)}), "
                f"savings {health.savings_pct}% ({_format_usd(health.savings_cents)}), "
                f"debt {health.debt_pct}% ({_format_usd(health.debt_cents)})"
            ),
            (
                f"Financial health: score {health.health_score}/100, "
                f"emergency runway {health.emergency_runway_months} month(s), "
                f"fees and interest {_format_usd(health.fees_interest_cents)}"
            ),
        ]
    )

    if health.true_savings_rate_pct is not None:
        facts.append(
            f"Pre-tax monthly savings: {_format_usd(health.pretax_savings_monthly_cents)}, "
            f"true savings rate: {health.true_savings_rate_pct}%"
        )

    top_categories = sorted(
        (c for c in dash_30d.by_category if c.net_spend_cents > 0),
        key=lambda c: (-c.net_spend_cents, c.category_id),
    )[:_TOP_CATEGORIES_LIMIT]
    if top_categories:
        cat_summary = ", ".join(
            f"{cat_names.get(c.category_id, c.category_id)} {_format_usd(c.net_spend_cents)}"
            for c in top_categories
        )
        facts.append(f"Top 30-day spending categories: {cat_summary}")

    if subs.items:
        top_subs = ", ".join(
            f"{item.merchant} {_format_usd(item.monthly_equivalent_cents)}/mo"
            for item in subs.items[:_TOP_SUBSCRIPTIONS_LIMIT]
        )
        facts.append(
            f"Recurring bills and subscriptions: {len(subs.items)} item(s), "
            f"monthly total {_format_usd(subs.total_monthly_cents)}, "
            f"annual total {_format_usd(subs.total_annual_cents)}, "
            f"price hikes {subs.price_hike_count}; top items: {top_subs}"
        )
    else:
        facts.append("Recurring bills and subscriptions: 0 items ($0.00/mo, $0.00/yr)")

    if budgets:
        budget_parts = []
        for b in budgets:
            spent = int(b["spent_cents"]) if isinstance(b["spent_cents"], int) else 0
            limit = int(b["limit_cents"]) if isinstance(b["limit_cents"], int) else 0
            budget_parts.append(
                f"{b['category_name']} {_format_usd(spent)} / {_format_usd(limit)} "
                f"({b['pct_used']}%, {b['status']})"
            )
        facts.append(f"Category budgets: {'; '.join(budget_parts)}")

    _append_transaction_facts(facts, all_txs, tx_page.total_count, question)

    fact_tuple = tuple(facts)
    fact_sheet_text = "\n".join(f"- {fact}" for fact in fact_tuple)
    return fact_sheet_text, fact_tuple


def ask_paydar(  # noqa: PLR0913
    vault: Vault,
    question: str,
    *,
    use_ollama: bool = True,
    model: str | None = None,
    history: Sequence[tuple[str, str]] = (),
    client: OllamaClient | None = None,
) -> AskPaydarResult:
    """Answer a user finance question via local Ollama with ADR-11 grounding and deterministic fallback."""
    if not use_ollama:
        det = answer_local_question(vault, question)
        return AskPaydarResult(
            answer=det.answer,
            facts_used=det.facts_used,
            engine="deterministic",
            model=None,
            grounded=True,
            ungrounded_numbers=(),
            fallback_reason=None,
        )

    if client is not None:
        active_client = client
    elif model is not None and model.strip():
        active_client = OllamaClient(OllamaConfig(model=model.strip()))
    else:
        active_client = OllamaClient()

    fact_sheet_text, facts = build_ledger_fact_sheet(vault, question)
    user_prompt = f"Verified Account & Transaction Data:\n{fact_sheet_text}\n\nUser Question:\n{question.strip()}"

    sanitized_history: list[dict[str, str]] = []
    for role, content in list(history)[-_MAX_HISTORY_TURNS:]:
        if role in {"user", "assistant"} and content.strip():
            sanitized_history.append(
                {"role": role, "content": content.strip()[:_MAX_HISTORY_CONTENT_LEN]}
            )

    try:
        if sanitized_history:
            messages = [
                {"role": "system", "content": _SYSTEM_PROMPT},
                *sanitized_history,
                {"role": "user", "content": user_prompt},
            ]
            llm_answer = active_client.chat_messages(messages).strip()
        else:
            llm_answer = active_client.chat(_SYSTEM_PROMPT, user_prompt).strip()
    except (OllamaError, URLError, TimeoutError, OSError, ValueError, RuntimeError):
        det = answer_local_question(vault, question)
        return AskPaydarResult(
            answer=det.answer,
            facts_used=det.facts_used,
            engine="deterministic",
            model=active_client.config.model,
            grounded=True,
            ungrounded_numbers=(),
            fallback_reason="ollama_unavailable",
        )

    if not llm_answer:
        det = answer_local_question(vault, question)
        return AskPaydarResult(
            answer=det.answer,
            facts_used=det.facts_used,
            engine="deterministic",
            model=active_client.config.model,
            grounded=True,
            ungrounded_numbers=(),
            fallback_reason="ollama_unavailable",
        )

    is_grounded, ungrounded = verify_number_grounding(llm_answer, facts)
    if not is_grounded:
        det = answer_local_question(vault, question)
        return AskPaydarResult(
            answer=det.answer,
            facts_used=det.facts_used,
            engine="deterministic",
            model=active_client.config.model,
            grounded=True,
            ungrounded_numbers=ungrounded,
            fallback_reason="ungrounded_number",
        )

    return AskPaydarResult(
        answer=llm_answer,
        facts_used=facts,
        engine="ollama",
        model=active_client.config.model,
        grounded=True,
        ungrounded_numbers=(),
        fallback_reason=None,
    )
