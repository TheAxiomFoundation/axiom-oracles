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


def _withheld_repo(tmp_path, monkeypatch, suite, entries, config=None):
    dashboard = tmp_path / "dashboard" / "public" / "data"
    dashboard.mkdir(parents=True)
    dispositions = tmp_path / "dispositions"
    dispositions.mkdir()
    if config is not None:
        comparisons = tmp_path / "comparisons"
        comparisons.mkdir()
        (comparisons / f"{suite}.yaml").write_text(yaml.safe_dump(config))
    monkeypatch.setattr(bind_dispositions, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(bind_dispositions, "DASHBOARD_DATA_DIR", dashboard)
    monkeypatch.setattr(bind_dispositions, "DISPOSITIONS_DIR", dispositions)
    row = {
        "case_id": "uk-efrs-person_1",
        "concept": "uk:probe#benefit",
        "kind": "amount_difference",
        "left": 1.0,
        "right": 0.0,
        "difference": 1.0,
    }
    full = {
        "suite": suite,
        "engines": {"left": "axiom", "right": "policyengine"},
        "summary": {"mismatch_count": 1},
        "mismatches": [row],
    }
    (dashboard / f"{suite}.json").write_text(json.dumps(full))
    ledger = dispositions / f"{suite}.yaml"
    # bind_dispositions.stamp finds an entry by its leading ``- id:`` line.
    ledger.write_text(yaml.safe_dump({"suite": suite, "entries": entries}, sort_keys=False))
    return row, ledger


def _entry(**selector):
    return {
        "id": "probe-entry",
        "concept": "uk:probe#benefit",
        "disposition": "upstream_engine_gap",
        "evidence": {"mechanism": "Probe mechanism."},
        "expires_on_source_change": True,
        **selector,
    }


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
    before = ledger.read_bytes()

    with pytest.raises(SystemExit) as refused:
        bind_dispositions.main([suite, *(["--check"] if check else [])])

    message = str(refused.value)
    assert "axiom_oracles/comparison/record_level.py" in message
    assert "probe-entry" in message
    # The message names the entry, never a case id or value.
    assert "uk-efrs-person_1" not in message
    assert ledger.read_bytes() == before


def test_bind_stamps_a_prefix_selector_of_a_withheld_suite_without_values(
    tmp_path, monkeypatch
):
    row, ledger = _withheld_repo(
        tmp_path,
        monkeypatch,
        "probe-efrs",
        [_entry(case_selector={"case_id_prefix": "uk-efrs-person_"})],
    )

    assert bind_dispositions.main(["probe-efrs"]) == 0

    entry = yaml.safe_load(ledger.read_text())["entries"][0]
    assert set(entry["selector_binding"]) == {"units", "rows_sha256"}
    assert "pinned" not in entry
    text = ledger.read_text()
    assert row["case_id"] not in text


def test_bind_still_pins_a_published_suites_case_id_entry(tmp_path, monkeypatch):
    row, ledger = _withheld_repo(
        tmp_path, monkeypatch, "probe-ecps", [_entry(case_id="uk-efrs-person_1")]
    )

    assert bind_dispositions.main(["probe-ecps"]) == 0

    entry = yaml.safe_load(ledger.read_text())["entries"][0]
    assert entry["pinned"] == {"left": row["left"], "right": row["right"]}


def test_committed_withheld_dispositions_hold_only_prefix_selectors():
    """dispositions/uk-tax-benefits-efrs.yaml, and any other withheld suite's."""
    root = bind_dispositions.REPO_ROOT
    efrs = yaml.safe_load((root / "dispositions" / "uk-tax-benefits-efrs.yaml").read_text())
    assert bind_dispositions.suite_withholds_records("uk-tax-benefits-efrs")
    assert efrs["entries"]
    for entry in efrs["entries"]:
        assert set(entry["case_selector"]) == {"case_id_prefix"}, entry["id"]
        assert "case_id" not in entry and "pinned" not in entry, entry["id"]
    assert bind_dispositions.per_case_entries(efrs["entries"]) == []
    withheld = [
        path.stem
        for path in sorted((root / "dispositions").glob("*.yaml"))
        if bind_dispositions.suite_withholds_records(path.stem)
    ]
    assert "uk-tax-benefits-efrs" in withheld
    for suite in withheld:
        document = yaml.safe_load((root / "dispositions" / f"{suite}.yaml").read_text())
        assert bind_dispositions.per_case_entries(document.get("entries") or []) == [], suite
