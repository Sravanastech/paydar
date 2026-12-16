"""Deterministic rule-based transaction categorization and user correction learning."""

from __future__ import annotations

import re
from collections.abc import Sequence

from paydar.store.repos import CategorizationRuleRow, NewCategorizationRule, Repos
from paydar.store.vault import Vault

RuleRow = CategorizationRuleRow

SYSTEM_MERCHANT_RULES: tuple[tuple[str, str, str], ...] = (
    # Brokerage activity (Fidelity wording; the investment OFX reader's own wording).
    # A buy, sell or reinvestment turns cash into shares or back: not spending or income.
    ("YOU BOUGHT", "contains", "internal_transfer"),
    ("YOU SOLD", "contains", "internal_transfer"),
    ("REINVESTMENT", "contains", "internal_transfer"),
    ("DIVIDEND RECEIVED", "contains", "inv_dividends_interest"),
    ("DIVIDEND ", "prefix", "inv_dividends_interest"),
    ("CAP GAIN", "contains", "inv_dividends_interest"),
    ("INTEREST EARNED", "contains", "inv_dividends_interest"),
    ("MARGIN INTEREST", "contains", "fees_interest"),
    # Income & Side Hustle
    ("DIRECT DEPOSIT", "contains", "income_paycheck"),
    ("PAYROLL", "contains", "income_paycheck"),
    ("DIR DEP", "contains", "income_paycheck"),
    ("FUNDRISE", "contains", "inv_dividends_interest"),
    ("UPWORK", "contains", "income_side_hustle"),
    ("STRIPE", "contains", "income_side_hustle"),
    ("CASHBACK", "contains", "rewards_cashback"),
    ("REWARDS CREDIT", "contains", "rewards_cashback"),
    # Internal Transfers & Card Payments
    ("MOBILE PMT", "contains", "internal_transfer"),
    ("WEB PYMT", "contains", "internal_transfer"),
    # Auto & Personal Loans
    ("HMFUSA", "contains", "auto_loan_payment"),
    ("HYUNDAI MOTOR", "contains", "auto_loan_payment"),
    ("SOFI BANK PL", "contains", "loans_debt_payment"),
    # Housing & HOA
    ("RENT", "contains", "housing_rent"),
    ("APARTMENT", "contains", "housing_rent"),
    ("APTS", "contains", "housing_rent"),
    ("MORTGAGE", "contains", "housing_rent"),
    ("HOA", "contains", "housing_hoa"),
    ("HOMEOWNERS ASSOC", "contains", "housing_hoa"),
    # Travel before Groceries so COSTCO TRAVEL does not match COSTCO
    ("COSTCO TRAVEL", "contains", "travel_flights_lodging"),
    # Groceries
    ("WHOLE FOODS", "contains", "groceries"),
    ("WHOLEFDS", "contains", "groceries"),
    ("TRADER JOE", "contains", "groceries"),
    ("KROGER", "contains", "groceries"),
    ("COSTCO", "contains", "groceries"),
    ("HEB", "contains", "groceries"),
    ("SAFEWAY", "contains", "groceries"),
    ("PUBLIX", "contains", "groceries"),
    # P2P Payments & Remittances
    ("ZELLE", "contains", "p2p_zelle"),
    ("VENMO", "contains", "p2p_venmo"),
    ("CASH APP", "contains", "p2p_cashapp_paypal"),
    ("CASHAPP", "contains", "p2p_cashapp_paypal"),
    ("PAYPAL", "contains", "p2p_cashapp_paypal"),
    ("WISE", "contains", "p2p_remittances"),
    ("REMITLY", "contains", "p2p_remittances"),
    ("XOOM", "contains", "p2p_remittances"),
    ("WESTERN UNION", "contains", "p2p_remittances"),
    ("SENDWAVE", "contains", "p2p_remittances"),
    # AI Subscriptions
    ("OPENAI", "contains", "sub_ai_tools"),
    ("CHATGPT", "contains", "sub_ai_tools"),
    ("ANTHROPIC", "contains", "sub_ai_tools"),
    ("CLAUDE.AI", "contains", "sub_ai_tools"),
    ("CURSOR", "contains", "sub_ai_tools"),
    ("PERPLEXITY", "contains", "sub_ai_tools"),
    ("MIDJOURNEY", "contains", "sub_ai_tools"),
    ("GITHUB COPILOT", "contains", "sub_ai_tools"),
    ("GEMINI", "contains", "sub_ai_tools"),
    # Software & Cloud Subscriptions
    ("ICLOUD", "contains", "sub_software_cloud"),
    ("GOOGLE ONE", "contains", "sub_software_cloud"),
    ("MICROSOFT 365", "contains", "sub_software_cloud"),
    ("NOTION", "contains", "sub_software_cloud"),
    ("ADOBE", "contains", "sub_software_cloud"),
    ("DROPBOX", "contains", "sub_software_cloud"),
    ("1PASSWORD", "contains", "sub_software_cloud"),
    ("GITHUB", "contains", "sub_software_cloud"),
    # Memberships, News & Smart Home
    ("AMAZON PRIME", "contains", "sub_memberships"),
    ("DASHPASS", "contains", "sub_memberships"),
    ("UBER ONE", "contains", "sub_memberships"),
    ("NYTIMES", "contains", "sub_news_media"),
    ("SUBSTACK", "contains", "sub_news_media"),
    ("RING", "equals", "sub_smart_home"),
    ("RING ", "prefix", "sub_smart_home"),
    ("RING.COM", "contains", "sub_smart_home"),
    ("RING PROTECT", "contains", "sub_smart_home"),
    ("RING ALARM", "contains", "sub_smart_home"),
    ("RING LLC", "contains", "sub_smart_home"),
    ("SIMPLISAFE", "contains", "sub_smart_home"),
    ("ADT", "contains", "sub_smart_home"),
    ("STARLINK", "contains", "sub_smart_home"),
    # Food Delivery (must precede UBER rideshare rule)
    ("DOORDASH", "contains", "food_delivery"),
    ("UBER EATS", "contains", "food_delivery"),
    ("GRUBHUB", "contains", "food_delivery"),
    ("INSTACART", "contains", "food_delivery"),
    # BNPL & Student Loans
    ("KLARNA", "contains", "bnpl_installments"),
    ("AFFIRM", "contains", "bnpl_installments"),
    ("AFTERPAY", "contains", "bnpl_installments"),
    ("SEZZLE", "contains", "bnpl_installments"),
    ("MOHELA", "contains", "student_loans"),
    ("NELNET", "contains", "student_loans"),
    ("AIDVANTAGE", "contains", "student_loans"),
    ("NAVIENT", "contains", "student_loans"),
    # Digital Assets & Crypto
    ("COINBASE", "contains", "inv_crypto"),
    ("KRAKEN", "contains", "inv_crypto"),
    ("ROBINHOOD CRYPTO", "contains", "inv_crypto"),
    # Streaming & Entertainment
    ("NETFLIX", "contains", "ent_streaming"),
    ("SPOTIFY", "contains", "ent_streaming"),
    ("HULU", "contains", "ent_streaming"),
    ("HBOMAX", "contains", "ent_streaming"),
    ("DISNEY PLUS", "contains", "ent_streaming"),
    ("YOUTUBE PREMIUM", "contains", "ent_streaming"),
    ("AMC THEATRES", "contains", "ent_movies_events"),
    ("STEAM GAMES", "contains", "ent_games"),
    # Travel, Fuel, EV Charging & Tolls
    ("UBER", "contains", "travel_rideshare_taxi"),
    ("LYFT", "contains", "travel_rideshare_taxi"),
    ("TESLA SUPERCHARGER", "contains", "travel_ev_charging"),
    ("CHARGEPOINT", "contains", "travel_ev_charging"),
    ("ELECTRIFY AMERICA", "contains", "travel_ev_charging"),
    ("EVGO", "contains", "travel_ev_charging"),
    ("E-ZPASS", "contains", "auto_tolls"),
    ("EZPASS", "contains", "auto_tolls"),
    ("FASTRAK", "contains", "auto_tolls"),
    ("SUNPASS", "contains", "auto_tolls"),
    ("SHELL", "contains", "travel_fuel"),
    ("CHEVRON", "contains", "travel_fuel"),
    ("EXXON", "contains", "travel_fuel"),
    ("BP#", "contains", "travel_fuel"),
    ("AMOCO", "contains", "travel_fuel"),
    ("DELTA AIR", "contains", "travel_flights_lodging"),
    ("INDIGO", "contains", "travel_flights_lodging"),
    ("MARRIOTT", "contains", "travel_flights_lodging"),
    ("PARKING", "contains", "travel_parking_transit"),
    # Utilities, Internet & Phone
    ("COMCAST", "contains", "internet_phone"),
    ("XFINITY", "contains", "internet_phone"),
    ("VERIZON", "contains", "internet_phone"),
    ("AT&T", "contains", "internet_phone"),
    ("T-MOBILE", "contains", "internet_phone"),
    ("PG&E", "contains", "utilities_bills"),
    ("ELECTRIC", "contains", "utilities_bills"),
    ("UTIL", "contains", "utilities_bills"),
    # Home Improvement, Pets, Fitness, ATM
    ("HOME DEPOT", "contains", "home_improvement"),
    ("LOWES", "contains", "home_improvement"),
    ("CHEWY", "contains", "pets"),
    ("PETCO", "contains", "pets"),
    ("PETSMART", "contains", "pets"),
    ("PLANET FITNESS", "contains", "fitness_wellness"),
    ("EQUINOX", "contains", "fitness_wellness"),
    ("ATM WITHDRAWAL", "contains", "cash_atm"),
    # Dining & Coffee
    ("STARBUCKS", "contains", "coffee_bars"),
    ("DUNKIN", "contains", "coffee_bars"),
    ("CHIPOTLE", "contains", "restaurants_dining"),
    ("PIZZERIA", "contains", "restaurants_dining"),
    ("RESTAURANT", "contains", "restaurants_dining"),
    ("CAFE", "contains", "coffee_bars"),
    # Shopping
    ("AMAZON", "contains", "shopping_lifestyle"),
    ("TARGET", "contains", "shopping_lifestyle"),
    ("WALMART", "contains", "shopping_lifestyle"),
    ("WAL-MART", "contains", "shopping_lifestyle"),
    # Healthcare & Insurance
    ("CVS", "contains", "healthcare"),
    ("WALGREENS", "contains", "healthcare"),
    ("PHARMACY", "contains", "healthcare"),
    ("GEICO", "contains", "insurance"),
    ("STATE FARM", "contains", "insurance"),
    # Fees & Interest
    ("LATE FEE", "contains", "fees_interest"),
    ("ANNUAL FEE", "contains", "fees_interest"),
    ("INTEREST CHARGE", "contains", "fees_interest"),
)

_SEMANTIC_KEYWORD_WEIGHTS: tuple[tuple[str, tuple[tuple[str, int], ...]], ...] = (
    (
        "restaurants_dining",
        (
            ("BAR & GRILL", 3),
            ("GRILL", 2),
            ("BISTRO", 2),
            ("TACO", 2),
            ("SUSHI", 2),
            ("PIZZA", 2),
            ("PIZZERIA", 2),
            ("CREPES", 2),
            ("BAKERY", 2),
            ("KITCHEN", 2),
            ("DINER", 2),
            ("BURGER", 2),
            ("THAI", 2),
            ("INDIAN", 2),
            ("RAMEN", 2),
            ("STEAKHOUSE", 2),
            ("PUB", 2),
            ("EATERY", 2),
            ("NOODLE", 2),
            ("CURRY", 2),
        ),
    ),
    (
        "groceries",
        (
            ("GROCERY", 2),
            ("MARKET", 2),
            ("SUPERMARKET", 2),
            ("FRESH", 2),
            ("FOODS", 2),
            ("PRODUCE", 2),
            ("MART", 2),
            ("TRADER", 2),
            ("ORGANIC", 2),
        ),
    ),
    (
        "personal_care",
        (
            ("MASSAGE", 2),
            ("SALON", 2),
            ("SPA", 2),
            ("BARBER", 2),
            ("NAIL", 2),
            ("HAIR", 2),
            ("BEAUTY", 2),
            ("SKIN", 2),
        ),
    ),
    (
        "travel_flights_lodging",
        (
            ("NATL PARK", 3),
            ("AIRLINE", 2),
            ("AIRWAYS", 2),
            ("FLIGHT", 2),
            ("HOTEL", 2),
            ("RESORT", 2),
            ("AIRBNB", 2),
            ("LODGE", 2),
            ("TOURISM", 2),
            ("PARK", 1),
        ),
    ),
    (
        "travel_fuel",
        (
            ("FUEL", 2),
            ("GAS", 2),
            ("PETROL", 2),
            ("EXXON", 2),
            ("MOBIL", 2),
            ("VALERO", 2),
            ("SUNOCO", 2),
            ("SPEEDWAY", 2),
            ("MARATHON", 2),
        ),
    ),
    (
        "healthcare",
        (
            ("URGENT CARE", 3),
            ("CLINIC", 2),
            ("DENTAL", 2),
            ("DENTIST", 2),
            ("HOSPITAL", 2),
            ("MEDICAL", 2),
            ("DOCTOR", 2),
            ("OPTICAL", 2),
            ("VISION", 2),
            ("LABS", 2),
        ),
    ),
    (
        "auto_maintenance",
        (
            ("CAR WASH", 3),
            ("AUTO", 2),
            ("TIRE", 2),
            ("LUBE", 2),
            ("MOTORS", 2),
            ("MECHANIC", 2),
            ("TRANSMISSION", 2),
            ("BRAKE", 2),
        ),
    ),
    (
        "internal_transfer",
        (
            ("ONLINE PAYMENT", 3),
            ("TRANSFER TO", 3),
            ("TRANSFER FROM", 3),
            ("CCPYMT", 2),
            ("EPAY", 2),
            ("EPAYMENT", 2),
            ("AUTOPAY", 2),
        ),
    ),
    (
        "inv_dividends_interest",
        (
            ("INTEREST PAID", 3),
            ("MONTHLY INTEREST", 3),
        ),
    ),
    (
        "fees_interest",
        (
            ("LATE FEE", 3),
            ("FINANCE CHARGE", 3),
            ("WIRE FEE", 3),
            ("OVERDRAFT", 2),
        ),
    ),
)


def _compile_keyword_pattern(keyword: str) -> re.Pattern[str]:
    escaped = re.escape(keyword)
    plural_suffix = "" if " " in keyword or keyword.endswith("S") else "S?"
    return re.compile(rf"(?<![A-Z0-9]){escaped}{plural_suffix}(?![A-Z0-9])")


_COMPILED_SEMANTIC_RULES: tuple[tuple[str, tuple[tuple[re.Pattern[str], int], ...]], ...] = tuple(
    (
        category_id,
        tuple((_compile_keyword_pattern(kw), weight) for kw, weight in keywords),
    )
    for category_id, keywords in _SEMANTIC_KEYWORD_WEIGHTS
)

_REAPPLIABLE_SOURCES: frozenset[str] = frozenset({"uncategorized", "system_rule", "predicted"})


def _matches(pattern: str, match_type: str, haystack: str) -> bool:
    norm_pat = pattern.strip().upper()
    if not norm_pat or not haystack:
        return False
    if match_type == "equals":
        return haystack == norm_pat
    if match_type == "prefix":
        return haystack.startswith(norm_pat)
    return norm_pat in haystack


def predict_category(
    raw_description: str,
    normalized_merchant: str,
) -> tuple[str, int] | None:
    """Deterministic weighted keyword/token semantic predictor for unseen merchants.

    Returns (category_id, score) for the highest-scoring semantic match, or None.
    """
    combined = " ".join(
        part
        for part in (normalized_merchant.strip().upper(), raw_description.strip().upper())
        if part
    )
    if not combined:
        return None
    normalized_text = re.sub(r"\s+", " ", combined)

    best_category: str | None = None
    best_score = 0
    for category_id, compiled_keywords in _COMPILED_SEMANTIC_RULES:
        score = sum(
            weight
            for pattern, weight in compiled_keywords
            if pattern.search(normalized_text) is not None
        )
        if score > best_score:
            best_score = score
            best_category = category_id

    if best_category is None:
        return None
    return best_category, best_score


def categorize_description(
    raw_description: str,
    normalized_merchant: str,
    user_rules: Sequence[RuleRow] = (),
) -> tuple[str, str, bool, str | None]:
    """Categorize a transaction description using user rules, system rules, then semantic predictor.

    Returns (category_id, source, needs_review, review_reason).
    """
    raw_upper = raw_description.strip().upper()
    merchant_upper = normalized_merchant.strip().upper()

    ordered_rules = sorted(
        (r for r in user_rules if r.is_active),
        key=lambda r: (r.priority, r.created_at),
    )
    for rule in ordered_rules:
        if _matches(rule.pattern, rule.match_type, merchant_upper) or _matches(
            rule.pattern, rule.match_type, raw_upper
        ):
            return rule.category_id, "rule", False, None

    for pattern, match_type, category_id in SYSTEM_MERCHANT_RULES:
        if _matches(pattern, match_type, merchant_upper) or _matches(
            pattern, match_type, raw_upper
        ):
            # P2P payments (Zelle, Venmo, Cash App, PayPal) are flagged for 1-click review
            # so you can confirm or re-tag the real purpose (e.g., split dinner, rent, contractor).
            if category_id in {"p2p_zelle", "p2p_venmo", "p2p_cashapp_paypal"}:
                return category_id, "system_rule", True, "low_confidence"
            return category_id, "system_rule", False, None

    prediction = predict_category(raw_description, normalized_merchant)
    if prediction is not None:
        predicted_category_id, _score = prediction
        return predicted_category_id, "predicted", True, "low_confidence"

    return "uncategorized", "uncategorized", True, "uncategorized"


def reapply_categorization(vault: Vault) -> dict[str, int]:
    """Re-run categorization over non-manual transactions without overwriting user/rule tags."""
    scanned = 0
    updated = 0
    with vault.write() as conn:
        repos = Repos(conn)
        user_rules = repos.list_active_rules()
        for tx in repos.list_transactions():
            if tx.categorization_source not in _REAPPLIABLE_SOURCES:
                continue
            scanned += 1
            category_id, source, needs_review, review_reason = categorize_description(
                tx.raw_description,
                tx.normalized_merchant,
                user_rules,
            )
            if (
                category_id != tx.category_id
                or source != tx.categorization_source
                or needs_review != tx.needs_review
                or review_reason != tx.review_reason
            ):
                repos.update_transaction_category(
                    tx.tx_id,
                    category_id=category_id,
                    source=source,
                    needs_review=needs_review,
                    review_reason=review_reason,
                )
                updated += 1

        vault.append_audit(
            conn,
            "rules_reapplied",
            payload={"scanned": scanned, "updated": updated},
        )

    return {"scanned": scanned, "updated": updated}


def categorize_and_learn(
    vault: Vault,
    tx_id: str,
    category_id: str,
    *,
    create_rule: bool = True,
) -> tuple[str | None, int]:
    """Apply a user category correction, optionally create a rule, and recategorize matches.

    Returns (rule_id, retroactive_count).
    """
    with vault.write() as conn:
        repos = Repos(conn)
        tx = repos.get_transaction(tx_id)
        if tx is None:
            msg = f"Transaction not found: {tx_id}"
            raise KeyError(msg)

        category = repos.get_category(category_id)
        if category is None or not category.is_active:
            msg = f"Unknown category: {category_id}"
            raise ValueError(msg)
        if category.is_container:
            msg = f"Cannot assign container category: {category_id}"
            raise ValueError(msg)

        repos.update_transaction_category(
            tx_id,
            category_id=category_id,
            source="user",
            needs_review=False,
            review_reason=None,
        )

        created_rule_id: str | None = None
        retroactive_count = 0
        pattern = tx.normalized_merchant.strip().upper()

        if create_rule and pattern:
            existing_rules = repos.list_active_rules()
            matching_rule = next(
                (
                    r
                    for r in existing_rules
                    if r.match_type == "contains"
                    and r.pattern.strip().upper() == pattern
                    and r.category_id == category_id
                ),
                None,
            )
            if matching_rule is None:
                created = repos.create_rule(
                    NewCategorizationRule(
                        pattern=pattern,
                        match_type="contains",
                        category_id=category_id,
                        source="user",
                        priority=10,
                    )
                )
                created_rule_id = created.rule_id
            else:
                created_rule_id = matching_rule.rule_id

            uncategorized_txs = repos.list_transactions(category_id="uncategorized")
            for other in uncategorized_txs:
                if other.tx_id == tx_id:
                    continue
                if (
                    pattern in other.normalized_merchant.upper()
                    or pattern in other.raw_description.upper()
                ):
                    repos.update_transaction_category(
                        other.tx_id,
                        category_id=category_id,
                        source="rule",
                        needs_review=False,
                        review_reason=None,
                    )
                    repos.increment_rule_hit(created_rule_id)
                    retroactive_count += 1

        vault.append_audit(
            conn,
            "tx_categorized",
            subject_id=tx_id,
            payload={
                "category_id": category_id,
                "rule_id": created_rule_id,
                "retroactive_count": retroactive_count,
            },
        )

    return created_rule_id, retroactive_count


def apply_correction_and_learn(
    vault: Vault,
    tx_id: str,
    category_id: str,
    *,
    create_rule: bool = True,
) -> tuple[bool, int]:
    """Compatibility wrapper returning (rule_created, retroactive_count)."""
    rule_id, retro_count = categorize_and_learn(
        vault,
        tx_id,
        category_id,
        create_rule=create_rule,
    )
    return rule_id is not None, retro_count
