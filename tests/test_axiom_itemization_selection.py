"""One itemization election per tax unit, whatever the lane compares (#624).

The Axiom tax bridge runs each tax unit twice, once taking the standard
deduction and once itemizing, and keeps one candidate. With federal concepts
in the set it kept the candidate with the lower federal income tax
(``us:statutes/26/6401#income_tax``); with state income tax alone it kept the
candidate with the lower state tax. So the Colorado value for one unit
depended on which concepts the lane compared.

26 USC 63(e)(1): "Unless an individual makes an election under this
subsection for the taxable year, no itemized deduction shall be allowed for
the taxable year", and 63(e)(2): "Any election under this subsection shall be
made on the taxpayer's return". The bridge's Colorado tax starts from that
federal taxable income, and its state income tax addback (``co_state_addback``)
applies only to a candidate that itemizes federally. One unit makes one
election, so the state lanes take the candidate the federal lanes take: the
federal election, by minimum federal income tax.

Because the old state-only choice minimized state tax over the same two
candidates, the new choice can only raise a unit's Axiom state tax or leave it
unchanged.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from axiom_oracles.adapters.axiom.runner import AxiomRulesRunner
from axiom_oracles.cli import _attach_axiom_outputs, _prepare_cases_for_engines
from axiom_oracles.core.case import Case, Concepts, Entity

PROPERTY_SETTINGS = settings(max_examples=100, deadline=None, derandomize=True)
FEDERAL_SELECTION = {"strategy": "min", "output": "us:statutes/26/6401#income_tax"}
ITEMIZES = (
    "us:statutes/26/63#input."
    "individual_makes_election_to_itemize_deductions_for_taxable_year"
)
INCOME_TAX = "us:statutes/26/6401#income_tax"
STATE_TAX = "us:tax/oracle-bridge#state_income_tax"
# Concepts whose Axiom values need the itemization candidates.
ITEMIZATION_CONCEPTS = (
    Concepts.STATE_INCOME_TAX,
    Concepts.FEDERAL_INCOME_TAX,
    Concepts.TAXABLE_INCOME,
    Concepts.TAX_BEFORE_CREDITS,
    Concepts.AMT,
    Concepts.NONREFUNDABLE_CREDITS,
    Concepts.CDCC,
    Concepts.CTC,
)
OTHER_TAX_CONCEPTS = (
    Concepts.STANDARD_DEDUCTION,
    Concepts.EITC,
    Concepts.EMPLOYEE_FICA,
)


def _colorado_filer() -> Case:
    return Case(
        case_id="co-itemizer",
        period="2026",
        metadata={"scope": {"type": "census_state", "geoid": "08"}},
        entities=(
            Entity(
                "person-1",
                "person",
                facts={
                    Concepts.HOUSEHOLD_RELATION: "HeadOfHousehold",
                    Concepts.PERSON_AGE: 40,
                    Concepts.YEARLY_EARNED_INCOME: 120_000,
                },
            ),
        ),
        facts={Concepts.MORTGAGE_INTEREST_PAID: 12_000},
    )


def _prepared(concepts, engines=frozenset({"policyengine", "axiom"})) -> Case:
    [case] = _prepare_cases_for_engines(
        [_colorado_filer()],
        set(engines),
        tuple(concepts),
        axiom_program=None,
    )
    return case


@pytest.mark.parametrize("oracle", ["policyengine", "taxsim", "taxcalc", None])
def test_state_only_lane_selects_by_the_federal_election(oracle) -> None:
    prepared = _prepared((Concepts.STATE_INCOME_TAX,), {"axiom", oracle} if oracle else {"axiom"})

    assert prepared.metadata["axiom_result_selection"] == FEDERAL_SELECTION


@PROPERTY_SETTINGS
@given(
    concepts=st.sets(
        st.sampled_from(ITEMIZATION_CONCEPTS + OTHER_TAX_CONCEPTS), min_size=1
    ).filter(lambda chosen: any(c in ITEMIZATION_CONCEPTS for c in chosen))
)
@example(concepts={Concepts.STATE_INCOME_TAX})
def test_selection_does_not_depend_on_the_concept_set(concepts) -> None:
    prepared = _prepared(sorted(concepts))

    assert prepared.metadata["axiom_result_selection"] == FEDERAL_SELECTION
    assert prepared.metadata["axiom_input_record_overlays"] == (
        _prepared((Concepts.FEDERAL_INCOME_TAX,)).metadata[
            "axiom_input_record_overlays"
        ]
    )


@pytest.mark.parametrize("concept", [Concepts.CDCC, Concepts.NONREFUNDABLE_CREDITS])
@PROPERTY_SETTINGS
@given(states=st.lists(st.sampled_from(["06", "08", None]), min_size=1, max_size=6))
@example(states=["06"])
@example(states=["08", "06"])
def test_election_rejects_the_whole_unsupported_population(concept, states):
    cases = [
        replace(
            _colorado_filer(), case_id=i,
            metadata={"scope": {"type": "census_state", "geoid": state}} if state else {},
        )
        for i, state in enumerate(states)
    ]
    unsupported = len(states) - states.count("08")
    if unsupported:
        with pytest.raises(RuntimeError, match=f"Colorado.*{unsupported} of {len(states)}"):
            _prepare_cases_for_engines(cases, {"axiom"}, (concept,))
    else:
        assert len(_prepare_cases_for_engines(cases, {"axiom"}, (concept,))) == len(cases)
    assert len(_prepare_cases_for_engines(cases, {"axiom"}, (Concepts.EITC,))) == len(cases)


def _fake_engine(calls):
    """Itemizing lowers federal tax (400 < 500) and raises state tax
    (150 > 100)."""

    def fake_run(args, **kwargs):
        calls.append(args[1])
        if args[1] in ("compile", "compile-composed"):
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
        request = json.loads(kwargs["input"])
        [itemizes] = [
            record["value"]["value"]
            for record in request["dataset"]["inputs"]
            if record["name"] == ITEMIZES
        ]
        values = {
            INCOME_TAX: 400 if itemizes else 500,
            STATE_TAX: 150 if itemizes else 100,
        }
        outputs = {
            output: {
                "kind": "scalar",
                "value": {"kind": "decimal", "value": str(values[output])},
            }
            for output in request["queries"][0]["outputs"]
        }
        return subprocess.CompletedProcess(
            args,
            0,
            stdout=json.dumps({"results": [{"outputs": outputs}]}),
            stderr="",
        )

    return fake_run


def test_state_value_comes_from_the_federal_candidate_on_every_lane(
    tmp_path: Path,
) -> None:
    state_values = {}
    for lane, concepts in {
        "state-only": (Concepts.STATE_INCOME_TAX,),
        "federal-and-state": (Concepts.STATE_INCOME_TAX, Concepts.FEDERAL_INCOME_TAX),
    }.items():
        prepared = _prepared(concepts)
        # Only the selection metadata is under test; the engine is faked.
        case = Case(
            case_id=lane,
            period="2026",
            metadata={
                "axiom_input_records": [
                    {
                        "name": ITEMIZES,
                        "entity": "TaxUnit",
                        "entity_id": "tax_unit",
                        "value": False,
                    }
                ],
                "axiom_input_record_overlays": prepared.metadata[
                    "axiom_input_record_overlays"
                ],
                "axiom_result_selection": prepared.metadata["axiom_result_selection"],
            },
        )
        calls: list[str] = []
        runner = AxiomRulesRunner(
            program_path=tmp_path / "program.yaml",
            binary_path=tmp_path / "axiom-rules",
            subprocess_run=_fake_engine(calls),
        )
        [result] = runner.run_cases([case], [STATE_TAX])
        assert result.errors == ()
        assert result.raw["selected_candidate"] == 1
        state_values[lane] = result.values[STATE_TAX]

    assert state_values == {"state-only": 150.0, "federal-and-state": 150.0}


# Each filer's wages. The 2026 OASDI wage base is $184,500.
WAGES = (
    (50_000,),
    (300_000,),
    (150_000, 150_000),
    (300_000, 20_000),
    (184_499,),
    (184_500,),
    (184_501,),
    (184_500, 184_500),
    (184_499, 184_501),
    (184_501, 184_501),
)


@pytest.mark.parametrize("wages", WAGES, ids=str)
def test_employer_payroll_taxes_cap_each_filers_wages(tmp_path, wages):
    """The projected wages, taxed at the statutory rates by a fake engine."""
    rates = {
        "us:statutes/26/3101/a#oasdi_wage_tax": 0.062,
        "us:statutes/26/3111/a#employer_oasdi_excise_tax": 0.062,
        "us:statutes/26/3111/b#hospital_insurance_employer_tax": 0.0145,
    }

    def fake_run(args, **kwargs):
        if args[1] in ("compile", "compile-composed"):
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
        request = json.loads(kwargs["input"])
        paid = {
            record["entity_id"]: float(record["value"]["value"])
            for record in request["dataset"]["inputs"]
            if record["name"].endswith("#input.wages") and record["entity"] == "Person"
        }
        results = [
            {
                "outputs": {
                    output: {
                        "kind": "scalar",
                        "value": {
                            "kind": "decimal",
                            "value": str(rates[output] * paid[query["entity_id"]]),
                        },
                    }
                    for output in query["outputs"]
                }
            }
            for query in request["queries"]
        ]
        return subprocess.CompletedProcess(
            args, 0, stdout=json.dumps({"results": results}), stderr=""
        )

    concepts = (
        Concepts.EMPLOYER_OASDI,
        Concepts.EMPLOYER_MEDICARE,
        Concepts.EMPLOYEE_OASDI,
    )
    case = replace(
        _colorado_filer(),
        entities=tuple(
            Entity(
                role,
                "person",
                facts={
                    Concepts.HOUSEHOLD_RELATION: role,
                    Concepts.PERSON_AGE: 40,
                    Concepts.YEARLY_EARNED_INCOME: amount,
                },
            )
            for role, amount in zip(("Head", "Spouse"), wages)
        ),
    )
    [prepared] = _prepare_cases_for_engines([case], {"axiom"}, concepts)
    # Relations need a compiled program, and these taxes read none.
    prepared = replace(prepared, metadata={**prepared.metadata, "axiom_relations": []})
    [result] = AxiomRulesRunner(
        program_path=tmp_path / "program.yaml",
        binary_path=tmp_path / "axiom-rules",
        subprocess_run=fake_run,
    ).run_cases([prepared], list(concepts))

    assert result.errors == ()
    oasdi, _, medicare = (result.values[output] for output in rates)
    assert oasdi == pytest.approx(0.062 * sum(min(w, 184_500) for w in wages))
    assert result.values[
        "us:statutes/26/3111/a#employer_oasdi_excise_tax"
    ] == pytest.approx(oasdi)
    assert medicare == pytest.approx(0.0145 * sum(wages))


@pytest.fixture(scope="module")
def tax_program(tmp_path_factory):
    from test_axiom_tax_exempt_interest_engine import _pinned_engine

    from axiom_oracles.cli import _build_runner
    from axiom_oracles.comparison.mappings import load_program_mappings

    binary, roots = _pinned_engine()
    mappings = [
        m for m in load_program_mappings() if m.concept_id.startswith("us:tax/")
    ]
    with pytest.MonkeyPatch.context() as env:
        env.setenv("AXIOM_RULESPEC_REPO_ROOTS", str(roots))
        env.delenv("AXIOM_RULESPEC_ROOT", raising=False)
        runner = _build_runner(
            "axiom", "api", None, None, tuple(m.concept_id for m in mappings),
            axiom_engine_binary=binary,
        )
        tmp = tmp_path_factory.mktemp("federal")
        from axiom_oracles.engine_identity import artifact_sha256

        runner.compiled_artifact_path = runner._artifact_path(tmp, runner._program_path(tmp))
        runner.compiled_artifact_sha256 = artifact_sha256(runner.compiled_artifact_path)
        return runner, mappings


def _dependencies(expr):
    if isinstance(expr, dict):
        if expr.get("kind") in ("derived", "input"):
            yield expr["name"]
        for value in expr.values():
            yield from _dependencies(value)
    elif isinstance(expr, list):
        for value in expr:
            yield from _dependencies(value)


def test_engine_itemization_concepts_match_compiled_dependencies(tax_program):
    from axiom_oracles.cli import _needs_axiom_tax_itemization_choice
    from axiom_oracles.comparison.mappings import engine_targets_for_concepts

    runner, mappings = tax_program
    program = json.loads(runner.compiled_artifact_path.read_text())["program"]
    dependencies = {
        rule["name"]: set(_dependencies(rule["expr"])) for rule in program["derived"]
    }
    affected = {
        ITEMIZES.split("#input.")[1],
        "individual_who_does_not_elect_to_itemize_deductions_for_taxable_year",
    }
    while more := {name for name, deps in dependencies.items() if deps & affected} - affected:
        affected.update(more)
    assert {"taxable_income", "income_tax_before_credits", "income_tax"} <= affected
    concepts = {m.concept_id for m in mappings}
    expected = {
        concept for concept in concepts
        if any(
            target.split("#")[-1] in affected
            for target in engine_targets_for_concepts([concept], "axiom", mappings)
        )
    }
    assert {c for c in concepts if _needs_axiom_tax_itemization_choice((c,))} == expected


def test_engine_care_credit_is_independent_of_requested_concepts(tax_program):
    runner, _ = tax_program
    family = Case(
        case_id="co-parent", period="2026", metadata=_colorado_filer().metadata,
        facts={Concepts.CHILDCARE_EXPENSES: 3_000},
        entities=(
            Entity("parent", "person", facts={
                Concepts.HOUSEHOLD_RELATION: "HeadOfHousehold",
                Concepts.PERSON_AGE: 40,
                Concepts.YEARLY_EARNED_INCOME: 20_000,
            }),
            Entity("child", "person", facts={
                Concepts.HOUSEHOLD_RELATION: "Child", Concepts.PERSON_AGE: 5,
            }),
        ),
    )
    credits = []
    for concepts in [(Concepts.CDCC,), (Concepts.CDCC, Concepts.FEDERAL_INCOME_TAX)]:
        cases = _prepare_cases_for_engines([family], {"axiom", "policyengine"}, concepts)
        [result] = runner.run_cases(cases, list(concepts))
        assert not result.errors
        credits.append(result.values["us:statutes/26/21#cdcc"])
    assert credits == [0, 0]


def test_engine_runner_returns_every_supported_tax_target(tax_program):
    from axiom_oracles.comparison.mappings import engine_targets_for_concepts

    runner, mappings = tax_program
    concepts = [m.concept_id for m in mappings]
    targets = set(engine_targets_for_concepts(concepts, "axiom", mappings))
    # AGI is the one federal concept mapped to no Axiom output.
    unmapped = {
        c for c in concepts if not engine_targets_for_concepts([c], "axiom", mappings)
    }
    assert unmapped == {"us:tax/federal-income-tax#agi"}
    concepts = [c for c in concepts if c not in unmapped]
    [result] = runner.run_cases([_prepared(concepts)], concepts)
    assert not result.errors, result.errors
    assert targets <= result.values.keys()
    chosen = result.raw["candidates"][result.raw["selected_candidate"]]["raw"]
    [component] = chosen["aggregation"]["components"]
    assert component["entity_id"] == "person-1"
    assert set(engine_targets_for_concepts([Concepts.EMPLOYEE_FICA], "axiom")) <= (
        component["values"].keys()
    )


def test_engine_selected_payroll_reaches_full_evidence(tax_program, monkeypatch):
    runner, _ = tax_program
    monkeypatch.setattr(runner, "record_all_outputs", True)
    case = replace(_colorado_filer(), entities=tuple(
        Entity(role, "person", facts={
            Concepts.HOUSEHOLD_RELATION: role,
            Concepts.PERSON_AGE: 40,
            Concepts.YEARLY_EARNED_INCOME: wages,
        })
        for role, wages in (("Head", 200_000), ("Spouse", 10_000))
    ))
    concepts = (Concepts.EMPLOYEE_FICA, Concepts.FEDERAL_INCOME_TAX)
    cases = _prepare_cases_for_engines([case], {"axiom"}, concepts)
    [result] = runner.run_cases(cases, list(concepts))
    assert not result.errors, result.errors
    [attached] = _attach_axiom_outputs(cases, [result], concepts)
    components = attached.metadata["axiom_result_aggregation_applied"]["components"]
    oasdi = "us:statutes/26/3101/a#oasdi_wage_tax"
    assert {c["entity_id"]: c["values"][oasdi] for c in components} == {
        "Head": 11_439, "Spouse": 620,
    }


def test_engine_employer_payroll_taxes_cap_each_filers_wages(tax_program):
    """26 USC 3111(a) and (b), with the 3121(a)(1) base applied per filer."""
    runner, _ = tax_program
    concepts = (
        Concepts.EMPLOYER_OASDI, Concepts.EMPLOYER_MEDICARE, Concepts.EMPLOYEE_OASDI,
    )
    cases = [
        replace(_colorado_filer(), case_id="-".join(map(str, wages)), entities=tuple(
            Entity(role, "person", facts={
                Concepts.HOUSEHOLD_RELATION: role,
                Concepts.PERSON_AGE: 40,
                Concepts.YEARLY_EARNED_INCOME: amount,
            })
            for role, amount in zip(("Head", "Spouse"), wages)
        ))
        for wages in WAGES
    ]
    results = runner.run_cases(
        _prepare_cases_for_engines(cases, {"axiom"}, concepts), list(concepts)
    )
    for case, result in zip(cases, results, strict=True):
        assert not result.errors, result.errors
        wages = [int(w) for w in case.case_id.split("-")]
        oasdi = 0.062 * sum(min(w, 184_500) for w in wages)
        medicare = 0.0145 * sum(wages)
        assert result.values[
            "us:statutes/26/3111/a#employer_oasdi_excise_tax"
        ] == pytest.approx(oasdi)
        assert result.values[
            "us:statutes/26/3111/b#hospital_insurance_employer_tax"
        ] == pytest.approx(medicare)
        assert result.values["us:statutes/26/3101/a#oasdi_wage_tax"] == pytest.approx(oasdi)


def test_engine_names_a_missing_output_and_computes_the_rest(tax_program):
    runner, _ = tax_program
    missing = "us:tax/federal-income-tax#agi"
    concepts = [Concepts.FEDERAL_INCOME_TAX, missing]
    [result] = runner.run_cases([_prepared(concepts)], concepts)
    [alone] = runner.run_cases([_prepared(concepts[:1])], concepts[:1])
    [error] = result.errors
    assert f"does not hold requested output `{missing}`" in error
    assert result.values[INCOME_TAX] == alone.values[INCOME_TAX]
    assert not alone.errors


def test_engine_rejects_an_unfiltered_missing_output(tax_program):
    runner, _ = tax_program
    missing = "us:statutes/26/3111/a#not_a_rule"
    request = runner._execution_request(Case("missing", "2026"), [missing])
    process = runner._execute_engine(
        [str(runner.binary_path), "run-compiled", "--artifact", str(runner.compiled_artifact_path)],
        input=json.dumps(request), text=True, capture_output=True, check=False,
    )
    assert process.returncode != 0
    assert f"unknown derived output: {missing}" in process.stderr
