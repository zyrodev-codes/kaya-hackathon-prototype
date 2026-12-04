"""Tier 1 read tools: look things up in the project files. They change nothing."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from amber.core.cpm_engine import CPMEngine
from amber.data.project_store import ProjectDataError, activity_line, submittal_row_line
from amber.data.citations import bid_fact_cite, spec_locator
from amber.specialists.base import CitationSpan
from amber.specialists.confidence import scored
from amber.tools.registry import EscalationRequest, ToolContext, ToolRegistry, ToolResult, ToolSpec


# ------------------------------------------------------------------------------------------------ find_package
class FindPackageInput(BaseModel):
    query: str = Field(description="What the user called the package, e.g. '480V switchgear' or 'chillers'.")


class FindPackageOutput(BaseModel):
    found: bool
    query: str
    package_id: Optional[str] = None
    package_name: Optional[str] = None
    csi_code: Optional[str] = None
    spec_doc_id: Optional[str] = None
    bid_doc_id: Optional[str] = None
    budget_usd: Optional[float] = None
    required_on_site_date: Optional[str] = None
    target_order_date: Optional[str] = None
    known_packages: List[Dict[str, str]] = Field(default_factory=list)


def find_package(ctx: ToolContext, inp: FindPackageInput) -> ToolResult:
    project = ctx.project
    known = [{"package_id": p["package_id"], "name": p.get("name", "")} for p in project.packages()]
    pkg = project.find_package_in_text(inp.query)
    if pkg is None:
        try:
            pkg = project.get_package(inp.query)
        except ProjectDataError:
            pkg = None
    if pkg is None:
        item = project._missing_item("package", inp.query, "no package name, alias or CSI code matches")
        out = FindPackageOutput(found=False, query=inp.query, known_packages=known)
        return ToolResult(
            output=out.model_dump(),
            summary=f"No package matches '{inp.query}' in {project.project_id}.",
            **scored(found=0, required=1),
            escalate=EscalationRequest(
                escalation_type="MISSING_CONTEXT",
                blocker=f"{item.what}. {item.why}",
                question=f"The project has no '{inp.query}' package. How should I proceed?",
                options=item.suggested_actions,
                evidence=[item.model_dump()],
            ),
        )
    out = FindPackageOutput(
        found=True, query=inp.query, package_id=pkg["package_id"], package_name=pkg.get("name"), csi_code=pkg.get("csi_code"),
        spec_doc_id=pkg.get("spec_doc_id"), bid_doc_id=pkg.get("bid_doc_id"), budget_usd=pkg.get("budget_usd"),
        required_on_site_date=pkg.get("required_on_site_date"), target_order_date=pkg.get("target_order_date"), known_packages=known,
    )
    return ToolResult(output=out.model_dump(), summary=f"Package '{inp.query}' is {pkg['package_id']} ({pkg.get('name')}).", **scored(found=1, required=1))


# ------------------------------------------------------------------------------------------------ read_spec
class ReadSpecInput(BaseModel):
    package_id: str


class SpecRequirementView(BaseModel):
    requirement_id: str
    parameter_name: str
    article_code: str
    page_number: int
    severity_if_failed: str
    quote: str


class ReadSpecOutput(BaseModel):
    package_id: str
    document_id: str
    title: str
    section: str
    requirement_count: int
    requirements: List[SpecRequirementView]


def read_spec(ctx: ToolContext, inp: ReadSpecInput) -> ToolResult:
    project = ctx.project
    pkg = project.get_package(inp.package_id)
    spec = project.spec(pkg)
    entry = project.document_entry(pkg["spec_doc_id"])
    reqs = project.requirements(pkg)
    citations: List[CitationSpan] = []
    views: List[SpecRequirementView] = []
    for r in reqs:
        views.append(SpecRequirementView(
            requirement_id=r["requirement_id"], parameter_name=r["label"], article_code=r["article_code"],
            page_number=r["page_number"], severity_if_failed=r["severity_if_failed"], quote=r["quote"],
        ))
        citations.append(ctx.project.cite(
            entry["doc_id"], r["quote"], locator=spec_locator(r["article_code"], r["paragraph_index"]), page=r["page_number"],
            section_code=r["article_code"], table_row_col=f"Paragraph {r['paragraph_index']}", title=entry["title"],
        ))
    out = ReadSpecOutput(package_id=pkg["package_id"], document_id=entry["doc_id"], title=entry["title"],
                         section=str(spec.get("csi_code", pkg.get("csi_code", ""))), requirement_count=len(views), requirements=views)
    return ToolResult(output=out.model_dump(), summary=f"Read {len(views)} specification requirements from {entry['title']}.",
                      citations=citations, **scored(citations=citations))


# ------------------------------------------------------------------------------------------------ read_bids
class ReadBidsInput(BaseModel):
    package_id: str


class BidView(BaseModel):
    bid_id: str
    vendor_name: str
    base_equipment_price_usd: float
    lead_time_most_likely_weeks: float
    lead_time_range_weeks: List[float]
    freight_terms: str
    warranty_months: float
    exclusions_and_options: List[Dict[str, Any]] = Field(default_factory=list)


class ReadBidsOutput(BaseModel):
    package_id: str
    document_id: str
    bid_count: int
    bids: List[BidView]


def read_bids(ctx: ToolContext, inp: ReadBidsInput) -> ToolResult:
    project = ctx.project
    pkg = project.get_package(inp.package_id)
    entry = project.document_entry(pkg["bid_doc_id"])
    views: List[BidView] = []
    citations: List[CitationSpan] = []
    for b in project.bids(pkg):
        views.append(BidView(
            bid_id=b["bid_id"], vendor_name=b["vendor_name"], base_equipment_price_usd=float(b["base_equipment_price_usd"]["value"]),
            lead_time_most_likely_weeks=float(b["lead_time_weeks"]["most_likely"]),
            lead_time_range_weeks=[float(b["lead_time_weeks"]["optimistic"]), float(b["lead_time_weeks"]["pessimistic"])], freight_terms=str(b["freight_terms"]["value"]),
            warranty_months=float(b["warranty_months"]["value"]), exclusions_and_options=list(b.get("exclusions_and_options", [])),
        ))
        src = b["base_equipment_price_usd"]["source"]
        citations.append(bid_fact_cite(ctx.project, {**b, "doc_id": entry["doc_id"], "doc_title": b.get("doc_title", entry["title"])}, src, section_code=b["bid_id"]))
    out = ReadBidsOutput(package_id=pkg["package_id"], document_id=entry["doc_id"], bid_count=len(views), bids=views)
    return ToolResult(output=out.model_dump(), summary=f"Read {len(views)} bids for {pkg['package_id']}.", citations=citations, **scored(citations=citations))


# ------------------------------------------------------------------------------------------------ read_submittal_log
class ReadSubmittalLogInput(BaseModel):
    review_status: Optional[str] = Field(default=None, description="Only rows with this review status.")


class ReadSubmittalLogOutput(BaseModel):
    document_id: str
    as_of: str
    row_count: int
    edits_applied: int
    rows: List[Dict[str, Any]]


def read_submittal_log(ctx: ToolContext, inp: ReadSubmittalLogInput) -> ToolResult:
    project = ctx.project
    entry = project.submittal_doc_entry()
    rows = project.submittal_rows()
    if inp.review_status:
        rows = [r for r in rows if str(r.get("review_status")) == inp.review_status]
    out = ReadSubmittalLogOutput(document_id=entry["doc_id"], as_of=ctx.today, row_count=len(rows),
                                 edits_applied=len([u for u in project.record_updates if u.get("record_type") == "submittal"]), rows=rows)
    cites = [ctx.project.cite(entry["doc_id"], submittal_row_line(r), locator=str(r["submittal_id"]), page=1,
                              section_code=str(r.get("spec_section")), table_row_col=f"Row {i}", title=entry["title"])
             for i, r in enumerate(rows[:50], start=1)]
    return ToolResult(output=out.model_dump(), summary=f"Read {len(rows)} submittal log rows as of {ctx.today}.", citations=cites, **scored(citations=cites))


# ------------------------------------------------------------------------------------------------ read_schedule
class ReadScheduleInput(BaseModel):
    activity_id: Optional[str] = Field(default=None, description="Only this activity (and its successors).")


class ReadScheduleOutput(BaseModel):
    document_id: str
    activity_count: int
    critical_path: List[str]
    activities: List[Dict[str, Any]]


def read_schedule(ctx: ToolContext, inp: ReadScheduleInput) -> ToolResult:
    project = ctx.project
    entry = project.schedule_doc_entry()
    doc = project.schedule_doc()
    acts = doc.get("activities", [])
    if inp.activity_id:
        acts = [project.activity(inp.activity_id), *project.downstream_activities(inp.activity_id)]
    engine = CPMEngine()
    engine.load_schedule_data(doc)
    critical = list(engine.solve().critical_path)
    out = ReadScheduleOutput(document_id=entry["doc_id"], activity_count=len(acts), critical_path=critical, activities=acts)
    cites = [ctx.project.cite(entry["doc_id"], activity_line(a), locator=a["activity_id"], page=1, section_code=a["activity_id"],
                              title=entry["title"]) for a in acts[:50]]
    return ToolResult(output=out.model_dump(), summary=f"Read {len(acts)} schedule activities; {len(critical)} on the critical path.",
                      citations=cites, **scored(citations=cites))


# ------------------------------------------------------------------------------------------------ read_mailbox
class ReadMailboxInput(BaseModel):
    from_email: Optional[str] = Field(default=None, description="Only messages from this address.")


class ReadMailboxOutput(BaseModel):
    as_of: str
    message_count: int
    messages: List[Dict[str, Any]]


def read_mailbox(ctx: ToolContext, inp: ReadMailboxInput) -> ToolResult:
    msgs = ctx.project.mailbox_messages(ctx.virtual_date)
    if inp.from_email:
        msgs = [m for m in msgs if m["sender_email"].lower() == inp.from_email.lower()]
    entry = ctx.project.documents_of_type("mailbox")[0]
    cites = [ctx.project.cite(entry["doc_id"], m["subject"], locator=m["message_id"], page=1, section_code=m["message_id"], title=entry["title"])
             for m in msgs[:50] if m["subject"]]
    out = ReadMailboxOutput(as_of=ctx.virtual_date, message_count=len(msgs), messages=msgs)
    return ToolResult(output=out.model_dump(), summary=f"{len(msgs)} mailbox message(s) have arrived as of {ctx.today}.", citations=cites, **scored(citations=cites))


def register(registry: ToolRegistry) -> None:
    registry.register(ToolSpec(
        name="find_package", tier=1, group="read", input_model=FindPackageInput, output_model=FindPackageOutput, handler=find_package,
        description="Resolve a package name the user used (for example '480V switchgear') to a package in the project. Use it first for any "
                    "procurement job. Returns the package id, spec/bid document ids, budget and dates, or found=false with the list of packages "
                    "the project does have (the job then asks a human)."))
    registry.register(ToolSpec(
        name="read_spec", tier=1, group="read", input_model=ReadSpecInput, output_model=ReadSpecOutput, handler=read_spec,
        requires=["spec:{package_id}"],
        description="Read the specification requirements for a package with page-level quotes. Use it to see what the contract requires."))
    registry.register(ToolSpec(
        name="read_bids", tier=1, group="read", input_model=ReadBidsInput, output_model=ReadBidsOutput, handler=read_bids,
        requires=["bids:{package_id}"],
        description="Read the vendor bids for a package: price, lead time, freight terms, warranty, exclusions and options, each with its source quote."))
    registry.register(ToolSpec(
        name="read_submittal_log", tier=1, group="read", input_model=ReadSubmittalLogInput, output_model=ReadSubmittalLogOutput,
        handler=read_submittal_log, requires=["submittal_log"],
        description="Read the submittal log rows as of the job's virtual date, including edits the agent has recorded."))
    registry.register(ToolSpec(
        name="read_schedule", tier=1, group="read", input_model=ReadScheduleInput, output_model=ReadScheduleOutput, handler=read_schedule,
        requires=["schedule"], description="Read the CPM schedule activities and the critical path, optionally for one activity and its successors."))
    registry.register(ToolSpec(
        name="read_mailbox", tier=1, group="read", input_model=ReadMailboxInput, output_model=ReadMailboxOutput, handler=read_mailbox,
        requires=["mailbox"], description="Read project mailbox messages that have arrived up to the job's virtual date."))
