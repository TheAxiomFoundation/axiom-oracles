"""The licensed eFRS comparisons keep record-level outputs local."""

import json

import pytest
import yaml

from scripts import emit_case_artifacts, run_comparison, select_affected_suites


def test_licensed_efrs_comparison_configs_have_no_public_outputs():
    licensed = {}
    for path in sorted(run_comparison.COMPARISONS_DIR.glob("*.yaml")):
        config = yaml.safe_load(path.read_text())
        if not isinstance(config, dict):
            continue
        runner = config.get("runner") or {}
        params = runner.get("parameters") or {}
        if runner.get("type") == "axiom-encode-uk-efrs-compare" or any(
            params.get(key) in ("enhanced-frs", "enhanced_frs_2023_24")
            for key in ("dataset", "population")
        ):
            licensed[path.stem] = config

    assert {"uk-tax-benefits-efrs", "uk-universal-credit-efrs"} <= licensed.keys()
    assert all(config.get("ci") == "manual" for config in licensed.values())
    assert not [
        name for name, config in licensed.items()
        if (config.get("dashboard") or {}).get("filename")
        or (config.get("artifacts") or {}).get("canonical_record")
    ]


@pytest.mark.parametrize(
    ("target", "runner_type", "parameters"),
    [
        ("dashboard", "synthetic-runner", {"population": "enhanced-frs"}),
        ("canonical_record", "axiom-encode-uk-efrs-compare", {}),
        ("output-dir", "synthetic-runner", {"dataset": "enhanced_frs_2023_24"}),
        ("suite", "synthetic-runner", {}),
    ],
    ids=["dashboard", "canonical_record", "output-dir", "suite"],
)
def test_licensed_efrs_comparison_refuses_public_report_targets(
    target, runner_type, parameters, monkeypatch, tmp_path
):
    module = run_comparison
    comparisons = tmp_path / "comparisons"
    comparisons.mkdir()
    dashboard = tmp_path / "dashboard" / "public" / "data"
    reports = tmp_path / "reports"
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(module, "COMPARISONS_DIR", comparisons)
    monkeypatch.setattr(module, "DASHBOARD_DATA_DIR", dashboard)

    name = "uk-tax-benefits-efrs" if target == "suite" else "synthetic-comparison"
    report = {
        "schema_version": "axiom.comparison_report.v2",
        "population": "enhanced-frs",
        "mismatches": [{"case_id": "invented-unit", "left": 17, "right": 38}],
    }

    def fake_runner(_runner, output):
        output.write_text(json.dumps(report))

    monkeypatch.setitem(module.RUNNERS, runner_type, fake_runner)
    monkeypatch.setattr(module, "_build_run_provenance", lambda *_a: {})
    config = {
        "name": name,
        "runner": {"type": runner_type, "parameters": parameters},
        "artifacts": {"report_basename": name},
    }
    output_dir = reports
    if target in ("dashboard", "suite"):
        config["dashboard"] = {"filename": "synthetic.json"}
    elif target == "canonical_record":
        config["artifacts"][target] = "comparisons/synthetic.json"
    else:
        output_dir = dashboard
    (comparisons / f"{name}.yaml").write_text(yaml.safe_dump(config))
    monkeypatch.setattr(
        "sys.argv", ["run_comparison.py", name, "--output-dir", str(output_dir)]
    )

    with pytest.raises(SystemExit, match="licensed eFRS"):
        module.main()

    assert not dashboard.exists()
    assert not reports.exists()
    assert not list(comparisons.glob("*.json"))


@pytest.mark.parametrize("identity", ["suite", "population", "dataset", "native"])
def test_licensed_efrs_report_emits_no_case_files(identity, monkeypatch, tmp_path):
    module = emit_case_artifacts
    reports = tmp_path / "reports"
    reports.mkdir()
    dashboard = tmp_path / "dashboard" / "public" / "data"
    monkeypatch.setattr(module, "REPORTS", reports)
    monkeypatch.setattr(module, "DASHBOARD_DATA", dashboard)
    monkeypatch.setattr(module, "OUT_ROOT", dashboard / "cases")

    basename = "synthetic-uk-benefits"
    suite = "uk-tax-benefits-efrs" if identity == "suite" else "renamed-suite"
    report = {
        "summary": {"mismatch_count": 1},
        "mismatches": [{
            "case_id": "invented-unit",
            "concept": "benefit",
            "left": 17,
            "right": 38,
        }],
    }
    if identity == "population":
        report["population"] = "enhanced-frs"
    elif identity == "dataset":
        report["dataset"] = "enhanced_frs_2023_24"
    elif identity == "native":
        report = {
            "compared_benunits": 1,
            "compared_persons": 0,
            "mismatch_count": 1,
            "mismatches": [{
                "entity_id": "invented-unit",
                "surface": "benefit",
                "axiom": 17,
                "policyengine": 38,
            }],
        }
    (reports / f"{basename}-0-2000-01-01.json").write_text(json.dumps(report))

    assert "disabled for licensed eFRS" in module.emit_suite(suite, {"basename": basename})
    assert not dashboard.exists()


@pytest.mark.parametrize("force_all", [False, True], ids=["sweep", "force-all"])
def test_freshness_excludes_withdrawn_report_and_tracks_uc_aggregate(
    force_all, monkeypatch, tmp_path
):
    module = select_affected_suites
    withdrawn_suite = "uk-tax-benefits-efrs"
    retained_suite = "uk-universal-credit-efrs"
    entries = {
        entry["suite"]: entry
        for entry in json.loads(module.AFFECTED_MAP.read_text())["suites"]
        if entry["suite"] in (withdrawn_suite, retained_suite)
    }
    affected = {"suites": list(entries.values())}

    filename = entries[retained_suite]["report"]
    (tmp_path / filename).symlink_to(module.DASHBOARD_DATA_DIR / filename)
    monkeypatch.setattr(module, "DASHBOARD_DATA_DIR", tmp_path)
    reports = module.load_reports(affected)
    assert set(reports) == {retained_suite}

    if force_all:
        selected = module.force_all_selection(affected)
    else:
        heads = {repo: "b" * 40 for repo in entries[retained_suite]["repos"]}
        selected = module.select(affected, heads, reports)

    assert [decision["suite"] for decision in selected] == [retained_suite]
    assert selected[0]["reason"] != "no committed report"
    assert module.manual_suites(selected) == [retained_suite]
