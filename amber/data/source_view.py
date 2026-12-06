"""The place a citation points at, with the text around it.

`source_view` answers the UI's "where does this number come from": the document, the exact place (page / article / row / message), the passage,
and where the quoted words sit inside it so the page can highlight them. Nothing is guessed: the passage is read from the project's own files by
the same `find_source_text` the citation check uses, so a quote that is not there is reported as not found.
"""

from __future__ import annotations

import re
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from amber.data.citations import find_source_text, norm
from amber.data.project_store import ProjectContext, ProjectDataError


def _span(text: str, quote: str) -> Optional[List[int]]:
    """[start, end) of `quote` in `text`, ignoring differences in white space."""
    words = norm(quote).split(" ")
    if not words or not words[0]:
        return None
    m = re.search(r"\s+".join(re.escape(w) for w in words), text, re.IGNORECASE)
    return [m.start(), m.end()] if m else None


def list_documents(project: ProjectContext) -> List[Dict[str, Any]]:
    out = []
    for d in project.documents():
        out.append({"doc_id": d["doc_id"], "type": d.get("type"), "title": d.get("title") or d.get("name") or d["doc_id"],
                    "description": d.get("description", "")})
    return out


def _entry_for(project: ProjectContext, document_id: Optional[str], title: Optional[str]) -> Optional[Dict[str, Any]]:
    docs = project.documents()
    if document_id:
        hit = next((d for d in docs if d["doc_id"] == document_id), None)
        if hit:
            return hit
    if title:
        low = title.lower()
        hit = next((d for d in docs if low in {str(d.get("title", "")).lower(), str(d.get("name", "")).lower(), str(d.get("path", "")).lower().rsplit("/", 1)[-1]}), None)
        if hit:
            return hit
    return None


def _candidates(project: ProjectContext, entry: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Every passage of one document, each with the locator that finds it again."""
    doc = project.document(entry["doc_id"])
    kind = entry.get("type")
    out: List[Dict[str, Any]] = []
    if kind == "spec":
        for part in doc.get("sections", []):
            for art in part.get("articles", []):
                for para in art.get("paragraphs", []):
                    out.append({"locator": f"{art['article_code']}/p{para['paragraph_index']}", "page": art.get("page_number", 1),
                                "label": f"{part.get('part_number', '')} {art['article_code']} {art.get('article_title', '')} (paragraph {para['paragraph_index']})".strip(),
                                "text": para["text"]})
    elif kind == "bid_set":
        for bid in doc.get("bids", []):
            for page in bid.get("proposal_pages", []):
                out.append({"locator": f"{bid['bid_id']}/p{page['page']}", "page": page["page"],
                            "label": f"{bid.get('vendor_name', bid['bid_id'])}, proposal page {page['page']}", "text": page["text"]})
    elif kind == "submittal_log":
        from amber.data.project_store import submittal_row_line
        for row in project.submittal_rows():
            out.append({"locator": row["submittal_id"], "page": 1, "label": f"Submittal log row {row['submittal_id']}", "text": submittal_row_line(row)})
    elif kind == "schedule":
        from amber.data.project_store import activity_line
        for act in project.schedule_doc().get("activities", []):
            out.append({"locator": act["activity_id"], "page": 1, "label": f"Schedule activity {act['activity_id']} {act.get('activity_name', '')}", "text": activity_line(act)})
    elif kind == "mailbox":
        for m in doc.get("initial_inbox", []):
            out.append({"locator": m["message_id"], "page": 1, "label": f"E-mail {m['message_id']} from {m.get('sender_name', '')}", "text": f"{m.get('subject', '')} {m.get('body', '')}"})
        for ev in doc.get("simulated_future_events", []):
            out.append({"locator": ev["event_id"], "page": 1, "label": f"E-mail {ev['event_id']} ({ev.get('event_type', '')})",
                        "text": f"{ev.get('subject', '')} {(ev.get('payload') or {}).get('message_body', '')}"})
    return out


def source_view(project: ProjectContext, *, document_id: Optional[str] = None, title: Optional[str] = None, locator: Optional[str] = None,
                page: Optional[int] = None, quote: Optional[str] = None) -> Dict[str, Any]:
    """The passage a citation points at. With no locator, the quote is searched in the document (all documents when none is named).

    Raises ProjectDataError when nothing can be shown (unknown document, nothing found)."""
    entry = _entry_for(project, document_id, title)
    if entry is None and (document_id or title) and not quote:
        raise ProjectDataError(f"Document '{document_id or title}' is not part of project {project.project_id}")
    entries = [entry] if entry else project.documents()
    passage: Optional[Dict[str, Any]] = None
    chosen: Optional[Dict[str, Any]] = None
    if entry and locator:
        probe = SimpleNamespace(document_id=entry["doc_id"], locator=locator, page_number=page or 1, section_code=None, table_row_col=None)
        found = find_source_text(project, probe)       # type: ignore[arg-type]
        if found.ok:
            chosen = entry
            match = next((c for c in _candidates(project, entry) if c["locator"] == locator), None)
            passage = match or {"locator": locator, "page": page or 1, "label": locator, "text": found.source_text}
        elif not quote:
            raise ProjectDataError(found.reason)
    if passage is None and quote:
        for e in entries:
            for cand in _candidates(project, e):
                if (page is None or cand["page"] == page or len(entries) > 1) and _span(cand["text"], quote):
                    chosen, passage = e, cand
                    break
            if passage:
                break
    if passage is None or chosen is None:
        raise ProjectDataError("The cited place was not found in the project's documents")
    siblings = [c for c in _candidates(project, chosen) if c["page"] == passage["page"] and c["locator"] != passage["locator"]]
    span = _span(passage["text"], quote) if quote else None
    return {
        "project_id": project.project_id, "document_id": chosen["doc_id"], "document_title": chosen.get("title") or chosen["doc_id"], "type": chosen.get("type"),
        "locator": passage["locator"], "page": passage["page"], "place": passage["label"],
        "text": passage["text"], "quote": quote, "quote_found": span is not None, "quote_span": span,
        "also_on_this_page": [{"locator": s["locator"], "place": s["label"], "text": s["text"]} for s in siblings[:6]],
    }
