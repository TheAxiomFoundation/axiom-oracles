"""A run that compared nothing is never published as a fresh report (#262, #355)."""

from __future__ import annotations

import json

import pytest
import yaml

from tests.test_run_comparison import load_run_comparison_module

COMMITTED = '{"suite": "made-up", "case_count": 5}\n'


def _report(case_count, comparison_count, errors=0):
    return {
        "schema_version": "axiom.comparison_report.v2",
        "suite": "made-up",
        "engines": {"left": "axiom", "right": "policyengine"},
        "case_count": case_count,
        "summary": {
            "comparison_count": comparison_count,
            "match_count": comparison_count,
            "mismatch_count": 0,
            **({"engine_error_count": errors} if errors else {}),
        },
        "aggregates": [],
        "cases": [],
        "mismatches": [],
        "errors": [],
    }


def _run(
    monkeypatch, tmp_path, report, *, reemitted=False, committed=True,
    dashboard_copy=True, meanwhile=lambda module, output: None,
):
    """Drive the real main() with a stand-in runner; return its three effects."""
    module = load_run_comparison_module()
    dashboard = tmp_path / "dashboard"
    dashboard.mkdir()
    target = dashboard / "made-up.json"
    if committed:
        target.write_text(COMMITTED)
    comparisons = tmp_path / "comparisons"
    comparisons.mkdir()
    (comparisons / "made-up.yaml").write_text(
        "name: made-up\n"
        "runner:\n  type: fake\n  parameters: {sample_size: 0}\n"
        "artifacts:\n  report_basename: made-up\n"
        + ("dashboard:\n  filename: made-up.json\n" if dashboard_copy else "")
    )
    monkeypatch.setattr(module, "DASHBOARD_DATA_DIR", dashboard)
    monkeypatch.setattr(module, "COMPARISONS_DIR", comparisons)

    def runner(config, output):
        if reemitted:
            config["_reemitted_report"] = True
        if report is not None:
            output.write_text(json.dumps(report))
        meanwhile(module, output)

    monkeypatch.setitem(module.RUNNERS, "fake", runner)
    reports = tmp_path / "reports"
    monkeypatch.setattr(
        "sys.argv", ["run_comparison.py", "made-up", "--output-dir", str(reports)]
    )
    try:
        outcome = module.main()
    except SystemExit as exc:
        outcome = str(exc.code)
    published = [p for p in reports.iterdir() if not p.name.startswith(".")]
    return outcome, published, target


@pytest.mark.parametrize("counts", [(0, 0), (3, 0), (None, 3), (3, None), (3, 3, 3)])
def test_empty_run_is_refused_and_keeps_the_committed_report(
    monkeypatch, tmp_path, counts
):
    outcome, published, target = _run(monkeypatch, tmp_path, _report(*counts))
    assert "compared nothing" in str(outcome)
    assert published == []
    assert target.read_text() == COMMITTED


def test_first_skip_leaves_a_marked_record_but_no_dashboard_report(
    monkeypatch, tmp_path
):
    outcome, [record], target = _run(
        monkeypatch, tmp_path, _report(0, 0), reemitted=True, committed=False
    )
    assert outcome == 0
    assert json.loads(record.read_text())["provenance"]["reemitted_report"] is True
    assert not target.exists()


def test_a_run_that_compared_something_still_publishes(monkeypatch, tmp_path):
    outcome, [record], target = _run(monkeypatch, tmp_path, _report(3, 3))
    assert outcome == 0
    assert json.loads(record.read_text())["case_count"] == 3
    served = json.loads(target.read_text())
    assert served["case_count"] == 3
    assert served["provenance"]["generated_at"]


def test_a_suite_without_a_dashboard_copy_is_checked_too(monkeypatch, tmp_path):
    outcome, published, _ = _run(monkeypatch, tmp_path, _report(0, 0), dashboard_copy=False)
    assert "compared nothing" in outcome and published == []


@pytest.mark.parametrize("dashboard_copy", [False, True])
def test_runner_writes_no_report(monkeypatch, tmp_path, dashboard_copy):
    outcome, published, target = _run(monkeypatch, tmp_path, None, dashboard_copy=dashboard_copy)
    assert outcome == "made-up: the run wrote no output file"
    assert published == []
    assert target.read_text() == COMMITTED


def test_a_first_skip_does_not_replace_a_report_published_meanwhile(
    monkeypatch, tmp_path
):
    """A real run of the same day publishes while this one is skipping."""

    def real_run(module, _output):
        monkeypatch.setattr(
            module, "_preserved_versioned_source_is_output", lambda *_: True
        )

    outcome, published, _ = _run(
        monkeypatch, tmp_path, _report(0, 0),
        reemitted=True, committed=False, meanwhile=real_run,
    )
    assert outcome == 0 and published == []


def test_some_engine_errors_do_not_make_a_run_empty(monkeypatch, tmp_path):
    outcome, published, _ = _run(monkeypatch, tmp_path, _report(3, 3, errors=2))
    assert outcome == 0 and len(published) == 1


CONFIG = {"runner": {"type": "fake", "parameters": {}}}


def test_only_a_fully_pending_grid_may_compare_nothing():
    """ut-ui-grid runs its cases while its Axiom encoding is pending."""
    module = load_run_comparison_module()
    config = yaml.safe_load(
        (module.COMPARISONS_DIR / "ut-ui-grid.yaml").read_text()
    )
    assert module._compared_nothing(_report(37, 0), config) is False
    assert module._compared_nothing(_report(0, 0), config) is True
    next(iter(config["runner"]["parameters"]["outputs"].values()))["status"] = "encoded"
    assert module._compared_nothing(_report(37, 0), config) is True


@pytest.mark.parametrize(
    ("summary", "empty"),
    [
        ({"total": 3, "matches": 2, "mismatches": 1, "engine_errors": 0}, False),
        ({"total": 3, "matches": 2, "engine_errors": 2}, False),
        ({"total": 3, "matches": 0, "engine_errors": 3}, True),
        ({"total": 0, "matches": 0}, True),
        ({"total": None}, True),
        ({"total": "3"}, True),
        ({"total": 3, "comparison_count": 0}, True),
        ({"matches": 3}, True),
    ],
)
def test_a_report_may_count_its_comparisons_as_a_total(summary, empty):
    """us-tariff-schedule records no cases and no ``comparison_count``."""
    module = load_run_comparison_module()
    config = {**CONFIG, "dashboard": {"filename": "made-up.json"}}
    assert module._compared_nothing({"summary": summary}, config) is empty


def test_a_pending_grid_still_records_its_cases():
    """Its report must say how many cases ran, whatever its total says."""
    module = load_run_comparison_module()
    outputs = {"benefit": {"status": "pending-encoding"}}
    config = {
        "runner": {"type": "fake", "parameters": {"outputs": outputs}},
        "dashboard": {"filename": "made-up.json"},
    }
    report = {"summary": {"total": 0}}
    assert module._compared_nothing(report, config) is True
    assert module._compared_nothing({**report, "case_count": 37}, config) is False


def test_the_committed_tariff_report_compared_something():
    module = load_run_comparison_module()
    report = json.loads(
        (module.REPO_ROOT / "conformance/detail/us-tariff-schedule.json").read_text()
    )
    config = yaml.safe_load(
        (module.COMPARISONS_DIR / "us-tariff-schedule.yaml").read_text()
    )
    assert config["dashboard"]["filename"]
    assert module._compared_nothing(report, config) is False


def test_an_empty_report_is_not_republished(monkeypatch, tmp_path):
    module = load_run_comparison_module()
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(module, "DASHBOARD_DATA_DIR", tmp_path)
    source = tmp_path / "reports" / "made-up.json"
    source.parent.mkdir()
    provenance = {"generated_by": "scripts/run_comparison.py::made-up"}
    source.write_text(json.dumps({**_report(0, 0), "provenance": provenance}))
    config = {**CONFIG, "name": "made-up", "dashboard": {"filename": "made-up.json"}}
    with pytest.raises(SystemExit, match="compared nothing"):
        module._republish_from_report(config, source, summary=False)
    assert not (tmp_path / "made-up.json").exists()
