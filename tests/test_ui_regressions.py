"""Regression tests for three defects found while rehearsing the demo, so they cannot come back.

1. The "Needs your input" card printed raw JSON for a request about a package the project does not have.
2. The "DAY 00" badge never changed when the project clock moved.
3. The approval card for e-mails and RFIs said "E-mail to undefined <undefined>".

The first group reads the script (always runs). The second group drives a real browser against a server of its own (no model, throw-away
database); it is skipped when Playwright or its Chromium is not installed (`pip install -r requirements-dev.txt`, then
`python -m playwright install chromium`).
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

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_JS = (ROOT / "amber" / "ui" / "app.js").read_text(encoding="utf-8")


# ---- static: the script itself --------------------------------------------------------------------------------------

def test_needs_input_card_never_dumps_raw_json():
    assert "JSON.stringify(ev)" not in APP_JS, "evidence must be shown as a sentence, not as a JSON dump"
    assert "ev.what" in APP_JS


def test_day_badge_is_computed_from_the_project_clock_not_a_counter_nothing_updates():
    assert "store.virtualDay = Math.max(0, Math.floor((store.virtualDate - base) / 86400000))" in APP_JS
    assert "baseline_date" in APP_JS


def test_recipient_line_does_not_assume_fields_the_server_does_not_send():
    assert "`E-mail to ${r.name}" not in APP_JS, "the payload recipients carry vendor / to, not name / email"
    assert "r.vendor" in APP_JS and "r.to" in APP_JS


# ---- browser ----------------------------------------------------------------------------------------------------------

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def browser_page_factory():
    sync_api = pytest.importorskip("playwright.sync_api")
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    tmp = tempfile.mkdtemp(prefix="amber_ui_reg_")
    env = {**os.environ, "AMBER_OFFLINE_MODE": "1", "AMBER_DB_PATH": str(Path(tmp) / "ui.db"), "AMBER_HMAC_SECRET": "ui-regression-secret",
           "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "GEMINI_API_KEY": "", "GOOGLE_API_KEY": ""}
    server = subprocess.Popen([sys.executable, "main.py", "--host", "127.0.0.1", "--port", str(port)], cwd=ROOT, env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        end = time.time() + 40
        while True:
            try:
                urllib.request.urlopen(base + "/health", timeout=2).read()
                break
            except Exception:
                if time.time() > end:
                    raise RuntimeError("server did not start")
                time.sleep(0.5)
        pw = sync_api.sync_playwright().start()
        try:
            browser = pw.chromium.launch()
        except Exception as exc:  # Chromium not installed
            pw.stop()
            pytest.skip(f"Chromium is not installed for Playwright: {str(exc)[:80]}")

        def open_page(project_id: str = "project-alpha"):
            page = browser.new_page(viewport={"width": 1600, "height": 1000})
            page.goto(base + "/")
            page.wait_for_timeout(1500)
            page.select_option("#project-select", project_id)
            page.wait_for_timeout(2000)
            return page

        yield open_page
        browser.close()
        pw.stop()
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()


@pytest.mark.timeout(120)
def test_impossible_request_card_shows_a_sentence_not_json(browser_page_factory):
    page = browser_page_factory()
    page.fill("#prompt-input", "Order the generator package by next Friday")
    page.click("#btn-run-prompt")
    page.wait_for_selector("#needs-input-card .staged-gate-alert-card", timeout=30000)
    text = page.inner_text("#needs-input-card")
    assert "generator" in text.lower()
    assert '{"key"' not in text and '"suggested_actions"' not in text and "undefined" not in text
    page.close()


@pytest.mark.timeout(120)
def test_day_badge_follows_the_project_clock(browser_page_factory):
    page = browser_page_factory()
    page.locator(".quick-prompt").first.click()
    page.wait_for_selector("#approval-modal-overlay.open", timeout=90000)
    page.click("#btn-modal-close")
    page.wait_for_timeout(500)
    page.click("#btn-header-mode-toggle")
    page.wait_for_timeout(500)
    assert page.inner_text("#sim-day-badge").strip() == "DAY 00"
    page.click("#btn-sim-step-3")
    page.wait_for_timeout(2500)
    assert page.inner_text("#sim-day-badge").strip() == "DAY 03"
    page.click("#btn-sim-step-3")
    page.wait_for_timeout(2500)
    assert page.inner_text("#sim-day-badge").strip() == "DAY 06"
    assert page.inner_text("#sim-virtual-date").strip() == "2027-02-07"
    page.close()


@pytest.mark.timeout(120)
def test_email_approval_card_names_a_real_recipient(browser_page_factory):
    page = browser_page_factory()
    page.locator(".quick-prompt").nth(1).click()  # the submittal chase: its approval is an e-mail
    page.wait_for_selector("#approval-modal-overlay.open", timeout=90000)
    page.wait_for_timeout(800)
    text = page.inner_text("#approval-modal-overlay")
    assert "E-mail to" in text
    assert "undefined" not in text and "NaN" not in text and "[object" not in text
    assert "@" in text and ".example.com" in text
    page.close()


# ---- a job that did not do what was asked must not look done; a question shows its quotes -----------------------------------

def test_the_status_pill_never_says_completed_for_a_job_marked_failed():
    assert 'store.job.status === "FAILED" && !failed' in APP_JS and '"NOT DONE"' in APP_JS
    assert "renderResult()" in APP_JS and 'id="result-card"' in (ROOT / "amber" / "ui" / "index.html").read_text(encoding="utf-8")


@pytest.mark.timeout(120)
def test_a_question_shows_the_quoted_passages_with_source_chips(browser_page_factory):
    page = browser_page_factory()
    page.fill("#prompt-input", "Which bids mention prepaid freight?")
    page.click("#btn-run-prompt")
    page.wait_for_selector("#result-card .staged-gate-alert-card", timeout=60000)
    text = page.inner_text("#result-card")
    assert "result" in text.lower() and "prepaid freight" in text.lower() and "Brightline" in text
    assert "undefined" not in text and "NaN" not in text and "[object" not in text
    assert page.inner_text("#dag-overall-status").strip() == "COMPLETED"
    page.locator("#result-card .source-chip").first.click()
    page.wait_for_timeout(1200)
    assert page.locator("#source-panel mark").count() >= 1, "the chip opens the document with the quoted words highlighted"
    page.close()


@pytest.mark.timeout(60)
def test_connect_mcp_drawer_verifies_live_tools(browser_page_factory):
    page = browser_page_factory()
    assert page.input_value("#prompt-input") == ""
    page.click("#btn-mcp-connect")
    page.wait_for_selector("#mcp-modal-overlay.open", timeout=5000)
    assert page.inner_text("#mcp-http-url").endswith("/mcp/http")
    assert page.inner_text("#mcp-sse-url").endswith("/mcp/sse")
    assert '"amber-computer"' in page.inner_text("#mcp-snippet-http")
    page.click("#mcp-tab-sse")
    assert '"mcp-remote"' in page.inner_text("#mcp-snippet-sse")
    page.click("#btn-test-mcp-live")
    page.wait_for_function(
        "() => document.getElementById('mcp-live-status').textContent.includes('Verified live:')",
        timeout=15000,
    )
    status_text = page.inner_text("#mcp-live-status")
    assert "19 tools ready" in status_text and "amber_plan_job" in status_text
    # Clicking outside the modal card closes the modal
    page.mouse.click(10, 10)
    page.wait_for_function("() => !document.getElementById('mcp-modal-overlay').classList.contains('open')", timeout=5000)
    # Re-open and verify X button closes it too
    page.click("#btn-mcp-connect")
    page.wait_for_selector("#mcp-modal-overlay.open", timeout=5000)
    page.click("#btn-mcp-close")
    page.wait_for_function("() => !document.getElementById('mcp-modal-overlay').classList.contains('open')", timeout=5000)
    # Toggle to light mode and verify project dropdown stays light-themed (no dark fallback)
    page.click("#btn-theme-toggle")
    bg_rgb = page.evaluate("() => getComputedStyle(document.getElementById('project-select')).backgroundColor")
    fg_rgb = page.evaluate("() => getComputedStyle(document.getElementById('project-select')).color")
    assert bg_rgb != "rgb(27, 34, 48)" and bg_rgb != fg_rgb, f"bad light-mode contrast: bg={bg_rgb}, fg={fg_rgb}"
    page.close()
