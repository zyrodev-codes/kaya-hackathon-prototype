"""Citation verification against the project's own documents (Execution_Plan 3.2).

A citation says: "in document D at locator L (page P) the text reads Q". This module looks D up in the project data, finds the text at L
and checks that Q really is a verbatim part of it (whitespace-normalised, case-sensitive). It does not trust the hash on the citation:
the hash only proves the quote was not edited later, the lookup proves the quote exists.

Locators (one canonical form per document type)
- specification:   "<article>/p<paragraph>"      e.g. "2.2/p1"           (page must be the article's page)
- bid set:         "<bid id>/p<page>"            e.g. "BID-NPS-2027-01/p2"
- submittal log:   "<submittal id>"              e.g. "SUB-26-001"       (the row as rendered by submittal_row_line)
- schedule:        "<activity id>"               e.g. "ACT-200"          (the activity as rendered by activity_line)
- mailbox:         "<message or event id>"       e.g. "MSG-001"          (subject or body)
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Dict, List, Optional

if TYPE_CHECKING:  # pragma: no cover
    from amber.data.project_store import ProjectContext
    from amber.specialists.base import CitationSpan


def norm(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text)).strip()


def spec_locator(article_code: str, paragraph_index: int) -> str:
    return f"{article_code}/p{paragraph_index}"


def bid_locator(bid_id: str, page: int) -> str:
    return f"{bid_id}/p{page}"


@dataclass
class Verification:
    ok: bool
    reason: str = ""
    source_text: str = ""

    def __bool__(self) -> bool:
        return self.ok


def _fail(reason: str) -> Verification:
    return Verification(False, reason)


def _legacy_spec_locator(c: "CitationSpan") -> Optional[str]:
    """Citations stored before locators existed carry 'Part 2, Article 2.2' and 'Paragraph 1'."""
    art = re.search(r"(\d+\.\d+)", c.section_code or "")
    para = re.search(r"(\d+)", c.table_row_col or "")
    return spec_locator(art.group(1), int(para.group(1))) if art and para else None


def find_source_text(project: "ProjectContext", c: "CitationSpan") -> Verification:
    """Locate the text a citation points at. `ok` is True when something was found there (not yet whether the quote matches)."""
    entry = _document_entry(project, c.document_id)
    if entry is None:
        return _fail(f"document '{c.document_id}' is not part of project {project.project_id}")
    dtype = entry["type"]
    loc = (c.locator or "").strip()

    if dtype == "spec":
        loc = loc or _legacy_spec_locator(c) or ""
        m = re.fullmatch(r"(\d+(?:\.\d+)*)/p(\d+)", loc)
        if not m:
            return _fail(f"specification citation needs a locator like '2.2/p1', got '{loc}'")
        spec = project.document(entry["doc_id"])
        for part in spec.get("sections", []):
            for art in part.get("articles", []):
                if art["article_code"] == m.group(1):
                    if art.get("page_number") != c.page_number:
                        return _fail(f"article {m.group(1)} is on page {art.get('page_number')}, not page {c.page_number}")
                    para = next((p for p in art.get("paragraphs", []) if p["paragraph_index"] == int(m.group(2))), None)
                    if para is None:
                        return _fail(f"article {m.group(1)} has no paragraph {m.group(2)}")
                    return Verification(True, "", para["text"])
        return _fail(f"specification has no article {m.group(1)}")

    if dtype == "bid_set":
        bids = project.document(entry["doc_id"]).get("bids", [])
        bid = None
        if loc:
            bid_id, _, _ = loc.partition("/")
            bid = next((b for b in bids if b["bid_id"] == bid_id), None)
        if bid is None:
            bid = next((b for b in bids if b.get("doc_id") == c.document_id), None)
        if bid is None:
            return _fail(f"no bid matches locator '{loc}' / document '{c.document_id}'")
        page = next((p for p in bid.get("proposal_pages", []) if p["page"] == c.page_number), None)
        if page is None:
            return _fail(f"bid {bid['bid_id']} has no page {c.page_number}")
        return Verification(True, "", page["text"])

    if dtype == "submittal_log":
        from amber.data.project_store import submittal_row_line

        row = next((r for r in project.submittal_rows() if r["submittal_id"] == loc), None)
        return Verification(True, "", submittal_row_line(row)) if row else _fail(f"no submittal '{loc}' in the log")

    if dtype == "schedule":
        from amber.data.project_store import activity_line

        act = next((a for a in project.schedule_doc().get("activities", []) if a["activity_id"] == loc), None)
        return Verification(True, "", activity_line(act)) if act else _fail(f"no schedule activity '{loc}'")

    if dtype == "mailbox":
        box = project.document(entry["doc_id"])
        for m in box.get("initial_inbox", []):
            if m["message_id"] == loc:
                return Verification(True, "", f"{m.get('subject', '')} {m.get('body', '')}")
        for ev in box.get("simulated_future_events", []):
            if ev["event_id"] == loc:
                return Verification(True, "", f"{ev.get('subject', '')} {(ev.get('payload') or {}).get('message_body', '')}")
        return _fail(f"no mailbox message '{loc}'")

    return _fail(f"documents of type '{dtype}' cannot be cited")


def verify_citation(project: "ProjectContext", c: "CitationSpan") -> Verification:
    quote = norm(c.verbatim_snippet)
    if not quote:
        return _fail("the quote is empty")
    found = find_source_text(project, c)
    if not found.ok:
        return found
    if quote not in norm(found.source_text):
        return Verification(False, f"the quote is not in {c.document_id} at {c.locator or c.section_code or 'that place'}", found.source_text)
    from amber.specialists.base import CitationSpan

    if c.snippet_hash and c.snippet_hash != CitationSpan.hash_of(c.verbatim_snippet):
        return Verification(False, "the stored hash does not match the quote (the quote was changed after it was recorded)", found.source_text)
    return Verification(True, "", found.source_text)


def _document_entry(project: "ProjectContext", doc_id: str) -> Optional[Dict[str, Any]]:
    """The manifest entry for a document id. A bid's own document id (a PDF of one vendor's proposal) resolves to the bid set."""
    for d in project.documents():
        if d["doc_id"] == doc_id:
            return d
    for d in project.documents_of_type("bid_set"):
        if any(b.get("doc_id") == doc_id for b in project.document(d["doc_id"]).get("bids", [])):
            return d
    return None


def bid_fact_cite(project: "ProjectContext", bid: Dict[str, Any], src: Dict[str, Any], *, section_code: Optional[str] = None,
                  table_row_col: Optional[str] = None) -> "CitationSpan":
    """Citation for a fact of a bid. The source is the proposal page (`page`, `quote`), unless the fact was recorded from a vendor's e-mail (4.1/4.2):
    then `source` also carries `doc_id` and `locator` of the mailbox message and the citation points there."""
    return cite(project, src.get("doc_id") or bid["doc_id"], src["quote"], locator=src.get("locator") or bid_locator(bid["bid_id"], src["page"]),
                page=src["page"], section_code=src.get("section_code") or section_code or f"Page {src['page']}", table_row_col=table_row_col,
                title=src.get("title") or bid.get("doc_title"))


def cite(project: "ProjectContext", document_id: str, quote: str, *, locator: str, page: int = 1, section_code: Optional[str] = None,
         table_row_col: Optional[str] = None, title: Optional[str] = None) -> "CitationSpan":
    """Build a citation AND verify it against the project data. The result's `verified` says whether the quote was found."""
    from amber.specialists.base import CitationSpan

    entry = _document_entry(project, document_id)
    span = CitationSpan.create(document_id=document_id, document_title=title or (entry or {}).get("title", document_id), page_number=page,
                               verbatim_snippet=quote, section_code=section_code, table_row_col=table_row_col, locator=locator)
    return mark(project, span)


def mark(project: "ProjectContext", span: "CitationSpan") -> "CitationSpan":
    result = verify_citation(project, span)
    return span.model_copy(update={"verified": result.ok, "verification_note": None if result.ok else result.reason})


def verify_all(project: "ProjectContext", spans: List["CitationSpan"]) -> List["CitationSpan"]:
    return [mark(project, s) for s in spans]
