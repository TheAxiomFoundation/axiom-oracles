"""Colorado Medicaid and CHIP: whole households through the joined program.

Each case is one invented household. The expected answer comes from the law, worked out by
hand in the comment next to the case. It is never copied from the program's output. A case
names every output that must hold. All other outputs must not hold.

The program answers for people in its scope, which nine questions and the immigration facts
decide. Whoever is outside gets "can't tell" for Medicaid and for CHIP, with the reason.

"8.100" is 10 CCR 2505-10 8.100, Colorado's Medicaid rule, and "2505-3" is 10 CCR 2505-3,
its CHIP rule. Both were read as of September 10, 2026.

Amounts, 2026 poverty guidelines, 48 States, a year:

    1 person: 15,960   2: 21,640   3: 27,320   4: 33,000

A pregnant woman counts "as herself plus the number of children she is expected to deliver",
in her own household and in everybody else's: 8.100.4.E.2.

Colorado's limits, as shares of the poverty amount, without the 5 points:

    children in Medicaid 142%   pregnancy in Medicaid 195%   parents 68%
    adults 133%                 children in CHIP 260%        pregnancy in CHIP 260%
        (CMS table of State decisions as of December 1, 2023)

The 5 points: 42 USC 1396a(e)(14)(I) puts them on "the upper income limit on eligibility for
such an individual", and 42 CFR 435.603(d)(4) on the group with the highest limit "in the
applicable Title of the Act". So a person gets them once for Medicaid, at the highest limit
that is open to that person, and once for CHIP: 2505-3 150.2 and 8.100.4.D.1.a. CHIP ends at
265% for children and for pregnancy.

The tests that run the program compose it with axiom-compose, compile it with the rules
engine and send whole households through it. They need three things:

    AXIOM_COMPOSE_BIN       the axiom-compose command
    AXIOM_RULES_ENGINE_BIN  the engine that builds published programs. The newer engines
                            don't load the income module or the CHIP module yet
                            (rulespec-us#1050).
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
NOVEMBER = ("2026-11-01", "2026-11-30")
FEBRUARY = ("2027-02-01", "2027-02-28")

VALID = "co_inputs_are_valid"
IN_SCOPE = "co_person_is_in_scope"
MEDICAID = "co_medicaid_eligible"
MEDICAID_OPEN = "co_medicaid_answer_is_open"
CHIP_CHILD = "co_chip_child_eligible"
CHIP_PREGNANCY = "co_chip_pregnant_eligible"
CHIP_OPEN = "co_chip_answer_is_open"
CHILD = "co_medicaid_child_group"
PREGNANCY = "co_medicaid_pregnancy_group"
PARENT = "co_medicaid_parent_group"
ADULT = "co_medicaid_adult_group"

# The nine questions of the scope, each with the reason that its "no" gives.
MONTH = "co_month_is_after_september_2026_without_a_work_test"
QUESTIONS = {
    "co_person_had_no_medicaid_or_chip_in_the_last_12_months": "co_outside_earlier_coverage",
    "co_application_is_complete_and_accepted": "co_outside_unproven_application",
    "co_person_lives_at_home_in_colorado": "co_outside_home_in_colorado",
    "co_no_pregnancy_ended_in_the_last_12_months": "co_outside_months_after_a_pregnancy",
    "co_person_was_never_in_foster_care_or_adoption_aid": "co_outside_foster_care_or_adoption",
    "co_person_has_no_disability_medicare_or_long_term_care": "co_outside_age_disability_or_medicare",
    "co_household_stays_the_same_all_month": "co_outside_change_in_the_month",
    "co_household_income_is_regular": "co_outside_special_income",
    MONTH: "co_outside_month",
}
EARLIER, UNPROVEN, HOME, AFTER_PREGNANCY, FOSTER, DISABILITY, CHANGE, INCOME, WRONG_MONTH = QUESTIONS.values()
IMMIGRATION = "co_outside_immigration_status"
TAX_CREDIT = "co_open_for_tax_credit_income"
COBRA = "co_open_for_cobra"
STATE_EMPLOYEE = "co_open_for_state_employee_coverage"
OUTPUTS = [
    VALID,
    IN_SCOPE,
    MEDICAID,
    MEDICAID_OPEN,
    CHIP_CHILD,
    CHIP_PREGNANCY,
    CHIP_OPEN,
    CHILD,
    PREGNANCY,
    PARENT,
    ADULT,
    *QUESTIONS.values(),
    IMMIGRATION,
    TAX_CREDIT,
    COBRA,
    STATE_EMPLOYEE,
]

NOTHING = {VALID, IN_SCOPE}  # a "no" for both programs


def _medicaid(group: str) -> set[str]:
    return {*NOTHING, group, MEDICAID}


def _outside(*reasons: str) -> set[str]:
    return {VALID, MEDICAID_OPEN, CHIP_OPEN, *reasons}


def _no(*reasons: str) -> dict[str, bool]:
    """The caller says "no" to the questions that give these reasons."""
    return {question: False for question, reason in QUESTIONS.items() if reason in reasons}


# Colorado's own choices. Its Medicaid rule isn't encoded, so the caller types them in.
CHOICES = {
    # 8.100.4.E.1.d: under 19, and no longer age for students.
    "medicaid_state_plan_elects_full_time_student_age_21": False,
    # State plan CO-13-047-MM, S10: no.
    "medicaid_state_option_includes_actually_available_cash_support": False,
    # 8.100.3.G.1.g.vi: yes to both.
    "state_elected_plan_amendment_for_lawfully_residing_children": True,
    "state_elected_plan_amendment_for_lawfully_residing_pregnant_women": True,
}
VERIFIED = "citizenship_or_satisfactory_immigration_status_verified_in_accordance_with_section_435_956"
COVERED_FROM_BIRTH = "person_deemed_eligible_in_this_state_as_newborn_to_medicaid_or_chip_eligible_pregnant_woman"
TAX_CREDIT_INCOME = "medicaid_household_income_under_26_cfr_1_36b_1_e_as_fpl_ratio"
# What a citizen outside the scope is asked besides the questions.
ASKED_FIRST = {
    "medicaid_applicant_age": 30,
    "person_is_citizen_or_national_of_united_states": True,
    VERIFIED: True,
    COVERED_FROM_BIRTH: False,
}
# Everything that the caller says about the person. A citizen who applies, files a tax return,
# has no children and no other insurance.
FACTS = {
    **dict.fromkeys(QUESTIONS, True),
    **ASKED_FIRST,
    **CHOICES,
    "person_is_pregnant": False,
    "co_number_of_dependent_children_living_with_the_person": 0,
    "co_number_of_children_under_19_living_with_the_person": 0,
    "co_number_of_children_under_19_with_coverage": 0,
    # Insurance, for CHIP.
    "co_person_has_insurance_other_than_cobra": False,
    "co_other_coverage_is_only_cobra": False,
    "co_family_could_have_state_employee_coverage": False,
    "co_state_found_that_the_agency_meets_the_contribution_test": False,
    # Tax filing and household, 42 CFR 435.603(f).
    "medicaid_applicant_expects_to_file_federal_tax_return": True,
    "medicaid_applicant_expects_to_be_claimed_as_tax_dependent": False,
    "medicaid_applicant_is_described_in_paragraph_f_2_i": False,
    "medicaid_applicant_is_described_in_paragraph_f_2_ii": False,
    "medicaid_applicant_is_described_in_paragraph_f_2_iii": False,
    "medicaid_applicant_is_full_time_student": False,
    "medicaid_household_age_state_election_is_known": True,
    "medicaid_household_relation_candidates_are_complete_and_unique": True,
    # Family size and poverty amount: set from the case.
    "applicable_family_size": 1,
    "annual_federal_poverty_level_for_applicable_family_size": Decimal(15960),
    # 42 CFR 435.603(i).
    "medicaid_paragraph_i_alternative_income_facts_are_resolved": True,
    TAX_CREDIT_INCOME: Decimal(0),
    # Cash support, for somebody claimed by a taxpayer who is no parent or spouse: 435.603(d)(3).
    "medicaid_cash_support_state_election_is_known": True,
    # Status, 42 CFR 435.406 and 42 USC 1396b(v)(4) and (5).
    "alien_lawfully_admitted_for_permanent_residence_as_immigrant": False,
    "alien_has_cuban_and_haitian_entrant_status": False,
    "individual_lawfully_resides_in_united_states_under_compact_of_free_association": False,
    "individual_lawfully_residing_in_united_states": False,
    "person_subject_to_five_year_bar_under_8_usc_1613": False,
}
# The income module names these too. It needs them only for people who are enrolled already, or if
# the State counted cash support. No case gives them, so a run shows that the engine never asks.
NEVER_ASKED = {
    "individual_not_receiving_medicaid_benefits_when_eligibility_is_determined",
    "individual_is_current_medicaid_beneficiary",
    "individual_determined_financially_eligible_using_magi_based_methods",
    "medicaid_state_plan_budget_period_election_is_known",
    "state_plan_elects_current_monthly_household_income_and_family_size_budget_period",
    "state_plan_elects_projected_annual_household_income_and_family_size_budget_period_for_remainder_of_current_calendar_year",
    "household_row_projected_annual_magi_based_income",
    "medicaid_cash_support_nominal_amount_determination_is_resolved",
    "medicaid_cash_support_exceeds_nominal_amount",
    "medicaid_current_month_actually_available_cash_support",
    "medicaid_projected_annual_actually_available_cash_support",
}

# One row for each person who may be in the household, the applicant included.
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
    self_row: dict = field(default_factory=dict)
    rows: str = "complete"
    month: tuple[str, str] = NOVEMBER


def _with(case: Household, facts: dict | None = None, **change: object) -> Household:
    known = {name: getattr(case, name) for name in case.__dataclass_fields__}
    return Household(**{**known, **change, "facts": {**case.facts, **(facts or {})}})


def _child(holds: set[str], income: str, **more: object) -> Household:
    """A child of 8 without income, a parent who earns, a parent who doesn't."""
    more = {"age": 8, "size": 3, **more}
    return Household(holds, members=(Member("parent", 35, income), Member("parent", 36)), **more)


def _parent(
    holds: set[str],
    income: str,
    covered: int = 0,
    size: int = 2,
    age: int = 35,
    members: tuple[Member, ...] = (Member("child", 8),),
    **facts: object,
) -> Household:
    """A parent of 35 without a spouse, with a child of 8 unless the case says otherwise."""
    children = sum(m.relation == "child" for m in members)
    known = {
        "co_number_of_dependent_children_living_with_the_person": children,
        "co_number_of_children_under_19_living_with_the_person": children,
        "co_number_of_children_under_19_with_coverage": covered,
    }
    return Household(holds, age=age, size=size, income=income, members=members, facts={**known, **facts})


def _pregnant(holds: set[str], income: str, **more: object) -> Household:
    """28, alone, and she expects one child."""
    more = {"age": 28, "size": 2, **more}
    return Household(holds, income=income, **{**more, "facts": {**PREGNANT, **more.get("facts", {})}})


PREGNANT = {"person_is_pregnant": True}
PLAN = {"co_person_has_insurance_other_than_cobra": True}
ONLY_COBRA = {"co_other_coverage_is_only_cobra": True}
STATE_JOB = {"co_family_could_have_state_employee_coverage": True}
STATE_JOB_TEST_MET = {**STATE_JOB, "co_state_found_that_the_agency_meets_the_contribution_test": True}
UNVERIFIED = {VERIFIED: False}
NEWBORN = {COVERED_FROM_BIRTH: True}
# No citizen, not here lawfully and nothing to prove. Deferred Action for Childhood Arrivals counts
# here too: 2505-3 110.1.B.5.f.
NO_STATUS = {"person_is_citizen_or_national_of_united_states": False, **UNVERIFIED}
# Here lawfully, with proof: a refugee, or somebody with Temporary Protected Status.
LAWFUL = {
    "person_is_citizen_or_national_of_united_states": False,
    "individual_lawfully_residing_in_united_states": True,
}
GREEN_CARD = {**LAWFUL, "alien_lawfully_admitted_for_permanent_residence_as_immigrant": True}
GREEN_CARD_2_YEARS = {**GREEN_CARD, "person_subject_to_five_year_bar_under_8_usc_1613": True}
HAITIAN = {**LAWFUL, "alien_has_cuban_and_haitian_entrant_status": True}
COMPACT = {**LAWFUL, "individual_lawfully_resides_in_united_states_under_compact_of_free_association": True}
# A child of 18 who has left school: under 19, and no dependent child any more. 42 CFR 435.4, 8.100.1.
LEFT_SCHOOL = {"co_number_of_children_under_19_living_with_the_person": 1}
LEFT_SCHOOL_COVERED = {**LEFT_SCHOOL, "co_number_of_children_under_19_with_coverage": 1}
ELSEWHERE = {"household_row_candidate_lives_with_applicant": False}
AT_90_PERCENT = {TAX_CREDIT_INCOME: Decimal("0.9")}
CHILDREN_OF_5_AND_12 = (Member("child", 5), Member("child", 12))
SPOUSE_AND_CHILDREN = (Member("spouse", 36), *CHILDREN_OF_5_AND_12)
PARENT_AND_BROTHER = (Member("parent", 38), Member("sibling", 12))

# Ordinary people: citizens with proof who apply for the first time. Each must get a yes or a no.
ORDINARY = {
    # 435.119(b)(5): 133%. Highest limit open to her, so 138%: 15,960 x 1.38 / 12 = 1,835.40.
    "adult_at_138_percent": Household(_medicaid(ADULT), income="1835.40"),
    "adult_one_cent_more": Household(NOTHING, income="1835.41"),
    "adult_of_25_without_income": Household(_medicaid(ADULT), age=25),
    # 2,000 x 12 / 15,960 = 150.4%.
    "adult_at_150_percent": Household(NOTHING, age=45, income="2000"),
    # 1,330: 100.0%. 64 all month.
    "adult_of_64": Household(_medicaid(ADULT), age=64, income="1330"),
    # 1,200 x 12 / 21,640 = 66.5%. 435.110: 68%. The child has no coverage, so 435.119(c)(1) closes
    # the adult group to her.
    "mother_at_67_percent": _parent(_medicaid(PARENT), "1200"),
    # 435.118: 142%.
    "her_child": Household(_medicaid(CHILD), age=8, size=2, members=(Member("parent", 35, "1200"),)),
    # 4,553 x 12 / 27,320 = 200%. Too much for Medicaid, so CHIP.
    "child_at_200_percent": _child({*NOTHING, CHIP_CHILD}, "4553"),
    # Expecting one child, so a family of two: 435.603(b). 435.116: 195%, with the 5 points 200%.
    # 3,570 x 12 / 21,640 = 198.0%.
    "pregnant_at_198_percent": _pregnant(_medicaid(PREGNANCY), "3570"),
    # Parents and two children on 3,600: 43,200 / 33,000 = 130.9%. The children: 142%. Both are
    # covered, so the parents: 133%.
    "father_of_four_at_131_percent": _parent(_medicaid(ADULT), "3600", covered=2, size=4, members=SPOUSE_AND_CHILDREN),
    "mother_of_four_at_131_percent": _parent(
        _medicaid(ADULT),
        "0",
        covered=2,
        size=4,
        members=(Member("spouse", 38, "3600"), *CHILDREN_OF_5_AND_12),
    ),
    "child_of_5_in_a_family_of_four_at_131_percent": Household(
        _medicaid(CHILD), age=5, size=4, members=(Member("parent", 36, "3600"), *PARENT_AND_BROTHER)
    ),
    # On 5,500: 66,000 / 33,000 = 200%. The children: CHIP. The parents: nothing.
    "father_of_four_at_200_percent": _parent(NOTHING, "5500", covered=2, size=4, members=SPOUSE_AND_CHILDREN),
    "child_of_5_in_a_family_of_four_at_200_percent": Household(
        {*NOTHING, CHIP_CHILD}, age=5, size=4, members=(Member("parent", 36, "5500"), *PARENT_AND_BROTHER)
    ),
    # On 8,250: 300%.
    "child_of_5_in_a_family_of_four_at_300_percent": Household(
        NOTHING, age=5, size=4, members=(Member("parent", 36, "8250"), *PARENT_AND_BROTHER)
    ),
    # A baby in the same family. The mother had an employer's plan at the birth.
    "baby_in_a_family_of_four_at_300_percent": Household(
        NOTHING, age=0, size=4, members=(Member("parent", 36, "8250"), *PARENT_AND_BROTHER)
    ),
    # Two parents on 1,500: 18,000 / 27,320 = 65.9%. 435.110: 68%.
    "mother_in_a_couple_at_66_percent": _parent(
        _medicaid(PARENT), "0", covered=1, size=3, members=(Member("spouse", 38, "1500"), Member("child", 5))
    ),
    # 68%: 21,640 x 0.68 / 12 = 1,226.27 (rounded up). One cent less: the parent group. From there on
    # the adult group, because the child is covered: 8.100.4.G.4.
    "mother_just_under_68_percent": _parent(_medicaid(PARENT), "1226.26", covered=1),
    "mother_just_over_68_percent": _parent(_medicaid(ADULT), "1226.27", covered=1),
    # 138%: 21,640 x 1.38 / 12 = 2,488.60.
    "mother_at_138_percent": _parent(_medicaid(ADULT), "2488.60", covered=1),
    "mother_one_cent_over_138_percent": _parent(NOTHING, "2488.61", covered=1),
    # 2,400: 133.1%.
    "her_covered_child": Household(_medicaid(CHILD), age=8, size=2, members=(Member("parent", 35, "2400"),)),
    # 62 and 60, 2,000 x 12 / 21,640 = 110.9%.
    "older_couple_at_111_percent": Household(
        _medicaid(ADULT), age=62, size=2, income="2000", members=(Member("spouse", 60),)
    ),
    # A joint return: both incomes count, 435.603(f)(1), (4). 2,488.60 = 1,500 + 988.60.
    "couple_two_earners_at_138_percent": Household(
        _medicaid(ADULT), age=50, size=2, income="1500", members=(Member("spouse", 48, "988.60"),)
    ),
    "couple_two_earners_one_cent_more": Household(
        NOTHING, age=50, size=2, income="1500", members=(Member("spouse", 48, "988.61"),)
    ),
    # She expects one child, and he earns 5,400: three, 64,800 / 27,320 = 237.2%. 8.100.4.E.2 counts
    # the child for him too.
    "pregnant_wife_at_237_percent": _pregnant(
        {*NOTHING, CHIP_PREGNANCY}, "0", age=29, size=3, members=(Member("spouse", 31, "5400"),)
    ),
    "her_husband": Household(NOTHING, age=31, size=3, income="5400", members=(Member("spouse", 29),)),
    # With a child of 2, on 5,000: four, 181.8%. She: 195%. The child: CHIP.
    "pregnant_mother_in_a_couple_at_182_percent": _parent(
        _medicaid(PREGNANCY),
        "0",
        covered=1,
        size=4,
        members=(Member("spouse", 31, "5000"), Member("child", 2)),
        **PREGNANT,
    ),
    "her_child_of_2": Household(
        {*NOTHING, CHIP_CHILD}, age=2, size=4, members=(Member("parent", 29), Member("parent", 31, "5000"))
    ),
    # Twins: four, 5,500: 200%, the limit with the 5 points.
    "pregnant_wife_expecting_twins_at_200_percent": _pregnant(
        _medicaid(PREGNANCY), "0", age=29, size=4, members=(Member("spouse", 31, "5500"),)
    ),
    # 6,000: 72,000 / 27,320 = 263.5%. 20, in college, claimed by the parents.
    "student_of_20_claimed_by_parents": _child(NOTHING, "6000", age=20, dependent=True),
    # 17 with 500 a month, too little to file: 435.603(d)(2)(i) leaves it out. 3,300 x 12 / 27,320 =
    # 144.9%, with the 5 points 139.9%. With the 500 it would be 166.9%.
    "child_of_17_with_a_job": Household(
        _medicaid(CHILD), age=17, size=3, income="500", members=(Member("parent", 45, "3300"), Member("parent", 44))
    ),
}

LIMITS = {
    # 435.118: 142%, with the 5 points 147%: 27,320 x 1.47 / 12 = 3,346.70. Above it CHIP.
    "child_one_cent_over_147_percent": _child({*NOTHING, CHIP_CHILD}, "3346.71"),
    # 260% and once more 5 points for title XXI: 27,320 x 2.65 / 12 = 6,033.17 (rounded up).
    "child_just_under_265_percent": _child({*NOTHING, CHIP_CHILD}, "6033.16"),
    "child_just_over_265_percent": _child(NOTHING, "6033.17"),
    # Medicaid ends at 200% for her: 21,640 x 2 / 12 = 3,606.67 (rounded up). CHIP for pregnancy starts
    # there, 1397ll(d)(2)(B), and ends at 265%: 4,778.83 (rounded down).
    "pregnant_just_under_200_percent": _pregnant(_medicaid(PREGNANCY), "3606.66"),
    "pregnant_just_over_200_percent": _pregnant({*NOTHING, CHIP_PREGNANCY}, "3606.67"),
    "pregnant_just_under_265_percent": _pregnant({*NOTHING, CHIP_PREGNANCY}, "4778.83"),
    "pregnant_just_over_265_percent": _pregnant(NOTHING, "4778.84"),
    # 17 and pregnant, two parents, one child expected: four. 6,325 x 12 / 33,000 = 230.0%. In CHIP as
    # a child. 2505-3 50.19 and 110.1.A: a pregnant "woman" is 19 or older.
    "pregnant_at_17_at_230_percent": Household(
        {*NOTHING, CHIP_CHILD},
        age=17,
        size=4,
        members=(Member("parent", 40, "6325"), Member("parent", 41)),
        facts=PREGNANT,
    ),
    # 5,000: 181.8%, over 147% and under 200%. Pregnancy is her highest limit.
    "pregnant_at_17_at_182_percent": Household(
        _medicaid(PREGNANCY),
        age=17,
        size=4,
        members=(Member("parent", 40, "5000"), Member("parent", 41)),
        facts=PREGNANT,
    ),
    "pregnant_at_19_at_230_percent": _pregnant({*NOTHING, CHIP_PREGNANCY}, "4148", age=19),
    #
    # Parents. 1396a(k)(3), 435.119(c)(1): each child under 19 at home needs coverage.
    #
    # Barred from the adult group, so 68% is her highest limit and carries the 5 points: 73%.
    # 21,640 x 0.73 / 12 = 1,316.43 (rounded down).
    "mother_at_73_percent_child_not_covered": _parent(_medicaid(PARENT), "1316.43"),
    # 133.1% is above 73%, and above 100% under the tax credit rule too.
    "mother_at_133_percent_child_not_covered": _parent(NOTHING, "2400"),
    # The same income with the child covered: the 5 points sit on 133%, not on 68%, so at 69.9% he is
    # in the adult group.
    "father_at_70_percent_child_covered": _parent(_medicaid(ADULT), "1260", covered=1),
    # 2,800 x 12 / 27,320 = 123.0%. The child of 5 has Medicaid, the child of 12 nothing.
    "mother_of_two_one_child_not_covered": _parent(NOTHING, "2800", covered=1, size=3, members=CHILDREN_OF_5_AND_12),
    # The child of 12 has an employer's plan.
    "mother_of_two_both_covered": _parent(_medicaid(ADULT), "2800", covered=2, size=3, members=CHILDREN_OF_5_AND_12),
    # 435.4, caretaker relative: also the "spouse of such parent". So 435.119(c)(1) binds a stepfather
    # too. 2,504 x 12 / 27,320 = 110.0%.
    "stepfather_of_a_child_without_coverage": _parent(
        NOTHING, "2504", age=38, size=3, members=(Member("spouse", 34), Member("child", 8))
    ),
    "stepfather_of_a_covered_child": _parent(
        _medicaid(ADULT), "2504", covered=1, age=38, size=3, members=(Member("spouse", 34), Member("child", 8))
    ),
    # Her daughter of 18 has left school and has no coverage, though Medicaid is open to her: 133.1%.
    # 1396a(k)(3) and the State plan (CO-13-0045-MM1, S32) take a parent into the adult group only when
    # the child "under age 19" is covered. So the mother has nothing yet.
    "mother_of_a_daughter_of_18_out_of_school": Household(
        NOTHING, age=45, size=2, income="2400", members=(Member("child", 18),), facts=LEFT_SCHOOL
    ),
    # 1,443: 80.0% by either rule. The parent group needs a dependent child, so 8.100.4.C.5 opens nothing
    # to her: she doesn't meet "all other eligibility requirements".
    "mother_at_80_percent_of_a_daughter_of_18_out_of_school": Household(
        NOTHING, age=45, size=2, income="1443", members=(Member("child", 18),), facts=LEFT_SCHOOL
    ),
    # The daughter is covered. 1,200: 66.5%, under the 68% of the parent group, and still the adult group.
    "mother_at_67_percent_of_a_covered_daughter_of_18_out_of_school": Household(
        _medicaid(ADULT), age=45, size=2, income="1200", members=(Member("child", 18),), facts=LEFT_SCHOOL_COVERED
    ),
    # He claims his son, who lives with the mother: not a child "living with" him.
    "father_of_a_child_who_lives_elsewhere": Household(
        _medicaid(ADULT), age=45, size=2, income="2400", members=(Member("child", 8, facts=ELSEWHERE),)
    ),
    #
    # Whose income counts: 435.603(f), 8.100.4.E.
    #
    # 22, claimed by the grandmother: (f)(2)(i), so the household is what (f)(3) says, only he. Her
    # 6,000 doesn't count. 1,000 x 12 / 15,960 = 75.2%.
    "grandson_claimed_by_grandmother": Household(
        _medicaid(ADULT),
        age=22,
        income="1000",
        dependent=True,
        members=(Member("other", 70, "6000"),),
        facts={"medicaid_applicant_is_described_in_paragraph_f_2_i": True},
    ),
    # Both parents at home, not married, 3,000 each. The mother claims the child: (f)(2)(ii), so both
    # count. 72,000 / 27,320 = 263.5%. The mother's alone would be 131.8%.
    "child_claimed_by_one_of_two_parents_at_home": Household(
        {*NOTHING, CHIP_CHILD},
        age=8,
        size=3,
        members=(
            Member("parent", 35, "3000"),
            Member(
                "parent", 36, "3000", {"household_row_candidate_is_in_household_of_taxpayer_claiming_applicant": False}
            ),
        ),
        facts={"medicaid_applicant_is_described_in_paragraph_f_2_ii": True},
    ),
    # A girl of 8 lives with her mother (1,500). Her father, who lives elsewhere (6,000), claims her:
    # (f)(2)(iii). Only who lives with her counts. 1,500 x 12 / 21,640 = 83.2%.
    "child_claimed_by_a_parent_elsewhere": Household(
        _medicaid(CHILD),
        age=8,
        size=2,
        members=(Member("parent", 35, "1500"), Member("parent", 36, "6000", ELSEWHERE)),
        facts={"medicaid_applicant_is_described_in_paragraph_f_2_iii": True},
    ),
    # 18, files no return and nobody claims him: (f)(3), so his parents count. 263.5%.
    "child_of_18_on_no_tax_return": _child({*NOTHING, CHIP_CHILD}, "6000", age=18, dependent=False, files=False),
    # A child of 8 whose mother is pregnant: four. 3,500 x 12 / 33,000 = 127.3%. 5,000: 181.8%.
    "child_whose_mother_expects_a_child": _child(_medicaid(CHILD), "3500", size=4),
    "child_at_182_percent_whose_mother_expects_a_child": _child({*NOTHING, CHIP_CHILD}, "5000", size=4),
    #
    # 435.603(i), 8.100.4.C.5: too much by the month, and under 100% by the tax credit rule. Then that
    # income decides, and whoever gets Medicaid gets no CHIP.
    #
    "child_at_200_percent_and_90_under_the_tax_credit_rule": _child(_medicaid(CHILD), "4553", facts=AT_90_PERCENT),
    # Another insurance doesn't matter for Medicaid.
    "child_with_employer_plan_and_90_under_the_tax_credit_rule": _child(
        _medicaid(CHILD), "4553", facts={**PLAN, **AT_90_PERCENT}
    ),
    "adult_at_226_percent_and_90_under_the_tax_credit_rule": Household(
        _medicaid(ADULT), income="3000", facts=AT_90_PERCENT
    ),
    "pregnant_at_230_percent_and_90_under_the_tax_credit_rule": _pregnant(
        _medicaid(PREGNANCY), "4148", facts=AT_90_PERCENT
    ),
    # 100.0%: within the limit by the month, so nobody needs the other income.
    "child_at_100_percent_tax_credit_income_not_known": _child(
        _medicaid(CHILD), "2277", facts={"medicaid_paragraph_i_alternative_income_facts_are_resolved": False}
    ),
    # At 100% it isn't "below 100 percent".
    "child_at_200_percent_and_100_under_the_tax_credit_rule": _child(
        {*NOTHING, CHIP_CHILD}, "4553", facts={TAX_CREDIT_INCOME: Decimal(1)}
    ),
    # Within the five years no income helps: 435.406(a)(2)(ii).
    "green_card_2_years_and_90_under_the_tax_credit_rule": Household(
        {*NOTHING, ADULT}, income="3000", facts={**GREEN_CARD_2_YEARS, **AT_90_PERCENT}
    ),
    # A mother whose child has no coverage, one cent above her limit, 73.0% by either rule. 8.100.4.C.5:
    # "shall be found eligible". 435.603(i) only counts the income in another way, and 73.0% is more
    # than 68%. The two don't agree.
    "mother_one_cent_over_73_percent_child_not_covered": _parent({*NOTHING, MEDICAID_OPEN, TAX_CREDIT}, "1316.44"),
    # 60% by the tax credit rule is within the 68%: both say yes.
    "mother_at_133_percent_and_60_under_the_tax_credit_rule": _parent(
        _medicaid(PARENT), "2400", **{TAX_CREDIT_INCOME: Decimal("0.6")}
    ),
    # Within the five years both say no.
    "green_card_2_years_mother_over_73_percent": _parent(NOTHING, "1316.44", **GREEN_CARD_2_YEARS),
}
# Every age group of children has the same limits in Colorado, and 19 ends both programs for children:
# 435.118(a), 1397jj(c)(1). A dependent of 19 has the adult limit of 138%.
for _age in (0, 1, 5, 6, 18):
    LIMITS[f"age_{_age}_at_147_percent"] = _child(_medicaid(CHILD), "3346.70", age=_age)
LIMITS["age_19_at_147_percent"] = _child(NOTHING, "3346.70", age=19, dependent=True)

STATUS = {
    # 435.406(a)(2)(ii): the five-year bar. He meets the income rule, so the group holds. 1,330: 100%.
    "green_card_2_years": Household({*NOTHING, ADULT}, income="1330", facts=GREEN_CARD_2_YEARS),
    "green_card_6_years": Household(_medicaid(ADULT), income="1330", facts=GREEN_CARD),
    # 1396b(v)(5)(B)(iii) and (iv).
    "haitian_entrant": Household(_medicaid(ADULT), income="1330", facts=HAITIAN),
    "compact_citizen": Household(_medicaid(ADULT), income="1330", facts=COMPACT),
    # 1396b(v)(4)(A), 8.100.3.G.1.g.vi: for children and pregnant women who are here lawfully the five
    # years don't count, nor does the list of (v)(5). 3,000: 131.8% for three, 166.4% for two.
    "child_green_card_2_years": _child(_medicaid(CHILD), "3000", facts=GREEN_CARD_2_YEARS),
    "child_refugee": _child(_medicaid(CHILD), "3000", facts=LAWFUL),
    "pregnant_green_card_2_years": _pregnant(_medicaid(PREGNANCY), "3000", facts=GREEN_CARD_2_YEARS),
    "pregnant_refugee": _pregnant(_medicaid(PREGNANCY), "3000", facts=LAWFUL),
    # CHIP does the same: 1397gg(e)(1)(R), 2505-3 110.1.B.3 and 4. 200% and 230%.
    "child_green_card_2_years_at_200_percent": _child({*NOTHING, CHIP_CHILD}, "4553", facts=GREEN_CARD_2_YEARS),
    "pregnant_refugee_at_230_percent": _pregnant({*NOTHING, CHIP_PREGNANCY}, "4148", facts=LAWFUL),
    # 8.100.3.G.1.g.vi: "a child under the age of 19". At 20 the five years count. 1,000: 75.2%.
    "green_card_2_years_at_20": Household({*NOTHING, ADULT}, age=20, income="1000", facts=GREEN_CARD_2_YEARS),
    # An adult without lawful status: only emergency care, 8.100.3.F.1.k. Nothing to prove.
    "adult_without_status": Household({*NOTHING, ADULT}, income="1000", facts=NO_STATUS),
    # 435.406(a)(1)(iii)(E), 457.380(b)(1), 8.100.3.H.1.b.vi: whoever was covered from birth needn't prove
    # citizenship, at 8 as well. 100.0% and 200%.
    "child_of_8_once_a_covered_newborn_at_100_percent": _child(
        _medicaid(CHILD), "2277", facts={**NEWBORN, **UNVERIFIED}
    ),
    "child_of_8_once_a_covered_newborn_at_200_percent": _child(
        {*NOTHING, CHIP_CHILD}, "4553", facts={**NEWBORN, **UNVERIFIED}
    ),
    # Her parents also say that she is here lawfully, which is true of every citizen.
    "child_of_8_once_a_covered_newborn_who_is_here_lawfully": _child(
        _medicaid(CHILD),
        "2277",
        facts={**NEWBORN, **UNVERIFIED, "individual_lawfully_residing_in_united_states": True},
    ),
    # At 2 the year of coverage is over, and longer than twelve months ago. 6,830: 300%.
    "child_of_2_once_a_covered_newborn_at_300_percent": _child(NOTHING, "6830", age=2, facts=NEWBORN),
}

INSURANCE = {
    # CHIP only without other insurance: 1397jj(b)(1)(C), 1397ll(d)(2)(C). 200% and 230%.
    "child_at_200_percent_employer_plan": _child(NOTHING, "4553", facts=PLAN),
    "pregnant_at_230_percent_employer_plan": _pregnant(NOTHING, "4148", facts=PLAN),
    # Medicaid takes insured people. 100.0%.
    "child_at_100_percent_employer_plan": _child(_medicaid(CHILD), "2277", facts=PLAN),
    # 2505-3 120.1.A lets COBRA in. 1397jj(b)(1)(C) and the State plan (4.1.7) don't.
    "child_at_200_percent_with_cobra": _child({*NOTHING, CHIP_OPEN, COBRA}, "4553", facts=ONLY_COBRA),
    "pregnant_at_230_percent_with_cobra": _pregnant({*NOTHING, CHIP_OPEN, COBRA}, "4148", facts=ONLY_COBRA),
    # Too much income either way: 6,060: 266.2%. And Medicaid at 100.0%.
    "child_at_266_percent_with_cobra": _child(NOTHING, "6060", facts=ONLY_COBRA),
    "child_at_100_percent_with_cobra": _child(_medicaid(CHILD), "2277", facts=ONLY_COBRA),
    # COBRA and another plan: the other plan decides.
    "child_at_200_percent_with_cobra_and_a_plan": _child(NOTHING, "4553", facts={**PLAN, **ONLY_COBRA}),
    # 1397jj(b)(2)(B) shuts out families who could have State employee coverage, and (6)(B) lets them in
    # while the agency's contribution keeps up with 1997. Colorado took that for children and for
    # pregnant women (State plan CS10 and CS11, CO-13-0015).
    "child_of_a_state_employee": _child({*NOTHING, CHIP_OPEN, STATE_EMPLOYEE}, "4553", facts=STATE_JOB),
    "child_of_a_state_employee_contribution_test_met": _child({*NOTHING, CHIP_CHILD}, "4553", facts=STATE_JOB_TEST_MET),
    "pregnant_wife_of_a_state_employee": _pregnant({*NOTHING, CHIP_OPEN, STATE_EMPLOYEE}, "4148", facts=STATE_JOB),
    "pregnant_wife_of_a_state_employee_contribution_test_met": _pregnant(
        {*NOTHING, CHIP_PREGNANCY}, "4148", facts=STATE_JOB_TEST_MET
    ),
    # The rule on such coverage is CHIP's. 100.0% and 266.2%.
    "child_of_a_state_employee_at_100_percent": _child(_medicaid(CHILD), "2277", facts=STATE_JOB),
    "child_of_a_state_employee_at_266_percent": _child(NOTHING, "6060", facts=STATE_JOB),
}

# Outside the scope: "can't tell" for both programs, whatever else is known.
OUTSIDE = {
    #
    # 1. Earlier coverage goes on.
    #
    # 435.926(c), (d), 8.100.3.Q.1.a: 12 months "without regard to changes in income". In Medicaid since
    # October, now 200%.
    "child_in_medicaid_since_october_now_at_200_percent": _child(_outside(EARLIER), "4553", facts=_no(EARLIER)),
    # 457.342, 2505-3 430.2: the same for a child in CHIP. 6,100: 267.9%.
    "child_in_chip_now_at_268_percent": _child(_outside(EARLIER), "6100", facts=_no(EARLIER)),
    # 8.100.4.G.5: to the end of the 12th month after the pregnancy. 5,000: 277.3%.
    "pregnant_in_medicaid_now_at_277_percent": _pregnant(_outside(EARLIER), "5000", facts=_no(EARLIER)),
    # Approved early in November, then unexpected overtime: 1,900, 142.9%. 8.100.4.G.1: who qualifies "at
    # any time during a calendar month" has all of it, and 435.930(b) covers him until the State ends it.
    "adult_approved_early_in_the_month_now_at_143_percent": Household(
        _outside(EARLIER), income="1900", facts=_no(EARLIER)
    ),
    # 8.100.4.I: more months of Medicaid for a parent whose pay rose, 155.3%, and for whoever joins the
    # household in that time (I.2).
    "mother_who_lost_medicaid_through_a_raise": _parent(_outside(EARLIER), "2800", covered=1, **_no(EARLIER)),
    # 200%, never covered, and he joined the household last month. His mother took her first job and has
    # Transitional Medical Assistance: 8.100.4.I.1.b, "new or increased income from employment or hours of
    # employment". I.2 gives him the months that remain. So Medicaid and not CHIP.
    "child_who_joins_a_household_with_transitional_medicaid": _child(_outside(EARLIER), "4553", facts=_no(EARLIER)),
    # 435.117(b)(1), 457.360, 8.100.4.G.7: covered "until the child's first birthday without
    # application". 6,830: 300%. The caller says "no" to the question.
    "newborn_of_a_covered_mother_at_300_percent": _child(_outside(EARLIER), "6830", age=0, facts=_no(EARLIER)),
    # The same baby, and nobody has declared or proven anything.
    "newborn_of_a_covered_mother_without_declaration_or_proof": _child(
        _outside(EARLIER, UNPROVEN), "6830", age=0, facts=_no(EARLIER, UNPROVEN)
    ),
    # The caller forgets it, and only the other fact shows it. At 1 the coverage ended less than twelve
    # months ago.
    "newborn_whom_only_the_other_fact_shows": _child(_outside(EARLIER), "6830", age=0, facts=NEWBORN),
    "child_of_1_whom_only_the_other_fact_shows": _child(_outside(EARLIER), "6830", age=1, facts=NEWBORN),
    #
    # 2. The application.
    #
    # 200%, and the wage records say something else. 8.100.4.C.2 gives 30 days for an explanation, and
    # 2505-3 110.1.G then denies the application.
    "child_at_200_percent_income_not_explained": _child(_outside(UNPROVEN), "4553", facts=_no(UNPROVEN)),
    # 435.956(a)(5)(ii), 457.380(b)(1)(ii): no refusal during the time to prove citizenship or status, 90
    # days in 8.100.3.H.9.b. Then no. Here the caller says "yes" and the other fact shows it.
    "citizen_not_verified": Household(_outside(UNPROVEN), income="1000", facts=UNVERIFIED),
    "child_at_200_percent_not_verified": _child(_outside(UNPROVEN), "4553", facts=UNVERIFIED),
    "green_card_6_years_not_verified": Household(_outside(UNPROVEN), income="1330", facts={**GREEN_CARD, **UNVERIFIED}),
    "pregnant_green_card_2_years_not_verified": _pregnant(
        _outside(UNPROVEN), "3000", facts={**GREEN_CARD_2_YEARS, **UNVERIFIED}
    ),
    # 200%, and the parents apply in December for doctor's bills of November. 8.100.3.E: the application
    # reaches back for Medicaid, and that is too much income. 2505-3 430.1: CHIP starts on "the first day of
    # the month of application". So nothing covers November.
    "child_at_200_percent_who_applies_a_month_later": _child(_outside(UNPROVEN), "4553", facts=_no(UNPROVEN)),
    # 8.100.4.J, 2505-3 180: enrolled through school meals, by the income declared there.
    "child_enrolled_through_school_meals": _child(_outside(UNPROVEN), "4553", facts=_no(UNPROVEN)),
    #
    # 3. Where the person lives.
    #
    # 1396b(v)(5)(A), 1397gg(e)(1)(R): residence in the United States, and 8.100.3.G.1.a in Colorado.
    "child_at_200_percent_who_lives_abroad": _child(_outside(HOME), "4553", facts=_no(HOME)),
    # 8.100.3.G.1.b.ii, 2505-3 120.1.C: an inmate has limited benefits, and some before release.
    "child_in_a_public_institution": _child(_outside(HOME), "4553", facts=_no(HOME)),
    "adult_in_prison_90_days_before_release": Household(_outside(HOME), facts=_no(HOME)),
    #
    # 4. After a pregnancy.
    #
    # 8.100.1 counts women "in their 12 months post-partum" as Pregnant Women, and 435.119(b)(2) keeps
    # pregnant women out of the adult group. A citizen, four weeks after the birth, child covered, 133.1%.
    "mother_four_weeks_after_a_birth": _parent(
        _outside(AFTER_PREGNANCY), "2400", covered=1, members=(Member("child", 0),), **_no(AFTER_PREGNANCY)
    ),
    # A green card for two years, a birth on Medicaid on October 20, now 230.0%. 1396b(v)(4)(A)(i) covers
    # "the 60-day period beginning on the last day of the pregnancy", 8.100.4.G.5 the 12 months.
    "green_card_2_years_after_a_birth_on_medicaid": _parent(
        _outside(EARLIER, AFTER_PREGNANCY),
        "4148",
        covered=1,
        members=(Member("child", 0),),
        **GREEN_CARD_2_YEARS,
        **_no(EARLIER, AFTER_PREGNANCY),
    ),
    #
    # 5. Foster care, adoption, guardianship.
    #
    # 8.100.3.Q.3: back with the parents, Foster Care Medicaid ended. The 12 months begin again, at 200%
    # too.
    "child_of_8_back_with_the_parents": _child(_outside(EARLIER, FOSTER), "4553", facts=_no(EARLIER, FOSTER)),
    # 435.145(b)(1): an adoption agreement counts "regardless of whether adoption assistance is being
    # provided". (2): kinship guardianship.
    "child_with_an_unpaid_adoption_agreement": _child(_outside(FOSTER), "4553", facts=_no(FOSTER)),
    "child_with_a_kinship_guardian": _child(_outside(FOSTER), "4553", facts=_no(FOSTER)),
    # 435.150, 8.100.4.H.2: under 26, no income test. 300.8%. Also in the month of the 26th birthday.
    "former_foster_youth_of_24": Household(_outside(FOSTER), age=24, income="4000", facts=_no(FOSTER)),
    #
    # 6. Age, disability, Medicare.
    #
    # 435.120: SSI decides, without an income test here.
    "adult_with_ssi": Household(_outside(DISABILITY), age=40, facts=_no(DISABILITY)),
    "child_at_200_percent_examined_for_a_disability": _child(_outside(DISABILITY), "4553", facts=_no(DISABILITY)),
    # Medicare closes the adult group, 435.119(b)(3), and opens others: 8.100.6.
    "father_with_medicare_at_70_percent": _parent(_outside(DISABILITY), "1260", covered=1, **_no(DISABILITY)),
    # The age alone shows it. 1,500: 112.8%.
    "adult_of_66": Household(_outside(DISABILITY), age=66, income="1500"),
    "adult_of_65": Household(_outside(DISABILITY), age=65),
    #
    # 7. A change in the month.
    #
    # 8.100.4.G.2.a: Medicaid "through the end of the month in which they turn 19", also if the birthday is
    # November 1. 147%, typed with either age.
    "turns_19_this_month_typed_18": _child(_outside(CHANGE), "3346.70", age=18, facts=_no(CHANGE)),
    "turns_19_this_month_typed_19": _child(_outside(CHANGE), "3346.70", age=19, dependent=True, facts=_no(CHANGE)),
    # 8.100.1, Adult MAGI: "through the end of the month that the individual turns 65".
    "turns_65_this_month_typed_64": Household(_outside(CHANGE), age=64, income="1330", facts=_no(CHANGE)),
    # The only child turns 18 and is out of school. On the first days of the month the mother was the
    # parent of a dependent child. 66.5%.
    "mother_whose_child_turns_18_this_month": _parent(_outside(CHANGE), "1200", **_no(CHANGE)),
    #
    # 8. Income that isn't regular.
    #
    # 8.100.4.C.4.a: 3,000 in the month, 225.6%, so seasonal earnings count by the year.
    "seasonal_worker_at_226_percent_in_the_month": Household(_outside(INCOME), income="3000", facts=_no(INCOME)),
    "child_of_a_self_employed_father_at_270_percent": _child(_outside(INCOME), "6150", facts=_no(INCOME)),
    # 8.100.3.K.1: the sponsor's income counts for a green card holder of 19 or older until 40 quarters of
    # work.
    "green_card_6_years_with_a_sponsor": Household(
        _outside(INCOME), income="1330", facts={**GREEN_CARD, **_no(INCOME)}
    ),
    #
    # 9. The month.
    #
    # 1396a(xx): the work test for the adult group. 900: 67.7%, with the 2026 amount.
    "adult_in_a_month_with_the_work_test": Household(
        _outside(WRONG_MONTH), age=45, income="900", month=FEBRUARY, facts=_no(WRONG_MONTH)
    ),
    # 1396b(v)(5) starts on October 1, 2026. The engine answers September with October's rule.
    "adult_in_september_2026": Household(_outside(WRONG_MONTH), income="1330", month=("2026-09-01", "2026-09-30")),
    #
    # The immigration facts.
    #
    # 1396b(v)(5) leaves refugees out, and 8.100.3.G.1.g.iv.4 still lists them. 1,330: 100%.
    "refugee": Household(_outside(IMMIGRATION), income="1330", facts=LAWFUL),
    # 8.100.3.G.1.g.viii: Colorado covers children and pregnant women "regardless of immigration status",
    # with State money, and 2505-3 110.1.B.5.p does the same for CHIP. 100.0%, 200% and 166.4%.
    "child_without_status_at_100_percent": _child(_outside(IMMIGRATION), "2277", facts=NO_STATUS),
    "child_without_status_at_200_percent": _child(_outside(IMMIGRATION), "4553", facts=NO_STATUS),
    "pregnant_without_status_at_166_percent": _pregnant(_outside(IMMIGRATION), "3000", facts=NO_STATUS),
    # The caller says that the State has no option for them. 8.100.3.G.1.g.viii covers them all the same.
    "child_green_card_2_years_without_the_option": _child(
        _outside(IMMIGRATION),
        "3000",
        facts={**GREEN_CARD_2_YEARS, "state_elected_plan_amendment_for_lawfully_residing_children": False},
    ),
    "pregnant_green_card_2_years_without_the_option": _pregnant(
        _outside(IMMIGRATION),
        "3000",
        facts={**GREEN_CARD_2_YEARS, "state_elected_plan_amendment_for_lawfully_residing_pregnant_women": False},
    ),
    #
    # Two reasons at once.
    #
    # Pregnant, seasonal work, no lawful status, 5,000 in this month and 48,000 in the year. CHIP may cover
    # the child before birth: State plan CO-24-0040.
    "pregnant_seasonal_worker_without_status": _pregnant(
        _outside(INCOME, IMMIGRATION), "5000", facts={**NO_STATUS, **_no(INCOME)}
    ),
    "refugee_in_september_2026": Household(
        _outside(WRONG_MONTH, IMMIGRATION), income="1330", facts=LAWFUL, month=("2026-09-01", "2026-09-30")
    ),
}
# These look special, and the scope takes them.
INSIDE_AFTER_ALL = {
    # February 2027, and Colorado doesn't ask him for work, for one because he is exempt: 1396a(xx)(9).
    "adult_february_2027_exempt_from_the_work_test": Household(_medicaid(ADULT), age=45, income="900", month=FEBRUARY),
    # 435.150(b)(1): "under age 26". Who was 26 before this month answers "yes" to question 5. 300.8%.
    "former_foster_youth_of_26": Household(NOTHING, age=26, income="4000"),
    # 457.310(b)(2)(ii): not covered "if the child does not have reasonable geographic access to care under
    # that plan". So the caller says no insurance.
    "child_at_200_percent_plan_out_of_reach": _child({*NOTHING, CHIP_CHILD}, "4553", facts={next(iter(PLAN)): False}),
}
INSIDE = {**ORDINARY, **LIMITS, **STATUS, **INSURANCE, **INSIDE_AFTER_ALL}
HOUSEHOLDS = {**INSIDE, **OUTSIDE}

# One wrong or missing fact each, for people far above every limit and for people who would qualify.
WRONG = {
    "poverty_amount_is_zero": {"annual_federal_poverty_level_for_applicable_family_size": Decimal(0)},
    "poverty_amount_is_negative": {"annual_federal_poverty_level_for_applicable_family_size": Decimal(-15960)},
    "family_size_is_zero": {"applicable_family_size": 0},
    "household_not_complete": {"medicaid_household_relation_candidates_are_complete_and_unique": False},
    "fewer_than_no_covered_children": {"co_number_of_children_under_19_with_coverage": -1},
    "more_covered_children_than_children": {"co_number_of_children_under_19_with_coverage": 5},
    # A citizen has no immigration status: 435.4, 435.406(a).
    "citizen_with_a_green_card": {**GREEN_CARD, "person_is_citizen_or_national_of_united_states": True},
    "citizen_and_haitian_entrant": {**HAITIAN, "person_is_citizen_or_national_of_united_states": True},
    "citizen_and_compact_citizen": {**COMPACT, "person_is_citizen_or_national_of_united_states": True},
}
WRONG_ROWS = {
    "income_not_complete": {"self_row": {"household_row_magi_based_income_streams_are_complete": False}},
    "ages_differ": {"self_row": {"household_row_applicant_age": 31, "household_row_candidate_age": 31}},
    "no_household_rows": {"rows": "none"},
    "applicant_twice": {"rows": "applicant twice"},
}
PEOPLE = {
    "child": lambda income: _child(set(), income),
    "pregnant": lambda income: _pregnant(set(), income),
    "parent": lambda income: _parent(set(), income),
    "adult": lambda income: Household(set(), income=income),
}
INCOMES = {"low": "700", "high": "14000"}
# Facts that a case can't show, in households of their own.
ERRORS = {
    # 435.603(b): "the number of persons counted as members of an individual's household".
    "family_smaller_than_its_household": _child(set(), "4553", size=2),
    # 8.100.4.E.2: herself and the child she expects.
    "pregnant_and_alone": Household(set(), facts=PREGNANT),
    # A child of 12 at school far away still counts, 8.100.4.G.3.a, and stands in the household rows.
    "one_of_two_children_not_counted": _parent(
        set(),
        "2800",
        size=3,
        members=CHILDREN_OF_5_AND_12,
        co_number_of_dependent_children_living_with_the_person=1,
        co_number_of_children_under_19_with_coverage=1,
    ),
    # 1396a(k)(3): she is under 19 and at home, in school or not.
    "daughter_of_18_out_of_school_not_counted": Household(
        set(), age=45, size=2, income="2400", members=(Member("child", 18),)
    ),
    # 435.4: a dependent child is under 19 too. A grandmother, and the child stands in no row.
    "dependent_child_missing_in_the_other_number": Household(
        set(), age=60, income="900", facts={"co_number_of_dependent_children_living_with_the_person": 1}
    ),
    "parent_who_names_no_child": _parent(set(), "2400", co_number_of_dependent_children_living_with_the_person=0),
    "green_card_but_not_lawfully_here": Household(
        set(),
        income="1330",
        facts={**GREEN_CARD, "individual_lawfully_residing_in_united_states": False},
    ),
    # 435.603(i): above the limit that income must be known. 27,320 x 5 / 12 = 11,383.33, and 200%.
    "tax_credit_income_not_known_at_500_percent": _child(
        set(), "11383", facts={"medicaid_paragraph_i_alternative_income_facts_are_resolved": False}
    ),
    "tax_credit_income_not_known_at_200_percent": _child(
        set(), "4553", facts={"medicaid_paragraph_i_alternative_income_facts_are_resolved": False}
    ),
    # 435.603(d)(3): cash support may count for somebody claimed by a taxpayer who is no parent or spouse.
    "cash_support_not_known": _with(
        LIMITS["grandson_claimed_by_grandmother"], facts={"medicaid_cash_support_state_election_is_known": False}
    ),
    "age_below_zero": Household(set(), age=-1),
}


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
    assert spec["acknowledged_incomplete"] == [name for name in OUTPUTS if name not in (VALID, IN_SCOPE)]


def test_every_question_and_every_reason_is_explained_at_the_top_of_the_program() -> None:
    head = SPEC.read_text().split("\nprogram:")[0]
    for number, (question, reason) in enumerate(QUESTIONS.items(), 1):
        assert re.search(rf"#   {number}\. {question}\n?[# ]*\[{reason}\]", head), question
    # Two histories that a caller could miss: 8.100.4.I and 2505-3 430.1.
    _, first, second = re.sub(r"\n#\s*", " ", head).split("3. co_")[0].rsplit(". co_", 2)
    assert "anybody in the household has Transitional Medical Assistance" in first
    assert '"No" if the question is about a month before the application' in second
    assert not [reason for reason in (IMMIGRATION, TAX_CREDIT, COBRA, STATE_EMPLOYEE) if reason not in head]


def test_the_scope_reads_every_question_and_every_answer_reads_the_scope() -> None:
    joins = _joins()
    for question, reason in QUESTIONS.items():
        assert question in joins[reason]["formula"]
    assert set(re.findall(r"co_outside_\w+", joins[IN_SCOPE]["formula"])) == {*QUESTIONS.values(), IMMIGRATION}
    assert joins["co_answer_is_determined"]["formula"].split() == [IN_SCOPE, "and", "co_facts_are_sound"]
    for name in (MEDICAID_OPEN, CHIP_OPEN):
        assert joins[name]["formula"].startswith(f"not {IN_SCOPE}")


def test_the_number_of_modules() -> None:
    scope = _spec()["scope"]
    assert len(scope["federal"]) + len(scope["state"]) == 9
    assert len(_modules_in_scope()) == 17


def test_the_work_test_is_not_in_the_program() -> None:
    modules = _modules_in_scope()
    left_out = {"us:statutes/42/1396a/a/10", "us:statutes/42/1396a/xx"}
    left_out |= {f"us:regulations/42-cfr/435/{number}" for number in range(550, 564)}
    assert not modules & left_out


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
    assert not set(CHOICES) & set(_joins())


def test_the_join_replaces_no_rule_of_a_module() -> None:
    # The engine and the composer would take the program's rule instead of the law's.
    rules = {
        rule["name"]: target
        for target in _modules_in_scope()
        for rule in (yaml.safe_load(_module(target).read_text()) or {}).get("rules") or []
    }
    assert not set(_joins()) & set(rules)


def test_the_order_and_the_distance_of_colorados_limits() -> None:
    """One income share, less 5 points or not, feeds all Medicaid groups.

    That is right only while no two of the limits differ by 5 points or less: else a person could
    pass a lower limit with the 5 points of the highest. And the highest limit that is open to a
    person is picked in the order pregnancy, children, adults, parents.
    """
    path = _module("us-co:policies/cms/colorado-medicaid-chip-bhp-eligibility-levels")
    limits = {
        rule["name"]: Decimal(str(rule["versions"][-1]["formula"]).strip())
        for rule in yaml.safe_load(path.read_text())["rules"]
        if rule["kind"] == "parameter" and "_medicaid_" in rule["name"]
    }
    children = [limits[f"colorado_children_medicaid_ages_{ages}_fpl_limit"] for ages in ("0_to_1", "1_to_5", "6_to_18")]
    pregnancy = limits["colorado_pregnant_women_medicaid_fpl_limit"]
    adults = limits["colorado_adult_medicaid_expansion_fpl_limit"]
    parents = limits["colorado_parent_caretaker_adults_medicaid_fpl_limit"]
    points = Decimal("0.05")
    assert pregnancy > max(children) + points
    assert min(children) > adults + points
    assert adults > parents + points
    assert len(set(children)) == 1
    # 435.119 has its own 133%, and the program reads that one.
    module = yaml.safe_load(_module("us:regulations/42-cfr/435/119").read_text())
    federal = {rule["name"]: rule for rule in module["rules"]}["adult_group_income_limit_fpl_ratio"]
    assert adults == Decimal(str(federal["versions"][-1]["formula"]).strip())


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
    own = {fact for fact in facts if fact.startswith("co_")}
    names |= {fact: [f"us-co:programs/us-co/medicaid/fy-2027#input.{fact}"] for fact in own}
    assert all(names.values()), [fact for fact, found in names.items() if not found]
    return names


def test_every_fact_is_listed(program) -> None:
    """What the caller types in, no more and no less. So no choice of the State has a hidden answer."""
    assert set(program.inputs) == {*FACTS, *ROW_FACTS, *NEVER_ASKED}


def _value(value: object) -> dict:
    if isinstance(value, bool):
        return {"kind": "bool", "value": value}
    if isinstance(value, int):
        return {"kind": "integer", "value": value}
    return {"kind": "decimal", "value": str(value)}


def _rows(case: Household, facts: dict) -> list[dict]:
    age, dependent = case.age, facts["medicaid_applicant_expects_to_be_claimed_as_tax_dependent"]
    same = {
        "household_row_applicant_age": age,
        "household_row_applicant_expects_to_file_federal_tax_return": facts[
            "medicaid_applicant_expects_to_file_federal_tax_return"
        ],
        "household_row_applicant_expects_to_be_claimed_as_tax_dependent": dependent,
        **{
            f"household_row_applicant_is_described_in_paragraph_f_2_{number}": facts[
                f"medicaid_applicant_is_described_in_paragraph_f_2_{number}"
            ]
            for number in ("i", "ii", "iii")
        },
        "household_row_candidate_is_in_household_of_taxpayer_claiming_applicant": dependent,
    }
    rows = [
        {
            **ROW_FACTS,
            **same,
            "household_row_candidate_age": age,
            "household_row_candidate_is_the_applicant": True,
            "household_row_candidate_is_described_in_paragraph_f_2_i": facts[
                "medicaid_applicant_is_described_in_paragraph_f_2_i"
            ],
            "household_row_candidate_is_in_household_of_natural_adopted_or_step_parent": age < 19,
            "household_row_candidate_expected_required_to_file_return_under_6012_a_1": age >= 19,
            "household_row_current_month_magi_based_income": Decimal(case.income),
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
                **member.facts,
            }
        )
    if case.rows == "applicant twice":
        rows.append(dict(rows[0]))
    return [] if case.rows == "none" else rows


def _facts(case: Household) -> dict:
    dependent = case.age < 19 if case.dependent is None else case.dependent
    month = Decimal(case.income) + sum(Decimal(member.income) for member in case.members)
    facts = {
        **FACTS,
        "medicaid_applicant_age": case.age,
        "applicable_family_size": case.size,
        "annual_federal_poverty_level_for_applicable_family_size": Decimal(POVERTY[case.size]),
        # The tax credit rule, 26 CFR 1.36B-1(e), gives the same income unless a case says otherwise.
        TAX_CREDIT_INCOME: round(month * 12 / POVERTY[case.size], 6),
        "medicaid_applicant_expects_to_file_federal_tax_return": not dependent if case.files is None else case.files,
        "medicaid_applicant_expects_to_be_claimed_as_tax_dependent": dependent,
        **case.facts,
    }
    assert set(facts) == set(FACTS), sorted(set(facts) - set(FACTS))
    return facts


def _ask(
    program: Program, cases: dict[str, Household], drop: str | None = None, only: set[str] | None = None
) -> subprocess.CompletedProcess:
    """One request for all cases: each has an applicant and rows of its own.

    ``drop`` leaves one fact out, and ``only`` all facts but these, and the household rows.
    """
    whole = {"start": "2026-01-01", "end": "2027-12-31"}
    inputs, relations, queries = [], [], []
    for key, case in cases.items():
        facts = _facts(case)
        rows = {} if only else {f"{key}/{i}": row for i, row in enumerate(_rows(case, facts))}
        relations += [{"name": ROWS, "tuple": [row, key], "interval": whole} for row in rows]
        for entity, known in {key: facts, **rows}.items():
            for name, value in known.items():
                if name == drop or (only and name not in only):
                    continue
                spans = [(whole, value)]
                if name == MONTH:
                    # "No" in every month before October 2026.
                    spans = [
                        ({"start": whole["start"], "end": "2026-09-30"}, False),
                        ({"start": "2026-10-01", "end": whole["end"]}, value),
                    ]
                inputs += [
                    {"name": full, "entity": "Person", "entity_id": entity, "interval": span, "value": _value(given)}
                    for full in program.inputs[name]
                    for span, given in spans
                ]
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


def _answers(program: Program, cases: dict[str, Household], only: set[str] | None = None) -> dict[str, set[str]]:
    """The outputs that hold, for each case."""
    keys, answers = list(cases), {}
    names = {full: name for name, full in program.outputs.items()}
    for start in range(0, len(keys), 100):
        ran = _ask(program, {key: cases[key] for key in keys[start : start + 100]}, only=only)
        if ran.returncode != 0:
            pytest.fail(f"the engine gave no answer: {ran.stderr or ran.stdout}")
        for result in json.loads(ran.stdout)["results"]:
            outcomes = {names[full]: output["outcome"] for full, output in result["outputs"].items()}
            assert set(outcomes) == set(OUTPUTS)
            assert set(outcomes.values()) <= {"holds", "not_holds"}, outcomes
            answers[result["entity_id"]] = {name for name, outcome in outcomes.items() if outcome == "holds"}
    assert set(answers) == set(cases)
    return answers


@pytest.mark.parametrize("case", HOUSEHOLDS.values(), ids=HOUSEHOLDS)
def test_household_gets_the_answer_the_law_gives(program, case: Household) -> None:
    assert _answers(program, {"case": case})["case"] == case.holds


def test_no_household_is_named_twice() -> None:
    parts = (ORDINARY, LIMITS, STATUS, INSURANCE, INSIDE_AFTER_ALL, OUTSIDE)
    assert len(HOUSEHOLDS) == sum(len(part) for part in parts)


def test_ordinary_people_get_a_definite_answer(program) -> None:
    assert len(ORDINARY) >= 30
    for name, holds in _answers(program, ORDINARY).items():
        assert {VALID, IN_SCOPE} <= holds, name
        assert not {MEDICAID_OPEN, CHIP_OPEN} & holds, name


def test_every_question_has_somebody_outside_for_it_alone() -> None:
    alone = {reason for case in OUTSIDE.values() for reason in case.holds if case.holds == _outside(reason)}
    assert alone == {*QUESTIONS.values(), IMMIGRATION}


def test_a_no_to_any_question_leaves_both_answers_open(program) -> None:
    """Everybody in scope, again with a "no" to each question alone.

    No income, group, status or insurance turns that into a yes or a no.
    """
    cases = {
        f"{name}|{reason}": _with(case, facts={question: False})
        for name, case in INSIDE.items()
        for question, reason in QUESTIONS.items()
    }
    for key, holds in _answers(program, cases).items():
        assert holds == _outside(key.partition("|")[2]), key


def test_a_citizen_outside_is_asked_nothing_else(program) -> None:
    """For a citizen thirteen facts are enough for "can't tell".

    The nine questions, the age, citizenship, its proof and coverage from birth. So no other fact and no
    household row changes it: the engine never looks for them. For a noncitizen the reason from the
    immigration facts needs more, and this test doesn't cover that.
    """
    cases = {reason: Household(set(), facts={question: False}) for question, reason in QUESTIONS.items()}
    answers = _answers(program, cases, only={*QUESTIONS, *ASKED_FIRST})
    assert answers == {reason: _outside(reason) for reason in cases}


def test_yes_no_and_open_never_stand_together(program) -> None:
    """Everybody in scope, again with each fact about children and insurance turned around.

    A yes and "can't tell" exclude each other, and so do Medicaid and CHIP. "Can't tell" always has a
    reason. Where the facts don't fit each other, nothing but the scope holds.
    """
    turn = [name for name in FACTS if name.startswith("co_") and name not in QUESTIONS]
    cases = {
        f"{name}|{fact}": _with(
            case,
            facts={fact: not value if isinstance(value, bool) else value + 1},
        )
        for name, case in INSIDE.items()
        for fact in turn
        for value in [{**FACTS, **case.facts}[fact]]
    }
    for key, holds in _answers(program, cases).items():
        if VALID not in holds:
            assert holds == {IN_SCOPE}, key
            continue
        assert len({MEDICAID, CHIP_CHILD, CHIP_PREGNANCY} & holds) <= 1, key
        assert (MEDICAID_OPEN in holds) == (TAX_CREDIT in holds), key
        assert (CHIP_OPEN in holds) == bool({COBRA, STATE_EMPLOYEE} & holds), key
        assert not {MEDICAID, MEDICAID_OPEN} <= holds, key
        assert not (CHIP_OPEN in holds and {MEDICAID, CHIP_CHILD, CHIP_PREGNANCY} & holds), key


def test_other_coverage_leaves_no_chip_yes(program) -> None:
    # 1397jj(b)(1)(C) and (2)(B), 1397ll(d)(2)(C), for everybody whom CHIP takes.
    in_chip = {
        name: _with(case, facts={"co_state_found_that_the_agency_meets_the_contribution_test": False})
        for name, case in INSIDE.items()
        if {CHIP_CHILD, CHIP_PREGNANCY} & case.holds
    }
    assert len(in_chip) >= 15
    cases = {
        f"{name}|{number}": _with(case, facts=facts)
        for name, case in in_chip.items()
        for number, facts in enumerate((PLAN, ONLY_COBRA, STATE_JOB))
    }
    for key, holds in _answers(program, cases).items():
        assert {VALID, IN_SCOPE} <= holds, key
        assert not {CHIP_CHILD, CHIP_PREGNANCY} & holds, key


@pytest.mark.parametrize("income", INCOMES.values(), ids=INCOMES)
@pytest.mark.parametrize("person", PEOPLE.values(), ids=PEOPLE)
def test_a_wrong_input_never_passes_a_limit(program, person, income: str) -> None:
    """The same people are valid without the wrong fact, so it is the fact that decides."""
    case = person(income)
    cases = {
        **{name: _with(case, facts=facts) for name, facts in WRONG.items()},
        **{name: _with(case, **change) for name, change in WRONG_ROWS.items()},
    }
    answers = _answers(program, {"right": case, **cases})
    assert VALID in answers.pop("right")
    assert answers == dict.fromkeys(cases, {IN_SCOPE})


@pytest.mark.parametrize("case", ERRORS.values(), ids=ERRORS)
def test_facts_that_dont_fit_are_an_error(program, case: Household) -> None:
    assert _answers(program, {"case": case})["case"] == {IN_SCOPE}


@pytest.mark.parametrize("name", [*QUESTIONS, *ASKED_FIRST])
def test_a_question_has_no_default(program, name: str) -> None:
    ran = _ask(program, {"case": ORDINARY["child_at_200_percent"]}, drop=name)
    assert ran.returncode != 0
    assert name in ran.stderr + ran.stdout


# Somebody for whom each of these facts matters. The engine doesn't ask for it where it can't matter.
MATTERS = {
    "co_number_of_dependent_children_living_with_the_person": "adult_at_138_percent",
    "co_number_of_children_under_19_living_with_the_person": "adult_at_138_percent",
    "co_number_of_children_under_19_with_coverage": "mother_at_138_percent",
    "co_person_has_insurance_other_than_cobra": "child_at_200_percent",
    "co_other_coverage_is_only_cobra": "child_at_200_percent",
    "co_family_could_have_state_employee_coverage": "child_at_200_percent",
    "co_state_found_that_the_agency_meets_the_contribution_test": "child_of_a_state_employee",
    "person_is_pregnant": "adult_at_138_percent",
    "medicaid_state_plan_elects_full_time_student_age_21": "child_at_200_percent",
    "medicaid_state_option_includes_actually_available_cash_support": "grandson_claimed_by_grandmother",
    "state_elected_plan_amendment_for_lawfully_residing_children": "child_green_card_2_years",
    "state_elected_plan_amendment_for_lawfully_residing_pregnant_women": "pregnant_green_card_2_years",
}


@pytest.mark.parametrize("name", MATTERS)
def test_another_fact_has_no_default(program, name: str) -> None:
    ran = _ask(program, {"case": HOUSEHOLDS[MATTERS[name]]}, drop=name)
    assert ran.returncode != 0
    assert name in ran.stderr + ran.stdout
