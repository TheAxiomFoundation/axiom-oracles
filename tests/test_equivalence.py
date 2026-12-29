"""Engine-free regression probes for the equivalence runner."""

from fractions import Fraction

import pytest

from axiom_oracles.equivalence.axiom import Program
from axiom_oracles.equivalence.graph import evaluate, make, round_even, variable


def test_exact_arithmetic_and_nonlinearity():
    x = variable("x")
    product = make("mul", x, x)
    assert product.nonlinear
    assert not make("mul", x, "0.1").nonlinear
    assert evaluate(product, {"x": "0.1"}) == Fraction(1, 100)
    for value in ("-1.015", "-1.005", "0.005", "0.015", "0.025", "1.001"):
        assert evaluate(round_even(x, 2), {"x": value}) == round(Fraction(value), 2)
    with pytest.raises(ValueError, match="divisor"):
        make("div", 1, x)
    with pytest.raises(ValueError, match="unsupported"):
        make("mystery", 1, 2)


def program(expr, **kw):
    row = dict(name="output", id="test#output", expr=expr, **kw)
    return Program({"derived": [row], "parameters": []}, "2026-01-01", "2026-12-31")


def test_refuse_partial_overlap_missing_input_bad_index_or_operator():
    inp = {"kind": "input", "name": "amount"}
    with pytest.raises(ValueError, match="output.*overlapping"):
        program(inp, versions=[{}, {"effective_from": "2026-07-01"}]).build(
            "output", {}
        )
    with pytest.raises(ValueError, match="output.*missing input amount"):
        program(inp).build("output", {})
    with pytest.raises(ValueError, match="output.*unexpected"):
        program({"kind": "unexpected"}).build("output", {})
    lookup = {"kind": "parameter_lookup", "parameter": "p", "index": inp}
    with pytest.raises(ValueError, match="output.*integral"):
        program(lookup).build("output", {"amount": "1.5"})


def test_person_scope_and_empty_relation():
    p = program(
        {
            "kind": "sum_related",
            "relation": "members",
            "current_slot": 1,
            "related_slot": 0,
            "where": {"kind": "input", "name": "eligible"},
            "value": {"kind": "input", "name": "x"},
        }
    )
    with pytest.raises(ValueError, match="members"):
        p.build("output", {}, empty={"members": " "})
    assert evaluate(p.build("output", {}, empty={"members": "No members"}), {}) == 0
    people = [
        {"eligible": True, "x": variable("a")},
        {"eligible": False, "x": 4},
        {"eligible": True, "x": variable("b")},
    ]
    assert (
        evaluate(p.build("output", {}, relations={"members": people}), {"a": 3, "b": 7})
        == 10
    )


def test_unsupported_numpy_and_python_paths_stop():
    np = pytest.importorskip("numpy")
    from axiom_oracles.equivalence.recorder import Symbol

    x = Symbol(variable("x"))
    alias = np.zeros(1)
    with pytest.raises(ValueError, match="branch"):
        bool(x > 0)
    for bad in [
        lambda: np.sin(x),
        lambda: np.add(x, 1, out=x),
        lambda: np.add(alias, x, out=alias),
        lambda: np.add(x, 1, where=False),
        lambda: x.astype(int),
        lambda: x.astype(np.float32),
        lambda: np.asarray(x),
        lambda: np.sum(x),
        lambda: np.round(x, 2, out=x),
    ]:
        with pytest.raises(ValueError):
            bad()
    assert alias[0] == 0
    with pytest.raises(ValueError):
        alias += x


def test_rule_inventory_and_grid_outputs():
    import yaml

    from axiom_oracles.equivalence.rules import ROOT, load

    for name, count in (("salt", 5), ("savers", 5), ("az-snap", 17)):
        spec = load(name)
        assert len(spec["cases"]) == count
        if grid := spec.get("grid"):
            data = yaml.safe_load(
                (ROOT.parents[1] / "comparisons" / f"{grid}.yaml").read_text()
            )
            assert data["runner"]["parameters"]["concept"].endswith("#" + spec["axiom"])


@pytest.mark.parametrize(
    ("ids", "values"),
    [
        ([], []),
        (["a"], [1]),
        (["a", "b", "c"], [1, 2, 3]),
        (["b", "a"], [1, 2]),
        (["a", "a"], [1, 2]),
        (["a", "b"], [1]),
        (["a", "b"], [1, float("nan")]),
        (["a", "b"], [float("inf"), 0]),
    ],
)
def test_untrustworthy_answers(ids, values):
    from axiom_oracles.equivalence.replay import ordered

    with pytest.raises(ValueError):
        ordered(["a", "b"], ids, values)


def test_replay_rejects_error_even_with_output(monkeypatch):
    import subprocess
    from types import SimpleNamespace

    from axiom_oracles.equivalence.replay import axiom_batch

    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(
            [], 7, '{"results": []}', "bad run"
        ),
    )
    spec = {"axis": "size", "interval": {}, "axiom": "out"}
    program = SimpleNamespace(derived={"out": {"id": "out"}})
    with pytest.raises(ValueError, match="exit 7"):
        axiom_batch(
            spec,
            program,
            "test",
            "test",
            [("a", SimpleNamespace(ax={}, relations={}), {})],
        )


def test_verdict_guards():
    from axiom_oracles.equivalence.run import verdict

    spec = {"known": [{"issue": "known"}]}
    good = {"issue": "known", "reproduced": True}
    assert verdict(spec, [good])["ok"]
    assert not verdict(spec, [])["ok"]
    assert not verdict(spec, [good, {"issue": "outside", "reproduced": True}])["ok"]
    failed = verdict(spec, [{"issue": "known", "reproduced": False}])
    assert failed["status"] == "Formula only" and not failed["ok"]
    assert verdict({}, [])["status"] == "Same"


def test_reproducible_threshold_sampling():
    from axiom_oracles.equivalence.rules import Case
    from axiom_oracles.equivalence.sample import samples

    x = variable("x")
    c = Case(
        "a",
        1,
        {"x": {"sample": 500}},
        {},
        {},
        {"x": x},
        [],
        {},
        make("min", x, 25),
        make("max", x, 50),
    )
    rows, counts = samples([c], 23, 6)
    assert samples([c], 23, 6) == (rows, counts)
    assert sum(counts.values()) == 12
    for i, (_, _, env) in enumerate(rows[:12]):
        assert env["x"] == (25 if i < 6 else 50) + Fraction(i % 3 - 1, 100)


def test_two_solver_negative_and_nonvacuity(monkeypatch):
    pytest.importorskip("z3")
    pytest.importorskip("cvc5")
    from axiom_oracles.equivalence import solver
    from axiom_oracles.equivalence.rules import Case

    x = variable("x")
    c = Case(
        "a",
        1,
        {"x": {}},
        {},
        {},
        {"x": x},
        [make("gte", x, 0)],
        {},
        make("floor", x),
        make("floor", x),
    )
    spec = {"cases": ["a"], "gap": 1}
    queries, witnesses, _ = solver.search(spec, [c], 1000)
    assert not witnesses
    assert queries[0]["z3"] == "sat"
    assert queries[1]["cvc5"] == queries[1]["z3"] == "unsat"
    with pytest.raises(ValueError, match="inventory"):
        solver.search(spec, [], 1000)
    c.scope.append(make("lt", x, 0))
    with pytest.raises(ValueError, match="empty scope"):
        solver.search(spec, [c], 1000)

    def disagree(smt, timeout):
        assert "(assert" in smt
        raise solver.Unknown("second solver")

    monkeypatch.setattr(solver, "confirm", disagree)
    with pytest.raises(solver.Unknown, match="second solver"):
        solver.search(spec, [c], 1000)


def test_solver_witness_and_mutations_at_distinct_sites():
    pytest.importorskip("z3")
    pytest.importorskip("cvc5")
    from axiom_oracles.equivalence.rules import Case
    from axiom_oracles.equivalence.solver import search

    x = variable("x")
    c = Case(
        1,
        1,
        {"x": {}},
        {},
        {},
        {"x": x},
        [make("gte", x, 0)],
        {},
        make("min", make("add", x, 1), 1),
        x,
    )
    _, found, searches = search({"cases": [1], "gap": 1}, [c], 1500)
    assert found[0][0] == "outside"
    assert (found[0][2]["x"] * 100).denominator == 1
    plants = list(searches[0].plants("axiom"))
    assert len(plants) == 3
    assert [bool(p["why"]) for p in plants] == [True, False, False]


def test_cli_never_reuses_a_previous_success(tmp_path, monkeypatch):
    import json

    from click.testing import CliRunner

    from axiom_oracles.cli import cli
    from axiom_oracles.equivalence import run

    target = tmp_path / "result.json"
    target.write_text('{"ok":true}')

    def interrupted(*args):
        raise SystemExit(9)

    monkeypatch.setattr(run, "run", interrupted)
    command = ["equivalence", "run", "salt", "-o", str(target)]
    result = CliRunner().invoke(cli, command)
    assert result.exit_code != 0 and not json.loads(target.read_text())["ok"]
    for ok, status in ((False, "Unknown"), (True, "Same")):
        report = {"status": status, "ok": ok, "witnesses": []}
        monkeypatch.setattr(run, "run", lambda *args, r=report: r)
        result = CliRunner().invoke(cli, command)
        assert result.exit_code == int(not ok)
        assert json.loads(target.read_text()) == report


def test_compare_requires_a_limit_finite_values_and_every_row():
    from types import SimpleNamespace

    from axiom_oracles.equivalence.replay import compare

    x = variable("x")
    rows = [("row", SimpleNamespace(label=1, axiom=x, policyengine=x), {"x": 3})]
    limits = {"limits": {"axiom": 0, "policyengine": 0}}
    for answers in ([], [float("nan")], [Fraction(3), Fraction(3)], [Fraction(4)]):
        with pytest.raises((ValueError, TypeError)):
            compare(limits, rows, {"axiom": [Fraction(3)], "policyengine": answers})


def test_scale_follows_loaded_table_and_rejects_missing_rows():
    pytest.importorskip("numpy")
    from axiom_oracles.equivalence.recorder import Parameters, Symbol

    class SingleAmountTaxScale:
        thresholds = (-float("inf"), 7)
        amounts = (10, 20)

    x = Symbol(variable("x"))
    scale = Parameters(SingleAmountTaxScale())
    assert evaluate(scale.calc(x, right=True).node, {"x": 7}) == 10
    assert evaluate(scale.calc(x).node, {"x": 7}) == 20
    scale.value.amounts = [10]
    with pytest.raises(ValueError):
        scale.calc(x)


def test_saver_grid_boundary_fixture_and_mapping_are_attached():
    import yaml

    from axiom_oracles.bridges import load_policyengine_registry
    from axiom_oracles.equivalence.rules import ROOT, load

    spec = load("savers")
    grid = ROOT.parents[1] / "comparisons"
    probes = yaml.safe_load(
        (grid / "fixtures" / f"{spec['grid']}-boundary-probes.yaml").read_text()
    )
    concept = yaml.safe_load((grid / f"{spec['grid']}.yaml").read_text())["runner"][
        "parameters"
    ]["concept"]
    mapping = load_policyengine_registry().mapping_for_legal_id(concept, country="us")
    assert spec["policyengine"] == mapping.policyengine_variable
    assert len(probes) == 9
    assert all(set(case["output"]) == {concept} for case in probes)
