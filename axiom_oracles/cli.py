from __future__ import annotations

from dataclasses import replace
import gc
import json
import os
import sys
from pathlib import Path
import tempfile

import click

from .adapters.accessnyc import (
    AccessNycApiRunner,
    AccessNycDroolsRunner,
    AccessNycPythonRunner,
)
from .adapters.axiom import (
    AxiomRulesRunner,
    US_TAX_ORACLE_BRIDGE_TARGET,
    US_TAX_ORACLE_IMPORTS,
    US_TAX_ORACLE_PROGRAM_RULES,
    US_SNAP_CO_COMPILED_ARTIFACT_PATH,
    US_SNAP_CO_COMPILED_ARTIFACT_SHA256,
    attach_axiom_snap_co_inputs,
    attach_axiom_tax_inputs,
    attach_axiom_tax_itemization_choice,
)
from .adapters.euromod import EuromodPlatformRunner
from .adapters.euromod.runner import parse_constant_overrides
from .adapters.policyengine import PolicyEngineRunner, PolicyEngineTaxsimRunner
from .adapters.prd import PrdPackageRunner
from .adapters.taxcalc import TaxCalcPackageRunner, attach_taxcalc_inputs
from .adapters.taxsim import TaxsimPackageRunner, attach_taxsim_inputs
from .adapters.taxsim import pins as taxsim_pins
from .audit.accessnyc_rules import audit_accessnyc_rules
from .comparison.comparator import Comparator, HouseholdComparison
from .comparison.mappings import (
    ProgramMapping,
    comparable_mappings,
    comparison_scope_for_targets,
    engine_targets_for_concepts,
    load_program_mappings,
    mappings_by_concept,
)
from .comparison.report import (
    FULL_CASE_INPUT_LIMIT,
    ComparisonReportAccumulator,
    build_comparison_report,
)
from .conformance.compositions import (
    AXIOM_RULESPEC_ROOT_ENV,
    load_composition,
    rulespec_imports_for_concepts,
)
from .core.case import Case, Concepts, canonical_concept_id
from .core.engine import EngineAdapter
from .core.geography import GeographyScope, scope_contains, scope_intersection
from .populations import load_populace_us_cases
from .populations.taxsim_csv import (
    TAXSIM_CSV_ENV_VAR,
    TAXSIM_CSV_SOURCE,
    TaxsimCsvError,
    parse_taxsim_csv_origin,
    read_taxsim_csv,
)
from .populations.populace_us import CaseUnit, CaseUnitSelector
from .suites import available_suites, load_suite


NYC_BENEFITS_DATASET_URL = (
    "https://data.cityofnewyork.us/resource/kvhd-5fmu.json?"
    "$select=program_code&$limit=5000"
)
DEFAULT_PERIOD = "2026-05"
# The macOS binary in the pinned policyengine-taxsim 2.30.0 release (the
# default pin profile, policyengine-taxsim-2.30.0)
# (taxsimtest-osx.exe, build 20260521; see adapters/taxsim/taxsim_pins.json)
# models law year 2026 rate schedules, the OBBBA standard deduction, childless
# EITC, and FICA/SECA, so TAXSIM comparisons default to the same 2026
# validation year as DEFAULT_PERIOD. The Linux binary in the same release
# (taxsimtest-linux.exe, build cdate-compdate) is a different NBER build that
# accepts law years 1960-2024 only, so `compare` refuses 2025 and 2026 on Linux
# before loading the population (_require_taxsim_law_year; each binary's range
# is pinned in taxsim_pins.json); 2024 is the last year a Linux host can pass,
# and the two builds differ even there (docs/policyengine-taxsim.md). Known
# 2026 gap in the
# macOS build, verified empirically: the qualifying-child credit machinery is
# absent at 2026 — CTC collapses to the $500 ODC path, ACTC and CDCC return
# zero, and the EITC ignores qualifying children, so a family with children
# gets the childless EITC (2025 models all of them, including the OBBBA $2,200
# CTC). Comparisons of child-credit concepts at 2026 must treat these TAXSIM
# values as an NBER gap, not evidence.
TAXSIM_DEFAULT_PERIOD = "2026"
MAX_CONSOLE_MISMATCHES = 50
EUROMOD_TO_AXIOM_INPUT_BRIDGE_METADATA_KEY = "euromod_to_axiom_input_bridge"

_SNAP_CONCEPTS = frozenset({Concepts.SNAP_BENEFIT, Concepts.SNAP_ELIGIBLE})
# Checked against the compiled election dependencies in test_axiom_itemization_selection.
_STATE_TAX_DEPENDENT_FEDERAL_TAX_CONCEPTS = frozenset(
    {
        Concepts.FEDERAL_INCOME_TAX,
        Concepts.TAXABLE_INCOME,
        Concepts.TAX_BEFORE_CREDITS,
        Concepts.CTC,
        Concepts.CDCC,
        Concepts.NONREFUNDABLE_CREDITS,
        Concepts.AMT,
    }
)


def _wants_snap(concept_ids: tuple[str, ...]) -> bool:
    return any(canonical_concept_id(c) in _SNAP_CONCEPTS for c in concept_ids)


def _wants_tax(concept_ids: tuple[str, ...]) -> bool:
    return any(c.startswith("us:tax/") for c in concept_ids)


def _wants_state_tax_dependent_federal_tax(concept_ids: tuple[str, ...]) -> bool:
    return any(c in _STATE_TAX_DEPENDENT_FEDERAL_TAX_CONCEPTS for c in concept_ids)


def _needs_axiom_tax_itemization_choice(concept_ids: tuple[str, ...]) -> bool:
    return (
        Concepts.STATE_INCOME_TAX in concept_ids
        or _wants_state_tax_dependent_federal_tax(concept_ids)
    )


def _rulespec_imports_for_concepts(concept_ids: tuple[str, ...]) -> tuple[str, ...]:
    # Single-sourced with the recorded per-suite compositions so the committed
    # record (conformance/compositions/<jur>.yaml) describes exactly the
    # import-set this runner builds.
    return rulespec_imports_for_concepts(concept_ids)


def _echo_resolved_axiom_composition(
    suite_name: str,
    engines: set[str],
    axiom_program: Path | None,
) -> None:
    """Surface the recorded runnable program the axiom leg composes.

    When ``--axiom-program`` is omitted, the axiom leg builds its program from
    the suite's output concepts. If the suite has a committed composition record
    (``conformance/compositions/<jur>.yaml``, axiom-oracles#185) this echoes the
    resolved program modules so the run is reproducible outside the harness, and
    — when ``AXIOM_RULESPEC_ROOT`` names a checkout — resolves them to concrete
    files and flags any that are missing. Never fails a run: a suite with no
    record (US/UK-PE suites) or an unset root is silent/soft. Backward
    compatible: passing ``--axiom-program`` skips this entirely.
    """

    if "axiom" not in engines or axiom_program is not None:
        return
    try:
        composition = load_composition(suite_name)
    except Exception:  # pragma: no cover - never let surfacing fail a run
        return
    if composition is None:
        return
    rels = ", ".join(composition.paths)
    suffix = ""
    root = os.environ.get(AXIOM_RULESPEC_ROOT_ENV)
    if root:
        resolved = composition.resolve(root)
        suffix = f"; root {resolved.root}"
        missing = resolved.missing_paths()
        if missing:
            suffix += "; WARNING missing " + ", ".join(str(p) for p in missing)
    click.echo(
        f"Resolved '{composition.suite}' composition from conformance record: "
        f"{len(composition.imports)} module(s) [{rels}] as {composition.entity}"
        f"{suffix}.",
        err=True,
    )


@click.group()
def cli() -> None:
    """Axiom program validation and oracle-comparison tools."""


def _attach_axiom_outputs(
    cases: list[Case],
    axiom_results: list,
    concept_ids: tuple[str, ...],
) -> list[Case]:
    """Stash the axiom engine's non-compared outputs into case metadata.

    In full-evidence mode the runner records the derived rules the engine
    evaluated on the case's queried entity (its explain trace); the values
    beyond the compared concepts' targets are the household's computation
    chain (intermediates included). Ordinary results land under
    ``axiom_all_outputs``. For cross-entity aggregation, intermediate values
    are not meaningful household sums, so they remain attached to their
    executed entity under ``axiom_result_aggregation_applied.components``.
    """

    compared = set(engine_targets_for_concepts(list(concept_ids), "axiom"))
    compared.update(map(canonical_concept_id, concept_ids))
    by_id = {result.household_id: result for result in axiom_results}
    out = []
    for case in cases:
        result = by_id.get(case.case_id)
        extras = {}
        aggregation_applied = None
        if result is not None:
            for name, value in (result.values or {}).items():
                if canonical_concept_id(name) in compared:
                    continue
                if isinstance(value, (int, float, bool)):
                    extras[name] = value
            raw_aggregation = (
                result.raw.get("aggregation") if isinstance(result.raw, dict) else None
            )
            if isinstance(raw_aggregation, dict):
                components = []
                for component in raw_aggregation.get("components") or []:
                    if not isinstance(component, dict):
                        continue
                    component_values = component.get("values") or {}
                    components.append(
                        {
                            "entity_id": component.get("entity_id"),
                            "values": {
                                name: value
                                for name, value in component_values.items()
                                if isinstance(value, (int, float, bool))
                            },
                        }
                    )
                aggregation_applied = {
                    "strategy": raw_aggregation.get("strategy"),
                    "components": components,
                }
        if extras or aggregation_applied is not None:
            metadata = dict(case.metadata)
            if extras:
                metadata["axiom_all_outputs"] = extras
            if aggregation_applied is not None:
                metadata["axiom_result_aggregation_applied"] = aggregation_applied
            case = replace(case, metadata=metadata)
        out.append(case)
    return out


@cli.command("coverage")
@click.option(
    "--compiled-program",
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
)
@click.option("--target", required=True, help="Name of the derived rule to audit.")
def coverage_check(compiled_program: Path, target: str) -> None:
    """Report eligibility-looking rules that exist in a compiled program but
    are not referenced by ``target``.

    Surfaces the compose-spec gap that bit us on CA SNAP — the spec
    only wired per-member eligibility into snap_eligible while gross-
    income, net-income, and resource-limit rules were available but
    unreferenced. Non-zero exit if any gaps are detected.
    """
    from .coverage import find_uncovered_eligibility_rules, format_coverage_warning

    uncovered = find_uncovered_eligibility_rules(compiled_program, target=target)
    if uncovered:
        click.echo(format_coverage_warning(target, uncovered))
        sys.exit(1)
    click.echo(f"Coverage OK — no eligibility-looking rules orphaned from {target}.")


@cli.command("sanity")
@click.argument(
    "fixtures_file", type=click.Path(exists=True, dir_okay=False, path_type=Path)
)
@click.option("--left", default="axiom", type=click.Choice(["axiom", "policyengine"]))
@click.option(
    "--right", default="policyengine", type=click.Choice(["axiom", "policyengine"])
)
@click.option("--axiom-engine-binary", type=click.Path(path_type=Path, exists=True))
@click.option("--axiom-compiled-program", type=click.Path(path_type=Path, exists=True))
@click.option(
    "--axiom-compiled-program-sha256",
    type=str,
    default=None,
    envvar="AXIOM_COMPILED_PROGRAM_SHA256",
)
@click.option("--jurisdiction-fips", type=str, default=None)
def sanity_check(
    fixtures_file: Path,
    left: str,
    right: str,
    axiom_engine_binary: Path | None,
    axiom_compiled_program: Path | None,
    axiom_compiled_program_sha256: str | None,
    jurisdiction_fips: str | None,
) -> None:
    """Run a comparison's sanity fixtures and verify expected per-engine outcomes.

    Sanity fixtures are hand-built cases whose expected outcomes follow
    from public domain knowledge of the program rules. Running them
    *before* a population-scale comparison catches infrastructure bugs
    (missing relations, wrong intervals) and rule-chain gaps
    (over-permissive or over-restrictive defaults) that aggregate match
    rates can mask. Non-zero exit on any failure.
    """
    from .sanity import (
        SanityResult,
        SanitySummary,
        fixture_to_case,
        load_fixtures,
        print_summary,
    )

    concept, period, fixtures = load_fixtures(fixtures_file)
    if not fixtures:
        click.echo("No fixtures to run.", err=True)
        sys.exit(2)

    fixture_ids: set[str] = set()
    for fixture in fixtures:
        if fixture.id in fixture_ids:
            raise click.ClickException(f"Duplicate fixture id {fixture.id!r}")
        fixture_ids.add(fixture.id)

    cases = [fixture_to_case(f, concept=concept, period=period) for f in fixtures]
    case_ids = {case.case_id for case in cases}
    concept_ids = (concept,)

    left_runner = _build_runner(
        left,
        "api",
        None,
        None,
        concept_ids,
        axiom_compiled_program=axiom_compiled_program,
        axiom_compiled_program_sha256=axiom_compiled_program_sha256,
        axiom_engine_binary=axiom_engine_binary,
        paired_engine=right,
    )
    right_runner = _build_runner(
        right,
        "api",
        None,
        None,
        concept_ids,
        axiom_compiled_program=axiom_compiled_program,
        axiom_compiled_program_sha256=axiom_compiled_program_sha256,
        axiom_engine_binary=axiom_engine_binary,
        paired_engine=left,
    )

    try:
        prepared = _prepare_cases_for_engines(
            cases,
            {left, right},
            concept_ids,
            axiom_compiled_program=axiom_compiled_program,
            jurisdiction_fips=jurisdiction_fips,
        )
    except RuntimeError as exc:
        raise click.ClickException(str(exc)) from exc

    prepared_ids: set[int | str] = set()
    for case in prepared:
        if case.case_id not in case_ids:
            raise click.ClickException(f"Unknown prepared case id {case.case_id!r}")
        if case.case_id in prepared_ids:
            raise click.ClickException(f"Duplicate prepared case id {case.case_id!r}")
        prepared_ids.add(case.case_id)

    left_results = left_runner.run_cases(prepared, list(concept_ids))
    right_results = right_runner.run_cases(prepared, list(concept_ids))

    mapping = mappings_by_concept().get(concept)
    summary = SanitySummary(concept=concept, period=period)
    by_left = {r.household_id: r for r in left_results}
    by_right = {r.household_id: r for r in right_results}
    # Preparation can filter or reorder cases. Keep the original fixture order.
    for fixture, case in zip(fixtures, cases, strict=True):
        filtered = case.case_id not in prepared_ids
        for engine_name, results_by_id in ((left, by_left), (right, by_right)):
            # Fixtures declare which engines they assert against; missing
            # entries mean "this fixture doesn't have a confident expected
            # value for this engine" — skip rather than guess.
            if engine_name not in fixture.expected:
                continue
            expected = bool(fixture.expected[engine_name])
            engine_result = results_by_id.get(case.case_id)
            if filtered or engine_result is None:
                summary.results.append(
                    SanityResult(
                        fixture_id=fixture.id,
                        engine=engine_name,
                        expected=expected,
                        actual=None,
                        matched=False,
                        error=(
                            "case was filtered out before the engines ran "
                            f"(state: {case.fact(Concepts.STATE_CODE)})"
                            if filtered
                            else "no result returned"
                        ),
                    )
                )
                continue
            # A configured output remains authoritative even when its
            # judgment is unknown. A trace entry cannot stand in for it.
            values = engine_result.values
            target = mapping.target_for_engine(engine_name) if mapping else None
            # The one requested concept: whatever is undetermined belongs to it.
            undetermined = "; ".join(engine_result.undetermined.values())
            if undetermined:
                actual = None
            elif isinstance(target, str) and target in values:
                actual = values[target]
            else:
                actual = next(
                    (value for key, value in values.items()
                     if canonical_concept_id(key) == concept and value is not None),
                    None,
                )
                if actual is None:
                    actual = values.get(concept.rsplit("#", 1)[-1])
                if actual is None:
                    non_none = [v for v in values.values() if v is not None]
                    actual = non_none[0] if len(non_none) == 1 else None
            err = "; ".join(engine_result.errors or ()) or None
            # An engine that returns None (couldn't compute) is a hard
            # failure for a sanity check — it means the engine pipeline
            # didn't produce the value the comparison depends on.
            if actual is None and err is None:
                err = undetermined or (
                    "engine returned no value for the requested concept "
                    f"(values={list(values)!r})"
                )
            summary.results.append(
                SanityResult(
                    fixture_id=fixture.id,
                    engine=engine_name,
                    expected=expected,
                    actual=actual,
                    matched=(bool(actual) == expected) if err is None else False,
                    error=err,
                )
            )

    print_summary(summary)
    if not summary.results:
        click.echo(
            "Nothing was checked: no fixture expects a result from these engines.",
            err=True,
        )
        sys.exit(2)
    sys.exit(0 if summary.passed else 1)


@cli.command()
@click.argument(
    "left",
    type=click.Choice(
        ["accessnyc", "policyengine", "axiom", "taxsim", "taxcalc", "prd", "euromod"]
    ),
)
@click.argument(
    "right",
    type=click.Choice(
        ["accessnyc", "policyengine", "axiom", "taxsim", "taxcalc", "prd", "euromod"]
    ),
)
@click.option(
    "--suite",
    default="auto",
    show_default=True,
    help=(
        "Synthetic case/scenario suite. Used when --population synthetic; "
        "'auto' chooses an ACCESS NYC-compatible NYC suite."
    ),
)
@click.option(
    "--report-suite",
    default=None,
    help=(
        "Suite label written into the comparison report. ECPS comparisons "
        "have no synthetic suite, so without this the report is labeled "
        "'nyc-synthetic' regardless of what it compared."
    ),
)
@click.option(
    "--population",
    type=click.Choice(["enhanced-cps", "synthetic", TAXSIM_CSV_SOURCE]),
    default="enhanced-cps",
    show_default=True,
    help=(
        "Validation population source. taxsim-csv loads a TAXSIM-35 input CSV "
        "(see --taxsim-csv) verbatim for policyengine-vs-taxsim comparisons."
    ),
)
@click.option(
    "--case-shard",
    default=None,
    help=(
        "Process only shard K of N (format K/N, zero-based) of the loaded "
        "cases. Big states OOM this machine in one process; shards run "
        "sequentially in fresh processes and merge via "
        "scripts/merge_shard_reports.py."
    ),
)
@click.option(
    "--sample-size",
    type=int,
    default=50,
    show_default=True,
    help="Household sample size. Use 0 to load the full population.",
)
@click.option(
    "--period",
    default=None,
    show_default="auto",
    help=(
        "Validation period. Defaults to 2026 for TAXSIM comparisons and "
        "2026-05 otherwise."
    ),
)
@click.option(
    "--ecps-dataset",
    type=click.Path(dir_okay=False),
    help=(
        "Override the population dataset (path, hf:// URL, or populace:// "
        "dataset-repo reference). Defaults to the certified populace-us "
        "artifact; NYC scopes keep their dedicated file until Microcosm "
        "grows place geography."
    ),
)
@click.option(
    "--taxsim-csv",
    "taxsim_csv",
    type=click.Path(dir_okay=False),
    envvar=TAXSIM_CSV_ENV_VAR,
    help=(
        "TAXSIM-format input CSV for --population taxsim-csv (for example "
        "policyengine-taxsim's cps_households.csv). Defaults to "
        f"${TAXSIM_CSV_ENV_VAR}. An explicit --period overrides every row's "
        "year; without it each case keeps its row's year."
    ),
)
@click.option(
    "--taxsim-csv-sha256",
    "taxsim_csv_sha256",
    default=None,
    help=(
        "Expected sha256 of the --taxsim-csv file. A mismatch fails the run "
        "before any case is built."
    ),
)
@click.option(
    "--taxsim-csv-origin",
    "taxsim_csv_origin",
    default=None,
    help=(
        "Where the --taxsim-csv file came from, as REPO@COMMIT:PATH (e.g. "
        "PolicyEngine/policyengine-taxsim@<sha>:cps_households.csv); recorded "
        "in the report's dataset_identity."
    ),
)
@click.option(
    "--taxsim-csv-allow-unknown-columns",
    "taxsim_csv_allow_unknown_columns",
    is_flag=True,
    help=(
        "Pass --taxsim-csv columns outside the TAXSIM-35 input set through "
        "verbatim instead of failing the load."
    ),
)
@click.option(
    "--concept",
    "concepts",
    multiple=True,
    help=(
        "Concept ID to compare. Defaults to the outputs the suite names, or "
        "else to the mapped intersection for both engines, without those the "
        "Axiom program cannot answer."
    ),
)
@click.option(
    "--category",
    "categories",
    multiple=True,
    help="Limit default concepts to mapping categories such as food or health.",
)
@click.option(
    "--include-components",
    is_flag=True,
    help="Also compare component concepts declared under selected parent concepts.",
)
@click.option(
    "--locale",
    "locales",
    multiple=True,
    help="Locale code such as US-NY-NYC. Defaults to locales declared by the suite cases.",
)
@click.option(
    "--accessnyc-mode",
    type=click.Choice(["api", "python", "drools"]),
    default="api",
    show_default=True,
    help="Run ACCESS NYC through the hosted API, local Python replatform, or Drools.",
)
@click.option(
    "--accessnyc-rules-dir",
    type=click.Path(file_okay=False, path_type=Path),
    help="Path to ACCESS-NYC-Rules/accessnyc/rules for a future local Drools runner.",
)
@click.option(
    "--accessnyc-python-path",
    type=click.Path(file_okay=False, path_type=Path),
    help="Path to NYCOpportunity/benefits-screening-api for local Python mode.",
)
@click.option(
    "--axiom-program",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    envvar="AXIOM_RULESPEC_PROGRAM",
    help="RuleSpec program YAML to execute for Axiom comparisons.",
)
@click.option(
    "--axiom-engine-binary",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    envvar="AXIOM_RULES_ENGINE_BINARY",
    help="Path to the axiom-rules executable.",
)
@click.option(
    "--axiom-entity-id",
    default="tax_unit",
    show_default=True,
    help="Default Axiom query entity id when a case does not override it.",
)
@click.option(
    "--axiom-batch-size",
    type=click.IntRange(min=1, max=20_000),
    default=5_000,
    show_default=True,
    help="Number of cases per Axiom run-compiled request.",
)
@click.option(
    "--axiom-compiled-program",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    envvar="AXIOM_COMPILED_PROGRAM",
    help=(
        "Compiled program JSON (output of `axiom-rules-engine compile`). "
        "When provided alongside --jurisdiction-fips, the harness uses the "
        "generic input projector instead of program-specific Python "
        "adapters (axiom-oracles#26)."
    ),
)
@click.option(
    "--axiom-compiled-program-sha256",
    default=None,
    envvar="AXIOM_COMPILED_PROGRAM_SHA256",
    help=(
        "Expected 64-hex SHA-256 of --axiom-compiled-program. Verified before "
        "parsing or executing the supplied compiled artifact."
    ),
)
@click.option(
    "--jurisdiction-fips",
    default=None,
    help=(
        "Two-digit state FIPS code. For Axiom itemization concepts, select "
        "Colorado (08) when loading enhanced-cps or synthetic cases. SNAP "
        "filters households after sampling and defaults to Colorado. Without "
        "--concept, an Axiom comparison loads this state's cases only. "
        "With --population taxsim-csv it narrows the load to that state's "
        "rows (state-0 rows drop out)."
    ),
)
@click.option(
    "--include-case-inputs/--no-include-case-inputs",
    "include_case_inputs",
    default=None,
    help=(
        "Persist every case's raw input records and matched values in the "
        "report. Defaults by selected case count."
    ),
)
@click.option(
    "--comparison-batch-size",
    type=click.IntRange(min=1),
    default=5_000,
    show_default=True,
    help="Number of cases to prepare and compare per report-accumulation batch.",
)
@click.option(
    "--output",
    "output_path",
    type=click.Path(dir_okay=False, path_type=Path),
    help="Write the JSON comparison report to this path.",
)
@click.option(
    "--taxsim-pin-profile",
    default=None,
    help=(
        "TAXSIM binary pin profile (adapters/taxsim/taxsim_pins.json). "
        "Overrides $AXIOM_TAXSIM_PIN_PROFILE and the pin file's "
        "default_profile; see `axiom-oracles taxsim pin-status`."
    ),
)
@click.option("--json-output", "--json", is_flag=True, help="Emit JSON.")
def compare(
    left: str,
    right: str,
    suite: str,
    report_suite: str | None,
    population: str,
    sample_size: int,
    period: str | None,
    ecps_dataset: str | None,
    taxsim_csv: str | None,
    taxsim_csv_sha256: str | None,
    taxsim_csv_origin: str | None,
    taxsim_csv_allow_unknown_columns: bool,
    concepts: tuple[str, ...],
    categories: tuple[str, ...],
    include_components: bool,
    locales: tuple[str, ...],
    accessnyc_mode: str,
    accessnyc_rules_dir: Path | None,
    accessnyc_python_path: Path | None,
    axiom_program: Path | None,
    axiom_engine_binary: Path | None,
    axiom_entity_id: str,
    axiom_batch_size: int,
    axiom_compiled_program: Path | None,
    axiom_compiled_program_sha256: str | None,
    jurisdiction_fips: str | None,
    include_case_inputs: bool | None,
    case_shard: str | None,
    comparison_batch_size: int,
    output_path: Path | None,
    taxsim_pin_profile: str | None,
    json_output: bool,
) -> None:
    """Compare two executable program systems over a validation population."""

    concepts = tuple(map(canonical_concept_id, concepts))

    if left == right:
        raise click.ClickException("Choose two different systems to compare.")
    if "taxsim" in (left, right):
        try:
            taxsim_pin_profile = taxsim_pins.active_profile_name(taxsim_pin_profile)
        except taxsim_pins.TaxsimPinError as exc:
            raise click.ClickException(str(exc)) from exc
    _check_taxsim_csv_options(
        population,
        {left, right},
        taxsim_csv_sha256=taxsim_csv_sha256,
        taxsim_csv_origin=taxsim_csv_origin,
        taxsim_csv_allow_unknown_columns=taxsim_csv_allow_unknown_columns,
    )

    gc_was_enabled = gc.isenabled()
    if gc_was_enabled:
        gc.disable()
    try:
        # taxsim-csv rows carry their own tax year; only an explicit --period
        # overrides it (the resolved default must not).
        requested_period = period or None
        period = _resolve_period(period, left, right)
        # A taxsim-csv row carries its own law year, so without an explicit
        # --period the default year says nothing about what will run; the
        # runner then checks each batch's years against its binary.
        if "taxsim" in {left, right} and (
            population != TAXSIM_CSV_SOURCE or requested_period
        ):
            _require_taxsim_law_year(period, taxsim_pin_profile)
        comparison_scope = comparison_scope_for_targets(left, right)
        if (
            population in ("enhanced-cps", "synthetic")
            and "axiom" in (left, right)
            and (
                # The cases decide which outputs are inferred, so the state has
                # to select them first.
                not concepts
                or (
                    axiom_program is None
                    and _needs_axiom_tax_itemization_choice(concepts)
                )
            )
        ):
            comparison_scope = _jurisdiction_load_scope(comparison_scope, jurisdiction_fips)
        suite_name = _resolve_suite_name(suite, left, right)
        _echo_resolved_axiom_composition(
            report_suite or suite_name, {left, right}, axiom_program
        )
        axiom_runner: EngineAdapter | None = None
        outputs_left_out: dict | None = None

        def build_runner(
            engine: str,
            concept_ids: tuple[str, ...],
            *,
            full_evidence: bool = False,
        ) -> EngineAdapter:
            return _build_runner(
                engine,
                accessnyc_mode,
                accessnyc_rules_dir,
                accessnyc_python_path,
                concept_ids,
                axiom_program=axiom_program,
                axiom_compiled_program=axiom_compiled_program,
                axiom_compiled_program_sha256=axiom_compiled_program_sha256,
                axiom_engine_binary=axiom_engine_binary,
                axiom_entity_id=axiom_entity_id,
                axiom_batch_size=axiom_batch_size,
                axiom_record_all_outputs=full_evidence,
                paired_engine=right if engine == left else left,
                taxsim_pin_profile=taxsim_pin_profile,
            )

        def resolve_mappings(
            mapping_locales: set[str], named: set[str]
        ) -> list[ProgramMapping]:
            """The outputs to compare, given those the user or the suite ``named``.

            A named output stays whatever the program holds: one it lacks is an
            error on every case. Any other output is inferred from the concept
            map, which does not know the program. So the program is asked, and
            an inferred output it cannot answer is left out (axiom-oracles#760).
            """
            nonlocal axiom_runner, outputs_left_out
            mappings = comparable_mappings(
                left,
                right,
                locales=mapping_locales,
                scope=comparison_scope,
                concepts=named or None,
                categories=set(categories) or None,
                include_components=include_components,
            )
            axiom_runner, outputs_left_out = None, None
            try:
                mappings = _filter_for_accessnyc_mode(
                    mappings,
                    left,
                    right,
                    accessnyc_mode,
                    accessnyc_python_path,
                )
                inferred = [
                    mapping.concept_id
                    for mapping in mappings
                    if mapping.concept_id not in named
                ]
                if inferred and "axiom" in (left, right):
                    # The run reuses this runner, and with it the compile.
                    axiom_runner = build_runner(
                        "axiom", tuple(mapping.concept_id for mapping in mappings)
                    )
                    outputs_left_out = _outputs_left_out(axiom_runner, inferred)
            except RuntimeError as exc:
                raise click.ClickException(str(exc)) from exc
            if outputs_left_out:
                _echo_outputs_left_out(outputs_left_out, len(mappings))
                lacking = {row["concept"] for row in outputs_left_out["concepts"]}
                mappings = [m for m in mappings if m.concept_id not in lacking]
                if not mappings:
                    raise click.ClickException(
                        f"The {outputs_left_out['program']} can answer none of the "
                        "outputs these engines share for those locales and filters, "
                        "so there is nothing to compare."
                    )
                if (
                    not named
                    and _wants_tax(tuple(m.concept_id for m in mappings))
                    and any(m.case_unit != "tax_unit" for m in mappings)
                ):
                    # A case is queried for one entity. The other one's outputs
                    # come back as 0, without an error.
                    raise click.ClickException(
                        f"The {outputs_left_out['program']} answers us:tax/ outputs, "
                        "which are asked about a tax unit, and outputs asked about "
                        "a household. One run asks about one of them. Name one "
                        "group with --category or --concept."
                    )
            return mappings

        population_mappings = None
        population_mapping_locales = None
        case_unit_selector: CaseUnitSelector | None = None
        if population == "enhanced-cps":

            def case_unit_selector(population_locales: set[str]) -> CaseUnit:
                nonlocal population_mappings, population_mapping_locales
                # Invariant: tax_unit iff every output of the final supported
                # surface is a tax-unit concept. Empty surfaces never compare.
                population_mapping_locales = (
                    set(locales) if locales else population_locales
                )
                population_mappings = resolve_mappings(
                    population_mapping_locales, set(concepts)
                )
                return _microcosm_us_case_unit((), (), mappings=population_mappings)

        cases, dataset_identity = _load_population(
            population=population,
            suite_name=suite_name,
            scope=comparison_scope,
            period=period,
            sample_size=sample_size,
            ecps_dataset=ecps_dataset,
            categories=categories,
            concepts=concepts,
            requested_period=requested_period,
            jurisdiction_fips=jurisdiction_fips,
            taxsim_csv=taxsim_csv,
            taxsim_csv_sha256=taxsim_csv_sha256,
            taxsim_csv_origin=taxsim_csv_origin,
            taxsim_csv_allow_unknown_columns=taxsim_csv_allow_unknown_columns,
            case_unit_selector=case_unit_selector,
        )
        if jurisdiction_fips and _wants_snap(concepts):
            cases = [
                case
                for case in cases
                if _household_in_jurisdiction(case, jurisdiction_fips)
            ]
        if not cases:
            raise click.ClickException(
                "No cases found for the resolved target scope and population."
            )
        case_locales = set(locales) if locales else _case_locales(cases)
        if (
            population_mappings is not None
            and population_mapping_locales == case_locales
        ):
            mappings = population_mappings
        else:
            mappings = resolve_mappings(
                case_locales, set(concepts) or _case_output_concepts(cases)
            )
        if not mappings:
            raise click.ClickException(
                "No comparable concepts found for those engines, locales, and filters."
            )

        concept_ids = tuple(mapping.concept_id for mapping in mappings)
        suite_declares_outputs = any(case.outputs for case in cases)
        if concepts or categories or include_components or not suite_declares_outputs:
            # An explicit CLI selection intentionally overrides the suite's
            # declared surfaces for every case. Suites with no declarations
            # retain the historical all-comparable-concepts fallback.
            cases = [replace(case, outputs=concept_ids) for case in cases]
        else:
            # Registered suites may expose different diagnostic surfaces on
            # different cases (for example a negative-income semantics probe
            # alongside final-liability cases). Keep that declaration while
            # trimming any output that is not comparable for this engine pair.
            selected = set(concept_ids)
            cases = [
                replace(
                    case,
                    outputs=tuple(
                        output
                        for output in map(canonical_concept_id, case.outputs)
                        if output in selected
                    ),
                )
                for case in cases
            ]

        cases_left_out, selected_count = 0, len(cases)
        if (
            "axiom" in (left, right)
            and _wants_snap(concept_ids)
            and _snap_covers_only_colorado(axiom_compiled_program, jurisdiction_fips)
        ):
            # Dropped batch by batch in _prepare_cases_for_engines. Counted
            # before a shard takes its part, so every shard has the same number,
            # also when one has no case left and writes no report.
            cases_left_out = sum(not _is_co_household(case) for case in cases)

        if case_shard:
            try:
                shard_index, shard_total = (
                    int(part) for part in case_shard.split("/", 1)
                )
            except ValueError as exc:
                raise click.ClickException(
                    f"--case-shard must be K/N, got {case_shard!r}"
                ) from exc
            if not (0 <= shard_index < shard_total):
                raise click.ClickException(
                    f"--case-shard index out of range: {case_shard}"
                )
            cases = [
                case
                for position, case in enumerate(cases)
                if position % shard_total == shard_index
            ]
            click.echo(
                f"Shard {shard_index + 1}/{shard_total}: {len(cases)} cases",
                err=True,
            )

        # Check the complete selection before executing even the first batch.
        if "axiom" in (left, right) and axiom_program is None:
            try:
                _require_itemization_scope(cases, concept_ids)
            except RuntimeError as exc:
                raise click.ClickException(str(exc)) from exc

        if cases_left_out:
            click.echo(
                f"Left out {cases_left_out} of {selected_count} cases, which lie "
                "outside Colorado. Axiom's SNAP covers another state only with "
                "--axiom-compiled-program and --jurisdiction-fips.",
                err=True,
            )

        # Resolved once: small suites (or an explicit flag) persist full
        # evidence — raw input records AND the axiom engine's complete
        # output surface per case.
        full_evidence = (
            include_case_inputs
            if include_case_inputs is not None
            else len(cases) <= FULL_CASE_INPUT_LIMIT
        )

        def runner_for(engine: str) -> EngineAdapter:
            if (
                engine != "axiom"
                or axiom_runner is None
                # A supplied artifact is queried for the entity its outputs
                # need: a household for SNAP, else --axiom-entity-id. The
                # outputs that are left decide it, not the ones asked about,
                # and there is no compile to keep.
                or axiom_compiled_program is not None
            ):
                return build_runner(engine, concept_ids, full_evidence=full_evidence)
            # Built to be asked, before the cases were counted.
            axiom_runner.record_all_outputs = full_evidence
            return axiom_runner

        left_runner = runner_for(left)
        right_runner = runner_for(right)

        comparator = Comparator(mappings)
        stream_case_rows = output_path is not None or not json_output
        with tempfile.TemporaryDirectory(prefix="axiom-oracles-report-") as report_dir:
            accumulator = ComparisonReportAccumulator(
                suite_name=report_suite or suite_name,
                population=population,
                locales=case_locales,
                scope=comparison_scope,
                mappings=mappings,
                case_rows_path=Path(report_dir) / "cases.jsonl"
                if stream_case_rows
                else None,
                include_inputs=full_evidence,
                dataset_identity=dataset_identity,
                outputs_left_out=outputs_left_out,
                cases_left_out=cases_left_out,
            )
            total_batches = (
                len(cases) + comparison_batch_size - 1
            ) // comparison_batch_size
            for batch_index, case_batch in enumerate(
                _batched(cases, comparison_batch_size),
                start=1,
            ):
                click.echo(
                    f"Comparing batch {batch_index}/{total_batches} "
                    f"({len(case_batch)} case(s))...",
                    err=True,
                )
                try:
                    prepared_cases = _prepare_cases_for_engines(
                        case_batch,
                        {left, right},
                        concept_ids,
                        axiom_program=axiom_program,
                        axiom_compiled_program=axiom_compiled_program,
                        jurisdiction_fips=jurisdiction_fips,
                    )
                except RuntimeError as exc:
                    raise click.ClickException(str(exc)) from exc
                if not prepared_cases:
                    continue
                try:
                    (
                        accumulator_cases,
                        left_results,
                        right_results,
                    ) = _run_comparison_batch(
                        prepared_cases,
                        left=left,
                        right=right,
                        left_runner=left_runner,
                        right_runner=right_runner,
                        concept_ids=concept_ids,
                    )
                except RuntimeError as exc:
                    raise click.ClickException(str(exc)) from exc

                if full_evidence and "axiom" in (left, right):
                    accumulator_cases = _attach_axiom_outputs(
                        accumulator_cases,
                        left_results if left == "axiom" else right_results,
                        concept_ids,
                    )
                try:
                    accumulator.add_batch(
                        accumulator_cases,
                        comparator.compare(
                            left_results,
                            right_results,
                            outputs_by_case={
                                case.case_id: case.outputs for case in accumulator_cases
                            },
                        ),
                    )
                except ValueError as exc:
                    raise click.ClickException(
                        f"Invalid comparison results: {exc}"
                    ) from exc
                # Automatic collection is off for the whole run, so free this
                # batch's engine objects (simulations held in reference
                # cycles, for every runner) before the next batch starts.
                del accumulator_cases, left_results, right_results
                gc.collect()

            if not accumulator.case_count:
                raise click.ClickException(
                    "No cases remain after engine-specific preparation filters."
                )

            accumulator.engine_identity = _engine_identity(left_runner, right_runner)
            _echo_engine_identity(accumulator.engine_identity)

            if output_path:
                accumulator.write_json(output_path)

            if json_output:
                report = accumulator.to_dict()
                click.echo(json.dumps(report, indent=2, sort_keys=True))
                return

            # The echo reads only the summary fields; reading the observation
            # spool back here would undo the streamed write's memory bound.
            _echo_comparison_report(
                accumulator.to_dict(include_cases=False, include_outputs=False)
            )
    finally:
        if gc_was_enabled:
            gc.enable()


@cli.group()
def accessnyc() -> None:
    """ACCESS NYC oracle and rule audit commands."""


@accessnyc.command()
@click.option(
    "--rules-dir",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    required=True,
    help="Path to ACCESS-NYC-Rules/accessnyc/rules.",
)
@click.option(
    "--dataset-url",
    default=NYC_BENEFITS_DATASET_URL,
    show_default=False,
    help="Socrata JSON endpoint containing program_code values.",
)
@click.option(
    "--dataset-codes-file",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Optional newline-delimited S2R code file, used instead of dataset-url.",
)
@click.option(
    "--dataset-codes-sha256",
    default=None,
    help=(
        "Required 64-character SHA-256 hex digest for --dataset-codes-file or "
        "--dataset-url payload (verified before parsing)."
    ),
)
@click.option("--json-output", "--json", is_flag=True, help="Emit JSON.")
def audit(
    rules_dir: Path,
    dataset_url: str,
    dataset_codes_file: Path | None,
    dataset_codes_sha256: str | None,
    json_output: bool,
) -> None:
    """Run static checks over ACCESS NYC Drools rules."""

    dataset_codes = _load_dataset_codes(
        dataset_url,
        dataset_codes_file,
        expected_sha256=dataset_codes_sha256,
    )
    findings = audit_accessnyc_rules(rules_dir, dataset_codes=dataset_codes)

    if json_output:
        click.echo(json.dumps([finding.to_dict() for finding in findings], indent=2))
        return

    if not findings:
        click.echo("No findings.")
        return

    for finding in findings:
        location = ""
        if finding.file:
            location = finding.file
            if finding.line:
                location = f"{location}:{finding.line}"
            location = f" {location}"
        click.echo(
            f"[{finding.severity.upper()}] {finding.kind}{location}\n"
            f"  {finding.message}"
        )
        if finding.details:
            click.echo(f"  details: {json.dumps(finding.details, sort_keys=True)}")


def _normalize_dataset_codes_sha256(expected_sha256: str | None) -> str:
    if expected_sha256 is None:
        raise click.ClickException(
            "ACCESS NYC dataset codes require --dataset-codes-sha256 "
            "(64 lowercase hex characters); refusing unpinned input."
        )
    normalized = expected_sha256.strip().lower()
    if len(normalized) != 64 or any(ch not in "0123456789abcdef" for ch in normalized):
        raise click.ClickException(
            f"Invalid --dataset-codes-sha256 {expected_sha256!r}: "
            "expected 64 hexadecimal characters."
        )
    return normalized


def _read_regular_dataset_codes_bytes(path: Path) -> bytes:
    import errno
    import stat

    o_nofollow = getattr(os, "O_NOFOLLOW", None)
    if o_nofollow is None:
        raise click.ClickException(
            "Platform does not support os.O_NOFOLLOW; refusing to open "
            f"dataset codes file {path} without symlink protection."
        )
    flags = os.O_RDONLY | o_nofollow | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise click.ClickException(
                f"Refusing symlink for dataset codes file: {path}"
            ) from exc
        raise click.ClickException(f"Unable to open dataset codes file {path}: {exc}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise click.ClickException(
                f"Refusing non-regular dataset codes file: {path}"
            )
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            return handle.read()
    finally:
        if fd >= 0:
            os.close(fd)


def _load_dataset_codes(
    dataset_url: str,
    dataset_codes_file: Path | None,
    *,
    expected_sha256: str | None = None,
) -> set[str] | None:
    if not dataset_codes_file and not dataset_url:
        return None

    import hashlib

    expected = _normalize_dataset_codes_sha256(expected_sha256)

    if dataset_codes_file:
        raw = _read_regular_dataset_codes_bytes(dataset_codes_file)
        actual = hashlib.sha256(raw).hexdigest()
        if actual != expected:
            raise click.ClickException(
                f"Dataset codes file {dataset_codes_file} failed sha256 check: "
                f"expected {expected}, got {actual}."
            )
        return {
            line.strip()
            for line in raw.decode("utf-8").splitlines()
            if line.strip()
        }

    import requests

    response = requests.get(dataset_url, timeout=60)
    response.raise_for_status()
    raw = response.content
    actual = hashlib.sha256(raw).hexdigest()
    if actual != expected:
        raise click.ClickException(
            f"Dataset codes payload from {dataset_url} failed sha256 check: "
            f"expected {expected}, got {actual}."
        )
    return {
        item["program_code"]
        for item in json.loads(raw.decode("utf-8"))
        if item.get("program_code", "").startswith("S2R")
    }


def _resolve_suite_name(suite: str, left: str, right: str) -> str:
    if suite != "auto":
        if suite not in available_suites():
            raise click.ClickException(f"Unknown suite '{suite}'.")
        return suite
    if "accessnyc" in {left, right}:
        return "nyc-synthetic"
    return "nyc-synthetic"


def _case_locales(cases: list[Case]) -> set[str]:
    return {case.locale for case in cases if case.locale}


def _case_output_concepts(cases: list[Case]) -> set[str]:
    return {
        canonical_concept_id(output)
        for case in cases
        for output in case.outputs
        if isinstance(output, str) and output
    }


def _outputs_left_out(
    axiom_runner: EngineAdapter, concept_ids: list[str]
) -> dict | None:
    """The report's ``outputs_left_out``: what the Axiom program cannot answer."""
    if not isinstance(axiom_runner, AxiomRulesRunner):
        return None
    missing = axiom_runner.missing_outputs(concept_ids)
    if not missing:
        return None
    return {
        "program": axiom_runner.program_name,
        "count": len(missing),
        "concepts": [
            {"concept": concept, "outputs": reasons}
            for concept, reasons in missing.items()
        ],
    }


def _echo_outputs_left_out(outputs_left_out: dict, total: int) -> None:
    click.echo(
        f"Left out {outputs_left_out['count']} of {total} outputs. Neither "
        "--concept nor the suite names them, and the "
        f"{outputs_left_out['program']} cannot answer them:",
        err=True,
    )
    for row in outputs_left_out["concepts"]:
        click.echo(f"  {row['concept']}", err=True)
    click.echo(
        "Name outputs with --concept to ask for them. That can select another "
        "program. If that program lacks one too, it is an error on every case.",
        err=True,
    )


def _filter_comparisons_for_case_outputs(
    cases: list[Case],
    comparisons: list[HouseholdComparison],
) -> list[HouseholdComparison]:
    """Keep only the concepts each registered case declares.

    Runners still receive the union of suite outputs so shared engine/model
    setup happens once. This final projection prevents that union from turning
    a case-specific diagnostic into unintended missing/zero comparisons on
    every other case. Explicit ``--concept``/``--category`` selections replace
    ``Case.outputs`` earlier and therefore retain their historical all-case
    behavior.
    """

    outputs_by_id = {case.case_id: set(map(canonical_concept_id, case.outputs)) for case in cases}
    filtered: list[HouseholdComparison] = []
    for comparison in comparisons:
        declared = outputs_by_id.get(comparison.household_id)
        if declared is None:
            filtered.append(comparison)
            continue
        filtered.append(
            replace(
                comparison,
                comparisons=[
                    item
                    for item in comparison.comparisons
                    if item.variable in declared
                ],
            )
        )
    return filtered


def _run_comparison_batch(
    cases: list[Case],
    *,
    left: str,
    right: str,
    left_runner: EngineAdapter,
    right_runner: EngineAdapter,
    concept_ids: tuple[str, ...],
) -> tuple[list[Case], list, list]:
    variables = list(concept_ids)
    bridge_outputs = _euromod_to_axiom_bridge_outputs(cases)
    euromod_variables = list(dict.fromkeys([*variables, *bridge_outputs]))

    if bridge_outputs and left == "euromod" and right == "axiom":
        left_results = left_runner.run_cases(cases, euromod_variables)
        bridged_cases = _apply_euromod_to_axiom_input_bridge(cases, left_results)
        right_results = right_runner.run_cases(bridged_cases, variables)
        return bridged_cases, left_results, right_results

    if bridge_outputs and left == "axiom" and right == "euromod":
        right_results = right_runner.run_cases(cases, euromod_variables)
        bridged_cases = _apply_euromod_to_axiom_input_bridge(cases, right_results)
        left_results = left_runner.run_cases(bridged_cases, variables)
        return bridged_cases, left_results, right_results

    return (
        cases,
        left_runner.run_cases(cases, variables),
        right_runner.run_cases(cases, variables),
    )


def _euromod_to_axiom_bridge_outputs(cases: list[Case]) -> list[str]:
    outputs: list[str] = []
    for case in cases:
        bridge = case.metadata.get(EUROMOD_TO_AXIOM_INPUT_BRIDGE_METADATA_KEY)
        if not isinstance(bridge, dict):
            continue
        outputs.extend(str(output) for output in bridge if output)
    return list(dict.fromkeys(outputs))


def _apply_euromod_to_axiom_input_bridge(
    cases: list[Case],
    euromod_results: list,
) -> list[Case]:
    results_by_id = {result.household_id: result for result in euromod_results}
    bridged_cases: list[Case] = []
    for case in cases:
        bridge = case.metadata.get(EUROMOD_TO_AXIOM_INPUT_BRIDGE_METADATA_KEY)
        result = results_by_id.get(case.case_id)
        if not isinstance(bridge, dict) or result is None:
            bridged_cases.append(case)
            continue

        inputs = dict(case.metadata.get("axiom_inputs", {}))
        input_records = [
            dict(record) for record in case.metadata.get("axiom_input_records", [])
        ]
        inputs_changed = False
        input_records_changed = False
        applied: dict[str, float | int | bool | str | None] = {}
        for euromod_output, axiom_inputs in bridge.items():
            value = result.values.get(str(euromod_output))
            if value is None:
                continue
            value = _transform_bridged_value(value, axiom_inputs)
            input_names = _bridged_axiom_inputs(axiom_inputs)
            for input_name in input_names:
                inputs[str(input_name)] = value
                applied[str(input_name)] = value
                inputs_changed = True
            for record_spec in _bridged_axiom_input_records(axiom_inputs):
                input_records = _upsert_bridged_axiom_input_record(
                    input_records,
                    record_spec,
                    value,
                )
                applied[
                    f"{record_spec['entity']}[{record_spec['entity_id']}]::"
                    f"{record_spec['name']}"
                ] = value
                input_records_changed = True

        if not applied:
            bridged_cases.append(case)
            continue

        metadata = dict(case.metadata)
        if inputs_changed:
            metadata["axiom_inputs"] = inputs
        if input_records_changed:
            metadata["axiom_input_records"] = input_records
        metadata["euromod_to_axiom_input_bridge_applied"] = applied
        bridged_cases.append(replace(case, metadata=metadata))
    return bridged_cases


def _bridged_axiom_inputs(spec) -> tuple[str, ...]:
    if isinstance(spec, str):
        return (spec,)
    if isinstance(spec, dict):
        inputs = spec.get("inputs") or spec.get("input")
        if isinstance(inputs, str):
            return (inputs,)
        if inputs is None:
            return ()
        return tuple(str(input_name) for input_name in inputs)
    return tuple(str(input_name) for input_name in spec)


def _bridged_axiom_input_records(spec) -> tuple[dict, ...]:
    if not isinstance(spec, dict):
        return ()
    raw_records = spec.get("records") or spec.get("input_records")
    if raw_records is None:
        return ()
    if not isinstance(raw_records, list | tuple):
        raise RuntimeError(
            "EUROMOD-to-Axiom bridge records must be a list of mappings."
        )
    records = []
    for raw_record in raw_records:
        if not isinstance(raw_record, dict):
            raise RuntimeError("EUROMOD-to-Axiom bridge records must be mappings.")
        missing = {"name", "entity", "entity_id"} - set(raw_record)
        if missing:
            raise RuntimeError(
                f"EUROMOD-to-Axiom bridge record is missing {sorted(missing)}."
            )
        record = {
            "name": str(raw_record["name"]),
            "entity": str(raw_record["entity"]),
            "entity_id": str(raw_record["entity_id"]),
        }
        if "interval" in raw_record:
            if not isinstance(raw_record["interval"], dict):
                raise RuntimeError(
                    "EUROMOD-to-Axiom bridge record interval must be a mapping."
                )
            record["interval"] = dict(raw_record["interval"])
        records.append(record)
    return tuple(records)


def _upsert_bridged_axiom_input_record(
    records: list[dict],
    record_spec: dict,
    value,
) -> list[dict]:
    key = _bridged_axiom_input_record_key(record_spec)
    updated = []
    matched = False
    for record in records:
        record_key = _bridged_axiom_input_record_key(record)
        if record_key == key:
            updated.append({**record, "value": value})
            matched = True
        else:
            updated.append(record)
    if not matched:
        updated.append({**record_spec, "value": value})
    return updated


def _bridged_axiom_input_record_key(record: dict) -> tuple[str, str, str, str]:
    interval = record.get("interval", {})
    if not isinstance(interval, dict):
        raise RuntimeError("Axiom input record interval must be a mapping.")
    return (
        str(record.get("name", "")),
        str(record.get("entity", "")),
        str(record.get("entity_id", "")),
        json.dumps(interval, sort_keys=True, separators=(",", ":")),
    )


def _transform_bridged_value(value, spec):
    if not isinstance(spec, dict):
        return value
    transformed = value
    if "divide_by" in spec:
        transformed = transformed / float(spec["divide_by"])
    if "multiply_by" in spec:
        transformed = transformed * float(spec["multiply_by"])
    if "add" in spec:
        transformed = transformed + float(spec["add"])
    return transformed


def _batched(cases: list[Case], batch_size: int):
    for start in range(0, len(cases), batch_size):
        yield cases[start : start + batch_size]


def _load_population(
    *,
    population: str,
    suite_name: str,
    scope: GeographyScope | None,
    period: str,
    sample_size: int,
    ecps_dataset: str | None,
    categories: tuple[str, ...] = (),
    concepts: tuple[str, ...] = (),
    requested_period: str | None = None,
    jurisdiction_fips: str | None = None,
    taxsim_csv: str | None = None,
    taxsim_csv_sha256: str | None = None,
    taxsim_csv_origin: str | None = None,
    taxsim_csv_allow_unknown_columns: bool = False,
    case_unit_selector: CaseUnitSelector | None = None,
) -> tuple[list[Case], dict | None]:
    """Load the population's cases plus its dataset identity, when it has one.

    Only ``taxsim-csv`` reports a dataset identity today (the file's sha256,
    size, rows, and year override, plus how cases were selected); every other
    population loads through :func:`_load_population_cases` and returns
    ``None``. ``requested_period`` is the user's explicit ``--period`` (not the
    resolved default), because it overrides every taxsim-csv row's year.
    """
    if population == TAXSIM_CSV_SOURCE:
        return _load_taxsim_csv_population(
            path=taxsim_csv,
            expected_sha256=taxsim_csv_sha256,
            origin=taxsim_csv_origin,
            allow_unknown_columns=taxsim_csv_allow_unknown_columns,
            scope=scope,
            jurisdiction_fips=jurisdiction_fips,
            period=requested_period,
            sample_size=sample_size,
        )
    cases = _load_population_cases(
        population=population,
        suite_name=suite_name,
        scope=scope,
        period=period,
        sample_size=sample_size,
        ecps_dataset=ecps_dataset,
        categories=categories,
        concepts=concepts,
        case_unit_selector=case_unit_selector,
    )
    return cases, None


def _load_population_cases(
    *,
    population: str,
    suite_name: str,
    scope: GeographyScope | None,
    period: str | None,
    sample_size: int,
    ecps_dataset: str | None,
    categories: tuple[str, ...] = (),
    concepts: tuple[str, ...] = (),
    taxsim_csv: str | None = None,
    taxsim_csv_sha256: str | None = None,
    taxsim_csv_origin: str | None = None,
    taxsim_csv_allow_unknown_columns: bool = False,
    case_unit_selector: CaseUnitSelector | None = None,
) -> list[Case]:
    if population == TAXSIM_CSV_SOURCE:
        # A direct caller's period is explicit, so it overrides row years.
        cases, _identity = _load_taxsim_csv_population(
            path=taxsim_csv,
            expected_sha256=taxsim_csv_sha256,
            origin=taxsim_csv_origin,
            allow_unknown_columns=taxsim_csv_allow_unknown_columns,
            scope=scope,
            jurisdiction_fips=None,
            period=period,
            sample_size=sample_size,
        )
        return cases
    if population == "enhanced-cps":
        return load_populace_us_cases(
            scope=scope,
            period=period,
            sample_size=sample_size or None,
            dataset=ecps_dataset,
            case_unit=_microcosm_us_case_unit(categories, concepts),
            case_unit_selector=case_unit_selector,
        )
    if population == "synthetic":
        cases = [
            replace(case, period=period)
            for case in _filter_cases_for_scope(load_suite(suite_name), scope)
        ]
        if sample_size:
            return cases[:sample_size]
        return cases
    raise click.ClickException(f"Unknown population '{population}'.")


def _load_taxsim_csv_population(
    *,
    path: str | None,
    expected_sha256: str | None,
    origin: str | None,
    allow_unknown_columns: bool,
    scope: GeographyScope | None,
    jurisdiction_fips: str | None,
    period: str | None,
    sample_size: int,
) -> tuple[list[Case], dict]:
    if not path:
        raise click.ClickException(
            "--population taxsim-csv needs --taxsim-csv PATH (or "
            f"${TAXSIM_CSV_ENV_VAR})."
        )
    try:
        load_scope = _jurisdiction_load_scope(scope, jurisdiction_fips)
        data = read_taxsim_csv(
            path,
            period=period,
            expected_sha256=expected_sha256,
            origin=parse_taxsim_csv_origin(origin) if origin else None,
            allow_unknown_columns=allow_unknown_columns,
        )
        selection = data.select(scope=load_scope, sample_size=sample_size or None)
    except (OSError, TaxsimCsvError) as exc:
        raise click.ClickException(str(exc)) from exc
    return selection.cases, {**data.identity, "selection": selection.summary}


def _jurisdiction_load_scope(
    scope: GeographyScope | None,
    jurisdiction_fips: str | None,
) -> GeographyScope | None:
    """The comparison scope, narrowed to ``--jurisdiction-fips`` when given."""
    if not jurisdiction_fips:
        return scope
    try:
        state = GeographyScope(type="census_state", geoid=jurisdiction_fips)
    except ValueError as exc:
        raise click.ClickException(
            f"--jurisdiction-fips must be a two-digit state FIPS code, got {jurisdiction_fips!r}."
        ) from exc
    narrowed = scope_intersection(scope, state)
    if narrowed is None:
        raise click.ClickException(
            f"--jurisdiction-fips {jurisdiction_fips} lies outside the "
            f"comparison scope {scope.as_dict() if scope else None}."
        )
    return narrowed


def _check_taxsim_csv_options(
    population: str,
    engines: set[str],
    *,
    taxsim_csv_sha256: str | None,
    taxsim_csv_origin: str | None,
    taxsim_csv_allow_unknown_columns: bool,
) -> None:
    """Reject taxsim-csv flags that would be silently ignored.

    Only the TAXSIM runner and the TAXSIM-row PolicyEngine runner (used when
    PolicyEngine is paired with TAXSIM) read ``metadata["taxsim_input"]``;
    every other engine needs projected case facts that a TAXSIM CSV does not
    carry.
    """
    if population != TAXSIM_CSV_SOURCE:
        if taxsim_csv_sha256 or taxsim_csv_origin or taxsim_csv_allow_unknown_columns:
            raise click.ClickException(
                "--taxsim-csv-sha256, --taxsim-csv-origin, and "
                "--taxsim-csv-allow-unknown-columns apply only to "
                "--population taxsim-csv."
            )
        return
    if engines != {"policyengine", "taxsim"}:
        raise click.ClickException(
            "--population taxsim-csv feeds TAXSIM input rows verbatim, which "
            "only `compare policyengine taxsim` (either order) consumes; got "
            f"{' and '.join(sorted(engines))}."
        )


def _microcosm_us_case_unit(
    categories: tuple[str, ...],
    concepts: tuple[str, ...],
    *,
    mappings: list[ProgramMapping] | None = None,
) -> CaseUnit:
    if mappings is None:
        concepts = tuple(map(canonical_concept_id, concepts))
        mappings = (
            [
                mapping
                for mapping in load_program_mappings()
                if (not concepts or mapping.concept_id in concepts)
                and (not categories or mapping.category in categories)
                and mapping.target_for_engine("policyengine")
            ]
            if concepts or categories
            else []
        )
    if mappings and all(mapping.case_unit == "tax_unit" for mapping in mappings):
        return "tax_unit"
    return "household"


def _filter_cases_for_scope(
    cases: list[Case],
    scope: GeographyScope | None,
) -> list[Case]:
    if scope is None:
        return cases
    return [
        case
        for case in cases
        if case.scope is not None and scope_contains(scope, case.scope)
    ]


def _require_itemization_scope(cases: list[Case], concept_ids: tuple[str, ...]) -> None:
    if not _needs_axiom_tax_itemization_choice(concept_ids):
        return
    unsupported = sum(not _is_co_household(case) for case in cases)
    if unsupported:
        raise RuntimeError(
            "Axiom itemization requires Colorado state tax for the SALT deduction. "
            f"{unsupported} of {len(cases)} cases lack Colorado scope. "
            "Select only Colorado cases or omit itemization-dependent concepts."
        )


def _prepare_cases_for_engines(
    cases: list[Case],
    engines: set[str],
    concept_ids: tuple[str, ...] = (),
    *,
    axiom_program: Path | None = None,
    axiom_compiled_program: Path | None = None,
    jurisdiction_fips: str | None = None,
) -> list[Case]:
    prepared = cases
    if "taxsim" in engines:
        prepared = attach_taxsim_inputs(prepared)
    if "taxcalc" in engines:
        prepared = attach_taxcalc_inputs(prepared)
    if "axiom" in engines and axiom_program is None and _wants_tax(concept_ids):
        _require_itemization_scope(prepared, concept_ids)
        prepared = attach_axiom_tax_inputs(prepared)
        if _needs_axiom_tax_itemization_choice(concept_ids):
            # One election per tax unit on every lane: the candidate with the
            # lower federal income tax (26 USC 63(e)), whatever concepts the
            # lane compares, so a state-only lane reports the state tax of
            # the election the federal lanes select.
            prepared = attach_axiom_tax_itemization_choice(prepared)
    if "axiom" in engines and _wants_snap(concept_ids):
        # Two paths:
        # - Generic: a compiled program + jurisdiction FIPS were provided.
        #   Drives projection from the program artifact, filters by the
        #   requested state. Same code for any (jurisdiction, SNAP) pair.
        # - Legacy: Colorado-specific Python projection and FIPS filter.
        #   Preserved until the CO mapping is extracted as data
        #   (axiom-oracles#26 follow-up).
        if not _snap_covers_only_colorado(axiom_compiled_program, jurisdiction_fips):
            from .adapters.axiom.generic_inputs import attach_generic_inputs

            prepared = [
                case
                for case in prepared
                if _household_in_jurisdiction(case, jurisdiction_fips)
            ]
            prepared = attach_generic_inputs(
                prepared,
                compiled_program_path=axiom_compiled_program,
            )
        else:
            prepared = [case for case in prepared if _is_co_household(case)]
            prepared = attach_axiom_snap_co_inputs(prepared)
    elif (
        "axiom" in engines
        and axiom_compiled_program is not None
        and not _wants_tax(concept_ids)
    ):
        # Generic compiled-program path for non-SNAP, non-tax programs
        # (e.g. the us/ssi composition): project inputs from the program
        # artifact via the data-driven ECPS mapping, optionally filtered
        # to a jurisdiction.
        from .adapters.axiom.generic_inputs import attach_generic_inputs

        if jurisdiction_fips:
            prepared = [
                case
                for case in prepared
                if _household_in_jurisdiction(case, jurisdiction_fips)
            ]
        prepared = attach_generic_inputs(
            prepared,
            compiled_program_path=axiom_compiled_program,
        )
    return prepared


def _household_in_jurisdiction(case: Case, fips_prefix: str) -> bool:
    """Generic FIPS-prefix filter (replaces hardcoded _is_co_household)."""
    scope = case.scope
    if scope is None or not scope.geoid:
        return False
    return str(scope.geoid).startswith(fips_prefix)


def _snap_covers_only_colorado(
    axiom_compiled_program: Path | None, jurisdiction_fips: str | None
) -> bool:
    """Another state's SNAP needs both its compiled program and its FIPS code."""
    return axiom_compiled_program is None or not jurisdiction_fips


def _is_co_household(case: Case) -> bool:
    """Legacy Colorado-only filter; kept for the CO-specific SNAP path."""
    return _household_in_jurisdiction(case, "08")


def _require_taxsim_law_year(period: str, profile: str | None = None) -> None:
    """Fail before any work when the profile's TAXSIM binary rejects the year.

    The Linux and macOS executables in the pinned policyengine-taxsim release
    are different NBER builds with different law-year ranges
    (taxsim_pins.json); without this check a Linux run loads the whole
    population and then dies on the binary's ``STOP 1``. The binaries checked
    are the ones the pin profile resolves on this host, which are the only
    ones the runner will execute.
    """
    try:
        year = int(str(period).split("-", 1)[0])
    except ValueError as exc:
        raise click.ClickException(
            f"--period {period!r} does not start with a law year"
        ) from exc
    try:
        taxsim_pins.require_profile_law_years([year], profile=profile)
    except (taxsim_pins.TaxsimLawYearError, taxsim_pins.TaxsimPinError) as exc:
        raise click.ClickException(str(exc)) from exc


def _engine_identity(*runners: EngineAdapter) -> dict | None:
    """The report's ``engine_identity`` block: binaries the runners executed."""
    identity: dict = {}
    for runner in runners:
        if isinstance(runner, AxiomRulesRunner) and runner.engine_receipt:
            identity["axiom"] = dict(runner.engine_receipt)
        if isinstance(runner, TaxsimPackageRunner):
            taxsim = runner.taxsim_identity()
            if taxsim:
                identity["taxsim"] = taxsim
    return identity or None


def _echo_engine_identity(identity: dict | None) -> None:
    taxsim = (identity or {}).get("taxsim") or {}
    if taxsim.get("pin_profile"):
        click.echo(f"TAXSIM pin profile: {taxsim['pin_profile']}", err=True)
    for binary in taxsim.get("binaries", ()):
        click.echo(
            f"TAXSIM binary: {binary['path']} sha256 {binary['sha256'][:12]} "
            f"build {binary['build_observed'] or binary['build']} on "
            f"{binary['platform']}/{binary['machine']}"
            f"{'' if binary['pinned'] else ' (NOT the pinned binary)'}: "
            f"{binary['rows']} row(s)",
            err=True,
        )


def _resolve_period(period: str | None, left: str, right: str) -> str:
    if period:
        return period
    if "taxsim" in {left, right}:
        return TAXSIM_DEFAULT_PERIOD
    return DEFAULT_PERIOD


SNAP_DEFAULT_PERIOD = "2026-01"


def _build_runner(
    engine: str,
    accessnyc_mode: str,
    accessnyc_rules_dir: Path | None,
    accessnyc_python_path: Path | None,
    concept_ids: tuple[str, ...],
    *,
    axiom_program: Path | None = None,
    axiom_compiled_program: Path | None = None,
    axiom_compiled_program_sha256: str | None = None,
    axiom_engine_binary: Path | None = None,
    axiom_entity_id: str = "tax_unit",
    axiom_batch_size: int = 5_000,
    axiom_record_all_outputs: bool = False,
    paired_engine: str | None = None,
    taxsim_pin_profile: str | None = None,
) -> EngineAdapter:
    if engine == "accessnyc":
        if accessnyc_mode == "drools":
            return AccessNycDroolsRunner(accessnyc_rules_dir)
        if accessnyc_mode == "python":
            return AccessNycPythonRunner(
                repo_path=accessnyc_python_path,
                interested_programs=engine_targets_for_concepts(
                    list(concept_ids),
                    "accessnyc",
                ),
            )
        return AccessNycApiRunner(
            interested_programs=engine_targets_for_concepts(
                list(concept_ids),
                "accessnyc",
            )
        )
    if engine == "policyengine":
        if paired_engine == "taxsim":
            return PolicyEngineTaxsimRunner()
        return PolicyEngineRunner(batch_size=100 if _wants_snap(concept_ids) else 5_000)
    if engine == "axiom":
        # SNAP runs through a precompiled artifact (avoids re-compiling the
        # CO RuleSpec module on every case and the engine's `kind: reiteration`
        # support requirement). Tax concepts keep compiling fresh from the
        # generated oracle bridge imports.
        # When the caller passes --axiom-compiled-program (e.g. CA SNAP via
        # axiom-programs), use that artifact instead of the bundled CO one.
        wants_snap = _wants_snap(concept_ids) and axiom_program is None
        if axiom_compiled_program is not None:
            compiled_artifact = axiom_compiled_program
            compiled_artifact_sha = axiom_compiled_program_sha256
            program_name = "supplied Axiom program"
        elif wants_snap:
            compiled_artifact = US_SNAP_CO_COMPILED_ARTIFACT_PATH
            compiled_artifact_sha = US_SNAP_CO_COMPILED_ARTIFACT_SHA256
            program_name = "bundled Colorado SNAP program"
        else:
            compiled_artifact = None
            compiled_artifact_sha = None
            program_name = (
                "supplied Axiom program"
                if axiom_program is not None
                else "Axiom program generated for these outputs"
            )
        program_imports = ()
        generated_program_target = None
        program_rules = ()
        # An explicitly provided compiled artifact fully defines the program
        # (compose already resolved its imports); deriving imports from the
        # concept ids here would flip prune_unsupported_inputs and strip the
        # generic ECPS input records the artifact needs.
        if axiom_program is None and not wants_snap and axiom_compiled_program is None:
            if _wants_tax(concept_ids):
                program_name = "generated federal tax program"
                program_imports = _tax_oracle_imports_for_concepts(concept_ids)
                generated_program_target = US_TAX_ORACLE_BRIDGE_TARGET
                program_rules = _tax_oracle_program_rules_for_concepts(concept_ids)
            else:
                program_imports = _rulespec_imports_for_concepts(concept_ids)
                generated_program_target = (
                    program_imports[0] if program_imports else None
                )
        return AxiomRulesRunner(
            program_path=axiom_program,
            compiled_artifact_path=compiled_artifact,
            compiled_artifact_sha256=compiled_artifact_sha,
            binary_path=axiom_engine_binary,
            default_entity_id="household" if wants_snap else axiom_entity_id,
            default_entity="Household" if wants_snap else "TaxUnit",
            program_imports=program_imports,
            program_rules=program_rules,
            generated_program_target=generated_program_target,
            prune_unsupported_inputs=bool(program_imports),
            batch_size=axiom_batch_size,
            record_all_outputs=axiom_record_all_outputs,
            program_name=program_name,
        )
    if engine == "taxsim":
        return TaxsimPackageRunner(pin_profile=taxsim_pin_profile)
    if engine == "taxcalc":
        return TaxCalcPackageRunner()
    if engine == "prd":
        return PrdPackageRunner()
    if engine == "euromod":
        model_root = os.environ.get("EUROMOD_MODEL_ROOT")
        if not model_root:
            raise click.ClickException(
                "The euromod engine needs EUROMOD_MODEL_ROOT (a UKMOD or "
                "EUROMOD model directory), plus EUROMOD_COUNTRY and "
                "EUROMOD_SYSTEM; EUROMOD_PYTHON names the execution "
                "environment interpreter."
            )
        return EuromodPlatformRunner(
            model_root=model_root,
            country=os.environ.get("EUROMOD_COUNTRY", "UK"),
            system=os.environ.get("EUROMOD_SYSTEM", "UK_2025"),
            dataset=os.environ.get("EUROMOD_DATASET", "training_data"),
            template_dataset=os.environ.get("EUROMOD_TEMPLATE_DATASET") or None,
            country_code=int(os.environ.get("EUROMOD_COUNTRY_CODE", "15")),
            switches=_parse_euromod_switches(
                os.environ.get("EUROMOD_SWITCHES"),
                "EUROMOD_SWITCHES",
            ),
            policy_switch_overrides=_parse_euromod_switches(
                os.environ.get("EUROMOD_POLICY_SWITCHES"),
                "EUROMOD_POLICY_SWITCHES",
            ),
            constant_overrides=_parse_euromod_constant_overrides(
                os.environ.get("EUROMOD_CONSTANT_OVERRIDES"),
            ),
            # Month-period Axiom modules compare monthly-to-monthly (the
            # engine returns one month at the queried period), so suites
            # whose Axiom outputs are monthly disable the x12
            # annualization via EUROMOD_ANNUALIZE_OUTPUTS=false.
            annualize_outputs=os.environ.get(
                "EUROMOD_ANNUALIZE_OUTPUTS", "true"
            ).strip().lower()
            not in {"false", "0", "no"},
            extra_columns=_parse_euromod_extra_columns(
                os.environ.get("EUROMOD_EXTRA_COLUMNS"),
            ),
        )
    raise click.ClickException(f"Engine '{engine}' is not implemented yet.")


def _parse_euromod_constant_overrides(
    raw: str | None,
) -> tuple[tuple[str, str, str], ...]:
    try:
        return parse_constant_overrides(raw)
    except ValueError as error:
        raise click.ClickException(str(error)) from error


def _parse_euromod_extra_columns(raw: str | None) -> tuple[str, ...]:
    """Parse a comma-separated list of input columns absent from the template."""

    if not raw:
        return ()
    return tuple(dict.fromkeys(part.strip() for part in raw.split(",") if part.strip()))


def _parse_euromod_switches(
    raw: str | None,
    env_var: str = "EUROMOD_SWITCHES",
) -> tuple[tuple[str, bool], ...]:
    if not raw:
        return ()
    switches: list[tuple[str, bool]] = []
    for entry in raw.split(","):
        if not entry.strip():
            continue
        if "=" not in entry:
            raise click.ClickException(f"{env_var} entries must be name=on/off pairs.")
        name, value = entry.split("=", 1)
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            enabled = True
        elif normalized in {"0", "false", "no", "off"}:
            enabled = False
        else:
            raise click.ClickException(
                f"{env_var} values must be booleans or on/off strings."
            )
        switches.append((name.strip(), enabled))
    return tuple(switches)


def _tax_oracle_imports_for_concepts(concept_ids: tuple[str, ...]) -> tuple[str, ...]:
    del concept_ids
    # us:statutes/26/1411 (NIIT) is excluded from every composition until the
    # upstream duplicate-rule encoding is fixed: 1411 imports
    # us:statutes/26/911/a/1#foreign_earned_income_excluded_from_gross_income
    # (the child fragment) while 26/25B and 26/32 transitively reach
    # us:statutes/26/151 -> us:statutes/26/911/a, and BOTH 911/a and 911/a/1
    # define that rule name, so any closure containing 1411 plus either module
    # fails `axiom-rules-engine compile` with "duplicate derived rule". The
    # parent/fragment double definition is an axiom-encode artifact (the
    # parent should import the fragment's rule, not redefine it). Consequence
    # while excluded: the composed federal liability omits NIIT, and TAXSIM's
    # fiitax includes it (verified against the pinned 2.30.0 binary: fiitax =
    # v28 - credits + niit), so units with investment income above the 1411
    # thresholds carry a residual equal to TAXSIM's own `niit` output column.
    return tuple(
        import_ref
        for import_ref in US_TAX_ORACLE_IMPORTS
        if import_ref != "us:statutes/26/1411"
    )


def _tax_oracle_program_rules_for_concepts(
    concept_ids: tuple[str, ...],
) -> tuple[dict, ...]:
    del concept_ids
    # The bridge's generated `self_employment_income` shim
    # (max(0, net_earnings_from_self_employment)) predates the encoded
    # us:statutes/26/1402/b, which now defines the statutory rule of the same
    # name (with the $400 inclusion threshold and nonresident-alien
    # exception) and is pulled in transitively by the 1401/164(f) imports —
    # composing both fails `axiom-rules-engine compile` with "duplicate
    # derived rule". Bridge references resolve to the encoded 1402(b) rule,
    # which is the faithful one; the shim is dropped for every concept set.
    return tuple(
        rule
        for rule in US_TAX_ORACLE_PROGRAM_RULES
        if rule.get("name") != "self_employment_income"
    )


def _filter_for_accessnyc_mode(
    mappings: list[ProgramMapping],
    left: str,
    right: str,
    accessnyc_mode: str,
    accessnyc_python_path: Path | None,
) -> list[ProgramMapping]:
    if "accessnyc" not in {left, right} or accessnyc_mode != "python":
        return mappings

    runner = AccessNycPythonRunner(repo_path=accessnyc_python_path)
    available_codes = runner.available_program_codes()
    return [
        mapping
        for mapping in mappings
        if mapping.target_for_engine("accessnyc") in available_codes
    ]


@cli.group()
def taxsim() -> None:
    """Pinned TAXSIM binary commands (profiles, fetch, status)."""


_PLATFORM_CHOICES = click.Choice(["linux", "darwin", "windows", "current", "all"])


def _selected_platforms(platform_choice: str) -> list[str]:
    if platform_choice == "all":
        return list(taxsim_pins.PLATFORMS)
    return [taxsim_pins.normalize_platform(platform_choice)]


def _selected_profiles(profile: str | None, all_profiles: bool) -> list[str]:
    if all_profiles:
        if profile:
            raise click.ClickException("Pass --profile or --all-profiles, not both.")
        return taxsim_pins.profile_names()
    return [taxsim_pins.active_profile_name(profile)]


@taxsim.command("fetch-binaries")
@click.option("--profile", default=None, help="Pin profile (default: active).")
@click.option(
    "--all-profiles", is_flag=True, help="Fetch the binaries of every profile."
)
@click.option(
    "--platform",
    "platform_choice",
    type=_PLATFORM_CHOICES,
    default="current",
    show_default=True,
    help="Binary platform to fetch.",
)
@click.option(
    "--from-git-repo",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=None,
    help=(
        "Local PolicyEngine/policyengine-taxsim clone to read pinned git "
        "blobs from before trying the network."
    ),
)
def taxsim_fetch_binaries(
    profile: str | None,
    all_profiles: bool,
    platform_choice: str,
    from_git_repo: Path | None,
) -> None:
    """Download pinned TAXSIM binaries into the verified cache.

    Every download is checked against the pinned SHA-256 and size before it
    is written to $AXIOM_TAXSIM_CACHE_DIR (default
    ~/.cache/axiom-oracles/taxsim-binaries/<sha256>/<filename>).
    """

    try:
        profiles = _selected_profiles(profile, all_profiles)
        platforms = _selected_platforms(platform_choice)
        shas: list[str] = []
        for name in profiles:
            for system in platforms:
                for sha in taxsim_pins.get_profile(name).binary_shas(system):
                    if sha not in shas:
                        shas.append(sha)
        failures = []
        for sha in shas:
            binary = taxsim_pins.pinned_binary(sha)
            try:
                result = taxsim_pins.fetch_binary(sha, from_git_repo=from_git_repo)
            except taxsim_pins.TaxsimPinError as exc:
                failures.append(str(exc))
                continue
            click.echo(
                f"{result.status:8s} {sha[:12]} {binary.platform:7s} "
                f"{binary.build:14s} {result.path} ({result.source})"
            )
    except taxsim_pins.TaxsimPinError as exc:
        raise click.ClickException(str(exc)) from exc
    if failures:
        raise click.ClickException("\n".join(failures))


@taxsim.command("pin-status")
@click.option("--profile", default=None, help="Pin profile (default: active).")
@click.option("--all-profiles", is_flag=True, help="Report every profile.")
@click.option(
    "--platform",
    "platform_choice",
    type=_PLATFORM_CHOICES,
    default="current",
    show_default=True,
)
@click.option("--json-output", "--json", is_flag=True, help="Emit JSON.")
def taxsim_pin_status(
    profile: str | None,
    all_profiles: bool,
    platform_choice: str,
    json_output: bool,
) -> None:
    """Show the active pin profile, its resolution table, and binary status."""

    try:
        active, origin = taxsim_pins.active_profile(profile)
        names = taxsim_pins.profile_names() if all_profiles else [active]
        platforms = _selected_platforms(platform_choice)
        status = {
            "active_profile": active,
            "active_profile_source": origin,
            "default_profile": taxsim_pins.pin_document().default_profile,
            "policyengine_taxsim": taxsim_pins.pinned_version(),
            "profiles": [
                _profile_status(taxsim_pins.get_profile(name), platforms)
                for name in names
            ],
        }
    except taxsim_pins.TaxsimPinError as exc:
        raise click.ClickException(str(exc)) from exc
    if json_output:
        click.echo(json.dumps(status, indent=2, sort_keys=True))
        return
    click.echo(
        f"Active profile: {active} (from {origin}); default_profile: "
        f"{status['default_profile']}; policyengine-taxsim "
        f"{status['policyengine_taxsim']}"
    )
    for item in status["profiles"]:
        click.echo(f"\nProfile {item['name']}: {item['description']}")
        for row in item["resolution"]:
            click.echo(
                f"  {row['cells']:40s} {row['platform']:7s} -> "
                f"{row['sha256'][:12]} build {row['build']}"
            )
        for binary in item["binaries"]:
            where = binary["path"] or "not found"
            click.echo(
                f"  [{binary['status']:8s}] {binary['sha256'][:12]} "
                f"{binary['platform']:7s} {binary['build']:14s} {where}"
            )


def _profile_status(profile, platforms: list[str]) -> dict:
    resolution = []
    for system in platforms:
        if system not in profile.binaries:
            continue
        default_sha = profile.binaries[system]
        resolution.append(
            {
                "cells": "default (all other cells, incl. state 0)",
                "scope": taxsim_pins.DEFAULT_SCOPE,
                "platform": system,
                "sha256": default_sha,
                "build": taxsim_pins.pinned_binary(default_sha).build,
            }
        )
        for override in profile.overrides:
            sha = override.binaries[system]
            states = ",".join(
                f"{taxsim_pins.taxsim_state_postal(code)}({code})"
                for code in sorted(override.states)
            )
            years = ",".join(str(year) for year in sorted(override.years))
            resolution.append(
                {
                    "cells": f"{states} x {years}",
                    "scope": override.scope,
                    "platform": system,
                    "sha256": sha,
                    "build": taxsim_pins.pinned_binary(sha).build,
                }
            )
    binaries = []
    for system in platforms:
        for sha in profile.binary_shas(system):
            binary = taxsim_pins.pinned_binary(sha)
            candidates = taxsim_pins.inspect_candidates(sha)
            verified = [c for c in candidates if c.status == "verified"]
            mismatched = [c for c in candidates if c.status == "mismatch"]
            if verified:
                status, path = "verified", verified[0].path
            elif mismatched:
                status, path = "mismatch", mismatched[0].path
            else:
                status, path = "missing", None
            binaries.append(
                {
                    "sha256": sha,
                    "platform": binary.platform,
                    "build": binary.build,
                    "status": status,
                    "path": str(path) if path is not None else None,
                }
            )
    return {
        "name": profile.name,
        "description": profile.description,
        "resolution": resolution,
        "binaries": binaries,
    }


def _comparison_report(
    *,
    suite_name: str,
    population: str,
    locales: set[str],
    scope: GeographyScope | None,
    cases: list[Case],
    mappings: list[ProgramMapping],
    comparisons: list[HouseholdComparison],
) -> dict:
    return build_comparison_report(
        suite_name=suite_name,
        population=population,
        locales=locales,
        scope=scope,
        cases=cases,
        mappings=mappings,
        comparisons=comparisons,
    )


def _echo_comparison_report(report: dict) -> None:
    summary = report["summary"]
    click.echo(
        f"Population {report['population']} / suite {report['suite']} "
        f"({report['case_count']} cases, locales: {', '.join(report['locales'])})"
    )
    dataset = report.get("dataset_identity")
    if dataset:
        year_override = dataset.get("year_override")
        click.echo(
            f"Dataset {dataset.get('filename')} sha256 {dataset.get('sha256')} "
            f"({dataset.get('rows')} rows"
            + (f"; year override {year_override}" if year_override else "")
            + ")"
        )
    click.echo(
        f"Concepts: {len(report['concepts'])}; "
        f"comparisons: {summary['comparison_count']}; "
        f"mismatches: {summary['mismatch_count']}"
    )
    left_out = report.get("outputs_left_out")
    if left_out:
        click.echo(
            f"Left out: {left_out['count']} output(s) that nobody named and the "
            f"{left_out['program']} cannot answer"
        )
    if summary.get("undetermined_count"):
        click.echo(
            f"Without a value: {summary['undetermined_count']} output(s); the "
            "mismatch rows say why"
        )
    if not summary["mismatch_count"]:
        return
    click.echo("Mismatches:")
    if not report.get("cases"):
        mismatches = report.get("mismatches", [])
        for mismatch in mismatches[:MAX_CONSOLE_MISMATCHES]:
            click.echo(
                f"{mismatch['case_id']}: {mismatch['description']} "
                f"{mismatch['left']} != {mismatch['right']}"
                f"{_undetermined_note(mismatch)}"
            )
        _echo_omitted_mismatches(
            summary["mismatch_count"],
            min(len(mismatches), MAX_CONSOLE_MISMATCHES),
        )
        return
    printed = 0
    for case in report["cases"]:
        if not case["mismatches"]:
            continue
        case_printed = False
        for mismatch in case["mismatches"]:
            if printed >= MAX_CONSOLE_MISMATCHES:
                _echo_omitted_mismatches(summary["mismatch_count"], printed)
                return
            if not case_printed:
                click.echo(f"{case['case_id']}: {case['match_rate']:.1f}% match")
                case_printed = True
            click.echo(
                f"  {mismatch['description']}: "
                f"{mismatch['left']} != {mismatch['right']}"
                f"{_undetermined_note(mismatch)}"
            )
            printed += 1


def _undetermined_note(mismatch: dict) -> str:
    """Why a printed mismatch has no value, when an engine left it undetermined."""
    reasons: list[str] = []
    record = mismatch.get("undetermined")
    while record:
        reasons.extend(record["outputs"].values())
        record = record.get("other_side")
    return f" ({'; '.join(reasons)})" if reasons else ""


def _echo_omitted_mismatches(total_count: int, printed_count: int) -> None:
    omitted_count = total_count - printed_count
    if omitted_count <= 0:
        return
    click.echo(
        f"... {omitted_count} additional mismatches omitted; "
        "use --output for the full JSON report."
    )


if __name__ == "__main__":
    cli()
