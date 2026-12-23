"""2026 amounts the tax projections read, against their publications (#611).

Ground truth, verbatim:

- SSA, "Cost-of-Living Increase and Other Determinations for 2026",
  90 FR 49047 (Nov. 3, 2025): "The OASDI contribution and benefit base is
  $184,500 for remuneration paid in 2026 and self-employment income earned in
  tax years beginning in 2026."
- Rev. Proc. 2025-32, section 4.31: "For taxable years beginning in 2026, in
  determining a taxpayer's excess business loss, the amount under
  § 461(l)(3)(A)(ii)(II) is $256,000 ($512,000 for joint returns)."
- Rev. Proc. 2025-32, section 4.23: "For taxable years beginning in 2026, the
  exemption amount referred to in § 152(d)(1)(B) is $5,300."
- 26 USC 152(d)(1)(B): a qualifying relative is an individual "whose gross
  income for the calendar year in which such taxable year begins is less than
  the exemption amount (as defined in section 151(d))".

Both projections file an unmarried head with a dependent aged 19 to 23 as head
of household only when the dependent's gross income is below that amount, so a
dependent with 5,299.99 qualifies and one with 5,300 does not, on the Axiom leg
and the Tax-Calculator leg of the same Case alike.
"""

from __future__ import annotations

from dataclasses import replace

from hypothesis import example, given, settings
from hypothesis import strategies as st

from axiom_oracles.adapters.axiom import tax_projection
from axiom_oracles.adapters.axiom.tax_projection import (
    US_TAX_ORACLE_PROGRAM_RULES,
    attach_axiom_tax_inputs_to_case,
)
from axiom_oracles.adapters.taxcalc import projection as taxcalc_projection
from axiom_oracles.adapters.taxcalc.projection import taxcalc_input_for_case
from axiom_oracles.core.case import Case, Concepts, Entity
from axiom_oracles.core.us_tax_parameters import (
    QUALIFYING_RELATIVE_GROSS_INCOME_LIMIT_2026,
)

PROPERTY_SETTINGS = settings(max_examples=300, deadline=None, derandomize=True)
FILING_STATUS = "us:tax/federal-income-tax#input.filing_status"
# Axiom filing_status codes and the Tax-Calculator MARS code for the same
# status: single, joint, head of household.
AXIOM_TO_MARS = {0: 1, 1: 2, 3: 4}
SINGLE, HEAD_OF_HOUSEHOLD = 0, 3


def _rule_formula(name: str) -> str:
    [rule] = [rule for rule in US_TAX_ORACLE_PROGRAM_RULES if rule["name"] == name]
    return rule["versions"][0]["formula"]


def _person(entity_id, relation, age, **facts):
    return Entity(
        entity_id,
        "person",
        facts={
            Concepts.HOUSEHOLD_RELATION: relation,
            Concepts.PERSON_AGE: age,
            **facts,
        },
    )


def _case(*people):
    return Case(case_id="params", period="2026", entities=tuple(people))


def _axiom_filing_status(case: Case) -> int:
    projected = attach_axiom_tax_inputs_to_case(case)
    [status] = [
        record["value"]
        for record in projected.metadata["axiom_input_records"]
        if record["entity_id"] == "tax_unit" and record["name"] == FILING_STATUS
    ]
    return status


def _taxcalc_mars(case: Case) -> int:
    return taxcalc_input_for_case(case, record_id=1)["MARS"]


def _single_parent_with_young_adult(dependent_gross_income):
    return _case(
        _person("person-1", "HeadOfHousehold", 48, **{
            Concepts.YEARLY_EARNED_INCOME: 40_000,
        }),
        _person("person-2", "Child", 20, **{
            Concepts.YEARLY_EARNED_INCOME: dependent_gross_income,
        }),
    )


def test_bridge_oasdi_base_is_the_ssa_2026_amount() -> None:
    assert _rule_formula("social_security_wage_base") == "184500"
    assert (
        _rule_formula(
            "contribution_and_benefit_base_under_section_230_of_social_security_act"
        )
        == "184500"
    )


def test_bridge_excess_business_loss_threshold_is_rev_proc_2025_32() -> None:
    assert _rule_formula("business_loss_limit_other_2026") == "256000"
    assert _rule_formula("business_loss_limit_joint_2026") == "512000"


def test_both_projections_read_one_qualifying_relative_limit() -> None:
    assert QUALIFYING_RELATIVE_GROSS_INCOME_LIMIT_2026 == 5_300
    assert (
        tax_projection._HOH_YOUNG_ADULT_DEPENDENT_GROSS_INCOME_LIMIT
        == QUALIFYING_RELATIVE_GROSS_INCOME_LIMIT_2026
    )
    assert (
        taxcalc_projection._HOH_YOUNG_ADULT_DEPENDENT_GROSS_INCOME_LIMIT
        == QUALIFYING_RELATIVE_GROSS_INCOME_LIMIT_2026
    )


def test_axiom_projection_applies_the_152_d_1_b_limit() -> None:
    # "less than the exemption amount": 5,299.99 qualifies, 5,300 does not.
    assert _axiom_filing_status(_single_parent_with_young_adult(5_299.99)) == (
        HEAD_OF_HOUSEHOLD
    )
    assert _axiom_filing_status(_single_parent_with_young_adult(5_300)) == SINGLE
    assert _axiom_filing_status(_single_parent_with_young_adult(5_450)) == SINGLE


def test_taxcalc_projection_applies_the_152_d_1_b_limit() -> None:
    assert _taxcalc_mars(_single_parent_with_young_adult(5_250)) == 4
    assert _taxcalc_mars(_single_parent_with_young_adult(5_299.99)) == 4
    assert _taxcalc_mars(_single_parent_with_young_adult(5_300)) == 1


@PROPERTY_SETTINGS
@given(
    year=st.sampled_from([2023, 2024, 2025, 2026]),
    income=st.integers(4_500, 5_500),
)
@example(year=2025, income=5_250)
@example(year=2025, income=5_200)
@example(year=2025, income=5_199)
@example(year=2026, income=5_250)
def test_taxcalc_uses_the_filing_year_qualifying_relative_limit(year, income):
    case = replace(_single_parent_with_young_adult(income), period=str(year))
    row = taxcalc_input_for_case(case)
    limit = {2023: 4_700, 2024: 5_050, 2025: 5_200, 2026: 5_300}[year]
    assert row["FLPDYR"] == year
    assert row["MARS"] == (4 if income < limit else 1)


# Incomes cluster around the two stale limits and the published one, so the
# band where the projections used to disagree is always exercised.
_DEPENDENT_INCOME = st.one_of(
    st.integers(min_value=5_100, max_value=5_600),
    st.floats(min_value=0, max_value=60_000, allow_nan=False, allow_infinity=False),
)
_DEPENDENT = st.tuples(
    st.integers(min_value=0, max_value=40),
    _DEPENDENT_INCOME,
    st.sampled_from(["Child", "Dependent"]),
    st.booleans(),
)


@PROPERTY_SETTINGS
@given(
    has_spouse=st.booleans(),
    dependents=st.lists(_DEPENDENT, min_size=0, max_size=3),
)
@example(has_spouse=False, dependents=[(20, 5_250, "Child", False)])
@example(has_spouse=False, dependents=[(22, 5_400, "Dependent", False)])
@example(has_spouse=False, dependents=[(35, 27_000, "Dependent", True)])
def test_axiom_and_taxcalc_projections_file_the_same_status(
    has_spouse, dependents
) -> None:
    """Differential: the two projections of one Case agree on filing status,
    through the disabled rule and the age and gross-income test alike."""
    people = [
        _person("head", "HeadOfHousehold", 45, **{
            Concepts.YEARLY_EARNED_INCOME: 30_000,
        })
    ]
    if has_spouse:
        people.append(_person("spouse", "Spouse", 44))
    for index, (age, income, relation, disabled) in enumerate(dependents):
        people.append(
            _person(f"dependent-{index}", relation, age, **{
                Concepts.YEARLY_EARNED_INCOME: income,
                Concepts.DISABLED: disabled,
            })
        )
    case = _case(*people)

    assert AXIOM_TO_MARS[_axiom_filing_status(case)] == _taxcalc_mars(case)


@PROPERTY_SETTINGS
@given(total=st.one_of(st.none(), st.integers(0, 100)), qualified=st.integers(0, 100))
@example(total=None, qualified=100)
@example(total=30, qualified=30)
def test_qualified_dividends_count_once_per_person(total, qualified):
    facts = {Concepts.QUALIFIED_DIVIDEND_INCOME: qualified}
    if total is not None:
        facts[Concepts.DIVIDEND_INCOME] = total
    head = _person("head", "HeadOfHousehold", 45, **{Concepts.DIVIDEND_INCOME: 500})
    child = _person("child", "Child", 20, **facts, **{Concepts.YEARLY_EARNED_INCOME: 5_250})
    family = _case(head, child)
    dividends = max(total or 0, qualified)
    status = HEAD_OF_HOUSEHOLD if 5_250 + dividends < 5_300 else SINGLE
    assert (_axiom_filing_status(family), _taxcalc_mars(family)) == (
        status, AXIOM_TO_MARS[status]
    )

    joint = _case(head, _person("spouse", "Spouse", 40, **facts))
    row = taxcalc_input_for_case(joint)
    assert (row["e00600"], row["e00650"]) == (500 + dividends, qualified)
    records = attach_axiom_tax_inputs_to_case(joint).metadata["axiom_input_records"]
    assert [
        record["value"] for record in records
        if record["name"].endswith("#input.person_dividend_income")
    ] == [500, dividends]
