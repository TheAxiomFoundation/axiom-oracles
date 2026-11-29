#!/usr/bin/env python
"""Bundle every dashboard report (minus per-case rows) into overview.json.

The front page previously fetched all manifest reports sequentially —
206 requests, 23.7 MB — of which 13.5 MB was embedded `cases` arrays that
no overview surface reads (the household drill lazy-loads its own chunked
artifacts under /data/cases/<suite>/ and never falls back to the embedded
rows). This bundle carries everything else (aggregates, summary,
mismatches, concepts, engines, provenance) in ONE fetch.

A report over a population whose individual records stay out of public data
(``axiom_oracles.comparison.record_level``, e.g. the enhanced FRS), judged by
its payload, its suite and its manifest name as the dashboard writer judges
it (``named_report_withholds_records``), is bundled
from an allowlist instead (``withheld_entry``): suite metadata, pins, and
aggregate counts and rates, with its per-record rows (cases, mismatches,
returned values and per-record errors) emptied and their error count kept.
A field this script does not list never reaches the bundle for such a report.

`--check` rebuilds the bundle from the committed reports and requires the
committed overview to equal it exactly — content, not file sizes. A
size-based check let a regenerated panel report with a byte-length-
identical predecessor ship a stale overview silently (sol stack review
r4: the UI preferentially consumes this bundle, so it carried a
superseded dispositioned block while every size matched).
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from axiom_oracles.comparison.record_level import (  # noqa: E402
    RECORD_LEVEL_KEYS,
    named_report_withholds_records,
)

DATA = REPO_ROOT / "dashboard" / "public" / "data"
OUT = DATA / "overview.json"

#: Top-level fields a withheld report's entry keeps: suite metadata, pins
#: (provenance, dataset identity) and aggregates. ``summary`` is filtered too.
WITHHELD_ENTRY_FIELDS = frozenset(
    {
        "aggregates",
        "case_count",
        "concepts",
        "dataset_identity",
        "engines",
        "locales",
        "period",
        "population",
        "projection_notes",
        "provenance",
        "scenario_count",
        "schema_version",
        "scope",
        "suite",
        "summary",
        "title",
        "tolerance",
        "validation_period",
        "validation_year",
    }
)

#: Summary fields a withheld report's entry keeps: counts and rates, and
#: their breakdowns by concept, kind, scenario and engine.
WITHHELD_SUMMARY_FIELDS = frozenset(
    {
        "alarms",
        "comparison_count",
        "error_case_count",
        "error_count",
        "errors_by_engine",
        "known_policyengine_divergence_count",
        "match_count",
        "match_rate",
        "mismatch_count",
        "mismatches_by_concept",
        "mismatches_by_kind",
        "mismatches_by_scenario",
        "sample_size",
        "stored_mismatch_example_count",
        "true_mismatch_count",
        "unclassified_count",
        "weighted",
        "dispositioned",
    }
)

#: Fields of a withheld report's ``summary.dispositioned`` block: its counts
#: and rates, never its entry lists or the pointer to the unpublished report.
WITHHELD_DISPOSITIONED_FIELDS = frozenset(
    {
        "counts",
        "dispositions_file",
        "explained_rate",
        "raw_match_rate",
        "schema_version",
        "unexplained_count",
    }
)


def _kept(block: object, fields: frozenset) -> object:
    if not isinstance(block, dict):
        return block
    return {key: value for key, value in block.items() if key in fields}


def withheld_entry(report: dict) -> dict:
    """The overview entry of a report whose individual records stay unpublished.

    It is built from the allowlists above, not by deleting known row keys,
    so a field a writer adds later stays out until it is listed here. Each
    per-record list the report carries besides ``cases`` (mismatches,
    returned values, per-record errors) is kept as an empty list, so the
    entry's shape is unchanged. When any of them held rows,
    ``record_level_rows_withheld`` says so, and ``error_count`` keeps the
    number of per-record errors when there were any.
    """

    entry = {key: report[key] for key in WITHHELD_ENTRY_FIELDS if key in report}
    if "summary" in entry:
        summary = _kept(entry["summary"], WITHHELD_SUMMARY_FIELDS)
        if isinstance(summary, dict) and "dispositioned" in summary:
            summary["dispositioned"] = _kept(
                summary["dispositioned"], WITHHELD_DISPOSITIONED_FIELDS
            )
        entry["summary"] = summary
    stripped = False
    for key in RECORD_LEVEL_KEYS:
        if key == "cases" or key not in report:
            continue
        entry[key] = []
        stripped = stripped or bool(report[key])
    if stripped:
        entry["record_level_rows_withheld"] = True
    errors = report.get("errors")
    if isinstance(errors, list) and errors:
        entry["error_count"] = len(errors)
    return entry


def build() -> dict:
    manifest = json.loads((DATA / "manifest.json").read_text())
    reports = []
    sources = {}
    for name in manifest.get("reports", []):
        path = DATA / name
        if not path.exists():
            continue
        payload = path.read_bytes()
        report = json.loads(payload)
        # The dashboard writer's inputs: payload, suite and file name. An
        # FRS-named report without population metadata is withheld too.
        if named_report_withholds_records(report, name):
            report = withheld_entry(report)
        else:
            report.pop("cases", None)
        report["file"] = name
        reports.append(report)
        sources[name] = hashlib.sha256(payload).hexdigest()
    return {"schema": "axiom.dashboard_overview.v1", "sources": sources, "reports": reports}


def _serialize(bundle: dict) -> str:
    return json.dumps(bundle, sort_keys=True) + "\n"


def main() -> int:
    check = "--check" in sys.argv
    bundle = build()
    if check:
        if not OUT.exists():
            print("overview.json missing; run scripts/generate_dashboard_overview.py")
            return 1
        # Raw-byte equality against the canonical serialization this script would
        # write. Parsed-value equality was not type-strict — Python's
        # `1 == True` accepted a numeric-to-boolean bundle edit (sol stack
        # review r5). Raw bytes, not read_text(): text-mode reads apply
        # universal-newline translation, so a text comparison accepted a
        # terminal LF -> CRLF rewrite of the bundle (sol stack review r6).
        if OUT.read_bytes() != _serialize(bundle).encode("utf-8"):
            print(
                "overview.json is stale (bytes differ from the canonical "
                "serialization of a fresh rebuild of the committed "
                "reports); run scripts/generate_dashboard_overview.py"
            )
            return 1
        print(f"overview OK: {len(bundle['reports'])} reports bundled")
        return 0
    # write_bytes for symmetry with the --check comparison: text-mode
    # writes translate "\n" to os.linesep, which would self-invalidate the
    # bundle on platforms where that is CRLF.
    OUT.write_bytes(_serialize(bundle).encode("utf-8"))
    size = OUT.stat().st_size / 1e6
    print(f"wrote overview.json: {len(bundle['reports'])} reports, {size:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
