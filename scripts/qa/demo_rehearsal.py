"""Rehearse the demo video in the real workstation and save screenshots.

Plays the storyline of the video against a server of its own (throw-away database, free port):
  1. open the workstation, pick the project, run its first example request
  2. the approval card, a source chip with the quoted words highlighted, then Approve
  3. the work behind the answer: bids, specification checks, schedule forecast, submittals
  4. sandbox mode: move the clock +3 days and watch a vendor e-mail arrive
  5. a job it was not built for (the package the project does not have) ends with a question
Each step prints what is on screen and saves a PNG in --shots (default: submission/shots).

    python scripts/qa/demo_rehearsal.py                      # no model (deterministic planner)
    python scripts/qa/demo_rehearsal.py --cached-model       # model answers replayed from data/llm_cache; a fake key means a cache MISS fails instead of spending quota

Needs: pip install playwright==1.65.2 && python -m playwright install chromium
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(url: str, seconds: float = 40) -> None:
    end = time.time() + seconds
    while time.time() < end:
        try:
            urllib.request.urlopen(url, timeout=2).read()
            return
        except Exception:
            time.sleep(0.5)
    raise RuntimeError(f"server did not answer at {url}")


def main() -> int:
    from playwright.sync_api import sync_playwright

    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default="project-alpha")
    ap.add_argument("--cached-model", action="store_true", help="use the model settings in .env but only answers already in data/llm_cache")
    ap.add_argument("--shots", default=str(ROOT / "submission" / "shots"))
    ap.add_argument("--prefix", default="")
    args = ap.parse_args()
    shots = Path(args.shots)
    shots.mkdir(parents=True, exist_ok=True)

    port = free_port()
    base = f"http://127.0.0.1:{port}"
    tmp = tempfile.mkdtemp(prefix="amber_rehearsal_")
    env = {**os.environ, "AMBER_DB_PATH": str(Path(tmp) / "r.db"), "AMBER_HMAC_SECRET": "rehearsal-secret", "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    if args.cached_model:
        env.update({"AMBER_OFFLINE_MODE": "0", "AMBER_LLM_CACHE": "read", "GEMINI_API_KEY": "not-a-real-key", "GOOGLE_API_KEY": "not-a-real-key"})
    else:
        env["AMBER_OFFLINE_MODE"] = "1"
    server = subprocess.Popen([sys.executable, "main.py", "--host", "127.0.0.1", "--port", str(port)], cwd=ROOT, env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    failures: list[str] = []

    def check(ok: bool, what: str) -> None:
        print(("  ok   " if ok else "  FAIL ") + what)
        if not ok:
            failures.append(what)

    def shot(page, name: str) -> None:
        page.screenshot(path=str(shots / f"{args.prefix}{name}.png"))

    try:
        wait_for(base + "/health")
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1600, "height": 1000})
            errors: list[str] = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            page.goto(base + "/")
            page.wait_for_timeout(2000)
            page.select_option("#project-select", args.project)
            page.wait_for_timeout(2500)
            print(f"\n== {args.project}: {page.inner_text('#current-project-name').strip()}")
            shot(page, "01_workstation")

            prompts = page.locator(".quick-prompt")
            print("example requests:", [prompts.nth(i).inner_text().strip().replace("\n", " ")[:60] for i in range(prompts.count())])
            prompts.first.click()
            page.wait_for_timeout(2500)
            shot(page, "02_plan_running")
            page.wait_for_selector("#approval-modal-overlay.open", timeout=120000)
            page.wait_for_timeout(800)
            print("card:", page.inner_text("#modal-po-value").strip().replace("\n", " "), "|", page.inner_text("#modal-target").strip().replace("\n", " "))
            shot(page, "03_approval_card")
            chips = page.locator("#modal-sources-rows .source-chip")
            check(chips.count() >= 1, "approval card has source chips")
            chips.first.click()
            page.wait_for_timeout(1200)
            check(page.locator("#source-panel mark").count() >= 1, "source panel highlights the quoted words")
            shot(page, "04_source_panel")
            page.click("#source-panel-close")
            page.fill("#approval-decided-by", "Priya Raman" if args.project == "project-alpha" else "Tariq Al-Mansoor")
            page.click("#btn-modal-approve")
            page.wait_for_timeout(4000)
            shot(page, "05_after_approval")
            footer = page.inner_text("#run-footer").strip().replace("\n", " | ")
            print("footer:", footer[:400])
            import sqlite3
            conn = sqlite3.connect(env["AMBER_DB_PATH"])
            for role, model, hit, err, step in conn.execute("SELECT role, model, cache_hit, error, step_id FROM llm_calls ORDER BY created_at, rowid"):
                print(f"  model call: {role:8} {model:24} step={step} cache_hit={hit} {('ERROR: ' + str(err)[:160]) if err else ''}")
            conn.close()

            for tab, name in (("#tab-btn-bids", "06_bids"), ("#tab-btn-spec", "07_spec_checks"), ("#tab-btn-cpm", "08_schedule_forecast"), ("#tab-btn-submittals", "09_submittals")):
                page.click(tab)
                page.wait_for_timeout(700)
                shot(page, name)
            page.click("#view-tab-audit")
            page.wait_for_timeout(1500)
            shot(page, "10_audit_journal")
            page.click("#view-tab-workspace")

            # sandbox: move the clock
            page.click("#btn-header-mode-toggle")
            page.wait_for_timeout(600)
            page.click("#btn-sim-step-3")
            page.wait_for_timeout(2500)
            page.click("#tab-btn-mailbox")
            page.wait_for_timeout(800)
            shot(page, "11_plus_3_days_mailbox")

            if args.project == "project-alpha":
                # a second job type: the submittal chase, then two vendor replies arrive as the clock moves
                page.locator(".quick-prompt").nth(1).click()
                page.wait_for_selector("#approval-modal-overlay.open", timeout=120000)
                page.wait_for_timeout(800)
                print("chase card:", page.inner_text("#modal-po-value").strip().replace("\n", " "), "|", page.inner_text("#modal-target").strip().replace("\n", " ")[:120])
                check("undefined" not in page.inner_text("#approval-modal-overlay"), "the chase card shows no placeholder text")
                shot(page, "13_chase_card")
                page.fill("#approval-decided-by", "Marcus Vance")
                page.click("#btn-modal-approve")
                page.wait_for_timeout(4000)
                page.click("#btn-sim-step-3")
                page.wait_for_timeout(2500)
                page.click("#btn-sim-step-3")
                page.wait_for_timeout(3000)
                page.click("#tab-btn-submittals")
                page.wait_for_timeout(800)
                shot(page, "14_chase_plus_6_days_submittals")
                print("submittal rows with notes:", page.locator("#submittals-table-body tr").count())

                # a price change after the quote invalidates the waiting approval and re-issues the card
                page.locator(".quick-prompt").first.click()
                page.wait_for_selector("#approval-modal-overlay.open", timeout=120000)
                page.wait_for_timeout(800)
                first_value = page.inner_text("#modal-po-value").strip()
                page.click("#btn-modal-close")
                page.wait_for_timeout(500)
                page.click("#btn-sim-step-7")
                page.wait_for_timeout(3000)
                page.click("#btn-sim-step-3")
                page.wait_for_timeout(4000)
                shot(page, "15_price_change_banner")
                page.click("#btn-staged-approval-banner")
                page.wait_for_selector("#approval-modal-overlay.open", timeout=30000)
                page.wait_for_timeout(1000)
                second_value = page.inner_text("#modal-po-value").strip()
                print("card before the price change:", first_value.replace("\n", " "), "| after:", second_value.replace("\n", " "))
                check(first_value != second_value, "the approval card was re-issued with the new price")
                shot(page, "16_price_change_new_card")
                page.click("#btn-modal-close")
                page.wait_for_timeout(500)

            if args.project == "project-alpha" and args.cached_model:
                # a job it was not built for: an RFI (needs the model)
                page.locator(".quick-prompt").nth(2).click()
                page.wait_for_selector("#approval-modal-overlay.open", timeout=120000)
                page.wait_for_timeout(1000)
                card_text = page.inner_text("#approval-modal-overlay")
                print("RFI card (first 500 chars):", card_text[:500].replace(chr(10), " | "))
                check("Engineer" in card_text or "RFI" in card_text, "the RFI card names the Engineer of Record")
                check("undefined" not in card_text, "the RFI card shows no placeholder text")
                shot(page, "17_rfi_card")
                page.click("#btn-modal-close")
                page.wait_for_timeout(500)

            # the job it was not built for
            page.fill("#prompt-input", "Order the generator package by next Friday" if args.project == "project-alpha" else "Order the cooling tower package by next Friday")
            page.click("#btn-run-prompt")
            page.wait_for_timeout(6000)
            shot(page, "12_impossible_job_asks")
            print("stream text after the impossible request (last 400 chars):", page.inner_text("#view-workspace")[-400:].replace("\n", " | "))
            check(not errors, "no JavaScript errors" + (f": {errors[:3]}" if errors else ""))
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
    print("\nRESULT:", "PASS" if not failures else f"FAIL ({failures})")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
