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
SHORT = Concepts.SHORT_TERM_CAPITAL_GAINS
LONG = Concepts.LONG_TERM_CAPITAL_GAINS
DISTRIBUTIONS = Concepts.NON_SCHEDULE_D_CAPITAL_GAIN_DISTRIBUTIONS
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


def _case(head, spouse=None, *, relation="Spouse", child=None, separate=False):
    people = [_person("person-1", "HeadOfHousehold", 45, **{WAGES: 60_000, **head})]
    if spouse is not None:
        people.append(_person("person-2", relation, 44, **spouse))
    if child is not None:
        people.append(_person("person-3", "Child", 10, **child))
    return Case(
        case_id="joint-capital-netting",
        period="2026",
        facts={Concepts.MARRIED_FILING_SEPARATELY: True} if separate else {},
        entities=tuple(people),
        metadata={"state": "TX"},
    )


def _assert_follows(case: Case, expected: ScheduleD) -> None:
    """AGI and every preferential-rate amount read this one Schedule D."""
    projected = attach_axiom_tax_inputs_to_case(case)
    reader = reader_for_case(
        projected, US_TAX_ORACLE_PROGRAM_RULES, values=STATUTORY_SECA_VALUES
    )
    inputs = {
        record["name"]: record["value"]
        for record in projected.metadata["axiom_input_records"]
        if record["entity_id"] == "tax_unit"
    }
    assert reader.value(AGI_BEFORE_SOCIAL_SECURITY) - 60_000 == pytest.approx(
        expected.line_7a
    )
    assert reader.value("capital_gains_worksheet_line_9") == pytest.approx(
        expected.preferential
    )
    # The encoded 1(h) module takes lines 7 and 15 and nets them itself.
    assert inputs[f"{INPUTS_1H}short_term_capital_gains"] == expected.line_7
    assert inputs[f"{INPUTS_1H}long_term_capital_gains"] == expected.line_15
    # Pub. 596 Worksheet 1 line 5: line 7a, "If the amount on that line is a
    # loss, enter -0-".
    assert inputs[EITC_INVESTMENT_INCOME] == max(0, expected.line_16)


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
        (({DISTRIBUTIONS: 2_000}, {LONG: -5_000}), JOINT["distributions-against-a-loss"][2]),
        (({DISTRIBUTIONS: 2_000}, {LONG: -500}), ScheduleD(0, 1_500, 1_500, 1_500, 1_500)),
        (({DISTRIBUTIONS: 2_000}, {SHORT: -500}), ScheduleD(-500, 2_000, 1_500, 1_500, 1_500)),
        (({LONG: 10_000}, {LONG: -8_000}), JOINT["gain-and-smaller-loss"][2]),
    ],
)
def test_two_adults_the_bridge_prices_as_a_couple_share_one_schedule_d(
    pair, expected
) -> None:
    """With no spouse named and no roles recorded, the bridge pairs the two
    adults, but the Schedule D fold keeps their returns apart. So line 7a's
    distributions reach the rules beside the other adult's loss."""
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
            _case({LONG: -8_000}, separate=True),
            ScheduleD(0, -8_000, -8_000, -1_500, 0),
        ),
        (
            _case({DISTRIBUTIONS: 2_000, LONG: -5_000}, separate=True),
            ScheduleD(0, -3_000, -3_000, -1_500, 0),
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
        "head-of-household-with-a-childs-loss",
    ],
)
def test_a_return_with_one_filer_keeps_its_amount(case, expected) -> None:
    _assert_follows(case, expected)


_AMOUNT = st.integers(min_value=-20_000, max_value=20_000)
_GAINS = st.fixed_dictionaries(
    {},
    optional={
        SHORT: _AMOUNT,
        LONG: _AMOUNT,
        DISTRIBUTIONS: st.integers(min_value=0, max_value=20_000),
    },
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
        _case(head, spouse, relation=relation, child=child, separate=separate),
        _schedule_d(*filers, separate=separate),
    )


def test_engine_prices_only_the_couples_totals() -> None:
    """The first example in #764 through the real engine, worked by hand at the
    2026 amounts of Rev. Proc. 2025-32: AGI 60,000 + 2,000 = 62,000; the joint
    standard deduction of 32,200 leaves 29,800, of which 2,000 is under the
    98,900 zero-rate amount. Tax on the other 27,800: 10% of 24,800 + 12% of
    3,000 = 2,840.

    A second couple in Colorado has Social Security, childcare and two
    children, so every income test reads its AGI. Each mapped tax output is the
    same whether the spouses hold the gain and the loss apart or one holds
    both.
    """
    from test_axiom_tax_exempt_interest_engine import _pinned_engine

    binary, roots = _pinned_engine()
    agi = "adjusted_gross_income"
    taxable_income = "taxable_income"
    tax_before_credits = (
        "us:statutes/26/1/j#income_tax_main_rates",
        "us:statutes/26/1/h#capital_gains_tax",
    )

    def family(head, spouse):
        return Case(
            case_id="family",
            period="2026",
            metadata={
                "state": "CO",
                "scope": {"type": "census_state", "geoid": "08"},
            },
            facts={Concepts.CHILDCARE_EXPENSES: 4_000},
            entities=(
                _person(
                    "person-1",
                    "HeadOfHousehold",
                    66,
                    **{
                        WAGES: 14_000,
                        Concepts.SOCIAL_SECURITY_BENEFITS: 18_000,
                        **head,
                    },
                ),
                _person("person-2", "Spouse", 40, **{WAGES: 16_000, **spouse}),
                _person("person-3", "Child", 4),
                _person("person-4", "Child", 8),
            ),
        )

    mapped = {
        target
        for concept, mapping in mappings_by_concept().items()
        if concept.startswith("us:tax/")
        for targets in [mapping.target_for_engine("axiom") or ()]
        for target in ([targets] if isinstance(targets, str) else targets)
    }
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
        couple, apart, together = (
            runner.run_cases(
                [
                    attach_axiom_tax_itemization_choice_to_case(
                        attach_axiom_tax_inputs_to_case(case)
                    )
                    for case in (
                        _case({LONG: 10_000}, {LONG: -8_000}),
                        family({LONG: 10_000}, {LONG: -8_000}),
                        family({LONG: 2_000}, {}),
                    )
                ],
                sorted({agi, taxable_income, *tax_before_credits, *mapped}),
            )
        )

    for result in (couple, apart, together):
        assert not result.errors, result.errors
    assert couple.values[agi] == pytest.approx(62_000)
    assert couple.values[taxable_income] == pytest.approx(29_800)
    assert sum(couple.values[target] for target in tax_before_credits) == pytest.approx(
        2_840
    )
    assert apart.values == pytest.approx(together.values)
