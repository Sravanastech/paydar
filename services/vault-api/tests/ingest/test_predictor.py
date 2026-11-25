"""Tests for 2026-2027 categories, semantic keyword predictor, and rule reapplication."""

from __future__ import annotations

from pathlib import Path

import pytest
from paydar.categorize.rules import (
    SYSTEM_MERCHANT_RULES,
    categorize_description,
    predict_category,
    reapply_categorization,
)
from paydar.crypto.envelope import KdfParams
from paydar.store.repos import (
    CategorizationRuleRow,
    NewAccount,
    NewCategorizationRule,
    NewIngestionLog,
    NewStatement,
    NewTransaction,
    Repos,
)
from paydar.store.vault import Vault
from paydar_contracts.categories import (
    CATEGORY_GROUP_BY_ID,
    CONTAINER_IDS,
    LEAF_IDS,
    SEED_CATEGORIES,
)
from paydar_contracts.folder import PaydarPaths

_FAST_KDF = KdfParams(m_kib=8192, t=1, p=1)

EXPECTED_NEW_CATEGORIES: tuple[tuple[str, str, str | None, str], ...] = (
    ("income_side_hustle", "Side Hustle & Freelance", None, "income"),
    ("housing_hoa", "HOA & Property Fees", None, "needs"),
    ("food_delivery", "Food Delivery (Apps)", None, "wants"),
    ("bnpl_installments", "BNPL & Installments", None, "debt"),
    ("student_loans", "Student Loans", None, "debt"),
    ("p2p_remittances", "Remittances & International", "p2p_transfers", "needs"),
    ("sub_smart_home", "Home Security & Smart Home", "subscriptions_tech", "needs"),
    ("auto_tolls", "Tolls & E-ZPass", "auto_vehicle", "needs"),
    ("inv_crypto", "Digital Assets & Crypto", "investments", "savings"),
    ("travel_ev_charging", "EV Charging", "travel", "needs"),
)


def _new_unlocked_vault(tmp_path: Path) -> Vault:
    paths = PaydarPaths(tmp_path / "paydar_home")
    vault, _ = Vault.init_new(paths, "test-passphrase-123", kdf=_FAST_KDF)
    vault.unlock("test-passphrase-123")
    return vault


def test_modern_seed_categories_present_and_valid() -> None:
    by_id = {c.category_id: c for c in SEED_CATEGORIES}
    for cat_id, name, parent_id, group_key in EXPECTED_NEW_CATEGORIES:
        assert cat_id in by_id
        cat = by_id[cat_id]
        assert cat.name == name
        assert cat.parent_id == parent_id
        assert cat.is_container is False
        assert cat.group_key == group_key
        assert cat_id in LEAF_IDS
        assert cat_id not in CONTAINER_IDS
        assert CATEGORY_GROUP_BY_ID[cat_id] == group_key
        if parent_id is not None:
            assert parent_id in CONTAINER_IDS

    # Every system merchant rule must still point to an active leaf category
    for _pattern, match_type, cat_id in SYSTEM_MERCHANT_RULES:
        assert match_type in ("contains", "prefix", "equals")
        assert cat_id in LEAF_IDS
        assert cat_id not in CONTAINER_IDS


@pytest.mark.parametrize(
    ("raw_desc", "merchant", "expected_cat"),
    [
        # Food delivery (including UBER EATS before UBER)
        ("DOORDASH*THAI PALACE", "DOORDASH THAI PALACE", "food_delivery"),
        ("UBER *EATS PENDING", "UBER EATS", "food_delivery"),
        ("GRUBHUB*DINNER ORDER", "GRUBHUB", "food_delivery"),
        ("INSTACART SUBSCRIPTION", "INSTACART", "food_delivery"),
        # Regular Uber still routes to rideshare
        ("UBER *TRIP HELP.UBER.COM", "UBER TRIP", "travel_rideshare_taxi"),
        # BNPL
        ("KLARNA*FASHION STORE", "KLARNA", "bnpl_installments"),
        ("AFFIRM INC PAYMENT", "AFFIRM", "bnpl_installments"),
        ("AFTERPAY US*ORDER", "AFTERPAY", "bnpl_installments"),
        ("SEZZLE*INSTALLMENT", "SEZZLE", "bnpl_installments"),
        # Remittances
        ("WISE US INC TRANSFER", "WISE", "p2p_remittances"),
        ("REMITLY*FAMILY TRANSFER", "REMITLY", "p2p_remittances"),
        ("XOOM.COM TRANSFER", "XOOM", "p2p_remittances"),
        ("WESTERN UNION ONLINE", "WESTERN UNION", "p2p_remittances"),
        ("SENDWAVE*MOBILE MONEY", "SENDWAVE", "p2p_remittances"),
        # EV Charging
        ("TESLA SUPERCHARGER US", "TESLA SUPERCHARGER", "travel_ev_charging"),
        ("CHARGEPOINT INC #4421", "CHARGEPOINT", "travel_ev_charging"),
        ("ELECTRIFY AMERICA #102", "ELECTRIFY AMERICA", "travel_ev_charging"),
        ("EVGO FAST CHARGE", "EVGO", "travel_ev_charging"),
        # Auto Tolls
        ("E-ZPASS NY REBILL", "E-ZPASS NY", "auto_tolls"),
        ("EZPASS PA TURNPIKE", "EZPASS", "auto_tolls"),
        ("FASTRAK BAY AREA CSC", "FASTRAK", "auto_tolls"),
        ("SUNPASS*ACC REFILL", "SUNPASS", "auto_tolls"),
        # HOA
        ("OAKRIDGE HOA DUES", "OAKRIDGE HOA", "housing_hoa"),
        ("SUNSET HOMEOWNERS ASSOC", "SUNSET HOMEOWNERS ASSOC", "housing_hoa"),
        # Crypto
        ("COINBASE*BTC PURCHASE", "COINBASE", "inv_crypto"),
        ("KRAKEN EXCHANGE ACH", "KRAKEN", "inv_crypto"),
        ("ROBINHOOD CRYPTO LLC", "ROBINHOOD CRYPTO", "inv_crypto"),
        # Student Loans
        ("MOHELA STUDENT LOAN", "MOHELA", "student_loans"),
        ("NELNET LOAN SERVICING", "NELNET", "student_loans"),
        ("AIDVANTAGE ED SERVICING", "AIDVANTAGE", "student_loans"),
        ("NAVIENT EDU PAYMENT", "NAVIENT", "student_loans"),
        # Smart Home
        ("RING PROTECT PLUS", "RING PROTECT", "sub_smart_home"),
        ("RING.COM MONTHLY", "RING.COM", "sub_smart_home"),
        ("RING", "RING", "sub_smart_home"),
        ("SIMPLISAFE MONITORING", "SIMPLISAFE", "sub_smart_home"),
        ("ADT SECURITY SERVICES", "ADT SECURITY", "sub_smart_home"),
        ("STARLINK INTERNET", "STARLINK", "sub_smart_home"),
        # Side Hustle
        ("UPWORK ESCROW PAYOUT", "UPWORK", "income_side_hustle"),
        ("STRIPE TRANSFER PAYOUT", "STRIPE", "income_side_hustle"),
    ],
)
def test_system_rules_for_new_2026_categories(
    raw_desc: str,
    merchant: str,
    expected_cat: str,
) -> None:
    cat, source, needs_review, reason = categorize_description(raw_desc, merchant, [])
    assert (cat, source, needs_review, reason) == (expected_cat, "system_rule", False, None)


def test_ring_rule_does_not_false_match_substrings() -> None:
    cat, source, _review, _reason = categorize_description(
        "ACME CATERING SERVICES", "ACME CATERING", []
    )
    assert cat != "sub_smart_home"
    assert source == "uncategorized"


@pytest.mark.parametrize(
    ("raw_desc", "merchant", "expected_cat"),
    [
        # restaurants_dining
        ("SQ *BLUEBIRD BISTRO AUSTIN", "BLUEBIRD BISTRO", "restaurants_dining"),
        ("EL SOL TACOS #4", "EL SOL TACOS", "restaurants_dining"),
        ("TOKYO SUSHI BAR & GRILL", "TOKYO SUSHI BAR & GRILL", "restaurants_dining"),
        ("MAMA MIA PIZZA HOUSE", "MAMA MIA PIZZA", "restaurants_dining"),
        ("PARISIAN CREPES & BAKERY", "PARISIAN CREPES", "restaurants_dining"),
        ("GOLDEN THAI NOODLE HOUSE", "GOLDEN THAI NOODLE", "restaurants_dining"),
        ("SPICE ROUTE INDIAN CURRY", "SPICE ROUTE INDIAN CURRY", "restaurants_dining"),
        ("DOWNTOWN RAMEN KITCHEN", "DOWNTOWN RAMEN KITCHEN", "restaurants_dining"),
        ("PRIME STEAKHOUSE & PUB", "PRIME STEAKHOUSE", "restaurants_dining"),
        ("CORNER DINER EATERY", "CORNER DINER", "restaurants_dining"),
        ("SMASH BURGER JOINT", "SMASH BURGER", "restaurants_dining"),
        # groceries
        ("SUNRISE GROCERY & PRODUCE", "SUNRISE GROCERY", "groceries"),
        ("GREEN VALLEY ORGANIC MARKET", "GREEN VALLEY ORGANIC MARKET", "groceries"),
        ("CITY FRESH SUPERMARKET", "CITY FRESH SUPERMARKET", "groceries"),
        ("H-MART ASIAN FOODS", "H-MART FOODS", "groceries"),
        # personal_care
        ("SERENITY MASSAGE & SPA", "SERENITY MASSAGE", "personal_care"),
        ("STUDIO 9 HAIR SALON", "STUDIO 9 HAIR SALON", "personal_care"),
        ("GENTLEMENS BARBER SHOP", "GENTLEMENS BARBER", "personal_care"),
        ("GLOW NAIL & BEAUTY STUDIO", "GLOW NAIL BEAUTY", "personal_care"),
        ("DERMA SKIN CLINIC", "DERMA SKIN", "personal_care"),
        # travel_flights_lodging
        ("ALASKA AIRLINES TICKET", "ALASKA AIRLINES", "travel_flights_lodging"),
        ("QATAR AIRWAYS FLIGHT", "QATAR AIRWAYS", "travel_flights_lodging"),
        ("GRAND CANYON LODGE RESORT", "GRAND CANYON LODGE", "travel_flights_lodging"),
        ("AIRBNB *HM992184", "AIRBNB", "travel_flights_lodging"),
        ("YOSEMITE NATL PARK FEE", "YOSEMITE NATL PARK", "travel_flights_lodging"),
        ("BOUTIQUE HOTEL DOWNTOWN", "BOUTIQUE HOTEL", "travel_flights_lodging"),
        # travel_fuel
        ("VALERO CORNER STORE #88", "VALERO", "travel_fuel"),
        ("SUNOCO GAS STATION", "SUNOCO GAS", "travel_fuel"),
        ("SPEEDWAY FUEL #1204", "SPEEDWAY FUEL", "travel_fuel"),
        ("MARATHON PETROL MART", "MARATHON PETROL", "travel_fuel"),
        ("MOBIL EXPRESS #33", "MOBIL EXPRESS", "travel_fuel"),
        # healthcare
        ("CITYWIDE URGENT CARE", "CITYWIDE URGENT CARE", "healthcare"),
        ("BRIGHT SMILE DENTAL CLINIC", "BRIGHT SMILE DENTAL", "healthcare"),
        ("ST MARYS HOSPITAL MEDICAL", "ST MARYS HOSPITAL", "healthcare"),
        ("DR SMITH FAMILY DOCTOR", "DR SMITH DOCTOR", "healthcare"),
        ("CLEARVIEW OPTICAL VISION", "CLEARVIEW OPTICAL", "healthcare"),
        ("QUEST DIAGNOSTIC LABS", "QUEST LABS", "healthcare"),
        # auto_maintenance
        ("JIFFY LUBE #441", "JIFFY LUBE", "auto_maintenance"),
        ("DISCOUNT TIRE & BRAKE", "DISCOUNT TIRE", "auto_maintenance"),
        ("SPARKLE CAR WASH", "SPARKLE CAR WASH", "auto_maintenance"),
        ("MIKES AUTO MECHANIC", "MIKES AUTO MECHANIC", "auto_maintenance"),
        ("AAMCO TRANSMISSION", "AAMCO TRANSMISSION", "auto_maintenance"),
        ("WESTSIDE MOTORS SERVICE", "WESTSIDE MOTORS", "auto_maintenance"),
        # internal_transfer
        ("CHASE CCPYMT THANK YOU", "CHASE CCPYMT", "internal_transfer"),
        ("AMEX EPAYMENT ACH PMT", "AMEX EPAYMENT", "internal_transfer"),
        ("CITI AUTOPAY ONLINE PAYMENT", "CITI AUTOPAY", "internal_transfer"),
        ("ONLINE TRANSFER TO SAVINGS", "TRANSFER TO SAVINGS", "internal_transfer"),
        ("ONLINE TRANSFER FROM CHECKING", "TRANSFER FROM CHECKING", "internal_transfer"),
        # inv_dividends_interest vs fees_interest
        ("SAVINGS INTEREST PAID", "INTEREST PAID", "inv_dividends_interest"),
        ("MONTHLY INTEREST CREDIT", "MONTHLY INTEREST", "inv_dividends_interest"),
        ("OVERDRAFT ITEM FEE", "OVERDRAFT FEE", "fees_interest"),
        ("CREDIT CARD FINANCE CHARGE", "FINANCE CHARGE", "fees_interest"),
        ("OUTGOING WIRE FEE", "WIRE FEE", "fees_interest"),
    ],
)
def test_semantic_predictor_on_unseen_merchants(
    raw_desc: str,
    merchant: str,
    expected_cat: str,
) -> None:
    prediction = predict_category(raw_desc, merchant)
    assert prediction is not None
    pred_cat, score = prediction
    assert pred_cat == expected_cat
    assert score > 0

    cat, source, needs_review, reason = categorize_description(raw_desc, merchant, [])
    assert (cat, source, needs_review, reason) == (
        expected_cat,
        "predicted",
        True,
        "low_confidence",
    )


def test_predictor_respects_boundaries_and_precedence() -> None:
    # No false positives from partial word substrings
    for text in ("SPACELAB VENTURES", "LAS VEGAS SOUVENIRS", "SMART TECH INC", "MYSTERY SHOP LLC"):
        assert predict_category(text, text) is None
        assert categorize_description(text, text, []) == (
            "uncategorized",
            "uncategorized",
            True,
            "uncategorized",
        )

    assert predict_category("", "") is None

    # User rule overrides semantic predictor
    user_rule = CategorizationRuleRow(
        rule_id="r-override",
        pattern="BLUEBIRD BISTRO",
        match_type="contains",
        category_id="business_work",
        source="user",
        priority=10,
        hit_count=0,
        is_active=True,
        created_at="2026-07-01T00:00:00Z",
    )
    assert categorize_description(
        "SQ *BLUEBIRD BISTRO",
        "BLUEBIRD BISTRO",
        [user_rule],
    ) == ("business_work", "rule", False, None)


def test_reapply_categorization_updates_eligible_and_preserves_manual(tmp_path: Path) -> None:
    vault = _new_unlocked_vault(tmp_path)
    try:
        with vault.write() as conn:
            repos = Repos(conn)
            acct = repos.create_account(
                NewAccount(
                    display_label="Main Checking",
                    institution_key="synthbank",
                    account_class="asset",
                    account_type="checking",
                )
            )
            repos.upsert_ingestion_log(
                NewIngestionLog(file_sha256="b" * 64, source_name_hint="stmt.csv")
            )
            stmt = repos.create_statement(
                NewStatement(
                    account_id=acct.account_id,
                    file_sha256="b" * 64,
                    period_start="2026-08-01",
                    period_end="2026-08-31",
                )
            )

            # 1) Uncategorized -> should become predicted (restaurants_dining)
            tx_unseen, _ = repos.insert_transaction(
                NewTransaction(
                    account_id=acct.account_id,
                    statement_id=stmt.statement_id,
                    tx_date="2026-08-02",
                    post_date="2026-08-02",
                    raw_description="SQ *BLUEBIRD BISTRO",
                    normalized_merchant="BLUEBIRD BISTRO",
                    amount_cents=-4200,
                    dedupe_key="k-unseen",
                    direction="outflow",
                    category_id="uncategorized",
                    categorization_source="uncategorized",
                    needs_review=True,
                    review_reason="uncategorized",
                )
            )
            # 2) Old system_rule (DOORDASH used to be restaurants_dining) -> food_delivery
            tx_system, _ = repos.insert_transaction(
                NewTransaction(
                    account_id=acct.account_id,
                    statement_id=stmt.statement_id,
                    tx_date="2026-08-03",
                    post_date="2026-08-03",
                    raw_description="DOORDASH*LUNCH",
                    normalized_merchant="DOORDASH",
                    amount_cents=-2850,
                    dedupe_key="k-system",
                    direction="outflow",
                    category_id="restaurants_dining",
                    categorization_source="system_rule",
                    needs_review=False,
                    review_reason=None,
                )
            )
            # 3) Predicted -> user adds a rule, reapply upgrades it to rule
            tx_predicted, _ = repos.insert_transaction(
                NewTransaction(
                    account_id=acct.account_id,
                    statement_id=stmt.statement_id,
                    tx_date="2026-08-04",
                    post_date="2026-08-04",
                    raw_description="DOWNTOWN RAMEN KITCHEN",
                    normalized_merchant="DOWNTOWN RAMEN KITCHEN",
                    amount_cents=-1900,
                    dedupe_key="k-predicted",
                    direction="outflow",
                    category_id="restaurants_dining",
                    categorization_source="predicted",
                    needs_review=True,
                    review_reason="low_confidence",
                )
            )
            repos.create_rule(
                NewCategorizationRule(
                    pattern="DOWNTOWN RAMEN",
                    match_type="contains",
                    category_id="business_work",
                    source="user",
                    priority=10,
                )
            )
            # 4) Unchanged uncategorized -> scanned but not updated
            tx_mystery, _ = repos.insert_transaction(
                NewTransaction(
                    account_id=acct.account_id,
                    statement_id=stmt.statement_id,
                    tx_date="2026-08-05",
                    post_date="2026-08-05",
                    raw_description="MYSTERY SHOP LLC",
                    normalized_merchant="MYSTERY SHOP LLC",
                    amount_cents=-1100,
                    dedupe_key="k-mystery",
                    direction="outflow",
                    category_id="uncategorized",
                    categorization_source="uncategorized",
                    needs_review=True,
                    review_reason="uncategorized",
                )
            )
            # 5) Manual user categorization -> MUST NOT be overwritten even though DOORDASH matches
            tx_user, _ = repos.insert_transaction(
                NewTransaction(
                    account_id=acct.account_id,
                    statement_id=stmt.statement_id,
                    tx_date="2026-08-06",
                    post_date="2026-08-06",
                    raw_description="DOORDASH*CLIENT LUNCH",
                    normalized_merchant="DOORDASH",
                    amount_cents=-6500,
                    dedupe_key="k-user",
                    direction="outflow",
                    category_id="business_work",
                    categorization_source="user",
                    needs_review=False,
                    review_reason=None,
                )
            )
            # 6) Rule categorization -> MUST NOT be overwritten
            tx_rule, _ = repos.insert_transaction(
                NewTransaction(
                    account_id=acct.account_id,
                    statement_id=stmt.statement_id,
                    tx_date="2026-08-07",
                    post_date="2026-08-07",
                    raw_description="UBER EATS OFFICE",
                    normalized_merchant="UBER EATS",
                    amount_cents=-5400,
                    dedupe_key="k-rule",
                    direction="outflow",
                    category_id="business_work",
                    categorization_source="rule",
                    needs_review=False,
                    review_reason=None,
                )
            )

        assert tx_unseen is not None
        assert tx_system is not None
        assert tx_predicted is not None
        assert tx_mystery is not None
        assert tx_user is not None
        assert tx_rule is not None

        result = reapply_categorization(vault)
        assert result == {"scanned": 4, "updated": 3}

        with vault.read() as conn:
            repos = Repos(conn)
            r_unseen = repos.get_transaction(tx_unseen.tx_id)
            r_system = repos.get_transaction(tx_system.tx_id)
            r_predicted = repos.get_transaction(tx_predicted.tx_id)
            r_mystery = repos.get_transaction(tx_mystery.tx_id)
            r_user = repos.get_transaction(tx_user.tx_id)
            r_rule = repos.get_transaction(tx_rule.tx_id)

            assert r_unseen is not None
            assert (
                r_unseen.category_id,
                r_unseen.categorization_source,
                r_unseen.needs_review,
                r_unseen.review_reason,
            ) == ("restaurants_dining", "predicted", True, "low_confidence")

            assert r_system is not None
            assert (
                r_system.category_id,
                r_system.categorization_source,
                r_system.needs_review,
                r_system.review_reason,
            ) == ("food_delivery", "system_rule", False, None)

            assert r_predicted is not None
            assert (
                r_predicted.category_id,
                r_predicted.categorization_source,
                r_predicted.needs_review,
                r_predicted.review_reason,
            ) == ("business_work", "rule", False, None)

            assert r_mystery is not None
            assert (
                r_mystery.category_id,
                r_mystery.categorization_source,
                r_mystery.needs_review,
                r_mystery.review_reason,
            ) == ("uncategorized", "uncategorized", True, "uncategorized")

            # User and rule manual categorizations preserved untouched
            assert r_user is not None
            assert (r_user.category_id, r_user.categorization_source) == ("business_work", "user")
            assert r_rule is not None
            assert (r_rule.category_id, r_rule.categorization_source) == ("business_work", "rule")

            events = repos.list_audit_events(limit=50)
            assert any(e.event_type == "rules_reapplied" for e in events)

        # Running a second time is a no-op (updated == 0)
        second = reapply_categorization(vault)
        assert second == {"scanned": 3, "updated": 0}
        assert vault.verify_chain() == (True, None)
    finally:
        vault.lock()
