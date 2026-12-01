"""Source/data merge regressions, including the real round-2 rollout wedge."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from hypothesis import HealthCheck, Phase, given, settings
from hypothesis import strategies as st
from test_oracle_data import (
    advance_main,
    commit,
    data,
    git,
    seed_data,
)
from test_oracle_data import (
    repo as repo,  # noqa: PLC0414 - make the imported pytest fixture explicit
)

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = "dashboard/public/data/manifest.json"
OVERVIEW = "dashboard/public/data/overview.json"
# Cover each aggregate family, including both served and canonical copies.
AGGREGATES = (
    OVERVIEW,
    "dashboard/public/data/freshness.json",
    "dashboard/public/data/conformance_scoreboard.json",
    "dashboard/public/data/conformance_detail_de.json",
    "dashboard/public/data/conformance_burndown.json",
    "conformance/scoreboard.json",
    "conformance/detail/de.json",
    "conformance/history/de/2026-10-14.json",
    "conformance/exercise-census.json",
    "conformance/de-certificate-census.json",
    "certificates/de-kindergeld.json",
    "comparisons/affected_map.json",
)
OPERATIONS = ("prepare", "materialize", "materialize-baseline")


def _operate(checkout: Path, operation: str) -> None:
    if operation == "prepare":
        data.prepare(checkout)
    else:
        data.materialize(checkout, baseline=operation == "materialize-baseline")


@pytest.mark.parametrize("operation", OPERATIONS)
def test_conflicting_one_line_aggregates_use_the_snapshot_side(repo, operation):
    """Isolate aggregate conflict selection from snapshot consistency checks."""
    repo.main = advance_main(repo, {path: '{"value":"base"}\n' for path in AGGREGATES})
    git(repo.checkout, "fetch", "origin", data.MAIN_REF)
    git(repo.checkout, "reset", "--hard", "FETCH_HEAD")
    seed_data(repo, {path: '{"value":"published"}\n' for path in AGGREGATES})
    main = advance_main(repo, {path: '{"value":"reviewed"}\n' for path in AGGREGATES})
    git(repo.checkout, "fetch", "origin", data.MAIN_REF)
    git(repo.checkout, "reset", "--hard", "FETCH_HEAD")

    _operate(repo.checkout, operation)

    expected = "published" if operation == "materialize" else "reviewed"
    for path in AGGREGATES:
        assert json.loads((repo.checkout / path).read_text()) == {"value": expected}
    assert git(repo.origin, "rev-parse", data.MAIN_REF) == main


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize(
    "report",
    [
        "dashboard/public/data/report.json",
        "conformance/detail/authored/inputs.json",
        "certificates/review/record.json",
    ],
)
def test_conflicting_primary_report_names_documented_recovery(repo, operation, report):
    """A reviewed report correction cannot be resolved as a disposable aggregate."""
    seed_data(repo, {report: '{"value":"published correction"}\n'})
    main = advance_main(repo, {report: '{"value":"reviewed correction"}\n'})
    git(repo.checkout, "fetch", "origin", data.MAIN_REF)
    git(repo.checkout, "reset", "--hard", "FETCH_HEAD")
    index = git(repo.checkout, "write-tree")

    with pytest.raises(data.DataError) as error:
        _operate(repo.checkout, operation)

    assert report in str(error.value)
    assert "comparisons/README.md" in str(error.value), (
        "name the documented report-conflict recovery"
    )
    assert git(repo.checkout, "rev-parse", "HEAD") == main
    assert git(repo.checkout, "write-tree") == index
    assert (
        json.loads((repo.checkout / report).read_text())["value"]
        == "reviewed correction"
    )


def test_automated_reconcile_retains_reviewed_primary_report_corrections(repo):
    report = "dashboard/public/data/report.json"
    seed_data(repo, {report: '{"value":"published correction"}\n'})
    main = advance_main(repo, {report: '{"value":"reviewed correction"}\n'})

    baseline = data.prepare(repo.checkout, reconcile=True)

    assert json.loads((repo.checkout / report).read_text()) == {
        "value": "reviewed correction"
    }
    assert data._ancestor(repo.checkout, main, baseline)
    assert git(repo.origin, "rev-parse", data.MAIN_REF) == main


def test_automated_reconcile_still_refuses_conflicting_authored_inputs(repo):
    path = "conformance/ratchet.yaml"
    seed_data(repo, {path: "published input\n"})
    advance_main(repo, {path: "reviewed input\n"})
    before = git(repo.checkout, "write-tree")

    with pytest.raises(data.DataError, match="authored inputs"):
        data.prepare(repo.checkout, reconcile=True)

    assert git(repo.checkout, "write-tree") == before


def _manifest_case(
    root: Path,
    main_reports: list[str],
    published_reports: list[str],
    base_reports: tuple[str, ...] = ("common.json",),
):
    seed, origin, checkout = (
        root / name for name in ("seed", "origin.git", "checkout")
    )
    seed.mkdir()
    git(seed, "init", "--initial-branch=main")
    baseline = commit(
        seed, {MANIFEST: json.dumps({"reports": list(base_reports)}) + "\n"}
    )
    git(root, "init", "--bare", str(origin))
    git(seed, "remote", "add", "origin", str(origin))
    git(seed, "push", "origin", "HEAD:refs/heads/main")
    case = SimpleNamespace(seed=seed, origin=origin, checkout=checkout, main=baseline)
    seed_data(case, {MANIFEST: json.dumps({"reports": published_reports}) + "\n"})
    advance_main(case, {MANIFEST: json.dumps({"reports": main_reports}) + "\n"})
    git(root, "clone", "--branch", "main", str(origin), str(checkout))
    return case


@pytest.mark.parametrize("operation", OPERATIONS)
@settings(
    max_examples=6,
    deadline=None,
    phases=[Phase.generate],
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(
    main_ids=st.lists(
        st.integers(min_value=0, max_value=5), min_size=1, max_size=3, unique=True
    ),
    published_ids=st.lists(
        st.integers(min_value=0, max_value=5), min_size=1, max_size=3, unique=True
    ),
)
def test_manifest_conflict_is_an_append_only_union(
    tmp_path, monkeypatch, operation, main_ids, published_ids
):
    """No manifest addition is lost, regardless of the preferred aggregate side."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")
    monkeypatch.delenv("AXIOM_ORACLES_DATA_SOURCE", raising=False)
    # This property tests only merge selection: its manifest-only fixture has
    # no reports or generated aggregates to bind as a readable snapshot.
    monkeypatch.setattr(data, "_verify_snapshot", lambda *_args: [])
    main_reports = ["common.json", *(f"reviewed-{i}.json" for i in main_ids)]
    published_reports = ["common.json", *(f"published-{i}.json" for i in published_ids)]
    with tempfile.TemporaryDirectory(dir=tmp_path) as directory:
        case = _manifest_case(Path(directory), main_reports, published_reports)

        _operate(case.checkout, operation)

        reports = json.loads((case.checkout / MANIFEST).read_text())["reports"]
        assert set(reports) == set(main_reports) | set(published_reports)
        assert len(reports) == len(set(reports))


@pytest.mark.parametrize("operation", OPERATIONS)
def test_manifest_merge_keeps_a_report_source_withdrew(tmp_path, monkeypatch, operation):
    """The data side listing a name only because the base did never re-lists it."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")
    monkeypatch.delenv("AXIOM_ORACLES_DATA_SOURCE", raising=False)
    monkeypatch.setattr(data, "_verify_snapshot", lambda *_args: [])
    case = _manifest_case(
        tmp_path,
        main_reports=["common.json", "reviewed.json"],
        published_reports=["common.json", "withdrawn.json", "published.json"],
        base_reports=("common.json", "withdrawn.json"),
    )

    _operate(case.checkout, operation)

    reports = json.loads((case.checkout / MANIFEST).read_text())["reports"]
    # Both sides' additions survive; the source-side withdrawal does too.
    assert set(reports) == {"common.json", "reviewed.json", "published.json"}


# --- Withheld survey records (axiom_oracles/comparison/record_level.py) -----------

DATA_DIR = "dashboard/public/data"
WITHHELD_REPORT = f"{DATA_DIR}/probe-efrs.json"
WITHHELD_CHUNK = f"{DATA_DIR}/cases/probe-efrs/chunk-0.json"


def _withheld_report(rows: bool) -> str:
    row = {"case_id": "uk-efrs-person_1", "left": 0.0, "right": 1.0}
    return json.dumps(
        {
            "suite": "probe-efrs",
            "population": "enhanced-frs",
            "mismatches": [row] if rows else [],
            "summary": {"mismatch_count": 1 if rows else 0},
        }
    ) + "\n"


def _populace_uk_report() -> str:
    """A report marked only by the Populace UK identity the loader stamps.

    No "frs", "family" or "populace" text: the unpinned escape hatch records
    only the country, the source and a year.
    """
    return json.dumps(
        {
            "suite": "probe",
            "provenance": {
                "dataset": {"country": "uk", "source": "unpinned", "revision": "2023"}
            },
            "mismatches": [{"case_id": "person_1", "left": 0.0, "right": 1.0}],
        }
    ) + "\n"


def _checkout_state(checkout: Path) -> tuple[str, str, str]:
    return (
        git(checkout, "rev-parse", "HEAD"),
        git(checkout, "write-tree"),
        git(checkout, "status", "--porcelain", "--untracked-files=all"),
    )


@pytest.mark.parametrize("operation", OPERATIONS)
def test_withdrawn_records_stay_withdrawn_when_data_still_holds_base_copies(
    repo, operation
):
    """The #709 shape: main deletes reviewed records the data side copied unchanged.

    The data side changed only an unrelated report since the merge base, so
    its manifest differs and is merged; its withdrawn files equal the base.
    """
    repo.main = advance_main(
        repo,
        {
            MANIFEST: json.dumps({"reports": ["report.json", "probe-efrs.json"]}) + "\n",
            WITHHELD_REPORT: _withheld_report(rows=True),
            WITHHELD_CHUNK: "[]\n",
        },
    )
    seed_data(
        repo,
        {
            MANIFEST: json.dumps(
                {"reports": ["report.json", "probe-efrs.json", "published.json"]}
            )
            + "\n",
            f"{DATA_DIR}/published.json": "{}\n",
        },
    )
    advance_main(
        repo,
        {
            MANIFEST: json.dumps({"reports": ["report.json"]}) + "\n",
            WITHHELD_REPORT: None,
            WITHHELD_CHUNK: None,
        },
    )
    git(repo.checkout, "fetch", "origin", data.MAIN_REF)
    git(repo.checkout, "reset", "--hard", "FETCH_HEAD")

    _operate(repo.checkout, operation)

    reports = json.loads((repo.checkout / MANIFEST).read_text())["reports"]
    assert set(reports) == {"report.json", "published.json"}
    assert not (repo.checkout / WITHHELD_REPORT).exists()
    assert not (repo.checkout / WITHHELD_CHUNK).exists()
    assert (repo.checkout / DATA_DIR / "published.json").exists()


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize(
    "published",
    [
        pytest.param({WITHHELD_CHUNK: "[]\n"}, id="case-chunk"),
        # The name marks nothing; the content does.
        pytest.param({f"{DATA_DIR}/probe.json": _withheld_report(rows=True)}, id="content"),
        pytest.param({f"{DATA_DIR}/probe.json": _populace_uk_report()}, id="populace-uk"),
        pytest.param({WITHHELD_REPORT: _withheld_report(rows=True)}, id="report-rows"),
        pytest.param(
            {
                f"{DATA_DIR}/overview.json": json.dumps(
                    {
                        "reports": [
                            {"file": "probe-efrs.json", "errors": [{"case_id": "x"}]}
                        ]
                    }
                )
                + "\n"
            },
            id="overview-entry",
        ),
        pytest.param(
            {MANIFEST: json.dumps({"reports": ["probe-efrs.json"]}) + "\n"},
            id="manifest-without-report",
        ),
    ],
)
def test_reader_and_producer_refuse_published_withheld_records(repo, operation, published):
    seed_data(repo, published)
    before = _checkout_state(repo.checkout)

    with pytest.raises(data.DataError, match="records stay out of public data"):
        _operate(repo.checkout, operation)

    assert _checkout_state(repo.checkout) == before
    for path in published:
        assert not (repo.checkout / path).exists()


@pytest.mark.parametrize("operation", OPERATIONS)
def test_a_row_free_withheld_report_is_still_published(repo, operation):
    """The rule withholds records, not a population's aggregates."""
    seed_data(
        repo,
        {
            MANIFEST: json.dumps({"reports": ["probe-efrs.json"]}) + "\n",
            WITHHELD_REPORT: _withheld_report(rows=False),
        },
    )

    _operate(repo.checkout, operation)

    assert json.loads((repo.checkout / WITHHELD_REPORT).read_text())["mismatches"] == []


def test_publish_refuses_a_candidate_with_withheld_records(repo):
    data.prepare(repo.checkout)
    chunk = repo.checkout / WITHHELD_CHUNK
    chunk.parent.mkdir(parents=True)
    chunk.write_text("[]\n")

    with pytest.raises(data.DataError, match="records stay out of public data"):
        data.publish(repo.checkout, group="dashboard", message="data: refresh")

    assert git(repo.origin, "show-ref", "--verify", data.DATA_REF, check=False) == ""
    assert git(repo.checkout, "rev-parse", "HEAD") == repo.main


@pytest.mark.parametrize(
    "published",
    [
        pytest.param({WITHHELD_CHUNK: "[]\n"}, id="case-chunk"),
        pytest.param({f"{DATA_DIR}/probe.json": _withheld_report(rows=True)}, id="content"),
        pytest.param({f"{DATA_DIR}/probe.json": _populace_uk_report()}, id="populace-uk"),
    ],
)
def test_snapshot_refuses_a_candidate_with_withheld_records(repo, published):
    """The bot publisher binds its tree with ``snapshot`` and pushes it itself.

    commit_refreshed_report.sh copies bundle files and rewrites derived
    artifacts after ``prepare``, then commits and pushes without
    ``publish()``; ``snapshot`` is the one step every route runs.
    """
    data.prepare(repo.checkout)
    snapshot = repo.checkout / data.SNAPSHOT_PATH
    before = snapshot.read_bytes() if snapshot.exists() else None
    for path, text in published.items():
        target = repo.checkout / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    with pytest.raises(data.DataError, match="records stay out of public data"):
        data.write_snapshot(repo.checkout)

    assert (snapshot.read_bytes() if snapshot.exists() else None) == before


def test_withheld_record_problems_name_each_path(repo):
    tree = git(repo.checkout, "write-tree")
    assert data._withheld_record_problems(repo.checkout, tree) == []
    commit(
        repo.checkout,
        {
            WITHHELD_CHUNK: "[]\n",
            WITHHELD_REPORT: _withheld_report(rows=True),
            MANIFEST: json.dumps({"reports": ["probe-efrs.json", "absent-efrs.json"]})
            + "\n",
        },
    )

    problems = data._withheld_record_problems(repo.checkout, "HEAD")

    assert len(problems) == 3
    assert any(WITHHELD_CHUNK in problem for problem in problems)
    assert any(WITHHELD_REPORT in problem and "mismatches" in problem for problem in problems)
    assert any("absent-efrs.json" in problem for problem in problems)


GB_OVERRIDE = {
    "country": "gb",
    "source": "local-override",
    "path": "/data/override.h5",
    "sha256": "0" * 12,
}


def _gb_override_report() -> str:
    """A neutral-named report marked only by a gb local-override identity.

    None of "frs", "family", "populace", '"uk"' or a \\u00 escape: the
    round-2 review's candidate the old git-grep prefilter skipped.
    """
    return json.dumps(
        {
            "suite": "probe",
            "dataset_identity": {
                "country": "gb",
                "source": "local-override",
                "path": "/data/override.h5",
                "sha256": "0" * 12,
            },
            "mismatches": [{"case_id": "person_1", "left": 0.0, "right": 1.0}],
        }
    ) + "\n"


def _native_divergence_report() -> str:
    """A withheld report whose only rows are the bridge's native oracle divergences."""
    return json.dumps(
        {
            "suite": "probe-efrs",
            "population": "enhanced-frs",
            "mismatches": [],
            "oracle_divergence_count": 1,
            "oracle_divergences": [
                {
                    "surface": "probe",
                    "entity_id": "1",
                    "output": "probe",
                    "axiom": 0.0,
                    "policyengine": 1.0,
                    "diff": -1.0,
                    "reason": "probe",
                    "issue_url": "https://example.invalid/1",
                }
            ],
        }
    ) + "\n"


@pytest.mark.parametrize(
    ("path", "text", "key"),
    [
        pytest.param(f"{DATA_DIR}/probe.json", _gb_override_report(), "mismatches", id="gb-override"),
        pytest.param(
            f"{DATA_DIR}/probe-native.json",
            _native_divergence_report(),
            "oracle_divergences",
            id="native-divergences",
        ),
        # A report with no population label whose suite marks it.
        pytest.param(
            f"{DATA_DIR}/probe-suite.json",
            json.dumps({"suite": "uk-efrs-probe", "errors": [{"case_id": "1"}]}) + "\n",
            "errors",
            id="suite-name",
        ),
        # A neutral report under an FRS-named directory (verifier T4).
        pytest.param(
            f"{DATA_DIR}/uk-efrs/probe.json",
            json.dumps({"suite": "probe", "mismatches": [{"case_id": "1"}]}) + "\n",
            "mismatches",
            id="directory-name",
        ),
        # Rows keyed by a chunk-style id (verifier T5).
        pytest.param(
            f"{DATA_DIR}/probe-id.json",
            json.dumps({"suite": "probe", "cases": [{"id": "uk-efrs-person_1"}]}) + "\n",
            "cases",
            id="row-id",
        ),
        # A row-level dataset block (verifier T12).
        pytest.param(
            f"{DATA_DIR}/probe-row.json",
            json.dumps(
                {"suite": "probe", "mismatches": [{"case_id": "1", "dataset_identity": GB_OVERRIDE}]}
            )
            + "\n",
            "mismatches",
            id="row-dataset-identity",
        ),
    ],
)
def test_guard_parses_every_report_and_reads_native_divergences(repo, path, text, key):
    commit(repo.checkout, {path: text})

    problems = data._withheld_record_problems(repo.checkout, "HEAD")

    assert problems == [f"{path}: record-level {key} of a withheld population"]
    with pytest.raises(data.DataError, match="records stay out of public data"):
        data._guard_withheld_records(repo.checkout, "HEAD")


NEUTRAL_CASES = f"{DATA_DIR}/cases/probe"


def _commit_bytes(checkout: Path, files: dict[str, bytes]) -> None:
    for name, content in files.items():
        path = checkout / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    commit(checkout, {})


# One invalid UTF-8 byte: a strict parse fails, a browser reads the rows.
_INVALID_UTF8_REPORT = _gb_override_report().encode().replace(b'"person_1"', b'"person_1\xff"')
_HUGE_NUMBER = b"9" * 5000  # past Python's integer digit limit; JSON.parse reads it


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        # Verifier probe u1.
        pytest.param(
            {f"{DATA_DIR}/probe.json": _INVALID_UTF8_REPORT},
            [f"{DATA_DIR}/probe.json: record-level mismatches of a withheld population"],
            id="invalid-utf8",
        ),
        pytest.param(
            {f"{DATA_DIR}/probe.json": b"\xef\xbb\xbf" + _INVALID_UTF8_REPORT},
            [f"{DATA_DIR}/probe.json: record-level mismatches of a withheld population"],
            id="bom-and-invalid-utf8",
        ),
        # Only this parser's limits stop these: refused whatever the name.
        pytest.param(
            {f"{DATA_DIR}/probe.json": b'{"suite": "probe", "n": ' + _HUGE_NUMBER + b"}"},
            [f"{DATA_DIR}/probe.json: JSON the record-level rule cannot parse to clear"],
            id="huge-number",
        ),
        pytest.param(
            {f"{DATA_DIR}/probe.json": b"[" * 100_000 + b"]" * 100_000},
            [f"{DATA_DIR}/probe.json: JSON the record-level rule cannot parse to clear"],
            id="deep-nesting",
        ),
        pytest.param(
            {f"{NEUTRAL_CASES}/chunk-0.json": b'[{"id": "1", "n": ' + _HUGE_NUMBER + b"}]"},
            [
                f"{NEUTRAL_CASES}/chunk-0.json: JSON the record-level rule cannot parse to clear",
                f"{NEUTRAL_CASES}/chunk-0.json: case artifacts of a withheld population",
            ],
            id="case-chunk-huge-number",
        ),
        # Even a neutral name must not clear an unreadable publication file.
        pytest.param(
            {f"{DATA_DIR}/probe.json": b"placeholder text\n"},
            [f"{DATA_DIR}/probe.json: JSON the record-level rule cannot parse to clear"],
            id="plain-text",
        ),
        pytest.param(
            {f"{DATA_DIR}/probe-efrs.json": b"placeholder text\n"},
            [f"{DATA_DIR}/probe-efrs.json: JSON the record-level rule cannot parse to clear"],
            id="plain-text-withheld-name",
        ),
    ],
)
def test_guard_parses_a_blob_as_a_browser_decodes_it(repo, files, expected):
    _commit_bytes(repo.checkout, files)

    assert data._withheld_record_problems(repo.checkout, "HEAD") == expected


NEUTRAL_CHUNK = {f"{NEUTRAL_CASES}/chunk-0.json": json.dumps([{"id": "1", "m": []}]) + "\n"}


def _row_free_report(suite: str, **fields) -> str:
    """A report whose rows a writer already emptied: only its payload marks it."""
    return json.dumps(
        {"suite": suite, "mismatches": [], "record_level_rows_withheld": True, **fields}
    ) + "\n"


@pytest.mark.parametrize(
    "files",
    [
        # A chunk row whose case id the enhanced-FRS adapter wrote.
        pytest.param(
            {
                f"{NEUTRAL_CASES}/index.json": json.dumps({"suite": "probe", "count": 1}) + "\n",
                f"{NEUTRAL_CASES}/chunk-0.json": json.dumps(
                    [{"id": "uk-efrs-person_1", "h": {}, "m": [], "r": None}]
                )
                + "\n",
            },
            id="chunk-case-id",
        ),
        # A chunk row carrying population metadata.
        pytest.param(
            {
                f"{NEUTRAL_CASES}/chunk-0.json": json.dumps(
                    [{"id": "1", "metadata": {"population": "enhanced-frs"}, "m": []}]
                )
                + "\n",
            },
            id="chunk-metadata",
        ),
        # An index naming a withheld suite marks its neutral directory.
        pytest.param(
            {
                f"{NEUTRAL_CASES}/index.json": json.dumps(
                    {"suite": "uk-tax-benefits-efrs", "count": 1}
                )
                + "\n",
                f"{NEUTRAL_CASES}/chunk-0.json": json.dumps([{"id": "1", "m": []}]) + "\n",
            },
            id="index-suite",
        ),
        # Verifier probe c4: a neutral directory and index of a suite whose
        # row-free report is withheld only by its gb local-override payload.
        pytest.param(
            {
                f"{DATA_DIR}/probe.json": _row_free_report(
                    "probe", dataset_identity=GB_OVERRIDE
                ),
                f"{NEUTRAL_CASES}/index.json": json.dumps({"suite": "probe", "count": 1})
                + "\n",
                **NEUTRAL_CHUNK,
            },
            id="report-payload-suite",
        ),
        # The same, matched by the index's source report file name alone.
        pytest.param(
            {
                f"{DATA_DIR}/axiom-probe-full.json": _row_free_report(
                    "probe-full", dataset_identity=GB_OVERRIDE
                ),
                f"{NEUTRAL_CASES}/index.json": json.dumps(
                    {"suite": "probe", "count": 1, "source": "axiom-probe-full.json"}
                )
                + "\n",
                **NEUTRAL_CHUNK,
            },
            id="report-payload-source",
        ),
        # An overview entry withheld by its payload marks the directory too.
        pytest.param(
            {
                f"{DATA_DIR}/overview.json": json.dumps(
                    {
                        "reports": [
                            {"file": "probe.json", "suite": "probe", "mismatches": [],
                             "dataset_identity": GB_OVERRIDE}
                        ]
                    }
                )
                + "\n",
                **NEUTRAL_CHUNK,
            },
            id="overview-entry-payload",
        ),
        # Verifier probe c5: the suite's affected-map entry names an FRS config.
        pytest.param(
            {
                "comparisons/affected_map.json": json.dumps(
                    {
                        "suites": [
                            {
                                "suite": "probe",
                                "report": "probe.json",
                                "source": "comparisons/probe-efrs.yaml",
                            }
                        ]
                    }
                )
                + "\n",
                f"{NEUTRAL_CASES}/index.json": json.dumps({"suite": "probe", "count": 1})
                + "\n",
                **NEUTRAL_CHUNK,
            },
            id="affected-map-config",
        ),
    ],
)
def test_guard_reads_case_chunks_whatever_their_directory_is_called(repo, files):
    commit(repo.checkout, files)

    problems = data._withheld_record_problems(repo.checkout, "HEAD")

    # Only the case files are refused: the row-free report, overview entry
    # and affected map they are judged by may stay published.
    assert problems == [
        f"{path}: case artifacts of a withheld population"
        for path in sorted(files)
        if path.startswith(NEUTRAL_CASES)
    ]


def test_guard_keeps_published_case_chunks(repo):
    commit(
        repo.checkout,
        {
            f"{NEUTRAL_CASES}/index.json": json.dumps(
                {"suite": "probe-ecps", "count": 1, "source": "probe-ecps.json"}
            )
            + "\n",
            f"{NEUTRAL_CASES}/chunk-0.json": json.dumps([{"id": "ecps-1", "m": []}]) + "\n",
            # The suite's own published report and affected-map entry.
            f"{DATA_DIR}/probe-ecps.json": json.dumps(
                {"suite": "probe-ecps", "population": "enhanced-cps",
                 "mismatches": [{"case_id": "ecps-1"}]}
            )
            + "\n",
            "comparisons/affected_map.json": json.dumps(
                {
                    "suites": [
                        {
                            "suite": "probe-ecps",
                            "report": "probe-ecps.json",
                            "source": "comparisons/probe-ecps.yaml",
                        }
                    ]
                }
            )
            + "\n",
        },
    )

    assert data._withheld_record_problems(repo.checkout, "HEAD") == []


MIRRORS = f"{DATA_DIR}/dispositions"


def _mirror(suite: str, cases: list) -> str:
    return json.dumps(
        {
            "suite": suite,
            "updated": "2026-01-01",
            "entries": [{"id": "probe-entry", "mechanism": "probe", "cases": cases}],
        },
        indent=1,
    ) + "\n"


@pytest.mark.parametrize(
    ("files", "mirror"),
    [
        # A selector whose case id the enhanced-FRS adapter wrote.
        pytest.param(
            {f"{MIRRORS}/probe.json": _mirror("probe", ["uk-efrs-person_1"])},
            f"{MIRRORS}/probe.json",
            id="selector-case-id",
        ),
        # A withheld suite's mirror with neutral case ids.
        pytest.param(
            {f"{MIRRORS}/uk-tax-benefits-efrs.json": _mirror("uk-tax-benefits-efrs", ["1"])},
            f"{MIRRORS}/uk-tax-benefits-efrs.json",
            id="suite-name",
        ),
        # A neutral suite whose report in the tree is withheld.
        pytest.param(
            {
                f"{MIRRORS}/probe.json": _mirror("probe", ["1"]),
                f"{DATA_DIR}/probe.json": json.dumps(
                    {"suite": "probe", "population": "enhanced-frs", "mismatches": []}
                )
                + "\n",
            },
            f"{MIRRORS}/probe.json",
            id="suite-report",
        ),
        # A neutral suite whose affected-map entry names an FRS config.
        pytest.param(
            {
                f"{MIRRORS}/probe.json": _mirror("probe", ["1"]),
                "comparisons/affected_map.json": json.dumps(
                    {
                        "suites": [
                            {
                                "suite": "probe",
                                "report": "probe.json",
                                "source": "comparisons/probe-efrs.yaml",
                            }
                        ]
                    }
                )
                + "\n",
            },
            f"{MIRRORS}/probe.json",
            id="affected-map-config",
        ),
    ],
)
def test_guard_refuses_case_selectors_in_a_withheld_suites_mirror(repo, files, mirror):
    commit(repo.checkout, files)

    problems = data._withheld_record_problems(repo.checkout, "HEAD")

    assert problems == [f"{mirror}: per-case selectors of a withheld population"]


def test_guard_keeps_mirrors_without_case_selectors_or_of_published_suites(repo):
    commit(
        repo.checkout,
        {
            # The committed uk-tax-benefits-efrs mirror's shape: no cases.
            f"{MIRRORS}/uk-tax-benefits-efrs.json": _mirror("uk-tax-benefits-efrs", []),
            f"{MIRRORS}/probe-ecps.json": _mirror("probe-ecps", ["ecps-1"]),
        },
    )

    assert data._withheld_record_problems(repo.checkout, "HEAD") == []


# A bare list of rows with neutral case ids and values: only a name marks it.
_LIST_ROWS = json.dumps([{"case_id": "person_1", "left": 0.0, "right": 1.0}]) + "\n"
_LIST_MIRROR = json.dumps([{"id": "probe-entry", "mechanism": "probe", "cases": ["1"]}]) + "\n"


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        # Verifier probe l1: under an FRS-named file.
        pytest.param(
            {f"{DATA_DIR}/probe-efrs.json": _LIST_ROWS},
            [f"{DATA_DIR}/probe-efrs.json: non-empty list of a withheld population"],
            id="list-file-name",
        ),
        # l2: under an FRS-named directory.
        pytest.param(
            {f"{DATA_DIR}/uk-efrs/probe.json": _LIST_ROWS},
            [f"{DATA_DIR}/uk-efrs/probe.json: non-empty list of a withheld population"],
            id="list-directory-name",
        ),
        # l4: a list-shaped mirror of a neutral suite whose row-free report is
        # withheld by its payload.
        pytest.param(
            {
                f"{DATA_DIR}/probe.json": _row_free_report("probe", dataset_identity=GB_OVERRIDE),
                f"{MIRRORS}/probe.json": _LIST_MIRROR,
            },
            [f"{MIRRORS}/probe.json: unreadable disposition mirror of a withheld population"],
            id="list-mirror-withheld-suite",
        ),
        # A list-shaped mirror of a neutral suite whose affected-map entry
        # names an FRS config.
        pytest.param(
            {
                f"{MIRRORS}/probe.json": _LIST_MIRROR,
                "comparisons/affected_map.json": json.dumps(
                    {
                        "suites": [
                            {
                                "suite": "probe",
                                "report": "probe.json",
                                "source": "comparisons/probe-efrs.yaml",
                            }
                        ]
                    }
                )
                + "\n",
            },
            [f"{MIRRORS}/probe.json: unreadable disposition mirror of a withheld population"],
            id="list-mirror-affected-map-config",
        ),
        # Review probe l6: a list-shaped mirror under a neutral name whose
        # entries select uk-efrs- case ids, as a dict mirror's would be refused.
        pytest.param(
            {
                f"{MIRRORS}/probe.json": json.dumps(
                    [{"id": "probe-entry", "mechanism": "probe", "cases": ["uk-efrs-person_1"]}]
                )
                + "\n",
            },
            [f"{MIRRORS}/probe.json: unreadable disposition mirror of a withheld population"],
            id="list-mirror-efrs-case-ids",
        ),
        # Neutral controls: the same shapes under neutral names and a
        # published suite, and an empty list under a withheld name.
        pytest.param({f"{DATA_DIR}/probe.json": _LIST_ROWS}, [], id="list-neutral"),
        pytest.param({f"{MIRRORS}/probe.json": _LIST_MIRROR}, [], id="list-mirror-neutral-case-ids"),
        pytest.param({f"{DATA_DIR}/probe-efrs.json": "[]\n"}, [], id="empty-list-withheld-name"),
        pytest.param(
            {
                f"{DATA_DIR}/probe-ecps.json": json.dumps(
                    {"suite": "probe-ecps", "population": "enhanced-cps",
                     "mismatches": [{"case_id": "ecps-1"}]}
                )
                + "\n",
                f"{MIRRORS}/probe-ecps.json": _LIST_MIRROR,
            },
            [],
            id="list-mirror-published-suite",
        ),
    ],
)
def test_guard_judges_list_documents_by_name_and_suite(repo, files, expected):
    commit(repo.checkout, files)

    assert data._withheld_record_problems(repo.checkout, "HEAD") == expected


def _overview(root: Path, *, check: bool = False) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "scripts/generate_dashboard_overview.py",
            *(["--check"] if check else []),
        ],
        cwd=root,
        text=True,
        capture_output=True,
        timeout=90,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_real_rollout_refresh_survives_an_ordinary_add_suite_pr(tmp_path, monkeypatch):
    """Rebuild the reviewer's cd2ccfc68/fa43e7560 wedge with actual report bytes.

    Git alternates share the existing objects, and one sparse checkout is
    reused by both readers and the publisher. This copies no full corpus.
    """
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")
    monkeypatch.delenv("AXIOM_ORACLES_DATA_SOURCE", raising=False)
    # This October rollout predates the enhanced-FRS withdrawal (#709): its
    # trees still hold the withdrawn case artifacts, which the withheld-record
    # guard refuses. This regression exercises merge and binding only; the
    # guard has its own tests below.
    monkeypatch.setattr(data, "_guard_withheld_records", lambda *_args: None)
    rollout = "cd2ccfc68f3358ec9c3380875da1501535044e74"
    refresh = "fa43e75600799677ec73289b7dcae221390025ae"
    for ref in (rollout, refresh):
        if not git(ROOT, "rev-parse", "--verify", ref, check=False):
            pytest.skip(
                "historical rollout objects are unavailable in this shallow checkout"
            )
    assert git(ROOT, "rev-parse", f"{refresh}^1") == rollout
    common = git(ROOT, "rev-parse", "--path-format=absolute", "--git-common-dir")
    checkout, origin = tmp_path / "checkout", tmp_path / "origin.git"
    git(tmp_path, "clone", "--shared", "--no-checkout", common, str(checkout))
    git(
        checkout,
        "sparse-checkout",
        "set",
        "--no-cone",
        "/scripts/",
        *(f"/{path}" for path in data.DATA_PATHS),
    )
    git(checkout, "checkout", "--detach", refresh)
    _overview(checkout, check=True)
    data.write_snapshot(checkout)
    bound_refresh = commit(checkout, {})
    git(checkout, "checkout", "--detach", rollout)
    original = "axiom-policyengine-ca-snap-ecps.json"
    added = "axiom-policyengine-zz-new-suite.json"
    shutil.copy2(
        checkout / "dashboard/public/data" / original,
        checkout / "dashboard/public/data" / added,
    )
    manifest = json.loads((checkout / MANIFEST).read_text())
    manifest["reports"].append(added)
    (checkout / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n")
    _overview(checkout)
    _overview(checkout, check=True)
    main = commit(checkout, {})
    reviewed_overview = (checkout / OVERVIEW).read_bytes()
    published_overview = subprocess.run(
        ["git", "show", f"{refresh}:{OVERVIEW}"],
        cwd=ROOT,
        capture_output=True,
        check=True,
    ).stdout
    assert reviewed_overview != published_overview
    git(tmp_path, "init", "--bare", str(origin))
    (origin / "objects/info/alternates").write_text(f"{common}/objects\n")
    git(checkout, "remote", "set-url", "origin", str(origin))
    git(
        checkout,
        "push",
        "origin",
        f"{main}:{data.MAIN_REF}",
        f"{bound_refresh}:{data.DATA_REF}",
    )

    # The exact refresh is clean until the ordinary reviewed PR lands.
    refresh_tree = git(checkout, "rev-parse", f"{bound_refresh}^{{tree}}")
    assert data._merge_tree(checkout, rollout, bound_refresh) == refresh_tree
    assert data._reader_merge_tree(checkout, rollout, bound_refresh) == refresh_tree

    git(checkout, "reset", "--hard", rollout)
    data.materialize(checkout)
    _overview(checkout, check=True)
    data._verify_snapshot(checkout, bound_refresh)

    for baseline in (False, True):
        git(checkout, "reset", "--hard", main)
        before = (
            git(checkout, "rev-parse", "HEAD"),
            git(checkout, "write-tree"),
            git(checkout, "status", "--porcelain"),
        )
        if baseline:
            data.materialize(checkout, baseline=baseline)
            assert data._ancestor(
                checkout, bound_refresh, git(checkout, "rev-parse", "HEAD")
            )
        else:
            with pytest.raises(
                data.DataError, match="incompatible oracle-data snapshot"
            ):
                data.materialize(checkout)
            assert (
                git(checkout, "rev-parse", "HEAD"),
                git(checkout, "write-tree"),
                git(checkout, "status", "--porcelain"),
            ) == before
        assert (checkout / OVERVIEW).read_bytes() == reviewed_overview

    data.prepare(checkout, reconcile=True)
    assert (checkout / OVERVIEW).read_bytes() == reviewed_overview
    _overview(checkout)
    _overview(checkout, check=True)
    regenerated = json.loads((checkout / OVERVIEW).read_text())
    assert added in regenerated["sources"]
    assert regenerated["sources"] != json.loads(reviewed_overview)["sources"]

    # This fixture isolates the real overview/merge/binding transaction. Check
    # its gate against exactly the full-scope candidate bytes without copying
    # unrelated source history. The KPI regression tests the full gate clone.
    def verify_overview_candidate(root, tree):
        files = {
            path: identity
            for path, identity in data._tree_identities(
                root, tree, list(data.DATA_PATHS)
            ).items()
            if identity["oid"] is not None
        }
        assert data._worktree_identities(root, list(files)) == files
        _overview(root, check=True)

    monkeypatch.setattr(data, "_verify_publication", verify_overview_candidate)
    assert data.publish(checkout, group="all", message="fixture: automatic reconcile")
    git(checkout, "reset", "--hard", main)
    data.materialize(checkout)
    _overview(checkout, check=True)
    data._verify_snapshot(checkout, git(origin, "rev-parse", data.DATA_REF))
    assert git(origin, "rev-parse", data.MAIN_REF) == main


@pytest.mark.parametrize(
    ("relative", "payload"),
    [
        ("dispositions/probe.json", {"population": "enhanced-frs", "mismatches": [{"id": "1"}]}),
        ("dispositions/nested/probe.json", [{"population": "enhanced-frs",
                                            "mismatches": [{"id": "1"}]}]),
        ("cases/probe/nested/chunk-0.json", [{"suite": "probe-efrs",
                                              "mismatches": [{"id": "1"}]}]),
    ],
)
def test_tree_runs_the_report_pass_in_special_directories(repo, relative, payload):
    path = f"{DATA_DIR}/{relative}"
    commit(repo.checkout, {path: json.dumps(payload)})

    assert f"{path}: record-level mismatches of a withheld population" in (
        data._withheld_record_problems(repo.checkout, "HEAD")
    )


@pytest.mark.parametrize("chunk", ["nested/chunk-efrs.json", "nested/uk-frs/chunk-0.json"])
def test_tree_classifies_the_entire_case_path(repo, chunk):
    path = f"{NEUTRAL_CASES}/{chunk}"
    commit(repo.checkout, {path: '[{"id":"neutral-1"}]'})

    assert data._withheld_record_problems(repo.checkout, "HEAD") == [
        f"{path}: case artifacts of a withheld population"
    ]
