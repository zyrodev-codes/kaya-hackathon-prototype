"""Reports built from a job's stored record: model usage and the journal as Markdown.

Everything is read from the database rows (`llm_calls`, the journal); nothing is estimated here.
"""

from __future__ import annotations

import statistics
from typing import Any, Dict, List, Optional

from amber.core.db import get_db_connection


def usage(db_path: str, job_id: str) -> Optional[Dict[str, Any]]:
    """Per-run model facts: providers and models by role, calls, tokens, latency (sum and p50 per call), billed and list-price cost, cache hits."""
    conn = get_db_connection(db_path)
    try:
        if conn.execute("SELECT 1 FROM jobs WHERE job_id = ?", (job_id,)).fetchone() is None:
            return None
        rows = [dict(r) for r in conn.execute(
            "SELECT role, provider, model, input_tokens, output_tokens, latency_ms, cost_usd_list, cost_usd_billed, cache_hit, error "
            "FROM llm_calls WHERE job_id = ? ORDER BY created_at, rowid", (job_id,))]
    finally:
        conn.close()
    ok = [r for r in rows if not r["error"]]
    latencies = [r["latency_ms"] for r in ok if r["latency_ms"] is not None]
    billed = [r["cost_usd_billed"] for r in ok]
    listed = [r["cost_usd_list"] for r in ok]
    by_role: Dict[str, List[str]] = {}
    for r in rows:
        label = f"{r['provider']}/{r['model']}"
        if label not in by_role.setdefault(r["role"] or "?", []):
            by_role[r["role"] or "?"].append(label)
    return {
        "job_id": job_id,
        "llm_used": bool(rows),
        "mode": "llm" if rows else "deterministic",
        "statement": ("Models were called for this job." if rows else "No LLM used (deterministic mode)."),
        "providers": sorted({r["provider"] for r in rows if r["provider"]}),
        "models_by_role": by_role,
        "calls": len(rows), "failed_calls": len(rows) - len(ok),
        "input_tokens": sum(r["input_tokens"] or 0 for r in rows), "output_tokens": sum(r["output_tokens"] or 0 for r in rows),
        "latency_ms_total": sum(latencies), "latency_ms_p50": int(statistics.median(latencies)) if latencies else None,
        "cost_usd_billed": None if not ok or any(c is None for c in billed) else round(sum(billed), 6),
        "cost_usd_list_price": None if not ok or any(c is None for c in listed) else round(sum(listed), 6),
        "cache_hits": sum(1 for r in rows if r["cache_hit"]),
    }


def journal_markdown(journal: Dict[str, Any], usage_info: Optional[Dict[str, Any]] = None) -> str:
    """The journal as a Markdown document a project manager can read top to bottom (the audit rows in time order, then the model calls)."""
    lines: List[str] = [f"# Job journal: {journal['job_id']}", ""]
    counts = journal.get("event_counts", {})
    lines += [f"{journal['totals']['entries']} audit rows, {journal['totals']['specialist_calls']} specialist calls "
              f"({journal['totals']['failed_calls']} failed), {journal['totals']['llm_calls']} model calls.", ""]
    if usage_info:
        lines += ["## Models", "", f"- {usage_info['statement']}"]
        if usage_info["llm_used"]:
            roles = "; ".join(f"{role}: {', '.join(models)}" for role, models in usage_info["models_by_role"].items())
            lines += [f"- Models: {roles}",
                      f"- {usage_info['calls']} calls, {usage_info['input_tokens']} tokens in / {usage_info['output_tokens']} out, "
                      f"{usage_info['latency_ms_total']} ms in total (median {usage_info['latency_ms_p50']} ms per call), {usage_info['cache_hits']} from the cache",
                      f"- Billed cost: ${usage_info['cost_usd_billed']}; at list price: ${usage_info['cost_usd_list_price']}"]
        lines.append("")
    lines += ["## Timeline", ""]
    for e in journal["entries"]:
        who = f"{e['actor_type']}:{e['actor_id']}" if e.get("actor_id") else e["actor_type"]
        step = f" [{e['step_id']}]" if e.get("step_id") else ""
        lines.append(f"- `{e['timestamp']}` (job date {str(e.get('virtual_date') or '')[:10]}) **{e['event']}**{step} by {who}: {e.get('summary') or ''}")
    lines += ["", "## Specialist and tool calls", ""]
    for c in journal["specialist_calls"]:
        status = "ok" if c["ok"] else f"FAILED: {c['error']}"
        conf = f", confidence {c['confidence']}" if c.get("confidence") is not None else ""
        lines.append(f"- [{c['step_id']}] {c['specialist']} / {c['tool']}: {status}{conf}, {c['duration_ms']} ms, {c['citations']} citations")
    lines += ["", "## Model calls", ""]
    if journal["llm_calls"]:
        for c in journal["llm_calls"]:
            lines.append(f"- [{c['step_id']}] {c['role']} {c['provider']}/{c['model']}: {c['input_tokens']} in / {c['output_tokens']} out, {c['latency_ms']} ms, "
                         f"billed ${c['cost_usd_billed']}{', cache hit' if c['cache_hit'] else ''}{', ERROR ' + c['error'] if c['error'] else ''}")
    else:
        lines.append("- None (deterministic mode).")
    lines += ["", "## Counts by kind", ""] + [f"- {k}: {v}" for k, v in sorted(counts.items())]
    return "\n".join(lines) + "\n"
