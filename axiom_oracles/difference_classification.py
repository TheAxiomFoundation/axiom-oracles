"""Report-only classification of the differences in one comparison report.

The train comparison (:mod:`axiom_oracles.train_comparison`) counts, for each
compared output, how many cases agree before and after a train. This module
says **why the remaining cases differ**. For each compared output of a
population-shaped report (``cases`` and ``mismatches`` rows, as
``run_comparison.py`` writes for the ``*-snap-ecps`` and grid suites) it
counts the cases that agree, differ and error, and puts every differing row in
one cause bucket:

=====  ==============================  ====================================
bucket meaning                         disposition kind (dispositions v1)
=====  ==============================  ====================================
``a``  Axiom rule wrong                ``axiom_encoding_gap``
``b``  counterpart wrong or behind     ``upstream_engine_gap``
``c``  input, mapping or convention    ``bridge_artifact``, ``explained_residual``
``d``  unexplained                     ``unexplained``, or no live disposition
=====  ==============================  ====================================

The kinds follow the crosswalk of the axiom-mappings cause taxonomy
(``axiom_mappings/data/taxonomy.yaml``: ``axiom-encoding-wrong``,
``counterpart-differs-from-law``, ``mapping-wrong``, ``convention``,
``unclassified``).

The causes are not a new file format. They are the dispositions this
registry already validates and joins (``dispositions/<suite>.yaml``,
:mod:`axiom_oracles.comparison.dispositions`), so selectors, pinned values,
row arithmetic and expiry work as they do for the published reports. One rule
is added, from the oracle mismatch policy: a difference counts as explained
only when its disposition names a finding. ``upstream_engine_gap``,
``axiom_encoding_gap`` and ``bridge_artifact`` need ``linked_issue`` or
``evidence.upstream_url``; without one the row stays in ``d`` with the reason
``no_finding_link``. An ``explained_residual`` (a convention) is recorded by
the disposition itself and needs no issue.

Unexplained rows are listed with their case ids (at most ``max_case_ids`` per
output) so they can be replayed. For a population suite those ids are
household ids of a pinned microdata file: keep the Markdown and JSON of such a
run out of git. A synthetic grid has no such limit.

It runs nothing and gates nothing; the script exit code reports what it found.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from axiom_oracles.comparison.dispositions import apply_dispositions

SCHEMA = "axiom_oracles.difference_classification.v1"

BUCKETS = ("a", "b", "c", "d")
BUCKET_LABELS = {
    "a": "Axiom rule wrong",
    "b": "counterpart wrong or behind",
    "c": "input, mapping or convention",
    "d": "unexplained",
}
BUCKET_OF_DISPOSITION = {
    "axiom_encoding_gap": "a",
    "upstream_engine_gap": "b",
    "bridge_artifact": "c",
    "explained_residual": "c",
    "unexplained": "d",
}
#: Kinds that explain a row only with a finding link.
NEEDS_FINDING_LINK = frozenset(
    {"axiom_encoding_gap", "upstream_engine_gap", "bridge_artifact"}
)

ENGINE_ERROR_KIND = "engine_error"
DEFAULT_MAX_CASE_IDS = 5


class ClassificationError(Exception):
    """The report cannot be classified (wrong shape, no cases)."""


def _short(concept: str) -> str:
    return concept.rsplit("#", 1)[-1]


def _finding_link(entry: Mapping[str, Any]) -> str | None:
    link = entry.get("linked_issue")
    if not link:
        evidence = entry.get("evidence") or {}
        link = evidence.get("upstream_url") if isinstance(evidence, Mapping) else None
    return str(link) if link else None


def _bucket(
    row: Mapping[str, Any], entries: Mapping[str, Mapping[str, Any]]
) -> tuple[str, str | None, str | None]:
    """(bucket, disposition id, reason when the row stays unexplained)."""
    annotation = row.get("disposition")
    if not isinstance(annotation, Mapping):
        return "d", None, "no_disposition"
    kind = annotation.get("disposition")
    entry_id = annotation.get("id")
    bucket = BUCKET_OF_DISPOSITION.get(str(kind))
    if bucket is None:
        return "d", entry_id, f"unknown_kind:{kind}"
    if bucket == "d":
        return "d", entry_id, "dispositioned_unexplained"
    entry = entries.get(str(entry_id), {})
    if kind in NEEDS_FINDING_LINK and not (
        annotation.get("linked_issue") or _finding_link(entry)
    ):
        return "d", entry_id, "no_finding_link"
    return bucket, entry_id, None


def _concepts(report: Mapping[str, Any]) -> list[str]:
    concepts = [
        c["id"]
        for c in report.get("concepts") or []
        if isinstance(c, Mapping) and c.get("id")
    ]
    if not concepts:
        concepts = sorted({str(m["concept"]) for m in report.get("mismatches") or []})
    return concepts


def classify_report(
    report: Mapping[str, Any],
    dispositions: Mapping[str, Any] | None = None,
    *,
    max_case_ids: int = DEFAULT_MAX_CASE_IDS,
) -> dict[str, Any]:
    """Per compared output: cases, agree, differ, error and the cause buckets.

    ``dispositions`` is a validated ``axiom_oracles.dispositions.v1`` document
    (or ``None``). The returned ``case_states`` map ``"<case_id>|<concept>"``
    to ``agree``, ``error`` or ``differ:<bucket>``; :func:`compare` reads it.
    """
    cases = report.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ClassificationError("no_cases", "the report has no `cases` rows")
    joined = apply_dispositions(
        dict(report), dict(dispositions) if dispositions else None
    )
    entries = {str(e.get("id")): e for e in (dispositions or {}).get("entries") or []}
    concepts = _concepts(report)

    rows: dict[tuple[str, str], Mapping[str, Any]] = {}
    for row in joined.get("mismatches") or []:
        rows[(str(row["case_id"]), str(row["concept"]))] = row

    counts = {c: Counter() for c in concepts}
    weights = {c: Counter() for c in concepts}
    listed: dict[str, dict[str, list[dict[str, Any]]]] = {
        c: defaultdict(list) for c in concepts
    }
    by_cause = {c: Counter() for c in concepts}
    errors = Counter()
    states: dict[str, str] = {}
    for case in cases:
        case_id = str(case["case_id"])
        weight = float((case.get("metadata") or {}).get("household_weight") or 0)
        case_errors = list(case.get("left_errors") or []) + list(
            case.get("right_errors") or []
        )
        for concept in concepts:
            row = rows.get((case_id, concept))
            counts[concept]["cases"] += 1
            weights[concept]["total"] += weight
            if case_errors or (
                row is not None and row.get("kind") == ENGINE_ERROR_KIND
            ):
                state = "error"
                errors[
                    str(
                        (case_errors or [row.get("description") or ENGINE_ERROR_KIND])[
                            0
                        ]
                    )[:240]
                ] += 1
            elif row is None:
                state = "agree"
                weights[concept]["agree"] += weight
            else:
                bucket, entry_id, reason = _bucket(row, entries)
                state = f"differ:{bucket}"
                counts[concept][state] += 1
                by_cause[concept][f"{bucket}:{entry_id or reason}"] += 1
                if bucket == "d":
                    listed[concept]["d"].append(
                        {
                            "case_id": case_id,
                            "kind": row.get("kind"),
                            "axiom": row.get("left"),
                            "counterpart": row.get("right"),
                            "reason": reason,
                            "weight": weight,
                        }
                    )
            counts[concept][state.split(":")[0]] += 1
            states[f"{case_id}|{concept}"] = state

    outputs = {}
    for concept in concepts:
        c = counts[concept]
        unexplained = sorted(
            listed[concept]["d"], key=lambda r: (-r["weight"], r["case_id"])
        )
        outputs[concept] = {
            "cases": c["cases"],
            "agree": c["agree"],
            "differ": c["differ"],
            "error": c["error"],
            "buckets": {b: c[f"differ:{b}"] for b in BUCKETS},
            "weighted_agree_pct": (
                round(100 * weights[concept]["agree"] / weights[concept]["total"], 2)
                if weights[concept]["total"]
                else None
            ),
            "causes": dict(sorted(by_cause[concept].items())),
            "unexplained": unexplained[:max_case_ids],
            "unexplained_count": len(unexplained),
        }
    return {
        "schema": SCHEMA,
        "suite": report.get("suite"),
        "rulespecs": (report.get("provenance") or {}).get("rulespecs"),
        "engines": (report.get("engines") or {}).get("versions"),
        "outputs": outputs,
        "errors": errors.most_common(10),
        "case_states": states,
    }


def compare(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    *,
    max_case_ids: int = DEFAULT_MAX_CASE_IDS,
) -> dict[str, Any]:
    """Case by case on the same cases: newly differ, newly agree, still differ."""
    out = {}
    b_states, a_states = before["case_states"], after["case_states"]
    for concept, b_out in before["outputs"].items():
        keys = sorted(k for k in b_states if k.endswith("|" + concept))
        newly_differ = [
            k
            for k in keys
            if b_states[k] == "agree" and a_states.get(k, "").startswith("differ")
        ]
        newly_agree = [
            k
            for k in keys
            if b_states[k].startswith("differ") and a_states.get(k) == "agree"
        ]
        still = [
            k
            for k in keys
            if b_states[k].startswith("differ")
            and a_states.get(k, "").startswith("differ")
        ]
        newly_error = [
            k for k in keys if b_states[k] != "error" and a_states.get(k) == "error"
        ]
        missing = [k for k in keys if k not in a_states]
        a_out = after["outputs"].get(concept, {})
        out[concept] = {
            "agree_before": b_out["agree"],
            "agree_after": a_out.get("agree"),
            "newly_differ": len(newly_differ),
            "newly_agree": len(newly_agree),
            "still_differ": len(still),
            "newly_error": len(newly_error),
            "missing_after": len(missing),
            "newly_differ_case_ids": [
                k.split("|", 1)[0] for k in newly_differ[:max_case_ids]
            ],
        }
    return out


def render_markdown(
    results: Sequence[Mapping[str, Any]], comparison: Mapping[str, Any] | None = None
) -> str:
    lines: list[str] = []
    for index, res in enumerate(results):
        commits = (
            ", ".join(f"`{r.get('sha', '')[:12]}`" for r in res.get("rulespecs") or [])
            or "unknown"
        )
        label = ("before", "after")[index] if len(results) == 2 else "run"
        lines += [f"#### {res.get('suite')} ({label}, rulespec {commits})", ""]
        lines += [
            "| output | cases | agree | differ | error | (a) rule | (b) counterpart | (c) input/mapping | (d) unexplained | weighted agree |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for concept, o in res["outputs"].items():
            b = o["buckets"]
            weighted = (
                "-"
                if o["weighted_agree_pct"] is None
                else f"{o['weighted_agree_pct']}%"
            )
            lines.append(
                f"| {_short(concept)} | {o['cases']} | {o['agree']} | {o['differ']} | {o['error']} | "
                f"{b['a']} | {b['b']} | {b['c']} | {b['d']} | {weighted} |"
            )
        lines.append("")
        for concept, o in res["outputs"].items():
            for cause, n in o["causes"].items():
                lines.append(
                    f"- {_short(concept)} ({cause.split(':', 1)[0]}) `{cause.split(':', 1)[1]}`: {n}"
                )
            for row in o["unexplained"]:
                lines.append(
                    f"  - unexplained `{row['case_id']}` {row['kind']}: Axiom {row['axiom']} vs counterpart "
                    f"{row['counterpart']} ({row['reason']})"
                )
            if o["unexplained_count"] > len(o["unexplained"]):
                lines.append(
                    f"  - and {o['unexplained_count'] - len(o['unexplained'])} more unexplained"
                )
        for text, n in res.get("errors") or []:
            lines.append(f"- error x{n}: `{text}`")
        lines.append("")
    if comparison:
        lines += [
            "#### Before and after, same cases",
            "",
            "| output | agree before | agree after | newly differ | newly agree | still differ | newly error |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
        for concept, c in comparison.items():
            lines.append(
                f"| {_short(concept)} | {c['agree_before']} | {c['agree_after']} | {c['newly_differ']} | "
                f"{c['newly_agree']} | {c['still_differ']} | {c['newly_error']} |"
            )
        lines.append("")
    return "\n".join(lines)


def exit_code(results: Sequence[Mapping[str, Any]]) -> int:
    """0 when every difference is explained and no case errors, else 1."""
    for res in results:
        for o in res["outputs"].values():
            if o["buckets"]["d"] or o["error"]:
                return 1
    return 0
