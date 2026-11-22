"""Source Attribution and Citation Verification Engine for Amber Computer.

Enforces Zero-Hallucination Guardrails via verbatim substring matching,
normalized whitespace search, SHA-256 snippet hashing, and strict fallback
to 'UNVERIFIED_IN_CONTEXT' per docs/AI_ARCHITECTURE.md Section 5.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from pydantic import BaseModel, Field
from amber.specialists.base import CitationSpan

logger = logging.getLogger("amber.core.source_attribution")

UNVERIFIED_TOKEN = "UNVERIFIED_IN_CONTEXT"


class CitationVerificationResult(BaseModel):
    """Result of verifying a citation against indexed document text."""

    citation: CitationSpan
    is_valid: bool
    text_found: bool
    hash_matched: bool
    document_found: bool
    error_message: Optional[str] = None


class SourceAttributionEngine:
    """Document text indexing and citation verification engine."""

    def __init__(self):
        # document_id -> { "title": str, "pages": { page_num: text }, "full_text": str }
        self._documents: Dict[str, Dict[str, Any]] = {}

    def register_document(
        self,
        document_id: str,
        document_title: str,
        page_texts: Dict[int, str],
    ) -> None:
        """Register a document with page-level text contents."""
        full_text = " \n ".join(page_texts.values())
        self._documents[document_id] = {
            "title": document_title,
            "pages": page_texts,
            "full_text": full_text,
        }

    def load_benchmark_spec(self, spec_path: Union[str, Path]) -> str:
        """Load and index CSI MasterFormat specification JSON."""
        p = Path(spec_path)
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)

        doc_id = data.get("document_id", "DOC-CSI-262419-REV2")
        doc_title = data.get("document_title", "Section 26 24 19 Low-Voltage Switchgear.pdf")

        page_texts: Dict[int, str] = {}
        for section in data.get("sections", []):
            for article in section.get("articles", []):
                pg = article.get("page_number", 1)
                text_blocks = [p_item.get("text", "") for p_item in article.get("paragraphs", [])]
                combined = f"{article.get('article_code', '')} {article.get('article_title', '')}: " + " ".join(text_blocks)
                page_texts[pg] = page_texts.get(pg, "") + " " + combined

        self.register_document(doc_id, doc_title, page_texts)
        return doc_id

    def load_benchmark_bids(self, bids_path: Union[str, Path]) -> List[str]:
        """Load and index vendor bids citations."""
        p = Path(bids_path)
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)

        doc_ids = []
        for bid in data.get("bids", []):
            cit = bid.get("citation")
            if cit:
                doc_id = cit["document_id"]
                doc_title = cit["document_title"]
                pg = cit.get("page_number", 1)
                snippet = cit.get("verbatim_snippet", "")
                page_texts = {pg: snippet}
                self.register_document(doc_id, doc_title, page_texts)
                doc_ids.append(doc_id)
        return doc_ids

    @staticmethod
    def normalize_text(text: str) -> str:
        """Normalize whitespace and strip text for invariant substring checking."""
        return re.sub(r"\s+", " ", text.strip())

    @staticmethod
    def compute_snippet_hash(verbatim_snippet: str) -> str:
        """Compute SHA-256 hash of normalized verbatim snippet."""
        normalized = SourceAttributionEngine.normalize_text(verbatim_snippet)
        return hashlib.sha256(normalized.encode("utf-8")).hexdigest()

    def verify_citation(self, citation: CitationSpan) -> CitationVerificationResult:
        """Verify that a CitationSpan is genuinely grounded in the source document.

        Checks:
        1. Source document exists in index.
        2. Hash matches computed SHA-256 of verbatim_snippet.
        3. Verbatim snippet exists within the specified page (or full document text).
        """
        doc = self._documents.get(citation.document_id)
        if not doc:
            return CitationVerificationResult(
                citation=citation,
                is_valid=False,
                text_found=False,
                hash_matched=False,
                document_found=False,
                error_message=f"Document '{citation.document_id}' not found in registered context.",
            )

        # 1. Verify Hash
        expected_hash = self.compute_snippet_hash(citation.verbatim_snippet)
        hash_matched = (expected_hash == citation.snippet_hash)

        # 2. Verify Text
        norm_snippet = self.normalize_text(citation.verbatim_snippet).lower()
        if not norm_snippet or norm_snippet == UNVERIFIED_TOKEN.lower():
            return CitationVerificationResult(
                citation=citation,
                is_valid=False,
                text_found=False,
                hash_matched=hash_matched,
                document_found=True,
                error_message="Snippet is empty or unverified.",
            )

        # Check in specific page first if available
        page_text = doc["pages"].get(citation.page_number, "")
        norm_page = self.normalize_text(page_text).lower()
        text_found = norm_snippet in norm_page

        # Fallback check in full document text
        if not text_found:
            norm_full = self.normalize_text(doc["full_text"]).lower()
            text_found = norm_snippet in norm_full

        is_valid = text_found and hash_matched

        err = None
        if not text_found:
            err = f"Verbatim snippet not found in '{citation.document_id}' on page {citation.page_number}."
        elif not hash_matched:
            err = f"Snippet SHA-256 hash mismatch. Expected {expected_hash}, got {citation.snippet_hash}."

        return CitationVerificationResult(
            citation=citation,
            is_valid=is_valid,
            text_found=text_found,
            hash_matched=hash_matched,
            document_found=True,
            error_message=err,
        )

    def calculate_grounding_ratio(self, citations: List[CitationSpan]) -> float:
        """Compute Grounding Ratio G = verified_citations / total_citations.

        Returns 1.0 if citations list is empty (no ungrounded assertions).
        """
        if not citations:
            return 1.0

        verified_count = 0
        for cit in citations:
            res = self.verify_citation(cit)
            if res.is_valid:
                verified_count += 1

        return round(verified_count / len(citations), 3)

    def sanitize_parameter_value(
        self,
        value: Optional[str],
        citation: Optional[CitationSpan],
    ) -> Tuple[str, bool]:
        """Ensure parameter has valid grounding; if unverified or missing, fallback safely.

        Returns:
            Tuple of (sanitized_value, is_verified)
        """
        if not value or not citation:
            return UNVERIFIED_TOKEN, False

        res = self.verify_citation(citation)
        if not res.is_valid:
            logger.warning(
                f"Parameter value '{value}' failed citation verification: {res.error_message}. Fallback to {UNVERIFIED_TOKEN}."
            )
            return UNVERIFIED_TOKEN, False

        return value, True
