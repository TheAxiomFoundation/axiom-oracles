"""Tax-unit roles and separate-filing facts shared by Case projections.

The TAXSIM, Axiom and PolicyEngine projections each need to know whether a
Case is one spouse's separate return and, if so, whether the spouses lived
apart. Reading the facts through :func:`separate_filing` keeps the three
engines on the same interpretation, so a projection disagreement cannot
masquerade as an engine residue.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .case import Case, Concepts, Entity


def recorded_tax_roles(
    people: list[Entity], *, case_id: int | str
) -> tuple[list[Entity], list[Entity]] | None:
    """Return recorded heads and spouses, or None for a Case without roles.

    A household can contain several heads. Its person facts record roles
    but do not identify which dependents belong to which return.
    """
    roles = [person.fact(Concepts.TAX_UNIT_RELATION) for person in people]
    if not any(roles):
        return None
    heads, spouses = [], []
    for person, role in zip(people, roles, strict=True):
        if not role:
            raise RuntimeError(
                f"Case {case_id!r} supplies tax-unit roles for only some people "
                f"(missing role for {person.entity_id!r})."
            )
        name = str(role).strip().lower()
        if name in {"headofhousehold", "head"}:
            heads.append(person)
        elif name == "spouse":
            spouses.append(person)
        elif name not in {"child", "dependent"}:
            raise RuntimeError(f"Case {case_id!r} has unknown tax-unit role {role!r}.")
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
