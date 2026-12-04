"""Schedule Forecaster Specialist for Amber Computer (Execution_Plan 3.4).

The project's CPM network (durations and links from the schedule file) is solved by the CPM engine. For every vendor the
fabrication activity gets that vendor's lead time (optimistic, most likely, PERT expected, pessimistic), the network is solved
again, and the result is the real delivery date, the real project finish and the total float of the delivery chain, not
"target date minus delivery date". A late order date lengthens the order activity by exactly the delay. A small Monte Carlo
(fixed seed) gives P50 / P80 delivery dates. Lead times come from the bids, everything else from the project's schedule.
"""

from __future__ import annotations

import random
from datetime import date, timedelta
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field

from amber.core.cpm_engine import CPMEngine
from amber.core.parsing import parse_date
from amber.data.citations import bid_fact_cite
from amber.data.project_store import ProjectContext, ProjectDataError, activity_line
from amber.specialists.base import BaseSpecialist, CitationSpan, ConfidenceBreakdown
from amber.specialists.bid_reader import BidReadingMixin
from amber.specialists.confidence import from_signals

MONTE_CARLO_SAMPLES = 2000
MONTE_CARLO_SEED = 20270201   # fixed, so the same inputs always give the same P50 / P80
NEAR_CRITICAL_FLOAT_DAYS = 14  # at or below this much float a vendor is "near critical"


class LeadTimeUncertainty(BaseModel):
    """PERT 3-point probability distribution modeling factory lead time uncertainty."""

    stated_weeks: int
    optimistic_min_weeks: int
    most_likely_mode_weeks: int
    pessimistic_max_weeks: int
    expected_duration_pert: float = Field(description="Calculated as (min + 4*mode + max) / 6")

    @classmethod
    def calculate(
        cls,
        stated_weeks: int,
        optimistic_min: Optional[int] = None,
        most_likely: Optional[int] = None,
        pessimistic_max: Optional[int] = None,
    ) -> LeadTimeUncertainty:
        mode = most_likely if most_likely is not None else stated_weeks
        min_w = optimistic_min if optimistic_min is not None else max(1, int(round(mode * 0.90)))
        max_w = pessimistic_max if pessimistic_max is not None else int(round(mode * 1.15))
        pert = round((min_w + (4 * mode) + max_w) / 6.0, 2)
        return cls(
            stated_weeks=stated_weeks,
            optimistic_min_weeks=min_w,
            most_likely_mode_weeks=mode,
            pessimistic_max_weeks=max_w,
            expected_duration_pert=pert,
        )


class CPMScenario(BaseModel):
    """One solve of the CPM network with this vendor's lead time on the fabrication activity."""

    scenario: Literal["OPTIMISTIC", "MOST_LIKELY", "PERT_EXPECTED", "PESSIMISTIC"]
    fabrication_weeks: float
    fabrication_days: int
    delivery_date: str = Field(description="Early finish of the delivery activity")
    project_finish_date: str
    chain_float_days: int = Field(description="Total float of the delivery activity against the schedule's target finish")
    on_site_margin_days: int = Field(description="Required on-site date minus delivery date (negative = late)")
    breaches_must_finish_by: bool


class FloatRange(BaseModel):
    minimum: int = Field(description="Float if the pessimistic lead time happens")
    expected: int = Field(description="Float at the PERT expected lead time")
    maximum: int = Field(description="Float if the optimistic lead time happens")


class VendorScheduleEvaluation(BaseModel):
    """Schedule risk evaluation for an individual vendor proposal."""

    vendor_name: str
    lead_time_distribution: LeadTimeUncertainty
    projected_delivery_date_mode: str = Field(description="ISO-8601 YYYY-MM-DD")
    projected_delivery_date_pessimistic: str = Field(description="ISO-8601 YYYY-MM-DD")
    total_float_remaining_days: int = Field(description="Slack days remaining (TF < 0 means critical path delay)")
    pessimistic_float_remaining_days: int = Field(default=0, description="Slack days if the pessimistic lead time occurs")
    schedule_feasibility: Literal["FEASIBLE", "NEAR_CRITICAL_RISK", "CRITICAL_PATH_DELAY"]
    critical_path_impact_statement: str
    successor_activities_impacted: List[str]
    scenarios: List[CPMScenario] = Field(default_factory=list)
    float_range_days: Optional[FloatRange] = None
    projected_finish_date_mode: Optional[str] = None
    breaches_must_finish_by_date: bool = False
    on_site_margin_days: Optional[int] = Field(default=None, description="Most likely delivery against the required on-site date")
    p50_delivery_date: Optional[str] = None
    p80_delivery_date: Optional[str] = None
    p50_float_days: Optional[int] = None
    p80_float_days: Optional[int] = None
    lead_time_citation: Optional[CitationSpan] = None
    latest_order_date: Optional[str] = Field(default=None, description="Latest date the order can be placed and still keep total float at 0 or more (None if float is already negative)")
    float_if_ordered_at_deadline: Optional[int] = Field(default=None, description="Float if the order is placed on the order deadline the request gave")


class ScheduleForecastOutput(BaseModel):
    """Structured output contract for CPM schedule risk forecasting."""

    cpm_activity_id: str = Field(description="Schedule activity ID the forecast is about")
    activity_name: str
    planned_order_date: str
    required_on_site_date: str
    available_window_weeks: float
    vendor_evaluations: List[VendorScheduleEvaluation]
    recommended_schedule_vendor: str
    p6_schedule_citation: CitationSpan
    baseline_float_days: Optional[int] = Field(default=None, description="Total float of the delivery chain in the schedule as it stands")
    baseline_critical_path: List[str] = Field(default_factory=list)
    must_finish_by_date: Optional[str] = None
    target_finish_date: Optional[str] = None
    order_deadline_date: Optional[str] = Field(default=None, description="The latest date the request allows for placing the order, if it gave one")
    order_delay_days: int = Field(default=0, description="Days the planned order date is later than the schedule's own order activity")
    cpm_citations: List[CitationSpan] = Field(default_factory=list, description="The order, fabrication and delivery activities used")
    monte_carlo: Optional[Dict[str, int]] = Field(default=None, description="{'samples': n, 'seed': s} behind the P50 / P80 dates")
    specialist_confidence: float = Field(ge=0.0, le=1.0)
    confidence_breakdown: ConfidenceBreakdown


def _iso_date(value: Any, label: str) -> date:
    parsed = parse_date(str(value))
    if parsed is None:
        raise ProjectDataError(f"{label} is missing or not a valid date: {value!r}")
    return parsed


class ScheduleForecasterSpecialist(BidReadingMixin, BaseSpecialist):
    """Specialist calculating lead time risk against the schedule."""

    name: str = "cpm_schedule_forecaster"
    description: str = "Models PERT 3-point lead time uncertainty and flags negative total float (TF < 0)."
    output_schema = ScheduleForecastOutput
    llm_enabled = True  # LLM mode: the model reads the lead times from the proposals, every quote is verified; the CPM maths is exact code

    def __init__(self, force_offline: bool = False, project: Optional[ProjectContext] = None, llm_client: Optional[Any] = None):
        super().__init__(force_offline=force_offline, llm_client=llm_client)
        self._project = project

    def _ctx(self, input_data: Dict[str, Any]) -> ProjectContext:
        if self._project is not None:
            return self._project
        return ProjectContext.load(input_data.get("project_id"))

    def get_system_prompt(self) -> str:
        return (
            "You are the CPM SCHEDULE FORECASTER SPECIALIST for Amber Computer.\n"
            "Your role is to analyze vendor manufacturing lead times against the project schedule.\n\n"
            "STRICT OPERATING RULES:\n"
            "1. Model lead time using PERT 3-point distribution: expected = (min + 4*mode + max) / 6.\n"
            "2. Projected Delivery Date (Mode) = Order Date + (mode_weeks * 7 days).\n"
            "3. Total Float (days) = Required On-Site Date - Projected Delivery Date.\n"
            "4. Float < 0: CRITICAL_PATH_DELAY. 0 <= Float <= 14: NEAR_CRITICAL_RISK. Float > 14: FEASIBLE.\n"
            "5. Cite the schedule activity and its successors; never invent activities.\n"
            "6. Output must strictly conform to ScheduleForecastOutput JSON schema."
        )

    def deterministic_execute(self, input_data: Dict[str, Any]) -> ScheduleForecastOutput:
        project = self._ctx(input_data)
        package = project.get_package(input_data.get("package_id"))

        order_dt = _iso_date(input_data.get("planned_order_date") or package.get("target_order_date"), "planned_order_date")
        target_dt = _iso_date(input_data.get("required_on_site_date") or package.get("required_on_site_date"), "required_on_site_date")

        deadline_raw = input_data.get("order_deadline_date")
        deadline_dt = _iso_date(deadline_raw, "order_deadline_date") if deadline_raw else None

        order_id = package.get("cpm_order_activity_id")
        fab_id = str(input_data.get("cpm_activity_id") or package.get("cpm_fabrication_activity_id") or "")
        delivery_id = package.get("cpm_delivery_activity_id") or fab_id
        if not order_id or not fab_id:
            raise ProjectDataError(f"package {package['package_id']} must name cpm_order_activity_id and cpm_fabrication_activity_id in project.json")
        activity = project.activity(fab_id)
        doc = project.schedule_doc()
        must_finish = doc.get("must_finish_by_date")

        def build() -> CPMEngine:
            engine = CPMEngine()
            engine.load_schedule_data(doc)
            return engine

        baseline = build().solve()
        for needed in (order_id, fab_id, delivery_id):
            if needed not in baseline.activities:
                raise ProjectDataError(f"schedule has no activity {needed}")
        order_es = parse_date(baseline.activities[order_id].early_start_date)
        order_delay = max(0, (order_dt - order_es).days)   # an earlier order than the schedule's own cannot beat its predecessors

        solved: Dict[int, Dict[str, Any]] = {}

        def solve(fab_days: int) -> Dict[str, Any]:
            if fab_days not in solved:
                engine = build()
                if order_delay:
                    engine.set_duration(order_id, engine.activities[order_id].duration_days + order_delay)
                engine.set_duration(fab_id, fab_days)
                result = engine.solve()
                delivery = result.activities[delivery_id]
                solved[fab_days] = {"delivery": delivery.early_finish_date, "finish": result.project_early_finish_date,
                                    "float": delivery.total_float_days, "critical": result.critical_path}
            return solved[fab_days]

        def scenario(name: str, weeks: float) -> CPMScenario:
            days = int(round(weeks * 7))
            s = solve(days)
            delivery = parse_date(s["delivery"])
            return CPMScenario(
                scenario=name, fabrication_weeks=round(float(weeks), 2), fabrication_days=days, delivery_date=s["delivery"],
                project_finish_date=s["finish"], chain_float_days=s["float"], on_site_margin_days=(target_dt - delivery).days,
                breaches_must_finish_by=bool(must_finish and s["finish"] > str(must_finish)),
            )

        requirements = project.requirements(package) if self._reader is not None else []
        sched_entry = project.schedule_doc_entry()

        def cite_activity(act_id: str) -> CitationSpan:
            a = project.activity(act_id)
            return project.cite(sched_entry["doc_id"], activity_line(a), locator=str(act_id), page=1, section_code=f"WBS {a.get('wbs_code')}",
                                table_row_col=f"Activity {act_id}", title=sched_entry["title"])

        successors = project.downstream_activities(delivery_id)
        successor_labels = [f"{a['activity_id']}: {a['activity_name']}" for a in successors]
        window_days = (target_dt - order_dt).days
        evaluations: List[VendorScheduleEvaluation] = []
        schedulable: List[VendorScheduleEvaluation] = []
        lead_citations: List[CitationSpan] = []

        for bid in project.bids(package):
            bid = self._bid_view(project, package, bid, requirements)  # the structured bid, or what the LLM read and verified
            if "lead_time_weeks" not in bid:
                raise ProjectDataError(f"bid {bid['bid_id']}: the lead time could not be read and verified from the proposal")
            lt = bid["lead_time_weeks"]
            name = bid["vendor_name"]
            dist = LeadTimeUncertainty.calculate(
                stated_weeks=int(lt["most_likely"]), optimistic_min=int(lt["optimistic"]),
                most_likely=int(lt["most_likely"]), pessimistic_max=int(lt["pessimistic"]),
            )
            opt = scenario("OPTIMISTIC", dist.optimistic_min_weeks)
            ml = scenario("MOST_LIKELY", dist.most_likely_mode_weeks)
            pert = scenario("PERT_EXPECTED", dist.expected_duration_pert)
            pess = scenario("PESSIMISTIC", dist.pessimistic_max_weeks)

            rng = random.Random(MONTE_CARLO_SEED)
            lo, mode, hi = dist.optimistic_min_weeks, dist.most_likely_mode_weeks, dist.pessimistic_max_weeks
            if hi > lo:
                a_, b_ = 1 + 4 * (mode - lo) / (hi - lo), 1 + 4 * (hi - mode) / (hi - lo)
                draws = sorted(int(round((lo + (hi - lo) * rng.betavariate(a_, b_)) * 7)) for _ in range(MONTE_CARLO_SAMPLES))
            else:
                draws = [int(round(mode * 7))] * MONTE_CARLO_SAMPLES
            p50, p80 = solve(draws[MONTE_CARLO_SAMPLES // 2]), solve(draws[int(MONTE_CARLO_SAMPLES * 0.8) - 1])

            float_days, pess_float = ml.chain_float_days, pess.chain_float_days
            mode_s, pess_s, target_s = ml.delivery_date, pess.delivery_date, target_dt.isoformat()
            if float_days < 0:
                feasibility: Literal["FEASIBLE", "NEAR_CRITICAL_RISK", "CRITICAL_PATH_DELAY"] = "CRITICAL_PATH_DELAY"
                impact = (f"CRITICAL PATH DELAY: with {name}'s {dist.most_likely_mode_weeks}-week lead time the network delivers on {mode_s} and the project "
                          f"finishes {ml.project_finish_date}, {abs(float_days)} days past the schedule's target (total float {float_days} days).")
            elif float_days <= NEAR_CRITICAL_FLOAT_DAYS:
                feasibility = "NEAR_CRITICAL_RISK"
                impact = (f"NEAR-CRITICAL: with {name}'s {dist.most_likely_mode_weeks}-week lead time the network delivers on {mode_s} and keeps "
                          f"{float_days} days of total float.")
            else:
                feasibility = "FEASIBLE"
                impact = (f"FEASIBLE: with {name}'s {dist.most_likely_mode_weeks}-week lead time the network delivers on {mode_s} with "
                          f"{float_days} days of total float.")
            if ml.on_site_margin_days < 0:
                impact += f" Delivery is {abs(ml.on_site_margin_days)} days after the required on-site date {target_s}."
            if pess_float < 0 <= float_days:
                impact += f" If the pessimistic {dist.pessimistic_max_weeks}-week lead time occurs, float becomes {pess_float} days."
            if ml.breaches_must_finish_by or pess.breaches_must_finish_by:
                impact += f" The project would finish after the contractual date {must_finish} ({'most likely' if ml.breaches_must_finish_by else 'pessimistic'} case)."

            order_on = order_es + timedelta(days=order_delay)   # the day the order is placed in this forecast
            latest_order = (order_on + timedelta(days=float_days)).isoformat() if float_days >= 0 else None
            float_at_deadline = None
            if deadline_dt is not None:
                float_at_deadline = float_days - max(0, (deadline_dt - order_on).days)
                if float_at_deadline < 0 <= float_days:
                    impact += (f" The order must be placed by {latest_order} to keep that float; ordering as late as the deadline "
                               f"{deadline_dt.isoformat()} would leave {float_at_deadline} days.")

            src = lt.get("source") or {}
            lead_cite: Optional[CitationSpan] = None
            if src.get("quote"):
                # a lead time the agent recorded from a vendor's e-mail is cited to that e-mail (source.doc_id / locator), not to the proposal
                lead_cite = bid_fact_cite(project, bid, src, table_row_col="Lead time")
                lead_citations.append(lead_cite)

            ev = VendorScheduleEvaluation(
                vendor_name=name,
                lead_time_distribution=dist,
                projected_delivery_date_mode=mode_s,
                projected_delivery_date_pessimistic=pess_s,
                total_float_remaining_days=float_days,
                pessimistic_float_remaining_days=pess_float,
                schedule_feasibility=feasibility,
                critical_path_impact_statement=impact,
                successor_activities_impacted=successor_labels if float_days <= NEAR_CRITICAL_FLOAT_DAYS or pess_float < 0 else [],
                scenarios=[opt, ml, pert, pess],
                float_range_days=FloatRange(minimum=pess.chain_float_days, expected=pert.chain_float_days, maximum=opt.chain_float_days),
                projected_finish_date_mode=ml.project_finish_date,
                breaches_must_finish_by_date=ml.breaches_must_finish_by or pess.breaches_must_finish_by,
                on_site_margin_days=ml.on_site_margin_days,
                p50_delivery_date=p50["delivery"], p80_delivery_date=p80["delivery"], p50_float_days=p50["float"], p80_float_days=p80["float"],
                lead_time_citation=lead_cite,
                latest_order_date=latest_order,
                float_if_ordered_at_deadline=float_at_deadline,
            )
            evaluations.append(ev)
            if feasibility != "CRITICAL_PATH_DELAY":
                schedulable.append(ev)

        pool = schedulable or evaluations
        recommended = max(pool, key=lambda e: e.total_float_remaining_days).vendor_name

        cpm_citations = [cite_activity(a) for a in dict.fromkeys([order_id, fab_id, delivery_id])]
        citation = next(c for c in cpm_citations if c.locator == fab_id)
        # A vendor whose answer depends on which lead-time case happens (feasible at the most likely, not at the pessimistic) is an ambiguity.
        ambiguous = [e for e in evaluations if (e.total_float_remaining_days >= 0) != (e.pessimistic_float_remaining_days >= 0)]
        confidence = from_signals(citations=cpm_citations + lead_citations, found=len(evaluations), required=len(evaluations),
                                  issues=len(ambiguous), items=len(evaluations),
                                  extra={"ambiguous_vendors": [e.vendor_name for e in ambiguous], "vendors_that_can_deliver": len(schedulable)})

        return ScheduleForecastOutput(
            cpm_activity_id=fab_id,
            activity_name=activity["activity_name"],
            planned_order_date=order_dt.isoformat(),
            required_on_site_date=target_dt.isoformat(),
            available_window_weeks=round(window_days / 7.0, 1),
            vendor_evaluations=evaluations,
            recommended_schedule_vendor=recommended,
            p6_schedule_citation=citation,
            baseline_float_days=baseline.activities[delivery_id].total_float_days,
            baseline_critical_path=list(baseline.critical_path),
            must_finish_by_date=str(must_finish) if must_finish else None,
            target_finish_date=baseline.target_finish_date,
            order_deadline_date=deadline_dt.isoformat() if deadline_dt else None,
            order_delay_days=order_delay,
            cpm_citations=cpm_citations + lead_citations,
            monte_carlo={"samples": MONTE_CARLO_SAMPLES, "seed": MONTE_CARLO_SEED},
            specialist_confidence=confidence.composite_score,
            confidence_breakdown=confidence,
        )
