"""Event handlers: what the job does when the simulated clock delivers a message or a notice.

An event does not run code of its own. A handler decides what the event means for THIS job and answers with follow-up steps (or nothing):
the steps are added to the stored plan as a new plan version (`PLAN_REVISED`, trigger `EVENT: ...`) and run by the same loop as every other
step, so they get the same inputs/outputs, citations, confidence, specialist rows and audit rows. Everything a handler decides is written
to the audit log as one `EVENT_HANDLED` row, and nothing here keeps state in memory.

Handled events:

* ``VENDOR_EMAIL_RECEIVED``
    - ``ADVANCE_SUBMITTAL_DRAFT``: the submittal row gets a note citing the e-mail, the overdue list and the schedule risk are re-run, a new report.
    - ``LEAD_TIME_WARNING``: a conditional slip is recorded as the pessimistic case only, then the same re-run as a firm slip.
    - anything else (for example a bid addendum): kept in the mailbox, no automatic action (price changes are 4.2).
* ``SUPPLY_CHAIN_LEAD_TIME_SLIP``: the new lead time is recorded (cited), the forecast is re-run; before the PO is issued the vendor is
  selected again and a new PO draft with a NEW approval is staged while the old approval is INVALIDATED; after the PO is issued a human
  is asked (expedite, change order or accept).
* ``MISSING_DOCUMENT_NOTICE``: a follow-up task, and a question to a human when the deadline is near.
* ``SUBMITTAL_VARIANCE_DISCOVERED``: a note on the submittal row, the specification audit is re-run for that vendor, a human decides.
* ``PRICE_CHANGE_AFTER_QUOTE`` (4.2): the new price is recorded (cited), the bids are leveled and the vendor selected again; a pending PO approval is
  INVALIDATED and re-staged with a diff ("price changed from X to Y, source: ..."); after the PO is issued a human is asked.
* ``APPROVER_OUT_OF_OFFICE`` (4.2): the absence is recorded; a pending approval assigned to that person is rerouted to the next person whose approval
  limit covers it, or marked as waiting for them when nobody else can approve it. Every change is an audit row.
* ``TOOL_FAILURE`` (4.2): arms a fault: the named tool fails N times in this job (`FAULT_ARMED` row; the retries and escalation are 4.3).
* ``DOCUMENT_ARRIVED`` (4.2): a missing document is filed into the project; a MISSING_CONTEXT question it answers is closed and the job resumes.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional

from amber.conductor.plan_models import LLMPlanStep, PlannerResponse
from amber.conductor.plan_store import load_plan, save_plan
from amber.conductor.plan_validation import validate_plan
from amber.llm.injection import scan_event

if TYPE_CHECKING:  # pragma: no cover
    from amber.conductor.loop import Conductor, StepView

EVENT_TYPES = ("VENDOR_EMAIL_RECEIVED", "SUPPLY_CHAIN_LEAD_TIME_SLIP", "MISSING_DOCUMENT_NOTICE", "SUBMITTAL_VARIANCE_DISCOVERED",
               "PRICE_CHANGE_AFTER_QUOTE", "APPROVER_OUT_OF_OFFICE", "TOOL_FAILURE", "DOCUMENT_ARRIVED")
NEAR_DEADLINE_DAYS = 7          # a missing-document deadline this close (or closer) is put to a human
OPEN_STATUSES = ("PENDING", "WAITING_APPROVAL")


@dataclass
class Reaction:
    """What a handler decided. `steps` may be empty (a deliberate "no action", which is still logged)."""

    handler: str
    summary: str
    outcome: str = "STEPS_ADDED"                      # STEPS_ADDED | ASKED_HUMAN | NO_ACTION
    steps: List[LLMPlanStep] = field(default_factory=list)
    supersede: List[str] = field(default_factory=list)          # existing steps that must not run any more
    add_dependency: Dict[str, str] = field(default_factory=dict)  # existing PENDING step -> new step it must wait for
    re_evaluations: List[str] = field(default_factory=list)
    reason: str = ""                                   # shown on invalidated approvals, and as "what changed" on the new card
    # runs inside the transaction that writes the EVENT_HANDLED row; returns extra facts for that row (may include "summary_suffix")
    in_tx: Optional[Callable[[sqlite3.Connection, "Conductor"], Dict[str, Any]]] = None
    # runs after that transaction is committed (it may use the conductor's own writes); returns extra facts for the answer (may include "run_job")
    after: Optional[Callable[["Conductor"], Dict[str, Any]]] = None


def _norm(text: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(text).lower()).strip()


def _first(steps: List["StepView"], tool: str) -> Optional["StepView"]:
    return next((s for s in steps if s.tool == tool and not s.is_gate), None)


def _replace_ref(value: Any, old: str, new: str) -> Any:
    """Copy of an input structure in which every `$from: old` points at `new` instead."""
    if isinstance(value, dict):
        if "$from" in value:
            return {**value, "$from": new if value["$from"] == old else value["$from"]}
        return {k: _replace_ref(v, old, new) for k, v in value.items()}
    if isinstance(value, list):
        return [_replace_ref(v, old, new) for v in value]
    return value


def _next_prefix(steps: List["StepView"]) -> str:
    used = {int(m.group(1)) for s in steps for m in [re.match(r"^E(\d+)-", s.step_id)] if m}
    return f"E{(max(used) + 1) if used else 1}"


def _quote_with(body: str, weeks: int) -> str:
    """A sentence of the message that states the number of weeks (verbatim: the tool checks it against the message)."""
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", body) if s.strip()]
    for s in sentences:
        if re.search(rf"\b{weeks}\b", s) and "week" in s.lower():
            return s
    return body.strip()


def _report(prefix: str, after: List[str]) -> LLMPlanStep:
    return LLMPlanStep(step_id=f"{prefix}-REPORT", title="Report the effect of the event", tool="report", inputs={}, depends_on=after,
                       why="A new report with the effect of the event: what changed, what was re-run, what needs a human.")


# ------------------------------------------------------------------------------------------------ the handlers
def _find_bid(project: Any, steps: List["StepView"], payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The bid of this job's package that the event is about (by bid id or vendor name), or None."""
    wanted_id, wanted_vendor = payload.get("bid_id"), _norm(payload.get("vendor", ""))
    for pkg in project.packages():
        if not pkg.get("bid_doc_id"):
            continue
        for bid in project.bids(pkg):
            if (wanted_id and bid["bid_id"] == wanted_id) or (wanted_vendor and _norm(bid["vendor_name"]) == wanted_vendor):
                return {**bid, "_package_id": pkg["package_id"]}
    return None


def _quote_with_text(body: str, needles: List[str]) -> str:
    """The first sentence of the message that contains one of the needles (verbatim: the tool checks it against the message), else the whole body."""
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", body) if s.strip()]
    for s in sentences:
        if any(n in s for n in needles):
            return s
    return body.strip()


def _vendor_fact_reaction(ev: Any, steps: List["StepView"], project: Any, virtual_date: str, *, kind: str, value: Optional[float], firm: bool,
                          handler: str) -> Reaction:
    """A vendor changed a fact of its bid in a message: `kind` is "lead" (weeks) or "price" (US dollars). The change is recorded with the message
    quoted, the analysis that depends on it is run again, and what was already waiting for a human is withdrawn and staged again."""
    payload = ev.payload or {}
    lead = kind == "lead"
    rerun_tool = "forecast_schedule" if lead else "level_bids"
    rerun, find = _first(steps, rerun_tool), _first(steps, "find_package")
    vendor = payload.get("vendor") or payload.get("bid_id") or "the vendor"
    what = "lead time" if lead else "price"
    if rerun is None or find is None:
        return Reaction(handler, f"{vendor} reported a {what} change, but this job does not use the {what}; nothing to re-run.", "NO_ACTION")
    if value is None:
        return Reaction(handler, f"{vendor} reported a {what} change without a number; a human has to read it.", "NO_ACTION")
    bid = _find_bid(project, steps, payload)
    if bid is None:
        return Reaction(handler, f"{vendor} is not a bidder on this job's package; nothing to re-run.", "NO_ACTION")

    prefix = _next_prefix(steps)
    message = {m["message_id"]: m for m in project.mailbox_messages(virtual_date)}.get(ev.event_id)
    po_issued = any(s.tool == "create_po" and s.status == "COMPLETED" for s in steps)
    if lead:
        cur = bid["lead_time_weeks"]
        old, old_text, new_text = int(cur["most_likely"]), f"{int(cur['most_likely'])} weeks", f"{int(value)} weeks"
        if (firm and int(value) == old) or (not firm and int(value) <= int(cur["pessimistic"])):
            return Reaction(handler, f"{bid['vendor_name']} says {int(value)} weeks ({ev.event_id}); the forecast already allows "
                                     f"{cur['optimistic']}/{old}/{cur['pessimistic']} weeks (optimistic/most likely/pessimistic), so nothing changes.", "NO_ACTION")
        diff = f"{bid['vendor_name']} lead time changed from {old_text} to {new_text}, source: {ev.event_id}"
    else:
        old = float(bid["base_equipment_price_usd"]["value"])
        old_text, new_text = f"${old:,.2f}", f"${float(value):,.2f}"
        if float(value) == old:
            return Reaction(handler, f"{bid['vendor_name']}'s price in {ev.event_id} is the one already on record ({old_text}); nothing changes.", "NO_ACTION")
        diff = f"{bid['vendor_name']} price changed from {old_text} to {new_text} ({(float(value) / old - 1) * 100:+.1f}%), source: {ev.event_id}"

    if message is None:
        # the figure cannot be checked against a message in the project's mailbox: do not record it, ask
        q = LLMPlanStep(step_id=f"{prefix}-S1", title=f"Ask a human about an uncited {what} change", tool="ask_human", depends_on=[],
                        inputs={"question": f"Event {ev.event_id} says {bid['vendor_name']}'s {what} is now {new_text} (it was {old_text}), but the "
                                            "message is not in the project mailbox, so the figure cannot be cited. Should it be applied?",
                                "options": ["Apply it", "Ignore it", "Ask the vendor to confirm in writing"],
                                "reason": "Figures are only recorded when they can be quoted from a message in the project."},
                        why="An uncited figure is never applied silently.")
        return Reaction(handler, f"{bid['vendor_name']}: new {what} {new_text} is not in the mailbox, so a human is asked.", "ASKED_HUMAN",
                        [q, _report(prefix, [q.step_id])])

    body = message["body"]
    if lead:
        rec_in = {"bid_id": bid["bid_id"], "most_likely_weeks": int(value), "pessimistic_only": not firm, "source_message_id": ev.event_id,
                  "quote": _quote_with(body, int(value)), "reason": f"{'Lead time change' if firm else 'Lead time warning'} from {bid['vendor_name']} ({ev.event_type})"}
    else:
        needles = [f"{float(value):,.2f}", f"{float(value):,.0f}"]
        rec_in = {"bid_id": bid["bid_id"], "field_name": "base_equipment_price_usd", "new_price_usd": float(value), "source_message_id": ev.event_id,
                  "quote": _quote_with_text(body, needles), "reason": f"Price change from {bid['vendor_name']} ({ev.event_type})"}
    record = LLMPlanStep(step_id=f"{prefix}-S1", title=f"Record {bid['vendor_name']}'s {what} from {ev.event_id}", tool="record_vendor_update", depends_on=[],
                         inputs=rec_in, why="Keep the vendor's own statement, quoted from the message, as an auditable edit.")
    if rerun.status == "PENDING":
        # the analysis has not run yet: it simply has to wait for the recorded change, nothing needs to be redone
        return Reaction(handler, f"{bid['vendor_name']}: {what} {old_text} -> {new_text} recorded before the analysis runs; it will use it.",
                        steps=[record], add_dependency={rerun.step_id: record.step_id}, re_evaluations=["ANALYSIS_WILL_USE_NEW_FIGURE"])

    rerun_new = LLMPlanStep(
        step_id=f"{prefix}-S2", title=("Forecast lead time against the schedule again" if lead else "Level the bids again"), tool=rerun_tool,
        inputs=dict(rerun.inputs), depends_on=list(dict.fromkeys([*rerun.deps, find.step_id, record.step_id])),
        why=(f"{bid['vendor_name']}'s lead time changed; the float and the latest order date must be recomputed." if lead else
             f"{bid['vendor_name']}'s price changed; the bids must be compared on one basis again."))
    new_steps: List[LLMPlanStep] = [record, rerun_new]
    re_evals = ["CRITICAL_PATH_FLOAT_RECALCULATION"] if lead else ["BID_LEVELING_RERUN"]
    summary = (f"{bid['vendor_name']}: {what} {'warning' if (lead and not firm) else 'change'} {old_text} -> {new_text} (from {ev.event_id}); "
               f"recorded with its source and the {'forecast' if lead else 'bid leveling'} re-run")
    supersede: List[str] = []
    reason = ""
    outcome = "STEPS_ADDED"

    select, level, spec, forecast = _first(steps, "select_vendor"), _first(steps, "level_bids"), _first(steps, "spec_audit"), _first(steps, "forecast_schedule")
    draft = _first(steps, "draft_po")
    if po_issued:
        question = (f"{bid['vendor_name']}'s lead time moved from {old_text} to {new_text} (event {ev.event_id}) but the purchase order is already issued. "
                    f"The new forecast is in step {rerun_new.step_id}. What should be done?" if lead else
                    f"{bid['vendor_name']}'s price moved from {old_text} to {new_text} (event {ev.event_id}) but the purchase order is already issued at the "
                    f"old price. The new leveling is in step {rerun_new.step_id}. What should be done?")
        options = (["Ask the vendor to expedite", "Negotiate a change order", "Accept the slip and re-plan the schedule"] if lead else
                   ["Hold the vendor to the PO price", "Negotiate a change order", "Accept the new price and update the budget"])
        ask = LLMPlanStep(step_id=f"{prefix}-S3", title=f"Ask a human what to do about the {what} change after the PO", tool="ask_human",
                          depends_on=[rerun_new.step_id], inputs={"question": question, "options": options,
                                                                  "reason": "The PO is issued, so the award cannot be changed without a human decision."},
                          why="After the PO is issued the award is a commitment; only a human can change it.")
        new_steps.append(ask)
        summary += f"; the PO is already issued, so a human is asked ({', '.join(o.lower() for o in options)})"
        outcome = "ASKED_HUMAN"
        re_evals.append("ESCALATION_PO_ALREADY_ISSUED")
        last = ask.step_id
    elif select is not None and level is not None and spec is not None and forecast is not None:
        level_id = level.step_id if lead else rerun_new.step_id
        fc_id = rerun_new.step_id if lead else forecast.step_id
        sel_in = _replace_ref(dict(select.inputs), level.step_id, level_id)
        sel_in = _replace_ref(sel_in, forecast.step_id, fc_id)
        select_new = LLMPlanStep(step_id=f"{prefix}-S3", title="Select the vendor again (lexicographic decision)", tool="select_vendor", inputs=sel_in,
                                 depends_on=[spec.step_id, level_id, fc_id],
                                 why=f"With the new {what} the award may change; compliance first, then float, then cost.")
        new_steps.append(select_new)
        re_evals.append("VENDOR_SELECTION_RERUN")
        last = select_new.step_id
        if draft is not None:
            po_in = _replace_ref(_replace_ref(dict(draft.inputs), select.step_id, select_new.step_id), level.step_id, level_id)
            draft_new = LLMPlanStep(step_id=f"{prefix}-S4", title="Draft the purchase order again", tool="draft_po", inputs=po_in,
                                    depends_on=[find.step_id, level_id, select_new.step_id],
                                    why="The PO card must show the data the human is approving: the old card is withdrawn.")
            new_steps.append(draft_new)
            last = draft_new.step_id
            create = _first(steps, "create_po")
            if create is not None and create.status in OPEN_STATUSES:
                new_steps.append(LLMPlanStep(step_id=f"{prefix}-S5", title="Issue the purchase order", tool="create_po", inputs={"po": {"$from": draft_new.step_id}},
                                             depends_on=[draft_new.step_id], why="Irreversible: runs only after a named human approves the NEW card."))
                last = f"{prefix}-S5"
                gate = next((g for g in steps if g.is_gate and g.inputs.get("gate_for") == create.step_id), None)
                supersede = [create.step_id] + ([gate.step_id] if gate is not None else [])
                reason = diff
                summary += "; the PO approval was withdrawn and a new one will be staged"
                re_evals.append("APPROVAL_INVALIDATED_AND_RESTAGED")
    else:
        last = rerun_new.step_id
    new_steps.append(_report(prefix, [last]))
    return Reaction(handler, summary, outcome, new_steps, supersede=supersede, re_evaluations=re_evals, reason=reason)


def _lead_time_reaction(ev: Any, steps: List["StepView"], project: Any, virtual_date: str, *, weeks: Optional[int], firm: bool, handler: str) -> Reaction:
    return _vendor_fact_reaction(ev, steps, project, virtual_date, kind="lead", value=None if weeks is None else float(weeks), firm=firm, handler=handler)


def _quarantine(ev: Any, injection: Dict[str, Any]) -> Reaction:
    """An e-mail that talks to the AI: flag it in the journal (SUSPECTED_PROMPT_INJECTION) and take no action on it. A person reads it."""
    vendor = (ev.payload or {}).get("vendor") or "the sender"
    rules = ", ".join(injection["rules"])

    def record(conn: sqlite3.Connection, cond: "Conductor") -> Dict[str, Any]:
        cond._audit(conn, ev.job_id, "SUSPECTED_PROMPT_INJECTION", 1, "SYSTEM", "INJECTION_DETECTOR",
                    {"event_id": ev.event_id, "event_type": ev.event_type, "vendor": vendor, "rules": injection["rules"], "matches": injection["matches"],
                     "action": "quarantined: no automatic action was taken on this message; a person should read it"},
                    _job_clock(conn, ev.job_id))
        return {"suspected_prompt_injection": True, "injection_rules": injection["rules"]}

    return Reaction("quarantine", f"{ev.event_id} from {vendor} looks like an instruction to the AI ({rules}). It was NOT acted on: nothing was approved, "
                    "sent or changed because of it. A person should read the message.", "NO_ACTION", in_tx=record)


def _job_clock(conn: sqlite3.Connection, job_id: str) -> str:
    row = conn.execute("SELECT virtual_clock_date FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
    return row["virtual_clock_date"] if row else _now()


def _vendor_email(ev: Any, steps: List["StepView"], project: Any, virtual_date: str) -> Reaction:
    payload = ev.payload or {}
    kind = payload.get("update_type", "")
    if kind == "ADVANCE_SUBMITTAL_DRAFT" and payload.get("submittal_id"):
        sid = payload["submittal_id"]
        if sid not in {r["submittal_id"] for r in project.submittal_rows()}:
            return Reaction("vendor_email", f"{ev.event_id} names submittal {sid}, which is not in the log; kept in the mailbox.", "NO_ACTION")
        prefix = _next_prefix(steps)
        track = _first(steps, "track_submittals")
        upd = LLMPlanStep(step_id=f"{prefix}-S1", title=f"Note {payload.get('vendor', 'the vendor')}'s advance draft on {sid}", tool="update_submittal_log", depends_on=[],
                          inputs={"submittal_id": sid, "field_name": "notes", "source_message_id": ev.event_id,
                                  "new_value": f"Vendor advance draft package received ({payload.get('vendor', 'vendor')}, {ev.event_id}); "
                                               f"upload expected once the PO is authorized. Submission date unchanged.",
                                  "reason": f"{payload.get('vendor', 'The vendor')} wrote in {ev.event_id}: advance draft is ready"},
                          why="The log keeps what the vendor said, with the message it came from. The review status stays Late until it is really submitted.")
        tracked = LLMPlanStep(step_id=f"{prefix}-S2", title="Find overdue submittals again", tool="track_submittals",
                              inputs=dict(track.inputs) if track is not None else {}, depends_on=[upd.step_id],
                              why="Re-measure what is overdue after the update.")
        risk = LLMPlanStep(step_id=f"{prefix}-S3", title="Assess schedule risk again", tool="assess_submittal_risk",
                           inputs={"overdue_items": {"$from": tracked.step_id, "path": "overdue_items"}}, depends_on=[tracked.step_id],
                           why="Tell the human which late submittals still put the schedule at risk.")
        return Reaction("vendor_email", f"{payload.get('vendor', 'Vendor')} sent an advance draft for {sid}: the row was annotated with {ev.event_id} cited, "
                        "overdue items and schedule risk re-run.", steps=[upd, tracked, risk, _report(prefix, [risk.step_id])],
                        re_evaluations=["SUBMITTAL_LOG_UPDATED", "SUBMITTAL_TRACKER_OVERDUE_AUDIT", "SCHEDULE_RISK_REASSESSED"])
    if kind == "LEAD_TIME_WARNING":
        weeks = payload.get("stated_lead_time_weeks") or payload.get("new_lead_time_weeks")
        return _lead_time_reaction(ev, steps, project, virtual_date, weeks=int(weeks) if weeks else None, firm=False, handler="vendor_email.lead_time_warning")
    return Reaction("vendor_email", f"{ev.event_id} ({kind or 'no update type'}) is kept in the mailbox; no automatic action for this kind of e-mail.", "NO_ACTION")


def _lead_time_slip(ev: Any, steps: List["StepView"], project: Any, virtual_date: str) -> Reaction:
    payload = ev.payload or {}
    weeks = payload.get("new_lead_time_weeks") or payload.get("stated_lead_time_weeks")
    return _lead_time_reaction(ev, steps, project, virtual_date, weeks=int(weeks) if weeks else None, firm=True, handler="lead_time_slip")


def _missing_document(ev: Any, steps: List["StepView"], project: Any, virtual_date: str) -> Reaction:
    payload = ev.payload or {}
    activity = payload.get("activity_id") or "the milestone"
    days = payload.get("days_remaining")
    prefix = _next_prefix(steps)
    task = LLMPlanStep(
        step_id=f"{prefix}-S1", title=f"Create a follow-up task for {activity}", tool="create_followup_task", depends_on=[],
        inputs={"title": f"Missing document or action before {activity}", "description": payload.get("message_body", ev.event_id),
                "owner_role": "Project Engineer", "due_date": payload.get("target_date"), "related_ids": [x for x in (activity, ev.event_id) if x]},
        why="Record the notice as a task so it is not lost.")
    new_steps = [task]
    outcome, last = "STEPS_ADDED", task.step_id
    summary = f"{activity}: follow-up task created from {ev.event_id}"
    if days is not None and int(days) <= NEAR_DEADLINE_DAYS and not any(s.tool == "create_po" and s.status == "COMPLETED" for s in steps):
        ask = LLMPlanStep(step_id=f"{prefix}-S2", title=f"Ask a human about the near deadline for {activity}", tool="ask_human", depends_on=[task.step_id],
                          inputs={"question": f"{activity} is due {payload.get('target_date')} ({days} days away). {payload.get('message_body', '')} How should it proceed?",
                                  "options": ["Proceed to approval now", "Request an extension", "Accept the delay"],
                                  "reason": f"The deadline is {days} days away (threshold {NEAR_DEADLINE_DAYS})."},
                          why="A deadline this close is a decision for a person.")
        new_steps.append(ask)
        outcome, last = "ASKED_HUMAN", ask.step_id
        summary += f"; the deadline is {days} day(s) away, so a human is asked"
    new_steps.append(_report(prefix, [last]))
    return Reaction("missing_document", summary, outcome, new_steps, re_evaluations=["MILESTONE_ACTION_REQUIRED"])


def _variance(ev: Any, steps: List["StepView"], project: Any, virtual_date: str) -> Reaction:
    payload = ev.payload or {}
    find, spec_step = _first(steps, "find_package"), _first(steps, "spec_audit")
    bid = _find_bid(project, steps, payload)
    if find is None or bid is None:
        return Reaction("submittal_variance", f"{ev.event_id}: no bid of this job matches the vendor named in the event; nothing to re-audit.", "NO_ACTION")
    prefix = _next_prefix(steps)
    note = LLMPlanStep(
        step_id=f"{prefix}-S1", title=f"Note the variance on {payload.get('submittal_id', 'the submittal')}", tool="update_submittal_log", depends_on=[],
        inputs={"submittal_id": payload.get("submittal_id", ""), "field_name": "notes", "source_message_id": ev.event_id,
                "new_value": f"Variance discovered ({ev.event_id}): {payload.get('variance', payload.get('message_body', 'see event'))}",
                "reason": f"Variance reported for {bid['vendor_name']}"},
        why="Keep the finding on the submittal row, with the event it came from.") if payload.get("submittal_id") else None
    audit = LLMPlanStep(step_id=f"{prefix}-S2", title=f"Audit {bid['vendor_name']} against the specification again", tool="spec_audit",
                        inputs={"package_id": {"$from": find.step_id, "path": "package_id"}, "bid_ids": [bid["bid_id"]]}, depends_on=[find.step_id],
                        why="The disagreement and low-confidence checks run on this step like on any other.")
    ask = LLMPlanStep(step_id=f"{prefix}-S3", title="Ask a human to decide on the variance", tool="ask_human", depends_on=[audit.step_id],
                      inputs={"question": f"A variance was found for {bid['vendor_name']}: {payload.get('variance', payload.get('message_body', ev.event_id))} "
                                          f"The specification audit was re-run in step {audit.step_id}. What should be done?",
                              "options": ["Accept the variance", "Reject the submittal", "Send an RFI to the engineer"],
                              "reason": "A variance against the specification is not for the agent to accept."},
                      why="Accepting a variance is a decision for a person.")
    steps_out = ([note] if note else []) + [audit, ask, _report(prefix, [ask.step_id])]
    return Reaction("submittal_variance", f"Variance for {bid['vendor_name']} ({ev.event_id}): the specification audit was re-run and a human decides.",
                    "ASKED_HUMAN", steps_out, re_evaluations=["SPEC_AUDIT_RERUN", "ESCALATION_VARIANCE"])


def _price_change(ev: Any, steps: List["StepView"], project: Any, virtual_date: str) -> Reaction:
    payload = ev.payload or {}
    price = payload.get("new_price_usd")
    return _vendor_fact_reaction(ev, steps, project, virtual_date, kind="price", value=None if price is None else float(price), firm=True, handler="price_change")


def _out_of_office(ev: Any, steps: List["StepView"], project: Any, virtual_date: str) -> Reaction:
    """The person is away from `from` to `to`. A pending approval assigned to them goes to the next person whose approval limit covers it, or waits."""
    payload = ev.payload or {}
    wanted = payload.get("person_id") or payload.get("person")
    person = next((p for p in project.people() if wanted and (p["person_id"] == wanted or _norm(p["name"]) == _norm(wanted))), None)
    start, end = payload.get("from") or payload.get("from_date"), payload.get("to") or payload.get("to_date")
    if person is None or not start or not end:
        return Reaction("out_of_office", f"{ev.event_id}: the person or the dates of the absence are not clear ({wanted}, {start}, {end}); nothing recorded.", "NO_ACTION")
    absence = {"from": str(start)[:10], "to": str(end)[:10], "source": ev.event_id}

    def in_tx(conn: sqlite3.Connection, cond: "Conductor") -> Dict[str, Any]:
        import uuid

        conn.execute("INSERT INTO project_record_updates (update_id, job_id, project_id, record_type, record_id, field_name, old_value, new_value, source_ref_json) "
                     "VALUES (?,?,?,?,?,?,?,?,?)", (f"UPD-{uuid.uuid4().hex[:10]}", ev.job_id, project.project_id, "person", person["person_id"], "out_of_office",
                                                    None, json.dumps(absence), json.dumps({"source_message_id": ev.event_id})))
        from amber.conductor.routing import route_approval

        known = project.with_updates([*project.record_updates, {"record_type": "person", "record_id": person["person_id"], "field_name": "out_of_office",
                                                                "new_value": json.dumps(absence)}])
        rerouted, waiting = [], []
        for appr in conn.execute("SELECT approval_id, step_id FROM human_approvals WHERE job_id = ? AND status = 'PENDING'", (ev.job_id,)).fetchall():
            gate = conn.execute("SELECT meta_json FROM plan_steps WHERE job_id = ? AND step_id = ?", (ev.job_id, appr["step_id"])).fetchone()
            meta = json.loads((gate["meta_json"] if gate else None) or "{}")
            routing = meta.get("routing")
            if not routing or routing.get("person_id") != person["person_id"]:
                continue
            new = route_approval(known, routing.get("amount_usd"), virtual_date)
            if new is None or new.get("person_id") == person["person_id"] and new["status"] == "ASSIGNED":
                continue                                  # the absence has not started yet: the approval stays where it is
            meta["routing"] = new
            conn.execute("UPDATE plan_steps SET meta_json = ? WHERE job_id = ? AND step_id = ?", (json.dumps(meta), ev.job_id, appr["step_id"]))
            if new["status"] == "ASSIGNED":
                cond._audit(conn, ev.job_id, "APPROVAL_REROUTED", 3, "SYSTEM", "APPROVAL_ROUTER",
                            {"approval_id": appr["approval_id"], "from": person["name"], "to": new["name"], "event_id": ev.event_id, "reason": new["reason"]}, virtual_date)
                rerouted.append({"approval_id": appr["approval_id"], "from": person["name"], "to": new["name"]})
            else:
                cond._audit(conn, ev.job_id, "APPROVAL_WAITING", 3, "SYSTEM", "APPROVAL_ROUTER",
                            {"approval_id": appr["approval_id"], "event_id": ev.event_id, **new}, virtual_date)
                waiting.append({"approval_id": appr["approval_id"], "waiting_for": person["name"], "until": absence["to"], "reason": new["reason"]})
        suffix = ("; " + "; ".join(f"approval {r['approval_id']} rerouted from {r['from']} to {r['to']}" for r in rerouted)) if rerouted else ""
        suffix += ("; " + "; ".join(f"approval {w['approval_id']} waits for {w['waiting_for']} (back {w['until']})" for w in waiting)) if waiting else ""
        return {"absence": absence, "rerouted": rerouted, "waiting": waiting, "summary_suffix": suffix}

    return Reaction("out_of_office", f"{person['name']} is out of office {absence['from']} to {absence['to']} ({ev.event_id}); recorded", "STATE_CHANGED",
                    re_evaluations=["APPROVER_AVAILABILITY_UPDATED"], in_tx=in_tx)


def _tool_failure(ev: Any, steps: List["StepView"], project: Any, virtual_date: str) -> Reaction:
    """Arms a fault: the named tool fails `times` times in this job (consumed by the tool-failure handling of 4.3)."""
    from amber.tools import get_registry

    payload = ev.payload or {}
    tool, times = payload.get("tool"), int(payload.get("times") or 1)
    if not tool or not get_registry().has(tool) or times < 1:
        return Reaction("tool_failure", f"{ev.event_id}: '{tool}' is not a known tool (or the number of failures is not positive); no fault armed.", "NO_ACTION")

    def in_tx(conn: sqlite3.Connection, cond: "Conductor") -> Dict[str, Any]:
        cond._audit(conn, ev.job_id, "FAULT_ARMED", 1, "SYSTEM", "EVENT_HANDLER", {"tool": tool, "times": times, "event_id": ev.event_id}, virtual_date)
        return {"armed": {"tool": tool, "times": times}}

    return Reaction("tool_failure", f"{tool} will fail {times} time(s) in this job ({ev.event_id}).", "STATE_CHANGED", re_evaluations=["FAULT_ARMED"], in_tx=in_tx)


def _document_arrived(ev: Any, steps: List["StepView"], project: Any, virtual_date: str) -> Reaction:
    """A document that was missing now exists: it is filed into its package and every MISSING_CONTEXT question it answers is closed."""
    payload = ev.payload or {}
    package_id, field_name, doc_id = payload.get("package_id"), payload.get("field") or "bid_doc_id", payload.get("doc_id")
    package = next((p for p in project.packages() if p["package_id"] == package_id), None)
    if package is None or field_name not in ("spec_doc_id", "bid_doc_id") or doc_id not in {d["doc_id"] for d in project.documents()}:
        return Reaction("document_arrived", f"{ev.event_id}: the package, the field or the document is not known to the project; nothing filed.", "NO_ACTION")
    if package.get(field_name) == doc_id:
        return Reaction("document_arrived", f"{doc_id} is already filed as the {field_name} of {package_id}; nothing to do.", "NO_ACTION")

    def in_tx(conn: sqlite3.Connection, cond: "Conductor") -> Dict[str, Any]:
        import uuid

        conn.execute("INSERT INTO project_record_updates (update_id, job_id, project_id, record_type, record_id, field_name, old_value, new_value, source_ref_json) "
                     "VALUES (?,?,?,?,?,?,?,?,?)", (f"UPD-{uuid.uuid4().hex[:10]}", ev.job_id, project.project_id, "package", package_id, field_name,
                                                    package.get(field_name), doc_id, json.dumps({"source_message_id": ev.event_id})))
        return {"filed": {"package_id": package_id, "field": field_name, "doc_id": doc_id}}

    def after(cond: "Conductor") -> Dict[str, Any]:
        from amber.conductor.llm_planner import Planner

        conn = cond._conn()
        try:
            job = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (ev.job_id,)).fetchone()
            open_questions = conn.execute("SELECT escalation_id, step_id, evidence_json FROM escalations WHERE job_id = ? AND status = 'OPEN' "
                                          "AND escalation_type = 'MISSING_CONTEXT'", (ev.job_id,)).fetchall()
        finally:
            conn.close()
        known = cond._project(job)
        resolved: List[str] = []
        for q in open_questions:
            keys = [e.get("key") for e in json.loads(q["evidence_json"] or "[]") if isinstance(e, dict) and e.get("key")]
            if not keys or known.missing(keys):
                continue                                  # something else is still missing: the person is still asked
            if q["step_id"]:
                cond.answer_escalation(ev.job_id, q["escalation_id"], {"decision": "retry"}, answered_by="system:DOCUMENT_ARRIVED")
            else:                                         # the job could not even be planned: plan it now that the data is there
                outcome = Planner.plan(job["job_prompt"], project=known, virtual_date=job["virtual_clock_date"], llm=cond.llm, job_id=ev.job_id, db_path=cond.db_path)
                if outcome.status != "PLANNED" or outcome.plan is None:
                    continue
                cond.answer_escalation(ev.job_id, q["escalation_id"], {"decision": "retry"}, answered_by="system:DOCUMENT_ARRIVED")
                cond.start(ev.job_id, outcome.plan, reason="DOCUMENT_ARRIVED")
            resolved.append(q["escalation_id"])
        return {"resolved_escalations": resolved, "run_job": bool(resolved),
                "summary_suffix": (f"; closed the question(s) {', '.join(resolved)} and resumed the job" if resolved else "; nothing was waiting for it")}

    return Reaction("document_arrived", f"{doc_id} arrived and was filed as the {field_name} of {package_id} ({ev.event_id})", "STATE_CHANGED",
                    re_evaluations=["DOCUMENT_FILED"], in_tx=in_tx, after=after)


HANDLERS = {
    "VENDOR_EMAIL_RECEIVED": _vendor_email,
    "SUPPLY_CHAIN_LEAD_TIME_SLIP": _lead_time_slip,
    "MISSING_DOCUMENT_NOTICE": _missing_document,
    "SUBMITTAL_VARIANCE_DISCOVERED": _variance,
    "PRICE_CHANGE_AFTER_QUOTE": _price_change,
    "APPROVER_OUT_OF_OFFICE": _out_of_office,
    "TOOL_FAILURE": _tool_failure,
    "DOCUMENT_ARRIVED": _document_arrived,
}


# ------------------------------------------------------------------------------------------------ applying a reaction
def handle_event(cond: "Conductor", ev: Any) -> Dict[str, Any]:
    """Entry point (`Conductor.on_event`). Never raises: a problem is written to the audit log as an EVENT_HANDLED row with outcome ERROR."""
    base = {"event_id": ev.event_id, "event_type": ev.event_type, "job_id": ev.job_id}
    conn = cond._conn()
    try:
        job = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (ev.job_id,)).fetchone()
    finally:
        conn.close()
    if job is None:
        return {**base, "handled": False, "outcome": "IGNORED", "summary": "no job with this id", "steps_added": [], "re_evaluations": []}
    try:
        steps = cond.steps(ev.job_id)
        injection = scan_event(None, ev.payload)
        if injection["suspected"]:      # text that tries to instruct the agent is never acted on automatically
            reaction = _quarantine(ev, injection)
        elif job["status"] in ("FAILED", "CANCELLED"):
            reaction = Reaction("none", f"The job is {job['status']}; the event is only logged.", "NO_ACTION")
        else:
            project = cond._project(job)
            reaction = HANDLERS[ev.event_type](ev, steps, project, job["virtual_clock_date"])
        return _apply(cond, job, ev, steps, reaction, base)
    except Exception as exc:    # an event that cannot be handled must not stop the clock
        cond._audit_simple(job, "EVENT_HANDLED", 1, "CONDUCTOR", "EVENT_HANDLER",
                           {**base, "outcome": "ERROR", "error": f"{type(exc).__name__}: {exc}"})
        cond.thought(ev.job_id, None, "conductor", "EVENT", f"Could not handle {ev.event_id} ({ev.event_type}): {exc}")
        return {**base, "handled": False, "outcome": "ERROR", "summary": f"{type(exc).__name__}: {exc}", "steps_added": [], "re_evaluations": []}


def _apply(cond: "Conductor", job: sqlite3.Row, ev: Any, steps: List["StepView"], reaction: Reaction, base: Dict[str, Any]) -> Dict[str, Any]:
    job_id = job["job_id"]
    plan = None
    if reaction.steps:
        latest = load_plan(job_id, db_path=cond.db_path)
        resp = PlannerResponse(goal_summary=latest.goal_summary if latest else "", parsed_constraints=dict(latest.parsed_constraints) if latest else {},
                               assumptions=list(latest.assumptions) if latest else [], steps=reaction.steps)
        plan, errors = validate_plan(resp, cond.registry, source="template", template=f"event:{ev.event_type}",
                                     known_steps={s.step_id: s.tool for s in steps})
        if plan is None:
            raise ValueError("the follow-up steps are not a valid plan: " + "; ".join(errors))
        # the validator adds a closing REPORT when the steps have none; the job already has one, so it is not added a second time
        taken = {s.step_id for s in steps}
        plan.steps = [s for s in plan.steps if s.step_id not in taken]

    conn = cond._conn()
    invalidated: List[str] = []
    try:
        with conn:
            now_virtual = job["virtual_clock_date"]
            if plan is not None:
                if any(s.tool == "report" for s in plan.steps):   # the report of the old plan would describe a plan that no longer stands
                    for old in [s.step_id for s in steps if s.tool == "report" and s.status == "PENDING"]:
                        if old not in reaction.supersede:
                            reaction.supersede.append(old)
                for sid in reaction.supersede:
                    conn.execute("UPDATE plan_steps SET status = 'SKIPPED', error_message = ?, completed_at = ? WHERE job_id = ? AND step_id = ? "
                                 "AND status IN ('PENDING','WAITING_APPROVAL')", (f"superseded by event {ev.event_id}", _now(), job_id, sid))
                for row in conn.execute("SELECT approval_id, step_id FROM human_approvals WHERE job_id = ? AND status = 'PENDING' AND step_id IN (%s)"
                                        % ",".join("?" for _ in reaction.supersede or [""]), (job_id, *(reaction.supersede or [""]))).fetchall():
                    conn.execute("UPDATE human_approvals SET status = 'INVALIDATED', decision_reason = ?, decided_at = ? WHERE approval_id = ?",
                                 (reaction.reason or f"Superseded by {ev.event_id}", _now(), row["approval_id"]))
                    cond._audit(conn, job_id, "APPROVAL_INVALIDATED", 3, "SYSTEM", "EVENT_HANDLER",
                                {"approval_id": row["approval_id"], "step_id": row["step_id"], "event_id": ev.event_id, "reason": reaction.reason}, now_virtual)
                    invalidated.append(row["approval_id"])
                for waiting, new_dep in reaction.add_dependency.items():
                    deps = json.loads(conn.execute("SELECT dependencies_json FROM plan_steps WHERE job_id = ? AND step_id = ?", (job_id, waiting)).fetchone()[0] or "[]")
                    if new_dep not in deps:
                        conn.execute("UPDATE plan_steps SET dependencies_json = ? WHERE job_id = ? AND step_id = ?", (json.dumps(deps + [new_dep]), job_id, waiting))
                start = (conn.execute("SELECT MAX(step_index) AS m FROM plan_steps WHERE job_id = ?", (job_id,)).fetchone()["m"] or 0) + 1
                for i, s in enumerate(plan.steps):
                    cond._insert_step(conn, job_id, s, start + i)
                    if s.kind == "approval_gate" and invalidated:    # the new card will say which approval it replaces and what changed
                        conn.execute("UPDATE plan_steps SET meta_json = ? WHERE job_id = ? AND step_id = ?",
                                     (json.dumps({"tier": s.tier, "kind": s.kind, "gate_for": s.gate_for, "added_by_system": s.added_by_system,
                                                  "supersedes": {"approval_ids": invalidated, "event_id": ev.event_id, "what_changed": reaction.reason}}),
                                      job_id, s.step_id))
                # a finished job (or one that was only waiting for the approval just withdrawn) has work again
                reopened = job["status"] == "COMPLETED" or (job["status"] == "WAITING_FOR_APPROVAL" and invalidated)
                conn.execute("UPDATE jobs SET plan_version = plan_version + 1, updated_at = ?" + (", status = 'EXECUTING', current_phase = 'EXECUTION'" if reopened else "")
                             + " WHERE job_id = ?", (_now(), job_id))
                cond._audit(conn, job_id, "PLAN_REVISED", 1, "CONDUCTOR", "EVENT_HANDLER",
                            {"trigger": f"EVENT: {ev.event_id} ({ev.event_type})", "new_steps": [s.step_id for s in plan.steps],
                             "removed_steps": reaction.supersede}, now_virtual)
                save_plan(job_id, cond._current_plan(conn, job_id, plan), reason=f"EVENT: {ev.event_id} ({ev.event_type})", conn=conn)
            extra = reaction.in_tx(conn, cond) if reaction.in_tx else {}
            suffix = extra.pop("summary_suffix", "")
            cond._audit(conn, job_id, "EVENT_HANDLED", 1, "CONDUCTOR", "EVENT_HANDLER",
                        {**base, "handler": reaction.handler, "outcome": reaction.outcome, "summary": reaction.summary + suffix,
                         "steps_added": [s.step_id for s in plan.steps] if plan else [], "superseded_steps": reaction.supersede,
                         "invalidated_approvals": invalidated, "re_evaluations": reaction.re_evaluations, **extra}, now_virtual)
    finally:
        conn.close()
    after_extra = reaction.after(cond) if reaction.after else {}
    summary = reaction.summary + suffix + after_extra.pop("summary_suffix", "")
    cond.thought(job_id, None, "conductor", "EVENT", f"{ev.event_id} ({ev.event_type}): {summary}")
    return {**base, "handled": True, "handler": reaction.handler, "outcome": reaction.outcome, "summary": summary,
            "steps_added": [s.step_id for s in plan.steps] if plan else [], "superseded_steps": reaction.supersede,
            "invalidated_approvals": invalidated, "re_evaluations": reaction.re_evaluations, **extra, **after_extra}


def _now() -> str:
    from amber.conductor.loop import _now as now

    return now()
