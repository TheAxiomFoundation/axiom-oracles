import hashlib
import json
import shutil
import subprocess
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from axiom_oracles.bridges import snap_populace as snap_microcosm
from axiom_oracles.bridges.snap_populace import (
    COMMON_AXIOM_OUTPUT_ID_BY_LABEL,
    JURISDICTION_CONFIGS,
    Period,
    ProjectedCase,
    add_snapscreener_results,
    all_by_id,
    project_deduction_inputs,
    project_income_resource_inputs,
    project_jurisdiction_household_inputs,
    project_raw_utility_inputs,
    project_utility_allowance_type,
    projected_child_support_payment,
    run_axiom_cases,
    set_input_value,
)
from axiom_oracles.bridges.snapscreener import (
    file_sha256,
    project_payload,
    run_payloads,
    snapscreener_state_key,
)
from axiom_oracles.engine_identity import (
    ENGINE_RECEIPT_OUTPUT_ENV,
    EngineIdentityError,
    engine_binding_receipt_path,
    engine_receipt,
    record_engine_receipt,
)


def test_set_input_value_updates_every_matching_legal_input():
    inputs = {
        "us:policies/usda/snap/fy-2026-cola/maximum-allotments#input.household_size": 1,
        "us:policies/usda/snap/fy-2026-cola/deductions#input.household_size": 1,
        "us:policies/usda/snap/fy-2026-cola/income-eligibility-standards#input.household_size": 1,
    }

    set_input_value(inputs, "household_size", 4)

    assert set(inputs.values()) == {4}


def test_axiom_rules_env_forwards_only_canonical_checkouts(monkeypatch, tmp_path):
    """Worktree aliases, program directories and inherited roots stay out.

    Before the hard cut this env led with the renamed worktree, then the
    inherited ``AXIOM_RULESPEC_REPO_ROOTS`` and the program's parent
    directories.
    """
    workspace = tmp_path / "workspace"
    canonical = workspace / "rulespec-us"
    renamed = workspace / "rulespec-us-co"
    active_repo = tmp_path / "worktrees" / "rulespec-us-medicaid-primary-categories"
    inherited = tmp_path / "elsewhere" / "rulespec-us"
    program = active_repo / "us" / "statutes" / "42" / "1396a" / "a" / "10.yaml"
    for path in (canonical, renamed, inherited):
        path.mkdir(parents=True)
    program.parent.mkdir(parents=True)
    program.write_text("format: rulespec/v1\nrules: []\n", encoding="utf-8")
    monkeypatch.setenv("AXIOM_RULESPEC_REPO_ROOTS", str(inherited))
    monkeypatch.setenv("AXIOM_RULESPEC_REPO_ROOTS_EXCLUSIVE", "1")

    env = snap_microcosm.axiom_rules_env(program, workspace)

    roots = env["AXIOM_RULESPEC_REPO_ROOTS"].split(snap_microcosm.os.pathsep)
    assert roots == [str(canonical.resolve())]
    assert "AXIOM_RULESPEC_REPO_ROOTS_EXCLUSIVE" not in env


def test_axiom_rules_env_leads_with_the_program_checkout(tmp_path):
    """Control: a program inside a canonical checkout puts that checkout first."""
    workspace = tmp_path / "workspace"
    (workspace / "rulespec-us").mkdir(parents=True)
    active = tmp_path / "active" / "rulespec-us"
    program = active / "us" / "statutes" / "p.yaml"
    program.parent.mkdir(parents=True)
    program.write_text("format: rulespec/v1\nrules: []\n", encoding="utf-8")

    env = snap_microcosm.axiom_rules_env(program, workspace)

    assert env["AXIOM_RULESPEC_REPO_ROOTS"].split(snap_microcosm.os.pathsep) == [
        str(active.resolve()),
        str((workspace / "rulespec-us").resolve()),
    ]


def _dotdot_program(tmp_path, *, target_origin):
    """Return ``a/x/../rulespec-us/us/p.yaml`` where ``a/x`` links to ``b/sub``.

    The OS opens ``b/rulespec-us``, whose origin is ``target_origin``.
    Collapsing ``..`` first would name ``a/rulespec-us``, a canonical decoy.
    """
    import subprocess

    def checkout(path, origin):
        path.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(path)], check=True)
        subprocess.run(
            ["git", "-C", str(path), "remote", "add", "origin", origin], check=True
        )
        program = path / "us" / "p.yaml"
        program.parent.mkdir(parents=True)
        program.write_text("format: rulespec/v1\nrules: []\n", encoding="utf-8")

    checkout(tmp_path / "b" / "rulespec-us", target_origin)
    (tmp_path / "b" / "sub").mkdir()
    checkout(
        tmp_path / "a" / "rulespec-us",
        "https://github.com/TheAxiomFoundation/rulespec-us.git",
    )
    (tmp_path / "a" / "x").symlink_to(tmp_path / "b" / "sub", target_is_directory=True)
    workspace = tmp_path / "workspace"
    (workspace / "rulespec-us").mkdir(parents=True)
    return tmp_path / "a" / "x" / ".." / "rulespec-us" / "us" / "p.yaml", workspace


def test_axiom_rules_env_checks_the_checkout_the_os_opens(tmp_path):
    """``x/../rulespec-us`` with ``x`` linking into a fork checks the fork.

    The fork is refused and the lexical decoy ``a/rulespec-us`` never joins
    the roots; only the workspace checkout is forwarded.
    """
    program, workspace = _dotdot_program(
        tmp_path, target_origin="https://github.com/evil/rulespec-us.git"
    )

    env = snap_microcosm.axiom_rules_env(program, workspace)

    assert env["AXIOM_RULESPEC_REPO_ROOTS"].split(snap_microcosm.os.pathsep) == [
        str((workspace / "rulespec-us").resolve()),
    ]


def test_axiom_rules_env_leads_with_the_checkout_the_os_opens(tmp_path):
    """Control: when ``x`` links into a canonical checkout, that one leads."""
    program, workspace = _dotdot_program(
        tmp_path, target_origin="https://github.com/TheAxiomFoundation/rulespec-us.git"
    )

    env = snap_microcosm.axiom_rules_env(program, workspace)

    assert env["AXIOM_RULESPEC_REPO_ROOTS"].split(snap_microcosm.os.pathsep) == [
        str((tmp_path / "b" / "rulespec-us").resolve()),
        str((workspace / "rulespec-us").resolve()),
    ]


def test_set_input_value_can_skip_optional_unknown_inputs():
    inputs = {
        "us-co:regulations/10-ccr-2506-1/4.407.3#input.verified_higher_homeless_shelter_costs": False,
    }

    set_input_value(
        inputs,
        "snap_claimed_homeless_shelter_deduction",
        0,
        required=False,
    )

    assert "snap_claimed_homeless_shelter_deduction" not in inputs
    assert (
        "us:regulations/7-cfr/273/10#input.snap_claimed_homeless_shelter_deduction"
        not in inputs
    )


def test_all_by_id_requires_every_member_to_hold():
    result = all_by_id(
        [1, 1, 2, 2, 3],
        [True, True, True, False, True],
    )

    assert result == {1: True, 2: False, 3: True}


def test_new_york_projector_uses_federal_income_and_resource_inputs():
    values = {
        "snap_earned_income": [123.45],
        "snap_unearned_income": [67.89],
        "snap_assets": [999],
    }

    projected = project_income_resource_inputs(JURISDICTION_CONFIGS["us-ny"], values, 0)

    assert projected == {
        "snap_gross_monthly_earned_income": 123.45,
        "snap_total_monthly_unearned_income": 67.89,
        "snap_income_exclusions": 0,
        "snap_countable_financial_resources": 999,
    }


def test_new_york_projector_uses_repaired_work_disqualification_input():
    values = {
        "snap_dependent_care_deduction": [0],
        "snap_earned_income": [0],
        "meets_snap_work_requirements": [False],
    }

    projected = project_jurisdiction_household_inputs(
        JURISDICTION_CONFIGS["us-ny"], values, 0
    )

    assert "household_member_failed_snap_work_requirements" not in projected
    assert (
        projected[
            "household_member_disqualified_for_failure_to_comply_with_work_requirements"
        ]
        is True
    )


def test_california_projectors_use_california_snap_input_surface():
    config = JURISDICTION_CONFIGS["us-ca"]
    values = {
        "snap_earned_income": [123.45],
        "snap_unearned_income": [67.89],
        "snap_assets": [999],
        "meets_snap_categorical_eligibility": [True],
        "heating_cooling_expense": [10],
    }

    assert project_income_resource_inputs(config, values, 0) == {
        "snap_gross_monthly_earned_income": 123.45,
        "snap_total_monthly_unearned_income": 67.89,
        "snap_countable_financial_resources": 999,
        "snap_categorically_eligible_for_resource_exemption": True,
    }
    assert project_deduction_inputs(
        config,
        dependent_care_deduction=12,
        child_support_deduction=34,
        medical_deduction=200,
    ) == {
        "household_entitled_to_excess_medical_deduction": True,
        "snap_allowable_monthly_dependent_care_expenses": 12,
        "snap_allowable_monthly_child_support_payments": 34,
        "snap_total_medical_expenses": 235,
    }
    assert project_raw_utility_inputs(config, values, 0, "") == {
        "household_has_heating_and_cooling_costs_separate_from_rent_or_mortgage": True
    }
    assert project_utility_allowance_type(config, "SUA", "") == {
        "household_has_heating_and_cooling_costs_separate_from_rent_or_mortgage": True
    }
    assert project_utility_allowance_type(config, "LUA", "") == {
        "household_has_heating_and_cooling_costs_separate_from_rent_or_mortgage": False
    }
    assert snap_microcosm.medical_expenses_for_deduction(150) == 185


def test_arizona_projection_uses_composed_financial_outputs_not_pe_values():
    config = JURISDICTION_CONFIGS["us-az"]
    values = {
        "snap_unit_size": [1],
        "is_snap_eligible": [True],
        "snap_max_allotment": [298],
        "snap_min_allotment": [24],
        "snap_dependent_care_deduction": [0],
    }

    projected = project_jurisdiction_household_inputs(config, values, 0)

    assert projected["na_budgetary_unit_is_eligible"] is True
    assert projected["az_utility_allowance_participant_count"] == 1
    assert "na_net_income" not in projected
    assert "snap_excess_shelter_deduction_for_net_income" not in projected


def test_arizona_oracle_bridge_never_counts_a_matching_amount_as_parity(capsys):
    config = JURISDICTION_CONFIGS["us-az"]
    assert config.eligibility_oracle_bridge is True
    case = ProjectedCase(
        spm_unit_id=1,
        household_id=1,
        inputs={},
        member_inputs=[],
        pe_outputs={
            "snap_normal_allotment": 100,
            "is_snap_eligible": True,
            "snap_gross_income": 0,
            "snap_net_income": 0,
            "snap_excess_shelter_expense_deduction": 0,
            "snap_standard_deduction": 0,
            "snap_earned_income_deduction": 0,
            "snap_dependent_care_deduction": 0,
            "snap_child_support_deduction": 0,
            "snap_child_support_gross_income_deduction": 0,
            "snap_excess_medical_expense_deduction": 0,
            "snap_max_allotment": 100,
            "snap_utility_allowance": 0,
            "housing_cost": 0,
            "has_usda_elderly_disabled": False,
            "meets_snap_categorical_eligibility": False,
            "snap_utility_allowance_type": "",
        },
    )
    outputs = {
        output_id: (
            {"kind": "judgment", "outcome": "holds"}
            if label == "snap_eligible"
            else {"value": {"kind": "decimal", "value": 100}}
        )
        for label, output_id in config.output_id_by_label.items()
    }
    rows = snap_microcosm.compare(
        [case],
        [{"outputs": outputs}],
        1.5,
        config=config,
    )

    assert rows[0]["amount_match"] is True
    assert rows[0]["comparison_status"] == "not_comparable"
    assert "PolicyEngine eligibility" in rows[0]["not_comparable_reason"]
    assert rows[0]["match"] is False
    with pytest.raises(TypeError, match="config"):
        snap_microcosm.compare([case], [{"outputs": outputs}], 1.5)
    snap_microcosm.print_summary(rows, 1.5, 1)
    assert "No comparable rows; parity is not established" in capsys.readouterr().out

    add_snapscreener_results(
        rows,
        [{"state_or_territory": "AZ"}],
        [{"status": "OK", "estimated_monthly_benefit": 100}],
        tolerance=1.5,
    )
    assert rows[0]["snapscreener_comparable"] is False
    assert rows[0]["axiom_snapscreener_match"] is False
    assert rows[0]["pe_snapscreener_comparable"] is True
    assert rows[0]["pe_snapscreener_match"] is True
    snap_microcosm.print_snapscreener_summary(rows, 1.5, 1)
    summary = capsys.readouterr().out
    assert "PolicyEngine matches SnapScreener: 1/1" in summary
    assert "Axiom matches SnapScreener:" not in summary


def test_arizona_raw_utility_projection_uses_arizona_input_surface():
    config = JURISDICTION_CONFIGS["us-az"]
    values = {
        "heating_cooling_expense": [20],
        "pre_subsidy_electricity_expense": [0],
        "water_expense": [0],
        "sewage_expense": [0],
        "trash_expense": [0],
        "gas_expense": [0],
        "phone_expense": [0],
        "has_usda_elderly_disabled": [False],
    }

    projected = project_raw_utility_inputs(config, values, 0, "")

    assert projected["budgetary_unit_billed_separately_for_utility_expenses"] is True
    assert (
        projected[
            "budgetary_unit_obligated_to_pay_heating_or_cooling_expense_separately_from_rent_or_mortgage_on_regular_basis"
        ]
        is True
    )
    assert projected["budgetary_unit_received_liheap_payment"] is False
    assert "household_pays_electricity_utility_cost" not in projected
    assert (
        project_utility_allowance_type(config, "TUA", "")[
            "budgetary_unit_obligated_to_pay_only_telephone_expense"
        ]
        is True
    )


@pytest.mark.parametrize("typed", [False, True])
def test_run_axiom_cases_uses_artifact_order_and_configured_member_entity(
    monkeypatch, tmp_path, typed
):
    runtime_requests = []

    def fake_run(cmd, **kwargs):
        assert "run-compiled" in cmd
        runtime_requests.append(snap_microcosm.json.loads(kwargs["input"]))
        return snap_microcosm.subprocess.CompletedProcess(
            cmd,
            0,
            stdout=snap_microcosm.json.dumps({"results": [{"outputs": {}}]}),
            stderr="",
        )

    monkeypatch.setattr(snap_microcosm.subprocess, "run", fake_run)
    period = Period(
        label="2026-01",
        year=2026,
        month=1,
        start=date(2026, 1, 1),
        end=date(2026, 1, 31),
    )
    config = JURISDICTION_CONFIGS["us-ca"]
    relation_ids = (config.relation_id, *config.additional_relation_ids)
    artifact = tmp_path / "program.json"
    artifact.write_text(
        snap_microcosm.json.dumps(
            {
                "program": {
                    "relations": [
                        {
                            "name": name,
                            "arity": 2,
                            **(
                                {"slot_entities": ["Household", "Person"]}
                                if typed
                                else {}
                            ),
                        }
                        for name in relation_ids
                    ],
                    "derived": [
                        {
                            "name": f"count-{index}",
                            "entity": "Household",
                            "expr": {
                                "kind": "count_related",
                                "relation": name,
                                "current_slot": 0 if typed else 1,
                                "related_slot": 1 if typed else 0,
                            },
                        }
                        for index, name in enumerate(relation_ids)
                    ],
                }
            }
        )
    )

    run_axiom_cases(
        binary=tmp_path / "axiom-rules-engine",
        artifact=artifact,
        cases=[
            ProjectedCase(
                spm_unit_id=42,
                household_id=420,
                inputs={"household-input": 1},
                member_inputs=[{"member-input": True}],
                pe_outputs={},
            )
        ],
        period=period,
        output_ids=["output-id"],
        relation_id=config.relation_id,
        additional_relation_ids=config.additional_relation_ids,
        member_entity_type=config.member_entity_type,
        env={},
    )

    assert config.member_entity_type == "Person"
    request = runtime_requests[0]
    expected_tuple = (
        ["spm-42", "spm-42-member-1"] if typed else ["spm-42-member-1", "spm-42"]
    )
    assert request["dataset"]["relations"] == [
        {
            "name": config.relation_id,
            "tuple": expected_tuple,
            "interval": {"start": "2026-01-01", "end": "2026-01-31"},
        },
        {
            "name": "us:statutes/7/2012/j#relation.member_of_household",
            "tuple": expected_tuple,
            "interval": {"start": "2026-01-01", "end": "2026-01-31"},
        },
    ]
    inputs_by_name = {
        input_item["name"]: input_item for input_item in request["dataset"]["inputs"]
    }
    assert inputs_by_name["household-input"]["entity"] == "Household"
    assert inputs_by_name["member-input"]["entity"] == "Person"


def test_common_snap_outputs_track_current_federal_rulespec_surface():
    assert COMMON_AXIOM_OUTPUT_ID_BY_LABEL["snap_gross_monthly_income"] == (
        "us:regulations/7-cfr/273/10#snap_total_gross_income"
    )
    assert COMMON_AXIOM_OUTPUT_ID_BY_LABEL["snap_excess_shelter_deduction"] == (
        "us:regulations/7-cfr/273/10#snap_excess_shelter_deduction_for_net_income"
    )


def test_colorado_snap_outputs_use_composed_allotment_and_cfr_net_income():
    config = JURISDICTION_CONFIGS["us-co"]
    outputs = config.output_id_by_label

    assert outputs["snap_regular_month_allotment"] == (
        "us-co:regulations/10-ccr-2506-1/4.207.2#snap_allotment"
    )
    assert outputs["snap_net_income"] == (
        "us:regulations/7-cfr/273/10#snap_net_monthly_income"
    )
    assert config.relation_id == "us:statutes/7/2012/j#relation.member_of_household"
    assert config.additional_relation_ids == ()


def test_projected_child_support_includes_gross_income_deduction():
    values = {
        "snap_child_support_deduction": [25],
        "snap_child_support_gross_income_deduction": [100],
    }

    assert projected_child_support_payment(values, 0) == 125


def test_new_york_policyengine_utility_type_projection_sets_region_and_bua():
    projected = project_utility_allowance_type(
        JURISDICTION_CONFIGS["us-ny"], "BUA", "NY_NAS"
    )

    assert projected["household_resides_in_new_york_city"] is False
    assert projected["household_resides_in_nassau_or_suffolk_county"] is True
    assert (
        projected["household_billed_separately_for_non_telephone_standard_utility"]
        is True
    )
    assert (
        projected[
            "household_incurred_or_anticipated_heating_or_cooling_costs_separate_from_rent_or_mortgage"
        ]
        is False
    )


def test_snapscreener_new_york_state_key_uses_dependent_care_first():
    state_key = snapscreener_state_key(
        "NY",
        {
            "snap_utility_region_str": "NY_NAS",
            "snap_dependent_care_deduction": 12,
            "snap_earned_income": 500,
            "has_usda_elderly_disabled": False,
        },
    )

    assert state_key == "NY_NAS_DC"


def test_snapscreener_new_york_state_key_uses_earned_income_tier():
    state_key = snapscreener_state_key(
        "NY",
        {
            "snap_utility_region_str": "NY_NYC",
            "snap_dependent_care_deduction": 0,
            "snap_earned_income": 500,
            "has_usda_elderly_disabled": False,
        },
    )

    assert state_key == "NY_NYC_EI"


def test_snapscreener_payload_projects_ecps_case():
    case = SimpleNamespace(
        pe_outputs={
            "snap_unit_size": 2,
            "snap_utility_region_str": "NY_ONY",
            "snap_utility_allowance_type": "SUA",
            "snap_earned_income": 0,
            "snap_unearned_income": 2400,
            "snap_assets": float("inf"),
            "snap_dependent_care_deduction": 0,
            "snap_excess_medical_expense_deduction": 100,
            "snap_child_support_deduction": 25,
            "snap_child_support_gross_income_deduction": 10,
            "housing_cost": 900,
            "has_usda_elderly_disabled": True,
        }
    )

    payload = project_payload(case, state="NY")

    assert payload["state_or_territory"] == "NY_ONY_DC"
    assert payload["household_size"] == 2
    assert payload["monthly_non_job_income"] == 2400
    assert payload["resources"] == 0
    assert payload["medical_expenses_for_elderly_or_disabled"] == 135
    assert payload["court_ordered_child_support_payments"] == 35
    assert payload["utility_heating"] is True


def test_snapscreener_results_mark_primary_ineligible_rows_noncomparable():
    rows = [
        {
            "pe_snap": 0.0,
            "axiom_snap_allotment": 0.0,
            "pe_snap_eligible": False,
            "axiom_snap_eligible": "not_holds",
        }
    ]

    add_snapscreener_results(
        rows,
        [{"state_or_territory": "NY_ONY_DC"}],
        [
            {
                "status": "OK",
                "estimated_eligibility": True,
                "estimated_monthly_benefit": 298,
            }
        ],
        tolerance=1.5,
    )

    assert rows[0]["snapscreener_comparable"] is False
    assert rows[0]["axiom_snapscreener_match"] is False


def test_snapscreener_runner_executes_public_api_shape(tmp_path):
    if shutil.which("node") is None:
        pytest.skip("Node.js is not installed")
    api_js = tmp_path / "api.js"
    api_js.write_text(
        """
var SnapAPI = {
  SnapEstimateEntrypoint: class {
    constructor(payload) { this.payload = payload; }
    calculate() {
      return {
        status: "OK",
        estimated_eligibility: this.payload.state_or_territory.endsWith("_DC"),
        estimated_monthly_benefit: this.payload.household_size + 10,
        gross_income_result: this.payload.monthly_job_income + this.payload.monthly_non_job_income,
        net_income_result: 42
      };
    }
  }
};
"""
    )

    results = run_payloads(
        [
            {
                "state_or_territory": "NY_NYC_DC",
                "household_size": 2,
                "monthly_job_income": 100,
                "monthly_non_job_income": 50,
            }
        ],
        api_js=api_js,
        expected_sha256=file_sha256(api_js),
    )

    assert results == [
        {
            "status": "OK",
            "estimated_eligibility": True,
            "estimated_monthly_benefit": 12,
            "gross_income_result": 150,
            "net_income_result": 42,
            "errors": [],
        }
    ]


@pytest.mark.parametrize("jurisdiction", sorted(snap_microcosm.JURISDICTION_CONFIGS))
def test_program_resolves_from_the_monorepo_never_a_standalone_checkout(
    jurisdiction, monkeypatch, tmp_path
):
    """Every standalone rulespec-us-<st> repo is archived into
    rulespec-us/us-<st>, so the program is read from the monorepo's
    jurisdiction directory. NEGATIVE: an archived standalone clone beside it
    (as supervised machines keep) is never a fallback, even when the monorepo
    copy is missing or the bridge runs from inside the clone; the load then
    fails naming the monorepo path, instead of silently running frozen rules
    the affected map does not list."""
    config = snap_microcosm.JURISDICTION_CONFIGS[jurisdiction]
    workspace = tmp_path / "TheAxiomFoundation"
    standalone = workspace / f"rulespec-{jurisdiction}" / config.program_relative_path
    standalone.parent.mkdir(parents=True)
    standalone.write_text("archived\n")
    monkeypatch.chdir(tmp_path)
    expected = (
        workspace / "rulespec-us" / jurisdiction / config.program_relative_path
    ).resolve()

    assert snap_microcosm.resolve_program_path(config, workspace, None) == expected

    expected.parent.mkdir(parents=True)
    expected.write_text("monorepo\n")
    assert snap_microcosm.resolve_program_path(config, workspace, None) == expected

    # Run from inside the archived clone, the monorepo copy still wins.
    monkeypatch.chdir(workspace / f"rulespec-{jurisdiction}")
    assert snap_microcosm.resolve_program_path(config, workspace, None) == expected

    # Run from inside a monorepo jurisdiction directory (e.g. a rulespec-us
    # worktree's us-co/), that directory's program wins.
    worktree_dir = tmp_path / "rulespec-us-worktree" / jurisdiction
    (worktree_dir.parent / "us").mkdir(parents=True)
    worktree_program = worktree_dir / config.program_relative_path
    worktree_program.parent.mkdir(parents=True)
    worktree_program.write_text("worktree\n")
    monkeypatch.chdir(worktree_dir)
    assert snap_microcosm.resolve_program_path(config, workspace, None) == (
        worktree_program.resolve()
    )

    override = tmp_path / "explicit.yaml"
    assert snap_microcosm.resolve_program_path(config, workspace, override) == (
        override.resolve()
    )


@pytest.mark.parametrize("jurisdiction", sorted(snap_microcosm.JURISDICTION_CONFIGS))
@pytest.mark.parametrize("cwd_kind", ["unrelated", "renamed-archived", "other-owner"])
def test_implicit_program_ignores_a_cwd_without_monorepo_identity(
    jurisdiction, cwd_kind, monkeypatch, tmp_path
):
    """A jurisdiction basename alone cannot establish live monorepo membership."""
    config = snap_microcosm.JURISDICTION_CONFIGS[jurisdiction]
    workspace = tmp_path / "workspace"
    expected = workspace / "rulespec-us" / jurisdiction / config.program_relative_path
    expected.parent.mkdir(parents=True)
    expected.write_text("live monorepo\n")

    checkout = tmp_path / "elsewhere" / "rulespec-us"
    cwd = checkout / jurisdiction
    cwd_program = cwd / config.program_relative_path
    cwd_program.parent.mkdir(parents=True)
    cwd_program.write_text("unrelated or frozen rules\n")
    if cwd_kind != "unrelated":
        # Even a renamed checkout with a plausible country/state layout must
        # not override the live monorepo when its origin identifies other rules.
        (checkout / "us").mkdir()
        remote = (
            f"https://github.com/TheAxiomFoundation/rulespec-{jurisdiction}.git"
            if cwd_kind == "renamed-archived"
            else "https://github.com/OtherOwner/rulespec-us.git"
        )
        subprocess.run(["git", "init", "-q", str(checkout)], check=True)
        subprocess.run(
            ["git", "-C", str(checkout), "remote", "add", "origin", remote],
            check=True,
        )
    monkeypatch.chdir(cwd)

    assert snap_microcosm.resolve_program_path(config, workspace, None) == (
        expected.resolve()
    )
    # Deliberately selecting a program remains an explicit supported exception.
    assert snap_microcosm.resolve_program_path(config, workspace, cwd_program) == (
        cwd_program.resolve()
    )


def test_implicit_program_accepts_a_renamed_live_monorepo_checkout(
    monkeypatch, tmp_path
):
    config = snap_microcosm.JURISDICTION_CONFIGS["us-co"]
    checkout = tmp_path / "current-worktree"
    (checkout / "us").mkdir(parents=True)
    program = checkout / config.jurisdiction / config.program_relative_path
    program.parent.mkdir(parents=True)
    program.write_text("live worktree\n")
    subprocess.run(["git", "init", "-q", str(checkout)], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(checkout),
            "remote",
            "add",
            "origin",
            "https://github.com/theaxiomfoundation/RuleSpec-US.git",
        ],
        check=True,
    )
    monkeypatch.chdir(checkout / config.jurisdiction)

    assert snap_microcosm.resolve_program_path(config, tmp_path / "workspace", None) == (
        program.resolve()
    )


def _receipted_snap_engine(tmp_path):
    binary = tmp_path / "engine"
    binary.write_bytes(b"SNAP engine bytes")
    engine_binding_receipt_path(binary).write_text(json.dumps({
        "engine_commit": "32bc1c124724ebbb2187a196a3b228cfb2a14721",
        "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
        "version": "0.3.0",
    }))
    return binary


def _snap_execution_arguments(tmp_path, binary):
    artifact = tmp_path / "artifact.json"
    artifact.write_text(json.dumps({"program": {"relations": []}}))
    return {
        "binary": binary,
        "artifact": artifact,
        "cases": [],
        "period": Period(
            label="2026-01", year=2026, month=1,
            start=date(2026, 1, 1), end=date(2026, 1, 31),
        ),
        "output_ids": [],
        "relation_id": "member_of_household",
        "additional_relation_ids": (),
        "member_entity_type": "Person",
        "env": {},
    }


def test_compile_program_journals_each_fallback_invocation(monkeypatch, tmp_path):
    binary = _receipted_snap_engine(tmp_path)
    program = tmp_path / "composition.yaml"
    program.write_text("module:\n  kind: composition\n")
    output = tmp_path / "compiled.json"
    journal = tmp_path / "execution.json"
    monkeypatch.setenv(ENGINE_RECEIPT_OUTPUT_ENV, str(journal))
    commands = []
    receipts = []

    def execute(command, **kwargs):
        assert Path(command[0]) == binary.resolve()
        assert hashlib.sha256(Path(command[0]).read_bytes()).hexdigest() == engine_receipt(binary)["binary_sha256"]
        commands.append(command)
        return subprocess.CompletedProcess(
            command, int(len(commands) == 1), stdout="",
            stderr="unknown command" if len(commands) == 1 else "",
        )

    def record(receipt):
        receipts.append(dict(receipt))
        record_engine_receipt(receipt)

    monkeypatch.setattr(snap_microcosm.subprocess, "run", execute)
    monkeypatch.setattr(snap_microcosm, "record_engine_receipt", record)
    snap_microcosm.compile_program(binary, program, output, env={})

    assert [command[1] for command in commands] == ["compile-composed", "compile"]
    assert receipts == [engine_receipt(binary), engine_receipt(binary)]
    assert json.loads(journal.read_text()) == engine_receipt(binary)


def test_compile_program_rejects_swap_between_fallbacks(monkeypatch, tmp_path):
    binary = _receipted_snap_engine(tmp_path)
    program = tmp_path / "composition.yaml"
    program.write_text("module:\n  kind: composition\n")
    journal = tmp_path / "execution.json"
    monkeypatch.setenv(ENGINE_RECEIPT_OUTPUT_ENV, str(journal))
    original = engine_receipt(binary)
    commands = []

    def execute(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="unknown command")

    def replace_after_invocation(receipt):
        record_engine_receipt(receipt)
        binary.write_bytes(b"different cached executable")

    monkeypatch.setattr(snap_microcosm.subprocess, "run", execute)
    monkeypatch.setattr(snap_microcosm, "record_engine_receipt", replace_after_invocation)
    with pytest.raises(EngineIdentityError, match="changed before SNAP execution"):
        snap_microcosm.compile_program(binary, program, tmp_path / "compiled.json", env={})
    assert len(commands) == 1
    assert json.loads(journal.read_text()) == original


@pytest.mark.parametrize("changed", [False, True])
def test_snap_direct_execution_verifies_own_bytes_before_journaling(
    monkeypatch, tmp_path, changed,
):
    binary = _receipted_snap_engine(tmp_path)
    original = engine_receipt(binary)
    journal = tmp_path / "execution.json"
    monkeypatch.setenv(ENGINE_RECEIPT_OUTPUT_ENV, str(journal))
    observed = []

    def execute(command, **kwargs):
        assert command[0] == original["binary_path"]
        observed.append(hashlib.sha256(Path(command[0]).read_bytes()).hexdigest())
        if changed:
            binary.write_bytes(b"changed during execution")
        return subprocess.CompletedProcess(command, 0, stdout='{"results": []}', stderr="")

    monkeypatch.setattr(snap_microcosm.subprocess, "run", execute)
    if changed:
        with pytest.raises(EngineIdentityError, match="changed during SNAP execution"):
            run_axiom_cases(**_snap_execution_arguments(tmp_path, binary))
        assert not journal.exists()
    else:
        assert run_axiom_cases(**_snap_execution_arguments(tmp_path, binary)) == []
        assert json.loads(journal.read_text()) == original
    assert observed == [original["binary_sha256"]]


def test_snap_journal_rejects_different_compile_and_runtime_engines(monkeypatch, tmp_path):
    binary = _receipted_snap_engine(tmp_path)
    original = engine_receipt(binary)
    journal = tmp_path / "execution.json"
    monkeypatch.setenv(ENGINE_RECEIPT_OUTPUT_ENV, str(journal))
    program = tmp_path / "composition.yaml"
    program.write_text("module:\n  kind: composition\n")

    def execute(command, **kwargs):
        return subprocess.CompletedProcess(command, 0, stdout='{"results": []}', stderr="")

    monkeypatch.setattr(snap_microcosm.subprocess, "run", execute)
    snap_microcosm.compile_program(binary, program, tmp_path / "compiled.json", env={})
    binary.write_bytes(b"replacement runtime engine")
    with pytest.raises(EngineIdentityError, match="identities disagree"):
        run_axiom_cases(**_snap_execution_arguments(tmp_path, binary))
    assert json.loads(journal.read_text()) == original
