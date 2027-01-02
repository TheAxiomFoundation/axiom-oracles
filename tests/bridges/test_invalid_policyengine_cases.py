"""Invalid PolicyEngine returns must survive projection and selection as errors."""

import math
import sys
from types import SimpleNamespace

import pandas as pd
import pytest

from axiom_oracles.bridges import efrs_uk as uk
from axiom_oracles.bridges import us_populace as us
from axiom_oracles.bridges.adapters import PE_US_ALL_VAR_ADAPTERS

INVALID = [None, math.nan, math.inf, -math.inf]


def adapter_inputs():
    for adapter in PE_US_ALL_VAR_ADAPTERS:
        sources = us.source_variables_for_adapters((adapter.pe_var,))
        for entity, names in sources.items():
            if names:
                yield adapter.pe_var, entity, next(iter(names))
    yield "co_oap", "person", "__annual_ssi"
    yield "ca_capi", "spm_unit", "ca_capi_eligible"


@pytest.mark.parametrize("variable,entity,name", adapter_inputs())
@pytest.mark.parametrize("bad", INVALID)
def test_us_projection_rejects_invalid_support(variable, entity, name, bad):
    rows = {"person": {"person_id": 7}, "spm_unit": {}}
    rows[entity][name] = bad
    with pytest.raises(ValueError, match=name.removeprefix("__annual_")):
        us.project_case_inputs(
            variable,
            us.require_us_var_adapter(variable),
            row=rows["person"],
            spm_row=rows["spm_unit"],
        )


@pytest.mark.parametrize(
    "name", ["ca_capi", "ca_capi_eligible", "ssi_countable_income"]
)
@pytest.mark.parametrize("bad", INVALID)
def test_us_loader_keeps_valid_neighbour(monkeypatch, tmp_path, name, bad):
    tables = {
        "person": pd.DataFrame(
            dict(
                person_id=[7, 8], person_household_id=[1, 1], person_spm_unit_id=[2, 3]
            )
        ),
        "household": pd.DataFrame(
            dict(household_id=[1], household_weight=[1], state_fips=[6])
        ),
        "spm_unit": pd.DataFrame(dict(spm_unit_id=[2, 3])),
    }
    sim = SimpleNamespace(
        calculate=lambda key, period: [bad, 0] if key == name else [False, False],
        tax_benefit_system=SimpleNamespace(parameters=lambda period: None),
    )
    monkeypatch.setitem(
        sys.modules,
        "policyengine_us",
        SimpleNamespace(Microsimulation=lambda dataset: sim),
    )
    monkeypatch.setattr(us, "load_populace_dataset", lambda *a, **kw: tables)
    monkeypatch.setattr(us, "population_table", lambda data, entity: data[entity])
    monkeypatch.setattr(us, "apply_source_tax_unit_roles", lambda *a, **kw: None)
    data = us.load_policyengine_variable_data(
        variables=("ca_capi",),
        year=2026,
        month=1,
        populace_year=2024,
        state="CA",
        sample_size=0,
        person_ids=(),
        positive_only=False,
        mappings_by_variable={"ca_capi": (SimpleNamespace(result_multiplier=None),)},
    )
    [case] = data["cases_by_variable"]["ca_capi"]
    assert case.person_id == 8 and case.pe_outputs == {"ca_capi": 0}
    assert not any(case.inputs.values())
    assert not data["skipped_reasons"]
    [error] = data["errors"]
    assert error["case_id"] == "person_7" and error["variable"] == name

    # With positive-only selection, even the valid neighbour drops out.
    # The error must still reach the report without calling Axiom.
    monkeypatch.setattr(us, "require_policyengine_versions", lambda **kw: None)
    monkeypatch.setattr(
        us,
        "direct_variable_mappings",
        lambda key: (SimpleNamespace(result_multiplier=None),),
    )
    report = us.compare_us_populace_variables(
        workspace_root=tmp_path,
        rulespec_root=None,
        axiom_rules_path=None,
        variables=("ca_capi",),
        year=2026,
        month=1,
        populace_year=2024,
        state="CA",
        sample_size=0,
        person_ids=(),
        positive_only=True,
        tolerance=0.01,
        relative_tolerance=0,
    )
    assert report.errors == [error]
    assert report.compared_values == report.skipped_cases == 0
    assert not report.mismatches


@pytest.mark.parametrize(
    "surface,name",
    [
        ("universal-credit-carer-element", "uc_carer_element"),
        ("universal-credit-lcwra-element", "uc_LCWRA_element"),
        ("universal-credit-child-element", "uc_individual_child_element"),
        ("universal-credit-child-element", "uc_individual_disabled_child_element"),
        (
            "universal-credit-child-element",
            "uc_individual_severely_disabled_child_element",
        ),
        ("personal-allowance", "adjusted_net_income"),
        ("personal-allowance", "personal_allowance"),
        ("housing-benefit-entitlement", "housing_benefit_eligible"),
    ],
)
@pytest.mark.parametrize("value", [*INVALID, 0, False])
def test_uk_validates_before_selection_and_projection(surface, name, value):
    spec = uk.SURFACE_SPECS[surface]
    row = dict.fromkeys(spec.pe_variables, 0)
    row.update({f"{spec.entity}_id": 7, name: value})
    data = {"persons": [], "person_ids": [], f"{spec.entity}s": [row]}
    data[f"{spec.entity}_ids"] = [7]
    request = uk.build_axiom_request(pe_data=data, year=2026, surface=surface)
    valid = value == 0
    assert len(request["queries"]) == int(valid and surface == "personal-allowance")
    report = uk.compare_outputs(
        pe_data=data,
        axiom_outputs_by_surface={
            surface: [
                {
                    "outputs": {
                        out["axiom"]: {"value": {"value": 0}}
                        for out in spec.outputs.values()
                    }
                }
                for _ in request["queries"]
            ]
        },
        tolerance=0.01,
        relative_tolerance=0,
    )
    assert report.compared_values == len(request["queries"])
    assert not report.mismatches
    if valid:
        assert not report.errors
    else:
        [error] = report.errors
        assert error["case_id"] == f"{spec.entity}_7" and error["variable"] == name


@pytest.mark.parametrize("bad", INVALID)
def test_uk_already_returned_results_stay_aligned(bad):
    surface = "universal-credit-carer-element"
    spec = next(iter(uk.SURFACE_SPECS[surface].outputs.values()))
    data = {
        "persons": [],
        "person_ids": [],
        "benunit_ids": [1, 2],
        "benunits": [
            {"benunit_id": 1, "uc_carer_element": bad},
            {"benunit_id": 2, "uc_carer_element": 2400},
        ],
    }
    report = uk.compare_outputs(
        pe_data=data,
        axiom_outputs_by_surface={
            surface: [
                {"outputs": {spec["axiom"]: {"value": {"value": value}}}}
                for value in (99, 200)
            ]
        },
        tolerance=0.01,
        relative_tolerance=0,
    )
    assert report.compared_values == 1
    assert not report.mismatches
    [error] = report.errors
    assert error["case_id"] == "benunit_1" and error["variable"] == "uc_carer_element"


@pytest.mark.parametrize("full_batch", [False, True])
@pytest.mark.parametrize(
    ("element", "variable", "applies", "monthly"),
    [
        ("carer", "uc_carer_element", "positive_pe_output", 200),
        ("child", "uc_individual_child_element", "uc_first_child_element", 351.88),
        ("child", "uc_individual_child_element", "uc_subsequent_child_element", 300),
        ("child", "uc_individual_disabled_child_element", "positive_pe_output", 160),
        (
            "child",
            "uc_individual_severely_disabled_child_element",
            "positive_pe_output",
            500,
        ),
        ("lcwra", "uc_LCWRA_element", "uc_lcwra_standard_amount", 217.26),
        ("lcwra", "uc_LCWRA_element", "uc_lcwra_higher_amount", 429.80),
    ],
)
def test_uk_positive_elements_distinguish_errors_from_nonpositive_answers(
    element, variable, applies, monthly, full_batch
):
    surface = f"universal-credit-{element}-element"
    spec = uk.SURFACE_SPECS[surface]
    [output] = [
        out
        for out in spec.outputs.values()
        if out["pe"] == variable and out["applies"] == applies
    ]
    base = dict.fromkeys(spec.pe_variables, 0)
    if element == "child":
        base["uc_child_index"] = 1 if applies == "uc_first_child_element" else 2
        base["uc_is_child_born_before_child_limit"] = True
    amounts = [None, 0, math.nan, monthly * 12, -12, math.inf, -math.inf]
    rows = [
        {**base, f"{spec.entity}_id": i, variable: value}
        for i, value in enumerate(amounts, start=1)
    ]
    data = {"person_ids": [], f"{spec.entity}s": rows}
    data[f"{spec.entity}_ids"] = list(range(1, len(rows) + 1))
    queries = uk.build_axiom_request(pe_data=data, year=2026, surface=surface)["queries"]
    assert [q["entity_id"] for q in queries] == [f"{spec.entity}_4"]

    # Some callers have already run Axiom for every source row. Only the
    # fourth result should survive, just as for the single requested result.
    match = {"outputs": {output["axiom"]: {"value": {"value": monthly}}}}
    results = [match]
    if full_batch:
        results = [match if i == 4 else {"outputs": {}} for i, _ in enumerate(rows, 1)]
    report = uk.compare_outputs(
        pe_data=data,
        axiom_outputs_by_surface={surface: results},
        tolerance=0.01,
        relative_tolerance=0,
    )
    assert report.compared_values == 1
    assert not report.mismatches and not report.oracle_divergences
    assert report.errors == [
        {
            "engine": "policyengine",
            "case_id": f"{spec.entity}_{i}",
            "surface": surface,
            "variable": variable,
            "error": "missing_or_nonfinite_value",
        }
        for i in (1, 3, 6, 7)
    ]


def test_uk_carer_results_skip_nonpositive_answers_and_keep_real_mismatches():
    surface = "universal-credit-carer-element"
    output = uk.UNIVERSAL_CREDIT_CARER_OUTPUTS["carer_element"]["axiom"]
    data = {
        "person_ids": [],
        "benunit_ids": [1, 2, 3, 4],
        "benunits": [
            {"benunit_id": i, "uc_carer_element": amount}
            for i, amount in enumerate([0, 2400, -12, 1200], 1)
        ],
    }

    def compare(count):
        result = {"outputs": {output: {"value": {"value": 200}}}}
        return uk.compare_outputs(
            pe_data=data,
            axiom_outputs_by_surface={surface: [result] * count},
            tolerance=0.01,
            relative_tolerance=0,
        )

    for count in (2, 4):
        report = compare(count)
        assert report.compared_values == 2
        assert not report.errors
        [mismatch] = report.mismatches
        assert mismatch.entity_id == "benunit_4"
        assert mismatch.policyengine == 100 and mismatch.axiom == 200
    with pytest.raises(ValueError, match="produced 3 Axiom result rows"):
        compare(3)


@pytest.mark.parametrize("bad", INVALID)
def test_uk_invalid_age_flag_does_not_abort_aggregation(bad):
    members = pd.DataFrame({"person_benunit_id": [2, 3], "is_SP_age": [bad, True]})
    units = uk.add_housing_benefit_age_projection_columns(
        pd.DataFrame({"benunit_id": [2, 3]}), members
    )
    data = {"persons": members.to_dict("records"), "benunits": units.to_dict("records")}
    errors = []
    rows = uk.rows_for_surface(
        data, "housing-benefit-pension-age-tariff-income", errors
    )
    assert [row["benunit_id"] for row in rows] == [3]
    assert errors[0]["variable"] == "is_SP_age"


def test_uk_invalid_person_input_affects_only_its_benefit_unit():
    surface = "universal-credit-childcare-work-condition"
    data = {
        "persons": [],
        "person_ids": [],
        "all_persons": [{"person_benunit_id": 2, "in_work": None}],
        "benunits": [
            {"benunit_id": i, "uc_childcare_work_condition": False} for i in (2, 3)
        ],
    }
    assert uk.rows_for_surface(data, surface) == data["benunits"][1:]
    report = uk.compare_outputs(
        pe_data=data,
        axiom_outputs_by_surface={surface: [{"outputs": {}}]},
        tolerance=0.01,
        relative_tolerance=0,
    )
    [error] = report.errors
    assert error["case_id"] == "benunit_2" and error["variable"] == "in_work"


def uk_report(surface, units):
    """Compare units with Axiom results that agree with PolicyEngine's answers."""
    data = {"persons": [], "person_ids": [], "benunits": units}
    data["benunit_ids"] = [unit["benunit_id"] for unit in units]
    request = uk.build_axiom_request(pe_data=data, year=2026, surface=surface)
    [(name, spec)] = uk.SURFACE_SPECS[surface].outputs.items()
    return uk.compare_outputs(
        pe_data=data,
        axiom_outputs_by_surface={
            surface: [
                {"outputs": {spec["axiom"]: {"value": {"value": 1835}}}}
                for _ in request["queries"]
            ]
        },
        tolerance=0.01,
        relative_tolerance=0,
    )


@pytest.mark.parametrize("cap", [math.inf, math.nan, None, -math.inf])
def test_uk_unit_exempt_from_the_benefit_cap_is_left_out(cap):
    unit = {"benunit_region": "LONDON", "num_adults": 1, "num_children": 0}
    report = uk_report(
        "benefit-cap-relevant-amount",
        [
            {"benunit_id": 11, "benefit_cap": cap, **unit},
            {"benunit_id": 12, "benefit_cap": 22_020, **unit},
        ],
    )
    assert report.compared_values == 1 and not report.mismatches
    expected = [] if cap == math.inf else [("benunit_11", "benefit_cap")]
    assert [(e["case_id"], e["variable"]) for e in report.errors] == expected


@pytest.mark.parametrize(
    "surface", ["housing-benefit-entitlement", "housing-benefit-applicable-amount"]
)
@pytest.mark.parametrize("eligible", [False, True])
def test_uk_unit_without_an_adult_is_left_out_unless_eligible(surface, eligible):
    unit = dict.fromkeys(uk.SURFACE_SPECS[surface].pe_variables, 0)
    unit |= {"eldest_adult_age": -math.inf, "housing_benefit_eligible": eligible}
    report = uk_report(surface, [{"benunit_id": 11, **unit}])
    assert report.compared_values == 0 and not report.mismatches
    expected = [("benunit_11", "eldest_adult_age")] if eligible else []
    assert [(e["case_id"], e["variable"]) for e in report.errors] == expected


def test_uk_infinities_leave_other_surfaces_alone():
    unit = {
        "benunit_id": 11,
        "uc_carer_element": 1835 * 12,
        "benefit_cap": math.inf,
        "eldest_adult_age": -math.inf,
        "housing_benefit_eligible": False,
    }
    report = uk_report("universal-credit-carer-element", [unit])
    assert report.compared_values == 1 and not report.errors


def test_uk_program_runs_when_no_unit_applies(monkeypatch, tmp_path):
    # A program that doesn't compile must show up even if no unit applies.
    surface = "universal-credit-carer-element"
    program = tmp_path / uk.SURFACE_SPECS[surface].program
    program.parent.mkdir(parents=True)
    program.touch()
    monkeypatch.setattr(
        uk,
        "load_policyengine_uk_data",
        lambda **kw: {"persons": [], "person_ids": [], "benunits": []},
    )

    def broken(*, request, **kw):
        assert request["queries"] == []
        raise RuntimeError("program does not compile")

    monkeypatch.setattr(uk, "run_axiom_surface", broken)
    with pytest.raises(RuntimeError, match="does not compile"):
        uk.compare_uk_efrs(
            workspace_root=tmp_path,
            rulespec_root=tmp_path,
            axiom_rules_path=None,
            year=2026,
            sample_size=0,
            surface=surface,
            dataset="",
            data_folder=tmp_path,
            populace_year=2024,
            tolerance=0.01,
            relative_tolerance=0,
        )
