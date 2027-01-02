"""Dividends and Form 1040 line 7a on the Case: one household for every engine.

Ground truth, Form 1040 (2025) and its instructions (i1040gi.pdf, IRS
revision posted 2026-02-27, sha256 482e9c48...; f1040.pdf sha256 3d31c226...):

Form 1040 (2025), lines 3a-3b and 7a-7b:

    3a Qualified dividends . . . 3a        b Ordinary dividends . . . 3b
    7a Capital gain or (loss). Attach Schedule D if required . . . 7a
     b Check if: [ ] Schedule D not required [ ] Includes child's capital
       gain or (loss)

Instructions, "Line 3a, Qualified Dividends" (p. 25):

    Enter your total qualified dividends on line 3a. Qualified dividends are
    also included in the ordinary dividend total required to be shown on
    line 3b. Qualified dividends are eligible for a lower tax rate than other
    ordinary income. Generally, these dividends are shown in box 1b of
    Form(s) 1099-DIV.

Instructions, "Line 3b, Ordinary Dividends" (p. 26):

    Each payer should send you a Form 1099-DIV. Enter your total ordinary
    dividends on line 3b. This amount should be shown in box 1a of Form(s)
    1099-DIV.

Instructions, "Line 7a, Capital Gain or (Loss)" (pp. 31, 33):

    Exception 1. You don't have to file Form 8949 or Schedule D if you aren't
    deferring any capital gain by investing in a qualified opportunity fund
    and both of the following apply.
    1. You have no capital losses, and your only capital gains are capital
    gain distributions from Form(s) 1099-DIV, box 2a (or substitute
    statements); and
    2. None of the Form(s) 1099-DIV (or substitute statements) have an amount
    in box 2b (unrecaptured section 1250 gain), box 2c (section 1202 gain),
    or box 2d (collectibles (28%) gain).
    Exception 2. You must file Schedule D but generally don't have to file
    Form 8949 if Exception 1 doesn't apply, ... and your only capital gains
    and losses are:
    • Capital gain distributions; ...
    If Exception 1 applies, enter your total capital gain distributions (from
    box 2a of Form(s) 1099-DIV) on line 7a and check the box "Schedule D not
    required" on line 7b.

Where the lines flow:

- Social Security Benefits Worksheet, line 3 (p. 32): "Combine the amounts
  from Form 1040 or 1040-SR, lines 1z, 2b, 3b, 4b, 5b, 7a, and 8": line 3b and
  line 7a are total income; line 3a does not count again.
- Qualified Dividends and Capital Gain Tax Worksheet (p. 38): line 2 "Enter
  the amount from Form 1040 or 1040-SR, line 3a"; line 3 "Are you filing
  Schedule D? ... No. Enter the amount from Form 1040 or 1040-SR, line 7a."
- Pub. 596 (2025) Worksheet 1, Investment Income (p. 7): line 3 "Enter any
  amount from Form 1040 or 1040-SR, line 3b"; line 5 "Enter the amount from
  Form 1040 or 1040-SR, line 7a. If the amount on that line is a loss, enter
  -0-".
- Instructions for Form 8960 (2024), line 5a: combine "Form 1040 or 1040-SR,
  line 7, and Schedule 1 (Form 1040), line 4" (net investment income).
- 26 USC 852(b)(3)(B): "A capital gain dividend shall be treated by the
  shareholders as a gain from the sale or exchange of a capital asset held
  for more than 1 year."

So on the Case: DIVIDEND_INCOME is line 3b and includes QUALIFIED_DIVIDEND_INCOME
(line 3a); NON_SCHEDULE_D_CAPITAL_GAIN_DISTRIBUTIONS is line 7a on the
no-Schedule-D path, a long-term gain disjoint from the Schedule D concepts.

Invariants (property-tested, derandomized), for Cases that record tax-unit
roles or whose household relations name the head and spouse (the engines' own
fallbacks for picking filers when a Case does neither are older and differ):

1. Every engine projection sees the same filer line 3b, line 3a and line 7a,
   decoded from its own input representation (PolicyEngine person inputs,
   TAXSIM dividends/otherprop/ltcg, Tax-Calculator e00600/e00650/e01100, every
   Axiom bridge, 1(h) and 1411 input, the Axiom benefit mapping), including on
   Cases that violate line 3a <= line 3b or carry negative amounts.
2. In every view 0 <= qualified <= ordinary, and each person's three
   PolicyEngine dividend inputs are that person's line 3b, line 3a and the
   difference, read straight off the facts.
3. Raising a filer's capital gain distributions by d moves exactly the
   line 7a inputs, each by d, or exactly the Schedule D long-term inputs
   when the return files Schedule D.
4. Moving d from non-qualified to qualified at fixed line 3b moves only the
   qualified inputs (+d) and their non-qualified complements (-d); each
   engine's total going into AGI stays the same.
5. A dependent's dividends, line 7a and Schedule D amounts never reach the
   filers' TAXSIM row, Tax-Calculator row, or any Axiom tax-unit input.
6. The Schedule D fold (per return: the filers together, each dependent
   alone) conserves long-term gain plus line 7a, is idempotent, and leaves
   no return with both line 7a and Schedule D amounts. Every projection
   applies it itself: a Case and the same Case folded in advance reach each
   engine as identical inputs. A return is the head and spouse the Case
   records for one tax unit, as the producer folds each tax unit; a Case
   without recorded roles gives its return by household relation, and an
   adult it names as neither head nor spouse files alone. So one adult's
   Schedule D never moves another return's line 7a.
7. No benefit income list sums QUALIFIED_DIVIDEND_INCOME beside
   DIVIDEND_INCOME (that would count line 3a twice), and no module but the
   shared one combines the two facts.

Not modelled: Exception 1's second condition. Form 1099-DIV boxes 2b, 2c and
2d (unrecaptured section 1250 gain, section 1202 gain, collectibles gain)
have no Case concept, so a return is taken to meet it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from bridge_formula import reader_for_case
from hypothesis import given, settings
from hypothesis import strategies as st

from axiom_oracles.adapters.axiom.generic_inputs import attach_generic_inputs
from axiom_oracles.adapters.axiom.tax_projection import (
    US_TAX_ORACLE_BRIDGE_TARGET,
    US_TAX_ORACLE_PROGRAM_RULES,
    attach_axiom_tax_inputs_to_case,
)
from axiom_oracles.adapters.policyengine.runner import (
    PolicyEngineRunner,
    _person_income_inputs,
    _tax_unit_people,
)
from axiom_oracles.adapters.taxcalc.projection import taxcalc_input_for_case
from axiom_oracles.adapters.taxsim.projection import taxsim_input_for_case
from axiom_oracles.core.case import Case, Concepts, Entity
from axiom_oracles.core import investment_income
from axiom_oracles.core.investment_income import (
    Dividends,
    fold_capital_gain_distributions_into_schedule_d,
    fold_tax_unit_returns,
    normalized_investment_income_facts,
    person_dividends,
    person_non_schedule_d_capital_gain_distributions,
    sum_dividends,
    with_schedule_d_fold,
)
from axiom_oracles.populations.populace_us import _person_entity, _PersonRow

PROPERTY_SETTINGS = settings(max_examples=300, deadline=None, derandomize=True)
REPO_ROOT = Path(__file__).resolve().parents[1]
MAPPING_YAML = REPO_ROOT / "axiom_oracles" / "data" / "populace_input_mapping.yaml"

DIV = Concepts.DIVIDEND_INCOME
QDIV = Concepts.QUALIFIED_DIVIDEND_INCOME
CGD = Concepts.NON_SCHEDULE_D_CAPITAL_GAIN_DISTRIBUTIONS
STCG = Concepts.SHORT_TERM_CAPITAL_GAINS
LTCG = Concepts.LONG_TERM_CAPITAL_GAINS
RENT = Concepts.RENTAL_INCOME
BRIDGE = US_TAX_ORACLE_BRIDGE_TARGET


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


def _case(*people, case_id="investment-income"):
    return Case(
        case_id=case_id,
        period="2026",
        entities=tuple(people),
        metadata={"state": "CO"},
    )


# ---------------------------------------------------------------------------
# The shared semantics.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("facts", "expected"),
    [
        pytest.param({DIV: 5_000, QDIV: 3_000}, Dividends(5_000, 3_000), id="3a-in-3b"),
        pytest.param({DIV: 5_000}, Dividends(5_000, 0), id="ordinary-only"),
        # A qualified-only row is all-qualified ordinary dividends.
        pytest.param({QDIV: 2_000}, Dividends(2_000, 2_000), id="qualified-only"),
        # Line 3a above line 3b is impossible on a return; read as 3b = 3a.
        pytest.param({DIV: 100, QDIV: 250}, Dividends(250, 250), id="3a-above-3b"),
        pytest.param({DIV: -400, QDIV: -50}, Dividends(0, 0), id="negatives"),
        pytest.param({DIV: None, QDIV: ""}, Dividends(0, 0), id="blank"),
        pytest.param({}, Dividends(0, 0), id="absent"),
    ],
)
def test_person_dividends_reads_lines_3b_and_3a(facts, expected) -> None:
    assert person_dividends(facts) == expected
    assert person_dividends(Entity("p", "person", facts=facts)) == expected


def test_dividends_reject_non_finite_facts() -> None:
    with pytest.raises(ValueError, match="finite"):
        person_dividends({DIV: float("nan")})
    with pytest.raises(ValueError, match="finite"):
        person_non_schedule_d_capital_gain_distributions({CGD: float("inf")})


def test_line_7a_distributions_are_never_negative() -> None:
    assert person_non_schedule_d_capital_gain_distributions({CGD: 1_250}) == 1_250
    assert person_non_schedule_d_capital_gain_distributions({CGD: -10}) == 0
    assert person_non_schedule_d_capital_gain_distributions({}) == 0


def test_normalized_facts_keep_absent_facts_absent() -> None:
    assert normalized_investment_income_facts({RENT: 10}) == {RENT: 10}
    assert normalized_investment_income_facts({QDIV: 300, CGD: -5}) == {
        DIV: 300,
        QDIV: 300,
        CGD: 0,
    }


@pytest.mark.parametrize(
    ("members", "folded", "expected"),
    [
        pytest.param(
            [{CGD: 2_000}],
            0,
            [{CGD: 2_000}],
            id="exception-1-holds",
        ),
        pytest.param(
            [{CGD: 2_000, LTCG: 5_000}],
            1,
            [{LTCG: 7_000}],
            id="schedule-d-required",
        ),
        pytest.param(
            [{CGD: 2_000, STCG: -1_000}],
            1,
            [{STCG: -1_000, LTCG: 2_000}],
            id="a-capital-loss-requires-schedule-d",
        ),
        # A joint return files one Schedule D: the spouse's gain moves the
        # head's distributions onto it.
        pytest.param(
            [{CGD: 2_000}, {LTCG: 500}],
            1,
            [{LTCG: 2_000}, {LTCG: 500}],
            id="joint-return",
        ),
        # Zero-valued Schedule D facts are not Schedule D amounts.
        pytest.param(
            [{CGD: 2_000, LTCG: 0, STCG: 0}],
            0,
            [{CGD: 2_000, LTCG: 0, STCG: 0}],
            id="zero-schedule-d-facts",
        ),
    ],
)
def test_fold_applies_form_1040_line_7_exception_1(members, folded, expected) -> None:
    # The fold changes the facts it is given; pytest shares the parameters.
    members = [dict(member) for member in members]
    assert fold_capital_gain_distributions_into_schedule_d(members) == folded
    assert members == expected


def test_a_dependents_schedule_d_does_not_move_the_filers_line_7a() -> None:
    # Schedule D is per return: the child's capital loss is on the child's.
    filers = [{CGD: 2_000}, {CGD: 100}]
    child = {CGD: 300, STCG: -400}
    assert fold_tax_unit_returns(filers, [child]) == 1
    assert filers == [{CGD: 2_000}, {CGD: 100}]
    assert child == {STCG: -400, LTCG: 300}


def test_each_dependent_files_alone() -> None:
    # One child's Schedule D gain never moves the other child's line 7a.
    children = [{CGD: 300}, {LTCG: 400}]
    assert fold_tax_unit_returns([{CGD: 2_000}], children) == 0
    assert children == [{CGD: 300}, {LTCG: 400}]


@pytest.mark.parametrize("loss", [1_000, 2_000, 3_000])
def test_producer_preserves_distributions_for_dependent_gross_income(loss) -> None:
    child = {CGD: 2_000, LTCG: -loss, Concepts.YEARLY_EARNED_INCOME: 4_000}
    assert fold_tax_unit_returns([{}], [child]) == 1
    assert CGD not in child
    assert child[LTCG] == 2_000 - loss
    assert child[Concepts.SCHEDULE_D_CAPITAL_GAIN_DISTRIBUTIONS] == 2_000
    assert investment_income.person_capital_gains_for_gross_income(child) == 2_000
    case = _case(
        _person(
            "parent", "HeadOfHousehold", 45, **{Concepts.YEARLY_EARNED_INCOME: 60_000}
        ),
        _person("child", "Child", 20, **child),
    )
    records = _axiom_records(case)
    assert records["tax_unit", "us:statutes/26/1401#input.filing_status"] == 0
    assert taxcalc_input_for_case(case)["MARS"] == 1


def test_with_schedule_d_fold_keeps_entities_it_does_not_change() -> None:
    head = _person("person-1", "HeadOfHousehold", 40, **{CGD: 2_000})
    child = _person("person-2", "Child", 9, **{CGD: 300})
    assert with_schedule_d_fold([head, child], [head, None]) == [head, child]
    assert with_schedule_d_fold([head, child], [head, None])[0] is head

    spouse = _person("person-3", "Spouse", 41, **{LTCG: -5_000})
    folded = with_schedule_d_fold([head, spouse, child], [head, spouse])
    assert [person.entity_id for person in folded] == [
        "person-1",
        "person-3",
        "person-2",
    ]
    assert folded[0].facts[LTCG] == 2_000 and CGD not in folded[0].facts
    assert folded[2].facts[CGD] == 300
    # The fold leaves the input entities as they were.
    assert head.facts[CGD] == 2_000 and LTCG not in head.facts


def test_with_schedule_d_fold_folds_each_return_on_its_own() -> None:
    parent = _person("parent", "HeadOfHousehold", 50, **{CGD: 2_000})
    partner = _person("partner", "Spouse", 49, **{LTCG: 500})
    son = _person("son", "Other", 22, **{CGD: 700})
    lodger = _person("lodger", "Other", 60, **{STCG: -400, CGD: 100})
    people = [son, parent, lodger, partner]

    folded = with_schedule_d_fold(people, [parent, partner], (son, None))
    by_id = {person.entity_id: person.facts for person in folded}
    assert [person.entity_id for person in folded] == [p.entity_id for p in people]
    assert (by_id["parent"][LTCG], by_id["partner"][LTCG]) == (2_000, 500)
    assert CGD not in by_id["parent"]
    assert by_id["son"][CGD] == 700 and LTCG not in by_id["son"]
    # Named on no return, so the lodger files alone.
    assert by_id["lodger"][LTCG] == 100 and CGD not in by_id["lodger"]


# ---------------------------------------------------------------------------
# Decoders: each engine's input representation back to the Form 1040 lines.
# ---------------------------------------------------------------------------


def _relation(entity):
    return entity.fact(Concepts.HOUSEHOLD_RELATION)


def _filers(case):
    return [
        person
        for person in case.entities
        if _relation(person) in {"HeadOfHousehold", "Spouse"}
    ]


def _dependents(case):
    return [person for person in case.entities if person not in _filers(case)]


def _number(person, concept):
    value = person.fact(concept, 0)
    return float(value) if value not in (None, "") else 0.0


def _return_lines(people):
    """Form 1040 lines for the people on one return, read straight off the
    facts: an independent statement of the normalization and of line 7's
    Exception 1 that the module docstring quotes."""
    qualified = sum(max(0.0, _number(p, QDIV)) for p in people)
    ordinary = sum(max(0.0, _number(p, DIV), _number(p, QDIV)) for p in people)
    distributions = sum(max(0.0, _number(p, CGD)) for p in people)
    files_schedule_d = any(_number(p, STCG) or _number(p, LTCG) for p in people)
    return {
        "ordinary": ordinary,
        "qualified": qualified,
        "non_qualified": ordinary - qualified,
        # With any Schedule D amount Exception 1 fails: the distributions
        # are Schedule D long-term gain, not a line 7a entry of their own.
        "line_7a": 0.0 if files_schedule_d else distributions,
        "schedule_d_long_term": sum(_number(p, LTCG) for p in people)
        + (distributions if files_schedule_d else 0.0),
    }


def _policyengine_rows(case):
    """Person inputs exactly as the runner's three input paths build them."""
    return {
        person.entity_id: _person_income_inputs(person)
        for person in _tax_unit_people(case)
    }


def _policyengine_view(case, people):
    rows = _policyengine_rows(case)
    inputs = [rows[person.entity_id] for person in people]
    return {
        "ordinary": sum(row["dividend_income"] for row in inputs),
        "qualified": sum(row["qualified_dividend_income"] for row in inputs),
        "non_qualified": sum(row["non_qualified_dividend_income"] for row in inputs),
        "line_7a": sum(row["non_sch_d_capital_gains"] for row in inputs),
        "schedule_d_long_term": sum(row["long_term_capital_gains"] for row in inputs),
    }


def _taxsim_view(case):
    row = taxsim_input_for_case(case)
    rental = sum(_number(p, RENT) for p in _filers(case))
    return {
        "ordinary": row["dividends"] + (row["otherprop"] - rental),
        "qualified": row["dividends"],
        "non_qualified": row["otherprop"] - rental,
        # TAXSIM has one long-term column for both paths.
        "long_term_and_7a": row["ltcg"],
    }


def _taxcalc_view(case):
    row = taxcalc_input_for_case(case)
    return {
        "ordinary": row["e00600"],
        "qualified": row["e00650"],
        "non_qualified": row["e00600"] - row["e00650"],
        "line_7a": row["e01100"],
        "schedule_d_long_term": row["p23250"],
    }


def _axiom_records(case):
    projected = attach_axiom_tax_inputs_to_case(case)
    return {
        (record["entity_id"], record["name"]): record["value"]
        for record in projected.metadata["axiom_input_records"]
    }


def _axiom_filer_view(case):
    records = _axiom_records(case)
    return {
        "ordinary": records[("tax_unit", f"{BRIDGE}#input.filer_dividend_income")],
        "line_7a": records[("tax_unit", f"{BRIDGE}#input.non_sch_d_capital_gains")],
        "schedule_d_long_term": records[
            ("tax_unit", f"{BRIDGE}#input.filer_long_term_capital_gains")
        ],
    }


# ---------------------------------------------------------------------------
# A worked household through every projection.
# ---------------------------------------------------------------------------

WORKED = _case(
    _person(
        "person-1",
        "HeadOfHousehold",
        40,
        **{
            Concepts.YEARLY_EARNED_INCOME: 60_000,
            DIV: 5_000,
            QDIV: 3_000,
            CGD: 2_000,
            RENT: 1_000,
        },
    ),
    # The child's dividends are the child's, not the filer's (no Form 8814).
    _person("person-2", "Child", 10, **{DIV: 700, QDIV: 700, CGD: 300}),
)


def test_worked_household_policyengine_inputs() -> None:
    head = _person_income_inputs(WORKED.entities[0])
    assert head["dividend_income"] == 5_000
    assert head["qualified_dividend_income"] == 3_000
    assert head["non_qualified_dividend_income"] == 2_000
    assert head["non_sch_d_capital_gains"] == 2_000
    situation = PolicyEngineRunner()._build_situation_from_case(WORKED)
    person = situation["people"]["person-1"]
    assert person["dividend_income"] == {2026: 5_000}
    assert person["non_qualified_dividend_income"] == {2026: 2_000}
    assert person["non_sch_d_capital_gains"] == {2026: 2_000}


def test_worked_household_taxsim_row() -> None:
    row = taxsim_input_for_case(WORKED)
    assert row["dividends"] == 3_000  # line 3a
    assert row["otherprop"] == 1_000 + 2_000  # rent + non-qualified
    assert row["ltcg"] == 2_000  # line 7a, long-term (852(b)(3)(B))
    assert row["stcg"] == 0


def test_worked_household_taxcalc_row() -> None:
    row = taxcalc_input_for_case(WORKED)
    assert row["e00600"] == 5_000
    assert row["e00650"] == 3_000
    assert row["e01100"] == 2_000
    assert row["p23250"] == 0


def test_worked_household_axiom_inputs() -> None:
    records = _axiom_records(WORKED)
    assert records[("tax_unit", f"{BRIDGE}#input.filer_dividend_income")] == 5_000
    # Line 7a is the filers': the child's 300 is on the child's own return,
    # in AGI and in the 1(h) base alike.
    assert records[("tax_unit", f"{BRIDGE}#input.non_sch_d_capital_gains")] == 2_000
    assert (
        records[("tax_unit", "us:statutes/26/1/h#input.long_term_capital_gains")]
        == 2_000
    )
    # So is line 3a: the child's 700 is on no 1(h) input either.
    assert (
        records[
            ("tax_unit", f"{BRIDGE}#input.capital_gains_tax_qualified_dividend_income")
        ]
        == 3_000
    )
    assert (
        records[("tax_unit", "us:statutes/26/1/h#input.qualified_dividend_income")]
        == 3_000
    )
    assert records[("person-1", f"{BRIDGE}#input.person_dividend_income")] == 5_000
    assert (
        records[("person-1", f"{BRIDGE}#input.person_non_sch_d_capital_gains")] == 2_000
    )
    assert (
        records[("person-2", f"{BRIDGE}#input.person_non_sch_d_capital_gains")] == 300
    )
    # Pub. 596 Worksheet 1: line 3 (3b) 5,000 + line 5 (7a) 2,000 + passive
    # rent 1,000; the child's amounts are not the filer's.
    assert (
        records[
            (
                "tax_unit",
                "us:tax/federal-income-tax#input.eitc_relevant_investment_income",
            )
        ]
        == 8_000
    )


def test_axiom_bridge_takes_line_7a_as_an_input_wherever_gains_flow() -> None:
    formulas = {
        rule["name"]: rule["versions"][0]["formula"]
        for rule in US_TAX_ORACLE_PROGRAM_RULES
        if "versions" in rule
    }
    # An input now, not the old generated rule with formula "0".
    assert "non_sch_d_capital_gains" not in formulas
    # AGI (26 USC 61): the filers' line 7a, beside the Schedule D leaf.
    assert (
        "+ non_sch_d_capital_gains_for_agi "
        in formulas["gross_income_before_social_security_benefits"]
    )
    assert (
        "person_non_sch_d_capital_gains" in formulas["non_sch_d_capital_gains_for_agi"]
    )
    assert (
        "filer_adjusted_earnings_of_tax_unit"
        in formulas["non_sch_d_capital_gains_for_agi"]
    )
    # 199A(a)(2) net capital gain and the 1411 net gain (Form 8960 line 5a).
    # The 1(h) input above already includes line 7a.
    assert formulas["adjusted_net_capital_gain_for_qbid"] == "net_capital_gain"
    assert (
        "non_sch_d_capital_gains"
        in formulas[
            "taxable_net_gain_from_dispositions_after_active_partnership_s_corporation_exception"
        ]
    )
    # 1211(b): a loss is deductible against line 7a too.
    assert "non_sch_d_capital_gains_for_agi" in formulas["limited_capital_loss"]
    # The worksheet lines already read it. Line 9 nets line 7a with the
    # Schedule D amounts, as Schedule D line 13 does. PolicyEngine-US
    # 1.764.6's dwks09 instead drops the Schedule D term whenever line 7a is
    # positive; that counts line 7a the same on every return the fold leaves,
    # which never has both. Qualified dividends are on line 10, not line 9.
    for line in ("capital_gains_worksheet_line_9", "capital_gains_worksheet_line_10"):
        assert "non_sch_d_capital_gains" in formulas[line]
    assert formulas["capital_gains_worksheet_line_9"] == (
        "max(0, max(0, non_sch_d_capital_gains + min("
        "capital_gains_tax_long_term_capital_gains, net_capital_gains)) "
        "- min(0, investment_income_form_4952))"
    )
    assert "person_non_sch_d_capital_gains" in formulas["person_agi_for_co_withholding"]


def _worksheet_lines(case):
    reader = reader_for_case(
        attach_axiom_tax_inputs_to_case(case), US_TAX_ORACLE_PROGRAM_RULES
    )
    return tuple(
        reader.value(f"capital_gains_worksheet_line_{line}") for line in (9, 10)
    )


def test_worksheet_lines_9_and_10_read_the_return_alone() -> None:
    # Line 9 is the filers' long-term gain, here line 7a's 2,000; line 10
    # adds the 3,000 of line 3a. The child's 700 and 300 are in neither.
    assert _worksheet_lines(WORKED) == (2_000, 5_000)
    # Nor is a dependent's Schedule D gain or loss.
    head = WORKED.entities[0]
    for amount in (1_000, -1_000):
        child = _person("person-2", "Child", 10, **{LTCG: amount})
        assert _worksheet_lines(_case(head, child)) == (2_000, 5_000)


@pytest.mark.parametrize(
    ("short_term", "long_term", "line_9"),
    [(5_000, 0, 0), (5_000, 1_000, 1_000), (-400, 1_000, 600), (5_000, -1_000, 0)],
)
def test_worksheet_line_9_leaves_out_qualified_dividends(
    short_term, long_term, line_9
) -> None:
    # Line 7 is the smaller of the net long-term gain and the net gain, and
    # line 9 is line 7 less line 8 (zero here). Line 10 adds line 3a's 3,000,
    # so counting it in line 9 too would tax a short-term gain as long-term.
    facts = {DIV: 3_000, QDIV: 3_000, STCG: short_term, LTCG: long_term}
    case = _case(_person("person-1", "HeadOfHousehold", 45, **facts))
    assert _worksheet_lines(case) == (line_9, line_9 + 3_000)


def test_worksheet_line_9_keeps_a_gain_beside_another_adults_line_7a() -> None:
    """A Case that names no spouse and records no roles: the bridge pairs the
    two adults, whose returns the fold keeps apart. Line 9 is 2,000 of line
    7a + the 1,000 of long-term gain = 3,000. Taking line 7a in place of the
    Schedule D term, as PolicyEngine-US 1.764.6's dwks09 does, would give
    2,000 and leave line 9 1,000 short of the 1(h) long-term gain input."""
    case = _case(
        WORKED.entities[0], _person("person-2", "Other", 38, **{LTCG: 1_000})
    )
    assert _worksheet_lines(case) == (3_000, 6_000)
    records = _axiom_records(case)
    assert (
        records[("tax_unit", "us:statutes/26/1/h#input.long_term_capital_gains")]
        == 3_000
    )


@pytest.fixture(scope="module")
def benefit_program(tmp_path_factory) -> Path:
    """A compiled program with one slot the mapping fills from the income
    lists: `snap_gross_monthly_income` (earned income, benefits, rent,
    dividends and interest, summed over people, monthly)."""
    return _benefit_program(
        tmp_path_factory.mktemp("benefit"), "snap_gross_monthly_income"
    )


def _benefit_program(folder: Path, slot: str) -> Path:
    compiled = {
        "program": {
            "derived": [
                {
                    "name": "gross_income_test",
                    "entity": "Household",
                    "expr": {
                        "kind": "add",
                        "items": [
                            {
                                "kind": "input",
                                "name": f"us:test/benefit#input.{slot}",
                            }
                        ],
                    },
                }
            ]
        }
    }
    path = folder / "benefit.compiled.json"
    path.write_text(json.dumps(compiled))
    return path


def _benefit_gross_monthly_income(
    case, compiled_path, slot="snap_gross_monthly_income"
) -> float:
    [projected] = attach_generic_inputs([case], compiled_program_path=compiled_path)
    [record] = [
        item
        for item in projected.metadata["axiom_input_records"]
        if item["name"].endswith(f"#input.{slot}")
    ]
    return float(record["value"]["value"])


def test_worked_household_benefit_mapping_reads_line_3b_once(benefit_program) -> None:
    # Earned 60,000 + rent 1,000 + line 3b (5,000 + the child's 700), counted
    # once (not 5,000 + 3,000 + 700 + 700), monthly.
    assert _benefit_gross_monthly_income(WORKED, benefit_program) == pytest.approx(
        66_700 / 12, abs=0.01
    )


def test_arizona_unearned_income_reads_line_3b_once(tmp_path) -> None:
    # Arizona's nutrition assistance slot: rent 1,000 + line 3b (5,000 + the
    # child's 700), monthly; line 3a is not added again.
    slot = "countable_monthly_unearned_income"
    assert _benefit_gross_monthly_income(
        WORKED, _benefit_program(tmp_path, slot), slot
    ) == pytest.approx(6_700 / 12, abs=0.01)


def test_benefit_mapping_reads_a_qualified_only_row_as_line_3b(benefit_program) -> None:
    # Line 3a without line 3b is still dividends: every tax projection reads
    # it as 3b = 3a, so the benefit mapping must too.
    case = _case(_person("person-1", "HeadOfHousehold", 40, **{QDIV: 1_200}))
    assert _benefit_gross_monthly_income(case, benefit_program) == pytest.approx(100)
    assert _person_income_inputs(case.entities[0])["dividend_income"] == 1_200


# A joint return with a capital loss: Exception 1 fails, so both spouses'
# distributions are Schedule D long-term gain and net against the loss. The
# child's distributions stay on the child's own line 7a.
MIXED = _case(
    _person(
        "person-1",
        "HeadOfHousehold",
        44,
        **{Concepts.YEARLY_EARNED_INCOME: 50_000, CGD: 2_000, LTCG: -5_000},
    ),
    _person("person-2", "Spouse", 42, **{CGD: 500}),
    _person("person-3", "Child", 11, **{CGD: 300}),
)


def test_mixed_return_nets_distributions_on_schedule_d_in_every_engine() -> None:
    taxsim = taxsim_input_for_case(MIXED)
    assert taxsim["ltcg"] == -2_500  # -5,000 + 2,000 + 500

    taxcalc = taxcalc_input_for_case(MIXED)
    assert taxcalc["p23250"] == -2_500
    assert taxcalc["e01100"] == 0

    situation = PolicyEngineRunner()._build_situation_from_case(MIXED)["people"]
    assert situation["person-1"]["long_term_capital_gains"] == {2026: -3_000}
    assert situation["person-1"]["non_sch_d_capital_gains"] == {2026: 0}
    assert situation["person-2"]["long_term_capital_gains"] == {2026: 500}
    assert situation["person-2"]["non_sch_d_capital_gains"] == {2026: 0}
    assert situation["person-3"]["non_sch_d_capital_gains"] == {2026: 300}
    household = PolicyEngineRunner()._build_household_calculator_input_from_case(MIXED)
    assert [person["long_term_capital_gains"] for person in household["people"]] == [
        -3_000,
        500,
        0,
    ]

    records = _axiom_records(MIXED)
    assert (
        records[("tax_unit", f"{BRIDGE}#input.filer_long_term_capital_gains")] == -2_500
    )
    # The filers' distributions are on Schedule D; the child's 300 is not
    # the filers' line 7a.
    assert records[("tax_unit", f"{BRIDGE}#input.non_sch_d_capital_gains")] == 0
    assert (
        records[("person-1", f"{BRIDGE}#input.person_long_term_capital_gains")]
        == -3_000
    )
    assert records[("person-1", f"{BRIDGE}#input.person_non_sch_d_capital_gains")] == 0
    # Worksheet 1 line 5: the return's line 7a is a loss, enter -0-.
    assert (
        records[
            (
                "tax_unit",
                "us:tax/federal-income-tax#input.eitc_relevant_investment_income",
            )
        ]
        == 0
    )


def test_policyengine_dataset_rows_fold_schedule_d() -> None:
    """The batch path builds its person rows itself, so it needs the fold as
    much as the situation and the household calculator do."""
    rows = PolicyEngineRunner()._policyengine_dataset_rows([MIXED], [])[0]
    assert [
        (row["long_term_capital_gains"], row["non_sch_d_capital_gains"]) for row in rows
    ] == [(-3_000, 0), (500, 0), (0, 300)]


@pytest.mark.parametrize(("line_7a", "qualifies"), [(2_000, True), (4_000, False)])
def test_line_7a_is_a_dependents_gross_income(line_7a, qualifies) -> None:
    """26 USC 152(d)(1)(B): a 20-year-old whose gross income reaches the
    exemption amount (5,300 for 2026) does not make the parent a head of
    household. Wages of 3,000 stay below it, so line 7a decides."""
    case = _case(
        _person(
            "person-1", "HeadOfHousehold", 45, **{Concepts.YEARLY_EARNED_INCOME: 40_000}
        ),
        _person(
            "person-2",
            "Dependent",
            20,
            **{Concepts.YEARLY_EARNED_INCOME: 3_000, CGD: line_7a},
        ),
    )
    # Tax-Calculator's MARS: 4 head of household, 1 single.
    assert taxcalc_input_for_case(case)["MARS"] == (4 if qualifies else 1)
    # The Axiom filing status: 3 head of household, 0 single.
    status = _axiom_records(case)[
        ("tax_unit", "us:statutes/26/1401#input.filing_status")
    ]
    assert status == (3 if qualifies else 0)


def test_colorado_withholding_counts_a_filer_whose_income_is_line_7a() -> None:
    case = _case(
        _person(
            "person-1", "HeadOfHousehold", 45, **{Concepts.YEARLY_EARNED_INCOME: 40_000}
        ),
        _person("person-2", "Spouse", 44, **{CGD: 500}),
    )
    reader = reader_for_case(
        attach_axiom_tax_inputs_to_case(case), US_TAX_ORACLE_PROGRAM_RULES
    )
    assert reader.value("co_withholding_filer_count") == 2


@pytest.mark.parametrize("index", [0, 1, 2], ids=["head", "spouse", "child"])
@pytest.mark.parametrize("gain", [STCG, LTCG])
@pytest.mark.parametrize(
    "project",
    [
        taxsim_input_for_case,
        taxcalc_input_for_case,
        _axiom_records,
        _policyengine_rows,
    ],
)
def test_every_projection_refuses_a_gain_that_is_not_finite(
    project, gain, index
) -> None:
    # Everyone has gains, so a reader that stops at the first one misses it.
    people = [
        _person(f"person-{number}", relation, age, **{STCG: 100, LTCG: 100})
        for number, (relation, age) in enumerate(
            [("HeadOfHousehold", 44), ("Spouse", 42), ("Child", 11)], start=1
        )
    ]
    project(_case(*people))
    people[index].facts[gain] = float("nan")
    with pytest.raises(ValueError, match="must be finite"):
        project(_case(*people))


# A household Case that records no tax units: person 0 is the head and every
# other adult is "Other", so it names no spouse. The head's 22-year-old child
# has a capital loss on their own Schedule D; the head's return has only line
# 7a.
HOUSEHOLD = _case(
    _person(
        "person-1",
        "HeadOfHousehold",
        50,
        **{Concepts.YEARLY_EARNED_INCOME: 40_000, CGD: 2_000},
    ),
    _person(
        "person-2",
        "Other",
        22,
        **{Concepts.YEARLY_EARNED_INCOME: 15_000, LTCG: -1_000},
    ),
)


def test_household_fold_never_joins_returns_the_case_does_not_name() -> None:
    # PolicyEngine and the Axiom bridge price the two adults as one tax unit
    # (with no spouse named, _tax_filers pairs the two oldest adults), but
    # the fold follows the returns the Case names, so the head's line 7a
    # stays line 7a.
    rows = _policyengine_rows(HOUSEHOLD)
    assert rows["person-1"]["non_sch_d_capital_gains"] == 2_000
    assert rows["person-1"]["long_term_capital_gains"] == 0
    assert rows["person-2"]["long_term_capital_gains"] == -1_000
    situation = PolicyEngineRunner()._build_situation_from_case(HOUSEHOLD)["people"]
    assert situation["person-1"]["non_sch_d_capital_gains"] == {2026: 2_000}
    assert situation["person-1"]["long_term_capital_gains"] == {2026: 0}

    records = _axiom_records(HOUSEHOLD)
    assert (
        records[("person-1", f"{BRIDGE}#input.person_non_sch_d_capital_gains")] == 2_000
    )
    assert records[("person-1", f"{BRIDGE}#input.person_long_term_capital_gains")] == 0
    # The bridge's filers are both adults, so its filer sums carry both
    # amounts, unfolded.
    assert records[("tax_unit", f"{BRIDGE}#input.non_sch_d_capital_gains")] == 2_000
    assert (
        records[("tax_unit", f"{BRIDGE}#input.filer_long_term_capital_gains")] == -1_000
    )

    taxcalc = taxcalc_input_for_case(HOUSEHOLD)
    assert (taxcalc["e01100"], taxcalc["p23250"]) == (2_000, 0)
    assert taxsim_input_for_case(HOUSEHOLD)["ltcg"] == 2_000


def _recorded(entity_id, relation, age, unit, role, **facts):
    """A person as the household producer writes one: the household relation
    names no spouse, and the tax unit and role say who files with whom."""
    return _person(
        entity_id,
        relation,
        age,
        **{
            Concepts.TAX_UNIT_ID: unit,
            Concepts.TAX_UNIT_RELATION: role,
            **facts,
        },
    )


# The same household with its two tax units recorded, plus the head's spouse,
# whom the household relation calls "Other", with a gain on Schedule D.
TWO_UNITS = _case(
    _recorded(
        "person-1",
        "HeadOfHousehold",
        50,
        1,
        "HeadOfHousehold",
        **{Concepts.YEARLY_EARNED_INCOME: 40_000, CGD: 2_000},
    ),
    _recorded(
        "person-2",
        "Other",
        22,
        2,
        "HeadOfHousehold",
        **{Concepts.YEARLY_EARNED_INCOME: 15_000, CGD: 300},
    ),
    _recorded("person-3", "Other", 48, 1, "Spouse", **{LTCG: 500}),
)


def test_recorded_tax_units_each_fold_as_one_return() -> None:
    """The spouses share Schedule D, so the head's 2,000 goes there; the
    other unit's 300 stays on its own line 7a. PolicyEngine prices both
    units, and the fold leaves its grouping and filer flags alone."""
    situation = PolicyEngineRunner()._build_situation_from_case(TWO_UNITS)
    lines = {
        person_id: (
            inputs["non_sch_d_capital_gains"][2026],
            inputs["long_term_capital_gains"][2026],
        )
        for person_id, inputs in situation["people"].items()
    }
    assert lines == {
        "person-1": (0, 2_000),
        "person-2": (300, 0),
        "person-3": (0, 500),
    }
    assert [unit["members"] for unit in situation["tax_units"].values()] == [
        ["person-1", "person-3"],
        ["person-2"],
    ]
    assert {
        person_id: (
            inputs["is_tax_unit_head"][2026],
            inputs["is_tax_unit_spouse"][2026],
        )
        for person_id, inputs in situation["people"].items()
    } == {
        "person-1": (True, False),
        "person-2": (True, False),
        "person-3": (False, True),
    }

    # The other three price one return, so they refuse two heads.
    for project in (_axiom_records, taxsim_input_for_case, taxcalc_input_for_case):
        with pytest.raises(RuntimeError, match="needs one tax-unit head"):
            project(TWO_UNITS)


@pytest.mark.parametrize(
    ("other_role", "line_7a", "long_term"),
    [("Spouse", 0, 2_500), ("Dependent", 2_000, 0)],
)
def test_the_recorded_return_decides_the_fold_in_every_engine(
    other_role, line_7a, long_term
) -> None:
    """Person 1, the household's first person, has a gain on Schedule D and
    is the filer's spouse or an adult dependent. Only a spouse's Schedule D
    moves the filer's line 7a. The household relations are the same in both
    Cases, so an engine that read them would treat both alike."""
    case = _case(
        _recorded("person-1", "HeadOfHousehold", 70, 1, other_role, **{LTCG: 500}),
        _recorded(
            "person-2",
            "Other",
            45,
            1,
            "HeadOfHousehold",
            **{Concepts.YEARLY_EARNED_INCOME: 40_000, CGD: 2_000},
        ),
    )
    head = _policyengine_rows(case)["person-2"]
    assert head["non_sch_d_capital_gains"] == line_7a
    assert head["long_term_capital_gains"] == (2_000 if long_term else 0)

    taxcalc = taxcalc_input_for_case(case)
    assert (taxcalc["e01100"], taxcalc["p23250"]) == (line_7a, long_term)
    assert taxsim_input_for_case(case)["ltcg"] == line_7a + long_term
    assert _axiom_filer_view(case) == {
        "ordinary": 0,
        "line_7a": line_7a,
        "schedule_d_long_term": long_term,
    }


def test_a_loss_that_cancels_line_7a_still_files_schedule_d() -> None:
    """The head's 1,000 of line 7a and 1,000 long-term loss sum to zero on
    Schedule D. The return still files one, so the spouse's 500 goes there
    too, and folding the result again moves nothing."""
    head = _recorded(
        "person-1", "HeadOfHousehold", 50, 1, "HeadOfHousehold", **{CGD: 1_000, LTCG: -1_000}
    )
    spouse = _recorded("person-2", "Other", 48, 1, "Spouse", **{CGD: 500})
    case = _case(head, spouse)
    folded = _case(*with_schedule_d_fold(case.entities, case.entities))
    for each in (case, folded):
        taxcalc = taxcalc_input_for_case(each)
        assert (taxcalc["e01100"], taxcalc["p23250"]) == (0, 500)
        assert _axiom_filer_view(each)["line_7a"] == 0
        assert _policyengine_view(each, each.entities)["line_7a"] == 0


# ---------------------------------------------------------------------------
# Properties.
# ---------------------------------------------------------------------------

AMOUNT = st.integers(min_value=-2_000, max_value=80_000)
NON_NEGATIVE = st.integers(min_value=0, max_value=80_000)
OPTIONAL = st.none() | AMOUNT


@st.composite
def _income_facts(draw):
    facts = {}
    for concept, strategy in (
        (DIV, OPTIONAL),
        (QDIV, OPTIONAL),
        (CGD, OPTIONAL),
        (STCG, st.none() | st.integers(-30_000, 30_000)),
        (LTCG, st.none() | st.integers(-30_000, 80_000)),
        (RENT, st.none() | st.integers(-10_000, 30_000)),
        (Concepts.YEARLY_EARNED_INCOME, st.none() | NON_NEGATIVE),
    ):
        value = draw(strategy)
        if value is not None:
            facts[concept] = value
    return facts


@st.composite
def _tax_unit_cases(draw):
    people = [_person("person-1", "HeadOfHousehold", 45, **draw(_income_facts()))]
    if draw(st.booleans()):
        people.append(_person("person-2", "Spouse", 43, **draw(_income_facts())))
    for index in range(draw(st.integers(0, 2))):
        people.append(
            _person(f"child-{index}", "Child", 7 + index, **draw(_income_facts()))
        )
    return _case(*people)


@st.composite
def _household_cases(draw):
    """Household-shaped Cases without recorded roles: a head, sometimes a
    named spouse, and adults the Case names only as "Other", younger or older
    than the head, beside children."""
    people = [_person("person-1", "HeadOfHousehold", 45, **draw(_income_facts()))]
    if draw(st.booleans()):
        people.append(_person("person-2", "Spouse", 43, **draw(_income_facts())))
    for index in range(draw(st.integers(0, 2))):
        age = draw(st.integers(min_value=18, max_value=80))
        people.append(_person(f"other-{index}", "Other", age, **draw(_income_facts())))
    for index in range(draw(st.integers(0, 2))):
        people.append(
            _person(f"child-{index}", "Child", 7 + index, **draw(_income_facts()))
        )
    return _case(*people)


@st.composite
def _recorded_household_cases(draw, *, max_units=3, folded=False):
    """Household Cases with the facts populations/populace_us records (built
    by its own ``_person_entity``): tax units of a head, sometimes a spouse,
    and dependents of any age, with the people in any order. ``folded``
    applies the producer's fold to each unit first."""
    rows = []
    for unit in range(draw(st.integers(1, max_units))):
        roles = ["head"]
        roles += ["spouse"] * draw(st.integers(0, 1))
        roles += ["dependent"] * draw(st.integers(0, 2))
        incomes = [draw(_income_facts()) for _ in roles]
        if folded:
            filers = sum(role != "dependent" for role in roles)
            fold_tax_unit_returns(incomes[:filers], incomes[filers:])
        for role, income in zip(roles, incomes, strict=True):
            rows.append(
                _PersonRow(
                    person_id=len(rows) + 1,
                    tax_unit_id=unit + 1,
                    is_tax_unit_head=role == "head",
                    is_tax_unit_spouse=role == "spouse",
                    is_tax_unit_dependent=role == "dependent",
                    age=draw(st.integers(0 if role == "dependent" else 18, 80)),
                    yearly_earned_income=income.pop(Concepts.YEARLY_EARNED_INCOME, 0),
                    pregnant=False,
                    disabled=False,
                    blind=False,
                    veteran=False,
                    benefits_medicaid=False,
                    non_wage_income=income,
                )
            )
    rows = draw(st.permutations(rows))
    return _case(
        *(
            _person_entity(row, index, case_unit="household")
            for index, row in enumerate(rows)
        )
    )


def _recorded_returns(case):
    """The Case's returns by its recorded facts, stated without the library:
    each tax unit's head and spouse, then each dependent alone."""
    units = {}
    for person in case.entities:
        units.setdefault(person.fact(Concepts.TAX_UNIT_ID), []).append(person)
    returns = []
    for members in units.values():
        filers = [
            person
            for person in members
            if person.fact(Concepts.TAX_UNIT_RELATION) in {"HeadOfHousehold", "Spouse"}
        ]
        returns += [filers] + [[p] for p in members if p not in filers]
    return returns


def _named_returns(case):
    """The head and the spouse a Case without recorded roles names share a
    return; everyone else, adult or child, files alone."""
    return [_filers(case)] + [[person] for person in _dependents(case)]


def _folded(returns):
    """Each person's (line 7a, Schedule D long-term gain) after line 7's
    Exception 1, stated without the library."""
    folded = {}
    for people in returns:
        files_schedule_d = any(_number(p, STCG) or _number(p, LTCG) for p in people)
        for person in people:
            distributions = max(0.0, _number(person, CGD))
            folded[person.entity_id] = (
                (0.0, _number(person, LTCG) + distributions)
                if files_schedule_d
                else (distributions, _number(person, LTCG))
            )
    return folded


def _approx(view):
    return {key: pytest.approx(value, abs=1e-6) for key, value in view.items()}


@PROPERTY_SETTINGS
@given(case=_tax_unit_cases())
def test_property_every_engine_sees_the_same_filer_lines(case) -> None:
    filers = _filers(case)
    reference = _return_lines(filers)
    assert _policyengine_view(case, filers) == _approx(reference)
    assert _taxcalc_view(case) == _approx(reference)
    assert _taxsim_view(case) == _approx(
        {
            "ordinary": reference["ordinary"],
            "qualified": reference["qualified"],
            "non_qualified": reference["non_qualified"],
            "long_term_and_7a": reference["line_7a"]
            + reference["schedule_d_long_term"],
        }
    )
    axiom = _axiom_filer_view(case)
    assert axiom == _approx({k: reference[k] for k in axiom})


@PROPERTY_SETTINGS
@given(case=_tax_unit_cases())
def test_property_axiom_rate_and_1411_inputs_are_the_filers_lines(case) -> None:
    filers = _return_lines(_filers(case))
    records = _axiom_records(case)
    expected = {
        f"{BRIDGE}#input.non_sch_d_capital_gains": filers["line_7a"],
        f"{BRIDGE}#input.capital_gains_tax_long_term_capital_gains": filers[
            "schedule_d_long_term"
        ],
        f"{BRIDGE}#input.capital_gains_tax_qualified_dividend_income": filers[
            "qualified"
        ],
        "us:statutes/26/1411#input.dividend_income": filers["ordinary"],
        "us:statutes/26/1/h#input.qualified_dividend_income": filers["qualified"],
        # 26 USC 1222(3) long-term gain for the encoded 1(h) module: the
        # Schedule D leaf plus line 7a.
        "us:statutes/26/1/h#input.long_term_capital_gains": filers[
            "schedule_d_long_term"
        ]
        + filers["line_7a"],
    }
    assert {name: records[("tax_unit", name)] for name in expected} == _approx(expected)
    # Each person's own leaves, which the AGI rules sum over the filers.
    for person in case.entities:
        assert records[
            (person.entity_id, f"{BRIDGE}#input.person_dividend_income")
        ] == pytest.approx(_return_lines([person])["ordinary"])


@PROPERTY_SETTINGS
@given(case=_tax_unit_cases())
def test_property_policyengine_person_inputs_are_the_persons_lines(case) -> None:
    for person in case.entities:
        row = _person_income_inputs(person)
        lines = _return_lines([person])
        assert 0 <= row["qualified_dividend_income"] <= row["dividend_income"]
        assert row["dividend_income"] == pytest.approx(lines["ordinary"])
        assert row["qualified_dividend_income"] == pytest.approx(lines["qualified"])
        assert row["non_qualified_dividend_income"] == pytest.approx(
            lines["non_qualified"]
        )
        # Before the fold, which _tax_unit_people applies per return.
        assert row["non_sch_d_capital_gains"] == pytest.approx(
            max(0.0, _number(person, CGD))
        )


def _with_fact(case, entity_id, concept, value):
    return _case(
        *(
            Entity(p.entity_id, p.kind, facts={**p.facts, concept: value})
            if p.entity_id == entity_id
            else p
            for p in case.entities
        )
    )


def _changed(before, after):
    return {
        key: (before.get(key), after.get(key))
        for key in set(before) | set(after)
        if before.get(key) != after.get(key)
    }


@PROPERTY_SETTINGS
@given(
    case=_tax_unit_cases(),
    bump=st.integers(min_value=1, max_value=40_000),
    spouse=st.booleans(),
)
def test_property_line_7a_moves_exactly_its_inputs(case, bump, spouse) -> None:
    filers = _filers(case)
    person = filers[-1] if spouse else filers[0]
    current = person_non_schedule_d_capital_gain_distributions(person)
    bumped = _with_fact(case, person.entity_id, CGD, current + bump)
    # With Schedule D amounts on the return the distributions are long-term
    # gain there; otherwise they are line 7a.
    on_schedule_d = any(_number(p, STCG) or _number(p, LTCG) for p in filers)

    taxsim = _changed(taxsim_input_for_case(case), taxsim_input_for_case(bumped))
    assert set(taxsim) == {"ltcg"}
    assert taxsim["ltcg"][1] - taxsim["ltcg"][0] == pytest.approx(bump)

    taxcalc = _changed(taxcalc_input_for_case(case), taxcalc_input_for_case(bumped))
    column = "p23250" if on_schedule_d else "e01100"
    assert set(taxcalc) == {column}
    assert taxcalc[column][1] - taxcalc[column][0] == pytest.approx(bump)

    pe = _changed(
        _policyengine_rows(case)[person.entity_id],
        _policyengine_rows(bumped)[person.entity_id],
    )
    assert set(pe) == {
        "long_term_capital_gains" if on_schedule_d else "non_sch_d_capital_gains"
    }

    axiom = _changed(_axiom_records(case), _axiom_records(bumped))
    both_paths = {
        ("tax_unit", "us:statutes/26/1/h#input.long_term_capital_gains"),
        ("tax_unit", "us:tax/federal-income-tax#input.long_term_capital_gains"),
    }
    if on_schedule_d:
        exact = both_paths | {
            ("tax_unit", f"{BRIDGE}#input.capital_gains_tax_long_term_capital_gains"),
            ("tax_unit", f"{BRIDGE}#input.filer_long_term_capital_gains"),
            (person.entity_id, f"{BRIDGE}#input.person_long_term_capital_gains"),
        }
    else:
        exact = both_paths | {
            ("tax_unit", f"{BRIDGE}#input.non_sch_d_capital_gains"),
            (person.entity_id, f"{BRIDGE}#input.person_non_sch_d_capital_gains"),
        }
    eitc = (
        "tax_unit",
        "us:tax/federal-income-tax#input.eitc_relevant_investment_income",
    )
    assert exact <= set(axiom) <= exact | {eitc}
    for key in exact:
        assert axiom[key][1] - axiom[key][0] == pytest.approx(bump)
    if eitc in axiom:
        # Worksheet 1 line 5 floors a loss at zero, so the distributions can
        # raise line 14 by less than the bump, never by more.
        assert 0 < axiom[eitc][1] - axiom[eitc][0] <= bump + 1e-6


@PROPERTY_SETTINGS
@given(case=_tax_unit_cases(), share=st.floats(min_value=0, max_value=1))
def test_property_qualified_share_never_moves_agi_inputs(case, share) -> None:
    head = _filers(case)[0]
    dividends = person_dividends(head)
    shift = round(dividends.non_qualified * share, 2)
    if shift <= 0:
        return
    shifted = _with_fact(
        _with_fact(case, head.entity_id, DIV, dividends.ordinary),
        head.entity_id,
        QDIV,
        dividends.qualified + shift,
    )
    base = _with_fact(
        _with_fact(case, head.entity_id, DIV, dividends.ordinary),
        head.entity_id,
        QDIV,
        dividends.qualified,
    )

    taxsim = _changed(taxsim_input_for_case(base), taxsim_input_for_case(shifted))
    assert set(taxsim) == {"dividends", "otherprop"}
    assert taxsim["dividends"][1] - taxsim["dividends"][0] == pytest.approx(shift)
    assert taxsim["otherprop"][1] - taxsim["otherprop"][0] == pytest.approx(-shift)

    taxcalc = _changed(taxcalc_input_for_case(base), taxcalc_input_for_case(shifted))
    assert set(taxcalc) == {"e00650"}

    pe = _changed(
        _person_income_inputs(base.entities[0]),
        _person_income_inputs(shifted.entities[0]),
    )
    assert set(pe) == {"qualified_dividend_income", "non_qualified_dividend_income"}

    axiom = _changed(_axiom_records(base), _axiom_records(shifted))
    assert set(axiom) == {
        ("tax_unit", f"{BRIDGE}#input.capital_gains_tax_qualified_dividend_income"),
        ("tax_unit", "us:tax/federal-income-tax#input.qualified_dividend_income"),
        ("tax_unit", "us:statutes/26/1/h#input.qualified_dividend_income"),
    }


@PROPERTY_SETTINGS
@given(case=_tax_unit_cases(), child=_income_facts())
def test_property_dependent_income_never_reaches_filer_rows(case, child) -> None:
    # Children under 19 so the head-of-household dependent test cannot move.
    child_facts = {k: v for k, v in child.items() if k != Concepts.YEARLY_EARNED_INCOME}
    with_child = _case(
        *case.entities, _person("extra-child", "Child", 12, **child_facts)
    )
    without_child = _case(*case.entities, _person("extra-child", "Child", 12))

    taxsim = _changed(
        taxsim_input_for_case(without_child), taxsim_input_for_case(with_child)
    )
    assert not taxsim
    taxcalc = _changed(
        taxcalc_input_for_case(without_child), taxcalc_input_for_case(with_child)
    )
    assert not taxcalc
    axiom = _changed(_axiom_records(without_child), _axiom_records(with_child))
    assert {entity_id for entity_id, _ in axiom} <= {"extra-child"}


@PROPERTY_SETTINGS
@given(case=_tax_unit_cases())
def test_property_benefit_mapping_reads_what_policyengine_reads(
    case, benefit_program
) -> None:
    for person in case.entities:
        normalized = normalized_investment_income_facts(person.facts)
        pe = _person_income_inputs(person)
        assert float(normalized.get(DIV, 0)) == pytest.approx(pe["dividend_income"])
        assert float(normalized.get(QDIV, 0)) == pytest.approx(
            pe["qualified_dividend_income"]
        )
    # Through the mapping itself: the income list's dividend term is exactly
    # the dividend_income PolicyEngine is given, for every member.
    annual = sum(
        float(person.fact(Concepts.YEARLY_EARNED_INCOME, 0) or 0)
        + float(person.fact(RENT, 0) or 0)
        + _person_income_inputs(person)["dividend_income"]
        for person in case.entities
    )
    assert _benefit_gross_monthly_income(case, benefit_program) == pytest.approx(
        annual / 12, abs=0.011
    )


MEMBER = st.fixed_dictionaries(
    {},
    optional={
        CGD: st.integers(0, 40_000),
        STCG: st.integers(-20_000, 20_000),
        LTCG: st.integers(-20_000, 60_000),
    },
)


@PROPERTY_SETTINGS
@given(members=st.lists(MEMBER, min_size=1, max_size=4))
def test_property_fold_conserves_and_is_idempotent(members) -> None:
    members = [dict(member) for member in members]

    def long_term_plus_7a(rows):
        return sum(row.get(LTCG, 0) + row.get(CGD, 0) for row in rows)

    before = long_term_plus_7a(members)
    files_schedule_d = any(row.get(STCG) or row.get(LTCG) for row in members)
    original = [dict(row) for row in members]
    fold_capital_gain_distributions_into_schedule_d(members)

    assert long_term_plus_7a(members) == before
    if files_schedule_d:
        assert not any(CGD in row for row in members)
    else:
        assert members == original
    once = [dict(row) for row in members]
    assert fold_capital_gain_distributions_into_schedule_d(members) == 0
    assert members == once


def _assert_projected_gains(case, returns) -> None:
    """Every projection that prices this one return folds by ``returns``,
    whose first entry is the filers'."""
    expected = _folded(returns)
    rows = _policyengine_rows(case)
    records = _axiom_records(case)
    for person in case.entities:
        line_7a, long_term = expected[person.entity_id]
        row = rows[person.entity_id]
        assert (row["non_sch_d_capital_gains"], row["long_term_capital_gains"]) == (
            pytest.approx(line_7a),
            pytest.approx(long_term),
        )
        assert (
            records[
                (person.entity_id, f"{BRIDGE}#input.person_non_sch_d_capital_gains")
            ],
            records[
                (person.entity_id, f"{BRIDGE}#input.person_long_term_capital_gains")
            ],
        ) == (pytest.approx(line_7a), pytest.approx(long_term))
    filers = [expected[person.entity_id] for person in returns[0]]
    taxcalc = taxcalc_input_for_case(case)
    assert taxcalc["e01100"] == pytest.approx(sum(line for line, _ in filers))
    assert taxcalc["p23250"] == pytest.approx(sum(gain for _, gain in filers))
    assert taxsim_input_for_case(case)["ltcg"] == pytest.approx(
        sum(line + gain for line, gain in filers)
    )


@PROPERTY_SETTINGS
@given(case=_household_cases())
def test_property_fold_joins_only_the_returns_the_case_names(case) -> None:
    """Without recorded roles, whichever pair of adults an engine then prices
    as filers, each person's line 7a and long-term gain follow the head and
    spouse the Case names."""
    _assert_projected_gains(case, _named_returns(case))


@PROPERTY_SETTINGS
@given(case=_recorded_household_cases(max_units=1))
def test_property_every_engine_folds_the_recorded_return(case) -> None:
    """One recorded tax unit, its people in any order: every engine folds and
    prices the recorded head and spouse."""
    returns = _recorded_returns(case)
    _assert_projected_gains(case, returns)
    reference = _return_lines(returns[0])
    assert _policyengine_view(case, returns[0]) == _approx(reference)
    assert _taxcalc_view(case) == _approx(reference)
    axiom = _axiom_filer_view(case)
    assert axiom == _approx({key: reference[key] for key in axiom})


@PROPERTY_SETTINGS
@given(case=_recorded_household_cases())
def test_property_policyengine_folds_each_recorded_tax_unit(case) -> None:
    """Several tax units: each person's amounts follow their own return, and
    the fold changes neither the tax units nor their filers."""
    expected = _folded(_recorded_returns(case))
    situation = PolicyEngineRunner()._build_situation_from_case(case)
    for person in case.entities:
        inputs = situation["people"][person.entity_id]
        line_7a, long_term = expected[person.entity_id]
        assert inputs["non_sch_d_capital_gains"][2026] == pytest.approx(line_7a)
        assert inputs["long_term_capital_gains"][2026] == pytest.approx(long_term)
        role = person.fact(Concepts.TAX_UNIT_RELATION)
        assert inputs["is_tax_unit_head"][2026] is (role == "HeadOfHousehold")
        assert inputs["is_tax_unit_spouse"][2026] is (role == "Spouse")
    units = {}
    for person in case.entities:
        units.setdefault(person.fact(Concepts.TAX_UNIT_ID), []).append(person.entity_id)
    assert [unit["members"] for unit in situation["tax_units"].values()] == list(
        units.values()
    )


@PROPERTY_SETTINGS
@given(case=_recorded_household_cases(folded=True))
def test_property_projection_fold_changes_no_producer_household_case(case) -> None:
    """The producer folds the returns it records, so a projection that folds
    the same returns finds nothing left to move."""
    assert _policyengine_rows(case) == {
        person.entity_id: _person_income_inputs(person) for person in case.entities
    }
    if len({person.fact(Concepts.TAX_UNIT_ID) for person in case.entities}) == 1:
        filers = _recorded_returns(case)[0]
        taxcalc = taxcalc_input_for_case(case)
        assert (taxcalc["e01100"], taxcalc["p23250"]) == (
            pytest.approx(sum(max(0.0, _number(p, CGD)) for p in filers)),
            pytest.approx(sum(_number(p, LTCG) for p in filers)),
        )


@PROPERTY_SETTINGS
@given(
    case=st.one_of(
        _tax_unit_cases(), _household_cases(), _recorded_household_cases(max_units=1)
    )
)
def test_property_projections_fold_schedule_d_themselves(case) -> None:
    """A Case and the same Case folded in advance reach every engine as
    identical inputs: the Schedule D fold is part of each projection, not a
    courtesy of the producer."""

    def returns(each):
        recorded = each.entities[0].fact(Concepts.TAX_UNIT_RELATION)
        return _recorded_returns(each) if recorded else _named_returns(each)

    folded = _case(*with_schedule_d_fold(case.entities, returns(case)[0]))

    assert taxsim_input_for_case(folded) == taxsim_input_for_case(case)
    assert taxcalc_input_for_case(folded) == taxcalc_input_for_case(case)
    assert _axiom_records(folded) == _axiom_records(case)
    assert _policyengine_rows(folded) == _policyengine_rows(case)
    # And the folded Case never carries both paths on one return.
    for people in returns(folded):
        files_schedule_d = any(_number(p, STCG) or _number(p, LTCG) for p in people)
        assert not (files_schedule_d and any(_number(p, CGD) > 0 for p in people))


def test_sum_dividends_adds_people() -> None:
    assert sum_dividends([{DIV: 5_000, QDIV: 3_000}, {QDIV: 200}]) == Dividends(
        5_200, 3_200
    )


# ---------------------------------------------------------------------------
# The benefit mapping counts line 3a once.
# ---------------------------------------------------------------------------


def _income_lists(node):
    """Every (match, fact names) list in the table, a ``net`` entry's facts
    included."""
    if isinstance(node, dict):
        source = node.get("source")
        if isinstance(source, dict):
            for key in ("from_facts", "zero_facts", "unearned_facts"):
                if key not in source:
                    continue
                facts = []
                for entry in source[key]:
                    if isinstance(entry, dict) and "net" in entry:
                        facts.extend(entry["net"])
                    else:
                        facts.append(entry["fact"] if isinstance(entry, dict) else entry)
                yield node.get("match"), facts
        for value in node.values():
            yield from _income_lists(value)
    elif isinstance(node, list):
        for item in node:
            yield from _income_lists(item)


@pytest.fixture(scope="module")
def income_lists():
    return list(_income_lists(yaml.safe_load(MAPPING_YAML.read_text())))


@pytest.mark.parametrize(
    "slot",
    [
        "countable_monthly_unearned_income",
        "snap_total_monthly_unearned_income",
        "snap_gross_monthly_income",
        "snap_monthly_household_income",
        "unearned_income",
        "gross_monthly_income",
        "countable_unearned_income_after_exclusions_and_disregards",
        "household_income_as_fraction_of_fpl",
        "countable_unearned_income",
        "unearned_income_received",
        "countable_gross_unearned_income_after_disregards",
        "countable_income_for_basic_cash_assistance",
        "ca_countable_other_unearned_income",
        "unearned_income_in_budget_month",
        "unit_receives_no_income_other_than_mfip",
        "unit_receives_unearned_income_only",
        "unit_has_earned_income_only",
        "caretaker_relative_family_unearned_income",
        "gross_countable_income",
        "assistance_unit_included_income",
        "gross_income",
    ],
)
def test_benefit_income_list_counts_line_3b_once(income_lists, slot) -> None:
    facts = [
        fact
        for match, names in income_lists
        if match["value"] == slot
        for fact in names
    ]
    assert facts.count("DIVIDEND_INCOME") == 1
    assert "QUALIFIED_DIVIDEND_INCOME" not in facts


def test_no_benefit_income_list_counts_qualified_dividends_twice(income_lists) -> None:
    lists = income_lists
    assert any("DIVIDEND_INCOME" in facts for _, facts in lists)
    offenders = [
        match
        for match, facts in lists
        if "QUALIFIED_DIVIDEND_INCOME" in facts and "DIVIDEND_INCOME" in facts
    ]
    assert not offenders, offenders


def test_one_module_combines_the_two_dividend_facts() -> None:
    """A reader that adds the two facts, or takes the larger, disagrees with
    core/investment_income on some Case. The other modules named here write
    the facts or name PolicyEngine's variable for one."""
    package = REPO_ROOT / "axiom_oracles"
    assert {
        path.relative_to(package).as_posix()
        for path in package.rglob("*.py")
        if "QUALIFIED_DIVIDEND_INCOME" in path.read_text(encoding="utf-8")
    } == {
        "core/case.py",
        "core/investment_income.py",
        "populations/populace_us.py",
        "bridges/state_tax_populace_runner.py",
        "adapters/policyengine/runner.py",
    }
    for module in ("axiom/tax_projection", "taxcalc/projection", "policyengine/runner"):
        source = (package / "adapters" / f"{module}.py").read_text(encoding="utf-8")
        assert "from ...core.investment_income import" in source
    from axiom_oracles.adapters.axiom import tax_projection
    from axiom_oracles.adapters.policyengine import runner
    from axiom_oracles.adapters.taxcalc import projection as taxcalc

    for reader in (tax_projection, runner, taxcalc):
        assert reader.person_dividends is investment_income.person_dividends
