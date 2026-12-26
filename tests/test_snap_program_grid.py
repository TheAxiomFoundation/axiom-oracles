"""The SNAP program grid, without an engine and without PolicyEngine."""

from __future__ import annotations

import copy
import importlib.util
import json
import math
import os
import re
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("snap_program_grid", ROOT / "scripts/snap_program_grid.py")
grid = importlib.util.module_from_spec(SPEC)
sys.modules["snap_program_grid"] = grid
SPEC.loader.exec_module(grid)

RUN = {"created_utc": "2026-12-25T00:00:00Z", "run_url": "https://example.invalid/run", "axiom_oracles_commit": "a" * 40, "axiom_oracles_head": "9" * 40}
WORKFLOW = ROOT / ".github/workflows/snap-program-grid.yml"


FILES = grid.load()
for holder in [*FILES["explanations"]["explanations"].values(), *(entry for gap in FILES["explanations"]["never_asked"].values() for entry in gap["issues"])]:
    holder["issue"] = grid.NO_ISSUE_YET.sub("https://github.com/TheAxiomFoundation/rulespec-us/issues/9999", holder["issue"])


def numbered() -> dict:
    """The files, with a number wherever an issue isn't filed yet."""
    return copy.deepcopy(FILES)


@pytest.fixture
def data() -> dict:
    return numbered()


# --- the law's answers --------------------------------------------------------


def by_formula(case: dict, amounts: dict, cents_dropped: bool) -> dict[str, str]:
    """7 CFR 273.10(e), written apart from the runner and from households.yaml."""
    size = case["people"]
    gross = Decimal(case["wages"] + case["alimony"])
    earnings = Decimal(case["wages"]) / 5
    if cents_dropped:
        earnings = Decimal(math.floor(earnings))
    before_shelter = max(Decimal(0), gross - earnings - amounts["standard_deduction"][size])
    shelter = max(Decimal(0), case["rent"] - before_shelter / 2)
    if cents_dropped:
        shelter = Decimal(math.floor(shelter + Decimal("0.5")))
    shelter = min(shelter, Decimal(amounts["shelter_limit"]))
    net = Decimal(math.floor(before_shelter - shelter + Decimal("0.5")))
    benefit = max(amounts["maximum_allotment"][size] - math.ceil(net * 3 / 10), amounts["minimum_benefit"])
    return {
        "gross_income": grid.plain(gross), "earned_income_deduction": grid.plain(earnings),
        "shelter_deduction": grid.plain(shelter), "net_income": grid.plain(net), "allotment": grid.plain(benefit),
    }


def test_the_hand_answers_add_up(data) -> None:
    households = data["households"]
    for name, months in households["law"].items():
        case = households["households"][name]
        for month, law in months.items():
            amounts = households["amounts"][month]
            for column in ("cents_dropped", "cents_kept"):
                assert grid.law_column(law, column) == by_formula(case, amounts, column == "cents_dropped"), (name, month)
            size, gross = case["people"], case["wages"] + case["alimony"]
            within = gross <= amounts["gross_income_limit"][size] and law["cents_kept"]["net_income"] <= amounts["net_income_limit"][size]
            assert law["eligible"] == (True if within else "open")
            assert law["scored"] is within


def test_the_answers_are_the_ones_in_the_design(data) -> None:
    law = data["households"]["law"]
    found = {(name, month): [entry[column]["allotment"] for column in ("cents_dropped", "cents_kept")] for name, months in law.items() for month, entry in months.items() if entry["scored"]}
    assert found == {
        ("H1", "2026-09"): [351, 351], ("H1", "2026-10"): [377, 377], ("H2", "2026-10"): [274, 274],
        ("H3", "2026-09"): [24, 24], ("H3", "2026-10"): [25, 25],
        ("H4", "2026-09"): [539, 539], ("H4", "2026-10"): [559, 558],
    }


# --- a small program ----------------------------------------------------------


def literal(value) -> dict:
    kind = "bool" if isinstance(value, bool) else "decimal"
    return {"kind": "literal", "value": {"kind": kind, "value": value if kind == "bool" else str(value)}}


def is_true(name: str) -> dict:
    return {"kind": "comparison", "left": {"kind": "input", "name": name}, "op": "eq", "right": literal(True)}


def derived(name: str, expr: dict, entity: str = "Household") -> dict:
    return {"name": name, "id": f"us:test#{name}", "entity": entity, "expr": expr}


def rule(name: str) -> dict:
    return {"kind": "derived", "name": name}


def small_program(**inputs: str) -> dict:
    """A program with the grid's step names, and two decoys the benefit doesn't read."""
    asked = {"wages": "snap_gross_monthly_earned_income", "size": "household_size", "weekly": "member_weekly_wages", **inputs}
    people = {
        "kind": "count_related", "relation": "us:test#relation.member_of_household", "current_slot": 1, "related_slot": 0,
        "where": {"kind": "comparison", "left": {"kind": "input", "name": asked["weekly"]}, "op": "gte", "right": literal(0)},
    }
    steps = grid.load()["program_inputs"]["steps"]
    return {
        "relations": [{"name": "us:test#relation.member_of_household", "arity": 2}],
        "parameters": [{"name": "table", "versions": [
            {"effective_from": "2025-10-01", "values": {"1": {"kind": "integer", "value": 298}}},
            {"effective_from": "2027-10-01", "values": {"1": {"kind": "integer", "value": 999}}},
        ]}],
        "derived": [
            derived(steps["gross_income"], {"kind": "input", "name": asked["wages"]}),
            derived(steps["earned_income_deduction"], rule(steps["gross_income"])),
            derived(steps["shelter_deduction"], {"kind": "input", "name": asked["size"]}),
            derived(steps["net_income"], {"kind": "add", "items": [rule(steps["earned_income_deduction"]), rule(steps["shelter_deduction"])]}),
            derived(steps["allotment"], rule(steps["net_income"])),
            derived("snap_net_income", literal(1)),
            derived("snap_excess_shelter_deduction", literal(2)),
            derived("snap_eligible", {"kind": "and", "items": [is_true("household_lives_in_application_state"), people]}),
            derived("snap_benefit", {"kind": "if", "condition": rule("snap_eligible"), "then_expr": rule(steps["allotment"]), "else_expr": literal(0)}),
        ],
    }


def small_map(data: dict) -> dict:
    """The map, cut down to what the small program asks for."""
    program_map = copy.deepcopy(data["program_inputs"])
    program_map["from_household"] = {
        "wages": {"snap_gross_monthly_earned_income": "all"}, "people": {"household_size": "all"},
        "weekly_wages": {"member_weekly_wages": "all"}, "lives_in_state": {"household_lives_in_application_state": "all"},
    }
    program_map.update(not_so=[], state_choice={}, typed_result={})
    return program_map


def small_values(data: dict, program_map: dict, program: dict, household: str = "H1") -> dict:
    asked, _ = grid.inputs_asked(program, program_map["outputs"])
    return grid.program_inputs(program_map, grid.without_law(data["households"]), asked, household, "us-al", "2026-10")


def test_each_person_and_the_household_get_their_own_facts(data) -> None:
    values = small_values(data, small_map(data), small_program())
    assert values == {
        "snap_gross_monthly_earned_income": {"h": 2000}, "household_size": {"h": 2},
        "member_weekly_wages": {"p0": Decimal("461.54"), "p1": Decimal("0.00")},
        "household_lives_in_application_state": {"h": True},
    }


def test_the_newer_engine_gets_the_names_of_the_modules_that_read_the_inputs() -> None:
    program = small_program()
    program["derived"][-1].pop("id")
    program["derived"][-1]["expr"]["condition"] = is_true("a_choice_of_the_program")
    asked, _ = grid.inputs_asked(program, ["snap_benefit"])
    assert asked["household_size"].request_names == {"us:test#input.household_size"}
    assert asked["a_choice_of_the_program"].request_names == {"a_choice_of_the_program"}
    values = {"household_size": {"h": 2}, "a_choice_of_the_program": {"h": False}}
    names = [
        [found["name"] for found in grid.request(program, values, [], 2, "2026-10", ["snap_benefit"], *more)["dataset"]["inputs"]]
        for more in ([], [asked])
    ]
    assert names == [
        ["us:program#input.household_size", "us:program#input.a_choice_of_the_program"],
        ["us:test#input.household_size", "a_choice_of_the_program"],
    ]


def test_an_input_that_the_map_lacks_stops_the_run(data) -> None:
    program = small_program(size="something_new")
    with pytest.raises(grid.GridError, match="doesn't list.*something_new"):
        small_values(data, small_map(data), program)


def test_a_name_that_the_program_does_not_ask_for_stops_the_run(data) -> None:
    program_map = small_map(data)
    program_map["from_household"]["rent"] = {"household_shelter_cost_incurred": "all"}
    with pytest.raises(grid.GridError, match="doesn't ask for.*household_shelter_cost_incurred"):
        small_values(data, program_map, small_program())


def test_a_no_that_the_household_contradicts_stops_the_run(data) -> None:
    program_map = small_map(data)
    del program_map["from_household"]["lives_in_state"]
    program_map["not_so"] = [{"because": {"homeless": True}, "value": True, "programs": "all", "names": ["household_lives_in_application_state"]}]
    with pytest.raises(grid.GridError, match="because homeless is True; H1 says False"):
        small_values(data, program_map, small_program())


def test_two_inputs_with_one_fact_must_agree(data) -> None:
    program_map = small_map(data)
    values = {"household_size": {"h": 2}, "member_weekly_wages": {"p0": 0, "p1": 0}, "member_age": {"p0": 30}, "student_age": {"p0": 31}}
    with pytest.raises(grid.GridError, match="same fact with different values"):
        grid.check_same_facts(program_map, values, 2, "us-al")
    values["student_age"] = {"p0": 30}
    grid.check_same_facts(program_map, values, 2, "us-al")
    with pytest.raises(grid.GridError, match="2 and there are 3 member records"):
        grid.check_same_facts(program_map, values, 3, "us-al")
    with pytest.raises(grid.GridError, match="weekly wages of 0 don't match monthly wages of 2000"):
        grid.check_same_facts(program_map, {**values, "snap_gross_monthly_earned_income": {"h": 2000}}, 2, "us-al")


def test_the_steps_are_the_rules_that_the_benefit_reads(data) -> None:
    program_map, program = small_map(data), small_program()
    assert {"snap_net_income", "snap_excess_shelter_deduction"} <= {found["name"] for found in program["derived"]}
    steps = grid.step_rules(program_map, program)
    assert steps["net_income"] == "snap_net_monthly_income"
    assert steps["shelter_deduction"] == "snap_excess_shelter_deduction_for_net_income"
    program_map["steps"]["net_income"] = "snap_net_income"
    with pytest.raises(grid.GridError, match="doesn't read these steps.*snap_net_income"):
        grid.step_rules(program_map, program)


def test_an_unlisted_relation_stops_the_run(data) -> None:
    program = small_program()
    assert grid.member_relations(data["program_inputs"], program, "us-al") == ["us:test#relation.member_of_household"]
    program["relations"].append({"name": "us:test#relation.something_new", "arity": 2})
    with pytest.raises(grid.GridError, match="something_new"):
        grid.member_relations(data["program_inputs"], program, "us-al")


def test_a_diagnostic_run_changes_a_copy_only() -> None:
    artifact = {"program": small_program()}
    before = copy.deepcopy(artifact)
    changed = grid.changed_program(artifact, {"rules": {"snap_net_income": 25}, "parameters": {"table": {1: 306}}}, "2026-10")
    assert artifact == before
    assert {found["name"]: found for found in changed["program"]["derived"]}["snap_net_income"]["expr"] == literal(25)
    now, later = changed["program"]["parameters"][0]["versions"]
    assert (now["values"]["1"]["value"], later["values"]["1"]["value"]) == ("306", 999)
    with pytest.raises(grid.GridError, match="no rule named absent"):
        grid.changed_program(artifact, {"rules": {"absent": 1}}, "2026-10")


def test_a_missing_or_endless_answer_is_an_error(data) -> None:
    program, steps = small_program(), data["program_inputs"]["steps"]
    names = [*steps.values(), "snap_benefit"]
    outputs = {f"us:test#{name}": {"value": {"value": "24.00"}} for name in names} | {"us:test#snap_eligible": {"outcome": "holds"}}
    result = {"period": {"period_kind": "month", "start": "2026-10-01", "end": "2026-10-31"}, "outputs": outputs}
    answer = grid.read_answer(program, result, steps)
    assert (answer["benefit"], answer["period"]) == ("24", grid.month_bounds("2026-10"))
    with pytest.raises(grid.GridError, match="snap_benefit is"):
        grid.read_answer(program, {**result, "outputs": {**outputs, "us:test#snap_benefit": {"value": {"value": "NaN"}}}}, steps)
    with pytest.raises(KeyError):
        grid.read_answer(program, {**result, "outputs": {name: found for name, found in outputs.items() if name != "us:test#snap_benefit"}}, steps)
    with pytest.raises(KeyError):
        grid.read_answer(program, {"outputs": outputs}, steps)
    with pytest.raises(grid.GridError, match="not a finite number"):
        grid.pe_number(float("nan"))
    assert grid.pe_number(596.5000003) == "596.5"


def test_utility_amounts_are_read_from_the_build() -> None:
    program = small_program()
    table = {"name": "state_utility_amount", "unit": "USD", "versions": [
        {"effective_from": "2025-10-01", "values": {}}, {"effective_from": "2026-10-01", "values": {}}, {"effective_from": "2027-10-01", "values": {}},
    ]}
    program["parameters"] += [table, {**table, "name": "unread_utility_amount"}, {**table, "name": "utility_count", "unit": None}]
    assert grid.utility_amounts_read(program, ["snap_benefit"], "2026-10") == {}
    program["derived"][2]["expr"] = {"kind": "add", "items": [{"kind": "parameter", "name": name} for name in ("state_utility_amount", "utility_count")]}
    assert grid.utility_amounts_read(program, ["snap_benefit"], "2026-10") == {"state_utility_amount": "2026-10-01"}
    assert grid.utility_amounts_read(program, ["snap_benefit"], "2026-09") == {"state_utility_amount": "2025-10-01"}


def test_the_stamp_says_which_utility_amounts_were_read(data, tmp_path, monkeypatch) -> None:
    program = small_program()
    program["parameters"].append({"name": "state_utility_amount", "unit": "USD", "versions": [{"effective_from": "2025-10-01", "values": {}}]})
    program["derived"][2]["expr"] = {"kind": "add", "items": [{"kind": "input", "name": "household_size"}, {"kind": "parameter", "name": "state_utility_amount"}]}
    artifact = tmp_path / "program.json"
    artifact.write_text(json.dumps({"program": program}))
    data["program_inputs"] = small_map(data)
    data["explanations"]["explanations"] = {}
    monkeypatch.setattr(grid, "_attempt", lambda *_: {})
    built = {"artifact": artifact, "stamp": {"build": "one_year"}}
    stamp = grid.run_state(data, grid.without_law(data["households"]), "us-al", built, "engine", None)["program"]
    assert stamp["state_utility_amounts"] == {
        "month": "2026-10", "axiom_read_from_the_build": {"state_utility_amount": "2025-10-01"}, "policyengine_typed_in_not_read": "projected",
    }


# --- facts that a side never takes --------------------------------------------

NOT_TAKEN = {
    "us-al": "disqualified energy_assistance gave_property_away in_institution lives_in_state other_income resources utility_bills",
    "us-az": "disqualified gave_property_away in_institution other_income",
    "us-ca": "energy_assistance gave_property_away other_income",
    "us-co": "disqualified excluded_income in_institution",
    "us-fl": "disqualified energy_assistance gave_property_away in_institution lives_in_state other_income resources utility_bills",
    "us-ga": "disqualified energy_assistance gave_property_away in_institution lives_in_state other_income resources utility_bills",
    "us-ma": "disqualified gave_property_away in_institution lives_in_state other_income resources",
    "us-nc": "disqualified energy_assistance gave_property_away in_institution lives_in_state other_income resources utility_bills",
    "us-ny": "gave_property_away in_institution other_income",
    "us-sc": "disqualified energy_assistance gave_property_away lives_in_state other_income resources utility_bills",
    "us-tn": "disqualified energy_assistance gave_property_away in_institution lives_in_state other_income resources utility_bills",
}


def test_every_fact_that_a_side_never_takes_is_open_or_refused(data) -> None:
    grid.validate_facts(data)
    facts = data["households"]
    assert {state: " ".join(grid.facts_program_does_not_take(data["program_inputs"], facts, state)) for state in facts["states"]} == NOT_TAKEN


@pytest.mark.parametrize("fact", ["utility_bills", "disqualified", "energy_assistance"])
def test_a_gap_that_nobody_names_is_refused(data, fact) -> None:
    gap = data["explanations"]["never_asked"].pop(fact)
    with pytest.raises(grid.GridError, match=f"never takes {fact}"):
        grid.validate_facts(data)
    issues = copy.deepcopy(gap["issues"])
    issues[0]["programs"].remove("us-al")
    data["explanations"]["never_asked"][fact] = {**gap, "issues": issues}
    with pytest.raises(grid.GridError, match=f"us-al never takes {fact}"):
        grid.validate_facts(data)


@pytest.mark.parametrize("fact", ["resources", "disqualified"])
def test_a_gap_that_a_program_does_not_have_is_refused(data, fact) -> None:
    data["explanations"]["never_asked"][fact]["issues"][0]["programs"].append("us-ny")
    with pytest.raises(grid.GridError, match=f"us-ny never takes \\['{fact}'\\], but it does"):
        grid.validate_facts(data)


def test_a_fact_that_policyengine_is_not_told_must_be_listed(data) -> None:
    del data["policyengine_inputs"]["not_told"]["homeless"]
    with pytest.raises(grid.GridError, match="not_told.*homeless"):
        grid.validate_facts(data)


@pytest.mark.parametrize("place", ["always", "household"])
@pytest.mark.parametrize("fact, value", [("in_institution", True), ("gave_property_away", True), ("other_income", 100)])
def test_a_program_refuses_a_stated_fact_that_it_never_takes(data, place, fact, value) -> None:
    households = data["households"]
    (households["always"] if place == "always" else households["households"]["H1"])[fact] = value
    with pytest.raises(grid.GridError, match=f"us-al isn't told {fact}.*H1 says {value}"):
        small_values(data, small_map(data), small_program())


def test_a_household_that_policyengine_would_not_hear_is_refused(data) -> None:
    pe_map, facts = data["policyengine_inputs"], grid.without_law(data["households"])
    for fact, plain in pe_map["not_told"].items():
        changed = copy.deepcopy(facts)
        changed["households"]["H1"][fact] = not plain if isinstance(plain, bool) else 100
        with pytest.raises(grid.GridError, match=f"PolicyEngine isn't told {fact}"):
            grid.policyengine_situation(pe_map, changed, "H1", "us-ca")
        grid.policyengine_situation(pe_map, changed, "H2", "us-ca")
    facts["households"]["H1"]["utility_bills"] = True
    assert grid.policyengine_situation(pe_map, facts, "H1", "us-ca")["spm_units"]["spm_unit"]["has_heating_expense"] == {"2026": True}


def test_a_household_may_not_state_an_unknown_fact_or_unstated_aid(data) -> None:
    data["households"]["households"]["H1"]["application_day"] = 10
    with pytest.raises(grid.GridError, match="H1 states facts that the grid doesn't know.*application_day"):
        grid.words(data["households"], "H1", "us-al", "2026-10")
    data["households"]["households"]["H2"]["cash_assistance"] = True
    with pytest.raises(grid.GridError, match="cash assistance needs a stated amount"):
        grid.words(data["households"], "H2", "us-al", "2026-10")


def test_georgia_is_told_who_pays_for_shelter(data) -> None:
    kind, word = grid._listed(data["program_inputs"], "us-ga")["household_not_receiving_free_shelter_throughout_month"]
    assert kind == "from_household"
    assert [grid.words(data["households"], name, "us-ga", "2026-10")[word] for name in ("H1", "H2", "H3", "H4")] == [True, True, False, True]


# --- PolicyEngine's side ------------------------------------------------------


def test_policyengine_gets_facts_only(data) -> None:
    facts = grid.without_law(data["households"])
    assert "law" not in facts
    situation = grid.policyengine_situation(data["policyengine_inputs"], facts, "H1", "us-ca")
    first, second = situation["people"].values()
    assert first["employment_income"] == {"2026": 24000}
    assert first["rent"] == {"2026": 18000}
    assert second["employment_income"] == second["rent"] == {"2026": 0}
    assert second["weekly_snap_work_program_hours"] == {"2026": 20}
    assert situation["households"]["household"]["county"] == {"2026": "SACRAMENTO_COUNTY_CA"}
    assert situation["spm_units"]["spm_unit"]["tanf"] == {"2026": 0}


def test_each_state_gives_policyengine_another_household(data) -> None:
    facts = grid.without_law(data["households"])
    assert set(facts).isdisjoint({"law", "state_rounding"})
    places = {json.dumps(grid.policyengine_situation(data["policyengine_inputs"], facts, "H1", state)["households"]) for state in facts["states"]}
    assert len(places) == len(facts["states"]) == 11


TOLD = [(entity, name) for entity, inputs in grid.POLICYENGINE_IS_TOLD.items() for name in inputs]


@pytest.mark.parametrize("entity, name", TOLD)
@pytest.mark.parametrize("change", ["removed", "another word", "another number of months"])
def test_policyengine_must_be_told_every_fact_from_its_own_word(data, entity, name, change) -> None:
    pe_map = data["policyengine_inputs"]
    if change == "removed":
        del pe_map["inputs"][entity][name]
    elif change == "another word":
        pe_map["inputs"][entity][name] = {**pe_map["inputs"][entity][name], "from": "zero" if name != "county" else "state_code"}
    else:
        times = pe_map["inputs"][entity][name].get("times", 1)
        pe_map["inputs"][entity][name] = {**pe_map["inputs"][entity][name], "times": 1 if times == 12 else 12}
    match = f"PolicyEngine must be given {name} from"
    with pytest.raises(grid.GridError, match=match):
        grid.validate_facts(data)
    with pytest.raises(grid.GridError, match=match):
        grid.policyengine_situation(pe_map, grid.without_law(data["households"]), "H1", "us-ca")


@pytest.mark.parametrize("name", grid.POLICYENGINE_COUNTS)
def test_what_policyengine_counted_must_be_read_back(data, name) -> None:
    del data["policyengine_inputs"]["read_back"][name]
    with pytest.raises(grid.GridError, match="read_back must be"):
        grid.validate_facts(data)


@pytest.mark.parametrize("name, value", [("unearned_lists", ["unearned"]), ("unearned_stated", {"alimony_income": "alimony", "ca_ala_general_assistance": "zero"})])
def test_the_lists_of_unearned_income_are_fixed(data, name, value) -> None:
    data["policyengine_inputs"][name] = value
    with pytest.raises(grid.GridError, match=f"{name} must be"):
        grid.validate_facts(data)


ANSWERS = [(where, name) for where in ("answer", "steps", "also_read") for name in FILES["policyengine_inputs"][where]]


@pytest.mark.parametrize("where, name", ANSWERS)
@pytest.mark.parametrize("change", ["removed", "another variable"])
def test_policyengines_answer_is_read_from_fixed_variables(data, where, name, change) -> None:
    held = data["policyengine_inputs"][where]
    if isinstance(held, list):
        held.remove(name)
    elif change == "removed":
        del held[name]
    else:
        held[name] = "snap"
    with pytest.raises(grid.GridError, match=f"{where} must be"):
        grid.validate_facts(data)


@pytest.mark.parametrize("change", ["county", "code", "months"])
def test_each_program_needs_its_own_place_and_the_months_one_year(data, change) -> None:
    facts = data["households"]
    if change == "months":
        facts["months"] = ["2026-10", "2027-01"]
    else:
        facts["states"]["us-ny"][change] = facts["states"]["us-ca"][change]
    with pytest.raises(grid.GridError, match="one year's amounts" if change == "months" else "us-ny has the State"):
        grid.validate_facts(data)


@pytest.mark.parametrize("name", ["is_snap_eligible", "snap_utility_allowance_type", "snap_net_income", "snap"])
def test_a_policyengine_input_outside_the_list_is_refused(data, name) -> None:
    pe_map = copy.deepcopy(data["policyengine_inputs"])
    pe_map["inputs"]["spm_unit"][name] = {"from": "zero"}
    with pytest.raises(grid.GridError, match="may not be given"):
        grid.policyengine_situation(pe_map, grid.without_law(data["households"]), "H1", "us-ca")


class Numbers(list):
    def sum(self):
        return sum(self)

    def __truediv__(self, by):
        return Numbers(number / by for number in self)


class Simulation:
    """Eligible in September and not in October; a county's cash aid when asked.
    It holds the inputs of two people in California."""

    TOLD: ClassVar[dict[str, list]] = {
        "age": [30.0, 30.0], "employment_income": [24000.0, 0.0], "weekly_hours_worked_before_lsr": [25.0, 0.0], "rent": [18000.0, 0.0],
        "weekly_snap_work_program_hours": [20.0, 20.0], "ssi": [0.0, 0.0], "bank_account_assets": [0.0, 0.0], "tanf": [0.0],
        "has_heating_expense": [False], "has_cooling_expense": [False], "state_code": ["CA"], "county": ["SACRAMENTO_COUNTY_CA"],
    }

    def __init__(self, pe_map: dict, aid: float = 0) -> None:
        self.aid = aid
        self.asked = []
        names = {
            *pe_map["read_back"], *pe_map["steps"].values(), *pe_map["answer"].values(), *pe_map["also_read"],
            "alimony_income", "ca_ala_general_assistance", *self.TOLD,
        }
        years = {"alimony_income", "housing_cost", *self.TOLD} - {"ssi"}
        kinds = {"snap_utility_allowance_type": str, "state_code": str, "county": str, "has_heating_expense": bool, "has_cooling_expense": bool}
        self.tax_benefit_system = SimpleNamespace(
            variables={
                name: SimpleNamespace(
                    definition_period="year" if name in years else "month",
                    value_type=kinds.get(name, float), quantity_type="flow",
                )
                for name in names
            },
            parameters=lambda date: SimpleNamespace(gov=SimpleNamespace(usda=SimpleNamespace(snap=SimpleNamespace(income=SimpleNamespace(
                sources=SimpleNamespace(unearned=["alimony_income"], unearned_spm_unit=["ca_ala_general_assistance"])
            ))))),
        )

    def calculate(self, name: str, period: str):
        self.asked.append((name, period))
        if name in self.TOLD:
            return Numbers(self.TOLD[name])
        if name == "snap_utility_allowance_type":
            return ["NONE"]
        if name == "is_snap_eligible":
            return Numbers([period == "2026-09"])
        if name == "ca_ala_general_assistance":
            return Numbers([self.aid])
        if name in ("alimony_income", "housing_cost"):
            assert period == "2026"
            return Numbers([18000.0])
        return Numbers([1.0])


def test_the_two_months_are_read_apart(data) -> None:
    simulation = Simulation(data["policyengine_inputs"])
    found = {month: grid.read_policyengine(simulation, data["policyengine_inputs"], month) for month in ("2026-09", "2026-10")}
    assert [answer["eligible"] for answer in found.values()] == [True, False]
    assert found["2026-10"]["read_back"]["housing_cost"] == "1500"
    assert found["2026-10"]["unearned_items_above_zero"] == {"alimony_income": "1500"}
    assert {month: answer["periods_read"] for month, answer in found.items()} == {month: ["2026", month] for month in found}


def test_every_input_is_read_back_from_the_simulated_household(data) -> None:
    simulation = Simulation(data["policyengine_inputs"])
    told = grid.read_policyengine(simulation, data["policyengine_inputs"], "2026-10")["told"]
    assert {(entity, name) for entity, inputs in told.items() for name in inputs} == set(TOLD)
    assert told["household"] == {"state_code": ["CA"], "county": ["SACRAMENTO_COUNTY_CA"]}
    assert (told["person"]["age"], told["person"]["employment_income"]) == (["30", "30"], ["24000", "0"])
    assert told["spm_unit"] == {"tanf": ["0"], "has_heating_expense": ["0"], "has_cooling_expense": ["0"]}
    assert {("ssi", "2026-10"), ("state_code", "2026")} <= set(simulation.asked)
    expected = grid.facts_told(grid.without_law(data["households"]), "H1", "us-ca", "2026-10")
    assert {**told, "person": {**told["person"], "alimony_income": ["0", "0"]}} == expected


def test_cash_aid_that_nobody_stated_is_read_back(data) -> None:
    found = grid.read_policyengine(Simulation(data["policyengine_inputs"], aid=40), data["policyengine_inputs"], "2026-10")
    assert found["unearned_items_above_zero"]["ca_ala_general_assistance"] == "40"


# --- compare and check --------------------------------------------------------


# Where PolicyEngine 2.277.2 let nobody in by a categorical route in the first runs.
USES_THE_LIMITS = {"us-tn"}
BOTH_YEARS = ["2025-10-01", "2026-10-01"]
NO_SAVINGS_TEST = {"us-al", "us-fl", "us-ga", "us-ma", "us-nc", "us-sc", "us-tn"}


def sides(data: dict, build: str, joined: tuple[str, ...] = ()) -> tuple[dict, dict]:
    """Both sides' files as the expected tables have them; ``joined`` programs list both years."""
    facts, explanations = data["households"], data["explanations"]
    builds = {state: "joined" if state in joined else build for state in facts["states"]}
    last_year = facts["amounts"]["2026-09"]
    ours, theirs, diagnostics = [], [], []
    for state in facts["states"]:
        for name, case in facts["households"].items():
            for month in facts["months"]:
                law = facts["law"][name][month]
                key = {"state": state, "household": name, "month": month}
                words = grid.words(facts, name, state, month)
                amounts = facts["amounts"][month] if builds[state] == "joined" else last_year
                amounts = {**amounts, "minimum_benefit": 24}
                steps = by_formula(case, amounts, True)
                gross = case["wages"] + case["alimony"]
                eligible = gross <= amounts["gross_income_limit"][case["people"]] or state in ("us-nc", "us-ny")
                ours.append({**key, "eligible": eligible, "benefit": steps["allotment"] if eligible else "0", "steps": steps, "period": grid.month_bounds(month)})
                theirs.append({
                    **key, "eligible": True, "benefit": grid.plain(law["cents_kept"]["allotment"]), "steps": grid.law_column(law, "cents_kept"),
                    "told": grid.facts_told(grid.without_law(facts), name, state, month), "periods_read": [month[:4], month],
                    "read_back": {read: found if isinstance(found := words[word], str) else grid.plain(found) for read, word in data["policyengine_inputs"]["read_back"].items()},
                    "also_read": {grid.CATEGORICAL_ROUTE: "0" if state in USES_THE_LIMITS else "1"},
                    "unearned_items_above_zero": {"alimony_income": grid.plain(case["alimony"])} if case["alimony"] else {},
                })
        for entry_name, entry in explanations["explanations"].items():
            for case in entry["cases"]:
                if case["when"] == builds[state] and grid._applies(case["programs"], state) and case["closing_change"] != ["rounding"]:
                    steps = grid.law_column(facts["law"][case["household"]][case["month"]], "cents_dropped")
                    diagnostics.append({"state": state, "explanation": entry_name, "household": case["household"], "month": case["month"], "changes": case["closing_change"], "eligible": True, "benefit": steps["allotment"], "steps": steps})
    engine = {"commit": "b" * 40, "version": "0", "binary_sha256": "c" * 64, "source_status": "verified build receipt", "repository": "engine"}
    program = {field: "x" for field in grid.PROGRAM_STAMP}
    axiom = {
        "stamp": {
            "rulespec_us_commit": "d" * 40, "rulespec_us_ref": "main", "axiom_compose_commit": "e" * 40,
            "engine_that_compiled": engine, "engine_that_executed": engine, "second_engine": {"status": "not run"},
            "axiom_corpus_commit": "f" * 40, "corpus_release": "release", "corpus_release_sha256": "0" * 64,
        },
        "files": grid.file_hashes(), "programs": {
            state: {
                **program, "file": f"programs/{state}/snap/fy-2026.yaml", "build": builds[state],
                "years_joined": BOTH_YEARS if builds[state] == "joined" else [], **grid.map_says(data["program_inputs"], facts, state),
            }
            for state in facts["states"]
        },
        "rows": ours, "second_engine_rows": [], "diagnostics": diagnostics,
    }
    pins = data["policyengine_inputs"]["pins"]
    pe = {"stamp": {**pins, "python": "3.13", "lock_sha256": grid.sha256(grid.GRID / "policyengine.lock")}, "files": grid.file_hashes(), "rows": theirs}
    return axiom, pe


def row_of(results: dict, state: str, household: str, month: str) -> dict:
    (row,) = [row for row in results["rows"] if (row["state"], row["household"], row["month"]) == (state, household, month)]
    return row


@pytest.mark.parametrize("build", ["joined", "one_year"])
def test_each_build_gives_its_own_table(data, build) -> None:
    results = grid.compare(data, *sides(data, build), RUN)
    assert grid.problems(results, data) == []
    count = results["counts"]
    assert (len(results["rows"]), count["scored"], count["unscored"]) == (88, 77, 11)
    assert count["equal"] + count["equal_answer_different_steps"] == {"joined": 55, "one_year": 33}[build]
    assert count["explained"] == {"joined": {"E1": 11, "E2": 7, "E5": 4}, "one_year": {"E1": 11, "E3": 22, "E4": 11}}[build]
    assert "all 11" in grid.summary(results)


@pytest.mark.parametrize(
    ("joined", "same", "explained"),
    [
        (("us-ca", "us-ny"), 37, {"E1": 11, "E3": 18, "E4": 9, "E5": 2}),
        (("us-al", "us-ca", "us-fl", "us-ga", "us-ma", "us-nc", "us-ny", "us-sc", "us-tn"), 51, {"E1": 11, "E2": 5, "E3": 4, "E4": 2, "E5": 4}),
    ],
)
def test_each_program_is_held_to_its_own_build(data, joined, same, explained) -> None:
    results = grid.compare(data, *sides(data, "one_year", joined), RUN)
    assert grid.problems(results, data) == []
    count = results["counts"]
    assert (count["scored"], count["equal"] + count["equal_answer_different_steps"], count["explained"]) == (77, same, explained)
    assert set(results["builds"]["joined"]) == set(joined)
    assert row_of(results, "us-ny", "H1", "2026-10")["status"] == grid.EQUAL
    assert row_of(results, "us-az", "H1", "2026-10")["explanation"] == "E3"
    assert "both fiscal years: " + " ".join(state[3:].upper() for state in joined) in grid.summary(results)


def test_the_rounding_row_is_our_fault_where_the_state_keeps_cents(data) -> None:
    results = grid.compare(data, *sides(data, "joined"), RUN)
    named = {row["state"]: row["explanation"] for row in results["rows"] if (row["household"], row["month"]) == ("H4", "2026-10")}
    assert {state for state, name in named.items() if name == "E5"} == {"us-ca", "us-ga", "us-nc", "us-ny"}
    assert data["explanations"]["explanations"]["E5"]["who_is_wrong"] == "our program"
    for row in results["rows"]:
        if (row["state"], row["household"], row["month"]) == ("us-ny", "H4", "2026-10"):
            row["explanation"] = "E2"
    assert any(problem.startswith("us-ny: explained") for problem in grid.problems(results, data))


def test_equal_totals_do_not_hide_two_wrong_states(data) -> None:
    results = grid.compare(data, *sides(data, "one_year", ("us-ca",)), RUN)
    for state, build, years in (("us-ca", "one_year", []), ("us-ny", "joined", BOTH_YEARS)):
        results["programs"][state].update(build=build, years_joined=years)
    found = grid.problems(results, data)
    assert "us-ca: equal: 3, expected 2" in found
    assert "us-ny: equal: 2, expected 3" in found


def test_the_run_can_name_the_programs_that_list_both_years(data) -> None:
    results = grid.compare(data, *sides(data, "one_year", ("us-ca", "us-ny")), RUN)
    assert grid.problems(results, data, ["us-ny", "us-ca"]) == []
    for other in (["us-ca"], ["us-ca", "us-ny", "us-ga"]):
        assert any("programs that list both fiscal years: ['us-ca', 'us-ny']" in found for found in grid.problems(results, data, other))
    # One year everywhere is a table of its own, so only the names catch a join that went missing.
    results = grid.compare(data, *sides(data, "one_year"), RUN)
    assert grid.problems(results, data) == []
    assert any("both fiscal years: [], expected ['us-ca', 'us-ny']" in found for found in grid.problems(results, data, ["us-ca", "us-ny"]))


@pytest.mark.parametrize("changed", [(0, 1), (0,), (1,)])
def test_answers_from_other_files_are_refused(data, changed) -> None:
    both = sides(data, "joined")
    for side in changed:
        both[side]["files"] = {**both[side]["files"], "households": "old", "program_inputs": "old"}
    with pytest.raises(grid.GridError, match=r"ran with other files.*'households', 'program_inputs'"):
        grid.compare(data, *both, RUN)


def test_answers_from_another_lock_file_are_refused(data) -> None:
    axiom, pe = sides(data, "joined")
    pe["stamp"]["lock_sha256"] = "1" * 64
    with pytest.raises(grid.GridError, match="another lock file"):
        grid.compare(data, axiom, pe, RUN)


@pytest.mark.parametrize("named", [[], ["resources"]])
def test_our_side_may_not_shorten_the_list_of_facts_it_never_takes(data, named) -> None:
    axiom, pe = sides(data, "joined")
    axiom["programs"]["us-ga"]["facts_the_program_does_not_take"] = named
    with pytest.raises(grid.GridError, match="us-ga: our side's list of facts_the_program_does_not_take isn't the map's"):
        grid.compare(data, axiom, pe, RUN)


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("change", [{"benefit": "999"}, {"state": "us-tx"}])
def test_a_row_twice_or_a_row_too_many_is_refused(data, side, change) -> None:
    both = sides(data, "joined")
    both[side]["rows"].insert(0, {**both[side]["rows"][0], **change})
    with pytest.raises(grid.GridError, match="has a row twice, or a row that the grid doesn't ask for"):
        grid.compare(data, *both, RUN)


def test_results_from_other_files_do_not_pass(data) -> None:
    results = grid.compare(data, *sides(data, "joined"), RUN)
    results["stamp"]["files"] = {**results["stamp"]["files"], "explanations": "0" * 64}
    assert "the results come from other fact or map files than the ones here" in grid.problems(results, data)


@pytest.mark.parametrize("name", ["rulespec_us_commit", "axiom_oracles_commit", "axiom_oracles_head"])
@pytest.mark.parametrize("value", ["PUT-THE-FULL-HASH-HERE", "main", "da9828ae8"])
def test_a_stamp_without_a_full_commit_does_not_pass(data, name, value) -> None:
    results = grid.compare(data, *sides(data, "joined"), RUN)
    results["stamp"][name] = value
    assert f"{name} is not a full commit: {value}" in grid.problems(results, data)


def test_the_income_limits_that_policyengine_did_not_use_are_counted(data) -> None:
    axiom, pe = sides(data, "joined")
    results = grid.compare(data, axiom, pe, RUN)
    route = results["policyengine_categorical_route"]
    assert route["us-al"] == {"scored_rows": 7, "let_in_by_the_route": 7}
    assert route["us-tn"] == {"scored_rows": 7, "let_in_by_the_route": 0}
    text = grid.summary(results)
    assert "on every scored row in 10 of 11 States (AL AZ CA CO FL GA MA NC NY SC)" in text
    assert "don't show that it applies the federal income limits. It used them in TN" in text
    assert "doesn't show that PolicyEngine applies the federal income limits" in " ".join(results["scope"].split())
    for row in pe["rows"]:
        row["also_read"] = {grid.CATEGORICAL_ROUTE: "1" if (row["state"], row["household"]) == ("us-az", "H1") else "0"}
    assert "categorical route on some scored rows in AZ." in grid.summary(grid.compare(data, axiom, pe, RUN))
    pe["rows"][0]["also_read"] = {}
    with pytest.raises(grid.GridError, match="is missing for us-al H1 2026-09"):
        grid.compare(data, axiom, pe, RUN)


def test_the_summary_names_each_engine_with_its_role(data) -> None:
    axiom, pe = sides(data, "joined")
    axiom["stamp"]["second_engine"] = {"commit": "7" * 40}
    axiom["second_engine_rows"] = copy.deepcopy(axiom["rows"])
    text = grid.summary(grid.compare(data, axiom, pe, RUN))
    assert "engine `bbbbbbbbb` compiled the programs and executed the scored rows" in text
    assert "Engine `777777777` only executed the same built programs, apart from the scored rows: 88 of 88 rows" in text
    axiom["stamp"]["engine_that_executed"] = {**axiom["stamp"]["engine_that_executed"], "commit": "8" * 40}
    text = grid.summary(grid.compare(data, axiom, pe, RUN))
    assert "engine `bbbbbbbbb` compiled the programs and engine `888888888` executed the scored rows" in text


def test_the_other_builds_explanations_are_refused(data) -> None:
    axiom, pe = sides(data, "one_year")
    for program in axiom["programs"].values():
        program.update(build="joined", years_joined=BOTH_YEARS)
    results = grid.compare(data, axiom, pe, RUN)
    assert results["counts"]["explained"] == {}
    assert row_of(results, "us-al", "H1", "2026-10")["status"] == grid.UNEXPLAINED
    assert grid.problems(results, data)


def test_equal_dollars_with_other_steps_are_not_a_plain_match(data) -> None:
    results = grid.compare(data, *sides(data, "joined"), RUN)
    row = row_of(results, "us-tn", "H2", "2026-10")
    assert row["axiom"]["benefit"] == row["policyengine"]["benefit"] == "274"
    assert (row["axiom"]["steps"]["net_income"], row["policyengine"]["steps"]["net_income"]) == ("958", "959")
    assert row["status"] == grid.SAME_ANSWER
    assert row["first_step_that_differs"] == ["shelter_deduction", "681", "680.5"]
    assert row["reason"] == "each side follows its own rounding rule at every step"
    assert "this State keeps the cents, so the steps of our program aren't the State's" in row_of(results, "us-ca", "H2", "2026-10")["reason"]


@pytest.mark.parametrize("side", [0, 1])
def test_the_rounding_explanation_lapses_when_a_side_changes_its_rounding(data, side) -> None:
    both = sides(data, "joined")
    other = grid.law_column(data["households"]["law"]["H4"]["2026-10"], "cents_kept" if side == 0 else "cents_dropped")
    for row in both[side]["rows"]:
        if (row["state"], row["household"], row["month"]) == ("us-co", "H4", "2026-10"):
            row.update(steps=other, benefit=other["allotment"])
    results = grid.compare(data, *both, RUN)
    assert row_of(results, "us-co", "H4", "2026-10")["status"] == grid.UNEXPLAINED
    assert {"explanation": "E2", "household": "H4", "month": "2026-10", "state": "us-co"} in results["lapsed_explanations"]
    assert row_of(results, "us-al", "H4", "2026-10")["explanation"] == "E2"


@pytest.mark.parametrize("change", ["wrong rent", "unstated aid"])
def test_other_facts_block_the_state(data, change) -> None:
    axiom, pe = sides(data, "joined")
    row = next(row for row in pe["rows"] if (row["state"], row["household"]) == ("us-ca", "H1"))
    if change == "wrong rent":
        row["read_back"]["housing_cost"] = "1400"
    else:
        row["unearned_items_above_zero"] = {"ca_ala_general_assistance": "40"}
    results = grid.compare(data, axiom, pe, RUN)
    assert row_of(results, "us-ca", "H1", "2026-09")["status"] == grid.FACTS_DIFFER
    verdict = results["state_verdicts"]["us-ca"]
    assert verdict["verdict"] == "not passed"
    assert "facts not the same: 1 row" in verdict["reasons"]
    assert grid.problems(results, data)


def test_a_state_passes_only_without_an_open_fault_or_a_typed_result(data) -> None:
    axiom, pe = sides(data, "joined")
    verdict = grid.compare(data, axiom, pe, RUN)["state_verdicts"]["us-ca"]
    assert verdict["reasons"] == [
        "E1 stands in 1 row: our program is wrong",
        "E5 stands in 1 row: our program is wrong",
        "the program doesn't ask about energy aid, which can open the utility allowance (rulespec-us#4101)",
        (
            "typed in, not tested: household_entitled_to_excess_medical_deduction, household_has_online_access_to_pub_275, "
            "household_was_issued_pub_275, snap_categorically_eligible_for_resource_exemption"
        ),
    ]
    clean = [{"status": grid.EQUAL}]
    program = {"typed_results": [], "facts_the_program_does_not_take": []}
    assert grid.state_verdict(data["explanations"], "us-al", program, clean) == {"verdict": "passed", "reasons": []}


def test_a_program_that_does_not_test_savings_never_passes(data) -> None:
    program = {"typed_results": [], "facts_the_program_does_not_take": ["resources", "in_institution"]}
    verdict = grid.state_verdict(data["explanations"], "us-al", program, [{"status": grid.EQUAL}])
    assert verdict == {"verdict": "not passed", "reasons": ["the program doesn't test savings (rulespec-us#2871)"]}
    # Read from the map, which must hold exactly what each built program asks for.
    facts = grid.without_law(data["households"])
    for state in facts["states"]:
        listed = grid._listed(data["program_inputs"], state).values()
        asks = any(entry == "resources" if kind == "from_household" else kind == "not_so" and "resources" in entry["because"] for kind, entry in listed)
        assert asks is (state not in NO_SAVINGS_TEST)


def test_a_verdict_names_every_gap_with_the_programs_own_issue(data) -> None:
    # The gap without a filed issue reads the same before and after it gets one.
    explanations = data["explanations"]
    explanations["never_asked"]["disqualified"]["issues"][0]["issue"] = "https://github.com/TheAxiomFoundation/rulespec-us/issues/9999"

    def reasons(state: str) -> list[str]:
        program = {"typed_results": [], "facts_the_program_does_not_take": NOT_TAKEN[state].split()}
        return grid.state_verdict(explanations, state, program, [{"status": grid.EQUAL}])["reasons"]

    assert reasons("us-ga") == [
        "the program doesn't test savings (rulespec-us#2871)",
        "the program doesn't ask whether the household lives in the State (rulespec-us#2871)",
        "the program doesn't ask whether a member is disqualified (rulespec-us#9999)",
        "no utility allowance reaches the benefit, so the program never asks for a utility bill (rulespec-us#1249)",
        "no utility allowance reaches the benefit, so the program never asks about energy aid, which can open one (rulespec-us#1249)",
    ]
    assert reasons("us-co") == ["the program doesn't ask whether a member is disqualified (rulespec-us#9999)"]
    assert reasons("us-ca") == ["the program doesn't ask about energy aid, which can open the utility allowance (rulespec-us#4101)"]
    assert reasons("us-ny") == []


def test_a_missing_answer_is_an_error_row(data) -> None:
    axiom, pe = sides(data, "joined")
    axiom["rows"][0] = {key: axiom["rows"][0][key] for key in ("state", "household", "month")} | {"error": "no value"}
    del pe["rows"][-1]
    results = grid.compare(data, axiom, pe, RUN)
    assert results["rows"][0]["status"] == results["rows"][-1]["status"] == grid.ERROR
    assert results["counts"]["error"] == 2
    assert grid.problems(results, data)


def test_a_missing_row_fails(data) -> None:
    results = grid.compare(data, *sides(data, "joined"), RUN)
    del results["rows"][5]
    assert any("87 rows, expected 88" in problem for problem in grid.problems(results, data))


def test_a_closing_change_must_give_the_law_at_every_step(data) -> None:
    axiom, pe = sides(data, "joined")
    run = next(run for run in axiom["diagnostics"] if run["state"] == "us-al")
    run["steps"] = {**run["steps"], "net_income": "1282"}
    results = grid.compare(data, axiom, pe, RUN)
    assert row_of(results, "us-al", "H3", "2026-10")["status"] == grid.UNEXPLAINED


@pytest.mark.parametrize("field", ["closing_change", "source", "issue"])
def test_an_explanation_without_its_parts_is_refused(data, field) -> None:
    entry = data["explanations"]["explanations"]["E1"]
    (entry["cases"][0] if field == "closing_change" else entry).pop(field)
    with pytest.raises(grid.GridError, match="E1 has"):
        grid.compare(data, *sides(numbered(), "joined"), RUN)


@pytest.mark.parametrize("path", grid.STAMP)
def test_every_field_of_the_stamp_is_needed(data, path) -> None:
    results = grid.compare(data, *sides(data, "joined"), RUN)
    *parents, last = path.split(".")
    holder = results["stamp"]
    for parent in parents:
        holder[parent] = dict(holder[parent])
        holder = holder[parent]
    del holder[last]
    assert f"the stamp has no {path}" in grid.problems(results, data)


def test_the_commands_stamp_both_commits_and_check_the_named_programs(data, tmp_path, monkeypatch) -> None:
    axiom, pe = sides(data, "one_year", ("us-ca", "us-ny"))
    for name, side in (("axiom", axiom), ("pe", pe)):
        (tmp_path / name).write_text(json.dumps(side))
    monkeypatch.setattr(grid, "git", lambda root, *args: "a" * 40 if args == ("rev-parse", "HEAD") else "")
    monkeypatch.setattr(grid, "load", numbered)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    results = tmp_path / "results.json"
    assert grid.main([
        "compare", "--axiom", str(tmp_path / "axiom"), "--policyengine", str(tmp_path / "pe"),
        "--run-url", "https://example.invalid/run", "--oracles-head", "9" * 40, "--output", str(results),
    ]) == 0
    stamp = json.loads(results.read_text())["stamp"]
    assert (stamp["axiom_oracles_commit"], stamp["axiom_oracles_head"]) == ("a" * 40, "9" * 40)
    assert [grid.main(["check", str(results), "--both-years", names]) for names in ("us-ca us-ny", "", "us-ca")] == [0, 0, 1]


@pytest.mark.parametrize("change", ["a row without its State", "a class without its reason", "no rows", "no stamp"])
def test_the_command_refuses_a_file_that_compare_does_not_write(data, tmp_path, monkeypatch, capsys, change) -> None:
    results = grid.compare(data, *sides(data, "one_year"), RUN)
    if change == "a row without its State":
        del results["rows"][3]["state"]
    elif change == "a class without its reason":
        results["rows"][0]["status"] = grid.UNEXPLAINED
    else:
        del results[change.split()[1]]
    (tmp_path / "results.json").write_text(json.dumps(results))
    monkeypatch.setattr(grid, "load", numbered)
    assert grid.main(["check", str(tmp_path / "results.json")]) == 1
    assert "FAIL the file isn't one that compare writes" in capsys.readouterr().err


CHANGES = [
    ("us-al", "H1", "E3", 0, "steps", "net_income", "999"),
    ("us-al", "H1", "E3", 0, "steps", "allotment", "352"),
    ("us-al", "H1", "E3", 0, "steps", "gross_income", "2001"),
    ("us-ny", "H2", "E3", 0, "steps", "earned_income_deduction", "465"),
    ("us-al", "H2", "E3", 0, "eligible", None, True),
    ("us-al", "H1", "E3", 0, "eligible", None, False),
    ("us-al", "H2", "E3", 0, "benefit", None, "255"),
    ("us-ga", "H3", "E1", 0, "steps", "net_income", "1292"),
    ("us-ca", "H3", "E1", 0, "steps", "net_income", "1284"),
    ("us-ga", "H4", "E4", 0, "steps", "net_income", "23"),
    ("us-ca", "H4", "E5", 0, "steps", "net_income", "11"),
    ("us-al", "H1", "E3", 1, "steps", "net_income", "615"),
    ("us-al", "H2", "E3", 1, "steps", "allotment", "273"),
    ("us-ca", "H4", "E5", 1, "steps", "net_income", "10"),
    ("us-ga", "H4", "E4", 1, "eligible", None, False),
]


@pytest.mark.parametrize("state, household, name, side, field, step, value", CHANGES)
def test_an_explanation_lapses_when_any_part_of_either_answer_moves(data, state, household, name, side, field, step, value) -> None:
    both = sides(data, "one_year", ("us-ca", "us-ny") if state == "us-ca" else ())
    assert row_of(grid.compare(data, *both, RUN), state, household, "2026-10")["explanation"] == name
    for row in both[side]["rows"]:
        if (row["state"], row["household"], row["month"]) == (state, household, "2026-10"):
            row[field] = value if step is None else {**row[field], step: value}
    results = grid.compare(data, *both, RUN)
    assert row_of(results, state, household, "2026-10")["status"] in (grid.UNEXPLAINED, grid.FACTS_DIFFER)
    assert {"explanation": name, "household": household, "month": "2026-10", "state": state} in results["lapsed_explanations"]
    assert grid.problems(results, data)


def test_the_answers_in_the_explanations_follow_from_the_facts_by_hand(data) -> None:
    """From the amounts and the regulation, not from a run: ours with the named fault, PolicyEngine's as the law's column."""
    facts = data["households"]
    for name, entry in data["explanations"]["explanations"].items():
        for case in entry["cases"]:
            household, month = facts["households"][case["household"]], case["month"]
            limits = facts["amounts"]["2026-09" if case["when"] == "one_year" else month]
            steps = by_formula(household, {**limits, "minimum_benefit": 24}, True)
            own_route = case["programs"] == ["us-nc", "us-ny"]
            eligible = household["wages"] + household["alimony"] <= limits["gross_income_limit"][household["people"]] or own_route
            assert {key: value if key == "eligible" else grid.plain(value) for key, value in case["ours"].items()} == {
                "eligible": eligible, "benefit": steps["allotment"] if eligible else "0", **steps,
            }, name
            theirs = grid.law_column(facts["law"][case["household"]][month], "cents_kept")
            assert {key: value if key == "eligible" else grid.plain(value) for key, value in case["policyengine"].items()} == {
                "eligible": True, "benefit": theirs["allotment"], **theirs,
            }, name


@pytest.mark.parametrize("side", ["ours", "policyengine"])
@pytest.mark.parametrize("part", grid.ANSWER)
def test_a_case_must_hold_the_whole_answer_of_both_sides(data, side, part) -> None:
    del data["explanations"]["explanations"]["E3"]["cases"][0][side][part]
    with pytest.raises(grid.GridError, match=f"E3 H1: {side} must hold.*{part}"):
        grid.compare(data, *sides(numbered(), "joined"), RUN)


# --- the facts that each side says it had --------------------------------------


@pytest.mark.parametrize("entity, name", TOLD)
@pytest.mark.parametrize("change", ["another value", "not read"])
def test_another_input_in_the_simulated_household_blocks_the_row(data, entity, name, change) -> None:
    axiom, pe = sides(data, "joined")
    row = next(row for row in pe["rows"] if (row["state"], row["household"]) == ("us-ny", "H1"))
    if change == "not read":
        del row["told"][entity][name]
    else:
        row["told"][entity][name] = ["CA" if name == "state_code" else "SACRAMENTO_COUNTY_CA" if name == "county" else "7", *row["told"][entity][name][1:]]
    results = grid.compare(data, axiom, pe, RUN)
    found = row_of(results, "us-ny", "H1", "2026-09")
    assert found["status"] == grid.FACTS_DIFFER
    assert f"PolicyEngine's household has {name}" in found["reason"][0]
    assert grid.problems(results, data)


@pytest.mark.parametrize("change", ["ours", "ours missing", "theirs", "theirs missing", "read back missing"])
def test_another_period_blocks_the_row(data, change) -> None:
    axiom, pe = sides(data, "joined")
    (ours,), (theirs,) = ([row for row in side["rows"] if (row["state"], row["household"], row["month"]) == ("us-al", "H4", "2026-09")] for side in (axiom, pe))
    if change == "ours":
        ours["period"] = grid.month_bounds("2026-10")
    elif change == "ours missing":
        del ours["period"]
    elif change == "theirs":
        theirs["periods_read"] = ["2026", "2026-10"]
    elif change == "theirs missing":
        del theirs["periods_read"]
    else:
        del theirs["read_back"]["snap_unit_size"]
    results = grid.compare(data, axiom, pe, RUN)
    assert row_of(results, "us-al", "H4", "2026-09")["status"] == grid.FACTS_DIFFER
    assert grid.problems(results, data)


# --- check works the report out again ------------------------------------------


def from_file(results: dict) -> dict:
    return json.loads(json.dumps(results))


def test_the_results_file_passes_as_it_was_written(data) -> None:
    assert grid.problems(from_file(grid.compare(data, *sides(data, "one_year", ("us-ca", "us-ny")), RUN)), data, ["us-ca", "us-ny"]) == []


@pytest.mark.parametrize("side", ["axiom", "policyengine"])
@pytest.mark.parametrize("state, household, month", [("us-al", "H1", "2026-09"), ("us-ca", "H2", "2026-10"), ("us-al", "H1", "2026-10")])
def test_check_refuses_an_answer_that_no_longer_fits_its_label(data, side, state, household, month) -> None:
    for change in ("benefit", "step"):
        results = from_file(grid.compare(data, *sides(data, "one_year", ("us-ca", "us-ny")), RUN))
        answer = row_of(results, state, household, month)[side]
        if change == "benefit":
            answer["benefit"] = "999"
        else:
            answer["steps"]["net_income"] = "999"
        found = grid.problems(results, data)
        assert any(problem.startswith(f"{state} {household} {month}:") and "doesn't follow from the row's answers" in problem for problem in found)


def test_check_refuses_two_explanations_that_changed_places(data) -> None:
    results = from_file(grid.compare(data, *sides(data, "one_year", ("us-ca", "us-ny")), RUN))
    first, second = (row_of(results, "us-ca", household, "2026-10") for household in ("H3", "H4"))
    assert (first["explanation"], second["explanation"]) == ("E1", "E5")
    first["explanation"], second["explanation"] = "E5", "E1"
    found = grid.problems(results, data)
    for household in ("H3", "H4"):
        assert any(problem.startswith(f"us-ca {household} 2026-10:") and "explanation" in problem for problem in found)


def test_check_refuses_a_closing_change_that_does_not_give_the_law(data) -> None:
    results = from_file(grid.compare(data, *sides(data, "joined"), RUN))
    row_of(results, "us-al", "H3", "2026-10")["closing_change"]["answer"]["steps"]["net_income"] = "1"
    assert any(problem.startswith("us-al H3 2026-10:") for problem in grid.problems(results, data))


@pytest.mark.parametrize("change", ["programs only", "summary only", "build only"])
def test_check_reads_the_joined_programs_from_their_own_data(data, change) -> None:
    results = from_file(grid.compare(data, *sides(data, "one_year", ("us-ca", "us-ny")), RUN))
    if change == "programs only":
        results["programs"]["us-ca"].update(build="one_year", years_joined=[])
    elif change == "build only":
        results["programs"]["us-ca"]["build"] = "one_year"
    else:
        results["builds"] = {"joined": ["us-ca", "us-ny", "us-ga"], "one_year": [state for state in results["builds"]["one_year"] if state != "us-ga"]}
    found = grid.problems(results, data, ["us-ca", "us-ny"])
    wanted = {
        "programs only": "programs that list both fiscal years: ['us-ny'], expected ['us-ca', 'us-ny']",
        "summary only": "builds doesn't follow from the rows and the programs: joined, one_year",
        "build only": "us-ca: the build is 'one_year', and the years that it joined make it 'joined'",
    }
    assert wanted[change] in found


@pytest.mark.parametrize(
    "name", ["scope", "builds", "counts", "counts_by_state", "counts_by_month", "state_verdicts", "policyengine_categorical_route", "explanations", "closing_changes", "lapsed_explanations"],
)
def test_check_refuses_a_part_that_does_not_follow(data, name) -> None:
    results = from_file(grid.compare(data, *sides(data, "one_year", ("us-ca", "us-ny")), RUN))
    if name == "state_verdicts":
        results[name]["us-ca"]["reasons"].pop()
    elif name == "counts":
        results[name]["equal"] += 1
    elif name == "lapsed_explanations":
        del results[name]
    elif isinstance(results[name], dict):
        results[name].popitem()
    else:
        results[name] = "something else"
    assert any(problem.startswith(f"{name} doesn't follow") for problem in grid.problems(results, data))


@pytest.mark.parametrize("name", ["inputs_asked", "typed_results", "state_choices", "facts_the_program_does_not_take", "file"])
def test_a_program_with_other_lists_or_another_states_file_is_refused(data, name) -> None:
    axiom, pe = sides(data, "joined")
    results = from_file(grid.compare(data, axiom, pe, RUN))
    for programs in (axiom["programs"], results["programs"]):
        programs["us-al"][name] = {"inputs_asked": 1, "file": "programs/us-ca/snap/fy-2026.yaml"}.get(name, [])
    match = "us-al: the program's file is programs/us-ca" if name == "file" else f"us-al: our side's list of {name} isn't the map's"
    assert any(problem.startswith(match) for problem in grid.problems(results, data))
    with pytest.raises(grid.GridError, match=match):
        grid.compare(data, axiom, pe, RUN)


def test_check_refuses_second_engine_counts_that_do_not_add_up(data) -> None:
    axiom, pe = sides(data, "joined")
    axiom["stamp"]["second_engine"] = {"commit": "7" * 40}
    axiom["second_engine_rows"] = copy.deepcopy(axiom["rows"])
    results = from_file(grid.compare(data, axiom, pe, RUN))
    assert grid.problems(results, data) == []
    results["second_engine"]["rows_with_the_same_answer_and_steps"] = 80
    assert "the second engine's counts don't add up" in grid.problems(results, data)


SECOND = {
    "a refusal without a row": lambda second: second.update(rows_it_did_not_answer=1),
    "a row that names another answer": lambda second: second.update(rows_with_the_same_answer_and_steps=87, rows_that_are_not_the_same=[{"state": "us-al", "household": "H1", "month": "2026-09", "first": "1", "second": "2"}]),
    "a row twice": lambda second: second.update(rows_with_the_same_answer_and_steps=86, rows_that_are_not_the_same=[{"state": "us-al", "household": "H1", "month": "2026-09", "first": "351", "second": "2"}] * 2),
    "a row without its State": lambda second: second.update(rows_with_the_same_answer_and_steps=87, rows_that_are_not_the_same=[{}]),
    "a count left out": lambda second: second.pop("rows"),
    "another engine": lambda second: second.update(commit="8" * 40),
}


@pytest.mark.parametrize("change", SECOND)
def test_check_holds_the_second_engine_to_the_stamp_and_to_our_answers(data, change) -> None:
    axiom, pe = sides(data, "joined")
    axiom["stamp"]["second_engine"] = {"commit": "7" * 40}
    axiom["second_engine_rows"] = copy.deepcopy(axiom["rows"])
    results = from_file(grid.compare(data, axiom, pe, RUN))
    SECOND[change](results["second_engine"])
    wanted = "the second engine isn't the one in the stamp" if change == "another engine" else "the second engine's counts don't add up"
    assert wanted in grid.problems(results, data)


def test_check_accepts_a_second_engine_that_differs_and_says_where(data) -> None:
    axiom, pe = sides(data, "joined")
    axiom["stamp"]["second_engine"] = {"commit": "7" * 40}
    axiom["second_engine_rows"] = copy.deepcopy(axiom["rows"])
    axiom["second_engine_rows"][0]["benefit"] = "350"
    axiom["second_engine_rows"][1] = {name: axiom["rows"][1][name] for name in ("state", "household", "month")} | {"error": "GridError: refused"}
    results = from_file(grid.compare(data, axiom, pe, RUN))
    assert (results["second_engine"]["rows_with_the_same_answer_and_steps"], results["second_engine"]["rows_it_did_not_answer"]) == (86, 1)
    assert grid.problems(results, data) == []


STAMPED = {
    "schema": (lambda results: results.update(schema="another"), "the results' schema is another"),
    "data": (lambda results: results["stamp"].update(data_build="a survey"), "the stamp's data_build is a survey"),
    "lock": (lambda results: results["stamp"]["policyengine"].update(lock_sha256="0" * 64), "PolicyEngine ran with another lock file"),
    "version": (lambda results: results["stamp"]["policyengine"]["policyengine-us"].update(version="2.0.0"), "policyengine-us is {'version': '2.0.0'"),
    "commit": (lambda results: results["stamp"]["policyengine"]["policyengine-us"].update(commit="0" * 40), "policyengine-us is {"),
    "calculator": (lambda results: results["stamp"]["policyengine"]["spm-calculator"].update(version="1.0.0"), "spm-calculator is {"),
    "engine": (lambda results: results["stamp"]["engine_that_executed"].update(commit="0" * 40), "the engine that executed the scored rows isn't"),
    "another part": (lambda results: results.update(conclusion="all States passed"), "the results have other parts than a run writes: conclusion"),
    "a part less": (lambda results: results.pop("second_engine"), "the results have other parts than a run writes: second_engine"),
    "years": (lambda results: results["programs"]["us-al"].update(years_joined=["2024-10-01"]), "us-al: no expected table is for a program that joined ['2024-10-01']"),
}


@pytest.mark.parametrize("change", STAMPED)
def test_check_holds_the_stamp_to_the_files_and_pins_here(data, change) -> None:
    results = from_file(grid.compare(data, *sides(data, "one_year"), RUN))
    edit, message = STAMPED[change]
    edit(results)
    assert any(problem.startswith(message) for problem in grid.problems(results, data))


# --- the law's amount, and the issues -------------------------------------------


def test_the_summary_shows_the_states_own_amount_where_its_rounding_is_known(data) -> None:
    results = grid.compare(data, *sides(data, "one_year", ("us-ca", "us-ny")), RUN)
    law = {row["state"]: row["law"]["benefit"] for row in results["rows"] if (row["household"], row["month"]) == ("H4", "2026-10")}
    assert law == {state: ["558"] if state in ("us-ca", "us-ga", "us-nc", "us-ny") else ["558", "559"] for state in law}
    lines = grid.summary(results).splitlines()
    assert "| H4 | 2026-10 | CA NY | 558 | 559 | 558 | explained E5 |" in lines
    assert "| H4 | 2026-10 | GA NC | 558 | 539 | 558 | explained E4 |" in lines
    assert "| H4 | 2026-10 | AL AZ CO FL MA SC TN | 558 or 559 | 539 | 558 | explained E4 |" in lines
    assert "Two amounts mean that the State's rounding isn't settled here (AL AZ CO FL MA SC TN)." in grid.summary(results)


@pytest.mark.parametrize("name", ["E2", "E5", "expected"])
def test_the_rounding_explanations_must_agree_with_what_the_states_print(data, name) -> None:
    if name == "expected":
        data["explanations"]["expected"]["joined_where_the_state_keeps_cents"]["programs"].remove("us-ga")
    else:
        data["explanations"]["explanations"][name]["cases"][0]["programs"].append("us-ga" if name == "E2" else "us-al")
    with pytest.raises(grid.GridError, match="must hold for"):
        grid.compare(data, *sides(numbered(), "one_year"), RUN)


@pytest.mark.parametrize("place", ["E2", "disqualified"])
def test_check_refuses_an_issue_that_is_not_filed(data, place) -> None:
    results = grid.compare(data, *sides(data, "joined"), RUN)
    assert grid.problems(results, data) == []
    explanations = data["explanations"]
    holder = explanations["explanations"]["E2"] if place == "E2" else explanations["never_asked"]["disqualified"]["issues"][0]
    holder["issue"] = "PUT-ISSUE-7-HERE"
    results = grid.compare(data, *sides(data, "joined"), RUN)
    assert f"{place}: no issue is filed yet, PUT-ISSUE-7-HERE" in grid.problems(results, data)
    holder["issue"] = "somewhere"
    with pytest.raises(grid.GridError, match=f"{place} names no issue: somewhere"):
        grid.compare(data, *sides(data, "joined"), RUN)


# --- what the run refuses -----------------------------------------------------


def test_an_engine_without_a_receipt_is_refused(tmp_path) -> None:
    binary = tmp_path / "axiom-rules-engine"
    binary.write_bytes(b"engine")
    with pytest.raises(grid.GridError, match="lacks a verified build receipt"):
        grid.verified_engine(str(binary), "b" * 40)
    receipt = {"commit": "b" * 40, "binary_sha256": grid.sha256(binary)}
    (tmp_path / "axiom-rules-engine.provenance.json").write_text(json.dumps(receipt))
    assert grid.verified_engine(str(binary), "b" * 40)["commit"] == "b" * 40
    with pytest.raises(grid.GridError, match="not from the pin"):
        grid.verified_engine(str(binary), "c" * 40)


def test_another_policyengine_version_is_refused(data, monkeypatch) -> None:
    pins = data["policyengine_inputs"]["pins"]
    commit = pins["policyengine-us"]["commit"]
    versions = {name: pin["version"] for name, pin in pins.items()}
    monkeypatch.setattr(grid.importlib.metadata, "version", lambda name: versions[name])
    source = {"url": f"https://github.com/PolicyEngine/policyengine-us/archive/{commit}.tar.gz"}
    monkeypatch.setattr(grid.importlib.metadata, "distribution", lambda name: SimpleNamespace(read_text=lambda file: json.dumps(source)))
    assert grid.installed_policyengine(pins)["policyengine-us"] == pins["policyengine-us"]
    source["url"] = "https://example.invalid/policyengine-us.tar.gz"
    with pytest.raises(grid.GridError, match="not installed from commit"):
        grid.installed_policyengine(pins)
    versions["policyengine-us"] = "2.276.19"
    with pytest.raises(grid.GridError, match="not the pinned 2.277.2"):
        grid.installed_policyengine(pins)


def test_the_lock_file_holds_the_pins(data) -> None:
    lock = (grid.GRID / "policyengine.lock").read_text()
    pins = data["policyengine_inputs"]["pins"]
    assert f"archive/{pins['policyengine-us']['commit']}.tar.gz" in lock
    for name in ("policyengine-core", "spm-calculator"):
        assert f"\n{name}=={pins[name]['version']} " in lock
    requirements = [line for line in lock.splitlines() if line and not line.startswith(("#", " "))]
    assert len(requirements) > 40
    assert all(line.endswith("\\") for line in requirements)


def test_a_changed_rulespec_tree_is_refused(tmp_path) -> None:
    def git(*args: str) -> str:
        identity = ["-c", "user.name=test", "-c", "user.email=test@example.invalid"]
        return subprocess.run(["git", "-C", str(tmp_path), *identity, *args], check=True, capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    (tmp_path / "rule.yaml").write_text("a: 1\n")
    git("add", "-A")
    git("commit", "-qm", "rules")
    commit = git("rev-parse", "HEAD")
    assert grid.clean_commit(tmp_path, commit) == commit
    with pytest.raises(grid.GridError, match="not at"):
        grid.clean_commit(tmp_path, "0" * 40)
    (tmp_path / "rule.yaml").write_text("a: 2\n")
    with pytest.raises(grid.GridError, match="has changes"):
        grid.clean_commit(tmp_path, commit)


# --- the workflow -------------------------------------------------------------


def chosen_commits(tmp_path, pinned: str, refs: str) -> subprocess.CompletedProcess:
    """The first job's own script, with full hashes only, so it asks no server."""
    (step,) = [step for step in yaml.safe_load(WORKFLOW.read_text())["jobs"]["refs"]["steps"] if step.get("id") == "refs"]
    code = step["run"].split("<<'PY'\n", 1)[1].rsplit("PY", 1)[0]
    environment = {**os.environ, "REFS": refs, "RULESPEC_US_4444": pinned, "BOTH_YEARS_4444": "us-ca us-ny", "GITHUB_OUTPUT": str(tmp_path / "output")}
    return subprocess.run([sys.executable, "-c", code], env=environment, capture_output=True, text=True, check=False)


def test_the_placeholder_stops_the_first_job(tmp_path) -> None:
    for pinned in ("PUT-THE-FULL-HASH-HERE", "c" * 9):
        ran = chosen_commits(tmp_path, pinned, f"{'d' * 40} {pinned}")
        assert ran.returncode != 0
        assert f"RULESPEC_US_4444 is not a full commit hash: {pinned}" in ran.stderr
        assert not (tmp_path / "output").exists()
    assert chosen_commits(tmp_path, "c" * 40, f"{'d' * 40} {'c' * 40}").returncode == 0
    main, pinned = json.loads((tmp_path / "output").read_text().removeprefix("refs="))
    assert main == {"ref": "d" * 40, "commit": "d" * 40, "name": "d" * 9, "both_years": ""}
    assert pinned == {"ref": "c" * 40, "commit": "c" * 40, "name": "c" * 9, "both_years": "us-ca us-ny"}


def test_the_workflow_names_the_commit_in_one_place() -> None:
    text = WORKFLOW.read_text()
    pinned = yaml.safe_load(text)["env"]["RULESPEC_US_4444"]
    assert pinned == "PUT-THE-FULL-HASH-HERE" or grid.FULL_COMMIT.fullmatch(pinned)
    assert text.count(pinned) == 1
    assert set(re.findall(r"\b[0-9a-f]{40}\b", text)) <= {pinned}


def test_the_workflow_hands_over_the_head_and_the_named_programs() -> None:
    workflow = yaml.safe_load(WORKFLOW.read_text())
    assert workflow["env"]["BOTH_YEARS_4444"] == "us-ca us-ny"
    steps = {step.get("name"): step for step in workflow["jobs"]["compare"]["steps"]}
    write, check = steps["Write the results file"], steps["Check the results"]
    assert write["env"]["ORACLES_HEAD"] == "${{ github.event.pull_request.head.sha || github.sha }}"
    assert '--oracles-head "$ORACLES_HEAD"' in write["run"]
    assert check["env"]["BOTH_YEARS"] == "${{ matrix.rulespec.both_years }}"
    assert '--both-years "$BOTH_YEARS"' in check["run"]


# --- the map ------------------------------------------------------------------


def test_every_listed_input_has_one_place_and_a_true_reason(data) -> None:
    facts = grid.without_law(data["households"])
    for state in facts["states"]:
        listed = grid._listed(data["program_inputs"], state)
        assert len(listed) > 100
        asked = {
            name: grid.Asked(isinstance(entry["value"], bool) if kind != "from_household" else isinstance(grid.words(facts, "H1", state, "2026-10")[entry], bool), {"Household"} if not name.startswith(("member_", "student_")) else {"Person"})
            for name, (kind, entry) in listed.items()
        }
        for household in facts["households"]:
            for month in facts["months"]:
                values = grid.program_inputs(data["program_inputs"], facts, asked, household, state, month)
                assert set(values) == set(listed)
