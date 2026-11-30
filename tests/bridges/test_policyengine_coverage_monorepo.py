"""Coverage classifier ID derivation across monorepo and legacy layouts.

The PolicyEngine oracle-coverage classifier must derive identical canonical
legal IDs whether a jurisdiction's RuleSpec content lives in a country
monorepo (``rulespec-us/us-al/...``) or a legacy standalone checkout
(``rulespec-us-al/...``). Earlier the classifier took the repo directory name
as the prefix and treated everything beneath it as the relative path, which
doubled the jurisdiction in monorepo IDs (``us:us-al/policies/X#r`` instead of
``us-al:policies/X#r``). These tests pin the cross-layout equivalence and the
absence of jurisdiction-doubled IDs.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

from axiom_oracles.bridges import repo_routing
from axiom_oracles.bridges.coverage import (
    build_policyengine_coverage_report,
)
from axiom_oracles.bridges.repo_routing import (
    JurisdictionContentScan,
    iter_jurisdiction_content_dirs,
    iter_jurisdiction_content_scans,
)

# An output with no registry mapping stays ``unmapped`` regardless of layout,
# which keeps these assertions independent of the packaged mapping registry.
_UNMAPPED_US_RULESPEC = """format: rulespec/v1
rules:
  - name: brand_new_state_helper_xyz
    kind: derived
    versions:
      - effective_from: '2025-01-01'
        formula: state_input
"""

_KS_TANF_RULESPEC = """format: rulespec/v1
rules:
  - name: ks_tanf_maximum_benefit
    kind: derived
    versions:
      - effective_from: '2026-01-01'
        formula: tanf_basic_allowance + tanf_shelter_allowance
"""

_UT_FEP_TABLE_RULESPEC = """format: rulespec/v1
rules:
  - name: gross_income_test_limit
    kind: parameter
    versions:
      - effective_from: '2026-01-01'
        formula: 927
  - name: net_income_test_snb
    kind: parameter
    versions:
      - effective_from: '2026-01-01'
        formula: 796
  - name: fep_fep_tp_max_assistance
    kind: parameter
    versions:
      - effective_from: '2026-01-01'
        formula: 531
  - name: ut_fep_payment_standard
    kind: derived
    versions:
      - effective_from: '2026-01-01'
        formula: fep_fep_tp_max_assistance
"""

_UT_FEP_R986_239_RULESPEC = """format: rulespec/v1
rules:
  - name: gross_countable_income_snb_percentage_limit
    kind: parameter
    dtype: Rate
    period: Month
    versions:
      - effective_from: '2022-10-24'
        formula: |-
          1.85
  - name: work_expense_allowance_per_employed_person
    kind: parameter
    dtype: Money
    period: Month
    unit: USD
    versions:
      - effective_from: '2022-10-24'
        formula: |-
          100
  - name: financial_assistance_gross_countable_income_limit
    kind: derived
    entity: Household
    dtype: Money
    period: Month
    unit: USD
    versions:
      - effective_from: '2022-10-24'
        formula: |-
          gross_countable_income_snb_percentage_limit * standard_needs_budget_for_household_size
  - name: financial_assistance_gross_countable_income_eligible
    kind: derived
    entity: Household
    dtype: Judgment
    period: Month
    versions:
      - effective_from: '2022-10-24'
        formula: |-
          household_gross_countable_income <= financial_assistance_gross_countable_income_limit
  - name: work_expense_allowance_deduction
    kind: derived
    entity: Household
    dtype: Money
    period: Month
    unit: USD
    versions:
      - effective_from: '2022-10-24'
        formula: |-
          if financial_assistance_gross_countable_income_eligible: work_expense_allowance_per_employed_person * employed_person_count_in_household_unit else: 0
"""

_UNMAPPED_UK_RULESPEC = """format: rulespec/v1
rules:
  - name: brand_new_local_helper_xyz
    kind: derived
    versions:
      - effective_from: '2025-01-01'
        formula: local_input
"""

_BELGIUM_RULESPEC = """format: rulespec/v1
rules:
  - name: household_benefit_amount
    kind: derived
    versions:
      - effective_from: '2025-01-01'
        formula: household_income * 0
"""

_CANADA_RULESPEC = """format: rulespec/v1
rules:
  - name: federal_tax_on_taxable_income
    kind: derived
    versions:
      - effective_from: '2026-01-01'
        formula: taxable_income * 0.15
"""

_UK_VAT_RULESPEC = """format: rulespec/v1
rules:
  - name: vat_registration_threshold
    kind: parameter
    versions:
      - effective_from: '2024-04-01'
        formula: 90000
  - name: firm_vat_registered
    kind: derived
    versions:
      - effective_from: '2024-04-01'
        formula: firm_has_active_vat_registration
  - name: net_vat_liability
    kind: derived
    versions:
      - effective_from: '2024-04-01'
        formula: standard_rate_output_vat - recoverable_input_vat
"""

_UK_COMPANIES_ACT_SMALL_COMPANY_RULESPEC = """format: rulespec/v1
rules:
  - name: small_company_annual_turnover_threshold
    kind: parameter
    versions:
      - effective_from: '2025-04-06'
        formula: 15
  - name: small_company_qualifying_conditions_met
    kind: derived
    versions:
      - effective_from: '2025-04-06'
        formula: small_company_turnover_condition_met and small_company_balance_sheet_total_condition_met
  - name: company_qualifies_as_small
    kind: derived
    versions:
      - effective_from: '2025-04-06'
        formula: company_is_in_first_financial_year and small_company_qualifying_conditions_met
"""

_UK_DPA_2018_S157_RULESPEC = """format: rulespec/v1
rules:
  - name: uk_gdpr_higher_maximum_fixed_penalty_amount
    kind: parameter
    versions:
      - effective_from: '2018-05-25'
        formula: 17500000
  - name: uk_gdpr_higher_maximum_penalty_amount
    kind: derived
    versions:
      - effective_from: '2018-05-25'
        formula: max(uk_gdpr_higher_maximum_fixed_penalty_amount, uk_gdpr_higher_maximum_turnover_amount)
  - name: uk_gdpr_higher_maximum_turnover_amount
    kind: derived
    versions:
      - effective_from: '2018-05-25'
        formula: undertaking_total_worldwide_annual_turnover * uk_gdpr_higher_maximum_turnover_percentage
  - name: uk_gdpr_higher_maximum_turnover_percentage
    kind: parameter
    versions:
      - effective_from: '2018-05-25'
        formula: 0.04
  - name: uk_gdpr_standard_maximum_fixed_penalty_amount
    kind: parameter
    versions:
      - effective_from: '2018-05-25'
        formula: 8700000
  - name: uk_gdpr_standard_maximum_penalty_amount
    kind: derived
    versions:
      - effective_from: '2018-05-25'
        formula: max(uk_gdpr_standard_maximum_fixed_penalty_amount, uk_gdpr_standard_maximum_turnover_amount)
  - name: uk_gdpr_standard_maximum_turnover_amount
    kind: derived
    versions:
      - effective_from: '2018-05-25'
        formula: undertaking_total_worldwide_annual_turnover * uk_gdpr_standard_maximum_turnover_percentage
  - name: uk_gdpr_standard_maximum_turnover_percentage
    kind: parameter
    versions:
      - effective_from: '2018-05-25'
        formula: 0.02
"""


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _malformed_doubled_ids(report: dict) -> list[str]:
    """Return IDs whose jurisdiction prefix is doubled (``us:us-...``)."""
    pattern = re.compile(r"^([a-z]{2}):\1[-/]")
    return [
        item["legal_id"] for item in report["items"] if pattern.match(item["legal_id"])
    ]


def test_monorepo_and_legacy_layouts_derive_identical_ids(tmp_path):
    """A file under ``rulespec-us/us-al`` and one under a legacy
    ``rulespec-us-al`` checkout must produce the same ``us-al:policies/X#r``."""
    monorepo_root = tmp_path / "mono"
    _write(
        monorepo_root / "rulespec-us" / "us-al" / "policies" / "dhr" / "poe.yaml",
        _UNMAPPED_US_RULESPEC,
    )

    legacy_root = tmp_path / "legacy"
    _write(
        legacy_root / "rulespec-us-al" / "policies" / "dhr" / "poe.yaml",
        _UNMAPPED_US_RULESPEC,
    )

    monorepo_report = build_policyengine_coverage_report(monorepo_root)
    legacy_report = build_policyengine_coverage_report(legacy_root)

    expected_id = "us-al:policies/dhr/poe#brand_new_state_helper_xyz"
    monorepo_ids = [item["legal_id"] for item in monorepo_report["items"]]
    legacy_ids = [item["legal_id"] for item in legacy_report["items"]]

    assert monorepo_ids == [expected_id]
    assert legacy_ids == [expected_id]
    assert monorepo_ids == legacy_ids

    # The repo attribution is the canonical legacy repo name in both layouts.
    assert {item["repo"] for item in monorepo_report["items"]} == {"rulespec-us-al"}
    assert {item["repo"] for item in legacy_report["items"]} == {"rulespec-us-al"}


def test_direct_monorepo_root_is_enumerated(tmp_path):
    """``--root <rulespec-us>`` should scan that checkout, not only siblings."""
    root = tmp_path / "rulespec-us"
    _write(root / "us-al" / "policies" / "dhr" / "poe.yaml", _UNMAPPED_US_RULESPEC)

    report = build_policyengine_coverage_report(root)

    assert [item["legal_id"] for item in report["items"]] == [
        "us-al:policies/dhr/poe#brand_new_state_helper_xyz"
    ]
    assert {item["repo"] for item in report["items"]} == {"rulespec-us-al"}


def test_same_named_workspace_wrapper_does_not_become_country_root(tmp_path):
    """GitHub Actions uses ``.../rulespec-us/rulespec-us``; only the child is a checkout."""
    workspace = tmp_path / "rulespec-us"
    checkout = workspace / "rulespec-us"
    _write(
        checkout / "us-al" / "policies" / "dhr" / "poe.yaml",
        _UNMAPPED_US_RULESPEC,
    )

    report = build_policyengine_coverage_report(workspace)

    assert [item["legal_id"] for item in report["items"]] == [
        "us-al:policies/dhr/poe#brand_new_state_helper_xyz"
    ]
    assert {item["repo"] for item in report["items"]} == {"rulespec-us-al"}


_NZ_RULESPEC = """format: rulespec/v1
rules:
  - name: nz_example_amount
    kind: derived
    versions:
      - effective_from: '2025-04-01'
        formula: nz_input
"""


def _write_rust_crate(crate: Path) -> None:
    """Write the shape of rulespec-nz's build crate: no RuleSpec YAML."""
    _write(crate / "Cargo.toml", '[package]\nname = "rulespec-nz"\n')
    _write(crate / "Cargo.lock", "version = 4\n")
    _write(crate / "src" / "lib.rs", "pub fn rules() {}\n")


def test_checkout_holding_a_same_named_crate_scans_its_jurisdiction_dirs(tmp_path):
    """``--root <rulespec-nz>`` scans ``nz/``, not the crate at ``rulespec-nz/``.

    GitHub Actions passes the checkout itself as the root. rulespec-nz keeps a
    Rust crate in a directory named after the repository, and the router used
    to take that crate for the checkout and find no modules (axiom-oracles#712).
    """
    root = tmp_path / "rulespec-nz"
    _write(root / "nz" / "acts" / "example.yaml", _NZ_RULESPEC)
    _write_rust_crate(root / "rulespec-nz")

    assert iter_jurisdiction_content_dirs(root) == [("nz", root / "nz")]

    report = build_policyengine_coverage_report(root)

    assert report["total_outputs"] == 1
    assert report["status_counts"] == {"known_not_comparable": 1}
    item = report["items"][0]
    assert item["legal_id"] == "nz:acts/example#nz_example_amount"
    assert item["repo"] == "rulespec-nz"


def test_wrapper_around_a_checkout_holding_a_same_named_crate(tmp_path):
    """The wrapper case still routes to the child, and the crate stays out."""
    workspace = tmp_path / "rulespec-nz"
    checkout = workspace / "rulespec-nz"
    _write(checkout / "nz" / "acts" / "example.yaml", _NZ_RULESPEC)
    _write_rust_crate(checkout / "rulespec-nz")

    assert iter_jurisdiction_content_dirs(workspace) == [("nz", checkout / "nz")]

    report = build_policyengine_coverage_report(workspace)

    assert [item["legal_id"] for item in report["items"]] == [
        "nz:acts/example#nz_example_amount"
    ]


def test_checkout_with_jurisdiction_dirs_skips_a_same_named_child(tmp_path):
    """A module under ``nz/`` wins the content probe for this Gitless layout.

    The same-named directory holds a fixture that the report excludes.
    """
    root = tmp_path / "rulespec-nz"
    _write(root / "nz" / "acts" / "example.yaml", _NZ_RULESPEC)
    _write_rust_crate(root / "rulespec-nz")
    _write(root / "rulespec-nz" / "fixtures" / "stray.yaml", _NZ_RULESPEC)

    assert iter_jurisdiction_content_dirs(root) == [("nz", root / "nz")]

    report = build_policyengine_coverage_report(root)

    assert [item["legal_id"] for item in report["items"]] == [
        "nz:acts/example#nz_example_amount"
    ]


def test_empty_gitless_checkout_with_a_crate_routes_to_its_jurisdiction_dir(
    tmp_path,
):
    """With no module anywhere and no Git metadata, ``nz/`` keeps the root."""
    root = tmp_path / "rulespec-nz"
    (root / "nz").mkdir(parents=True)
    _write_rust_crate(root / "rulespec-nz")

    assert iter_jurisdiction_content_dirs(root) == [("nz", root / "nz")]


_NZ_ORIGIN = "https://github.com/TheAxiomFoundation/rulespec-nz.git"


@pytest.fixture
def isolated_git(tmp_path, monkeypatch):
    """Run Git, in these helpers and in the router, without user or system config."""
    home = tmp_path / "git-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"):
        monkeypatch.delenv(name, raising=False)


def _git_checkout(path: Path, origin: str | None = None) -> Path:
    """Make ``path`` the root of its own Git worktree, with ``origin`` if given."""
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "init", "-q", str(path)], check=True, capture_output=True, env=env
    )
    if origin is not None:
        subprocess.run(
            ["git", "-C", str(path), "remote", "add", "origin", origin],
            check=True,
            capture_output=True,
            env=env,
        )
    return path


def test_empty_outer_jurisdiction_dir_does_not_hide_an_inner_git_checkout(
    tmp_path, isolated_git
):
    """An empty ``nz/`` in the wrapper does not make the wrapper a checkout.

    Git finds that the inner ``rulespec-nz`` is its own worktree root and the
    wrapper is not, so only the inner checkout's ``nz/`` is scanned.
    """
    workspace = tmp_path / "rulespec-nz"
    (workspace / "nz").mkdir(parents=True)
    checkout = _git_checkout(workspace / "rulespec-nz", _NZ_ORIGIN)
    _write(checkout / "nz" / "acts" / "example.yaml", _NZ_RULESPEC)

    assert iter_jurisdiction_content_dirs(workspace) == [("nz", checkout / "nz")]

    report = build_policyengine_coverage_report(workspace)

    assert report["total_outputs"] == 1
    assert [item["legal_id"] for item in report["items"]] == [
        "nz:acts/example#nz_example_amount"
    ]


def test_empty_git_checkout_in_a_wrapper_does_not_rescan_its_sibling(
    tmp_path, isolated_git
):
    """An empty inner checkout keeps the wrapper out of the scan.

    The wrapper holds the empty Git checkout and a ``rulespec-us`` sibling.
    Git finds that the inner directory is the checkout, so the sibling's
    output is counted once, under ``us``, and no ``nz`` output appears.
    """
    workspace = tmp_path / "rulespec-nz"
    checkout = _git_checkout(workspace / "rulespec-nz", _NZ_ORIGIN)
    sibling = workspace / "rulespec-us"
    _write(sibling / "us" / "statutes" / "26" / "9999.yaml", _UNMAPPED_US_RULESPEC)

    assert iter_jurisdiction_content_dirs(workspace) == [
        ("nz", checkout),
        ("us", sibling / "us"),
    ]

    report = build_policyengine_coverage_report(workspace)

    ids = [item["legal_id"] for item in report["items"]]
    assert ids == ["us:statutes/26/9999#brand_new_state_helper_xyz"]
    assert not any(legal_id.startswith("nz:") for legal_id in ids)


def test_git_checkout_keeps_its_crate_out_when_it_holds_no_module(
    tmp_path, isolated_git
):
    """Git, not content, keeps the crate of an empty checkout out of the scan.

    The checkout holds only an empty ``nz/``, and its crate holds a RuleSpec
    fixture, so content alone would take the crate for the checkout. Git
    places the crate in the root's own worktree, so the root stays the
    checkout and the fixture is never counted.
    """
    root = _git_checkout(tmp_path / "rulespec-nz", _NZ_ORIGIN)
    (root / "nz").mkdir()
    _write_rust_crate(root / "rulespec-nz")
    _write(root / "rulespec-nz" / "tests" / "fixtures" / "f.yaml", _NZ_RULESPEC)

    assert iter_jurisdiction_content_dirs(root) == [("nz", root / "nz")]

    report = build_policyengine_coverage_report(root)

    assert report["total_outputs"] == 0


def test_inner_git_checkout_beats_a_stale_outer_module(tmp_path, isolated_git):
    """Git, not content, picks the inner checkout over a stale outer module.

    The wrapper's own ``nz/`` holds a module, so content alone would make the
    wrapper the checkout. Git finds that the inner ``rulespec-nz`` is its own
    worktree root and the wrapper is not, so only the inner checkout's
    ``nz/`` is scanned.
    """
    workspace = tmp_path / "rulespec-nz"
    _write(
        workspace / "nz" / "acts" / "stale.yaml",
        _NZ_RULESPEC.replace("nz_example_amount", "nz_stale"),
    )
    checkout = _git_checkout(workspace / "rulespec-nz", _NZ_ORIGIN)
    _write(checkout / "nz" / "acts" / "example.yaml", _NZ_RULESPEC)

    assert iter_jurisdiction_content_dirs(workspace) == [("nz", checkout / "nz")]

    report = build_policyengine_coverage_report(workspace)

    assert [item["legal_id"] for item in report["items"]] == [
        "nz:acts/example#nz_example_amount"
    ]


def test_partially_migrated_checkout_skips_a_same_named_fixture_tree(tmp_path):
    """A same-named fixture tree in a partially migrated checkout stays out.

    The federal module at the root makes the root the checkout, so its
    ``rulespec-us/`` directory is not a checkout of its own, and the walk of
    the root skips it as well as ``us-al/``.
    """
    root = tmp_path / "rulespec-us"
    _write(root / "statutes" / "26" / "9999.yaml", _UNMAPPED_US_RULESPEC)
    _write(root / "us-al" / "policies" / "dhr" / "poe.yaml", _UNMAPPED_US_RULESPEC)
    _write(root / "rulespec-us" / "fixtures" / "stray.yaml", _UNMAPPED_US_RULESPEC)

    assert iter_jurisdiction_content_scans(root) == [
        JurisdictionContentScan("us-al", root / "us-al", ()),
        JurisdictionContentScan("us", root, (root / "rulespec-us", root / "us-al")),
    ]

    report = build_policyengine_coverage_report(root)

    ids = [item["legal_id"] for item in report["items"]]
    assert ids == [
        "us-al:policies/dhr/poe#brand_new_state_helper_xyz",
        "us:statutes/26/9999#brand_new_state_helper_xyz",
    ]
    assert not any("rulespec-us/fixtures" in legal_id for legal_id in ids)


def test_renamed_git_checkout_keeps_its_crate_out(tmp_path, isolated_git):
    """A renamed checkout's crate, named after its origin, is part of it.

    ``rulespec-nz-clean.abcd`` has origin ``rulespec-nz``, so its
    ``rulespec-nz/`` directory is same-named, and Git places it in the
    checkout's own worktree. The crate's RuleSpec fixture is never counted.
    """
    root = _git_checkout(tmp_path / "rulespec-nz-clean.abcd", _NZ_ORIGIN)
    _write(root / "nz" / "acts" / "example.yaml", _NZ_RULESPEC)
    _write_rust_crate(root / "rulespec-nz")
    _write(root / "rulespec-nz" / "fixtures" / "stray.yaml", _NZ_RULESPEC)

    assert iter_jurisdiction_content_dirs(root) == [("nz", root / "nz")]

    report = build_policyengine_coverage_report(root)

    assert [item["legal_id"] for item in report["items"]] == [
        "nz:acts/example#nz_example_amount"
    ]
    assert {item["repo"] for item in report["items"]} == {"rulespec-nz"}


def test_renamed_checkout_keeps_an_independent_matching_worktree(
    tmp_path, isolated_git
):
    root = _git_checkout(tmp_path / "rulespec-nz-local", _NZ_ORIGIN)
    _write(root / "nz" / "example.yaml", _NZ_RULESPEC)
    _write_rust_crate(root / root.name)
    nested = _git_checkout(root / "rulespec-nz")
    _write(nested / "independent.yaml", _NZ_RULESPEC)

    assert iter_jurisdiction_content_dirs(root) == [
        ("nz", root / "nz"),
        ("nz", nested),
    ]
    report = build_policyengine_coverage_report(root)
    assert [item["legal_id"] for item in report["items"]] == [
        "nz:example#nz_example_amount",
        "nz:independent#nz_example_amount",
    ]


def test_git_directory_override_does_not_hide_inner_checkout(
    tmp_path, isolated_git, monkeypatch
):
    root = tmp_path / "rulespec-nz"
    _write(root / "nz" / "stale.yaml", _NZ_RULESPEC)
    nested = _git_checkout(root / "rulespec-nz")
    _write(nested / "nz" / "example.yaml", _NZ_RULESPEC)
    unrelated = _git_checkout(
        tmp_path / "unrelated", "https://github.com/TheAxiomFoundation/rulespec-us.git"
    )
    monkeypatch.setenv("GIT_DIR", str(unrelated / ".git"))

    assert iter_jurisdiction_content_dirs(root) == [("nz", nested / "nz")]
    report = build_policyengine_coverage_report(root)
    assert [item["legal_id"] for item in report["items"]] == [
        "nz:example#nz_example_amount"
    ]


def test_same_named_symlink_keeps_real_content_in_the_scan(tmp_path, isolated_git):
    root = _git_checkout(tmp_path / "rulespec-us")
    statutes = root / "statutes"
    _write(statutes / "federal.yaml", _UNMAPPED_US_RULESPEC)
    _write(root / "us-al" / "state.yaml", _UNMAPPED_US_RULESPEC)
    (root / root.name).symlink_to(statutes, target_is_directory=True)

    report = build_policyengine_coverage_report(root)
    assert [item["legal_id"] for item in report["items"]] == [
        "us-al:state#brand_new_state_helper_xyz",
        "us:statutes/federal#brand_new_state_helper_xyz",
    ]


def test_coverage_prunes_excluded_directories_and_file_aliases(
    tmp_path, isolated_git, monkeypatch
):
    root = _git_checkout(tmp_path / "rulespec-us")
    crate = root / root.name
    stray = crate / "fixtures" / "stray.yaml"
    state = root / "us-al" / "state.yaml"
    _write(stray, _UNMAPPED_US_RULESPEC)
    _write(state, _UNMAPPED_US_RULESPEC)
    _write(root / "statutes" / "federal.yaml", _UNMAPPED_US_RULESPEC)
    (root / "stray_alias.yaml").symlink_to(stray)
    (root / "state_alias.yaml").symlink_to(state)

    walk = Path.walk
    visited = set()

    def record_walk(path, *args, **kwargs):
        for entry in walk(path, *args, **kwargs):
            visited.add(entry[0])
            yield entry

    monkeypatch.setattr(Path, "walk", record_walk)
    report = build_policyengine_coverage_report(root)

    assert [item["legal_id"] for item in report["items"]] == [
        "us-al:state#brand_new_state_helper_xyz",
        "us:statutes/federal#brand_new_state_helper_xyz",
    ]
    assert root in visited
    assert not any(directory.is_relative_to(crate) for directory in visited)


def test_coverage_excludes_program_specs_in_a_same_named_crate(tmp_path, isolated_git):
    root = _git_checkout(tmp_path / "rulespec-nz")
    _write(root / "nz" / "example.yaml", _NZ_RULESPEC)
    program_path = "programs/nz/example/current.yaml"
    _write(root / program_path, "program: nz/example\noutputs: [real]\n")
    _write(root / root.name / program_path, "program: nz/example\noutputs: [stray]\n")

    report = build_policyengine_coverage_report(root)
    assert [item["legal_id"] for item in report["items"]] == [
        "nz:example#nz_example_amount",
        "nz:programs/example/current#real",
    ]


def test_bounded_probe_keeps_an_ambiguous_root_with_a_late_header(tmp_path):
    root = tmp_path / "rulespec-nz"
    _write_rust_crate(root / root.name)
    comment = "#" + (" " * (256 * 1024)) + "\n"
    _write(root / "late.yaml", comment + _NZ_RULESPEC)

    assert not repo_routing._holds_rulespec_module(root)
    report = build_policyengine_coverage_report(root)
    assert [item["legal_id"] for item in report["items"]] == [
        "nz:late#nz_example_amount"
    ]


def test_probe_recognizes_quoted_top_level_yaml_keys(tmp_path):
    root = tmp_path / "rulespec-nz"
    _write(root / "quoted.yaml", _NZ_RULESPEC.replace("format:", '"format":'))

    assert repo_routing._holds_rulespec_module(root)


def test_probe_does_not_combine_top_level_keys_from_different_documents(tmp_path):
    root = tmp_path / "rulespec-nz"
    _write(root / "split.yaml", "format: rulespec/v1\n---\nrules: []\n")

    assert not repo_routing._holds_rulespec_module(root)


def test_enumerating_content_dirs_does_not_list_unreadable_content(
    tmp_path, isolated_git, monkeypatch
):
    root = _git_checkout(tmp_path / "rulespec-nz", _NZ_ORIGIN)
    content = root / "nz"
    content.mkdir()
    iterdir = Path.iterdir

    def guarded_iterdir(path):
        if path == content:
            raise PermissionError(path)
        return iterdir(path)

    monkeypatch.setattr(Path, "iterdir", guarded_iterdir)

    assert iter_jurisdiction_content_dirs(root) == [("nz", content)]


def test_outer_dir_named_like_an_inner_checkout_counts_each_output_once(
    tmp_path, isolated_git
):
    """A ``rulespec-nz`` directory around a renamed clone does not rescan it.

    The outer directory has no same-named child, so it stays a candidate
    under the ``nz`` prefix, but its walk skips the clone, which is a
    checkout of its own.
    """
    workspace = tmp_path / "rulespec-nz"
    clone = _git_checkout(workspace / "rulespec-nz-clean.abcd", _NZ_ORIGIN)
    _write(clone / "nz" / "acts" / "example.yaml", _NZ_RULESPEC)
    _write_rust_crate(clone / "rulespec-nz")
    _write(clone / "rulespec-nz" / "fixtures" / "stray.yaml", _NZ_RULESPEC)

    assert iter_jurisdiction_content_dirs(workspace) == [
        ("nz", workspace),
        ("nz", clone / "nz"),
    ]

    report = build_policyengine_coverage_report(workspace)

    assert [item["legal_id"] for item in report["items"]] == [
        "nz:acts/example#nz_example_amount"
    ]


@pytest.mark.parametrize(
    "decoy",
    [
        ".github/workflows/ci.yml",
        "ci.yml",
        "lint.yaml",
        "config.yaml/",
        "us-al-fixtures/",
    ],
)
def test_same_named_child_without_a_module_is_not_content(tmp_path, decoy):
    """A same-named child that holds no RuleSpec module does not hide the root.

    CI YAML, YAML with a top-level ``rules:`` key but no
    ``format: rulespec/v1``, a directory named ``config.yaml`` and an empty
    jurisdiction-looking directory are not modules, so the legacy root's own
    module makes the root the checkout.
    """
    root = tmp_path / "rulespec-us-al"
    _write(root / "policies" / "dhr" / "poe.yaml", _UNMAPPED_US_RULESPEC)
    child = root / "rulespec-us-al"
    if decoy.endswith("/"):
        (child / decoy).mkdir(parents=True)
    elif decoy == "lint.yaml":
        _write(child / decoy, "rules:\n  - id: no-print\n    pattern: print(...)\n")
    else:
        _write(child / decoy, "on: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n")

    assert not repo_routing._holds_rulespec_module(child)
    assert iter_jurisdiction_content_dirs(root) == [("us-al", root)]

    report = build_policyengine_coverage_report(root)

    assert [item["legal_id"] for item in report["items"]] == [
        "us-al:policies/dhr/poe#brand_new_state_helper_xyz"
    ]


def test_module_probe_skips_build_dirs_and_stops_at_the_first_module(
    tmp_path, monkeypatch
):
    """The content probe never enters ``target/`` and stops at the first module."""
    crate = tmp_path / "rulespec-nz"
    _write_rust_crate(crate)
    _write(crate / "target" / "debug" / "fixture.yaml", _NZ_RULESPEC)
    _write(crate / "node_modules" / "pkg" / "fixture.yaml", _NZ_RULESPEC)
    _write(crate / ".cache" / "fixture.yaml", _NZ_RULESPEC)

    assert not repo_routing._holds_rulespec_module(crate)

    _write(crate / "a" / "first.yaml", _NZ_RULESPEC)
    _write(crate / "b" / "second.yaml", _NZ_RULESPEC)
    visited: set[Path] = set()
    real_walk = os.walk

    def recording_walk(top, *args, **kwargs):
        for entry in real_walk(top, *args, **kwargs):
            visited.add(Path(entry[0]))
            yield entry

    monkeypatch.setattr(os, "walk", recording_walk)

    assert repo_routing._holds_rulespec_module(crate)
    assert visited == {crate, crate / "a"}


def test_direct_legacy_root_is_enumerated(tmp_path):
    """``--root <rulespec-us-al>`` should scan legacy standalone checkouts."""
    root = tmp_path / "rulespec-us-al"
    _write(root / "policies" / "dhr" / "poe.yaml", _UNMAPPED_US_RULESPEC)

    report = build_policyengine_coverage_report(root)

    assert [item["legal_id"] for item in report["items"]] == [
        "us-al:policies/dhr/poe#brand_new_state_helper_xyz"
    ]
    assert {item["repo"] for item in report["items"]} == {"rulespec-us-al"}


def test_kansas_tanf_keesm_prefix_is_classified_not_comparable(tmp_path):
    """Kansas KEESM 7411 source helpers are explicit non-comparable TANF slices."""
    root = tmp_path / "rulespec-us"
    _write(
        root / "us-ks" / "policies" / "dcf" / "keesm" / "keesm7410.yaml",
        _KS_TANF_RULESPEC,
    )

    report = build_policyengine_coverage_report(root, program="tanf")

    assert len(report["items"]) == 1
    item = report["items"][0]
    assert item["legal_id"] == (
        "us-ks:policies/dcf/keesm/keesm7410#ks_tanf_maximum_benefit"
    )
    assert item["repo"] == "rulespec-us-ks"
    assert item["status"] == "known_not_comparable"
    assert item["mapping_type"] == "not_comparable"
    assert item["policyengine_variable"] == "ks_tanf_maximum_benefit"


def test_utah_fep_payment_standard_is_comparable_but_table_rows_are_not(tmp_path):
    """Utah DWS Table 1 has one PE oracle surface and three raw table rows."""
    root = tmp_path / "rulespec-us"
    rulespec_path = (
        root
        / "us-ut"
        / "policies"
        / "dws"
        / "eligibility-manual"
        / "table-1-financial-monthly-income-limits.yaml"
    )
    _write(rulespec_path, _UT_FEP_TABLE_RULESPEC)
    _write(
        rulespec_path.with_name("table-1-financial-monthly-income-limits.test.yaml"),
        """- name: Utah FEP payment standard size two
  period: 2026-01
  input:
    us-ut:policies/dws/eligibility-manual/table-1-financial-monthly-income-limits#input.assistance_unit_size: 2
  output:
    us-ut:policies/dws/eligibility-manual/table-1-financial-monthly-income-limits#ut_fep_payment_standard: 531
""",
    )

    report = build_policyengine_coverage_report(root, program="tanf")
    items_by_rule = {item["rule_name"]: item for item in report["items"]}

    assert report["status_counts"] == {
        "comparable": 1,
        "known_not_comparable": 3,
    }

    payment_standard = items_by_rule["ut_fep_payment_standard"]
    assert payment_standard["status"] == "comparable"
    assert payment_standard["mapping_type"] == "direct_variable"
    assert payment_standard["policyengine_variable"] == "ut_fep_payment_standard"
    assert payment_standard["tested"] is True
    assert payment_standard["test_output_count"] == 1

    for rule_name in (
        "gross_income_test_limit",
        "net_income_test_snb",
        "fep_fep_tp_max_assistance",
    ):
        item = items_by_rule[rule_name]
        assert item["status"] == "known_not_comparable"
        assert item["mapping_type"] == "not_comparable"


def test_utah_fep_r986_200_239_gross_income_and_work_expense_mappings(tmp_path):
    """R986-200-239 maps exact PE parameters/predicates and classifies helpers."""
    root = tmp_path / "rulespec-us"
    rulespec_path = (
        root / "us-ut" / "regulations" / "admin-rules" / "r986" / "200" / "239.yaml"
    )
    _write(rulespec_path, _UT_FEP_R986_239_RULESPEC)
    _write(
        rulespec_path.with_name("239.test.yaml"),
        """- name: Utah FEP gross-income limit rate
  period: 2024-01
  input:
    us-ut:regulations/admin-rules/r986/200/239#input.standard_needs_budget_for_household_size: 1000
    us-ut:regulations/admin-rules/r986/200/239#input.household_gross_countable_income: 1850
    us-ut:regulations/admin-rules/r986/200/239#input.employed_person_count_in_household_unit: 2
  output:
    us-ut:regulations/admin-rules/r986/200/239#gross_countable_income_snb_percentage_limit: 1.85
    us-ut:regulations/admin-rules/r986/200/239#financial_assistance_gross_countable_income_eligible: holds
    us-ut:regulations/admin-rules/r986/200/239#work_expense_allowance_per_employed_person: 100
""",
    )

    report = build_policyengine_coverage_report(root, program="tanf")
    items_by_rule = {item["rule_name"]: item for item in report["items"]}

    assert report["status_counts"] == {
        "comparable": 3,
        "known_not_comparable": 2,
    }

    gross_rate = items_by_rule["gross_countable_income_snb_percentage_limit"]
    assert gross_rate["status"] == "comparable"
    assert gross_rate["mapping_type"] == "parameter_value"
    assert (
        gross_rate["policyengine_parameter"]
        == "gov.states.ut.dwf.fep.income.gross_income_limit.rate"
    )
    assert gross_rate["tested"] is True

    gross_eligible = items_by_rule[
        "financial_assistance_gross_countable_income_eligible"
    ]
    assert gross_eligible["status"] == "comparable"
    assert gross_eligible["mapping_type"] == "direct_variable"
    assert gross_eligible["policyengine_variable"] == "ut_fep_gross_income_eligible"
    assert gross_eligible["tested"] is True

    work_allowance = items_by_rule["work_expense_allowance_per_employed_person"]
    assert work_allowance["status"] == "comparable"
    assert work_allowance["mapping_type"] == "parameter_value"
    assert (
        work_allowance["policyengine_parameter"]
        == "gov.states.ut.dwf.fep.income.deductions.work_expense_allowance.amount"
    )
    assert work_allowance["tested"] is True

    for rule_name in (
        "financial_assistance_gross_countable_income_limit",
        "work_expense_allowance_deduction",
    ):
        item = items_by_rule[rule_name]
        assert item["status"] == "known_not_comparable"
        assert item["mapping_type"] == "not_comparable"


def test_medicaid_emergency_exact_mapping_overrides_source_prefix(tmp_path):
    """42 USC 1396b(v)'s final emergency-Medicaid output is comparable while
    neighboring source-level helpers remain explicitly non-comparable."""
    root = tmp_path / "rulespec-us"
    _write(
        root / "us" / "statutes" / "42" / "1396b" / "v.yaml",
        """format: rulespec/v1
rules:
  - name: is_emergency_medicaid_eligible
    kind: derived
    versions:
      - effective_from: '2026-01-01'
        formula: has_emergency_medical_condition
  - name: emergency_medical_condition_exists
    kind: derived
    versions:
      - effective_from: '2026-01-01'
        formula: sudden_onset_condition
""",
    )

    report = build_policyengine_coverage_report(root, program="medicaid")
    items_by_rule = {item["rule_name"]: item for item in report["items"]}

    emergency = items_by_rule["is_emergency_medicaid_eligible"]
    assert emergency["legal_id"] == (
        "us:statutes/42/1396b/v#is_emergency_medicaid_eligible"
    )
    assert emergency["status"] == "comparable"
    assert emergency["mapping_type"] == "direct_variable"
    assert emergency["policyengine_variable"] == "is_emergency_medicaid_eligible"

    helper = items_by_rule["emergency_medical_condition_exists"]
    assert helper["legal_id"] == (
        "us:statutes/42/1396b/v#emergency_medical_condition_exists"
    )
    assert helper["status"] == "known_not_comparable"
    assert helper["mapping_type"] == "not_comparable"


def test_monorepo_country_directory_is_not_doubled(tmp_path):
    """Country-level content in ``rulespec-us/us`` keeps the ``us:`` prefix."""
    root = tmp_path / "mono"
    _write(
        root / "rulespec-us" / "us" / "statutes" / "26" / "9999.yaml",
        _UNMAPPED_US_RULESPEC,
    )

    report = build_policyengine_coverage_report(root)
    ids = [item["legal_id"] for item in report["items"]]

    assert ids == ["us:statutes/26/9999#brand_new_state_helper_xyz"]
    assert _malformed_doubled_ids(report) == []


def test_monorepo_uk_jurisdiction_directories(tmp_path):
    """``uk`` and ``uk-kingston-upon-thames`` directories keep their prefixes."""
    root = tmp_path / "mono"
    _write(
        root
        / "rulespec-uk"
        / "uk-kingston-upon-thames"
        / "policies"
        / "kingston-upon-thames"
        / "council-tax-reduction.yaml",
        _UNMAPPED_UK_RULESPEC,
    )
    _write(
        root / "rulespec-uk" / "uk" / "policies" / "govuk" / "child-benefit.yaml",
        _UNMAPPED_UK_RULESPEC,
    )

    report = build_policyengine_coverage_report(root)
    ids = {item["legal_id"] for item in report["items"]}

    assert ids == {
        "uk-kingston-upon-thames:policies/kingston-upon-thames/"
        "council-tax-reduction#brand_new_local_helper_xyz",
        "uk:policies/govuk/child-benefit#brand_new_local_helper_xyz",
    }
    assert _malformed_doubled_ids(report) == []
    repos = {item["repo"] for item in report["items"]}
    assert repos == {"rulespec-uk", "rulespec-uk-kingston-upon-thames"}


def test_uk_vat_policy_outputs_are_classified_not_comparable(tmp_path):
    """Firm-level GOV.UK VAT outputs are explicit non-comparable UK surfaces."""
    root = tmp_path / "mono"
    _write(
        root / "rulespec-uk" / "uk" / "policies" / "govuk" / "vat.yaml",
        _UK_VAT_RULESPEC,
    )

    report = build_policyengine_coverage_report(root)

    assert report["total_outputs"] == 3
    assert report["status_counts"] == {"known_not_comparable": 3}
    items_by_id = {item["legal_id"]: item for item in report["items"]}
    for legal_id in (
        "uk:policies/govuk/vat#vat_registration_threshold",
        "uk:policies/govuk/vat#firm_vat_registered",
        "uk:policies/govuk/vat#net_vat_liability",
    ):
        item = items_by_id[legal_id]
        assert item["repo"] == "rulespec-uk"
        assert item["program"] == "vat"
        assert item["status"] == "known_not_comparable"
        assert item["mapping_type"] == "not_comparable"


def test_uk_companies_act_small_company_outputs_are_not_comparable(tmp_path):
    """Companies Act firm-accounting outputs are outside PolicyEngine UK."""
    root = tmp_path / "mono"
    _write(
        root / "rulespec-uk" / "uk" / "statutes" / "ukpga" / "2006" / "46" / "382.yaml",
        _UK_COMPANIES_ACT_SMALL_COMPANY_RULESPEC,
    )

    report = build_policyengine_coverage_report(root)

    assert report["total_outputs"] == 3
    assert report["status_counts"] == {"known_not_comparable": 3}
    items_by_id = {item["legal_id"]: item for item in report["items"]}
    for legal_id in (
        "uk:statutes/ukpga/2006/46/382#small_company_annual_turnover_threshold",
        "uk:statutes/ukpga/2006/46/382#small_company_qualifying_conditions_met",
        "uk:statutes/ukpga/2006/46/382#company_qualifies_as_small",
    ):
        item = items_by_id[legal_id]
        assert item["repo"] == "rulespec-uk"
        assert item["program"] == "companies_act"
        assert item["status"] == "known_not_comparable"
        assert item["mapping_type"] == "not_comparable"


def test_uk_dpa_2018_s157_penalty_cap_outputs_are_not_comparable(tmp_path):
    """UK GDPR enforcement-penalty caps are outside PolicyEngine UK."""
    root = tmp_path / "mono"
    _write(
        root / "rulespec-uk" / "uk" / "statutes" / "ukpga" / "2018" / "12" / "157.yaml",
        _UK_DPA_2018_S157_RULESPEC,
    )

    report = build_policyengine_coverage_report(root)

    assert report["total_outputs"] == 8
    assert report["status_counts"] == {"known_not_comparable": 8}
    items_by_id = {item["legal_id"]: item for item in report["items"]}
    for rule_name in (
        "uk_gdpr_higher_maximum_fixed_penalty_amount",
        "uk_gdpr_higher_maximum_penalty_amount",
        "uk_gdpr_higher_maximum_turnover_amount",
        "uk_gdpr_higher_maximum_turnover_percentage",
        "uk_gdpr_standard_maximum_fixed_penalty_amount",
        "uk_gdpr_standard_maximum_penalty_amount",
        "uk_gdpr_standard_maximum_turnover_amount",
        "uk_gdpr_standard_maximum_turnover_percentage",
    ):
        item = items_by_id[f"uk:statutes/ukpga/2018/12/157#{rule_name}"]
        assert item["repo"] == "rulespec-uk"
        assert item["program"] == "data_protection"
        assert item["status"] == "known_not_comparable"
        assert item["mapping_type"] == "not_comparable"


def test_belgium_outputs_are_policyengine_non_comparable(tmp_path):
    """Belgium uses EUROMOD/FANTASI household oracles, not PolicyEngine."""
    root = tmp_path / "mono" / "rulespec-be"
    jurisdictions = {
        "be": "statutes/cir-92/article-1.yaml",
        "be-bru": "regulations/housing/example.yaml",
        "be-dg": "regulations/family/example.yaml",
        "be-vlg": "regulations/social-protection/example.yaml",
        "be-wal": "regulations/housing/example.yaml",
    }
    for prefix, relative in jurisdictions.items():
        _write(root / prefix / relative, _BELGIUM_RULESPEC)

    report = build_policyengine_coverage_report(root.parent)

    assert report["total_outputs"] == 5
    assert report["status_counts"] == {"known_not_comparable": 5}
    items_by_id = {item["legal_id"]: item for item in report["items"]}
    for prefix, relative in jurisdictions.items():
        legal_id = (
            f"{prefix}:{Path(relative).with_suffix('').as_posix()}"
            "#household_benefit_amount"
        )
        item = items_by_id[legal_id]
        assert item["repo"] == f"rulespec-{prefix}"
        assert item["status"] == "known_not_comparable"
        assert item["mapping_type"] == "not_comparable"
        assert item["candidate_priority"] == "P4"


def test_canada_outputs_are_policyengine_non_comparable(tmp_path):
    """Canada outputs are not yet backed by one-to-one PolicyEngine targets."""
    root = tmp_path / "mono" / "rulespec-ca"
    _write(root / "policies" / "cra" / "t1-2026" / "federal-tax.yaml", _CANADA_RULESPEC)

    report = build_policyengine_coverage_report(root.parent)

    assert report["total_outputs"] == 1
    assert report["status_counts"] == {"known_not_comparable": 1}
    item = report["items"][0]
    assert (
        item["legal_id"]
        == "ca:policies/cra/t1-2026/federal-tax#federal_tax_on_taxable_income"
    )
    assert item["repo"] == "rulespec-ca"
    assert item["status"] == "known_not_comparable"
    assert item["mapping_type"] == "not_comparable"
    assert item["candidate_priority"] == "P4"


def test_monorepo_program_directory_is_not_a_jurisdiction(tmp_path):
    """``programs/`` emits program specs without becoming a fake jurisdiction."""
    root = tmp_path / "mono"
    _write(
        root / "rulespec-us" / "us-al" / "policies" / "dhr" / "poe.yaml",
        _UNMAPPED_US_RULESPEC,
    )
    # A shared non-encoding directory holding non-rulespec program manifests.
    _write(
        root / "rulespec-us" / "programs" / "us-al" / "snap" / "fy-2026.yaml",
        "program: us-al/snap\noutputs:\n  - snap_eligible\n",
    )

    report = build_policyengine_coverage_report(root)
    ids = [item["legal_id"] for item in report["items"]]

    assert ids == [
        "us-al:policies/dhr/poe#brand_new_state_helper_xyz",
        "us-al:programs/snap/fy-2026#snap_eligible",
    ]
    assert all(not legal_id.startswith("programs:") for legal_id in ids)


def test_fake_monorepo_produces_no_malformed_country_doubled_ids(tmp_path):
    """A classifier run over a fake multi-jurisdiction monorepo emits zero
    malformed ``<country>:<country>-`` IDs."""
    root = tmp_path / "mono"
    jurisdiction_files = {
        ("rulespec-us", "us"): "statutes/26/100.yaml",
        ("rulespec-us", "us-al"): "policies/dhr/poe/100.yaml",
        ("rulespec-us", "us-ca"): "regulations/mpp/63-300/1.yaml",
        ("rulespec-us", "us-ny"): "policies/otda/snap/100.yaml",
        ("rulespec-us", "us-tx"): "policies/hhsc/snap/100.yaml",
        ("rulespec-uk", "uk"): "policies/govuk/child-benefit.yaml",
        ("rulespec-uk", "uk-kingston-upon-thames"): (
            "policies/kingston-upon-thames/council-tax-reduction.yaml"
        ),
    }
    for (checkout, prefix), rel in jurisdiction_files.items():
        content = (
            _UNMAPPED_UK_RULESPEC if prefix.startswith("uk") else _UNMAPPED_US_RULESPEC
        )
        _write(root / checkout / prefix / rel, content)

    report = build_policyengine_coverage_report(root)

    assert _malformed_doubled_ids(report) == []
    prefixes = {item["legal_id"].split(":", 1)[0] for item in report["items"]}
    assert prefixes == {
        "us",
        "us-al",
        "us-ca",
        "us-ny",
        "us-tx",
        "uk",
        "uk-kingston-upon-thames",
    }


def test_multi_checkout_symlink_layout_matches_ci(tmp_path):
    """Mirror CI: the workspace root holds a real consumer monorepo checkout
    plus a sibling-checkout symlink to a nested second monorepo. Both walk
    correctly, output IDs are not doubled, and the symlinked checkout's outputs
    are not double-counted (the resolved-path dedup collapses the symlink and
    the nested checkout)."""
    workspace = tmp_path / "work"
    workspace.mkdir()
    consumer = workspace / "rulespec-uk"
    _write(
        consumer
        / "uk-kingston-upon-thames"
        / "policies"
        / "kingston-upon-thames"
        / "council-tax-reduction.yaml",
        _UNMAPPED_UK_RULESPEC,
    )
    _write(
        consumer / "uk" / "policies" / "govuk" / "child-benefit.yaml",
        _UNMAPPED_UK_RULESPEC,
    )

    # A second monorepo nested under the consumer checkout's _axiom/ directory,
    # exposed at the workspace root through a sibling-checkout symlink.
    nested_us = consumer / "_axiom" / "rulespec-us"
    _write(
        nested_us / "us-al" / "policies" / "dhr" / "poe.yaml",
        _UNMAPPED_US_RULESPEC,
    )
    _write(
        nested_us / "us" / "statutes" / "26" / "9999.yaml",
        _UNMAPPED_US_RULESPEC,
    )
    os.symlink(nested_us, workspace / "rulespec-us")

    report = build_policyengine_coverage_report(workspace)

    ids = sorted(item["legal_id"] for item in report["items"])
    assert ids == [
        "uk-kingston-upon-thames:policies/kingston-upon-thames/"
        "council-tax-reduction#brand_new_local_helper_xyz",
        "uk:policies/govuk/child-benefit#brand_new_local_helper_xyz",
        "us-al:policies/dhr/poe#brand_new_state_helper_xyz",
        "us:statutes/26/9999#brand_new_state_helper_xyz",
    ]
    # No output is attributed twice despite the symlink + nested checkout.
    assert len(ids) == len(set(ids))
    assert _malformed_doubled_ids(report) == []

    # The reported file path keeps the symlink-name prefix (``rulespec-us/...``)
    # so CI's changed-file matching against ``<consumer-repo>/<path>`` works.
    files_by_id = {item["legal_id"]: item["file"] for item in report["items"]}
    assert (
        files_by_id["us-al:policies/dhr/poe#brand_new_state_helper_xyz"]
        == "rulespec-us/us-al/policies/dhr/poe.yaml"
    )
    assert (
        files_by_id["uk:policies/govuk/child-benefit#brand_new_local_helper_xyz"]
        == "rulespec-uk/uk/policies/govuk/child-benefit.yaml"
    )


def test_legacy_and_monorepo_unmapped_outputs_match_for_real_prefix(tmp_path):
    """A genuinely-new (unmapped) output remains unmapped in both layouts,
    confirming the registry lookup is keyed on the same canonical ID."""
    monorepo_root = tmp_path / "mono"
    _write(
        monorepo_root / "rulespec-us" / "us-zz" / "policies" / "new" / "x.yaml",
        _UNMAPPED_US_RULESPEC,
    )
    legacy_root = tmp_path / "legacy"
    _write(
        legacy_root / "rulespec-us-zz" / "policies" / "new" / "x.yaml",
        _UNMAPPED_US_RULESPEC,
    )

    monorepo_report = build_policyengine_coverage_report(monorepo_root)
    legacy_report = build_policyengine_coverage_report(legacy_root)

    assert monorepo_report["status_counts"] == {"unmapped": 1}
    assert legacy_report["status_counts"] == {"unmapped": 1}
    assert [item["legal_id"] for item in monorepo_report["items"]] == [
        item["legal_id"] for item in legacy_report["items"]
    ]
