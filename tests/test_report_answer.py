"""The report writes a plain-language answer from the stored step results and checks every quote against them."""

import json

import pytest

from amber.core.db import init_db
from amber.data.project_store import ProjectContext
from amber.tools.builtin.control_tools import build_report, compose_answer
from amber.tools.registry import ToolContext
from llm_fakes import FakeLLM, NoLLM

UPSTREAM = {
    "S1": {"tool": "read_submittal_log", "summary": "Read 2 rows", "confidence": 1.0, "citations": [],
           "output": {"rows": [{"submittal_id": "SUB-26-009", "due": "2027-02-10", "vendor": "Apex Uptime Systems"},
                               {"submittal_id": "SUB-26-011", "due": "2027-02-12", "vendor": "Halden Transformers"}]}},
}


@pytest.fixture()
def ctx(tmp_path):
    db = str(tmp_path / "r.db")
    init_db(db)
    return lambda llm: ToolContext(job_id="JOB-1", step_id="REPORT", project=ProjectContext.load("project-alpha"),
                                   virtual_date="2027-02-01T08:00:00Z", db_path=db, llm=llm, upstream=UPSTREAM)


def reply(answer, evidence, not_answered=()):
    return {"answer": answer, "evidence": evidence, "not_answered": list(not_answered)}


def test_a_grounded_answer_is_marked_grounded_and_each_quote_verified(ctx):
    llm = FakeLLM(reply("Two submittals are due soon: SUB-26-009 on 2027-02-10 and SUB-26-011 on 2027-02-12.",
                        [{"step_id": "S1", "quote": "SUB-26-009"}, {"step_id": "S1", "quote": '"due":"2027-02-12"'}]))
    answer, note = compose_answer(ctx(llm), "Which submittals are due in the next two weeks?")
    assert answer.grounded and all(e.verified for e in answer.evidence) and note == ""
    assert "SUB-26-009" in llm.calls[0]["user"] and "GOAL:" in llm.calls[0]["user"]       # the model was shown the real results


def test_a_quote_that_is_not_in_the_results_makes_the_answer_unverified(ctx):
    llm = FakeLLM(reply("SUB-26-099 is due tomorrow.", [{"step_id": "S1", "quote": "SUB-26-099"}]))
    answer, note = compose_answer(ctx(llm), "goal")
    assert answer.grounded is False and answer.evidence[0].verified is False and note.startswith("UNVERIFIED")


def test_an_answer_without_any_evidence_is_unverified(ctx):
    answer, note = compose_answer(ctx(FakeLLM(reply("Everything is fine.", []))), "goal")
    assert answer.grounded is False and "UNVERIFIED" in note


def test_a_quote_cited_for_the_wrong_step_is_not_verified(ctx):
    answer, _ = compose_answer(ctx(FakeLLM(reply("x", [{"step_id": "S9", "quote": "SUB-26-009"}]))), "goal")
    assert answer.evidence[0].verified is False


def test_without_a_model_there_is_no_answer_and_the_note_says_so(ctx):
    answer, note = compose_answer(ctx(NoLLM()), "goal")
    assert answer is None and "No model is configured" in note


def test_a_failing_model_does_not_fail_the_report(ctx):
    answer, note = compose_answer(ctx(FakeLLM(RuntimeError("boom"))), "goal")
    assert answer is None and "could not be produced" in note


def test_the_report_carries_the_answer_and_an_unverified_answer_caps_confidence(ctx):
    good = build_report(ctx(FakeLLM(reply("ok", [{"step_id": "S1", "quote": "SUB-26-009"}]))), "goal")
    assert good.answer.grounded and good.overall_confidence == 1.0
    bad = build_report(ctx(FakeLLM(reply("ok", [{"step_id": "S1", "quote": "invented"}]))), "goal")
    assert bad.answer.grounded is False and bad.overall_confidence == 0.5 and bad.answer_note.startswith("UNVERIFIED")
    json.dumps(bad.model_dump())          # serialisable for the API and the UI


def test_results_sent_to_the_model_are_size_limited(ctx):
    big = {"S1": {"tool": "read_bids", "output": {"blob": "x" * 200000}}}
    c = ctx(FakeLLM(reply("ok", [])))
    c.upstream = big
    compose_answer(c, "goal")
    assert "...[truncated]" in c.llm.calls[0]["user"] and len(c.llm.calls[0]["user"]) < 60000


def test_a_truncated_result_is_flagged_so_nobody_trusts_a_partial_answer(ctx):
    c = ctx(FakeLLM(reply("ok", [{"step_id": "S1", "quote": "xxxx"}])))
    c.upstream = {"S1": {"tool": "read_bids", "output": {"blob": "x" * 200000}}}
    answer, note = compose_answer(c, "goal")
    assert "too large to show the model in full" in note and "S1" in note
