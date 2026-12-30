"""Exact parameter_value mappings for outputs whose number PolicyEngine-US holds.

Each row was checked against the policyengine-us 2.162.1 parameter YAML (same
quantity, unit and period). The exact entries must win over the not_comparable
prefixes that hid them, and the prefixes must still hold for the siblings.
"""

import pytest

from axiom_oracles.bridges.registry import load_policyengine_registry

COUNTERPARTS = (
    (
        "us:regulations/7-cfr/273/10#snap_allotment_net_income_reduction_rate",
        "gov.usda.snap.expected_contribution",
        None,
        (),
        (),
        None,
    ),
    (
        "us:regulations/7-cfr/273/10#snap_earned_income_deduction_rate_for_net_income",
        "gov.usda.snap.income.deductions.earned_income",
        None,
        (),
        (),
        None,
    ),
    (
        "us:regulations/7-cfr/273/10#snap_excess_shelter_income_share",
        "gov.usda.snap.income.deductions.excess_shelter_expense.income_share_disregard",
        None,
        (),
        (),
        None,
    ),
    (
        "us:regulations/7-cfr/273/10#snap_medical_expense_threshold",
        "gov.usda.snap.income.deductions.excess_medical_expense.disregard",
        None,
        (),
        (),
        None,
    ),
    (
        "us:regulations/7-cfr/273/10#snap_minimum_benefit_household_size_limit",
        "gov.usda.snap.min_allotment.maximum_household_size",
        None,
        (),
        (),
        None,
    ),
    (
        "us:regulations/7-cfr/273/10#snap_minimum_benefit_rate",
        "gov.usda.snap.min_allotment.rate",
        None,
        (),
        (),
        None,
    ),
    (
        "us:statutes/7/2017/a#snap_minimum_allotment_rate",
        "gov.usda.snap.min_allotment.rate",
        None,
        (),
        (),
        None,
    ),
    (
        "us:statutes/7/2017/a#snap_minimum_allotment_household_size_limit",
        "gov.usda.snap.min_allotment.maximum_household_size",
        None,
        (),
        (),
        None,
    ),
    (
        "us-vt:policies/dcf/3squaresvt/3100-tables/block-7#homeless_shelter_deduction",
        "gov.usda.snap.income.deductions.excess_shelter_expense.homeless.deduction",
        None,
        (),
        (),
        None,
    ),
    (
        "us-vt:policies/dcf/3squaresvt/3100-tables/block-25#standard_medical_expense",
        "gov.usda.snap.income.deductions.excess_medical_expense.standard",
        "VT",
        (),
        (),
        None,
    ),
    (
        "us-nc:policies/dhhs/fns/fns-360-determining-benefit-levels/page-8#fns_allotment_income_reduction_rate",
        "gov.usda.snap.expected_contribution",
        None,
        (),
        (),
        None,
    ),
    (
        "us-nc:policies/dhhs/fns/fns-390-resources/page-1#regular_fns_unit_resource_limit",
        "gov.usda.snap.asset_test.limit.standard",
        None,
        (),
        (),
        None,
    ),
    (
        "us-nc:policies/dhhs/fns/fns-390-resources/page-1#elderly_or_specified_person_fns_unit_resource_limit",
        "gov.usda.snap.asset_test.limit.elderly_disabled",
        None,
        (),
        (),
        None,
    ),
    (
        "us-sc:policies/dss/snap-policy-manual/page-159#mandatory_utility_allowance_amount",
        "gov.usda.snap.income.deductions.utility.standard.main",
        "SC",
        (),
        (),
        None,
    ),
    (
        "us-sc:policies/dss/snap-policy-manual/page-159#basic_utility_allowance_amount",
        "gov.usda.snap.income.deductions.utility.limited.main",
        "SC",
        (),
        (),
        None,
    ),
    (
        "us-sc:policies/dss/snap-policy-manual/page-159#telephone_allowance_amount",
        "gov.usda.snap.income.deductions.utility.single.phone",
        "SC",
        (),
        (),
        None,
    ),
    (
        "us-sc:policies/dss/snap-policy-manual/page-169#standard_medical_deduction_amount",
        "gov.usda.snap.income.deductions.excess_medical_expense.standard",
        "SC",
        (),
        (),
        None,
    ),
    (
        "us-sc:policies/dss/snap-policy-manual/page-445#maximum_homeless_shelter_deduction",
        "gov.usda.snap.income.deductions.excess_shelter_expense.homeless.deduction",
        None,
        (),
        (),
        None,
    ),
    (
        "us-sc:policies/dss/snap-policy-manual/page-180#homeless_shelter_deduction_cap",
        "gov.usda.snap.income.deductions.excess_shelter_expense.homeless.deduction",
        None,
        (),
        (),
        None,
    ),
    (
        "us-sc:policies/dss/snap-policy-manual/page-377#maximum_excess_shelter_deduction",
        "gov.usda.snap.income.deductions.excess_shelter_expense.cap.CONTIGUOUS_US",
        None,
        (),
        (),
        None,
    ),
    (
        "us-sc:policies/dss/snap-policy-manual/page-160#earned_income_deduction_rate",
        "gov.usda.snap.income.deductions.earned_income",
        None,
        (),
        (),
        None,
    ),
    (
        "us-sc:policies/dss/snap-policy-manual/page-160#shelter_excess_income_fraction",
        "gov.usda.snap.income.deductions.excess_shelter_expense.income_share_disregard",
        None,
        (),
        (),
        None,
    ),
    (
        "us-sc:policies/dss/snap-policy-manual/page-180#medical_expense_disregard_threshold",
        "gov.usda.snap.income.deductions.excess_medical_expense.disregard",
        None,
        (),
        (),
        None,
    ),
    (
        "us-sc:policies/dss/snap-policy-manual/page-128#gross_income_standard_percentage",
        "gov.usda.snap.income.limit.gross",
        None,
        (),
        (),
        None,
    ),
    (
        "us-ga:policies/dfcs/snap/standard-utility-allowances#ga_heating_cooling_standard_utility_allowance_amount",
        "gov.usda.snap.income.deductions.utility.standard.main",
        "GA",
        (),
        (),
        None,
    ),
    (
        "us-ga:policies/dfcs/snap/standard-utility-allowances#ga_limited_standard_utility_allowance_amount",
        "gov.usda.snap.income.deductions.utility.limited.main",
        "GA",
        (),
        (),
        None,
    ),
    (
        "us-ga:policies/dfcs/snap/standard-utility-allowances#ga_telephone_standard_amount",
        "gov.usda.snap.income.deductions.utility.single.phone",
        "GA",
        (),
        (),
        None,
    ),
    (
        "us-ga:policies/dfcs/snap/3618#homeless_shelter_deduction_amount",
        "gov.usda.snap.income.deductions.excess_shelter_expense.homeless.deduction",
        None,
        (),
        (),
        None,
    ),
    (
        "us-ga:policies/dfcs/snap/3614#standard_medical_deduction_net_amount",
        "gov.usda.snap.income.deductions.excess_medical_expense.standard",
        "GA",
        (),
        (),
        None,
    ),
    (
        "us-ga:policies/dfcs/snap/3614#medical_expense_disregard",
        "gov.usda.snap.income.deductions.excess_medical_expense.disregard",
        None,
        (),
        (),
        None,
    ),
    (
        "us-ga:policies/dfcs/snap/3612#earned_income_deduction_rate",
        "gov.usda.snap.income.deductions.earned_income",
        None,
        (),
        (),
        None,
    ),
    (
        "us-fl:policies/dcf/ess-program-policy-manual/appendix-a-1-food-assistance-income-eligibility-standards-and-deductions/page-1#standard_utility_allowance",
        "gov.usda.snap.income.deductions.utility.standard.main",
        "FL",
        (),
        (),
        None,
    ),
    (
        "us-fl:policies/dcf/ess-program-policy-manual/appendix-a-1-food-assistance-income-eligibility-standards-and-deductions/page-1#basic_utility_allowance",
        "gov.usda.snap.income.deductions.utility.limited.main",
        "FL",
        (),
        (),
        None,
    ),
    (
        "us-fl:policies/dcf/ess-program-policy-manual/appendix-a-1-food-assistance-income-eligibility-standards-and-deductions/page-1#telephone_standard",
        "gov.usda.snap.income.deductions.utility.single.phone",
        "FL",
        (),
        (),
        None,
    ),
    (
        "us-fl:policies/dcf/ess-program-policy-manual/appendix-a-1-food-assistance-income-eligibility-standards-and-deductions/page-1#homeless_income_deduction",
        "gov.usda.snap.income.deductions.excess_shelter_expense.homeless.deduction",
        None,
        (),
        (),
        None,
    ),
    (
        "us-fl:policies/dcf/ess-program-policy-manual/appendix-a-1-food-assistance-income-eligibility-standards-and-deductions/page-1#gross_income_limit_130_percent_rate",
        "gov.usda.snap.income.limit.gross",
        None,
        (),
        (),
        None,
    ),
    (
        "us-fl:policies/dcf/ess-program-policy-manual/appendix-a-1-food-assistance-income-eligibility-standards-and-deductions/page-1#net_income_limit_100_percent_rate",
        "gov.usda.snap.income.limit.net",
        None,
        (),
        (),
        None,
    ),
    (
        "us-co:regulations/10-ccr-2506-1/4.407.6#snap_medical_deduction_threshold",
        "gov.usda.snap.income.deductions.excess_medical_expense.disregard",
        None,
        (),
        (),
        None,
    ),
    (
        "us-md:policies/dhs/fia/snap/standard-utility-allowances#md_standard_utility_allowance_amount",
        "gov.usda.snap.income.deductions.utility.standard.main",
        "MD",
        (),
        (),
        None,
    ),
    (
        "us-md:policies/dhs/fia/snap/standard-utility-allowances#md_limited_utility_allowance_amount",
        "gov.usda.snap.income.deductions.utility.limited.main",
        "MD",
        (),
        (),
        None,
    ),
    (
        "us-md:policies/dhs/fia/snap/standard-utility-allowances#md_telephone_allowance_amount",
        "gov.usda.snap.income.deductions.utility.single.phone",
        "MD",
        (),
        (),
        None,
    ),
    (
        "us-az:policies/des/faa5/na-eligibility-and-benefit-determination/benefit-amount#net_income_reduction_rate",
        "gov.usda.snap.expected_contribution",
        None,
        (),
        (),
        None,
    ),
    (
        "us-az:policies/des/faa5/na-eligibility-and-benefit-determination/net-income-test#na_earned_income_deduction_rate",
        "gov.usda.snap.income.deductions.earned_income",
        None,
        (),
        (),
        None,
    ),
    (
        "us:policies/irs/rev-proc-2025-32/standard-deduction#unmarried_individual_standard_deduction_amount",
        "gov.irs.deductions.standard.amount",
        "SINGLE",
        (),
        (),
        None,
    ),
    (
        "us:policies/irs/rev-proc-2025-32/standard-deduction#married_filing_separately_standard_deduction_amount",
        "gov.irs.deductions.standard.amount",
        "SEPARATE",
        (),
        (),
        None,
    ),
    (
        "us:policies/irs/rev-proc-2025-32/standard-deduction#head_of_household_standard_deduction_amount",
        "gov.irs.deductions.standard.amount",
        "HEAD_OF_HOUSEHOLD",
        (),
        (),
        None,
    ),
    (
        "us:policies/irs/rev-proc-2025-32/standard-deduction#joint_or_surviving_spouse_standard_deduction_amount",
        "gov.irs.deductions.standard.amount",
        "JOINT",
        (),
        (),
        None,
    ),
    (
        "us:policies/irs/rev-proc-2025-32/standard-deduction#additional_standard_deduction_amount",
        "gov.irs.deductions.standard.aged_or_blind.amount",
        None,
        ("JOINT", "SEPARATE", "SURVIVING_SPOUSE"),
        (),
        None,
    ),
    (
        "us:policies/irs/rev-proc-2025-32/standard-deduction#additional_standard_deduction_amount_unmarried_not_surviving_spouse",
        "gov.irs.deductions.standard.aged_or_blind.amount",
        None,
        ("SINGLE", "HEAD_OF_HOUSEHOLD"),
        (),
        None,
    ),
    (
        "us:policies/irs/rev-proc-2025-32/standard-deduction#dependent_standard_deduction_floor_amount",
        "gov.irs.deductions.standard.dependent.amount",
        None,
        (),
        (),
        None,
    ),
    (
        "us:policies/irs/rev-proc-2025-32/standard-deduction#dependent_earned_income_addition_amount",
        "gov.irs.deductions.standard.dependent.additional_earned_income",
        None,
        (),
        (),
        None,
    ),
    (
        "us:policies/irs/rev-proc-2025-32/qualified-business-income#qualified_business_income_threshold_joint",
        "gov.irs.deductions.qbi.phase_out.start",
        "JOINT",
        (),
        (),
        None,
    ),
    (
        "us:policies/irs/rev-proc-2025-32/qualified-business-income#qualified_business_income_threshold_separate",
        "gov.irs.deductions.qbi.phase_out.start",
        "SEPARATE",
        (),
        (),
        None,
    ),
    (
        "us:policies/irs/rev-proc-2025-32/qualified-business-income#qualified_business_income_threshold_all_other",
        "gov.irs.deductions.qbi.phase_out.start",
        None,
        ("SINGLE", "HEAD_OF_HOUSEHOLD", "SURVIVING_SPOUSE"),
        (),
        None,
    ),
    (
        "us:policies/irs/rev-proc-2025-32/qualified-business-income#qualified_business_income_phase_in_width_joint",
        "gov.irs.deductions.qbi.phase_out.length",
        "JOINT",
        (),
        (),
        None,
    ),
    (
        "us:policies/irs/rev-proc-2025-32/qualified-business-income#qualified_business_income_phase_in_width_separate",
        "gov.irs.deductions.qbi.phase_out.length",
        "SEPARATE",
        (),
        (),
        None,
    ),
    (
        "us:policies/irs/rev-proc-2025-32/qualified-business-income#qualified_business_income_phase_in_width_all_other",
        "gov.irs.deductions.qbi.phase_out.length",
        None,
        ("SINGLE", "HEAD_OF_HOUSEHOLD", "SURVIVING_SPOUSE"),
        (),
        None,
    ),
    (
        "us:policies/irs/notice-2025-67/savers-credit#savers_credit_50_percent_agi_limit_joint",
        "gov.irs.credits.retirement_saving.rate.joint",
        None,
        (),
        ("thresholds", 1),
        None,
    ),
    (
        "us:policies/irs/notice-2025-67/savers-credit#savers_credit_50_percent_agi_limit_head_of_household",
        "gov.irs.credits.retirement_saving.rate.joint",
        None,
        (),
        ("thresholds", 1),
        0.75,
    ),
    (
        "us:policies/irs/notice-2025-67/savers-credit#savers_credit_50_percent_agi_limit_all_other",
        "gov.irs.credits.retirement_saving.rate.joint",
        None,
        (),
        ("thresholds", 1),
        0.5,
    ),
    (
        "us:policies/irs/notice-2025-67/savers-credit#savers_credit_20_percent_agi_limit_joint",
        "gov.irs.credits.retirement_saving.rate.joint",
        None,
        (),
        ("thresholds", 2),
        None,
    ),
    (
        "us:policies/irs/notice-2025-67/savers-credit#savers_credit_20_percent_agi_limit_head_of_household",
        "gov.irs.credits.retirement_saving.rate.joint",
        None,
        (),
        ("thresholds", 2),
        0.75,
    ),
    (
        "us:policies/irs/notice-2025-67/savers-credit#savers_credit_20_percent_agi_limit_all_other",
        "gov.irs.credits.retirement_saving.rate.joint",
        None,
        (),
        ("thresholds", 2),
        0.5,
    ),
    (
        "us:policies/irs/notice-2025-67/savers-credit#savers_credit_10_percent_agi_limit_joint",
        "gov.irs.credits.retirement_saving.rate.joint",
        None,
        (),
        ("thresholds", 3),
        None,
    ),
    (
        "us:policies/irs/notice-2025-67/savers-credit#savers_credit_10_percent_agi_limit_head_of_household",
        "gov.irs.credits.retirement_saving.rate.joint",
        None,
        (),
        ("thresholds", 3),
        0.75,
    ),
    (
        "us:policies/irs/notice-2025-67/savers-credit#savers_credit_10_percent_agi_limit_all_other",
        "gov.irs.credits.retirement_saving.rate.joint",
        None,
        (),
        ("thresholds", 3),
        0.5,
    ),
    (
        "us:statutes/7/2014/d#student_child_income_age_limit",
        "gov.usda.snap.income.child_income_exclusion_age",
        None,
        (),
        (),
        None,
    ),
    (
        "us:statutes/7/2017/a#snap_household_food_contribution_rate",
        "gov.usda.snap.expected_contribution",
        None,
        (),
        (),
        None,
    ),
)


@pytest.mark.parametrize(
    ("legal_id", "parameter", "key", "keys", "key_path", "multiplier"), COUNTERPARTS
)
def test_parameter_counterpart_is_an_exact_parameter_value_mapping(
    legal_id, parameter, key, keys, key_path, multiplier
):
    mapping = load_policyengine_registry().mapping_for_legal_id(legal_id, country="us")

    assert mapping is not None
    assert mapping.match_type == "exact"
    assert mapping.mapping_type == "parameter_value"
    assert mapping.policyengine_parameter == parameter
    assert mapping.parameter_key == key
    assert tuple(mapping.parameter_keys) == keys
    assert tuple(mapping.parameter_key_path) == key_path
    assert mapping.result_multiplier == multiplier


def test_parameter_counterparts_count():
    assert len(COUNTERPARTS) == 68
    assert len({row[0] for row in COUNTERPARTS}) == len(COUNTERPARTS)


@pytest.mark.parametrize(
    "legal_id",
    (
        # Siblings in the same manuals and regulations that have no PolicyEngine
        # counterpart keep their not_comparable prefix.
        "us-sc:policies/dss/snap-policy-manual/page-169#standard_medical_deduction_expense_ceiling",
        "us-ga:policies/dfcs/snap/3617#liheap_minimum_payment_for_heating_cooling_allowance",
        "us:regulations/7-cfr/273/10#snap_initial_month_minimum_issuance",
        "us:policies/irs/rev-proc-2025-32/standard-deduction#some_future_output",
    ),
)
def test_prefix_still_classifies_siblings_not_comparable(legal_id):
    mapping = load_policyengine_registry().mapping_for_legal_id(legal_id, country="us")

    assert mapping is not None
    assert mapping.match_type == "prefix"
    assert mapping.mapping_type == "not_comparable"


def test_parameter_counterpart_paths_exist_in_policyengine():
    policyengine_us = pytest.importorskip("policyengine_us")
    parameters = policyengine_us.CountryTaxBenefitSystem().parameters
    for _legal_id, parameter, key, keys, _key_path, _multiplier in COUNTERPARTS:
        node = parameters
        for part in parameter.split("."):
            node = getattr(node, part)
        for name in [key] if key is not None else list(keys):
            node.children[name] if hasattr(node, "children") else node[name]
