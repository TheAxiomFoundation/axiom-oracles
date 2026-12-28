"""Offline tests for UI comparison execution, receipts and v2 coverage."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from axiom_oracles import pinned_artifacts
from axiom_oracles.engine_identity import engine_receipt
from axiom_oracles.engine_publication import is_axiom_report
from axiom_oracles.rulespec_fixture_engine import FixtureEngineError
from scripts import generate_state_ui_grid as grid
from scripts import run_comparison as registry

PINS = (
    "policyengine-us==2.224.31",
    "policyengine-core==3.49.8",
    "spm-calculator==1.1.0",
)
MODULE = "us-ut:policies/ui"


@pytest.fixture
def config():
    return registry._load_comparison("ut-ui-grid")


@pytest.fixture
def params(config):
    return config["runner"]["parameters"]


class Simulation:
    """Echo a supplied input for amounts, without modeling any benefit rule."""

    def __init__(self, *, situation):
        (self.person,) = situation["people"].values()
        self.state = situation["households"]["h"]["state_code"]["2026"]
        self.prefix = self.state.lower() + "_ui_"

    def calculate(self, name, period):
        assert period == "2026"
        assert name in {self.prefix + key for key in [*grid.OUTPUTS, "weekly_payable"]}
        if name.endswith("monetarily_eligible"):
            return [True]
        value = self.person[self.prefix + "gross_weekly_earnings"][period]
        return SimpleNamespace(values=[value])


def test_pending_grid_has_no_agreement_or_engine(
    config, params, monkeypatch, tmp_path, capsys
):
    def forbidden(*args):
        pytest.fail("pending UI outputs must not resolve Axiom checkouts")

    monkeypatch.setattr(registry, "_state_ui_grid_engine", forbidden)
    seen = []

    def simulate(*, situation):
        seen.append(situation)
        return Simulation(situation=situation)

    report = grid.generate(config, "UT", simulation_cls=simulate)
    assert report["schema_version"] == "axiom.comparison_report.v2"
    assert report["case_count"] == len(params["grid"]) == len(seen)
    assert report["summary"] == {
        "output_coverage": "0 of 4 outputs compared",
        "comparison_count": 0,
        "match_count": 0,
        "mismatch_count": 0,
    }
    assert report["mismatches"] == report["aggregates"] == []
    assert not is_axiom_report(report)
    for row, case, situation in zip(report["cases"], params["grid"], seen, strict=True):
        assert situation["households"]["h"] == {
            "members": ["claimant"],
            "state_code": {"2026": "UT"},
        }
        assert situation["people"] == {
            "claimant": {
                f"ut_ui_{key}": {"2026": case.get(key, 0)} for key in grid.INPUTS
            }
        }
        earnings = case.get("gross_weekly_earnings", 0)
        assert row["outputs"] == {
            key: {
                "policyengine": True if key == "monetarily_eligible" else earnings,
                "axiom_status": "not encoded",
            }
            for key in grid.OUTPUTS
        }
        assert row["policyengine_diagnostics"] == {"weekly_payable": earnings}
    path = tmp_path / "grid.json"
    path.write_text(json.dumps(report))
    provenance = registry._build_run_provenance(config, "state-ui-grid", path)
    assert "rulespecs" not in provenance and "engine" not in provenance
    assert (
        provenance["oracle"]
        == report["provenance"]["oracle"]
        == {
            "name": "policyengine",
            "policyengine_us": "2.224.31",
            "policyengine_core": "3.49.8",
            "spm_calculator": "1.1.0",
        }
    )
    registry._stamp_report_provenance(path, provenance)
    assert (
        registry._adapt_to_v2(path, "state-ui-grid", config, suite=config["name"])[
            "cases"
        ]
        == report["cases"]
    )
    registry._print_summary(path)
    printed = capsys.readouterr().out
    assert "0 of 4 outputs compared" in printed
    assert "%" not in printed and "agreement" not in printed.lower()


@pytest.mark.parametrize("field,value", [("period", "2025"), ("state", "NV")])
def test_rejects_other_state_or_period(config, params, field, value):
    params[field] = value
    with pytest.raises(ValueError, match="UT.*2026"):
        grid.validate_config(config, "UT")


def test_state_is_selected_by_the_suite(config, params):
    config["name"] = "nv-ui-grid"
    params["state"] = "NV"
    for output in params["outputs"].values():
        output["policyengine_variable"] = output["policyengine_variable"].replace(
            "ut_", "nv_"
        )
    params["diagnostics"]["weekly_payable"] = "nv_ui_weekly_payable"
    report = grid.generate(config, "NV", simulation_cls=Simulation)
    assert report["cases"][0]["inputs"]["state_code"] == "NV"


def test_reads_the_configured_variable(config, params):
    params["outputs"]["max_weeks"]["policyengine_variable"] = "ut_ui_other_duration"

    class AlternateSimulation(Simulation):
        def calculate(self, name, period):
            if name == "ut_ui_other_duration":
                return [17]
            return super().calculate(name, period)

    report = grid.generate(config, "UT", simulation_cls=AlternateSimulation)
    assert report["cases"][0]["outputs"]["max_weeks"]["policyengine"] == 17


def test_unknown_output_or_mapping_key_fails(config, params):
    params["outputs"]["unknown"] = {}
    with pytest.raises(ValueError, match="unknown"):
        grid.validate_config(config, "UT")
    del params["outputs"]["unknown"]
    params["outputs"]["max_weeks"]["axiom_ouptut"] = "oops"
    with pytest.raises(ValueError, match="unknown"):
        grid.validate_config(config, "UT")


@pytest.mark.parametrize("legal_id", [None, "max_weeks", "", "us-nv:policies/ui#weeks"])
def test_mapped_output_requires_a_legal_id(config, params, legal_id):
    entry = params["outputs"]["max_weeks"]
    entry.update(axiom_output=legal_id, status="mapped")
    with pytest.raises(ValueError, match="axiom_output"):
        grid.validate_config(config, "UT")


@pytest.mark.parametrize(
    "override",
    [
        {"state": "NV"},
        {"period": "2025"},
        {"quarters_with_wages": 2.5},
        {"gross_weekly_earnings": 0.001},
        {"high_quarter_wages": 1},
        {"base_period_wages": 1, "high_quarter_wages": 1, "quarters_with_wages": 2},
    ],
)
def test_rejects_invalid_records_before_simulation(config, params, override):
    params["grid"][0].update(override)
    with pytest.raises(ValueError):
        grid.generate(config, "UT", simulation_cls=lambda **_: pytest.fail())


def test_policyengine_errors_are_fatal(config, monkeypatch):
    monkeypatch.setitem(sys.modules, "policyengine_us", None)
    with pytest.raises(ImportError):
        grid.generate(config, "UT")

    def missing(self, variable, period):
        raise KeyError(variable)

    monkeypatch.setattr(Simulation, "calculate", missing)
    with pytest.raises(KeyError, match="ut_ui_monetarily_eligible"):
        grid.generate(config, "UT", simulation_cls=Simulation)


@pytest.mark.parametrize("result", [[], [True, False], [None], [float("nan")]])
def test_requires_one_valid_policyengine_observation(config, monkeypatch, result):
    monkeypatch.setattr(Simulation, "calculate", lambda *args: result)
    with pytest.raises(ValueError):
        grid.generate(config, "UT", simulation_cls=Simulation)


def _map_outputs(params):
    params["grid"] = params["grid"][:1]
    params["axiom_inputs"] = {key: f"{MODULE}#input.{key}" for key in grid.INPUTS}
    for key in ("monetarily_eligible", "max_weeks"):
        entry = params["outputs"][key]
        del entry["status"]
        entry["axiom_output"] = f"{MODULE}#{key}"


def test_live_mapping_uses_receipted_engine_and_excludes_pending(
    config,
    params,
    tmp_path,
    fake_rules_engine,
):
    _map_outputs(params)
    root = tmp_path / "rulespec-us"
    program = root / "us-ut/policies/ui.yaml"
    program.parent.mkdir(parents=True)
    program.write_text("{}")
    rules = {
        f"{MODULE}#monetarily_eligible": {
            "eq": [params["axiom_inputs"]["quarters_with_wages"], 0]
        },
        f"{MODULE}#max_weeks": {"const": 1},
    }
    binary = fake_rules_engine(
        {"derived": [{"id": key, "entity": "Person"} for key in rules]}, rules
    )
    report = grid.generate(
        config,
        "UT",
        simulation_cls=Simulation,
        rulespec_root=root,
        engine_binary=binary,
    )
    assert report["provenance"]["engine"] == {
        **engine_receipt(binary),
        "binary": binary.name,
        "binary_path": binary.name,
    }
    assert report["summary"] == {
        "output_coverage": "2 of 4 outputs compared",
        "comparison_count": 2,
        "match_count": 1,
        "mismatch_count": 1,
    }
    assert report["mismatches"] == report["cases"][0]["mismatches"]
    assert report["mismatches"][0]["concept"] == f"{MODULE}#max_weeks"
    (request,) = fake_rules_engine.requests()
    assert set(request["queries"][0]["outputs"]) == set(rules)
    assert {i["name"] for i in request["dataset"]["inputs"]} == set(
        params["axiom_inputs"].values()
    )
    assert {i["entity"] for i in request["dataset"]["inputs"]} == {"Person"}


@pytest.mark.parametrize("missing", ["module", "output"])
def test_missing_module_or_output_fails_closed(
    config, params, tmp_path, fake_rules_engine, missing
):
    _map_outputs(params)
    root = tmp_path / "rulespec-us"
    binary = fake_rules_engine({}, {})
    message = "expected exactly one RuleSpec program"
    if missing == "output":
        program = root / "us-ut/policies/ui.yaml"
        program.parent.mkdir(parents=True)
        program.write_text("{}")
        message = "does not define"
    with pytest.raises(FixtureEngineError, match=message):
        grid.generate(
            config,
            "UT",
            simulation_cls=Simulation,
            rulespec_root=root,
            engine_binary=binary,
        )


def test_isolated_command_uses_only_the_three_wheels(config, monkeypatch, tmp_path):
    root = registry.REPO_ROOT
    output = tmp_path / "out.json"
    versions = dict(pin.split("==") for pin in PINS)
    monkeypatch.setattr(grid, "version", versions.__getitem__)
    monkeypatch.setitem(
        sys.modules, "policyengine_us", SimpleNamespace(Simulation=Simulation)
    )
    requirements = []
    for pin in PINS:
        artifact = pinned_artifacts.lookup(*pin.split("=="))
        assert artifact.found_in == "PyPI JSON API, 2026-12-14"
        path = pinned_artifacts.cache_path(artifact).resolve().as_uri()
        requirements.extend(["--with", f"{artifact.name} @ {path}"])

    def run(cmd, *, check, cwd):
        assert check and cwd == root
        source = Path(cmd[-1])
        assert cmd == [
            "uv",
            "run",
            "--python",
            "3.14",
            "--no-project",
            "--isolated",
            "--with-editable",
            str(root),
            *requirements,
            "python",
            str(root / "scripts/generate_state_ui_grid.py"),
            "--state",
            "UT",
            "--output",
            str(source),
        ]
        assert not source.exists()
        assert grid.main(cmd[-4:]) == 0

    monkeypatch.setattr(registry.subprocess, "run", run)
    registry.RUNNERS["state-ui-grid"](config["runner"], output)
    report = json.loads(output.read_text())
    assert report["suite"] == "ut-ui-grid"
    assert report["summary"]["output_coverage"] == "0 of 4 outputs compared"
    assert "_engine_receipt" not in config["runner"]
    assert registry._pe_oracle_with_args(registry._resolve_pe_oracle_pins({})) == [
        "--with",
        "policyengine==4.18.9",
        "--with",
        pinned_artifacts.requirement("policyengine-us==1.752.2"),
        "--with",
        "policyengine-core==3.28.0",
        "--with",
        "spm-calculator==0.3.1",
    ]


def test_overridden_pins_and_provenance_use_the_same_versions(params):
    params.update(policyengine_us_version="2.3.4", policyengine_core_version="3.4.5")
    assert registry._state_ui_grid_pins(params) == (
        "policyengine-us==2.3.4",
        "policyengine-core==3.4.5",
        PINS[-1],
    )
    assert registry._state_ui_grid_oracle(params)["policyengine_us"] == "2.3.4"
    del params["policyengine_core_version"]
    with pytest.raises(ValueError, match="explicit"):
        registry._state_ui_grid_pins(params)


def test_mapped_runner_stamps_actual_paths_and_receipt(
    config,
    params,
    monkeypatch,
    tmp_path,
    fake_rules_engine,
):
    _map_outputs(params)
    root = tmp_path / "rulespec-us"
    binary = fake_rules_engine({}, {})
    receipt = engine_receipt(binary)
    monkeypatch.setattr(registry, "_state_ui_grid_engine", lambda p: (root, receipt))

    def run(cmd, *, check, cwd):
        assert cmd[-4:] == [
            "--rulespec-root",
            str(root),
            "--engine-binary",
            str(binary),
        ]
        Path(cmd[cmd.index("--output") + 1]).write_text("{}")

    output = tmp_path / "out.json"
    monkeypatch.setattr(registry.subprocess, "run", run)
    registry._run_state_ui_grid(config["runner"], output)
    assert config["runner"]["_engine_receipt"] == receipt
    assert params["rulespec_roots"] == [str(root)]
