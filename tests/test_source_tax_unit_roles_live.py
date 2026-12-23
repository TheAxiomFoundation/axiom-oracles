"""The constructor's tax-unit roles in a real PolicyEngine-US (axiom-oracles#633).

The same checks as ``tests/test_source_tax_unit_roles.py``, over a real
``policyengine_us.Microsimulation`` built from a Microcosm-shaped dataset. The
expectations come from the constructor's roles and from two statutes.

26 USC 6013(a), U.S. Code 2024 edition (govinfo USCODE-2024-title26, section
6013), verbatim:

    (a) Joint returns
    A husband and wife may make a single return jointly of income taxes under
    subtitle A, even though one of the spouses has neither gross income nor
    deductions, except as provided below:

26 USC 32(c)(1)(A)(ii)(II), U.S. Code 2024 edition (govinfo, section 32),
verbatim:

    (II) such individual (or, if the individual is married, either the
    individual or the individual's spouse) has attained age 25 but not
    attained age 65 before the close of the taxable year,

These tests run under whatever PolicyEngine-US is installed:

- one without ``tax_unit_role_input`` (before PolicyEngine/policyengine-us#9617,
  first in 2.34.0) takes the roles as ``is_tax_unit_head`` /
  ``is_tax_unit_spouse`` inputs;
- one with it reads them natively in the data year and gets explicit
  filer flags in the other years.

CI's policyengine-live and policyengine-roles-native jobs run this file under
one of each, so the two paths are checked against the same expectations. Without policyengine-us the tests
skip, unless AXIOM_ORACLES_REQUIRE_POLICYENGINE_LIVE=1 turns the skip into a
failure.
"""

from __future__ import annotations

import importlib.metadata
import os
from dataclasses import replace
from types import SimpleNamespace

import pandas as pd
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from axiom_oracles.bridges import tax_populace
from axiom_oracles.bridges.tax_populace import (
    group_person_rows_by_tax_unit,
    project_eitc_tax_unit_inputs,
    project_tax_unit_person_contexts,
    tax_unit_filers,
)
from axiom_oracles.bridges.tax_unit_roles import (
    ROLES_INPUTS,
    ROLES_NATIVE,
    SourceTaxUnitRoleError,
    policyengine_reads_role_input,
    populace_us_microsimulation,
)
from axiom_oracles.adapters.policyengine.runner import PolicyEngineRunner
from axiom_oracles.core.case import Case, Concepts, Entity
from axiom_oracles.populations.populace_us import (
    POPULACE_STORED_INPUTS,
    PopulaceUsCaseLoader,
)

REQUIRE_LIVE = os.environ.get("AXIOM_ORACLES_REQUIRE_POLICYENGINE_LIVE") == "1"
# Set by each CI job to the path its policyengine-us must take.
EXPECTED_PATH = os.environ.get("AXIOM_ORACLES_EXPECT_ROLE_PATH")
DATA_YEAR = 2024
YEAR = 2026
AGE_INPUT = "childless_taxpayer_or_spouse_age_eligible_for_eitc"

# Made-up units with the shapes axiom-oracles#633 describes: (age, constructor
# role) per member.
ISSUE_UNITS = {
    1: [(80, "HEAD"), (55, "DEPENDENT")],
    2: [(70, "HEAD"), (40, "DEPENDENT")],
    3: [(75, "HEAD"), (64, "DEPENDENT")],
    4: [(65, "DEPENDENT"), (30, "HEAD")],
    5: [(90, "DEPENDENT"), (65, "HEAD"), (64, "SPOUSE")],
}
# Clause (II) over each unit's constructor HEAD and SPOUSE.
ISSUE_AGE_TEST = {1: False, 2: False, 3: False, 4: True, 5: True}


@pytest.fixture(scope="module")
def pe():
    def unavailable(reason: str):
        if REQUIRE_LIVE:
            pytest.fail(reason)
        pytest.skip(reason)

    try:
        import policyengine_us
        from policyengine_us.data import USSingleYearDataset
    except ImportError:
        unavailable("policyengine-us is not installed")
    return SimpleNamespace(
        module=policyengine_us,
        Dataset=USSingleYearDataset,
        version=importlib.metadata.version("policyengine-us"),
    )


def populace_dataset(pe, units):
    """A Microcosm-shaped dataset: one household, SPM unit and family per tax
    unit; the HEAD and SPOUSE share a marital unit, as a married couple does."""
    persons, households, tax_units, spm_units, families, marital_units = (
        [],
        [],
        [],
        [],
        [],
        [],
    )
    person_id = 0
    marital_unit_id = 0
    for tax_unit_id, members in units.items():
        households.append(
            {"household_id": tax_unit_id, "household_weight": 1.0, "state_fips": 6}
        )
        tax_units.append({"tax_unit_id": tax_unit_id})
        spm_units.append({"spm_unit_id": tax_unit_id})
        families.append({"family_id": tax_unit_id})
        couple_unit = None
        for age, role in members:
            person_id += 1
            if role in {"HEAD", "SPOUSE"} and couple_unit is not None:
                marital = couple_unit
            else:
                marital_unit_id += 1
                marital = marital_unit_id
                marital_units.append({"marital_unit_id": marital})
                if role in {"HEAD", "SPOUSE"}:
                    couple_unit = marital
            persons.append(
                {
                    "person_id": person_id,
                    "age": float(age),
                    "employment_income": 9_000.0 if role != "DEPENDENT" else 0.0,
                    "person_household_id": tax_unit_id,
                    "person_tax_unit_id": tax_unit_id,
                    "person_spm_unit_id": tax_unit_id,
                    "person_family_id": tax_unit_id,
                    "person_marital_unit_id": marital,
                    "tax_unit_role_input": role,
                    # The Case loader stops unless the dataset stores these.
                    **dict.fromkeys(POPULACE_STORED_INPUTS, 0.0),
                }
            )
    return pe.Dataset(
        person=pd.DataFrame(persons),
        household=pd.DataFrame(households),
        tax_unit=pd.DataFrame(tax_units),
        spm_unit=pd.DataFrame(spm_units),
        family=pd.DataFrame(families),
        marital_unit=pd.DataFrame(marital_units),
        time_period=DATA_YEAR,
    )


def values(sim, variable, year):
    result = sim.calculate(variable, year)
    if hasattr(result, "decode_to_str"):
        return [str(value) for value in result.decode_to_str()]
    raw = result.values if hasattr(result, "values") else result
    return list(raw)


@pytest.fixture(scope="module")
def issue_sim(pe):
    dataset = populace_dataset(pe, ISSUE_UNITS)
    return dataset, populace_us_microsimulation(
        dataset, data_year=DATA_YEAR, year=YEAR
    )


def test_role_flags_are_the_constructors_in_every_compared_year(pe, issue_sim):
    dataset, sim = issue_sim
    roles = list(dataset.person["tax_unit_role_input"])
    for year in range(2022, 2028):
        assert [bool(v) for v in values(sim, "is_tax_unit_head", year)] == [
            role == "HEAD" for role in roles
        ]
        assert [bool(v) for v in values(sim, "is_tax_unit_spouse", year)] == [
            role == "SPOUSE" for role in roles
        ]
        assert [bool(v) for v in values(sim, "is_tax_unit_dependent", year)] == [
            role == "DEPENDENT" for role in roles
        ]


def test_the_path_matches_the_installed_policyengine(pe, issue_sim):
    _, sim = issue_sim
    native = "tax_unit_role_input" in pe.module.CountryTaxBenefitSystem().variables
    assert policyengine_reads_role_input(sim) is native
    if EXPECTED_PATH:
        assert (ROLES_NATIVE if native else ROLES_INPUTS) == EXPECTED_PATH, pe.version


def test_policyengine_files_jointly_only_with_a_constructor_spouse(pe, issue_sim):
    """26 USC 6013(a): only unit 5's roles name a spouse. PolicyEngine-US
    1.764.6 without the roles files units 1 to 4 jointly too."""
    dataset, sim = issue_sim
    statuses = dict(
        zip(
            dataset.tax_unit["tax_unit_id"],
            values(sim, "filing_status", YEAR),
            strict=True,
        )
    )
    assert {tid for tid, status in statuses.items() if status == "JOINT"} == {5}


def _bridge_and_case_surfaces(pe, monkeypatch, units):
    dataset = populace_dataset(pe, units)
    monkeypatch.setattr(
        tax_populace, "load_populace_dataset", lambda *_args, **_kwargs: dataset
    )
    pe_data = tax_populace.load_policyengine_tax_data(
        year=YEAR,
        sample_size=0,
        positive_ctc_only=False,
        data_folder=None,
        populace_year=DATA_YEAR,
        tax_unit_variables=("filing_status",),
        person_variables=(
            "is_tax_unit_head",
            "is_tax_unit_spouse",
            "is_tax_unit_head_or_spouse",
        ),
    )
    loader = PopulaceUsCaseLoader(dataset="populace://test/populace.h5")
    loader._build_microsimulation_and_dataset = lambda _dataset: (
        pe.module.Microsimulation(dataset=dataset),
        dataset,
    )
    cases = {
        int(case.metadata["tax_unit_id"]): case
        for case in loader.load_cases(period=str(YEAR), case_unit="tax_unit")
    }
    return pe_data, cases


def test_bridge_and_case_loader_describe_the_constructors_unit(pe, monkeypatch):
    pe_data, cases = _bridge_and_case_surfaces(pe, monkeypatch, ISSUE_UNITS)
    expected_mode = (
        ROLES_NATIVE
        if "tax_unit_role_input" in pe.module.CountryTaxBenefitSystem().variables
        else ROLES_INPUTS
    )
    assert pe_data["tax_unit_roles"] == expected_mode
    by_unit = group_person_rows_by_tax_unit(pe_data["persons"])
    statuses = dict(
        zip(
            pe_data["tax_units"]["tax_unit_id"],
            pe_data["tax_units"]["filing_status"],
            strict=True,
        )
    )
    for tax_unit_id, members in ISSUE_UNITS.items():
        persons = by_unit[tax_unit_id]
        constructor_filers = [age for age, role in members if role == "HEAD"] + [
            age for age, role in members if role == "SPOUSE"
        ]
        assert [int(p["age"]) for p in tax_unit_filers(persons)] == constructor_filers
        assert [
            c.is_tax_unit_dependent for c in project_tax_unit_person_contexts(persons)
        ] == [role == "DEPENDENT" for _, role in members]
        row = {"filing_status": statuses[tax_unit_id], "adjusted_gross_income": 9_000}
        projected = project_eitc_tax_unit_inputs(row=row, persons=persons)
        assert projected[AGE_INPUT] is ISSUE_AGE_TEST[tax_unit_id]
        assert (statuses[tax_unit_id] == "JOINT") is (tax_unit_id == 5)
        relations = [
            str(entity.fact(Concepts.HOUSEHOLD_RELATION, ""))
            for entity in cases[tax_unit_id].entities
        ]
        assert [entity.fact(Concepts.TAX_UNIT_RELATION) for entity in cases[tax_unit_id].entities] == relations
        assert relations == [
            {"HEAD": "HeadOfHousehold", "SPOUSE": "Spouse", "DEPENDENT": "Dependent"}[
                role
            ]
            for _, role in members
        ]


@st.composite
def constructor_units(draw):
    """Valid constructor units in any member order: one HEAD, at most one
    SPOUSE, the rest DEPENDENT."""
    units = {}
    for tax_unit_id in range(1, draw(st.integers(min_value=1, max_value=6)) + 1):
        size = draw(st.integers(min_value=1, max_value=4))
        roles = ["HEAD"]
        if size > 1 and draw(st.booleans()):
            roles.append("SPOUSE")
        roles += ["DEPENDENT"] * (size - len(roles))
        units[tax_unit_id] = [
            (draw(st.integers(min_value=0, max_value=100)), role)
            for role in draw(st.permutations(roles))
        ]
    return units


@settings(
    max_examples=6,
    deadline=None,
    derandomize=True,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
@given(units=constructor_units())
def test_property_real_policyengine_follows_any_constructor_unit(pe, units):
    """For any valid constructor units: the flags are the roles, a DEPENDENT is
    never a filer, and PolicyEngine files jointly exactly when the roles name
    a SPOUSE (26 USC 6013(a))."""
    dataset = populace_dataset(pe, units)
    sim = populace_us_microsimulation(dataset, data_year=DATA_YEAR, year=YEAR)
    roles = list(dataset.person["tax_unit_role_input"])
    assert [bool(v) for v in values(sim, "is_tax_unit_head", YEAR)] == [
        role == "HEAD" for role in roles
    ]
    assert [bool(v) for v in values(sim, "is_tax_unit_spouse", YEAR)] == [
        role == "SPOUSE" for role in roles
    ]
    statuses = dict(
        zip(dataset.tax_unit["tax_unit_id"], values(sim, "filing_status", YEAR))
    )
    for tax_unit_id, members in units.items():
        has_spouse = any(role == "SPOUSE" for _, role in members)
        assert (statuses[tax_unit_id] == "JOINT") is has_spouse


@pytest.mark.parametrize("sample_size", [None, 1])
def test_local_file_preserves_roles_through_subsampling(pe, tmp_path, monkeypatch, sample_size):
    import sys

    # The two live CI jobs install policyengine-us alone. Supply just the
    # managed entry point there, still loading the file with the real engine.
    try:
        import policyengine  # noqa: F401
    except ImportError:
        def managed(*, dataset, allow_unmanaged):
            assert allow_unmanaged
            return pe.module.Microsimulation(dataset=dataset)

        monkeypatch.setitem(
            sys.modules, "policyengine",
            SimpleNamespace(us=SimpleNamespace(managed_microsimulation=managed)),
        )
    dataset = populace_dataset(pe, {1: [(80, "HEAD"), (55, "DEPENDENT")]})
    path = str(tmp_path / "local.h5")
    dataset.save(path)
    import hashlib
    from pathlib import Path

    path_sha256 = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    [case] = PopulaceUsCaseLoader(dataset=path, dataset_sha256=path_sha256).load_cases(
        period=str(YEAR), sample_size=sample_size, case_unit="household"
    )
    assert [p.fact(Concepts.TAX_UNIT_RELATION) for p in case.entities] == [
        "HeadOfHousehold", "Dependent"
    ]


def test_live_stale_dependent_flag_is_rejected_before_filing(pe):
    dataset = populace_dataset(pe, {1: [(80, "HEAD"), (55, "DEPENDENT")]})
    dataset.person["is_tax_unit_dependent"] = [False, False]
    with pytest.raises(SourceTaxUnitRoleError, match="is_tax_unit_dependent"):
        populace_us_microsimulation(dataset, data_year=DATA_YEAR, year=YEAR)


def two_return_case():
    return household_case([
        ("parent", 40, 28_000, "HeadOfHousehold", 10),
        ("child", 8, 0, "Child", 10),
        ("other", 30, 18_000, "HeadOfHousehold", 20),
    ])


def household_case(members, state="CO", period=str(YEAR)):
    return Case(
        case_id="household",
        period=period,
        facts={Concepts.STATE_CODE: state},
        entities=tuple(
            Entity(name, "person", {
                Concepts.PERSON_AGE: age,
                Concepts.YEARLY_EARNED_INCOME: wages,
                Concepts.TAX_UNIT_RELATION: role,
                Concepts.TAX_UNIT_ID: unit,
            })
            for name, age, wages, role, unit in members
        ),
    )


@pytest.mark.parametrize("state,output,amount", [
    ("NY", "ny_tanf", 789.00), ("AZ", "az_tanf", 235.10), ("CO", "snap", 531.90),
])
def test_household_benefits_keep_main_expenses(pe, state, output, amount):
    snap = output == "snap"
    members = [
        ("parent", 30, 15_000 if snap else 3_000, "HeadOfHousehold", 10),
        ("child", 4, 0, "Child", 10),
    ]
    if not snap:
        members.append(("other", 62, 0, "HeadOfHousehold", 20))
    rent, care = (9_000, 6_000) if snap else (12_000, 0)
    base = household_case(members, state, "2026-01")
    case = replace(base, facts={
        **base.facts, Concepts.RENT_PAID: rent, Concepts.CHILDCARE_EXPENSES: care,
    })
    runner = PolicyEngineRunner()
    # Supply the reference expenses explicitly so it also works on other PE versions.
    reference = runner._build_situation_from_case(base, [output])
    reference["spm_units"]["spm_unit"]["housing_cost"] = {YEAR: rent}
    reference["people"]["parent" if snap else "other"]["pre_subsidy_rent"] = {YEAR: rent}
    if snap:
        reference["tax_units"]["tax_unit"]["tax_unit_childcare_expenses"] = {YEAR: care}
    expected = sum(values(pe.module.Simulation(situation=reference), output, case.period))
    if pe.version == "1.752.2":
        assert expected == pytest.approx(amount, abs=0.005)
    situation = runner._build_situation_from_case(case, [output])
    actual = sum(values(pe.module.Simulation(situation=situation), output, case.period))
    assert actual == pytest.approx(expected)


def test_household_tax_amounts_match_explicitly_separated_returns(pe):
    case = two_return_case()
    runner = PolicyEngineRunner()
    situation = runner._build_situation_from_case(case)
    separate = {
        **situation,
        "tax_units": {
            "parent_return": {"members": ["parent", "child"]},
            "other_return": {"members": ["other"]},
        },
    }
    outputs = ["eitc", "income_tax"]
    reference = pe.module.Simulation(situation=separate)
    expected = {key: sum(values(reference, key, YEAR)) for key in outputs}
    actual = pe.module.Simulation(situation=situation)
    assert {key: sum(values(actual, key, YEAR)) for key in outputs} == pytest.approx(expected)
    result = runner.run_case(case, outputs)
    assert not result.errors
    assert result.values == pytest.approx(expected)


def test_two_returns_with_rent_keep_the_single_return_snap_amount(pe):
    case = two_return_case()
    people = tuple(
        replace(p, facts={**p.facts, Concepts.YEARLY_EARNED_INCOME: wages})
        for p, wages in zip(case.entities, [9_000, 0, 6_000], strict=True)
    )
    case = replace(
        case, period="2026-01", entities=people,
        facts={**case.facts, Concepts.RENT_PAID: 12_000, Concepts.CHILDCARE_EXPENSES: 0},
    )
    runner = PolicyEngineRunner()
    # The same people and rent on a single return, as on the old household path.
    parent, child, other = people
    spouse = replace(other, facts={
        **other.facts, Concepts.TAX_UNIT_ID: 10, Concepts.TAX_UNIT_RELATION: "Spouse",
    })
    single = replace(case, entities=(parent, child, spouse))
    reference = pe.module.Simulation(
        situation=runner._build_situation_from_case(single, ["snap"])
    )
    expected = sum(values(reference, "snap", case.period))
    assert expected > 0
    result = runner.run_case(case, ["snap"])
    assert not result.errors, result.errors
    assert result.values["snap"] == pytest.approx(expected)


def test_batch_dataset_matches_two_explicit_returns(pe):
    """Run the batch rows in both US-only CI environments, without a default population."""
    case = two_return_case()
    outputs = ["eitc", "income_tax"]
    runner = PolicyEngineRunner()
    expected = runner.run_case(case, outputs)
    assert not expected.errors, expected.errors
    assert expected.values["eitc"] > 0

    *rows, [ids] = runner._policyengine_dataset_rows([case], outputs)
    # policyengine.py uses namespaced IDs. USSingleYearDataset takes numeric
    # IDs and prefixes each person's membership column with "person_".
    tables = {
        entity: pd.DataFrame(records)
        for entity, records in zip(
            ("person", "household", "marital_unit", "family", "spm_unit", "tax_unit"),
            rows, strict=True,
        )
    }
    for entity, table in tables.items():
        key = f"{entity}_id"
        numbers = {name: i for i, name in enumerate(ids[entity], 1)}
        table[key] = table[key].map(numbers)
        if entity != "person":
            people = tables["person"]
            people[f"person_{key}"] = people.pop(key).map(numbers)
    simulation = pe.module.Microsimulation(dataset=pe.Dataset(**tables, time_period=YEAR))
    assert len(values(simulation, "tax_unit_id", YEAR)) == 2
    actual = {key: sum(values(simulation, key, YEAR)) for key in outputs}
    assert actual == pytest.approx(expected.values, abs=0.01)


def test_multi_return_run_case_matches_annual_snap_eligibility(pe):
    """Multi-return run_case returns the annual boolean period for is_snap_eligible (P2-A)."""
    members = (
        Entity("dad", "person", {
            Concepts.PERSON_AGE: 45,
            Concepts.YEARLY_EARNED_INCOME: 40_000,
            Concepts.TAX_UNIT_RELATION: "HeadOfHousehold",
            Concepts.TAX_UNIT_ID: 1,
            Concepts.HOUSEHOLD_RELATION: "HeadOfHousehold",
        }),
        Entity("mom", "person", {
            Concepts.PERSON_AGE: 44,
            Concepts.YEARLY_EARNED_INCOME: 10_000,
            Concepts.TAX_UNIT_RELATION: "Spouse",
            Concepts.TAX_UNIT_ID: 1,
            Concepts.HOUSEHOLD_RELATION: "Other",
            Concepts.PREGNANT: True,
        }),
        Entity("kid", "person", {
            Concepts.PERSON_AGE: 10,
            Concepts.YEARLY_EARNED_INCOME: 0,
            Concepts.TAX_UNIT_RELATION: "Child",
            Concepts.TAX_UNIT_ID: 1,
            Concepts.HOUSEHOLD_RELATION: "Child",
        }),
        Entity("adultkid", "person", {
            Concepts.PERSON_AGE: 22,
            Concepts.YEARLY_EARNED_INCOME: 14_000,
            Concepts.UNEMPLOYMENT_INSURANCE_INCOME: 2_000,
            Concepts.TAX_UNIT_RELATION: "HeadOfHousehold",
            Concepts.TAX_UNIT_ID: 2,
            Concepts.HOUSEHOLD_RELATION: "Other",
        }),
    )
    case = Case("co-joint-adultkid", "2026-01", {Concepts.STATE_CODE: "CO"}, members)
    runner = PolicyEngineRunner()
    outputs = ["is_snap_eligible", "snap_normal_allotment"]
    sim = pe.module.Simulation(situation=runner._build_situation_from_case(case, outputs))
    expected_annual_eligible = bool(any(values(sim, "is_snap_eligible", YEAR)))
    expected_jan_allotment = sum(values(sim, "snap_normal_allotment", case.period))
    result = runner.run_case(case, outputs)
    assert not result.errors, result.errors
    assert bool(result.values["is_snap_eligible"]) is expected_annual_eligible
    assert result.values["snap_normal_allotment"] == pytest.approx(expected_jan_allotment)
    if pe.version == "1.752.2":
        assert not any(values(sim, "is_snap_eligible", case.period))
        assert result.values["is_snap_eligible"] is True


def test_split_household_snap_matches_explicitly_separated_returns(pe):
    """Pin CO split-household SNAP change via Medicare Part B medical deduction (P2-B)."""
    members = (
        Entity("a", "person", {
            Concepts.PERSON_AGE: 70,
            Concepts.YEARLY_EARNED_INCOME: 0,
            Concepts.SOCIAL_SECURITY_BENEFITS: 14_000,
            Concepts.DISABLED: True,
            Concepts.PERMANENTLY_AND_TOTALLY_DISABLED: False,
            Concepts.TAX_UNIT_RELATION: "HeadOfHousehold",
            Concepts.TAX_UNIT_ID: 1,
            Concepts.HOUSEHOLD_RELATION: "HeadOfHousehold",
        }),
        Entity("b", "person", {
            Concepts.PERSON_AGE: 41,
            Concepts.YEARLY_EARNED_INCOME: 22_000,
            Concepts.SELF_EMPLOYMENT_INCOME: 3_000,
            Concepts.TAX_UNIT_RELATION: "HeadOfHousehold",
            Concepts.TAX_UNIT_ID: 2,
            Concepts.HOUSEHOLD_RELATION: "Other",
        }),
        Entity("c", "person", {
            Concepts.PERSON_AGE: 25,
            Concepts.YEARLY_EARNED_INCOME: 9_000,
            Concepts.TAX_UNIT_RELATION: "HeadOfHousehold",
            Concepts.TAX_UNIT_ID: 3,
            Concepts.HOUSEHOLD_RELATION: "Other",
        }),
        Entity("d", "person", {
            Concepts.PERSON_AGE: 2,
            Concepts.YEARLY_EARNED_INCOME: 0,
            Concepts.TAX_UNIT_RELATION: "Child",
            Concepts.TAX_UNIT_ID: 3,
            Concepts.HOUSEHOLD_RELATION: "Child",
        }),
    )
    case = Case("co-three-returns-snap", "2026-01", {Concepts.STATE_CODE: "CO"}, members)
    runner = PolicyEngineRunner()
    situation = runner._build_situation_from_case(case, ["snap_normal_allotment"])
    explicit_separate = {
        **situation,
        "tax_units": {
            "ret_a": {"members": ["a"]},
            "ret_b": {"members": ["b"]},
            "ret_cd": {"members": ["c", "d"]},
        },
    }
    expected = sum(
        values(
            pe.module.Simulation(situation=explicit_separate),
            "snap_normal_allotment",
            case.period,
        )
    )
    result = runner.run_case(case, ["snap_normal_allotment"])
    assert not result.errors, result.errors
    assert result.values["snap_normal_allotment"] == pytest.approx(expected)
    if pe.version == "1.752.2":
        assert result.values["snap_normal_allotment"] == pytest.approx(81.40, abs=0.005)
        merged_people = {
            name: {
                k: v
                for k, v in data.items()
                if k not in ("is_tax_unit_head", "is_tax_unit_spouse")
            }
            for name, data in situation["people"].items()
        }
        merged_situation = {
            **situation,
            "people": merged_people,
            "tax_units": {"tax_unit": {"members": ["a", "b", "c", "d"]}},
        }
        merged = sum(
            values(
                pe.module.Simulation(situation=merged_situation),
                "snap_normal_allotment",
                case.period,
            )
        )
        assert merged == pytest.approx(31.00, abs=0.005)
