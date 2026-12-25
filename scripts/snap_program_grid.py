#!/usr/bin/env python3
"""Compare the eleven State SNAP programs with PolicyEngine US on written households.

Four commands, run apart so that neither calculator can see the other's answer:

  axiom         builds the real programs of one rulespec-us commit with that
                repository's own tool and pins, and runs the households
  policyengine  runs the same households in PolicyEngine US, in its own environment
  compare       joins the two with the law's hand answers into one results file
  check         fails on a missing row, an unexplained difference, an unfinished
                stamp or a count that isn't the expected one

The facts, the maps and the explanations are in ``snap_program_grid/``. A fact
that a program asks for and the map doesn't list stops the run; nothing is
filled in. A fact that a side never takes is either named in the State's verdict
or stops a household that states it. The rows test the federal chain and its
wiring, no State's own rule.
"""

from __future__ import annotations

import argparse
import calendar
import copy
import dataclasses
import hashlib
import importlib.metadata
import json
import math
import os
import platform
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
GRID = ROOT / "snap_program_grid"
FILES = ("households", "program_inputs", "policyengine_inputs", "explanations")
RESULTS_SCHEMA = "axiom.snap_program_grid.v1"
STEPS = ("gross_income", "earned_income_deduction", "shelter_deduction", "net_income", "allotment")

EQUAL = "equal"
SAME_ANSWER = "equal answer, different steps"
EXPLAINED = "explained"
UNEXPLAINED = "unexplained"
FACTS_DIFFER = "facts not the same"
ERROR = "error"
NOT_SCORED = "not scored"

# The only names that may be set in PolicyEngine. Never an eligibility, a
# deduction, an allotment or a utility type.
MAY_BE_SET = {
    "person": {
        "age", "employment_income", "weekly_hours_worked_before_lsr", "alimony_income", "rent",
        "weekly_snap_work_program_hours", "ssi", "bank_account_assets",
    },
    "spm_unit": {"tanf", "has_heating_expense", "has_cooling_expense"},
    "household": {"state_code", "county"},
}

# What a household or a person of it states besides the facts that hold for all.
HOUSEHOLD_FACTS = ("people", "wages", "weekly_hours", "alimony", "rent")
# The words that are worked out from other facts, and those facts.
WORKED_OUT = {
    "first_person": {"people"},
    "has_wages": {"wages"},
    "gross_income": {"wages", "alimony"},
    "weekly_wages": {"wages"},
    "monthly_hours": {"weekly_hours"},
    "twenty_paid_hours": {"weekly_hours"},
    "twenty_program_hours": {"work_program_hours"},
    "twenty_combined_hours": {"weekly_hours", "work_program_hours"},
    "poverty_amount": {"people"},
    "pays_for_shelter": {"rent"},
    "cash_assistance_amount": {"cash_assistance"},
}
# PolicyEngine's own answer to "is this household let in by a categorical route?"
CATEGORICAL_ROUTE = "meets_snap_categorical_eligibility"
FULL_COMMIT = re.compile(r"[0-9a-f]{40}")


class GridError(ValueError):
    """The run can't go on without guessing."""


def sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load(grid: Path = GRID) -> dict[str, dict]:
    return {name: yaml.safe_load((grid / f"{name}.yaml").read_text()) for name in FILES}


def without_law(households: dict) -> dict:
    """The facts alone: what either calculator may see."""
    return {key: value for key, value in households.items() if key != "law"}


# --- facts --------------------------------------------------------------------


def words(facts: dict, household: str, state: str, month: str, person: int | None = None) -> dict:
    """The household's plain words, or one person's. Money is a month's."""
    case, always, place = facts["households"][household], facts["always"], facts["states"][state]
    if unknown := sorted(set(case) - set(always) - {*HOUSEHOLD_FACTS, "about"}):
        raise GridError(f"{household} states facts that the grid doesn't know: {unknown}")
    first = person in (None, 0)
    found = {**always, **{key: value for key, value in case.items() if key != "about"}}
    if not first:
        found.update(wages=0, weekly_hours=0, alimony=0, rent=0)
    if found["cash_assistance"]:
        raise GridError("cash assistance needs a stated amount; this grid has none")
    hours, program_hours = found["weekly_hours"], found["work_program_hours"]
    size = case["people"]
    found.update(
        first_person=first,
        has_wages=found["wages"] > 0,
        gross_income=found["wages"] + found["alimony"],
        weekly_wages=_cents(Decimal(found["wages"]) * 12 / 52),
        monthly_hours=_cents(Decimal(hours) * 52 / 12),
        twenty_paid_hours=hours >= 20,
        twenty_program_hours=program_hours >= 20,
        twenty_combined_hours=hours > 0 and hours + program_hours >= 20,
        poverty_amount=facts["amounts"][month]["net_income_limit"][size],
        in_new_york_city=place["county"] in {
            f"{name}_COUNTY_NY" for name in ("BRONX", "KINGS", "NEW_YORK", "QUEENS", "RICHMOND")
        },
        pays_for_shelter=found["rent"] > 0,
        in_nassau_or_suffolk=place["county"] in {"NASSAU_COUNTY_NY", "SUFFOLK_COUNTY_NY"},
        cash_assistance_amount=0,
        state_code=place["code"],
        county=place["county"],
        zero=0,
        no_utility_type="NONE",
    )
    return found


def _cents(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), ROUND_HALF_UP)


def facts_not_taken(facts: dict, taken: set[str]) -> list[str]:
    """The facts of the grid that no word in ``taken`` carries."""
    carried = {fact for word in taken for fact in WORKED_OUT.get(word, {word})}
    return sorted({*facts["always"], *HOUSEHOLD_FACTS} - carried)


def refuse_unheard(side: str, household: str, found: dict, untaken: list[str], only_as: dict) -> None:
    """Stop when the household states something that this side would never hear."""
    for fact in untaken:
        if fact in only_as and found[fact] != only_as[fact]:
            raise GridError(f"{side} isn't told {fact}, so it must be {only_as[fact]!r}; {household} says {found[fact]!r}")


def facts_program_does_not_take(program_map: dict, facts: dict, state: str) -> list[str]:
    words_taken: set[str] = set()
    for kind, entry in _listed(program_map, state).values():
        if kind == "from_household":
            words_taken.add(entry)
        elif kind == "not_so":
            words_taken |= set(entry["because"])
    return facts_not_taken(facts, words_taken)


def facts_policyengine_is_not_told(pe_map: dict, facts: dict) -> list[str]:
    words_taken = {entry["from"] for inputs in pe_map["inputs"].values() for entry in inputs.values()}
    return facts_not_taken(facts, {*words_taken, "people"})


def gap_issue(gap: dict, state: str) -> str | None:
    """The one issue of a gap for one program."""
    found = [entry["issue"] for entry in gap["issues"] if _applies(entry["programs"], state)]
    return found[0] if len(found) == 1 else None


def validate_facts(data: dict) -> None:
    """Every fact that a side never takes is open in the verdict, or refused when stated."""
    facts, never_asked = data["households"], data["explanations"]["never_asked"]
    only_as, not_told = data["program_inputs"]["only_as"], data["policyengine_inputs"]["not_told"]
    for state in facts["states"]:
        for fact in facts_program_does_not_take(data["program_inputs"], facts, state):
            if fact in only_as:
                continue
            if fact not in never_asked or not gap_issue(never_asked[fact], state):
                raise GridError(f"{state} never takes {fact}, and neither never_asked (with one issue) nor only_as says so")
    untold = facts_policyengine_is_not_told(data["policyengine_inputs"], facts)
    if untold != sorted(not_told):
        raise GridError(f"not_told must hold the facts that PolicyEngine isn't given: {sorted(set(untold) ^ set(not_told))}")


# --- our side: the inputs of a built program ----------------------------------


@dataclasses.dataclass
class Asked:
    """An input that the outputs can reach."""

    yes_or_no: bool = False
    entities: set[str] = dataclasses.field(default_factory=set)
    # The names under which a newer engine takes the input: by the module of a
    # rule that reads it, or bare when that rule belongs to the program itself.
    request_names: set[str] = dataclasses.field(default_factory=set)


def inputs_asked(program: dict, outputs: list[str]) -> tuple[dict[str, Asked], set[str]]:
    """Every input that ``outputs`` can reach, and every rule on the way.

    The walk is the one of rulespec-us's tests/test_snap_programs_fiscal_2027.py
    (rulespec-us#4444, da9828ae). It also notes whether an input is read for the
    household or, inside a count over the members, for a person.
    """
    rules = {rule["name"]: rule for rule in program["derived"]}
    asked: dict[str, Asked] = {}
    seen: set[str] = set()
    pending = list(outputs)

    def walk(node: Any, entity: str, owner: str | None) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item, entity, owner)
        elif isinstance(node, dict):
            kind = node.get("kind")
            if kind in ("input", "input_or_else"):
                need = asked.setdefault(node["name"], Asked())
                need.entities.add(entity)
                module = owner.split("#", 1)[0] if owner and "#" in owner else ""
                need.request_names.add(f"{module}#input.{node['name']}" if module else node["name"])
            if kind == "comparison":
                sides = [node["left"], node["right"]]
                if any(side["kind"] == "literal" and side["value"]["kind"] == "bool" for side in sides):
                    for side in sides:
                        if side["kind"] == "input":
                            asked.setdefault(side["name"], Asked()).yes_or_no = True
            for key, value in node.items():
                if isinstance(value, str) and value in rules:
                    pending.append(value)
                walk(value, "Person" if key == "where" else entity, owner)

    for relation in program["relations"]:
        walk(relation.get("derivation"), "Person", relation["name"])
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        if name not in rules:
            raise GridError(f"the program has no rule named {name}")
        seen.add(name)
        body = {key: value for key, value in rules[name].items() if key not in ("name", "source")}
        walk(body, "Person" if rules[name].get("entity") == "Person" else "Household", rules[name].get("id"))
    return asked, seen


def utility_amounts_read(program: dict, outputs: list[str], month: str) -> dict[str, str]:
    """The utility amounts that the outputs can reach, each with the first day of
    the version that ``month`` uses. Empty when the program reads none."""
    tables = {
        parameter["name"]: parameter for parameter in program["parameters"]
        if "utilit" in parameter["name"] and parameter.get("unit") == "USD"
    }
    _, reached = inputs_asked(program, outputs)
    found: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, str):
            found.update({node} & set(tables))
        elif isinstance(node, (list, dict)):
            for item in node.values() if isinstance(node, dict) else node:
                walk(item)

    for rule in program["derived"]:
        if rule["name"] in reached:
            walk({key: value for key, value in rule.items() if key not in ("name", "source")})
    start = month_bounds(month)["start"]
    return {
        name: max((version["effective_from"] for version in tables[name]["versions"] if version["effective_from"] <= start), default="none in force")
        for name in sorted(found)
    }


def _applies(programs: Any, state: str) -> bool:
    return programs == "all" or state in programs


def _listed(program_map: dict, state: str) -> dict[str, tuple[str, Any]]:
    """Input name -> (list, entry) for one program; a name listed twice is refused."""
    found: dict[str, tuple[str, Any]] = {}

    def add(name: str, kind: str, entry: Any) -> None:
        if name in found:
            raise GridError(f"{state}: {name} is listed twice in program_inputs.yaml")
        found[name] = (kind, entry)

    for word, names in program_map["from_household"].items():
        for name, programs in names.items():
            if _applies(programs, state):
                add(name, "from_household", word)
    for block in program_map["not_so"]:
        if _applies(block["programs"], state):
            for name in block["names"]:
                add(name, "not_so", block)
    for kind in ("state_choice", "typed_result"):
        for name, entry in program_map[kind].items():
            if _applies(entry["programs"], state):
                add(name, kind, entry)
    return found


def program_inputs(
    program_map: dict, facts: dict, asked: dict[str, Asked], household: str, state: str, month: str
) -> dict[str, dict[str, Any]]:
    """Input name -> entity id -> value. Stops on a name that isn't listed."""
    listed = _listed(program_map, state)
    unlisted, unknown = sorted(set(asked) - set(listed)), sorted(set(listed) - set(asked))
    if unlisted:
        raise GridError(f"{state} asks for inputs that program_inputs.yaml doesn't list: {unlisted}")
    if unknown:
        raise GridError(f"{state} doesn't ask for these names of program_inputs.yaml: {unknown}")
    size = facts["households"][household]["people"]
    of_household = words(facts, household, state, month)
    of_person = [words(facts, household, state, month, number) for number in range(size)]
    refuse_unheard(state, household, of_household, facts_program_does_not_take(program_map, facts, state), program_map["only_as"])
    values: dict[str, dict[str, Any]] = {}
    for name, need in asked.items():
        kind, entry = listed[name]
        if kind == "not_so":
            for fact, required in entry["because"].items():
                if type(of_household[fact]) is not type(required) or of_household[fact] != required:
                    raise GridError(f"{state}: {name} is {entry['value']!r} because {fact} is {required!r}; {household} says {of_household[fact]!r}")
        values[name] = {}
        for entity in sorted(need.entities):
            who = {f"p{number}": found for number, found in enumerate(of_person)} if entity == "Person" else {"h": of_household}
            for identifier, found in who.items():
                value = found[entry] if kind == "from_household" else entry["value"]
                if isinstance(value, bool) is not need.yes_or_no:
                    raise GridError(f"{state}: {name} needs {'yes or no' if need.yes_or_no else 'a number'}, not {value!r}")
                values[name][identifier] = value
    check_same_facts(program_map, values, size, state)
    return values


def check_same_facts(program_map: dict, values: dict[str, dict[str, Any]], size: int, state: str) -> None:
    """Inputs that state one fact twice must agree."""
    for group in program_map["same_fact"]:
        present = {name: values[name] for name in group if name in values}
        if len({json.dumps(found, sort_keys=True, default=str) for found in present.values()}) > 1:
            raise GridError(f"{state}: these inputs state the same fact with different values: {present}")

    def one(*names: str) -> Decimal:
        return sum((Decimal(str(values[name]["h"])) for name in names if name in values), Decimal(0))

    if one("household_size") != size:
        raise GridError(f"{state}: household_size is {one('household_size')} and there are {size} member records")
    earned = one("snap_gross_monthly_earned_income", "snap_countable_earned_income")
    unearned = one("snap_total_monthly_unearned_income", "direct_support_and_alimony_payments")
    weekly = sum((Decimal(str(value)) for value in values["member_weekly_wages"].values()), Decimal(0))
    if abs(weekly * 52 / 12 - earned) > Decimal("0.05"):
        raise GridError(f"{state}: weekly wages of {weekly} don't match monthly wages of {earned}")
    if "household_gross_income" in values and one("household_gross_income") != earned + unearned:
        raise GridError(f"{state}: household_gross_income differs from the stated incomes")


def member_relations(program_map: dict, program: dict, state: str) -> list[str]:
    """The relations that get a record for each person. An unlisted one stops the run."""
    members, empty = program_map["relations"]["members"], program_map["relations"]["empty"]
    found = []
    for relation in program["relations"]:
        if relation.get("derivation"):
            continue
        name = relation["name"].rsplit("#relation.", 1)[-1]
        if name in members and relation["arity"] == 2:
            found.append(relation["name"])
        elif name not in empty:
            raise GridError(f"{state} has a relation that program_inputs.yaml doesn't list: {relation['name']}")
    return found


def month_bounds(month: str) -> dict[str, str]:
    year, number = map(int, month.split("-"))
    return {"start": f"{month}-01", "end": f"{month}-{calendar.monthrange(year, number)[1]:02d}"}


def step_rules(program_map: dict, program: dict) -> dict[str, str]:
    """Our step -> rule name. Stops when the benefit doesn't read the rule."""
    _, reached = inputs_asked(program, ["snap_benefit"])
    missing = {step: name for step, name in program_map["steps"].items() if name not in reached}
    if missing:
        raise GridError(f"the benefit doesn't read these steps: {missing}")
    return dict(program_map["steps"])


def request(
    program: dict, values: dict, relations: list[str], size: int, month: str, names: list[str],
    asked: dict[str, Asked] | None = None,
) -> dict:
    """The engine's request. With ``asked`` it names each input as a newer engine wants it."""
    interval = month_bounds(month)
    ids = {rule["name"]: rule.get("id", rule["name"]) for rule in program["derived"]}

    def typed(value: Any) -> dict:
        return {"kind": "bool", "value": value} if isinstance(value, bool) else {"kind": "decimal", "value": str(value)}

    return {
        "mode": "explain",
        "dataset": {
            "inputs": [
                {
                    "name": min(asked[name].request_names) if asked else f"us:program#input.{name}",
                    "entity": "Household" if identifier == "h" else "Person",
                    "entity_id": identifier,
                    "interval": interval,
                    "value": typed(value),
                }
                for name, by_entity in values.items()
                for identifier, value in by_entity.items()
            ],
            "relations": [
                {"name": name, "tuple": [f"p{number}", "h"], "interval": interval}
                for name in relations
                for number in range(size)
            ],
        },
        "queries": [
            {"entity_id": "h", "period": {"period_kind": "month", **interval}, "outputs": [ids[name] for name in names]}
        ],
    }


def execute(engine: str, artifact: Path, asked: dict) -> dict:
    ran = subprocess.run(
        [engine, "run-compiled", "--artifact", str(artifact)],
        input=json.dumps(asked), capture_output=True, text=True, timeout=600, check=False,
    )
    if ran.returncode:
        raise GridError((ran.stderr or ran.stdout).strip()[:2000])
    return json.loads(ran.stdout)["results"][0]["outputs"]


def read_answer(program: dict, outputs: dict, steps: dict[str, str]) -> dict:
    """Eligibility, benefit and steps as the engine gave them. Never a default."""
    ids = {rule["name"]: rule.get("id", rule["name"]) for rule in program["derived"]}

    def number(name: str) -> str:
        value = Decimal(str(outputs[ids[name]]["value"]["value"]))
        if not value.is_finite():
            raise GridError(f"{name} is {value}")
        return plain(value)

    outcome = outputs[ids["snap_eligible"]]["outcome"]
    if outcome not in ("holds", "not_holds"):
        raise GridError(f"snap_eligible is {outcome!r}")
    return {
        "eligible": outcome == "holds",
        "benefit": number("snap_benefit"),
        "steps": {step: number(name) for step, name in steps.items()},
    }


def plain(value: Any) -> str:
    """A number as text without trailing zeros, so that 24, 24.0 and "24" are one."""
    text = format(Decimal(str(value)).normalize(), "f")
    return "0" if text == "-0" else text


def changed_program(artifact: dict, change: dict, month: str) -> dict:
    """A copy of the built program with a law amount put in, for a diagnostic run."""
    changed = copy.deepcopy(artifact)
    rules = {rule["name"]: rule for rule in changed["program"]["derived"]}
    parameters = {parameter["name"]: parameter for parameter in changed["program"]["parameters"]}
    for name, amount in (change.get("rules") or {}).items():
        if name not in rules:
            raise GridError(f"diagnostic run: no rule named {name}")
        rules[name].pop("versions", None)
        rules[name]["expr"] = {"kind": "literal", "value": {"kind": "decimal", "value": str(amount)}}
    start = month_bounds(month)["start"]
    for name, amounts in (change.get("parameters") or {}).items():
        if name not in parameters:
            raise GridError(f"diagnostic run: no parameter named {name}")
        versions = [version for version in parameters[name]["versions"] if version["effective_from"] <= start]
        version = max(versions, key=lambda found: found["effective_from"])
        for index, amount in amounts.items():
            if str(index) not in version["values"]:
                raise GridError(f"diagnostic run: {name} has no value {index}")
            version["values"][str(index)] = {"kind": "decimal", "value": str(amount)}
    return changed


# --- our side: the command ----------------------------------------------------


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout.strip()


def clean_commit(root: Path, expected: str) -> str:
    """The checkout's commit; refuses another commit or a changed tree."""
    head = git(root, "rev-parse", "HEAD")
    if head != expected:
        raise GridError(f"rulespec-us is at {head}, not at {expected}")
    if git(root, "status", "--porcelain", "--untracked-files=all"):
        raise GridError("the rulespec-us tree has changes")
    return head


def toolchain(root: Path) -> dict[str, str]:
    import tomllib

    pins = tomllib.loads((root / ".axiom/workflow-toolchain.toml").read_text())["workflow_toolchain"]
    release = tomllib.loads((root / ".axiom/toolchain.toml").read_text())["toolchain"]
    found = {key: str(pins[key]) for key in ("axiom_compose_ref", "axiom_artifact_rules_engine_ref", "axiom_rules_engine_ref", "axiom_corpus_ref")}
    for key, value in found.items():
        if not re.fullmatch(r"[0-9a-f]{40}", value):
            raise GridError(f"{key} is not a full commit")
    return {**found, "corpus_release": release["axiom_corpus_release"], "corpus_release_sha256": release["axiom_corpus_release_content_sha256"]}


def verified_engine(binary: str, commit: str) -> dict:
    """The engine's build receipt; refuses an engine without one or at another commit."""
    sys.path.insert(0, str(ROOT))
    from axiom_oracles.engine_identity import (
        EngineIdentityError,
        require_verified_engine_receipt,
    )

    try:
        receipt = require_verified_engine_receipt(binary)
    except EngineIdentityError as error:
        raise GridError(str(error)) from error
    if receipt["commit"] != commit:
        raise GridError(f"the engine was built from {receipt['commit']}, not from the pin {commit}")
    return {key: receipt[key] for key in ("repository", "commit", "version", "binary_sha256", "source_status")}


def installed_composer(commit: str) -> str:
    source = json.loads(importlib.metadata.distribution("axiom-compose").read_text("direct_url.json") or "{}")
    found = source.get("vcs_info", {}).get("commit_id")
    if found != commit:
        raise GridError(f"axiom-compose is installed from {found}, not from the pin {commit}")
    return commit


def years_joined(joins: list[dict]) -> list[str]:
    return sorted({period["from"] for join in joins for period in join["periods"]})


def build_programs(root: Path, states: list[str], engine: str, out: Path) -> dict[str, dict]:
    """Build each program with rulespec-us's own tool; it joins the fiscal years."""
    sys.path.insert(0, str(root / "tools"))
    import build_program_artifacts as builder
    import dated_rule_join
    from axiom_compose import load_corpus_from_roots

    corpus = load_corpus_from_roots([root])
    modules, series = builder.corpus_modules(root, corpus), dated_rule_join.load_series(root)
    specs = {spec.jurisdiction: spec for spec in builder.discover_specs(root) if spec.program_id == "snap"}
    if missing := sorted(set(states) - set(specs)):
        raise GridError(f"rulespec-us has no SNAP program for {missing}")
    built = {}
    for state in states:
        spec, folder = specs[state], out / state
        folder.mkdir(parents=True)
        artifact = folder / "program.compiled.json"
        version, joins = builder.build_program(
            root, spec, folder / "program.rulespec.yaml", artifact, corpus, engine, series, modules
        )
        years = years_joined(joins)
        built[state] = {
            "artifact": artifact,
            "stamp": {
                "file": str(spec.spec_path),
                "file_sha256": sha256(root / spec.spec_path),
                "built_program_sha256": sha256(artifact),
                "engine_version": version,
                "build": "joined" if "2026-10-01" in years else "one_year",
                "years_joined": years,
            },
        }
        print(f"built {state}: {built[state]['stamp']['build']}", flush=True)
    return built


def diagnostic_cases(explanations: dict, build: str, state: str) -> list[dict]:
    """The changed-copy runs that the explanations ask for, without any answer."""
    found = []
    for name, entry in explanations["explanations"].items():
        for case in entry["cases"]:
            changes = case["closing_change"]
            if case["when"] != build or not _applies(case["programs"], state):
                continue
            if any(explanations["changes"][change].get("by_hand") for change in changes):
                continue
            found.append({"explanation": name, "household": case["household"], "month": case["month"], "changes": changes})
    return found


def run_state(data: dict, facts: dict, state: str, built: dict, engine: str, second: str | None) -> dict:
    artifact = json.loads(built["artifact"].read_text())
    program, program_map = artifact["program"], data["program_inputs"]
    asked, _ = inputs_asked(program, program_map["outputs"])
    steps = step_rules(program_map, program)
    relations = member_relations(program_map, program, state)
    names = [*program_map["outputs"], *steps.values()]
    listed = _listed(program_map, state)
    rows, again, asked_for = [], [], {}
    for household, case in facts["households"].items():
        for month in facts["months"]:
            values = program_inputs(program_map, facts, asked, household, state, month)
            key = {"state": state, "household": household, "month": month}
            wanted = (program, values, relations, case["people"], month, names)
            asked_for[household, month] = request(*wanted)
            rows.append({**key, **_attempt(engine, built["artifact"], asked_for[household, month], program, steps)})
            if second:
                again.append({**key, **_attempt(second, built["artifact"], request(*wanted, asked), program, steps)})
    diagnostics = []
    for case in diagnostic_cases(data["explanations"], built["stamp"]["build"], state):
        changed = artifact
        for change in case["changes"]:
            changed = changed_program(changed, data["explanations"]["changes"][change], case["month"])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "changed.compiled.json"
            path.write_text(json.dumps(changed))
            answer = _attempt(engine, path, asked_for[case["household"], case["month"]], program, steps)
        diagnostics.append({"state": state, **case, **answer})
    built["stamp"].update(
        inputs_asked=len(asked),
        typed_results=sorted(name for name, (kind, _) in listed.items() if kind == "typed_result"),
        state_choices=sorted(name for name, (kind, _) in listed.items() if kind == "state_choice"),
        facts_the_program_does_not_take=facts_program_does_not_take(program_map, facts, state),
        state_utility_amounts={
            "month": facts["months"][-1],
            "axiom_read_from_the_build": utility_amounts_read(program, program_map["outputs"], facts["months"][-1]),
            "policyengine_typed_in_not_read": facts["states"][state]["policyengine_utility_amounts"],
        },
    )
    return {"program": built["stamp"], "rows": rows, "second_engine_rows": again, "diagnostics": diagnostics}


def _attempt(engine: str, artifact: Path, asked: dict, program: dict, steps: dict) -> dict:
    """The answer, or the error as text: a failed row is an error, never a zero."""
    try:
        return read_answer(program, execute(engine, artifact, asked), steps)
    except (GridError, KeyError, ArithmeticError, json.JSONDecodeError) as error:
        return {"error": f"{type(error).__name__}: {error}"}


def command_axiom(args: argparse.Namespace) -> int:
    data = load()
    validate_facts(data)
    facts = without_law(data["households"])
    root = args.rulespec_root.resolve()
    commit = clean_commit(root, args.rulespec_commit)
    pins = toolchain(root)
    engine = str(args.engine.resolve())
    receipt = verified_engine(engine, pins["axiom_artifact_rules_engine_ref"])
    composer = installed_composer(pins["axiom_compose_ref"])
    second, second_receipt = None, {"status": "not run"}
    if args.second_engine:
        try:
            second_receipt = verified_engine(str(args.second_engine.resolve()), pins["axiom_rules_engine_ref"])
            second = str(args.second_engine.resolve())
        except GridError as error:
            second_receipt = {"status": f"not run: {error}"}
    with tempfile.TemporaryDirectory(prefix="snap-program-grid-") as folder:
        built = build_programs(root, list(facts["states"]), engine, Path(folder))
        found = {state: run_state(data, facts, state, built[state], engine, second) for state in facts["states"]}
    clean_commit(root, args.rulespec_commit)
    write(args.output, {
        "schema": "axiom.snap_program_grid.axiom.v1",
        "stamp": {
            "rulespec_us_commit": commit, "rulespec_us_ref": args.rulespec_ref, "axiom_compose_commit": composer,
            "engine_that_compiled": receipt, "engine_that_executed": receipt, "second_engine": second_receipt,
            "axiom_corpus_commit": pins["axiom_corpus_ref"], "corpus_release": pins["corpus_release"],
            "corpus_release_sha256": pins["corpus_release_sha256"],
        },
        "files": file_hashes(),
        "programs": {state: part["program"] for state, part in found.items()},
        **{key: [row for part in found.values() for row in part[key]] for key in ("rows", "second_engine_rows", "diagnostics")},
    })
    return 0


# --- PolicyEngine's side ------------------------------------------------------


def policyengine_situation(pe_map: dict, facts: dict, household: str, state: str) -> dict:
    """The situation, from the facts file alone. An input outside the list is refused."""
    for entity, inputs in pe_map["inputs"].items():
        if refused := sorted(set(inputs) - MAY_BE_SET.get(entity, set())):
            raise GridError(f"PolicyEngine may not be given {refused}")
    size = facts["households"][household]["people"]
    year = facts["months"][0][:4]
    stated = words(facts, household, state, facts["months"][0])
    refuse_unheard("PolicyEngine", household, stated, facts_policyengine_is_not_told(pe_map, facts), pe_map["not_told"])

    def given(entity: str, person: int | None = None) -> dict:
        found = words(facts, household, state, facts["months"][0], person)
        return {
            name: {year: found[entry["from"]] * entry.get("times", 1) if "times" in entry else found[entry["from"]]}
            for name, entry in pe_map["inputs"][entity].items()
        }

    people = [f"p{number}" for number in range(size)]
    return {
        "people": {name: given("person", number) for number, name in enumerate(people)},
        "tax_units": {f"tax_{name}": {"members": [name]} for name in people},
        "marital_units": {f"marital_{name}": {"members": [name]} for name in people},
        "families": {"family": {"members": people}},
        "spm_units": {"spm_unit": {"members": people, **given("spm_unit")}},
        "households": {"household": {"members": people, **given("household")}},
    }


def installed_policyengine(pins: dict) -> dict:
    """The installed versions; refuses any that isn't the pin."""
    found = {}
    for package, pin in pins.items():
        version = importlib.metadata.version(package)
        if version != pin["version"]:
            raise GridError(f"{package} {version} is installed, not the pinned {pin['version']}")
        found[package] = {"version": version}
        if "commit" in pin:
            source = json.loads(importlib.metadata.distribution(package).read_text("direct_url.json") or "{}")
            if pin["commit"] not in source.get("url", ""):
                raise GridError(f"{package} is not installed from commit {pin['commit']}")
            found[package]["commit"] = pin["commit"]
    return found


def pe_number(value: Any) -> str:
    """PolicyEngine's number as it is, without float noise under a cent."""
    if not math.isfinite(float(value)):
        raise GridError(f"not a finite number: {value}")
    return plain(Decimal(str(round(float(value), 2))))


def read_policyengine(simulation: Any, pe_map: dict, month: str) -> dict:
    system = simulation.tax_benefit_system

    def value(name: str) -> Any:
        """The unit's total for the month. A year's flow is divided by twelve, a count isn't."""
        variable = system.variables[name]
        if str(variable.definition_period).lower() == "month":
            found = simulation.calculate(name, month)
        else:
            found = simulation.calculate(name, month[:4])
            if variable.value_type is float and str(getattr(variable, "quantity_type", "flow")).lower() != "stock":
                found = found / 12
        found = getattr(found, "values", found)
        if hasattr(found, "decode_to_str"):
            found = found.decode_to_str()
        if variable.value_type in (float, int, bool):
            return found.sum()
        return str(found[0])

    lists = system.parameters(f"{month}-01").gov.usda.snap.income.sources
    items = [name for which in pe_map["unearned_lists"] for name in getattr(lists, which)]
    counted = {name: pe_number(value(name)) for name in items}
    answer = pe_map["answer"]
    read_back = {name: value(name) for name in pe_map["read_back"]}
    return {
        "eligible": bool(value(answer["eligible"])),
        "benefit": pe_number(value(answer["benefit"])),
        "steps": {step: pe_number(value(name)) for step, name in pe_map["steps"].items()},
        "read_back": {name: found if isinstance(found, str) else pe_number(found) for name, found in read_back.items()},
        "unearned_items_read": len(items),
        "unearned_items_above_zero": {name: found for name, found in counted.items() if found != "0"},
        "also_read": {name: pe_number(value(name)) for name in pe_map["also_read"]},
    }


def command_policyengine(args: argparse.Namespace) -> int:
    data = load()
    validate_facts(data)
    facts, pe_map = without_law(data["households"]), data["policyengine_inputs"]
    versions = installed_policyengine(pe_map["pins"])
    from policyengine_us import Simulation

    rows = []
    for state in facts["states"]:
        for household in facts["households"]:
            simulation = Simulation(situation=policyengine_situation(pe_map, facts, household, state))
            for month in facts["months"]:
                try:
                    answer = read_policyengine(simulation, pe_map, month)
                except (GridError, KeyError, ArithmeticError) as error:
                    answer = {"error": f"{type(error).__name__}: {error}"}
                rows.append({"state": state, "household": household, "month": month, **answer})
        print(f"ran {state}", flush=True)
    write(args.output, {
        "schema": "axiom.snap_program_grid.policyengine.v1",
        "stamp": {**versions, "python": platform.python_version(), "lock_sha256": sha256(GRID / "policyengine.lock")},
        "files": file_hashes(),
        "rows": rows,
    })
    return 0


# --- compare ------------------------------------------------------------------


def validate_explanations(explanations: dict) -> None:
    """An explanation is more than a label: it has a source, an issue and a closing change."""
    for name, entry in explanations["explanations"].items():
        for field in ("title", "who_is_wrong", "law", "source", "issue", "sentence", "cases"):
            if not entry.get(field):
                raise GridError(f"{name} has no {field}")
        for case in entry["cases"]:
            if not case.get("closing_change"):
                raise GridError(f"{name} has a case without a closing change")
            if unknown := sorted(set(case["closing_change"]) - set(explanations["changes"])):
                raise GridError(f"{name} names an unknown closing change: {unknown}")
            if case["when"] not in ("joined", "one_year"):
                raise GridError(f"{name} has an unknown build: {case['when']}")


def differing_facts(pe_map: dict, facts: dict, row: dict, axiom: dict, pe: dict) -> list[str]:
    """What either side counted that the facts don't state."""
    found = words(facts, row["household"], row["state"], row["month"])
    problems = []
    for name, word in pe_map["read_back"].items():
        expected = found[word] if isinstance(found[word], str) else plain(found[word])
        if pe["read_back"][name] != expected:
            problems.append(f"PolicyEngine counted {name} as {pe['read_back'][name]}; the facts say {expected}")
    for name, amount in pe["unearned_items_above_zero"].items():
        word = pe_map["unearned_stated"].get(name)
        if word is None or amount != plain(found[word]):
            problems.append(f"PolicyEngine counted {name} as {amount}, which the facts don't state")
    if axiom["steps"]["gross_income"] != plain(found["gross_income"]):
        problems.append(f"our program counted gross income as {axiom['steps']['gross_income']}; the facts say {found['gross_income']}")
    return problems


def first_difference(ours: dict, theirs: dict) -> list | None:
    """The first step where the two sides part, with both amounts."""
    for step in STEPS:
        if ours[step] != theirs[step]:
            return [step, ours[step], theirs[step]]
    return None


def law_column(law: dict, name: str) -> dict[str, str]:
    return {step: plain(law[name][step]) for step in STEPS}


def is_law(side: dict, law: dict, column: str) -> bool:
    """Every step, the eligibility and the benefit are the law's in this rounding."""
    steps = law_column(law, column)
    return side["eligible"] is law["eligible"] and side["steps"] == steps and side["benefit"] == steps["allotment"]


def matching_case(explanations: dict, build: str, row: dict, axiom: dict, pe: dict, parts: list | None) -> tuple[str, dict] | None:
    here = {
        "eligible": [axiom["eligible"], pe["eligible"]],
        "benefit": [axiom["benefit"], pe["benefit"]],
        "first_step": parts,
    }
    for name, entry in explanations["explanations"].items():
        for case in entry["cases"]:
            written = {
                "eligible": case["eligible"],
                "benefit": [plain(amount) for amount in case["benefit"]],
                "first_step": [case["first_step"][0], *map(plain, case["first_step"][1:])],
            }
            if (
                case["when"] == build and case["household"] == row["household"] and case["month"] == row["month"]
                and _applies(case["programs"], row["state"]) and written == here
            ):
                return name, case
    return None


def closing_change_holds(explanations: dict, name: str, case: dict, row: dict, axiom: dict, pe: dict, law: dict, diagnostics: list[dict]) -> tuple[bool, dict]:
    """Does the change give the law's amount at every step?"""
    if any(explanations["changes"][change].get("by_hand") for change in case["closing_change"]):
        held = is_law(axiom, law, "cents_dropped") and is_law(pe, law, "cents_kept")
        return held, {"by_hand": {column: law_column(law, column) for column in ("cents_dropped", "cents_kept")}}
    for run in diagnostics:
        if (run["explanation"], run["state"], run["household"], run["month"], run["changes"]) == (name, row["state"], row["household"], row["month"], case["closing_change"]):
            answer = {key: value for key, value in run.items() if key in ("eligible", "benefit", "steps", "error")}
            return "error" not in run and is_law(run, law, "cents_dropped") and is_law(pe, law, "cents_kept"), answer
    return False, {"error": "the diagnostic run is missing"}


def compare_row(data: dict, facts: dict, key: tuple[str, str, str], build: str, axiom: dict | None, pe: dict | None, diagnostics: list[dict]) -> dict:
    state, household, month = key
    law, explanations = data["households"]["law"][household][month], data["explanations"]
    row: dict[str, Any] = {"state": state, "household": household, "month": month, "scored": law["scored"]}
    row["law"] = {"eligible": law["eligible"], "by_hand": law["by_hand"], **{column: law_column(law, column) for column in ("cents_dropped", "cents_kept")}}
    row["axiom"], row["policyengine"] = axiom, pe
    for side, answer in (("our program", axiom), ("PolicyEngine", pe)):
        if answer is None or "error" in answer:
            return {**row, "status": ERROR, "reason": f"{side} gave no answer: {(answer or {}).get('error', 'the row is missing')}"}
    parts = first_difference(axiom["steps"], pe["steps"])
    row["first_step_that_differs"] = parts
    if problems := differing_facts(data["policyengine_inputs"], facts, row, axiom, pe):
        return {**row, "status": FACTS_DIFFER, "reason": problems}
    if not law["scored"]:
        return {**row, "status": NOT_SCORED, "reason": law["why_not"]}
    ours, theirs = is_law(axiom, law, "cents_dropped"), is_law(pe, law, "cents_kept")
    if (axiom["eligible"], axiom["benefit"]) == (pe["eligible"], pe["benefit"]) and ours and theirs:
        if parts is None:
            return {**row, "status": EQUAL}
        return {**row, "status": SAME_ANSWER, "reason": "each side follows its own rounding rule at every step"}
    found = matching_case(explanations, build, row, axiom, pe, parts)
    if found is None:
        return {**row, "status": UNEXPLAINED, "reason": "no explanation has these answers and this first step"}
    name, case = found
    held, answer = closing_change_holds(explanations, name, case, row, axiom, pe, law, diagnostics)
    row.update(explanation=name, closing_change={"changes": case["closing_change"], "holds": held, "answer": answer})
    if not held:
        return {**row, "status": UNEXPLAINED, "reason": f"{name}'s closing change doesn't give the law's amount at every step"}
    return {**row, "status": EXPLAINED}


def _rows(count: int) -> str:
    return f"{count} row" if count == 1 else f"{count} rows"


def state_verdict(explanations: dict, state: str, program: dict, rows: list[dict]) -> dict:
    """Apart from the check: a State passes only when nothing of ours is open."""
    reasons = []
    for status in (ERROR, UNEXPLAINED, FACTS_DIFFER):
        if count := sum(row["status"] == status for row in rows):
            reasons.append(f"{status}: {_rows(count)}")
    for name, entry in explanations["explanations"].items():
        count = sum(row.get("explanation") == name for row in rows)
        if count and entry["who_is_wrong"] != "the law leaves a choice":
            reasons.append(f"{name} stands in {_rows(count)}: {entry['who_is_wrong']} is wrong")
    for fact, gap in explanations["never_asked"].items():
        if fact in program["facts_the_program_does_not_take"]:
            issue = gap_issue(gap, state)
            if issue is None:
                raise GridError(f"{state}: never_asked needs one issue for {fact}")
            reasons.append(f"{gap['words']} ({issue.split('github.com/TheAxiomFoundation/')[1].replace('/issues/', '#')})")
    if program["typed_results"]:
        reasons.append(f"typed in, not tested: {', '.join(program['typed_results'])}")
    return {"verdict": "not passed" if reasons else "passed", "reasons": reasons}


def categorical_route(rows: list[dict]) -> dict[str, dict[str, int]]:
    """For each State: the scored rows where PolicyEngine let the household in by a
    categorical route. There its federal tests of income and savings don't decide."""
    found: dict[str, dict[str, int]] = {}
    for row in rows:
        answer = row["policyengine"]
        if not row["scored"] or answer is None or "error" in answer:
            continue
        if CATEGORICAL_ROUTE not in answer["also_read"]:
            raise GridError(f"PolicyEngine's {CATEGORICAL_ROUTE} is missing for {row['state']} {row['household']} {row['month']}")
        here = found.setdefault(row["state"], {"scored_rows": 0, "let_in_by_the_route": 0})
        here["scored_rows"] += 1
        here["let_in_by_the_route"] += answer["also_read"][CATEGORICAL_ROUTE] != "0"
    return found


def second_engine_report(axiom: dict) -> dict:
    """The same built programs on the newer engine, apart from the comparison."""
    stamp, rows, again = axiom["stamp"]["second_engine"], axiom["rows"], axiom["second_engine_rows"]
    if not again:
        return stamp
    others = [
        {key: first[key] for key in ("state", "household", "month")}
        | {"first": first.get("error", first.get("benefit")), "second": other.get("error", other.get("benefit"))}
        for first, other in zip(rows, again, strict=True) if first != other
    ]
    refused = sum("error" in other for other in again)
    return {
        **stamp, "rows": len(again), "rows_with_the_same_answer_and_steps": len(again) - len(others),
        "rows_it_did_not_answer": refused, "rows_that_are_not_the_same": others,
    }


def compare(data: dict, axiom: dict, pe: dict, run: dict) -> dict:
    """One results file. The reported answers are the calculators' own."""
    explanations = data["explanations"]
    validate_explanations(explanations)
    validate_facts(data)
    for side, answers in (("our side", axiom), ("PolicyEngine's side", pe)):
        if changed := sorted(name for name, found in file_hashes().items() if answers["files"].get(name) != found):
            raise GridError(f"{side} ran with other files than the ones compared here: {changed}")
    if pe["stamp"].get("lock_sha256") != sha256(GRID / "policyengine.lock"):
        raise GridError("PolicyEngine's side ran with another lock file than the one here")
    facts = without_law(data["households"])
    # The verdicts rest on this list, so our side's file may not shorten it.
    for state in facts["states"]:
        if axiom["programs"][state]["facts_the_program_does_not_take"] != facts_program_does_not_take(data["program_inputs"], facts, state):
            raise GridError(f"{state}: our side's list of the facts that the program never takes isn't the map's")
    known = {(state, household, month) for state in facts["states"] for household in facts["households"] for month in facts["months"]}
    for side, answers in (("our side", axiom), ("PolicyEngine's side", pe)):
        keys = [(row["state"], row["household"], row["month"]) for row in answers["rows"]]
        if len(set(keys)) != len(keys) or set(keys) - known:
            raise GridError(f"{side} has a row twice, or a row that the grid doesn't ask for")
    sides = [{(row["state"], row["household"], row["month"]): row for row in side["rows"]} for side in (axiom, pe)]
    rows = []
    for state in facts["states"]:
        for household in facts["households"]:
            for month in facts["months"]:
                key = (state, household, month)
                answers = [
                    {name: value for name, value in side[key].items() if name not in ("state", "household", "month")} if key in side else None
                    for side in sides
                ]
                rows.append(compare_row(data, facts, key, axiom["programs"][state]["build"], *answers, axiom["diagnostics"]))
    builds: dict[str, list[str]] = {}
    for state, program in axiom["programs"].items():
        builds.setdefault(program["build"], []).append(state)
    used = {name for row in rows if row["status"] == EXPLAINED for name in [(row["explanation"], row["household"], row["month"], row["state"])]}
    lapsed = [
        {"explanation": name, "household": case["household"], "month": case["month"], "state": state}
        for name, entry in explanations["explanations"].items() for case in entry["cases"]
        for state, program in axiom["programs"].items()
        if case["when"] == program["build"] and _applies(case["programs"], state)
        and (name, case["household"], case["month"], state) not in used
    ]
    return {
        "schema": RESULTS_SCHEMA,
        "scope": data["households"]["scope"],
        "stamp": {
            **run, **axiom["stamp"], "policyengine": pe["stamp"], "files": axiom["files"],
            "data_build": "none, written households",
        },
        "builds": dict(sorted(builds.items())),
        "programs": axiom["programs"],
        "counts": counts(rows),
        "counts_by_state": {state: counts([row for row in rows if row["state"] == state]) for state in facts["states"]},
        "counts_by_month": {month: counts([row for row in rows if row["month"] == month]) for month in facts["months"]},
        "state_verdicts": {
            state: state_verdict(explanations, state, program, [row for row in rows if row["state"] == state])
            for state, program in axiom["programs"].items()
        },
        "policyengine_categorical_route": categorical_route(rows),
        "explanations": {name: {key: value for key, value in entry.items() if key != "cases"} for name, entry in explanations["explanations"].items()},
        "closing_changes": explanations["changes"],
        "lapsed_explanations": lapsed,
        "second_engine": second_engine_report(axiom),
        "rows": rows,
    }


def counts(rows: list[dict]) -> dict:
    explained: dict[str, int] = {}
    for row in rows:
        if row["status"] == EXPLAINED:
            explained[row["explanation"]] = explained.get(row["explanation"], 0) + 1
    scored = [row for row in rows if row["scored"]]
    return {
        "scored": len(scored),
        "unscored": len(rows) - len(scored),
        "equal": sum(row["status"] == EQUAL for row in scored),
        "equal_answer_different_steps": sum(row["status"] == SAME_ANSWER for row in scored),
        "explained": dict(sorted(explained.items())),
        "unexplained": sum(row["status"] == UNEXPLAINED for row in rows),
        "facts_not_the_same": sum(row["status"] == FACTS_DIFFER for row in rows),
        "error": sum(row["status"] == ERROR for row in rows),
    }


# --- check --------------------------------------------------------------------

STAMP = (
    "created_utc", "run_url", "axiom_oracles_commit", "axiom_oracles_head", "rulespec_us_commit", "rulespec_us_ref", "axiom_compose_commit",
    "engine_that_compiled.commit", "engine_that_compiled.binary_sha256", "engine_that_compiled.source_status",
    "engine_that_executed.commit", "engine_that_executed.binary_sha256", "engine_that_executed.source_status",
    "axiom_corpus_commit", "corpus_release", "corpus_release_sha256",
    "policyengine.policyengine-us.version", "policyengine.policyengine-us.commit", "policyengine.policyengine-core.version",
    "policyengine.spm-calculator.version", "policyengine.python", "policyengine.lock_sha256",
    "files.households", "files.program_inputs", "files.policyengine_inputs", "files.explanations", "data_build",
)
PROGRAM_STAMP = (
    "file", "file_sha256", "built_program_sha256", "engine_version", "build", "years_joined", "inputs_asked",
    "typed_results", "state_choices", "facts_the_program_does_not_take", "state_utility_amounts",
)


def problems(results: dict, data: dict, both_years: list[str] | None = None) -> list[str]:
    """Everything that makes the run fail. ``both_years`` names the only programs
    that must list both fiscal years; without it each build is taken as it is."""
    found = []
    for path in STAMP:
        value: Any = results["stamp"]
        for part in path.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        if not value:
            found.append(f"the stamp has no {path}")
    for name in ("axiom_oracles_commit", "axiom_oracles_head", "rulespec_us_commit", "axiom_compose_commit"):
        if not FULL_COMMIT.fullmatch(str(results["stamp"].get(name))):
            found.append(f"{name} is not a full commit: {results['stamp'].get(name)}")
    if results["stamp"].get("files") != file_hashes():
        found.append("the results come from other fact or map files than the ones here")
    for state in data["households"]["states"]:
        program = results["programs"].get(state, {})
        found += [f"{state}: the stamp has no {field}" for field in PROGRAM_STAMP if field not in program]
    for name in ("engine_that_compiled", "engine_that_executed"):
        if (results["stamp"].get(name) or {}).get("source_status") != "verified build receipt":
            found.append(f"{name} has no verified receipt")
    facts = data["households"]
    expected_keys = [(state, household, month) for state in facts["states"] for household in facts["households"] for month in facts["months"]]
    keys = [(row["state"], row["household"], row["month"]) for row in results["rows"]]
    if sorted(keys) != sorted(expected_keys):
        found.append(f"{len(keys)} rows, expected {len(expected_keys)}; missing: {sorted(set(expected_keys) - set(keys))}")
    for row in results["rows"]:
        if row["status"] in (ERROR, UNEXPLAINED, FACTS_DIFFER):
            found.append(f"{row['state']} {row['household']} {row['month']}: {row['status']}: {row['reason']}")
    found += [f"{case['explanation']} lapsed for {case['state']} {case['household']} {case['month']}" for case in results["lapsed_explanations"]]
    if both_years is not None and (joined := results["builds"].get("joined", [])) != sorted(both_years):
        found.append(f"programs that list both fiscal years: {joined}, expected {sorted(both_years)}")
    # Each program is held to the table of its own build; one commit can mix them.
    for state in facts["states"]:
        build = results["programs"].get(state, {}).get("build")
        expected = data["explanations"]["expected"].get(build)
        if build not in ("joined", "one_year"):
            found.append(f"{state}: no expected table for the build {build!r}")
            continue
        for own in data["explanations"]["expected"].values():
            if own.get("when") == build and state in own["programs"]:
                expected = {**expected, "explained": own["explained"]}
        counted = counts([row for row in results["rows"] if row["state"] == state])
        found += [f"{state}: {name}: {counted[name]}, expected {number}" for name, number in expected.items() if counted[name] != number]
    return found


# --- files, summary and command line ------------------------------------------


def file_hashes() -> dict[str, str]:
    return {name: sha256(GRID / f"{name}.yaml") for name in FILES}


def write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")


def _short(states: list[str]) -> str:
    return " ".join(state[3:].upper() for state in states)


def engine_roles(stamp: dict) -> str:
    compiled, executed = (stamp[f"engine_that_{role}"]["commit"][:9] for role in ("compiled", "executed"))
    if compiled == executed:
        return f"engine `{compiled}` compiled the programs and executed the scored rows"
    return f"engine `{compiled}` compiled the programs and engine `{executed}` executed the scored rows"


def income_limits_line(route: dict[str, dict[str, int]]) -> str:
    """What an equal row can't show about PolicyEngine, counted from its answers."""
    every = [state for state, count in route.items() if count["let_in_by_the_route"] == count["scored_rows"]]
    some = [state for state, count in route.items() if 0 < count["let_in_by_the_route"] < count["scored_rows"]]
    none = [state for state, count in route.items() if not count["let_in_by_the_route"]]
    parts = [f"on every scored row in {len(every)} of {len(route)} States ({_short(every)})"] if every else []
    parts += [f"on some scored rows in {_short(some)}"] if some else []
    if not parts:
        return "PolicyEngine let no household in by a categorical route, so its federal income limits were used on every scored row"
    line = f"PolicyEngine let the household in by its categorical route {' and '.join(parts)}. Equal rows there don't show that it applies the federal income limits"
    return line + (f". It used them in {_short(none)}" if none else "")


def summary(results: dict) -> str:
    stamp, count = results["stamp"], results["counts"]
    explained = sum(count["explained"].values())
    kinds = {"joined": "both fiscal years", "one_year": "fiscal 2026 only"}
    builds = "; ".join(f"{kinds[build]}: {_short(states)}" for build, states in results["builds"].items())
    lines = [
        "## SNAP programs against PolicyEngine US", "", results["scope"], "",
        f"- rulespec-us `{stamp['rulespec_us_commit']}` ({stamp['rulespec_us_ref']}). Programs that list {builds}",
        f"- PolicyEngine US {stamp['policyengine']['policyengine-us']['version']}; {engine_roles(stamp)}",
        f"- axiom-oracles `{stamp['axiom_oracles_commit']}` was checked out; the head of the branch is `{stamp['axiom_oracles_head']}`",
        f"- {count['scored']} scored rows: {count['equal']} equal, {count['equal_answer_different_steps']} equal answer with different steps, {explained} explained",
        f"- {count['unexplained']} unexplained, {count['facts_not_the_same']} facts not the same, {count['error']} errors; {count['unscored']} rows not scored",
        f"- {income_limits_line(results['policyengine_categorical_route'])}",
        "", "| Household | Month | States | Law | Ours | PolicyEngine | Status |", "|---|---|---|--:|--:|--:|---|",
    ]
    groups: dict[tuple, list[str]] = {}
    for row in results["rows"]:
        law = sorted({row["law"]["cents_dropped"]["allotment"], row["law"]["cents_kept"]["allotment"]}) if row["scored"] else ["open"]
        answers = [(row[side] or {}).get("benefit", "none") for side in ("axiom", "policyengine")]
        status = " ".join(filter(None, [row["status"], row.get("explanation")]))
        groups.setdefault((row["household"], row["month"], " or ".join(law), *answers, status), []).append(row["state"][3:].upper())
    for (household, month, law, ours, theirs, status), states in groups.items():
        lines.append(f"| {household} | {month} | {' '.join(states) if len(states) < 11 else 'all 11'} | {law} | {ours} | {theirs} | {status} |")
    lines += ["", "State verdicts, apart from the check:", ""]
    lines += [f"- {state[3:].upper()}: {verdict['verdict']}. {'; '.join(verdict['reasons'])}" for state, verdict in results["state_verdicts"].items()]
    second = results["second_engine"]
    if "rows" in second:
        lines += ["", f"Engine `{second['commit'][:9]}` only executed the same built programs, apart from the scored rows: {second['rows_with_the_same_answer_and_steps']} of {second['rows']} rows have the same answer and steps, and {second['rows_it_did_not_answer']} got no answer."]
    else:
        lines += ["", f"Second engine: {second.get('status')}"]
    return "\n".join(lines) + "\n"


def command_compare(args: argparse.Namespace) -> int:
    data = load()
    run = {
        "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "run_url": args.run_url,
        # A pull request's jobs check out its merge with main, not its head.
        "axiom_oracles_commit": git(ROOT, "rev-parse", "HEAD"),
        "axiom_oracles_head": args.oracles_head,
    }
    results = compare(data, json.loads(args.axiom.read_text()), json.loads(args.policyengine.read_text()), run)
    write(args.output, results)
    text = summary(results)
    print(text)
    if target := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(target, "a") as stream:
            stream.write(text)
    return 0


def command_check(args: argparse.Namespace) -> int:
    found = problems(json.loads(args.results.read_text()), load(), args.both_years.split() or None)
    for problem in found:
        print(f"FAIL {problem}", file=sys.stderr)
    print("the results are complete and as expected" if not found else f"{len(found)} problems")
    return 1 if found else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    axiom = commands.add_parser("axiom", help="build the programs and run the households")
    axiom.add_argument("--rulespec-root", type=Path, required=True)
    axiom.add_argument("--rulespec-commit", required=True)
    axiom.add_argument("--rulespec-ref", required=True)
    axiom.add_argument("--engine", type=Path, required=True)
    axiom.add_argument("--second-engine", type=Path)
    axiom.add_argument("--output", type=Path, required=True)
    axiom.set_defaults(run=command_axiom)
    pe = commands.add_parser("policyengine", help="run the households in PolicyEngine US")
    pe.add_argument("--output", type=Path, required=True)
    pe.set_defaults(run=command_policyengine)
    joined = commands.add_parser("compare", help="write the results file")
    joined.add_argument("--axiom", type=Path, required=True)
    joined.add_argument("--policyengine", type=Path, required=True)
    joined.add_argument("--run-url", required=True)
    joined.add_argument("--oracles-head", required=True, help="the head commit of the branch; the commit checked out is read here")
    joined.add_argument("--output", type=Path, required=True)
    joined.set_defaults(run=command_compare)
    check = commands.add_parser("check", help="fail unless the results are complete and as expected")
    check.add_argument("results", type=Path)
    check.add_argument("--both-years", default="", help="the only programs that must list both fiscal years, as in 'us-ca us-ny'; empty: not checked")
    check.set_defaults(run=command_check)
    args = parser.parse_args(argv)
    try:
        return args.run(args)
    except GridError as error:
        print(f"STOP {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
