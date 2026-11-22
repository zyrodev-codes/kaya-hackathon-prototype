"""Comprehensive QA Script: Audit User-Facing Copy, Routes, and Jargon.

Audits frontend and backend files for:
1. Leaks of internal routes or raw API endpoints (e.g., /api/v1/jobs/..., /api/v1/ws/..., {job_id}, etc.)
   exposed in user-facing toasts, notifications, alerts, modals, empty states, tooltips, buttons, cards.
2. Low-level developer or database engine jargon (e.g., "Idempotency Hash", "SQLite WAL", "PRAGMA",
   "SHA-256", "dirty pages", raw exception strings, "rehydrated from WAL", "[Live API]", "[Live Stream]").
3. Template variables or placeholders (e.g., {job_id}, ${...}) appearing literally in user-facing text.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Files to inspect
TARGET_FILES = {
    "index_html": PROJECT_ROOT / "amber" / "ui" / "index.html",
    "app_js": PROJECT_ROOT / "amber" / "ui" / "app.js",
    "style_css": PROJECT_ROOT / "amber" / "ui" / "style.css",
    "api_server": PROJECT_ROOT / "amber" / "api" / "server.py",
    "core_service": PROJECT_ROOT / "amber" / "core" / "service.py",
    "orchestrator": PROJECT_ROOT / "amber" / "conductor" / "orchestrator.py",
    "planner": PROJECT_ROOT / "amber" / "conductor" / "planner.py",
}

# Jargon and technical leak definitions
JARGON_PATTERNS = [
    (r"\bIdempotency Hash\b", "Low-level database/crypto jargon: 'Idempotency Hash' should be 'Cryptographic Audit Token'"),
    (r"\bSQLite\b", "Database engine name leaked in user copy"),
    (r"\bWAL\b(?!\w)", "Database Write-Ahead Logging acronym leaked in user copy"),
    (r"\bPRAGMA\b", "Database PRAGMA instruction leaked in user copy"),
    (r"\bSHA-?256\b", "Cryptographic hashing algorithm leaked in user copy (use 'Cryptographic Audit Token' or 'Ledger Key')"),
    (r"\bhmac_sha256[_\w]*\b", "Cryptographic HMAC SHA256 string literal exposed in user copy"),
    (r"\bdirty pages\b", "Internal SQLite buffer/paging engine jargon leaked"),
    (r"\bSynchronous NORMAL\b", "Internal SQLite synchronous pragma setting leaked"),
    (r"rehydrated from WAL", "Internal recovery mechanism leaked in user copy"),
    (r"rehydration", "Internal state rehydration jargon leaked"),
    (r"\[Live API\]", "Developer debugging tag leaked in user-facing thought stream"),
    (r"\[Live Stream\]", "Developer stream tag leaked in status badge"),
    (r"\[Live\]", "Developer debugging tag leaked in user copy"),
]

ROUTE_PATTERNS = [
    (r"/api/v\d+/[^\s\"'<>,`\)]+", "Raw internal API route leaked in user copy or DOM element"),
    (r"/api/v\d+", "Raw internal API path leaked"),
    (r"/ws/[^\s\"'<>,`\)]+", "Raw WebSocket route leaked"),
    (r"/health\b", "Healthcheck endpoint leaked in user copy"),
]

PLACEHOLDER_PATTERNS = [
    (r"\{job_id\}", "Unresolved template variable {job_id} exposed literally"),
    (r"\{[a-z_]+_id\}", "Unresolved template identifier exposed literally"),
    (r"\$\{[^}]+\}", "Unresolved JavaScript interpolation string exposed literally in static markup"),
]


def audit_html_file(file_path: Path) -> List[Dict[str, Any]]:
    """Scan HTML file for user-facing text containing jargon, routes, or literal placeholders."""
    violations: List[Dict[str, Any]] = []
    if not file_path.exists():
        return violations

    content = file_path.read_text(encoding="utf-8")
    lines = content.splitlines()

    for idx, line in enumerate(lines, 1):
        stripped = line.strip()
        # Skip script imports or pure comments if not user visible
        if stripped.startswith("<!--") and stripped.endswith("-->"):
            continue
        if stripped.startswith("<link ") or stripped.startswith("<script "):
            continue

        # Check jargon
        for pat, desc in JARGON_PATTERNS:
            matches = re.findall(pat, line, re.IGNORECASE)
            if matches:
                violations.append({
                    "file": str(file_path.relative_to(PROJECT_ROOT)),
                    "line": idx,
                    "type": "JARGON_LEAK",
                    "description": desc,
                    "matches": matches,
                    "snippet": stripped[:140],
                })

        # Check route leaks in user text or titles or attributes
        for pat, desc in ROUTE_PATTERNS:
            # We look for route patterns in user visible text or titles
            matches = re.findall(pat, line)
            if matches:
                violations.append({
                    "file": str(file_path.relative_to(PROJECT_ROOT)),
                    "line": idx,
                    "type": "ROUTE_LEAK",
                    "description": desc,
                    "matches": matches,
                    "snippet": stripped[:140],
                })

        # Check literal placeholders
        for pat, desc in PLACEHOLDER_PATTERNS:
            matches = re.findall(pat, line)
            if matches:
                violations.append({
                    "file": str(file_path.relative_to(PROJECT_ROOT)),
                    "line": idx,
                    "type": "PLACEHOLDER_LEAK",
                    "description": desc,
                    "matches": matches,
                    "snippet": stripped[:140],
                })

    return violations


def audit_js_file(file_path: Path) -> List[Dict[str, Any]]:
    """Scan JavaScript file specifically in user-facing strings (toasts, DOM innerHTML/textContent, thought cards)."""
    violations: List[Dict[str, Any]] = []
    if not file_path.exists():
        return violations

    content = file_path.read_text(encoding="utf-8")
    lines = content.splitlines()

    # We want to identify user-facing assignments and function calls:
    # - this.showToast(...)
    # - .textContent = ...
    # - .innerHTML = ...
    # - thought: "..." / thought: `...`
    # - title="...", placeholder="..."
    user_facing_contexts = [
        re.compile(r"this\.showToast\s*\((.*?)\)", re.DOTALL),
        re.compile(r"\.(textContent|innerHTML)\s*=\s*(.*?);"),
        re.compile(r"thought:\s*(`.*?`|\".*?\")", re.DOTALL),
    ]

    for idx, line in enumerate(lines, 1):
        stripped = line.strip()

        # Check toast calls
        if "showToast(" in line:
            for pat, desc in JARGON_PATTERNS + ROUTE_PATTERNS:
                m = re.findall(pat, line, re.IGNORECASE if pat != r"/api/v\d+" else 0)
                if m:
                    violations.append({
                        "file": str(file_path.relative_to(PROJECT_ROOT)),
                        "line": idx,
                        "type": "TOAST_LEAK",
                        "description": desc,
                        "matches": m,
                        "snippet": stripped[:140],
                    })

        # Check DOM text / innerHTML assignments
        if any(dom_kw in line for dom_kw in ("textContent", "innerHTML", "innerText")):
            # Exclude code lines that are purely internal like res.data
            for pat, desc in JARGON_PATTERNS + ROUTE_PATTERNS:
                m = re.findall(pat, line, re.IGNORECASE if "api" not in pat else 0)
                if m:
                    # Filter out purely variable names or API fetch paths
                    if "apiFetch" in line and pat.startswith(r"/api"):
                        continue
                    violations.append({
                        "file": str(file_path.relative_to(PROJECT_ROOT)),
                        "line": idx,
                        "type": "DOM_TEXT_LEAK",
                        "description": desc,
                        "matches": m,
                        "snippet": stripped[:140],
                    })

        # Check thought cards or user-facing messaging
        if "thought:" in line or "thoughtStream" in line or "addThoughtCard" in line:
            for pat, desc in JARGON_PATTERNS:
                m = re.findall(pat, line, re.IGNORECASE)
                if m:
                    violations.append({
                        "file": str(file_path.relative_to(PROJECT_ROOT)),
                        "line": idx,
                        "type": "THOUGHT_STREAM_LEAK",
                        "description": desc,
                        "matches": m,
                        "snippet": stripped[:140],
                    })

        # Check general string literals in app.js that might leak to user
        for pat, desc in [(r"rehydrated.*wal", "WAL rehydration leak in UI status"),
                          (r"Idempotency Hash", "Idempotency Hash in UI"),
                          (r"\[.*Live API.*\]", "Developer debugging tag in UI text or thought stream"),
                          (r"\[LIVE_API\]", "Developer debug tag in UI payload"),
                          (r"\[STANDALONE\]", "Developer debug tag in UI payload"),
                          (r"wal_recovery", "Internal WAL recovery key in user-facing table")]:
            m = re.findall(pat, line, re.IGNORECASE)
            if m:
                if not any(v["line"] == idx for v in violations):
                    violations.append({
                        "file": str(file_path.relative_to(PROJECT_ROOT)),
                        "line": idx,
                        "type": "USER_STRING_LEAK",
                        "description": desc,
                        "matches": m,
                        "snippet": stripped[:140],
                    })

    return violations


def audit_backend_file(file_path: Path) -> List[Dict[str, Any]]:
    """Scan backend python files for user-facing thought messages, error messages, or broadcasts."""
    violations: List[Dict[str, Any]] = []
    if not file_path.exists():
        return violations

    content = file_path.read_text(encoding="utf-8")
    lines = content.splitlines()

    for idx, line in enumerate(lines, 1):
        stripped = line.strip()

        # In backend, focus on messages emitted via _emit_thought, broadcast_event, description=, or user-facing exceptions
        if any(marker in line for marker in ("_emit_thought", "thought_stream", "message=", "detail=", "description=")):
            for pat, desc in [(r"\bIdempotency Ledger\b", "Low-level database terminology in emitted thought message"),
                              (r"\bIdempotency Hash\b", "Idempotency hash terminology in emitted thought message"),
                              (r"\[Live API\]", "Developer debugging tag in emitted thought message"),
                              (r"SQLite WAL", "SQLite WAL jargon in emitted plan step description or thought message")]:
                m = re.findall(pat, line, re.IGNORECASE)
                if m:
                    violations.append({
                        "file": str(file_path.relative_to(PROJECT_ROOT)),
                        "line": idx,
                        "type": "BACKEND_EMITTED_LEAK",
                        "description": desc,
                        "matches": m,
                        "snippet": stripped[:140],
                    })

    return violations


def run_full_copy_audit() -> Dict[str, Any]:
    all_violations: List[Dict[str, Any]] = []

    # 1. HTML
    html_v = audit_html_file(TARGET_FILES["index_html"])
    all_violations.extend(html_v)

    # 2. JS
    js_v = audit_js_file(TARGET_FILES["app_js"])
    all_violations.extend(js_v)

    # 3. Backend Python
    for key in ("api_server", "core_service", "orchestrator", "planner"):
        py_v = audit_backend_file(TARGET_FILES[key])
        all_violations.extend(py_v)

    return {
        "total_violations": len(all_violations),
        "violations": all_violations,
    }


def main():
    print("=" * 75)
    print("  AMBER COMPUTER: SYSTEMATIC USER-FACING COPY & ROUTE LEAK AUDIT")
    print("=" * 75)

    results = run_full_copy_audit()
    violations = results["violations"]

    print(f"\n[+] Total user-facing copy / route violations identified: {len(violations)}\n")

    if not violations:
        print("[✓] PASS: Zero leaks of internal routes, raw placeholders, or database engine jargon detected.")
        sys.exit(0)

    # Group by file
    by_file: Dict[str, List[Dict[str, Any]]] = {}
    for v in violations:
        by_file.setdefault(v["file"], []).append(v)

    for file_name, file_viol in by_file.items():
        print(f"\n---------------------------------------------------------------------------")
        print(f"FILE: {file_name} ({len(file_viol)} violations)")
        print(f"---------------------------------------------------------------------------")
        for idx, item in enumerate(file_viol, 1):
            print(f"  [{idx}] Line {item['line']} | {item['type']}")
            print(f"      Issue:   {item['description']}")
            print(f"      Matches: {item['matches']}")
            print(f"      Code:    {item['snippet']}")

    print("\n" + "=" * 75)
    print("AUDIT VERDICT: FAILED - User-facing jargon, raw routes, or token leaks present.")
    print("=" * 75)
    sys.exit(1)


if __name__ == "__main__":
    main()
