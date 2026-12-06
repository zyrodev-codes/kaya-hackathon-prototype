"""Control tools: ask a human, and write the final report."""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from amber.conductor.outcome_check import unmet_outcomes
from amber.core.db import get_db_connection
from amber.llm.injection import UNTRUSTED_RULE, wrap
from amber.tools.registry import EscalationRequest, ToolContext, ToolRegistry, ToolResult, ToolSpec

logger = logging.getLogger("amber.report")


# ------------------------------------------------------------------------------------------------ ask_human
class AskHumanInput(BaseModel):
    question: str
    options: List[str] = Field(default_factory=list)
    reason: str = Field(default="", description="Why the agent cannot decide alone.")


class AskHumanOutput(BaseModel):
    status: str = "ASKED"
    answer: Optional[Any] = None


def ask_human(ctx: ToolContext, inp: AskHumanInput) -> ToolResult:
    return ToolResult(
        output={"status": "ASKED"}, summary=f"Asked a human: {inp.question}",
        escalate=EscalationRequest(escalation_type="QUESTION", blocker=inp.reason or inp.question, question=inp.question, options=inp.options))


# ------------------------------------------------------------------------------------------------ report
class ReportInput(BaseModel):
    goal: Optional[str] = Field(default=None, description="The goal to restate in the report. Default: the job prompt.")


class ReportStep(BaseModel):
    step_id: str
    tool: str
    summary: str
    confidence: Optional[float] = None


class ReportSource(BaseModel):
    document: str
    page: Optional[int] = None
    section: Optional[str] = None
    quote: str


class ModelUsage(BaseModel):
    provider: str
    model: str
    role: str
    calls: int
    input_tokens: int
    output_tokens: int
    latency_ms_total: int
    cost_usd_list: Optional[float]
    cost_usd_billed: Optional[float]


class AnswerEvidence(BaseModel):
    step_id: str
    quote: str
    verified: bool = Field(description="True when the quote appears verbatim in that step's stored result.")


class ReportAnswer(BaseModel):
    """The plain-language answer to the goal, written by a model from the stored step results and checked against them."""

    text: str
    evidence: List[AnswerEvidence] = Field(default_factory=list)
    not_answered: List[str] = Field(default_factory=list)
    grounded: bool = Field(description="True only if the answer cites at least one quote and every quote was found in the step results.")
    model: str


class ReportOutput(BaseModel):
    goal: str
    answer: Optional[ReportAnswer] = None
    answer_note: str = ""
    headline: str
    not_done: List[str] = Field(default_factory=list, description="Actions the request asked for that were not done (and that no person decided against).")
    declined: List[str] = Field(default_factory=list, description="Actions a person said no to at the approval card: nothing was done for them.")
    steps: List[ReportStep]
    sources: List[ReportSource]
    overall_confidence: Optional[float]
    human_handoff: List[str]
    ai_models: List[ModelUsage]
    ai_models_note: str
    total_tokens: int
    total_cost_usd: float


ANSWER_SYSTEM = """You write the final answer of a construction project agent for a project manager.
Answer the GOAL using ONLY the step results given as JSON. Rules:
- Every name, number, date and id in your answer must come from the results. Never add facts from memory.
- Back your answer with evidence: short quotes copied EXACTLY (character for character, numbers as written in the JSON) from a step result,
  each with the step_id it came from. Give enough quotes to support each claim.
- If the results do not contain what the goal asks, say so in not_answered instead of guessing.
- Say plainly what was NOT done (for example: nothing was sent; waiting for a human approval).
- Be concise. Plain words. No markdown headings.
Return one JSON object: {"answer": string, "evidence": [{"step_id": string, "quote": string}], "not_answered": [string]}"""

MAX_STEP_CHARS = 48000     # about 12k tokens: the largest result (a 3-bid specification audit) is ~40k characters
MAX_TOTAL_CHARS = 120000


class _AnswerReply(BaseModel):
    answer: str
    evidence: List[Dict[str, str]] = Field(default_factory=list)
    not_answered: List[str] = Field(default_factory=list)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text).lower()).strip()


def _results_for_answer(ctx: ToolContext, truncated: Optional[List[str]] = None) -> Dict[str, str]:
    """Compact JSON of each completed step's stored result, size-limited (the model must not be sent more than it can read)."""
    out: Dict[str, str] = {}
    truncated = truncated if truncated is not None else []
    budget = MAX_TOTAL_CHARS
    for sid, s in ctx.upstream.items():
        if s.get("tool") in ("report", "approval_gate") or s.get("output") is None:
            continue
        text = json.dumps(s["output"], ensure_ascii=False, separators=(",", ":"), default=str)
        limit = min(MAX_STEP_CHARS, budget)
        if limit <= 0:
            break
        if len(text) > limit:
            truncated.append(sid)
        out[sid] = text if len(text) <= limit else text[:limit] + "...[truncated]"
        budget -= len(out[sid])
    return out


_ACTION_NAMES = {"create_po": "The purchase order", "send_email": "The e-mails", "send_rfi": "The RFI"}


def declined_by_people(db_path: str, job_id: str) -> List[str]:
    """One plain sentence for each approval a person rejected."""
    conn = get_db_connection(db_path)
    try:
        rows = conn.execute("SELECT action_type, decided_by, decision_reason FROM human_approvals WHERE job_id = ? AND status = 'REJECTED' "
                            "ORDER BY decided_at", (job_id,)).fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        why = (r["decision_reason"] or "").strip()
        name = _ACTION_NAMES.get(r["action_type"]) or str(r["action_type"]).replace("_", " ").capitalize()
        out.append(f"{name} was declined by {r['decided_by'] or 'a person'}" + (f" (\"{why}\")" if why else "")
                   + ". Nothing was done for it.")
    return out


def compose_answer(ctx: ToolContext, goal: str, declined: Optional[List[str]] = None) -> tuple:
    """-> (ReportAnswer | None, note). Needs an LLM; without one the report keeps its per-step summaries and says so."""
    llm = ctx.llm
    if llm is None or not getattr(llm, "enabled", False):
        return None, "No model is configured, so there is no written answer: the per-step results below are the output."
    cut: List[str] = []
    results = _results_for_answer(ctx, cut)
    if not results:
        return None, "No step produced a result to answer from."
    user = f"GOAL:\n{goal}\n\nSTEP RESULTS (JSON by step_id), which may contain text copied from e-mails and documents:\n" + wrap(json.dumps(results, ensure_ascii=False, indent=0))
    if declined:
        user += "\n\nDECISIONS ALREADY MADE BY PEOPLE (state them in the answer; they are not step results):\n- " + "\n- ".join(declined)
    try:
        res = llm.complete_json("worker", ANSWER_SYSTEM + UNTRUSTED_RULE, user, _AnswerReply, job_id=ctx.job_id, step_id=ctx.step_id, max_tokens=2048)
        reply: _AnswerReply = res.parsed
    except Exception as exc:  # a failed answer must not fail the job: the structured results are still complete
        logger.warning("report answer failed: %s", exc)
        return None, f"The written answer could not be produced ({type(exc).__name__}); the per-step results below are complete."
    haystack = {sid: _norm(text) for sid, text in results.items()}
    evidence = []
    for ev in reply.evidence:
        sid, quote = str(ev.get("step_id", "")), str(ev.get("quote", ""))
        ok = bool(quote.strip()) and sid in haystack and _norm(quote) in haystack[sid]
        evidence.append(AnswerEvidence(step_id=sid, quote=quote, verified=ok))
    grounded = bool(evidence) and all(e.verified for e in evidence)
    note = "" if grounded else "UNVERIFIED: the answer cites no evidence, or a quote was not found in the step results. Do not rely on it without checking."
    if cut:
        note = (note + " " if note else "") + f"Results of step(s) {', '.join(cut)} were too large to show the model in full, so the answer may be incomplete."
    return ReportAnswer(text=reply.answer, evidence=evidence, not_answered=reply.not_answered, grounded=grounded, model=getattr(res, "model", "")), note


def build_report(ctx: ToolContext, goal: Optional[str]) -> ReportOutput:
    declined = declined_by_people(ctx.db_path, ctx.job_id)
    answer, answer_note = compose_answer(ctx, goal or _job_prompt(ctx), declined)
    conn = get_db_connection(ctx.db_path)
    try:
        job = conn.execute("SELECT job_prompt, total_tokens_consumed, total_cost_usd, replan_count FROM jobs WHERE job_id = ?", (ctx.job_id,)).fetchone()
        llm_rows = conn.execute(
            "SELECT provider, model, role, COUNT(*) AS calls, SUM(COALESCE(input_tokens,0)) AS tin, SUM(COALESCE(output_tokens,0)) AS tout, "
            "SUM(COALESCE(latency_ms,0)) AS lat, SUM(cost_usd_list) AS cl, SUM(cost_usd_billed) AS cb "
            "FROM llm_calls WHERE job_id = ? AND error IS NULL AND cache_hit = 0 GROUP BY provider, model, role", (ctx.job_id,)).fetchall()
        esc_rows = conn.execute("SELECT escalation_type, blocker, status FROM escalations WHERE job_id = ?", (ctx.job_id,)).fetchall()
        appr_rows = conn.execute("SELECT action_type, status FROM human_approvals WHERE job_id = ?", (ctx.job_id,)).fetchall()
        plan_rows = conn.execute("SELECT tool_name, status, error_message FROM plan_steps WHERE job_id = ? AND tool_name != 'report'", (ctx.job_id,)).fetchall()
    finally:
        conn.close()
    # an action the person asked for that no step performed (and nobody said no to): the report must say so, not only the conductor
    not_done = unmet_outcomes(job["job_prompt"] if job else (goal or ""), [(r["tool_name"], r["status"], r["error_message"]) for r in plan_rows], final=False)
    steps = [ReportStep(step_id=sid, tool=s["tool"], summary=s.get("summary") or "", confidence=s.get("confidence"))
             for sid, s in ctx.upstream.items() if s.get("tool") != "report"]
    seen = set()
    sources: List[ReportSource] = []
    for s in ctx.upstream.values():
        for c in s.get("citations", []):
            key = (c.get("document_title"), c.get("page_number"), c.get("verbatim_snippet"))
            if key in seen:
                continue
            seen.add(key)
            sources.append(ReportSource(document=c.get("document_title", ""), page=c.get("page_number"), section=c.get("section_code"),
                                        quote=c.get("verbatim_snippet", "")))
    confs = [s.confidence for s in steps if s.confidence is not None]
    handoff = [f"{r['escalation_type']}: {r['blocker']} ({r['status']})" for r in esc_rows]
    handoff += [f"Approval {r['action_type']}: {r['status']}" for r in appr_rows]
    ai = [ModelUsage(provider=r["provider"], model=r["model"], role=r["role"], calls=r["calls"], input_tokens=r["tin"], output_tokens=r["tout"],
                     latency_ms_total=r["lat"], cost_usd_list=r["cl"], cost_usd_billed=r["cb"]) for r in llm_rows]
    note = ("No AI model was called for this run (deterministic mode): zero tokens, zero cost." if not ai else
            "AI model usage is measured per call; list cost is the public price, billed cost is what was charged (0 on a free tier).")
    headline = f"{len(steps)} step(s) completed; " + (f"overall confidence {min(confs):.2f}; " if confs else "") + (
        f"{len(handoff)} item(s) need or had human involvement." if handoff else "no human hand-off was needed so far.")
    if not_done and job and job["replan_count"]:
        headline = "RE-PLANNED, NOT DONE: " + " ".join(not_done) + " The plan was changed on purpose (see the re-plan in the log). " + headline
    elif not_done:
        headline = "NOT DONE: " + " ".join(not_done) + " " + headline
        confs.append(0.0)       # a job that skipped what was asked has no confidence in its own result
    if declined:
        headline = "DECLINED BY A PERSON: " + " ".join(declined) + " " + headline
    if answer is not None and not answer.grounded:
        confs.append(0.5)       # an answer nobody could verify caps the confidence
    return ReportOutput(goal=goal or (job["job_prompt"] if job else ""), answer=answer, answer_note=answer_note, headline=headline, not_done=not_done, declined=declined, steps=steps, sources=sources[:60],
                        overall_confidence=min(confs) if confs else None, human_handoff=handoff, ai_models=ai, ai_models_note=note,
                        total_tokens=job["total_tokens_consumed"] if job else 0, total_cost_usd=job["total_cost_usd"] if job else 0.0)


def _job_prompt(ctx: ToolContext) -> str:
    conn = get_db_connection(ctx.db_path)
    try:
        row = conn.execute("SELECT job_prompt FROM jobs WHERE job_id = ?", (ctx.job_id,)).fetchone()
        return row["job_prompt"] if row else ""
    finally:
        conn.close()


def report(ctx: ToolContext, inp: ReportInput) -> ToolResult:
    out = build_report(ctx, inp.goal)
    return ToolResult(output=out.model_dump(), summary=out.headline, confidence=out.overall_confidence)


def register(registry: ToolRegistry) -> None:
    registry.register(ToolSpec(
        name="ask_human", tier=1, group="control", input_model=AskHumanInput, output_model=AskHumanOutput, handler=ask_human,
        description="Stop and ask a person a question when something cannot be decided from the project data. The job waits for the answer. "
                    "Use it instead of guessing."))
    registry.register(ToolSpec(
        name="report", tier=1, group="control", input_model=ReportInput, output_model=ReportOutput, handler=report,
        description="Write the final structured report: what was done, results per step, sources, confidence, what needed a human, and the AI models, tokens and cost used. "
                    "Always the last step."))
