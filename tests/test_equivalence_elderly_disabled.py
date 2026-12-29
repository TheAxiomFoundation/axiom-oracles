"""Check linked Schedule R inputs against the installed formulas."""

from importlib import metadata
from random import Random

import pytest

from axiom_oracles.equivalence.graph import evaluate
from axiom_oracles.equivalence.policyengine import model
from axiom_oracles.equivalence.recorder import Recorder
from axiom_oracles.equivalence.replay import pe_batch
from axiom_oracles.equivalence.rules import bind, load
from axiom_oracles.equivalence.sample import _plan, boundary, draw


def test_schedule_r_member_inputs_and_crossings():
    pytest.importorskip("policyengine_core")
    if metadata.version("policyengine-us") != "2.276.19":
        pytest.skip("requires the US equivalence trial version")
    from policyengine_core.periods import period

    spec = load("elderly-disabled")
    rng = Random(22)
    with model(spec) as system:
        cases = [bind(spec, label, system) for label in spec["cases"]]
        rows = []
        for case in cases:
            rec = Recorder(system, period(spec["period"]), case.pe, case.size)
            case.policyengine = rec.var(spec["policyengine"]).node
            for i, member in enumerate(case.relations[spec["members"]["relation"]]):
                assert member["age"] is case.pe["age"][i]
                assert (
                    member["section_22_disability_income"]
                    is case.pe["total_disability_payments"][i]
                )
            plan = _plan(case)
            for _ in range(20):
                row = draw(case, rng, plan)
                rows.append((f"r{len(rows)}", case, row))
                hit = boundary(case.policyengine, row, "excluded_ss", 0, rng, plan[0])
                if hit and all(evaluate(test, hit[0]) for test in case.scope):
                    rows.append((f"b{len(rows)}", case, hit[0]))
        assert any(key.startswith("b") for key, _, _ in rows)
        answers = pe_batch(spec, system, rows)
        for (_, case, row), answer in zip(rows, answers, strict=True):
            assert all(evaluate(test, row) for test in case.scope)
            assert float(evaluate(case.policyengine, row)) == pytest.approx(
                float(answer), abs=spec["limits"]["policyengine"]
            )
