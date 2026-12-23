from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from math import isnan
from typing import Any

from ...core.case import Case, Concepts, Entity
from ...core.filing import recorded_tax_filers, separate_filing
from ...core.investment_income import (
    sum_dividends,
    sum_farm_rent,
    sum_non_schedule_d_capital_gain_distributions,
    sum_schedule_d_gains,
)


TAXSIM_MAX_YEAR = 2026

# TAXSIM-35 marital-status codes, as documented under "4. mstat" at
# https://taxsim.nber.org/taxsimtest/: 1 single or head of household
# (unmarried), 2 joint (married), 6 separate (married), 8 dependent taxpayer.
# TAXSIM itself assigns head of household from the dependent columns.
# Those are the only codes this adapter sends or accepts. The pinned 2.30.0
# Linux binary is looser: it embeds the message "Marital Status must be in
# range [1..7]" (it printed "Bad mstat" and STOP 4 when run on 4 and 7), and
# it ran an mstat 3 row with one child (fiitax 1341.04, exit 0). Whether TAXSIM-35's page still lists 3
# as an older head-of-household code could not be checked (the page was
# unreachable when this was written). policyengine-taxsim's emulator maps
# only 1 and 2 (config/variable_mappings.yaml), so a row outside the codes
# above could not reach both engines with one meaning.
TAXSIM_MSTAT_SINGLE = 1
TAXSIM_MSTAT_JOINT = 2
TAXSIM_MSTAT_SEPARATE = 6
TAXSIM_MSTAT_DEPENDENT = 8
_TAXSIM_MSTAT_CODES = frozenset(
    {
        TAXSIM_MSTAT_SINGLE,
        TAXSIM_MSTAT_JOINT,
        TAXSIM_MSTAT_SEPARATE,
        TAXSIM_MSTAT_DEPENDENT,
    }
)

# Secondary-taxpayer (spouse) input columns. On the pinned taxsimtest binary
# (policyengine-taxsim 2.30.0, taxsim_pins.json), a non-zero value in any of
# them on an mstat 1, 6 or 8 row stops the whole batch with STOP 1 ("Non-joint
# return with non-zero sage" or "Non-joint return with spousal income"). The
# binary writes those diagnostics to stdout, which policyengine-taxsim's
# TaxsimRunner redirects to a temporary file it deletes, raising only the
# stderr text "STOP 1".
_TAXSIM_SPOUSE_COLUMNS = ("sage", "swages", "ssemp", "sui", "sbusinc", "sprofinc")

_STATE_FIPS = {
    "AL": 1,
    "AK": 2,
    "AZ": 4,
    "AR": 5,
    "CA": 6,
    "CO": 8,
    "CT": 9,
    "DE": 10,
    "DC": 11,
    "FL": 12,
    "GA": 13,
    "HI": 15,
    "ID": 16,
    "IL": 17,
    "IN": 18,
    "IA": 19,
    "KS": 20,
    "KY": 21,
    "LA": 22,
    "ME": 23,
    "MD": 24,
    "MA": 25,
    "MI": 26,
    "MN": 27,
    "MS": 28,
    "MO": 29,
    "MT": 30,
    "NE": 31,
    "NV": 32,
    "NH": 33,
    "NJ": 34,
    "NM": 35,
    "NY": 36,
    "NC": 37,
    "ND": 38,
    "OH": 39,
    "OK": 40,
    "OR": 41,
    "PA": 42,
    "RI": 44,
    "SC": 45,
    "SD": 46,
    "TN": 47,
    "TX": 48,
    "UT": 49,
    "VT": 50,
    "VA": 51,
    "WA": 53,
    "WV": 54,
    "WI": 55,
    "WY": 56,
}

_TAXSIM_STATE_CODES = {
    "AL": 1,
    "AK": 2,
    "AZ": 3,
    "AR": 4,
    "CA": 5,
    "CO": 6,
    "CT": 7,
    "DE": 8,
    "DC": 9,
    "FL": 10,
    "GA": 11,
    "HI": 12,
    "ID": 13,
    "IL": 14,
    "IN": 15,
    "IA": 16,
    "KS": 17,
    "KY": 18,
    "LA": 19,
    "ME": 20,
    "MD": 21,
    "MA": 22,
    "MI": 23,
    "MN": 24,
    "MS": 25,
    "MO": 26,
    "MT": 27,
    "NE": 28,
    "NV": 29,
    "NH": 30,
    "NJ": 31,
    "NM": 32,
    "NY": 33,
    "NC": 34,
    "ND": 35,
    "OH": 36,
    "OK": 37,
    "OR": 38,
    "PA": 39,
    "RI": 40,
    "SC": 41,
    "SD": 42,
    "TN": 43,
    "TX": 44,
    "UT": 45,
    "VT": 46,
    "VA": 47,
    "WA": 48,
    "WV": 49,
    "WI": 50,
    "WY": 51,
}

_USPS_BY_FIPS = {fips: usps for usps, fips in _STATE_FIPS.items()}

_STATE_SCOPES = {
    "census_state",
    "census_county",
    "census_place",
    "census_tract",
    "census_block",
    "puma",
}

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

_ZERO_COLUMNS = (
    "nonprop",
    "transfers",
    "scorp",
)

# Default TAXSIM detail mode. idtl=2 returns the v10..v41 decomposition columns
# (AGI, standard deduction, taxable income, CTC, EITC, AMT, …) used for
# component-level comparisons.
DEFAULT_IDTL = 2

# Case metadata key listing filer income the TAXSIM row cannot carry, so
# residual triage can see what TAXSIM computed without.
TAXSIM_UNPROJECTED_INPUTS_METADATA_KEY = "taxsim_unprojected_inputs"


def attach_taxsim_inputs(cases: list[Case]) -> list[Case]:
    """Attach missing TAXSIM rows and diagnose dropped inputs on every case."""

    projected = []
    for index, case in enumerate(cases, start=1):
        metadata = dict(case.metadata)
        row = metadata.get("taxsim_input") or case.fact("taxsim_input")
        if row is None:
            row = taxsim_input_for_case(case, taxsimid=index)
        elif not isinstance(row, Mapping):
            raise RuntimeError(
                "Case metadata['taxsim_input'] must be a mapping of TAXSIM "
                "input columns to values."
            )
        unprojected = taxsim_unprojected_inputs_for_case(case)
        if unprojected:
            metadata[TAXSIM_UNPROJECTED_INPUTS_METADATA_KEY] = unprojected
        elif unprojected is not None:
            metadata.pop(TAXSIM_UNPROJECTED_INPUTS_METADATA_KEY, None)
        metadata["taxsim_input"] = row
        projected.append(replace(case, metadata=metadata))
    return projected


def taxsim_input_for_case(
    case: Case,
    *,
    taxsimid: int | str | None = None,
) -> dict[str, Any]:
    people = _people(case)
    if not people:
        raise RuntimeError("TAXSIM projection requires at least one person entity.")

    filing = separate_filing(case)
    head, spouse = recorded_tax_filers(
        people, case_id=case.case_id
    ) or _household_filers(people)
    if filing.married_filing_separately and spouse is not None:
        raise RuntimeError(
            f"Case {case.case_id!r} is a married-filing-separately return but "
            f"carries a spouse entity ({spouse.entity_id!r}); a separate "
            "return's Case holds the filer and dependents only."
        )
    if filing.married_filing_separately:
        # One spouse's separate return: the Case holds no spouse entity, so
        # every secondary-taxpayer column below is 0 and every household sum
        # covers the filer alone.
        mstat = TAXSIM_MSTAT_SEPARATE
    elif spouse is not None:
        mstat = TAXSIM_MSTAT_JOINT
    else:
        mstat = TAXSIM_MSTAT_SINGLE
    dependents = [
        person for person in people if person is not head and person is not spouse
    ]
    dependent_ages = [_age(dependent) for dependent in dependents]
    reported_dependent_ages = dependent_ages[:11]

    # Household-level inputs are summed across head + spouse for the columns
    # that TAXSIM models at the tax-unit level rather than per-spouse.
    earners = [head] + ([spouse] if spouse is not None else [])
    dividends = sum_dividends(earners)
    short_term_gains, long_term_gains = sum_schedule_d_gains(earners)
    # A dependent's gains and farm rent reach no column, but one that is not
    # finite stops this projection as it stops the other three.
    sum_schedule_d_gains(dependents)
    sum_farm_rent(dependents)

    row: dict[str, Any] = {
        "taxsimid": taxsimid if taxsimid is not None else case.case_id,
        "year": _year(case.period),
        "state": _taxsim_state_for_case(case),
        "mstat": mstat,
        "page": _age(head),
        "sage": _age(spouse) if spouse is not None else 0,
        "depx": len(dependents),
        "dep13": sum(age < 13 for age in dependent_ages),
        "dep17": sum(age < 17 for age in dependent_ages),
        "dep18": sum(age < 18 for age in dependent_ages),
        "pwages": _number(head.fact(Concepts.YEARLY_EARNED_INCOME, 0)),
        "swages": (
            _number(spouse.fact(Concepts.YEARLY_EARNED_INCOME, 0))
            if spouse is not None
            else 0
        ),
        "psemp": _number(head.fact(Concepts.SELF_EMPLOYMENT_INCOME, 0)),
        "ssemp": (
            _number(spouse.fact(Concepts.SELF_EMPLOYMENT_INCOME, 0))
            if spouse is not None
            else 0
        ),
        # TAXSIM's dividends column is "Dividend Income (qualified dividends
        # only for 2003 on)": Form 1040 line 3a. The rest of line 3b (the
        # non-qualified dividends) rides in otherprop, which TAXSIM-35 lists
        # as including "non-qualified dividends", so AGI stays whole.
        "dividends": dividends.qualified,
        # intrec is "Taxable Interest Received". TAXSIM-35 has no input for
        # tax-exempt interest (Form 1040 line 2a): its documentation says
        # "It is an error to include a variable not named above", and the
        # pinned binary stops on an unknown column (STOP 901). So
        # Concepts.TAX_EXEMPT_INTEREST_INCOME is deliberately left out of
        # intrec, otherprop, and nonprop, and TAXSIM computes as if line 2a
        # were 0; attach_taxsim_inputs records the dropped filer amount
        # under metadata["taxsim_unprojected_inputs"]
        # (docs/taxsim-oracle-playbook.md).
        "intrec": _sum_fact(earners, Concepts.INTEREST_INCOME),
        "stcg": short_term_gains,
        # ltcg is "Long Term Capital Gains or losses". Form 1040 line 7a
        # capital gain distributions reported without Schedule D are
        # long-term gains (26 USC 852(b)(3)(B)) and TAXSIM-35 has no column
        # of their own, so they ride here: AGI, the preferential rates, NIIT
        # and the EITC investment-income test all see them, as on the return.
        # The sum comes out the same whether or not the fold moved the
        # distributions onto Schedule D
        # (core/investment_income.with_schedule_d_fold).
        "ltcg": long_term_gains
        + sum_non_schedule_d_capital_gain_distributions(earners),
        "pensions": _sum_fact(earners, Concepts.PENSION_INCOME),
        # Rental/royalty income flows through TAXSIM's other-property
        # column; zero-filling it depressed TAXSIM AGI on every
        # rental-income unit relative to the axiom side. Schedule E line 40
        # farm rent joins it: taxsimtest lists "rent not eligible for QBI
        # deduction" under otherprop, while pbusinc/sbusinc are "Subject to
        # NIIT, SECA and Medicare additional Earnings Tax" and Form 4835
        # income is "Not Subject to Self-Employment Tax". So TAXSIM grants
        # farm rent no QBID, as with Part I rent
        # (docs/taxsim-oracle-playbook.md).
        "otherprop": _sum_fact(earners, Concepts.RENTAL_INCOME)
        + sum_farm_rent(earners)
        + dividends.non_qualified,
        "gssi": _sum_fact(earners, Concepts.SOCIAL_SECURITY_BENEFITS),
        "pui": _number(head.fact(Concepts.UNEMPLOYMENT_INSURANCE_INCOME, 0)),
        "sui": (
            _number(spouse.fact(Concepts.UNEMPLOYMENT_INSURANCE_INCOME, 0))
            if spouse is not None
            else 0
        ),
        "proptax": _number(case.fact(Concepts.PROPERTY_TAX_PAID, 0)),
        "mortgage": _number(case.fact(Concepts.MORTGAGE_INTEREST_PAID, 0)),
        "otheritem": _number(case.fact(Concepts.ITEMIZED_DEDUCTIONS_OTHER, 0)),
        "rentpaid": _number(case.fact(Concepts.RENT_PAID, 0)),
        "childcare": _number(case.fact(Concepts.CHILDCARE_EXPENSES, 0)),
        "idtl": DEFAULT_IDTL,
    }
    for index, age in enumerate(reported_dependent_ages, start=1):
        row[f"age{index}"] = age
    for column in _ZERO_COLUMNS:
        row.setdefault(column, 0)
    validate_taxsim_row(row, case_id=case.case_id)
    return row


def validate_taxsim_row(row: Mapping[str, Any], *, case_id: int | str) -> None:
    """Reject a TAXSIM input row that would abort the binary's whole batch.

    ``mstat`` must be one of the TAXSIM-35 codes this adapter accepts (1, 2,
    6, 8; see ``_TAXSIM_MSTAT_CODES`` for why 3 is refused although the pinned
    binary runs it). A
    missing ``mstat`` is rejected too: policyengine-taxsim's TaxsimRunner
    zero-fills absent columns while its emulator's input mapper defaults
    ``mstat`` to 1, so the two engines would read the row differently.

    Every row that is not a joint return (``mstat`` other than 2) must leave
    the secondary-taxpayer columns ``sage``, ``swages``, ``ssemp``, ``sui``,
    ``sbusinc`` and ``sprofinc`` at 0. A missing column, ``None`` or NaN
    counts as 0, which is what TaxsimRunner writes for them; so does an empty
    string, which the pinned binary accepts on a separate return.

    Raises ValueError naming ``case_id`` and the offending columns, so one bad
    row fails before the binary runs rather than as an anonymous STOP 1 for
    the whole batch.
    """

    raw_mstat = row.get("mstat")
    mstat = _mstat_code(raw_mstat)
    if mstat not in _TAXSIM_MSTAT_CODES:
        raise ValueError(
            f"Case {case_id!r}: TAXSIM mstat {raw_mstat!r} is not one of "
            f"the TAXSIM-35 codes this adapter accepts "
            f"{sorted(_TAXSIM_MSTAT_CODES)}."
        )
    if mstat == TAXSIM_MSTAT_JOINT:
        return
    offending = {
        column: row[column]
        for column in _TAXSIM_SPOUSE_COLUMNS
        if _spouse_column_value(row, column, case_id=case_id) != 0
    }
    if offending:
        listed = ", ".join(f"{column}={value!r}" for column, value in offending.items())
        raise ValueError(
            f"Case {case_id!r}: a TAXSIM row with mstat {mstat} (not a joint "
            f"return) must leave the secondary-taxpayer columns at 0, got "
            f"{listed}. TAXSIM aborts the whole batch on such a row."
        )


def _mstat_code(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not number.is_integer():
        return None
    return int(number)


def _spouse_column_value(
    row: Mapping[str, Any],
    column: str,
    *,
    case_id: int | str,
) -> float:
    value = row.get(column)
    if value is None or value == "":
        return 0.0
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(
            f"Case {case_id!r}: TAXSIM column {column} must be numeric, got {value!r}."
        ) from None
    return 0.0 if isnan(number) else number


def taxsim_unprojected_inputs_for_case(case: Case) -> dict[str, float] | None:
    """Head + spouse income the TAXSIM row has no column for.

    Only nonzero amounts are listed, keyed by Case income name, so a unit
    with nothing dropped carries no entry. Today that is tax-exempt interest
    alone (see the intrec comment in taxsim_input_for_case).
    None means person source facts are unavailable on a row-only Case;
    an empty dict means current filer facts give zero and supersede metadata.
    """

    people = _people(case)
    if not people:
        return None
    head, spouse = recorded_tax_filers(
        people, case_id=case.case_id
    ) or _household_filers(people)
    earners = [head] + ([spouse] if spouse is not None else [])
    tax_exempt_interest = _sum_fact(earners, Concepts.TAX_EXEMPT_INTEREST_INCOME)
    if not tax_exempt_interest:
        return {}
    return {"tax_exempt_interest_income": tax_exempt_interest}


def _sum_fact(people: list[Entity], concept: str) -> float:
    return sum(_number(person.fact(concept, 0)) for person in people)


def _people(case: Case) -> list[Entity]:
    return [
        entity
        for entity in case.entities
        if str(entity.kind).lower().replace("_", "-") == "person"
    ]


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
    return (
        str(entity.fact(Concepts.HOUSEHOLD_RELATION, ""))
        .strip()
        .lower()
        .replace(" ", "_")
        .replace("-", "_")
    )


def _age(entity: Entity) -> int:
    return int(_number(entity.fact(Concepts.PERSON_AGE, 0)))


def _number(value: Any) -> float:
    if value is None or value == "":
        return 0
    return float(value)


def _year(period: str) -> int:
    year = int(str(period).split("-", maxsplit=1)[0])
    if year > TAXSIM_MAX_YEAR:
        raise RuntimeError(
            "Among pinned TAXSIM executables that have been run, none accepts "
            f"tax years after {TAXSIM_MAX_YEAR}; got {year}. Each executable's "
            "range is in adapters/taxsim/taxsim_pins.json (the Linux build "
            "stops at 2024; the Windows law-year range is unknown)."
        )
    return year


def _taxsim_state_for_case(case: Case) -> int:
    scope = case.scope
    if scope is not None and scope.type in _STATE_SCOPES:
        return _taxsim_state_from_fips(int(scope.geoid[:2]))

    state_code = case.fact(Concepts.STATE_CODE)
    if state_code not in (None, ""):
        return _taxsim_state_from_usps_or_fips(state_code)
    state_fips = case.metadata.get("state_fips")
    if state_fips not in (None, ""):
        return _taxsim_state_from_fips(int(state_fips))
    for value in (
        case.metadata.get("state_code"),
        case.metadata.get("state"),
    ):
        if value not in (None, ""):
            return _taxsim_state_from_usps_or_fips(value)

    raise RuntimeError(
        "TAXSIM projection requires a state scope, state FIPS, or state code fact."
    )


def _taxsim_state_from_usps_or_fips(value: Any) -> int:
    if isinstance(value, int):
        return _taxsim_state_from_fips(value)
    text = str(value).strip().upper()
    if text.isdigit():
        return _taxsim_state_from_fips(int(text))
    if text in _STATE_FIPS:
        return _TAXSIM_STATE_CODES[text]
    raise RuntimeError(f"Unsupported TAXSIM state code: {value!r}")


def _taxsim_state_from_fips(value: int) -> int:
    usps = _USPS_BY_FIPS.get(value)
    if usps is None:
        raise RuntimeError(f"Unsupported state FIPS code: {value!r}")
    return _TAXSIM_STATE_CODES[usps]
