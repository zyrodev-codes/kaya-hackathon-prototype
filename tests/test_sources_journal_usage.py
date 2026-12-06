"""Sources with locators, the journal export, model usage and the project/mailbox endpoints. Offline."""

from __future__ import annotations

import json
import sys

import pytest
from httpx import ASGITransport, AsyncClient

if sys.platform == "win32":      # the same sandbox patch as the other API tests
    try:
        import socket
        from asyncio.proactor_events import BaseProactorEventLoop

        def _make_self_pipe_sandboxed(self):
            self._ssock, self._csock = socket.socketpair()
            self._ssock.setblocking(False)
            self._csock.setblocking(False)
            self._internal_fds += 1

        BaseProactorEventLoop._make_self_pipe = _make_self_pipe_sandboxed
        BaseProactorEventLoop._close_self_pipe = lambda self: None
        BaseProactorEventLoop._loop_self_reading = lambda self, f=None: None
        BaseProactorEventLoop._write_to_self = lambda self: None
    except Exception:
        pass

from amber.api.server import app
from amber.core.job_reports import journal_markdown

BUYOUT = "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget $425k"
P = "/api/v1/projects/project-alpha"


@pytest.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as ac:
        yield ac


async def run_job(client) -> str:
    res = await client.post("/api/v1/jobs", json={"prompt": BUYOUT, "project_id": "project-alpha"})
    job_id = res.json()["data"]["job_id"]
    await client.post(f"/api/v1/jobs/{job_id}/execute")
    return job_id


@pytest.mark.asyncio
async def test_projects_and_documents_are_listed(client):
    projects = (await client.get("/api/v1/projects")).json()["data"]
    assert "project-alpha" in {p["project_id"] for p in projects} and projects[0]["packages"]
    docs = (await client.get(f"{P}/documents")).json()["data"]
    assert {"spec", "bid_set", "mailbox", "schedule", "submittal_log"} <= {d["type"] for d in docs}
    assert (await client.get("/api/v1/projects/no-such-project/documents")).status_code == 404


@pytest.mark.asyncio
async def test_a_citation_opens_its_passage_with_the_quote_located(client):
    quote = "Nominal system voltage shall be 480Y/277 V"
    res = await client.get(f"{P}/documents/DOC-CSI-262419-REV2", params={"locator": "2.2/p1", "page": 6, "quote": quote})
    assert res.status_code == 200
    d = res.json()["data"]
    assert d["locator"] == "2.2/p1" and d["page"] == 6 and d["quote_found"] is True and "RATINGS" in d["place"]
    start, end = d["quote_span"]
    assert d["text"][start:end].lower() == quote.lower(), "the highlighted words are exactly the quote"
    assert d["also_on_this_page"], "the neighbouring paragraphs of the page are shown too"
    # a quote that is not at that place is reported, not hidden
    bad = await client.get(f"{P}/documents/DOC-CSI-262419-REV2", params={"locator": "2.2/p1", "page": 6, "quote": "All switchgear shall be painted pink"})
    assert bad.status_code == 200 and bad.json()["data"]["quote_found"] is False and bad.json()["data"]["quote_span"] is None
    assert (await client.get(f"{P}/documents/DOC-CSI-262419-REV2", params={"locator": "9.9/p9", "page": 1})).status_code == 404
    assert (await client.get(f"{P}/documents/DOC-NOT-THERE", params={"locator": "2.2/p1"})).status_code == 404


@pytest.mark.asyncio
async def test_a_citation_with_only_title_page_and_quote_is_found(client):
    res = await client.get(f"{P}/sources/find", params={"quote": "Main bus shall be rated for 4000 A continuous duty",
                                                      "title": "Section 26 24 19 Low-Voltage Switchgear.pdf", "page": 6})
    assert res.status_code == 200 and res.json()["data"]["locator"] == "2.2/p1" and res.json()["data"]["quote_found"]
    assert (await client.get(f"{P}/sources/find", params={"quote": "this sentence is in no document at all"})).status_code == 404


@pytest.mark.asyncio
async def test_every_source_on_the_approval_card_and_in_the_bid_matrix_opens(client):
    job_id = await run_job(client)
    card = (await client.get(f"/api/v1/jobs/{job_id}/approvals/pending")).json()["data"]
    assert card["sources"]
    for s in card["sources"]:
        res = await client.get(f"{P}/sources/find", params={"quote": s["verbatim_quote"], "title": s["source_document"], "page": s["page_number"]})
        assert res.status_code == 200 and res.json()["data"]["quote_found"], s
    steps = (await client.get(f"/api/v1/jobs/{job_id}")).json()["data"]["steps"]
    level = next(s for s in steps if s["tool_name"] == "level_bids")
    bids = (await client.get(f"/api/v1/jobs/{job_id}/steps/{level['step_id']}")).json()["data"]["output"]["normalized_bids"]
    for b in bids:
        c = b["raw_quote_citation"]
        res = await client.get(f"{P}/documents/{c['document_id']}", params={"locator": c["locator"], "page": c["page_number"], "quote": c["verbatim_snippet"]})
        assert res.status_code == 200 and res.json()["data"]["quote_found"], c


@pytest.mark.asyncio
async def test_the_mailbox_endpoint_shows_what_has_arrived_by_a_date(client):
    early = (await client.get(f"{P}/mailbox", params={"as_of": "2027-02-02T00:00:00Z"})).json()["data"]
    later = (await client.get(f"{P}/mailbox", params={"as_of": "2027-02-12T00:00:00Z"})).json()["data"]
    assert len(later) > len(early) >= 1
    assert [m["timestamp"] for m in later] == sorted(m["timestamp"] for m in later)
    assert all(m["subject"] and m["body"] for m in later)
    assert "EVT-MAIL-007" in {m["message_id"] for m in later}


@pytest.mark.asyncio
async def test_usage_matches_the_stored_model_calls_and_says_so_when_there_are_none(client):
    job_id = await run_job(client)
    usage = (await client.get(f"/api/v1/jobs/{job_id}/usage")).json()["data"]
    journal = (await client.get(f"/api/v1/jobs/{job_id}/journal")).json()["data"]
    assert usage["calls"] == len(journal["llm_calls"]) == 0 and usage["llm_used"] is False
    assert usage["statement"] == "No LLM used (deterministic mode)." and usage["cost_usd_billed"] is None
    assert (await client.get("/api/v1/jobs/no-such-job/usage")).status_code == 404


def test_usage_aggregates_real_rows(tmp_path):
    import sqlite3

    from amber.core.db import init_db
    from amber.core.job_reports import usage

    db = str(tmp_path / "u.db")
    init_db(db)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO jobs (job_id, job_prompt, status) VALUES ('J1', 'p', 'PLANNING')")
    cols = "(call_id, job_id, step_id, role, provider, model, input_tokens, output_tokens, latency_ms, cost_usd_list, cost_usd_billed, cache_hit, created_at)"
    rows = [("c1", "J1", "PLAN", "planner", "gemini", "m-pro", 100, 20, 400, 0.002, 0.0, 0, "2027-01-01T00:00:01Z"),
            ("c2", "J1", "S2", "worker", "gemini", "m-flash", 300, 50, 200, 0.003, 0.0, 0, "2027-01-01T00:00:02Z"),
            ("c3", "J1", "S3", "worker", "gemini", "m-flash", 50, 10, 900, 0.001, 0.0, 1, "2027-01-01T00:00:03Z")]
    conn.executemany(f"INSERT INTO llm_calls {cols} VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    conn.close()
    u = usage(db, "J1")
    assert u["calls"] == 3 and u["input_tokens"] == 450 and u["output_tokens"] == 80 and u["latency_ms_total"] == 1500 and u["latency_ms_p50"] == 400
    assert u["cost_usd_billed"] == 0.0 and u["cost_usd_list_price"] == 0.006 and u["cache_hits"] == 1
    assert u["models_by_role"] == {"planner": ["gemini/m-pro"], "worker": ["gemini/m-flash"]} and u["providers"] == ["gemini"]


@pytest.mark.asyncio
async def test_the_journal_is_ordered_complete_and_can_be_exported(client):
    job_id = await run_job(client)
    journal = (await client.get(f"/api/v1/jobs/{job_id}/journal")).json()["data"]
    seqs = [e["seq"] for e in journal["entries"]]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs), "rows are in order with no repeats"
    events = [e["event"] for e in journal["entries"]]
    assert events[0] in ("JOB_CREATED", "PLAN_CREATED") and "STEP_COMPLETED" in events and "APPROVAL_STAGED" in events
    assert journal["totals"]["entries"] == len(journal["entries"]) and sum(journal["event_counts"].values()) == len(journal["entries"])
    exported = await client.get(f"/api/v1/jobs/{job_id}/journal/export", params={"format": "json"})
    assert exported.status_code == 200 and "attachment" in exported.headers["content-disposition"]
    body = json.loads(exported.text)
    assert body["entries"] == journal["entries"] and body["usage"]["job_id"] == journal["job_id"]
    md = await client.get(f"/api/v1/jobs/{job_id}/journal/export", params={"format": "md"})
    assert md.status_code == 200 and md.text.startswith(f"# Job journal: {job_id}") and "## Timeline" in md.text and "STEP_COMPLETED" in md.text
    assert "No LLM used (deterministic mode)." in md.text and md.text.count("\n- `") == len(journal["entries"])
    assert (await client.get(f"/api/v1/jobs/{job_id}/journal/export", params={"format": "pdf"})).status_code == 422
    assert (await client.get("/api/v1/jobs/no-such-job/journal/export")).status_code == 404
    assert journal_markdown(journal).count("**") >= len(journal["entries"])


@pytest.mark.asyncio
async def test_every_chip_of_the_compliance_matrix_and_the_forecast_opens_a_verified_source(client):
    job_id = await run_job(client)
    steps = (await client.get(f"/api/v1/jobs/{job_id}")).json()["data"]["steps"]

    async def output(tool):
        sid = next(s["step_id"] for s in steps if s["tool_name"] == tool)
        return (await client.get(f"/api/v1/jobs/{job_id}/steps/{sid}")).json()["data"]["output"]

    async def opens(c):
        res = await client.get(f"{P}/documents/{c['document_id']}", params={"locator": c["locator"], "page": c["page_number"], "quote": c["verbatim_snippet"]})
        assert res.status_code == 200 and res.json()["data"]["quote_found"], c
        assert c["verified"] is True, c

    audits = (await output("spec_audit"))["audits"]
    checked = 0
    for audit in audits.values():
        for p in audit["parameter_evaluations"]:
            for key in ("spec_citation", "vendor_citation"):
                if p.get(key):
                    await opens(p[key])
                    checked += 1
    assert checked >= 20, "the matrix has many cited cells and every one opens"
    forecast = await output("forecast_schedule")
    await opens(forecast["p6_schedule_citation"])
    for v in forecast["vendor_evaluations"]:
        if v.get("lead_time_citation"):
            await opens(v["lead_time_citation"])
