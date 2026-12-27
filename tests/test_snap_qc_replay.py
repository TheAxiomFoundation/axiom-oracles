"""The live SNAP QC replay lane: suite selection, report gate, and workflow.

``scripts/snap_qc_replay.py`` decides which suites the weekly live replay runs
and refuses any report that was not computed on the run or is not exact. These
tests pin the classification against the registry (so a new SNAP QC suite
cannot silently stay out of the lane), each rejection branch of ``check``,
and the workflow invariants the replay depends on.
"""

from __future__ import annotations

import hashlib
import importlib.util
import itertools
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from hypothesis import example, given, settings
from hypothesis import strategies as st

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "snap-qc-replay.yml"
SHA = "f" * 40
#: Any readable file can stand in for the engine: ``check`` only hashes it.
ENGINE_BIN = Path(__file__)
ENGINE_SHA256 = hashlib.sha256(ENGINE_BIN.read_bytes()).hexdigest()


def _load_script():
    path = REPO_ROOT / "scripts" / "snap_qc_replay.py"
    spec = importlib.util.spec_from_file_location("snap_qc_replay", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


replay = _load_script()

#: Colorado's six compared stages and their concept ids, as the committed
#: co-snap-qc report lists them.
_CO_STAGE_CONCEPTS = {
    "gross_income": "us:regulations/7-cfr/273/10#snap_total_gross_income",
    "standard_deduction": "us:policies/usda/snap/fy-2024-cola/deductions#snap_standard_deduction",
    "shelter_deduction": "us:regulations/7-cfr/273/10#snap_excess_shelter_deduction_for_net_income",
    "net_income": "us:regulations/7-cfr/273/10#snap_net_monthly_income",
    "maximum_allotment": "us:policies/usda/snap/fy-2024-cola/maximum-allotments#snap_maximum_allotment",
    "benefit": "us-co:regulations/10-ccr-2506-1/4.207.2#snap_allotment",
}
_CONCEPTS = list(_CO_STAGE_CONCEPTS.values())


def _co_csv_sha256() -> str:
    """The pinned ``csv_sha256`` of the fiscal year co-snap-qc replays."""
    from axiom_oracles.populations.snap_qc import require_csv_pin

    config = replay.registered_suites()["co-snap-qc"]
    return require_csv_pin(replay.fiscal_year(config)).csv_sha256


def _exact_report(case_count: int = 3) -> dict:
    """A live, exact report in the shape snap_qc_compare._build_report emits.

    Its ``summary.provenance.qc_csv`` names the CSV the loader read, as
    ``_qc_csv_provenance`` writes it, with the suite's pinned hash.
    """
    return {
        "schema_version": "axiom.comparison_report.v2",
        "suite": "co-snap-qc",
        "case_count": case_count,
        "concepts": [{"id": concept} for concept in _CONCEPTS],
        "aggregates": [
            {
                "concept": concept,
                "comparison_count": case_count,
                "mismatch_count": 0,
                "missing_left_count": 0,
                "missing_right_count": 0,
                "missing_both_count": 0,
            }
            for concept in _CONCEPTS
        ],
        "summary": {
            "comparison_count": case_count,
            "match_count": case_count,
            "mismatch_count": 0,
            "error_case_count": 0,
            "stages": [],
            "provenance": {
                "qc_csv": {
                    "file": "qc_pub_fy2024.csv",
                    "sha256": _co_csv_sha256(),
                    "size_bytes": 1,
                },
            },
        },
        "mismatches": [],
        "errors": [],
        "provenance": {
            "engine": {"commit": "e" * 40, "binary_sha256": ENGINE_SHA256},
            "rulespecs": [{"repo": "TheAxiomFoundation/rulespec-us", "sha": SHA}],
        },
    }


# --------------------------------------------------------------------------- #
# Classification against the registry
# --------------------------------------------------------------------------- #


def test_every_registered_snap_qc_suite_is_classified_exactly_once():
    registered = replay.registered_suites()
    assert registered, "no snap-qc-compare suites found in comparisons/"
    assert replay.classification_errors(registered) == []
    assert set(replay.REQUIRED_SUITES) | set(replay.PENDING_SUITES) == set(registered)


def test_classification_errors_name_unclassified_and_stale_suites(monkeypatch):
    monkeypatch.setattr(replay, "REQUIRED_SUITES", ("co-snap-qc", "gone-snap-qc"))
    monkeypatch.setattr(replay, "PENDING_SUITES", {"co-snap-qc": "tracker"})
    errors = replay.classification_errors(["co-snap-qc", "new-snap-qc"])
    assert any("co-snap-qc is both required and pending" in e for e in errors)
    assert any("new-snap-qc is a registered" in e for e in errors)
    assert any("gone-snap-qc is classified" in e for e in errors)


def test_required_suite_compositions_resolve_to_rulespec_paths():
    registered = replay.registered_suites()
    for name in replay.REQUIRED_SUITES:
        program = replay.composition_path(registered[name])
        assert not program.is_absolute()
        assert program.suffix == ".yaml"


def _rulespec_with(tmp_path: Path, *suites: str) -> Path:
    root = tmp_path / "rulespec-us"
    registered = replay.registered_suites()
    for name in suites:
        program = root / replay.composition_path(registered[name])
        program.parent.mkdir(parents=True, exist_ok=True)
        program.write_text("module: {}\n")
    return root


def test_select_runs_every_required_suite_and_notes_unlanded_pending(tmp_path):
    root = _rulespec_with(tmp_path)  # no compositions at all
    selected, landed, notes = replay.select_suites(root)
    # Required suites run even when their composition is missing: the leg
    # must fail loudly, never drop out of the matrix.
    assert selected == list(replay.REQUIRED_SUITES)
    assert landed == []
    assert [note.split(":")[0] for note in notes] == list(replay.PENDING_SUITES)


def test_select_adds_a_pending_suite_once_its_composition_lands(tmp_path):
    pending = next(iter(replay.PENDING_SUITES))
    root = _rulespec_with(tmp_path, pending)
    selected, landed, notes = replay.select_suites(root)
    assert selected == [*replay.REQUIRED_SUITES, pending]
    assert landed == [pending]
    assert notes == []


def test_select_only_restricts_and_rejects_unknown_names(tmp_path):
    root = _rulespec_with(tmp_path)
    selected, _, notes = replay.select_suites(root, only=["ca-snap-qc"])
    assert selected == ["ca-snap-qc"]
    assert notes == []
    with pytest.raises(SystemExit, match="unknown snap-qc-compare suite"):
        replay.select_suites(root, only=["xx-snap-qc"])


def test_suites_command_writes_matrix_and_cache_key(tmp_path, monkeypatch, capsys):
    output = tmp_path / "github_output"
    summary = tmp_path / "step_summary"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    root = _rulespec_with(tmp_path)

    assert replay.main(["suites", "--rulespec-root", str(root)]) == 0

    lines = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert json.loads(lines["suites"]) == list(replay.REQUIRED_SUITES)
    assert lines["puf_cache_key"] == replay.puf_cache_key(
        replay.fiscal_years(replay.registered_suites())
    )
    assert "co-snap-qc" in summary.read_text()


def test_puf_cache_key_changes_with_the_pin(monkeypatch):
    from axiom_oracles.populations import snap_qc

    before = replay.puf_cache_key([2024])
    pin = snap_qc.SNAP_QC_PINS[2024]
    repinned = snap_qc.SnapQcPin(
        fiscal_year=2024,
        url=pin.url + ".moved",
        sha256="b" * 64,
        archive_member=pin.archive_member,
    )
    monkeypatch.setitem(snap_qc.SNAP_QC_PINS, 2024, repinned)
    assert replay.puf_cache_key([2024]) != before
    # Either field alone moves the key.
    monkeypatch.setitem(
        snap_qc.SNAP_QC_PINS, 2024, snap_qc.SnapQcPin(2024, pin.url, "c" * 64, pin.archive_member)
    )
    assert replay.puf_cache_key([2024]) != before


def test_puf_cache_key_holds_for_the_fy2024_pin(monkeypatch):
    import dataclasses

    from axiom_oracles.populations import snap_qc

    # The GitHub Actions cache key of the FY2024 PUF zip. A different key would
    # make the next replay miss the cache and stop, since no run downloads the zip.
    key = "snap-qc-puf-b85155d262ffab0106299aa415b8b144"
    assert replay.puf_cache_key([2024]) == key
    # The key reads the url and zip sha256 alone, so csv_sha256 leaves it alone.
    pin = snap_qc.SNAP_QC_PINS[2024]
    monkeypatch.setitem(
        snap_qc.SNAP_QC_PINS, 2024, dataclasses.replace(pin, csv_sha256="d" * 64)
    )
    assert replay.puf_cache_key([2024]) == key


def test_fetch_puf_prints_the_hash_and_size_the_extraction_computed(
    tmp_path, monkeypatch, capsys
):
    import dataclasses
    import hashlib
    import io
    import types
    import zipfile

    from axiom_oracles.populations import snap_qc

    csv_bytes = b"STATE,YRMONTH\r\n8,202401\r\n"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("qc_pub_fy2023.csv", csv_bytes)
    payload = buffer.getvalue()
    # The FY2023 pin records no csv_sha256, so the printed CSV hash has to
    # come from the extraction, as when a maintainer records a new pin.
    pin = dataclasses.replace(
        snap_qc.SNAP_QC_PINS[2023], sha256=hashlib.sha256(payload).hexdigest()
    )
    assert pin.csv_sha256 is None
    monkeypatch.setitem(snap_qc.SNAP_QC_PINS, 2023, pin)
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir()
    (archive_dir / f"{pin.sha256}.zip").write_bytes(payload)

    def exploding_get(*args, **kwargs):  # pragma: no cover - must not run
        raise AssertionError("fetch-puf must not ask a website")

    requests_stub = types.ModuleType("requests")
    requests_stub.get = exploding_get
    monkeypatch.setitem(sys.modules, "requests", requests_stub)
    real_extract = snap_qc._extract_qc_csv

    def extract_then_overwrite(extract_pin, extract_payload, directory):
        extraction = real_extract(extract_pin, extract_payload, directory)
        # Anything that read the file back would now see other bytes and
        # another size.
        extraction.path.write_bytes(b"written after the extraction\n")
        return extraction

    monkeypatch.setattr(snap_qc, "_extract_qc_csv", extract_then_overwrite)
    data_dir = tmp_path / "data"

    argv = ["fetch-puf", "--archive-dir", str(archive_dir), "--data-dir"]
    argv += [str(data_dir), "--fiscal-year", "2023"]
    assert replay.main(argv) == 0

    out = capsys.readouterr().out
    assert f"FY2023: {pin.url} (zip sha256 {pin.sha256}, verified)" in out
    digest = hashlib.sha256(csv_bytes).hexdigest()
    assert f"({len(csv_bytes)} bytes, csv sha256 {digest})" in out


def _suites_with_one_at(year: int) -> dict[str, dict]:
    """The registered suites, with the first set to ``year`` and the rest at FY2024."""
    import copy

    suites = copy.deepcopy(replay.registered_suites())
    assert len(suites) > 1
    assert replay.fiscal_years(suites) == [2024]
    suites[min(suites)]["runner"]["parameters"]["fiscal_year"] = year
    return suites


_REFUSED_SUITE_YEARS = pytest.mark.parametrize(
    ("year", "error", "message"),
    [
        (2023, "QcCsvVerificationError", "no csv_sha256 for FY2023"),
        (2099, "ValueError", "No SNAP QC pin for fiscal year 2099"),
    ],
)


def _loader_error(name: str) -> type[Exception]:
    from axiom_oracles.populations import snap_qc

    return {
        "QcCsvVerificationError": snap_qc.QcCsvVerificationError,
        "ValueError": ValueError,
    }[name]


@_REFUSED_SUITE_YEARS
def test_suites_command_refuses_a_suite_year_before_the_cache_key(
    tmp_path, monkeypatch, year, error, message
):
    root = _rulespec_with(tmp_path)
    output = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    suites = _suites_with_one_at(year)
    monkeypatch.setattr(replay, "registered_suites", lambda *args, **kwargs: suites)

    def exploding_key(years):  # pragma: no cover - must not run
        raise AssertionError(f"suites computed a cache key for {sorted(years)}")

    monkeypatch.setattr(replay, "puf_cache_key", exploding_key)
    with pytest.raises(_loader_error(error), match=re.escape(message)):
        replay.main(["suites", "--rulespec-root", str(root)])
    assert not output.exists()


@_REFUSED_SUITE_YEARS
def test_fetch_puf_refuses_a_suite_year_before_it_touches_an_archive(
    tmp_path, monkeypatch, year, error, message
):
    import types

    from axiom_oracles.populations import snap_qc

    suites = _suites_with_one_at(year)
    monkeypatch.setattr(replay, "registered_suites", lambda *args, **kwargs: suites)

    def exploding(*args, **kwargs):  # pragma: no cover - must not run
        raise AssertionError("fetch-puf provisioned a year before it checked them all")

    requests_stub = types.ModuleType("requests")
    requests_stub.get = exploding
    monkeypatch.setitem(sys.modules, "requests", requests_stub)
    monkeypatch.setattr(snap_qc, "_read_stored_archive", exploding)
    monkeypatch.setattr(snap_qc, "fetch_pinned_puf_extraction", exploding)
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir()
    # A stored zip that fails its pin, which any provisioning would refuse.
    kept = archive_dir / f"{snap_qc.SNAP_QC_PINS[2024].sha256}.zip"
    kept.write_bytes(b"a kept zip\n")
    data_dir = tmp_path / "data"

    argv = ["fetch-puf", "--archive-dir", str(archive_dir), "--data-dir"]
    with pytest.raises(_loader_error(error), match=re.escape(message)):
        replay.main([*argv, str(data_dir)])
    assert kept.read_bytes() == b"a kept zip\n"
    assert sorted(path.name for path in archive_dir.iterdir()) == [kept.name]
    assert not data_dir.exists()


def test_fetch_puf_extracts_an_explicit_fy2023_from_a_verified_archive(
    tmp_path, monkeypatch, capsys
):
    import dataclasses
    import hashlib
    import io
    import types
    import zipfile

    from axiom_oracles.populations import snap_qc

    csv_bytes = b"STATE,YRMONTH\r\n8,202401\r\n"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("qc_pub_fy2023.csv", csv_bytes)
    payload = buffer.getvalue()
    pin = dataclasses.replace(
        snap_qc.SNAP_QC_PINS[2023], sha256=hashlib.sha256(payload).hexdigest()
    )
    assert pin.csv_sha256 is None
    monkeypatch.setitem(snap_qc.SNAP_QC_PINS, 2023, pin)
    def exploding(*args, **kwargs):  # pragma: no cover - must not run
        raise AssertionError("an explicit --fiscal-year reads no suite and no URL")

    requests_stub = types.ModuleType("requests")
    requests_stub.get = exploding
    monkeypatch.setitem(sys.modules, "requests", requests_stub)
    monkeypatch.setattr(replay, "registered_suites", exploding)
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir()
    (archive_dir / f"{pin.sha256}.zip").write_bytes(payload)
    data_dir = tmp_path / "data"

    argv = ["fetch-puf", "--archive-dir", str(archive_dir), "--data-dir"]
    assert replay.main([*argv, str(data_dir), "--fiscal-year", "2023"]) == 0

    out = capsys.readouterr().out
    digest = hashlib.sha256(csv_bytes).hexdigest()
    assert (data_dir / "qc_pub_fy2023.csv").read_bytes() == csv_bytes
    assert (archive_dir / f"{pin.sha256}.zip").read_bytes() == payload
    assert f"({len(csv_bytes)} bytes, csv sha256 {digest})" in out


def test_fetch_puf_without_the_stored_zip_exits_with_the_sentence(
    tmp_path, monkeypatch
):
    import socket

    from axiom_oracles.populations import snap_qc

    # This test uses the real pin, so nothing here may reach its address.
    attempts: list[tuple] = []

    def refuse(*args, **kwargs):  # pragma: no cover - must not run
        attempts.append(args)
        raise AssertionError("fetch-puf must not open a connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setitem(sys.modules, "requests", None)
    pin = snap_qc.SNAP_QC_PINS[2024]
    archive_dir = tmp_path / "archive"
    argv = ["fetch-puf", "--archive-dir", str(archive_dir), "--data-dir"]

    with pytest.raises(SystemExit) as excinfo:
        replay.main([*argv, str(tmp_path / "data")])

    assert str(excinfo.value.code).startswith(
        f"Put the FY2024 SNAP QC zip at {archive_dir / pin.sha256}.zip: "
    )
    assert list(tmp_path.iterdir()) == []
    assert attempts == []


# --------------------------------------------------------------------------- #
# check_report: every way a report can fail the gate
# --------------------------------------------------------------------------- #


def _check(report: dict, **kwargs) -> list[str]:
    kwargs.setdefault("expect_concepts", _CO_STAGE_CONCEPTS)
    kwargs.setdefault("expect_rulespec_sha", SHA)
    kwargs.setdefault("expect_axiom_binary", ENGINE_BIN)
    return replay.check_report(report, suite="co-snap-qc", **kwargs)


def test_live_exact_report_passes():
    assert _check(_exact_report()) == []


def test_reemitted_report_fails_even_with_perfect_numbers():
    report = _exact_report()
    report["provenance"]["reemitted_report"] = True
    report["provenance"]["reemitted_from"] = {"generated_at": "2026-07-13"}
    failures = _check(report)
    assert any("re-emitted the committed report" in f for f in failures)


def test_benefit_mismatch_fails():
    report = _exact_report()
    report["summary"]["mismatch_count"] = 1
    report["mismatches"] = [{"case_id": "2024-202401-7", "stage": "benefit"}]
    assert any("1 of 3 cases miss the QC benefit" in f for f in _check(report))


def test_error_cases_and_rows_fail():
    report = _exact_report()
    report["summary"]["error_case_count"] = 1
    report["errors"] = [{"case_id": "x", "error": "missing output y"}]
    assert any("1 error cases and 1 error rows" in f for f in _check(report))


def test_stage_only_divergence_fails_although_the_benefit_matches():
    report = _exact_report()
    report["aggregates"][1]["mismatch_count"] = 2
    failures = _check(report)
    assert failures == [f"stage {_CONCEPTS[1]}: 2 mismatches"]


def test_uncompared_or_partially_compared_stage_fails():
    report = _exact_report()
    dropped = report["aggregates"].pop(0)
    report["aggregates"][0]["comparison_count"] = 2
    report["aggregates"][0]["missing_right_count"] = 1
    failures = _check(report)
    assert f"stage {dropped['concept']} was never compared" in failures
    assert f"stage {_CONCEPTS[1]}: compared 2/3, 1 missing_right" in failures


def test_empty_report_fails():
    failures = _check(_exact_report(case_count=0))
    assert "no cases were compared" in failures


def test_report_without_concepts_or_aggregates_fails():
    # Every case counted and none mismatched, but no stage was ever compared:
    # "every stage compared on every case" must not pass vacuously.
    report = _exact_report(case_count=856)
    report["concepts"] = []
    report["aggregates"] = []
    failures = _check(report)
    assert failures[0] == "the report lists no stage concepts, so no stage was compared"
    assert failures[1:] == [
        f"stage {stage} ({concept}) is not among the report's concepts"
        for stage, concept in _CO_STAGE_CONCEPTS.items()
    ]


def test_report_without_concepts_fails_even_with_no_expectations():
    report = _exact_report()
    report["concepts"] = []
    report["aggregates"] = []
    failures = _check(report, expect_concepts={})
    assert "the report lists no stage concepts, so no stage was compared" in failures
    assert any("no expected benefit concept to require" in f for f in failures)


def test_a_repeated_concept_cannot_shadow_a_divergent_stage():
    report = _exact_report()
    shelter = dict(report["aggregates"][2], mismatch_count=40)
    report["aggregates"].insert(2, shelter)  # the clean row now comes last
    report["concepts"].append({"id": _CONCEPTS[2]})
    failures = _check(report)
    assert f"concepts repeats {_CONCEPTS[2]}" in failures
    assert f"aggregates repeats {_CONCEPTS[2]}" in failures


def test_report_missing_the_benefit_concept_fails():
    report = _exact_report()
    benefit = _CO_STAGE_CONCEPTS["benefit"]
    report["concepts"] = [row for row in report["concepts"] if row["id"] != benefit]
    report["aggregates"] = [row for row in report["aggregates"] if row["concept"] != benefit]
    assert _check(report) == [f"stage benefit ({benefit}) is not among the report's concepts"]


def test_a_report_passes_only_when_it_compares_every_expected_stage():
    # Exhaustive over all 64 subsets of Colorado's six stages: a report that
    # lists and exactly compares only some of them never passes.
    stages = list(_CO_STAGE_CONCEPTS)
    for size in range(len(stages) + 1):
        for kept in itertools.combinations(stages, size):
            ids = {_CO_STAGE_CONCEPTS[stage] for stage in kept}
            report = _exact_report()
            report["concepts"] = [row for row in report["concepts"] if row["id"] in ids]
            report["aggregates"] = [row for row in report["aggregates"] if row["concept"] in ids]
            failures = _check(report)
            assert (failures == []) == (len(kept) == len(stages)), (kept, failures)
            assert len(failures) == (len(stages) - len(kept)) + (not kept), (kept, failures)


def test_expected_stage_concepts_match_every_committed_report():
    # Differential: the ids check requires, computed without running the
    # replay, against the ids real replays wrote into the committed reports.
    for name, config in replay.registered_suites().items():
        expected = replay.expected_stage_concepts(config)
        assert replay.BENEFIT_STAGE in expected, name
        committed = json.loads(
            (replay.DASHBOARD_DATA_DIR / config["dashboard"]["filename"]).read_text()
        )
        assert [row["id"] for row in committed["concepts"]] == list(expected.values()), name


def test_wrong_rulespec_sha_or_engine_fails():
    report = _exact_report()
    report["provenance"]["engine"]["binary_sha256"] = "0" * 64
    failures = _check(report, expect_rulespec_sha="a" * 40)
    assert any("expected " + "a" * 40 in f for f in failures)
    assert any("ran engine binary sha256 " + "0" * 64 in f for f in failures)


@pytest.mark.parametrize("engine", [None, {}, {"commit": "e" * 40}])
def test_a_report_that_names_no_engine_bytes_fails(engine):
    # The old field, a path, no longer counts: it never said which bytes ran.
    report = _exact_report()
    report["provenance"]["engine"] = engine
    report["summary"]["provenance"]["axiom_binary"] = str(ENGINE_BIN)
    assert _check(report) == [
        f"ran engine binary sha256 unknown, expected {ENGINE_SHA256} ({ENGINE_BIN})"
    ]


def test_an_expected_engine_that_cannot_be_read_fails(tmp_path):
    [failure] = _check(_exact_report(), expect_axiom_binary=tmp_path / "gone")
    assert failure.startswith(f"cannot read the expected engine binary {tmp_path}/gone")


def test_wrong_suite_fails():
    report = _exact_report()
    report["suite"] = "ny-snap-qc"
    assert any("not 'co-snap-qc'" in f for f in _check(report))


def test_comparison_count_drift_fails():
    report = _exact_report()
    report["summary"]["comparison_count"] = 2
    assert "summary.comparison_count 2 != case_count 3" in _check(report)


def test_recorded_first_divergent_stages_fail():
    report = _exact_report()
    report["summary"]["stages"] = [{"stage": "net_income", "count": 1}]
    assert "first divergent stages: net_income=1" in _check(report)


def test_missing_qc_side_fails():
    report = _exact_report()
    report["aggregates"][2]["missing_left_count"] = 1
    assert f"stage {_CONCEPTS[2]}: 1 missing_left" in _check(report)


def test_divergent_cases_name_the_first_stage_and_the_benefit():
    report = _exact_report()
    report["mismatches"] = [
        {
            "case_id": "2024-202403-11",
            "yrmonth": 202403,
            "stage": "shelter_deduction",
            "qc": {"shelter_deduction": 400.0, "benefit": 291},
            "axiom": {"shelter_deduction": 390.0, "benefit": 288},
        }
    ] * 3
    report["errors"] = [{"case_id": "2024-202403-12", "error": "missing output z"}]
    lines = replay.divergent_cases(report, max_cases=2)
    assert lines[0] == (
        "case 2024-202403-11 (202403): first divergent stage shelter_deduction: "
        "QC 400.0 vs Axiom 390.0; benefit QC 291 vs Axiom 288"
    )
    assert lines[2] == "... and 1 more mismatched cases"
    assert lines[3] == "case 2024-202403-12: missing output z"


def test_failure_excerpt_prefers_the_raised_exception():
    log = "\n".join(
        [
            "Running ca-snap-qc: California CalFresh",
            "Traceback (most recent call last):",
            '  File "x.py", line 1, in <module>',
            "RuntimeError: unknown command `compile-composed`",
            "(legacy compile fallback also failed: duplicate derived rule `r`)",
        ]
    )
    assert replay.failure_excerpt(log) == (
        "RuntimeError: unknown command `compile-composed`\n"
        "(legacy compile fallback also failed: duplicate derived rule `r`)"
    )
    refused = "Running x\nSNAP QC replay not runnable here (no QC file)\nx: --require-live: ..."
    assert replay.failure_excerpt(refused) == (
        "SNAP QC replay not runnable here (no QC file)\nx: --require-live: ..."
    )


# --------------------------------------------------------------------------- #
# The check command end to end
# --------------------------------------------------------------------------- #


def _write_report(directory: Path, report: dict) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "axiom-snapqc-co-snap-0-2026-09-22.json"
    path.write_text(json.dumps(report))
    return path


def test_check_passes_a_live_exact_report(tmp_path, monkeypatch, capsys):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    report_dir = tmp_path / "reports"
    case_count = replay.committed_case_count(replay.registered_suites()["co-snap-qc"])
    _write_report(report_dir, _exact_report(case_count=case_count or 3))
    code = replay.main(
        [
            "check",
            "co-snap-qc",
            "--report-dir",
            str(report_dir),
            "--expect-rulespec-sha",
            SHA,
            "--expect-axiom-binary",
            str(ENGINE_BIN),
        ]
    )
    out = capsys.readouterr().out
    assert code == 0, out
    assert "co-snap-qc: PASS" in out
    assert "::error" not in out
    assert "### co-snap-qc: PASS" in summary.read_text()


@pytest.mark.parametrize("matches", [True, False])
def test_check_compares_report_csv_hash_to_the_suite_pin(tmp_path, capsys, matches):
    from axiom_oracles.populations.snap_qc import require_csv_pin

    config = replay.registered_suites()["co-snap-qc"]
    pin = require_csv_pin(replay.fiscal_year(config))
    report = _exact_report(case_count=replay.committed_case_count(config) or 3)
    actual = pin.csv_sha256 if matches else "0" * 64
    report["summary"]["provenance"]["qc_csv"] = {"sha256": actual}
    _write_report(tmp_path, report)

    code = replay.main(["check", "co-snap-qc", "--report-dir", str(tmp_path)])

    out = capsys.readouterr().out
    assert code == (0 if matches else 1), out
    if not matches:
        assert "QC CSV sha256" in out
        assert actual in out
        assert pin.csv_sha256 in out


_ABSENT = object()


@pytest.mark.parametrize(
    "qc_csv",
    [
        pytest.param(_ABSENT, id="no-qc-csv-key"),
        pytest.param(None, id="null"),
        pytest.param({}, id="empty"),
        pytest.param("renamed", id="renamed-key"),
        pytest.param("upper", id="not-lowercase-hex"),
        pytest.param("sha256", id="a-string"),
    ],
)
def test_check_fails_a_live_report_that_records_no_csv_hash(tmp_path, capsys, qc_csv):
    pin_sha = _co_csv_sha256()
    report = _exact_report(
        case_count=replay.committed_case_count(replay.registered_suites()["co-snap-qc"]) or 3
    )
    provenance = report["summary"]["provenance"]
    if qc_csv is _ABSENT:
        del provenance["qc_csv"]
    elif qc_csv == "renamed":
        provenance["qc_csv"] = {"sha_256": pin_sha}
    elif qc_csv == "upper":
        provenance["qc_csv"] = {"sha256": pin_sha.upper()}
    else:
        provenance["qc_csv"] = qc_csv
    _write_report(tmp_path, report)

    code = replay.main(["check", "co-snap-qc", "--report-dir", str(tmp_path)])

    out = capsys.readouterr().out
    assert code == 1, out
    assert "the report records no QC CSV sha256 at summary.provenance.qc_csv.sha256" in out


def test_check_adds_no_csv_hash_failure_to_a_re_emitted_report(tmp_path, capsys):
    report = _exact_report()
    del report["summary"]["provenance"]["qc_csv"]
    report["provenance"]["reemitted_report"] = True
    _write_report(tmp_path, report)

    code = replay.main(["check", "co-snap-qc", "--report-dir", str(tmp_path)])

    out = capsys.readouterr().out
    assert code == 1, out
    assert "re-emitted the committed report" in out
    assert "QC CSV sha256" not in out


def test_csv_hash_check_reports_a_year_without_a_csv_pin_as_a_failure():
    failures = replay.qc_csv_hash_failures(_exact_report(), 2023)

    assert len(failures) == 1
    assert failures[0].startswith("the FY2023 QC CSV pin cannot be checked: ")


def test_check_without_a_report_quotes_the_replay_error(tmp_path, capsys):
    report_dir = tmp_path / "reports"
    report_dir.mkdir()
    log = report_dir / "replay.log"
    log.write_text(
        "Traceback (most recent call last):\n"
        "RuntimeError: unknown command `compile-composed`\n"
        "(legacy compile fallback also failed: duplicate derived rule "
        "`snap_net_income_limit_100_percent_fpl_48_states_dc`)\n"
    )
    code = replay.main(
        ["check", "ca-snap-qc", "--report-dir", str(report_dir), "--log", str(log)]
    )
    out = capsys.readouterr().out
    assert code == 1
    assert "::error title=SNAP QC replay failed: ca-snap-qc::" in out
    assert "duplicate derived rule" in out


def test_check_fails_a_published_report_when_the_replay_step_failed(tmp_path, capsys):
    report_dir = tmp_path / "reports"
    _write_report(report_dir, _exact_report())
    (report_dir / "replay.log").write_text("ValueError: chunk index drift\n")
    code = replay.main(
        [
            "check",
            "co-snap-qc",
            "--report-dir",
            str(report_dir),
            "--log",
            str(report_dir / "replay.log"),
            "--replay-failed",
        ]
    )
    out = capsys.readouterr().out
    assert code == 1
    assert "the replay failed (this report may be from an earlier run): ValueError" in out


def test_check_fails_a_stale_report_when_the_log_records_a_failure(tmp_path, capsys):
    # A reused directory: an earlier run's exact report is still there, and
    # this run was refused before publishing. The log alone must fail it.
    report_dir = tmp_path / "reports"
    _write_report(report_dir, _exact_report())
    (report_dir / "replay.log").write_text(
        "Running co-snap-qc: Colorado SNAP\n"
        "SNAP QC replay not runnable here (no QC file); re-emitting ...\n"
        "co-snap-qc: --require-live: the runner re-emitted the committed report ...\n"
    )
    code = replay.main(
        ["check", "co-snap-qc", "--report-dir", str(report_dir), "--log", str(report_dir / "replay.log")]
    )
    out = capsys.readouterr().out
    assert code == 1
    assert "SNAP QC replay not runnable here" in out


def test_check_fails_a_report_the_log_does_not_record_writing(tmp_path, capsys):
    # A reused directory and a replay that died without a traceback (killed,
    # or uv failing to start): only the positive "Wrote:" proof catches it.
    report_dir = tmp_path / "reports"
    _write_report(report_dir, _exact_report())
    (report_dir / "replay.log").write_text("Killed: 9\n")
    code = replay.main(
        ["check", "co-snap-qc", "--report-dir", str(report_dir), "--log", str(report_dir / "replay.log")]
    )
    out = capsys.readouterr().out
    assert code == 1
    assert "does not record writing axiom-snapqc-co-snap-0-2026-09-22.json" in out


def test_check_command_fails_a_report_that_compared_no_stage(tmp_path, capsys):
    report_dir = tmp_path / "reports"
    report = _exact_report(case_count=856)
    report["concepts"] = []
    report["aggregates"] = []
    _write_report(report_dir, report)
    code = replay.main(
        [
            "check",
            "co-snap-qc",
            "--report-dir",
            str(report_dir),
            "--expect-rulespec-sha",
            SHA,
            "--expect-axiom-binary",
            str(ENGINE_BIN),
        ]
    )
    out = capsys.readouterr().out
    assert code == 1
    assert "co-snap-qc: FAIL" in out
    assert "the report lists no stage concepts" in out
    assert f"stage benefit ({_CO_STAGE_CONCEPTS['benefit']}) is not among" in out


def test_check_refuses_a_missing_log(tmp_path):
    report_dir = tmp_path / "reports"
    _write_report(report_dir, _exact_report())
    with pytest.raises(SystemExit, match="not found"):
        replay.main(
            ["check", "co-snap-qc", "--report-dir", str(report_dir), "--log", str(tmp_path / "nope.log")]
        )


def test_check_passes_with_a_clean_log(tmp_path, capsys):
    report_dir = tmp_path / "reports"
    case_count = replay.committed_case_count(replay.registered_suites()["co-snap-qc"])
    _write_report(report_dir, _exact_report(case_count=case_count or 3))
    report = report_dir / "axiom-snapqc-co-snap-0-2026-09-22.json"
    (report_dir / "replay.log").write_text(
        f"Running co-snap-qc: Colorado SNAP\nWrote: {report}\nCases: 856\n"
        "Mismatch entries:  0\n"
    )
    code = replay.main(
        ["check", "co-snap-qc", "--report-dir", str(report_dir), "--log", str(report_dir / "replay.log")]
    )
    assert code == 0, capsys.readouterr().out


# --------------------------------------------------------------------------- #
# Workflow invariants
# --------------------------------------------------------------------------- #


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text())


def _steps(job: str) -> list[dict]:
    return _workflow()["jobs"][job]["steps"]


def test_workflow_runs_weekly_on_demand_and_when_called():
    workflow = _workflow()
    triggers = workflow.get("on", workflow.get(True))  # YAML 1.1 reads `on` as True
    assert set(triggers) == {"schedule", "workflow_dispatch", "workflow_call"}
    assert triggers["schedule"][0]["cron"].split()[-1] == "1"  # weekly (Mondays)
    assert workflow["permissions"] == {"contents": "read"}
    called = triggers["workflow_call"]["inputs"]
    # Only a caller that publishes (the affected rerun) asks for bundles.
    assert called["publish"] == {
        **called["publish"], "type": "boolean", "default": False
    }
    assert called["run_kind"]["type"] == "string"
    assert set(called) >= set(triggers["workflow_dispatch"]["inputs"])


def test_required_suites_run_in_the_live_lane_and_pending_ones_stay_manual():
    """The replay lane can run exactly REQUIRED_SUITES, so exactly those route
    the affected rerun to it (ci: snap-qc-replay); a pending suite has no
    composition on rulespec-us main and stays ci: manual until promoted."""
    registered = replay.registered_suites()
    for name in replay.REQUIRED_SUITES:
        assert registered[name].get("ci") == "snap-qc-replay", name
    for name in replay.PENDING_SUITES:
        assert registered[name].get("ci") == "manual", name


def test_publish_packs_only_a_live_exact_report_over_the_published_baseline():
    steps = _steps("replay")
    names = [step.get("name", "") for step in steps]
    baseline = next(
        i for i, step in enumerate(steps)
        if "oracle_data.py materialize --baseline" in step.get("run", "")
    )
    replay_step = next(i for i, step in enumerate(steps) if step.get("id") == "replay")
    check = next(i for i, step in enumerate(steps) if "snap_qc_replay.py check" in step.get("run", ""))
    pack = next(i for i, step in enumerate(steps) if step.get("id") == "pack")
    upload = next(i for i, name in enumerate(names) if name == "Upload refreshed-report bundle")
    assert baseline < replay_step < check < pack < upload
    assert steps[baseline]["if"] == "${{ inputs.publish }}"
    condition = steps[pack]["if"]
    assert "inputs.publish" in condition and "success()" in condition
    run = steps[pack]["run"]
    assert 'scripts/commit_refreshed_report.sh --pack "$RUNNER_TEMP/refreshed" "$SUITE"' in run
    assert "--publish" not in run and "git push" not in run
    assert steps[pack]["env"]["PYTHON"].endswith("/.venv/bin/python")
    assert steps[upload]["if"] == "steps.pack.outputs.bundle == 'true'"
    assert steps[upload]["with"]["name"] == "refreshed-${{ matrix.suite }}"
    assert steps[upload]["with"]["path"] == "${{ runner.temp }}/refreshed/${{ matrix.suite }}/"
    assert steps[upload]["with"]["if-no-files-found"] == "error"
    # A publishing leg checks out main with the history materialize needs.
    checkout = next(
        step for step in steps
        if step.get("uses", "").startswith("actions/checkout@")
        and step["with"].get("path") == "axiom-oracles"
    )
    assert checkout["with"]["ref"] == "${{ inputs.publish && 'main' || '' }}"
    assert checkout["with"]["fetch-depth"] == "${{ inputs.publish && '0' || '1' }}"
    # A publishing call only needs the replays.
    assert "!inputs.publish" in _workflow()["jobs"]["live-tests"]["if"]


def test_a_call_never_shares_the_weekly_runs_concurrency_group():
    """In a called workflow the github context is the caller's, so keying the
    group on github.workflow puts the affected rerun's call in its own group,
    never queued behind (or queued in place of) the weekly run on main."""
    group = _workflow()["concurrency"]["group"]
    assert "${{ github.workflow }}" in group and "${{ github.ref }}" in group
    assert _workflow()["concurrency"]["cancel-in-progress"] is False


def test_a_publishing_call_selects_suites_from_main_like_its_legs():
    checkout = _steps("prepare")[0]
    assert checkout["with"]["path"] == "axiom-oracles"
    assert checkout["with"]["ref"] == "${{ inputs.publish && 'main' || '' }}"


def test_run_kind_input_overrides_the_trigger_default():
    env = next(step for step in _steps("replay") if step.get("id") == "replay")["env"]
    assert env["AXIOM_ORACLES_RUN_KIND"].startswith("${{ inputs.run_kind ||")


def test_every_job_checks_rulespec_us_out_under_its_repo_basename():
    # The engine serves `us:` imports only from a root named rulespec-us
    # (rulespec-us-<x>); any other checkout directory breaks every compile.
    for job, spec in _workflow()["jobs"].items():
        for step in spec["steps"]:
            with_ = step.get("with") or {}
            if with_.get("repository") == "TheAxiomFoundation/rulespec-us":
                assert with_["path"] == "rulespec-us", job


def test_engine_is_built_at_the_artifact_pin_and_shared_by_one_key():
    prepare = "\n".join(json.dumps(step) for step in _steps("prepare"))
    assert "axiom_artifact_rules_engine_ref" in prepare
    assert "cargo build --release --locked --bin axiom-rules-engine" in prepare
    engine = "engine/target/release/axiom-rules-engine"
    keys = {
        job: [
            step["with"]["key"]
            for step in _steps(job)
            if engine in (step.get("with") or {}).get("path", "").splitlines()
        ]
        for job in ("prepare", "replay", "live-tests")
    }
    # One key, computed once in prepare, restored verbatim by every consumer.
    assert keys["prepare"] == ["${{ steps.toolchain.outputs.engine_cache_key }}"]
    assert keys["replay"] == keys["live-tests"] == [
        "${{ needs.prepare.outputs.engine_cache_key }}"
    ]
    assert _workflow()["jobs"]["prepare"]["outputs"]["engine_cache_key"] == (
        keys["prepare"][0]
    )


def test_cached_engine_retains_build_receipt_and_every_job_verifies_its_own_bytes():
    binary = "engine/target/release/axiom-rules-engine"
    for job in ("prepare", "replay", "live-tests"):
        steps = _steps(job)
        cache = next(
            step for step in steps
            if binary in (step.get("with") or {}).get("path", "").splitlines()
        )
        assert cache["with"]["path"].splitlines() == [
            binary, binary + ".provenance.json"
        ]
        verify = next(
            step for step in steps
            if "axiom_oracles.engine_identity inspect" in step.get("run", "")
        )
        assert "--expect-commit" in verify["run"]
        assert "if" not in verify  # Includes cache-hit executions without a checkout.
        assert binary in verify["run"]
    build = next(step for step in _steps("prepare") if step.get("name") == "Build axiom-rules-engine")
    assert "axiom_oracles.engine_identity build" in build["run"]
    assert "--repo ../engine" in build["run"]
    assert "-j 4" in build["run"]
    assert "receipt-v1" in "\n".join(step.get("run", "") for step in _steps("prepare"))


def test_every_job_extracts_the_puf_from_the_cached_archive():
    # The cached zip was saved under this path and key. Another path or key in
    # any job would leave that job without the zip, and no job can download it.
    for job in ("prepare", "replay", "live-tests"):
        steps = _steps(job)
        cache = next(
            i for i, step in enumerate(steps)
            if (step.get("with") or {}).get("path") == "puf-archive"
        )
        extract = next(
            i for i, step in enumerate(steps)
            if "snap_qc_replay.py fetch-puf" in step.get("run", "")
        )
        assert cache < extract, job
        source = "steps.suites" if job == "prepare" else "needs.prepare"
        assert steps[cache]["with"]["key"] == (
            "${{ " + source + ".outputs.puf_cache_key }}"
        )
        if job != "prepare":
            assert steps[cache]["with"]["fail-on-cache-miss"] is True
        assert "if" not in steps[cache] and "if" not in steps[extract]
        assert steps[extract]["working-directory"] == "axiom-oracles"
        words = steps[extract]["run"].split()
        assert words[words.index("--archive-dir") + 1] == "../puf-archive"
        assert words[words.index("--data-dir") + 1] == '"$RUNNER_TEMP/snap-qc-data"'
    assert _workflow()["jobs"]["prepare"]["outputs"]["puf_cache_key"] == (
        "${{ steps.suites.outputs.puf_cache_key }}"
    )


def test_every_job_runs_on_one_pinned_image():
    # The engine binary is cached once and restored by every job: a floating
    # label (ubuntu-latest mid-migration) could restore it onto an image with
    # an older glibc than the one it was linked on.
    images = {spec["runs-on"] for spec in _workflow()["jobs"].values()}
    assert len(images) == 1
    assert "latest" not in images.pop()
    prepare = "\n".join(json.dumps(step) for step in _steps("prepare"))
    assert "ImageOS" in prepare


def test_replay_requires_a_live_run_and_checks_even_after_failure():
    steps = {step.get("id") or step.get("name"): step for step in _steps("replay")}
    assert "--require-live" in steps["replay"]["run"]
    check = next(step for step in _steps("replay") if "snap_qc_replay.py check" in step.get("run", ""))
    assert "steps.replay.outcome != 'skipped'" in check["if"]
    assert "--expect-rulespec-sha" in check["run"]
    assert "--expect-axiom-binary" in check["run"]
    env = steps["replay"]["env"]
    assert env["AXIOM_SNAP_QC_RULESPEC_ROOT"].endswith("/rulespec-us")
    assert set(env) >= {
        "AXIOM_SNAP_QC_RULESPEC_ROOT",
        "AXIOM_SNAP_QC_AXIOM_BINARY",
        "AXIOM_SNAP_QC_DATA_DIR",
    }


def test_replay_matrix_never_fails_fast():
    strategy = _workflow()["jobs"]["replay"]["strategy"]
    assert strategy["fail-fast"] is False
    assert strategy["matrix"]["suite"] == "${{ fromJson(needs.prepare.outputs.suites) }}"


def _live_test_command() -> str:
    return next(
        step["run"] for step in _steps("live-tests")
        if step.get("name") == "Run engine-gated tests (no skips allowed)"
    )


def test_live_test_job_runs_the_required_overlay_closures():
    assert (
        "tests/test_rulespec_overlay.py::"
        "test_live_overlay_closure_resolves_once_at_the_nominal_month"
    ) in _live_test_command()


@settings(max_examples=40, deadline=None)
@example(tests=2, skipped=0)
@example(tests=2 + len(replay.REQUIRED_SUITES), skipped=0)
@given(tests=st.integers(min_value=0, max_value=20), skipped=st.integers(min_value=0, max_value=20))
def test_live_test_gate_accepts_only_all_required_cases_without_skips(tests: int, skipped: int):
    """Property: omitting any required case or skipping any case fails the live gate."""
    root = ET.Element("testsuites")
    ET.SubElement(root, "testsuite", tests=str(tests), skipped=str(skipped))
    script = _live_test_command().split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
    with (
        patch.object(sys, "argv", ["check_live_tests.py", "live-tests.xml"]),
        patch.object(ET, "parse", return_value=ET.ElementTree(root)),
    ):
        if tests == 2 + len(replay.REQUIRED_SUITES) and skipped == 0:
            exec(script, {"__name__": "__main__"})
        else:
            with pytest.raises(SystemExit):
                exec(script, {"__name__": "__main__"})


def test_playbook_overlay_recipe_includes_the_packaged_window_mapping():
    from axiom_oracles.bridges.rulespec_overlay import load_overlay_spec

    playbook = (REPO_ROOT / "docs" / "snap-qc-oracle-playbook.md").read_text()
    section = playbook.split("## 6. The fiscal-year gap and the overlay", 1)[1].split("## 7.", 1)[0]
    recipes = [yaml.safe_load(block) for block in re.findall(r"```yaml\n(.*?)\n```", section, re.DOTALL)]
    mapping = load_overlay_spec("us-co-snap-fy2024").version_windows
    assert {"version_windows": {"source_fiscal_year": mapping.source_fiscal_year}} in recipes


def test_workflow_never_commits():
    text = WORKFLOW.read_text()
    assert "git push" not in text
    assert "contents: write" not in text
