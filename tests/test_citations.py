"""Citations are verified against the project documents (Execution_Plan 3.2). No network."""

from __future__ import annotations

import json
from typing import Any, Dict, List

import pytest
from pydantic import BaseModel

from amber.conductor.checks import verify_result_citations
from amber.core.db import init_db
from amber.data.citations import bid_locator, spec_locator
from amber.data.project_store import ProjectContext, activity_line, submittal_row_line
from amber.specialists.base import CitationSpan
from amber.tools.registry import ToolResult
from alpha_data import ALPHA, BIDS, BID_FULLY_COMPLIANT, PKG, PROMPT_PROCUREMENT, PROMPT_SUBMITTALS
from flow_helpers import make_job, q, statuses
from test_conductor_loop import custom_registry, make_custom_job  # noqa: F401  (shared fixtures for the tamper test)

REQ = ALPHA.requirements(PKG)[0]
SPEC_ENTRY = ALPHA.document_entry(PKG["spec_doc_id"])
BID = BIDS[BID_FULLY_COMPLIANT]
BID_SRC = BID["base_equipment_price_usd"]["source"]
SUB = ALPHA.submittal_rows()[0]
SUB_ENTRY = ALPHA.submittal_doc_entry()
ACT = ALPHA.schedule_doc()["activities"][0]
SCHED_ENTRY = ALPHA.schedule_doc_entry()


@pytest.fixture()
def db(tmp_path) -> str:
    path = str(tmp_path / "cit.db")
    init_db(path)
    return path


def spec_cite(**over) -> CitationSpan:
    args: Dict[str, Any] = dict(document_id=SPEC_ENTRY["doc_id"], quote=REQ["quote"], locator=spec_locator(REQ["article_code"], REQ["paragraph_index"]),
                                page=REQ["page_number"])
    args.update(over)
    return ALPHA.cite(args.pop("document_id"), args.pop("quote"), **args)


def bid_cite(**over) -> CitationSpan:
    args: Dict[str, Any] = dict(document_id=BID["doc_id"], quote=BID_SRC["quote"], locator=bid_locator(BID["bid_id"], BID_SRC["page"]), page=BID_SRC["page"])
    args.update(over)
    return ALPHA.cite(args.pop("document_id"), args.pop("quote"), **args)


# ------------------------------------------------------------------------------------------------ the verifier
class TestGoodCitations:
    def test_spec_quote_verifies(self):
        c = spec_cite()
        assert c.verified and c.verification_note is None and c.locator

    def test_bid_quote_verifies_by_the_vendors_document_id_and_by_the_bid_set(self):
        assert bid_cite().verified
        assert bid_cite(document_id=BID["doc_id"]).verified

    def test_submittal_row_verifies(self):
        c = ALPHA.cite(SUB_ENTRY["doc_id"], submittal_row_line(SUB), locator=SUB["submittal_id"], page=1)
        assert c.verified, c.verification_note

    def test_schedule_activity_verifies(self):
        c = ALPHA.cite(SCHED_ENTRY["doc_id"], activity_line(ACT), locator=ACT["activity_id"], page=1)
        assert c.verified, c.verification_note

    def test_mailbox_subject_verifies(self):
        m = ALPHA.mailbox_messages("2999-01-01T00:00:00Z")[0]
        entry = ALPHA.documents_of_type("mailbox")[0]
        assert ALPHA.cite(entry["doc_id"], m["subject"], locator=m["message_id"], page=1).verified

    def test_extra_whitespace_in_the_quote_is_fine(self):
        assert spec_cite(quote="  " + REQ["quote"].replace(" ", "   ", 1) + "\n").verified

    def test_the_stored_hash_is_never_empty_and_matches_the_quote(self):
        c = spec_cite()
        assert len(c.snippet_hash) == 64 and c.snippet_hash == CitationSpan.hash_of(c.verbatim_snippet)


class TestBadCitations:
    def test_an_altered_quote_fails(self):
        c = spec_cite(quote=REQ["quote"] + " and also free shipping")
        assert not c.verified and "not in" in c.verification_note

    def test_a_changed_number_in_the_quote_fails(self):
        digits = [ch for ch in REQ["quote"] if ch.isdigit()]
        assert digits, "the sample requirement quote should contain a number"
        changed = REQ["quote"].replace(digits[0], "7" if digits[0] != "7" else "8", 1)
        assert not spec_cite(quote=changed).verified

    def test_the_quote_is_case_sensitive(self):
        assert not spec_cite(quote=REQ["quote"].swapcase()).verified

    def test_wrong_page_fails(self):
        c = spec_cite(page=REQ["page_number"] + 40)
        assert not c.verified and "page" in c.verification_note
        assert not bid_cite(page=BID_SRC["page"] + 40).verified

    def test_wrong_paragraph_or_article_fails(self):
        assert not spec_cite(locator=spec_locator(REQ["article_code"], 999)).verified
        assert not spec_cite(locator=spec_locator("99.99", 1)).verified

    def test_a_quote_from_another_paragraph_does_not_verify_here(self):
        other = next((r for r in ALPHA.requirements(PKG) if r["quote"] not in ALPHA.spec_paragraph_text(ALPHA.spec(PKG), REQ["article_code"], REQ["paragraph_index"])), None)
        assert other is not None
        assert not spec_cite(quote=other["quote"]).verified

    def test_a_quote_from_another_bid_does_not_verify(self):
        other = next(b for b in BIDS.values() if b["bid_id"] != BID["bid_id"])
        assert not bid_cite(quote=other["base_equipment_price_usd"]["source"]["quote"]).verified

    def test_unknown_document_fails(self):
        c = spec_cite(document_id="DOC-DOES-NOT-EXIST")
        assert not c.verified and "not part of project" in c.verification_note

    def test_unknown_submittal_or_activity_fails(self):
        assert not ALPHA.cite(SUB_ENTRY["doc_id"], submittal_row_line(SUB), locator="SUB-NOPE", page=1).verified
        assert not ALPHA.cite(SCHED_ENTRY["doc_id"], activity_line(ACT), locator="ACT-NOPE", page=1).verified

    def test_empty_quote_fails(self):
        assert not spec_cite(quote="   ").verified

    def test_a_quote_cut_down_but_still_in_the_text_fails_if_the_hash_is_the_old_one(self):
        good = spec_cite()
        cut = good.model_copy(update={"verbatim_snippet": good.verbatim_snippet.split(" ", 3)[-1]})
        assert not ALPHA.verify_citation(cut).ok, "the hash of the original quote no longer matches"

    def test_the_old_citation_shape_without_a_locator_still_verifies(self):
        old = CitationSpan.create(document_id=SPEC_ENTRY["doc_id"], document_title="t", page_number=REQ["page_number"], verbatim_snippet=REQ["quote"],
                                  section_code=f"Part {REQ['part']}, Article {REQ['article_code']}", table_row_col=f"Paragraph {REQ['paragraph_index']}")
        assert old.locator is None and ALPHA.verify_citation(old).ok


# ------------------------------------------------------------------------------------------------ the conductor's check
class TestResultCheck:
    def test_marks_every_citation_in_the_result_and_in_the_output(self):
        good = spec_cite()
        unmarked = good.model_copy(update={"verified": False})
        result = ToolResult(output={"finding": {"citation": unmarked.model_dump()}, "more": [{"citation": unmarked.model_dump()}]}, citations=[unmarked])
        summary = verify_result_citations(ALPHA, result)
        assert summary == {"total": 3, "verified": 3, "failed": []}
        assert result.citations[0].verified and result.output["finding"]["citation"]["verified"] is True
        assert result.citation_check == summary

    def test_a_tampered_citation_is_flagged_unverified_in_context(self):
        tampered = spec_cite().model_copy(update={"verbatim_snippet": "The switchgear shall be free."})
        result = ToolResult(output={"finding": {"citation": tampered.model_dump()}}, citations=[tampered])
        summary = verify_result_citations(ALPHA, result)
        assert summary["verified"] == 0 and len(summary["failed"]) == 2
        assert result.citations[0].verified is False and result.citations[0].verification_note.startswith("UNVERIFIED_IN_CONTEXT")
        assert result.output["finding"]["citation"]["verified"] is False


class Out(BaseModel):
    value: int = 1


def handler_with(quote: str, page: int = None):
    def run(ctx, inp):
        c = ctx.project.cite(SPEC_ENTRY["doc_id"], quote, locator=spec_locator(REQ["article_code"], REQ["paragraph_index"]),
                             page=page or REQ["page_number"])
        return ToolResult(output={"value": 1}, summary="read the spec", confidence=0.95, citations=[c])
    return run


class TestConductorEscalatesOnABadCitation:
    def test_a_good_citation_completes_and_is_recorded_as_verified(self, db):
        cond = make_custom_job(db, custom_registry({"reader": handler_with(REQ["quote"])}), [{"step_id": "S1", "tool": "reader"}])
        run = cond.run_until_blocked("JOB-1")
        assert run.job_status == "COMPLETED"
        meta = json.loads(q(db, "SELECT meta_json FROM plan_steps WHERE step_id='S1'")[0][0])
        assert meta["citation_check"] == {"total": 1, "verified": 1, "failed": []}
        stored = json.loads(q(db, "SELECT citations_json FROM specialist_executions WHERE step_id='S1'")[0][0])
        assert stored and all(c["verified"] for c in stored)

    def test_a_citation_that_is_not_in_the_document_stops_the_job_and_asks_a_person(self, db):
        cond = make_custom_job(db, custom_registry({"reader": handler_with("A sentence the specification never contains.")}),
                               [{"step_id": "S1", "tool": "reader"}, {"step_id": "S2", "tool": "reader", "depends_on": ["S1"]}])
        run = cond.run_until_blocked("JOB-1")
        assert run.job_status == "WAITING_HUMAN" and run.escalation_id
        row = q(db, "SELECT escalation_type, blocker, evidence_json FROM escalations")[0]
        assert row[0] == "CITATION" and "could not be found" in row[1]
        assert json.loads(row[2])[0]["unverified_citations"][0]["reason"]
        assert statuses(cond)["S2"] != "COMPLETED"

    def test_a_quote_on_the_wrong_page_stops_the_job(self, db):
        cond = make_custom_job(db, custom_registry({"reader": handler_with(REQ["quote"], page=REQ["page_number"] + 40)}), [{"step_id": "S1", "tool": "reader"}])
        assert cond.run_until_blocked("JOB-1").job_status == "WAITING_HUMAN"
        assert q(db, "SELECT escalation_type FROM escalations")[0][0] == "CITATION"


# ------------------------------------------------------------------------------------------------ real runs
def stored_citations(db: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for (raw,) in q(db, "SELECT citations_json FROM specialist_executions"):
        out.extend(json.loads(raw or "[]"))
    return out


@pytest.mark.parametrize("prompt", [PROMPT_PROCUREMENT, PROMPT_SUBMITTALS])
def test_every_citation_in_a_full_demo_run_is_verified(db, prompt):
    cond = make_job(db, prompt)
    cond.run_until_blocked("JOB-1")
    cites = stored_citations(db)
    assert cites, "the run should have produced citations"
    bad = [c for c in cites if not c.get("verified")]
    assert not bad, bad[:2]
    for (raw,) in q(db, "SELECT meta_json FROM plan_steps WHERE status = 'COMPLETED'"):
        check = (json.loads(raw or "{}")).get("citation_check")
        if check:
            assert check["failed"] == [] and check["verified"] == check["total"]
