"""Individual survey records stay out of public content.

One rule (``axiom_oracles.comparison.record_level``) decides which comparison
populations may publish per-record rows. These tests pin the rule itself, each
writer that applies it (the dashboard copy, case chunks, the overview bundle,
the affected-rerun map and the weekly CI matrix), and the committed public
data tree. Every report and config here is synthetic.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import yaml

from axiom_oracles.comparison.record_level import (
    RECORD_LEVEL_KEYS,
    WITHHELD_CASE_ID_PREFIX,
    config_withholds_records,
    population_withholds_records,
    report_withholds_records,
    without_record_level_rows,
)


REPO = Path(__file__).parents[1]
EFRS_SUITE = "uk-tax-benefits-efrs"
EFRS_CONFIGS = {"uk-tax-benefits-efrs", "uk-universal-credit-efrs"}


def _load(name: str):
    path = REPO / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"record_level_{name}", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _row(case_id: str) -> dict:
    return {
        "case_id": case_id,
        "concept": "probe:benefit",
        "kind": "amount_difference",
        "left": 0.0,
        "right": 100.0,
        "difference": -100.0,
    }


def _efrs_report() -> dict:
    """A synthetic enhanced-FRS report carrying one row of each record kind."""
    case_id = f"{WITHHELD_CASE_ID_PREFIX}person_1"
    return {
        "schema_version": "axiom.comparison_report.v2.1",
        "suite": EFRS_SUITE,
        "population": "enhanced-frs",
        "engines": {"left": "axiom", "right": "policyengine"},
        "case_count": 1,
        "aggregates": [
            {"concept": "probe:benefit", "comparison_count": 1, "mismatch_count": 1}
        ],
        "cases": [
            {
                "case_id": case_id,
                "metadata": {
                    "dataset": "enhanced_frs_2023_24",
                    "population": "enhanced-frs",
                },
                "mismatches": [_row(case_id)],
            }
        ],
        "mismatches": [_row(case_id)],
        "observed_outputs": [
            {"case_id": case_id, "engine": "policyengine", "variable": "probe", "value": 100.0}
        ],
        "summary": {"comparison_count": 1, "match_count": 0, "mismatch_count": 1},
    }


def _ecps_report(suite: str = "probe-ecps") -> dict:
    """A synthetic enhanced-CPS report: its rows stay published."""
    return {
        "schema_version": "axiom.comparison_report.v2",
        "suite": suite,
        "population": "enhanced-cps",
        "case_count": 1,
        "cases": [],
        "mismatches": [_row("ecps-1")],
        "summary": {"comparison_count": 1, "match_count": 0, "mismatch_count": 1},
    }


# --- The rule -------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "enhanced-frs",
        "Enhanced-FRS",
        " enhanced-frs ",
        "enhanced_frs_2023_24",
        "frs-2023",
        "FRS",
        "uk-efrs",
        "axiom-encode-uk-efrs-compare",
        "Family Resources Survey",
        "family_resources_survey_2022",
        "enhancedfrs",
        # Compact spellings, with or without a "uk" prefix or a year.
        "UKFRS2023",
        "ukfrs",
        "ukefrs_2023_24",
        "frs2023",
        "efrs",
        "UK FRS 2023",
    ],
)
def test_frs_family_names_withhold_records(name):
    assert population_withholds_records(name) is True


@pytest.mark.parametrize(
    "name",
    [
        "enhanced-cps",
        "synthetic",
        "case-grid",
        "snap-qc-puf",
        "populace-us",
        "spsd-synthetic-2022",
        "fiit-ecps",
        "de-worker-dual-oracle-13-households",
        # Every other label the committed dashboard reports carry.
        "config",
        "pinned",
        "rulespec-parameters",
        "rulespec-coverage",
        "synthetic-components",
        "yale-panel-covered-slice",
        "treasury-incomeexplorer-emtr-scenario-grid",
        "taxsim-csv",
        "populace-uk",
        "",
        None,
        3,
    ],
)
def test_other_populations_publish_records(name):
    assert population_withholds_records(name) is False


@pytest.mark.parametrize(
    "report",
    [
        {"population": "enhanced-frs"},
        {"dataset": "enhanced_frs_2023_24"},
        {"dataset_identity": {"dataset": "enhanced_frs_2023_24"}},
        {"dataset_identity": {"population": "enhanced-frs"}},
        {"cases": [{"case_id": "c1", "metadata": {"population": "enhanced-frs"}}]},
        {"cases": [{"case_id": "c1", "metadata": {"dataset": "enhanced_frs_2023_24"}}]},
        # The adapter's case ids mark a report even with no population label.
        {"mismatches": [{"case_id": f"{WITHHELD_CASE_ID_PREFIX}benunit_1"}]},
        {"cases": [{"case_id": f"{WITHHELD_CASE_ID_PREFIX}person_1"}]},
        {"observed_outputs": [{"case_id": f"{WITHHELD_CASE_ID_PREFIX}person_1"}]},
        # The provenance block run_comparison.py and the backfill stamp.
        {"provenance": {"dataset": {"source": "report", "population": "enhanced-frs"}}},
        {"provenance": {"dataset": {"source": "pinned", "filename": "UKFRS2023.h5"}}},
        {"dataset_identity": {"source": "pinned", "filename": "enhanced_frs_2023_24.h5"}},
        # A unified record's tuple, as an id or a pinned block.
        {"tuple": {"population": "frs2023"}},
        {"tuple": {"population": {"id": "ukfrs-2023", "sha256": "0" * 64}}},
    ],
)
def test_report_withholds_records_on_any_frs_signal(report):
    assert report_withholds_records(report) is True


def test_ecps_and_malformed_reports_are_not_withheld():
    assert report_withholds_records(_ecps_report()) is False
    ecps_provenance = {"provenance": {"dataset": {"source": "config", "population": "enhanced-cps"}}}
    assert report_withholds_records(ecps_provenance) is False
    assert report_withholds_records({"tuple": {"population": {"id": "de-worker-dual-oracle-13-households"}}}) is False
    assert report_withholds_records({"provenance": "not-a-mapping", "tuple": [1]}) is False
    assert report_withholds_records({"population": "synthetic", "cases": [None, 3]}) is False
    assert report_withholds_records(None) is False
    assert report_withholds_records([]) is False


@pytest.mark.parametrize(
    ("config", "withheld"),
    [
        ({"population": "enhanced-frs"}, True),
        ({"runner": {"type": "axiom-encode-uk-efrs-compare"}}, True),
        ({"runner": {"type": "x", "parameters": {"dataset": "enhanced_frs_2023_24"}}}, True),
        ({"runner": {"type": "x", "parameters": {"population": "enhanced-frs"}}}, True),
        ({"runner": {"type": "axiom-encode-tax-ecps-compare",
                     "parameters": {"population": "enhanced-cps"}}}, False),
        # A config that names no population still fails closed on its names.
        ({"name": "probe-ukfrs2023", "runner": {"type": "x"}}, True),
        ({"runner": {"type": "x"}, "artifacts": {"report_basename": "axiom-uk-frs2023"}}, True),
        ({"runner": {"type": "x"}, "dashboard": {"suite": "uk-efrs-probe"}}, True),
        ({"name": "probe-ecps", "runner": {"type": "x"},
          "artifacts": {"report_basename": "axiom-policyengine-probe-ecps"},
          "dashboard": {"suite": "probe-ecps", "filename": "probe-ecps.json"}}, False),
        ({"runner": "not-a-mapping"}, False),
        ({"runner": {"type": "x"}, "artifacts": "x", "dashboard": None}, False),
        (None, False),
    ],
)
def test_config_withholds_records(config, withheld):
    assert config_withholds_records(config) is withheld


def _registry_configs():
    for path in sorted((REPO / "comparisons").glob("*.yaml")):
        if path.name.endswith(".fixtures.yaml"):
            continue
        config = yaml.safe_load(path.read_text())
        if isinstance(config, dict) and "name" in config:
            yield path, config


def test_every_withheld_registry_config_is_manual_and_ecps_is_not_withheld():
    withheld = {
        path.stem for path, config in _registry_configs() if config_withholds_records(config)
    }
    # Exactly the two FRS suites: the wider classifier withholds no other
    # registry entry (ECPS, synthetic, case-grid, SNAP QC, populace, ...).
    assert withheld == EFRS_CONFIGS
    for path, config in _registry_configs():
        if path.stem in withheld:
            assert config.get("ci") == "manual", path.name
        if "ecps" in path.stem:
            assert path.stem not in withheld, path.name


def test_only_the_frs_dashboard_report_is_withheld():
    """The wider classifier leaves every committed non-FRS report published."""
    data = REPO / "dashboard" / "public" / "data"
    manifest = json.loads((data / "manifest.json").read_text())
    withheld = {
        name
        for name in manifest["reports"]
        if (data / name).exists()
        and report_withholds_records(json.loads((data / name).read_text()))
    }
    assert withheld == {"axiom-policyengine-uk-universal-credit-efrs.json"}


def test_without_record_level_rows_empties_rows_and_keeps_aggregates():
    report = _efrs_report()
    stripped = without_record_level_rows(report)
    assert all(stripped[key] == [] for key in RECORD_LEVEL_KEYS)
    assert stripped["record_level_rows_withheld"] is True
    assert stripped["aggregates"] == report["aggregates"]
    assert stripped["summary"] == report["summary"]
    # The input is not mutated.
    assert report["mismatches"] and report["cases"] and report["observed_outputs"]


def test_without_record_level_rows_leaves_a_row_free_report_unchanged():
    report = {"suite": "probe", "cases": [], "mismatches": [], "summary": {}}
    assert without_record_level_rows(report) == report


# --- run_comparison.py: the dashboard copy and --list ------------------------------


def test_dashboard_writer_withholds_an_efrs_report(monkeypatch, tmp_path, capsys):
    run_comparison = _load("run_comparison")
    data = tmp_path / "data"
    monkeypatch.setattr(run_comparison, "DASHBOARD_DATA_DIR", data)

    run_comparison._write_dashboard_report(
        _efrs_report(), f"axiom-policyengine-{EFRS_SUITE}.json"
    )

    # No dashboard copy, no manifest entry, no case chunks: nothing is written.
    assert not data.exists()
    assert "Withheld dashboard copy" in capsys.readouterr().out


def test_dashboard_writer_withholds_a_report_marked_only_by_case_ids(monkeypatch, tmp_path):
    run_comparison = _load("run_comparison")
    data = tmp_path / "data"
    monkeypatch.setattr(run_comparison, "DASHBOARD_DATA_DIR", data)
    report = _ecps_report("unlabelled")
    report.pop("population")
    report["mismatches"] = [_row(f"{WITHHELD_CASE_ID_PREFIX}person_1")]

    run_comparison._write_dashboard_report(report, "unlabelled.json")

    assert not data.exists()


def test_dashboard_writer_still_publishes_an_ecps_report(monkeypatch, tmp_path):
    run_comparison = _load("run_comparison")
    monkeypatch.setattr(run_comparison, "DASHBOARD_DATA_DIR", tmp_path)

    run_comparison._write_dashboard_report(_ecps_report(), "probe-ecps.json")

    stored = json.loads((tmp_path / "probe-ecps.json").read_text())
    assert stored["population"] == "enhanced-cps"
    assert [row["case_id"] for row in stored["mismatches"]] == ["ecps-1"]
    assert "record_level_rows_withheld" not in stored
    assert "probe-ecps.json" in json.loads((tmp_path / "manifest.json").read_text())["reports"]


def _write_config(directory: Path, name: str, **extra) -> None:
    config = {
        "name": name,
        "runner": {
            "type": "axiom-encode-uk-efrs-compare",
            "parameters": {"dataset": "enhanced_frs_2023_24"},
        },
        **extra,
    }
    (directory / f"{name}.yaml").write_text(yaml.safe_dump(config))


def test_list_rejects_a_withheld_config_without_manual_ci(monkeypatch, tmp_path):
    run_comparison = _load("run_comparison")
    _write_config(tmp_path, "probe-efrs")
    monkeypatch.setattr(run_comparison, "COMPARISONS_DIR", tmp_path)
    monkeypatch.setattr(sys, "argv", ["run_comparison.py", "--list"])

    with pytest.raises(SystemExit, match="ci: manual"):
        run_comparison.main()


def test_list_accepts_a_withheld_config_with_manual_ci(monkeypatch, tmp_path, capsys):
    run_comparison = _load("run_comparison")
    _write_config(tmp_path, "probe-efrs", ci="manual")
    monkeypatch.setattr(run_comparison, "COMPARISONS_DIR", tmp_path)
    monkeypatch.setattr(sys, "argv", ["run_comparison.py", "--list"])

    assert run_comparison.main() == 0
    assert "probe-efrs" in capsys.readouterr().out


def test_canonical_record_is_refused_for_a_withheld_config():
    run_comparison = _load("run_comparison")
    config = {
        "population": "enhanced-frs",
        "artifacts": {"canonical_record": "comparisons/records/probe-efrs.json"},
    }

    with pytest.raises(SystemExit, match="canonical_record is not allowed"):
        run_comparison._canonical_record_path(config)


def test_canonical_record_still_resolves_for_an_ecps_config():
    run_comparison = _load("run_comparison")
    config = {
        "runner": {"type": "x", "parameters": {"population": "enhanced-cps"}},
        "artifacts": {"canonical_record": "comparisons/records/probe-ecps.json"},
    }

    target = run_comparison._canonical_record_path(config)
    assert target == (run_comparison.REPO_ROOT / "comparisons/records/probe-ecps.json").resolve()


# --- emit_case_artifacts.py ------------------------------------------------------


def _emitter(tmp_path: Path):
    module = _load("emit_case_artifacts")
    data = tmp_path / "data"
    data.mkdir()
    module.DASHBOARD_DATA = data
    module.OUT_ROOT = data / "cases"
    module.REPORTS = tmp_path / "reports"
    module.REPORTS.mkdir()
    return module


def test_emitter_writes_no_artifacts_for_an_efrs_suite(tmp_path):
    module = _emitter(tmp_path)
    basename = f"axiom-policyengine-{EFRS_SUITE}"
    (module.REPORTS / f"{basename}-0-2026-01-01.json").write_text(json.dumps(_efrs_report()))
    (module.DASHBOARD_DATA / f"{basename}.json").write_text(json.dumps(_efrs_report()))

    # Withheld from the report itself, even when the config entry says nothing.
    message = module.emit_suite(EFRS_SUITE, {"basename": basename, "withheld": False})

    assert message.startswith(f"withhold {EFRS_SUITE}")
    assert not module.OUT_ROOT.exists()


def test_emitter_withholds_a_suite_its_config_marks(tmp_path):
    module = _emitter(tmp_path)
    message = module.emit_suite(EFRS_SUITE, {"basename": "absent", "withheld": True})
    assert message.startswith(f"withhold {EFRS_SUITE}")
    assert not module.OUT_ROOT.exists()


def test_check_fails_when_efrs_case_artifacts_are_committed(tmp_path):
    module = _emitter(tmp_path)
    config = {"basename": "absent", "withheld": True}
    assert module.check_suite_artifacts(EFRS_SUITE, config) == ([], {})

    suite_dir = module.OUT_ROOT / EFRS_SUITE
    suite_dir.mkdir(parents=True)
    (suite_dir / "chunk-0.json").write_text("[]")
    problems, stats = module.check_suite_artifacts(EFRS_SUITE, config)

    assert stats == {}
    assert len(problems) == 1
    assert "stay out of public data" in problems[0]


def test_emitter_does_not_withhold_an_ecps_suite(tmp_path):
    module = _emitter(tmp_path)
    config = {"basename": "x", "withheld": False}
    assert module.withholds_records(config, _ecps_report(), None) is False


def test_emitter_suite_registry_marks_the_efrs_configs(tmp_path):
    module = _emitter(tmp_path)
    suites = module.dashboard_suites()
    assert all(suites[suite]["withheld"] is True for suite in EFRS_CONFIGS)
    ecps = [suite for suite in suites if "ecps" in suite]
    assert ecps
    assert not any(suites[suite]["withheld"] for suite in ecps)


# --- generate_dashboard_overview.py -------------------------------------------------


def test_overview_bundle_strips_efrs_rows_and_keeps_ecps_rows(monkeypatch, tmp_path):
    module = _load("generate_dashboard_overview")
    data = tmp_path / "data"
    data.mkdir()
    (data / "manifest.json").write_text(json.dumps({"reports": ["efrs.json", "ecps.json"]}))
    (data / "efrs.json").write_text(json.dumps(_efrs_report()))
    (data / "ecps.json").write_text(json.dumps(_ecps_report()))
    monkeypatch.setattr(module, "DATA", data)

    bundle = module.build()
    reports = {report["file"]: report for report in bundle["reports"]}

    efrs = reports["efrs.json"]
    assert efrs.get("cases") is None
    assert efrs["mismatches"] == [] and efrs["observed_outputs"] == []
    assert efrs["record_level_rows_withheld"] is True
    assert efrs["aggregates"] == _efrs_report()["aggregates"]
    ecps = reports["ecps.json"]
    assert [row["case_id"] for row in ecps["mismatches"]] == ["ecps-1"]
    assert "record_level_rows_withheld" not in ecps
    assert WITHHELD_CASE_ID_PREFIX not in json.dumps(bundle)


# --- generate_affected_map.py and the weekly CI matrix -----------------------------


def test_affected_map_routing_requires_manual_ci_for_a_withheld_config():
    gam = _load("generate_affected_map")
    efrs = {"name": "probe-efrs", "runner": {"type": "axiom-encode-uk-efrs-compare"}}

    with pytest.raises(SystemExit, match="ci: manual"):
        gam.ci_routing(efrs)
    with pytest.raises(SystemExit, match="ci: manual"):
        gam.ci_routing({**efrs, "ci": "snap-qc-replay"})
    assert gam.ci_routing({**efrs, "ci": "manual"}) == (None, None)
    ecps = {"name": "probe-ecps", "runner": {"type": "axiom-encode-tax-ecps-compare"}}
    assert gam.ci_routing(ecps) == ("probe-ecps", None)


def _discover_code() -> str:
    workflow = yaml.safe_load((REPO / ".github/workflows/comparisons.yml").read_text())
    run = next(
        step["run"]
        for step in workflow["jobs"]["discover"]["steps"]
        if step.get("id") == "list"
    )
    return textwrap.dedent(run.split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0])


def _discover(tmp_path: Path, only: str) -> subprocess.CompletedProcess:
    rule = tmp_path / "axiom_oracles" / "comparison" / "record_level.py"
    rule.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(REPO / "axiom_oracles" / "comparison" / "record_level.py", rule)
    comparisons = tmp_path / "comparisons"
    comparisons.mkdir(exist_ok=True)
    # The withheld config declares no ci routing: the rule alone keeps it out.
    _write_config(comparisons, "probe-efrs")
    (comparisons / "probe-ecps.yaml").write_text(
        yaml.safe_dump({"name": "probe-ecps", "runner": {"type": "axiom-encode-tax-ecps-compare"}})
    )
    output = tmp_path / "github-output"
    return subprocess.run(
        [sys.executable, "-c", _discover_code()],
        cwd=tmp_path,
        env={**os.environ, "ONLY": only, "GITHUB_OUTPUT": str(output)},
        capture_output=True,
        text=True,
    )


def test_weekly_matrix_never_runs_a_withheld_suite(tmp_path):
    result = _discover(tmp_path, "")
    assert result.returncode == 0, result.stderr
    line = (tmp_path / "github-output").read_text().strip()
    matrix = json.loads(line.split("=", 1)[1])
    assert [leg["name"] for leg in matrix["include"]] == ["probe-ecps"]


def test_weekly_matrix_refuses_to_dispatch_a_withheld_suite_by_name(tmp_path):
    result = _discover(tmp_path, "probe-efrs")
    assert result.returncode != 0
    assert "declares ci: manual" in result.stderr


# --- The committed public data tree -------------------------------------------------


def test_no_tracked_public_data_file_carries_an_efrs_case_id():
    listed = subprocess.run(
        ["git", "ls-files", "-z", "dashboard/public/data"],
        cwd=REPO,
        check=True,
        capture_output=True,
    ).stdout
    assert listed, "expected tracked files under dashboard/public/data"
    found = subprocess.run(
        ["git", "grep", "-l", "-F", "-e", "uk-efrs-person_", "-e", "uk-efrs-benunit_",
         "--", "dashboard/public/data"],
        cwd=REPO,
        capture_output=True,
        text=True,
    )
    # git grep exits 1 when no tracked file matches, 0 when one does.
    assert found.returncode == 1, found.stdout + found.stderr


def test_committed_withheld_reports_carry_no_record_rows():
    data = REPO / "dashboard" / "public" / "data"
    manifest = json.loads((data / "manifest.json").read_text())
    assert f"axiom-policyengine-{EFRS_SUITE}.json" not in manifest["reports"]
    for name in manifest["reports"]:
        path = data / name
        if not path.exists():
            continue
        report = json.loads(path.read_text())
        if report_withholds_records(report):
            assert not any(report.get(key) for key in RECORD_LEVEL_KEYS), name
    assert not (data / "cases" / EFRS_SUITE).exists()
    overview = (data / "overview.json").read_bytes()
    assert WITHHELD_CASE_ID_PREFIX.encode() not in overview
