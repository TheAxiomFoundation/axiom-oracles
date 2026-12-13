import pytest

from axiom_oracles.core.case import Concepts
from axiom_oracles.sanity import SanityFixture, fixture_to_case


def test_unsupported_state_is_not_silently_california():
    fixture = SanityFixture(
        "unsupported-state",
        "",
        {"household": {"state_code": "NY"}},
        {},
    )
    with pytest.raises(ValueError, match="state"):
        fixture_to_case(
            fixture,
            concept="test:eligibility",
            period="2026-01",
        )


@pytest.mark.parametrize(
    "state_code", ["TX", "ZZ", "", " ", "CA ", None, False, True, 6, 8.0, ["CO"]]
)
def test_invalid_state_code_raises_value_error(state_code):
    fixture = SanityFixture(
        "invalid-state", "", {"household": {"state_code": state_code}}, {}
    )
    with pytest.raises(ValueError, match="'invalid-state': state_code must be CA or CO"):
        fixture_to_case(fixture, concept="test:eligibility", period="2026-01")


@pytest.mark.parametrize("household", [{}, {"state_code": "CO"}])
def test_state_concept_cannot_replace_state_code(household):
    household = {**household, Concepts.STATE_CODE: "CO"}
    fixture = SanityFixture("state-concept", "", {"household": household}, {})
    with pytest.raises(ValueError, match="'state-concept': set the state with state_code"):
        fixture_to_case(fixture, concept="test:eligibility", period="2026-01")


@pytest.mark.parametrize(
    ("household", "expected_state", "geoid"),
    [
        ({"state_code": "CA"}, "CA", "06"),
        ({"state_code": "CO"}, "CO", "08"),
        ({"state_code": "ca"}, "CA", "06"),
        ({"state_code": "co"}, "CO", "08"),
        ({}, "CA", "06"),
    ],
)
def test_state_facts_match_scope(household, expected_state, geoid):
    fixture = SanityFixture(
        "state-scope",
        "",
        {
            "household": {**household, Concepts.CASH_ON_HAND: 250},
            "members": [{"age": 31, "yearly_earned_income": 12000}],
        },
        {},
    )
    case = fixture_to_case(fixture, concept="test:eligibility", period="2026-01")

    assert case.scope is not None
    assert case.scope.type == "census_state"
    assert case.scope.geoid == geoid
    assert case.fact(Concepts.STATE_CODE) == expected_state
    (household_entity,) = case.entities_of_kind("household")
    assert household_entity.fact(Concepts.STATE_CODE) == expected_state
    assert household_entity.fact(Concepts.CASH_ON_HAND) == 250

    assert case.case_id == "sanity-state-scope"
    assert case.period == "2026-01"
    assert case.outputs == ("test:eligibility",)
    (person,) = case.entities_of_kind("person")
    assert person.fact(Concepts.PERSON_AGE) == 31
    assert person.fact(Concepts.YEARLY_EARNED_INCOME) == 12000.0
