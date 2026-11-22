"""Vertical Domain Specialists for Amber Computer.

Includes:
- BaseSpecialist: Core foundation, LLM routing, deterministic expert logic, citation spans, confidence metrics.
- SubmittalTrackerSpecialist: Submittal register audits, delinquent item detection, mailbox correlation, transmittal drafts.
- SpecComplianceSpecialist: Technical parameter audit against CSI Division 26, verbatim citations, compliance matrices.
- BidLevelingSpecialist: Multi-vendor leveling to FOB Jobsite, scope gap quantification, commercial value scoring.
- ScheduleForecasterSpecialist: PERT 3-point lead time modeling, CPM forward/backward passes, negative total float flagging.
"""

from amber.specialists.base import (
    BaseSpecialist,
    CitationSpan,
    ConfidenceBreakdown,
    SpecialistExecutionRecord,
    ModelMetadata,
)
from amber.specialists.submittal_tracker import (
    SubmittalTrackerSpecialist,
    SubmittalTrackerOutput,
    OverdueSubmittalItem,
    SubmittalChaseTransmittal,
)
from amber.specialists.spec_inspector import (
    SpecComplianceSpecialist,
    SpecComplianceAuditOutput,
    ParameterComplianceRecord,
)
from amber.specialists.bid_analyst import (
    BidLevelingSpecialist,
    BidLevelingOutput,
    NormalizedBidRecord,
    ScopeAdjustment,
)
from amber.specialists.schedule_forecaster import (
    ScheduleForecasterSpecialist,
    ScheduleForecastOutput,
    VendorScheduleEvaluation,
    LeadTimeUncertainty,
)

__all__ = [
    "BaseSpecialist",
    "CitationSpan",
    "ConfidenceBreakdown",
    "SpecialistExecutionRecord",
    "ModelMetadata",
    "SubmittalTrackerSpecialist",
    "SubmittalTrackerOutput",
    "OverdueSubmittalItem",
    "SubmittalChaseTransmittal",
    "SpecComplianceSpecialist",
    "SpecComplianceAuditOutput",
    "ParameterComplianceRecord",
    "BidLevelingSpecialist",
    "BidLevelingOutput",
    "NormalizedBidRecord",
    "ScopeAdjustment",
    "ScheduleForecasterSpecialist",
    "ScheduleForecastOutput",
    "VendorScheduleEvaluation",
    "LeadTimeUncertainty",
]
