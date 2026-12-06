"""Find the passages of the project's documents that answer a question, each with the exact words and where they are.

This is what lets the agent take a job it has no template for ("what do the documents say about seismic bracing?", "which bids mention
prepaid freight?"): it can look in every document type the project has, not only the one a fixed tool was written for.

No model is used. Passages are scored with a small BM25 formula over the words of the question; the quote returned for each passage is
a sentence copied from the document, so `ProjectContext.cite` can verify it against the file like every other citation.
A word of the question that appears nowhere in the project is reported as unmatched, not guessed around: the caller sees what the
documents do not say.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional, Sequence

from amber.data.citations import bid_locator, norm, spec_locator
from amber.data.project_store import ProjectContext, activity_line, submittal_row_line

DOCUMENT_TYPES = ("spec", "bid_set", "submittal_log", "schedule", "mailbox")
MAX_SNIPPET = 400

_STOP = frozenset("""a about above after again all also am an and any are as at be because been before being below between both but by can could did do does
doing down during each few for from further had has have having he her here hers him his how i if in into is it its just me more most my no nor not of off on
once only or other our out over own same she should so some such than that the their theirs them then there these they this those through to too under until
up very was we were what when where which while who whom why will with would you your tell show list find search look say says said mention mentions
documents document project files file mail email message""".split())


# words that fit any construction question and so say nothing about the topic asked
_GENERIC = frozenset("package equipment bid proposal vendor price cost date order project item work system requirement".split())


def _stem(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


# words people use for the same thing in a question and in a document ("price change" / "price update", "bracing" / "anchorage")
_GROUPS = [
    "change update revision revise revised increase adjustment adjust escalation amend amendment",
    "exclude excluded excluding exclusion omit omitted omission",
    "late overdue delinquent delayed delay",
    "price pricing cost amount",
    "anchorage anchor anchoring bracing brace restraint",
    "warranty guarantee",
]
_CANON = {}
for _g in _GROUPS:
    _words = [_stem(w) for w in _g.split()]
    for _w in _words:
        _CANON[_w] = _words[0]


def tokens(text: str) -> List[str]:
    """Lower-case words and numbers; '480V' becomes '480' and 'v', so '480 V' and '480V' meet; words that mean the same share one form."""
    return [_CANON.get(w, w) for w in (_stem(t) for t in re.findall(r"[a-z]+|[0-9]+", str(text).lower()))]


def query_pairs(query: str) -> List[tuple]:
    """(form used for matching, the word the person wrote) for each word of the question that carries meaning."""
    seen: Dict[str, str] = {}
    for raw in re.findall(r"[a-z]+|[0-9]+", str(query).lower()):
        t = _stem(raw)
        c = _CANON.get(t, t)
        if t in _STOP or c in _STOP or len(c) < 2 or c in seen:
            continue
        seen[c] = raw
    return list(seen.items())


def query_terms(query: str) -> List[str]:
    return [c for c, _ in query_pairs(query)]


@dataclass
class Chunk:
    document_id: str
    document_title: str
    document_type: str
    locator: str
    page: int
    section: Optional[str]
    context: str          # where it is, in words: "Article 2.2, paragraph 1"
    text: str
    words: List[str] = field(default_factory=list)


def _sentences(text: str) -> List[str]:
    """The sentences and lines of a long text, copied exactly, so one fact is one passage."""
    parts = [norm(p) for p in re.split(r"(?<=[.!?])\s+|\n+", str(text))]
    return [p for p in parts if len(p.split()) >= 3] or [norm(text)]


def chunks(project: ProjectContext, as_of_iso: str, document_types: Optional[Sequence[str]] = None) -> Iterator[Chunk]:
    wanted = set(document_types or DOCUMENT_TYPES)
    for entry in project.documents():
        dtype = entry.get("type")
        if dtype not in wanted:
            continue
        doc_id, title = entry["doc_id"], entry.get("title", entry["doc_id"])
        if dtype == "spec":
            for part in project.document(doc_id).get("sections", []):
                for art in part.get("articles", []):
                    for para in art.get("paragraphs", []):
                        yield Chunk(doc_id, title, dtype, spec_locator(art["article_code"], para["paragraph_index"]), int(art.get("page_number") or 1),
                                    art["article_code"], f"Article {art['article_code']}, paragraph {para['paragraph_index']}, page {art.get('page_number')}", para["text"])
        elif dtype == "bid_set":
            for bid in project.document(doc_id).get("bids", []):
                for page in bid.get("proposal_pages", []):
                    for sentence in _sentences(page["text"]):
                        yield Chunk(doc_id, title, dtype, bid_locator(bid["bid_id"], page["page"]), int(page["page"]), None,
                                    f"Proposal of {bid.get('vendor_name', bid['bid_id'])}, page {page['page']}", sentence)
        elif dtype == "submittal_log":
            for row in project.submittal_rows():
                yield Chunk(doc_id, title, dtype, row["submittal_id"], 1, row.get("spec_section"), f"Submittal {row['submittal_id']}", submittal_row_line(row))
        elif dtype == "schedule":
            for act in project.schedule_doc().get("activities", []):
                yield Chunk(doc_id, title, dtype, act["activity_id"], 1, None, f"Schedule activity {act['activity_id']}", activity_line(act))
        elif dtype == "mailbox":
            for m in project.mailbox_messages(as_of_iso):
                where = f"E-mail {m['message_id']} from {m.get('sender_name') or m.get('sender_email', '')}, {str(m.get('timestamp', ''))[:10]}"
                for sentence in [norm(m.get("subject", ""))] + _sentences(m.get("body", "")):
                    if sentence:
                        yield Chunk(doc_id, title, dtype, m["message_id"], 1, m["message_id"], where, sentence)


def best_sentence(text: str, terms: Sequence[str]) -> str:
    """A stretch of `text` copied exactly (so it can be verified), the one with the most question words in it."""
    flat = norm(text)
    parts = [p for p in re.split(r"(?<=[.!?])\s+", flat) if p] or [flat]
    wanted = set(terms)
    best = max(parts, key=lambda p: (len(wanted & set(tokens(p))), -len(p)))
    return best[:MAX_SNIPPET].rstrip()


@dataclass
class SearchResult:
    query: str
    terms: List[str]
    unmatched: List[str]
    searched_chunks: int
    searched_documents: List[str]
    hits: List[Dict[str, Any]]


def search(project: ProjectContext, query: str, as_of_iso: str, limit: int = 8, document_types: Optional[Sequence[str]] = None) -> SearchResult:
    pairs = query_pairs(query)
    terms = [c for c, _ in pairs]
    shown = dict(pairs)
    pool = list(chunks(project, as_of_iso, document_types))
    for c in pool:
        c.words = tokens(c.text)
    docs = sorted({c.document_title for c in pool})
    if not terms or not pool:
        return SearchResult(query, [shown[t] for t in terms], [shown[t] for t in terms], len(pool), docs, [])
    n = len(pool)
    avg = sum(len(c.words) for c in pool) / n or 1.0
    df = {t: sum(1 for c in pool if t in c.words) for t in terms}
    unmatched = [t for t in terms if df[t] == 0]
    known = [t for t in terms if df[t] > 0]
    # "generator package": the project has packages, but the thing asked about appears nowhere. Passages that only share the general word
    # ("package", "bid", "price") are not an answer, so say nothing was found instead of listing them.
    if not known or (unmatched and all(t in _GENERIC for t in known)):
        return SearchResult(query, [shown[t] for t in terms], [shown[t] for t in unmatched], n, docs, [])
    need = max(1, math.ceil(len(known) / 2))          # a passage must carry at least half of the words that exist somewhere
    k1, b = 1.2, 0.75
    scored: List[tuple] = []
    for c in pool:
        present = [t for t in known if t in c.words]
        if len(present) < need:
            continue
        s = 0.0
        for t in present:
            tf = c.words.count(t)
            idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
            s += idf * (tf * (k1 + 1)) / (tf + k1 * (1 - b + b * len(c.words) / avg))
        s += 0.5 * sum(1 for a, z in zip(known, known[1:]) if f"{a} {z}" in " ".join(c.words))      # words that sit next to each other, as asked
        scored.append((s, c, present))
    scored.sort(key=lambda x: -x[0])
    hits: List[Dict[str, Any]] = []
    for s, c, present in scored[:max(1, min(limit, 15))]:
        hits.append({"document_id": c.document_id, "document_title": c.document_title, "document_type": c.document_type, "context": c.context,
                     "locator": c.locator, "page": c.page, "section": c.section, "snippet": best_sentence(c.text, known), "score": round(s, 3),
                     "matched_terms": [shown[t] for t in present]})
    return SearchResult(query, [shown[t] for t in terms], [shown[t] for t in unmatched], n, docs, hits)
