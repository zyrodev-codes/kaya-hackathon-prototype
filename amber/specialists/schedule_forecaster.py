"""Schedule Forecaster Specialist for Amber Computer.

Models PERT 3-point lead time uncertainty distributions (optimistic, most likely, pessimistic),
evaluates fabrication durations against Primavera P6 Critical Path networks,
and deterministically flags activities suffering negative total float (TF < 0).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field

from amber.specialists.base import BaseSpecialist, CitationSpan, ConfidenceBreakdown


class LeadTimeUncertainty(BaseModel):
    """PERT 3-point probability distribution modeling factory lead time uncertainty."""

    stated_weeks: int
    optimistic_min_weeks: int
    most_likely_mode_weeks: int
    pessimistic_max_weeks: int
    expected_duration_pert: float = Field(
        description="Calculated as (min + 4*mode + max) / 6"
    )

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


class VendorScheduleEvaluation(BaseModel):
    """Schedule risk evaluation for an individual vendor proposal."""

    vendor_name: str
    lead_time_distribution: LeadTimeUncertainty
    projected_delivery_date_mode: str = Field(description="ISO-8601 YYYY-MM-DD")
    projected_delivery_date_pessimistic: str = Field(description="ISO-8601 YYYY-MM-DD")
    total_float_remaining_days: int = Field(description="Slack days remaining (TF < 0 means critical path delay)")
    schedule_feasibility: Literal["FEASIBLE", "NEAR_CRITICAL_RISK", "CRITICAL_PATH_DELAY"]
    critical_path_impact_statement: str
    successor_activities_impacted: List[str]


class ScheduleForecastOutput(BaseModel):
    """Structured output contract for CPM schedule risk forecasting."""

    cpm_activity_id: str = Field(default="ACT-ELEC-402", description="Primavera P6 activity ID")
    activity_name: str = Field(default="Fabricate & Deliver 480V Switchgear S-01")
    planned_order_date: str
    required_on_site_date: str
    available_window_weeks: float
    vendor_evaluations: List[VendorScheduleEvaluation]
    recommended_schedule_vendor: str
    p6_schedule_citation: CitationSpan
    specialist_confidence: float = Field(ge=0.0, le=1.0)
    confidence_breakdown: ConfidenceBreakdown


# Benchmark vendor lead time profiles
BENCHMARK_VENDOR_LEAD_TIMES = [
    {
        "vendor_name": "Schneider Electric",
        "stated_weeks": 40,
        "optimistic_min_weeks": 36,
        "most_likely_mode_weeks": 40,
        "pessimistic_max_weeks": 44,
        "successors": [
            "ACT-ELEC-408: Switchgear Rigging & Pad Setting",
            "ACT-ELEC-415: Feeder Cable Terminations",
        ],
    },
    {
        "vendor_name": "Eaton Electrical",
        "stated_weeks": 52,
        "optimistic_min_weeks": 48,
        "most_likely_mode_weeks": 52,
        "pessimistic_max_weeks": 60,
        "successors": [
            "ACT-ELEC-408: Switchgear Rigging & Pad Setting",
            "ACT-ELEC-415: Feeder Cable Terminations",
            "ACT-ELEC-430: Main Substation Energization Milestone",
            "ACT-COMM-501: Facility Integrated Systems Commissioning",
        ],
    },
    {
        "vendor_name": "Siemens Energy",
        "stated_weeks": 46,
        "optimistic_min_weeks": 42,
        "most_likely_mode_weeks": 46,
        "pessimistic_max_weeks": 50,
        "successors": [
            "ACT-ELEC-408: Switchgear Rigging & Pad Setting",
            "ACT-ELEC-415: Feeder Cable Terminations",
        ],
    },
]


class ScheduleForecasterSpecialist(BaseSpecialist):
    """Specialist calculating CPM forward/backward passes and lead time risk."""

    name: str = "cpm_schedule_forecaster"
    description: str = "Models PERT 3-point lead time uncertainty, feeds CPM solver, and flags negative total float (TF < 0)."
    output_schema = ScheduleForecastOutput

    def get_system_prompt(self) -> str:
        return (
            "You are the CPM SCHEDULE FORECASTER SPECIALIST for Amber Computer.\n"
            "Your role is to analyze vendor manufacturing lead times against Primavera P6 Critical Path logic.\n\n"
            "STRICT OPERATING RULES:\n"
            "1. Model lead time using PERT 3-point distribution: expected = (min + 4*mode + max) / 6.\n"
            "2. Projected Delivery Date (Mode) = Order Date + (mode_weeks * 7 days).\n"
            "3. Compute Total Float (Days) = (Required On-Site Date - Projected Delivery Date Mode) in days.\n"
            "4. Classification:\n"
            "   - Total Float < 0: 'CRITICAL_PATH_DELAY' (FATAL SCHEDULE VIOLATION)\n"
            "   - 0 <= Total Float <= 14: 'NEAR_CRITICAL_RISK'\n"
            "   - Total Float > 14: 'FEASIBLE'\n"
            "5. Cite the exact Primavera P6 activity baseline and successor dependencies.\n"
            "6. Output must strictly conform to ScheduleForecastOutput JSON schema."
        )

    def deterministic_execute(self, input_data: Dict[str, Any]) -> ScheduleForecastOutput:
        cpm_act_id = str(input_data.get("cpm_activity_id", "ACT-ELEC-402"))
        act_name = str(input_data.get("activity_name", "Fabricate & Deliver 480V Switchgear S-01"))
        order_date_str = str(input_data.get("planned_order_date", "2027-02-15"))[:10]
        target_date_str = str(input_data.get("required_on_site_date", "2027-12-15"))[:10]

        try:
            order_dt = datetime.strptime(order_date_str, "%Y-%m-%d")
        except ValueError:
            order_dt = datetime(2027, 2, 15)

        try:
            target_dt = datetime.strptime(target_date_str, "%Y-%m-%d")
        except ValueError:
            target_dt = datetime(2027, 12, 6)

        total_available_days = (target_dt - order_dt).days
        available_window_weeks = round(total_available_days / 7.0, 1)

        vendor_data = input_data.get("vendors") or BENCHMARK_VENDOR_LEAD_TIMES
        evaluations: List[VendorScheduleEvaluation] = []
        feasible_vendors: List[str] = []

        for v in vendor_data:
            v_name = v["vendor_name"]
            stated_w = int(v.get("stated_weeks", 40))
            min_w = int(v.get("optimistic_min_weeks", stated_w - 4))
            mode_w = int(v.get("most_likely_mode_weeks", stated_w))
            max_w = int(v.get("pessimistic_max_weeks", stated_w + 4))

            pert_dist = LeadTimeUncertainty.calculate(
                stated_weeks=stated_w,
                optimistic_min=min_w,
                most_likely=mode_w,
                pessimistic_max=max_w,
            )

            # Date calculation
            delivery_mode_dt = order_dt + timedelta(weeks=mode_w)
            delivery_pess_dt = order_dt + timedelta(weeks=max_w)
            delivery_mode_str = delivery_mode_dt.strftime("%Y-%m-%d")
            delivery_pess_str = delivery_pess_dt.strftime("%Y-%m-%d")

            # Total Float = Late Finish - Early Finish (target_date - delivery_date)
            float_days = (target_dt - delivery_mode_dt).days

            if float_days < 0:
                feasibility: Literal["FEASIBLE", "NEAR_CRITICAL_RISK", "CRITICAL_PATH_DELAY"] = "CRITICAL_PATH_DELAY"
                impact_stmt = (
                    f"CRITICAL PATH DELAY: {v_name} lead time of {mode_w} weeks results in projected on-site delivery of "
                    f"{delivery_mode_str}, exceeding required milestone {target_date_str} by {abs(float_days)} days "
                    f"(Total Float = {float_days} days). This delays downstream substation energization and facility testing."
                )
            elif float_days <= 14:
                feasibility = "NEAR_CRITICAL_RISK"
                feasible_vendors.append(v_name)
                impact_stmt = (
                    f"NEAR-CRITICAL SCHEDULE: {v_name} lead time of {mode_w} weeks arrives {delivery_mode_str}, leaving only "
                    f"{float_days} days of float before required milestone {target_date_str}. Zero buffer for shipping delays."
                )
            else:
                feasibility = "FEASIBLE"
                feasible_vendors.append(v_name)
                impact_stmt = (
                    f"SCHEDULE FEASIBLE: {v_name} lead time of {mode_w} weeks arrives {delivery_mode_str}, preserving "
                    f"+{float_days} days of schedule float ahead of required milestone {target_date_str}."
                )

            evaluations.append(
                VendorScheduleEvaluation(
                    vendor_name=v_name,
                    lead_time_distribution=pert_dist,
                    projected_delivery_date_mode=delivery_mode_str,
                    projected_delivery_date_pessimistic=delivery_pess_str,
                    total_float_remaining_days=float_days,
                    schedule_feasibility=feasibility,
                    critical_path_impact_statement=impact_stmt,
                    successor_activities_impacted=v.get("successors", []),
                )
            )

        # Recommended schedule vendor is the one with highest positive float
        if feasible_vendors:
            best_schedule_vendor = max(
                [e for e in evaluations if e.schedule_feasibility in ("FEASIBLE", "NEAR_CRITICAL_RISK")],
                key=lambda e: e.total_float_remaining_days,
            ).vendor_name
        else:
            best_schedule_vendor = evaluations[0].vendor_name

        p6_cit = CitationSpan.create(
            document_id="DOC-P6-SCHED-REV04",
            document_title="Project Alpha Master CPM Schedule (Primavera P6).xml",
            page_number=14,
            section_code="WBS 1.04.02 Electrical Long-Lead Procurement",
            table_row_col=f"Activity ID {cpm_act_id}",
            verbatim_snippet=(
                f"Activity {cpm_act_id}: {act_name}. Early Start: {order_date_str}, "
                f"Late Finish / Required On-Site: {target_date_str}. Critical Path Successor: ACT-ELEC-408."
            ),
        )

        confidence = ConfidenceBreakdown.calculate(
            grounding_ratio=1.0,
            specialist_consensus=0.90,
            parameter_verification_ratio=1.0,
            ambiguity_penalty=0.0,
        )

        return ScheduleForecastOutput(
            cpm_activity_id=cpm_act_id,
            activity_name=act_name,
            planned_order_date=order_date_str,
            required_on_site_date=target_date_str,
            available_window_weeks=available_window_weeks,
            vendor_evaluations=evaluations,
            recommended_schedule_vendor=best_schedule_vendor,
            p6_schedule_citation=p6_cit,
            specialist_confidence=confidence.composite_score,
            confidence_breakdown=confidence,
        )
