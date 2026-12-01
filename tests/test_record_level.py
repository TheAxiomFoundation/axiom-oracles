"""Individual survey records stay out of public content.

One rule (``axiom_oracles.comparison.record_level``) decides which comparison
populations may publish per-record rows. These tests pin the rule itself, the
writers and checks that apply it (run_comparison.py's destinations and
dashboard copy, case chunks, the overview bundle, the affected-rerun map, the
weekly CI matrix and report artifact, and the disposition rewrite), what the
rule's docstrings claim about them, and the committed public data tree. Every
report and config here is synthetic.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import shlex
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
    case_row_withholds_records,
    config_withholds_records,
    named_report_withholds_records,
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
        # The bridge records each failed record with its case id.
        "errors": [
            {"engine": "axiom", "case_id": case_id, "surface": "probe", "error": "probe failure"}
        ],
        "summary": {
            "comparison_count": 1,
            "error_count": 1,
            "match_count": 0,
            "mismatch_count": 1,
        },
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
        # Populace UK, the enhanced FRS's current name, and its artifact.
        "populace-uk",
        "Populace UK",
        "PopulaceUK",
        "policyengine/populace-uk-private",
        "populace_uk_2023.h5",
        "populace-uk-2023-dd68c73-4aa4b14-20260619T023711Z",
        "axiom-encode-uk-populace-compare",
        "uk-tax-benefits-populace",
        "axiom-policyengine-uk-universal-credit-populace",
        # The compact aliases as tokens of their own, digits allowed beside.
        "populaceuk2023",
        "UKPopulace",
        "populace.uk",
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
        # Populace US and the US state Populace suites stay published.
        "policyengine/populace-us",
        "populace_us_2024.h5",
        "populace-us-2024-f0af251-703bd81a565c-20260620T201958Z",
        "populace://policyengine/populace-us/populace_us_2024.h5",
        "populace-us@populace-us-2024-f0af251-703bd81a565c-20260620T201958Z",
        "ca-income-tax-populace",
        "axiom-encode-tax-populace-compare",
        # A UK suite over another population.
        "uk-winter-fuel-ukmod",
        # "populace" inside a longer word is not the Populace token, beside a
        # "uk" token or run together with "uk" (round-2 review P2).
        "nonpopulace-uk-x",
        "uk-nonpopulace",
        "subpopulaceuk",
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
        # Populace UK as the loader stamps it (axiom_oracles/bridges/
        # population.py) on a raw bridge report, and as provenance.py keeps it.
        {"dataset_identity": {
            "country": "uk", "source": "pinned", "path": "/cache/x.h5",
            "sha256": "f17306ccb2aa",
            "revision": "populace-uk-2023-dd68c73-4aa4b14-20260619T023711Z",
            "built_with": "2.89.2",
        }},
        {"provenance": {"dataset": {
            "country": "uk", "source": "pinned", "sha256": "f17306ccb2aa",
            "revision": "populace-uk-2023-dd68c73-4aa4b14-20260619T023711Z",
        }}},
        # A local override records a bare path and digest; the unpinned
        # escape hatch records only a year.
        {"dataset_identity": {"country": "uk", "source": "local-override",
                              "path": "/data/override.h5", "sha256": "0" * 12}},
        {"provenance": {"dataset": {"country": "UK", "source": "unpinned", "revision": "2023"}}},
        # Without a loader source, a Populace path or repo still marks a UK block.
        {"dataset_identity": {"country": "uk", "path": "/cache/populace/x.h5"}},
        {"provenance": {"dataset": {"repo_id": "policyengine/populace-uk-private"}}},
        {"dataset_identity": {"filename": "populace_uk_2023.h5"}},
        # Every row under a record-level key is read as a case row (verifier
        # T5, T12, T13): a chunk-style id, a row-level dataset block, a
        # population given as a block, here or at the top level.
        {"mismatches": [{"id": f"{WITHHELD_CASE_ID_PREFIX}person_1"}]},
        {"oracle_divergences": [{"id": f"{WITHHELD_CASE_ID_PREFIX}benunit_1"}]},
        {"errors": [{"case_id": "1", "dataset_identity": {"country": "gb", "source": "local-override"}}]},
        {"mismatches": [{"case_id": "1", "population": {"id": "enhanced-frs"}}]},
        {"observed_outputs": [{"case_id": "1", "metadata": {"dataset": {"filename": "UKFRS2023.h5"}}}]},
        {"population": {"id": "enhanced-frs"}},
        {"population": {"name": "Family Resources Survey"}},
        {"dataset": {"country": "uk", "source": "pinned", "revision": "2023"}},
    ],
)
def test_report_withholds_records_on_any_frs_signal(report):
    assert report_withholds_records(report) is True


def test_ecps_and_malformed_reports_are_not_withheld():
    assert report_withholds_records(_ecps_report()) is False
    ecps_provenance = {"provenance": {"dataset": {"source": "config", "population": "enhanced-cps"}}}
    assert report_withholds_records(ecps_provenance) is False
    # Populace US, as the loader stamps it and as provenance.py keeps it.
    populace_us = {
        "country": "us",
        "source": "pinned",
        "path": "/cache/datasets--policyengine--populace-us/snapshots/x/populace_us_2024.h5",
        "repo_id": "policyengine/populace-us",
        "filename": "populace_us_2024.h5",
        "sha256": "16be6338f9d0",
        "revision": "populace-us-2024-f0af251-703bd81a565c-20260620T201958Z",
        "built_with": "1.729.0",
    }
    assert report_withholds_records({"dataset_identity": populace_us}) is False
    assert report_withholds_records({"provenance": {"dataset": populace_us}}) is False
    # A UK block the Populace loader did not stamp names no withheld population.
    uk_synthetic = {"country": "uk", "source": "config", "population": "synthetic"}
    assert report_withholds_records({"provenance": {"dataset": uk_synthetic}}) is False
    assert report_withholds_records({"tuple": {"population": {"id": "de-worker-dual-oracle-13-households"}}}) is False
    assert report_withholds_records({"provenance": "not-a-mapping", "tuple": [1]}) is False
    assert report_withholds_records({"population": "synthetic", "cases": [None, 3]}) is False
    # Rows and blocks of a published population stay published.
    assert report_withholds_records({"population": {"id": "enhanced-cps"}}) is False
    assert report_withholds_records({"population": {"id": None, "name": 3}}) is False
    assert report_withholds_records(
        {"mismatches": [{"id": "ecps-1", "population": "populace-us",
                         "dataset_identity": populace_us}]}
    ) is False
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
        # A UK Populace suite with no legacy `dataset: enhanced_frs_...` line.
        ({"name": "uk-tax-benefits-populace", "runner": {"type": "x"}}, True),
        ({"runner": {"type": "axiom-encode-uk-populace-compare"}}, True),
        ({"runner": {"type": "x", "parameters": {
            "repo_id": "policyengine/populace-uk-private"}}}, True),
        ({"runner": {"type": "x", "parameters": {
            "revision": "populace-uk-2023-dd68c73-4aa4b14-20260619T023711Z"}}}, True),
        ({"runner": {"type": "x", "parameters": {"country": "uk", "source": "pinned"}}}, True),
        # Populace US suites stay published.
        ({"name": "ca-income-tax-populace",
          "runner": {"type": "axiom-encode-tax-populace-compare",
                     "parameters": {"repo_id": "policyengine/populace-us"}},
          "dashboard": {"suite": "ca-income-tax-populace",
                        "filename": "axiom-policyengine-ca-income-tax-populace.json"}}, False),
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
    assert all(stripped.get(key, []) == [] for key in RECORD_LEVEL_KEYS)
    assert stripped["record_level_rows_withheld"] is True
    assert stripped["aggregates"] == report["aggregates"]
    assert stripped["summary"] == report["summary"]
    # The input is not mutated.
    assert report["mismatches"] and report["cases"] and report["observed_outputs"]


def test_native_oracle_divergences_are_record_level_rows():
    """The enhanced-FRS bridge's native divergences carry per-record values."""
    report = {
        "population": "enhanced-frs",
        "oracle_divergences": [
            {"surface": "probe", "entity_id": "1", "axiom": 0.0, "policyengine": 1.0}
        ],
    }
    assert "oracle_divergences" in RECORD_LEVEL_KEYS
    stripped = without_record_level_rows(report)
    assert stripped["oracle_divergences"] == []
    assert stripped["record_level_rows_withheld"] is True


@pytest.mark.parametrize(
    ("report", "names", "withheld"),
    [
        # An FRS-named report with no population metadata.
        ({"suite": "probe", "errors": [{"case_id": "1"}]}, ("axiom-probe-efrs.json",), True),
        ({"suite": "probe"}, ("dashboard/public/data/probe-ukfrs2023.json",), True),
        # Its own suite marks it.
        ({"suite": "uk-tax-benefits-efrs"}, (), True),
        ({"suite": "probe"}, ("probe.json", "uk-efrs-probe"), True),
        ({"suite": "probe", "population": "enhanced-frs"}, ("probe.json",), True),
        # Each directory of a relative name is read too (verifier T4).
        ({"suite": "probe", "mismatches": [{"case_id": "1"}]}, ("uk-efrs/probe.json",), True),
        ({"suite": "probe"}, ("frs2023/nested/probe.json",), True),
        ({"suite": "probe"}, ("populace-uk/probe.json",), True),
        ({"suite": "probe"}, ("nested/probe.json", "ecps/probe-ecps.json"), False),
        ({"suite": "probe"}, ("populace-us/probe.json", "uk/populace-x.json"), False),
        # Published names and payloads stay published.
        (_ecps_report(), ("axiom-policyengine-probe-ecps.json",), False),
        ({"suite": "ca-income-tax-populace"}, ("axiom-policyengine-ca-income-tax-populace.json",), False),
        ({"suite": "probe"}, (None, 3), False),
        (None, ("probe.json",), False),
    ],
)
def test_named_report_withholds_records(report, names, withheld):
    assert named_report_withholds_records(report, *names) is withheld


@pytest.mark.parametrize(
    ("row", "withheld"),
    [
        ({"id": f"{WITHHELD_CASE_ID_PREFIX}person_1", "m": []}, True),
        ({"case_id": f"{WITHHELD_CASE_ID_PREFIX}benunit_1"}, True),
        ({"id": "1", "metadata": {"population": "enhanced-frs"}}, True),
        ({"id": "1", "dataset": "enhanced_frs_2023_24"}, True),
        ({"id": "1", "dataset_identity": {"country": "gb", "source": "local-override"}}, True),
        ({"id": "ecps-1", "m": [], "h": {"n": 2}}, False),
        ({"id": 42988, "m": []}, False),
        ("uk-efrs-person_1", False),
    ],
)
def test_case_row_withholds_records(row, withheld):
    assert case_row_withholds_records(row) is withheld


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


# --- run_comparison.py: the full report and the republish path ---------------------


#: The repository's own ignore rules for reports/ (.gitignore).
REPORTS_GITIGNORE = "reports/*.json\nreports/*.log\nreports/.*.lock\nreports/.*.tmp\n"


def _private_repo(root: Path, monkeypatch) -> Path:
    """A git work tree at ``root`` ignoring reports/ as the repository does."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    (root / ".gitignore").write_text(REPORTS_GITIGNORE)
    reports = root / "reports"
    reports.mkdir(exist_ok=True)
    return reports


def test_withheld_full_report_resolves_only_directly_inside_reports(monkeypatch, tmp_path):
    run_comparison = _load("run_comparison")
    monkeypatch.setattr(run_comparison, "REPO_ROOT", tmp_path)
    reports = _private_repo(tmp_path, monkeypatch)
    config = {"population": "enhanced-frs"}

    target = run_comparison._refuse_public_record_destinations(config, reports / "probe.json")
    assert target == reports.resolve() / "probe.json"

    public = tmp_path / "dashboard" / "public" / "data"
    public.mkdir(parents=True)
    # A symlink inside reports/ that points at public data does not count.
    (reports / "link.json").symlink_to(public / "probe.json")
    for output in (
        public / "probe.json",
        reports / "nested" / "probe.json",
        reports / "probe.txt",
        reports / "link.json",
        tmp_path / "comparisons" / "probe.json",
    ):
        with pytest.raises(SystemExit, match="git-ignored"):
            run_comparison._refuse_public_record_destinations(config, output)
    with_record = {**config, "artifacts": {"canonical_record": "comparisons/records/p.json"}}
    with pytest.raises(SystemExit, match="canonical_record is not allowed"):
        run_comparison._refuse_public_record_destinations(with_record, reports / "probe.json")


def test_withheld_full_report_refuses_links_and_tracked_or_unignored_files(
    monkeypatch, tmp_path
):
    """The round-2 review's destinations: os.replace writes the entry as named."""
    run_comparison = _load("run_comparison")
    config = {"population": "enhanced-frs"}
    root = tmp_path / "repo"
    reports = _private_repo(root, monkeypatch)
    monkeypatch.setattr(run_comparison, "REPO_ROOT", root)
    public = root / "dashboard" / "public" / "data"
    public.mkdir(parents=True)

    # A public output symlink that points into reports/.
    (public / "probe.json").symlink_to(reports / "target.json")
    with pytest.raises(SystemExit, match="not directly inside"):
        run_comparison._refuse_public_record_destinations(config, public / "probe.json")
    # A file git tracks under reports/ (force-added, as several are).
    (reports / "tracked.json").write_text("{}\n")
    subprocess.run(
        ["git", "-C", str(root), "add", "-f", "reports/tracked.json"],
        check=True,
        capture_output=True,
    )
    with pytest.raises(SystemExit, match="tracked by git"):
        run_comparison._refuse_public_record_destinations(config, reports / "tracked.json")
    # A path the repository's ignore rules re-include.
    (root / ".gitignore").write_text(REPORTS_GITIGNORE + "!reports/kept.json\n")
    with pytest.raises(SystemExit, match="not ignored by git"):
        run_comparison._refuse_public_record_destinations(config, reports / "kept.json")
    # A directory link that resolves to the real reports/ is written there.
    (root / "via").symlink_to(reports, target_is_directory=True)
    target = run_comparison._refuse_public_record_destinations(config, root / "via" / "probe.json")
    assert target == reports.resolve() / "probe.json"

    # reports/ itself a symlink into public data.
    linked_root = tmp_path / "linked"
    _private_repo(linked_root, monkeypatch).rmdir()
    linked_public = linked_root / "dashboard" / "public" / "data"
    linked_public.mkdir(parents=True)
    (linked_root / "reports").symlink_to(linked_public, target_is_directory=True)
    monkeypatch.setattr(run_comparison, "REPO_ROOT", linked_root)
    with pytest.raises(SystemExit, match="not a real directory"):
        run_comparison._refuse_public_record_destinations(
            config, linked_root / "reports" / "probe.json"
        )

    # Outside a git work tree nothing can be shown untracked and ignored.
    bare_root = tmp_path / "no-git"
    (bare_root / "reports").mkdir(parents=True)
    monkeypatch.setattr(run_comparison, "REPO_ROOT", bare_root)
    with pytest.raises(SystemExit, match="git cannot confirm"):
        run_comparison._refuse_public_record_destinations(
            config, bare_root / "reports" / "probe.json"
        )


def _probe_run(monkeypatch, run_comparison, config, report):
    """Stub everything around the runner, which stages ``report``."""
    monkeypatch.setattr(run_comparison, "_load_comparison", lambda _name: config)
    monkeypatch.setattr(run_comparison, "_verify_declared_pins", lambda _config: None)
    monkeypatch.setattr(run_comparison, "_build_run_provenance", lambda *_args: {})
    monkeypatch.setattr(run_comparison, "_guard_unclean_rulespec_trees", lambda *_args: None)
    monkeypatch.setattr(run_comparison, "_stamp_report_provenance", lambda *_a, **_k: None)

    def runner(_runner_config, staging):
        if report is None:
            pytest.fail("the runner must not start for a refused destination")
        staging.write_text(json.dumps(report))

    monkeypatch.setitem(run_comparison.RUNNERS, config["runner"]["type"], runner)


def test_withheld_config_refuses_a_public_output_dir_before_running(monkeypatch, tmp_path):
    run_comparison = _load("run_comparison")
    config = {
        "name": "probe-efrs",
        "runner": {"type": "axiom-encode-uk-efrs-compare", "parameters": {"sample_size": 0}},
        "artifacts": {"report_basename": "probe-efrs"},
    }
    _probe_run(monkeypatch, run_comparison, config, None)
    public = tmp_path / "dashboard" / "public" / "data"
    monkeypatch.setattr(
        sys, "argv", ["run_comparison.py", "probe-efrs", "--output-dir", str(public)]
    )

    with pytest.raises(SystemExit, match="git-ignored"):
        run_comparison.main()

    # Refused before the output directory or a staging file was created.
    assert not public.exists()


def test_report_marked_run_refuses_a_public_output_dir(monkeypatch, tmp_path):
    run_comparison = _load("run_comparison")
    # The config names no FRS population; only the staged report marks it.
    config = {
        "name": "probe",
        "runner": {"type": "probe-runner", "parameters": {"sample_size": 0}},
        "artifacts": {"report_basename": "probe"},
    }
    _probe_run(monkeypatch, run_comparison, config, _efrs_report())
    public = tmp_path / "dashboard" / "public" / "data"
    monkeypatch.setattr(sys, "argv", ["run_comparison.py", "probe", "--output-dir", str(public)])

    with pytest.raises(SystemExit, match="git-ignored"):
        run_comparison.main()

    # Nothing published there, and the staging file is gone.
    assert list(public.iterdir()) == []


def test_report_marked_run_never_stages_in_a_custom_public_output_dir(monkeypatch, tmp_path):
    """Classified withheld only after execution: the public dir stays empty throughout."""
    run_comparison = _load("run_comparison")
    root = tmp_path / "repo"
    _private_repo(root, monkeypatch)
    monkeypatch.setattr(run_comparison, "REPO_ROOT", root)
    config = {
        "name": "probe",
        "runner": {"type": "probe-runner", "parameters": {"sample_size": 0}},
        "artifacts": {"report_basename": "probe"},
    }
    _probe_run(monkeypatch, run_comparison, config, None)
    public = root / "dashboard" / "public" / "data"
    seen = {}

    def runner(_runner_config, staging):
        # The runner writes its report somewhere private, not into public/.
        assert list(public.iterdir()) == []
        assert public not in staging.parents and root not in staging.parents
        seen["staging"] = staging
        staging.write_text(json.dumps(_efrs_report()))

    def stamp(staging, *_args, **_kwargs):
        assert list(public.iterdir()) == []
        assert staging == seen["staging"]

    monkeypatch.setitem(run_comparison.RUNNERS, "probe-runner", runner)
    monkeypatch.setattr(run_comparison, "_stamp_report_provenance", stamp)
    monkeypatch.setattr(sys, "argv", ["run_comparison.py", "probe", "--output-dir", str(public)])

    with pytest.raises(SystemExit, match="git-ignored"):
        run_comparison.main()

    assert list(public.iterdir()) == []
    assert not seen["staging"].exists() and not seen["staging"].parent.exists()


def test_report_marked_run_writes_only_its_private_full_report(monkeypatch, tmp_path):
    run_comparison = _load("run_comparison")
    root = tmp_path / "repo"
    reports = _private_repo(root, monkeypatch)
    monkeypatch.setattr(run_comparison, "REPO_ROOT", root)
    config = {
        "name": "probe",
        "runner": {"type": "probe-runner", "parameters": {"sample_size": 0}},
        "artifacts": {"report_basename": "probe"},
    }
    _probe_run(monkeypatch, run_comparison, config, _efrs_report())
    # Through a directory link that resolves to reports/: written there.
    (root / "via").symlink_to(reports, target_is_directory=True)
    monkeypatch.setattr(
        sys, "argv", ["run_comparison.py", "probe", "--output-dir", str(root / "via")]
    )

    assert run_comparison.main() == 0

    [written] = reports.glob("probe-0-*.json")
    assert json.loads(written.read_text())["population"] == "enhanced-frs"
    # Nothing git would publish: the report and its lock are ignored.
    status = subprocess.run(
        ["git", "-C", str(root), "status", "--porcelain", "--untracked-files=all"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert sorted(status.splitlines()) == ["?? .gitignore", "?? via"]


def test_withheld_config_refuses_a_symlinked_reports_dir_before_running(monkeypatch, tmp_path):
    run_comparison = _load("run_comparison")
    root = tmp_path / "repo"
    _private_repo(root, monkeypatch).rmdir()
    public = root / "dashboard" / "public" / "data"
    public.mkdir(parents=True)
    (root / "reports").symlink_to(public, target_is_directory=True)
    monkeypatch.setattr(run_comparison, "REPO_ROOT", root)
    config = {
        "name": "probe-efrs",
        "runner": {"type": "axiom-encode-uk-efrs-compare", "parameters": {"sample_size": 0}},
        "artifacts": {"report_basename": "probe-efrs"},
    }
    _probe_run(monkeypatch, run_comparison, config, None)
    monkeypatch.setattr(
        sys, "argv", ["run_comparison.py", "probe-efrs", "--output-dir", str(root / "reports")]
    )

    with pytest.raises(SystemExit, match="not a real directory"):
        run_comparison.main()

    assert list(public.iterdir()) == []


def test_report_marked_run_refuses_a_canonical_record(monkeypatch, tmp_path):
    run_comparison = _load("run_comparison")
    monkeypatch.setattr(run_comparison, "REPO_ROOT", tmp_path)
    config = {
        "name": "probe",
        "runner": {"type": "probe-runner", "parameters": {"sample_size": 0}},
        "artifacts": {
            "report_basename": "probe",
            "canonical_record": "comparisons/records/probe.json",
        },
    }
    _probe_run(monkeypatch, run_comparison, config, _efrs_report())
    reports = tmp_path / "reports"
    monkeypatch.setattr(sys, "argv", ["run_comparison.py", "probe", "--output-dir", str(reports)])

    with pytest.raises(SystemExit, match="canonical_record is not allowed"):
        run_comparison.main()

    assert not (tmp_path / "comparisons").exists()
    assert list(reports.glob("*.json")) == []


def test_ecps_run_still_publishes_to_a_custom_output_dir(monkeypatch, tmp_path):
    run_comparison = _load("run_comparison")
    config = {
        "name": "probe-ecps",
        "runner": {"type": "probe-runner", "parameters": {"sample_size": 0}},
        "artifacts": {"report_basename": "probe-ecps"},
    }
    _probe_run(monkeypatch, run_comparison, config, _ecps_report())
    elsewhere = tmp_path / "elsewhere"
    monkeypatch.setattr(
        sys, "argv", ["run_comparison.py", "probe-ecps", "--output-dir", str(elsewhere)]
    )

    assert run_comparison.main() == 0

    [published] = list(elsewhere.glob("probe-ecps-0-*.json"))
    assert json.loads(published.read_text())["population"] == "enhanced-cps"


def _dashboard_config(**marks) -> dict:
    return {
        "name": "probe",
        "runner": {"type": "probe-runner", "parameters": {"sample_size": 0}},
        "artifacts": {"report_basename": "probe"},
        "dashboard": {"suite": "probe", "filename": "probe.json"},
        **marks,
    }


def _dashboard_run(monkeypatch, tmp_path, run_comparison, config, report):
    """A run whose full report goes to the ignored reports/ directory.

    That is the default destination, where nothing but the dashboard copy is
    public. Returns the dashboard data directory and reports/.
    """
    monkeypatch.setattr(run_comparison, "REPO_ROOT", tmp_path)
    data = tmp_path / "data"
    monkeypatch.setattr(run_comparison, "DASHBOARD_DATA_DIR", data)
    monkeypatch.setattr(run_comparison, "_merge_dispositions", lambda merged: merged)
    _probe_run(monkeypatch, run_comparison, config, report)
    reports = _private_repo(tmp_path, monkeypatch)
    monkeypatch.setattr(
        sys, "argv", ["run_comparison.py", config["name"], "--output-dir", str(reports)]
    )
    return data, reports


@pytest.mark.parametrize(
    "marks",
    [
        pytest.param({"name": "probe-ukfrs2023"}, id="name"),
        pytest.param({"population": "enhanced-frs"}, id="population"),
        pytest.param({"artifacts": {"report_basename": "probe-frs2023"}}, id="basename"),
        pytest.param(
            {"dashboard": {"suite": "uk-efrs-probe", "filename": "probe.json"}},
            id="dashboard-suite",
        ),
        pytest.param(
            {"dashboard": {"suite": "probe", "filename": "probe-efrs.json"}},
            id="dashboard-filename",
        ),
    ],
)
def test_withheld_config_writes_no_dashboard_copy_of_an_unlabelled_report(
    monkeypatch, tmp_path, capsys, marks
):
    run_comparison = _load("run_comparison")
    config = _dashboard_config(**marks)
    assert config_withholds_records(config)
    # The staged report, and so its adaptation, carries no FRS label and no
    # uk-efrs- case id: only the config marks the population.
    data, reports = _dashboard_run(
        monkeypatch, tmp_path, run_comparison, config, _ecps_report("probe")
    )

    assert run_comparison.main() == 0

    # No dashboard copy, case chunks or manifest entry; the full report
    # stays in the ignored reports/ directory.
    assert not data.exists()
    assert len(list(reports.glob("*.json"))) == 1
    assert "Withheld dashboard copy" in capsys.readouterr().out


def test_report_marked_run_writes_no_dashboard_copy_of_an_unlabelled_adaptation(
    monkeypatch, tmp_path
):
    run_comparison = _load("run_comparison")
    config = _dashboard_config()
    assert not config_withholds_records(config)
    data, reports = _dashboard_run(
        monkeypatch, tmp_path, run_comparison, config, _efrs_report()
    )
    # An adapter whose output drops every marker the staged report carried.
    monkeypatch.setattr(
        run_comparison, "_adapt_raw_to_v2", lambda *_args, **_kwargs: _ecps_report("probe")
    )

    assert run_comparison.main() == 0

    assert not data.exists()
    assert len(list(reports.glob("*.json"))) == 1


def test_published_run_still_writes_its_dashboard_copy(monkeypatch, tmp_path):
    run_comparison = _load("run_comparison")
    config = _dashboard_config(
        name="probe-ecps", dashboard={"suite": "probe-ecps", "filename": "probe-ecps.json"}
    )
    data, _reports = _dashboard_run(
        monkeypatch, tmp_path, run_comparison, config, _ecps_report()
    )

    assert run_comparison.main() == 0

    stored = json.loads((data / "probe-ecps.json").read_text())
    assert [row["case_id"] for row in stored["mismatches"]] == ["ecps-1"]


@pytest.mark.parametrize(
    ("filename", "dashboard_config"),
    [
        ("probe-efrs.json", None),
        ("probe.json", {"suite": "uk-efrs-probe"}),
    ],
)
def test_dashboard_writer_withholds_by_its_own_names(
    monkeypatch, tmp_path, filename, dashboard_config
):
    run_comparison = _load("run_comparison")
    data = tmp_path / "data"
    monkeypatch.setattr(run_comparison, "DASHBOARD_DATA_DIR", data)

    run_comparison._write_dashboard_report(
        _ecps_report("probe"), filename, dashboard_config=dashboard_config
    )

    assert not data.exists()


def test_republish_refuses_a_withheld_config_before_reading(monkeypatch, tmp_path):
    run_comparison = _load("run_comparison")
    monkeypatch.setattr(run_comparison, "REPO_ROOT", tmp_path)
    config = {"name": "probe-efrs", "runner": {"type": "axiom-encode-uk-efrs-compare"}}

    with pytest.raises(SystemExit, match="no dashboard copy to republish"):
        run_comparison._republish_from_report(
            config, tmp_path / "reports" / "absent.json", summary=False
        )

    assert not (tmp_path / "reports").exists()


def test_republish_refuses_a_report_that_marks_a_withheld_population(monkeypatch, tmp_path):
    run_comparison = _load("run_comparison")
    monkeypatch.setattr(run_comparison, "REPO_ROOT", tmp_path)
    data = tmp_path / "data"
    monkeypatch.setattr(run_comparison, "DASHBOARD_DATA_DIR", data)
    reports = tmp_path / "reports"
    reports.mkdir()
    report = _efrs_report()
    report["provenance"] = {"generated_by": "scripts/run_comparison.py::probe"}
    source = reports / "probe-0-2026-01-01.json"
    source.write_text(json.dumps(report))
    config = {
        "name": "probe",
        "runner": {"type": "probe-runner"},
        "dashboard": {"filename": "probe.json"},
    }

    with pytest.raises(SystemExit, match="no dashboard copy to republish"):
        run_comparison._republish_from_report(config, source, summary=False)

    assert not data.exists()


def _republish_probe(directory: Path) -> tuple[Path, dict]:
    """A published-looking stamped report, and a neutral config to republish it."""
    report = _ecps_report("probe")
    report["provenance"] = {"generated_by": "scripts/run_comparison.py::probe"}
    source = directory / "probe-0-2026-01-01.json"
    source.write_text(json.dumps(report))
    config = {
        "name": "probe",
        "runner": {"type": "probe-runner"},
        "dashboard": {"filename": "probe.json"},
    }
    return source, config


def test_republish_refuses_a_symlinked_reports_dir_before_locking(monkeypatch, tmp_path):
    run_comparison = _load("run_comparison")
    monkeypatch.setattr(run_comparison, "REPO_ROOT", tmp_path)
    public = tmp_path / "dashboard" / "public" / "data"
    public.mkdir(parents=True)
    monkeypatch.setattr(run_comparison, "DASHBOARD_DATA_DIR", public)
    (tmp_path / "reports").symlink_to(public, target_is_directory=True)
    source, config = _republish_probe(tmp_path / "reports")

    with pytest.raises(SystemExit, match="not a real directory"):
        run_comparison._republish_from_report(config, source, summary=False)

    # No publication lock (or anything else) beside the report in public data.
    assert [path.name for path in public.iterdir()] == [source.name]


def test_republish_refuses_a_symlinked_report(monkeypatch, tmp_path):
    run_comparison = _load("run_comparison")
    monkeypatch.setattr(run_comparison, "REPO_ROOT", tmp_path)
    public = tmp_path / "dashboard" / "public" / "data"
    public.mkdir(parents=True)
    monkeypatch.setattr(run_comparison, "DASHBOARD_DATA_DIR", public)
    reports = tmp_path / "reports"
    reports.mkdir()
    target, config = _republish_probe(public)
    link = reports / target.name
    link.symlink_to(target)

    with pytest.raises(SystemExit, match="is a symlink"):
        run_comparison._republish_from_report(config, link, summary=False)

    assert [path.name for path in public.iterdir()] == [target.name]
    assert [path.name for path in reports.iterdir()] == [link.name]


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
    assert module.withholds_records(config, None, suite="probe-ecps") is False


def test_emitter_withholds_a_suite_its_own_name_marks(tmp_path):
    module = _emitter(tmp_path)
    config = {"basename": "x", "withheld": False}
    assert module.withholds_records(config, None, suite="probe-ukfrs2023") is True
    assert module.emit_suite("probe-efrs", config).startswith("withhold probe-efrs")
    assert not module.OUT_ROOT.exists()


def _case_dir(module, suite: str) -> None:
    corpus = module.OUT_ROOT / suite
    corpus.mkdir(parents=True)
    (corpus / "chunk-0.json").write_text("[]")


def _check(module, monkeypatch, capsys, *suites: str) -> tuple[int, str]:
    monkeypatch.setattr(sys, "argv", ["emit_case_artifacts.py", "--check", *suites])
    code = module.main()
    return code, capsys.readouterr().err


def test_default_check_fails_on_an_orphaned_case_directory(tmp_path, monkeypatch, capsys):
    module = _emitter(tmp_path)
    _case_dir(module, "orphan-probe")

    code, err = _check(module, monkeypatch, capsys)

    assert code == 1
    assert "orphan-probe: orphaned case artifacts" in err


def test_default_check_fails_on_an_unknown_withheld_case_directory(
    tmp_path, monkeypatch, capsys
):
    module = _emitter(tmp_path)
    _case_dir(module, "probe-ukfrs2023")

    code, err = _check(module, monkeypatch, capsys)

    assert code == 1
    assert "probe-ukfrs2023: case artifacts are committed for a population" in err


def test_named_check_ignores_unrelated_directories(tmp_path, monkeypatch, capsys):
    """CI names its corpora; an unrelated directory must not fail that check."""
    module = _emitter(tmp_path)
    _case_dir(module, "orphan-probe")

    # A registered withheld suite with no committed artifacts passes.
    code, err = _check(module, monkeypatch, capsys, EFRS_SUITE)

    assert code == 0, err
    assert "orphan-probe" not in err


def test_named_check_fails_on_its_own_orphaned_directory(tmp_path, monkeypatch, capsys):
    module = _emitter(tmp_path)
    _case_dir(module, "orphan-probe")

    code, err = _check(module, monkeypatch, capsys, "orphan-probe", "absent-probe")

    assert code == 1
    assert "orphan-probe: orphaned case artifacts" in err
    assert "orphan-probe: unknown suite" not in err
    assert "absent-probe: unknown suite" in err


def test_named_check_fails_on_a_withheld_suites_committed_directory(
    tmp_path, monkeypatch, capsys
):
    module = _emitter(tmp_path)
    _case_dir(module, EFRS_SUITE)

    code, err = _check(module, monkeypatch, capsys, EFRS_SUITE)

    assert code == 1
    assert f"{EFRS_SUITE}: case artifacts are committed for a population" in err


def test_no_committed_case_directory_is_orphaned():
    module = _load("emit_case_artifacts")
    directories = module.case_directories()
    assert directories, "expected committed case directories"
    assert module.orphan_problems(directories, module.dashboard_suites()) == []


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
    # Per-record errors are rows too: emptied, with their aggregate count kept.
    assert efrs["errors"] == []
    assert efrs["error_count"] == 1
    assert efrs["summary"]["error_count"] == 1


@pytest.mark.parametrize(
    ("name", "suite"),
    [
        pytest.param("axiom-policyengine-probe-efrs.json", "probe", id="file-name"),
        pytest.param("probe.json", "uk-efrs-probe", id="suite"),
    ],
)
def test_overview_withholds_a_report_marked_only_by_its_name(monkeypatch, tmp_path, name, suite):
    """An FRS-named report with no population metadata gets no error rows."""
    module = _load("generate_dashboard_overview")
    data = tmp_path / "data"
    data.mkdir()
    report = {
        "suite": suite,
        "case_count": 1,
        "errors": [{"engine": "axiom", "case_id": "1", "error": "probe failure"}],
        "mismatches": [_row("1")],
        "summary": {"error_count": 1, "mismatch_count": 1},
    }
    assert not report_withholds_records(report)
    (data / "manifest.json").write_text(json.dumps({"reports": [name]}))
    (data / name).write_text(json.dumps(report))
    monkeypatch.setattr(module, "DATA", data)

    [entry] = module.build()["reports"]

    assert entry["errors"] == [] and entry["mismatches"] == []
    assert entry["error_count"] == 1
    assert entry["record_level_rows_withheld"] is True
    assert entry["file"] == name


def test_overview_entry_for_a_withheld_report_keeps_only_listed_fields():
    module = _load("generate_dashboard_overview")
    case_id = f"{WITHHELD_CASE_ID_PREFIX}person_1"
    report = _efrs_report()
    # Fields no allowlist names, each carrying a case id.
    report["error"] = f"{case_id} failed"
    report["output_bindings"] = [{"case_id": case_id}]
    report["new_writer_field"] = {"case_id": case_id}
    report["summary"]["unlisted_examples"] = [case_id]
    report["summary"]["dispositioned"] = {
        "counts": {"explained": 1},
        "explained_rate": 1.0,
        "expired_entries": [f"{case_id}*"],
        "orphaned_entries": [f"{case_id}*"],
        "source_report": {"path": "reports/probe.json", "sha256": "0" * 64},
    }

    entry = module.withheld_entry(report)

    row_keys = {"mismatches", "observed_outputs", "errors"}
    extra = {"record_level_rows_withheld", "error_count"}
    assert set(entry) <= module.WITHHELD_ENTRY_FIELDS | row_keys | extra
    assert set(entry["summary"]) <= module.WITHHELD_SUMMARY_FIELDS
    assert set(entry["summary"]["dispositioned"]) == {"counts", "explained_rate"}
    assert "cases" not in entry
    assert all(entry[key] == [] for key in row_keys)
    assert entry["record_level_rows_withheld"] is True
    assert entry["error_count"] == 1
    assert entry["aggregates"] == report["aggregates"]
    assert entry["population"] == "enhanced-frs"
    assert WITHHELD_CASE_ID_PREFIX not in json.dumps(entry)


def test_overview_entry_for_a_row_free_withheld_report_adds_nothing():
    module = _load("generate_dashboard_overview")
    report = {
        "suite": "probe-efrs",
        "population": "enhanced-frs",
        "cases": [],
        "mismatches": [],
        "errors": [],
        "summary": {"error_count": 0, "mismatch_count": 0},
    }

    entry = module.withheld_entry(report)

    assert entry == {
        "suite": "probe-efrs",
        "population": "enhanced-frs",
        "mismatches": [],
        "errors": [],
        "summary": {"error_count": 0, "mismatch_count": 0},
    }


def test_overview_entry_for_a_published_report_is_unchanged(monkeypatch, tmp_path):
    module = _load("generate_dashboard_overview")
    data = tmp_path / "data"
    data.mkdir()
    report = _ecps_report()
    report["cases"] = [{"case_id": "ecps-1"}]
    report["errors"] = [{"case_id": "ecps-2", "error": "probe"}]
    report["unlisted_field"] = {"kept": True}
    (data / "manifest.json").write_text(json.dumps({"reports": ["ecps.json"]}))
    (data / "ecps.json").write_text(json.dumps(report))
    monkeypatch.setattr(module, "DATA", data)

    [entry] = module.build()["reports"]

    expected = {key: value for key, value in report.items() if key != "cases"}
    assert entry == {**expected, "file": "ecps.json"}


def test_committed_overview_bundles_withheld_reports_from_the_allowlist():
    """The committed bundle's withheld entries are exactly what the build gives."""
    module = _load("generate_dashboard_overview")
    data = REPO / "dashboard" / "public" / "data"
    overview = json.loads((data / "overview.json").read_text())
    checked = 0
    for entry in overview["reports"]:
        report = json.loads((data / entry["file"]).read_text())
        if named_report_withholds_records(report, entry["file"]):
            assert entry == {**module.withheld_entry(report), "file": entry["file"]}
            checked += 1
    assert checked == 1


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


def _discover(
    tmp_path: Path, only: str, *, withheld_ci: str | None = "manual"
) -> subprocess.CompletedProcess:
    rule = tmp_path / "axiom_oracles" / "comparison" / "record_level.py"
    rule.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(REPO / "axiom_oracles" / "comparison" / "record_level.py", rule)
    comparisons = tmp_path / "comparisons"
    comparisons.mkdir(exist_ok=True)
    _write_config(comparisons, "probe-efrs", ci=withheld_ci)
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


WITHHELD_DISPATCH = (
    "runs over a population whose individual records stay out of public data"
)


def test_weekly_matrix_refuses_to_dispatch_a_withheld_suite_by_name(tmp_path):
    result = _discover(tmp_path, "probe-efrs")
    assert result.returncode != 0
    assert f"probe-efrs {WITHHELD_DISPATCH}" in result.stderr
    assert "record_level.py" in result.stderr
    assert "declares ci" not in result.stderr


def test_weekly_matrix_states_the_policy_even_when_ci_manual_is_declared(tmp_path):
    """The committed eFRS configs also declare ci: manual; policy wins."""
    comparisons = tmp_path / "comparisons"
    comparisons.mkdir()
    _write_config(comparisons, "probe-efrs-manual", ci="manual")

    result = _discover(tmp_path, "probe-efrs-manual")

    assert result.returncode != 0
    assert f"probe-efrs-manual {WITHHELD_DISPATCH}" in result.stderr
    assert "declares ci" not in result.stderr


def test_weekly_matrix_still_names_ci_routing_for_a_published_suite(tmp_path):
    comparisons = tmp_path / "comparisons"
    comparisons.mkdir()
    for name, route in (("probe-ecps-manual", "manual"), ("probe-ecps-lane", "snap-qc")):
        (comparisons / f"{name}.yaml").write_text(
            yaml.safe_dump(
                {
                    "name": name,
                    "runner": {"type": "axiom-encode-tax-ecps-compare"},
                    "ci": route,
                }
            )
        )

    manual = _discover(tmp_path, "probe-ecps-manual")
    lane = _discover(tmp_path, "probe-ecps-lane")

    assert manual.returncode != 0
    assert "probe-ecps-manual declares ci: manual" in manual.stderr
    assert WITHHELD_DISPATCH not in manual.stderr
    assert lane.returncode != 0
    assert "declares ci: snap-qc" in lane.stderr
    assert "snap-qc lane workflow" in lane.stderr


# --- The weekly CI report artifact -----------------------------------------------

ARTIFACT_CHECK = REPO / "scripts" / "check_record_level_artifacts.py"


def _artifact_reports(reports: Path) -> dict[str, Path]:
    """One leg's upload set: withheld by content, by file name, unreadable, and
    a published ECPS-like report; plus another leg's file outside the set."""
    reports.mkdir()
    neutral = {
        "suite": "probe-leg",
        "summary": {"mismatch_count": 1},
        "mismatches": [_row("1")],
    }
    files = {
        "content": ("axiom-policyengine-probe-leg.json", {**_efrs_report(), "suite": "probe-leg"}),
        "filename": ("axiom-probe-leg-ukfrs2023.json", neutral),
        "unreadable": (".axiom-probe-leg-partial.json", None),
        "ecps": ("axiom-probe-leg-ecps.json", _ecps_report("probe-leg")),
        "other_leg": ("axiom-probe-other-efrs.json", _efrs_report()),
    }
    paths = {}
    for key, (name, report) in files.items():
        path = reports / name
        path.write_text("{not json" if report is None else json.dumps(report, indent=2))
        paths[key] = path
    return paths


def _artifact_check(tmp_path: Path) -> subprocess.CompletedProcess:
    # -I -S: no site-packages, as on the runner, which has not installed the
    # package; the script and the rule it loads by path need only the stdlib.
    return subprocess.run(
        [sys.executable, "-I", "-S", str(ARTIFACT_CHECK), "reports", "*probe-leg*.json"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )


def test_artifact_check_deletes_withheld_reports_and_fails_the_leg(tmp_path):
    paths = _artifact_reports(tmp_path / "reports")
    kept = {key: paths[key].read_bytes() for key in ("ecps", "other_leg")}

    result = _artifact_check(tmp_path)

    assert result.returncode == 1, result.stdout + result.stderr
    errors = [line for line in result.stdout.splitlines() if line.startswith("::error")]
    assert len(errors) == 3
    for key in ("content", "filename", "unreadable"):
        assert not paths[key].exists(), key
        assert any(paths[key].name in line for line in errors), key
    assert all("axiom_oracles/comparison/record_level.py" in line for line in errors)
    assert "3 file(s) withheld" in result.stdout
    # Nothing a withheld file held reaches the log.
    assert WITHHELD_CASE_ID_PREFIX not in result.stdout + result.stderr
    # The published report stays in the upload set, and a file outside the
    # leg's pattern is not the step's to touch.
    assert {key: paths[key].read_bytes() for key in kept} == kept


def test_artifact_check_passes_a_published_leg(tmp_path):
    paths = _artifact_reports(tmp_path / "reports")
    for key in ("content", "filename", "unreadable"):
        paths[key].unlink()

    result = _artifact_check(tmp_path)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "::error" not in result.stdout
    assert "0 file(s) withheld" in result.stdout
    assert paths["ecps"].exists()


def test_artifact_check_withholds_a_file_it_cannot_parse_and_checks_the_rest(tmp_path):
    """Deep nesting makes json.loads raise RecursionError, not ValueError; the
    check must withhold that file and still reach a withheld report after it."""
    reports = tmp_path / "reports"
    reports.mkdir()
    deep = reports / "axiom-a-probe-leg-deep.json"  # sorts before the report
    deep.write_text("[" * 100_000 + "]" * 100_000)
    efrs = reports / "axiom-policyengine-probe-leg.json"
    efrs.write_text(json.dumps({**_efrs_report(), "suite": "probe-leg"}))
    published = reports / "axiom-probe-leg-ecps.json"
    published.write_text(json.dumps(_ecps_report("probe-leg")))
    assert sorted(path.name for path in reports.iterdir())[:2] == [deep.name, efrs.name]

    result = _artifact_check(tmp_path)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "Traceback" not in result.stderr
    assert not deep.exists()
    assert not efrs.exists()
    assert published.exists()
    assert "2 file(s) withheld" in result.stdout
    assert WITHHELD_CASE_ID_PREFIX not in result.stdout + result.stderr


def test_artifact_check_withholds_matching_directories_and_symlinks(tmp_path):
    """upload-artifact takes every file below a matched directory and follows
    links, so a matching directory or link is withheld whole; only the link
    itself is removed, never what it points at."""
    reports = tmp_path / "reports"
    reports.mkdir()
    efrs = json.dumps({**_efrs_report(), "suite": "probe-leg"})
    folder = reports / "axiom-probe-leg-dir.json"
    folder.mkdir()
    (folder / "inner.json").write_text(efrs)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "inner.json").write_text(efrs)
    (outside / "published.json").write_text(json.dumps(_ecps_report("probe-leg")))
    dir_link = reports / "axiom-probe-leg-dir-link.json"
    dir_link.symlink_to(outside, target_is_directory=True)
    file_link = reports / "axiom-probe-leg-file-link.json"
    file_link.symlink_to(outside / "published.json")
    published = reports / "axiom-probe-leg-ecps.json"
    published.write_text(json.dumps(_ecps_report("probe-leg")))
    before = {path.name: path.read_bytes() for path in outside.iterdir()}

    result = _artifact_check(tmp_path)

    assert result.returncode == 1, result.stdout + result.stderr
    errors = [line for line in result.stdout.splitlines() if line.startswith("::error")]
    assert len(errors) == 3
    for path in (folder, dir_link, file_link):
        assert not os.path.lexists(path), path.name
        assert any(path.name in line for line in errors), path.name
    assert "3 file(s) withheld" in result.stdout
    assert WITHHELD_CASE_ID_PREFIX not in result.stdout + result.stderr
    # The links' targets outside reports/ are untouched; the published file stays.
    assert {path.name: path.read_bytes() for path in outside.iterdir()} == before
    assert published.exists()


@pytest.mark.parametrize("error", [RecursionError, MemoryError, TypeError])
def test_artifact_check_withholds_a_file_the_rule_fails_on(tmp_path, monkeypatch, error):
    module = _load("check_record_level_artifacts")

    def fail(*_args):
        raise error(f"synthetic {WITHHELD_CASE_ID_PREFIX}person_1")

    rule = module._load_rule()
    monkeypatch.setattr(rule, "named_report_withholds_records", fail)
    monkeypatch.setattr(rule, "case_row_withholds_records", fail)
    monkeypatch.setattr(module, "_load_rule", lambda: rule)
    reports = tmp_path / "reports"
    reports.mkdir()
    report = reports / "axiom-probe-leg.json"
    report.write_text(json.dumps({"suite": "probe-leg", "mismatches": []}))
    rows = reports / "axiom-probe-leg-cases.json"
    rows.write_text(json.dumps([{"case_id": "probe-1"}]))

    withheld = module.check(reports, "*probe-leg*.json")

    assert sorted(path.name for path, _ in withheld) == sorted([report.name, rows.name])
    assert not report.exists() and not rows.exists()
    # The reason never quotes the error, which could quote the file.
    assert all(WITHHELD_CASE_ID_PREFIX not in reason for _, reason in withheld)


def test_artifact_check_runs_on_the_upload_set_just_before_the_upload():
    workflow = yaml.safe_load((REPO / ".github/workflows/comparisons.yml").read_text())
    steps = workflow["jobs"]["compare"]["steps"]
    uploads = [
        index
        for index, step in enumerate(steps)
        if str(step.get("uses", "")).startswith("actions/upload-artifact@")
    ]
    assert len(uploads) == 1
    upload = steps[uploads[0]]
    check = steps[uploads[0] - 1]

    assert "check_record_level_artifacts.py" in check.get("run", "")
    # It runs after a failed comparison too. The upload runs only when it
    # succeeded, so a check that withheld a file, crashed, ran out of memory
    # or was killed before it reached every file leaves nothing uploaded.
    assert check.get("if") == "always()"
    assert "continue-on-error" not in check
    step_id = check.get("id")
    assert step_id
    gate = f"steps.{step_id}.outcome == 'success'"
    assert upload.get("if") == f"always() && {gate}"
    assert gate in ARTIFACT_CHECK.read_text()
    assert check.get("working-directory") == "axiom-oracles"
    python, script, directory, pattern = shlex.split(check["run"])
    assert (python, script) == ("python3", "scripts/check_record_level_artifacts.py")
    assert upload["with"]["path"] == f"axiom-oracles/{directory}/{pattern}"


# --- apply_dispositions.py ------------------------------------------------------


def _merge_in_place(tmp_path, monkeypatch, report: dict, *, check: bool):
    """Run the in-place disposition merge over one synthetic dashboard report."""
    module = _load("apply_dispositions")
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    path = data / f"{report['suite']}.json"
    if not path.exists():
        path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(module, "DASHBOARD_DATA_DIR", data)
    problems, _, changed = module._merge_reports(
        {report["suite"]: {"entries": []}}, check=check
    )
    return path, problems, changed


def test_disposition_rewrite_empties_a_withheld_reports_rows(tmp_path, monkeypatch):
    report = {**_efrs_report(), "suite": "probe-efrs"}

    path, problems, changed = _merge_in_place(tmp_path, monkeypatch, report, check=False)

    assert problems == []
    assert changed is True
    text = path.read_text()
    assert WITHHELD_CASE_ID_PREFIX not in text
    written = json.loads(text)
    for key in ("cases", "mismatches", "observed_outputs", "errors"):
        assert written[key] == []
    assert written["record_level_rows_withheld"] is True
    # The merged aggregates stay.
    assert written["summary"]["mismatch_count"] == 1
    assert written["summary"]["dispositioned"]["unexplained_count"] == 1
    assert written["aggregates"] == report["aggregates"]

    # The stripped copy is what the merge produces: a re-check passes.
    _, recheck, rechanged = _merge_in_place(tmp_path, monkeypatch, report, check=True)
    assert recheck == []
    assert rechanged is False


def _matching_entry() -> dict:
    """A disposition entry explaining the synthetic eFRS report's one mismatch."""
    return {
        "id": "probe-entry",
        "concept": "probe:benefit",
        "kind": "amount_difference",
        "case_selector": {"case_id_prefix": WITHHELD_CASE_ID_PREFIX},
        "disposition": "upstream_engine_gap",
        "evidence": {
            "mechanism": "Probe mechanism.",
            "row_arithmetic": [{"expression": "right", "equals": 100}],
        },
    }


def test_disposition_rewrite_of_a_withheld_report_is_idempotent(tmp_path, monkeypatch):
    """A second rewrite keeps the aggregate result the first computed from rows."""
    module = _load("apply_dispositions")
    data = tmp_path / "data"
    data.mkdir()
    report = {**_efrs_report(), "suite": "probe-efrs"}
    path = data / "probe-efrs.json"
    path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(module, "DASHBOARD_DATA_DIR", data)
    dispositions = {"probe-efrs": {"entries": [_matching_entry()]}}

    first_problems, _, first_changed = module._merge_reports(dispositions, check=False)
    first = path.read_bytes()
    second_problems, _, second_changed = module._merge_reports(dispositions, check=False)
    check_problems, _, check_changed = module._merge_reports(dispositions, check=True)

    assert first_problems == [] and first_changed is True
    written = json.loads(first)
    assert written["mismatches"] == [] and written["record_level_rows_withheld"] is True
    assert written["summary"]["dispositioned"]["counts"]
    assert written["summary"]["dispositioned"]["unexplained_count"] == 0
    # The second run is byte-identical, and the check passes.
    assert path.read_bytes() == first
    assert second_problems == [] and second_changed is False
    assert check_problems == [] and check_changed is False


def test_disposition_check_finds_a_zero_row_withheld_report_stale_after_an_edit(
    tmp_path, monkeypatch
):
    """Verifier probe u2: a withheld report that never held rows is not frozen.

    Only a report whose rows a rewrite emptied keeps its committed result; a
    zero-row report is merged again, so a dispositions edit fails --check.
    """
    module = _load("apply_dispositions")
    data = tmp_path / "data"
    data.mkdir()
    report = {
        **_efrs_report(),
        "suite": "probe-efrs",
        **{key: [] for key in RECORD_LEVEL_KEYS},
        "summary": {"comparison_count": 1, "error_count": 0, "match_count": 1, "mismatch_count": 0},
    }
    path = data / "probe-efrs.json"
    path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(module, "DASHBOARD_DATA_DIR", data)
    first = {"probe-efrs": {"entries": [_matching_entry()]}}

    problems, _, changed = module._merge_reports(first, check=False)
    merged = json.loads(path.read_text())

    assert problems == [] and changed is True
    assert isinstance(merged["summary"]["dispositioned"], dict)
    assert "record_level_rows_withheld" not in merged
    # Merging the same dispositions again is clean.
    assert module._merge_reports(first, check=True)[0] == []
    edited = {
        "probe-efrs": {
            "entries": [_matching_entry(), {**_matching_entry(), "id": "probe-entry-2"}]
        }
    }
    check_problems, _, check_changed = module._merge_reports(edited, check=True)
    assert check_changed is False
    assert check_problems == [
        "data/probe-efrs.json is stale: rerun `uv run scripts/apply_dispositions.py`"
    ]
    # --check writes nothing.
    assert json.loads(path.read_text()) == merged


def test_disposition_check_fails_while_a_withheld_report_holds_rows(
    tmp_path, monkeypatch
):
    report = {**_efrs_report(), "suite": "probe-efrs"}

    path, problems, changed = _merge_in_place(tmp_path, monkeypatch, report, check=True)

    assert changed is False
    assert len(problems) == 1
    assert "holds individual records of a population" in problems[0]
    assert "record_level.py" in problems[0]
    # --check writes nothing.
    assert json.loads(path.read_text()) == report


def test_disposition_rewrite_keeps_a_published_reports_rows(tmp_path, monkeypatch):
    report = _ecps_report()

    path, problems, changed = _merge_in_place(tmp_path, monkeypatch, report, check=False)

    assert problems == []
    assert changed is True
    written = json.loads(path.read_text())
    assert [row["case_id"] for row in written["mismatches"]] == ["ecps-1"]
    assert "record_level_rows_withheld" not in written


# --- What the rule's docstrings claim --------------------------------------------


def test_package_rule_matches_dashboard_rule():
    packaged = REPO / "axiom_oracles/comparison/record_level.py"
    dashboard = REPO / "dashboard/scripts/record_level.py"
    assert packaged.read_bytes() == dashboard.read_bytes()


def _rule_doc() -> str:
    import axiom_oracles.comparison.record_level as module

    return module.__doc__ or ""


def test_rule_docstring_names_exactly_the_files_that_apply_the_rule():
    named = set(re.findall(r"``((?:scripts|\.github/workflows)/[\w./-]+)``", _rule_doc()))
    users = subprocess.run(
        ["git", "grep", "-l", "-I", "-P", r"comparison[./]record_level\b", "--", ".",
         ":!tests", ":!axiom_oracles/comparison/record_level.py"],
        cwd=REPO,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
    assert set(users) <= named
    assert {"scripts/oracle_data.py", "scripts/check_record_level_artifacts.py"} <= named


def test_rule_docstring_states_the_scope_of_each_check(tmp_path, monkeypatch):
    """Verifier probes p3x, b2 and C1: each --check covers only its own reports."""
    doc = " ".join(_rule_doc().split())
    assert "fails while committed rows remain" not in doc
    assert "checks the data bytes at the publication boundary" in doc
    apply_text = " ".join((REPO / "scripts" / "apply_dispositions.py").read_text().split())
    backfill_text = " ".join(
        (REPO / "scripts" / "backfill_report_provenance.py").read_text().split()
    )
    assert "tree guard read" in backfill_text
    assert "the tree guard in ``scripts/oracle_data.py`` is the check that reads every report" in (
        apply_text
    )
    # C1: both name the reports apply_dispositions --check skips.
    assert "report strict JSON rejects (behind a byte-order mark, or truncated)" in apply_text
    assert "report without a ``summary`` key" in apply_text
    assert "does not apply the rule to a premerged-slim report" in apply_text
    # What the wording says: a withheld report with rows whose suite has no
    # dispositions YAML is not read by apply_dispositions --check.
    module = _load("apply_dispositions")
    data = tmp_path / "data"
    data.mkdir()
    report = {**_efrs_report(), "suite": "probe-efrs"}
    (data / "probe-efrs.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(module, "DASHBOARD_DATA_DIR", data)
    assert module._merge_reports({}, check=True)[0] == []
    # Nor, with a dispositions YAML, a premerged-slim withheld report with
    # rows, or one without a summary key (verifier probes C1 and C1b).
    dispositions = {"probe-efrs": {"suite": "probe-efrs", "entries": []}}
    slim = {
        **report,
        "summary": {
            **report["summary"],
            "mismatch_count": 2,
            "stored_mismatch_example_count": 1,
            "dispositioned": {"explained_count": 0},
        },
    }
    summaryless = {key: value for key, value in report.items() if key != "summary"}
    for shape in (slim, summaryless):
        (data / "probe-efrs.json").write_text(json.dumps(shape, indent=2, sort_keys=True) + "\n")
        assert module._merge_reports(dispositions, check=True)[0] == []
    assert module._is_premerged_slim_report(slim)
    # Nor a report strict JSON rejects: behind a byte-order mark, or truncated
    # (review probes C1c and C1f).
    serialized = json.dumps(report, indent=2, sort_keys=True) + "\n"
    for content in (b"\xef\xbb\xbf" + serialized.encode(), serialized[: len(serialized) // 2].encode()):
        (data / "probe-efrs.json").write_bytes(content)
        assert module._merge_reports(dispositions, check=True)[0] == []


def test_guard_docstring_names_each_caller():
    source = (REPO / "scripts" / "oracle_data.py").read_text()
    tree = ast.parse(source)
    callers = {
        function.name
        for function in ast.walk(tree)
        if isinstance(function, ast.FunctionDef)
        and function.name != "_guard_withheld_records"
        and any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_guard_withheld_records"
            for node in ast.walk(function)
        )
    }
    guard = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "_guard_withheld_records"
    )
    doc = ast.get_docstring(guard) or ""
    assert callers == {"prepare", "materialize", "publish", "write_snapshot", "main"}
    for caller in (callers - {"main"}) | {"check-tree"}:
        assert f"``{caller}``" in doc, caller
    # It says what it reads, and that the rule's docstring and it agree.
    assert "dashboard/public/data" in doc and "comparisons/affected_map.json" in doc
    for command in ("prepare", "materialize", "publish", "snapshot"):
        assert f"``{command}``" in _rule_doc(), command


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


def test_committed_data_tree_passes_the_publication_guard():
    """oracle_data.py's prepare, materialize and publish guard accepts HEAD."""
    oracle_data = _load("oracle_data")
    assert oracle_data._withheld_record_problems(REPO, "HEAD") == []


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


def test_uk_dataset_fallback_uses_a_bounded_populace_token():
    block = {"country": "gb", "path": "models/nonpopulace/input.h5"}
    assert not report_withholds_records({"dataset_identity": block})
    assert report_withholds_records({"dataset_identity": {**block, "path": "models/populace/input.h5"}})


@pytest.mark.parametrize("destination", ["checkout", "upload"])
def test_runner_refuses_a_staging_root_inside_exposed_data(monkeypatch, tmp_path, destination):
    runner = _load("run_comparison")
    root = tmp_path / "repo"
    _private_repo(root, monkeypatch)
    monkeypatch.setattr(runner, "REPO_ROOT", root)
    output = tmp_path / "reports-to-upload"
    temp = root / "dashboard/public/data" if destination == "checkout" else output
    temp.mkdir(parents=True)
    monkeypatch.setattr(runner.tempfile, "tempdir", str(temp))
    config = {"name": "probe", "runner": {"type": "probe-runner", "parameters": {}},
              "artifacts": {"report_basename": "probe"}}
    _probe_run(monkeypatch, runner, config, None)
    monkeypatch.setattr(sys, "argv", ["run_comparison.py", "probe", "--output-dir", str(output)])

    with pytest.raises(SystemExit, match="staging root overlaps"):
        runner.main()
    assert not list(temp.iterdir())


def test_runner_binds_original_classification_to_the_weekly_artifact(monkeypatch, tmp_path):
    runner = _load("run_comparison")
    reports = _private_repo(tmp_path, monkeypatch)
    monkeypatch.setattr(runner, "REPO_ROOT", tmp_path)
    config = {"name": "probe-leg", "runner": {"type": "probe-runner", "parameters": {}},
              "artifacts": {"report_basename": "probe-leg"}}
    stamp = runner._stamp_report_provenance
    _probe_run(monkeypatch, runner, config, {
        "provenance": {"dataset": {"country": "uk", "source": "local-override"}},
        "mismatches": [{"id": "neutral-1"}],
    })
    monkeypatch.setattr(runner, "_stamp_report_provenance", stamp)
    monkeypatch.setattr(
        sys, "argv", ["run_comparison.py", "probe-leg", "--output-dir", str(reports), "--public-ci"]
    )

    assert runner.main() == 0
    [artifact] = reports.glob("*.json")
    stamped = json.loads(artifact.read_text())
    assert "dataset" not in stamped["provenance"]
    assert stamped.get("record_level_source_withheld") is True
    assert _artifact_check(tmp_path).returncode == 1
    assert not artifact.exists()


def test_weekly_upload_checks_reports_inside_a_list(tmp_path):
    reports = tmp_path / "reports"
    reports.mkdir()
    artifact = reports / "probe-leg.json"
    artifact.write_text(json.dumps([{
        "suite": "probe", "mismatches": [{"id": "neutral-1"}],
        "provenance": {"dataset": {"country": "uk", "source": "local-override"}},
    }]))

    assert _artifact_check(tmp_path).returncode == 1
    assert not artifact.exists()


def test_republish_checks_original_report_name_before_adaptation(monkeypatch, tmp_path):
    runner = _load("run_comparison")
    reports = _private_repo(tmp_path, monkeypatch)
    monkeypatch.setattr(runner, "REPO_ROOT", tmp_path)
    source, config = _republish_probe(reports)
    source = source.rename(source.with_name("probe-efrs.json"))

    def must_not_adapt(*args, **kwargs):
        pytest.fail("withheld report reached adaptation")

    monkeypatch.setattr(runner, "_adapt_raw_to_v2", must_not_adapt)
    with pytest.raises(SystemExit, match="no dashboard copy to republish"):
        runner._republish_from_report(config, source, summary=False)


@pytest.mark.parametrize("ci", [None, "snap-qc-replay"])
def test_weekly_discovery_requires_manual_routing_for_withheld_suites(tmp_path, ci):
    result = _discover(tmp_path, "", withheld_ci=ci)

    assert result.returncode != 0
    assert "must declare ci: manual" in result.stderr
    assert not (tmp_path / "github-output").exists()


def test_public_workflow_runner_refuses_before_running(monkeypatch):
    runner = _load("run_comparison")
    _probe_run(monkeypatch, runner, {
        "name": "probe", "runner": {"type": "probe-runner", "parameters": {}},
        "artifacts": {"report_basename": "probe"}, "ci": "snap-qc-replay", "population": "enhanced-frs",
    }, None)
    monkeypatch.setattr(sys, "argv", ["run_comparison.py", "probe", "--public-ci"])

    with pytest.raises(SystemExit, match="public CI cannot run"):
        runner.main()
