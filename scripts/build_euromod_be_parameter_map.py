#!/usr/bin/env python3
"""Build the BE_2025 crosswalk from committed comparison and RuleSpec evidence.

A binding identifies a comparison surface, including slices with known oracle
residuals. It does not attest parity. Values are RuleSpec parameter values;
computed outputs and supplied inputs have no fixed value. Dates are the
encoded RuleSpec bounds, with an open end represented by null.
"""

from __future__ import annotations

import argparse
import ast
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from functools import cache
import json
import operator
from pathlib import Path
import re
import subprocess

import yaml


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = Path("axiom_oracles/data/euromod_be_parameter_map.json")
UNIVERSE = "conformance/be.yaml"
MAPPINGS = "axiom_oracles/config/concept_mappings.yaml"
ISSUES = "axiom_oracles/data/euromod_issues.json"
START, END = date(2025, 1, 1), date(2025, 12, 31)
VERSION_PATH = re.compile(r"versions\[(\d+)\]")
ARTICLE = re.compile(
    r"\b(?:art\.|articles?)\s+(\d+(?:[./-]\d+)*(?:bis|ter|quater|er)?(?:/\d+)?)",
    re.IGNORECASE,
)
OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}

PIT = "be:statutes/income_tax/individual/pilot_worker_oracle_pipeline"
PENSIONER_PIT = "be:statutes/income_tax/individual/pensioner_pit_oracle_pipeline"
REGIONAL_PIT = "be:statutes/income_tax/individual/regional_surcharge"
JOINT = "be:statutes/income_tax/individual/joint_assessment"
FORFAIT = "be:statutes/income_tax/professional_expenses/article_51_forfaits"
WORKER_RATE = "be:statutes/social_security/workers/article_38_ordinary_worker_rates"
EMPLOYEE = "be:regulations/social_security/workers/employee_contributions"
EMPLOYER = "be:regulations/social_security/workers/employer_contributions"
WORK_BONUS = "be:regulations/social_security/workers/work_bonus"
SELF_EMPLOYED = "be:regulations/social_security/self_employed/contributions"
PENSION = "be:statutes/social_security/non_labour_income_contributions"
SPECIAL_SSC = "be:statutes/social_security/special_contribution"
CADASTRAL = "be:statutes/property_tax/cadastral_income_indexation"
CHILD = "be:statutes/family_benefits/child_benefit_base_2025"
BIRTH = "be:statutes/family_benefits/birth_allowance"
STUDY = "be:statutes/education/study_allowance_routing"
MATERNITY = "be:regulations/health_insurance/maternity/indemnity_rates"
BIRTH_LEAVE = "be:regulations/health_insurance/birth_leave/indemnity_rates"
JOBBONUS = "be-vlg:regulations/employment/jobbonus"
UNEMPLOYMENT = "be:regulations/unemployment/benefit_amount"
UNEMPLOYMENT_PILOT = "be:regulations/unemployment/pilot_oracle_pipeline"
SOCIAL_INTEGRATION = "be:statutes/social_integration/minimum_income_amounts"
CAPITAL = "be:statutes/income_tax/movable_withholding/rates"


@dataclass(frozen=True)
class Binding:
    policy: str
    role: str
    concept: str | None
    identifier: str | None
    source: tuple[str, str] | None = None
    conversion: str | None = None
    reason: str | None = None
    function: str | None = None
    input_name: str | None = None
    unit: str | None = None
    source_after: str | None = None


# Shared or adapter-derived outputs need an explicit policy owner. The
# conformance register assigns the total PIT comparison to tinna_be. It is an
# aggregate across the PIT stages. The other two exceptions are documented in
# the worker-SSC runner and the cadastral-income issue, respectively.
OUTPUT_POLICIES = {
    "tin_s": "tinna_be",
    "tscee_net_s": "tscee_be",
    "khooo_s": "tprhm_be",
}
OUTPUT_CONVERSIONS = {
    "bun_s": "Multiply the stored amount by 12 to recover one month's benefit.",
    "khooo_s": "Both amounts are annual. RuleSpec rounds to the nearest euro.",
    "tprhm_s": "Both amounts are annual. Preserve the raw EUROMOD output.",
    "tscee_net_s": "Subtract the work-bonus reduction from gross SSC and multiply by 12.",
}
MONTHLY_OUTPUT = "Multiply the monthly EUROMOD output by 12."
ANNUALIZED_INPUT = "Use the annualized EUROMOD output."
NO_PARAMETER = (
    "The committed evidence names no EUROMOD parameter for this RuleSpec rule."
)
MISSING_PARAMETERS = (
    "Further parameter bindings need EUROMOD identifiers and scope evidence."
)

# Composed rules can lack proof atoms of their own. These references identify
# upstream rules that supply a relevant proof. The output still cites its own
# module and rule as the binding evidence.
OUTPUT_PROOFS = {
    "belgium_pit_pilot_federal_and_local_tax_before_withholding": (
        f"{PIT}#belgium_pit_pilot_article_130_first_bracket_rate",
        f"{PIT}#belgium_pit_pilot_article_289ter1_work_bonus_a_rate",
    ),
    "belgium_pit_couple_federal_and_local_tax_before_withholding": (
        f"{JOINT}#belgium_pit_article_87_88_spouse_imputation_cap",
    ),
    "belgium_pit_pensioner_federal_and_local_tax_before_withholding": (
        f"{PIT}#belgium_pit_pilot_article_130_first_bracket_rate",
        f"{PENSIONER_PIT}#belgium_pit_pensioner_article_147_replacement_ratio",
    ),
    "belgium_pit_pilot_worker_remuneration_after_employee_social_security": (
        "be:statutes/income_tax/individual/professional_income",
        WORKER_RATE,
    ),
    "belgium_pit_pilot_reduced_state_tax_after_autonomy_factor": (
        f"{PIT}#belgium_pit_pilot_article_5_2_state_tax_share_after_autonomy_factor",
    ),
    "belgium_pit_local_supplied_fiscal_expenditure_reduction_amount": (
        f"{REGIONAL_PIT}#belgium_pit_local_municipal_additional_tax",
    ),
    "belgium_unemployment_article_111_capped_average_daily_wage": (
        f"{UNEMPLOYMENT}#belgium_unemployment_article_111_wage_cap_a1",
    ),
    "belgium_immovable_withholding_taxable_cadastral_income_from_unindexed": (
        f"{CADASTRAL}#belgium_cadastral_income_indexed",
        f"{CADASTRAL}#belgium_cadastral_income_index_coefficient",
    ),
    "flanders_social_protection_annual_premium": (
        "be-vlg:regulations/social_security/flemish_social_protection/premium#flanders_social_protection_article_68_2025_health_index_ratio",
    ),
    "belgium_employer_social_security_ordinary_worker_contribution": (
        f"{EMPLOYER}#belgium_employer_social_security_ordinary_worker_basic_rate_after_tax_shift",
        f"{EMPLOYER}#belgium_employer_social_security_ordinary_worker_wage_moderation_rate_after_tax_shift",
        f"{EMPLOYER}#belgium_employer_social_security_ffe_less_than_20_workers_commercial_rate_with_wage_moderation",
    ),
    "belgium_employer_social_security_basic_contribution": (
        f"{EMPLOYER}#belgium_employer_social_security_ordinary_worker_basic_rate_after_tax_shift",
    ),
    "belgium_birth_leave_total_compensation_amount": (
        f"{BIRTH_LEAVE}#belgium_birth_leave_article_223bis_indemnity_rate",
    ),
    "belgium_immovable_withholding_gross_tax_after_supplied_local_centimes": (
        "be:statutes/property_tax/immovable_withholding#belgium_immovable_withholding_ordinary_gross_tax",
        "be-vlg:statutes/property_tax/immovable_withholding#flanders_immovable_withholding_ordinary_rate",
        "be:statutes/property_tax/additional_centimes#belgium_immovable_withholding_additional_centimes_rate",
    ),
    "belgium_maternity_article_216_first_30_days_remuneration_base": (
        f"{MATERNITY}#belgium_maternity_article_216_first_30_days_uncapped_worker_rate",
    ),
    "belgium_family_benefits_birth_allowance_amount": (BIRTH,),
    "belgium_study_allowance_annual_amount": (STUDY,),
    "belgium_special_social_security_article_108_annual_contribution": (
        f"{SPECIAL_SSC}#belgium_special_social_security_article_108_first_threshold",
    ),
    "belgium_pit_self_employment_federal_regional_and_local_tax_before_withholding": (
        f"{REGIONAL_PIT}#belgium_pit_local_municipal_additional_tax",
    ),
    "belgium_pit_pensioner_annual_social_withholding": (
        f"{PENSION}#belgium_health_insurance_article_191_pension_withholding_rate",
        PENSION,
    ),
    "belgium_pensioner_total_annual_health_and_solidarity_withholding": (
        f"{PENSION}#belgium_health_insurance_article_191_pension_withholding_rate",
        PENSION,
    ),
    "belgium_employee_social_security_article_38_contribution_before_reductions": (
        WORKER_RATE,
    ),
    "belgium_self_employed_selected_annual_social_contribution": (
        f"{SELF_EMPLOYED}#belgium_self_employed_article_12_first_rate",
        f"{SELF_EMPLOYED}#belgium_self_employed_article_13_post_pension_first_rate",
    ),
    "belgium_child_benefit_brussels_2025_same_age_children_annual_household_amount_with_social_supplement": (
        f"{CHILD}#belgium_child_benefit_brussels_2025_annual_amount_with_social_supplement",
    ),
    "belgium_child_benefit_wallonia_2025_annual_amount_with_social_supplement": (
        f"{CHILD}#belgium_child_benefit_wallonia_article_13_2025_low_income_monthly_social_supplement",
    ),
    "belgium_capital_income_separate_tax": (
        CAPITAL,
        f"{CAPITAL}#belgium_movable_withholding_general_rate",
    ),
    "belgium_pit_pilot_worker_forfait_professional_expenses": (
        f"{PIT}#belgium_pit_pilot_article_51_employee_forfait_rate",
    ),
    "belgium_pit_pilot_article_289ter1_low_wage_work_bonus_credit": (
        f"{PIT}#belgium_pit_pilot_article_289ter1_work_bonus_a_rate",
    ),
    "belgium_social_integration_income_support_annual_amount": (
        f"{SOCIAL_INTEGRATION}#belgium_social_integration_isolated_base_annual_amount",
    ),
    "belgium_maternity_article_216_rest_period_amount": (
        f"{MATERNITY}#belgium_maternity_article_216_after_30_days_rate",
    ),
    "flanders_jobbonus_annual_amount": (
        JOBBONUS,
        f"{JOBBONUS}#flanders_jobbonus_2025_maximum_annual_full_time_amount",
    ),
}


def parameter(policy, concept, identifier=None, *, source=ISSUES, **kwargs):
    evidence = (source, identifier) if identifier else None
    return Binding(policy, "parameter", concept, identifier, evidence, **kwargs)


def supplied(policy, suite, concept, input_name, identifier, conversion, **kwargs):
    source = (f"axiom_oracles/suites/be_{suite}.py", f'"{identifier}":')
    return Binding(
        policy,
        "input",
        concept,
        identifier,
        source,
        conversion,
        input_name=input_name,
        **kwargs,
    )


# Committed constants and diagnostic bridges that are not ordinary output
# mappings. The identifiers are literal anchors in the cited sources.
EXTRA_BINDINGS = (
    parameter(
        "tinfe_be",
        f"{PIT}#belgium_pit_pilot_article_289ter1_work_bonus_a_rate",
        "$tinfe_Red_Rate_LW",
        conversion="Divide the EUROMOD percentage by 100.",
    ),
    parameter(
        "tinfe_be",
        f"{PIT}#belgium_pit_pilot_article_289ter1_work_bonus_b_rate",
        "$tinfe_Red_Rate_VLW",
        conversion="Compare decimal fractions.",
    ),
    parameter(
        "tprhm_be",
        f"{CADASTRAL}#belgium_cadastral_income_index_coefficient",
        "$khooo_uprate",
        conversion="Compare dimensionless coefficients.",
        unit="factor",
    ),
    parameter(
        "tscse_be",
        f"{SELF_EMPLOYED}#belgium_self_employed_article_12_first_rate",
        "$tscse_StdRate1",
        function="SchedCalc: SIC self-employed: main activity before retirement age and not receiving pension",
        reason="The issue ledger supersedes the static constant finding with a live result that follows the statutory rate. Confirm which constant the live function uses.",
    ),
    parameter(
        "tscer_be",
        f"{EMPLOYER}#belgium_employer_social_security_ordinary_worker_basic_percent_after_tax_shift",
        "tscer_stdrate",
        conversion="Compare percentages.",
        unit="percent",
    ),
    parameter(
        "tscer_be",
        f"{EMPLOYER}#belgium_employer_social_security_ordinary_worker_wage_moderation_rate_after_tax_shift",
        "tscer_WageMod_rate",
        conversion="Divide the EUROMOD percentage by 100 to compare effective rates.",
    ),
    parameter(
        "tscer_be",
        f"{EMPLOYER}#belgium_employer_social_security_ffe_less_than_20_workers_commercial_percent_with_wage_moderation",
        "tscer_CompLess20_rate",
        conversion="Compare percentages.",
        unit="percent",
    ),
    parameter(
        "tscer_be",
        f"{EMPLOYER}#belgium_employer_social_security_ffe_at_least_20_workers_commercial_percent_with_wage_moderation",
        "tscer_CompMore20_rate",
        conversion="Compare percentages.",
        unit="percent",
        reason="The ledger names the larger-employer rate. The condition for exactly 20 workers is absent.",
    ),
    *(
        parameter(
            "tscer_be",
            f"{EMPLOYER}#belgium_employer_social_security_one_point_six_contribution_with_wage_moderation_rate",
            identifier,
            conversion="The two EUROMOD components correspond to one combined RuleSpec rate.",
            reason="The issue ledger names both components and gives the combined statutory rate. Confirm that they share a base and are added in the same cases.",
        )
        for identifier in ("tscer_ContrWageMod01_rate", "tscer_ContrWageMod02_rate")
    ),
    *(
        parameter(
            "tscpe_be",
            f"{PENSION}#belgium_health_insurance_article_191_isolated_health_floor_{bound}_monthly",
            f"$tscpe_lim{number}",
            source="axiom_oracles/suites/be_pensioner_contributions.py",
            conversion="Compare monthly thresholds.",
            unit="EUR/month",
        )
        for number, bound in ((1, "lower"), (2, "upper"))
    ),
    parameter(
        "tscpe_be",
        f"{PENSION}#belgium_pension_solidarity_article_68_isolated_first_threshold_base",
        "$tscpe_SolDepChild_lim1",
        source="axiom_oracles/suites/be_pensioner_contributions.py",
        conversion="Compare monthly thresholds for an isolated beneficiary.",
        unit="EUR/month",
    ),
    *(
        parameter(
            "tinrg_be",
            f"{REGIONAL_PIT}#belgium_pit_regional_additional_tax",
            identifier,
            source="axiom_oracles/suites/be_regional_local_capital.py",
            input_name="belgium_pit_regional_additional_tax_rate",
            unit="fraction",
            conversion="Supply the regional scenario rate as a decimal fraction.",
        )
        for identifier in ("$tinreg_BXL_Rate", "$tinreg_Wal_Rate")
    ),
    parameter(
        "tinrg_be",
        f"{REGIONAL_PIT}#belgium_pit_regional_additional_tax",
        "$tinreg_Rate1",
        source="axiom_oracles/suites/be_regional_local_capital.py",
        input_name="belgium_pit_regional_additional_tax_rate",
        unit="fraction",
        reason="The suite supplies one flat Flemish scenario rate. The first bracket's scope is unspecified in the committed evidence.",
    ),
    *(
        parameter(
            "tinmu_be",
            f"{REGIONAL_PIT}#belgium_pit_local_municipal_additional_tax",
            identifier,
            source="axiom_oracles/suites/be_regional_local_capital.py",
            input_name="belgium_pit_local_communal_additional_tax_rate",
            unit="fraction",
            conversion="Supply the regional average as a decimal fraction for the comparison case.",
            reason="The suite supplies a regional average. A statutory rate depends on the municipality.",
        )
        for identifier in ("$tinmu_Bxl_rate", "$tinmu_FL_rate", "$tinmu_Wal_rate")
    ),
    *(
        supplied(
            policy,
            "worker",
            f"{PIT}#belgium_pit_pilot_worker_remuneration_after_employee_social_security",
            "belgium_pit_article_23_worker_remuneration",
            "yem",
            ANNUALIZED_INPUT,
            source_after=f"def _single_worker_{case}_case(",
        )
        for policy, case in (("tinna_be", "pit"), ("tintace_be", "forfait"))
    ),
    *(
        Binding(
            "tinna_be",
            "input",
            f"{PENSIONER_PIT}#{rule}",
            identifier,
            ("comparisons/be-replacement-income-pit.yaml", "INPUT bun/bhl"),
            ANNUALIZED_INPUT,
            input_name=input_name,
        )
        for identifier, rule, input_name in (
            (
                "bun",
                "belgium_pit_replacement_net_unemployment_benefit",
                "belgium_pit_replacement_annual_gross_unemployment_benefit",
            ),
            (
                "bhl",
                "belgium_pit_replacement_net_sickness_invalidity_indemnity",
                "belgium_pit_replacement_annual_gross_sickness_benefit",
            ),
        )
    ),
    *(
        parameter(
            "bed_be",
            None,
            identifier,
            source="comparisons/be-study-allowance.yaml",
            reason="The suite overrides model take-up. The statutory study-allowance route has no take-up parameter.",
        )
        for identifier in ("$bed_FlTakeUp", "$bed_FrTakeUp")
    ),
    parameter(
        "tinfe_be",
        None,
        "$tinfe_ChildRed_Amt",
        source=UNIVERSE,
        reason="The committed evidence describes a low-tax child reduction but establishes no RuleSpec parameter counterpart.",
    ),
    Binding(
        "tinna_be",
        "output",
        f"{PIT}#belgium_pit_pilot_reduced_state_tax_after_autonomy_factor",
        "tinna_s",
        (
            "axiom_oracles/suites/be_regional_local_capital.py",
            "federal reduced State tax",
        ),
        MONTHLY_OUTPUT,
        reason="The regional suite identifies and consumes the reduced State tax. The committed comparisons use it as an input bridge without an independent paired output.",
    ),
    supplied(
        "tscee_be",
        "worker",
        f"{EMPLOYEE}#belgium_employee_social_security_article_38_contribution_before_reductions",
        "belgium_employee_social_security_contribution_base",
        "yem",
        ANNUALIZED_INPUT,
        source_after="def _single_worker_ssc_case(",
    ),
    supplied(
        "tscee_be",
        "worker",
        f"{WORK_BONUS}#belgium_worker_work_bonus_full_year_equal_monthly_reference_annual_remuneration",
        "belgium_worker_work_bonus_supplied_reference_annual_remuneration",
        "yemeq_s",
        ANNUALIZED_INPUT,
        source_after="def _single_worker_ssc_case(",
    ),
    supplied(
        "tscer_be",
        "worker",
        f"{EMPLOYER}#belgium_employer_social_security_basic_contribution",
        "belgium_employer_social_security_contribution_base",
        "yem",
        ANNUALIZED_INPUT,
        source_after="def _single_worker_employer_ssc_case(",
    ),
    supplied(
        "tscse_be",
        "self_employed",
        f"{SELF_EMPLOYED}#belgium_self_employed_article_11_professional_income_base",
        "belgium_self_employed_gross_professional_income",
        "yse",
        ANNUALIZED_INPUT,
    ),
    supplied(
        "tsceesp_be",
        "special_social_security",
        f"{SPECIAL_SSC}#belgium_special_social_security_article_108_annual_contribution",
        "belgium_special_social_security_article_107_household_income",
        "il_taxabley",
        ANNUALIZED_INPUT,
    ),
    supplied(
        "tinrg_be",
        "regional_local_capital",
        f"{REGIONAL_PIT}#belgium_pit_regional_reduced_state_tax_base",
        "belgium_pit_regional_reduced_state_tax_supplied_amount",
        "tinna_s",
        ANNUALIZED_INPUT,
    ),
    supplied(
        "tinmu_be",
        "regional_local_capital",
        f"{REGIONAL_PIT}#belgium_pit_local_additions_base_state_plus_regional",
        "belgium_pit_regional_reduced_state_tax_supplied_amount",
        "tinna_s",
        ANNUALIZED_INPUT,
        source_after="def _local_municipal_case(",
    ),
    supplied(
        "tinmu_be",
        "regional_local_capital",
        f"{REGIONAL_PIT}#belgium_pit_local_additions_base_state_plus_regional",
        "belgium_pit_regional_supplied_additional_tax_amount",
        "tinrg_s",
        ANNUALIZED_INPUT,
    ),
    supplied(
        "tinmu_be",
        "regional_local_capital",
        f"{REGIONAL_PIT}#belgium_pit_local_supplied_fiscal_expenditure_reduction_amount",
        "belgium_pit_local_supplied_low_wage_work_bonus_reduction_amount",
        "tintcly_s",
        ANNUALIZED_INPUT,
    ),
    supplied(
        "tinmu_be",
        "regional_local_capital",
        f"{REGIONAL_PIT}#belgium_pit_local_supplied_fiscal_expenditure_reduction_amount",
        "belgium_pit_local_supplied_childcare_reduction_amount",
        "tintcch_s",
        "Use the annualized EUROMOD fiscal reduction as a supplied amount.",
    ),
    supplied(
        "tinkt_be",
        "regional_local_capital",
        f"{CAPITAL}#belgium_capital_income_separate_tax",
        "belgium_capital_income_taxable_movable_income",
        "yiy_s",
        ANNUALIZED_INPUT,
    ),
    supplied(
        "tprhm_be",
        "property_tax",
        f"{CADASTRAL}#belgium_cadastral_income_indexed_before_rounding",
        "belgium_cadastral_income_non_indexed",
        "khooo",
        "Use annual cadastral income as supplied.",
    ),
    supplied(
        "tprhm_be",
        "property_tax",
        "be:statutes/property_tax/immovable_withholding#belgium_immovable_withholding_ordinary_gross_tax",
        "belgium_immovable_withholding_taxable_cadastral_income",
        "khooo_s",
        "Use the annual EUROMOD output.",
    ),
    supplied(
        "tprhm_be",
        "property_tax",
        "be-vlg:statutes/property_tax/immovable_withholding#flanders_immovable_withholding_ordinary_gross_tax",
        "flanders_immovable_withholding_taxable_cadastral_income",
        "khooo_s",
        "Use the annual EUROMOD output.",
    ),
    supplied(
        "bmact_be",
        "maternity_leave",
        f"{MATERNITY}#belgium_maternity_article_216_first_30_days_remuneration_base",
        "belgium_maternity_uncapped_lost_daily_remuneration",
        "yem",
        "Divide the annualized EUROMOD output by 312 working days.",
        unit="EUR/day",
    ),
    supplied(
        "bpact_be",
        "birth_leave",
        f"{BIRTH_LEAVE}#belgium_birth_leave_article_30_employer_paid_amount",
        "belgium_birth_leave_uncapped_lost_daily_remuneration",
        "yem",
        "Divide the annualized EUROMOD output by 312 working days.",
        unit="EUR/day",
    ),
    supplied(
        "bwkrg_be",
        "flemish_jobbonus",
        f"{JOBBONUS}#flanders_jobbonus_annual_full_time_amount_before_proration",
        "flanders_jobbonus_average_monthly_gross_wage_at_full_time",
        "yemeq_s",
        "Divide the annualized EUROMOD output by 12.",
        unit="EUR/month",
    ),
    supplied(
        "bun_be",
        "unemployment",
        f"{UNEMPLOYMENT}#belgium_unemployment_article_111_capped_average_daily_wage",
        "belgium_unemployment_average_daily_wage",
        "yempv_s",
        "Divide the annualized EUROMOD output by 312 compensable days.",
        unit="EUR/day",
    ),
    supplied(
        "bed_be",
        "study_allowance",
        f"{STUDY}#belgium_study_allowance_annual_amount",
        "belgium_study_allowance_region",
        "drgn1",
        "Pass the Flanders and Wallonia region codes through.",
        unit="count",
    ),
    supplied(
        "bchba_be",
        "family_benefits",
        f"{BIRTH}#belgium_family_benefits_birth_allowance_amount",
        "belgium_family_benefits_birth_allowance_child_age_years",
        "dag",
        "Use age in years.",
        unit="count",
    ),
    supplied(
        "bchba_be",
        "family_benefits",
        f"{BIRTH}#belgium_family_benefits_birth_allowance_amount",
        "belgium_family_benefits_birth_allowance_region",
        "drgn1",
        "Pass the Brussels, Flanders and Wallonia region codes through.",
        unit="count",
    ),
    supplied(
        "tscpe_be",
        "pensioner_contributions",
        f"{PENSION}#belgium_pension_solidarity_article_68_total_monthly_gross_pensions",
        "belgium_pension_solidarity_monthly_gross_legal_pensions",
        "poa",
        "Use monthly old-age pension as supplied.",
    ),
)

# Concrete statutory parameters where the comparison evidence reaches the
# schedule or amount but does not name an EUROMOD parameter. Additional
# unknowns retain a policy-level placeholder.
DEFERRED_PARAMETERS = {
    "tintace_be": (
        f"{FORFAIT}#belgium_pit_article_51_employee_forfait_rate",
        f"{FORFAIT}#belgium_pit_article_51_employee_and_business_profit_cap",
    ),
    "tinkt_be": (f"{CAPITAL}#belgium_movable_withholding_general_rate",),
    "tinfe_be": (f"{PIT}#belgium_pit_pilot_article_289ter1_work_bonus_credit_ceiling",),
    "tinna_be": tuple(
        f"be:statutes/income_tax/individual/rate_scale#belgium_pit_article_130_{name}"
        for name in (
            "first_bracket_upper_threshold",
            "second_bracket_upper_threshold",
            "third_bracket_upper_threshold",
            "first_bracket_rate",
            "second_bracket_rate",
            "third_bracket_rate",
            "top_bracket_rate",
        )
    ),
    "tscee_be": tuple(
        f"{WORKER_RATE}#belgium_article_38_section_2_ordinary_worker_{leg}_rate"
        for leg in ("pension", "indemnities", "unemployment", "health_care")
    ),
    "tscpe_be": (
        f"{PENSION}#belgium_health_insurance_article_191_pension_withholding_rate",
    ),
    "bwkrg_be": tuple(
        f"{JOBBONUS}#flanders_jobbonus_2025_{name}"
        for name in (
            "lower_monthly_gross_wage_threshold",
            "upper_monthly_gross_wage_threshold",
            "maximum_annual_full_time_amount",
            "fixed_top_up",
        )
    ),
    "bmact_be": (
        f"{MATERNITY}#belgium_maternity_article_216_first_30_days_uncapped_worker_rate",
        f"{MATERNITY}#belgium_maternity_article_216_after_30_days_rate",
    ),
    "bpact_be": (f"{BIRTH_LEAVE}#belgium_birth_leave_article_223bis_indemnity_rate",),
}


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        text=True,
        capture_output=True,
    ).stdout


class Snapshot:
    def __init__(self, root: Path):
        self.root = root
        self.commit = git(root, "rev-parse", "HEAD").strip()

    @cache
    def read(self, path: str) -> str:
        return git(self.root, "show", f"{self.commit}:{path}")

    @cache
    def yaml(self, path: str) -> dict:
        return yaml.safe_load(self.read(path))

    def line(self, path: str, anchor: str, *, start=1) -> tuple[int, str]:
        for number, line in enumerate(self.read(path).splitlines(), 1):
            if number >= start and anchor in line:
                return number, line
        raise ValueError(f"{path}: cannot find {anchor!r}")

    def evidence(self, path: str, anchor: str, *, start=1) -> str:
        number, _ = self.line(path, anchor, start=start)
        return f"{path}:{number}"


def binding_output_rows(oracle: Snapshot, policies: dict):
    for concept, entry in oracle.yaml(MAPPINGS)["concepts"].items():
        target = entry.get("targets", {}).get("euromod")
        if not isinstance(target, dict) or target.get("scope", {}).get("geoid") != "BE":
            continue
        identifier = target["name"]
        owners = [
            code
            for code, policy in policies.items()
            if identifier in policy["output_vars"]
        ]
        if identifier in OUTPUT_POLICIES:
            policy = OUTPUT_POLICIES[identifier]
        elif len(owners) == 1:
            policy = owners[0]
        elif not owners:
            continue
        else:
            raise ValueError(
                f"Select a policy for the shared output {identifier}: {owners}"
            )
        if policy in policies:
            yield Binding(
                policy,
                "output",
                concept,
                identifier,
                conversion=OUTPUT_CONVERSIONS.get(identifier, MONTHLY_OUTPUT),
            )


def version_rows(rule: dict):
    versions = sorted(
        (date.fromisoformat(str(version["effective_from"])), index, version)
        for index, version in enumerate(rule["versions"])
    )
    for position, (start, index, version) in enumerate(versions):
        end = (
            date.fromisoformat(str(version["effective_to"]))
            if version.get("effective_to")
            else date.max
        )
        if end < start:
            raise ValueError(f"{rule['name']}: effective_to precedes effective_from")
        next_start = (
            versions[position + 1][0] if position + 1 < len(versions) else date.max
        )
        yield index, version, start, end, next_start


def rule_path(concept: str) -> tuple[str, str]:
    module, _, name = concept.partition("#")
    return module.replace(":", "/", 1) + ".yaml", name


def get_rule(snapshot: Snapshot, concept: str) -> tuple[str, str, dict]:
    path, name = rule_path(concept)
    for rule in snapshot.yaml(path)["rules"]:
        if rule["name"] == name:
            return path, name, rule
    raise ValueError(f"{path}: missing rule {name}")


def number(node: ast.AST, rules: dict, on: date) -> Decimal:
    match node:
        case ast.Constant(value=value) if type(value) in (int, float):
            return Decimal(str(value))
        case ast.Name(id=name):
            return parameter_value(rules[name], rules, on)
        case ast.BinOp(left=left, op=op, right=right) if type(op) in OPERATORS:
            return OPERATORS[type(op)](
                number(left, rules, on), number(right, rules, on)
            )
        case ast.UnaryOp(op=ast.USub(), operand=operand):
            return -number(operand, rules, on)
        case _:
            raise ValueError(
                f"Unsupported RuleSpec parameter expression: {ast.unparse(node)}"
            )


def parameter_value(rule: dict, rules: dict, on: date) -> Decimal:
    if rule["kind"] != "parameter":
        raise ValueError(f"{rule['name']}: expected a RuleSpec parameter")
    for _, version, start, end, next_start in version_rows(rule):
        if start <= on <= end and on < next_start:
            return number(
                ast.parse(str(version["formula"]).strip(), mode="eval").body, rules, on
            )
    raise ValueError(f"{rule['name']}: no parameter version for {on}")


def proof_atoms(rule: dict, index: int):
    for atom in rule.get("metadata", {}).get("proof", {}).get("atoms", []):
        version = VERSION_PATH.match(atom["path"])
        if version and int(version[1]) != index:
            continue
        if atom.get("source", {}).get("corpus_citation_path"):
            yield atom["source"]["corpus_citation_path"]


def citation(path: str, source: str) -> dict:
    marker = re.search(r"/article[/-]([^/]+)", path)
    if not marker:
        marker = ARTICLE.search(source)
    return {"article": marker[1] if marker else None, "corpus_citation_path": path}


def module_citation(snapshot: Snapshot, path: str) -> str:
    return snapshot.yaml(path)["module"]["source_verification"]["corpus_citation_path"]


def legal_proof(
    snapshot: Snapshot, path: str, rule: dict, index: int, on: date
) -> list:
    proof = [
        citation(corpus, rule.get("source", "")) for corpus in proof_atoms(rule, index)
    ]
    for ref in OUTPUT_PROOFS.get(rule["name"], ()):
        ref_path, ref_name = rule_path(ref)
        if ref_name:
            _, _, upstream = get_rule(snapshot, ref)
            source = upstream.get("source", "")
            for i, _, start, end, next_start in version_rows(upstream):
                if start <= on <= end and on < next_start:
                    paths = list(proof_atoms(upstream, i)) or [
                        module_citation(snapshot, ref_path)
                    ]
                    proof.extend(citation(corpus, source) for corpus in paths)
        else:
            proof.append(
                citation(module_citation(snapshot, ref_path), rule.get("source", ""))
            )
    if not proof:
        # Some compositions only cite their source at module level.
        proof.append(citation(module_citation(snapshot, path), rule.get("source", "")))
    unique = {(item["corpus_citation_path"], item["article"]): item for item in proof}
    return sorted(
        unique.values(),
        key=lambda item: (item["corpus_citation_path"], item["article"] or ""),
    )


def rule_unit(rule: dict) -> str:
    if rule.get("unit") == "EUR":
        if rule.get("period") == "Month" or (
            not rule.get("period") and "_monthly_" in rule["name"]
        ):
            return "EUR/month"
        if rule.get("period") == "Day":
            return "EUR/day"
        return "EUR"
    return {
        "Rate": "fraction",
        "Count": "count",
        "Integer": "count",
        "Decimal": "decimal",
    }[rule["dtype"]]


def oracle_evidence(oracle: Snapshot, binding: Binding) -> dict:
    evidence = {}
    if binding.identifier:
        path, anchor = binding.source or (MAPPINGS, f"name: {binding.identifier}")
        section = binding.source_after if binding.source else f"  {binding.concept}:"
        start = oracle.line(path, section)[0] if section else 1
        number, line = oracle.line(path, anchor, start=start)
        if not re.search(
            r"(?<![\w$])" + re.escape(binding.identifier) + r"(?![\w$])", line
        ):
            raise ValueError(
                f"{path}:{number}: missing identifier {binding.identifier!r}"
            )
        evidence["identifier"] = f"{path}:{number}"
    if binding.function:
        evidence["function"] = oracle.evidence(ISSUES, binding.function)
    return evidence


def make_rows(
    oracle: Snapshot, rulespec: Snapshot, binding: Binding, oracle_identity: dict
):
    euromod = {
        **oracle_identity,
        "policy": binding.policy,
        "identifier": binding.identifier,
        "function": binding.function,
        "role": binding.role,
    }
    evidence = oracle_evidence(oracle, binding)
    row = {
        "euromod": euromod,
        "axiom": None,
        "conversion": binding.conversion,
        "evidence": {"axiom_oracles": evidence, "rulespec_be": None},
    }
    if binding.concept is None:
        yield {
            **row,
            "status": "unbound",
            "reason": binding.reason or MISSING_PARAMETERS,
        }
        return

    path, name, rule = get_rule(rulespec, binding.concept)
    # The anchor includes the exact rule name and works with either indent style.
    line = next(
        i
        for i, text in enumerate(rulespec.read(path).splitlines(), 1)
        if text.strip() == f"- name: {name}"
    )
    row["evidence"]["rulespec_be"] = f"{path}:{line}"
    versions = list(version_rows(rule))
    overlap = [
        version
        for version in versions
        if version[2] <= END and version[3] >= START and version[4] > START
    ]
    # Preserve the evidenced association even if the pinned rule has drifted
    # outside the model year, and surface the date mismatch explicitly.
    selected = overlap or [next((v for v in versions if v[2] > END), versions[-1])]
    for index, version, start, end, _ in selected:
        on = max(start, START) if overlap else start
        value = None
        if binding.input_name and binding.input_name not in str(version["formula"]):
            raise ValueError(
                f"{path}:{line}: {name} does not read {binding.input_name}"
            )
        if binding.role == "parameter" and not binding.input_name:
            rules = {entry["name"]: entry for entry in rulespec.yaml(path)["rules"]}
            decimal = parameter_value(rule, rules, on)
            value = (
                int(decimal)
                if decimal == decimal.to_integral_value()
                else float(decimal)
            )
        axiom = {
            "module": path,
            "rule_id": name,
            "effective_from": start.isoformat(),
            "effective_to": end.isoformat() if version.get("effective_to") else None,
            "value": value,
            "unit": binding.unit or rule_unit(rule),
            "proof": legal_proof(rulespec, path, rule, index, on),
        }
        if binding.input_name:
            axiom["input"] = binding.input_name
        status = "unbound" if binding.identifier is None else "bound"
        reason = binding.reason
        if not overlap:
            date_reason = "The pinned RuleSpec rule has no effective version in the 2025 model year."
            reason = f"{reason} {date_reason}" if reason else date_reason
        if status == "bound" and reason:
            status = "candidate"
        yield {**row, "axiom": axiom, "status": status, "reason": reason}


def build(oracle_root: Path, rulespec_root: Path) -> dict:
    oracle, rulespec = Snapshot(oracle_root), Snapshot(rulespec_root)
    manifest = oracle.yaml(UNIVERSE)
    identity = {key: manifest["oracle"][key] for key in ("model", "release", "system")}
    policies = {
        policy["oracle_policy_name"]: policy
        for policy in manifest["policies"]
        if policy["in_scope"]
    }
    bindings = list(binding_output_rows(oracle, policies))
    bindings.extend(EXTRA_BINDINGS)
    bindings.extend(
        parameter(policy, concept, reason=NO_PARAMETER)
        for policy, concepts in DEFERRED_PARAMETERS.items()
        for concept in concepts
    )
    headers = []
    for code, policy in sorted(policies.items(), key=lambda item: item[1]["id"]):
        rows = [
            row
            for binding in bindings
            if binding.policy == code
            for row in make_rows(oracle, rulespec, binding, identity)
        ]
        if not any(
            row["status"] == "unbound" and row["euromod"]["identifier"] is None
            for row in rows
        ):
            reason = MISSING_PARAMETERS
            if code == "tintb_be":
                reason = "The marital-quotient suite compares total PIT. It establishes no binding to a registered tintb_be output or parameter."
            rows.extend(
                make_rows(
                    oracle, rulespec, parameter(code, None, reason=reason), identity
                )
            )
        headers.append(
            {
                "id": policy["id"],
                "policy": code,
                "oracle_switch": policy["oracle_switch"],
                "suite": policy.get("suite"),
                "evidence": oracle.evidence(UNIVERSE, f"- id: {policy['id']}"),
                "rows": sorted(rows, key=row_order),
            }
        )
    return {
        "schema": "axiom_oracles.euromod_be_parameter_map.v1",
        "oracle": identity,
        "rulespec_be_commit": rulespec.commit,
        "policies": headers,
    }


def row_order(row: dict) -> tuple:
    axiom = row["axiom"] or {}
    euromod = row["euromod"]
    return (
        {"bound": 0, "candidate": 1, "unbound": 2}[row["status"]],
        euromod["role"],
        euromod["identifier"] or "",
        axiom.get("module", ""),
        axiom.get("rule_id", ""),
        axiom.get("effective_from", ""),
        axiom.get("input", ""),
    )


def write_map(document: dict, output: Path) -> None:
    output.write_text(
        json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rulespec_be", type=Path, help="rulespec-be Git checkout")
    parser.add_argument("--output", type=Path, default=ROOT / OUTPUT)
    args = parser.parse_args()
    write_map(build(ROOT, args.rulespec_be), args.output)


if __name__ == "__main__":
    main()
