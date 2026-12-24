import subprocess
from pathlib import Path

import pytest
import yaml

from axiom_oracles.adapters.axiom.runner import AxiomRulesRunner
from axiom_oracles.bridges import snap_populace
from axiom_oracles.engine_compat import stage_pure_root


def test_stages_multipart_council_only(tmp_path):
    root = tmp_path / "rulespec-uk"
    council = "uk-isle-of-wight"
    (root / council).mkdir(parents=True)
    (root / council / "fixture").write_text("copied")
    (root / "programs").mkdir()
    staged = stage_pure_root(root, {council}, tmp_path / "stage")
    assert (staged / council / "fixture").read_text() == "copied"
    assert not (staged / "programs").exists()


def test_names_every_unstageable_request(tmp_path):
    root = tmp_path / "rulespec-uk"
    (root / "uk--bad").mkdir(parents=True)
    (root / "uk-file").touch()
    requested = {"uk--bad", "uk-missing", "uk-file", "../outside"}
    with pytest.raises(ValueError) as error:
        stage_pure_root(root, requested, tmp_path / "stage")
    assert all(name in str(error.value) for name in requested)


def test_a_failed_or_blocked_copy_is_reported(tmp_path, monkeypatch):
    root = tmp_path / "rulespec-us"
    (root / "us").mkdir(parents=True)
    stage = tmp_path / "stage"
    (stage / "rulespec-us").mkdir(parents=True)
    (stage / "rulespec-us" / "us").touch()
    with pytest.raises(ValueError, match="Cannot stage jurisdictions.*: us$"):
        stage_pure_root(root, {"us"}, stage)

    def full_disk(*args, **kwargs):
        raise OSError("no space")

    monkeypatch.setattr("axiom_oracles.engine_compat.shutil.copytree", full_disk)
    with pytest.raises(ValueError, match=r"us \(no space\)"):
        stage_pure_root(root, {"us"}, tmp_path / "other")


def _workspace(tmp_path):
    for name in ("rulespec-uk/uk", "rulespec-us/us", "rulespec-us/us-co"):
        (tmp_path / name).mkdir(parents=True)
        (tmp_path / name / "fixture.yaml").write_text("format: rulespec/v1\n")
    return tmp_path


def _program(path, *imports):
    path.write_text(
        yaml.safe_dump(
            {
                "format": "rulespec/v1",
                "module": {"kind": "composition"},
                "imports": list(imports),
                "rules": [],
            }
        )
    )
    return path


def _compile_by_adapter(program, workspace, engine, tmp_path, monkeypatch):
    AxiomRulesRunner(
        binary_path=tmp_path / "engine",
        rulespec_repo_roots=(workspace,),
        subprocess_run=engine,
    )._artifact_path(tmp_path, program)


def _compile_by_snap(program, workspace, engine, tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", engine)
    (tmp_path / "engine").write_bytes(b"fake engine")
    snap_populace.compile_program(
        tmp_path / "engine", program, tmp_path / "out.json", env={},
        workspace_root=workspace,
    )


def _compile_by_registry(program, workspace, engine, tmp_path, monkeypatch):
    from scripts import run_comparison

    monkeypatch.setattr(run_comparison, "_checked_compose_roots", lambda params: [])
    monkeypatch.setattr(run_comparison.subprocess, "run", engine)
    run_comparison._ensure_composed_axiom_program(
        {
            "axiom_program": str(program),
            "axiom_composed_program": str(program),
            "axiom_compiled_program": str(tmp_path / "out.json"),
            "axiom_compose_binary": str(program),
            "axiom_rulespec_repo_roots": str(workspace),
        },
        tmp_path / "rules-engine",
    )


@pytest.mark.parametrize(
    "compile_program", [_compile_by_adapter, _compile_by_snap, _compile_by_registry]
)
def test_a_workspace_of_several_countries_stages_only_what_is_asked(
    compile_program, tmp_path, monkeypatch
):
    """Another country's checkout is not a failure; a name in no checkout is."""
    workspace = _workspace(tmp_path / "workspace")
    staged = []
    offered = []

    def engine(command, **kwargs):
        offered.extend(
            Path(root).name
            for flag, root in zip(command, command[1:])
            if flag == "--rulespec-root"
        )
        staged.extend(
            str(path.relative_to(root.parent))
            for flag, root in zip(command, map(Path, command[1:]))
            if flag == "--rulespec-root"
            for path in root.iterdir()
        )
        return subprocess.CompletedProcess(command, 0, "", "")

    program = _program(tmp_path / "program.yaml", "us:fixture", "us-co:fixture")
    compile_program(program, workspace, engine, tmp_path, monkeypatch)
    assert sorted(staged) == ["rulespec-us/us", "rulespec-us/us-co"]
    # The engine refuses a root that holds none of the jurisdictions.
    assert offered == ["rulespec-us"]

    # Like a failed compile, so `compare` shows the message and no traceback.
    _program(program, "us:fixture", "us-zz:fixture")
    with pytest.raises(RuntimeError, match="Cannot stage jurisdictions.*: us-zz$"):
        compile_program(program, workspace, engine, tmp_path, monkeypatch)
