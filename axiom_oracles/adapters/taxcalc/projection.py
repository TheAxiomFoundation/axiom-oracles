from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from ...core.case import Case, Concepts, Entity
from ...core.filing import (
    SECTION_152_F_CHILD_RELATIONS,
    SeparateFiling,
    permanently_disabled,
    qualifying_student,
    recorded_tax_filers,
    separate_filing,
)
from ...core.investment_income import (
    person_dividends,
    person_farm_rent,
    person_non_schedule_d_capital_gain_distributions,
    sum_dividends,
    sum_farm_rent,
    sum_non_schedule_d_capital_gain_distributions,
    with_schedule_d_fold,
)
from ...core.us_tax_parameters import QUALIFYING_RELATIVE_GROSS_INCOME_LIMIT_2026


_SPOUSE_RELATIONS = {
    "spouse",
    "wife",
    "husband",
    "partner",
    "marriedpartner",
    "married_partner",
}

_HEAD_RELATIONS = {
    "head",
    "headofhousehold",
    "head_of_household",
    "householder",
    "referenceperson",
    "reference_person",
    "self",
}

_HOH_YOUNG_ADULT_DEPENDENT_AGE_LIMIT = 24
# 26 USC 152(d)(1)(B) gross income "less than the exemption amount"; the
# Axiom projection reads the same constant.
_HOH_YOUNG_ADULT_DEPENDENT_GROSS_INCOME_LIMIT = (
    QUALIFYING_RELATIVE_GROSS_INCOME_LIMIT_2026
)
# Annual §152(d)(1)(B) amounts, including years with suspended deductions.
_QUALIFYING_RELATIVE_LIMITS = {
    2013: 3_900,  # Rev. Proc. 2013-15
    2014: 3_950,  # Rev. Proc. 2013-35
    2015: 4_000,  # Rev. Proc. 2014-61
    2016: 4_050,  # Rev. Proc. 2015-53
    2017: 4_050,  # Rev. Proc. 2016-55
    2018: 4_150,  # Notice 2018-70
    2019: 4_200,  # Rev. Proc. 2018-57
    2020: 4_300,  # Rev. Proc. 2019-44
    2021: 4_300,  # Rev. Proc. 2020-45
    2022: 4_400,  # Rev. Proc. 2021-45
    2023: 4_700,  # Rev. Proc. 2022-38
    2024: 5_050,  # Rev. Proc. 2023-34
    2025: 5_200,  # Rev. Proc. 2024-40
    2026: _HOH_YOUNG_ADULT_DEPENDENT_GROSS_INCOME_LIMIT,
    2027: 5_500,  # Rev. Proc. 2026-35
}


def attach_taxcalc_inputs(cases: list[Case]) -> list[Case]:
    """Attach PSL Tax-Calculator input rows to cases that need projection."""

    projected = []
    for index, case in enumerate(cases, start=1):
        metadata = dict(case.metadata)
        row = metadata.get("taxcalc_input") or case.fact("taxcalc_input")
        if row is None:
            row = taxcalc_input_for_case(case, record_id=index)
        elif not isinstance(row, Mapping):
            raise RuntimeError(
                "Case metadata['taxcalc_input'] must be a mapping of "
                "Tax-Calculator input columns to values."
            )
        metadata["taxcalc_input"] = row
        projected.append(replace(case, metadata=metadata))
    return projected


def taxcalc_input_for_case(
    case: Case,
    *,
    record_id: int | str | None = None,
) -> dict[str, Any]:
    people = _people(case)
    if not people:
        raise RuntimeError(
            "Tax-Calculator projection requires at least one person entity."
        )

    filing = separate_filing(case)
    # Line 7a joins Schedule D on a return that files one
    # (core/investment_income); the fold leaves roles, relations and ages
    # alone, so the filers are the same people before and after.
    people = with_schedule_d_fold(people, _filers(people, case_id=case.case_id))
    head, spouse = _filers(people, case_id=case.case_id)
    if filing.married_filing_separately and spouse is not None:
        raise RuntimeError(
            f"Case {case.case_id!r} is a married-filing-separately return but "
            f"carries a spouse entity ({spouse.entity_id!r}); a separate "
            "return's Case holds the filer and dependents only."
        )
    dependents = [
        person for person in people if person is not head and person is not spouse
    ]
    dependent_ages = [_age(dependent) for dependent in dependents]
    earners = [head] + ([spouse] if spouse is not None else [])

    head_wages = _number(head.fact(Concepts.YEARLY_EARNED_INCOME, 0))
    spouse_wages = (
        _number(spouse.fact(Concepts.YEARLY_EARNED_INCOME, 0))
        if spouse is not None
        else 0
    )
    head_self_employment = _number(head.fact(Concepts.SELF_EMPLOYMENT_INCOME, 0))
    spouse_self_employment = (
        _number(spouse.fact(Concepts.SELF_EMPLOYMENT_INCOME, 0))
        if spouse is not None
        else 0
    )
    # Form 1040 lines 3b and 3a (core/investment_income): e00600 is
    # "Ordinary dividends included in AGI" and e00650 "Qualified dividends
    # included in ordinary dividends" (records_variables.json, 6.7.1).
    dividends = sum_dividends(earners)
    pension_income = _sum_fact(earners, Concepts.PENSION_INCOME)
    rental_income = _sum_fact(earners, Concepts.RENTAL_INCOME)
    farm_rent_income = sum_farm_rent(earners)
    # A dependent's farm rent reaches no column, but one that is not finite
    # stops this projection as it stops the other three.
    sum_farm_rent(dependents)

    year = _year(case.period)
    row: dict[str, Any] = {
        "RECID": record_id if record_id is not None else case.case_id,
        "FLPDYR": year,
        "MARS": _mars(
            head=head,
            spouse=spouse,
            dependents=dependents,
            year=year,
            filing=filing,
        ),
        "XTOT": len(people),
        "EIC": min(3, sum(_is_eic_qualifying_child(dep) for dep in dependents)),
        "n24": sum(age < 17 for age in dependent_ages),
        "nu18": sum(age < 18 for age in dependent_ages),
        "nu13": sum(age < 13 for age in dependent_ages),
        "nu06": sum(age < 6 for age in dependent_ages),
        "age_head": _age(head),
        "age_spouse": _age(spouse) if spouse is not None else 0,
        "blind_head": int(bool(head.fact(Concepts.BLIND, False))),
        "blind_spouse": (
            int(bool(spouse.fact(Concepts.BLIND, False)))
            if spouse is not None
            else 0
        ),
        "e00200p": head_wages,
        "e00200s": spouse_wages,
        "e00200": head_wages + spouse_wages,
        "e00900p": head_self_employment,
        "e00900s": spouse_self_employment,
        "e00900": head_self_employment + spouse_self_employment,
        "e00300": _sum_fact(earners, Concepts.INTEREST_INCOME),
        # records_variables.json: e00400 is "Tax-exempt interest income", a
        # filing-unit input. Tax-Calculator adds it to the taxable Social
        # Security modified AGI (ymod2) and to EITC investment income
        # (invinc), and to AGI only through taxable Social Security.
        "e00400": _sum_fact(earners, Concepts.TAX_EXEMPT_INTEREST_INCOME),
        "e00600": dividends.ordinary,
        "e00650": dividends.qualified,
        "p22250": _sum_fact(earners, Concepts.SHORT_TERM_CAPITAL_GAINS),
        "p23250": _sum_fact(earners, Concepts.LONG_TERM_CAPITAL_GAINS),
        # "Capital gain distributions not reported on Sch D": Form 1040
        # line 7a on the no-Schedule-D path.
        "e01100": sum_non_schedule_d_capital_gain_distributions(earners),
        "e01500": pension_income,
        "e01700": pension_income,
        # records_variables.json: e02000 is "Sch E total rental, royalty,
        # partnership, S-corporation, etc, income/loss (includes e26270 and
        # e27200)", and e27200 is "Sch E: Farm rent net income or loss
        # (included in e02000)". AGI (ymod1) and EITC investment income
        # read e02000; QBI (qbinc) reads e27200. Nothing in Tax-Calculator
        # ties the two, so setting e27200 without adding it to e02000 would
        # grant QBID on income that never reaches AGI.
        "e02000": rental_income + farm_rent_income,
        "e27200": farm_rent_income,
        "e02300": _sum_fact(earners, Concepts.UNEMPLOYMENT_INSURANCE_INCOME),
        "e02400": _sum_fact(earners, Concepts.SOCIAL_SECURITY_BENEFITS),
        "e18500": _number(case.fact(Concepts.PROPERTY_TAX_PAID, 0)),
        "e19200": _number(case.fact(Concepts.MORTGAGE_INTEREST_PAID, 0)),
        "e32800": _number(case.fact(Concepts.CHILDCARE_EXPENSES, 0)),
        "s006": _number(case.metadata.get("weight", case.fact("weight", 1))),
    }
    return row


def _people(case: Case) -> list[Entity]:
    return [
        entity
        for entity in case.entities
        if str(entity.kind).lower().replace("_", "-") == "person"
    ]


def _filers(
    people: list[Entity], *, case_id: int | str
) -> tuple[Entity, Entity | None]:
    return recorded_tax_filers(people, case_id=case_id) or _household_filers(people)


def _household_filers(people: list[Entity]) -> tuple[Entity, Entity | None]:
    head = _head(people)
    return head, _spouse(people, head)


def _head(people: list[Entity]) -> Entity:
    for person in people:
        if _relation(person) in _HEAD_RELATIONS:
            return person
    return people[0]


def _spouse(people: list[Entity], head: Entity) -> Entity | None:
    for person in people:
        if person is not head and _relation(person) in _SPOUSE_RELATIONS:
            return person
    return None


def _relation(entity: Entity) -> str:
    return _normalized(entity.fact(Concepts.HOUSEHOLD_RELATION, ""))


def _tax_relation(entity: Entity) -> str:
    """The recorded tax-unit role when there is one, as in the Axiom projection."""
    return _normalized(
        entity.fact(Concepts.TAX_UNIT_RELATION)
        or entity.fact(Concepts.HOUSEHOLD_RELATION, "")
    )


def _normalized(relation: Any) -> str:
    return str(relation).strip().lower().replace(" ", "_").replace("-", "_")


def _age(entity: Entity | None) -> int:
    if entity is None:
        return 0
    return int(_number(entity.fact(Concepts.PERSON_AGE, 0)))


def _is_eic_qualifying_child(entity: Entity) -> bool:
    age = _age(entity)
    return age < 19 or permanently_disabled(entity)


def _mars(
    *,
    head: Entity,
    spouse: Entity | None,
    dependents: list[Entity],
    year: int,
    filing: SeparateFiling,
) -> int:
    """``MARS``: 1 single, 2 joint, 3 separate, 4 head of household.

    Tax-Calculator has no input for the lived-apart facts. It gives every
    ``MARS`` 3 filer the $25,000 Social Security base amount, which 26 USC
    86(c)(1)(C) denies one who lived with the spouse. It also tests no
    ``MARS`` 3 filer for the qualifying child that 32(d)(2)(B) requires, so it
    can give the EITC to a separate filer without one, living apart or not.
    """
    if spouse is not None:
        return 2
    if filing.married_filing_separately:
        # The child that 7703(b)(1) needs makes the filer a head of household.
        return 4 if _considered_unmarried(head, filing, dependents, year) else 3
    if _any_hoh_qualifying_dependent(dependents, year):
        return 4
    return 1


def _considered_unmarried(
    head: Entity, filing: SeparateFiling, dependents: list[Entity], year: int
) -> bool:
    """26 USC 7703(b), read as the Axiom projection reads it.

    A separate filer who keeps a home for a child is "not considered as
    married", and so can be a head of household, when the spouse was absent
    for the last six months of the year. The two agree for 2026: the Axiom
    projection applies the 2026 gross income limit to every year, this one the
    limit of the Case's year.
    """
    if not filing.spouse_absent_last_six_months:
        return False
    children = [
        dependent
        for dependent in dependents
        if _tax_relation(dependent) in SECTION_152_F_CHILD_RELATIONS
    ]
    return any(
        qualifying_student(child, filer=head) for child in children
    ) or _any_hoh_qualifying_dependent(children, year)


def _any_hoh_qualifying_dependent(dependents: list[Entity], year: int) -> bool:
    # Those who need no income test come first, so a year without a published
    # limit stops the projection only when the limit decides the status.
    return any(_needs_no_income_test(dependent) for dependent in dependents) or any(
        _meets_young_adult_income_test(dependent, year) for dependent in dependents
    )


def _needs_no_income_test(dependent: Entity) -> bool:
    # A disabled dependent qualifies at any age and income (26 USC
    # 152(c)(3)(B)), as the Axiom projection of the same Case has it.
    return _age(dependent) < 19 or permanently_disabled(dependent)


def _meets_young_adult_income_test(dependent: Entity, year: int) -> bool:
    if _age(dependent) >= _HOH_YOUNG_ADULT_DEPENDENT_AGE_LIMIT:
        return False
    if year not in _QUALIFYING_RELATIVE_LIMITS:
        raise RuntimeError(f"No qualifying-relative gross income limit for {year}.")
    return _dependent_gross_income(dependent) < _QUALIFYING_RELATIVE_LIMITS[year]


def _dependent_gross_income(dependent: Entity) -> float:
    return (
        _number(dependent.fact(Concepts.YEARLY_EARNED_INCOME, 0))
        + max(0, _number(dependent.fact(Concepts.SELF_EMPLOYMENT_INCOME, 0)))
        + person_dividends(dependent).ordinary
        + _number(dependent.fact(Concepts.INTEREST_INCOME, 0))
        + _number(dependent.fact(Concepts.SHORT_TERM_CAPITAL_GAINS, 0))
        + _number(dependent.fact(Concepts.LONG_TERM_CAPITAL_GAINS, 0))
        + person_non_schedule_d_capital_gain_distributions(dependent)
        + _number(dependent.fact(Concepts.PENSION_INCOME, 0))
        + _number(dependent.fact(Concepts.UNEMPLOYMENT_INSURANCE_INCOME, 0))
        + max(0, _number(dependent.fact(Concepts.RENTAL_INCOME, 0)))
        + max(0, person_farm_rent(dependent))
    )


def _sum_fact(people: list[Entity], concept: str) -> float:
    return sum(_number(person.fact(concept, 0)) for person in people)


def _number(value: Any) -> float:
    if value is None or value == "":
        return 0
    return float(value)


def _year(period: str) -> int:
    return int(str(period).split("-", maxsplit=1)[0])
