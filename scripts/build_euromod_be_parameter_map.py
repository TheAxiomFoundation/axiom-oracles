#!/usr/bin/env python3
"""Build the BE_2025 crosswalk from committed comparison and RuleSpec evidence.

A binding identifies a comparison surface, including slices with known oracle
residuals. Parity is assessed separately. Fixed values come from RuleSpec
parameters. Computed outputs and supplied inputs have no fixed value. Supplied
inputs either come from a shared scenario or are read back from EUROMOD.
Comparison-output rows include established and candidate associations.
A candidate is an identified hypothesis awaiting evidence about the live
function or its scope.
An unbound row lacks a committed identifier or evidence for a counterpart.
Dates are inclusive resolved bounds, with an open end represented by null.
"""

from __future__ import annotations

import argparse
import ast
from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from functools import cache
from io import StringIO
import json
import operator
from pathlib import Path
import re
import subprocess
import sys
import tokenize

import yaml


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from axiom_oracles.adapters.euromod.runner import parse_constant_overrides  # noqa: E402

OUTPUT = Path("axiom_oracles/data/euromod_be_parameter_map.json")
UNIVERSE = "conformance/be.yaml"
MAPPINGS = "axiom_oracles/config/concept_mappings.yaml"
ISSUES = "axiom_oracles/data/euromod_issues.json"
STUDY_COMPARISON = "comparisons/be-study-allowance.yaml"
START, END = date(2025, 1, 1), date(2025, 12, 31)
VERSION_PATH = re.compile(r"versions\[(\d+)\]")
ONE_DAY = timedelta(days=1)
ARTICLE_PATH = re.compile(r"/article[/-]([^/]+)(?:/|$)")
SLASH_ARTICLE_REFERENCE = re.compile(
    r"\barticle\s+(\d+[a-z]*(?:/\d+[a-z]*)+)\b", re.IGNORECASE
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
UNEMPLOYMENT_MINIMUM = "be:regulations/unemployment/minimum_daily_amounts"
UNEMPLOYMENT_PILOT = "be:regulations/unemployment/pilot_oracle_pipeline"
SOCIAL_PROTECTION = (
    "be-vlg:regulations/social_security/flemish_social_protection/premium"
)
CIR = "be/statute/fisconetplus/cir92/revenus-2025"
JOBBONUS_ORDER = (
    "be-vlg/regulation/codex-vlaanderen/jobbonus/implementation-order-2025/block-6"
)
WORK_BONUS_DECREE = "be/regulation/arrete/2000/01/17/2000022082/article/1"
BIRTH_AMOUNT_RULE = "belgium_family_benefits_birth_allowance_amount"
DG_FREEZE = (
    "be-dg/statute/justel/decret-2018-04-23/2018202523/family-benefits-current/block-1"
)
DG_AMENDMENT = "be-dg/statute/moniteur/decret-2025-12-22/2026001207/program-decree-2025-ii-family-benefits/block-1"
PIT_BRACKETS = (
    "first_bracket_upper_threshold",
    "second_bracket_upper_threshold",
    "third_bracket_upper_threshold",
    "first_bracket_rate",
    "second_bracket_rate",
    "third_bracket_rate",
    "top_bracket_rate",
)

# RuleSpec references for single-article sources indexed by page, block, or chunk.
CORPUS_ARTICLES = {
    f"{CIR}/page-73": "23",
    f"{CIR}/page-121": "51",
    f"{CIR}/page-122": "51",
    f"{CIR}/page-253": "147",
    f"{CIR}/page-446": "255",
    f"{CIR}/page-461": "269",
    f"{CIR}/page-515": "289ter/1",
    f"{CIR}/page-721": "518",
    "be-vlg/regulation/codex-vlaanderen/social-protection/implementation-order-2025/chunk-26": "68",
    "be-vlg/statute/codex-vlaanderen/social-protection/decree-2018-05-18/block-23": "45",
}
# Some source blocks contain multiple articles, identified by the citing rule.
RULE_CORPUS_ARTICLES = {
    # The German-speaking Community amounts module identifies the freeze and
    # its amendment in the two blocks used by the birth-allowance route.
    (DG_FREEZE, BIRTH_AMOUNT_RULE): "117.3",
    (DG_AMENDMENT, BIRTH_AMOUNT_RULE): "17",
    (f"{CIR}/page-161", "belgium_pit_article_87_88_spouse_imputation_cap"): "87",
    **{
        (f"{CIR}/page-181", f"belgium_pit_{prefix}article_130_{suffix}"): "130"
        for prefix in ("", "pilot_")
        for suffix in (*PIT_BRACKETS, "base_tax")
    },
    (f"{CIR}/page-181", "belgium_pit_base_tax_free_amount"): "131",
    (f"{CIR}/page-181", "belgium_pit_taxpayer_disability_tax_free_increase"): "131",
    (f"{CIR}/page-181", "belgium_pit_pilot_base_tax_free_amount"): "131",
    (f"{CIR}/page-686", "belgium_pit_local_municipal_additional_tax"): "465",
    (
        f"{CIR}/page-686",
        "belgium_immovable_withholding_additional_centimes_rate",
    ): "464/1",
    (f"{CIR}/page-687", "belgium_pit_local_additions_base_state_plus_regional"): "466",
    (
        f"{CIR}/page-687",
        "belgium_pit_article_468_agglomeration_additional_tax_rate_cap",
    ): "468",
    (
        f"{CIR}/page-687",
        "belgium_pit_pilot_article_468_agglomeration_additional_tax_rate_cap",
    ): "468",
    (JOBBONUS_ORDER, "flanders_jobbonus_2025_fixed_top_up"): "2/2",
    **{
        (JOBBONUS_ORDER, f"flanders_jobbonus_2025_{suffix}"): "2/1"
        for suffix in (
            "lower_monthly_gross_wage_threshold",
            "upper_monthly_gross_wage_threshold",
            "maximum_annual_full_time_amount",
        )
    },
}
SOCIAL_INTEGRATION = "be:statutes/social_integration/minimum_income_amounts"
CAPITAL = "be:statutes/income_tax/movable_withholding/rates"


@dataclass(frozen=True)
class Binding:
    policy: str
    role: str
    concept: str | None
    identifier: str | None
    source: str | None = None
    conversion: str | None = None
    reason: str | None = None
    function: str | None = None
    input_name: str | None = None
    unit: str | None = None
    source_function: str | None = None
    input_direction: str | None = None
    bridge_destination: str | None = None


# The registered total PIT output is shared across PIT stages.
SHARED_OUTPUT_POLICIES = {
    "tin_s": "tinna_be",
}
# The EUROMOD runner's DERIVED_OUTPUTS defines net worker SSC. The
# euromod-be-2025-cadastral-income-rounding issue documents khooo_s.
ADAPTER_OUTPUT_POLICIES = {
    "tscee_net_s": "tscee_be",
    "khooo_s": "tprhm_be",
}
# Current comparison associations must survive changes to concept_mappings.yaml.
EXPECTED_OUTPUTS = {
    ("bch_be", "bch_s"): (
        f"{CHILD}#belgium_family_benefits_child_benefit_base_2025_annual_amount",
        f"{CHILD}#belgium_child_benefit_brussels_2025_annual_amount_with_social_supplement",
        f"{CHILD}#belgium_child_benefit_brussels_2025_same_age_children_annual_household_amount_with_social_supplement",
        f"{CHILD}#belgium_child_benefit_wallonia_2025_annual_amount_with_social_supplement",
    ),
    ("bchba_be", "bchba_s"): (f"{BIRTH}#{BIRTH_AMOUNT_RULE}",),
    ("bed_be", "bed_s"): (f"{STUDY}#belgium_study_allowance_annual_amount",),
    ("bmact_be", "bmact_s"): (
        f"{MATERNITY}#belgium_maternity_article_216_rest_period_amount",
    ),
    ("bpact_be", "bpact_s"): (
        f"{BIRTH_LEAVE}#belgium_birth_leave_total_compensation_amount",
    ),
    ("bsa_be", "bsa_s"): (
        "be:statutes/social_integration/payable_amount#belgium_social_integration_income_support_annual_amount",
    ),
    ("bsaoa_be", "bsaoa_s"): (
        "be:statutes/income_guarantee_for_elderly/payable_amount#belgium_grapa_income_guarantee_for_elderly_annual_amount",
    ),
    ("bun_be", "bun_s"): (
        f"{UNEMPLOYMENT_PILOT}#belgium_unemployment_ordinary_pilot_monthly_payable_amount",
    ),
    ("bwkrg_be", "bwkrg_s"): (f"{JOBBONUS}#flanders_jobbonus_annual_amount",),
    ("tci_be", "tci_s"): (
        f"{SOCIAL_PROTECTION}#flanders_social_protection_annual_premium",
    ),
    ("tinfe_be", "tintcly_s"): (
        f"{PIT}#belgium_pit_pilot_article_289ter1_low_wage_work_bonus_credit",
    ),
    ("tinkt_be", "tinkt_s"): (f"{CAPITAL}#belgium_capital_income_separate_tax",),
    ("tinmu_be", "tinmu_s"): (
        f"{REGIONAL_PIT}#belgium_pit_local_municipal_additional_tax",
    ),
    ("tinna_be", "tin_s"): (
        f"{PIT}#belgium_pit_pilot_federal_and_local_tax_before_withholding",
        "be:statutes/income_tax/individual/couple_pit_oracle_pipeline#belgium_pit_couple_federal_and_local_tax_before_withholding",
        f"{PENSIONER_PIT}#belgium_pit_pensioner_federal_and_local_tax_before_withholding",
        "be:statutes/income_tax/individual/self_employed_oracle_pipeline#belgium_pit_self_employment_federal_regional_and_local_tax_before_withholding",
    ),
    ("tinna_be", "tintcri_s"): (
        f"{PENSIONER_PIT}#belgium_pit_pensioner_replacement_reduction_after_limits",
        f"{PENSIONER_PIT}#belgium_pit_replacement_unemployment_reduction_after_limits",
        f"{PENSIONER_PIT}#belgium_pit_replacement_sickness_invalidity_reduction_after_limits",
    ),
    ("tinrg_be", "tinrg_s"): (f"{REGIONAL_PIT}#belgium_pit_regional_additional_tax",),
    ("tintace_be", "tintace_s"): (
        f"{PIT}#belgium_pit_pilot_worker_forfait_professional_expenses",
    ),
    ("tprhm_be", "khooo_s"): (
        f"{CADASTRAL}#belgium_immovable_withholding_taxable_cadastral_income_from_unindexed",
    ),
    ("tprhm_be", "tprhm_s"): (
        "be:statutes/property_tax/gross_withholding_and_supplied_centimes#belgium_immovable_withholding_gross_tax_after_supplied_local_centimes",
    ),
    ("tscee_be", "tscee_net_s"): (
        f"{EMPLOYEE}#belgium_employee_social_security_ordinary_worker_contribution",
    ),
    ("tscee_be", "tscee_s"): (
        f"{EMPLOYEE}#belgium_employee_social_security_article_38_contribution_before_reductions",
    ),
    ("tscee_be", "tsceerd_s"): (
        f"{WORK_BONUS}#belgium_worker_work_bonus_full_year_equal_monthly_total_reduction",
    ),
    ("tsceesp_be", "tsceesp_s"): (
        f"{SPECIAL_SSC}#belgium_special_social_security_article_108_annual_contribution",
    ),
    ("tscer_be", "tscer_s"): (
        f"{EMPLOYER}#belgium_employer_social_security_ordinary_worker_contribution",
    ),
    ("tscpe_be", "tscpe_s"): (
        f"{PENSIONER_PIT}#belgium_pit_pensioner_annual_social_withholding",
        f"{PENSION}#belgium_pensioner_total_annual_health_and_solidarity_withholding",
    ),
    ("tscse_be", "tscse_s"): (
        f"{SELF_EMPLOYED}#belgium_self_employed_selected_annual_social_contribution",
    ),
}
OUTPUT_CONVERSIONS = {
    "bun_s": "Multiply the stored amount by 12 to recover one month's benefit.",
    "khooo_s": "Both amounts are annual. RuleSpec rounds to the nearest euro.",
    "tprhm_s": "Both amounts are annual. Preserve the raw EUROMOD output.",
    "tscee_net_s": "Subtract the work-bonus reduction from gross SSC and multiply by 12.",
}
MONTHLY_OUTPUT = "Multiply the monthly EUROMOD output by 12."
ANNUALIZED_INPUT = "Use the annualized value read back from EUROMOD."
POST_UPRATING_INPUT = "Use the post-uprating EUROMOD input value, annualized."
EUROMOD_READBACK = "euromod_readback"
SHARED_SCENARIO_INPUT = "shared_scenario_input"
REGIONAL_RATE = "Supply the regional scenario rate as a decimal fraction."
NO_PARAMETER = (
    "The committed evidence names no EUROMOD parameter for this RuleSpec rule."
)
MISSING_PARAMETERS = (
    "Further parameter bindings need EUROMOD identifiers and scope evidence."
)

# Composed rules can lack proof atoms of their own. These references identify
# supporting rules or modules. The row keeps its own rule as binding evidence.
SUPPORTING_PROOFS = {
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
        f"{REGIONAL_PIT}#belgium_pit_local_additions_base_state_plus_regional",
    ),
    "belgium_pit_local_municipal_additional_tax": (
        f"{REGIONAL_PIT}#belgium_pit_local_additions_base_state_plus_regional",
    ),
    "belgium_unemployment_ordinary_pilot_monthly_payable_amount": (
        f"{UNEMPLOYMENT}#belgium_unemployment_article_114_first_three_months_replacement_rate",
        f"{UNEMPLOYMENT_MINIMUM}#belgium_unemployment_minimum_isolated_first_six_months_daily_amount",
    ),
    "belgium_worker_work_bonus_full_year_equal_monthly_reference_annual_remuneration": (
        (
            f"{WORK_BONUS}#belgium_worker_work_bonus_full_year_equal_monthly_total_reduction",
            WORK_BONUS_DECREE,
        ),
    ),
    "belgium_unemployment_article_111_capped_average_daily_wage": (
        f"{UNEMPLOYMENT}#belgium_unemployment_article_111_wage_cap_a1",
    ),
    "belgium_immovable_withholding_taxable_cadastral_income_from_unindexed": (
        f"{CADASTRAL}#belgium_cadastral_income_indexed",
        f"{CADASTRAL}#belgium_cadastral_income_index_coefficient",
    ),
    "flanders_social_protection_annual_premium": (
        f"{SOCIAL_PROTECTION}#flanders_social_protection_article_68_2025_health_index_ratio",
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
    BIRTH_AMOUNT_RULE: (BIRTH,),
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
    "flanders_jobbonus_annual_full_time_amount_before_proration": (
        f"{JOBBONUS}#flanders_jobbonus_2025_maximum_annual_full_time_amount",
    ),
    "flanders_jobbonus_annual_amount": (
        JOBBONUS,
        f"{JOBBONUS}#flanders_jobbonus_2025_maximum_annual_full_time_amount",
    ),
}


def parameter(policy, concept, identifier=None, *, source=ISSUES, **kwargs):
    return Binding(
        policy,
        "parameter",
        concept,
        identifier,
        source if identifier else None,
        **kwargs,
    )


def supplied(
    policy,
    suite,
    concept,
    input_name,
    identifier,
    conversion,
    *,
    input_direction=EUROMOD_READBACK,
    **kwargs,
):
    return Binding(
        policy,
        "input",
        concept,
        identifier,
        f"axiom_oracles/suites/be_{suite}.py",
        conversion,
        input_name=input_name,
        input_direction=input_direction,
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
        conversion="Compare decimal fractions.",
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
            source_function="be_pensioner_contributions_cases",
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
        source_function="be_pensioner_contributions_cases",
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
            conversion=REGIONAL_RATE,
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
        conversion=REGIONAL_RATE,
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
            source_function=f"_single_worker_{case}_case",
        )
        for policy, case in (("tinna_be", "pit"), ("tintace_be", "forfait"))
    ),
    *(
        supplied(
            "tinna_be",
            "worker",
            f"{PENSIONER_PIT}#{rule}",
            input_name,
            identifier,
            POST_UPRATING_INPUT,
            source_function="_replacement_income_pit_case",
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
            source=STUDY_COMPARISON,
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
        "axiom_oracles/suites/be_regional_local_capital.py",
        MONTHLY_OUTPUT,
        reason="The regional suite identifies and consumes the reduced State tax. The committed comparisons use it as an input bridge without an independent paired output.",
        source_function="_regional_surcharge_case",
        bridge_destination=(
            f"{REGIONAL_PIT}#input.belgium_pit_regional_reduced_state_tax_supplied_amount"
        ),
    ),
    supplied(
        "tscee_be",
        "worker",
        f"{EMPLOYEE}#belgium_employee_social_security_article_38_contribution_before_reductions",
        "belgium_employee_social_security_contribution_base",
        "yem",
        ANNUALIZED_INPUT,
        source_function="_single_worker_ssc_case",
    ),
    supplied(
        "tscee_be",
        "worker",
        f"{WORK_BONUS}#belgium_worker_work_bonus_full_year_equal_monthly_reference_annual_remuneration",
        "belgium_worker_work_bonus_supplied_reference_annual_remuneration",
        "yemeq_s",
        ANNUALIZED_INPUT,
        source_function="_single_worker_ssc_case",
    ),
    supplied(
        "tscer_be",
        "worker",
        f"{EMPLOYER}#belgium_employer_social_security_basic_contribution",
        "belgium_employer_social_security_contribution_base",
        "yem",
        ANNUALIZED_INPUT,
        source_function="_single_worker_employer_ssc_case",
    ),
    supplied(
        "tscse_be",
        "self_employed",
        f"{SELF_EMPLOYED}#belgium_self_employed_article_11_professional_income_base",
        "belgium_self_employed_gross_professional_income",
        "yse",
        ANNUALIZED_INPUT,
        source_function="_self_employed_case",
    ),
    supplied(
        "tsceesp_be",
        "special_social_security",
        f"{SPECIAL_SSC}#belgium_special_social_security_article_108_annual_contribution",
        "belgium_special_social_security_article_107_household_income",
        "il_taxabley",
        ANNUALIZED_INPUT,
        source_function="_special_contribution_case",
    ),
    supplied(
        "tinrg_be",
        "regional_local_capital",
        f"{REGIONAL_PIT}#belgium_pit_regional_reduced_state_tax_base",
        "belgium_pit_regional_reduced_state_tax_supplied_amount",
        "tinna_s",
        ANNUALIZED_INPUT,
        source_function="_regional_surcharge_case",
    ),
    supplied(
        "tinmu_be",
        "regional_local_capital",
        f"{REGIONAL_PIT}#belgium_pit_local_additions_base_state_plus_regional",
        "belgium_pit_regional_reduced_state_tax_supplied_amount",
        "tinna_s",
        ANNUALIZED_INPUT,
        source_function="_local_municipal_case",
    ),
    supplied(
        "tinmu_be",
        "regional_local_capital",
        f"{REGIONAL_PIT}#belgium_pit_local_additions_base_state_plus_regional",
        "belgium_pit_regional_supplied_additional_tax_amount",
        "tinrg_s",
        ANNUALIZED_INPUT,
        source_function="_local_municipal_case",
    ),
    supplied(
        "tinmu_be",
        "regional_local_capital",
        f"{REGIONAL_PIT}#belgium_pit_local_supplied_fiscal_expenditure_reduction_amount",
        "belgium_pit_local_supplied_low_wage_work_bonus_reduction_amount",
        "tintcly_s",
        ANNUALIZED_INPUT,
        source_function="_local_municipal_case",
    ),
    supplied(
        "tinmu_be",
        "regional_local_capital",
        f"{REGIONAL_PIT}#belgium_pit_local_supplied_fiscal_expenditure_reduction_amount",
        "belgium_pit_local_supplied_childcare_reduction_amount",
        "tintcch_s",
        "Supply the annualized low-tax dependent-child reduction to reconcile the municipal tax base.",
        source_function="_local_municipal_case",
    ),
    supplied(
        "tinkt_be",
        "regional_local_capital",
        f"{CAPITAL}#belgium_capital_income_separate_tax",
        "belgium_capital_income_taxable_movable_income",
        "yiy_s",
        ANNUALIZED_INPUT,
        source_function="_capital_income_tax_case",
    ),
    supplied(
        "tprhm_be",
        "property_tax",
        f"{CADASTRAL}#belgium_cadastral_income_indexed_before_rounding",
        "belgium_cadastral_income_non_indexed",
        "khooo",
        "Use annual cadastral income as supplied.",
        input_direction=SHARED_SCENARIO_INPUT,
        source_function="_euromod_property_owner_input",
    ),
    supplied(
        "tprhm_be",
        "property_tax",
        "be:statutes/property_tax/immovable_withholding#belgium_immovable_withholding_ordinary_gross_tax",
        "belgium_immovable_withholding_taxable_cadastral_income",
        "khooo_s",
        "Use the annual EUROMOD output.",
        source_function="_property_tax_case",
    ),
    supplied(
        "tprhm_be",
        "property_tax",
        "be-vlg:statutes/property_tax/immovable_withholding#flanders_immovable_withholding_ordinary_gross_tax",
        "flanders_immovable_withholding_taxable_cadastral_income",
        "khooo_s",
        "Use the annual EUROMOD output.",
        source_function="_property_tax_case",
    ),
    supplied(
        "bmact_be",
        "maternity_leave",
        f"{MATERNITY}#belgium_maternity_article_216_first_30_days_remuneration_base",
        "belgium_maternity_uncapped_lost_daily_remuneration",
        "yem",
        "Divide the annualized EUROMOD input readback by 312 working days.",
        unit="EUR/day",
        source_function="_maternity_leave_case",
    ),
    supplied(
        "bpact_be",
        "birth_leave",
        f"{BIRTH_LEAVE}#belgium_birth_leave_article_30_employer_paid_amount",
        "belgium_birth_leave_uncapped_lost_daily_remuneration",
        "yem",
        "Divide the annualized EUROMOD input readback by 312 working days.",
        unit="EUR/day",
        source_function="_birth_leave_case",
    ),
    supplied(
        "bwkrg_be",
        "flemish_jobbonus",
        f"{JOBBONUS}#flanders_jobbonus_annual_full_time_amount_before_proration",
        "flanders_jobbonus_average_monthly_gross_wage_at_full_time",
        "yemeq_s",
        "Divide the annualized EUROMOD output by 12.",
        unit="EUR/month",
        source_function="_jobbonus_case",
    ),
    supplied(
        "bun_be",
        "unemployment",
        f"{UNEMPLOYMENT}#belgium_unemployment_article_111_capped_average_daily_wage",
        "belgium_unemployment_average_daily_wage",
        "yempv_s",
        "Divide the annualized EUROMOD output by 312 compensable days.",
        unit="EUR/day",
        source_function="_single_ordinary_first_month_case",
    ),
    supplied(
        "bed_be",
        "study_allowance",
        f"{STUDY}#belgium_study_allowance_annual_amount",
        "belgium_study_allowance_region",
        "drgn1",
        "Pass the Flanders and Wallonia region codes through.",
        input_direction=SHARED_SCENARIO_INPUT,
        unit="count",
        source_function="_euromod_household_inputs",
    ),
    supplied(
        "bchba_be",
        "family_benefits",
        f"{BIRTH}#{BIRTH_AMOUNT_RULE}",
        "belgium_family_benefits_birth_allowance_child_age_years",
        "dag",
        "Use age in years.",
        input_direction=SHARED_SCENARIO_INPUT,
        unit="count",
        source_function="_euromod_person_row",
    ),
    supplied(
        "bchba_be",
        "family_benefits",
        f"{BIRTH}#{BIRTH_AMOUNT_RULE}",
        "belgium_family_benefits_birth_allowance_region",
        "drgn1",
        "Pass the region code through: Brussels (1), Flanders (2), Wallonia (3), German-speaking Community (4).",
        input_direction=SHARED_SCENARIO_INPUT,
        unit="count",
        source_function="_euromod_person_row",
    ),
    supplied(
        "tscpe_be",
        "pensioner_contributions",
        f"{PENSION}#belgium_pension_solidarity_article_68_total_monthly_gross_pensions",
        "belgium_pension_solidarity_monthly_gross_legal_pensions",
        "poa",
        "Use monthly old-age pension as supplied.",
        input_direction=SHARED_SCENARIO_INPUT,
        source_function="_euromod_input",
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
        for name in PIT_BRACKETS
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

    @cache
    def structure(self, path: str) -> yaml.Node:
        return yaml.compose(self.read(path), Loader=yaml.SafeLoader)

    @cache
    def python_module(self, path: str) -> ast.Module:
        return ast.parse(self.read(path))

    @cache
    def functions(self, path: str) -> dict:
        return {
            node.name: node
            for node in self.python_module(path).body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }


def binding_output_rows(oracle: Snapshot, policies: dict):
    found = set()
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
        if identifier in SHARED_OUTPUT_POLICIES:
            policy = SHARED_OUTPUT_POLICIES[identifier]
            if policy in policies and policy not in owners:
                raise ValueError(f"Missing registered output: {policy}/{identifier}")
        elif identifier in ADAPTER_OUTPUT_POLICIES:
            policy = ADAPTER_OUTPUT_POLICIES[identifier]
        elif len(owners) == 1:
            policy = owners[0]
        elif not owners:
            continue
        else:
            raise ValueError(
                f"Select a policy for the shared output {identifier}: {owners}"
            )
        if policy in policies:
            found.add((policy, identifier, concept))
            yield Binding(
                policy,
                "output",
                concept,
                identifier,
                conversion=OUTPUT_CONVERSIONS.get(identifier, MONTHLY_OUTPUT),
            )

    for (policy, identifier), concepts in EXPECTED_OUTPUTS.items():
        if policy in policies:
            for concept in concepts:
                if (policy, identifier, concept) not in found:
                    raise ValueError(
                        f"Missing comparison association: {policy}/{identifier} → {concept}"
                    )


def version_rows(rule: dict):
    versions = sorted(
        (date.fromisoformat(str(version["effective_from"])), index, version)
        for index, version in enumerate(rule["versions"])
    )
    for position, (start, index, version) in enumerate(versions):
        encoded_end = version.get("effective_to")
        end = date.fromisoformat(str(encoded_end)) if encoded_end else None
        if position + 1 < len(versions):
            successor = versions[position + 1][0]
            if successor == start:
                raise ValueError(f"{rule['name']}: duplicate effective_from {start}")
            superseded_end = successor - ONE_DAY
            end = min(end, superseded_end) if end is not None else superseded_end
        if end is not None and end < start:
            raise ValueError(f"{rule['name']}: effective_to precedes effective_from")
        yield index, version, start, end


def rule_path(concept: str) -> tuple[str, str]:
    module, _, name = concept.partition("#")
    return module.replace(":", "/", 1) + ".yaml", name


def get_rule(snapshot: Snapshot, concept: str) -> tuple[str, str, dict]:
    path, name = rule_path(concept)
    for rule in snapshot.yaml(path)["rules"]:
        if rule["name"] == name:
            return path, name, rule
    raise ValueError(f"{path}: missing rule {name}")


def number(node: ast.AST, resolve) -> Decimal:
    match node:
        case ast.Constant(value=value) if type(value) in (int, float):
            return Decimal(str(value))
        case ast.Name(id=name):
            return resolve(name)
        case ast.BinOp(left=left, op=op, right=right) if type(op) in OPERATORS:
            return OPERATORS[type(op)](number(left, resolve), number(right, resolve))
        case ast.UnaryOp(op=ast.USub(), operand=operand):
            return -number(operand, resolve)
        case _:
            raise ValueError(
                f"Unsupported RuleSpec parameter expression: {ast.unparse(node)}"
            )


def active_version(rule: dict, on: date):
    return next(
        (row for row in version_rows(rule) if row[2] <= on <= (row[3] or date.max)),
        None,
    )


def parameter_value(rule: dict, rules: dict, start: date, end: date | None) -> Decimal:
    def evaluate(on: date) -> tuple[Decimal, date]:
        through = end or date.max

        @cache
        def resolve(name: str) -> Decimal:
            nonlocal through
            parameter = rules[name]
            if parameter["kind"] != "parameter":
                raise ValueError(f"{name}: expected a RuleSpec parameter")
            active = active_version(parameter, on)
            if active is None:
                raise ValueError(f"{name}: no parameter version for {on}")
            _, version, _, resolved_end = active
            through = min(through, resolved_end or date.max)
            formula = ast.parse(str(version["formula"]).strip(), mode="eval").body
            return number(formula, resolve)

        value = resolve(rule["name"])
        return value, through

    value, through = evaluate(start)
    while through < (end or date.max):
        on = through + ONE_DAY
        next_value, through = evaluate(on)
        if next_value != value:
            raise ValueError(
                f"{rule['name']}: parameter value changes inside its interval on {on}"
            )
    return value


def proof_atoms(rule: dict, index: int):
    for atom in rule.get("metadata", {}).get("proof", {}).get("atoms", []):
        version = VERSION_PATH.match(atom["path"])
        if version and int(version[1]) != index:
            continue
        if atom.get("source", {}).get("corpus_citation_path"):
            yield atom["source"]["corpus_citation_path"]


def citation(
    path: str, scope: str, rule_name: str = "", *, reference: str | None = None
) -> dict:
    marker = ARTICLE_PATH.search(path)
    article = (
        marker[1]
        if marker
        else RULE_CORPUS_ARTICLES.get((path, rule_name), CORPUS_ARTICLES.get(path))
    )
    if reference and marker and "-" in marker[1]:
        # The locator escapes slashes. Use the citing text's spelling when it
        # names an article matching this locator.
        article = next(
            (
                number
                for number in SLASH_ARTICLE_REFERENCE.findall(reference)
                if number.replace("/", "-") == marker[1]
            ),
            article,
        )
    return {"article": article, "corpus_citation_path": path, "citation_scope": scope}


def module_citation(snapshot: Snapshot, path: str, rule_name: str = "") -> dict:
    module = snapshot.yaml(path)["module"]
    corpus = module["source_verification"]["corpus_citation_path"]
    return citation(corpus, "module", rule_name, reference=module.get("summary"))


def legal_proof(
    snapshot: Snapshot, path: str, rule: dict, index: int, on: date
) -> list:
    name = rule["name"]
    proof = [
        citation(corpus, "rule", name, reference=rule.get("source"))
        for corpus in proof_atoms(rule, index)
    ]
    for reference in SUPPORTING_PROOFS.get(name, ()):
        ref, required_corpus = (
            reference if isinstance(reference, tuple) else (reference, None)
        )
        ref_path, ref_name = rule_path(ref)
        if not ref_name:
            proof.append(module_citation(snapshot, ref_path))
            continue

        _, _, upstream = get_rule(snapshot, ref)
        active = active_version(upstream, on)
        paths = list(proof_atoms(upstream, active[0])) if active else []
        if required_corpus is not None:
            if required_corpus not in paths:
                raise ValueError(f"{ref}: missing proof from {required_corpus}")
            paths = [required_corpus]
        if paths:
            proof.extend(
                citation(corpus, "rule", ref_name, reference=upstream.get("source"))
                for corpus in paths
            )
        elif active:
            proof.append(module_citation(snapshot, ref_path, ref_name))
    if not proof:
        proof.append(module_citation(snapshot, path, name))

    # A rule-specific proof takes precedence when the module names it too.
    unique = {}
    for item in proof:
        key = (item["corpus_citation_path"], item["article"])
        if key not in unique or item["citation_scope"] == "rule":
            unique[key] = item
    return [
        unique[key] for key in sorted(unique, key=lambda key: (key[0], key[1] or ""))
    ]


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


def yaml_entry(node: yaml.Node, *keys: str) -> yaml.Node:
    for key in keys:
        values = [value for name, value in node.value if name.value == key]
        if not values:
            raise ValueError(f"Missing YAML key {key!r}")
        if len(values) > 1:
            raise ValueError(f"Repeated YAML key {key!r}")
        node = values[0]
    return node


def yaml_record(sequence: yaml.Node, key: str, value: str) -> yaml.Node:
    for entry in sequence.value:
        if yaml_entry(entry, key).value == value:
            return entry
    raise ValueError(f"Missing YAML record with {key} = {value!r}")


def contains_identifier(text: str, identifier: str) -> bool:
    return re.search(rf"(?<![\w$]){re.escape(identifier)}(?![\w$])", text) is not None


def token_line(lines, path: str, identifier: str) -> int:
    for number, line in lines:
        if contains_identifier(line, identifier):
            return number
    raise ValueError(f"{path}: cannot find identifier {identifier!r}")


def scalar_token_line(
    oracle: Snapshot, path: str, node: yaml.ScalarNode, identifier: str
) -> int:
    start, end = node.start_mark, node.end_mark
    # Use the raw scalar's line numbers, excluding surrounding YAML syntax.
    lines = oracle.read(path)[start.index : end.index].splitlines()
    return token_line(enumerate(lines, start.line + 1), path, identifier)


def override_line(oracle: Snapshot, node: yaml.ScalarNode, identifier: str, path):
    """Return the source line of the override that assigns ``identifier``."""
    names = [(name, group) for name, group, _ in parse_constant_overrides(node.value)]
    start = node.start_mark.index
    raw = oracle.read(path)[start : node.end_mark.index]
    # Blank the block header or the quotes; offsets keep their source lines.
    if node.style in ("|", ">"):
        header, newline, body = raw.partition("\n")
        raw = " " * len(header) + newline + body
    elif node.style is not None:
        raw = f" {raw[1:-1]} "
    located = []
    offset = 0
    for entry in raw.split(","):
        if entry.strip():
            key = entry.partition("=")[0]
            name, _, group = " ".join(key.split()).partition("@")
            position = offset + len(key) - len(key.lstrip())
            line = node.start_mark.line + 1 + raw.count("\n", 0, position)
            located.append(((name.strip(), group.strip()), line))
        offset += len(entry) + 1
    if [key for key, _ in located] != names:
        raise ValueError(f"cannot locate the overrides in {node.value!r}")
    if len(set(names)) < len(names):
        raise ValueError(f"repeated override in {node.value!r}")
    lines = [line for (name, _), line in located if name == identifier]
    if not lines:
        raise ValueError(f"missing override {identifier!r}")
    return min(lines)


def assignments(statements):
    for statement in statements:
        match statement:
            case (
                ast.Assign(targets=[target], value=value)
                | ast.AnnAssign(target=target, value=value)
            ) if value is not None:
                yield target, value


def static_string(node, strings):
    match node:
        case ast.Constant(value=str() as value):
            return value
        case ast.Name(id=name):
            return strings.get(name)
        case ast.JoinedStr(values=parts):
            values = [static_string(part, strings) for part in parts]
            if all(value is not None for value in values):
                return "".join(values)
        case ast.FormattedValue(value=value, conversion=-1, format_spec=None):
            return static_string(value, strings)
    return None


def suite_strings(oracle: Snapshot, path: str) -> dict:
    statements = oracle.python_module(path).body
    strings = {}
    for target, value in assignments(statements):
        if isinstance(target, ast.Name):
            strings[target.id] = static_string(value, strings)
    for statement in statements:
        match statement:
            case ast.ImportFrom(module="be_worker", level=1, names=imports):
                for item in imports:
                    if item.name == "EUROMOD_TO_AXIOM_INPUT_BRIDGE":
                        worker = str(Path(path).with_name("be_worker.py"))
                        strings[item.asname or item.name] = suite_strings(
                            oracle, worker
                        ).get(item.name)
    return strings


def dictionary_items(node):
    if isinstance(node, ast.Dict):
        yield from zip(node.keys, node.values, strict=True)


def dictionary_entry(node, identifier, strings):
    for key, value in reversed(list(dictionary_items(node))):
        resolved_key = static_string(key, strings)
        if resolved_key == identifier:
            return key, value
        if resolved_key is None:
            # An unpacking or an unresolved key may overwrite an earlier entry.
            break
    return None


ABSENT = "absent"


def mentions(node, name) -> int:
    return sum(
        isinstance(child, ast.Name) and child.id == name for child in ast.walk(node)
    )


def rebinds(function, name) -> bool:
    """Whether a match, except, import, def or class in the function binds the name."""
    return any(
        name == value or (isinstance(value, list) and name in value)
        for node in ast.walk(function)
        if node is not function
        and isinstance(
            node,
            (ast.stmt, ast.pattern, ast.ExceptHandler, ast.alias),
        )
        for _, value in ast.iter_fields(node)
    )


def built_rows(node, constructor) -> list:
    """Return the constructor calls that are this row or these listed rows."""
    calls = node.elts if isinstance(node, ast.List) else [node]
    for call in calls:
        match call:
            case ast.Call(func=ast.Name(id=name)) if name == constructor:
                continue
        return []
    return calls


def returns_rows_as_built(module, constructor, strings) -> bool:
    """Whether every use of the constructor hands on its rows unchanged.

    A row may go straight into ``euromod_inputs``, or into a named list that the
    function only builds and returns.
    """
    accepted = 0
    for function in module.body:
        gathered, returned = Counter(), Counter()
        for node in ast.walk(function):
            match node:
                case ast.Dict():
                    entry = dictionary_entry(node, "euromod_inputs", strings)
                    accepted += len(built_rows(entry and entry[1], constructor))
                case (
                    ast.Assign(targets=[ast.Name(id=name)], value=value)
                    | ast.AnnAssign(target=ast.Name(id=name), value=value)
                    | ast.Expr(
                        value=ast.Call(
                            func=ast.Attribute(
                                value=ast.Name(id=name), attr="append" | "extend"
                            ),
                            args=[ast.GeneratorExp(elt=value) | value],
                            keywords=[],
                        )
                    )
                ):
                    rows = built_rows(value, constructor)
                    accepted += len(rows)
                    if rows:
                        gathered[name] += 1
                case ast.Return(value=ast.Name(id=name)):
                    returned[name] += 1
                case ast.Return(value=value):
                    accepted += len(built_rows(value, constructor))
        for name, uses in gathered.items():
            if not returned[name] or mentions(function, name) != uses + returned[name]:
                return False
    return 0 < accepted == mentions(module, constructor)


def sole_return(function):
    """Return the function's only return statement when it runs on every path."""
    match [node for node in ast.walk(function) if isinstance(node, ast.Return)]:
        case [statement] if statement in function.body:
            return statement
    return None


def submitted_states(function, name, update):
    """Follow one local mapping or list to the return statement that submits it.

    Return one state for each branch. ``None`` is a state that is not known.
    """
    submission = sole_return(function)
    if (
        submission is None
        or rebinds(function, name)
        # The return itself may change the object if it uses it twice.
        or mentions(submission, name) != 1
        # A nested function may change the object wherever it is called.
        or any(
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
            and node is not function
            and mentions(node, name)
            for node in ast.walk(function)
        )
    ):
        return {None}
    before = function.body[: function.body.index(submission)]
    return named_states(before, name, {None}, update)


def named_states(statements, name, states, update):
    for statement in statements:
        if isinstance(statement, ast.If) and not mentions(statement.test, name):
            branches = (statement.body, statement.orelse)
            if isinstance(statement.test, ast.Constant):
                branches = (
                    statement.body if statement.test.value else statement.orelse,
                )
            states = set().union(
                *(named_states(body, name, states, update) for body in branches)
            )
        elif mentions(statement, name):
            # Any use that `update` does not support may mutate or alias it.
            states = update(statement, states) or {None}
    return states


def bridge_entry(mapping, identifier, strings):
    """Return this key's entry, ABSENT, or ``None`` when a key is not known."""
    entry = dictionary_entry(mapping, identifier, strings)
    if entry is None and isinstance(mapping, ast.Dict):
        if all(static_string(key, strings) is not None for key in mapping.keys):
            return ABSENT
    return entry


def named_bridge_entries(function, mapping_name, identifier, strings):
    # Track the final assignment of this key for each branch of a named bridge.
    def update(statement, entries):
        for target, value in assignments([statement]):
            if mentions(value, mapping_name):
                return None
            match target:
                case ast.Name(id=name) if name == mapping_name:
                    return {bridge_entry(value, identifier, strings)}
                case ast.Subscript(value=ast.Name(id=name), slice=key) if (
                    name == mapping_name
                ):
                    resolved_key = static_string(key, strings)
                    if resolved_key == identifier:
                        return {(key, value)}
                    return entries if resolved_key is not None else None
        return None

    return submitted_states(function, mapping_name, update)


def named_input_lists(function, list_name, functions):
    # Track the final elements of a named input list for each branch.
    def update(statement, lists):
        match statement:
            case ast.Expr(
                value=ast.Call(
                    func=ast.Attribute(value=ast.Name(id=name), attr="append"),
                    args=[item],
                    keywords=[],
                )
            ) if name == list_name and not mentions(item, list_name):
                return {None if items is None else (*items, item) for items in lists}
        for target, value in assignments([statement]):
            if isinstance(target, ast.Name):
                match value:
                    case ast.List(elts=inputs) | ast.Tuple(elts=inputs):
                        return {tuple(inputs)}
                    case ast.Call() as call:
                        return {tuple(record_bridge_inputs(call, functions))}
        return None

    return submitted_states(function, list_name, update)


def returned_bridge_entries(function, identifier, strings):
    """Return the bridge entry of each branch, or nothing if one is unknown."""
    submission = sole_return(function)
    call = submission.value if submission else None
    if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name):
        return ()
    keyword = {"Case": "metadata", "_single_worker_case": "metadata_extra"}.get(
        call.func.id
    )
    if keyword is None:
        return ()
    metadata = next((arg.value for arg in call.keywords if arg.arg == keyword), None)
    bridge = dictionary_entry(metadata, "euromod_to_axiom_input_bridge", strings)
    if bridge is None:
        return ()
    _, mapping = bridge
    if isinstance(mapping, ast.Name):
        entries = named_bridge_entries(function, mapping.id, identifier, strings)
    else:
        entries = {bridge_entry(mapping, identifier, strings)}
    return () if None in entries else entries - {ABSENT}


def bridge_local_value(node, function):
    if isinstance(node, ast.Name):
        if rebinds(function, node.id):
            return None
        use = (node.lineno, node.col_offset)
        for statement in reversed(function.body):
            if (statement.lineno, statement.col_offset) > use:
                continue
            if (statement.end_lineno, statement.end_col_offset) <= use:
                for target, value in assignments([statement]):
                    if isinstance(target, ast.Name) and target.id == node.id:
                        return bridge_local_value(value, function)
            # An enclosing statement may also rebind the name before this use.
            if any(
                isinstance(child, ast.Name)
                and child.id == node.id
                and isinstance(child.ctx, (ast.Store, ast.Del))
                for child in ast.walk(statement)
            ):
                return None
    return node


def record_bridge_inputs(call, functions):
    if not isinstance(call.func, ast.Name) or call.keywords:
        return ()
    match functions.get(call.func.id):
        case ast.FunctionDef(
            args=ast.arguments(
                posonlyargs=[], args=[], vararg=ast.arg(arg=parameter), kwonlyargs=[]
            ),
            body=[ast.Return(value=value)],
        ):
            records = dictionary_entry(value, "records", {})
            if records is None:
                return ()
            match records[1]:
                case ast.ListComp(
                    elt=ast.Dict() as record,
                    generators=[
                        ast.comprehension(
                            target=ast.Name(id=name),
                            iter=ast.Name(id=source),
                            ifs=[],
                            is_async=0,
                        )
                    ],
                ) if source == parameter:
                    fields = {
                        static_string(key, {}): field
                        for key, field in dictionary_items(record)
                    }
                    target = fields.get("name")
                    if (
                        isinstance(target, ast.Name)
                        and target.id == name
                        and static_string(fields.get("entity"), {})
                        and static_string(fields.get("entity_id"), {})
                    ):
                        return call.args
    return ()


def bridge_input_lists(spec, function, strings, functions):
    """Return the input expressions of each branch, or nothing if one is unknown."""
    if isinstance(spec, ast.Dict):
        if any(static_string(key, {}) is None for key in spec.keys):
            # An unpacking or a key that is not a literal may hold the "inputs" the CLI prefers.
            return ()
        entry = dictionary_entry(spec, "inputs", {}) or dictionary_entry(
            spec, "input", {}
        )
        spec = entry[1] if entry else None
    if (
        isinstance(spec, ast.Name)
        and bridge_input_id(spec, function, strings, functions) is None
    ):
        # Statements before the return can change a named list.
        submission = sole_return(function)
        if submission is None or spec not in ast.walk(submission):
            return ()
        lists = named_input_lists(function, spec.id, functions)
        return () if None in lists else lists
    match spec:
        case ast.List(elts=inputs) | ast.Tuple(elts=inputs):
            return (inputs,)
        case ast.Call() as call:
            return (record_bridge_inputs(call, functions) or (call,),)
        case _:
            return ((spec,),)


def bridge_input_id(node, function, strings, functions):
    node = bridge_local_value(node, function)
    match node:
        case ast.Call(func=ast.Name(id=name), args=[argument], keywords=[]):
            match functions.get(name):
                case ast.FunctionDef(
                    args=ast.arguments(args=[ast.arg(arg=parameter)]),
                    body=[ast.Return(value=value)],
                ):
                    return static_string(
                        value, {**strings, parameter: static_string(argument, strings)}
                    )
    return static_string(node, strings)


def bridge_identifier_line(oracle: Snapshot, binding: Binding, function, functions):
    # Follow only the bridge passed to a case and its RuleSpec input references.
    # The supported Python expressions describe the suite mappings without
    # importing or executing code from an arbitrary checkout.
    strings = suite_strings(oracle, binding.source)
    destination = binding.bridge_destination
    if destination is None:
        module = binding.concept.partition("#")[0]
        destination = f"{module}#input.{binding.input_name}"
    entries = returned_bridge_entries(function, binding.identifier, strings)
    if entries and all(
        (lists := bridge_input_lists(spec, function, strings, functions))
        and all(
            destination
            in {bridge_input_id(node, function, strings, functions) for node in inputs}
            for inputs in lists
        )
        for _, spec in entries
    ):
        return min(key.lineno for key, _ in entries)
    raise ValueError(
        f"{binding.source}:{function.name}: cannot find bridge {binding.identifier!r} "
        f"to {destination}"
    )


def suite_evidence(oracle: Snapshot, binding: Binding) -> dict:
    path, identifier = binding.source, binding.identifier
    functions = oracle.functions(path)
    if binding.source_function is None:
        first_function = min(node.lineno for node in functions.values())
        comments = (
            (token.start[0], token.string)
            for token in tokenize.generate_tokens(StringIO(oracle.read(path)).readline)
            if token.type == tokenize.COMMENT and token.start[0] < first_function
        )
        number = token_line(comments, path, identifier)
        return {
            "identifier": f"{path}:{number}",
            "identifier_scope": "module_header_comment",
        }

    function = functions.get(binding.source_function)
    if function is None:
        raise ValueError(f"{path}: missing function {binding.source_function}")
    if binding.role == "parameter":
        if ast.get_docstring(function, clean=False) is None:
            raise ValueError(f"{path}: missing docstring in {function.name}")
        docstring = function.body[0]
        lines = oracle.read(path).splitlines()[
            docstring.lineno - 1 : docstring.end_lineno
        ]
        number = token_line(enumerate(lines, docstring.lineno), path, identifier)
        return {"identifier": f"{path}:{number}", "identifier_scope": "suite_docstring"}

    if binding.input_direction == SHARED_SCENARIO_INPUT:
        # The return submits one EUROMOD row or a list of rows. Each row must
        # hold the input itself, not in a mapping nested under another key.
        submission = sole_return(function)
        rows = submission.value if submission else None
        matches = [
            dictionary_entry(row, identifier, {})
            for row in (rows.elts if isinstance(rows, ast.List) else [rows])
        ]
        if (
            not matches
            or None in matches
            or not returns_rows_as_built(
                oracle.python_module(path), function.name, suite_strings(oracle, path)
            )
        ):
            raise ValueError(
                f"{path}:{function.name}: cannot find input {identifier!r}"
            )
        number = min(key.lineno for key, _ in matches)
    else:
        number = bridge_identifier_line(oracle, binding, function, functions)
    return {"identifier": f"{path}:{number}"}


# Use the ledger's observed fields to distinguish evidence from incidental mentions.
ISSUE_RECORDS = {
    "tprhm_be": "euromod-be-2025-cadastral-income-rounding",
    "tscer_be": "euromod-be-2025-employer-ssc-company-closing-fund-rates",
    "tinfe_be": "euromod-be-2025-pit-work-bonus-credit-uncapped-ab",
    "tscse_be": "euromod-be-2025-self-employed-main-rate",
}


def issue_evidence(oracle: Snapshot, binding: Binding) -> dict:
    identifier = binding.identifier
    if binding.policy not in ISSUE_RECORDS:
        number = token_line(
            enumerate(oracle.read(ISSUES).splitlines(), 1), ISSUES, identifier
        )
        return {"identifier": f"{ISSUES}:{number}", "identifier_scope": "ledger_file"}

    entries = yaml_entry(oracle.structure(ISSUES), "entries")
    record = yaml_record(entries, "id", ISSUE_RECORDS[binding.policy])
    if binding.policy == "tscer_be":
        parameters = yaml_entry(
            record, "statutory_evidence", "euromod_xml_observed_parameters"
        )
        for key, _ in parameters.value:
            if key.value == identifier:
                return {"identifier": f"{ISSUES}:{key.start_mark.line + 1}"}
        raise ValueError(f"{ISSUES}: missing parameter key {identifier!r}")
    if binding.policy == "tscse_be":
        observed = yaml_entry(record, "observed_with")
        function = yaml_entry(observed, "function")
        if function.value != binding.function:
            raise ValueError(f"{ISSUES}: missing function {binding.function!r}")
        constant = yaml_entry(observed, "euromod_constant")
        if constant.value.partition("=")[0].strip() != identifier:
            raise ValueError(f"{ISSUES}: missing constant {identifier!r}")
        return {
            "identifier": f"{ISSUES}:{constant.start_mark.line + 1}",
            "function": f"{ISSUES}:{function.start_mark.line + 1}",
        }
    field = {
        "tinfe_be": ("euromod_xml_observed_formula", "pit_credit_formula"),
        "tprhm_be": ("observed_with", "euromod_xml_observed_formula"),
    }[binding.policy]
    number = scalar_token_line(oracle, ISSUES, yaml_entry(record, *field), identifier)
    return {"identifier": f"{ISSUES}:{number}"}


def oracle_evidence(oracle: Snapshot, binding: Binding) -> dict:
    identifier = binding.identifier
    if identifier is None:
        return {}
    path = binding.source
    if path is None:
        target = yaml_entry(
            oracle.structure(MAPPINGS),
            "concepts",
            binding.concept,
            "targets",
            "euromod",
            "name",
        )
        if target.value != identifier:
            raise ValueError(
                f"{MAPPINGS}: expected {identifier!r} in {binding.concept}"
            )
        return {"identifier": f"{MAPPINGS}:{target.start_mark.line + 1}"}
    if path.endswith(".py"):
        return suite_evidence(oracle, binding)
    if path == ISSUES:
        return issue_evidence(oracle, binding)
    if path == STUDY_COMPARISON:
        overrides = yaml_entry(
            oracle.structure(path), "runner", "parameters", "euromod_constant_overrides"
        )
        try:
            number = override_line(oracle, overrides, identifier, path)
        except ValueError as error:
            raise ValueError(f"{path}: {error}") from error
        return {"identifier": f"{path}:{number}"}
    if path == UNIVERSE:
        policies = yaml_entry(oracle.structure(path), "policies")
        policy = yaml_record(policies, "oracle_policy_name", binding.policy)
        note = yaml_entry(policy, "note")
        number = scalar_token_line(oracle, path, note, identifier)
        return {"identifier": f"{path}:{number}", "identifier_scope": "policy_note"}
    raise ValueError(f"Unsupported EUROMOD evidence source: {path}")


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
    if binding.input_direction is not None:
        row["input_direction"] = binding.input_direction
    if binding.concept is None:
        yield {
            **row,
            "status": "unbound",
            "kind": "no_rulespec_counterpart",
            "reason": binding.reason or MISSING_PARAMETERS,
        }
        return

    path, name, rule = get_rule(rulespec, binding.concept)
    rule_node = yaml_record(yaml_entry(rulespec.structure(path), "rules"), "name", name)
    line = yaml_entry(rule_node, "name").start_mark.line + 1
    row["evidence"]["rulespec_be"] = f"{path}:{line}"
    versions = list(version_rows(rule))
    overlap = [
        version
        for version in versions
        if version[2] <= END and (version[3] or date.max) >= START
    ]
    # Preserve the evidenced association even if the pinned rule has drifted
    # outside the model year, and surface the date mismatch explicitly.
    selected = overlap or [next((v for v in versions if v[2] > END), versions[-1])]
    for index, version, start, end in selected:
        on = max(start, START) if overlap else start
        value = None
        if binding.input_name and not contains_identifier(
            str(version["formula"]), binding.input_name
        ):
            raise ValueError(
                f"{path}:{line}: {name} does not read {binding.input_name}"
            )
        if binding.role == "parameter" and not binding.input_name:
            rules = {entry["name"]: entry for entry in rulespec.yaml(path)["rules"]}
            decimal = parameter_value(rule, rules, start, end)
            value = (
                int(decimal)
                if decimal == decimal.to_integral_value()
                else float(decimal)
            )
        axiom = {
            "module": path,
            "rule_id": name,
            "effective_from": start.isoformat(),
            "effective_to": end.isoformat() if end is not None else None,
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
        kind = {
            "output": "comparison_output",
            "input": "supplied_input",
            "parameter": "supplied_rate" if binding.input_name else "fixed_parameter",
        }[binding.role]
        yield {**row, "axiom": axiom, "status": status, "kind": kind, "reason": reason}


def build(oracle_root: Path, rulespec_root: Path) -> dict:
    oracle, rulespec = Snapshot(oracle_root), Snapshot(rulespec_root)
    manifest = oracle.yaml(UNIVERSE)
    policy_nodes = yaml_entry(oracle.structure(UNIVERSE), "policies")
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
        # Record a policy-level evidence gap when there is no such placeholder.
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
        policy_node = yaml_record(policy_nodes, "id", policy["id"])
        id_line = yaml_entry(policy_node, "id").start_mark.line + 1
        headers.append(
            {
                "id": policy["id"],
                "policy": code,
                "oracle_switch": policy["oracle_switch"],
                "suite": policy.get("suite"),
                "evidence": f"{UNIVERSE}:{id_line}",
                "rows": sorted(rows, key=row_order),
            }
        )
    return {
        "schema": "axiom_oracles.euromod_be_parameter_map.v1",
        "oracle": identity,
        "rulespec_be_commit": rulespec.commit,
        "status_definitions": {
            "bound": "Committed evidence establishes the comparison association.",
            "candidate": "An identified hypothesis awaits evidence about the live function or its scope.",
            "unbound": "A committed identifier or evidence for an in-scope counterpart is missing.",
        },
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
