"""Colorado Medicaid and CHIP: whole households through the joined program.

Each case is one invented household. The expected answer comes from the law,
worked out by hand in the comment next to the case. It is never copied from the
program's output. A case names every output that must hold. All other outputs
must not hold.

"Can't tell" is an answer too. Where a rule that could change the answer is
missing, ``co_medicaid_answer_is_open`` or ``co_chip_answer_is_open`` holds
together with one or more reasons, and the program says neither yes nor no.
Where an input is wrong, or two of them can't both be true, nothing holds at all.

"8.100" is 10 CCR 2505-10 8.100, Colorado's Medicaid rule, and "2505-3" is
10 CCR 2505-3, its CHIP rule. Both were read as of September 10, 2026.

Amounts, 2026 poverty guidelines, 48 States, a year:

    1 person: 15,960   2: 21,640   3: 27,320   4: 33,000

A pregnant woman counts "as herself plus the number of children she is expected to
deliver", in her own household and in everybody else's: 8.100.4.E.2.

Colorado's limits, as shares of the poverty amount, without the 5 points:

    children in Medicaid 142%   pregnancy in Medicaid 195%   parents 68%
    adults 133%                 children in CHIP 260%        pregnancy in CHIP 260%
        (CMS table of State decisions as of December 1, 2023)

The 5 points: 42 USC 1396a(e)(14)(I) puts them on "the upper income limit on
eligibility for such an individual", and 42 CFR 435.603(d)(4) on the group with
the highest limit "in the applicable Title of the Act". So a person gets them
once for Medicaid, at the highest limit that is open to that person, and once
for CHIP. Never at a lower limit.

Colorado takes them off for CHIP in the same way: 2505-3 150.2 and 8.100.4.D.1.a.
So CHIP ends at 265% for children and for pregnancy.

The tests that run the program compose it with axiom-compose, compile it with the
rules engine and send whole households through it. They need three things:

    AXIOM_COMPOSE_BIN       the axiom-compose command
    AXIOM_RULES_ENGINE_BIN  the engine that builds published programs. The newer
                            engines don't load the income module or the CHIP
                            module yet (rulespec-us#1050).
    AXIOM_RULESPEC_ROOT     a rulespec-us checkout

They skip without them, unless ``AXIOM_REQUIRE_CO_MEDICAID_CHIP_TESTS=1``. The
``medicaid-chip-live`` job in ci.yml sets all four.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from axiom_oracles.engine_compat import (
    compile_with_engine,
    import_prefixes,
    stage_pure_root,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SPEC = REPO_ROOT / "programs/us-co/medicaid/fy-2027.yaml"
REQUIRED = "AXIOM_REQUIRE_CO_MEDICAID_CHIP_TESTS"
PIPELINE = "us:policies/medicaid/magi_household_income_pipeline"
ROWS = f"{PIPELINE}#relation.medicaid_household_candidate_row_for_applicant"
POVERTY = {1: 15960, 2: 21640, 3: 27320, 4: 33000}
MONTH = "co_month_is_before_october_2026"
NOVEMBER = ("2026-11-01", "2026-11-30")

VALID = "co_inputs_are_valid"
CHILD = "co_medicaid_child_group"
PREGNANCY = "co_medicaid_pregnancy_group"
PARENT = "co_medicaid_parent_group"
ADULT = "co_medicaid_adult_group"
BEFORE_STATUS = "co_medicaid_eligible_before_status"
MEDICAID = "co_medicaid_eligible"
CHIP_CHILD = "co_chip_child_eligible"
CHIP_PREGNANCY = "co_chip_pregnant_eligible"
MEDICAID_OPEN = "co_medicaid_answer_is_open"
CHIP_OPEN = "co_chip_answer_is_open"
CONTINUOUS = "co_open_for_continuous_coverage"
AFTER_PREGNANCY = "co_open_for_months_after_a_pregnancy"
UNVERIFIED_STATUS = "co_open_for_unverified_status"
YEARLY_INCOME = "co_open_for_yearly_income"
TAX_CREDIT = "co_open_for_tax_credit_income"
LEFT_OUT = "co_open_for_group_left_out"
WORK_TEST = "co_open_for_work_test"
RESIDENCE = "co_open_for_residence_ssn_or_cooperation"
INSTITUTION = "co_open_for_institution"
BEFORE_OCTOBER = "co_open_for_month_before_october_2026"
COBRA = "co_open_for_cobra"
STATE_EMPLOYEE = "co_open_for_state_employee_coverage"
BIRTHDAY = "co_open_for_19th_birthday_month"
BEFORE_BIRTH = "co_open_for_coverage_before_birth"
REASONS = [
    CONTINUOUS,
    AFTER_PREGNANCY,
    LEFT_OUT,
    UNVERIFIED_STATUS,
    YEARLY_INCOME,
    TAX_CREDIT,
    WORK_TEST,
    RESIDENCE,
    INSTITUTION,
    BEFORE_OCTOBER,
    BIRTHDAY,
    BEFORE_BIRTH,
    COBRA,
    STATE_EMPLOYEE,
]
OUTPUTS = [
    VALID,
    CHILD,
    PREGNANCY,
    PARENT,
    ADULT,
    BEFORE_STATUS,
    MEDICAID,
    MEDICAID_OPEN,
    CHIP_CHILD,
    CHIP_PREGNANCY,
    CHIP_OPEN,
    *REASONS,
]


def _medicaid(group: str) -> set[str]:
    return {VALID, group, BEFORE_STATUS, MEDICAID}


# Colorado's own choices. The Medicaid rule (10 CCR 2505-10 8.100) isn't encoded,
# so the caller types them in. The first is Colorado's own rule, 8.100.4.E.2. The others
# are test values, not findings.
CHOICES = {
    # How another pregnant member counts in the family size: exactly one of three.
    "medicaid_state_elects_count_other_pregnant_household_member_as_one": False,
    "medicaid_state_elects_count_other_pregnant_household_member_as_two": False,
    "medicaid_state_elects_count_other_pregnant_household_member_as_self_plus_expected_children": True,
    # Whether students of 19 and 20 count as children in the household rules.
    "medicaid_state_plan_elects_full_time_student_age_21": False,
    # Monthly or yearly income for people who are enrolled already.
    "state_plan_elects_current_monthly_household_income_and_family_size_budget_period": False,
    "state_plan_elects_projected_annual_household_income_and_family_size_budget_period_for_remainder_of_current_calendar_year": False,
    # Whether expected changes of income count.
    "medicaid_agency_elects_paragraph_h_3_future_change_method": False,
    # Whether cash support from the taxpayer who claims the person counts.
    "medicaid_state_option_includes_actually_available_cash_support": False,
    # The higher age of a dependent child in 435.119(c)(2).
    "medicaid_state_elected_435_222_higher_age_as_of_march_23_2010": False,
    # A stricter test than SSI's own for people with SSI, 42 CFR 435.121.
    "section_435_121_allows_other_medicaid_treatment_for_this_person": False,
    # Full Medicaid for children and pregnant women who reside lawfully.
    "state_elected_plan_amendment_for_lawfully_residing_children": True,
    "state_elected_plan_amendment_for_lawfully_residing_pregnant_women": True,
}

# Facts that only this program reads. Each one shows a person for whom a rule is
# missing here. They are required, so that nobody forgets them. One of them never turns
# a yes into a no or a no into a yes: it only opens the answer.
OPEN_POINTS = {
    "co_pregnancy_ended_in_the_last_12_months": False,
    "co_person_is_enrolled_in_chip": False,
    "co_household_has_self_employment_seasonal_or_commission_income": False,
    "co_person_may_have_coverage_that_this_program_leaves_out": False,
    "co_work_test_applies_to_this_person_in_this_month": False,
    "co_person_meets_residence_ssn_and_cooperation_rules": True,
    MONTH: False,
    "co_other_coverage_is_only_cobra": False,
    "co_family_could_have_state_employee_coverage": False,
}
# These decide, or lift what another one opens.
DECIDING_POINTS = {
    "co_person_turns_1_19_26_or_65_in_this_month": False,
    "co_number_of_dependent_children_living_with_the_person": 0,
    "co_number_of_those_children_with_coverage": 0,
    "co_person_lives_in_a_public_institution_or_an_institution_for_mental_diseases": False,
    "co_other_plan_is_out_of_the_persons_reach": False,
    "co_state_found_that_the_agency_meets_the_contribution_test": False,
}

# 42 CFR 435.406(a)(1)(iii): citizens who needn't prove it. Medicare is a fact above.
NO_PROOF_NEEDED = [
    "person_receives_ssi_title_xvi",
    "person_receives_disability_insurance_or_monthly_disability_based_benefits",
    "person_in_foster_care_assisted_under_title_iv_b",
    "person_receives_foster_care_maintenance_or_adoption_assistance_under_title_iv_e",
    "person_deemed_eligible_in_this_state_as_newborn_to_medicaid_or_chip_eligible_pregnant_woman",
    "person_deemed_eligible_in_another_state_as_newborn_to_medicaid_or_chip_eligible_pregnant_woman_and_agency_verifies_deemed_eligibility",
]

# Everything else that the outputs read about the person. A citizen who applies,
# files a tax return, has no children and no other insurance.
FACTS = {
    **CHOICES,
    **OPEN_POINTS,
    **DECIDING_POINTS,
    **dict.fromkeys(NO_PROOF_NEEDED, False),
    # The age on the first day of the month.
    "medicaid_applicant_age": 30,
    "medicaid_applicant_is_pregnant": False,
    "medicaid_applicant_is_full_time_student": False,
    "medicaid_applicant_is_parent_or_caretaker_relative": False,
    "medicaid_applicant_is_spouse_of_parent_or_caretaker_relative_living_with_them": False,
    "medicaid_youngest_dependent_child_living_with_applicant_age": 0,
    "medicaid_applicant_is_entitled_to_or_enrolled_in_medicare_part_a_or_b": False,
    "medicaid_applicant_is_eligible_and_enrolled_for_mandatory_medicaid": False,
    # Tax filing.
    "medicaid_applicant_expects_to_file_federal_tax_return": True,
    "medicaid_applicant_expects_to_be_claimed_as_tax_dependent": False,
    "medicaid_applicant_is_described_in_paragraph_f_2_i": False,
    "medicaid_applicant_is_described_in_paragraph_f_2_ii": False,
    "medicaid_applicant_is_described_in_paragraph_f_2_iii": False,
    "cash_support_provided_by_applicant_to_other_candidate": Decimal(0),
    "medicaid_cash_support_state_election_is_known": True,
    "medicaid_cash_support_nominal_amount_determination_is_resolved": True,
    "medicaid_cash_support_exceeds_nominal_amount": False,
    "medicaid_current_month_actually_available_cash_support": Decimal(0),
    "medicaid_projected_annual_actually_available_cash_support": Decimal(0),
    # Family size and poverty amount: set from the case.
    "applicable_family_size": 1,
    "authoritative_fpl_lookup_family_size": 1,
    "annual_federal_poverty_level_for_applicable_family_size": Decimal(15960),
    "authoritative_fpl_lookup_annual_guideline_amount": Decimal(15960),
    "applicable_family_size_fpl_year_region_and_budget_correspondence_attested": True,
    "medicaid_paragraph_b_family_size_computation_is_complete": True,
    "medicaid_paragraph_b_family_size_state_elections_are_known": True,
    # Applying or enrolled.
    "individual_is_applicant_for_medicaid": True,
    "individual_not_receiving_medicaid_benefits_when_eligibility_is_determined": True,
    "individual_is_current_medicaid_beneficiary": False,
    "individual_determined_financially_eligible_using_magi_based_methods": False,
    "medicaid_budget_status_classification_is_resolved": True,
    "medicaid_state_plan_budget_period_election_is_known": True,
    # Which income rules apply, 42 CFR 435.603(c) and (h) to (k).
    "highest_applicable_magi_standard_selection_complete_and_unadjusted": True,
    "medicaid_household_age_state_election_is_known": True,
    "medicaid_household_relation_candidates_are_complete_and_unique": True,
    "medicaid_section_435_119_c_2_state_election_is_known": True,
    "medicaid_state_elected_435_222_higher_age": 19,
    "medicaid_paragraph_h_3_state_method_election_is_known": True,
    "medicaid_paragraph_h_3_future_change_facts_are_resolved": True,
    "medicaid_selected_income_and_family_size_include_elected_verified_paragraph_h_3_adjustment": False,
    "medicaid_paragraph_c_exception_classification_is_resolved": True,
    "medicaid_financial_eligibility_is_being_determined": True,
    "medicaid_paragraph_i_alternative_income_facts_are_resolved": True,
    "medicaid_household_income_under_26_cfr_1_36b_1_e_as_fpl_ratio": Decimal(0),
    "medicaid_eligibility_does_not_require_agency_income_determination": False,
    "age_is_condition_of_medicaid_eligibility": False,
    "medicaid_eligibility_is_being_determined_on_basis_of_blindness_or_disability": False,
    "medicaid_long_term_care_services_and_supports_eligibility_evaluation": False,
    "medicaid_medicare_cost_sharing_assistance_eligibility_evaluation": False,
    "medicaid_medically_needy_coverage_eligibility_evaluation": False,
    "medicaid_eligibility_being_determined_under_section_435_214": False,
    "medicaid_section_435_214_state_option_elections_are_known": True,
    "medicaid_agency_uses_section_435_214_individual_only_household_option": False,
    "medicaid_agency_uses_section_435_214_count_only_individual_magi_option": False,
    "medicaid_agency_uses_section_435_214_family_size_increase_option": False,
    # Supplemental Security Income, 42 CFR 435.120.
    "person_is_aged_blind_or_disabled": False,
    "person_is_receiving_or_deemed_receiving_ssi": False,
    "person_receives_ssi_pending_final_blindness_or_disability_determination": False,
    "person_receives_ssi_under_resource_disposal_agreement_with_social_security_administration": False,
    "person_receives_benefits_under_section_1619_a": False,
    "person_is_in_section_1619_b_status": False,
    "person_is_qualified_severely_impaired_individual_defined_in_section_1905_q": False,
    # Former foster care, 42 CFR 435.150.
    "person_eligible_and_enrolled_for_mandatory_coverage_under_435_110_through_435_118_or_435_120_through_435_145": False,
    "person_was_in_foster_care_under_state_or_tribe_responsibility_upon_attaining_age_18": False,
    "person_was_enrolled_in_medicaid_under_state_plan_or_1115_demonstration_upon_attaining_age_18": False,
    "person_was_in_foster_care_under_state_or_tribe_responsibility_upon_attaining_higher_foster_care_assistance_end_age": False,
    "person_was_enrolled_in_medicaid_under_state_plan_or_1115_demonstration_upon_attaining_higher_foster_care_assistance_end_age": False,
    # Status, 42 CFR 435.406 and 42 USC 1396b(v)(4) and (5).
    "individual_is_resident_of_state_district_of_columbia_or_united_states_territory": True,
    "person_is_citizen_or_national_of_united_states": True,
    "citizenship_declaration_made_by_individual_or_permitted_declarant": True,
    "citizenship_or_satisfactory_immigration_status_verified_in_accordance_with_section_435_956": True,
    "person_is_qualified_noncitizen_described_in_42_cfr_435_4": False,
    "satisfactory_documentary_evidence_of_qualified_noncitizen_status_provided": False,
    "qualified_noncitizen_status_verified_with_dhs": False,
    "noncitizen_declaration_of_satisfactory_immigration_status_made": False,
    "person_subject_to_five_year_bar_under_8_usc_1613": False,
    "alien_lawfully_admitted_for_permanent_residence_as_immigrant": False,
    "alien_has_cuban_and_haitian_entrant_status": False,
    "individual_lawfully_resides_in_united_states_under_compact_of_free_association": False,
    "individual_lawfully_residing_in_united_states": False,
    # CHIP, 42 USC 1397jj(b).
    "person_meets_chip_immigration_requirement": True,
    "covered_under_group_health_plan": False,
    "covered_under_health_insurance_coverage": False,
}

# One row for each person who may be in the household, the applicant included.
# The caller of a real case fills in the same facts for each pair.
ROW_FACTS = {
    "household_row_applicant_age": 30,
    "household_row_applicant_is_full_time_student": False,
    "household_row_applicant_expects_to_file_federal_tax_return": True,
    "household_row_applicant_expects_to_be_claimed_as_tax_dependent": False,
    "household_row_applicant_is_described_in_paragraph_f_2_i": False,
    "household_row_applicant_is_described_in_paragraph_f_2_ii": False,
    "household_row_applicant_is_described_in_paragraph_f_2_iii": False,
    "household_row_age_state_election_is_known": True,
    "household_row_state_plan_elects_full_time_student_age_21": False,
    "household_row_candidate_age": 30,
    "household_row_candidate_is_the_applicant": False,
    "household_row_candidate_is_full_time_student": False,
    "household_row_candidate_lives_with_applicant": True,
    "household_row_candidate_is_applicants_spouse": False,
    "household_row_candidate_is_applicants_child": False,
    "household_row_candidate_is_applicants_parent": False,
    "household_row_candidate_is_applicants_sibling": False,
    "household_row_applicant_expects_to_claim_candidate_as_tax_dependent": False,
    "household_row_candidate_tax_dependency_substantiation_is_resolved": True,
    "household_row_taxpayer_can_reasonably_establish_candidate_as_tax_dependent": False,
    "household_row_candidate_is_in_household_of_taxpayer_claiming_applicant": False,
    "household_row_candidate_is_described_in_paragraph_f_2_i": False,
    "household_row_candidate_is_in_household_of_natural_adopted_or_step_parent": False,
    "household_row_candidate_expected_required_to_file_return_under_6012_a_1": True,
    "household_row_magi_based_income_streams_are_complete": True,
    "household_row_current_month_magi_based_income": Decimal(0),
    "household_row_projected_annual_magi_based_income": Decimal(0),
}


@dataclass(frozen=True)
class Member:
    """Somebody else in the household: relation to the applicant, age, income a month."""

    relation: str
    age: int
    income: str = "0"
    facts: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Household:
    holds: set[str]
    age: int = 30
    size: int = 1  # the family size of 42 CFR 435.603(b), typed in
    income: str = "0"  # the applicant's own income a month
    members: tuple[Member, ...] = ()
    facts: dict = field(default_factory=dict)
    dependent: bool | None = None  # claimed by a parent; by default everybody under 19
    files: bool | None = None  # files a tax return; by default everybody who isn't claimed
    year_income: str | None = None  # the household's income for the year, if not twelve months
    self_row: dict = field(default_factory=dict)
    rows: str = "complete"
    month: tuple[str, str] = NOVEMBER


def _with(case: Household, facts: dict | None = None, **change: object) -> Household:
    known = {name: getattr(case, name) for name in case.__dataclass_fields__}
    return Household(**{**known, **change, "facts": {**case.facts, **(facts or {})}})


def _child_with_parents(holds: set[str], income: str, **more: object) -> Household:
    """A child of 8 without income, a parent who earns, a parent who doesn't."""
    more = {"age": 8, "size": 3, **more}
    return Household(holds, members=(Member("parent", 35, income), Member("parent", 36)), **more)


def _parent(
    holds: set[str],
    income: str,
    size: int = 2,
    members: tuple[Member, ...] = (Member("child", 8),),
    **facts: object,
) -> Household:
    """A parent of 35 without a spouse, with a child of 8 unless the case names others.

    Without another word none of the children has coverage.
    """
    ages = [member.age for member in members if member.relation == "child"]
    known = {
        "medicaid_applicant_is_parent_or_caretaker_relative": True,
        "co_number_of_dependent_children_living_with_the_person": len(ages),
        "medicaid_youngest_dependent_child_living_with_applicant_age": min(ages),
    }
    return Household(holds, age=35, size=size, income=income, members=members, facts={**known, **facts})


def _stepfather(holds: set[str], income: str, **facts: object) -> Household:
    """Married to the mother of a child of 8. The caller names him only as her spouse."""
    known = {
        "medicaid_applicant_is_spouse_of_parent_or_caretaker_relative_living_with_them": True,
        "co_number_of_dependent_children_living_with_the_person": 1,
        "medicaid_youngest_dependent_child_living_with_applicant_age": 8,
    }
    members = (Member("spouse", 34), Member("child", 8))
    return Household(holds, age=38, size=3, income=income, members=members, facts={**known, **facts})


CHILD_COVERED = {"co_number_of_those_children_with_coverage": 1}
PREGNANT = {"medicaid_applicant_is_pregnant": True}
FOREIGN = {
    "person_is_citizen_or_national_of_united_states": False,
    "citizenship_declaration_made_by_individual_or_permitted_declarant": False,
    "person_is_qualified_noncitizen_described_in_42_cfr_435_4": True,
    "satisfactory_documentary_evidence_of_qualified_noncitizen_status_provided": True,
    "qualified_noncitizen_status_verified_with_dhs": True,
    "noncitizen_declaration_of_satisfactory_immigration_status_made": True,
    "individual_lawfully_residing_in_united_states": True,
}
GREEN_CARD = {**FOREIGN, "alien_lawfully_admitted_for_permanent_residence_as_immigrant": True}
GREEN_CARD_2_YEARS = {**GREEN_CARD, "person_subject_to_five_year_bar_under_8_usc_1613": True}
FOSTER_CARE = {
    "person_was_in_foster_care_under_state_or_tribe_responsibility_upon_attaining_age_18": True,
    "person_was_enrolled_in_medicaid_under_state_plan_or_1115_demonstration_upon_attaining_age_18": True,
}
ENROLLED = {
    "individual_is_applicant_for_medicaid": False,
    "individual_not_receiving_medicaid_benefits_when_eligibility_is_determined": False,
    "individual_is_current_medicaid_beneficiary": True,
    "individual_determined_financially_eligible_using_magi_based_methods": True,
}
YEARLY = {
    "state_plan_elects_projected_annual_household_income_and_family_size_budget_period_for_remainder_of_current_calendar_year": True
}
MONTHLY = {"state_plan_elects_current_monthly_household_income_and_family_size_budget_period": True}
UNVERIFIED = {"citizenship_or_satisfactory_immigration_status_verified_in_accordance_with_section_435_956": False}
UNVERIFIED_FOREIGN = {**UNVERIFIED, "qualified_noncitizen_status_verified_with_dhs": False}
MEDICARE = {"medicaid_applicant_is_entitled_to_or_enrolled_in_medicare_part_a_or_b": True}
ABROAD = {"individual_is_resident_of_state_district_of_columbia_or_united_states_territory": False}
NO_PREGNANCY_OPTION = {"state_elected_plan_amendment_for_lawfully_residing_pregnant_women": False}
UNEVEN_WORK = {"co_household_has_self_employment_seasonal_or_commission_income": True}
IN_CHIP = {"co_person_is_enrolled_in_chip": True}
NEWBORN = {"person_deemed_eligible_in_this_state_as_newborn_to_medicaid_or_chip_eligible_pregnant_woman": True}
CLAIMED_BY_PARENT_ELSEWHERE = {"medicaid_applicant_is_described_in_paragraph_f_2_iii": True}
ELSEWHERE = {"household_row_candidate_lives_with_applicant": False}
AFTER_BIRTH = {"co_pregnancy_ended_in_the_last_12_months": True}
TURNS = {"co_person_turns_1_19_26_or_65_in_this_month": True}
IN_AN_INSTITUTION = {"co_person_lives_in_a_public_institution_or_an_institution_for_mental_diseases": True}
STATE_JOB = {"co_family_could_have_state_employee_coverage": True}
STATE_JOB_TEST_MET = {**STATE_JOB, "co_state_found_that_the_agency_meets_the_contribution_test": True}
PLAN = {"covered_under_group_health_plan": True}
ONLY_COBRA = {**PLAN, "co_other_coverage_is_only_cobra": True}
ANOTHER_GROUP = {"co_person_may_have_coverage_that_this_program_leaves_out": True}
NO_DECLARATION = {**UNVERIFIED, "citizenship_declaration_made_by_individual_or_permitted_declarant": False}
SSI = {
    "person_receives_ssi_title_xvi": True,
    "person_is_aged_blind_or_disabled": True,
    "person_is_receiving_or_deemed_receiving_ssi": True,
}
EXAMINED_FOR_A_DISABILITY = {"medicaid_eligibility_is_being_determined_on_basis_of_blindness_or_disability": True}
NOT_DECLARED = {"noncitizen_declaration_of_satisfactory_immigration_status_made": False}
# Not lawfully here, and says so.
NO_STATUS = {
    **NO_DECLARATION,
    "person_is_citizen_or_national_of_united_states": False,
    "person_meets_chip_immigration_requirement": False,
}
DACA = {**NO_STATUS, "noncitizen_declaration_of_satisfactory_immigration_status_made": True}

HOUSEHOLDS = {
    # 435.119(b)(5): 133%. Highest limit open to her, so 138%: 15,960 x 1.38 / 12 = 1,835.40.
    "adult_at_138_percent": Household(_medicaid(ADULT), income="1835.40"),
    "adult_one_cent_more": Household({VALID}, income="1835.41"),
    # 1,200 x 12 / 21,640 = 66.5%. 435.110: 68%. The child has no coverage yet, so
    # 435.119(c)(1) closes the adult group to her.
    "mother_at_67_percent": _parent(_medicaid(PARENT), "1200"),
    # 435.118: 142%.
    "her_child": Household(_medicaid(CHILD), age=8, size=2, members=(Member("parent", 35, "1200"),)),
    # 2,400 x 12 / 21,640 = 133.1%. The child has Medicaid, so the adult group is
    # open and its limit is 138%.
    "mother_at_133_percent_child_covered": _parent(_medicaid(ADULT), "2400", **CHILD_COVERED),
    "her_covered_child": Household(_medicaid(CHILD), age=8, size=2, members=(Member("parent", 35, "2400"),)),
    # 435.119(c)(1): no adult group. 133.1% is above 73% for parents.
    "mother_at_133_percent_child_not_covered": _parent({VALID}, "2400"),
    # 435.118: 142%, with the 5 points 147%: 27,320 x 1.47 / 12 = 3,346.70.
    "child_at_147_percent": _child_with_parents(_medicaid(CHILD), "3346.70"),
    # Above Medicaid, so CHIP: 42 USC 1397jj(b)(1)(C).
    "child_one_cent_more": _child_with_parents({VALID, CHIP_CHILD}, "3346.71"),
    # 4,553 x 12 / 27,320 = 200%. CHIP only without other insurance: 1397jj(b)(1)(C).
    "child_at_200_percent": _child_with_parents({VALID, CHIP_CHILD}, "4553"),
    "child_at_200_percent_employer_plan": _child_with_parents(
        {VALID}, "4553", facts={"covered_under_group_health_plan": True}
    ),
    "child_at_200_percent_own_insurance": _child_with_parents(
        {VALID}, "4553", facts={"covered_under_health_insurance_coverage": True}
    ),
    # 260% and once more 5 points for title XXI: 265%. 6,010: 264.0%. 6,060: 266.2%.
    "child_at_264_percent": _child_with_parents({VALID, CHIP_CHILD}, "6010"),
    "child_at_266_percent": _child_with_parents({VALID}, "6060"),
    # The limit itself: 27,320 x 2.65 / 12 = 6,033.17 (rounded up).
    "child_just_under_265_percent": _child_with_parents({VALID, CHIP_CHILD}, "6033.16"),
    "child_just_over_265_percent": _child_with_parents({VALID}, "6033.17"),
    # Expecting one child, so a family of two: 435.603(b). 435.116: 195%, with the
    # 5 points 200%. 3,570 x 12 / 21,640 = 198.0%.
    "pregnant_at_198_percent": Household(_medicaid(PREGNANCY), age=28, size=2, income="3570", facts=PREGNANT),
    # 4,725 x 12 / 21,640 = 262.0%. CHIP: 2505-3 110.1.F says 260%, and 150.2 with
    # 8.100.4.D.1.a takes the 5 points off.
    "pregnant_at_262_percent": Household({VALID, CHIP_PREGNANCY}, age=28, size=2, income="4725", facts=PREGNANT),
    # Green card for two years: the five-year bar, 435.406(a)(2). He meets the
    # income test, so the answer before status holds.
    "green_card_2_years": Household({VALID, ADULT, BEFORE_STATUS}, income="1330", facts=GREEN_CARD_2_YEARS),
    "green_card_6_years": Household(_medicaid(ADULT), income="1330", facts=GREEN_CARD),
    # 1396b(v)(5), from October 1, 2026: a refugee is not on the list.
    "refugee": Household({VALID, ADULT, BEFORE_STATUS}, income="1330", facts=FOREIGN),
    # 1396b(v)(4)(A)(ii): the State's option for children sets the bar aside.
    # 3,000 x 12 / 27,320 = 131.8%.
    "child_green_card_2_years": _child_with_parents(_medicaid(CHILD), "3000", facts=GREEN_CARD_2_YEARS),
    # February 2027. The caller says that Colorado doesn't ask him for work in this month,
    # for one because he is exempt: 42 USC 1396a(xx)(9). The next case is without that.
    # 900 x 12 / 15,960 = 67.7%, with the 2026 amount.
    "adult_february_2027_work_test_does_not_apply_to_him": Household(
        _medicaid(ADULT),
        age=45,
        income="900",
        month=("2027-02-01", "2027-02-28"),
        facts={"co_work_test_applies_to_this_person_in_this_month": False},
    ),
    # Barred from the adult group by 435.119(c)(1), so 68% is her highest limit and
    # carries the 5 points: 73%. 21,640 x 0.73 / 12 = 1,316.43 (rounded down).
    "mother_at_73_percent_child_not_covered": _parent(_medicaid(PARENT), "1316.43"),
    # One cent more: above her limit, and below 100% under the tax credit rule. Then
    # 435.603(i) and 8.100.4.C.5 use the income under that rule, and no join does.
    "mother_one_cent_more_child_not_covered": _parent({VALID, MEDICAID_OPEN, TAX_CREDIT}, "1316.44"),
    # Medicare closes the adult group too: 435.119(b)(3). 1,260 x 12 / 21,640 = 69.9%.
    "father_with_medicare_at_70_percent": _parent(
        _medicaid(PARENT),
        "1260",
        **CHILD_COVERED,
        **MEDICARE,
    ),
    # The same income with the adult group open: the 5 points sit on 133%, not on
    # 68%, so he isn't in the parent group but in the adult group.
    "father_without_medicare_at_70_percent": _parent(_medicaid(ADULT), "1260", **CHILD_COVERED),
    # So does enrollment in another mandatory group: 435.119(b)(4). He works and keeps
    # Medicaid under section 1619(b), 435.120.
    "father_in_the_ssi_group_at_70_percent": _parent(
        _medicaid(PARENT),
        "1260",
        **CHILD_COVERED,
        medicaid_applicant_is_eligible_and_enrolled_for_mandatory_medicaid=True,
        person_is_aged_blind_or_disabled=True,
        person_is_in_section_1619_b_status=True,
    ),
    # A married couple with a joint return: both incomes count, 435.603(f)(1), (4).
    # 21,640 x 1.38 / 12 = 2,488.60 = 1,500 + 988.60.
    "couple_two_earners_at_138_percent": Household(
        _medicaid(ADULT), age=50, size=2, income="1500", members=(Member("spouse", 48, "988.60"),)
    ),
    "couple_two_earners_one_cent_more": Household(
        {VALID}, age=50, size=2, income="1500", members=(Member("spouse", 48, "988.61"),)
    ),
    # 22, claimed by the grandmother: 435.603(f)(2)(i), so the household is what
    # (f)(3) says, only he. Her 6,000 doesn't count. 1,000 x 12 / 15,960 = 75.2%.
    "grandson_claimed_by_grandmother": Household(
        _medicaid(ADULT),
        age=22,
        income="1000",
        dependent=True,
        members=(Member("other", 70, "6000"),),
        facts={"medicaid_applicant_is_described_in_paragraph_f_2_i": True},
    ),
    # Medicaid ends at 200% for her: 21,640 x 2 / 12 = 3,606.67 (rounded up). CHIP
    # for pregnancy starts there, 1397ll(d)(2)(B).
    "pregnant_just_under_200_percent": Household(
        _medicaid(PREGNANCY), age=28, size=2, income="3606.66", facts=PREGNANT
    ),
    "pregnant_just_over_200_percent": Household(
        {VALID, CHIP_PREGNANCY}, age=28, size=2, income="3606.67", facts=PREGNANT
    ),
    # Other insurance shuts her out too: 1397ll(d)(2)(C).
    "pregnant_at_231_percent_employer_plan": Household(
        {VALID}, age=28, size=2, income="4166", facts={**PREGNANT, "covered_under_group_health_plan": True}
    ),
    # The limit itself: 21,640 x 2.65 / 12 = 4,778.83 (rounded down). 4,785: 265.3%.
    "pregnant_just_under_265_percent": Household(
        {VALID, CHIP_PREGNANCY}, age=28, size=2, income="4778.83", facts=PREGNANT
    ),
    "pregnant_at_265_3_percent": Household({VALID}, age=28, size=2, income="4785", facts=PREGNANT),
    # 17 and pregnant, two parents, one child expected: four. 7,205 x 12 / 33,000 =
    # 262.0%. In CHIP as a child. 2505-3 50.19 and 110.1.A: a pregnant "woman" is 19
    # or older. 6,325: 230.0%.
    "pregnant_at_17_at_262_percent": Household(
        {VALID, CHIP_CHILD},
        age=17,
        size=4,
        members=(Member("parent", 40, "7205"), Member("parent", 41)),
        facts=PREGNANT,
    ),
    "pregnant_at_17_at_230_percent": Household(
        {VALID, CHIP_CHILD},
        age=17,
        size=4,
        members=(Member("parent", 40, "6325"), Member("parent", 41)),
        facts=PREGNANT,
    ),
    "pregnant_at_19_at_230_percent": Household(
        {VALID, CHIP_PREGNANCY}, age=19, size=2, income="4148", facts=PREGNANT
    ),
    # Pregnant, green card for two years: 1396b(v)(4)(A)(i), and only if the State
    # took the option. 3,000 x 12 / 21,640 = 166.4%.
    "pregnant_green_card_2_years": Household(
        _medicaid(PREGNANCY), age=28, size=2, income="3000", facts={**PREGNANT, **GREEN_CARD_2_YEARS}
    ),
    "pregnant_green_card_2_years_no_state_option": Household(
        # CHIP may cover the child before birth: State plan CO-24-0040.
        {VALID, PREGNANCY, BEFORE_STATUS, CHIP_OPEN, BEFORE_BIRTH},
        age=28,
        size=2,
        income="3000",
        facts={
            **PREGNANT,
            **GREEN_CARD_2_YEARS,
            **NO_PREGNANCY_OPTION,
            "person_meets_chip_immigration_requirement": False,
        },
    ),
    # 1396b(v)(5)(B)(iv): Compact of Free Association. (iii): Cuban and Haitian entrants.
    "compact_citizen": Household(
        _medicaid(ADULT),
        income="1330",
        facts={**FOREIGN, "individual_lawfully_resides_in_united_states_under_compact_of_free_association": True},
    ),
    "haitian_entrant": Household(
        _medicaid(ADULT), income="1330", facts={**FOREIGN, "alien_has_cuban_and_haitian_entrant_status": True}
    ),
    # 1396b(v)(5)(A) also asks citizens for residence in the United States.
    "citizen_who_lives_abroad": Household(
        {VALID, ADULT, BEFORE_STATUS},
        income="1330",
        facts=ABROAD,
    ),
    # 435.120: SSI decides, without an income test here. 435.603(j)(2) takes a person
    # of 66 out of the income rules, and SSI needs no income test.
    "ssi_at_66": Household(
        {VALID, BEFORE_STATUS, MEDICAID},
        age=66,
        income="900",
        facts={**SSI, "age_is_condition_of_medicaid_eligibility": True},
    ),
    # 435.150: under 26, no income test. 4,000 x 12 / 15,960 = 300.8%.
    "former_foster_youth_of_24": Household(
        {VALID, BEFORE_STATUS, MEDICAID}, age=24, income="4000", facts=FOSTER_CARE
    ),
    "former_foster_youth_of_26": Household({VALID}, age=26, income="4000", facts=FOSTER_CARE),
    # Enrolled already, less income earlier in the year: 3,000 this month (225.6%), 20,000 this year
    # (125.3%). 435.603(h)(2) lets the State choose.
    "enrolled_state_counts_the_year": Household(
        _medicaid(ADULT), income="3000", year_income="20000", facts={**ENROLLED, **YEARLY}
    ),
    "enrolled_state_counts_the_month": Household(
        {VALID}, income="3000", year_income="20000", facts={**ENROLLED, **MONTHLY}
    ),
    # A child of 8 whose mother is pregnant. 8.100.4.E.2: the mother counts as herself and the
    # children she expects. With one child four, 3,500 x 12 / 33,000 = 127.3%.
    "child_whose_mother_expects_a_child": _child_with_parents(_medicaid(CHILD), "3500", size=4),
    # 5,000 x 12 / 33,000 = 181.8%.
    "child_at_182_percent_whose_mother_expects_a_child": _child_with_parents(
        {VALID, CHIP_CHILD}, "5000", size=4
    ),
    # 1397jj(b)(2)(A), 2505-3 120.1.C: an inmate of a public institution.
    "child_in_a_public_institution": _child_with_parents(
        {VALID}, "4553", facts=IN_AN_INSTITUTION
    ),
    # Nobody's limit is open to an adult of 66 without SSI. 1,500 x 12 / 15,960 = 112.8%.
    # 8.100.6 has groups for people of 65 and older, and they aren't here. 665: 50.0%.
    "adult_of_66": Household({VALID, MEDICAID_OPEN, LEFT_OUT}, age=66, income="1500"),
    "adult_of_66_at_50_percent": Household({VALID, MEDICAID_OPEN, LEFT_OUT}, age=66, income="665"),
    #
    # Proof of citizenship and status.
    #
    # 435.406(a)(1)(iii)(A), 8.100.3.H.1.b.ii: a citizen with SSI needn't prove it. SSI
    # doesn't count as income (8.100.4.C.1.d.v).
    "citizen_with_ssi_not_verified": Household(
        {VALID, BEFORE_STATUS, MEDICAID},
        age=40,
        facts={
            **UNVERIFIED,
            **SSI,
            "medicaid_applicant_is_eligible_and_enrolled_for_mandatory_medicaid": True,
        },
    ),
    # (B): nor does a citizen with Medicare.
    "father_with_medicare_not_verified": _parent(
        _medicaid(PARENT), "1260", **CHILD_COVERED, **MEDICARE, **UNVERIFIED
    ),
    # 435.956(a)(5)(ii): no refusal during the time to prove it, 90 days in 8.100.3.H.9.b.
    # Then no. Nothing here says which. 1,000 x 12 / 15,960 = 75.2%.
    "citizen_not_verified": Household(
        {VALID, ADULT, BEFORE_STATUS, MEDICAID_OPEN, UNVERIFIED_STATUS}, income="1000", facts=UNVERIFIED
    ),
    # 435.406(a)(1)(i) wants the declaration, and 435.956(b)(1) gives time only to those
    # who made one.
    "citizen_without_a_declaration": Household(
        {VALID, ADULT, BEFORE_STATUS},
        income="1000",
        facts=NO_DECLARATION,
    ),
    "green_card_6_years_not_verified": Household(
        {VALID, ADULT, BEFORE_STATUS, MEDICAID_OPEN, UNVERIFIED_STATUS},
        income="1330",
        facts={**GREEN_CARD, **UNVERIFIED_FOREIGN},
    ),
    # The exemptions are for citizens: 435.406(a)(1)(iii) stands under paragraph (a)(1). Disability
    # benefits also show a group that isn't here.
    "green_card_6_years_with_disability_benefits_not_verified": Household(
        {VALID, ADULT, BEFORE_STATUS, MEDICAID_OPEN, UNVERIFIED_STATUS, LEFT_OUT},
        income="1330",
        facts={
            **GREEN_CARD,
            **UNVERIFIED_FOREIGN,
            "person_receives_disability_insurance_or_monthly_disability_based_benefits": True,
        },
    ),
    # Proof wouldn't help a refugee or somebody within the five years: 1396b(v)(5), 435.406(a)(2).
    "refugee_not_verified": Household(
        {VALID, ADULT, BEFORE_STATUS}, income="1330", facts={**FOREIGN, **UNVERIFIED_FOREIGN}
    ),
    "green_card_2_years_not_verified": Household(
        {VALID, ADULT, BEFORE_STATUS}, income="1330", facts={**GREEN_CARD_2_YEARS, **UNVERIFIED_FOREIGN}
    ),
    # 435.406(c), 1396b(v)(4)(C): the State's option sets the five years aside, not the
    # proof. 166.4%.
    # If the proof fails, CHIP may cover the child before birth: State plan CO-24-0040.
    "pregnant_green_card_2_years_not_verified": Household(
        {VALID, PREGNANCY, BEFORE_STATUS, MEDICAID_OPEN, UNVERIFIED_STATUS, CHIP_OPEN, BEFORE_BIRTH},
        age=28,
        size=2,
        income="3000",
        facts={**PREGNANT, **GREEN_CARD_2_YEARS, **UNVERIFIED_FOREIGN},
    ),
    # 2,277 x 12 / 27,320 = 100.0%. Medicaid is open. CHIP is no either way: 2505-3
    # 110.1.E wants more than 142%, and 457.350(d)(2) finds such a child ineligible.
    "child_at_100_percent_not_verified": _child_with_parents(
        {VALID, CHILD, BEFORE_STATUS, MEDICAID_OPEN, UNVERIFIED_STATUS}, "2277", facts=UNVERIFIED
    ),
    # 200%: too much for Medicaid. 457.380(b)(1)(ii) gives the same time for CHIP.
    "child_at_200_percent_not_verified": _child_with_parents(
        {VALID, CHIP_OPEN, UNVERIFIED_STATUS}, "4553", facts=UNVERIFIED
    ),
    # 457.380(b)(1): people with Medicare are free from proof for Medicaid, not for CHIP. A child
    # with Medicare may also be in a disability group.
    "child_at_200_percent_with_medicare_not_verified": _child_with_parents(
        {VALID, MEDICAID_OPEN, CHIP_OPEN, LEFT_OUT, UNVERIFIED_STATUS}, "4553", facts={**UNVERIFIED, **MEDICARE}
    ),
    # 1397ll(d)(2)(B), 2505-3 110.1.F: CHIP for pregnancy wants more than 195%. 166.4%, refused by
    # Medicaid for the five years alone. The child before birth may be covered: CO-24-0040.
    "pregnant_within_medicaid_income_five_year_bar": Household(
        {VALID, PREGNANCY, BEFORE_STATUS, CHIP_OPEN, BEFORE_BIRTH},
        age=28,
        size=2,
        income="3000",
        facts={**PREGNANT, **GREEN_CARD_2_YEARS, **NO_PREGNANCY_OPTION},
    ),
    # 435.150 has no income test, so 457.350(e)(2) keeps CHIP possible for her. 4,148 x 12 /
    # 21,640 = 230.0%. Medicaid if she proves her citizenship in time, so both are open.
    "former_foster_youth_of_22_pregnant_not_verified": Household(
        {VALID, BEFORE_STATUS, MEDICAID_OPEN, CHIP_OPEN, UNVERIFIED_STATUS},
        age=22,
        size=2,
        income="4148",
        facts={**PREGNANT, **FOSTER_CARE, **UNVERIFIED},
    ),
    # 1397gg(e)(1)(R): the residence rule of 1396b(v)(5)(A) holds for CHIP too.
    "child_at_200_percent_who_lives_abroad": _child_with_parents({VALID}, "4553", facts=ABROAD),
    #
    # Coverage that goes on.
    #
    # 435.926(c), (d), 8.100.3.Q.1.a: 12 months "without regard to changes in income".
    # In Medicaid since a month with less income, now 200%. If it goes on, there is no CHIP.
    "child_in_medicaid_now_at_200_percent": _child_with_parents(
        {VALID, MEDICAID_OPEN, CHIP_OPEN, CONTINUOUS}, "4553", facts={**ENROLLED, **MONTHLY}
    ),
    # 6,100 x 12 / 27,320 = 267.9%: no CHIP either way.
    "child_in_medicaid_now_at_268_percent": _child_with_parents(
        {VALID, MEDICAID_OPEN, CONTINUOUS}, "6100", facts={**ENROLLED, **MONTHLY}
    ),
    # 8.100.4.G.5: to the end of the 12th month after the pregnancy. 5,000 x 12 / 21,640 = 277.3%.
    "pregnant_in_medicaid_now_at_277_percent": Household(
        {VALID, MEDICAID_OPEN, CONTINUOUS},
        age=28,
        size=2,
        income="5000",
        facts={**PREGNANT, **ENROLLED, **MONTHLY},
    ),
    # An adult has no such months: 435.926(b)(1). 1,900 x 12 / 15,960 = 142.9%.
    "adult_in_medicaid_now_at_143_percent": Household({VALID}, income="1900", facts={**ENROLLED, **MONTHLY}),
    # 457.342, 2505-3 430.2: the same for a child in CHIP.
    "child_in_chip_now_at_268_percent": _child_with_parents({VALID, CHIP_OPEN, CONTINUOUS}, "6100", facts=IN_CHIP),
    # 2505-3 440.4.B: other coverage ends CHIP "at renewal", so not before.
    "child_in_chip_now_with_employer_plan": _child_with_parents(
        {VALID, CHIP_OPEN, CONTINUOUS}, "4553", facts={**IN_CHIP, "covered_under_group_health_plan": True}
    ),
    # 2505-3 430.2.A.i: with less income the child may move to Medicaid.
    "child_in_chip_now_at_100_percent": _child_with_parents(_medicaid(CHILD), "2277", facts=IN_CHIP),
    "child_in_chip_now_at_200_percent": _child_with_parents({VALID, CHIP_CHILD}, "4553", facts=IN_CHIP),
    # 2505-3 430.3: "12 months after the birth". A mother, no longer pregnant, 230.0%.
    "mother_in_chip_after_a_birth": _parent(
        {VALID, MEDICAID_OPEN, CHIP_OPEN, AFTER_PREGNANCY, CONTINUOUS},
        "4148",
        **CHILD_COVERED,
        **IN_CHIP,
        **AFTER_BIRTH,
    ),
    #
    # Income by the year.
    #
    # 8.100.4.C.4.a: too much in the month (225.6%), so seasonal earnings count by the year.
    "seasonal_worker_at_226_percent_in_the_month": Household(
        {VALID, MEDICAID_OPEN, YEARLY_INCOME}, income="3000", year_income="20000", facts=UNEVEN_WORK
    ),
    # 300.8%. The year may bring Medicaid, but CHIP is for children and pregnant women: 2505-3 110.1.
    "seasonal_worker_at_300_percent_in_the_month": Household(
        {VALID, MEDICAID_OPEN, YEARLY_INCOME}, income="4000", facts=UNEVEN_WORK
    ),
    # The same amounts from an ordinary job: only the month counts, 435.603(h)(1) and
    # 8.100.4.C.4.
    "employee_at_226_percent_in_the_month": Household({VALID}, income="3000", year_income="20000"),
    # Within the limit in the month: no second look.
    "seasonal_worker_at_100_percent_in_the_month": Household(
        _medicaid(ADULT), income="1330", year_income="40000", facts=UNEVEN_WORK
    ),
    # 200%: CHIP by the month, perhaps Medicaid by the year. 2505-3 150.1 counts in the same way.
    "child_of_a_seasonal_worker_at_200_percent": _child_with_parents(
        {VALID, MEDICAID_OPEN, CHIP_OPEN, YEARLY_INCOME}, "4553", facts=UNEVEN_WORK
    ),
    # 6,150 x 12 / 27,320 = 270.1%: nothing by the month, perhaps CHIP or Medicaid by the year.
    "child_of_a_seasonal_worker_at_270_percent": _child_with_parents(
        {VALID, MEDICAID_OPEN, CHIP_OPEN, YEARLY_INCOME}, "6150", facts=UNEVEN_WORK
    ),
    # The same with a green card for two years: 1396b(v)(4)(A)(ii) sets the five years aside.
    "child_with_a_green_card_of_a_seasonal_worker_at_200_percent": _child_with_parents(
        {VALID, MEDICAID_OPEN, CHIP_OPEN, YEARLY_INCOME}, "4553", facts={**UNEVEN_WORK, **GREEN_CARD_2_YEARS}
    ),
    "child_with_a_green_card_at_200_percent_and_90_under_the_tax_credit_rule": _child_with_parents(
        {VALID, MEDICAID_OPEN, CHIP_OPEN, TAX_CREDIT},
        "4553",
        facts={**GREEN_CARD_2_YEARS, "medicaid_household_income_under_26_cfr_1_36b_1_e_as_fpl_ratio": Decimal("0.9")},
    ),
    # 5,000 x 12 / 21,640 = 277.3%. By the year she may be in either.
    "pregnant_seasonal_worker_at_277_percent": Household(
        {VALID, MEDICAID_OPEN, CHIP_OPEN, YEARLY_INCOME},
        age=28,
        size=2,
        income="5000",
        facts={**PREGNANT, **UNEVEN_WORK},
    ),
    # With an employer's plan only Medicaid can still take the child: 1397jj(b)(1)(C). 270.1%.
    "child_of_a_seasonal_worker_with_employer_plan": _child_with_parents(
        {VALID, MEDICAID_OPEN, YEARLY_INCOME}, "6150", facts={**UNEVEN_WORK, **PLAN}
    ),
    # A status that neither program takes, whatever the year brings: 2505-3 110.1.B.5.f.
    "teenager_with_daca_of_a_seasonal_worker": _child_with_parents(
        {VALID}, "6150", age=18, facts={**DACA, **UNEVEN_WORK}
    ),
    # A refugee adult gets nothing by any income: 1396b(v)(5).
    "refugee_with_seasonal_work": Household(
        {VALID}, income="3000", year_income="20000", facts={**FOREIGN, **UNEVEN_WORK}
    ),
    # 435.603(i), 8.100.4.C.5: 200% in the month, 90% under the tax credit rule. Medicaid if
    # that rule is used, and then no CHIP.
    "child_at_200_percent_and_90_under_the_tax_credit_rule": _child_with_parents(
        {VALID, MEDICAID_OPEN, CHIP_OPEN, TAX_CREDIT},
        "4553",
        facts={"medicaid_household_income_under_26_cfr_1_36b_1_e_as_fpl_ratio": Decimal("0.9")},
    ),
    # Nor does the tax credit rule help a refugee: 1396b(v)(5). 225.6%.
    "refugee_at_226_percent_and_90_under_the_tax_credit_rule": Household(
        {VALID},
        income="3000",
        facts={**FOREIGN, "medicaid_household_income_under_26_cfr_1_36b_1_e_as_fpl_ratio": Decimal("0.9")},
    ),
    # With an employer's plan there is no CHIP by any income: 1397jj(b)(1)(C).
    "child_with_employer_plan_and_90_under_the_tax_credit_rule": _child_with_parents(
        {VALID, MEDICAID_OPEN, TAX_CREDIT},
        "4553",
        facts={**PLAN, "medicaid_household_income_under_26_cfr_1_36b_1_e_as_fpl_ratio": Decimal("0.9")},
    ),
    #
    # Birthdays. The caller says that the birthday is in this month. Then the age before it
    # counts, whichever of the two ages is typed in.
    #
    # 8.100.4.G.2.a: Medicaid "through the end of the month in which they turn 19".
    "turns_19_this_month_typed_18_at_147_percent": _child_with_parents(
        _medicaid(CHILD), "3346.70", age=18, facts=TURNS
    ),
    "turns_19_this_month_typed_19_at_147_percent": _child_with_parents(
        _medicaid(CHILD), "3346.70", age=19, dependent=True, facts=TURNS
    ),
    # 2505-3 110.1.A says "less than 19" and nothing about the month.
    "turns_19_this_month_typed_18_at_200_percent": _child_with_parents(
        {VALID, CHIP_OPEN, BIRTHDAY}, "4553", age=18, facts=TURNS
    ),
    "turns_19_this_month_typed_19_at_200_percent": _child_with_parents(
        {VALID, CHIP_OPEN, BIRTHDAY}, "4553", age=19, dependent=True, facts=TURNS
    ),
    # He files no return and nobody claims him. 435.603(f)(3)(iii): his parents (6,000,
    # 263.5%) count until he is 19, and then he is a household of one without income.
    # 8.100.4.G.1: who qualifies "at any time during a calendar month" has all of it.
    "turns_19_this_month_on_no_tax_return": _child_with_parents(
        {VALID, MEDICAID_OPEN, CHIP_OPEN, BIRTHDAY}, "6000", age=18, dependent=False, files=False, facts=TURNS
    ),
    # The parents earn 8,000, 351.4%: too much for CHIP until 19, and too old for it from then on.
    "turns_19_this_month_on_no_tax_return_at_351_percent": _child_with_parents(
        {VALID, MEDICAID_OPEN, BIRTHDAY}, "8000", age=18, dependent=False, files=False, facts=TURNS
    ),
    # He lives abroad: no State, no Medicaid, no CHIP, before the birthday and after it.
    "turns_19_this_month_on_no_tax_return_abroad": _child_with_parents(
        {VALID}, "6000", age=18, dependent=False, files=False, facts={**TURNS, **ABROAD}
    ),
    # He lives alone, on a tax return of his own, so he has one household all month:
    # 435.603(f)(1). 2,660: 200%. Medicaid is a plain no, and only CHIP's rule on the month is open.
    "turns_19_this_month_on_a_tax_return_of_his_own": Household(
        {VALID, CHIP_OPEN, BIRTHDAY},
        age=18,
        income="2660",
        dependent=False,
        facts=TURNS,
        self_row={
            "household_row_candidate_is_in_household_of_natural_adopted_or_step_parent": False,
            "household_row_candidate_expected_required_to_file_return_under_6012_a_1": True,
        },
    ),
    # 8.100.1, Adult MAGI: "through the end of the month that the individual turns 65".
    "turns_65_this_month_typed_64": Household(_medicaid(ADULT), age=64, income="1330", facts=TURNS),
    "turns_65_this_month_typed_65": Household(_medicaid(ADULT), age=65, income="1330", facts=TURNS),
    # From 65 the groups of 8.100.6 are open to him, and they aren't here. 142.9%.
    "turns_65_this_month_at_143_percent": Household(
        {VALID, MEDICAID_OPEN, LEFT_OUT}, age=64, income="1900", facts=TURNS
    ),
    # 8.100.4.H.2: "until the end of the month of the individual's 26th birthday".
    "former_foster_youth_turns_26_this_month_typed_25": Household(
        {VALID, BEFORE_STATUS, MEDICAID}, age=25, income="4000", facts={**FOSTER_CARE, **TURNS}
    ),
    "former_foster_youth_turns_26_this_month_typed_26": Household(
        {VALID, BEFORE_STATUS, MEDICAID}, age=26, income="4000", facts={**FOSTER_CARE, **TURNS}
    ),
    #
    # Two children, 5 and 12. 435.119(c)(1), 8.100.4.G.4.a: each needs coverage. 2,800 x
    # 12 / 27,320 = 123.0%. The child of 5 has Medicaid, the child of 12 nothing. The child of 12
    # is away at school and still lives with her: 8.100.4.G.3.a.iii.
    "mother_of_two_one_child_not_covered": _parent(
        {VALID}, "2800", size=3, members=(Member("child", 5), Member("child", 12)), **CHILD_COVERED
    ),
    # One has Medicaid, the other an employer's plan.
    "mother_of_two_both_covered": _parent(
        _medicaid(ADULT),
        "2800",
        size=3,
        members=(Member("child", 5), Member("child", 12)),
        co_number_of_those_children_with_coverage=2,
    ),
    # 435.4, caretaker relative (1) and (2): a stepfather is one, and so is the "spouse of such
    # parent". So 435.119(c)(1) binds him too. 2,504 x 12 / 27,320 = 110.0%.
    "stepfather_of_a_child_without_coverage": _stepfather({VALID}, "2504"),
    "stepfather_of_a_covered_child": _stepfather(_medicaid(ADULT), "2504", **CHILD_COVERED),
    # 8.100.1: a dependent child is under 18, or 18 and in school. Her daughter of 18 is out of
    # school and without coverage, so 435.119(c)(1) doesn't bind the mother. 133.1%.
    "mother_of_a_daughter_of_18_out_of_school": Household(
        _medicaid(ADULT), age=45, size=2, income="2400", members=(Member("child", 18),)
    ),
    # He claims his son, who lives with the mother: not a child "living with" him, 435.119(c)(1).
    "father_of_a_child_who_lives_elsewhere": Household(
        _medicaid(ADULT), age=45, size=2, income="2400", members=(Member("child", 8, facts=ELSEWHERE),)
    ),
    # A grandmother of 66 who brings up her covered grandchild. Too old for the adult group, so 68%
    # is her highest limit and carries the 5 points. 69.9%.
    "grandmother_of_66_at_70_percent": _with(_parent(_medicaid(PARENT), "1260", **CHILD_COVERED), age=66),
    # 900 x 12 / 21,640 = 49.9%. 8.100.4.G.4: the adult group takes parents "whose income
    # exceeds" the parent limit.
    "mother_at_50_percent_child_covered": _parent(_medicaid(PARENT), "900", **CHILD_COVERED),
    # A girl of 8 lives with her mother (1,500). Her father, who lives elsewhere (6,000), claims
    # her. 435.603(f)(2)(iii), 8.100.4.E.1.c.iii: only who lives with her counts. 1,500 x 12 /
    # 21,640 = 83.2%.
    "child_claimed_by_a_parent_elsewhere": Household(
        _medicaid(CHILD),
        age=8,
        size=2,
        members=(Member("parent", 35, "1500"), Member("parent", 36, "6000", ELSEWHERE)),
        facts=CLAIMED_BY_PARENT_ELSEWHERE,
    ),
    #
    # Medicaid groups that aren't here.
    #
    # 8.100.4.G.5: "through the last day of the 12th month following the date the pregnancy
    # ends". 230.0%. 1397ll(d)(2)(A): the same months in CHIP.
    "mother_after_a_birth": _parent(
        {VALID, MEDICAID_OPEN, CHIP_OPEN, AFTER_PREGNANCY}, "4148", **CHILD_COVERED, **AFTER_BIRTH
    ),
    # 66.5%, 5 months after a birth: the parent group, whatever comes after a pregnancy.
    "mother_after_a_birth_at_67_percent": _parent(_medicaid(PARENT), "1200", **CHILD_COVERED, **AFTER_BIRTH),
    # A green card for two years, a birth on Medicaid on October 20, now 230.0%. 1396b(v)(4)(A)(i)
    # covers "the 60-day period beginning on the last day of the pregnancy", 8.100.4.G.5 the 12
    # months. She is enrolled as a parent as well: 8.100.4.I.
    "green_card_2_years_after_a_birth_on_medicaid": _parent(
        {VALID, MEDICAID_OPEN, CHIP_OPEN, AFTER_PREGNANCY, CONTINUOUS, LEFT_OUT},
        "4148",
        members=(Member("child", 0),),
        **CHILD_COVERED,
        **ENROLLED,
        **MONTHLY,
        **GREEN_CARD_2_YEARS,
        **AFTER_BIRTH,
    ),
    # The same woman with less income, 133.1%: the adult group holds and the five years bar it
    # (435.406(a)(2)(ii)), but not in the 60 days. Nothing here counts the days.
    "green_card_2_years_after_a_birth_at_133_percent": _parent(
        {VALID, ADULT, BEFORE_STATUS, MEDICAID_OPEN, CHIP_OPEN, AFTER_PREGNANCY},
        "2400",
        members=(Member("child", 0),),
        **CHILD_COVERED,
        **GREEN_CARD_2_YEARS,
        **AFTER_BIRTH,
    ),
    # A year later the five years count again.
    "green_card_2_years_mother_at_133_percent": _parent(
        {VALID, ADULT, BEFORE_STATUS}, "2400", **CHILD_COVERED, **GREEN_CARD_2_YEARS
    ),
    # 435.117, 8.100.4.G.7, 2505-3 430.5: a year of coverage after birth. 6,830 x 12 / 27,320 = 300%.
    "newborn_of_a_covered_mother_at_300_percent": _child_with_parents(
        {VALID, MEDICAID_OPEN, CHIP_OPEN, LEFT_OUT}, "6830", age=0, facts=NEWBORN
    ),
    # Born in Colorado to a mother on Medicaid, reported by the hospital. 435.117(b)(1): covered
    # "without application", and (3): "regardless of changes in circumstances". So neither a
    # declaration nor proof nor income counts.
    "newborn_at_300_percent_without_declaration_or_proof": _child_with_parents(
        {VALID, MEDICAID_OPEN, CHIP_OPEN, LEFT_OUT}, "6830", age=0, facts={**NEWBORN, **NO_DECLARATION}
    ),
    # 100.0%: Medicaid as a child, whatever the mother had.
    "newborn_of_a_covered_mother_at_100_percent": _child_with_parents(_medicaid(CHILD), "2277", age=0, facts=NEWBORN),
    # 435.117(b)(2)(i): a State may take over a newborn covered in another State.
    "newborn_covered_in_another_state_at_300_percent": _child_with_parents(
        {VALID, MEDICAID_OPEN, CHIP_OPEN, LEFT_OUT}, "6830", age=0, facts={NO_PROOF_NEEDED[-1]: True}
    ),
    # 435.117(b): "until the child's first birthday", and 8.100.4.G.1 gives the whole month.
    "newborn_turns_1_this_month_at_300_percent": _child_with_parents(
        {VALID, MEDICAID_OPEN, CHIP_OPEN, LEFT_OUT}, "6830", age=1, facts={**NEWBORN, **TURNS}
    ),
    # The year is over at 2. The same fact still frees the child from proof.
    "child_of_2_once_a_covered_newborn_at_300_percent": _child_with_parents({VALID}, "6830", age=2, facts=NEWBORN),
    # 435.150(b)(3) wants foster care and Medicaid at 18. She had only the first. 435.150(c) and
    # 8.100.4.H.1.g have more groups. 300.8%.
    "foster_care_at_18_without_medicaid_at_18": Household(
        {VALID, MEDICAID_OPEN, LEFT_OUT}, age=20, income="4000", facts={list(FOSTER_CARE)[0]: True}
    ),
    # 435.406(c): the declared status is verified "in accordance with 435.956", also if Homeland
    # Security has confirmed it already.
    "green_card_6_years_only_homeland_security_done": Household(
        {VALID, ADULT, BEFORE_STATUS, MEDICAID_OPEN, UNVERIFIED_STATUS},
        income="1330",
        facts={**GREEN_CARD, **UNVERIFIED},
    ),
    # The other way round, 435.406(a)(2)(i): Homeland Security hasn't confirmed it yet.
    "green_card_6_years_homeland_security_not_done": Household(
        {VALID, ADULT, BEFORE_STATUS, MEDICAID_OPEN, UNVERIFIED_STATUS},
        income="1330",
        facts={**GREEN_CARD, "qualified_noncitizen_status_verified_with_dhs": False},
    ),
    "child_green_card_2_years_not_verified": _child_with_parents(
        {VALID, CHILD, BEFORE_STATUS, MEDICAID_OPEN, UNVERIFIED_STATUS},
        "3000",
        facts={**GREEN_CARD_2_YEARS, **UNVERIFIED_FOREIGN},
    ),
    # 435.956(b)(1): time to prove a status only for "individuals who have made a declaration".
    "green_card_6_years_not_declared": Household(
        {VALID, ADULT, BEFORE_STATUS}, income="1330", facts={**GREEN_CARD, **UNVERIFIED_FOREIGN, **NOT_DECLARED}
    ),
    "pregnant_green_card_2_years_not_declared": Household(
        {VALID, PREGNANCY, BEFORE_STATUS, CHIP_OPEN, BEFORE_BIRTH},
        age=28,
        size=2,
        income="3000",
        facts={**PREGNANT, **GREEN_CARD_2_YEARS, **UNVERIFIED_FOREIGN, **NOT_DECLARED},
    ),
    # CHIP takes lawfully residing children too: 1397gg(e)(1)(R) with 1396b(v)(4)(A). 200%.
    "child_green_card_2_years_at_200_percent": _child_with_parents(
        {VALID, CHIP_CHILD}, "4553", facts=GREEN_CARD_2_YEARS
    ),
    "child_green_card_2_years_at_200_percent_not_declared": _child_with_parents(
        {VALID}, "4553", facts={**GREEN_CARD_2_YEARS, **UNVERIFIED_FOREIGN, **NOT_DECLARED}
    ),
    # 8.100.4.H.2.a.iii: foster care at 18 in another State counts since 2023.
    "foster_care_at_18_in_another_state": Household(
        {VALID, MEDICAID_OPEN, LEFT_OUT}, age=22, income="4000", facts=ANOTHER_GROUP
    ),
    # 1396b(v)(5): foster care or not, no federal money for a refugee. The group of 435.150 holds.
    "former_foster_youth_refugee": Household(
        {VALID, BEFORE_STATUS}, age=24, income="4000", facts={**FOSTER_CARE, **FOREIGN}
    ),
    # A sign counts before status and proof: a refugee with a disability, 83.3%.
    "refugee_with_a_disability": Household(
        {VALID, ADULT, BEFORE_STATUS, MEDICAID_OPEN, LEFT_OUT},
        income="1108",
        facts={**FOREIGN, "person_is_aged_blind_or_disabled": True},
    ),
    # 435.926(d): coverage goes on "regardless of any changes in circumstances", so also without
    # the State's option for children. 131.8%, inside Medicaid's limit, so no CHIP.
    "child_in_medicaid_now_refused_for_the_five_years": _child_with_parents(
        {VALID, CHILD, BEFORE_STATUS, MEDICAID_OPEN, CONTINUOUS},
        "3000",
        facts={
            **ENROLLED,
            **MONTHLY,
            **GREEN_CARD_2_YEARS,
            "state_elected_plan_amendment_for_lawfully_residing_children": False,
        },
    ),
    # 435.603(j)(3) takes a disability examination out of these income rules "only for the purpose
    # of determining eligibility on such basis". 457.315 takes over (b) to (i) alone. Child of 8,
    # 200%: CHIP unless the examination gives Medicaid.
    "child_at_200_percent_examined_for_a_disability": _child_with_parents(
        {VALID, MEDICAID_OPEN, CHIP_OPEN, LEFT_OUT}, "4553", facts=EXAMINED_FOR_A_DISABILITY
    ),
    # 267.9%: too much for CHIP.
    "child_at_268_percent_examined_for_a_disability": _child_with_parents(
        {VALID, MEDICAID_OPEN, LEFT_OUT}, "6100", facts=EXAMINED_FOR_A_DISABILITY
    ),
    # 100.0% and 75.2%: Medicaid as a child and as an adult meanwhile.
    "child_at_100_percent_examined_for_a_disability": _child_with_parents(
        _medicaid(CHILD), "2277", facts=EXAMINED_FOR_A_DISABILITY
    ),
    "adult_at_75_percent_examined_for_a_disability": Household(
        _medicaid(ADULT), income="1000", facts=EXAMINED_FOR_A_DISABILITY
    ),
    # 435.603(j)(4) has no such limit for people who ask for long-term care. 75.2%.
    "adult_at_75_percent_who_asks_for_long_term_care": Household(
        {VALID, MEDICAID_OPEN, LEFT_OUT},
        income="1000",
        facts={"medicaid_long_term_care_services_and_supports_eligibility_evaluation": True},
    ),
    # 435.603(j)(1) and (2): groups without an income test, and groups for people of 65 and older.
    "adult_at_75_percent_examined_without_an_income_test": Household(
        {VALID, MEDICAID_OPEN, LEFT_OUT},
        income="1000",
        facts={"medicaid_eligibility_does_not_require_agency_income_determination": True},
    ),
    "grandmother_of_66_examined_for_her_age": _with(
        _parent({VALID, MEDICAID_OPEN, LEFT_OUT}, "1260", age_is_condition_of_medicaid_eligibility=True), age=66
    ),
    # Everybody else in the birthday month, and at the same age without the birthday.
    "adult_of_64_at_143_percent": Household({VALID}, age=64, income="1900"),
    "child_of_18_on_no_tax_return_at_264_percent": _child_with_parents(
        {VALID, CHIP_CHILD}, "6000", age=18, dependent=False, files=False
    ),
    "turns_1_this_month_on_no_tax_return_at_200_percent": _child_with_parents(
        {VALID, CHIP_CHILD}, "4553", age=1, dependent=False, files=False, facts=TURNS
    ),
    # Within the limit until 19, so the second household adds nothing: only the proof is open.
    "turns_19_this_month_on_no_tax_return_not_verified": _child_with_parents(
        {VALID, CHILD, BEFORE_STATUS, MEDICAID_OPEN, UNVERIFIED_STATUS},
        "2277",
        age=18,
        dependent=False,
        files=False,
        facts={**TURNS, **UNVERIFIED},
    ),
    # Every group asks for residence in a State: 435.403, 1396b(v)(5)(A).
    "adult_of_66_who_lives_abroad": Household({VALID}, age=66, income="1500", facts=ABROAD),
    # Foster care ended at 20, and he had no Medicaid then: 435.150(b)(3)(ii), 8.100.4.H.1.g.
    "foster_care_to_20_without_medicaid": Household(
        {VALID, MEDICAID_OPEN, LEFT_OUT},
        age=20,
        income="4000",
        facts={
            "person_was_in_foster_care_under_state_or_tribe_responsibility_upon_attaining_higher_foster_care_assistance_end_age": True
        },
    ),
    # 1396a(xx) asks only the adult group for work. These two have a group without it. 75.2%.
    "former_foster_youth_in_a_month_with_the_work_test": Household(
        _medicaid(ADULT),
        age=24,
        income="1000",
        facts={**FOSTER_CARE, "co_work_test_applies_to_this_person_in_this_month": True},
    ),
    "adult_with_ssi_in_a_month_with_the_work_test": Household(
        _medicaid(ADULT),
        age=40,
        income="1000",
        facts={**SSI, "co_work_test_applies_to_this_person_in_this_month": True},
    ),
    "refugee_in_a_month_with_the_work_test": Household(
        {VALID, ADULT, BEFORE_STATUS},
        income="1000",
        facts={**FOREIGN, "co_work_test_applies_to_this_person_in_this_month": True},
    ),
    # 435.120 and 435.150 have no income test, so a family size that isn't known does no harm.
    "adult_with_ssi_family_size_not_known": Household(
        {VALID, BEFORE_STATUS, MEDICAID},
        age=40,
        facts={**SSI, "medicaid_paragraph_b_family_size_computation_is_complete": False},
    ),
    "former_foster_youth_family_size_not_known": Household(
        {VALID, BEFORE_STATUS, MEDICAID},
        age=24,
        facts={**FOSTER_CARE, "medicaid_paragraph_b_family_size_computation_is_complete": False},
    ),
    # 1397jj(b)(1)(C): Medicaid takes her without an income test, so no CHIP. 230.0%.
    "former_foster_youth_of_22_pregnant": Household(
        {VALID, BEFORE_STATUS, MEDICAID}, age=22, size=2, income="4148", facts={**PREGNANT, **FOSTER_CARE}
    ),
    # 435.603(k): the family size may then be another one.
    "adult_at_75_percent_examined_for_family_planning_only": Household(
        {VALID, MEDICAID_OPEN, LEFT_OUT},
        income="1000",
        facts={
            "medicaid_eligibility_being_determined_under_section_435_214": True,
            "medicaid_agency_uses_section_435_214_family_size_increase_option": True,
        },
    ),
    # 8.100.4.H.1.b: a child in foster care. 200%.
    "child_in_foster_care_at_200_percent": _child_with_parents(
        {VALID, MEDICAID_OPEN, CHIP_OPEN, LEFT_OUT},
        "4553",
        facts={"person_receives_foster_care_maintenance_or_adoption_assistance_under_title_iv_e": True},
    ),
    # 8.100.4.I: transitional coverage for a parent whose income rose. 155.3%.
    "mother_in_medicaid_now_at_155_percent": _parent(
        {VALID, MEDICAID_OPEN, LEFT_OUT}, "2800", **CHILD_COVERED, **ENROLLED, **MONTHLY
    ),
    #
    # Facts that change nothing for the person.
    #
    # Her son of 22 is no dependent child (8.100.1), so his age binds nobody. She claims him. 133.1%.
    "mother_of_a_son_of_22": Household(
        _medicaid(ADULT),
        age=45,
        size=2,
        income="2400",
        members=(Member("child", 22),),
        facts={"medicaid_youngest_dependent_child_living_with_applicant_age": 22},
    ),
    # 435.603(i) asks for the tax credit income only above the limit. 100.0%.
    "child_at_100_percent_tax_credit_income_not_known": _child_with_parents(
        _medicaid(CHILD), "2277", facts={"medicaid_paragraph_i_alternative_income_facts_are_resolved": False}
    ),
    # 435.603(j)(2) is for people of 65 and older. A child's group has an age limit too. 100.0%.
    "child_at_100_percent_age_is_a_condition": _child_with_parents(
        _medicaid(CHILD), "2277", facts={"age_is_condition_of_medicaid_eligibility": True}
    ),
    # 435.603(k): other rules only with an option of the State, and here it took none. 75.2%.
    "adult_at_75_percent_examined_for_family_planning_without_a_state_option": Household(
        _medicaid(ADULT), income="1000", facts={"medicaid_eligibility_being_determined_under_section_435_214": True}
    ),
    # Whoever isn't examined under 435.214 doesn't need to know them. 75.2%.
    "adult_at_75_percent_family_planning_options_not_known": Household(
        _medicaid(ADULT),
        income="1000",
        facts={"medicaid_section_435_214_state_option_elections_are_known": False},
    ),
    # 435.603(j)(4) keeps the answer open. His month's income fits, so a look at the year adds nothing.
    "seasonal_worker_at_75_percent_who_asks_for_long_term_care": Household(
        {VALID, MEDICAID_OPEN, LEFT_OUT},
        income="1000",
        facts={**UNEVEN_WORK, "medicaid_long_term_care_services_and_supports_eligibility_evaluation": True},
    ),
    #
    # Rules that could take a yes away.
    #
    # 42 USC 1396a(xx): only the adult group has the work test. The parent group hasn't.
    "adult_in_a_month_with_the_work_test": Household(
        {VALID, ADULT, BEFORE_STATUS, MEDICAID_OPEN, WORK_TEST},
        age=45,
        income="900",
        facts={"co_work_test_applies_to_this_person_in_this_month": True},
    ),
    "mother_in_a_month_with_the_work_test": _parent(
        _medicaid(PARENT), "900", **CHILD_COVERED, co_work_test_applies_to_this_person_in_this_month=True
    ),
    # 8.100.3.G.1.b.ii: inmates get "benefits limited to" some hospital stays. The child at 100%.
    "child_in_a_public_institution_at_100_percent": _child_with_parents(
        {VALID, CHILD, BEFORE_STATUS, MEDICAID_OPEN, INSTITUTION},
        "2277",
        facts=IN_AN_INSTITUTION,
    ),
    # A State employee's child at 100% has Medicaid like others. The rule on such coverage is CHIP's.
    "child_of_a_state_employee_at_100_percent": _child_with_parents(
        _medicaid(CHILD),
        "2277",
        facts=STATE_JOB,
    ),
    # 435.403, 435.910; for CHIP 2505-3 110.1.D and 457.340(b).
    "adult_outside_colorado": Household(
        {VALID, ADULT, BEFORE_STATUS, MEDICAID_OPEN, RESIDENCE},
        income="1000",
        facts={"co_person_meets_residence_ssn_and_cooperation_rules": False},
    ),
    "child_at_200_percent_outside_colorado": _child_with_parents(
        {VALID, CHIP_OPEN, RESIDENCE},
        "4553",
        facts={"co_person_meets_residence_ssn_and_cooperation_rules": False},
    ),
    # 1396b(v)(5) applies "beginning on October 1, 2026". In September this refugee still
    # had Medicaid. The engine answers with October's rule, so the program gives no answer.
    "refugee_in_september_2026": Household(
        {VALID, ADULT, BEFORE_STATUS, MEDICAID_OPEN, CHIP_OPEN, BEFORE_OCTOBER},
        income="1330",
        facts=FOREIGN,
        month=("2026-09-01", "2026-09-30"),
    ),
    "adult_in_september_2026": Household(
        {VALID, ADULT, BEFORE_STATUS, MEDICAID_OPEN, CHIP_OPEN, BEFORE_OCTOBER},
        income="1330",
        month=("2026-09-01", "2026-09-30"),
    ),
    #
    # CHIP: Colorado's sources disagree.
    #
    # 2505-3 120.1.A lets a child with COBRA in. 1397jj(b)(1)(C) and the State plan (4.1.7) don't.
    "child_at_200_percent_with_cobra": _child_with_parents(
        {VALID, CHIP_OPEN, COBRA},
        "4553",
        facts=ONLY_COBRA,
    ),
    # Too much income either way.
    "child_at_266_percent_with_cobra": _child_with_parents(
        {VALID}, "6060", facts=ONLY_COBRA
    ),
    # 1397jj(b)(2)(B) shuts out children who could have State employee coverage, and (6)(B) lets
    # them in while the agency's contribution keeps up with 1997. Colorado took that for
    # children and for pregnant women (State plan CS10 and CS11, CO-13-0015).
    "child_of_a_state_employee": _child_with_parents(
        {VALID, CHIP_OPEN, STATE_EMPLOYEE}, "4553", facts=STATE_JOB
    ),
    "child_of_a_state_employee_contribution_test_met": _child_with_parents(
        {VALID, CHIP_CHILD}, "4553", facts=STATE_JOB_TEST_MET
    ),
    # 1397ll(d)(2)(C): (b)(2) holds for pregnant women "in the same manner". 230.0%.
    "pregnant_wife_of_a_state_employee": Household(
        {VALID, CHIP_OPEN, STATE_EMPLOYEE}, age=28, size=2, income="4148", facts={**PREGNANT, **STATE_JOB}
    ),
    "pregnant_wife_of_a_state_employee_contribution_test_met": Household(
        {VALID, CHIP_PREGNANCY}, age=28, size=2, income="4148", facts={**PREGNANT, **STATE_JOB_TEST_MET}
    ),
    # 2505-3 120.1.C, 1397jj(b)(2)(A): no inmate, pregnant or not. The child before birth is
    # another matter: State plan CO-24-0040.
    "pregnant_in_a_public_institution": Household(
        {VALID, CHIP_OPEN, BEFORE_BIRTH}, age=28, size=2, income="4148", facts={**PREGNANT, **IN_AN_INSTITUTION}
    ),
    # 457.310(b)(2)(ii): no coverage "if the child does not have reasonable geographic access to
    # care under that plan".
    "child_at_200_percent_plan_out_of_reach": _child_with_parents(
        {VALID, CHIP_CHILD}, "4553", facts={**PLAN, "co_other_plan_is_out_of_the_persons_reach": True}
    ),
    # The same for insurance of the child's own.
    "child_at_200_percent_own_insurance_out_of_reach": _child_with_parents(
        {VALID, CHIP_CHILD},
        "4553",
        facts={"covered_under_health_insurance_coverage": True, "co_other_plan_is_out_of_the_persons_reach": True},
    ),
    # 457.380(b)(1): newborns of 435.406(a)(1)(iii)(E) are "exempt from any requirement to verify
    # citizenship", at 8 as well. 200%.
    "child_of_8_once_a_covered_newborn_not_verified": _child_with_parents(
        {VALID, CHIP_CHILD}, "4553", facts={**NEWBORN, **UNVERIFIED}
    ),
    "child_of_8_once_a_covered_newborn_in_another_state_not_verified": _child_with_parents(
        {VALID, CHIP_CHILD}, "4553", facts={NO_PROOF_NEEDED[-1]: True, **UNVERIFIED}
    ),
    "child_at_200_percent_cobra_out_of_reach": _child_with_parents(
        {VALID, CHIP_CHILD}, "4553", facts={**ONLY_COBRA, "co_other_plan_is_out_of_the_persons_reach": True}
    ),
    # 457.320(d): everybody "must make a declaration", and 435.956(b)(1) gives time only then.
    "child_at_200_percent_without_a_declaration": _child_with_parents({VALID}, "4553", facts=NO_DECLARATION),
    # 435.406(a)(1)(i) wants the declaration for Medicaid as well, and (iii)(E) frees her from the
    # proof alone. 100.0%.
    "child_of_8_once_a_covered_newborn_without_a_declaration": _child_with_parents(
        {VALID, CHILD, BEFORE_STATUS}, "2277", facts={**NEWBORN, **NO_DECLARATION}
    ),
    # State plan CO-24-0040: "uninsured pregnant people with income up to and including 260% ...
    # who are not otherwise eligible". 3,000 x 12 / 21,640 = 166.4%, no lawful status.
    "pregnant_without_status_at_166_percent": Household(
        {VALID, PREGNANCY, BEFORE_STATUS, CHIP_OPEN, BEFORE_BIRTH},
        age=28,
        size=2,
        income="3000",
        facts={**PREGNANT, **NO_STATUS},
    ),
    "pregnant_without_status_employer_plan": Household(
        {VALID, PREGNANCY, BEFORE_STATUS}, age=28, size=2, income="3000", facts={**PREGNANT, **NO_STATUS, **PLAN}
    ),
    # 4,148: 230.0%. She declares Deferred Action for Childhood Arrivals, which 2505-3 110.1.B.5.f
    # leaves out.
    "pregnant_with_daca_at_230_percent": Household(
        {VALID, CHIP_OPEN, BEFORE_BIRTH}, age=28, size=2, income="4148", facts={**PREGNANT, **DACA}
    ),
    # 5,000: 277.3%.
    "pregnant_without_status_at_277_percent": Household(
        {VALID}, age=28, size=2, income="5000", facts={**PREGNANT, **NO_STATUS}
    ),
}
# Every age group of children has the same limits in Colorado, and 19 ends both programs
# for children: 435.118(a), 1397jj(c)(1). A dependent of 19 has the adult limit of 138%.
for _age in (0, 1, 5, 6, 18):
    HOUSEHOLDS[f"age_{_age}_at_147_percent"] = _child_with_parents(_medicaid(CHILD), "3346.70", age=_age)
HOUSEHOLDS["age_19_at_147_percent"] = _child_with_parents({VALID}, "3346.70", age=19, dependent=True)
# Every sign of a group that isn't here: 8.100.6 (aged, blind, disabled), 8.100.4.H.1.b (foster
# care), 435.603(j) (groups without the income-based rules). 2,660 x 12 / 15,960 = 200%.
for _fact in (
    *MEDICARE,
    "person_is_aged_blind_or_disabled",
    "person_receives_disability_insurance_or_monthly_disability_based_benefits",
    "medicaid_applicant_is_eligible_and_enrolled_for_mandatory_medicaid",
    "person_eligible_and_enrolled_for_mandatory_coverage_under_435_110_through_435_118_or_435_120_through_435_145",
):
    HOUSEHOLDS[f"adult_at_200_percent_{_fact}"] = Household(
        {VALID, MEDICAID_OPEN, LEFT_OUT}, age=40, income="2660", facts={_fact: True}
    )
HOUSEHOLDS["adult_who_needs_long_term_care"] = Household(
    {VALID, MEDICAID_OPEN, LEFT_OUT},
    age=40,
    income="2660",
    facts={"medicaid_long_term_care_services_and_supports_eligibility_evaluation": True},
)
HOUSEHOLDS["adult_examined_for_family_planning_only"] = Household(
    {VALID, MEDICAID_OPEN, LEFT_OUT},
    age=40,
    income="2660",
    facts={
        "medicaid_eligibility_being_determined_under_section_435_214": True,
        "medicaid_agency_uses_section_435_214_individual_only_household_option": True,
    },
)
HOUSEHOLDS["child_in_foster_care_with_child_welfare_services_at_200_percent"] = _child_with_parents(
    {VALID, MEDICAID_OPEN, CHIP_OPEN, LEFT_OUT},
    "4553",
    facts={"person_in_foster_care_assisted_under_title_iv_b": True},
)
# 435.406(a)(1)(iii): every group of citizens who needn't prove it. 66.5%.
for _fact in NO_PROOF_NEEDED:
    HOUSEHOLDS[f"not_verified_{_fact}"] = Household(
        _medicaid(CHILD),
        age=8,
        size=2,
        members=(Member("parent", 35, "1200"),),
        facts={**UNVERIFIED, **(SSI if _fact == "person_receives_ssi_title_xvi" else {_fact: True})},
    )

# 435.603(f)(2)(i) to (iii): claimed, and still a household of the people at home. So the parents
# (6,000, 263.5%) count until the 19th birthday and not after it.
for _number in ("i", "ii", "iii"):
    HOUSEHOLDS[f"turns_19_this_month_paragraph_f_2_{_number}"] = _child_with_parents(
        {VALID, MEDICAID_OPEN, CHIP_OPEN, BIRTHDAY},
        "6000",
        age=18,
        facts={**TURNS, f"medicaid_applicant_is_described_in_paragraph_f_2_{_number}": True},
    )

# Ordinary people: citizens with proof and nothing special. Each must keep a yes or a no.
_CHILDREN = (Member("child", 5), Member("child", 12))
_BOTH_COVERED = {"co_number_of_those_children_with_coverage": 2}
_PARENT_AND_BROTHER = (Member("parent", 38), Member("sibling", 12))
ORDINARY = {
    # Parents and two children on 3,600: 43,200 / 33,000 = 130.9%. The children: 142%. Both are
    # covered, so the parents: 133%, 435.119(b)(5).
    "father_of_four_at_131_percent": _parent(
        _medicaid(ADULT), "3600", size=4, members=(Member("spouse", 36), *_CHILDREN), **_BOTH_COVERED
    ),
    "mother_of_four_at_131_percent": _parent(
        _medicaid(ADULT), "0", size=4, members=(Member("spouse", 38, "3600"), *_CHILDREN), **_BOTH_COVERED
    ),
    "child_of_5_in_a_family_of_four_at_131_percent": Household(
        _medicaid(CHILD), age=5, size=4, members=(Member("parent", 36, "3600"), *_PARENT_AND_BROTHER)
    ),
    # On 5,500: 66,000 / 33,000 = 200%. The children: CHIP. The parents: nothing.
    "father_of_four_at_200_percent": _parent(
        {VALID}, "5500", size=4, members=(Member("spouse", 36), *_CHILDREN), **_BOTH_COVERED
    ),
    "child_of_5_in_a_family_of_four_at_200_percent": Household(
        {VALID, CHIP_CHILD}, age=5, size=4, members=(Member("parent", 36, "5500"), *_PARENT_AND_BROTHER)
    ),
    # On 8,250: 300%.
    "child_of_5_in_a_family_of_four_at_300_percent": Household(
        {VALID}, age=5, size=4, members=(Member("parent", 36, "8250"), *_PARENT_AND_BROTHER)
    ),
    # A baby in the same family.
    "baby_in_a_family_of_four_at_300_percent": Household(
        {VALID}, age=0, size=4, members=(Member("parent", 36, "8250"), *_PARENT_AND_BROTHER)
    ),
    # Two parents on 1,500: 18,000 / 27,320 = 65.9%. 435.110: 68%.
    "mother_in_a_couple_at_66_percent": _parent(
        _medicaid(PARENT), "0", size=3, members=(Member("spouse", 38, "1500"), Member("child", 5)), **CHILD_COVERED
    ),
    # 68%: 21,640 x 0.68 / 12 = 1,226.27 (rounded up). One cent less: the parent group. From
    # there on the adult group, because the child is covered.
    "mother_just_under_68_percent": _parent(_medicaid(PARENT), "1226.26", **CHILD_COVERED),
    "mother_just_over_68_percent": _parent(_medicaid(ADULT), "1226.27", **CHILD_COVERED),
    # 138%: 21,640 x 1.38 / 12 = 2,488.60.
    "mother_at_138_percent": _parent(_medicaid(ADULT), "2488.60", **CHILD_COVERED),
    "mother_one_cent_over_138_percent": _parent({VALID}, "2488.61", **CHILD_COVERED),
    "single_adult_without_income": Household(_medicaid(ADULT), age=25),
    # 2,000 x 12 / 15,960 = 150.4%.
    "single_adult_at_150_percent": Household({VALID}, age=45, income="2000"),
    # 62 and 60, 2,000 x 12 / 21,640 = 110.9%.
    "older_couple_at_111_percent": Household(
        _medicaid(ADULT), age=62, size=2, income="2000", members=(Member("spouse", 60),)
    ),
    # She expects one child, and he earns 5,400: three, 64,800 / 27,320 = 237.2%. 8.100.4.E.2
    # counts the child for him too.
    "pregnant_wife_at_237_percent": Household(
        {VALID, CHIP_PREGNANCY}, age=29, size=3, members=(Member("spouse", 31, "5400"),), facts=PREGNANT
    ),
    "her_husband": Household({VALID}, age=31, size=3, income="5400", members=(Member("spouse", 29),)),
    # With a child of 2, on 5,000: four, 181.8%. She: 195%.
    "pregnant_mother_in_a_couple_at_182_percent": _parent(
        _medicaid(PREGNANCY),
        "0",
        size=4,
        members=(Member("spouse", 31, "5000"), Member("child", 2)),
        **CHILD_COVERED,
        **PREGNANT,
    ),
    "her_child_of_2": Household(
        {VALID, CHIP_CHILD}, age=2, size=4, members=(Member("parent", 29), Member("parent", 31, "5000"))
    ),
    # Twins: four, 5,500: 200%, the limit with the 5 points.
    "pregnant_wife_expecting_twins_at_200_percent": Household(
        _medicaid(PREGNANCY), age=29, size=4, members=(Member("spouse", 31, "5500"),), facts=PREGNANT
    ),
    # 6,000: 72,000 / 27,320 = 263.5%. 20, in college, claimed by the parents.
    "student_of_20_claimed_by_parents": _child_with_parents({VALID}, "6000", age=20, dependent=True),
    # 17 with 500 a month, too little to file: 435.603(d)(2)(i) leaves it out. 3,300 x 12 /
    # 27,320 = 144.9%, with the 5 points 139.9%. With the 500 it would be 166.9%.
    "child_of_17_with_a_job": Household(
        _medicaid(CHILD), age=17, size=3, income="500", members=(Member("parent", 45, "3300"), Member("parent", 44))
    ),
}
HOUSEHOLDS |= {f"ordinary_{name}": case for name, case in ORDINARY.items()}
# The four that the reader of this program named: a mother on 1,200 and her child of 8, a pregnant
# woman on 3,570, an adult on 1,835.40 and a child without insurance in a family on 4,553.
ORDINARY_TOO = [
    "mother_at_67_percent",
    "her_child",
    "pregnant_at_198_percent",
    "adult_at_138_percent",
    "child_at_200_percent",
]

# One wrong or missing fact each. An invalid case has no income share, and the
# pipeline then gives 0, which is under every limit. So nothing may hold, for people
# far above every limit and for people who would qualify.
WRONG = {
    "poverty_amount_differs_from_the_table": {"authoritative_fpl_lookup_annual_guideline_amount": Decimal(15650)},
    "poverty_amount_is_zero": {
        "annual_federal_poverty_level_for_applicable_family_size": Decimal(0),
        "authoritative_fpl_lookup_annual_guideline_amount": Decimal(0),
    },
    "poverty_amount_is_negative": {
        "annual_federal_poverty_level_for_applicable_family_size": Decimal(-15960),
        "authoritative_fpl_lookup_annual_guideline_amount": Decimal(-15960),
    },
    "family_size_is_zero": {"applicable_family_size": 0, "authoritative_fpl_lookup_family_size": 0},
    "family_size_differs_from_the_table": {"authoritative_fpl_lookup_family_size": 7},
    "poverty_amount_not_attested": {
        "applicable_family_size_fpl_year_region_and_budget_correspondence_attested": False
    },
    "family_size_not_complete": {"medicaid_paragraph_b_family_size_computation_is_complete": False},
    "state_choice_on_pregnant_members_not_known": {
        "medicaid_paragraph_b_family_size_state_elections_are_known": False
    },
    "no_choice_on_pregnant_members": {
        "medicaid_state_elects_count_other_pregnant_household_member_as_self_plus_expected_children": False
    },
    "two_choices_on_pregnant_members": {
        "medicaid_state_elects_count_other_pregnant_household_member_as_two": True
    },
    "highest_limit_not_settled": {"highest_applicable_magi_standard_selection_complete_and_unadjusted": False},
    "household_not_complete": {"medicaid_household_relation_candidates_are_complete_and_unique": False},
    "age_choice_not_known": {"medicaid_household_age_state_election_is_known": False},
    "applying_and_enrolled": {"individual_is_current_medicaid_beneficiary": True},
    "enrolled_without_a_state_choice": ENROLLED,
    "enrolled_with_two_state_choices": {**ENROLLED, **YEARLY, **MONTHLY},
    "exception_not_settled": {"medicaid_paragraph_c_exception_classification_is_resolved": False},
    "income_not_being_determined": {"medicaid_financial_eligibility_is_being_determined": False},
    # 435.603(k) for somebody examined under 435.214.
    "state_choice_on_family_planning_not_known": {
        "medicaid_eligibility_being_determined_under_section_435_214": True,
        "medicaid_section_435_214_state_option_elections_are_known": False,
    },
}
WRONG_ROWS = {
    "income_not_complete": {"self_row": {"household_row_magi_based_income_streams_are_complete": False}},
    "ages_differ": {"self_row": {"household_row_applicant_age": 31, "household_row_candidate_age": 31}},
    "no_household_rows": {"rows": "none"},
    "applicant_twice": {"rows": "applicant twice"},
}
PEOPLE = {
    "child": lambda income: _child_with_parents(set(), income),
    "pregnant": lambda income: Household(set(), age=28, size=2, income=income, facts=PREGNANT),
    "parent": lambda income: _parent(set(), income),
    "adult": lambda income: Household(set(), income=income),
}
INCOMES = {"low": "700", "high": "14000"}


def _configured_path(variable: str) -> Path:
    value = os.environ.get(variable)
    if value and Path(value).exists():
        return Path(value).resolve()
    message = f"{variable} must point to an existing live-test prerequisite"
    if os.environ.get(REQUIRED) == "1":
        pytest.fail(message, pytrace=False)
    pytest.skip(message)


def _spec() -> dict:
    return yaml.safe_load(SPEC.read_text())


def _joins() -> dict[str, dict]:
    return {item["name"]: item for item in _spec()["transformations"]}


def _module(target: str) -> Path:
    jurisdiction, path = target.split("#")[0].split(":", 1)
    return _configured_path("AXIOM_RULESPEC_ROOT") / jurisdiction / f"{path}.yaml"


def _modules_in_scope() -> set[str]:
    scope = _spec()["scope"]
    todo = [f"us:{path}" for path in scope["federal"]] + [f"us-co:{path}" for path in scope["state"]]
    seen: set[str] = set()
    while todo:
        target = todo.pop().split("#")[0]
        if target not in seen:
            seen.add(target)
            todo += (yaml.safe_load(_module(target).read_text()) or {}).get("imports") or []
    return seen


def test_every_eligibility_output_is_marked_incomplete() -> None:
    spec = _spec()
    assert spec["outputs"] == OUTPUTS
    # Only the validity output is a finished answer.
    assert spec["acknowledged_incomplete"] == [name for name in OUTPUTS if name != VALID]


def test_every_reason_is_explained_at_the_top_of_the_program() -> None:
    head = SPEC.read_text().split("\nprogram:")[0]
    assert [name for name in OUTPUTS if name.startswith("co_open_for_")] == REASONS
    assert not [name for name in REASONS if f"#        {name.removeprefix('co_open_for_')} " not in head]


def test_the_numbers_at_the_top_of_the_program() -> None:
    joins = _joins().values()
    names = [join for join in joins if re.fullmatch(r"\w+", join.get("formula", "")) or len(join.get("conditions", ())) == 1]
    assert f"# {len(names)} of its {len(joins)} joins only give" in SPEC.read_text()


def test_the_number_of_modules() -> None:
    scope = _spec()["scope"]
    assert len(scope["federal"]) + len(scope["state"]) == 12
    assert len(_modules_in_scope()) == 22


def test_the_work_test_is_not_in_the_program() -> None:
    modules = _modules_in_scope()
    left_out = {"us:statutes/42/1396a/a/10", "us:statutes/42/1396a/xx"}
    left_out |= {f"us:regulations/42-cfr/435/{number}" for number in range(550, 564)}
    assert not modules & left_out
    assert "community_engagement" not in SPEC.read_text()


def test_every_join_starts_with_the_status_rule() -> None:
    # 42 USC 1396b(v)(5) applies from October 1, 2026.
    assert {str(item["effective_from"]) for item in _spec()["transformations"]} == {"2026-10-01"}


def test_each_age_group_of_children_has_its_own_limit() -> None:
    # 435.118(c)(2): under 1, 1 to 5, 6 to 18. All three are 142% today, so no household shows a swap.
    formula = _joins()["state_plan_child_income_standard_fpl_ratio"]["formula"]
    assert re.findall(r"child_is_\w+|ages_\d+_to_\d+", formula) == [
        "child_is_infant",
        "ages_0_to_1",
        "child_is_in_young_child_age_group",
        "ages_1_to_5",
        "ages_6_to_18",
    ]


def test_no_join_answers_a_state_choice() -> None:
    joins = _joins()
    assert not set(CHOICES) & set(joins)


def test_the_join_replaces_no_rule_of_a_module() -> None:
    # The engine and the composer would take the program's rule instead of the law's.
    rules = {
        rule["name"]: target
        for target in _modules_in_scope()
        for rule in (yaml.safe_load(_module(target).read_text()) or {}).get("rules") or []
    }
    assert not set(_joins()) & set(rules)


def test_colorado_limits_leave_room_for_one_shared_income_share() -> None:
    """One income share, less 5 points or not, feeds all Medicaid groups.

    That is right only while no two of the limits differ by 5 points or less: else a
    person could pass a lower limit with the 5 points of the highest.
    """
    path = _module("us-co:policies/cms/colorado-medicaid-chip-bhp-eligibility-levels")
    limits = {
        rule["name"]: Decimal(str(rule["versions"][-1]["formula"]).strip())
        for rule in yaml.safe_load(path.read_text())["rules"]
        if rule["kind"] == "parameter"
    }
    medicaid = sorted({value for name, value in limits.items() if "_medicaid_" in name})
    assert medicaid == [Decimal("0.68"), Decimal("1.33"), Decimal("1.42"), Decimal("1.95")]
    assert all(high - low > Decimal("0.05") for low, high in zip(medicaid, medicaid[1:]))
    # 435.119 has its own 133%, which the pipeline compares with the highest limit.
    adult = {rule["name"]: rule for rule in yaml.safe_load(_module("us:regulations/42-cfr/435/119").read_text())["rules"]}
    federal = adult["adult_group_income_limit_fpl_ratio"]["versions"][-1]["formula"]
    assert limits["colorado_adult_medicaid_expansion_fpl_limit"] == Decimal(str(federal).strip())


@dataclass(frozen=True)
class Program:
    binary: Path
    artifact: Path
    inputs: dict[str, list[str]]  # short name -> its names in a request
    outputs: dict[str, str]  # short name -> id


def _program(binary: Path, artifact: Path) -> Program:
    compiled = json.loads(artifact.read_text())["program"]
    ids = {rule["name"]: rule.get("id", rule["name"]) for rule in compiled["derived"] if rule["name"] in OUTPUTS}
    return Program(binary, artifact, _request_names(_facts_read(compiled)), ids)


@pytest.fixture(scope="module")
def program(tmp_path_factory: pytest.TempPathFactory) -> Program:
    composer = _configured_path("AXIOM_COMPOSE_BIN")
    binary = _configured_path("AXIOM_RULES_ENGINE_BIN")
    root = _configured_path("AXIOM_RULESPEC_ROOT")
    folder = tmp_path_factory.mktemp("co-medicaid").resolve()
    composed, artifact = folder / "composed.yaml", folder / "compiled.json"
    ran = subprocess.run(
        [str(composer), str(SPEC), "--rulespec-root", str(root), "-o", str(composed)],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert ran.returncode == 0, ran.stderr
    # The engine wants a root that holds jurisdiction folders and nothing else.
    imports = yaml.safe_load(composed.read_text())["imports"]
    staged = stage_pure_root(root, import_prefixes(imports), folder / "roots")
    compile_with_engine(binary, composed, artifact, roots=[staged], composed=True, timeout=600)
    return _program(binary, artifact)


def _facts_read(compiled: dict) -> set[str]:
    """The inputs that the outputs can reach, by short name."""
    rules = {rule["name"]: rule for rule in compiled["derived"]}
    inputs: set[str] = set()
    seen: set[str] = set()
    todo = list(OUTPUTS)

    def walk(node: object) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            if node.get("kind") in ("input", "input_or_else"):
                inputs.add(node["name"].rpartition("#input.")[2])
            elif node.get("kind") == "derived":
                todo.append(node["name"].rpartition("#")[2])
            for item in node.values():
                walk(item)

    # Relations carry their conditions apart from the rules that use them.
    walk(compiled.get("relations"))
    while todo:
        name = todo.pop()
        if name not in seen:
            seen.add(name)
            walk(rules[name])
    return inputs


def _request_names(facts: set[str]) -> dict[str, list[str]]:
    """A request names a fact by a module that reads it. Give it under every one.

    A fact that only the program reads is named by the program.
    """
    names: dict[str, list[str]] = {fact: [] for fact in sorted(facts)}
    for target in sorted(_modules_in_scope()):
        words = set()
        for rule in (yaml.safe_load(_module(target).read_text()) or {}).get("rules") or []:
            for version in rule.get("versions") or []:
                words |= set(re.findall(r"[a-z][a-z0-9_]*", str(version.get("formula", ""))))
        for fact in facts & words:
            names[fact].append(f"{target}#input.{fact}")
    own = facts & {*OPEN_POINTS, *DECIDING_POINTS}
    names |= {fact: [f"us-co:programs/us-co/medicaid/fy-2027#input.{fact}"] for fact in own}
    assert all(names.values()), [fact for fact, found in names.items() if not found]
    return names


def test_every_fact_is_listed(program) -> None:
    """What the caller types in: the lists above, no more and no less.

    So no choice of the State has a hidden answer.
    """
    assert set(program.inputs) == set(FACTS) | set(ROW_FACTS)


def _value(value: object) -> dict:
    if isinstance(value, bool):
        return {"kind": "bool", "value": value}
    if isinstance(value, int):
        return {"kind": "integer", "value": value}
    return {"kind": "decimal", "value": str(value)}


def _rows(case: Household, facts: dict) -> list[dict]:
    age, dependent = case.age, facts["medicaid_applicant_expects_to_be_claimed_as_tax_dependent"]
    other_taxpayer = facts["medicaid_applicant_is_described_in_paragraph_f_2_i"]
    exceptions = {
        f"household_row_applicant_is_described_in_paragraph_f_2_{number}": facts[
            f"medicaid_applicant_is_described_in_paragraph_f_2_{number}"
        ]
        for number in ("i", "ii", "iii")
    }
    same = {
        "household_row_applicant_age": age,
        "household_row_applicant_expects_to_file_federal_tax_return": facts[
            "medicaid_applicant_expects_to_file_federal_tax_return"
        ],
        "household_row_applicant_expects_to_be_claimed_as_tax_dependent": dependent,
        **exceptions,
        "household_row_candidate_is_in_household_of_taxpayer_claiming_applicant": dependent,
    }
    year = Decimal(case.year_income) if case.year_income else Decimal(case.income) * 12
    rows = [
        {
            **ROW_FACTS,
            **same,
            "household_row_candidate_age": age,
            "household_row_candidate_is_the_applicant": True,
            "household_row_candidate_is_described_in_paragraph_f_2_i": other_taxpayer,
            "household_row_candidate_is_in_household_of_natural_adopted_or_step_parent": age < 19,
            "household_row_candidate_expected_required_to_file_return_under_6012_a_1": age >= 19,
            "household_row_current_month_magi_based_income": Decimal(case.income),
            "household_row_projected_annual_magi_based_income": year,
            **case.self_row,
        }
    ]
    for member in case.members:
        child = member.relation == "child"
        rows.append(
            {
                **ROW_FACTS,
                **same,
                "household_row_candidate_age": member.age,
                "household_row_candidate_is_applicants_spouse": member.relation == "spouse",
                "household_row_candidate_is_applicants_child": child,
                "household_row_candidate_is_applicants_parent": member.relation == "parent",
                "household_row_candidate_is_applicants_sibling": member.relation == "sibling",
                "household_row_applicant_expects_to_claim_candidate_as_tax_dependent": child,
                "household_row_taxpayer_can_reasonably_establish_candidate_as_tax_dependent": child,
                "household_row_candidate_is_in_household_of_natural_adopted_or_step_parent": child,
                "household_row_candidate_expected_required_to_file_return_under_6012_a_1": not child,
                "household_row_current_month_magi_based_income": Decimal(member.income),
                "household_row_projected_annual_magi_based_income": Decimal(member.income) * 12,
                **member.facts,
            }
        )
    if case.rows == "applicant twice":
        rows.append(dict(rows[0]))
    return [] if case.rows == "none" else rows


def _facts(case: Household) -> dict:
    dependent = case.age < 19 if case.dependent is None else case.dependent
    month = Decimal(case.income) + sum(Decimal(member.income) for member in case.members)
    year = Decimal(case.year_income) if case.year_income else month * 12
    amount = POVERTY[case.size]
    facts = {
        **FACTS,
        "medicaid_applicant_age": case.age,
        "applicable_family_size": case.size,
        "authoritative_fpl_lookup_family_size": case.size,
        "annual_federal_poverty_level_for_applicable_family_size": Decimal(amount),
        "authoritative_fpl_lookup_annual_guideline_amount": Decimal(amount),
        # The tax credit rule, 26 CFR 1.36B-1(e), gives the same income in these cases.
        "medicaid_household_income_under_26_cfr_1_36b_1_e_as_fpl_ratio": round(year / amount, 6),
        "medicaid_applicant_expects_to_file_federal_tax_return": not dependent if case.files is None else case.files,
        "medicaid_applicant_expects_to_be_claimed_as_tax_dependent": dependent,
        **case.facts,
    }
    assert set(facts) == set(FACTS), sorted(set(facts) - set(FACTS))
    return facts


def _ask(program: Program, cases: dict[str, Household], drop: str | None = None) -> subprocess.CompletedProcess:
    """One request for all cases: each has an applicant and rows of its own."""
    interval = {"start": "2026-01-01", "end": "2027-12-31"}
    inputs, relations, queries = [], [], []
    for key, case in cases.items():
        facts = _facts(case)
        people = {key: facts, **{f"{key}/{i}": row for i, row in enumerate(_rows(case, facts))}}
        for entity, known in people.items():
            inputs += [
                {
                    "name": full,
                    "entity": "Person",
                    "entity_id": entity,
                    "interval": interval,
                    "value": _value(value),
                }
                for name, value in known.items()
                for full in program.inputs[name]
                if name not in (drop, MONTH)
            ]
            # Its value depends on the month alone, so every case gives it for both spans.
            inputs += [
                {"name": full, "entity": "Person", "entity_id": key, "interval": span, "value": _value(before)}
                for full in program.inputs[MONTH]
                if entity == key and drop != MONTH
                for span, before in (
                    ({"start": interval["start"], "end": "2026-09-30"}, True),
                    ({"start": "2026-10-01", "end": interval["end"]}, False),
                )
            ]
            if entity != key:
                relations.append({"name": ROWS, "tuple": [entity, key], "interval": interval})
        period = {"period_kind": "month", "start": case.month[0], "end": case.month[1]}
        queries.append({"entity_id": key, "period": period, "outputs": [program.outputs[name] for name in OUTPUTS]})
    request = {"mode": "explain", "dataset": {"inputs": inputs, "relations": relations}, "queries": queries}
    return subprocess.run(
        [str(program.binary), "run-compiled", "--artifact", str(program.artifact)],
        input=json.dumps(request),
        capture_output=True,
        text=True,
        timeout=600,
    )


def _answers(program: Program, cases: dict[str, Household]) -> dict[str, set[str]]:
    """The outputs that hold, for each case."""
    ran = _ask(program, cases)
    if ran.returncode != 0:
        pytest.fail(f"the engine gave no answer: {ran.stderr or ran.stdout}")
    names = {full: name for name, full in program.outputs.items()}
    answers = {}
    for result in json.loads(ran.stdout)["results"]:
        outcomes = {names[full]: output["outcome"] for full, output in result["outputs"].items()}
        assert set(outcomes) == set(OUTPUTS)
        assert set(outcomes.values()) <= {"holds", "not_holds"}, outcomes
        answers[result["entity_id"]] = {name for name, outcome in outcomes.items() if outcome == "holds"}
    assert set(answers) == set(cases)
    return answers


def _holds(program: Program, case: Household) -> set[str]:
    return _answers(program, {"case": case})["case"]


@pytest.mark.parametrize("case", HOUSEHOLDS.values(), ids=HOUSEHOLDS)
def test_household_gets_the_answer_the_law_gives(program, case: Household) -> None:
    assert _holds(program, case) == case.holds


def _in_parts(program: Program, cases: dict[str, Household]) -> dict[str, set[str]]:
    keys = list(cases)
    answers: dict[str, set[str]] = {}
    for start in range(0, len(keys), 100):
        answers |= _answers(program, {key: cases[key] for key in keys[start : start + 100]})
    return answers


def _turned(value: object) -> object:
    return not value if isinstance(value, bool) else value + 1


def test_an_answer_is_never_yes_and_open(program) -> None:
    """Every household again, with each fact of this program's own turned around.

    The month is left out, because its fact follows from the month. A yes and "can't tell"
    exclude each other, and "can't tell" always has a reason. Where the facts contradict each
    other, nothing holds. An open point never turns a yes into a no without a word, or a no
    into a yes.
    """
    points = {**OPEN_POINTS, **DECIDING_POINTS}
    cases = {f"{name}|": case for name, case in HOUSEHOLDS.items()}
    for name, case in HOUSEHOLDS.items():
        for fact in points:
            if fact != MONTH:
                cases[f"{name}|{fact}"] = _with(case, facts={fact: _turned({**points, **case.facts}[fact])})
    answers = _in_parts(program, cases)
    for key, holds in answers.items():
        name, _, fact = key.partition("|")
        if VALID not in holds:
            assert holds == set() and fact, key
            continue
        chip = {CHIP_CHILD, CHIP_PREGNANCY} & holds
        assert len(chip) <= 1, key
        assert not (MEDICAID in holds and MEDICAID_OPEN in holds), key
        assert not (chip and CHIP_OPEN in holds), key
        assert not (chip and MEDICAID in holds), key
        assert bool({MEDICAID_OPEN, CHIP_OPEN} & holds) == bool(set(REASONS) & holds), key
        assert MEDICAID not in holds or BEFORE_STATUS in holds, key
        before = answers[f"{name}|"]
        if fact in DECIDING_POINTS:
            continue
        if not {MEDICAID_OPEN} & (before | holds):
            assert (MEDICAID in before) == (MEDICAID in holds), key
        if not {CHIP_OPEN, MEDICAID_OPEN} & (before | holds):
            assert chip == {CHIP_CHILD, CHIP_PREGNANCY} & before, key


# Signs of a Medicaid group or protection that isn't here: 42 CFR 435.117, 435.120 to 435.150,
# 435.170, 435.926 and 435.603(j) and (k), 8.100.4.G.5, G.7, H and I, 8.100.6.
SIGNS = {
    "the_caller_says_so": ANOTHER_GROUP,
    "months_after_a_pregnancy": AFTER_BIRTH,
    "a_disability": {"person_is_aged_blind_or_disabled": True},
    "disability_benefits": {"person_receives_disability_insurance_or_monthly_disability_based_benefits": True},
    "medicare": MEDICARE,
    "foster_care_iv_b": {"person_in_foster_care_assisted_under_title_iv_b": True},
    "foster_care_iv_e": {
        "person_receives_foster_care_maintenance_or_adoption_assistance_under_title_iv_e": True
    },
    "another_mandatory_group": {"medicaid_applicant_is_eligible_and_enrolled_for_mandatory_medicaid": True},
    "examined_for_a_disability": EXAMINED_FOR_A_DISABILITY,
    "asks_for_long_term_care": {"medicaid_long_term_care_services_and_supports_eligibility_evaluation": True},
    "examined_as_medically_needy": {"medicaid_medically_needy_coverage_eligibility_evaluation": True},
}


def test_a_sign_of_a_rule_left_out_leaves_no_definite_no(program) -> None:
    """Every household again, with each sign of a Medicaid group or protection left out.

    Whatever the income, the status and the proof, Medicaid is then yes or "can't tell",
    and where Medicaid is open, CHIP is never yes. Only who lives abroad keeps the no: every
    group asks for residence in a State.
    """
    cases = {
        f"{name}|{sign}": _with(case, facts=facts)
        for name, case in HOUSEHOLDS.items()
        if not set(ABROAD.items()) <= set(case.facts.items())
        for sign, facts in SIGNS.items()
    }
    for key, holds in _in_parts(program, cases).items():
        assert VALID in holds, key
        assert {MEDICAID, MEDICAID_OPEN} & holds, key
        assert not (MEDICAID_OPEN in holds and {CHIP_CHILD, CHIP_PREGNANCY} & holds), key


# What shuts out of CHIP: 1397jj(b)(1)(C) and (2), 1397gg(e)(1)(R), 1397ll(d)(2)(C), 42 CFR 457.310,
# 457.320(d), 457.350, 457.380(b) and 2505-3 110.1 and 120.1.
EXCLUSIONS = {
    "an_employer_plan": PLAN,
    "own_insurance": {"covered_under_health_insurance_coverage": True},
    "only_cobra": ONLY_COBRA,
    "an_institution": IN_AN_INSTITUTION,
    "state_employee_coverage": STATE_JOB,
    "abroad": ABROAD,
    "outside_colorado": {"co_person_meets_residence_ssn_and_cooperation_rules": False},
    "no_declaration": {**NO_DECLARATION, **NOT_DECLARED},
    "not_verified": UNVERIFIED,
    **SIGNS,
}


def test_an_exclusion_leaves_no_chip_yes(program) -> None:
    """Everybody whom CHIP takes, again with each exclusion alone.

    Without the people for whom one of them is lifted: a plan out of reach, the State's finding on
    State employees, and once a covered newborn.
    """
    lifted = {
        "co_other_plan_is_out_of_the_persons_reach",
        "co_state_found_that_the_agency_meets_the_contribution_test",
        *NO_PROOF_NEEDED,
    }
    in_chip = {
        name: case
        for name, case in HOUSEHOLDS.items()
        if {CHIP_CHILD, CHIP_PREGNANCY} & case.holds and not lifted & set(case.facts)
    }
    assert len(in_chip) >= 15
    cases = {
        f"{name}|{reason}": _with(case, facts=facts)
        for name, case in in_chip.items()
        for reason, facts in EXCLUSIONS.items()
    }
    for key, holds in _in_parts(program, cases).items():
        assert VALID in holds, key
        assert not {CHIP_CHILD, CHIP_PREGNANCY} & holds, key


def test_ordinary_people_get_a_definite_answer(program) -> None:
    names = [f"ordinary_{name}" for name in ORDINARY] + ORDINARY_TOO
    for name, holds in _answers(program, {name: HOUSEHOLDS[name] for name in names}).items():
        assert VALID in holds, name
        assert not {MEDICAID_OPEN, CHIP_OPEN} & holds, name


# Two facts that can't both be true. A careless caller learns it from the validity output.
CONTRADICTIONS = {
    # A birthday at another age: 8.100.4.G.2.a and H.2, 8.100.1.
    "turns_19_at_30": ("adult_at_138_percent", TURNS),
    # 435.150(b)(3): "upon attaining" 18.
    "foster_care_at_18_for_a_child_of_8": ("child_at_200_percent", FOSTER_CARE),
    "foster_care_at_a_higher_age_for_a_child_of_8": (
        "child_at_200_percent",
        {
            "person_was_in_foster_care_under_state_or_tribe_responsibility_upon_attaining_higher_foster_care_assistance_end_age": True
        },
    ),
    # 8.100.4.G.3.a: the child of 12 at school far away still counts. The caller counts the child of 5.
    "one_of_two_children_not_counted": (
        "mother_of_two_both_covered",
        {"co_number_of_dependent_children_living_with_the_person": 1, **CHILD_COVERED},
    ),
    "parent_not_named_as_one": (
        "mother_at_133_percent_child_not_covered",
        {
            "medicaid_applicant_is_parent_or_caretaker_relative": False,
            "co_number_of_dependent_children_living_with_the_person": 0,
        },
    ),
    "dependent_child_without_a_parent_or_caretaker": (
        "mother_at_133_percent_child_covered",
        {"medicaid_applicant_is_parent_or_caretaker_relative": False},
    ),
    "fewer_than_no_children": (
        "adult_at_138_percent",
        {
            "co_number_of_dependent_children_living_with_the_person": -1,
            "co_number_of_those_children_with_coverage": -1,
        },
    ),
    "fewer_than_no_covered_children": (
        "mother_at_133_percent_child_covered",
        {"co_number_of_those_children_with_coverage": -1},
    ),
    "more_covered_children_than_children": (
        "mother_at_133_percent_child_covered",
        {"co_number_of_those_children_with_coverage": 2},
    ),
    # 435.4: a caretaker relative is one of "a dependent child".
    "parent_of_grown_children": (
        "adult_at_138_percent",
        {"medicaid_applicant_is_parent_or_caretaker_relative": True},
    ),
    "dependent_child_of_19": (
        "mother_at_133_percent_child_covered",
        {"medicaid_youngest_dependent_child_living_with_applicant_age": 19},
    ),
    # 435.603(b), 8.100.4.E.2: herself and the child she expects.
    "pregnant_and_alone": ("adult_at_138_percent", PREGNANT),
    "green_card_but_no_qualified_noncitizen": (
        "green_card_6_years",
        {"person_is_qualified_noncitizen_described_in_42_cfr_435_4": False},
    ),
    "green_card_but_not_lawfully_here": (
        "green_card_6_years",
        {"individual_lawfully_residing_in_united_states": False},
    ),
    "noncitizen_who_declared_citizenship": (
        "green_card_6_years",
        {"citizenship_declaration_made_by_individual_or_permitted_declarant": True},
    ),
    # 457.320(b)(6): no State may exclude citizens for status.
    "citizen_without_chip_status": (
        "child_at_200_percent",
        {"person_meets_chip_immigration_requirement": False},
    ),
    # 435.406(c) verifies "the declaration".
    "proof_of_a_status_nobody_declared": (
        "child_at_200_percent",
        {"citizenship_declaration_made_by_individual_or_permitted_declarant": False},
    ),
    # 1397jj(b)(1)(C): never both.
    "in_medicaid_and_in_chip": ("child_in_medicaid_now_at_200_percent", IN_CHIP),
    "cobra_without_a_plan": ("child_at_200_percent", {"co_other_coverage_is_only_cobra": True}),
    "plan_out_of_reach_without_a_plan": (
        "child_at_200_percent",
        {"co_other_plan_is_out_of_the_persons_reach": True},
    ),
    # 435.120: SSI is for "aged, blind, and disabled individuals".
    "ssi_in_one_answer_only": ("adult_at_138_percent", {"person_receives_ssi_title_xvi": True}),
    # Neither SSI, which needs no income test, nor a month before October hides a contradiction.
    "cobra_without_a_plan_with_ssi": ("ssi_at_66", {"co_other_coverage_is_only_cobra": True}),
    "cobra_without_a_plan_in_september": ("adult_in_september_2026", {"co_other_coverage_is_only_cobra": True}),
    "ssi_without_a_ground": ("ssi_at_66", {"person_is_aged_blind_or_disabled": False}),
}


# 435.4, 435.406(a): a citizen has no immigration status.
CONTRADICTIONS |= {
    f"citizen_and_{fact}": ("adult_at_138_percent", {fact: True})
    for fact in (
        "alien_lawfully_admitted_for_permanent_residence_as_immigrant",
        "alien_has_cuban_and_haitian_entrant_status",
        "individual_lawfully_resides_in_united_states_under_compact_of_free_association",
        "person_is_qualified_noncitizen_described_in_42_cfr_435_4",
        "person_subject_to_five_year_bar_under_8_usc_1613",
        "noncitizen_declaration_of_satisfactory_immigration_status_made",
    )
}
# 435.4, qualified noncitizen (1)(vii) and (viii).
CONTRADICTIONS |= {
    f"{household}_but_no_qualified_noncitizen": (
        household,
        {"person_is_qualified_noncitizen_described_in_42_cfr_435_4": False},
    )
    for household in ("compact_citizen", "haitian_entrant")
}


@pytest.mark.parametrize("name", CONTRADICTIONS)
def test_facts_that_contradict_each_other_are_an_error(program, name: str) -> None:
    household, facts = CONTRADICTIONS[name]
    case = HOUSEHOLDS[household]
    assert _answers(program, {"before": case, "after": _with(case, facts=facts)}) == {
        "before": case.holds,
        "after": set(),
    }


def test_ssi_without_the_status_and_without_a_sound_income_is_an_error(program) -> None:
    # 1396b(v)(5) refuses a refugee, with SSI too. CHIP then needs the income, and it isn't known.
    unknown = {"medicaid_paragraph_b_family_size_computation_is_complete": False}
    assert _holds(program, _child_with_parents(set(), "4553", facts={**SSI, **NO_STATUS, **unknown})) == set()


def test_a_family_smaller_than_its_household_is_an_error(program) -> None:
    # 435.603(b): "the number of persons counted as members of an individual's household".
    assert _holds(program, _child_with_parents(set(), "4553", size=2)) == set()


def _invalid_cases(case: Household) -> dict[str, Household]:
    cases = {name: _with(case, facts=facts) for name, facts in WRONG.items()}
    return {**cases, **{name: _with(case, **change) for name, change in WRONG_ROWS.items()}}


@pytest.mark.parametrize("income", INCOMES.values(), ids=INCOMES)
@pytest.mark.parametrize("person", PEOPLE.values(), ids=PEOPLE)
def test_an_invalid_input_never_passes_a_limit(program, person, income: str) -> None:
    """The same people are valid without the wrong fact, so it is the fact that decides."""
    assert VALID in _holds(program, person(income))
    cases = _invalid_cases(person(income))
    assert _answers(program, cases) == dict.fromkeys(cases, set())


def test_income_under_the_tax_credit_rule_is_needed_above_the_highest_limit(program) -> None:
    # 435.603(i). 27,320 x 5 / 12 = 11,383.33: without that income the case is not
    # determined, and no limit is passed. The same for a child at 200%.
    unknown = {"medicaid_paragraph_i_alternative_income_facts_are_resolved": False}
    assert _holds(program, _child_with_parents(set(), "11383", facts=unknown)) == set()
    assert _holds(program, _child_with_parents(set(), "4553", facts=unknown)) == set()


def test_cash_support_that_is_not_known_is_an_error(program) -> None:
    # 435.603(d)(3): it may count for somebody claimed by a taxpayer who is no parent or spouse.
    grandson = HOUSEHOLDS["grandson_claimed_by_grandmother"]
    unknown = {"medicaid_cash_support_state_election_is_known": False}
    assert _holds(program, _with(grandson, facts=unknown)) == set()


def test_an_impossible_age_opens_no_group(program) -> None:
    # 435.150 asks for foster care at 18, so nobody under 18 can meet it.
    assert _holds(program, Household(set(), age=-1, income="0", facts=FOSTER_CARE)) == set()
    young = Household(set(), age=17, size=2, members=(Member("parent", 40, "6000"),), facts=FOSTER_CARE)
    assert _holds(program, young) == set()


@pytest.mark.parametrize(
    "name",
    [
        "medicaid_state_elects_count_other_pregnant_household_member_as_one",
        "medicaid_state_elects_count_other_pregnant_household_member_as_two",
        "medicaid_state_elects_count_other_pregnant_household_member_as_self_plus_expected_children",
        "medicaid_state_plan_elects_full_time_student_age_21",
        "medicaid_agency_elects_paragraph_h_3_future_change_method",
    ],
)
def test_a_choice_that_every_case_reads_has_no_default(program, name: str) -> None:
    ran = _ask(program, {"case": _child_with_parents(set(), "4553")}, drop=name)
    assert ran.returncode != 0
    assert name in ran.stderr + ran.stdout


# Somebody for whom each fact of this program's own matters. The engine doesn't ask for it where
# it can't matter.
MATTERS = {
    "co_pregnancy_ended_in_the_last_12_months": "adult_one_cent_more",
    "co_person_is_enrolled_in_chip": "child_at_266_percent",
    "co_household_has_self_employment_seasonal_or_commission_income": "adult_one_cent_more",
    "co_person_may_have_coverage_that_this_program_leaves_out": "adult_one_cent_more",
    "co_work_test_applies_to_this_person_in_this_month": "adult_at_138_percent",
    "co_person_meets_residence_ssn_and_cooperation_rules": "adult_at_138_percent",
    MONTH: "adult_at_138_percent",
    "co_other_coverage_is_only_cobra": "child_at_200_percent_employer_plan",
    "co_family_could_have_state_employee_coverage": "child_at_200_percent",
    "co_person_turns_1_19_26_or_65_in_this_month": "child_at_200_percent",
    "co_number_of_dependent_children_living_with_the_person": "adult_at_138_percent",
    "co_number_of_those_children_with_coverage": "mother_at_133_percent_child_covered",
    "co_person_lives_in_a_public_institution_or_an_institution_for_mental_diseases": "child_at_200_percent",
    "co_other_plan_is_out_of_the_persons_reach": "child_at_200_percent_employer_plan",
    "co_state_found_that_the_agency_meets_the_contribution_test": "child_of_a_state_employee",
}


@pytest.mark.parametrize("name", [*OPEN_POINTS, *DECIDING_POINTS])
def test_a_fact_of_this_program_has_no_default(program, name: str) -> None:
    ran = _ask(program, {"case": HOUSEHOLDS[MATTERS[name]]}, drop=name)
    assert ran.returncode != 0
    assert name in ran.stderr + ran.stdout
