import hashlib
import importlib.util
import json
import math
import os
import subprocess
import sys
import tempfile
import types
from itertools import permutations
from pathlib import Path
from types import SimpleNamespace

import pytest
from hypothesis import example, given, settings, strategies as st

from axiom_oracles import pinned_artifacts


def assert_pe_companion_pinned(cmd):
    """A `uv run` that installs PolicyEngine-US must also pin spm-calculator."""
    assert any(
        arg.startswith(("policyengine-us==", "policyengine-us @ ")) for arg in cmd
    ), cmd
    assert cmd[cmd.index("spm-calculator==0.3.1") - 1] == "--with", cmd


def load_run_comparison_module():
    module_path = Path(__file__).parents[1] / "scripts" / "run_comparison.py"
    spec = importlib.util.spec_from_file_location("run_comparison", module_path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def load_script_module(name: str):
    module_path = Path(__file__).parents[1] / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, module_path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_al_income_tax_2025_registry_dispatch_preserves_pending_reference_report(
    monkeypatch, tmp_path
):
    run_comparison = load_run_comparison_module()
    config = run_comparison._load_comparison("al-income-tax-2025-ecps")
    assert config["ci"] == "manual"
    assert "dashboard" not in config
    assert config["selector"]["report"] == (
        "reports/al-income-tax-2025-three-way.json"
    )
    runner = config["runner"]
    runner["parameters"]["rulespec_root"] = str(tmp_path / "absent-rulespec-us")
    output = tmp_path / ".registry-staging.tmp"
    payload = {
        "axiom_legs": {"policyengine": {"status": "pending_module"}},
        "provenance": {"reference_sha256": "a" * 64, "rulespecs": []},
    }

    def fake_run(cmd, *, check, cwd):
        assert check is True
        assert cwd == run_comparison.REPO_ROOT
        assert cmd[0] == run_comparison.sys.executable
        assert cmd[1].endswith("scripts/generate_al_income_tax_2025.py")
        assert cmd[cmd.index("--rulespec-root") + 1] == str(
            tmp_path / "absent-rulespec-us"
        )
        assert Path(cmd[cmd.index("--reference-dir") + 1]).is_absolute()
        report = Path(cmd[cmd.index("--output") + 1])
        assert report == tmp_path / "al-income-tax-2025-three-way.json"
        report.write_text(json.dumps(payload))
        Path(cmd[cmd.index("--markdown-output") + 1]).write_text("Pending module.\n")

    monkeypatch.setattr(run_comparison.subprocess, "run", fake_run)
    run_comparison.RUNNERS[runner["type"]](runner, output)

    assert json.loads(output.read_text()) == payload
    assert (tmp_path / "al-income-tax-2025-three-way.md").read_text() == (
        "Pending module.\n"
    )


def test_al_income_tax_2025_registry_does_not_reuse_report_on_generator_failure(
    monkeypatch, tmp_path
):
    run_comparison = load_run_comparison_module()
    config = run_comparison._load_comparison("al-income-tax-2025-ecps")
    (tmp_path / "al-income-tax-2025-three-way.json").write_text('{"stale": true}')
    output = tmp_path / ".registry-staging.tmp"

    def fail(cmd, **kwargs):
        raise subprocess.CalledProcessError(1, cmd)

    monkeypatch.setattr(run_comparison.subprocess, "run", fail)
    with pytest.raises(subprocess.CalledProcessError):
        run_comparison.RUNNERS[config["runner"]["type"]](config["runner"], output)
    assert not output.exists()


@pytest.mark.parametrize(
    "producer_engine",
    [
        {},
        {
            "status_by_federal_feed": {
                "policyengine": "pending_module",
                "taxsim": "pending_module",
            }
        },
    ],
)
def test_al_income_tax_2025_provenance_never_stamps_an_unexecuted_engine(
    producer_engine, tmp_path
):
    run_comparison = load_run_comparison_module()
    output = tmp_path / "al-income-tax-2025-three-way.json"
    reference_oracle = {
        "name": "policyengine-taxsim-saved-releases",
        "policyengine_us": "2.6.17",
        "taxsim_binary_sha256": "0" * 64,
    }
    reference_versions = {"policyengine_us": "2.6.17"}
    output.write_text(json.dumps({
        "engines": {
            "left": "policyengine",
            "right": "taxsim",
            "versions": reference_versions,
        },
        "provenance": {
            "engine": producer_engine,
            "oracle": reference_oracle,
            "rulespecs": [],
        },
    }))

    run_comparison._stamp_report_provenance(
        output,
        {
            "generated_by": "scripts/run_comparison.py::al-income-tax-2025-ecps",
            "generated_at": "2026-09-24T00:00:00Z",
            "engine": {"axiom_rules_engine_version": "unrelated-host-build"},
            "oracle": {"policyengine_us": "unrelated-host-version"},
            "rulespecs": [
                {"repo": "TheAxiomFoundation/rulespec-us", "sha": "a" * 40}
            ],
        },
        preserve_runner_provenance=True,
        engine_from_runner_provenance=True,
    )

    report = json.loads(output.read_text())
    assert report["engines"]["versions"] == reference_versions
    assert report["provenance"]["engine"] == producer_engine
    assert report["provenance"]["oracle"] == reference_oracle
    assert report["provenance"]["rulespecs"] == []
    assert report["provenance"]["registry_run"] == {
        "generated_by": "scripts/run_comparison.py::al-income-tax-2025-ecps",
        "generated_at": "2026-09-24T00:00:00Z",
    }


def test_resolve_path_uses_repo_env_override_when_config_path_is_missing(
    monkeypatch, tmp_path
):
    run_comparison = load_run_comparison_module()
    override = tmp_path / "axiom-encode"
    override.mkdir()
    monkeypatch.setenv("AXIOM_ENCODE_REPO", str(override))

    resolved = run_comparison._resolve_path(
        str(tmp_path / "missing-axiom-encode"), "axiom_encode_repo"
    )

    assert resolved == override.resolve()


def test_tax_ecps_runner_uses_current_python_and_policyengine_us(monkeypatch, tmp_path):
    run_comparison = load_run_comparison_module()
    axiom_encode = tmp_path / "axiom-encode"
    axiom_rules = tmp_path / "axiom-rules-engine"
    rulespec = tmp_path / "workspace" / "rulespec-us"
    axiom_encode.mkdir()
    axiom_rules.mkdir()
    rulespec.mkdir(parents=True)
    output = tmp_path / "report.json"
    calls = []

    monkeypatch.setattr(
        run_comparison, "_ensure_engine_binary", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(
        run_comparison, "_ensure_rulespec_us_checkout", lambda _remote, *_a, **_k: rulespec
    )

    def fake_run(
        cmd, *, check, stdout=None, cwd=None, capture_output=False, text=False,
        env=None, input=None,
    ):
        del check, cwd, capture_output, text
        assert input is None
        if cmd[0] == "git":
            assert cmd[:3] == ["git", "-C", str(rulespec)]
            assert env is not None
            assert not any(key in env for key in (
                "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
                "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                "GIT_CEILING_DIRECTORIES",
            ))
        calls.append(cmd)
        if stdout is not None:
            stdout.write("{}")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(run_comparison.subprocess, "run", fake_run)

    runner_config = {
        "axiom_encode_repo": str(axiom_encode),
        "axiom_rules_repo": str(axiom_rules),
        "rulespec_remote": "https://example.test/rulespec-us.git",
        "parameters": {
            "sample_size": 1000,
            "year": 2026,
            "python": "3.13",
            "surface": "all",
            # No data_folder: Microcosm loads from the pinned HF cache, so the
            # live fiit-ecps.yaml omits the key. Assert --data-folder is then
            # not passed (and note passing a missing dir would SystemExit).
            "pinned": True,
        },
    }
    run_comparison._run_axiom_encode_tax_ecps_compare(runner_config, output)

    cmd = next(command for command in calls if command[0] == "uv")
    # The encoder renamed the former ECPS subcommand; no
    # `tax-ecps-compare` alias survives on axiom-encode main (#296).
    assert "tax-populace-compare" in cmd
    assert "tax-ecps-compare" not in cmd
    # The runner records the temp clone's HEAD before deleting it so
    # provenance can stamp a real rulespec-us SHA (None here: not a git repo).
    assert "_cloned_rulespec_us_sha" in runner_config
    assert cmd[:4] == ["uv", "run", "--python", "3.13"]
    assert "--with-editable" in cmd
    assert str(axiom_encode.resolve()) in cmd
    assert "policyengine==4.11.0" in cmd
    # 1.729.0 is the version the certified pinned Microcosm artifact was built
    # with and clears the harness floor (MIN_POLICYENGINE_US_VERSION 1.723);
    # the old 1.705.16 pin was below the floor and failed hard.
    assert pinned_artifacts.requirement("policyengine-us==1.729.0") in cmd
    assert "policyengine-core==3.26.11" in cmd
    assert_pe_companion_pinned(cmd)
    assert "--data-folder" not in cmd
    assert "--allow-policyengine-us-version" in cmd
    assert "--allow-uncertified-policyengine-data" in cmd
    assert output.read_text() == "{}"


PE_US_1729_SOURCE = (
    "https://github.com/PolicyEngine/policyengine-us/archive/"
    "180410fe35209fb8201378c1b32dadd38051c342.tar.gz"
)


def _tax_ecps_runner_fixture(monkeypatch, tmp_path, *, installed_version="1.729.0"):
    """Run the tax-ecps runner against a fake `uv`; return (calls, envs)."""
    run_comparison = load_run_comparison_module()
    axiom_encode = tmp_path / "axiom-encode"
    axiom_rules = tmp_path / "axiom-rules-engine"
    rulespec = tmp_path / "workspace" / "rulespec-us"
    for path in (axiom_encode, axiom_rules, rulespec):
        path.mkdir(parents=True)
    monkeypatch.setattr(
        run_comparison, "_ensure_engine_binary", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(
        run_comparison, "_ensure_rulespec_us_checkout", lambda _remote, *_a, **_k: rulespec
    )
    calls: list[list[str]] = []
    envs: list[dict | None] = []

    def fake_run(cmd, *, check, stdout=None, cwd=None, capture_output=False,
                 text=False, env=None, input=None):
        del check, cwd, capture_output, text, input
        calls.append(cmd)
        envs.append(env)
        if cmd[0] == "uv" and cmd[-3:-1] == ["python", "-c"]:
            return subprocess.CompletedProcess(
                cmd, 0, stdout=f"{installed_version}\n", stderr=""
            )
        if stdout is not None:
            stdout.write("{}")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(run_comparison.subprocess, "run", fake_run)
    runner_config = {
        "axiom_encode_repo": str(axiom_encode),
        "axiom_rules_repo": str(axiom_rules),
        "rulespec_remote": "https://example.test/rulespec-us.git",
        "parameters": {
            "sample_size": 0,
            "year": 2026,
            "python": "3.13",
            "surface": "all",
            "pinned": True,
            "policyengine_us_version": "1.729.0",
            "policyengine_us_source": PE_US_1729_SOURCE,
        },
    }
    return run_comparison, runner_config, calls, envs


def test_tax_ecps_runner_overlays_this_checkouts_bridge(monkeypatch, tmp_path):
    """tax-populace-compare re-exports axiom_oracles.bridges.tax_populace, so the
    harness must import this checkout's bridge, not axiom-encode's pinned copy."""
    run_comparison, runner_config, calls, envs = _tax_ecps_runner_fixture(
        monkeypatch, tmp_path
    )
    run_comparison._run_axiom_encode_tax_ecps_compare(
        runner_config, tmp_path / "report.json"
    )
    harness_index = next(
        index for index, cmd in enumerate(calls) if "tax-populace-compare" in cmd
    )
    env = envs[harness_index]
    assert env is not None
    assert env["PYTHONPATH"].split(os.pathsep)[0] == str(run_comparison.REPO_ROOT)


def test_tax_ecps_runner_installs_commit_pinned_policyengine_us(monkeypatch, tmp_path):
    run_comparison, runner_config, calls, _envs = _tax_ecps_runner_fixture(
        monkeypatch, tmp_path
    )
    run_comparison._run_axiom_encode_tax_ecps_compare(
        runner_config, tmp_path / "report.json"
    )
    uv_calls = [cmd for cmd in calls if cmd[0] == "uv"]
    # The version pre-flight runs first, in the same environment as the run.
    preflight, harness = uv_calls
    assert preflight[-3:-1] == ["python", "-c"]
    assert "tax-populace-compare" in harness
    requirement = f"policyengine-us @ {PE_US_1729_SOURCE}"
    for cmd in (preflight, harness):
        assert cmd[cmd.index(requirement) - 1] == "--with"
        assert not any(arg.startswith("policyengine-us==") for arg in cmd)
        assert "policyengine==4.11.0" in cmd
        assert "policyengine-core==3.26.11" in cmd
        assert cmd[cmd.index("spm-calculator==0.3.1") - 1] == "--with"
    assert preflight[: preflight.index("python")] == harness[
        : harness.index("axiom-encode", harness.index(requirement))
    ]


def test_tax_ecps_runner_refuses_source_that_installs_another_version(
    monkeypatch, tmp_path
):
    run_comparison, runner_config, calls, _envs = _tax_ecps_runner_fixture(
        monkeypatch, tmp_path, installed_version="1.730.0"
    )
    with pytest.raises(SystemExit, match="1.730.0"):
        run_comparison._run_axiom_encode_tax_ecps_compare(
            runner_config, tmp_path / "report.json"
        )
    assert not any("tax-populace-compare" in cmd for cmd in calls)


@pytest.mark.parametrize(
    "source",
    [
        # Movable refs: a branch, a tag, a short SHA.
        "https://github.com/PolicyEngine/policyengine-us/archive/main.tar.gz",
        "https://github.com/PolicyEngine/policyengine-us/archive/1.729.0.tar.gz",
        "https://github.com/PolicyEngine/policyengine-us/archive/180410fe35.tar.gz",
        # Another repository or host, and a git URL uv would clone at HEAD.
        "https://github.com/someone/policyengine-us/archive/"
        "180410fe35209fb8201378c1b32dadd38051c342.tar.gz",
        "https://example.test/PolicyEngine/policyengine-us/archive/"
        "180410fe35209fb8201378c1b32dadd38051c342.tar.gz",
        "git+https://github.com/PolicyEngine/policyengine-us",
        # Uppercase hex is not the canonical SHA spelling.
        "https://github.com/PolicyEngine/policyengine-us/archive/"
        "180410FE35209FB8201378C1B32DADD38051C342.tar.gz",
        PE_US_1729_SOURCE + "?ref=main",
    ],
)
def test_policyengine_us_source_rejects_movable_or_foreign_refs(source):
    run_comparison = load_run_comparison_module()
    with pytest.raises(SystemExit, match="policyengine_us_source"):
        run_comparison._policyengine_us_source_requirement(source)


def test_policyengine_us_source_accepts_any_full_commit():
    run_comparison = load_run_comparison_module()

    @given(st.text(alphabet="0123456789abcdef", min_size=40, max_size=40))
    def accepts(sha):
        source = (
            f"https://github.com/PolicyEngine/policyengine-us/archive/{sha}.tar.gz"
        )
        assert (
            run_comparison._policyengine_us_source_requirement(source)
            == f"policyengine-us @ {source}"
        )

    accepts()


def test_tax_ecps_provenance_records_policyengine_us_source(tmp_path, monkeypatch):
    run_comparison = load_run_comparison_module()
    # This test checks oracle source pins, so host convention checkouts must
    # not trigger unrelated full rulespec working-tree attestations.
    monkeypatch.setattr(
        "axiom_oracles.provenance.resolve_rulespec_checkout", lambda _slug: None
    )
    output = tmp_path / "report.json"
    output.write_text("{}")
    config = {
        "name": "fiit-ecps",
        "ci": "manual",
        "runner": {
            "type": "axiom-encode-tax-ecps-compare",
            "rulespec_remote": "https://github.com/TheAxiomFoundation/rulespec-us.git",
            "parameters": {
                "pinned": True,
                "policyengine_us_version": "1.729.0",
                "policyengine_us_source": PE_US_1729_SOURCE,
            },
        },
    }
    block = run_comparison._build_run_provenance(
        config, "axiom-encode-tax-ecps-compare", output
    )
    assert block["oracle"]["policyengine_us"] == "1.729.0"
    assert block["oracle"]["model_source"] == PE_US_1729_SOURCE
    # Attestation reads every `policyengine_*` key as a country-model version.
    assert not any(
        key.startswith("policyengine_") and key not in (
            "policyengine_package", "policyengine_us"
        )
        for key in block["oracle"]
    )


def test_axiom_oracles_runner_composes_declared_program(monkeypatch, tmp_path):
    run_comparison = load_run_comparison_module()
    axiom_rules = tmp_path / "axiom-rules-engine"
    compose_binary = tmp_path / "axiom-compose"
    program = tmp_path / "axiom-programs" / "us-al" / "snap" / "fy-2026.yaml"
    rulespec_us = tmp_path / "rulespec-us"
    rulespec_al = tmp_path / "rulespec-us-al"
    composed = tmp_path / "al-snap-composed.yaml"
    compiled = tmp_path / "al-snap-compiled.json"
    output = tmp_path / "report.json"
    for path in (axiom_rules, rulespec_us, rulespec_al, program.parent):
        path.mkdir(parents=True, exist_ok=True)
    compose_binary.write_text("#!/bin/sh\n")
    program.write_text("program: us-al/snap\n")
    calls = []

    monkeypatch.setattr(
        run_comparison, "_ensure_engine_binary", lambda *_args, **_kwargs: None
    )

    def fake_run(cmd, *, check=False, cwd=None, env=None, text=False,
                 capture_output=False, stdout=None, timeout=None):
        del check, cwd, env, text, capture_output, stdout, timeout
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(run_comparison.subprocess, "run", fake_run)

    run_comparison._run_axiom_oracles_compare(
        {
            "axiom_rules_repo": str(axiom_rules),
            "parameters": {
                "left": "axiom",
                "right": "policyengine",
                "concepts": [
                    "us:programs/snap#eligible",
                    "us:programs/snap#benefit",
                ],
                "sample_size": 0,
                "period": "2026-01",
                "population": "enhanced-cps",
                "axiom_compose_binary": str(compose_binary),
                "axiom_program": str(program),
                "axiom_composed_program": str(composed),
                "axiom_compiled_program": str(compiled),
                "rulespec_roots": [str(rulespec_us)],
                "axiom_rulespec_repo_roots": str(tmp_path),
                "jurisdiction_fips": "01",
            },
        },
        output,
    )

    assert calls[0] == [
        str(compose_binary.resolve()),
        str(program.resolve()),
        "--rulespec-root",
        str(rulespec_us.resolve()),
        "-o",
        str(composed.resolve()),
    ]
    # The engine compile carries explicit --rulespec-root flags now
    # (post-hard-cut contract); rulespec-us-al is not a valid engine root
    # (two-letter country checkouts only) and must not be passed (#296).
    engine_cmd = calls[1]
    assert engine_cmd[0] == str(
        axiom_rules.resolve() / "target" / "release" / "axiom-rules-engine"
    )
    assert engine_cmd[1] == "compile"
    assert engine_cmd[engine_cmd.index("--program") + 1] == str(composed.resolve())
    assert engine_cmd[engine_cmd.index("--output") + 1] == str(compiled.resolve())
    root_flags = [
        engine_cmd[i + 1]
        for i, tok in enumerate(engine_cmd)
        if tok == "--rulespec-root"
    ]
    assert root_flags == [str(rulespec_us.resolve())]
    assert calls[2][:4] == ["uv", "run", "--python", "3.14"]
    assert "--axiom-compiled-program" in calls[2]
    assert str(compiled.resolve()) in calls[2]
    assert calls[2][calls[2].index("--comparison-batch-size") + 1] == "100"


@pytest.mark.parametrize("bad", ["rulespec-us-al", "rulespec-us/programs"])
def test_compose_roots_are_checked_before_axiom_compose_runs(bad, monkeypatch, tmp_path):
    """A state checkout or a non-jurisdiction child never reaches axiom-compose."""
    from axiom_oracles.rulespec_roots import NonCanonicalRuleSpecRoot

    run_comparison = load_run_comparison_module()
    (tmp_path / "rulespec-us" / "programs").mkdir(parents=True)
    (tmp_path / "rulespec-us-al").mkdir()
    compose_binary = tmp_path / "axiom-compose"
    compose_binary.write_text("#!/bin/sh\n")
    program = tmp_path / "program.yaml"
    program.write_text("program: us-al/snap\n")
    calls = []
    monkeypatch.setattr(run_comparison.subprocess, "run", lambda cmd, **_: calls.append(cmd))
    params = {
        "axiom_compose_binary": str(compose_binary),
        "axiom_program": str(program),
        "axiom_composed_program": str(tmp_path / "composed.yaml"),
        "axiom_compiled_program": str(tmp_path / "compiled.json"),
        "rulespec_roots": [str(tmp_path / "rulespec-us" / "us"), str(tmp_path / bad)],
    }
    (tmp_path / "rulespec-us" / "us").mkdir()
    with pytest.raises(NonCanonicalRuleSpecRoot):
        run_comparison._ensure_composed_axiom_program(params, tmp_path / "engine")
    with pytest.raises(NonCanonicalRuleSpecRoot):
        run_comparison._compose_uk_universal_credit_program(params)
    assert calls == []


def test_snap_ecps_runner_writes_v2_report_from_csv(monkeypatch, tmp_path):
    run_comparison = load_run_comparison_module()
    axiom_encode = tmp_path / "axiom-encode"
    axiom_rules = tmp_path / "axiom-rules-engine"
    axiom_encode.mkdir()
    axiom_rules.mkdir()
    output = tmp_path / "report.json"
    calls = []

    monkeypatch.setattr(
        run_comparison, "_ensure_engine_binary", lambda *_args, **_kwargs: None
    )

    def fake_run(cmd, *, check, cwd=None):
        del check, cwd
        calls.append(cmd)
        csv_path = cmd[cmd.index("--write-csv") + 1]
        Path(csv_path).write_text(
            "spm_unit_id,household_id,pe_snap,axiom_snap_allotment,"
            "difference,absolute_difference,match,pe_snap_eligible,"
            "axiom_snap_eligible,pe_gross_income,axiom_gross_income,"
            "pe_net_income,axiom_net_income,pe_utility_allowance,"
            "axiom_utility_allowance,pe_shelter_deduction,"
            "axiom_shelter_deduction,"
            "pe_standard_deduction,"
            "axiom_ny_snap_categorically_eligible,"
            "axiom_ny_snap_residual_130_percent_categorical_path_satisfied\n"
            "101,201,77.20,76.00,-1.20,1.20,True,True,True,"
            "1200,1200,900,900,200,200,50,50,209,not_holds,not_holds\n"
            "102,202,0.00,24.00,24.00,24.00,False,False,holds,"
            "12000,12000,9000,9000,0,0,0,0,209,holds,holds\n"
        )
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(run_comparison.subprocess, "run", fake_run)

    run_comparison._run_axiom_encode_snap_ecps_compare(
        {
            "axiom_encode_repo": str(axiom_encode),
            "axiom_rules_repo": str(axiom_rules),
            "parameters": {
                "jurisdiction": "us-co",
                "sample_size": 0,
                "year": 2026,
                "month": 1,
                "utility_projection": "policyengine-type",
                "tolerance": 1.5,
            },
        },
        output,
    )

    cmd = calls[0]
    assert cmd[:3] == ["uv", "run", "--directory"]
    assert str(axiom_encode.resolve()) in cmd
    assert "snap-populace-compare" in cmd
    assert "--sample-size" not in cmd
    assert "--axiom-binary" in cmd

    report = json.loads(output.read_text())
    assert report["schema_version"] == "axiom.comparison_report.v2"
    assert report["case_count"] == 2
    assert report["summary"]["comparison_count"] == 4
    assert report["summary"]["mismatch_count"] == 2
    assert report["aggregates"][0]["matched"] == 1
    assert report["aggregates"][0]["comparison"] == "amount"
    assert report["aggregates"][1]["comparison"] == "eligibility"
    assert report["aggregates"][1]["matched"] == 1
    # Every row is a case now — matched concepts carry both engines'
    # values as evidence, mismatching ones stay in `mismatches`.
    assert len(report["cases"]) == 2
    by_id = {c["case_id"]: c for c in report["cases"]}
    matched = by_id["ecps-spm-101"]
    assert matched["match_rate"] == 100.0
    assert not matched["mismatches"]
    assert {m["concept"] for m in matched["matches"]} == {
        "us:programs/snap#benefit",
        "us:programs/snap#eligible",
    }
    mismatched = by_id["ecps-spm-102"]
    assert len(mismatched["mismatches"]) == 2
    for rows in (report["aggregates"], report["mismatches"], mismatched["mismatches"]):
        assert {row["concept"] for row in rows} == {
            "us:programs/snap#benefit",
            "us:programs/snap#eligible",
        }
    assert "matches" not in mismatched
    assert mismatched["metadata"]["axiom_ny_snap_categorically_eligible"]
    assert mismatched["metadata"][
        "axiom_ny_snap_residual_130_percent_categorical_path_satisfied"
    ]
    assert report["cases"][0]["metadata"]["pe_standard_deduction"] == 209


def test_snap_qc_runner_registered_and_reemits_committed_report(monkeypatch, tmp_path):
    """The snap-qc-compare runner is registered and, when the replay cannot run
    here (no engine binary / dated rulespec / QC file, or the bridge is mid-build),
    re-emits the committed dashboard report — the euromod graceful-skip contract.
    No engine or data is needed, exactly as the runner promises."""
    run_comparison = load_run_comparison_module()

    assert run_comparison.RUNNERS["snap-qc-compare"] is (
        run_comparison._run_snap_qc_compare
    )

    dashboard_dir = tmp_path / "dashboard-data"
    dashboard_dir.mkdir()
    committed = dashboard_dir / "axiom-snapqc-co-snap.json"
    committed.write_text('{"schema_version": "axiom.comparison_report.v2"}')
    monkeypatch.setattr(run_comparison, "DASHBOARD_DATA_DIR", dashboard_dir)
    # Force the skip path without touching the engine, rulespec, or QC file.
    monkeypatch.setattr(
        run_comparison, "_snap_qc_skip_reason", lambda *_a, **_k: "forced skip"
    )

    output = tmp_path / "report.json"
    run_comparison._run_snap_qc_compare(
        {
            "parameters": {
                "jurisdiction": "us-co",
                "fiscal_year": 2024,
                "sample_size": 0,
                "dashboard_filename": "axiom-snapqc-co-snap.json",
            }
        },
        output,
    )

    assert output.read_text() == committed.read_text()


@pytest.mark.parametrize("data_dir_set", [False, True])
@pytest.mark.parametrize("env_set", [False, True])
def test_snap_qc_probe_and_loader_agree_on_the_csv_path(
    monkeypatch, tmp_path, data_dir_set, env_set
):
    """The skip probe looks for the CSV at the path the loader reads, from the
    same data_dir value the runner passes to the bridge, so the loader checks
    and parses the CSV the probe finds."""
    import sys
    import types

    from axiom_oracles.populations import snap_qc

    run_comparison = load_run_comparison_module()
    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setattr(snap_qc, "_cache_dir", lambda: cache)

    def exploding_get(*args, **kwargs):  # pragma: no cover - must not run
        raise AssertionError("the probe and the lookup must not download")

    requests_stub = types.ModuleType("requests")
    requests_stub.get = exploding_get
    monkeypatch.setitem(sys.modules, "requests", requests_stub)

    params = {"jurisdiction": "us-co", "fiscal_year": 2024}
    if data_dir_set:
        (tmp_path / "data").mkdir()
        params["data_dir"] = str(tmp_path / "data")
    if env_set:
        env_dir = tmp_path / "env"
        env_dir.mkdir()
        monkeypatch.setenv("AXIOM_SNAP_QC_DATA_DIR", str(env_dir))
        if data_dir_set:
            # A CSV in the variable's directory never stands in for one the
            # data_dir parameter lacks.
            (env_dir / "qc_pub_fy2024.csv").write_text("STATE\r\n8\r\n")
    else:
        monkeypatch.delenv("AXIOM_SNAP_QC_DATA_DIR", raising=False)

    data_dir = run_comparison._snap_qc_optional_path(params.get("data_dir"))
    expected = snap_qc.qc_csv_path(2024, data_dir)
    if data_dir_set:
        assert expected == (tmp_path / "data").resolve() / "qc_pub_fy2024.csv"
    elif env_set:
        assert expected == tmp_path / "env" / "qc_pub_fy2024.csv"
    else:
        assert expected == cache / "qc_pub_fy2024.csv"

    reason = run_comparison._snap_qc_skip_reason({}, params, 2024)
    assert reason == f"QC public-use file not found at {expected}"

    # The loader looks in the same directory and reports the same missing file.
    with (
        pytest.raises(FileNotFoundError) as excinfo,
        snap_qc.open_verified_qc_csv(2024, data_dir, download=False),
    ):
        pass  # pragma: no cover - the file is missing
    assert str(excinfo.value).startswith(f"{expected.parent}, ")
    assert "holds no qc_pub_fy2024.csv" in str(excinfo.value)


@pytest.mark.parametrize("bridge_imports", [True, False])
@pytest.mark.parametrize(
    ("fiscal_year", "error_name", "message"),
    [
        (2023, "QcCsvVerificationError", "no csv_sha256 for FY2023"),
        (2099, "ValueError", "No SNAP QC pin for fiscal year 2099"),
    ],
)
def test_snap_qc_runner_stops_on_a_year_the_loader_refuses_before_any_probe(
    monkeypatch, tmp_path, fiscal_year, error_name, message, bridge_imports
):
    """A year the loader refuses stops the run with the loader's error before
    the probe looks for a file, and the runner re-emits nothing. The same
    holds when the bridge fails to import, where the probe would return a skip
    reason."""
    import sys

    from axiom_oracles.populations import snap_qc

    run_comparison = load_run_comparison_module()
    error = {
        "QcCsvVerificationError": snap_qc.QcCsvVerificationError,
        "ValueError": ValueError,
    }[error_name]

    def no_probe(*args, **kwargs):  # pragma: no cover - must not run
        raise AssertionError("the runner looked for the CSV")

    monkeypatch.setattr(snap_qc, "qc_csv_path", no_probe)
    if not bridge_imports:
        # A None entry in sys.modules makes the probe's bridge import raise
        # ImportError.
        monkeypatch.setitem(sys.modules, "axiom_oracles.bridges.snap_qc_compare", None)
        assert run_comparison._snap_qc_skip_reason({}, {}, 2024).startswith(
            "snap_qc_compare bridge unavailable"
        )
    dashboard_dir = tmp_path / "dashboard-data"
    dashboard_dir.mkdir()
    (dashboard_dir / "axiom-snapqc-co-snap.json").write_text("{}")
    monkeypatch.setattr(run_comparison, "DASHBOARD_DATA_DIR", dashboard_dir)
    runner = {
        "parameters": {
            "jurisdiction": "us-co",
            "fiscal_year": fiscal_year,
            "dashboard_filename": "axiom-snapqc-co-snap.json",
        }
    }
    output = tmp_path / "report.json"

    with pytest.raises(error, match=message):
        run_comparison._run_snap_qc_compare(runner, output)
    assert not output.exists()
    assert "_reemitted_report" not in runner


def test_snap_qc_runner_forwards_data_dir_so_a_stale_csv_stops_the_run(
    monkeypatch, tmp_path
):
    """The runner hands its data_dir to the bridge's loader. A stale CSV there
    stops the run with the loader's error, even when AXIOM_SNAP_QC_DATA_DIR
    names a directory whose CSV matches the pin."""
    import dataclasses
    import sys
    import types

    from axiom_oracles.populations import snap_qc

    run_comparison = load_run_comparison_module()

    def exploding_get(*args, **kwargs):  # pragma: no cover - must not run
        raise AssertionError("the run must not download")

    requests_stub = types.ModuleType("requests")
    requests_stub.get = exploding_get
    monkeypatch.setitem(sys.modules, "requests", requests_stub)
    trusted = b"STATE,YRMONTH\r\n8,202401\r\n"
    monkeypatch.setitem(
        snap_qc.SNAP_QC_PINS,
        2024,
        dataclasses.replace(
            snap_qc.SNAP_QC_PINS[2024], csv_sha256=hashlib.sha256(trusted).hexdigest()
        ),
    )
    env_dir = tmp_path / "env"
    env_dir.mkdir()
    (env_dir / "qc_pub_fy2024.csv").write_bytes(trusted)
    monkeypatch.setenv("AXIOM_SNAP_QC_DATA_DIR", str(env_dir))
    stale_dir = tmp_path / "stale"
    stale_dir.mkdir()
    stale = stale_dir / "qc_pub_fy2024.csv"
    stale.write_bytes(b"STATE,YRMONTH\r\n8,202402\r\n")
    # The probe's other prerequisites: an engine binary and a rulespec
    # checkout with FY2024 SNAP COLA modules.
    engine = tmp_path / "engine" / "axiom-rules-engine"
    engine.parent.mkdir()
    engine.write_bytes(b"fake engine")
    rulespec_root = tmp_path / "rulespec-us"
    cola = rulespec_root / "us" / "policies" / "usda" / "snap" / "fy-2024-cola"
    cola.mkdir(parents=True)
    (cola / "maximum-allotments.yaml").write_text("{}\n")
    runner = {
        "parameters": {
            "jurisdiction": "us-co",
            "fiscal_year": 2024,
            "data_dir": str(stale_dir),
            "workspace_root": str(tmp_path),
            "axiom_binary": str(engine),
            "rulespec_root": str(rulespec_root),
            "dashboard_filename": "axiom-snapqc-co-snap.json",
        }
    }
    output = tmp_path / "report.json"
    from axiom_oracles.bridges import snap_qc_compare

    def past_the_loader(*args, **kwargs):  # pragma: no cover - must not run
        raise AssertionError("the loader accepted a CSV that matches the pin")

    # The bridge reads the rulespec template right after the loader returns.
    monkeypatch.setattr(snap_qc_compare, "load_base_inputs", past_the_loader)

    with pytest.raises(snap_qc.QcCsvVerificationError) as excinfo:
        run_comparison._run_snap_qc_compare(runner, output)
    assert excinfo.value.path.resolve() == stale.resolve()
    assert excinfo.value.actual == hashlib.sha256(stale.read_bytes()).hexdigest()
    assert not output.exists()
    assert "_reemitted_report" not in runner


def test_require_live_refuses_a_reemit_and_publishes_nothing(monkeypatch, tmp_path):
    """--require-live turns a skip-capable runner's graceful re-emit into a hard
    failure before anything is published: no reports/ file, no dashboard
    write. The live SNAP QC CI lane depends on this."""
    run_comparison = load_run_comparison_module()
    dashboard_dir = tmp_path / "dashboard-data"
    dashboard_dir.mkdir()
    committed = dashboard_dir / "axiom-snapqc-ga-snap.json"
    committed.write_text('{"schema_version": "axiom.comparison_report.v2"}')
    monkeypatch.setattr(run_comparison, "DASHBOARD_DATA_DIR", dashboard_dir)
    monkeypatch.setattr(
        run_comparison, "_snap_qc_skip_reason", lambda *_a, **_k: "no engine here"
    )
    output_dir = tmp_path / "reports"
    monkeypatch.setattr(
        "sys.argv",
        [
            "run_comparison.py",
            "ga-snap-qc",
            "--require-live",
            "--output-dir",
            str(output_dir),
        ],
    )

    with pytest.raises(SystemExit) as excinfo:
        run_comparison.main()

    assert "ga-snap-qc: --require-live" in str(excinfo.value.code)
    assert list(output_dir.iterdir()) == []  # staging file dropped, nothing published
    assert sorted(path.name for path in dashboard_dir.iterdir()) == [committed.name]
    assert committed.read_text() == '{"schema_version": "axiom.comparison_report.v2"}'


def test_require_live_does_not_affect_a_live_run(monkeypatch, tmp_path):
    """A runner that really executed publishes normally under --require-live."""
    run_comparison = load_run_comparison_module()
    monkeypatch.setattr(run_comparison, "DASHBOARD_DATA_DIR", tmp_path / "dashboard")
    comparisons = tmp_path / "comparisons"
    comparisons.mkdir()
    (comparisons / "live-suite.yaml").write_text(
        "name: live-suite\n"
        "runner:\n"
        "  type: fake-live\n"
        "  parameters: {sample_size: 0}\n"
        "artifacts:\n"
        "  report_basename: live-suite\n"
    )
    monkeypatch.setattr(run_comparison, "COMPARISONS_DIR", comparisons)

    def fake_live_runner(runner, output):
        output.write_text(json.dumps({"compared_values": 1, "mismatch_count": 0}))

    monkeypatch.setitem(run_comparison.RUNNERS, "fake-live", fake_live_runner)
    output_dir = tmp_path / "reports"
    monkeypatch.setattr(
        "sys.argv",
        ["run_comparison.py", "live-suite", "--require-live", "--output-dir", str(output_dir)],
    )

    assert run_comparison.main() == 0
    [published] = [p for p in output_dir.iterdir() if not p.name.startswith(".")]
    report = json.loads(published.read_text())
    assert report["mismatch_count"] == 0
    assert not report["provenance"].get("reemitted_report")


_UK_GRID_RUNNERS = {
    "_run_uk_council_tax_reduction_grid": "axiom-policyengine-uk-council-tax-reduction",
    "_run_uk_capital_gains_tax_grid": "axiom-policyengine-uk-capital-gains-tax",
    "_run_uk_business_rates_grid": "axiom-policyengine-uk-business-rates",
    "_run_uk_lbtt_ltt_grid": "axiom-policyengine-uk-lbtt-ltt",
    "_run_uk_winter_fuel_payment_pe_grid": "axiom-policyengine-uk-winter-fuel-payment-pe",
    "_run_uk_attendance_allowance_pe_grid": "axiom-policyengine-uk-attendance-allowance-pe",
    "_run_uk_tax_free_childcare_pe_grid": "axiom-policyengine-uk-tax-free-childcare-pe",
    "_run_uk_vat_grid": "axiom-policyengine-uk-vat",
    "_run_uk_fuel_duty_grid": "axiom-policyengine-uk-fuel-duty",
    "_run_uk_tv_licence_grid": "axiom-policyengine-uk-tv-licence",
    "_run_uk_national_insurance_pe_grid": "axiom-policyengine-uk-national-insurance",
}


def _uk_grid_sandbox(monkeypatch, tmp_path, basename):
    """A throwaway repo root holding one committed UK grid report."""
    run_comparison = load_run_comparison_module()
    monkeypatch.setattr(run_comparison, "REPO_ROOT", tmp_path)
    committed = tmp_path / "dashboard" / "public" / "data" / f"{basename}.json"
    committed.parent.mkdir(parents=True)
    committed.write_text('{"committed": true}')
    return run_comparison, committed


@pytest.mark.parametrize("runner_name,basename", _UK_GRID_RUNNERS.items())
def test_uk_grid_fallback_is_marked_as_a_reemit(monkeypatch, tmp_path, runner_name, basename):
    """When a UK grid generator cannot run, the committed report it reuses is
    a re-emit: it carries the us-tariff grid's marker, so provenance never
    stamps it fresh and --require-live refuses it."""
    run_comparison, committed = _uk_grid_sandbox(monkeypatch, tmp_path, basename)

    def unavailable(*_args, **_kwargs):
        raise FileNotFoundError("uv")

    monkeypatch.setattr(run_comparison.subprocess, "run", unavailable)
    runner: dict = {}
    output = tmp_path / "report.json"
    getattr(run_comparison, runner_name)(runner, output)

    assert runner.get("_reemitted_report") is True
    assert output.read_text() == '{"committed": true}'


@pytest.mark.parametrize("runner_name,basename", _UK_GRID_RUNNERS.items())
def test_uk_grid_fresh_report_with_mismatches_is_not_a_reemit(
    monkeypatch, tmp_path, runner_name, basename
):
    """Some generators write fresh artifacts and then exit 1 on mismatches;
    those numbers are new, so they must not be labeled re-emitted."""
    run_comparison, committed = _uk_grid_sandbox(monkeypatch, tmp_path, basename)

    def wrote_then_failed(cmd, **_kwargs):
        committed.write_text('{"fresh": true, "mismatch_count": 2}')
        raise run_comparison.subprocess.CalledProcessError(1, cmd)

    monkeypatch.setattr(run_comparison.subprocess, "run", wrote_then_failed)
    runner: dict = {}
    output = tmp_path / "report.json"
    getattr(run_comparison, runner_name)(runner, output)

    assert "_reemitted_report" not in runner
    assert output.read_text() == '{"fresh": true, "mismatch_count": 2}'


@pytest.mark.parametrize("runner_name,basename", _UK_GRID_RUNNERS.items())
def test_uk_grid_live_generation_is_not_marked(monkeypatch, tmp_path, runner_name, basename):
    run_comparison, _ = _uk_grid_sandbox(monkeypatch, tmp_path, basename)
    monkeypatch.setattr(run_comparison.subprocess, "run", lambda *_a, **_k: None)
    runner: dict = {}
    getattr(run_comparison, runner_name)(runner, tmp_path / "report.json")
    assert "_reemitted_report" not in runner


@pytest.mark.parametrize(
    "case, reason",
    [
        ("bridge", "snap_qc_compare bridge unavailable"),
        ("csv", "QC public-use file not found"),
        ("engine", "engine resolution failed"),
        ("binary", "axiom-rules-engine binary not built"),
        ("root", "rulespec root not found"),
        ("modules", "rulespec checkout has no fy-2024-cola SNAP COLA modules"),
    ],
)
def test_snap_qc_runner_writes_v2_shell_when_no_committed_report(
    monkeypatch, tmp_path, capsys, case, reason
):
    """With nothing committed yet, the skip path writes a valid empty v2 report
    with the reason, so the weekly matrix never crashes on a first run. The probe
    itself gives each reason, and no local path gets into the report."""
    run_comparison = load_run_comparison_module()
    monkeypatch.setattr(run_comparison, "DASHBOARD_DATA_DIR", tmp_path / "empty")

    def module(name, **values):
        made = types.ModuleType(f"axiom_oracles.bridges.{name}")
        made.__file__ = str(tmp_path / f"{name}.py")
        vars(made).update(values)
        monkeypatch.setitem(sys.modules, made.__name__, made)
        monkeypatch.setattr(f"axiom_oracles.bridges.{name}", made, raising=False)

    def workspace(_raw):
        if case == "engine":
            raise PermissionError(13, "Permission denied", str(tmp_path))
        return tmp_path

    binary = tmp_path / "engine"
    module(
        "snap_populace",
        resolve_workspace_root=workspace,
        resolve_axiom_binary=lambda *_: binary,
    )
    compare = {} if case == "bridge" else {"run_snap_qc_comparison": None}
    module("snap_qc_compare", **compare)
    if case != "csv":
        monkeypatch.setattr(
            "axiom_oracles.populations.snap_qc.qc_csv_path", lambda *_: tmp_path
        )
    if case in ("root", "modules"):
        binary.touch()
    if case == "modules":
        (tmp_path / "rulespec-us").mkdir()

    output = tmp_path / "report.json"
    run_comparison._run_snap_qc_compare(
        {
            "parameters": {
                "suite": "co-snap-qc",
                "dashboard_filename": "missing.json",
                "data_dir": str(tmp_path / "data"),
                "rulespec_root": str(tmp_path / "rulespec-us"),
            }
        },
        output,
    )

    report = json.loads(output.read_text())
    assert report["schema_version"] == "axiom.comparison_report.v2"
    assert report["suite"] == "co-snap-qc"
    assert report["case_count"] == 0
    assert report["errors"] == [f"skipped: {reason}"]
    assert str(tmp_path) not in output.read_text()
    # The console names the place.
    assert str(tmp_path) in capsys.readouterr().out


def test_gettsim_synthetic_runner_registered_and_reemits_committed_report(
    monkeypatch, tmp_path
):
    run_comparison = load_run_comparison_module()

    assert run_comparison.RUNNERS["gettsim-synthetic-compare"] is (
        run_comparison._run_gettsim_synthetic_compare
    )

    dashboard_dir = tmp_path / "dashboard-data"
    dashboard_dir.mkdir()
    committed = dashboard_dir / "euromod-gettsim-de-worker-dual-oracle.json"
    committed.write_text('{"schema_version": "axiom.comparison_report.v2.1"}')
    monkeypatch.setattr(run_comparison, "DASHBOARD_DATA_DIR", dashboard_dir)
    monkeypatch.setattr(
        run_comparison,
        "_gettsim_synthetic_skip_reason",
        lambda _params: ("forced skip", None),
    )

    output = tmp_path / "report.json"
    run_comparison._run_gettsim_synthetic_compare(
        {
            "parameters": {
                "suite": "de-worker-dual-oracle",
                "dashboard_filename": committed.name,
            }
        },
        output,
    )

    assert output.read_text() == committed.read_text()


@pytest.mark.parametrize("concept_subset", [False, True])
def test_gettsim_synthetic_runner_compares_requested_sample(
    concept_subset, monkeypatch, tmp_path
):
    from axiom_oracles.adapters.euromod import EuromodPlatformRunner
    from axiom_oracles.adapters.gettsim import GettsimRunner
    from axiom_oracles.core.results import EngineResult
    from axiom_oracles.suites.de_worker import DE_WORKER_OUTPUTS

    run_comparison = load_run_comparison_module()
    monkeypatch.setenv("EUROMOD_PYTHON", "/fake/euromod-python")
    monkeypatch.setattr(
        run_comparison,
        "_gettsim_synthetic_skip_reason",
        lambda _params: (None, tmp_path),
    )

    def fake_euromod_run(self, cases, variables):
        assert len(cases) == 1
        assert self.extra_columns == ("drgn1",)
        expected_variables = {"tsceehl_s"} if concept_subset else {
            "tsceehl_s",
            "tsceepi_s",
            "tsceeui_s",
            "tsceeci_s",
            "tin_s",
            "bch00_s",
        }
        assert set(variables) == expected_variables
        return [
            EngineResult(
                engine="euromod",
                household_id=cases[0].case_id,
                values={variable: 0.0 for variable in variables},
            )
        ]

    def fake_gettsim_run(_self, _case, targets):
        aliases = {
            leaf
            for branch in targets.values()
            for leaf in _target_aliases(branch)
        }
        return SimpleNamespace(values={alias: [0.0] for alias in aliases})

    monkeypatch.setattr(EuromodPlatformRunner, "run_cases", fake_euromod_run)
    monkeypatch.setattr(GettsimRunner, "run_case", fake_gettsim_run)
    monkeypatch.setattr(
        GettsimRunner,
        "run_metadata",
        lambda _self: {
            "engine": "gettsim",
            "gettsim_version": "1.2.1",
            "policy_date_str": "2025-06-30",
            "rounding": True,
        },
    )

    output = tmp_path / "report.json"
    parameters = {
        "suite": "de-worker-dual-oracle",
        "sample_size": 1,
        "euromod_extra_columns": ["drgn1"],
    }
    if concept_subset:
        parameters["concepts"] = [DE_WORKER_OUTPUTS[0]]
    run_comparison._run_gettsim_synthetic_compare(
        {"parameters": parameters},
        output,
    )

    report = json.loads(output.read_text())
    assert report["engines"] == {"left": "euromod", "right": "gettsim"}
    assert report["case_count"] == 1
    assert report["summary"]["comparison_count"] == (1 if concept_subset else 6)
    assert report["summary"]["mismatch_count"] == 0
    assert report["summary"]["error_count"] == 0
    assert report["engine_metadata"]["euromod"]["extra_columns"] == ["drgn1"]
    assert report["engine_metadata"]["gettsim"]["gettsim_version"] == "1.2.1"


def test_gettsim_synthetic_first_run_shell_attributes_unavailable_engine(tmp_path):
    run_comparison = load_run_comparison_module()
    run_comparison.DASHBOARD_DATA_DIR = tmp_path / "missing-dashboard"
    params = {
        "suite": "de-worker-dual-oracle",
        "dashboard_filename": "missing.json",
    }

    euromod_output = tmp_path / "euromod-missing.json"
    run_comparison._reemit_gettsim_synthetic_report(
        params, euromod_output, "EUROMOD_PYTHON unset"
    )
    euromod_report = json.loads(euromod_output.read_text())
    assert euromod_report["errors"] == [
        {
            "case_id": None,
            "side": "left",
            "engine": "euromod",
            "error": "skipped: EUROMOD_PYTHON unset",
        }
    ]
    assert euromod_report["summary"]["errors_by_engine"] == {"euromod": 1}

    gettsim_output = tmp_path / "gettsim-missing.json"
    run_comparison._reemit_gettsim_synthetic_report(
        params, gettsim_output, "GETTSIM unavailable (not installed)"
    )
    gettsim_report = json.loads(gettsim_output.read_text())
    assert gettsim_report["errors"][0]["side"] == "right"
    assert gettsim_report["errors"][0]["engine"] == "gettsim"


def test_gettsim_synthetic_runtime_regression_fails_loudly(monkeypatch, tmp_path):
    from axiom_oracles.adapters import gettsim as gettsim_adapter
    from axiom_oracles.adapters.gettsim import GettsimAdapterError

    run_comparison = load_run_comparison_module()
    monkeypatch.setenv("EUROMOD_PYTHON", "/fake/euromod-python")

    def fail_version_check():
        raise GettsimAdapterError("unsupported installed version")

    monkeypatch.setattr(gettsim_adapter, "gettsim_version", fail_version_check)

    with pytest.raises(GettsimAdapterError, match="unsupported installed version"):
        run_comparison._gettsim_synthetic_skip_reason(
            {"euromod_model_root": str(tmp_path)}
        )


def _target_aliases(branch):
    if isinstance(branch, str):
        return [branch]
    return [alias for child in branch.values() for alias in _target_aliases(child)]


def test_de_dual_oracle_registry_config_shape() -> None:
    config = yaml.safe_load(
        (COMPARISONS_DIR / "de-worker-dual-oracle.yaml").read_text()
    )
    params = config["runner"]["parameters"]

    assert config["runner"]["type"] == "gettsim-synthetic-compare"
    assert params["suite"] == "de-worker-dual-oracle"
    assert params["euromod_country"] == "DE"
    assert params["euromod_system"] == "DE_2025"
    assert params["euromod_dataset"] == "DE_2024_b1_2015_03_e2"
    assert params["euromod_template_dataset"] == "DE_training_data"
    assert params["euromod_extra_columns"] == ["drgn1"]
    assert params["gettsim_policy_date"] == "2025-06-30"
    assert params["gettsim_version"] == "1.2.1"
    assert len(params["concepts"]) == 6
    assert config["dashboard"]["filename"] == (
        "euromod-gettsim-de-worker-dual-oracle.json"
    )


def test_de_axiom_pair_runner_is_registered() -> None:
    run_comparison = load_run_comparison_module()

    assert run_comparison.RUNNERS["de-axiom-oracle-compare"] is (
        run_comparison._run_de_axiom_oracle_compare
    )


@pytest.mark.parametrize(
    ("name", "oracle", "canonical_record"),
    [
        (
            "de-worker-dual-oracle-axiom-euromod",
            "euromod",
            "comparisons/de-worker-dual-oracle/axiom-euromod.json",
        ),
        (
            "de-worker-dual-oracle-axiom-gettsim",
            "gettsim",
            "comparisons/de-worker-dual-oracle/axiom-gettsim.json",
        ),
    ],
)
def test_de_axiom_pair_configs_have_exact_names_and_synchronized_pins(
    name, oracle, canonical_record
) -> None:
    run_comparison = load_run_comparison_module()
    executable = load_script_module("de_executable")
    unified = load_script_module("de_unified_comparison")
    config_path = COMPARISONS_DIR / f"{name}.yaml"
    config = run_comparison._load_comparison(name)
    params = config["runner"]["parameters"]

    assert config_path.stem == config["name"] == name
    assert config["runner"]["type"] == "de-axiom-oracle-compare"
    assert params["suite"] == name
    assert params["oracle"] == oracle
    assert config["artifacts"]["canonical_record"] == canonical_record
    assert config["selector"]["report"] == canonical_record

    configured_pin = {
        "commit": params["rulespec_upstream_sha"],
        "tree": params["rulespec_upstream_tree"],
    }
    assert configured_pin == unified.RULESPEC_REF_PIN
    assert configured_pin == {
        "commit": executable.RULESPEC_PIN["commit"],
        "tree": executable.RULESPEC_PIN["tree"],
    }
    assert all(
        len(value) == 40 and set(value) <= set("0123456789abcdef")
        for value in configured_pin.values()
    )


def test_load_comparison_rejects_internal_name_drift(monkeypatch, tmp_path):
    """A selector name must resolve to a config declaring that exact name;
    silently running a differently named config repeats the #295 failure."""

    run_comparison = load_run_comparison_module()
    comparisons = tmp_path / "comparisons"
    comparisons.mkdir()
    (comparisons / "expected-name.yaml").write_text(
        "name: different-name\n"
        "runner:\n"
        "  type: de-axiom-oracle-compare\n"
        "  parameters: {}\n"
    )
    monkeypatch.setattr(run_comparison, "COMPARISONS_DIR", comparisons)

    with pytest.raises(SystemExit, match="config.*name|name.*config"):
        run_comparison._load_comparison("expected-name")


def test_canonical_record_path_accepts_only_comparisons_descendants(
    monkeypatch, tmp_path
):
    run_comparison = load_run_comparison_module()
    repo = tmp_path / "repo"
    comparisons = repo / "comparisons"
    comparisons.mkdir(parents=True)
    monkeypatch.setattr(run_comparison, "REPO_ROOT", repo)

    assert run_comparison._canonical_record_path({}) is None
    assert run_comparison._canonical_record_path(
        {
            "artifacts": {
                "canonical_record": (
                    "comparisons/de-worker-dual-oracle/axiom-euromod.json"
                )
            }
        }
    ) == (comparisons / "de-worker-dual-oracle" / "axiom-euromod.json").resolve()

    for unsafe in (
        "",
        str(tmp_path / "absolute.json"),
        "../outside.json",
        "dashboard/public/data/not-canonical.json",
        "comparisons/../../outside.json",
    ):
        with pytest.raises(SystemExit, match="canonical_record"):
            run_comparison._canonical_record_path(
                {"artifacts": {"canonical_record": unsafe}}
            )

    outside = tmp_path / "outside"
    outside.mkdir()
    (comparisons / "escape").symlink_to(outside, target_is_directory=True)
    with pytest.raises(SystemExit, match="canonical_record"):
        run_comparison._canonical_record_path(
            {
                "artifacts": {
                    "canonical_record": "comparisons/escape/record.json"
                }
            }
        )


def test_write_canonical_record_publishes_exact_bytes_atomically(
    monkeypatch, tmp_path
):
    run_comparison = load_run_comparison_module()
    source = tmp_path / "reports" / "source.json"
    target = tmp_path / "comparisons" / "de" / "record.json"
    source.parent.mkdir()
    source.write_bytes(b'{"suite":"de-pair","revision":1}\n')
    replaced = []
    real_replace = run_comparison.os.replace

    def recording_replace(staging, destination):
        replaced.append((Path(staging), Path(destination)))
        real_replace(staging, destination)

    monkeypatch.setattr(run_comparison.os, "replace", recording_replace)

    run_comparison._write_canonical_record(source, target)

    assert target.read_bytes() == source.read_bytes()
    assert len(replaced) == 1
    assert replaced[0][1] == target
    assert replaced[0][0].parent == target.parent
    assert not list(target.parent.glob(f".{target.name}.*.tmp"))

    source.write_bytes(b'{"suite":"de-pair","revision":2}\n')
    run_comparison._write_canonical_record(source, target)
    assert target.read_bytes() == source.read_bytes()


def test_uk_efrs_runner_merges_universal_credit_surfaces(monkeypatch, tmp_path):
    run_comparison = load_run_comparison_module()
    axiom_encode = tmp_path / "axiom-encode"
    axiom_rules = tmp_path / "axiom-rules-engine"
    rulespec_uk = tmp_path / "rulespec-uk"
    data_folder = tmp_path / "policyengine-data"
    for path in (axiom_encode, axiom_rules, rulespec_uk, data_folder):
        path.mkdir()
    output = tmp_path / "report.json"
    calls = []

    monkeypatch.setattr(
        run_comparison, "_ensure_engine_binary", lambda *_args, **_kwargs: None
    )

    def fake_run(cmd, *, check, cwd=None, capture_output=None, text=None, env=None):
        del check, cwd, capture_output, text
        calls.append(cmd)
        assert env is not None
        assert str(run_comparison.REPO_ROOT) in env["PYTHONPATH"].split(os.pathsep)
        surface = cmd[cmd.index("--surface") + 1]
        payload = {
            "compared_persons": 2,
            "compared_benunits": 1,
            "compared_values": 1,
            "mismatch_count": 0,
            "mismatches": [],
            "oracle_divergence_count": 0,
            "oracle_divergences": [],
            "output_summary": [
                {
                    "surface": surface,
                    "output": "carer_element",
                    "compared": 1,
                    "mismatches": 0,
                    "oracle_divergences": 0,
                    "max_abs_diff": 0,
                    "max_relative_diff": 0,
                }
            ],
            "skipped_surfaces": [],
            "projection_notes": [f"note {surface}"],
        }
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload))

    monkeypatch.setattr(run_comparison.subprocess, "run", fake_run)

    run_comparison._run_axiom_encode_uk_efrs_compare(
        {
            "axiom_encode_repo": str(axiom_encode),
            "axiom_rules_repo": str(axiom_rules),
            "rulespec_root": str(rulespec_uk),
            "parameters": {
                "sample_size": 100,
                "year": 2026,
                "python": "3.13",
                "dataset": "enhanced_frs_2023_24",
                "data_folder": str(data_folder),
                "surfaces": [
                    "universal-credit-carer-element",
                    "universal-credit-childcare-cap",
                ],
            },
        },
        output,
    )

    assert len(calls) == 2
    assert calls[0][:4] == ["uv", "run", "--python", "3.13"]
    assert "uk-populace-compare" in calls[0]  # renamed subcommand (#1108)
    assert "policyengine[uk]==4.11.0" not in calls[0]
    assert "policyengine-uk==2.88.56" in calls[0]
    assert "--rulespec-root" in calls[0]
    assert str(rulespec_uk.resolve()) in calls[0]

    report = json.loads(output.read_text())
    assert report["compared_values"] == 2
    assert report["compared_persons"] == 2
    assert len(report["output_summary"]) == 2
    assert report["projection_notes"] == [
        "note universal-credit-carer-element",
        "note universal-credit-childcare-cap",
    ]


def test_uk_efrs_runner_composes_universal_credit_program(monkeypatch, tmp_path):
    run_comparison = load_run_comparison_module()
    axiom_encode = tmp_path / "axiom-encode"
    axiom_rules = tmp_path / "axiom-rules-engine"
    rulespec_uk = tmp_path / "rulespec-uk"
    data_folder = tmp_path / "policyengine-data"
    compose_binary = tmp_path / "axiom-compose"
    program = tmp_path / "axiom-programs" / "uk" / "universal-credit" / "fy-2026-27.yaml"
    composed = tmp_path / "uk-uc-composed.yaml"
    output = tmp_path / "report.json"
    for path in (axiom_encode, axiom_rules, rulespec_uk, data_folder, program.parent):
        path.mkdir(parents=True, exist_ok=True)
    compose_binary.write_text("#!/bin/sh\n")
    program.write_text("program: uk/universal-credit\n")
    calls = []

    monkeypatch.setattr(
        run_comparison, "_ensure_engine_binary", lambda *_args, **_kwargs: None
    )

    def fake_run(cmd, *, check, cwd=None, capture_output=None, text=None, env=None):
        del check, cwd, capture_output, text
        calls.append(cmd)
        if "uk-populace-compare" not in cmd:
            return subprocess.CompletedProcess(cmd, 0)
        # The runner overlays this checkout's bridge over the encoder's
        # axiom-oracles pin via PYTHONPATH.
        assert env is not None
        assert str(run_comparison.REPO_ROOT) in env["PYTHONPATH"].split(os.pathsep)
        payload = {
            "compared_persons": 1,
            "compared_benunits": 1,
            "compared_values": 1,
            "mismatch_count": 0,
            "mismatches": [],
            "oracle_divergence_count": 0,
            "oracle_divergences": [],
            "output_summary": [],
            "skipped_surfaces": [],
            "projection_notes": [],
        }
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload))

    monkeypatch.setattr(run_comparison.subprocess, "run", fake_run)

    run_comparison._run_axiom_encode_uk_efrs_compare(
        {
            "axiom_encode_repo": str(axiom_encode),
            "axiom_rules_repo": str(axiom_rules),
            "rulespec_root": str(rulespec_uk),
            "parameters": {
                "sample_size": 100,
                "year": 2026,
                "python": "3.13",
                "dataset": "enhanced_frs_2023_24",
                "data_folder": str(data_folder),
                "surface": "universal-credit-carer-element",
                "axiom_compose_binary": str(compose_binary),
                "axiom_program": str(program),
                "axiom_composed_program": str(composed),
                "rulespec_roots": [str(rulespec_uk)],
            },
        },
        output,
    )

    assert calls[0] == [
        str(compose_binary.resolve()),
        str(program.resolve()),
        "--rulespec-root",
        str(rulespec_uk.resolve()),
        "-o",
        str(composed.resolve()),
    ]
    assert "uk-populace-compare" in calls[1]  # renamed subcommand (#1108)
    assert "--universal-credit-program" in calls[1]
    assert str(composed.resolve()) in calls[1]


def test_tax_ecps_dashboard_adapter_maps_summary_and_cases():
    run_comparison = load_run_comparison_module()

    report = run_comparison._adapt_tax_ecps_to_v2(
        {
            "compared_tax_units": 2,
            "compared_values": 7,
            "mismatch_count": 2,
            "output_summary": [
                {
                    "surface": "ctc",
                    "output": "ctc_before_advance_payments",
                    "compared": 3,
                    "mismatches": 1,
                    "max_abs_diff": 50,
                    "max_relative_diff": 1,
                },
                {
                    "surface": "employee-oasdi",
                    "output": "employee_oasdi",
                    "compared": 2,
                    "mismatches": 0,
                    "max_abs_diff": 0,
                    "max_relative_diff": 0,
                },
                {
                    "surface": "cdcc",
                    "output": "cdcc",
                    "compared": 1,
                    "mismatches": 0,
                    "max_abs_diff": 0,
                    "max_relative_diff": 0,
                },
                {
                    "surface": "nonrefundable-credits",
                    "output": "income_tax_capped_non_refundable_credits",
                    "compared": 1,
                    "mismatches": 1,
                    "max_abs_diff": 25,
                    "max_relative_diff": 1,
                },
            ],
            "mismatches": [
                {
                    "entity_id": "tax_unit_1",
                    "surface": "ctc",
                    "output": "ctc_before_advance_payments",
                    "axiom": 100,
                    "policyengine": 150,
                    "diff": -50,
                },
                {
                    "entity_id": "tax_unit_2",
                    "surface": "nonrefundable-credits",
                    "output": "income_tax_capped_non_refundable_credits",
                    "axiom": 75,
                    "policyengine": 100,
                    "diff": -25,
                }
            ],
        },
        {},
        suite="fiit-ecps",
    )

    assert report["schema_version"] == "axiom.comparison_report.v2"
    assert report["suite"] == "fiit-ecps"
    assert report["summary"]["comparison_count"] == 7
    assert report["summary"]["mismatch_count"] == 2
    assert report["summary"]["mismatches_by_concept"] == [
        {"value": "us:tax/federal-income-tax#ctc", "count": 1},
        {"value": "us:tax/federal-income-tax#nonrefundable_credits", "count": 1},
    ]
    assert report["summary"]["mismatches_by_kind"] == [
        {"value": "amount_difference", "count": 2}
    ]
    assert report["aggregates"][0]["concept"] == "us:tax/federal-income-tax#liability"
    assert report["aggregates"][0]["match_rate"] == 500 / 7
    assert report["aggregates"][0]["left_weighted_sum"] is None
    assert report["aggregates"][1]["weighted_difference"] is None
    assert report["case_count"] == 2
    assert len(report["cases"]) == 2
    assert report["cases"][0]["metadata"]["entity_id"] == "tax_unit_1"
    assert report["mismatches"][0]["concept"] == "us:tax/federal-income-tax#ctc"
    # Rows name their output: one concept covers several compared outputs.
    assert report["mismatches"][0]["output"] == "ctc_before_advance_payments"
    assert any(
        aggregate["concept"] == "us:tax/federal-income-tax#cdcc"
        for aggregate in report["aggregates"]
    )
    # Back-compat: raw without a dataset_identity block keeps the legacy label
    # and does not invent a top-level identity key.
    assert "dataset_identity" not in report
    assert report["cases"][0]["metadata"]["dataset"] == "enhanced_cps"
    assert "dataset_identity" not in report["cases"][0]["metadata"]


def test_tax_ecps_dashboard_adapter_threads_dataset_identity():
    """axiom-encode#952 emits a top-level `dataset_identity` in --json output.

    The dashboard adapter must consume it: surface it on the report top-level
    (so it survives case-row slimming) and stamp each case's dataset label +
    identity, replacing the hardcoded `enhanced_cps` string.
    """
    run_comparison = load_run_comparison_module()

    identity = {
        "country": "us",
        "source": "pinned",
        "path": None,
        "sha256": "16be6338f9d0",
        "revision": "populace-us-2024-f0af251-703bd81a565c-20260620T201958Z",
        "built_with": "1.729.0",
    }
    report = run_comparison._adapt_tax_ecps_to_v2(
        {
            "compared_tax_units": 1,
            "compared_values": 1,
            "mismatch_count": 1,
            "dataset_identity": identity,
            "output_summary": [
                {
                    "surface": "ctc",
                    "output": "ctc_before_advance_payments",
                    "compared": 1,
                    "mismatches": 1,
                    "max_abs_diff": 50,
                    "max_relative_diff": 1,
                }
            ],
            "mismatches": [
                {
                    "entity_id": "tax_unit_1",
                    "surface": "ctc",
                    "output": "ctc_before_advance_payments",
                    "axiom": 100,
                    "policyengine": 150,
                    "diff": -50,
                }
            ],
        },
        {},
        suite="fiit-ecps",
    )

    # Top-level identity — verbatim from encode, so nothing is lost.
    assert report["dataset_identity"] == identity
    # Per-case dataset label is derived from identity, not the legacy constant.
    case_metadata = report["cases"][0]["metadata"]
    assert case_metadata["dataset"] == (
        "populace-us@populace-us-2024-f0af251-703bd81a565c-20260620T201958Z"
    )
    assert case_metadata["dataset_identity"] == identity


def test_tax_ecps_dashboard_adapter_keeps_identity_when_all_cases_match():
    """A clean run (no mismatches) has no case rows, but the report must still
    record which pinned artifact produced it — identity lives at top-level."""
    run_comparison = load_run_comparison_module()

    identity = {
        "country": "us",
        "source": "pinned",
        "path": None,
        "sha256": "16be6338f9d0",
        "revision": "populace-us-2024-f0af251",
        "built_with": "1.729.0",
    }
    report = run_comparison._adapt_tax_ecps_to_v2(
        {
            "compared_tax_units": 3,
            "compared_values": 3,
            "mismatch_count": 0,
            "dataset_identity": identity,
            "output_summary": [
                {
                    "surface": "ctc",
                    "output": "ctc_before_advance_payments",
                    "compared": 3,
                    "mismatches": 0,
                    "max_abs_diff": 0,
                    "max_relative_diff": 0,
                }
            ],
            "mismatches": [],
        },
        {},
        suite="fiit-ecps",
    )

    assert report["cases"] == []
    # Identity survives on the top-level even with zero case rows — this is the
    # slice `_slim_report_for_dashboard` would ship for a clean weekly run.
    slim = run_comparison._slim_report_for_dashboard(report)
    assert slim["dataset_identity"] == identity


def test_slim_report_honors_per_suite_mismatch_cap_override():
    """dashboard.max_mismatches lifts the default 1,000-row cap (#439).

    The triage pipeline reads the committed dashboard copy; a suite whose
    unexplained rows sit past the default cap declares a higher cap in its
    comparison YAML so every mismatch row persists.
    """
    run_comparison = load_run_comparison_module()

    mismatches = [
        {"case_id": f"case-{i}", "kind": "amount_difference"}
        for i in range(1500)
    ]
    report = {
        "schema_version": "axiom.comparison_report.v2.1",
        "summary": {"mismatch_count": len(mismatches)},
        "mismatches": mismatches,
        "cases": [],
    }

    # Default cap truncates and declares it.
    slim = run_comparison._slim_report_for_dashboard(dict(report))
    assert len(slim["mismatches"]) == 1000
    assert slim["dashboard_truncation"]["total_mismatches"] == 1500

    # A per-suite override above the total keeps every row, no truncation.
    full = run_comparison._slim_report_for_dashboard(
        dict(report), max_mismatches=4000
    )
    assert len(full["mismatches"]) == 1500
    assert "dashboard_truncation" not in full

    # An override below the total still truncates at the override.
    tighter = run_comparison._slim_report_for_dashboard(
        dict(report), max_mismatches=1200
    )
    assert len(tighter["mismatches"]) == 1200
    assert tighter["dashboard_truncation"]["shown_mismatches"] == 1200


def test_versioned_chunk_storage_removes_inline_case_mirrors(monkeypatch, tmp_path):
    run_comparison = load_run_comparison_module()
    monkeypatch.setattr(run_comparison, "DASHBOARD_DATA_DIR", tmp_path)
    suite_dir = tmp_path / "cases" / "bound-suite"
    suite_dir.mkdir(parents=True)
    (suite_dir / "index.json").write_text(
        json.dumps({"schema_version": "axiom_oracles.chunk_index.v1"})
    )
    report = {
        "suite": "bound-suite",
        "case_count": 1,
        "mismatches": [],
        "cases": [{"case_id": "mirrored", "matched": True}],
        "summary": {
            "comparison_count": 1,
            "match_count": 1,
            "mismatch_count": 0,
        },
    }

    slim = run_comparison._slim_report_for_dashboard(report)

    assert slim["cases"] == []
    assert slim["dashboard_truncation"] == {
        "total_mismatches": 0,
        "shown_mismatches": 0,
        "total_case_rows": 1,
        "shown_case_rows": 0,
    }
    assert report["cases"], "slimming must not mutate the full report"


def test_dashboard_writer_refreshes_versioned_chunks_before_slimming(
    monkeypatch, tmp_path
):
    from axiom_oracles.evidence import validate_suite_evidence

    run_comparison = load_run_comparison_module()
    monkeypatch.setattr(run_comparison, "DASHBOARD_DATA_DIR", tmp_path)
    suite_dir = tmp_path / "cases" / "bound-suite"
    suite_dir.mkdir(parents=True)
    (suite_dir / "chunk-0.json").write_text(
        '[{"id":"stale","r":100,"h":{},"m":[],"v":[]}]'
    )
    (suite_dir / "index.json").write_text(
        json.dumps({"schema_version": "axiom_oracles.chunk_index.v1"})
    )
    report = {
        "suite": "bound-suite",
        "case_count": 1,
        "engines": {"left": "axiom", "right": "oracle"},
        "concepts": [
            {
                "id": "benefit",
                "comparison": "amount",
                "tolerance": 0,
                "relative_tolerance": 0,
            }
        ],
        "aggregates": [
            {
                "concept": "benefit",
                "comparison_count": 1,
                "match_count": 1,
                "mismatch_count": 0,
            }
        ],
        "mismatches": [],
        "cases": [
            {
                "case_id": "fresh",
                "match_rate": 100,
                "matches": [{"concept": "benefit", "left": 2, "right": 2}],
                "mismatches": [],
                "metadata": {
                    "household_summary": {"household_size": 1},
                    "axiom_input_records": [
                        {"name": "income", "value": 5, "entity_id": "household"}
                    ],
                    "axiom_all_outputs": {"benefit": 2},
                },
            }
        ],
        "summary": {
            "comparison_count": 1,
            "match_count": 1,
            "mismatch_count": 0,
        },
    }

    run_comparison._write_dashboard_report(report, "bound-report.json")

    dashboard_report = tmp_path / "bound-report.json"
    stored = json.loads(dashboard_report.read_text())
    chunk = json.loads((suite_dir / "chunk-0.json").read_text())
    index = json.loads((suite_dir / "index.json").read_text())
    evidence = validate_suite_evidence(dashboard_report)
    generator = load_script_module("generate_chunk_indexes")
    index_current, _message = generator.generate(
        dashboard_report,
        check=True,
        strip_inline=False,
    )
    assert stored["cases"] == []
    assert chunk[0]["id"] == "fresh"
    assert chunk[0]["v"] == [{"c": "benefit", "l": 2, "x": 2}]
    assert index["input_slots"] == ["income"]
    assert index["output_slots"] == ["benefit"]
    assert evidence.valid is True
    assert evidence.binding == "bound"
    assert evidence.reconciliation == "full"
    assert index_current is True


def test_compact_full_evidence_preserves_explicit_zero_matches():
    from scripts.emit_case_artifacts import compact_case

    all_mismatch = compact_case(
        {
            "case_id": "all-mismatch",
            "matches": [],
            "mismatches": [
                {"concept": "benefit", "left": 1, "right": 2}
            ],
        },
        {},
    )
    all_match = compact_case(
        {
            "case_id": "all-match",
            "match_rate": 99.9999995,
            "matches": [{"concept": "benefit", "left": 1, "right": 1}],
            "mismatches": [],
        },
        {},
    )
    verdict_free = compact_case(
        {"case_id": "qc-shape", "matched": True, "mismatches": []},
        {},
    )

    assert all_mismatch["v"] == []
    assert all_mismatch["m"][0]["d"] == 1
    assert all_mismatch["r"] == 0.0
    assert all_match["r"] == 100.0
    assert "v" not in verdict_free


def test_skipped_versioned_run_preserves_existing_bound_artifacts(
    monkeypatch, tmp_path
):
    run_comparison = load_run_comparison_module()
    monkeypatch.setattr(run_comparison, "DASHBOARD_DATA_DIR", tmp_path)
    suite_dir = tmp_path / "cases" / "bound-suite"
    suite_dir.mkdir(parents=True)
    target = tmp_path / "bound-report.json"
    index_path = suite_dir / "index.json"
    chunk_path = suite_dir / "chunk-0.json"
    target.write_text('{"existing":"report"}')
    index_path.write_text(
        json.dumps({"schema_version": "axiom_oracles.chunk_index.v1"})
    )
    chunk_path.write_text('[{"id":"existing"}]')
    before = tuple(
        path.read_bytes() for path in (target, index_path, chunk_path)
    )

    run_comparison._write_dashboard_report(
        {
            "suite": "bound-suite",
            "case_count": 1,
            "cases": [],
            "summary": {
                "comparison_count": 1,
                "match_count": 1,
                "mismatch_count": 0,
            },
        },
        target.name,
        preserve_existing_versioned=True,
    )

    after = tuple(path.read_bytes() for path in (target, index_path, chunk_path))
    assert after == before


def _unversioned_report(suite: str, provenance: dict) -> dict:
    return {
        "schema_version": "axiom.comparison_report.v2",
        "suite": suite,
        "case_count": 1,
        "cases": [],
        "mismatches": [],
        "summary": {"comparison_count": 1, "match_count": 1, "mismatch_count": 0},
        "provenance": provenance,
    }


_REAL_PROVENANCE = {
    "generated_at": "2026-09-23T00:21:17Z",
    "run_kind": "manual",
    "rulespecs": [{"repo": "TheAxiomFoundation/rulespec-us", "sha": "f" * 40}],
}
_REEMITTED_PROVENANCE = {
    "generated_at": "2026-09-23T11:56:31Z",
    "run_kind": "affected-rerun",
    "reemitted_report": True,
}


def test_skipped_run_preserves_a_real_unversioned_dashboard_report(
    monkeypatch, tmp_path, capsys
):
    """2026-09-23: the affected rerun re-emitted NY/MD/AZ/CA/GA SNAP QC over their
    real reports. Only suites with versioned case chunks (CO) were preserved; a
    re-emission must leave ANY committed real report byte-for-byte unchanged."""
    run_comparison = load_run_comparison_module()
    monkeypatch.setattr(run_comparison, "DASHBOARD_DATA_DIR", tmp_path)
    target = tmp_path / "axiom-snapqc-ny-snap.json"
    target.write_text(
        json.dumps(_unversioned_report("ny-snap-qc", _REAL_PROVENANCE), indent=2)
    )
    (tmp_path / "manifest.json").write_text('{"reports": []}\n')
    before = (target.read_bytes(), (tmp_path / "manifest.json").read_bytes())

    run_comparison._write_dashboard_report(
        _unversioned_report("ny-snap-qc", _REEMITTED_PROVENANCE),
        target.name,
        preserve_existing_versioned=True,
    )

    assert (target.read_bytes(), (tmp_path / "manifest.json").read_bytes()) == before
    assert "a re-emission never replaces a committed report" in capsys.readouterr().out


def test_skipped_run_preserves_a_committed_reemission(monkeypatch, tmp_path, capsys):
    """The churn: a re-emission over an earlier re-emission changed only
    generated_at, and the affected rerun committed that diff for 35 EUROMOD,
    UKMOD and tariff suites sweep after sweep. Any committed copy stays."""
    run_comparison = load_run_comparison_module()
    monkeypatch.setattr(run_comparison, "DASHBOARD_DATA_DIR", tmp_path)
    reemitted = tmp_path / "axiom-euromod-uk-winter-fuel.json"
    reemitted.write_text(
        json.dumps(_unversioned_report("uk-winter-fuel", _REEMITTED_PROVENANCE))
    )
    before = reemitted.read_bytes()
    newer = dict(_REEMITTED_PROVENANCE, generated_at="2026-09-24T00:00:00Z")

    run_comparison._write_dashboard_report(
        _unversioned_report("uk-winter-fuel", newer),
        reemitted.name,
        preserve_existing_versioned=True,
    )

    assert reemitted.read_bytes() == before
    assert not (tmp_path / "manifest.json").exists()
    assert "a re-emission never replaces a committed report" in capsys.readouterr().out


def test_skipped_run_still_publishes_a_first_copy(monkeypatch, tmp_path):
    """With no committed copy there is nothing to preserve: the first report of a
    skip-capable suite is still published and added to the manifest."""
    run_comparison = load_run_comparison_module()
    monkeypatch.setattr(run_comparison, "DASHBOARD_DATA_DIR", tmp_path)

    run_comparison._write_dashboard_report(
        _unversioned_report("brand-new", _REEMITTED_PROVENANCE),
        "brand-new.json",
        preserve_existing_versioned=True,
    )

    assert json.loads((tmp_path / "brand-new.json").read_text())["provenance"][
        "reemitted_report"
    ]
    assert "brand-new.json" in json.loads((tmp_path / "manifest.json").read_text())[
        "reports"
    ]


def test_real_run_still_replaces_a_real_dashboard_report(monkeypatch, tmp_path):
    run_comparison = load_run_comparison_module()
    monkeypatch.setattr(run_comparison, "DASHBOARD_DATA_DIR", tmp_path)
    target = tmp_path / "axiom-snapqc-ny-snap.json"
    target.write_text(json.dumps(_unversioned_report("ny-snap-qc", _REAL_PROVENANCE)))
    fresher = dict(_REAL_PROVENANCE, generated_at="2026-10-01T00:00:00Z")

    run_comparison._write_dashboard_report(
        _unversioned_report("ny-snap-qc", fresher), target.name
    )

    assert (
        json.loads(target.read_text())["provenance"]["generated_at"]
        == "2026-10-01T00:00:00Z"
    )


def test_snap_qc_skip_through_main_leaves_the_real_report_untouched(
    monkeypatch, tmp_path
):
    """End to end, the 2026-09-23 path: an affected-rerun leg with no engine or
    QC file runs ``run_comparison.py ny-snap-qc``. Its own output says it
    re-emitted, and the committed real dashboard report is left alone."""
    run_comparison = load_run_comparison_module()
    committed = (
        Path(__file__).parents[1] / "dashboard/public/data/axiom-snapqc-ny-snap.json"
    )
    dashboard = tmp_path / "dashboard-data"
    dashboard.mkdir()
    target = dashboard / committed.name
    target.write_bytes(committed.read_bytes())
    (dashboard / "manifest.json").write_text(
        json.dumps({"reports": [committed.name]}, indent=2) + "\n"
    )
    assert json.loads(target.read_text())["provenance"].get("rulespecs"), (
        "precondition: the committed NY report is a real run"
    )
    before = target.read_bytes()
    monkeypatch.setattr(run_comparison, "DASHBOARD_DATA_DIR", dashboard)
    monkeypatch.setattr(
        run_comparison, "_snap_qc_skip_reason", lambda *_a, **_k: "no engine here"
    )
    monkeypatch.setenv("AXIOM_ORACLES_RUN_KIND", "affected-rerun")
    out_dir = tmp_path / "reports"
    monkeypatch.setattr(
        "sys.argv",
        ["run_comparison.py", "ny-snap-qc", "--output-dir", str(out_dir)],
    )

    assert run_comparison.main() == 0

    assert target.read_bytes() == before
    (published,) = out_dir.glob("axiom-snapqc-ny-snap-*.json")
    provenance = json.loads(published.read_text())["provenance"]
    assert provenance["reemitted_report"] is True
    assert provenance["run_kind"] == "affected-rerun"
    assert "rulespecs" not in provenance


def test_euromod_skip_through_main_leaves_a_committed_reemission_untouched(
    monkeypatch, tmp_path
):
    """End to end, the churn path: an affected-rerun leg with no EUROMOD model
    runs ``run_comparison.py uk-winter-fuel-ukmod`` while the committed report
    is itself a re-emission. The publish used to rewrite generated_at (and the
    engine label) and the bot committed that diff every sweep; the committed
    bytes now stay, and the leg's own output names no engine, because none ran."""
    import yaml

    run_comparison = load_run_comparison_module()
    config = yaml.safe_load(
        (run_comparison.COMPARISONS_DIR / "uk-winter-fuel-ukmod.yaml").read_text()
    )
    filename = config["dashboard"]["filename"]
    report = json.loads(
        (run_comparison.REPO_ROOT / "dashboard/public/data" / filename).read_text()
    )
    report["provenance"] = dict(_REEMITTED_PROVENANCE)
    report.setdefault("engines", {})["versions"] = {"axiom_rules_engine": "0.1.0"}
    dashboard = tmp_path / "dashboard-data"
    dashboard.mkdir()
    target = dashboard / filename
    target.write_text(json.dumps(report, indent=2, sort_keys=True))
    (dashboard / "manifest.json").write_text(
        json.dumps({"reports": [filename]}, indent=2) + "\n"
    )
    before = target.read_bytes()
    monkeypatch.setattr(run_comparison, "DASHBOARD_DATA_DIR", dashboard)
    monkeypatch.delenv("EUROMOD_PYTHON", raising=False)
    monkeypatch.setenv("AXIOM_ORACLES_RUN_KIND", "affected-rerun")
    # The leg's own engine checkout, which a re-emission must not claim.
    import axiom_oracles.provenance as provenance_module

    # No rules executed: keep provenance collection independent of whichever
    # configured UK checkout happens to exist on the host.
    monkeypatch.setattr(
        provenance_module,
        "rulespec_provenance",
        lambda _paths: [{"repo": "TheAxiomFoundation/rulespec-uk", "sha": None}],
    )
    monkeypatch.setattr(
        provenance_module,
        "engine_provenance",
        lambda _repo: {
            "axiom_rules_engine_sha": "e" * 40,
            "axiom_rules_engine_version": "0.2.2",
        },
    )
    out_dir = tmp_path / "reports"
    monkeypatch.setattr(
        "sys.argv",
        ["run_comparison.py", "uk-winter-fuel-ukmod", "--output-dir", str(out_dir)],
    )

    assert run_comparison.main() == 0

    assert target.read_bytes() == before
    (published,) = out_dir.glob("axiom-euromod-uk-winter-fuel-*.json")
    output = json.loads(published.read_text())
    assert output["provenance"]["reemitted_report"] is True
    assert "engine" not in output["provenance"]
    assert output["engines"]["versions"] == {"axiom_rules_engine": "0.1.0"}


def test_preserved_source_pointer_covers_every_existing_copy(monkeypatch, tmp_path):
    """A same-day skip must not overwrite the reports/ file a preserved copy's
    dispositioned block points at, versioned or not, real or re-emitted: the
    skip preserves every existing copy, so it protects every such pointer."""
    run_comparison = load_run_comparison_module()
    monkeypatch.setattr(run_comparison, "DASHBOARD_DATA_DIR", tmp_path)
    output = run_comparison.REPO_ROOT / "reports" / "pointer-target-0-2026-09-23.json"
    pointer = {
        "dispositioned": {
            "source_report": {
                "path": "reports/pointer-target-0-2026-09-23.json",
                "sha256": "0" * 64,
            }
        }
    }
    for provenance in (_REAL_PROVENANCE, _REEMITTED_PROVENANCE):
        report = _unversioned_report("pointer-suite", provenance)
        report["summary"] = {**report["summary"], **pointer}
        (tmp_path / "pointer.json").write_text(json.dumps(report))
        assert run_comparison._preserved_versioned_source_is_output(
            "pointer.json", output
        )
    # NEGATIVE: a pointer to another path, or no existing copy, protects nothing.
    other = output.with_name("pointer-target-0-2026-09-24.json")
    assert not run_comparison._preserved_versioned_source_is_output(
        "pointer.json", other
    )
    assert not run_comparison._preserved_versioned_source_is_output(
        "absent.json", output
    )


def test_dataset_label_from_identity_falls_back_without_revision():
    run_comparison = load_run_comparison_module()

    assert (
        run_comparison._dataset_label_from_identity(None, fallback="enhanced_cps")
        == "enhanced_cps"
    )
    assert (
        run_comparison._dataset_label_from_identity(
            {"country": "us"}, fallback="enhanced_cps"
        )
        == "populace-us"
    )
    # An empty dict from an error path normalizes to None → legacy label.
    assert run_comparison._normalize_dataset_identity({"dataset_identity": {}}) is None


def test_uk_efrs_dashboard_adapter_separates_known_pe_divergence():
    run_comparison = load_run_comparison_module()

    report = run_comparison._adapt_uk_efrs_to_v2(
        {
            "compared_persons": 1,
            "compared_benunits": 1,
            "compared_values": 2,
            "mismatch_count": 1,
            "mismatches": [
                {
                    "surface": "universal-credit-carer-element",
                    "entity_id": "benunit_1",
                    "output": "carer_element",
                    "axiom": 209.34,
                    "policyengine": 200.00,
                    "diff": 9.34,
                }
            ],
            "oracle_divergence_count": 1,
            "oracle_divergences": [
                {
                    "surface": "universal-credit-standard-allowance",
                    "entity_id": "benunit_2",
                    "output": "standard_allowance_single_25_or_over",
                    "axiom": 424.90,
                    "policyengine": 410.00,
                    "diff": 14.90,
                    "reason": "PolicyEngine UK forecast-indexed rate",
                    "issue_url": "https://example.test/pe-issue",
                }
            ],
            "output_summary": [
                {
                    "surface": "universal-credit-carer-element",
                    "output": "carer_element",
                    "compared": 1,
                    "mismatches": 1,
                    "oracle_divergences": 0,
                    "max_abs_diff": 9.34,
                    "max_relative_diff": 0.04,
                },
                {
                    "surface": "universal-credit-standard-allowance",
                    "output": "standard_allowance_single_25_or_over",
                    "compared": 1,
                    "mismatches": 0,
                    "oracle_divergences": 1,
                    "max_abs_diff": 14.90,
                    "max_relative_diff": 0.04,
                },
                {
                    "surface": "universal-credit-award",
                    "output": "universal_credit_award_amount",
                    "compared": 1,
                    "mismatches": 0,
                    "oracle_divergences": 0,
                    "max_abs_diff": 0,
                    "max_relative_diff": 0,
                },
            ],
            "projection_notes": ["component amount comparison"],
        },
        {},
        suite="uk-universal-credit-efrs",
    )

    assert report["schema_version"] == "axiom.comparison_report.v2"
    assert report["suite"] == "uk-universal-credit-efrs"
    assert report["summary"]["comparison_count"] == 3
    assert report["summary"]["mismatch_count"] == 2
    assert report["summary"]["true_mismatch_count"] == 1
    assert report["summary"]["known_policyengine_divergence_count"] == 1
    assert report["summary"]["mismatches_by_kind"] == [
        {"value": "amount_difference", "count": 1},
        {"value": "known_policyengine_divergence", "count": 1},
    ]
    assert report["aggregates"][0]["concept"] == "uk:benefits/universal-credit#amount"
    assert round(report["aggregates"][0]["match_rate"], 6) == round(100 / 3, 6)
    assert any(
        aggregate["concept"]
        == "uk:statutes/ukpga/2012/5/8#universal_credit_award_amount"
        for aggregate in report["aggregates"]
    )
    assert report["mismatches"][1]["kind"] == "known_policyengine_divergence"
    assert report["mismatches"][1]["issue_url"] == "https://example.test/pe-issue"


def _efrs_native_row_report(row):
    return {
        "compared_persons": 0,
        "compared_benunits": 1,
        "mismatches": [row],
        "output_summary": [
            {
                "surface": row["surface"],
                "output": row["output"],
                "compared": 1,
                "mismatches": 1,
            }
        ],
    }


@pytest.mark.parametrize("missing_engine", ["axiom", "policyengine"])
def test_uk_efrs_adapter_preserves_missing_counterpart(missing_engine):
    row = {
        "surface": "universal-credit-carer-element",
        "output": "carer_element",
        "entity_id": "benunit_1",
        "axiom": 0,
        "policyengine": 0,
    }
    del row[missing_engine]
    report = load_run_comparison_module()._adapt_uk_efrs_to_v2(
        _efrs_native_row_report(row), {}, suite="uk-universal-credit-efrs"
    )

    side = "left" if missing_engine == "axiom" else "right"
    assert report["mismatches"][0][side] is None
    evidence = {entry["engine"]: entry for entry in report["observed_outputs"]}
    assert evidence[missing_engine]["value"] is None


def test_uk_efrs_adapter_records_native_targets_and_zero_pairs():
    report = load_run_comparison_module()._adapt_uk_efrs_to_v2(
        _efrs_native_row_report(
            {
                "surface": "universal-credit-carer-element",
                "output": "carer_element",
                "entity_id": "benunit_1",
                "axiom": 0,
                "policyengine": 0,
            }
        ),
        {},
        suite="uk-universal-credit-efrs",
    )

    concept = "uk:regulations/uksi/2013/376/36#carer_element"
    axiom_target = "uk:regulations/uksi/2013/376/36#carer_element_amount"
    assert report["output_bindings"][concept] == {
        "axiom": axiom_target,
        "policyengine": "uc_carer_element",
    }
    assert {
        (entry["engine"], entry["variable"], entry["case_id"], entry["value"])
        for entry in report["observed_outputs"]
    } == {
        ("axiom", axiom_target, "uk-efrs-benunit_1", 0),
        ("policyengine", "uc_carer_element", "uk-efrs-benunit_1", 0),
    }


def test_uk_efrs_expression_has_no_final_oracle_output_evidence():
    report = load_run_comparison_module()._adapt_uk_efrs_to_v2(
        _efrs_native_row_report(
            {
                "surface": "universal-credit-award",
                "output": "universal_credit_award_amount",
                "entity_id": "benunit_1",
                "axiom": 12,
                "policyengine": 10,
            }
        ),
        {},
        suite="uk-universal-credit-efrs",
    )

    concept = "uk:statutes/ukpga/2012/5/8#universal_credit_award_amount"
    assert report["output_bindings"][concept]["policyengine"] == []
    assert not any(
        entry["engine"] == "policyengine" for entry in report["observed_outputs"]
    )


@given(st.one_of(st.none(), st.just(float("nan"))))
def test_uk_efrs_native_missing_values_never_become_returned_zero(value):
    from axiom_oracles.bridges.efrs_uk import policyengine_raw_output_value

    assert math.isnan(policyengine_raw_output_value({"pe": "vat"}, {"vat": value}))


def test_uk_efrs_dashboard_adapter_caps_known_divergence_examples():
    run_comparison = load_run_comparison_module()

    report = run_comparison._adapt_uk_efrs_to_v2(
        {
            "compared_persons": 3,
            "compared_benunits": 0,
            "compared_values": 3,
            "mismatch_count": 0,
            "mismatches": [],
            "oracle_divergence_count": 3,
            "oracle_divergences": [
                {
                    "surface": "universal-credit-carer-element",
                    "entity_id": f"person_{index}",
                    "output": "carer_element",
                    "axiom": 209.34,
                    "policyengine": 200.00,
                    "diff": 9.34,
                    "reason": "PolicyEngine UK forecast-indexed rate",
                }
                for index in range(3)
            ],
            "output_summary": [
                {
                    "surface": "universal-credit-carer-element",
                    "output": "carer_element",
                    "compared": 3,
                    "mismatches": 0,
                    "oracle_divergences": 3,
                    "max_abs_diff": 9.34,
                    "max_relative_diff": 0.04,
                }
            ],
        },
        {"dashboard": {"known_policyengine_divergence_detail_limit": 1}},
        suite="uk-universal-credit-efrs",
    )

    assert report["summary"]["mismatch_count"] == 3
    assert report["summary"]["known_policyengine_divergence_count"] == 3
    assert report["summary"]["stored_mismatch_example_count"] == 1
    assert report["summary"]["mismatches_by_kind"] == [
        {"value": "known_policyengine_divergence", "count": 3}
    ]
    assert len(report["mismatches"]) == 1
    assert len(report["cases"]) == 1


def test_uk_efrs_dashboard_adapter_maps_non_uc_surface():
    run_comparison = load_run_comparison_module()

    report = run_comparison._adapt_uk_efrs_to_v2(
        {
            "compared_persons": 1,
            "compared_benunits": 0,
            "mismatches": [],
            "oracle_divergences": [],
            "output_summary": [
                {
                    "surface": "national-insurance-final",
                    "output": "national_insurance_contribution",
                    "compared": 1,
                    "mismatches": 0,
                    "oracle_divergences": 0,
                }
            ],
        },
        {
            "dashboard": {
                "parent_concept": "uk:tax-benefits/efrs#amount",
                "parent_description": "UK tax and benefit EFRS surfaces",
            }
        },
        suite="uk-tax-benefits-efrs",
    )

    assert report["suite"] == "uk-tax-benefits-efrs"
    assert report["summary"]["comparison_count"] == 1
    assert report["aggregates"][0]["concept"] == "uk:tax-benefits/efrs#amount"
    assert report["aggregates"][1]["concept"] == (
        "uk:statutes/ukpga/1992/4/1#national_insurance_contribution"
    )


# ---------------------------------------------------------------------------
# Registry ↔ dashboard publish invariants
#
# The EUROMOD Belgium lane commits its dashboard reports directly, and the
# suites that generate them are wired through comparisons/<name>.yaml. A suite
# that names a dashboard_filename but never lands in dashboard/public/data or
# in manifest.json is "registered but unpublished" — the exact gap that hid the
# GRAPA (be-elderly-income-support) and be-social-assistance reports from the
# dashboard suite selector. These pins fail loudly if that recurs.
# ---------------------------------------------------------------------------

import yaml  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPARISONS_DIR = REPO_ROOT / "comparisons"
DASHBOARD_DATA_DIR = REPO_ROOT / "dashboard" / "public" / "data"


@pytest.mark.parametrize("state", ["al", "ma", "nc", "sc", "tn"])
def test_snap_residual_suites_pin_reviewed_policyengine_stack(state):
    config = yaml.safe_load(
        (COMPARISONS_DIR / f"{state}-snap-ecps.yaml").read_text()
    )
    params = config["runner"]["parameters"]
    run_comparison = load_run_comparison_module()

    assert params["sample_size"] == 0
    assert params["period"] == "2026-01"
    assert params["python"] == "3.13"
    assert run_comparison._resolve_pe_oracle_pins(params) == (
        "policyengine==4.18.9",
        "policyengine-us==1.767.3",
        "policyengine-core==3.30.3",
    )


def test_ri_income_tax_grid_pins_reviewed_policyengine_stack():
    config = yaml.safe_load(
        (COMPARISONS_DIR / "ri-income-tax-liability.yaml").read_text()
    )
    params = config["runner"]["parameters"]
    run_comparison = load_run_comparison_module()

    assert run_comparison._resolve_pe_oracle_pins(params) == (
        "policyengine==4.18.9",
        "policyengine-us==1.784.4",
        "policyengine-core==3.30.3",
    )


def _euromod_be_registry_configs() -> list[dict]:
    configs: list[dict] = []
    for path in sorted(COMPARISONS_DIR.glob("*.yaml")):
        if path.name.endswith(".fixtures.yaml"):
            continue
        config = yaml.safe_load(path.read_text())
        if not isinstance(config, dict):
            continue
        runner = config.get("runner") or {}
        params = runner.get("parameters") or {}
        if (
            runner.get("type") == "euromod-synthetic-compare"
            and params.get("euromod_country") == "BE"
        ):
            configs.append(config)
    return configs


def test_euromod_be_registry_reports_are_published_and_manifested():
    """Every EUROMOD-BE comparison config must have a committed dashboard
    report AND a manifest entry, so no BE suite is registered-but-unpublished."""
    manifest = json.loads((DASHBOARD_DATA_DIR / "manifest.json").read_text())
    manifest_reports = set(manifest["reports"])

    configs = _euromod_be_registry_configs()
    assert configs, "expected at least one euromod-synthetic-compare BE config"

    for config in configs:
        filename = config["dashboard"]["filename"]
        report_path = DASHBOARD_DATA_DIR / filename
        assert report_path.exists(), (
            f"{config['name']}: dashboard report {filename} is not committed"
        )
        assert filename in manifest_reports, (
            f"{config['name']}: {filename} is missing from manifest.json"
        )


def test_every_euromod_be_dashboard_report_is_manifested():
    """Guards the direct-CLI publish gap: any committed axiom-euromod-be-*.json
    report must appear in manifest.json, else the dashboard cannot load it."""
    manifest = json.loads((DASHBOARD_DATA_DIR / "manifest.json").read_text())
    manifest_reports = set(manifest["reports"])
    committed = {
        path.name for path in DASHBOARD_DATA_DIR.glob("axiom-euromod-be-*.json")
    }
    missing = sorted(committed - manifest_reports)
    assert not missing, f"committed BE reports absent from manifest.json: {missing}"


def test_be_elderly_income_support_registry_config_shape():
    """Pins the GRAPA config's BE dataset-gating workaround and switch-override
    contract so a future edit cannot silently drop the template_dataset (which
    would abort the BE run) or the manual switch semantics."""
    config = yaml.safe_load(
        (COMPARISONS_DIR / "be-elderly-income-support.yaml").read_text()
    )
    params = config["runner"]["parameters"]
    assert config["runner"]["type"] == "euromod-synthetic-compare"
    assert params["suite"] == "be-elderly-income-support"
    assert params["euromod_country"] == "BE"
    assert params["euromod_system"] == "BE_2025"
    # The dataset-name gating workaround: run under a real configuration name,
    # template rows from the bundled demo dataset.
    assert params["euromod_dataset"] == "BE_2024_c1_2015_03_e2"
    assert params["euromod_template_dataset"] == "BE_training_data"
    assert config["dashboard"]["filename"] == (
        "axiom-euromod-be-elderly-income-support.json"
    )


def test_euromod_synthetic_runner_forwards_extra_template_columns(
    monkeypatch, tmp_path
):
    run_comparison = load_run_comparison_module()
    model_root = tmp_path / "model"
    model_root.mkdir()
    engine_repo = tmp_path / "engine"
    engine_binary = engine_repo / "target" / "release" / "axiom-rules-engine"
    engine_binary.parent.mkdir(parents=True)
    engine_binary.write_text("")
    monkeypatch.setenv("EUROMOD_PYTHON", "/fake/euromod-python")
    captured = {}

    def fake_run(command, *, check, cwd, env):
        captured.update({"command": command, "check": check, "cwd": cwd, "env": env})

    monkeypatch.setattr(run_comparison.subprocess, "run", fake_run)
    # The engine directory is not a checkout; this test is about the EUROMOD
    # command, so its binary is taken as found.
    from axiom_oracles.engine_identity import engine_receipt

    monkeypatch.setattr(
        run_comparison, "_ensure_engine_binary",
        lambda repo, *, kind: engine_receipt(engine_binary),
    )
    run_comparison._run_euromod_synthetic_compare(
        {
            "axiom_rules_repo": str(engine_repo),
            "parameters": {
                "suite": "be-replacement-income-pit",
                "period": 2025,
                "sample_size": 0,
                "euromod_model_root": str(model_root),
                "euromod_extra_columns": ["drgn1", "bhl"],
            },
        },
        tmp_path / "report.json",
    )

    assert captured["env"]["EUROMOD_EXTRA_COLUMNS"] == "drgn1,bhl"


# ---------------------------------------------------------------------------
# UK fiscal-year eval-date invariant
#
# UK tax-benefit law (FA rates, Scottish Rate Resolution bands, NIC thresholds,
# benefit upratings) commences on the 6 April fiscal-year boundary, and UKMOD's
# UK_<year> system represents that fiscal year. The Axiom engine selects a
# parameter version by period.start (effective_from <= start; period.end is
# ignored), so a bare-year "2026" period — which _period_for_case resolves to a
# 1 January start — evaluates the Axiom side on the value live the previous
# January, not the fiscal-year vintage. Today that is harmless only because no
# compared parameter steps between 1 January and 6 April; a future April-6 rate
# change (e.g. the Class 3 NIC weekly rate) would silently be read at its old
# value with a Jan-1 start. This guard fails loudly if any UK suite regresses to
# a pre-fiscal-year (January) start, so the eval date stays fiscal-correct.
# ---------------------------------------------------------------------------


def _euromod_uk_registry_configs() -> list[dict]:
    configs: list[dict] = []
    for path in sorted(COMPARISONS_DIR.glob("*.yaml")):
        if path.name.endswith(".fixtures.yaml"):
            continue
        config = yaml.safe_load(path.read_text())
        if not isinstance(config, dict):
            continue
        runner = config.get("runner") or {}
        params = runner.get("parameters") or {}
        if (
            runner.get("type") == "euromod-synthetic-compare"
            and params.get("euromod_country") == "UK"
        ):
            configs.append(config)
    return configs


def _system_year(euromod_system: str) -> int:
    """Parse the fiscal year off a EUROMOD-platform system name (UK_2026 -> 2026)."""
    digits = "".join(ch for ch in str(euromod_system) if ch.isdigit())
    assert len(digits) == 4, f"cannot read a 4-digit year from system {euromod_system!r}"
    return int(digits)


def test_uk_euromod_suites_evaluate_on_or_after_the_fiscal_boundary():
    """Every UK euromod-synthetic-compare suite must evaluate the Axiom side on
    or after 6 April of its system year — never on the bare-year 1 January start.

    The check runs the real ``_period_for_case`` resolver (the one the axiom
    adapter feeds the engine), so it pins the actual eval instant the engine
    would key parameter versions off, not a reimplementation. Annual (tax_year)
    suites must start exactly on the 6 April fiscal boundary; monthly benefit
    suites (UC/PC assessment periods) start on 1 April, which is still inside the
    fiscal year and past the 1 January regression this guard forbids.
    """
    from datetime import date

    from axiom_oracles.adapters.axiom.runner import _period_for_case
    from axiom_oracles.core.case import Case

    configs = _euromod_uk_registry_configs()
    assert configs, "expected at least one euromod-synthetic-compare UK config"

    for config in configs:
        params = config["runner"]["parameters"]
        name = config.get("name", params.get("suite", "?"))
        year = _system_year(params["euromod_system"])
        resolved = _period_for_case(Case(case_id="guard", period=str(params["period"])))
        start = date.fromisoformat(resolved["start"])
        fiscal_start = date(year, 4, 6)

        assert start >= date(year, 4, 1), (
            f"{name}: Axiom eval start {start.isoformat()} is before the "
            f"{year} fiscal year — a bare-year period resolves to a 1 January "
            f"start and reads the pre-April parameter vintage. Use an explicit "
            f"fiscal-year period (e.g. '{year}-04-06')."
        )
        if resolved["period_kind"] == "tax_year":
            assert start == fiscal_start, (
                f"{name}: annual suite must evaluate on the 6 April fiscal "
                f"boundary; resolved start is {start.isoformat()}. Set "
                f"period: '{year}-04-06'."
            )


# --- provenance completion from the affected map (#296) ---------------------
#
# A `sha: null` entry for a mapped repo reads as "cannot prove fresh" to
# select_affected_suites.py, which re-selects the suite every 6-hourly sweep
# even right after a successful refresh — the encode snap/tax lanes and the
# bare-$HOME-roots lanes all stamped exactly that. The completion helper fills
# the gaps from the runner's own fresh-clone SHA or the supervised-layout
# checkout, and never invents anything else.


def _completion_fixture(monkeypatch, tmp_path, mapped_repos):
    run_comparison = load_run_comparison_module()
    comparisons = tmp_path / "comparisons"
    comparisons.mkdir()
    (comparisons / "affected_map.json").write_text(
        json.dumps(
            {
                "suites": [
                    {"suite": "demo-suite", "name": "demo", "repos": mapped_repos}
                ]
            }
        )
    )
    monkeypatch.setattr(run_comparison, "COMPARISONS_DIR", comparisons)
    config = {"name": "demo", "dashboard": {"suite": "demo-suite"}}
    return run_comparison, config


def _rulespec_identities(entries):
    return {(entry["repo"], entry["sha"]) for entry in entries}


def _clean_rulespec_entry(repo, sha, root):
    return {
        "repo": repo,
        "sha": sha,
        "dirty": False,
        "sha_toplevel": str(root.resolve()),
        "worktree_toplevel": str(root.resolve()),
    }


def test_completion_fills_missing_repo_from_convention_checkout(
    monkeypatch, tmp_path
):
    rc, config = _completion_fixture(
        monkeypatch, tmp_path, ["TheAxiomFoundation/rulespec-us-az"]
    )
    checkout = tmp_path / "rulespec-us-az"
    checkout.mkdir()
    import axiom_oracles.provenance as provenance

    monkeypatch.setattr(
        provenance, "resolve_rulespec_checkout", lambda slug: checkout
    )
    monkeypatch.setattr(rc, "_git_head_sha", lambda repo: "a" * 40)

    completed = rc._complete_rulespecs_from_affected_map(config, {}, [])
    # The faked SHA sits on a directory git cannot inspect, so the worktree
    # state is recorded as unverifiable rather than assumed clean.
    assert completed == [
        {
            "repo": "TheAxiomFoundation/rulespec-us-az",
            "sha": "a" * 40,
            "dirty": None,
            "sha_toplevel": None,
            "worktree_toplevel": None,
        }
    ]


def test_completion_prefers_runner_clone_sha_for_rulespec_us(monkeypatch, tmp_path):
    rc, config = _completion_fixture(
        monkeypatch, tmp_path, ["TheAxiomFoundation/rulespec-us"]
    )
    import axiom_oracles.provenance as provenance

    monkeypatch.setattr(
        provenance,
        "resolve_rulespec_checkout",
        lambda slug: pytest.fail("clone SHA must win over convention lookup"),
    )
    runner = {"_cloned_rulespec_us_sha": "b" * 40}
    # The fiit lane's remote fallback produced a sha-less entry; the clone SHA
    # must fill it in place rather than duplicating the repo.
    completed = rc._complete_rulespecs_from_affected_map(
        config, runner, [{"repo": "TheAxiomFoundation/rulespec-us", "sha": None}]
    )
    assert completed == [{"repo": "TheAxiomFoundation/rulespec-us", "sha": "b" * 40}]


def test_completion_never_overrides_declared_path_sha(monkeypatch, tmp_path):
    rc, config = _completion_fixture(
        monkeypatch, tmp_path, ["TheAxiomFoundation/rulespec-us"]
    )
    declared = [{"repo": "TheAxiomFoundation/rulespec-us", "sha": "c" * 40}]
    completed = rc._complete_rulespecs_from_affected_map(
        config, {"_cloned_rulespec_us_sha": "d" * 40}, list(declared)
    )
    assert completed == declared


def test_completion_keeps_null_sha_when_nothing_resolves(monkeypatch, tmp_path):
    """NEGATIVE: an unresolvable repo stays `sha: null` — the selector's
    conservative "cannot prove fresh" reading must survive, not be papered
    over with an invented SHA."""
    rc, config = _completion_fixture(
        monkeypatch, tmp_path, ["TheAxiomFoundation/rulespec-us-nv"]
    )
    import axiom_oracles.provenance as provenance

    monkeypatch.setattr(provenance, "resolve_rulespec_checkout", lambda slug: None)
    completed = rc._complete_rulespecs_from_affected_map(config, {}, [])
    assert completed == [{"repo": "TheAxiomFoundation/rulespec-us-nv", "sha": None}]


def test_completion_tolerates_missing_map(monkeypatch, tmp_path):
    run_comparison = load_run_comparison_module()
    monkeypatch.setattr(run_comparison, "COMPARISONS_DIR", tmp_path / "nowhere")
    entries = [{"repo": "TheAxiomFoundation/rulespec-us", "sha": None}]
    assert (
        run_comparison._complete_rulespecs_from_affected_map(
            {"name": "demo"}, {}, entries
        )
        == entries
    )


def test_archived_clone_run_is_never_stamped_fresh(monkeypatch, tmp_path):
    """NEGATIVE, end to end: a run whose declared checkout is a clone of an
    archived state repo (remote rulespec-us-co) read frozen rules. Its stamp
    keeps that name, completion vouches for no rulespec-us SHA (not the
    runner's clone SHA, not the convention checkout), and the selector reads
    "unknown SHA" and reruns the suite instead of calling it fresh."""
    from axiom_oracles import provenance
    from axiom_oracles.provenance import rulespec_provenance

    clone = tmp_path / "clone"
    clone.mkdir()
    for args in (
        ["init", "-q"],
        ["config", "user.email", "t@t"],
        ["config", "user.name", "t"],
        [
            "remote", "add", "origin",
            "https://github.com/TheAxiomFoundation/rulespec-us-co.git",
        ],
    ):
        subprocess.run(["git", "-C", str(clone), *args], check=True)
    (clone / "f.txt").write_text("x")
    subprocess.run(["git", "-C", str(clone), "add", "."], check=True)
    subprocess.run(["git", "-C", str(clone), "commit", "-qm", "init"], check=True)

    rc, config = _completion_fixture(
        monkeypatch, tmp_path, ["TheAxiomFoundation/rulespec-us"]
    )
    monorepo = tmp_path / "monorepo"
    monorepo_head = _provenance_checkout(
        monorepo, "TheAxiomFoundation/rulespec-us", "current country rules"
    )
    monkeypatch.setattr(
        provenance, "resolve_rulespec_checkout", lambda slug: monorepo
    )

    stamped = rulespec_provenance([clone])
    assert [e["repo"] for e in stamped] == ["TheAxiomFoundation/rulespec-us-co"]
    completed = rc._complete_rulespecs_from_affected_map(
        config, {"_cloned_rulespec_us_sha": "b" * 40}, stamped
    )
    assert {"repo": "TheAxiomFoundation/rulespec-us", "sha": None} in completed

    spec = importlib.util.spec_from_file_location(
        "select_affected_suites",
        Path(__file__).parents[1] / "scripts" / "select_affected_suites.py",
    )
    sel = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sel)
    affected_map = json.loads((rc.COMPARISONS_DIR / "affected_map.json").read_text())
    report = {"suite": "demo-suite", "provenance": {"rulespecs": completed}}
    [decision] = sel.select(
        affected_map,
        {"TheAxiomFoundation/rulespec-us": monorepo_head},
        {"demo-suite": report},
    )
    assert "rulespec-us: report ran against unknown SHA" in decision["reason"]

    # Control: the same run through a monorepo checkout is completed and fresh.
    completed = rc._complete_rulespecs_from_affected_map(config, {}, [])
    assert completed == [
        _clean_rulespec_entry("TheAxiomFoundation/rulespec-us", monorepo_head, monorepo)
    ]
    report = {"suite": "demo-suite", "provenance": {"rulespecs": completed}}
    assert sel.select(
        affected_map,
        {"TheAxiomFoundation/rulespec-us": monorepo_head},
        {"demo-suite": report},
    ) == []


@pytest.mark.parametrize(
    "archived_slug",
    [
        "TheAxiomFoundation/rulespec-us-co",
        "theaxiomfoundation/rulespec-us-co",
        "TheAxiomFoundation/RuleSpec-US-CO",
        "THEAXIOMFOUNDATION/RULESPEC-US-CO",
    ],
)
@pytest.mark.parametrize("root_order", ["archived-only", "archived-first", "country-first"])
def test_absorbed_layer_keeps_country_sha_unknown(
    archived_slug, root_order, monkeypatch, tmp_path
):
    """Any absorbed layer prevents country freshness, regardless of casing,
    root order, an already stamped country SHA, or a runner's cloned SHA.
    Raw archived provenance must retain the actual origin and HEAD.
    """
    from axiom_oracles import provenance

    country_slug = "TheAxiomFoundation/rulespec-us"
    rc, config = _completion_fixture(monkeypatch, tmp_path, [country_slug])
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("AXIOM_RULESPEC_US_ROOT", raising=False)

    def checkout(path, slug, content):
        path.mkdir(parents=True)
        for args in (
            ["init", "-q"],
            ["config", "user.name", "test"],
            ["config", "user.email", "test@invalid"],
            ["config", "commit.gpgsign", "false"],
            ["remote", "add", "origin", f"https://github.com/{slug}.git"],
        ):
            subprocess.run(["git", "-C", str(path), *args], check=True)
        (path / "fixture.txt").write_text(content)
        subprocess.run(["git", "-C", str(path), "add", "fixture.txt"], check=True)
        subprocess.run(["git", "-C", str(path), "commit", "-qm", "fixture"], check=True)
        return provenance._git_sha(path)

    archived = tmp_path / "archived"
    monorepo = tmp_path / "TheAxiomFoundation" / "rulespec-us"
    archived_sha = checkout(archived, archived_slug, "frozen")
    country_sha = checkout(monorepo, country_slug, "current")
    roots = {
        "archived-only": [archived],
        "archived-first": [archived, monorepo],
        "country-first": [monorepo, archived],
    }[root_order]
    config["runner"] = {
        "parameters": {"rulespec_roots": [str(path) for path in roots]},
        "_cloned_rulespec_us_sha": country_sha,
    }
    output = tmp_path / "output.json"
    output.write_text("{}")
    block = rc._build_run_provenance(config, "axiom-oracles-compare", output)
    assert _clean_rulespec_entry(archived_slug, archived_sha, archived) in block["rulespecs"]
    assert (country_slug, None) in _rulespec_identities(block["rulespecs"])

    selector = load_script_module("select_affected_suites")
    affected_map = json.loads((rc.COMPARISONS_DIR / "affected_map.json").read_text())
    [decision] = selector.select(
        affected_map, {country_slug: country_sha}, {"demo-suite": {"provenance": block}}
    )
    assert "rulespec-us: report ran against unknown SHA" in decision["reason"]

    # A run using only the live country checkout still proves freshness.
    config["runner"]["parameters"]["rulespec_roots"] = [str(monorepo)]
    block = rc._build_run_provenance(config, "axiom-oracles-compare", output)
    assert block["rulespecs"] == [_clean_rulespec_entry(country_slug, country_sha, monorepo)]
    assert selector.select(
        affected_map, {country_slug: country_sha}, {"demo-suite": {"provenance": block}}
    ) == []


def _provenance_checkout(path, slug, content, filename="fixture.txt"):
    """Create distinct real checkout SHAs for completion/selector regressions."""
    from axiom_oracles import provenance

    path.mkdir(parents=True)
    for args in (
        ["init", "-q"],
        ["config", "user.name", "test"],
        ["config", "user.email", "test@invalid"],
        ["config", "commit.gpgsign", "false"],
        ["remote", "add", "origin", f"https://github.com/{slug}.git"],
    ):
        subprocess.run(["git", "-C", str(path), *args], check=True)
    fixture = path / filename
    fixture.parent.mkdir(parents=True, exist_ok=True)
    fixture.write_text(content)
    subprocess.run(["git", "-C", str(path), "add", filename], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-qm", "fixture"], check=True)
    return provenance._git_sha(path)


@pytest.mark.parametrize(
    "origin",
    [
        "theaxiomfoundation/RuleSpec-US",
        "someone/rulespec-us",
        "TheAxiomFoundation/rulespec-us",
    ],
)
def test_declared_country_checkout_never_borrows_convention_sha(
    origin, monkeypatch, tmp_path
):
    """The TANF symlink's own SHA wins; a contradictory origin stays unknown."""
    country = "TheAxiomFoundation/rulespec-us"
    rc, config = _completion_fixture(monkeypatch, tmp_path, [country])
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("AXIOM_RULESPEC_US_ROOT", raising=False)
    declared = tmp_path / "declared" / "rulespec-us"
    convention = tmp_path / "TheAxiomFoundation" / "rulespec-us"
    actual_sha = _provenance_checkout(declared, origin, "rules actually read")
    convention_sha = _provenance_checkout(convention, country, "new upstream rules")
    assert actual_sha != convention_sha
    link = tmp_path / "rulespec-us"
    link.symlink_to(declared, target_is_directory=True)
    config["runner"] = {"parameters": {"rulespec_roots": [str(link)]}}
    assert rc._resolve_path(str(link), "rulespec_roots") == declared.resolve()
    output = tmp_path / "output.json"
    output.write_text("{}")

    block = rc._build_run_provenance(config, "axiom-oracles-compare", output)

    assert _clean_rulespec_entry(origin, actual_sha, declared) in block["rulespecs"]
    expected = actual_sha if origin.casefold() == country.casefold() else None
    assert (country, expected) in _rulespec_identities(block["rulespecs"])
    if expected:
        assert _clean_rulespec_entry(country, expected, declared) in block["rulespecs"]
    assert all(entry["sha"] != convention_sha for entry in block["rulespecs"])
    selector = load_script_module("select_affected_suites")
    affected_map = json.loads((rc.COMPARISONS_DIR / "affected_map.json").read_text())
    reports = {"demo-suite": {"provenance": block}}
    assert len(selector.select(affected_map, {country: convention_sha}, reports)) == 1
    assert bool(selector.select(affected_map, {country: actual_sha}, reports)) == (
        expected is None
    )


@pytest.mark.parametrize("country_path_kind", ["checkout", "jurisdiction"])
@pytest.mark.parametrize("foreign_first", [True, False])
@pytest.mark.parametrize(
    "foreign_slug", ["someone/rulespec-us", "someone/custom-repo", "TheAxiomFoundation/rulespec-uk"]
)
def test_mixed_foreign_roots_never_prove_country_freshness(
    foreign_slug, country_path_kind, foreign_first, monkeypatch, tmp_path
):
    """Real staging and selection reproduce the review's mixed-origin probe."""
    from axiom_oracles.engine_compat import explicit_engine_roots, stage_pure_root

    country = "TheAxiomFoundation/rulespec-us"
    rc, config = _completion_fixture(monkeypatch, tmp_path, [country])
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("AXIOM_RULESPEC_US_ROOT", raising=False)
    foreign = tmp_path / "foreign" / "rulespec-us"
    legitimate = tmp_path / "country" / "rulespec-us"
    foreign_sha = _provenance_checkout(
        foreign, foreign_slug, "foreign rules actually staged\n", "us-co/fixture.yaml"
    )
    country_sha = _provenance_checkout(
        legitimate, country, "legitimate country rules\n", "us-co/fixture.yaml"
    )
    assert foreign_sha != country_sha
    country_path = legitimate if country_path_kind == "checkout" else legitimate / "us-co"
    paths = [foreign, country_path] if foreign_first else [country_path, foreign]
    roots = explicit_engine_roots(paths)
    # The runtime stages only canonical checkouts: a rulespec-us directory whose
    # origin is not TheAxiomFoundation/rulespec-us (a fork, another repository)
    # is never an engine root.
    foreign_canonical = foreign_slug.casefold() == "theaxiomfoundation/rulespec-us"
    assert (foreign.resolve() in roots) == foreign_canonical
    staged = [stage_pure_root(root, {"us-co"}, tmp_path / "stage") for root in roots]
    if foreign_canonical and (foreign_first or country_path_kind == "jurisdiction"):
        expected_content = "foreign rules actually staged\n"
    elif country_path_kind == "checkout":
        expected_content = "legitimate country rules\n"
    else:
        expected_content = None
    if expected_content is None:
        assert staged == []
    else:
        assert (staged[0] / "us-co" / "fixture.yaml").read_text() == expected_content
    config["runner"] = {"parameters": {"rulespec_roots": [str(path) for path in paths]}}
    output = tmp_path / "output.json"
    output.write_text("{}")

    block = rc._build_run_provenance(config, "axiom-oracles-compare", output)

    assert _clean_rulespec_entry(foreign_slug, foreign_sha, foreign) in block["rulespecs"]
    assert (country, None) in _rulespec_identities(block["rulespecs"])
    selector = load_script_module("select_affected_suites")
    affected_map = json.loads((rc.COMPARISONS_DIR / "affected_map.json").read_text())
    [decision] = selector.select(
        affected_map, {country: country_sha}, {"demo-suite": {"provenance": block}}
    )
    assert "rulespec-us: report ran against unknown SHA" in decision["reason"]

    # A separate country's declared checkout cannot invalidate US freshness.
    uk = tmp_path / "uk" / "rulespec-uk"
    _provenance_checkout(uk, "TheAxiomFoundation/rulespec-uk", "UK rules")
    config["runner"]["parameters"]["rulespec_roots"] = [str(uk), str(country_path)]
    block = rc._build_run_provenance(config, "axiom-oracles-compare", output)
    assert _clean_rulespec_entry(country, country_sha, legitimate) in block["rulespecs"]
    assert selector.select(
        affected_map, {country: country_sha}, {"demo-suite": {"provenance": block}}
    ) == []


def test_completion_property_over_mixed_declared_roots(monkeypatch, tmp_path):
    """Retain all original root orders, adding foreign pairs and generated orders.

    The finite domain and Hypothesis cover archived and foreign checkouts,
    country checkouts, jurisdiction directories within monorepos, and roots
    without a SHA. Freshness requires one agreed SHA from the declared roots;
    unrelated convention/clone SHAs can never fill missing evidence.
    """
    from axiom_oracles import provenance

    country = "TheAxiomFoundation/rulespec-us"
    rc, config = _completion_fixture(monkeypatch, tmp_path, [country])
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("AXIOM_RULESPEC_US_ROOT", raising=False)
    convention = tmp_path / "TheAxiomFoundation" / "rulespec-us"
    borrowed_sha = _provenance_checkout(convention, country, "unread checkout")
    checkout = tmp_path / "country" / "rulespec-us"
    country_sha = _provenance_checkout(
        checkout, "theaxiomfoundation/RuleSpec-US", "declared country"
    )
    monorepo = tmp_path / "monorepo"
    monorepo_sha = _provenance_checkout(monorepo, country, "declared monorepo")
    jurisdiction = monorepo / "us-co"
    jurisdiction.mkdir()
    archived = tmp_path / "archived"
    archived_slug = "THEAXIOMFOUNDATION/RuleSpec-US-CO"
    archived_sha = _provenance_checkout(archived, archived_slug, "archived rules")
    bare = tmp_path / "bare" / "rulespec-us"
    bare.mkdir(parents=True)
    missing = tmp_path / "missing" / "rulespec-us"
    foreign_slug = "someone/rulespec-us"
    foreign = tmp_path / "foreign" / "rulespec-us"
    foreign_sha = _provenance_checkout(foreign, foreign_slug, "foreign rules")
    foreign_jurisdiction = foreign / "us-co"
    foreign_jurisdiction.mkdir()
    original_roots = [checkout, jurisdiction, archived, bare, missing]
    roots = [*original_roots, foreign, foreign_jurisdiction]
    own_shas = {checkout: country_sha, jurisdiction: monorepo_sha}
    assert len({borrowed_sha, country_sha, monorepo_sha, archived_sha}) == 4
    orders = [order for size in range(1, 4) for order in permutations(original_roots, size)]
    orders.extend([(checkout, checkout), (jurisdiction, jurisdiction)])
    for foreign_path in (foreign, foreign_jurisdiction):
        for country_path in (checkout, jurisdiction):
            orders.extend([(foreign_path, country_path), (country_path, foreign_path)])
    output = tmp_path / "output.json"
    output.write_text("{}")
    selector = load_script_module("select_affected_suites")
    affected_map = json.loads((rc.COMPARISONS_DIR / "affected_map.json").read_text())

    def check_order(order):
        config["runner"] = {
            "parameters": {"rulespec_roots": [str(root) for root in order]},
            "_cloned_rulespec_us_sha": borrowed_sha,
        }
        block = rc._build_run_provenance(config, "axiom-oracles-compare", output)
        shas = {own_shas.get(root) for root in order}
        expected = next(iter(shas)) if len(shas) == 1 else None
        canonical = [entry for entry in block["rulespecs"] if entry["repo"] == country]
        assert canonical and {entry["sha"] for entry in canonical} == {expected}, order
        assert all(entry["sha"] != borrowed_sha for entry in block["rulespecs"]), order
        if archived in order:
            assert _clean_rulespec_entry(archived_slug, archived_sha, archived) in block["rulespecs"]
        if foreign in order or foreign_jurisdiction in order:
            assert (foreign_slug, foreign_sha) in _rulespec_identities(block["rulespecs"])
            assert all(
                entry["sha_toplevel"] == entry["worktree_toplevel"] == str(foreign.resolve())
                for entry in block["rulespecs"] if entry["repo"] == foreign_slug
            )
        if expected:
            for root in set(order):
                measured_root = monorepo if root == jurisdiction else root
                assert _clean_rulespec_entry(country, expected, measured_root) in canonical
        reports = {"demo-suite": {"provenance": block}}
        for head in (borrowed_sha, country_sha, monorepo_sha):
            assert bool(selector.select(affected_map, {country: head}, reports)) == (
                expected != head
            ), (order, head)
        # Bare and absent roots have no enclosing Git repository or known SHA.
        if bare in order or missing in order:
            assert provenance._git_sha(bare if bare in order else missing) is None

    @settings(max_examples=40, derandomize=True, deadline=None, database=None)
    @given(st.lists(st.sampled_from(roots), min_size=1, max_size=8))
    def check_generated_order(order):
        check_order(order)

    check_generated_order()

    for order in orders:
        check_order(order)


@pytest.mark.parametrize("compiler_kind", ["foreign", "same-sha"])
def test_composed_program_provenance_includes_separate_compiler_roots(
    compiler_kind, monkeypatch, tmp_path
):
    """Composition roots cannot hide a different checkout read by compilation."""
    country = "TheAxiomFoundation/rulespec-us"
    foreign_slug = "someone/custom-rules"
    rc, config = _completion_fixture(monkeypatch, tmp_path, [country])
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("AXIOM_RULESPEC_US_ROOT", raising=False)
    monkeypatch.delenv("AXIOM_RULESPEC_ROOT", raising=False)
    monkeypatch.delenv("AXIOM_RULESPEC_REPO_ROOTS", raising=False)
    legitimate = tmp_path / "legitimate" / "rulespec-us"
    compiler_root = tmp_path / "compiler" / "rulespec-us"
    country_sha = _provenance_checkout(
        legitimate, country, "legitimate jurisdiction\n", "us-co/fixture.yaml"
    )
    if compiler_kind == "foreign":
        compiler_sha = _provenance_checkout(
            compiler_root, foreign_slug, "FOREIGN jurisdiction\n", "us-co/fixture.yaml"
        )
    else:
        _clone_provenance_checkout(legitimate, compiler_root, country)
        compiler_sha = country_sha

    compose = tmp_path / "axiom-compose"
    compose.touch()
    program = tmp_path / "program.yaml"
    program.write_text("format: axiom-programs/v1\n")
    params = {
        "rulespec_roots": [str(legitimate / "us-co")],
        "axiom_rulespec_repo_roots": str(compiler_root.parent),
        "axiom_compose_binary": str(compose),
        "axiom_program": str(program),
        "axiom_composed_program": str(tmp_path / "composed.yaml"),
        "axiom_compiled_program": str(tmp_path / "compiled.json"),
    }
    config["runner"] = {"parameters": params}
    output = tmp_path / "output.json"
    output.write_text("{}")
    captured = {}
    real_run = subprocess.run

    def fake_run(cmd, **kwargs):
        if cmd[0] == str(compose):
            Path(cmd[cmd.index("-o") + 1]).write_text(
                'format: rulespec/v1\nmodule: {kind: composition}\n'
                'imports: ["us-co:fixture"]\nrules: []\n'
            )
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[0].endswith("/axiom-rules-engine"):
            roots = [Path(cmd[i + 1]) for i, arg in enumerate(cmd) if arg == "--rulespec-root"]
            captured["verb"] = cmd[1]
            captured["input"] = (
                (roots[0] / "us-co" / "fixture.yaml").read_text() if roots else None
            )
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(rc.subprocess, "run", fake_run)
    monkeypatch.setattr(rc.tempfile, "tempdir", str(tmp_path))
    rc._ensure_composed_axiom_program(params, tmp_path / "engine")
    # A checkout whose origin is another repository is never handed to the
    # engine; provenance below still records it, so freshness stays unknown.
    assert captured == {
        "verb": "compile-composed",
        "input": None if compiler_kind == "foreign" else "legitimate jurisdiction\n",
    }

    block = rc._build_run_provenance(config, "axiom-oracles-compare", output)
    expected = None if compiler_kind == "foreign" else country_sha
    if compiler_kind == "foreign":
        assert _clean_rulespec_entry(foreign_slug, compiler_sha, compiler_root) in block["rulespecs"]
    assert (country, expected) in _rulespec_identities(block["rulespecs"])
    if expected:
        assert block["rulespecs"] == [
            _clean_rulespec_entry(country, expected, path)
            for path in (legitimate, compiler_root)
        ]
    selector = load_script_module("select_affected_suites")
    affected_map = json.loads((rc.COMPARISONS_DIR / "affected_map.json").read_text())
    decisions = selector.select(
        affected_map, {country: country_sha}, {"demo-suite": {"provenance": block}}
    )
    assert bool(decisions) == (expected is None)
    if decisions:
        assert "rulespec-us: report ran against unknown SHA" in decisions[0]["reason"]


def _clone_provenance_checkout(source, target, slug):
    """A second checkout with identical commit evidence, including its origin."""
    target.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "clone", "-q", "--no-hardlinks", str(source), str(target)], check=True
    )
    subprocess.run(
        ["git", "-C", str(target), "remote", "set-url", "origin", f"https://github.com/{slug}.git"],
        check=True,
    )


@pytest.mark.parametrize("workspace_kind", ["unversioned", "different-sha", "same-sha"])
def test_adapter_provenance_includes_discovered_workspace_child(
    workspace_kind, monkeypatch, tmp_path
):
    """Every discovered compiler child contributes SHA evidence, including None."""
    from axiom_oracles.adapters.axiom.runner import (
        AxiomRulesRunner,
        _default_rulespec_repo_roots,
    )
    from axiom_oracles.provenance import _git_sha

    country = "TheAxiomFoundation/rulespec-us"
    rc, config = _completion_fixture(monkeypatch, tmp_path, [country])
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("AXIOM_RULESPEC_US_ROOT", raising=False)
    monkeypatch.delenv("AXIOM_RULESPEC_ROOT", raising=False)
    legitimate = tmp_path / "legitimate" / "rulespec-us"
    country_sha = _provenance_checkout(
        legitimate, country, "legitimate jurisdiction\n", "us-co/fixture.yaml"
    )
    workspace = tmp_path / "workspace"
    child = workspace / "rulespec-us"
    if workspace_kind == "unversioned":
        (child / "us-co").mkdir(parents=True)
        (child / "us-co" / "fixture.yaml").write_text("UNVERSIONED jurisdiction\n")
        assert _git_sha(child) is None
    elif workspace_kind == "different-sha":
        child_sha = _provenance_checkout(
            child, country, "different jurisdiction\n", "us-co/fixture.yaml"
        )
        assert child_sha != country_sha
    else:
        _clone_provenance_checkout(legitimate, child, country)
        assert _git_sha(child) == country_sha
    monkeypatch.setenv(
        "AXIOM_RULESPEC_REPO_ROOTS", rc._rulespec_repo_roots_env([str(workspace)])
    )
    assert _default_rulespec_repo_roots() == (workspace,)
    monkeypatch.setattr(rc.tempfile, "tempdir", str(tmp_path))
    captured = {}

    def fake_engine(cmd, **kwargs):
        roots = [Path(cmd[i + 1]) for i, arg in enumerate(cmd) if arg == "--rulespec-root"]
        captured["verb"] = cmd[1]
        captured["input"] = (roots[0] / "us-co" / "fixture.yaml").read_text()
        return subprocess.CompletedProcess(cmd, 0, "", "")

    runner = AxiomRulesRunner(
        binary_path=tmp_path / "axiom-rules-engine",
        program_imports=("us-co:fixture",),
        subprocess_run=fake_engine,
    )
    generated = tmp_path / "generated"
    generated.mkdir()
    try:
        program = runner._program_path(generated)
        runner._artifact_path(generated, program)
    finally:
        if runner._staged_roots is not None:
            runner._staged_roots._tmp.cleanup()
    expected_input = {
        "unversioned": "UNVERSIONED jurisdiction\n",
        "different-sha": "different jurisdiction\n",
        "same-sha": "legitimate jurisdiction\n",
    }[workspace_kind]
    assert captured == {"verb": "compile-composed", "input": expected_input}
    config["runner"] = {
        "parameters": {
            "rulespec_roots": [str(workspace), str(legitimate)],
            "axiom_rulespec_repo_roots": str(workspace),
        }
    }
    output = tmp_path / "output.json"
    output.write_text("{}")

    block = rc._build_run_provenance(config, "axiom-oracles-compare", output)
    expected = country_sha if workspace_kind == "same-sha" else None
    canonical = [entry for entry in block["rulespecs"] if entry["repo"] == country]
    assert canonical and {entry["sha"] for entry in canonical} == {expected}
    if expected:
        assert {_entry["sha_toplevel"] for _entry in canonical} == {
            str(path.resolve()) for path in (child, legitimate)
        }
        assert all(_clean_rulespec_entry(country, expected, Path(entry["sha_toplevel"])) == entry
                   for entry in canonical)
    selector = load_script_module("select_affected_suites")
    affected_map = json.loads((rc.COMPARISONS_DIR / "affected_map.json").read_text())
    decisions = selector.select(
        affected_map, {country: country_sha}, {"demo-suite": {"provenance": block}}
    )
    assert bool(decisions) == (expected is None)
    if decisions:
        assert "rulespec-us: report ran against unknown SHA" in decisions[0]["reason"]


def test_completion_property_over_composition_compiler_and_child_roots(
    monkeypatch, tmp_path
):
    """All contributing roots must have one agreeing SHA and country origin.

    Build root sets independently from both config fields, including direct
    jurisdiction roots and workspace parents whose country child is discovered
    by the compiler. Unknown, foreign and disagreeing evidence is never fresh.
    """
    country = "TheAxiomFoundation/rulespec-us"
    foreign_slug = "someone/custom-rules"
    rc, config = _completion_fixture(monkeypatch, tmp_path, [country])
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("AXIOM_RULESPEC_US_ROOT", raising=False)
    monkeypatch.delenv("AXIOM_RULESPEC_ROOT", raising=False)
    monkeypatch.delenv("AXIOM_RULESPEC_REPO_ROOTS", raising=False)
    known = tmp_path / "known" / "rulespec-us"
    known_sha = _provenance_checkout(
        known, country, "known jurisdiction\n", "us-co/fixture.yaml"
    )
    same = tmp_path / "same" / "rulespec-us"
    _clone_provenance_checkout(known, same, country)
    different = tmp_path / "different" / "rulespec-us"
    different_sha = _provenance_checkout(
        different, country, "different jurisdiction\n", "us-co/fixture.yaml"
    )
    assert different_sha != known_sha
    foreign = tmp_path / "foreign" / "rulespec-us"
    foreign_sha = _provenance_checkout(
        foreign, foreign_slug, "foreign jurisdiction\n", "us-co/fixture.yaml"
    )
    bare = tmp_path / "bare" / "rulespec-us"
    (bare / "us-co").mkdir(parents=True)
    (bare / "us-co" / "fixture.yaml").write_text("unversioned jurisdiction\n")
    # Each observation represents the country input reached through that path;
    # a parent workspace reaches its child, not an unrelated convention repo.
    observations = {
        known: known_sha,
        known / "us-co": known_sha,
        known.parent: known_sha,
        same: known_sha,
        same.parent: known_sha,
        different: different_sha,
        different / "us-co": different_sha,
        different.parent: different_sha,
        foreign: None,
        foreign / "us-co": None,
        foreign.parent: None,
        bare: None,
        bare / "us-co": None,
        bare.parent: None,
    }
    composer_paths = tuple(observations)
    compiler_paths = (None, known, known.parent, same, same.parent, different,
                      different.parent, foreign, foreign.parent, bare, bare.parent)
    output = tmp_path / "output.json"
    output.write_text("{}")
    selector = load_script_module("select_affected_suites")
    affected_map = json.loads((rc.COMPARISONS_DIR / "affected_map.json").read_text())

    def check_roots(composer_roots, compiler_root):
        params = {"rulespec_roots": [str(path) for path in composer_roots]}
        if compiler_root is not None:
            params["axiom_rulespec_repo_roots"] = str(compiler_root)
        config["runner"] = {"parameters": params}
        read_paths = [*composer_roots, *([compiler_root] if compiler_root else [])]
        shas = {observations[path] for path in read_paths}
        expected = next(iter(shas)) if len(shas) == 1 else None
        block = rc._build_run_provenance(config, "axiom-oracles-compare", output)
        canonical = [entry for entry in block["rulespecs"] if entry["repo"] == country]
        assert canonical and {entry["sha"] for entry in canonical} == {expected}, read_paths
        if any(path in (foreign, foreign / "us-co", foreign.parent) for path in read_paths):
            assert (foreign_slug, foreign_sha) in _rulespec_identities(block["rulespecs"])
            assert all(
                entry["sha_toplevel"] == entry["worktree_toplevel"] == str(foreign.resolve())
                for entry in block["rulespecs"] if entry["repo"] == foreign_slug
            )
        if expected:
            for path in read_paths:
                measured_root = next(
                    root for root in (known, same, different)
                    if path in (root, root / "us-co", root.parent)
                )
                assert _clean_rulespec_entry(country, expected, measured_root) in canonical
        reports = {"demo-suite": {"provenance": block}}
        for head in (known_sha, different_sha):
            assert bool(selector.select(affected_map, {country: head}, reports)) == (
                expected != head
            ), (read_paths, head)

    @settings(max_examples=40, derandomize=True, deadline=None, database=None)
    @given(
        st.lists(st.sampled_from(composer_paths), min_size=1, max_size=4),
        st.sampled_from(compiler_paths),
    )
    def check_generated_roots(composer_roots, compiler_root):
        check_roots(composer_roots, compiler_root)

    check_generated_roots()
    # Retain both executed bypasses and controls even if generation changes.
    for composer_roots, compiler_root in (
        ([known / "us-co"], foreign.parent),
        ([bare.parent, known], bare.parent),
        ([known], different.parent),
        ([known / "us-co"], same.parent),
        ([known.parent, same], same.parent),
        ([different], different.parent),
    ):
        check_roots(composer_roots, compiler_root)


def test_composer_and_compiler_attest_captured_content_property(monkeypatch, tmp_path):
    """Every contributing checkout binds its captured SHA to its raw content."""
    from axiom_oracles import provenance

    country = "TheAxiomFoundation/rulespec-us"
    alias = "theaxiomfoundation/RuleSpec-US"
    initial_body = b"rate: 0.18\n"

    @settings(max_examples=6, derandomize=True, deadline=None, database=None)
    @example(body=b"rate: 0.17\n", compiler_origin=country)
    @example(body=initial_body, compiler_origin=country)
    @example(body=b"rate: 0.17\n", compiler_origin=alias)
    @example(body=initial_body, compiler_origin=alias)
    @given(body=st.binary(max_size=48), compiler_origin=st.sampled_from((country, alias)))
    def check_content(body, compiler_origin):
        with tempfile.TemporaryDirectory(dir=tmp_path) as directory:
            scratch = Path(directory)
            with monkeypatch.context() as patch:
                patch.setattr(Path, "home", classmethod(lambda cls: scratch))
                for key in ("AXIOM_RULESPEC_US_ROOT", "AXIOM_RULESPEC_ROOT",
                            "AXIOM_RULESPEC_REPO_ROOTS"):
                    patch.delenv(key, raising=False)
                rc, config = _completion_fixture(patch, scratch, [country])
                composer = scratch / "composer" / "rulespec-us"
                compiler = scratch / "compiler" / "rulespec-us"
                filename = "us-co/fixture.yaml"
                captured_sha = _provenance_checkout(
                    composer, country, initial_body.decode(), filename
                )
                _clone_provenance_checkout(composer, compiler, compiler_origin)

                def git(*args):
                    return subprocess.check_output(
                        ["git", "-C", str(compiler), *args],
                        env=provenance._git_env(),
                    ).decode().strip()

                git("config", "user.name", "test")
                git("config", "user.email", "test@invalid")
                git("config", "commit.gpgsign", "false")
                (compiler / filename).write_bytes(body)
                git("add", filename)
                git("commit", "-q", "--allow-empty", "-m", "alternate content")
                alternate_sha = git("rev-parse", "HEAD")
                assert alternate_sha != captured_sha
                git("checkout", "-q", "--detach", captured_sha)
                real_sha = provenance._git_sha
                raced = False

                def capture_then_checkout(path):
                    nonlocal raced
                    sha = real_sha(path)
                    if Path(path).resolve() == compiler.resolve() and not raced:
                        assert sha == captured_sha
                        git("checkout", "-q", "--detach", alternate_sha)
                        raced = True
                    return sha

                patch.setattr(provenance, "_git_sha", capture_then_checkout)
                config["runner"] = {"parameters": {
                    "rulespec_roots": [str(composer / "us-co")],
                    "axiom_rulespec_repo_roots": str(compiler.parent),
                }}
                output = scratch / "output.json"
                output.write_text("{}")
                block = rc._build_run_provenance(config, "axiom-oracles-compare", output)

                assert raced
                assert git("status", "--porcelain") == ""
                assert (compiler / filename).read_bytes() == body
                canonical = [entry for entry in block["rulespecs"] if entry["repo"] == country]
                assert {entry["sha"] for entry in canonical} == {captured_sha}
                assert {entry["sha_toplevel"] for entry in canonical} == {
                    str(composer.resolve()), str(compiler.resolve())
                }
                assert _clean_rulespec_entry(country, captured_sha, composer) in canonical
                [compiler_entry] = [
                    entry for entry in canonical
                    if entry["sha_toplevel"] == str(compiler.resolve())
                ]
                assert compiler_entry["worktree_toplevel"] == str(compiler.resolve())
                dirty = body != initial_body
                assert compiler_entry["dirty"] is dirty
                if dirty:
                    digest = compiler_entry["diff_sha256"]
                    assert len(digest) == 64 and set(digest) <= set("0123456789abcdef")
                else:
                    assert "diff_sha256" not in compiler_entry
                assert {**compiler_entry, "repo": compiler_origin} in block["rulespecs"]
                selector = load_script_module("select_affected_suites")
                affected_map = json.loads((rc.COMPARISONS_DIR / "affected_map.json").read_text())
                decisions = selector.select(
                    affected_map, {country: captured_sha}, {"demo-suite": {"provenance": block}}
                )
                assert bool(decisions) is dirty
                if dirty:
                    with pytest.raises(SystemExit, match="refused before publication"):
                        rc._guard_unclean_rulespec_trees("content-probe", {**block, "run_kind": "weekly"})
                else:
                    rc._guard_unclean_rulespec_trees("content-probe", {**block, "run_kind": "weekly"})

    check_content()


@pytest.mark.parametrize("dirty", [False, True])
def test_case_variant_country_origin_mirrors_full_attestation(monkeypatch, tmp_path, dirty):
    country = "TheAxiomFoundation/rulespec-us"
    alias = "theaxiomfoundation/RuleSpec-US"
    rc, config = _completion_fixture(monkeypatch, tmp_path, [country])
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("AXIOM_RULESPEC_US_ROOT", raising=False)
    root = tmp_path / "rulespec-us"
    sha = _provenance_checkout(root, alias, "rate: 0.18\n", "us-co/fixture.yaml")
    if dirty:
        (root / "us-co" / "fixture.yaml").write_bytes(b"rate: 0.17\n")
    config["runner"] = {"parameters": {"rulespec_roots": [str(root / "us-co")]}}
    output = tmp_path / "output.json"
    output.write_text("{}")
    block = rc._build_run_provenance(config, "axiom-oracles-compare", output)

    [raw] = [entry for entry in block["rulespecs"] if entry["repo"] == alias]
    [canonical] = [entry for entry in block["rulespecs"] if entry["repo"] == country]
    assert raw["sha"] == sha
    assert raw["dirty"] is dirty
    assert raw["sha_toplevel"] == raw["worktree_toplevel"] == str(root.resolve())
    assert canonical == {**raw, "repo": country}
    assert ("diff_sha256" in canonical) is dirty
    selector = load_script_module("select_affected_suites")
    affected_map = json.loads((rc.COMPARISONS_DIR / "affected_map.json").read_text())
    assert bool(selector.select(
        affected_map, {country: sha}, {"demo-suite": {"provenance": block}}
    )) is dirty
    if dirty:
        with pytest.raises(SystemExit, match="refused before publication"):
            rc._guard_unclean_rulespec_trees("alias-probe", {**block, "run_kind": "weekly"})
    else:
        rc._guard_unclean_rulespec_trees("alias-probe", {**block, "run_kind": "weekly"})


def test_nested_rulespec_directory_keeps_enclosing_checkout_unverifiable(monkeypatch, tmp_path):
    country = "TheAxiomFoundation/rulespec-us"
    rc, config = _completion_fixture(monkeypatch, tmp_path, [country])
    enclosing = tmp_path / "unrelated-checkout"
    sha = _provenance_checkout(enclosing, country, "other tracked content")
    nested = enclosing / "rulespec-us"
    nested.mkdir()
    config["runner"] = {"parameters": {"rulespec_roots": [str(nested)]}}
    output = tmp_path / "output.json"
    output.write_text("{}")
    block = rc._build_run_provenance(config, "axiom-oracles-compare", output)
    [entry] = [entry for entry in block["rulespecs"] if entry["repo"] == country]
    assert entry["sha"] == sha
    assert entry["dirty"] is None
    assert entry["sha_toplevel"] == entry["worktree_toplevel"] == str(enclosing.resolve())
    assert "diff_sha256" not in entry
    selector = load_script_module("select_affected_suites")
    affected_map = json.loads((rc.COMPARISONS_DIR / "affected_map.json").read_text())
    assert selector.select(
        affected_map, {country: sha}, {"demo-suite": {"provenance": block}}
    )
    with pytest.raises(SystemExit, match="refused before publication"):
        rc._guard_unclean_rulespec_trees("nested-probe", {**block, "run_kind": "weekly"})


@pytest.mark.parametrize("parent_name", ["rulespec-us", "unrelated-checkout"])
@pytest.mark.parametrize("dirty", [False, True])
def test_no_origin_jurisdiction_needs_country_checkout_identity(
    monkeypatch, tmp_path, parent_name, dirty
):
    country = "TheAxiomFoundation/rulespec-us"
    rc, config = _completion_fixture(monkeypatch, tmp_path, [country])
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    for key in ("AXIOM_RULESPEC_US_ROOT", "AXIOM_RULESPEC_ROOT", "AXIOM_RULESPEC_REPO_ROOTS"):
        monkeypatch.delenv(key, raising=False)
    root = tmp_path / parent_name
    sha = _provenance_checkout(root, country, "rate: 0.18\n", "us-co/fixture.yaml")
    subprocess.run(["git", "-C", str(root), "remote", "remove", "origin"], check=True)
    if dirty:
        (root / "us-co" / "fixture.yaml").write_bytes(b"rate: 0.17\n")
    config["runner"] = {"parameters": {"rulespec_roots": [str(root / "us-co")]}}
    output = tmp_path / "output.json"
    output.write_text("{}")
    block = rc._build_run_provenance(config, "axiom-oracles-compare", output)

    known_parent = parent_name == "rulespec-us"
    canonical = [entry for entry in block["rulespecs"] if entry["repo"] == country]
    assert canonical and {entry["sha"] for entry in canonical} == {sha if known_parent else None}
    if known_parent:
        [entry] = canonical
        assert entry["sha_toplevel"] == entry["worktree_toplevel"] == str(root.resolve())
        assert entry["dirty"] is dirty
        assert ("diff_sha256" in entry) is dirty
        if not dirty:
            assert entry == _clean_rulespec_entry(country, sha, root)
    else:
        assert any(
            entry.get("sha") == sha and entry.get("dirty") is None
            and entry.get("sha_toplevel") == entry.get("worktree_toplevel") == str(root.resolve())
            for entry in block["rulespecs"]
        )
    stale = dirty or not known_parent
    selector = load_script_module("select_affected_suites")
    affected_map = json.loads((rc.COMPARISONS_DIR / "affected_map.json").read_text())
    assert bool(selector.select(
        affected_map, {country: sha}, {"demo-suite": {"provenance": block}}
    )) is stale
    if stale:
        with pytest.raises(SystemExit, match="refused before publication"):
            rc._guard_unclean_rulespec_trees("no-origin-probe", {**block, "run_kind": "weekly"})
    else:
        rc._guard_unclean_rulespec_trees("no-origin-probe", {**block, "run_kind": "weekly"})


def test_unknown_jurisdiction_cannot_hide_behind_same_sha_country_clone(monkeypatch, tmp_path):
    country = "TheAxiomFoundation/rulespec-us"
    rc, config = _completion_fixture(monkeypatch, tmp_path, [country])
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    for key in ("AXIOM_RULESPEC_US_ROOT", "AXIOM_RULESPEC_ROOT", "AXIOM_RULESPEC_REPO_ROOTS"):
        monkeypatch.delenv(key, raising=False)
    generic = tmp_path / "unrelated-checkout"
    sha = _provenance_checkout(generic, country, "rate: 0.18\n", "us-co/fixture.yaml")
    subprocess.run(["git", "-C", str(generic), "remote", "remove", "origin"], check=True)
    known = tmp_path / "known" / "rulespec-us"
    _clone_provenance_checkout(generic, known, country)
    config["runner"] = {"parameters": {"rulespec_roots": [str(known), str(generic / "us-co")]}}
    output = tmp_path / "output.json"
    output.write_text("{}")
    block = rc._build_run_provenance(config, "axiom-oracles-compare", output)

    canonical = [entry for entry in block["rulespecs"] if entry["repo"] == country]
    assert canonical and {entry["sha"] for entry in canonical} == {None}
    [unknown] = [entry for entry in block["rulespecs"] if entry.get("sha") == sha]
    assert unknown["dirty"] is None
    assert unknown["sha_toplevel"] == unknown["worktree_toplevel"] == str(generic.resolve())
    assert "diff_sha256" not in unknown
    selector = load_script_module("select_affected_suites")
    affected_map = json.loads((rc.COMPARISONS_DIR / "affected_map.json").read_text())
    [decision] = selector.select(
        affected_map, {country: sha}, {"demo-suite": {"provenance": block}}
    )
    assert "rulespec-us: report ran against unknown SHA" in decision["reason"]
    with pytest.raises(SystemExit, match="refused before publication"):
        rc._guard_unclean_rulespec_trees("unknown-probe", {**block, "run_kind": "weekly"})


def test_axiom_oracles_runner_honors_python_parameter(monkeypatch, tmp_path):
    """taxcalc==6.7.1 cannot resolve on 3.14 (no numba wheel); the lane pins
    `python: "3.13"` and the runner must pass it through to uv (#296)."""
    run_comparison = load_run_comparison_module()
    axiom_rules = tmp_path / "axiom-rules-engine"
    axiom_rules.mkdir()
    calls = []

    def fake_run(cmd, *, check, cwd=None, env=None, stdout=None,
                 capture_output=False, text=False):
        del check, cwd, env, capture_output, text
        calls.append(cmd)
        if stdout is not None:
            stdout.write("{}")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(run_comparison.subprocess, "run", fake_run)

    run_comparison._run_axiom_oracles_compare(
        {
            "axiom_rules_repo": str(axiom_rules),
            "parameters": {
                "left": "taxcalc",
                "right": "policyengine",
                "concept": "us:tax/federal-income-tax#liability",
                "period": "2026",
                "sample_size": 25,
                "python": "3.13",
            },
        },
        tmp_path / "out.json",
    )
    cmd = calls[-1]
    assert cmd[:4] == ["uv", "run", "--python", "3.13"]
    assert "taxcalc==6.7.1" in cmd
    # The explicit numba floor keeps the resolver off the sdist-only numba
    # 0.53.1 whose build fails on any current Python (#296).
    assert "numba>=0.60" in cmd
    # spm-calculator 1.0.0 removed spm_calculator.geoadj, which every pinned
    # PolicyEngine-US imports; the isolated env must pin the companion.
    assert_pe_companion_pinned(cmd)


def test_pe_us_companion_pins_match_uv_lock():
    """Every place that pins spm-calculator agrees with uv.lock."""
    run_comparison = load_run_comparison_module()
    root = Path(__file__).resolve().parents[1]
    lock = (root / "uv.lock").read_text()
    debug = load_script_module("debug_policyengine_env")
    for pin in run_comparison._PE_US_COMPANION_PINS:
        name, version = pin.split("==")
        assert f'name = "{name}"\nversion = "{version}"\n' in lock, pin
        assert pin in debug.PE_ORACLE_PINS
    # CI installs the extra from uv.lock, but `uv lock` and any `uv pip
    # install` resolve it afresh, so the extra itself must exclude
    # spm-calculator 1.x.
    pyproject = (root / "pyproject.toml").read_text()
    assert '"spm-calculator>=0.2.0,<1",' in pyproject


def test_pe_oracle_with_args_appends_the_companion_pins():
    run_comparison = load_run_comparison_module()
    # PyPI's index no longer lists policyengine-us 1.752.2, so the default
    # oracle installs the verified wheel from its recorded hashed URL.
    wheel = pinned_artifacts.cache_path(
        pinned_artifacts.lookup("policyengine-us", "1.752.2")
    )
    assert run_comparison._pe_oracle_with_args(
        run_comparison._resolve_pe_oracle_pins({})
    ) == [
        "--with",
        "policyengine==4.18.9",
        "--with",
        f"policyengine-us @ {wheel.resolve().as_uri()}",
        "--with",
        "policyengine-core==3.28.0",
        "--with",
        "spm-calculator==0.3.1",
    ]


def test_snap_ecps_compare_pins_the_companion(monkeypatch, tmp_path):
    run_comparison = load_run_comparison_module()
    axiom_encode = tmp_path / "axiom-encode"
    axiom_encode.mkdir()
    calls = []

    def fake_run(cmd, *, check, cwd):
        del check, cwd
        calls.append(cmd)
        csv_path = Path(cmd[cmd.index("--write-csv") + 1])
        csv_path.write_text("")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(run_comparison.subprocess, "run", fake_run)
    monkeypatch.setattr(
        run_comparison, "_adapt_snap_ecps_csv_to_v2", lambda rows, runner: {}
    )
    run_comparison._run_axiom_encode_snap_ecps_compare(
        {"axiom_encode_repo": str(axiom_encode), "parameters": {}},
        tmp_path / "out.json",
    )
    assert "snap-populace-compare" in calls[-1]
    assert_pe_companion_pinned(calls[-1])


def test_sanity_pins_the_companion(monkeypatch, tmp_path):
    run_comparison = load_run_comparison_module()
    (tmp_path / "demo.fixtures.yaml").write_text("fixtures: []\n")
    monkeypatch.setattr(run_comparison, "COMPARISONS_DIR", tmp_path)
    monkeypatch.setattr(
        run_comparison,
        "_load_comparison",
        lambda name: {
            "runner": {
                "axiom_rules_repo": str(tmp_path),
                "parameters": {"left": "axiom", "right": "policyengine"},
            }
        },
    )
    calls = []

    def fake_run(cmd, *, cwd):
        del cwd
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(
        run_comparison, "_ensure_engine_binary", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(run_comparison.subprocess, "run", fake_run)
    assert run_comparison._run_sanity("demo") == 0
    assert "sanity" in calls[-1]
    assert_pe_companion_pinned(calls[-1])


def test_snap_abawd_boundary_grid_pins_the_companion(monkeypatch, tmp_path):
    run_comparison = load_run_comparison_module()
    rulespec = tmp_path / "rulespec-us"
    rulespec.mkdir()
    monkeypatch.setattr(
        run_comparison, "_rulespec_checkout_unclean_reason", lambda _path: None
    )
    monkeypatch.setattr(
        run_comparison, "_verify_federal_rulespec_snapshot", lambda *_args: None
    )
    calls = []

    def fake_run(cmd, *, check, cwd):
        del check, cwd
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(run_comparison.subprocess, "run", fake_run)
    receipt = {"commit": "c" * 40, "binary_sha256": "d" * 64,
               "binary_path": "/engine/axiom-rules-engine"}
    built_for = []
    monkeypatch.setattr(
        run_comparison,
        "_fixture_engine_receipt",
        lambda _runner, root: built_for.append(root) or receipt,
    )
    runner = {
        "parameters": {
            "policyengine_version": "4.18.9",
            "policyengine_us_version": "1.767.3",
            "policyengine_core_version": "3.30.3",
            "rulespec_roots": [str(rulespec)],
        }
    }
    run_comparison._run_snap_abawd_boundary_grid(runner, tmp_path / "out.json")
    # The Axiom leg runs the engine the checkout pins, and the report's
    # engine identity is that executable's receipt (#675).
    assert built_for == [rulespec.resolve()]
    assert runner["_engine_receipt"] is receipt
    assert calls[-1][calls[-1].index("--axiom-engine") + 1] == receipt["binary_path"]
    assert pinned_artifacts.requirement("policyengine-us==1.767.3") in calls[-1]
    assert_pe_companion_pinned(calls[-1])


def _capture_compare_cmd(monkeypatch, run_comparison):
    """Stub the subprocess and engine build; return the recorded commands.

    The TAXSIM law-year preflight is recorded rather than run: these tests
    check the command, while the 2.30.0 Linux binary's pinned range (1960-2024)
    would refuse the us-mfs suites' 2026 law year on a Linux host. Tests read
    the recorded periods from ``calls.law_years``.
    """
    calls = _RecordedCalls()
    monkeypatch.setattr(
        run_comparison,
        "_require_taxsim_law_year",
        lambda period, suite, *_params: calls.law_years.append((str(period), suite)),
    )

    def fake_run(
        cmd, *, check, cwd=None, env=None, stdout=None, capture_output=False, text=False
    ):
        del check, cwd, env, stdout, capture_output, text
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(run_comparison.subprocess, "run", fake_run)
    monkeypatch.setattr(
        run_comparison, "_ensure_engine_binary", lambda *_args, **_kwargs: None
    )
    return calls


class _RecordedCalls(list):
    def __init__(self) -> None:
        super().__init__()
        self.law_years: list[tuple[str, str]] = []


def _flag_value(cmd: list[str], flag: str) -> str:
    assert cmd.count(flag) == 1, f"{flag} must appear exactly once in {cmd}"
    return cmd[cmd.index(flag) + 1]


def test_axiom_oracles_runner_forwards_case_suite_for_synthetic_population(
    monkeypatch, tmp_path
):
    """A synthetic compare must load its declared case suite: without
    `--suite` the CLI's `auto` default resolves to nyc-synthetic for every
    engine pair, so the us-mfs lanes would silently compare NYC households."""
    run_comparison = load_run_comparison_module()
    axiom_rules = tmp_path / "axiom-rules-engine"
    axiom_rules.mkdir()
    calls = _capture_compare_cmd(monkeypatch, run_comparison)

    run_comparison._run_axiom_oracles_compare(
        {
            "axiom_rules_repo": str(axiom_rules),
            "parameters": {
                "left": "axiom",
                "right": "taxsim",
                "population": "synthetic",
                "case_suite": "us-mfs",
                "sample_size": 0,
                "period": "2026",
                "suite": "us-mfs-taxsim",
                "concepts": ["us:tax/payroll#additional_medicare_tax"],
            },
        },
        tmp_path / "out.json",
    )

    cmd = calls[-1]
    assert _flag_value(cmd, "--population") == "synthetic"
    assert _flag_value(cmd, "--suite") == "us-mfs"
    # `suite` stays the report label, distinct from the loaded case suite.
    assert _flag_value(cmd, "--report-suite") == "us-mfs-taxsim"
    assert _flag_value(cmd, "--concept") == "us:tax/payroll#additional_medicare_tax"


def test_axiom_oracles_runner_requires_case_suite_for_synthetic_population(
    monkeypatch, tmp_path
):
    run_comparison = load_run_comparison_module()
    axiom_rules = tmp_path / "axiom-rules-engine"
    axiom_rules.mkdir()
    calls = _capture_compare_cmd(monkeypatch, run_comparison)

    with pytest.raises(SystemExit, match="case_suite"):
        run_comparison._run_axiom_oracles_compare(
            {
                "axiom_rules_repo": str(axiom_rules),
                "parameters": {
                    "left": "policyengine",
                    "right": "taxsim",
                    "population": "synthetic",
                    "sample_size": 0,
                    "period": "2026",
                    "suite": "us-mfs-pe-taxsim",
                    "concepts": ["us:tax/federal-income-tax#liability"],
                },
            },
            tmp_path / "out.json",
        )
    assert calls == []


def test_axiom_oracles_runner_rejects_case_suite_off_synthetic_population(
    monkeypatch, tmp_path
):
    """`case_suite` would be silently ignored by a population-backed run."""
    run_comparison = load_run_comparison_module()
    axiom_rules = tmp_path / "axiom-rules-engine"
    axiom_rules.mkdir()
    calls = _capture_compare_cmd(monkeypatch, run_comparison)

    with pytest.raises(SystemExit, match="only applies to population: synthetic"):
        run_comparison._run_axiom_oracles_compare(
            {
                "axiom_rules_repo": str(axiom_rules),
                "parameters": {
                    "left": "axiom",
                    "right": "taxsim",
                    "population": "enhanced-cps",
                    "case_suite": "us-mfs",
                    "sample_size": 0,
                    "period": "2026",
                    "concepts": ["us:tax/federal-income-tax#eitc"],
                },
            },
            tmp_path / "out.json",
        )
    assert calls == []


def test_axiom_oracles_runner_population_backed_run_passes_no_suite(
    monkeypatch, tmp_path
):
    """Existing enhanced-cps lanes keep their exact command: no `--suite`."""
    run_comparison = load_run_comparison_module()
    axiom_rules = tmp_path / "axiom-rules-engine"
    axiom_rules.mkdir()
    calls = _capture_compare_cmd(monkeypatch, run_comparison)

    run_comparison._run_axiom_oracles_compare(
        {
            "axiom_rules_repo": str(axiom_rules),
            "parameters": {
                "left": "axiom",
                "right": "taxsim",
                "population": "enhanced-cps",
                "sample_size": 0,
                "period": "2026",
                "suite": "fiit-taxsim-ecps",
                "concepts": ["us:tax/federal-income-tax#eitc"],
            },
        },
        tmp_path / "out.json",
    )

    cmd = calls[-1]
    assert _flag_value(cmd, "--population") == "enhanced-cps"
    assert "--suite" not in cmd


@pytest.mark.parametrize(
    "name,left,right",
    [
        ("us-mfs-taxsim", "axiom", "taxsim"),
        ("us-mfs-policyengine", "axiom", "policyengine"),
        ("us-mfs-pe-taxsim", "policyengine", "taxsim"),
    ],
)
def test_us_mfs_registry_configs_load_the_us_mfs_case_suite(
    monkeypatch, tmp_path, name, left, right
):
    """The committed us-mfs configs, run through the real runner, load the
    us-mfs cases and label the report with their own suite key."""
    run_comparison = load_run_comparison_module()
    config = run_comparison._load_comparison(name)
    runner = config["runner"]
    assert runner["type"] == "axiom-oracles-compare"
    assert config["ci"] == "manual"
    params = runner["parameters"]
    assert (params["left"], params["right"]) == (left, right)
    assert params["population"] == "synthetic"
    assert params["case_suite"] == "us-mfs"
    assert params["sample_size"] == 0
    assert params["period"] == "2026"
    # Ordinary evidence: full evidence queries 26 USC 21 closure rules whose
    # inputs the tax projection never supplies (see the config comment).
    assert params["include_case_inputs"] is False
    assert config["dashboard"]["suite"] == params["suite"] == name

    axiom_rules = tmp_path / "axiom-rules-engine"
    axiom_rules.mkdir()
    roots = tmp_path / "oracle-pins"
    roots.mkdir()
    # The pinned checkouts live under $HOME; point both path fields at
    # temporary directories so the command can be built anywhere.
    monkeypatch.setattr(
        run_comparison,
        "_resolve_path",
        lambda raw, field: {
            "axiom_rules_repo": axiom_rules,
            "axiom_rulespec_repo_roots": roots,
        }[field],
    )
    calls = _capture_compare_cmd(monkeypatch, run_comparison)

    run_comparison._run_axiom_oracles_compare(runner, tmp_path / "out.json")

    cmd = calls[-1]
    if "taxsim" in (left, right):
        # Main's law-year preflight still runs for every TAXSIM leg.
        assert calls.law_years == [("2026", name)]
    else:
        assert calls.law_years == []
    assert _flag_value(cmd, "--population") == "synthetic"
    assert _flag_value(cmd, "--suite") == "us-mfs"
    assert _flag_value(cmd, "--report-suite") == name
    assert "--no-include-case-inputs" in cmd
    assert "--include-case-inputs" not in cmd
    concepts = [cmd[i + 1] for i, tok in enumerate(cmd) if tok == "--concept"]
    assert concepts == params["concepts"]
    assert ("--axiom-engine-binary" in cmd) == ("axiom" in (left, right))


def test_completion_never_applies_to_skip_capable_lanes(monkeypatch, tmp_path):
    """NEGATIVE: euromod/gettsim/snap-qc re-emit the committed report when
    their model root or data is absent — stamping current rulespec SHAs onto a
    re-emitted (not re-run) report would mark rules-stale numbers fresh, so
    provenance completion is restricted to always-real runner types (#296)."""
    run_comparison = load_run_comparison_module()
    import axiom_oracles.provenance as provenance

    monkeypatch.setattr(
        provenance,
        "resolve_rulespec_checkout",
        lambda slug: pytest.fail("skip-capable lanes must not resolve checkouts"),
    )
    output = tmp_path / "r.json"
    output.write_text(json.dumps({"suite": "uk-benefit-cap"}))
    config = {
        "name": "uk-benefit-cap-ukmod",
        "dashboard": {"suite": "uk-benefit-cap"},
        "runner": {
            "type": "euromod-synthetic-compare",
            "parameters": {
                "axiom_rulespec_repo_roots": str(tmp_path),
                "euromod_country": "UK",
            },
        },
    }
    block = run_comparison._build_run_provenance(
        config, "euromod-synthetic-compare", output
    )
    for entry in block.get("rulespecs", []):
        assert entry.get("sha") is None


def test_state_income_tax_grid_generation_fails_closed(monkeypatch, tmp_path):
    run_comparison = load_run_comparison_module()
    output = tmp_path / "ut.json"
    committed = (
        tmp_path
        / "dashboard"
        / "public"
        / "data"
        / "axiom-policyengine-taxsim-ut-income-tax-liability.json"
    )
    committed.parent.mkdir(parents=True)
    committed.write_text('{"stale": true}\n')
    monkeypatch.setattr(run_comparison, "REPO_ROOT", tmp_path)
    rulespec = tmp_path / "rulespec-us"
    engine = tmp_path / "axiom-rules-engine"
    rulespec.mkdir()
    engine.mkdir()
    monkeypatch.setattr(
        run_comparison,
        "_resolve_state_income_tax_grid_repos",
        lambda _params=None: (rulespec, engine),
    )

    def unavailable(*_args, **_kwargs):
        raise subprocess.CalledProcessError(1, ["generator"])

    monkeypatch.setattr(run_comparison.subprocess, "run", unavailable)

    with pytest.raises(subprocess.CalledProcessError):
        run_comparison._run_state_income_tax_liability_grid(
            {"parameters": {"state": "UT"}},
            output,
        )

    assert not output.exists()


@pytest.mark.parametrize(
    "report", [{"taxsim_law_year": 2024}, {}], ids=["2024 law", "no law year"]
)
def test_state_income_tax_grid_refuses_a_report_at_another_law_year(
    monkeypatch, tmp_path, report
):
    run_comparison = load_run_comparison_module()
    source = (
        tmp_path
        / "dashboard/public/data"
        / "axiom-policyengine-taxsim-il-income-tax-liability.json"
    )
    source.parent.mkdir(parents=True)
    source.write_text(json.dumps(report))
    monkeypatch.setattr(run_comparison, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(run_comparison, "_require_taxsim_law_year", lambda *_: None)
    monkeypatch.setattr(
        run_comparison,
        "_resolve_state_income_tax_grid_repos",
        lambda _params=None: (tmp_path, tmp_path),
    )
    monkeypatch.setattr(
        run_comparison.subprocess,
        "run",
        lambda cmd, **_: subprocess.CompletedProcess(cmd, 0),
    )
    output = tmp_path / "il.json"

    def run(year):
        run_comparison._run_state_income_tax_liability_grid(
            {"parameters": {"state": "IL", "taxsim_law_year": year}}, output
        )

    with pytest.raises(SystemExit, match="but the suite asks for 2026"):
        run(2026)
    assert not output.exists()

    source.write_text(json.dumps({"taxsim_law_year": 2026}))
    run(2026)
    assert json.loads(output.read_text()) == {"taxsim_law_year": 2026}


def test_state_income_tax_grid_exposes_actual_repos_to_provenance(
    monkeypatch, tmp_path
):
    run_comparison = load_run_comparison_module()
    rulespec = tmp_path / "rulespec-us"
    engine = tmp_path / "axiom-rules-engine"
    rulespec.mkdir()
    engine.mkdir()
    monkeypatch.setattr(run_comparison, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(
        run_comparison,
        "_resolve_state_income_tax_grid_repos",
        lambda _params=None: (rulespec, engine),
    )
    source = (
        tmp_path
        / "dashboard"
        / "public"
        / "data"
        / "axiom-policyengine-taxsim-ri-income-tax-liability.json"
    )
    source.parent.mkdir(parents=True)
    source.write_text('{"fresh": true}\n')
    calls = []

    def generated(cmd, *, check, cwd, env):
        calls.append((cmd, check, cwd, env))
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(run_comparison.subprocess, "run", generated)
    runner = {
        "parameters": {
            "state": "RI",
            "policyengine_version": "4.18.9",
            "policyengine_us_version": "1.784.4",
            "policyengine_core_version": "3.30.3",
        }
    }
    output = tmp_path / "out.json"

    run_comparison._run_state_income_tax_liability_grid(runner, output)

    assert runner["parameters"]["rulespec_roots"] == [str(rulespec)]
    assert runner["parameters"]["axiom_rules_repo"] == str(engine)
    cmd, check, cwd, env = calls[0]
    assert check is True
    assert cwd == tmp_path
    assert cmd[-2:] == ["--state", "RI"]
    assert "policyengine==4.18.9" in cmd
    assert "policyengine-us==1.784.4" in cmd
    assert "policyengine-core==3.30.3" in cmd
    assert_pe_companion_pinned(cmd)
    assert run_comparison._PE_ORACLE_PINS[1] not in cmd
    assert env["RULESPEC_US_REPO"] == str(rulespec)
    assert env["AXIOM_RULES_REPO"] == str(engine)
    assert json.loads(output.read_text()) == {"fresh": True}


# ---------------------------------------------------------------------------
# _write_dashboard_report source binding: the pointer contract must mirror
# the consumer's (repo-relative AND under reports/) — sol stack reviews
# r3–r6. A premerged-slim copy is only ever trusted through its source
# binding, so when the full report goes to a non-canonical location the
# committed dashboard copy is NOT updated at all: pointer-emitting OR
# pointer-free, apply_dispositions.py --check is guaranteed to flag a
# premerged copy that cannot be re-derived from a committed full report.
# Consumer acceptance of the canonical emitted shape is pinned on the
# real artifacts by test_dispositions.py::
# test_panel_dashboard_block_is_bound_to_committed_full_report.
# ---------------------------------------------------------------------------

_SENTINEL = '{"sentinel": true}'


def _premerged_panel_report() -> dict:
    """A merged report large enough to be slimmed into a premerged copy."""
    n = 1001  # crosses _DASHBOARD_MAX_MISMATCHES so the slim is premerged
    return {
        "suite": "t-suite",
        "schema_version": "axiom.comparison_report.v2.1",
        "summary": {
            "mismatch_count": n,
            "dispositioned": {"explained_rate": 1.0, "unexplained_count": 0},
        },
        "mismatches": [
            {"case_id": f"c{i}", "concept": "x", "disposition": None}
            for i in range(n)
        ],
        "cases": [],
    }


def _write_dashboard_with_full_report_at(tmp_path, monkeypatch, full_path):
    """Returns the dashboard copy's path; it starts as a sentinel so tests
    can distinguish 'updated' from 'left untouched'."""
    run_comparison = load_run_comparison_module()
    repo = tmp_path / "repo"
    dashboard = repo / "dashboard" / "public" / "data"
    dashboard.mkdir(parents=True)
    monkeypatch.setattr(run_comparison, "REPO_ROOT", repo)
    monkeypatch.setattr(run_comparison, "DASHBOARD_DATA_DIR", dashboard)
    monkeypatch.setattr(run_comparison, "_merge_dispositions", lambda r: r)
    target = dashboard / "t-suite.json"
    target.write_text(_SENTINEL)
    full = repo / full_path if not full_path.is_absolute() else full_path
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(json.dumps(_premerged_panel_report()))
    run_comparison._write_dashboard_report(
        _premerged_panel_report(), "t-suite.json", full_report_path=full
    )
    return target


def test_dashboard_binding_emitted_for_reports_dir_source(tmp_path, monkeypatch):
    target = _write_dashboard_with_full_report_at(
        tmp_path, monkeypatch, Path("reports/t-suite-full.json")
    )
    slim = json.loads(target.read_text())
    assert "stored_mismatch_example_count" in slim["summary"]  # premerged
    block = slim["summary"]["dispositioned"]
    assert block["source_report"]["path"] == "reports/t-suite-full.json"
    assert len(block["source_report"]["sha256"]) == 64
    assert len(block["assignment_sha256"]) == 64


def test_dashboard_not_updated_for_in_repo_source_outside_reports(
    tmp_path, monkeypatch, capsys
):
    """In-repo but outside reports/: an unbindable premerged copy would be
    flagged by the consumer whether or not it carries a pointer, so the
    committed dashboard copy must be left untouched (sol r5)."""
    target = _write_dashboard_with_full_report_at(
        tmp_path, monkeypatch, Path("custom-out/t-suite-full.json")
    )
    assert target.read_text() == _SENTINEL
    assert "NOT updated" in capsys.readouterr().out


def test_dashboard_not_updated_for_source_outside_repo(
    tmp_path, monkeypatch, capsys
):
    target = _write_dashboard_with_full_report_at(
        tmp_path, monkeypatch, tmp_path / "elsewhere" / "t-suite-full.json"
    )
    assert target.read_text() == _SENTINEL
    assert "NOT updated" in capsys.readouterr().out


def test_dashboard_still_updated_for_unbindable_non_premerged_copy(
    tmp_path, monkeypatch
):
    """A small report slims to a FULL dashboard copy (no truncation, no
    stored_mismatch_example_count): the consumer re-merges it directly and
    never needs a pointer, so a non-canonical full-report location does
    not block the dashboard write."""
    run_comparison = load_run_comparison_module()
    repo = tmp_path / "repo"
    dashboard = repo / "dashboard" / "public" / "data"
    dashboard.mkdir(parents=True)
    monkeypatch.setattr(run_comparison, "REPO_ROOT", repo)
    monkeypatch.setattr(run_comparison, "DASHBOARD_DATA_DIR", dashboard)
    monkeypatch.setattr(run_comparison, "_merge_dispositions", lambda r: r)
    small = {
        "suite": "t-suite",
        "summary": {"mismatch_count": 1},
        "mismatches": [{"case_id": "c0", "concept": "x"}],
        "cases": [],
    }
    full = tmp_path / "elsewhere" / "t-suite-full.json"
    full.parent.mkdir(parents=True)
    full.write_text(json.dumps(small))
    run_comparison._write_dashboard_report(
        small, "t-suite.json", full_report_path=full
    )
    slim = json.loads((dashboard / "t-suite.json").read_text())
    assert "stored_mismatch_example_count" not in slim.get("summary", {})
    assert "dispositioned" not in slim.get("summary", {})


def test_dashboard_still_updated_for_case_only_truncated_copy(
    tmp_path, monkeypatch
):
    """Case-only overflow also writes stored_mismatch_example_count, but the
    consumer (apply_dispositions._is_premerged_slim_report) only treats a
    copy as premerged when stored < mismatch_count. The producer must use
    the same predicate: a copy whose mismatch sample is complete is
    re-merged directly by the consumer and never needs a pointer, so a
    non-canonical full-report location must not block its dashboard write
    (sol stack review r6: 1 mismatch / 1,001 cases skipped publication)."""
    run_comparison = load_run_comparison_module()
    repo = tmp_path / "repo"
    dashboard = repo / "dashboard" / "public" / "data"
    dashboard.mkdir(parents=True)
    monkeypatch.setattr(run_comparison, "REPO_ROOT", repo)
    monkeypatch.setattr(run_comparison, "DASHBOARD_DATA_DIR", dashboard)
    monkeypatch.setattr(run_comparison, "_merge_dispositions", lambda r: r)
    report = {
        "suite": "t-suite",
        "schema_version": "axiom.comparison_report.v2.1",
        "summary": {
            "mismatch_count": 1,
            "dispositioned": {"explained_rate": 1.0, "unexplained_count": 0},
        },
        "mismatches": [{"case_id": "c0", "concept": "x", "disposition": None}],
        "cases": [{"case_id": f"c{i}"} for i in range(1001)],
    }
    full = tmp_path / "elsewhere" / "t-suite-full.json"
    full.parent.mkdir(parents=True)
    full.write_text(json.dumps(report))
    run_comparison._write_dashboard_report(
        report, "t-suite.json", full_report_path=full
    )
    slim = json.loads((dashboard / "t-suite.json").read_text())
    # every mismatch row survives the trim: stored == mismatch_count
    assert slim["summary"]["stored_mismatch_example_count"] == 1
    assert slim["summary"]["mismatch_count"] == 1
    # published, and pointer-free — the consumer re-merges it directly
    assert "source_report" not in slim["summary"]["dispositioned"]


# --- state grid rulespec resolution + pinned federal snapshots (#455) --------


def _git_init_clean(path, gitignore=None):
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "--quiet", str(path)], check=True)
    if gitignore is not None:
        (path / ".gitignore").write_text(gitignore)
        git = ["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "--quiet", "-m", "init"], check=True)
    return path


def test_state_income_tax_grid_resolver_prefers_suite_rulespec_roots(
    monkeypatch, tmp_path
):
    """CI shape: no env override and no sibling checkout — the suite YAML's
    rulespec_roots (the path materialize_ci_workspace.py guarantees) wins."""
    run_comparison = load_run_comparison_module()
    monkeypatch.setattr(
        run_comparison, "REPO_ROOT", tmp_path / "workspace" / "axiom-oracles"
    )
    monkeypatch.delenv("RULESPEC_US_REPO", raising=False)
    rulespec = _git_init_clean(tmp_path / "TheAxiomFoundation" / "rulespec-us")
    engine = _git_init_clean(tmp_path / "engine", gitignore="target/\n")
    monkeypatch.setenv("AXIOM_RULES_REPO", str(engine))
    built = []
    monkeypatch.setattr(
        run_comparison,
        "_ensure_engine_binary",
        lambda repo, *, kind: built.append((repo, kind)),
    )
    binary = engine / "target" / "release" / "axiom-rules-engine"
    binary.parent.mkdir(parents=True)
    binary.write_text("")
    params = {"rulespec_roots": [str(tmp_path / "missing"), str(rulespec)]}

    root, rules = run_comparison._resolve_state_income_tax_grid_repos(params)

    assert root == rulespec.resolve()
    assert rules == engine.resolve()
    assert built == [(engine.resolve(), "release")]


def test_state_income_tax_grid_resolver_env_overrides_suite_roots(
    monkeypatch, tmp_path
):
    run_comparison = load_run_comparison_module()
    monkeypatch.setattr(
        run_comparison, "REPO_ROOT", tmp_path / "workspace" / "axiom-oracles"
    )
    env_root = _git_init_clean(tmp_path / "env-root" / "rulespec-us")
    other = _git_init_clean(tmp_path / "TheAxiomFoundation" / "rulespec-us")
    engine = _git_init_clean(tmp_path / "engine", gitignore="target/\n")
    monkeypatch.setenv("RULESPEC_US_REPO", str(env_root))
    monkeypatch.setenv("AXIOM_RULES_REPO", str(engine))
    monkeypatch.setattr(
        run_comparison, "_ensure_engine_binary", lambda repo, *, kind: None
    )
    binary = engine / "target" / "release" / "axiom-rules-engine"
    binary.parent.mkdir(parents=True)
    binary.write_text("")
    params = {"rulespec_roots": [str(other)]}

    root, _rules = run_comparison._resolve_state_income_tax_grid_repos(params)

    assert root == env_root.resolve()


def test_pinned_snapshot_unusable_reason(tmp_path):
    run_comparison = load_run_comparison_module()
    repo = tmp_path / "rulespec-us"
    repo.mkdir()
    assert run_comparison._pinned_snapshot_unusable_reason(repo, "0" * 40)
    subprocess.run(["git", "init", "--quiet", str(repo)], check=True)
    (repo / "a.txt").write_text("law\n")
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "--quiet", "-m", "one"], check=True)
    tree = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD^{tree}"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()

    assert run_comparison._pinned_snapshot_unusable_reason(repo, tree) is None
    mismatch = run_comparison._pinned_snapshot_unusable_reason(repo, "0" * 40)
    assert "does not match" in mismatch
    (repo / "a.txt").write_text("edited\n")
    assert "dirty" in run_comparison._pinned_snapshot_unusable_reason(repo, tree)


def test_ensure_rulespec_us_checkout_materializes_pinned_revision(tmp_path):
    """The pinned SHA — no longer the remote's HEAD — is fetched and checked
    out detached, emulating GitHub's reachable-SHA fetch on the test remote."""
    run_comparison = load_run_comparison_module()
    remote = tmp_path / "remote"
    subprocess.run(["git", "init", "--quiet", str(remote)], check=True)
    git = ["git", "-C", str(remote), "-c", "user.name=t", "-c", "user.email=t@t"]
    (remote / "law.yaml").write_text("v1\n")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "--quiet", "-m", "one"], check=True)
    pinned_sha = subprocess.run(
        ["git", "-C", str(remote), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    (remote / "law.yaml").write_text("v2\n")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "--quiet", "-m", "two"], check=True)
    subprocess.run(
        ["git", "-C", str(remote), "config", "uploadpack.allowAnySHA1InWant", "true"],
        check=True,
    )

    target = run_comparison._ensure_rulespec_us_checkout(
        remote.as_uri(), pinned_sha
    )

    head = subprocess.run(
        ["git", "-C", str(target), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert head == pinned_sha
    assert (target / "law.yaml").read_text() == "v1\n"
    assert target.name == "rulespec-us"


def test_federal_grid_materializes_pin_when_configured_root_mismatches(
    monkeypatch, tmp_path
):
    """A configured root at the wrong tree no longer kills the leg — the
    pinned revision is materialized in a scratch clone instead."""
    run_comparison = load_run_comparison_module()
    stale_root = tmp_path / "rulespec-us"
    stale_root.mkdir()
    monkeypatch.setattr(
        run_comparison,
        "_pinned_snapshot_unusable_reason",
        lambda root, tree: "tree mismatch (test)",
    )
    pinned_clone = tmp_path / "scratch" / "rulespec-us"
    pinned_clone.mkdir(parents=True)
    calls = []

    def fake_checkout(remote, revision=None, **_kwargs):
        calls.append((remote, revision))
        return pinned_clone

    monkeypatch.setattr(
        run_comparison, "_ensure_rulespec_us_checkout", fake_checkout
    )
    verified = []
    monkeypatch.setattr(
        run_comparison,
        "_verify_federal_rulespec_snapshot",
        lambda params, roots: verified.append([str(r) for r in roots]),
    )
    monkeypatch.setattr(
        run_comparison.subprocess,
        "run",
        lambda cmd, *, check, cwd: subprocess.CompletedProcess(cmd, 0),
    )
    monkeypatch.setattr(
        run_comparison,
        "_fixture_engine_receipt",
        lambda _runner, _root: {"binary_path": "/engine/axiom-rules-engine"},
    )
    params = {
        "policy": "qualified_business_income_deduction",
        "policyengine_version": "4.18.9",
        "policyengine_us_version": "1.767.3",
        "policyengine_core_version": "3.30.3",
        "rulespec_roots": [str(stale_root)],
        "rulespec_remote": "https://example.test/rulespec-us.git",
        "rulespec_upstream_sha": "a" * 40,
        "rulespec_upstream_tree": "b" * 40,
    }

    run_comparison._run_federal_tax_liability_grid(
        {"parameters": params}, tmp_path / "out.json"
    )

    assert calls == [("https://example.test/rulespec-us.git", "a" * 40)]
    assert params["rulespec_roots"] == [str(pinned_clone)]
    assert verified == [[str(pinned_clone)]]


def test_federal_grid_accepts_configured_root_matching_pin(monkeypatch, tmp_path):
    run_comparison = load_run_comparison_module()
    good_root = tmp_path / "rulespec-us"
    good_root.mkdir()
    monkeypatch.setattr(
        run_comparison, "_pinned_snapshot_unusable_reason", lambda root, tree: None
    )
    monkeypatch.setattr(
        run_comparison,
        "_ensure_rulespec_us_checkout",
        lambda *_a, **_k: pytest.fail("must not clone when the root matches"),
    )
    monkeypatch.setattr(
        run_comparison, "_verify_federal_rulespec_snapshot", lambda params, roots: None
    )
    monkeypatch.setattr(
        run_comparison.subprocess,
        "run",
        lambda cmd, *, check, cwd: subprocess.CompletedProcess(cmd, 0),
    )
    monkeypatch.setattr(
        run_comparison,
        "_fixture_engine_receipt",
        lambda _runner, _root: {"binary_path": "/engine/axiom-rules-engine"},
    )
    params = {
        "policy": "qualified_business_income_deduction",
        "policyengine_version": "4.18.9",
        "policyengine_us_version": "1.767.3",
        "policyengine_core_version": "3.30.3",
        "rulespec_roots": [str(good_root)],
        "rulespec_remote": "https://example.test/rulespec-us.git",
        "rulespec_upstream_sha": "a" * 40,
        "rulespec_upstream_tree": "b" * 40,
    }

    run_comparison._run_federal_tax_liability_grid(
        {"parameters": params}, tmp_path / "out.json"
    )

    assert params["rulespec_roots"] == [str(good_root)]


# ---------------------------------------------------------------------------
# A runner whose harness emits its own JSON (tax-populace-compare) publishes a
# FULL v2 report beside the raw one, so the premerged dashboard copy binds to
# a file apply_dispositions.py --check accepts; --from-report rebuilds that
# copy from an earlier real run after a dispositions edit, executing nothing.
# ---------------------------------------------------------------------------

_FROM_REPORT_SUITE_YAML = (
    "name: fiit-ecps\n"
    "ci: manual\n"
    "runner:\n"
    "  type: axiom-encode-tax-ecps-compare\n"
    "  parameters: {sample_size: 0}\n"
    "artifacts:\n"
    "  report_basename: axiom-policyengine-fiit-ecps\n"
    "dashboard:\n"
    "  filename: axiom-policyengine-fiit-ecps.json\n"
    "  suite: fiit-ecps\n"
)


_FROM_REPORT_DISPOSITIONS = (
    "schema: axiom_oracles.dispositions.v1\n"
    "suite: fiit-ecps\n"
    'updated: "2026-10-14"\n'
    "entries:\n"
    "  - id: one-open-row\n"
    "    concept: us:tax/federal-income-tax#eitc\n"
    "    case_id: ecps-tax_unit_0\n"
    "    disposition: unexplained\n"
    "    evidence:\n"
    "      mechanism: An open investigation recorded for the fixture.\n"
    "      upstream_url: https://example.test/issue/1\n"
    "    expires_on_source_change: false\n"
)


def _raw_tax_ecps_report(*, units=1001, generated_by="scripts/run_comparison.py::fiit-ecps",
                         reemitted=False):
    """A stamped raw tax-populace-compare report large enough to slim."""
    provenance = {"generated_by": generated_by, "run_kind": "manual"}
    if reemitted:
        provenance["reemitted_report"] = True
    return {
        "compared_tax_units": units,
        "compared_values": units * 2,
        "mismatch_count": units,
        "output_summary": [
            {
                "surface": "eitc",
                "output": "eitc_demographic_eligible",
                "compared": units * 2,
                "mismatches": units,
                "max_abs_diff": 1,
                "max_relative_diff": 1,
            }
        ],
        "mismatches": [
            {
                "entity_id": f"tax_unit_{index}",
                "surface": "eitc",
                "output": "eitc_demographic_eligible",
                "axiom": 0,
                "policyengine": 1,
                "diff": -1,
            }
            for index in range(units)
        ],
        "observed_outputs": [
            {
                "case_id": f"tax_unit_{index}",
                "surface": "eitc",
                "output": "eitc_demographic_eligible",
                "axiom": 0,
                "policyengine": 1,
            }
            for index in range(units)
        ],
        "provenance": provenance,
    }


def _from_report_repo(tmp_path, monkeypatch):
    run_comparison = load_run_comparison_module()
    repo = tmp_path / "repo"
    for sub in ("reports", "dashboard/public/data", "comparisons", "dispositions"):
        (repo / sub).mkdir(parents=True)
    (repo / "comparisons" / "fiit-ecps.yaml").write_text(_FROM_REPORT_SUITE_YAML)
    (repo / "dispositions" / "fiit-ecps.yaml").write_text(_FROM_REPORT_DISPOSITIONS)
    monkeypatch.setattr(run_comparison, "REPO_ROOT", repo)
    monkeypatch.setattr(run_comparison, "COMPARISONS_DIR", repo / "comparisons")
    monkeypatch.setattr(
        run_comparison, "DASHBOARD_DATA_DIR", repo / "dashboard" / "public" / "data"
    )

    def refuse(*_args, **_kwargs):
        raise AssertionError("--from-report must not execute the runner")

    monkeypatch.setitem(run_comparison.RUNNERS, "axiom-encode-tax-ecps-compare", refuse)
    return run_comparison, repo


def test_published_copies_drop_observed_outputs_past_the_cap_with_their_claims():
    run_comparison = load_run_comparison_module()
    cap = run_comparison._PUBLISHED_MAX_OBSERVED_OUTPUTS

    @given(
        rows=st.integers(min_value=0, max_value=cap + 3),
        stamped=st.booleans(),
    )
    @example(rows=cap, stamped=True)
    @example(rows=cap + 1, stamped=True)
    def check(rows, stamped):
        observed = [{"case_id": f"c{index}"} for index in range(rows)]
        report = {"suite": "s", "observed_outputs": observed, "output_summary": [{}]}
        if stamped:
            report["attestation"] = {
                "executed": True,
                "outputs": [{"variable": "v", "comparisons": rows}],
                "outputs_complete": True,
            }
        before = json.dumps(report, sort_keys=True)

        published = run_comparison._without_observed_outputs(report)

        assert json.dumps(report, sort_keys=True) == before  # input untouched
        if rows <= cap:
            assert published is report
            return
        # Dropped whole, never sampled, and counted.
        assert "observed_outputs" not in published
        assert published["observed_outputs_omitted"] == rows
        assert published["output_summary"] == report["output_summary"]
        if stamped:
            # No per-output claim survives the rows that backed it.
            assert published["attestation"] == {
                "executed": True,
                "outputs": [],
                "outputs_complete": False,
            }

    check()


def test_dashboard_slim_applies_the_observed_outputs_cap(monkeypatch):
    run_comparison = load_run_comparison_module()
    monkeypatch.setattr(run_comparison, "_PUBLISHED_MAX_OBSERVED_OUTPUTS", 2)
    report = {
        "suite": "s",
        "mismatches": [],
        "cases": [],
        "observed_outputs": [{"case_id": str(index)} for index in range(3)],
    }
    slim = run_comparison._slim_report_for_dashboard(report)
    assert "observed_outputs" not in slim
    assert slim["observed_outputs_omitted"] == 3
    report["observed_outputs"].pop()
    assert run_comparison._slim_report_for_dashboard(report)["observed_outputs"] == (
        report["observed_outputs"]
    )


def test_from_report_republishes_and_binds_to_a_full_v2_report(tmp_path, monkeypatch):
    run_comparison, repo = _from_report_repo(tmp_path, monkeypatch)
    # The fixture's 1,001 observed rows stand in for fiit-ecps's 3.9 million.
    monkeypatch.setattr(run_comparison, "_PUBLISHED_MAX_OBSERVED_OUTPUTS", 1000)
    raw_path = repo / "reports" / "axiom-policyengine-fiit-ecps-0-2026-10-14.json"
    raw_text = json.dumps(_raw_tax_ecps_report())
    raw_path.write_text(raw_text)
    monkeypatch.setattr(
        "sys.argv", ["run_comparison.py", "fiit-ecps", "--from-report", str(raw_path)]
    )

    assert run_comparison.main() == 0

    assert raw_path.read_text() == raw_text  # the run's own bytes are untouched
    full_path = raw_path.with_name("axiom-policyengine-fiit-ecps-0-2026-10-14-v2.json")
    full = json.loads(full_path.read_text())
    assert full["suite"] == "fiit-ecps"
    assert "cases" not in full
    assert "observed_outputs" not in full
    assert full["observed_outputs_omitted"] == 1001
    assert full["attestation"]["outputs"] == []
    assert full["attestation"]["outputs_complete"] is False
    assert len(full["mismatches"]) == full["summary"]["mismatch_count"] == 1001
    assert full["provenance"]["generated_by"] == "scripts/run_comparison.py::fiit-ecps"
    dashboard = json.loads(
        (repo / "dashboard/public/data/axiom-policyengine-fiit-ecps.json").read_text()
    )
    assert "observed_outputs" not in dashboard
    assert dashboard["observed_outputs_omitted"] == 1001
    block = dashboard["summary"]["dispositioned"]
    assert block["source_report"]["path"] == f"reports/{full_path.name}"
    assert block["source_report"]["sha256"] == hashlib.sha256(
        full_path.read_bytes()
    ).hexdigest()

    # The consumer accepts the binding: the pointed file is this suite's FULL
    # v2 report, and a fresh merge over it reproduces the embedded block.
    apply_dispositions = load_script_module("apply_dispositions")
    monkeypatch.setattr(apply_dispositions, "REPO_ROOT", repo)
    from axiom_oracles.comparison.dispositions import load_dispositions

    dashboard_path = repo / "dashboard/public/data/axiom-policyengine-fiit-ecps.json"
    dispositions = load_dispositions(
        repo / "dispositions" / "fiit-ecps.yaml", repo_root=repo
    )
    # counts.unexplained counts every row left unexplained (#521), whether an
    # explicit `unexplained` entry or no entry covers it; row annotations
    # still tell the two apart.
    assert block["counts"]["unexplained"] == block["unexplained_count"] == 1001
    assert apply_dispositions._premerged_block_problems(
        dashboard_path, dashboard, dispositions
    ) == []


def test_from_report_publishes_one_snapshot_read_under_the_lock(tmp_path, monkeypatch):
    """A run replacing the report mid-republish cannot pair one run's results
    with another's provenance (sol review of #635, finding 4)."""
    run_comparison, repo = _from_report_repo(tmp_path, monkeypatch)
    raw_path = repo / "reports" / "axiom-policyengine-fiit-ecps-0-2026-10-14.json"
    first = _raw_tax_ecps_report(units=1001)
    first["provenance"]["run_id"] = "A"
    raw_path.write_text(json.dumps(first))
    second = _raw_tax_ecps_report(units=1002)
    second["provenance"]["run_id"] = "B"

    events = []
    real_flock = run_comparison.fcntl.flock
    real_read_text = Path.read_text

    def flock(handle, operation):
        events.append("lock")
        return real_flock(handle, operation)

    def read_text(path, *args, **kwargs):
        if Path(path) == raw_path:
            events.append("read")
        return real_read_text(path, *args, **kwargs)

    real_adapt = run_comparison._adapt_raw_to_v2

    def adapt_while_replaced(raw, *args, **kwargs):
        # Another run publishes report B after this republish parsed A.
        raw_path.write_text(json.dumps(second))
        return real_adapt(raw, *args, **kwargs)

    monkeypatch.setattr(run_comparison.fcntl, "flock", flock)
    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(run_comparison, "_adapt_raw_to_v2", adapt_while_replaced)
    monkeypatch.setattr(
        "sys.argv", ["run_comparison.py", "fiit-ecps", "--from-report", str(raw_path)]
    )

    assert run_comparison.main() == 0

    assert events[0] == "lock", events  # nothing read before the lock is held
    dashboard = json.loads(
        (repo / "dashboard/public/data/axiom-policyengine-fiit-ecps.json").read_text()
    )
    assert dashboard["provenance"]["run_id"] == "A"
    assert dashboard["summary"]["mismatch_count"] == 1001
    full = json.loads(
        raw_path.with_name("axiom-policyengine-fiit-ecps-0-2026-10-14-v2.json").read_text()
    )
    assert full["provenance"]["run_id"] == "A"
    assert len(full["mismatches"]) == 1001


def test_raw_harness_output_is_not_a_v2_binding_source(tmp_path):
    run_comparison = load_run_comparison_module()
    raw = tmp_path / "raw.json"
    raw.write_text(json.dumps(_raw_tax_ecps_report(units=1)))
    assert not run_comparison._is_v2_report_for(raw, "fiit-ecps")
    v2 = tmp_path / "v2.json"
    v2.write_text(json.dumps({"suite": "fiit-ecps", "summary": {}, "mismatches": []}))
    assert run_comparison._is_v2_report_for(v2, "fiit-ecps")
    assert not run_comparison._is_v2_report_for(v2, "fiit-taxsim-ecps")
    assert not run_comparison._is_v2_report_for(tmp_path / "missing.json", "fiit-ecps")


@pytest.mark.parametrize(
    "raw_kwargs, message",
    [
        ({"generated_by": "scripts/run_comparison.py::fiit-taxsim-ecps"}, "generated by"),
        ({"reemitted": True}, "re-emission"),
    ],
)
def test_from_report_refuses_reports_that_are_not_this_suites_real_run(
    tmp_path, monkeypatch, raw_kwargs, message
):
    run_comparison, repo = _from_report_repo(tmp_path, monkeypatch)
    raw_path = repo / "reports" / "raw.json"
    raw_path.write_text(json.dumps(_raw_tax_ecps_report(units=2, **raw_kwargs)))
    monkeypatch.setattr(
        "sys.argv", ["run_comparison.py", "fiit-ecps", "--from-report", str(raw_path)]
    )
    with pytest.raises(SystemExit, match=message):
        run_comparison.main()
    assert not any((repo / "dashboard/public/data").iterdir())


def test_from_report_refuses_a_report_outside_reports(tmp_path, monkeypatch):
    run_comparison, repo = _from_report_repo(tmp_path, monkeypatch)
    raw_path = repo / "elsewhere.json"
    raw_path.write_text(json.dumps(_raw_tax_ecps_report(units=2)))
    monkeypatch.setattr(
        "sys.argv", ["run_comparison.py", "fiit-ecps", "--from-report", str(raw_path)]
    )
    with pytest.raises(SystemExit, match="must be under"):
        run_comparison.main()


def test_from_report_binding_holds_when_one_cases_rows_split_by_output(
    tmp_path, monkeypatch
):
    """Two rows of one case under one concept, attributed to different
    entries by output, must survive the premerged binding check (it keys
    retained rows by output as well as case and concept)."""
    run_comparison, repo = _from_report_repo(tmp_path, monkeypatch)
    raw = _raw_tax_ecps_report(units=1001)
    raw["mismatches"].append(
        {
            "entity_id": "tax_unit_0",
            "surface": "eitc",
            "output": "eitc_earned_income",
            "axiom": 10,
            "policyengine": 0,
            "diff": 10,
        }
    )
    raw["mismatch_count"] = len(raw["mismatches"])
    (repo / "dispositions" / "fiit-ecps.yaml").write_text(
        "schema: axiom_oracles.dispositions.v1\n"
        "suite: fiit-ecps\n"
        'updated: "2026-10-14"\n'
        "entries:\n"
        "  - id: demographic\n"
        "    concept: us:tax/federal-income-tax#eitc\n"
        "    case_selector:\n"
        "      case_ids_by_output:\n"
        "        eitc_demographic_eligible: [ecps-tax_unit_0]\n"
        "    disposition: upstream_engine_gap\n"
        "    evidence:\n"
        "      mechanism: Fixture age mechanism.\n"
        "      upstream_url: https://example.test/issue/1\n"
        "    expires_on_source_change: true\n"
        "  - id: earned\n"
        "    concept: us:tax/federal-income-tax#eitc\n"
        "    case_selector:\n"
        "      case_ids_by_output:\n"
        "        eitc_earned_income: [ecps-tax_unit_0]\n"
        "    disposition: bridge_artifact\n"
        "    evidence:\n"
        "      mechanism: Fixture input mechanism.\n"
        "      upstream_url: https://example.test/issue/2\n"
        "    expires_on_source_change: true\n"
    )
    raw_path = repo / "reports" / "axiom-policyengine-fiit-ecps-0-2026-10-14.json"
    raw_path.write_text(json.dumps(raw))
    monkeypatch.setattr(
        "sys.argv", ["run_comparison.py", "fiit-ecps", "--from-report", str(raw_path)]
    )
    assert run_comparison.main() == 0

    from axiom_oracles.comparison.dispositions import load_dispositions

    dashboard_path = repo / "dashboard/public/data/axiom-policyengine-fiit-ecps.json"
    dashboard = json.loads(dashboard_path.read_text())
    counts = dashboard["summary"]["dispositioned"]["counts"]
    assert counts["upstream_engine_gap"] == 1 and counts["bridge_artifact"] == 1
    apply_dispositions = load_script_module("apply_dispositions")
    monkeypatch.setattr(apply_dispositions, "REPO_ROOT", repo)
    dispositions = load_dispositions(
        repo / "dispositions" / "fiit-ecps.yaml", repo_root=repo
    )
    assert apply_dispositions._premerged_block_problems(
        dashboard_path, dashboard, dispositions
    ) == []


def test_registry_collects_generator_execution_receipt(monkeypatch, tmp_path):
    from axiom_oracles.engine_identity import engine_receipt, record_engine_receipt

    registry = load_run_comparison_module()
    comparisons = tmp_path / "comparisons"
    comparisons.mkdir()
    (comparisons / "receipt-suite.yaml").write_text(
        "name: receipt-suite\nrunner:\n  type: fake-receipt\n"
        "  parameters: {sample_size: 1}\nartifacts:\n  report_basename: receipt-suite\n"
    )
    binary = tmp_path / "engine"
    binary.write_bytes(b"generator executable bytes")
    receipt = engine_receipt(binary)

    def generator(_runner, output):
        record_engine_receipt(receipt)
        output.write_text(json.dumps({"engines": {"left": "axiom", "right": "oracle"}}))

    monkeypatch.setattr(registry, "COMPARISONS_DIR", comparisons)
    monkeypatch.setitem(registry.RUNNERS, "fake-receipt", generator)
    output_dir = tmp_path / "reports"
    monkeypatch.setattr("sys.argv", ["run_comparison.py", "receipt-suite",
                                    "--output-dir", str(output_dir)])
    assert registry.main() == 0
    [published] = [path for path in output_dir.iterdir() if path.suffix == ".json"]
    assert json.loads(published.read_text())["provenance"]["engine"]["binary_sha256"] == receipt["binary_sha256"]
    assert not list(output_dir.glob("*.engine.json*"))


@pytest.mark.parametrize('preserve_runner_provenance', [False, True])
def test_copied_producer_without_engine_cannot_acquire_publishers_identity(
    tmp_path, preserve_runner_provenance,
):
    registry = load_run_comparison_module()
    path = tmp_path / 'copy-without-engine.json'
    path.write_text(json.dumps({'provenance': {'reemitted_report': False}}))
    registry._stamp_report_provenance(path, {
        'reemitted_report': True,
        'engine': {'commit': 'e' * 40, 'binary_sha256': 'b' * 64},
    }, preserve_runner_provenance=preserve_runner_provenance)
    provenance = json.loads(path.read_text())['provenance']
    assert provenance['reemitted_report'] is True
    assert 'engine' not in provenance


@pytest.mark.parametrize(
    ("system", "refused"), [("linux", True), ("darwin", False)]
)
@pytest.mark.parametrize("name", ["us-mfs-taxsim", "us-mfs-pe-taxsim"])
def test_us_mfs_taxsim_legs_run_only_where_the_pinned_binary_accepts_2026(
    monkeypatch, name, system, refused
):
    """The 2.30.0 Linux binary accepts 1960-2024, so a Linux host refuses the
    us-mfs TAXSIM legs before building anything; the macOS binary accepts
    2026."""
    from axiom_oracles.adapters.taxsim import pins

    run_comparison = load_run_comparison_module()
    period = run_comparison._load_comparison(name)["runner"]["parameters"]["period"]
    monkeypatch.setattr(pins, "_host_platform", lambda override=None: system)
    if refused:
        with pytest.raises(SystemExit, match="law year 2026 on linux"):
            run_comparison._require_taxsim_law_year(period, name)
    else:
        run_comparison._require_taxsim_law_year(period, name)

