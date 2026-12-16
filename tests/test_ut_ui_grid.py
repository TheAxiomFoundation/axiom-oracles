"""Offline invariants for the synthetic Utah UI wage histories."""

from decimal import Decimal
from pathlib import Path

import yaml

CONFIG = Path(__file__).parents[1] / "comparisons" / "ut-ui-grid.yaml"


def _cases():
    return yaml.safe_load(CONFIG.read_text())["runner"]["parameters"]["grid"]


def _cents(value):
    cents = Decimal(str(value)) * 100
    assert cents >= 0 and cents == int(cents)
    return int(cents)


def _check_record(case):
    # Independent check of policyengine_us/variables/gov/states/_ui_wage_records.py.
    base = _cents(case["base_period_wages"])
    high = _cents(case["high_quarter_wages"])
    quarters = case["quarters_with_wages"]
    earnings = _cents(case.get("gross_weekly_earnings", 0))
    assert type(quarters) is int and 0 <= quarters <= 4
    if not base:
        assert high == quarters == 0
    else:
        assert 0 < high <= base <= 4 * high
        assert high + quarters - 1 <= base <= quarters * high
        if quarters == 1:
            assert base == high
    return base, high, quarters, earnings


def test_utah_grid_has_distinct_reproducible_wage_records():
    cases = _cases()
    assert cases == _cases()
    assert 30 <= len(cases) <= 40
    assert len({case["id"] for case in cases}) == len(cases)
    assert len({_check_record(case) for case in cases}) == len(cases)
    for case in cases:
        assert case["note"].startswith(("Utah Code 35A-4-", "R994-401-201(5)"))


def test_utah_grid_straddles_statutory_boundaries():
    # Check the inputs alone. The comparison must obtain all values from the engines.
    cases = _cases()
    wages = {
        (
            row["base_period_wages"],
            row["high_quarter_wages"],
            row["quarters_with_wages"],
        )
        for row in cases
        if not row.get("gross_weekly_earnings")
    }
    assert {
        (5499.99, 3000, 2),
        (5500, 3000, 2),
        (5999.99, 4000, 2),
        (6000, 4000, 2),
        (6000, 6000, 1),
        (5500, 1375, 4),
        (15000, 7150, 3),
        (25999.99, 7150, 4),
        (26000, 7150, 4),
        (27000, 7150, 4),
    } <= wages
    highs = {high for _, high, _ in wages}
    for multiple in (53, 200, 400):
        assert {26 * multiple - 0.01, 26 * multiple} <= highs
    assert {20332, 20696, 21059.99, 21060, 21085.99, 21086, 21112, 50000} <= highs
    earnings = {
        row["gross_weekly_earnings"]
        for row in cases
        if row["high_quarter_wages"] == 7150 and row.get("gross_weekly_earnings")
    }
    assert {81, 82, 351} <= earnings
