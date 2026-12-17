"""Section 1402(b) inputs on the Case surface, so 1401(a) SECA evaluates (#612).

26 USC 1402(b)(1), the self-employment income the 1401(a) tax reaches, is net
earnings from self-employment except "(1) in the case of the tax imposed by
section 1401(a), that part of the net earnings from self-employment which is
in excess of (i) an amount equal to the contribution and benefit base (as
determined under section 230 of the Social Security Act) which is effective
for the calendar year in which such taxable year begins, minus (ii) the amount
of the wages paid to such individual during such taxable years".

The pinned rulespec-us module (us/statutes/26/1402/b.yaml at ca2d424f, line
151, quoted in #612) computes that cap as
``contribution_and_benefit_base_effective_for_calendar_year_in_which_taxable_year_begins
- wages_paid_to_individual_during_taxable_year_for_section_1401_a``. The
projection must supply both on each filer. A missing module is a different
failure. The runner prunes absent targets before execution, while the
pinned engine rejects an unfiltered request with "unknown derived output".

The base is SSA's 2026 amount (90 FR 49047): "The OASDI contribution and
benefit base is $184,500 for remuneration paid in 2026 and self-employment
income earned in tax years beginning in 2026." It is the same constant the
bridge's own ``social_security_wage_base`` reads (#611), so the SECA tax and
its 164(f) deduction use one base.

Worked example (single, age 40, wages 50,000, Schedule C 20,000):

    net earnings from self-employment = 20,000 x (1 - 0.5 x 0.153) = 18,470
    3101(a)    6.2% x 50,000                              = 3,100.00
    3101(b)(1) 1.45% x 50,000                             =   725.00
    1401(a)    12.4% x min(18,470, 184,500 - 50,000)      = 2,290.28
    1401(b)(1) 2.9% x 18,470                              =   535.63

With wages 180,000 the 1401(a) cap binds: 12.4% x (184,500 - 180,000) =
558.00 (744.00 at the old 186,000).

The wages subtracted are the self-employed individual's. A joint return
where the head's Schedule C shows
100,000 (net earnings 92,350) and only the spouse earns wages of 150,000 keeps
the full 12.4% x 92,350 = 11,451.40; subtracting both spouses' wages would
have cut it to 12.4% x 34,500 = 4,278.00.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from bridge_formula import STATUTORY_SECA_VALUES, reader_for_case
from hypothesis import given, settings
from hypothesis import strategies as st

from axiom_oracles.adapters.axiom.tax_projection import (
    US_TAX_ORACLE_PROGRAM_RULES,
    _section_32_self_employment_earned_income,
    attach_axiom_tax_inputs_to_case,
)
from axiom_oracles.cli import _build_runner, _tax_oracle_imports_for_concepts
from axiom_oracles.core.case import Case, Concepts, Entity
from axiom_oracles.core.us_tax_parameters import (
    OASDI_CONTRIBUTION_AND_BENEFIT_BASE_2026,
)

PROPERTY_SETTINGS = settings(max_examples=200, deadline=None, derandomize=True)
BASE_INPUT = (
    "us:statutes/26/1402/b#input."
    "contribution_and_benefit_base_effective_for_calendar_year_in_which_taxable_year_begins"
)
WAGES_INPUT = (
    "us:statutes/26/1402/b#input."
    "wages_paid_to_individual_during_taxable_year_for_section_1401_a"
)
EMPLOYEE_FICA_TARGETS = (
    "us:statutes/26/3101/a#oasdi_wage_tax",
    "us:statutes/26/3101/b/1#hospital_insurance_wage_tax",
    "us:statutes/26/1401/a#old_age_survivors_and_disability_insurance_tax",
    "us:statutes/26/1401/b/1#self_employment_income_tax",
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


def _self_employed(wages, self_employment=20_000):
    return Case(
        case_id=f"seca-{wages}",
        period="2026",
        entities=(
            _person("person-1", "HeadOfHousehold", 40, **{
                Concepts.YEARLY_EARNED_INCOME: wages,
                Concepts.SELF_EMPLOYMENT_INCOME: self_employment,
            }),
        ),
    )


def _split_couple():
    # The head is self-employed; only the spouse earns wages.
    return Case(
        case_id="seca-split-couple",
        period="2026",
        entities=(
            _person("person-1", "HeadOfHousehold", 45, **{
                Concepts.SELF_EMPLOYMENT_INCOME: 100_000,
            }),
            _person("person-2", "Spouse", 44, **{
                Concepts.YEARLY_EARNED_INCOME: 150_000,
            }),
        ),
    )


def _person_inputs(case: Case, entity_id="person-1") -> dict[str, object]:
    projected = attach_axiom_tax_inputs_to_case(case)
    return {
        record["name"]: record["value"]
        for record in projected.metadata["axiom_input_records"]
        if record["entity_id"] == entity_id
    }


def test_projection_supplies_the_1402_b_base_and_wages() -> None:
    inputs = _person_inputs(_self_employed(50_000))

    assert inputs[BASE_INPUT] == 184_500
    assert inputs[WAGES_INPUT] == 50_000


def test_one_base_for_seca_and_its_deduction() -> None:
    """The 1402(b) base the SECA tax reads is the bridge's own wage base."""
    [wage_base] = [
        rule["versions"][0]["formula"]
        for rule in US_TAX_ORACLE_PROGRAM_RULES
        if rule["name"] == "social_security_wage_base"
    ]
    inputs = _person_inputs(_self_employed(50_000))

    assert inputs[BASE_INPUT] == OASDI_CONTRIBUTION_AND_BENEFIT_BASE_2026
    assert float(wage_base) == inputs[BASE_INPUT]


def test_the_cap_subtracts_the_self_employed_spouses_wages() -> None:
    assert _person_inputs(_split_couple())[WAGES_INPUT] == 0


_SELF_EMPLOYMENT = st.one_of(
    st.just(0.0), st.floats(min_value=-50_000, max_value=200_000, allow_nan=False)
)


@PROPERTY_SETTINGS
@given(
    head_wages=st.floats(min_value=0, max_value=400_000, allow_nan=False),
    head_se=_SELF_EMPLOYMENT,
    spouse=st.one_of(
        st.none(),
        st.tuples(
            st.floats(min_value=0, max_value=400_000, allow_nan=False),
            _SELF_EMPLOYMENT,
        ),
    ),
    dependent_wages=st.floats(min_value=0, max_value=100_000, allow_nan=False),
)
def test_1402_b_wages_are_the_self_employed_filers_wages(
    head_wages, head_se, spouse, dependent_wages
) -> None:
    """1402(b)(1)(B) subtracts the wages paid to the self-employed individual:
    a wage-only spouse's or a dependent's wages never shrink the cap."""
    people = [
        _person("head", "HeadOfHousehold", 45, **{
            Concepts.YEARLY_EARNED_INCOME: head_wages,
            Concepts.SELF_EMPLOYMENT_INCOME: head_se,
        })
    ]
    filers = [(head_wages, head_se)]
    if spouse is not None:
        people.append(
            _person("spouse", "Spouse", 44, **{
                Concepts.YEARLY_EARNED_INCOME: spouse[0],
                Concepts.SELF_EMPLOYMENT_INCOME: spouse[1],
            })
        )
        filers.append(spouse)
    people.append(
        _person("child", "Child", 16, **{
            Concepts.YEARLY_EARNED_INCOME: dependent_wages,
            Concepts.SELF_EMPLOYMENT_INCOME: 5_000,
        })
    )
    case = Case(case_id="seca-wages", period="2026", entities=tuple(people))
    for name, (wages, _) in zip(("head", "spouse"), filers):
        inputs = _person_inputs(case, name)
        assert inputs[WAGES_INPUT] == wages
        assert inputs[BASE_INPUT] == OASDI_CONTRIBUTION_AND_BENEFIT_BASE_2026
    assert WAGES_INPUT not in _person_inputs(case, "child")


@PROPERTY_SETTINGS
@given(filers=st.lists(
    st.tuples(st.integers(0, 250_000), st.integers(-50_000, 300_000)),
    min_size=1, max_size=2,
))
def test_section_32_and_bridge_take_the_same_filer_deductions(filers) -> None:
    case = _family("generated", *filers, child=(100_000, 10_000))
    reader = reader_for_case(
        attach_axiom_tax_inputs_to_case(case),
        US_TAX_ORACLE_PROGRAM_RULES,
        values=STATUTORY_SECA_VALUES,
    )
    deductions = []
    for person, (wages, profit) in zip(case.entities, filers):
        deduction = profit - _section_32_self_employment_earned_income(profit, wages)
        assert reader.value(
            "person_self_employment_tax_ald_for_qbid", person.entity_id
        ) == pytest.approx(deduction, abs=1e-8)
        deductions.append(deduction)
    total = sum(deductions)
    assert reader.value("self_employment_tax_ald_for_agi") == pytest.approx(total)
    assert reader.value("self_employment_1401_taxes") == pytest.approx(2 * total)
    assert reader.value("taxable_earned_income_under_section_32") == pytest.approx(
        max(0, sum(w + p for w, p in filers) - total), abs=1e-8
    )


def _family(name, *filers, child=None):
    people = [
        _person(role, role, 40, **{
            Concepts.YEARLY_EARNED_INCOME: wages,
            Concepts.SELF_EMPLOYMENT_INCOME: profit,
        })
        for role, (wages, profit) in zip(("HeadOfHousehold", "Spouse"), filers)
    ]
    if child:
        people.append(_person("child", "Child", 16, **{
            Concepts.YEARLY_EARNED_INCOME: child[0],
            Concepts.SELF_EMPLOYMENT_INCOME: child[1],
        }))
    return Case(case_id=name, period="2026", entities=tuple(people))


def test_the_composed_program_imports_the_1401_a_tax() -> None:
    """The runner would filter the target if the 1401(a) import were absent."""
    imports = _tax_oracle_imports_for_concepts(("us:tax/payroll#employee_fica",))

    assert "us:statutes/26/1401/a" in imports


_NONRESIDENT = "individual_is_nonresident_alien"
_AGREEMENT = "agreement_under_social_security_act_section_233_provides_for_individual"
_TERRITORY = (
    "individual_is_not_united_states_citizen_and_resident_of_"
    "puerto_rico_virgin_islands_guam_or_american_samoa"
)
_SECTION_1402 = "us:statutes/26/1402/b#input."


def _nonresident(*, agreement=False, territory=False):
    return replace(
        _self_employed(0), case_id="nonresident",
        metadata={"axiom_tax_unit_inputs": {
            _NONRESIDENT: True, _AGREEMENT: agreement, _TERRITORY: territory,
        }},
    )


def _mixed_coverage():
    case = _family("mixed", (0, 20_000), (0, 20_000))
    head, spouse = case.entities
    head = replace(head, facts={**head.facts, _SECTION_1402 + _NONRESIDENT: True})
    return replace(case, entities=(head, spouse))


@PROPERTY_SETTINGS
@given(agreement=st.booleans(), territory=st.booleans(), wages=st.integers(0, 200_000))
def test_coverage_controls_both_earned_income_adjustments(agreement, territory, wages):
    case = _nonresident(agreement=agreement, territory=territory)
    projected = attach_axiom_tax_inputs_to_case(
        replace(case, entities=_self_employed(wages).entities)
    )
    inputs = {
        r["name"].split("#input.")[-1]: r["value"]
        for r in projected.metadata["axiom_input_records"] if r["entity_id"] == "tax_unit"
    }
    deduction = 0
    if agreement or territory:
        deduction = (0.124 * min(18_470, max(0, 184_500 - wages)) + 0.029 * 18_470) / 2
    assert inputs["taxpayer_earned_income_for_cdcc"] == pytest.approx(wages + 20_000 - deduction)
    assert inputs["net_earnings_from_self_employment_after_self_employment_tax_deduction"] == (
        pytest.approx(20_000 - deduction)
    )


@pytest.fixture(scope="module")
def engine_fica() -> dict[str, dict]:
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
            ("us:tax/payroll#employee_fica",),
            axiom_engine_binary=binary,
        )
        cases = [
            attach_axiom_tax_inputs_to_case(case)
            for case in (
                _nonresident(),
                replace(_nonresident(agreement=True), case_id="agreement"),
                replace(_nonresident(territory=True), case_id="territory"),
                _mixed_coverage(),
                _self_employed(50_000),
                _self_employed(180_000),
                _split_couple(),
                _family("two-bases", (95_000, 10_000), (80_000, 10_000)),
                _family("two-exemptions", (0, 300), (0, 300)),
                _family("dependent", (50_000, 0), child=(0, 10_000)),
                _family("working-child", (50_000, 0), child=(100_000, 10_000)),
                _family("offset", (5_000, 400), (0, -400), child=(0, 0)),
                _family("high-wages", (190_000, 0)),
                _family("no-wages", (0, 20_000)),
                replace(
                    _family("separate", (50_000, 20_000)),
                    facts={Concepts.MARRIED_FILING_SEPARATELY: True},
                ),
            )
        ]
        results = runner.run_cases(cases, [
            *EMPLOYEE_FICA_TARGETS, "adjusted_gross_income", "us:statutes/26/32#eitc",
            "us:tax/oracle-bridge#ctc_social_security_tax",
            "us:tax/oracle-bridge#self_employment_tax_ald_for_agi",
            "us:tax/oracle-bridge#taxable_earned_income_under_section_32",
        ])
    values = {}
    for result in results:
        assert not result.errors, result.errors
        values[result.household_id] = result.values
    return values


@pytest.mark.parametrize(
    ("case_id", "expected"),
    [
        ("two-bases", (10_850, 2_537.50, 2_290.28, 535.63)),
        ("two-exemptions", (0, 0, 0, 0)),
        ("dependent", (3_100, 725, 0, 0)),
        ("working-child", (3_100, 725, 0, 0)),
        ("offset", (310, 72.50, 0, 0)),
        ("high-wages", (11_439, 2_755, 0, 0)),
        ("no-wages", (0, 0, 2_290.28, 535.63)),
        ("separate", (3_100, 725, 2_290.28, 535.63)),
        pytest.param(
            "seca-50000", (3_100.00, 725.00, 2_290.28, 535.63), id="below-base"
        ),
        pytest.param(
            "seca-180000", (11_160.00, 2_610.00, 558.00, 535.63), id="cap-binds"
        ),
        pytest.param(
            "seca-split-couple",
            (9_300.00, 2_175.00, 11_451.40, 2_678.15),
            id="spouse-wages-do-not-cap",
        ),
    ],
)
def test_engine_returns_all_four_employee_fica_components(
    engine_fica, case_id, expected
) -> None:
    """A missing component fails here instead of turning a suite's rows into
    ``missing_left``."""
    values = engine_fica[case_id]
    for target, amount in zip(EMPLOYEE_FICA_TARGETS, expected, strict=True):
        assert target in values, f"{target} missing"
        assert values[target] == pytest.approx(amount, abs=0.01), target
    assert values["us:tax/oracle-bridge#ctc_social_security_tax"] == pytest.approx(
        sum(expected[:2]) + sum(expected[2:]) / 2, abs=0.01
    )


def test_engine_dependent_profit_does_not_reduce_parent_agi(engine_fica):
    assert engine_fica["dependent"]["adjusted_gross_income"] == 50_000


def test_engine_exempt_profit_nets_against_loss_without_deduction(engine_fica):
    assert engine_fica["offset"]["us:statutes/26/32#eitc"] == 1_700


@pytest.mark.parametrize("name", ["nonresident", "mixed", "agreement", "territory"])
def test_engine_deducts_only_covered_self_employment_tax(engine_fica, name):
    values = engine_fica[name]
    profit = 40_000 if name == "mixed" else 20_000
    oasdi, medicare = (0, 0) if name == "nonresident" else (2_290.28, 535.63)
    assert values[EMPLOYEE_FICA_TARGETS[2]] == pytest.approx(oasdi)
    assert values[EMPLOYEE_FICA_TARGETS[3]] == pytest.approx(medicare)
    deduction = (oasdi + medicare) / 2
    assert values["us:tax/oracle-bridge#self_employment_tax_ald_for_agi"] == pytest.approx(deduction)
    assert values["adjusted_gross_income"] == pytest.approx(profit - deduction)
    assert values["us:tax/oracle-bridge#taxable_earned_income_under_section_32"] == (
        pytest.approx(profit - deduction)
    )
