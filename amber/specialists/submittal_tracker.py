"""Submittal Tracker Specialist for Amber Computer.

Audits the project's submittal log, detects submittals that are more than ``threshold_days`` late, flags those on
the critical path, drafts vendor chase transmittals, and attaches an exact row citation to every finding.
The log is read from the project folder; "today" comes from the caller (the virtual clock) and defaults to the
project's data date, never to a hardcoded date.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field

from amber.core.parsing import parse_date
from amber.data.project_store import ProjectContext, ProjectDataError, submittal_row_line
from amber.specialists.base import BaseSpecialist, CitationSpan, ConfidenceBreakdown
from amber.specialists.confidence import from_signals

# Review statuses that mean the package is already in the reviewer's hands or finished: never chased.
_NOT_CHASEABLE = {"Approved", "Under_Review", "Approved_As_Noted"}


class OverdueSubmittalItem(BaseModel):
    """Detailed record of a delinquent submittal package with citation grounding."""

    submittal_id: str = Field(description="Submittal package ID, e.g. 'SUB-26-001'")
    spec_section: str = Field(description="CSI MasterFormat section code, e.g. '26 24 19'")
    description: str = Field(description="Title or scope description of the submittal")
    responsible_vendor: str = Field(description="Responsible subcontractor or manufacturer")
    vendor_contact_email: str = Field(description="Primary vendor contact email")
    date_scheduled: str = Field(description="ISO-8601 target submission date (YYYY-MM-DD)")
    current_date: str = Field(description="ISO-8601 evaluation date (YYYY-MM-DD)")
    days_overdue: int = Field(description="Calendar days elapsed since scheduled submission")
    current_status: Literal["Pending", "Draft", "Late", "Under_Review", "Revise_Resubmit", "Approved"]
    critical_path_impact: bool = Field(description="True if the delinquent item is on the critical path")
    total_float_days: Optional[int] = Field(default=None, description="Float recorded in the submittal log")
    citation: CitationSpan = Field(description="Verbatim source citation from the submittal log")


class SubmittalChaseTransmittal(BaseModel):
    """Formal follow-up transmittal staged for human sign-off before dispatch."""

    transmittal_id: str = Field(description="Unique transmittal tracking ID, e.g. 'TRANS-2027-004'")
    target_vendor: str
    recipient_email: str
    submittal_id: str
    subject_line: str
    body_text: str
    fact_text: str = Field(default="", description="The facts about this one submittal (no greeting or sign-off), used when several are merged into one email.")
    urgency_level: Literal["Normal", "Urgent", "Critical_Path_Alert"]
    requires_tier_3_gate: bool = Field(default=True, description="Enforces mandatory human approval gate")


class SubmittalTrackerOutput(BaseModel):
    """Structured output contract for Submittal Tracker audits."""

    scanned_count: int
    overdue_count: int
    critical_late_count: int
    overdue_items: List[OverdueSubmittalItem]
    staged_transmittals: List[SubmittalChaseTransmittal]
    specialist_confidence: float = Field(ge=0.0, le=1.0)
    confidence_breakdown: ConfidenceBreakdown


class SubmittalTrackerSpecialist(BaseSpecialist):
    """Specialist agent tracking submittal status, days overdue, and schedule risk."""

    name: str = "submittal_tracker"
    description: str = "Scans the submittal log, detects items more than N days late, and stages chase transmittals."
    output_schema = SubmittalTrackerOutput
    llm_enabled = False  # answers come only from the project data files (see BaseSpecialist.llm_enabled)

    def __init__(self, force_offline: bool = False, project: Optional[ProjectContext] = None):
        super().__init__(force_offline=force_offline)
        self._project = project

    def _ctx(self, input_data: Dict[str, Any]) -> ProjectContext:
        if self._project is not None:
            return self._project
        return ProjectContext.load(input_data.get("project_id"))

    def get_system_prompt(self) -> str:
        return (
            "You are the SUBMITTAL TRACKER SPECIALIST for Amber Computer.\n"
            "Your role is to monitor the project submittal log and flag overdue packages.\n\n"
            "STRICT OPERATING RULES:\n"
            "1. days_overdue = current_date - date_scheduled, in calendar days.\n"
            "2. A package is overdue only if days_overdue is STRICTLY GREATER than threshold_days.\n"
            "3. Only packages not yet submitted are chased. Submitted, approved or under-review packages are not.\n"
            "4. Every finding must cite the exact submittal log row.\n"
            "5. Draft a chase transmittal for each overdue package; a human must approve before it is sent.\n"
            "6. Output must strictly conform to the SubmittalTrackerOutput JSON schema."
        )

    def deterministic_execute(self, input_data: Dict[str, Any]) -> SubmittalTrackerOutput:
        project = self._ctx(input_data)
        today_raw = input_data.get("current_date") or project.baseline_date
        today: Optional[date] = parse_date(str(today_raw))
        if today is None:
            raise ProjectDataError(f"current_date is not a valid date: {today_raw!r}")
        threshold = input_data.get("threshold_days")
        if threshold is None:
            raise ProjectDataError("threshold_days is required (e.g. 7 for 'more than a week late').")
        threshold_days = int(threshold)

        log_entry = project.submittal_doc_entry()
        rows = project.submittal_rows()
        if not rows:
            raise ProjectDataError("The submittal log has no rows.")

        overdue_items: List[OverdueSubmittalItem] = []
        transmittals: List[SubmittalChaseTransmittal] = []
        critical_late = 0
        considered = 0   # rows that still have to be chased (not submitted, not already in review)
        undated = 0      # of those, rows with no readable scheduled date: they cannot be judged late or on time

        for idx, row in enumerate(rows, start=1):
            if row.get("actual_submission_date") or row.get("review_status") in _NOT_CHASEABLE:
                continue
            considered += 1
            scheduled = parse_date(str(row.get("scheduled_submission_date")))
            if scheduled is None:
                undated += 1
                continue
            days_overdue = (today - scheduled).days
            if days_overdue <= threshold_days:   # strictly greater than the threshold is overdue
                continue

            is_critical = bool(row.get("critical_path_impact"))
            critical_late += 1 if is_critical else 0
            status = row.get("review_status", "Late")
            citation = project.cite(
                log_entry["doc_id"], submittal_row_line(row), locator=str(row["submittal_id"]), page=1,
                section_code=str(row.get("spec_section")), table_row_col=f"Row {idx}", title=log_entry["title"],
            )
            item = OverdueSubmittalItem(
                submittal_id=row["submittal_id"],
                spec_section=str(row.get("spec_section", "")),
                description=str(row.get("description", "")),
                responsible_vendor=str(row.get("responsible_vendor", "")),
                vendor_contact_email=str(row.get("vendor_contact", "")),
                date_scheduled=scheduled.isoformat(),
                current_date=today.isoformat(),
                days_overdue=days_overdue,
                current_status=status if status in ("Pending", "Draft", "Late", "Under_Review", "Revise_Resubmit", "Approved") else "Late",
                critical_path_impact=is_critical,
                total_float_days=row.get("total_float_days"),
                citation=citation,
            )
            overdue_items.append(item)

            urgency: Literal["Normal", "Urgent", "Critical_Path_Alert"] = (
                "Critical_Path_Alert" if is_critical else ("Urgent" if days_overdue > 14 else "Normal")
            )
            float_note = (
                f" The submittal log records only {item.total_float_days} days of float on this package."
                if is_critical and item.total_float_days is not None else ""
            )
            facts = (
                f"Submittal {item.submittal_id} ({item.description}, Specification Section "
                f"{item.spec_section}) was scheduled for {item.date_scheduled} and has not been received. "
                f"As of {today.isoformat()} it is {days_overdue} calendar days late."
                + (f" This package is on the project critical path.{float_note}" if is_critical else "")
            )
            body = (
                f"Dear {item.responsible_vendor} team,\n\n"
                f"Our records show submittal {item.submittal_id} ({item.description}, Specification Section "
                f"{item.spec_section}) was scheduled for {item.date_scheduled} and has not been received. "
                f"As of {today.isoformat()} it is {days_overdue} calendar days late."
                + (f" This package is on the project critical path.{float_note}" if is_critical else "")
                + "\n\nPlease submit the complete package or tell us the date it will arrive.\n\n"
                "Regards,\nProject Engineering Team"
            )
            transmittals.append(
                SubmittalChaseTransmittal(
                    transmittal_id=f"TRANS-{today.year}-{len(transmittals) + 1:03d}",
                    target_vendor=item.responsible_vendor,
                    recipient_email=item.vendor_contact_email,
                    submittal_id=item.submittal_id,
                    subject_line=f"[{urgency.upper()}] Overdue submittal {item.submittal_id}: {days_overdue} days late",
                    body_text=body,
                    fact_text=facts,
                    urgency_level=urgency,
                    requires_tier_3_gate=True,
                )
            )

        confidence = from_signals(citations=[i.citation for i in overdue_items], found=considered - undated, required=considered, issues=undated, items=considered)
        return SubmittalTrackerOutput(
            scanned_count=len(rows),
            overdue_count=len(overdue_items),
            critical_late_count=critical_late,
            overdue_items=overdue_items,
            staged_transmittals=transmittals,
            specialist_confidence=confidence.composite_score,
            confidence_breakdown=confidence,
        )
