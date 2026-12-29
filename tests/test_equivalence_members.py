"""Member operations against the installed Core reduction and US helper."""

from importlib import metadata
from itertools import product
from types import SimpleNamespace

import numpy as np
import pytest

from axiom_oracles.equivalence.graph import evaluate, variable
from axiom_oracles.equivalence.policyengine import model
from axiom_oracles.equivalence.recorder import Entity, Recorder, Symbol


def test_member_mask_and_sum_against_policyengine():
    try:
        installed = metadata.version("policyengine-us")
    except metadata.PackageNotFoundError:
        pytest.skip("requires the US equivalence environment")
    if installed != "2.276.19":
        pytest.skip("requires the US equivalence trial version")

    from policyengine_core.periods import period
    from policyengine_core.populations import GroupPopulation, Population

    amount = "payroll_tax_gross_wages"
    mask = "is_tax_unit_dependent"
    year = period("2026")
    with model({"parameters": [], "variables": [amount, mask]}) as system:
        from policyengine_us.entities import Person, TaxUnit
        from policyengine_us.tools.general import tax_unit_non_dep_sum

        class Inputs(Population):
            def __call__(self, name, when):
                assert when == year
                return self.data[name]

        for size in (1, 2):
            inputs = {
                name: [variable(f"{name}_{i}", kind) for i in range(size)]
                for name, kind in ((amount, "money"), (mask, "bool"))
            }
            recorded = Entity(Recorder(system, year, inputs, size), "tax_unit")
            raw = recorded.members(amount, year)
            total = recorded.sum(raw)
            filtered = tax_unit_non_dep_sum(amount, recorded, year)

            people = Inputs(Person)
            people.count = size
            unit = GroupPopulation(TaxUnit, people)
            unit.count = 1
            unit.members_entity_id = np.zeros(size, dtype=int)
            for flags in product((False, True), repeat=size):
                people.data = {
                    amount: np.arange(1, size + 1, dtype=np.float32),
                    mask: np.asarray(flags),
                }
                env = {
                    n.value: v.item()
                    for name, nodes in inputs.items()
                    for n, v in zip(nodes, people.data[name], strict=True)
                }
                values = unit.members(amount, year)
                assert [evaluate(x.node, env) for x in raw.items] == values.tolist()
                assert evaluate(total.node, env) == unit.sum(values).item()
                expected = tax_unit_non_dep_sum(amount, unit, year)
                assert evaluate(filtered.node, env) == expected.item()


def test_member_operations_refuse_mismatches_and_untracked_conversions():
    person = SimpleNamespace(entity=SimpleNamespace(key="person"))
    system = SimpleNamespace(parameters=lambda _: {}, variables={"x": person})
    inputs = {"x": [variable("x")]}
    a, b = [Entity(Recorder(system, "y", inputs, 1), "tax_unit") for _ in range(2)]
    x = a.members("x", "y")
    for bad in (
        lambda: np.asarray(x),
        lambda: bool(x),
        lambda: np.multiply(x, x, out=x),
        lambda: x * b.members("x", "y"),
        lambda: np.sin(x),
        lambda: b.sum(x),
        lambda: a.sum(Symbol(variable("x"))),
        lambda: a.members("x", "y", ["ADD"]),
    ):
        with pytest.raises(ValueError):
            bad()


def test_only_matching_storage_cast_and_scalar_identity():
    from axiom_oracles.equivalence.graph import make

    x, y = variable("x"), variable("y")
    stored = Symbol(make("add", x, y), storage=np.float32)
    assert stored.astype(float).node is stored.node
    assert Symbol(make("add", x, y)).astype(stored.dtype).node is stored.node
    for bad in (
        lambda: Symbol(x).astype(float),
        lambda: Symbol(make("add", y, x)).astype(stored.dtype),
        lambda: Symbol(x).astype(np.float32),
        lambda: np.zeros(2, np.float32) + stored,
        lambda: np.ones(1, np.float32) + stored,
    ):
        with pytest.raises((ValueError, TypeError)):
            bad()


def test_nested_add_and_schedule_d_against_policyengine():
    pytest.importorskip("policyengine_core")
    if metadata.version("policyengine-us") != "2.276.19":
        pytest.skip("requires the US equivalence trial version")

    from policyengine_core.periods import period
    from policyengine_core.simulations import Simulation

    from axiom_oracles.equivalence.replay import pe_batch
    from axiom_oracles.equivalence.rules import bind, load

    spec = load("niit")
    year = period(spec["period"])
    with model(spec) as system:
        from policyengine_us.tools.general import tax_unit_non_dep_add
        from policyengine_us.variables.gov.irs.tax.federal_income.capital_gains.filer_schedule_d_lines import (
            filer_schedule_d_lines,
        )

        case = bind(spec, "JOINT", system)
        unit = Entity(Recorder(system, year, case.pe, case.size), "tax_unit")
        names = ["net_capital_gains", "non_sch_d_capital_gains"]

        def probes(group):
            people = group.members
            return [
                *filer_schedule_d_lines(group, year),
                tax_unit_non_dep_add(group, year, names),
                group.sum(~people("is_tax_unit_dependent", year)),
                group.sum(np.maximum(0, people("long_term_capital_gains", year))),
            ]

        symbolic = probes(unit)
        rng = np.random.default_rng(11)
        rows = [
            (
                str(i),
                case,
                {
                    k: False if v.get("kind") == "bool" else int(rng.integers(-8, 9))
                    for k, v in case.fields.items()
                },
            )
            for i in range(12)
        ]

        def simulate(data):
            sim = Simulation(tax_benefit_system=system, situation=data)
            live = probes(sim.populations["tax_unit"])
            for node, answers in zip(symbolic, live, strict=True):
                assert [
                    evaluate(node.node, row) for _, _, row in rows
                ] == answers.tolist()
            return sim

        pe_batch(spec, system, rows, simulate)


def test_select_priority_and_default_against_numpy():
    conditions = [Symbol(variable(k, "bool")) for k in ("first", "second")]
    result = np.select(conditions, [3, 7], default=0)
    for flags in product((False, True), repeat=2):
        env = dict(zip(("first", "second"), flags, strict=True))
        assert evaluate(result.node, env) == np.select(flags, [3, 7], default=0).item()
    with pytest.raises(ValueError):
        np.select(conditions, [1])
    with pytest.raises(ValueError):
        np.select([Symbol(variable("money"))], [1])


def test_member_comparisons_and_masks_against_numpy():
    person = SimpleNamespace(entity=SimpleNamespace(key="person"))
    system = SimpleNamespace(parameters=lambda _: {}, variables={"x": person})
    inputs = {"x": [variable("a"), variable("b")]}
    unit = Entity(Recorder(system, "y", inputs, 2), "tax_unit")
    values = unit.members("x", "y")
    mask = (values >= 3) & ~(values >= 5)
    for pair in product(range(2, 6), repeat=2):
        data = np.asarray(pair)
        expected = (data >= 3) & ~(data >= 5)
        env = dict(zip(("a", "b"), pair, strict=True))
        assert evaluate(unit.sum(mask).node, env) == expected.sum()
        for masked in (values * mask, mask * values):
            assert evaluate(unit.sum(masked).node, env) == (data * expected).sum()
