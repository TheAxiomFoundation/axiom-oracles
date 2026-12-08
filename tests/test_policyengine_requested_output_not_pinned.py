"""A variable the run asks PolicyEngine to calculate is never pinned as an input.

PolicyEngine returns an input under a variable's name instead of running that
variable's rules. ssi-ecps requests ``ssi`` while the runner pinned ``ssi`` from
the dataset's stored value, so the lane compared Axiom's SSI with the dataset
rather than with PolicyEngine's SSI rules (axiom-oracles#731). These tests pin
the input surface on all three evaluation paths: the situation (requested
month), the household calculator (single case) and the batch dataset rows.
"""

from __future__ import annotations

import pytest

from axiom_oracles.adapters.policyengine import PolicyEngineRunner
from axiom_oracles.adapters.policyengine import runner as runner_module
from axiom_oracles.core.case import Case, Concepts, Entity

YEAR = 2026

PINNED_INCOME_VARIABLES = sorted(
    {*runner_module._PERSON_INCOME_CONCEPT_TO_PE.values(), "dividend_income"}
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
) -> dict[str, dict[str, dict[str, object]]]:
    """Each path's person inputs, keyed by person id, with plain values."""
    runner = PolicyEngineRunner()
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
        # Every other income source stays pinned, so PolicyEngine's SSI reads
        # the same unearned income the Axiom side sees.
        assert people["head"]["social_security"] == 3_600.0, path
        assert people["head"]["dividend_income"] == 150.0, path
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
