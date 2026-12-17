"""Keep sanity expectations paired with their cases through preparation."""

from dataclasses import replace
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner
from hypothesis import given, settings, strategies as st

from axiom_oracles import Concepts, EngineResult, cli
from axiom_oracles.adapters.axiom import generic_inputs
from axiom_oracles.adapters.axiom.runner import AXIOM_INPUT_RECORD_OVERLAYS_METADATA_KEY
from axiom_oracles.sanity import SanityFixture, fixture_to_case, load_fixtures


@pytest.fixture
def runner_calls(monkeypatch):
    calls = {}

    class FakeRunner:
        def __init__(self, engine, *args, **kwargs):
            self.engine = engine
            calls[engine] = []

        def run_cases(self, cases, variables):
            calls[self.engine].append([case.case_id for case in cases])
            results = []
            for case in cases:
                eligible = not any(
                    person.fact(Concepts.YEARLY_EARNED_INCOME)
                    for person in case.entities_of_kind("person")
                )
                results.append(
                    EngineResult(self.engine, case.case_id, {variables[0]: eligible})
                )
            return results

    monkeypatch.setattr(cli, "_build_runner", FakeRunner)
    return calls


def _fixture(name, state, earnings, expected):
    return {
        "id": name,
        "facts": {
            "household": {"state_code": state},
            "members": [{"age": 30, "yearly_earned_income": earnings}],
        },
        "expected": {"axiom": expected, "policyengine": expected},
    }


def _run(tmp_path, fixtures, *options):
    path = tmp_path / "snap.fixtures.yaml"
    config = {
        "concept": Concepts.SNAP_ELIGIBLE,
        "period": "2026-01",
        "fixtures": fixtures,
    }
    path.write_text(yaml.safe_dump(config))
    return CliRunner().invoke(cli.cli, ["sanity", str(path), *options])


def _assert_summary(result, checks, failed, lines):
    assert result.exit_code == (1 if failed else 0), result.output
    assert f"Total checks: {checks}; failed: {failed}" in result.output.splitlines()
    assert [
        line.strip() for line in result.output.splitlines() if line.startswith("  ")
    ] == lines


def _passed(name, value):
    outcome = f"got={value} expected={value}"
    return [f"[PASS] {name}", f"ok  axiom: {outcome}", f"ok  policyengine: {outcome}"]


def _filtered(name, state):
    error = f"ERROR case was filtered out before the engines ran (state: {state})"
    return [f"[FAIL] {name}", f"FAIL axiom: {error}", f"FAIL policyengine: {error}"]


@pytest.mark.parametrize(
    ("states", "fips", "filtered"),
    [
        (("CA", "CO", "CO"), None, "a"),
        (("CO", "CA", "CO"), None, "b"),
        (("CO", "CO", "CA"), None, "c"),
        (("CA", "CA", "CA"), None, "abc"),
        (("CO", "CO", "CO"), None, ""),
        (("CA", "CO", "CO"), "06", "bc"),
        (("CO", "CA", "CO"), "06", "ac"),
        (("CA", "CA", "CA"), "06", ""),
    ],
)
def test_state_filter_keeps_fixture_identity(
    tmp_path, runner_calls, monkeypatch, states, fips, filtered
):
    fixtures = [
        _fixture("a", states[0], 0, True),
        _fixture("b", states[1], 200000, False),
        _fixture("c", states[2], 0, True),
    ]
    options = []
    if fips:
        program = tmp_path / "compiled.json"
        program.write_text("{}")
        monkeypatch.setattr(
            generic_inputs, "attach_generic_inputs", lambda cases, **kwargs: cases
        )
        options = [
            "--axiom-compiled-program",
            str(program),
            "--jurisdiction-fips",
            fips,
        ]

    result = _run(tmp_path, fixtures, *options)

    ids = [f"sanity-{name}" for name in "abc" if name not in filtered]
    assert runner_calls == {"axiom": [ids], "policyengine": [ids]}
    lines = []
    for name, state, expected in zip("abc", states, (True, False, True), strict=True):
        if name in filtered:
            lines.extend(_filtered(name, state))
        else:
            lines.extend(_passed(name, expected))
    _assert_summary(result, 6, 2 * len(filtered), lines)


def test_wrong_expectation_cannot_pass_on_next_result(tmp_path, runner_calls):
    fixtures = [_fixture("a", "CA", 200000, True), _fixture("b", "CO", 0, True)]
    result = _run(tmp_path, fixtures)

    assert runner_calls == {"axiom": [["sanity-b"]], "policyengine": [["sanity-b"]]}
    _assert_summary(result, 4, 2, _filtered("a", "CA") + _passed("b", True))


def test_check_declared_engines_only_even_when_filtered(tmp_path, runner_calls):
    fixtures = [_fixture("a", "CA", 0, True), _fixture("b", "CO", 200000, False)]
    del fixtures[0]["expected"]["policyengine"]
    del fixtures[1]["expected"]["axiom"]
    result = _run(tmp_path, fixtures)

    assert runner_calls == {"axiom": [["sanity-b"]], "policyengine": [["sanity-b"]]}
    _assert_summary(
        result,
        2,
        1,
        [
            "[FAIL] a",
            "FAIL axiom: ERROR case was filtered out before the engines ran "
            "(state: CA)",
            "[PASS] b",
            "ok  policyengine: got=False expected=False",
        ],
    )


def test_missing_engine_result_fails(tmp_path, runner_calls, monkeypatch):
    build = cli._build_runner

    class SkipFirstCase:
        def __init__(self, *args, **kwargs):
            self.runner = build(*args, **kwargs)

        def run_cases(self, cases, variables):
            return self.runner.run_cases(cases[1:], variables)

    monkeypatch.setattr(cli, "_build_runner", SkipFirstCase)
    fixtures = [_fixture("a", "CO", 0, True), _fixture("b", "CO", 200000, False)]
    result = _run(tmp_path, fixtures)

    missing = [
        "[FAIL] a",
        "FAIL axiom: ERROR no result returned",
        "FAIL policyengine: ERROR no result returned",
    ]
    _assert_summary(result, 4, 2, missing + _passed("b", False))


@pytest.mark.parametrize("expected", [{}, {"axiom": True}])
def test_run_that_checks_nothing_fails(tmp_path, runner_calls, expected):
    fixture = {**_fixture("a", "CO", 0, True), "expected": expected}
    result = _run(tmp_path, [fixture], "--left", "policyengine")

    assert result.exit_code == 2
    assert "Total checks: 0; failed: 0" in result.output
    assert "Nothing was checked" in result.output


def test_duplicate_fixture_id_fails_before_building_runners(tmp_path, runner_calls):
    fixtures = [_fixture("a", "CA", 0, True), _fixture("a", "CO", 200000, False)]
    result = _run(tmp_path, fixtures)

    assert runner_calls == {}
    assert result.exit_code == 1
    assert result.output.strip() == "Error: Duplicate fixture id 'a'"


@pytest.mark.parametrize(
    ("extra_id", "error"),
    [
        ("sanity-a", "Duplicate prepared case id 'sanity-a'"),
        ("unexpected", "Unknown prepared case id 'unexpected'"),
    ],
)
def test_extra_cases_fail_before_execution(
    tmp_path, runner_calls, monkeypatch, extra_id, error
):
    def expand(cases, *args, **kwargs):
        return [*cases, replace(cases[0], case_id=extra_id)]

    monkeypatch.setattr(cli, "_prepare_cases_for_engines", expand)
    result = _run(tmp_path, [_fixture("a", "CO", 0, True)])

    assert not any(runner_calls.values())
    assert result.exit_code == 1
    assert result.output.strip() == f"Error: {error}"


def test_tax_itemization_preserves_case_ids():
    concept = Concepts.FEDERAL_INCOME_TAX
    cases = [
        fixture_to_case(
            SanityFixture(description="", **_fixture(name, "CO", 0, True)),
            concept=concept,
            period="2026",
        )
        for name in ("a", "b")
    ]
    prepared = cli._prepare_cases_for_engines(
        cases, {"axiom", "policyengine"}, (concept,)
    )

    assert [case.case_id for case in prepared] == [case.case_id for case in cases]
    assert all(
        case.metadata[AXIOM_INPUT_RECORD_OVERLAYS_METADATA_KEY] for case in prepared
    )


@pytest.mark.parametrize("output", ["known", "unknown", "absent"])
@settings(deadline=None)
@given(st.booleans(), st.booleans())
def test_snap_sanity_qualified_california_outputs(output, reverse, extra):
    from axiom_oracles.adapters.axiom.runner import _output_value, _remap_output_aliases

    path = Path(__file__).parents[1] / "comparisons/ca-snap-ecps.fixtures.yaml"
    _, _, fixtures = load_fixtures(path)
    expected = {f"sanity-{f.id}": f.expected["axiom"] for f in fixtures}

    class Runner:
        def __init__(self, engine, *args, **kwargs):
            self.engine = engine

        def run_cases(self, cases, variables):
            results = []
            for case in cases:
                name = "us:example#snap_eligible" if self.engine == "axiom" else "is_snap_eligible"
                values = {name: expected[case.case_id]}
                if output != "known":
                    values = {"eligible" if extra else "other": expected[case.case_id]}
                    if output == "unknown":
                        values[name] = _output_value({"kind": "judgment", "outcome": "unknown"})
                elif extra:
                    values["eligible"] = not expected[case.case_id]
                result = EngineResult(self.engine, case.case_id, values)
                if self.engine == "axiom":
                    result = _remap_output_aliases(result, {"snap_eligible": name})
                results.append(result)
            return results

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(cli, "_build_runner", Runner)
        patch.setattr(cli, "_prepare_cases_for_engines", lambda cases, *a, **kw: cases)
        options = ["--left", "policyengine", "--right", "axiom"] if reverse else []
        result = CliRunner().invoke(cli.cli, ["sanity", str(path), *options])
    if output == "unknown":
        assert result.exit_code == 1, result.output
        assert result.output.count("engine returned no value") == 4
        assert "Total checks: 4; failed: 4" in result.output
        return
    assert result.exit_code == 0, result.output
    assert result.output.count("[PASS]") == 4
    assert "Total checks: 4; failed: 0" in result.output


def test_snap_legacy_engine_selection():
    assert cli._wants_snap(("us:statutes/7/2014/o#snap_eligible",))


def test_snap_policyengine_target_precedes_fragment(tmp_path, monkeypatch):
    class Runner:
        def __init__(self, engine, *args, **kwargs):
            self.engine = engine

        def run_cases(self, cases, variables):
            values = {"snap_eligible": True, "is_snap_eligible": True, "eligible": False}
            return [EngineResult(self.engine, case.case_id, values) for case in cases]

    monkeypatch.setattr(cli, "_build_runner", Runner)
    monkeypatch.setattr(cli, "_prepare_cases_for_engines", lambda cases, *a, **kw: cases)
    result = _run(tmp_path, [_fixture("test", "CA", 0, True)])
    _assert_summary(result, 2, 0, _passed("test", True))


def test_snap_alias_is_not_an_extra_trace_output():
    from axiom_oracles.core.case import Case

    result = EngineResult("axiom", 1, {
        "us:statutes/7/2014/o#snap_eligible": True, "us:other#snap_eligible": False,
    })
    [case] = cli._attach_axiom_outputs([Case(1, "2026-01")], [result], (Concepts.SNAP_ELIGIBLE,))
    assert case.metadata["axiom_all_outputs"] == {"us:other#snap_eligible": False}
