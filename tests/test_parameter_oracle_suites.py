"""The parameter-oracle suites leave out statutory bases that are indexed (#763).

26 USC 219(b)(5)(B)(ii) prints $1,000 for the IRA catch-up amount and indexes
it. Notice 2025-67 raises it to $1,100 for 2026, so the encoded base and
PolicyEngine's 2026 parameter are different quantities. A row may come back
once it reads an encoded 2026 amount instead of the base.
"""

from __future__ import annotations

from pathlib import Path

import yaml

CONFIG = Path(__file__).resolve().parents[1] / "comparisons" / "parameter-oracles.yaml"

IRA_FILE = "us/statutes/26/219/b.yaml"
IRA_CATCH_UP_BASE = "catch_up_applicable_amount_base"


def _rows() -> list[dict]:
    suites = yaml.safe_load(CONFIG.read_text())["suites"]
    return [row for suite in suites for row in suite["comparisons"]]


def test_no_row_reads_the_unindexed_ira_catch_up_base():
    reading_base = [
        row
        for row in _rows()
        if row["file"] == IRA_FILE
        and (
            row["rule"] == IRA_CATCH_UP_BASE
            or IRA_CATCH_UP_BASE in (row.get("axiom_formula") or "")
        )
    ]
    assert reading_base == []


def test_the_unindexed_ira_catch_up_age_is_still_compared():
    rules = [row["rule"] for row in _rows() if row["file"] == IRA_FILE]
    assert rules.count("catch_up_age_threshold") == 1
