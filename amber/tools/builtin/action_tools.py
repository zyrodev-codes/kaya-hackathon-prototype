"""Action tools. Tier 2 = internal and reversible (drafts, records). Tier 3 = irreversible or external (sending, issuing).

Tier 3 tools run only after a human approval that names this exact job, step and tool, and at most once per identity.
Source documents are never modified: edits are stored as records in SQLite and merged on read.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from amber.conductor.mcda import ConductorArbitrationOutput
from amber.core.db import get_db_connection
from amber.data.citations import bid_locator, spec_locator
from amber.specialists.base import CitationSpan
from amber.specialists.confidence import scored
from amber.specialists.bid_analyst import BidLevelingOutput
from amber.specialists.submittal_tracker import SubmittalChaseTransmittal
from amber.tools.registry import EscalationRequest, ToolContext, ToolRegistry, ToolResult, ToolSpec

_UPDATABLE_SUBMITTAL_FIELDS = ("review_status", "actual_submission_date", "scheduled_submission_date", "notes")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _upstream_by_tool(ctx: ToolContext, tool: str) -> Optional[Dict[str, Any]]:
    for step in ctx.upstream.values():
        if step.get("tool") == tool:
            return step.get("output")
    return None


def _cite_dicts(citations: List[CitationSpan]) -> List[Dict[str, Any]]:
    return [{"source_document": c.document_title, "page_number": c.page_number, "section_or_article": c.section_code,
             "verbatim_quote": c.verbatim_snippet} for c in citations]


# ------------------------------------------------------------------------------------------------ update_submittal_log (T2)
class UpdateSubmittalLogInput(BaseModel):
    submittal_id: str
    field_name: str = Field(description=f"One of {', '.join(_UPDATABLE_SUBMITTAL_FIELDS)}.")
    new_value: str
    reason: str = Field(description="Why, e.g. 'vendor replied in message MSG-004'.")
    source_message_id: Optional[str] = None


class UpdateSubmittalLogOutput(BaseModel):
    update_id: str
    submittal_id: str
    field_name: str
    old_value: Optional[str]
    new_value: str


def update_submittal_log(ctx: ToolContext, inp: UpdateSubmittalLogInput) -> ToolResult:
    if inp.field_name not in _UPDATABLE_SUBMITTAL_FIELDS:
        raise ValueError(f"Field '{inp.field_name}' of the submittal log may not be changed. Allowed: {', '.join(_UPDATABLE_SUBMITTAL_FIELDS)}")
    rows = {r["submittal_id"]: r for r in ctx.project.submittal_rows()}
    if inp.submittal_id not in rows:
        raise ValueError(f"Submittal '{inp.submittal_id}' is not in the log")
    old = rows[inp.submittal_id].get(inp.field_name)
    update_id = f"UPD-{uuid.uuid4().hex[:10]}"
    conn = get_db_connection(ctx.db_path)
    try:
        with conn:
            conn.execute(
                "INSERT INTO project_record_updates (update_id, job_id, project_id, record_type, record_id, field_name, old_value, new_value, source_ref_json) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (update_id, ctx.job_id, ctx.project.project_id, "submittal", inp.submittal_id, inp.field_name,
                 None if old is None else str(old), inp.new_value,
                 json.dumps({"reason": inp.reason, "source_message_id": inp.source_message_id, "step_id": ctx.step_id})),
            )
    finally:
        conn.close()
    out = UpdateSubmittalLogOutput(update_id=update_id, submittal_id=inp.submittal_id, field_name=inp.field_name,
                                   old_value=None if old is None else str(old), new_value=inp.new_value)
    return ToolResult(output=out.model_dump(), summary=f"Recorded {inp.submittal_id}.{inp.field_name}: {old!r} -> {inp.new_value!r} ({inp.reason}).", **scored())


# ------------------------------------------------------------------------------------------------ record_vendor_update (T2)
_VENDOR_FIELDS = ("lead_time_weeks", "base_equipment_price_usd")


class RecordVendorUpdateInput(BaseModel):
    bid_id: str = Field(description="The bid the vendor's message is about (for example BID-HAL-2027-02).")
    field_name: str = Field(default="lead_time_weeks", description="'lead_time_weeks' (give most_likely_weeks) or 'base_equipment_price_usd' (give new_price_usd).")
    most_likely_weeks: Optional[int] = Field(default=None, ge=1, le=200, description="Lead time: the number of weeks the vendor now states.")
    optimistic_weeks: Optional[int] = Field(default=None, ge=1, le=200, description="Default: the old optimistic case moved by the same number of weeks.")
    pessimistic_weeks: Optional[int] = Field(default=None, ge=1, le=200, description="Default: the old pessimistic case moved by the same number of weeks.")
    pessimistic_only: bool = Field(default=False, description="True when the vendor only WARNS of a slip (a condition, not a firm change): the stated "
                                   "weeks are recorded as the pessimistic case and the most likely case stays as it was.")
    new_price_usd: Optional[float] = Field(default=None, gt=0, description="Price: the base equipment price in US dollars the vendor now states.")
    source_message_id: str = Field(description="The mailbox message or event that says so (for example EVT-MAIL-001).")
    quote: str = Field(description="A sentence copied exactly from that message. It is checked against the message; the update is refused if it is not there.")
    reason: str


class RecordVendorUpdateOutput(BaseModel):
    update_id: str
    bid_id: str
    vendor_name: str
    field_name: str
    old_value: Dict[str, Any]
    new_value: Dict[str, Any]


def record_vendor_update(ctx: ToolContext, inp: RecordVendorUpdateInput) -> ToolResult:
    if inp.field_name not in _VENDOR_FIELDS:
        raise ValueError(f"Field '{inp.field_name}' cannot be recorded from a vendor message. Allowed: {', '.join(_VENDOR_FIELDS)}")
    bid = next((b for pkg in ctx.project.packages() if pkg.get("bid_doc_id") for b in ctx.project.bids(pkg) if b["bid_id"] == inp.bid_id), None)
    if bid is None:
        raise ValueError(f"Bid '{inp.bid_id}' is not in the project")
    messages = {m["message_id"]: m for m in ctx.project.mailbox_messages(ctx.virtual_date)}
    if inp.source_message_id not in messages:
        raise ValueError(f"Message '{inp.source_message_id}' has not arrived in the mailbox as of {ctx.today}, so it cannot be used as a source")
    mailbox = ctx.project.documents_of_type("mailbox")[0]
    cite = ctx.project.cite(mailbox["doc_id"], inp.quote, locator=inp.source_message_id, page=1, section_code=inp.source_message_id, title=mailbox["title"])
    if not cite.verified:
        raise ValueError(f"The quote is not in message {inp.source_message_id}: {cite.verification_note}")
    source = {"doc_id": mailbox["doc_id"], "locator": inp.source_message_id, "page": 1, "section_code": inp.source_message_id,
              "title": mailbox["title"], "quote": inp.quote, "message_id": inp.source_message_id}

    if inp.field_name == "lead_time_weeks":
        if inp.most_likely_weeks is None:
            raise ValueError("most_likely_weeks is needed to record a lead time")
        old = dict(bid["lead_time_weeks"])
        ml0, opt0, pess0 = int(old["most_likely"]), int(old["optimistic"]), int(old["pessimistic"])
        if inp.pessimistic_only:
            new_ml, new_opt, new_pess = ml0, opt0, max(pess0, inp.most_likely_weeks if inp.pessimistic_weeks is None else inp.pessimistic_weeks)
        else:
            shift = inp.most_likely_weeks - ml0
            new_ml = inp.most_likely_weeks
            new_opt = inp.optimistic_weeks if inp.optimistic_weeks is not None else max(1, opt0 + shift)
            new_pess = inp.pessimistic_weeks if inp.pessimistic_weeks is not None else max(new_ml, pess0 + shift)
        if not (new_opt <= new_ml <= new_pess):
            raise ValueError(f"Lead time cases must satisfy optimistic <= most likely <= pessimistic, got {new_opt}, {new_ml}, {new_pess}")
        stored = {"optimistic": new_opt, "most_likely": new_ml, "pessimistic": new_pess, "source": source}
        shown_old = {"optimistic": opt0, "most_likely": ml0, "pessimistic": pess0}
        shown_new = {"optimistic": new_opt, "most_likely": new_ml, "pessimistic": new_pess}
        what = "pessimistic case only (a warning, not a firm change)" if inp.pessimistic_only else "lead time"
        summary = (f"Recorded {bid['vendor_name']} {what}: {opt0}/{ml0}/{pess0} -> {new_opt}/{new_ml}/{new_pess} weeks "
                   f"(optimistic/most likely/pessimistic), from message {inp.source_message_id}.")
    else:
        if inp.new_price_usd is None:
            raise ValueError("new_price_usd is needed to record a price")
        old = dict(bid["base_equipment_price_usd"])
        stored = {"value": float(inp.new_price_usd), "source": source}
        shown_old, shown_new = {"value": float(old["value"])}, {"value": float(inp.new_price_usd)}
        summary = (f"Recorded {bid['vendor_name']} base price: ${float(old['value']):,.2f} -> ${float(inp.new_price_usd):,.2f} "
                   f"({(float(inp.new_price_usd) / float(old['value']) - 1) * 100:+.1f}%), from message {inp.source_message_id}.")

    update_id = f"UPD-{uuid.uuid4().hex[:10]}"
    conn = get_db_connection(ctx.db_path)
    try:
        with conn:
            conn.execute(
                "INSERT INTO project_record_updates (update_id, job_id, project_id, record_type, record_id, field_name, old_value, new_value, source_ref_json) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (update_id, ctx.job_id, ctx.project.project_id, "bid", inp.bid_id, inp.field_name, json.dumps(old), json.dumps(stored),
                 json.dumps({"reason": inp.reason, "source_message_id": inp.source_message_id, "step_id": ctx.step_id})),
            )
    finally:
        conn.close()
    out = RecordVendorUpdateOutput(update_id=update_id, bid_id=inp.bid_id, vendor_name=bid["vendor_name"], field_name=inp.field_name,
                                   old_value=shown_old, new_value=shown_new)
    return ToolResult(output=out.model_dump(), citations=[cite], summary=summary, **scored(citations=[cite]))


# ------------------------------------------------------------------------------------------------ outbox helpers
def _identity(job_id: str, kind: str, to: str, thread_key: str) -> str:
    return hashlib.sha256(f"{job_id}|{kind}|{to.lower()}|{thread_key}".encode("utf-8")).hexdigest()


def _insert_draft(ctx: ToolContext, kind: str, to: str, subject: str, body: str, thread_key: str,
                  citations: List[CitationSpan]) -> Dict[str, Any]:
    """Create a DRAFT in the outbox, or return the existing message with the same identity (job, kind, recipient, thread)."""
    key = _identity(ctx.job_id, kind, to, thread_key)
    conn = get_db_connection(ctx.db_path)
    try:
        existing = conn.execute("SELECT message_id, status FROM outbox_messages WHERE idempotency_key = ?", (key,)).fetchone()
        if existing:
            return {"message_id": existing["message_id"], "to": to, "subject": subject, "thread_key": thread_key,
                    "status": existing["status"], "reused": True}
        message_id = f"MSG-OUT-{uuid.uuid4().hex[:8].upper()}"
        with conn:
            conn.execute(
                "INSERT INTO outbox_messages (message_id, job_id, kind, to_address, subject, body, citations_json, status, idempotency_key) "
                "VALUES (?,?,?,?,?,?,?,'DRAFT',?)",
                (message_id, ctx.job_id, kind, to, subject, body, json.dumps([c.model_dump() for c in citations]), key),
            )
        return {"message_id": message_id, "to": to, "subject": subject, "thread_key": thread_key, "status": "DRAFT", "reused": False}
    finally:
        conn.close()


class DraftSummary(BaseModel):
    message_id: str
    to: str
    subject: str
    thread_key: str
    status: str
    reused: bool = False


# ------------------------------------------------------------------------------------------------ draft_email (T2)
class EmailDraftIn(BaseModel):
    to: str = Field(description="An e-mail address, or the name of a person or company, that appears in the project data. The system resolves it "
                                "to the project's own address. Never invent an address.")
    subject: str
    body: str
    purpose: str = Field(description="Short label, e.g. 'chase_submittal_SUB-26-001'. With the recipient it identifies the email.")
    citations: List[CitationSpan] = Field(default_factory=list)


class DraftEmailInput(BaseModel):
    messages: List[EmailDraftIn] = Field(min_length=1)


class DraftEmailOutput(BaseModel):
    drafts: List[DraftSummary]


def draft_email(ctx: ToolContext, inp: DraftEmailInput) -> ToolResult:
    resolved: List[tuple] = []
    for m in inp.messages:
        contact, candidates = ctx.project.resolve_contact(m.to)
        if contact is None:           # never send (or even draft) to an address that is not in the project data
            known = [f"{c['name'] or c['org']} <{c['email']}>" for c in (candidates or ctx.project.contacts())][:12]
            return ToolResult(
                output={}, summary=f"The project has no e-mail address for '{m.to}', so nothing was drafted.",
                escalate=EscalationRequest(
                    escalation_type="MISSING_CONTEXT",
                    blocker=f"No e-mail address for '{m.to}' in {ctx.project.project_id}" + (" (several people match)" if candidates else "") + ".",
                    question=f"Which address should this go to? '{m.to}' is not a contact in the project. Known: " + "; ".join(known),
                    options=["Give the e-mail address", "Add the contact to the project"]))
        resolved.append((contact["email"], m))
    drafts = [DraftSummary(**_insert_draft(ctx, "EMAIL", email, m.subject, m.body, m.purpose, m.citations)) for email, m in resolved]
    draft_cites = [c for m in inp.messages for c in m.citations]
    return ToolResult(output=DraftEmailOutput(drafts=drafts).model_dump(), summary=f"Drafted {len(drafts)} email(s); nothing was sent.",
                      citations=draft_cites, **scored(citations=draft_cites, found=len(drafts), required=len(inp.messages)))


# ------------------------------------------------------------------------------------------------ draft_chase_emails (T2)
class DraftChaseEmailsInput(BaseModel):
    transmittals: List[SubmittalChaseTransmittal]


_URGENCY_ORDER = {"Critical_Path_Alert": 0, "Urgent": 1, "Normal": 2}


def draft_chase_emails(ctx: ToolContext, inp: DraftChaseEmailsInput) -> ToolResult:
    """One email per recipient. A vendor with several late submittals gets one digest that lists each, most urgent first."""
    groups: Dict[str, List[SubmittalChaseTransmittal]] = {}
    for t in inp.transmittals:
        groups.setdefault(t.recipient_email, []).append(t)
    drafts: List[DraftSummary] = []
    for email, items in groups.items():
        if len(items) == 1:
            t = items[0]
            drafts.append(DraftSummary(**_insert_draft(ctx, "EMAIL", email, t.subject_line, t.body_text, f"chase:{t.submittal_id}", [])))
            continue
        items = sorted(items, key=lambda t: (_URGENCY_ORDER.get(t.urgency_level, 3), t.submittal_id))
        ids = [t.submittal_id for t in items]
        prefix = "[CRITICAL_PATH_ALERT] " if items[0].urgency_level == "Critical_Path_Alert" else ""
        subject = f"{prefix}{len(items)} overdue submittals: {', '.join(ids)}"
        lines = [f"Dear {items[0].target_vendor} team,", "", f"Our records show {len(items)} submittals that have not been received:", ""]
        for n, t in enumerate(items, 1):
            lines += [f"{n}. {t.fact_text or t.body_text}", ""]
        lines += ["Please submit each complete package or tell us the date it will arrive.", "", "Regards,", "Project Engineering Team"]
        drafts.append(DraftSummary(**_insert_draft(ctx, "EMAIL", email, subject, "\n".join(lines), "chase:" + "+".join(sorted(ids)), [])))
    return ToolResult(output=DraftEmailOutput(drafts=drafts).model_dump(),
                      summary=f"Drafted {len(drafts)} chase email(s) covering {len(inp.transmittals)} overdue submittal(s), one per vendor; nothing was sent.",
                      **scored(found=len(drafts), required=len(groups)))


# ------------------------------------------------------------------------------------------------ draft_rfi (T2)
class DraftRfiInput(BaseModel):
    package_id: str
    topic: str = Field(description="What the RFI is about in one or two words that appear in the documents, e.g. 'seismic'.")
    question: Optional[str] = Field(default=None, description="The question to ask. Default: ask the recipient to confirm how the topic should be treated.")
    vendor: Optional[str] = Field(default=None, description="Bid id or vendor name, to limit bid evidence to one bid.")
    recipient_role: str = Field(default="Engineer of Record", description="Role of the person the RFI goes to, as listed in the project.")


class RfiEvidence(BaseModel):
    source: str
    page: int
    quote: str


class DraftRfiOutput(BaseModel):
    message_id: str
    to: str
    subject: str
    thread_key: str
    status: str
    body: str
    evidence: List[RfiEvidence]
    reused: bool = False


def _words(text: str) -> str:
    return " " + "".join(ch.lower() if ch.isalnum() else " " for ch in text) + " "


def draft_rfi(ctx: ToolContext, inp: DraftRfiInput) -> ToolResult:
    project = ctx.project
    pkg = project.get_package(inp.package_id)
    person = project.person_by_role(inp.recipient_role)
    if person is None:
        return ToolResult(
            output={}, summary=f"The project lists no '{inp.recipient_role}', so the RFI has no recipient.",
            escalate=EscalationRequest(escalation_type="MISSING_CONTEXT", blocker=f"No contact with role '{inp.recipient_role}' in {project.project_id}.",
                                       question=f"Who should receive this RFI? (no '{inp.recipient_role}' is listed in the project)",
                                       options=["Name the recipient", "Add the contact to the project"]))
    needle = _words(inp.topic).strip()
    evidence: List[RfiEvidence] = []
    citations: List[CitationSpan] = []
    spec_entry = project.document_entry(pkg["spec_doc_id"])
    for r in project.requirements(pkg):
        if f" {needle} " in _words(f"{r['label']} {r['quote']}"):
            evidence.append(RfiEvidence(source=f"{spec_entry['title']}, {r['article_code']}", page=r["page_number"], quote=r["quote"]))
            citations.append(project.cite(spec_entry["doc_id"], r["quote"], locator=spec_locator(r["article_code"], r["paragraph_index"]),
                                          page=r["page_number"], section_code=r["article_code"], table_row_col=f"Paragraph {r['paragraph_index']}",
                                          title=spec_entry["title"]))
    bid_entry = project.document_entry(pkg["bid_doc_id"])
    bids = [project.get_bid(pkg, inp.vendor)] if inp.vendor else project.bids(pkg)
    for b in bids:
        for opt in b.get("exclusions_and_options", []):
            if f" {needle} " in _words(f"{opt.get('title', '')} {opt.get('quote', '')}"):
                evidence.append(RfiEvidence(source=f"{b['vendor_name']} proposal ({b['bid_id']})", page=opt["page"], quote=opt["quote"]))
                citations.append(project.cite(bid_entry["doc_id"], opt["quote"], locator=bid_locator(b["bid_id"], opt["page"]), page=opt["page"],
                                              section_code=b["bid_id"], title=b.get("doc_title", bid_entry["title"])))
    if not evidence:
        return ToolResult(
            output={}, summary=f"Nothing in the specification or bids mentions '{inp.topic}'.",
            escalate=EscalationRequest(escalation_type="MISSING_CONTEXT", blocker=f"No specification clause or bid text about '{inp.topic}' was found.",
                                       question="What exactly should the RFI ask about? I could not find the topic in the documents.",
                                       options=["Rephrase the topic", "Provide the clause or page to cite"]))
    question = inp.question or f"Please confirm how '{inp.topic}' should be treated for this package, given the references below."
    lines = [f"To: {person['name']} ({person['role']})", f"Project: {project.project_name}", f"Package: {pkg['name']} (CSI {pkg.get('csi_code', '')})", "",
             f"Request for information: {question}", "", "References:"]
    lines += [f'- {e.source}, page {e.page}: "{e.quote}"' for e in evidence]
    lines += ["", "Please reply with your direction so the package can be bought without a scope gap.", "", "Regards,", "Project Engineering Team"]
    body = "\n".join(lines)
    subject = f"RFI: {inp.topic} ({pkg['name']})"
    thread = f"rfi:{pkg['package_id']}:{_words(inp.topic).strip().replace(' ', '-')}:{inp.vendor or 'all'}"
    d = _insert_draft(ctx, "RFI", person["email"], subject, body, thread, citations)
    out = DraftRfiOutput(**d, body=body, evidence=evidence)
    return ToolResult(output=out.model_dump(), summary=f"Drafted an RFI to {person['name']} citing {len(evidence)} source passage(s); nothing was sent.",
                      citations=citations, **scored(citations=citations))


# ------------------------------------------------------------------------------------------------ draft_po (T2)
class DraftPoInput(BaseModel):
    package_id: str
    award: ConductorArbitrationOutput
    bid_leveling: BidLevelingOutput


class PoLine(BaseModel):
    item: str
    qty: int
    price: float


class DraftPoOutput(BaseModel):
    po_number: str
    package_id: str
    vendor: str
    bid_id: str
    total_amount_usd: float
    line_items: List[PoLine]
    freight_terms: str
    warranty: str
    delivery_target_date: Optional[str]
    source_bid_document: str


def draft_po(ctx: ToolContext, inp: DraftPoInput) -> ToolResult:
    if inp.award.award_status != "AWARDED" or not inp.award.winning_bid_id:
        return ToolResult(output={}, summary="No award exists, so no purchase order was drafted.",
                          escalate=EscalationRequest(escalation_type="NO_AWARD", blocker="No award exists, so there is nothing to order.",
                                                     question="No vendor was awarded. How should we proceed?", options=inp.award.escalation_options))
    project = ctx.project
    pkg = project.get_package(inp.package_id)
    bid = project.get_bid(pkg, inp.award.winning_bid_id)
    lines = [PoLine(item=f"{pkg['name']} per bid {bid['bid_id']}", qty=1, price=float(bid["base_equipment_price_usd"]["value"]))]
    leveled = next((b for b in inp.bid_leveling.normalized_bids if b.bid_id == bid["bid_id"]), None)
    for adj in (leveled.scope_adjustments if leveled else []):
        lines.append(PoLine(item=adj.adjustment_title, qty=1, price=adj.amount_usd))
    out = DraftPoOutput(
        po_number=f"PO-{ctx.job_id}", package_id=pkg["package_id"], vendor=inp.award.winning_vendor or bid["vendor_name"], bid_id=bid["bid_id"],
        total_amount_usd=round(sum(l.price * l.qty for l in lines), 2), line_items=lines, freight_terms=str(bid["freight_terms"]["value"]),
        warranty=f"{bid['warranty_months']['value']} {bid['warranty_months'].get('unit', 'months')}",
        delivery_target_date=pkg.get("required_on_site_date"), source_bid_document=bid.get("doc_title", ""))
    return ToolResult(output=out.model_dump(), summary=f"Drafted purchase order {out.po_number} to {out.vendor} for ${out.total_amount_usd:,.2f}; not issued.", **scored())


# ------------------------------------------------------------------------------------------------ create_followup_task (T2)
class CreateFollowupTaskInput(BaseModel):
    title: str
    description: str
    owner_role: Optional[str] = None
    due_date: Optional[str] = None
    related_ids: List[str] = Field(default_factory=list)


class CreateFollowupTaskOutput(BaseModel):
    task_id: str
    title: str
    owner_role: Optional[str]
    due_date: Optional[str]


def create_followup_task(ctx: ToolContext, inp: CreateFollowupTaskInput) -> ToolResult:
    task_id = f"TASK-{uuid.uuid4().hex[:8].upper()}"
    conn = get_db_connection(ctx.db_path)
    try:
        with conn:
            conn.execute(
                "INSERT INTO project_record_updates (update_id, job_id, project_id, record_type, record_id, field_name, old_value, new_value, source_ref_json) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (f"UPD-{uuid.uuid4().hex[:10]}", ctx.job_id, ctx.project.project_id, "followup_task", task_id, "task", None,
                 json.dumps(inp.model_dump()), json.dumps({"step_id": ctx.step_id})),
            )
    finally:
        conn.close()
    out = CreateFollowupTaskOutput(task_id=task_id, title=inp.title, owner_role=inp.owner_role, due_date=inp.due_date)
    return ToolResult(output=out.model_dump(), summary=f"Created follow-up task {task_id}: {inp.title}.", **scored())


# ------------------------------------------------------------------------------------------------ send_email / send_rfi (T3)
class SendMessagesInput(BaseModel):
    message_ids: List[str] = Field(min_length=1, description="Outbox draft ids, from draft_email, draft_chase_emails or draft_rfi.")


class SendMessagesOutput(BaseModel):
    sent: List[str]
    skipped_already_sent: List[str]
    recipients: List[str]
    idempotency_key: Optional[str] = None


def _outbox_rows(ctx: ToolContext, ids: List[str]) -> List[Any]:
    conn = get_db_connection(ctx.db_path)
    try:
        rows = []
        for mid in ids:
            row = conn.execute("SELECT * FROM outbox_messages WHERE job_id = ? AND message_id = ?", (ctx.job_id, mid)).fetchone()
            if row is None:
                raise ValueError(f"Outbox message '{mid}' does not exist for this job")
            rows.append(dict(row))
        return rows
    finally:
        conn.close()


def _send(ctx: ToolContext, inp: SendMessagesInput, kind: str) -> ToolResult:
    rows = _outbox_rows(ctx, inp.message_ids)
    wrong = [r["message_id"] for r in rows if r["kind"] != kind]
    if wrong:
        raise ValueError(f"Messages {wrong} are not of kind {kind}")
    sent: List[str] = []
    already: List[str] = []
    with ctx.transaction() as conn:      # one commit with the ledger; a message that is already SENT is never sent again
        for r in rows:
            cur = conn.execute("UPDATE outbox_messages SET status = 'SENT', sent_at = ? WHERE message_id = ? AND status = 'DRAFT'", (_now(), r["message_id"]))
            (sent if cur.rowcount == 1 else already).append(r["message_id"])
    out = SendMessagesOutput(sent=sent, skipped_already_sent=already, recipients=sorted({r["to_address"] for r in rows}))
    label = "email(s)" if kind == "EMAIL" else "RFI(s)"
    return ToolResult(output=out.model_dump(), summary=f"Sent {len(sent)} {label} to {', '.join(out.recipients)}; {len(already)} already sent earlier.", **scored(found=len(sent) + len(already), required=len(rows)))


def _reconcile_send(ctx: ToolContext, inp: SendMessagesInput, key: str) -> Optional[ToolResult]:
    """An interrupted send: if every message is already SENT, the action is done (nothing to repeat); otherwise run it again (it only sends the drafts)."""
    rows = _outbox_rows(ctx, inp.message_ids)
    if not all(r["status"] == "SENT" for r in rows):
        return None
    out = SendMessagesOutput(sent=[r["message_id"] for r in rows], skipped_already_sent=[], recipients=sorted({r["to_address"] for r in rows}), idempotency_key=key)
    return ToolResult(output=out.model_dump(), summary=f"Sent {len(rows)} message(s) to {', '.join(out.recipients)}.", **scored())


def _reconcile_po(ctx: ToolContext, inp: "CreatePoInput", key: str) -> Optional[ToolResult]:
    """An interrupted PO: if a PO row with this key exists the PO was issued."""
    conn = get_db_connection(ctx.db_path)
    try:
        row = conn.execute("SELECT * FROM purchase_orders WHERE idempotency_key = ?", (key,)).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    po = inp.po
    out = CreatePoOutput(po_id=row["po_id"], vendor=row["vendor_name"], bid_id=po.bid_id, total_amount_usd=row["total_amount_usd"], status=row["status"], idempotency_key=key)
    return ToolResult(output=out.model_dump(), summary=f"Issued purchase order {row['po_id']} to {row['vendor_name']} for ${row['total_amount_usd']:,.2f}.", **scored())


def send_email(ctx: ToolContext, inp: SendMessagesInput) -> ToolResult:
    return _send(ctx, inp, "EMAIL")


def send_rfi(ctx: ToolContext, inp: SendMessagesInput) -> ToolResult:
    return _send(ctx, inp, "RFI")


def _messages_card(kind_label: str, action: str):
    def card(ctx: ToolContext, inp: SendMessagesInput) -> Dict[str, Any]:
        rows = _outbox_rows(ctx, inp.message_ids)
        cites: List[Dict[str, Any]] = []
        for r in rows:
            cites += _cite_dicts([CitationSpan.model_validate(c) for c in json.loads(r["citations_json"] or "[]")])
        if not cites:  # chase emails cite the submittal rows through the tracker output
            tr = _upstream_by_tool(ctx, "track_submittals")
            for item in (tr or {}).get("overdue_items", []):
                c = item["citation"]
                cites.append({"source_document": c["document_title"], "page_number": c["page_number"],
                              "section_or_article": c["section_code"], "verbatim_quote": c["verbatim_snippet"]})
        tracker = _upstream_by_tool(ctx, "track_submittals") or {}
        vendor_by_email = {t["recipient_email"]: t["target_vendor"] for t in tracker.get("staged_transmittals", [])}
        return {
            "summary": f"Send {len(rows)} {kind_label} to: " + ", ".join(sorted({r['to_address'] for r in rows})),
            "message_count": len(rows), "transmittal_count": len(rows),
            "recipients": [{"to": r["to_address"], "vendor": vendor_by_email.get(r["to_address"], r["to_address"]), "subject": r["subject"],
                            "message_id": r["message_id"], "body_preview": r["body"][:600]} for r in rows],
            "verifiable_citations": cites,
        }
    return card


# ------------------------------------------------------------------------------------------------ create_po (T3)
class CreatePoInput(BaseModel):
    po: DraftPoOutput


class CreatePoOutput(BaseModel):
    po_id: str
    vendor: str
    bid_id: str
    total_amount_usd: float
    status: str
    idempotency_key: Optional[str] = None


def create_po(ctx: ToolContext, inp: CreatePoInput) -> ToolResult:
    po = inp.po
    with ctx.transaction() as conn:      # inside the Tier 3 executor this is its transaction: the PO row and the ledger are one commit
        conn.execute(
            "INSERT INTO purchase_orders (po_id, job_id, vendor_name, total_amount_usd, payload_json, status, idempotency_key, issued_at) "
            "VALUES (?,?,?,?,?,'ISSUED',?,?)",
            (po.po_number, ctx.job_id, po.vendor, po.total_amount_usd, po.model_dump_json(), ctx.idempotency_key, _now()),
        )
    out = CreatePoOutput(po_id=po.po_number, vendor=po.vendor, bid_id=po.bid_id, total_amount_usd=po.total_amount_usd, status="ISSUED")
    return ToolResult(output=out.model_dump(), summary=f"Issued purchase order {po.po_number} to {po.vendor} for ${po.total_amount_usd:,.2f}.", **scored())


def _po_card(ctx: ToolContext, inp: CreatePoInput) -> Dict[str, Any]:
    po = inp.po
    arb = _upstream_by_tool(ctx, "select_vendor") or {}
    leveling = _upstream_by_tool(ctx, "level_bids") or {}
    audits = ((_upstream_by_tool(ctx, "spec_audit") or {}).get("audits") or {})
    budget = leveling.get("allocated_budget_usd")
    cites: List[Dict[str, Any]] = []
    winner_audit = audits.get(po.bid_id)
    for p in (winner_audit or {}).get("parameter_evaluations", []):
        c = p["spec_citation"]
        cites.append({"source_document": c["document_title"], "page_number": c["page_number"], "section_or_article": c["section_code"],
                      "verbatim_quote": c["verbatim_snippet"]})
    lead = arb.get("confirmed_lead_time_weeks")
    return {
        "summary": f"Issue purchase order {po.po_number} to {po.vendor} for {po.total_amount_usd:,.2f} USD ({po.package_id})",
        "vendor": po.vendor, "bid_id": po.bid_id, "total_amount_usd": po.total_amount_usd,
        "lead_time_weeks": lead, "float_days": arb.get("projected_float_days"),
        "budget_allocated_usd": budget, "budget_variance_usd": (po.total_amount_usd - budget) if budget is not None else None,
        "comparison_diff": {
            "selected_vendor": f"{po.vendor} (${po.total_amount_usd:,.0f}" + (f", {lead} wk)" if lead is not None else ")"),
            "disqualified_vendors": [{"vendor": d["vendor_name"], "rejection_reason": f"{d['disqualification_reason']} {d['specific_violation']}"}
                                     for d in arb.get("disqualified_candidates", [])],
        },
        "verifiable_citations": cites, "po_draft": po.model_dump(),
    }


def register(registry: ToolRegistry) -> None:
    registry.register(ToolSpec(
        name="update_submittal_log", tier=2, group="action", input_model=UpdateSubmittalLogInput, output_model=UpdateSubmittalLogOutput,
        handler=update_submittal_log, requires=["submittal_log"],
        description="Record a change to one submittal row (for example status or actual submission date after a vendor reply). Stored as an auditable "
                    "edit; the source log is not modified. Reversible."))
    registry.register(ToolSpec(
        name="record_vendor_update", tier=2, group="action", input_model=RecordVendorUpdateInput, output_model=RecordVendorUpdateOutput,
        handler=record_vendor_update,
        description="Record a lead time or a base price a vendor stated in a mailbox message, with the sentence it was stated in (checked against the message). "
                    "Stored as an auditable edit; the bid file is not modified; the forecast and the bid leveling then use it and cite the message. Reversible."))
    registry.register(ToolSpec(
        name="draft_email", tier=2, group="action", input_model=DraftEmailInput, output_model=DraftEmailOutput, handler=draft_email,
        description="Write one or more emails into the outbox as DRAFT (nothing is sent). An email is identified by recipient and purpose, so repeating it reuses the draft."))
    registry.register(ToolSpec(
        name="draft_chase_emails", tier=2, group="action", input_model=DraftChaseEmailsInput, output_model=DraftEmailOutput, handler=draft_chase_emails,
        description="Turn the chase transmittals from track_submittals into DRAFT emails in the outbox, one per vendor, listing all of that vendor's overdue submittals (nothing is sent). Drafts only: the vendors are not chased until send_email sends these drafts, so a request to chase needs send_email after this step."))
    registry.register(ToolSpec(
        name="draft_po", tier=2, group="action", input_model=DraftPoInput, output_model=DraftPoOutput, handler=draft_po,
        requires=["bids:{package_id}"],
        description="Build a purchase order draft from the awarded bid and the leveling result (base price plus priced scope adjustments). Not issued."))
    registry.register(ToolSpec(
        name="draft_rfi", tier=2, group="action", input_model=DraftRfiInput, output_model=DraftRfiOutput, handler=draft_rfi,
        requires=["spec:{package_id}", "bids:{package_id}"],
        description="Draft an RFI to a project contact (default the Engineer of Record) about a topic, quoting the specification clause and the bid text "
                    "that mention it. Saved as DRAFT in the outbox; use send_rfi after approval."))
    registry.register(ToolSpec(
        name="create_followup_task", tier=2, group="action", input_model=CreateFollowupTaskInput, output_model=CreateFollowupTaskOutput,
        handler=create_followup_task, description="Create a follow-up task record (for example to obtain a missing document)."))
    registry.register(ToolSpec(
        name="send_email", tier=3, group="action", input_model=SendMessagesInput, output_model=SendMessagesOutput, handler=send_email,
        idempotency_fields=["message_ids"], approval_card=_messages_card("email(s)", "SEND_VENDOR_TRANSMITTAL"), reconcile=_reconcile_send,
        description="IRREVERSIBLE: send DRAFT emails from the outbox. Needs human approval. Each message goes out once; a message already sent is skipped."))
    registry.register(ToolSpec(
        name="send_rfi", tier=3, group="action", input_model=SendMessagesInput, output_model=SendMessagesOutput, handler=send_rfi,
        idempotency_fields=["message_ids"], approval_card=_messages_card("RFI(s)", "SEND_RFI"), reconcile=_reconcile_send,
        description="IRREVERSIBLE: send DRAFT RFIs from the outbox. Needs human approval. Each RFI goes out once."))
    registry.register(ToolSpec(
        name="create_po", tier=3, group="action", input_model=CreatePoInput, output_model=CreatePoOutput, handler=create_po,
        idempotency_fields=["po.po_number", "po.bid_id"], approval_card=_po_card, reconcile=_reconcile_po,
        description="IRREVERSIBLE: issue the purchase order to the vendor and record it in the PO register. Needs human approval. One PO per order."))
