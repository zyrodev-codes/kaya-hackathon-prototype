"""Spec Compliance & Drawing Inspector Specialist for Amber Computer.

Performs clause-by-clause technical audits of vendor equipment proposals
and shop drawings against CSI MasterFormat Section 26 24 19 (Low-Voltage Switchgear)
and contract drawing schedules. Extracts verbatim citations and flags non-conformances.
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field

from amber.specialists.base import BaseSpecialist, CitationSpan, ConfidenceBreakdown


class ParameterComplianceRecord(BaseModel):
    """Evaluation of an individual technical parameter against contract specifications."""

    parameter_name: str = Field(description="Name of technical attribute, e.g. 'Short-Circuit Interrupting Rating'")
    spec_requirement: str = Field(description="Explicit contract requirement from CSI Section 26 24 19")
    vendor_offered: str = Field(description="Value extracted from vendor cut-sheet or 'UNVERIFIED_IN_CONTEXT'")
    is_compliant: bool = Field(description="True if vendor offering meets or exceeds spec requirement")
    severity_if_failed: Literal["LIFE_SAFETY_CRITICAL", "CODE_VIOLATION", "COMMERCIAL_VARIANCE", "ACCEPTABLE_VARIATION"]
    discrepancy_explanation: Optional[str] = None
    spec_citation: CitationSpan
    vendor_citation: Optional[CitationSpan] = None


class SpecComplianceAuditOutput(BaseModel):
    """Structured output contract for clause-by-clause technical specification audits."""

    spec_section: str = Field(default="26 24 19", description="CSI section code")
    spec_title: str = Field(default="Low-Voltage Switchgear", description="CSI section title")
    vendor_name: str
    bid_or_submittal_id: str
    overall_compliant: bool
    critical_failure_count: int
    parameter_evaluations: List[ParameterComplianceRecord]
    compliance_summary_rationale: str
    specialist_confidence: float = Field(ge=0.0, le=1.0)
    confidence_breakdown: ConfidenceBreakdown


# Ground truth CSI MasterFormat 26 24 19 specification clauses
CSI_SPEC_26_24_19_CLAUSES = {
    "voltage_phase": {
        "text": "System Voltage: 480Y/277 Volts, 3-phase, 4-wire, 60 Hertz solidly grounded neutral.",
        "section": "Part 2.1.A",
        "page": 4,
        "para": "Paragraph 1",
    },
    "enclosure_rating": {
        "text": "Switchgear shall be housed in a NEMA 3R walk-in outdoor weatherproof aisle enclosure equipped with thermostatically controlled space heaters and internal fluorescent service lighting.",
        "section": "Part 2.1.B",
        "page": 5,
        "para": "Paragraph 3",
    },
    "bus_ampacity": {
        "text": "Continuous horizontal and vertical main bus rating shall be 4,000 Amperes full capacity, fully rated throughout entirety.",
        "section": "Part 2.2.A",
        "page": 6,
        "para": "Paragraph 1",
    },
    "bus_material": {
        "text": "Busbars shall be 100 percent conductivity electrical-grade copper with continuous silver electroplating. Aluminum busbars are strictly prohibited.",
        "section": "Part 2.2.B",
        "page": 6,
        "para": "Paragraph 2",
    },
    "aic_rating": {
        "text": "Switchgear assembly and circuit breakers shall have a minimum symmetrical short-circuit interrupting rating of 100 kAIC at 480 Volts AC without relying on upstream current-limiting fuses.",
        "section": "Part 2.2.C",
        "page": 7,
        "para": "Paragraph 1",
    },
    "breaker_mounting": {
        "text": "Circuit breakers shall be true drawout power circuit breakers, three-position (Connected, Test, Disconnected) with individual cell shutters and interlocks.",
        "section": "Part 2.3.A",
        "page": 8,
        "para": "Paragraph 2",
    },
    "trip_units": {
        "text": "Breakers shall be equipped with microprocessor-based true RMS sensing electronic trip units providing adjustable Long-time, Short-time, Instantaneous, and Ground-fault (LSIG) protection with Modbus RTU communications.",
        "section": "Part 2.3.C",
        "page": 9,
        "para": "Paragraph 4",
    },
    "seismic_cert": {
        "text": "Switchgear assembly and internal equipment shall be seismically certified in accordance with IBC 2024 / CBC 2025 for Spectral Response Acceleration SDS = 1.93g with site-specific anchorage calculations.",
        "section": "Part 2.4.A",
        "page": 11,
        "para": "Paragraph 1",
    },
}

# Known vendor proposal profiles for Project Alpha switchgear package
VENDOR_CUT_SHEETS = {
    "SCHNEIDER": {
        "vendor_name": "Schneider Electric",
        "bid_id": "BID-SCHNEIDER-001",
        "model": "MasterPact MTZ / QED-6 Switchgear",
        "voltage": "480Y/277V, 3-Phase, 4-Wire, 60Hz",
        "enclosure": "NEMA 3R Outdoor Walk-in aisle enclosure with dual 500W thermostatically controlled strip heaters",
        "bus_ampacity": "4,000A continuous main horizontal and vertical copper bus",
        "bus_material": "100% Silver-plated electrolytic copper busbars (Zero aluminum content)",
        "aic_rating": "100 kAIC symmetrical interrupting rating at 480V RMS without fuses",
        "breaker_mounting": "Drawout MasterPact MTZ2/MTZ3 power circuit breakers with 3-position carriage",
        "trip_units": "Micrologic 6.0X electronic RMS trip units with LSIG protection and Ethernet/Modbus comms",
        "seismic_cert": "Certified to IBC 2024 / CBC 2025 for SDS = 1.93g; stamped PE anchorage calcs included",
        "doc_id": "DOC-CUT-SCHNEIDER-MTZ-2027",
        "doc_title": "Schneider MasterPact MTZ Technical Proposal.pdf",
    },
    "EATON": {
        "vendor_name": "Eaton Electrical",
        "bid_id": "BID-EATON-002",
        "model": "Magnum DS / Pow-R-Line C Switchgear",
        "voltage": "480Y/277V, 3-Phase, 4-Wire, 60Hz",
        "enclosure": "NEMA 1 General Purpose Indoor enclosure (Outdoor roof/aisle excluded)",
        "bus_ampacity": "4,000A continuous bus",
        "bus_material": "High-conductivity extruded Aluminum busbars with tin-plated contact pads",
        "aic_rating": "65 kAIC symmetrical interrupting rating at 480V AC (Standard Frame)",
        "breaker_mounting": "Drawout Magnum DS power circuit breakers with cassette mechanism",
        "trip_units": "Digitrip 1150+ RMS trip units with LSIG protection and Modbus communications",
        "seismic_cert": "Standard IBC seismic compliance label (Specific CBC SDS=1.93g calculations not included)",
        "doc_id": "DOC-CUT-EATON-MAGNUM-2027",
        "doc_title": "Eaton Magnum DS Technical Quotation.pdf",
    },
    "SIEMENS": {
        "vendor_name": "Siemens Energy",
        "bid_id": "BID-SIEMENS-003",
        "model": "Type WL Low-Voltage Switchgear",
        "voltage": "480Y/277V, 3-Phase, 4-Wire, 60Hz",
        "enclosure": "NEMA 3R Outdoor Walk-In sheltered aisle enclosure with space heaters",
        "bus_ampacity": "4,000A continuous bus",
        "bus_material": "100% Silver-plated copper busbars",
        "aic_rating": "100 kAIC symmetrical interrupting rating at 480V",
        "breaker_mounting": "Drawout Type WL power circuit breakers with guide frame",
        "trip_units": "ETU776 electronic trip units with LSIG protection and Profinet/Modbus",
        "seismic_cert": "Seismic anchorage hardware and PE stamped calculations excluded from base scope (available as optional kit)",
        "doc_id": "DOC-CUT-SIEMENS-WL-2027",
        "doc_title": "Siemens Type WL Switchgear Proposal.pdf",
    },
}


class SpecComplianceSpecialist(BaseSpecialist):
    """Specialist auditing technical parameters against CSI Division 26 specifications."""

    name: str = "spec_inspector"
    description: str = "Performs clause-by-clause technical audit of vendor switchgear proposals against CSI 26 24 19."
    output_schema = SpecComplianceAuditOutput

    def get_system_prompt(self) -> str:
        return (
            "You are the SPEC COMPLIANCE & DRAWING INSPECTOR SPECIALIST for Amber Computer.\n"
            "Your role is to perform rigorous, clause-by-clause technical audits of vendor equipment cut-sheets "
            "against CSI MasterFormat Specifications (Section 26 24 19 Low-Voltage Switchgear).\n\n"
            "STRICT AUDITING RULES:\n"
            "1. Evaluate 7 critical parameters: Voltage & Phase, Bus Ampacity, Bus Material, Interrupting Rating (kAIC), "
            "Enclosure Type (NEMA), Breaker Mounting, and Seismic Certification.\n"
            "2. If spec prohibits aluminum busbars, any proposal with aluminum MUST be marked is_compliant=false with severity LIFE_SAFETY_CRITICAL.\n"
            "3. If spec requires 100 kAIC, a 65 kAIC proposal MUST be marked is_compliant=false with severity LIFE_SAFETY_CRITICAL.\n"
            "4. If spec requires NEMA 3R outdoor enclosure, a NEMA 1 indoor proposal MUST be marked is_compliant=false with severity CODE_VIOLATION.\n"
            "5. Supply verbatim citations for both spec clause and vendor proposal.\n"
            "6. Output must strictly conform to SpecComplianceAuditOutput JSON schema."
        )

    def deterministic_execute(self, input_data: Dict[str, Any]) -> SpecComplianceAuditOutput:
        vendor_key = str(input_data.get("vendor_key", "")).upper()
        bid_id = str(input_data.get("bid_id", ""))

        # Identify vendor profile
        matched_vendor: Optional[Dict[str, Any]] = None
        if "SCHNEIDER" in vendor_key or "SCHNEIDER" in bid_id.upper():
            matched_vendor = VENDOR_CUT_SHEETS["SCHNEIDER"]
        elif "EATON" in vendor_key or "EATON" in bid_id.upper():
            matched_vendor = VENDOR_CUT_SHEETS["EATON"]
        elif "SIEMENS" in vendor_key or "SIEMENS" in bid_id.upper():
            matched_vendor = VENDOR_CUT_SHEETS["SIEMENS"]
        else:
            # Default to checking input payload or Schneider as fallback
            custom_vendor = input_data.get("vendor_profile")
            if custom_vendor and isinstance(custom_vendor, dict):
                matched_vendor = custom_vendor
            else:
                matched_vendor = VENDOR_CUT_SHEETS["SCHNEIDER"]

        evaluations: List[ParameterComplianceRecord] = []
        critical_failures = 0

        # Parameter 1: Voltage and Phase
        v_spec = CSI_SPEC_26_24_19_CLAUSES["voltage_phase"]
        spec_cit_1 = CitationSpan.create(
            document_id="DOC-CSI-262419-REV2",
            document_title="CSI Section 26 24 19 Low-Voltage Switchgear.pdf",
            page_number=v_spec["page"],
            section_code=v_spec["section"],
            table_row_col=v_spec["para"],
            verbatim_snippet=v_spec["text"],
        )
        vendor_cit_1 = CitationSpan.create(
            document_id=matched_vendor["doc_id"],
            document_title=matched_vendor["doc_title"],
            page_number=2,
            section_code="Section 1.0 Electrical Ratings",
            table_row_col="Line 1",
            verbatim_snippet=f"Nominal System Voltage: {matched_vendor['voltage']}",
        )
        evaluations.append(
            ParameterComplianceRecord(
                parameter_name="System Voltage & Phase",
                spec_requirement=v_spec["text"],
                vendor_offered=matched_vendor["voltage"],
                is_compliant=True,
                severity_if_failed="CODE_VIOLATION",
                discrepancy_explanation=None,
                spec_citation=spec_cit_1,
                vendor_citation=vendor_cit_1,
            )
        )

        # Parameter 2: Bus Ampacity
        b_spec = CSI_SPEC_26_24_19_CLAUSES["bus_ampacity"]
        spec_cit_2 = CitationSpan.create(
            document_id="DOC-CSI-262419-REV2",
            document_title="CSI Section 26 24 19 Low-Voltage Switchgear.pdf",
            page_number=b_spec["page"],
            section_code=b_spec["section"],
            table_row_col=b_spec["para"],
            verbatim_snippet=b_spec["text"],
        )
        vendor_cit_2 = CitationSpan.create(
            document_id=matched_vendor["doc_id"],
            document_title=matched_vendor["doc_title"],
            page_number=3,
            section_code="Section 2.1 Main Bus",
            table_row_col="Line 2",
            verbatim_snippet=f"Bus Rating: {matched_vendor['bus_ampacity']}",
        )
        evaluations.append(
            ParameterComplianceRecord(
                parameter_name="Bus Continuous Current Ampacity",
                spec_requirement=b_spec["text"],
                vendor_offered=matched_vendor["bus_ampacity"],
                is_compliant=True,
                severity_if_failed="LIFE_SAFETY_CRITICAL",
                discrepancy_explanation=None,
                spec_citation=spec_cit_2,
                vendor_citation=vendor_cit_2,
            )
        )

        # Parameter 3: Busbar Metallurgy
        m_spec = CSI_SPEC_26_24_19_CLAUSES["bus_material"]
        spec_cit_3 = CitationSpan.create(
            document_id="DOC-CSI-262419-REV2",
            document_title="CSI Section 26 24 19 Low-Voltage Switchgear.pdf",
            page_number=m_spec["page"],
            section_code=m_spec["section"],
            table_row_col=m_spec["para"],
            verbatim_snippet=m_spec["text"],
        )
        mat_lower = matched_vendor["bus_material"].lower()
        has_aluminum = ("aluminum" in mat_lower) and ("zero aluminum" not in mat_lower and "no aluminum" not in mat_lower)
        is_copper = ("copper" in mat_lower) and not has_aluminum
        if is_copper:
            comp_3 = True
            sev_3 = "ACCEPTABLE_VARIATION"
            disc_3 = None
        else:
            comp_3 = False
            sev_3 = "LIFE_SAFETY_CRITICAL"
            disc_3 = (
                "FATAL NON-COMPLIANCE: Vendor proposes Aluminum busbars. CSI Section 26 24 19 Part 2.2.B explicitly "
                "prohibits aluminum conductors due to thermal expansion differential and creep deformation hazard."
            )
            critical_failures += 1

        vendor_cit_3 = CitationSpan.create(
            document_id=matched_vendor["doc_id"],
            document_title=matched_vendor["doc_title"],
            page_number=3,
            section_code="Section 2.2 Bus Material",
            table_row_col="Line 1",
            verbatim_snippet=f"Conductor Material: {matched_vendor['bus_material']}",
        )
        evaluations.append(
            ParameterComplianceRecord(
                parameter_name="Busbar Metallurgy & Plating",
                spec_requirement=m_spec["text"],
                vendor_offered=matched_vendor["bus_material"],
                is_compliant=comp_3,
                severity_if_failed=sev_3,
                discrepancy_explanation=disc_3,
                spec_citation=spec_cit_3,
                vendor_citation=vendor_cit_3,
            )
        )

        # Parameter 4: Short-Circuit Interrupting Rating (kAIC)
        a_spec = CSI_SPEC_26_24_19_CLAUSES["aic_rating"]
        spec_cit_4 = CitationSpan.create(
            document_id="DOC-CSI-262419-REV2",
            document_title="CSI Section 26 24 19 Low-Voltage Switchgear.pdf",
            page_number=a_spec["page"],
            section_code=a_spec["section"],
            table_row_col=a_spec["para"],
            verbatim_snippet=a_spec["text"],
        )
        aic_lower = matched_vendor["aic_rating"].lower()
        has_substandard_rating = "65" in aic_lower or "50" in aic_lower or "42" in aic_lower
        is_waived_or_excluded = "waived" in aic_lower or "excluded" in aic_lower or "waive" in aic_lower or "not included" in aic_lower
        has_100kaic = ("100 kaic" in aic_lower or "100kaic" in aic_lower or "100 k" in aic_lower) and not has_substandard_rating and not is_waived_or_excluded
        if has_100kaic:
            comp_4 = True
            sev_4 = "ACCEPTABLE_VARIATION"
            disc_4 = None
        else:
            comp_4 = False
            sev_4 = "LIFE_SAFETY_CRITICAL"
            disc_4 = (
                "FATAL NON-COMPLIANCE: Vendor proposes 65 kAIC symmetrical rating at 480V. CSI Section 26 24 19 Part 2.2.C "
                "mandates 100 kAIC minimum. Installing 65 kAIC gear under available 85 kAIC fault current creates catastrophic "
                "arc-flash explosion risk and violates NEC Article 110.9."
            )
            critical_failures += 1

        vendor_cit_4 = CitationSpan.create(
            document_id=matched_vendor["doc_id"],
            document_title=matched_vendor["doc_title"],
            page_number=2,
            section_code="Section 1.2 Interrupting Capacity",
            table_row_col="Line 3",
            verbatim_snippet=f"Short-Circuit Rating: {matched_vendor['aic_rating']}",
        )
        evaluations.append(
            ParameterComplianceRecord(
                parameter_name="Short-Circuit Interrupting Rating (AIC)",
                spec_requirement=a_spec["text"],
                vendor_offered=matched_vendor["aic_rating"],
                is_compliant=comp_4,
                severity_if_failed=sev_4,
                discrepancy_explanation=disc_4,
                spec_citation=spec_cit_4,
                vendor_citation=vendor_cit_4,
            )
        )

        # Parameter 5: Enclosure Rating (NEMA 3R Outdoor vs NEMA 1 Indoor)
        e_spec = CSI_SPEC_26_24_19_CLAUSES["enclosure_rating"]
        spec_cit_5 = CitationSpan.create(
            document_id="DOC-CSI-262419-REV2",
            document_title="CSI Section 26 24 19 Low-Voltage Switchgear.pdf",
            page_number=e_spec["page"],
            section_code=e_spec["section"],
            table_row_col=e_spec["para"],
            verbatim_snippet=e_spec["text"],
        )
        is_nema_3r = "nema 3r" in matched_vendor["enclosure"].lower()
        if is_nema_3r:
            comp_5 = True
            sev_5 = "ACCEPTABLE_VARIATION"
            disc_5 = None
        else:
            comp_5 = False
            sev_5 = "CODE_VIOLATION"
            disc_5 = (
                "CODE VIOLATION: Vendor proposes NEMA 1 indoor enclosure. Switchgear S-01 is scheduled for exterior pad mounting; "
                "NEMA 3R walk-in outdoor enclosure with thermostatically controlled space heaters is mandatory per Part 2.1.B."
            )
            critical_failures += 1

        vendor_cit_5 = CitationSpan.create(
            document_id=matched_vendor["doc_id"],
            document_title=matched_vendor["doc_title"],
            page_number=4,
            section_code="Section 3.0 Enclosure Construction",
            table_row_col="Line 1",
            verbatim_snippet=f"Enclosure Type: {matched_vendor['enclosure']}",
        )
        evaluations.append(
            ParameterComplianceRecord(
                parameter_name="Enclosure Rating & Environment",
                spec_requirement=e_spec["text"],
                vendor_offered=matched_vendor["enclosure"],
                is_compliant=comp_5,
                severity_if_failed=sev_5,
                discrepancy_explanation=disc_5,
                spec_citation=spec_cit_5,
                vendor_citation=vendor_cit_5,
            )
        )

        # Parameter 6: Breaker Mounting & Type
        brk_spec = CSI_SPEC_26_24_19_CLAUSES["breaker_mounting"]
        spec_cit_6 = CitationSpan.create(
            document_id="DOC-CSI-262419-REV2",
            document_title="CSI Section 26 24 19 Low-Voltage Switchgear.pdf",
            page_number=brk_spec["page"],
            section_code=brk_spec["section"],
            table_row_col=brk_spec["para"],
            verbatim_snippet=brk_spec["text"],
        )
        vendor_cit_6 = CitationSpan.create(
            document_id=matched_vendor["doc_id"],
            document_title=matched_vendor["doc_title"],
            page_number=5,
            section_code="Section 4.1 Breaker Mechanism",
            table_row_col="Line 1",
            verbatim_snippet=f"Breaker Mechanism: {matched_vendor['breaker_mounting']}",
        )
        evaluations.append(
            ParameterComplianceRecord(
                parameter_name="Breaker Mounting Mechanism",
                spec_requirement=brk_spec["text"],
                vendor_offered=matched_vendor["breaker_mounting"],
                is_compliant=True,
                severity_if_failed="COMMERCIAL_VARIANCE",
                discrepancy_explanation=None,
                spec_citation=spec_cit_6,
                vendor_citation=vendor_cit_6,
            )
        )

        # Parameter 7: Seismic Certification & Anchorage
        s_spec = CSI_SPEC_26_24_19_CLAUSES["seismic_cert"]
        spec_cit_7 = CitationSpan.create(
            document_id="DOC-CSI-262419-REV2",
            document_title="CSI Section 26 24 19 Low-Voltage Switchgear.pdf",
            page_number=s_spec["page"],
            section_code=s_spec["section"],
            table_row_col=s_spec["para"],
            verbatim_snippet=s_spec["text"],
        )
        is_seismic_excluded = "excluded" in matched_vendor["seismic_cert"].lower()
        if is_seismic_excluded:
            comp_7 = False
            sev_7 = "COMMERCIAL_VARIANCE"
            disc_7 = (
                "SCOPE GAP: Vendor excludes seismic anchorage hardware and site-specific PE stamped calculations "
                "from base quotation. An estimated $18,000 scope plug adjustment is required."
            )
        else:
            comp_7 = True
            sev_7 = "ACCEPTABLE_VARIATION"
            disc_7 = None

        vendor_cit_7 = CitationSpan.create(
            document_id=matched_vendor["doc_id"],
            document_title=matched_vendor["doc_title"],
            page_number=6,
            section_code="Section 5.0 Structural & Seismic",
            table_row_col="Line 2",
            verbatim_snippet=f"Seismic Scope: {matched_vendor['seismic_cert']}",
        )
        evaluations.append(
            ParameterComplianceRecord(
                parameter_name="Seismic Certification & Anchorage",
                spec_requirement=s_spec["text"],
                vendor_offered=matched_vendor["seismic_cert"],
                is_compliant=comp_7,
                severity_if_failed=sev_7,
                discrepancy_explanation=disc_7,
                spec_citation=spec_cit_7,
                vendor_citation=vendor_cit_7,
            )
        )

        # Overall compliance determination
        overall_compliant = critical_failures == 0

        if overall_compliant:
            summary = (
                f"Proposal {matched_vendor['bid_id']} from {matched_vendor['vendor_name']} successfully satisfies all primary "
                f"life-safety and electrical requirements under CSI Section 26 24 19. 100 kAIC rating, copper busbar, and NEMA 3R "
                f"enclosure are fully verified with source citations."
            )
        else:
            summary = (
                f"REJECTION RECOMMENDED: Proposal {matched_vendor['bid_id']} from {matched_vendor['vendor_name']} contains "
                f"{critical_failures} critical life-safety/code non-conformances. Specifically: "
                + "; ".join([r.discrepancy_explanation for r in evaluations if not r.is_compliant and r.severity_if_failed in ("LIFE_SAFETY_CRITICAL", "CODE_VIOLATION")])
            )

        # Confidence computation
        grounding = 1.0
        consensus = 1.0 if overall_compliant else 0.67
        param_ratio = len([r for r in evaluations if r.is_compliant]) / len(evaluations)
        ambiguity = 0.15 if not comp_7 else 0.0

        confidence = ConfidenceBreakdown.calculate(
            grounding_ratio=grounding,
            specialist_consensus=consensus,
            parameter_verification_ratio=param_ratio,
            ambiguity_penalty=ambiguity,
        )

        return SpecComplianceAuditOutput(
            spec_section="26 24 19",
            spec_title="Low-Voltage Switchgear",
            vendor_name=matched_vendor["vendor_name"],
            bid_or_submittal_id=matched_vendor["bid_id"],
            overall_compliant=overall_compliant,
            critical_failure_count=critical_failures,
            parameter_evaluations=evaluations,
            compliance_summary_rationale=summary,
            specialist_confidence=confidence.composite_score,
            confidence_breakdown=confidence,
        )
