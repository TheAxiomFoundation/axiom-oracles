"""Married-filing-separately returns in the Tax-Calculator projection.

``MARS`` codes: 1 single, 2 joint, 3 separate, 4 head of household. A separate
filer whom 26 USC 7703(b) treats as unmarried is a head of household, as in
the Axiom projection; every other separate return is ``MARS`` 3.
"""

from __future__ import annotations

from itertools import permutations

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
GRANDCHILD = ("grandchild", 8)


def _young_adult(wages: int, *, student: bool = False, age: int = 20, relation="Child"):
    facts = {Concepts.YEARLY_EARNED_INCOME: wages}
    if student:
        facts[Concepts.FULL_TIME_COLLEGE_STUDENT] = True
    return (relation, age, facts)


def _case(
    *others: tuple, wages: int = 40_000, age: int = 40, year: int = 2026, **facts
) -> Case:
    people = [("HeadOfHousehold", age, {Concepts.YEARLY_EARNED_INCOME: wages}), *others]
    return Case(
        case_id="separate",
        period=str(year),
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
    "grandchild": ((GRANDCHILD,), {LIVED_APART: True}, 3, 2),
    # A child who fails the dependent tests does not make the filer unmarried.
    "grown child": ((("Child", 30),), {LIVED_APART: True}, 3, 2),
    "child, lived apart": ((CHILD,), {LIVED_APART: True}, 4, 3),
    "Step-child, lived apart": ((("Step-child", 8),), {LIVED_APART: True}, 4, 3),
    "Step son, lived apart": ((("Step son", 8),), {LIVED_APART: True}, 4, 3),
    "step_daughter, lived apart": ((("step_daughter", 8),), {LIVED_APART: True}, 4, 3),
    "padded relation": (((" Child ", 8),), {LIVED_APART: True}, 4, 3),
    # One dependent must be both the child and the one who qualifies.
    "grown child and grandchild": (
        (("Child", 30), GRANDCHILD), {LIVED_APART: True}, 3, 2,
    ),
    # One qualifying child is enough, whoever else lives there.
    "child, grown child and grandchild": (
        (CHILD, ("Child", 30), GRANDCHILD), {LIVED_APART: True}, 4, 3,
    ),
    # 152(c)(3)(A)(ii): a full-time student under 24 needs no income test.
    "student child over the income limit": (
        (_young_adult(6_000, student=True),), {LIVED_APART: True}, 4, 3,
    ),
    "student child and grandchild": (
        (_young_adult(6_000, student=True), GRANDCHILD), {LIVED_APART: True}, 4, 3,
    ),
    "student child, spouse not absent": (
        (_young_adult(6_000, student=True),), {ABSENT: False}, 3, 2,
    ),
    "student child aged 23": (
        (_young_adult(6_000, student=True, age=23),), {LIVED_APART: True}, 4, 3,
    ),
    "student child aged 24": (
        (_young_adult(6_000, student=True, age=24),), {LIVED_APART: True}, 3, 2,
    ),
    "student grandchild": (
        (_young_adult(6_000, student=True, relation="grandchild"),),
        {LIVED_APART: True}, 3, 2,
    ),
    "young adult child over the income limit": (
        (_young_adult(6_000),), {LIVED_APART: True}, 3, 2,
    ),
    "young adult child under the income limit": (
        (_young_adult(5_299),), {LIVED_APART: True}, 4, 3,
    ),
    "child, spouse absent six months": ((CHILD,), {ABSENT: True}, 4, 3),
}


@pytest.mark.parametrize("name", _SEPARATE)
def test_separate_return_filing_status(name) -> None:
    others, residence, mars, axiom_status = _SEPARATE[name]
    for ordered in permutations(others):
        case = _case(*ordered, **{MFS: True}, **residence)

        assert taxcalc_input_for_case(case)["MARS"] == mars
        assert _axiom_filing_status(case) == axiom_status


def test_a_student_no_younger_than_the_filer_is_not_a_qualifying_child() -> None:
    # 152(c)(3)(A): "younger than the taxpayer claiming such individual".
    facts = {MFS: True, LIVED_APART: True}
    student = _young_adult(6_000, student=True, age=22, relation="Stepchild")

    for age, mars, axiom_status in ((22, 3, 2), (23, 4, 3)):
        case = _case(student, age=age, **facts)
        assert taxcalc_input_for_case(case)["MARS"] == mars
        assert _axiom_filing_status(case) == axiom_status


def test_the_student_test_leaves_other_returns_alone() -> None:
    # Only 7703(b) reads it: the population sets the student fact, and those
    # returns keep the status and the Axiom input they had.
    case = _case(_young_adult(6_000, student=True))
    records = attach_axiom_tax_inputs_to_case(case).metadata["axiom_input_records"]

    assert taxcalc_input_for_case(case)["MARS"] == 1
    assert _axiom_filing_status(case) == 0
    assert [
        record["value"]
        for record in records
        if record["entity_id"] == "person-1"
        and record["name"].endswith("person_is_child_within_federal_tax_child_definition")
    ] == [False]


@pytest.mark.parametrize("facts", [{MFS: True, LIVED_APART: True}, {}])
def test_order_does_not_decide_whether_a_year_without_a_limit_runs(facts) -> None:
    people = (GRANDCHILD, _young_adult(5_300), CHILD)
    for ordered in permutations(people):
        case = _case(*ordered, year=2028, **facts)
        assert taxcalc_input_for_case(case)["MARS"] == 4

    with pytest.raises(RuntimeError, match="gross income limit for 2028"):
        taxcalc_input_for_case(_case(_young_adult(5_300), year=2028, **facts))


def test_separate_return_reads_the_income_limit_of_its_year() -> None:
    # Rev. Proc. 2024-40: $5,200 for 2025; Rev. Proc. 2025-32: $5,300 for 2026.
    facts = {MFS: True, LIVED_APART: True}
    for year, mars in ((2025, 3), (2026, 4)):
        case = _case(_young_adult(5_250), year=year, **facts)
        assert taxcalc_input_for_case(case)["MARS"] == mars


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
