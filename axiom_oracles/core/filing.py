"""Tax-unit roles and separate-filing facts shared by Case projections.

The TAXSIM, Axiom, PolicyEngine and Tax-Calculator projections each need to know whether a
Case is one spouse's separate return and, if so, whether the spouses lived
apart. Reading the facts through :func:`separate_filing` keeps the four
engines on the same interpretation, so a projection disagreement cannot
masquerade as an engine residue.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .case import Case, Concepts, Entity


_TAX_ROLE_NAMES = {
    "head": "HeadOfHousehold",
    "headofhousehold": "HeadOfHousehold",
    "spouse": "Spouse",
    "child": "Child",
    "dependent": "Dependent",
}


def canonical_tax_roles(people: list[Entity], *, case_id: int | str) -> list[str] | None:
    """Return one canonical role per person, or None for a Case without roles."""
    roles = [person.fact(Concepts.TAX_UNIT_RELATION) for person in people]
    if not any(roles):
        return None
    names = []
    for person, role in zip(people, roles, strict=True):
        if not role:
            raise RuntimeError(
                f"Case {case_id!r} supplies tax-unit roles for only some people "
                f"(missing role for {person.entity_id!r})."
            )
        name = _TAX_ROLE_NAMES.get(str(role).strip().lower())
        if name is None:
            raise RuntimeError(f"Case {case_id!r} has unknown tax-unit role {role!r}.")
        names.append(name)
    return names


def recorded_tax_roles(
    people: list[Entity], *, case_id: int | str
) -> tuple[list[Entity], list[Entity]] | None:
    """A household can contain several heads, one per recorded tax unit."""
    roles = canonical_tax_roles(people, case_id=case_id)
    if roles is None:
        return None
    heads, spouses = [], []
    for person, name in zip(people, roles, strict=True):
        if name == "HeadOfHousehold":
            heads.append(person)
        elif name == "Spouse":
            spouses.append(person)
    return heads, spouses


def recorded_tax_filers(
    people: list[Entity], *, case_id: int | str
) -> tuple[Entity, Entity | None] | None:
    """Require one return for adapters that project a single tax unit."""
    roles = recorded_tax_roles(people, case_id=case_id)
    if roles is None:
        return None
    heads, spouses = roles
    if len(heads) != 1 or len(spouses) > 1:
        raise RuntimeError(
            f"Case {case_id!r} needs one tax-unit head and at most one spouse "
            f"for a single return, got {len(heads)} heads and {len(spouses)} spouses."
        )
    return heads[0], spouses[0] if spouses else None


def permanently_disabled(person: Entity) -> bool:
    """Use the specific disability fact when available on the Case."""
    return bool(
        person.fact(
            Concepts.PERMANENTLY_AND_TOTALLY_DISABLED, person.fact(Concepts.DISABLED, False)
        )
    )


# 26 USC 152(f)(1) children, which 26 USC 7703(b)(1) requires; narrower than
# the descendant test under 152(c).
SECTION_152_F_CHILD_RELATIONS = frozenset(
    {
        "child", "daughter", "son", "stepchild", "stepson", "stepdaughter",
        "step_child", "step_son", "step_daughter",
        "adopted_child", "foster_child", "eligible_foster_child",
    }
)


def qualifying_student(person: Entity, *, filer: Entity) -> bool:
    """26 USC 152(c)(3)(A)(ii): a full-time student under 24, younger than the filer.

    A qualifying child has no gross-income test. The relationship is for the
    caller to check; abode and support are assumed met, as for a child under 19.
    """
    age = _age(person)
    return (
        bool(person.fact(Concepts.FULL_TIME_COLLEGE_STUDENT))
        and age < 24
        and age < _age(filer)
    )


def _age(person: Entity) -> int:
    return int(float(person.fact(Concepts.PERSON_AGE, 0) or 0))


@dataclass(frozen=True)
class SeparateFiling:
    """Resolved separate-return facts for one Case (one tax unit)."""

    married_filing_separately: bool
    lived_apart_from_spouse_all_year: bool
    spouse_absent_last_six_months: bool


def separate_filing(case: Case) -> SeparateFiling:
    """Resolve the Case's married-filing-separately facts.

    ``LIVED_APART_FROM_SPOUSE_ALL_YEAR`` defaults to False. An absent
    ``SPOUSE_ABSENT_LAST_SIX_MONTHS`` inherits the lived-apart value, since
    living apart all year implies the spouse was absent for the last six
    months. The lived-apart facts are only meaningful on a separate return,
    so setting either without ``MARRIED_FILING_SEPARATELY`` raises.
    """

    mfs = _bool_fact(case, Concepts.MARRIED_FILING_SEPARATELY, False)
    lived_apart = _bool_fact(case, Concepts.LIVED_APART_FROM_SPOUSE_ALL_YEAR, False)
    absent = _bool_fact(case, Concepts.SPOUSE_ABSENT_LAST_SIX_MONTHS, lived_apart)
    if lived_apart and not absent:
        raise ValueError(
            f"Case {case.case_id!r}: a spouse who lived apart all year cannot "
            "have been a household member in the last six months."
        )
    if not mfs and (
        case.fact(Concepts.LIVED_APART_FROM_SPOUSE_ALL_YEAR) is not None
        or case.fact(Concepts.SPOUSE_ABSENT_LAST_SIX_MONTHS) is not None
    ):
        raise ValueError(
            f"Case {case.case_id!r} sets spouse-residence facts without "
            f"{Concepts.MARRIED_FILING_SEPARATELY}."
        )
    return SeparateFiling(
        married_filing_separately=mfs,
        lived_apart_from_spouse_all_year=lived_apart,
        spouse_absent_last_six_months=absent,
    )


def _bool_fact(case: Case, concept: str, default: bool) -> bool:
    value: Any = case.fact(concept)
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    raise ValueError(
        f"Case {case.case_id!r}: {concept} must be a bool, got {value!r}."
    )
