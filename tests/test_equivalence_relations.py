"""Compiled member order, role-specific observations and real aggregate replay."""

import os
from pathlib import Path
from random import Random
from types import SimpleNamespace

import pytest

from axiom_oracles.equivalence.axiom import Program
from axiom_oracles.equivalence.graph import evaluate
from axiom_oracles.equivalence.replay import axiom_batch
from axiom_oracles.equivalence.rules import FILING_STATUS_CODES, bind, load
from axiom_oracles.equivalence.sample import draw


def payroll_case():
    spec = load("additional-medicare")
    person = SimpleNamespace(entity=SimpleNamespace(key="person"))
    status = SimpleNamespace(
        entity=SimpleNamespace(key="tax_unit"),
        possible_values=SimpleNamespace(__members__=FILING_STATUS_CODES),
    )
    variables = dict.fromkeys(spec["variables"], person)
    variables["filing_status"] = status
    return spec, SimpleNamespace(variables=variables)


def test_per_filer_inputs():
    spec, system = payroll_case()
    relation = spec["members"]["relation"]
    for label in spec["cases"]:
        case = bind(spec, label, system)
        people = case.relations[relation]
        assert len(people) == (2 if label == "JOINT" else 1)
        for i, facts in enumerate(people):
            role = ("primary", "spouse")[i]
            assert facts["gross_self_employment_profit"] is case.env[f"{role}_profit"]
            assert facts["individual_is_nonresident_alien"].constant is False
    spec["members"]["facts"]["unknown"] = "{role}_missing"
    with pytest.raises(ValueError, match="primary_missing"):
        bind(spec, "JOINT", system)


def test_unknown_sampling_input_is_refused():
    spec, system = payroll_case()
    spec["sampling"] = {"often_zero": ["primary_wages", "primary_typo"]}
    with pytest.raises(ValueError, match="unknown sampling input primary_typo$"):
        bind(spec, "JOINT", system)


def test_refuse_conflicting_or_unsupported_relation_slots():
    def row(name, current, related):
        return {
            "name": name,
            "id": "example#" + name,
            "expr": {
                "kind": "count_related",
                "relation": "r",
                "current_slot": current,
                "related_slot": related,
            },
        }

    for rows in ([row("a", 0, 0)], [row("a", 0, 1), row("b", 1, 0)]):
        program = Program(
            {"derived": rows, "parameters": []}, "2026-01-01", "2026-12-31"
        )
        with pytest.raises(ValueError, match="relation slots"):
            program.member_slot("r")


def test_filtered_sum_against_compiled_program():
    engine = os.getenv("AXIOM_EQUIVALENCE_ENGINE")
    artifacts = os.getenv("AXIOM_EQUIVALENCE_ARTIFACTS")
    if not (engine and artifacts):
        pytest.skip("requires the trial's compiled program and engine")
    spec, system = payroll_case()
    spec["axiom"] = "federal_self_employment_income"
    path = Path(artifacts) / (spec["artifact"] + ".json")
    program = Program.read(path, spec["interval"])
    rng = Random(23)
    case = bind(spec, "JOINT", system)
    name = spec["members"]["relation"]
    assert program.member_slot(name) == 0
    for person in case.relations[name]:
        person["individual_is_nonresident_alien"] = True
        graph = program.build(spec["axiom"], case.ax, relations=case.relations)
        rows = [(str(i), case, draw(case, rng)) for i in range(12)]
        expected = axiom_batch(spec, program, path, engine, rows)
        assert [evaluate(graph, env) for _, _, env in rows] == expected
        assert len(set(expected)) > 1
        person["individual_is_nonresident_alien"] = False
