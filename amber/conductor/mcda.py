"""Lexicographic Multi-Criteria Decision Analysis (MCDA) Conflict Resolver.

Arbitrates competing specialist recommendations according to the strict construction priority hierarchy:
Priority 1: Code Compliance & Life-Safety (Spec Inspector), non-negotiable.
Priority 2: Critical Path Schedule Feasibility (CPM Forecaster), a bid with negative float is out.
Priority 3: Commercial: the leveled price must fit the budget and be fully priced; the lowest adjusted price wins.

If no bid survives, the result is ``NO_AWARD`` with the reasons and an escalation: nothing is invented
(no placeholder bid id, lead time or amount) and no purchase order may be drafted from it.
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field

from amber.specialists.base import CitationSpan, ConfidenceBreakdown
from amber.specialists.confidence import AGREE, CONFLICT, PARTLY_AGREE, completeness, consensus, penalty
from amber.specialists.spec_inspector import SpecComplianceAuditOutput
from amber.specialists.bid_analyst import BidLevelingOutput, NormalizedBidRecord
from amber.specialists.schedule_forecaster import ScheduleForecastOutput, VendorScheduleEvaluation


class VendorDisqualificationRecord(BaseModel):
    """Formal audit record documenting why an inferior or non-compliant vendor was rejected."""

    vendor_name: str
    bid_id: str
    disqualification_reason: str
    disqualifying_specialist: Literal["spec_inspector", "cpm_schedule_forecaster", "bid_procurement_analyst"]
    specific_violation: str
    spec_or_schedule_citation: CitationSpan


class ConductorArbitrationOutput(BaseModel):
    """Final multi-criteria trade-off resolution and vendor award recommendation."""

    package_name: str
    award_status: Literal["AWARDED", "NO_AWARD"] = "AWARDED"
    winning_vendor: Optional[str] = None
    winning_bid_id: Optional[str] = None
    total_approved_amount_usd: Optional[float] = None
    confirmed_lead_time_weeks: Optional[int] = None
    projected_float_days: Optional[int] = None
    disqualified_candidates: List[VendorDisqualificationRecord]
    arbitration_rationale: str
    decision_confidence: float = Field(ge=0.0, le=1.0)
    confidence_breakdown: ConfidenceBreakdown
    requires_tier_3_human_gate: bool = Field(default=True, description="Enforces human approval before PO commitment")
    escalation_reason: Optional[str] = None
    escalation_options: List[str] = Field(default_factory=list)
    cross_specialist_notes: List[str] = Field(default_factory=list, description="Where two specialists pointed at different vendors, and how the recorded rules settled it (3.6)")
    specialist_disagreements: List[Dict[str, Any]] = Field(default_factory=list, description="Disagreements between specialists that no rule settled: a person decides")


def _money(v: float) -> str:
    return f"${v:,.2f}"


class MCDAConflictResolver:
    """Multi-Criteria Decision Analysis Engine for Construction Procurement."""

    @staticmethod
    def _decision_confidence(inputs, *, checks, found, required, issues, items, extra=None) -> ConfidenceBreakdown:
        """The decision is only as well grounded as the specialist results it rests on: G and V are the lowest of the `inputs` (their breakdowns),
        so one unverified quote in the winner's audit lowers the decision. S comes from the cross-specialist checks, P from the issues found."""
        result = ConfidenceBreakdown.calculate(
            grounding_ratio=min(p.grounding_ratio for p in inputs),
            specialist_consensus=consensus(checks),
            parameter_verification_ratio=min([completeness(found, required)] + [p.parameter_verification_ratio for p in inputs]),
            ambiguity_penalty=penalty(issues, items),
        )
        result.signals = {"specialist_groundings": [p.grounding_ratio for p in inputs], "independent_checks": len(checks), "check_results": list(checks),
                          "required_found": found, "required_total": required, "issues": issues, "items_considered": items, **(extra or {})}
        return result

    @classmethod
    def resolve_tradeoffs(
        cls,
        spec_audits: Dict[str, SpecComplianceAuditOutput],
        bid_leveling: BidLevelingOutput,
        schedule_forecast: ScheduleForecastOutput,
        package_name: Optional[str] = None,
        budget_usd: Optional[float] = None,
        resolutions: Optional[Dict[str, str]] = None,
    ) -> ConductorArbitrationOutput:
        resolutions = resolutions or {}
        pkg = package_name or bid_leveling.package_name
        budget = budget_usd if budget_usd is not None else bid_leveling.allocated_budget_usd

        disqualified: List[VendorDisqualificationRecord] = []
        eligible: List[Dict[str, Any]] = []

        # Exact matches only: audits and schedule evaluations are looked up by bid id / vendor name.
        audits_by_bid = {a.bid_or_submittal_id: a for a in spec_audits.values()}
        sched_by_vendor = {ev.vendor_name: ev for ev in schedule_forecast.vendor_evaluations}

        for bid in bid_leveling.normalized_bids:
            audit = audits_by_bid.get(bid.bid_id)
            sched: Optional[VendorScheduleEvaluation] = sched_by_vendor.get(bid.vendor_name)

            # ---- Priority 1: code compliance and life safety (binary filter)
            if audit is None:
                disqualified.append(VendorDisqualificationRecord(
                    vendor_name=bid.vendor_name, bid_id=bid.bid_id,
                    disqualification_reason="Priority 1 Unverified: no specification audit exists for this bid.",
                    disqualifying_specialist="spec_inspector",
                    specific_violation="The bid was not audited against the specification, so compliance cannot be confirmed.",
                    spec_or_schedule_citation=bid.raw_quote_citation,
                ))
                continue
            if not audit.overall_compliant:
                critical = [
                    p for p in audit.parameter_evaluations
                    if not p.is_compliant and p.severity_if_failed in ("LIFE_SAFETY_CRITICAL", "CODE_VIOLATION")
                ]
                unverified = [p for p in audit.parameter_evaluations if p.vendor_offered == "UNVERIFIED_IN_CONTEXT"]
                culprits = critical or unverified or audit.parameter_evaluations[:1]
                disqualified.append(VendorDisqualificationRecord(
                    vendor_name=bid.vendor_name, bid_id=bid.bid_id,
                    disqualification_reason=(
                        f"Priority 1 Failure: non-compliant with mandatory {audit.spec_section} {audit.spec_title} requirements."
                        if critical else
                        f"Priority 1 Unverified: the bid does not state requirements of {audit.spec_section} {audit.spec_title}."
                    ),
                    disqualifying_specialist="spec_inspector",
                    specific_violation="; ".join(f"{p.parameter_name}: {p.discrepancy_explanation or 'non-compliant'}" for p in culprits),
                    spec_or_schedule_citation=culprits[0].spec_citation,
                ))
                continue

            # ---- Priority 2: schedule feasibility (hard limit)
            if sched is not None and sched.total_float_remaining_days < 0:
                disqualified.append(VendorDisqualificationRecord(
                    vendor_name=bid.vendor_name, bid_id=bid.bid_id,
                    disqualification_reason=(
                        f"Priority 2 Failure: lead time of {sched.lead_time_distribution.most_likely_mode_weeks} weeks "
                        f"causes negative total float ({sched.total_float_remaining_days} days)."
                    ),
                    disqualifying_specialist="cpm_schedule_forecaster",
                    specific_violation=sched.critical_path_impact_statement,
                    spec_or_schedule_citation=schedule_forecast.p6_schedule_citation,
                ))
                continue

            # ---- Priority 3 gate: the bid must be fully priced and fit the budget
            if bid.unpriced_spec_gaps:
                disqualified.append(VendorDisqualificationRecord(
                    vendor_name=bid.vendor_name, bid_id=bid.bid_id,
                    disqualification_reason="Priority 3 Failure: the bid cannot be leveled; it leaves specification gaps unpriced.",
                    disqualifying_specialist="bid_procurement_analyst",
                    specific_violation=" ".join(bid.unpriced_spec_gaps),
                    spec_or_schedule_citation=bid.raw_quote_citation,
                ))
                continue
            if bid.adjusted_total_usd > budget:
                disqualified.append(VendorDisqualificationRecord(
                    vendor_name=bid.vendor_name, bid_id=bid.bid_id,
                    disqualification_reason=(
                        f"Priority 3 Failure: leveled price {_money(bid.adjusted_total_usd)} exceeds the "
                        f"{_money(budget)} budget by {_money(bid.adjusted_total_usd - budget)}."
                    ),
                    disqualifying_specialist="bid_procurement_analyst",
                    specific_violation=f"Adjusted total {_money(bid.adjusted_total_usd)} vs budget {_money(budget)}.",
                    spec_or_schedule_citation=bid.raw_quote_citation,
                ))
                continue

            eligible.append({"bid": bid, "audit": audit, "sched": sched})

        # ---- Outcome
        if not eligible:
            reasons = "; ".join(f"{d.vendor_name}: {d.disqualification_reason}" for d in disqualified)
            # The specialists agree that nothing can be awarded (every bid was ruled out by a recorded reason); the decision itself is missing.
            inputs = [a.confidence_breakdown for a in spec_audits.values()] + [bid_leveling.confidence_breakdown, schedule_forecast.confidence_breakdown]
            confidence = cls._decision_confidence(inputs, checks=[AGREE], found=0, required=1, issues=len(disqualified), items=len(bid_leveling.normalized_bids))
            return ConductorArbitrationOutput(
                package_name=pkg,
                award_status="NO_AWARD",
                disqualified_candidates=disqualified,
                arbitration_rationale=(
                    f"NO AWARD for {pkg}: every bid was disqualified. {reasons} "
                    f"A human decision is required; no vendor, amount or lead time has been assumed."
                ),
                decision_confidence=confidence.composite_score,
                confidence_breakdown=confidence,
                requires_tier_3_human_gate=True,
                escalation_reason="No bid satisfies the specification, the schedule and the budget together.",
                escalation_options=[
                    "Re-bid the package",
                    "Relax a specification requirement (needs Engineer of Record approval via RFI)",
                    "Increase the budget",
                ],
            )

        eligible.sort(key=lambda c: c["bid"].adjusted_total_usd)
        winner = eligible[0]
        wbid: NormalizedBidRecord = winner["bid"]
        wsched: Optional[VendorScheduleEvaluation] = winner["sched"]
        waudit: SpecComplianceAuditOutput = winner["audit"]
        lead_weeks = wsched.lead_time_distribution.most_likely_mode_weeks if wsched else wbid.stated_lead_time_weeks
        float_days = wsched.total_float_remaining_days if wsched else None

        priced = [a for a in wbid.scope_adjustments]
        p1 = (
            f"1. Priority 1 (life safety / specification): {waudit.spec_section} audit of {wbid.bid_id} found no "
            f"life-safety or code non-conformance across {len(waudit.parameter_evaluations)} requirements."
        )
        if priced:
            p1 += " Gaps priced into the leveled total: " + ", ".join(f"{a.adjustment_title} ({_money(a.amount_usd)})" for a in priced) + "."
        p2 = (
            f"2. Priority 2 (schedule): {lead_weeks}-week lead time delivers on {wsched.projected_delivery_date_mode} with "
            f"{wsched.total_float_remaining_days} days of total float in the CPM schedule (required on site {schedule_forecast.required_on_site_date})."
            + (f" The order must be placed by {wsched.latest_order_date} to keep that float." if wsched.latest_order_date else "")
            + (f" Waiting until the stated order deadline {schedule_forecast.order_deadline_date} would leave {wsched.float_if_ordered_at_deadline} days."
               if wsched.float_if_ordered_at_deadline is not None and wsched.float_if_ordered_at_deadline < 0 else "")
            if wsched else
            f"2. Priority 2 (schedule): no schedule evaluation exists for {wbid.vendor_name}; stated lead time is {lead_weeks} weeks."
        )
        saved = budget - wbid.adjusted_total_usd
        p3 = (
            f"3. Priority 3 (cost): leveled total {_money(wbid.adjusted_total_usd)} is {_money(abs(saved))} "
            f"{'under' if saved >= 0 else 'over'} the {_money(budget)} budget and is the lowest among {len(eligible)} eligible bid(s)."
        )
        lines = [f"LEXICOGRAPHIC ARBITRATION DECISION: selected {wbid.vendor_name} ({wbid.bid_id}) for {pkg}.", p1, p2, p3]
        if disqualified:
            lines.append("\nDISQUALIFIED CANDIDATES:")
            for d in disqualified:
                lines.append(f" - {d.vendor_name} ({d.bid_id}): by {d.disqualifying_specialist}. {d.disqualification_reason} {d.specific_violation}")

        # Cross-specialist checks on the winner. A disagreement that a recorded rule resolved (the analyst's cheapest bid was ruled out by the
        # spec inspector, or the lowest raw price was non-compliant) is shown in `resolved_by_rule`, and counts as agreement; one that no rule resolved would count against the decision.
        disqualified_names = {d.vendor_name for d in disqualified}
        best_value = bid_leveling.best_value_vendor
        resolved = [v for v in dict.fromkeys([best_value, bid_leveling.lowest_cost_vendor]) if v in disqualified_names]
        checks = [AGREE if waudit.overall_compliant else CONFLICT,
                  AGREE if (wsched is None or wsched.total_float_remaining_days >= 0) else CONFLICT,
                  AGREE if best_value == wbid.vendor_name or best_value in disqualified_names else PARTLY_AGREE]
        notes: List[str] = []
        for role, name in (("lowest raw price", bid_leveling.lowest_cost_vendor), ("best value", best_value)):
            if name in disqualified_names and name != wbid.vendor_name:
                why = next(d for d in disqualified if d.vendor_name == name)
                note = f"The bid analyst's {role} ({name}) was caught and not passed on: {why.disqualifying_specialist} ruled it out. {why.disqualification_reason}"
                if note not in notes:
                    notes.append(note)
        open_disagreements: List[Dict[str, Any]] = []
        if best_value != wbid.vendor_name and best_value not in disqualified_names:
            ident = f"{pkg}:specialists:winner"
            if resolutions.get(ident) is None:
                open_disagreements.append({
                    "id": ident, "kind": "SPECIALISTS", "bid_id": wbid.bid_id, "vendor": wbid.vendor_name, "key": "winning_vendor", "label": "Winning vendor",
                    "tolerance": "exact",
                    "a": {"source": "specialist", "value": best_value, "display": best_value, "detail": "bid analyst (best value)"},
                    "b": {"source": "specialist", "value": wbid.vendor_name, "display": wbid.vendor_name, "detail": "arbitration (lowest eligible total)"},
                    "explanation": f"The bid analyst names {best_value} as best value, but arbitration on the recorded priority order selected {wbid.vendor_name}."})
        if notes:
            lines.append("\nCROSS-SPECIALIST CHECKS:")
            lines += [f" - {n}" for n in notes]
        confidence = cls._decision_confidence(
            [waudit.confidence_breakdown, bid_leveling.confidence_breakdown, schedule_forecast.confidence_breakdown], checks=checks,
            found=min(len(eligible), 1), required=1, issues=len(wbid.unpriced_spec_gaps) + waudit.unverified_parameter_count,
            items=len(waudit.parameter_evaluations), extra={"resolved_by_rule": resolved, "eligible_bids": len(eligible)})
        return ConductorArbitrationOutput(
            package_name=pkg,
            award_status="AWARDED",
            winning_vendor=wbid.vendor_name,
            winning_bid_id=wbid.bid_id,
            total_approved_amount_usd=wbid.adjusted_total_usd,
            confirmed_lead_time_weeks=lead_weeks,
            projected_float_days=float_days,
            disqualified_candidates=disqualified,
            arbitration_rationale="\n".join(lines),
            decision_confidence=confidence.composite_score,
            confidence_breakdown=confidence,
            requires_tier_3_human_gate=True,
            cross_specialist_notes=notes,
            specialist_disagreements=open_disagreements,
        )
