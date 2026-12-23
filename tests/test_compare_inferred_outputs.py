"""``compare`` asks the Axiom program about outputs nobody named (#760).

When neither ``--concept`` nor the suite names an output, ``compare`` takes every
concept both engines map. Most of them belong to state pilots that a federal
program doesn't hold, and each one was an engine error on every case, which cost
the outputs that would have worked. Now the program is asked first. The outputs
it can't answer are left out, printed and written to the report. An output that
the user or the suite names is still an error.

These tests run the real command line on a made-up population, with a stand-in
engine executable that holds the outputs each test gives it.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from axiom_oracles import cli
from axiom_oracles.adapters.axiom.runner import AxiomRulesRunner
from axiom_oracles.comparison.comparator import Comparator
from axiom_oracles.comparison.mappings import (
    ProgramMapping,
    comparable_mappings,
    comparison_scope_for_targets,
    engine_targets_for_concepts,
)
from axiom_oracles.comparison.report import ComparisonReportAccumulator
from axiom_oracles.core.case import Case, Concepts
from axiom_oracles.core.results import EngineResult
from axiom_oracles.engine_identity import EngineIdentityError
from axiom_oracles.populations.populace_us import PopulaceUsCaseLoader
from test_populace_us_population import FakeMicrosimulation

FEDERAL = Concepts.FEDERAL_INCOME_TAX
STATE = Concepts.STATE_INCOME_TAX
CA_TAX = (
    "us-ca:policies/income_tax/pilot_liability_pipeline"
    "#ca_pit_pilot_income_tax_liability"
)
# What the generated tax program holds of the inferred list: the federal tax by
# its id, and the generated state tax by its bare name.
TAX_PROGRAM = (
    {"id": "us:statutes/26/6401#income_tax", "name": "income_tax"},
    {"name": "state_income_tax"},
)


def _inferred(*pair, categories=None):
    """What ``compare`` takes from the concept map for cases without a locale."""
    return [
        mapping.concept_id
        for mapping in comparable_mappings(
            *pair,
            locales=set(),
            scope=comparison_scope_for_targets(*pair),
            categories=categories,
        )
    ]


@pytest.fixture
def population(monkeypatch):
    """Two made-up Colorado households, each one tax unit, without a locale."""
    sim = FakeMicrosimulation("synthetic")
    sim.household_data["state_fips"] = [8, 8]
    monkeypatch.setattr(
        PopulaceUsCaseLoader,
        "_build_microsimulation_and_dataset",
        lambda *args: (sim, None),
    )
    for name in ("AXIOM_RULESPEC_PROGRAM", "AXIOM_COMPILED_PROGRAM"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(cli, "_require_taxsim_law_year", lambda *args: None)


@pytest.fixture
def compare(population, fake_rules_engine, monkeypatch, tmp_path):
    """Run ``compare`` with the stand-in engine and a peer that says 100."""
    build_runner = cli._build_runner
    execute = AxiomRulesRunner._execute_engine
    commands, axiom_runners = [], []

    def counted(self, args, **kwargs):
        commands.append(args[1])
        return execute(self, args, **kwargs)

    def build(engine, *args, **kwargs):
        if engine == "axiom":
            axiom_runners.append(build_runner(engine, *args, **kwargs))
            return axiom_runners[-1]

        def run_cases(cases, concepts):
            values = dict.fromkeys(engine_targets_for_concepts(concepts, engine), 100)
            return [EngineResult(engine, case.case_id, values) for case in cases]

        return SimpleNamespace(run_cases=run_cases)

    monkeypatch.setattr(AxiomRulesRunner, "_execute_engine", counted)
    monkeypatch.setattr(cli, "_build_runner", build)
    output = tmp_path / "report.json"

    def run(*arguments, program=TAX_PROGRAM):
        rules = {rule.get("id") or rule["name"]: {"const": 100} for rule in program}
        binary = fake_rules_engine({"derived": list(program), "parameters": []}, rules)
        commands.clear()
        axiom_runners.clear()
        output.unlink(missing_ok=True)
        result = CliRunner().invoke(
            cli.cli,
            [
                "compare",
                *arguments,
                "--output",
                str(output),
                "--axiom-engine-binary",
                str(binary),
            ],
        )
        return SimpleNamespace(
            exit_code=result.exit_code,
            stdout=result.stdout,
            stderr=result.stderr,
            exception=result.exception,
            report=json.loads(output.read_text()) if output.exists() else None,
            commands=list(commands),
            axiom_runners=list(axiom_runners),
        )

    return run


INFERRING = pytest.mark.parametrize(
    "arguments",
    [
        ("axiom", "taxsim"),
        ("taxsim", "axiom"),
        ("axiom", "policyengine", "--category", "tax"),
    ],
    ids=["axiom-taxsim", "taxsim-axiom", "category-tax"],
)


@INFERRING
def test_a_run_that_names_nothing_compares_what_the_program_holds(compare, arguments):
    """The first test the issue asks for."""
    pair, categories = arguments[:2], {"tax"} if "--category" in arguments else None
    inferred = _inferred(*pair, categories=categories)
    lacking = [concept for concept in inferred if concept not in (FEDERAL, STATE)]
    assert len(lacking) >= 48

    run = compare(*arguments)

    assert run.exit_code == 0, (run.stderr, run.exception)
    summary = run.report["summary"]
    assert [row["id"] for row in run.report["concepts"]] == [FEDERAL, STATE]
    assert (summary["error_count"], summary["comparison_count"]) == (0, 4)
    assert "engine_error_count" not in summary
    assert (summary["match_count"], summary["mismatch_count"]) == (4, 0)
    # The rest is in the report, by name, number and reason ...
    left_out = run.report["outputs_left_out"]
    assert left_out["count"] == len(lacking) == len(inferred) - 2
    assert [row["concept"] for row in left_out["concepts"]] == lacking
    for row in left_out["concepts"]:
        assert row["outputs"] == {
            output: f"the compiled Axiom program does not hold requested output "
            f"`{output}`, so no module it imports defines it"
            for output in engine_targets_for_concepts([row["concept"]], "axiom")
        }
    # ... and on the console.
    assert f"Left out {len(lacking)} of {len(inferred)} outputs" in run.stderr
    printed = [line.strip() for line in run.stderr.splitlines()]
    assert [line for line in printed if line in lacking] == lacking
    assert f"Left out: {len(lacking)} output(s)" in run.stdout


def test_naming_a_left_out_output_gives_an_error_for_it(compare):
    """The second test the issue asks for: the user's own request stays strict."""
    run = compare("axiom", "taxsim", "--concept", FEDERAL, "--concept", CA_TAX)

    assert run.exit_code == 0, (run.stderr, run.exception)
    [target] = engine_targets_for_concepts([CA_TAX], "axiom")
    assert [row["id"] for row in run.report["concepts"]] == [FEDERAL, CA_TAX]
    assert {row["error"] for row in run.report["errors"]} == {
        f"the compiled Axiom program does not hold requested output `{target}`, "
        "so no module it imports defines it"
    }
    assert run.report["summary"]["error_count"] == run.report["case_count"] == 2
    assert run.report["summary"]["engine_error_count"] == 4
    assert "outputs_left_out" not in run.report
    assert "Left out" not in run.stderr + run.stdout


def test_an_output_the_suite_names_gives_an_error_too(compare, monkeypatch):
    # Two Colorado returns, without the locale that would filter California out.
    cases = [
        replace(
            case, outputs=(FEDERAL, CA_TAX), metadata={"scope": case.metadata["scope"]}
        )
        for case in cli.load_suite("us-mfs")[:2]
    ]
    monkeypatch.setattr(cli, "load_suite", lambda name: cases)

    run = compare("axiom", "taxsim", "--population", "synthetic", "--suite", "us-mfs")

    assert run.exit_code == 0, (run.stderr, run.exception)
    assert [row["id"] for row in run.report["concepts"]] == [FEDERAL, CA_TAX]
    assert run.report["summary"]["error_count"] == 2
    assert all("ca_pit_pilot" in row["error"] for row in run.report["errors"])
    assert "outputs_left_out" not in run.report


def test_components_are_inferred_and_their_parent_is_not(compare):
    """--include-components asks for a group. The program lacks most of it."""
    program = (
        *TAX_PROGRAM,
        {"id": "us:statutes/26/32#eitc", "name": "eitc"},
        # One of the two terms of ``tax_before_credits``.
        {"id": "us:statutes/26/1/h#capital_gains_tax", "name": "capital_gains_tax"},
    )

    run = compare(
        "axiom",
        "policyengine",
        "--concept",
        FEDERAL,
        "--include-components",
        program=program,
    )

    assert run.exit_code == 0, (run.stderr, run.exception)
    assert [row["id"] for row in run.report["concepts"]] == [FEDERAL, Concepts.EITC]
    assert run.report["summary"]["match_count"] == 4
    left_out = {
        row["concept"]: list(row["outputs"])
        for row in run.report["outputs_left_out"]["concepts"]
    }
    # A sum needs every term, so it goes, and only the missing term is named.
    assert left_out[Concepts.TAX_BEFORE_CREDITS] == [
        "us:statutes/26/1/j#income_tax_main_rates"
    ]
    assert FEDERAL not in left_out


def test_a_named_parent_the_program_lacks_is_still_an_error(compare):
    run = compare(
        "axiom",
        "policyengine",
        "--concept",
        FEDERAL,
        "--include-components",
        program=({"id": "us:statutes/26/32#eitc", "name": "eitc"},),
    )

    assert run.exit_code == 0, (run.stderr, run.exception)
    assert [row["id"] for row in run.report["concepts"]] == [FEDERAL, Concepts.EITC]
    [target] = engine_targets_for_concepts([FEDERAL], "axiom")
    missing = f"does not hold requested output `{target}`"
    assert sum(missing in row["error"] for row in run.report["errors"]) == 2
    assert run.report["summary"]["engine_error_count"] == 4
    assert FEDERAL not in {
        row["concept"] for row in run.report["outputs_left_out"]["concepts"]
    }


def test_nothing_left_to_compare_is_an_error_that_says_so(compare):
    run = compare("axiom", "taxsim", program=({"id": "us:x#other", "name": "other"},))

    assert run.exit_code == 1
    assert run.report is None
    assert "Left out 50 of 50 outputs" in run.stderr
    assert "can answer none of the outputs these engines share" in run.stderr
    assert "run-compiled" not in run.commands


def test_a_program_that_holds_everything_leaves_the_report_as_it_was(compare):
    # The California pilot's own list has three outputs; hold them all.
    pair = ("axiom", "taxsim")
    mappings = comparable_mappings(*pair, locales={"US-CA"})
    program = [
        *TAX_PROGRAM,
        *(
            {"id": f"us-ca:made/up#{target}", "name": target}
            for mapping in mappings
            if mapping.concept_id not in (FEDERAL, STATE)
            for target in engine_targets_for_concepts([mapping.concept_id], "axiom")
        ),
    ]

    run = compare(*pair, "--locale", "US-CA", program=program)

    assert run.exit_code == 0, (run.stderr, run.exception)
    assert len(run.report["concepts"]) == len(mappings) == 3
    assert run.report["summary"]["match_count"] == 6
    assert "outputs_left_out" not in run.report
    assert "Left out" not in run.stderr + run.stdout


@pytest.mark.parametrize("full", [True, False], ids=["full-evidence", "summary-only"])
def test_one_compile_serves_the_question_and_every_batch(compare, full):
    evidence = "--include-case-inputs" if full else "--no-include-case-inputs"
    run = compare("axiom", "taxsim", "--comparison-batch-size", "1", evidence)

    assert run.exit_code == 0, (run.stderr, run.exception)
    assert "Comparing batch 2/2" in run.stderr
    # The stand-in refuses compile-composed, so each compile is this pair.
    assert run.commands[:2] == ["compile-composed", "compile"]
    assert set(run.commands[2:]) == {"run-compiled"}
    receipt = run.report["provenance"]["engine"]
    assert receipt["commit"] == "a" * 40
    # The runner was built before the cases were counted, and still learns it.
    [runner] = run.axiom_runners
    assert runner.record_all_outputs is full
    assert ("matches" in run.report["cases"][0]) is full


def test_json_output_stays_json(compare):
    run = compare("axiom", "taxsim", "--json")

    assert run.exit_code == 0, (run.stderr, run.exception)
    assert json.loads(run.stdout)["outputs_left_out"]["count"] == 48


def _supplied(tmp_path, *outputs):
    path = tmp_path / "supplied.compiled.json"
    path.write_text(
        json.dumps(
            {
                "program": {
                    "derived": [
                        {"id": output, "name": output.split("#")[-1]}
                        for output in outputs
                    ],
                    "parameters": [],
                }
            }
        )
    )
    return (
        "--axiom-compiled-program",
        str(path),
        "--axiom-compiled-program-sha256",
        hashlib.sha256(path.read_bytes()).hexdigest(),
    )


def test_a_supplied_tax_program_is_compared_on_tax_units(compare, tmp_path):
    """The program decides the final surface, and the surface decides the grain.

    Both engines map benefits as well as taxes, so the inferred list alone
    would load households. This program holds only an income tax.
    """
    options = _supplied(tmp_path, "us:statutes/26/6401#income_tax")

    run = compare("axiom", "policyengine", *options, program=TAX_PROGRAM)

    assert run.exit_code == 0, (run.stderr, run.exception)
    assert [row["id"] for row in run.report["concepts"]] == [FEDERAL]
    assert [case["case_id"] for case in run.report["cases"]] == [
        "ecps-tax-unit-1001",
        "ecps-tax-unit-2002",
    ]
    assert run.report["outputs_left_out"]["count"] == 71
    assert "compile" not in run.commands


def test_a_failed_compile_is_reported_before_any_case_runs(compare, monkeypatch):
    def refuse(self, temp_dir, program_path):
        raise RuntimeError("duplicate derived rule `x`")

    monkeypatch.setattr(AxiomRulesRunner, "_artifact_path", refuse)

    run = compare("axiom", "taxsim")

    assert run.exit_code == 1
    assert "Error: duplicate derived rule `x`" in run.stderr
    assert "Comparing batch" not in run.stderr


def test_a_pair_without_axiom_asks_no_program(compare):
    run = compare("policyengine", "taxsim")

    assert run.exit_code == 0, (run.stderr, run.exception)
    assert run.commands == []
    assert "outputs_left_out" not in run.report


# --- the kept program ------------------------------------------------------


OUTPUT = "us:made/up#tax"


def _fake_engine(commands, artifacts):
    """A fake CLI whose compiled program carries the source it was compiled from."""

    def run(args, **kwargs):
        commands.append("compile" if "--output" in args else args[1])
        if "--output" in args:
            source = Path(args[args.index("--program") + 1])
            path = Path(args[args.index("--output") + 1])
            path.write_text(
                json.dumps(
                    {
                        "program": {"derived": [{"id": OUTPUT, "name": "tax"}]},
                        "source": source.read_text() if source.exists() else None,
                    }
                )
            )
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
        artifacts.append(Path(args[args.index("--artifact") + 1]))
        queries = json.loads(kwargs["input"])["queries"]
        value = {"kind": "scalar", "value": {"kind": "integer", "value": 1}}
        results = [{"outputs": {OUTPUT: value}} for _ in queries]
        return subprocess.CompletedProcess(
            args, 0, stdout=json.dumps({"results": results}), stderr=""
        )

    return run


@pytest.fixture
def kept(tmp_path):
    program = tmp_path / "program.yaml"
    program.write_text("format: rulespec/v1\n")
    binary = tmp_path / "engine"
    binary.write_bytes(b"the engine")
    commands, artifacts = [], []
    runner = AxiomRulesRunner(
        program_path=program,
        binary_path=binary,
        subprocess_run=_fake_engine(commands, artifacts),
    )
    return SimpleNamespace(
        runner=runner,
        program=program,
        binary=binary,
        commands=commands,
        artifacts=artifacts,
        case=[Case(case_id="case", period="2026")],
    )


def test_later_calls_reuse_the_first_compile(kept):
    assert kept.runner.missing_outputs([OUTPUT]) == {}
    results = [kept.runner.run_cases(kept.case, [OUTPUT]) for _ in range(3)]

    assert kept.commands == ["compile", *["run-compiled"] * 3]
    assert len(set(kept.artifacts)) == 1
    assert [result.values for [result] in results] == [{OUTPUT: 1}] * 3
    receipts = [result.raw["engine_receipt"] for [result] in results]
    assert receipts[0]["binary_sha256"] == hashlib.sha256(b"the engine").hexdigest()
    assert receipts.count(receipts[0]) == 3


def test_a_changed_program_file_is_compiled_again(kept):
    kept.runner.run_cases(kept.case, [OUTPUT])
    kept.program.write_text("format: rulespec/v1\nimports: []\n")
    kept.runner.run_cases(kept.case, [OUTPUT])

    assert kept.commands == ["compile", "run-compiled"] * 2
    assert "imports" in json.loads(kept.artifacts[-1].read_text())["source"]


@pytest.mark.parametrize(
    ("attribute", "value"),
    [
        ("program_path", None),
        ("generated_program_target", "us:made/up"),
        ("program_imports", ("us:made/up",)),
        ("program_rules", ({"name": "other"},)),
        ("rulespec_repo_roots", ("/nowhere",)),
    ],
)
def test_a_runner_given_another_program_compiles_it(tmp_path, attribute, value):
    """Nothing in this repo changes a runner between calls. If one is changed,
    the old program must not answer for the new one."""
    commands = []
    other = tmp_path / "other.yaml"
    other.write_text("format: rulespec/v1\n")
    runner = AxiomRulesRunner(
        program_path=None if attribute != "program_path" else other,
        program_imports=("us:made/first",),
        program_rules=({"name": "tax"},),
        binary_path=tmp_path / "engine",
        subprocess_run=_fake_engine(commands, []),
    )
    runner.missing_outputs([OUTPUT])
    runner.missing_outputs([OUTPUT])
    assert commands == ["compile"]

    setattr(runner, attribute, value)
    runner.missing_outputs([OUTPUT])

    assert commands == ["compile", "compile"]


def test_the_default_checkouts_are_part_of_the_program(kept, monkeypatch, tmp_path):
    kept.runner.run_cases(kept.case, [OUTPUT])
    monkeypatch.setenv("AXIOM_RULESPEC_ROOT", str(tmp_path / "elsewhere"))
    kept.runner.run_cases(kept.case, [OUTPUT])

    assert kept.commands.count("compile") == 2


def test_a_rule_edited_in_place_is_compiled_again(tmp_path):
    commands, rule = [], {"name": "tax", "formula": "1"}
    runner = AxiomRulesRunner(
        program_imports=("us:made/first",),
        program_rules=(rule,),
        binary_path=tmp_path / "engine",
        subprocess_run=_fake_engine(commands, []),
    )
    runner.missing_outputs([OUTPUT])
    rule["formula"] = "2"
    runner.missing_outputs([OUTPUT])

    assert commands == ["compile", "compile"]


def test_the_same_text_at_another_path_is_another_program(kept, tmp_path):
    """A module inside a checkout takes its ids from its path."""
    kept.runner.run_cases(kept.case, [OUTPUT])
    kept.runner.program_path = tmp_path / "copy.yaml"
    kept.runner.program_path.write_bytes(kept.program.read_bytes())
    kept.runner.run_cases(kept.case, [OUTPUT])

    assert kept.commands.count("compile") == 2


@pytest.mark.parametrize("change", ["edited", "deleted"])
def test_a_kept_program_that_changed_on_disk_is_refused(kept, change):
    """The next batch must not run other rules than the first one did."""
    kept.runner.run_cases(kept.case, [OUTPUT])
    [artifact] = kept.artifacts
    if change == "edited":
        artifact.write_text(artifact.read_text() + " ")
    else:
        artifact.unlink()

    with pytest.raises(EngineIdentityError, match="ompiled artifact"):
        kept.runner.run_cases(kept.case, [OUTPUT])
    assert kept.commands == ["compile", "run-compiled"]


def test_another_engine_never_runs_the_kept_program(kept):
    kept.runner.run_cases(kept.case, [OUTPUT])
    kept.binary.write_bytes(b"another engine")

    with pytest.raises(EngineIdentityError, match="changed during this oracle run"):
        kept.runner.run_cases(kept.case, [OUTPUT])
    assert kept.commands == ["compile", "run-compiled"]


def test_a_supplied_artifact_is_verified_on_every_call(kept, tmp_path):
    artifact = tmp_path / "supplied.json"
    artifact.write_text(json.dumps({"program": {"derived": [{"id": OUTPUT}]}}))
    kept.runner.compiled_artifact_path = artifact
    kept.runner.compiled_artifact_sha256 = hashlib.sha256(
        artifact.read_bytes()
    ).hexdigest()
    assert kept.runner.missing_outputs([OUTPUT]) == {}
    artifact.write_text(json.dumps({"program": {"derived": []}}))

    with pytest.raises(EngineIdentityError, match="hash mismatch"):
        kept.runner.missing_outputs([OUTPUT])
    assert "compile" not in kept.commands


def test_the_kept_program_goes_with_its_runner(kept):
    kept.runner.run_cases(kept.case, [OUTPUT])
    [artifact] = kept.artifacts
    assert artifact.exists()

    del kept.runner

    assert not artifact.parent.exists()


def test_a_failed_compile_is_not_kept(kept):
    run = kept.runner._subprocess_run

    def fail(args, **kwargs):
        kept.commands.append("failed")
        return subprocess.CompletedProcess(args, 1, stdout="", stderr="no such rule")

    kept.runner._subprocess_run = fail
    with pytest.raises(RuntimeError, match="no such rule"):
        kept.runner.run_cases(kept.case, [OUTPUT])
    kept.runner._subprocess_run = run

    [result] = kept.runner.run_cases(kept.case, [OUTPUT])
    assert result.values == {OUTPUT: 1}
    assert kept.commands == ["failed", "compile", "run-compiled"]


# --- the report and its readers --------------------------------------------


LEFT_OUT = [{"concept": "us:x#a", "outputs": {"us:x#a": "the program lacks it"}}]
MAPPING = ProgramMapping(
    standard="us:test#tax",
    description="Tax",
    category="tax",
    comparison="amount",
    targets={"axiom": "tax", "policyengine": "tax"},
)


def _report(tmp_path, name, case_id, left_out=(), stream=False):
    accumulator = ComparisonReportAccumulator(
        suite_name="inferred",
        population="synthetic",
        locales=set(),
        scope=None,
        mappings=[MAPPING],
        case_rows_path=tmp_path / name / "cases.jsonl" if stream else None,
        outputs_left_out=left_out,
    )
    engines = ("axiom", "policyengine")
    left, right = ([EngineResult(e, case_id, {"tax": 1})] for e in engines)
    accumulator.add_batch(
        [Case(case_id=case_id, period="2026")],
        Comparator([MAPPING]).compare(left, right),
    )
    path = tmp_path / f"{name}.json"
    accumulator.write_json(path)
    written = json.loads(path.read_text())
    assert written == json.loads(json.dumps(accumulator.to_dict()))
    return written


@pytest.mark.parametrize("stream", [True, False])
def test_the_report_field_is_there_only_when_something_was_left_out(tmp_path, stream):
    clean = _report(tmp_path, "clean", 1, stream=stream)
    short = _report(tmp_path, "short", 1, LEFT_OUT, stream=stream)

    assert short.pop("outputs_left_out") == {"count": 1, "concepts": LEFT_OUT}
    assert short == clean


def _script(name):
    path = Path(__file__).resolve().parents[1] / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"inferred_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_shards_must_leave_out_the_same_outputs(tmp_path):
    """Merging starts from the first shard, so a later shard's list would go."""
    merge = _script("merge_shard_reports").merge
    old = _report(tmp_path, "old", 1)
    short = [_report(tmp_path, f"short-{i}", i, LEFT_OUT) for i in (2, 3)]

    assert merge(short)["outputs_left_out"] == {"count": 1, "concepts": LEFT_OUT}
    for shards in ([old, short[0]], [short[0], old]):
        with pytest.raises(SystemExit, match="shards disagree on outputs_left_out"):
            merge(shards)


@pytest.mark.parametrize(
    ("field", "named"),
    [
        ({"count": 1, "concepts": LEFT_OUT}, "us:x#a"),
        # A field this script can't read is no reason to certify either.
        ("not an object", "unnamed"),
    ],
)
def test_a_certificate_still_refuses_a_run_that_left_outputs_out(
    tmp_path, monkeypatch, field, named
):
    """Each of these outputs used to be an engine error, which is a defect.
    Leaving them out must not turn such a report into clean evidence."""
    certify = _script("certify")
    monkeypatch.setattr(certify, "REPO_ROOT", tmp_path)
    entry = {
        "suite": "inferred",
        "oracle_type": "reference",
        "oracle": "x",
        "report": "report.json",
    }
    report = _report(tmp_path, "report", 1)
    _leg, _evidence, before = certify._suite_verdict(entry)
    (tmp_path / "report.json").write_text(
        json.dumps({**report, "outputs_left_out": field})
    )

    leg, _evidence, defects = certify._suite_verdict(entry)

    assert leg["clean"] is False
    assert [defect for defect in defects if defect not in before] == [
        "inferred: the report leaves out outputs that the compiled Axiom program "
        f"cannot answer ({named}) — a certified suite names every output it compares"
    ]
