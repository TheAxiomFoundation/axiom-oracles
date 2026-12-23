"""Exercise the registry -> compare CLI boundary without population or engine I/O."""

import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml
from click.testing import CliRunner
from hypothesis import given, settings, strategies as st

import axiom_oracles.cli as cli
from axiom_oracles.core.case import Concepts
from axiom_oracles.core.geography import (
    GeographyScope,
    scope_contains,
    scope_intersection,
)
from axiom_oracles.core.results import EngineResult
from axiom_oracles.populations.populace_us import PopulaceUsCaseLoader
from axiom_oracles.suites import us_mfs
from test_axiom_itemization_selection import _colorado_filer
from test_populace_us_population import FakeMicrosimulation
from test_run_comparison import _capture_compare_cmd, load_run_comparison_module

CO = GeographyScope("census_state", "08")


def _itemizing_lanes():
    registry = load_run_comparison_module()
    for path in sorted(registry.COMPARISONS_DIR.glob("*.yaml")):
        if path.name.endswith(".fixtures.yaml"):
            continue
        runner = yaml.safe_load(path.read_text()).get("runner", {})
        if runner.get("type") != "axiom-oracles-compare":
            continue
        params = runner["parameters"]
        if "axiom" not in (params["left"], params["right"]):
            continue
        concepts = tuple(registry._concept_args(params)[1::2])
        if cli._needs_axiom_tax_itemization_choice(concepts):
            yield path.stem


@pytest.fixture
def lane(monkeypatch, tmp_path):
    registry = load_run_comparison_module()
    calls = _capture_compare_cmd(monkeypatch, registry)
    binary = tmp_path / "target/release/axiom-rules-engine"
    binary.parent.mkdir(parents=True)
    binary.touch()
    monkeypatch.setattr(registry, "_resolve_path", lambda *args: tmp_path)
    monkeypatch.setattr(registry, "_expand_path", lambda raw: binary)
    monkeypatch.setattr(registry, "_ensure_composed_axiom_program", lambda *args: None)
    monkeypatch.setattr(cli, "_require_taxsim_law_year", lambda *args: None)
    monkeypatch.delenv("AXIOM_RULESPEC_PROGRAM", raising=False)

    def invoke(name, **overrides):
        runner = registry._load_comparison(name)["runner"]
        runner["parameters"].update(overrides)
        registry._run_axiom_oracles_compare(runner, tmp_path / "report.json")
        cmd = calls[-1]
        return CliRunner().invoke(cli.compare, cmd[cmd.index("compare") + 1 :])

    return invoke


@pytest.mark.parametrize("name", _itemizing_lanes())
def test_registered_itemization_scope(name, lane, monkeypatch):
    load = Mock(return_value=([], None))
    monkeypatch.setattr(cli, "_load_population", load)
    result = lane(name)
    assert "No cases found" in result.output, result.exception
    load.assert_called_once()
    params = load.call_args.kwargs
    scope = params["scope"]
    # The MFS suite itself declares the scope of every synthetic return.
    if (
        params["population"] == "synthetic"
        and params["suite_name"] == us_mfs.SUITE_NAME
    ):
        scope = scope_intersection(scope, us_mfs.US_MFS_SCOPE)
    assert scope and scope_contains(CO, scope)


def _fake_runner(engine, *args, **kwargs):
    def run_cases(cases, concepts):
        values = dict.fromkeys(cli.engine_targets_for_concepts(concepts, engine), 0)
        return [EngineResult(engine, case.case_id, values) for case in cases]

    return SimpleNamespace(run_cases=run_cases)


@pytest.fixture
def mixed_population(monkeypatch):
    sim = FakeMicrosimulation("synthetic")
    sim.household_data["state_fips"] = [8, 25]
    monkeypatch.setattr(
        PopulaceUsCaseLoader, "_build_microsimulation_and_dataset", lambda *args: (sim, None)
    )
    monkeypatch.setattr(cli, "_build_runner", _fake_runner)
    return sim


@pytest.mark.parametrize(
    "name",
    [
        "co-state-income-tax-ecps",
        "co-state-income-tax-taxsim",
        "co-tax-intersection-taxsim",
    ],
)
def test_colorado_selection_and_count(name, lane, mixed_population, tmp_path):
    unscoped = lane(name, jurisdiction_fips=None)
    assert unscoped.exit_code == 1
    assert "1 of 2 cases lack Colorado scope" in unscoped.output
    result = lane(name)
    assert result.exit_code == 0, result.output
    report = json.loads((tmp_path / "report.json").read_text())
    assert report["scope"] == CO.as_dict()
    [case] = report["cases"]
    assert case["case_id"] == "ecps-tax-unit-1001"
    assert ("matches" in case) == (name == "co-state-income-tax-ecps")


def test_snap_samples_nationally_then_filters(
    lane, mixed_population, tmp_path, monkeypatch
):
    from axiom_oracles.adapters.axiom import generic_inputs

    monkeypatch.setattr(
        generic_inputs, "attach_generic_inputs", lambda cases, **kw: cases
    )
    load = Mock(wraps=cli.load_populace_us_cases)
    monkeypatch.setattr(cli, "load_populace_us_cases", load)
    result = lane("ma-snap-ecps", sample_size=2)
    assert result.exit_code == 0, result.output
    assert mixed_population.subsample_size == 2
    assert load.call_args.kwargs["scope"] == GeographyScope("country", "US")
    report = json.loads((tmp_path / "report.json").read_text())
    assert report["scope"] == {"type": "country", "geoid": "US"}
    assert [c["case_id"] for c in report["cases"]] == ["ecps-202"]


@settings(max_examples=15, deadline=None)
@given(states=st.permutations(["06", "08", "25", "08"]), size=st.integers(0, 3))
def test_synthetic_filters_before_sampling(states, size):
    cases = [
        replace(
            _colorado_filer(),
            case_id=i,
            metadata={"scope": GeographyScope("census_state", state).as_dict()},
        )
        for i, state in enumerate(states)
    ]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(cli, "load_suite", lambda name: cases)
        patch.setattr(cli, "_build_runner", _fake_runner)
        result = CliRunner().invoke(
            cli.compare,
            [
                "policyengine",
                "axiom",
                "--population",
                "synthetic",
                "--sample-size",
                str(size),
                "--concept",
                Concepts.CTC,
                "--jurisdiction-fips",
                "08",
                "--json",
            ],
        )
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["scope"] == CO.as_dict()
    assert [c["case_id"] for c in report["cases"]] == [
        i for i, state in enumerate(states) if state == "08"
    ][: size or None]
