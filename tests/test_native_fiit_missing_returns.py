"""Only finite returned FIIT values enter arithmetic or match denominators."""

import importlib.util
import json
import math
import shutil
import subprocess
import sys
from copy import deepcopy
from dataclasses import replace
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace

import pytest
from hypothesis import example, given, settings, strategies as st

from axiom_oracles.bridges import tax_populace as tax_microcosm
from axiom_oracles.conformance.attestation import attest
from axiom_oracles.conformance.fiit import FIIT_SURFACE_CONCEPT_IDS
from axiom_oracles.conformance.loader import Universe, parse
from axiom_oracles.conformance.scoreboard import score_jurisdiction
from axiom_oracles.conformance.unexplained import published_unexplained

ROOT = Path(__file__).parents[1]
BUN = shutil.which("bun")
VIEWS = ("dashboard", "scoreboard")
MISSING_ERROR = "fiit-ecps: listed compared rows (1) exceed compared mismatches (0)"
DISAGREEMENTS = [
    ("employee-medicare", (0, "employee_medicare_tax")),
    ("ctc", (1, "ctc_maximum_before_phaseout")),
]
INVALID = [
    pytest.param(None, id="missing"),
    pytest.param(math.nan, id="nan"),
    pytest.param(math.inf, id="infinity"),
    pytest.param(-math.inf, id="negative-infinity"),
]


class Frame:
    def __init__(self, rows):
        self.iloc = rows

    def reset_index(self, **_kwargs):
        return self

    def iterrows(self):
        return iter(enumerate(self.iloc))


@lru_cache
def runner():
    spec = importlib.util.spec_from_file_location("fiit_r14_runner", ROOT / "scripts/run_comparison.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@lru_cache
def universe():
    source = parse(ROOT / "conformance/us-pe.yaml")
    policy = replace(source.by_name()["employee_medicare_tax"], suite="fiit-ecps")
    return Universe(source.jurisdiction, source.oracle, [policy])


def produce(oracle_value, axiom_value, *, sibling=0, surface="employee-medicare", disagreement=None):
    specs = tax_microcosm.SURFACE_OUTPUTS[surface]
    name, output = next(iter(specs.items()))
    pe_rows = [{spec["pe"]: sibling for spec in specs.values()},
               {spec["pe"]: 0 for spec in specs.values()}]
    pe_rows[1][output["pe"]] = oracle_value
    if disagreement is not None:
        index, other = disagreement
        pe_rows[index][specs[other]["pe"]] = 50
    results = [{"outputs": {
        spec["axiom"]: {"kind": "quantity", "value": {"value": amount}}
        for spec in specs.values()
    }} for amount in (sibling, 0)]
    results[1]["outputs"][output["axiom"]]["value"]["value"] = axiom_value
    raw = tax_microcosm.compare_outputs(
        pe_data={"tax_units": Frame(pe_rows), "persons": Frame(pe_rows),
                 "tax_unit_ids": [1, 2], "person_ids": [1, 2]},
        axiom_outputs_by_surface={surface: results}, tolerance=0, relative_tolerance=0,
    ).to_json()
    return raw, name


def adapt(raw):
    # The retained native ledger must be portable through strict JSON too.
    return runner()._adapt_tax_ecps_to_v2(
        json.loads(json.dumps(deepcopy(raw), allow_nan=False)), {}, suite="fiit-ecps",
    )


def publish(raw, *, stamped):
    report = adapt(raw)
    if not stamped:
        report.pop("attestation")
    evidence = attest(report, oracle=universe().oracle)
    board, _ = score_jurisdiction(universe(), [report])
    return report, evidence, board


def assert_invalid(raw, report, evidence, board, *, engine, name="employee_medicare_tax"):
    assert raw["compared_values"] == report["summary"]["comparison_count"] == 1
    assert report["summary"]["match_count"] == 1
    assert raw["mismatch_count"] == report["summary"]["mismatch_count"] == 1
    assert raw["uncompared_mismatches"] == report["summary"]["uncompared_mismatches"] == 1
    assert raw["errors"] == [{
        "engine": engine, "case_id": "person_2", "surface": "employee-medicare",
        "output": name, "error": "missing_or_nonfinite_output",
    }]
    assert report["errors"] == [{
        "engine": engine, "case_id": "ecps-person_2", "surface": "employee-medicare",
        "concept": "us:tax/payroll#employee_medicare",
        "output": name, "error": "missing_or_nonfinite_output",
    }]
    assert report["summary"]["error_count"] == 1
    assert report["summary"]["errors_by_engine"] == {engine: 1}
    assert report["summary"]["weighted"]["mismatch_weight"] == 0
    for aggregate in report["aggregates"]:
        assert aggregate["comparison_count"] == aggregate["match_weight"] == 1
        assert aggregate["mismatch_weight"] == 0
        assert aggregate["uncompared_mismatches"] == 1
    summary = raw["output_summary"][0]
    assert summary["compared"] == summary["uncompared_mismatches"] == summary["mismatches"] == 1
    assert not evidence.eligible
    assert board.covered == 0
    assert not board.conformant
    assert len(raw["observed_outputs"]) == 2
    invalid_side = "value" if engine == "policyengine" else "counterpart_value"
    assert raw["observed_outputs"][1][invalid_side] is None


@pytest.mark.parametrize("sibling", [0, 50])
@pytest.mark.parametrize("invalid", INVALID[:2])
@pytest.mark.parametrize("stamped", [False, True], ids=["unstamped", "stamped"])
def test_missing_oracle_with_clean_sibling_is_not_a_match(sibling, invalid, stamped):
    """The reviewer's eight reachable attacks must fail across publication."""
    raw, name = produce(invalid, 0, sibling=sibling)
    assert_invalid(raw, *publish(raw, stamped=stamped), engine="policyengine", name=name)


@pytest.mark.parametrize("value,side", [(None, "axiom"), (math.nan, "axiom"),
                                        (0, "policyengine"), (False, "policyengine")])
@pytest.mark.parametrize("stamped", [False, True], ids=["unstamped", "stamped"])
def test_review_controls_preserve_missing_axiom_mismatch_and_real_zero(value, side, stamped):
    """Eight controls retain Axiom failure and genuine zero/False agreement."""
    raw, name = produce(value if side == "policyengine" else 0,
                        value if side == "axiom" else 0)
    report, evidence, board = publish(raw, stamped=stamped)
    if side == "axiom":
        assert_invalid(raw, report, evidence, board, engine=side, name=name)
    else:
        assert raw["compared_values"] == report["summary"]["match_count"] == 2
        assert raw["mismatch_count"] == report["summary"]["error_count"] == 0
        assert evidence.eligible and board.covered == 1 and board.conformant
        assert raw["observed_outputs"][1]["value"] == value


@pytest.mark.parametrize("invalid", INVALID[2:])
@pytest.mark.parametrize("side", ["axiom", "policyengine"])
@pytest.mark.parametrize("stamped", [False, True])
def test_infinity_remains_a_diagnostic_mismatch_outside_comparison_counts(invalid, side, stamped):
    raw, name = produce(invalid if side == "policyengine" else 0,
                        invalid if side == "axiom" else 0)
    assert_invalid(raw, *publish(raw, stamped=stamped), engine=side, name=name)


def test_finite_disagreement_keeps_its_comparison_and_mismatch_weight():
    raw, _ = produce(50, 0)
    report, evidence, board = publish(raw, stamped=False)
    assert raw["compared_values"] == report["summary"]["comparison_count"] == 2
    assert report["summary"]["match_count"] == report["summary"]["mismatch_count"] == 1
    assert report["summary"]["weighted"]["mismatch_weight"] == 1
    assert raw["uncompared_mismatches"] == 0
    assert raw["errors"] == []
    assert evidence.eligible and board.covered == 1 and not board.conformant


def test_both_invalid_engines_record_one_failed_pair_and_two_errors():
    raw, _ = produce(None, math.nan)
    report, evidence, board = publish(raw, stamped=True)
    assert raw["compared_values"] == report["summary"]["match_count"] == 1
    assert raw["mismatch_count"] == raw["uncompared_mismatches"] == 1
    assert report["summary"]["error_count"] == 2
    assert report["summary"]["errors_by_engine"] == {"axiom": 1, "policyengine": 1}
    assert not evidence.eligible and not board.covered and not board.conformant
    assert len(report["mismatches"]) == 1
    assert report["mismatches"][0]["uncompared"] is True
    assert [published_unexplained(report, view=view) for view in VIEWS] == [0, 0]
    assert report["errors"] == [
        {**error, "case_id": "ecps-person_2", "concept": "us:tax/payroll#employee_medicare"}
        for error in raw["errors"]
    ]


def test_fiit_error_order_and_unusable_case_ids_are_preserved():
    raw, _ = produce(None, None)
    raw["errors"][1:1] = ["diagnostic", {"case_id": False, "surface": "unknown", "error": "stopped"}]
    report = adapt(raw)
    assert report["errors"] == [
        {**raw["errors"][0], "case_id": "ecps-person_2", "concept": "us:tax/payroll#employee_medicare"},
        "diagnostic",
        {"case_id": False, "surface": "unknown", "error": "stopped", "concept": None},
        {**raw["errors"][3], "case_id": "ecps-person_2", "concept": "us:tax/payroll#employee_medicare"},
    ]
    assert report["attestation"]["error_count"] == report["summary"]["error_count"] == 4
    assert report["summary"]["errors_by_engine"] == {"axiom": 2, "policyengine": 1}


def test_shard_merge_sums_uncompared_diagnostic_mismatches():
    spec = importlib.util.spec_from_file_location("fiit_r14_merge", ROOT / "scripts/merge_shard_reports.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    raw, _ = produce(None, 0)
    report, _, _ = publish(raw, stamped=False)
    merged = module.merge([deepcopy(report), deepcopy(report)])
    assert merged["summary"]["uncompared_mismatches"] == 2
    assert merged["summary"]["comparison_count"] == merged["summary"]["match_count"] == 2
    assert merged["summary"]["mismatch_count"] == merged["summary"]["error_count"] == 2
    for aggregate in merged["aggregates"]:
        assert aggregate["uncompared_mismatches"] == aggregate["mismatch_count"] == 2
        assert aggregate["mismatch_weight"] == 0
    assert not attest(merged, oracle=universe().oracle).eligible


def missing_return(surface, side):
    return produce(None if side == "policyengine" else 0,
                   None if side == "axiom" else 0, surface=surface)


@pytest.mark.parametrize("surface", list(tax_microcosm.SURFACE_OUTPUTS))
@pytest.mark.parametrize("side", ["axiom", "policyengine"])
def test_every_fiit_surface_excludes_missing_returns(surface, side):
    raw, name = missing_return(surface, side)
    expected = 2 * len(tax_microcosm.SURFACE_OUTPUTS[surface]) - 1
    assert raw["compared_values"] == expected
    assert raw["mismatch_count"] == raw["uncompared_mismatches"] == 1
    marker = "person_2" if surface in tax_microcosm.PAYROLL_SURFACES else "tax_unit_2"
    assert raw["errors"] == [{"engine": side, "case_id": marker, "surface": surface,
                               "output": name, "error": "missing_or_nonfinite_output"}]
    report = adapt(raw)
    for view in VIEWS:
        with pytest.raises(ValueError) as failure:
            published_unexplained({**report, "errors": []}, view=view)
        assert str(failure.value) == MISSING_ERROR
        assert published_unexplained(report, view=view) == 0
    assert report["errors"] == [{
        "engine": side, "case_id": f"ecps-{marker}", "surface": surface,
        "concept": FIIT_SURFACE_CONCEPT_IDS[surface],
        "output": name, "error": "missing_or_nonfinite_output",
    }]


@pytest.mark.parametrize("surface,disagreement", DISAGREEMENTS, ids=["different-returns", "same-return"])
def test_fiit_disagreement_beside_a_failed_return(surface, disagreement):
    raw, _ = produce(None, 0, surface=surface, disagreement=disagreement)
    report = adapt(raw)
    rows = report["mismatches"]
    assert len(rows) == 2
    assert sum(row.get("uncompared") is True for row in rows) == 1
    assert rows[0]["concept"] == rows[1]["concept"]
    assert (rows[0]["case_id"] == rows[1]["case_id"]) == (surface == "ctc")
    assert [published_unexplained(report, view=view) for view in VIEWS] == [1, 1]


@pytest.mark.skipif(not BUN, reason="JavaScript reader requires Bun")
def test_javascript_fiit_unexplained_counts():
    reports, expected = [], []
    for surface in tax_microcosm.SURFACE_OUTPUTS:
        for side in ("axiom", "policyengine"):
            raw, _ = missing_return(surface, side)
            report = adapt(raw)
            reports.extend([report, {**report, "errors": []}])
            expected.extend([[0, 0], [{"error": MISSING_ERROR}] * 2])
    for surface, disagreement in DISAGREEMENTS:
        raw, _ = produce(None, 0, surface=surface, disagreement=disagreement)
        reports.append(adapt(raw))
        expected.append([1, 1])
    raw, _ = produce(None, math.nan)
    reports.append(adapt(raw))
    expected.append([0, 0])

    script = ROOT / "dashboard/scripts/test-unexplained-uncompared.mjs"
    result = subprocess.run(
        [BUN, "--no-env-file", "--no-install", script, "--outcomes"],
        input=json.dumps(reports, allow_nan=False), text=True, capture_output=True,
        check=True, timeout=30,
    )
    assert json.loads(result.stdout) == expected


@settings(max_examples=24, deadline=None, database=None, derandomize=True)
@example(sibling=0, invalid=None, side="policyengine", stamped=False)
@example(sibling=50, invalid=math.nan, side="policyengine", stamped=True)
@given(sibling=st.one_of(st.booleans(), st.integers(-10_000, 10_000)),
       invalid=st.sampled_from([None, math.nan, math.inf, -math.inf]),
       side=st.sampled_from(["axiom", "policyengine"]), stamped=st.booleans())
def test_only_finite_pairs_can_enter_fiit_match_denominators(sibling, invalid, side, stamped):
    raw, name = produce(invalid if side == "policyengine" else 0,
                        invalid if side == "axiom" else 0, sibling=sibling)
    assert_invalid(raw, *publish(raw, stamped=stamped), engine=side, name=name)


def load_stub(monkeypatch, value, *, entity):
    pd = pytest.importorskip("pandas")
    tables = {"tax_unit": pd.DataFrame([{"tax_unit_id": 7}]),
              "person": pd.DataFrame([{"person_id": 9, "person_tax_unit_id": 7}]),
              "household": pd.DataFrame([{}])}
    variable = "adjusted_gross_income" if entity == "tax_unit" else "employment_income"
    def calculate(name, period, map_to=None):
        return [{"tax_unit_id": 7, "person_id": 9}.get(name, value)]

    sim = SimpleNamespace(calculate=calculate)
    monkeypatch.setitem(sys.modules, "policyengine_us", SimpleNamespace(Microsimulation=lambda **_kwargs: sim))
    monkeypatch.setattr(tax_microcosm, "load_populace_dataset", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(tax_microcosm, "population_table", lambda _dataset, kind: tables[kind])
    monkeypatch.setattr(tax_microcosm, "select_tax_unit_indices", lambda **_kwargs: [0])
    return tax_microcosm.load_policyengine_tax_data(
        year=2026, sample_size=1, positive_ctc_only=False, data_folder=ROOT,
        populace_year=2024, tax_unit_variables=(variable,) if entity == "tax_unit" else (),
        person_variables=(variable,) if entity == "person" else (),
    )


@pytest.mark.parametrize("invalid", INVALID)
@pytest.mark.parametrize("entity", ["tax_unit", "person"])
def test_loader_rejects_invalid_calculated_support_before_zero_projection(monkeypatch, invalid, entity):
    variable = "adjusted_gross_income" if entity == "tax_unit" else "employment_income"
    marker = "tax_unit_7" if entity == "tax_unit" else "person_9"
    with pytest.raises(ValueError, match=f"{marker}.*{variable}.*missing or nonfinite"):
        load_stub(monkeypatch, invalid, entity=entity)


@pytest.mark.parametrize("value", [0, False])
@pytest.mark.parametrize("entity", ["tax_unit", "person"])
def test_loader_keeps_finite_zero_and_false(monkeypatch, value, entity):
    data = load_stub(monkeypatch, value, entity=entity)
    column = "adjusted_gross_income" if entity == "tax_unit" else "employment_income"
    table = data["tax_units" if entity == "tax_unit" else "persons"]
    assert table.iloc[0][column] == value
