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
from dataclasses import replace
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


def _ambiguous(output: str, *ids: str) -> str:
    return (
        f"requested output `{output}` is an ambiguous name in the compiled Axiom "
        f"program, so request one of these ids: {', '.join(f'`{i}`' for i in ids)}"
    )


def _no_selection(output: str) -> str:
    return f"Axiom candidate selection found no numeric '{output}' result."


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
            results.append(
                {
                    "entity_id": query["entity_id"],
                    "outputs": {
                        output: {
                            "kind": "scalar",
                            "value": {"kind": "integer", "value": values[output]},
                        }
                        for output in query["outputs"]
                    },
                }
            )
        return subprocess.CompletedProcess(
            args, 0, stdout=json.dumps({"results": results}), stderr=""
        )

    return fake_run


def _runner(
    tmp_path,
    program=None,
    requests=None,
    values=VALUES,
    engine_holds=None,
    parameters=(),
    prune=True,
    full_evidence=False,
):
    if program is None:
        program = [{"id": output, "name": output.split("#")[1]} for output in values]
    return AxiomRulesRunner(
        program_path=tmp_path / "program.yaml",
        binary_path=tmp_path / "axiom-rules",
        prune_unsupported_inputs=prune,
        record_all_outputs=full_evidence,
        subprocess_run=_engine(
            program,
            [] if requests is None else requests,
            values,
            engine_holds,
            parameters,
        ),
    )


def _cases(count=2, **metadata):
    return [
        Case(case_id=f"case-{i}", period="2026", metadata=metadata)
        for i in range(count)
    ]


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


def _engine_commands(runner):
    """The engine commands a runner issues, as a list that grows."""
    commands = []
    run = runner._subprocess_run

    def counted(args, **kwargs):
        commands.append(args[1])
        return run(args, **kwargs)

    runner._subprocess_run = counted
    return commands


def test_inference_reuses_verified_program(tmp_path):
    from axiom_oracles.engine_identity import EngineIdentityError

    runner = _runner(tmp_path)
    assert runner.prepare_inferred_outputs((TAX, CREDIT), tmp_path) == {}
    assert runner.run_cases(_cases(1), [TAX, CREDIT])[0].values == VALUES
    runner.compiled_artifact_path.write_text("{}")
    with pytest.raises(EngineIdentityError, match="hash mismatch"):
        runner.run_cases(_cases(1), [TAX])
    with pytest.raises(EngineIdentityError, match="hash mismatch"):
        runner.prepare_inferred_outputs((TAX,), tmp_path)


def test_inference_leaves_unlisted_rules_to_engine(tmp_path):
    runner = _runner(tmp_path, program=[], engine_holds=set(VALUES))
    assert runner.prepare_inferred_outputs((TAX,), tmp_path) == {}
    assert runner.run_cases(_cases(1), [TAX])[0].values == {TAX: 100}


@pytest.mark.parametrize("selection", ["inferred", "cli", "suite", "none-held"])
def test_compare_program_outputs(tmp_path, monkeypatch, selection):
    from click.testing import CliRunner

    import axiom_oracles.cli as cli

    pilot = "ca_pit_pilot_income_tax_liability"
    mappings = cli.comparable_mappings("axiom", "policyengine", categories={"tax"})
    omitted = {
        m.concept_id: {t: _error(t)}
        for m in mappings
        for t in [m.target_for_engine("axiom")]
        if m.concept_id != Concepts.FEDERAL_INCOME_TAX
    }
    missing = next(key for key, targets in omitted.items() if list(targets) == [pilot])
    cases = _cases()
    if selection == "suite":
        cases = [replace(case, outputs=(missing,)) for case in cases]
    monkeypatch.setattr(cli, "_load_population_cases", lambda **kwargs: cases)
    values = VALUES if selection == "none-held" else {"income_tax": 100}
    runner = _runner(tmp_path, program=[{"name": k} for k in values], values=values)
    commands = _engine_commands(runner)
    seen = []

    class Peer:
        def run_cases(self, batch, variables):
            seen.append((variables, batch[0].outputs))
            return [
                EngineResult("policyengine", c.case_id, {"income_tax": 200})
                for c in batch
            ]

    monkeypatch.setattr(
        cli, "_build_runner",
        lambda engine, *args, **kwargs: runner if engine == "axiom" else Peer(),
    )
    output = tmp_path / "report.json"
    args = [
        "compare", "policyengine", "axiom", "--category", "tax",
        "--axiom-program", __file__, "--comparison-batch-size", "1",
        "--output", str(output),
    ]
    if selection == "cli":
        args.extend(["--concept", missing])
    run = CliRunner().invoke(cli.cli, args)
    if selection == "none-held":
        assert run.exit_code == 1 and "No comparable" in run.output, run.output
        assert pilot in run.output and not output.exists() and not seen
        return
    assert run.exit_code == 0, (run.output, run.exception)
    report = json.loads(output.read_text())
    if selection in ("cli", "suite"):
        assert _error(pilot) in json.dumps(report["errors"])
        assert "omitted_axiom_outputs" not in report
        return
    assert not report["errors"]
    assert report["summary"]["comparison_count"] == 2
    assert report["summary"]["mismatch_count"] == 2
    assert report["omitted_axiom_outputs"] == omitted
    assert f"Omitted {len(omitted)}" in run.output and pilot in run.output
    held = Concepts.FEDERAL_INCOME_TAX
    assert seen == [([held], (held,))] * 2
    assert len(commands) == 3


def _compare_tax(tmp_path, monkeypatch, runner):
    from click.testing import CliRunner

    import axiom_oracles.cli as cli

    class Peer:
        def run_cases(self, batch, variables):
            return [
                EngineResult("policyengine", c.case_id, {"income_tax": 100})
                for c in batch
            ]

    monkeypatch.setattr(cli, "_load_population_cases", lambda **kwargs: _cases())
    monkeypatch.setattr(
        cli,
        "_build_runner",
        lambda engine, *args, **kwargs: runner if engine == "axiom" else Peer(),
    )
    output = tmp_path / "report.json"
    run = CliRunner().invoke(
        cli.cli,
        [
            "compare",
            "policyengine",
            "axiom",
            "--category",
            "tax",
            "--axiom-program",
            __file__,
            "--output",
            str(output),
        ],
    )
    return run, output


@pytest.mark.parametrize("fault", ["unresolved import", "no program"])
def test_a_program_that_cannot_compile_ends_in_a_plain_error(
    tmp_path, monkeypatch, fault
):
    runner = _runner(tmp_path)
    if fault == "no program":
        runner.program_path = None
        message = "Axiom comparisons require --axiom-program"
    else:
        message = "unresolved import us:statutes/26/1"
        runner._subprocess_run = lambda args, **kwargs: subprocess.CompletedProcess(
            args, 1, stdout="", stderr=message
        )
    run, output = _compare_tax(tmp_path, monkeypatch, runner)
    assert run.exit_code == 1 and isinstance(run.exception, SystemExit)
    assert f"Error: {message}" in run.output
    assert not output.exists()


@pytest.mark.parametrize("held", ["twice", "as a parameter"])
def test_a_left_out_output_keeps_its_reason(tmp_path, monkeypatch, held):
    """A name the program holds, but not as one derived rule, isn't missing."""
    pilot = "ca_pit_pilot_income_tax_liability"
    ids = [f"us-ca:pilot/{part}#{pilot}" for part in ("a", "b")]
    program = [{"name": "income_tax"}]
    if held == "twice":
        parameters = ()
        program += [{"id": identifier, "name": pilot} for identifier in ids]
        reason = _ambiguous(pilot, *ids)
    else:
        parameters = [{"id": ids[0], "name": pilot}]
        reason = (
            f"the compiled Axiom program holds requested output `{pilot}` only "
            f"under its id, so request `{ids[0]}`"
        )
    runner = _runner(
        tmp_path, program=program, parameters=parameters, values={"income_tax": 100}
    )
    run, output = _compare_tax(tmp_path, monkeypatch, runner)
    assert run.exit_code == 0, (run.output, run.exception)
    omitted = json.loads(output.read_text())["omitted_axiom_outputs"]
    assert {pilot: reason} in omitted.values()
    assert reason in run.output and _error(pilot) not in run.output


DECLARED = [(TAX,), (CREDIT,), (TAX, CREDIT), (TAX, ABSENT), (ABSENT,), ()]


@settings(max_examples=50, deadline=None, derandomize=True)
@given(
    declared=st.lists(st.sampled_from(DECLARED), min_size=1, max_size=6),
    prune=st.booleans(),
    full_evidence=st.booleans(),
)
@example(declared=[(TAX,), (CREDIT,)], prune=True, full_evidence=False)
@example(declared=[(TAX,), (CREDIT,), (TAX,)], prune=True, full_evidence=True)
@example(declared=[(), (TAX,)], prune=False, full_evidence=False)
@example(declared=[(TAX,), (TAX,)], prune=False, full_evidence=True)
def test_each_case_gets_the_outputs_it_declares(
    tmp_path_factory, declared, prune, full_evidence
):
    """Without variables, no case is answered with another case's outputs."""
    cases = [
        Case(case_id=f"case-{index}", period="2026", outputs=outputs)
        for index, outputs in enumerate(declared)
    ]
    runner = _runner(
        tmp_path_factory.mktemp("declared"), prune=prune, full_evidence=full_evidence
    )
    commands = _engine_commands(runner)

    results = runner.run_cases(cases)

    assert [
        (result.household_id, result.values, result.errors) for result in results
    ] == [
        (
            case.case_id,
            {output: VALUES[output] for output in case.outputs if output in VALUES},
            tuple(_error(output) for output in case.outputs if output == ABSENT),
        )
        for case in cases
    ]
    # One compile, then one run for each set of outputs the engine can answer.
    answerable = {outputs for outputs in declared if set(outputs) & set(VALUES)}
    assert len(commands) == 1 + len(answerable)
    assert commands.count("run-compiled") == len(answerable)


def test_explicit_variables_replace_every_declaration(tmp_path):
    cases = [
        Case(case_id=output, period="2026", outputs=(output,)) for output in VALUES
    ]
    runner = _runner(tmp_path)
    commands = _engine_commands(runner)

    results = runner.run_cases(cases, [CREDIT])

    assert [result.values for result in results] == [{CREDIT: 7}] * 2
    assert commands.count("run-compiled") == 1


@BOTH_RUNS
@pytest.mark.parametrize(
    # The concept map does not know the first, and gives the second no Axiom target.
    "missing",
    [ABSENT, "us:tax/federal-income-tax#agi"],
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
        tmp_path,
        program,
        values=values,
        parameters=parameters,
        prune=prune,
        engine_holds={TAX},
    ).run_cases(_cases(1), [rate])

    assert (answered.values, answered.errors) == (values, ())
    assert (refused.values, refused.errors) == (
        {},
        (f"unknown derived output: {rate}",),
    )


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
        assert {name: result.values.get(name) for name in names} == dict.fromkeys(
            names, 5
        )
        assert result.errors == ()


def test_every_name_for_one_bare_rule_reaches_each_summed_component(tmp_path):
    names = ["us:a#tax", "us:b#tax"]
    aggregation = {"strategy": "sum", "entity_ids": ["head", "spouse"]}
    case = _cases(1, axiom_result_aggregation=aggregation)

    [result] = _runner(tmp_path, [{"name": "tax"}], values={"tax": 5}).run_cases(
        case, names
    )

    assert {name: result.values[name] for name in names} == dict.fromkeys(names, 10)
    components = result.raw["aggregation"]["components"]
    assert [c["entity_id"] for c in components] == ["head", "spouse"]
    for component in components:
        assert {name: component["values"].get(name) for name in names} == dict.fromkeys(
            names, 5
        )


TWO_TAXES = [{"id": "us:a#tax", "name": "tax"}, {"id": "us:b#tax", "name": "tax"}]


@BOTH_RUNS
@pytest.mark.parametrize(
    "requested", [["tax"], ["us:a#tax", "tax"], ["tax", "us:a#tax"]]
)
def test_an_ambiguous_bare_name_gets_its_own_error(tmp_path, prune, requested):
    """Two modules define it, so saying that none does would be false. The
    engine refuses the name, so it must not take the other output with it."""
    requests = []
    [result] = _runner(
        tmp_path, TWO_TAXES, requests, {"us:a#tax": 1, "us:b#tax": 2}, prune=prune
    ).run_cases(_cases(1), requested)

    assert result.values == ({"us:a#tax": 1} if len(requested) > 1 else {})
    assert result.errors == (_ambiguous("tax", "us:a#tax", "us:b#tax"),)
    assert len(requests) == len(requested) - 1


@BOTH_RUNS
def test_an_exact_parameter_id_is_not_an_alias(tmp_path, prune):
    """A bare rule of the same name is a different output."""
    values = {"us:a#rate": 9, "rate": 1}
    parameters = [{"id": "us:a#rate", "name": "rate"}]

    for requested in (
        ["us:a#rate"],
        ["rate"],
        ["us:a#rate", "rate"],
        ["rate", "us:a#rate"],
    ):
        [result] = _runner(
            tmp_path,
            [{"name": "rate"}],
            values=values,
            parameters=parameters,
            prune=prune,
        ).run_cases(_cases(1), requested)
        assert (result.values, result.errors) == ({o: values[o] for o in requested}, ())


@BOTH_RUNS
def test_a_bare_name_that_is_an_exact_id_is_not_an_alias(tmp_path, prune):
    program = [{"id": "x", "name": "y"}, {"id": "us:b#x", "name": "x"}]

    [result] = _runner(
        tmp_path, program, values={"x": 3, "us:b#x": 4}, prune=prune
    ).run_cases(_cases(1), ["x"])

    assert (result.values, result.errors) == ({"x": 3}, ())


@BOTH_RUNS
def test_a_bare_parameter_answers_its_name_before_a_qualified_rule(tmp_path, prune):
    """The engine reads a bare name as a rule or a parameter without an id, and
    never as the name of a rule that has one."""
    [result] = _runner(
        tmp_path,
        [{"id": "us:a#rate", "name": "rate"}],
        values={"us:a#rate": 1, "rate": 9},
        parameters=[{"name": "rate"}],
        prune=prune,
    ).run_cases(_cases(1), ["rate", "us:a#rate"])

    assert (result.values, result.errors) == ({"rate": 9, "us:a#rate": 1}, ())


@BOTH_RUNS
def test_a_bare_name_the_engine_reads_only_by_id_names_the_ids(tmp_path, prune):
    """A module defines each of them, so "no module defines it" would be false."""
    program = [{"id": TAX, "name": "tax"}, {"id": "us:a#rate", "name": "rate"}]
    parameters = [
        {"id": "us:b#rate", "name": "rate"},
        {"id": "us:b#base", "name": "base"},
    ]

    [result] = _runner(
        tmp_path, program, values={TAX: 100}, parameters=parameters, prune=prune
    ).run_cases(_cases(1), ["rate", TAX, "base"])

    assert result.values == {TAX: 100}
    assert result.errors == (
        _ambiguous("rate", "us:a#rate", "us:b#rate"),
        "the compiled Axiom program holds requested output `base` only under its id, "
        "so request `us:b#base`",
    )


def test_a_same_named_output_of_another_module_is_missing(tmp_path):
    other = "us:statutes/26/9#tax"

    [result] = _runner(tmp_path).run_cases(_cases(1), [TAX, other])

    assert result.values == {TAX: 100}
    assert result.errors == (_error(other),)


TWO_CREDITS = [
    {"id": TAX, "name": "tax"},
    {"id": "us:a#credit", "name": "credit"},
    {"id": "us:b#credit", "name": "credit"},
]
LOST_SELECTIONS = pytest.mark.parametrize(
    ("selection", "reason"),
    [
        (ABSENT, _error(ABSENT)),
        ("credit", _ambiguous("credit", "us:a#credit", "us:b#credit")),
    ],
    ids=["absent", "ambiguous"],
)


@BOTH_RUNS
@LOST_SELECTIONS
def test_a_selection_output_the_program_lacks_is_not_the_callers_error(
    tmp_path, prune, selection, reason
):
    metadata = {"axiom_result_selection": {"strategy": "min", "output": selection}}

    [result] = _runner(tmp_path, TWO_CREDITS, values={TAX: 100}, prune=prune).run_cases(
        _cases(1, **metadata), [TAX]
    )

    assert result.values == {TAX: 100}
    assert result.errors == ()


@BOTH_RUNS
@LOST_SELECTIONS
def test_candidates_without_their_selection_output_give_no_value(
    tmp_path, prune, selection, reason
):
    """Nothing chose between them, so neither is the answer."""
    metadata = {
        "axiom_input_record_overlays": [[], []],
        "axiom_result_selection": {"strategy": "min", "output": selection},
    }

    [result] = _runner(tmp_path, TWO_CREDITS, values={TAX: 100}, prune=prune).run_cases(
        _cases(1, **metadata), [TAX]
    )

    assert result.values == {}
    assert result.errors == (_no_selection(selection), reason)
    assert [c["values"] for c in result.raw["response"]] == [{TAX: 100}] * 2


@BOTH_RUNS
def test_one_case_without_its_selection_output_does_not_cost_the_others(
    tmp_path, prune
):
    selection = {"axiom_result_selection": {"strategy": "min", "output": ABSENT}}
    cases = [
        *_cases(1, axiom_input_record_overlays=[[], []], **selection),
        replace(_cases(1, **selection)[0], case_id="one-candidate"),
        replace(_cases(1)[0], case_id="plain"),
    ]

    results = _runner(tmp_path, prune=prune).run_cases(cases, [TAX])

    assert [r.values for r in results] == [{}, {TAX: 100}, {TAX: 100}]
    assert [r.errors for r in results] == [
        (_no_selection(ABSENT), _error(ABSENT)),
        (),
        (),
    ]


@BOTH_RUNS
def test_a_lost_selection_output_is_the_error_of_its_own_case_only(tmp_path, prune):
    """Both cases have candidates, and only the first can't choose."""
    cases = [
        replace(
            _cases(
                1,
                axiom_input_record_overlays=[[], []],
                axiom_result_selection={"strategy": "min", "output": selection},
            )[0],
            case_id=selection,
        )
        for selection in (ABSENT, CREDIT)
    ]

    results = _runner(tmp_path, prune=prune).run_cases(cases, [TAX])

    assert [r.values.get(TAX) for r in results] == [None, 100]
    assert [r.errors for r in results] == [
        (_no_selection(ABSENT), _error(ABSENT)),
        (),
    ]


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


# Two names under two modules, and once without an id, as a rule or a parameter.
RULES = [
    {**({"id": f"{module}#{name}"} if module else {}), "name": name}
    for module in (None, "us:a", "us:b")
    for name in ("tax", "rate")
]
REQUESTS = [
    "tax",
    "rate",
    *(f"us:{m}#{n}" for m in "abc" for n in ("tax", "rate")),
    ABSENT,
]


def _answer(program, parameters, output):
    """The value a request should get, or None: exact ids, then one clear name.

    A rule's value is its place in RULES, and a parameter's is 10 more.
    """
    by_id = {
        rule.get("id", rule["name"]): base + RULES.index(rule)
        for base, rules in ((10, parameters), (0, program))
        for rule in rules
    }
    if output in by_id:
        return by_id[output]
    name = output.split("#")[-1]
    if output != name:
        return by_id[name] if {"name": name} in program else None
    namesakes = [rule for rule in (*program, *parameters) if rule["name"] == name]
    return (
        by_id[namesakes[0]["id"]]
        if len(namesakes) == 1 and namesakes[0] in program
        else None
    )


def _some(rules):
    return st.lists(st.sampled_from(rules), unique_by=RULES.index, max_size=4)


@settings(max_examples=300, deadline=None, derandomize=True)
@given(
    program=_some(RULES),
    parameters=_some(RULES),
    requested=st.lists(st.sampled_from(REQUESTS), min_size=1, max_size=6),
    selection=st.none() | st.sampled_from(REQUESTS),
    candidates=st.integers(0, 2),
    prune=st.booleans(),
)
@example([RULES[2]], [], [ABSENT, ABSENT], None, 0, True)
@example([RULES[2]], [], ["us:a#tax"], ABSENT, 0, False)
@example([RULES[2]], [], ["us:a#tax"], ABSENT, 2, False)
@example([RULES[2]], [], ["us:a#tax", ABSENT], ABSENT, 2, False)
@example([RULES[2], RULES[4]], [], ["us:a#tax", "tax"], "tax", 0, False)
@example([RULES[1]], [RULES[3]], ["us:a#rate", "rate"], "rate", 2, True)
def test_every_requested_output_has_its_value_or_its_error(
    tmp_path_factory, program, parameters, requested, selection, candidates, prune
):
    """For any program, request, selection output and number of candidates."""
    assume(program or parameters)
    metadata = {}
    if selection:
        metadata["axiom_result_selection"] = {"strategy": "min", "output": selection}
        metadata["axiom_input_record_overlays"] = [[]] * candidates
    held = [rule.get("id", rule["name"]) for rule in (*program, *parameters)]

    results = _runner(
        tmp_path_factory.mktemp("missing"),
        program,
        parameters=parameters,
        prune=prune,
        values={output: _answer(program, parameters, output) for output in held},
    ).run_cases(_cases(2, **metadata), requested)

    answers = {output: _answer(program, parameters, output) for output in requested}
    lacking = [output for output, answer in answers.items() if answer is None]
    unselected = bool(selection and candidates) and (
        _answer(program, parameters, selection) is None
    )
    for result in results:
        assert len(set(result.errors)) == len(result.errors)
        if unselected:
            assert not result.values.keys() & answers.keys()
            assert any(f"`{selection}`" in error for error in result.errors)
            continue
        assert {o: result.values.get(o) for o in requested} == answers
        assert len(result.errors) == len(lacking)
        for output, error in zip(lacking, result.errors):
            assert f"requested output `{output}`" in error


def test_a_comparison_reports_the_missing_output_as_an_engine_error(tmp_path):
    cases = _cases(1)
    mappings = [
        ProgramMapping(
            standard=name,
            description=name,
            category="tax",
            comparison="amount",
            targets={"axiom": output, "policyengine": name},
        )
        for name, output in (("tax", TAX), ("absent", ABSENT))
    ]
    left = _runner(tmp_path).run_cases(cases, [TAX, ABSENT])
    right = [EngineResult("policyengine", "case-0", {"tax": 100, "absent": 9})]

    report = build_comparison_report(
        suite_name="missing",
        population="synthetic",
        locales=set(),
        scope=None,
        cases=cases,
        mappings=mappings,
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
        f"{runner.generated_program_target}#{rule['name']}"
        for rule in runner.program_rules
    }
    concepts = [
        mapping.concept_id
        for mapping in load_program_mappings()
        if mapping.concept_id.startswith("us:tax/")
    ]
    return {
        target
        for target in engine_targets_for_concepts(concepts, "axiom")
        if target.split("#")[0] not in runner.program_imports
        and target not in generated
    }


def _tax_runner(tmp_path):
    return _build_runner(
        "axiom",
        "api",
        None,
        None,
        (Concepts.FEDERAL_INCOME_TAX,),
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
