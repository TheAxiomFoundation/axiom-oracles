"""Synthetic regression cases for the two publication views in #687."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from axiom_oracles.conformance.unexplained import (
    CONSERVATIVE_UNEXPLAINED_ENABLED,
    published_unexplained,
)

BUN = shutil.which("bun")
SCRIPT = Path(__file__).parents[1] / "dashboard/scripts/test-unexplained-uncompared.mjs"
DIFFERENCE = {"concept": "benefit", "kind": "amount_difference"}
ERROR = {"case_id": 7, "concept": "benefit"}
UNCOMPARED = {**ERROR, "uncompared": True}
UNSUPPORTED = {**UNCOMPARED, "case_id": 8}
VIEWS = ("dashboard", "scoreboard")
BUN_FLAGS = ("--no-env-file", "--no-install")

ERROR_CASES = [
    ([], 1),
    ([{"case_id": 7, "concept": "tax"}], 1),
    ([ERROR], 0),
    ([{"case_id": "7", "concept": "benefit"}], 0),
    ([{"id": 7, "concept": "benefit"}], 1),
    ([{"case_id": 8, "concept": "benefit"}], 1),
    ([None, {"case_id": 7, "concept": ["benefit"]}], 1),
    (ERROR, 1),
]
PARTIAL_CASES = [
    ({"mismatch_count": 1, "uncompared_mismatches": 0}, [UNSUPPORTED], [1, 1]),
    ({"uncompared_mismatches": 1}, [DIFFERENCE], [1, 1]),
    ({"uncompared_mismatches": 3}, [UNCOMPARED, DIFFERENCE], [1, 1]),
    ({"mismatch_count": 2}, [DIFFERENCE, UNCOMPARED], [1, 1]),
    ({"mismatch_count": 5}, [UNCOMPARED, DIFFERENCE], [1, 4]),
]
INCONSISTENT_CASES = [
    (
        {"mismatch_count": 1, "uncompared_mismatches": 1},
        [UNSUPPORTED],
        "listed compared rows (1) exceed compared mismatches (0)",
    ),
    (
        {"mismatch_count": 2, "uncompared_mismatches": 1},
        [DIFFERENCE, DIFFERENCE],
        "listed compared rows (2) exceed compared mismatches (1)",
    ),
    (
        {"mismatch_count": 2, "uncompared_mismatches": 0},
        [DIFFERENCE, UNCOMPARED],
        "listed uncompared rows (1) exceed uncompared_mismatches (0)",
    ),
    (
        {"mismatch_count": 3, "uncompared_mismatches": 1},
        [DIFFERENCE, UNCOMPARED, UNCOMPARED],
        "listed uncompared rows (2) exceed uncompared_mismatches (1)",
    ),
    (
        {"uncompared_mismatches": 0},
        [UNCOMPARED],
        "listed uncompared rows (1) exceed uncompared_mismatches (0)",
    ),
]


def counts(report, causes=()):
    return [
        published_unexplained(report, view=view, known_causes=causes)
        for view in VIEWS
    ]


def synthetic(differences, extra):
    return {
        "suite": "al-snap-ecps",
        "errors": [ERROR] if extra else [],
        "summary": {
            "comparison_count": max(1, differences),
            "mismatch_count": differences + extra,
            "uncompared_mismatches": extra,
        },
        "mismatches": [DIFFERENCE] * differences + [UNCOMPARED] * extra,
    }


@pytest.mark.parametrize("errors, expected", ERROR_CASES)
def test_uncompared_requires_matching_error(errors, expected):
    report = {"mismatches": [UNCOMPARED], "errors": errors}
    assert counts(report) == [expected, expected]


@pytest.mark.parametrize("case_id", [None, "", True, 1.5])
def test_invalid_case_id_cannot_exempt_a_row(case_id):
    error = {**ERROR, "case_id": case_id}
    assert counts({"mismatches": [{**error, "uncompared": True}], "errors": [error]}) == [1, 1]


@pytest.mark.parametrize("differences, rate", [(0, 100), (1, 0)])
def test_one_compared_pair(differences, rate):
    assert not CONSERVATIVE_UNEXPLAINED_ENABLED
    assert [(1 - n) * 100 for n in counts(synthetic(differences, 1))] == [rate, rate]


def truncated_reports():
    # Exhaust every prefix with either kind of row first.
    reports = []
    expected = []
    for differences in range(5):
        for extra in range(5):
            report = synthetic(differences, extra)
            rows = report["mismatches"]
            for keep in range(len(rows) + 1):
                reports.append({**report, "mismatches": rows[:keep]})
                expected.append([min(keep, differences), differences])
                reports.append({**report, "mismatches": rows[::-1][:keep]})
                expected.append([max(0, keep - extra), differences])
    return reports, expected


def test_adding_uncompared_pairs_preserves_both_views():
    reports, expected = truncated_reports()
    assert [counts(report) for report in reports] == expected


@pytest.mark.parametrize("summary, rows, expected", PARTIAL_CASES)
def test_partial_counts(summary, rows, expected):
    assert counts({"summary": summary, "mismatches": rows, "errors": [ERROR]}) == expected


@pytest.mark.parametrize("summary, rows, diagnostic", INCONSISTENT_CASES)
@pytest.mark.parametrize("view", VIEWS)
def test_inconsistent_counts(summary, rows, diagnostic, view):
    report = {"summary": summary, "mismatches": rows, "errors": [ERROR]}
    with pytest.raises(ValueError) as failure:
        published_unexplained(report, view=view)
    assert str(failure.value) == f"<unknown>: {diagnostic}"


@pytest.mark.skipif(not BUN, reason="reader parity requires Bun")
def test_python_and_javascript_reader_parity():
    reports, _ = truncated_reports()
    reports.extend({"mismatches": [UNCOMPARED], "errors": errors} for errors, _ in ERROR_CASES)
    reports.extend(
        {"summary": summary, "mismatches": rows, "errors": [ERROR]}
        for summary, rows, _ in PARTIAL_CASES + INCONSISTENT_CASES
    )
    outcomes = []
    for report in reports:
        outcome = []
        for view in VIEWS:
            try:
                outcome.append(published_unexplained(report, view=view))
            except ValueError as error:
                outcome.append({"error": str(error)})
        outcomes.append(outcome)
    result = subprocess.run(
        [BUN, *BUN_FLAGS, SCRIPT, "--outcomes"],
        input=json.dumps(reports),
        text=True,
        capture_output=True,
        check=True,
        timeout=30,
    )
    assert json.loads(result.stdout) == outcomes


@pytest.mark.skipif(not BUN, reason="dashboard checks require Bun")
def test_dashboard_rates_and_validation():
    subprocess.run([BUN, *BUN_FLAGS, SCRIPT], check=True, timeout=30)


def test_missing_counts_and_reduced_rows():
    assert counts({}) == [0, 0]
    assert counts({"summary": {"mismatch_count": 2}}) == [0, 2]
    assert counts({"mismatches": [DIFFERENCE]}) == [1, 1]
    assert counts({"mismatches": [UNCOMPARED]}) == [1, 1]
    assert counts({"mismatches": [{**ERROR, "uncompared": 1}], "errors": [ERROR]}) == [1, 1]
    report = synthetic(0, 2)
    report["summary"]["comparison_count"] = 0
    assert counts(report) == [0, 0]
    report = synthetic(1, 2)
    del report["summary"]["mismatch_count"]
    assert counts(report) == [1, 1]
    del report["summary"]["uncompared_mismatches"]
    assert counts(report) == [1, 1]
    report = synthetic(3, 2)
    report["mismatches"] = [UNCOMPARED]
    assert counts(report) == [0, 3]
    del report["mismatches"]
    assert counts(report) == [0, 3]


def test_known_cause_and_declared_counts_keep_their_precedence():
    report = synthetic(2, 1)
    causes = [{"suite": report["suite"], **DIFFERENCE}]
    assert counts(report, causes) == [0, 2]
    block = {"unexplained_count": 1}
    report["summary"]["dispositioned"] = block
    assert counts(report, causes) == [0, 1]
    block["dispositions_file"] = "synthetic.yaml"
    assert counts(report, causes) == [1, 1]


@pytest.mark.parametrize("view", VIEWS)
@pytest.mark.parametrize(
    "value", [True, -1, 0.5, "1", None, float("nan"), float("inf"), 3]
)
def test_invalid_uncompared_count(view, value):
    report = synthetic(1, 1)
    report["summary"]["uncompared_mismatches"] = value
    with pytest.raises(ValueError, match="uncompared_mismatches"):
        published_unexplained(report, view=view)
