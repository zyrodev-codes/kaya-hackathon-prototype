"""Confidence from real signals (Execution_Plan 3.5).

The formula is the one in the plan and in `ConfidenceBreakdown`:  C = 0.40 G + 0.30 S + 0.20 V - 0.10 P,  escalate below 0.75.
Every factor is measured from what a run actually did, and the raw counts are stored next to it in `signals` so a reader can see
where a number came from:

G  grounding        verified citations / citations in the output
S  consensus        mean of the independent checks that were run (1 = agree, 0.5 = partly, 0 = conflict)
V  verification     required values found / required values
P  penalty          scope gaps, ambiguities, nulls and unverified values / the items they could apply to

When a factor has nothing to measure, it takes the value that means "nothing was found wrong": no citations means nothing is claimed
that needs a source (G = 1), no independent check means nothing disagreed (S = 1, with `checks` = 0 recorded so the reader can see it
was not corroborated), nothing required means nothing missing (V = 1), no items means no penalty (P = 0). Those four defaults are the
only constants in this module and the only place in the code base where a confidence factor may be written as a literal.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, Optional, Sequence

from amber.specialists.base import CitationSpan, ConfidenceBreakdown

NOTHING_WRONG_FOUND = 1.0   # G, S and V when there is nothing to measure
NO_PENALTY = 0.0            # P when there are no items it could apply to

AGREE, PARTLY_AGREE, CONFLICT = 1.0, 0.5, 0.0


def grounding(citations: Sequence[CitationSpan]) -> float:
    if not citations:
        return NOTHING_WRONG_FOUND
    return sum(1 for c in citations if c.verified) / len(citations)


def consensus(checks: Sequence[float]) -> float:
    return sum(checks) / len(checks) if checks else NOTHING_WRONG_FOUND


def completeness(found: int, required: int) -> float:
    return min(1.0, max(0, found) / required) if required > 0 else NOTHING_WRONG_FOUND


def penalty(issues: int, items: int) -> float:
    return min(1.0, max(0, issues) / items) if items > 0 else NO_PENALTY


def from_signals(*, citations: Sequence[CitationSpan] = (), checks: Sequence[float] = (), found: int = 0, required: int = 0,
                 issues: int = 0, items: int = 0, extra: Optional[Dict[str, Any]] = None) -> ConfidenceBreakdown:
    """Build the breakdown from measurements. `extra` adds explanatory signals (for example which check disagreed)."""
    cites = list(citations)
    verified = sum(1 for c in cites if c.verified)
    result = ConfidenceBreakdown.calculate(
        grounding_ratio=grounding(cites),
        specialist_consensus=consensus(checks),
        parameter_verification_ratio=completeness(found, required),
        ambiguity_penalty=penalty(issues, items),
    )
    result.signals = {
        "citations_verified": verified, "citations_total": len(cites),
        "independent_checks": len(checks), "check_results": list(checks),
        "required_found": found, "required_total": required,
        "issues": issues, "items_considered": items,
        **(extra or {}),
    }
    return result


def scored(**signals: Any) -> Dict[str, Any]:
    """Keyword arguments for ToolResult: `ToolResult(output=..., **scored(citations=cites))`."""
    breakdown = from_signals(**signals)
    return {"confidence": breakdown.composite_score, "confidence_breakdown": breakdown.model_dump(mode="json")}


def rescored_for_citations(breakdown: Dict[str, Any], citations_verified: int, citations_total: int) -> Dict[str, Any]:
    """The same breakdown with G recomputed from a later citation check (the conductor re-verifies every quote)."""
    signals = dict(breakdown.get("signals") or {})
    g = citations_verified / citations_total if citations_total else NOTHING_WRONG_FOUND
    updated = ConfidenceBreakdown.calculate(
        grounding_ratio=g, specialist_consensus=breakdown["specialist_consensus"],
        parameter_verification_ratio=breakdown["parameter_verification_ratio"], ambiguity_penalty=breakdown["ambiguity_penalty"])
    updated.signals = {**signals, "citations_verified": citations_verified, "citations_total": citations_total}
    return updated.model_dump(mode="json")
