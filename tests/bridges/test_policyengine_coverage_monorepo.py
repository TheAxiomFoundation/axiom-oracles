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

from axiom_oracles.bridges import coverage
from axiom_oracles.bridges.coverage import (
    build_policyengine_coverage_report,
)
from axiom_oracles.bridges.jurisdiction import jurisdiction_prefix
from axiom_oracles.bridges.registry import PolicyEngineOracleRegistry
from axiom_oracles.bridges.repo_routing import (
    canonical_rulespec_repo_name,
    iter_jurisdiction_content_dirs,
)
from axiom_oracles.bridges.rulespec_paths import (
    _rulespec_public_item_keys,
    _rulespec_repo_alias_parent,
)
from axiom_oracles.rulespec_roots import NonCanonicalRuleSpecRoot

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


def _isolate_git_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in tuple(os.environ):
        if name.startswith("GIT_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "none")


@pytest.fixture(autouse=True)
def isolated_git_environment(monkeypatch):
    _isolate_git_environment(monkeypatch)


def _init_rulespec_checkout(checkout: Path, repo_name: str | None = None) -> None:
    subprocess.run(["git", "init", "-q", "--template=", checkout], check=True)
    if repo_name is not None:
        with (checkout / ".git/config").open("a", encoding="utf-8") as config:
            config.write(f'[remote "origin"]\n\turl = ../{repo_name}.git\n')


def test_routing_ignores_inherited_git_paths(tmp_path, monkeypatch):
    checkout = tmp_path / "renamed"
    _init_rulespec_checkout(checkout, "rulespec-zz")
    (checkout / "zz").mkdir()

    monkeypatch.setenv("GIT_DIR", str(tmp_path / "nonexistent-git-dir"))
    monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path / "nonexistent-work-tree"))

    assert iter_jurisdiction_content_dirs(checkout) == [("zz", checkout / "zz")]
    assert canonical_rulespec_repo_name(checkout) == "rulespec-zz"


def test_git_fixture_environment_drops_outer_repository_selectors(monkeypatch):
    selectors = {
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_COMMON_DIR",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_CEILING_DIRECTORIES",
        "GIT_NAMESPACE",
        "GIT_PREFIX",
        "GIT_CONFIG_COUNT",
        "GIT_CONFIG_PARAMETERS",
    }
    for name in selectors:
        monkeypatch.setenv(name, "nonexistent-synthetic-selector")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "nonexistent-synthetic-config")

    _isolate_git_environment(monkeypatch)

    active_git_names = {name for name in os.environ if name.startswith("GIT_")}
    assert selectors.isdisjoint(active_git_names)
    expected = {
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_ALLOW_PROTOCOL": "none",
    }
    assert all(os.environ.get(name) == value for name, value in expected.items())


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


@pytest.mark.parametrize("dirname", ["nz-fix", "rulespec-nz-clean.abcd", "rulespec-nz"])
def test_coverage_routes_checkout_by_origin(tmp_path, dirname):
    root = tmp_path / dirname
    _init_rulespec_checkout(root, "rulespec-nz")
    _write(root / "nz/acts/example.yaml", _UNMAPPED_US_RULESPEC)
    _write(root / "rulespec-nz/Cargo.toml", '[package]\nname = "rulespec-nz"\n')
    _write(root / "rulespec-nz/fixtures/stray.yaml", _UNMAPPED_US_RULESPEC)

    report = build_policyengine_coverage_report(root)

    assert [item["legal_id"] for item in report["items"]] == [
        "nz:acts/example#brand_new_state_helper_xyz"
    ]
    assert report["items"][0]["repo"] == "rulespec-nz"

    # A subdirectory inherits the origin but is not a checkout.
    assert build_policyengine_coverage_report(root / "nz")["items"] == []

    # A separate checkout in the same location must remain discoverable.
    _init_rulespec_checkout(root / "rulespec-nz")
    _write(root / "nz-test/acts/local.yaml", _UNMAPPED_US_RULESPEC)
    report = build_policyengine_coverage_report(root)
    assert {item["legal_id"]: item["repo"] for item in report["items"]} == {
        "nz:acts/example#brand_new_state_helper_xyz": "rulespec-nz",
        "nz:fixtures/stray#brand_new_state_helper_xyz": "rulespec-nz",
        "nz-test:acts/local#brand_new_state_helper_xyz": "rulespec-nz-test",
    }


@pytest.fixture
def renamed_rulespec_checkout(tmp_path):
    checkout = tmp_path / "rulespec-scratch" / "nz-fix"
    _init_rulespec_checkout(checkout, "rulespec-nz")
    return checkout


@pytest.mark.parametrize("root_kind", ["direct", "workspace"])
@pytest.mark.parametrize("nested_kind", ["same-worktree", "independent"])
def test_coverage_labels_renamed_checkout_under_rulespec_parent(
    tmp_path, monkeypatch, renamed_rulespec_checkout, root_kind, nested_kind
):
    checkout = renamed_rulespec_checkout
    fixture_file = "nz/acts/example.yaml"
    _write(checkout / fixture_file, "")
    nested = checkout / "rulespec-nz-engine"
    nested_file = f"{nested.name}/fixtures/stray.yaml"
    _write(checkout / nested_file, "")
    if nested_kind == "independent":
        _init_rulespec_checkout(nested, "rulespec-nz-test")
    else:
        _write(nested / "Cargo.toml", '[package]\nname = "rulespec-nz-engine"\n')
    monkeypatch.setattr(
        coverage, "load_policyengine_registry", PolicyEngineOracleRegistry
    )
    monkeypatch.setattr(
        coverage,
        "_load_rulespec_payload",
        lambda _: {"rules": [{"name": "nz_example_amount", "kind": "derived"}]},
    )

    root = checkout
    if root_kind == "workspace":
        root = tmp_path / "workspace"
        root.mkdir()
        (root / "rulespec-nz").symlink_to(checkout, target_is_directory=True)
        (root / nested.name).symlink_to(nested, target_is_directory=True)
        fixture_file = f"rulespec-nz/{fixture_file}"

    report = build_policyengine_coverage_report(root)

    expected = {"nz:acts/example#nz_example_amount": ("rulespec-nz", fixture_file)}
    if nested_kind == "independent":
        expected["nz-test:fixtures/stray#nz_example_amount"] = (
            "rulespec-nz-test",
            nested_file,
        )
    observed = {
        item["legal_id"]: (item["repo"], item["file"]) for item in report["items"]
    }
    assert observed == expected
    assert report["total_outputs"] == len(expected)
    assert report["duplicate_outputs_collapsed"] == 0
    assert report["repos"] == [
        {"repo": repo, "total_outputs": 1, "status_counts": {"unmapped": 1}}
        for repo, _ in expected.values()
    ]


def test_renamed_checkout_naming_callers(renamed_rulespec_checkout):
    checkout = renamed_rulespec_checkout
    (checkout / "nz").mkdir()
    local = checkout / "nz-test"
    local.mkdir()
    programs = checkout / "programs"
    programs.mkdir()

    assert canonical_rulespec_repo_name(checkout) == "rulespec-nz"
    assert canonical_rulespec_repo_name(local) == "rulespec-nz-test"
    assert canonical_rulespec_repo_name(programs) is None
    assert jurisdiction_prefix(local) == "nz-test"
    original_id = "nz-fix:nz/acts/example#nz_example_amount"
    assert _rulespec_public_item_keys(
        {"id": original_id}, policy_repo_path=checkout
    ) == {
        original_id,
        "nz:acts/example#nz_example_amount",
    }
    with pytest.raises(NonCanonicalRuleSpecRoot):
        _rulespec_repo_alias_parent(checkout)


def test_renamed_directory_without_git_is_not_a_checkout(tmp_path):
    root = tmp_path / "nz-fix"
    (root / "nz").mkdir(parents=True)

    assert iter_jurisdiction_content_dirs(root) == []


def test_rulespec_named_subdirectory_does_not_inherit_checkout_identity(
    renamed_rulespec_checkout,
):
    checkout = renamed_rulespec_checkout
    (checkout / "nz").mkdir()
    export = checkout / "rulespec-nz-export"
    (export / "nz").mkdir(parents=True)

    assert iter_jurisdiction_content_dirs(export) == []
    assert canonical_rulespec_repo_name(export) is None


@pytest.mark.parametrize("root_kind", ["direct", "workspace"])
def test_workspace_link_to_plain_copy_inside_rulespec_worktree(
    tmp_path, monkeypatch, root_kind
):
    consumer = tmp_path / "consumer"
    _init_rulespec_checkout(consumer, "rulespec-uk")
    copy = consumer / "_axiom" / "rulespec-us"
    (copy / "us-al").mkdir(parents=True)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    link = workspace / "rulespec-us"
    link.symlink_to(copy, target_is_directory=True)

    (consumer / "uk").mkdir()
    _write(copy / "programs/us-al/example/period.yaml", "")
    monkeypatch.setattr(
        coverage, "load_policyengine_registry", PolicyEngineOracleRegistry
    )
    monkeypatch.setattr(
        coverage,
        "_load_program_spec_payload",
        lambda _: {"program": "us-al/example", "outputs": ["example_output"]},
    )
    root = workspace if root_kind == "workspace" else copy

    assert iter_jurisdiction_content_dirs(root) == []
    report = build_policyengine_coverage_report(root)
    assert report["items"] == []
    assert report["total_outputs"] == 0
    assert report["repos"] == []

    _init_rulespec_checkout(copy, "rulespec-us")
    checkout = link if root_kind == "workspace" else copy
    assert iter_jurisdiction_content_dirs(root) == [
        ("us-al", checkout / "us-al"),
        ("us", checkout),
    ]
    report = build_policyengine_coverage_report(root)
    assert [item["legal_id"] for item in report["items"]] == [
        "us-al:programs/example/period#example_output"
    ]
    assert report["total_outputs"] == 1
    assert report["repos"] == [
        {"repo": "rulespec-us", "total_outputs": 1, "status_counts": {"unmapped": 1}}
    ]


@pytest.mark.parametrize("target_kind", ["same-worktree", "independent"])
def test_same_named_checkout_symlink_respects_git_boundary(
    renamed_rulespec_checkout, target_kind
):
    checkout = renamed_rulespec_checkout
    (checkout / "nz").mkdir()
    target = checkout / "linked"
    (target / "nz-test").mkdir(parents=True)
    link = checkout / "rulespec-nz"
    link.symlink_to(target, target_is_directory=True)
    expected = [("nz", checkout / "nz")]
    if target_kind == "independent":
        _init_rulespec_checkout(target, "rulespec-nz-test")
        expected.append(("nz-test", link / "nz-test"))

    assert iter_jurisdiction_content_dirs(checkout) == expected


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


def test_named_export_is_discovered_inside_unrelated_git_workspace(tmp_path):
    workspace = tmp_path / "rulespec-nz"
    _init_rulespec_checkout(workspace, "unrelated-workspace")
    checkout = workspace / workspace.name
    jurisdiction = checkout / "nz-test"
    jurisdiction.mkdir(parents=True)

    assert iter_jurisdiction_content_dirs(workspace) == [
        ("nz-test", jurisdiction),
        ("nz", checkout),
    ]
    assert canonical_rulespec_repo_name(jurisdiction) == "rulespec-nz-test"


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


@pytest.mark.parametrize("with_git", [False, True], ids=["exports", "git-checkouts"])
def test_multi_checkout_symlink_layout_matches_ci(tmp_path, with_git):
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
    if with_git:
        _init_rulespec_checkout(consumer, "rulespec-uk")
        _init_rulespec_checkout(nested_us, "rulespec-us")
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
