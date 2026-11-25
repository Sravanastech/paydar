"""Paydar offline financial advisor and zero-trust outbound privacy firewall."""

from paydar.advisor.engine import (
    FinancialHealthReport,
    Recommendation,
    ResearchTopic,
    compute_financial_health,
)
from paydar.advisor.privacy import (
    CategoryBucket,
    CoarsenMode,
    LeakCheckResult,
    LeakViolation,
    OutboundPayloadV1,
    build_outbound_payload,
    coarsen_cents,
    verify_no_leaks,
)

__all__ = [
    "CategoryBucket",
    "CoarsenMode",
    "FinancialHealthReport",
    "LeakCheckResult",
    "LeakViolation",
    "OutboundPayloadV1",
    "Recommendation",
    "ResearchTopic",
    "build_outbound_payload",
    "coarsen_cents",
    "compute_financial_health",
    "verify_no_leaks",
]
