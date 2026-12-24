"""No parameter-oracle row reads the indexed IRA catch-up base (#763).

26 USC 219(b)(5)(B)(ii) prints $1,000 for the IRA catch-up amount and indexes
it. Notice 2025-67 raises it to $1,100 for 2026, so the encoded base and
PolicyEngine's 2026 parameter are different quantities. A row may come back
once it reads an encoded 2026 amount instead of the base.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

CONFIG = Path(__file__).resolve().parents[1] / "comparisons" / "parameter-oracles.yaml"

IRA_FILE = "us/statutes/26/219/b.yaml"
IRA_CATCH_UP_BASE = "catch_up_applicable_amount_base"


def _ira_rows() -> list[dict]:
    suites = yaml.safe_load(CONFIG.read_text())["suites"]
    return [
        {"suite": suite["suite"], **row}
        for suite in suites
        for row in suite["comparisons"]
        if row["file"] == IRA_FILE
    ]


def _reads_base(row: dict) -> bool:
    # Whole names, as scripts/run_parameter_comparisons.py finds them in a formula.
    names = re.findall(r"[a-z_][a-z0-9_]*", row.get("axiom_formula") or "")
    return IRA_CATCH_UP_BASE in (row["rule"], *names)


def test_no_row_reads_the_unindexed_ira_catch_up_base():
    assert [row for row in _ira_rows() if _reads_base(row)] == []


@pytest.mark.parametrize(
    ("row", "reads"),
    [
        ({"rule": IRA_CATCH_UP_BASE}, True),
        ({"rule": "other", "axiom_formula": f"{IRA_CATCH_UP_BASE} * 1"}, True),
        ({"rule": "other", "axiom_formula": f"{IRA_CATCH_UP_BASE}_2026 * 1"}, False),
        ({"rule": f"{IRA_CATCH_UP_BASE}_2026"}, False),
    ],
)
def test_only_the_base_itself_counts_as_the_base(row, reads):
    assert _reads_base(row) is reads


def test_the_unindexed_ira_catch_up_age_is_still_compared():
    ages = [row for row in _ira_rows() if row["rule"] == "catch_up_age_threshold"]
    # No axiom_formula: a constant there would match without reading the encoded age.
    assert [{k: v for k, v in row.items() if k != "description"} for row in ages] == [
        {
            "suite": "irs-adjustment-parameters",
            "file": IRA_FILE,
            "rule": "catch_up_age_threshold",
            "pe": "gov.irs.gross_income.retirement_contributions.catch_up.age_threshold",
        }
    ]
