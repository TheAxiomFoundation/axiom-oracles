"""Farm rental income (Schedule E line 40) on every Case projection.

Ground truth (verbatim; U.S. government works):

Form 4835 (2025), header: "Farm Rental Income and Expenses (Crop and
Livestock Shares (Not Cash) Received by Landowner (or Sub-Lessor)) (Income
Not Subject to Self-Employment Tax)".
    "32 Net farm rental income or (loss). Subtract line 31 from line 7. If
        the result is income, enter it here and on Schedule E (Form 1040),
        line 40. If the result is a loss, you must go to line 34."
    "c You may have to complete Form 8582 to determine your deductible loss
       ... enter the deductible loss here and on Schedule E (Form 1040),
       line 40." (line 34c)
Form 4835 instructions (2025), p. 2: "Use this form only if the activity was a
rental activity for purposes of the passive activity loss limitations."

Schedule E (Form 1040) 2025, p. 1: "If you are an individual, report farm
rental income or loss from Form 4835 on page 2, line 40." p. 2, Part V:
    "40 Net farm rental income or (loss) from Form 4835."
    "41 Total income or (loss). Combine lines 26, 32, 37, 39, and 40. Enter
        the result here and on Schedule 1 (Form 1040), line 5"
Schedule 1 (Form 1040) 2025: "5 Rental real estate, royalties, partnerships,
S corporations, trusts, etc. Attach Schedule E".

26 USC 199A(c)(1): "The term “qualified business income” means, for any
taxable year, the net amount of qualified items of income, gain, deduction,
and loss with respect to any qualified trade or business of the taxpayer."
199A(c)(3)(B) excludes capital gains, dividends, non-business interest,
954(c)(1)(C)-(D) and (F) items, and non-business annuities; it does not name
rents. 26 CFR 1.199A-1(b)(14): "Trade or business means a trade or business
that is a trade or business under section 162 (a section 162 trade or
business) other than the trade or business of performing services as an
employee." Instructions for Form 8995 (2025): "Material participation under
section 469 isn’t required to qualify for the QBI deduction." and "The
ownership and rental of real property may constitute a trade or business if
it meets the standard described above."

26 USC 461(l)(3)(A): the excess business loss is the excess of "the aggregate
deductions of the taxpayer for the taxable year which are attributable to
trades or businesses of such taxpayer" over "the aggregate gross income or
gain of such taxpayer for the taxable year which is attributable to such
trades or businesses, plus" the threshold. Form 461 (2025): "5 Enter amount
from Schedule 1 (Form 1040), line 5".

Rev. Proc. 2025-32, section 4.31: "For taxable years beginning in 2026, in
determining a taxpayer's excess business loss, the amount under
§ 461(l)(3)(A)(ii)(II) is $256,000 ($512,000 for joint returns)."

26 USC 199A(i)(2)(A): the $400 minimum is for "a taxpayer whose aggregate
qualified business income with respect to all active qualified trades or
businesses of the taxpayer for such taxable year is at least $1,000".
199A(i)(2)(B): an active trade or business is one "in which the taxpayer
materially participates (within the meaning of section 469(h))".

Pub. 596 (2025), Worksheet 1: line 1 taxable interest, line 2 tax-exempt
interest, line 3 ordinary dividends (Form 1040 line 3b), line 5 Form 1040 line
7a ("If the amount on that line is a loss, enter -0-"), "11. Enter the total of
any net income from passive activities (such as income included on Schedule E,
line 26, 29a (col. (h)), 34a (col. (d)), or 40 ...)", "13. Combine the amounts
on lines 11 and 12 of this worksheet. (If the result is less than zero, enter
-0-.)"

Instructions for Form 8960 (2025), line 4a: "Enter the following amount from
your properly completed return. ... Schedule 1 (Form 1040), line 5." and
"Farm income from a passive activity is subject to the tax under section
1411(c)(2)."

TAXSIM (taxsim.nber.org/taxsimtest): "14. otherprop Other property income in
AGI subject to NIIT, including unearned or limited partnership and passive
S-Corp profits rent not eligible for QBI deduction non-qualified dividends
other taxable income or loss not otherwise included".

Tax-Calculator 6.7.1 records_variables.json: e02000 "Sch E total rental,
royalty, partnership, S-corporation, etc, income/loss (includes e26270 and
e27200)"; e27200 "Sch E: Farm rent net income or loss (included in e02000)".

Every expected amount below comes from those texts and the stated inputs,
never from the code under test.
"""

from __future__ import annotations

import pytest
from bridge_formula import STATUTORY_SECA_VALUES, reader_for_case
from hypothesis import given, settings
from hypothesis import strategies as st

from axiom_oracles.adapters.axiom.tax_projection import (
    US_TAX_ORACLE_PROGRAM_RULES,
    attach_axiom_tax_inputs_to_case,
)
from axiom_oracles.adapters.policyengine import PolicyEngineRunner
from axiom_oracles.adapters.taxcalc.projection import taxcalc_input_for_case
from axiom_oracles.adapters.taxsim.projection import (
    TAXSIM_UNPROJECTED_INPUTS_METADATA_KEY,
    attach_taxsim_inputs,
    taxsim_input_for_case,
)
from axiom_oracles.core.case import Case, Concepts, Entity

PERSON_FARM_RENT_INPUT = "us:tax/oracle-bridge#input.person_farm_rent_income"
EITC_INVESTMENT_INCOME_INPUT = (
    "us:tax/federal-income-tax#input.eitc_relevant_investment_income"
)
LINE_7A = Concepts.NON_SCHEDULE_D_CAPITAL_GAIN_DISTRIBUTIONS
WAGES = Concepts.YEARLY_EARNED_INCOME
SCHEDULE_C = Concepts.SELF_EMPLOYMENT_INCOME
RENT = Concepts.RENTAL_INCOME
FARM_RENT = Concepts.FARM_RENT_INCOME
NIIT_RENTS_INPUT = "us:statutes/26/1411#input.rental_income"
FILING_STATUS_INPUT = "us:tax/federal-income-tax#input.filing_status"
PROPERTY_SETTINGS = settings(max_examples=200, deadline=None, derandomize=True)
RULES = {rule["name"]: rule for rule in US_TAX_ORACLE_PROGRAM_RULES}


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
    return Case(
        case_id="farm-rent",
        period="2026",
        entities=tuple(people),
        metadata={"state_code": "CO"},
    )


def _by_key(case):
    return {
        (record["entity_id"], record["name"]): record["value"]
        for record in attach_axiom_tax_inputs_to_case(case).metadata[
            "axiom_input_records"
        ]
    }


def _formula(name):
    (version,) = RULES[name]["versions"]
    return version["formula"]


def _bridge(*people):
    """The bridge's own rules over a Case, read as plain arithmetic."""
    return reader_for_case(
        attach_axiom_tax_inputs_to_case(_case(*people)),
        US_TAX_ORACLE_PROGRAM_RULES,
        values=STATUTORY_SECA_VALUES,
    )


def _head(age=45, **facts):
    return _person("person-1", "HeadOfHousehold", age, **facts)


def _spouse(**facts):
    return _person("person-2", "Spouse", 44, **facts)


def _child(**facts):
    return _person("person-3", "Child", 10, **facts)


def _with_farm_rent(entity, amount):
    if entity is None or not amount:
        return entity
    return Entity(
        entity.entity_id,
        entity.kind,
        facts={**entity.facts, Concepts.FARM_RENT_INCOME: amount},
    )


# ---------------------------------------------------------------------------
# The Axiom bridge: one signed per-person input, read by four bridge legs.
# ---------------------------------------------------------------------------


def test_each_person_carries_their_signed_schedule_e_line_40() -> None:
    by_key = _by_key(
        _case(
            _person(
                "person-1",
                "HeadOfHousehold",
                61,
                **{Concepts.FARM_RENT_INCOME: 18_250.5},
            ),
            _person("person-2", "Spouse", 59, **{Concepts.FARM_RENT_INCOME: -4_100}),
            _person("person-3", "Child", 12),
        )
    )

    assert by_key[("person-1", PERSON_FARM_RENT_INPUT)] == 18_250.5
    assert by_key[("person-2", PERSON_FARM_RENT_INPUT)] == -4_100
    assert by_key[("person-3", PERSON_FARM_RENT_INPUT)] == 0


def test_every_computed_leg_reads_farm_rent_through_the_filer_only_amount() -> None:
    """A dependent's Schedule E is on the dependent's own return. One rule
    zeroes a dependent's farm rent, and no other rule reads the raw input,
    so no computed leg (gross income, 461(l), QBI, the Colorado proxy) can
    pick up a dependent's amount."""
    assert _formula("person_filer_farm_rent_income") == (
        "if oracle_person_is_tax_unit_dependent: 0 else: person_farm_rent_income"
    )
    readers = [
        name
        for name, rule in RULES.items()
        if any(
            "person_farm_rent_income" in version.get("formula", "")
            for version in rule.get("versions", [])
        )
    ]
    assert readers == ["person_filer_farm_rent_income"]


def test_gross_income_takes_the_positive_part_and_461l_the_loss() -> None:
    """Line 40 is net income or (loss). As with Part I rents, the positive
    part is a 26 USC 61 gross-income leaf and the loss is an above-the-line
    deduction inside the 461(l) business-loss sum, filers only."""
    reader = _bridge(
        _head(**{WAGES: 40_000, RENT: 3_000, FARM_RENT: 11_000}),
        _spouse(**{FARM_RENT: -2_500}),
        _child(**{FARM_RENT: 900}),
    )
    assert reader.value("gross_income_before_social_security_benefits") == (
        40_000 + 3_000 + 11_000
    )
    assert reader.value("business_income_for_loss_limit") == 3_000 + 11_000
    assert reader.value("limited_business_loss") == 2_500


@pytest.mark.parametrize(
    ("people", "allowed"),
    [
        # 461(l)(3)(A)(ii)(I): the farm rent is business gross income, so it
        # raises the allowance: 50,000 + 256,000.
        pytest.param(
            (_head(**{SCHEDULE_C: -350_000, FARM_RENT: 50_000}),),
            306_000,
            id="farm-rent-raises-the-allowance",
        ),
        pytest.param(
            (_head(**{WAGES: 400_000, FARM_RENT: -350_000}),),
            256_000,
            id="farm-loss-is-capped",
        ),
        pytest.param(
            (_head(**{FARM_RENT: -400_000}), _spouse(**{FARM_RENT: -200_000})),
            512_000,
            id="joint-farm-losses-are-capped-together",
        ),
        # A dependent's amounts neither use nor raise the filer's allowance.
        pytest.param(
            (_head(**{FARM_RENT: -350_000}), _child(**{FARM_RENT: 90_000})),
            256_000,
            id="a-childs-farm-rent-raises-nothing",
        ),
        pytest.param(
            (_head(**{FARM_RENT: -10_000}), _child(**{FARM_RENT: -90_000})),
            10_000,
            id="a-childs-farm-loss-adds-nothing",
        ),
    ],
)
def test_farm_rent_in_the_461l_limit(people, allowed) -> None:
    assert _bridge(*people).value("limited_business_loss") == allowed


# Half the SECA tax on 20,000 of Schedule C profit: 0.5 x 0.153 x 0.9235 x
# 20,000 (26 USC 164(f), 1401, 1402(a)(12)).
SECA_DEDUCTION_ON_20000 = 1_412.955


@pytest.mark.parametrize(
    ("people", "qbi"),
    [
        pytest.param((_head(**{FARM_RENT: 20_000}),), 20_000, id="farm-rent-is-qbi"),
        pytest.param(
            (_head(**{RENT: 4_000, FARM_RENT: -1_500}),),
            2_500,
            id="nets-with-part-i-rents",
        ),
        pytest.param(
            (_head(**{SCHEDULE_C: 20_000, FARM_RENT: -5_000}),),
            20_000 - SECA_DEDUCTION_ON_20000 - 5_000,
            id="nets-with-schedule-c",
        ),
        # 199A(c)(1): "the net amount"; a joint return is one taxpayer.
        pytest.param(
            (_head(**{FARM_RENT: 5_000}), _spouse(**{FARM_RENT: -2_000})),
            3_000,
            id="spouses-net",
        ),
        pytest.param((_head(**{FARM_RENT: -5_000}),), 0, id="a-net-loss-is-zero"),
        pytest.param(
            (_head(**{FARM_RENT: 8_000}), _child(**{FARM_RENT: 20_000})),
            8_000,
            id="a-childs-farm-rent-is-not-the-filers",
        ),
        pytest.param(
            (_head(**{FARM_RENT: 8_000}), _child(**{FARM_RENT: -20_000})),
            8_000,
            id="a-childs-farm-loss-is-not-the-filers",
        ),
    ],
)
def test_farm_rent_is_qbi_like_part_i_rents(people, qbi) -> None:
    """199A(c)(3)(B) does not exclude rents; whether a rental is a section
    162 trade or business turns on facts the Case lacks, so both Schedule E
    rental streams take the same convention."""
    assert _bridge(*people).value("qualified_business_income") == pytest.approx(qbi)


@pytest.mark.parametrize(
    ("people", "minimum"),
    [
        pytest.param((_head(**{FARM_RENT: 17_500}),), 0, id="farm-rent-alone"),
        pytest.param((_head(**{SCHEDULE_C: 20_000}),), 400, id="schedule-c-alone"),
        pytest.param((_head(**{RENT: 1_000}),), 400, id="part-i-rents-at-1000"),
        pytest.param((_head(**{RENT: 999}),), 0, id="part-i-rents-at-999"),
        # A farm loss takes all QBI to zero and leaves the active amount.
        pytest.param(
            (_head(**{RENT: 3_400, FARM_RENT: -12_800}),),
            400,
            id="a-farm-loss-is-not-active-either",
        ),
        # 199A(i)(2)(A) "aggregate": 1,500 - 600 = 900.
        pytest.param(
            (_head(**{RENT: 1_500}), _spouse(**{RENT: -600})),
            0,
            id="spouses-active-items-net",
        ),
        pytest.param(
            (_head(**{WAGES: 60_000}), _child(**{SCHEDULE_C: 20_000})),
            0,
            id="a-childs-business-is-not-the-filers",
        ),
    ],
)
def test_farm_rent_does_not_earn_the_199a_i_minimum(people, minimum) -> None:
    """Form 4835 is for a landowner who "did not materially participate (for
    self-employment tax purposes) in the operation or management of the
    farm", so the $1,000 test reads an amount without farm rent; Schedule C
    income and Part I rents stay in it, as before."""
    reader = _bridge(*people)
    assert reader.value("qualified_business_income_deduction_floor") == minimum


def test_colorado_withholding_proxy_reads_farm_rent_like_part_i_rents() -> None:
    reader = _bridge(
        _head(**{WAGES: 40_000, RENT: 3_000, FARM_RENT: 11_000}),
        _spouse(**{FARM_RENT: 700}),
        _child(**{FARM_RENT: 900}),
    )
    proxy = "person_agi_for_co_withholding"
    assert reader.value(proxy, "person-1") == 54_000
    assert reader.value(proxy, "person-2") == 700
    assert reader.value(proxy, "person-3") == 0
    # The spouse's only income is farm rent.
    assert reader.value("co_withholding_filer_count") == 2


# Pub. 596 Worksheet 1 meets the dividend work here: interest 100, tax-exempt
# interest 200, line 3b 5,000 (3,000 of it qualified), line 7a 2,000, Part I
# rents 1,000, and farm rent split between the spouses. The child's amounts are
# on the child's own return.
WORKSHEET_1_LINES_1_TO_7 = 100 + 200 + 5_000 + 2_000


def _investment_household(head_farm_rent, spouse_farm_rent):
    return (
        _head(
            **{
                WAGES: 20_000,
                Concepts.INTEREST_INCOME: 100,
                Concepts.TAX_EXEMPT_INTEREST_INCOME: 200,
                Concepts.DIVIDEND_INCOME: 5_000,
                Concepts.QUALIFIED_DIVIDEND_INCOME: 3_000,
                LINE_7A: 2_000,
                RENT: 1_000,
                FARM_RENT: head_farm_rent,
            }
        ),
        _spouse(**{FARM_RENT: spouse_farm_rent}),
        _child(
            **{
                Concepts.DIVIDEND_INCOME: 70,
                Concepts.QUALIFIED_DIVIDEND_INCOME: 70,
                LINE_7A: 30,
                FARM_RENT: 900,
            }
        ),
    )


def test_every_engine_gets_each_worksheet_1_amount_once() -> None:
    case = _case(*_investment_household(4_000, -1_500))
    line_14 = WORKSHEET_1_LINES_1_TO_7 + (1_000 + 4_000 - 1_500)

    assert _by_key(case)[("tax_unit", EITC_INVESTMENT_INCOME_INPUT)] == line_14
    # Tax-Calculator's invinc sums these; e00650 is inside e00600 and e27200
    # inside e02000.
    taxcalc = taxcalc_input_for_case(case, record_id=1)
    columns = ("e00300", "e00400", "e00600", "e01100", "e02000")
    assert sum(taxcalc[column] for column in columns) == line_14
    # TAXSIM has no column for tax-exempt interest.
    taxsim = taxsim_input_for_case(case, taxsimid=1)
    columns = ("intrec", "dividends", "ltcg", "stcg", "otherprop")
    assert sum(taxsim[column] for column in columns) == line_14 - 200
    people = PolicyEngineRunner()._build_situation_from_case(case)["people"]
    variables = (
        "taxable_interest_income",
        "tax_exempt_interest_income",
        "qualified_dividend_income",
        "non_qualified_dividend_income",
        "non_sch_d_capital_gains",
        "rental_income",
        "farm_rent_income",
    )
    assert line_14 == sum(
        people[filer][variable][2026]
        for filer in ("person-1", "person-2")
        for variable in variables
    )


def test_a_farm_loss_never_offsets_dividends_or_line_7a() -> None:
    """Line 13 floors the passive lines on their own. TAXSIM cannot: its
    otherprop is one column for rents, farm rent and non-qualified dividends,
    so there the loss nets with the dividends (docs/case-farm-rent-income.md)."""
    case = _case(*_investment_household(-9_000, -1_500))

    assert (
        _by_key(case)[("tax_unit", EITC_INVESTMENT_INCOME_INPUT)]
        == WORKSHEET_1_LINES_1_TO_7
    )
    taxcalc = taxcalc_input_for_case(case, record_id=1)
    assert taxcalc["e02000"] == 1_000 - 9_000 - 1_500
    assert taxcalc["e00600"] == 5_000
    assert (
        taxsim_input_for_case(case, taxsimid=1)["otherprop"]
        == 1_000 - 9_000 - 1_500 + 2_000
    )


@pytest.mark.parametrize("index", [0, 1, 2], ids=["head", "spouse", "child"])
@pytest.mark.parametrize("amount", [float("nan"), float("inf"), float("-inf")])
@pytest.mark.parametrize(
    "project",
    [
        attach_axiom_tax_inputs_to_case,
        taxsim_input_for_case,
        taxcalc_input_for_case,
        lambda case: PolicyEngineRunner()._build_situation_from_case(case),
        lambda case: PolicyEngineRunner()._build_household_calculator_input_from_case(
            case
        ),
        lambda case: PolicyEngineRunner()._policyengine_dataset_rows([case], []),
    ],
    ids=[
        "axiom",
        "taxsim",
        "taxcalc",
        "policyengine-situation",
        "policyengine-calculator",
        "policyengine-dataset",
    ],
)
def test_every_projection_refuses_a_farm_rent_that_is_not_finite(
    project, amount, index
) -> None:
    people = [_head(**{FARM_RENT: 1}), _spouse(**{FARM_RENT: 1}), _child()]
    project(_case(*people))
    people[index].facts[FARM_RENT] = amount
    with pytest.raises(ValueError, match="farm_rent_income must be finite"):
        project(_case(*people))


def test_niit_rents_input_adds_the_filers_farm_rent() -> None:
    """Form 8960 line 4a takes Schedule 1 line 5 (which carries Schedule E
    line 40), and a Form 4835 activity is a rental activity, so passive farm
    rent is 1411(c)(1)(A)(i) rents. Dependents' amounts are their own."""
    by_key = _by_key(
        _case(
            _person(
                "person-1",
                "HeadOfHousehold",
                50,
                **{
                    Concepts.RENTAL_INCOME: 2_000,
                    Concepts.FARM_RENT_INCOME: 9_000,
                },
            ),
            _person("person-2", "Spouse", 49, **{Concepts.FARM_RENT_INCOME: -1_500}),
            _person("person-3", "Child", 9, **{Concepts.FARM_RENT_INCOME: 700}),
        )
    )

    assert by_key[("tax_unit", NIIT_RENTS_INPUT)] == 2_000 + 9_000 - 1_500


@pytest.mark.parametrize(
    ("wages", "farm_rent", "head_of_household"),
    [
        # 26 USC 152(d)(1)(B): gross income "less than the exemption amount",
        # 5,300 for 2026 (Rev. Proc. 2025-32 section 4.23). Pub. 501 (2025):
        # "Gross receipts from rental property are gross income. Don’t deduct
        # taxes, repairs, or other expenses to determine the gross income from
        # rental property." The Case carries only the net amount, so the
        # projection counts its positive part (as for Part I rents): a net
        # loss adds nothing and never offsets the dependent's 6,000 of wages.
        pytest.param(0, 5_299, True, id="under-the-limit"),
        pytest.param(0, 5_300, False, id="at-the-limit"),
        pytest.param(0, -20_000, True, id="a-net-loss-adds-nothing"),
        pytest.param(6_000, -20_000, False, id="a-net-loss-does-not-offset-wages"),
    ],
)
def test_dependent_farm_rent_counts_in_the_head_of_household_gross_income_test(
    wages, farm_rent, head_of_household
) -> None:
    dependent = _person(
        "person-2",
        "Child",
        21,
        **{
            Concepts.YEARLY_EARNED_INCOME: wages,
            Concepts.FARM_RENT_INCOME: farm_rent,
        },
    )
    case = _case(_person("person-1", "HeadOfHousehold", 48), dependent)

    assert _by_key(case)[("tax_unit", FILING_STATUS_INPUT)] == (
        3 if head_of_household else 0
    )


# ---------------------------------------------------------------------------
# The other engines' rows.
# ---------------------------------------------------------------------------


def _joint_with_child():
    return (
        _person(
            "person-1",
            "HeadOfHousehold",
            63,
            **{
                Concepts.YEARLY_EARNED_INCOME: 40_000,
                Concepts.RENTAL_INCOME: 3_000,
                Concepts.FARM_RENT_INCOME: 11_000,
            },
        ),
        _person("person-2", "Spouse", 60, **{Concepts.FARM_RENT_INCOME: -2_500}),
        _person("person-3", "Child", 14, **{Concepts.FARM_RENT_INCOME: 900}),
    )


def test_taxsim_otherprop_carries_the_filers_farm_rent() -> None:
    row = taxsim_input_for_case(_case(*_joint_with_child()), taxsimid=1)

    # Part I rents 3,000 plus filer farm rent 11,000 - 2,500; the child's
    # 900 is on the child's own return.
    assert row["otherprop"] == 3_000 + 11_000 - 2_500
    (attached,) = attach_taxsim_inputs([_case(*_joint_with_child())])
    assert TAXSIM_UNPROJECTED_INPUTS_METADATA_KEY not in attached.metadata


def test_taxcalc_e27200_is_inside_e02000() -> None:
    row = taxcalc_input_for_case(_case(*_joint_with_child()), record_id=1)

    assert row["e27200"] == 11_000 - 2_500
    assert row["e02000"] == 3_000 + 11_000 - 2_500


@pytest.mark.parametrize(
    ("wages", "farm_rent", "mars"),
    # The same 5,300 limit, as MARS (4 head of household, 1 single).
    [
        pytest.param(0, 5_299, 4, id="under-the-limit"),
        pytest.param(0, 5_300, 1, id="at-the-limit"),
        pytest.param(0, -20_000, 4, id="a-net-loss-adds-nothing"),
        pytest.param(6_000, -20_000, 1, id="a-net-loss-does-not-offset-wages"),
    ],
)
def test_taxcalc_head_of_household_test_counts_dependent_farm_rent(
    wages, farm_rent, mars
):
    dependent = _person(
        "person-2",
        "Child",
        21,
        **{
            Concepts.YEARLY_EARNED_INCOME: wages,
            Concepts.FARM_RENT_INCOME: farm_rent,
        },
    )
    row = taxcalc_input_for_case(
        _case(_person("person-1", "HeadOfHousehold", 48), dependent),
        record_id=1,
    )
    assert row["MARS"] == mars


def test_policyengine_receives_farm_rent_income_per_person() -> None:
    people = _joint_with_child()
    case = _case(*people)
    runner = PolicyEngineRunner()

    situation = runner._build_situation_from_case(case)
    assert {
        name: inputs["farm_rent_income"] for name, inputs in situation["people"].items()
    } == {
        "person-1": {2026: 11_000},
        "person-2": {2026: -2_500},
        "person-3": {2026: 900},
    }


DEPENDENT_FLAG_INPUT = "us:tax/oracle-bridge#input.oracle_person_is_tax_unit_dependent"


def _separate_return(child_farm_rent):
    """One spouse's separate return (#563): the Case holds the filer and a
    dependent child, never the other spouse."""
    return Case(
        case_id="farm-rent-separate",
        period="2026",
        facts={Concepts.MARRIED_FILING_SEPARATELY: True},
        entities=(
            _person(
                "person-1",
                "HeadOfHousehold",
                45,
                **{
                    Concepts.YEARLY_EARNED_INCOME: 40_000,
                    Concepts.FARM_RENT_INCOME: 7_000,
                },
            ),
            _with_farm_rent(_person("person-3", "Child", 14), child_farm_rent),
        ),
        metadata={"state_code": "CO"},
    )


@pytest.mark.parametrize("child_farm_rent", [900, -900])
def test_a_separate_returns_farm_rent_is_the_filers_on_every_engine(
    child_farm_rent,
) -> None:
    """On a separate return the filer's farm rent reaches each engine as the
    filer's alone, and the child's moves only the child's own input."""
    case = _separate_return(child_farm_rent)

    row = taxsim_input_for_case(case, taxsimid=1)
    assert row["mstat"] == 6
    assert row["otherprop"] == 7_000

    taxcalc = taxcalc_input_for_case(case, record_id=1)
    assert taxcalc["e27200"] == 7_000
    assert taxcalc["e02000"] == 7_000

    records = _by_key(case)
    assert records[("person-1", PERSON_FARM_RENT_INPUT)] == 7_000
    assert records[("person-1", DEPENDENT_FLAG_INPUT)] is False
    assert records[("person-3", PERSON_FARM_RENT_INPUT)] == child_farm_rent
    assert records[("person-3", DEPENDENT_FLAG_INPUT)] is True

    without = _by_key(_separate_return(0))
    assert set(without) == set(records)
    assert {key for key in records if records[key] != without[key]} == {
        ("person-3", PERSON_FARM_RENT_INPUT)
    }
    assert taxsim_input_for_case(_separate_return(0), taxsimid=1) == row
    assert taxcalc_input_for_case(_separate_return(0), record_id=1) == taxcalc

    situation = PolicyEngineRunner()._build_situation_from_case(case)
    assert {
        name: inputs["farm_rent_income"] for name, inputs in situation["people"].items()
    } == {"person-1": {2026: 7_000}, "person-3": {2026: child_farm_rent}}


# ---------------------------------------------------------------------------
# Invariants (property-based, derandomized).
# ---------------------------------------------------------------------------

NON_NEGATIVE = st.integers(min_value=0, max_value=200_000)
SIGNED = st.integers(min_value=-200_000, max_value=200_000)
FARM_RENT_AMOUNT = st.integers(min_value=-150_000, max_value=150_000)
PERSON_INCOME = st.fixed_dictionaries(
    {
        Concepts.YEARLY_EARNED_INCOME: NON_NEGATIVE,
        Concepts.SELF_EMPLOYMENT_INCOME: SIGNED,
        Concepts.INTEREST_INCOME: NON_NEGATIVE,
        Concepts.TAX_EXEMPT_INTEREST_INCOME: NON_NEGATIVE,
        Concepts.DIVIDEND_INCOME: NON_NEGATIVE,
        Concepts.QUALIFIED_DIVIDEND_INCOME: NON_NEGATIVE,
        LINE_7A: NON_NEGATIVE,
        Concepts.SHORT_TERM_CAPITAL_GAINS: SIGNED,
        Concepts.LONG_TERM_CAPITAL_GAINS: SIGNED,
        Concepts.PENSION_INCOME: NON_NEGATIVE,
        Concepts.SOCIAL_SECURITY_BENEFITS: NON_NEGATIVE,
        Concepts.UNEMPLOYMENT_INSURANCE_INCOME: NON_NEGATIVE,
        Concepts.RENTAL_INCOME: SIGNED,
    }
)


@st.composite
def households(draw):
    """A head, an optional spouse, and up to three dependents with every
    other Case income concept drawn; farm rent is added by each test."""
    head = _person(
        "person-1",
        "HeadOfHousehold",
        draw(st.integers(min_value=18, max_value=90)),
        **draw(PERSON_INCOME),
    )
    spouse = None
    if draw(st.booleans()):
        spouse = _person(
            "person-2",
            "Spouse",
            draw(st.integers(min_value=18, max_value=90)),
            **draw(PERSON_INCOME),
        )
    dependents = [
        _person(
            f"person-{index + 3}",
            draw(st.sampled_from(["Child", "Dependent"])),
            draw(st.integers(min_value=0, max_value=30)),
            **draw(PERSON_INCOME),
        )
        for index in range(draw(st.integers(min_value=0, max_value=3)))
    ]
    return head, spouse, dependents


def _household_case(head, spouse, dependents):
    return _case(head, *([spouse] if spouse is not None else []), *dependents)


def _filer_passive_basket(head, spouse):
    return sum(
        float(person.fact(Concepts.RENTAL_INCOME, 0) or 0)
        + float(person.fact(Concepts.FARM_RENT_INCOME, 0) or 0)
        for person in (head, spouse)
        if person is not None
    )


@PROPERTY_SETTINGS
@given(household=households(), head_rent=FARM_RENT_AMOUNT, spouse_rent=FARM_RENT_AMOUNT)
def test_property_filer_farm_rent_moves_exactly_its_axiom_inputs(
    household, head_rent, spouse_rent
) -> None:
    """Varying only the filers' farm rent changes, and changes by exactly
    the stated amounts: each filer's person_farm_rent_income (by that
    filer's amount), the 1411 rents input (by the filer sum), and Worksheet
    1 line 13 (by its floored change). Every other record and every
    relation is identical."""
    head, spouse, dependents = household
    spouse_rent = spouse_rent if spouse is not None else 0
    base_case = _household_case(head, spouse, dependents)
    varied_head = _with_farm_rent(head, head_rent)
    varied_spouse = _with_farm_rent(spouse, spouse_rent)
    varied_case = _household_case(varied_head, varied_spouse, dependents)
    base = attach_axiom_tax_inputs_to_case(base_case)
    varied = attach_axiom_tax_inputs_to_case(varied_case)

    line_13_change = max(0.0, _filer_passive_basket(varied_head, varied_spouse)) - (
        max(0.0, _filer_passive_basket(head, spouse))
    )
    expected = {
        ("person-1", PERSON_FARM_RENT_INPUT): head_rent,
        ("person-2", PERSON_FARM_RENT_INPUT): spouse_rent,
        ("tax_unit", NIIT_RENTS_INPUT): head_rent + spouse_rent,
        ("tax_unit", EITC_INVESTMENT_INCOME_INPUT): line_13_change,
    }

    assert varied.metadata["axiom_relations"] == base.metadata["axiom_relations"]
    changes = {}
    for before, after in zip(
        base.metadata["axiom_input_records"],
        varied.metadata["axiom_input_records"],
        strict=True,
    ):
        assert (before["name"], before["entity_id"]) == (
            after["name"],
            after["entity_id"],
        )
        if before != after:
            changes[(after["entity_id"], after["name"])] = (
                after["value"] - before["value"]
            )
    assert changes == {key: delta for key, delta in expected.items() if delta}


@PROPERTY_SETTINGS
@given(
    household=households(),
    rents=st.lists(FARM_RENT_AMOUNT, min_size=5, max_size=5),
)
def test_property_active_qbi_is_qbi_without_farm_rent(household, rents) -> None:
    """The 199A(i)(2) amount is the filers' netted QBI less farm rent, so on a
    return with no farm rent the two agree and no one's farm rent moves it."""
    head, spouse, dependents = household
    people = [head, *([spouse] if spouse is not None else []), *dependents]
    active = "active_qualified_business_income"
    without = _bridge(*people)
    expected = without.value("qualified_business_income")
    assert without.value(active) == pytest.approx(expected)
    with_rent = _bridge(
        *(_with_farm_rent(person, rent) for person, rent in zip(people, rents))
    )
    assert with_rent.value(active) == pytest.approx(expected)


@PROPERTY_SETTINGS
@given(
    household=households(),
    dependent_rent=st.lists(FARM_RENT_AMOUNT, min_size=3, max_size=3),
)
def test_property_dependents_farm_rent_reaches_only_their_input_and_the_hoh_test(
    household, dependent_rent
) -> None:
    """A dependent's Schedule E is on the dependent's own return: it moves
    only that dependent's person input and, through the 152(d) gross-income
    test, the filing-status inputs. No relation moves, and no TAXSIM or
    Tax-Calculator column other than MARS moves."""
    head, spouse, dependents = household
    base_case = _household_case(head, spouse, dependents)
    varied_dependents = [
        _with_farm_rent(dependent, amount)
        for dependent, amount in zip(dependents, dependent_rent)
    ]
    varied_case = _household_case(head, spouse, varied_dependents)

    base = _by_key(base_case)
    varied = _by_key(varied_case)
    assert set(base) == set(varied)
    assert (
        attach_axiom_tax_inputs_to_case(varied_case).metadata["axiom_relations"]
        == attach_axiom_tax_inputs_to_case(base_case).metadata["axiom_relations"]
    )
    changed = {key for key in base if base[key] != varied[key]}
    dependent_inputs = {
        (dependent.entity_id, PERSON_FARM_RENT_INPUT) for dependent in dependents
    }
    filing_status_inputs = {
        key for key in base if key[1].endswith("#input.filing_status")
    }
    assert changed <= dependent_inputs | filing_status_inputs
    if base[("tax_unit", FILING_STATUS_INPUT)] == (
        varied[("tax_unit", FILING_STATUS_INPUT)]
    ):
        assert changed <= dependent_inputs
    for dependent, amount in zip(dependents, dependent_rent):
        assert varied[(dependent.entity_id, PERSON_FARM_RENT_INPUT)] == amount

    base_taxsim = taxsim_input_for_case(base_case, taxsimid=1)
    varied_taxsim = taxsim_input_for_case(varied_case, taxsimid=1)
    assert varied_taxsim == base_taxsim
    base_taxcalc = taxcalc_input_for_case(base_case, record_id=1)
    varied_taxcalc = taxcalc_input_for_case(varied_case, record_id=1)
    assert {
        column
        for column in base_taxcalc
        if base_taxcalc[column] != varied_taxcalc[column]
    } <= {"MARS"}


@PROPERTY_SETTINGS
@given(household=households(), head_rent=FARM_RENT_AMOUNT, spouse_rent=FARM_RENT_AMOUNT)
def test_property_taxsim_otherprop_moves_by_exactly_the_filer_farm_rent(
    household, head_rent, spouse_rent
) -> None:
    head, spouse, dependents = household
    spouse_rent = spouse_rent if spouse is not None else 0
    base = taxsim_input_for_case(_household_case(head, spouse, dependents), taxsimid=1)
    varied = taxsim_input_for_case(
        _household_case(
            _with_farm_rent(head, head_rent),
            _with_farm_rent(spouse, spouse_rent),
            dependents,
        ),
        taxsimid=1,
    )
    delta = head_rent + spouse_rent

    assert set(varied) == set(base)
    assert {column for column in base if varied[column] != base[column]} == (
        {"otherprop"} if delta else set()
    )
    assert varied["otherprop"] - base["otherprop"] == delta


@PROPERTY_SETTINGS
@given(household=households(), head_rent=FARM_RENT_AMOUNT, spouse_rent=FARM_RENT_AMOUNT)
def test_property_taxcalc_farm_rent_is_e27200_and_inside_e02000(
    household, head_rent, spouse_rent
) -> None:
    """e27200 is the filers' farm rent and e02000 always contains it, so
    Tax-Calculator never grants QBID (qbinc reads e27200) on farm rent
    that AGI (ymod1 reads e02000) leaves out. Nothing else moves."""
    head, spouse, dependents = household
    spouse_rent = spouse_rent if spouse is not None else 0
    base = taxcalc_input_for_case(_household_case(head, spouse, dependents), record_id=1)
    varied = taxcalc_input_for_case(
        _household_case(
            _with_farm_rent(head, head_rent),
            _with_farm_rent(spouse, spouse_rent),
            dependents,
        ),
        record_id=1,
    )
    delta = head_rent + spouse_rent
    rental = sum(
        float(person.fact(Concepts.RENTAL_INCOME, 0) or 0)
        for person in (head, spouse)
        if person is not None
    )

    assert set(varied) == set(base)
    assert {column for column in base if varied[column] != base[column]} == (
        {"e02000", "e27200"} if delta else set()
    )
    assert base["e27200"] == 0
    assert varied["e27200"] == delta
    assert varied["e02000"] - varied["e27200"] == pytest.approx(rental)


@PROPERTY_SETTINGS
@given(
    household=households(),
    amounts=st.lists(FARM_RENT_AMOUNT, min_size=5, max_size=5),
)
def test_property_policyengine_inputs_carry_each_persons_farm_rent(
    household, amounts
) -> None:
    """Every PolicyEngine input path pins farm_rent_income per person
    exactly as the Case facts say (sign kept), and 0 where a person has
    none."""
    head, spouse, dependents = household
    people = [head, *([spouse] if spouse is not None else []), *dependents]
    people = [
        _with_farm_rent(person, amount) for person, amount in zip(people, amounts)
    ]
    case = _case(*people)
    expected = {
        person.entity_id: person.fact(Concepts.FARM_RENT_INCOME, 0) for person in people
    }
    runner = PolicyEngineRunner()

    situation = runner._build_situation_from_case(case)
    assert {
        name: inputs["farm_rent_income"] for name, inputs in situation["people"].items()
    } == {name: {2026: amount} for name, amount in expected.items()}

    calculator = runner._build_household_calculator_input_from_case(case)
    assert [person["farm_rent_income"] for person in calculator["people"]] == [
        expected[person.entity_id] for person in people
    ]

    person_rows = runner._policyengine_dataset_rows([case], ["income_tax"])[0]
    assert {row["person_id"]: row["farm_rent_income"] for row in person_rows} == {
        f"case_0__{name}": amount for name, amount in expected.items()
    }
