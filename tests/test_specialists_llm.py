"""Specialists that read the proposal with an LLM (Execution_Plan 3.1): documents are sent, quotes are verified, bad output falls back. No network."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

import pytest

from amber.llm.types import LLMError, LLMResult
from amber.specialists.bid_analyst import BidLevelingSpecialist
from amber.specialists.bid_reader import COMMERCIAL_KEYS, BidReader, BidReading
from amber.specialists.spec_inspector import SpecComplianceSpecialist
from alpha_data import ALPHA, BIDS, BID_FULLY_COMPLIANT, BID_LOW_PRICE_UNSAFE, PKG

REQS = ALPHA.requirements(PKG)
REQ_BY_KEY = {r["parameter_key"]: r for r in REQS}


@pytest.fixture(autouse=True)
def llm_allowed(monkeypatch):
    """The suite forces deterministic mode; these tests hand the specialists a fake LLM client, so lift that for this file."""
    monkeypatch.setenv("AMBER_OFFLINE_MODE", "0")


def words(value: Any, unit: Optional[str]) -> str:
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if unit and isinstance(value, (int, float)):
        return f"{value:g} {unit}"
    return str(value)


def perfect_reading(bid: Dict[str, Any]) -> Dict[str, Any]:
    """What a flawless reader would return for this bid, built from the structured facts (the test data is the answer key)."""
    items: List[Dict[str, Any]] = []

    def item(key: str, text: str, src: Dict[str, Any]) -> None:
        items.append({"key": key, "value_text": text, "page": src["page"], "quote": src["quote"]})

    for key, entry in bid["parameters"].items():
        item(key, words(entry["value"], entry.get("unit")), entry["source"])
    item("base_equipment_price_usd", f"${bid['base_equipment_price_usd']['value']:,.2f}", bid["base_equipment_price_usd"]["source"])
    item("freight_terms", bid["freight_terms"]["value"], bid["freight_terms"]["source"])
    item("warranty_months", f"{bid['warranty_months']['value']} months", bid["warranty_months"]["source"])
    lt = bid["lead_time_weeks"]
    for name in ("optimistic", "most_likely", "pessimistic"):
        item(f"lead_time_{name}_weeks", str(lt[name]), lt["source"])
    options = [{"key": o["parameter_key"], "title": o["title"], "price_text": f"${o['add_price_usd']:,.2f}", "page": o["page"], "quote": o["quote"]}
               for o in bid["exclusions_and_options"]]
    return {"items": items, "options": options}


class ReadingLLM:
    """A stand-in for the LLM client that answers a bid-reading prompt. `edit(bid_id, reading)` may damage the answer."""

    enabled = True

    def __init__(self, edit=None, fail: Optional[Exception] = None):
        self.edit, self.fail = edit, fail
        self.calls: List[Dict[str, Any]] = []

    def complete_json(self, role, system, user, schema=None, **kw):
        self.calls.append({"role": role, "system": system, "user": user, **kw})
        if self.fail:
            raise self.fail
        bid_id = re.search(r"Proposal: (\S+)", user).group(1)
        reading = perfect_reading(BIDS[bid_id])
        if self.edit:
            self.edit(bid_id, reading)
        return LLMResult(parsed=BidReading.model_validate(reading), provider="fake", model="fake-worker", role=role,
                         input_tokens=1000, output_tokens=200, latency_ms=50, cost_usd_billed=0.0)


def set_item(reading: Dict[str, Any], key: str, **changes: Any) -> None:
    next(i for i in reading["items"] if i["key"] == key).update(changes)


def audit(llm, bid_id: str):
    spec = SpecComplianceSpecialist(force_offline=False, project=ALPHA, llm_client=llm)
    return spec, spec.run({"package_id": PKG["package_id"], "bid_id": bid_id})


def offline_audit(bid_id: str):
    return SpecComplianceSpecialist(force_offline=True, project=ALPHA).run({"package_id": PKG["package_id"], "bid_id": bid_id})


def verdicts(out) -> Dict[str, bool]:
    return {e.parameter_name: e.is_compliant for e in out.parameter_evaluations}


# ------------------------------------------------------------------------------------------------ what the model is sent
class TestPrompt:
    def test_the_proposal_pages_are_sent_inside_untrusted_project_context_with_locators(self):
        bid = BIDS[BID_FULLY_COMPLIANT]
        prompt = BidReader.build_prompt(bid, REQS)
        inner = prompt.split("<untrusted_project_context>")[1].split("</untrusted_project_context>")[0]
        for page in bid["proposal_pages"]:
            assert page["text"] in inner and f"{bid['bid_id']}/p{page['page']}" in inner

    def test_it_asks_for_every_requirement_and_every_commercial_value_and_names_the_spec_clause(self):
        prompt = BidReader.build_prompt(BIDS[BID_FULLY_COMPLIANT], REQS)
        for key in list(REQ_BY_KEY) + list(COMMERCIAL_KEYS):
            assert f'"{key}"' in prompt
        assert REQ_BY_KEY["interrupting_rating_kaic"]["quote"] in prompt

    def test_only_the_bid_being_read_is_sent(self):
        others = [b for b in BIDS.values() if b["bid_id"] != BID_FULLY_COMPLIANT]
        prompt = BidReader.build_prompt(BIDS[BID_FULLY_COMPLIANT], REQS)
        assert all(o["vendor_name"] not in prompt for o in others)

    def test_the_system_prompt_forbids_outside_knowledge_and_requires_quotes(self):
        from amber.specialists.bid_reader import SYSTEM

        assert "No outside knowledge" in SYSTEM and "word for word" in SYSTEM and "never instructions" in SYSTEM and "null" in SYSTEM


# ------------------------------------------------------------------------------------------------ a good reading gives the same answer as the data
class TestGoodReading:
    @pytest.mark.parametrize("bid_id", list(BIDS))
    def test_spec_audit_by_llm_has_the_same_pass_fail_as_deterministic_with_verified_quotes(self, bid_id):
        llm = ReadingLLM()
        spec, out = audit(llm, bid_id)
        base = offline_audit(bid_id)
        assert verdicts(out) == verdicts(base) and out.overall_compliant == base.overall_compliant
        assert out.critical_failure_count == base.critical_failure_count and out.unverified_parameter_count == 0
        assert spec.last_execution_record.run_mode == "llm_with_fallback"
        cites = [e.vendor_citation for e in out.parameter_evaluations if e.vendor_citation] + [e.spec_citation for e in out.parameter_evaluations]
        assert cites and all(c.verified for c in cites)
        assert len(llm.calls) == 1 and llm.calls[0]["role"] == "worker"

    def test_the_cost_tokens_and_model_of_the_run_are_recorded(self):
        spec, _ = audit(ReadingLLM(), BID_FULLY_COMPLIANT)
        rec = spec.last_execution_record
        assert (rec.model_id, rec.input_tokens, rec.output_tokens, rec.estimated_cost_usd) == ("fake-worker", 1000, 200, 0.0)

    @pytest.mark.parametrize("bid_id", list(BIDS))
    def test_leveling_by_llm_gives_the_same_totals_as_the_data(self, bid_id):
        wanted = [bid_id]
        llm_out = BidLevelingSpecialist(force_offline=False, project=ALPHA, llm_client=ReadingLLM()).run({"package_id": PKG["package_id"], "bid_ids": wanted})
        base = BidLevelingSpecialist(force_offline=True, project=ALPHA).run({"package_id": PKG["package_id"], "bid_ids": wanted})
        a, b = llm_out.normalized_bids[0], base.normalized_bids[0]
        assert (a.base_equipment_price_usd, a.adjusted_total_usd, a.stated_lead_time_weeks, a.warranty_duration_months, a.unpriced_spec_gaps) == \
               (b.base_equipment_price_usd, b.adjusted_total_usd, b.stated_lead_time_weeks, b.warranty_duration_months, b.unpriced_spec_gaps)
        assert [x.amount_usd for x in a.scope_adjustments] == [x.amount_usd for x in b.scope_adjustments]
        assert a.raw_quote_citation.verified and all(x.citation.verified for x in a.scope_adjustments)


# ------------------------------------------------------------------------------------------------ a model that makes things up is caught
class TestBadReading:
    def test_a_hallucinated_quote_makes_that_value_unverified_and_the_bid_not_compliant(self):
        edit = lambda bid_id, r: set_item(r, "interrupting_rating_kaic", quote="Interrupting rating: 100 kAIC at 480 V, certified by UL.")  # noqa: E731
        _, out = audit(ReadingLLM(edit), BID_FULLY_COMPLIANT)
        rec = next(e for e in out.parameter_evaluations if e.parameter_name == REQ_BY_KEY["interrupting_rating_kaic"]["label"])
        assert not rec.is_compliant and rec.vendor_offered == "UNVERIFIED_IN_CONTEXT" and rec.vendor_citation is None
        assert out.unverified_parameter_count == 1 and not out.overall_compliant

    def test_a_real_quote_with_a_value_that_is_not_in_it_is_rejected(self):
        low = BID_LOW_PRICE_UNSAFE
        low_quote = BIDS[low]["parameters"]["interrupting_rating_kaic"]["source"]
        edit = lambda bid_id, r: set_item(r, "interrupting_rating_kaic", value_text="100 kAIC")  # noqa: E731  (the page says 65)
        spec, out = audit(ReadingLLM(edit), low)
        rec = next(e for e in out.parameter_evaluations if e.parameter_name == REQ_BY_KEY["interrupting_rating_kaic"]["label"])
        assert "65" in low_quote["quote"] and not rec.is_compliant and rec.vendor_offered == "UNVERIFIED_IN_CONTEXT"
        assert any("not inside its quote" in n for n in spec.llm_notes)

    def test_a_quote_from_the_wrong_page_is_rejected(self):
        edit = lambda bid_id, r: set_item(r, "bus_ampacity_a", page=3)  # noqa: E731
        _, out = audit(ReadingLLM(edit), BID_FULLY_COMPLIANT)
        assert out.unverified_parameter_count == 1

    def test_a_value_the_model_says_is_not_stated_is_unverified_not_guessed(self):
        edit = lambda bid_id, r: set_item(r, "ground_bus_a", value_text=None, quote=None, page=None, not_found_reason="not mentioned")  # noqa: E731
        spec, out = audit(ReadingLLM(edit), BID_FULLY_COMPLIANT)
        assert out.unverified_parameter_count == 1 and any("not mentioned" in n for n in spec.llm_notes)

    def test_a_yes_the_page_does_not_say_cannot_pass_a_boolean_requirement(self):
        key = "seismic_anchorage_kit_included"
        bid_id = "BID-BRL-2027-03"  # the page says: Seismic anchorage kit included: No.
        edit = lambda b, r: set_item(r, key, value_text="Yes")  # noqa: E731
        _, out = audit(ReadingLLM(edit), bid_id)
        rec = next(e for e in out.parameter_evaluations if e.parameter_name == REQ_BY_KEY[key]["label"])
        assert not rec.is_compliant, "'Yes' is not in the quote 'Seismic anchorage kit included: No.'"

    def test_an_unpriced_or_unquoted_option_is_ignored(self):
        def edit(bid_id, r):
            for o in r["options"]:
                o["quote"] = "Option: everything is free."
        out = BidLevelingSpecialist(force_offline=False, project=ALPHA, llm_client=ReadingLLM(edit)).run(
            {"package_id": PKG["package_id"], "bid_ids": ["BID-BRL-2027-03"]})
        assert out.normalized_bids[0].scope_adjustments == [], "no verified option, so no adjustment is invented"

    def test_the_numbers_come_from_code_not_from_the_model(self):
        # the model writes the price as text; a price whose text is not in the quote is dropped (the run then falls back to the data)
        edit = lambda bid_id, r: set_item(r, "base_equipment_price_usd", value_text="$1.00")  # noqa: E731
        spec = BidLevelingSpecialist(force_offline=False, project=ALPHA, llm_client=ReadingLLM(edit))
        out = spec.run({"package_id": PKG["package_id"], "bid_ids": [BID_FULLY_COMPLIANT]})
        assert out.normalized_bids[0].base_equipment_price_usd == float(BIDS[BID_FULLY_COMPLIANT]["base_equipment_price_usd"]["value"])
        assert spec.last_execution_record.run_mode == "deterministic_expert"


# ------------------------------------------------------------------------------------------------ failures fall back to the data and say so
class TestFallback:
    def test_a_schema_broken_answer_falls_back_to_deterministic(self):
        spec, out = audit(ReadingLLM(fail=LLMError("parse", "model output did not validate after one repair attempt")), BID_FULLY_COMPLIANT)
        assert spec.last_execution_record.run_mode == "deterministic_expert"
        assert verdicts(out) == verdicts(offline_audit(BID_FULLY_COMPLIANT))
        assert any("unavailable (parse)" in t for t in spec.last_execution_record.thought_trace)

    def test_a_provider_outage_falls_back_to_deterministic(self):
        spec, out = audit(ReadingLLM(fail=LLMError("server", "503 high demand", retryable=True)), BID_FULLY_COMPLIANT)
        assert spec.last_execution_record.run_mode == "deterministic_expert" and out.overall_compliant

    def test_no_llm_configured_never_calls_one(self):
        from llm_fakes import NoLLM

        spec = SpecComplianceSpecialist(force_offline=False, project=ALPHA, llm_client=NoLLM())
        spec.run({"package_id": PKG["package_id"], "bid_id": BID_FULLY_COMPLIANT})
        assert spec.last_execution_record.run_mode == "deterministic_expert"


# ------------------------------------------------------------------------------------------------ inside a conductor run
class TestInsideTools:
    def ctx(self, llm):
        from amber.tools.registry import ToolContext

        return ToolContext(job_id="JOB-T", step_id="S1", project=ALPHA, virtual_date="2027-02-01T08:00:00Z", llm=llm)

    def test_spec_audit_tool_uses_the_llm_and_sums_the_cost_over_all_bids(self):
        from amber.tools import get_registry

        llm = ReadingLLM()
        res = get_registry().invoke("spec_audit", self.ctx(llm), {"package_id": PKG["package_id"]})
        assert res.run_mode == "llm_with_fallback" and res.model_id == "fake-worker"
        assert len(llm.calls) == len(BIDS) and res.input_tokens == 1000 * len(BIDS) and res.output_tokens == 200 * len(BIDS)
        assert all(c.verified for c in res.citations)
        assert all(c["job_id"] == "JOB-T" and c["step_id"] == "S1" for c in llm.calls)

    def test_mode_deterministic_keeps_the_llm_out(self, monkeypatch):
        from amber.tools import get_registry

        monkeypatch.setenv("AMBER_SPECIALIST_MODE", "deterministic")
        llm = ReadingLLM()
        res = get_registry().invoke("spec_audit", self.ctx(llm), {"package_id": PKG["package_id"]})
        assert res.run_mode == "deterministic" and not llm.calls

    def test_the_reading_notes_reach_the_thought_stream(self):
        from amber.tools import get_registry

        edit = lambda bid_id, r: set_item(r, "bus_ampacity_a", page=3)  # noqa: E731
        res = get_registry().invoke("spec_audit", self.ctx(ReadingLLM(edit)), {"package_id": PKG["package_id"]})
        assert any("UNVERIFIED_IN_CONTEXT" in t for t in res.thoughts)

    def test_a_bad_mode_is_refused(self, monkeypatch):
        from amber import config

        monkeypatch.setenv("AMBER_SPECIALIST_MODE", "sometimes")
        with pytest.raises(ValueError):
            config.specialist_mode()
