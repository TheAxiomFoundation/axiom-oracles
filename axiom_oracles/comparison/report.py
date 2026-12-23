from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
import json
from pathlib import Path
import re
from typing import Any

from .comparator import (
    HouseholdComparison,
    VariableComparison,
    require_same_ids,
    require_unique_ids,
)
from .mappings import ProgramMapping
from ..conformance.attestation import EXECUTION_ATTESTATION_SCHEMA
from ..conformance.observations import observed_output_value
from ..core.case import Case, Concepts, canonical_concept_id
from ..core.geography import GeographyScope
from ..core.results import Value
from ..bridges.relation_binding import (
    merge_relation_binding_diagnostics,
    public_relation_binding_diagnostics,
)


COMPARISON_REPORT_SCHEMA_VERSION = "axiom.comparison_report.v2"


class MismatchKind:
    """Stable mismatch taxonomy for cross-oracle reports."""

    AMOUNT_DIFFERENCE = "amount_difference"
    ELIGIBILITY_LEFT_ONLY = "eligibility_left_only"
    ELIGIBILITY_RIGHT_ONLY = "eligibility_right_only"
    MISSING_LEFT = "missing_left"
    MISSING_RIGHT = "missing_right"
    MISSING_BOTH = "missing_both"
    VALUE_MISMATCH = "value_mismatch"
    # Either engine reported errors for the case: the row is a mismatch
    # whatever the values, and ``row["error"]`` says which engine failed and
    # how (interface contract C2).
    ENGINE_ERROR = "engine_error"


#: ``row["error"]["signature"]`` for an engine error whose messages carry no
#: ``<engine>-crash:<signature>`` prefix.
UNCLASSIFIED_ERROR_SIGNATURE = "unclassified"
_CRASH_MESSAGE = re.compile(r"^[A-Za-z0-9_.-]+-crash:(?P<signature>.+)$")


# Below this case count a suite is small enough to carry full evidence —
# every household's raw input records and both engines' values for MATCHED
# variables too, so a disagreement (or agreement) can be reproduced from the
# report alone. Large suites keep the compact household_summary only.
FULL_CASE_INPUT_LIMIT = 5_000


def build_comparison_report(
    *,
    suite_name: str,
    population: str,
    locales: set[str],
    scope: GeographyScope | None,
    cases: list[Case],
    mappings: list[ProgramMapping],
    comparisons: list[HouseholdComparison],
    include_inputs: bool | None = None,
) -> dict:
    """Build the stable JSON report shared by CLI, apps, and oracle wrappers.

    ``include_inputs=None`` (the default) resolves by suite size: suites at or
    under ``FULL_CASE_INPUT_LIMIT`` cases persist full per-case evidence.
    """

    if include_inputs is None:
        include_inputs = len(comparisons) <= FULL_CASE_INPUT_LIMIT
    accumulator = ComparisonReportAccumulator(
        suite_name=suite_name,
        population=population,
        locales=locales,
        scope=scope,
        mappings=mappings,
        include_inputs=include_inputs,
    )
    accumulator.add_batch(cases, comparisons)
    return accumulator.to_dict()


class ComparisonReportAccumulator:
    """Accumulate comparison reports across batches.

    When `case_rows_path` is supplied, per-case rows are written as JSONL and can
    later be streamed into the final JSON report without keeping every successful
    case row in memory. Returned-output observation rows are spooled the same
    way, beside it (:func:`observed_outputs_path`), so memory does not grow
    with the number of returned values. :meth:`write_json` writes the same
    bytes either way. The caller owns both files: the accumulator creates
    them and never deletes them, so pass a path in a directory the caller
    removes (the CLI uses a temporary directory).
    """

    def __init__(
        self,
        *,
        suite_name: str,
        population: str,
        locales: set[str],
        scope: GeographyScope | None,
        mappings: list[ProgramMapping],
        case_rows_path: Path | None = None,
        include_inputs: bool = False,
        dataset_identity: dict[str, Any] | None = None,
        outputs_left_out: Mapping[str, Any] | None = None,
        cases_left_out: int = 0,
    ) -> None:
        self.include_inputs = include_inputs
        # Comparable concepts the run chose itself and then left out, because
        # the Axiom program cannot answer them: the program, their number, and
        # each one with its missing outputs and the reasons. Nothing else in
        # the report names them. Written as ``outputs_left_out`` when present.
        self.outputs_left_out = outputs_left_out
        # Selected cases that never reach the engines, because Axiom's SNAP
        # covers one state. ``case_count`` doesn't count them, and a shard gives
        # the number for the whole run. Written as ``cases_left_out`` when there
        # are any.
        self.cases_left_out = cases_left_out
        # File-level identity of the population's source dataset (e.g. the
        # taxsim-csv loader's sha256/rows/year override), emitted as the
        # report's top-level ``dataset_identity`` block when present.
        self.dataset_identity = dataset_identity
        self.suite_name = suite_name
        self.population = population
        self.locales = set(locales)
        self.scope = scope
        self.mappings = list(mappings)
        require_unique_ids(
            [mapping.concept_id for mapping in self.mappings], "mapping concepts"
        )
        self._mappings_by_id = {
            mapping.concept_id: mapping for mapping in self.mappings
        }
        self._case_rows_path = case_rows_path
        self._case_rows: list[dict] = []
        self._output_rows_path = (
            observed_outputs_path(case_rows_path) if case_rows_path is not None else None
        )
        if self._case_rows_path is not None:
            self._case_rows_path.parent.mkdir(parents=True, exist_ok=True)
            self._case_rows_path.write_text("")
            self._output_rows_path.write_text("")

        self._case_count = 0
        self._match_count = 0
        self._mismatch_count = 0
        self._comparison_count = 0
        self._comparison_weight = 0.0
        self._match_weight = 0.0
        self._mismatch_weight = 0.0
        self._aggregate_buckets: dict[str, dict] = defaultdict(_aggregate_bucket)
        self._output_counts: Counter[tuple[str, str, str]] = Counter()
        # Only when no spool path was given; otherwise see _output_rows_path.
        self._output_rows: list[dict] = []
        self._mismatch_rows: list[dict] = []
        self._error_rows: list[dict] = []
        self._undetermined_rows: list[dict] = []
        self._left_engine: str | None = None
        self._right_engine: str | None = None
        self._seen_case_ids: set[int | str] = set()
        self._relation_binding_diagnostics: dict = {}
        self._engine_receipt: dict = {}
        self._axiom_receipt_presence: bool | None = None
        #: Executed-binary identity per engine (e.g. ``{"taxsim": {...}}``),
        #: written as the report's top-level ``engine_identity`` when set.
        self.engine_identity: dict | None = None

    @property
    def case_count(self) -> int:
        return self._case_count

    def add_batch(
        self,
        cases: list[Case],
        comparisons: list[HouseholdComparison],
    ) -> None:
        # Validate before mutating counters or appending rows: a partial batch
        # must never replace the submitted-case denominator with its survivors.
        case_ids = [case.case_id for case in cases]
        comparison_ids = [item.household_id for item in comparisons]
        require_unique_ids(case_ids, "submitted case IDs")
        require_unique_ids(comparison_ids, "comparison household IDs")
        require_same_ids(case_ids, comparison_ids, "comparison household IDs")
        repeated = self._seen_case_ids.intersection(case_ids)
        if repeated:
            raise ValueError(
                f"Case IDs repeated across batches: {sorted(repeated, key=repr)[:10]!r}"
            )
        cases_by_id = {case.case_id: case for case in cases}
        engine_pair = (
            (self._left_engine, self._right_engine)
            if self._left_engine is not None
            else _engine_pair(comparisons)
        )
        for item in comparisons:
            if (item.left_engine, item.right_engine) != engine_pair:
                raise ValueError("Comparison engine pair changed within the report")
            if not item.comparisons:
                raise ValueError(
                    f"No output comparisons for submitted case {item.household_id!r}"
                )
            actual_outputs = [value.variable for value in item.comparisons]
            require_unique_ids(actual_outputs, "compared output concepts")
            case = cases_by_id[item.household_id]
            available_outputs = [
                mapping.concept_id
                for mapping in self.mappings
                if mapping.target_for_engine(item.left_engine)
                and mapping.target_for_engine(item.right_engine)
            ]
            expected_outputs = (
                list(map(canonical_concept_id, case.outputs)) if case.outputs else available_outputs
            )
            unsupported = set(expected_outputs) - set(available_outputs)
            if unsupported:
                raise ValueError(
                    f"Unmapped requested outputs for case {item.household_id!r}: "
                    f"{sorted(unsupported)!r}"
                )
            require_unique_ids(expected_outputs, "requested output concepts")
            require_same_ids(
                expected_outputs,
                actual_outputs,
                f"output concepts for case {item.household_id!r}",
            )

        receipt = self._engine_receipt
        receipt_presence = self._axiom_receipt_presence
        for item in comparisons:
            if "axiom" in (item.left_engine, item.right_engine):
                present = bool(item.engine_receipt)
                if receipt_presence is not None and receipt_presence != present:
                    raise ValueError("Axiom comparisons mix missing and present executable receipts")
                receipt_presence = present
            if item.engine_receipt:
                if receipt and receipt != item.engine_receipt:
                    raise ValueError("Axiom executable identity changed between batches")
                receipt = dict(item.engine_receipt)
        self._engine_receipt = receipt
        self._axiom_receipt_presence = receipt_presence
        self._seen_case_ids.update(case_ids)
        if self._left_engine is None and comparisons:
            self._left_engine, self._right_engine = _engine_pair(comparisons)

        self._case_count += len(cases)
        for item in comparisons:
            for diagnostics in item.relation_binding_diagnostics.values():
                merge_relation_binding_diagnostics(
                    self._relation_binding_diagnostics,
                    public_relation_binding_diagnostics(diagnostics),
                )
        self._match_count += sum(item.match_count for item in comparisons)
        self._mismatch_count += sum(item.mismatch_count for item in comparisons)

        for item in comparisons:
            weight = _case_weight(cases_by_id.get(item.household_id))
            for comparison in item.comparisons:
                self._comparison_count += 1
                self._comparison_weight += weight
                if comparison.matches:
                    self._match_weight += weight
                else:
                    self._mismatch_weight += weight
                _update_aggregate_bucket(
                    self._aggregate_buckets[comparison.variable],
                    comparison,
                    weight,
                )
                for engine, values in (
                    (item.left_engine, comparison.left_output_values),
                    (item.right_engine, comparison.right_output_values),
                ):
                    rows = [dict(case_id=item.household_id, engine=engine,
                                 concept=comparison.variable, variable=variable, value=value)
                            for variable, value in values]
                    self._append_output_rows(rows)
                    evidence = {"attestation": {"executed": True}, "observed_outputs": rows,
                                "errors": list(item.left_errors) + list(item.right_errors)}
                    for row in rows:
                        if observed_output_value(
                            evidence, case_id=item.household_id, engine=engine,
                            concept=comparison.variable, output=row["variable"], value=row["value"],
                        ):
                            self._output_counts[(comparison.variable, engine, row["variable"])] += 1

        self._mismatch_rows.extend(
            _mismatch_rows(comparisons, cases_by_id, self._mappings_by_id)
        )
        self._error_rows.extend(_error_rows(comparisons))
        self._undetermined_rows.extend(_undetermined_rows(comparisons))
        self._append_case_rows(
            _case_rows(
                comparisons,
                cases_by_id,
                self._mappings_by_id,
                include_inputs=self.include_inputs,
            )
        )

    def to_dict(
        self, *, include_cases: bool = True, include_outputs: bool = True
    ) -> dict:
        """The report document; a streamed one reads its spools back.

        ``include_outputs=False`` leaves out ``observed_outputs``, so a
        caller that needs only the summary does not load every returned value.
        """
        return self._document(include_cases=include_cases, include_outputs=include_outputs)

    def _document(self, *, include_cases: bool, include_outputs: bool) -> dict:
        summary = {
            "match_count": self._match_count,
            "mismatch_count": self._mismatch_count,
            "comparison_count": self._comparison_count,
            "weighted": _weighted_summary_from_totals(
                self._comparison_weight,
                self._match_weight,
                self._mismatch_weight,
            ),
            "mismatches_by_concept": _count_rows(
                self._mismatch_rows,
                "concept",
            ),
            "mismatches_by_kind": _count_rows(self._mismatch_rows, "kind"),
            "mismatches_by_scenario": _count_rows(
                self._mismatch_rows,
                "scenario",
            ),
            "error_count": len(self._error_rows),
            "errors_by_engine": _count_object(self._error_rows, "engine"),
        }
        engine_error_count = sum(
            1
            for row in self._mismatch_rows
            if row.get("kind") == MismatchKind.ENGINE_ERROR
        )
        # Present only when a case errored, so reports without engine
        # errors keep their exact pre-existing summary shape.
        if engine_error_count:
            summary["engine_error_count"] = engine_error_count
        # The same rule: absent when every engine gave every value.
        if self._undetermined_rows:
            summary["undetermined_count"] = len(self._undetermined_rows)
        report = {
            **({"provenance": {
                "relation_binding_diagnostics": self._relation_binding_diagnostics,
            }} if self._relation_binding_diagnostics.get("count") else {}),
            "schema_version": COMPARISON_REPORT_SCHEMA_VERSION,
            "suite": self.suite_name,
            "population": self.population,
            "engines": {"left": self._left_engine, "right": self._right_engine},
            "locales": sorted(self.locales),
            "scope": self.scope.as_dict() if self.scope is not None else None,
            "concepts": _concept_rows(self.mappings),
            "case_count": self._case_count,
            "summary": summary,
            "aggregates": _aggregate_rows_from_buckets(
                self._aggregate_buckets,
                self.mappings,
            ),
            "output_bindings": {
                mapping.concept_id: {
                    engine: mapping.target_for_engine(engine)
                    for engine in (self._left_engine, self._right_engine) if engine
                }
                for mapping in self.mappings
            },
            **({"observed_outputs": list(self._iter_output_rows())}
               if include_outputs else {}),
            "attestation": self._attestation(),
            "mismatches": list(self._mismatch_rows),
            "errors": list(self._error_rows),
            **({"undetermined": list(self._undetermined_rows)}
               if self._undetermined_rows else {}),
            "cases": self._stored_case_rows() if include_cases else [],
        }
        if self.engine_identity:
            report["engine_identity"] = self.engine_identity
        receipt = self._engine_receipt or (self.engine_identity or {}).get("axiom")
        if receipt:
            report.setdefault("provenance", {})["engine"] = dict(receipt)
        if self.dataset_identity is not None:
            report["dataset_identity"] = self.dataset_identity
        if self.outputs_left_out:
            report["outputs_left_out"] = dict(self.outputs_left_out)
        if self.cases_left_out:
            report["cases_left_out"] = self.cases_left_out
        return report

    def _attestation(self) -> dict:
        """Stamp what this run actually executed (axiom-oracles#355).

        The conformance scoreboard reads this block to decide whether a report
        can cover an in-scope policy. Counts come from the same accumulators the
        summary is built from — a stamp that disagrees with the report body is
        rejected — and ``outputs`` names, per compared concept, the ENGINE
        VARIABLE each side was read from, so a covered policy's registered
        outputs can be tied to comparisons that really happened rather than to
        the suite's name.
        """
        return {
            "schema_version": EXECUTION_ATTESTATION_SCHEMA,
            "executed": True,
            "case_count": self._case_count,
            "comparison_count": self._comparison_count,
            "error_count": len(self._error_rows),
            "engines": {"left": self._left_engine, "right": self._right_engine},
            "outputs": _attested_output_rows(self._output_counts),
        }

    def write_json(self, path: Path) -> None:
        """Write the final report JSON, streaming per-case rows when possible."""

        report = self._document(include_cases=False, include_outputs=False)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w") as handle:
            handle.write("{\n")
            for key in sorted({*report, "observed_outputs"} - {"cases"}):
                if key == "observed_outputs":
                    _write_json_list_entry(handle, key, self._iter_output_rows())
                else:
                    handle.write(_top_level_json_entry(key, report[key]))
                handle.write(",\n")
            handle.write(f'  {json.dumps("cases")}: [')
            wrote_case = False
            for row in self._iter_case_rows():
                handle.write(",\n" if wrote_case else "\n")
                handle.write(_indented_json(row, 4))
                wrote_case = True
            if wrote_case:
                handle.write("\n")
            handle.write("  ]\n}\n")

    def _append_case_rows(self, rows: list[dict]) -> None:
        if self._case_rows_path is None:
            self._case_rows.extend(rows)
            return
        with self._case_rows_path.open("a") as handle:
            for row in rows:
                handle.write(json.dumps(row, sort_keys=True) + "\n")

    def _append_output_rows(self, rows: list[dict]) -> None:
        if self._output_rows_path is None:
            self._output_rows.extend(rows)
            return
        with self._output_rows_path.open("a") as handle:
            for row in rows:
                handle.write(json.dumps(row, sort_keys=True) + "\n")

    def _iter_output_rows(self):
        if self._output_rows_path is None:
            yield from self._output_rows
            return
        if not self._output_rows_path.exists():
            return
        with self._output_rows_path.open() as handle:
            for line in handle:
                if line.strip():
                    yield json.loads(line)

    def _stored_case_rows(self) -> list[dict]:
        return list(self._iter_case_rows())

    def _iter_case_rows(self):
        if self._case_rows_path is None:
            yield from self._case_rows
            return
        if not self._case_rows_path.exists():
            return
        with self._case_rows_path.open() as handle:
            for line in handle:
                if line.strip():
                    yield json.loads(line)


def classify_mismatch(
    comparison: VariableComparison,
    mapping: ProgramMapping | None = None,
    *,
    engine_error: bool = False,
) -> str:
    if engine_error:
        return MismatchKind.ENGINE_ERROR
    if comparison.left_value is None and comparison.right_value is None:
        return MismatchKind.MISSING_BOTH
    if comparison.left_value is None:
        return MismatchKind.MISSING_LEFT
    if comparison.right_value is None:
        return MismatchKind.MISSING_RIGHT

    comparison_type = mapping.comparison if mapping is not None else ""
    if comparison_type == "amount":
        return MismatchKind.AMOUNT_DIFFERENCE
    if comparison_type != "eligibility":
        return MismatchKind.VALUE_MISMATCH

    left_truthy = bool(comparison.left_value)
    right_truthy = bool(comparison.right_value)
    if left_truthy and not right_truthy:
        return MismatchKind.ELIGIBILITY_LEFT_ONLY
    if right_truthy and not left_truthy:
        return MismatchKind.ELIGIBILITY_RIGHT_ONLY
    return MismatchKind.VALUE_MISMATCH


def _engine_pair(
    comparisons: list[HouseholdComparison],
) -> tuple[str | None, str | None]:
    if not comparisons:
        return None, None
    first = comparisons[0]
    return first.left_engine, first.right_engine


def _mismatch_rows(
    comparisons: list[HouseholdComparison],
    cases_by_id: dict[int | str, Case],
    mappings_by_id: dict[str, ProgramMapping],
) -> list[dict]:
    rows = []
    for item in comparisons:
        case = cases_by_id.get(item.household_id)
        metadata = dict(case.metadata) if case is not None else {}
        engine_error = item.has_engine_errors
        error = _engine_error_record(item) if engine_error else None
        facts = metadata.get("selector_facts")
        for mismatch in item.mismatches():
            mapping = mappings_by_id.get(mismatch.variable)
            row = {
                "case_id": item.household_id,
                "scenario": metadata.get("scenario"),
                "yearly_earned_income": metadata.get("yearly_earned_income"),
                "ages": metadata.get("ages"),
                "pregnant_head": metadata.get("pregnant_head"),
                "concept": mismatch.variable,
                "description": mismatch.description,
                "kind": classify_mismatch(
                    mismatch, mapping, engine_error=engine_error
                ),
                "left": mismatch.left_value,
                "right": mismatch.right_value,
                "difference": mismatch.difference,
                "tolerance": mismatch.tolerance,
                "relative_tolerance": mismatch.relative_tolerance,
                "parent": mapping.parent if mapping is not None else None,
            }
            # Interface contract C3: a population's flat selector facts ride
            # verbatim on each of its mismatch rows, only when it sets them,
            # so structured disposition selectors can bound on them.
            if isinstance(facts, Mapping):
                row["facts"] = dict(facts)
            if error is not None:
                row["error"] = error
            undetermined = _undetermined_record(item, mismatch)
            if undetermined is not None:
                row["undetermined"] = undetermined
            rows.append(row)
    return rows


def engine_error_signature(
    messages: tuple[str, ...] | list[str],
    detail: Mapping | None = None,
) -> str:
    """Stable failure signature for an errored engine run.

    ``<engine>-crash:<signature>`` messages (contract C2, e.g.
    ``taxsim-crash:SIGFPE`` or ``taxsim-crash:rc=139``) yield their
    signature; otherwise a structured ``detail["signature"]`` is used; any
    other error is :data:`UNCLASSIFIED_ERROR_SIGNATURE`.
    """

    for message in messages:
        found = _CRASH_MESSAGE.match(str(message).strip())
        if found:
            return found.group("signature").strip()
    if isinstance(detail, Mapping):
        signature = detail.get("signature")
        if isinstance(signature, str) and signature.strip():
            return signature.strip()
    return UNCLASSIFIED_ERROR_SIGNATURE


def _engine_error_record(item: HouseholdComparison) -> dict:
    """``row["error"]`` for an errored case: which engine failed, and how.

    Describes the first errored side (left before right); when both sides
    errored the right side rides along under ``other_side``. A structured
    failure detail contributes the failing binary's sha256 and return code.
    """

    records = []
    for side, engine, errors, detail in (
        ("left", item.left_engine, item.left_errors, item.left_error_detail),
        ("right", item.right_engine, item.right_errors, item.right_error_detail),
    ):
        if not errors:
            continue
        record: dict[str, Any] = {
            "engine": engine,
            "side": side,
            "signature": engine_error_signature(errors, detail),
            "messages": [str(message) for message in errors],
        }
        if isinstance(detail, Mapping):
            if isinstance(detail.get("binary_sha256"), str):
                record["binary_sha256"] = detail["binary_sha256"]
            returncode = detail.get("returncode")
            if isinstance(returncode, int) and not isinstance(returncode, bool):
                record["returncode"] = returncode
        records.append(record)
    error = dict(records[0])
    if len(records) > 1:
        error["other_side"] = records[1]
    return error


def _error_rows(comparisons: list[HouseholdComparison]) -> list[dict]:
    rows = []
    for item in comparisons:
        for error in item.left_errors:
            rows.append(
                {
                    "case_id": item.household_id,
                    "side": "left",
                    "engine": item.left_engine,
                    "error": error,
                }
            )
        for error in item.right_errors:
            rows.append(
                {
                    "case_id": item.household_id,
                    "side": "right",
                    "engine": item.right_engine,
                    "error": error,
                }
            )
    return rows


def _undetermined_sides(
    item: HouseholdComparison, comparison: VariableComparison
) -> list[tuple[str, str, tuple[tuple[str, str], ...]]]:
    return [
        (side, engine, outputs)
        for side, engine, outputs in (
            ("left", item.left_engine, comparison.left_undetermined),
            ("right", item.right_engine, comparison.right_undetermined),
        )
        if outputs
    ]


def _undetermined_record(
    item: HouseholdComparison, comparison: VariableComparison
) -> dict | None:
    """``row["undetermined"]``: the outputs an engine left without a value, and why.

    Shaped like ``row["error"]``: the left side comes first, and the right side
    rides along under ``other_side`` when both have one. The row keeps its
    ``missing_*`` kind, so a reader that knows no reason still counts it as
    missing. Only this row has no value; an engine error covers the whole case.
    """

    records = [
        {"engine": engine, "side": side, "outputs": dict(outputs)}
        for side, engine, outputs in _undetermined_sides(item, comparison)
    ]
    if not records:
        return None
    record: dict[str, Any] = records[0]
    if len(records) > 1:
        record["other_side"] = records[1]
    return record


def _undetermined_rows(comparisons: list[HouseholdComparison]) -> list[dict]:
    """One row for each output an engine left without a value in a comparison."""
    return [
        {
            "case_id": item.household_id,
            "side": side,
            "engine": engine,
            "concept": comparison.variable,
            "output": output,
            "reason": reason,
        }
        for item in comparisons
        for comparison in item.comparisons
        for side, engine, outputs in _undetermined_sides(item, comparison)
        for output, reason in outputs
    ]


def _case_rows(
    comparisons: list[HouseholdComparison],
    cases_by_id: dict[int | str, Case],
    mappings_by_id: dict[str, ProgramMapping],
    *,
    include_inputs: bool = False,
) -> list[dict]:
    rows = []
    for item in comparisons:
        case = cases_by_id.get(item.household_id)
        facts = case.metadata.get("selector_facts") if case is not None else None
        error = _engine_error_record(item) if item.has_engine_errors else None
        row = {
            "case_id": item.household_id,
            "left_engine": item.left_engine,
            "right_engine": item.right_engine,
            "left_errors": list(item.left_errors),
            "right_errors": list(item.right_errors),
            "metadata": _case_report_metadata(
                case,
                include_inputs=include_inputs,
            ),
            "match_rate": item.match_rate,
            "mismatches": [
                _case_mismatch_row(
                    mismatch,
                    mappings_by_id,
                    engine_error=item.has_engine_errors,
                    facts=facts,
                    error=error,
                    undetermined=_undetermined_record(item, mismatch),
                )
                for mismatch in item.mismatches()
            ],
        }
        if include_inputs:
            # Matched values are evidence too: with them, the report alone
            # reproduces every compared value, not just the disagreements.
            row["matches"] = [
                {
                    "concept": comparison.variable,
                    "left": comparison.left_value,
                    "right": comparison.right_value,
                }
                for comparison in item.comparisons
                if comparison.matches
            ]
        rows.append(row)
    return rows


def _case_mismatch_row(
    mismatch: VariableComparison,
    mappings_by_id: dict[str, ProgramMapping],
    *,
    engine_error: bool = False,
    facts: Mapping | None = None,
    error: dict | None = None,
    undetermined: dict | None = None,
) -> dict:
    mapping = mappings_by_id.get(mismatch.variable)
    row = {
        "concept": mismatch.variable,
        "description": mismatch.description,
        "kind": classify_mismatch(mismatch, mapping, engine_error=engine_error),
        "left": mismatch.left_value,
        "right": mismatch.right_value,
        "difference": mismatch.difference,
        "tolerance": mismatch.tolerance,
        "relative_tolerance": mismatch.relative_tolerance,
        "parent": mapping.parent if mapping is not None else None,
    }
    if isinstance(facts, Mapping):
        row["facts"] = dict(facts)
    if error is not None:
        row["error"] = error
    if undetermined is not None:
        row["undetermined"] = undetermined
    return row


_COUNTED_EVIDENCE = (
    "axiom_input_records",
    "axiom_input_record_overlays",
    "axiom_relations",
    "axiom_all_outputs",
)


def compact_case_metadata(metadata: dict) -> dict:
    """Keep household aggregates without per-person inputs or results."""
    compact = dict(metadata)
    for key in _COUNTED_EVIDENCE:
        value = compact.pop(key, None)
        if isinstance(value, (list, tuple, dict)):
            compact.setdefault(f"{key}_count", len(value))
    # Even the number of plan keys reveals whether wages needed capping.
    compact.pop("axiom_result_aggregation", None)
    compact.pop("axiom_result_aggregation_applied", None)
    # The peer projections and supplied tax-unit overrides also contain
    # separate filer ages, wages or earnings limits.
    compact.pop("taxsim_input", None)
    compact.pop("taxcalc_input", None)
    compact.pop("axiom_tax_unit_inputs", None)
    summary = compact.get("household_summary")
    if isinstance(summary, dict):
        compact["household_summary"] = {
            key: value for key, value in summary.items()
            if key not in ("ages", "yearly_earned_income_per_person")
        }
    return compact


def _case_report_metadata(
    case: Case | None,
    *,
    include_inputs: bool = False,
) -> dict:
    if case is None:
        return {}
    compact = dict(case.metadata)
    summary = _household_summary(case)
    if summary:
        compact["household_summary"] = summary
    if not include_inputs:
        return compact_case_metadata(compact)
    relations = compact.get("axiom_relations")
    if isinstance(relations, (list, tuple)):
        # Roles guide tuple construction; public evidence keeps the tuple
        # and all other relation fields without changing producer metadata.
        compact["axiom_relations"] = [
            {key: value for key, value in record.items() if key != "roles"}
            if isinstance(record, dict) else record
            for record in relations
        ]
    for key in _COUNTED_EVIDENCE:
        value = compact.get(key)
        if isinstance(value, (list, tuple, dict)):
            compact[f"{key}_count"] = len(value)
    return compact


def _household_summary(case: Case) -> dict:
    """Extract a compact human-readable household snapshot from a Case.

    The comparison report stores one row per household. Reviewers triaging
    a specific mismatch want to see *who* the household actually is —
    member ages, total earned income, count — without re-running the
    projector. Pulls from the case's Person entities since ECPS-loaded
    cases keep per-person facts under entities[Person].facts."""

    ages: list[int] = []
    incomes: list[float] = []
    pregnant = False
    for entity in case.entities:
        if (entity.kind or "").lower() != "person":
            continue
        facts = entity.facts or {}
        age = facts.get(Concepts.PERSON_AGE)
        if isinstance(age, (int, float)):
            ages.append(int(age))
        income = facts.get(Concepts.YEARLY_EARNED_INCOME)
        if isinstance(income, (int, float)):
            incomes.append(float(income))
        if facts.get(Concepts.PREGNANT) is True:
            pregnant = True

    if not ages and not incomes:
        return {}

    summary: dict[str, Any] = {}
    if ages:
        summary["household_size"] = len(ages)
        summary["ages"] = ages
    if incomes:
        summary["yearly_earned_income_total"] = round(sum(incomes), 2)
        summary["yearly_earned_income_per_person"] = [round(v, 2) for v in incomes]
    if pregnant:
        summary["pregnant_member_present"] = True
    return summary


def _concept_rows(mappings: list[ProgramMapping]) -> list[dict]:
    return [
        {
            "id": mapping.concept_id,
            "description": mapping.description,
            "category": mapping.category,
            "comparison": mapping.comparison,
            "tolerance": mapping.tolerance,
            "relative_tolerance": mapping.relative_tolerance,
            "priority": mapping.priority,
            "components": list(mapping.components),
            "parent": mapping.parent,
        }
        for mapping in mappings
    ]


def _aggregate_rows(
    comparisons: list[HouseholdComparison],
    cases_by_id: dict[int | str, Case],
    mappings: list[ProgramMapping],
) -> list[dict]:
    buckets: dict[str, dict] = defaultdict(_aggregate_bucket)
    for item in comparisons:
        weight = _case_weight(cases_by_id.get(item.household_id))
        for comparison in item.comparisons:
            _update_aggregate_bucket(buckets[comparison.variable], comparison, weight)
    return _aggregate_rows_from_buckets(buckets, mappings)


def _update_aggregate_bucket(
    bucket: dict,
    comparison: VariableComparison,
    weight: float,
) -> None:
    bucket["comparison_count"] += 1
    bucket["comparison_weight"] += weight
    if comparison.matches:
        bucket["match_count"] += 1
        bucket["match_weight"] += weight
    else:
        bucket["mismatch_count"] += 1
        bucket["mismatch_weight"] += weight

    if comparison.left_value is None:
        bucket["missing_left_count"] += 1
    else:
        bucket["left_positive_weight"] += weight if bool(comparison.left_value) else 0
        bucket["left_weighted_sum"] += _to_number(comparison.left_value) * weight
    if comparison.right_value is None:
        bucket["missing_right_count"] += 1
    else:
        bucket["right_positive_weight"] += weight if bool(comparison.right_value) else 0
        bucket["right_weighted_sum"] += _to_number(comparison.right_value) * weight
    if comparison.left_value is None and comparison.right_value is None:
        bucket["missing_both_count"] += 1


def _attested_output_rows(
    counts: Counter[tuple[str, str, str]],
) -> list[dict]:
    """Per-concept, per-engine evidence of which variables the run compared.

    Counts include only targets with a nonmissing value in each engine result.
    A missing list component makes its mapped value ``None``; other nonmissing
    components remain evidence of the variables the engine returned.
    """
    return [
        {
            "concept": concept,
            "engine": engine,
            "variable": variable,
            "comparisons": count,
        }
        for (concept, engine, variable), count in sorted(counts.items())
        if count > 0
    ]


def _aggregate_rows_from_buckets(
    buckets: dict[str, dict],
    mappings: list[ProgramMapping],
) -> list[dict]:
    rows = []
    for mapping in mappings:
        bucket = buckets.get(mapping.concept_id)
        if bucket is None or not bucket["comparison_count"]:
            continue
        row = {
            "concept": mapping.concept_id,
            "description": mapping.description,
            "category": mapping.category,
            "comparison": mapping.comparison,
            "parent": mapping.parent,
            "components": list(mapping.components),
            "comparison_count": bucket["comparison_count"],
            "mismatch_count": bucket["mismatch_count"],
            "missing_left_count": bucket["missing_left_count"],
            "missing_right_count": bucket["missing_right_count"],
            "missing_both_count": bucket["missing_both_count"],
            "match_rate": _percentage(
                bucket["match_count"],
                bucket["comparison_count"],
            ),
            "comparison_weight": _clean_float(bucket["comparison_weight"]),
            "match_weight": _clean_float(bucket["match_weight"]),
            "mismatch_weight": _clean_float(bucket["mismatch_weight"]),
            "weighted_match_rate": _percentage(
                bucket["match_weight"],
                bucket["comparison_weight"],
            ),
        }
        if mapping.comparison == "amount":
            row.update(
                {
                    "left_weighted_sum": _clean_float(bucket["left_weighted_sum"]),
                    "right_weighted_sum": _clean_float(bucket["right_weighted_sum"]),
                    "weighted_difference": _clean_float(
                        bucket["left_weighted_sum"]
                        - bucket["right_weighted_sum"]
                    ),
                }
            )
        else:
            left_rate = _percentage(
                bucket["left_positive_weight"], bucket["comparison_weight"]
            )
            right_rate = _percentage(
                bucket["right_positive_weight"], bucket["comparison_weight"]
            )
            row.update(
                {
                    "left_positive_weight": _clean_float(
                        bucket["left_positive_weight"]
                    ),
                    "right_positive_weight": _clean_float(
                        bucket["right_positive_weight"]
                    ),
                    "left_positive_rate": left_rate,
                    "right_positive_rate": right_rate,
                    "positive_rate_difference": _percentage(
                        bucket["left_positive_weight"]
                        - bucket["right_positive_weight"],
                        bucket["comparison_weight"],
                    ),
                    "quality_flags": _quality_flags(
                        left_rate, right_rate, no_values=_sides_without_values(bucket)
                    ),
                }
            )
        rows.append(row)
    return rows


def _sides_without_values(aggregate: Mapping[str, Any]) -> list[str]:
    """The sides that gave no value in any of the concept's comparisons."""
    count = aggregate["comparison_count"]
    return [
        side
        for side in ("left", "right")
        if count and aggregate.get(f"missing_{side}_count") == count
    ]


def _quality_flags(
    left_rate: float, right_rate: float, *, no_values: Sequence[str] = ()
) -> list[dict]:
    """Detect degenerate positive-rate divergence on binary comparisons.

    A binary engine that *never* returns True (or *always* returns True) while
    the counterpart engine has real spread is almost certainly broken —
    "agreement" on the dominant outcome can mask a silent failure where the
    pipeline returns a constant. We flag these explicitly so the dashboard
    and CLI surface them next to the match rate.

    A side in ``no_values`` returned nothing, neither True nor False, so its
    rate of 0 describes no outcome and convicts neither engine.
    """
    if no_values:
        engines = " and ".join(no_values)
        return [{
            "severity": "alarm",
            "code": "no_values",
            "message": (
                f"No value from the {engines} engine in any case, so the "
                "positive rates compare nothing. The mismatch rows say why "
                "where the engine gave a reason."
            ),
        }]
    flags: list[dict] = []
    if left_rate == 0 and right_rate > 0:
        flags.append({
            "severity": "alarm",
            "code": "left_always_false",
            "message": (
                f"Left engine never returned True ({left_rate:.1f}%) while "
                f"right engine returned True for {right_rate:.1f}% of cases "
                "— match rate likely reflects agreement on the dominant False "
                "outcome, not real agreement."
            ),
        })
    if left_rate == 100 and right_rate < 100:
        flags.append({
            "severity": "alarm",
            "code": "left_always_true",
            "message": (
                f"Left engine returned True for {left_rate:.1f}% of cases "
                f"while right engine returned True for {right_rate:.1f}% — "
                "likely over-permissive (missing eligibility tests) or "
                "always-true bug."
            ),
        })
    if right_rate == 0 and left_rate > 0:
        flags.append({
            "severity": "alarm",
            "code": "right_always_false",
            "message": (
                f"Right engine never returned True while left engine "
                f"returned True for {left_rate:.1f}% — right pipeline likely "
                "broken."
            ),
        })
    if right_rate == 100 and left_rate < 100:
        flags.append({
            "severity": "alarm",
            "code": "right_always_true",
            "message": (
                f"Right engine returned True for 100% of cases while left "
                f"returned True for {left_rate:.1f}% — right likely "
                "over-permissive."
            ),
        })
    return flags


def _aggregate_bucket() -> dict[str, float | int]:
    return {
        "comparison_count": 0,
        "match_count": 0,
        "mismatch_count": 0,
        "comparison_weight": 0.0,
        "match_weight": 0.0,
        "mismatch_weight": 0.0,
        "left_positive_weight": 0.0,
        "right_positive_weight": 0.0,
        "left_weighted_sum": 0.0,
        "right_weighted_sum": 0.0,
        "missing_left_count": 0,
        "missing_right_count": 0,
        "missing_both_count": 0,
    }


def _weighted_summary(
    comparisons: list[HouseholdComparison],
    cases_by_id: dict[int | str, Case],
) -> dict[str, float]:
    comparison_weight = 0.0
    match_weight = 0.0
    mismatch_weight = 0.0
    for item in comparisons:
        weight = _case_weight(cases_by_id.get(item.household_id))
        for comparison in item.comparisons:
            comparison_weight += weight
            if comparison.matches:
                match_weight += weight
            else:
                mismatch_weight += weight
    return _weighted_summary_from_totals(
        comparison_weight,
        match_weight,
        mismatch_weight,
    )


def _weighted_summary_from_totals(
    comparison_weight: float,
    match_weight: float,
    mismatch_weight: float,
) -> dict[str, float]:
    return {
        "comparison_weight": _clean_float(comparison_weight),
        "match_weight": _clean_float(match_weight),
        "mismatch_weight": _clean_float(mismatch_weight),
        "match_rate": _percentage(match_weight, comparison_weight),
    }


def _case_weight(case: Case | None) -> float:
    if case is None:
        return 1.0
    value = case.metadata.get("household_weight", 1)
    try:
        return float(value)
    except (TypeError, ValueError):
        return 1.0


def _count_rows(rows: list[dict], key: str) -> list[dict]:
    counts = Counter(row.get(key) for row in rows)
    return [
        {"value": value, "count": count}
        for value, count in sorted(
            counts.items(),
            key=lambda item: (-item[1], item[0] or ""),
        )
    ]


def _count_object(rows: list[dict], key: str) -> dict[str, int]:
    """Return certificate-safe named counters instead of display rows."""

    counts = Counter(
        str(row[key]) for row in rows if row.get(key) is not None
    )
    return dict(sorted(counts.items()))


def _to_number(value: Value) -> float:
    if value is None:
        return 0.0
    if isinstance(value, bool):
        return float(value)
    return float(value)


def _percentage(numerator: float, denominator: float) -> float:
    if denominator == 0:
        return 0
    return _clean_float(numerator / denominator * 100)


def _clean_float(value: float) -> float:
    rounded = round(float(value), 6)
    if rounded.is_integer():
        return int(rounded)
    return rounded


def strip_heavy_case_metadata(report: dict) -> dict:
    """Drop raw input-record dumps from every case row, keeping counts.

    Committed dashboard copies must never carry them — at roughly 2 MB per
    generic-projector household they turn a small suite's dashboard copy
    into gigabytes — while the full reports/ artifact stays the complete
    record and feeds the case-explorer input panel via
    scripts/emit_case_artifacts.py.
    """

    cases = report.get("cases")
    if not cases:
        return report
    slim_cases = []
    for case in cases:
        metadata = case.get("metadata")
        if metadata:
            case = {**case, "metadata": compact_case_metadata(metadata)}
        slim_cases.append(case)
    return {**report, "cases": slim_cases}


def observed_outputs_path(case_rows_path: Path) -> Path:
    """Where a streamed report spools its returned-output rows."""
    return case_rows_path.with_name(case_rows_path.name + ".observed_outputs.jsonl")


def _write_json_list_entry(handle, key: str, rows) -> None:
    """Stream ``_top_level_json_entry(key, list(rows))``, one row at a time."""
    handle.write(f"  {json.dumps(key)}: [")
    wrote = False
    for row in rows:
        handle.write(",\n" if wrote else "\n")
        handle.write(_indented_json(row, 4))
        wrote = True
    handle.write("\n  ]" if wrote else "]")


def _top_level_json_entry(key: str, value: object) -> str:
    return f"  {json.dumps(key)}: {_indented_json(value, 2).lstrip()}"


def _indented_json(value: object, spaces: int) -> str:
    prefix = " " * spaces
    text = json.dumps(value, indent=2, sort_keys=True)
    return prefix + text.replace("\n", f"\n{prefix}")
