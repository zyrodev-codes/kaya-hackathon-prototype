"""Parsing helpers for money, dates and numeric quantities found in plain-English jobs and documents.

What it must get right:
- ``"$425k"`` must be 425000 (not 425), ``"$1.2m"`` 1200000 (not 1.2), ``"425 thousand"`` 425000.
- Dates are not limited to the 2020s.
- Quantities such as kAIC ratings are parsed as NUMBERS, never matched as substrings
  ("650 kAIC" must not look like "65 kAIC", and "at 50 C" is not a rating).

All functions return ``None`` when nothing can be parsed. Nothing here invents a default value.
"""

from __future__ import annotations

import re
from datetime import date
from typing import List, Optional

# ---------------------------------------------------------------------------
# Money
# ---------------------------------------------------------------------------

_NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_WORD_MULT = {"thousand": 1e3, "million": 1e6, "billion": 1e9}
_SHORT_MULT = {"k": 1e3, "m": 1e6, "mm": 1e6, "b": 1e9}

_MONEY_PATTERNS = [
    # $425k  $1.2m  $1.2 million  $600,000  $600,000.50  USD 1.2M  US$ 2 million
    re.compile(
        rf"(?:us\$|usd|\$)\s*(?P<num>{_NUMBER})\s*(?P<mult>thousand|million|billion|mm|k|m|b)?\b",
        re.IGNORECASE,
    ),
    # 425 thousand  1.2 million dollars  600,000 USD  600,000 dollars
    re.compile(
        rf"(?<![\w.,$])(?P<num>{_NUMBER})\s*(?P<mult>thousand|million|billion)\b",
        re.IGNORECASE,
    ),
    re.compile(
        rf"(?<![\w.,$])(?P<num>{_NUMBER})\s*(?P<unit>usd|dollars?)\b",
        re.IGNORECASE,
    ),
]


def _money_value(match: "re.Match[str]") -> float:
    number = float(match.group("num").replace(",", ""))
    mult = (match.groupdict().get("mult") or "").lower()
    if mult in _WORD_MULT:
        number *= _WORD_MULT[mult]
    elif mult in _SHORT_MULT:
        number *= _SHORT_MULT[mult]
    return number


def parse_money_all(text: str) -> List[float]:
    """Return every money amount in ``text`` in order of appearance."""
    found: List[tuple[int, float]] = []
    taken: List[tuple[int, int]] = []
    for pattern in _MONEY_PATTERNS:
        for m in pattern.finditer(text or ""):
            span = m.span()
            if any(s < span[1] and span[0] < e for s, e in taken):
                continue
            taken.append(span)
            found.append((span[0], _money_value(m)))
    return [value for _, value in sorted(found)]


def parse_money(text: str) -> Optional[float]:
    """Return the first money amount in ``text`` (USD), or ``None``."""
    values = parse_money_all(text)
    return values[0] if values else None


# ---------------------------------------------------------------------------
# Dates
# ---------------------------------------------------------------------------

_MONTHS = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3, "april": 4, "apr": 4,
    "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7, "august": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9, "october": 10, "oct": 10, "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}
_MONTH_NAMES = "|".join(sorted(_MONTHS, key=len, reverse=True))

_ISO = re.compile(r"\b(?P<y>(?:19|20)\d{2})-(?P<m>\d{1,2})-(?P<d>\d{1,2})\b")
_DMY_WORDS = re.compile(
    rf"\b(?P<d>\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<mon>{_MONTH_NAMES})\.?,?\s+(?P<y>(?:19|20)\d{{2}})\b",
    re.IGNORECASE,
)
_MDY_WORDS = re.compile(
    rf"\b(?P<mon>{_MONTH_NAMES})\.?\s+(?P<d>\d{{1,2}})(?:st|nd|rd|th)?,?\s+(?P<y>(?:19|20)\d{{2}})\b",
    re.IGNORECASE,
)
_SLASH = re.compile(r"\b(?P<a>\d{1,2})/(?P<b>\d{1,2})/(?P<y>(?:19|20)\d{2})\b")


def _safe_date(y: int, m: int, d: int) -> Optional[date]:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def parse_dates_all(text: str) -> List[date]:
    """Return every valid date found in ``text`` in order of appearance.

    Supported: ISO ``2027-03-15``; ``15 March 2027`` / ``15th Mar 2027``; ``March 15, 2027``;
    ``15/03/2027``. For slash dates the day comes first (DD/MM/YYYY) unless the first number cannot
    be a day-of-month-first reading (second number > 12), in which case MM/DD/YYYY is used.
    """
    text = text or ""
    found: List[tuple[int, date]] = []

    for m in _ISO.finditer(text):
        d = _safe_date(int(m["y"]), int(m["m"]), int(m["d"]))
        if d:
            found.append((m.start(), d))
    for m in _DMY_WORDS.finditer(text):
        d = _safe_date(int(m["y"]), _MONTHS[m["mon"].lower()], int(m["d"]))
        if d:
            found.append((m.start(), d))
    for m in _MDY_WORDS.finditer(text):
        d = _safe_date(int(m["y"]), _MONTHS[m["mon"].lower()], int(m["d"]))
        if d:
            found.append((m.start(), d))
    for m in _SLASH.finditer(text):
        a, b, y = int(m["a"]), int(m["b"]), int(m["y"])
        d = _safe_date(y, b, a) if b <= 12 else _safe_date(y, a, b)  # DD/MM first, MM/DD only if forced
        if d:
            found.append((m.start(), d))

    return [d for _, d in sorted(found, key=lambda item: item[0])]


def parse_date(text: str) -> Optional[date]:
    """Return the first valid date in ``text`` or ``None``."""
    dates = parse_dates_all(text)
    return dates[0] if dates else None


# ---------------------------------------------------------------------------
# Numeric quantities with units
# ---------------------------------------------------------------------------

_QTY_NUMBER = r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"

# unit key -> list of regexes; each captures the number in group 1. Values are normalised to the key's unit.
_QUANTITY_PATTERNS = {
    # short-circuit interrupting rating, normalised to kA
    "kA": [
        (re.compile(rf"{_QTY_NUMBER}\s*k\s*A(?:IC)?\b", re.IGNORECASE), 1.0),
        (re.compile(rf"{_QTY_NUMBER}\s*kilo-?\s*amp(?:ere)?s?(?:\s+(?:AIC|interrupting))?\b", re.IGNORECASE), 1.0),
        # "100,000 AIC" / "100,000 amperes interrupting" -> 100 kA
        (re.compile(rf"{_QTY_NUMBER}\s*(?:A\s*)?AIC\b", re.IGNORECASE), 0.001),
        (re.compile(rf"{_QTY_NUMBER}\s*(?:amperes|amps)\s+(?:symmetrical\s+)?(?:interrupting|short-circuit)", re.IGNORECASE), 0.001),
    ],
    # continuous current in amperes
    "A": [
        (re.compile(rf"{_QTY_NUMBER}\s*(?:amperes|amperage|amps?)\b", re.IGNORECASE), 1.0),
        (re.compile(rf"{_QTY_NUMBER}\s*A\b(?!\w)"), 1.0),
    ],
    "months": [
        (re.compile(rf"{_QTY_NUMBER}\s*[- ]?months?\b", re.IGNORECASE), 1.0),
        (re.compile(rf"{_QTY_NUMBER}\s*[- ]?years?\b", re.IGNORECASE), 12.0),
    ],
    "weeks": [
        (re.compile(rf"{_QTY_NUMBER}\s*[- ]?weeks?\b", re.IGNORECASE), 1.0),
        (re.compile(rf"{_QTY_NUMBER}\s*wks?\b", re.IGNORECASE), 1.0),
    ],
    "days": [
        (re.compile(rf"{_QTY_NUMBER}\s*[- ]?days?\b", re.IGNORECASE), 1.0),
    ],
    "V": [
        (re.compile(rf"{_QTY_NUMBER}\s*(?:volts?|V)\b", re.IGNORECASE), 1.0),
    ],
    "tons": [
        (re.compile(rf"{_QTY_NUMBER}\s*(?:refrigeration\s+tons?|tons?|RT)\b", re.IGNORECASE), 1.0),
    ],
    "kW/ton": [
        (re.compile(rf"{_QTY_NUMBER}\s*kW\s*/\s*(?:ton|RT)\b", re.IGNORECASE), 1.0),
    ],
    "dBA": [
        (re.compile(rf"{_QTY_NUMBER}\s*dB(?:\(A\)|A)(?!\w)", re.IGNORECASE), 1.0),
    ],
    "Hz": [
        (re.compile(rf"{_QTY_NUMBER}\s*Hz\b", re.IGNORECASE), 1.0),
    ],
}

_UNIT_ALIASES = {
    "kaic": "kA", "ka": "kA", "kiloamp": "kA", "kiloamps": "kA",
    "a": "A", "amp": "A", "amps": "A", "ampere": "A", "amperes": "A",
    "month": "months", "months": "months", "week": "weeks", "weeks": "weeks",
    "day": "days", "days": "days", "v": "V", "volt": "V", "volts": "V",
    "ton": "tons", "tons": "tons", "rt": "tons",
    "kw/ton": "kW/ton", "kw/rt": "kW/ton",
    "dba": "dBA", "db(a)": "dBA",
    "hz": "Hz",
}


def parse_quantity(text: str, unit: str) -> Optional[float]:
    """Return the first numeric quantity in ``text`` that carries ``unit`` (normalised to that unit).

    ``parse_quantity("650 kAIC", "kA") -> 650.0``; ``parse_quantity("65 kAIC at 50 C", "kA") -> 65.0``;
    ``parse_quantity("tested at 50 C", "kA") -> None``; ``parse_quantity("100,000 AIC", "kA") -> 100.0``.
    """
    key = _UNIT_ALIASES.get(unit.strip().lower(), unit)
    patterns = _QUANTITY_PATTERNS.get(key)
    if not patterns:
        raise ValueError(f"Unsupported unit '{unit}'. Supported: {sorted(_QUANTITY_PATTERNS)}")
    best: Optional[tuple[int, float]] = None
    for pattern, scale in patterns:
        m = pattern.search(text or "")
        if m:
            value = float(m.group(1).replace(",", "")) * scale
            if best is None or m.start() < best[0]:
                best = (m.start(), value)
    return None if best is None else round(best[1], 6)


_WORD_NUMBERS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4}
_THRESHOLD = re.compile(
    r"(?:more than|over|beyond|longer than|late by more than)\s+(?P<n>\d+|an?|one|two|three|four)\s*[- ]?(?P<unit>day|week)s?",
    re.IGNORECASE,
)


def parse_late_threshold_days(text: str) -> Optional[int]:
    """'more than a week late' -> 7, 'over 10 days' -> 10, 'more than 2 weeks' -> 14; ``None`` if not stated."""
    m = _THRESHOLD.search(text or "")
    if not m:
        return None
    raw = m.group("n").lower()
    n = int(raw) if raw.isdigit() else _WORD_NUMBERS[raw]
    return n * (7 if m.group("unit").lower() == "week" else 1)
