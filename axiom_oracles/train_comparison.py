"""Report-only comparison of a merge train with its base, by compared output.

A merge train in ``rulespec-us`` is one candidate commit built on one base
commit. :mod:`axiom_oracles.alignment` already answers which programs the
train's files reach and which suites can observe them, and with ``--execute``
it runs each runnable expected suite on both commits and compares the cases.
This module adds the part a train record needs and the alignment report does
not hold: for each executed suite, **how many cases agree with the reference
before and after the train, for each compared output**.

The case comparison of the alignment report cannot stand in for that. The SNAP
QC replay marks a case ``matched`` when its benefit agrees. A train that moves
an intermediate output (a deduction, net income) and leaves the benefit of
every case in place gives the same case rows on both sides, and the alignment
status is ``aligned``. The per-output counts of the suite report
(``aggregates``) do show the change, so this module reads those.

Everything here reads the reports the alignment run wrote. It runs nothing,
gates nothing and holds no case rows: the summary and the Markdown carry
counts only.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

SCHEMA = "axiom_oracles.train_comparison.v1"

SIDES = ("base", "candidate")
RULESPEC_REPO = "TheAxiomFoundation/rulespec-us"

RESULT_LOWERED = "agreement_lowered"
RESULT_RAISED = "agreement_raised"
RESULT_UNCHANGED = "agreement_unchanged"
RESULT_NOT_COMPARED = "not_compared"
RESULT_ERROR = "error"

CHANGE_LOWER = "lower"
CHANGE_HIGHER = "higher"
CHANGE_SAME = "same"
CHANGE_DROPPED = "dropped"
CHANGE_ADDED = "added"

#: Alignment statuses that mean both sides of every runnable suite were run
#: by the alignment tool itself.
EXECUTED_STATUSES = frozenset({"aligned", "regressed"})

_COUNT_KEYS = (
    "comparison_count",
    "mismatch_count",
    "missing_left_count",
    "missing_right_count",
)


class TrainComparisonError(Exception):
    """A failure that makes the summary an error, never a quiet result."""

    def __init__(self, cause: str, detail: str) -> None:
        super().__init__(f"{cause}: {detail}")
        self.cause = cause
        self.detail = detail


def _count(row: Mapping[str, Any], key: str, where: str) -> int:
    value = row.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise TrainComparisonError(
            "suite_report_shape_unsupported", f"{where}: {key} is not a count"
        )
    return value


def output_agreement(report: Mapping[str, Any], where: str) -> dict[str, dict[str, Any]]:
    """Per compared output of one suite report: compared, matched, missing.

    Read from the ``aggregates`` rows of an ``axiom.comparison_report`` report.
    ``matched`` is ``comparison_count - mismatch_count``: a case with a missing
    side is not compared and is counted under ``missing``. A report without
    ``aggregates`` rows, or with two rows for one output, is an error: a
    summary must never be built from a report this function cannot read.
    """
    rows = report.get("aggregates")
    if not isinstance(rows, list) or not rows:
        raise TrainComparisonError(
            "suite_report_shape_unsupported", f"{where}: the report has no aggregates rows"
        )
    outputs: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, Mapping) or not isinstance(row.get("concept"), str):
            raise TrainComparisonError(
                "suite_report_shape_unsupported", f"{where}: an aggregates row names no output"
            )
        concept = row["concept"]
        if concept in outputs:
            raise TrainComparisonError(
                "suite_report_shape_unsupported", f"{where}: two aggregates rows for {concept}"
            )
        counts = {key: _count(row, key, f"{where}: {concept}") for key in _COUNT_KEYS}
        if counts["mismatch_count"] > counts["comparison_count"]:
            raise TrainComparisonError(
                "suite_report_shape_unsupported",
                f"{where}: {concept} has more mismatches than comparisons",
            )
        outputs[concept] = {
            "description": row.get("description") if isinstance(row.get("description"), str) else None,
            "compared": counts["comparison_count"],
            "matched": counts["comparison_count"] - counts["mismatch_count"],
            "missing": counts["missing_left_count"] + counts["missing_right_count"],
        }
    return outputs


def case_agreement(report: Mapping[str, Any], where: str) -> dict[str, int]:
    """Case-level counts of one suite report (``summary``)."""
    summary = report.get("summary")
    if not isinstance(summary, Mapping):
        raise TrainComparisonError(
            "suite_report_shape_unsupported", f"{where}: the report has no summary"
        )
    cases = _count(summary, "comparison_count", f"{where}: summary")
    matched = _count(summary, "match_count", f"{where}: summary")
    errors = summary.get("error_case_count", 0)
    if isinstance(errors, bool) or not isinstance(errors, int) or errors < 0:
        raise TrainComparisonError(
            "suite_report_shape_unsupported", f"{where}: summary: error_case_count is not a count"
        )
    if matched > cases:
        raise TrainComparisonError(
            "suite_report_shape_unsupported", f"{where}: more matched cases than cases"
        )
    return {"cases": cases, "matched": matched, "errors": errors}


def report_commit(report: Mapping[str, Any], where: str) -> str:
    """The clean ``rulespec-us`` commit a suite report says it ran against."""
    provenance = report.get("provenance")
    rows = provenance.get("rulespecs") if isinstance(provenance, Mapping) else None
    ours = [
        row
        for row in rows or []
        if isinstance(row, Mapping) and row.get("repo") == RULESPEC_REPO
    ]
    if len(ours) != 1:
        raise TrainComparisonError(
            "suite_report_unbound", f"{where}: expected one {RULESPEC_REPO} provenance row"
        )
    row = ours[0]
    if row.get("dirty") is not False or not isinstance(row.get("sha"), str):
        raise TrainComparisonError(
            "suite_report_unbound", f"{where}: the report did not run against a clean commit"
        )
    return row["sha"]


def _change(before: Mapping[str, Any] | None, after: Mapping[str, Any] | None) -> str:
    if before is None:
        return CHANGE_ADDED
    if after is None:
        return CHANGE_DROPPED
    # Fewer agreeing cases is "lower" whatever happened to the compared count:
    # a case that stops being compared is not a case that still agrees.
    if after["matched"] < before["matched"]:
        return CHANGE_LOWER
    if after["matched"] > before["matched"]:
        return CHANGE_HIGHER
    return CHANGE_SAME


def suite_delta(
    suite: str, base: Mapping[str, Any], candidate: Mapping[str, Any]
) -> dict[str, Any]:
    """Agreement of one suite before and after the train, by compared output."""
    before = output_agreement(base, f"{suite} (base)")
    after = output_agreement(candidate, f"{suite} (candidate)")
    cases = {
        "base": case_agreement(base, f"{suite} (base)"),
        "candidate": case_agreement(candidate, f"{suite} (candidate)"),
    }
    outputs = []
    # Base order first, then outputs only the candidate compares.
    for concept in [*before, *(c for c in after if c not in before)]:
        was, now = before.get(concept), after.get(concept)
        outputs.append(
            {
                "output": concept,
                "description": (now or was)["description"],
                "base": None if was is None else {k: was[k] for k in ("compared", "matched", "missing")},
                "candidate": None
                if now is None
                else {k: now[k] for k in ("compared", "matched", "missing")},
                "matched_delta": None if was is None or now is None else now["matched"] - was["matched"],
                "change": _change(was, now),
            }
        )
    lowered = [o["output"] for o in outputs if o["change"] in (CHANGE_LOWER, CHANGE_DROPPED)]
    case_lowered = (
        cases["candidate"]["matched"] < cases["base"]["matched"]
        or cases["candidate"]["errors"] > cases["base"]["errors"]
        or cases["candidate"]["cases"] < cases["base"]["cases"]
    )
    raised = [o["output"] for o in outputs if o["change"] == CHANGE_HIGHER]
    if lowered or case_lowered:
        result = RESULT_LOWERED
    elif raised or cases["candidate"]["matched"] > cases["base"]["matched"]:
        result = RESULT_RAISED
    else:
        result = RESULT_UNCHANGED
    return {
        "suite": suite,
        "result": result,
        "cases": cases,
        "outputs": outputs,
        "lowered_outputs": lowered,
        "raised_outputs": raised,
    }


def load_suite_report(suite_runs: Path, side: str, suite: str) -> Mapping[str, Any]:
    """The one report an alignment ``--execute`` run wrote for a suite and side."""
    directory = Path(suite_runs) / side / suite
    reports = (
        sorted(p for p in directory.glob("*.json") if not p.name.endswith(".receipt.json"))
        if directory.is_dir()
        else []
    )
    if len(reports) != 1:
        raise TrainComparisonError(
            "suite_report_missing",
            f"{suite} ({side}): found {len(reports)} reports, expected 1",
        )
    try:
        report = json.loads(reports[0].read_text())
    except (OSError, ValueError) as exc:
        raise TrainComparisonError(
            "suite_report_missing", f"{suite} ({side}): unreadable: {type(exc).__name__}"
        ) from exc
    if not isinstance(report, Mapping):
        raise TrainComparisonError("suite_report_missing", f"{suite} ({side}): not a report")
    return report


def _alignment_commits(alignment: Mapping[str, Any]) -> dict[str, str]:
    provenance = alignment.get("provenance")
    rows = provenance.get("rulespec_commit") if isinstance(provenance, Mapping) else None
    commits = {}
    for side in SIDES:
        commit = rows.get(side) if isinstance(rows, Mapping) else None
        if not isinstance(commit, str) or not commit:
            raise TrainComparisonError(
                "alignment_report_unreadable", f"the alignment report names no {side} commit"
            )
        commits[side] = commit
    return commits


def _reach_summary(alignment: Mapping[str, Any]) -> dict[str, Any]:
    reach = alignment.get("reach")
    if not isinstance(reach, list):
        raise TrainComparisonError(
            "alignment_report_unreadable", "the alignment report holds no reach"
        )
    programs: set[str] = set()
    reached_files = 0
    for row in reach:
        reaching = row.get("reaching_programs") if isinstance(row, Mapping) else None
        if not isinstance(reaching, list):
            raise TrainComparisonError(
                "alignment_report_unreadable", "a reach row holds no reaching_programs"
            )
        reached_files += bool(reaching)
        for hit in reaching:
            if not isinstance(hit, Mapping) or not isinstance(hit.get("program"), str):
                raise TrainComparisonError(
                    "alignment_report_unreadable", "a reaching program has no name"
                )
            programs.add(hit["program"])
    return {
        "changed_files": len(reach),
        "changed_files_reached_by_a_program": reached_files,
        "reaching_programs": sorted(programs),
    }


def _expected(alignment: Mapping[str, Any]) -> dict[str, list[str]]:
    expected = alignment.get("expected_suites")
    if not isinstance(expected, list):
        raise TrainComparisonError(
            "alignment_report_unreadable", "the alignment report holds no expected_suites"
        )
    out: dict[str, list[str]] = {"runnable": [], "manual": []}
    for row in expected:
        if not isinstance(row, Mapping) or not isinstance(row.get("suite"), str):
            raise TrainComparisonError(
                "alignment_report_unreadable", "an expected suite has no name"
            )
        out["runnable" if row.get("mode") == "runnable" else "manual"].append(row["suite"])
    return {key: sorted(value) for key, value in out.items()}


def build_summary(
    alignment: Mapping[str, Any], suite_runs: Path | None
) -> dict[str, Any]:
    """The train comparison summary. Never raises for a derivation failure.

    ``alignment`` is the report of ``scripts/alignment_report.py`` for the
    train (base and candidate commit). ``suite_runs`` is the ``suite-runs``
    directory of that run's work directory, or ``None`` when no suite was
    executed. A per-output table is built only for a suite the alignment tool
    itself ran on both commits (``aligned`` or ``regressed`` with live
    evidence), and only from reports that name those two commits.
    """
    summary: dict[str, Any] = {"schema": SCHEMA, "report_only": True, "result": RESULT_ERROR}
    try:
        _fill(summary, alignment, suite_runs)
    except TrainComparisonError as exc:
        summary["result"] = RESULT_ERROR
        summary["error"] = {"cause": exc.cause, "detail": exc.detail}
    return summary


def _fill(
    summary: dict[str, Any], alignment: Mapping[str, Any], suite_runs: Path | None
) -> None:
    if not isinstance(alignment, Mapping) or alignment.get("schema") != "axiom_oracles.alignment_report.v1":
        raise TrainComparisonError("alignment_report_unreadable", "not an alignment report")
    status = alignment.get("status")
    summary["alignment_status"] = status
    if status == "error":
        error = alignment.get("error") if isinstance(alignment.get("error"), Mapping) else {}
        raise TrainComparisonError(
            "alignment_report_error", f"the alignment report failed: {error.get('cause')}"
        )
    commits = _alignment_commits(alignment)
    summary["commits"] = commits
    summary["registry_commit"] = (alignment.get("provenance") or {}).get("registry_commit")
    summary["reach"] = _reach_summary(alignment)
    expected = _expected(alignment)
    summary["expected_suites"] = expected
    summary["suites"] = []

    if status not in EXECUTED_STATUSES:
        # Nothing was run by the alignment tool: no reference, only manual
        # suites, a run that was not asked for, or supplied reports.
        summary["result"] = RESULT_NOT_COMPARED
        summary["not_compared_reason"] = str(status)
        return
    if alignment.get("evidence") != "live_run":
        raise TrainComparisonError(
            "alignment_report_unreadable", "an executed status without live evidence"
        )
    executed = alignment.get("executed_suites")
    if not isinstance(executed, list) or sorted(executed) != expected["runnable"]:
        raise TrainComparisonError(
            "alignment_report_unreadable",
            "the executed suites are not the runnable expected suites",
        )
    if suite_runs is None:
        raise TrainComparisonError(
            "suite_report_missing", "suites were executed but no suite-runs directory was given"
        )
    for suite in expected["runnable"]:
        reports = {}
        for side in SIDES:
            report = load_suite_report(suite_runs, side, suite)
            commit = report_commit(report, f"{suite} ({side})")
            if commit != commits[side]:
                raise TrainComparisonError(
                    "suite_report_unbound",
                    f"{suite} ({side}): the report ran against another commit",
                )
            reports[side] = report
        summary["suites"].append(suite_delta(suite, reports["base"], reports["candidate"]))
    results = {row["result"] for row in summary["suites"]}
    if RESULT_LOWERED in results:
        summary["result"] = RESULT_LOWERED
    elif RESULT_RAISED in results:
        summary["result"] = RESULT_RAISED
    else:
        summary["result"] = RESULT_UNCHANGED


def exit_code(summary: Mapping[str, Any]) -> int:
    """0 for every completed summary, 2 when it could not be built."""
    return 2 if summary.get("result") == RESULT_ERROR else 0


# ---------------------------------------------------------------------------
# Markdown for the train pull request body
# ---------------------------------------------------------------------------

_HEADLINES = {
    RESULT_LOWERED: "agreement with the reference is LOWER after this train",
    RESULT_RAISED: "agreement with the reference is higher after this train",
    RESULT_UNCHANGED: "agreement with the reference is unchanged by this train",
}

_NOT_COMPARED = {
    "no_reference": "no composed program with a comparison suite reaches a file of this train",
    "reference_not_runnable": "only manual suites can observe this train; none was run",
    "reference_not_executed": "a runnable suite can observe this train, but it was not run",
}


def _short(commit: Any) -> str:
    return str(commit)[:12]


def _cell(value: Mapping[str, int] | None) -> str:
    return "not compared" if value is None else f"{value['matched']} of {value['compared']}"


def _delta(value: int | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:+d}" if value else "0"


def render_markdown(summary: Mapping[str, Any]) -> str:
    """A section for the train pull request body. Counts only, no case rows."""
    lines = ["### Oracle comparison of this train (report only; gates nothing)", ""]
    if summary.get("result") == RESULT_ERROR:
        error = summary.get("error") or {}
        lines += [
            f"**The comparison could not be built** (`{error.get('cause')}`): {error.get('detail')}",
            "",
            "This is not a result. It does not say that the train is aligned.",
        ]
        return "\n".join(lines) + "\n"
    commits = summary["commits"]
    reach = summary["reach"]
    expected = summary["expected_suites"]
    lines += [
        f"Base `{_short(commits['base'])}`, train `{_short(commits['candidate'])}`.",
        "",
        f"- Changed files: {reach['changed_files']}; reached by a composed program: "
        f"{reach['changed_files_reached_by_a_program']}.",
        f"- Programs that reach the train: {len(reach['reaching_programs'])}.",
        f"- Suites that can observe the train: {len(expected['runnable'])} runnable, "
        f"{len(expected['manual'])} manual (manual suites are never run here).",
        "",
    ]
    if summary["result"] == RESULT_NOT_COMPARED:
        reason = summary.get("not_compared_reason")
        lines += [
            f"**No comparison was run**: {_NOT_COMPARED.get(reason, reason)} "
            f"(alignment status `{reason}`).",
            "",
            "No reference compared the outputs of this train. That is not agreement.",
        ]
        return "\n".join(lines) + "\n"
    lines += [f"**Result: {_HEADLINES[summary['result']]}.**", ""]
    for suite in summary["suites"]:
        base, candidate = suite["cases"]["base"], suite["cases"]["candidate"]
        lines += [
            f"`{suite['suite']}`: cases matched {base['matched']} of {base['cases']} before, "
            f"{candidate['matched']} of {candidate['cases']} after; "
            f"error cases {base['errors']} before, {candidate['errors']} after.",
            "",
            "| compared output | matched before | matched after | change |",
            "| --- | --- | --- | --- |",
        ]
        for output in suite["outputs"]:
            label = output["description"] or output["output"]
            mark = " **(lower)**" if output["change"] in (CHANGE_LOWER, CHANGE_DROPPED) else ""
            lines.append(
                f"| {label} (`{output['output']}`) | {_cell(output['base'])} | "
                f"{_cell(output['candidate'])} | {_delta(output['matched_delta'])}{mark} |"
            )
        lines.append("")
    if expected["manual"]:
        lines += [
            "Manual suites that can observe this train and were not run: "
            + ", ".join(f"`{name}`" for name in expected["manual"])
            + ".",
            "",
        ]
    lines += [
        "A suite compares only what its harness feeds and reads. An unchanged table does "
        "not say that a new module is correct: a module that no compared output depends "
        "on cannot move a count.",
    ]
    return "\n".join(lines) + "\n"


def suites_with_lower_agreement(summary: Mapping[str, Any]) -> Sequence[str]:
    """Suites in which at least one output, or the case count, agrees less."""
    return [row["suite"] for row in summary.get("suites") or [] if row["result"] == RESULT_LOWERED]
