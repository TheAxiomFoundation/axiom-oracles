"""Which comparison populations may publish individual records.

A comparison over survey microdata compares real survey records. Its
aggregates may be published, but no single record's case row, mismatch row or
returned value may enter public content: the dashboard data tree, its case
chunks, the overview bundle, or a CI workflow artifact. Every writer of that
content applies this one rule.

The rule is keyed by the population dataset a report or comparison config
names. It fails closed for the Family Resources Survey family: a name with an
``frs``, ``efrs`` or ``ukfrs`` token (``UKFRS2023`` and ``frs2023`` too), or
one naming the Family Resources Survey, is withheld even when it is not listed
in :data:`WITHHELD_POPULATIONS`. Case ids the enhanced-FRS adapter writes
(``uk-efrs-``) mark a report as withheld too.

This module imports only the standard library, so a workflow step that has
not installed the package can load it by path.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

#: Population names whose individual records stay out of public content.
WITHHELD_POPULATIONS = frozenset({"enhanced-frs"})

#: Report keys that hold one row per record: case rows, mismatch rows,
#: returned values, and per-record errors (the enhanced-FRS bridge records
#: each failed record with its case id).
RECORD_LEVEL_KEYS = ("cases", "mismatches", "observed_outputs", "errors")

#: Case-id prefix the enhanced-FRS adapter gives every survey record.
WITHHELD_CASE_ID_PREFIX = "uk-efrs-"

# ``frs``/``efrs``/``ukfrs`` as a word, digits allowed beside it:
# "enhanced_frs_2023_24", "frs-2023", "frs2023", "uk-efrs", "UKFRS2023", but
# not a longer word that merely contains the letters.
_FRS_FAMILY = re.compile(r"(?<![a-z])(?:uk)?e?frs(?![a-z])")
_FRS_PHRASES = ("familyresources", "enhancedfrs")

# Fields of a dataset block that name its population: a report's own
# ``dataset_identity`` and the ``provenance.dataset`` block run_comparison.py
# and backfill_report_provenance.py stamp (``population`` there, or the
# pinned artifact's ``filename``).
_DATASET_NAME_FIELDS = ("population", "dataset", "filename")


def population_withholds_records(name: object) -> bool:
    """Whether a population or dataset name keeps its records unpublished."""

    if not isinstance(name, str):
        return False
    lowered = name.strip().lower()
    if lowered in WITHHELD_POPULATIONS or _FRS_FAMILY.search(lowered):
        return True
    compact = re.sub(r"[^a-z0-9]+", "", lowered)
    return any(phrase in compact for phrase in _FRS_PHRASES)


def _case_ids(report: Mapping) -> list[object]:
    ids: list[object] = []
    for key in RECORD_LEVEL_KEYS:
        rows = report.get(key)
        if isinstance(rows, list):
            ids.extend(row.get("case_id") for row in rows if isinstance(row, Mapping))
    return ids


def _dataset_names(block: object) -> list[object]:
    if not isinstance(block, Mapping):
        return []
    return [block.get(field) for field in _DATASET_NAME_FIELDS]


def _report_population_names(report: Mapping) -> list[object]:
    names: list[object] = [report.get("population"), report.get("dataset")]
    names.extend(_dataset_names(report.get("dataset_identity")))
    provenance = report.get("provenance")
    if isinstance(provenance, Mapping):
        names.extend(_dataset_names(provenance.get("dataset")))
    # A unified record (de_unified_comparison.py) names its population in
    # its tuple, as an id or as a pinned block carrying one.
    record_tuple = report.get("tuple")
    population = record_tuple.get("population") if isinstance(record_tuple, Mapping) else None
    names.append(population.get("id") if isinstance(population, Mapping) else population)
    cases = report.get("cases")
    for case in cases if isinstance(cases, list) else ():
        metadata = case.get("metadata") if isinstance(case, Mapping) else None
        if isinstance(metadata, Mapping):
            names.extend([metadata.get("population"), metadata.get("dataset")])
    return names


def report_withholds_records(report: object) -> bool:
    """Whether a comparison report's per-record rows must stay unpublished."""

    if not isinstance(report, Mapping):
        return False
    if any(population_withholds_records(name) for name in _report_population_names(report)):
        return True
    return any(
        isinstance(case_id, str) and case_id.startswith(WITHHELD_CASE_ID_PREFIX)
        for case_id in _case_ids(report)
    )


def config_withholds_records(config: object) -> bool:
    """Whether a comparison config runs over a withheld population.

    Besides the population and dataset it names, a config whose own name,
    report basename or dashboard suite carries an FRS-family token is withheld
    too, so a config that forgets its population label still fails closed.
    """

    if not isinstance(config, Mapping):
        return False
    runner = config.get("runner")
    runner = runner if isinstance(runner, Mapping) else {}
    parameters = runner.get("parameters")
    parameters = parameters if isinstance(parameters, Mapping) else {}
    artifacts = config.get("artifacts")
    artifacts = artifacts if isinstance(artifacts, Mapping) else {}
    dashboard = config.get("dashboard")
    dashboard = dashboard if isinstance(dashboard, Mapping) else {}
    names = (
        config.get("population"),
        config.get("dataset"),
        runner.get("type"),
        parameters.get("population"),
        parameters.get("dataset"),
        config.get("name"),
        artifacts.get("report_basename"),
        dashboard.get("suite"),
        dashboard.get("filename"),
    )
    return any(population_withholds_records(name) for name in names)


def without_record_level_rows(report: Mapping) -> dict:
    """A copy of ``report`` whose per-record rows are emptied.

    Each key of :data:`RECORD_LEVEL_KEYS` that holds rows becomes an empty
    list, and ``record_level_rows_withheld`` says so. A report that holds no
    such rows comes back unchanged, so a row-free copy keeps its bytes.
    """

    copy = dict(report)
    stripped = False
    for key in RECORD_LEVEL_KEYS:
        if copy.get(key):
            copy[key] = []
            stripped = True
    if stripped:
        copy["record_level_rows_withheld"] = True
    return copy
