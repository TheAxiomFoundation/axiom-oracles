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
row arithmetic and expiry work as they do for the published reports. The
oracle mismatch policy adds rules, all fail closed (the row stays in ``d``
with the reason in brackets):

* Every mismatch row is classified on its own, keyed by case, concept and
  output. A case's cell under a concept takes the worst bucket of its rows
  (``d``, then ``a``, ``b``, ``c``), so a dispositioned row never hides an
  unexplained sibling.
* ``upstream_engine_gap``, ``axiom_encoding_gap`` and ``bridge_artifact``
  need a finding: ``linked_issue`` or ``evidence.upstream_url`` that is a
  GitHub issue or pull request URL (``no_finding_link``; another URL is
  ``link_not_issue``). An ``explained_residual`` (a convention) is recorded
  by the disposition itself and needs no issue.
* The entry must bind the rows it explains: ``selector_binding`` or
  ``pinned`` ``left`` and ``right`` values, both checked against the live
  rows by the join (``unbound``). The schema has no field that pins engine
  versions or the rulespec commit; the value bindings are how an entry
  expires when either moves.
* A ``case_id_prefix`` that covers every case of the report, or a ``match``
  that selects every row of its concept, explains nothing
  (``catch_all_selector``).

A row whose case is not in ``cases`` or whose concept is not a compared
output is unclassified; the rows classified plus unclassified must equal
``summary.mismatch_count``. A report that compares nothing is an error.

Unexplained rows are listed with their case ids (at most ``max_case_ids`` per
output) so they can be replayed. For a population suite those ids are
household ids of a pinned microdata file: keep the Markdown and JSON of such a
run out of git. A synthetic grid has no such limit.

It runs nothing and gates nothing; the script exit code reports what it
found (0 all explained, 1 unexplained or error, 2 unclassified rows or not
classifiable).
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from axiom_oracles.comparison.dispositions import (
    _entry_selects_row,
    _validate_selector_binding,
    apply_dispositions,
)

SCHEMA = "axiom_oracles.difference_classification.v1"

BUCKETS = ("a", "b", "c", "d")
#: Worst first: a cell takes the bucket of its worst row.
BUCKET_SEVERITY = ("d", "a", "b", "c")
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
#: A finding is a GitHub issue or pull request, nothing looser. Owner and
#: repository need a letter or digit (``..`` is not a name); matched with
#: ``fullmatch`` so a trailing newline is not accepted.
_GITHUB_NAME = r"[A-Za-z0-9_.-]*[A-Za-z0-9][A-Za-z0-9_.-]*"
FINDING_LINK_RE = re.compile(
    rf"https://github\.com/{_GITHUB_NAME}/{_GITHUB_NAME}/(?:issues|pull)/[1-9][0-9]*/?(?:#[^\s]*)?"
)

ENGINE_ERROR_KIND = "engine_error"
DEFAULT_MAX_CASE_IDS = 5
GENERATED_BY_PREFIX = "scripts/run_comparison.py::"


class ClassificationError(Exception):
    """The report cannot be classified (wrong shape, no cases, not compared)."""


def _short(concept: str) -> str:
    return concept.rsplit("#", 1)[-1]


def report_suite(report: Mapping[str, Any]) -> str | None:
    """The comparison a report was run for.

    ``provenance.generated_by`` (``scripts/run_comparison.py::<suite>``) names
    the comparison even where ``suite`` carries a runner label; without the
    stamp, ``suite``.
    """
    provenance = report.get("provenance")
    stamp = provenance.get("generated_by") if isinstance(provenance, Mapping) else None
    if isinstance(stamp, str) and stamp.startswith(GENERATED_BY_PREFIX):
        return stamp[len(GENERATED_BY_PREFIX) :] or None
    suite = report.get("suite")
    return str(suite) if suite else None


def _finding_link(entry: Mapping[str, Any]) -> tuple[bool, str | None]:
    """(any link given, the GitHub issue or PR link when one is given)."""
    evidence = entry.get("evidence")
    candidates = [
        entry.get("linked_issue"),
        evidence.get("upstream_url") if isinstance(evidence, Mapping) else None,
    ]
    given = [str(c) for c in candidates if c]
    for link in given:
        if FINDING_LINK_RE.fullmatch(link):
            return True, link
    return bool(given), None


def _bound(entry: Mapping[str, Any]) -> bool:
    """Whether the entry binds the exact rows it explains.

    The dispositions schema has two such bindings, both checked against the
    live rows by :func:`apply_dispositions`: ``selector_binding`` (count and
    digest of the selected rows, values included) and ``pinned`` ``left``
    and ``right`` values of a single-case entry. An entry without one keeps
    explaining whatever rows its selector reaches after the engines or the
    rules move, so it explains nothing here.
    """
    binding = entry.get("selector_binding")
    if binding is not None:
        # Only a well-formed binding counts: the join skips an empty one.
        return isinstance(binding, dict) and not _validate_selector_binding(binding, "")
    pinned = entry.get("pinned")
    return isinstance(pinned, Mapping) and {"left", "right"} <= set(pinned)


def _catch_all_entries(
    entries: Sequence[Mapping[str, Any]],
    case_ids: Sequence[str],
    rows: Sequence[Mapping[str, Any]],
) -> set[str]:
    """Entries whose prefix or ``match`` selector covers the whole report.

    A ``case_id_prefix`` that every case id of the report starts with, or a
    ``match`` that selects every mismatch row of its concept (two or more),
    is a blanket, not a finding about named rows.

    Not caught, on purpose: a prefix on a one-case report, a ``match`` on a
    concept with one row, a prefix that covers all cases but one, and an
    explicit ``case_ids`` list of every case. Each can explain a row only
    while its ``selector_binding`` (or ``pinned`` values) holds, and the
    binding fixes the count and exact values of the rows selected, so a
    later row or a value change makes the entry expire instead of
    explaining it. The risk left is a blanket over today's exact rows,
    which a reviewer sees in the file.
    """
    out: set[str] = set()
    memo: dict = {}
    for entry in entries:
        entry_id = str(entry.get("id"))
        selector = entry.get("case_selector")
        prefix = (
            selector.get("case_id_prefix") if isinstance(selector, Mapping) else None
        )
        if (
            isinstance(prefix, str)
            and len(case_ids) > 1
            and all(cid.startswith(prefix) for cid in case_ids)
        ):
            out.add(entry_id)
            continue
        if entry.get("match") is not None:
            own = [r for r in rows if r.get("concept") == entry.get("concept")]
            if len(own) > 1 and all(
                _entry_selects_row(dict(entry), dict(r), memo) for r in own
            ):
                out.add(entry_id)
    return out


def _bucket(
    row: Mapping[str, Any],
    entries: Mapping[str, Mapping[str, Any]],
    catch_all: set[str],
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
    entry = entries.get(str(entry_id))
    if entry is None:
        return "d", entry_id, "unknown_entry"
    if str(entry_id) in catch_all:
        return "d", entry_id, "catch_all_selector"
    if kind in NEEDS_FINDING_LINK:
        given, link = _finding_link(entry)
        if link is None:
            return "d", entry_id, "link_not_issue" if given else "no_finding_link"
    if not _bound(entry):
        return "d", entry_id, "unbound"
    return bucket, entry_id, None


def _check_shapes(cases: list, rows: list) -> None:
    """Fail on a malformed case or row instead of guessing."""
    seen: set[str] = set()
    for index, case in enumerate(cases):
        where = f"cases[{index}]"
        if not isinstance(case, Mapping) or case.get("case_id") in (None, ""):
            raise ClassificationError(
                "bad_case", f"{where} is not a case with a case_id"
            )
        if not isinstance(case.get("metadata") or {}, Mapping):
            raise ClassificationError("bad_case", f"{where}.metadata is not an object")
        for side in ("left_errors", "right_errors"):
            if not isinstance(case.get(side) or [], list):
                raise ClassificationError("bad_case", f"{where}.{side} is not a list")
        case_id = str(case["case_id"])
        if case_id in seen:
            raise ClassificationError(
                "duplicate_case", f"{where}: case id {case_id!r} appears twice"
            )
        seen.add(case_id)
    for index, row in enumerate(rows):
        if (
            not isinstance(row, Mapping)
            or row.get("case_id") is None
            or not row.get("concept")
        ):
            raise ClassificationError(
                "bad_mismatch",
                f"mismatches[{index}] is not a row with a case_id and a concept",
            )


def _worst(buckets: Sequence[str]) -> str:
    return min(buckets, key=BUCKET_SEVERITY.index)


def _concepts(report: Mapping[str, Any]) -> tuple[list[str], bool]:
    """(compared outputs, whether the report declares them)."""
    concepts = [
        str(c["id"])
        for c in report.get("concepts") or []
        if isinstance(c, Mapping) and c.get("id")
    ]
    if concepts:
        return concepts, True
    return sorted(
        {str(m.get("concept")) for m in report.get("mismatches") or []}
    ), False


def classify_report(
    report: Mapping[str, Any],
    dispositions: Mapping[str, Any] | None = None,
    *,
    max_case_ids: int = DEFAULT_MAX_CASE_IDS,
    suite: str | None = None,
) -> dict[str, Any]:
    """Per compared output: cases, agree, differ, error and the cause buckets.

    ``suite`` overrides the suite read from the report (:func:`report_suite`)
    when a runner renamed it; the result records the override next to the
    report's own stamp and label (``suite_override``, ``report_suite``,
    ``report_label``) so it stays visible.

    ``dispositions`` is a validated ``axiom_oracles.dispositions.v1`` document
    (or ``None``). Every mismatch row is classified on its own, keyed by case,
    concept and output; a case's cell under a concept takes the worst bucket
    of its rows (``d`` first). A row that no cell holds (its case is not in
    ``cases``, or its concept is not a declared output) is listed in
    ``unclassified_rows`` and makes :func:`exit_code` return 2.

    The returned ``case_states`` map ``"<case_id>|<concept>"`` to ``agree``,
    ``error`` or ``differ:<bucket>``; :func:`compare` reads it.
    """
    if not isinstance(report, Mapping):
        raise ClassificationError("bad_report", "the report is not a JSON object")
    cases = report.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ClassificationError("no_cases", "the report has no `cases` rows")
    raw_rows = report.get("mismatches") or []
    if not isinstance(raw_rows, list):
        raise ClassificationError("bad_mismatches", "`mismatches` is not a list")
    _check_shapes(cases, raw_rows)
    summary = report.get("summary")
    declared = summary.get("mismatch_count") if isinstance(summary, Mapping) else None
    if not isinstance(declared, int) or isinstance(declared, bool):
        raise ClassificationError(
            "no_mismatch_count", "the report has no integer `summary.mismatch_count`"
        )
    if declared != len(raw_rows):
        raise ClassificationError(
            "mismatch_count_disagrees",
            f"summary.mismatch_count is {declared} but the report has "
            f"{len(raw_rows)} mismatch rows",
        )
    concepts, concepts_declared = _concepts(report)
    if not concepts:
        raise ClassificationError(
            "not_compared", "the report compares no output and has no mismatch rows"
        )
    joined = apply_dispositions(
        dict(report), dict(dispositions) if dispositions else None
    )
    entry_list = list((dispositions or {}).get("entries") or [])
    entries = {str(e.get("id")): e for e in entry_list}
    case_ids = [str(case["case_id"]) for case in cases]
    joined_rows = list(joined.get("mismatches") or [])
    catch_all = _catch_all_entries(entry_list, case_ids, joined_rows)

    known_cases = set(case_ids)
    concept_set = set(concepts)
    cells: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    unclassified: list[dict[str, Any]] = []
    for row in joined_rows:
        case_id = str(row.get("case_id"))
        concept = str(row.get("concept"))
        output = row.get("output")
        if case_id not in known_cases:
            reason = "case_not_in_report"
        elif concept not in concept_set:
            reason = "concept_not_compared"
        else:
            reason = None
        if reason:
            unclassified.append(
                {
                    "case_id": case_id,
                    "concept": concept,
                    "output": output,
                    "reason": reason,
                }
            )
            continue
        if row.get("kind") == ENGINE_ERROR_KIND:
            bucket, entry_id, why = "error", None, None
        else:
            bucket, entry_id, why = _bucket(row, entries, catch_all)
        cells[(case_id, concept)].append(
            {
                "row": row,
                "output": output,
                "bucket": bucket,
                "entry": entry_id,
                "reason": why,
            }
        )
    placed = sum(len(v) for v in cells.values())
    if placed + len(unclassified) != declared:
        raise ClassificationError(
            "rows_unaccounted",
            f"{placed} classified and {len(unclassified)} unclassified rows "
            f"do not add up to mismatch_count {declared}",
        )

    counts = {c: Counter() for c in concepts}
    row_counts = {c: Counter() for c in concepts}
    weights = {c: Counter() for c in concepts}
    listed: dict[str, list[dict[str, Any]]] = {c: [] for c in concepts}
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
            classified = cells.get((case_id, concept), [])
            counts[concept]["cases"] += 1
            weights[concept]["total"] += weight
            for item in classified:
                row_counts[concept][item["bucket"]] += 1
                if item["bucket"] in BUCKETS:
                    by_cause[concept][
                        f"{item['bucket']}:{item['entry'] or item['reason']}"
                    ] += 1
                if item["bucket"] == "d":
                    row = item["row"]
                    listed[concept].append(
                        {
                            "case_id": case_id,
                            "output": item["output"],
                            "kind": row.get("kind"),
                            "axiom": row.get("left"),
                            "counterpart": row.get("right"),
                            "reason": item["reason"],
                            "weight": weight,
                        }
                    )
            error_rows = [i["row"] for i in classified if i["bucket"] == "error"]
            if case_errors or error_rows:
                state = "error"
                first = case_errors or [
                    error_rows[0].get("description") or ENGINE_ERROR_KIND
                ]
                errors[str(first[0])[:240]] += 1
            elif not classified:
                state = "agree"
                weights[concept]["agree"] += weight
            else:
                state = f"differ:{_worst([i['bucket'] for i in classified])}"
                counts[concept][state] += 1
            counts[concept][state.split(":")[0]] += 1
            states[f"{case_id}|{concept}"] = state

    outputs = {}
    for concept in concepts:
        c = counts[concept]
        unexplained = sorted(
            listed[concept],
            key=lambda r: (-r["weight"], r["case_id"], str(r["output"])),
        )
        outputs[concept] = {
            "cases": c["cases"],
            "agree": c["agree"],
            "differ": c["differ"],
            "error": c["error"],
            "buckets": {b: c[f"differ:{b}"] for b in BUCKETS},
            "row_buckets": {b: row_counts[concept][b] for b in BUCKETS},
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
        "suite": suite or report_suite(report),
        "suite_override": suite,
        "report_suite": report_suite(report),
        "report_label": report.get("suite"),
        "rulespecs": (report.get("provenance") or {}).get("rulespecs"),
        "engines": (report.get("engines") or {}).get("versions"),
        "mismatch_rows": declared,
        "classified_rows": placed,
        "unclassified_rows": unclassified[:max_case_ids],
        "unclassified_count": len(unclassified),
        "concepts_declared": concepts_declared,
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
    """Case by case over the cases of both reports.

    A case only in the after report counts as ``new_after`` and, when it
    differs or errors there, as newly differ or newly error; a case only in
    the before report counts as ``missing_after``. A case that differs on
    both sides but moves from an explained bucket (a, b, c) to ``d`` counts
    as ``newly_unexplained``; one that moves from ``error`` to a difference
    counts as ``error_to_differ``.
    """
    out = {}
    b_states, a_states = before["case_states"], after["case_states"]
    concepts = list(before["outputs"]) + [
        c for c in after["outputs"] if c not in before["outputs"]
    ]
    for concept in concepts:
        suffix = "|" + concept
        keys = sorted({k for k in (*b_states, *a_states) if k.endswith(suffix)})
        newly_differ, newly_agree, still, newly_error, missing, new = (
            [],
            [],
            [],
            [],
            [],
            [],
        )
        newly_unexplained, error_to_differ = [], []
        for k in keys:
            b, a = b_states.get(k), a_states.get(k)
            if a is None:
                missing.append(k)
                continue
            if b is None:
                new.append(k)
            b_differ = bool(b and b.startswith("differ"))
            a_differ = a.startswith("differ")
            if a_differ and not b_differ and b != "error":
                newly_differ.append(k)
            if b_differ and a == "agree":
                newly_agree.append(k)
            if b_differ and a_differ:
                still.append(k)
                if b != "differ:d" and a == "differ:d":
                    newly_unexplained.append(k)
            if b == "error" and a_differ:
                error_to_differ.append(k)
            if a == "error" and b != "error":
                newly_error.append(k)
        b_out = before["outputs"].get(concept, {})
        a_out = after["outputs"].get(concept, {})
        out[concept] = {
            "agree_before": b_out.get("agree"),
            "agree_after": a_out.get("agree"),
            "newly_differ": len(newly_differ),
            "newly_agree": len(newly_agree),
            "still_differ": len(still),
            "newly_error": len(newly_error),
            "missing_after": len(missing),
            "new_after": len(new),
            "newly_unexplained": len(newly_unexplained),
            "error_to_differ": len(error_to_differ),
            "newly_differ_case_ids": [
                k.split("|", 1)[0] for k in newly_differ[:max_case_ids]
            ],
            "newly_unexplained_case_ids": [
                k.split("|", 1)[0] for k in newly_unexplained[:max_case_ids]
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
        if res.get("suite_override"):
            lines += [
                f"Suite set with `--suite`; the report says `{res.get('report_suite')}` "
                f"(label `{res.get('report_label')}`).",
                "",
            ]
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
                output = f" `{row['output']}`" if row.get("output") is not None else ""
                lines.append(
                    f"  - unexplained `{row['case_id']}`{output} {row['kind']}: Axiom {row['axiom']} vs counterpart "
                    f"{row['counterpart']} ({row['reason']})"
                )
            if o["unexplained_count"] > len(o["unexplained"]):
                lines.append(
                    f"  - and {o['unexplained_count'] - len(o['unexplained'])} more unexplained"
                )
        for row in res.get("unclassified_rows") or []:
            lines.append(
                f"- unclassified row `{row['case_id']}` {_short(row['concept'])} ({row['reason']})"
            )
        extra = res.get("unclassified_count", 0) - len(
            res.get("unclassified_rows") or []
        )
        if extra > 0:
            lines.append(f"- and {extra} more unclassified rows")
        for text, n in res.get("errors") or []:
            lines.append(f"- error x{n}: `{text}`")
        lines.append("")
    if comparison:
        lines += [
            "#### Before and after, same cases",
            "",
            "| output | agree before | agree after | newly differ | newly agree | still differ | newly unexplained | newly error | error to differ | new after | missing after |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for concept, c in comparison.items():
            lines.append(
                f"| {_short(concept)} | {c['agree_before']} | {c['agree_after']} | {c['newly_differ']} | "
                f"{c['newly_agree']} | {c['still_differ']} | {c['newly_unexplained']} | "
                f"{c['newly_error']} | {c['error_to_differ']} | "
                f"{c['new_after']} | {c['missing_after']} |"
            )
        lines.append("")
    return "\n".join(lines)


def exit_code(results: Sequence[Mapping[str, Any]]) -> int:
    """2 when a mismatch row is left unclassified; 1 when a difference is
    unexplained or a case errors; 0 when every row is explained."""
    if any(res.get("unclassified_count") for res in results):
        return 2
    for res in results:
        if not res["outputs"]:
            return 2
        for o in res["outputs"].values():
            if o["buckets"]["d"] or o["row_buckets"]["d"] or o["error"]:
                return 1
    return 0
