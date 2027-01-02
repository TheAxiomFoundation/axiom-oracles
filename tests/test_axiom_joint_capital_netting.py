"""A joint return nets both spouses' capital gains and losses (#764).

Ground truth, verbatim:

- 26 USC 6013(d)(3): "if a joint return is made, the tax shall be computed on
  the aggregate income".
- 26 USC 1211(b): "losses from sales or exchanges of capital assets shall be
  allowed only to the extent of the gains from such sales or exchanges, plus
  (if such losses exceed such gains) the lower of-- (1) $3,000 ($1,500 in the
  case of a married individual filing a separate return), or (2) the excess
  of such losses over such gains."
- 26 CFR 1.1211-1(b)(6)(iii): "In the case of a joint return, the limitation
  under section 1211(b) and this paragraph, relating to the allowance of
  losses from sales or exchanges of capital assets, is to be computed and the
  net capital loss determined with respect to the combined taxable income and
  the combined capital gains and losses of the spouses."
- 26 USC 1222(11): "The term "net capital gain" means the excess of the net
  long-term capital gain for the taxable year over the net short-term capital
  loss for such year."

Schedule D (Form 1040) for 2026 works that out, one form per return:

     7  "Net short-term capital gain or (loss). Combine lines 1a through 6"
    13  "Capital gain distributions"
    15  "Net long-term capital gain or (loss). Combine lines 8a through 14"
    16  "Combine lines 7 and 15 and enter the result": "If line 16 is a gain,
        enter the amount from line 16 on Form 1040, 1040-SR, or 1040-NR, line
        7a"
    21  "If line 16 is a loss, enter here and on Form 1040, 1040-SR, or
        1040-NR, line 7a, the smaller of: The loss on line 16; or ($3,000), or
        if married filing separately, ($1,500)"

The preferential rates start from line 3 of the Qualified Dividends and Capital
Gain Tax Worksheet (2025 Form 1040 instructions): "Enter the smaller of line 15
or line 16 of Schedule D. If either line 15 or line 16 is blank or a loss, enter
-0-."

The bridge added each filer's net gain and deducted the filers' net losses only
up to the limit, so one spouse's loss above 3,000 never met the other's gain.
"""

from __future__ import annotations

from typing import NamedTuple

import pytest
from bridge_formula import STATUTORY_SECA_VALUES, reader_for_case
from hypothesis import given, settings
from hypothesis import strategies as st

from axiom_oracles.adapters.axiom.tax_projection import (
    US_TAX_ORACLE_PROGRAM_RULES,
    attach_axiom_tax_inputs_to_case,
    attach_axiom_tax_itemization_choice_to_case,
)
from axiom_oracles.cli import _build_runner
from axiom_oracles.comparison.mappings import mappings_by_concept
from axiom_oracles.core.case import Case, Concepts, Entity

PROPERTY_SETTINGS = settings(max_examples=300, deadline=None, derandomize=True)
WAGES = Concepts.YEARLY_EARNED_INCOME
# The head's other income, 72,000 of AGI. None of it is a capital gain, so none
# of it may raise the loss allowed or reach worksheet line 9.
OTHER_INCOME = {
    WAGES: 60_000,
    Concepts.INTEREST_INCOME: 1_000,
    Concepts.DIVIDEND_INCOME: 5_000,
    Concepts.QUALIFIED_DIVIDEND_INCOME: 3_000,
    Concepts.RENTAL_INCOME: 2_000,
    Concepts.PENSION_INCOME: 4_000,
}
SHORT = Concepts.SHORT_TERM_CAPITAL_GAINS
LONG = Concepts.LONG_TERM_CAPITAL_GAINS
DISTRIBUTIONS = Concepts.NON_SCHEDULE_D_CAPITAL_GAIN_DISTRIBUTIONS
SEPARATE = (Concepts.MARRIED_FILING_SEPARATELY,)
SPOUSE_ABSENT = Concepts.SPOUSE_ABSENT_LAST_SIX_MONTHS
# AGI before taxable Social Security: the last step that reads bridge rules only.
AGI_BEFORE_SOCIAL_SECURITY = (
    "adjusted_gross_income_determined_without_regard_to_"
    "sections_86_85_c_135_137_221_911_931_933"
)
INPUTS_1H = "us:statutes/26/1/h#input."
EITC_INVESTMENT_INCOME = (
    "us:tax/federal-income-tax#input.eitc_relevant_investment_income"
)


class ScheduleD(NamedTuple):
    line_7: float
    line_15: float
    line_16: float
    #: Form 1040 line 7a: line 16, or line 21 as a loss.
    line_7a: float
    #: Worksheet line 3, the gain taxed at the preferential rates.
    preferential: float


def _schedule_d(*filers: dict, separate: bool = False) -> ScheduleD:
    line_7 = sum(filer.get(SHORT, 0) for filer in filers)
    line_13 = sum(filer.get(DISTRIBUTIONS, 0) for filer in filers)
    line_15 = sum(filer.get(LONG, 0) for filer in filers) + line_13
    line_16 = line_7 + line_15
    line_21 = min(-line_16, 1_500 if separate else 3_000)
    return ScheduleD(
        line_7,
        line_15,
        line_16,
        line_16 if line_16 >= 0 else -line_21,
        min(line_15, line_16) if line_15 > 0 and line_16 > 0 else 0,
    )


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


def _case(
    head, spouse=None, *, relation="Spouse", child=None, facts=(), income=OTHER_INCOME
):
    people = [_person("person-1", "HeadOfHousehold", 45, **{**income, **head})]
    if spouse is not None:
        people.append(_person("person-2", relation, 44, **spouse))
    if child is not None:
        people.append(_person("person-3", "Child", 10, **child))
    return Case(
        case_id="joint-capital-netting",
        period="2026",
        facts=dict.fromkeys(facts, True),
        entities=tuple(people),
        metadata={"state": "TX"},
    )


def _assert_follows(case: Case, expected: ScheduleD) -> None:
    """AGI, the worksheet lines, the 1(h) inputs and the EITC's investment
    income all read this one Schedule D."""
    projected = attach_axiom_tax_inputs_to_case(case)
    reader = reader_for_case(
        projected, US_TAX_ORACLE_PROGRAM_RULES, values=STATUTORY_SECA_VALUES
    )
    inputs = {
        record["name"]: record["value"]
        for record in projected.metadata["axiom_input_records"]
        if record["entity_id"] == "tax_unit"
    }
    assert reader.value(AGI_BEFORE_SOCIAL_SECURITY) == pytest.approx(
        72_000 + expected.line_7a
    )
    # Form 8960 line 5a takes the same loss-limited Form 1040 amount.
    assert reader.value(
        "taxable_net_gain_from_dispositions_after_active_partnership_s_corporation_exception"
    ) == pytest.approx(expected.line_7a)
    # Schedule D Tax Worksheet line 9 is the gain; lines 10 and 13 add line
    # 3a's 3,000 and go on to the alternative minimum tax.
    line_9, line_10, line_13 = (
        reader.value(f"capital_gains_worksheet_line_{line}") for line in (9, 10, 13)
    )
    assert line_9 == pytest.approx(expected.preferential)
    assert line_10 == line_13 == pytest.approx(expected.preferential + 3_000)
    # The encoded 1(h) module takes lines 7 and 15 and nets them itself.
    assert inputs[f"{INPUTS_1H}short_term_capital_gains"] == expected.line_7
    assert inputs[f"{INPUTS_1H}long_term_capital_gains"] == expected.line_15
    # Pub. 596 Worksheet 1: interest, dividends and rent of 8,000, and line 7a,
    # "If the amount on that line is a loss, enter -0-".
    assert inputs[EITC_INVESTMENT_INCOME] == 8_000 + max(0, expected.line_16)


# Worked by hand from the form: lines 7, 15 and 16, then Form 1040 line 7a and
# worksheet line 3.
JOINT = {
    # The two examples in #764.
    "gain-and-smaller-loss": (
        {LONG: 10_000},
        {LONG: -8_000},
        ScheduleD(0, 2_000, 2_000, 2_000, 2_000),
    ),
    "distributions-against-a-loss": (
        {DISTRIBUTIONS: 2_000},
        {LONG: -5_000},
        ScheduleD(0, -3_000, -3_000, -3_000, 0),
    ),
    "gain-and-larger-loss": (
        {LONG: 10_000},
        {LONG: -14_000},
        ScheduleD(0, -4_000, -4_000, -3_000, 0),
    ),
    "gain-and-loss-under-the-limit-larger": (
        {LONG: 2_000},
        {LONG: -3_500},
        ScheduleD(0, -1_500, -1_500, -1_500, 0),
    ),
    "two-losses": (
        {LONG: -2_000},
        {LONG: -2_500},
        ScheduleD(0, -4_500, -4_500, -3_000, 0),
    ),
    "two-gains": (
        {LONG: 4_000},
        {LONG: 6_000},
        ScheduleD(0, 10_000, 10_000, 10_000, 10_000),
    ),
    # A short-term loss cuts the preferential gain; a long-term loss uses up a
    # short-term gain, which the ordinary rates tax.
    "long-term-gain-and-short-term-loss": (
        {LONG: 10_000},
        {SHORT: -8_000},
        ScheduleD(-8_000, 10_000, 2_000, 2_000, 2_000),
    ),
    "short-term-gain-and-long-term-loss": (
        {SHORT: 10_000},
        {LONG: -8_000},
        ScheduleD(10_000, -8_000, 2_000, 2_000, 0),
    ),
    # Each term nets across the spouses first: -6,000 + 1,000 and 9,000 - 7,000.
    "both-terms-on-both-spouses": (
        {SHORT: -6_000, LONG: 9_000},
        {SHORT: 1_000, LONG: -7_000},
        ScheduleD(-5_000, 2_000, -3_000, -3_000, 0),
    ),
}


@pytest.mark.parametrize("name", sorted(JOINT))
def test_spouses_share_one_schedule_d(name) -> None:
    head, spouse, expected = JOINT[name]
    assert _schedule_d(head, spouse) == expected
    _assert_follows(_case(head, spouse), expected)
    _assert_follows(_case(spouse, head), expected)


@pytest.mark.parametrize(
    ("pair", "expected"),
    [
        (({DISTRIBUTIONS: 2_000}, {LONG: -5_000}), ScheduleD(0, -3_000, -3_000, -3_000, 0)),
        (({DISTRIBUTIONS: 2_000}, {LONG: -500}), ScheduleD(0, 1_500, 1_500, 1_500, 1_500)),
        (({DISTRIBUTIONS: 2_000}, {SHORT: -500}), ScheduleD(-500, 2_000, 1_500, 1_500, 1_500)),
        (({DISTRIBUTIONS: 12_000}, {SHORT: -8_000}), ScheduleD(-8_000, 12_000, 4_000, 4_000, 4_000)),
        (
            ({DISTRIBUTIONS: 2_000}, {SHORT: 5_000, LONG: -1_000}),
            ScheduleD(5_000, 1_000, 6_000, 6_000, 1_000),
        ),
        (({LONG: 10_000}, {LONG: -8_000}), ScheduleD(0, 2_000, 2_000, 2_000, 2_000)),
    ],
)
def test_two_adults_the_bridge_prices_as_a_couple_share_one_schedule_d(
    pair, expected
) -> None:
    """With no spouse named and no roles recorded, the bridge pairs the two
    adults as a joint return, right or wrong, but the Schedule D fold keeps
    their returns apart. So line 7a's distributions reach the rules beside the
    other adult's loss."""
    assert _schedule_d(*pair) == expected
    _assert_follows(_case(*pair, relation="Other"), expected)


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        (_case({LONG: -8_000}), ScheduleD(0, -8_000, -8_000, -3_000, 0)),
        (
            _case({LONG: 10_000, SHORT: -8_000}),
            ScheduleD(-8_000, 10_000, 2_000, 2_000, 2_000),
        ),
        (
            _case({DISTRIBUTIONS: 2_000, LONG: -5_000}),
            ScheduleD(0, -3_000, -3_000, -3_000, 0),
        ),
        (
            _case({LONG: -8_000}, facts=SEPARATE),
            ScheduleD(0, -8_000, -8_000, -1_500, 0),
        ),
        (
            _case({DISTRIBUTIONS: 2_000, LONG: -5_000}, facts=SEPARATE),
            ScheduleD(0, -3_000, -3_000, -1_500, 0),
        ),
        # 26 USC 7703(b): with a child at home and the spouse gone for the last
        # six months, the filer isn't "considered as married". The bridge files
        # them as head of household, which line 21 gives $3,000.
        (
            _case({LONG: -8_000}, child={}, facts=(*SEPARATE, SPOUSE_ABSENT)),
            ScheduleD(0, -8_000, -8_000, -3_000, 0),
        ),
        # The child's loss is on the child's own return.
        (
            _case({LONG: 10_000}, child={LONG: -8_000}),
            ScheduleD(0, 10_000, 10_000, 10_000, 10_000),
        ),
    ],
    ids=[
        "single-loss",
        "single-long-against-short",
        "single-distributions-against-a-loss",
        "separate-loss",
        "separate-distributions-against-a-loss",
        "separate-but-head-of-household-loss",
        "head-of-household-with-a-childs-loss",
    ],
)
def test_a_return_with_one_filer_keeps_its_amount(case, expected) -> None:
    _assert_follows(case, expected)


_AMOUNT = st.integers(min_value=-20_000, max_value=20_000) | st.sampled_from(
    [-3_000, -1_500, -1, 1]
)
_DISTRIBUTIONS = st.integers(min_value=0, max_value=20_000)
# Distributions alone, Schedule D amounts alone, or both, so that one adult's
# line 7a often meets the other's gain or loss.
_GAINS = (
    st.fixed_dictionaries({DISTRIBUTIONS: _DISTRIBUTIONS})
    | st.fixed_dictionaries({SHORT: _AMOUNT, LONG: _AMOUNT})
    | st.fixed_dictionaries(
        {SHORT: _AMOUNT, LONG: _AMOUNT, DISTRIBUTIONS: _DISTRIBUTIONS}
    )
)


@PROPERTY_SETTINGS
@given(
    head=_GAINS,
    spouse=st.none() | _GAINS,
    relation=st.sampled_from(["Spouse", "Other"]),
    child=st.none() | _GAINS,
    separate=st.booleans(),
)
def test_property_every_return_follows_its_schedule_d(
    head, spouse, relation, child, separate
) -> None:
    separate = separate and spouse is None
    filers = [head] if spouse is None else [head, spouse]
    _assert_follows(
        _case(
            head,
            spouse,
            relation=relation,
            child=child,
            facts=SEPARATE if separate else (),
        ),
        _schedule_d(*filers, separate=separate),
    )


AGI = "adjusted_gross_income"
TAXABLE_INCOME = "taxable_income"
TAX_BEFORE_CREDITS = (
    "us:statutes/26/1/j#income_tax_main_rates",
    "us:statutes/26/1/h#capital_gains_tax",
)
AMT = "us:statutes/26/55#alternative_minimum_tax"
INCOME_TAX = "us:statutes/26/6401#income_tax"
TAXABLE_SOCIAL_SECURITY = (
    "us:statutes/26/86#social_security_benefits_included_in_gross_income"
)


def _engine_values(cases, outputs) -> list[dict]:
    from test_axiom_tax_exempt_interest_engine import _pinned_engine

    binary, roots = _pinned_engine()
    with pytest.MonkeyPatch.context() as env:
        env.setenv("AXIOM_RULESPEC_REPO_ROOTS", str(roots))
        env.delenv("AXIOM_RULESPEC_ROOT", raising=False)
        runner = _build_runner(
            "axiom",
            "api",
            None,
            None,
            (Concepts.FEDERAL_INCOME_TAX,),
            axiom_engine_binary=binary,
        )
        results = runner.run_cases(
            [
                attach_axiom_tax_itemization_choice_to_case(
                    attach_axiom_tax_inputs_to_case(case)
                )
                for case in cases
            ],
            sorted(outputs),
        )
    for result in results:
        assert not result.errors, result.errors
    return [result.values for result in results]


def test_engine_counts_a_dependents_distributions_before_long_term_losses() -> None:
    case = Case(
        case_id="dependent-distributions",
        period="2026",
        entities=(
            _person("parent", "HeadOfHousehold", 45, **{WAGES: 60_000}),
            _person(
                "child", "Child", 20, **{WAGES: 4_000, DISTRIBUTIONS: 2_000, LONG: -3_000}
            ),
        ),
        metadata={"state": "TX"},
    )
    [result] = _engine_values([case], {TAXABLE_INCOME, INCOME_TAX})
    # Single. The bridge still supplies the $500 other-dependent credit.
    assert result[TAXABLE_INCOME] == pytest.approx(60_000 - 16_100)
    assert result[INCOME_TAX] == pytest.approx(4_520)  # 1,240 + 12% of 31,500 - 500


def test_engine_qbid_nets_a_spouses_short_term_loss() -> None:
    deduction = "us:tax/oracle-bridge#qualified_business_income_deduction"
    [result] = _engine_values(
        [
            _case(
                {LONG: 10_000},
                {SHORT: -8_000},
                income={WAGES: 37_000, Concepts.SELF_EMPLOYMENT_INCOME: 9_000},
            )
        ],
        {deduction, TAXABLE_INCOME, INCOME_TAX},
    )
    assert result[deduction] == pytest.approx(1_672.83, abs=0.01)
    assert result[TAXABLE_INCOME] == pytest.approx(13_491.34, abs=0.01)
    assert result[INCOME_TAX] == pytest.approx(1_149.13, abs=0.01)


def test_engine_taxes_two_couples_by_the_forms() -> None:
    """Worked by hand, before the net investment income tax, which the program
    leaves out, at the 2026 joint amounts of Rev. Proc. 2025-32: standard
    deduction 32,200; 10% to 24,800, 12% to 100,800, then 22%; gains at 0% to
    98,900, 15% to 613,700, then 20%; the alternative minimum tax exemption
    gone above 1,280,400, and its 26% rate up to 244,500.

    The first example in #764, wages 60,000: AGI 62,000 and taxable income
    29,800, of which 2,000 is gain at 0%. Tax: 2,480 + 12% of 3,000 = 2,840.

    Two adults the bridge pairs, wages 200,000, distributions of 2,000,000 and
    a short-term loss of 500,000: AGI 1,700,000, gain 1,500,000, taxable income
    1,667,800, of which 167,800 is ordinary.
        ordinary: 11,600 + 22% of 67,000 = 26,340
        gain: 15% of 445,900 + 20% of 1,054,100 = 277,705
        before credits: 304,045
        minimum: 26% of 200,000 + 277,705 = 329,705, so 25,660 is added
    With the loss kept away from the distributions in worksheet line 9, the
    minimum tax would be zero.
    """
    couple, pair = _engine_values(
        [
            _case({LONG: 10_000}, {LONG: -8_000}, income={WAGES: 60_000}),
            _case(
                {DISTRIBUTIONS: 2_000_000},
                {SHORT: -500_000},
                relation="Other",
                income={WAGES: 200_000},
            ),
        ],
        {AGI, TAXABLE_INCOME, *TAX_BEFORE_CREDITS, AMT, INCOME_TAX},
    )

    def amounts(values):
        before_credits = sum(values[target] for target in TAX_BEFORE_CREDITS)
        return (
            values[AGI],
            values[TAXABLE_INCOME],
            before_credits,
            values[AMT],
            values[INCOME_TAX],
        )

    assert amounts(couple) == pytest.approx((62_000, 29_800, 2_840, 0, 2_840))
    assert amounts(pair) == pytest.approx(
        (1_700_000, 1_667_800, 304_045, 25_660, 329_705)
    )


def test_engine_gives_a_couple_the_same_tax_whoever_has_the_loss() -> None:
    """A long-term gain of 10,000 and a short-term loss of 8,000, held apart or
    by one spouse, on three Colorado couples: one with the earned income
    credit, one with taxable Social Security and childcare, one that itemizes.
    Every mapped tax output is the same. Both spouses have wages, because the
    bridge's estimate of Colorado withholding, which feeds the itemized state
    tax, allows a standard deduction for each filer with income of their own.
    """

    def family(case_id, ages, head, spouse, facts, gains):
        children = [_person(f"child-{age}", "Child", age) for age in (4, 8)]
        return Case(
            case_id=case_id,
            period="2026",
            metadata={"state": "CO", "scope": {"type": "census_state", "geoid": "08"}},
            facts=facts,
            entities=(
                _person("person-1", "HeadOfHousehold", ages[0], **head, **gains[0]),
                _person("person-2", "Spouse", ages[1], **spouse, **gains[1]),
                *children,
            ),
        )

    families = {
        "earned income credit": ((40, 39), {WAGES: 14_000}, {WAGES: 16_000}, {}),
        "childcare": (
            (66, 40),
            {WAGES: 40_000, Concepts.SOCIAL_SECURITY_BENEFITS: 18_000},
            {WAGES: 45_000},
            {Concepts.CHILDCARE_EXPENSES: 4_000},
        ),
        "itemizing": (
            (50, 48),
            {WAGES: 150_000},
            {WAGES: 90_000},
            {
                Concepts.MORTGAGE_INTEREST_PAID: 30_000,
                Concepts.PROPERTY_TAX_PAID: 9_000,
            },
        ),
    }
    apart = ({LONG: 10_000}, {SHORT: -8_000})
    together = ({LONG: 10_000, SHORT: -8_000}, {})
    mapped = {
        target
        for concept, mapping in mappings_by_concept().items()
        if concept.startswith("us:tax/")
        for targets in [mapping.target_for_engine("axiom") or ()]
        for target in ([targets] if isinstance(targets, str) else targets)
    }
    values = _engine_values(
        [
            family(name, *facts, gains)
            for name, facts in families.items()
            for gains in (apart, together)
        ],
        {AGI, TAXABLE_SOCIAL_SECURITY, *mapped},
    )

    for name, one, other in zip(families, values[::2], values[1::2], strict=True):
        assert one == pytest.approx(other), name
    # Each of these is positive for at least one couple, so the comparison
    # covers it.
    tested = {name for row in values for name, value in row.items() if value > 0}
    assert {
        TAXABLE_SOCIAL_SECURITY,
        *TAX_BEFORE_CREDITS,
        "us:statutes/26/21#cdcc",
        "us:statutes/26/32#eitc",
        "us:tax/oracle-bridge#ctc_value",
        "us:tax/oracle-bridge#state_income_tax",
    } <= tested
