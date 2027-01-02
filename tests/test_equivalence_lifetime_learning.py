"""Check filer matching and education operations against the installed programs."""

import os
from importlib import metadata
from itertools import product
from pathlib import Path
from random import Random

import numpy as np
import pytest

from axiom_oracles.equivalence.axiom import Program
from axiom_oracles.equivalence.graph import evaluate, make, variable
from axiom_oracles.equivalence.policyengine import model, parameter_value
from axiom_oracles.equivalence.recorder import Entity, Recorder
from axiom_oracles.equivalence.replay import axiom_batch, pe_batch
from axiom_oracles.equivalence.rules import bind, load
from axiom_oracles.equivalence.sample import draw


@pytest.fixture
def joint():
    pytest.importorskip("policyengine_core")
    if metadata.version("policyengine-us") != "2.276.19":
        pytest.skip("requires the US equivalence trial version")
    from policyengine_core.periods import period

    spec = load("lifetime-learning")
    with model(spec) as system:
        case = bind(spec, "JOINT", system)
        rec = Recorder(system, period(spec["period"]), case.pe, case.size)
        yield spec, case, rec


def test_member_reductions_and_projection(joint):
    from policyengine_core.simulations import Simulation

    spec, case, rec = joint
    unit = Entity(rec, "tax_unit")
    year = rec.period
    claimed = "claimed_as_dependent_on_another_return"
    ssn = "has_ssn_valid_for_work"
    bar = "is_barred_from_education_credits_by_dependency"
    identification = "filer_meets_lifetime_learning_credit_identification_requirements"

    def probes(group):
        a, b = group.members(claimed, year), group.members(ssn, year)
        return group.any(a & b), group.all(a | b), group(identification, year)

    rng = Random(79)
    rows = []
    # Exercise both orders of a mixed-ID couple and both directions of projection.
    for i, (a, b, x, y) in enumerate(product((False, True), repeat=4)):
        row = draw(case, rng)
        row.update(primary_claimed=a, spouse_claimed=b, primary_ssn=x, spouse_ssn=y)
        rows.append((str(i), case, row))

    def simulate(data):
        sim = Simulation(tax_benefit_system=rec.system, situation=data)
        for recorded, actual in zip(
            probes(unit), probes(sim.populations["tax_unit"]), strict=True
        ):
            assert [
                evaluate(recorded.node, row) for _, _, row in rows
            ] == actual.tolist()
        barred = unit.members(bar, year)
        assert [
            evaluate(item.node, row) for _, _, row in rows for item in barred.items
        ] == sim.calculate(bar, year).tolist()
        return sim

    pe_batch(spec, rec.system, rows, simulate)
    for reduce in (unit.all, unit.any):
        with pytest.raises(ValueError):
            reduce(unit.members("qualified_tuition_expenses", year))


def test_marginal_scale_against_core(joint):
    _, _, rec = joint
    unit = Entity(rec, "tax_unit")
    path = "gov.irs.credits.education.american_opportunity_credit.amount"
    params = rec.parameters
    for key in path.split("."):
        params = params[key]
    scale = params._value
    amounts = unit.members("qualified_tuition_expenses", rec.period)
    answers = params.calc(amounts)
    assert params._reads[tuple(path.split("."))] == parameter_value(scale)
    for boundary in scale.thresholds:
        for delta in (-0.01, 0, 0.01):
            pair = np.array([boundary + delta, boundary + delta + 117])
            env = dict(primary_net_tuition=pair[0], spouse_net_tuition=pair[1])
            actual = [float(evaluate(item.node, env)) for item in answers.items]
            np.testing.assert_allclose(actual, scale.calc(pair), rtol=0, atol=1e-10)
    with pytest.raises(ValueError):
        params.calc(amounts, right=True)


def test_filer_facts_and_mixed_elections(joint):
    spec, case, rec = joint
    engine = os.getenv("AXIOM_EQUIVALENCE_ENGINE")
    artifacts = os.getenv("AXIOM_EQUIVALENCE_ARTIFACTS")
    if not (engine and artifacts):
        pytest.skip("requires the trial's compiled program and engine")
    path = Path(artifacts) / (spec["artifact"] + ".json")
    program = Program.read(path, spec["interval"])
    case.translate(spec, program, rec.system, {})
    relation = spec["members"]["relation"]
    assert program.member_slot(relation) == 0
    for i, person in enumerate(case.relations[relation]):
        assert person["is_taxpayer"] is case.pe["is_tax_unit_head"][i]
        assert person["is_spouse"] is case.pe["is_tax_unit_spouse"][i]

    rows = []
    for i, (first, second, student) in enumerate(
        product((False, True), (False, True), ("primary", "spouse"))
    ):
        row = {
            k: False if v.get("kind") == "bool" else 0 for k, v in case.fields.items()
        }
        row.update(
            tax=1900,
            magi=165000,
            primary_ssn=first,
            spouse_ssn=second,
            identified=first and second,
        )
        for role, cost in (("primary", 3200), ("spouse", 7800)):
            aotc = role == student and row["identified"]
            facts = dict(
                tuition=cost,
                aid=150,
                net_tuition=cost - 150,
                statement=True,
                prior=1 if aotc else 4,
                credential=aotc,
                half_time=aotc,
                ein=aotc,
                aotc=aotc,
                llc=not aotc,
            )
            row.update({f"{role}_{key}": value for key, value in facts.items()})
        assert all(evaluate(c, row) for c in case.scope)
        rows.append((str(i), case, row))
    ax = axiom_batch(spec, program, path, engine, rows)
    pe = pe_batch(spec, rec.system, rows)
    assert ax == [evaluate(case.axiom, row) for _, _, row in rows]
    assert len(set(ax)) >= 3
    for (_, _, row), a, b in zip(rows, ax, pe, strict=True):
        assert (
            abs(float(b - evaluate(case.policyengine, row)))
            <= spec["limits"]["policyengine"]
        )
        assert abs(float(a - b)) <= spec["limits"]["policyengine"]


def test_product_relaxation_preserves_order_and_rechecks_candidates():
    z3 = pytest.importorskip("z3")
    from axiom_oracles.equivalence.rules import Case
    from axiom_oracles.equivalence.solver import Search, check, products

    x, y, z = z3.Reals("x y z")
    assert check(products(z3.And(x >= 0, y <= z, x * y > z * x)), 2000)[0] is None
    # Relaxation admits a spurious product. The exact query must reject it.
    a, b = variable("a"), variable("b")
    root = make("mul", a, make("div", b, 2))
    case = Case(
        1,
        1,
        {"a": {}, "b": {}},
        {},
        {},
        {},
        [make("eq", a, 2), make("eq", b, 3)],
        {},
        root,
        a,
    )
    search = Search(case, 2000)
    assert search.query(make("gt", root, 3))[0] is None
    assert search.query(make("eq", root, 3))[0] == {"a": 2, "b": 3}
