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
import threading
from concurrent.futures import ThreadPoolExecutor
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
CA_TAX, CO_TAX = (
    f"us-{state}:policies/income_tax/pilot_liability_pipeline"
    f"#{state}_pit_pilot_income_tax_liability"
    for state in ("ca", "co")
)
COLORADO = {"type": "census_state", "geoid": "08"}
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
    """Two made-up households, each one tax unit, without a locale."""
    sim = FakeMicrosimulation("synthetic")
    monkeypatch.setattr(
        PopulaceUsCaseLoader,
        "_build_microsimulation_and_dataset",
        lambda *args: (sim, None),
    )
    for name in ("AXIOM_RULESPEC_PROGRAM", "AXIOM_COMPILED_PROGRAM"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(cli, "_require_taxsim_law_year", lambda *args: None)
    return sim


@pytest.fixture
def compare(population, fake_rules_engine, monkeypatch, tmp_path):
    """Run ``compare`` with the stand-in engine and a peer that says 100."""
    build_runner = cli._build_runner
    execute = AxiomRulesRunner._execute_engine
    commands, axiom_runners, built = [], [], []

    def counted(self, args, **kwargs):
        commands.append(args[1])
        return execute(self, args, **kwargs)

    def build(engine, *args, **kwargs):
        built.append((engine, kwargs))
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

    def run(*arguments, program=TAX_PROGRAM, states=(8, 8)):
        population.household_data["state_fips"] = list(states)
        rules = {rule.get("id") or rule["name"]: {"const": 100} for rule in program}
        binary = fake_rules_engine({"derived": list(program), "parameters": []}, rules)
        for seen in (commands, axiom_runners, built):
            seen.clear()
        requests = binary.with_name("requests.jsonl")
        for path in (output, requests):
            path.unlink(missing_ok=True)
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
            built=list(built),
            # The entity each case is asked about, without its batch prefix.
            entities={
                query["entity_id"].split("::")[-1]
                for request in (fake_rules_engine.requests() if requests.exists() else ())
                for query in request["queries"]
            },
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
    assert run.entities == {"tax_unit"}
    # The rest is in the report, by name, number and reason ...
    left_out = run.report["outputs_left_out"]
    assert left_out["program"] == "generated federal tax program"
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
    assert "the generated federal tax program cannot answer them:" in run.stderr
    printed = [line.strip() for line in run.stderr.splitlines()]
    assert [line for line in printed if line in lacking] == lacking
    assert (
        f"Left out: {len(lacking)} output(s) that nobody named and the generated "
        "federal tax program cannot answer"
    ) in run.stdout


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
    assert (
        "The generated federal tax program can answer none of the outputs these "
        "engines share"
    ) in run.stderr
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
    """The program decides the final surface, and the surface decides the grain
    and the entity that is queried.

    Both engines map benefits as well as taxes, so the inferred list alone
    would load households and ask about each household. This program holds only
    an income tax.
    """
    options = _supplied(tmp_path, "us:statutes/26/6401#income_tax")

    unnamed = compare("axiom", "policyengine", *options)
    named = compare("axiom", "policyengine", *options, "--concept", FEDERAL)

    for run in (unnamed, named):
        assert run.exit_code == 0, (run.stderr, run.exception)
        assert [row["id"] for row in run.report["concepts"]] == [FEDERAL]
        assert [case["case_id"] for case in run.report["cases"]] == [
            "ecps-tax-unit-1001",
            "ecps-tax-unit-2002",
        ]
        assert run.entities == {"tax_unit"}
        assert "compile" not in run.commands
    left_out = unnamed.report.pop("outputs_left_out")
    assert left_out["count"] == 71
    assert left_out["program"] == "supplied Axiom program"
    # Naming the one output it holds gives the very same report.
    assert unnamed.report == named.report


def test_a_supplied_program_is_asked_about_the_given_entity(compare, tmp_path):
    options = _supplied(tmp_path, "us:statutes/26/6401#income_tax")

    for arguments in (options, ()):
        run = compare(
            "axiom", "policyengine", *arguments, "--category", "tax",
            "--axiom-entity-id", "my-unit",
        )
        assert run.exit_code == 0, (run.stderr, run.exception)
        assert run.entities == {"my-unit"}


def test_a_program_for_households_and_tax_units_needs_a_group(compare, tmp_path):
    """Each case is queried for one entity. SNAP makes it the household, and the
    tax then came back as 0 for every case, without an error."""
    [snap] = engine_targets_for_concepts([Concepts.SNAP_BENEFIT], "axiom")
    tax = "us:statutes/26/6401#income_tax"
    options = _supplied(tmp_path, snap, tax)
    program = tuple({"id": name, "name": name.split("#")[-1]} for name in (snap, tax))

    both = compare("axiom", "policyengine", *options, program=program)

    assert (both.exit_code, both.report, both.commands) == (1, None, [])
    assert (
        "The supplied Axiom program answers us:tax/ outputs, which are asked about "
        "a tax unit, and outputs asked about a household. One run asks about one "
        "of them. Name one group with --category or --concept."
    ) in both.stderr

    for category, concept, entity in (
        ("tax", FEDERAL, "tax_unit"),
        ("food", Concepts.SNAP_BENEFIT, "household"),
    ):
        run = compare(
            "axiom", "policyengine", *options, "--category", category, program=program
        )
        assert run.exit_code == 0, (run.stderr, run.exception)
        assert [row["id"] for row in run.report["concepts"]] == [concept]
        assert run.entities == {entity}

    # Outputs that the user names are compared as before, with their components.
    named = compare(
        "axiom", "policyengine", *options, "--include-components",
        "--concept", FEDERAL, "--concept", Concepts.SNAP_BENEFIT, program=program,
    )
    assert named.exit_code == 0, (named.stderr, named.exception)
    assert {row["id"] for row in named.report["concepts"]} == {
        FEDERAL,
        Concepts.SNAP_BENEFIT,
    }


def test_a_benefit_and_a_state_pilot_are_asked_together(compare, tmp_path):
    """Without a us:tax/ output, the household and the tax unit are one entity to
    the engine, so one run answers both."""
    concepts = ("us-co:policies/cdhs/colorado-works#co_tanf_benefit", CO_TAX)
    outputs = engine_targets_for_concepts(list(concepts), "axiom")
    program = tuple({"id": f"us-co:made/up#{name}", "name": name} for name in outputs)
    options = (
        "axiom", "policyengine", *_supplied(tmp_path, *(r["id"] for r in program)),
        "--jurisdiction-fips", "08",
    )

    unnamed = compare(*options, program=program)
    named = compare(*options, *(f"--concept={c}" for c in concepts), program=program)

    for run in (unnamed, named):
        assert run.exit_code == 0, (run.stderr, run.exception)
        assert {row["id"] for row in run.report["concepts"]} == set(concepts)
        assert run.entities == {"household"}
        assert run.report["summary"]["match_count"] == 4


def test_a_supplied_file_that_is_no_program_gives_the_engines_reason(compare, tmp_path):
    """Nothing is missing from a file that lists no rules, so nothing is left out.
    Nor does it answer both groups: the engine says what is wrong with it."""
    path = tmp_path / "notes.json"
    path.write_text(json.dumps({"title": "not a program"}))

    run = compare(
        "axiom", "policyengine", "--axiom-compiled-program", str(path),
        "--axiom-compiled-program-sha256",
        hashlib.sha256(path.read_bytes()).hexdigest(),
        program=(),
    )

    assert run.exit_code == 0, (run.stderr, run.exception)
    assert "Name one group" not in run.stderr
    assert "outputs_left_out" not in run.report
    summary = run.report["summary"]
    assert summary["engine_error_count"] == summary["comparison_count"] > 0


OUTSIDE_COLORADO = "1 of 2 cases, which lie outside Colorado."


@pytest.fixture
def compare_snap(compare):
    """``compare axiom policyengine`` on a household in Colorado and one in
    California, with an engine that answers from the bundled SNAP program."""
    bundled = json.loads(cli.US_SNAP_CO_COMPILED_ARTIFACT_PATH.read_text())

    def run(*arguments, states=(8, 6)):
        return compare(
            "axiom",
            "policyengine",
            *arguments,
            program=bundled["program"]["derived"],
            states=states,
        )

    return run


@pytest.mark.parametrize(
    ("states", "colorado"), [((8, 6), "ecps-101"), ((6, 8), "ecps-202")]
)
@pytest.mark.parametrize("batch", [(), ("--comparison-batch-size", "1")])
def test_cases_outside_colorado_are_not_lost_in_silence(
    compare_snap, states, colorado, batch
):
    """With nothing named, SNAP is in the list, so the bundled Colorado program
    is asked and only Colorado households are compared. This run used to stop,
    because the taxes in the list need Colorado cases as well."""
    run = compare_snap(*batch, states=states)

    assert run.exit_code == 0, (run.stderr, run.exception)
    assert [row["id"] for row in run.report["concepts"]] == [
        Concepts.SNAP_BENEFIT,
        Concepts.SNAP_ELIGIBLE,
    ]
    assert run.report["outputs_left_out"]["program"] == "bundled Colorado SNAP program"
    assert run.entities == {"household"}
    assert [case["case_id"] for case in run.report["cases"]] == [colorado]
    assert (run.report["case_count"], run.report["cases_left_out"]) == (1, 1)
    assert f"Left out {OUTSIDE_COLORADO}" in run.stderr


def test_a_run_that_stops_for_a_case_does_not_say_it_left_it_out(compare_snap):
    run = compare_snap("--concept", Concepts.SNAP_BENEFIT, "--concept", FEDERAL)

    assert (run.exit_code, run.report) == (1, None)
    assert "1 of 2 cases lack Colorado scope" in run.stderr
    assert "Left out" not in run.stderr


@pytest.mark.parametrize("states", [(8, 6), (6, 8)])
def test_every_shard_gives_the_cases_left_out_of_the_whole_run(compare_snap, states):
    """A shard without a Colorado case writes no report, so a count of its own
    cases would be lost when the others are merged."""
    colorado = states.index(8)

    found = compare_snap("--case-shard", f"{colorado}/2", states=states)
    empty = compare_snap("--case-shard", f"{1 - colorado}/2", states=states)

    assert found.exit_code == 0, (found.stderr, found.exception)
    assert (found.report["case_count"], found.report["cases_left_out"]) == (1, 1)
    assert (empty.exit_code, empty.report) == (1, None)
    for run in (found, empty):
        assert f"Left out {OUTSIDE_COLORADO}" in run.stderr


@pytest.mark.parametrize("named", [(), ("--concept", Concepts.SNAP_BENEFIT)])
def test_the_state_the_user_gives_also_holds_when_nothing_is_named(compare_snap, named):
    """It used to count only for outputs that --concept names. A run for
    California would then compare the Colorado household."""
    colorado = compare_snap("--jurisdiction-fips", "08", *named)

    assert colorado.exit_code == 0, (colorado.stderr, colorado.exception)
    assert [case["case_id"] for case in colorado.report["cases"]] == ["ecps-101"]
    # The user chose the state, so the run itself left no case out.
    assert "cases_left_out" not in colorado.report
    assert "cases, which lie outside" not in colorado.stderr

    california = compare_snap("--jurisdiction-fips", "06", *named)

    assert (california.exit_code, california.report) == (1, None)
    assert "Left out 1 of 1 cases, which lie outside Colorado." in california.stderr
    assert "No cases remain after engine-specific" in california.stderr


def test_the_state_selects_the_cases_for_taxes_nobody_named(compare):
    """The federal liability needs Colorado cases, and the run says so. With
    nothing named, the option it asks for used to change nothing."""
    run = compare("axiom", "taxsim", states=(8, 6))

    assert (run.exit_code, run.report) == (1, None)
    assert "1 of 2 cases lack Colorado scope" in run.stderr


@pytest.mark.parametrize("elsewhere", [6, 36], ids=["california", "new-york-city"])
@pytest.mark.parametrize("supplied", [False, True], ids=["generated", "supplied"])
def test_the_state_selects_the_cases_before_the_outputs(
    compare, tmp_path, supplied, elsewhere
):
    """The cases decide which outputs are inferred. A New York City household has
    a locale, and that rules out Colorado's own tax. With the state given, that
    household is gone before anything is chosen, so the run equals the one that
    names the outputs, down to the scope and the locales it reports."""
    program, options, held = TAX_PROGRAM, (), (FEDERAL, STATE)
    if supplied:
        names = (
            "us:statutes/26/6401#income_tax",
            "us-co:made/up#co_pit_pilot_income_tax_liability",
        )
        program = tuple({"id": name, "name": name.split("#")[-1]} for name in names)
        options, held = _supplied(tmp_path, *names), (FEDERAL, CO_TAX)
    options = ("axiom", "policyengine", *options, "--jurisdiction-fips", "08")
    world = {"program": program, "states": (8, elsewhere)}

    unnamed = compare(*options, "--category", "tax", **world)
    named = compare(*options, *(f"--concept={concept}" for concept in held), **world)

    for run in (unnamed, named):
        assert run.exit_code == 0, (run.stderr, run.exception)
        assert {row["id"] for row in run.report["concepts"]} == set(held)
        assert [case["case_id"] for case in run.report["cases"]] == [
            "ecps-tax-unit-1001"
        ]
        assert run.report["scope"] == COLORADO
        assert run.report["locales"] == []
    assert unnamed.report.pop("outputs_left_out")["count"] == 50
    assert unnamed.report == named.report


def test_the_state_selects_the_cases_of_a_suite_first_too(compare, monkeypatch):
    """The California case asks for California's tax. Without that case nobody
    does, and the Colorado case must not be asked for it."""
    colorado = cli.load_suite("us-mfs")[0]
    cases = [
        replace(colorado, outputs=(FEDERAL,), metadata={"scope": COLORADO}),
        replace(
            colorado,
            case_id="california",
            outputs=(FEDERAL, CA_TAX),
            metadata={"scope": {"type": "census_state", "geoid": "06"}},
        ),
    ]
    monkeypatch.setattr(cli, "load_suite", lambda name: cases)

    run = compare(
        "axiom", "taxsim", "--population", "synthetic", "--jurisdiction-fips", "08"
    )

    assert run.exit_code == 0, (run.stderr, run.exception)
    assert [row["id"] for row in run.report["concepts"]] == [FEDERAL]
    assert [case["case_id"] for case in run.report["cases"]] == [colorado.case_id]
    assert run.report["summary"]["error_count"] == 0


@pytest.mark.parametrize(
    ("fips", "message"),
    [
        ("36", "No cases found for the resolved target scope and population."),
        ("8", "--jurisdiction-fips must be a two-digit state FIPS code, got '8'."),
    ],
)
def test_a_state_without_cases_stops_the_run(compare_snap, fips, message):
    run = compare_snap("--jurisdiction-fips", fips)

    assert (run.exit_code, run.report) == (1, None)
    assert message in run.stderr


@pytest.mark.parametrize(
    "arguments",
    [("policyengine", "taxsim"), ("taxsim", "policyengine"), ("prd", "policyengine")],
)
def test_a_pair_without_axiom_keeps_every_state(compare, arguments):
    """The option is about what Axiom covers. Nothing changes for these pairs."""
    run = compare(*arguments, "--jurisdiction-fips", "08", states=(8, 6))

    assert run.exit_code == 0, (run.stderr, run.exception)
    assert run.report["case_count"] == 2
    assert "cases_left_out" not in run.report


@pytest.mark.parametrize(
    ("arguments", "count"),
    [
        ((), 2),
        (("--jurisdiction-fips", "08"), 1),
        # As before: with an output named, the option doesn't reach this program.
        (("--jurisdiction-fips", "08", "--concept", FEDERAL), 2),
    ],
)
def test_a_supplied_yaml_program_runs_for_the_state_given(
    compare, tmp_path, arguments, count
):
    (tmp_path / "rules.yaml").write_text("format: rulespec/v1\n")

    run = compare(
        "axiom", "taxsim", "--axiom-program", str(tmp_path / "rules.yaml"),
        *arguments, states=(8, 6),
    )

    assert run.exit_code == 0, (run.stderr, run.exception)
    assert run.report["case_count"] == count
    assert "cases_left_out" not in run.report


@pytest.mark.parametrize("named", [True, False], ids=["named", "asked"])
@pytest.mark.parametrize(
    ("concept", "fips", "case_id"),
    [
        ("us-co:policies/cdhs/colorado-works#co_tanf_benefit", "08", "ecps-101"),
        (Concepts.SNAP_BENEFIT, "06", "ecps-202"),
    ],
    ids=["colorado-tanf", "california-snap"],
)
def test_the_state_of_a_supplied_benefit_program_is_the_users_choice(
    compare, tmp_path, concept, fips, case_id, named
):
    """The state comparisons of SNAP, TANF and Medicaid select their households
    this way, and their reports stay as they are."""
    [output] = engine_targets_for_concepts([concept], "axiom")
    rule = {"id": f"us:made/up#{output.split('#')[-1]}", "name": output.split("#")[-1]}

    run = compare(
        "axiom",
        "policyengine",
        *_supplied(tmp_path, rule["id"]),
        "--jurisdiction-fips",
        fips,
        *(("--concept", concept) if named else ()),
        program=(rule,),
        states=(8, 6),
    )

    assert run.exit_code == 0, (run.stderr, run.exception)
    assert [row["id"] for row in run.report["concepts"]] == [concept]
    assert [case["case_id"] for case in run.report["cases"]] == [case_id]
    assert run.entities == {"household"}
    assert "cases_left_out" not in run.report
    assert "cases, which lie outside" not in run.stderr


def test_a_run_that_loses_no_case_says_nothing_about_cases(compare):
    run = compare("axiom", "taxsim")

    assert "cases_left_out" not in run.report
    assert "cases, which lie outside" not in run.stderr


@pytest.mark.parametrize(
    ("arguments", "program"),
    [
        (("--axiom-program", "rules.yaml"), "supplied Axiom program"),
        # No concept of these is a tax or SNAP, so the program is made for them.
        (("--category", "health"), "Axiom program generated for these outputs"),
    ],
)
def test_the_program_that_was_asked_is_named(compare, tmp_path, arguments, program):
    """Naming an output can select another program, so the reader has to know."""
    (tmp_path / "rules.yaml").write_text("format: rulespec/v1\n")
    arguments = [
        str(tmp_path / part) if part.endswith(".yaml") else part for part in arguments
    ]

    run = compare("axiom", "policyengine", *arguments)

    assert f"the {program} cannot answer them:" in run.stderr
    assert "That can select another program." in run.stderr


@pytest.mark.parametrize("named", [(), ("--concept", FEDERAL)], ids=["asked", "named"])
def test_both_runners_get_the_options_of_the_command(compare, named):
    run = compare(
        "axiom", "policyengine", *(named or ("--category", "tax")),
        "--axiom-entity-id", "my-unit", "--axiom-batch-size", "7",
    )

    assert run.exit_code == 0, (run.stderr, run.exception)
    assert [engine for engine, _options in run.built] == ["axiom", "policyengine"]
    for (_engine, options), peer in zip(run.built, ("policyengine", "axiom")):
        assert options["paired_engine"] == peer
        assert options["axiom_entity_id"] == "my-unit"
        assert options["axiom_batch_size"] == 7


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


def test_a_newer_compile_leaves_a_running_call_its_file(kept):
    """Two calls at once, as from two threads: each compiles the program it saw,
    and the first one's file must outlive the second one's compile."""
    run = kept.runner._subprocess_run
    seen = []

    def overtaken(args, **kwargs):
        if args[1] == "run-compiled" and not seen:
            seen.append(Path(args[args.index("--artifact") + 1]))
            kept.program.write_text("format: rulespec/v1\nimports: []\n")
            kept.runner.run_cases(kept.case, [OUTPUT])
            assert seen[0].exists()
        return run(args, **kwargs)

    kept.runner._subprocess_run = overtaken
    [result] = kept.runner.run_cases(kept.case, [OUTPUT])

    assert result.values == {OUTPUT: 1}
    assert kept.commands.count("compile") == 2
    # The overtaken compile goes once its own call has ended.
    assert not seen[0].exists()


def test_threads_can_share_a_runner(kept):
    """No caller here does. It worked while every call compiled for itself."""
    run, both = kept.runner._subprocess_run, threading.Barrier(2, timeout=30)

    def together(args, **kwargs):
        if "--output" in args:
            both.wait()  # neither compile is done before the other has begun
        return run(args, **kwargs)

    kept.runner._subprocess_run = together
    with ThreadPoolExecutor(max_workers=2) as pool:
        calls = [
            pool.submit(kept.runner.run_cases, kept.case, [OUTPUT]) for _ in range(2)
        ]
        results = [call.result(timeout=60) for call in calls]

    assert [result.values for [result] in results] == [{OUTPUT: 1}] * 2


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


LEFT_OUT = {
    "program": "made-up program",
    "count": 1,
    "concepts": [{"concept": "us:x#a", "outputs": {"us:x#a": "the program lacks it"}}],
}
MAPPING = ProgramMapping(
    standard="us:test#tax",
    description="Tax",
    category="tax",
    comparison="amount",
    targets={"axiom": "tax", "policyengine": "tax"},
)


def _report(tmp_path, name, case_id, left_out=None, stream=False, **options):
    accumulator = ComparisonReportAccumulator(
        suite_name="inferred",
        population="synthetic",
        locales=set(),
        scope=None,
        mappings=[MAPPING],
        case_rows_path=tmp_path / name / "cases.jsonl" if stream else None,
        outputs_left_out=left_out,
        **options,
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
def test_the_report_fields_are_there_only_when_something_was_left_out(tmp_path, stream):
    clean = _report(tmp_path, "clean", 1, stream=stream)
    short = _report(tmp_path, "short", 1, LEFT_OUT, stream=stream, cases_left_out=3)

    assert short.pop("outputs_left_out") == LEFT_OUT
    assert short.pop("cases_left_out") == 3
    assert short == clean


def _script(name):
    path = Path(__file__).resolve().parents[1] / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"inferred_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _left_out(count, program="made-up program"):
    names = [f"us:x#{index:03}" for index in range(count)]
    return {
        "program": program,
        "count": count,
        "concepts": [{"concept": n, "outputs": {n: "the program lacks it"}} for n in names],
    }


@pytest.fixture
def shards(tmp_path):
    """Two shard reports, read from the files that ``compare`` writes."""

    def write(*fields):
        return [
            _report(tmp_path, f"shard-{index}", index, **options)
            for index, options in enumerate(fields)
        ]

    return write


def test_shards_must_leave_out_the_same_outputs(shards):
    merge = _script("merge_shard_reports").merge
    same = shards({"left_out": _left_out(2)}, {"left_out": _left_out(2)})

    assert merge(same)["outputs_left_out"] == _left_out(2)
    assert "outputs_left_out" not in merge(shards({}, {}))


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        (
            [{"left_out": _left_out(49)}, {"left_out": _left_out(48)}],
            "49 by the made-up program vs 48 by the made-up program; "
            "they differ in us:x#048",
        ),
        (
            [{}, {"left_out": _left_out(50)}],
            "none vs 50 by the made-up program; they differ in us:x#000, us:x#001, "
            "us:x#002, us:x#003, us:x#004 and 45 more",
        ),
        (
            [{"left_out": _left_out(1)}, {"left_out": _left_out(1, "other program")}],
            "1 by the made-up program vs 1 by the other program",
        ),
    ],
    ids=["another-output", "one-has-none", "another-program"],
)
def test_the_disagreement_names_what_differs(shards, fields, message):
    """The lists can fill pages, and their beginnings are often the same."""
    with pytest.raises(SystemExit) as stopped:
        _script("merge_shard_reports").merge(shards(*fields))

    assert str(stopped.value) == f"shards disagree on outputs_left_out: {message}"


@pytest.mark.parametrize(
    ("counts", "merged"), [((3, 3), 3), ((0, 0), None), ((0, 3), 3), ((3, 0), 3)]
)
def test_merged_shards_keep_the_cases_left_out_of_the_whole_run(shards, counts, merged):
    """A shard from before there was a count has none. It still merges."""
    reports = shards(*({"cases_left_out": count} for count in counts))

    report = _script("merge_shard_reports").merge(reports)

    assert report.get("cases_left_out") == merged
    assert ("cases_left_out" in report) == (merged is not None)


def test_shards_of_two_runs_do_not_merge(shards):
    with pytest.raises(SystemExit, match=r"shards disagree on cases_left_out: \[2, 3\]"):
        _script("merge_shard_reports").merge(
            shards({"cases_left_out": 3}, {"cases_left_out": 2})
        )


@pytest.mark.parametrize(
    ("field", "named"),
    [
        (LEFT_OUT, "us:x#a"),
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
