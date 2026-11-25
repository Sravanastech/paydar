"""Deterministic rule-based transaction categorization and user correction learning."""

from __future__ import annotations

from collections.abc import Sequence

from paydar.store.repos import CategorizationRuleRow, NewCategorizationRule, Repos
from paydar.store.vault import Vault

RuleRow = CategorizationRuleRow

SYSTEM_MERCHANT_RULES: tuple[tuple[str, str, str], ...] = (
    # Income
    ("DIRECT DEPOSIT", "contains", "income_paycheck"),
    ("PAYROLL", "contains", "income_paycheck"),
    ("DIR DEP", "contains", "income_paycheck"),
    ("CASHBACK", "contains", "rewards_cashback"),
    ("REWARDS CREDIT", "contains", "rewards_cashback"),
    # Housing
    ("RENT", "contains", "housing_rent"),
    ("APARTMENT", "contains", "housing_rent"),
    ("APTS", "contains", "housing_rent"),
    ("MORTGAGE", "contains", "housing_rent"),
    # Groceries
    ("WHOLE FOODS", "contains", "groceries"),
    ("WHOLEFDS", "contains", "groceries"),
    ("TRADER JOE", "contains", "groceries"),
    ("KROGER", "contains", "groceries"),
    ("COSTCO", "contains", "groceries"),
    ("HEB", "contains", "groceries"),
    ("SAFEWAY", "contains", "groceries"),
    ("PUBLIX", "contains", "groceries"),
    # P2P Payments (Zelle, Venmo, Cash App, PayPal)
    ("ZELLE", "contains", "p2p_zelle"),
    ("VENMO", "contains", "p2p_venmo"),
    ("CASH APP", "contains", "p2p_cashapp_paypal"),
    ("CASHAPP", "contains", "p2p_cashapp_paypal"),
    ("PAYPAL", "contains", "p2p_cashapp_paypal"),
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
    # Memberships & News
    ("AMAZON PRIME", "contains", "sub_memberships"),
    ("DASHPASS", "contains", "sub_memberships"),
    ("UBER ONE", "contains", "sub_memberships"),
    ("NYTIMES", "contains", "sub_news_media"),
    ("SUBSTACK", "contains", "sub_news_media"),
    # Streaming & Entertainment
    ("NETFLIX", "contains", "ent_streaming"),
    ("SPOTIFY", "contains", "ent_streaming"),
    ("HULU", "contains", "ent_streaming"),
    ("HBOMAX", "contains", "ent_streaming"),
    ("DISNEY PLUS", "contains", "ent_streaming"),
    ("YOUTUBE PREMIUM", "contains", "ent_streaming"),
    ("AMC THEATRES", "contains", "ent_movies_events"),
    ("STEAM GAMES", "contains", "ent_games"),
    # Travel & Fuel
    ("UBER", "contains", "travel_rideshare_taxi"),
    ("LYFT", "contains", "travel_rideshare_taxi"),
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
    ("DOORDASH", "contains", "restaurants_dining"),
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
    ("INTEREST", "contains", "fees_interest"),
)


def _matches(pattern: str, match_type: str, haystack: str) -> bool:
    norm_pat = pattern.strip().upper()
    if not norm_pat or not haystack:
        return False
    if match_type == "equals":
        return haystack == norm_pat
    if match_type == "prefix":
        return haystack.startswith(norm_pat)
    return norm_pat in haystack


def categorize_description(
    raw_description: str,
    normalized_merchant: str,
    user_rules: Sequence[RuleRow] = (),
) -> tuple[str, str, bool, str | None]:
    """Categorize a transaction description using user rules first, then system rules.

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

    return "uncategorized", "uncategorized", True, "uncategorized"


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
