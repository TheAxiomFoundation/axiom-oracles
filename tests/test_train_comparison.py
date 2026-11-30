"""Train comparison summary: per-output agreement before and after a train.

Everything is synthetic: suite reports in the shape the SNAP QC replay writes
(``summary``, ``aggregates``, ``provenance.rulespecs``) with invented counts,
and alignment reports reduced to the keys the summary reads. No engine, no
population data, no network.
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

from axiom_oracles import train_comparison as tc
from axiom_oracles.alignment import RunComparisonExecutor

REPO_ROOT = Path(__file__).resolve().parent.parent
BASE = "b" * 40
TRAIN = "c" * 40
BENEFIT = "us:policies/demo#benefit"
SHELTER = "us-zz:policies/demo#shelter_deduction"
SUITE = "zz-snap-qc"


def suite_report(commit: str, matched: dict[str, int], *, cases: int = 10, case_matched=None, errors=0):
    """A replay-shaped report: ``matched`` maps each output to its matched count."""
    return {
        "schema_version": "axiom.comparison_report.v2",
        "suite": SUITE,
        "summary": {
            "comparison_count": cases,
            "match_count": matched[BENEFIT] if case_matched is None else case_matched,
            "error_case_count": errors,
        },
        "aggregates": [
            {
                "concept": concept,
                "description": concept.rsplit("#", 1)[1].replace("_", " "),
                "comparison_count": cases,
                "mismatch_count": cases - count,
                "missing_left_count": 0,
                "missing_right_count": 0,
            }
            for concept, count in matched.items()
        ],
        "provenance": {
            "rulespecs": [
                {"repo": "TheAxiomFoundation/rulespec-us", "sha": commit, "dirty": False}
            ]
        },
    }


def alignment_report(status: str = "aligned", **extra):
    report = {
        "schema": "axiom_oracles.alignment_report.v1",
        "status": status,
        "provenance": {
            "registry_commit": "a" * 40,
            "rulespec_commit": {"base": BASE, "candidate": TRAIN},
        },
        "reach": [
            {
                "path": "us-zz/policies/demo.yaml",
                "reaching_programs": [{"program": "rulespec-us:programs/us-zz/snap/fy-2026.yaml"}],
            },
            {"path": "us-zz/policies/procedure.yaml", "reaching_programs": []},
        ],
        "expected_suites": [
            {"suite": SUITE, "mode": "runnable"},
            {"suite": "zz-snap-ecps", "mode": "manual"},
        ],
    }
    if status in ("aligned", "regressed"):
        report["evidence"] = "live_run"
        report["executed_suites"] = [SUITE]
    report.update(extra)
    return report


def write_runs(tmp_path: Path, base: dict, candidate: dict) -> Path:
    runs = tmp_path / "suite-runs"
    for side, report in (("base", base), ("candidate", candidate)):
        directory = runs / side / SUITE
        directory.mkdir(parents=True)
        (directory / "report-0.json").write_text(json.dumps(report))
        # The runner also writes a receipt next to the report; it is not a report.
        (directory / "report-0.receipt.json").write_text("{}")
    return runs


def summarize(tmp_path, base_matched, candidate_matched, **kwargs):
    runs = write_runs(
        tmp_path,
        suite_report(BASE, base_matched),
        suite_report(TRAIN, candidate_matched, **kwargs),
    )
    return tc.build_summary(alignment_report(), runs)


def test_unchanged_train_reports_unchanged(tmp_path):
    summary = summarize(tmp_path, {BENEFIT: 10, SHELTER: 10}, {BENEFIT: 10, SHELTER: 10})
    assert summary["result"] == tc.RESULT_UNCHANGED
    assert summary["report_only"] is True
    assert [o["change"] for o in summary["suites"][0]["outputs"]] == ["same", "same"]
    assert tc.exit_code(summary) == 0


def test_stage_only_drop_is_lower_although_every_case_still_matches(tmp_path):
    """The case the alignment status cannot see: the benefit of every case
    agrees on both sides, and an intermediate output agrees on fewer cases."""
    summary = summarize(tmp_path, {BENEFIT: 10, SHELTER: 10}, {BENEFIT: 10, SHELTER: 7})
    suite = summary["suites"][0]
    assert suite["cases"]["base"] == suite["cases"]["candidate"] == {
        "cases": 10,
        "matched": 10,
        "errors": 0,
    }
    assert summary["result"] == tc.RESULT_LOWERED
    assert suite["lowered_outputs"] == [SHELTER]
    shelter = next(o for o in suite["outputs"] if o["output"] == SHELTER)
    assert (shelter["base"]["matched"], shelter["candidate"]["matched"]) == (10, 7)
    assert shelter["matched_delta"] == -3
    assert tc.suites_with_lower_agreement(summary) == [SUITE]
    # A lower agreement is a result, not a failure of the command.
    assert tc.exit_code(summary) == 0


def test_raised_agreement(tmp_path):
    summary = summarize(tmp_path, {BENEFIT: 6, SHELTER: 6}, {BENEFIT: 9, SHELTER: 6})
    assert summary["result"] == tc.RESULT_RAISED
    assert summary["suites"][0]["raised_outputs"] == [BENEFIT]


def test_one_output_up_and_one_down_is_lower(tmp_path):
    summary = summarize(tmp_path, {BENEFIT: 6, SHELTER: 6}, {BENEFIT: 9, SHELTER: 5})
    assert summary["result"] == tc.RESULT_LOWERED


def test_output_no_longer_compared_is_lower(tmp_path):
    summary = summarize(tmp_path, {BENEFIT: 10, SHELTER: 10}, {BENEFIT: 10})
    shelter = next(o for o in summary["suites"][0]["outputs"] if o["output"] == SHELTER)
    assert shelter["change"] == "dropped" and shelter["candidate"] is None
    assert summary["result"] == tc.RESULT_LOWERED


def test_output_newly_compared_is_listed_and_not_lower(tmp_path):
    summary = summarize(tmp_path, {BENEFIT: 10}, {BENEFIT: 10, SHELTER: 4})
    shelter = next(o for o in summary["suites"][0]["outputs"] if o["output"] == SHELTER)
    assert shelter["change"] == "added" and shelter["matched_delta"] is None
    assert summary["result"] == tc.RESULT_UNCHANGED


def test_new_error_case_is_lower(tmp_path):
    summary = summarize(tmp_path, {BENEFIT: 10}, {BENEFIT: 10}, errors=1)
    assert summary["result"] == tc.RESULT_LOWERED


def test_fewer_compared_cases_with_the_same_matches_is_lower(tmp_path):
    runs = write_runs(
        tmp_path,
        suite_report(BASE, {BENEFIT: 8}, cases=10),
        suite_report(TRAIN, {BENEFIT: 8}, cases=8),
    )
    summary = tc.build_summary(alignment_report(), runs)
    assert summary["result"] == tc.RESULT_LOWERED


@pytest.mark.parametrize(
    "status", ["no_reference", "reference_not_runnable", "reference_not_executed", "aligned_unverified"]
)
def test_without_a_live_run_nothing_is_compared(tmp_path, status):
    summary = tc.build_summary(alignment_report(status), None)
    assert summary["result"] == tc.RESULT_NOT_COMPARED
    assert summary["not_compared_reason"] == status
    assert summary["suites"] == []
    text = tc.render_markdown(summary)
    assert "No comparison was run" in text and "That is not agreement" in text
    assert "unchanged" not in text


def test_alignment_error_is_an_error(tmp_path):
    report = alignment_report("error", error={"cause": "registry_dirty", "detail": "x"})
    summary = tc.build_summary(report, None)
    assert summary["result"] == tc.RESULT_ERROR
    assert summary["error"]["cause"] == "alignment_report_error"
    assert tc.exit_code(summary) == 2
    assert "could not be built" in tc.render_markdown(summary)


def test_not_an_alignment_report_is_an_error():
    assert tc.build_summary({"schema": "other"}, None)["error"]["cause"] == (
        "alignment_report_unreadable"
    )


def test_report_of_another_commit_is_refused(tmp_path):
    runs = write_runs(
        tmp_path, suite_report(BASE, {BENEFIT: 10}), suite_report(BASE, {BENEFIT: 10})
    )
    summary = tc.build_summary(alignment_report(), runs)
    assert summary["result"] == tc.RESULT_ERROR
    assert summary["error"]["cause"] == "suite_report_unbound"


def test_report_of_a_dirty_tree_is_refused(tmp_path):
    dirty = suite_report(TRAIN, {BENEFIT: 10})
    dirty["provenance"]["rulespecs"][0]["dirty"] = True
    runs = write_runs(tmp_path, suite_report(BASE, {BENEFIT: 10}), dirty)
    assert tc.build_summary(alignment_report(), runs)["error"]["cause"] == "suite_report_unbound"


def test_missing_suite_report_is_an_error(tmp_path):
    runs = write_runs(tmp_path, suite_report(BASE, {BENEFIT: 10}), suite_report(TRAIN, {BENEFIT: 10}))
    for path in (runs / "candidate" / SUITE).iterdir():
        path.unlink()
    assert tc.build_summary(alignment_report(), runs)["error"]["cause"] == "suite_report_missing"


def test_executed_status_without_suite_runs_is_an_error():
    assert tc.build_summary(alignment_report(), None)["error"]["cause"] == "suite_report_missing"


def test_executed_suites_must_be_the_runnable_expected_suites(tmp_path):
    runs = write_runs(tmp_path, suite_report(BASE, {BENEFIT: 10}), suite_report(TRAIN, {BENEFIT: 10}))
    summary = tc.build_summary(alignment_report(executed_suites=[]), runs)
    assert summary["error"]["cause"] == "alignment_report_unreadable"


def test_executed_status_needs_live_evidence(tmp_path):
    runs = write_runs(tmp_path, suite_report(BASE, {BENEFIT: 10}), suite_report(TRAIN, {BENEFIT: 10}))
    summary = tc.build_summary(alignment_report(evidence="supplied_reports_unverified"), runs)
    assert summary["error"]["cause"] == "alignment_report_unreadable"


@pytest.mark.parametrize(
    "damage",
    [
        lambda r: r.pop("aggregates"),
        lambda r: r.__setitem__("aggregates", []),
        lambda r: r["aggregates"].append(copy.deepcopy(r["aggregates"][0])),
        lambda r: r["aggregates"][0].__setitem__("mismatch_count", 99),
        lambda r: r["aggregates"][0].__setitem__("comparison_count", True),
        lambda r: r["aggregates"][0].pop("concept"),
        lambda r: r.pop("summary"),
        lambda r: r["summary"].__setitem__("match_count", 99),
    ],
)
def test_unreadable_suite_report_is_an_error_not_a_result(tmp_path, damage):
    candidate = suite_report(TRAIN, {BENEFIT: 10, SHELTER: 10})
    damage(candidate)
    runs = write_runs(tmp_path, suite_report(BASE, {BENEFIT: 10, SHELTER: 10}), candidate)
    summary = tc.build_summary(alignment_report(), runs)
    assert summary["result"] == tc.RESULT_ERROR
    assert summary["error"]["cause"] == "suite_report_shape_unsupported"


def test_reach_and_expected_suites_are_carried(tmp_path):
    summary = summarize(tmp_path, {BENEFIT: 10}, {BENEFIT: 10})
    assert summary["commits"] == {"base": BASE, "candidate": TRAIN}
    assert summary["reach"] == {
        "changed_files": 2,
        "changed_files_reached_by_a_program": 1,
        "reaching_programs": ["rulespec-us:programs/us-zz/snap/fy-2026.yaml"],
    }
    assert summary["expected_suites"] == {"runnable": [SUITE], "manual": ["zz-snap-ecps"]}


def test_markdown_holds_counts_and_marks_the_lower_output(tmp_path):
    summary = summarize(tmp_path, {BENEFIT: 10, SHELTER: 10}, {BENEFIT: 10, SHELTER: 7})
    text = tc.render_markdown(summary)
    assert "report only; gates nothing" in text
    assert "agreement with the reference is LOWER" in text
    assert f"| shelter deduction (`{SHELTER}`) | 10 of 10 | 7 of 10 | -3 **(lower)** |" in text
    assert f"| benefit (`{BENEFIT}`) | 10 of 10 | 10 of 10 | 0 |" in text
    assert "`zz-snap-ecps`" in text
    assert BASE[:12] in text and TRAIN[:12] in text


def test_summary_and_markdown_hold_no_case_rows(tmp_path):
    base = suite_report(BASE, {BENEFIT: 10})
    candidate = suite_report(TRAIN, {BENEFIT: 9})
    for report in (base, candidate):
        report["cases"] = [{"case_id": "household-secret-17", "matched": True}]
        report["mismatches"] = [{"case_id": "household-secret-17", "axiom": 1, "qc": 2}]
    summary = tc.build_summary(alignment_report(), write_runs(tmp_path, base, candidate))
    assert summary["result"] == tc.RESULT_LOWERED
    assert "household-secret-17" not in json.dumps(summary)
    assert "household-secret-17" not in tc.render_markdown(summary)


def test_executor_points_the_snap_qc_replay_at_each_side(tmp_path, monkeypatch):
    """The SNAP QC replay reads its tree from ``AXIOM_SNAP_QC_RULESPEC_ROOT``,
    not from ``$HOME``. A value inherited from the caller would make both sides
    replay one tree, so the executor sets it per side."""
    monkeypatch.setenv("AXIOM_SNAP_QC_RULESPEC_ROOT", "/somewhere/else/rulespec-us")
    monkeypatch.setenv("HOME", str(tmp_path / "real-home"))
    (tmp_path / "real-home").mkdir()
    seen = {}

    def runner(cmd, **kwargs):
        side = Path(kwargs["env"]["HOME"]).name
        seen[side] = kwargs["env"]["AXIOM_SNAP_QC_RULESPEC_ROOT"]
        out = Path(cmd[cmd.index("--output-dir") + 1])
        (out / "report.json").write_text("{}")

        class Result:
            returncode = 0
            stdout = stderr = ""

        return Result()

    executor = RunComparisonExecutor(
        registry_root=REPO_ROOT, output_dir=tmp_path / "runs", runner=runner
    )
    roots = {}
    for side in ("base", "candidate"):
        roots[side] = tmp_path / side / "rulespec-us"
        roots[side].mkdir(parents=True)
    executor.use_roots(roots)
    for side in ("base", "candidate"):
        executor.run(SUITE, side)
    assert seen == {side: str(roots[side]) for side in ("base", "candidate")}


def test_cli_render(tmp_path, capsys):
    sys.path.insert(0, str(REPO_ROOT))
    from scripts import train_comparison as cli

    runs = write_runs(
        tmp_path,
        suite_report(BASE, {BENEFIT: 10, SHELTER: 10}),
        suite_report(TRAIN, {BENEFIT: 10, SHELTER: 7}),
    )
    report = tmp_path / "alignment.json"
    report.write_text(json.dumps(alignment_report()))
    code = cli.main(
        [
            "render",
            "--alignment-report",
            str(report),
            "--suite-runs",
            str(runs),
            "--output",
            str(tmp_path / "summary.json"),
            "--markdown",
            str(tmp_path / "summary.md"),
        ]
    )
    assert code == 0
    assert "LOWER" in capsys.readouterr().out
    assert json.loads((tmp_path / "summary.json").read_text())["result"] == tc.RESULT_LOWERED
    assert "LOWER" in (tmp_path / "summary.md").read_text()


def test_cli_render_exits_2_on_an_error_report(tmp_path):
    sys.path.insert(0, str(REPO_ROOT))
    from scripts import train_comparison as cli

    report = tmp_path / "alignment.json"
    report.write_text(json.dumps(alignment_report("error", error={"cause": "timeout"})))
    assert cli.main(["render", "--alignment-report", str(report), "--quiet"]) == 2
