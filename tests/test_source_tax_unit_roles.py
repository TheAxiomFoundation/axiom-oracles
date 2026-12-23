"""The Microcosm constructor's tax-unit roles reach every projection surface (axiom-oracles#633).

Ground truth is the constructor's own roles: the pinned Microcosm US artifact
carries each person's role in the person column ``tax_unit_role_input``
(``HEAD`` / ``SPOUSE`` / ``DEPENDENT``). Every expected filer, dependent and
relation below is read off those roles. No engine output is used.

Two statutory consequences are tested on top of them.

26 USC 6013(a), U.S. Code 2024 edition (govinfo USCODE-2024-title26, section
6013), verbatim:

    (a) Joint returns
    A husband and wife may make a single return jointly of income taxes under
    subtitle A, even though one of the spouses has neither gross income nor
    deductions, except as provided below:

So only a unit whose roles name a SPOUSE can file jointly.

26 USC 32(c)(1)(A)(ii)(II), U.S. Code 2024 edition (govinfo, section 32),
verbatim:

    (II) such individual (or, if the individual is married, either the
    individual or the individual's spouse) has attained age 25 but not
    attained age 65 before the close of the taxable year,

So the childless EITC age test reads the constructor's HEAD and SPOUSE only.

The simulations here are fakes that follow PolicyEngine-US 1.764.6's role
formulas, which rank by age and never read ``tax_unit_role_input``:

- ``is_tax_unit_head``: ``person.get_rank(tax_unit, -age, ~is_child) == 0``;
- ``is_tax_unit_spouse``: the next-oldest ``~is_child`` member, unless the
  unit is separated.

``tests/test_source_tax_unit_roles_live.py`` repeats the end-to-end checks on
a real PolicyEngine-US.
"""

from __future__ import annotations

import ast
import importlib.util
import subprocess
import sys
from dataclasses import replace
from itertools import product
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from axiom_oracles.adapters.axiom.tax_projection import (
    _tax_filers,
    _tax_unit_filing,
    attach_axiom_tax_inputs_to_case,
)
from axiom_oracles.adapters.policyengine.runner import PolicyEngineRunner
from axiom_oracles.adapters.taxcalc.projection import taxcalc_input_for_case
from axiom_oracles.adapters.taxsim.projection import (
    taxsim_input_for_case,
    taxsim_unprojected_inputs_for_case,
)
from axiom_oracles.bridges import tax_populace
from axiom_oracles.bridges.tax_populace import (
    project_eitc_tax_unit_inputs,
    project_tax_unit_person_contexts,
    tax_unit_filers,
)
from axiom_oracles.bridges.tax_unit_roles import (
    ROLES_ABSENT,
    ROLES_INPUTS,
    ROLES_NATIVE,
    SourceTaxUnitRoleError,
    apply_source_tax_unit_roles,
    normalize_role,
    populace_us_microsimulation,
    role_years,
    source_tax_unit_roles,
)
from axiom_oracles.core.case import Case, Concepts, Entity
from axiom_oracles.populations.populace_us import (
    TAX_UNIT_STORED_INPUTS,
    PopulaceUsCaseLoader,
    _person_entity,
    _PersonRow,
)

DATA_YEAR = 2024
YEAR = 2026
AGE_INPUT = "childless_taxpayer_or_spouse_age_eligible_for_eitc"
CASE_AGE_INPUT = f"us:statutes/26/32#input.{AGE_INPUT}"
PROPERTY_SETTINGS = settings(max_examples=200, deadline=None, derandomize=True)

# Made-up units with the shapes axiom-oracles#633 describes, as (age,
# constructor role) per member. PolicyEngine-US 1.764.6 files units 1 to 4
# jointly: its age ranking makes the adult DEPENDENT a filer.
HEAD_80_DEPENDENT_55 = [(80, "HEAD"), (55, "DEPENDENT")]
HEAD_70_DEPENDENT_40 = [(70, "HEAD"), (40, "DEPENDENT")]
HEAD_75_DEPENDENT_64 = [(75, "HEAD"), (64, "DEPENDENT")]
DEPENDENT_65_HEAD_30 = [(65, "DEPENDENT"), (30, "HEAD")]
DEPENDENT_90_COUPLE_65_64 = [(90, "DEPENDENT"), (65, "HEAD"), (64, "SPOUSE")]
ISSUE_UNITS = {
    1: HEAD_80_DEPENDENT_55,
    2: HEAD_70_DEPENDENT_40,
    3: HEAD_75_DEPENDENT_64,
    4: DEPENDENT_65_HEAD_30,
    5: DEPENDENT_90_COUPLE_65_64,
}


# ---------------------------------------------------------------------------
# A simulation that ranks roles by age, as PolicyEngine-US 1.764.6 does.
# ---------------------------------------------------------------------------


class AgeRankedSimulation:
    """PolicyEngine-US 1.764.6's role formulas over a small person table.

    With ``native=True``, #9617 reads the constructor's roles in the data
    year only. Other years rank members by age. ``subsample`` drops every input,
    as the real one rebuilds the simulation from its dataset.
    """

    def __init__(self, person_table, *, native=False, ignore_roles=False):
        self.person_ids = [int(v) for v in person_table["person_id"]]
        self.tax_unit_ids = [int(v) for v in person_table["person_tax_unit_id"]]
        self.ages = [float(v) for v in person_table["age"]]
        self.separated = [
            bool(v) for v in person_table.get("is_separated", [False] * len(self.ages))
        ]
        self.roles = (
            [normalize_role(v) for v in person_table["tax_unit_role_input"]]
            if "tax_unit_role_input" in person_table
            else [""] * len(self.ages)
        )
        self.native = native
        self.ignore_roles = ignore_roles
        variables = {"tax_unit_role_input": object()} if native else {}
        self.tax_benefit_system = SimpleNamespace(variables=variables)
        self.inputs: dict[tuple[str, int], np.ndarray] = {}
        self.set_input_calls: list[tuple[str, int]] = []

    def set_input(self, variable, period, values):
        self.set_input_calls.append((variable, int(period)))
        self.inputs[(variable, int(period))] = np.asarray(values, dtype=bool)

    def subsample(self, _size):
        self.inputs.clear()

    def calculate(self, variable, period, map_to=None):
        key = (variable, int(period))
        if key in self.inputs:
            return self.inputs[key]
        if variable == "person_id":
            return np.asarray(self.person_ids)
        if variable == "tax_unit_id":
            if map_to == "person":
                return np.asarray(self.tax_unit_ids)
            return np.asarray(list(dict.fromkeys(self.tax_unit_ids)))
        if variable == "is_tax_unit_head":
            return self._flags(int(period))[0]
        if variable == "is_tax_unit_spouse":
            return self._flags(int(period))[1]
        if variable == "is_tax_unit_dependent":
            head, spouse = role_flags(self, period)
            return ~head & ~spouse
        raise KeyError(variable)

    def _flags(self, period):
        head = np.zeros(len(self.ages), dtype=bool)
        spouse = np.zeros(len(self.ages), dtype=bool)
        for unit in sorted(set(self.tax_unit_ids)):
            members = [i for i, t in enumerate(self.tax_unit_ids) if t == unit]
            roles = [self.roles[i] for i in members]
            if self.native and period == DATA_YEAR and not self.ignore_roles and all(roles):
                for i, role in zip(members, roles):
                    head[i] = role == "HEAD"
                    spouse[i] = role == "SPOUSE"
                continue
            explicit_head = self.inputs.get(("is_tax_unit_head", period))
            adults = [i for i in members if self.ages[i] >= 18]
            # get_rank over -age: the oldest first, ties by position.
            ranked = sorted(adults, key=lambda i: (-self.ages[i], i))
            if explicit_head is not None:
                head_members = [i for i in members if explicit_head[i]]
            else:
                head_members = ranked[:1]
            for i in head_members:
                head[i] = True
            if any(self.separated[i] for i in members):
                continue
            rest = [i for i in ranked if i not in head_members]
            for i in rest[:1]:
                spouse[i] = True
        return head, spouse


def person_table(units, *, roles=True):
    """A Populace-shaped person table: one row per (age, role) member."""
    rows = []
    person_id = 0
    for tax_unit_id, members in units.items():
        for age, role in members:
            person_id += 1
            row = {"person_id": person_id, "person_tax_unit_id": tax_unit_id, "age": age}
            if roles:
                row["tax_unit_role_input"] = role
            rows.append(row)
    return pd.DataFrame(rows)


def role_flags(sim, year):
    return (
        np.asarray(sim.calculate("is_tax_unit_head", year)).astype(bool),
        np.asarray(sim.calculate("is_tax_unit_spouse", year)).astype(bool),
    )


def expected_flags(table):
    roles = [normalize_role(v) for v in table["tax_unit_role_input"]]
    return (
        np.array([r == "HEAD" for r in roles]),
        np.array([r == "SPOUSE" for r in roles]),
    )


# ---------------------------------------------------------------------------
# Reading the constructor's roles.
# ---------------------------------------------------------------------------


def test_no_role_column_means_no_supplied_roles():
    assert source_tax_unit_roles(person_table({1: HEAD_80_DEPENDENT_55}, roles=False)) is None
    assert source_tax_unit_roles(None) is None


def test_supplied_roles_are_read_per_person():
    units = {1: HEAD_80_DEPENDENT_55, 5: DEPENDENT_90_COUPLE_65_64}
    assert source_tax_unit_roles(person_table(units)) == {
        1: "HEAD",
        2: "DEPENDENT",
        3: "DEPENDENT",
        4: "HEAD",
        5: "SPOUSE",
    }


@pytest.mark.parametrize(
    "value,expected",
    [
        (b"HEAD", "HEAD"),
        ("spouse", "SPOUSE"),
        (" Dependent ", "DEPENDENT"),
        (SimpleNamespace(name="HEAD"), "HEAD"),
        ("TaxUnitRole.SPOUSE", "SPOUSE"),
        ("UNSPECIFIED", ""),
        ("", ""),
        (None, ""),
        (float("nan"), ""),
    ],
)
def test_role_values_normalize_as_the_artifact_and_enum_spell_them(value, expected):
    assert normalize_role(value) == expected


def test_a_unit_with_no_roles_is_left_to_policyengine():
    table = pd.DataFrame(
        {
            "person_id": [1, 2, 3, 4],
            "person_tax_unit_id": [10, 10, 20, 20],
            "tax_unit_role_input": ["HEAD", "DEPENDENT", "UNSPECIFIED", ""],
        }
    )
    assert source_tax_unit_roles(table) == {1: "HEAD", 2: "DEPENDENT"}


@pytest.mark.parametrize(
    "roles,message",
    [
        (["HEAD", ""], "1 of its 2 members"),
        (["HEAD", "HEAD"], "2 HEAD"),
        (["DEPENDENT", "DEPENDENT"], "0 HEAD"),
        (["HEAD", "SPOUSE", "SPOUSE"], "2 SPOUSE"),
        (["HEAD", "COUSIN"], "unknown tax_unit_role_input"),
    ],
    ids=["partly supplied", "two heads", "no head", "two spouses", "unknown role"],
)
def test_malformed_roles_raise_rather_than_fall_back(roles, message):
    """PolicyEngine-US's tax_unit_roles_supplied (#9617) raises on the same
    shapes."""
    table = pd.DataFrame(
        {
            "person_id": list(range(1, len(roles) + 1)),
            "person_tax_unit_id": [7] * len(roles),
            "tax_unit_role_input": roles,
        }
    )
    with pytest.raises(SourceTaxUnitRoleError, match=message):
        source_tax_unit_roles(table)


def test_role_years_cover_the_data_year_through_the_comparison_year():
    assert role_years(data_year=2024, year=2026) == (2022, 2023, 2024, 2025, 2026, 2027)
    assert role_years(data_year=2024, year=2024) == (2022, 2023, 2024, 2025)


@settings(max_examples=20, deadline=None, derandomize=True)
@given(data_year=st.integers(2020, 2030), year=st.integers(2020, 2030))
def test_role_inputs_cover_two_prior_years_and_one_following(data_year, year):
    table = person_table({1: HEAD_80_DEPENDENT_55})
    sim = AgeRankedSimulation(table)
    apply_source_tax_unit_roles(sim, table, data_year=data_year, year=year)
    assert {period for _, period in sim.set_input_calls} == set(
        range(min(data_year, year) - 2, max(data_year, year) + 2)
    )


# ---------------------------------------------------------------------------
# Applying them to a simulation.
# ---------------------------------------------------------------------------


def test_age_ranking_reproduces_the_issue_without_the_fix():
    """Sanity check on the fake: before the fix, the 55-year-old DEPENDENT is
    the spouse."""
    table = person_table({1: HEAD_80_DEPENDENT_55})
    head, spouse = role_flags(AgeRankedSimulation(table), YEAR)
    assert head.tolist() == [True, False]
    assert spouse.tolist() == [False, True]


def test_older_policyengine_gets_the_roles_as_inputs_for_every_role_year():
    table = person_table(ISSUE_UNITS)
    sim = AgeRankedSimulation(table)
    assert apply_source_tax_unit_roles(sim, table, data_year=DATA_YEAR, year=YEAR) == (
        ROLES_INPUTS
    )
    expected = expected_flags(table)
    for year in role_years(data_year=DATA_YEAR, year=YEAR):
        head, spouse = role_flags(sim, year)
        assert head.tolist() == expected[0].tolist()
        assert spouse.tolist() == expected[1].tolist()
    assert {call for call in sim.set_input_calls} == {
        (flag, year)
        for flag in ("is_tax_unit_head", "is_tax_unit_spouse")
        for year in role_years(data_year=DATA_YEAR, year=YEAR)
    }


def test_policyengine_with_9617_reads_roles_only_in_the_data_year():
    table = person_table(ISSUE_UNITS)
    sim = AgeRankedSimulation(table, native=True)
    assert not np.array_equal(role_flags(sim, 2022)[0], expected_flags(table)[0])
    assert apply_source_tax_unit_roles(sim, table, data_year=DATA_YEAR, year=YEAR) == (
        ROLES_NATIVE
    )
    years = role_years(data_year=DATA_YEAR, year=YEAR)
    assert set(sim.set_input_calls) == {
        (flag, year)
        for flag in ("is_tax_unit_head", "is_tax_unit_spouse")
        for year in years if year != DATA_YEAR
    }
    for year in years:
        head, spouse = role_flags(sim, year)
        assert (head.tolist(), spouse.tolist()) == tuple(
            flags.tolist() for flags in expected_flags(table)
        )
        assert sim.calculate("is_tax_unit_dependent", year).tolist() == (
            table["tax_unit_role_input"] == "DEPENDENT"
        ).tolist()


def test_a_simulation_that_does_not_follow_the_roles_raises():
    """A PolicyEngine-US whose role input is ignored must stop the run, not
    project an age-ranked unit."""
    table = person_table({1: HEAD_80_DEPENDENT_55})
    sim = AgeRankedSimulation(table, native=True, ignore_roles=True)
    with pytest.raises(SourceTaxUnitRoleError, match="is_tax_unit_spouse differs"):
        apply_source_tax_unit_roles(sim, table, data_year=DATA_YEAR, year=YEAR)


@pytest.mark.parametrize("native", [False, True])
def test_units_without_roles_keep_policyengines_own_flags(native):
    table = pd.DataFrame(
        {
            "person_id": [1, 2, 3, 4],
            "person_tax_unit_id": [1, 1, 9, 9],
            "age": [80, 55, 70, 50],
            "tax_unit_role_input": ["HEAD", "DEPENDENT", "", ""],
        }
    )
    sim = AgeRankedSimulation(table, native=native)
    assert apply_source_tax_unit_roles(sim, table, data_year=DATA_YEAR, year=YEAR) == (
        ROLES_NATIVE if native else ROLES_INPUTS
    )
    head, spouse = role_flags(sim, YEAR)
    # Unit 1 follows its roles; unit 9 keeps the age ranking (70 head, 50 spouse).
    assert head.tolist() == [True, False, True, False]
    assert spouse.tolist() == [False, False, False, True]


def test_no_supplied_roles_leaves_the_simulation_untouched():
    table = person_table({1: HEAD_80_DEPENDENT_55}, roles=False)
    sim = AgeRankedSimulation(table)
    assert apply_source_tax_unit_roles(sim, table, data_year=DATA_YEAR, year=YEAR) == (
        ROLES_ABSENT
    )
    assert sim.set_input_calls == []


def test_roles_are_matched_by_person_id_not_row_order():
    table = person_table(ISSUE_UNITS)
    shuffled = table.iloc[::-1].reset_index(drop=True)
    sim = AgeRankedSimulation(table)
    apply_source_tax_unit_roles(sim, shuffled, data_year=DATA_YEAR, year=YEAR)
    head, spouse = role_flags(sim, YEAR)
    assert (head.tolist(), spouse.tolist()) == tuple(
        flags.tolist() for flags in expected_flags(table)
    )


def test_a_simulation_person_missing_from_the_table_raises():
    """A renumbered person cannot be matched to a role; it must not silently
    keep PolicyEngine's age ranking."""
    table = person_table({1: HEAD_80_DEPENDENT_55})
    sim = AgeRankedSimulation(table)
    sim.person_ids = [1, 99]
    with pytest.raises(SourceTaxUnitRoleError, match="person_id 99"):
        apply_source_tax_unit_roles(sim, table, data_year=DATA_YEAR, year=YEAR)


def test_populace_us_microsimulation_applies_the_roles(monkeypatch):
    table = person_table({1: HEAD_80_DEPENDENT_55})
    built = []

    def microsimulation(*, dataset):
        built.append(AgeRankedSimulation(dataset.person))
        return built[-1]

    monkeypatch.setitem(
        sys.modules, "policyengine_us", SimpleNamespace(Microsimulation=microsimulation)
    )
    dataset = SimpleNamespace(person=table, time_period="2024")
    sim = populace_us_microsimulation(dataset, data_year=DATA_YEAR, year=YEAR)
    assert sim is built[0]
    head, spouse = role_flags(sim, YEAR)
    assert head.tolist() == [True, False]
    assert spouse.tolist() == [False, False]


@pytest.mark.parametrize("factory", [
    "calculate_policyengine_targets",
    "calculate_taxsim_targets",
    "calculate_policyengine_projection_inputs",
])
@settings(max_examples=6, deadline=None, derandomize=True)
@given(members=st.permutations([(80, "HEAD"), (55, "DEPENDENT"), (30, "SPOUSE")]))
def test_default_state_factories_apply_roles(factory, members):
    from axiom_oracles.bridges import state_tax_populace_runner as runner

    table = person_table({1: members})
    built = []

    class ProjectionStarted(Exception):
        pass

    class Sim(AgeRankedSimulation):
        def calculate(self, variable, period, map_to=None):
            # TAXSIM reads person IDs again for the comparison year. Stop
            # before it needs income variables or an executable.
            if variable == "person_id" and period == YEAR:
                raise ProjectionStarted
            return super().calculate(variable, period, map_to)

    def build(*, dataset):
        built.append(Sim(dataset.person))
        return built[-1]

    args = {
        "dataset": SimpleNamespace(person=table, time_period=DATA_YEAR),
        "raw_persons": table,
        "raw_tax_units": pd.DataFrame({"tax_unit_id": [1]}),
        "year": YEAR,
        "routes": [],
    }
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(sys.modules, "policyengine_us", SimpleNamespace(Microsimulation=build))
        if factory == "calculate_taxsim_targets":
            args["routes"] = [SimpleNamespace(disposition="ready", state="CA")]
            with pytest.raises(ProjectionStarted):
                runner.calculate_taxsim_targets(**args, taxsim_runner_factory=lambda _: None)
        else:
            getattr(runner, factory)(**args)
    [sim] = built
    for year in (DATA_YEAR, YEAR):
        assert [v.tolist() for v in role_flags(sim, year)] == [
            v.tolist() for v in expected_flags(table)
        ]


def test_every_microcosm_us_simulation_goes_through_the_roles():
    """Inventory direct constructors, including aliases and qualified calls."""
    root = Path(__file__).resolve().parents[1]
    builders = []
    for folder in ("axiom_oracles", "scripts"):
        for path in sorted((root / folder).rglob("*.py")):
            tree = ast.parse(path.read_text(), filename=str(path))
            constructors = {
                alias.asname or alias.name
                for node in ast.walk(tree)
                if isinstance(node, ast.ImportFrom) and node.module == "policyengine_us"
                for alias in node.names if alias.name == "Microsimulation"
            }
            calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
            for call in calls:
                func = call.func
                if not (
                    isinstance(func, ast.Name) and func.id in constructors
                    or isinstance(func, ast.Attribute) and func.attr == "Microsimulation"
                ):
                    continue
                if path.name == "run_nyc_income_tax_ecps_diagnostic.py" and any(
                    k.arg == "dataset" and isinstance(k.value, ast.Name)
                    and k.value.id in {"NYC_ECPS_DATASET", "nyc_dataset_path"}
                    for k in call.keywords
                ):
                    continue  # This diagnostic uses the separate NYC eCPS file.
                builders.append(str(path.relative_to(root)))
                assert any(
                    isinstance(c.func, ast.Name) and c.func.id == "apply_source_tax_unit_roles"
                    for c in calls
                ), path

    assert sorted(builders) == [
        "axiom_oracles/bridges/medicaid_populace.py",
        "axiom_oracles/bridges/snap_populace.py",
        "axiom_oracles/bridges/tax_populace.py",
        "axiom_oracles/bridges/tax_unit_roles.py",
        "axiom_oracles/bridges/us_populace.py",
        "axiom_oracles/populations/populace_us.py",
    ]


# ---------------------------------------------------------------------------
# The bridge: filers, filing status and person contexts move together.
# ---------------------------------------------------------------------------


def _bridge_rows(units, sim, year=YEAR):
    """Person rows as load_policyengine_tax_data builds them: the raw table
    plus PolicyEngine's role flags."""
    table = person_table(units)
    head, spouse = role_flags(sim, year)
    rows = []
    for index, raw in enumerate(table.to_dict("records")):
        rows.append(
            {
                **raw,
                "ssn_card_type": "CITIZEN",
                "is_tax_unit_head": bool(head[index]),
                "is_tax_unit_spouse": bool(spouse[index]),
                "is_tax_unit_head_or_spouse": bool(head[index] or spouse[index]),
            }
        )
    by_unit = {}
    for row in rows:
        by_unit.setdefault(row["person_tax_unit_id"], []).append(row)
    return by_unit


def _applied_sim(units):
    table = person_table(units)
    sim = AgeRankedSimulation(table)
    apply_source_tax_unit_roles(sim, table, data_year=DATA_YEAR, year=YEAR)
    return sim


@pytest.mark.parametrize(
    "tax_unit_id,filer_ages,age_test",
    [
        pytest.param(1, [80], False, id="head-80-dependent-55"),
        pytest.param(2, [70], False, id="head-70-dependent-40"),
        pytest.param(3, [75], False, id="head-75-dependent-64"),
        pytest.param(4, [30], True, id="head-30-dependent-65"),
        pytest.param(5, [65, 64], True, id="head-65-spouse-64-dependent-90"),
    ],
)
def test_bridge_filers_and_age_test_follow_the_constructor(
    tax_unit_id, filer_ages, age_test
):
    """The filers are the constructor's HEAD then SPOUSE; clause (II) reads
    only them."""
    units = {tax_unit_id: ISSUE_UNITS[tax_unit_id]}
    persons = _bridge_rows(units, _applied_sim(units))[tax_unit_id]
    assert [p["age"] for p in tax_unit_filers(persons)] == filer_ages
    contexts = project_tax_unit_person_contexts(persons)
    assert [c.is_tax_unit_dependent for c in contexts] == [
        role == "DEPENDENT" for _, role in ISSUE_UNITS[tax_unit_id]
    ]
    row = {"filing_status": "SINGLE", "adjusted_gross_income": 10_000}
    assert project_eitc_tax_unit_inputs(row=row, persons=persons)[AGE_INPUT] is (
        age_test
    )


def test_the_bridge_loader_applies_the_roles_before_policyengine_calculates(
    monkeypatch,
):
    """load_policyengine_tax_data sets the roles before its first calculate,
    so PolicyEngine's filing status is computed for the constructor's unit.

    The fake's filing status is joint exactly when a spouse flag is set, as
    PolicyEngine-US's ``tax_unit_married`` is; 26 USC 6013(a) allows a joint
    return only to "a husband and wife", and these roles name no SPOUSE.
    """
    units = {1: HEAD_80_DEPENDENT_55}
    table = person_table(units)
    sims = []
    calls_before_roles = []

    class Sim(AgeRankedSimulation):
        def calculate(self, variable, period, map_to=None):
            if not self.set_input_calls and variable not in {"person_id"}:
                calls_before_roles.append(variable)
            if variable == "filing_status":
                head, spouse = role_flags(self, period)
                return np.asarray(["JOINT" if spouse.any() else "SINGLE"])
            if variable == "is_tax_unit_head_or_spouse":
                head, spouse = role_flags(self, period)
                return head | spouse
            return super().calculate(variable, period, map_to)

    def microsimulation(*, dataset):
        sims.append(Sim(table))
        return sims[-1]

    tables = {
        "tax_unit": pd.DataFrame([{"tax_unit_id": 1, "tax_unit_weight": 1.0}]),
        "person": table,
        "household": pd.DataFrame([{}]),
    }
    monkeypatch.setitem(
        sys.modules, "policyengine_us", SimpleNamespace(Microsimulation=microsimulation)
    )
    monkeypatch.setattr(
        tax_populace,
        "load_populace_dataset",
        lambda *_a, **_k: SimpleNamespace(person=table, time_period="2024"),
    )
    monkeypatch.setattr(tax_populace, "population_table", lambda _d, kind: tables[kind])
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
    assert calls_before_roles == []
    assert pe_data["tax_unit_roles"] == ROLES_INPUTS
    assert pe_data["tax_units"]["filing_status"].tolist() == ["SINGLE"]
    persons = pe_data["persons"].to_dict("records")
    assert [p["is_tax_unit_head"] for p in persons] == [True, False]
    assert [p["is_tax_unit_spouse"] for p in persons] == [False, False]
    assert [p["age"] for p in tax_unit_filers(persons)] == [80]


# ---------------------------------------------------------------------------
# The Case loader: relations follow the same roles.
# ---------------------------------------------------------------------------


class CaseLoaderSimulation(AgeRankedSimulation):
    """The variables PopulaceUsCaseLoader reads, over one household."""

    input_variables = TAX_UNIT_STORED_INPUTS

    def calculate(self, variable, period, map_to=None):
        if variable in {"is_tax_unit_head", "is_tax_unit_spouse", "is_tax_unit_dependent", "person_id"}:
            return super().calculate(variable, period)
        n = len(self.ages)
        if map_to == "person" or variable in {"age", "tax_unit_id"}:
            values = {
                "household_id": [1] * n,
                "tax_unit_id": self.tax_unit_ids,
                "age": self.ages,
                # The loader reads these fail closed.
                "tax_exempt_interest_income": [0.0] * n,
                "qualified_dividend_income": [0.0] * n,
                "non_qualified_dividend_income": [0.0] * n,
                "non_sch_d_capital_gains": [0.0] * n,
                "farm_rent_income": [0.0] * n,
            }
        else:
            values = {"household_id": [1], "household_weight": [1.0], "state_fips": [6]}
        if variable not in values:
            raise KeyError(variable)
        return np.asarray(values[variable])


def _case_loader_cases(units, *, sample_size=None):
    table = person_table(units)
    loader = PopulaceUsCaseLoader(dataset="populace://test/populace.h5")
    sims = []

    def build(_dataset):
        sims.append(CaseLoaderSimulation(table))
        return sims[-1], SimpleNamespace(person=table, time_period="2024")

    loader._build_microsimulation_and_dataset = build
    cases = loader.load_cases(
        period=str(YEAR), case_unit="tax_unit", sample_size=sample_size
    )
    return {int(case.metadata["tax_unit_id"]): case for case in cases}


@pytest.mark.parametrize("sample_size", [None, 5])
def test_case_loader_relations_follow_the_constructor(sample_size):
    """Applied after subsample, which rebuilds the simulation."""
    cases = _case_loader_cases(ISSUE_UNITS, sample_size=sample_size)
    relations = {
        tid: [str(e.fact(Concepts.HOUSEHOLD_RELATION, "")) for e in c.entities]
        for tid, c in cases.items()
    }
    assert relations == {
        1: ["HeadOfHousehold", "Dependent"],
        2: ["HeadOfHousehold", "Dependent"],
        3: ["HeadOfHousehold", "Dependent"],
        4: ["Dependent", "HeadOfHousehold"],
        5: ["Dependent", "HeadOfHousehold", "Spouse"],
    }


@settings(max_examples=25, deadline=None, derandomize=True)
@given(ages=st.lists(st.integers(0, 100), min_size=2, max_size=6), data=st.data())
def test_tax_unit_cases_keep_all_recorded_roles(ages, data):
    roles = data.draw(st.permutations(["HEAD"] + ["DEPENDENT"] * (len(ages) - 1)))
    case = _case_loader_cases({1: list(zip(ages, roles, strict=True))})[1]
    assert [p.fact(Concepts.TAX_UNIT_RELATION) for p in case.entities] == [
        "HeadOfHousehold" if role == "HEAD" else "Child" if age < 19 else "Dependent"
        for age, role in zip(ages, roles, strict=True)
    ]


@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize("index", [0, 1, 2])
def test_a_stale_dependent_flag_for_any_member_is_rejected(native, index):
    table = person_table({1: [(40, "HEAD"), (50, "SPOUSE"), (60, "DEPENDENT")]})
    sim = AgeRankedSimulation(table, native=native)
    flags = np.array([False, False, True])
    flags[index] = not flags[index]
    sim.inputs["is_tax_unit_dependent", YEAR] = flags
    with pytest.raises(SourceTaxUnitRoleError, match="is_tax_unit_dependent"):
        apply_source_tax_unit_roles(sim, table, data_year=DATA_YEAR, year=YEAR)


def test_failed_dependent_calculation_cannot_create_an_other_adult():
    class Sim(CaseLoaderSimulation):
        def calculate(self, variable, period, map_to=None):
            if variable == "is_tax_unit_dependent":
                raise ValueError("unavailable")
            return super().calculate(variable, period, map_to)

    sim = Sim(person_table({1: HEAD_80_DEPENDENT_55}))
    loader = PopulaceUsCaseLoader(dataset="custom", microsimulation_factory=lambda _: sim)
    with pytest.raises(RuntimeError, match="is_tax_unit_dependent"):
        loader.load_cases(period=str(YEAR), case_unit="tax_unit")


@pytest.mark.parametrize("sample", [None, 1])
def test_case_membership_checked_by_person_id_after_sampling(sample):
    table = person_table({1: HEAD_80_DEPENDENT_55, 2: [(40, "HEAD")]})
    sim = CaseLoaderSimulation(table)
    sim.dataset = SimpleNamespace(person=table.iloc[::-1], time_period=DATA_YEAR)
    loader = PopulaceUsCaseLoader(dataset="custom", microsimulation_factory=lambda _: sim)
    assert len(loader.load_cases(period=str(YEAR), sample_size=sample)) == 1
    sim.tax_unit_ids[1] = 2
    with pytest.raises(ValueError, match="person_tax_unit_id"):
        loader.load_cases(period=str(YEAR), sample_size=sample)


def test_case_surface_filing_status_is_joint_only_with_a_source_spouse():
    """26 USC 6013(a): only unit 5's roles name a spouse."""
    cases = _case_loader_cases(ISSUE_UNITS)
    statuses = {
        tid: _tax_unit_filing(case, list(case.entities)).filing_status
        for tid, case in cases.items()
    }
    assert {tid for tid, status in statuses.items() if status == 1} == {5}


# ---------------------------------------------------------------------------
# Properties.
# ---------------------------------------------------------------------------

ages = st.integers(min_value=0, max_value=110)


@st.composite
def constructor_units(draw):
    """Valid constructor units in any member order: exactly one HEAD, at most
    one SPOUSE, the rest DEPENDENT, ages 0 to 110."""
    count = draw(st.integers(min_value=1, max_value=5))
    units = {}
    for tax_unit_id in range(1, count + 1):
        size = draw(st.integers(min_value=1, max_value=5))
        roles = ["HEAD"]
        if size > 1 and draw(st.booleans()):
            roles.append("SPOUSE")
        roles += ["DEPENDENT"] * (size - len(roles))
        order = draw(st.permutations(roles))
        units[tax_unit_id] = [(draw(ages), role) for role in order]
    return units


def _filers_by_role(units):
    return {
        tid: [age for age, role in members if role == "HEAD"]
        + [age for age, role in members if role == "SPOUSE"]
        for tid, members in units.items()
    }


@pytest.mark.parametrize("native", [False, True])
@PROPERTY_SETTINGS
@given(units=constructor_units())
def test_property_flags_equal_the_constructors_roles(units, native):
    table = person_table(units)
    sim = AgeRankedSimulation(table, native=native)
    apply_source_tax_unit_roles(sim, table, data_year=DATA_YEAR, year=YEAR)
    for year in role_years(data_year=DATA_YEAR, year=YEAR):
        head, spouse = role_flags(sim, year)
        expected = expected_flags(table)
        assert head.tolist() == expected[0].tolist()
        assert spouse.tolist() == expected[1].tolist()


@PROPERTY_SETTINGS
@given(units=constructor_units())
def test_property_a_source_dependent_is_never_a_bridge_filer(units):
    """The bridge's filers are exactly the constructor's HEAD, then SPOUSE."""
    by_unit = _bridge_rows(units, _applied_sim(units))
    for tid, persons in by_unit.items():
        filers = tax_unit_filers(persons)
        assert all(p["tax_unit_role_input"] != "DEPENDENT" for p in filers)
        assert [p["age"] for p in filers] == _filers_by_role(units)[tid]
        contexts = project_tax_unit_person_contexts(persons)
        assert [c.is_tax_unit_dependent for c in contexts] == [
            p["tax_unit_role_input"] == "DEPENDENT" for p in persons
        ]


def _case_rows(units, sim):
    head, spouse = role_flags(sim, YEAR)
    table = person_table(units)
    by_unit = {}
    for index, raw in enumerate(table.to_dict("records")):
        by_unit.setdefault(raw["person_tax_unit_id"], []).append(
            _PersonRow(
                person_id=raw["person_id"],
                tax_unit_id=raw["person_tax_unit_id"],
                is_tax_unit_head=bool(head[index]),
                is_tax_unit_spouse=bool(spouse[index]),
                is_tax_unit_dependent=not (head[index] or spouse[index]),
                age=int(raw["age"]),
                yearly_earned_income=8_000.0 if head[index] else 0.0,
                pregnant=False,
                disabled=False,
                blind=False,
                veteran=False,
                benefits_medicaid=False,
                non_wage_income={},
            )
        )
    return by_unit


@PROPERTY_SETTINGS
@given(units=constructor_units())
def test_property_case_surface_files_jointly_only_with_a_source_spouse(units):
    """26 USC 6013(a): joint only for "a husband and wife"."""
    for tid, rows in _case_rows(units, _applied_sim(units)).items():
        people = [_person_entity(row, i, case_unit="tax_unit") for i, row in enumerate(rows)]
        case = Case(case_id=tid, period=str(YEAR), entities=tuple(people))
        status = _tax_unit_filing(case, people).filing_status
        has_spouse = any(role == "SPOUSE" for _, role in units[tid])
        assert (status == 1) is has_spouse


@PROPERTY_SETTINGS
@given(units=constructor_units())
def test_property_bridge_and_case_loader_agree(units):
    """Same filers and the same clause (II) input on both surfaces."""
    sim = _applied_sim(units)
    bridge = _bridge_rows(units, sim)
    cases = _case_rows(units, sim)
    for tid, persons in bridge.items():
        people = [
            _person_entity(row, i, case_unit="tax_unit")
            for i, row in enumerate(cases[tid])
        ]
        head, spouse = _tax_filers(people)
        case_filer_ages = [
            int(p.fact(Concepts.PERSON_AGE, 0)) for p in (head, spouse) if p is not None
        ]
        assert case_filer_ages == [int(p["age"]) for p in tax_unit_filers(persons)]
        projected = attach_axiom_tax_inputs_to_case(
            Case(case_id=f"unit-{tid}", period=str(YEAR), entities=tuple(people))
        )
        case_age = {
            (r["entity_id"], r["name"]): r["value"]
            for r in projected.metadata["axiom_input_records"]
        }[("tax_unit", CASE_AGE_INPUT)]
        row = {"filing_status": "SINGLE", "adjusted_gross_income": 10_000}
        assert case_age is project_eitc_tax_unit_inputs(row=row, persons=persons)[
            AGE_INPUT
        ]


@PROPERTY_SETTINGS
@given(units=constructor_units(), data=st.data())
def test_property_applying_is_idempotent_and_order_free(units, data):
    table = person_table(units)
    permuted = table.iloc[data.draw(st.permutations(range(len(table))))]
    sim = AgeRankedSimulation(table)
    apply_source_tax_unit_roles(sim, permuted, data_year=DATA_YEAR, year=YEAR)
    first = role_flags(sim, YEAR)
    apply_source_tax_unit_roles(sim, table, data_year=DATA_YEAR, year=YEAR)
    second = role_flags(sim, YEAR)
    assert [f.tolist() for f in first] == [f.tolist() for f in second]


def _household_case(members):
    units = {1: members}
    rows = _case_rows(units, _applied_sim(units))[1]
    return Case(
        case_id="test-household",
        period=str(YEAR),
        facts={Concepts.STATE_CODE: "CA"},
        entities=tuple(
            _person_entity(row, i, case_unit="household") for i, row in enumerate(rows)
        ),
    )


@pytest.mark.parametrize("members", [HEAD_80_DEPENDENT_55, DEPENDENT_65_HEAD_30])
def test_policyengine_household_rows_keep_adult_dependents(members):
    case = _household_case(members)
    case = replace(case, facts={**case.facts, Concepts.RENT_PAID: 12_000})
    runner = PolicyEngineRunner()
    rows = runner._policyengine_dataset_rows([case], [])[0]
    calculator = runner._build_household_calculator_input_from_case(case)["people"]
    situation = runner._build_situation_from_case(case)["people"]
    # In both examples main places rent on the older person, even if dependent.
    assert [row["pre_subsidy_rent"] for row in rows] == [12_000, 0]
    assert [p.get("pre_subsidy_rent") for p in calculator] == [12_000, None]
    assert [p.get("pre_subsidy_rent") for p in situation.values()] == [{YEAR: 12_000}, None]
    for role in ("head", "spouse"):
        flag = f"is_tax_unit_{role}"
        expected = [source == role.upper() for _, source in members]
        assert [row[flag] for row in rows] == expected
        assert [row[flag] for row in calculator] == expected
        assert [row[flag][YEAR] for row in situation.values()] == expected


@pytest.mark.parametrize("project", [
    lambda c: PolicyEngineRunner()._policyengine_dataset_rows([c], []),
    attach_axiom_tax_inputs_to_case,
    taxsim_input_for_case,
    taxcalc_input_for_case,
    taxsim_unprojected_inputs_for_case,
])
def test_partial_case_roles_name_the_case(project):
    case = _household_case(HEAD_80_DEPENDENT_55)
    head, dependent = case.entities
    facts = dict(dependent.facts)
    del facts[Concepts.TAX_UNIT_RELATION]
    case = replace(case, entities=(head, replace(dependent, facts=facts)))
    with pytest.raises(RuntimeError, match=case.case_id):
        project(case)


@PROPERTY_SETTINGS
@given(units=constructor_units())
def test_property_case_adapters_use_the_recorded_filers(units):
    members = units[1]
    case = _household_case(members)
    expected = [role for _, role in members]
    people = list(case.entities)
    filing = _tax_unit_filing(case, people)
    assert filing.head is people[expected.index("HEAD")]
    assert filing.spouse is (people[expected.index("SPOUSE")] if "SPOUSE" in expected else None)
    rows = PolicyEngineRunner()._policyengine_dataset_rows([case], [])[0]
    assert [p["is_tax_unit_head"] for p in rows] == [r == "HEAD" for r in expected]
    assert [p["is_tax_unit_spouse"] for p in rows] == [r == "SPOUSE" for r in expected]
    taxsim = taxsim_input_for_case(case)
    taxcalc = taxcalc_input_for_case(case)
    head, *spouse = _filers_by_role(units)[1]
    assert taxsim["page"] == taxcalc["age_head"] == head
    assert taxsim["sage"] == taxcalc["age_spouse"] == (spouse or [0])[0]
    assert (taxsim["mstat"] == 2) == (taxcalc["MARS"] == 2) == bool(spouse)
    assert taxsim["depx"] == expected.count("DEPENDENT")


def test_household_roles_and_membership_survive_case_loading():
    table = person_table({1: HEAD_80_DEPENDENT_55, 2: DEPENDENT_65_HEAD_30})
    loader = PopulaceUsCaseLoader(dataset="populace://test/populace.h5")
    loader._build_microsimulation_and_dataset = lambda _: (
        CaseLoaderSimulation(table), SimpleNamespace(person=table, time_period=DATA_YEAR)
    )
    [case] = loader.load_cases(period=str(YEAR), case_unit="household")
    rows = PolicyEngineRunner()._policyengine_dataset_rows([case], [])[0]
    assert [row["is_tax_unit_head"] for row in rows] == [True, False, False, True]
    assert not any(row["is_tax_unit_spouse"] for row in rows)
    first, second = dict.fromkeys(row["tax_unit_id"] for row in rows)
    assert [row["tax_unit_id"] for row in rows] == [first, first, second, second]


@settings(max_examples=35, deadline=None, derandomize=True)
@given(units=constructor_units(), data=st.data())
def test_household_partition_matches_recorded_returns(units, data):
    rows = _case_rows(units, _applied_sim(units))
    people = data.draw(st.permutations([row for unit in rows.values() for row in unit]))
    case = Case(
        case_id="several",
        period=str(YEAR),
        entities=tuple(
            _person_entity(row, i, case_unit="household") for i, row in enumerate(people)
        ),
    )
    runner = PolicyEngineRunner()
    persons, *_, returns, ids = runner._policyengine_dataset_rows([case, case], [])
    assert len(returns) == 2 * len(units)
    assert set(ids[0]["tax_unit"]).isdisjoint(ids[1]["tax_unit"])
    expected = {frozenset(f"person-{p.person_id}" for p in group) for group in rows.values()}
    for batch in ids:
        assert {
            frozenset(p["person_id"].split("__", 1)[1] for p in persons if p["tax_unit_id"] == tid)
            for tid in batch["tax_unit"]
        } == expected
    situation = runner._build_situation_from_case(case)
    assert {frozenset(unit["members"]) for unit in situation["tax_units"].values()} == expected


def _two_return_household(**kwargs):
    rows = _case_rows(ISSUE_UNITS, _applied_sim(ISSUE_UNITS))
    return Case(
        case_id="two-returns", period=str(YEAR),
        entities=tuple(
            _person_entity(row, i, case_unit="household")
            for i, row in enumerate(rows[1] + rows[2])
        ),
        **kwargs,
    )


@pytest.mark.parametrize("missing", [None, ""])
def test_mixed_tax_unit_membership_is_refused(missing):
    case = _two_return_household()
    first, *rest = case.entities
    first = replace(first, facts={**first.facts, Concepts.TAX_UNIT_ID: missing})
    case = replace(case, entities=(first, *rest))
    runner = PolicyEngineRunner()
    with pytest.raises(RuntimeError, match="incomplete tax-unit membership"):
        runner._policyengine_dataset_rows([case], ["snap"])
    [result] = runner.run_cases([case], ["snap"])
    assert result.errors == ("Case 'two-returns' has incomplete tax-unit membership",)


@pytest.fixture(scope="module")
def main_runner(tmp_path_factory):
    # Pin origin/main at the replacement's base so the oracle survives the merge.
    path = "4ea61cc3d730d39f5d2fccf292f2d8b23bbd1d29:axiom_oracles/adapters/policyengine/runner.py"
    module = tmp_path_factory.mktemp("main") / "runner.py"
    module.write_bytes(subprocess.check_output(["git", "show", path], cwd=Path(__file__).parents[1]))
    spec = importlib.util.spec_from_file_location("axiom_oracles.adapters.policyengine.main", module)
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)
    return main.PolicyEngineRunner()


@pytest.mark.parametrize("rent,care", product([0, 12_000], [0, 6_000]))
@pytest.mark.parametrize("count,joint", product([1, 2, 3], [False, True]))
def test_situation_preserves_main_inputs(main_runner, count, joint, rent, care):
    runner = PolicyEngineRunner()
    facts = {Concepts.STATE_CODE: "CO", Concepts.RENT_PAID: rent, Concepts.CHILDCARE_EXPENSES: care}
    if joint:
        facts.update({Concepts.PROPERTY_TAX_PAID: 800, Concepts.MORTGAGE_INTEREST_PAID: 1_000,
                      Concepts.ITEMIZED_DEDUCTIONS_OTHER: 200})
    for child_unit in range(count):
        # The oldest head is on the last return, so heads[0] would misplace rent.
        members = [(i, 40 + 10 * i, "HeadOfHousehold") for i in range(count)]
        if joint:
            members.append((0, 35, "Spouse"))
        members.append((child_unit, 8, "Child"))
        sources = product([False, True], repeat=2) if count == 1 else [(True, True)]
        for roles, ids in sources:
            people = tuple(
                Entity(f"p{i}", "person", {
                    Concepts.PERSON_AGE: age, Concepts.YEARLY_EARNED_INCOME: age * 100,
                    **({Concepts.TAX_UNIT_RELATION: role} if roles else {}),
                    **({Concepts.TAX_UNIT_ID: unit} if ids else {}),
                }) for i, (unit, age, role) in enumerate(members)
            )
            case = Case("expenses", "2026-01", facts, people)
            expected = main_runner._build_situation_from_case(case, ["snap"])
            # Inputs added since that pin (axiom-oracles#614 and #615). These people
            # have no dividends, capital gain distributions or farm rent.
            for inputs in expected["people"].values():
                inputs["non_qualified_dividend_income"] = {YEAR: 0.0}
                inputs["non_sch_d_capital_gains"] = {YEAR: 0.0}
                inputs["farm_rent_income"] = {YEAR: 0.0}
            if count > 1:
                expected["tax_units"] = {}
                for person, (unit, _, role) in zip(people, members, strict=True):
                    name = f"tax_unit_{unit}" if unit else "tax_unit"
                    group = expected["tax_units"].setdefault(name, {"members": []})
                    group["members"].append(person.entity_id)
                    inputs = expected["people"][person.entity_id]
                    inputs["is_tax_unit_head"] = {YEAR: role == "HeadOfHousehold"}
                    inputs["is_tax_unit_spouse"] = {YEAR: role == "Spouse"}
            assert runner._build_situation_from_case(case, ["snap"]) == expected


def test_snap_program_preserves_returns_in_batch_preflight(monkeypatch):
    from axiom_oracles.core.results import EngineResult

    case = _two_return_household(
        facts={Concepts.RENT_PAID: 12_000, Concepts.CHILDCARE_EXPENSES: 400},
        outputs=("us:programs/snap#benefit",),
    )
    runner = PolicyEngineRunner()

    def batch(cases, outputs):
        assert outputs == ["snap_normal_allotment"]
        _, _, _, _, [spm], returns, _ = runner._policyengine_dataset_rows(cases, outputs)
        assert len(returns) == 2
        assert spm["housing_cost"] == 12_000
        assert "childcare_expenses" not in spm
        assert all(row["tax_unit_childcare_expenses"] == 0 for row in returns)
        return [EngineResult(runner.name, case.case_id, {outputs[0]: 100.0})]

    monkeypatch.setattr(runner, "_run_case_batch_once", batch)
    [result] = runner.run_cases([case])
    assert not result.errors
    assert result.values == {"snap_normal_allotment": 100.0}


@pytest.mark.parametrize(
    "output",
    ["snap", "snap_normal_allotment", "is_snap_eligible", "al_tanf", "is_adult_for_medicaid", "eitc"],
)
def test_household_expenses_keep_their_original_placement(output):
    _check_spm_expenses(output, 12_000, 2_500)


@settings(max_examples=20, deadline=None, derandomize=True)
@given(rent=st.integers(0, 80_000), childcare=st.integers(0, 25_000))
def test_property_household_expenses_are_counted_once(rent, childcare):
    _check_spm_expenses("snap", rent, childcare)


def _check_spm_expenses(output, rent, childcare):
    case = _two_return_household(
        facts={Concepts.RENT_PAID: rent, Concepts.CHILDCARE_EXPENSES: childcare}
    )
    runner = PolicyEngineRunner()
    persons, _, _, _, [spm], returns, _ = runner._policyengine_dataset_rows([case], [output])
    assert spm["housing_cost"] == rent
    assert "childcare_expenses" not in spm
    assert len(returns) == 2
    assert [row["pre_subsidy_rent"] for row in persons] == [rent, 0, 0, 0]
    assert not any(row.get("tax_unit_childcare_expenses") for row in returns)
    situation = runner._build_situation_from_case(case, [output])
    unit = situation["spm_units"]["spm_unit"]
    assert unit["housing_cost"] == {YEAR: rent}
    assert "childcare_expenses" not in unit
    assert [p.get("pre_subsidy_rent") for p in situation["people"].values()] == [
        {YEAR: rent}, None, None, None
    ]
    assert all("tax_unit_childcare_expenses" not in t for t in situation["tax_units"].values())


@pytest.mark.parametrize("problem", ["membership", "childcare", "mixed"])
def test_ambiguous_returns_produce_one_case_error(problem, monkeypatch):
    people = _two_return_household().entities
    if problem == "membership":
        people = tuple(
            replace(p, facts={k: v for k, v in p.facts.items() if k != Concepts.TAX_UNIT_ID})
            for p in people
        )
    case = Case(
        case_id="ambiguous", period=str(YEAR), entities=people,
        facts={Concepts.CHILDCARE_EXPENSES: 0 if problem == "membership" else 1000},
    )
    runner = PolicyEngineRunner()
    outputs = {"membership": ["eitc"], "childcare": ["cdcc"], "mixed": ["snap", "cdcc"]}[problem]
    monkeypatch.setattr(
        "axiom_oracles.adapters.policyengine.runner._policyengine_us_simulation",
        lambda _: SimpleNamespace(calculate=lambda key, period: {"snap": [123]}[key]),
    )
    for request in ([], outputs):
        with pytest.raises(RuntimeError, match=case.case_id):
            runner._policyengine_dataset_rows([case], request)
    [result] = runner.run_cases([case], outputs)
    assert runner.run_case(case, outputs) == result
    assert result.values == ({"snap": 123} if problem == "mixed" else {})
    assert len(result.errors) == 1
    assert case.case_id in result.errors[0]


def test_medicaid_case_with_partial_roles_is_rejected(tmp_path):
    from axiom_oracles.adapters.axiom.generic_inputs import attach_generic_inputs

    case = _household_case(HEAD_80_DEPENDENT_55)
    head, dependent = case.entities
    case = replace(case, entities=(head, replace(dependent, facts={})))
    program = tmp_path / "empty.json"
    program.write_text("{}")
    with pytest.raises(RuntimeError, match=case.case_id):
        attach_generic_inputs([case], compiled_program_path=program)


@settings(max_examples=30, deadline=None, derandomize=True)
@given(units=constructor_units(), sample=st.booleans(), roles=st.booleans())
def test_property_dataset_roles_survive_rebuilding_the_simulation(units, sample, roles):
    table = person_table(units, roles=roles)

    class Simulation(CaseLoaderSimulation):
        def subsample(self, size):
            super().subsample(size)
            self.dataset = None

    sim = Simulation(table)
    sim.dataset = SimpleNamespace(person=table, time_period=DATA_YEAR)
    loader = PopulaceUsCaseLoader(dataset="custom", microsimulation_factory=lambda _: sim)
    loader.load_cases(period=str(YEAR), sample_size=1 if sample else None)
    if not roles:
        assert not sim.set_input_calls
        return
    assert [v.tolist() for v in role_flags(sim, YEAR)] == [
        v.tolist() for v in expected_flags(table)
    ]


@pytest.mark.parametrize("first,second", [(20, 30), (30, 20)])
@pytest.mark.parametrize("age,disabled,expected", [(22, False, True), (30, False, False), (40, True, True)])
@pytest.mark.parametrize("surface", ["bridge", "case"])
def test_joint_student_age_uses_either_filer(first, second, age, disabled, expected, surface):
    table = person_table({1: [(first, "HEAD"), (second, "SPOUSE"), (age, "DEPENDENT")]})
    table["is_full_time_college_student"] = [False, False, True]
    table["is_permanently_and_totally_disabled"] = [False, False, disabled]
    if surface == "bridge":
        people = table.to_dict("records")
        context = project_tax_unit_person_contexts(people)[2]
        facts = tax_populace.project_section_152_c_person_inputs(people[2], context)
        qualifying = context.qualifying_child_under_section_152_c
    else:
        sim = CaseLoaderSimulation(table)
        sim.dataset = SimpleNamespace(person=table, time_period=DATA_YEAR)
        loader = PopulaceUsCaseLoader(dataset="custom", microsimulation_factory=lambda _: sim)
        [case] = loader.load_cases(period=str(YEAR), case_unit="tax_unit")
        projected = attach_axiom_tax_inputs_to_case(case)
        facts = {
            record["name"].split("#input.")[-1]: record["value"]
            for record in projected.metadata["axiom_input_records"]
            if record["entity_id"] == case.entities[2].entity_id
        }
        qualifying = facts["qualifying_child_under_section_152_c_as_modified_for_eitc"]
    assert facts["individual_is_younger_than_taxpayer"] is (age < 30)
    assert facts["individual_is_student"] is True
    assert facts["individual_is_permanently_and_totally_disabled"] is disabled
    assert qualifying is expected


@PROPERTY_SETTINGS
@given(units=constructor_units(), student=st.booleans(), disabled=st.booleans())
def test_property_section_152_age_agrees_with_the_case(units, student, disabled):
    """152(c)(3)(B) waives all of (A), without changing the age comparison."""
    case = _household_case(units[1])
    rows = _bridge_rows(units, _applied_sim(units))[1]
    for row in rows:
        row["is_full_time_college_student"] = student
        row["is_permanently_and_totally_disabled"] = disabled
    projected = attach_axiom_tax_inputs_to_case(case)
    ages_by_person = {
        r["entity_id"]: r["value"] for r in projected.metadata["axiom_input_records"]
        if r["name"].endswith("#input.individual_is_younger_than_taxpayer")
    }
    for person, row, context in zip(
        case.entities, rows, project_tax_unit_person_contexts(rows), strict=True
    ):
        dependent = row["tax_unit_role_input"] == "DEPENDENT"
        age = row["age"]
        younger = any(age < filer_age for filer_age, role in units[1] if role != "DEPENDENT")
        bridge = tax_populace.project_section_152_c_person_inputs(row, context)
        assert ages_by_person[person.entity_id] is younger
        assert bridge["individual_is_younger_than_taxpayer"] is younger
        assert context.qualifying_child_under_section_152_c is (
            dependent and (disabled or (younger and age < (24 if student else 19)))
        )


@pytest.mark.parametrize("entity", ["person", "tax_unit", "person_tax_unit"])
@settings(max_examples=12, deadline=None, derandomize=True)
@given(order=st.permutations(range(4)).filter(lambda p: list(p) != list(range(4))))
def test_federal_outputs_reject_reordered_simulation_ids(entity, order):
    """An array can be attached by position only in the simulation's order."""
    tables = {
        "person": person_table({1: HEAD_80_DEPENDENT_55, 2: DEPENDENT_65_HEAD_30,
                                3: [(50, "HEAD")], 4: [(40, "HEAD")]}),
        "tax_unit": pd.DataFrame({"tax_unit_id": [1, 2, 3, 4], "tax_unit_weight": 1.0}),
        "household": pd.DataFrame([{}]),
    }

    class Sim(AgeRankedSimulation):
        def calculate(self, variable, period, map_to=None):
            if variable == "tax_unit_id" and map_to is None:
                return np.array([1, 2, 3, 4])
            if variable == "filing_status":
                return np.array(["SINGLE"] * 4)
            return super().calculate(variable, period, map_to)

    sim = Sim(tables["person"])
    if entity == "person_tax_unit":
        # Move only the first dependent. Person and return order stay fixed.
        sim.tax_unit_ids[1] = next(i + 1 for i in order if i != 0)
    else:
        positions = list(order) + list(range(4, len(tables[entity])))
        tables[entity] = tables[entity].iloc[positions].reset_index(drop=True)
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(sys.modules, "policyengine_us", SimpleNamespace(Microsimulation=lambda **_: sim))
        patch.setattr(tax_populace, "load_populace_dataset", lambda *a, **kw: object())
        patch.setattr(tax_populace, "population_table", lambda _, kind: tables[kind])
        with pytest.raises(ValueError, match=f"{entity}_id"):
            tax_populace.load_policyengine_tax_data(
                year=YEAR, sample_size=0, positive_ctc_only=False, data_folder=None,
                populace_year=DATA_YEAR, tax_unit_variables=("filing_status",),
                person_variables=("is_tax_unit_head", "is_tax_unit_spouse"),
            )


@pytest.mark.parametrize("role_column", ["missing", "empty", "supplied"])
@pytest.mark.parametrize("duplicate_in", ["source", "simulation"])
@settings(max_examples=12, deadline=None, derandomize=True)
@given(person_id=st.integers(min_value=1, max_value=1000))
def test_duplicate_person_ids_are_rejected_before_applying_roles(
    duplicate_in, role_column, person_id
):
    table = person_table({1: HEAD_80_DEPENDENT_55}, roles=role_column != "missing")
    if role_column == "empty":
        table["tax_unit_role_input"] = ""
    table["person_id"] = [person_id, person_id + 1]
    sim = AgeRankedSimulation(table)
    if duplicate_in == "source":
        table["person_id"] = person_id
    sim.person_ids = [person_id, person_id]
    with pytest.raises(SourceTaxUnitRoleError, match=f"{duplicate_in}.*duplicate person_id"):
        apply_source_tax_unit_roles(sim, table, data_year=DATA_YEAR, year=YEAR)
    assert not sim.set_input_calls


@pytest.mark.parametrize("native", [False, True])
@settings(max_examples=9, deadline=None, derandomize=True)
@given(
    year=st.sampled_from([2022, 2023, 2027]),
    stale=st.sampled_from(["is_tax_unit_head", "is_tax_unit_spouse", "is_tax_unit_dependent"]),
)
def test_verify_every_year_used_by_role_calculations(native, year, stale):
    class Sim(AgeRankedSimulation):
        def calculate(self, variable, period, map_to=None):
            values = super().calculate(variable, period, map_to)
            if period == year and variable == stale:
                return ~values
            return values

    table = person_table({1: HEAD_80_DEPENDENT_55})
    sim = Sim(table, native=native)
    with pytest.raises(SourceTaxUnitRoleError, match=f"{stale}.*{year}"):
        apply_source_tax_unit_roles(sim, table, data_year=DATA_YEAR, year=YEAR)


@pytest.mark.parametrize("concept,output", [
    (Concepts.CHILDCARE_EXPENSES, "tax_unit_childcare_expenses"),
    (Concepts.CHILDCARE_EXPENSES, "income_tax"),
    (Concepts.CHILDCARE_EXPENSES, "nyc_cdcc_age_restricted_expenses"),
    (Concepts.RENT_PAID, "state_income_tax"),
    (Concepts.RENT_PAID, "pre_subsidy_rent"),
    (Concepts.RENT_PAID, "in_agi_tax"),
    (Concepts.RENT_PAID, "ca_renter_credit"),
    (Concepts.RENT_PAID, "nd_renters_refund"),
    (Concepts.RENT_PAID, "ut_homeowner_renter_relief"),
    (Concepts.RENT_PAID, "pa_property_tax_or_rent_rebate"),
    (Concepts.CHILDCARE_EXPENSES, "az_income_tax"),
    (Concepts.CHILDCARE_EXPENSES, "cdcc_relevant_expenses"),
    (Concepts.PROPERTY_TAX_PAID, "income_tax"),
    (Concepts.PROPERTY_TAX_PAID, "ny_main_income_tax"),
    (Concepts.MORTGAGE_INTEREST_PAID, "taxable_income"),
    (Concepts.MORTGAGE_INTEREST_PAID, "nc_income_tax_before_credits"),
    (Concepts.ITEMIZED_DEDUCTIONS_OTHER, "itemized_taxable_income_deductions"),
])
def test_household_expenses_cannot_be_assigned_to_one_return(concept, output):
    case = _two_return_household(facts={concept: 12_000})
    runner = PolicyEngineRunner()
    [result] = runner.run_cases([case], [output])
    assert result.errors == (f"Case 'two-returns' cannot assign {concept} to a tax unit",)
    assert runner.run_case(case, [output]).errors == result.errors


def test_multi_return_run_case_keeps_annual_boolean_period(monkeypatch):
    """Multi-return run_case shares the batch period rule: annual booleans, requested-month numerics."""
    case = replace(_two_return_household(), period="2026-01")
    runner = PolicyEngineRunner()

    var_defs = {
        "is_snap_eligible": SimpleNamespace(
            definition_period="month", value_type=bool, entity=SimpleNamespace(key="spm_unit")
        ),
        "snap": SimpleNamespace(
            definition_period="month", value_type=float, entity=SimpleNamespace(key="spm_unit")
        ),
    }

    class StubSimulation:
        def __init__(self, situation):
            self.tax_benefit_system = SimpleNamespace(variables=var_defs)
            self.populations = {
                "spm_unit": SimpleNamespace(ids=list(situation["spm_units"].keys()))
            }

        def calculate(self, variable, period):
            if variable == "is_snap_eligible":
                return [period == "2026"]
            if variable == "snap":
                return [150.0 if period == "2026-01" else 1800.0]
            raise KeyError(variable)

    stub_pe = SimpleNamespace(
        us=SimpleNamespace(
            model=SimpleNamespace(get_variable=lambda name: var_defs[name])
        )
    )
    monkeypatch.setattr(
        "axiom_oracles.adapters.policyengine.runner._policyengine_us_simulation",
        StubSimulation,
    )
    monkeypatch.setattr(
        "axiom_oracles.adapters.policyengine.runner._policyengine",
        lambda: stub_pe,
    )
    result = runner.run_case(case, ["is_snap_eligible", "snap"])
    assert not result.errors, result.errors
    assert result.values == {"is_snap_eligible": True, "snap": 150.0}


@pytest.mark.parametrize("permanent,expected", [(False, 1), (True, 4)])
def test_specific_disability_fact_decides_head_of_household(permanent, expected):
    case = _household_case(HEAD_80_DEPENDENT_55)
    head, dependent = case.entities
    dependent = replace(dependent, facts={
        **dependent.facts,
        Concepts.DISABLED: True,
        Concepts.PERMANENTLY_AND_TOTALLY_DISABLED: permanent,
    })
    case = replace(case, entities=(head, dependent))
    assert taxcalc_input_for_case(case)["MARS"] == expected
    status = _tax_unit_filing(case, list(case.entities)).filing_status
    assert status == (3 if permanent else 0)
