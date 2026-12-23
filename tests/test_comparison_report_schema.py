import json

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from axiom_oracles.adapters.axiom.tax_projection import attach_axiom_tax_inputs_to_case
from axiom_oracles.comparison.comparator import Comparator
from axiom_oracles.comparison.mappings import ProgramMapping
from axiom_oracles.comparison.report import (
    COMPARISON_REPORT_SCHEMA_VERSION,
    MismatchKind,
    _case_report_metadata,
    build_comparison_report,
    strip_heavy_case_metadata,
)
from axiom_oracles.core.case import Case, Concepts, Entity
from axiom_oracles.core.results import EngineResult


def test_report_has_stable_schema_and_eligibility_mismatch_kind() -> None:
    mapping = ProgramMapping(
        standard="us:test#snap_eligible",
        description="SNAP eligibility",
        category="food",
        targets={"accessnyc": "S2R007", "policyengine": "is_snap_eligible"},
    )
    comparisons = Comparator([mapping]).compare(
        [EngineResult("accessnyc", "case-1", {"S2R007": True})],
        [EngineResult("policyengine", "case-1", {"is_snap_eligible": False})],
    )

    report = build_comparison_report(
        suite_name="nyc-synthetic",
        population="synthetic",
        locales={"US-NY-NYC"},
        scope=None,
        cases=[Case(case_id="case-1", period="2026")],
        mappings=[mapping],
        comparisons=comparisons,
    )

    assert report["schema_version"] == COMPARISON_REPORT_SCHEMA_VERSION
    assert report["engines"] == {"left": "accessnyc", "right": "policyengine"}
    assert report["summary"]["mismatches_by_kind"] == [
        {"value": MismatchKind.ELIGIBILITY_LEFT_ONLY, "count": 1}
    ]
    assert report["summary"]["errors_by_engine"] == {}
    assert report["mismatches"][0]["kind"] == MismatchKind.ELIGIBILITY_LEFT_ONLY
    assert report["cases"][0]["mismatches"][0]["kind"] == (
        MismatchKind.ELIGIBILITY_LEFT_ONLY
    )


def test_amount_mismatch_kind_is_reported_for_nonmatching_amounts() -> None:
    mapping = ProgramMapping(
        standard="us:test#income_tax",
        description="Federal income tax",
        category="tax",
        comparison="amount",
        tolerance=15,
        targets={"taxsim": "fiitax", "policyengine": "fiitax"},
    )
    comparisons = Comparator([mapping]).compare(
        [EngineResult("taxsim", 1, {"fiitax": 100})],
        [EngineResult("policyengine", 1, {"fiitax": 125})],
    )

    report = build_comparison_report(
        suite_name="taxsim-fixture",
        population="synthetic",
        locales=set(),
        scope=None,
        cases=[Case(case_id=1, period="2026")],
        mappings=[mapping],
        comparisons=comparisons,
    )

    assert report["summary"]["mismatches_by_kind"] == [
        {"value": MismatchKind.AMOUNT_DIFFERENCE, "count": 1}
    ]
    assert report["mismatches"][0]["difference"] == -25


def test_missing_output_mismatch_kind_and_engine_errors_are_reported() -> None:
    mapping = ProgramMapping(
        standard="us:test#income_tax",
        description="Federal income tax",
        category="tax",
        comparison="amount",
        tolerance=15,
        targets={"policyengine": "income_tax", "taxsim": "fiitax"},
    )
    comparisons = Comparator([mapping]).compare(
        [
            EngineResult(
                "policyengine",
                "case-1",
                {},
                errors=("income_tax: invalid state",),
            )
        ],
        [EngineResult("taxsim", "case-1", {"fiitax": 0})],
    )

    report = build_comparison_report(
        suite_name="taxsim-fixture",
        population="synthetic",
        locales=set(),
        scope=None,
        cases=[Case(case_id="case-1", period="2026")],
        mappings=[mapping],
        comparisons=comparisons,
    )

    # An errored engine run classifies its rows engine_error (the value is
    # missing BECAUSE the engine failed), with the failure on the row.
    assert report["summary"]["mismatches_by_kind"] == [
        {"value": MismatchKind.ENGINE_ERROR, "count": 1}
    ]
    assert report["summary"]["engine_error_count"] == 1
    assert report["mismatches"][0]["error"] == {
        "engine": "policyengine",
        "side": "left",
        "signature": "unclassified",
        "messages": ["income_tax: invalid state"],
    }
    assert report["summary"]["error_count"] == 1
    assert report["summary"]["errors_by_engine"] == {"policyengine": 1}
    assert report["mismatches"][0]["difference"] is None
    assert report["errors"] == [
        {
            "case_id": "case-1",
            "side": "left",
            "engine": "policyengine",
            "error": "income_tax: invalid state",
        }
    ]
    assert report["cases"][0]["left_errors"] == ["income_tax: invalid state"]
    assert report["aggregates"][0]["missing_left_count"] == 1


def _metadata_fixture_report(*, include_inputs: bool | None) -> dict:
    mapping = ProgramMapping(
        standard="us:test#income_tax",
        description="Federal income tax",
        category="tax",
        comparison="amount",
        targets={"axiom": "income_tax", "policyengine": "income_tax"},
    )
    comparisons = Comparator([mapping]).compare(
        [EngineResult("axiom", "case-1", {"income_tax": 0})],
        [EngineResult("policyengine", "case-1", {"income_tax": 0})],
    )

    return build_comparison_report(
        suite_name="taxsim-fixture",
        population="synthetic",
        locales=set(),
        scope=None,
        cases=[
            Case(
                case_id="case-1",
                period="2026",
                metadata={
                    "household_weight": 10,
                    "axiom_input_records": [{"name": "large"}],
                    "axiom_input_record_overlays": [[{"name": "overlay"}]],
                    "axiom_relations": [{"name": "relation"}],
                },
            )
        ],
        mappings=[mapping],
        comparisons=comparisons,
        include_inputs=include_inputs,
    )


def test_report_compacts_generated_axiom_metadata() -> None:
    report = _metadata_fixture_report(include_inputs=False)

    metadata = report["cases"][0]["metadata"]
    assert metadata["household_weight"] == 10
    assert metadata["axiom_input_records_count"] == 1
    assert metadata["axiom_input_record_overlays_count"] == 1
    assert metadata["axiom_relations_count"] == 1
    assert "axiom_input_records" not in metadata
    assert "axiom_input_record_overlays" not in metadata
    assert "axiom_relations" not in metadata


def test_small_suite_default_keeps_full_evidence() -> None:
    # include_inputs=None resolves by suite size; one case is well under the
    # limit, so the report keeps raw inputs and matched values.
    report = _metadata_fixture_report(include_inputs=None)

    case = report["cases"][0]
    assert case["metadata"]["axiom_input_records"] == [{"name": "large"}]
    assert case["metadata"]["axiom_input_records_count"] == 1
    assert case["matches"] == [
        {"concept": "us:test#income_tax", "left": 0, "right": 0}
    ]


def test_strip_heavy_case_metadata_keeps_counts() -> None:
    report = {
        "cases": [
            {
                "case_id": "c1",
                "metadata": {
                    "axiom_input_records": [{"name": "a"}, {"name": "b"}],
                    "axiom_relations": [{"name": "r"}],
                    "household_summary": {"ages": [40]},
                },
            }
        ]
    }
    slim = strip_heavy_case_metadata(report)
    md = slim["cases"][0]["metadata"]
    assert "axiom_input_records" not in md
    assert md["axiom_input_records_count"] == 2
    assert md["axiom_relations_count"] == 1
    assert "ages" not in md["household_summary"]
    # original untouched
    assert "axiom_input_records" in report["cases"][0]["metadata"]


@pytest.mark.parametrize("path", ["ordinary", "dashboard", "chunk"])
@settings(max_examples=12, deadline=None)
@given(wages=st.integers(0, 30).map(lambda n: 10_000 * n), trace=st.booleans())
@example(wages=200_000, trace=True)
@example(wages=200_000, trace=False)
def test_filer_records_stay_in_full_evidence_only(path, wages, trace):
    from scripts.emit_case_artifacts import compact_case

    case = attach_axiom_tax_inputs_to_case(Case(
        case_id="synthetic",
        period="2026",
        entities=tuple(
            Entity(f"private-{role}", "person", facts={
                Concepts.HOUSEHOLD_RELATION: role,
                Concepts.PERSON_AGE: 40,
                Concepts.YEARLY_EARNED_INCOME: income,
            })
            for role, income in (("HeadOfHousehold", wages), ("Spouse", 10_000))
        ),
    ))
    case.metadata["axiom_result_aggregation_applied"] = {
        "components": [{"entity_id": "private-Spouse", "values": {"tax": 100}}]
    }
    if trace:
        case.metadata["axiom_all_outputs"] = {"tax": 100}
    full = _case_report_metadata(case, include_inputs=True)
    row = {"metadata": full}
    if path == "ordinary":
        public = _case_report_metadata(case, include_inputs=False)
    elif path == "dashboard":
        public = strip_heavy_case_metadata({"cases": [row]})["cases"][0]["metadata"]
    else:
        public = compact_case(row, {})
        assert public["h"] == {"n": 2, "e": wages + 10_000, "a": []}
    encoded = json.dumps(public)
    for private in ("private-", "result_aggregation", "yearly_earned_income_per_person", '"ages"'):
        assert private not in encoded
    assert full["axiom_result_aggregation_applied"]["components"]
    assert full["axiom_result_aggregation"]["entity_ids_by_output"]
    if wages > 184_500:
        assert full["axiom_result_aggregation"]["input_records_by_output"]


def test_executed_axiom_receipt_survives_comparison_and_report():
    receipt = {"repository": "TheAxiomFoundation/axiom-rules-engine",
               "commit": "b" * 40, "binary_sha256": "e" * 64, "version": "0.2.2"}
    mapping = ProgramMapping(
        standard="us:test#amount", targets={"axiom": "amount", "oracle": "amount"},
        description="Receipt propagation", category="fixture",
    )
    comparisons = Comparator([mapping]).compare(
        [EngineResult("axiom", 1, {"amount": 10}, raw={"engine_receipt": receipt})],
        [EngineResult("oracle", 1, {"amount": 10})],
    )
    report = build_comparison_report(
        suite_name="receipt", population="fixture", locales=set(), scope=None,
        cases=[Case(case_id=1, period="2026")], mappings=[mapping],
        comparisons=comparisons,
    )
    assert report["provenance"]["engine"] == receipt


@pytest.mark.parametrize("oracle", ["taxcalc", "taxsim"])
def test_ordinary_tax_reports_omit_other_projected_filer_rows(oracle):
    from axiom_oracles.cli import _prepare_cases_for_engines

    case = Case(
        "joint", "2026",
        metadata={
            "scope": {"type": "census_state", "geoid": "08"},
            "axiom_tax_unit_inputs": {"spouse_earned_income_for_cdcc": 10_000},
        },
        entities=tuple(
            Entity(role, "person", facts={
                Concepts.HOUSEHOLD_RELATION: role,
                Concepts.PERSON_AGE: 40,
                Concepts.YEARLY_EARNED_INCOME: wages,
            })
            for role, wages in (("Head", 200_000), ("Spouse", 10_000))
        ),
    )
    [prepared] = _prepare_cases_for_engines([case], {"axiom", oracle}, (Concepts.CDCC,))
    full = _case_report_metadata(prepared, include_inputs=True)
    dashboard = strip_heavy_case_metadata({"cases": [{"metadata": full}]})
    for key in (f"{oracle}_input", "axiom_tax_unit_inputs"):
        assert key in full
        assert key not in _case_report_metadata(prepared)
        assert key not in dashboard["cases"][0]["metadata"]
