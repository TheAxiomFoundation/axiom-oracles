"""A run that compared nothing is never published as a fresh report (#262, #355)."""

from __future__ import annotations

import json

import pytest

from tests.test_run_comparison import load_run_comparison_module

COMMITTED = '{"suite": "made-up", "case_count": 5}\n'


def _report(case_count, comparison_count):
    return {
        "schema_version": "axiom.comparison_report.v2",
        "suite": "made-up",
        "engines": {"left": "axiom", "right": "policyengine"},
        "case_count": case_count,
        "summary": {
            "comparison_count": comparison_count,
            "match_count": comparison_count,
            "mismatch_count": 0,
        },
        "aggregates": [],
        "cases": [],
        "mismatches": [],
        "errors": [],
    }


def _run(monkeypatch, tmp_path, report, *, reemitted=False, committed=True):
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
        "dashboard:\n  filename: made-up.json\n"
    )
    monkeypatch.setattr(module, "DASHBOARD_DATA_DIR", dashboard)
    monkeypatch.setattr(module, "COMPARISONS_DIR", comparisons)

    def runner(config, output):
        if reemitted:
            config["_reemitted_report"] = True
        output.write_text(json.dumps(report))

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


@pytest.mark.parametrize("counts", [(0, 0), (3, 0)])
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


@pytest.mark.parametrize("report", [{}, {"summary": None}, {"case_count": None}])
def test_an_unrecorded_count_is_not_read_as_zero(report):
    assert load_run_comparison_module()._compared_nothing(report) is False
