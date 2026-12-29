#!/usr/bin/env python3
"""Run an oracle comparison declared in comparisons/<name>.yaml.

The registry decouples "which comparisons exist" (YAML) from "how to run
them" (runner functions below). Adding a new comparison is a YAML edit;
adding a new runner type is a function here plus a README update.
"""

from __future__ import annotations

import argparse
import csv
import fcntl
import fnmatch
import hashlib
import importlib.util
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

try:
    import yaml
except ImportError:
    sys.stderr.write(
        "PyYAML is required. Install with `uv pip install pyyaml` or "
        "run from the repo's .venv.\n"
    )
    sys.exit(2)

REPO_ROOT = Path(__file__).resolve().parent.parent
COMPARISONS_DIR = REPO_ROOT / "comparisons"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "reports"
DASHBOARD_DATA_DIR = REPO_ROOT / "dashboard" / "public" / "data"

# The outer script runs under the host python interpreter (not the uv
# subprocess that runs the actual comparison), so make sure the editable
# package layout is importable for in-process helpers like the coverage
# analyzer. Without this, `from axiom_oracles.coverage import ...`
# silently fails and the coverage warnings get dropped.
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from axiom_oracles import pinned_artifacts  # noqa: E402
from axiom_oracles.core.case import Concepts, canonical_concept_id  # noqa: E402
from axiom_oracles.provenance import (  # noqa: E402
    _git_env,
    _git_sha,
    _git_toplevel,
    _repository_mismatch,
    repository_relative_paths,
)

# ---------------------------------------------------------------------------
# tax-ecps-compare → v2 dashboard schema adapter
# ---------------------------------------------------------------------------
#
# The axiom-encode `tax-ecps-compare` harness emits a flat shape
# (`output_summary` + `mismatches` by entity_id) that the dashboard
# (`axiom.comparison_report.v2`) doesn't speak natively. The mapping below
# pins each FIIT surface to a concept id the dashboard already understands.
#
# Surfaces without a real concept (payroll, capital-gain) are hung off the
# FIIT liability parent so data.js auto-allows them. Long-term, these belong
# in axiom_oracles/config/concept_mappings.yaml so sync_programs.py picks them
# up legitimately — tracked as a follow-up.
FIIT_SURFACE_CONCEPTS: dict[str, dict] = {
    "ctc": {
        "concept": "us:tax/federal-income-tax#ctc",
        "description": "Child Tax Credit value",
        "parent": "us:tax/federal-income-tax#liability",
        "category": "tax",
        "tolerance": 5,
    },
    "standard-deduction": {
        "concept": "us:tax/federal-income-tax#standard_deduction",
        "description": "Federal standard deduction",
        "parent": "us:tax/federal-income-tax#liability",
        "category": "tax",
        "tolerance": 5,
    },
    "eitc": {
        "concept": "us:tax/federal-income-tax#eitc",
        "description": "Earned Income Tax Credit",
        "parent": "us:tax/federal-income-tax#liability",
        "category": "tax",
        "tolerance": 5,
    },
    "capital-gain-definitions": {
        "concept": "us:tax/federal-income-tax#capital_gain",
        "description": "Capital gain definitions",
        "parent": "us:tax/federal-income-tax#liability",
        "category": "tax",
        "tolerance": 5,
    },
    "tax-before-credits": {
        "concept": "us:tax/federal-income-tax#tax_before_credits",
        "description": "Federal tax before credits",
        "parent": "us:tax/federal-income-tax#liability",
        "category": "tax",
        "tolerance": 5,
    },
    "income-tax": {
        "concept": "us:tax/federal-income-tax#income_tax",
        "description": "Federal income tax and refundable credits",
        "parent": "us:tax/federal-income-tax#liability",
        "category": "tax",
        "tolerance": 5,
    },
    "nonrefundable-credits": {
        "concept": "us:tax/federal-income-tax#nonrefundable_credits",
        "description": "Federal capped nonrefundable credits",
        "parent": "us:tax/federal-income-tax#liability",
        "category": "tax",
        "tolerance": 5,
    },
    "cdcc": {
        "concept": "us:tax/federal-income-tax#cdcc",
        "description": "Child and Dependent Care Credit",
        "parent": "us:tax/federal-income-tax#liability",
        "category": "tax",
        "tolerance": 5,
    },
    "aotc": {
        "concept": "us:tax/federal-income-tax#aotc",
        "description": "American Opportunity Credit",
        "parent": "us:tax/federal-income-tax#liability",
        "category": "tax",
        "tolerance": 5,
    },
    "employee-oasdi": {
        "concept": "us:tax/payroll#employee_oasdi",
        "description": "Employee OASDI (Social Security)",
        "parent": "us:tax/federal-income-tax#liability",
        "category": "tax",
        "tolerance": 5,
    },
    "employer-oasdi": {
        "concept": "us:tax/payroll#employer_oasdi",
        "description": "Employer OASDI (Social Security)",
        "parent": "us:tax/federal-income-tax#liability",
        "category": "tax",
        "tolerance": 5,
    },
    "employee-medicare": {
        "concept": "us:tax/payroll#employee_medicare",
        "description": "Employee Medicare",
        "parent": "us:tax/federal-income-tax#liability",
        "category": "tax",
        "tolerance": 5,
    },
    "employer-medicare": {
        "concept": "us:tax/payroll#employer_medicare",
        "description": "Employer Medicare",
        "parent": "us:tax/federal-income-tax#liability",
        "category": "tax",
        "tolerance": 5,
    },
}

UK_UNIVERSAL_CREDIT_PARENT = "uk:benefits/universal-credit#amount"
UK_TAX_BENEFITS_PARENT = "uk:tax-benefits/efrs#amount"

UK_UNIVERSAL_CREDIT_OUTPUT_CONCEPTS: dict[str, dict] = {
    "standard_allowance_single_under_25": {
        "concept": "uk:regulations/uksi/2013/376/36#standard_allowance_single_under_25",
        "description": "Universal Credit standard allowance, single under 25",
    },
    "standard_allowance_single_25_or_over": {
        "concept": "uk:regulations/uksi/2013/376/36#standard_allowance_single_25_or_over",
        "description": "Universal Credit standard allowance, single 25 or over",
    },
    "standard_allowance_joint_both_under_25": {
        "concept": "uk:regulations/uksi/2013/376/36#standard_allowance_joint_both_under_25",
        "description": "Universal Credit standard allowance, joint both under 25",
    },
    "standard_allowance_joint_either_25_or_over": {
        "concept": "uk:regulations/uksi/2013/376/36#standard_allowance_joint_either_25_or_over",
        "description": "Universal Credit standard allowance, joint either 25 or over",
    },
    "child_element_first_child_or_qualifying_young_person": {
        "concept": "uk:regulations/uksi/2013/376/36#child_element_first_child_or_qualifying_young_person",
        "description": "Universal Credit child element, first child",
    },
    "child_element_second_and_each_subsequent_child_or_qualifying_young_person": {
        "concept": "uk:regulations/uksi/2013/376/36#child_element_second_and_each_subsequent_child_or_qualifying_young_person",
        "description": "Universal Credit child element, second and subsequent child",
    },
    "disabled_child_additional_amount_lower_rate": {
        "concept": "uk:regulations/uksi/2013/376/36#disabled_child_additional_amount_lower_rate",
        "description": "Universal Credit disabled child addition, lower rate",
    },
    "disabled_child_additional_amount_higher_rate": {
        "concept": "uk:regulations/uksi/2013/376/36#disabled_child_additional_amount_higher_rate",
        "description": "Universal Credit disabled child addition, higher rate",
    },
    "lcwra_element_standard_lcwra_claimant": {
        "concept": "uk:regulations/uksi/2013/376/36#lcwra_element_standard_lcwra_claimant",
        "description": "Universal Credit LCWRA element",
    },
    "lcwra_element_pre_2026_severe_conditions_or_terminally_ill_claimant": {
        "concept": "uk:regulations/uksi/2013/376/36#lcwra_element_pre_2026_severe_conditions_or_terminally_ill_claimant",
        "description": "Universal Credit LCWRA pre-2026 higher amount",
    },
    "carer_element": {
        "concept": "uk:regulations/uksi/2013/376/36#carer_element",
        "description": "Universal Credit carer element",
    },
    "childcare_costs_element_maximum_one_child": {
        "concept": "uk:regulations/uksi/2013/376/36#childcare_costs_element_maximum_one_child",
        "description": "Universal Credit childcare costs cap, one child",
    },
    "childcare_costs_element_maximum_two_or_more_children": {
        "concept": "uk:regulations/uksi/2013/376/36#childcare_costs_element_maximum_two_or_more_children",
        "description": "Universal Credit childcare costs cap, two or more children",
    },
    "section_11_amount_for_accommodation_payments": {
        "concept": "uk:statutes/ukpga/2012/5/11#section_11_amount_for_accommodation_payments",
        "description": "Universal Credit housing costs amount",
    },
    "universal_credit_maximum_amount": {
        "concept": "uk:statutes/ukpga/2012/5/8#universal_credit_maximum_amount",
        "description": "Universal Credit maximum amount",
    },
    "universal_credit_amounts_to_be_deducted": {
        "concept": "uk:statutes/ukpga/2012/5/8#universal_credit_amounts_to_be_deducted",
        "description": "Universal Credit total deductions",
    },
    "universal_credit_award_amount": {
        "concept": "uk:statutes/ukpga/2012/5/8#universal_credit_award_amount",
        "description": "Universal Credit final award amount",
    },
    "applicable_work_allowance_amount": {
        "concept": "uk:regulations/uksi/2013/376/22#applicable_work_allowance_amount",
        "description": "Universal Credit work allowance",
    },
    "earned_income_amount_subject_to_taper": {
        "concept": "uk:regulations/uksi/2013/376/22#earned_income_amount_subject_to_taper",
        "description": "Universal Credit earned income subject to taper",
    },
    "unearned_income_for_deduction": {
        "concept": "uk:regulations/uksi/2013/376/22#unearned_income_for_deduction",
        "description": "Universal Credit unearned income deduction",
    },
    "universal_credit_award_deduction_from_maximum_amount": {
        "concept": "uk:regulations/uksi/2013/376/22#universal_credit_award_deduction_from_maximum_amount",
        "description": "Universal Credit deduction from maximum amount",
    },
    "claimant_capital_for_prescribed_capital_limit": {
        "concept": "uk:regulations/uksi/2013/376/18#claimant_capital_for_prescribed_capital_limit",
        "description": "Universal Credit assessable capital",
    },
    "capital_tariff_monthly_income": {
        "concept": "uk:regulations/uksi/2013/376/72#capital_tariff_monthly_income",
        "description": "Universal Credit capital tariff monthly income",
    },
    "work_condition_met_for_assessment_period": {
        "concept": "uk:regulations/uksi/2013/376/32#work_condition_met_for_assessment_period",
        "description": "Universal Credit childcare work condition",
    },
    "childcare_costs_element_amount": {
        "concept": "uk:regulations/uksi/2013/376/34#childcare_costs_element_amount",
        "description": "Universal Credit childcare costs element",
    },
}

UK_EFRS_OUTPUT_CONCEPTS: dict[tuple[str, str], dict] = {
    ("national-insurance-class-1", "main_primary_class_1_contribution"): {
        "concept": "uk:statutes/ukpga/1992/4/8#main_primary_class_1_contribution",
        "description": "UK National Insurance main primary Class 1 contribution",
    },
    ("national-insurance-class-1", "additional_primary_class_1_contribution"): {
        "concept": "uk:statutes/ukpga/1992/4/8#additional_primary_class_1_contribution",
        "description": "UK National Insurance additional primary Class 1 contribution",
    },
    ("national-insurance-class-1", "primary_class_1_contribution"): {
        "concept": "uk:statutes/ukpga/1992/4/8#primary_class_1_contribution",
        "description": "UK National Insurance primary Class 1 contribution",
    },
    ("national-insurance-class-1", "employee_national_insurance"): {
        "concept": "uk:contributions/national-insurance#employee_national_insurance",
        "description": "UK employee National Insurance",
    },
    ("national-insurance-class-4", "main_class_4_contribution"): {
        "concept": "uk:statutes/ukpga/1992/4/15#main_class_4_contribution",
        "description": "UK National Insurance main Class 4 contribution",
    },
    ("national-insurance-class-4-final", "class_4_annual_maximum"): {
        "concept": "uk:regulations/uksi/2001/1004/100#class_4_annual_maximum",
        "description": "UK National Insurance Class 4 annual maximum",
    },
    (
        "national-insurance-class-4-final",
        "class_4_contribution_after_annual_maximum",
    ): {
        "concept": "uk:regulations/uksi/2001/1004/100#class_4_contribution_after_annual_maximum",
        "description": "UK National Insurance Class 4 after annual maximum",
    },
    ("national-insurance-final", "national_insurance_contribution"): {
        "concept": "uk:statutes/ukpga/1992/4/1#national_insurance_contribution",
        "description": "UK National Insurance contribution",
    },
    ("personal-allowance", "personal_allowance"): {
        "concept": "uk:statutes/ukpga/2007/3/35#personal_allowance",
        "description": "UK personal allowance",
    },
    ("income-tax-income-base", "total_income"): {
        "concept": "uk:statutes/ukpga/2007/3/23#total_income",
        "description": "UK income tax total income",
    },
    ("income-tax-income-base", "net_income"): {
        "concept": "uk:statutes/ukpga/2007/3/23#net_income",
        "description": "UK income tax net income",
    },
    ("income-tax-income-base", "income_tax_liability"): {
        "concept": "uk:statutes/ukpga/2007/3/23#income_tax_liability",
        "description": "UK income tax liability",
    },
    ("income-tax-section-10-earned-income", "income_charged_at_basic_rate"): {
        "concept": "uk:statutes/ukpga/2007/3/10#income_charged_at_basic_rate",
        "description": "UK earned income charged at basic rate",
    },
    ("income-tax-section-10-earned-income", "income_charged_at_higher_rate"): {
        "concept": "uk:statutes/ukpga/2007/3/10#income_charged_at_higher_rate",
        "description": "UK earned income charged at higher rate",
    },
    (
        "income-tax-section-10-earned-income",
        "income_charged_at_additional_rate",
    ): {
        "concept": "uk:statutes/ukpga/2007/3/10#income_charged_at_additional_rate",
        "description": "UK earned income charged at additional rate",
    },
    ("income-tax-section-10-earned-income", "tax_on_income_charged_at_basic_rate"): {
        "concept": "uk:statutes/ukpga/2007/3/10#tax_on_income_charged_at_basic_rate",
        "description": "UK tax on basic-rate earned income",
    },
    ("income-tax-section-10-earned-income", "tax_on_income_charged_at_higher_rate"): {
        "concept": "uk:statutes/ukpga/2007/3/10#tax_on_income_charged_at_higher_rate",
        "description": "UK tax on higher-rate earned income",
    },
    (
        "income-tax-section-10-earned-income",
        "tax_on_income_charged_at_additional_rate",
    ): {
        "concept": "uk:statutes/ukpga/2007/3/10#tax_on_income_charged_at_additional_rate",
        "description": "UK tax on additional-rate earned income",
    },
    ("income-tax-section-10-earned-income", "income_tax_on_section_10_income"): {
        "concept": "uk:statutes/ukpga/2007/3/10#income_tax_on_section_10_income",
        "description": "UK tax on section 10 earned income",
    },
    (
        "income-tax-section-11d-savings-income",
        "savings_income_charged_at_savings_basic_rate",
    ): {
        "concept": "uk:statutes/ukpga/2007/3/11D#savings_income_charged_at_savings_basic_rate",
        "description": "UK savings income charged at savings basic rate",
    },
    (
        "income-tax-section-11d-savings-income",
        "savings_income_charged_at_savings_higher_rate",
    ): {
        "concept": "uk:statutes/ukpga/2007/3/11D#savings_income_charged_at_savings_higher_rate",
        "description": "UK savings income charged at savings higher rate",
    },
    (
        "income-tax-section-11d-savings-income",
        "savings_income_charged_at_savings_additional_rate",
    ): {
        "concept": "uk:statutes/ukpga/2007/3/11D#savings_income_charged_at_savings_additional_rate",
        "description": "UK savings income charged at savings additional rate",
    },
    (
        "income-tax-section-11d-savings-income",
        "savings_income_charged_under_section_11d",
    ): {
        "concept": "uk:statutes/ukpga/2007/3/11D#savings_income_charged_under_section_11d",
        "description": "UK savings income charged under section 11D",
    },
    (
        "income-tax-section-11d-savings-income",
        "income_tax_on_section_11d_savings_income",
    ): {
        "concept": "uk:statutes/ukpga/2007/3/11D#income_tax_on_section_11d_savings_income",
        "description": "UK tax on section 11D savings income",
    },
    (
        "income-tax-section-13-dividend-income",
        "dividend_income_charged_under_section_13",
    ): {
        "concept": "uk:statutes/ukpga/2007/3/13#dividend_income_charged_under_section_13",
        "description": "UK dividend income charged under section 13",
    },
    (
        "income-tax-section-13-dividend-income",
        "income_tax_on_section_13_dividend_income",
    ): {
        "concept": "uk:statutes/ukpga/2007/3/13#income_tax_on_section_13_dividend_income",
        "description": "UK tax on section 13 dividend income",
    },
    ("child-benefit", "child_benefit_weekly_rate"): {
        "concept": "uk:regulations/uksi/2006/965/2#child_benefit_weekly_rate",
        "description": "UK Child Benefit weekly rate",
    },
    ("benefit-cap-relevant-amount", "benefit_cap_relevant_amount"): {
        "concept": "uk:regulations/uksi/2013/376/80A#benefit_cap_relevant_amount",
        "description": "UK benefit cap relevant amount",
    },
    ("state-pension-credit-qualifying-age", "qualifying_age"): {
        "concept": "uk:statutes/ukpga/2002/16/1#qualifying_age",
        "description": "UK State Pension Credit qualifying age",
    },
    (
        "state-pension-credit-qualifying-age",
        "claimant_has_attained_qualifying_age",
    ): {
        "concept": "uk:statutes/ukpga/2002/16/1#claimant_has_attained_qualifying_age",
        "description": "UK State Pension Credit qualifying-age status",
    },
    ("state-pension-credit-guarantee-credit", "appropriate_minimum_guarantee"): {
        "concept": "uk:statutes/ukpga/2002/16/2#appropriate_minimum_guarantee",
        "description": "UK Pension Credit appropriate minimum guarantee",
    },
    ("state-pension-credit-guarantee-credit", "guarantee_credit"): {
        "concept": "uk:statutes/ukpga/2002/16/2#guarantee_credit",
        "description": "UK Pension Credit guarantee credit",
    },
    ("state-pension-credit-savings-credit", "savings_credit"): {
        "concept": "uk:statutes/ukpga/2002/16/3#savings_credit",
        "description": "UK Pension Credit savings credit",
    },
    ("pension-credit", "standard_minimum_guarantee"): {
        "concept": "uk:regulations/uksi/2002/1792/6#standard_minimum_guarantee",
        "description": "UK Pension Credit standard minimum guarantee",
    },
    ("pension-credit", "severe_disability_additional_amount"): {
        "concept": "uk:regulations/uksi/2002/1792/6#severe_disability_additional_amount",
        "description": "UK Pension Credit severe disability addition",
    },
    ("pension-credit", "carer_additional_amount"): {
        "concept": "uk:regulations/uksi/2002/1792/6#carer_additional_amount",
        "description": "UK Pension Credit carer addition",
    },
    ("pension-credit-child-addition", "additional_amount_applicable"): {
        "concept": "uk:regulations/uksi/2002/1792/6#additional_amount_applicable",
        "description": "UK Pension Credit child additional amount",
    },
    ("pension-credit-deemed-income", "capital_deemed_weekly_income"): {
        "concept": "uk:regulations/uksi/2002/1792/schedule/IIA#capital_deemed_weekly_income",
        "description": "UK Pension Credit capital deemed weekly income",
    },
    ("esa-income-tariff-income", "capital_tariff_weekly_income"): {
        "concept": "uk:regulations/uksi/2008/794/118#capital_tariff_weekly_income",
        "description": "UK ESA income capital tariff weekly income",
    },
    ("jsa-income-tariff-income", "capital_tariff_weekly_income"): {
        "concept": "uk:regulations/uksi/1996/207/116#capital_tariff_weekly_income",
        "description": "UK JSA income capital tariff weekly income",
    },
    ("income-support-tariff-income", "capital_tariff_weekly_income"): {
        "concept": "uk:regulations/uksi/1987/1967/53#capital_tariff_weekly_income",
        "description": "UK Income Support capital tariff weekly income",
    },
    ("housing-benefit-working-age-tariff-income", "capital_tariff_weekly_income"): {
        "concept": "uk:regulations/uksi/2006/213/52#capital_tariff_weekly_income",
        "description": "UK Housing Benefit working-age capital tariff weekly income",
    },
    ("housing-benefit-pension-age-tariff-income", "capital_tariff_weekly_income"): {
        "concept": "uk:regulations/uksi/2006/214/29#capital_tariff_weekly_income",
        "description": "UK Housing Benefit pension-age capital tariff weekly income",
    },
    ("student-loan-repayment", "student_loan_repayment"): {
        "concept": "uk:policies/govuk/student-loan-repayments#student_loan_repayment",
        "description": "UK student loan repayment",
    },
    ("carers-allowance-final", "carers_allowance_annual_amount"): {
        "concept": "uk:policies/govuk/carers-allowance#carers_allowance_annual_amount",
        "description": "UK Carer's Allowance annual amount",
    },
    ("carer-support-payment-final", "carer_support_payment_annual_amount"): {
        "concept": "uk:policies/govuk/carer-support-payment#carer_support_payment_annual_amount",
        "description": "UK Carer Support Payment annual amount",
    },
    ("scottish-child-payment-final", "scottish_child_payment_annual_amount"): {
        "concept": "uk:policies/govuk/scottish-child-payment#scottish_child_payment_annual_amount",
        "description": "UK Scottish Child Payment annual amount",
    },
    (
        "disability-living-allowance-final",
        "disability_living_allowance_self_care_weekly_amount",
    ): {
        "concept": "uk:policies/govuk/disability-living-allowance#dla_care_component_weekly_amount",
        "description": "UK child DLA care component weekly amount",
    },
    (
        "disability-living-allowance-final",
        "disability_living_allowance_mobility_weekly_amount",
    ): {
        "concept": "uk:policies/govuk/disability-living-allowance#dla_mobility_component_weekly_amount",
        "description": "UK child DLA mobility component weekly amount",
    },
    (
        "disability-living-allowance-final",
        "disability_living_allowance_annual_amount",
    ): {
        "concept": "uk:policies/govuk/disability-living-allowance#disability_living_allowance_annual_amount",
        "description": "UK child DLA annual amount",
    },
}


def main() -> int:
    from scripts.efrs_publication import EFRS_POPULATIONS, LICENSED_EFRS_SUITES

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "name",
        nargs="?",
        help="Comparison name (comparisons/<name>.yaml)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="Directory for the JSON report (default: reports/)",
    )
    parser.add_argument(
        "--summary",
        action="store_true",
        help="Print headline numbers after the run",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="List available comparisons and exit",
    )
    parser.add_argument(
        "--sample-size",
        type=int,
        default=None,
        help="Override the comparison's sample_size for this run only",
    )
    parser.add_argument(
        "--sanity",
        action="store_true",
        help=(
            "Run the comparison's hand-built sanity fixtures "
            "(<name>.fixtures.yaml) instead of the population-scale "
            "comparison. Non-zero exit if any fixture fails."
        ),
    )
    parser.add_argument(
        "--require-live",
        action="store_true",
        help=(
            "Fail instead of re-emitting the committed report when a "
            "skip-capable runner (snap-qc, euromod, gettsim, us-tariff, the "
            "UK grids) cannot execute on this host. run_comparison.py then "
            "publishes no report and no dashboard copy (a generator that "
            "writes its own files before failing is not rolled back). For "
            "CI lanes that provision the runner's dependencies and must "
            "prove a real run."
        ),
    )
    parser.add_argument(
        "--from-report",
        type=Path,
        default=None,
        help=(
            "Republish an earlier real run of this comparison from its "
            "stamped reports/ JSON instead of executing the runner: re-adapt "
            "it, merge the current dispositions/<suite>.yaml and rebind the "
            "dashboard copy. For manual suites whose dispositions change "
            "after a long population run."
        ),
    )
    args = parser.parse_args()

    if args.list:
        for path in sorted(COMPARISONS_DIR.glob("*.yaml")):
            if path.name.endswith(".fixtures.yaml"):
                continue
            config = yaml.safe_load(path.read_text())
            kind = config.get("kind") if isinstance(config, dict) else None
            if kind == "parameter-suite-list":
                # A declarative suite list consumed by
                # run_parameter_comparisons.py, not a runner-registry entry.
                # It self-declares `kind`, so this is an explicit branch rather
                # than the old "no `name:` key" heuristic (the #73 --list fix).
                suites = config.get("suites") or []
                print(f"{path.stem:24s}  ({len(suites)} parameter suites)")
                continue
            if "name" not in config:
                # Defensive: any other file without a runner name is listed by
                # filename rather than crashing --list.
                print(f"{path.stem:24s}  (non-registry config)")
                continue
            if config["name"] != path.stem:
                raise SystemExit(
                    f"comparison config {path.name!r} declares name "
                    f"{config['name']!r}; expected {path.stem!r} to match its "
                    "registry selector"
                )
            print(f"{config['name']:24s}  {config.get('title', '')}")
        return 0

    if not args.name:
        parser.error("name is required (or pass --list)")

    if args.sanity:
        return _run_sanity(args.name)

    config = _load_comparison(args.name)
    runner = config.get("runner") or {}
    runner_type = runner.get("type")
    params = runner.get("parameters") or {}
    licensed_efrs = (
        args.name in LICENSED_EFRS_SUITES
        or runner_type == "axiom-encode-uk-efrs-compare"
        or params.get("dataset") in EFRS_POPULATIONS
        or params.get("population") in EFRS_POPULATIONS
    )
    if licensed_efrs and (
        (config.get("dashboard") or {}).get("filename")
        or (config.get("artifacts") or {}).get("canonical_record")
    ):
        raise SystemExit(f"{args.name}: public reports are disabled for licensed eFRS")
    if args.from_report is not None:
        return _republish_from_report(config, args.from_report, summary=args.summary)
    _verify_declared_pins(config)
    if args.sample_size is not None:
        runner["parameters"]["sample_size"] = args.sample_size
    runner_fn = RUNNERS.get(runner_type)
    if runner_fn is None:
        raise SystemExit(
            f"unknown runner type {runner_type!r}; available: {sorted(RUNNERS)}"
        )

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    basename = config["artifacts"]["report_basename"]
    sample = config["runner"]["parameters"].get("sample_size", "all")
    output = args.output_dir / f"{basename}-{sample}-{today}.json"
    if licensed_efrs and output.parent.resolve() != REPO_ROOT.resolve() / "reports":
        raise SystemExit(f"{args.name}: licensed eFRS reports must stay under reports/")
    output.parent.mkdir(parents=True, exist_ok=True)
    # Run-private staging file in the SAME directory (same filesystem, so the
    # final publish is an atomic rename): the report stays private through
    # provenance stamping and dashboard adaptation, so a concurrent run can
    # no longer replace the report between write and stamp and get the other
    # run's identity stamped onto its payload; the published path only ever
    # holds a fully stamped report. The staging file is created EXCLUSIVELY
    # under a randomized name (a PID-derived name is predictable: same-PID
    # containers sharing the directory collide, and a pre-created symlink at
    # a predictable path would be followed by the runner's write) and is
    # re-verified as this user's regular file immediately before publication
    # (#448 review rounds 3 and 4).
    staging_fd, staging_name = tempfile.mkstemp(
        dir=output.parent, prefix=f".{output.name}.run-", suffix=".tmp"
    )
    os.close(staging_fd)
    staging = Path(staging_name)
    receipt_output = staging.with_name(staging.name + ".engine.json")

    print(f"Running {config['name']}: {config.get('title', config['name'])}")
    try:
        # Some generator bridges retain values but discard EngineResult.raw.
        # Collect their actual executions through a private journal inherited
        # by subprocesses, rather than infer identity from a configured repo.
        from axiom_oracles.engine_identity import ENGINE_RECEIPT_OUTPUT_ENV

        previous_receipt_output = os.environ.get(ENGINE_RECEIPT_OUTPUT_ENV)
        os.environ[ENGINE_RECEIPT_OUTPUT_ENV] = str(receipt_output.resolve())
        try:
            runner_fn(config["runner"], staging)
        finally:
            if previous_receipt_output is None:
                os.environ.pop(ENGINE_RECEIPT_OUTPUT_ENV, None)
            else:
                os.environ[ENGINE_RECEIPT_OUTPUT_ENV] = previous_receipt_output
        if receipt_output.exists() and not config["runner"].get("_reemitted_report"):
            executed = json.loads(receipt_output.read_text())
            selected = config["runner"].get("_engine_receipt") or {}
            for field in ("commit", "binary_sha256"):
                if selected.get(field) is not None and selected[field] != executed.get(field):
                    raise SystemExit(f"Executed Axiom engine {field} differs from selected receipt")
            config["runner"]["_engine_receipt"] = executed
        if args.require_live and config["runner"].get("_reemitted_report"):
            # The runner already printed why it could not execute. Refuse
            # before provenance stamping or publication, so this script
            # writes neither reports/ nor the dashboard copy (the finally
            # drops staging).
            raise SystemExit(
                f"{config['name']}: --require-live: the runner re-emitted the "
                "committed report instead of executing on this host (skip "
                "reason above); the staged report was not published"
            )
        if not staging.exists() or staging.stat().st_size == 0:
            raise SystemExit(f"{config['name']}: the run wrote no output file")
        canonical_record = _canonical_record_path(config)
        producer_native_canonical = (
            staging.read_bytes()
            if canonical_record is not None
            and runner_type == "de-axiom-oracle-compare"
            else None
        )

        # Provenance (O2): stamp what produced this report — rulespec repos +
        # SHAs, engine identity, oracle identity, dataset identity, run kind —
        # onto both the reports/ JSON and the dashboard copy, so a checked-in
        # report records exactly what it ran against and the affected-rerun
        # map can diff its SHAs.
        provenance = _build_run_provenance(config, runner_type, staging)
        _guard_unclean_rulespec_trees(config["name"], provenance)
        engine_root = None
        if config["runner"].get("_repository_relative_paths"):
            engine_root = config["runner"]["parameters"].get("axiom_rules_repo")
        provenance = repository_relative_paths(provenance, engine_root=engine_root)
        compared_engines = {
            str(config["runner"]["parameters"].get("left", "")),
            str(config["runner"]["parameters"].get("right", "")),
        }
        _stamp_report_provenance(
            staging,
            provenance,
            require_engine_versions=(
                runner_type == "axiom-oracles-compare"
                and "policyengine" in compared_engines
            ),
            preserve_runner_provenance=(
                runner_type in ("de-axiom-oracle-compare", "al-income-tax-2025-ecps")
            ),
            engine_from_runner_provenance=(runner_type == "al-income-tax-2025-ecps"),
        )
        dashboard_target = config.get("dashboard", {}).get("filename")
        adapted = None
        if dashboard_target:
            suite = config.get("dashboard", {}).get("suite", config["name"])
            adapted = _adapt_to_v2(
                staging,
                runner_type,
                config,
                suite=suite,
            )
            adapted["provenance"] = _preserve_relation_binding_diagnostics(
                provenance, adapted.get("provenance")
            )
        preserve_existing_versioned = bool(
            config["runner"].get("_reemitted_report")
        )
        # Check suites without a dashboard copy too.
        checked = adapted or _adapt_to_v2(
            staging, runner_type, config, suite=config["name"]
        )
        if _compared_nothing(checked, config):
            if not preserve_existing_versioned:
                raise SystemExit(
                    f"{config['name']}: the run compared nothing (case_count "
                    f"{checked.get('case_count')}); refusing to publish it"
                )
            # The runner skipped and had no committed report to copy. Its shell
            # stays in reports/ as the record of the skip; a dashboard copy
            # would present a suite that has never run. Keep dashboard_target:
            # it protects a real report published meanwhile.
            print(f"Not publishing an empty dashboard report for {config['name']}")
            adapted = None
        del checked

        # Publish the report and its dashboard copy as a pair under an
        # exclusive same-directory lock, so two same-day runs cannot
        # interleave into a report-B/dashboard-A outcome; verify the staging
        # path is still this user's regular file (not a swapped-in symlink)
        # before the atomic rename (#448 review round 4).
        lock_path = output.with_name(f".{output.name}.lock")
        with open(lock_path, "a") as lock_fh:
            fcntl.flock(lock_fh, fcntl.LOCK_EX)
            staging_stat = os.lstat(staging)
            if not stat.S_ISREG(staging_stat.st_mode) or (
                staging_stat.st_uid != os.getuid()
            ):
                raise SystemExit(
                    f"staging report {staging} is no longer this user's "
                    "regular file — refusing to publish"
                )
            preserve_bound_source = (
                preserve_existing_versioned
                and dashboard_target is not None
                and _preserved_versioned_source_is_output(
                    dashboard_target, output
                )
            )
            if preserve_bound_source:
                # A real run and a later skip on the same UTC date share this
                # deterministic output path. Replacing it with the re-emitted
                # slim dashboard view would destroy the exact prior full bytes
                # that the preserved dashboard binding still names.
                print(
                    f"Preserved prior full report for skipped run: {output}"
                )
            else:
                os.replace(staging, output)
                print(f"Wrote: {output}")
            if canonical_record is not None:
                if producer_native_canonical is not None:
                    _write_canonical_record_bytes(
                        producer_native_canonical, canonical_record
                    )
                else:
                    _write_canonical_record(output, canonical_record)
                print(f"Wrote canonical record: {canonical_record}")
            if dashboard_target and adapted is not None:
                _write_dashboard_report(
                    adapted,
                    dashboard_target,
                    full_report_path=output,
                    dashboard_config=config.get("dashboard"),
                    preserve_existing_versioned=preserve_existing_versioned,
                )
    finally:
        staging.unlink(missing_ok=True)
        receipt_output.unlink(missing_ok=True)
        receipt_output.with_name(receipt_output.name + ".lock").unlink(missing_ok=True)

    if args.summary:
        _print_summary(output)
        _print_coverage_warnings(config)

    return 0


def _republish_from_report(config: dict, source: Path, *, summary: bool) -> int:
    """Rebuild a suite's dashboard copy from an earlier real run's report.

    The report must be this suite's stamped reports/ JSON from a real
    execution: its provenance names this comparison and is not a
    re-emission. Nothing executes and nothing is re-stamped; the report keeps
    the provenance its run recorded. The dashboard copy is re-adapted from it,
    merged with the current dispositions and bound to a FULL v2 report under
    reports/, exactly as the run itself would have published it.

    It holds the report's publication lock from its first read through
    publication, the lock a run takes to publish that report, and adapts the
    one snapshot it parsed. So a run that replaces the report meanwhile can
    never pair one run's results with another's provenance.
    """
    name = config["name"]
    source = source.resolve()
    reports_dir = (REPO_ROOT / "reports").resolve()
    if reports_dir not in source.parents:
        raise SystemExit(
            f"--from-report {source} must be under {reports_dir}: the "
            "dashboard copy binds to a repo-relative reports/ path"
        )
    dashboard_target = config.get("dashboard", {}).get("filename")
    if not dashboard_target:
        raise SystemExit(f"{name} declares no dashboard copy to republish")
    suite = config.get("dashboard", {}).get("suite", name)
    runner_type = config["runner"]["type"]
    lock_path = source.with_name(f".{source.name}.lock")
    with open(lock_path, "a") as lock_fh:
        fcntl.flock(lock_fh, fcntl.LOCK_EX)
        try:
            raw = json.loads(source.read_text())
        except (OSError, json.JSONDecodeError) as exc:
            raise SystemExit(f"--from-report {source}: cannot read JSON ({exc})")
        provenance = raw.get("provenance") if isinstance(raw, dict) else None
        if not isinstance(provenance, dict):
            raise SystemExit(f"--from-report {source} carries no provenance block")
        expected = f"scripts/run_comparison.py::{name}"
        if provenance.get("generated_by") != expected:
            raise SystemExit(
                f"--from-report {source} was generated by "
                f"{provenance.get('generated_by')!r}, not {expected!r}"
            )
        if provenance.get("reemitted_report"):
            raise SystemExit(
                f"--from-report {source} is a re-emission, not a real run; "
                "there is nothing to republish"
            )
        adapted = _adapt_raw_to_v2(raw, runner_type, config, suite=suite)
        if _compared_nothing(adapted, config):
            raise SystemExit(
                f"--from-report {source} compared nothing; there is nothing "
                "to republish"
            )
        adapted["provenance"] = provenance
        _write_dashboard_report(
            adapted,
            dashboard_target,
            full_report_path=source,
            dashboard_config=config.get("dashboard"),
        )
        if summary:
            _print_summary(source)
    return 0


def _is_v2_report_for(path: Path, suite: object) -> bool:
    """Whether ``path`` already holds this suite's v2 report (the binding
    source a premerged dashboard copy can name)."""
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return False
    return (
        isinstance(data, dict)
        and data.get("suite") == suite
        and isinstance(data.get("summary"), dict)
        and isinstance(data.get("mismatches"), list)
    )


# Population runs record one observed-output row per compared value: about
# 3.9 million rows and 1 GB for fiit-ecps. No published copy carries more
# than this many; the raw report under reports/ keeps every row.
_PUBLISHED_MAX_OBSERVED_OUTPUTS = 10_000


def _without_observed_outputs(report: dict) -> dict:
    """Drop ``observed_outputs`` past the published cap, with the claims they back.

    Attestation binds an output only to returned values the report body
    shows, and a stamp may not claim more than the body shows
    (``axiom_oracles.conformance.attestation``). A copy without the rows
    therefore cannot keep the stamp's per-output claims either: ``outputs``
    is emptied and ``outputs_complete`` set false, so the copy attests no
    output instead of claiming counts that nothing in it backs.
    ``observed_outputs_omitted`` records how many rows were dropped, and
    ``output_summary`` keeps each output's comparison count.
    """
    observed = report.get("observed_outputs")
    if (
        not isinstance(observed, list)
        or len(observed) <= _PUBLISHED_MAX_OBSERVED_OUTPUTS
    ):
        return report
    slim = {key: value for key, value in report.items() if key != "observed_outputs"}
    slim["observed_outputs_omitted"] = len(observed)
    stamp = slim.get("attestation")
    if isinstance(stamp, dict) and "outputs" in stamp:
        slim["attestation"] = {**stamp, "outputs": [], "outputs_complete": False}
    return slim


def _write_full_v2_report(adapted: dict, output: Path) -> Path:
    """Publish the adapted v2 report, every mismatch row kept, beside ``output``.

    Harnesses such as ``tax-populace-compare`` emit their own JSON shape, so
    the raw report under reports/ is not a v2 report and cannot be the
    source a premerged dashboard copy binds to: apply_dispositions.py
    --check requires the pointed file to be this suite's FULL v2 report.
    This writes that report atomically in the same directory, without
    ``cases`` (the dashboard's case chunks carry them; the consumer
    re-derives only from ``summary`` and ``mismatches``) and with
    ``observed_outputs`` capped as in the dashboard copy
    (``_without_observed_outputs``).
    """
    full = _without_observed_outputs(
        {key: value for key, value in adapted.items() if key != "cases"}
    )
    target = output.with_name(f"{output.stem}-v2{output.suffix}")
    fd, name = tempfile.mkstemp(
        dir=target.parent, prefix=f".{target.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(json.dumps(full, indent=2, sort_keys=True))
            fh.write("\n")
        os.replace(name, target)
    finally:
        Path(name).unlink(missing_ok=True)
    return target


def _compared_nothing(report: dict, config: dict) -> bool:
    """Whether a v2 report shows no comparison that ran.

    Such a report carries no evidence, so a fresh stamp on it, or replacing a
    committed report with it, would claim a run that did not happen (#262,
    #355). That is zero cases, zero comparisons, or an engine error on every
    comparison. A suite with a dashboard copy must also record both counts. The
    tariff schedule compares single duties and has no cases: it records their
    ``total`` and ``engine_errors`` instead. A grid whose config declares every
    output ``pending-encoding`` compares nothing by design: it publishes its
    cases as "0 of N outputs compared".
    """
    summary = report.get("summary") or {}
    counts = [report.get("case_count")]
    outputs = config["runner"].get("parameters", {}).get("outputs")
    if not isinstance(outputs, dict) or any(
        entry.get("status") != "pending-encoding" for entry in outputs.values()
    ):
        if "total" in summary and "comparison_count" not in summary:
            summary = {
                "comparison_count": summary["total"],
                "engine_error_count": summary.get("engine_errors"),
            }
            counts = [count for count in counts if count is not None]
        compared = summary.get("comparison_count")
        counts.append(compared)
        errors = summary.get("engine_error_count")
        if type(errors) is int and type(compared) is int and errors >= compared:
            return True
    if not config.get("dashboard", {}).get("filename"):
        counts = [count for count in counts if count is not None]
    return any(type(count) is not int or count <= 0 for count in counts)


def _guard_unclean_rulespec_trees(name: str, provenance: dict) -> None:
    """Refuse a non-manual report from rules that differ from their recorded SHA.

    Provenance names each rulespec checkout by its HEAD SHA, but the run read
    the working tree, so a modified checkout would otherwise publish values
    under a SHA whose committed rules cannot produce them. A ``weekly``,
    ``pr-triggered`` or ``affected-rerun`` report is published as what the
    committed rules compute, so it must come from trees whose state is recorded
    and clean (untracked files do not count). Exits before stamping or
    publication, so nothing this script publishes reaches reports/ or the
    dashboard (a generator that writes its own files during the run is not
    rolled back, as with --require-live). A ``manual`` run
    may use a dirty tree: it is published with ``dirty: true`` and the diff
    hash on each such entry, the affected-rerun selector treats it as stale,
    and this warns on stderr.
    """
    from axiom_oracles.provenance import describe_rulespec_tree, unclean_rulespecs

    unclean = unclean_rulespecs(provenance.get("rulespecs"), require_recorded=True)
    if not unclean:
        return
    trees = "; ".join(describe_rulespec_tree(entry) for entry in unclean)
    run_kind = provenance.get("run_kind")
    if run_kind != "manual":
        raise SystemExit(
            f"{name}: {run_kind} run refused before publication: these "
            "rulespec working trees are not verified clean against their "
            f"recorded SHA: "
            f"{trees}. Commit or discard the tracked changes (untracked files "
            "are ignored), or run manually (AXIOM_ORACLES_RUN_KIND unset) to "
            "publish a report marked dirty."
        )
    sys.stderr.write(
        f"WARNING: {name}: these numbers come from rulespec working trees that "
        f"are not verified clean against their recorded SHA: {trees}. The "
        "report's provenance records this, and the affected-rerun selector "
        "will treat the report as stale.\n"
    )


def _euromod_release_from_model_root(model_root: str | None) -> str | None:
    """Read the EUROMOD-platform release label off the model-root directory name.

    ``EUROMOD_RELEASES_J2.0+`` → ``J2.0+``; ``UKMOD_PUBLIC_B2026.03`` →
    ``B2026.03``. Returns None when the name carries no recognizable release
    token so the provenance sub-block omits it rather than guessing.
    """
    if not model_root:
        return None
    name = _expand_path(model_root).name
    for prefix in ("EUROMOD_RELEASES_", "UKMOD_PUBLIC_"):
        if name.startswith(prefix):
            return name[len(prefix):] or None
    return None


def _affected_map_repos(config: dict) -> list[str]:
    """The rulespec repos ``comparisons/affected_map.json`` maps to a suite."""
    map_path = COMPARISONS_DIR / "affected_map.json"
    if not map_path.exists():
        return []
    affected_map = json.loads(map_path.read_text())
    suite = (config.get("dashboard") or {}).get("suite", config.get("name"))
    registry_name = config.get("name")
    mapped_repos: list[str] = []
    for entry in affected_map.get("suites", []):
        if entry.get("suite") == suite or entry.get("name") == registry_name:
            for repo in entry.get("repos", []):
                if repo not in mapped_repos:
                    mapped_repos.append(repo)
    return mapped_repos


def _declared_repo_root_checkouts(params: dict) -> list[str]:
    """Checkouts an ``axiom_rulespec_repo_roots`` suite actually compiled against.

    ``_run_axiom_oracles_compare`` exports the suite's roots as
    AXIOM_RULESPEC_REPO_ROOTS, with AXIOM_RULESPEC_US_ROOT's parent first when
    that override is set (``_rulespec_repo_roots_env``). The engine lifts any
    exported path whose basename starts with ``rulespec-`` to its parent and
    resolves all country children (``_default_rulespec_repo_roots`` and
    ``explicit_engine_roots`` in adapters/axiom/runner.py). Recording every
    discovered checkout keeps a pinned suite (e.g.
    ``$HOME/oracle-pins`` at ``axiom_rulespec_repo_roots_revision``) from being
    stamped with whatever the developer's convention-path checkout is on.
    """
    from axiom_oracles.engine_compat import declared_engine_roots

    declared = params.get("axiom_rulespec_repo_roots")
    if not declared:
        return []
    base_roots = [
        str(_expand_path(part))
        for part in str(declared).split(os.pathsep)
        if part
    ]
    roots = _normalized_exported_rulespec_roots(_rulespec_repo_roots_env(base_roots))
    return [str(path) for path in declared_engine_roots(roots)]


def _complete_rulespecs_from_affected_map(
    config: dict, runner: dict, rulespecs: list[dict],
    *, declared_paths: list[str] | None = None,
) -> list[dict]:
    """Fill missing or SHA-less rulespec entries for the suite's mapped repos.

    ``comparisons/affected_map.json`` is the committed statement of which
    rulespec repos each suite exercises — the same map
    ``select_affected_suites.py`` diffs report SHAs against. For every mapped
    repo this report cannot yet prove a SHA for, resolve one honestly:

    * the runner's own fresh-clone SHA when it recorded one
      (``_cloned_rulespec_us_sha``, the tax lane's temp clone, with the
      worktree state the runner measured before deleting it), else
    * the checkout the supervised-layout conventions resolve
      (:func:`axiom_oracles.provenance.resolve_rulespec_checkout` — the same
      locations the harnesses themselves search), with its worktree state.

    Declared paths never borrow clone or convention SHAs. GitHub identities
    match case-insensitively, while raw remote spelling is retained. A mapped
    SHA comes only from agreeing observations for all contributing declared
    roots, including discovered workspace children. Missing or conflicting
    SHAs, or a declared absorbed or foreign layer, leave country provenance ambiguous.
    Unresolvable repos keep or gain a
    ``sha: None`` entry so the selector's conservative "cannot prove fresh"
    reading stays intact. So does a mapped repo that a declared checkout of an
    absorbed repo folds into (a clone of an archived ``rulespec-us-<st>``,
    stamped under its own name): that run read frozen rules, not the
    monorepo, so no monorepo SHA is vouched for and the selector reruns the
    suite. Never raises — provenance must annotate a run, never fail one.
    """
    try:
        from axiom_oracles.engine_compat import declared_engine_roots
        from axiom_oracles.provenance import (
            canonical_rulespec_slug,
            checkout_remote_matches_slug,
            resolve_rulespec_checkout,
            rulespec_provenance,
            worktree_attestation,
        )

        mapped_repos = _affected_map_repos(config)
        if not mapped_repos:
            return rulespecs
        by_repo = {e.get("repo"): e for e in rulespecs}
        read_other_instead = {
            canonical_rulespec_slug(e["repo"].rsplit("/", 1)[-1].casefold()).casefold()
            for e in rulespecs
            if e.get("repo")
            and canonical_rulespec_slug(
                e["repo"].rsplit("/", 1)[-1].casefold()
            ).casefold() != e["repo"].casefold()
        }
        declared_roots = [Path(path) for path in declared_paths or []]
        declared_roots.extend(
            path for path in declared_engine_roots(declared_roots) if path not in declared_roots
        )
        observations = [(path, rulespec_provenance([path])[0]) for path in declared_roots]
        completed = list(rulespecs)
        for repo in mapped_repos:
            # The selector uses canonical, case-sensitive keys. Preserve every
            # attestation when mirroring a case-variant origin, including a
            # dirty contributor alongside another clean canonical checkout.
            for entry in list(completed):
                if (entry.get("repo") or "").casefold() == repo.casefold() and entry["repo"] != repo:
                    canonical = {**entry, "repo": repo}
                    if canonical not in completed:
                        completed.append(canonical)
                    by_repo[repo] = canonical
            country = repo.rsplit("/", 1)[-1].removeprefix("rulespec-").casefold()
            # A foreign checkout can supply this country's rules even when its
            # origin has another name. Inspect the layouts the composer and
            # engine read, without invalidating separate-country checkouts.
            contributing = [
                (path, observation) for path, observation in observations
                if (
                    (observation.get("repo") or "").casefold() == repo.casefold()
                    or canonical_rulespec_slug(path.name.casefold()).casefold() == repo.casefold()
                    or path.name == country
                    or path.name.startswith(f"{country}-")
                    or any(
                        child.is_dir()
                        for pattern in (country, f"{country}-*")
                        for child in path.glob(pattern)
                    )
                )
            ]
            contradictory_root = repo.casefold() in read_other_instead or any(
                not checkout_remote_matches_slug(path, repo) for path, _ in contributing
            )
            # Any absorbed or contradictory layer makes country freshness
            # unknown, even when a separate country root supplied a live SHA.
            if contradictory_root:
                for entry in completed:
                    if (entry.get("repo") or "").casefold() == repo.casefold():
                        entry["sha"] = None
                if repo not in by_repo:
                    entry = {"repo": repo, "sha": None}
                    by_repo[repo] = entry
                    completed.append(entry)
                continue
            matching = [
                entry for entry in completed
                if (entry.get("repo") or "").casefold() == repo.casefold()
            ]
            if declared_paths or any(entry.get("sha") for entry in matching):
                # The canonical selector key must describe these checkouts,
                # even if a different convention checkout is newer. Unknown
                # or contradictory declared origins cannot establish its SHA.
                shas = {entry.get("sha") for entry in matching}
                # A workspace child's unknown SHA and a layout-only jurisdiction
                # observation must participate even when their stamp uses another
                # name. Canonical known entries already carry any verified upstream
                # SHA substitution performed by _build_run_provenance.
                known_roots = {
                    entry["sha_toplevel"] for entry in matching
                    if entry.get("sha") and entry.get("sha_toplevel")
                }
                shas.update(
                    observation.get("sha") if (
                        (observation.get("repo") or "").casefold() == repo.casefold()
                        or observation.get("sha_toplevel") in known_roots
                    ) else None
                    for _, observation in contributing
                    if observation.get("sha") is None
                    or (observation.get("repo") or "").casefold() != repo.casefold()
                )
                sha = next(iter(shas)) if matching and len(shas) == 1 else None
                if sha is None:
                    for entry in matching:
                        entry["sha"] = None
                if repo in by_repo:
                    by_repo[repo]["sha"] = sha
                else:
                    entry = {"repo": repo, "sha": sha}
                    by_repo[repo] = entry
                    completed.append(entry)
                continue
            sha = None
            state: dict = {}
            if repo == "TheAxiomFoundation/rulespec-us":
                sha = runner.get("_cloned_rulespec_us_sha")
                state = runner.get("_cloned_rulespec_us_worktree") or {}
                if "_cloned_rulespec_us_sha_toplevel" in runner:
                    state = {**state, "sha_toplevel": runner["_cloned_rulespec_us_sha_toplevel"]}
            if sha is None:
                checkout = resolve_rulespec_checkout(repo)
                if checkout is not None:
                    sha = _git_head_sha(checkout)
                    state = {
                        "sha_toplevel": _git_toplevel(checkout),
                        **worktree_attestation(checkout, reference=sha),
                    } if sha else {}
            if _repository_mismatch(state):
                state = {**state, "dirty": None}
                state.pop("diff_sha256", None)
            if repo in by_repo:
                if sha:
                    by_repo[repo].update({"sha": sha, **state})
            else:
                entry = {"repo": repo, "sha": sha, **(state if sha else {})}
                by_repo[repo] = entry
                completed.append(entry)
        return completed
    except Exception:
        return rulespecs


def _build_run_provenance(config: dict, runner_type: str, output: Path) -> dict:
    """Assemble the provenance block for a completed comparison run.

    Reads the config for rulespec checkout paths / remote, engine repo, and the
    oracle stack pins; reads the just-written report for a ``dataset_identity``
    block (threaded by the FIIT/UK adapters). Optional metadata degrades
    gracefully; conflicting executable identity rejects the run.
    """
    from axiom_oracles.provenance import (
        build_provenance,
        canonical_rulespec_slug,
        dataset_provenance_from_identity,
        engine_provenance,
        rulespec_provenance,
        worktree_attestation,
    )

    runner = config.get("runner") or {}
    params = runner.get("parameters") or {}

    # Rulespec repos + SHAs, from whichever path form this runner uses. The
    # remote-cloned FIIT lane records the remote's slug (SHA is the clone's
    # HEAD only if it survives; a fresh --depth 1 clone is main's tip).
    rulespec_paths: list[str] = []
    for entry in params.get("rulespec_roots") or runner.get("rulespec_roots") or []:
        # _expand_path honors AXIOM_RULESPEC_US_ROOT: the recorded SHA must
        # come from the checkout the run actually resolved, not the
        # developer's convention-path checkout.
        rulespec_paths.append(str(_expand_path(entry)))
    for key in ("rulespec_root",):
        val = runner.get(key) or params.get(key)
        if val:
            rulespec_paths.append(str(_expand_path(val)))
    if runner_type == "axiom-oracles-compare":
        rulespec_paths.extend(_declared_repo_root_checkouts(params))
    # The EUROMOD/UKMOD synthetic lane points `axiom_rulespec_repo_roots` at the
    # whole org directory and names the model country; the encoded rules live in
    # that country's `rulespec-<cc>` repo under the roots dir, so resolve it
    # explicitly for provenance (mirrors the affected-map's country → repo map).
    if runner_type == "euromod-synthetic-compare":
        roots = params.get("axiom_rulespec_repo_roots")
        country = params.get("euromod_country")
        if roots and country:
            rulespec_paths.append(
                str(Path(str(roots)) / f"rulespec-{str(country).lower()}")
            )
    # The SNAP QC lane finds its rulespec checkout by environment fallback and
    # workspace default, and its report holds no local path, so the runner
    # keeps the root it handed the bridge — otherwise the affected-rerun
    # staleness check has no SHA to diff for this suite. NEVER for a skip
    # re-emit: it ran against no checkout, and a SHA read from one now would
    # stamp re-emitted numbers as fresh.
    if (
        runner_type == "snap-qc-compare"
        and not rulespec_paths
        and not runner.get("_reemitted_report")
        and runner.get("_snap_qc_rulespec_root")
    ):
        rulespec_paths.append(runner["_snap_qc_rulespec_root"])
    # Workspace containers may contribute country children even when another
    # composition path already supplied a SHA. Stamp the compiler's normalized
    # children as well, retaining their raw origins and unknown SHA observations.
    from axiom_oracles.engine_compat import JURISDICTION_DIR_NAME, declared_engine_roots

    rulespec_paths = list(dict.fromkeys([
        *rulespec_paths, *(str(path) for path in declared_engine_roots(rulespec_paths)),
    ]))
    rulespecs = []
    for raw in rulespec_paths:
        [entry] = rulespec_provenance([raw])
        path = Path(raw).resolve()
        # Composition can read a direct jurisdiction inside a country repo.
        # Measure that actual checkout against the already captured SHA;
        # arbitrary nested rulespec directories remain unverifiable.
        country_repo = canonical_rulespec_slug(f"rulespec-{path.name.split('-')[0]}")
        country_origin = (entry.get("repo") or "").casefold() == country_repo.casefold()
        country_layout = (
            entry.get("repo") == path.name
            and path.parent.name.casefold() == country_repo.rsplit("/", 1)[-1].casefold()
        )
        if (
            entry.get("sha")
            and JURISDICTION_DIR_NAME.fullmatch(path.name)
            and entry.get("sha_toplevel") == str(path.parent)
            and (country_origin or country_layout)
        ):
            if country_layout:
                entry["repo"] = country_repo
            entry.update(worktree_attestation(path.parent, reference=entry["sha"]))
        if entry not in rulespecs:
            rulespecs.append(entry)
    verified_upstream_sha = params.get(_VERIFIED_RULESPEC_UPSTREAM_SHA)
    if verified_upstream_sha and rulespecs:
        # The pin was verified in this object database, which may differ from
        # a configured root. Preserve that source so the publication gate can
        # reject an attestation collected from another checkout.
        rulespecs = [
            {
                **entry,
                "sha_toplevel": params.get(
                    _VERIFIED_RULESPEC_UPSTREAM_TOPLEVEL, entry.get("sha_toplevel")
                ),
            }
            for entry in rulespecs
        ]
        # Object-reading producers and working-tree runners need different
        # attestations: the latter must remeasure against the pre-run tree.
        if params.get(_VERIFIED_RULESPEC_UPSTREAM_TREE):
            # The DE producer read the pinned commit straight from git objects
            # (de_axiom_legs.inspect_pinned_ref: rev-parse, ls-tree and
            # `git show <commit>:<path>`), so no working-tree file fed the run
            # and the checkout's state, measured against its own HEAD, says
            # nothing about the pin. What ran is the pin's committed content.
            rulespecs = [
                {
                    "repo": entry.get("repo"),
                    "sha": str(verified_upstream_sha),
                    "sha_toplevel": entry.get("sha_toplevel"),
                    "worktree_toplevel": entry.get("worktree_toplevel"),
                    "dirty": False,
                }
                for entry in rulespecs
            ]
        else:
            verified_tree = params.get(_VERIFIED_RULESPEC_WORKTREE_TREE)
            for entry in rulespecs:
                # Replace the local-HEAD measurement, including its digest.
                entry.pop("diff_sha256", None)
                entry.update(
                    sha=str(verified_upstream_sha),
                    **worktree_attestation(
                        entry.get("worktree_toplevel"),
                        reference=str(verified_tree or verified_upstream_sha),
                    ),
                )
        for entry in rulespecs:
            if _repository_mismatch(entry):
                # A manual run may publish this entry, so record unknown
                # rather than a clean flag the stale selector could trust.
                entry["dirty"] = None
                entry.pop("diff_sha256", None)
    remote = runner.get("rulespec_remote") or params.get("rulespec_remote")
    if remote and not rulespecs:
        from axiom_oracles.provenance import repo_slug_from_remote

        slug = repo_slug_from_remote(str(remote))
        if slug:
            rulespecs = [{"repo": slug, "sha": None}]
    # A `sha: null` (or absent) entry for a mapped repo reads as "cannot prove
    # fresh" to select_affected_suites.py, which re-selects the suite on every
    # 6-hourly sweep even right after a successful refresh. Complete the gaps
    # from what the run actually had in hand: the exact SHA of the runner's own
    # fresh clone when there was one, else the checkout the supervised-layout
    # conventions resolve (the same conventions the harnesses themselves use).
    # Only for runner types whose runs are always REAL executions — a
    # skip-capable lane (euromod/gettsim/snap-qc re-emit the committed report
    # when a model root or data file is absent) must never have current SHAs
    # stamped onto re-emitted numbers, or the selector would mark rules-stale
    # results fresh.
    if runner_type in (
        "axiom-encode-snap-ecps-compare",
        "axiom-encode-tax-ecps-compare",
        "axiom-oracles-compare",
        "de-axiom-oracle-compare",
    ):
        rulespecs = _complete_rulespecs_from_affected_map(
            config, runner, rulespecs, declared_paths=rulespec_paths
        )
    # A skip-capable runner that re-emitted the committed report never
    # executed any rules this run — no matter which path produced a rulespec
    # entry (configured roots included), its SHA must not be recorded, or the
    # selector would mark rules-stale numbers fresh (#296 review). The
    # checkout's worktree state goes with it: no tree ran, clean or dirty.
    if runner.get("_reemitted_report"):
        rulespecs = [{"repo": entry.get("repo"), "sha": None} for entry in rulespecs]

    # Receipts come from execution, never from a neighbouring checkout's HEAD.
    # In-process runners carry them in the report; subprocess lanes retain the
    # receipt obtained when selecting/building their explicitly passed binary.
    try:
        completed_report = json.loads(output.read_text())
    except (OSError, ValueError):
        completed_report = {}
    existing_provenance = completed_report.get("provenance") or {}
    from axiom_oracles.engine_publication import is_axiom_report

    uses_axiom = (
        is_axiom_report(completed_report)
        or "axiom" in (params.get("left"), params.get("right"))
        or (
            not (params.get("left") and params.get("right"))
            and bool(runner.get("axiom_rules_repo"))
        )
    )
    executed_engine = (
        existing_provenance.get("engine")
        or (completed_report.get("engine_identity") or {}).get("axiom")
        or {}
    )
    selected_engine = runner.get("_engine_receipt") or {}
    if not runner.get("_reemitted_report") and selected_engine and executed_engine:
        for field in ("commit", "binary_sha256"):
            if (
                executed_engine.get(field) is not None
                and executed_engine.get(field) != selected_engine.get(field)
            ):
                raise SystemExit(f"Executed Axiom engine {field} differs from selected receipt")
    engine = (
        selected_engine
        or executed_engine
        or (engine_provenance(None) if uses_axiom else {})
    )
    if not runner.get("_reemitted_report") and runner.get("_engine_receipt"):
        from axiom_oracles.engine_identity import engine_receipt

        selected = runner["_engine_receipt"]
        if selected.get("binary_sha256"):
            current = engine_receipt(selected["binary"])
            if current["binary_sha256"] != selected["binary_sha256"]:
                raise SystemExit("Axiom executable changed during comparison")
    if runner.get("_reemitted_report"):
        engine = None

    # Oracle identity (the side compared to). Derived from the runner type +
    # the pins each runner installs, so the report says which oracle stack ran.
    oracle: dict = {}
    if runner_type == "axiom-encode-tax-ecps-compare":
        oracle = {
            "name": "policyengine",
            "policyengine_package": (
                f"policyengine=={params.get('policyengine_version', '4.11.0')}"
                if params.get("pinned", True)
                else "policyengine"
            ),
            "policyengine_us": (
                params.get("policyengine_us_version", "1.729.0")
                if params.get("pinned", True)
                else None
            ),
        }
        # Not a `policyengine_*` key: attestation reads those as country-model
        # versions (conformance/attestation.py).
        if params.get("pinned", True) and params.get("policyengine_us_source"):
            oracle["model_source"] = str(params["policyengine_us_source"])
    elif runner_type == "axiom-encode-uk-efrs-compare":
        oracle = {
            "name": "policyengine",
            "policyengine_uk": params.get("policyengine_uk_version", "2.88.56"),
        }
    elif runner_type == "uk-council-tax-reduction-grid":
        oracle = {
            "name": "policyengine",
            "policyengine_uk": params.get("policyengine_uk_version", "2.89.2"),
        }
    elif runner_type == "uk-capital-gains-tax-grid":
        oracle = {
            "name": "policyengine",
            "policyengine_uk": params.get("policyengine_uk_version", "2.89.2"),
        }
    elif runner_type == "uk-business-rates-grid":
        oracle = {
            "name": "policyengine",
            "policyengine_uk": params.get("policyengine_uk_version", "2.89.2"),
        }
    elif runner_type == "uk-lbtt-ltt-grid":
        oracle = {
            "name": "policyengine",
            "policyengine_uk": params.get("policyengine_uk_version", "2.89.2"),
        }
    elif runner_type == "uk-winter-fuel-payment-pe-grid":
        oracle = {
            "name": "policyengine",
            "policyengine_uk": params.get("policyengine_uk_version", "2.89.2"),
        }
    elif runner_type == "uk-attendance-allowance-pe-grid":
        oracle = {
            "name": "policyengine",
            "policyengine_uk": params.get("policyengine_uk_version", "2.89.2"),
        }
    elif runner_type == "uk-tax-free-childcare-pe-grid":
        oracle = {
            "name": "policyengine",
            "policyengine_uk": params.get("policyengine_uk_version", "2.89.2"),
        }
    elif runner_type in ("uk-national-insurance-pe-grid", "uk-fuel-duty-grid"):
        oracle = {
            "name": "policyengine",
            "policyengine_uk": params.get("policyengine_uk_version"),
        }
    elif runner_type == "axiom-oracles-compare":
        engines = {str(params.get("left", "")), str(params.get("right", ""))}
        pins = _resolve_pe_oracle_pins(params)
        oracle = {
            "name": params.get("right", "policyengine"),
            "policyengine_package": pins[0],
            "policyengine_us": pins[1].split("==", 1)[-1],
            "policyengine_core": pins[2].split("==", 1)[-1],
        }
        # Pin the Tax-Calculator engine version when it is a participant, so a
        # taxcalc-vs-policyengine report records both engine stacks it compared
        # (the Axiom-specific `engine` block is empty for an oracle-vs-oracle
        # run). Matches the pin the runner installs into its isolated env.
        if "taxcalc" in engines:
            oracle["taxcalc"] = "6.7.1"
        if "taxsim" in engines:
            oracle.update(_taxsim_oracle_identity(output))
    elif runner_type in ("federal-tax-liability-grid", "snap-abawd-boundary-grid"):
        pins = _resolve_pe_oracle_pins(params)
        oracle = {
            "name": "policyengine",
            "policyengine_package": pins[0],
            "policyengine_us": pins[1].split("==", 1)[-1],
            "policyengine_core": pins[2].split("==", 1)[-1],
        }
    elif runner_type == "state-ui-grid":
        oracle = _state_ui_grid_oracle(params)
    elif runner_type == "state-income-tax-liability-grid":
        pins = _resolve_pe_oracle_pins(params)
        oracle = {
            "name": "policyengine-taxsim",
            "policyengine_package": pins[0],
            "policyengine_us": pins[1].split("==", 1)[-1],
            "policyengine_core": pins[2].split("==", 1)[-1],
            **_taxsim_oracle_identity(output),
        }
    elif runner_type == "axiom-encode-snap-ecps-compare":
        oracle = {"name": "policyengine", "policyengine_us": "1.705.1"}
    elif runner_type == "euromod-synthetic-compare":
        # EUROMOD/UKMOD identity comes straight from the runner params: the
        # model release is read off the model-root directory name (e.g.
        # EUROMOD_RELEASES_J2.0+ → "J2.0+", UKMOD_PUBLIC_B2026.03 → "B2026.03"),
        # and system/dataset are the exact strings the adapter runs under.
        oracle = {
            "name": "euromod",
            "euromod_release": _euromod_release_from_model_root(
                params.get("euromod_model_root")
            ),
            "euromod_country": params.get("euromod_country"),
            "euromod_system": params.get("euromod_system"),
            "euromod_dataset": params.get("euromod_dataset"),
        }
    elif runner_type == "gettsim-synthetic-compare":
        # The Germany lane is a direct pair: record both independent oracle
        # stacks in the oracle block; there is intentionally no Axiom engine
        # identity for this baseline report.
        oracle = {
            "name": "euromod-gettsim",
            "euromod_release": _euromod_release_from_model_root(
                params.get("euromod_model_root")
            ),
            "euromod_country": params.get("euromod_country"),
            "euromod_system": params.get("euromod_system"),
            "euromod_dataset": params.get("euromod_dataset"),
            "gettsim_version": params.get("gettsim_version", "1.2.1"),
            "gettsim_policy_date": params.get(
                "gettsim_policy_date", "2025-06-30"
            ),
        }
    elif runner_type == "de-axiom-oracle-compare":
        oracle_id = str(params.get("oracle", ""))
        if oracle_id == "euromod":
            oracle = {
                "name": "euromod",
                "euromod_release": "J2.0+",
                "euromod_country": "DE",
                "euromod_system": "DE_2025",
                "euromod_dataset": "DE_2024_b1_2015_03_e2",
            }
        elif oracle_id == "gettsim":
            oracle = {
                "name": "gettsim",
                "gettsim_version": "1.2.1",
                "gettsim_policy_date": "2025-06-30",
            }
    elif runner_type == "snap-qc-compare":
        # The USDA SNAP QC public-use file is the oracle. url and sha256 name
        # the pinned posting's zip for the fiscal year. The loader checks the
        # CSV against the pin's csv_sha256 before it reads a row, and a real
        # run copies the hash the bridge recorded in summary.provenance.qc_csv
        # into csv_sha256. A re-emit read no CSV in this run, so it records no
        # csv_sha256 beside the current pin. The bridge's own
        # summary.provenance carries the overlay identity (file sha256s,
        # patches, module-id rewrites). The engine block names the engine's
        # commit and binary hash, and neither block holds a local path
        # (TheAxiomFoundation/axiom-oracles#584).
        oracle = {"name": "snap-qc", "fiscal_year": params.get("fiscal_year")}
        try:
            from axiom_oracles.populations.snap_qc import SNAP_QC_PINS

            # The year _run_snap_qc_compare ran, so a config without
            # fiscal_year records FY2024 and its pin.
            oracle["fiscal_year"] = _snap_qc_fiscal_year(params)
            pin = SNAP_QC_PINS.get(oracle["fiscal_year"])
            if pin is not None:
                oracle["url"] = pin.url
                oracle["sha256"] = pin.sha256
            if not runner.get("_reemitted_report"):
                written = json.loads(output.read_text())
                qc_csv = written.get("summary", {}).get("provenance", {}).get("qc_csv")
                csv_sha256 = qc_csv.get("sha256") if isinstance(qc_csv, dict) else None
                if isinstance(csv_sha256, str) and re.fullmatch(
                    r"[0-9a-f]{64}", csv_sha256
                ):
                    oracle["csv_sha256"] = csv_sha256
        except Exception:  # provenance must annotate, never fail a run
            pass

    # Dataset identity — reuse the pinned-Microcosm identity (#80/#952) when the
    # report carries one.
    dataset = None
    try:
        raw_report = json.loads(output.read_text())
        identity = _normalize_dataset_identity(raw_report) if isinstance(
            raw_report, dict
        ) else None
        if identity is not None and identity.get("source") == "taxsim-csv":
            # The taxsim-csv loader's identity is the whole provenance: the
            # file's full sha256, size, rows, year override, per-state row
            # counts, and origin — dataset_provenance_from_identity keeps only
            # the Microcosm-shaped fields.
            dataset = _taxsim_csv_dataset_provenance(identity)
        else:
            dataset = dataset_provenance_from_identity(identity)
    except (OSError, json.JSONDecodeError):
        dataset = None
    if dataset is None:
        # No encode identity block: record the population label the config
        # declares so the dataset sub-block is never wholly empty.
        population = params.get("population") or params.get("dataset")
        if population:
            dataset = {"source": "config", "population": str(population)}

    provenance = build_provenance(
        generated_by=f"scripts/run_comparison.py::{config.get('name', '?')}",
        rulespecs=rulespecs,
        engine=engine,
        oracle=oracle,
        dataset=dataset,
    )
    # Explicit serialized re-emission status: nulled rulespec SHAs already
    # mark staleness for the affected-suite selector, but the payload itself
    # must also say its numbers were re-emitted from the committed report
    # rather than newly computed on this host (#448 review). The
    # generated_at timestamp dates the re-emission, not the numbers.
    if runner.get("_reemitted_report"):
        provenance["reemitted_report"] = True
        # Historical identity belongs to the copied results, including empty,
        # unknown, or legacy fields. Preserve it exactly, without normalization.
        if "engine" in existing_provenance:
            provenance["engine"] = existing_provenance["engine"]
        else:
            provenance.pop("engine", None)
        # The source report's identity + original generation time, when the
        # re-emitting lane recorded it: generated_at above dates the
        # re-emission, THIS dates the numbers (sol stack review F6).
        if runner.get("_reemitted_source"):
            provenance["reemitted_from"] = runner["_reemitted_source"]
    return provenance


def _preserve_relation_binding_diagnostics(
    provenance: dict,
    existing_provenance: object,
) -> dict:
    """Keep public-safe run diagnostics while replacing runner provenance."""
    from axiom_oracles.bridges.relation_binding import public_relation_binding_diagnostics

    combined = dict(provenance)
    if combined.get("reemitted_report"):
        if isinstance(existing_provenance, dict) and "engine" in existing_provenance:
            combined["engine"] = existing_provenance["engine"]
        else:
            combined.pop("engine", None)
    key = "relation_binding_diagnostics"
    if key in combined:
        combined[key] = public_relation_binding_diagnostics(combined[key])
    if isinstance(existing_provenance, dict):
        if key in existing_provenance:
            combined[key] = public_relation_binding_diagnostics(existing_provenance[key])
    return combined


def _stamp_report_provenance(
    output: Path,
    provenance: dict,
    *,
    require_engine_versions: bool = False,
    preserve_runner_provenance: bool = False,
    engine_from_runner_provenance: bool = False,
) -> None:
    """Add ``provenance`` to the reports/ JSON, preserving the file's own format.

    Different runners serialize their reports/ artifact differently (sorted vs
    insertion order, with/without trailing newline). Re-detect the original
    formatting and re-emit in the same shape so adding provenance produces a
    one-key diff rather than reordering every key.

    A full-evidence report can be gigabytes, so its peak is one
    ``json.load``: that reads the whole text and parses it, then the text is
    freed. Nothing else builds a whole-report string: each candidate format
    is compared by streaming its encoding against the file
    (:func:`_report_matches_format`), and the stamped report is streamed to
    a sibling temporary file that then replaces the report, so a failed
    write leaves the report as it was. The bytes written are what
    ``json.dumps`` of the stamped report in the detected format, plus the
    original trailing newline, would give, and the file keeps its mode.

    ``output`` must be this user's regular file, as the publisher requires
    of its staging path; anything else (a symlink, say) is refused with
    ``SystemExit`` before anything is read or written. A missing file is
    left alone, as before.
    """
    if _own_regular_report(output) is None:
        return
    try:
        with open(output) as handle:  # read_text()'s defaults
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return
    if not isinstance(data, dict):
        return
    # Detect the format on the unedited parse, as the comparison against a
    # fresh parse of the original text did, before the edits below.
    sort_keys, indent = next(
        (
            (sort_keys, indent)
            for sort_keys, indent in _STAMP_FORMATS
            if _report_matches_format(output, data, indent=indent, sort_keys=sort_keys)
        ),
        # Unknown formatting (hand-edited): default to indent=2 sorted.
        (True, 2),
    )
    trailing = "\n" if _file_ends_with_newline(output) else ""
    _apply_report_provenance(
        data,
        provenance,
        require_engine_versions=require_engine_versions,
        preserve_runner_provenance=preserve_runner_provenance,
    )
    _replace_report(
        output,
        lambda handle: (
            json.dump(data, handle, indent=indent, sort_keys=sort_keys),
            handle.write(trailing),
        ),
    )


def _own_regular_report(output: Path) -> os.stat_result | None:
    """``lstat`` of a report this user owns as a regular file; None if absent.

    Mirrors the publisher's check on its staging path: anything else is
    refused with ``SystemExit``, so a swapped-in symlink is never followed.
    """
    try:
        info = os.lstat(output)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        raise SystemExit(
            f"staging report {output} is not this user's regular file — "
            "refusing to stamp it"
        )
    return info


def _replace_report(output: Path, write) -> None:
    """Write ``output`` through ``write(handle)``, all or nothing.

    The report, which must still be this user's regular file, is replaced
    atomically by a sibling temporary file with its mode. If the write
    fails, the temporary file is removed and the report is unchanged.
    """
    info = _own_regular_report(output)
    if info is None:
        raise SystemExit(f"staging report {output} disappeared while stamping it")
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{output.name}.", suffix=".stamp", dir=output.parent
    )
    try:
        with open(descriptor, "w") as handle:  # write_text()'s defaults
            write(handle)
        os.chmod(temporary, stat.S_IMODE(info.st_mode))
        os.replace(temporary, output)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


#: Candidate (sort_keys, indent) formats, in detection order.
_STAMP_FORMATS = ((True, 2), (True, 1), (False, 2), (False, 1))
_STAMP_READ_CHARS = 1 << 16


def _report_matches_format(
    path: Path, data: object, *, indent: int, sort_keys: bool
) -> bool:
    """Whether ``path`` holds ``json.dumps(data, indent=, sort_keys=)``, optionally
    followed by one newline, compared chunk by chunk without building either
    whole string."""
    encoder = json.JSONEncoder(indent=indent, sort_keys=sort_keys)
    with open(path) as handle:  # read_text()'s defaults
        buffer, position = "", 0
        for chunk in encoder.iterencode(data):
            while position + len(chunk) > len(buffer):
                more = handle.read(_STAMP_READ_CHARS)
                if not more:
                    return False
                buffer = buffer[position:] + more
                position = 0
            if not buffer.startswith(chunk, position):
                return False
            position += len(chunk)
        tail = buffer[position:position + 2]
        if len(tail) < 2:
            tail += handle.read(2 - len(tail))
        return tail in ("", "\n")


def _file_ends_with_newline(path: Path) -> bool:
    """``path.read_text().endswith("\n")`` without reading the whole file."""
    with open(path, "rb") as handle:
        handle.seek(0, os.SEEK_END)
        size = handle.tell()
        # Universal newlines read a final "\r" or "\r\n" as "\n" too.
        handle.seek(max(size - 1, 0))
        return handle.read(1) in (b"\n", b"\r")


def _apply_report_provenance(
    data: dict,
    provenance: dict,
    *,
    require_engine_versions: bool,
    preserve_runner_provenance: bool,
) -> None:
    """Stamp ``provenance`` and the resolved engine versions onto a parsed report."""
    existing_provenance = data.get("provenance")
    if preserve_runner_provenance and isinstance(existing_provenance, dict):
        # DE's unified pair record and the Alabama reference lane carry their
        # evidence-producing execution receipts in this block. Keep them while
        # adding generic rerun provenance (rulespec pin, engine, oracle,
        # dataset). Other
        # runners retain the historical replace behavior so stale producer
        # metadata cannot survive an ordinary rerun accidentally.
        data["provenance"] = {
            **provenance,
            **existing_provenance,
            "registry_run": {
                "generated_by": provenance.get("generated_by"),
                "generated_at": provenance.get("generated_at"),
            },
        }
        if provenance.get("reemitted_report"):
            data["provenance"]["reemitted_report"] = True
            if "engine" in existing_provenance:
                data["provenance"]["engine"] = existing_provenance["engine"]
            else:
                data["provenance"].pop("engine", None)
        elif provenance.get("engine"):
            producer_engine = existing_provenance.get("engine")
            data["provenance"]["engine"] = {
                **(producer_engine if isinstance(producer_engine, dict) else {}),
                **provenance["engine"],
            }
    else:
        data["provenance"] = _preserve_relation_binding_diagnostics(
            provenance, existing_provenance
        )
    if preserve_runner_provenance:
        data["provenance"] = _preserve_relation_binding_diagnostics(
            data["provenance"], data["provenance"],
        )
    engines = data.get("engines")
    if require_engine_versions and not isinstance(engines, dict):
        raise SystemExit(
            "comparison report did not record its runtime engine versions"
        )
    if isinstance(engines, dict):
        versions = dict(engines.get("versions") or {})
        # The Alabama reference lane stamps the engine its own producer ran
        # (none while its Axiom legs are pending); every other runner keeps
        # the generic rerun engine.
        engine_source = (
            data["provenance"] if engine_from_runner_provenance else provenance
        )
        engine = engine_source.get("engine") or {}
        oracle = provenance.get("oracle") or {}
        axiom_version = None if provenance.get("reemitted_report") else (
            engine.get("version") or engine.get("axiom_rules_engine_version")
        )
        expected_versions = {}
        policyengine_pin = oracle.get("policyengine_package")
        if (
            isinstance(policyengine_pin, str)
            and policyengine_pin.startswith("policyengine==")
        ):
            expected_versions["policyengine"] = policyengine_pin.split("==", 1)[1]
        for provenance_key, version_key in (
            ("policyengine_core", "policyengine_core"),
            ("policyengine_us", "policyengine_us"),
        ):
            value = oracle.get(provenance_key)
            if value:
                expected_versions[version_key] = str(value)
        if require_engine_versions:
            mismatched = {
                key: {"expected": expected, "actual": versions.get(key)}
                for key, expected in expected_versions.items()
                if versions.get(key) != expected
            }
            if mismatched:
                raise SystemExit(
                    "comparison report runtime engine versions do not match "
                    f"the resolved oracle pins: {mismatched}"
                )
        if axiom_version:
            versions["axiom_rules_engine"] = str(axiom_version)
        if versions:
            engines["versions"] = versions


def _print_coverage_warnings(config: dict) -> None:
    """Run compose-spec coverage analysis against the comparison's compiled
    program and surface any eligibility-looking rules that aren't
    referenced by the comparison concept's expression tree.

    Cheap static analysis — runs in-process (no uv subprocess) since it
    only needs to read the compiled JSON. Silent when there are no gaps.
    """
    params = config.get("runner", {}).get("parameters") or {}
    compiled_program_ref = params.get("axiom_compiled_program")
    # Coverage analysis is per-concept; if a comparison declares multiple,
    # iterate. Falls back to the legacy single `concept:` field.
    concepts_raw = params.get("concepts") or (
        [params.get("concept")] if params.get("concept") else []
    )
    concepts: list[str] = [c for c in concepts_raw if isinstance(c, str) and c]
    if not compiled_program_ref or not concepts:
        return
    try:
        compiled_program = _resolve_path(compiled_program_ref, "axiom_compiled_program")
    except SystemExit:
        return
    if not compiled_program.exists():
        return
    try:
        from axiom_oracles.comparison.mappings import mappings_by_concept
        from axiom_oracles.coverage import (
            find_uncovered_eligibility_rules,
            format_coverage_warning,
        )
    except ImportError:
        return
    # Coverage detection asks "what eligibility tests are orphaned" — only
    # auto-fires when the target itself looks like an eligibility judgment.
    # For amount targets (snap_benefit, federal-income-tax#liability) the
    # orphaned eligibility rules are intentionally on a different chain;
    # surfacing them as alarms would be noise. Users can still opt in
    # via `axiom-oracles coverage` directly with any target.
    registry = mappings_by_concept()
    for concept in dict.fromkeys(map(canonical_concept_id, concepts)):
        mapping = registry.get(concept)
        output = mapping.target_for_engine("axiom") if mapping else None
        target = (output if isinstance(output, str) else concept).rsplit("#", 1)[-1]
        if not any(m in target for m in ("eligible", "ineligible")):
            continue
        uncovered = find_uncovered_eligibility_rules(compiled_program, target=target)
        warning = format_coverage_warning(target, uncovered)
        if warning:
            print()
            print(warning)


# ---------------------------------------------------------------------------
# Runners
# ---------------------------------------------------------------------------


def _run_axiom_encode_tax_ecps_compare(runner: dict, output: Path) -> None:
    """`axiom-encode tax-populace-compare` via uv run with the pinned PE stack.

    The encoder renamed the subcommand from tax-ecps-compare in its
    ECPS→Populace rename (no alias survives on axiom-encode main); the runner
    type keeps the old name so existing suite YAMLs stay valid.
    """
    axiom_encode_repo = _resolve_path(runner["axiom_encode_repo"], "axiom_encode_repo")
    axiom_rules_repo = _resolve_path(runner["axiom_rules_repo"], "axiom_rules_repo")
    runner["_engine_receipt"] = _ensure_engine_binary(axiom_rules_repo, kind="release")
    params = runner["parameters"]
    rulespec_revision, rulespec_tree = _resolve_upstream_rulespec_pin(runner, params)
    allow_unpinned_rulespec = _parse_allow_unpinned_rulespec(runner, params)
    checkout_kwargs: dict[str, object] = {"allow_unpinned": allow_unpinned_rulespec}
    if rulespec_tree is not None:
        checkout_kwargs["expected_tree"] = rulespec_tree
    rulespec_root = _ensure_rulespec_us_checkout(
        runner["rulespec_remote"],
        rulespec_revision,
        **checkout_kwargs,
    )
    # The clone is deleted in the finally below, before provenance is stamped —
    # record its HEAD now so the report can say which rulespec-us SHA it ran
    # against (a `sha: null` entry reads as "cannot prove fresh" to
    # select_affected_suites.py and re-selects the suite every run).
    runner["_cloned_rulespec_us_sha"] = _git_head_sha(rulespec_root)
    runner["_cloned_rulespec_us_sha_toplevel"] = _git_toplevel(rulespec_root)
    pinned = params.get("pinned", True)
    # PolicyEngine-US 1.729.0 is the model version the certified pinned Microcosm
    # artifact was built with (axiom-encode population.py::POPULACE_PINS, built_with
    # "1.729.0"), and it clears the tax harness's floor (ecps_tax.py
    # MIN_POLICYENGINE_US_VERSION = "1.723"). The previously pinned 1.705.16 is
    # below that floor, so the harness now rejects it — a pinned FIIT run would
    # fail hard. Keeping the PE meta-package at 4.11.0 (the oracle baseline used
    # by the other runners) with an explicit newer -us is why the runner passes
    # --allow-policyengine-us-version to the harness.
    # Oracle PE stack. The pinned versions default to the model version the
    # certified Microcosm artifact was built with (1.729.0), but a comparison can
    # override them to validate against a newer certified oracle (the us-pe
    # universe pins policyengine-us 1.767.3). The harness still runs against the
    # pinned Microcosm inputs (--allow-policyengine-us-version bypasses the
    # build_with gate), so only the PE computation vintage moves.
    pe_meta = params.get("policyengine_version", "4.11.0")
    pe_us = params.get("policyengine_us_version", "1.729.0")
    pe_core = params.get("policyengine_core_version", "3.26.11")
    pe_us_source = params.get("policyengine_us_source")
    pe_pins = (
        _pe_oracle_with_args(
            (
                f"policyengine=={pe_meta}",
                (
                    _policyengine_us_source_requirement(pe_us_source)
                    if pe_us_source
                    else f"policyengine-us=={pe_us}"
                ),
                f"policyengine-core=={pe_core}",
            )
        )
        if pinned
        else [
            "--with",
            "policyengine",
            "--with",
            "policyengine-us",
            "--with",
            "policyengine-core",
        ]
    )
    uv_prefix = [
        "uv",
        "run",
        "--python",
        str(params.get("python", "3.14")),
        "--no-project",
        "--isolated",
        "--with-editable",
        str(axiom_encode_repo),
        *pe_pins,
    ]
    if pinned and pe_us_source:
        # The source is an immutable commit, but the suite labels it with a
        # version; refuse to spend a population run under a label the
        # installed distribution does not carry.
        _require_installed_policyengine_us_version(uv_prefix, pe_us)
    # Overlay THIS checkout's bridge over the encoder's pinned axiom-oracles
    # dependency, as the UK EFRS runner does: tax-populace-compare is a thin
    # re-export of axiom_oracles.bridges.tax_populace, so without the overlay
    # a suite run validates whatever axiom-oracles commit axiom-encode pins,
    # not this checkout. uv rejects a second URL for one package, so the
    # overlay rides PYTHONPATH, which precedes site-packages on sys.path.
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        [str(REPO_ROOT)] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])
    )
    cmd = [
        *uv_prefix,
        "axiom-encode",
        "tax-populace-compare",
        "--rulespec-root",
        str(rulespec_root),
        "--axiom-rules-engine-path",
        str(axiom_rules_repo),
        "--sample-size",
        str(params.get("sample_size", 1000)),
        "--year",
        str(params.get("year", 2026)),
        "--surface",
        params.get("surface", "all"),
        "--json",
    ]
    if params.get("data_folder"):
        cmd.extend([
            "--data-folder",
            str(_resolve_path(params["data_folder"], "data_folder")),
        ])
    if params.get("allow_policyengine_us_version", True):
        cmd.append("--allow-policyengine-us-version")
    if params.get("allow_uncertified_policyengine_data", True):
        cmd.append("--allow-uncertified-policyengine-data")
    try:
        with output.open("w") as f:
            subprocess.run(cmd, check=True, stdout=f, cwd=REPO_ROOT, env=env)
    finally:
        # Measure after execution against the captured commit, even if the
        # harness or a concurrent checkout moved HEAD to a new clean commit.
        from axiom_oracles.provenance import worktree_attestation

        runner["_cloned_rulespec_us_worktree"] = worktree_attestation(
            rulespec_root, reference=runner["_cloned_rulespec_us_sha"] or "HEAD"
        )
        shutil.rmtree(rulespec_root.parent, ignore_errors=True)


def _run_axiom_encode_uk_efrs_compare(runner: dict, output: Path) -> None:
    """`axiom-encode uk-populace-compare` via uv run with the pinned PE UK stack.

    The encoder renamed the subcommand from ``uk-efrs-compare`` in its
    ECPS→Populace rename (axiom-encode #1108 hard cut; no alias survives on
    axiom-encode main). The runner type keeps the old name so existing suite
    YAMLs stay valid — same convention as ``axiom-encode-tax-ecps-compare``.
    The implementation behind the subcommand is this repo's own
    ``axiom_oracles.bridges.efrs_uk`` (axiom-encode re-exports it); the
    runner overlays THIS checkout's bridge over the encoder's pinned
    axiom-oracles dependency so suite runs validate the current oracle code.
    """
    axiom_encode_repo = _resolve_path(runner["axiom_encode_repo"], "axiom_encode_repo")
    axiom_rules_repo = _resolve_path(runner["axiom_rules_repo"], "axiom_rules_repo")
    rulespec_root = _resolve_path(runner["rulespec_root"], "rulespec_root")
    runner["_engine_receipt"] = _ensure_engine_binary(axiom_rules_repo, kind="release")
    params = runner["parameters"]
    universal_credit_program = _compose_uk_universal_credit_program(params)
    pe_pins = pinned_artifacts.with_args(
        (
            f"policyengine-uk=={params.get('policyengine_uk_version', '2.88.56')}",
            f"policyengine-core=={params.get('policyengine_core_version', '3.26.11')}",
        )
    )
    data_folder = (
        _resolve_path(params["data_folder"], "data_folder")
        if params.get("data_folder")
        else REPO_ROOT / ".axiom" / "policyengine-data"
    )
    dataset = _ensure_uk_single_year_dataset(
        params.get("dataset", "enhanced_frs_2023_24"),
        data_folder=data_folder,
        year=int(params.get("year", 2026)),
    )
    surfaces = params.get("surfaces")
    if surfaces is None:
        surfaces = [params.get("surface", "all")]
    if isinstance(surfaces, str):
        surfaces = [surfaces]

    reports: list[dict] = []
    for index, surface in enumerate(surfaces, start=1):
        cmd = [
            "uv",
            "run",
            "--python",
            str(params.get("python", "3.13")),
            "--no-project",
            "--isolated",
            "--with-editable",
            str(axiom_encode_repo),
            *pe_pins,
            "axiom-encode",
            "uk-populace-compare",
            "--rulespec-root",
            str(rulespec_root),
            "--axiom-rules-engine-path",
            str(axiom_rules_repo),
            "--sample-size",
            str(params.get("sample_size", 100)),
            "--year",
            str(params.get("year", 2026)),
            "--surface",
            str(surface),
            "--dataset",
            str(dataset),
            "--data-folder",
            str(data_folder),
            "--tolerance",
            str(params.get("tolerance", 0.01)),
            "--relative-tolerance",
            str(params.get("relative_tolerance", 2e-7)),
            "--json",
        ]
        if universal_credit_program is not None:
            cmd.extend([
                "--universal-credit-program",
                str(universal_credit_program),
            ])
        if params.get("workspace_root"):
            cmd.extend([
                "--root",
                str(_resolve_path(params["workspace_root"], "workspace_root")),
            ])
        print(
            f"  [{index}/{len(surfaces)}] UK EFRS surface {surface}...",
            flush=True,
        )
        started = time.perf_counter()
        # Overlay THIS checkout's bridge over the encoder's pinned
        # axiom-oracles dependency: the subcommand is a thin re-export of
        # axiom_oracles.bridges.efrs_uk, and this repo's suite runs must
        # validate the current oracle code, not a stale pin (the follow-up
        # comparisons/README.md's runner section calls out). A second
        # --with-editable cannot express this — uv rejects two URLs for one
        # package — so the overlay rides PYTHONPATH, which precedes
        # site-packages on sys.path.
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(
            [str(REPO_ROOT)]
            + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])
        )
        try:
            result = subprocess.run(
                cmd,
                check=True,
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                env=env,
            )
        except subprocess.CalledProcessError as exc:
            if exc.stdout:
                print(exc.stdout[-4000:], file=sys.stderr)
            if exc.stderr:
                print(exc.stderr[-4000:], file=sys.stderr)
            raise
        elapsed = time.perf_counter() - started
        print(
            f"  [{index}/{len(surfaces)}] UK EFRS surface {surface} "
            f"completed in {elapsed:.1f}s",
            flush=True,
        )
        reports.append(json.loads(result.stdout))

    output.write_text(json.dumps(_merge_uk_efrs_reports(reports), indent=2) + "\n")


def _ensure_uk_single_year_dataset(dataset: str, *, data_folder: Path, year: int) -> str:
    """Return a PE-UK 2.88 single-year H5 path, adding time_period if needed."""
    dataset_path = _resolve_uk_dataset_path(dataset, data_folder=data_folder, year=year)
    if dataset_path is None:
        return dataset
    if _h5_has_dataset(dataset_path, "time_period"):
        return str(dataset_path)

    compatible_path = dataset_path.with_name(f"{dataset_path.stem}.uksingle.h5")
    if (
        compatible_path.exists()
        and compatible_path.stat().st_mtime >= dataset_path.stat().st_mtime
        and _h5_has_dataset(compatible_path, "time_period")
    ):
        return str(compatible_path)

    try:
        import pandas as pd
    except ImportError as exc:
        raise SystemExit(
            "pandas is required to prepare a PE-UK single-year EFRS dataset "
            f"from {dataset_path}"
        ) from exc

    with pd.HDFStore(dataset_path, mode="r") as source, pd.HDFStore(
        compatible_path,
        mode="w",
    ) as target:
        for key in ("person", "benunit", "household"):
            target.put(key, source[key], format="table", data_columns=True)
        target.put("time_period", pd.Series([year]), format="table")
    return str(compatible_path)


def _resolve_uk_dataset_path(
    dataset: str,
    *,
    data_folder: Path,
    year: int,
) -> Path | None:
    direct = Path(os.path.expandvars(os.path.expanduser(dataset))).resolve()
    if direct.exists() and direct.suffix == ".h5":
        return direct
    candidate = data_folder / f"{dataset}_year_{year}.h5"
    if candidate.exists():
        return candidate.resolve()
    return None


def _h5_has_dataset(path: Path, name: str) -> bool:
    try:
        import h5py
    except ImportError:
        return False
    with h5py.File(path, "r") as h5_file:
        return name in h5_file


def _compose_uk_universal_credit_program(params: dict) -> Path | None:
    program_ref = params.get("axiom_program")
    if not program_ref:
        return None

    compose_binary = _resolve_path(
        params.get(
            "axiom_compose_binary",
            "$HOME/axiom-compose/.venv/bin/axiom-compose",
        ),
        "axiom_compose_binary",
    )
    program_path = _resolve_path(program_ref, "axiom_program")
    composed_path = _expand_path(
        params.get("axiom_composed_program", "/tmp/uk-universal-credit-composed.yaml")
    )
    composed_path.parent.mkdir(parents=True, exist_ok=True)
    roots = _checked_compose_roots(params)
    compose_cmd = [str(compose_binary), str(program_path)]
    for root in roots:
        compose_cmd.extend(["--rulespec-root", str(root)])
    compose_cmd.extend(["-o", str(composed_path)])
    subprocess.run(compose_cmd, check=True, cwd=REPO_ROOT)
    return composed_path.resolve()


def _checked_compose_roots(params: dict) -> list[Path]:
    """The suite's ``rulespec_roots`` for axiom-compose, each checked first.

    Each must be a canonical ``rulespec-<country>`` checkout or one of its
    jurisdiction directories (``axiom_oracles.rulespec_roots``); anything else
    raises before axiom-compose reads it. The paths are passed on as given.
    """
    from axiom_oracles.rulespec_roots import require_canonical_content_root

    roots = [
        _resolve_path(root, "rulespec_roots")
        for root in params.get("rulespec_roots", [])
    ]
    for root in roots:
        require_canonical_content_root(root)
    return roots


def _merge_uk_efrs_reports(reports: list[dict]) -> dict:
    from axiom_oracles.bridges.relation_binding import (
        merge_relation_binding_diagnostics,
        public_relation_binding_diagnostics,
    )

    if not reports:
        return {
            "compared_persons": 0,
            "compared_benunits": 0,
            "compared_values": 0,
            "mismatch_count": 0,
            "mismatches": [],
            "errors": [],
            "oracle_divergence_count": 0,
            "oracle_divergences": [],
            "output_summary": [],
            "skipped_surfaces": [],
            "projection_notes": [],
        }
    if len(reports) == 1:
        report = dict(reports[0])
        if "provenance" in report:
            report["provenance"] = _preserve_relation_binding_diagnostics(
                report["provenance"], report["provenance"],
            )
        return report
    merged = {
        "compared_persons": max(r.get("compared_persons", 0) for r in reports),
        "compared_benunits": max(r.get("compared_benunits", 0) for r in reports),
        "compared_values": sum(r.get("compared_values", 0) for r in reports),
        "mismatches": [],
        "errors": [],
        "oracle_divergences": [],
        "output_summary": [],
        "skipped_surfaces": [],
        "projection_notes": [],
    }
    seen_notes: set[str] = set()
    seen_skipped: set[str] = set()
    diagnostics: dict = {}
    for report in reports:
        merge_relation_binding_diagnostics(diagnostics, public_relation_binding_diagnostics(
            (report.get("provenance") or {}).get("relation_binding_diagnostics", {}),
        ))
        merged["errors"].extend(report.get("errors") or [])
        merged["mismatches"].extend(report.get("mismatches", []))
        merged["oracle_divergences"].extend(report.get("oracle_divergences", []))
        merged["output_summary"].extend(report.get("output_summary", []))
        for skipped in report.get("skipped_surfaces", []):
            key = json.dumps(skipped, sort_keys=True)
            if key not in seen_skipped:
                seen_skipped.add(key)
                merged["skipped_surfaces"].append(skipped)
        for note in report.get("projection_notes", []):
            if note not in seen_notes:
                seen_notes.add(note)
                merged["projection_notes"].append(note)
    merged["mismatch_count"] = len(merged["mismatches"])
    merged["oracle_divergence_count"] = len(merged["oracle_divergences"])
    if diagnostics.get("count"):
        merged["provenance"] = {"relation_binding_diagnostics": diagnostics}
    return merged


def _run_axiom_encode_snap_ecps_compare(runner: dict, output: Path) -> None:
    """`axiom-encode snap-populace-compare`, adapted from CSV to v2 JSON.

    The encoder renamed the subcommand from snap-ecps-compare in its
    ECPS→Populace rename; the runner type keeps the old name so existing
    suite YAMLs stay valid.
    """
    axiom_encode_repo = _resolve_path(runner["axiom_encode_repo"], "axiom_encode_repo")
    params = runner["parameters"]
    axiom_binary = None
    if runner.get("axiom_rules_repo"):
        axiom_rules_repo = _resolve_path(runner["axiom_rules_repo"], "axiom_rules_repo")
        runner["_engine_receipt"] = _ensure_engine_binary(axiom_rules_repo, kind="release")
        axiom_binary = axiom_rules_repo / "target" / "release" / "axiom-rules-engine"

    with tempfile.TemporaryDirectory(prefix="snap-ecps-compare.") as tmp:
        csv_path = Path(tmp) / "rows.csv"
        cmd = [
            "uv",
            "run",
            "--directory",
            str(axiom_encode_repo),
            *_pe_oracle_with_args(("policyengine-us==1.705.1",)),
            "--with",
            "numpy",
            "axiom-encode",
            "snap-populace-compare",
            "--jurisdiction",
            str(params.get("jurisdiction", "us-co")),
            "--year",
            str(params.get("year", 2026)),
            "--month",
            str(params.get("month", 1)),
            "--utility-projection",
            str(params.get("utility_projection", "policyengine-type")),
            "--tolerance",
            str(params.get("tolerance", 1.5)),
            "--max-differences",
            str(params.get("max_differences", 50)),
            "--write-csv",
            str(csv_path),
        ]
        sample_size = params.get("sample_size")
        if sample_size not in (None, 0, "0"):
            cmd.extend(["--sample-size", str(sample_size)])
        if params.get("positive_snap_only"):
            cmd.append("--positive-snap-only")
        if params.get("state"):
            cmd.extend(["--state", str(params["state"])])
        if params.get("program"):
            cmd.extend(["--program", str(_resolve_path(params["program"], "program"))])
        if params.get("test_template"):
            cmd.extend(
                [
                    "--test-template",
                    str(_resolve_path(params["test_template"], "test_template")),
                ]
            )
        if params.get("workspace_root"):
            cmd.extend(
                [
                    "--workspace-root",
                    str(_resolve_path(params["workspace_root"], "workspace_root")),
                ]
            )
        if axiom_binary is not None:
            cmd.extend(["--axiom-binary", str(axiom_binary)])

        subprocess.run(cmd, check=True, cwd=REPO_ROOT)
        with csv_path.open(newline="") as f:
            rows = list(csv.DictReader(f))
        # The bridge's optional sidecar carries run diagnostics separately
        # from the CSV rows. Read them before removing the temporary files.
        identity_path = csv_path.with_suffix(csv_path.suffix + ".dataset_identity.json")
        try:
            sidecar = json.loads(identity_path.read_text())
        except (OSError, json.JSONDecodeError):
            sidecar = {}
        diagnostic_provenance = _preserve_relation_binding_diagnostics({}, sidecar)

    report = _adapt_snap_ecps_csv_to_v2(rows, runner)
    if diagnostic_provenance:
        report["provenance"] = _preserve_relation_binding_diagnostics(
            report.get("provenance") or {}, diagnostic_provenance
        )
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")


# PolicyEngine 4.18.9 certifies its bundled manifest at PE-US 1.752.2.
# Keep the in-repo oracle runner on that certified pair so PE outputs are
# reproducible across environments; bump both together when refreshing the
# oracle (stale pins mean we validate against superseded PE tables — the CO
# TANF grant standards diverged exactly this way at 1.700.0). The
# axiom-encode subprocess runners above keep their own pins because they are
# validating the encoder stack.
_PE_ORACLE_PINS = (
    "policyengine==4.18.9",
    "policyengine-us==1.752.2",
    "policyengine-core==3.28.0",
)

def _taxsim_pin_version() -> str:
    """The pinned policyengine-taxsim version, from taxsim_pins.json.

    adapters/taxsim/taxsim_pins.json is the single source of truth for the
    TAXSIM oracle identity. Every policyengine-taxsim version this script
    installs must come from it — a second versioned literal is exactly how
    #266 happened (a stale 2.21.2 here silently regenerated four suites at
    2024 law while the rest of the repo pinned 2.30.0).
    """
    from axiom_oracles.adapters.taxsim import pins

    return pins.pinned_version()


def _taxsim_pin_profile(params: dict) -> str:
    """The TAXSIM binary pin profile for a suite run.

    Precedence (axiom_oracles.adapters.taxsim.pins.active_profile):
    $AXIOM_TAXSIM_PIN_PROFILE > the suite's
    ``runner.parameters.taxsim_pin_profile`` > the pin file's
    ``default_profile``. The resolved name is passed to the CLI explicitly.
    """
    from axiom_oracles.adapters.taxsim import pins

    return pins.active_profile_name(suite_parameters=params)


def _taxsim_oracle_identity(output: Path) -> dict:
    """TAXSIM keys for ``provenance.oracle``, lifted from the written report.

    ``policyengine_taxsim`` is the pinned package version the runner
    installs. ``taxsim_binaries`` is the report's
    ``engine_identity.taxsim.binaries``: the path, SHA-256, build stamp
    (embedded and printed), platform and row count of each TAXSIM binary
    the run executed. ``taxsim_pin_profile`` is the report's
    ``engine_identity.taxsim.pin_profile``, the profile that selected those
    binaries. A report without that block (written before it existed)
    records the version only.
    """
    identity: dict = {"policyengine_taxsim": _taxsim_pin_version()}
    try:
        report = json.loads(output.read_text())
    except (OSError, json.JSONDecodeError):
        return identity
    taxsim = (
        (report.get("engine_identity") or {}).get("taxsim")
        if isinstance(report, dict)
        else None
    )
    if isinstance(taxsim, dict) and taxsim.get("binaries"):
        identity["taxsim_pin_profile"] = taxsim.get("pin_profile")
        identity["taxsim_binaries"] = [dict(item) for item in taxsim["binaries"]]
    return identity


def _require_taxsim_law_year(
    period: object, suite: str, params: dict | None = None
) -> None:
    """Stop before building anything when TAXSIM rejects the law year here.

    With ``params`` (an axiom-oracles compare), checks the binaries the
    suite's pin profile resolves on this platform, the only ones the CLI's
    runner executes. Without it (the state generator, which runs the wheel's
    bundled binary), checks the pinned bundled binary for this platform
    (what ``--with policyengine-taxsim==<pin>`` installs into the run's
    environment), not whatever this script's own venv holds.
    """
    from axiom_oracles.adapters.taxsim import pins

    try:
        year = int(str(period).split("-", 1)[0])
    except ValueError as exc:
        raise SystemExit(
            f"{suite}: period {period!r} does not start with a law year"
        ) from exc
    try:
        if params is not None:
            pins.require_profile_law_years(
                [year], profile=_taxsim_pin_profile(params)
            )
        else:
            pins.require_law_years([year], use_installed=False)
    except (pins.TaxsimLawYearError, pins.TaxsimPinError) as exc:
        raise SystemExit(f"{suite}: {exc}") from exc


def _resolve_pe_oracle_pins(params: dict) -> tuple[str, str, str]:
    """PE oracle pins for an in-repo compare, honoring per-comparison overrides.

    Defaults to ``_PE_ORACLE_PINS`` (the certified in-repo pair) so every other
    suite is unaffected; a comparison that must validate against a newer oracle
    (e.g. ssi-ecps against the us-pe universe pin policyengine-us 1.767.3) sets
    ``policyengine_version`` / ``policyengine_us_version`` /
    ``policyengine_core_version`` in its config.
    """
    meta = params.get("policyengine_version")
    us = params.get("policyengine_us_version")
    core = params.get("policyengine_core_version")
    return (
        f"policyengine=={meta}" if meta else _PE_ORACLE_PINS[0],
        f"policyengine-us=={us}" if us else _PE_ORACLE_PINS[1],
        f"policyengine-core=={core}" if core else _PE_ORACLE_PINS[2],
    )


# Transitive dependencies the pinned PolicyEngine-US wheels leave floating.
# Every oracle pin (1.700.0 through 1.784.4) declares ``spm-calculator>=0.2.0``
# but imports ``spm_calculator.geoadj``, which spm-calculator 1.0.0
# (2026-09-11) removed. Unpinned, ``uv run --with`` resolves 1.0.x,
# PolicyEngine-US fails to import, and the Microcosm loader reports "Install the
# US PolicyEngine extra". Pin the version uv.lock resolves; tests keep this,
# the ``policyengine`` extra and scripts/debug_policyengine_env.py in step.
_PE_US_COMPANION_PINS = ("spm-calculator==0.3.1",)


def _pe_oracle_with_args(pins) -> list[str]:
    """``uv run --with`` arguments for PE oracle pins plus their companions.

    A pin PyPI's index no longer lists installs from the verified hashed-URL
    file recorded in axiom_oracles/pinned_artifacts.py, so the run keeps the
    exact release it pins (or fails naming the file that stopped downloading).

    Every ``--no-project`` overlay that installs these passes ``--isolated``.
    Without it, uv satisfies the overlay's unpinned transitive dependencies
    from this checkout's ``.venv`` when one exists (CI's legs have one), so
    numpy, pandas and the like differed by working directory. The snap-ecps
    run (``_run_axiom_encode_snap_ecps_compare``) is the exception: it runs in
    axiom-encode's project environment (``uv run --directory``), so what this
    list leaves unpinned, policyengine-core included, comes from that
    project's own dependencies and lock.
    """
    return pinned_artifacts.with_args((*pins, *_PE_US_COMPANION_PINS))


# PolicyEngine prunes old policyengine-us releases from PyPI (1.705.1 and
# 1.729.0 were gone by 2026-10-14). A pruned release with a recorded hashed
# URL installs from axiom_oracles/pinned_artifacts.py through the version pin;
# a suite can instead pin its oracle to the release commit. Only GitHub's
# archive of a full 40-hex commit is
# accepted: a branch, tag or short SHA could move under the version label.
_PE_US_SOURCE_RE = re.compile(
    r"https://github\.com/PolicyEngine/policyengine-us/archive/[0-9a-f]{40}\.tar\.gz"
)


def _policyengine_us_source_requirement(source: str) -> str:
    """PEP 508 direct reference for a commit-pinned policyengine-us source."""
    if not isinstance(source, str) or not _PE_US_SOURCE_RE.fullmatch(source):
        raise SystemExit(
            "policyengine_us_source must be "
            "https://github.com/PolicyEngine/policyengine-us/archive/<40-hex "
            f"commit>.tar.gz; got {source!r}"
        )
    return f"policyengine-us @ {source}"


def _require_installed_policyengine_us_version(
    uv_prefix: list[str], expected: str
) -> None:
    """Fail unless the environment ``uv_prefix`` builds holds ``expected``."""
    result = subprocess.run(
        [
            *uv_prefix,
            "python",
            "-c",
            "from importlib.metadata import version; "
            "print(version('policyengine-us'))",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    installed = result.stdout.strip().splitlines()[-1] if result.stdout else ""
    if installed != str(expected):
        raise SystemExit(
            f"policyengine_us_source installs policyengine-us {installed!r}, "
            f"but the suite labels its oracle {expected!r}; refusing to run"
        )

# The compare and sanity subprocesses share this import shim — extracted to
# module scope so `_run_sanity` can reuse it. With _PE_ORACLE_PINS it should not
# need to bypass certification, but the shim keeps policyengine.us import
# behavior stable for the local CLI.
_PE_CERT_OVERRIDE = """
import json, os, sys
from importlib.metadata import version as _dist_version
from pathlib import Path

_runtime_engine_versions = {
    'policyengine': _dist_version('policyengine'),
    'policyengine_core': _dist_version('policyengine-core'),
    'policyengine_us': _dist_version('policyengine-us'),
}
os.environ['POLICYENGINE_SKIP_COUNTRY_IMPORTS'] = '1'
try:
    import policyengine
    import policyengine.provenance.manifest as _m

    def _allow_local_oracle_data(
        country_id, runtime_model_version, runtime_data_build_fingerprint=None
    ):
        return _m.DataCertification(
            compatibility_basis='axiom_oracle_local_policyengine_us_override',
            certified_for_model_version=runtime_model_version,
            data_build_fingerprint=runtime_data_build_fingerprint,
            certified_by='axiom-oracles run_comparison.py',
        )

    _m.certify_data_release_compatibility = _allow_local_oracle_data
    try:
        import policyengine.tax_benefit_models.common.model_version as _mv
        _mv.certify_data_release_compatibility = _allow_local_oracle_data
    except ImportError:
        pass
except ImportError:
    pass

os.environ.pop('POLICYENGINE_SKIP_COUNTRY_IMPORTS', None)
try:
    import policyengine
    from policyengine.tax_benefit_models import us as _us
    policyengine.us = _us
except Exception:
    pass

from axiom_oracles.cli import cli as _cli
_cli(sys.argv[1:], standalone_mode=False)
if '--output' in sys.argv:
    _output = Path(sys.argv[sys.argv.index('--output') + 1])
    _report = json.loads(_output.read_text())
    _report.setdefault('engines', {}).setdefault('versions', {}).update(
        _runtime_engine_versions
    )
    _output.write_text(json.dumps(_report, indent=2, sort_keys=True) + '\\n')
"""


def _concept_args(params: dict) -> list[str]:
    """Build `--concept <id>` repetitions from the comparison config.

    Accepts either ``concept: <id>`` (legacy single-string form) or
    ``concepts: [<id>, ...]`` for comparisons that span more than one
    output (e.g. SNAP eligibility AND benefit amount). The compare CLI's
    ``--concept`` option is ``multiple=True``, so we just repeat the
    flag once per concept."""

    concepts: list[str] = []
    raw_list = params.get("concepts")
    if isinstance(raw_list, list):
        concepts.extend(str(item) for item in raw_list if item)
    single = params.get("concept")
    if isinstance(single, str) and single:
        concepts.append(single)
    if not concepts:
        raise SystemExit(
            "comparison config must declare either `concept:` (single) "
            "or `concepts:` (list) under runner.parameters"
        )
    args: list[str] = []
    for concept in dict.fromkeys(map(canonical_concept_id, concepts)):
        args.extend(["--concept", concept])
    return args


def _run_axiom_oracles_compare(runner: dict, output: Path) -> None:
    """`axiom_oracles.cli compare <left> <right>` (in-repo CLI).

    Runs via `uv run --python <parameters.python|3.14>` against pinned
    PolicyEngine versions so PE 4.11.0's pydantic-based models load cleanly.
    Mirrors the `axiom-encode-tax-ecps-compare` runner's environment; a suite
    whose engine stack needs a different interpreter can pin `python:` in its
    parameters.

    A `population: synthetic` comparison must name its registered case suite
    in `case_suite:`, forwarded as `--suite`. The CLI's `--suite` defaults to
    `auto`, which resolves to nyc-synthetic for every engine pair, so an
    omitted suite would silently compare the wrong cases. `suite:` stays the
    report label (`--report-suite`).
    """
    axiom_rules_repo = _resolve_path(runner["axiom_rules_repo"], "axiom_rules_repo")
    params = runner["parameters"]
    population = str(params.get("population", "enhanced-cps"))
    case_suite = params.get("case_suite")
    if population == "synthetic" and not case_suite:
        raise SystemExit(
            "population: synthetic comparisons must declare `case_suite:` "
            "(the registered axiom_oracles suite to load); without it the "
            "compare CLI falls back to nyc-synthetic"
        )
    if case_suite and population != "synthetic":
        raise SystemExit(
            f"`case_suite: {case_suite}` only applies to population: "
            f"synthetic, not {population!r}"
        )
    pe_pins = _resolve_pe_oracle_pins(params)
    engines = {str(params.get("left", "")), str(params.get("right", ""))}
    # A pure oracle-vs-oracle comparison (e.g. taxcalc vs policyengine) has no
    # Axiom side, so it needs neither a built engine binary nor a composed
    # program — skip the Rust dependency entirely rather than force a build.
    uses_axiom = "axiom" in engines
    # A taxsim-csv suite without a period keeps each row's own law year; the
    # runner checks every batch's years against its binary instead.
    keeps_row_years = params.get("population") == "taxsim-csv" and params.get(
        "period"
    ) in (None, "")
    if "taxsim" in engines and not keeps_row_years:
        _require_taxsim_law_year(
            params["period"], params.get("suite") or "compare", params
        )
    compiled_program_sha: str | None = None
    if uses_axiom:
        runner["_engine_receipt"] = _ensure_engine_binary(axiom_rules_repo, kind="release")
        compiled_program_sha = _ensure_composed_axiom_program(params, axiom_rules_repo)
    # Tax-Calculator is an optional extra; install its pin into the isolated
    # `uv run` when either side is the taxcalc adapter. Without an explicit
    # numba floor the resolver satisfies taxcalc's numba requirement with the
    # ancient sdist-only numba 0.53.1, whose build fails on any current
    # Python — modern numba wheels resolve fine alongside the PE pins (#296).
    taxcalc_pins = ("taxcalc==6.7.1", "numba>=0.60") if "taxcalc" in engines else ()
    # TAXSIM ships as policyengine-taxsim, which bundles the pinned NBER
    # binary (adapters/taxsim/taxsim_pins.json records its identity).
    taxsim_pins = (
        (f"policyengine-taxsim=={_taxsim_pin_version()}",)
        if "taxsim" in engines
        else ()
    )
    taxsim_csv_args = _taxsim_csv_cli_args(params, population)
    # A taxsim-csv suite without `period` keeps each row's own tax year; with
    # it, the CLI overrides every row's year (one file, one law year per run).
    period_args = (
        []
        if population == "taxsim-csv" and params.get("period") is None
        else ["--period", str(params["period"])]
    )
    cmd = [
        "uv",
        "run",
        "--python",
        str(params.get("python", "3.14")),
        "--no-project",
        "--isolated",
        "--with-editable",
        str(REPO_ROOT),
        *_pe_oracle_with_args(pe_pins),
        *(arg for pin in taxcalc_pins for arg in ("--with", pin)),
        *pinned_artifacts.with_args(taxsim_pins),
        "python",
        "-c",
        _PE_CERT_OVERRIDE,
        "compare",
        params["left"],
        params["right"],
        "--population",
        population,
        *(["--suite", str(case_suite)] if case_suite else []),
        *taxsim_csv_args,
        "--sample-size",
        str(params.get("sample_size", 1000)),
        *period_args,
        *(["--report-suite", str(params["suite"])] if params.get("suite") else []),
        *(["--include-components"] if params.get("include_components") else []),
        *_concept_args(params),
        *(
            [
                "--axiom-engine-binary",
                str(axiom_rules_repo / "target" / "release" / "axiom-rules-engine"),
            ]
            if uses_axiom
            else []
        ),
        "--output",
        str(output),
    ]
    if "taxsim" in engines:
        cmd.extend(["--taxsim-pin-profile", _taxsim_pin_profile(params)])
    # Tri-state: absent keeps the CLI's case-count default; an explicit false
    # must reach the CLI, or a small synthetic suite silently gets full
    # evidence anyway.
    if params.get("include_case_inputs") is True:
        cmd.append("--include-case-inputs")
    elif params.get("include_case_inputs") is False:
        cmd.append("--no-include-case-inputs")
    if params.get("comparison_batch_size"):
        comparison_batch_size = params["comparison_batch_size"]
    elif any(
        canonical_concept_id(concept) in (Concepts.SNAP_ELIGIBLE, Concepts.SNAP_BENEFIT)
        or concept.endswith(("#snap_eligible", "#snap_benefit"))
        for concept in params.get("concepts", [])
    ):
        comparison_batch_size = 100
    else:
        comparison_batch_size = None
    if comparison_batch_size is not None:
        cmd.extend(["--comparison-batch-size", str(comparison_batch_size)])
    if params.get("axiom_compiled_program"):
        compiled_program = (
            _expand_path(params["axiom_compiled_program"])
            if params.get("axiom_program")
            else _resolve_path(
                params["axiom_compiled_program"],
                "axiom_compiled_program",
            )
        )
        cmd.extend([
            "--axiom-compiled-program",
            str(compiled_program),
        ])
        compiled_sha = params.get("axiom_compiled_program_sha256") or compiled_program_sha
        if compiled_sha:
            cmd.extend(["--axiom-compiled-program-sha256", str(compiled_sha)])
    if params.get("jurisdiction_fips"):
        cmd.extend(["--jurisdiction-fips", str(params["jurisdiction_fips"])])
    if params.get("ecps_dataset"):
        # Population dataset override (path or hf:// URL) — e.g. the certified
        # Microcosm US artifact instead of the enhanced CPS.
        cmd.extend(["--ecps-dataset", str(params["ecps_dataset"])])
    env = dict(os.environ)
    roots_env = params.get("axiom_rulespec_repo_roots")
    if roots_env:
        base_roots = [
            str(_resolve_path(part, "axiom_rulespec_repo_roots"))
            for part in str(roots_env).split(os.pathsep)
            if part
        ]
        env["AXIOM_RULESPEC_REPO_ROOTS"] = _rulespec_repo_roots_env(base_roots)
        # The runner's root fallback consults the singular AXIOM_RULESPEC_ROOT
        # first; an ambient developer export would silently override the
        # suite's declared roots. The suite pin is authoritative here.
        env.pop("AXIOM_RULESPEC_ROOT", None)
    subprocess.run(cmd, check=True, cwd=REPO_ROOT, env=env)


def _taxsim_csv_cli_args(params: dict, population: str) -> list[str]:
    """``--taxsim-csv*`` flags for a suite's ``taxsim_csv`` parameter block.

    A ``population: taxsim-csv`` suite must declare::

        taxsim_csv:
          path: $HOME/.../cps_households.csv   # env/~ expanded
          sha256: <64 hex>                     # the CLI fails closed on mismatch
          origin:                              # optional provenance
            repo: PolicyEngine/policyengine-taxsim
            commit: <git sha>
            path: cps_households.csv
          allow_unknown_columns: false         # optional

    The sha256 is mandatory for registered suites: a committed report must name
    the exact file it scored. The block is rejected on any other population.
    """
    block = params.get("taxsim_csv")
    if population != "taxsim-csv":
        if block is not None:
            raise SystemExit(
                "`taxsim_csv` parameters apply only to `population: taxsim-csv`"
            )
        return []
    if not isinstance(block, dict) or not block.get("path"):
        raise SystemExit(
            "`population: taxsim-csv` comparisons must declare "
            "`taxsim_csv: {path, sha256}` under runner.parameters"
        )
    unknown = set(block) - {"path", "sha256", "origin", "allow_unknown_columns"}
    if unknown:
        raise SystemExit(f"unknown `taxsim_csv` keys: {sorted(unknown)}")
    if not block.get("sha256"):
        raise SystemExit(
            "`taxsim_csv.sha256` is required: a registered suite must pin the "
            "exact TAXSIM input file it scores"
        )
    raw_csv_path = Path(os.path.expandvars(os.path.expanduser(str(block["path"]))))
    if not raw_csv_path.is_absolute():
        raw_csv_path = Path.cwd() / raw_csv_path
    # Preserve the final path component without resolving symlinks so
    # read_taxsim_csv's O_NOFOLLOW check still catches a symlinked CSV.
    csv_path_no_deref = (
        raw_csv_path.parent.resolve() / raw_csv_path.name
        if raw_csv_path.name
        else raw_csv_path
    )
    args = [
        "--taxsim-csv",
        str(csv_path_no_deref),
        "--taxsim-csv-sha256",
        str(block["sha256"]),
    ]
    origin = block.get("origin")
    if origin is not None:
        if not isinstance(origin, dict) or set(origin) != {"repo", "commit", "path"}:
            raise SystemExit(
                "`taxsim_csv.origin` must be a mapping with exactly repo, commit, "
                "and path"
            )
        args.extend(
            [
                "--taxsim-csv-origin",
                f"{origin['repo']}@{origin['commit']}:{origin['path']}",
            ]
        )
    if block.get("allow_unknown_columns"):
        args.append("--taxsim-csv-allow-unknown-columns")
    return args


def _ensure_composed_axiom_program(params: dict, axiom_rules_repo: Path) -> str | None:
    """Compose/compile a program artifact when the comparison config declares one.

    Dashboard comparisons consume compiled artifacts, but `/tmp` artifacts are
    intentionally disposable. This hook keeps state SNAP dashboard regeneration
    reproducible from the declarative `axiom-programs` spec instead of relying
    on a prior manual compose step.
    """
    program_ref = params.get("axiom_program")
    if not program_ref:
        return None
    compiled_ref = params.get("axiom_compiled_program")
    if not compiled_ref:
        raise SystemExit(
            "`axiom_program` comparisons must also declare "
            "`axiom_compiled_program`."
        )

    compose_binary = _resolve_path(
        params.get(
            "axiom_compose_binary",
            "$HOME/axiom-compose/.venv/bin/axiom-compose",
        ),
        "axiom_compose_binary",
    )
    program_path = _resolve_path(program_ref, "axiom_program")
    composed_path = _expand_path(
        params.get(
            "axiom_composed_program",
            str(_expand_path(compiled_ref).with_suffix(".composed.yaml")),
        )
    )
    compiled_path = _expand_path(compiled_ref)
    composed_path.parent.mkdir(parents=True, exist_ok=True)
    compiled_path.parent.mkdir(parents=True, exist_ok=True)

    roots = _checked_compose_roots(params)
    compose_cmd = [str(compose_binary), str(program_path)]
    for root in roots:
        compose_cmd.extend(["--rulespec-root", str(root)])
    compose_cmd.extend(["-o", str(composed_path)])
    subprocess.run(compose_cmd, check=True, cwd=REPO_ROOT)

    compile_env = dict(os.environ)
    roots_env = params.get("axiom_rulespec_repo_roots")
    expanded_roots_env = [
        _expand_path(part)
        for part in str(roots_env or "").split(os.pathsep)
        if part
    ]
    if expanded_roots_env:
        compile_env["AXIOM_RULESPEC_REPO_ROOTS"] = _rulespec_repo_roots_env(
            [str(path) for path in expanded_roots_env]
        )
        # Suite-declared roots are authoritative over an ambient singular
        # export (the runner fallback reads AXIOM_RULESPEC_ROOT first).
        compile_env.pop("AXIOM_RULESPEC_ROOT", None)
    elif "AXIOM_RULESPEC_REPO_ROOTS" not in compile_env and roots:
        compile_env["AXIOM_RULESPEC_REPO_ROOTS"] = _rulespec_repo_roots_env(
            [str(root.parent) for root in roots]
        )

    # Post-hard-cut engines compile compose output via compile-composed with
    # explicit --rulespec-root flags naming staged pure rulespec-<cc> roots;
    # older engines fall back to the legacy env-resolved `compile` inside
    # compile_with_engine (#296).
    from axiom_oracles.engine_compat import (
        compile_with_engine,
        explicit_engine_roots,
        import_prefixes,
        jurisdictions_by_root,
        stage_pure_root,
    )

    root_candidates: list[Path] = list(roots)
    if expanded_roots_env:
        root_candidates.extend(expanded_roots_env)
    engine_roots = explicit_engine_roots(root_candidates, strict=True)
    composed_doc: dict = {}
    try:
        composed_doc = yaml.safe_load(composed_path.read_text()) or {}
    except (OSError, yaml.YAMLError):
        composed_doc = {}
    jurisdictions = import_prefixes(
        [e for e in (composed_doc.get("imports") or []) if isinstance(e, str)]
    )
    staged_roots: list[Path] = []
    if engine_roots and jurisdictions:
        stage_dir = Path(tempfile.mkdtemp(prefix="composed-roots."))
        staged_roots = [
            stage_pure_root(root, held, stage_dir)
            for root, held in jurisdictions_by_root(engine_roots, jurisdictions)
        ]
    engine_binary = axiom_rules_repo / "target" / "release" / "axiom-rules-engine"
    from axiom_oracles.engine_identity import (
        EngineIdentityError,
        artifact_sha256,
        has_binding_receipt,
        require_verified_engine_receipt,
    )

    before_receipt = (
        require_verified_engine_receipt(engine_binary)
        if engine_binary.exists() or has_binding_receipt(engine_binary)
        else None
    )
    compile_with_engine(
        engine_binary,
        composed_path,
        compiled_path,
        roots=staged_roots or engine_roots,
        composed=(composed_doc.get("module") or {}).get("kind") == "composition",
        env=compile_env,
    )
    if before_receipt is not None:
        after_receipt = require_verified_engine_receipt(engine_binary)
        if (
            after_receipt["binary_sha256"] != before_receipt["binary_sha256"]
            or after_receipt.get("commit") != before_receipt.get("commit")
        ):
            raise EngineIdentityError(
                "Axiom engine changed while compiling composed program"
            )
    if compiled_path.is_file():
        return artifact_sha256(compiled_path)
    return None


def _run_euromod_synthetic_compare(runner: dict, output: Path) -> None:
    """Synthetic EUROMOD-platform (UKMOD/EUROMOD) suite vs Axiom RuleSpec.

    Runs ``axiom_oracles.cli compare euromod axiom --population synthetic
    --suite <name>`` against a locally available EUROMOD-platform model. The
    engine (``EM_Executable.dll``) is x64-only and needs the ``euromod``
    connector plus a .NET runtime, and the model checkout is not present on
    the shared CI runner, so this runner **skips gracefully** when the model
    root or ``EUROMOD_PYTHON`` is unavailable: it re-emits the committed
    dashboard report as the run output, and the publisher leaves the committed
    copy byte-for-byte unchanged (``_write_dashboard_report``). Because the CI
    legs never have the model, every suite of this type declares
    ``ci: manual``. The suites are regenerated locally
    (``scripts/regenerate_euromod_uk.sh``, ``scripts/regenerate_euromod_dk.sh``,
    or a supervised run) where the model and x64 runtime exist; that
    regeneration is the source of the committed numbers.
    """
    params = runner["parameters"]
    model_root_raw = params.get("euromod_model_root") or os.environ.get(
        "EUROMOD_MODEL_ROOT", ""
    )
    model_root = _expand_path(model_root_raw) if model_root_raw else None
    euromod_python = os.environ.get("EUROMOD_PYTHON")

    if model_root is None or not model_root.exists() or not euromod_python:
        reason = (
            "EUROMOD model root unavailable"
            if (model_root is None or not model_root.exists())
            else "EUROMOD_PYTHON unset"
        )
        # Re-emits must never be stamped fresh: with rulespec checkouts now
        # materialized in CI, resolving any configured root would relabel
        # skipped numbers with current SHAs (#296 review).
        runner["_reemitted_report"] = True
        committed = DASHBOARD_DATA_DIR / runner.get("dashboard_filename", "")
        dashboard_filename = params.get("dashboard_filename")
        if dashboard_filename:
            committed = DASHBOARD_DATA_DIR / dashboard_filename
        print(
            f"EUROMOD-platform model not runnable here ({reason}); "
            "re-emitting the committed dashboard report. Regenerate locally "
            "with scripts/regenerate_euromod_uk.sh."
        )
        if committed.exists():
            output.write_text(committed.read_text())
        else:
            output.write_text(
                json.dumps(
                    {
                        "schema_version": "axiom.comparison_report.v2",
                        "suite": params.get("suite", "unknown"),
                        "population": "synthetic",
                        "case_count": 0,
                        "engines": {"left": "euromod", "right": "axiom"},
                        "aggregates": [],
                        "cases": [],
                        "mismatches": [],
                        "concepts": [],
                        "errors": [f"skipped: {reason}"],
                        "locales": [],
                        "scope": None,
                    },
                    indent=2,
                    sort_keys=True,
                )
            )
        return

    axiom_rules_repo = _resolve_path(runner["axiom_rules_repo"], "axiom_rules_repo")
    runner["_engine_receipt"] = _ensure_engine_binary(axiom_rules_repo, kind="release")
    cmd = [
        "uv",
        "run",
        "--python",
        "3.14",
        "--no-project",
        "--with-editable",
        str(REPO_ROOT),
        "python",
        "-m",
        "axiom_oracles.cli",
        "compare",
        "euromod",
        "axiom",
        "--population",
        "synthetic",
        "--suite",
        str(params["suite"]),
        "--report-suite",
        str(params.get("report_suite", params["suite"])),
        "--sample-size",
        str(params.get("sample_size", 0)),
        "--period",
        str(params["period"]),
        "--axiom-engine-binary",
        str(axiom_rules_repo / "target" / "release" / "axiom-rules-engine"),
        "--output",
        str(output),
    ]
    # Cross-engine batch isolation is the adapter's job: the worker loads the
    # model once per batch but runs every household as its own engine run, so
    # results are batch-size/order/composition-independent by construction
    # (EUROMOD-platform spines consume fixed-seed random draws per household
    # in dataset order — the retired batch-position contamination). Configs
    # therefore no longer pin `comparison_batch_size`; the passthrough stays
    # for report-accumulation sizing. Stochastic take-up instruments (UKMOD
    # UC/Pension Credit) now record their solo-draw realization every run —
    # deterministic, but not the statutory entitlement where the solo draw
    # marks non-take; `euromod_constant_overrides` can force take-up rates to
    # 1.0 where a suite wants statutory values.
    comparison_batch_size = params.get("comparison_batch_size")
    if comparison_batch_size is not None:
        cmd.extend(["--comparison-batch-size", str(comparison_batch_size)])
    env = dict(os.environ)
    env["EUROMOD_MODEL_ROOT"] = str(model_root)
    env["EUROMOD_COUNTRY"] = str(params.get("euromod_country", "UK"))
    env["EUROMOD_SYSTEM"] = str(params.get("euromod_system", "UK_2026"))
    env["EUROMOD_DATASET"] = str(params.get("euromod_dataset", "training_data"))
    # EUROMOD releases gate content on real dataset-configuration names; the BE
    # spine templates its input rows from the bundled BE_training_data schema
    # while running under the real BE_2024_c1_2015_03_e2 configuration name (the
    # dataset-name gating workaround; no licensed microdata is read).
    template_dataset = params.get("euromod_template_dataset")
    if template_dataset:
        env["EUROMOD_TEMPLATE_DATASET"] = str(template_dataset)
    country_code = params.get("euromod_country_code")
    if country_code is not None:
        env["EUROMOD_COUNTRY_CODE"] = str(country_code)
    policy_switches = params.get("euromod_policy_switch_overrides")
    if policy_switches:
        env["EUROMOD_POLICY_SWITCHES"] = str(policy_switches)
    constant_overrides = params.get("euromod_constant_overrides")
    if constant_overrides:
        env["EUROMOD_CONSTANT_OVERRIDES"] = str(constant_overrides)
    annualize_outputs = params.get("euromod_annualize_outputs")
    if annualize_outputs is not None:
        env["EUROMOD_ANNUALIZE_OUTPUTS"] = str(annualize_outputs)
    extra_columns = params.get("euromod_extra_columns")
    if extra_columns:
        if not isinstance(extra_columns, list):
            raise SystemExit("euromod_extra_columns must be a list")
        env["EUROMOD_EXTRA_COLUMNS"] = ",".join(str(name) for name in extra_columns)
    roots_env = params.get("axiom_rulespec_repo_roots")
    if roots_env:
        env["AXIOM_RULESPEC_REPO_ROOTS"] = _rulespec_repo_roots_env(
            [str(_expand_path(roots_env))]
        )
        # Suite-declared roots are authoritative over an ambient singular
        # export (the runner fallback reads AXIOM_RULESPEC_ROOT first).
        env.pop("AXIOM_RULESPEC_ROOT", None)
    subprocess.run(cmd, check=True, cwd=REPO_ROOT, env=env)


def _gettsim_synthetic_skip_reason(
    params: dict,
) -> tuple[str | None, Path | None]:
    """Return the unavailable-runtime reason and resolved DE model root."""

    model_root_raw = params.get("euromod_model_root") or os.environ.get(
        "EUROMOD_MODEL_ROOT_DE", ""
    )
    model_root = _expand_path(model_root_raw) if model_root_raw else None
    if model_root is None or not model_root.exists():
        return "EUROMOD model root unavailable", model_root
    if not os.environ.get("EUROMOD_PYTHON"):
        return "EUROMOD_PYTHON unset", model_root

    from axiom_oracles.adapters.gettsim import (
        GettsimNotInstalledError,
        gettsim_version,
    )

    try:
        gettsim_version()
    except GettsimNotInstalledError as exc:
        return f"GETTSIM unavailable ({type(exc).__name__}: {exc})", model_root
    return None, model_root


def _reemit_gettsim_synthetic_report(
    params: dict,
    output: Path,
    reason: str,
) -> None:
    """Re-emit the committed direct-oracle report on engine-less runners."""

    dashboard_filename = str(params.get("dashboard_filename", ""))
    committed = DASHBOARD_DATA_DIR / dashboard_filename
    print(
        f"Germany dual-oracle engines not runnable here ({reason}); "
        "re-emitting the committed dashboard report."
    )
    if dashboard_filename and committed.exists():
        output.write_text(committed.read_text())
        return

    euromod_unavailable = reason.startswith("EUROMOD")
    unavailable_side = "left" if euromod_unavailable else "right"
    unavailable_engine = "euromod" if euromod_unavailable else "gettsim"
    error = {
        "case_id": None,
        "side": unavailable_side,
        "engine": unavailable_engine,
        "error": f"skipped: {reason}",
    }
    output.write_text(
        json.dumps(
            {
                "schema_version": "axiom.comparison_report.v2",
                "suite": params.get("suite", "de-worker-dual-oracle"),
                "population": "synthetic",
                "engines": {"left": "euromod", "right": "gettsim"},
                "locales": ["DE"],
                "scope": {"type": "country", "geoid": "DE"},
                "concepts": [],
                "case_count": 0,
                "summary": {
                    "match_count": 0,
                    "mismatch_count": 0,
                    "comparison_count": 0,
                    "weighted": {
                        "comparison_weight": 0,
                        "match_weight": 0,
                        "mismatch_weight": 0,
                        "match_rate": 0,
                    },
                    "mismatches_by_concept": [],
                    "mismatches_by_kind": [],
                    "mismatches_by_scenario": [],
                    "error_count": 1,
                    "errors_by_engine": {unavailable_engine: 1},
                },
                "aggregates": [],
                "mismatches": [],
                "errors": [error],
                "cases": [],
            },
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )


def _run_gettsim_synthetic_compare(runner: dict, output: Path) -> None:
    """Direct EUROMOD DE_2025 ↔ GETTSIM synthetic household comparison.

    The host interpreter supplies GETTSIM; EUROMOD continues to execute through
    the existing x64 ``EUROMOD_PYTHON`` subprocess adapter. Like the established
    EUROMOD synthetic runner, an engine-less CI host re-emits the committed
    dashboard report rather than turning optional local runtimes into failures.
    """

    from axiom_oracles.adapters.euromod import EuromodPlatformRunner
    from axiom_oracles.adapters.gettsim import GettsimCase, GettsimRunner
    from axiom_oracles.comparison.comparator import Comparator
    from axiom_oracles.comparison.mappings import comparable_mappings
    from axiom_oracles.comparison.report import build_comparison_report
    from axiom_oracles.core.results import EngineResult
    from axiom_oracles.suites import load_suite
    from axiom_oracles.suites.de_worker import (
        DE_GETTSIM_TARGETS,
        reduce_gettsim_household_values,
    )

    params = runner["parameters"]
    skip_reason, model_root = _gettsim_synthetic_skip_reason(params)
    if skip_reason is not None or model_root is None:
        # See the euromod runner: re-emits must never be stamped fresh.
        runner["_reemitted_report"] = True
        _reemit_gettsim_synthetic_report(
            params,
            output,
            skip_reason or "EUROMOD model root unavailable",
        )
        return

    cases = load_suite(str(params["suite"]))
    sample_size = int(params.get("sample_size", 0) or 0)
    if sample_size > 0:
        cases = cases[:sample_size]
    locales = {case.locale for case in cases if case.locale}
    scope = cases[0].scope if cases else None
    selected_concepts = set(params.get("concepts") or ()) or {
        output_id for case in cases for output_id in case.outputs
    }
    if params.get("concepts"):
        cases = [
            replace(case, outputs=tuple(params["concepts"])) for case in cases
        ]
    mappings = comparable_mappings(
        "euromod",
        "gettsim",
        locales=locales,
        scope=scope,
        concepts=selected_concepts,
    )
    if not mappings:
        raise RuntimeError("Germany dual-oracle suite selected no comparable mappings")

    euromod_variables = list(
        dict.fromkeys(
            target
            for mapping in mappings
            for target in [mapping.target_for_engine("euromod")]
            if isinstance(target, str)
        )
    )
    euromod = EuromodPlatformRunner(
        model_root=model_root,
        country=str(params.get("euromod_country", "DE")),
        system=str(params.get("euromod_system", "DE_2025")),
        dataset=str(params.get("euromod_dataset", "DE_2024_b1_2015_03_e2")),
        template_dataset=str(
            params.get("euromod_template_dataset", "DE_training_data")
        ),
        extra_columns=tuple(params.get("euromod_extra_columns") or ("drgn1",)),
        python_executable=os.environ["EUROMOD_PYTHON"],
    )
    euromod_results = euromod.run_cases(cases, variables=euromod_variables)

    gettsim = GettsimRunner(
        policy_date_str=str(params.get("gettsim_policy_date", "2025-06-30")),
    )
    gettsim_results: list[EngineResult] = []
    for case in cases:
        try:
            gettsim_case = GettsimCase.from_mapping(case.metadata["gettsim_case"])
            raw = gettsim.run_case(gettsim_case, DE_GETTSIM_TARGETS)
            gettsim_results.append(
                EngineResult(
                    engine="gettsim",
                    household_id=case.case_id,
                    values=reduce_gettsim_household_values(raw.values),
                    raw=raw,
                )
            )
        except Exception as exc:
            gettsim_results.append(
                EngineResult(
                    engine="gettsim",
                    household_id=case.case_id,
                    values={},
                    errors=(f"{type(exc).__name__}: {exc}",),
                )
            )

    comparisons = Comparator(mappings).compare(euromod_results, gettsim_results)
    report = build_comparison_report(
        suite_name=str(params["suite"]),
        population="synthetic",
        locales=locales,
        scope=scope,
        cases=cases,
        mappings=mappings,
        comparisons=comparisons,
    )
    report["engine_metadata"] = {
        "euromod": {
            "country": euromod.country,
            "system": euromod.system,
            "dataset": euromod.dataset,
            "template_dataset": euromod.template_dataset,
            "extra_columns": list(euromod.extra_columns),
        },
        "gettsim": gettsim.run_metadata(),
    }
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")


def _resolve_state_income_tax_grid_repos(
    params: dict | None = None,
    *,
    grid: str = "state income-tax grid",
) -> tuple[Path, Path]:
    """Resolve and verify the exact clean repos used by the state grid.

    rulespec-us resolution order: the ``RULESPEC_US_REPO`` environment
    variable (explicit operator intent), then the suite YAML's
    ``rulespec_roots`` first existing path (the supervised-layout path
    ``materialize_ci_workspace.py`` guarantees in CI — the sibling default
    below points at ``$GITHUB_WORKSPACE`` on a CI runner, where no checkout
    exists), then the supervised sibling checkout.
    """

    rulespec_root: Path | None = None
    env_root = os.environ.get("RULESPEC_US_REPO")
    if env_root:
        rulespec_root = Path(env_root).expanduser().resolve()
    else:
        for raw_root in (params or {}).get("rulespec_roots") or []:
            candidate = _expand_path(str(raw_root))
            if candidate.is_dir():
                rulespec_root = candidate
                break
    if rulespec_root is None:
        rulespec_root = (REPO_ROOT.parent / "rulespec-us").resolve()
    axiom_rules_repo = Path(
        os.environ.get(
            "AXIOM_RULES_REPO", REPO_ROOT.parent / "axiom-rules-engine"
        )
    ).expanduser().resolve()
    for label, repo in (
        ("rulespec-us", rulespec_root),
        ("axiom-rules-engine", axiom_rules_repo),
    ):
        if not repo.is_dir():
            raise SystemExit(f"{grid} {label} repo not found: {repo}")
        try:
            status = subprocess.run(
                ["git", "-C", str(repo), "status", "--porcelain"],
                check=True,
                capture_output=True,
                text=True,
                env=_git_env(),
            ).stdout
        except (OSError, subprocess.CalledProcessError) as exc:
            raise SystemExit(
                f"cannot verify {grid} {label} repo {repo}: {exc}"
            ) from exc
        if status.strip():
            raise SystemExit(
                f"{grid} {label} repo has working-tree changes: "
                f"{repo}"
            )
    _ensure_engine_binary(axiom_rules_repo, kind="release")
    binary = (
        axiom_rules_repo / "target" / "release" / "axiom-rules-engine"
    )
    if not binary.is_file():
        raise SystemExit(
            f"{grid} axiom-rules-engine binary not found: "
            f"{binary}"
        )
    return rulespec_root, axiom_rules_repo


def _run_al_income_tax_2025_ecps(runner: dict, output: Path) -> None:
    """Reconcile pinned Alabama references and evaluate available Axiom legs.

    Use this interpreter: the generator needs no live oracle packages or data
    downloads. Preserve its stable JSON/Markdown pair alongside the registry's
    dated report. Missing RuleSpec modules are reported by the generator, so
    resolving an optional root here must not require the checkout to exist.
    """
    params = runner["parameters"]
    reference = Path(os.path.expandvars(str(params["reference_dir"]))).expanduser()
    if not reference.is_absolute():
        reference = REPO_ROOT / reference
    report = output.parent / "al-income-tax-2025-three-way.json"
    cmd = [
        sys.executable,
        str(REPO_ROOT / "scripts" / "generate_al_income_tax_2025.py"),
        "--reference-dir",
        str(reference),
        "--output",
        str(report),
        "--markdown-output",
        str(report.with_suffix(".md")),
    ]
    if params.get("rulespec_root"):
        cmd.extend([
            "--rulespec-root",
            os.path.expandvars(str(params["rulespec_root"])),
        ])
    subprocess.run(cmd, check=True, cwd=REPO_ROOT)
    output.write_bytes(report.read_bytes())


def _run_state_income_tax_liability_grid(runner: dict, output: Path) -> None:
    """Composed state income-tax liability grid: pipeline vs PolicyEngine + TAXSIM.

    Delegates to scripts/generate_state_income_tax_liability.py, which runs the
    modest case grid through the rulespec-us composed liability pipeline (engine-
    verified fixtures), PolicyEngine at the 2026 validation year, and the pinned
    TAXSIM binary at the configured 2026 law year, then writes one v2 report per
    state. The generator is state-agnostic; this runner copies the state's report
    to the requested ``output`` path so the standard provenance/dashboard
    plumbing applies. Generation fails closed when any required engine is
    unavailable; committed numerical reports are never silently reused.
    """
    params = runner["parameters"]
    # The generator re-checks its own TAXSIM_YEAR against the binary it
    # resolves; this stops a Linux host before the environment is built. A
    # config that declares neither year is left to the generator's check.
    declared_year = params.get("taxsim_law_year", params.get("period"))
    if declared_year is not None:
        _require_taxsim_law_year(declared_year, str(params["state"]))
    rulespec_root, axiom_rules_repo = _resolve_state_income_tax_grid_repos(params)
    # The config object is shared with the outer provenance stamper. Record the
    # exact paths that actually execute, so a successful grid can never replace
    # generator provenance with a null RuleSpec SHA or empty engine block.
    params["rulespec_roots"] = [str(rulespec_root)]
    params["axiom_rules_repo"] = str(axiom_rules_repo)
    from axiom_oracles.engine_identity import engine_receipt

    runner["_engine_receipt"] = engine_receipt(
        axiom_rules_repo / "target" / "release" / "axiom-rules-engine"
    )
    state = str(params["state"]).lower()
    pe_pins = _resolve_pe_oracle_pins(params)
    generator = REPO_ROOT / "scripts" / "generate_state_income_tax_liability.py"
    basename = f"axiom-policyengine-taxsim-{state}-income-tax-liability"
    cmd = [
        "uv",
        "run",
        "--python",
        "3.14",
        "--no-project",
        "--isolated",
        "--with-editable",
        str(REPO_ROOT),
        *_pe_oracle_with_args(pe_pins),
        *pinned_artifacts.with_args(
            (f"policyengine-taxsim=={_taxsim_pin_version()}",)
        ),
        "python",
        str(generator),
        "--state",
        state.upper(),
    ]
    env = os.environ.copy()
    env["RULESPEC_US_REPO"] = str(rulespec_root)
    env["AXIOM_RULES_REPO"] = str(axiom_rules_repo)
    subprocess.run(cmd, check=True, cwd=REPO_ROOT, env=env)
    source = REPO_ROOT / "dashboard" / "public" / "data" / f"{basename}.json"
    report_text = source.read_text()
    if declared_year is not None:
        law_year = json.loads(report_text).get("taxsim_law_year")
        if str(law_year) != str(declared_year):
            raise SystemExit(
                f"{source.name} holds TAXSIM law year {law_year}, but the suite "
                f"asks for {declared_year}"
            )
    output.write_text(report_text)


def _state_ui_grid_pins(params: dict) -> tuple[str, str, str]:
    # The shared meta package requires US 1.x. UI has its own US 2.x
    # companion pin, so neither default belongs in the UI environment.
    if not params.get("policyengine_us_version") or not params.get(
        "policyengine_core_version"
    ):
        raise ValueError("state-ui-grid requires explicit PolicyEngine US and core pins")
    _, us, core = _resolve_pe_oracle_pins(params)
    return us, core, "spm-calculator==1.1.0"


def _state_ui_grid_oracle(params: dict) -> dict:
    oracle = {"name": "policyengine"}
    for pin in _state_ui_grid_pins(params):
        package, version = pin.split("==")
        oracle[package.replace("-", "_")] = version
    return oracle


def _state_ui_grid_engine(params: dict) -> tuple[Path, dict]:
    from axiom_oracles.engine_identity import engine_receipt

    root, repo = _resolve_state_income_tax_grid_repos(
        {"rulespec_roots": ["$HOME/rulespec-us"], **params}, grid="state UI grid"
    )
    return root, engine_receipt(repo / "target" / "release" / "axiom-rules-engine")


def _run_state_ui_grid(runner: dict, output: Path) -> None:
    """Run the state's synthetic wage histories in an isolated US 2.x environment."""
    params = runner["parameters"]
    pins = _state_ui_grid_pins(params)
    engine_args = []
    if any(entry["axiom_output"] is not None for entry in params["outputs"].values()):
        root, receipt = _state_ui_grid_engine(params)
        params["rulespec_roots"] = [str(root)]
        runner["_engine_receipt"] = receipt
        engine_args = [
            "--rulespec-root", str(root), "--engine-binary", receipt["binary_path"]
        ]

    # A fresh path prevents a failed generation from reusing a dashboard copy.
    with tempfile.TemporaryDirectory(dir=output.parent) as scratch:
        source = Path(scratch).resolve() / "grid.json"
        cmd = [
            "uv",
            "run",
            "--python",
            "3.14",
            "--no-project",
            "--isolated",
            "--with-editable",
            str(REPO_ROOT),
            *pinned_artifacts.with_args(pins),
            "python",
            str(REPO_ROOT / "scripts" / "generate_state_ui_grid.py"),
            "--state",
            params["state"],
            "--output",
            str(source),
            *engine_args,
        ]
        subprocess.run(cmd, check=True, cwd=REPO_ROOT)
        shutil.copyfile(source, output)


_VERIFIED_RULESPEC_UPSTREAM_SHA = "_verified_rulespec_upstream_sha"
#: Set beside the SHA marker by scripts/de_axiom_legs.py once it has verified
#: the pinned commit and tree in the object database it reads them from.
_VERIFIED_RULESPEC_UPSTREAM_TREE = "_verified_rulespec_upstream_tree"
_VERIFIED_RULESPEC_UPSTREAM_TOPLEVEL = "_verified_rulespec_upstream_toplevel"
#: Federal execution reads checkout files; retain its verified tree separately
#: from the marker for producers that read pinned objects directly (DE).
_VERIFIED_RULESPEC_WORKTREE_TREE = "_verified_rulespec_worktree_tree"


def _pinned_snapshot_unusable_reason(root: Path, upstream_tree: str) -> str | None:
    """Why an existing checkout cannot serve a pinned snapshot, or None.

    Usable means: a git work tree, clean, with ``HEAD^{tree}`` equal to the
    pinned upstream tree — the same three properties
    ``_verify_federal_rulespec_snapshot`` later enforces, checked here
    non-fatally so a non-matching checkout falls through to pinned-revision
    materialization instead of failing the leg.
    """
    if _git_toplevel(root) != str(root.resolve()):
        return "not a git checkout rooted at the requested path"
    try:
        status = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain"],
            capture_output=True,
            text=True,
            check=True,
            env=_git_env(),
        ).stdout
        local_tree = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD^{tree}"],
            capture_output=True,
            text=True,
            check=True,
            env=_git_env(),
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "not a verifiable git work tree"
    if status.strip():
        return "working tree is dirty"
    if local_tree != upstream_tree:
        return (
            f"tree {local_tree[:12]} does not match the pinned snapshot "
            f"tree {upstream_tree[:12]}"
        )
    return None


def _verify_federal_rulespec_snapshot(
    params: dict,
    roots: list[Path],
) -> None:
    """Fail closed unless a pinned federal RuleSpec snapshot is exact and clean.

    A sandbox may have the upstream tree through local Git objects even when it
    cannot fetch the signed GitHub merge commit itself. The pair of public
    config pins records that upstream commit and its tree. A content-equivalent
    checkout is acceptable only when its canonical basename is ``rulespec-us``,
    its working tree is clean, and ``HEAD^{tree}`` equals the pinned upstream
    tree. Only after those checks do we expose the upstream SHA to the
    provenance stamper.
    """
    upstream_sha = str(params.get("rulespec_upstream_sha") or "").strip()
    upstream_tree = str(params.get("rulespec_upstream_tree") or "").strip()
    if not upstream_sha and not upstream_tree:
        return
    if not upstream_sha or not upstream_tree:
        raise SystemExit(
            "federal-tax-liability-grid requires rulespec_upstream_sha and "
            "rulespec_upstream_tree together"
        )
    if len(roots) != 1:
        raise SystemExit(
            "a pinned federal rulespec snapshot requires exactly one "
            "rulespec_roots entry"
        )
    if any(
        len(value) != 40
        or any(char not in "0123456789abcdef" for char in value.lower())
        for value in (upstream_sha, upstream_tree)
    ):
        raise SystemExit(
            "rulespec_upstream_sha and rulespec_upstream_tree must be "
            "40-character hexadecimal Git object IDs"
        )

    root = roots[0].resolve()
    if _git_toplevel(root) != str(root):
        raise SystemExit(f"cannot verify pinned federal rulespec snapshot {root}: repository root mismatch")
    if root.name != "rulespec-us":
        raise SystemExit(
            "the pinned federal rulespec snapshot must use the canonical "
            f"'rulespec-us' basename (got {root})"
        )
    try:
        status = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain"],
            capture_output=True,
            text=True,
            check=True,
            env=_git_env(),
        ).stdout
        local_head = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
            env=_git_env(),
        ).stdout.strip()
        local_tree = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD^{tree}"],
            capture_output=True,
            text=True,
            check=True,
            env=_git_env(),
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit(
            f"cannot verify pinned federal rulespec snapshot {root}: {exc}"
        ) from exc
    if status.strip():
        raise SystemExit(
            f"pinned federal rulespec snapshot {root} has working-tree changes"
        )
    if local_tree != upstream_tree:
        raise SystemExit(
            "pinned federal rulespec snapshot tree mismatch: "
            f"expected {upstream_tree}, got {local_tree}"
        )

    params[_VERIFIED_RULESPEC_UPSTREAM_SHA] = upstream_sha
    params[_VERIFIED_RULESPEC_WORKTREE_TREE] = upstream_tree
    params[_VERIFIED_RULESPEC_UPSTREAM_TOPLEVEL] = _git_toplevel(root)
    print(
        "Verified rulespec-us snapshot "
        f"tree {local_tree[:12]} for upstream main {upstream_sha[:12]} "
        f"(local HEAD {local_head[:12]})."
    )


# Where rulespec-us records the engine revision its own CI validates the
# modules and companion fixtures with. Newer snapshots carry the workflow
# toolchain file; the July 2026 snapshots the federal grids pin carry only
# the older toolchain file.
_RULESPEC_ENGINE_PIN_FILES = (
    (".axiom/workflow-toolchain.toml", "workflow_toolchain"),
    (".axiom/toolchain.toml", "toolchain"),
)


def _rulespec_engine_pin(root: Path) -> str:
    """The axiom-rules engine commit a rulespec checkout's HEAD pins.

    Read from HEAD's committed bytes, not the work tree, so the engine
    choice follows the same commit identity provenance records.
    """
    import tomllib

    for relpath, table in _RULESPEC_ENGINE_PIN_FILES:
        shown = subprocess.run(
            ["git", "-C", str(root), "show", f"HEAD:{relpath}"],
            capture_output=True,
            env=_git_env(),
        )
        if shown.returncode != 0:
            continue
        try:
            document = tomllib.loads(shown.stdout.decode("utf-8"))
        except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
            raise SystemExit(f"{root}: unreadable {relpath}: {exc}") from exc
        ref = (document.get(table) or {}).get("axiom_rules_engine_ref")
        if ref is None:
            continue
        if not isinstance(ref, str) or not re.fullmatch(r"[0-9a-f]{40}", ref):
            raise SystemExit(
                f"{root}: {relpath} axiom_rules_engine_ref must be a full "
                f"lowercase commit SHA; got {ref!r}"
            )
        return ref
    raise SystemExit(
        f"{root}: HEAD pins no axiom_rules_engine_ref in "
        + " or ".join(relpath for relpath, _ in _RULESPEC_ENGINE_PIN_FILES)
    )


def _engine_checkout_at(repo: Path, revision: str) -> Path:
    """A clean checkout of the axiom-rules engine at ``revision``.

    The configured checkout is used as is when its HEAD is the revision.
    Otherwise the revision is fetched into it and checked out as a detached
    worktree under the user cache, reused while it stays clean at that
    revision, so the configured checkout itself never moves.
    """
    from axiom_oracles.engine_identity import EngineIdentityError, _clean_source_commit

    try:
        if _clean_source_commit(repo) == revision:
            return repo
    except EngineIdentityError:
        pass
    cache = Path(
        os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    ) / "axiom-oracles" / "axiom-rules-engine"
    worktree = cache / revision
    if worktree.exists():
        try:
            if _clean_source_commit(worktree) == revision:
                return worktree
        except EngineIdentityError:
            pass
        raise SystemExit(
            f"{worktree} exists but is not a clean checkout of {revision}; "
            "remove it and rerun"
        )
    cache.mkdir(parents=True, exist_ok=True)
    has_commit = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "-e", f"{revision}^{{commit}}"],
        capture_output=True,
        env=_git_env(),
    )
    if has_commit.returncode != 0:
        print(f"Fetching axiom-rules engine revision {revision[:12]}...")
        subprocess.run(
            ["git", "-C", str(repo), "fetch", "--depth", "1", "--quiet",
             "origin", revision],
            check=True,
            env=_git_env(),
        )
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "--detach", "--quiet",
         str(worktree), revision],
        check=True,
        env=_git_env(),
    )
    return worktree


def _fixture_engine_receipt(runner: dict, rulespec_root: Path) -> dict:
    """Build the engine the rulespec snapshot pins and return its receipt.

    The grid evaluates the snapshot's companion-fixture cases with the
    engine revision that snapshot's own CI validates them with. An engine
    from a different revision can refuse to load the snapshot's modules
    (axiom-rules main rejects the plural ``corpus_citation_paths`` every
    pinned federal snapshot still declares), which would fail every grid for
    a schema reason unrelated to the law under test.
    """
    axiom_rules_repo = _resolve_path(runner["axiom_rules_repo"], "axiom_rules_repo")
    revision = _rulespec_engine_pin(rulespec_root)
    checkout = _engine_checkout_at(axiom_rules_repo, revision)
    receipt = _ensure_engine_binary(checkout, kind="release")
    if receipt.get("commit") != revision:
        raise SystemExit(
            f"built axiom-rules engine is receipted for {receipt.get('commit')}, "
            f"not the pinned {revision}"
        )
    return receipt


def _run_federal_tax_liability_grid(runner: dict, output: Path) -> None:
    """Run one independent federal RuleSpec-fixture vs PolicyEngine case grid.

    Unlike the legacy all-state generator, this wrapper selects exactly one
    policy and has no committed-report fallback: a missing fixture or an
    unavailable PolicyEngine wheel fails the run instead of replaying evidence.
    The RuleSpec roots come from the comparison YAML and are passed explicitly
    to the generator, eliminating the state generator's fixed-sibling flaw.
    """
    params = runner["parameters"]
    required_pins = {
        "policyengine_version": "4.18.9",
        "policyengine_us_version": "1.767.3",
        "policyengine_core_version": "3.30.3",
    }
    incorrect_pins = {
        key: params.get(key)
        for key, expected in required_pins.items()
        if params.get(key) != expected
    }
    if incorrect_pins:
        expected = ", ".join(
            f"{key}={version}" for key, version in required_pins.items()
        )
        raise SystemExit(
            "federal-tax-liability-grid requires the reviewed 2026 oracle "
            f"stack ({expected}); received {incorrect_pins}"
        )
    raw_roots = params.get("rulespec_roots") or []
    if not isinstance(raw_roots, list) or not raw_roots:
        raise SystemExit(
            "federal-tax-liability-grid requires runner.parameters.rulespec_roots"
        )
    upstream_sha, upstream_tree = _resolve_upstream_rulespec_pin(
        runner, params, allow_repo_roots_pin=False
    )
    roots = [
        expanded
        for raw_root in raw_roots
        if (expanded := _expand_path(str(raw_root))).exists()
    ]
    if upstream_sha and upstream_tree:
        # A pinned grid replays the reviewed snapshot, so an existing checkout
        # is usable only when it IS that snapshot (clean, HEAD^{tree} equal to
        # the pin). Anything else — typically a development or CI-materialized
        # checkout at current main — is set aside and the pinned revision is
        # materialized in a scratch clone instead of failing the leg. The
        # affected-rerun previously died here on every rulespec-us push
        # ("pinned federal rulespec snapshot tree mismatch").
        matching = []
        for root in roots:
            reason = _pinned_snapshot_unusable_reason(root, upstream_tree)
            if reason is None:
                matching.append(root)
            else:
                print(f"Ignoring rulespec root {root}: {reason}")
        roots = matching
        if not roots:
            remote = params.get("rulespec_remote")
            if not remote:
                raise SystemExit(
                    "no configured rulespec_roots path holds the pinned "
                    f"snapshot tree {upstream_tree[:12]} and no "
                    "rulespec_remote fallback is declared"
                )
            roots = [_ensure_rulespec_us_checkout(str(remote), upstream_sha)]
        # The config object is shared with the outer provenance stamper,
        # which stamps the verified pin onto every recorded root. Record
        # exactly the snapshot that runs: a set-aside or missing root would
        # otherwise carry the pin's SHA without having run it (and, with no
        # worktree state, refuse a non-manual run).
        params["rulespec_roots"] = [str(root) for root in roots]
    elif not roots:
        remote = params.get("rulespec_remote")
        if not remote:
            attempted = ", ".join(str(_expand_path(root)) for root in raw_roots)
            raise SystemExit(
                "rulespec_roots: no configured path exists "
                f"({attempted}) and no rulespec_remote fallback is declared"
            )
        checkout_kwargs: dict[str, object] = {
            "allow_unpinned": _parse_allow_unpinned_rulespec(runner, params),
        }
        if upstream_tree is not None:
            checkout_kwargs["expected_tree"] = upstream_tree
        roots = [
            _ensure_rulespec_us_checkout(
                str(remote),
                upstream_sha,
                **checkout_kwargs,
            )
        ]
        # The config object is shared with the outer provenance stamper. Record
        # the checkout that actually ran so it stamps the clone's exact SHA,
        # rather than the missing development-worktree path.
        params["rulespec_roots"] = [str(roots[0])]
    _verify_federal_rulespec_snapshot(params, roots)
    if len(roots) != 1:
        raise SystemExit(
            "federal-tax-liability-grid evaluates one rulespec checkout; "
            f"got {len(roots)}"
        )
    runner["_engine_receipt"] = _fixture_engine_receipt(runner, roots[0])
    pins = _resolve_pe_oracle_pins(params)
    generator = REPO_ROOT / "scripts" / "generate_federal_tax_liability.py"
    cmd = [
        "uv",
        "run",
        "--python",
        str(params.get("python", "3.13")),
        "--no-project",
        "--isolated",
        *_pe_oracle_with_args(pins),
        "python",
        str(generator),
        "--policy",
        str(params["policy"]),
        *(
            arg
            for root in roots
            for arg in ("--rulespec-root", str(root))
        ),
        "--axiom-engine",
        str(runner["_engine_receipt"]["binary_path"]),
        "--output",
        str(output),
    ]
    subprocess.run(cmd, check=True, cwd=REPO_ROOT)


# The one file the ABAWD boundary generator reads from the rulespec tree;
# its bytes are verified against HEAD's copy below, so no working-tree
# trick (including skip-worktree-hidden edits, which git status does not
# show) can run modified law under a clean commit identity.
_ABAWD_FIXTURE_RELPATH = "us/regulations/7-cfr/273/24.test.yaml"


def _rulespec_checkout_unclean_reason(
    root: Path,
    verify_files: tuple[str, ...] = (_ABAWD_FIXTURE_RELPATH,),
) -> str | None:
    """Why a floating (unpinned) rulespec root cannot be trusted, or None.

    The ABAWD boundary generator reads fixture bytes straight from the tree
    while provenance records ``git rev-parse HEAD``, so a dirty or non-git
    tree could run modified law under a clean commit identity.  Beyond the
    porcelain check, the files the generator actually consumes are compared
    byte-for-byte against ``HEAD``'s copies — ``git status`` stays silent
    about modifications hidden behind ``skip-worktree``, and the byte
    identity of the consumed law is the property that matters.  A root that
    fails any check is rejected and the runner falls back to a fresh clone.
    """

    try:
        inside = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            text=True,
            env=_git_env(),
        )
    except OSError:
        return "git is unavailable to verify it"
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        return "not a git work tree, so provenance cannot record a real SHA"
    status = subprocess.run(
        ["git", "-C", str(root), "status", "--porcelain"],
        capture_output=True,
        text=True,
        env=_git_env(),
    )
    if status.returncode != 0:
        return "git status failed"
    if status.stdout.strip():
        return "working tree is dirty, so fixture bytes would not match HEAD"
    for relpath in verify_files:
        committed = subprocess.run(
            ["git", "-C", str(root), "show", f"HEAD:{relpath}"],
            capture_output=True,
            env=_git_env(),
        )
        if committed.returncode != 0:
            return f"HEAD does not carry {relpath}"
        try:
            on_disk = (root / relpath).read_bytes()
        except OSError:
            return f"{relpath} is unreadable in the work tree"
        if on_disk != committed.stdout:
            return (
                f"{relpath} differs from HEAD's copy "
                "(a skip-worktree-hidden edit?)"
            )
    return None


def _run_snap_abawd_boundary_grid(runner: dict, output: Path) -> None:
    """Run the SNAP ABAWD post-P.L. 119-21 statute-boundary grid.

    Same contract as the federal tax-liability grids: the Axiom leg replays
    the rulespec-us 7 CFR 273.24 companion fixture (engine-verified in
    rulespec-us CI), the PolicyEngine leg builds fresh person-level monthly
    simulations under the reviewed 2026 oracle stack, and a missing fixture or
    unavailable PolicyEngine wheel fails the run instead of replaying
    committed evidence.  Unlike those grids the rulespec snapshot is
    deliberately unpinned: each run clones rulespec-us main (or reads the
    materialized CI checkout) and stamps its real HEAD into provenance, so the
    affected-rerun sweep re-runs the boundary matrix whenever rulespec-us
    moves and the generator's pinned legal expectations turn an encoding
    regression at the statute boundaries into a loud failure.
    """
    params = runner["parameters"]
    required_pins = {
        "policyengine_version": "4.18.9",
        "policyengine_us_version": "1.767.3",
        "policyengine_core_version": "3.30.3",
    }
    incorrect_pins = {
        key: params.get(key)
        for key, expected in required_pins.items()
        if params.get(key) != expected
    }
    if incorrect_pins:
        expected = ", ".join(
            f"{key}={version}" for key, version in required_pins.items()
        )
        raise SystemExit(
            "snap-abawd-boundary-grid requires the reviewed 2026 oracle "
            f"stack ({expected}); received {incorrect_pins}"
        )
    raw_roots = params.get("rulespec_roots") or []
    if not isinstance(raw_roots, list) or not raw_roots:
        raise SystemExit(
            "snap-abawd-boundary-grid requires runner.parameters.rulespec_roots"
        )
    upstream_sha, upstream_tree = _resolve_upstream_rulespec_pin(
        runner, params, allow_repo_roots_pin=False
    )
    roots = []
    for raw_root in raw_roots:
        expanded = _expand_path(str(raw_root))
        if not expanded.exists():
            continue
        reason = _rulespec_checkout_unclean_reason(expanded)
        if reason is None:
            roots.append(expanded)
        else:
            print(f"Ignoring rulespec root {expanded}: {reason}")
    if not roots:
        remote = params.get("rulespec_remote")
        if not remote:
            attempted = ", ".join(str(_expand_path(root)) for root in raw_roots)
            raise SystemExit(
                "rulespec_roots: no configured path is a clean checkout "
                f"({attempted}) and no rulespec_remote fallback is declared"
            )
        checkout_kwargs: dict[str, object] = {
            "allow_unpinned": _parse_allow_unpinned_rulespec(runner, params),
        }
        if upstream_tree is not None:
            checkout_kwargs["expected_tree"] = upstream_tree
        roots = [
            _ensure_rulespec_us_checkout(
                str(remote),
                upstream_sha,
                **checkout_kwargs,
            )
        ]
    # Record exactly the checkouts that ran — never a configured-but-rejected
    # path — so the provenance stamper identifies the tree the fixture bytes
    # actually came from.
    params["rulespec_roots"] = [str(root) for root in roots]
    _verify_federal_rulespec_snapshot(params, roots)
    if len(roots) != 1:
        raise SystemExit(
            "snap-abawd-boundary-grid evaluates one rulespec checkout; "
            f"got {len(roots)}"
        )
    runner["_engine_receipt"] = _fixture_engine_receipt(runner, roots[0])
    pins = _resolve_pe_oracle_pins(params)
    generator = REPO_ROOT / "scripts" / "generate_snap_abawd_boundary.py"
    cmd = [
        "uv",
        "run",
        "--python",
        str(params.get("python", "3.13")),
        "--no-project",
        "--isolated",
        *_pe_oracle_with_args(pins),
        "python",
        str(generator),
        *(
            arg
            for root in roots
            for arg in ("--rulespec-root", str(root))
        ),
        "--axiom-engine",
        str(runner["_engine_receipt"]["binary_path"]),
        "--output",
        str(output),
    ]
    subprocess.run(cmd, check=True, cwd=REPO_ROOT)


def _run_uk_council_tax_reduction_grid(runner: dict, output: Path) -> None:
    """Council Tax Reduction grid: rulespec-uk pension-age scheme vs PolicyEngine-UK.

    Delegates to scripts/generate_uk_council_tax_reduction.py, which runs a
    synthetic England pensioner-household grid through PolicyEngine-UK 2.89.2 and
    the encoded SI 2012/2885 England pension-age scheme (evaluated through the
    axiom rules engine over PolicyEngine's own applicable amount / applicable
    income / non-dependant deductions / council_tax liability / savings), then
    writes one v2 report. On a runner without a PolicyEngine-UK environment or a
    built axiom rules engine, the committed dashboard report is reused, exactly
    like the state income-tax grid.
    """
    generator = REPO_ROOT / "scripts" / "generate_uk_council_tax_reduction.py"
    basename = "axiom-policyengine-uk-council-tax-reduction"
    committed = REPO_ROOT / "dashboard" / "public" / "data" / f"{basename}.json"
    cmd = [
        "uv",
        "run",
        "--python",
        "3.13",
        "--no-project",
        "--isolated",
        "--with-editable",
        str(REPO_ROOT),
        *pinned_artifacts.with_args(("policyengine-uk==2.89.2",)),
        "python",
        str(generator),
    ]
    before = committed.read_bytes() if committed.exists() else None
    try:
        subprocess.run(cmd, check=True, cwd=REPO_ROOT)
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        if not committed.exists():
            raise
        if committed.read_bytes() == before:
            # Untouched by this run, so the committed numbers are being
            # reused. A generator that wrote fresh artifacts and then
            # exited nonzero on mismatches is not a re-emit.
            runner["_reemitted_report"] = True
        print(f"CTR grid generation unavailable ({exc}); reusing {committed}.")
    output.write_text(committed.read_text())


def _run_uk_capital_gains_tax_grid(runner: dict, output: Path) -> None:
    """Capital Gains Tax grid: rulespec-uk band split vs PolicyEngine-UK.

    Delegates to scripts/generate_uk_capital_gains_tax.py, which runs a synthetic
    individual grid through PolicyEngine-UK 2.89.2's ``capital_gains_tax`` and the
    encoded TCGA 1992 s.1H/1I/1K band split (evaluated through the axiom rules
    engine over PolicyEngine's own capital_gains, taxable income and basic rate
    limit), then writes one v2 report. On a runner without a PolicyEngine-UK
    environment or a built axiom rules engine, the committed dashboard report is
    reused, exactly like the Council Tax Reduction grid.
    """
    generator = REPO_ROOT / "scripts" / "generate_uk_capital_gains_tax.py"
    basename = "axiom-policyengine-uk-capital-gains-tax"
    committed = REPO_ROOT / "dashboard" / "public" / "data" / f"{basename}.json"
    cmd = [
        "uv",
        "run",
        "--python",
        "3.13",
        "--no-project",
        "--isolated",
        "--with-editable",
        str(REPO_ROOT),
        *pinned_artifacts.with_args(("policyengine-uk==2.89.2",)),
        "python",
        str(generator),
    ]
    before = committed.read_bytes() if committed.exists() else None
    try:
        subprocess.run(cmd, check=True, cwd=REPO_ROOT)
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        if not committed.exists():
            raise
        if committed.read_bytes() == before:
            # Untouched by this run, so the committed numbers are being
            # reused. A generator that wrote fresh artifacts and then
            # exited nonzero on mismatches is not a re-emit.
            runner["_reemitted_report"] = True
        print(f"CGT grid generation unavailable ({exc}); reusing {committed}.")
    output.write_text(committed.read_text())


def _run_uk_business_rates_grid(runner: dict, output: Path) -> None:
    """Business rates grid: rulespec-uk incidence wrapper vs PolicyEngine-UK.

    Delegates to scripts/generate_uk_business_rates.py, which runs a synthetic
    household grid through PolicyEngine-UK 2.89.2's ``business_rates`` and the
    encoded LGFA 1988 s.43 incidence proxy (evaluated through the axiom rules
    engine over PolicyEngine's own shareholding and the held-forward total
    non-domestic rates revenue), then writes one v2 report. On a runner without a
    PolicyEngine-UK environment or a built axiom rules engine, the committed
    dashboard report is reused, exactly like the Council Tax Reduction grid.
    """
    generator = REPO_ROOT / "scripts" / "generate_uk_business_rates.py"
    basename = "axiom-policyengine-uk-business-rates"
    committed = REPO_ROOT / "dashboard" / "public" / "data" / f"{basename}.json"
    cmd = [
        "uv",
        "run",
        "--python",
        "3.13",
        "--no-project",
        "--isolated",
        "--with-editable",
        str(REPO_ROOT),
        *pinned_artifacts.with_args(("policyengine-uk==2.89.2",)),
        "python",
        str(generator),
    ]
    before = committed.read_bytes() if committed.exists() else None
    try:
        subprocess.run(cmd, check=True, cwd=REPO_ROOT)
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        if not committed.exists():
            raise
        if committed.read_bytes() == before:
            # Untouched by this run, so the committed numbers are being
            # reused. A generator that wrote fresh artifacts and then
            # exited nonzero on mismatches is not a re-emit.
            runner["_reemitted_report"] = True
        print(f"Business rates grid generation unavailable ({exc}); reusing {committed}.")
    output.write_text(committed.read_text())


def _run_uk_lbtt_ltt_grid(runner: dict, output: Path) -> None:
    """Devolved transaction tax grid: rulespec-uk band splits vs PolicyEngine-UK.

    Delegates to scripts/generate_uk_lbtt_ltt.py, which runs a synthetic
    household grid through PolicyEngine-UK 2.89.2's
    ``land_and_buildings_transaction_tax`` (Scotland) and ``land_transaction_tax``
    (Wales) and the encoded SSI 2015/126 + LBTT(S)A 2013 Sch 2A and WSI 2018/128
    + LTT(W)A 2017 band splits (evaluated through the axiom rules engine over the
    supplied main and additional residential purchase prices), then writes one v2
    report. On a runner without a PolicyEngine-UK environment or a built axiom
    rules engine, the committed dashboard report is reused, exactly like the
    Capital Gains Tax grid.
    """
    generator = REPO_ROOT / "scripts" / "generate_uk_lbtt_ltt.py"
    basename = "axiom-policyengine-uk-lbtt-ltt"
    committed = REPO_ROOT / "dashboard" / "public" / "data" / f"{basename}.json"
    cmd = [
        "uv",
        "run",
        "--python",
        "3.13",
        "--no-project",
        "--isolated",
        "--with-editable",
        str(REPO_ROOT),
        *pinned_artifacts.with_args(("policyengine-uk==2.89.2",)),
        "python",
        str(generator),
    ]
    before = committed.read_bytes() if committed.exists() else None
    try:
        subprocess.run(cmd, check=True, cwd=REPO_ROOT)
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        if not committed.exists():
            raise
        if committed.read_bytes() == before:
            # Untouched by this run, so the committed numbers are being
            # reused. A generator that wrote fresh artifacts and then
            # exited nonzero on mismatches is not a re-emit.
            runner["_reemitted_report"] = True
        print(f"LBTT/LTT grid generation unavailable ({exc}); reusing {committed}.")
    output.write_text(committed.read_text())


def _run_uk_winter_fuel_payment_pe_grid(runner: dict, output: Path) -> None:
    """Winter Fuel Payment grid: rulespec-uk SI 2025/969 pipeline vs PolicyEngine-UK.

    Delegates to scripts/generate_uk_winter_fuel_payment_pe.py, which runs a
    synthetic England pensioner-household grid through PolicyEngine-UK 2.89.2's
    ``winter_fuel_allowance`` and the encoded SI 2025/969 reg 3 award pipeline
    (evaluated through the axiom rules engine over the state-pension-age, 80+ and
    income-below-recovery-threshold judgments the same age/income facts imply),
    then writes one v2 report. On a runner without a PolicyEngine-UK environment
    or a built axiom rules engine, the committed dashboard report is reused,
    exactly like the Council Tax Reduction grid.
    """
    generator = REPO_ROOT / "scripts" / "generate_uk_winter_fuel_payment_pe.py"
    basename = "axiom-policyengine-uk-winter-fuel-payment-pe"
    committed = REPO_ROOT / "dashboard" / "public" / "data" / f"{basename}.json"
    cmd = [
        "uv",
        "run",
        "--python",
        "3.13",
        "--no-project",
        "--isolated",
        "--with-editable",
        str(REPO_ROOT),
        *pinned_artifacts.with_args(("policyengine-uk==2.89.2",)),
        "python",
        str(generator),
    ]
    before = committed.read_bytes() if committed.exists() else None
    try:
        subprocess.run(cmd, check=True, cwd=REPO_ROOT)
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        if not committed.exists():
            raise
        if committed.read_bytes() == before:
            # Untouched by this run, so the committed numbers are being
            # reused. A generator that wrote fresh artifacts and then
            # exited nonzero on mismatches is not a re-emit.
            runner["_reemitted_report"] = True
        print(f"Winter Fuel grid generation unavailable ({exc}); reusing {committed}.")
    output.write_text(committed.read_text())


def _run_uk_attendance_allowance_pe_grid(runner: dict, output: Path) -> None:
    """Attendance Allowance rate grid: rulespec-uk SI 2026/148 rates vs PolicyEngine-UK.

    Delegates to scripts/generate_uk_attendance_allowance_pe.py, which runs a
    synthetic care-category grid through PolicyEngine-UK 2.89.2's
    ``attendance_allowance`` and the encoded SI 2026/148 Schedule 1 Part III weekly
    rates (evaluated through the axiom rules engine over the awarded-category
    judgments and annualised over PE's WEEKS_IN_YEAR), then writes one v2 report.
    On a runner without a PolicyEngine-UK environment or a built axiom rules engine,
    the committed dashboard report is reused, exactly like the Council Tax Reduction
    and Winter Fuel Payment grids.
    """
    generator = REPO_ROOT / "scripts" / "generate_uk_attendance_allowance_pe.py"
    basename = "axiom-policyengine-uk-attendance-allowance-pe"
    committed = REPO_ROOT / "dashboard" / "public" / "data" / f"{basename}.json"
    cmd = [
        "uv",
        "run",
        "--python",
        "3.13",
        "--no-project",
        "--isolated",
        "--with-editable",
        str(REPO_ROOT),
        *pinned_artifacts.with_args(("policyengine-uk==2.89.2",)),
        "python",
        str(generator),
    ]
    before = committed.read_bytes() if committed.exists() else None
    try:
        subprocess.run(cmd, check=True, cwd=REPO_ROOT)
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        if not committed.exists():
            raise
        if committed.read_bytes() == before:
            # Untouched by this run, so the committed numbers are being
            # reused. A generator that wrote fresh artifacts and then
            # exited nonzero on mismatches is not a re-emit.
            runner["_reemitted_report"] = True
        print(f"Attendance Allowance grid generation unavailable ({exc}); reusing {committed}.")
    output.write_text(committed.read_text())


def _run_uk_tax_free_childcare_pe_grid(runner: dict, output: Path) -> None:
    """Tax-Free Childcare grid: rulespec-uk CPA 2014 s.1 top-up vs PolicyEngine-UK.

    Delegates to scripts/generate_uk_tax_free_childcare_pe.py, which runs a
    synthetic eligible-household grid (below the per-child cap) through
    PolicyEngine-UK 2.89.2's ``tax_free_childcare`` and the encoded CPA 2014 s.1
    25%-of-qualifying-payment top-up, then writes one v2 report. On a runner
    without a PolicyEngine-UK environment or a built axiom rules engine, the
    committed dashboard report is reused, exactly like the other UK case grids.
    """
    generator = REPO_ROOT / "scripts" / "generate_uk_tax_free_childcare_pe.py"
    basename = "axiom-policyengine-uk-tax-free-childcare-pe"
    committed = REPO_ROOT / "dashboard" / "public" / "data" / f"{basename}.json"
    cmd = [
        "uv",
        "run",
        "--python",
        "3.13",
        "--no-project",
        "--isolated",
        "--with-editable",
        str(REPO_ROOT),
        *pinned_artifacts.with_args(("policyengine-uk==2.89.2",)),
        "python",
        str(generator),
    ]
    before = committed.read_bytes() if committed.exists() else None
    try:
        subprocess.run(cmd, check=True, cwd=REPO_ROOT)
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        if not committed.exists():
            raise
        if committed.read_bytes() == before:
            # Untouched by this run, so the committed numbers are being
            # reused. A generator that wrote fresh artifacts and then
            # exited nonzero on mismatches is not a re-emit.
            runner["_reemitted_report"] = True
        print(f"Tax-Free Childcare grid generation unavailable ({exc}); reusing {committed}.")
    output.write_text(committed.read_text())


def _run_uk_pe_grid(
    runner: dict, generator_basename: str, report_basename: str, output: Path
) -> None:
    """Shared runner for the UK PolicyEngine case-grid comparisons.

    Delegates to the named generator, which runs a synthetic household grid
    through PolicyEngine-UK 2.89.2 and the encoded rulespec module (evaluated
    through the axiom rules engine) and writes one v2 report. On a runner
    without a PolicyEngine-UK environment or a built axiom rules engine, the
    committed dashboard report is reused, exactly like the council-tax-reduction
    grid, and marked as a re-emit so provenance never stamps it fresh (the
    us-tariff grid's contract) and ``--require-live`` refuses it.
    """
    generator = REPO_ROOT / "scripts" / generator_basename
    committed = REPO_ROOT / "dashboard" / "public" / "data" / f"{report_basename}.json"
    cmd = [
        "uv",
        "run",
        "--python",
        "3.13",
        "--no-project",
        "--isolated",
        "--with-editable",
        str(REPO_ROOT),
        *pinned_artifacts.with_args(("policyengine-uk==2.89.2",)),
        "python",
        str(generator),
    ]
    before = committed.read_bytes() if committed.exists() else None
    try:
        subprocess.run(cmd, check=True, cwd=REPO_ROOT)
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        if not committed.exists():
            raise
        if committed.read_bytes() == before:
            # Untouched by this run, so the committed numbers are being
            # reused. A generator that wrote fresh artifacts and then
            # exited nonzero on mismatches is not a re-emit.
            runner["_reemitted_report"] = True
        print(f"{report_basename} grid generation unavailable ({exc}); reusing {committed}.")
    output.write_text(committed.read_text())


def _run_uk_vat_grid(runner: dict, output: Path) -> None:
    _run_uk_pe_grid(runner, "generate_uk_vat.py", "axiom-policyengine-uk-vat", output)


def _run_uk_fuel_duty_grid(runner: dict, output: Path) -> None:
    """Fuel duty grid, fiscal years 2025-26 to 2028-29, under the pinned PolicyEngine-UK."""
    _run_pinned_uk_pe_grid(
        runner, "generate_uk_fuel_duty.py", "axiom-policyengine-uk-fuel-duty", output
    )


def _run_pinned_uk_pe_grid(
    runner: dict, generator_basename: str, report_basename: str, output: Path
) -> None:
    """Run a UK case-grid generator under the PolicyEngine-UK release its config pins.

    ``runner.parameters.policyengine_uk_version`` is the oracle identity the
    suite's dispositions are bound to, so moving it is a deliberate config
    change, never an ambient upgrade; the generator refuses to run under any
    other installed version, and the install goes through
    ``pinned_artifacts`` in an isolated environment like the other UK grids.
    The rulespec checkout is the config's first ``rulespec_roots`` entry
    (``AXIOM_RULESPEC_UK_ROOT`` reroutes it, so the checkout the generator
    reads is the one provenance records). The engine is the config's
    ``axiom_rules_repo``, built or reused through the receipt helper so the
    report carries an executable-bound engine identity; the generator's engine
    calls write the execution journal the parent compares with that receipt.
    The report is published with repository-relative checkout paths.
    Without a PolicyEngine-UK environment or a buildable engine, the committed
    dashboard report is reused and marked as a re-emit.
    """
    params = runner.get("parameters") or {}
    # The default serves callers without a config; each suite's config names
    # its release.
    version = str(params.get("policyengine_uk_version", "2.106.1"))
    generator = REPO_ROOT / "scripts" / generator_basename
    committed = REPO_ROOT / "dashboard" / "public" / "data" / f"{report_basename}.json"
    env = {**os.environ, "POLICYENGINE_UK_VERSION": version}
    roots = params.get("rulespec_roots") or []
    if roots:
        env["RULESPEC_UK_CHECKOUT"] = str(_expand_path(roots[0]))
    before = committed.read_bytes() if committed.exists() else None
    try:
        rules_repo_ref = params.get("axiom_rules_repo") or runner.get("axiom_rules_repo")
        if rules_repo_ref:
            axiom_rules_repo = _resolve_path(str(rules_repo_ref), "axiom_rules_repo")
            params["axiom_rules_repo"] = str(axiom_rules_repo)
            runner["_repository_relative_paths"] = True
            runner["_engine_receipt"] = _ensure_engine_binary(axiom_rules_repo, kind="release")
            env["AXIOM_RULES_ENGINE_BINARY"] = str(
                axiom_rules_repo / "target" / "release" / "axiom-rules-engine"
            )
        cmd = [
            "uv",
            "run",
            "--python",
            "3.13",
            "--no-project",
            "--isolated",
            "--with-editable",
            str(REPO_ROOT),
            *pinned_artifacts.with_args((f"policyengine-uk=={version}",)),
            "python",
            str(generator),
        ]
        subprocess.run(cmd, check=True, cwd=REPO_ROOT, env=env)
    except (subprocess.CalledProcessError, FileNotFoundError, SystemExit) as exc:
        if not committed.exists():
            raise
        if committed.read_bytes() == before:
            # Untouched by this run: the committed numbers are being reused,
            # so mark a re-emit (see _run_uk_pe_grid).
            runner["_reemitted_report"] = True
        print(f"{report_basename} grid generation unavailable ({exc}); reusing {committed}.")
    output.write_text(committed.read_text())


def _run_uk_national_insurance_pe_grid(runner: dict, output: Path) -> None:
    """NICs grid: rulespec-uk Class 1/Class 4 vs PolicyEngine-UK, 2026-27 to 2030-31."""
    _run_pinned_uk_pe_grid(
        runner,
        "generate_uk_national_insurance_pe.py",
        "axiom-policyengine-uk-national-insurance",
        output,
    )


def _run_uk_tv_licence_grid(runner: dict, output: Path) -> None:
    _run_uk_pe_grid(runner, "generate_uk_tv_licence.py", "axiom-policyengine-uk-tv-licence", output)


def _run_us_tariff_grid(runner: dict, output: Path) -> None:
    """US tariff duty T0 grid: rulespec-us duty spine vs frozen USITC rates.

    Delegates to scripts/generate_us_tariff.py, which runs the 40 frozen grid
    cases (axiom_oracles.suites.us_tariff) through the composed rulespec-us
    us-tariff-duty pipeline via the axiom rules engine and grades against
    duty amounts frozen from the retained USITC HTS editions and Federal
    Register instruments. There is no external oracle process: the reference
    side is a committed statutory computation. On a runner without a built
    axiom rules engine or the rulespec-us tariff spine, the committed
    dashboard report is reused, exactly like the UK case-grid runners —
    marked as a re-emit so provenance never stamps it fresh.
    """
    generator = REPO_ROOT / "scripts" / "generate_us_tariff.py"
    committed = (
        REPO_ROOT / "dashboard" / "public" / "data" / "axiom-usitc-us-tariff.json"
    )
    cmd = [
        "uv",
        "run",
        "--python",
        "3.13",
        "--no-project",
        "--with-editable",
        str(REPO_ROOT),
        "python",
        str(generator),
    ]
    try:
        subprocess.run(cmd, check=True, cwd=REPO_ROOT)
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        if not committed.exists():
            raise
        # Mark the re-emit so provenance never resolves a configured checkout
        # path to a current SHA — stamping fresh SHAs onto the committed
        # report's numbers would label a skipped run fresh (#296 review;
        # sol review of #446 finding 2).
        runner["_reemitted_report"] = True
        print(f"us-tariff grid generation unavailable ({exc}); reusing {committed}.")
    else:
        # Record what actually ran: the generator honors RULESPEC_US_CHECKOUT
        # (generate_us_tariff.py) while provenance otherwise reads the
        # configured default root — under an env override those are different
        # checkouts at different SHAs (sol review of #446 finding 3). Same for
        # the engine identity via AXIOM_RULES_ENGINE_BINARY.
        checkout = Path(
            os.environ.get("RULESPEC_US_CHECKOUT")
            or os.path.expanduser("~/TheAxiomFoundation/rulespec-us")
        )
        runner.setdefault("parameters", {})["rulespec_roots"] = [str(checkout)]
        binary = os.environ.get("AXIOM_RULES_ENGINE_BINARY")
        if binary:
            engine_repo = Path(binary).resolve().parents[2]
            if (engine_repo / ".git").exists():
                runner["axiom_rules_repo"] = str(engine_repo)
    output.write_text(committed.read_text())


def _us_tariff_panel_env() -> tuple[Path, Path]:
    """(rulespec-us checkout, composition module path) for the panel suite."""
    checkout = Path(
        os.environ.get("RULESPEC_US_CHECKOUT")
        or os.path.expanduser("~/TheAxiomFoundation/rulespec-us")
    )
    return checkout, checkout / "us/policies/cbp/us-tariff-duty/composition.yaml"


def _us_tariff_panel_unavailable_reason() -> str | None:
    """Why the panel generator CANNOT run on this host, or None if it can.

    Probed BEFORE launching the generator: the skip-capable re-emit lane is
    only for hosts missing prerequisites (no rulespec-us tariff spine, no
    built engine, no uv). A generator that was actually launched and failed
    — unbridged countries, engine errors, integrity asserts — must fail the
    job, never be converted into a successful re-emitted run (#448 review).
    """
    if shutil.which("uv") is None:
        return "uv not on PATH"
    _, composition = _us_tariff_panel_env()
    if not composition.exists():
        return f"rulespec-us tariff spine not found at {composition}"
    if _us_tariff_panel_engine_binary() is None:
        from axiom_oracles.adapters.axiom.runner import _resolve_binary_path

        return (
            "axiom rules engine binary not found "
            f"({_resolve_binary_path(None, composition)})"
        )
    return None


def _us_tariff_panel_engine_binary() -> Path | None:
    """The engine executable the generator will actually run, or None.

    Mirrors POSIX exec semantics exactly (#448 review round 4): a bare
    command name resolves through PATH ONLY (a same-named file in the
    current directory is never the executed one), and a relative path with
    a separator resolves against REPO_ROOT — the working directory the
    generator subprocess is launched with — not this process's cwd.
    """
    _, composition = _us_tariff_panel_env()
    from axiom_oracles.adapters.axiom.runner import _resolve_binary_path

    binary = _resolve_binary_path(None, composition)
    if os.sep not in str(binary):
        which = shutil.which(str(binary))
        resolved = Path(which) if which else None
    else:
        candidate = binary if binary.is_absolute() else REPO_ROOT / binary
        resolved = candidate if candidate.exists() else None
    if resolved is None:
        return None
    resolved = resolved.resolve()
    return resolved if resolved.is_file() else None


def _validate_us_tariff_panel_payload(report: object, source: str) -> None:
    """Refuse to stamp a truncated or internally unreconciled panel payload.

    Applied to BOTH legs before provenance stamping (#448 review round 2):
    the generator's run-private output (exit 0 alone does not prove a full
    payload was produced) and the committed report a re-emit reuses (a
    truncated dashboard copy or an edited artifact must never re-emit as
    the full account).
    """
    if not isinstance(report, dict):
        raise SystemExit(f"us-tariff-panel payload at {source} is not a report")
    if "dashboard_truncation" in report:
        raise SystemExit(
            f"us-tariff-panel payload at {source} is a truncated dashboard "
            "copy — it cannot serve as the full report"
        )
    summary = report.get("summary")
    mismatches = report.get("mismatches")
    if not isinstance(summary, dict) or not isinstance(mismatches, list):
        raise SystemExit(
            f"us-tariff-panel payload at {source} lacks summary/mismatches"
        )
    comparison = summary.get("comparison_count")
    matches = summary.get("match_count")
    mismatch_count = summary.get("mismatch_count")
    if not all(
        isinstance(count, int)
        for count in (comparison, matches, mismatch_count)
    ):
        raise SystemExit(
            f"us-tariff-panel payload at {source} lacks integral unit counts"
        )
    if matches + mismatch_count != comparison:
        raise SystemExit(
            f"us-tariff-panel payload at {source} does not conserve units: "
            f"{matches} + {mismatch_count} != {comparison}"
        )
    if len(mismatches) != mismatch_count:
        raise SystemExit(
            f"us-tariff-panel payload at {source} carries "
            f"{len(mismatches)} mismatch rows for "
            f"mismatch_count={mismatch_count} — full-row account required"
        )
    case_ids = {row.get("case_id") for row in mismatches}
    if len(case_ids) != len(mismatches):
        raise SystemExit(
            f"us-tariff-panel payload at {source} has duplicate mismatch rows"
        )
    signature_members = [
        cid
        for signature in report.get("mismatch_signatures") or []
        for cid in signature.get("units") or []
    ]
    if set(signature_members) != case_ids:
        raise SystemExit(
            f"us-tariff-panel payload at {source} has signature memberships "
            "that do not cover exactly the mismatched units"
        )
    # Fullness is NOT self-reported by the summary alone (#448 review round
    # 3): the complete case-family ledger must reconcile against it. Every
    # comparison unit lives in exactly one family; each family's match flag
    # must equal its own expected/axiom vector agreement (exact tolerance,
    # matching the suite's TOLERANCE = 1e-12), the family unit totals must
    # reproduce the summary counts, and every mismatch row must belong to a
    # non-matching family cell. Relabelling omitted mismatches as matches
    # now has to forge the entire ledger consistently, not just the counts.
    families = report.get("cases")
    if not isinstance(families, list) or not families:
        raise SystemExit(
            f"us-tariff-panel payload at {source} lacks the case-family "
            "ledger (cases)"
        )
    family_units = 0
    family_mismatch_units = 0
    family_units_by_hts: dict[str, int] = {}
    mismatch_family_cells: dict[str, list[tuple[set, set, dict, dict]]] = {}
    for family in families:
        expected = family.get("expected")
        axiom = family.get("axiom")
        unit_count = family.get("unit_count")
        if (
            not isinstance(expected, dict)
            or not isinstance(axiom, dict)
            or set(expected) != set(axiom)
            or not isinstance(unit_count, int)
            or unit_count <= 0
        ):
            raise SystemExit(
                f"us-tariff-panel payload at {source} has a malformed "
                f"case family ({family.get('case_id')})"
            )
        vectors_agree = all(
            abs(axiom[slot] - expected[slot]) <= 1e-12 for slot in expected
        )
        if bool(family.get("match")) != vectors_agree:
            raise SystemExit(
                f"us-tariff-panel payload at {source} has a case family "
                f"({family.get('case_id')}) whose match flag contradicts "
                "its own expected/axiom vectors"
            )
        family_units += unit_count
        family_hts = str(family.get("hts_number"))
        family_units_by_hts[family_hts] = (
            family_units_by_hts.get(family_hts, 0) + unit_count
        )
        if not vectors_agree:
            family_mismatch_units += unit_count
            mismatch_family_cells.setdefault(family_hts, []).append(
                (
                    set(family.get("countries") or []),
                    set(family.get("probe_dates") or []),
                    expected,
                    axiom,
                )
            )
    if family_units != comparison or family_mismatch_units != mismatch_count:
        raise SystemExit(
            f"us-tariff-panel payload at {source} has a case-family ledger "
            f"({family_units} units, {family_mismatch_units} mismatched) "
            "that does not reproduce the summary counts "
            f"({comparison} units, {mismatch_count} mismatched)"
        )
    # Bind the payload to the independently derived comparison universe
    # (#448 review round 4): the covered slice's (hts, country, probe)
    # units come straight from the committed reference extract, so a
    # payload cannot invent units, relocate rows to coordinates outside
    # the universe, or shrink the account per HTS line while keeping the
    # global totals.
    from axiom_oracles.suites.us_tariff_panel import (
        REFERENCE_DIRNAME,
        column_exposure,
        covered_units,
        load_reference,
        temporal_debt,
        temporal_debt_records,
    )

    intervals, _ = load_reference(REPO_ROOT / REFERENCE_DIRNAME)
    # The conformance surfaces in scope — the positive-exposure witness
    # basis and the addressable temporal-debt account — must reproduce the
    # committed reference exactly, or the scoreboard would consume a forged
    # coverage/debt story (sol stack review F3/F4).
    scope = report.get("scope") or {}
    expected_exposure = column_exposure(covered_units(intervals))
    if scope.get("column_exposure") != expected_exposure:
        raise SystemExit(
            f"us-tariff-panel payload at {source} has a column_exposure "
            "account that does not reproduce the committed reference"
        )
    debt_block = scope.get("temporal_debt") or {}
    expected_records = temporal_debt_records(intervals)
    if (
        debt_block.get("records") != expected_records
        or debt_block.get("pre_domain_intervals") != len(temporal_debt(intervals))
        or debt_block.get("straddle_clipped_intervals")
        != sum(
            r["interval_count"]
            for r in expected_records
            if r["kind"] == "straddle_clipped"
        )
        or scope.get("temporal_debt_intervals")
        != debt_block.get("pre_domain_intervals")
    ):
        raise SystemExit(
            f"us-tariff-panel payload at {source} has a temporal-debt "
            "account that does not reproduce the committed reference"
        )
    universe = {
        (interval.hts10, interval.country_census, probe.isoformat())
        for interval, probe in covered_units(intervals)
    }
    if comparison != len(universe):
        raise SystemExit(
            f"us-tariff-panel payload at {source} declares {comparison} "
            f"comparison units; the committed reference derives "
            f"{len(universe)}"
        )
    universe_by_hts: dict[str, int] = {}
    for hts, _country, _probe in universe:
        universe_by_hts[hts] = universe_by_hts.get(hts, 0) + 1
    if family_units_by_hts != universe_by_hts:
        raise SystemExit(
            f"us-tariff-panel payload at {source} has per-HTS case-family "
            "unit totals that do not reproduce the reference-derived "
            "universe"
        )
    for row in mismatches:
        coordinate = (
            str(row.get("hts_number")),
            str(row.get("country_census")),
            str(row.get("probe_date")),
        )
        if coordinate not in universe:
            raise SystemExit(
                f"us-tariff-panel payload at {source} has a mismatch row "
                f"({row.get('case_id')}) outside the reference-derived "
                "comparison universe"
            )
        # The covering family must reproduce the row, vector for vector:
        # same diverging-slot set, same per-slot values, same totals. A
        # row detached from (or contradicting) its family ledger entry is
        # rejected (#448 review round 4).
        cells = mismatch_family_cells.get(coordinate[0]) or []
        row_slots = row.get("slots") or {}
        if not any(
            coordinate[1] in countries
            and coordinate[2] in probes
            and set(row_slots)
            == {
                slot
                for slot in expected
                if abs(axiom[slot] - expected[slot]) > 1e-12
            }
            and all(
                delta.get("axiom") == axiom[slot]
                and delta.get("yale") == expected[slot]
                for slot, delta in row_slots.items()
            )
            and row.get("left") == axiom.get("total")
            and row.get("right") == expected.get("total")
            for countries, probes, expected, axiom in cells
        ):
            raise SystemExit(
                f"us-tariff-panel payload at {source} has a mismatch row "
                f"({row.get('case_id')}) with no non-matching case family "
                "reproducing its slot deltas and totals"
            )


def _run_us_tariff_panel(runner: dict, output: Path) -> None:
    """US tariff panel: rulespec-us duty spine vs the Yale statutory panel.

    Delegates to scripts/generate_us_tariff_panel.py, which evaluates every
    covered (HTS-10 line, country, validity interval) cell of the committed
    Yale panel extract (reference/us-tariff-panel/) through the composed
    rulespec-us us-tariff-duty pipeline via the axiom rules engine and
    grades the per-authority statutory slots and the statutory total
    exactly. The reference leg is a committed, provenance-pinned extract —
    there is no external oracle process at comparison time. On a runner
    without a built axiom rules engine or the rulespec-us tariff spine
    (probed explicitly, BEFORE launching), the committed full report is
    reused, marked as a re-emit so provenance never stamps it fresh
    (#296; same shape as _run_us_tariff_grid). A launched generator that
    fails propagates — its integrity hard-fails (unbridged census codes,
    engine errors) must fail the job, not degrade into a re-emit.
    """
    generator = REPO_ROOT / "scripts" / "generate_us_tariff_panel.py"
    reason = _us_tariff_panel_unavailable_reason()
    if reason is not None:
        # Re-emits must source the UNIQUE COMMITTED (HEAD) full report —
        # never the dashboard copy (truncated for the UI), never an
        # untracked filesystem stray under the gitignored reports/
        # directory, and never mutable worktree/index bytes for the tracked
        # path (a staged or in-place edit is not "committed" — #448 review
        # rounds 2 and 3). The candidate list and the payload bytes both
        # come from HEAD, and the payload is validated before reuse so a
        # truncated or unreconciled artifact cannot re-emit as the full
        # account.
        committed_reports = subprocess.run(
            [
                "git",
                "-C",
                str(REPO_ROOT),
                "ls-tree",
                "-r",
                "--name-only",
                "HEAD",
                "--",
                "reports/",
            ],
            capture_output=True,
            text=True,
            check=True,
            env=_git_env(),
        ).stdout.split()
        candidates = [
            path
            for path in committed_reports
            if fnmatch.fnmatch(
                path, "reports/axiom-yale-us-tariff-panel-all-*.json"
            )
        ]
        if len(candidates) != 1:
            raise SystemExit(
                f"us-tariff-panel generation unavailable ({reason}) and the "
                "committed full report is not uniquely identifiable "
                f"(HEAD candidates: {candidates or 'none'})"
            )
        committed = candidates[0]
        text = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "show", f"HEAD:{committed}"],
            capture_output=True,
            text=True,
            check=True,
            env=_git_env(),
        ).stdout
        head_payload = json.loads(text)
        _validate_us_tariff_panel_payload(head_payload, f"HEAD:{committed}")
        runner["_reemitted_report"] = True
        # Source stamp: the published provenance must say WHOSE numbers
        # these are — the committed report's identity and original
        # generation time — or the re-emission presents as freshly
        # generated on every surface that only reads generated_at
        # (sol stack review F6).
        runner["_reemitted_source"] = {
            "path": str(committed),
            "generated_at": (head_payload.get("provenance") or {}).get(
                "generated_at"
            ),
        }
        print(
            f"us-tariff-panel generation unavailable ({reason}); "
            f"reusing HEAD:{committed}."
        )
        output.write_text(text)
        return
    # Record what will actually run (same env-override honesty as the T0
    # grid runner: the generator honors RULESPEC_US_CHECKOUT and
    # AXIOM_RULES_ENGINE_BINARY). The executable is resolved with the SAME
    # semantics the generator's exec uses (bare name -> PATH only, relative
    # path -> the generator's working directory) and its bytes are hashed
    # BEFORE the generator runs — hashing after execution would let a
    # swapped binary be labelled with the wrong identity, and an
    # exists()-first probe would hash a same-named cwd file PATH execution
    # never touches (#448 review rounds 3 and 4). The sha256 is the
    # VERIFIABLE engine identity; the enclosing checkout's HEAD (recorded
    # below) labels the checkout, not the build, and can postdate the
    # binary.
    checkout, _ = _us_tariff_panel_env()
    runner.setdefault("parameters", {})["rulespec_roots"] = [str(checkout)]
    engine_binary = _us_tariff_panel_engine_binary()
    if engine_binary is not None:
        from axiom_oracles.engine_identity import engine_receipt

        runner["_engine_receipt"] = engine_receipt(engine_binary)
    engine_binary_sha256 = (
        hashlib.sha256(engine_binary.read_bytes()).hexdigest()
        if engine_binary is not None
        else None
    )
    # Launched leg: the generator writes to a run-private path (never a
    # shared slot a previous run could have populated), and the payload is
    # validated before provenance stamping — exit 0 alone does not prove a
    # fresh full report was produced (#448 review round 2).
    with tempfile.TemporaryDirectory(prefix="us-tariff-panel-") as tmpdir:
        fresh = Path(tmpdir) / "report.json"
        subprocess.run(
            [
                "uv",
                "run",
                "--python",
                "3.13",
                "--no-project",
                "--with-editable",
                str(REPO_ROOT),
                "python",
                str(generator),
                "--out",
                str(fresh),
            ],
            check=True,
            cwd=REPO_ROOT,
        )
        text = fresh.read_text()
    _validate_us_tariff_panel_payload(
        json.loads(text), "the generator's run-private output"
    )
    if engine_binary is not None:
        runner["parameters"]["engine_binary"] = str(engine_binary)
        runner["parameters"]["engine_binary_sha256"] = engine_binary_sha256
        # Only claim an enclosing repo when the executable actually lives
        # under that repo's cargo target/ directory — never by fixed
        # parent-depth arithmetic on an arbitrary install path.
        for ancestor in engine_binary.parents:
            if (ancestor / ".git").exists():
                if engine_binary.is_relative_to(ancestor / "target"):
                    runner["axiom_rules_repo"] = str(ancestor)
                break
    output.write_text(text)


def _snap_qc_optional_path(raw: str | Path | None) -> Path | None:
    """Expand a config path value, or return None when it is unset."""
    return _expand_path(raw) if raw else None


def _snap_qc_fiscal_year(params: dict) -> int:
    """Return the fiscal year a SNAP QC suite replays: its config's, else 2024.

    The runner and the provenance writer both call this, so a config without
    ``fiscal_year`` runs FY2024 and records the FY2024 pin.
    """
    return int(params.get("fiscal_year", 2024))


def _snap_qc_cola_marker_reason(rulespec_root: Path, fiscal_year: int) -> str | None:
    """Confirm ``rulespec_root`` carries the target-year SNAP COLA modules.

    The overlay compiles the CO SNAP composition with its COLA module ids
    rewritten from the in-repo fy-2026 vintage to ``fy-<year>-cola``, so the base
    checkout must actually define that vintage under
    ``us/policies/usda/snap/fy-<year>-cola/``. A checkout that predates the
    target vintage is skipped. ``fy-2024-cola`` is on rulespec-us main
    (TheAxiomFoundation/rulespec-us#760); the parameter-set inversion tracked by
    TheAxiomFoundation/rulespec-us#759 retires the overlay once it lands.
    """
    if not rulespec_root.exists():
        return f"rulespec root not found at {rulespec_root}"
    cola_dir = (
        rulespec_root / "us" / "policies" / "usda" / "snap" / f"fy-{fiscal_year}-cola"
    )
    if cola_dir.is_dir() and any(cola_dir.glob("*.yaml")):
        return None
    return (
        f"rulespec checkout has no fy-{fiscal_year}-cola SNAP COLA modules "
        f"at {rulespec_root}"
    )


def _snap_qc_skip_reason(runner: dict, params: dict, fiscal_year: int) -> str | None:
    """Return why the SNAP QC replay cannot run here, or None if it can.

    The replay needs the built ``axiom-rules-engine`` binary, a rulespec-us
    checkout whose SNAP COLA modules are dated for ``fiscal_year`` (the overlay
    base), and the downloaded QC public-use file. Any probe failure — including
    the bridge module still being mid-build — counts as "not runnable" so the
    runner degrades to the committed-report re-emit rather than raising, exactly
    like the EUROMOD runner on a bare CI machine. :func:`_run_snap_qc_compare`
    checks the fiscal year before it calls the probe, so the probe never sees a
    year the loader refuses.
    """
    # The bridge and its snap_populace dependency may lack optional deps or still
    # be mid-build; a failed import means "skip", never a hard error.
    try:
        from axiom_oracles.bridges import snap_populace as snap_microcosm
        from axiom_oracles.bridges.snap_qc_compare import (  # noqa: F401
            run_snap_qc_comparison,
        )
        from axiom_oracles.populations.snap_qc import qc_csv_path
    except ImportError as exc:
        return f"snap_qc_compare bridge unavailable ({exc})"

    # QC public-use file. qc_csv_path returns the path the loader reads, given
    # the same data_dir value _run_snap_qc_compare passes to the bridge. The
    # probe checks that the file exists and leaves the hash to the loader, so a
    # stale CSV fails the run with the loader's error instead of turning into
    # a re-emit.
    qc_file = qc_csv_path(fiscal_year, _snap_qc_optional_path(params.get("data_dir")))
    if not qc_file.exists():
        return f"QC public-use file not found at {qc_file}"

    # Engine binary + rulespec checkout, resolved with the same snap_populace
    # helpers the bridge uses so this precondition matches what the bridge would
    # attempt. Resolution must degrade, never crash the runner.
    try:
        workspace_root = snap_microcosm.resolve_workspace_root(
            _snap_qc_optional_path(
                runner.get("workspace_root") or params.get("workspace_root")
            )
        )
        axiom_binary = snap_microcosm.resolve_axiom_binary(
            workspace_root,
            _snap_qc_optional_path(
                runner.get("axiom_binary")
                or params.get("axiom_binary")
                or os.environ.get("AXIOM_SNAP_QC_AXIOM_BINARY")
            ),
        )
    except Exception as exc:  # probe must degrade, never raise
        return f"engine resolution failed ({exc})"
    if not axiom_binary.exists():
        return f"axiom-rules-engine binary not built at {axiom_binary}"

    rulespec_root = _snap_qc_optional_path(
        runner.get("rulespec_root")
        or params.get("rulespec_root")
        or os.environ.get("AXIOM_SNAP_QC_RULESPEC_ROOT")
    ) or (workspace_root / "rulespec-us")
    return _snap_qc_cola_marker_reason(rulespec_root, fiscal_year)


def _reemit_snap_qc_committed_report(
    runner: dict, params: dict, output: Path, reason: str
) -> None:
    """Re-emit the committed dashboard report as the run output (graceful skip).

    Mirrors ``_run_euromod_synthetic_compare``: when the replay cannot run here,
    reuse the committed dashboard JSON as the run output. The publisher then
    leaves a committed report from a real run byte-for-byte unchanged
    (``_write_dashboard_report``), so a skip never replaces it. Falls back to
    an empty v2 report shell when no committed report exists yet (the first
    run before numbers are checked in).
    """
    dashboard_filename = runner.get("dashboard_filename") or params.get(
        "dashboard_filename", ""
    )
    print(
        f"SNAP QC replay not runnable here ({reason}); re-emitting the committed "
        "dashboard report. Regenerate locally where the engine binary, the "
        "fiscal-year rulespec checkout, and the QC public-use file all exist."
    )
    committed = (
        DASHBOARD_DATA_DIR / dashboard_filename if dashboard_filename else None
    )
    if committed is not None and committed.exists():
        output.write_text(committed.read_text())
        return
    # Each probe names what is missing first. A local path or an error's own
    # text comes after " at " or in brackets, and isn't for a public report.
    reason = re.split(r" at | \(", reason)[0]
    output.write_text(
        json.dumps(
            {
                "schema_version": "axiom.comparison_report.v2",
                "suite": params.get("suite", "co-snap-qc"),
                "population": "snap-qc",
                "case_count": 0,
                "engines": {"left": "snap-qc", "right": "axiom"},
                "aggregates": [],
                "cases": [],
                "mismatches": [],
                "concepts": [],
                "errors": [f"skipped: {reason}"],
                "locales": [],
                "scope": None,
            },
            indent=2,
            sort_keys=True,
        )
    )


def _run_snap_qc_compare(runner: dict, output: Path) -> None:
    """SNAP QC administrative-data replay vs Axiom RuleSpec (in-process).

    Replays the USDA SNAP Quality Control public-use microdata through the Axiom
    SNAP composition and compares the constructed benefit (FSBEN) and stage
    intermediates via ``axiom_oracles.bridges.snap_qc_compare``. Unlike the
    ``axiom-encode`` runners this calls the bridge in-process — the oracle lives
    in this repo, so there is no encoder CLI to shell out to.

    The replay needs three things a shared CI runner does not carry: the built
    ``axiom-rules-engine`` binary, a rulespec-us checkout whose SNAP COLA modules
    are dated for the target fiscal year (the overlay base), and the downloaded
    QC public-use file. The snap-qc suites therefore never run on the bare
    weekly or affected-rerun matrices: they declare ``ci: snap-qc-replay`` (the
    live replay lane, which provisions all three) or, while a composition is
    pending, ``ci: manual``. When any
    prerequisite is absent — or the bridge is still mid-build — this runner
    **skips gracefully**, re-emitting the committed dashboard report exactly like
    ``_run_euromod_synthetic_compare``; that re-emission never replaces a
    committed real report. Regenerate the committed numbers with a supervised run
    where all three exist.
    """
    params = runner["parameters"]
    fiscal_year = _snap_qc_fiscal_year(params)
    jurisdiction = str(params.get("jurisdiction", "us-co"))

    # The loader refuses a year without a pin (ValueError) or without a CSV
    # hash (QcCsvVerificationError) before it looks for a file. The runner
    # raises the same error here, before the skip probe imports the bridge or
    # looks for the CSV, so such a year stops the run with the loader's message
    # and never re-emits, even when the bridge fails to import. This import
    # sits outside the probe's ImportError skip, so a loader that cannot
    # import stops the run too.
    from axiom_oracles.populations.snap_qc import require_csv_pin

    require_csv_pin(fiscal_year)

    skip_reason = _snap_qc_skip_reason(runner, params, fiscal_year)
    if skip_reason is not None:
        # A re-emitted run used no checkout, so its provenance must record no
        # RuleSpec commit: today's would make the old numbers look fresh (#296).
        runner["_reemitted_report"] = True
        _reemit_snap_qc_committed_report(runner, params, output, skip_reason)
        return

    # Imported here (not at module scope) so the script stays importable while
    # the bridge is mid-build; the skip path above already caught an ImportError.
    from axiom_oracles.bridges.snap_qc_compare import (
        resolve_rulespec_root,
        resolve_workspace_root,
        run_snap_qc_comparison,
    )

    # The bridge resolves both the same way. Resolving them here lets
    # provenance read the commit of the checkout this run really used.
    workspace_root = resolve_workspace_root(
        _snap_qc_optional_path(
            runner.get("workspace_root") or params.get("workspace_root")
        )
    )
    rulespec_root = resolve_rulespec_root(
        workspace_root,
        _snap_qc_optional_path(
            runner.get("rulespec_root") or params.get("rulespec_root")
        ),
    )
    runner["_snap_qc_rulespec_root"] = str(rulespec_root)
    runner["_repository_relative_paths"] = True

    raw_sample = params.get("sample_size")
    sample_size = None if raw_sample in (None, 0, "0") else int(raw_sample)

    report = run_snap_qc_comparison(
        fiscal_year=fiscal_year,
        jurisdiction=jurisdiction,
        sample_size=sample_size,
        months=params.get("months"),
        tolerance=float(params.get("tolerance", 0.0)),
        stage_tolerance=float(params.get("stage_tolerance", 1.0)),
        workspace_root=workspace_root,
        rulespec_root=rulespec_root,
        # The AXIOM_SNAP_QC_AXIOM_BINARY env fallback lives inside
        # run_snap_qc_comparison itself (next to the loader's
        # AXIOM_SNAP_QC_DATA_DIR); only an explicit config value is threaded
        # from here.
        axiom_binary=_snap_qc_optional_path(
            runner.get("axiom_binary") or params.get("axiom_binary")
        ),
        data_dir=_snap_qc_optional_path(params.get("data_dir")),
        include_special_programs=bool(params.get("include_special_programs", False)),
        keep_overlay=bool(params.get("keep_overlay", False)),
    )
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")




def _run_spsm_ca_compare(runner: dict, output: Path) -> None:
    """Statistics Canada SPSD/M lanes (licensed local install required).

    Shells to the lane's generator, which runs SPSM under Wine over the
    full licensed database and writes an aggregate-only dashboard report
    carrying the SPSD/M Licence s.4.1 attribution notice. The generator
    hard-fails with installation instructions when no licensed Package is
    present, so CI (which cannot hold a licence) never silently produces
    an empty report.
    """
    del output  # the generator writes the dashboard artifact directly
    script = REPO_ROOT / "scripts" / "generate_ca_federal_tax_spsm.py"
    subprocess.run(
        [sys.executable, str(script), "--run-spsm"],
        check=True,
        cwd=REPO_ROOT,
    )

def _run_us_tariff_schedule(runner: dict, output: Path) -> None:
    """Publish the completed, separately sharded C1 campaign report."""
    del runner
    subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts/us_tariff_schedule_campaign.py"), "report"],
        check=True,
        cwd=REPO_ROOT,
    )
    shutil.copyfile(REPO_ROOT / "conformance/detail/us-tariff-schedule.json", output)

def _run_de_axiom_oracle_compare(runner: dict, output: Path) -> None:
    """Build one pinned DE Axiom↔oracle unified tuple record.

    The producer owns exact-ref inspection and its pre-signing pending record;
    keeping this registry wrapper thin makes the affected-rerun dispatch name
    the same callable developers run locally.  The private verified pin is
    stamped only after that producer accepts the configured commit/tree.
    """

    module_path = REPO_ROOT / "scripts" / "de_axiom_legs.py"
    spec = importlib.util.spec_from_file_location("_de_axiom_legs_runner", module_path)
    if spec is None or spec.loader is None:
        raise SystemExit("cannot load scripts/de_axiom_legs.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.run_registered_leg(runner, output)
    params = runner.get("parameters") or {}
    pin = params.get("rulespec_upstream_sha")
    if pin:
        params[_VERIFIED_RULESPEC_UPSTREAM_SHA] = str(pin)

RUNNERS = {
    "al-income-tax-2025-ecps": _run_al_income_tax_2025_ecps,
    "axiom-encode-snap-ecps-compare": _run_axiom_encode_snap_ecps_compare,
    "axiom-encode-tax-ecps-compare": _run_axiom_encode_tax_ecps_compare,
    "axiom-encode-uk-efrs-compare": _run_axiom_encode_uk_efrs_compare,
    "axiom-oracles-compare": _run_axiom_oracles_compare,
    "euromod-synthetic-compare": _run_euromod_synthetic_compare,
    "federal-tax-liability-grid": _run_federal_tax_liability_grid,
    "gettsim-synthetic-compare": _run_gettsim_synthetic_compare,
    "de-axiom-oracle-compare": _run_de_axiom_oracle_compare,
    "snap-abawd-boundary-grid": _run_snap_abawd_boundary_grid,
    "snap-qc-compare": _run_snap_qc_compare,
    "spsm-ca-compare": _run_spsm_ca_compare,
    "state-income-tax-liability-grid": _run_state_income_tax_liability_grid,
    "state-ui-grid": _run_state_ui_grid,
    "uk-council-tax-reduction-grid": _run_uk_council_tax_reduction_grid,
    "uk-capital-gains-tax-grid": _run_uk_capital_gains_tax_grid,
    "uk-business-rates-grid": _run_uk_business_rates_grid,
    "uk-lbtt-ltt-grid": _run_uk_lbtt_ltt_grid,
    "uk-winter-fuel-payment-pe-grid": _run_uk_winter_fuel_payment_pe_grid,
    "uk-attendance-allowance-pe-grid": _run_uk_attendance_allowance_pe_grid,
    "uk-tax-free-childcare-pe-grid": _run_uk_tax_free_childcare_pe_grid,
    "uk-vat-grid": _run_uk_vat_grid,
    "uk-fuel-duty-grid": _run_uk_fuel_duty_grid,
    "uk-tv-licence-grid": _run_uk_tv_licence_grid,
    "uk-national-insurance-pe-grid": _run_uk_national_insurance_pe_grid,
    "us-tariff-grid": _run_us_tariff_grid,
    "us-tariff-panel": _run_us_tariff_panel,
    "us-tariff-schedule": _run_us_tariff_schedule,
}


def _run_sanity(name: str) -> int:
    """Run a comparison's sanity fixtures via the CLI's `sanity` command.

    Reuses the same uv subprocess shape and PE certification override as
    the population comparison so engines see the same environment. Returns
    the CLI's exit code (non-zero on any failure).
    """
    config = _load_comparison(name)
    fixtures_path = COMPARISONS_DIR / f"{name}.fixtures.yaml"
    if not fixtures_path.exists():
        print(f"No fixtures file at {fixtures_path}", file=sys.stderr)
        return 2
    params = config["runner"]["parameters"]
    pe_pins = _resolve_pe_oracle_pins(params)
    axiom_rules_repo = _resolve_path(
        config["runner"].get("axiom_rules_repo", "$HOME/axiom-rules"),
        "axiom_rules_repo",
    )
    engines = {params.get("left", "axiom"), params.get("right", "policyengine")}
    compiled_program_sha: str | None = None
    if "axiom" in engines:
        _ensure_engine_binary(axiom_rules_repo, kind="release")
        compiled_program_sha = _ensure_composed_axiom_program(params, axiom_rules_repo)
    cmd = [
        "uv",
        "run",
        "--python",
        str(params.get("python", "3.14")),
        "--no-project",
        "--isolated",
        "--with-editable",
        str(REPO_ROOT),
        *_pe_oracle_with_args(pe_pins),
        "python",
        "-c",
        _PE_CERT_OVERRIDE,
        "sanity",
        str(fixtures_path),
        "--left",
        params.get("left", "axiom"),
        "--right",
        params.get("right", "policyengine"),
        "--axiom-engine-binary",
        str(axiom_rules_repo / "target" / "release" / "axiom-rules-engine"),
    ]
    if params.get("axiom_compiled_program"):
        compiled_program = (
            _expand_path(params["axiom_compiled_program"])
            if params.get("axiom_program")
            else _resolve_path(
                params["axiom_compiled_program"], "axiom_compiled_program"
            )
        )
        cmd.extend([
            "--axiom-compiled-program",
            str(compiled_program),
        ])
        compiled_sha = params.get("axiom_compiled_program_sha256") or compiled_program_sha
        if compiled_sha:
            cmd.extend(["--axiom-compiled-program-sha256", str(compiled_sha)])
    if params.get("jurisdiction_fips"):
        cmd.extend(["--jurisdiction-fips", str(params["jurisdiction_fips"])])
    result = subprocess.run(cmd, cwd=REPO_ROOT)
    return result.returncode


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _load_comparison(name: str) -> dict:
    path = COMPARISONS_DIR / f"{name}.yaml"
    if not path.exists():
        available = sorted(p.stem for p in COMPARISONS_DIR.glob("*.yaml"))
        raise SystemExit(
            f"unknown comparison {name!r}; available: {', '.join(available)}"
        )
    config = yaml.safe_load(path.read_text())
    if not isinstance(config, dict):
        raise SystemExit(f"comparison config {path.name!r} must be a mapping")
    declared = config.get("name")
    if declared != name:
        raise SystemExit(
            f"comparison config {path.name!r} declares name {declared!r}; "
            f"expected {name!r} to match its registry selector"
        )
    return config


def _canonical_record_path(config: dict) -> Path | None:
    """Resolve an optional fixed comparison record without path traversal.

    Most runners publish a dated full report plus a dashboard copy.  Unified
    tuple records are instead stable certificate inputs under ``comparisons``;
    the dated report remains useful run evidence, while this exact copy is the
    registry/selector surface and is regenerated on every run.
    """

    raw = (config.get("artifacts") or {}).get("canonical_record")
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip() or Path(raw).is_absolute():
        raise SystemExit("artifacts.canonical_record must be a repo-relative path")
    target = (REPO_ROOT / raw).resolve()
    comparisons_root = (REPO_ROOT / "comparisons").resolve()
    if comparisons_root not in target.parents:
        raise SystemExit("artifacts.canonical_record must stay under comparisons/")
    return target


def _write_canonical_record(source: Path, target: Path) -> None:
    """Atomically publish the exact stamped full record at its stable path."""

    _write_canonical_record_bytes(source.read_bytes(), target)


def _write_canonical_record_bytes(payload: bytes, target: Path) -> None:
    """Atomically publish canonical bytes without mutating producer evidence."""

    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(
        dir=target.parent,
        prefix=f".{target.name}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _resolve_path(raw: str, field: str) -> Path:
    expanded = _expand_path(raw)
    if not expanded.exists():
        env_override = {
            "axiom_encode_repo": "AXIOM_ENCODE_REPO",
            "axiom_rules_repo": "AXIOM_RULES_REPO",
        }.get(field)
        if env_override and os.environ.get(env_override):
            expanded = Path(
                os.path.expandvars(os.path.expanduser(os.environ[env_override]))
            ).resolve()
            # A substituted checkout is not the one the suite declared —
            # say so loudly instead of silently unpinning the identity.
            print(
                f"WARNING: {field}: declared path {raw!r} does not exist; "
                f"substituting ${env_override}={expanded}. If the suite "
                "pins a revision, verification below still applies.",
                file=sys.stderr,
            )
    if not expanded.exists():
        raise SystemExit(f"{field}: path does not exist: {expanded}")
    return expanded


def _git_toplevel_head(path: Path) -> str | None:
    """HEAD of the git checkout rooted exactly at ``path`` (else None).

    ``git -C`` walks upward, so a plain directory inside some unrelated
    repository would otherwise report the parent's HEAD — anchoring on
    ``--show-toplevel`` keeps a non-checkout from borrowing an identity.
    """
    try:
        if _git_toplevel(path) != str(path.resolve()):
            return None
        return _git_sha(path)
    except OSError:
        return None


def _parse_allow_unpinned_rulespec(runner: dict, params: dict) -> bool:
    """Strictly parse allow_unpinned_rulespec; only literal boolean True opts in."""
    for container_name, container in (("parameters", params), ("runner", runner)):
        if "allow_unpinned_rulespec" in container:
            value = container["allow_unpinned_rulespec"]
            if not isinstance(value, bool):
                raise SystemExit(
                    f"{container_name}.allow_unpinned_rulespec must be a literal "
                    f"boolean (true or false), got {value!r}"
                )
            return value
    return False


def _is_git_hex_revision(value: str, *, min_len: int = 7) -> bool:
    return (
        min_len <= len(value) <= 40
        and all(ch in "0123456789abcdefABCDEF" for ch in value)
    )


def _verify_clean_pinned_checkout(
    path: Path,
    expected_revision: str,
    label: str,
    expected_tree: str | None = None,
) -> None:
    """Verify a pinned checkout matches its commit, tree, and is clean.

    Checks both ``git status --porcelain --untracked-files=all`` (untracked
    files and ordinary edits) and ``worktree_attestation`` (which also catches
    tracked modifications hidden by ``skip-worktree`` or ``assume-unchanged``).
    """
    from axiom_oracles.provenance import worktree_attestation

    rev = expected_revision.strip().lower()
    if not _is_git_hex_revision(rev):
        raise SystemExit(
            f"{label}: invalid pinned revision {expected_revision!r}; "
            "expected a 7-40 character hexadecimal Git commit SHA"
        )
    head = _git_toplevel_head(path)
    if head is None:
        raise SystemExit(
            f"{label}: cannot verify pinned revision {expected_revision}; "
            f"{path} is not a git checkout"
        )
    head_norm = head.strip().lower()
    matched = head_norm == rev if len(rev) == 40 else head_norm.startswith(rev)
    if not matched:
        raise SystemExit(
            f"{label}: {path} is at {head_norm[:12]}, but the suite pins "
            f"{expected_revision}; refusing to run a drifted checkout"
        )
    try:
        status = subprocess.run(
            ["git", "-C", str(path), "status", "--porcelain", "--untracked-files=all"],
            capture_output=True,
            text=True,
            check=True,
            env=_git_env(),
        ).stdout
        head_tree = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--verify", "HEAD^{tree}"],
            capture_output=True,
            text=True,
            check=True,
            env=_git_env(),
        ).stdout.strip().lower()
        commit_tree = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--verify", f"{rev}^{{tree}}"],
            capture_output=True,
            text=True,
            check=True,
            env=_git_env(),
        ).stdout.strip().lower()
    except (OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit(
            f"{label}: cannot verify clean tree for {path} at {expected_revision}: {exc}"
        ) from exc
    if status.strip():
        raise SystemExit(
            f"{label}: {path} has working-tree changes (dirty or untracked files); "
            f"refusing to run against pinned revision {expected_revision}"
        )
    attestation = worktree_attestation(path, reference=head_norm)
    if attestation.get("dirty") is not False:
        raise SystemExit(
            f"{label}: {path} failed clean worktree attestation (dirty={attestation.get('dirty')!r}); "
            f"refusing to run against pinned revision {expected_revision}"
        )
    head_after = _git_toplevel_head(path)
    if head_after is None or head_after.strip().lower() != head_norm:
        raise SystemExit(
            f"{label}: {path} HEAD changed while verifying pinned revision {expected_revision}"
        )
    if head_tree != commit_tree:
        raise SystemExit(
            f"{label}: {path} HEAD^{{tree}} ({head_tree[:12]}) does not match "
            f"pinned commit tree ({commit_tree[:12]})"
        )
    if expected_tree is not None:
        tree_pin = expected_tree.strip().lower()
        if len(tree_pin) != 40 or not _is_git_hex_revision(tree_pin, min_len=40):
            raise SystemExit(
                f"{label}: invalid pinned tree {expected_tree!r}; "
                "expected a 40-character hexadecimal Git tree SHA"
            )
        if head_tree != tree_pin:
            raise SystemExit(
                f"{label}: {path} HEAD^{{tree}} ({head_tree[:12]}) does not match "
                f"pinned tree {expected_tree}; refusing to run a drifted checkout"
            )


def _verify_declared_pins(config: dict) -> None:
    """Fail loudly when a pinned checkout does not hold its declared clean revision.

    Suites that point ``axiom_rules_repo`` / ``axiom_rulespec_repo_roots``
    at pre-materialized worktrees may declare the revision those
    directories must hold (``axiom_rules_repo_revision``,
    ``axiom_rulespec_repo_roots_revision``). Directory names are not
    provenance: a drifted or dirty worktree would otherwise silently regenerate
    wrong-vintage numbers while the suite claims the pin.
    """
    runner = config.get("runner") or {}
    params = runner.get("parameters") or {}

    def _declared_field(field: str) -> tuple[bool, object]:
        if field in params:
            return True, params[field]
        if field in runner:
            return True, runner[field]
        return False, None

    def _require_nonempty_str(field: str, raw_val: object) -> str:
        if not isinstance(raw_val, str) or not raw_val.strip():
            raise SystemExit(
                f"{field} is declared but empty/invalid ({raw_val!r}); refusing to skip verification"
            )
        return raw_val.strip()

    has_engine_rev, raw_engine_rev = _declared_field("axiom_rules_repo_revision")
    has_engine_tree, raw_engine_tree = _declared_field("axiom_rules_repo_tree")
    if has_engine_tree and not has_engine_rev:
        raise SystemExit(
            "axiom_rules_repo_tree declared without axiom_rules_repo_revision"
        )
    if has_engine_rev:
        expected_engine = _require_nonempty_str("axiom_rules_repo_revision", raw_engine_rev)
        expected_engine_tree = (
            _require_nonempty_str("axiom_rules_repo_tree", raw_engine_tree)
            if has_engine_tree
            else None
        )
        has_raw_repo, raw_repo = _declared_field("axiom_rules_repo")
        if not has_raw_repo or not raw_repo:
            raise SystemExit(
                "axiom_rules_repo_revision declared without axiom_rules_repo"
            )
        path = _resolve_path(str(raw_repo), "axiom_rules_repo")
        _verify_clean_pinned_checkout(
            path,
            expected_engine,
            "axiom_rules_repo",
            expected_tree=expected_engine_tree,
        )

    if "axiom_rulespec_repo_roots" in runner:
        raise SystemExit(
            "axiom_rulespec_repo_roots must be declared under runner.parameters, not runner"
        )
    has_rs_rev, raw_rs_rev = _declared_field("axiom_rulespec_repo_roots_revision")
    has_rs_tree, raw_rs_tree = _declared_field("axiom_rulespec_repo_roots_tree")
    if has_rs_tree and not has_rs_rev:
        raise SystemExit(
            "axiom_rulespec_repo_roots_tree declared without axiom_rulespec_repo_roots_revision"
        )
    if has_rs_rev:
        expected_rulespec = _require_nonempty_str(
            "axiom_rulespec_repo_roots_revision", raw_rs_rev
        )
        expected_rulespec_tree = (
            _require_nonempty_str("axiom_rulespec_repo_roots_tree", raw_rs_tree)
            if has_rs_tree
            else None
        )
        if "axiom_rulespec_repo_roots" not in params or not params["axiom_rulespec_repo_roots"]:
            raise SystemExit(
                "axiom_rulespec_repo_roots_revision declared without "
                "runner.parameters.axiom_rulespec_repo_roots"
            )
        raw_roots = params["axiom_rulespec_repo_roots"]
        raw_parts = [part for part in str(raw_roots).split(os.pathsep) if part]
        from axiom_oracles.engine_compat import explicit_engine_roots

        base_roots = [
            _resolve_path(part, "axiom_rulespec_repo_roots")
            for part in raw_parts
        ]
        exported_roots = _rulespec_repo_roots_env([str(path) for path in base_roots])
        # Collect every canonical engine checkout that either the adapter's
        # normalized AXIOM_RULESPEC_REPO_ROOTS walk OR composed-runner direct
        # root resolution can consume (excluding noncanonical overrides/symlinks
        # that explicit_engine_roots ignores).
        discovery_inputs: list[Path] = list(
            _normalized_exported_rulespec_roots(exported_roots)
        )
        for direct_root in base_roots:
            if direct_root not in discovery_inputs:
                discovery_inputs.append(direct_root)
        for raw_compose_root in params.get("rulespec_roots") or []:
            compose_path = _resolve_path(str(raw_compose_root), "rulespec_roots")
            if compose_path not in discovery_inputs:
                discovery_inputs.append(compose_path)
            for parent in compose_path.parents:
                if parent.name.startswith("rulespec-"):
                    if parent not in discovery_inputs:
                        discovery_inputs.append(parent)
                    break
        effective_roots = explicit_engine_roots(discovery_inputs)
        if not effective_roots:
            raise SystemExit(
                f"axiom_rulespec_repo_roots: cannot verify pinned revision "
                f"{expected_rulespec}; no canonical rulespec-<cc> checkout under {raw_roots}"
            )
        for candidate in effective_roots:
            _verify_clean_pinned_checkout(
                candidate,
                expected_rulespec,
                f"axiom_rulespec_repo_roots ({candidate.name})",
                expected_tree=expected_rulespec_tree,
            )


def _normalized_exported_rulespec_roots(exported_roots: str) -> list[Path]:
    """Apply the exact ``rulespec-*`` parent lifting used by ``adapters/axiom/runner.py``."""
    normalized: list[Path] = []
    for part in exported_roots.split(os.pathsep):
        if not part:
            continue
        candidate = Path(part).expanduser()
        if candidate.name.startswith("rulespec-"):
            candidate = candidate.parent
        if candidate not in normalized:
            normalized.append(candidate)
    return normalized


def _rulespec_repo_roots_env(base_roots: list[str]) -> str:
    """AXIOM_RULESPEC_REPO_ROOTS value honoring AXIOM_RULESPEC_US_ROOT.

    With the override set, children (compile, compare) must find
    ``rulespec-us`` at the override rather than through the developer
    checkout under the configured root — prepend the override's parent so it
    wins repo resolution while other repos still resolve under the
    configured roots.
    """
    roots = list(base_roots)
    override = os.environ.get("AXIOM_RULESPEC_US_ROOT")
    if override:
        roots.insert(0, str(Path(override).resolve().parent))
    return os.pathsep.join(dict.fromkeys(roots))


def _expand_path(raw: str | Path) -> Path:
    expanded = os.path.expandvars(os.path.expanduser(str(raw)))
    # AXIOM_RULESPEC_US_ROOT reroutes the canonical `$HOME/rulespec-us`
    # checkout (mirroring the AXIOM_RULES_REPO / AXIOM_ENCODE_REPO overrides)
    # so comparisons can run against a pinned clean snapshot instead of
    # whatever branch the developer's working checkout happens to be on —
    # `$HOME/rulespec-us` is often a symlink into an active feature worktree,
    # and provenance must not silently record its WIP sha.
    override = os.environ.get("AXIOM_RULESPEC_US_ROOT")
    if override:
        canonical = os.path.join(os.path.expanduser("~"), "rulespec-us")
        if expanded == canonical or expanded.startswith(canonical + os.sep):
            expanded = override + expanded[len(canonical):]
    # AXIOM_RULESPEC_UK_ROOT does the same for the UK case-grid suites'
    # canonical `$HOME/TheAxiomFoundation/rulespec-uk` checkout.
    uk_override = os.environ.get("AXIOM_RULESPEC_UK_ROOT")
    if uk_override:
        canonical = os.path.join(
            os.path.expanduser("~"), "TheAxiomFoundation", "rulespec-uk"
        )
        if expanded == canonical or expanded.startswith(canonical + os.sep):
            expanded = uk_override + expanded[len(canonical):]
    return Path(expanded).resolve()


def _ensure_engine_binary(repo: Path, *, kind: str) -> dict:
    from axiom_oracles.engine_identity import ensure_engine_binary

    cmd = ["cargo", "build", "--locked", "--jobs", "4", "--bin", "axiom-rules-engine"]
    if kind == "release":
        cmd.append("--release")

    def build(command, **kwargs):
        print(f"Building {kind} axiom-rules-engine in {repo}...")
        return subprocess.run(command, **kwargs)

    # A cached target/ can hold an unreceipted or older binary; only one
    # receipted for this checkout's HEAD is reused.
    return ensure_engine_binary(
        repo, repo / "target" / kind / "axiom-rules-engine", cmd, run=build
    )


def _resolve_upstream_rulespec_pin(
    runner: dict,
    params: dict,
    *,
    allow_repo_roots_pin: bool = True,
) -> tuple[str | None, str | None]:
    """Resolve and validate declared upstream RuleSpec pin keys.

    Matches ``scripts/generate_affected_map.py`` so execution and affected-map
    generation never disagree on which pin wins:
    - ``rulespec_upstream_sha`` / ``rulespec_upstream_tree`` live under
      ``runner.parameters`` (never ``runner``).
    - ``axiom_rulespec_repo_roots_revision`` / ``axiom_rulespec_repo_roots_tree``
      may live under ``runner.parameters`` or ``runner`` (if both are present
      they must match).
    - Empty/non-string declarations and tree-only declarations fail closed
      before any ``allow_unpinned_rulespec`` opt-in is considered.
    """
    for forbidden in ("rulespec_upstream_sha", "rulespec_upstream_tree"):
        if forbidden in runner:
            raise SystemExit(
                f"{forbidden} must be declared under runner.parameters, not runner"
            )

    def _require_nonempty_str(field: str, raw_val: object) -> str:
        if not isinstance(raw_val, str) or not raw_val.strip():
            raise SystemExit(
                f"{field} is declared but empty/invalid ({raw_val!r}); refusing to skip verification"
            )
        return raw_val.strip()

    has_sha = "rulespec_upstream_sha" in params
    has_tree = "rulespec_upstream_tree" in params
    if has_tree and not has_sha:
        raise SystemExit("rulespec_upstream_tree declared without rulespec_upstream_sha")
    if has_sha:
        sha = _require_nonempty_str("rulespec_upstream_sha", params["rulespec_upstream_sha"])
        tree = (
            _require_nonempty_str("rulespec_upstream_tree", params["rulespec_upstream_tree"])
            if has_tree
            else None
        )
        return sha, tree

    def _declared_field(field: str) -> tuple[bool, object]:
        in_params = field in params
        in_runner = field in runner
        if in_params and in_runner and params[field] != runner[field]:
            raise SystemExit(
                f"{field} declared with conflicting values in runner.parameters "
                f"({params[field]!r}) and runner ({runner[field]!r})"
            )
        if in_params:
            return True, params[field]
        if in_runner:
            return True, runner[field]
        return False, None

    has_rev, raw_rev = _declared_field("axiom_rulespec_repo_roots_revision")
    has_rev_tree, raw_rev_tree = _declared_field("axiom_rulespec_repo_roots_tree")
    if (has_rev or has_rev_tree) and not allow_repo_roots_pin:
        raise SystemExit(
            "grid suites must pin rulespec_upstream_sha/rulespec_upstream_tree, "
            "not axiom_rulespec_repo_roots_revision"
        )
    if has_rev_tree and not has_rev:
        raise SystemExit(
            "axiom_rulespec_repo_roots_tree declared without axiom_rulespec_repo_roots_revision"
        )
    if has_rev:
        rev = _require_nonempty_str("axiom_rulespec_repo_roots_revision", raw_rev)
        rev_tree = (
            _require_nonempty_str("axiom_rulespec_repo_roots_tree", raw_rev_tree)
            if has_rev_tree
            else None
        )
        return rev, rev_tree
    return None, None


def _ensure_rulespec_us_checkout(
    remote: str,
    revision: str | None = None,
    *,
    allow_unpinned: bool = False,
    expected_tree: str | None = None,
) -> Path:
    """Fresh scratch clone of rulespec-us at a pinned commit revision.

    Refuses floating default-branch clones unless ``allow_unpinned=True`` is
    explicitly set for suites that intentionally track ``rulespec-us`` main.
    With ``revision``, the exact commit is fetched into the shallow clone,
    checked out detached, and verified clean at that commit.
    """
    if not isinstance(allow_unpinned, bool):
        raise SystemExit(
            f"allow_unpinned must be a literal boolean (true or false), got {allow_unpinned!r}"
        )
    if revision is not None:
        if not isinstance(revision, str) or not revision.strip():
            raise SystemExit(
                f"rulespec checkout revision is empty/invalid ({revision!r}); "
                "expected a 7-40 character hex commit SHA"
            )
        rev: str | None = revision.strip().lower()
    else:
        rev = None
    if expected_tree is not None and rev is None:
        raise SystemExit(
            "rulespec checkout expected_tree requires a pinned commit revision"
        )
    if rev is None:
        if not allow_unpinned:
            raise SystemExit(
                "rulespec checkout requires a pinned commit revision "
                "(rulespec_upstream_sha / axiom_rulespec_repo_roots_revision); "
                "refusing to clone an unpinned default branch"
            )
    elif not _is_git_hex_revision(rev):
        raise SystemExit(
            f"rulespec checkout requires a 7-40 character hex commit SHA, got {revision!r}"
        )

    workspace = Path(tempfile.mkdtemp(prefix="oracle-compare."))
    target = workspace / "rulespec-us"
    print(f"Cloning rulespec-us into {target}...")
    subprocess.run(
        ["git", "-C", str(workspace), "clone", "--depth", "1", "--quiet", remote, str(target)],
        check=True,
        env=_git_env(),
    )
    if rev is not None:
        print(f"Materializing pinned rulespec-us revision {rev[:12]}...")
        subprocess.run(
            ["git", "-C", str(target), "fetch", "--depth", "1", "--quiet",
             "origin", rev],
            check=True,
            env=_git_env(),
        )
        subprocess.run(
            ["git", "-C", str(target), "checkout", "--detach", "--quiet",
             rev],
            check=True,
            env=_git_env(),
        )
        _verify_clean_pinned_checkout(
            target, rev, "rulespec-us clone", expected_tree=expected_tree
        )
    return target


def _git_head_sha(repo: Path) -> str | None:
    """Best-effort HEAD SHA of a checkout; None when unresolvable."""
    return _git_sha(repo)


def _print_summary(output: Path) -> None:
    data = json.loads(output.read_text())
    print()
    if "compared_values" in data:
        cv = data["compared_values"]
        # mismatch_count includes uncompared pairs (engine errors), which
        # compared_values excludes; agreement is over compared pairs only.
        uncompared = data.get("uncompared_mismatches", 0) or 0
        mc = max(0, data["mismatch_count"] - uncompared)
        od = data.get("oracle_divergence_count", 0)
        differences = mc + od
        pct = 100 * (cv - differences) / cv if cv else 0
        print(f"Compared values:   {cv}")
        print(f"Differences:       {differences}")
        print(f"Mismatches:        {mc}")
        if od:
            print(f"Known PE issues:   {od}")
        if uncompared:
            print(f"Uncompared:        {uncompared} (engine errors: {len(data.get('errors') or [])})")
        print(f"Agreement:         {pct:.4f}%")
        from collections import defaultdict

        by_surface = defaultdict(lambda: [0, 0])
        for row in data.get("output_summary", []):
            by_surface[row["surface"]][0] += row["compared"]
            by_surface[row["surface"]][1] += (
                max(0, row["mismatches"] - row.get("uncompared_mismatches", 0))
                + row.get("oracle_divergences", 0)
            )
        print()
        for surf, (c, m) in sorted(by_surface.items(), key=lambda x: -x[1][1]):
            p = 100 * (c - m) / c if c else 0
            print(f"  {surf:30s}  {c - m}/{c} ({p:6.2f}%)  differences={m}")
    elif "case_count" in data:
        cc = data.get("case_count", 0)
        if coverage := (data.get("summary") or {}).get("output_coverage"):
            print(coverage)
        mm = sum(len(c.get("mismatches", []) or []) for c in data.get("cases", []))
        if not mm:
            # Reports whose case rows carry no per-case mismatch lists (the
            # SNAP QC bridge) count mismatches at the summary/top level.
            mm = (data.get("summary") or {}).get(
                "mismatch_count", len(data.get("mismatches") or [])
            )
        print(f"Cases:             {cc}")
        print(f"Mismatch entries:  {mm}")
        agg = data.get("aggregates") or []
        summary = data.get("summary") or {}
        concepts = {canonical_concept_id(a.get("concept")) for a in agg}
        # Hierarchical reports repeat their parents' pairs in component rows.
        uncompared = summary.get(
            "uncompared_mismatches",
            sum(
                a.get("uncompared_mismatches", 0) or 0
                for a in agg
                if not (a.get("parent") and canonical_concept_id(a["parent"]) in concepts)
            ),
        )
        if uncompared:
            errors = summary.get("error_count", len(data.get("errors") or []))
            print(f"Uncompared:        {uncompared} (engine errors: {errors})")
        if agg:
            print()
            for a in agg[:8]:
                compared = a.get("compared", a.get("comparison_count", 0))
                matched = a.get("matched", a.get("match_count"))
                uncompared = a.get("uncompared_mismatches", 0) or 0
                if matched is None:
                    matched = compared - max(0, a.get("mismatch_count", 0) - uncompared)
                line = (
                    f"  {a.get('concept', '?'):40s}  "
                    f"compared={compared}  "
                    f"matched={matched}"
                )
                if uncompared:
                    line += f"  uncompared={uncompared}"
                # Surface positive-rate context for binary concepts so the
                # reader can tell whether "agreement" is real agreement or
                # both-engines-returning-the-dominant-value agreement.
                if a.get("comparison") != "amount" and "left_positive_rate" in a:
                    line += (
                        f"  left+={a['left_positive_rate']:.0f}%"
                        f"  right+={a['right_positive_rate']:.0f}%"
                    )
                print(line)
            _print_quality_flags(agg)
    else:
        print("(unknown report shape — committed JSON for offline inspection)")


def _print_quality_flags(aggregates: list) -> None:
    """Print loud, separable alarms for degenerate positive rates.

    Quality flags computed in report.py travel attached to each aggregate
    row; rendering them as a dedicated block (not nested inside the per-
    concept table) is what makes them visible at a glance.
    """
    flags = [
        (a.get("concept", "?"), flag)
        for a in aggregates
        for flag in (a.get("quality_flags") or [])
    ]
    if not flags:
        return
    print()
    print("!! QUALITY ALARMS")
    for concept, flag in flags:
        print(f"  [{flag.get('severity', '?').upper()}] {concept}")
        print(f"    {flag.get('code', '?')}: {flag.get('message', '')}")


# ---------------------------------------------------------------------------
# Dashboard adapter
# ---------------------------------------------------------------------------


def _adapt_to_v2(raw_path: Path, runner_type: str, config: dict, *, suite: str) -> dict:
    return _adapt_raw_to_v2(
        json.loads(raw_path.read_text()), runner_type, config, suite=suite
    )


def _adapt_raw_to_v2(raw: dict, runner_type: str, config: dict, *, suite: str) -> dict:
    """``_adapt_to_v2`` over an already-parsed report."""
    if runner_type == "axiom-encode-tax-ecps-compare":
        adapted = _adapt_tax_ecps_to_v2(raw, config, suite=suite)
    elif runner_type == "axiom-encode-uk-efrs-compare":
        adapted = _adapt_uk_efrs_to_v2(raw, config, suite=suite)
    else:
        adapted = raw
    diagnostic_provenance = _preserve_relation_binding_diagnostics({}, raw.get("provenance"))
    if diagnostic_provenance:
        adapted["provenance"] = {**adapted.get("provenance", {}), **diagnostic_provenance}
    raw_provenance = raw.get("provenance")
    if isinstance(raw_provenance, dict) and "engine" in raw_provenance:
        # Format adapters may reconstruct provenance. Identity still belongs
        # to the source results, including unresolved historical fields.
        adapted.setdefault("provenance", {})["engine"] = raw_provenance["engine"]
    # axiom-oracles-compare already emits v2 — pass through, but override
    # the suite with the comparison-config value. The upstream report
    # stamps the population/synthetic-subset name (e.g. "nyc-synthetic"),
    # not the per-comparison identity, so without this override every
    # state's SNAP report collapses into one suite bucket in the
    # dashboard's suite selector.
    adapted["suite"] = suite
    return adapted


def _adapt_uk_efrs_to_v2(raw: dict, config: dict, *, suite: str) -> dict:
    """Convert uk-efrs-compare output to axiom.comparison_report.v2."""
    from collections import Counter, defaultdict

    from axiom_oracles.bridges.efrs_uk import SURFACE_SPECS
    from axiom_oracles.conformance.observations import json_output_values

    dashboard_config = config.get("dashboard") or {}
    parent_concept = dashboard_config.get("parent_concept", UK_UNIVERSAL_CREDIT_PARENT)
    parent_category = dashboard_config.get("parent_category", "benefits")
    parent_description = dashboard_config.get(
        "parent_description", "Universal Credit amount surfaces"
    )
    known_divergence_detail_limit = int(
        dashboard_config.get("known_policyengine_divergence_detail_limit", 100)
    )

    def spec_for(row: dict) -> dict | None:
        surface = row.get("surface")
        output = row.get("output")
        if (surface, output) in UK_EFRS_OUTPUT_CONCEPTS:
            return UK_EFRS_OUTPUT_CONCEPTS[(surface, output)]
        return UK_UNIVERSAL_CREDIT_OUTPUT_CONCEPTS.get(output)

    def category_for(spec: dict) -> str:
        concept = str(spec.get("concept") or "")
        tax_markers = (
            "/income-tax",
            "/national-insurance",
            "/student-loan",
            "/student-loans",
            "ukpga/1992/4",
            "ukpga/2007/3",
        )
        return "tax" if any(marker in concept for marker in tax_markers) else "benefits"

    by_output = {
        (row.get("surface"), row.get("output")): row
        for row in raw.get("output_summary", [])
        if spec_for(row)
    }
    output_bindings = {}
    for row in by_output.values():
        native_surface = SURFACE_SPECS.get(row.get("surface"))
        native_output = (
            native_surface.outputs.get(row.get("output"), {})
            if native_surface is not None
            else {}
        )
        # A native expression is not a returned final PolicyEngine variable.
        # Keep that oracle binding explicitly unresolved rather than infer one
        # from the dashboard concept's generic mapping.
        output_bindings[spec_for(row)["concept"]] = {
            "axiom": native_output.get("axiom", []),
            "policyengine": native_output.get("pe", []),
        }
    mismatch_rows = [
        {**row, "kind": "amount_difference"}
        for row in raw.get("mismatches", [])
        if spec_for(row)
    ]
    divergence_rows = [
        {**row, "kind": "known_policyengine_divergence"}
        for row in raw.get("oracle_divergences", [])
        if spec_for(row)
    ]
    all_difference_rows = [*mismatch_rows, *divergence_rows]
    visible_divergence_rows = _limit_rows_by_output(
        divergence_rows,
        limit_per_output=known_divergence_detail_limit,
    )
    visible_difference_rows = [*mismatch_rows, *visible_divergence_rows]

    component_concepts: list[str] = []
    aggregates: list[dict] = []
    for _output_key, row in by_output.items():
        spec = spec_for(row)
        if spec is None:
            continue
        compared = int(row.get("compared", 0) or 0)
        true_mismatches = int(row.get("mismatches", 0) or 0)
        known_divergences = int(row.get("oracle_divergences", 0) or 0)
        differences = true_mismatches + known_divergences
        matched = compared - differences
        match_rate = (matched / compared * 100) if compared else 100.0
        quality_flags = []
        if known_divergences:
            quality_flags.append(
                {
                    "code": "known_policyengine_uk_divergence",
                    "message": (
                        "PolicyEngine UK currently uses forecast-indexed "
                        "2026 Universal Credit rates for this component."
                    ),
                    "severity": "warning",
                }
            )
        aggregates.append(
            {
                "category": category_for(spec),
                "comparison": "amount",
                "comparison_count": compared,
                "comparison_weight": compared,
                "components": [],
                "concept": spec["concept"],
                "description": spec["description"],
                "known_policyengine_divergence_count": known_divergences,
                "left_weighted_sum": None,
                "match_count": matched,
                "match_rate": match_rate,
                "match_weight": matched,
                "mismatch_count": differences,
                "mismatch_weight": differences,
                "missing_both_count": 0,
                "missing_left_count": 0,
                "missing_right_count": 0,
                "parent": parent_concept,
                "quality_flags": quality_flags,
                "right_weighted_sum": None,
                "true_mismatch_count": true_mismatches,
                "weighted_difference": None,
                "weighted_match_rate": match_rate,
            }
        )
        component_concepts.append(spec["concept"])

    parent_compared = sum(a["comparison_count"] for a in aggregates)
    parent_mismatches = sum(a["mismatch_count"] for a in aggregates)
    parent_known_divergences = sum(
        a["known_policyengine_divergence_count"] for a in aggregates
    )
    parent_matched = parent_compared - parent_mismatches
    parent_rate = (parent_matched / parent_compared * 100) if parent_compared else 100.0
    aggregates.insert(
        0,
        {
            "category": parent_category,
            "comparison": "amount",
            "comparison_count": parent_compared,
            "comparison_weight": parent_compared,
            "components": component_concepts,
            "concept": parent_concept,
            "description": parent_description,
            "known_policyengine_divergence_count": parent_known_divergences,
            "left_weighted_sum": None,
            "match_count": parent_matched,
            "match_rate": parent_rate,
            "match_weight": parent_matched,
            "mismatch_count": parent_mismatches,
            "mismatch_weight": parent_mismatches,
            "missing_both_count": 0,
            "missing_left_count": 0,
            "missing_right_count": 0,
            "parent": None,
            "right_weighted_sum": None,
            "true_mismatch_count": len(mismatch_rows),
            "weighted_difference": None,
            "weighted_match_rate": parent_rate,
        },
    )

    concepts = [
        {
            "category": parent_category,
            "comparison": "amount",
            "components": component_concepts,
            "description": parent_description,
            "id": parent_concept,
            "parent": None,
            "tolerance": 0.01,
        }
    ]
    for row in by_output.values():
        spec = spec_for(row)
        if spec is None:
            continue
        concepts.append(
            {
                "category": category_for(spec),
                "comparison": "amount",
                "components": [],
                "description": spec["description"],
                "id": spec["concept"],
                "parent": parent_concept,
                "tolerance": 0.01,
            }
        )

    cases_by_entity: dict[str, list[dict]] = defaultdict(list)
    flat_mismatches: list[dict] = []
    observed_outputs: list[dict] = []
    for row in visible_difference_rows:
        spec = spec_for(row)
        if spec is None:
            continue
        kind = row["kind"]
        mismatch = {
            "case_id": f"uk-efrs-{row['entity_id']}",
            "concept": spec["concept"],
            "description": row.get("reason")
            or f"{spec['description']} — output={row['output']}",
            "difference": row.get("diff", 0),
            "issue_url": row.get("issue_url"),
            "kind": kind,
            "left": row.get("axiom"),
            "parent": parent_concept,
            "relative_tolerance": 2e-7,
            "right": row.get("policyengine"),
            "surface": row.get("surface"),
            "tolerance": 0.01,
        }
        cases_by_entity[str(row["entity_id"])].append(mismatch)
        flat_mismatches.append(mismatch)
        for key in ("error", "errors", "skipped", "skip_reason", "executed"):
            if key in row:
                mismatch[key] = row[key]
        bindings = output_bindings.get(spec["concept"], {})
        for engine in ("axiom", "policyengine"):
            variable = bindings.get(engine)
            if isinstance(variable, str) and variable:
                observed_outputs.append(
                    {
                        "case_id": mismatch["case_id"],
                        "concept": spec["concept"],
                        "engine": engine,
                        "variable": variable,
                        "value": row.get(engine),
                        **{
                            key: row[key]
                            for key in ("error", "errors", "skipped", "skip_reason", "executed")
                            if key in row
                        },
                    }
                )

    cases = []
    for entity_id, case_mismatches in cases_by_entity.items():
        cases.append(
            {
                "case_id": f"uk-efrs-{entity_id}",
                "left_engine": "axiom",
                "left_errors": [],
                "match_rate": 0.0,
                "metadata": {
                    "case_unit": "benefit_unit_or_person",
                    "dataset": "enhanced_frs_2023_24",
                    "entity_id": entity_id,
                    "population": "enhanced-frs",
                    "suite": suite,
                },
                "mismatches": case_mismatches,
                "right_engine": "policyengine",
                "right_errors": [],
            }
        )

    mismatches_by_concept = [
        {"value": value, "count": count}
        for value, count in sorted(
            Counter(
                spec_for(row)["concept"]
                for row in all_difference_rows
                if spec_for(row) is not None
            ).items(),
            key=lambda item: (-item[1], item[0]),
        )
    ]
    mismatches_by_kind = [
        {"value": value, "count": count}
        for value, count in sorted(
            Counter(row["kind"] for row in all_difference_rows).items(),
            key=lambda item: (-item[1], item[0]),
        )
    ]
    alarms = []
    if parent_known_divergences:
        alarms.append(
            {
                "code": "known_policyengine_uk_divergence",
                "message": (
                    f"{parent_known_divergences:,} differences are classified "
                    "as known PolicyEngine UK 2026 Universal Credit rate "
                    "divergences, not source-backed Axiom calculation defects."
                ),
                "severity": "warning",
            }
        )

    report = {
        "aggregates": aggregates,
        "case_count": raw.get("compared_persons", 0) + raw.get("compared_benunits", 0),
        "cases": cases,
        "concepts": concepts,
        "engines": {"left": "axiom", "right": "policyengine"},
        "errors": [],
        "locales": ["UK"],
        "mismatches": flat_mismatches,
        "observed_outputs": observed_outputs,
        "output_bindings": output_bindings,
        "population": "enhanced-frs",
        "projection_notes": raw.get("projection_notes", []),
        "schema_version": "axiom.comparison_report.v2",
        "scope": {"geoid": "UK", "type": "country"},
        "suite": suite,
        "summary": {
            "alarms": alarms,
            "comparison_count": parent_compared,
            "error_count": len(raw.get("errors") or []),
            "errors_by_engine": dict(Counter(
                row.get("engine", "axiom") for row in raw.get("errors") or []
                if isinstance(row, dict)
            )),
            "known_policyengine_divergence_count": parent_known_divergences,
            "match_count": parent_matched,
            "mismatch_count": parent_mismatches,
            "mismatches_by_concept": mismatches_by_concept,
            "mismatches_by_kind": mismatches_by_kind,
            "mismatches_by_scenario": {},
            "stored_mismatch_example_count": len(flat_mismatches),
            "true_mismatch_count": len(mismatch_rows),
            "weighted": {
                "comparison_weight": parent_compared,
                "match_rate": parent_rate,
                "match_weight": parent_matched,
                "mismatch_weight": parent_mismatches,
            },
        },
    }
    for key in ("error", "errors", "skipped", "skip_reason", "executed"):
        if key in raw:
            report[key] = raw[key]
    return json_output_values(report)


def _limit_rows_by_output(rows: list[dict], *, limit_per_output: int) -> list[dict]:
    if limit_per_output <= 0:
        return []
    counts: Counter[str] = Counter()
    selected: list[dict] = []
    for row in rows:
        output = str(row.get("output") or "")
        if counts[output] >= limit_per_output:
            continue
        counts[output] += 1
        selected.append(row)
    return selected


def _taxsim_csv_dataset_provenance(identity: dict) -> dict:
    """provenance.dataset for a ``population: taxsim-csv`` CLI report.

    The CLI writes the loader's file identity (plus a ``selection`` summary of
    scope and sampling) as the report's top-level ``dataset_identity``; it is
    recorded whole so the provenance names the exact TAXSIM input file.
    """
    return dict(identity)


def _normalize_dataset_identity(raw: dict) -> dict | None:
    """Return the encode `dataset_identity` block, or None when absent/empty.

    `axiom-encode tax-populace-compare --json` emits a top-level
    `dataset_identity` object (added in axiom-encode#952) describing exactly
    which Microcosm artifact the PolicyEngine oracle ran against — the pinned
    revision, the sha256 (first 12 hex), the PolicyEngine model version it was
    built with, and how it resolved (`pinned` / `local-override` / `unpinned`).
    Older harness output (pre-#952) omits the key; a run that fell through an
    error path may emit an empty dict. Both collapse to None here so the
    adapter can keep the legacy `enhanced_cps` label and stay back-compatible.
    """
    identity = raw.get("dataset_identity")
    if not isinstance(identity, dict) or not identity:
        return None
    return identity


def _dataset_label_from_identity(identity: dict | None, *, fallback: str) -> str:
    """Human dataset label for `metadata.dataset`, derived from identity.

    Prefers a stable, self-documenting `populace-<country>@<revision>` string
    so a checked-in report says which artifact produced it without needing the
    full identity block. Falls back to the legacy label when identity is
    absent (keeps pre-#952 reports and unit fixtures unchanged).
    """
    if not identity:
        return fallback
    country = str(identity.get("country") or "").strip().lower()
    revision = str(identity.get("revision") or "").strip()
    base = f"populace-{country}" if country else "populace"
    return f"{base}@{revision}" if revision else base


def _adapt_tax_ecps_to_v2(raw: dict, config: dict, *, suite: str) -> dict:
    """Convert tax-ecps-compare flat output to axiom.comparison_report.v2.

    Surfaces become aggregates; mismatching entities become cases (matching
    units are counted in summary/aggregates but don't appear in cases[]). The
    schema treats `comparison_weight` as the running denominator; we don't
    have ECPS household weights here, so we set weights = counts to keep
    the dashboard's weighted columns identical to unweighted.

    The encode `dataset_identity` block (axiom-encode#952) is threaded onto the
    report top-level and into each case's metadata so a checked-in FIIT report
    is self-documenting about which pinned Microcosm artifact produced it. It is
    carried at top-level (not only in cases) so it survives dashboard case-row
    slimming, which can drop every case on a clean run.
    """
    from collections import Counter, defaultdict

    from axiom_oracles.conformance.attestation import EXECUTION_ATTESTATION_SCHEMA
    from axiom_oracles.conformance.fiit import FIIT_SURFACE_CONCEPT_IDS, fiit_output_rows
    from axiom_oracles.conformance.observations import valid_case_id

    identity = _normalize_dataset_identity(raw)
    dataset_label = _dataset_label_from_identity(identity, fallback="enhanced_cps")

    # Surface → list of output rows from output_summary
    by_surface: dict[str, list[dict]] = defaultdict(list)
    for row in raw.get("output_summary", []):
        by_surface[row["surface"]].append(row)

    # Surface → list of mismatch tuples grouped by tax-unit entity
    mismatches_by_entity: dict[str, list[dict]] = defaultdict(list)
    for m in raw.get("mismatches", []):
        mismatches_by_entity[m["entity_id"]].append(m)

    # Aggregates: one per surface, plus a synthetic FIIT-liability parent
    aggregates: list[dict] = []
    component_concepts: list[str] = []
    for surface, rows in by_surface.items():
        spec = FIIT_SURFACE_CONCEPTS.get(surface)
        if spec is None:
            continue
        compared = sum(r["compared"] for r in rows)
        mismatches = sum(r["mismatches"] for r in rows)
        # Invalid returns remain diagnostic mismatches with engine errors,
        # but have no arithmetic comparison weight and cannot consume a match.
        uncompared_mismatches = sum(r.get("uncompared_mismatches", 0) for r in rows)
        matched = compared - (mismatches - uncompared_mismatches)
        match_rate = (matched / compared * 100) if compared else 100.0
        aggregates.append(
            {
                "category": spec["category"],
                "comparison": "amount",
                "comparison_count": compared,
                "comparison_weight": compared,
                "components": [],
                "concept": spec["concept"],
                "description": spec["description"],
                "left_weighted_sum": None,
                "match_rate": match_rate,
                "match_weight": matched,
                "mismatch_count": mismatches,
                "uncompared_mismatches": uncompared_mismatches,
                "mismatch_weight": mismatches - uncompared_mismatches,
                "missing_both_count": 0,
                "missing_left_count": 0,
                "missing_right_count": 0,
                "parent": spec["parent"],
                "right_weighted_sum": None,
                "weighted_difference": None,
                "weighted_match_rate": match_rate,
            }
        )
        component_concepts.append(spec["concept"])

    parent_compared = raw.get("compared_values", 0)
    parent_mismatches = raw.get("mismatch_count", 0)
    parent_uncompared_mismatches = raw.get("uncompared_mismatches", 0)
    parent_matched = parent_compared - (parent_mismatches - parent_uncompared_mismatches)
    parent_rate = (parent_matched / parent_compared * 100) if parent_compared else 100.0
    aggregates.insert(
        0,
        {
            "category": "tax",
            "comparison": "amount",
            "comparison_count": parent_compared,
            "comparison_weight": parent_compared,
            "components": component_concepts,
            "concept": "us:tax/federal-income-tax#liability",
            "description": "Federal income tax liability (ECPS, all surfaces)",
            "left_weighted_sum": None,
            "match_rate": parent_rate,
            "match_weight": parent_matched,
            "mismatch_count": parent_mismatches,
            "uncompared_mismatches": parent_uncompared_mismatches,
            "mismatch_weight": parent_mismatches - parent_uncompared_mismatches,
            "missing_both_count": 0,
            "missing_left_count": 0,
            "missing_right_count": 0,
            "parent": None,
            "right_weighted_sum": None,
            "weighted_difference": None,
            "weighted_match_rate": parent_rate,
        },
    )

    # Concepts manifest mirrors aggregates so the dashboard's concept loader
    # picks them up. Components carry parent={parent_id} for auto-allow.
    concepts: list[dict] = [
        {
            "category": "tax",
            "comparison": "amount",
            "components": component_concepts,
            "description": "Federal income tax liability (ECPS, all surfaces)",
            "id": "us:tax/federal-income-tax#liability",
            "parent": None,
            "tolerance": 15,
        }
    ]
    for surface, rows in by_surface.items():
        spec = FIIT_SURFACE_CONCEPTS.get(surface)
        if spec is None:
            continue
        concepts.append(
            {
                "category": spec["category"],
                "comparison": "amount",
                "components": [],
                "description": spec["description"],
                "id": spec["concept"],
                "parent": spec["parent"],
                "tolerance": spec["tolerance"],
            }
        )

    # Cases: one per mismatching entity. Matching entities are not enumerated
    # (the harness doesn't surface their ids); summary/aggregates capture them.
    surface_to_spec = {
        s: FIIT_SURFACE_CONCEPTS[s] for s in by_surface if s in FIIT_SURFACE_CONCEPTS
    }
    cases: list[dict] = []
    flat_mismatches: list[dict] = []
    for entity_id, ms in mismatches_by_entity.items():
        case_id = f"ecps-{entity_id}"
        case_mismatches = []
        for m in ms:
            spec = surface_to_spec.get(m["surface"])
            if spec is None:
                continue
            mm = {
                "case_id": case_id,
                "concept": spec["concept"],
                "description": f"{spec['description']} — output={m['output']}",
                "difference": m.get("diff", 0),
                "kind": "amount_difference",
                "left": m.get("axiom", 0),
                # One concept covers several compared outputs, so a case can
                # carry several rows under it; dispositions select by output
                # (case_selector.case_ids_by_output).
                "output": m["output"],
                "parent": spec["parent"],
                "right": m.get("policyengine", 0),
                "tolerance": spec["tolerance"],
            }
            if m.get("uncompared") is True:
                mm["uncompared"] = True
            case_mismatches.append(mm)
            flat_mismatches.append(mm)
        if not case_mismatches:
            continue
        case_metadata = {
            "case_unit": "tax_unit",
            "dataset": dataset_label,
            "entity_id": entity_id,
            "population": "enhanced-cps",
            "suite": suite,
        }
        if identity is not None:
            case_metadata["dataset_identity"] = identity
        # Uncompared rows were never measured. A case with no other row has no
        # rate, so no reader can count it as a disagreement.
        case_match_rate = (
            0.0
            if any(m.get("uncompared") is not True for m in case_mismatches)
            else None
        )
        cases.append(
            {
                "case_id": case_id,
                "left_engine": "axiom",
                "left_errors": [],
                "match_rate": case_match_rate,
                "metadata": case_metadata,
                "mismatches": case_mismatches,
                "right_engine": "policyengine",
                "right_errors": [],
            }
        )

    mismatches_by_concept = [
        {"value": value, "count": count}
        for value, count in sorted(
            Counter(m["concept"] for m in flat_mismatches).items(),
            key=lambda item: (-item[1], item[0]),
        )
    ]

    def with_report_keys(row: dict) -> dict:
        case_id = row.get("case_id")
        return {
            **row,
            "case_id": f"ecps-{case_id}" if valid_case_id(case_id) else case_id,
            "concept": FIIT_SURFACE_CONCEPT_IDS.get(row.get("surface")),
        }

    report = {
        "aggregates": aggregates,
        "case_count": raw.get("compared_tax_units", 0),
        "cases": cases,
        "concepts": concepts,
        "engines": {"left": "axiom", "right": "policyengine"},
        "errors": [
            with_report_keys(row) if isinstance(row, dict) else row
            for row in raw.get("errors") or []
        ],
        "locales": [],
        "mismatches": flat_mismatches,
        # Preserve the producer's output-level evidence; surface aggregates
        # cannot distinguish a subset from the full configured output list.
        "output_summary": raw.get("output_summary", []),
        # Preserve actual returned values, including invalid diagnostics.
        "observed_outputs": [
            with_report_keys(row)
            for row in raw.get("observed_outputs") or []
            if isinstance(row, dict)
        ],
        "population": "enhanced-cps",
        "schema_version": "axiom.comparison_report.v2",
        "scope": {"geoid": "US", "type": "country"},
        "suite": suite,
        "summary": {
            "comparison_count": parent_compared,
            "error_count": len(raw.get("errors") or []),
            "errors_by_engine": dict(Counter(
                row.get("engine", "axiom") for row in raw.get("errors") or []
                if isinstance(row, dict)
            )),
            "match_count": parent_matched,
            "mismatch_count": parent_mismatches,
            "uncompared_mismatches": parent_uncompared_mismatches,
            "mismatches_by_concept": mismatches_by_concept,
            "mismatches_by_kind": [
                {"value": "amount_difference", "count": parent_mismatches}
            ],
            "mismatches_by_scenario": {},
            "weighted": {
                "comparison_weight": parent_compared,
                "match_rate": parent_rate,
                "match_weight": parent_matched,
                "mismatch_weight": parent_mismatches - parent_uncompared_mismatches,
            },
        },
    }
    for key in ("error", "skipped", "skip_reason", "executed"):
        if key in raw:
            report[key] = raw[key]
    report["attestation"] = {
        "schema_version": EXECUTION_ATTESTATION_SCHEMA,
        "executed": (
            report["case_count"] > 0 and parent_compared > 0
            and raw.get("executed", True) is True
            and not any(raw.get(key) for key in ("error", "errors", "skipped", "skip_reason"))
        ),
        "case_count": report["case_count"],
        "comparison_count": parent_compared,
        "error_count": report["summary"]["error_count"],
        "engines": dict(report["engines"]),
        **{key: raw[key] for key in ("error", "skipped", "skip_reason") if key in raw},
    }
    output_rows, outputs_complete = fiit_output_rows(
        report["output_summary"], report=report,
    )
    report["attestation"].update(
        outputs=output_rows,
        outputs_complete=outputs_complete,
    )
    # Thread encode's dataset identity onto the report top-level so the
    # checked-in FIIT report records which pinned Microcosm artifact produced
    # it — and so it survives even when `cases` is slimmed to empty on a run
    # with no mismatches (`_slim_report_for_dashboard`).
    if identity is not None:
        report["dataset_identity"] = identity
    return report


def _adapt_snap_ecps_csv_to_v2(rows: list[dict], runner: dict) -> dict:
    """Convert snap-ecps-compare row CSV into axiom.comparison_report.v2.

    A pair whose return is missing, unparseable or nonfinite on either side
    (or that the producer's ledger marks uncompared) is an engine error, not
    a comparison (#604, as #368 did for native FIIT). It stays visible as a
    diagnostic mismatch marked ``uncompared`` and as an entry in ``errors``,
    the summary's error counts and the case's ``left_errors``/``right_errors``,
    but it adds nothing to ``comparison_count``, matches or mismatch weight.
    Genuine zero amounts and False verdicts compare as usual.
    """
    params = runner.get("parameters", {})
    jurisdiction = str(params.get("jurisdiction", "us-co"))
    state_code = str(params.get("state") or jurisdiction.rsplit("-", 1)[-1]).upper()
    tolerance = float(params.get("tolerance", 1.5))
    amount_concept_id = Concepts.SNAP_BENEFIT
    eligibility_concept_id = Concepts.SNAP_ELIGIBLE

    errors: list[dict] = []
    cases: list[dict] = []
    flat_mismatches: list[dict] = []
    counts = {
        concept: {"compared": 0, "matched": 0, "mismatched": 0, "uncompared": 0}
        for concept in (amount_concept_id, eligibility_concept_id)
    }
    left_sum = right_sum = 0.0
    left_eligible_count = right_eligible_count = 0
    # Every row becomes a case — matches carry both engines' values just
    # like mismatches, so the report alone lets the dashboard show the
    # evidence behind the agreement, not only the disagreements.
    for row in rows:
        spm_unit_id = str(row.get("spm_unit_id") or "unknown")
        case_id = f"ecps-spm-{spm_unit_id}"
        case_mismatches = []
        case_matches = []
        case_errors = {"axiom": [], "policyengine": []}
        ledger = _csv_error_ledger(row.get("errors"))

        def record(engine: str, column: str, concept: str) -> None:
            error = {
                "engine": engine,
                "case_id": case_id,
                "concept": concept,
                "output": column,
                "error": "missing_or_nonfinite_output",
            }
            errors.append(error)
            case_errors[engine].append(error)

        def failed(engine: str, column: str, value: object) -> bool:
            return value is None or (engine, column) in ledger

        axiom_value = _csv_finite_float(row.get("axiom_snap_allotment"))
        pe_value = _csv_finite_float(row.get("pe_snap"))
        amount_failures = [
            (engine, column)
            for engine, column, value in (
                ("axiom", "axiom_snap_allotment", axiom_value),
                ("policyengine", "pe_snap", pe_value),
            )
            if failed(engine, column, value)
        ]
        if not amount_failures and _csv_verdict(row.get("amount_compared")) is False:
            amount_failures = [("axiom", "axiom_snap_allotment")]
        amount = counts[amount_concept_id]
        if amount_failures:
            for engine, column in amount_failures:
                record(engine, column, amount_concept_id)
            amount["uncompared"] += 1
            # Name a missing side as the generic Comparator does, so the row
            # reads as "no value" and an amount_difference disposition cannot
            # select it. A ledger-only failure has both values present.
            if axiom_value is None and pe_value is None:
                uncompared_kind = "missing_both"
            elif axiom_value is None:
                uncompared_kind = "missing_left"
            elif pe_value is None:
                uncompared_kind = "missing_right"
            else:
                uncompared_kind = "amount_difference"
            mismatch = {
                "case_id": case_id,
                "concept": amount_concept_id,
                "description": "SNAP benefit amount",
                "difference": None,
                "kind": uncompared_kind,
                "left": axiom_value,
                "parent": None,
                "relative_tolerance": 0,
                "right": pe_value,
                "tolerance": tolerance,
                "uncompared": True,
            }
            case_mismatches.append(mismatch)
            flat_mismatches.append(mismatch)
        else:
            amount["compared"] += 1
            left_sum += axiom_value
            right_sum += pe_value
            if not _csv_bool(row.get("match")):
                amount["mismatched"] += 1
                difference = _csv_finite_float(row.get("difference"))
                mismatch = {
                    "case_id": case_id,
                    "concept": amount_concept_id,
                    "description": "SNAP benefit amount",
                    "difference": axiom_value - pe_value
                    if difference is None
                    else difference,
                    "kind": "amount_difference",
                    "left": axiom_value,
                    "parent": None,
                    "relative_tolerance": 0,
                    "right": pe_value,
                    "tolerance": tolerance,
                }
                case_mismatches.append(mismatch)
                flat_mismatches.append(mismatch)
            else:
                amount["matched"] += 1
                case_matches.append(
                    {
                        "concept": amount_concept_id,
                        "left": axiom_value,
                        "right": pe_value,
                    }
                )

        axiom_eligible = _csv_verdict(row.get("axiom_snap_eligible"))
        pe_eligible = _csv_verdict(row.get("pe_snap_eligible"))
        eligibility_failures = [
            (engine, column)
            for engine, column, value in (
                ("axiom", "axiom_snap_eligible", axiom_eligible),
                ("policyengine", "pe_snap_eligible", pe_eligible),
            )
            if failed(engine, column, value)
        ]
        eligibility = counts[eligibility_concept_id]
        if eligibility_failures:
            for engine, column in eligibility_failures:
                record(engine, column, eligibility_concept_id)
            eligibility["uncompared"] += 1
            mismatch = {
                "case_id": case_id,
                "concept": eligibility_concept_id,
                "description": "SNAP eligibility",
                "difference": None,
                "kind": "eligibility_mismatch",
                "left": axiom_eligible,
                "parent": None,
                "relative_tolerance": 0,
                "right": pe_eligible,
                "tolerance": 0,
                "uncompared": True,
            }
            case_mismatches.append(mismatch)
            flat_mismatches.append(mismatch)
        else:
            eligibility["compared"] += 1
            left_eligible_count += int(axiom_eligible)
            right_eligible_count += int(pe_eligible)
            if axiom_eligible != pe_eligible:
                eligibility["mismatched"] += 1
                kind = (
                    "eligibility_left_only"
                    if axiom_eligible
                    else "eligibility_right_only"
                )
                mismatch = {
                    "case_id": case_id,
                    "concept": eligibility_concept_id,
                    "description": "SNAP eligibility",
                    "difference": None,
                    "kind": kind,
                    "left": axiom_eligible,
                    "parent": None,
                    "relative_tolerance": 0,
                    "right": pe_eligible,
                    "tolerance": 0,
                }
                case_mismatches.append(mismatch)
                flat_mismatches.append(mismatch)
            else:
                eligibility["matched"] += 1
                case_matches.append(
                    {
                        "concept": eligibility_concept_id,
                        "left": axiom_eligible,
                        "right": pe_eligible,
                    }
                )
        case_compared = 2 - bool(amount_failures) - bool(eligibility_failures)
        # A case with no compared pair was never measured: None, which the
        # dashboard's tri-state case agreement reads as unmeasured. 0.0 would
        # read as measured disagreement.
        case_match_rate = (
            len(case_matches) / case_compared * 100 if case_compared else None
        )
        metadata = {
            "axiom_gross_income": _csv_finite_float(row.get("axiom_gross_income")),
            "axiom_net_income": _csv_finite_float(row.get("axiom_net_income")),
            "axiom_shelter_deduction": _csv_finite_float(
                row.get("axiom_shelter_deduction")
            ),
            "axiom_snap_eligible": axiom_eligible,
            "axiom_utility_allowance": _csv_finite_float(
                row.get("axiom_utility_allowance")
            ),
            "case_unit": "spm_unit",
            "dataset": "enhanced_cps",
            "household_id": row.get("household_id"),
            "population": "enhanced-cps",
            "pe_gross_income": _csv_finite_float(row.get("pe_gross_income")),
            "pe_net_income": _csv_finite_float(row.get("pe_net_income")),
            "pe_shelter_deduction": _csv_finite_float(row.get("pe_shelter_deduction")),
            "pe_snap_eligible": pe_eligible,
            "pe_utility_allowance": _csv_finite_float(row.get("pe_utility_allowance")),
            "spm_unit_id": spm_unit_id,
            "state": state_code,
            "suite": f"{jurisdiction}-snap-ecps",
        }
        for key, value in row.items():
            if key.startswith(("axiom_", "pe_")) and key not in metadata:
                metadata[key] = _csv_scalar(value)
        case = {
            "case_id": case_id,
            "left_engine": "axiom",
            "left_errors": case_errors["axiom"],
            "match_rate": case_match_rate,
            "metadata": metadata,
            "mismatches": case_mismatches,
            "right_engine": "policyengine",
            "right_errors": case_errors["policyengine"],
        }
        if case_matches:
            case["matches"] = case_matches
        cases.append(case)

    def rate(numerator: int, denominator: int, empty: float) -> float:
        return numerator / denominator * 100 if denominator else empty

    amount = counts[amount_concept_id]
    eligibility = counts[eligibility_concept_id]
    amount_match_rate = rate(amount["matched"], amount["compared"], 100.0)
    eligibility_match_rate = rate(eligibility["matched"], eligibility["compared"], 100.0)
    amount_aggregate = {
        "category": "food",
        "comparison": "amount",
        "comparison_count": amount["compared"],
        "comparison_weight": amount["compared"],
        "compared": amount["compared"],
        "components": [],
        "concept": amount_concept_id,
        "description": "SNAP benefit amount",
        "left_weighted_sum": left_sum,
        "match_count": amount["matched"],
        "match_rate": amount_match_rate,
        "match_weight": amount["matched"],
        "matched": amount["matched"],
        "mismatch_count": amount["mismatched"] + amount["uncompared"],
        "mismatch_weight": amount["mismatched"],
        "missing_both_count": 0,
        "missing_left_count": 0,
        "missing_right_count": 0,
        "parent": None,
        "right_weighted_sum": right_sum,
        "uncompared_mismatches": amount["uncompared"],
        "weighted_difference": left_sum - right_sum,
        "weighted_match_rate": amount_match_rate,
    }
    eligibility_compared = eligibility["compared"]
    eligibility_aggregate = {
        "category": "food",
        "comparison": "eligibility",
        "comparison_count": eligibility_compared,
        "comparison_weight": eligibility_compared,
        "compared": eligibility_compared,
        "components": [],
        "concept": eligibility_concept_id,
        "description": "SNAP eligibility",
        "left_positive_rate": rate(left_eligible_count, eligibility_compared, 0.0),
        "left_positive_weight": left_eligible_count,
        "match_count": eligibility["matched"],
        "match_rate": eligibility_match_rate,
        "match_weight": eligibility["matched"],
        "matched": eligibility["matched"],
        "mismatch_count": eligibility["mismatched"] + eligibility["uncompared"],
        "mismatch_weight": eligibility["mismatched"],
        "missing_both_count": 0,
        "missing_left_count": 0,
        "missing_right_count": 0,
        "parent": None,
        "positive_rate_difference": rate(
            left_eligible_count - right_eligible_count, eligibility_compared, 0.0
        ),
        "quality_flags": [],
        "right_positive_rate": rate(right_eligible_count, eligibility_compared, 0.0),
        "right_positive_weight": right_eligible_count,
        "uncompared_mismatches": eligibility["uncompared"],
        "weighted_match_rate": eligibility_match_rate,
    }
    mismatches_by_concept = [
        {"value": value, "count": count}
        for value, count in sorted(
            Counter(m["concept"] for m in flat_mismatches).items(),
            key=lambda item: (-item[1], item[0]),
        )
    ]
    mismatches_by_kind = [
        {"value": value, "count": count}
        for value, count in sorted(
            Counter(m["kind"] for m in flat_mismatches).items(),
            key=lambda item: (-item[1], item[0]),
        )
    ]
    summary_comparison_count = amount["compared"] + eligibility["compared"]
    summary_match_count = amount["matched"] + eligibility["matched"]
    summary_uncompared = amount["uncompared"] + eligibility["uncompared"]
    summary_mismatch_weight = amount["mismatched"] + eligibility["mismatched"]
    summary_mismatch_count = summary_mismatch_weight + summary_uncompared
    summary_match_rate = (
        summary_match_count / summary_comparison_count * 100
        if summary_comparison_count
        else 100.0
    )

    return {
        "aggregates": [amount_aggregate, eligibility_aggregate],
        "case_count": len(rows),
        "cases": cases,
        "concepts": [
            {
                "category": "food",
                "comparison": "amount",
                "components": [],
                "description": "SNAP benefit amount",
                "id": amount_concept_id,
                "parent": None,
                "priority": "high",
                "relative_tolerance": 0,
                "tolerance": tolerance,
            },
            {
                "category": "food",
                "comparison": "eligibility",
                "components": [],
                "description": "SNAP eligibility",
                "id": eligibility_concept_id,
                "parent": None,
                "priority": "high",
                "relative_tolerance": 0,
                "tolerance": 0,
            },
        ],
        "engines": {"left": "axiom", "right": "policyengine"},
        "errors": errors,
        "locales": [state_code],
        "mismatches": flat_mismatches,
        "population": "enhanced-cps",
        "schema_version": "axiom.comparison_report.v2",
        "scope": {"geoid": state_code, "type": "state"},
        "suite": f"{jurisdiction}-snap-ecps",
        "summary": {
            "comparison_count": summary_comparison_count,
            "error_count": len(errors),
            "errors_by_engine": dict(
                sorted(Counter(error["engine"] for error in errors).items())
            ),
            "match_count": summary_match_count,
            "mismatch_count": summary_mismatch_count,
            "mismatches_by_concept": mismatches_by_concept,
            "mismatches_by_kind": mismatches_by_kind,
            "mismatches_by_scenario": {},
            "uncompared_mismatches": summary_uncompared,
            "weighted": {
                "comparison_weight": summary_comparison_count,
                "match_rate": summary_match_rate,
                "match_weight": summary_match_count,
                "mismatch_weight": summary_mismatch_weight,
            },
        },
    }


def _csv_bool(value: object) -> bool:
    return str(value).strip().lower() in {"1", "true", "t", "yes", "y", "holds"}


def _csv_finite_float(value: object) -> float | None:
    """A CSV cell as a finite float, or None when blank, unparseable or nonfinite."""
    if value is None:
        return None
    try:
        number = float(str(value).strip())
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _csv_verdict(value: object) -> bool | None:
    """A CSV cell as a verdict, or None when it is not one (never False)."""
    text = str(value).strip().lower() if value is not None else ""
    if text in {"1", "true", "t", "yes", "y", "holds"}:
        return True
    if text in {"0", "false", "f", "no", "n", "not_holds"}:
        return False
    return None


def _csv_error_ledger(value: object) -> set[tuple[str, str]]:
    """(engine, column) pairs a producer's JSON error ledger marks invalid."""
    if value in (None, ""):
        return set()
    try:
        ledger = json.loads(str(value))
    except json.JSONDecodeError as exc:
        raise ValueError(f"unreadable SNAP error ledger {value!r}") from exc
    if not isinstance(ledger, list):
        raise ValueError(f"SNAP error ledger must be a list: {value!r}")
    return {
        (str(entry.get("engine")), str(entry.get("output")))
        for entry in ledger
        if isinstance(entry, dict)
    }


def _csv_scalar(value: object) -> object:
    text = str(value).strip()
    if text.lower() in {"1", "true", "t", "yes", "y", "holds"}:
        return True
    if text.lower() in {"0", "false", "f", "no", "n", "not_holds"}:
        return False
    if text == "":
        return None
    try:
        number = float(text)
    except ValueError:
        return value
    # Strict JSON has no NaN or infinity; keep the returned text instead.
    return number if math.isfinite(number) else text


# The dashboard fetches every report on page load, so population-scale runs
# must not ship all their case rows. Aggregates carry the headline numbers;
# case rows exist only to power the per-mismatch drawer, so keep just the
# mismatching cases (and cap both lists) once a report crosses the threshold.
_DASHBOARD_MAX_MISMATCHES = 1000
_DASHBOARD_MAX_CASE_ROWS = 1000
_CHUNK_INDEX_SCHEMA_VERSION = "axiom_oracles.chunk_index.v1"


def _uses_versioned_case_chunks(report: dict) -> bool:
    """Whether this suite has migrated its case corpus to bound chunks.

    The existing index binds the previous report bytes while a refresh is
    being produced, so this checks the storage contract rather than its stale
    hash. This producer refreshes the chunks from its still-full case corpus
    and binds the new report itself; the generic generator then verifies that
    identity idempotently.
    """

    suite = report.get("suite")
    if not isinstance(suite, str) or not suite:
        return False
    index_path = DASHBOARD_DATA_DIR / "cases" / suite / "index.json"
    try:
        index = json.loads(index_path.read_text())
    except (OSError, json.JSONDecodeError):
        return False
    return (
        isinstance(index, dict)
        and index.get("schema_version") == _CHUNK_INDEX_SCHEMA_VERSION
    )


def _refresh_versioned_case_chunks(report: dict) -> dict | None:
    """Write fresh compact chunks while the producer still holds full cases.

    A generic index generator cannot prove that changed aggregate report bytes
    and changed chunks came from the same execution once inline mirrors are
    gone. The comparison producer can: this function runs before slimming and
    returns refreshed display metadata for the new bound index.
    """

    suite = report.get("suite")
    if (
        not isinstance(suite, str)
        or not suite
        or suite in {".", ".."}
        or Path(suite).name != suite
        or "\\" in suite
    ):
        raise ValueError("versioned evidence suite must be a safe path component")
    raw_cases = report.get("cases")
    if raw_cases in (None, []):
        return None
    if not isinstance(raw_cases, list) or not all(
        isinstance(case, dict) for case in raw_cases
    ):
        raise ValueError("versioned evidence cases must be an array of objects")
    declared = report.get("case_count")
    if (
        isinstance(declared, bool)
        or not isinstance(declared, int)
        or declared != len(raw_cases)
    ):
        raise ValueError(
            "versioned evidence case_count must equal the full case corpus "
            f"({declared!r} != {len(raw_cases)})"
        )

    from scripts.emit_case_artifacts import (
        CHUNK_SIZE,
        MAX_CASES,
        compact_case,
        explained_lookup,
        finalize_slot_dictionaries,
        mismatch_concepts,
    )

    if len(raw_cases) > MAX_CASES:
        raise ValueError(
            f"versioned evidence has {len(raw_cases)} cases, over cap {MAX_CASES}"
        )
    explained = explained_lookup(report)
    rows = [compact_case(case, explained) for case in raw_cases]
    input_slots, output_slots = finalize_slot_dictionaries(rows)

    out_dir = DASHBOARD_DATA_DIR / "cases" / suite
    out_dir.mkdir(parents=True, exist_ok=True)
    chunks = [rows[i : i + CHUNK_SIZE] for i in range(0, len(rows), CHUNK_SIZE)]
    expected_names = set()
    for index, chunk in enumerate(chunks):
        name = f"chunk-{index}.json"
        expected_names.add(name)
        (out_dir / name).write_text(json.dumps(chunk, separators=(",", ":")))
    for stale in out_dir.glob("chunk-*.json"):
        if stale.name not in expected_names:
            stale.unlink()

    return {
        "chunk_size": CHUNK_SIZE,
        "engines": report.get("engines"),
        "input_slots": input_slots,
        "mismatch_concepts": mismatch_concepts(rows),
        "output_slots": output_slots,
        "source": "run_comparison.py full case corpus",
        "total_cases": len(rows),
    }


def _write_refreshed_chunk_index(report_path: Path, metadata: dict) -> None:
    """Bind producer-refreshed chunks to the exact dashboard report bytes."""

    from axiom_oracles.evidence import (
        build_chunk_index,
        validate_suite_evidence,
    )

    candidate = build_chunk_index(report_path)
    chunk_count = candidate.pop("chunk_count")
    chunks = candidate.pop("chunks")
    for optional in ("input_slots", "output_slots"):
        candidate.pop(optional, None)
        if metadata[optional]:
            candidate[optional] = metadata[optional]
    candidate.update(
        {
            key: value
            for key, value in metadata.items()
            if key not in {"input_slots", "output_slots"}
        }
    )
    # Keep the descriptor tail in the same canonical order produced by
    # build_chunk_index; --check compares deterministic rendered bytes.
    candidate["chunk_count"] = chunk_count
    candidate["chunks"] = chunks
    suite = candidate["suite"]
    index_path = report_path.parent / "cases" / suite / "index.json"
    index_path.write_text(json.dumps(candidate, indent=2) + "\n")
    evidence = validate_suite_evidence(report_path)
    if not evidence.valid:
        details = "\n".join(f"- {defect}" for defect in evidence.defects)
        raise ValueError(
            f"producer-refreshed evidence did not validate for {suite}:\n{details}"
        )


def _slim_report_for_dashboard(
    report: dict,
    *,
    versioned_case_chunks: bool | None = None,
    max_mismatches: int | None = None,
    max_case_rows: int | None = None,
) -> dict:
    """Trim a report for the dashboard, honoring per-suite cap overrides.

    A suite whose triage pipeline needs every mismatch row committed (the
    dispositions flow reads the dashboard copy — #439: 438 of the TAXSIM
    intersection suite's unexplained rows were physically untriageable behind
    the default cap) raises ``dashboard.max_mismatches`` in its comparison
    YAML instead of relying on the ephemeral reports/ artifact.

    ``observed_outputs`` past ``_PUBLISHED_MAX_OBSERVED_OUTPUTS`` are dropped
    whole (``_without_observed_outputs``), never sampled.
    """
    if max_mismatches is None:
        max_mismatches = _DASHBOARD_MAX_MISMATCHES
    if max_case_rows is None:
        max_case_rows = _DASHBOARD_MAX_CASE_ROWS
    mismatches = report.get("mismatches") or []
    cases = report.get("cases") or []
    within_inline_limits = (
        len(mismatches) <= max_mismatches
        and len(cases) <= max_case_rows
    )
    if within_inline_limits:
        slim = report
    else:
        slim = dict(report)
        kept_mismatches = mismatches[:max_mismatches]
        kept_ids = {m.get("case_id") for m in kept_mismatches}
        slim["mismatches"] = kept_mismatches
        # Case rows are only dropped when THEY breach the cap. Filtering them
        # by retained mismatch ids whenever the mismatch list is truncated
        # silently discarded ledgers whose case rows are aggregates with their
        # own id scheme (the us-tariff-panel family ledger shipped 0/73 rows —
        # #448 review round 4).
        if len(cases) > max_case_rows:
            slim["cases"] = [
                case for case in cases if case.get("case_id") in kept_ids
            ][:max_case_rows]
        else:
            slim["cases"] = cases
        slim["dashboard_truncation"] = {
            "total_mismatches": len(mismatches),
            "shown_mismatches": len(kept_mismatches),
            "total_case_rows": len(cases),
            "shown_case_rows": len(slim["cases"]),
        }
    if versioned_case_chunks is None:
        versioned_case_chunks = _uses_versioned_case_chunks(report)
    if versioned_case_chunks and cases:
        # A case ID may exist in exactly one evidence source. Once a suite has
        # a versioned chunk contract, the report remains the aggregate view
        # and chunks are the sole per-case corpus.
        slim = dict(slim)
        slim["cases"] = []
        truncation = dict(slim.get("dashboard_truncation") or {})
        truncation.update(
            {
                "total_mismatches": len(mismatches),
                "shown_mismatches": len(slim.get("mismatches") or []),
                "total_case_rows": len(cases),
                "shown_case_rows": 0,
            }
        )
        slim["dashboard_truncation"] = truncation
    # When a dispositioned report is trimmed, record how many example mismatch
    # rows survive so scripts/apply_dispositions.py --check recognizes it as a
    # premerged-slim report (v2.1) and keeps the full-run summary.dispositioned
    # block instead of re-merging dispositions against the truncated examples
    # (which would undercount classified rows). See dispositions._is_premerged_...
    summary = report.get("summary")
    if (
        not within_inline_limits
        and isinstance(summary, dict)
        and isinstance(summary.get("dispositioned"), dict)
    ):
        slim["summary"] = dict(summary)
        slim["summary"]["stored_mismatch_example_count"] = len(kept_mismatches)
    return _without_observed_outputs(slim)


def _merge_dispositions(report: dict) -> dict:
    """Join dispositions/<suite>.yaml (when present) into the report.

    Adds the summary `dispositioned` block — raw match rate, explained rate,
    unexplained count — and annotates classified mismatch rows. Invalid
    dispositions files raise so a run never writes a report with silently
    dropped classifications.
    """
    try:
        from axiom_oracles.comparison.dispositions import (
            apply_dispositions_from_dir,
        )
    except ImportError:
        return report
    return apply_dispositions_from_dir(
        report,
        REPO_ROOT / "dispositions",
        repo_root=REPO_ROOT,
    )


def _preserved_versioned_source_is_output(filename: str, output: Path) -> bool:
    """Whether a skip publish would overwrite its preserved bound source.

    The pointer is read from the existing dashboard copy, because that is the
    evidence set a skip preserves: whatever copy is already there (see
    ``_write_dashboard_report``).  Resolution mirrors
    ``apply_dispositions._resolve_source_pointer``: only a repo-relative path
    resolving beneath ``reports/`` is eligible.  Digest and fullness remain
    the consumer's fail-closed responsibility; this helper only prevents the
    publisher from changing the bytes at that exact path before the consumer
    can verify them.
    """

    target = DASHBOARD_DATA_DIR / filename
    try:
        existing = json.loads(target.read_text())
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(existing, dict):
        return False
    block = (existing.get("summary") or {}).get("dispositioned")
    pointer = block.get("source_report") if isinstance(block, dict) else None
    if not isinstance(pointer, dict):
        return False
    raw_path = pointer.get("path")
    digest = pointer.get("sha256")
    if (
        not isinstance(raw_path, str)
        or not isinstance(digest, str)
        or Path(raw_path).is_absolute()
    ):
        return False
    candidate = (REPO_ROOT / raw_path).resolve()
    reports_dir = (REPO_ROOT / "reports").resolve()
    return reports_dir in candidate.parents and candidate == output.resolve()


def _write_dashboard_report(
    report: dict,
    filename: str,
    *,
    full_report_path: Path | None = None,
    dashboard_config: dict | None = None,
    preserve_existing_versioned: bool = False,
) -> None:
    """Publish a dashboard copy and refresh its versioned case evidence.

    A versioned report copied by a skip-capable runner is not a new execution.
    With ``preserve_existing_versioned``, its committed dashboard report and
    chunks therefore remain byte-for-byte unchanged, including the existing
    ``summary.dispositioned.source_report`` path, source-file SHA-256, and
    row-assignment SHA-256 from the prior real execution.  The skip's
    ``full_report_path`` is deliberately ignored: rebinding the preserved slim
    copy to a newly published re-emission would claim a fresh full source that
    did not execute.  ``apply_dispositions --check`` resolves the retained
    repo-relative path under ``reports/`` and validates those prior exact
    bytes, so the preserved binding remains checkable while that source stays
    present and unchanged.  The main publisher also protects a same-path,
    same-day skip from replacing those prior source bytes before this return.

    The flag also covers unversioned reports: a skip leaves any committed
    report byte-for-byte unchanged, whether it came from a real run or was
    itself a re-emission. It publishes only the first copy, when none is
    committed.
    """

    DASHBOARD_DATA_DIR.mkdir(parents=True, exist_ok=True)
    from axiom_oracles.comparison.report import strip_heavy_case_metadata

    adapted = report
    report = _merge_dispositions(report)
    report = dict(report)
    for key in ("provenance", "dataset_identity"):
        if isinstance(report.get(key), dict):
            report[key] = _preserve_relation_binding_diagnostics(report[key], report[key])
    versioned_case_chunks = _uses_versioned_case_chunks(report)
    if preserve_existing_versioned and versioned_case_chunks:
        # A skip-capable runner copied the committed dashboard view and did
        # not execute. Inline-only v1 corpora can legitimately carry cases, so
        # their presence is not proof of a fresh run. Rewriting provenance or
        # chunks would create a new binding without execution; preserve the
        # entire already-bound evidence set for every versioned skip.
        print(
            f"Preserved dashboard report and bound chunks for skipped {report['suite']}"
        )
        return
    target = DASHBOARD_DATA_DIR / filename
    if preserve_existing_versioned and target.exists():
        # A re-emission copies the committed numbers, so publishing it over a
        # committed copy changes labels, never results. Over a real run it
        # replaces the provenance that run recorded (the rulespec SHAs it ran
        # against, its run kind and date) with "re-emitted, SHA unknown", and
        # the affected-rerun selector can then never again prove the suite
        # fresh; on 2026-09-23 that replaced five real SNAP QC reports. Over
        # an earlier re-emission it only moves generated_at, which let the
        # affected rerun commit a generated_at-only diff for 35 EUROMOD,
        # UKMOD and tariff suites sweep after sweep.
        print(
            f"Preserved committed dashboard report {filename} for skipped "
            f"{report['suite']}: a re-emission never replaces a committed report"
        )
        return
    dashboard_config = dashboard_config or {}
    slim = _slim_report_for_dashboard(
        strip_heavy_case_metadata(report),
        versioned_case_chunks=versioned_case_chunks,
        max_mismatches=dashboard_config.get("max_mismatches"),
        max_case_rows=dashboard_config.get("max_case_rows"),
    )
    truncation = slim.get("dashboard_truncation")
    # A premerged-slim copy (v2.1, trimmed mismatch sample, full-run
    # dispositioned block) binds its block to the just-published full
    # report: a source pointer + file digest lets apply_dispositions.py
    # --check fail CLOSED when the source is missing or edited, and the
    # row-level assignment digest catches reclassifications that keep the
    # aggregate counts identical — e.g. two equal-cardinality entries
    # swapping disposition classes (sol stack review r2: F2 residual +
    # fail-open MED).
    # Only when the in-memory merged report is COMPLETE (every mismatch row
    # present) is the published reports/ artifact a re-derivable full report
    # and the row-level digest meaningful. Lanes whose generators already
    # trim their mismatch sample before this point (population diagnostics)
    # keep the pointer-free block they always had.
    merged_summary = report.get("summary") or {}
    merged_is_complete = (
        len(report.get("mismatches") or [])
        == merged_summary.get("mismatch_count")
    )
    slim_summary = slim.get("summary")
    slim_stored = (
        slim_summary.get("stored_mismatch_example_count")
        if isinstance(slim_summary, dict)
        else None
    )
    # Mirrors apply_dispositions._is_premerged_slim_report exactly: the
    # consumer only treats a copy as premerged when its mismatch SAMPLE is
    # actually truncated (stored < mismatch_count). Case-only overflow also
    # writes stored_mismatch_example_count, so a key-presence predicate
    # called those copies premerged while the consumer re-merges them
    # directly — skipping their dashboard publish for no reason (sol stack
    # review r6).
    slim_is_premerged = (
        slim.get("schema_version") == "axiom.comparison_report.v2.1"
        and isinstance(slim_summary, dict)
        and isinstance(slim_summary.get("dispositioned"), dict)
        and isinstance(slim_stored, int)
        and slim_stored < (slim_summary.get("mismatch_count") or 0)
    )
    if full_report_path is not None:
        # The pointer contract mirrors the consumer's
        # (apply_dispositions._resolve_source_pointer): a repo-relative
        # path under reports/. A custom --output-dir can publish the full
        # report outside the repository — or inside it but outside
        # reports/ — where the consumer would reject (or never resolve)
        # the pointer (sol stack reviews r3 + r4).
        try:
            source_rel = (
                full_report_path.resolve()
                .relative_to(REPO_ROOT.resolve())
                .as_posix()
            )
        except ValueError:
            source_rel = None
        if source_rel is None or not source_rel.startswith("reports/"):
            if slim_is_premerged:
                # A premerged-slim copy is only ever trusted through its
                # source binding (or, for suites committing no full
                # report, its pointer-free provenance). When the full
                # report goes to a non-canonical location the copy can
                # be neither pointer-bound nor left pointer-free —
                # apply_dispositions.py --check is guaranteed to flag it
                # either way once the suite commits any full report (sol
                # stack review r5). Canonical artifacts move together: a
                # run publishing its full report elsewhere does not
                # update the committed dashboard copy at all.
                print(
                    f"Dashboard copy {filename} NOT updated: full report "
                    f"published outside reports/ ({full_report_path}); a "
                    "premerged dashboard copy cannot be source-bound to it"
                )
                return
            full_report_path = None
    if (
        full_report_path is not None
        and merged_is_complete
        and slim_is_premerged
        and not _is_v2_report_for(full_report_path, report.get("suite"))
    ):
        # The run's own report is in the harness's shape (tax-populace-
        # compare, for example), which the consumer cannot re-derive from.
        # Publish the adapted v2 report beside it and bind to that instead.
        full_report_path = _write_full_v2_report(adapted, full_report_path)
        source_rel = (
            full_report_path.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
        )
        print(f"Wrote full v2 report: {full_report_path}")
    if (
        full_report_path is not None
        and merged_is_complete
        and slim_is_premerged
    ):
        from axiom_oracles.comparison.dispositions import assignment_digest

        block = dict(slim_summary["dispositioned"])
        block["source_report"] = {
            "path": source_rel,
            "sha256": hashlib.sha256(
                full_report_path.read_bytes()
            ).hexdigest(),
        }
        block["assignment_sha256"] = assignment_digest(report)
        slim_summary = dict(slim_summary)
        slim_summary["dispositioned"] = block
        slim["summary"] = slim_summary
    # Refresh versioned chunks only after every no-publish path above has
    # returned. The dashboard bytes and chunk corpus form one binding; a run
    # that cannot publish the dashboard must not rewrite only the chunks.
    refreshed_chunk_metadata = (
        _refresh_versioned_case_chunks(report) if versioned_case_chunks else None
    )
    # Atomic publish: the dashboard is fetched by the UI and read by tests —
    # it must never be observable as partially written JSON (#448 review
    # round 4).
    dash_fd, dash_name = tempfile.mkstemp(
        dir=DASHBOARD_DATA_DIR, prefix=f".{filename}.", suffix=".tmp"
    )
    try:
        with os.fdopen(dash_fd, "w") as fh:
            fh.write(json.dumps(slim, indent=2, sort_keys=True))
        os.replace(dash_name, target)
    finally:
        Path(dash_name).unlink(missing_ok=True)
    if refreshed_chunk_metadata is not None:
        _write_refreshed_chunk_index(target, refreshed_chunk_metadata)
    print(f"Wrote dashboard report: {target}")
    if truncation:
        print(
            "Dashboard copy truncated: "
            f"{truncation['shown_mismatches']}/{truncation['total_mismatches']} mismatches, "
            f"{truncation['shown_case_rows']}/{truncation['total_case_rows']} case rows "
            "(full report under reports/)."
        )

    manifest_path = DASHBOARD_DATA_DIR / "manifest.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text())
    else:
        manifest = {"reports": []}
    reports = manifest.setdefault("reports", [])
    if filename not in reports:
        reports.append(filename)
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
        print(f"Added {filename} to manifest.json")


if __name__ == "__main__":
    sys.exit(main())
