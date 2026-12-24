"""Tests for the declarative ECPS-to-input mapping loader.

These tests pin down the contract the YAML mapping table promises to the
generic projector: which slots get resolved, which mapper kinds are
supported, and how the household-level aggregation reads people facts.
The mapping itself is data — these tests guard the loader behaviour.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from axiom_oracles.adapters.axiom.generic_inputs import project_case_inputs
from axiom_oracles.adapters.axiom.populace_mapping_loader import (
    _DEFAULT_MAPPING_PATH,
    _build_derived_mapper,
    _first_matching_rule,
    load_populace_mapping_for_program,
)
from axiom_oracles.core.case import Concepts


def _program(inputs: list[str]) -> dict:
    """Build a minimal compiled-program shape with the given input slots.

    Mirrors the real compose output: ``derived`` is a list, each entry has
    ``entity`` and an ``expr`` tree whose leaves are ``input_check`` nodes.
    """
    return {
        "derived": [
            {
                "name": "out",
                "entity": "Household",
                "dtype": "judgment",
                "expr": {
                    "kind": "all_of",
                    "checks": [{"kind": "input", "name": name} for name in inputs],
                },
            }
        ]
    }


@pytest.fixture
def custom_yaml(tmp_path: Path) -> Path:
    path = tmp_path / "mapping.yaml"
    path.write_text(
        """
mappings:
  - match: { kind: exact, value: household_size }
    scope: household
    source: { kind: derived, transform: hh_size }
  - match: { kind: substring, value: monthly_income }
    scope: household
    source:
      kind: derived
      transform: monthly
      from_facts: [YEARLY_EARNED_INCOME]
      aggregate: sum_over_people
  - match: { kind: exact, value: member_is_us_citizen }
    scope: person
    source: { kind: constant, value: true }
  - match: { kind: exact, value: member_age }
    scope: person
    source: { kind: fact, name: PERSON_AGE, cast: int }
  - match: { kind: exact, value: in_target_county }
    scope: household
    source:
      kind: derived
      transform: scope_geoid_in
      geoids: ["36047", "36059"]
  - match: { kind: exact, value: all_people_with_assistance }
    scope: household
    source:
      kind: derived
      transform: all_people_any_positive
      from_facts: [SSI_BENEFITS, TANF_BENEFITS]
""".strip()
    )
    return path


def test_loader_resolves_only_matching_slots(custom_yaml: Path) -> None:
    program = _program(
        ["household_size", "monthly_income", "member_is_us_citizen", "unrelated_slot"]
    )
    mapping = load_populace_mapping_for_program(program, mapping_path=custom_yaml)
    assert set(mapping) == {
        "household_size",
        "monthly_income",
        "member_is_us_citizen",
    }


def test_hh_size_uses_people_list(custom_yaml: Path) -> None:
    program = _program(["household_size"])
    mapping = load_populace_mapping_for_program(program, mapping_path=custom_yaml)
    case_facts = {"__people__": [{}, {}, {}]}
    assert mapping["household_size"](case_facts, None) == 3


def test_monthly_aggregation_sums_over_people(custom_yaml: Path) -> None:
    program = _program(["monthly_income"])
    mapping = load_populace_mapping_for_program(program, mapping_path=custom_yaml)
    case_facts = {
        "__people__": [
            {Concepts.YEARLY_EARNED_INCOME: 24000},
            {Concepts.YEARLY_EARNED_INCOME: 12000},
        ]
    }
    assert mapping["monthly_income"](case_facts, None) == pytest.approx(3000.0)


def test_constant_source_ignores_facts(custom_yaml: Path) -> None:
    program = _program(["member_is_us_citizen"])
    mapping = load_populace_mapping_for_program(program, mapping_path=custom_yaml)
    assert mapping["member_is_us_citizen"]({}, {}) is True


def test_fact_source_reads_person_scope_and_casts(custom_yaml: Path) -> None:
    program = _program(["member_age"])
    mapping = load_populace_mapping_for_program(program, mapping_path=custom_yaml)
    value = mapping["member_age"]({}, {Concepts.PERSON_AGE: 30.0})
    assert value == 30 and isinstance(value, int)


def test_scope_geoid_in_reads_case_metadata(custom_yaml: Path) -> None:
    program = _program(["in_target_county"])
    mapping = load_populace_mapping_for_program(program, mapping_path=custom_yaml)

    assert (
        mapping["in_target_county"](
            {"__metadata__": {"scope": {"type": "census_county", "geoid": "36047"}}},
            None,
        )
        is True
    )
    assert (
        mapping["in_target_county"](
            {"__metadata__": {"scope": {"type": "census_county", "geoid": "06037"}}},
            None,
        )
        is False
    )


def test_all_people_any_positive_requires_each_person_to_have_a_listed_fact(
    custom_yaml: Path,
) -> None:
    program = _program(["all_people_with_assistance"])
    mapping = load_populace_mapping_for_program(program, mapping_path=custom_yaml)

    assert (
        mapping["all_people_with_assistance"](
            {
                "__people__": [
                    {Concepts.SSI_BENEFITS: 1},
                    {Concepts.TANF_BENEFITS: 1},
                ]
            },
            None,
        )
        is True
    )
    assert (
        mapping["all_people_with_assistance"](
            {
                "__people__": [
                    {Concepts.SSI_BENEFITS: 1},
                    {},
                ]
            },
            None,
        )
        is False
    )


def test_default_yaml_loads_against_ca_program(tmp_path: Path) -> None:
    """Sanity check: the shipped YAML resolves at least the slots we
    deliberately added entries for (household_size, member_age, etc.).
    The exact count of matches will change as the table grows; we only
    assert the floor here so the test stays useful through additions."""
    program = _program(
        [
            "household_size",
            "member_age",
            "member_is_us_citizen",
            "snap_gross_monthly_income",
            "snap_gross_monthly_earned_income",
            "snap_total_monthly_unearned_income",
            "state_agency_rounds_thirty_percent_net_income_up",
        ]
    )
    mapping = load_populace_mapping_for_program(program)
    assert {
        "household_size",
        "member_age",
        "member_is_us_citizen",
        "snap_gross_monthly_income",
        "snap_gross_monthly_earned_income",
        "snap_total_monthly_unearned_income",
        "state_agency_rounds_thirty_percent_net_income_up",
    }.issubset(mapping)


_SNAP_AMOUNT = "snap_gross_monthly_earned_income"
_SNAP_EARNINGS = "household_has_earned_income_budgeted_for_snap"
_ARIZONA_AMOUNT = "gross_countable_earned_income"


@pytest.fixture(scope="module")
def snap_earnings_mapping():
    return load_populace_mapping_for_program(
        _program([_SNAP_AMOUNT, _SNAP_EARNINGS, _ARIZONA_AMOUNT])
    )


@pytest.mark.parametrize(
    "people, monthly, expected",
    [
        ([{Concepts.YEARLY_EARNED_INCOME: 1200}], 100, True),
        ([{Concepts.SELF_EMPLOYMENT_INCOME: 1200}], 60, True),
        ([{}, {Concepts.YEARLY_EARNED_INCOME: 1200}], 100, True),
        ([{Concepts.YEARLY_EARNED_INCOME: 0}], 0, False),
        ([{Concepts.SSI_BENEFITS: 1200}], 0, False),
        ([{Concepts.SOCIAL_SECURITY_BENEFITS: 1200}], 0, False),
        ([{Concepts.PENSION_INCOME: 1200}], 0, False),
        ([{Concepts.UNEMPLOYMENT_INSURANCE_INCOME: 1200}], 0, False),
        ([], 0, False),
        ([{}], 0, False),
        pytest.param(
            [
                {
                    Concepts.YEARLY_EARNED_INCOME: 10_000,
                    Concepts.SELF_EMPLOYMENT_INCOME: -12_000,
                }
            ],
            833.33,
            True,
            id="loss-smaller-than-wages",
        ),
        pytest.param(
            [
                {
                    Concepts.YEARLY_EARNED_INCOME: 5_000,
                    Concepts.SELF_EMPLOYMENT_INCOME: -12_000,
                }
            ],
            416.67,
            True,
            id="loss-larger-than-wages",
        ),
        pytest.param(
            [{Concepts.SELF_EMPLOYMENT_INCOME: -12_000}], 0, False, id="loss-only"
        ),
        pytest.param(
            [
                {Concepts.SELF_EMPLOYMENT_INCOME: 12_000},
                {Concepts.SELF_EMPLOYMENT_INCOME: -2_000},
            ],
            500,
            True,
            id="two-businesses-net",
        ),
    ],
)
def test_snap_budgeted_earnings(snap_earnings_mapping, people, monthly, expected):
    facts = {"__people__": people}
    assert snap_earnings_mapping[_SNAP_AMOUNT](facts, None) == monthly
    assert snap_earnings_mapping[_ARIZONA_AMOUNT](facts, None) == monthly
    assert snap_earnings_mapping[_SNAP_EARNINGS](facts, None) is expected


@pytest.mark.parametrize(
    "source", [{"transform": "sum", "aggregate": "sum_over_people"}, {"transform": "monthly"}]
)
def test_loss_floor_is_refused_where_it_would_be_ignored(source):
    fact = {"fact": "SELF_EMPLOYMENT_INCOME", "floor_household_loss": True}
    with pytest.raises(ValueError, match="floor_household_loss"):
        _build_derived_mapper("household", {**source, "from_facts": [fact]})


def test_snap_earnings_follow_scaled_total(snap_earnings_mapping):
    hypothesis = pytest.importorskip("hypothesis")
    from hypothesis import strategies as st

    person = st.fixed_dictionaries(
        {
            Concepts.YEARLY_EARNED_INCOME: st.integers(0, 200_000),
            Concepts.SELF_EMPLOYMENT_INCOME: st.integers(-200_000, 200_000),
        }
    )

    @hypothesis.given(st.lists(person, max_size=4))
    def check(people):
        annual_cents = 100 * sum(
            p[Concepts.YEARLY_EARNED_INCOME] for p in people
        ) + 60 * max(0, sum(p[Concepts.SELF_EMPLOYMENT_INCOME] for p in people))
        facts = {"__people__": people}
        monthly = snap_earnings_mapping[_SNAP_AMOUNT](facts, None)
        earned = snap_earnings_mapping[_SNAP_EARNINGS](facts, None)
        assert earned is (annual_cents > 0)
        if monthly != 0:
            assert earned is (monthly > 0)

    check()


def test_snap_earnings_rule_only_changes_its_exact_slot():
    rules = yaml.safe_load(_DEFAULT_MAPPING_PATH.read_text())["mappings"]
    added = _first_matching_rule(_SNAP_EARNINGS, rules)
    assert added["match"] == {"kind": "exact", "value": _SNAP_EARNINGS}
    previous = [rule for rule in rules if rule is not added]
    assert _first_matching_rule(_SNAP_EARNINGS, previous) is None

    cases = Path(__file__).resolve().parents[1] / "dashboard/public/data/cases"
    names = {
        slot.split("#input.")[-1]
        for index in cases.glob("*-snap-ecps/index.json")
        for slot in json.loads(index.read_text()).get("input_slots", [])
    }
    assert _SNAP_EARNINGS in names
    for name in names - {_SNAP_EARNINGS}:
        assert _first_matching_rule(name, rules) is _first_matching_rule(
            name, previous
        ), name


def test_existing_positive_rules_keep_unscaled_answers():
    rent = [
        "household_has_verified_rental_obligation",
        "budgetary_unit_has_obligation_to_pay_shelter_cost",
    ]
    ssi = [
        "person_receives_ssi_benefits",
        "person_is_receiving_or_deemed_receiving_ssi",
        "person_is_ssi_beneficiary_or_deemed_ssi_beneficiary",
    ]
    exempt = "assistance_unit_is_exempt"
    reports = "reports_earned_income"
    both = "unit_has_both_earned_and_unearned_income"
    mapping = load_populace_mapping_for_program(
        _program([*rent, *ssi, exempt, reports, both])
    )
    for amount in (-1, 0, 1):
        person = {Concepts.SSI_BENEFITS: amount, Concepts.YEARLY_EARNED_INCOME: amount}
        facts = {Concepts.RENT_PAID: amount, "__people__": [person]}
        for name in ssi:
            assert mapping[name](facts, person) is (amount > 0)
        for name in [*rent, exempt, reports, both]:
            assert mapping[name](facts, None) is (amount > 0)

    # The existing reporting rule still counts the whole loss.
    facts = {
        "__people__": [
            {
                Concepts.YEARLY_EARNED_INCOME: 10_000,
                Concepts.SELF_EMPLOYMENT_INCOME: -12_000,
            }
        ]
    }
    assert mapping[reports](facts, None) is False


def test_default_yaml_maps_snap_income_slots_separately() -> None:
    program = _program(
        [
            "snap_gross_monthly_earned_income",
            "snap_total_monthly_unearned_income",
            "snap_gross_monthly_income",
            "state_agency_rounds_thirty_percent_net_income_up",
        ]
    )
    mapping = load_populace_mapping_for_program(program)
    case_facts = {
        "__people__": [
            {
                Concepts.YEARLY_EARNED_INCOME: 24_000,
                Concepts.SELF_EMPLOYMENT_INCOME: 6_000,
                Concepts.TANF_BENEFITS: 6_000,
                Concepts.SSI_BENEFITS: 3_000,
                Concepts.SOCIAL_SECURITY_BENEFITS: 12_000,
                Concepts.INTEREST_INCOME: 120,
            },
            {
                Concepts.YEARLY_EARNED_INCOME: 12_000,
                Concepts.UNEMPLOYMENT_INSURANCE_INCOME: 2_400,
                Concepts.DIVIDEND_INCOME: 240,
            },
        ]
    }

    # Earned income counts wages plus self-employment net of production
    # costs (7 CFR 273.9(b)(1)(ii); 0.6 netting matching the oracle):
    # 12000/12 + 0.6*6000/12 = 1000 + 300 per person over 3 people... see
    # fixture: single person 12000 wages + 6000 SE -> 1000 + 300 = 1300;
    # fixture people sum to 3300.
    assert mapping["snap_gross_monthly_earned_income"](case_facts, None) == 3300
    assert mapping["snap_total_monthly_unearned_income"](case_facts, None) == 1980
    assert mapping["snap_gross_monthly_income"](case_facts, None) == 4980
    assert mapping["state_agency_rounds_thirty_percent_net_income_up"](
        case_facts, None
    ) is True


@pytest.mark.parametrize("couple", [False, True])
def test_ssi_rental_losses_do_not_free_the_general_exclusion(couple) -> None:
    unearned = "annual_income_not_paid_on_basis_of_need"
    earned = "earned_income_not_excluded_by_preceding_paragraphs"
    joint = "individual_and_spouse_income_not_excluded_pursuant_to_section_1382a_b"
    mapping = load_populace_mapping_for_program(_program([unearned, earned, joint]))
    for rent in (0, -240):
        person = {
            Concepts.PERSON_AGE: 70,
            Concepts.YEARLY_EARNED_INCOME: 12_000,
            Concepts.PENSION_INCOME: 240,
            Concepts.RENTAL_INCOME: rent,
        }
        if couple:
            person["__others__"] = [{Concepts.PERSON_AGE: 68}]
            countable = mapping[joint]({}, person)
        else:
            countable = max(0, mapping[unearned]({}, person) - 240) + (
                max(0, mapping[earned]({}, person) - 780) / 2
            )
        assert countable == 5_610
        assert mapping[unearned]({}, person) == 240


@pytest.mark.parametrize(
    "income", [Concepts.TAX_EXEMPT_INTEREST_INCOME, Concepts.YEARLY_EARNED_INCOME]
)
def test_medicaid_excludes_nonfiling_child_income_but_keeps_household_size(income):
    slot = "household_income_as_fraction_of_fpl"
    ratio = load_populace_mapping_for_program(_program([slot]))[slot]
    parent = {
        Concepts.HOUSEHOLD_RELATION: "HeadOfHousehold",
        Concepts.YEARLY_EARNED_INCOME: 28_000,
    }
    child = {
        Concepts.HOUSEHOLD_RELATION: "Child",
        Concepts.PERSON_AGE: 8,
        income: 3_000,
    }
    assert ratio({"__people__": [parent, child]}, None) == round(28_000 / 21_640, 6)


def _medicaid_ratio_program():
    return {
        "derived": [
            {
                "entity": "Person",
                "dtype": "decimal",
                "expr": {"kind": "input", "name": "household_income_as_fraction_of_fpl"},
            }
        ]
    }


def test_medicaid_fpl_uses_each_persons_tax_unit():
    program = _medicaid_ratio_program()
    people = [
        {
            Concepts.TAX_UNIT_ID: unit,
            Concepts.TAX_UNIT_RELATION: role,
            Concepts.YEARLY_EARNED_INCOME: income,
        }
        for unit, role, income in [
            (0, "Dependent", 5_000),
            (1, "HeadOfHousehold", 50_000),
            (0, "HeadOfHousehold", 18_000),
            (0, "Spouse", 2_000),
        ]
    ]
    records = project_case_inputs(
        compiled_program=program,
        ecps_mapping=load_populace_mapping_for_program(program),
        household_id="household",
        person_ids=["dependent", "other", "head", "spouse"],
        case_facts={"__people__": people},
        person_facts=people,
    )
    family = round(20_000 / 27_320, 6)
    assert {record.entity_id: record.value for record in records} == {
        "dependent": family,
        "other": round(50_000 / 15_960, 6),
        "head": family,
        "spouse": family,
    }


def test_medicaid_fpl_is_invariant_to_other_tax_units():
    hypothesis = pytest.importorskip("hypothesis")
    from hypothesis import strategies as st

    ratio = load_populace_mapping_for_program(_medicaid_ratio_program())[
        "household_income_as_fraction_of_fpl"
    ]

    @hypothesis.given(st.lists(st.integers(0, 250_000), min_size=1, max_size=5))
    def check(incomes):
        person = {
            Concepts.TAX_UNIT_ID: 0,
            Concepts.TAX_UNIT_RELATION: "HeadOfHousehold",
            Concepts.YEARLY_EARNED_INCOME: 12_000,
        }
        others = [
            {
                Concepts.TAX_UNIT_ID: i,
                Concepts.TAX_UNIT_RELATION: "HeadOfHousehold",
                Concepts.YEARLY_EARNED_INCOME: income,
            }
            for i, income in enumerate(incomes, 1)
        ]
        assert ratio({"__people__": [*others, person]}, person) == ratio(
            {"__people__": [person]}, person
        )

    check()


@pytest.mark.parametrize(
    ("taxable", "exempt", "monthly"),
    [(1_200, 0, 350), (0, 1_200, 350), (1_200, 600, 400)],
)
def test_florida_snap_keeps_interest_in_gross_without_mapping_an_exclusion(
    taxable, exempt, monthly
):
    gross = "snap_total_monthly_unearned_income"
    excluded = "us:regulations/7-cfr/273/10#input.snap_income_exclusions"
    mapping = load_populace_mapping_for_program(_program([gross, excluded]))
    facts = {
        "__metadata__": {"scope": {"type": "census_county", "geoid": "12086"}},
        "__people__": [
            {Concepts.INTEREST_INCOME: taxable, Concepts.YEARLY_EARNED_INCOME: 12_000},
            {
                Concepts.TAX_EXEMPT_INTEREST_INCOME: exempt,
                Concepts.PENSION_INCOME: 2_400,
                Concepts.SSI_BENEFITS: 600,
            },
        ],
    }
    assert mapping[gross](facts, None) == monthly
    assert excluded not in mapping


@pytest.mark.parametrize(
    ("explicit", "expected"), [({}, 0), ({"snap_income_exclusions": 15}, 15)]
)
def test_california_snap_exclusions_use_explicit_facts_or_default(explicit, expected):
    excluded = "us:regulations/7-cfr/273/10#input.snap_income_exclusions"
    program = {
        "derived": [
            {
                "entity": "Household",
                "dtype": "decimal",
                "expr": {"kind": "input", "name": excluded},
            }
        ]
    }
    [record] = project_case_inputs(
        compiled_program=program,
        ecps_mapping=load_populace_mapping_for_program(program),
        household_id="household",
        person_ids=["head"],
        case_facts={
            "__metadata__": {"scope": {"type": "census_state", "geoid": "06"}},
            "__people__": [{Concepts.INTEREST_INCOME: 1_200}],
            **explicit,
        },
    )
    assert record.value == expected


@pytest.mark.parametrize(
    "interest", [Concepts.INTEREST_INCOME, Concepts.TAX_EXEMPT_INTEREST_INCOME]
)
def test_mfip_positive_interest_survives_rental_and_other_losses(interest):
    slot = "unit_has_earned_income_only"
    earned_only = load_populace_mapping_for_program(_program([slot]))[slot]
    for loss in (Concepts.RENTAL_INCOME, Concepts.PENSION_INCOME):
        person = {Concepts.YEARLY_EARNED_INCOME: 12_000, interest: 1_200, loss: -1_200}
        assert earned_only({"__people__": [person]}, None) is False


def test_mfip_treats_rent_as_self_employment():
    earned = "net_earned_income_in_budget_month"
    unearned = "unearned_income_in_budget_month"
    mapping = load_populace_mapping_for_program(
        _program(
            [
                earned,
                unearned,
                "unit_has_earned_income_only",
                "unit_receives_unearned_income_only",
            ]
        )
    )
    facts = {"__people__": [{Concepts.RENTAL_INCOME: 12_000}]}
    assert mapping["unit_has_earned_income_only"](facts, None) is True
    assert mapping["unit_receives_unearned_income_only"](facts, None) is False
    assert mapping[earned](facts, None) == (1_000 - 65) / 2
    assert mapping[unearned](facts, None) == 0


@pytest.mark.parametrize("interest", [0, 500])
def test_mfip_offsetting_business_and_rent_leave_only_interest(interest):
    person = {
        Concepts.SELF_EMPLOYMENT_INCOME: 1_200,
        Concepts.RENTAL_INCOME: -1_200,
        Concepts.INTEREST_INCOME: interest,
    }
    expected = {
        "net_earned_income_in_budget_month": 0,
        "unearned_income_in_budget_month": round(interest / 12, 2),
        "unit_receives_no_income_other_than_mfip": interest == 0,
        "unit_receives_unearned_income_only": interest > 0,
        "unit_has_earned_income_only": False,
        "unit_has_both_earned_and_unearned_income": False,
    }
    mapping = load_populace_mapping_for_program(_program(list(expected)))
    facts = {"__people__": [person]}
    assert {slot: mapping[slot](facts, None) for slot in expected} == expected


def test_mfip_business_loss_offsets_only_the_same_persons_rent():
    slot = "net_earned_income_in_budget_month"
    earned = load_populace_mapping_for_program(_program([slot]))[slot]
    rent = {Concepts.RENTAL_INCOME: 2_000}
    loss = {Concepts.SELF_EMPLOYMENT_INCOME: -500}
    assert earned({"__people__": [rent, loss]}, None) == round((2_000 / 12 - 65) / 2, 2)
    assert earned({"__people__": [rent | loss]}, None) == (1_500 / 12 - 65) / 2


def test_mfip_losses_preserve_wages_and_only_actual_earners_get_a_disregard():
    slot = "net_earned_income_in_budget_month"
    earned = load_populace_mapping_for_program(_program([slot]))[slot]
    worker = {
        Concepts.YEARLY_EARNED_INCOME: 12_000,
        Concepts.SELF_EMPLOYMENT_INCOME: -3_000,
    }
    other = {Concepts.SELF_EMPLOYMENT_INCOME: 1_200, Concepts.RENTAL_INCOME: -1_200}
    assert earned({"__people__": [worker]}, None) == (1_000 - 65) / 2
    assert earned({"__people__": [worker, other]}, None) == (1_000 - 65) / 2


def test_default_yaml_maps_ecps_snap_cases_as_non_initial_months() -> None:
    program = _program(["household_initial_month"])
    mapping = load_populace_mapping_for_program(program)

    assert mapping["household_initial_month"]({}, None) is False


def test_default_yaml_leaves_calfresh_pub_275_household_facts_unmapped() -> None:
    # axiom-compose preserves these two leaves as bare compiled input names;
    # qualification happens only after the population mapping is resolved.
    issued = "household_was_issued_pub_275"
    online_access = "household_has_online_access_to_pub_275"
    mapping = load_populace_mapping_for_program(_program([issued, online_access]))

    assert issued not in mapping
    assert online_access not in mapping


def test_default_yaml_maps_snap_utility_allowance_projection_assumptions() -> None:
    program = _program(
        [
            "household_has_heating_and_cooling_costs_separate_from_rent_or_mortgage",
            "household_incurs_heating_or_cooling_expenses_separately_from_rent_or_mortgage",
            "household_in_public_housing_unit_with_central_utility_meters_charged_only_for_excess_heating_or_cooling_costs",
            "liheaa_or_similar_energy_assistance_payment_received_or_made_on_household_behalf_in_current_month_or_immediately_preceding_twelve_months",
            "liheaa_or_similar_energy_assistance_annual_payment_amount",
            "limited_utility_allowance_utility_count",
            "state_agency_mandates_use_of_standard_utility_allowances_under_paragraph_g",
        ]
    )
    mapping = load_populace_mapping_for_program(program)

    assert (
        mapping[
            "household_has_heating_and_cooling_costs_separate_from_rent_or_mortgage"
        ]({}, None)
        is True
    )
    assert (
        mapping[
            "household_incurs_heating_or_cooling_expenses_separately_from_rent_or_mortgage"
        ]({}, None)
        is True
    )
    assert (
        mapping[
            "household_in_public_housing_unit_with_central_utility_meters_charged_only_for_excess_heating_or_cooling_costs"
        ]({}, None)
        is False
    )
    assert (
        mapping[
            "liheaa_or_similar_energy_assistance_payment_received_or_made_on_household_behalf_in_current_month_or_immediately_preceding_twelve_months"
        ]({}, None)
        is False
    )
    assert mapping["liheaa_or_similar_energy_assistance_annual_payment_amount"](
        {}, None
    ) == 0
    assert mapping["limited_utility_allowance_utility_count"]({}, None) == 0
    assert (
        mapping[
            "state_agency_mandates_use_of_standard_utility_allowances_under_paragraph_g"
        ]({}, None)
        is False
    )


def test_default_yaml_maps_ma_categorical_assistance_inputs() -> None:
    program = _program(
        [
            "all_members_receive_or_authorized_for_ssi_or_eaedc",
            "all_members_receive_or_authorized_for_tafdc",
            "all_members_receive_or_authorized_for_combination_ssi_eaedc_tafdc",
        ]
    )
    mapping = load_populace_mapping_for_program(program)
    mixed_case = {
        "__people__": [
            {Concepts.SSI_BENEFITS: 1},
            {Concepts.TANF_BENEFITS: 1},
        ]
    }

    assert (
        mapping["all_members_receive_or_authorized_for_ssi_or_eaedc"](
            mixed_case, None
        )
        is False
    )
    assert mapping["all_members_receive_or_authorized_for_tafdc"](
        mixed_case, None
    ) is False
    assert (
        mapping[
            "all_members_receive_or_authorized_for_combination_ssi_eaedc_tafdc"
        ](mixed_case, None)
        is True
    )


def test_deprecated_ecps_mapping_loader_alias_resolves_to_microcosm_loader() -> None:
    # The loader was renamed ecps_mapping_loader -> populace_mapping_loader
    # (axiom-oracles#74). The old module path and the old
    # load_ecps_mapping_for_program name must still work (same object) and warn.
    import importlib
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        with pytest.raises(DeprecationWarning):
            importlib.import_module(
                "axiom_oracles.adapters.axiom.ecps_mapping_loader"
            )

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        legacy = importlib.import_module(
            "axiom_oracles.adapters.axiom.ecps_mapping_loader"
        )

    assert (
        legacy.load_ecps_mapping_for_program is load_populace_mapping_for_program
    )
