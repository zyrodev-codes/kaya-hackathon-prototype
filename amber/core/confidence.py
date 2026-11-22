"""Mathematical Confidence Scoring Engine for Amber Computer.

Implements the four-factor composite confidence formula per docs/AI_ARCHITECTURE.md Section 6:
    C = 0.40 * G + 0.30 * S + 0.20 * V - 0.10 * P

Classifies operational actions into:
- AUTONOMOUS_EXECUTION_ALLOWED (C >= 0.90)
- ADVISORY_WARNING_FLAGGED (0.75 <= C < 0.90)
- MANDATORY_HUMAN_ESCALATION (C < 0.75)
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field

from amber.specialists.base import ConfidenceBreakdown

# Re-export for core consumers
ConfidenceScore = ConfidenceBreakdown


class ConfidenceThreshold(str, Enum):
    AUTONOMOUS = "AUTONOMOUS_EXECUTION_ALLOWED"
    ADVISORY = "ADVISORY_WARNING_FLAGGED"
    ESCALATE = "MANDATORY_HUMAN_ESCALATION"


def calculate_composite_confidence(
    grounding_ratio: float = 1.0,
    specialist_consensus: float = 1.0,
    parameter_verification_ratio: float = 1.0,
    ambiguity_penalty: float = 0.0,
    action_tier: int = 1,
) -> ConfidenceBreakdown:
    """Calculate mathematically grounded confidence score and operational threshold.

    Args:
        grounding_ratio: G in [0.0, 1.0], proportion of factual claims with valid source citations.
        specialist_consensus: S in [0.0, 1.0], agreement index across evaluating specialists.
        parameter_verification_ratio: V in [0.0, 1.0], proportion of mandatory parameters matched.
        ambiguity_penalty: P in [0.0, 1.0], penalty for lead time spreads and scope exclusions.
        action_tier: 1 (Read), 2 (Workspace Mutation), 3 (Non-Reversible Contractual Side-Effect).

    Returns:
        ConfidenceBreakdown with composite score and action advisory string.
    """
    g = max(0.0, min(1.0, float(grounding_ratio)))
    s = max(0.0, min(1.0, float(specialist_consensus)))
    v = max(0.0, min(1.0, float(parameter_verification_ratio)))
    p = max(0.0, min(1.0, float(ambiguity_penalty)))

    # Zero-hallucination guardrail check: if G < 0.85, penalize heavily
    if g < 0.85:
        p = min(1.0, p + 0.25)

    raw_score = (0.40 * g) + (0.30 * s) + (0.20 * v) - (0.10 * p)
    score = round(max(0.0, min(1.0, raw_score)), 3)

    # Operational advisory boundary
    if action_tier == 3:
        # Tier 3 actions always mandate human approval regardless of confidence
        advisory = "TIER_3_MANDATORY_HUMAN_APPROVAL_GATE"
    elif score >= 0.90:
        advisory = ConfidenceThreshold.AUTONOMOUS.value
    elif score >= 0.75:
        advisory = ConfidenceThreshold.ADVISORY.value
    else:
        advisory = ConfidenceThreshold.ESCALATE.value

    return ConfidenceBreakdown(
        grounding_ratio=round(g, 3),
        specialist_consensus=round(s, 3),
        parameter_verification_ratio=round(v, 3),
        ambiguity_penalty=round(p, 3),
        composite_score=score,
        action_advisory=advisory,
    )


def compute_specialist_consensus(evaluations: List[Dict[str, Any]]) -> float:
    """Compute consensus index S across multiple specialist evaluations.

    S = 1.0 - (conflicting_evaluations / total_evaluations)
    """
    if len(evaluations) <= 1:
        return 1.0

    # Extract target recommendations
    recommendations = [e.get("recommended_vendor") or e.get("vendor_name") for e in evaluations]
    unique_recs = set(r for r in recommendations if r)
    if len(unique_recs) <= 1:
        return 1.0

    conflicts = len(unique_recs) - 1
    consensus = 1.0 - (conflicts / len(evaluations))
    return round(max(0.0, min(1.0, consensus)), 3)


def compute_ambiguity_penalty(
    min_weeks: float,
    mode_weeks: float,
    max_weeks: float,
    unpriced_exclusions_count: int = 0,
    total_scope_items: int = 5,
) -> float:
    """Compute ambiguity penalty P based on lead-time spread and scope exclusions.

    P = 0.5 * ((L_max - L_min) / L_mode) + 0.5 * (unpriced_exclusions / total_scope_items)
    """
    if mode_weeks <= 0:
        lead_time_spread = 0.0
    else:
        spread = max(0.0, max_weeks - min_weeks)
        lead_time_spread = min(1.0, spread / mode_weeks)

    exclusion_ratio = 0.0
    if total_scope_items > 0:
        exclusion_ratio = min(1.0, unpriced_exclusions_count / total_scope_items)

    penalty = 0.5 * lead_time_spread + 0.5 * exclusion_ratio
    return round(max(0.0, min(1.0, penalty)), 3)
