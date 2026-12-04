"""Bid Leveling & Procurement Analyst Specialist for Amber Computer.

Equalizes divergent vendor proposals onto one comparison matrix: adds the priced options a bid needs to meet
the specification and the freight it excludes, calculates budget variance, and flags spec gaps that the bid does
not price at all. Prices, terms and quotes are read from the project's bid documents; every number in the
summary is computed from them.
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field

from amber.data.citations import bid_fact_cite, bid_locator
from amber.data.project_store import ProjectContext, ProjectDataError
from amber.specialists.base import BaseSpecialist, CitationSpan, ConfidenceBreakdown
from amber.specialists.bid_reader import BidReadingMixin
from amber.specialists.confidence import from_signals
from amber.specialists.requirements import evaluate_requirement


class ScopeAdjustment(BaseModel):
    """Monetary adjustment required to level a bid to contract specifications."""

    adjustment_title: str
    description: str
    adjustment_type: Literal["FREIGHT_ADDITION", "WARRANTY_EXTENSION", "MISSED_SPEC_SCOPE", "DISCOUNT"]
    amount_usd: float
    citation: Optional[CitationSpan] = None


class NormalizedBidRecord(BaseModel):
    """Normalized commercial proposal equalized to FOB Jobsite and complete scope."""

    vendor_name: str
    bid_id: str
    proposal_date: str
    base_equipment_price_usd: float
    freight_terms: str = Field(description="e.g. 'FOB Jobsite Delivered' or 'FOB Factory (Freight Collect)'")
    warranty_duration_months: int
    stated_lead_time_weeks: int
    scope_adjustments: List[ScopeAdjustment]
    unpriced_spec_gaps: List[str] = Field(
        default_factory=list,
        description="Spec requirements the bid fails and does not price a fix for. The adjusted total is understated by these.",
    )
    adjusted_total_usd: float
    variance_vs_budget_usd: float = Field(description="Negative value indicates under-budget savings")
    is_within_budget: bool
    raw_quote_citation: CitationSpan


class BidLevelingOutput(BaseModel):
    """Structured output contract for multi-vendor bid leveling analysis."""

    package_name: str
    csi_code: str
    allocated_budget_usd: float
    bids_evaluated_count: int
    normalized_bids: List[NormalizedBidRecord]
    lowest_cost_vendor: str
    best_value_vendor: str
    procurement_summary: str
    specialist_confidence: float = Field(ge=0.0, le=1.0)
    confidence_breakdown: ConfidenceBreakdown


_ADJUSTMENT_TYPES = {
    "warranty_months": "WARRANTY_EXTENSION",
    "freight_to_jobsite": "FREIGHT_ADDITION",
}


def _money(value: float) -> str:
    return f"${value:,.2f}"


class BidLevelingSpecialist(BidReadingMixin, BaseSpecialist):
    """Specialist normalizing vendor proposals and leveling commercial scope gaps."""

    name: str = "bid_analyst"
    description: str = "Normalizes multi-vendor proposals to FOB Jobsite, quantifies scope exclusions, and scores commercial value."
    output_schema = BidLevelingOutput
    llm_enabled = True  # LLM mode: the model reads the proposal pages, every quote is verified, code does the arithmetic (bid_reader.py)

    def __init__(self, force_offline: bool = False, project: Optional[ProjectContext] = None, llm_client: Optional[Any] = None):
        super().__init__(force_offline=force_offline, llm_client=llm_client)
        self._project = project

    def _ctx(self, input_data: Dict[str, Any]) -> ProjectContext:
        if self._project is not None:
            return self._project
        return ProjectContext.load(input_data.get("project_id"))

    def get_system_prompt(self) -> str:
        return (
            "You are the BID LEVELING & PROCUREMENT ANALYST SPECIALIST for Amber Computer.\n"
            "Your role is to equalize multi-vendor proposals into an apples-to-apples financial matrix.\n\n"
            "STRICT OPERATING RULES:\n"
            "1. Standardize all proposals to FOB Jobsite. Add the priced freight option if a bid is quoted FOB Factory.\n"
            "2. Add priced options a bid needs to meet the specification; list unpriced gaps separately, never guess a price.\n"
            "3. Budget variance = adjusted_total_usd - allocated_budget_usd.\n"
            "4. Report both the lowest raw price and the lowest adjusted total among bids with no unpriced gaps.\n"
            "5. Supply verbatim citations for all base quotes and adjustments.\n"
            "6. Output must strictly conform to BidLevelingOutput JSON schema."
        )

    def deterministic_execute(self, input_data: Dict[str, Any]) -> BidLevelingOutput:
        project = self._ctx(input_data)
        package = project.get_package(input_data.get("package_id"))

        if input_data.get("budget_usd") is not None:
            budget = float(input_data["budget_usd"])
        elif package.get("budget_usd") is not None:
            budget = float(package["budget_usd"])
        else:
            raise ProjectDataError("No budget: pass budget_usd or set budget_usd on the package in project.json.")

        spec_requirements = project.requirements(package)
        wanted_ids = input_data.get("bid_ids")
        bids = [project.get_bid(package, ref) for ref in wanted_ids] if wanted_ids else project.bids(package)
        if not bids:
            raise ProjectDataError("No bids to level.")

        records: List[NormalizedBidRecord] = []
        for bid in bids:
            bid = self._bid_view(project, package, bid, spec_requirements)  # the structured bid, or what the LLM read and verified
            for needed in ("base_equipment_price_usd", "warranty_months", "lead_time_weeks"):
                if needed not in bid:
                    raise ProjectDataError(f"bid {bid['bid_id']}: '{needed}' could not be read and verified from the proposal")
            base = float(bid["base_equipment_price_usd"]["value"])
            freight_terms = bid["freight_terms"]["value"]
            failed_keys = {
                r["parameter_key"]: r
                for r in spec_requirements
                if not evaluate_requirement(r, bid).is_compliant
            }

            adjustments: List[ScopeAdjustment] = []
            priced_keys: set[str] = set()
            for opt in bid.get("exclusions_and_options", []):
                key = opt["parameter_key"]
                is_freight = key == "freight_to_jobsite"
                needs_it = (is_freight and "jobsite" not in freight_terms.lower()) or key in failed_keys
                if not needs_it:
                    continue
                priced_keys.add(key)
                adjustments.append(
                    ScopeAdjustment(
                        adjustment_title=opt["title"],
                        description=f"Required to level the bid: {opt['title']}.",
                        adjustment_type=_ADJUSTMENT_TYPES.get(key, "MISSED_SPEC_SCOPE"),
                        amount_usd=float(opt["add_price_usd"]),
                        citation=project.cite(
                            bid["doc_id"], opt["quote"], locator=bid_locator(bid["bid_id"], opt["page"]), page=opt["page"],
                            section_code="Exclusions, Options and Commercial Terms", table_row_col=opt["title"], title=bid["doc_title"],
                        ),
                    )
                )

            gaps = [
                f"{r['label']} ({r['requirement_id']}): bid does not meet the specification and prices no fix."
                for key, r in failed_keys.items()
                if key not in priced_keys
            ]
            freight_gap = "jobsite" not in freight_terms.lower() and "freight_to_jobsite" not in priced_keys
            if freight_gap:
                gaps.append("Freight to jobsite is excluded and the bid prices no freight option.")

            adjusted_total = base + sum(a.amount_usd for a in adjustments)
            price_src = bid["base_equipment_price_usd"]["source"]
            records.append(
                NormalizedBidRecord(
                    vendor_name=bid["vendor_name"],
                    bid_id=bid["bid_id"],
                    proposal_date=bid["proposal_date"],
                    base_equipment_price_usd=base,
                    freight_terms=freight_terms,
                    warranty_duration_months=int(bid["warranty_months"]["value"]),
                    stated_lead_time_weeks=int(bid["lead_time_weeks"]["most_likely"]),
                    scope_adjustments=adjustments,
                    unpriced_spec_gaps=gaps,
                    adjusted_total_usd=adjusted_total,
                    variance_vs_budget_usd=adjusted_total - budget,
                    is_within_budget=adjusted_total <= budget,
                    raw_quote_citation=bid_fact_cite(project, bid, price_src, section_code="Commercial Summary", table_row_col="Price"),
                )
            )

        lowest_raw = min(records, key=lambda r: r.base_equipment_price_usd)
        levelable = [r for r in records if not r.unpriced_spec_gaps]
        best_value_name = (
            min(levelable, key=lambda r: r.adjusted_total_usd).vendor_name
            if levelable
            else "NONE: every bid has spec gaps it does not price"
        )

        parts = [f"Evaluated {len(records)} proposals against a {_money(budget)} budget."]
        for r in sorted(records, key=lambda x: x.adjusted_total_usd):
            adds = sum(a.amount_usd for a in r.scope_adjustments)
            line = f"{r.vendor_name}: base {_money(r.base_equipment_price_usd)}"
            line += f" + {_money(adds)} of required options = {_money(r.adjusted_total_usd)}" if adds else " (no additions)"
            line += f", {'within' if r.is_within_budget else 'over'} budget by {_money(abs(r.variance_vs_budget_usd))}."
            if r.unpriced_spec_gaps:
                line += f" {len(r.unpriced_spec_gaps)} spec gap(s) not priced by the bid, so this total is understated."
            parts.append(line)
        parts.append(
            f"Lowest raw price: {lowest_raw.vendor_name}. "
            + (f"Lowest adjusted total with no unpriced gaps: {best_value_name}." if levelable
               else "No bid can be leveled to the specification as submitted.")
        )

        gap_count = sum(1 for r in records if r.unpriced_spec_gaps)
        cites = [r.raw_quote_citation for r in records] + [a.citation for r in records for a in r.scope_adjustments if a.citation]
        confidence = from_signals(citations=cites, found=len(records) - gap_count, required=len(records), issues=gap_count, items=len(records))

        return BidLevelingOutput(
            package_name=package["name"],
            csi_code=package["csi_code"],
            allocated_budget_usd=budget,
            bids_evaluated_count=len(records),
            normalized_bids=records,
            lowest_cost_vendor=lowest_raw.vendor_name,
            best_value_vendor=best_value_name,
            procurement_summary=" ".join(parts),
            specialist_confidence=confidence.composite_score,
            confidence_breakdown=confidence,
        )
