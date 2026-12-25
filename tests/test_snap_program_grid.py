"""The SNAP program grid, without an engine and without PolicyEngine."""

from __future__ import annotations

import copy
import importlib.util
import json
import math
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("snap_program_grid", ROOT / "scripts/snap_program_grid.py")
grid = importlib.util.module_from_spec(SPEC)
sys.modules["snap_program_grid"] = grid
SPEC.loader.exec_module(grid)

RUN = {"created_utc": "2026-12-25T00:00:00Z", "run_url": "https://example.invalid/run", "axiom_oracles_commit": "a" * 40}


@pytest.fixture
def data() -> dict:
    return grid.load()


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
    assert grid.read_answer(program, outputs, steps)["benefit"] == "24"
    with pytest.raises(grid.GridError, match="snap_benefit is"):
        grid.read_answer(program, {**outputs, "us:test#snap_benefit": {"value": {"value": "NaN"}}}, steps)
    with pytest.raises(KeyError):
        grid.read_answer(program, {name: found for name, found in outputs.items() if name != "us:test#snap_benefit"}, steps)
    with pytest.raises(grid.GridError, match="not a finite number"):
        grid.pe_number(float("nan"))
    assert grid.pe_number(596.5000003) == "596.5"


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
    """Eligible in September and not in October; a county's cash aid when asked."""

    def __init__(self, pe_map: dict, aid: float = 0) -> None:
        self.aid = aid
        names = {
            *pe_map["read_back"], *pe_map["steps"].values(), *pe_map["answer"].values(), *pe_map["also_read"],
            "alimony_income", "ca_ala_general_assistance",
        }
        years = {"alimony_income", "housing_cost"}
        self.tax_benefit_system = SimpleNamespace(
            variables={
                name: SimpleNamespace(
                    definition_period="year" if name in years else "month",
                    value_type=str if name == "snap_utility_allowance_type" else float, quantity_type="flow",
                )
                for name in names
            },
            parameters=lambda date: SimpleNamespace(gov=SimpleNamespace(usda=SimpleNamespace(snap=SimpleNamespace(income=SimpleNamespace(
                sources=SimpleNamespace(unearned=["alimony_income"], unearned_spm_unit=["ca_ala_general_assistance"])
            ))))),
        )

    def calculate(self, name: str, period: str):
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


def test_cash_aid_that_nobody_stated_is_read_back(data) -> None:
    found = grid.read_policyengine(Simulation(data["policyengine_inputs"], aid=40), data["policyengine_inputs"], "2026-10")
    assert found["unearned_items_above_zero"]["ca_ala_general_assistance"] == "40"


# --- compare and check --------------------------------------------------------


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
                ours.append({**key, "eligible": eligible, "benefit": steps["allotment"] if eligible else "0", "steps": steps})
                theirs.append({
                    **key, "eligible": True, "benefit": grid.plain(law["cents_kept"]["allotment"]), "steps": grid.law_column(law, "cents_kept"),
                    "read_back": {read: found if isinstance(found := words[word], str) else grid.plain(found) for read, word in data["policyengine_inputs"]["read_back"].items()},
                    "unearned_items_above_zero": {"alimony_income": grid.plain(case["alimony"])} if case["alimony"] else {},
                })
        for entry_name, entry in explanations["explanations"].items():
            for case in entry["cases"]:
                if case["when"] == builds[state] and grid._applies(case["programs"], state) and case["closing_change"] != ["rounding"]:
                    steps = grid.law_column(facts["law"][case["household"]][case["month"]], "cents_dropped")
                    diagnostics.append({"state": state, "explanation": entry_name, "household": case["household"], "month": case["month"], "changes": case["closing_change"], "eligible": True, "benefit": steps["allotment"], "steps": steps})
    engine = {"commit": "b" * 40, "version": "0", "binary_sha256": "c" * 64, "source_status": "verified build receipt", "repository": "engine"}
    program = {field: "x" for field in grid.PROGRAM_STAMP} | {"years_joined": [], "typed_results": ["household_is_categorically_eligible"]}
    axiom = {
        "stamp": {
            "rulespec_us_commit": "d" * 40, "rulespec_us_ref": "main", "axiom_compose_commit": "e" * 40,
            "engine_that_compiled": engine, "engine_that_executed": engine, "second_engine": {"status": "not run"},
            "axiom_corpus_commit": "f" * 40, "corpus_release": "release", "corpus_release_sha256": "0" * 64,
        },
        "files": grid.file_hashes(), "programs": {
            state: {**program, "build": builds[state], "facts_the_program_does_not_take": ["resources"] if state in NO_SAVINGS_TEST else []}
            for state in facts["states"]
        },
        "rows": ours, "second_engine_rows": [], "diagnostics": diagnostics,
    }
    pins = data["policyengine_inputs"]["pins"]
    pe = {"stamp": {**pins, "python": "3.13", "lock_sha256": "1" * 64}, "files": grid.file_hashes(), "rows": theirs}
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
    assert count["explained"] == {"joined": {"E1": 11, "E2": 11}, "one_year": {"E1": 11, "E3": 22, "E4": 11}}[build]
    assert "all 11" in grid.summary(results)


@pytest.mark.parametrize(
    ("joined", "same", "explained"),
    [
        (("us-ca", "us-ny"), 37, {"E1": 11, "E2": 2, "E3": 18, "E4": 9}),
        (("us-al", "us-ca", "us-fl", "us-ga", "us-ma", "us-nc", "us-ny", "us-sc", "us-tn"), 51, {"E1": 11, "E2": 9, "E3": 4, "E4": 2}),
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


def test_equal_totals_do_not_hide_two_wrong_states(data) -> None:
    results = grid.compare(data, *sides(data, "one_year", ("us-ca",)), RUN)
    results["programs"]["us-ca"]["build"], results["programs"]["us-ny"]["build"] = "one_year", "joined"
    found = grid.problems(results, data)
    assert "us-ca: equal: 3, expected 2" in found
    assert "us-ny: equal: 2, expected 3" in found


def test_the_other_builds_explanations_are_refused(data) -> None:
    axiom, pe = sides(data, "one_year")
    for program in axiom["programs"].values():
        program["build"] = "joined"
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
    for program in axiom["programs"].values():
        program["typed_results"] = []
    results = grid.compare(data, axiom, pe, RUN)
    assert row_of(results, "us-ca", "H1", "2026-09")["status"] == grid.FACTS_DIFFER
    verdict = results["state_verdicts"]["us-ca"]
    assert verdict["verdict"] == "not passed"
    assert "facts not the same: 1 row" in verdict["reasons"]
    assert grid.problems(results, data)


def test_a_state_passes_only_without_an_open_fault_or_a_typed_result(data) -> None:
    axiom, pe = sides(data, "joined")
    verdict = grid.compare(data, axiom, pe, RUN)["state_verdicts"]["us-al"]
    assert verdict["reasons"] == ["E1 stands in 1 row: our program is wrong", "the program doesn't test savings (rulespec-us#2871)", "typed in, not tested: household_is_categorically_eligible"]
    clean = [{"status": grid.EQUAL}]
    program = {"typed_results": [], "facts_the_program_does_not_take": []}
    assert grid.state_verdict(data["explanations"], program, clean) == {"verdict": "passed", "reasons": []}


def test_a_program_that_does_not_test_savings_never_passes(data) -> None:
    program = {"typed_results": [], "facts_the_program_does_not_take": ["resources", "utility_bills"]}
    verdict = grid.state_verdict(data["explanations"], program, [{"status": grid.EQUAL}])
    assert verdict == {"verdict": "not passed", "reasons": ["the program doesn't test savings (rulespec-us#2871)"]}
    # Read from the map, which must hold exactly what each built program asks for.
    facts = grid.without_law(data["households"])
    for state in facts["states"]:
        listed = grid._listed(data["program_inputs"], state).values()
        asks = any(entry == "resources" if kind == "from_household" else kind == "not_so" and "resources" in entry["because"] for kind, entry in listed)
        assert asks is (state not in NO_SAVINGS_TEST)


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
        grid.compare(data, *sides(grid.load(), "joined"), RUN)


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
