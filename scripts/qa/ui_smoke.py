"""Browser smoke test of the workstation, for every project on the server.

Starts its own server (no model, a throw-away database, a free port), then for each project: selects it, runs its first example request,
checks the approval card and the source panel, approves as a named person, and checks the tabs and the run footer. Exits 1 on any failure,
including any JavaScript error in the page.

Needs: pip install playwright==1.65.2 && python -m playwright install chromium
Run from the repo root:  python scripts/qa/ui_smoke.py
"""

from __future__ import annotations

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

    port = free_port()
    base = f"http://127.0.0.1:{port}"
    tmp = tempfile.mkdtemp(prefix="amber_ui_smoke_")
    env = {**os.environ, "AMBER_OFFLINE_MODE": "1", "AMBER_DB_PATH": str(Path(tmp) / "ui.db"), "AMBER_HMAC_SECRET": "ui-smoke-secret",
           "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "amber.api.server:app", "--port", str(port)], cwd=ROOT, env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    failures: list[str] = []

    def check(ok: bool, what: str) -> None:
        print(("  ok   " if ok else "  FAIL ") + what)
        if not ok:
            failures.append(what)

    try:
        wait_for(base + "/health")
        projects = json.load(urllib.request.urlopen(base + "/api/v1/projects"))["data"]
        with sync_playwright() as p:
            browser = p.chromium.launch()
            for project in projects:
                pid = project["project_id"]
                print(f"\n== {pid} ({project['project_name']})")
                page = browser.new_page(viewport={"width": 1600, "height": 1000})
                errors: list[str] = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
                page.goto(base + "/")
                page.wait_for_timeout(2000)
                page.select_option("#project-select", pid)
                page.wait_for_timeout(2500)
                check(project["project_name"] in page.inner_text("#current-project-name"), "project name shown")
                check(page.locator("#tab-submittals .source-chip").count() > 0, "submittal rows carry source chips")
                check(page.locator(".quick-prompt").count() >= 1, "example requests are listed")
                page.locator(".quick-prompt").first.click()
                page.wait_for_selector("#approval-modal-overlay.open", timeout=90000)
                check("$" in page.inner_text("#modal-po-value"), "approval card shows the order value")
                check(page.inner_text("#modal-target").strip() != "", "approval card names the vendor")
                card_text = page.inner_text("#approval-modal-overlay")
                check(not any(bad in card_text for bad in ("undefined", "NaN", "[object")), "approval card shows no placeholder text (undefined, NaN)")
                chips = page.locator("#modal-sources-rows .source-chip")
                check(chips.count() >= 1, "approval card has source chips")
                chips.first.click()
                page.wait_for_timeout(1000)
                check(page.locator("#source-panel mark").count() >= 1, "source panel highlights the quoted words")
                page.click("#source-panel-close")
                page.fill("#approval-decided-by", "Smoke Tester")
                page.click("#btn-modal-approve")
                page.wait_for_timeout(4000)
                page.click("#tab-btn-bids")
                page.wait_for_timeout(400)
                check(page.locator("#bid-matrix-container .source-chip").count() >= 3, "bid matrix cells carry source chips")
                page.click("#tab-btn-spec")
                page.wait_for_timeout(400)
                check(page.locator("#spec-compliance-matrix .source-chip").count() >= 3, "compliance matrix cells carry source chips")
                page.click("#tab-btn-cpm")
                page.wait_for_timeout(400)
                check("float" in page.inner_text("#cpm-forecast-block").lower(), "schedule forecast shows float")
                check("deterministic" in page.inner_text("#run-footer").lower() or "tokens" in page.inner_text("#run-footer").lower(), "run footer states the model usage")
                check(not errors, "no JavaScript errors" + (f": {errors[:3]}" if errors else ""))
                page.close()
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()

    print("\nRESULT:", "PASS" if not failures else f"FAIL ({len(failures)} checks failed)")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
