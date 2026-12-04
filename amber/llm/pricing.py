"""List prices per 1M tokens (Execution_Plan 2.7, step 8).

Every row carries the page it came from and the date it was read. A model that is not listed has NO price:
`list_cost()` returns None. It never returns 0 or a guess.

Prices change. Re-check the source URL before a final demo and update `checked_on`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Dict, List, Optional


@dataclass(frozen=True)
class PriceEntry:
    usd_per_1m_in: float
    usd_per_1m_out: float
    source_url: str
    checked_on: str
    valid_from: Optional[str] = None  # ISO date, inclusive
    valid_until: Optional[str] = None  # ISO date, inclusive

    def covers(self, on: date) -> bool:
        if self.valid_from and on < date.fromisoformat(self.valid_from):
            return False
        if self.valid_until and on > date.fromisoformat(self.valid_until):
            return False
        return True


_GEMINI_PRICING_PAGE = "https://aistudio.google.com/docs/pricing"  # ai.google.dev/gemini-api/docs/pricing redirects here
_CHECKED = "2026-12-03"

# Only rows read verbatim from the page on `checked_on` are listed (paid tier, standard, text in/out, output includes thinking).
PRICES: Dict[str, List[PriceEntry]] = {
    "gemini-3.8-flash": [
        PriceEntry(0.75, 3.75, _GEMINI_PRICING_PAGE, _CHECKED, valid_until="2026-12-31"),
        PriceEntry(1.50, 7.50, _GEMINI_PRICING_PAGE, _CHECKED, valid_from="2027-01-01"),
    ],
    "gemini-3.6-flash": [
        PriceEntry(0.75, 3.75, _GEMINI_PRICING_PAGE, _CHECKED, valid_until="2026-12-31"),
        PriceEntry(1.50, 7.50, _GEMINI_PRICING_PAGE, _CHECKED, valid_from="2027-01-01"),
    ],
    "gemini-3.5-flash-lite": [PriceEntry(0.30, 2.50, _GEMINI_PRICING_PAGE, _CHECKED)],
}


def price_for(model: str, on: Optional[date] = None) -> Optional[PriceEntry]:
    on = on or date.today()
    for entry in PRICES.get(model, []):
        if entry.covers(on):
            return entry
    return None


def list_cost(model: str, input_tokens: int, output_tokens: int, on: Optional[date] = None) -> Optional[float]:
    """Cost at public list price in USD, or None if we have no price for this model."""
    entry = price_for(model, on)
    if entry is None:
        return None
    return round((input_tokens * entry.usd_per_1m_in + output_tokens * entry.usd_per_1m_out) / 1_000_000, 6)
