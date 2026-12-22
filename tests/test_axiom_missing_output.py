"""A requested output the compiled Axiom program lacks is an error (#750).

The engine rejects a whole request over one unknown output, so the runner takes
such an output out of the query. For a generated program it used to do that
without a word: no value and no error, so a comparison lost the pair's reason.
These tests use a fake engine that rejects unknown outputs the way the real one
does.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from hypothesis import assume, example, given, settings
from hypothesis import strategies as st

from axiom_oracles.adapters.axiom.runner import AxiomRulesRunner
from axiom_oracles.cli import _build_runner
from axiom_oracles.comparison.comparator import Comparator
from axiom_oracles.comparison.mappings import (
    ProgramMapping,
    engine_targets_for_concepts,
    load_program_mappings,
)
from axiom_oracles.comparison.report import build_comparison_report
from axiom_oracles.core.case import Case, Concepts
from axiom_oracles.core.results import EngineResult

TAX = "us:statutes/26/1#tax"
CREDIT = "us:statutes/26/2#credit"
ABSENT = "us:statutes/26/3#absent"
VALUES = {TAX: 100, CREDIT: 7}


def _error(output: str) -> str:
    return (
        f"the compiled Axiom program does not hold requested output `{output}`, "
        "so no module it imports defines it"
    )


def _engine(program, requests, values, held=None, parameters=()):
    """A fake CLI: ``program`` is the artifact's derived rules."""

    if held is None:
        held = {rule.get("id") or rule["name"] for rule in (*program, *parameters)}

    def fake_run(args, **kwargs):
        if args[1] in ("compile", "compile-composed"):
            Path(args[args.index("--output") + 1]).write_text(
                json.dumps(
                    {"program": {"derived": program, "parameters": list(parameters)}}
                )
            )
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
        request = json.loads(kwargs["input"])
        requests.append(request)
        results = []
        for query in request["queries"]:
            for output in query["outputs"]:
                if output not in held:
                    return subprocess.CompletedProcess(
                        args, 1, stdout="", stderr=f"unknown derived output: {output}\n"
                    )
            results.append({
                "entity_id": query["entity_id"],
                "outputs": {
                    output: {
                        "kind": "scalar",
                        "value": {"kind": "integer", "value": values[output]},
                    }
                    for output in query["outputs"]
                },
            })
        return subprocess.CompletedProcess(
            args, 0, stdout=json.dumps({"results": results}), stderr=""
        )

    return fake_run


def _runner(
    tmp_path, program=None, requests=None, values=VALUES, engine_holds=None,
    parameters=(), prune=True,
):
    if program is None:
        program = [{"id": output, "name": output.split("#")[1]} for output in values]
    return AxiomRulesRunner(
        program_path=tmp_path / "program.yaml",
        binary_path=tmp_path / "axiom-rules",
        prune_unsupported_inputs=prune,
        subprocess_run=_engine(
            program, [] if requests is None else requests, values, engine_holds,
            parameters,
        ),
    )


def _cases(count=2, **metadata):
    return [Case(case_id=f"case-{i}", period="2026", metadata=metadata) for i in range(count)]


# A generated program runs pruned; one the caller supplies does not.
BOTH_RUNS = pytest.mark.parametrize("prune", [True, False], ids=["pruned", "supplied"])


@BOTH_RUNS
def test_a_missing_output_is_an_error_on_every_result(tmp_path, prune):
    requests = []
    results = _runner(tmp_path, requests=requests, prune=prune).run_cases(
        _cases(), [ABSENT]
    )

    assert [r.household_id for r in results] == ["case-0", "case-1"]
    assert [r.errors for r in results] == [(_error(ABSENT),)] * 2
    assert [r.values for r in results] == [{}, {}]
    assert requests == []


@BOTH_RUNS
@pytest.mark.parametrize("requested", [[TAX, ABSENT], [ABSENT, TAX]])
def test_a_missing_output_leaves_the_other_output_computed(tmp_path, requested, prune):
    results = _runner(tmp_path, prune=prune).run_cases(_cases(), requested)

    assert [r.values for r in results] == [{TAX: 100}] * 2
    assert [r.errors for r in results] == [(_error(ABSENT),)] * 2


def test_outputs_come_from_the_cases_when_no_variables_are_passed(tmp_path):
    case = Case(case_id="case", period="2026", outputs=(TAX, ABSENT))

    [result] = _runner(tmp_path).run_cases([case])

    assert result.values == {TAX: 100}
    assert result.errors == (_error(ABSENT),)


@BOTH_RUNS
@pytest.mark.parametrize(
    # The concept map does not know the first, and gives the second no Axiom target.
    "missing", [ABSENT, "us:tax/federal-income-tax#agi"]
)
def test_a_missing_output_beside_a_mapped_concept_is_not_lost(tmp_path, missing, prune):
    target = "us:statutes/26/6401#income_tax"

    [result] = _runner(tmp_path, values={target: 400}, prune=prune).run_cases(
        _cases(1), [Concepts.FEDERAL_INCOME_TAX, missing]
    )

    assert result.values == {target: 400}
    assert result.errors == (_error(missing),)


@BOTH_RUNS
def test_a_requested_parameter_goes_to_the_engine(tmp_path, prune):
    """Newer engines answer a parameter, by id or by the name of one without an
    id. The program holds it, so the runner leaves the answer to the engine."""
    rate = "us:statutes/26/5#rate"
    parameters = [{"id": rate, "name": "rate"}, {"name": "threshold"}]
    program = [{"id": TAX, "name": "tax"}]
    values = {TAX: 100, rate: 3, "threshold": 9}

    [answered] = _runner(
        tmp_path, program, values=values, parameters=parameters, prune=prune
    ).run_cases(_cases(1), list(values))
    [refused] = _runner(
        tmp_path, program, values=values, parameters=parameters, prune=prune,
        engine_holds={TAX},
    ).run_cases(_cases(1), [rate])

    assert (answered.values, answered.errors) == (values, ())
    assert (refused.values, refused.errors) == ({}, (f"unknown derived output: {rate}",))


@BOTH_RUNS
@pytest.mark.parametrize("program", [[], ["not a rule"]])
def test_a_program_that_lists_no_rules_leaves_the_judgement_to_the_engine(
    tmp_path, prune, program
):
    [result] = _runner(
        tmp_path, program, engine_holds=set(), parameters=program, prune=prune
    ).run_cases(_cases(1), [TAX])

    assert result.values == {}
    assert result.errors == (f"unknown derived output: {TAX}",)


@pytest.mark.parametrize(
    ("rule", "requested", "queried"),
    [
        # A qualified request, and an originless program's bare rule.
        ({"name": "benefit"}, "us:tax/oracle-bridge#benefit", "benefit"),
        # A bare request, and a rule compiled under its source module.
        (
            {"id": "us:statutes/26/4#benefit", "name": "benefit"},
            "benefit",
            "us:statutes/26/4#benefit",
        ),
    ],
)
def test_an_output_an_alias_resolves_is_not_missing(tmp_path, rule, requested, queried):
    requests = []
    runner = _runner(tmp_path, [rule], requests, {queried: 5})

    [result] = runner.run_cases(_cases(1), [requested, ABSENT])

    assert result.values[requested] == 5
    assert result.errors == (_error(ABSENT),)
    assert requests[0]["queries"][0]["outputs"] == [queried]


@pytest.mark.parametrize("names", [["us:a#tax", "us:b#tax"], ["us:a#tax", "tax"]])
def test_every_name_for_one_bare_rule_gets_its_value(tmp_path, names):
    """Each name resolves alone, so asking for both must not lose the first."""
    runner = _runner(tmp_path, [{"name": "tax"}], values={"tax": 5})

    for requested in (names, names[::-1]):
        [result] = runner.run_cases(_cases(1), requested)
        assert {name: result.values.get(name) for name in names} == dict.fromkeys(names, 5)
        assert result.errors == ()


def test_every_name_for_one_bare_rule_reaches_each_summed_component(tmp_path):
    names = ["us:a#tax", "us:b#tax"]
    aggregation = {"strategy": "sum", "entity_ids": ["head", "spouse"]}
    case = _cases(1, axiom_result_aggregation=aggregation)

    [result] = _runner(tmp_path, [{"name": "tax"}], values={"tax": 5}).run_cases(case, names)

    assert {name: result.values[name] for name in names} == dict.fromkeys(names, 10)
    components = result.raw["aggregation"]["components"]
    assert [c["entity_id"] for c in components] == ["head", "spouse"]
    for component in components:
        assert {name: component["values"].get(name) for name in names} == dict.fromkeys(names, 5)


@BOTH_RUNS
def test_an_ambiguous_bare_name_is_the_engines_to_refuse(tmp_path, prune):
    """Two modules define it, so saying that none does would be false."""
    program = [{"id": "us:a#tax", "name": "tax"}, {"id": "us:b#tax", "name": "tax"}]

    [result] = _runner(tmp_path, program, values={}, prune=prune).run_cases(
        _cases(1), ["tax"]
    )

    assert (result.values, result.errors) == ({}, ("unknown derived output: tax",))


def test_a_same_named_output_of_another_module_is_missing(tmp_path):
    other = "us:statutes/26/9#tax"

    [result] = _runner(tmp_path).run_cases(_cases(1), [TAX, other])

    assert result.values == {TAX: 100}
    assert result.errors == (_error(other),)


def test_a_selection_output_the_program_lacks_is_not_the_callers_error(tmp_path):
    selection = {"strategy": "min", "output": ABSENT}

    [result] = _runner(tmp_path).run_cases(
        _cases(1, axiom_result_selection=selection), [TAX]
    )

    assert result.values == {TAX: 100}
    assert result.errors == ()


def test_a_missing_output_does_not_cost_the_selected_candidate(tmp_path):
    """Selection skips a candidate that carries an error, so the runner adds
    this one after it has chosen."""
    metadata = {
        "axiom_input_record_overlays": [[], []],
        "axiom_result_selection": {"strategy": "min", "output": CREDIT},
    }

    [result] = _runner(tmp_path).run_cases(_cases(1, **metadata), [TAX, ABSENT])

    assert result.values[TAX] == 100
    assert result.raw["selected_candidate"] == 0
    assert result.errors == (_error(ABSENT),)


def test_an_aggregated_output_the_caller_did_not_ask_for_is_not_an_error(tmp_path):
    aggregation = {
        "strategy": "sum",
        "entity_ids_by_output": {TAX: ["head", "spouse"], ABSENT: ["head", "spouse"]},
    }
    case = _cases(1, axiom_result_aggregation=aggregation)

    [clean] = _runner(tmp_path).run_cases(case, [TAX])
    [short] = _runner(tmp_path).run_cases(case, [TAX, ABSENT])

    assert (clean.values, clean.errors) == ({TAX: 200}, ())
    assert (short.values, short.errors) == ({TAX: 200}, (_error(ABSENT),))


def test_an_engine_failure_keeps_its_own_error_first(tmp_path):
    # The program lists TAX and the engine still refuses it.
    program = [{"id": TAX, "name": "tax"}, {"id": CREDIT, "name": "credit"}]
    runner = _runner(tmp_path, program, engine_holds={CREDIT})

    [result] = runner.run_cases(_cases(1), [TAX, ABSENT])

    assert result.values == {}
    assert result.errors == (f"unknown derived output: {TAX}", _error(ABSENT))


OUTPUTS = (*VALUES, ABSENT, "us:statutes/26/9#tax", "us:statutes/26/9#credit")


@settings(max_examples=100, deadline=None, derandomize=True)
@given(
    program=st.sets(st.sampled_from(OUTPUTS), min_size=1),
    requested=st.lists(st.sampled_from(OUTPUTS), min_size=1, max_size=8),
    selection=st.none() | st.sampled_from(OUTPUTS),
    prune=st.booleans(),
)
@example(program={TAX}, requested=[ABSENT, ABSENT], selection=None, prune=True)
@example(program={TAX}, requested=[TAX], selection=ABSENT, prune=True)
@example(program={TAX}, requested=[TAX, ABSENT], selection=TAX, prune=False)
def test_every_requested_output_has_a_value_or_an_error(
    tmp_path_factory, program, requested, selection, prune
):
    # Only a pruned run filters the runner's own selection output.
    assume(prune or selection is None or selection in program)
    values = {output: index for index, output in enumerate(sorted(program))}
    metadata = {}
    if selection:
        metadata["axiom_result_selection"] = {"strategy": "min", "output": selection}

    results = _runner(
        tmp_path_factory.mktemp("missing"), values=values, prune=prune
    ).run_cases(_cases(2, **metadata), requested)

    for result in results:
        lacking = [o for o in dict.fromkeys(requested) if o not in program]
        assert result.errors == tuple(map(_error, lacking))
        for output in requested:
            assert (output in result.values) is (output in program)


def test_a_comparison_reports_the_missing_output_as_an_engine_error(tmp_path):
    cases = _cases(1)
    mappings = [
        ProgramMapping(
            standard=name, description=name, category="tax", comparison="amount",
            targets={"axiom": output, "policyengine": name},
        )
        for name, output in (("tax", TAX), ("absent", ABSENT))
    ]
    left = _runner(tmp_path).run_cases(cases, [TAX, ABSENT])
    right = [EngineResult("policyengine", "case-0", {"tax": 100, "absent": 9})]

    report = build_comparison_report(
        suite_name="missing", population="synthetic", locales=set(), scope=None,
        cases=cases, mappings=mappings,
        comparisons=Comparator(mappings).compare(left, right),
    )

    assert report["summary"]["error_count"] == 1
    [error] = report["errors"]
    assert (error["engine"], error["error"]) == ("axiom", _error(ABSENT))
    kinds = {row["concept"]: row["kind"] for row in report["mismatches"]}
    assert kinds["absent"] == "engine_error"


def _tax_targets_without_an_import(runner):
    """Axiom targets of ``us:tax/*`` concepts the composed program cannot hold.

    A target is held when the program imports its module, or when it names one
    of the program's own generated rules. A target reached only through another
    module's imports counts as uncovered: this repo has no RuleSpec checkout to
    walk, so the import list has to name the module.
    """
    generated = {
        f"{runner.generated_program_target}#{rule['name']}" for rule in runner.program_rules
    }
    concepts = [
        mapping.concept_id
        for mapping in load_program_mappings()
        if mapping.concept_id.startswith("us:tax/")
    ]
    return {
        target
        for target in engine_targets_for_concepts(concepts, "axiom")
        if target.split("#")[0] not in runner.program_imports and target not in generated
    }


def _tax_runner(tmp_path):
    return _build_runner(
        "axiom", "api", None, None, (Concepts.FEDERAL_INCOME_TAX,),
        axiom_engine_binary=tmp_path / "axiom-rules-engine",
    )


def test_the_tax_program_imports_every_tax_target(tmp_path):
    assert _tax_targets_without_an_import(_tax_runner(tmp_path)) == set()


def test_the_import_check_notices_a_removed_import(tmp_path):
    """Removing any import that a target names must fail the check above."""
    runner = _tax_runner(tmp_path)
    every_import = runner.program_imports
    noticed = set()
    for removed in every_import:
        runner.program_imports = tuple(i for i in every_import if i != removed)
        if _tax_targets_without_an_import(runner):
            noticed.add(removed)

    assert {
        "us:statutes/26/6401",
        "us:statutes/26/3101/a",
        "us:statutes/26/3111/a",
        "us:statutes/26/3111/b",
    } <= noticed
