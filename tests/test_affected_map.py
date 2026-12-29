"""Tests for the affected-comparison map generator and selector (O2)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest
from hypothesis import given, settings, strategies as st

from axiom_oracles.provenance import US_STATE_CODES

SCRIPTS = Path(__file__).parents[1] / "scripts"


def _load(name: str):
    module_path = SCRIPTS / name
    spec = importlib.util.spec_from_file_location(name.replace(".py", ""), module_path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


# --- generate_affected_map --------------------------------------------------


def test_repo_from_path_and_prefix():
    gam = _load("generate_affected_map.py")
    assert gam._repo_from_path("$HOME/roots/rulespec-uk") == (
        "TheAxiomFoundation/rulespec-uk"
    )
    assert gam._repo_from_prefix("us") == "TheAxiomFoundation/rulespec-us"
    assert gam._repo_from_prefix("uk") == "TheAxiomFoundation/rulespec-uk"
    # NEGATIVE: a non-rulespec directory contributes no repo.
    assert gam._repo_from_path("$HOME/some/other/dir") is None


def test_dir_alias_collapses_official_uk():
    gam = _load("generate_affected_map.py")
    assert gam._repo_from_path("$HOME/rulespec-uk-official") == (
        "TheAxiomFoundation/rulespec-uk"
    )


def test_generator_and_provenance_share_one_slug_function():
    """The affected-map generator and the report stamper MUST canonicalize
    rulespec slugs identically — otherwise the rerun selector silently fails to
    match a suite to its repo. Proven by them being the same function object.
    """
    gam = _load("generate_affected_map.py")
    from axiom_oracles.provenance import canonical_rulespec_slug

    assert gam._slug is canonical_rulespec_slug
    for name in ("rulespec-us", "rulespec-us-co", "rulespec-uk-official"):
        assert gam._slug(name) == canonical_rulespec_slug(name)


def test_concept_prefix_without_colon_yields_no_repo():
    """NEGATIVE: a colonless concept must not mint a garbage rulespec slug."""
    gam = _load("generate_affected_map.py")
    assert gam._concept_prefix("co_tanf_benefit") is None
    repos = gam.repos_for_registry_config(
        {
            "name": "x",
            "runner": {
                "type": "axiom-oracles-compare",
                "parameters": {"concepts": ["co_tanf_benefit"]},
            },
        }
    )
    assert repos == set()


def test_concept_prefix_maps_to_repo():
    gam = _load("generate_affected_map.py")
    repos = gam.repos_for_registry_config(
        {
            "name": "co-tanf-ecps",
            "runner": {
                "type": "axiom-oracles-compare",
                "parameters": {
                    "concepts": ["us-co:policies/cdhs/colorado-works#co_tanf_benefit"],
                },
            },
        }
    )
    # The state layer is rulespec-us/us-co; rulespec-us-co is archived.
    assert repos == {"TheAxiomFoundation/rulespec-us"}


def test_direct_oracle_baseline_has_no_rulespec_dependency():
    """A EUROMOD↔GETTSIM baseline names DE concepts but runs no RuleSpec."""

    gam = _load("generate_affected_map.py")
    repos = gam.repos_for_registry_config(
        {
            "name": "de-worker-dual-oracle",
            "runner": {
                "type": "gettsim-synthetic-compare",
                "parameters": {
                    "concepts": [
                        "de:policies/worker_dual_oracle_baseline#kindergeld_monthly"
                    ],
                },
            },
        }
    )

    assert repos == set()


def test_snap_encoder_lane_maps_state_and_federal_to_the_monorepo():
    """The bridge reads the state program from rulespec-us/us-<st> and the
    federal chain from rulespec-us/us, so the lane depends on rulespec-us
    alone (bridges/snap_populace.resolve_program_path)."""
    gam = _load("generate_affected_map.py")
    repos = gam.repos_for_registry_config(
        {
            "name": "ca-snap-ecps",
            "runner": {
                "type": "axiom-encode-snap-ecps-compare",
                "parameters": {"jurisdiction": "us-ca"},
            },
        }
    )
    assert repos == {"TheAxiomFoundation/rulespec-us"}


def test_build_map_is_deterministic_and_check_passes():
    gam = _load("generate_affected_map.py")
    first = json.dumps(gam.build_map(), indent=2)
    second = json.dumps(gam.build_map(), indent=2)
    assert first == second
    # The committed file must already be current (CI runs --check).
    committed = gam.OUTPUT_PATH.read_text()
    assert committed == first + "\n"


def test_campaign_projection_suite_is_manual_and_rulespec_affected():
    gam = _load("generate_affected_map.py")
    entries = gam.campaign_projection_suite_entries(
        {
            "rulespec_repos": ["TheAxiomFoundation/rulespec-us"],
            "suites": [
                {
                    "suite": "ct-income-tax-populace",
                    "report": "axiom-policyengine-ct-income-tax-populace.json",
                },
                {
                    "suite": "ga-income-tax-populace",
                    "report": "axiom-policyengine-ga-income-tax-populace.json",
                },
                {
                    "suite": "ms-income-tax-populace",
                    "report": "axiom-policyengine-ms-income-tax-populace.json",
                }
            ],
        },
        Path("state-income-tax-populace.yaml"),
    )

    assert entries == [
        {
            "suite": "ct-income-tax-populace",
            "name": None,
            "report": "axiom-policyengine-ct-income-tax-populace.json",
            "repos": ["TheAxiomFoundation/rulespec-us"],
            "source": "comparisons/state-income-tax-populace.yaml",
        },
        {
            "suite": "ga-income-tax-populace",
            "name": None,
            "report": "axiom-policyengine-ga-income-tax-populace.json",
            "repos": ["TheAxiomFoundation/rulespec-us"],
            "source": "comparisons/state-income-tax-populace.yaml",
        },
        {
            "suite": "ms-income-tax-populace",
            "name": None,
            "report": "axiom-policyengine-ms-income-tax-populace.json",
            "repos": ["TheAxiomFoundation/rulespec-us"],
            "source": "comparisons/state-income-tax-populace.yaml",
        },
    ]


def test_check_detects_drift(tmp_path, monkeypatch, capsys):
    """NEGATIVE: a stale committed map makes --check fail."""
    gam = _load("generate_affected_map.py")
    stale = tmp_path / "affected_map.json"
    stale.write_text('{"schema": "wrong", "suites": []}\n')
    monkeypatch.setattr(gam, "OUTPUT_PATH", stale)
    monkeypatch.setattr("sys.argv", ["generate_affected_map.py", "--check"])
    assert gam.main() == 1
    assert "stale" in capsys.readouterr().err


def test_parameter_suite_entries_use_file_prefix():
    gam = _load("generate_affected_map.py")
    entries = gam.parameter_suite_entries(
        {
            "suites": [
                {
                    "suite": "ga-health-thresholds",
                    "comparisons": [
                        {"file": "us-ga/policies/cms/x.yaml"},
                        {"file": "us-ga/policies/cms/y.yaml"},
                    ],
                }
            ]
        }
    )
    # run_parameter_comparisons.py reads `git show origin/main:us-ga/...` from
    # the ~/rulespec-us checkout: the file prefix is a monorepo directory.
    assert entries[0]["repos"] == ["TheAxiomFoundation/rulespec-us"]
    assert entries[0]["report"] == "axiom-policyengine-ga-health-thresholds.json"


# --- absorbed state repos: nothing mapped may be archived --------------------
#
# Regression fixtures from the author's reported 2026-09-24 GitHub query
# (`gh repo list TheAxiomFoundation --json name,isArchived`) and 404 responses.
# The source captures are not retained here, so these tests do not establish
# current API status or archive dates. A 404 does not prove a repository never
# existed. Frozen standalone SHAs and unreadable dependencies cannot establish
# freshness against the country rules the harness reads.
ARCHIVED_RULESPEC_REPOS = frozenset(
    {f"rulespec-us-{st}" for st in (
        "al ar az ca co de fl ga id ma md nc nh ny ok sc tn tx".split()
    )}
    | {
        "rulespec-uk-kingston-upon-thames",
        "rulespec-tz-znz",
        "rulespec-compile",
        "rulespec-syntax",
        "rulespec-validators",
    }
)
UNREADABLE_STATE_RULESPEC_REPOS = frozenset(
    f"rulespec-us-{st}" for st in "ak hi ia ks me mi mn or ut wa".split()
)
COUNTRY_MONOREPO = r"TheAxiomFoundation/rulespec-[a-z]{2}"


def _all_mapped_repos() -> dict[str, set[str]]:
    """Every repo each committed map/freshness entry names, by source."""
    root = Path(__file__).parents[1]
    affected_map = json.loads((root / "comparisons" / "affected_map.json").read_text())
    freshness = json.loads(
        (root / "dashboard" / "public" / "data" / "freshness.json").read_text()
    )
    gam = _load("generate_affected_map.py")
    return {
        "comparisons/affected_map.json": {
            repo for entry in affected_map["suites"] for repo in entry["repos"]
        },
        "build_map()": {
            repo for entry in gam.build_map()["suites"] for repo in entry["repos"]
        },
        "freshness.json affected_repos": {
            repo
            for suite in freshness["suites"]
            for repo in suite.get("affected_repos") or []
        },
    }


def test_no_mapped_repo_is_archived_or_missing():
    """NEGATIVE: reject the archived/unreadable regression names."""
    import re

    for source, repos in _all_mapped_repos().items():
        assert repos, f"{source} names no repos at all"
        names = {repo.split("/", 1)[1] for repo in repos}
        assert not names & ARCHIVED_RULESPEC_REPOS, (
            f"{source} maps suites to archived repos "
            f"{sorted(names & ARCHIVED_RULESPEC_REPOS)}"
        )
        assert not names & UNREADABLE_STATE_RULESPEC_REPOS, (
            f"{source} maps suites to unreadable repository names "
            f"{sorted(names & UNREADABLE_STATE_RULESPEC_REPOS)}"
        )
        # Positive form: every mapped repo is a country monorepo, so a new
        # sub-jurisdiction name (the shape absorption retired) fails here
        # before anyone lists it. A country repo archived later is
        # flagged live by the affected-rerun workflow's GitHub API check.
        offenders = sorted(r for r in repos if not re.fullmatch(COUNTRY_MONOREPO, r))
        assert not offenders, f"{source}: {offenders} are not country monorepos"


def test_every_archived_state_repo_folds_into_the_monorepo():
    """Cover the absorbed/unreadable fixtures; leave other archived fixtures
    alone, so a suite naming one still trips the guard above."""
    gam = _load("generate_affected_map.py")
    from axiom_oracles.provenance import ABSORBED_RULESPEC_REPOS, US_STATE_CODES

    absorbed = {
        name for name in ARCHIVED_RULESPEC_REPOS if name.startswith("rulespec-us-")
    } | {"rulespec-uk-kingston-upon-thames"}
    for name in absorbed | UNREADABLE_STATE_RULESPEC_REPOS:
        assert name in ABSORBED_RULESPEC_REPOS, name
    for name in ARCHIVED_RULESPEC_REPOS - absorbed:
        assert name not in ABSORBED_RULESPEC_REPOS, name
        assert gam._slug(name) == f"TheAxiomFoundation/{name}"
    # All 50 states and DC, through the prefix and path signals.
    assert len(US_STATE_CODES) == 51
    for code in US_STATE_CODES:
        assert gam._repo_from_prefix(f"us-{code}") == "TheAxiomFoundation/rulespec-us"
        assert gam._repo_from_path(f"$HOME/.axiom-oracles/roots/rulespec-us-{code}") == (
            "TheAxiomFoundation/rulespec-us"
        )
    assert gam._repo_from_prefix("uk-kingston-upon-thames") == (
        "TheAxiomFoundation/rulespec-uk"
    )
    # A declared remote is kept as-is, like the stamper keeps a git remote: a
    # harness cloning it reads the archived repo, so the map says so and
    # test_no_mapped_repo_is_archived_or_missing fails the commit.
    assert gam._repo_from_remote(
        "https://github.com/TheAxiomFoundation/rulespec-us-co.git"
    ) == "TheAxiomFoundation/rulespec-us-co"


@pytest.mark.parametrize(
    "suite",
    [
        # parameter suites: `git show origin/main:us-<st>/...` from ~/rulespec-us
        "ga-health-thresholds",
        "hi-income-tax-parameters",  # an unreadable standalone-name fixture
        # composed TANF programs over $HOME/rulespec-us
        "al-tanf-ecps",
        "ca-tanf-ecps",
        "co-tanf-ecps",
        "de-tanf-ecps",
        "ga-tanf-ecps",
        "az-tanf-ecps",
        "ks-tanf-ecps",
        "mn-tanf-ecps",
        "ny-tanf-ecps",
        "wa-tanf-ecps",
        # encoder SNAP lane: program read from rulespec-us/us-<st>
        "co-snap-ecps",
        "or-snap-ecps",
        "ut-snap-ecps",
        # SNAP QC: one overlay built from a rulespec-us root
        "co-snap-qc",
        "tx-snap-qc",
    ],
)
def test_state_suites_depend_on_the_monorepo_alone(suite):
    gam = _load("generate_affected_map.py")
    entries = {e["suite"]: e for e in gam.build_map()["suites"]}
    assert entries[suite]["repos"] == ["TheAxiomFoundation/rulespec-us"]


def test_roots_based_tanf_suites_read_the_monorepo_checkout():
    """The five TANF suites that composed from rsync'd
    ~/.axiom-oracles/roots/rulespec-us-<st> copies read ~/rulespec-us like the
    rest of the state TANF lane, so their report provenance records the
    monorepo checkout that ran (with its SHA), not a no-.git copy."""
    import yaml

    root = Path(__file__).parents[1]
    for state in ("al", "ca", "co", "de", "ga", "az", "ks", "mn", "ny", "wa"):
        config = yaml.safe_load(
            (root / "comparisons" / f"{state}-tanf-ecps.yaml").read_text()
        )
        params = config["runner"]["parameters"]
        assert params["rulespec_roots"] == ["$HOME/rulespec-us"], state
        assert params["axiom_rulespec_repo_roots"] == "$HOME/rulespec-us", state
        assert "rulespec-us-" not in config["description"], state


# --- select_affected_suites -------------------------------------------------

AFF_MAP = {
    "suites": [
        {"suite": "s1", "name": "s1", "repos": ["owner/rulespec-us"]},
        {
            "suite": "s2",
            "name": "s2",
            "repos": ["owner/rulespec-us", "owner/rulespec-us-co"],
        },
        {"suite": "no-repos", "name": "no-repos", "repos": []},
    ]
}


def _report(suite, rulespecs):
    return {"suite": suite, "provenance": {"rulespecs": rulespecs}}


def test_selector_skips_fresh_suite():
    sel = _load("select_affected_suites.py")
    heads = {"owner/rulespec-us": "aaa"}
    reports = {"s1": _report("s1", [{"repo": "owner/rulespec-us", "sha": "aaa"}])}
    selected = sel.select(AFF_MAP, heads, reports)
    # s1 is fresh (SHA matches HEAD); no-repos is unmapped; s2 has no report.
    names = {s["suite"] for s in selected}
    assert "s1" not in names
    assert "s2" in names  # missing report → selected


def test_selector_selects_moved_sha():
    """NEGATIVE (staleness): a moved rules SHA forces a rerun."""
    sel = _load("select_affected_suites.py")
    heads = {"owner/rulespec-us": "bbb"}
    reports = {"s1": _report("s1", [{"repo": "owner/rulespec-us", "sha": "aaa"}])}
    selected = sel.select(AFF_MAP, heads, reports)
    s1 = next(s for s in selected if s["suite"] == "s1")
    assert "aaa" in s1["reason"] and "bbb" in s1["reason"]


def test_selector_selects_null_sha():
    sel = _load("select_affected_suites.py")
    heads = {"owner/rulespec-us": "bbb"}
    reports = {"s1": _report("s1", [{"repo": "owner/rulespec-us", "sha": None}])}
    selected = sel.select(AFF_MAP, heads, reports)
    assert any(s["suite"] == "s1" for s in selected)


def test_selector_selects_report_without_provenance():
    sel = _load("select_affected_suites.py")
    reports = {"s1": {"suite": "s1"}}
    selected = sel.select(AFF_MAP, {"owner/rulespec-us": "x"}, reports)
    s1 = next(s for s in selected if s["suite"] == "s1")
    assert "no provenance" in s1["reason"]


def test_selector_unknown_head_does_not_force_rerun():
    """A repo whose HEAD wasn't resolved must not force a spurious rerun."""
    sel = _load("select_affected_suites.py")
    reports = {"s1": _report("s1", [{"repo": "owner/rulespec-us", "sha": "aaa"}])}
    selected = sel.select(AFF_MAP, {}, reports)  # no heads at all
    assert not any(s["suite"] == "s1" for s in selected)


# --- runnable names: what the rerun matrix may dispatch ----------------------
#
# The 2026-07-20/21 affected reruns crashed ~50 matrix legs with "unknown
# comparison": the matrix dispatched dashboard suite keys (uk-benefit-cap) and
# parameter-lane suite names (ssi-parameters), neither of which
# run_comparison.py knows. The map now records each entry's registry `name`
# (null = not CI-runnable) and the selector dispatches exactly those.


def test_map_registry_entries_carry_their_registry_name(tmp_path, monkeypatch):
    import yaml

    gen = _load("generate_affected_map.py")
    # Dashboard suite key and registry name differ for the ukmod suites —
    # dispatching the suite key is exactly the "unknown comparison" crash.
    # Those suites declare ci: manual (the bare CI legs cannot run UKMOD), so
    # the property is pinned on a dispatchable copy of one.
    config = yaml.safe_load(
        (REPO / "comparisons/uk-benefit-cap-ukmod.yaml").read_text()
    )
    config.pop("ci")
    (tmp_path / "uk-benefit-cap-ukmod.yaml").write_text(yaml.safe_dump(config))
    monkeypatch.setattr(gen, "COMPARISONS_DIR", tmp_path)
    (entry,) = gen.build_map()["suites"]
    assert (entry["suite"], entry["name"]) == ("uk-benefit-cap", "uk-benefit-cap-ukmod")

    monkeypatch.setattr(gen, "COMPARISONS_DIR", REPO / "comparisons")
    entries = {e["suite"]: e for e in gen.build_map()["suites"]}
    # Parameter suites have no registry runner: run_parameter_comparisons.py
    # (manual lane) owns them, so the map must mark them non-dispatchable.
    assert entries["ssi-parameters"]["name"] is None
    assert all("name" in e for e in entries.values())


def test_de_axiom_pair_map_entries_keep_exact_names_and_canonical_reports():
    """The DE pair suites dispatch their registry names, not the shared
    population key, and select freshness from their stable unified records."""

    gen = _load("generate_affected_map.py")
    entries = {entry["suite"]: entry for entry in gen.build_map()["suites"]}
    expected = {
        "de-worker-dual-oracle-axiom-euromod": (
            "comparisons/de-worker-dual-oracle/axiom-euromod.json"
        ),
        "de-worker-dual-oracle-axiom-gettsim": (
            "comparisons/de-worker-dual-oracle/axiom-gettsim.json"
        ),
    }

    for name, report in expected.items():
        entry = entries[name]
        assert entry["name"] == name
        assert entry["source"] == f"comparisons/{name}.yaml"
        assert entry["report"] == report
        assert entry["repos"] == ["TheAxiomFoundation/rulespec-de"]


def test_selector_decisions_carry_the_registry_name():
    sel = _load("select_affected_suites.py")
    amap = {
        "suites": [
            {
                "suite": "uk-benefit-cap",
                "name": "uk-benefit-cap-ukmod",
                "repos": ["owner/rulespec-uk"],
            }
        ]
    }
    selected = sel.select(amap, {"owner/rulespec-uk": "bbb"}, {})
    assert selected[0]["name"] == "uk-benefit-cap-ukmod"


def test_selector_loads_explicit_repo_relative_report(monkeypatch, tmp_path):
    """Canonical comparison records are selector inputs even though they are
    not dashboard reports."""

    sel = _load("select_affected_suites.py")
    repo = tmp_path / "repo"
    dashboard = repo / "dashboard" / "public" / "data"
    canonical = repo / "comparisons" / "de-worker-dual-oracle" / "leg.json"
    dashboard.mkdir(parents=True)
    canonical.parent.mkdir(parents=True)
    canonical.write_text(
        json.dumps(
            {
                "suite": "de-worker-dual-oracle-axiom-euromod",
                "provenance": {
                    "rulespecs": [
                        {
                            "repo": "TheAxiomFoundation/rulespec-de",
                            "sha": "a" * 40,
                        }
                    ]
                },
            }
        )
    )
    monkeypatch.setattr(sel, "REPO_ROOT", repo)
    monkeypatch.setattr(sel, "DASHBOARD_DATA_DIR", dashboard)
    affected_map = {
        "suites": [
            {
                "suite": "de-worker-dual-oracle-axiom-euromod",
                "name": "de-worker-dual-oracle-axiom-euromod",
                "report": "comparisons/de-worker-dual-oracle/leg.json",
                "repos": ["TheAxiomFoundation/rulespec-de"],
            }
        ]
    }

    reports = sel.load_reports(affected_map)

    assert reports["de-worker-dual-oracle-axiom-euromod"]["provenance"] == {
        "rulespecs": [
            {
                "repo": "TheAxiomFoundation/rulespec-de",
                "sha": "a" * 40,
            }
        ]
    }


@pytest.mark.parametrize(
    "unsafe",
    [
        "",
        "/tmp/outside.json",
        "../outside.json",
        "comparisons/../../outside.json",
        17,
    ],
)
def test_selector_rejects_unsafe_or_malformed_report_paths(unsafe):
    sel = _load("select_affected_suites.py")

    with pytest.raises(SystemExit, match="report path"):
        sel._selector_report_path(unsafe)


def test_selector_rejects_report_path_through_escaping_symlink(
    monkeypatch, tmp_path
):
    sel = _load("select_affected_suites.py")
    repo = tmp_path / "repo"
    comparisons = repo / "comparisons"
    outside = tmp_path / "outside"
    comparisons.mkdir(parents=True)
    outside.mkdir()
    (comparisons / "escape").symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(sel, "REPO_ROOT", repo)

    with pytest.raises(SystemExit, match="escapes the repo"):
        sel._selector_report_path("comparisons/escape/record.json")


def test_runnable_names_dispatches_registry_names_not_suite_keys():
    sel = _load("select_affected_suites.py")
    selected = [
        {"suite": "uk-benefit-cap", "name": "uk-benefit-cap-ukmod"},
        {"suite": "s1", "name": "s1"},
        {"suite": "ssi-parameters", "name": None},  # manual parameter lane
        {"suite": "s1-again", "name": "s1"},  # duplicate runner
    ]
    assert sel.runnable_names(selected) == ["uk-benefit-cap-ukmod", "s1"]
    assert sel.manual_suites(selected) == ["ssi-parameters"]


@pytest.mark.parametrize(
    "bad_entry",
    [
        {"suite": "drifted", "repos": ["o/r"]},  # name key missing entirely
        {"suite": "empty", "name": "", "repos": ["o/r"]},
        {"suite": "blank", "name": "   ", "repos": ["o/r"]},
        {"suite": "zero", "name": 0, "repos": ["o/r"]},
        {"suite": "false", "name": False, "repos": ["o/r"]},
        {"suite": "number", "name": 123, "repos": ["o/r"]},
        {"suite": "list", "name": ["x"], "repos": ["o/r"]},
    ],
)
def test_selection_fails_loudly_on_malformed_name(bad_entry):
    """NEGATIVE: only an explicit JSON null means "manual lane". A missing or
    malformed `name` is map drift — silently skipping it would shrink the
    matrix while looking green, so both selection paths must fail loudly."""
    sel = _load("select_affected_suites.py")
    amap = {"suites": [bad_entry]}
    with pytest.raises(SystemExit, match="regenerate"):
        sel.select(amap, {}, {})
    with pytest.raises(SystemExit, match="regenerate"):
        sel.force_all_selection(amap)


def test_force_all_matches_normal_dispatch_rules():
    """force_all selects every repo-bearing entry — same validation, same
    null-name manual routing, same dedup — so the workflow's two paths cannot
    drift (the old inline force_all branch dispatched raw suite keys)."""
    sel = _load("select_affected_suites.py")
    amap = {
        "suites": [
            {"suite": "uk-x", "name": "uk-x-ukmod", "repos": ["o/uk"]},
            {"suite": "manual", "name": None, "repos": ["o/us"]},
            {"suite": "plain", "name": "plain", "repos": ["o/us"]},
            {"suite": "unmapped", "name": "unmapped", "repos": []},
        ]
    }
    selected = sel.force_all_selection(amap)
    assert [d["suite"] for d in selected] == ["uk-x", "manual", "plain"]
    assert all(d["reason"] == "force_all" for d in selected)
    assert sel.runnable_names(selected) == ["uk-x-ukmod", "plain"]
    assert sel.manual_suites(selected) == ["manual"]


def test_github_format_emits_output_lines(monkeypatch, capsys):
    """The workflow consumes the selector via --format github: one
    $GITHUB_OUTPUT line per key, matrix JSON single-line, manual accounting
    present."""
    sel = _load("select_affected_suites.py")
    monkeypatch.setattr(
        sel.sys,
        "argv",
        ["select_affected_suites.py", "--force-all", "--format", "github"],
    )
    assert sel.main() == 0
    out = capsys.readouterr().out.splitlines()
    keys = dict(line.split("=", 1) for line in out if "=" in line)
    matrix = json.loads(keys["matrix"])
    assert int(keys["count"]) == len(matrix["include"]) > 0
    assert int(keys["manual_count"]) == len(keys["manual"].split())
    assert "ssi-parameters" in keys["manual"]


def test_every_runnable_map_name_resolves_in_the_registry():
    """EXHAUSTIVE: every non-null name in a fresh build_map() must load
    through run_comparison.py's real resolver (config file exists, internal
    name matches, runner registered) — the invariant whose violation crashed
    ~50 matrix legs per run. Also pins uniqueness: duplicate registry names
    across map entries would silently collapse into one leg."""
    gen = _load("generate_affected_map.py")
    rc = _load("run_comparison.py")
    entries = gen.build_map()["suites"]

    names = [e["name"] for e in entries if e["name"] is not None]
    assert len(names) == len(set(names)), "duplicate registry names in the map"
    suites = [e["suite"] for e in entries]
    assert len(suites) == len(set(suites)), "duplicate suite keys in the map"

    for name in names:
        config = rc._load_comparison(name)  # raises on unknown comparison
        assert config["name"] == name, (
            f"{name}: config file stem and internal name diverge"
        )
        assert config["runner"]["type"] in rc.RUNNERS, (
            f"{name}: runner type {config['runner']['type']!r} not registered"
        )

    for entry in entries:
        if entry["name"] is None:
            if entry["source"] == "comparisons/parameter-oracles.yaml":
                continue
            # The only other legitimate non-runnable class: a registry suite
            # explicitly declaring `ci: manual` in its own YAML (#296).
            import yaml

            config = yaml.safe_load(
                (Path(__file__).parents[1] / entry["source"]).read_text()
            )
            assert config.get("ci") == "manual", (
                f"{entry['suite']}: non-runnable entries must be parameter "
                "suites or declare `ci: manual`"
            )


def test_ci_manual_registry_suite_emits_null_name():
    """A registry suite declaring `ci: manual` must be routed to the manual
    lane exactly like a parameter suite: `name: null`, excluded from both the
    6-hourly rerun matrix and the weekly matrix. or/ut SNAP carry the marker
    for a missing encoder jurisdiction config (#296/#336); the engine-main ×
    rulespec-us-main suites carry it while the upstream chain is broken
    (#455)."""
    gen = _load("generate_affected_map.py")
    entries = {e["suite"]: e for e in gen.build_map()["suites"]}
    assert entries["or-snap-ecps"]["name"] is None
    assert entries["ut-snap-ecps"]["name"] is None
    # The engine-main × rulespec-us-main suites are manual until the #455
    # upstream chain lands.
    assert entries["az-snap-ecps"]["name"] is None
    assert entries["co-snap-ecps"]["name"] is None
    # The EUROMOD-platform suites are manual: the bare CI legs cannot run
    # the model, so their legs could only re-emit.
    assert entries["uk-benefit-cap"]["name"] is None
    # A dispatchable registry suite keeps its name.
    assert entries["us-snap-abawd-grid"]["name"] == "us-snap-abawd-grid"


def test_al_income_tax_2025_manual_lane_tracks_stable_report_and_rulespec_us():
    gen = _load("generate_affected_map.py")
    entries = {entry["suite"]: entry for entry in gen.build_map()["suites"]}
    assert entries["al-income-tax-2025-ecps"] == {
        "suite": "al-income-tax-2025-ecps",
        "name": None,
        "report": "reports/al-income-tax-2025-three-way.json",
        "repos": ["TheAxiomFoundation/rulespec-us"],
        "source": "comparisons/al-income-tax-2025-ecps.yaml",
    }


def test_direct_oracle_pair_suites_carry_no_rulespec_dependency():
    """An axiom-oracles-compare suite with no `axiom` side executes no
    RuleSpec, so rules movement cannot change its numbers — mapping concept
    prefixes to repos would re-select it every time rulespec-us moves, only to
    re-emit the same numbers (#296)."""
    gen = _load("generate_affected_map.py")
    entries = {e["suite"]: e for e in gen.build_map()["suites"]}
    assert entries["taxcalc-fiit-ecps"]["repos"] == []
    # An axiom-sided compare over the same concept space keeps its mapping.
    assert (
        "TheAxiomFoundation/rulespec-us"
        in entries["co-state-income-tax-taxsim"]["repos"]
    )


# --- pinned-suite freshness (#455 lane: pinned grids vs moving HEAD) ---------


def test_pinned_repos_for_registry_config():
    gen = _load("generate_affected_map.py")
    config = {
        "name": "us-x-grid",
        "runner": {
            "type": "federal-tax-liability-grid",
            "parameters": {
                "rulespec_remote": (
                    "https://github.com/TheAxiomFoundation/rulespec-us.git"
                ),
                "rulespec_roots": ["$HOME/TheAxiomFoundation/rulespec-us"],
                "rulespec_upstream_sha": "c" * 40,
                "rulespec_upstream_tree": "d" * 40,
            },
        },
    }
    assert gen.pinned_repos_for_registry_config(config) == {
        "TheAxiomFoundation/rulespec-us": "c" * 40
    }
    config["runner"]["parameters"].pop("rulespec_upstream_sha")
    assert gen.pinned_repos_for_registry_config(config) == {}


def test_roots_revision_pins_every_exercised_repo():
    """An axiom-oracles-compare suite pinned through axiom_rulespec_repo_roots
    (run_comparison._verify_declared_pins makes every checkout under the roots
    hold the revision) is judged against that revision, not main's HEAD."""
    gen = _load("generate_affected_map.py")
    config = {
        "name": "co-x-taxsim",
        "runner": {
            "type": "axiom-oracles-compare",
            "parameters": {
                "concepts": ["us:tax/federal-income-tax#eitc"],
                "axiom_rulespec_repo_roots": "$HOME/oracle-pins",
                "axiom_rulespec_repo_roots_revision": "ca2d424f",
            },
        },
    }
    assert gen.pinned_repos_for_registry_config(config) == {
        "TheAxiomFoundation/rulespec-us": "ca2d424f"
    }
    for bad in ("ca2", "CA2D424F", "not-a-sha"):
        config["runner"]["parameters"]["axiom_rulespec_repo_roots_revision"] = bad
        with pytest.raises(SystemExit, match="7-40 lowercase hex"):
            gen.pinned_repos_for_registry_config(config)
    config["runner"]["parameters"]["axiom_rulespec_repo_roots_revision"] = "ca2d424f"
    config["runner"]["parameters"]["concepts"].append("us-co:tax/income#liability")
    assert gen.pinned_repos_for_registry_config(config) == {
        "TheAxiomFoundation/rulespec-us": "ca2d424f"
    }
    config["runner"]["parameters"]["concepts"].append("uk:tax/income#liability")
    with pytest.raises(SystemExit, match="a pin needs exactly one"):
        gen.pinned_repos_for_registry_config(config)
    config["runner"]["parameters"].pop("axiom_rulespec_repo_roots_revision")
    assert gen.pinned_repos_for_registry_config(config) == {}


@settings(max_examples=50, database=None, deadline=None)
@given(
    prefixes=st.lists(
        st.sampled_from(["us", *(f"us-{code}" for code in sorted(US_STATE_CODES))]),
        min_size=1,
        max_size=6,
    ),
    revision=st.text(alphabet="0123456789abcdef", min_size=7, max_size=40),
    other_country=st.sampled_from(["uk", "be"]),
)
def test_roots_revision_pin_depends_on_canonical_repo_set(
    prefixes, revision, other_country
):
    """US jurisdictions share a pin; a second country requires its own pin."""
    gen = _load("generate_affected_map.py")
    parameters = {
        "concepts": [f"{prefix}:tax/income#liability" for prefix in prefixes],
        "axiom_rulespec_repo_roots": "$HOME/oracle-pins",
        "axiom_rulespec_repo_roots_revision": revision,
    }
    config = {
        "name": "roots-pin-property",
        "runner": {"type": "axiom-oracles-compare", "parameters": parameters},
    }
    assert gen.pinned_repos_for_registry_config(config) == {
        "TheAxiomFoundation/rulespec-us": revision
    }
    parameters["concepts"].append(f"{other_country}:tax/income#liability")
    with pytest.raises(SystemExit, match="a pin needs exactly one"):
        gen.pinned_repos_for_registry_config(config)


def test_committed_roots_pinned_suites_carry_their_pin():
    affected = json.loads(
        (Path(__file__).resolve().parents[1] / "comparisons" / "affected_map.json")
        .read_text()
    )
    pins = {
        entry["suite"]: entry.get("pinned")
        for entry in affected["suites"]
        if entry["suite"] in {"fiit-taxsim-ecps", "co-tax-intersection-taxsim"}
    }
    assert pins == {
        "fiit-taxsim-ecps": {"TheAxiomFoundation/rulespec-us": "ca2d424f"},
        "co-tax-intersection-taxsim": {"TheAxiomFoundation/rulespec-us": "ca2d424f"},
    }


def test_pinned_repos_ambiguity_fails_loudly():
    gen = _load("generate_affected_map.py")
    config = {
        "name": "bad",
        "runner": {
            "parameters": {
                "rulespec_upstream_sha": "c" * 40,
                "rulespec_roots": ["$HOME/rulespec-us", "$HOME/rulespec-uk"],
            }
        },
    }
    with pytest.raises(SystemExit):
        gen.pinned_repos_for_registry_config(config)


def test_selector_pinned_repo_judged_against_pin_not_head():
    """A pinned grid's report stamps the pin; HEAD movement must not select it."""
    sel = _load("select_affected_suites.py")
    aff = {
        "suites": [
            {
                "suite": "s1",
                "name": "s1",
                "repos": ["owner/rulespec-us"],
                "pinned": {"owner/rulespec-us": "ppp"},
            }
        ]
    }
    heads = {"owner/rulespec-us": "bbb"}  # main moved past the pin
    reports = {"s1": _report("s1", [{"repo": "owner/rulespec-us", "sha": "ppp"}])}
    assert sel.select(aff, heads, reports) == []


def test_selector_pinned_repo_stale_when_pin_changes():
    """A deliberate re-pin PR is exactly what makes a pinned suite stale."""
    sel = _load("select_affected_suites.py")
    aff = {
        "suites": [
            {
                "suite": "s1",
                "name": "s1",
                "repos": ["owner/rulespec-us"],
                "pinned": {"owner/rulespec-us": "qqq"},
            }
        ]
    }
    heads = {"owner/rulespec-us": "qqq"}
    reports = {"s1": _report("s1", [{"repo": "owner/rulespec-us", "sha": "ppp"}])}
    selected = sel.select(aff, heads, reports)
    assert [s["suite"] for s in selected] == ["s1"]
    assert "pin" in selected[0]["reason"]


def test_selector_matches_a_short_pin_by_prefix():
    """Roots-revision pins may be SHA prefixes; reports record full SHAs."""
    sel = _load("select_affected_suites.py")
    aff = {
        "suites": [
            {
                "suite": "s1",
                "name": "s1",
                "repos": ["owner/rulespec-us"],
                "pinned": {"owner/rulespec-us": "ca2d424f"},
            }
        ]
    }
    heads = {"owner/rulespec-us": "9" * 40}
    fresh = {"s1": _report("s1", [{"repo": "owner/rulespec-us", "sha": "ca2d424f" + "0" * 32}])}
    assert sel.select(aff, heads, fresh) == []
    stale = {"s1": _report("s1", [{"repo": "owner/rulespec-us", "sha": "9" * 40}])}
    assert [s["suite"] for s in sel.select(aff, heads, stale)] == ["s1"]


def test_selector_pinned_repo_unknown_sha_still_selected():
    sel = _load("select_affected_suites.py")
    aff = {
        "suites": [
            {
                "suite": "s1",
                "name": "s1",
                "repos": ["owner/rulespec-us"],
                "pinned": {"owner/rulespec-us": "qqq"},
            }
        ]
    }
    reports = {"s1": _report("s1", [{"repo": "owner/rulespec-us", "sha": None}])}
    assert [s["suite"] for s in sel.select(aff, {}, reports)] == ["s1"]


# --- SNAP QC replays (2026-09-23) ----------------------------------------------
#
# The map listed each snap-qc suite under rulespec-us AND the archived per-state
# rulespec-us-<st> repo. The replay reads both layers from one rulespec-us
# checkout, so no report could ever record a state-repo SHA: the selector picked
# every snap-qc suite on every sweep, bare runners re-emitted, and the commit
# step overwrote the real NY/MD/AZ/CA/GA reports.

REPO = Path(__file__).parents[1]
RULESPEC_US = "TheAxiomFoundation/rulespec-us"


def _snap_qc_configs() -> list[dict]:
    import yaml

    configs = []
    for path in sorted((REPO / "comparisons").glob("*.yaml")):
        if path.name.endswith(".fixtures.yaml"):
            continue
        config = yaml.safe_load(path.read_text())
        if isinstance(config, dict) and (config.get("runner") or {}).get(
            "type"
        ) == "snap-qc-compare":
            configs.append(config)
    return configs


def test_snap_qc_lane_maps_only_the_root_its_overlay_is_built_from():
    gam = _load("generate_affected_map.py")

    def config(**parameters):
        return {
            "name": "co-snap-qc",
            "runner": {
                "type": "snap-qc-compare",
                "parameters": {"jurisdiction": "us-co", **parameters},
            },
        }

    assert gam.repos_for_registry_config(config()) == {RULESPEC_US}
    # NEGATIVE: neither the jurisdiction nor a state concept id names a repo the
    # replay reads; the archived state repo must never come back.
    assert gam.repos_for_registry_config(
        config(concepts=["us-co:policies/cdhs/snap#co_snap_allotment"])
    ) == {RULESPEC_US}
    # An explicit root names the checkout the bridge replays.
    assert gam.repos_for_registry_config(
        config(rulespec_root="$HOME/TheAxiomFoundation/rulespec-us")
    ) == {RULESPEC_US}


def test_every_snap_qc_suite_routes_away_from_the_bare_matrix():
    """Bare CI runners can only re-emit a SNAP QC report, so every snap-qc
    suite either runs in the live replay lane (keeping its registry name for
    that lane's workflow) or is manual; none reaches the bare rerun matrix."""
    gam = _load("generate_affected_map.py")
    entries = {e["suite"]: e for e in gam.build_map()["suites"]}
    configs = _snap_qc_configs()
    assert len(configs) >= 7
    lane_suites = 0
    for config in configs:
        entry = entries[config["dashboard"]["suite"]]
        assert entry["repos"] == [RULESPEC_US], config["name"]
        if config.get("ci") == "snap-qc-replay":
            lane_suites += 1
            assert entry["name"] == config["name"]
            assert entry["lane"] == "snap-qc-replay"
        else:
            assert config.get("ci") == "manual", config["name"]
            assert entry["name"] is None and "lane" not in entry
    assert lane_suites >= 6


def test_snap_qc_map_repos_are_exactly_what_a_real_run_records(tmp_path):
    """The invariant the old map broke: every repo the map lists for a snap-qc
    suite is one its report's provenance can record a SHA for."""
    import subprocess

    import yaml

    rc = _load("run_comparison.py")
    gam = _load("generate_affected_map.py")
    checkout = tmp_path / "rulespec-us"
    checkout.mkdir()
    for args in (
        ["init", "-q"],
        ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
         "--allow-empty", "-m", "seed"],
    ):
        subprocess.run(["git", *args], cwd=checkout, check=True)
    sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=checkout, check=True,
        capture_output=True, text=True,
    ).stdout.strip()
    config = yaml.safe_load((REPO / "comparisons/ny-snap-qc.yaml").read_text())
    output = tmp_path / "report.json"
    output.write_text("{}")
    # The live runner keeps the checkout it handed the bridge.
    config["runner"]["_snap_qc_rulespec_root"] = str(checkout)

    provenance = rc._build_run_provenance(config, "snap-qc-compare", output)

    assert provenance["rulespecs"] == [
        {
            "repo": RULESPEC_US,
            "sha": sha,
            "dirty": False,
            "sha_toplevel": str(checkout.resolve()),
            "worktree_toplevel": str(checkout.resolve()),
        }
    ]
    entry = next(
        e for e in gam.build_map()["suites"] if e["suite"] == "ny-snap-qc"
    )
    assert {r["repo"] for r in provenance["rulespecs"]} == set(entry["repos"])


def test_committed_snap_qc_reports_are_real_runs():
    """Every committed SNAP QC dashboard report came from a real replay and
    records the rulespec-us SHA it ran against; a re-emission committed over
    one (2026-09-23) fails here."""
    from axiom_oracles.provenance import is_real_run_report

    for config in _snap_qc_configs():
        path = REPO / "dashboard/public/data" / config["dashboard"]["filename"]
        if not path.exists():
            continue
        report = json.loads(path.read_text())
        assert is_real_run_report(report), f"{path.name} is a re-emission"
        shas = [
            r.get("sha")
            for r in report["provenance"].get("rulespecs") or []
            if r.get("repo") == RULESPEC_US
        ]
        assert len(shas) == 1 and len(shas[0] or "") == 40, path.name


def test_selector_never_dispatches_snap_qc_and_leaves_fresh_ones_alone():
    sel = _load("select_affected_suites.py")
    affected = json.loads(sel.AFFECTED_MAP.read_text())
    reports = sel.load_reports(affected)
    archived = {
        f"TheAxiomFoundation/rulespec-us-{st}": "a" * 40
        for st in ("co", "ny", "ca", "az", "ga", "md", "tx")
    }
    for config in _snap_qc_configs():
        suite = config["dashboard"]["suite"]
        ran_against = sel._report_ran_against(reports[suite])[RULESPEC_US]
        # rulespec-us unmoved: fresh, whatever the archived state repos say.
        fresh = sel.select(affected, {**archived, RULESPEC_US: ran_against}, reports)
        assert suite not in {d["suite"] for d in fresh}
        # rulespec-us moved: stale, and routed to the live replay lane (or
        # the manual lane), never the bare matrix.
        moved = sel.select(affected, {**archived, RULESPEC_US: "b" * 40}, reports)
        decision = next(d for d in moved if d["suite"] == suite)
        assert config["name"] not in sel.runnable_names(moved)
        if config.get("ci") == "snap-qc-replay":
            assert decision["lane"] == "snap-qc-replay"
            assert config["name"] in sel.lane_names(moved, "snap-qc-replay")
            assert suite not in sel.manual_suites(moved)
        else:
            assert decision["name"] is None
            assert suite in sel.manual_suites(moved)


#: Runner types the bare CI legs (affected-rerun.yml's rerun matrix and the
#: weekly comparisons.yml matrix) can never execute, so they could only
#: re-emit or copy the committed report, or fail:
#:
#: * euromod-synthetic-compare needs the x64 EUROMOD/UKMOD engine, the
#:   euromod connector under EUROMOD_PYTHON, a .NET runtime and the model
#:   checkout, none of which either workflow provides.
#: * the UK PolicyEngine case grids and the us-tariff grid evaluate the rules
#:   through an engine binary (AXIOM_RULES_ENGINE_BINARY, an
#:   axiom-rules-engine build, or axiom-rules on PATH) that neither workflow
#:   exports or builds; their legs fail with "No such file or directory:
#:   'axiom-rules'" and fall back to the committed report.
#: * spsm-ca-compare needs a licensed SPSD/M install (SPSM_HOME), which is
#:   never vendored and which no runner can hold. Its generator hard-fails
#:   instead of re-emitting ("No SPSD/M installation found"), so its weekly
#:   leg was red every week (run 36426573617 on 2026-09-28).
#:
#: The affected rerun committed the re-emitting lanes' outputs over real runs
#: and then over each other every six hours. A workflow that starts
#: provisioning one of these lanes should drop the type from this set and the
#: markers with it.
BARE_CI_UNRUNNABLE_RUNNER_TYPES = frozenset(
    {
        "euromod-synthetic-compare",
        "spsm-ca-compare",
        "uk-attendance-allowance-pe-grid",
        "uk-business-rates-grid",
        "uk-capital-gains-tax-grid",
        "uk-council-tax-reduction-grid",
        "uk-fuel-duty-grid",
        "uk-lbtt-ltt-grid",
        "uk-tax-free-childcare-pe-grid",
        "uk-tv-licence-grid",
        "uk-vat-grid",
        "uk-winter-fuel-payment-pe-grid",
        "us-tariff-grid",
    }
)


def _bare_ci_unrunnable_configs() -> list[dict]:
    import yaml

    configs = []
    for path in sorted((REPO / "comparisons").glob("*.yaml")):
        if path.name.endswith(".fixtures.yaml"):
            continue
        config = yaml.safe_load(path.read_text())
        if (
            isinstance(config, dict)
            and (config.get("runner") or {}).get("type")
            in BARE_CI_UNRUNNABLE_RUNNER_TYPES
        ):
            configs.append(config)
    return configs


def test_every_suite_the_bare_ci_legs_cannot_run_is_manual():
    """A suite of a runner type the bare CI legs cannot execute must declare
    ``ci: manual``, so the affected rerun never dispatches it and the weekly
    matrix skips it. Without the marker its leg can only re-emit or copy the
    committed report, which is how 35 suites churned a generated_at-only
    commit every sweep and ten UK grids were stamped fresh on July numbers,
    or fail outright, as the SPSD/M leg did every week."""
    gam = _load("generate_affected_map.py")
    entries = {e["name"]: e for e in gam.build_map()["suites"] if e.get("name")}
    configs = _bare_ci_unrunnable_configs()
    # Guards the guard: the registry holds 40 EUROMOD-platform suites, ten UK
    # PolicyEngine grids, the us-tariff grid and the SPSD/M suite.
    assert len(configs) >= 52
    for config in configs:
        assert config.get("ci") == "manual", config["name"]
        assert config["name"] not in entries, config["name"]


def test_selector_never_dispatches_a_bare_ci_unrunnable_suite():
    """Even with every rulespec repo moved past every report, none of these
    suites reaches the rerun matrix; the stale ones are listed for the manual
    lane instead. A suite that maps to no rulespec repo (the SPSD/M suite runs
    no RuleSpec checkout) is never selected at all, so it is never listed."""
    sel = _load("select_affected_suites.py")
    affected = json.loads(sel.AFFECTED_MAP.read_text())
    repos = {entry["suite"]: entry.get("repos") for entry in affected["suites"]}
    reports = sel.load_reports(affected)
    heads = {
        repo: "b" * 40
        for entry in affected["suites"]
        for repo in entry.get("repos", [])
    }
    for selected in (
        sel.select(affected, heads, reports),
        sel.force_all_selection(affected),
    ):
        dispatched = set(sel.runnable_names(selected))
        manual = set(sel.manual_suites(selected))
        for config in _bare_ci_unrunnable_configs():
            assert config["name"] not in dispatched, config["name"]
            suite = (config.get("dashboard") or {}).get("suite", config["name"])
            if repos[suite]:
                assert suite in manual, suite
            else:
                assert suite not in {d["suite"] for d in selected}, suite


def test_committed_reports_of_lanes_the_bot_cannot_run_are_real_runs():
    """No committed report of a suite the bare CI legs cannot run is a
    re-emission. The bot never dispatches these suites, so their reports
    change only through a supervised run or a PR, and a re-emission here means
    one replaced a real run: until 2026-09-24, 35 of them (34 EUROMOD and
    UKMOD suites and us-tariff) were re-emissions hiding the real run each had
    replaced. Scoped to these lanes because the publisher still lets a
    dispatchable suite's first copy be a re-emission."""
    from axiom_oracles.provenance import is_real_run_report

    reemitted = []
    for config in _bare_ci_unrunnable_configs():
        filename = (config.get("dashboard") or {}).get("filename")
        path = REPO / "dashboard/public/data" / str(filename)
        if filename and path.exists():
            if not is_real_run_report(json.loads(path.read_text())):
                reemitted.append(path.name)
    assert reemitted == []



# --- CI lanes (ci: <lane>) ------------------------------------------------------


def test_ci_routing_names_lanes_and_rejects_anything_else():
    gam = _load("generate_affected_map.py")

    def config(**extra):
        return {"name": "ny-snap-qc", "runner": {"type": "snap-qc-compare"}, **extra}

    assert gam.ci_routing(config()) == ("ny-snap-qc", None)
    assert gam.ci_routing(config(ci="manual")) == (None, None)
    assert gam.ci_routing(config(ci="snap-qc-replay")) == (
        "ny-snap-qc",
        "snap-qc-replay",
    )
    # NEGATIVE: an unknown lane, or a lane for another runner type, fails
    # loudly rather than silently dropping the suite from every matrix.
    with pytest.raises(SystemExit, match="unknown ci"):
        gam.ci_routing(config(ci="snap-qc-live"))
    with pytest.raises(SystemExit, match="runner type"):
        gam.ci_routing(
            {"name": "fiit", "runner": {"type": "axiom-oracles-compare"},
             "ci": "snap-qc-replay"}
        )


def test_selector_rejects_a_lane_it_has_no_job_for():
    """A lane the rerun has no job for would emit an output nothing reads and
    drop its suites from every route, so the selector refuses it, and its
    known lanes are exactly the generator's CI_LANES."""
    sel = _load("select_affected_suites.py")
    gam = _load("generate_affected_map.py")
    assert set(sel.KNOWN_LANES) == set(gam.CI_LANES)
    entry = {"suite": "s", "name": "s", "repos": ["r"], "lane": "snap-qc-live"}
    with pytest.raises(SystemExit, match="unknown lane"):
        sel.select({"suites": [entry]}, {"r": "x"}, {})
    with pytest.raises(SystemExit, match="unknown lane"):
        sel.force_all_selection({"suites": [entry]})


def test_selector_rejects_a_malformed_lane():
    sel = _load("select_affected_suites.py")
    for entry in (
        {"suite": "s", "name": "s", "repos": ["r"], "lane": ""},
        {"suite": "s", "name": None, "repos": ["r"], "lane": "snap-qc-replay"},
    ):
        with pytest.raises(SystemExit, match="malformed lane"):
            sel.select({"suites": [entry]}, {"r": "x"}, {})


def test_selector_rejects_unknown_lane_without_repositories():
    sel = _load("select_affected_suites.py")
    affected = {
        "suites": [{"suite": "s", "name": "s", "repos": [], "lane": "unknown"}]
    }
    with pytest.raises(SystemExit, match="names unknown lane 'unknown'"):
        sel.select(affected, {}, {})
    with pytest.raises(SystemExit, match="names unknown lane 'unknown'"):
        sel.force_all_selection(affected)


@settings(max_examples=50, database=None, deadline=None)
@given(
    lane=st.one_of(
        st.none(),
        st.booleans(),
        st.integers(),
        st.text(max_size=32).map(lambda suffix: f"unknown-{suffix}"),
    ),
    name=st.sampled_from(["s", None]),
)
def test_invalid_lane_rejection_is_independent_of_repositories(lane, name):
    """Both selection modes validate lanes even when no repo can go stale."""
    sel = _load("select_affected_suites.py")
    for repos in ([], ["o/r"]):
        affected = {
            "suites": [{"suite": "s", "name": name, "repos": repos, "lane": lane}]
        }
        with pytest.raises(SystemExit, match="lane") as normal:
            sel.select(affected, {}, {})
        with pytest.raises(SystemExit, match="lane") as forced:
            sel.force_all_selection(affected)
        assert str(normal.value) == str(forced.value)


def test_lane_suites_leave_the_matrix_for_their_lane_output(monkeypatch, capsys):
    """force_all (and a normal sweep) put lane suites in lane_<lane>, never in
    the bare matrix the rerun job dispatches, and never in the manual list."""
    sel = _load("select_affected_suites.py")
    monkeypatch.setattr(
        sel.sys, "argv", ["select_affected_suites.py", "--force-all", "--format", "github"]
    )
    assert sel.main() == 0
    out = dict(
        line.split("=", 1) for line in capsys.readouterr().out.splitlines() if "=" in line
    )
    lane = json.loads(out["lane_snap_qc_replay"])
    assert int(out["lane_snap_qc_replay_count"]) == len(lane) >= 6
    matrix = {row["name"] for row in json.loads(out["matrix"])["include"]}
    assert not matrix & set(lane)
    assert not set(out["manual"].split()) & set(lane)
    for config in _snap_qc_configs():
        if config.get("ci") == "snap-qc-replay":
            assert config["name"] in lane



# --- CI lane routing: properties and a differential check ---------------------

_ENTRY = st.fixed_dictionaries(
    {
        "named": st.booleans(),
        "lane": st.sampled_from([None, "snap-qc-replay", "other-lane"]),
        "repos": st.lists(st.sampled_from(["o/r1", "o/r2"]), max_size=2, unique=True),
        "recorded": st.one_of(st.none(), st.sampled_from(["x" * 40, "y" * 40])),
    }
)

#: The HEADs every property test sweeps against.
_HEADS = {"o/r1": "x" * 40, "o/r2": "z" * 40}


def _lane_map(raw: list[dict]) -> tuple[dict, dict]:
    """A schema-valid affected map (a lane only on a named entry) and its reports.

    Entry ``i`` is suite ``s<i>`` with registry name ``n<i>`` (or null), so
    every route can be stated in suite terms and compared exactly.
    """
    suites, reports = [], {}
    for index, item in enumerate(raw):
        entry = {
            "suite": f"s{index}",
            "name": f"n{index}" if item["named"] else None,
            "repos": item["repos"],
        }
        if item["lane"] and item["named"]:
            entry["lane"] = item["lane"]
        suites.append(entry)
        if item["recorded"]:
            reports[f"s{index}"] = {
                "suite": f"s{index}",
                "provenance": {
                    "rulespecs": [{"repo": r, "sha": item["recorded"]} for r in item["repos"]]
                },
            }
    return {"suites": suites}, reports


def _expected_routes(raw: list[dict], force_all: bool) -> dict[str, set[str]]:
    """The route of every suite, worked out from the generated input alone.

    Independent of the selector: a suite is selected when it maps to a repo
    and either force_all is set, it has no report, or the SHA its report
    recorded differs from some mapped repo's HEAD. A selected suite then goes
    to exactly one route: ``manual`` with no name, ``lane:<lane>`` with a
    name and a lane, else ``matrix``.
    """
    routes: dict[str, set[str]] = {"matrix": set(), "manual": set()}
    for index, item in enumerate(raw):
        lane = item["lane"] if item["named"] else None
        if lane:
            routes.setdefault(f"lane:{lane}", set())
        if not item["repos"]:
            continue
        stale = (
            force_all
            or item["recorded"] is None
            or any(item["recorded"] != _HEADS[r] for r in item["repos"])
        )
        if not stale:
            continue
        if not item["named"]:
            routes["manual"].add(f"s{index}")
        elif lane:
            routes[f"lane:{lane}"].add(f"s{index}")
        else:
            routes["matrix"].add(f"s{index}")
    return routes


@settings(max_examples=300, deadline=None)
@given(st.lists(_ENTRY, max_size=8), st.booleans())
def test_every_selected_suite_has_exactly_one_route(raw, force_all):
    """Each stale suite goes to exactly one place: the bare matrix (a name and
    no lane), its lane's workflow (a name and a lane), or the manual list (no
    name). The expected routes come from the generated input, never from the
    decisions the selector returns, and the routes the selector emits must
    equal them and be pairwise disjoint."""
    sel = _load("select_affected_suites.py")
    sel.KNOWN_LANES = ("snap-qc-replay", "other-lane")
    affected, reports = _lane_map(raw)
    selected = (
        sel.force_all_selection(affected)
        if force_all
        else sel.select(affected, _HEADS, reports)
    )
    expected = _expected_routes(raw, force_all)

    def suites(names: list[str]) -> set[str]:
        assert len(names) == len(set(names)), names  # deduplicated
        return {"s" + name[1:] for name in names}

    actual = {
        "matrix": suites(sel.runnable_names(selected)),
        "manual": set(sel.manual_suites(selected)),
    }
    for lane in sel.lanes(affected):
        actual[f"lane:{lane}"] = suites(sel.lane_names(selected, lane))
    assert actual == expected
    routed = [suite for route in actual.values() for suite in route]
    assert len(routed) == len(set(routed)), "a suite has more than one route"


@settings(max_examples=100, deadline=None)
@given(st.lists(_ENTRY, max_size=8))
def test_force_all_routes_a_superset_of_any_sweep(raw):
    """force_all and a normal sweep share one routing: whatever a sweep sends
    to the matrix, a lane or the manual list, force_all sends there too."""
    sel = _load("select_affected_suites.py")
    sel.KNOWN_LANES = ("snap-qc-replay", "other-lane")
    affected, reports = _lane_map(raw)
    sweep = sel.select(affected, _HEADS, reports)
    forced = sel.force_all_selection(affected)
    assert set(sel.runnable_names(sweep)) <= set(sel.runnable_names(forced))
    assert set(sel.manual_suites(sweep)) <= set(sel.manual_suites(forced))
    for lane in sel.lanes(affected):
        assert set(sel.lane_names(sweep, lane)) <= set(sel.lane_names(forced, lane))


def test_weekly_discover_and_the_map_agree_on_what_the_bare_matrix_runs(tmp_path):
    """Two implementations decide which registry suites a bare runner gets:
    comparisons.yml's discover step (the weekly matrix) and
    generate_affected_map.ci_routing (the affected rerun's matrix). Run the
    discover step as written and compare: a suite is in the weekly matrix
    exactly when its map entry is scheduled, keeps a name and has no lane."""
    import os
    import subprocess
    import sys
    import textwrap

    import yaml

    workflow = yaml.safe_load((REPO / ".github/workflows/comparisons.yml").read_text())
    run = next(
        step["run"]
        for step in workflow["jobs"]["discover"]["steps"]
        if step.get("id") == "list"
    )
    code = textwrap.dedent(run.split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0])
    output = tmp_path / "github-output"
    subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO,
        env={**os.environ, "ONLY": "", "GITHUB_OUTPUT": str(output)},
        check=True,
        capture_output=True,
        text=True,
    )
    weekly = {
        leg["name"]
        for leg in json.loads(output.read_text().strip().split("=", 1)[1])["include"]
    }
    gam = _load("generate_affected_map.py")
    bare = set()
    for path in sorted((REPO / "comparisons").glob("*.yaml")):
        if path.name.endswith(".fixtures.yaml"):
            continue
        config = yaml.safe_load(path.read_text())
        if not isinstance(config, dict) or "name" not in config:
            continue
        if not (config.get("runner") or {}).get("type"):
            continue
        name, lane = gam.ci_routing(config)
        if name is not None and lane is None and config.get("scheduled") is not False:
            bare.add(path.stem)
    assert weekly == bare
    assert {"ny-snap-qc", "tx-snap-qc"}.isdisjoint(weekly)
