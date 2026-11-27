"""Offline unit tests for local Ollama client, ADR-11 grounding gate, and Ask Paydar."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.error import URLError

import pytest
from paydar.advisor.local_llm import (
    AskPaydarResult,
    NumberGrounder,
    OllamaClient,
    OllamaConfig,
    OllamaError,
    ask_paydar,
    build_ledger_fact_sheet,
    verify_number_grounding,
)
from paydar.crypto.envelope import KdfParams
from paydar.store.repos import (
    NewAccount,
    NewIngestionLog,
    NewStatement,
    NewTransaction,
    Repos,
)
from paydar.store.vault import Vault
from paydar_contracts.folder import PaydarPaths

_FAST_KDF = KdfParams.TEST


def _new_seeded_vault(tmp_path: Path) -> Vault:
    paths = PaydarPaths(tmp_path / "paydar_vault")
    vault, _ = Vault.init_new(paths, "local-llm-passphrase-123!", kdf=_FAST_KDF)
    vault.unlock("local-llm-passphrase-123!")
    with vault.write() as conn:
        repos = Repos(conn)
        repos.create_account(
            NewAccount(
                account_id="acc_chk_001",
                display_label="Primary Checking",
                institution_key="chase",
                account_class="asset",
                account_type="checking",
            )
        )
        repos.upsert_ingestion_log(
            NewIngestionLog(
                file_sha256="sha_chk_mar",
                source_name_hint="chk_mar.ofx",
                status="imported",
            )
        )
        repos.create_statement(
            NewStatement(
                statement_id="stmt_chk_mar",
                account_id="acc_chk_001",
                file_sha256="sha_chk_mar",
                period_start="2026-03-01",
                period_end="2026-03-31",
                opening_balance_cents=350_000,
                closing_balance_cents=500_000,
                balance_source="statement",
                recon_status="reconciled",
            )
        )
        repos.insert_transactions(
            [
                NewTransaction(
                    tx_id="tx_pay_1",
                    statement_id="stmt_chk_mar",
                    account_id="acc_chk_001",
                    tx_date="2026-03-15",
                    post_date="2026-03-15",
                    raw_description="ACME CORP PAYROLL",
                    normalized_merchant="ACME CORP",
                    amount_cents=400_000,
                    direction="inflow",
                    category_id="income_paycheck",
                    status="posted",
                    dedupe_key="dk_pay_1",
                ),
                NewTransaction(
                    tx_id="tx_rent_1",
                    statement_id="stmt_chk_mar",
                    account_id="acc_chk_001",
                    tx_date="2026-03-02",
                    post_date="2026-03-02",
                    raw_description="CITY APARTMENTS RENT",
                    normalized_merchant="CITY APARTMENTS",
                    amount_cents=-180_000,
                    direction="outflow",
                    category_id="housing_rent",
                    status="posted",
                    dedupe_key="dk_rent_1",
                ),
                NewTransaction(
                    tx_id="tx_dine_1",
                    statement_id="stmt_chk_mar",
                    account_id="acc_chk_001",
                    tx_date="2026-03-18",
                    post_date="2026-03-18",
                    raw_description="STREAMING PLUS",
                    normalized_merchant="STREAMING PLUS",
                    amount_cents=-20_000,
                    direction="outflow",
                    category_id="ent_streaming",
                    status="posted",
                    dedupe_key="dk_dine_1",
                ),
            ]
        )
    return vault


class _FakeHttpResponse:
    def __init__(self, payload: dict[str, object]) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> _FakeHttpResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None


class _StubOllamaClient(OllamaClient):
    """Offline stub client that returns a predetermined response or raises an error."""

    def __init__(
        self,
        *,
        response: str = "",
        error: Exception | None = None,
        config: OllamaConfig | None = None,
    ) -> None:
        super().__init__(config=config)
        self._response = response
        self._error = error
        self.calls: list[tuple[str, str]] = []

    def chat(self, system_prompt: str, user_prompt: str) -> str:
        self.calls.append((system_prompt, user_prompt))
        if self._error is not None:
            raise self._error
        return self._response


# -- 1. OllamaConfig Loopback Security Invariant --


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://api.openai.com",
        "https://api.openai.com/v1",
        "http://192.168.1.5:11434",
        "http://evil.com",
        "http://10.0.0.1:11434",
        "ftp://localhost:11434",
        "file:///etc/passwd",
        "not-a-url",
    ],
)
def test_ollama_config_rejects_non_loopback_or_invalid_urls(bad_url: str) -> None:
    with pytest.raises(ValueError):
        OllamaConfig(base_url=bad_url)


@pytest.mark.parametrize(
    "good_url",
    [
        "http://127.0.0.1:11434",
        "http://localhost:11434",
        "https://localhost:11434",
        "http://[::1]:11434",
    ],
)
def test_ollama_config_accepts_loopback_hosts(good_url: str) -> None:
    cfg = OllamaConfig(base_url=good_url)
    assert cfg.base_url == good_url


# -- 2. OllamaClient ADR-10 Payload & Status Tests (Mocked urlopen, Zero Sockets) --


def test_ollama_client_chat_enforces_adr10_and_strips_thinking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    def fake_urlopen(req: Any, timeout: int) -> _FakeHttpResponse:
        captured["url"] = req.full_url
        captured["timeout"] = timeout
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return _FakeHttpResponse(
            {
                "thinking": "secret chain of thought",
                "message": {
                    "role": "assistant",
                    "thinking": "nested hidden thought",
                    "content": "  Your Safe-to-Spend is $5,000.00.  ",
                },
            }
        )

    monkeypatch.setattr("paydar.advisor.local_llm.urlopen", fake_urlopen)
    client = OllamaClient(OllamaConfig(model="gemma4:e4b-it-qat", num_ctx=8192, timeout_seconds=15))
    reply = client.chat("system prompt", "user prompt")

    assert reply == "Your Safe-to-Spend is $5,000.00."
    assert captured["url"] == "http://127.0.0.1:11434/api/chat"
    assert captured["timeout"] == 15
    assert captured["body"]["stream"] is False
    assert captured["body"]["think"] is False
    assert captured["body"]["options"] == {"temperature": 0, "num_ctx": 8192}
    assert captured["body"]["model"] == "gemma4:e4b-it-qat"


def test_ollama_client_check_status_available_and_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_tags_ok(req: Any, timeout: int) -> _FakeHttpResponse:
        assert req.full_url == "http://127.0.0.1:11434/api/tags"
        assert timeout == 2
        return _FakeHttpResponse(
            {"models": [{"name": "gemma4:e4b-it-qat"}, {"name": "llama3.2:latest"}]}
        )

    monkeypatch.setattr("paydar.advisor.local_llm.urlopen", fake_tags_ok)
    client = OllamaClient()
    status = client.check_status()
    assert status.available is True
    assert status.model_installed is True
    assert status.installed_models == ("gemma4:e4b-it-qat", "llama3.2:latest")
    assert status.error is None

    def fake_tags_down(req: Any, timeout: int) -> _FakeHttpResponse:
        raise URLError("connection refused")

    monkeypatch.setattr("paydar.advisor.local_llm.urlopen", fake_tags_down)
    down_status = client.check_status()
    assert down_status.available is False
    assert down_status.model_installed is False
    assert down_status.installed_models == ()
    assert down_status.error is not None


# -- 3. ADR-11 Number-Grounding Gate Tests --


def test_verify_number_grounding_passes_when_all_figures_match_facts() -> None:
    facts = (
        "Safe-to-Spend: $5,000.00",
        "50/30/20 latest month (income $4,000.00): needs 45% ($1,800.00), wants 5% ($200.00), savings 50% ($2,000.00)",
    )
    answer = (
        "Your Safe-to-Spend is $5,000.00 (or $5,000) and your savings rate is 50% "
        "on $4,000.00 of income."
    )
    ok, ungrounded = verify_number_grounding(answer, facts)
    assert ok is True
    assert ungrounded == ()


def test_verify_number_grounding_rejects_hallucinated_currency_and_percent() -> None:
    facts = (
        "Safe-to-Spend: $5,000.00",
        "Savings rate: 50%",
    )
    answer_bad_dollar = "You can safely spend $9,999.00 right now."
    ok_dollar, ungrounded_dollar = verify_number_grounding(answer_bad_dollar, facts)
    assert ok_dollar is False
    assert ungrounded_dollar == ("$9,999.00",)

    answer_bad_pct = "Your savings rate jumped to 99% this month."
    ok_pct, ungrounded_pct = verify_number_grounding(answer_bad_pct, facts)
    assert ok_pct is False
    assert ungrounded_pct == ("99%",)


def test_number_grounder_does_not_conflate_dollars_and_percentages() -> None:
    facts = ("Fees and interest: $20.00",)
    ok, ungrounded = NumberGrounder().verify("Your savings rate is 20%.", facts)
    assert ok is False
    assert ungrounded == ("20%",)


def test_number_grounder_rejects_truncated_cents() -> None:
    facts = ("Safe-to-Spend: $1,234.56",)
    ok, ungrounded = verify_number_grounding("Safe-to-Spend is $1,234.", facts)
    assert ok is False
    assert ungrounded == ("$1,234",)


# -- 4. Fact Sheet & Ask Paydar End-to-End Offline Tests --


def test_build_ledger_fact_sheet_contains_exact_figures_and_no_account_ids(
    tmp_path: Path,
) -> None:
    vault = _new_seeded_vault(tmp_path)
    text, facts = build_ledger_fact_sheet(vault, "How is my cash flow?")

    assert "Safe-to-Spend: $5,000.00" in facts
    assert "$4,000.00" in text
    assert "$2,000.00" in text
    assert "acc_chk_001" not in text


def test_ask_paydar_deterministic_mode_skips_ollama(tmp_path: Path) -> None:
    vault = _new_seeded_vault(tmp_path)
    stub = _StubOllamaClient(response="Should never be called")

    result = ask_paydar(vault, "What is my safe to spend?", use_ollama=False, client=stub)

    assert isinstance(result, AskPaydarResult)
    assert result.engine == "deterministic"
    assert result.model is None
    assert result.grounded is True
    assert result.ungrounded_numbers == ()
    assert result.fallback_reason is None
    assert "$5,000.00" in result.answer
    assert stub.calls == []


def test_ask_paydar_with_grounded_stub_llm_returns_ollama_engine(tmp_path: Path) -> None:
    vault = _new_seeded_vault(tmp_path)
    stub = _StubOllamaClient(
        response=(
            "Your Safe-to-Spend is $5,000.00, with $4,000.00 in income and a 50% savings rate."
        )
    )

    result = ask_paydar(vault, "What is my safe to spend?", use_ollama=True, client=stub)

    assert result.engine == "ollama"
    assert result.model == stub.config.model
    assert result.grounded is True
    assert result.ungrounded_numbers == ()
    assert result.fallback_reason is None
    assert "$5,000.00" in result.answer
    assert len(stub.calls) == 1


def test_ask_paydar_rejects_hallucinating_llm_and_falls_back(tmp_path: Path) -> None:
    vault = _new_seeded_vault(tmp_path)
    stub = _StubOllamaClient(
        response="Great news! Your Safe-to-Spend is $9,999.00 and your savings rate is 99%."
    )

    result = ask_paydar(vault, "What is my safe to spend?", use_ollama=True, client=stub)

    assert result.engine == "deterministic"
    assert result.grounded is True
    assert result.fallback_reason == "ungrounded_number"
    assert result.ungrounded_numbers == ("$9,999.00", "99%")
    assert "$5,000.00" in result.answer
    assert "$9,999.00" not in result.answer


def test_ask_paydar_falls_back_when_ollama_unavailable(tmp_path: Path) -> None:
    vault = _new_seeded_vault(tmp_path)
    stub = _StubOllamaClient(error=OllamaError("connection refused"))

    result = ask_paydar(vault, "What is my net worth?", use_ollama=True, client=stub)

    assert result.engine == "deterministic"
    assert result.grounded is True
    assert result.fallback_reason == "ollama_unavailable"
    assert result.ungrounded_numbers == ()
    assert "$5,000.00" in result.answer


# -- 5. Intent-Scoped Ledger Queries, Multi-Turn History & Model Override --


def test_build_ledger_fact_sheet_includes_recent_transactions_and_accounts(tmp_path: Path) -> None:
    vault = _new_seeded_vault(tmp_path)
    text, facts = build_ledger_fact_sheet(vault, "What were my last 3 transactions?")

    assert "Recent transactions" in text
    assert "STREAMING PLUS" in text
    assert "ACME CORP" in text
    assert "CITY APARTMENTS" in text
    assert "$200.00" in text
    assert "$1,800.00" in text
    assert "$4,000.00" in text
    assert "Primary Checking" in text
    assert "acc_chk_001" not in text
    assert any("STREAMING PLUS" in f for f in facts)


def test_build_ledger_fact_sheet_includes_merchant_search_and_largest_expenses(
    tmp_path: Path,
) -> None:
    vault = _new_seeded_vault(tmp_path)
    text_merch, _ = build_ledger_fact_sheet(vault, "How much did I spend at Streaming Plus?")
    assert "Query match" in text_merch
    assert "STREAMING PLUS" in text_merch
    assert "$200.00" in text_merch

    text_big, _ = build_ledger_fact_sheet(vault, "What are my biggest expenses?")
    assert "Largest expenses" in text_big
    assert "CITY APARTMENTS" in text_big
    assert "$1,800.00" in text_big


def test_deterministic_fallback_answers_recent_transactions_and_largest_expenses(
    tmp_path: Path,
) -> None:
    vault = _new_seeded_vault(tmp_path)

    recent = ask_paydar(vault, "What were my last 2 transactions?", use_ollama=False)
    assert recent.engine == "deterministic"
    assert recent.grounded is True
    assert "STREAMING PLUS" in recent.answer
    assert "ACME CORP" in recent.answer
    assert "CITY APARTMENTS" not in recent.answer

    biggest = ask_paydar(vault, "What are my biggest expenses?", use_ollama=False)
    assert biggest.engine == "deterministic"
    assert "CITY APARTMENTS" in biggest.answer
    assert "$1,800.00" in biggest.answer

    merchant = ask_paydar(vault, "How much did I spend at Streaming Plus?", use_ollama=False)
    assert merchant.engine == "deterministic"
    assert "STREAMING PLUS" in merchant.answer
    assert "$200.00" in merchant.answer


def test_ask_paydar_passes_history_and_model_override(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    vault = _new_seeded_vault(tmp_path)
    captured: dict[str, Any] = {}

    def fake_urlopen(req: Any, timeout: int) -> _FakeHttpResponse:
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return _FakeHttpResponse(
            {
                "message": {
                    "role": "assistant",
                    "content": "Your largest recent expense was CITY APARTMENTS for $1,800.00.",
                }
            }
        )

    monkeypatch.setattr("paydar.advisor.local_llm.urlopen", fake_urlopen)

    result = ask_paydar(
        vault,
        "Which of those was the largest?",
        use_ollama=True,
        model="gemma4:12b-it-qat",
        history=(
            ("user", "What were my last 3 transactions?"),
            ("assistant", "They were STREAMING PLUS, ACME CORP, and CITY APARTMENTS."),
        ),
    )

    assert result.engine == "ollama"
    assert result.model == "gemma4:12b-it-qat"
    assert result.grounded is True
    assert "$1,800.00" in result.answer
    assert captured["body"]["model"] == "gemma4:12b-it-qat"
    messages = captured["body"]["messages"]
    assert messages[0]["role"] == "system"
    assert messages[1] == {"role": "user", "content": "What were my last 3 transactions?"}
    assert messages[2] == {
        "role": "assistant",
        "content": "They were STREAMING PLUS, ACME CORP, and CITY APARTMENTS.",
    }
    assert messages[3]["role"] == "user"
    assert "Which of those was the largest?" in messages[3]["content"]


# -- 6. Generic Natural-Language Domain Rollups, Coffee-via-Delivery & Month Filters --


def _new_food_and_coffee_vault(tmp_path: Path) -> Vault:
    paths = PaydarPaths(tmp_path / "paydar_nl_vault")
    vault, _ = Vault.init_new(paths, "nl-query-pass-123!", kdf=_FAST_KDF)
    vault.unlock("nl-query-pass-123!")
    with vault.write() as conn:
        repos = Repos(conn)
        repos.create_account(
            NewAccount(
                account_id="acc_cc_001",
                display_label="Sapphire Card",
                institution_key="chase",
                account_class="liability",
                account_type="credit_card",
            )
        )
        repos.upsert_ingestion_log(
            NewIngestionLog(
                file_sha256="sha_cc_oct",
                source_name_hint="cc_oct.ofx",
                status="imported",
            )
        )
        repos.create_statement(
            NewStatement(
                statement_id="stmt_cc_oct",
                account_id="acc_cc_001",
                file_sha256="sha_cc_oct",
                period_start="2026-10-01",
                period_end="2026-10-31",
                opening_balance_cents=0,
                closing_balance_cents=28_514,
                balance_source="statement",
                recon_status="reconciled",
            )
        )
        repos.insert_transactions(
            [
                # DoorDash Starbucks categorized as food_delivery (tests coffee-via-delivery!)
                NewTransaction(
                    tx_id="tx_sbux_dd",
                    statement_id="stmt_cc_oct",
                    account_id="acc_cc_001",
                    tx_date="2026-10-04",
                    post_date="2026-10-04",
                    raw_description="DD DOORDASH STARBUCKS 855-431-0459 CA",
                    normalized_merchant="DOORDASH STARBUCKS",
                    amount_cents=3_514,
                    direction="outflow",
                    category_id="food_delivery",
                    status="posted",
                    dedupe_key="dk_sbux_dd",
                ),
                # Groceries
                NewTransaction(
                    tx_id="tx_groc",
                    statement_id="stmt_cc_oct",
                    account_id="acc_cc_001",
                    tx_date="2026-10-10",
                    post_date="2026-10-10",
                    raw_description="TRADER JOES #123",
                    normalized_merchant="TRADER JOES",
                    amount_cents=12_000,
                    direction="outflow",
                    category_id="groceries",
                    status="posted",
                    dedupe_key="dk_groc",
                ),
                # Restaurant
                NewTransaction(
                    tx_id="tx_rest",
                    statement_id="stmt_cc_oct",
                    account_id="acc_cc_001",
                    tx_date="2026-10-15",
                    post_date="2026-10-15",
                    raw_description="OLIVE GARDEN DINING",
                    normalized_merchant="OLIVE GARDEN",
                    amount_cents=8_500,
                    direction="outflow",
                    category_id="restaurants_dining",
                    status="posted",
                    dedupe_key="dk_rest",
                ),
                # Cafe / Coffee
                NewTransaction(
                    tx_id="tx_cafe",
                    statement_id="stmt_cc_oct",
                    account_id="acc_cc_001",
                    tx_date="2026-10-20",
                    post_date="2026-10-20",
                    raw_description="BLUE BOTTLE COFFEE",
                    normalized_merchant="BLUE BOTTLE",
                    amount_cents=1_500,
                    direction="outflow",
                    category_id="coffee_bars",
                    status="posted",
                    dedupe_key="dk_cafe",
                ),
                # Non-food transaction in September (tests month filtering!)
                NewTransaction(
                    tx_id="tx_sep_rest",
                    statement_id="stmt_cc_oct",
                    account_id="acc_cc_001",
                    tx_date="2026-09-12",
                    post_date="2026-09-12",
                    raw_description="CHIPOTLE MEXICAN GRILL",
                    normalized_merchant="CHIPOTLE",
                    amount_cents=3_000,
                    direction="outflow",
                    category_id="restaurants_dining",
                    status="posted",
                    dedupe_key="dk_sep_rest",
                ),
            ]
        )
    return vault


def test_food_rollup_includes_all_food_categories_and_exact_grand_total(tmp_path: Path) -> None:
    vault = _new_food_and_coffee_vault(tmp_path)
    # All-time food: $35.14 + $120.00 + $85.00 + $15.00 + $30.00 = $285.14
    text, _ = build_ledger_fact_sheet(vault, "How much did I spend on food?")
    assert "$285.14" in text
    assert "TRADER JOES" in text
    assert "OLIVE GARDEN" in text
    assert "BLUE BOTTLE" in text
    assert "DOORDASH STARBUCKS" in text

    det = ask_paydar(vault, "How much did I spend on food?", use_ollama=False)
    assert "$285.14" in det.answer
    assert "Groceries" in det.answer
    assert "Restaurants & Dining" in det.answer


def test_coffee_query_finds_starbucks_via_doordash_and_cafe_category(tmp_path: Path) -> None:
    vault = _new_food_and_coffee_vault(tmp_path)
    # Coffee: DoorDash Starbucks ($35.14) + Blue Bottle ($15.00) = $50.14
    text, _ = build_ledger_fact_sheet(vault, "How much did I spend on coffee?")
    assert "$50.14" in text
    assert "DOORDASH STARBUCKS" in text
    assert "BLUE BOTTLE" in text

    det = ask_paydar(vault, "How much did I spend on coffee?", use_ollama=False)
    assert "$50.14" in det.answer
    assert "DOORDASH STARBUCKS" in det.answer
    assert "BLUE BOTTLE" in det.answer


def test_natural_language_month_filter_scopes_food_totals(tmp_path: Path) -> None:
    vault = _new_food_and_coffee_vault(tmp_path)
    # October food only: $35.14 + $120.00 + $85.00 + $15.00 = $255.14 (excludes Sept Chipotle $30.00)
    text, _ = build_ledger_fact_sheet(vault, "How much did I spend on food in October?")
    assert "$255.14" in text

    det = ask_paydar(vault, "How much did I spend on food in October?", use_ollama=False)
    assert "$255.14" in det.answer
    assert "CHIPOTLE" not in det.answer


def test_fact_sheet_includes_all_time_categories_and_top_merchants(tmp_path: Path) -> None:
    vault = _new_food_and_coffee_vault(tmp_path)
    text, _ = build_ledger_fact_sheet(vault, "Where do I spend the most?")
    assert "All-time spending by category" in text
    assert "Top merchants" in text
    assert "TRADER JOES" in text
    assert "$120.00" in text


# -- 7. 2-Step Local LLM Query Planner + Exact-Cent Executor & Exclusions --


def test_deterministic_eating_out_and_exclusions_exclude_groceries(tmp_path: Path) -> None:
    vault = _new_food_and_coffee_vault(tmp_path)
    # Eating out all-time = DoorDash Starbucks ($35.14) + Olive Garden ($85.00) + Blue Bottle ($15.00) + Chipotle ($30.00) = $165.14
    # (excludes Trader Joes Groceries $120.00)
    det_eat_out = ask_paydar(vault, "How much did I spend eating out?", use_ollama=False)
    assert "$165.14" in det_eat_out.answer
    assert "TRADER JOES" not in det_eat_out.answer

    det_excl = ask_paydar(vault, "How much on food without groceries?", use_ollama=False)
    assert "$165.14" in det_excl.answer
    assert "TRADER JOES" not in det_excl.answer


def test_two_step_llm_query_planner_executes_exact_cent_filter(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    vault = _new_food_and_coffee_vault(tmp_path)
    calls: list[dict[str, Any]] = []

    def fake_urlopen(req: Any, timeout: int) -> _FakeHttpResponse:
        body = json.loads(req.data.decode("utf-8"))
        calls.append(body)
        # Call 1: JSON Query Planner selects only bought-outside (excludes groceries)
        if body.get("format") == "json":
            return _FakeHttpResponse(
                {
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(
                            {
                                "needs_transaction_query": True,
                                "label": "Eating Out (Bought Outside)",
                                "include_categories": [
                                    "restaurants_dining",
                                    "food_delivery",
                                    "coffee_bars",
                                ],
                                "exclude_categories": ["groceries"],
                                "include_merchants": [],
                                "exclude_merchants": [],
                                "period": "all",
                                "direction": "outflow",
                            }
                        ),
                    }
                }
            )
        # Call 2: Grounded natural-language answer using exact Python-computed total ($165.14)
        return _FakeHttpResponse(
            {
                "message": {
                    "role": "assistant",
                    "content": "Excluding groceries, you spent $165.14 eating out across 4 transactions.",
                }
            }
        )

    monkeypatch.setattr("paydar.advisor.local_llm.urlopen", fake_urlopen)

    result = ask_paydar(
        vault,
        "Only bought outside",
        use_ollama=True,
        history=(
            ("user", "How much did I spend on food overall?"),
            ("assistant", "Overall you spent $285.14 on Food & Dining."),
        ),
    )

    assert len(calls) == 2
    assert calls[0].get("format") == "json"
    assert "format" not in calls[1]
    assert result.engine == "ollama"
    assert result.grounded is True
    assert "$165.14" in result.answer
    assert any("$165.14" in f for f in result.facts_used)


def test_two_step_llm_query_planner_catches_cafe_merchants_by_world_knowledge(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    vault = _new_food_and_coffee_vault(tmp_path)

    def fake_urlopen(req: Any, timeout: int) -> _FakeHttpResponse:
        body = json.loads(req.data.decode("utf-8"))
        if body.get("format") == "json":
            return _FakeHttpResponse(
                {
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(
                            {
                                "needs_transaction_query": True,
                                "label": "Drinks & Coffee",
                                "include_categories": ["coffee_bars"],
                                "exclude_categories": [],
                                "include_merchants": ["DOORDASH STARBUCKS"],
                                "exclude_merchants": [],
                                "period": "all",
                                "direction": "outflow",
                            }
                        ),
                    }
                }
            )
        return _FakeHttpResponse(
            {
                "message": {
                    "role": "assistant",
                    "content": "You spent $50.14 on drinks and coffee (DOORDASH STARBUCKS $35.14 and BLUE BOTTLE $15.00).",
                }
            }
        )

    monkeypatch.setattr("paydar.advisor.local_llm.urlopen", fake_urlopen)

    result = ask_paydar(vault, "How much for drinks?", use_ollama=True)
    assert result.engine == "ollama"
    assert result.grounded is True
    assert "$50.14" in result.answer
