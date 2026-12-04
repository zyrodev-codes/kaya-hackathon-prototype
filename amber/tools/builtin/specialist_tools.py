"""Tier 1 specialist tools: the four vertical specialists plus the MCDA vendor selection.

They read project data only, change nothing, and return confidence and citations to the conductor.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator

from amber import config
from amber.conductor.mcda import ConductorArbitrationOutput, MCDAConflictResolver
from amber.data.project_store import ProjectDataError
from amber.specialists.base import CitationSpan
from amber.specialists.bid_analyst import BidLevelingOutput, BidLevelingSpecialist
from amber.specialists.schedule_forecaster import ScheduleForecastOutput, ScheduleForecasterSpecialist
from amber.specialists.spec_inspector import SpecComplianceAuditOutput, SpecComplianceSpecialist
from amber.specialists.submittal_tracker import SubmittalTrackerOutput, SubmittalTrackerSpecialist
from amber.tools.registry import EscalationRequest, ToolContext, ToolRegistry, ToolResult, ToolSpec


_TELL_THE_USER = ("falling back", "unavailable", "UNVERIFIED_IN_CONTEXT", "not read", "could not read", "read ")


def _from_specialist(specialist: Any, output: BaseModel, summary: str, citations: List[CitationSpan],
                     confidence: Optional[float] = None, breakdown: Any = None, thoughts: Optional[List[str]] = None,
                     records: Optional[List[Any]] = None, disagreements: Optional[List[Any]] = None) -> ToolResult:
    """`records`: the execution record of every run of this tool (a tool that audits three bids runs the specialist three times)."""
    records = records if records is not None else ([specialist.last_execution_record] if getattr(specialist, "last_execution_record", None) else [])
    llm_runs = [r for r in records if r.run_mode != "deterministic_expert"]
    costs = [r.estimated_cost_usd for r in records]
    conf = confidence if confidence is not None else getattr(output, "specialist_confidence", None)
    bd = breakdown if breakdown is not None else getattr(output, "confidence_breakdown", None)
    trace = [line.split("] ", 1)[-1] for r in records for line in r.thought_trace if any(t in line for t in _TELL_THE_USER)]
    return ToolResult(
        output=output.model_dump(mode="json"), summary=summary, confidence=conf,
        confidence_breakdown=bd.model_dump(mode="json") if bd is not None else None, citations=citations,
        run_mode="llm_with_fallback" if llm_runs else "deterministic",
        model_id=", ".join(dict.fromkeys(r.model_id for r in records if r.model_id)) or None,
        input_tokens=sum(r.input_tokens for r in records), output_tokens=sum(r.output_tokens for r in records),
        cost_usd=None if any(c is None for c in costs) else round(sum(costs), 6), thoughts=(thoughts or []) + trace,
        disagreements=[d.model_dump(mode="json") for d in (disagreements if disagreements is not None else getattr(specialist, "disagreements", []))],
    )


def _specialist(cls: Any, ctx: ToolContext) -> Any:
    """Build a specialist for this step. With a configured LLM (and AMBER_SPECIALIST_MODE not 'deterministic') it reads the documents with
    the model and verifies every quote; otherwise it works from the structured project data. Either way the run is attributed to the step."""
    llm = ctx.llm if config.specialist_mode() != "deterministic" and getattr(ctx.llm, "enabled", False) else None
    specialist = cls(force_offline=llm is None, project=ctx.project, llm_client=llm)
    specialist.job_id, specialist.step_id = ctx.job_id, ctx.step_id
    specialist.resolutions = dict(ctx.resolutions)
    return specialist


# ------------------------------------------------------------------------------------------------ spec_audit
class SpecAuditInput(BaseModel):
    package_id: str
    bid_ids: Optional[List[str]] = Field(default=None, description="Audit only these bids. Default: every bid in the package.")


class SpecAuditOutput(BaseModel):
    package_id: str
    audits: Dict[str, SpecComplianceAuditOutput] = Field(description="bid id -> clause-by-clause audit")
    non_compliant_bid_ids: List[str]


def spec_audit(ctx: ToolContext, inp: SpecAuditInput) -> ToolResult:
    project = ctx.project
    pkg = project.get_package(inp.package_id)
    inspector = _specialist(SpecComplianceSpecialist, ctx)
    bids = [b["bid_id"] for b in project.bids(pkg)] if not inp.bid_ids else [project.get_bid(pkg, ref)["bid_id"] for ref in inp.bid_ids]
    audits: Dict[str, SpecComplianceAuditOutput] = {}
    thoughts: List[str] = []
    records: List[Any] = []
    disagreements: List[Any] = []
    for bid_id in bids:
        res = inspector.run({"package_id": pkg["package_id"], "bid_id": bid_id})
        records.append(inspector.last_execution_record)
        disagreements.extend(getattr(inspector, "disagreements", []))
        audits[bid_id] = res  # type: ignore[assignment]
        if not res.overall_compliant:
            failed = [p for p in res.parameter_evaluations if not p.is_compliant]
            thoughts.append(f"FLAGGED NON-CONFORMANCE: {res.vendor_name} ({bid_id}) fails {len(failed)} requirement(s): "
                            + "; ".join(f"{p.parameter_name} (offered {p.vendor_offered})" for p in failed))
    weakest = min(audits.values(), key=lambda a: a.specialist_confidence)
    cites: List[CitationSpan] = []
    for a in audits.values():
        for p in a.parameter_evaluations:
            cites.append(p.spec_citation)
            if p.vendor_citation:
                cites.append(p.vendor_citation)
    bad = [b for b, a in audits.items() if not a.overall_compliant]
    out = SpecAuditOutput(package_id=pkg["package_id"], audits=audits, non_compliant_bid_ids=bad)
    names = {b: a.vendor_name for b, a in audits.items()}
    summary = (f"Audited {len(audits)} bid(s) against the specification: " + (
        "non-compliant: " + ", ".join(f"{names[b]} ({b})" for b in bad) if bad else "all compliant") + ".")
    return _from_specialist(inspector, out, summary, cites, confidence=weakest.specialist_confidence,
                            breakdown=weakest.confidence_breakdown, thoughts=thoughts, records=records, disagreements=disagreements)


# ------------------------------------------------------------------------------------------------ level_bids
class LevelBidsInput(BaseModel):
    package_id: str
    budget_usd: Optional[float] = Field(default=None, description="Budget to compare against. Default: the package budget in the project.")
    bid_ids: Optional[List[str]] = None


def level_bids(ctx: ToolContext, inp: LevelBidsInput) -> ToolResult:
    analyst = _specialist(BidLevelingSpecialist, ctx)
    data: Dict[str, Any] = {"package_id": inp.package_id, "budget_usd": inp.budget_usd}
    if inp.bid_ids:
        data["bid_ids"] = inp.bid_ids
    res = analyst.run(data)
    by_name = {b.vendor_name: b for b in res.normalized_bids}
    low = by_name[res.lowest_cost_vendor]
    cites = [b.raw_quote_citation for b in res.normalized_bids] + [a.citation for b in res.normalized_bids for a in b.scope_adjustments if a.citation]
    summary = (f"Leveled {res.bids_evaluated_count} bid(s) to the specification and FOB jobsite. Lowest raw price: {low.vendor_name} "
               f"(${low.base_equipment_price_usd:,.0f}). Best value without unpriced gaps: {res.best_value_vendor or 'none'}.")
    return _from_specialist(analyst, res, summary, cites)


# ------------------------------------------------------------------------------------------------ forecast_schedule
class ForecastScheduleInput(BaseModel):
    package_id: str
    planned_order_date: Optional[str] = Field(default=None, description="What-if: the date the order WILL be placed (use only when the request says the order is placed on, or if ordered on, a date). ISO date. Default: the date the schedule itself places the order.")
    order_deadline_date: Optional[str] = Field(default=None, description="The LATEST date the order may be placed: use it for 'ordered by', 'order by', 'PO by', 'before'. ISO date. The forecast keeps the schedule's own order date and reports the latest order date that keeps float at 0 or more, and the float if the order waits until this deadline.")
    required_on_site_date: Optional[str] = Field(default=None, description="ISO date. Default: the package required on-site date.")


def forecast_schedule(ctx: ToolContext, inp: ForecastScheduleInput) -> ToolResult:
    forecaster = _specialist(ScheduleForecasterSpecialist, ctx)
    data: Dict[str, Any] = {"package_id": inp.package_id}
    if inp.planned_order_date:
        data["planned_order_date"] = inp.planned_order_date
    if inp.order_deadline_date:
        data["order_deadline_date"] = inp.order_deadline_date
    if inp.required_on_site_date:
        data["required_on_site_date"] = inp.required_on_site_date
    res = forecaster.run(data)
    thoughts = [f"CRITICAL FLOAT EROSION: {ev.vendor_name} lead time ({ev.lead_time_distribution.stated_weeks} wks) leaves total float "
                f"{ev.total_float_remaining_days} days." for ev in res.vendor_evaluations if ev.total_float_remaining_days < 0]
    neg = [ev.vendor_name for ev in res.vendor_evaluations if ev.total_float_remaining_days < 0]
    ranges = "; ".join(f"{ev.vendor_name} {ev.float_range_days.minimum} to {ev.float_range_days.maximum} days (expected {ev.float_range_days.expected})"
                       for ev in res.vendor_evaluations if ev.float_range_days)
    summary = (f"Solved the CPM network for each vendor's lead time (baseline float {res.baseline_float_days} days); order {res.planned_order_date}, "
               f"needed on site {res.required_on_site_date}. Float range: {ranges}. "
               + (f"Negative float for: {', '.join(neg)}." if neg else "No vendor has negative float at the most likely lead time."))
    return _from_specialist(forecaster, res, summary, list(res.cpm_citations), thoughts=thoughts)


# ------------------------------------------------------------------------------------------------ track_submittals
class TrackSubmittalsInput(BaseModel):
    threshold_days: Optional[int] = Field(
        default=None,
        description="A submittal is overdue when it is MORE than this many days past its scheduled date (strictly greater). "
                    "Use 7 for 'more than a week late'. Default: the project policy.")
    as_of: Optional[str] = Field(default=None, description="ISO date to measure from. Default: the job's virtual date.")


def track_submittals(ctx: ToolContext, inp: TrackSubmittalsInput) -> ToolResult:
    threshold = inp.threshold_days
    if threshold is None:
        threshold = (ctx.project.manifest.get("policies") or {}).get("submittal_overdue_threshold_days")
    if threshold is None:
        return ToolResult(
            output={}, summary="No overdue threshold was given and the project has no policy for it.",
            escalate=EscalationRequest(
                escalation_type="MISSING_CONTEXT", blocker="No overdue threshold: the request did not say how late counts as overdue.",
                question="How many days past the scheduled date should count as overdue?", options=["7 days", "14 days", "Other (specify)"]))
    tracker = SubmittalTrackerSpecialist(force_offline=True, project=ctx.project)
    res = tracker.run({"current_date": inp.as_of or ctx.today, "threshold_days": threshold})
    cites = [i.citation for i in res.overdue_items]
    summary = (f"Scanned {res.scanned_count} submittals: {res.overdue_count} are more than {threshold} days overdue, "
               f"{res.critical_late_count} of them on the critical path.")
    return _from_specialist(tracker, res, summary, cites)


# ------------------------------------------------------------------------------------------------ select_vendor
class SelectVendorInput(BaseModel):
    spec_audits: Dict[str, SpecComplianceAuditOutput] = Field(description="bid id -> audit: the `audits` field of the spec_audit output (the whole spec_audit output is accepted too)")
    bid_leveling: BidLevelingOutput
    schedule_forecast: ScheduleForecastOutput
    budget_usd: Optional[float] = None

    @field_validator("spec_audits", mode="before")
    @classmethod
    def _accept_the_whole_spec_audit_output(cls, value: Any) -> Any:
        """A planner that wires the whole spec_audit output (no `path`) is understood; the audits are inside it."""
        if isinstance(value, dict) and isinstance(value.get("audits"), dict) and "package_id" in value:
            return value["audits"]
        return value


def select_vendor(ctx: ToolContext, inp: SelectVendorInput) -> ToolResult:
    arb = MCDAConflictResolver.resolve_tradeoffs(
        spec_audits=inp.spec_audits, bid_leveling=inp.bid_leveling, schedule_forecast=inp.schedule_forecast, budget_usd=inp.budget_usd,
        resolutions=ctx.resolutions)
    cites: List[CitationSpan] = [d.spec_or_schedule_citation for d in arb.disqualified_candidates]
    if arb.award_status == "AWARDED":
        audit = next((a for a in inp.spec_audits.values() if a.bid_or_submittal_id == arb.winning_bid_id), None)
        if audit:
            cites += [p.spec_citation for p in audit.parameter_evaluations]
        summary = (f"Award recommended to {arb.winning_vendor} (${arb.total_approved_amount_usd:,.2f}, {arb.confirmed_lead_time_weeks} wk). "
                   f"{len(arb.disqualified_candidates)} bid(s) disqualified.")
        escalate = None
    else:
        summary = f"No award is possible: all {len(arb.disqualified_candidates)} bid(s) were disqualified. {arb.escalation_reason or ''}".strip()
        escalate = EscalationRequest(
            escalation_type="NO_AWARD", blocker=arb.escalation_reason or "No bid satisfies the specification, schedule and budget together.",
            question="No bid satisfies the specification, schedule and budget together. How should we proceed?", options=arb.escalation_options,
            evidence=[d.model_dump(mode="json") for d in arb.disqualified_candidates])
    return ToolResult(output=arb.model_dump(mode="json"), summary=summary, confidence=arb.decision_confidence,
                      confidence_breakdown=arb.confidence_breakdown.model_dump(mode="json"), citations=cites, escalate=escalate,
                      thoughts=[arb.arbitration_rationale], disagreements=arb.specialist_disagreements)


def register(registry: ToolRegistry) -> None:
    registry.register(ToolSpec(
        name="spec_audit", tier=1, group="specialist", specialist="spec_inspector", input_model=SpecAuditInput, output_model=SpecAuditOutput,
        handler=spec_audit, requires=["spec:{package_id}", "bids:{package_id}"],
        description="Audit every bid in a package against the specification, requirement by requirement, with the spec quote and the bid quote for "
                    "each. Flags bids that fail life-safety or code requirements. Returns audits keyed by bid id."))
    registry.register(ToolSpec(
        name="level_bids", tier=1, group="specialist", specialist="bid_analyst", input_model=LevelBidsInput, output_model=BidLevelingOutput,
        handler=level_bids, requires=["bids:{package_id}", "budget:{package_id}"],
        description="Level the bids to a common scope and FOB jobsite: adds priced options and freight, flags spec gaps nobody priced, compares to budget."))
    registry.register(ToolSpec(
        name="forecast_schedule", tier=1, group="specialist", specialist="schedule_forecaster", input_model=ForecastScheduleInput,
        output_model=ScheduleForecastOutput, handler=forecast_schedule,
        requires=["bids:{package_id}", "schedule", "deadline:{package_id}"],
        description="Forecast each vendor's delivery with a PERT lead-time range and CPM float against the required on-site date. Negative float means the schedule slips."))
    registry.register(ToolSpec(
        name="track_submittals", tier=1, group="specialist", specialist="submittal_tracker", input_model=TrackSubmittalsInput,
        output_model=SubmittalTrackerOutput, handler=track_submittals, requires=["submittal_log"],
        description="Find submittals that are MORE than N days overdue (strictly greater), with row citations, critical-path flags, and drafted chase transmittals."))
    registry.register(ToolSpec(
        name="select_vendor", tier=1, group="specialist", specialist="conductor_mcda", input_model=SelectVendorInput,
        output_model=ConductorArbitrationOutput, handler=select_vendor,
        description="Choose a vendor in priority order: spec compliance and life safety first, then schedule float, then cost. Returns an award, or NO_AWARD "
                    "with the reasons and options for a human. Needs the outputs of spec_audit, level_bids and forecast_schedule."))
