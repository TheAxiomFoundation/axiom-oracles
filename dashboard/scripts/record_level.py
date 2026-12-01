"""Which comparison populations may publish individual records.

A comparison over survey microdata compares real survey records. Its
aggregates may be published, but no single record's row may enter public
content: no case, mismatch, returned value, error or native divergence
(:data:`RECORD_LEVEL_KEYS`), case chunk or per-case selector.

These writers apply the rule before they write:

* ``scripts/run_comparison.py``: the dashboard copy and its case chunks
  (``_write_dashboard_report``), the full report (only an untracked,
  git-ignored file directly inside a real ``reports/``, staged privately
  until classified), the canonical record, ``--from-report`` and ``--list``
  (a withheld config must declare ``ci: manual``);
* ``scripts/emit_case_artifacts.py``: no case chunks for a withheld suite;
* ``scripts/emit_disposition_artifacts.py``: no per-case selectors in a
  withheld suite's disposition mirror;
* ``scripts/generate_dashboard_overview.py``: overview entries without rows;
* ``scripts/apply_dispositions.py`` and
  ``scripts/backfill_report_provenance.py``: their in-place rewrites empty a
  withheld report's rows;
* ``scripts/bind_dispositions.py``: no ``pinned`` values or per-case
  selectors in the tracked dispositions file of a suite withheld by its
  name, a config, an entry's case id, a dashboard copy (or a dashboard file
  it cannot read), or the report it binds against;
* ``scripts/generate_affected_map.py``, ``scripts/snap_qc_replay.py``, and the
  discover step of
  ``.github/workflows/comparisons.yml``: a withheld config is never
  dispatched to CI.

`publication_problems` checks the data bytes at the publication boundary.
The Git adapter in ``scripts/oracle_data.py`` checks generated data in
``prepare``, ``materialize``, ``publish``, ``snapshot``, and ``check-tree``.
The staged-file adapter checks dashboard/public/data before a build.
``scripts/check_record_level_artifacts.py`` checks the weekly report artifacts,
the affected-rerun bundles and the SNAP QC replay reports and bundles. Dashboard case
indexes and disposition selectors also use the suite identity established
elsewhere in the same data. The writer guards above apply before those checks.

The policy reads names, dataset identity, case ids and the presence of rows.
It does not inspect row values or arbitrary text such as logs.

The rule is keyed by the population dataset a report or comparison config
names. It fails closed for the Family Resources Survey family: a name with an
``frs``, ``efrs`` or ``ukfrs`` token (``UKFRS2023`` and ``frs2023`` too), or
one naming the Family Resources Survey, is withheld even when it is not listed
in :data:`WITHHELD_POPULATIONS`. Case ids the enhanced-FRS adapter writes
(``uk-efrs-``) mark a report as withheld too.

The enhanced FRS also goes by its current name, Populace UK: the Microcosm
artifact ``policyengine/populace-uk-private`` (``populace_uk_2023.h5``,
revisions ``populace-uk-...``) that the ``uk-populace-compare`` encoder
command loads. A name with both a ``uk`` and a ``populace`` token is withheld,
and so is a dataset block the Populace loader stamps for country ``uk``
(``axiom_oracles/bridges/population.py``), however it resolved: pinned, a
local override or the unpinned escape hatch. ``populace-us`` and the US
``*-populace`` suites stay published.

This module imports only the standard library, so a workflow step that has
not installed the package can load it by path.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
from collections.abc import Mapping
from pathlib import Path

#: Population names whose individual records stay out of public content.
WITHHELD_POPULATIONS = frozenset({"enhanced-frs"})

#: Report keys that hold one row per record: case rows, mismatch rows,
#: returned values, per-record errors (the enhanced-FRS bridge records each
#: failed record with its case id), and the enhanced-FRS bridge's native
#: ``oracle_divergences`` (one row per record and output, with both engines'
#: values: ``axiom_oracles/bridges/efrs_uk.py``, ``UKEFRSOracleDivergence``).
#: The report writers read for this list: ``efrs_uk.py``
#: (``UKEFRSComparisonReport``: ``mismatches``, ``oracle_divergences``,
#: ``errors``; its coverage reports' ``activity`` and ``missing_variables``
#: are per-variable), ``tax_populace.py`` (``mismatches``,
#: ``observed_outputs``, ``errors``), ``us_populace.py`` (``mismatches``,
#: ``errors``), ``snap_qc_compare.py`` and ``state_tax_populace_runner.py``
#: (``cases``), and ``scripts/run_comparison.py``'s v2 adaptation (``cases``,
#: ``mismatches``, ``observed_outputs``, ``errors``).
RECORD_LEVEL_KEYS = ("cases", "mismatches", "observed_outputs", "errors", "oracle_divergences")

#: Case-id prefix the enhanced-FRS adapter gives every survey record.
WITHHELD_CASE_ID_PREFIX = "uk-efrs-"

# ``frs``/``efrs``/``ukfrs`` as a word, digits allowed beside it:
# "enhanced_frs_2023_24", "frs-2023", "frs2023", "uk-efrs", "UKFRS2023", but
# not a longer word that merely contains the letters.
_FRS_FAMILY = re.compile(r"(?<![a-z])(?:uk)?e?frs(?![a-z])")
_FRS_PHRASES = ("familyresources", "enhancedfrs")

# Populace UK, the enhanced FRS's current name: a ``uk`` token beside a
# ``populace`` token ("populace-uk-private", "populace_uk_2023.h5",
# "uk-populace-compare", "uk-tax-benefits-populace"), or a compact form as a
# token of its own ("PopulaceUK", "ukpopulace2023"). A token is bounded by
# anything but a letter, so "nonpopulace-uk-x" names no Populace UK.
_UK_TOKEN = re.compile(r"(?<![a-z])uk(?![a-z])")
_POPULACE_TOKEN = re.compile(r"(?<![a-z])populace(?![a-z])")
_POPULACE_UK_COMPACT = re.compile(r"(?<![a-z])(?:populaceuk|ukpopulace)(?![a-z])")

# Fields of a dataset block that name its population: a report's own
# ``dataset_identity`` and the ``provenance.dataset`` block run_comparison.py
# and backfill_report_provenance.py stamp (``population`` there, or the
# pinned artifact's ``filename``, ``repo_id`` and ``revision``).
_DATASET_NAME_FIELDS = ("population", "dataset", "filename", "repo_id", "revision")

#: Country values the Populace loader records for the UK artifact.
_UK_COUNTRIES = frozenset({"uk", "gb"})

#: ``source`` values the Populace loader records
#: (``axiom_oracles/bridges/population.py``: pinned, local-override, unpinned).
_POPULACE_SOURCES = frozenset({"pinned", "local-override", "unpinned"})


def population_withholds_records(name: object) -> bool:
    """Whether a population or dataset name keeps its records unpublished."""

    if not isinstance(name, str):
        return False
    lowered = name.strip().lower()
    if lowered in WITHHELD_POPULATIONS or _FRS_FAMILY.search(lowered):
        return True
    if _POPULACE_TOKEN.search(lowered) and _UK_TOKEN.search(lowered):
        return True
    if _POPULACE_UK_COMPACT.search(lowered):
        return True
    compact = re.sub(r"[^a-z0-9]+", "", lowered)
    return any(phrase in compact for phrase in _FRS_PHRASES)


def _dataset_withholds_records(block: object) -> bool:
    """Whether a dataset block names a withheld population.

    Besides the names in :data:`_DATASET_NAME_FIELDS`, a block whose
    ``country`` is the UK and that the Populace loader stamped is withheld:
    a pinned load names ``populace-uk-...`` only in its revision, a local
    override records a bare path and digest, and the unpinned escape hatch
    records only a year.
    """

    if not isinstance(block, Mapping):
        return False
    if any(population_withholds_records(block.get(field)) for field in _DATASET_NAME_FIELDS):
        return True
    country = block.get("country")
    if not isinstance(country, str) or country.strip().lower() not in _UK_COUNTRIES:
        return False
    source = block.get("source")
    if isinstance(source, str) and source.strip().lower() in _POPULACE_SOURCES:
        return True
    return any(
        isinstance(block.get(field), str) and _POPULACE_TOKEN.search(block[field].lower())
        for field in ("path", *_DATASET_NAME_FIELDS)
    )


def _names_withheld_population(value: object) -> bool:
    """A population or dataset given by name, or as a block naming one.

    A block is read as a dataset block, and by its ``id`` or ``name``.
    """

    if isinstance(value, Mapping):
        return _dataset_withholds_records(value) or any(
            population_withholds_records(value.get(key)) for key in ("id", "name")
        )
    return population_withholds_records(value)


def _report_dataset_blocks(report: Mapping) -> list[object]:
    """A report's own ``dataset_identity`` and its stamped ``provenance.dataset``."""

    blocks: list[object] = [report.get("dataset_identity")]
    provenance = report.get("provenance")
    if isinstance(provenance, Mapping):
        blocks.append(provenance.get("dataset"))
    return blocks


def _report_population_names(report: Mapping) -> list[object]:
    names: list[object] = [report.get("population"), report.get("dataset")]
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
    if report.get("record_level_source_withheld") is True:
        return True
    if any(_names_withheld_population(name) for name in _report_population_names(report)):
        return True
    if any(_dataset_withholds_records(block) for block in _report_dataset_blocks(report)):
        return True
    # Every row under a record-level key is read as a case row: its case id
    # (``case_id`` or ``id``), population, metadata and dataset block.
    return any(
        case_row_withholds_records(row)
        for key in RECORD_LEVEL_KEYS
        if isinstance(report.get(key), list)
        for row in report[key]
    )


def case_row_withholds_records(row: object) -> bool:
    """Whether one case row marks a withheld population.

    The row is a report's ``cases`` entry or a dashboard case-chunk row
    (``scripts/emit_case_artifacts.py``, whose case id is ``id``). Its case
    id with the enhanced-FRS adapter's prefix, a population or dataset it or
    its ``metadata`` names, or a ``dataset_identity`` block it carries marks
    one.
    """

    if not isinstance(row, Mapping):
        return False
    if any(
        isinstance(row.get(key), str) and row[key].startswith(WITHHELD_CASE_ID_PREFIX)
        for key in ("case_id", "id")
    ):
        return True
    names = [row.get("population"), row.get("dataset")]
    metadata = row.get("metadata")
    if isinstance(metadata, Mapping):
        names.extend([metadata.get("population"), metadata.get("dataset")])
    if any(_names_withheld_population(name) for name in names):
        return True
    return _dataset_withholds_records(row.get("dataset_identity"))


def _name_parts(name: object) -> list[object]:
    """Each directory and the file of a relative name, without ``.json``."""

    if not isinstance(name, str):
        return [name]
    return [part.removesuffix(".json") for part in name.replace("\\", "/").split("/")]


def named_report_withholds_records(report: object, *names: object) -> bool:
    """Whether a report, under the names it is published by, keeps its rows unpublished.

    Besides :func:`report_withholds_records` over the payload, the report's
    own ``suite`` and each given name (a file or manifest name relative to
    its data root, each directory and the file read on its own without a
    ``.json`` suffix, or a dashboard suite) can mark a withheld population,
    so an FRS-named report with no population metadata, or one under an
    FRS-named directory, is withheld too. These are the inputs the dashboard
    writer (``scripts/run_comparison.py``, ``_write_dashboard_report``)
    classifies.
    """

    if report_withholds_records(report):
        return True
    suite = report.get("suite") if isinstance(report, Mapping) else None
    return any(
        population_withholds_records(part)
        for name in (suite, *names)
        for part in _name_parts(name)
    )


def config_withholds_records(config: object) -> bool:
    """Whether a comparison config runs over a withheld population.

    Besides the population and dataset it names, a config whose own name,
    report basename or dashboard suite carries an FRS-family or Populace UK
    token is withheld too, so a config that forgets its population label
    still fails closed. Its runner parameters are read as a dataset block as
    well: a Populace UK ``repo_id``, ``revision`` or ``filename``, or a
    ``country: uk`` Populace source, marks it.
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
    return any(population_withholds_records(name) for name in names) or (
        _dataset_withholds_records(parameters)
    )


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


#: Distinct from JSON null, which is a valid document.
UNREADABLE_JSON = object()
DASHBOARD_PREFIX = "dashboard/public/data/"
AFFECTED_MAP = "comparisons/affected_map.json"


def is_json_path(path: str) -> bool:
    return path.lower().endswith(".json")


def publication_document(content: bytes) -> object:
    """Decode JSON, also covering what a browser can read with UTF-8 replacement."""

    try:
        return json.loads(content)
    except (ValueError, RecursionError):
        try:
            return json.loads(content.decode("utf-8-sig", errors="replace"))
        except (ValueError, RecursionError):
            return UNREADABLE_JSON


def _config_names(affected: object) -> dict[str, list[object]]:
    names: dict[str, list[object]] = {}
    suites = affected.get("suites") if isinstance(affected, dict) else None
    for entry in suites if isinstance(suites, list) else ():
        if isinstance(entry, dict) and isinstance(entry.get("suite"), str):
            names.setdefault(entry["suite"], []).extend([entry.get("report"), entry.get("source")])
    return names


def _report_stem(name: object) -> str | None:
    return name.rsplit("/", 1)[-1].removesuffix(".json") if isinstance(name, str) else None


def _report_entries(document: object):
    if isinstance(document, dict):
        yield document, None
        bundled = document.get("reports")
        entries = bundled if isinstance(bundled, list) else ()
    else:
        entries = document if isinstance(document, list) else ()
    for entry in entries:
        if isinstance(entry, dict):
            yield entry, entry.get("file")


def _mirror_problems(
    path: str,
    mirror: object,
    *,
    name: str,
    associated_withheld,
) -> str | None:
    if isinstance(mirror, dict):
        suite = mirror.get("suite")
        entries = mirror.get("entries")
    else:
        suite = None
        entries = mirror
    stem = name.removesuffix(".json")
    selectors = [
        entry["cases"]
        for entry in (entries if isinstance(entries, list) else ())
        if isinstance(entry, dict) and entry.get("cases")
    ]
    withheld = (
        named_report_withholds_records({}, name, suite)
        or associated_withheld(stem, suite)
        or any(
            case_row_withholds_records({"id": case_id})
            for selector in selectors if isinstance(selector, list)
            for case_id in selector
        )
    )
    if withheld and not isinstance(mirror, dict):
        return f"{path}: unreadable disposition mirror of a withheld population"
    if withheld and selectors:
        return f"{path}: per-case selectors of a withheld population"
    return None


def publication_problems(
    documents: Mapping[str, object],
    *,
    dashboard_prefix: str = DASHBOARD_PREFIX,
    full_reports: bool = False,
    affected_map: object = None,
) -> list[str]:
    """Check the decoded file set that will be exposed.

    Paths are relative to the publication root and include non-JSON case
    artifacts with a None value. The dashboard's manifest, case groups and
    disposition mirrors have additional checks. Uploads of a leg's full
    reports preserve the stricter rule that a withheld report must stay private.
    """
    config_names = _config_names(affected_map)
    withheld_suites: set[str] = set()
    withheld_reports: set[str] = set()
    problems: list[str] = []
    cases: dict[str, list[str]] = {}
    mirrors: dict[str, str] = {}
    for path, document in sorted(documents.items()):
        case_file = False
        if path.startswith(dashboard_prefix):
            name = path[len(dashboard_prefix):]
            area, _, rest = name.partition("/")
            if area == "cases" and rest:
                case_file = True
                cases.setdefault(rest.split("/", 1)[0], []).append(path)
            elif area == "dispositions" and rest and is_json_path(path):
                mirrors[path] = rest
        if not is_json_path(path):
            if not case_file and named_report_withholds_records({}, path):
                problems.append(f"{path}: name of a withheld population")
            continue
        if document is UNREADABLE_JSON:
            problems.append(f"{path}: JSON the record-level rule cannot parse to clear")
            continue
        if not case_file and isinstance(document, list) and (
            (bool(document) or full_reports) and named_report_withholds_records({}, path)
            or any(case_row_withholds_records(row) for row in document)
        ):
            problems.append(f"{path}: non-empty list of a withheld population")
        for report, file in _report_entries(document):
            if not named_report_withholds_records(report, path, file):
                continue
            stem = _report_stem(file if isinstance(file, str) else path)
            withheld_reports.add(stem)
            if isinstance(report.get("suite"), str):
                withheld_suites.add(report["suite"])
            rows = [key for key in RECORD_LEVEL_KEYS if report.get(key)]
            label = f"{path} entry {file}" if isinstance(file, str) else path
            if rows:
                problems.append(f"{label}: record-level {', '.join(rows)} of a withheld population")
            elif full_reports:
                problems.append(f"{path}: report of a withheld population")
        if full_reports and not isinstance(document, (dict, list)) and (
            named_report_withholds_records({}, path)
        ):
            problems.append(f"{path}: name of a withheld population")

    def affected_withheld(suites):
        return any(
            named_report_withholds_records({}, *config_names.get(suite, ()))
            for suite in suites if isinstance(suite, str)
        )

    for directory, paths in sorted(cases.items()):
        suites = {directory}
        sources = {directory}
        withheld = False
        for path in paths:
            document = documents[path]
            withheld |= named_report_withholds_records(document, path)
            if isinstance(document, dict):
                suite, source = document.get("suite"), document.get("source")
                if isinstance(suite, str):
                    suites.add(suite)
                sources.add(_report_stem(source))
                withheld |= named_report_withholds_records({}, source)
            elif isinstance(document, list):
                withheld |= any(case_row_withholds_records(row) for row in document)
            elif document is UNREADABLE_JSON:
                withheld = True
        names = suites | sources
        if withheld or names & (withheld_suites | withheld_reports) or affected_withheld(suites):
            withheld_suites.update(suites)
            problems.extend(f"{path}: case artifacts of a withheld population" for path in paths)

    def associated_withheld(*suites):
        return any(isinstance(s, str) and s in withheld_suites for s in suites) or (
            affected_withheld(suites)
        )

    for path, name in mirrors.items():
        document = documents[path]
        if document is not UNREADABLE_JSON:
            problem = _mirror_problems(
                path, document, name=name, associated_withheld=associated_withheld
            )
            if problem:
                problems.append(problem)

    manifest_path = dashboard_prefix + "manifest.json"
    manifest = documents.get(manifest_path)
    listed = manifest.get("reports") if isinstance(manifest, dict) else None
    for name in listed if isinstance(listed, list) else ():
        if (
            isinstance(name, str)
            and named_report_withholds_records({}, name)
            and dashboard_prefix + name not in documents
        ):
            problems.append(
                f"{manifest_path} lists {name}, a withheld population's report the tree does not hold"
            )
    return list(dict.fromkeys(problems))


def staged_publication_problems(
    root: Path,
    *,
    members: list[Path] | None = None,
    dashboard_prefix: str = DASHBOARD_PREFIX,
    full_reports: bool = False,
    require_report: bool = False,
    affected_map: object = None,
) -> list[str]:
    """Run the policy on files as staged, refusing links and traversal errors.

    With no explicit members, check the entire directory, including hidden files.
    """
    documents: dict[str, object] = {}
    problems: list[str] = []

    def read(path: Path) -> None:
        name = path.relative_to(root).as_posix()
        try:
            mode = path.lstat().st_mode
            if not stat.S_ISREG(mode):
                problems.append(f"{name}: not a regular publication file")
                return
            documents[name] = publication_document(path.read_bytes()) if is_json_path(name) else None
        except OSError:
            problems.append(f"{name}: cannot read publication file")

    def walk_error(_error: OSError) -> None:
        problems.append("cannot enumerate publication directory")

    if root.is_symlink() or not root.is_dir():
        return ["publication directory is missing or is not a real directory"]
    if members is None:
        for directory, dirs, files in os.walk(root, onerror=walk_error):
            path = Path(directory)
            for child in dirs:
                if (path / child).is_symlink():
                    read(path / child)
            for child in files:
                read(path / child)
    else:
        for path in members:
            read(path)

    if require_report and not any(
        isinstance(document, dict) and isinstance(document.get("suite"), str)
        for document in documents.values()
    ):
        problems.append("publication has no comparison report to clear its replay log")
    map_path = next(
        (name for name in (AFFECTED_MAP, "files/" + AFFECTED_MAP) if name in documents),
        None,
    )
    if map_path:
        affected_map = documents[map_path]
    return problems + publication_problems(
        documents, dashboard_prefix=dashboard_prefix, full_reports=full_reports,
        affected_map=affected_map,
    )


def staged_dashboard_problems(directory: Path, affected_map: Path | None = None) -> list[str]:
    """Check the dashboard files that the build will serve."""
    affected = None
    if affected_map is not None:
        try:
            affected = publication_document(affected_map.read_bytes())
        except FileNotFoundError:
            pass  # Dashboard-only bundles need no repository metadata.
        except OSError:
            affected = UNREADABLE_JSON
        if affected is UNREADABLE_JSON:
            return ["cannot read publication affected map"]
    return staged_publication_problems(directory, dashboard_prefix="", affected_map=affected)


def _main() -> int:
    parser = argparse.ArgumentParser(description="Check staged dashboard data before building")
    parser.add_argument("directory", type=Path)
    parser.add_argument("--affected-map", type=Path)
    args = parser.parse_args()
    problems = staged_dashboard_problems(args.directory, args.affected_map)
    for problem in problems:
        print(f"Record-level publication refused: {problem}", file=sys.stderr)
    return int(bool(problems))


if __name__ == "__main__":
    sys.exit(_main())
