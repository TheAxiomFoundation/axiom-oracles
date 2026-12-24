"""An output the Axiom engine ran and left without a value says so (#761).

The engine's response contract lets a judgment be ``undetermined``. Such an
output used to come back with no value and no reason, which reads like an output
nobody asked for. It is not an engine error either: the case's other outputs are
fine, and the comparison still judges them.

These tests use a fake engine that answers the way the contract allows. It says
``undetermined`` when a judgment reads an input the case leaves out. The real
engine refuses the whole case instead, and that stays an engine error
(``test_an_engine_error_is_the_only_reason_when_the_engine_failed``). Its own
silent case is an answer that leaves a requested output out.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner
from hypothesis import example, given, settings
from hypothesis import strategies as st

from axiom_oracles import cli
from axiom_oracles.adapters.axiom.runner import AxiomRulesRunner
from axiom_oracles.comparison.comparator import Comparator
from axiom_oracles.comparison.mappings import ProgramMapping
from axiom_oracles.comparison.report import (
    ComparisonReportAccumulator,
    build_comparison_report,
)
from axiom_oracles.conformance.attestation import attest
from axiom_oracles.core.case import Case, Concepts
from axiom_oracles.core.results import EngineResult

ELIGIBLE = "us:made/up#eligible"
FEE = "us:made/up#fee"
RELIEF = "us:made/up#relief"
ABSENT = "us:made/up#absent"
INCOME = "us:made/up#input.income"


def _undetermined(output: str) -> str:
    return f"the Axiom engine ran requested output `{output}` and left it undetermined"


def _unanswered(output: str) -> str:
    return (
        f"the Axiom engine's answer gives requested output `{output}` no value for "
        "the queried entity"
    )


def _absent(output: str) -> str:
    return (
        f"the compiled Axiom program does not hold requested output `{output}`, "
        "so no module it imports defines it"
    )


def _scalar(value):
    return {"kind": "scalar", "value": {"kind": "integer", "value": value}}


def _judgment(outcome):
    return {"kind": "judgment", "outcome": outcome}


def _three_valued(request, query, output):
    """A made-up program: ``eligible`` needs the case's income, ``fee`` doesn't."""
    if output.endswith("eligible"):
        incomes = [
            record["value"]["value"]
            for record in request["dataset"]["inputs"]
            if record["name"] == INCOME and record["entity_id"] == query["entity_id"]
        ]
        if not incomes:
            return _judgment("undetermined")
        return _judgment("holds" if incomes[0] <= 1_000 else "not_holds")
    return _scalar(7)


def _engine(program, answer, trace=None, fail=None):
    """A fake CLI. ``answer`` gives each output's value, or None to leave it out."""
    held = {rule.get("id") or rule["name"] for rule in program}

    def fake_run(args, **kwargs):
        if args[1] in ("compile", "compile-composed"):
            Path(args[args.index("--output") + 1]).write_text(
                json.dumps({"program": {"derived": program, "parameters": []}})
            )
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
        request = json.loads(kwargs["input"])
        if fail:
            return subprocess.CompletedProcess(args, 1, stdout="", stderr=fail)
        results = []
        for query in request["queries"]:
            assert set(query["outputs"]) <= held
            outputs = {
                output: answer(request, query, output) for output in query["outputs"]
            }
            results.append(
                {
                    "entity_id": query["entity_id"],
                    "outputs": {k: v for k, v in outputs.items() if v is not None},
                    "trace": trace or {},
                }
            )
        return subprocess.CompletedProcess(
            args, 0, stdout=json.dumps({"results": results}), stderr=""
        )

    return fake_run


def _rules(*outputs):
    return [{"id": output, "name": output.split("#")[1]} for output in outputs]


def _runner(tmp_path, answer=_three_valued, program=None, **options):
    engine = {key: options.pop(key) for key in ("trace", "fail") if key in options}
    return AxiomRulesRunner(
        program_path=tmp_path / "program.yaml",
        binary_path=tmp_path / "axiom-rules",
        subprocess_run=_engine(program or _rules(ELIGIBLE, FEE), answer, **engine),
        **options,
    )


def _case(case_id="case", income=None, **metadata):
    inputs = {} if income is None else {INCOME: income}
    return Case(
        case_id=case_id, period="2026", metadata={"axiom_inputs": inputs, **metadata}
    )


def _mapping(name, target, comparison="eligibility", peer=None):
    return ProgramMapping(
        standard=f"us:test#{name}",
        description=name.capitalize(),
        category="tax",
        comparison=comparison,
        targets={"axiom": target, "policyengine": peer or name},
    )


MAPPINGS = [_mapping("eligible", ELIGIBLE), _mapping("fee", FEE, "amount")]


def _report(cases, left, right, mappings=MAPPINGS, **options):
    return build_comparison_report(
        suite_name="made-up",
        population="synthetic",
        locales=set(),
        scope=None,
        cases=cases,
        mappings=mappings,
        comparisons=Comparator(mappings).compare(left, right),
        **options,
    )


def _peer(case_id="case", eligible=True, fee=7):
    return EngineResult("policyengine", case_id, {"eligible": eligible, "fee": fee})


# --- the runner -----------------------------------------------------------


def test_the_result_names_the_undetermined_output_and_keeps_the_other(tmp_path):
    """The case leaves out the input one output needs, and gives no error."""
    results = _runner(tmp_path).run_cases(
        [_case("short"), _case("full", income=500)], [ELIGIBLE, FEE]
    )

    assert [(r.values, r.errors, r.undetermined) for r in results] == [
        ({ELIGIBLE: None, FEE: 7}, (), {ELIGIBLE: _undetermined(ELIGIBLE)}),
        ({ELIGIBLE: True, FEE: 7}, (), {}),
    ]


def test_an_answer_without_the_output_says_that_and_not_undetermined(tmp_path):
    """Newer engines answer another entity's rule per member, outside ``outputs``."""
    [result] = _runner(
        tmp_path,
        lambda request, query, output: None if output == FEE else _judgment("holds"),
    ).run_cases([_case()], [ELIGIBLE, FEE])

    assert result.values == {ELIGIBLE: True}
    assert result.errors == ()
    assert result.undetermined == {FEE: _unanswered(FEE)}


@pytest.mark.parametrize(
    ("rule", "requested"),
    [
        ({"name": "eligible"}, "us:tax/oracle-bridge#eligible"),
        ({"id": ELIGIBLE, "name": "eligible"}, "eligible"),
    ],
)
def test_the_reason_uses_the_name_that_was_requested(tmp_path, rule, requested):
    """An alias queries another name (#296). The comparator looks up this one."""
    [result] = _runner(tmp_path, program=[rule]).run_cases([_case()], [requested])

    assert result.undetermined == {requested: _undetermined(requested)}


def test_the_selected_candidate_keeps_its_undetermined_output(tmp_path):
    """Two elections: the chosen one leaves ``relief`` open, the other does not."""

    def answer(request, query, output):
        [chosen] = [
            record["value"]["value"]
            for record in request["dataset"]["inputs"]
            if record["name"] == "us:made/up#input.election"
        ]
        if output == RELIEF:
            return _judgment("undetermined" if chosen == 1 else "holds")
        return _scalar(chosen)

    def overlay(value):
        return [
            {
                "name": "us:made/up#input.election",
                "entity": "TaxUnit",
                "entity_id": "tax_unit",
                "value": value,
            }
        ]

    case = _case(
        axiom_input_record_overlays=[overlay(2), overlay(1)],
        axiom_result_selection={"strategy": "min", "output": FEE},
    )
    [result] = _runner(tmp_path, answer, _rules(RELIEF, FEE)).run_cases(
        [case], [RELIEF, FEE]
    )

    assert result.raw["selected_candidate"] == 1
    assert result.values == {RELIEF: None, FEE: 1}
    assert (result.errors, result.undetermined) == (
        (),
        {RELIEF: _undetermined(RELIEF)},
    )


def test_only_requested_outputs_are_reported(tmp_path):
    """Full evidence reads intermediates from the trace. Nobody asked for those."""
    [result] = _runner(
        tmp_path,
        record_all_outputs=True,
        trace={"us:made/up#step": _judgment("undetermined")},
    ).run_cases([_case(income=1)], [ELIGIBLE])

    assert result.values == {"us:made/up#step": None, ELIGIBLE: True}
    assert result.undetermined == {}


def test_a_selection_output_nobody_requested_is_not_reported(tmp_path):
    case = _case(axiom_result_selection={"strategy": "min", "output": ELIGIBLE})

    [result] = _runner(tmp_path).run_cases([case], [FEE])

    assert (result.values, result.errors) == ({ELIGIBLE: None, FEE: 7}, ())
    assert result.undetermined == {}


def test_an_engine_error_is_the_only_reason_when_the_engine_failed(tmp_path):
    """The pinned engines answer a left-out input this way, for the whole case."""
    [result] = _runner(tmp_path, fail="missing input `income`").run_cases(
        [_case()], [ELIGIBLE, FEE]
    )

    assert (result.values, result.errors) == ({}, ("missing input `income`",))
    assert result.undetermined == {}


def test_an_output_the_program_lacks_stays_an_error_beside_it(tmp_path):
    [result] = _runner(tmp_path).run_cases([_case()], [ELIGIBLE, ABSENT, FEE])

    assert result.values == {ELIGIBLE: None, FEE: 7}
    assert result.errors == (_absent(ABSENT),)
    assert result.undetermined == {ELIGIBLE: _undetermined(ELIGIBLE)}


def test_each_summed_case_still_reports_its_unsummed_output(tmp_path):
    case = _case(
        axiom_result_aggregation={
            "strategy": "sum",
            "entity_ids_by_output": {FEE: ["head", "spouse"]},
        }
    )

    [result] = _runner(tmp_path).run_cases([case], [ELIGIBLE, FEE])

    assert (result.values, result.errors) == ({ELIGIBLE: None, FEE: 14}, ())
    assert result.undetermined == {ELIGIBLE: _undetermined(ELIGIBLE)}


ANSWERS = {
    "value": (_scalar(3), 3),
    "holds": (_judgment("holds"), True),
    "not_holds": (_judgment("not_holds"), False),
    "undetermined": (_judgment("undetermined"), None),
    "null": ({"kind": "scalar", "value": None}, None),
    "left out": (None, None),
}


@settings(max_examples=200, deadline=None, derandomize=True)
@given(
    kinds=st.lists(
        st.sampled_from([*ANSWERS, "not in the program"]), min_size=1, max_size=5
    ),
    full_evidence=st.booleans(),
    count=st.integers(1, 3),
)
@example(["undetermined", "value"], False, 1)
@example(["left out", "not in the program", "null"], True, 2)
def test_every_requested_output_has_a_value_or_one_reason(
    tmp_path_factory, kinds, full_evidence, count
):
    """A value, an error, or a reason that is not an error: exactly one of them."""
    names = {f"us:made/up#output_{index}": kind for index, kind in enumerate(kinds)}
    held = [name for name, kind in names.items() if kind in ANSWERS]
    runner = _runner(
        tmp_path_factory.mktemp("answers"),
        lambda request, query, output: ANSWERS[names[output]][0],
        # A program that lists no rules leaves the judgement to the engine.
        _rules(*held, FEE),
        record_all_outputs=full_evidence,
        # The trace has a value for every name. It must never be the answer.
        trace={name: _scalar(99) for name in names},
    )

    results = runner.run_cases([_case(f"case-{i}") for i in range(count)], list(names))

    for result in results:
        for name, kind in names.items():
            value = result.values.get(name)
            assert value == (ANSWERS[kind][1] if kind in ANSWERS else None)
            reasons = [error for error in result.errors if f"`{name}`" in error]
            if name in result.undetermined:
                reasons.append(result.undetermined[name])
            assert reasons == {
                "undetermined": [_undetermined(name)],
                "null": [_undetermined(name)],
                "left out": [_unanswered(name)],
                "not in the program": [_absent(name)],
            }.get(kind, [])


# --- the trace is evidence and never an answer -----------------------------

STEP = "us:made/up#step"


def _silent_on(silent, value=_scalar(5)):
    return lambda request, query, output: None if output == silent else value


@pytest.mark.parametrize("silence", ["left out", "null"])
def test_a_trace_entry_does_not_answer_a_requested_output(tmp_path, silence):
    """The outside review's example, for a single case and for a batch."""
    runner = _runner(
        tmp_path,
        _silent_on(FEE) if silence == "left out" else _silent_on(None, "null"),
        record_all_outputs=True,
        trace={FEE: _scalar(7), STEP: _scalar(3)},
    )

    for result in runner.run_cases([_case("a"), _case("b")], [FEE]):
        assert result.values == {STEP: 3}
        assert (result.errors, result.undetermined) == ((), {FEE: _unanswered(FEE)})


@pytest.mark.parametrize(
    ("rule", "requested"),
    [
        ({"id": FEE, "name": "fee"}, "fee"),
        ({"name": "fee"}, FEE),
    ],
)
# Cases with unequal numbers of candidates run one by one, the others in batches.
@pytest.mark.parametrize("candidates", [(0, 0), (2, 2), (2, 0)])
def test_a_trace_entry_under_either_name_does_not_answer_an_alias(
    tmp_path, rule, requested, candidates
):
    queried = rule.get("id") or rule["name"]
    cases = [
        _case(
            f"case-{index}",
            axiom_input_record_overlays=[[]] * count,
            axiom_result_selection={"strategy": "min", "output": ELIGIBLE},
        )
        for index, count in enumerate(candidates)
    ]

    results = _runner(
        tmp_path,
        _silent_on(queried),
        [rule, *_rules(ELIGIBLE)],
        record_all_outputs=True,
        trace={queried: _scalar(7), requested: _scalar(8), STEP: _scalar(3)},
    ).run_cases(cases, [requested, ELIGIBLE])

    for result in results:
        assert result.values == {STEP: 3, ELIGIBLE: 5}
        assert result.errors == ()
        assert result.undetermined == {requested: _unanswered(requested)}


def test_an_alias_stays_unanswered_when_another_case_fails(tmp_path):
    """The runner reruns the other cases alone, on a path of its own."""
    answer = _engine([{"id": FEE, "name": "fee"}], _silent_on(FEE), {"fee": _scalar(8)})

    def engine(args, **kwargs):
        if args[1] == "run-compiled":
            for query in json.loads(kwargs["input"])["queries"]:
                if query["entity_id"].endswith("::broken"):
                    error = f"missing input `x` for entity `{query['entity_id']}`"
                    return subprocess.CompletedProcess(args, 1, stdout="", stderr=error)
        return answer(args, **kwargs)

    runner = AxiomRulesRunner(
        program_path=tmp_path / "program.yaml",
        binary_path=tmp_path / "axiom-rules",
        subprocess_run=engine,
        record_all_outputs=True,
    )
    cases = [_case("a"), _case("b", axiom_entity_id="broken"), _case("c")]

    first, broken, last = runner.run_cases(cases, ["fee"])

    assert broken.errors and not broken.undetermined
    for result in (first, last):
        assert (result.values, result.errors) == ({}, ())
        assert result.undetermined == {"fee": _unanswered("fee")}


def test_a_trace_entry_does_not_choose_a_candidate(tmp_path):
    case = _case(
        axiom_input_record_overlays=[[], []],
        axiom_result_selection={"strategy": "min", "output": FEE},
    )

    [result] = _runner(
        tmp_path, _silent_on(FEE), record_all_outputs=True, trace={FEE: _scalar(7)}
    ).run_cases([case], [ELIGIBLE])

    assert result.values == {}
    assert result.errors == (
        f"Axiom candidate selection found no numeric '{FEE}' result.",
    )


def test_a_trace_entry_does_not_answer_beside_a_sum(tmp_path):
    """``fee`` is summed and answered. ``eligible`` is neither, only traced, and
    the trace stays with the entity it belongs to."""
    case = _case(
        axiom_result_aggregation={
            "strategy": "sum",
            "entity_ids_by_output": {FEE: ["head", "spouse"]},
        }
    )

    [result] = _runner(
        tmp_path,
        _silent_on(ELIGIBLE),
        record_all_outputs=True,
        trace={ELIGIBLE: _judgment("holds"), FEE: _scalar(9), STEP: _scalar(3)},
    ).run_cases([case], [ELIGIBLE, FEE])

    assert (result.values, result.errors) == ({FEE: 10, STEP: 3}, ())
    assert result.undetermined == {ELIGIBLE: _unanswered(ELIGIBLE)}
    assert result.raw["aggregation"]["components"] == [
        {"entity_id": entity, "values": {ELIGIBLE: True, FEE: 5, STEP: 3}}
        for entity in ("head", "spouse")
    ]


def test_a_trace_entry_does_not_answer_an_output_the_program_lacks(tmp_path):
    [result] = _runner(
        tmp_path, record_all_outputs=True, trace={ABSENT: _scalar(7)}
    ).run_cases([_case(income=1)], [ELIGIBLE, ABSENT])

    assert result.values == {ELIGIBLE: True}
    assert result.errors == (_absent(ABSENT),)


def test_full_evidence_does_not_change_the_verdict_or_the_credit(tmp_path):
    reports = []
    for full_evidence in (False, True):
        left = _runner(
            tmp_path,
            _silent_on(FEE, _judgment("holds")),
            record_all_outputs=full_evidence,
            trace={FEE: _scalar(7)},
        ).run_cases([_case()], [ELIGIBLE, FEE])
        reports.append(_report([_case()], left, [_peer()]))

    assert reports[0] == reports[1]
    summary = reports[1]["summary"]
    assert (summary["match_count"], summary["mismatch_count"]) == (1, 1)
    assert summary["undetermined_count"] == 1
    credited = {row["variable"] for row in reports[1]["attestation"]["outputs"]}
    assert ELIGIBLE in credited and FEE not in credited


# --- the comparator and the report ----------------------------------------


def test_the_pair_shows_the_reason_and_the_other_pair_is_judged(tmp_path):
    """The test the issue asks for, through the runner, comparator and report.
    The fake engine leaves the judgment undetermined; see the module's note."""
    cases = [_case("short"), _case("full", income=500)]
    left = _runner(tmp_path).run_cases(cases, [ELIGIBLE, FEE])

    report = _report(cases, left, [_peer("short"), _peer("full")])

    summary = report["summary"]
    assert (summary["match_count"], summary["mismatch_count"]) == (3, 1)
    assert (summary["error_count"], summary["errors_by_engine"]) == (0, {})
    assert "engine_error_count" not in summary
    assert summary["undetermined_count"] == 1
    [row] = report["mismatches"]
    assert (row["case_id"], row["concept"]) == ("short", "us:test#eligible")
    assert (row["kind"], row["left"], row["right"]) == ("missing_left", None, True)
    assert "error" not in row
    assert row["undetermined"] == {
        "engine": "axiom",
        "side": "left",
        "outputs": {ELIGIBLE: _undetermined(ELIGIBLE)},
    }
    assert report["undetermined"] == [
        {
            "case_id": "short",
            "side": "left",
            "engine": "axiom",
            "concept": "us:test#eligible",
            "output": ELIGIBLE,
            "reason": _undetermined(ELIGIBLE),
        }
    ]
    [short, full] = report["cases"]
    assert short["mismatches"][0]["undetermined"] == row["undetermined"]
    assert [match["concept"] for match in short["matches"]] == ["us:test#fee"]
    assert (short["left_errors"], short["match_rate"]) == ([], 50)
    assert full["mismatches"] == []


def test_the_other_side_rides_along():
    reasons = {"axiom": {ELIGIBLE: "open here"}, "policyengine": {"eligible": "there"}}
    left, right = (
        EngineResult(engine, "case", {output: None}, undetermined=undetermined)
        for engine, undetermined in reasons.items()
        for output in undetermined
    )

    report = _report([_case()], [left], [right], MAPPINGS[:1])
    [flipped] = _report([_case()], [right], [left], MAPPINGS[:1])["mismatches"]

    [row] = report["mismatches"]
    assert row["kind"] == "missing_both"
    first = {"engine": "axiom", "side": "left", "outputs": reasons["axiom"]}
    second = {
        "engine": "policyengine",
        "side": "right",
        "outputs": reasons["policyengine"],
    }
    assert row["undetermined"] == {**first, "other_side": second}
    assert flipped["undetermined"]["engine"] == "policyengine"
    assert report["summary"]["undetermined_count"] == 2
    assert [row["side"] for row in report["undetermined"]] == ["left", "right"]


def test_the_right_side_alone_is_named():
    right = EngineResult("axiom", "case", {ELIGIBLE: None}, undetermined={ELIGIBLE: "r"})

    [row] = _report([_case()], [_peer()], [right], MAPPINGS[:1])["mismatches"]

    assert row["kind"] == "missing_right"
    assert row["undetermined"] == {
        "engine": "axiom",
        "side": "right",
        "outputs": {ELIGIBLE: "r"},
    }


def test_a_sum_names_only_the_term_without_a_value():
    mapping = _mapping("total", [FEE, RELIEF], "amount", peer="total")
    left = EngineResult(
        "axiom",
        "case",
        {FEE: 7, RELIEF: None},
        undetermined={RELIEF: "open", FEE: "stale, it has a value", ABSENT: "other"},
    )

    [row] = _report(
        [_case()], [left], [EngineResult("policyengine", "case", {"total": 7})], [mapping]
    )["mismatches"]

    assert (row["kind"], row["left"]) == ("missing_left", None)
    assert row["undetermined"]["outputs"] == {RELIEF: "open"}


def test_an_engine_error_still_marks_every_pair_and_keeps_both_reasons(tmp_path):
    """The comparator tells them apart: one is the case's, one is the pair's."""
    mappings = [*MAPPINGS, _mapping("absent", ABSENT)]
    left = _runner(tmp_path).run_cases([_case()], [ELIGIBLE, FEE, ABSENT])

    report = _report(
        [_case()],
        left,
        [EngineResult("policyengine", "case", {"eligible": 1, "fee": 7, "absent": 1})],
        mappings,
    )

    rows = {row["concept"]: row for row in report["mismatches"]}
    assert {row["kind"] for row in rows.values()} == {"engine_error"}
    assert len(rows) == 3
    assert all(row["error"]["messages"] == [_absent(ABSENT)] for row in rows.values())
    assert [name for name, row in rows.items() if "undetermined" in row] == [
        "us:test#eligible"
    ]
    assert report["summary"]["engine_error_count"] == 3
    assert report["summary"]["undetermined_count"] == 1


def test_a_missing_value_without_a_reason_gets_none():
    """No engine explained it, so the report must not claim one did."""
    left = EngineResult("axiom", "case", {FEE: 7})

    report = _report([_case()], [left], [_peer()])

    [row] = report["mismatches"]
    assert row["kind"] == "missing_left"
    assert "undetermined" not in row
    assert "undetermined" not in report["cases"][0]["mismatches"][0]
    assert "undetermined" not in report
    assert "undetermined_count" not in report["summary"]


def _one_output_report(
    pairs, concept="us:test#eligible", start=0, comparison="eligibility"
):
    """A report on one concept, given both engines' values."""
    cases = [_case(start + index) for index in range(len(pairs))]
    sides = [
        [
            EngineResult(
                engine,
                case.case_id,
                {name: values[side]},
                undetermined={name: "open"} if values[side] is None else {},
            )
            for case, values in zip(cases, pairs, strict=True)
        ]
        for side, (engine, name) in enumerate(
            (("axiom", ELIGIBLE), ("policyengine", "eligible"))
        )
    ]
    mapping = replace(MAPPINGS[0], standard=concept, comparison=comparison)
    return _report(cases, *sides, [mapping])


def _flags(left, right):
    report = _one_output_report(list(zip(left, right, strict=True)))
    return [flag["code"] for flag in report["aggregates"][0]["quality_flags"]], report


@pytest.mark.parametrize(
    ("left", "right", "codes"),
    [
        # No answer is not a "False" answer, and it convicts nobody.
        ([None, None], [True, True], ["no_values"]),
        ([None, None], [True, False], ["no_values"]),
        ([True, True], [None, None], ["no_values"]),
        ([None, None], [None, None], ["no_values"]),
        # With one answer there is an outcome to describe, as before.
        ([None, False], [True, True], ["left_always_false", "right_always_true"]),
        ([False, False], [True, False], ["left_always_false"]),
        ([True, False], [True, False], []),
    ],
)
def test_an_engine_without_values_is_not_called_always_false(left, right, codes):
    found, report = _flags(left, right)

    assert found == codes
    if codes == ["no_values"]:
        [flag] = report["aggregates"][0]["quality_flags"]
        silent = [
            side
            for side, values in (("left", left), ("right", right))
            if values == [None, None]
        ]
        assert f"No value from the {' and '.join(silent)} engine" in flag["message"]


def _shards(*values):
    value = st.sampled_from([None, *values])
    return st.lists(st.tuples(value, value), min_size=1, max_size=3)


def _assert_merged_is_whole(first, second, *concept):
    whole = _one_output_report(first + second, concept[0], 0, *concept[1:])
    shards = [
        _one_output_report(first, concept[0], 0, *concept[1:]),
        _one_output_report(second, concept[0], len(first), *concept[1:]),
    ]

    merged = _script("merge_shard_reports").merge(shards)

    assert merged["aggregates"] == whole["aggregates"]


@pytest.mark.parametrize("concept", [Concepts.SNAP_ELIGIBLE, "us:test#eligible"])
@settings(max_examples=60, deadline=None)
@given(first=_shards(True, False), second=_shards(True, False))
# One engine gave no value in the first shard, and False in the second one.
@example([(None, True)], [(False, True)])
# Neither gave one in the first shard, and one did in the second.
@example([(None, None)], [(None, True)])
@example([(None, True)], [(True, True)])
@example([(True, True)], [(None, True)])
@example([(False, True)], [(False, True)])
def test_merged_shards_have_the_alarms_of_the_whole_run(concept, first, second):
    """An alarm speaks for every case. Merging kept the first shard's rates and
    alarms for every eligibility concept outside SNAP."""
    _assert_merged_is_whole(first, second, concept)


@pytest.mark.parametrize("concept", [Concepts.SNAP_BENEFIT, "us:test#fee"])
@settings(max_examples=60, deadline=None)
@given(first=_shards(0, 100, 250), second=_shards(0, 100, 250))
@example([(100, 0)], [(100, 100)])
def test_merged_shards_have_the_amounts_and_rates_of_the_whole_run(
    concept, first, second
):
    """The rows of every tax kept the first shard's match rate and sums."""
    _assert_merged_is_whole(first, second, concept, "amount")


@pytest.mark.parametrize("concept", [Concepts.SNAP_BENEFIT, "us:test#fee"])
@pytest.mark.parametrize(
    ("first", "second", "total"),
    [(None, None, None), (None, 10, None), (10, None, None), (10, 0, 10)],
)
def test_a_sum_a_shard_did_not_take_stays_unknown(concept, first, second, total):
    """The native tax reports write null for these sums. That is not 0."""
    sums = ("left_weighted_sum", "right_weighted_sum", "weighted_difference")
    shards = []
    for start, value in enumerate((first, second)):
        shard = _one_output_report([(1, 1)], concept, start, "amount")
        shard["aggregates"][0].update(dict.fromkeys(sums, value))
        shards.append(shard)

    [row] = _script("merge_shard_reports").merge(shards)["aggregates"]

    assert [row[key] for key in sums] == [total] * 3


def test_a_concept_nobody_compared_raises_no_alarm():
    """A shard can hold a concept's row and no comparison for it."""
    shards = [_one_output_report([(True, True)], start=start) for start in range(2)]
    for shard in shards:
        for key, value in shard["aggregates"][0].items():
            if key.endswith(("_count", "_weight")):
                shard["aggregates"][0][key] = 0 * value

    [row] = _script("merge_shard_reports").merge(shards)["aggregates"]

    assert (row["comparison_count"], row["quality_flags"]) == (0, [])


def test_undetermined_outputs_are_not_attested_or_counted_as_errors(tmp_path):
    cases = [_case("short"), _case("full", income=500)]
    left = _runner(tmp_path).run_cases(cases, [ELIGIBLE, FEE])

    report = _report(cases, left, [_peer("short"), _peer("full")])

    attested = {
        (row["engine"], row["variable"]): row["comparisons"]
        for row in report["attestation"]["outputs"]
    }
    assert attested[("axiom", ELIGIBLE)] == 1
    assert attested[("axiom", FEE)] == 2
    assert report["attestation"]["error_count"] == 0
    assert not [p for p in attest(report, oracle="policyengine").problems if "error" in p]


@pytest.mark.parametrize("batch", [1, 3])
def test_a_streamed_report_writes_the_same_bytes(tmp_path, batch):
    cases = [_case(f"case-{i}", income=None if i % 2 else 5) for i in range(3)]
    left = _runner(tmp_path).run_cases(cases, [ELIGIBLE, FEE])
    right = [_peer(case.case_id) for case in cases]
    written = []
    for name, rows in (("memory", None), ("streamed", tmp_path / "rows/cases.jsonl")):
        accumulator = ComparisonReportAccumulator(
            suite_name="made-up",
            population="synthetic",
            locales=set(),
            scope=None,
            mappings=MAPPINGS,
            case_rows_path=rows,
            include_inputs=True,
        )
        for start in range(0, len(cases), batch):
            part = slice(start, start + batch)
            accumulator.add_batch(
                cases[part], Comparator(MAPPINGS).compare(left[part], right[part])
            )
        accumulator.write_json(tmp_path / f"{name}.json")
        written.append((tmp_path / f"{name}.json").read_bytes())

    assert written[0] == written[1]
    report = json.loads(written[0])
    assert [row["case_id"] for row in report["undetermined"]] == ["case-1"]
    assert report["summary"]["undetermined_count"] == 1


# --- readers, with new reports and with old ones ---------------------------


def _script(name):
    path = Path(__file__).resolve().parents[1] / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"undetermined_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def shards(tmp_path):
    """One report from before the field existed, and two with it."""
    runner = _runner(tmp_path)
    reports = []
    for index, income in enumerate((5, None, None)):
        cases = [_case(f"case-{index}", income=income)]
        left = runner.run_cases(cases, [ELIGIBLE, FEE])
        reports.append(_report(cases, left, [_peer(f"case-{index}")]))
    assert ["undetermined" in report for report in reports] == [False, True, True]
    return reports


@pytest.mark.parametrize("order", [(0, 1, 2), (2, 1, 0), (1, 0, 2)])
def test_merged_shards_keep_every_reason(shards, order):
    merged = _script("merge_shard_reports").merge([shards[i] for i in order])

    assert merged["summary"]["undetermined_count"] == 2
    assert sorted(row["case_id"] for row in merged["undetermined"]) == [
        "case-1",
        "case-2",
    ]
    assert merged["summary"]["mismatch_count"] == 2


def test_merged_shards_without_the_field_keep_their_shape(shards):
    # A count of 0 says the same as none.
    shards[0]["summary"].update(engine_error_count=0, undetermined_count=0)

    merged = _script("merge_shard_reports").merge([shards[0]])

    assert "undetermined" not in merged
    assert not {"undetermined_count", "engine_error_count"} & merged["summary"].keys()


@pytest.mark.parametrize("with_cases", [True, False])
def test_the_console_shows_the_reason(shards, capsys, with_cases):
    report = shards[1] if with_cases else {**shards[1], "cases": []}

    cli._echo_comparison_report(report)

    printed = capsys.readouterr().out
    assert f"Eligible{':' if with_cases else ''} None != True" in printed
    assert f"None != True ({_undetermined(ELIGIBLE)})" in printed
    assert "Without a value: 1 output(s); the mismatch rows say why\n" in printed


def test_the_console_shows_both_reasons(capsys):
    left = EngineResult("axiom", "case", {}, undetermined={ELIGIBLE: "open here"})
    right = EngineResult("policyengine", "case", {}, undetermined={"eligible": "there"})

    cli._echo_comparison_report(_report([_case()], [left], [right], MAPPINGS[:1]))

    printed = capsys.readouterr().out
    assert "Eligible: None != None (open here; there)" in printed
    # Two outputs and one mismatch, so the line may not call each a mismatch.
    assert "mismatches: 1" in printed and "Without a value: 2 output(s)" in printed


def test_the_console_reads_an_old_report_as_before(shards, capsys):
    """An old report has the missing value and none of the new keys."""
    old = json.loads(json.dumps(shards[1]))
    del old["undetermined"], old["summary"]["undetermined_count"]
    for row in (old["mismatches"][0], old["cases"][0]["mismatches"][0]):
        del row["undetermined"]

    cli._echo_comparison_report(old)

    printed = capsys.readouterr().out
    assert "  Eligible: None != True\n" in printed
    assert "ndetermined" not in printed and "Without a value" not in printed


@pytest.mark.parametrize(
    ("values", "reasons", "line"),
    [
        # The output's own reason, not the names of the values.
        ({"target": None}, {"target": "left open"}, "ERROR left open"),
        # Another value of the result must not stand in for it.
        ({"target": None, "other": True}, {"target": "left open"}, "ERROR left open"),
        ({"other": True}, {"target": "not answered"}, "ERROR not answered"),
        # An engine error comes first, as before.
        (
            {"target": None},
            {},
            "ERROR engine returned no value for the requested concept "
            "(values=['target'])",
        ),
    ],
)
def test_sanity_says_why_an_engine_gave_no_value(
    tmp_path, monkeypatch, values, reasons, line
):
    target = cli.mappings_by_concept()[Concepts.SNAP_ELIGIBLE].target_for_engine("axiom")

    class FakeRunner:
        def __init__(self, engine, *args, **kwargs):
            self.engine = engine

        def run_cases(self, cases, variables):
            def named(mapping):
                return {target if k == "target" else k: v for k, v in mapping.items()}

            return [
                EngineResult(
                    self.engine,
                    case.case_id,
                    named(values),
                    undetermined=named(reasons),
                )
                for case in cases
            ]

    monkeypatch.setattr(cli, "_build_runner", FakeRunner)
    path = tmp_path / "snap.fixtures.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "concept": Concepts.SNAP_ELIGIBLE,
                "period": "2026-01",
                "fixtures": [
                    {
                        "id": "one",
                        "facts": {
                            "household": {"state_code": "CO"},
                            "members": [{"age": 30, "yearly_earned_income": 0}],
                        },
                        "expected": {"axiom": True},
                    }
                ],
            }
        )
    )

    result = CliRunner().invoke(cli.cli, ["sanity", str(path)])

    assert result.exit_code == 1, result.output
    assert f"FAIL axiom: {line}" in result.output.replace(f"'{target}'", "'target'")
