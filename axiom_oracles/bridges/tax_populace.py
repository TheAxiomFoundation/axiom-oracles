"""Compare federal tax RuleSpec output against PolicyEngine over Microcosm.

This is the federal-tax counterpart to ``snap-populace-compare``. Each comparison
surface has an explicit projection from Microcosm fields into Axiom inputs. The
projection is intentionally conservative: it does not use PE outputs for the
surface under test as Axiom inputs.
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import warnings
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

import yaml

from ..core.us_tax_parameters import self_employment_income_after_section_164_f
from ..engine_identity import EngineIdentityError, engine_receipt, record_engine_receipt
from .jurisdiction import jurisdiction_prefix
from .relation_binding import (
    RelationBinder,
    attach_relation_binding_diagnostics,
    bind_materialized_relations,
    bind_request_relations,
    merge_relation_binding_diagnostics,
    public_relation_binding_diagnostics,
    relation_tuple,
)
from ..rulespec_roots import engine_env, require_canonical_rulespec_root
from .rulespec_paths import _rulespec_public_item_keys
from .population import (
    DEFAULT_US_POPULACE_YEAR,
    format_dataset_identity,
    load_populace_dataset,
    populace_data_requirement,
    population_table,
)
from .tax_unit_roles import apply_source_tax_unit_roles, dataset_year, normalize_role

try:
    import numpy as np
except ImportError:  # pragma: no cover - exercised only without optional oracle deps
    np = None


MIN_POLICYENGINE_US_VERSION = "1.723"
POLICYENGINE_US_DISTRIBUTIONS_IN_TAXABLE_INCOME = "1.756.2"

CTC_PROGRAM_PATH = Path("statutes/26/24.yaml")
CTC_TEST_PATH = Path("statutes/26/24.test.yaml")
CTC_BASE = "us:statutes/26/24"
CTC_H_BASE = "us:statutes/26/24/h"
STANDARD_DEDUCTION_PROGRAM_PATH = Path(
    "policies/irs/rev-proc-2025-32/standard-deduction.yaml"
)
STANDARD_DEDUCTION_BASE = "us:policies/irs/rev-proc-2025-32/standard-deduction"
EMPLOYEE_OASDI_PROGRAM_PATH = Path("statutes/26/3101/a.yaml")
EMPLOYEE_OASDI_BASE = "us:statutes/26/3101/a"
EMPLOYEE_MEDICARE_PROGRAM_PATH = Path("statutes/26/3101/b/1.yaml")
EMPLOYEE_MEDICARE_BASE = "us:statutes/26/3101/b/1"
EMPLOYER_OASDI_PROGRAM_PATH = Path("statutes/26/3111/a.yaml")
EMPLOYER_OASDI_BASE = "us:statutes/26/3111/a"
EMPLOYER_MEDICARE_PROGRAM_PATH = Path("statutes/26/3111/b.yaml")
EMPLOYER_MEDICARE_BASE = "us:statutes/26/3111/b"
OASDI_WAGE_BASE_PROGRAM_PATH = Path("statutes/26/3121/a/1.yaml")
OASDI_WAGE_BASE_BASE = "us:statutes/26/3121/a/1"
OASDI_WAGE_BASE_EXCLUSION_OUTPUT = (
    f"{OASDI_WAGE_BASE_BASE}#oasdi_wage_base_excess_excluded_remuneration"
)
AXIOM_3121_TAXABLE_OASDI_WAGES = "axiom_3121_taxable_oasdi_wages"
FICA_EMPLOYMENT_INCOME_COLUMNS = (
    "employment_income",
    "employment_income_before_lsr",
    "payroll_tax_gross_wages",
)
FICA_PRE_TAX_CONTRIBUTION_COLUMNS = (
    "pre_tax_health_insurance_premiums",
    "health_savings_account_payroll_contributions",
)
CAPITAL_GAINS_PROGRAM_PATH = Path("statutes/26/1/h.yaml")
CAPITAL_GAINS_BASE = "us:statutes/26/1/h"
LONG_TERM_CAPITAL_GAINS_COLUMNS = (
    "long_term_capital_gains_before_response",
    "long_term_capital_gains",
)
# IRS Pub. 596 Worksheet 1 ("Investment Income") baskets for the 26 USC
# 32(i)(2) disqualified-income input; see project_eitc_relevant_investment_income.
EITC_INTEREST_AND_DIVIDEND_COLUMNS = (
    "taxable_interest_income",  # line 1: Form 1040 line 2b
    "tax_exempt_interest_income",  # line 2: Form 1040 line 2a
    "qualified_dividend_income",  # line 3: Form 1040 line 3b, ordinary
    "non_qualified_dividend_income",  # dividends (qualified + non-qualified)
)
EITC_PASSIVE_INCOME_COLUMNS = (
    "rental_income",  # lines 11-12: Schedule E line 26
    "passive_partnership_s_corp_income",  # Schedule E lines 29a/29b
    "farm_rent_income",  # Schedule E line 40 (Form 4835)
)
TAX_BEFORE_CREDITS_PROGRAM_PATH = Path("statutes/26/1/j.yaml")
TAX_BEFORE_CREDITS_BASE = "us:statutes/26/1/j"
EITC_PROGRAM_PATH = Path("statutes/26/32.yaml")
EITC_BASE = "us:statutes/26/32"
CDCC_PROGRAM_PATH = Path("statutes/26/21.yaml")
CDCC_BASE = "us:statutes/26/21"
AOTC_PROGRAM_PATH = Path("statutes/26/25A.yaml")
AOTC_BASE = "us:statutes/26/25A"
NONREFUNDABLE_CREDITS_PROGRAM_PATH = Path("statutes/26/26.yaml")
NONREFUNDABLE_CREDITS_BASE = "us:statutes/26/26"
INCOME_TAX_PROGRAM_PATH = Path("statutes/26/6401.yaml")
INCOME_TAX_BASE = "us:statutes/26/6401"
SECTION_112_BASE = "us:statutes/26/112"
SECTION_32_C_2_BASE = "us:statutes/26/32/c/2"
SECTION_152_C_BASE = "us:statutes/26/152/c"
SECTION_164_F_BASE = "us:statutes/26/164/f"
SECTION_1401_BASE = "us:statutes/26/1401"
SECTION_1402_A_BASE = "us:statutes/26/1402/a"
SECTION_1402_B_BASE = "us:statutes/26/1402/b"
SECTION_7703_BASE = "us:statutes/26/7703"

# The engine's fast mode returns exactly what explain returns except the
# trace (axiom-rules-engine docs/execution-semantics.md, "Fast mode
# contract"), and the bridge reads only output values. Explain builds each
# query's trace by scanning every cached value in the request (engine
# `evaluated_trace_instances`), so over a population request its cost grows
# with the square of the number of tax units. The Medicaid and SNAP Microcosm
# bridges already request fast.
AXIOM_REQUEST_MODE = "fast"


def contribution_and_benefit_base_program_path(year: int) -> Path:
    return Path(f"policies/ssa/contribution-and-benefit-base/{year}.yaml")


def contribution_and_benefit_base_base(year: int) -> str:
    return f"us:policies/ssa/contribution-and-benefit-base/{year}"


def contribution_and_benefit_base_output(year: int) -> str:
    return (
        f"{contribution_and_benefit_base_base(year)}"
        "#contribution_and_benefit_base_under_section_230_of_social_security_act"
    )


def contribution_and_benefit_base_output_candidates(year: int) -> tuple[str, ...]:
    base = contribution_and_benefit_base_base(year)
    return (
        contribution_and_benefit_base_output(year),
        f"{base}#contribution_and_benefit_base",
    )


def contribution_and_benefit_base_output_for_program(
    program: Path,
    *,
    year: int,
) -> str:
    """Return the final contribution-and-benefit-base output exported by a file."""
    try:
        payload = yaml.safe_load(program.read_text()) or {}
    except (OSError, yaml.YAMLError):
        return contribution_and_benefit_base_output(year)
    rules = payload.get("rules") if isinstance(payload, dict) else None
    if not isinstance(rules, list):
        return contribution_and_benefit_base_output(year)
    exported_names = {
        rule.get("name")
        for rule in rules
        if isinstance(rule, dict) and isinstance(rule.get("name"), str)
    }
    for output in contribution_and_benefit_base_output_candidates(year):
        local_name = output.rsplit("#", 1)[-1]
        if local_name in exported_names:
            return output
    return contribution_and_benefit_base_output(year)


CTC_OUTPUTS = {
    "ctc_before_advance_payments": {
        "axiom": f"{CTC_BASE}#ctc_before_advance_payments",
        "pe": "ctc",
    },
    "ctc_maximum_before_phaseout": {
        "axiom": f"{CTC_BASE}#ctc_maximum_before_phaseout",
        "pe": "ctc_maximum",
    },
    "ctc_phaseout_threshold": {
        "axiom": f"{CTC_BASE}#ctc_phaseout_threshold",
        "pe": "ctc_phase_out_threshold",
    },
    "ctc_phaseout_amount": {
        "axiom": f"{CTC_BASE}#ctc_phaseout_amount",
        "pe": "ctc_phase_out",
    },
    "ctc_qualifying_children_count": {
        "axiom": f"{CTC_BASE}#ctc_qualifying_children_count",
        "pe": "ctc_qualifying_children",
    },
}
STANDARD_DEDUCTION_OUTPUTS = {
    "basic_standard_deduction": {
        "axiom": f"{STANDARD_DEDUCTION_BASE}#basic_standard_deduction_after_dependent_limit",
        "pe": "basic_standard_deduction",
    },
    "additional_standard_deduction": {
        "axiom": f"{STANDARD_DEDUCTION_BASE}#additional_standard_deduction_for_aged_or_blind",
        "pe": "additional_standard_deduction",
    },
    "standard_deduction": {
        "axiom": f"{STANDARD_DEDUCTION_BASE}#standard_deduction",
        "pe": "standard_deduction",
    },
}
PAYROLL_SURFACES = {
    "employee-oasdi": {
        "program": EMPLOYEE_OASDI_PROGRAM_PATH,
        "base": EMPLOYEE_OASDI_BASE,
        "wage_input": AXIOM_3121_TAXABLE_OASDI_WAGES,
        "outputs": {
            "employee_social_security_tax": {
                "axiom": f"{EMPLOYEE_OASDI_BASE}#oasdi_wage_tax",
                "pe": "employee_social_security_tax",
            },
        },
    },
    "employee-medicare": {
        "program": EMPLOYEE_MEDICARE_PROGRAM_PATH,
        "base": EMPLOYEE_MEDICARE_BASE,
        "wage_input": "payroll_tax_gross_wages",
        "outputs": {
            "employee_medicare_tax": {
                "axiom": f"{EMPLOYEE_MEDICARE_BASE}#hospital_insurance_wage_tax",
                "pe": "employee_medicare_tax",
            },
        },
    },
    "employer-oasdi": {
        "program": EMPLOYER_OASDI_PROGRAM_PATH,
        "base": EMPLOYER_OASDI_BASE,
        "wage_input": AXIOM_3121_TAXABLE_OASDI_WAGES,
        "outputs": {
            "employer_social_security_tax": {
                "axiom": f"{EMPLOYER_OASDI_BASE}#employer_oasdi_excise_tax",
                "pe": "employer_social_security_tax",
            },
        },
    },
    "employer-medicare": {
        "program": EMPLOYER_MEDICARE_PROGRAM_PATH,
        "base": EMPLOYER_MEDICARE_BASE,
        "wage_input": "payroll_tax_gross_wages",
        "outputs": {
            "employer_medicare_tax": {
                "axiom": f"{EMPLOYER_MEDICARE_BASE}#hospital_insurance_employer_tax",
                "pe": "employer_medicare_tax",
            },
        },
    },
}
CAPITAL_GAINS_DEFINITION_OUTPUTS = {
    "net_capital_gain": {
        "axiom": f"{CAPITAL_GAINS_BASE}#net_capital_gain",
        "pe": "net_capital_gain",
    },
    "adjusted_net_capital_gain": {
        "axiom": f"{CAPITAL_GAINS_BASE}#adjusted_net_capital_gain",
        "pe": "adjusted_net_capital_gain",
    },
}
TAX_BEFORE_CREDITS_OUTPUTS = {
    "income_tax_main_rates": {
        "axiom": f"{TAX_BEFORE_CREDITS_BASE}#income_tax_main_rates",
        "pe": "income_tax_main_rates",
    },
}
EITC_OUTPUTS = {
    "eitc_earned_income": {
        "axiom": f"{SECTION_32_C_2_BASE}#earned_income",
        "pe": "eitc_earned_income",
    },
    "eitc_child_count": {
        "axiom": f"{EITC_BASE}#eitc_child_count",
        "pe": "eitc_child_count",
    },
    "eitc_phase_in_rate": {
        "axiom": f"{EITC_BASE}#eitc_phase_in_rate",
        "pe": "eitc_phase_in_rate",
    },
    "eitc_phase_out_rate": {
        "axiom": f"{EITC_BASE}#eitc_phase_out_rate",
        "pe": "eitc_phase_out_rate",
    },
    "eitc_maximum": {
        "axiom": f"{EITC_BASE}#eitc_maximum",
        "pe": "eitc_maximum",
    },
    "eitc_phase_out_start": {
        "axiom": f"{EITC_BASE}#eitc_phase_out_start",
        "pe": "eitc_phase_out_start",
    },
    "eitc_phased_in": {
        "axiom": f"{EITC_BASE}#eitc_phased_in",
        "pe": "eitc_phased_in",
    },
    "eitc_reduction": {
        "axiom": f"{EITC_BASE}#eitc_reduction",
        "pe": "eitc_reduction",
    },
    "eitc_investment_income_eligible": {
        "axiom": f"{EITC_BASE}#eitc_investment_income_eligible",
        "pe": "eitc_investment_income_eligible",
    },
    "eitc_demographic_eligible": {
        "axiom": f"{EITC_BASE}#eitc_demographic_eligible",
        "pe": "eitc_demographic_eligible",
    },
    "eitc_eligible": {
        "axiom": f"{EITC_BASE}#eitc_allowed",
        "pe": "eitc_eligible",
    },
}
CDCC_OUTPUTS = {
    "cdcc_qualifying_individual_count": {
        "axiom": f"{CDCC_BASE}#cdcc_qualifying_individual_count",
        "pe": "count_cdcc_eligible",
    },
    "cdcc_dollar_limit": {
        "axiom": f"{CDCC_BASE}#cdcc_dollar_limit",
        "pe": "cdcc_limit",
    },
    "cdcc_creditable_expenses": {
        "axiom": f"{CDCC_BASE}#cdcc_creditable_expenses",
        "pe": "cdcc_relevant_expenses",
    },
    "cdcc_rate": {
        "axiom": f"{CDCC_BASE}#cdcc_rate",
        "pe": "cdcc_rate",
    },
    "cdcc_potential": {
        "axiom": f"{CDCC_BASE}#cdcc_potential",
        "pe": "cdcc_potential",
    },
    "cdcc": {
        "axiom": f"{CDCC_BASE}#cdcc",
        "pe": "cdcc",
    },
}
AOTC_OUTPUTS = {
    "american_opportunity_credit": {
        "axiom": f"{AOTC_BASE}#american_opportunity_credit",
        "pe": "american_opportunity_credit",
    },
    "refundable_american_opportunity_credit": {
        "axiom": f"{AOTC_BASE}#refundable_american_opportunity_credit",
        "pe": "refundable_american_opportunity_credit",
    },
    "non_refundable_american_opportunity_credit": {
        "axiom": f"{AOTC_BASE}#non_refundable_american_opportunity_credit",
        "pe": "non_refundable_american_opportunity_credit",
    },
    "education_tax_credits": {
        "axiom": f"{AOTC_BASE}#education_tax_credits",
        "pe": "education_tax_credits",
    },
}
NONREFUNDABLE_CREDITS_OUTPUTS = {
    "income_tax_non_refundable_credits": {
        "axiom": f"{NONREFUNDABLE_CREDITS_BASE}#income_tax_non_refundable_credits",
        "pe": "income_tax_non_refundable_credits",
    },
    "income_tax_unavailable_non_refundable_credits": {
        "axiom": f"{NONREFUNDABLE_CREDITS_BASE}#income_tax_unavailable_non_refundable_credits",
        "pe": "income_tax_unavailable_non_refundable_credits",
    },
    "income_tax_capped_non_refundable_credits": {
        "axiom": f"{NONREFUNDABLE_CREDITS_BASE}#income_tax_capped_non_refundable_credits",
        "pe": "income_tax_capped_non_refundable_credits",
    },
}
INCOME_TAX_OUTPUTS = {
    "income_tax_refundable_credits": {
        "axiom": f"{INCOME_TAX_BASE}#income_tax_refundable_credits",
        "pe": "income_tax_refundable_credits",
    },
    "income_tax": {
        "axiom": f"{INCOME_TAX_BASE}#income_tax",
        "pe": "income_tax",
    },
}
SURFACE_OUTPUTS = {
    "ctc": CTC_OUTPUTS,
    "standard-deduction": STANDARD_DEDUCTION_OUTPUTS,
    "capital-gain-definitions": CAPITAL_GAINS_DEFINITION_OUTPUTS,
    "tax-before-credits": TAX_BEFORE_CREDITS_OUTPUTS,
    "eitc": EITC_OUTPUTS,
    "cdcc": CDCC_OUTPUTS,
    "aotc": AOTC_OUTPUTS,
    "nonrefundable-credits": NONREFUNDABLE_CREDITS_OUTPUTS,
    "income-tax": INCOME_TAX_OUTPUTS,
    **{surface: config["outputs"] for surface, config in PAYROLL_SURFACES.items()},
}
SURFACE_PROGRAM_PATHS = {
    "ctc": CTC_PROGRAM_PATH,
    "standard-deduction": STANDARD_DEDUCTION_PROGRAM_PATH,
    "capital-gain-definitions": CAPITAL_GAINS_PROGRAM_PATH,
    "tax-before-credits": TAX_BEFORE_CREDITS_PROGRAM_PATH,
    "eitc": EITC_PROGRAM_PATH,
    "cdcc": CDCC_PROGRAM_PATH,
    "aotc": AOTC_PROGRAM_PATH,
    "nonrefundable-credits": NONREFUNDABLE_CREDITS_PROGRAM_PATH,
    "income-tax": INCOME_TAX_PROGRAM_PATH,
    **{surface: config["program"] for surface, config in PAYROLL_SURFACES.items()},
}


def resolve_rulespec_program_path(rulespec_root: Path, program_path: Path) -> Path:
    """Resolve pre- and post-country-monorepo RuleSpec paths."""

    direct = rulespec_root / program_path
    if direct.exists():
        return direct
    prefix = jurisdiction_prefix(rulespec_root)
    if prefix and (not program_path.parts or program_path.parts[0] != prefix):
        country_scoped = rulespec_root / prefix / program_path
        if country_scoped.exists():
            return country_scoped
        return country_scoped
    return direct


PE_TAX_UNIT_VARIABLES = tuple(
    sorted(
        {
            "additional_standard_deduction",
            "adjusted_gross_income",
            "adjusted_net_capital_gain",
            "american_opportunity_credit",
            "basic_standard_deduction",
            "cdcc",
            "cdcc_credit_limit",
            "cdcc_limit",
            "cdcc_potential",
            "cdcc_rate",
            "cdcc_relevant_expenses",
            "count_cdcc_eligible",
            "ctc",
            "ctc_maximum",
            "ctc_phase_out",
            "ctc_phase_out_threshold",
            "ctc_qualifying_children",
            "eitc_child_count",
            "eitc_demographic_eligible",
            "eitc_earned_income",
            "eitc_eligible",
            "eitc_investment_income_eligible",
            "eitc_maximum",
            "eitc_phase_in_rate",
            "eitc_phase_out_rate",
            "eitc_phase_out_start",
            "eitc_phased_in",
            "eitc_reduction",
            "education_tax_credits",
            "elderly_disabled_credit",
            "energy_efficient_home_improvement_credit",
            "filing_status",
            "foreign_tax_credit",
            "income_tax",
            "income_tax_before_credits",
            "income_tax_before_refundable_credits",
            "income_tax_capped_non_refundable_credits",
            "income_tax_non_refundable_credits",
            "income_tax_refundable_credits",
            "income_tax_unavailable_non_refundable_credits",
            "min_head_spouse_earned",
            "net_capital_gain",
            "new_clean_vehicle_credit",
            "non_refundable_american_opportunity_credit",
            "non_refundable_ctc",
            "refundable_american_opportunity_credit",
            "income_tax_main_rates",
            "residential_clean_energy_credit",
            "savers_credit",
            "standard_deduction",
            "tax_unit_childcare_expenses",
            "taxable_income",
            "unrecaptured_section_1250_gain",
            "used_clean_vehicle_credit",
            "lifetime_learning_credit",
        }
    )
)
PE_PERSON_VARIABLES = tuple(
    sorted(
        {
            "employee_medicare_tax",
            "employee_social_security_tax",
            "employer_medicare_tax",
            "employer_social_security_tax",
            "attends_eligible_educational_institution_for_american_opportunity_credit",
            "american_opportunity_credit_claimed_prior_years",
            "educational_assistance",
            "employment_income",
            "employment_income_before_lsr",
            "irs_employment_income",
            "farm_operations_income",
            "farm_rent_income",
            "has_american_opportunity_credit_1098_t_or_exception",
            "has_american_opportunity_credit_institution_ein",
            "has_completed_first_four_years_of_postsecondary_education",
            "is_incapable_of_self_care",
            "is_enrolled_at_least_half_time_for_american_opportunity_credit",
            "is_pursuing_credential_for_american_opportunity_credit",
            "is_tax_unit_head",
            "is_tax_unit_head_or_spouse",
            "is_tax_unit_spouse",
            "investment_income_elected_form_4952",
            "long_term_capital_gains",
            "long_term_capital_gains_before_response",
            "long_term_capital_gains_on_collectibles",
            "long_term_capital_gains_on_small_business_stock",
            "non_qualified_dividend_income",
            "non_sch_d_capital_gains",
            "payroll_tax_gross_wages",
            "pre_tax_health_insurance_premiums",
            "qualified_tuition_expenses",
            "qualified_dividend_income",
            "rental_income",
            "self_employment_income_before_lsr",
            "short_term_capital_gains",
            "sstb_self_employment_income_before_lsr",
            "taxable_interest_income",
            "tax_exempt_interest_income",
            "health_savings_account_payroll_contributions",
        }
    )
)
PAYROLL_PE_PERSON_SUPPORT_VARIABLES = (
    "employment_income",
    "payroll_tax_gross_wages",
    *FICA_PRE_TAX_CONTRIBUTION_COLUMNS,
)

FILING_STATUS_CODES = {
    "SINGLE": 0,
    "JOINT": 1,
    "SEPARATE": 2,
    "HEAD_OF_HOUSEHOLD": 3,
    "SURVIVING_SPOUSE": 4,
}
VALID_CHILD_SSN_TYPES = {"CITIZEN", "NON_CITIZEN_VALID_EAD"}


@dataclass(frozen=True)
class TaxComparisonRow:
    surface: str
    entity_id: str
    output: str
    axiom: float
    policyengine: float
    diff: float
    # Who the household is — member ages and total employment income —
    # so a mismatch row is reviewable without reopening the dataset.
    ages: tuple[int, ...] = ()
    earned: float | None = None
    # Invalid returns remain diagnostics, outside comparison denominators.
    uncompared: bool = False


@dataclass(frozen=True)
class TaxComparisonReport:
    compared_tax_units: int
    compared_persons: int
    compared_values: int
    mismatches: list[TaxComparisonRow]
    output_summary: list[dict[str, Any]]
    projection_notes: list[str]
    dataset_identity: dict[str, Any] | None = None
    relation_binding_diagnostics: dict[str, Any] | None = field(
        default=None, kw_only=True
    )
    observed_outputs: list[dict[str, Any]] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        from axiom_oracles.conformance.observations import json_output_values

        return json_output_values(
            {
                **(
                    {
                        "provenance": {
                            "relation_binding_diagnostics": public_relation_binding_diagnostics(
                                self.relation_binding_diagnostics,
                            ),
                        }
                    }
                    if self.relation_binding_diagnostics
                    else {}
                ),
                "compared_tax_units": self.compared_tax_units,
                "compared_persons": self.compared_persons,
                "compared_values": self.compared_values,
                "mismatch_count": len(self.mismatches),
                "uncompared_mismatches": sum(
                    row.get("uncompared_mismatches", 0) for row in self.output_summary
                ),
                "mismatches": [row.__dict__ for row in self.mismatches],
                "output_summary": self.output_summary,
                "projection_notes": self.projection_notes,
                "dataset_identity": self.dataset_identity,
                "observed_outputs": self.observed_outputs,
                "errors": self.errors,
            }
        )


@dataclass(frozen=True)
class PersonProjectionContext:
    is_head: bool
    is_spouse: bool
    is_tax_unit_dependent: bool
    individual_is_younger_than_taxpayer: bool
    qualifying_child_under_section_152_c: bool
    qualifying_child_described_in_subsection_c: bool
    has_valid_child_ssn: bool
    filer_has_valid_child_ctc_ssn: bool


def configure_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="Workspace root containing rulespec-us and axiom-rules-engine",
    )
    parser.add_argument(
        "--rulespec-root",
        type=Path,
        default=None,
        help="rulespec-us checkout; defaults to <root>/rulespec-us",
    )
    parser.add_argument(
        "--axiom-rules-engine-path",
        type=Path,
        default=None,
        help="axiom-rules-engine checkout; defaults to <root>/axiom-rules-engine",
    )
    parser.add_argument("--year", type=int, default=2026)
    parser.add_argument(
        "--sample-size",
        type=int,
        default=100,
        help=(
            "Number of positive-weight Microcosm tax units to compare; "
            "0 compares all eligible tax units"
        ),
    )
    parser.add_argument(
        "--tax-unit-id",
        type=int,
        action="append",
        default=None,
        dest="tax_unit_ids",
        help=(
            "Compare a specific Microcosm tax_unit_id. Repeat to compare multiple "
            "known residual cases; when provided this bypasses --sample-size."
        ),
    )
    parser.add_argument(
        "--positive-ctc-only",
        action="store_true",
        help="Restrict to Microcosm tax units with positive PolicyEngine CTC",
    )
    parser.add_argument(
        "--surface",
        choices=["all", *SURFACE_OUTPUTS],
        default="all",
        help="Federal tax surface to compare; defaults to all supported surfaces",
    )
    parser.add_argument(
        "--data-folder",
        type=Path,
        default=Path(".axiom") / "policyengine-data",
        help="Deprecated; Microcosm uses the Hugging Face cache.",
    )
    parser.add_argument(
        "--populace-year",
        type=int,
        default=DEFAULT_US_POPULACE_YEAR,
        help="Published US Microcosm dataset year to load.",
    )
    parser.add_argument(
        "--tolerance",
        type=float,
        default=0.01,
        help="Absolute tolerance for matching PolicyEngine outputs",
    )
    parser.add_argument(
        "--relative-tolerance",
        type=float,
        default=2e-7,
        help=(
            "Relative tolerance for large floating PolicyEngine intermediates; "
            "ordinary dollar outputs remain controlled by --tolerance"
        ),
    )
    parser.add_argument("--json", action="store_true", help="Output as JSON")
    parser.add_argument(
        "--allow-policyengine-us-version",
        action="store_true",
        help=(
            "Allow the installed policyengine-us version to differ from the "
            "pinned oracle baseline. Intended only for validating local "
            "PolicyEngine fixes before release."
        ),
    )
    parser.add_argument(
        "--allow-uncertified-policyengine-data",
        action="store_true",
        help=(
            "Deprecated; Microcosm validation no longer loads policyengine.py microdata."
        ),
    )
    parser.add_argument(
        "--fail-on-mismatch",
        action="store_true",
        help="Exit nonzero when any compared value differs beyond tolerance",
    )


def main(args: argparse.Namespace) -> int:
    report = compare_tax_ecps(
        workspace_root=resolve_workspace_root(args.root),
        rulespec_root=args.rulespec_root,
        axiom_rules_path=args.axiom_rules_engine_path,
        year=args.year,
        sample_size=args.sample_size,
        positive_ctc_only=args.positive_ctc_only,
        surface=args.surface,
        data_folder=args.data_folder,
        populace_year=args.populace_year,
        tolerance=args.tolerance,
        relative_tolerance=args.relative_tolerance,
        tax_unit_ids=tuple(args.tax_unit_ids or ()),
        allow_policyengine_us_version=args.allow_policyengine_us_version,
        allow_uncertified_policyengine_data=args.allow_uncertified_policyengine_data,
    )
    if args.json:
        print(json.dumps(report.to_json(), indent=2, sort_keys=True))
    else:
        print_report(
            report,
            tolerance=args.tolerance,
            relative_tolerance=args.relative_tolerance,
        )
    if args.fail_on_mismatch and report.mismatches:
        return 1
    return 0


def compare_tax_ecps(
    *,
    workspace_root: Path,
    rulespec_root: Path | None,
    axiom_rules_path: Path | None,
    year: int,
    sample_size: int,
    positive_ctc_only: bool,
    surface: str,
    data_folder: Path,
    populace_year: int,
    tolerance: float,
    relative_tolerance: float,
    tax_unit_ids: tuple[int, ...] = (),
    allow_policyengine_us_version: bool = False,
    allow_uncertified_policyengine_data: bool = False,
) -> TaxComparisonReport:
    require_numpy()
    require_policyengine_versions(
        allow_policyengine_us_version=allow_policyengine_us_version,
    )
    resolved_rulespec_root = (rulespec_root or workspace_root / "rulespec-us").resolve()
    resolved_axiom_rules_path = (
        axiom_rules_path or workspace_root / "axiom-rules-engine"
    ).resolve()
    surfaces = list(SURFACE_OUTPUTS) if surface == "all" else [surface]
    tax_unit_variables, person_variables = policyengine_variables_for_surfaces(
        surfaces,
        positive_ctc_only=positive_ctc_only,
    )
    pe_data = load_policyengine_tax_data(
        year=year,
        sample_size=sample_size,
        positive_ctc_only=positive_ctc_only,
        tax_unit_ids=tax_unit_ids,
        data_folder=data_folder,
        populace_year=populace_year,
        allow_uncertified_policyengine_data=allow_uncertified_policyengine_data,
        tax_unit_variables=tax_unit_variables,
        person_variables=person_variables,
    )
    surface_results: dict[str, list[dict[str, Any]]] = {}
    oasdi_wage_base_results: list[dict[str, Any]] | None = None
    contribution_base: float | None = None
    for selected_surface in surfaces:
        program = resolve_rulespec_program_path(
            resolved_rulespec_root,
            SURFACE_PROGRAM_PATHS[selected_surface],
        )
        if not program.exists():
            raise SystemExit(f"{selected_surface} RuleSpec not found: {program}")
        if selected_surface == "eitc" or payroll_surface_uses_axiom_3121(
            selected_surface
        ):
            if contribution_base is None:
                contribution_base_program = resolve_rulespec_program_path(
                    resolved_rulespec_root,
                    contribution_and_benefit_base_program_path(year),
                )
                if not contribution_base_program.exists():
                    raise SystemExit(
                        "Contribution-and-benefit-base RuleSpec not found: "
                        f"{contribution_base_program}"
                    )
                contribution_base_output = (
                    contribution_and_benefit_base_output_for_program(
                        contribution_base_program,
                        year=year,
                    )
                )
                contribution_base = contribution_and_benefit_base_from_rulespec_test(
                    resolved_rulespec_root,
                    year=year,
                    output=contribution_base_output,
                )
                if contribution_base is None:
                    contribution_base_results = run_axiom_program(
                        program=contribution_base_program,
                        request=build_contribution_and_benefit_base_request(
                            year=year,
                            output=contribution_base_output,
                        ),
                        rulespec_root=resolved_rulespec_root,
                        axiom_rules_path=resolved_axiom_rules_path,
                    )
                    contribution_base = contribution_and_benefit_base_from_results(
                        contribution_base_results,
                        year=year,
                        output=contribution_base_output,
                    )
            if oasdi_wage_base_results is None:
                oasdi_program = resolve_rulespec_program_path(
                    resolved_rulespec_root,
                    OASDI_WAGE_BASE_PROGRAM_PATH,
                )
                if not oasdi_program.exists():
                    raise SystemExit(
                        f"OASDI wage-base RuleSpec not found: {oasdi_program}"
                    )
                oasdi_request = build_oasdi_wage_base_request(
                    pe_data=pe_data,
                    year=year,
                    contribution_base=contribution_base,
                )
                oasdi_wage_base_results = run_axiom_program(
                    program=oasdi_program,
                    request=oasdi_request,
                    rulespec_root=resolved_rulespec_root,
                    axiom_rules_path=resolved_axiom_rules_path,
                )
        request = build_axiom_request(
            pe_data=pe_data,
            year=year,
            surface=selected_surface,
            oasdi_wage_base_results=oasdi_wage_base_results,
            contribution_base=contribution_base,
        )
        surface_results[selected_surface] = run_axiom_program(
            program=program,
            request=request,
            rulespec_root=resolved_rulespec_root,
            axiom_rules_path=resolved_axiom_rules_path,
        )
    return compare_outputs(
        pe_data=pe_data,
        axiom_outputs_by_surface=surface_results,
        tolerance=tolerance,
        relative_tolerance=relative_tolerance,
    )


def array(values: Any) -> np.ndarray:
    require_numpy()
    if hasattr(values, "to_numpy"):
        return values.to_numpy()
    if hasattr(values, "values"):
        return np.asarray(values.values)
    return np.asarray(values)


def calculate(sim: Any, name: str, period: str | int) -> np.ndarray:
    return array(sim.calculate(name, period=period))


def validate_policyengine_outputs(
    values: Any,
    *,
    variable: str,
    entity_ids: Any,
    entity: str,
) -> None:
    """Reject invalid calculated support values before input money projections."""
    if variable == "filing_status":  # PolicyEngine's categorical enum.
        return
    finite = np.isfinite(np.asarray(values, dtype=float))
    invalid = np.flatnonzero(~finite)
    if len(invalid):
        entity_id = int(entity_ids.iloc[int(invalid[0])])
        raise ValueError(
            f"PolicyEngine {entity}_{entity_id} {variable}: missing or nonfinite output"
        )


def load_policyengine_tax_data(
    *,
    year: int,
    sample_size: int,
    positive_ctc_only: bool,
    data_folder: Path,
    populace_year: int,
    tax_unit_ids: tuple[int, ...] = (),
    allow_uncertified_policyengine_data: bool = False,
    tax_unit_variables: tuple[str, ...] = PE_TAX_UNIT_VARIABLES,
    person_variables: tuple[str, ...] = PE_PERSON_VARIABLES,
) -> dict[str, Any]:
    try:
        from policyengine_us import Microsimulation
    except ImportError as exc:  # pragma: no cover - optional runtime dependency
        raise SystemExit(policyengine_install_message()) from exc

    _ = data_folder
    _ = allow_uncertified_policyengine_data
    log(f"Loading PolicyEngine Microcosm US {populace_year} dataset...")
    dataset_identity: dict[str, Any] = {}
    dataset = load_populace_dataset(
        "us",
        year=populace_year,
        command="tax-populace-compare",
        provenance=dataset_identity,
    )
    sim = Microsimulation(dataset=dataset)

    raw_tax_units = population_table(dataset, "tax_unit")
    raw_persons = population_table(dataset, "person")
    raw_households = population_table(dataset, "household")
    # PolicyEngine's role flags decide its filing status and every credit, and
    # this bridge's filers and person contexts read the same flags, so the
    # constructor's roles go in before anything is calculated
    # (axiom-oracles#633).
    tax_unit_roles = apply_source_tax_unit_roles(
        sim,
        raw_persons,
        data_year=dataset_year(dataset, populace_year),
        year=year,
    )
    log(f"Microcosm tax-unit roles: {tax_unit_roles}")
    log("Running PolicyEngine tax outputs...")
    # Outputs and the positive-CTC selection mask below are positional.
    # Checking the roles by ID alone does not establish this ordering.
    for key, table in (("person_id", raw_persons), ("tax_unit_id", raw_tax_units)):
        if not np.array_equal(calculate(sim, key, year), table[key]):
            raise ValueError(f"PolicyEngine {key} order differs from the source table")
    membership = array(sim.calculate("tax_unit_id", period=year, map_to="person"))
    if not np.array_equal(membership, raw_persons["person_tax_unit_id"]):
        raise ValueError("PolicyEngine membership differs from source person_tax_unit_id")
    tax_unit_outputs = raw_tax_units[["tax_unit_id"]].copy()
    for variable in tax_unit_variables:
        tax_unit_outputs[variable] = calculate(sim, variable, year)
        validate_policyengine_outputs(
            tax_unit_outputs[variable],
            variable=variable,
            entity_ids=raw_tax_units["tax_unit_id"],
            entity="tax_unit",
        )
    person_outputs = raw_persons[["person_id"]].copy()
    for variable in person_variables:
        person_outputs[variable] = calculate(sim, variable, year)
        validate_policyengine_outputs(
            person_outputs[variable],
            variable=variable,
            entity_ids=raw_persons["person_id"],
            entity="person",
        )
    indices = select_tax_unit_indices(
        raw_tax_units=raw_tax_units,
        raw_persons=raw_persons,
        raw_households=raw_households,
        tax_units=tax_unit_outputs,
        sample_size=sample_size,
        positive_ctc_only=positive_ctc_only,
        tax_unit_ids=tax_unit_ids,
    )
    selected = raw_tax_units.iloc[indices].copy()
    selected = remove_raw_columns_replaced_by_outputs(
        raw=selected,
        outputs=tax_unit_outputs,
        key="tax_unit_id",
    )
    selected = selected.merge(
        tax_unit_outputs,
        on="tax_unit_id",
        how="left",
        validate="one_to_one",
    )
    selected_ids = set(int(value) for value in selected["tax_unit_id"])
    selected_persons = raw_persons[
        raw_persons["person_tax_unit_id"].astype(int).isin(selected_ids)
    ].copy()
    selected_persons = remove_raw_columns_replaced_by_outputs(
        raw=selected_persons,
        outputs=person_outputs,
        key="person_id",
    )
    selected_persons = selected_persons.merge(
        person_outputs,
        on="person_id",
        how="left",
        validate="one_to_one",
    )
    return {
        "tax_units": selected,
        "persons": selected_persons,
        "tax_unit_ids": [int(value) for value in selected["tax_unit_id"]],
        "person_ids": [int(value) for value in selected_persons["person_id"]],
        "dataset_identity": dataset_identity,
        "tax_unit_roles": tax_unit_roles,
    }


def remove_raw_columns_replaced_by_outputs(*, raw: Any, outputs: Any, key: str) -> Any:
    """Avoid suffixing while keeping period-aligned PolicyEngine values.

    Microcosm stores source-year inputs, while the oracle may compare a later
    tax year after PolicyEngine uprating. If a requested PE output shares a raw
    column name, drop the raw column before merging so projections use the
    period-specific PE value instead of stale source-year data.
    """

    duplicate_columns = set(raw.columns).intersection(outputs.columns) - {key}
    if not duplicate_columns:
        return raw
    return raw.drop(columns=sorted(duplicate_columns))


def policyengine_variables_for_surfaces(
    surfaces: list[str],
    *,
    positive_ctc_only: bool = False,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return the minimal PolicyEngine outputs needed for selected surfaces.

    The non-payroll projections still rely on several tax-unit support outputs
    besides the compared variables, so keep their long-standing broad request.
    Payroll projections are person-only and should not depend on EITC/CTC
    variables that may be absent on a pinned PolicyEngine oracle version.
    """

    if not surfaces or any(surface not in PAYROLL_SURFACES for surface in surfaces):
        return PE_TAX_UNIT_VARIABLES, PE_PERSON_VARIABLES

    tax_unit_variables = {"ctc"} if positive_ctc_only else set()
    person_variables = set(PAYROLL_PE_PERSON_SUPPORT_VARIABLES)
    for surface in surfaces:
        person_variables.update(
            spec["pe"] for spec in PAYROLL_SURFACES[surface]["outputs"].values()
        )
    return tuple(sorted(tax_unit_variables)), tuple(sorted(person_variables))


def select_tax_unit_indices(
    *,
    raw_tax_units: Any,
    tax_units: Any,
    sample_size: int,
    positive_ctc_only: bool,
    tax_unit_ids: tuple[int, ...] = (),
    raw_persons: Any | None = None,
    raw_households: Any | None = None,
) -> Any:
    """Select Microcosm tax-unit row indices for oracle comparison."""
    mask = tax_unit_positive_weight_mask(
        raw_tax_units=raw_tax_units,
        raw_persons=raw_persons,
        raw_households=raw_households,
    )
    if positive_ctc_only:
        mask &= np.asarray(tax_units["ctc"]) > 0
    if not tax_unit_ids:
        indices = np.flatnonzero(mask)
        if sample_size > 0:
            indices = indices[:sample_size]
        return indices

    requested_ids = tuple(dict.fromkeys(int(value) for value in tax_unit_ids))
    raw_ids = np.asarray(raw_tax_units["tax_unit_id"], dtype=int)
    index_by_id = {int(tax_unit_id): index for index, tax_unit_id in enumerate(raw_ids)}
    selected: list[int] = []
    missing: list[int] = []
    filtered: list[int] = []
    for tax_unit_id in requested_ids:
        index = index_by_id.get(tax_unit_id)
        if index is None:
            missing.append(tax_unit_id)
        elif not bool(mask[index]):
            filtered.append(tax_unit_id)
        else:
            selected.append(index)
    if missing:
        raise SystemExit(
            "Requested Microcosm tax_unit_id not found: "
            + ", ".join(str(value) for value in missing)
        )
    if filtered:
        raise SystemExit(
            "Requested Microcosm tax_unit_id is not eligible for this comparison: "
            + ", ".join(str(value) for value in filtered)
        )
    return np.asarray(selected, dtype=int)


def tax_unit_positive_weight_mask(
    *,
    raw_tax_units: Any,
    raw_persons: Any | None = None,
    raw_households: Any | None = None,
) -> np.ndarray:
    """Return positive-weight tax-unit rows across legacy and Microcosm schemas."""

    if "tax_unit_weight" in raw_tax_units.columns:
        return np.asarray(raw_tax_units["tax_unit_weight"]) > 0
    if "household_weight" in raw_tax_units.columns:
        return np.asarray(raw_tax_units["household_weight"]) > 0
    if raw_persons is None or raw_households is None:
        raise SystemExit(
            "Microcosm tax-unit table has no tax_unit_weight; provide person and "
            "household tables to derive weights from household_weight."
        )

    required_person_columns = {"person_tax_unit_id", "person_household_id"}
    missing_person_columns = required_person_columns - set(raw_persons.columns)
    if missing_person_columns:
        raise SystemExit(
            "Microcosm person table is missing required tax-unit weight columns: "
            + ", ".join(sorted(missing_person_columns))
        )
    required_household_columns = {"household_id", "household_weight"}
    missing_household_columns = required_household_columns - set(raw_households.columns)
    if missing_household_columns:
        raise SystemExit(
            "Microcosm household table is missing required tax-unit weight columns: "
            + ", ".join(sorted(missing_household_columns))
        )

    household_weights = raw_households.set_index("household_id")["household_weight"]
    person_links = raw_persons[["person_tax_unit_id", "person_household_id"]].copy()
    person_links["tax_unit_household_weight"] = person_links["person_household_id"].map(
        household_weights
    )
    tax_unit_weights = person_links.groupby("person_tax_unit_id")[
        "tax_unit_household_weight"
    ].max()
    row_weights = raw_tax_units["tax_unit_id"].map(tax_unit_weights).fillna(0)
    return np.asarray(row_weights) > 0


def _install_policyengine_data_certification_override() -> None:
    """Deprecated no-op kept for old tests/imports."""
    return None


def policyengine_data_certification_override_required() -> bool:
    """Return whether Microcosm validation needs a PE.py data override."""
    return False


def tax_relation_record(
    artifact: dict[str, Any] | None,
    name: str,
    *,
    tax_unit_id: str,
    person_id: str,
    interval: dict[str, str],
    legacy_owner_slot: int = 1,
    _binder: RelationBinder | None = None,
) -> dict[str, Any]:
    """Keep source roles until compilation supplies executable tuple slots."""
    roles = {
        "owner_id": tax_unit_id,
        "owner_kind": "TaxUnit",
        "related_id": person_id,
        "related_kind": "Person",
        "legacy_owner_slot": legacy_owner_slot,
    }
    record = {
        "name": name,
        "tuple": (
            _binder.tuple(name, **roles)
            if _binder is not None
            else relation_tuple(artifact, name, **roles)
        ),
        "interval": interval,
    }
    if artifact is None:
        record["roles"] = roles
    return record


def build_axiom_request(
    *,
    pe_data: dict[str, Any],
    year: int,
    surface: str = "ctc",
    oasdi_wage_base_results: list[dict[str, Any]] | None = None,
    contribution_base: float | None = None,
    artifact: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if surface == "ctc":
        return build_ctc_request(pe_data=pe_data, year=year, artifact=artifact)
    if surface == "standard-deduction":
        return build_standard_deduction_request(pe_data=pe_data, year=year)
    if surface == "capital-gain-definitions":
        return build_capital_gain_definitions_request(pe_data=pe_data, year=year)
    if surface == "tax-before-credits":
        return build_tax_before_credits_request(pe_data=pe_data, year=year)
    if surface == "eitc":
        if contribution_base is None:
            raise ValueError("EITC comparison requires a contribution-and-benefit base")
        return build_eitc_request(
            pe_data=pe_data,
            year=year,
            contribution_base=contribution_base,
            artifact=artifact,
        )
    if surface == "cdcc":
        return build_cdcc_request(pe_data=pe_data, year=year, artifact=artifact)
    if surface == "aotc":
        return build_aotc_request(pe_data=pe_data, year=year, artifact=artifact)
    if surface == "nonrefundable-credits":
        return build_nonrefundable_credits_request(pe_data=pe_data, year=year)
    if surface == "income-tax":
        return build_income_tax_request(pe_data=pe_data, year=year)
    if surface in PAYROLL_SURFACES:
        return build_payroll_request(
            pe_data=pe_data,
            year=year,
            surface=surface,
            oasdi_wage_base_results=oasdi_wage_base_results,
        )
    raise ValueError(f"unsupported tax surface: {surface}")


def build_ctc_request(
    *, pe_data: dict[str, Any], year: int, artifact: dict[str, Any] | None = None
) -> dict[str, Any]:
    relation_binder = RelationBinder(artifact)
    interval = {
        "period_kind": "tax_year",
        "start": f"{year:04d}-01-01",
        "end": f"{year:04d}-12-31",
    }
    inputs: list[dict[str, Any]] = []
    relations: list[dict[str, Any]] = []
    persons_by_tax_unit = group_person_rows_by_tax_unit(pe_data["persons"])

    for _idx, row in pe_data["tax_units"].iterrows():
        tax_unit_id = int(row["tax_unit_id"])
        entity_id = tax_entity_id(tax_unit_id)
        for name, value in project_tax_unit_inputs(row).items():
            inputs.append(
                input_record(
                    f"{CTC_BASE}#input.{name}",
                    entity_id,
                    interval,
                    value,
                    entity="TaxUnit",
                )
            )
        inputs.append(
            input_record(
                f"{CTC_H_BASE}#input.filing_status",
                entity_id,
                interval,
                ctc_h_filing_status_code(str(row["filing_status"])),
                entity="TaxUnit",
            )
        )
        tax_unit_persons = persons_by_tax_unit.get(tax_unit_id, [])
        contexts = project_tax_unit_person_contexts(tax_unit_persons)
        for person_index, (person, context) in enumerate(
            zip(tax_unit_persons, contexts, strict=True)
        ):
            person_id = f"{entity_id}_person_{person_index}"
            relations.append(
                tax_relation_record(
                    artifact,
                    f"{CTC_BASE}#relation.ctc_qualifying_child_of_tax_unit",
                    tax_unit_id=entity_id,
                    person_id=person_id,
                    interval=interval,
                    _binder=relation_binder,
                )
            )
            relations.append(
                tax_relation_record(
                    artifact,
                    f"{CTC_H_BASE}#relation.dependent_of_tax_unit",
                    tax_unit_id=entity_id,
                    person_id=person_id,
                    interval=interval,
                    _binder=relation_binder,
                )
            )
            for name, value in project_ctc_person_inputs(person, context).items():
                inputs.append(
                    input_record(
                        f"{CTC_BASE}#input.{name}",
                        person_id,
                        interval,
                        value,
                        entity="Person",
                    )
                )
            for name, value in project_ctc_h_person_inputs(person, context).items():
                inputs.append(
                    input_record(
                        f"{CTC_H_BASE}#input.{name}",
                        person_id,
                        interval,
                        value,
                        entity="Person",
                    )
                )

    request = {
        "mode": AXIOM_REQUEST_MODE,
        "dataset": {"inputs": inputs, "relations": relations},
        "queries": [
            {
                "entity_id": tax_entity_id(tax_unit_id),
                "period": interval,
                "outputs": [spec["axiom"] for spec in CTC_OUTPUTS.values()],
            }
            for tax_unit_id in pe_data["tax_unit_ids"]
        ],
    }
    return request


def build_cdcc_request(
    *, pe_data: dict[str, Any], year: int, artifact: dict[str, Any] | None = None
) -> dict[str, Any]:
    relation_binder = RelationBinder(artifact)
    interval = {
        "period_kind": "tax_year",
        "start": f"{year:04d}-01-01",
        "end": f"{year:04d}-12-31",
    }
    inputs: list[dict[str, Any]] = []
    relations: list[dict[str, Any]] = []
    persons_by_tax_unit = group_person_rows_by_tax_unit(pe_data["persons"])

    for _idx, row in pe_data["tax_units"].iterrows():
        tax_unit_id = int(row["tax_unit_id"])
        entity_id = tax_entity_id(tax_unit_id)
        tax_unit_persons = persons_by_tax_unit.get(tax_unit_id, [])
        contexts = project_tax_unit_person_contexts(tax_unit_persons)
        for name, value in project_cdcc_tax_unit_inputs(row=row).items():
            inputs.append(
                input_record(
                    f"{CDCC_BASE}#input.{name}",
                    entity_id,
                    interval,
                    value,
                    entity="TaxUnit",
                )
            )

        for person_index, (person, context) in enumerate(
            zip(tax_unit_persons, contexts, strict=True)
        ):
            person_id = f"{entity_id}_person_{person_index}"
            relations.append(
                tax_relation_record(
                    artifact,
                    f"{CDCC_BASE}#relation.qualifying_individual_of_tax_unit",
                    tax_unit_id=entity_id,
                    person_id=person_id,
                    interval=interval,
                    _binder=relation_binder,
                )
            )
            for name, value in project_cdcc_person_inputs(person, context).items():
                inputs.append(
                    input_record(
                        f"{CDCC_BASE}#input.{name}",
                        person_id,
                        interval,
                        value,
                        entity="Person",
                    )
                )

    request = {
        "mode": AXIOM_REQUEST_MODE,
        "dataset": {"inputs": inputs, "relations": relations},
        "queries": [
            {
                "entity_id": tax_entity_id(tax_unit_id),
                "period": interval,
                "outputs": [spec["axiom"] for spec in CDCC_OUTPUTS.values()],
            }
            for tax_unit_id in pe_data["tax_unit_ids"]
        ],
    }
    return request


def build_aotc_request(
    *, pe_data: dict[str, Any], year: int, artifact: dict[str, Any] | None = None
) -> dict[str, Any]:
    relation_binder = RelationBinder(artifact)
    interval = {
        "period_kind": "tax_year",
        "start": f"{year:04d}-01-01",
        "end": f"{year:04d}-12-31",
    }
    inputs: list[dict[str, Any]] = []
    relations: list[dict[str, Any]] = []
    persons_by_tax_unit = group_person_rows_by_tax_unit(pe_data["persons"])

    for _idx, row in pe_data["tax_units"].iterrows():
        tax_unit_id = int(row["tax_unit_id"])
        entity_id = tax_entity_id(tax_unit_id)
        tax_unit_persons = persons_by_tax_unit.get(tax_unit_id, [])
        contexts = project_tax_unit_person_contexts(tax_unit_persons)
        for name, value in project_aotc_tax_unit_inputs(row=row).items():
            inputs.append(
                input_record(
                    f"{AOTC_BASE}#input.{name}",
                    entity_id,
                    interval,
                    value,
                    entity="TaxUnit",
                )
            )

        for person_index, (person, context) in enumerate(
            zip(tax_unit_persons, contexts, strict=True)
        ):
            person_id = f"{entity_id}_person_{person_index}"
            relations.append(
                tax_relation_record(
                    artifact,
                    f"{AOTC_BASE}#relation.education_credit_member_of_tax_unit",
                    tax_unit_id=entity_id,
                    person_id=person_id,
                    interval=interval,
                    _binder=relation_binder,
                )
            )
            for name, value in project_aotc_person_inputs(person, context).items():
                inputs.append(
                    input_record(
                        f"{AOTC_BASE}#input.{name}",
                        person_id,
                        interval,
                        value,
                        entity="Person",
                    )
                )

    request = {
        "mode": AXIOM_REQUEST_MODE,
        "dataset": {"inputs": inputs, "relations": relations},
        "queries": [
            {
                "entity_id": tax_entity_id(tax_unit_id),
                "period": interval,
                "outputs": [spec["axiom"] for spec in AOTC_OUTPUTS.values()],
            }
            for tax_unit_id in pe_data["tax_unit_ids"]
        ],
    }
    return request


def build_nonrefundable_credits_request(
    *, pe_data: dict[str, Any], year: int
) -> dict[str, Any]:
    interval = {
        "period_kind": "tax_year",
        "start": f"{year:04d}-01-01",
        "end": f"{year:04d}-12-31",
    }
    inputs: list[dict[str, Any]] = []

    for _idx, row in pe_data["tax_units"].iterrows():
        tax_unit_id = int(row["tax_unit_id"])
        entity_id = tax_entity_id(tax_unit_id)
        for name, value in project_nonrefundable_credits_inputs(row=row).items():
            inputs.append(
                input_record(
                    f"{NONREFUNDABLE_CREDITS_BASE}#input.{name}",
                    entity_id,
                    interval,
                    value,
                    entity="TaxUnit",
                )
            )

    return {
        "mode": AXIOM_REQUEST_MODE,
        "dataset": {"inputs": inputs, "relations": []},
        "queries": [
            {
                "entity_id": tax_entity_id(tax_unit_id),
                "period": interval,
                "outputs": [
                    spec["axiom"] for spec in NONREFUNDABLE_CREDITS_OUTPUTS.values()
                ],
            }
            for tax_unit_id in pe_data["tax_unit_ids"]
        ],
    }


def build_income_tax_request(*, pe_data: dict[str, Any], year: int) -> dict[str, Any]:
    interval = {
        "period_kind": "tax_year",
        "start": f"{year:04d}-01-01",
        "end": f"{year:04d}-12-31",
    }
    inputs: list[dict[str, Any]] = []

    for _idx, row in pe_data["tax_units"].iterrows():
        tax_unit_id = int(row["tax_unit_id"])
        entity_id = tax_entity_id(tax_unit_id)
        for name, value in project_income_tax_inputs(row=row).items():
            inputs.append(
                input_record(
                    f"{INCOME_TAX_BASE}#input.{name}",
                    entity_id,
                    interval,
                    value,
                    entity="TaxUnit",
                )
            )

    return {
        "mode": AXIOM_REQUEST_MODE,
        "dataset": {"inputs": inputs, "relations": []},
        "queries": [
            {
                "entity_id": tax_entity_id(tax_unit_id),
                "period": interval,
                "outputs": [spec["axiom"] for spec in INCOME_TAX_OUTPUTS.values()],
            }
            for tax_unit_id in pe_data["tax_unit_ids"]
        ],
    }


def build_standard_deduction_request(
    *, pe_data: dict[str, Any], year: int
) -> dict[str, Any]:
    interval = {
        "period_kind": "tax_year",
        "start": f"{year:04d}-01-01",
        "end": f"{year:04d}-12-31",
    }
    inputs: list[dict[str, Any]] = []
    persons_by_tax_unit = group_person_rows_by_tax_unit(pe_data["persons"])
    for _idx, row in pe_data["tax_units"].iterrows():
        tax_unit_id = int(row["tax_unit_id"])
        entity_id = tax_entity_id(tax_unit_id)
        tax_unit_persons = persons_by_tax_unit.get(tax_unit_id, [])
        for name, value in project_standard_deduction_inputs(
            row=row,
            persons=tax_unit_persons,
        ).items():
            inputs.append(
                input_record(
                    f"{STANDARD_DEDUCTION_BASE}#input.{name}",
                    entity_id,
                    interval,
                    value,
                    entity="TaxUnit",
                )
            )

    return {
        "mode": AXIOM_REQUEST_MODE,
        "dataset": {"inputs": inputs, "relations": []},
        "queries": [
            {
                "entity_id": tax_entity_id(tax_unit_id),
                "period": interval,
                "outputs": [
                    spec["axiom"] for spec in STANDARD_DEDUCTION_OUTPUTS.values()
                ],
            }
            for tax_unit_id in pe_data["tax_unit_ids"]
        ],
    }


def build_capital_gain_definitions_request(
    *, pe_data: dict[str, Any], year: int
) -> dict[str, Any]:
    interval = {
        "period_kind": "tax_year",
        "start": f"{year:04d}-01-01",
        "end": f"{year:04d}-12-31",
    }
    inputs: list[dict[str, Any]] = []
    persons_by_tax_unit = group_person_rows_by_tax_unit(pe_data["persons"])
    for _idx, row in pe_data["tax_units"].iterrows():
        tax_unit_id = int(row["tax_unit_id"])
        entity_id = tax_entity_id(tax_unit_id)
        tax_unit_persons = persons_by_tax_unit.get(tax_unit_id, [])
        for name, value in project_capital_gain_definition_inputs(
            row=row,
            persons=tax_unit_persons,
        ).items():
            inputs.append(
                input_record(
                    f"{CAPITAL_GAINS_BASE}#input.{name}",
                    entity_id,
                    interval,
                    value,
                    entity="TaxUnit",
                )
            )

    return {
        "mode": AXIOM_REQUEST_MODE,
        "dataset": {"inputs": inputs, "relations": []},
        "queries": [
            {
                "entity_id": tax_entity_id(tax_unit_id),
                "period": interval,
                "outputs": [
                    spec["axiom"] for spec in CAPITAL_GAINS_DEFINITION_OUTPUTS.values()
                ],
            }
            for tax_unit_id in pe_data["tax_unit_ids"]
        ],
    }


def build_tax_before_credits_request(
    *, pe_data: dict[str, Any], year: int, policyengine_us_version: str | None = None
) -> dict[str, Any]:
    # This request starts from PolicyEngine's taxable income. Before
    # policyengine-us#8839 it excluded line 7a, so there is no distribution
    # in that base to tax at preferential rates. The definitions stand alone.
    if policyengine_us_version is None:
        policyengine_us_version = version("policyengine-us")
    include_distributions = _version_tuple(policyengine_us_version) >= _version_tuple(
        POLICYENGINE_US_DISTRIBUTIONS_IN_TAXABLE_INCOME
    )
    interval = {
        "period_kind": "tax_year",
        "start": f"{year:04d}-01-01",
        "end": f"{year:04d}-12-31",
    }
    inputs: list[dict[str, Any]] = []
    persons_by_tax_unit = group_person_rows_by_tax_unit(pe_data["persons"])
    for _idx, row in pe_data["tax_units"].iterrows():
        tax_unit_id = int(row["tax_unit_id"])
        entity_id = tax_entity_id(tax_unit_id)
        tax_inputs = project_tax_before_credits_inputs(row=row)
        for name, value in tax_inputs.items():
            inputs.append(
                input_record(
                    f"{TAX_BEFORE_CREDITS_BASE}#input.{name}",
                    entity_id,
                    interval,
                    value,
                    entity="TaxUnit",
                )
            )
            inputs.append(
                input_record(
                    f"{CAPITAL_GAINS_BASE}#input.{name}",
                    entity_id,
                    interval,
                    value,
                    entity="TaxUnit",
                )
            )
        tax_unit_persons = persons_by_tax_unit.get(tax_unit_id, [])
        for name, value in project_capital_gain_definition_inputs(
            row=row,
            persons=tax_unit_persons,
            include_distributions=include_distributions,
        ).items():
            inputs.append(
                input_record(
                    f"{CAPITAL_GAINS_BASE}#input.{name}",
                    entity_id,
                    interval,
                    value,
                    entity="TaxUnit",
                )
            )

    return {
        "mode": AXIOM_REQUEST_MODE,
        "dataset": {"inputs": inputs, "relations": []},
        "queries": [
            {
                "entity_id": tax_entity_id(tax_unit_id),
                "period": interval,
                "outputs": [
                    spec["axiom"] for spec in TAX_BEFORE_CREDITS_OUTPUTS.values()
                ],
            }
            for tax_unit_id in pe_data["tax_unit_ids"]
        ],
    }


def build_eitc_request(
    *,
    pe_data: dict[str, Any],
    year: int,
    contribution_base: float,
    artifact: dict[str, Any] | None = None,
) -> dict[str, Any]:
    relation_binder = RelationBinder(artifact)
    interval = {
        "period_kind": "tax_year",
        "start": f"{year:04d}-01-01",
        "end": f"{year:04d}-12-31",
    }
    inputs: list[dict[str, Any]] = []
    relations: list[dict[str, Any]] = []
    persons_by_tax_unit = group_person_rows_by_tax_unit(pe_data["persons"])

    for _idx, row in pe_data["tax_units"].iterrows():
        tax_unit_id = int(row["tax_unit_id"])
        entity_id = tax_entity_id(tax_unit_id)
        tax_unit_persons = persons_by_tax_unit.get(tax_unit_id, [])
        contexts = project_tax_unit_person_contexts(tax_unit_persons)
        for name, value in project_eitc_tax_unit_inputs(
            row=row,
            persons=tax_unit_persons,
        ).items():
            inputs.append(
                input_record(
                    f"{EITC_BASE}#input.{name}",
                    entity_id,
                    interval,
                    value,
                    entity="TaxUnit",
                )
            )
        for name, value in project_section_7703_tax_unit_inputs(row=row).items():
            inputs.append(
                input_record(
                    f"{SECTION_7703_BASE}#input.{name}",
                    entity_id,
                    interval,
                    value,
                    entity="TaxUnit",
                )
            )
        for name, value in project_section_32_c_2_tax_unit_inputs(
            persons=tax_unit_persons,
            contexts=contexts,
            contribution_base=contribution_base,
        ).items():
            inputs.append(
                input_record(
                    f"{SECTION_32_C_2_BASE}#input.{name}",
                    entity_id,
                    interval,
                    value,
                    entity="TaxUnit",
                )
            )
        for name, value in project_section_112_tax_unit_inputs().items():
            inputs.append(
                input_record(
                    f"{SECTION_112_BASE}#input.{name}",
                    entity_id,
                    interval,
                    value,
                    entity="TaxUnit",
                )
            )
        # The generated EITC re-encode grounds earned income in 32(c)(2)'s
        # own net-earnings boundary input (supplied above); the program no
        # longer imports the 1402/164(f)/1401 SECA chain, so those modules
        # have no input slots here.

        for person_index, (person, context) in enumerate(
            zip(tax_unit_persons, contexts, strict=True)
        ):
            person_id = f"{entity_id}_person_{person_index}"
            relations.append(
                tax_relation_record(
                    artifact,
                    f"{EITC_BASE}#relation.qualifying_child_of_tax_unit",
                    tax_unit_id=entity_id,
                    person_id=person_id,
                    interval=interval,
                    _binder=relation_binder,
                )
            )
            for name, value in project_eitc_person_inputs(person, context).items():
                inputs.append(
                    input_record(
                        f"{EITC_BASE}#input.{name}",
                        person_id,
                        interval,
                        value,
                        entity="Person",
                    )
                )
            for name, value in project_section_152_c_person_inputs(
                person,
                context,
            ).items():
                inputs.append(
                    input_record(
                        f"{SECTION_152_C_BASE}#input.{name}",
                        person_id,
                        interval,
                        value,
                        entity="Person",
                    )
                )

    request = {
        "mode": AXIOM_REQUEST_MODE,
        "dataset": {"inputs": inputs, "relations": relations},
        "queries": [
            {
                "entity_id": tax_entity_id(tax_unit_id),
                "period": interval,
                "outputs": [spec["axiom"] for spec in EITC_OUTPUTS.values()],
            }
            for tax_unit_id in pe_data["tax_unit_ids"]
        ],
    }
    return request


def build_payroll_request(
    *,
    pe_data: dict[str, Any],
    year: int,
    surface: str,
    oasdi_wage_base_results: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    config = PAYROLL_SURFACES[surface]
    base = str(config["base"])
    wage_input = str(config["wage_input"])
    oasdi_taxable_wages = (
        taxable_oasdi_wages_by_person_id(
            pe_data=pe_data,
            oasdi_wage_base_results=oasdi_wage_base_results,
        )
        if wage_input == AXIOM_3121_TAXABLE_OASDI_WAGES
        else None
    )
    interval = {
        "period_kind": "tax_year",
        "start": f"{year:04d}-01-01",
        "end": f"{year:04d}-12-31",
    }
    inputs: list[dict[str, Any]] = []
    for _idx, person in pe_data["persons"].iterrows():
        person_id = int(person["person_id"])
        wages = (
            oasdi_taxable_wages[person_id]
            if oasdi_taxable_wages is not None
            else (
                project_fica_wages(person)
                if wage_input == "payroll_tax_gross_wages"
                else money(person[wage_input])
            )
        )
        inputs.append(
            input_record(
                f"{base}#input.wages",
                person_entity_id(person_id),
                interval,
                wages,
                entity="Person",
            )
        )

    return {
        "mode": AXIOM_REQUEST_MODE,
        "dataset": {"inputs": inputs, "relations": []},
        "queries": [
            {
                "entity_id": person_entity_id(person_id),
                "period": interval,
                "outputs": [spec["axiom"] for spec in config["outputs"].values()],
            }
            for person_id in pe_data["person_ids"]
        ],
    }


def build_contribution_and_benefit_base_request(
    *,
    year: int,
    output: str | None = None,
) -> dict[str, Any]:
    interval = {
        "period_kind": "tax_year",
        "start": f"{year:04d}-01-01",
        "end": f"{year:04d}-12-31",
    }
    requested_output = output or contribution_and_benefit_base_output(year)
    return {
        "mode": AXIOM_REQUEST_MODE,
        "dataset": {"inputs": [], "relations": []},
        "queries": [
            {
                "entity_id": f"tax_year_{year}",
                "period": interval,
                "outputs": [requested_output],
            }
        ],
    }


def contribution_and_benefit_base_from_results(
    results: list[dict[str, Any]],
    *,
    year: int,
    output: str | None = None,
) -> float:
    output = output or contribution_and_benefit_base_output(year)
    if len(results) != 1:
        raise ValueError(
            "Expected exactly one contribution-and-benefit-base output result; "
            f"got {len(results)}."
        )
    outputs = results[0].get("outputs") or {}
    contribution_base = output_number(outputs.get(output))
    if math.isnan(contribution_base):
        raise ValueError(
            f"Axiom contribution-and-benefit-base output missing: {output}."
        )
    return contribution_base


def contribution_and_benefit_base_from_rulespec_test(
    rulespec_root: Path,
    *,
    year: int,
    output: str | None = None,
) -> float | None:
    test_path = resolve_rulespec_program_path(
        rulespec_root,
        contribution_and_benefit_base_program_path(year).with_suffix(".test.yaml"),
    )
    if not test_path.exists():
        return None
    try:
        cases = yaml.safe_load(test_path.read_text()) or []
    except (OSError, yaml.YAMLError):
        return None
    if not isinstance(cases, list):
        return None

    outputs = (
        (output,)
        if output is not None
        else contribution_and_benefit_base_output_candidates(year)
    )
    for case in cases:
        if not isinstance(case, dict):
            continue
        case_outputs = case.get("output")
        if not isinstance(case_outputs, dict):
            continue
        for candidate_output in outputs:
            if candidate_output not in case_outputs:
                continue
            return yaml_number(case_outputs[candidate_output])
    return None


def yaml_number(value: Any) -> float:
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        normalized = value.strip().replace(",", "").replace("$", "")
        if normalized:
            return float(normalized)
    return math.nan


def build_oasdi_wage_base_request(
    *,
    pe_data: dict[str, Any],
    year: int,
    contribution_base: float,
) -> dict[str, Any]:
    interval = {
        "period_kind": "tax_year",
        "start": f"{year:04d}-01-01",
        "end": f"{year:04d}-12-31",
    }
    inputs: list[dict[str, Any]] = []
    for _idx, person in pe_data["persons"].iterrows():
        entity_id = person_entity_id(int(person["person_id"]))
        for name, value in project_oasdi_wage_base_inputs(
            person,
            contribution_base=contribution_base,
        ).items():
            inputs.append(
                input_record(
                    f"{OASDI_WAGE_BASE_BASE}#input.{name}",
                    entity_id,
                    interval,
                    value,
                    entity="Person",
                )
            )

    return {
        "mode": AXIOM_REQUEST_MODE,
        "dataset": {"inputs": inputs, "relations": []},
        "queries": [
            {
                "entity_id": person_entity_id(person_id),
                "period": interval,
                "outputs": [OASDI_WAGE_BASE_EXCLUSION_OUTPUT],
            }
            for person_id in pe_data["person_ids"]
        ],
    }


def project_oasdi_wage_base_inputs(
    person: Any,
    *,
    contribution_base: float,
) -> dict[str, Any]:
    return {
        (
            "successor_employer_acquired_substantially_all_trade_or_business_property_"
            "from_predecessor_during_calendar_year"
        ): False,
        (
            "successor_employer_acquired_substantially_all_property_used_in_separate_"
            "unit_of_predecessor_trade_or_business_during_calendar_year"
        ): False,
        "individual_employed_by_successor_immediately_after_acquisition": False,
        "individual_employed_by_predecessor_immediately_before_acquisition": False,
        (
            "predecessor_remuneration_other_than_succeeding_paragraphs_paid_or_"
            "considered_paid_to_individual_before_acquisition_during_calendar_year"
        ): 0,
        (
            "remuneration_other_than_succeeding_paragraphs_paid_to_individual_by_"
            "employer_during_calendar_year_before_payment"
        ): 0,
        "contribution_and_benefit_base_under_section_230_of_social_security_act": (
            contribution_base
        ),
        "remuneration_paid_to_individual_by_employer_with_respect_to_employment": (
            project_fica_wages(person)
        ),
    }


def taxable_oasdi_wages_by_person_id(
    *,
    pe_data: dict[str, Any],
    oasdi_wage_base_results: list[dict[str, Any]] | None,
) -> dict[int, float]:
    if oasdi_wage_base_results is None:
        raise ValueError("OASDI payroll surfaces require Axiom 3121 wage-base results.")
    person_ids = [int(person_id) for person_id in pe_data["person_ids"]]
    if len(oasdi_wage_base_results) != len(person_ids):
        raise ValueError(
            "Axiom 3121 wage-base result count does not match selected persons."
        )

    values: dict[int, float] = {}
    persons = pe_data["persons"].reset_index(drop=True)
    for index, person_id in enumerate(person_ids):
        outputs = oasdi_wage_base_results[index].get("outputs") or {}
        exclusion = output_number(outputs.get(OASDI_WAGE_BASE_EXCLUSION_OUTPUT))
        if math.isnan(exclusion):
            raise ValueError(
                f"Axiom 3121 wage-base output missing for {person_entity_id(person_id)}."
            )
        gross_wages = project_fica_wages(persons.iloc[index])
        values[person_id] = max(0.0, gross_wages - exclusion)
    return values


def project_fica_wages(person: Any) -> float:
    """Project IRC 3121(a) FICA wages from Microcosm leaf inputs.

    PolicyEngine's payroll tax gross wages are the output being tested here, so
    use them only as a compatibility fallback for hand-built unit fixtures.
    Microcosm rows should supply gross employment income plus Section 125
    deduction leaves.
    Traditional 401(k) and 403(b) deferrals reduce income-tax wages, but not
    FICA wages.
    """
    gross_wages_source, gross_wages = first_available_money_with_source(
        person,
        FICA_EMPLOYMENT_INCOME_COLUMNS,
    )
    if gross_wages_source == "payroll_tax_gross_wages":
        return gross_wages

    fica_pre_tax_contributions = sum(
        money(row_value(person, column, 0))
        for column in FICA_PRE_TAX_CONTRIBUTION_COLUMNS
    )
    return max(0.0, gross_wages - fica_pre_tax_contributions)


def payroll_surface_uses_axiom_3121(surface: str) -> bool:
    config = PAYROLL_SURFACES.get(surface)
    return (
        isinstance(config, dict)
        and config.get("wage_input") == AXIOM_3121_TAXABLE_OASDI_WAGES
    )


def project_tax_unit_inputs(row: Any) -> dict[str, Any]:
    filing_status = str(row["filing_status"])
    return {
        "adjusted_gross_income": money(row["adjusted_gross_income"]),
        "ctc_foreign_earned_income_exclusion_adjustment": 0,
        "ctc_possession_income_exclusion_adjustment": 0,
        "ctc_puerto_rico_income_exclusion_adjustment": 0,
        "ctc_phaseout_joint_threshold_applies": (
            uses_joint_ctc_phaseout_threshold(filing_status)
        ),
        "ctc_phaseout_separate_threshold_applies": (
            filing_status_code(filing_status) == 2
        ),
        "ctc_subsection_h_special_rules_apply": True,
        "taxpayer_identification_number_issued_after_return_due_date": False,
        "taxable_year_months": 12,
        "taxable_year_closed_by_reason_of_taxpayer_death": False,
        "ctc_fraud_disallowance_period_applies": False,
        "ctc_reckless_or_intentional_disregard_disallowance_period_applies": False,
        "prior_deficiency_denial_without_required_eligibility_information": False,
        "ctc_advance_payments_received": 0,
    }


def project_standard_deduction_inputs(row: Any, persons: list[Any]) -> dict[str, Any]:
    return {
        "filing_status": filing_status_code(str(row["filing_status"])),
        "may_be_claimed_as_dependent_by_another_taxpayer": False,
        "earned_income": 0,
        "additional_standard_deduction_entitlement_count_under_subsection_f": (
            additional_standard_deduction_entitlement_count(persons)
        ),
    }


def project_capital_gain_definition_inputs(
    row: Any, persons: list[Any], *, include_distributions: bool = True
) -> dict[str, Any]:
    # Schedule D line 13 joins the long-term amounts before netting.
    long_term_capital_gains = person_money_sum(persons, LONG_TERM_CAPITAL_GAINS_COLUMNS)
    if include_distributions:
        long_term_capital_gains += person_money_sum(persons, "non_sch_d_capital_gains")
    short_term_capital_gains = person_money_sum(persons, "short_term_capital_gains")
    qualified_dividend_income = person_money_sum(
        persons,
        "qualified_dividend_income",
    )
    investment_income_election = person_money_sum(
        persons,
        "investment_income_elected_form_4952",
    )
    capital_gains_28_percent_rate_gain = person_money_sum(
        persons,
        "long_term_capital_gains_on_collectibles",
    ) + person_money_sum(
        persons,
        "long_term_capital_gains_on_small_business_stock",
    )
    return {
        "long_term_capital_gains": long_term_capital_gains,
        "short_term_capital_gains": short_term_capital_gains,
        "qualified_dividend_income": qualified_dividend_income,
        "net_capital_gain_taken_into_account_as_investment_income_under_section_163_d_4_B_iii": (
            investment_income_election
        ),
        "unrecaptured_section_1250_gain": money(
            row.get("unrecaptured_section_1250_gain", 0)
        ),
        "capital_gains_28_percent_rate_gain": capital_gains_28_percent_rate_gain,
    }


def project_tax_before_credits_inputs(*, row: Any) -> dict[str, Any]:
    return {
        "filing_status": filing_status_code(str(row["filing_status"])),
        "taxable_income": money(row["taxable_income"]),
    }


def project_cdcc_tax_unit_inputs(*, row: Any) -> dict[str, Any]:
    filing_status_numeric = filing_status_code(str(row["filing_status"]))
    cdcc_earned_income_cap = money(row["min_head_spouse_earned"])
    employment_related_expenses = money(row["tax_unit_childcare_expenses"])
    return {
        "cdcc_temporary_expansion_applies": False,
        "adjusted_gross_income": money(row["adjusted_gross_income"]),
        "filing_status": filing_status_numeric,
        "dependent_care_assistance_excludable_under_section_129": 0,
        "married_at_close_of_taxable_year": filing_status_numeric in {1, 2},
        "legally_separated_under_decree": False,
        "maintains_household_principal_abode_of_qualifying_individual_more_than_half_year": False,
        "furnishes_over_half_cost_of_household": False,
        "spouse_not_member_of_household_during_last_six_months": False,
        "taxpayer_earned_income_for_cdcc": cdcc_earned_income_cap,
        "spouse_earned_income_for_cdcc": cdcc_earned_income_cap,
        "employment_related_expense_requirements_satisfied": (
            employment_related_expenses > 0 and cdcc_earned_income_cap > 0
        ),
        "employment_related_expenses_paid": employment_related_expenses,
        "service_provider_identifying_information_requirement_satisfied": True,
        "qualifying_individual_tin_included_on_return": True,
        "paid_to_disallowed_related_individual": False,
        "possession_credit_or_payment_bars_united_states_credit": False,
        "taxpayer_or_spouse_has_us_principal_abode_more_than_half_year": True,
        "tax_imposed_by_chapter_before_cdcc": money(row["cdcc_credit_limit"]),
    }


def project_cdcc_person_inputs(
    person: Any,
    context: PersonProjectionContext,
) -> dict[str, Any]:
    return {
        "is_cdcc_child_dependent": context.is_tax_unit_dependent,
        "age": money(person["age"]),
        "abode_relationship_violates_local_law": False,
        "noncustodial_parent_exception_applies": False,
        "is_cdcc_dependent_disregarding_listed_subsections": (
            context.is_tax_unit_dependent
        ),
        "physically_or_mentally_incapable_of_self_care": bool_value(
            person.get("is_incapable_of_self_care", False)
        ),
        "same_principal_place_of_abode_more_than_half_year": (
            context.is_tax_unit_dependent
        ),
        "is_spouse_of_taxpayer": context.is_spouse,
    }


def project_aotc_tax_unit_inputs(*, row: Any) -> dict[str, Any]:
    return {
        "filing_status": filing_status_code(str(row["filing_status"])),
        "modified_adjusted_gross_income": money(row["adjusted_gross_income"]),
        "is_nonresident_alien": False,
        "section_6013_resident_alien_election": False,
        "taxpayer_is_section_1_g_child": False,
        "income_tax_before_credits": money(row["income_tax_before_credits"]),
        "foreign_tax_credit": money(row.get("foreign_tax_credit", 0)),
        "cdcc": money(row.get("cdcc", 0)),
    }


def project_aotc_person_inputs(
    person: Any,
    context: PersonProjectionContext,
) -> dict[str, Any]:
    # PolicyEngine treats qualified_tuition_expenses as the amount eligible for
    # the education-credit schedule. It does not expose a separate gross-tuition
    # value that should be reduced again by educational assistance.
    return {
        "qualified_tuition_and_related_expenses": money(
            person.get("qualified_tuition_expenses", 0)
        ),
        "excludable_educational_assistance": 0.0,
        "is_taxpayer": context.is_head,
        "is_spouse": context.is_spouse,
        "is_tax_unit_dependent": context.is_tax_unit_dependent,
        "meets_higher_education_act_student_requirements": (
            bool_value(
                person.get(
                    "is_pursuing_credential_for_american_opportunity_credit",
                    False,
                )
            )
            and bool_value(
                person.get(
                    "attends_eligible_educational_institution_for_american_opportunity_credit",
                    False,
                )
            )
        ),
        "at_least_half_time_student": bool_value(
            person.get(
                "is_enrolled_at_least_half_time_for_american_opportunity_credit", False
            )
        ),
        "aotc_prior_year_election_count": int(
            money(person.get("american_opportunity_credit_claimed_prior_years", 0))
        ),
        "completed_first_four_years_postsecondary_before_year": bool_value(
            person.get(
                "has_completed_first_four_years_of_postsecondary_education", False
            )
        ),
        "has_felony_drug_conviction": False,
        "aotc_election_in_effect": True,
        "education_credit_identification_requirements_met": context.has_valid_child_ssn,
        "institution_employer_identification_number_included": bool_value(
            person.get("has_american_opportunity_credit_institution_ein", False)
        ),
        "payee_statement_received": bool_value(
            person.get("has_american_opportunity_credit_1098_t_or_exception", False)
        ),
        "aotc_disallowance_period_applies": False,
        "education_credit_election_in_effect": False,
    }


def project_nonrefundable_credits_inputs(*, row: Any) -> dict[str, Any]:
    return {
        "foreign_tax_credit": money(row.get("foreign_tax_credit", 0)),
        "cdcc": money(row.get("cdcc", 0)),
        "non_refundable_american_opportunity_credit": money(
            row.get("non_refundable_american_opportunity_credit", 0)
        ),
        "lifetime_learning_credit": money(row.get("lifetime_learning_credit", 0)),
        "savers_credit": money(row.get("savers_credit", 0)),
        "residential_clean_energy_credit": money(
            row.get("residential_clean_energy_credit", 0)
        ),
        "energy_efficient_home_improvement_credit": money(
            row.get("energy_efficient_home_improvement_credit", 0)
        ),
        "elderly_disabled_credit": money(row.get("elderly_disabled_credit", 0)),
        "new_clean_vehicle_credit": money(row.get("new_clean_vehicle_credit", 0)),
        "used_clean_vehicle_credit": money(row.get("used_clean_vehicle_credit", 0)),
        "non_refundable_ctc": money(row.get("non_refundable_ctc", 0)),
        "income_tax_before_credits": money(row.get("income_tax_before_credits", 0)),
    }


def project_income_tax_inputs(*, row: Any) -> dict[str, Any]:
    tax_before_refundable_credits = money(
        row.get("income_tax_before_refundable_credits", 0)
    )
    return {
        "credits_allowable_under_subpart_c_excluding_section_33_for_overpayment": (
            money(row.get("income_tax_refundable_credits", 0))
        ),
        "nonresident_withholding_credit_treated_as_refundable_amount": 0.0,
        "tax_imposed_by_subtitle_a_reduced_by_subparts_a_b_d_and_g_credits": (
            tax_before_refundable_credits
        ),
        "amount_paid_as_tax": 0.0,
        "no_tax_liability_in_respect_of_amount_paid": (
            tax_before_refundable_credits == 0
        ),
    }


def project_eitc_tax_unit_inputs(row: Any, persons: list[Any]) -> dict[str, Any]:
    filing_status = str(row["filing_status"])
    filing_status_numeric = filing_status_code(filing_status)
    filer_meets_id_requirements = filer_meets_eitc_identification_requirements(
        persons,
    )
    filers = tax_unit_filers(persons)
    return {
        "filing_status": filing_status_numeric,
        "adjusted_gross_income": money(row["adjusted_gross_income"]),
        "eitc_relevant_investment_income": project_eitc_relevant_investment_income(
            row=row,
            persons=filers,
        ),
        "childless_taxpayer_principal_place_of_abode_in_united_states_more_than_half_year": True,
        # 26 USC 32(c)(1)(A)(ii)(II) tests "such individual (or, if the
        # individual is married, either the individual or the individual's
        # spouse)", so only the head and spouse count; a dependent's age
        # never does.
        "childless_taxpayer_or_spouse_age_eligible_for_eitc": any(
            25 <= money(person["age"]) < 65 for person in filers
        ),
        "taxpayer_is_dependent_for_section_151_to_another_taxpayer": False,
        "taxpayer_is_qualifying_child_of_another_taxpayer": False,
        "taxpayer_claims_section_911_benefits": False,
        "taxpayer_is_nonresident_alien_for_any_portion_of_year": False,
        "taxpayer_treated_as_resident_by_section_6013_g_or_h_election": False,
        "satisfies_eitc_separated_spouse_rules": (
            filing_status_numeric == 2
            and any(bool_value(person.get("is_separated", False)) for person in persons)
        ),
        "taxable_year_is_full_12_months": True,
        "taxable_year_closed_by_reason_of_taxpayer_death": False,
        "eitc_disallowance_period_applies": False,
        "prior_deficiency_denial_without_required_eligibility_information": False,
        "taxpayer_includes_required_social_security_number_on_return": (
            filer_meets_id_requirements
        ),
        "spouse_includes_required_social_security_number_on_return": (
            filer_meets_id_requirements
        ),
    }


def project_section_7703_tax_unit_inputs(*, row: Any) -> dict[str, Any]:
    filing_status_numeric = filing_status_code(str(row["filing_status"]))
    return {
        "spouse_dies_during_taxable_year": False,
        "taxpayer_married_at_time_of_spouse_death": False,
        "taxpayer_married_at_close_of_taxable_year": filing_status_numeric in {1, 2},
        "legally_separated_under_decree_of_divorce_or_separate_maintenance": False,
        "taxpayer_files_separate_return": filing_status_numeric == 2,
        "taxpayer_maintains_household_as_home": False,
        "taxpayer_household_cost_fraction_furnished": 0,
        "spouse_not_member_of_household_final_month_count": 0,
    }


def project_section_32_c_2_tax_unit_inputs(
    *,
    persons: list[Any],
    contexts: list[PersonProjectionContext],
    contribution_base: float,
) -> dict[str, Any]:
    # 26 USC 32(c)(2)(A)(ii): "the taxpayer's net earnings from self-employment
    # ... determined with regard to the deduction allowed to the taxpayer by
    # section 164(f)". Nothing there floors a loss, so it is netted against the
    # other filer's amount and wages; it carries no SE tax. The deduction is
    # taken per filer, on the tax section 1402(b) lets section 1401 impose. The
    # Case projection computes this input with the same function (#622, #640).
    net_earnings_after_deduction = sum(
        self_employment_income_after_section_164_f(
            money(person.get("self_employment_income_before_lsr", 0))
            + money(person.get("sstb_self_employment_income_before_lsr", 0))
            + money(person.get("farm_operations_income", 0))
            + money(person.get("partnership_se_income", 0)),
            project_fica_wages(person),
            contribution_base=contribution_base,
        )
        for person, context in zip(persons, contexts, strict=True)
        if context.is_head or context.is_spouse
    )
    return {
        "employee_compensation_includible_in_gross_income": sum(
            money(person.get("employment_income_before_lsr", 0))
            for person, context in zip(persons, contexts, strict=True)
            if context.is_head or context.is_spouse
        ),
        "net_earnings_from_self_employment_after_self_employment_tax_deduction": (
            net_earnings_after_deduction
        ),
        "pension_or_annuity_amount": 0,
        "nonresident_alien_income_not_connected_with_united_states_business": 0,
        "penal_institution_service_compensation": 0,
        "subsidized_state_work_activity_service_compensation": 0,
        "taxpayer_elects_to_treat_section_112_excluded_amounts_as_earned_income": False,
    }


def project_section_112_tax_unit_inputs() -> dict[str, Any]:
    return {
        "member_below_grade_of_commissioned_officer_in_armed_forces": False,
        "served_in_combat_zone_during_month": False,
        "hospitalized_resulting_from_combat_zone_wounds_disease_or_injury": False,
        "months_beginning_after_combatant_activities_termination": 0,
        "vietnam_combat_zone_hospitalization_month_after_january_1978": False,
        "active_service_compensation_as_enlisted_member_excluding_pensions_and_retirement_pay": 0,
        "commissioned_officer_in_armed_forces_excluding_commissioned_warrant_officer": False,
        "active_service_compensation_as_commissioned_officer_excluding_pensions_and_retirement_pay": 0,
        "maximum_enlisted_amount_for_commissioned_officer_months": 0,
        "armed_forces_member_in_missing_status_during_vietnam_conflict_as_result_of_conflict": False,
        "officially_absent_from_post_of_duty_without_authority": False,
        "armed_forces_missing_status_active_service_compensation": 0,
        "civilian_employee_in_missing_status_during_vietnam_conflict_as_result_of_conflict": False,
        "civilian_employee_missing_status_active_service_compensation": 0,
    }


def project_section_1402_a_tax_unit_inputs(
    *,
    persons: list[Any],
    contexts: list[PersonProjectionContext],
) -> dict[str, Any]:
    self_employment_income = sum(
        money(person.get("self_employment_income_before_lsr", 0))
        + money(person.get("sstb_self_employment_income_before_lsr", 0))
        + money(person.get("farm_operations_income", 0))
        for person, context in zip(persons, contexts, strict=True)
        if context.is_head or context.is_spouse
    )
    partnership_self_employment_income = sum(
        money(person.get("partnership_se_income", 0))
        for person, context in zip(persons, contexts, strict=True)
        if context.is_head or context.is_spouse
    )
    # The 1402(a) NESE chain is deferred upstream (rules: []) since the
    # generated SECA re-encode; 1402(b) now takes net earnings from
    # self-employment as a boundary input, net of the 1402(a)(12)
    # deduction (one-half of the combined 1401(a)+(b)(1) rates).
    raw = max(0.0, self_employment_income + partnership_self_employment_income)
    nese = raw * (1 - 0.5 * (0.124 + 0.029))  # 1402(a)(12): NESE proper
    return {
        "net_earnings_from_self_employment": nese,
        "net_earnings_from_self_employment_for_paragraph_2_threshold_test": nese,
    }


def project_section_164_f_tax_unit_inputs() -> dict[str, Any]:
    return {"taxpayer_is_individual": True}


def project_section_1402_b_tax_unit_inputs(
    *,
    persons: list[Any],
    contexts: list[PersonProjectionContext],
    contribution_base: float,
) -> dict[str, Any]:
    wages_paid = sum(
        project_fica_wages(person)
        for person, context in zip(persons, contexts, strict=True)
        if context.is_head or context.is_spouse
    )
    return {
        "individual_is_nonresident_alien": False,
        "agreement_under_social_security_act_section_233_provides_for_individual": False,
        "individual_is_not_united_states_citizen_and_resident_of_puerto_rico_virgin_islands_guam_or_american_samoa": False,
        "contribution_and_benefit_base_effective_for_calendar_year_in_which_taxable_year_begins": (
            contribution_base
        ),
        "wages_paid_to_individual_during_taxable_year_for_section_1401_a": money(
            wages_paid
        ),
    }


def project_section_1401_tax_unit_inputs(
    *,
    row: Any,
    persons: list[Any],
    contexts: list[PersonProjectionContext],
) -> dict[str, Any]:
    return {
        "international_social_security_agreement_under_section_233_in_effect": False,
        "filing_status": filing_status_code(str(row["filing_status"])),
        "wages_taken_into_account_for_additional_medicare_tax": 0,
    }


def project_eitc_relevant_investment_income(row: Any, persons: list[Any]) -> float:
    """26 USC 32(i)(2) disqualified income, basketed as in Pub. 596 Worksheet 1.

    ``persons`` must be the filers (head and spouse): Worksheet 1 lines 1-3
    read the filer's own Form 1040, and a dependent's interest and dividends
    enter only through Form 8814, which this surface does not model.
    ``project_eitc_tax_unit_inputs`` passes ``tax_unit_filers(persons)``.

    Each basket is netted across the filers, and the capital and passive
    baskets are floored at zero before the baskets are added, so a loss in
    one basket never offsets income in another:

    - interest and dividends (lines 1-3): taxable interest, tax-exempt
      interest, and ordinary dividends (qualified plus non-qualified);
    - capital gain net income (lines 5-7): max(0, net short- and long-term
      gains plus capital gain distributions reported without Schedule D);
    - passive activities (lines 11-13): max(0, rental income plus passive
      partnership/S-corp income plus farm rental income).

    ``rental_income`` does not separate royalties (lines 8-10) from rental
    real estate, so it is treated as passive rental income, as
    PolicyEngine-US does after PolicyEngine/policyengine-us#9572. Only the
    passive subset of partnership/S-corp income belongs in lines 11-13, so
    the undifferentiated ``partnership_income`` column is not read;
    ``passive_partnership_s_corp_income`` counts only when the row carries
    it (the pinned Microcosm artifact and PolicyEngine-US 1.764.6 do not).
    Form 4797 amounts (lines 6 and 11-12) and estate/trust passive income
    (Schedule E line 34) have no source column and are not modeled.
    """
    interest_and_dividends = sum(
        person_money_sum(persons, column)
        for column in EITC_INTEREST_AND_DIVIDEND_COLUMNS
    )
    capital_gain_net_income = (
        person_money_sum(persons, LONG_TERM_CAPITAL_GAINS_COLUMNS)
        + person_money_sum(persons, "short_term_capital_gains")
        + person_money_sum(persons, "non_sch_d_capital_gains")
    )
    passive_activity_income = sum(
        person_money_sum(persons, column) for column in EITC_PASSIVE_INCOME_COLUMNS
    )
    return (
        interest_and_dividends
        + max(0.0, capital_gain_net_income)
        + max(0.0, passive_activity_income)
    )


def project_eitc_person_inputs(
    person: Any,
    context: PersonProjectionContext,
) -> dict[str, Any]:
    return {
        "qualifying_child_principal_place_of_abode_is_in_united_states": True,
        "qualifying_child_name_age_and_tin_included_on_return": (
            context.has_valid_child_ssn
        ),
        "qualifying_child_marital_status_requires_section_151_entitlement": False,
        "taxpayer_entitled_to_section_151_deduction_for_child_or_would_be_but_for_section_152_e": (
            context.is_tax_unit_dependent
        ),
    }


def project_section_152_c_person_inputs(
    person: Any,
    context: PersonProjectionContext,
) -> dict[str, Any]:
    return {
        "individual_is_child_of_taxpayer_or_descendant_of_such_child": (
            context.is_tax_unit_dependent
        ),
        "individual_is_sibling_stepsibling_or_descendant_of_such_relative": False,
        "individual_principal_place_of_abode_with_taxpayer_fraction": (
            1.0 if context.is_tax_unit_dependent else 0.0
        ),
        "individual_is_permanently_and_totally_disabled": bool_value(
            person.get("is_permanently_and_totally_disabled", False)
        ),
        "individual_is_younger_than_taxpayer": context.individual_is_younger_than_taxpayer,
        "individual_age_at_close_of_calendar_year": money(person["age"]),
        "individual_is_student": bool_value(
            person.get("is_full_time_college_student", False)
        ),
        "individual_own_support_fraction_provided_by_individual": 0,
        "filing_status": 0,
        "return_filed_only_for_claim_of_refund": False,
        "individual_may_be_claimed_as_qualifying_child_by_two_or_more_taxpayers": False,
        "parents_of_individual_may_claim_individual_but_no_parent_claims": False,
        "taxpayer_is_parent_of_individual": context.is_tax_unit_dependent,
        "taxpayer_adjusted_gross_income_higher_than_highest_parent_adjusted_gross_income": False,
        "parents_filing_status": 1,
        "child_resided_with_taxpayer_parent_for_longest_period": False,
        "child_resided_with_both_parents_same_amount_of_time_and_taxpayer_parent_has_highest_adjusted_gross_income": False,
        "no_parent_of_individual_is_a_claiming_taxpayer": False,
        "taxpayer_has_highest_adjusted_gross_income_among_claiming_taxpayers": False,
    }


def additional_standard_deduction_entitlement_count(persons: list[Any]) -> int:
    head_index, spouse_index = tax_unit_head_spouse_indices(persons)
    count = 0
    for index in {head_index, spouse_index}:
        if index is None:
            continue
        person = persons[index]
        if money(person["age"]) >= 65:
            count += 1
        if bool_value(person.get("is_blind", False)):
            count += 1
    return count


def individual_is_unmarried_and_not_surviving_spouse(value: str) -> bool:
    return value.strip().upper() in {"SINGLE", "HEAD_OF_HOUSEHOLD"}


def project_ctc_person_inputs(
    person: Any, context: PersonProjectionContext | None = None
) -> dict[str, Any]:
    context = context or project_tax_unit_person_contexts([person])[0]
    age = money(person["age"])
    return {
        "age": age,
        "ctc_child_satisfies_dependency_rules": (
            context.qualifying_child_under_section_152_c
        ),
        "ctc_child_deduction_allowed": context.is_tax_unit_dependent,
        "certain_noncitizen_exception_applies": False,
        "ctc_child_missing_identification": bool(
            context.qualifying_child_described_in_subsection_c
            and not context.has_valid_child_ssn
        ),
        "qualifying_child_name_included_on_return": context.has_valid_child_ssn,
        "qualifying_child_tin_included_on_return": context.has_valid_child_ssn,
        "qualifying_child_tin_issued_on_or_before_return_due_date": (
            context.has_valid_child_ssn
        ),
    }


def project_ctc_h_person_inputs(
    person: Any, context: PersonProjectionContext | None = None
) -> dict[str, Any]:
    context = context or project_tax_unit_person_contexts([person])[0]
    return {
        "ctc_person_satisfies_dependency_rules": context.is_tax_unit_dependent,
        "ctc_child_satisfies_subsection_c": (
            context.qualifying_child_described_in_subsection_c
        ),
        "noncitizen_exception_to_other_dependent_credit_under_subsection_h": False,
        "taxpayer_or_spouse_ssn_included_on_return": (
            context.filer_has_valid_child_ctc_ssn
        ),
        "qualifying_child_ssn_included_on_return": context.has_valid_child_ssn,
        "taxpayer_or_spouse_ssn_is_valid_for_subsection_h": (
            context.filer_has_valid_child_ctc_ssn
        ),
        "qualifying_child_ssn_is_valid_for_subsection_h": context.has_valid_child_ssn,
    }


def project_tax_unit_person_contexts(
    persons: list[Any],
) -> list[PersonProjectionContext]:
    head_index, spouse_index = tax_unit_head_spouse_indices(persons)
    # The module takes one Boolean. On a joint return either filer can
    # satisfy the comparison, regardless of which one is named first.
    filer_ages = [
        money(persons[i]["age"]) for i in (head_index, spouse_index) if i is not None
    ]
    filer_has_valid_child_ctc_ssn = any(
        index in {head_index, spouse_index}
        and valid_child_ssn_type(str(person.get("ssn_card_type", "")))
        for index, person in enumerate(persons)
    )
    contexts: list[PersonProjectionContext] = []
    for index, person in enumerate(persons):
        age = money(person["age"])
        is_head = index == head_index
        is_spouse = index == spouse_index
        is_tax_unit_dependent = not is_head and not is_spouse
        younger = any(age < filer_age for filer_age in filer_ages)
        # 152(c)(3)(B) waives the whole of (A), including "younger than".
        student = bool_value(person.get("is_full_time_college_student", False))
        qualifying_child_under_section_152_c = is_tax_unit_dependent and (
            bool_value(person.get("is_permanently_and_totally_disabled", False))
            or (younger and (age < 19 or (student and age < 24)))
        )
        ctc_qualifying_child = (
            qualifying_child_under_section_152_c
            and age < 17
            and not bool_value(
                person.get("certain_noncitizen_exception_applies", False)
            )
        )
        contexts.append(
            PersonProjectionContext(
                is_head=is_head,
                is_spouse=is_spouse,
                is_tax_unit_dependent=is_tax_unit_dependent,
                individual_is_younger_than_taxpayer=younger,
                qualifying_child_under_section_152_c=(
                    qualifying_child_under_section_152_c
                ),
                qualifying_child_described_in_subsection_c=ctc_qualifying_child,
                has_valid_child_ssn=valid_child_ssn_type(
                    str(person.get("ssn_card_type", ""))
                ),
                filer_has_valid_child_ctc_ssn=filer_has_valid_child_ctc_ssn,
            )
        )
    return contexts


def source_tax_unit_role(person: Any) -> str:
    """The Microcosm constructor's ``tax_unit_role_input``; unsupplied is ``""``."""
    return normalize_role(row_value(person, "tax_unit_role_input", ""))


def tax_unit_head_spouse_indices(persons: list[Any]) -> tuple[int | None, int | None]:
    """The head's and spouse's positions in ``persons``, by one rule.

    1. PolicyEngine's role flags (``is_tax_unit_head`` / ``is_tax_unit_spouse``),
       when the rows carry them. ``load_policyengine_tax_data`` sets those flags
       from the Microcosm constructor's roles (``apply_source_tax_unit_roles``),
       so on Microcosm rows they are the constructor's HEAD and SPOUSE, and the
       PolicyEngine filing status the bridge passes through is computed for
       that same unit (axiom-oracles#633).
    2. Otherwise the constructor's ``tax_unit_role_input`` HEAD and SPOUSE.
    3. Otherwise the oldest adult heads the unit, and the next-oldest adult is
       the spouse unless a member is separated.
    """
    has_explicit_tax_unit_roles = any(
        "is_tax_unit_head" in person or "is_tax_unit_spouse" in person
        for person in persons
    )
    if has_explicit_tax_unit_roles:
        head_indices = [
            index
            for index, person in enumerate(persons)
            if bool_value(person.get("is_tax_unit_head", False))
        ]
        spouse_indices = [
            index
            for index, person in enumerate(persons)
            if bool_value(person.get("is_tax_unit_spouse", False))
        ]
        return (
            head_indices[0] if head_indices else None,
            spouse_indices[0] if spouse_indices else None,
        )

    roles = [source_tax_unit_role(person) for person in persons]
    if "HEAD" in roles:
        return (
            roles.index("HEAD"),
            roles.index("SPOUSE") if "SPOUSE" in roles else None,
        )

    adult_indices = [
        index for index, person in enumerate(persons) if money(person["age"]) >= 18
    ]
    if not adult_indices:
        return None, None
    head_index = max(
        adult_indices,
        key=lambda index: money(persons[index]["age"]),
    )
    separated = any(bool_value(person.get("is_separated", False)) for person in persons)
    if separated:
        return head_index, None
    spouse_candidates = [index for index in adult_indices if index != head_index]
    spouse_index = (
        max(spouse_candidates, key=lambda index: money(persons[index]["age"]))
        if spouse_candidates
        else None
    )
    return head_index, spouse_index


def tax_unit_filers(persons: list[Any]) -> list[Any]:
    """The tax unit's head and spouse, in that order; dependents are dropped.

    These are the filers of the unit the bridge projects, taken by
    ``tax_unit_head_spouse_indices``, the rule the person contexts use too.

    Every tax unit files a return, so when that rule names no head (rows
    whose role flags are all false, such as a 17-year-old filing alone under a
    PolicyEngine-US that ranks by age), the head is the source
    ``tax_unit_role_input`` HEAD row, and failing that the oldest member not
    already known to be the spouse or a source DEPENDENT. A spouse the rule
    already identifies is kept; otherwise a source SPOUSE row is the spouse.
    """
    roles = [source_tax_unit_role(person) for person in persons]
    head_index, spouse_index = tax_unit_head_spouse_indices(persons)
    if head_index is None:
        candidates = [
            index
            for index in range(len(persons))
            if index != spouse_index and roles[index] != "DEPENDENT"
        ]
        pool = [index for index in candidates if roles[index] == "HEAD"] or candidates
        if pool:
            head_index = max(
                pool, key=lambda index: money(row_value(persons[index], "age", 0))
            )
        if spouse_index is None:
            spouse_index = next(
                (
                    index
                    for index, role in enumerate(roles)
                    if role == "SPOUSE" and index != head_index
                ),
                None,
            )
    return [persons[index] for index in (head_index, spouse_index) if index is not None]


def filer_meets_eitc_identification_requirements(persons: list[Any]) -> bool:
    """Every filer in ``tax_unit_filers`` carries a valid SSN.

    The same filer list as the age test and investment income, so the three
    EITC inputs always describe one return.
    """
    return all(
        valid_child_ssn_type(str(person.get("ssn_card_type", "")))
        for person in tax_unit_filers(persons)
    )


# One engine call evaluates a whole surface over the selected population, so a
# full Microcosm run on a loaded host can outlast the defaults; a population
# lane raises them through the environment rather than editing the bridge.
ENGINE_COMPILE_TIMEOUT_ENV = "AXIOM_ENGINE_COMPILE_TIMEOUT_SECONDS"
ENGINE_RUN_TIMEOUT_ENV = "AXIOM_ENGINE_RUN_TIMEOUT_SECONDS"


def engine_timeout_seconds(name: str, default: int) -> int:
    """Seconds for an engine subprocess: ``$name`` when set, else ``default``."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value <= 0:
        raise SystemExit(
            f"{name} must be a positive whole number of seconds; got {raw!r}"
        )
    return value


def run_axiom_program(
    *,
    program: Path,
    request: dict[str, Any],
    rulespec_root: Path,
    axiom_rules_path: Path,
) -> list[dict[str, Any]]:
    binary = axiom_rules_path / "target" / "release" / "axiom-rules-engine"
    if not binary.exists():
        raise SystemExit(f"axiom-rules-engine binary not found: {binary}")
    expected_receipt = engine_receipt(binary)

    def execute_engine(command: list[str], **kwargs: Any) -> Any:
        receipt = engine_receipt(binary)
        if any(
            receipt.get(field) != expected_receipt.get(field)
            for field in ("commit", "binary_sha256")
        ):
            raise EngineIdentityError("Engine identity changed between program invocations")
        invocation = list(command)
        if receipt["binary_sha256"] is not None:
            invocation[0] = receipt["binary_path"]
        process = subprocess.run(invocation, **kwargs)
        after = engine_receipt(invocation[0])
        if any(
            after.get(field) != receipt.get(field)
            for field in ("commit", "binary_sha256")
        ):
            raise EngineIdentityError("Engine executable changed during program invocation")
        record_engine_receipt(receipt)
        return process

    # The engine reaches exactly one canonical country checkout (or the
    # staged copy below, derived from it). No inherited root list, workspace
    # parent or renamed alias is forwarded (axiom_oracles.rulespec_roots).
    checkout = require_canonical_rulespec_root(rulespec_root)
    compile_program = program
    with tempfile.TemporaryDirectory(prefix="axiom-tax-microcosm-") as tmpdir:
        # The engine CLI requires an explicit --rulespec-root naming a
        # canonical rulespec-<country> checkout whose top level holds ONLY
        # jurisdiction directories. Upstream rulespec-us also
        # carries root-level programs/ (compositions), which the engine
        # forbids — so stage a filtered copy of just the jurisdiction
        # directories and compile against that.
        engine_root = checkout
        country = engine_root.name.removeprefix("rulespec-").split("-")[0]
        forbidden = ("legislation", "policies", "programs", "regulations", "statutes")
        try:
            relative = Path(program).resolve().relative_to(engine_root.resolve())
        except ValueError:
            relative = None
        program_jurisdiction = (
            relative.parts[0]
            if relative is not None
            and relative.parts
            and (
                relative.parts[0] == country
                or relative.parts[0].startswith(f"{country}-")
            )
            else None
        )
        # Monorepo layout only (rulespec-us with us-xx jurisdiction subdirs):
        # when the root also carries top-level content dirs the engine
        # forbids (upstream rulespec-us keeps programs/ compositions there),
        # stage a copy of just the program's own jurisdiction and compile
        # against that. Unrelated jurisdictions may carry files the engine
        # rejects and must not poison this compile; a program that genuinely
        # imports beyond its jurisdiction fails loudly on the unresolved
        # import. Single-country roots (rulespec-uk/statutes/...) never
        # stage — their content dirs at root are the canonical layout. The
        # engine also rejects alias paths (macOS /var -> /private/var), so
        # stage under the resolved tempdir.
        if program_jurisdiction is not None and any(
            (engine_root / d).exists() for d in forbidden
        ):
            staged = Path(tmpdir).resolve() / engine_root.name
            staged.mkdir()
            shutil.copytree(
                engine_root / program_jurisdiction,
                staged / program_jurisdiction,
                symlinks=True,
            )
            compile_program = staged / relative
            engine_root = staged
        artifact = Path(tmpdir) / f"{program.stem}.json"
        # Newer engines take explicit, repeatable --rulespec-root flags and
        # ignore AXIOM_RULESPEC_REPO_ROOTS; older engines only read the env
        # var and reject the flag. Both receive the same single root.
        env = engine_env(None, [engine_root])
        base_cmd = [
            str(binary),
            "compile",
            "--program",
            str(compile_program),
            "--output",
            str(artifact),
        ]
        compile_result = execute_engine(
            base_cmd[:4] + ["--rulespec-root", str(engine_root)] + base_cmd[4:],
            capture_output=True,
            text=True,
            cwd=str(axiom_rules_path),
            env=env,
            timeout=engine_timeout_seconds(ENGINE_COMPILE_TIMEOUT_ENV, 60),
        )
        if compile_result.returncode != 0 and "unknown compile argument" in (
            compile_result.stderr or ""
        ):
            compile_result = execute_engine(
                base_cmd,
                capture_output=True,
                text=True,
                cwd=str(axiom_rules_path),
                env=env,
                timeout=engine_timeout_seconds(ENGINE_COMPILE_TIMEOUT_ENV, 60),
            )
        if compile_result.returncode != 0:
            raise SystemExit(
                compile_result.stderr.strip() or compile_result.stdout.strip()
            )
        artifact_payload = json.loads(artifact.read_text())
        ambiguities = []
        runtime_request, public_output_by_runtime = _runtime_axiom_request(
            request,
            artifact_payload=artifact_payload,
            rulespec_root=rulespec_root,
            binding_ambiguities=ambiguities,
        )
        run_result = execute_engine(
            [str(binary), "run-compiled", "--artifact", str(artifact)],
            input=json.dumps(runtime_request),
            capture_output=True,
            text=True,
            cwd=str(axiom_rules_path),
            env=env,
            timeout=engine_timeout_seconds(ENGINE_RUN_TIMEOUT_ENV, 600),
        )
        if run_result.returncode != 0:
            raise SystemExit(run_result.stderr.strip() or run_result.stdout.strip())
        response = json.loads(run_result.stdout)
        metadata = response.get("metadata") or {}
        if metadata.get("fallback_reason"):
            log(
                f"{program.name}: engine ran {metadata.get('actual_mode')} instead "
                f"of {runtime_request.get('mode')}: {metadata['fallback_reason']}"
            )
        results = response["results"]
        _restore_public_axiom_outputs(
            results,
            public_output_by_runtime=public_output_by_runtime,
        )
        attach_relation_binding_diagnostics(results, ambiguities)
        return results


def _runtime_axiom_request(
    request: dict[str, Any],
    *,
    artifact_payload: dict[str, Any],
    rulespec_root: Path,
    binding_ambiguities: list | None = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    runtime_by_public_output = _runtime_output_ids_by_public_name(
        artifact_payload,
        rulespec_root=rulespec_root,
    )
    runtime_request = copy.deepcopy(request)
    materialized = set()
    relation_binder = RelationBinder(artifact_payload)
    for item in (runtime_request.get("dataset") or {}).get("inputs") or []:
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            item["name"] = _runtime_rulespec_name(
                item["name"],
                rulespec_root=rulespec_root,
            )
    for index, item in enumerate(
        (runtime_request.get("dataset") or {}).get("relations") or []
    ):
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            item["name"] = _runtime_rulespec_name(
                item["name"],
                rulespec_root=rulespec_root,
            )
            roles = item.pop("roles", None)
            if roles is not None:
                item["tuple"] = relation_binder.tuple(
                    item["name"],
                    **roles,
                    binding_ambiguities=binding_ambiguities,
                )
                materialized.add(index)

    public_output_by_runtime: dict[str, str] = {}
    for query in runtime_request.get("queries") or []:
        if not isinstance(query, dict):
            continue
        outputs = query.get("outputs")
        if not isinstance(outputs, list):
            continue
        runtime_outputs: list[Any] = []
        for output in outputs:
            if not isinstance(output, str):
                runtime_outputs.append(output)
                continue
            runtime_output = runtime_by_public_output.get(
                output
            ) or _runtime_rulespec_name(
                output,
                rulespec_root=rulespec_root,
            )
            runtime_outputs.append(runtime_output)
            public_output_by_runtime[runtime_output] = output
        query["outputs"] = runtime_outputs
    # Producers materialize explicit roles above, after compilation and name
    # resolution. The binder also validates raw caller-supplied relation tuples.
    runtime_request, ambiguities = bind_materialized_relations(
        runtime_request,
        artifact_payload,
        materialized=materialized,
        binder=bind_request_relations,
    )
    if binding_ambiguities is not None:
        binding_ambiguities.extend(ambiguities)
    else:
        for ambiguity in ambiguities:
            warnings.warn(ambiguity, stacklevel=2)
    return runtime_request, public_output_by_runtime


def _runtime_output_ids_by_public_name(
    artifact_payload: dict[str, Any],
    *,
    rulespec_root: Path,
) -> dict[str, str]:
    output_by_public: dict[str, str] = {}
    program = artifact_payload.get("program") or {}
    for section in ("parameters", "derived"):
        for item in program.get(section) or []:
            if not isinstance(item, dict):
                continue
            runtime_id = item.get("id")
            if not isinstance(runtime_id, str) or not runtime_id:
                continue
            for public_key in _rulespec_public_item_keys(
                item,
                policy_repo_path=rulespec_root,
            ):
                output_by_public[public_key] = runtime_id
    return output_by_public


def _runtime_rulespec_name(name: str, *, rulespec_root: Path) -> str:
    if ":" not in name:
        return name
    prefix, relative = name.split(":", 1)
    canonical_prefix = jurisdiction_prefix(rulespec_root)
    local_prefix = rulespec_root.name.removeprefix("rulespec-")
    if prefix == canonical_prefix and local_prefix != canonical_prefix:
        return f"{local_prefix}:{relative}"
    return name


def _restore_public_axiom_outputs(
    results: list[Any],
    *,
    public_output_by_runtime: dict[str, str],
) -> None:
    for result in results:
        if not isinstance(result, dict):
            continue
        outputs = result.get("outputs")
        if not isinstance(outputs, dict):
            continue
        for runtime_output, public_output in public_output_by_runtime.items():
            if runtime_output in outputs and public_output not in outputs:
                outputs[public_output] = outputs[runtime_output]


def compare_outputs(
    *,
    pe_data: dict[str, Any],
    axiom_outputs_by_surface: dict[str, list[dict[str, Any]]],
    tolerance: float,
    relative_tolerance: float,
) -> TaxComparisonReport:
    mismatches: list[TaxComparisonRow] = []
    diagnostics: dict = {}
    for results in axiom_outputs_by_surface.values():
        for result in results:
            merge_relation_binding_diagnostics(
                diagnostics, result.get("relation_binding_diagnostics", {})
            )
    observed_outputs: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    summary: dict[str, dict[str, Any]] = {
        f"{surface}:{name}": {
            "surface": surface,
            "output": name,
            "compared": 0,
            "mismatches": 0,
            "uncompared_mismatches": 0,
            "max_abs_diff": 0.0,
            "max_relative_diff": 0.0,
        }
        for surface, outputs in SURFACE_OUTPUTS.items()
        if surface in axiom_outputs_by_surface
        for name in outputs
    }
    tax_units = pe_data["tax_units"].reset_index(drop=True)
    persons = pe_data["persons"].reset_index(drop=True)
    # Built lazily on the first mismatch; household context is best-effort
    # extra evidence and must never break a comparison run.
    persons_by_tax_unit: dict[int, list[Any]] | None = None
    compared_values = 0
    for surface, axiom_outputs in axiom_outputs_by_surface.items():
        output_specs = SURFACE_OUTPUTS[surface]
        source_rows = persons if surface in PAYROLL_SURFACES else tax_units
        source_ids = (
            pe_data["person_ids"]
            if surface in PAYROLL_SURFACES
            else pe_data["tax_unit_ids"]
        )
        for index, result in enumerate(axiom_outputs):
            entity_id = (
                person_entity_id(int(source_ids[index]))
                if surface in PAYROLL_SURFACES
                else tax_entity_id(int(source_ids[index]))
            )
            outputs = result.get("outputs") or {}
            result_stopped = any(
                result.get(key) for key in ("error", "errors", "skipped", "skip_reason")
            ) or ("executed" in result and result["executed"] is not True)
            if result_stopped:
                # Retain execution stops independently of displayed output
                # rows, including missing returns and matching stopped rows.
                errors.append(
                    {
                        "engine": "axiom",
                        "case_id": entity_id,
                        "surface": surface,
                        **{
                            key: result[key]
                            for key in (
                                "error",
                                "errors",
                                "skipped",
                                "skip_reason",
                                "executed",
                            )
                            if key in result
                        },
                    }
                )
            pe_row = source_rows.iloc[index]
            for name, spec in output_specs.items():
                axiom_value = output_number(outputs.get(spec["axiom"]))
                returned_pe_value = pe_row[spec["pe"]]
                # Keep actual returns independently of comparison arithmetic.
                if np is not None and isinstance(returned_pe_value, np.generic):
                    returned_pe_value = returned_pe_value.item()
                observed_outputs.append(
                    {
                        "case_id": entity_id,
                        "surface": surface,
                        "output": name,
                        "engine": "policyengine",
                        "variable": spec["pe"],
                        "value": returned_pe_value,
                        "counterpart_value": axiom_value,
                        **{
                            key: result[key]
                            for key in (
                                "error",
                                "errors",
                                "skipped",
                                "skip_reason",
                                "executed",
                            )
                            if key in result
                        },
                    }
                )
                # Returned stop-marked rows remain diagnostic evidence, but
                # they are not comparisons and cannot add to any denominator.
                if result_stopped:
                    continue
                pe_value = (
                    math.nan if returned_pe_value is None else float(returned_pe_value)
                )
                summary_key = f"{surface}:{name}"
                invalid_engines = [
                    engine
                    for engine, value in (
                        ("axiom", axiom_value),
                        ("policyengine", pe_value),
                    )
                    if not math.isfinite(value)
                ]
                if invalid_engines:
                    for engine in invalid_engines:
                        errors.append(
                            {
                                "engine": engine,
                                "case_id": entity_id,
                                "surface": surface,
                                "output": name,
                                "error": "missing_or_nonfinite_output",
                            }
                        )
                    # Preserve missing Axiom and Infinity mismatch diagnostics,
                    # but no invalid pair is an arithmetic comparison or match.
                    summary[summary_key]["mismatches"] += 1
                    summary[summary_key]["uncompared_mismatches"] += 1
                    mismatches.append(
                        TaxComparisonRow(
                            surface=surface,
                            entity_id=entity_id,
                            output=name,
                            axiom=axiom_value,
                            policyengine=pe_value,
                            diff=math.nan,
                            uncompared=True,
                        )
                    )
                    continue
                diff = axiom_value - pe_value
                abs_diff = abs(diff)
                compared_values += 1
                summary[summary_key]["compared"] += 1
                summary[summary_key]["max_abs_diff"] = max(
                    summary[summary_key]["max_abs_diff"], abs_diff
                )
                summary[summary_key]["max_relative_diff"] = max(
                    summary[summary_key]["max_relative_diff"],
                    relative_diff(axiom_value, pe_value),
                )
                if not within_tolerance(
                    axiom_value,
                    pe_value,
                    absolute_tolerance=tolerance,
                    relative_tolerance=relative_tolerance,
                ):
                    summary[summary_key]["mismatches"] += 1
                    if surface in PAYROLL_SURFACES:
                        members = [pe_row]
                    else:
                        if persons_by_tax_unit is None:
                            try:
                                persons_by_tax_unit = group_person_rows_by_tax_unit(
                                    persons
                                )
                            except (KeyError, TypeError, ValueError):
                                persons_by_tax_unit = {}
                        members = persons_by_tax_unit.get(int(source_ids[index]), [])
                    ages, earned = _household_context(members)
                    mismatches.append(
                        TaxComparisonRow(
                            surface=surface,
                            entity_id=entity_id,
                            output=name,
                            axiom=axiom_value,
                            policyengine=pe_value,
                            diff=diff,
                            ages=ages,
                            earned=earned,
                        )
                    )
    return TaxComparisonReport(
        compared_tax_units=len(pe_data["tax_unit_ids"]),
        compared_persons=len(pe_data["person_ids"]),
        compared_values=compared_values,
        mismatches=mismatches,
        output_summary=list(summary.values()),
        observed_outputs=observed_outputs,
        errors=errors,
        dataset_identity=pe_data.get("dataset_identity") or None,
        relation_binding_diagnostics=diagnostics if diagnostics.get("count") else None,
        projection_notes=[
            "Current CTC projection uses Microcosm raw tax-unit membership, age, "
            "student status, separation status, and SSN-card type to reconstruct "
            "the structural Section 152 facts needed by 26 USC 24.",
            "Standard deduction projection uses Microcosm raw ages, blindness, and "
            "tax-unit membership to reconstruct aged-or-blind counts under "
            "26 USC 63(f).",
            "AGI remains a boundary input until upstream AGI rules are encoded "
            "end-to-end. Filing status is still supplied only where current "
            "RuleSpec surfaces have not yet migrated to an upstream "
            "filing-status rule.",
            "The standard deduction comparison currently treats dependency by "
            "another taxpayer and earned income as boundary-false/zero because "
            "those upstream facts are not yet encoded from Microcosm leaf inputs.",
            "OASDI payroll projections run Axiom 3121(a)(1) before sections "
            "3101(a) and 3111(a), so taxable OASDI wages are no longer taken "
            "from PolicyEngine. The section 230 contribution-and-benefit base "
            "is resolved by running the encoded SSA automatic-determination "
            "RuleSpec before section 3121(a)(1).",
            "Payroll projections derive FICA wages from Microcosm employment-income "
            "and Section 125 health/HSA payroll-deduction leaves instead of "
            "feeding Axiom from PolicyEngine payroll_tax_gross_wages. "
            "Traditional 401(k) and 403(b) elective deferrals are deliberately "
            "not subtracted from the FICA wage base.",
            "Capital-gain-definition projections compare Section 1(h) net and "
            "adjusted net capital gain from Microcosm raw capital-gain, dividend, "
            "investment-income-election, and unrecaptured-section-1250 fields. "
            "The full capital-gains-tax surface waits on encoded upstream "
            "taxable income rather than using PolicyEngine taxable income as "
            "an Axiom input.",
            "EITC projections supply Microcosm wage and self-employment leaf facts "
            "including farm operations and partnership self-employment income "
            "to Sections 32(c)(2) and 1402(a); Section 32 earned income is "
            "computed by Axiom and compared as an output rather than passed in "
            "from PolicyEngine.",
            "CDCC projections run encoded 26 USC 21 math for qualifying counts, "
            "expense limits, rates, potential credit, and final credit. "
            "Childcare expenses, the minimum head/spouse earned-income cap, and "
            "the available nonrefundable-credit limit remain explicit upstream "
            "boundary inputs until those federal tax chains are encoded "
            "end-to-end.",
            "AOTC projections run encoded 26 USC 25A math from "
            "Microcosm/PolicyEngine adjusted qualified-tuition, enrollment, "
            "credential, institution, prior-claim, and SSN-card facts. "
            "Educational assistance is not subtracted a second time because "
            "PolicyEngine exposes only the already creditable "
            "qualified_tuition_expenses amount for this oracle surface. "
            "Income tax before credits, CDCC, and foreign tax credit remain "
            "explicit upstream boundary inputs until the full federal "
            "credit-ordering chain is encoded end-to-end.",
            "Nonrefundable-credit projections run encoded 26 USC 26 aggregate "
            "sum and cap math from upstream credit components supplied as "
            "boundary inputs. Individual component-credit correctness remains "
            "with each component surface until the full federal credit chain is "
            "encoded end-to-end.",
            "Final income-tax projections run encoded 26 USC 6401 overpayment "
            "math from PolicyEngine's before-refundable-credit liability and "
            "refundable-credit aggregate. Section 33/nonresident withholding "
            "credit treatment is zero for this PolicyEngine surface because "
            "PolicyEngine's refundable-credit aggregate is configured from "
            "Subpart C credits and does not include payment withholding.",
        ],
    )


def print_report(
    report: TaxComparisonReport, *, tolerance: float, relative_tolerance: float
) -> None:
    print("PolicyEngine tax Microcosm comparison")
    identity_line = format_dataset_identity(report.dataset_identity)
    if identity_line:
        print(identity_line)
    print(f"Compared tax units: {report.compared_tax_units:,}")
    print(f"Compared persons: {report.compared_persons:,}")
    print(f"Compared values: {report.compared_values:,}")
    print(f"Tolerance: {tolerance:g}")
    print(f"Relative tolerance: {relative_tolerance:g}")
    # Uncompared pairs (a missing or nonfinite return) are engine errors kept
    # as diagnostic mismatch rows; they are not compared values.
    uncompared = sum(
        item.get("uncompared_mismatches", 0) for item in report.output_summary
    )
    print(f"Mismatches: {max(0, len(report.mismatches) - uncompared):,}")
    if uncompared:
        print(f"Uncompared (engine errors): {uncompared:,}")
    if report.errors:
        print(f"Errors: {len(report.errors):,}")
    print()
    print("By output:")
    for item in report.output_summary:
        print(
            f"  - {item['surface']}:{item['output']}: "
            f"{max(0, item['mismatches'] - item.get('uncompared_mismatches', 0)):,}"
            f"/{item['compared']:,} mismatch, "
            f"max_abs_diff={item['max_abs_diff']:.2f}, "
            f"max_rel_diff={item['max_relative_diff']:.2g}"
            + (
                f", uncompared={item['uncompared_mismatches']:,}"
                if item.get("uncompared_mismatches")
                else ""
            )
        )
    if report.mismatches:
        print()
        print("Top mismatches:")
        for row in sorted(
            report.mismatches, key=lambda item: abs(item.diff), reverse=True
        )[:20]:
            print(
                f"  - entity={row.entity_id} {row.surface}:{row.output}: "
                f"axiom={row.axiom:.2f} pe={row.policyengine:.2f} diff={row.diff:.2f}"
            )
    print()
    print("Projection notes:")
    for note in report.projection_notes:
        print(f"  - {note}")


def _household_context(members: list[Any]) -> tuple[tuple[int, ...], float | None]:
    """Best-effort (ages, earned income) for a mismatch row's household."""
    try:
        ages = tuple(int(money(person["age"])) for person in members if "age" in person)
    except (KeyError, TypeError, ValueError):
        ages = ()
    try:
        earned = person_money_sum(members, "employment_income")
    except (KeyError, TypeError, ValueError):
        earned = None
    return ages, earned


def group_person_rows_by_tax_unit(persons: Any) -> dict[int, list[Any]]:
    grouped: dict[int, list[Any]] = {}
    for _idx, person in persons.iterrows():
        tax_unit_id = person.get("person_tax_unit_id", person.get("tax_unit_id"))
        grouped.setdefault(int(tax_unit_id), []).append(person)
    return grouped


def person_money_sum(persons: list[Any], column: str | tuple[str, ...]) -> float:
    columns = (column,) if isinstance(column, str) else column
    return sum(first_available_money(person, columns) for person in persons)


def input_record(
    name: str,
    entity_id: str,
    interval: dict[str, str],
    value: Any,
    *,
    entity: str = "Entity",
) -> dict[str, Any]:
    """Label input kinds while preserving the generic four-argument API."""
    return {
        "name": name,
        "entity": entity,
        "entity_id": entity_id,
        "interval": interval,
        "value": scalar_value(value),
    }


def scalar_value(value: Any) -> dict[str, Any]:
    if isinstance(value, bool):
        return {"kind": "bool", "value": value}
    if isinstance(value, int):
        return {"kind": "integer", "value": value}
    if isinstance(value, float):
        return {"kind": "decimal", "value": decimal_literal(value)}
    return {"kind": "text", "value": str(value)}


def decimal_literal(value: float) -> str:
    text = str(value)
    if "e" not in text.lower():
        return text
    try:
        decimal = Decimal(text)
    except InvalidOperation:
        return text
    fixed = format(decimal, "f")
    if "." in fixed:
        fixed = fixed.rstrip("0").rstrip(".")
    if fixed in {"", "-0"}:
        return "0"
    return fixed


def output_number(output: Any) -> float:
    if not isinstance(output, dict):
        return math.nan
    if output.get("kind") == "judgment":
        outcome = str(output.get("outcome", "")).strip().lower()
        if outcome == "holds":
            return 1.0
        if outcome == "not_holds":
            return 0.0
    value = output.get("value") or {}
    raw = value.get("value")
    if raw is None:
        return math.nan
    if isinstance(raw, bool):
        return float(raw)
    return float(raw)


def within_tolerance(
    axiom_value: float,
    policyengine_value: float,
    *,
    absolute_tolerance: float,
    relative_tolerance: float,
) -> bool:
    return math.isclose(
        axiom_value,
        policyengine_value,
        abs_tol=absolute_tolerance,
        rel_tol=relative_tolerance,
    )


def relative_diff(axiom_value: float, policyengine_value: float) -> float:
    denominator = max(abs(axiom_value), abs(policyengine_value))
    if denominator == 0:
        return 0.0
    return abs(axiom_value - policyengine_value) / denominator


def filing_status_code(value: str) -> int:
    normalized = value.strip().upper()
    if normalized not in FILING_STATUS_CODES:
        raise ValueError(f"unsupported filing status: {value}")
    return FILING_STATUS_CODES[normalized]


def ctc_h_filing_status_code(value: str) -> int:
    if uses_joint_ctc_phaseout_threshold(value):
        return filing_status_code("JOINT")
    return filing_status_code(value)


def uses_joint_ctc_phaseout_threshold(value: str) -> bool:
    return value.strip().upper() in {"JOINT", "SURVIVING_SPOUSE"}


def valid_child_ssn_type(value: str) -> bool:
    return value.strip().upper() in VALID_CHILD_SSN_TYPES


def tax_entity_id(tax_unit_id: int) -> str:
    return f"tax_unit_{tax_unit_id}"


def person_entity_id(person_id: int) -> str:
    return f"person_{person_id}"


def money(value: Any) -> float:
    if value is None:
        return 0.0
    try:
        if np is not None and np.isnan(value):
            return 0.0
    except TypeError:
        pass
    return float(value)


def first_available_money(row: Any, columns: tuple[str, ...]) -> float:
    return first_available_money_with_source(row, columns)[1]


def first_available_money_with_source(
    row: Any,
    columns: tuple[str, ...],
) -> tuple[str | None, float]:
    for column in columns:
        value = row_value(row, column, None)
        if value is None:
            continue
        try:
            if np is not None and np.isnan(value):
                continue
        except TypeError:
            pass
        return column, money(value)
    return None, 0.0


def row_value(row: Any, column: str, default: Any = None) -> Any:
    try:
        if column in row:
            return row[column]
    except TypeError:
        pass
    getter = getattr(row, "get", None)
    if callable(getter):
        return getter(column, default)
    return default


def bool_value(value: Any) -> bool:
    if value is None:
        return False
    try:
        if np is not None and np.isnan(value):
            return False
    except TypeError:
        pass
    return bool(value)


def resolve_workspace_root(root: Path | None) -> Path:
    if root is not None:
        return root.resolve()
    cwd = Path.cwd().resolve()
    for candidate in [cwd, *cwd.parents, Path.home() / "TheAxiomFoundation"]:
        if (candidate / "rulespec-us").exists() and (
            candidate / "axiom-rules-engine"
        ).exists():
            return candidate
    return cwd


def require_numpy() -> None:
    if np is None:
        raise SystemExit(policyengine_install_message())


def require_policyengine_versions(
    *, allow_policyengine_us_version: bool = False
) -> None:
    try:
        policyengine_us_version = version("policyengine-us")
    except PackageNotFoundError as exc:
        raise SystemExit(policyengine_install_message()) from exc
    if not allow_policyengine_us_version and _version_tuple(
        policyengine_us_version
    ) < _version_tuple(MIN_POLICYENGINE_US_VERSION):
        raise SystemExit(
            f"policyengine-us>={MIN_POLICYENGINE_US_VERSION} required; found "
            f"{policyengine_us_version}. {policyengine_install_message()}"
        )


def policyengine_install_message() -> str:
    return (
        "Run with: uv run --with numpy "
        f"--with {populace_data_requirement('us')} "
        "axiom-encode tax-populace-compare"
    )


def _version_tuple(value: str) -> tuple[int, ...]:
    parts: list[int] = []
    for raw_part in value.split("."):
        digits = ""
        for char in raw_part:
            if not char.isdigit():
                break
            digits += char
        if digits == "":
            break
        parts.append(int(digits))
    return tuple(parts)


def log(message: str) -> None:
    print(message, file=sys.stderr)
