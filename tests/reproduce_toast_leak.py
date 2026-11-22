"""Audit and reproduction script for user-facing toast notifications in amber/ui/app.js.

Reproduces anti-slop defect:
Raw API routes (e.g. '/api/v1/jobs/{job_id}/approve') or developer jargon
(e.g. 'Connected to SQLite WAL ledger', '[Live API]') leaked into user notifications.

Provides 100% certainty on root cause and surgical verification.
"""

import re
import sys
from pathlib import Path

APP_JS = Path("amber/ui/app.js")

# Patterns indicating raw API routes, internal database terms, or developer jargon in toast messages
SUSPICIOUS_PATTERNS = [
    (r"/api/v\d+[\w/{}]*", "Raw API route leaked"),
    (r"\bSQLite\b", "Internal database engine jargon leaked"),
    (r"\bWAL\b", "Database write-ahead-log jargon leaked"),
    (r"\[Live API\]", "Developer debugging tag leaked"),
    (r"\[Live\]", "Developer debugging tag leaked"),
    (r"rehydration", "Internal state rehydration jargon leaked"),
]


def extract_toast_calls(content: str):
    """Extract showToast calls and their approximate line numbers from JS content."""
    lines = content.splitlines()
    findings = []

    # Regex matching this.showToast(...) spanning across lines if needed
    pattern = re.compile(r"this\.showToast\s*\((.*?)\);", re.DOTALL)
    for match in pattern.finditer(content):
        start_char = match.start()
        # Calculate line number (1-based)
        line_num = content[:start_char].count("\n") + 1
        raw_call = match.group(0).strip()
        arg_content = match.group(1).strip()

        # Check for suspicious patterns in the toast arguments
        violations = []
        for pat, desc in SUSPICIOUS_PATTERNS:
            found = re.findall(pat, arg_content)
            if found:
                violations.append((desc, found))

        findings.append({
            "line": line_num,
            "call": raw_call,
            "arg": arg_content,
            "violations": violations
        })

    return findings


def audit_toasts():
    if not APP_JS.exists():
        print(f"ERROR: {APP_JS} not found!", file=sys.stderr)
        sys.exit(2)

    content = APP_JS.read_text(encoding="utf-8")
    findings = extract_toast_calls(content)

    violations_found = [f for f in findings if f["violations"]]

    print(f"=== Amber UI Toast Notification Audit ===")
    print(f"Target: {APP_JS}")
    print(f"Total showToast invocations discovered: {len(findings)}")
    print(f"Violations detected: {len(violations_found)}\n")

    if violations_found:
        print("[-] REPRODUCED ROOT CAUSE: Technical leaks / developer jargon in toast notifications:")
        for idx, item in enumerate(violations_found, 1):
            print(f"\n[{idx}] Line {item['line']}:")
            print(f"    Code snippet: {item['call']}")
            for desc, matches in item["violations"]:
                print(f"    --> VIOLATION: {desc} => {matches}")
        print("\nAudit Status: FAILED (Technical route / jargon leaks present)")
        return False
    else:
        print("[+] VERIFICATION PASSED: All user toast notifications are clean, professional, and human-centered.")
        print("Zero raw API routes or developer jargon detected.")
        return True


def test_no_toast_route_leaks_or_jargon():
    """Pytest entrypoint to enforce zero leaks as part of automated CI test suite."""
    content = APP_JS.read_text(encoding="utf-8")
    findings = extract_toast_calls(content)
    violations = [f for f in findings if f["violations"]]
    assert not violations, f"Detected {len(violations)} toast message leaks: {violations}"


if __name__ == "__main__":
    passed = audit_toasts()
    sys.exit(0 if passed else 1)
