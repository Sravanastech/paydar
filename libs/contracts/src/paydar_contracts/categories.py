"""Two-level category hierarchy, subscription types, and legacy enum compatibility (ADR-17, ADR-18)."""

from __future__ import annotations

from collections.abc import Iterable
from enum import StrEnum
from typing import Literal, NamedTuple

GroupKey = Literal["income", "needs", "wants", "savings", "debt", "transfer", "unassigned"]


class SeedCategory(NamedTuple):
    category_id: str
    name: str
    parent_id: str | None
    is_container: bool
    group_key: GroupKey | None
    sort_order: int


class SeedSubscriptionType(NamedTuple):
    subscription_type_id: str
    name: str
    sort_order: int


SEED_CATEGORIES: tuple[SeedCategory, ...] = (
    # Parentless leaves
    SeedCategory("uncategorized", "Uncategorized", None, False, "unassigned", 0),
    SeedCategory("income_paycheck", "Paycheck & Salary", None, False, "income", 10),
    SeedCategory("income_side_hustle", "Side Hustle & Freelance", None, False, "income", 15),
    SeedCategory("rewards_cashback", "Rewards & Cashback", None, False, "income", 20),
    SeedCategory("p2p_reimbursement", "Reimbursements & Splits", None, False, "income", 25),
    SeedCategory("housing_rent", "Housing & Rent", None, False, "needs", 30),
    SeedCategory("housing_hoa", "HOA & Property Fees", None, False, "needs", 32),
    SeedCategory("home_improvement", "Home Improvement & Services", None, False, "needs", 35),
    SeedCategory("groceries", "Groceries", None, False, "needs", 40),
    SeedCategory("utilities_bills", "Utilities & Bills", None, False, "needs", 50),
    SeedCategory("internet_phone", "Internet & Mobile Phone", None, False, "needs", 55),
    SeedCategory("healthcare", "Healthcare & Pharmacy", None, False, "needs", 60),
    SeedCategory("insurance", "Insurance", None, False, "needs", 70),
    SeedCategory("taxes", "Taxes", None, False, "needs", 80),
    SeedCategory("education_childcare", "Education & Childcare", None, False, "needs", 90),
    SeedCategory("pets", "Pets & Vet", None, False, "needs", 95),
    SeedCategory("business_work", "Business & Work Expenses", None, False, "needs", 98),
    SeedCategory("restaurants_dining", "Restaurants & Dining", None, False, "wants", 100),
    SeedCategory("food_delivery", "Food Delivery (Apps)", None, False, "wants", 102),
    SeedCategory("coffee_bars", "Coffee, Cafes & Bars", None, False, "wants", 105),
    SeedCategory("shopping_lifestyle", "Shopping & Lifestyle", None, False, "wants", 110),
    SeedCategory("clothing_apparel", "Clothing & Apparel", None, False, "wants", 112),
    SeedCategory("electronics_tech", "Electronics & Hardware", None, False, "wants", 115),
    SeedCategory("fitness_wellness", "Fitness & Gym", None, False, "wants", 118),
    SeedCategory("personal_care", "Personal Care", None, False, "wants", 120),
    SeedCategory("gifts_donations", "Gifts & Donations", None, False, "wants", 130),
    SeedCategory("cash_atm", "Cash & ATM", None, False, "wants", 135),
    SeedCategory("fees_interest", "Fees & Interest", None, False, "debt", 140),
    SeedCategory("loans_debt_payment", "Loans & Debt Payment", None, False, "debt", 150),
    SeedCategory("bnpl_installments", "BNPL & Installments", None, False, "debt", 152),
    SeedCategory("student_loans", "Student Loans", None, False, "debt", 155),
    SeedCategory("internal_transfer", "Internal Transfer", None, False, "transfer", 160),
    # Container: P2P Payments (Zelle, Venmo, Cash App, PayPal, Remittances)
    SeedCategory("p2p_transfers", "P2P Payments", None, True, None, 170),
    SeedCategory("p2p_zelle", "Zelle", "p2p_transfers", False, "wants", 171),
    SeedCategory("p2p_venmo", "Venmo", "p2p_transfers", False, "wants", 172),
    SeedCategory("p2p_cashapp_paypal", "Cash App & PayPal", "p2p_transfers", False, "wants", 173),
    SeedCategory(
        "p2p_remittances",
        "Remittances & International",
        "p2p_transfers",
        False,
        "needs",
        174,
    ),
    # Container: Subscriptions & Tech (AI Tools, Cloud/SaaS, Memberships, News, Smart Home)
    SeedCategory("subscriptions_tech", "Subscriptions & Tech", None, True, None, 180),
    SeedCategory("sub_ai_tools", "AI Subscriptions", "subscriptions_tech", False, "wants", 181),
    SeedCategory(
        "sub_software_cloud", "Software & Cloud", "subscriptions_tech", False, "wants", 182
    ),
    SeedCategory(
        "sub_memberships", "Memberships & Delivery", "subscriptions_tech", False, "wants", 183
    ),
    SeedCategory("sub_news_media", "News & Media", "subscriptions_tech", False, "wants", 184),
    SeedCategory(
        "sub_smart_home",
        "Home Security & Smart Home",
        "subscriptions_tech",
        False,
        "needs",
        185,
    ),
    # Container: Auto & Vehicle
    SeedCategory("auto_vehicle", "Auto & Vehicle", None, True, None, 190),
    SeedCategory("auto_loan_payment", "Auto Loan & Lease", "auto_vehicle", False, "debt", 191),
    SeedCategory(
        "auto_maintenance", "Auto Maintenance & Repairs", "auto_vehicle", False, "needs", 192
    ),
    SeedCategory("auto_tolls", "Tolls & E-ZPass", "auto_vehicle", False, "needs", 193),
    # Container: Investments (3 leaves)
    SeedCategory("investments", "Investments", None, True, None, 200),
    SeedCategory(
        "inv_dividends_interest", "Dividends & Interest", "investments", False, "income", 201
    ),
    SeedCategory("inv_contributions", "Contributions", "investments", False, "savings", 202),
    SeedCategory("inv_crypto", "Digital Assets & Crypto", "investments", False, "savings", 203),
    # Container: Travel (5 leaves)
    SeedCategory("travel", "Travel", None, True, None, 210),
    SeedCategory("travel_rideshare_taxi", "Rideshare & Taxi", "travel", False, "wants", 211),
    SeedCategory("travel_fuel", "Fuel", "travel", False, "needs", 212),
    SeedCategory("travel_parking_transit", "Parking & Transit", "travel", False, "needs", 213),
    SeedCategory("travel_flights_lodging", "Flights & Lodging", "travel", False, "wants", 214),
    SeedCategory("travel_ev_charging", "EV Charging", "travel", False, "needs", 215),
    # Container: Entertainment (3 leaves)
    SeedCategory("entertainment", "Entertainment", None, True, None, 220),
    SeedCategory("ent_streaming", "Streaming", "entertainment", False, "wants", 221),
    SeedCategory("ent_movies_events", "Movies & Events", "entertainment", False, "wants", 222),
    SeedCategory("ent_games", "Games", "entertainment", False, "wants", 223),
)

CONTAINER_IDS: frozenset[str] = frozenset(c.category_id for c in SEED_CATEGORIES if c.is_container)
LEAF_IDS: frozenset[str] = frozenset(c.category_id for c in SEED_CATEGORIES if not c.is_container)
CATEGORY_GROUP_BY_ID: dict[str, GroupKey] = {
    c.category_id: c.group_key for c in SEED_CATEGORIES if not c.is_container and c.group_key
}

SEED_SUBSCRIPTION_TYPES: tuple[SeedSubscriptionType, ...] = (
    SeedSubscriptionType("ai_tools", "AI Subscriptions", 5),
    SeedSubscriptionType("streaming_video", "Streaming Video", 10),
    SeedSubscriptionType("streaming_music", "Streaming Music", 20),
    SeedSubscriptionType("software_cloud", "Software & Cloud", 30),
    SeedSubscriptionType("news_media", "News & Media", 40),
    SeedSubscriptionType("fitness_wellness", "Fitness & Wellness", 50),
    SeedSubscriptionType("telecom_internet", "Telecom & Internet", 60),
    SeedSubscriptionType("membership_delivery", "Memberships & Delivery", 70),
    SeedSubscriptionType("other", "Other", 99),
)


class CategoryId(StrEnum):
    """Legacy Phase 0 flat category enum (kept for paydar_eval compatibility until M2 relabel)."""

    UNCATEGORIZED = "uncategorized"
    INCOME_PAYCHECK = "income_paycheck"
    HOUSING_RENT = "housing_rent"
    RESTAURANTS_DINING = "restaurants_dining"
    GROCERIES = "groceries"
    PARKING_TRANSIT = "parking_transit"
    UTILITIES_BILLS = "utilities_bills"
    SAVINGS_INVESTMENTS = "savings_investments"
    LOANS_DEBT_PAYMENT = "loans_debt_payment"
    SUBSCRIPTIONS = "subscriptions"
    SHOPPING_LIFESTYLE = "shopping_lifestyle"
    INTERNAL_TRANSFER = "internal_transfer"
    FEES_INTEREST = "fees_interest"
    HEALTHCARE = "healthcare"
    INSURANCE = "insurance"
    TAXES = "taxes"
    TRAVEL = "travel"
    PERSONAL_CARE = "personal_care"
    GIFTS_DONATIONS = "gifts_donations"
    EDUCATION_CHILDCARE = "education_childcare"
    ENTERTAINMENT = "entertainment"
    INVESTMENT_INCOME = "investment_income"
    REWARDS_CASHBACK = "rewards_cashback"


NOT_LLM_ASSIGNABLE = frozenset({CategoryId.INTERNAL_TRANSFER, CategoryId.LOANS_DEBT_PAYMENT})
LLM_CATEGORY_IDS: tuple[str, ...] = tuple(
    c.value for c in CategoryId if c not in NOT_LLM_ASSIGNABLE
)


def llm_category_ids(active_leaf_ids: Iterable[str]) -> tuple[str, ...]:
    """Return sorted active leaf category ids assignable by the LLM."""
    excluded = {"internal_transfer", "loans_debt_payment"}
    return tuple(sorted(cid for cid in active_leaf_ids if cid not in excluded))
