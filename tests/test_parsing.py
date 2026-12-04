"""Tests for money / date / quantity parsing (Execution_Plan tasks 1.4 and 1.6)."""

from __future__ import annotations

from datetime import date

import pytest

from amber.core.parsing import parse_date, parse_dates_all, parse_money, parse_money_all, parse_quantity


@pytest.mark.parametrize(
    "text, expected",
    [
        # the exact cases named in the checklist
        ("within $425k", 425_000.0),
        ("within budget $1.2m", 1_200_000.0),
        ("within $600,000", 600_000.0),
        ("a budget of 425 thousand", 425_000.0),
        # more variants
        ("$425K", 425_000.0),
        ("$1.2 million", 1_200_000.0),
        ("USD 1.2M", 1_200_000.0),
        ("US$ 2 million", 2_000_000.0),
        ("$600,000.50", 600_000.5),
        ("1.2 million dollars", 1_200_000.0),
        ("600,000 USD", 600_000.0),
        ("$385,000.00 FOB Jobsite", 385_000.0),
        ("under $2.5mm", 2_500_000.0),
    ],
)
def test_parse_money(text: str, expected: float) -> None:
    assert parse_money(text) == pytest.approx(expected)


@pytest.mark.parametrize(
    "text",
    [
        "Order the switchgear by 2027-03-15",
        "480 V, 4000 A, 20 weeks",
        "Chase every submittal more than a week late",
        "tested at 50 C",
        "",
    ],
)
def test_parse_money_returns_none_when_there_is_no_money(text: str) -> None:
    assert parse_money(text) is None


def test_parse_money_does_not_mistake_dates_or_ratings_for_money() -> None:
    text = "Get the 480 V switchgear (100 kAIC) ordered by 2027-03-15 within budget $425k"
    assert parse_money_all(text) == [425_000.0]


@pytest.mark.parametrize(
    "text, expected",
    [
        ("ordered by 2027-03-15 within budget", date(2027, 3, 15)),
        ("due 2031-01-01", date(2031, 1, 1)),  # not limited to the 2020s
        ("due 2099-12-31", date(2099, 12, 31)),
        ("by 15 March 2027", date(2027, 3, 15)),
        ("by 15th March 2027", date(2027, 3, 15)),
        ("by March 15, 2027", date(2027, 3, 15)),
        ("by Mar 15 2027", date(2027, 3, 15)),
        ("by 15/03/2027", date(2027, 3, 15)),  # DD/MM/YYYY
        ("by 03/25/2027", date(2027, 3, 25)),  # second number > 12 forces MM/DD
    ],
)
def test_parse_date(text: str, expected: date) -> None:
    assert parse_date(text) == expected


def test_parse_date_rejects_impossible_dates_and_returns_none_when_absent() -> None:
    assert parse_date("by 2027-02-30") is None
    assert parse_date("no date here") is None
    assert parse_date("") is None


def test_parse_dates_all_keeps_order() -> None:
    assert parse_dates_all("from 2027-02-01 to 15 March 2027") == [date(2027, 2, 1), date(2027, 3, 15)]


@pytest.mark.parametrize(
    "text, unit, expected",
    [
        ("100 kAIC symmetrical interrupting rating at 480V", "kA", 100.0),
        ("65 kAIC at 480V", "kA", 65.0),
        ("65kA", "kA", 65.0),
        ("100,000 AIC", "kA", 100.0),
        ("4,000A continuous main bus", "A", 4000.0),
        ("Main bus shall be rated for 4000 A continuous duty", "A", 4000.0),
        ("24 months from energization", "months", 24.0),
        ("two year warranty is 2 years", "months", 24.0),
        ("Factory lead time: 20 weeks", "weeks", 20.0),
        ("rated 480 Volts, 3-phase", "V", 480.0),
    ],
)
def test_parse_quantity(text: str, unit: str, expected: float) -> None:
    assert parse_quantity(text, unit) == pytest.approx(expected)


def test_kaic_is_a_number_not_a_substring() -> None:
    """Checklist 1.6: '650 kAIC' must not be confused with '65', and '50 C' is not a rating."""
    assert parse_quantity("650 kAIC", "kA") == 650.0
    assert parse_quantity("rated 65 kAIC when tested at 50 C", "kA") == 65.0
    assert parse_quantity("tested at 50 C", "kA") is None
    assert parse_quantity("42 kAIC", "kA") == 42.0


def test_parse_quantity_rejects_unknown_units() -> None:
    with pytest.raises(ValueError):
        parse_quantity("5 furlongs", "furlongs")
