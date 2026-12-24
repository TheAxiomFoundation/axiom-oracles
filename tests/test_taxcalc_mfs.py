"""Married-filing-separately returns in the Tax-Calculator projection.

``MARS`` codes: 1 single, 2 joint, 3 separate, 4 head of household. A separate
filer whom 26 USC 7703(b) treats as unmarried is a head of household, as in
the Axiom projection; every other separate return is ``MARS`` 3.
"""

from __future__ import annotations

import pytest

from axiom_oracles.adapters.axiom.tax_projection import attach_axiom_tax_inputs_to_case
from axiom_oracles.adapters.taxcalc import (
    TaxCalcPackageRunner,
    attach_taxcalc_inputs,
    taxcalc_input_for_case,
)
from axiom_oracles.core.case import Case, Concepts, Entity
from axiom_oracles.suites.us_mfs import us_mfs_cases

MFS = Concepts.MARRIED_FILING_SEPARATELY
LIVED_APART = Concepts.LIVED_APART_FROM_SPOUSE_ALL_YEAR
ABSENT = Concepts.SPOUSE_ABSENT_LAST_SIX_MONTHS
CHILD = ("Child", 8)


def _case(*others: tuple, wages: int = 40_000, age: int = 40, **facts) -> Case:
    people = [("HeadOfHousehold", age, {Concepts.YEARLY_EARNED_INCOME: wages}), *others]
    return Case(
        case_id="separate",
        period="2026",
        metadata={"scope": {"type": "census_state", "geoid": "08"}},
        facts={Concepts.STATE_CODE: "CO", **facts},
        entities=tuple(
            Entity(
                f"person-{index}",
                "person",
                facts={
                    Concepts.HOUSEHOLD_RELATION: relation,
                    Concepts.PERSON_AGE: person_age,
                    **(extra[0] if extra else {}),
                },
            )
            for index, (relation, person_age, *extra) in enumerate(people)
        ),
    )


def _axiom_filing_status(case: Case) -> int:
    records = attach_axiom_tax_inputs_to_case(case).metadata["axiom_input_records"]
    [status] = {
        record["value"]
        for record in records
        if record.get("name") == "us:tax/federal-income-tax#input.filing_status"
    }
    return status


# (other people, residence facts, MARS, the Axiom filing status of the Case)
_SEPARATE = {
    "childless": ((), {}, 3, 2),
    "childless, lived apart": ((), {LIVED_APART: True}, 3, 2),
    "child, spouses together": ((CHILD,), {}, 3, 2),
    "child, spouse not absent": ((CHILD,), {ABSENT: False}, 3, 2),
    # 7703(b)(1) needs a 152(f)(1) child: these dependents could make an
    # unmarried filer a head of household, but not a married one.
    "young dependent": ((("Dependent", 8),), {LIVED_APART: True}, 3, 2),
    "grandchild": ((("grandchild", 8),), {LIVED_APART: True}, 3, 2),
    # A child who fails the dependent tests does not make the filer unmarried.
    "grown child": ((("Child", 30),), {LIVED_APART: True}, 3, 2),
    "child, lived apart": ((CHILD,), {LIVED_APART: True}, 4, 3),
    "Step-child, lived apart": ((("Step-child", 8),), {LIVED_APART: True}, 4, 3),
    "Step son, lived apart": ((("Step son", 8),), {LIVED_APART: True}, 4, 3),
    "step_daughter, lived apart": ((("step_daughter", 8),), {LIVED_APART: True}, 4, 3),
    "child, spouse absent six months": ((CHILD,), {ABSENT: True}, 4, 3),
}


@pytest.mark.parametrize("name", _SEPARATE)
def test_separate_return_filing_status(name) -> None:
    others, residence, mars, axiom_status = _SEPARATE[name]
    case = _case(*others, **{MFS: True}, **residence)

    assert taxcalc_input_for_case(case)["MARS"] == mars
    assert _axiom_filing_status(case) == axiom_status


def test_recorded_tax_unit_role_decides_the_child_as_in_axiom() -> None:
    child = ("Dependent", 8, {Concepts.TAX_UNIT_RELATION: "Child"})
    head = {Concepts.TAX_UNIT_RELATION: "HeadOfHousehold"}
    case = _case(child, **{MFS: True, LIVED_APART: True})
    first, second = case.entities
    first = Entity(first.entity_id, "person", facts={**first.facts, **head})
    case = Case(
        case.case_id,
        period=case.period,
        metadata=case.metadata,
        facts=case.facts,
        entities=(first, second),
    )

    assert taxcalc_input_for_case(case)["MARS"] == 4
    assert _axiom_filing_status(case) == 3


def test_separate_return_changes_only_mars() -> None:
    separate = taxcalc_input_for_case(_case(CHILD, **{MFS: True}))
    unmarried = taxcalc_input_for_case(_case(CHILD))

    assert {k for k in separate if separate[k] != unmarried[k]} == {"MARS"}
    assert separate["age_spouse"] == separate["e00200s"] == 0


@pytest.mark.parametrize("flag", [{}, {MFS: False}])
@pytest.mark.parametrize(
    ("others", "mars"), [((), 1), ((("Spouse", 38),), 2), ((CHILD,), 4)]
)
def test_other_returns_keep_their_status(flag, others, mars) -> None:
    assert taxcalc_input_for_case(_case(*others, **flag))["MARS"] == mars


def test_separate_return_with_a_spouse_entity_is_refused() -> None:
    case = _case(("Spouse", 38), **{MFS: True})

    with pytest.raises(RuntimeError, match="'separate'.*'person-1'"):
        attach_taxcalc_inputs([case])


def test_residence_fact_without_the_separate_flag_is_refused() -> None:
    with pytest.raises(ValueError, match="'separate'"):
        taxcalc_input_for_case(_case(**{LIVED_APART: True}))


def test_us_mfs_suite_statuses_agree_with_axiom() -> None:
    to_axiom = {3: 2, 4: 3}
    for case in us_mfs_cases():
        mars = taxcalc_input_for_case(case)["MARS"]
        assert to_axiom[mars] == _axiom_filing_status(case), case.case_id


def test_taxcalc_prices_a_separate_return_when_installed() -> None:
    pytest.importorskip("taxcalc")
    # Rev. Proc. 2025-32: the 37% rate starts at $640,600 for a single filer
    # and $384,350 for a separate one, so $450,000 of wages tells them apart.
    variables = [Concepts.STANDARD_DEDUCTION, Concepts.FEDERAL_INCOME_TAX]
    separate, single = (
        TaxCalcPackageRunner().run_cases(
            [_case(wages=450_000, **flag)], variables=variables
        )[0].values
        for flag in ({MFS: True}, {})
    )

    assert separate["standard"] == single["standard"] == 16_100
    # 2 points more on the taxable income above $384,350.
    extra = separate["iitax"] - single["iitax"]
    assert extra == pytest.approx(0.02 * (450_000 - 16_100 - 384_350), abs=0.01)
