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
from axiom_oracles.comparison.dispositions import (
    _entry_selects_row,
    selection_binding,
    validate_dispositions,
)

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


def bind(e, rows):
    """Bind an entry to the rows it selects now, as bind_dispositions does."""
    e["selector_binding"] = selection_binding(
        [r for r in rows if _entry_selects_row(e, r)]
    )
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
        bind(entry("rule", BEN, ["syn-1"], "axiom_encoding_gap"), ROWS),
        bind(entry("pe", BEN, ["syn-2"], "upstream_engine_gap"), ROWS),
        bind(entry("map", ELIG, ["syn-3"], "bridge_artifact"), ROWS),
        bind(entry("conv", BEN, ["syn-4"], "explained_residual", link=False), ROWS),
    )
    res = dc.classify_report(report(ROWS), doc)
    assert res["outputs"][BEN]["buckets"] == {"a": 1, "b": 1, "c": 1, "d": 0}
    assert res["outputs"][ELIG]["buckets"] == {"a": 0, "b": 0, "c": 1, "d": 0}
    assert dc.exit_code([res]) == 0


def test_a_disposition_without_a_finding_link_explains_nothing():
    doc = dispositions(
        bind(entry("pe", BEN, ["syn-2"], "upstream_engine_gap", link=False), ROWS)
    )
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
            dispositions(
                bind(entry("rule", BEN, ["syn-1"], "axiom_encoding_gap"), ROWS)
            )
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


def test_script_rejects_a_given_file_of_another_suite(tmp_path, capsys):
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import classify_differences as script

    labelled = report(ROWS)
    labelled["suite"] = "other-label"
    path = tmp_path / "r.json"
    path.write_text(json.dumps(labelled))
    disp = tmp_path / "d.yaml"
    disp.write_text(
        yaml.safe_dump(
            dispositions(bind(entry("map", ELIG, ["syn-3"], "bridge_artifact"), ROWS))
        )
    )
    assert script.main([str(path), "--dispositions", str(disp)]) == 2
    assert "does not match" in capsys.readouterr().err


def test_script_reads_the_suite_from_the_run_comparison_stamp(tmp_path):
    # Population reports of the generic runner carry the CLI's suite label;
    # provenance.generated_by names the comparison, and that suite is checked.
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import classify_differences as script

    labelled = report(ROWS)
    labelled["suite"] = "other-label"
    labelled["provenance"]["generated_by"] = f"scripts/run_comparison.py::{SUITE}"
    path = tmp_path / "r.json"
    path.write_text(json.dumps(labelled))
    disp = tmp_path / "d.yaml"
    disp.write_text(
        yaml.safe_dump(
            dispositions(bind(entry("map", ELIG, ["syn-3"], "bridge_artifact"), ROWS))
        )
    )
    out = tmp_path / "o.json"
    assert (
        script.main([str(path), "--dispositions", str(disp), "--output", str(out)]) == 1
    )
    data = json.loads(out.read_text())
    assert data["results"][0]["outputs"][ELIG]["buckets"]["c"] == 1


# --- fail-closed rules (review of the first version) -----------------------


def _out(row, output):
    row = dict(row)
    row["output"] = output
    return row


def test_several_rows_per_cell_take_the_worst_bucket():
    earned = _out(mismatch("syn-1", BEN, "amount_difference", 500.0, 0.0), "earned")
    phased = _out(mismatch("syn-1", BEN, "amount_difference", 10.0, 0.0), "phased")
    rows = [earned, phased]
    e = entry("x", BEN, [], "upstream_engine_gap")
    e["case_selector"] = {"case_ids_by_output": {"phased": ["syn-1"]}}
    doc = dispositions(bind(e, rows))
    assert validate_dispositions(doc, repo_root=REPO_ROOT) == []
    res = dc.classify_report(report(rows), doc)
    ben = res["outputs"][BEN]
    assert ben["differ"] == 1 and ben["buckets"] == {"a": 0, "b": 0, "c": 0, "d": 1}
    assert ben["row_buckets"] == {"a": 0, "b": 1, "c": 0, "d": 1}
    assert [(r["case_id"], r["output"]) for r in ben["unexplained"]] == [
        ("syn-1", "earned")
    ]
    assert res["case_states"][f"syn-1|{BEN}"] == "differ:d"
    assert dc.exit_code([res]) == 1


def test_duplicate_rows_of_one_cell_are_all_classified():
    rows = [
        mismatch("syn-1", BEN, "amount_difference", 1.0, 2.0),
        mismatch("syn-1", BEN, "missing_left", None, 2.0),
    ]
    doc = dispositions(
        bind(entry("x", BEN, ["syn-1"], "bridge_artifact", kind="missing_left"), rows)
    )
    res = dc.classify_report(report(rows), doc)
    assert res["outputs"][BEN]["buckets"]["d"] == 1
    assert res["classified_rows"] == 2
    assert dc.exit_code([res]) == 1


@pytest.mark.parametrize(
    "row,reason",
    [
        (
            mismatch("syn-1", "us:x#other", "amount_difference", 1.0, 2.0),
            "concept_not_compared",
        ),
        (mismatch("syn-99", BEN, "amount_difference", 1.0, 2.0), "case_not_in_report"),
    ],
)
def test_orphan_rows_are_unclassified_and_exit_2(row, reason):
    res = dc.classify_report(report([row]))
    assert res["unclassified_count"] == 1
    assert res["unclassified_rows"][0]["reason"] == reason
    assert dc.exit_code([res]) == 2
    assert "unclassified row" in dc.render_markdown([res])


def test_mismatch_count_must_match_the_rows():
    r = report(ROWS)
    r["summary"]["mismatch_count"] = 3
    with pytest.raises(dc.ClassificationError):
        dc.classify_report(r)


def test_an_unbound_entry_explains_nothing():
    # No selector_binding and no pinned values: a later engine or rule
    # change would ride the old classification.
    r = report([mismatch("syn-1", BEN, "amount_difference", 999.0, 1.0)])
    r["engines"] = {"versions": {"policyengine-us": "9.9.9"}}
    doc = dispositions(entry("x", BEN, ["syn-1"], "upstream_engine_gap"))
    res = dc.classify_report(r, doc)
    assert res["outputs"][BEN]["unexplained"][0]["reason"] == "unbound"
    assert dc.exit_code([res]) == 1


def test_a_binding_that_no_longer_holds_explains_nothing():
    old = [mismatch("syn-1", BEN, "amount_difference", 785.0, 705.8)]
    new = [mismatch("syn-1", BEN, "amount_difference", 999.0, 1.0)]
    doc = dispositions(bind(entry("x", BEN, ["syn-1"], "upstream_engine_gap"), old))
    assert dc.exit_code([dc.classify_report(report(old), doc)]) == 0
    res = dc.classify_report(report(new), doc)
    assert res["outputs"][BEN]["unexplained"][0]["reason"] == "no_disposition"
    assert dc.exit_code([res]) == 1


def test_pinned_values_bind_a_single_case_entry():
    rows = [mismatch("syn-1", BEN, "amount_difference", 785.0, 705.8)]
    e = entry("x", BEN, [], "upstream_engine_gap")
    del e["case_selector"]
    e["case_id"] = "syn-1"
    e["pinned"] = {"left": 785.0, "right": 705.8}
    res = dc.classify_report(report(rows), dispositions(e))
    assert res["outputs"][BEN]["buckets"]["b"] == 1
    assert dc.exit_code([res]) == 0


@pytest.mark.parametrize(
    "link,reason",
    [
        ("https://example.com/", "link_not_issue"),
        ("https://github.com/TheAxiomFoundation/axiom-oracles", "link_not_issue"),
        ("https://github.com/PolicyEngine/policyengine-us/pull/12", None),
        (ISSUE, None),
    ],
)
def test_a_finding_link_must_be_a_github_issue_or_pull_request(link, reason):
    e = entry("x", BEN, ["syn-1", "syn-2", "syn-4"], "upstream_engine_gap")
    e["linked_issue"] = link
    res = dc.classify_report(report(ROWS), dispositions(bind(e, ROWS)))
    ben = res["outputs"][BEN]
    if reason is None:
        assert ben["buckets"]["b"] == 3
    else:
        assert {r["reason"] for r in ben["unexplained"]} == {reason}


def test_a_catch_all_match_explains_nothing():
    e = entry("broad", BEN, [], "upstream_engine_gap")
    del e["case_selector"]
    e["match"] = {"kind": "amount_difference", "delta": {"min": -1e9, "max": 1e9}}
    res = dc.classify_report(report(ROWS), dispositions(bind(e, ROWS)))
    ben = res["outputs"][BEN]
    assert ben["buckets"]["b"] == 0
    assert {r["reason"] for r in ben["unexplained"]} == {"catch_all_selector"}


def test_a_prefix_that_covers_every_case_explains_nothing():
    e = entry("broad", BEN, [], "upstream_engine_gap")
    e["case_selector"] = {"case_id_prefix": "syn-"}
    res = dc.classify_report(report(ROWS), dispositions(bind(e, ROWS)))
    assert {r["reason"] for r in res["outputs"][BEN]["unexplained"]} == {
        "catch_all_selector"
    }


def test_a_report_that_compares_nothing_is_an_error(tmp_path):
    r = report([])
    r["concepts"] = []
    with pytest.raises(dc.ClassificationError):
        dc.classify_report(r)
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import classify_differences as script

    path = tmp_path / "r.json"
    path.write_text(json.dumps(r))
    assert script.main([str(path)]) == 2


def test_compare_walks_cases_only_in_the_after_report():
    before = dc.classify_report(report(ROWS, n=6))
    after = dc.classify_report(
        report(ROWS + [mismatch("syn-7", BEN, "amount_difference", 1.0, 9.0)], n=8)
    )
    ben = dc.compare(before, after)[BEN]
    assert ben["new_after"] == 2
    assert ben["newly_differ"] == 1 and ben["newly_differ_case_ids"] == ["syn-7"]
    assert ben["missing_after"] == 0
    gone = dc.compare(after, before)[BEN]
    assert gone["missing_after"] == 2 and gone["new_after"] == 0


# --- second review round ---------------------------------------------------


def _script():
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import classify_differences as script

    return script


def test_suite_override_for_a_report_the_local_runner_renamed(tmp_path):
    # The local runner stamps its own comparison name and a runner label.
    script = _script()
    renamed = report(ROWS)
    renamed["suite"] = "nyc-synthetic"
    renamed["provenance"]["generated_by"] = (
        "scripts/run_comparison.py::zz-snap-demo-parity-local"
    )
    path = tmp_path / "r.json"
    path.write_text(json.dumps(renamed))
    disp = tmp_path / "d.yaml"
    disp.write_text(
        yaml.safe_dump(
            dispositions(bind(entry("map", ELIG, ["syn-3"], "bridge_artifact"), ROWS))
        )
    )
    # Without --suite the file is for another suite: not classified.
    assert script.main([str(path), "--dispositions", str(disp)]) == 2
    out, md = tmp_path / "o.json", tmp_path / "o.md"
    args = [str(path), "--dispositions", str(disp), "--suite", SUITE]
    assert script.main([*args, "--output", str(out), "--markdown", str(md)]) == 1
    res = json.loads(out.read_text())["results"][0]
    assert res["outputs"][ELIG]["buckets"]["c"] == 1
    assert (res["suite"], res["suite_override"]) == (SUITE, SUITE)
    assert res["report_suite"] == "zz-snap-demo-parity-local"
    assert res["report_label"] == "nyc-synthetic"
    assert "Suite set with `--suite`" in md.read_text()
    # The file must be for the --suite value.
    assert (
        script.main([str(path), "--dispositions", str(disp), "--suite", "other"]) == 2
    )


@pytest.mark.parametrize(
    "link",
    [
        ISSUE + "\n",
        "https://github.com/../../issues/1",
        "https://github.com/./r/issues/1",
        "https://github.com/o/.../pull/1",
    ],
)
def test_a_finding_link_is_matched_whole(link):
    e = bind(entry("x", BEN, ["syn-1"], "upstream_engine_gap"), ROWS)
    e["linked_issue"] = link
    res = dc.classify_report(report(ROWS), dispositions(e))
    reasons = {r["case_id"]: r["reason"] for r in res["outputs"][BEN]["unexplained"]}
    assert reasons["syn-1"] == "link_not_issue"


@pytest.mark.parametrize(
    "binding",
    [
        {},
        {"units": 1},
        {"units": 1, "rows_sha256": "x"},
        {"units": 0, "rows_sha256": "0" * 64},
    ],
)
def test_a_malformed_selector_binding_is_unbound(binding):
    # The library API takes an unvalidated document; the join skips an empty
    # binding, so only a well-formed one may count.
    e = entry("x", BEN, ["syn-1"], "upstream_engine_gap")
    e["selector_binding"] = binding
    res = dc.classify_report(report(ROWS), dispositions(e))
    reasons = {r["case_id"]: r["reason"] for r in res["outputs"][BEN]["unexplained"]}
    assert reasons["syn-1"] in {"unbound", "no_disposition"}
    assert res["outputs"][BEN]["buckets"]["b"] == 0


def _malformed(kind):
    r = report(list(ROWS))
    if kind == "metadata_list":
        r["cases"][0]["metadata"] = ["x"]
    elif kind == "case_str":
        r["cases"].append("syn-str")
    elif kind == "row_str":
        r["mismatches"].append("junk")
        r["summary"]["mismatch_count"] += 1
    elif kind == "errors_str":
        r["cases"][0]["left_errors"] = "boom"
    elif kind == "duplicate_case":
        r["cases"].append(dict(r["cases"][1]))
    elif kind == "report_list":
        r = []
    return r


@pytest.mark.parametrize(
    "kind",
    [
        "metadata_list",
        "case_str",
        "row_str",
        "errors_str",
        "duplicate_case",
        "report_list",
    ],
)
def test_malformed_reports_exit_2_with_a_message(kind, tmp_path, capsys):
    bad = _malformed(kind)
    with pytest.raises(dc.ClassificationError):
        dc.classify_report(bad)
    path = tmp_path / "r.json"
    path.write_text(json.dumps(bad))
    assert _script().main([str(path)]) == 2
    assert "classification failed" in capsys.readouterr().err


def test_compare_counts_moves_to_unexplained_and_from_error():
    doc = dispositions(bind(entry("pe", BEN, ["syn-2"], "upstream_engine_gap"), ROWS))
    before = dc.classify_report(report(ROWS, errors={"syn-5": ["boom"]}), doc)
    after_rows = [
        ROWS[0],
        mismatch("syn-2", BEN, "amount_difference", 31.0, 80.4),  # binding breaks
        ROWS[2],
        ROWS[3],
        mismatch("syn-5", BEN, "amount_difference", 1.0, 2.0),
    ]
    after = dc.classify_report(report(after_rows), doc)
    ben = dc.compare(before, after)[BEN]
    assert ben["newly_unexplained"] == 1
    assert ben["newly_unexplained_case_ids"] == ["syn-2"]
    assert ben["error_to_differ"] == 1
    assert ben["still_differ"] == 3
    assert "newly unexplained" in dc.render_markdown(
        [before, after], dc.compare(before, after)
    )


def test_suite_override_refuses_a_report_of_another_suite(tmp_path, capsys):
    # A real run of another suite, with rows that happen to be identical,
    # must not be classified with this suite's dispositions.
    script = _script()
    other = report(ROWS)
    other["suite"] = "nyc-synthetic"
    other["provenance"]["generated_by"] = "scripts/run_comparison.py::nyc-synthetic"
    path = tmp_path / "r.json"
    path.write_text(json.dumps(other))
    disp = tmp_path / "d.yaml"
    disp.write_text(
        yaml.safe_dump(
            dispositions(bind(entry("map", ELIG, ["syn-3"], "bridge_artifact"), ROWS))
        )
    )
    assert script.main([str(path), "--dispositions", str(disp), "--suite", SUITE]) == 2
    assert "suite_override_mismatch" in capsys.readouterr().err
    other["provenance"]["generated_by"] = f"scripts/run_comparison.py::{SUITE}"
    path.write_text(json.dumps(other))
    assert script.main([str(path), "--dispositions", str(disp), "--suite", SUITE]) == 1
