"""An invalid PolicyEngine answer is an error, never a zero that can match (#604)."""

from __future__ import annotations

import math
from collections import defaultdict
from contextlib import nullcontext
from types import SimpleNamespace

import numpy as np
import pytest

from axiom_oracles.adapters.policyengine import runner as runner_module
from axiom_oracles.adapters.policyengine.runner import (
    PolicyEngineRunner,
    _InvalidOutput,
)
from axiom_oracles.bridges import medicaid_populace
from axiom_oracles.bridges.snap_populace import (
    INVALID_OUTPUT_ERROR,
    add_snapscreener_results,
)
from axiom_oracles.comparison.comparator import Comparator
from axiom_oracles.comparison.mappings import ProgramMapping
from axiom_oracles.core.case import Case, Entity
from axiom_oracles.core.results import EngineResult

NAN, INF = math.nan, math.inf
ERROR = "tax: missing or nonfinite output"


@pytest.mark.parametrize(
    "returned",
    [[NAN], [INF], [-INF], [INF, -INF], [100.0, NAN], [None], [True, None], [],
     ["UNKNOWN"], np.array([]), np.array([5.0, NAN]), np.float64(NAN), None],
)
def test_invalid_returns_are_not_numbers(returned) -> None:
    assert isinstance(PolicyEngineRunner._coerce_value(returned), _InvalidOutput)


@pytest.mark.parametrize(
    ("returned", "expected"),
    [([0.0], 0.0), ([0], 0.0), ([False], False), ([False, True], True),
     ([100.0, 0.0], 100.0), (np.array([1.5, 2.5]), 4.0), (np.float32(3), 3.0),
     (np.array([False]), False), ([-4.0, 4.0], 0.0)],
)
def test_genuine_values_are_unchanged(returned, expected) -> None:
    value = PolicyEngineRunner._coerce_value(returned)
    assert value == expected and type(value) is type(expected)


def _cases(period: str, count: int = 3) -> list[Case]:
    return [
        Case(case_id=f"c{i}", period=period, entities=(Entity("p", "person"),))
        for i in range(count)
    ]


def _calculator(monkeypatch, tax, credit=0.0) -> None:
    answer = SimpleNamespace(tax_unit={"tax": tax, "credit": credit})
    us = SimpleNamespace(model=None, calculate_household=lambda **_: answer)
    monkeypatch.setattr(
        runner_module, "_policyengine", lambda: SimpleNamespace(us=us)
    )


def test_single_case_keeps_valid_outputs_beside_the_error(monkeypatch) -> None:
    _calculator(monkeypatch, NAN)
    result = PolicyEngineRunner().run_case(_cases("2026")[0], ["tax", "credit"])
    assert result.values == {"credit": 0.0}
    assert result.errors == (ERROR,)


def test_invalid_answer_never_matches_an_axiom_zero(monkeypatch) -> None:
    mapping = ProgramMapping(
        standard="test:tax", description="tax", category="tax",
        targets={"axiom": "tax", "policyengine": "tax"},
        comparison="amount", tolerance=1,
    )
    axiom = EngineResult("axiom", "c0", {"tax": 0.0})
    for returned, matches in ((NAN, False), (0.0, True)):
        _calculator(monkeypatch, returned)
        right = PolicyEngineRunner().run_case(_cases("2026")[0], ["tax"])
        [household] = Comparator([mapping]).compare([axiom], [right])
        [row] = household.comparisons
        assert row.matches is matches
        assert row.right_value == (0.0 if matches else None)
        assert household.right_errors == (() if matches else (ERROR,))


def _run_batch(monkeypatch, period, annual, requested=None):
    """Run the real batch path over made-up output rows."""
    pytest.importorskip("pandas")
    monkeypatch.setitem(
        __import__("sys").modules, "microdf",
        SimpleNamespace(MicroDataFrame=lambda frame, weights: frame),
    )
    runs = []
    class Simulation:
        def __init__(self, dataset, **_):
            tables = {k: frame.copy() for k, frame in vars(dataset.data).items()}
            tables["tax_unit"]["tax"] = annual
            tables["tax_unit"]["credit"] = 7.0
            self.output_dataset = SimpleNamespace(data=SimpleNamespace(**tables))

        def run(self):
            runs.append(1)

    us = SimpleNamespace(
        model=None, PolicyEngineUSDataset=SimpleNamespace, USYearData=SimpleNamespace
    )
    pe = SimpleNamespace(Simulation=Simulation, us=us)
    monkeypatch.setattr(runner_module, "_policyengine", lambda: pe)
    monkeypatch.setattr(runner_module, "_variable_entity", lambda *_: "tax_unit")
    monkeypatch.setattr(runner_module, "_extra_variables_by_entity", lambda *_: {})
    if requested is not None:
        monkeypatch.setattr(
            runner_module, "_policyengine_definition_period", lambda *_: "month"
        )
        definition = SimpleNamespace(
            definition_period="month", entity=SimpleNamespace(key="tax_unit")
        )
        ids = [f"case_{i}__tax_unit" for i in range(len(annual))]
        monkeypatch.setattr(
            runner_module, "_policyengine_us_simulation",
            lambda _: SimpleNamespace(
                calculate=lambda name, period: np.array(
                    requested if name == "tax" else [7.0] * len(annual)
                ),
                populations={"tax_unit": SimpleNamespace(ids=ids)},
                tax_benefit_system=SimpleNamespace(
                    variables={"tax": definition, "credit": definition}
                ),
            ),
        )
    results = PolicyEngineRunner().run_cases(
        _cases(period, len(annual)), ["tax", "credit"]
    )
    assert runs == [1]  # one bad value does not bisect the batch
    return [(result.values, result.errors) for result in results]


def test_batch_reports_only_the_invalid_case(monkeypatch) -> None:
    assert _run_batch(monkeypatch, "2026", [NAN, 0.0, 30.0]) == [
        ({"credit": 7.0}, (ERROR,)),
        ({"tax": 0.0, "credit": 7.0}, ()),
        ({"tax": 30.0, "credit": 7.0}, ()),
    ]


def test_requested_month_decides_month_defined_outputs(monkeypatch) -> None:
    # c0: another month is missing, this one is not. c1: this month is missing.
    assert _run_batch(
        monkeypatch, "2026-01", [NAN, 12.0, 0.0], requested=[5.0, NAN, 0.0]
    ) == [
        ({"tax": 5.0, "credit": 7.0}, ()),
        ({"credit": 7.0}, (ERROR,)),
        ({"tax": 0.0, "credit": 7.0}, ()),
    ]


@pytest.mark.parametrize("benefit", [None, "", NAN, INF, "missing"])
def test_snapscreener_ok_without_an_amount_is_not_zero(benefit) -> None:
    answer = {"status": "OK", "estimated_eligibility": True}
    if benefit != "missing":
        answer["estimated_monthly_benefit"] = benefit
    rows = [
        {"axiom_snap_allotment": 0.0, "pe_snap": 0.0,
         "pe_snap_eligible": True, "axiom_snap_eligible": "holds"}
        for _ in range(2)
    ]
    genuine_zero = {**answer, "estimated_monthly_benefit": 0}
    add_snapscreener_results(
        rows, [{"state_or_territory": "CO"}] * 2, [answer, genuine_zero], 1.5
    )
    invalid, zero = rows
    assert invalid["snapscreener_error"] == INVALID_OUTPUT_ERROR
    assert invalid["snapscreener_snap"] is None
    assert not invalid["axiom_snapscreener_match"]
    assert not invalid["pe_snapscreener_match"]
    assert zero["snapscreener_status"] == "OK" and zero["snapscreener_snap"] == 0
    assert zero["axiom_snapscreener_match"] and zero["pe_snapscreener_match"]


def _judgment(outcome):
    return {"outputs": {"eligible": {"kind": "judgment", "outcome": outcome}}}


@pytest.mark.parametrize(
    ("returned", "outcome", "match", "error"),
    [
        (NAN, "holds", False, f"policyengine: {INVALID_OUTPUT_ERROR}"),
        (None, "not_holds", False, f"policyengine: {INVALID_OUTPUT_ERROR}"),
        (False, "undetermined", False, f"axiom: {INVALID_OUTPUT_ERROR}"),
        (False, None, False, f"axiom: {INVALID_OUTPUT_ERROR}"),
        (True, "holds", True, ""),
        (np.float32(0), "not_holds", True, ""),
        (True, "not_holds", False, ""),
    ],
)
def test_medicaid_compares_only_verdicts(returned, outcome, match, error) -> None:
    case = medicaid_populace.PersonCase(
        person_index=0, state="CO", inputs={},
        pe_outputs=defaultdict(
            lambda: "NONE", {medicaid_populace.COMPARED_POLICYENGINE_OUTPUT: returned}
        ),
    )
    [row] = medicaid_populace.compare(
        [case], [_judgment(outcome)], axiom_output_id_by_label={"eligible": "eligible"}
    )
    assert (row["match"], row["error"]) == (match, error)
    [summary] = medicaid_populace.summarize_by_pe_category([row])
    assert summary["compared"] == (0 if error else 1)
    assert summary["uncompared"] == (1 if error else 0)
    assert summary["mismatches"] == (0 if match or error else 1)


@pytest.mark.parametrize(
    ("answers", "failure"),
    [
        ([(True, "holds"), (False, "not_holds")], None),
        ([(True, "holds"), (True, "not_holds")], "1 .*mismatched.*, 0 .*invalid"),
        ([(True, "holds"), (True, "undetermined")], "0 .*mismatched.*, 1 .*invalid"),
        ([(True, "holds"), (NAN, "not_holds")], "0 .*mismatched.*, 1 .*invalid"),
        ([(NAN, "holds"), (NAN, "holds")], "0 .*mismatched.*, 2 .*invalid"),
    ],
)
@pytest.mark.parametrize("rate", [None, 0.9])
def test_medicaid_switches_fail_on_invalid_answers(
    monkeypatch, tmp_path, answers, failure, rate
) -> None:
    module = medicaid_populace
    key = module.COMPARED_POLICYENGINE_OUTPUT
    cases = [
        module.PersonCase(i, "CO", {}, defaultdict(lambda: "NONE", {key: returned}))
        for i, (returned, _) in enumerate(answers)
    ]
    for name, value in {
        "resolve_workspace_root": tmp_path, "resolve_program_path": tmp_path,
        "resolve_test_template_path": tmp_path, "load_base_inputs": {},
        "load_policyengine_cases": cases, "resolve_axiom_binary": tmp_path,
        "axiom_rules_env": {}, "compile_program": None,
        "axiom_output_ids_by_label": {"eligible": "eligible"},
        "run_axiom_person_cases": [_judgment(outcome) for _, outcome in answers],
    }.items():
        monkeypatch.setattr(module, name, lambda *_, _value=value, **__: _value)
    argv = ["medicaid", "--program", "p", "--fail-on-mismatch"]
    if rate is not None:
        argv = [*argv[:3], "--min-match-rate", str(rate)]
        failure = failure and "below required"
    monkeypatch.setattr("sys.argv", argv)
    with pytest.raises(SystemExit, match=failure) if failure else nullcontext():
        module.main()


def test_a_lost_or_doubled_row_is_not_a_smaller_or_larger_sum() -> None:
    for ids in (["a"], ["a", "b", "b"], ["a", "a"]):
        assert isinstance(
            runner_module._entity_rows_value(ids, ["a", "b"], [100.0] * len(ids)),
            _InvalidOutput,
        )
    assert runner_module._entity_rows_value(["b", "a"], ["a", "b"], [100, 50]) == 150
    people = SimpleNamespace(person=[{"x": 100.0}, {}])
    assert isinstance(
        runner_module._household_result_value(people, "x"), _InvalidOutput
    )
