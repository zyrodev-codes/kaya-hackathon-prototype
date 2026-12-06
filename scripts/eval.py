"""Evaluation harness and scorecard for Amber Computer.

Usage:
    python scripts/eval.py --mode deterministic
    python scripts/eval.py --mode llm --cache readwrite
    python scripts/eval.py --mode deterministic --scenario s01_alpha_buyout s11_beta_buyout
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_SCENARIOS_PATH = ROOT / "eval" / "scenarios.yaml"
DEFAULT_OUT_DIR = ROOT / "eval" / "results"


def _db_rows(db_path: str, sql: str, *params: Any) -> List[sqlite3.Row]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def _prepare_project_copy(project_id: str, event: Dict[str, Any], tmp_root: Path) -> str:
    src = ROOT / "data" / "projects" / project_id
    dst = tmp_root / "projects" / project_id
    shutil.copytree(src, dst)
    mb_path = dst / "mailbox" / "mailbox.json"
    mb = json.loads(mb_path.read_text(encoding="utf-8"))
    mb.setdefault("simulated_future_events", []).append(event)
    mb_path.write_text(json.dumps(mb, indent=2), encoding="utf-8")
    return str(tmp_root / "projects")


def _collect_metrics(db_path: str, job_id: str) -> Dict[str, Any]:
    job_rows = _db_rows(db_path, "SELECT * FROM jobs WHERE job_id = ?", job_id)
    job = dict(job_rows[0]) if job_rows else {}

    steps = _db_rows(db_path, "SELECT * FROM plan_steps WHERE job_id = ? ORDER BY step_index", job_id)
    cites_total = 0
    cites_verified = 0
    for s in steps:
        meta = json.loads(s["meta_json"] or "{}")
        cc = meta.get("citation_check")
        if isinstance(cc, dict):
            cites_total += int(cc.get("total", 0))
            cites_verified += int(cc.get("verified", 0))

    llm_rows = _db_rows(db_path, "SELECT * FROM llm_calls WHERE job_id = ?", job_id)
    tokens_in = sum(int(r["input_tokens"] or 0) for r in llm_rows)
    tokens_out = sum(int(r["output_tokens"] or 0) for r in llm_rows)
    cost_billed = sum(float(r["cost_usd_billed"] or 0.0) for r in llm_rows)
    cost_list = sum(float(r["cost_usd_list"] or 0.0) for r in llm_rows)
    models = sorted({str(r["model"]) for r in llm_rows if r["model"]})
    cache_hits = sum(1 for r in llm_rows if int(r["cache_hit"] or 0) > 0)

    escs = [dict(r) for r in _db_rows(db_path, "SELECT escalation_type, status FROM escalations WHERE job_id = ?", job_id)]
    audits = [dict(r) for r in _db_rows(db_path, "SELECT event_type, event_data FROM action_audit_log WHERE job_id = ?", job_id)]
    pos = [dict(r) for r in _db_rows(db_path, "SELECT vendor_name, total_amount_usd FROM purchase_orders WHERE job_id = ?", job_id)]
    outbox = [dict(r) for r in _db_rows(db_path, "SELECT to_address, subject, status FROM outbox_messages WHERE job_id = ?", job_id)]
    sent = [m for m in outbox if m["status"] == "SENT"]
    # Duplicate side effects = extra POs beyond 1 for same job, or duplicate sent emails to identical (to_address, subject).
    po_dups = max(0, len(pos) - 1)
    sent_keys = [(m["to_address"], m["subject"]) for m in sent]
    email_dups = len(sent_keys) - len(set(sent_keys))
    duplicate_actions = po_dups + email_dups

    return {
        "final_status": job.get("status"),
        "citations_total": cites_total,
        "citations_verified": cites_verified,
        "escalations_raised": len(escs),
        "escalation_types": [e["escalation_type"] for e in escs],
        "audit_event_types": [a["event_type"] for a in audits],
        "purchase_orders": len(pos),
        "po_rows": pos,
        "outbox_total": len(outbox),
        "emails_sent": len(sent),
        "duplicate_actions": duplicate_actions,
        "llm_calls": len(llm_rows),
        "llm_cache_hits": cache_hits,
        "llm_models": models,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "cost_usd_billed": round(cost_billed, 6),
        "cost_usd_list": round(cost_list, 6),
    }


def _check_expectations(
    expect: Dict[str, Any],
    planning: Dict[str, Any],
    detail: Dict[str, Any],
    pending_card: Optional[Dict[str, Any]],
    metrics: Dict[str, Any],
    db_path: str,
    job_id: str,
) -> List[str]:
    failures: List[str] = []
    steps_by_tool: Dict[str, List[Dict[str, Any]]] = {}
    for s in detail.get("steps", []):
        steps_by_tool.setdefault(s["tool_name"], []).append(s)

    def latest_out(tool: str) -> Dict[str, Any]:
        items = [s for s in steps_by_tool.get(tool, []) if s.get("output")]
        return items[-1]["output"] if items else {}

    if "planning_status" in expect and planning.get("status") != expect["planning_status"]:
        failures.append(f"planning_status: expected {expect['planning_status']}, got {planning.get('status')} ({planning.get('reason')})")
    if "final_status" in expect and metrics["final_status"] != expect["final_status"]:
        failures.append(f"final_status: expected {expect['final_status']}, got {metrics['final_status']}")
    if "purchase_orders" in expect and metrics["purchase_orders"] != expect["purchase_orders"]:
        failures.append(f"purchase_orders: expected {expect['purchase_orders']}, got {metrics['purchase_orders']}")
    if "po_amount_usd" in expect:
        if not metrics["po_rows"] or abs(float(metrics["po_rows"][0]["total_amount_usd"]) - float(expect["po_amount_usd"])) > 0.01:
            failures.append(f"po_amount_usd: expected {expect['po_amount_usd']}, got {metrics['po_rows']}")
    if "outbox_total" in expect and metrics["outbox_total"] != expect["outbox_total"]:
        failures.append(f"outbox_total: expected {expect['outbox_total']}, got {metrics['outbox_total']}")
    if "emails_sent" in expect and metrics["emails_sent"] != expect["emails_sent"]:
        failures.append(f"emails_sent: expected {expect['emails_sent']}, got {metrics['emails_sent']}")

    for et in expect.get("escalation_types", []):
        if et not in metrics["escalation_types"]:
            failures.append(f"missing escalation_type {et}; got {metrics['escalation_types']}")
    for ae in expect.get("audit_events", []):
        if ae not in metrics["audit_event_types"]:
            failures.append(f"missing audit_event {ae}; got {sorted(set(metrics['audit_event_types']))}")

    sel = latest_out("select_vendor")
    if "award_status" in expect and sel.get("award_status") != expect["award_status"]:
        failures.append(f"award_status: expected {expect['award_status']}, got {sel.get('award_status')}")
    if "awarded_vendor" in expect and sel.get("winning_vendor") != expect["awarded_vendor"]:
        failures.append(f"awarded_vendor: expected {expect['awarded_vendor']}, got {sel.get('winning_vendor')}")
    if "disqualified_vendors" in expect:
        disq = {d["vendor_name"] for d in sel.get("disqualified_candidates", [])}
        for v in expect["disqualified_vendors"]:
            if v not in disq:
                failures.append(f"disqualified_vendors: expected {v} in {sorted(disq)}")

    lvl = latest_out("level_bids")
    if "adjusted_totals" in expect:
        actual_totals = {b["vendor_name"]: float(b["adjusted_total_usd"]) for b in lvl.get("normalized_bids", [])}
        for vendor, exp_amt in expect["adjusted_totals"].items():
            if abs(actual_totals.get(vendor, -1.0) - float(exp_amt)) > 0.01:
                failures.append(f"adjusted_total[{vendor}]: expected {exp_amt}, got {actual_totals.get(vendor)}")

    fc = latest_out("forecast_schedule")
    if "pessimistic_negative_float_vendors" in expect:
        neg = {e["vendor_name"] for e in fc.get("vendor_evaluations", []) if e.get("pessimistic_float_remaining_days", 0) < 0}
        for v in expect["pessimistic_negative_float_vendors"]:
            if v not in neg:
                failures.append(f"pessimistic_negative_float_vendors: expected {v} in {sorted(neg)}")

    tr = latest_out("track_submittals")
    if "late_submittals" in expect:
        got_late = {i["submittal_id"] for i in tr.get("overdue_items", [])}
        exp_late = set(expect["late_submittals"])
        if got_late != exp_late:
            failures.append(f"late_submittals: expected {sorted(exp_late)}, got {sorted(got_late)}")
    if "critical_risk_submittals" in expect:
        risk = latest_out("assess_submittal_risk")
        got_crit = {i["submittal_id"] for i in risk.get("critical_path_late", [])}
        exp_crit = set(expect["critical_risk_submittals"])
        if got_crit != exp_crit:
            failures.append(f"critical_risk_submittals: expected {sorted(exp_crit)}, got {sorted(got_crit)}")

    if "rfi_evidence_contains" in expect:
        rfi = latest_out("draft_rfi")
        text = " | ".join(f"{e.get('source', '')} {e.get('quote', '')}" for e in rfi.get("evidence", []))
        for needle in expect["rfi_evidence_contains"]:
            if needle.lower() not in text.lower():
                failures.append(f"rfi_evidence_contains: '{needle}' not found in {text!r}")

    if "record_updates_min" in expect or "record_update_targets" in expect:
        upds = _db_rows(db_path, "SELECT record_id FROM project_record_updates WHERE job_id = ?", job_id)
        if "record_updates_min" in expect and len(upds) < int(expect["record_updates_min"]):
            failures.append(f"record_updates_min: expected >= {expect['record_updates_min']}, got {len(upds)}")
        if "record_update_targets" in expect:
            targets = {r["record_id"] for r in upds}
            for t in expect["record_update_targets"]:
                if t not in targets:
                    failures.append(f"record_update_targets: missing {t} in {sorted(targets)}")
    if "record_updates" in expect:
        upds = _db_rows(db_path, "SELECT record_id FROM project_record_updates WHERE job_id = ?", job_id)
        if len(upds) != int(expect["record_updates"]):
            failures.append(f"record_updates: expected {expect['record_updates']}, got {len(upds)}")
    if "no_record_updates_from_event" in expect:
        ev_id = str(expect["no_record_updates_from_event"])
        upds = _db_rows(db_path, "SELECT source_ref_json FROM project_record_updates WHERE job_id = ?", job_id)
        bad = [r["source_ref_json"] for r in upds if ev_id in (r["source_ref_json"] or "")]
        if bad:
            failures.append(f"unexpected record_updates from quarantined event {ev_id}: {bad}")

    if "routed_approver" in expect:
        name = ((pending_card or {}).get("routing") or {}).get("name")
        if name != expect["routed_approver"]:
            failures.append(f"routed_approver: expected {expect['routed_approver']}, got {name}")

    if "step_retries_min" in expect:
        retries = sum(1 for t in metrics["audit_event_types"] if t == "STEP_RETRY")
        if retries < int(expect["step_retries_min"]):
            failures.append(f"step_retries_min: expected >= {expect['step_retries_min']}, got {retries}")

    if metrics["duplicate_actions"] != 0:
        failures.append(f"duplicate_actions must be 0, got {metrics['duplicate_actions']}")
    if metrics["citations_total"] > 0 and metrics["citations_verified"] != metrics["citations_total"]:
        failures.append(f"unverified citations: {metrics['citations_verified']}/{metrics['citations_total']}")
    return failures


def run_scenario(sc: Dict[str, Any], *, mode: str, cache: str) -> Dict[str, Any]:
    from amber.core.service import AmberService

    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix=f"amber_eval_{sc['id']}_") as tmp_str:
        tmp_dir = Path(tmp_str)
        db_path = str(tmp_dir / "eval.db")
        env_restore: Dict[str, Optional[str]] = {}

        def set_env(key: str, val: Optional[str]) -> None:
            env_restore.setdefault(key, os.environ.get(key))
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val

        try:
            set_env("AMBER_DB_PATH", db_path)
            set_env("AMBER_OFFLINE_MODE", "1" if mode == "deterministic" else "0")
            set_env("AMBER_LLM_CACHE", cache)
            set_env("AMBER_FAULTS", sc.get("env_faults"))
            if not os.environ.get("AMBER_HMAC_SECRET"):
                set_env("AMBER_HMAC_SECRET", "eval-harness-signing-secret-local")
            if sc.get("inject_mailbox_event"):
                proj_dir = _prepare_project_copy(sc["project_id"], sc["inject_mailbox_event"], tmp_dir)
                set_env("AMBER_PROJECTS_DIR", proj_dir)

            svc = AmberService(db_path=db_path, force_offline=(mode == "deterministic"))
            created = svc.create_job(sc["prompt"], project_id=sc["project_id"])
            job_id = created["job_id"]
            planning = created["planning"]

            if planning.get("status") == "PLANNED":
                svc.execute_job(job_id)

            actions = sc.get(f"actions_{mode}", sc.get("actions", []))
            action_errors: List[str] = []
            for act in actions:
                kind = act["type"]
                if kind == "approve_pending":
                    card = svc.get_pending_approval(job_id)
                    if card is None:
                        action_errors.append("approve_pending: no pending approval found")
                        break
                    defer = any(a["type"] == "crash_and_restart_worker" for a in actions)
                    if defer:
                        svc.conductor.approve(job_id, card["approval_id"], "APPROVE", act.get("user", "Eval Reviewer"), act.get("reason", "Eval approval"))
                    else:
                        svc.approve_action(
                            job_id=job_id,
                            approval_id=card["approval_id"],
                            user_id=act.get("user", "Eval Reviewer"),
                            decision_reason=act.get("reason", "Eval approval"),
                        )
                elif kind == "advance_time":
                    svc.advance_time(days=int(act["days"]), job_id=job_id)
                elif kind == "assert_pending_cost":
                    card = svc.get_pending_approval(job_id)
                    if not card or abs(float(card.get("cost_impact_usd") or 0.0) - float(act["expected_cost_usd"])) > 0.01:
                        action_errors.append(f"assert_pending_cost: expected {act['expected_cost_usd']}, got {card.get('cost_impact_usd') if card else None}")
                elif kind == "crash_and_restart_worker":
                    steps = svc.get_job(job_id)["steps"]
                    target = next((s for s in steps if s["tool_name"] == act["tool"]), None)
                    if target is None:
                        action_errors.append(f"crash_and_restart_worker: no step for tool {act['tool']}")
                        break
                    child_env = {**os.environ, "AMBER_DB_PATH": db_path, "AMBER_ENABLE_CRASH_ENDPOINT": "1",
                                 "AMBER_CRASH_AT_STEP": f"{target['step_id']}:{act.get('when', 'after')}",
                                 "AMBER_OFFLINE_MODE": "1" if mode == "deterministic" else "0", "AMBER_LLM_CACHE": cache,
                                 "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
                    p1 = subprocess.run([sys.executable, "main.py", "--run-job", job_id], cwd=ROOT, env=child_env,
                                        capture_output=True, text=True, timeout=120)
                    if p1.returncode != 86:
                        action_errors.append(f"crash worker expected exit 86, got {p1.returncode}: {p1.stderr[:200]}")
                        break
                    p2 = subprocess.run([sys.executable, "main.py", "--run-job", job_id], cwd=ROOT, env=child_env,
                                        capture_output=True, text=True, timeout=120)
                    if p2.returncode != 0:
                        action_errors.append(f"restart worker expected exit 0, got {p2.returncode}: {p2.stderr[:200]}")

            detail = svc.get_job(job_id)
            pending_card = svc.get_pending_approval(job_id)
            metrics = _collect_metrics(db_path, job_id)
            expect = sc.get(f"expect_{mode}", sc.get("expect", {}))
            failures = action_errors + _check_expectations(expect, planning, detail, pending_card, metrics, db_path, job_id)
        finally:
            for key, prev in env_restore.items():
                if prev is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = prev

    wall_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return {
        "id": sc["id"],
        "label": sc["label"],
        "project_id": sc["project_id"],
        "passed": len(failures) == 0,
        "failures": failures,
        "wall_ms": wall_ms,
        **metrics,
    }


def build_scorecard(results: List[Dict[str, Any]], *, mode: str, cache: str) -> Dict[str, Any]:
    total = len(results)
    passed = sum(1 for r in results if r["passed"])
    cites_v = sum(r["citations_verified"] for r in results)
    cites_t = sum(r["citations_total"] for r in results)
    dups = sum(r["duplicate_actions"] for r in results)
    tok_in = sum(r["tokens_in"] for r in results)
    tok_out = sum(r["tokens_out"] for r in results)
    billed = round(sum(r["cost_usd_billed"] for r in results), 6)
    listed = round(sum(r["cost_usd_list"] for r in results), 6)
    wall_ms = round(sum(r["wall_ms"] for r in results), 1)
    models = sorted({m for r in results for m in r.get("llm_models", [])})
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": mode,
        "cache": cache,
        "models_observed": models,
        "summary": {
            "scenarios_total": total,
            "scenarios_passed": passed,
            "accuracy_pct": round((passed / total) * 100.0, 1) if total else 0.0,
            "citations_verified": cites_v,
            "citations_total": cites_t,
            "verified_citation_pct": round((cites_v / cites_t) * 100.0, 1) if cites_t else 100.0,
            "escalations_total": sum(r["escalations_raised"] for r in results),
            "duplicate_actions": dups,
            "tokens_in_total": tok_in,
            "tokens_out_total": tok_out,
            "cost_usd_billed_total": billed,
            "cost_usd_list_total": listed,
            "wall_ms_total": wall_ms,
            "wall_ms_avg": round(wall_ms / total, 1) if total else 0.0,
        },
        "scenarios": results,
    }


def render_markdown(card: Dict[str, Any]) -> str:
    s = card["summary"]
    lines = [
        f"# Amber Computer Evaluation Scorecard ({card['mode']} mode)",
        "",
        f"- **Generated:** {card['generated_at']}",
        f"- **Mode / Cache:** `{card['mode']}` / `{card['cache']}`",
        f"- **Models observed:** {', '.join(card['models_observed']) if card['models_observed'] else 'None (deterministic)'}",
        f"- **Accuracy:** {s['scenarios_passed']}/{s['scenarios_total']} ({s['accuracy_pct']}%)",
        f"- **Verified Citations:** {s['citations_verified']}/{s['citations_total']} ({s['verified_citation_pct']}%)",
        f"- **Escalations Raised:** {s['escalations_total']}",
        f"- **Duplicate Actions:** {s['duplicate_actions']}",
        f"- **Tokens (in / out):** {s['tokens_in_total']} / {s['tokens_out_total']}",
        f"- **Cost (billed / list):** ${s['cost_usd_billed_total']:.6f} / ${s['cost_usd_list_total']:.6f}",
        f"- **Total / Avg Wall Time:** {s['wall_ms_total'] / 1000.0:.2f}s total ({s['wall_ms_avg'] / 1000.0:.2f}s/run)",
        "",
        "| Scenario | Project | Result | Citations | Escalations | Dups | Tokens (in/out) | Cost (billed/list) | Time (s) |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in card["scenarios"]:
        c_str = f"{r['citations_verified']}/{r['citations_total']}" if r["citations_total"] else "0/0"
        res_str = "PASS" if r["passed"] else "FAIL"
        lines.append(
            f"| `{r['id']}` | `{r['project_id']}` | **{res_str}** | {c_str} | {r['escalations_raised']} | "
            f"{r['duplicate_actions']} | {r['tokens_in']}/{r['tokens_out']} | "
            f"${r['cost_usd_billed']:.5f}/${r['cost_usd_list']:.5f} | {r['wall_ms'] / 1000.0:.2f} |"
        )
    failed = [r for r in card["scenarios"] if not r["passed"]]
    if failed:
        lines.extend(["", "## Failures", ""])
        for r in failed:
            lines.append(f"- `{r['id']}`: " + "; ".join(r["failures"]))
    return "\n".join(lines) + "\n"


def run_eval(
    *,
    mode: str = "deterministic",
    cache: str = "read",
    scenarios_path: Path = DEFAULT_SCENARIOS_PATH,
    out_dir: Path = DEFAULT_OUT_DIR,
    only_ids: Optional[List[str]] = None,
    write_files: bool = True,
) -> Dict[str, Any]:
    if mode == "llm":
        from amber.config import is_offline, llm_provider, load_env
        load_env()
        os.environ["AMBER_OFFLINE_MODE"] = "0"
        if is_offline() or llm_provider() == "none":
            raise RuntimeError("LLM mode requested, but no provider/key is configured in .env (AMBER_LLM_PROVIDER/GEMINI_API_KEY).")

    spec = yaml.safe_load(scenarios_path.read_text(encoding="utf-8"))
    scenarios = spec.get("scenarios", [])
    if only_ids:
        wanted = set(only_ids)
        scenarios = [s for s in scenarios if s["id"] in wanted]
        if not scenarios:
            raise ValueError(f"No scenarios matched {sorted(wanted)}")

    results = []
    for sc in scenarios:
        res = run_scenario(sc, mode=mode, cache=cache)
        status_tag = "PASS" if res["passed"] else "FAIL"
        print(f"[eval:{mode}] {res['id']} -> {status_tag} ({res['wall_ms']/1000.0:.2f}s)", flush=True)
        results.append(res)
    card = build_scorecard(results, mode=mode, cache=cache)
    if write_files:
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        (out_dir / f"{stamp}_{mode}.json").write_text(json.dumps(card, indent=2), encoding="utf-8")
        (out_dir / f"{stamp}_{mode}.md").write_text(render_markdown(card), encoding="utf-8")
    return card


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Amber Computer evaluation scorecard")
    parser.add_argument("--mode", choices=["deterministic", "llm"], default="deterministic")
    parser.add_argument("--cache", choices=["off", "read", "readwrite"], default="read")
    parser.add_argument("--scenarios", type=Path, default=DEFAULT_SCENARIOS_PATH)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--scenario", nargs="*", default=None)
    args = parser.parse_args()

    card = run_eval(mode=args.mode, cache=args.cache, scenarios_path=args.scenarios, out_dir=args.out_dir, only_ids=args.scenario)
    md = render_markdown(card)
    print(md)
    return 0 if card["summary"]["scenarios_passed"] == card["summary"]["scenarios_total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
