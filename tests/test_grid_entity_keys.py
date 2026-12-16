import pytest

from axiom_oracles.core.case import Case, Concepts, Entity
from axiom_oracles.grids.extract import case_skeleton


def _case_with_entity(facts: dict[str, object]) -> Case:
    return Case(
        "synthetic",
        "2026",
        entities=(Entity("person-original", "person", facts),),
    )


@pytest.mark.parametrize(
    ("key", "canonical_facts", "value"),
    [
        ("id", {}, "replacement"),
        ("id", {}, "person-original"),
        ("kind", {}, "household"),
        ("kind", {}, "person"),
        ("age", {}, 42),
        ("age", {Concepts.PERSON_AGE: 35}, 42),
        ("age", {Concepts.PERSON_AGE: 35}, 35),
        ("relation", {}, "child"),
        ("relation", {Concepts.HOUSEHOLD_RELATION: "head"}, "child"),
        ("relation", {Concepts.HOUSEHOLD_RELATION: "head"}, "head"),
    ],
)
def test_extra_fact_cannot_use_reserved_entity_key(
    key: str, canonical_facts: dict[str, object], value: object
) -> None:
    facts = {**canonical_facts, f"test:other#{key}": value}
    case = _case_with_entity(facts.copy())

    with pytest.raises(ValueError, match=rf"person-original.*\b{key}\b"):
        case_skeleton(case)

    assert case.entities[0].facts == facts


def test_canonical_and_extra_entity_facts_keep_their_grid_keys() -> None:
    facts = {
        Concepts.PERSON_AGE: 35,
        Concepts.HOUSEHOLD_RELATION: "head",
        Concepts.YEARLY_EARNED_INCOME: 12000,
        "test:other#scores": (1, 2),
    }
    case = _case_with_entity(facts.copy())

    assert case_skeleton(case)["entities"] == [
        {
            "id": "person-original",
            "kind": "person",
            "age": 35,
            "relation": "head",
            "yearly_earned_income": 12000,
            "scores": [1, 2],
        }
    ]
    assert case.entities[0].facts == facts


def test_distinct_entity_facts_cannot_share_a_grid_key() -> None:
    facts = {"test:first#eligible": True, "test:second#eligible": True}
    case = _case_with_entity(facts.copy())

    with pytest.raises(ValueError, match="person-original.*eligible.*collides"):
        case_skeleton(case)

    assert case.entities[0].facts == facts
