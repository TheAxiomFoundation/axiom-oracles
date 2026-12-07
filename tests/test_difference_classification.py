"""Difference classification: cause buckets per compared output.

Everything is synthetic: population-shaped reports with invented case ids and
values, and dispositions written here. No engine, no population data.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

from axiom_oracles import difference_classification as dc
from axiom_oracles.comparison.dispositions import validate_dispositions

REPO_ROOT = Path(__file__).resolve().parent.parent
SUITE = "zz-snap-demo"
ELIG = "us:statutes/7/2014/o#snap_eligible"
BEN = "us:statutes/7/2014/u#snap_benefit"
ISSUE = "https://github.com/TheAxiomFoundation/axiom-oracles/issues/1"


def mismatch(case_id, concept, kind, left, right):
    return {
        "case_id": case_id,
        "concept": concept,
        "kind": kind,
        "left": left,
        "right": right,
        "difference": (left - right)
        if isinstance(left, (int, float)) and not isinstance(left, bool)
        else None,
        "tolerance": 7 if concept == BEN else 0,
        "relative_tolerance": 0,
        "description": concept,
    }


def report(mismatches, *, n=6, errors=None, sha="a" * 40):
    errors = errors or {}
    cases = []
    for i in range(n):
        cid = f"syn-{i}"
        cases.append(
            {
                "case_id": cid,
                "left_errors": errors.get(cid, []),
                "right_errors": [],
                "metadata": {"household_weight": 10.0},
            }
        )
    return {
        "schema_version": "axiom.comparison_report.v2",
        "suite": SUITE,
        "concepts": [{"id": BEN}, {"id": ELIG}],
        "cases": cases,
        "mismatches": mismatches,
        "summary": {
            "comparison_count": 2 * n,
            "match_count": 2 * n - len(mismatches),
            "mismatch_count": len(mismatches),
        },
        "provenance": {
            "rulespecs": [
                {"repo": "TheAxiomFoundation/rulespec-us", "sha": sha, "dirty": False}
            ]
        },
    }


def entry(entry_id, concept, case_ids, disposition, *, link=True, kind=None):
    e = {
        "id": entry_id,
        "concept": concept,
        "case_selector": {"case_ids": list(case_ids)},
        "disposition": disposition,
        "attribution": "input",
        "evidence": {"mechanism": "Synthetic test mechanism."},
        "expires_on_source_change": False,
    }
    if kind:
        e["kind"] = kind
    if link:
        e["linked_issue"] = ISSUE
    else:
        e["evidence"]["arithmetic"] = [{"expression": "1 + 1", "equals": 2}]
    return e


def dispositions(*entries):
    return {
        "schema": "axiom_oracles.dispositions.v1",
        "suite": SUITE,
        "entries": list(entries),
    }


ROWS = [
    mismatch("syn-1", BEN, "amount_difference", 785.0, 705.8),
    mismatch("syn-2", BEN, "amount_difference", 30.0, 80.4),
    mismatch("syn-3", ELIG, "eligibility_right_only", False, True),
    mismatch("syn-4", BEN, "amount_difference", 100.0, 120.0),
]


def test_without_dispositions_every_difference_is_unexplained_and_listed():
    res = dc.classify_report(report(ROWS))
    ben = res["outputs"][BEN]
    assert (ben["cases"], ben["agree"], ben["differ"], ben["error"]) == (6, 3, 3, 0)
    assert ben["buckets"] == {"a": 0, "b": 0, "c": 0, "d": 3}
    assert [r["case_id"] for r in ben["unexplained"]] == ["syn-1", "syn-2", "syn-4"]
    assert {r["reason"] for r in ben["unexplained"]} == {"no_disposition"}
    assert res["outputs"][ELIG]["buckets"]["d"] == 1
    assert dc.exit_code([res]) == 1


def test_disposition_kinds_map_to_buckets():
    doc = dispositions(
        entry("rule", BEN, ["syn-1"], "axiom_encoding_gap"),
        entry("pe", BEN, ["syn-2"], "upstream_engine_gap"),
        entry("map", ELIG, ["syn-3"], "bridge_artifact"),
        entry("conv", BEN, ["syn-4"], "explained_residual", link=False),
    )
    res = dc.classify_report(report(ROWS), doc)
    assert res["outputs"][BEN]["buckets"] == {"a": 1, "b": 1, "c": 1, "d": 0}
    assert res["outputs"][ELIG]["buckets"] == {"a": 0, "b": 0, "c": 1, "d": 0}
    assert dc.exit_code([res]) == 0


def test_a_disposition_without_a_finding_link_explains_nothing():
    doc = dispositions(entry("pe", BEN, ["syn-2"], "upstream_engine_gap", link=False))
    res = dc.classify_report(report(ROWS), doc)
    ben = res["outputs"][BEN]
    assert ben["buckets"]["b"] == 0
    reasons = {r["case_id"]: r["reason"] for r in ben["unexplained"]}
    assert reasons["syn-2"] == "no_finding_link"


def test_dispositioned_unexplained_stays_in_d():
    doc = dispositions(entry("open", BEN, ["syn-1"], "unexplained"))
    res = dc.classify_report(report(ROWS), doc)
    reasons = {r["case_id"]: r["reason"] for r in res["outputs"][BEN]["unexplained"]}
    assert reasons["syn-1"] == "dispositioned_unexplained"


def test_error_cases_are_counted_apart_and_fail_the_exit_code():
    res = dc.classify_report(
        report([], errors={"syn-5": ["missing input gross_income"]})
    )
    ben = res["outputs"][BEN]
    assert (ben["agree"], ben["error"], ben["differ"]) == (5, 1, 0)
    assert res["errors"] == [("missing input gross_income", 2)]
    assert dc.exit_code([res]) == 1


def test_case_ids_are_capped_and_counted():
    res = dc.classify_report(report(ROWS), max_case_ids=1)
    ben = res["outputs"][BEN]
    assert len(ben["unexplained"]) == 1 and ben["unexplained_count"] == 3
    assert "and 2 more unexplained" in dc.render_markdown([res])


def test_before_after_on_the_same_cases():
    before = dc.classify_report(report(ROWS))
    after_rows = [ROWS[0], mismatch("syn-5", BEN, "amount_difference", 1.0, 50.0)]
    after = dc.classify_report(report(after_rows, sha="b" * 40))
    cmp_ = dc.compare(before, after)
    ben = cmp_[BEN]
    assert (ben["agree_before"], ben["agree_after"]) == (3, 4)
    assert (ben["newly_differ"], ben["newly_agree"], ben["still_differ"]) == (1, 2, 1)
    assert ben["newly_differ_case_ids"] == ["syn-5"]
    assert cmp_[ELIG]["newly_agree"] == 1
    assert "Before and after" in dc.render_markdown([before, after], cmp_)


def test_report_without_cases_is_an_error():
    with pytest.raises(dc.ClassificationError):
        dc.classify_report({"suite": SUITE, "cases": []})


def test_test_dispositions_are_valid_v1_documents():
    doc = dispositions(
        entry("rule", BEN, ["syn-1"], "axiom_encoding_gap"),
        entry("conv", BEN, ["syn-4"], "explained_residual", link=False),
    )
    assert validate_dispositions(doc, suite_engines=("axiom", "policyengine")) == []


def test_script_exit_codes_and_outputs(tmp_path, monkeypatch, capsys):
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import classify_differences as script

    path = tmp_path / "r.json"
    path.write_text(json.dumps(report(ROWS)))
    disp = tmp_path / "d.yaml"
    disp.write_text(
        yaml.safe_dump(
            dispositions(entry("rule", BEN, ["syn-1"], "axiom_encoding_gap"))
        )
    )
    out = tmp_path / "o.json"
    assert (
        script.main([str(path), "--dispositions", str(disp), "--output", str(out)]) == 1
    )
    data = json.loads(out.read_text())
    assert data["results"][0]["outputs"][BEN]["buckets"]["a"] == 1
    assert "case_states" not in data["results"][0]
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"suite": SUITE, "cases": []}))
    assert script.main([str(bad)]) == 2


def test_script_accepts_a_given_file_whose_suite_differs_from_the_report_label(
    tmp_path,
):
    # Population reports of the generic runner carry the CLI's suite label,
    # not the comparison name; a file the caller names is checked on its own.
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import classify_differences as script

    labelled = report(ROWS)
    labelled["suite"] = "other-label"
    path = tmp_path / "r.json"
    path.write_text(json.dumps(labelled))
    disp = tmp_path / "d.yaml"
    disp.write_text(
        yaml.safe_dump(dispositions(entry("map", ELIG, ["syn-3"], "bridge_artifact")))
    )
    out = tmp_path / "o.json"
    assert (
        script.main([str(path), "--dispositions", str(disp), "--output", str(out)]) == 1
    )
    data = json.loads(out.read_text())
    assert data["results"][0]["outputs"][ELIG]["buckets"]["c"] == 1
