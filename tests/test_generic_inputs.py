"""Tests for the generic input projector.

Pure-function tests — no engine binary or PolicyEngine dependency required.
"""

from __future__ import annotations

import json

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from axiom_oracles.adapters.axiom.generic_inputs import (
    GenericInputRecord,
    attach_generic_inputs,
    default_for,
    enumerate_inputs,
    project_case_inputs,
)
from axiom_oracles.core.case import Case, Concepts, Entity
from axiom_oracles.bridges.relation_binding import bind_request_relations


@pytest.mark.parametrize("typed", [False, True])
def test_generic_projector_relations_bind_without_inventing_member_inputs(tmp_path, typed):
    relation = "us:statutes/7/2012/j#relation.member_of_household"
    rules = [
        {"name": "owner_flag", "entity": "Household", "expr": _input("owner_flag")},
        {
            "name": "member_count", "entity": "Household",
            "expr": {"kind": "count_related", "relation": relation,
                     "current_slot": 0 if typed else 1,
                     "related_slot": 1 if typed else 0},
        },
    ]
    if not typed:
        rules.extend([
            {"name": "member_flag", "entity": "Person", "expr": _input("member_flag")},
            {"name": "amount", "entity": "StatutoryDollarAmount", "expr": _input("amount")},
        ])
    artifact = {"program": {
        "relations": [{"name": relation, "arity": 2,
                       **({"slot_entities": ["Household", "Person"]} if typed else {})}],
        "derived": rules,
    }}
    path = tmp_path / "generic.compiled.json"
    path.write_text(json.dumps(artifact))
    [projected] = attach_generic_inputs(
        [Case("probe", "2026-01", entities=(Entity("alice", "Person"),))],
        compiled_program_path=path, load_default_mapping=False,
    )
    request = {"dataset": {
        "inputs": projected.metadata["axiom_input_records"],
        "relations": projected.metadata["axiom_relations"],
    }}
    bound = bind_request_relations(request, artifact)
    if typed:
        assert {record["entity_id"] for record in bound["dataset"]["inputs"]} == {"household"}
        for record in bound["dataset"]["relations"]:
            # A bare namesake absent from the artifact has no declaration;
            # only the exact typed relation can choose owner-first order.
            expected = (["household", "member-0"] if record["name"] == relation
                        else ["member-0", "household"])
            assert record["tuple"] == expected
    else:
        assert bound == request


def _input(name: str) -> dict:
    return {"kind": "input", "name": name}


def _bool_literal(value: bool) -> dict:
    return {"kind": "literal", "value": {"kind": "bool", "value": value}}


def _decimal_literal(value: str) -> dict:
    return {"kind": "literal", "value": {"kind": "decimal", "value": value}}


@pytest.mark.parametrize(("typed", "only_pseudo_inputs"), [
    (False, False), (False, True), (True, False),
])
def test_predicate_input_scope_does_not_identify_members(
    tmp_path, typed, only_pseudo_inputs
):
    relation = "us:statutes/7/2012/j#relation.member_of_household"
    rules = [
        {"name": "amount", "entity": "StatutoryDollarAmount", "expr": _input("amount")},
        {
            "name": "member_count", "entity": "Household",
            "expr": {
                "kind": "count_related", "relation": relation,
                "current_slot": 1, "related_slot": 0,
                "where": {
                    "kind": "comparison", "op": "gt",
                    "left": {"kind": "derived", "name": "amount"},
                    "right": _decimal_literal("0"),
                },
            },
        },
    ]
    if not only_pseudo_inputs:
        rules.extend([
            {"name": "owner_flag", "entity": "Household", "expr": _input("owner_flag")},
            {"name": "member_flag", "entity": "Person", "expr": _input("member_flag")},
        ])
    artifact = {"program": {
        "relations": [{"name": relation, "arity": 2,
                       **({"slot_entities": ["Person", "Household"]} if typed else {})}],
        "derived": rules,
    }}
    path = tmp_path / "predicate.compiled.json"
    path.write_text(json.dumps(artifact))
    [projected] = attach_generic_inputs(
        [Case("probe", "2026-01", entities=(Entity("alice", "Person"),))],
        compiled_program_path=path, load_default_mapping=False,
    )
    request = {"dataset": {
        "inputs": projected.metadata["axiom_input_records"],
        "relations": projected.metadata["axiom_relations"],
    }}
    assert bind_request_relations(request, artifact) == request


# ---------------------------------------------------------------------------
# enumerate_inputs / type inference
# ---------------------------------------------------------------------------


def test_enumerate_inputs_returns_one_slot_per_unique_name() -> None:
    program = {
        "derived": [
            {
                "name": "rule_a",
                "entity": "Person",
                "expr": {
                    "kind": "and",
                    "items": [_input("flag_x"), _input("flag_y")],
                },
            },
            {
                "name": "rule_b",
                "entity": "Person",
                "expr": _input("flag_x"),  # duplicate
            },
        ],
    }
    slots = enumerate_inputs(program)
    names = [s.name for s in slots]
    assert names == ["flag_x", "flag_y"]
    assert all(s.entity == "Person" for s in slots)


def test_boolean_op_input_inferred_as_judgment() -> None:
    program = {
        "derived": [
            {
                "name": "rule",
                "entity": "Person",
                "expr": {
                    "kind": "and",
                    "items": [_input("flag"), _bool_literal(True)],
                },
            }
        ],
    }
    [slot] = enumerate_inputs(program)
    assert slot.dtype == "Judgment"


def test_comparison_with_bool_literal_inferred_as_judgment() -> None:
    program = {
        "derived": [
            {
                "name": "rule",
                "entity": "Household",
                "expr": {
                    "kind": "comparison",
                    "left": _input("resident_of_shelter"),
                    "op": "eq",
                    "right": _bool_literal(True),
                },
            }
        ],
    }
    [slot] = enumerate_inputs(program)
    assert slot.dtype == "Judgment"


def test_comparison_with_decimal_literal_inferred_as_decimal() -> None:
    program = {
        "derived": [
            {
                "name": "rule",
                "entity": "Household",
                "expr": {
                    "kind": "comparison",
                    "left": _input("monthly_income"),
                    "op": "lt",
                    "right": _decimal_literal("1000"),
                },
            }
        ],
    }
    [slot] = enumerate_inputs(program)
    assert slot.dtype == "Decimal"


def test_arithmetic_op_input_inferred_as_decimal() -> None:
    program = {
        "derived": [
            {
                "name": "rule",
                "entity": "Household",
                "expr": {
                    "kind": "add",
                    "items": [_input("wages"), _input("benefits")],
                },
            }
        ],
    }
    slots = enumerate_inputs(program)
    assert all(s.dtype == "Decimal" for s in slots)


def test_division_op_input_inferred_as_decimal() -> None:
    program = {
        "derived": [
            {
                "name": "rule",
                "entity": "Household",
                "expr": {
                    "kind": "div",
                    "left": _input("annual_contract_income"),
                    "right": _decimal_literal("12"),
                },
            }
        ],
    }

    [slot] = enumerate_inputs(program)

    assert slot.dtype == "Decimal"


def test_root_input_uses_containing_rule_dtype() -> None:
    program = {
        "derived": [
            {
                "name": "rule",
                "entity": "Household",
                "dtype": "decimal",
                "expr": _input("household_shelter_costs_incurred"),
            }
        ],
    }

    [slot] = enumerate_inputs(program)

    assert slot.dtype == "Decimal"


def test_if_condition_is_judgment_but_branches_inherit_rule_dtype() -> None:
    program = {
        "derived": [
            {
                "name": "rule",
                "entity": "Household",
                "dtype": "decimal",
                "expr": {
                    "kind": "if",
                    "condition": _input("has_self_employment"),
                    "then_expr": _input("annual_self_employment_income"),
                    "else_expr": _decimal_literal("0"),
                },
            }
        ],
    }

    slots = {slot.name: slot for slot in enumerate_inputs(program)}

    assert slots["has_self_employment"].dtype == "Judgment"
    assert slots["annual_self_employment_income"].dtype == "Decimal"


def test_more_specific_entity_wins_when_input_appears_in_multiple_rules() -> None:
    program = {
        "derived": [
            {"name": "hh_rule", "entity": "Household", "expr": _input("shared_input")},
            {"name": "person_rule", "entity": "Person", "expr": _input("shared_input")},
        ],
    }
    [slot] = enumerate_inputs(program)
    assert slot.entity == "Person"


# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------


def test_default_for_judgment_is_false() -> None:
    assert default_for("Judgment") is False


def test_default_for_decimal_is_zero() -> None:
    assert default_for("Decimal") == 0
    assert default_for("Money") == 0
    assert default_for("Integer") == 0


# ---------------------------------------------------------------------------
# project_case_inputs
# ---------------------------------------------------------------------------


def test_project_case_inputs_defaults_all_slots_to_type_zero() -> None:
    program = {
        "derived": [
            {
                "name": "rule",
                "entity": "Household",
                "expr": {
                    "kind": "and",
                    "items": [_input("flag"), _input("other_flag")],
                },
            }
        ],
    }
    records = project_case_inputs(
        compiled_program=program,
        household_id="hh-1",
        person_ids=[],
    )
    assert len(records) == 2
    for r in records:
        assert r.value is False  # Judgment default
        assert r.entity == "Household"
        assert r.entity_id == "hh-1"


def test_project_case_inputs_emits_per_person_for_person_scoped_slots() -> None:
    program = {
        "derived": [
            {
                "name": "rule",
                "entity": "Person",
                "expr": {
                    "kind": "and",
                    "items": [_input("flag")],
                },
            }
        ],
    }
    records = project_case_inputs(
        compiled_program=program,
        household_id="hh-1",
        person_ids=["p-1", "p-2"],
    )
    assert len(records) == 2
    assert {r.entity_id for r in records} == {"p-1", "p-2"}


def test_project_case_inputs_ecps_mapping_overrides_default() -> None:
    program = {
        "derived": [
            {
                "name": "rule",
                "entity": "Household",
                "expr": {
                    "kind": "comparison",
                    "left": _input("monthly_income"),
                    "op": "lt",
                    "right": _decimal_literal("1000"),
                },
            }
        ],
    }
    records = project_case_inputs(
        compiled_program=program,
        household_id="hh-1",
        person_ids=[],
        ecps_mapping={"monthly_income": lambda case, person: 1500},
    )
    [r] = records
    assert r.value == 1500


def test_project_case_inputs_falls_back_to_case_facts_by_unqualified_name() -> None:
    program = {
        "derived": [
            {
                "name": "rule",
                "entity": "Household",
                "expr": {
                    "kind": "and",
                    "items": [_input("us:regulations/7-cfr/273/10#input.is_homeless")],
                },
            }
        ],
    }
    records = project_case_inputs(
        compiled_program=program,
        household_id="hh-1",
        person_ids=[],
        case_facts={"is_homeless": True},
    )
    [r] = records
    assert r.value is True


def test_attach_generic_inputs_passes_household_facts_to_mapping(tmp_path) -> None:
    compiled = {
        "program": {
            "derived": [
                {
                    "name": "rule",
                    "entity": "Household",
                    "expr": {
                        "kind": "add",
                        "items": [_input("household_shelter_costs_incurred")],
                    },
                }
            ]
        }
    }
    compiled_path = tmp_path / "program.compiled.json"
    compiled_path.write_text(json.dumps(compiled))
    case = Case(
        case_id="case-1",
        period="2026-01",
        facts={Concepts.RENT_PAID: 12_000},
        entities=(Entity("person-1", "person", facts={}),),
    )

    [projected] = attach_generic_inputs(
        [case],
        compiled_program_path=compiled_path,
    )

    record = next(
        item
        for item in projected.metadata["axiom_input_records"]
        if item["name"].endswith("#input.household_shelter_costs_incurred")
    )
    assert record["value"] == {"kind": "decimal", "value": "1000"}


def test_medicaid_income_invariant_to_recorded_role_spelling(tmp_path):
    from axiom_oracles.adapters.axiom.populace_mapping_loader import (
        load_populace_mapping_for_program,
    )

    slot = "household_income_as_fraction_of_fpl"
    path = tmp_path / "medicaid.json"
    path.write_text(json.dumps({"derived": [{
        "name": "ratio", "entity": "Household",
        "expr": {"kind": "add", "items": [_input(slot)]},
    }]}))

    mapping = load_populace_mapping_for_program(json.loads(path.read_text()))

    @settings(deadline=None, derandomize=True)
    @given(
        head=st.sampled_from(["HEAD", "Head", "headofhousehold", " HeadOfHousehold "]),
        dependent=st.sampled_from(["Child", "DEPENDENT", " child "]),
    )
    def check(head, dependent):
        case = Case("family", "2026", entities=(
            Entity("parent", "person", {
                Concepts.TAX_UNIT_RELATION: head, Concepts.YEARLY_EARNED_INCOME: 28_000,
            }),
            Entity("child", "person", {
                Concepts.TAX_UNIT_RELATION: dependent, Concepts.YEARLY_EARNED_INCOME: 3_000,
            }),
        ))
        [projected] = attach_generic_inputs(
            [case], compiled_program_path=path, ecps_mapping=mapping
        )
        [record] = projected.metadata["axiom_input_records"]
        assert float(record["value"]["value"]) == round(28_000 / 21_640, 6)
        assert case.entities[0].fact(Concepts.TAX_UNIT_RELATION) == head

    check()


def test_generic_input_record_to_dict_emits_scalar_value_spec() -> None:
    interval = {"start": "2026-01-01", "end": "2026-01-31"}
    record = GenericInputRecord(
        name="some_input",
        entity="Household",
        entity_id="hh-1",
        value=True,
        dtype="Judgment",
    )
    payload = record.to_dict(interval)
    assert payload["value"] == {"kind": "bool", "value": True}
    assert payload["entity"] == "Household"
    assert payload["interval"] == interval


def test_generic_input_record_coerces_bool_into_decimal_slot() -> None:
    # A bool default reaching a numeric slot (dtype disagreement between the
    # value heuristic and the compiled rule) must serialize as 0/1, not
    # crash Decimal("False"). Regression for TN SNAP's
    # existing_balance_still_owed_in_application_month.
    interval = {"start": "2026-01-01", "end": "2026-01-31"}
    absent = GenericInputRecord(
        name="existing_balance_still_owed",
        entity="Household",
        entity_id="hh-1",
        value=False,
        dtype="Decimal",
    )
    present = GenericInputRecord(
        name="existing_balance_still_owed",
        entity="Household",
        entity_id="hh-1",
        value=True,
        dtype="Decimal",
    )
    assert absent.to_dict(interval)["value"] == {"kind": "decimal", "value": "0"}
    assert present.to_dict(interval)["value"] == {"kind": "decimal", "value": "1"}
