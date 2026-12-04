"""Spec Compliance & Drawing Inspector Specialist for Amber Computer.

Performs clause-by-clause technical audits of a vendor bid against the project specification.
Every requirement and every bid value is read from the project folder (``data/projects/<id>/``);
nothing about vendors, products or clauses lives in this file. Each finding carries a verbatim citation
that is checked against the source text before it is reported.
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field

from amber.data.citations import bid_locator, spec_locator
from amber.data.project_store import ProjectContext, ProjectDataError
from amber.specialists.base import BaseSpecialist, CitationSpan, ConfidenceBreakdown
from amber.specialists.bid_reader import BidReadingMixin
from amber.specialists.confidence import from_signals
from amber.specialists.requirements import evaluate_requirement


class ParameterComplianceRecord(BaseModel):
    """Evaluation of an individual technical parameter against contract specifications."""

    parameter_name: str = Field(description="Name of technical attribute, e.g. 'Short-Circuit Interrupting Rating'")
    spec_requirement: str = Field(description="Explicit contract requirement quoted from the specification")
    vendor_offered: str = Field(description="Value stated in the bid, or 'UNVERIFIED_IN_CONTEXT'")
    is_compliant: bool = Field(description="True if the bid meets or exceeds the requirement")
    severity_if_failed: Literal["LIFE_SAFETY_CRITICAL", "CODE_VIOLATION", "COMMERCIAL_VARIANCE", "ACCEPTABLE_VARIATION"]
    discrepancy_explanation: Optional[str] = None
    spec_citation: CitationSpan
    vendor_citation: Optional[CitationSpan] = None


class SpecComplianceAuditOutput(BaseModel):
    """Structured output contract for clause-by-clause technical specification audits."""

    spec_section: str = Field(description="CSI section code")
    spec_title: str = Field(description="CSI section title")
    vendor_name: str
    bid_or_submittal_id: str
    overall_compliant: bool
    critical_failure_count: int
    unverified_parameter_count: int = 0
    parameter_evaluations: List[ParameterComplianceRecord]
    compliance_summary_rationale: str
    specialist_confidence: float = Field(ge=0.0, le=1.0)
    confidence_breakdown: ConfidenceBreakdown


class SpecComplianceSpecialist(BidReadingMixin, BaseSpecialist):
    """Specialist auditing a bid's technical parameters against the project specification."""

    name: str = "spec_inspector"
    description: str = "Performs clause-by-clause technical audit of a vendor bid against the project specification."
    output_schema = SpecComplianceAuditOutput
    llm_enabled = True  # LLM mode: the model reads the proposal pages, every quote is verified, code compares (bid_reader.py)

    def __init__(self, force_offline: bool = False, project: Optional[ProjectContext] = None, llm_client: Optional[Any] = None):
        super().__init__(force_offline=force_offline, llm_client=llm_client)
        self._project = project

    def _ctx(self, input_data: Dict[str, Any]) -> ProjectContext:
        if self._project is not None:
            return self._project
        return ProjectContext.load(input_data.get("project_id"))

    def get_system_prompt(self) -> str:
        return (
            "You are the SPEC COMPLIANCE & DRAWING INSPECTOR SPECIALIST for Amber Computer.\n"
            "Your role is to perform rigorous, clause-by-clause technical audits of a vendor bid against the project "
            "specification requirements supplied in the context.\n\n"
            "STRICT AUDITING RULES:\n"
            "1. Evaluate every requirement given in the context; compare numbers as numbers.\n"
            "2. A requirement the bid does not state is UNVERIFIED, never compliant.\n"
            "3. Supply verbatim citations for both the spec clause and the vendor proposal.\n"
            "4. Never invent values, vendors or products that are not in the context.\n"
            "5. Output must strictly conform to SpecComplianceAuditOutput JSON schema."
        )

    def deterministic_execute(self, input_data: Dict[str, Any]) -> SpecComplianceAuditOutput:
        project = self._ctx(input_data)
        package = project.get_package(input_data.get("package_id"))
        ref = input_data.get("bid_id") or input_data.get("vendor_name") or input_data.get("vendor_key")
        if not ref:
            raise ProjectDataError("spec_inspector needs 'bid_id' (or 'vendor_name') to know which bid to audit.")
        bid = project.get_bid(package, str(ref))

        spec = project.spec(package)
        spec_entry = project.document_entry(package["spec_doc_id"])
        requirements = project.requirements(package)
        bid = self._bid_view(project, package, bid, requirements)  # the structured bid, or what the LLM read and verified

        evaluations: List[ParameterComplianceRecord] = []
        critical_failures = 0
        unverified = 0

        for req in requirements:
            result = evaluate_requirement(req, bid)
            spec_text = ProjectContext.spec_paragraph_text(spec, req["article_code"], req["paragraph_index"])
            spec_cit = project.cite(
                spec_entry["doc_id"], req["quote"], locator=spec_locator(req["article_code"], req["paragraph_index"]), page=req["page_number"],
                section_code=f"Part {req['part']}, Article {req['article_code']}", table_row_col=f"Paragraph {req['paragraph_index']}",
                title=spec_entry["title"],
            )

            vendor_cit: Optional[CitationSpan] = None
            entry = bid.get("parameters", {}).get(req["parameter_key"]) or bid.get(req["parameter_key"])
            if isinstance(entry, dict) and entry.get("source"):
                src = entry["source"]
                vendor_cit = project.cite(
                    bid["doc_id"], src["quote"], locator=bid_locator(bid["bid_id"], src["page"]), page=src["page"],
                    section_code=f"Page {src['page']}", table_row_col=req["label"], title=bid["doc_title"],
                )

            explanation = result.reason
            if not result.is_compliant:
                option = next(
                    (o for o in bid.get("exclusions_and_options", []) if o["parameter_key"] == req["parameter_key"]),
                    None,
                )
                if option:
                    explanation = (explanation or "") + (
                        f" The bid lists this as a separately priced option (+${option['add_price_usd']:,.2f}), "
                        f"not included in the base price."
                    )
                if result.status == "UNVERIFIED":
                    unverified += 1
                elif req["severity_if_failed"] in ("LIFE_SAFETY_CRITICAL", "CODE_VIOLATION"):
                    critical_failures += 1

            evaluations.append(
                ParameterComplianceRecord(
                    parameter_name=req["label"],
                    spec_requirement=req["quote"],
                    vendor_offered=result.offered_display,
                    is_compliant=result.is_compliant,
                    severity_if_failed=req["severity_if_failed"],
                    discrepancy_explanation=explanation,
                    spec_citation=spec_cit,
                    vendor_citation=vendor_cit,
                )
            )

        failed = [e for e in evaluations if not e.is_compliant]
        blocking = [e for e in failed if e.severity_if_failed in ("LIFE_SAFETY_CRITICAL", "CODE_VIOLATION")]
        # Commercial gaps (e.g. a priced option) do not make a bid non-compliant; life-safety/code failures
        # and unverifiable requirements do.
        overall_compliant = not blocking and unverified == 0

        if not failed:
            summary = (
                f"Bid {bid['bid_id']} from {bid['vendor_name']} meets all {len(evaluations)} requirements checked "
                f"in {spec_entry['title']}; every finding carries a verbatim source quote."
            )
        elif blocking:
            summary = (
                f"REJECTION RECOMMENDED: bid {bid['bid_id']} from {bid['vendor_name']} has {len(blocking)} life-safety/code "
                f"non-conformance(s) out of {len(evaluations)} requirements checked. "
                + " ".join(e.discrepancy_explanation or "" for e in blocking)
            )
        else:
            summary = (
                f"Bid {bid['bid_id']} from {bid['vendor_name']} has {len(failed)} commercial or unverified gap(s) "
                f"out of {len(evaluations)} requirements checked and no life-safety or code non-conformance"
                + (f", but {unverified} requirement(s) could not be verified from the bid. " if unverified else ". ")
                + " ".join(e.discrepancy_explanation or "" for e in failed)
            )

        cites = [e.spec_citation for e in evaluations] + [e.vendor_citation for e in evaluations if e.vendor_citation]
        confidence = from_signals(citations=cites, found=len(evaluations) - unverified, required=len(evaluations), issues=unverified, items=len(evaluations))

        return SpecComplianceAuditOutput(
            spec_section=package["csi_code"],
            spec_title=package["name"],
            vendor_name=bid["vendor_name"],
            bid_or_submittal_id=bid["bid_id"],
            overall_compliant=overall_compliant,
            critical_failure_count=critical_failures,
            unverified_parameter_count=unverified,
            parameter_evaluations=evaluations,
            compliance_summary_rationale=summary,
            specialist_confidence=confidence.composite_score,
            confidence_breakdown=confidence,
        )
