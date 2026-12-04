"""Tier 1 analysis tools that combine specialist output with other project data. They change nothing."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from amber.specialists.base import CitationSpan
from amber.specialists.confidence import scored
from amber.specialists.submittal_tracker import OverdueSubmittalItem
from amber.tools.registry import ToolContext, ToolRegistry, ToolResult, ToolSpec


# ------------------------------------------------------------------------------------------------ match_vendor_replies
class MatchRepliesInput(BaseModel):
    overdue_items: List[OverdueSubmittalItem]


class ReplyMatch(BaseModel):
    message_id: str
    sender_email: str
    subject: str
    received: str
    submittal_ids: List[str]


class MatchRepliesOutput(BaseModel):
    as_of: str
    messages_scanned: int
    matches: List[ReplyMatch]
    vendors_without_reply: List[str]


def match_vendor_replies(ctx: ToolContext, inp: MatchRepliesInput) -> ToolResult:
    by_email: Dict[str, List[str]] = {}
    vendor_of: Dict[str, str] = {}
    for i in inp.overdue_items:
        by_email.setdefault(i.vendor_contact_email.lower(), []).append(i.submittal_id)
        vendor_of[i.vendor_contact_email.lower()] = i.responsible_vendor
    msgs = ctx.project.mailbox_messages(ctx.virtual_date)
    matches = [ReplyMatch(message_id=m["message_id"], sender_email=m["sender_email"], subject=m["subject"], received=m["timestamp"],
                          submittal_ids=by_email[m["sender_email"].lower()]) for m in msgs if m["sender_email"].lower() in by_email]
    replied = {m.sender_email.lower() for m in matches}
    silent = sorted(vendor_of[e] for e in by_email if e not in replied)
    entry = ctx.project.documents_of_type("mailbox")[0]
    cites = [ctx.project.cite(entry["doc_id"], m.subject, locator=m.message_id, page=1, section_code=m.message_id, title=entry["title"])
             for m in matches if m.subject]
    out = MatchRepliesOutput(as_of=ctx.today, messages_scanned=len(msgs), matches=matches, vendors_without_reply=silent)
    return ToolResult(output=out.model_dump(), summary=f"Scanned {len(msgs)} mailbox message(s): {len(matches)} come from vendors with overdue packages; "
                                                       f"{len(silent)} such vendor(s) have not replied.", citations=cites, **scored(citations=cites))


# ------------------------------------------------------------------------------------------------ assess_submittal_risk
class AssessRiskInput(BaseModel):
    overdue_items: List[OverdueSubmittalItem]


class AtRiskItem(BaseModel):
    submittal_id: str
    vendor: str
    days_overdue: int
    total_float_days: Optional[int]
    exceeds_recorded_float: bool
    downstream_activity_ids: List[str] = Field(default_factory=list)


class AssessRiskOutput(BaseModel):
    as_of: str
    critical_path_late: List[AtRiskItem]
    exceeding_float_ids: List[str]
    not_on_critical_path_ids: List[str]


def assess_submittal_risk(ctx: ToolContext, inp: AssessRiskInput) -> ToolResult:
    project = ctx.project
    critical: List[AtRiskItem] = []
    other: List[str] = []
    for i in inp.overdue_items:
        if not i.critical_path_impact:
            other.append(i.submittal_id)
            continue
        downstream: List[str] = []
        for pkg in project.packages():
            if str(pkg.get("csi_code")) == i.spec_section and pkg.get("cpm_order_activity_id"):
                downstream = [a["activity_id"] for a in project.downstream_activities(pkg["cpm_order_activity_id"])]
        critical.append(AtRiskItem(submittal_id=i.submittal_id, vendor=i.responsible_vendor, days_overdue=i.days_overdue,
                                   total_float_days=i.total_float_days,
                                   exceeds_recorded_float=i.total_float_days is not None and i.days_overdue > i.total_float_days,
                                   downstream_activity_ids=downstream))
    exceeding = [c.submittal_id for c in critical if c.exceeds_recorded_float]
    critical_cites = [i.citation for i in inp.overdue_items if i.critical_path_impact]
    out = AssessRiskOutput(as_of=ctx.today, critical_path_late=critical, exceeding_float_ids=exceeding, not_on_critical_path_ids=other)
    return ToolResult(output=out.model_dump(), summary=f"{len(critical)} late package(s) are on the critical path; {len(exceeding)} are already later than their recorded float.",
                      citations=critical_cites, **scored(citations=critical_cites))


def register(registry: ToolRegistry) -> None:
    registry.register(ToolSpec(
        name="match_vendor_replies", tier=1, group="analysis", input_model=MatchRepliesInput, output_model=MatchRepliesOutput,
        handler=match_vendor_replies, requires=["mailbox"],
        description="Match mailbox messages that have arrived to the vendors of the overdue submittals, and list vendors that have not replied. "
                    "Takes the overdue_items from track_submittals."))
    registry.register(ToolSpec(
        name="assess_submittal_risk", tier=1, group="analysis", input_model=AssessRiskInput, output_model=AssessRiskOutput,
        handler=assess_submittal_risk, requires=["schedule"],
        description="Say which overdue submittals put the schedule at risk: critical-path items, whether they are later than their recorded float, and the "
                    "downstream activities. Takes the overdue_items from track_submittals."))
