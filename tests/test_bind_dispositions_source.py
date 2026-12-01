"""Binding discovery verifies a slim report's source before using its rows."""

import hashlib
import json

import pytest
import yaml

from scripts import bind_dispositions


@pytest.fixture
def pointed_report(tmp_path, monkeypatch):
    reports = tmp_path / "reports"
    reports.mkdir()
    dashboard = tmp_path / "dashboard" / "public" / "data"
    dashboard.mkdir(parents=True)
    dispositions = tmp_path / "dispositions"
    dispositions.mkdir()
    monkeypatch.setattr(bind_dispositions, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(bind_dispositions, "DASHBOARD_DATA_DIR", dashboard)
    monkeypatch.setattr(bind_dispositions, "DISPOSITIONS_DIR", dispositions)

    suite = "source-taxsim"
    row = {
        "case_id": "case-1",
        "concept": "us:test#income_tax",
        "kind": "amount_difference",
        "left": 10,
        "right": 0,
        "difference": 10,
    }
    full = {
        "suite": suite,
        "engines": {"left": "policyengine", "right": "taxsim"},
        "summary": {"mismatch_count": 1},
        "mismatches": [row],
    }
    source = reports / "full.json"
    source.write_text(json.dumps(full))
    slim = {
        **full,
        "summary": {
            "mismatch_count": 1,
            "dispositioned": {
                "source_report": {
                    "path": "reports/full.json",
                    "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                }
            },
        },
        "mismatches": [],
    }
    slim_path = dashboard / "slim.json"
    slim_path.write_text(json.dumps(slim))
    entry = {
        "id": "taxsim-gap",
        "case_id": row["case_id"],
        "concept": row["concept"],
        "disposition": "upstream_engine_gap",
        "attribution": "taxsim",
        "evidence": {"mechanism": "TAXSIM returns zero for this case."},
        "expires_on_source_change": True,
        "pinned": {"left": row["left"], "right": row["right"]},
        "oracle_binding": {"identity_unrecorded": True},
    }
    ledger = dispositions / f"{suite}.yaml"
    ledger.write_text(yaml.safe_dump({"suite": suite, "entries": [entry]}))
    return suite, source, full, slim_path, slim, ledger


def test_binding_discovery_accepts_verified_source(pointed_report, capsys):
    suite, source, full, _, _, ledger = pointed_report
    before = ledger.read_bytes()

    assert bind_dispositions.resolve_full_report(suite, None) == (source, full)
    assert bind_dispositions.main([suite, "--check"]) == 0
    assert "every binding matches" in capsys.readouterr().out
    assert ledger.read_bytes() == before


@pytest.mark.parametrize("has_other_full_report", [False, True])
def test_binding_check_rejects_source_sha_mismatch(
    pointed_report, capsys, has_other_full_report
):
    suite, _, full, slim_path, slim, ledger = pointed_report
    slim["summary"]["dispositioned"]["source_report"]["sha256"] = "0" * 64
    slim_path.write_text(json.dumps(slim))
    if has_other_full_report:
        (slim_path.parent / "other-full.json").write_text(json.dumps(full))
    before = ledger.read_bytes()

    with pytest.raises(SystemExit, match="source_report.*sha256 mismatch"):
        bind_dispositions.main([suite, "--check"])

    assert "every binding matches" not in capsys.readouterr().out
    assert ledger.read_bytes() == before


def test_binding_discovery_rejects_source_without_sha(pointed_report):
    suite, _, _, slim_path, slim, _ = pointed_report
    del slim["summary"]["dispositioned"]["source_report"]["sha256"]
    slim_path.write_text(json.dumps(slim))

    with pytest.raises(SystemExit, match="needs string `path` and `sha256`"):
        bind_dispositions.resolve_full_report(suite, None)


# --- Populations whose individual records stay out of public data ------------


_GB_OVERRIDE = {"country": "gb", "source": "local-override", "path": "probe.h5"}


def _row(case_id, **extra):
    return {
        "case_id": case_id,
        "concept": "uk:probe#benefit",
        "kind": "amount_difference",
        "left": 1.0,
        "right": 0.0,
        "difference": 1.0,
        **extra,
    }


def _withheld_repo(
    tmp_path,
    monkeypatch,
    suite,
    entries,
    config=None,
    *,
    rows=None,
    report_extra=None,
    report_file="dashboard",
    slim_file=None,
    pointer_path=None,
    extra_files=None,
    raw_files=None,
    links=None,
    root_name="checkout",
):
    """A synthetic checkout holding one FULL ``suite`` report and its dispositions.

    ``report_file`` is the report's path inside the checkout ("dashboard" for
    ``dashboard/public/data/<suite>.json``, None for no report); with
    ``slim_file`` the dashboard holds a slim copy there whose source pointer
    names the full report (at ``pointer_path`` when given, a path that
    ``links`` makes reach it). ``extra_files`` maps more paths inside the
    checkout to JSON documents, ``raw_files`` to bytes, and ``links`` maps
    paths inside it to the checkout path each symlink points at.
    """
    root = tmp_path / root_name
    dashboard = root / "dashboard" / "public" / "data"
    dashboard.mkdir(parents=True)
    dispositions = root / "dispositions"
    dispositions.mkdir()
    if config is not None:
        comparisons = root / "comparisons"
        comparisons.mkdir()
        (comparisons / f"{suite}.yaml").write_text(yaml.safe_dump(config))
    monkeypatch.setattr(bind_dispositions, "REPO_ROOT", root)
    monkeypatch.setattr(bind_dispositions, "DASHBOARD_DATA_DIR", dashboard)
    monkeypatch.setattr(bind_dispositions, "DISPOSITIONS_DIR", dispositions)
    # _config_index caches by directory, and pytest hands a later test the
    # tmp_path name of a passing test it deleted: read this checkout afresh.
    bind_dispositions._config_index.cache_clear()
    rows = [_row("uk-efrs-person_1")] if rows is None else rows
    full = {
        "suite": suite,
        "engines": {"left": "axiom", "right": "policyengine"},
        **(report_extra or {}),
        "summary": {"mismatch_count": len(rows)},
        "mismatches": rows,
    }
    if report_file is not None:
        if report_file == "dashboard":
            report_file = f"dashboard/public/data/{suite}.json"
        report = root / report_file
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(json.dumps(full))
        if slim_file is not None:
            pointer = {
                "path": pointer_path or report_file,
                "sha256": hashlib.sha256(report.read_bytes()).hexdigest(),
            }
            slim = {
                **full,
                "summary": {"mismatch_count": len(rows), "dispositioned": {"source_report": pointer}},
                "mismatches": [],
            }
            (root / slim_file).write_text(json.dumps(slim))
    for name, document in (extra_files or {}).items():
        extra = root / name
        extra.parent.mkdir(parents=True, exist_ok=True)
        extra.write_text(json.dumps(document))
    for name, content in (raw_files or {}).items():
        raw = root / name
        raw.parent.mkdir(parents=True, exist_ok=True)
        raw.write_bytes(content)
    for name, target in (links or {}).items():
        link = root / name
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(root / target)
    ledger = dispositions / f"{suite}.yaml"
    # bind_dispositions.stamp finds an entry by its leading ``- id:`` line.
    ledger.write_text(yaml.safe_dump({"suite": suite, "entries": entries}, sort_keys=False))
    return rows[0] if rows else None, ledger


def _entry(entry_id="probe-entry", **selector):
    return {
        "id": entry_id,
        "concept": "uk:probe#benefit",
        "disposition": "upstream_engine_gap",
        "evidence": {"mechanism": "Probe mechanism."},
        "expires_on_source_change": True,
        **selector,
    }


def _assert_refused(suite, argv, ledger, check):
    before = ledger.read_bytes()

    with pytest.raises(SystemExit) as refused:
        bind_dispositions.main([suite, *argv, *(["--check"] if check else [])])

    message = str(refused.value)
    assert "axiom_oracles/comparison/record_level.py" in message
    assert "probe-entry" in message
    # The message names the entry, never a case id or value.
    assert "person_" not in message
    assert "1.0" not in message
    assert ledger.read_bytes() == before
    return message


@pytest.mark.parametrize(
    ("suite", "config", "selector"),
    [
        # Withheld by its name: a single-row case_id entry would be pinned.
        ("probe-efrs", None, {"case_id": "uk-efrs-person_1"}),
        # Withheld by the config that names it; per-case selectors.
        ("probe", {"population": "enhanced-frs"}, {"case_selector": {"case_ids": ["1"]}}),
        (
            "probe",
            {"runner": {"type": "axiom-encode-uk-efrs-compare"}},
            {"case_selector": {"case_ids_by_output": {"probe": ["1"]}}},
        ),
        # An already pinned entry of a withheld suite.
        ("probe-efrs", None, {"match": {"kind": "amount_difference"}, "pinned": {"left": 1.0}}),
    ],
)
@pytest.mark.parametrize("check", [False, True])
def test_bind_refuses_per_case_values_for_a_withheld_suite(
    tmp_path, monkeypatch, suite, config, selector, check
):
    _, ledger = _withheld_repo(tmp_path, monkeypatch, suite, [_entry(**selector)], config)

    _assert_refused(suite, [], ledger, check)


# Review probes b1-b3 on PR #709: a neutral suite name
# and no config, but the rule withholds the report bind reads values from, or
# an entry's own case id. Each would have pinned that row's left/right.
_NEUTRAL = {"case_id": "person_1"}
# A row-free, not-FULL dashboard copy of suite "probe" over an FRS population.
_SUMMARY_COPY = {
    "suite": "probe",
    "population": "enhanced-frs",
    "summary": {"mismatch_count": 1},
    "mismatches": [],
}
# The same copy as a browser decodes it: behind a byte-order mark, or with
# one byte that is not UTF-8 (replaced on decoding).
_BOM_SUMMARY_COPY = b"\xef\xbb\xbf" + json.dumps(_SUMMARY_COPY).encode()
_INVALID_UTF8_SUMMARY_COPY = (
    json.dumps({**_SUMMARY_COPY, "note": "cafe"}).encode().replace(b'"cafe"', b'"caf\xe9"')
)
_WITHHELD_BY_REPORT = {
    # An entry's uk-efrs- case id, refused before any report is read.
    "entry-case-id": dict(
        selector={"case_id": "uk-efrs-person_1"}, kwargs={"report_file": None}
    ),
    # Another entry's uk-efrs- prefix marks the suite too.
    "entry-prefix": dict(
        selector=_NEUTRAL,
        kwargs={"rows": [_row("person_1")]},
        others=[_entry("prefix-entry", case_selector={"case_id_prefix": "uk-efrs-person_"})],
    ),
    # The report's rows: another row's uk-efrs- case id, a row's dataset block.
    "row-case-id": dict(
        selector=_NEUTRAL, kwargs={"rows": [_row("person_1"), _row("uk-efrs-person_2")]}
    ),
    "row-dataset-identity": dict(
        selector=_NEUTRAL,
        kwargs={"rows": [_row("person_1", dataset_identity=_GB_OVERRIDE)]},
    ),
    # The report's payload: a Populace UK local override, an FRS population.
    "payload": dict(
        selector=_NEUTRAL,
        kwargs={"rows": [_row("person_1")], "report_extra": {"dataset_identity": _GB_OVERRIDE}},
    ),
    "population": dict(
        selector=_NEUTRAL,
        kwargs={"rows": [_row("person_1")], "report_extra": {"population": "enhanced-frs"}},
    ),
    # The dashboard copy's file name.
    "dashboard-file-name": dict(
        selector=_NEUTRAL,
        kwargs={"rows": [_row("person_1")], "report_file": "dashboard/public/data/probe-frs2023.json"},
    ),
    # --report naming a private full report the rule withholds at run time.
    "report-flag-payload": dict(
        selector=_NEUTRAL,
        kwargs={
            "rows": [_row("person_1")],
            "report_extra": {"dataset_identity": _GB_OVERRIDE},
            "report_file": "reports/probe-full.json",
        },
        argv=["--report", "reports/probe-full.json"],
    ),
    "report-flag-directory": dict(
        selector=_NEUTRAL,
        kwargs={"rows": [_row("person_1")], "report_file": "reports/uk-efrs/probe.json"},
        argv=["--report", "reports/uk-efrs/probe.json"],
    ),
    # A slim dashboard copy whose file name is withheld, pointing at a
    # neutral full report; and a neutral slim copy whose source sits under a
    # withheld directory.
    "pointer-slim-name": dict(
        selector=_NEUTRAL,
        kwargs={
            "rows": [_row("person_1")],
            "report_file": "reports/probe-full.json",
            "slim_file": "dashboard/public/data/uk-efrs-probe.json",
        },
    ),
    "pointer-source-directory": dict(
        selector=_NEUTRAL,
        kwargs={
            "rows": [_row("person_1")],
            "report_file": "reports/uk-efrs/probe-full.json",
            "slim_file": "dashboard/public/data/probe.json",
        },
    ),
    # A neutral slim copy whose pointer path is an FRS-named symlink to a
    # neutral full report, or runs through an FRS-named symlinked directory:
    # the pointer's path as given counts, not only its target.
    "pointer-symlink-name": dict(
        selector=_NEUTRAL,
        kwargs={
            "rows": [_row("person_1")],
            "report_file": "reports/probe-full.json",
            "slim_file": "dashboard/public/data/probe.json",
            "pointer_path": "reports/uk-efrs-probe-full.json",
            "links": {"reports/uk-efrs-probe-full.json": "reports/probe-full.json"},
        },
    ),
    "pointer-symlink-dir": dict(
        selector=_NEUTRAL,
        kwargs={
            "rows": [_row("person_1")],
            "report_file": "reports/neutral/probe-full.json",
            "slim_file": "dashboard/public/data/probe.json",
            "pointer_path": "reports/uk-efrs/probe-full.json",
            "links": {"reports/uk-efrs": "reports/neutral"},
        },
    ),
    # Another dashboard copy of the suite, not the one bound against, that
    # the rule withholds (by its population), beside a neutral full copy or
    # a neutral --report file.
    "dashboard-other-copy": dict(
        selector=_NEUTRAL,
        kwargs={"rows": [_row("person_1")], "extra_files": {
            "dashboard/public/data/probe-summary.json": _SUMMARY_COPY,
        }},
    ),
    # The same withheld copy behind a byte-order mark, with an invalid UTF-8
    # byte, or in a subdirectory: the dashboard and the tree guard read each.
    "dashboard-other-copy-bom": dict(
        selector=_NEUTRAL,
        kwargs={"rows": [_row("person_1")], "raw_files": {
            "dashboard/public/data/probe-summary.json": _BOM_SUMMARY_COPY,
        }},
    ),
    "dashboard-other-copy-invalid-utf8": dict(
        selector=_NEUTRAL,
        kwargs={"rows": [_row("person_1")], "raw_files": {
            "dashboard/public/data/probe-summary.json": _INVALID_UTF8_SUMMARY_COPY,
        }},
    ),
    "dashboard-other-copy-nested-dir": dict(
        selector=_NEUTRAL,
        kwargs={"rows": [_row("person_1")], "extra_files": {
            "dashboard/public/data/uk/probe-summary.json": _SUMMARY_COPY,
        }},
    ),
    # A dashboard file no JSON reader decodes may be any suite's copy.
    "dashboard-unreadable-file": dict(
        selector=_NEUTRAL,
        kwargs={"rows": [_row("person_1")], "raw_files": {
            "dashboard/public/data/other.json": b"{not json",
        }},
    ),
    # A dashboard copy that is a symlink under an FRS file name, pointing at
    # a neutral full report: the link's own name counts.
    "dashboard-symlink-name": dict(
        selector=_NEUTRAL,
        kwargs={
            "rows": [_row("person_1")],
            "report_file": "reports/probe-full.json",
            "links": {"dashboard/public/data/probe-frs2023.json": "reports/probe-full.json"},
        },
    ),
    "report-flag-dashboard-copy": dict(
        selector=_NEUTRAL,
        kwargs={
            "rows": [_row("person_1")],
            "report_file": "reports/probe-full.json",
            "extra_files": {"dashboard/public/data/probe.json": _SUMMARY_COPY},
        },
        argv=["--report", "reports/probe-full.json"],
    ),
}


@pytest.mark.parametrize("case", sorted(_WITHHELD_BY_REPORT))
@pytest.mark.parametrize("check", [False, True])
def test_bind_refuses_per_case_values_from_a_withheld_report(
    tmp_path, monkeypatch, case, check
):
    spec = _WITHHELD_BY_REPORT[case]
    entries = [*spec.get("others", []), _entry(**spec["selector"])]
    _, ledger = _withheld_repo(tmp_path, monkeypatch, "probe", entries, **spec["kwargs"])

    message = _assert_refused("probe", spec.get("argv", []), ledger, check)

    assert "prefix-entry" not in message


@pytest.mark.parametrize(
    ("suite", "kwargs", "prefix"),
    [
        ("probe-efrs", {}, "uk-efrs-person_"),
        # A neutral suite whose report the rule withholds by its payload.
        (
            "probe",
            {"rows": [_row("person_1")], "report_extra": {"dataset_identity": _GB_OVERRIDE}},
            "person_",
        ),
    ],
)
def test_bind_stamps_a_prefix_selector_of_a_withheld_suite_without_values(
    tmp_path, monkeypatch, suite, kwargs, prefix
):
    row, ledger = _withheld_repo(
        tmp_path,
        monkeypatch,
        suite,
        [_entry(case_selector={"case_id_prefix": prefix})],
        **kwargs,
    )

    assert bind_dispositions.main([suite]) == 0

    entry = yaml.safe_load(ledger.read_text())["entries"][0]
    assert set(entry["selector_binding"]) == {"units", "rows_sha256"}
    assert "pinned" not in entry
    text = ledger.read_text()
    assert row["case_id"] not in text


# A row-free copy of the published suite behind a byte-order mark, in a
# subdirectory: decoded and read, and not withheld.
_PUBLISHED_COPY = {
    "suite": "probe-ecps",
    "population": "enhanced-cps",
    "summary": {"mismatch_count": 1},
    "mismatches": [],
}


@pytest.mark.parametrize(
    ("argv", "raw_files"),
    [
        ([], None),
        (["--report", "reports/probe-ecps.json"], None),
        (
            [],
            {
                "dashboard/public/data/ecps/probe-ecps-summary.json": (
                    b"\xef\xbb\xbf" + json.dumps(_PUBLISHED_COPY).encode()
                )
            },
        ),
    ],
    ids=["dashboard", "report-flag", "dashboard-bom-nested-copy"],
)
def test_bind_still_pins_a_published_suites_case_id_entry(
    tmp_path, monkeypatch, argv, raw_files
):
    # A checkout directory whose name carries an FRS-like token: only the
    # path inside the checkout is read.
    row, ledger = _withheld_repo(
        tmp_path,
        monkeypatch,
        "probe-ecps",
        [_entry(case_id="ecps-person_1")],
        rows=[_row("ecps-person_1")],
        report_file="reports/probe-ecps.json" if argv else "dashboard",
        raw_files=raw_files,
        root_name="probe-efrs-checkout",
    )

    assert bind_dispositions.main(["probe-ecps", *argv]) == 0

    entry = yaml.safe_load(ledger.read_text())["entries"][0]
    assert entry["pinned"] == {"left": row["left"], "right": row["right"]}


def test_committed_withheld_dispositions_hold_only_prefix_selectors():
    """dispositions/uk-tax-benefits-efrs.yaml, and any other withheld suite's.

    A suite is withheld here as bind_dispositions.main refuses it: by its
    name, a config, an entry's case id, or a committed dashboard copy.
    """
    root = bind_dispositions.REPO_ROOT
    efrs = yaml.safe_load((root / "dispositions" / "uk-tax-benefits-efrs.yaml").read_text())
    assert bind_dispositions.suite_withholds_records("uk-tax-benefits-efrs")
    assert efrs["entries"]
    for entry in efrs["entries"]:
        assert set(entry["case_selector"]) == {"case_id_prefix"}, entry["id"]
        assert "case_id" not in entry and "pinned" not in entry, entry["id"]
    assert bind_dispositions.per_case_entries(efrs["entries"]) == []
    dashboard_copies: dict[str, list] = {}
    unreadable = []
    for path, report in bind_dispositions._dashboard_documents():
        if report is None:
            unreadable.append(path.relative_to(root).as_posix())
        elif isinstance(report, dict) and isinstance(report.get("suite"), str):
            dashboard_copies.setdefault(report["suite"], []).append((path, report))
    # main counts a dashboard file it cannot read as a withheld copy of every
    # suite, so the committed tree holds none.
    assert unreadable == []
    withheld, published_with_pins = [], 0
    for ledger in sorted((root / "dispositions").glob("*.yaml")):
        entries = (yaml.safe_load(ledger.read_text()) or {}).get("entries") or []
        if bind_dispositions.suite_withholds_records(ledger.stem, entries) or any(
            bind_dispositions.bound_report_withholds_records(path, report)
            for path, report in dashboard_copies.get(ledger.stem, ())
        ):
            withheld.append(ledger.stem)
            assert bind_dispositions.per_case_entries(entries) == [], ledger.stem
        elif bind_dispositions.per_case_entries(entries):
            published_with_pins += 1
    assert "uk-tax-benefits-efrs" in withheld
    # Published suites keep their case_id entries (no false positives).
    assert published_with_pins > 0


@pytest.mark.parametrize(
    ("pointer", "source", "extra_directory"),
    [
        ("reports/uk-efrs/../source.json", "reports/source.json", "reports/uk-efrs"),
        ("reports/alias.json", "reports/uk-efrs/source.json", None),
    ],
    ids=["lexical-dot-dot", "resolved-target"],
)
def test_explicit_bind_checks_matching_slim_copy_source(tmp_path, monkeypatch, pointer, source,
                                                     extra_directory):
    _, ledger = _withheld_repo(
        tmp_path, monkeypatch, "probe", [_entry(case_id="neutral-1")],
        rows=[_row("neutral-1")], report_file=source,
        slim_file="dashboard/public/data/probe.json", pointer_path=pointer,
        links={pointer: source} if extra_directory is None else {},
        extra_files={
            "reports/explicit.json": {
                "suite": "probe", "engines": {"left": "axiom", "right": "policyengine"},
                "summary": {"mismatch_count": 1}, "mismatches": [_row("neutral-1")],
            },
        },
    )
    if extra_directory:
        (ledger.parents[1] / extra_directory).mkdir()
    before = ledger.read_bytes()
    with pytest.raises(SystemExit, match="individual records stay out"):
        bind_dispositions.main(["probe", "--report", "reports/explicit.json"])
    assert ledger.read_bytes() == before


def test_bind_accepts_a_readable_json_null_in_dashboard_data(tmp_path, monkeypatch):
    _, ledger = _withheld_repo(
        tmp_path, monkeypatch, "probe", [_entry(case_id="neutral-1")],
        rows=[_row("neutral-1")], extra_files={"dashboard/public/data/scalar.json": None},
    )

    assert bind_dispositions.main(["probe"]) == 0
    assert "pinned" in yaml.safe_load(ledger.read_text())["entries"][0]
