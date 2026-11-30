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
            "generated_by": f"scripts/run_comparison.py::{SUITE}",
            "rulespecs": [
                {"repo": "TheAxiomFoundation/rulespec-us", "sha": commit, "dirty": False}
            ]
        },
    }


def execution(status: str = "aligned", **counts):
    return {
        "suite": SUITE,
        "status": status,
        "counts": {"cases": 10, **counts},
        # Case ids live here in a real report; the summary must never read them.
        "regressions": [{"case_id": "household-secret-17", "kind": "newly_mismatched"}],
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
        report["executions"] = [execution(status)]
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
    "status",
    [
        "no_reference",
        "reference_not_runnable",
        "reference_not_executed",
        "aligned_unverified",
        "regressed_unverified",
    ],
)
def test_without_a_live_run_nothing_is_compared(tmp_path, status):
    summary = tc.build_summary(alignment_report(status), None)
    assert summary["result"] == tc.RESULT_NOT_COMPARED
    assert summary["not_compared_reason"] == status
    assert summary["suites"] == []
    text = tc.render_markdown(summary)
    assert "No comparison was run" in text and "That is not agreement" in text
    assert "unchanged" not in text and "No compared count moved" not in text
    if status == "regressed_unverified":
        assert "REGRESSION" in text


@pytest.mark.parametrize("status", [None, "something_new", ""])
def test_unknown_alignment_status_is_an_error(status):
    summary = tc.build_summary(alignment_report(status), None)
    assert summary["result"] == tc.RESULT_ERROR
    assert summary["error"]["cause"] == "alignment_report_unreadable"


def test_alignment_regressed_with_equal_counts_is_lower(tmp_path):
    """One case newly mismatches and one newly matches: every count is equal,
    and the alignment tool's own case comparison says ``regressed``."""
    runs = write_runs(tmp_path, suite_report(BASE, {BENEFIT: 9}), suite_report(TRAIN, {BENEFIT: 9}))
    report = alignment_report(
        "regressed",
        executions=[
            execution("regressed", newly_mismatched=1, newly_matched=1, undispositioned_regressions=1)
        ],
    )
    summary = tc.build_summary(report, runs)
    assert summary["result"] == tc.RESULT_LOWERED
    assert summary["suites"][0]["case_comparison"]["newly_mismatched"] == 1
    text = tc.render_markdown(summary)
    assert "LOWER" in text and "`regressed`; newly mismatched 1" in text
    assert "household-secret-17" not in json.dumps(summary) + text


def test_output_compared_on_fewer_cases_is_lower(tmp_path):
    """Base 7 of 10; the candidate stops producing the output for the three
    cases that differed: 7 of 7 is not unchanged agreement."""
    candidate = suite_report(TRAIN, {BENEFIT: 10, SHELTER: 7})
    row = next(r for r in candidate["aggregates"] if r["concept"] == SHELTER)
    row.update(comparison_count=7, mismatch_count=0, missing_right_count=3)
    runs = write_runs(tmp_path, suite_report(BASE, {BENEFIT: 10, SHELTER: 7}), candidate)
    summary = tc.build_summary(alignment_report(), runs)
    assert summary["result"] == tc.RESULT_LOWERED
    assert summary["suites"][0]["lowered_outputs"] == [SHELTER]
    assert "7 of 7 (3 missing)" in tc.render_markdown(summary)


def test_report_without_missing_counts_is_read(tmp_path):
    """The ABAWD boundary grid writes aggregate rows without missing counts."""
    reports = []
    for commit, matched in ((BASE, 10), (TRAIN, 8)):
        report = suite_report(commit, {BENEFIT: matched})
        for row in report["aggregates"]:
            del row["missing_left_count"], row["missing_right_count"]
        reports.append(report)
    summary = tc.build_summary(alignment_report(), write_runs(tmp_path, *reports))
    assert summary["result"] == tc.RESULT_LOWERED
    assert summary["suites"][0]["outputs"][0]["base"]["missing"] == 0


def test_suite_that_compared_no_case_is_an_error(tmp_path):
    runs = write_runs(
        tmp_path,
        suite_report(BASE, {SHELTER: 0}, cases=0, case_matched=0),
        suite_report(TRAIN, {SHELTER: 0}, cases=0, case_matched=0),
    )
    summary = tc.build_summary(alignment_report(), runs)
    assert summary["error"]["cause"] == "suite_compared_no_case"


def test_report_stamped_for_another_suite_is_refused(tmp_path):
    other = suite_report(TRAIN, {BENEFIT: 10})
    other["provenance"]["generated_by"] = "scripts/run_comparison.py::other-suite"
    runs = write_runs(tmp_path, suite_report(BASE, {BENEFIT: 10}), other)
    assert tc.build_summary(alignment_report(), runs)["error"]["cause"] == "suite_report_unbound"


def test_pipe_in_a_description_does_not_break_the_table(tmp_path):
    base, candidate = suite_report(BASE, {BENEFIT: 10}), suite_report(TRAIN, {BENEFIT: 10})
    for report in (base, candidate):
        report["aggregates"][0]["description"] = "a|b"
    text = tc.render_markdown(tc.build_summary(alignment_report(), write_runs(tmp_path, base, candidate)))
    assert "| a/b (" in text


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
    summary = tc.build_summary(alignment_report(executions=[]), runs)
    assert summary["error"]["cause"] == "alignment_report_unreadable"
    summary = tc.build_summary(alignment_report(executions=[execution(), execution()]), runs)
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
    assert "Case-by-case comparison of the alignment report: `aligned`" in text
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


def test_cli_run_uses_a_registry_clone_and_drops_the_inherited_root(tmp_path, monkeypatch, capsys):
    """``run`` clones the registry at HEAD into the work directory, runs the
    alignment report from the clone, and never passes on an inherited
    ``AXIOM_SNAP_QC_RULESPEC_ROOT``. No engine and no network: the alignment
    subprocess is replaced."""
    sys.path.insert(0, str(REPO_ROOT))
    from scripts import train_comparison as cli

    import subprocess

    registry = tmp_path / "registry-src"
    (registry / "scripts").mkdir(parents=True)
    (registry / "scripts" / "alignment_report.py").write_text("# placeholder\n")
    git = ["git", "-C", str(registry), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", "init", "-q", str(registry)], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "registry"], check=True)
    (registry / "uncommitted.txt").write_text("not part of the run\n")
    monkeypatch.setattr(cli, "REPO_ROOT", registry)
    monkeypatch.setenv("AXIOM_SNAP_QC_RULESPEC_ROOT", "/somewhere/else/rulespec-us")

    work = tmp_path / "work"
    seen = {}
    real_run = subprocess.run

    def fake_run(cmd, **kwargs):
        if cmd[0] == "git":
            return real_run(cmd, **kwargs)
        seen["cmd"], seen["env"], seen["cwd"] = cmd, kwargs["env"], kwargs["cwd"]
        Path(cmd[cmd.index("--output") + 1]).write_text(json.dumps(alignment_report()))
        runs = Path(cmd[cmd.index("--work-dir") + 1]) / "suite-runs"
        for side, report in (
            ("base", suite_report(BASE, {BENEFIT: 10})),
            ("candidate", suite_report(TRAIN, {BENEFIT: 9})),
        ):
            (runs / side / SUITE).mkdir(parents=True)
            (runs / side / SUITE / "report.json").write_text(json.dumps(report))
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    code = cli.main(
        [
            "run",
            "--rulespec-repo", str(tmp_path / "rulespec-us"),
            "--base", "main",
            "--candidate", "train",
            "--compose-binary", str(tmp_path / "compose"),
            "--engine-binary", str(tmp_path / "engine"),
            "--snap-qc-data-dir", str(tmp_path / "data"),
            "--work-dir", str(work),
        ]
    )
    assert code == 0
    assert "LOWER" in capsys.readouterr().out
    clone = work / "registry"
    assert seen["cmd"][1] == str(clone / "scripts" / "alignment_report.py")
    assert seen["cmd"][seen["cmd"].index("--registry-root") + 1] == str(clone)
    assert seen["cwd"] == str(clone)
    assert "--execute" in seen["cmd"]
    assert not (clone / "uncommitted.txt").exists()
    assert "AXIOM_SNAP_QC_RULESPEC_ROOT" not in seen["env"]
    assert seen["env"]["AXIOM_SNAP_QC_DATA_DIR"] == str((tmp_path / "data").resolve())
    assert seen["env"]["AXIOM_SNAP_QC_AXIOM_BINARY"] == str((tmp_path / "engine").resolve())


def test_cli_run_refuses_a_used_work_directory(tmp_path):
    sys.path.insert(0, str(REPO_ROOT))
    from scripts import train_comparison as cli

    (tmp_path / "old").write_text("x")
    with pytest.raises(SystemExit):
        cli.main(
            [
                "run", "--rulespec-repo", "r", "--base", "a", "--candidate", "b",
                "--compose-binary", "c", "--engine-binary", "e", "--work-dir", str(tmp_path),
            ]
        )


def test_markdown_says_when_no_program_reaches_the_train(tmp_path):
    runs = write_runs(tmp_path, suite_report(BASE, {BENEFIT: 10}), suite_report(TRAIN, {BENEFIT: 10}))
    report = alignment_report()
    for row in report["reach"]:
        row["reaching_programs"] = []
    text = tc.render_markdown(tc.build_summary(report, runs))
    assert "No program file under `programs/` reaches a file of this train" in text
    reached = tc.render_markdown(tc.build_summary(alignment_report(), runs))
    assert "No program file under `programs/` reaches a file of this train" not in reached


def test_candidate_that_compares_no_case_is_lower_not_an_error(tmp_path):
    """A train that breaks the benefit for every case is the worst result,
    not a summary that "could not be built"."""
    runs = write_runs(
        tmp_path,
        suite_report(BASE, {BENEFIT: 10}),
        suite_report(TRAIN, {SHELTER: 0}, cases=0, case_matched=0, errors=10),
    )
    summary = tc.build_summary(alignment_report(), runs)
    assert summary["result"] == tc.RESULT_LOWERED
