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
from axiom_oracles.core.case import Case, Concepts, Entity
from axiom_oracles.core.household import Household, Person
from axiom_oracles.core.results import EngineResult

NAN, INF = math.nan, math.inf
ERROR = "tax: missing or nonfinite output"


@pytest.mark.parametrize(
    "returned",
    [[NAN], [INF], [-INF], [INF, -INF], [100.0, NAN], [None], [True, None], [],
     ["UNKNOWN"], [10**400], np.array([]), np.array([5.0, NAN]), np.float64(NAN), None],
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


def _calculator(monkeypatch, tax, credit=0.0, people=()) -> None:
    answer = SimpleNamespace(tax_unit={"tax": tax, "credit": credit}, person=people)
    us = SimpleNamespace(model=None, calculate_household=lambda **_: answer)
    monkeypatch.setattr(
        runner_module, "_policyengine", lambda: SimpleNamespace(us=us)
    )


def test_single_case_keeps_valid_outputs_beside_the_error(monkeypatch) -> None:
    _calculator(monkeypatch, NAN)
    result = PolicyEngineRunner().run_case(_cases("2026")[0], ["tax", "credit"])
    assert result.values == {"credit": 0.0}
    assert result.errors == (ERROR,)


def test_household_keeps_valid_outputs_beside_the_error(monkeypatch) -> None:
    _calculator(monkeypatch, NAN)
    household = Household(people=(Person(age=30),))
    result = PolicyEngineRunner().run_household(household, ["tax", "credit"])
    assert (result.values, result.errors) == ({"credit": 0.0}, (ERROR,))


@pytest.mark.parametrize(
    ("benefits", "values", "errors"),
    [
        ([100.0, 50.0], {"benefit": 150.0}, ()),
        ([100.0], {}, ("benefit: not one row per entity",)),
        ([100.0, 50.0, 50.0], {}, ("benefit: not one row per entity",)),
    ],
    ids=["right", "lost", "doubled"],
)
def test_single_paths_count_the_people_they_sent(
    monkeypatch, benefits, values, errors
) -> None:
    _calculator(monkeypatch, 0.0, people=[{"benefit": amount} for amount in benefits])
    pair = (Entity("a", "person"), Entity("b", "person"))
    case = Case(case_id="c0", period="2026", entities=pair)
    household = Household(people=(Person(age=30), Person(age=5)))
    runner = PolicyEngineRunner()
    for result in (
        runner.run_case(case, ["benefit"]),
        runner.run_household(household, ["benefit"]),
    ):
        assert (result.values, result.errors) == (values, errors)


@pytest.mark.parametrize("period", ["2026", "2026-01"])
def test_several_returns_keep_valid_outputs_beside_the_error(
    monkeypatch, period
) -> None:
    # A household with two returns has its own path through run_case.
    definition = SimpleNamespace(
        definition_period="month", entity=SimpleNamespace(key="tax_unit")
    )
    ids = ["case_0__tax_unit", "case_0__tax_unit_1"]
    simulation = SimpleNamespace(
        calculate=lambda name, period: np.array([5.0, NAN if name == "tax" else 2.0]),
        populations={"tax_unit": SimpleNamespace(ids=ids)},
        tax_benefit_system=SimpleNamespace(
            variables={"tax": definition, "credit": definition}
        ),
    )
    for name, returned in {
        "_policyengine_us_simulation": simulation,
        "_optional_policyengine": SimpleNamespace(us=SimpleNamespace(model=None)),
        "_policyengine_definition_period": "month",
    }.items():
        monkeypatch.setattr(runner_module, name, lambda *_, _value=returned: _value)
    role = {Concepts.TAX_UNIT_RELATION: "HeadOfHousehold"}
    filers = tuple(
        Entity(f"p{unit}", "person", {Concepts.TAX_UNIT_ID: unit, **role})
        for unit in (1, 2)
    )
    case = Case(case_id="c0", period=period, entities=filers)
    result = PolicyEngineRunner().run_case(case, ["tax", "credit"])
    assert (result.values, result.errors) == ({"credit": 7.0}, (ERROR,))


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


def _run_batch(monkeypatch, period, annual, requested=None, returned=None):
    """Run the real batch path over made-up output rows.

    ``returned`` picks the rows that come back, by default each one once.
    """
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
            if returned is not None:
                tables["tax_unit"] = tables["tax_unit"].iloc[returned]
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


@pytest.mark.parametrize("returned", [[0, 2], [0, 1, 1, 2]], ids=["lost", "doubled"])
def test_batch_refuses_only_the_case_with_a_wrong_row(monkeypatch, returned) -> None:
    refused = tuple(f"{name}: not one row per entity" for name in ("tax", "credit"))
    assert _run_batch(monkeypatch, "2026", [0.0, 20.0, 30.0], returned=returned) == [
        ({"tax": 0.0, "credit": 7.0}, ()),
        ({}, refused),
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


@pytest.mark.parametrize(
    ("returned", "verdict"),
    [(True, True), (False, False), (None, None), ("unknown", None)],
)
def test_snapscreener_eligibility_is_a_verdict_or_nothing(returned, verdict) -> None:
    row = {"axiom_snap_allotment": 0.0, "pe_snap": 0.0,
           "pe_snap_eligible": True, "axiom_snap_eligible": "holds"}
    answer = {"status": "OK", "estimated_monthly_benefit": 0,
              "estimated_eligibility": returned}
    add_snapscreener_results([row], [{"state_or_territory": "CO"}], [answer], 1.5)
    assert row["snapscreener_eligible"] is verdict


def _judgment(outcome):
    return {"outputs": {"eligible": {"kind": "judgment", "outcome": outcome}}}


@pytest.mark.parametrize(
    ("returned", "outcome", "match", "error"),
    [
        (NAN, "holds", False, f"policyengine: {INVALID_OUTPUT_ERROR}"),
        (None, "not_holds", False, f"policyengine: {INVALID_OUTPUT_ERROR}"),
        (False, "undetermined", False, f"axiom: {INVALID_OUTPUT_ERROR}"),
        (False, None, False, f"axiom: {INVALID_OUTPUT_ERROR}"),
        (NAN, "undetermined", False,
         f"policyengine: {INVALID_OUTPUT_ERROR}; axiom: {INVALID_OUTPUT_ERROR}"),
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
    ("outcome", "verdict"),
    [("holds", True), ("not_holds", False), ("undetermined", None)],
)
def test_medicaid_group_is_a_verdict_or_nothing(outcome, verdict) -> None:
    result = _judgment("holds")
    result["outputs"]["group"] = _judgment(outcome)["outputs"]["eligible"]
    case = medicaid_populace.PersonCase(0, "CO", {}, defaultdict(lambda: True))
    [row] = medicaid_populace.compare(
        [case], [result],
        axiom_output_id_by_label={"eligible": "eligible", "parent": "group"},
    )
    assert row["match"] and row["axiom_parent"] is verdict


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
    one, no = {"x": 100.0}, {}
    for people, valid in (([one, one], True), ([one, no], False), ([one], False)):
        value = runner_module._household_result_value({"person": people}, "x", 2)
        assert value == 200 if valid else isinstance(value, _InvalidOutput)


def test_medicaid_category_summary_counts_the_uncompared(capsys) -> None:
    medicaid_populace.print_category_summary(
        [{"pe_medicaid_category": "ADULT", "error": "policyengine: invalid"}]
    )
    assert "match_rate=0.00%; uncompared=1;" in capsys.readouterr().out


def _load_medicaid(monkeypatch, *, absent=(), positive_only=False, **returned):
    """Run the real Medicaid loader over three made-up adults in Colorado."""
    columns = {
        "household_id": [1], "state_code_str": ["CO"], "person_household_id": [1] * 3,
        "age": [40.0] * 3, "medicaid_income_level": [1.0] * 3,
        "medicaid_category": ["ADULT"] * 3, "is_medicare_eligible": [True] * 3,
        "medicaid_work_requirement_eligible": [True] * 3, **returned,
    }

    def calculate(name, period):
        column = columns.get(name, [True] * 3)
        if isinstance(column, Exception):
            raise column
        return np.array(column)

    system = SimpleNamespace(variables=columns.keys() - set(absent))
    sim = SimpleNamespace(calculate=calculate, tax_benefit_system=system)
    monkeypatch.setitem(
        __import__("sys").modules, "policyengine_us",
        SimpleNamespace(Microsimulation=lambda **_: sim),
    )
    monkeypatch.setattr(
        medicaid_populace, "load_populace_dataset", lambda *_, **__: object()
    )
    return medicaid_populace.load_policyengine_cases(
        base_inputs={}, period=medicaid_populace.month_period(2027, 1),
        state_filter="CO", sample_size=None, pre_sample_households_count=None,
        positive_only=positive_only, populace_year=2024,
    )


@pytest.mark.parametrize("invalid", [NAN, None])
def test_medicaid_loader_keeps_an_invalid_answer(monkeypatch, invalid) -> None:
    answers = {medicaid_populace.COMPARED_POLICYENGINE_OUTPUT: [True, False, invalid]}
    cases = _load_medicaid(monkeypatch, positive_only=True, **answers)
    assert [case.person_index for case in cases] == [0, 2]
    [key] = answers
    verdict = medicaid_populace.eligibility_verdict
    assert [verdict(case.pe_outputs[key]) for case in cases] == [True, None]


def test_medicaid_loader_goes_on_without_a_value_it_only_reports(monkeypatch) -> None:
    reported = ("medicaid_income_level", "is_medicaid_immigration_status_eligible",
                "ca_ffyp_eligible", "il_hbi_eligible")
    cases = _load_medicaid(monkeypatch, **{name: [0.0, NAN, 0.0] for name in reported})
    assert [case.person_index for case in cases] == [0, 1, 2]
    assert cases[1].inputs == cases[0].inputs  # none of them is an Axiom input


@pytest.mark.parametrize(
    ("variable", "invalid"),
    [
        ("age", NAN), ("is_adult_for_medicaid_fc", NAN),
        ("is_ssi_recipient_for_medicaid", None), ("is_medicare_eligible", NAN),
        ("medicaid_work_requirement_eligible", None),
        ("medicaid_category", ""), ("medicaid_category", None),
        ("medicaid_category", NAN),
    ],
)
def test_medicaid_loader_refuses_an_invalid_input(
    monkeypatch, variable, invalid
) -> None:
    valid = "ADULT" if variable == "medicaid_category" else 1.0
    assert len(_load_medicaid(monkeypatch, **{variable: [valid] * 3})) == 3
    with pytest.raises(ValueError, match="PolicyEngine person_1 "):
        _load_medicaid(monkeypatch, **{variable: [valid, invalid, valid]})


@pytest.mark.parametrize(
    ("variable", "default"),
    [("is_medicare_eligible", False), ("medicaid_work_requirement_eligible", True)],
)
def test_medicaid_default_is_not_for_a_failed_formula(
    monkeypatch, variable, default
) -> None:
    cases = _load_medicaid(monkeypatch, absent=[variable])
    assert [case.pe_outputs[variable] for case in cases] == [default] * 3
    with pytest.raises(ArithmeticError, match="broken"):
        _load_medicaid(monkeypatch, **{variable: ArithmeticError("broken")})
