"""Tests for scripts/backfill_report_provenance.py."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts" / "backfill_report_provenance.py"
GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}


def _load():
    spec = importlib.util.spec_from_file_location("backfill_report_provenance", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _commit(repo: Path, message: str, when: str) -> None:
    env = {**os.environ, **GIT_ENV, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
    for args in (["add", "-A"], ["commit", "-q", "-m", message]):
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
            cwd=repo, env=env, check=True, capture_output=True,
        )


def test_restored_report_is_dated_by_the_commit_that_introduced_its_bytes(
    tmp_path, monkeypatch
):
    """A report put back over later re-emissions keeps its original date: the
    last commit touching the file is the restore, not the run."""
    module = _load()
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True, env={**os.environ, **GIT_ENV})
    report = repo / "report.json"
    report.write_text('{"suite": "s", "run": "real"}\n')
    _commit(repo, "real run", "2026-07-05T22:33:02+00:00")
    report.write_text('{"suite": "s", "run": "re-emitted"}\n')
    _commit(repo, "re-emission", "2026-09-23T21:37:31+00:00")
    report.write_text('{"suite": "s", "run": "real"}\n')
    _commit(repo, "restore the real run", "2026-09-24T18:00:00+00:00")
    monkeypatch.setattr(module, "REPO_ROOT", repo)

    assert module._git_commit_date(report) == "2026-07-05T22:33:02Z"

    # Uncommitted content has no introducing commit: fall back to the last
    # commit touching the path.
    report.write_text('{"suite": "s", "run": "edited"}\n')
    assert module._git_commit_date(report) == "2026-09-24T18:00:00Z"


# --- Record-level rule (axiom_oracles/comparison/record_level.py) ----------------


def _rows_report(suite: str, population: str, case_id: str) -> dict:
    row = {"case_id": case_id, "concept": "probe", "left": 0.0, "right": 1.0}
    return {
        "suite": suite,
        "population": population,
        "summary": {"mismatch_count": 1},
        "mismatches": [row],
        "cases": [{"case_id": case_id}],
    }


def _write(path: Path, report: dict) -> None:
    path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")


def _isolated(tmp_path, monkeypatch, argv):
    module = _load()
    data = tmp_path / "data"
    data.mkdir()
    comparisons = tmp_path / "comparisons"
    comparisons.mkdir()
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(module, "DASHBOARD_DATA_DIR", data)
    monkeypatch.setattr(module, "COMPARISONS_DIR", comparisons)
    monkeypatch.setattr(module, "AFFECTED_MAP", comparisons / "affected_map.json")
    monkeypatch.setattr(sys, "argv", ["backfill_report_provenance.py", *argv])
    efrs = data / "probe-efrs.json"
    _write(efrs, _rows_report("probe-efrs", "enhanced-frs", "uk-efrs-person_1"))
    # An FRS-named report with no population label.
    named = data / "axiom-probe-ukfrs2023.json"
    _write(named, _rows_report("probe-named", "synthetic", "1"))
    ecps = data / "probe-ecps.json"
    _write(ecps, _rows_report("probe-ecps", "enhanced-cps", "ecps-1"))
    return module, efrs, named, ecps


def test_backfill_writes_a_withheld_report_without_its_rows(tmp_path, monkeypatch):
    module, efrs, named, ecps = _isolated(tmp_path, monkeypatch, [])

    assert module.main() == 0

    for path in (efrs, named):
        written = json.loads(path.read_text())
        assert written["mismatches"] == [] and written["cases"] == [], path.name
        assert written["record_level_rows_withheld"] is True
        assert written["summary"] == {"mismatch_count": 1}
        assert written["provenance"]["backfilled"] is True
    assert "uk-efrs-" not in efrs.read_text()
    # A published population keeps its rows.
    kept = json.loads(ecps.read_text())
    assert [row["case_id"] for row in kept["mismatches"]] == ["ecps-1"]
    assert "record_level_rows_withheld" not in kept


def test_backfill_check_names_the_rule_for_a_withheld_report_with_rows(
    tmp_path, monkeypatch, capsys
):
    module, efrs, named, ecps = _isolated(tmp_path, monkeypatch, ["--check"])
    before = {path: path.read_bytes() for path in (efrs, named, ecps)}

    assert module.main() == 1

    err = capsys.readouterr().err
    assert "data/probe-efrs.json holds individual records" in err
    assert "data/axiom-probe-ukfrs2023.json holds individual records" in err
    assert "probe-ecps.json holds individual records" not in err
    assert "record_level.py" in err
    assert {path: path.read_bytes() for path in before} == before
