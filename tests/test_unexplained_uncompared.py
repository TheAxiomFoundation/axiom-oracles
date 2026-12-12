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
UNCOMPARED = {"concept": "benefit", "uncompared": True}


def counts(report, causes=()):
    return [
        published_unexplained(report, view=view, known_causes=causes)
        for view in ("dashboard", "scoreboard")
    ]


def synthetic(differences, extra):
    return {
        "suite": "al-snap-ecps",
        "summary": {
            "comparison_count": max(1, differences),
            "mismatch_count": differences + extra,
            "uncompared_mismatches": extra,
        },
        "mismatches": [DIFFERENCE] * differences + [UNCOMPARED] * extra,
    }


@pytest.mark.parametrize("differences, rate", [(0, 100), (1, 0)])
def test_one_compared_pair(differences, rate):
    assert not CONSERVATIVE_UNEXPLAINED_ENABLED
    assert [(1 - n) * 100 for n in counts(synthetic(differences, 1))] == [rate, rate]


def test_adding_uncompared_pairs_preserves_both_views():
    # Exhaust every prefix of each small report, including zero retained rows.
    reports = []
    expected = []
    for differences in range(5):
        for extra in range(5):
            for keep in range(differences + extra + 1):
                report = synthetic(differences, extra)
                report["mismatches"] = report["mismatches"][:keep]
                reports.append(report)
                expected.append([min(keep, differences), differences])

    actual = [counts(report) for report in reports]
    assert actual == expected
    if BUN:
        result = subprocess.run(
            [BUN, SCRIPT, "--counts"],
            input=json.dumps(reports),
            text=True,
            capture_output=True,
            check=True,
            timeout=30,
        )
        assert json.loads(result.stdout) == actual


@pytest.mark.skipif(not BUN, reason="dashboard checks require Bun")
def test_dashboard_rates_and_validation():
    subprocess.run([BUN, SCRIPT], check=True, timeout=30)


def test_missing_counts_and_reduced_rows():
    assert counts({}) == [0, 0]
    assert counts({"summary": {"mismatch_count": 2}}) == [0, 2]
    assert counts({"mismatches": [DIFFERENCE]}) == [1, 1]
    assert counts({"mismatches": [{**DIFFERENCE, "uncompared": 1}]}) == [1, 1]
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


@pytest.mark.parametrize("view", ["dashboard", "scoreboard"])
@pytest.mark.parametrize(
    "value", [True, -1, 0.5, "1", None, float("nan"), float("inf"), 3]
)
def test_invalid_uncompared_count(view, value):
    report = synthetic(1, 1)
    report["summary"]["uncompared_mismatches"] = value
    with pytest.raises(ValueError, match="uncompared_mismatches"):
        published_unexplained(report, view=view)
