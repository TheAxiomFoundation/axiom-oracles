"""A variable the run asks PolicyEngine to calculate is never pinned as an input.

PolicyEngine returns an input under a variable's name instead of running that
variable's rules. ssi-ecps requests ``ssi`` while the runner pinned ``ssi`` at
the SSI value projected into the Case, so the lane compared Axiom's SSI with that
value rather than with PolicyEngine's SSI rules (axiom-oracles#731). These tests pin
the input surface on all three evaluation paths: the situation (requested
month), the household calculator (single case) and the batch dataset rows.
"""

from __future__ import annotations

import runpy
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from axiom_oracles.adapters.policyengine import PolicyEngineRunner
from axiom_oracles.adapters.policyengine import runner as runner_module
from axiom_oracles.core.case import Case, Concepts, Entity
from axiom_oracles.core.results import EngineResult

YEAR = 2026

PINNED_INCOME_VARIABLES = sorted(
    {
        *runner_module._PERSON_INCOME_CONCEPT_TO_PE.values(),
        # Pinned from two Case facts, so it has no concept of its own.
        "non_qualified_dividend_income",
    }
)


def _case() -> Case:
    return Case(
        case_id="aged-couple",
        period=f"{YEAR}-01",
        facts={Concepts.STATE_CODE: "CO"},
        entities=(
            Entity(
                entity_id="head",
                kind="person",
                facts={
                    Concepts.HOUSEHOLD_RELATION: "HeadOfHousehold",
                    Concepts.PERSON_AGE: 70,
                    Concepts.SSI_BENEFITS: 6_000.0,
                    Concepts.SOCIAL_SECURITY_BENEFITS: 3_600.0,
                    Concepts.DIVIDEND_INCOME: 100.0,
                    Concepts.QUALIFIED_DIVIDEND_INCOME: 50.0,
                },
            ),
            Entity(
                entity_id="spouse",
                kind="person",
                facts={
                    Concepts.HOUSEHOLD_RELATION: "Spouse",
                    Concepts.PERSON_AGE: 68,
                },
            ),
        ),
    )


def _person_inputs_by_path(
    requested: list[str] | None,
    *,
    runner: PolicyEngineRunner | None = None,
) -> dict[str, dict[str, dict[str, object]]]:
    """Each path's person inputs, keyed by person id, with plain values."""
    runner = runner or PolicyEngineRunner()
    case = _case()
    situation = runner._build_situation_from_case(case, variables=requested)
    calculator = runner._build_household_calculator_input_from_case(
        case, variables=requested
    )
    dataset_rows = runner._policyengine_dataset_rows([case], requested or [])[0]
    return {
        "situation": {
            person_id: {
                key: value[YEAR] if isinstance(value, dict) else value
                for key, value in inputs.items()
            }
            for person_id, inputs in situation["people"].items()
        },
        "calculator": dict(zip(("head", "spouse"), calculator["people"], strict=True)),
        "dataset": {
            row["person_id"].removeprefix("case_0__"): row for row in dataset_rows
        },
    }


def test_requested_ssi_is_calculated_not_pinned_on_every_path() -> None:
    for path, people in _person_inputs_by_path(["ssi"]).items():
        assert set(people) == {"head", "spouse"}, path
        for person_id, inputs in people.items():
            assert "ssi" not in inputs, (path, person_id)
        # Every other mapped income input stays pinned at the Case's value.
        assert people["head"]["social_security"] == 3_600.0, path
        # Form 1040 line 3b, which already includes the 50 of line 3a.
        assert people["head"]["dividend_income"] == 100.0, path
        assert people["head"]["qualified_dividend_income"] == 50.0, path
        assert people["head"]["non_qualified_dividend_income"] == 50.0, path
        assert people["spouse"]["social_security"] == 0.0, path


def test_ssi_stays_pinned_when_the_run_does_not_request_it() -> None:
    # The SNAP lanes count SSI as unearned income and need both engines to
    # read the same amount (axiom-oracles#436).
    for path, people in _person_inputs_by_path(["snap"]).items():
        assert people["head"]["ssi"] == 6_000.0, path
        assert people["spouse"]["ssi"] == 0.0, path


@pytest.mark.parametrize("requested", PINNED_INCOME_VARIABLES)
def test_requesting_a_pinned_input_frees_exactly_that_input(requested: str) -> None:
    pinned_by_path = _person_inputs_by_path(["income_tax"])
    freed_by_path = _person_inputs_by_path([requested])
    for path, people in freed_by_path.items():
        for person_id, inputs in people.items():
            pinned = pinned_by_path[path][person_id]
            assert requested in pinned, (path, person_id)
            assert set(pinned) - set(inputs) == {requested}, (path, person_id)
            assert {key: pinned[key] for key in inputs} == inputs, (path, person_id)


def test_no_requested_variables_pins_every_income_input() -> None:
    situation = PolicyEngineRunner()._build_situation_from_case(_case())
    for person_id, inputs in situation["people"].items():
        assert set(PINNED_INCOME_VARIABLES) <= set(inputs), person_id


@pytest.mark.parametrize("entry_point", ["run_case", "run_cases"])
def test_requested_month_keeps_the_full_request_on_retry(monkeypatch, entry_point):
    _assert_requested_month_input_surfaces(monkeypatch, entry_point, "ssi")


def _assert_requested_month_input_surfaces(monkeypatch, entry_point, income):
    variables = ["snap", income]
    definitions = {
        name: SimpleNamespace(definition_period="month", entity=entity)
        for name, entity in {"snap": "spm_unit", income: "person"}.items()
    }
    model = SimpleNamespace(get_variable=definitions.__getitem__)
    fail_grouped = False
    annual_requests = []
    monthly_inputs = []

    def calculate_household(*, people, extra_variables, **_):
        annual_requests.append(extra_variables)
        assert all(income not in person for person in people)
        if fail_grouped and len(extra_variables) > 1:
            raise ValueError("grouped household calculation failed")
        return {"spm_unit": {variable: 1_212 for variable in extra_variables}}

    def simulate_dataset(*, dataset, extra_variables, **_):
        annual_requests.append(
            [*extra_variables["spm_unit"], *extra_variables["person"]]
        )
        assert income not in dataset.data.person
        if fail_grouped:
            raise ValueError("dataset calculation failed")
        output = SimpleNamespace(**vars(dataset.data))
        output.spm_unit = output.spm_unit.assign(snap=1_212)
        output.person = output.person.assign(**{income: 1_212})
        return SimpleNamespace(
            run=lambda: None, output_dataset=SimpleNamespace(data=output)
        )

    def simulate_month(situation):
        monthly_inputs.append(situation["people"])
        populations = {
            entity: SimpleNamespace(ids=list(situation[group]))
            for entity, group in {"spm_unit": "spm_units", "person": "people"}.items()
        }

        def calculate(variable, *, period):
            assert period == f"{YEAR}-01"
            ids = populations[definitions[variable].entity].ids
            return [100 * (variable == "snap" or key.endswith("__head")) for key in ids]

        return SimpleNamespace(
            tax_benefit_system=SimpleNamespace(variables=definitions),
            populations=populations,
            calculate=calculate,
        )

    pe = SimpleNamespace(
        us=SimpleNamespace(
            model=model,
            calculate_household=calculate_household,
            PolicyEngineUSDataset=SimpleNamespace,
            USYearData=SimpleNamespace,
        ),
        Simulation=simulate_dataset,
    )
    monkeypatch.setitem(
        sys.modules, "microdf", SimpleNamespace(MicroDataFrame=lambda frame, **_: frame)
    )
    monkeypatch.setattr(runner_module, "_policyengine", lambda: pe)
    monkeypatch.setattr(runner_module, "_policyengine_us_simulation", simulate_month)

    case = _case()
    runner = PolicyEngineRunner()

    def run():
        if entry_point == "run_case":
            return [runner.run_case(case, variables)]
        return runner.run_cases(
            [case, replace(case, case_id="other-couple")], variables
        )

    grouped = run()
    assert annual_requests == [variables]
    assert len(monthly_inputs) == 1
    grouped_people = monthly_inputs.pop()
    assert len(grouped_people) == 2 * len(grouped)
    for person in grouped_people.values():
        assert income not in person
        assert set(PINNED_INCOME_VARIABLES) - {income} <= person.keys()

    annual_requests.clear()
    fail_grouped = True
    retried = run()
    household_retries = [variables, ["snap"], [income]]
    if entry_point == "run_case":
        assert annual_requests == household_retries
    else:
        assert annual_requests == [variables, *([variables, *household_retries] * 2)]
    assert len(monthly_inputs) == 2 * len(grouped)
    for index, people in enumerate(monthly_inputs):
        grouped_prefix = f"case_{index // 2}__"
        assert people == {
            f"case_0__{person_id.removeprefix(grouped_prefix)}": inputs
            for person_id, inputs in grouped_people.items()
            if person_id.startswith(grouped_prefix)
        }
    assert retried == grouped
    assert all(result.errors == () for result in grouped)
    assert all(result.values == {"snap": 100.0, income: 100.0} for result in grouped)


def test_requested_month_retries_preserve_arbitrary_income_exclusions():
    hypothesis = pytest.importorskip("hypothesis")
    from hypothesis import strategies as st

    @hypothesis.given(
        st.sampled_from(["run_case", "run_cases"]),
        st.sampled_from(PINNED_INCOME_VARIABLES),
    )
    @hypothesis.settings(deadline=None, database=None)
    def check(entry_point, income):
        with pytest.MonkeyPatch.context() as monkeypatch:
            _assert_requested_month_input_surfaces(monkeypatch, entry_point, income)

    check()


def test_observing_arbitrary_income_subsets_preserves_all_person_inputs():
    hypothesis = pytest.importorskip("hypothesis")
    from hypothesis import strategies as st

    pinned = _person_inputs_by_path(["snap"])

    @hypothesis.given(st.sets(st.sampled_from(PINNED_INCOME_VARIABLES), min_size=1))
    @hypothesis.settings(database=None)
    def check(income_variables):
        observer = PolicyEngineRunner(recalculate_requested_income=False)
        requested = ["snap", *sorted(income_variables)]
        assert _person_inputs_by_path(requested, runner=observer) == pinned

    check()


def test_ca_snap_trace_observes_pinned_income(monkeypatch, tmp_path):
    from axiom_oracles.populations import populace_us
    from scripts import trace_ca_snap_residuals as trace

    case = replace(_case(), facts={Concepts.STATE_CODE: "CA"})
    captured = []

    def run_batch(runner, cases, variables):
        captured.append(
            (variables, runner._policyengine_dataset_rows(cases, variables)[0])
        )
        return [EngineResult("policyengine", case.case_id, dict.fromkeys(variables, 0))]

    residual = {
        "case_id": case.case_id,
        "unexplained_rows": 1,
        "report": {
            "axiom_benefit": 0,
            "pe_benefit": 0,
            "axiom_eligible": False,
            "pe_eligible": False,
        },
    }
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setattr(
        trace,
        "_parse_args",
        lambda: SimpleNamespace(output=tmp_path / "trace.json", limit=None),
    )
    monkeypatch.setattr(trace, "_prepare_policyengine", dict)
    monkeypatch.setattr(trace, "_load_residuals", lambda _: ({}, [residual]))
    monkeypatch.setattr(
        trace, "_load_compact_evidence", lambda _: {case.case_id: {"o": [], "i": []}}
    )
    monkeypatch.setattr(populace_us, "load_populace_us_cases", lambda **_: [case])
    monkeypatch.setattr(PolicyEngineRunner, "_run_case_batch_once", run_batch)
    monkeypatch.setattr(
        trace._RequestedMonthRunner, "run_cases", lambda *_: {case.case_id: {}}
    )

    assert trace.main() == 0
    (baseline_variables, baseline), *counterfactuals = captured
    assert baseline_variables == list(trace.TRACE_VARIABLES)
    assert baseline[0].get("ssi") == 6_000.0
    assert len(counterfactuals) == 3
    for variables, people in counterfactuals:
        assert variables == list(trace.COUNTERFACTUAL_VARIABLES)
        for baseline_person, counterfactual_person in zip(
            baseline, people, strict=True
        ):
            for variable in PINNED_INCOME_VARIABLES:
                assert baseline_person[variable] == counterfactual_person[variable]


def test_debug_policyengine_observes_pinned_income(monkeypatch, capsys):
    from axiom_oracles.populations import populace_us

    case = _case()

    def run_batch(runner, cases, variables):
        people, *_ = runner._policyengine_dataset_rows(cases, variables)
        values = {"ssi": sum(person.get("ssi", 0) for person in people)}
        return [EngineResult("policyengine", case.case_id, values)]

    monkeypatch.setitem(
        sys.modules,
        "debug_policyengine_env",
        SimpleNamespace(ensure_pinned_policyengine_env=lambda *_: None),
    )
    monkeypatch.setitem(sys.modules, "policyengine", None)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.delenv("POLICYENGINE_SKIP_COUNTRY_IMPORTS", raising=False)
    monkeypatch.setattr(populace_us, "load_populace_us_cases", lambda **_: [case])
    monkeypatch.setattr(PolicyEngineRunner, "_run_case_batch_once", run_batch)
    script = Path(__file__).resolve().parents[1] / "scripts" / "debug_policyengine.py"
    main = runpy.run_path(str(script))["main"]

    assert main(["--fips", "08", "--case-ids", case.case_id, "--variable", "ssi"]) == 0
    assert "ssi: 6000.0" in capsys.readouterr().out
