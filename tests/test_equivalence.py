"""Engine-free regression probes for the equivalence runner."""

import json
import os
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from axiom_oracles.equivalence.axiom import Program
from axiom_oracles.equivalence.graph import (
    evaluate,
    literal,
    make,
    round_even,
    variable,
)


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


def test_only_compiled_format_two(tmp_path):
    path = tmp_path / "rule.json"
    interval = {"start": "2026-01-01", "end": "2026-12-31"}
    artifact = {"program": {"derived": [], "parameters": []}}
    for fmt in ("missing", None, 1, 3, "2", 2.0, True):
        if fmt != "missing":
            artifact["artifact_format_version"] = fmt
        path.write_text(json.dumps(artifact))
        with pytest.raises(
            ValueError, match="rule.json.*artifact_format_version"
        ) as exc:
            Program.read(path, interval)
        assert str(fmt) in str(exc.value)
    artifact["artifact_format_version"] = 2
    path.write_text(json.dumps(artifact))
    assert Program.read(path, interval).derived == {}


def test_shared_input_reaches_every_owner_once(monkeypatch):
    import subprocess

    from axiom_oracles.equivalence.graph import literal
    from axiom_oracles.equivalence.replay import axiom_batch

    first = {"name": "a", "id": "left#a", "expr": {"kind": "input", "name": "x"}}
    second = dict(first, name="b", id="left#b")
    data = {"derived": [first, second], "parameters": []}
    assert Program(data, "2026-01-01", "2026-12-31").owners == {"x": {"left#input.x"}}
    second["id"] = "right#b"
    data["derived"].append(
        {
            "name": "count",
            "id": "left#count",
            "expr": {
                "kind": "count_related",
                "relation": "members",
                "current_slot": 1,
                "related_slot": 0,
                "where": {"kind": "literal", "value": {"kind": "bool", "value": True}},
            },
        }
    )
    program = Program(data, "2026-01-01", "2026-12-31")

    def capture(*args, **kwargs):
        inputs = json.loads(kwargs["input"])["dataset"]["inputs"]
        assert [r["name"] for r in inputs] == ["left#input.x", "right#input.x"]
        assert inputs[0]["value"] == inputs[1]["value"]
        return subprocess.CompletedProcess(
            [],
            0,
            json.dumps(
                {
                    "results": [
                        {
                            "entity_id": "a",
                            "outputs": {"left#a": {"value": {"value": 1}}},
                        }
                    ]
                }
            ),
        )

    monkeypatch.setattr(subprocess, "run", capture)
    spec = {"axis": "size", "interval": {}, "axiom": "a"}
    for case in (
        SimpleNamespace(ax={"x": literal(1)}, relations={}),
        SimpleNamespace(ax={}, relations={"members": [{"x": 1}]}),
    ):
        assert axiom_batch(spec, program, "test", "test", [("a", case, {})]) == [1]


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


def test_relation_without_a_filter_counts_everyone():
    people = {"members": [{"x": 2}, {"x": 3}]}
    slots = {"relation": "members", "current_slot": 1, "related_slot": 0}
    count = program({"kind": "count_related", **slots, "where": None})
    assert evaluate(count.build("output", {}, relations=people), {}) == 2
    amount = {"kind": "input", "name": "x"}
    total = program({"kind": "sum_related", **slots, "value": amount})
    assert evaluate(total.build("output", {}, relations=people), {}) == 5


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

    for name, count in (
        ("salt", 5),
        ("savers", 5),
        ("az-snap", 17),
        ("co-snap", 17),
        ("ca-snap", 17),
        ("additional-medicare", 5),
        ("self-employment", 5),
        ("niit", 5),
        ("elderly-disabled", 5),
        ("lifetime-learning", 5),
    ):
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
    assert verdict(spec, [good])["status"] == verdict({}, [])["status"] == "Unknown"
    assert verdict(spec, [good], full=True)["ok"]
    assert not verdict(spec, [], full=True)["ok"]
    for issue in ("outside", "residual:known"):
        assert not verdict(
            spec, [good, {"issue": issue, "reproduced": True}], full=True
        )["ok"]
    failed = verdict(spec, [{"issue": "known", "reproduced": False}], full=True)
    assert failed["status"] == "Formula only" and not failed["ok"]
    assert verdict({}, [], full=True)["status"] == "Same"


def test_only_full_replay_can_reproduce_a_witness():
    from axiom_oracles.equivalence.graph import literal
    from axiom_oracles.equivalence.run import known_regions, validate

    spec = {"axis": "size", "gap": 1, "limits": {"axiom": 0, "policyengine": 0.01}}
    case = SimpleNamespace(axiom=literal(1), policyengine=literal(0), label=1)
    found = [("outside", case, {})]
    rows = [(f"w{i}", case, {}) for i in range(201)]
    ax, pe = [Fraction(1)] * 201, [Fraction(0)] * 201
    report = {"witnesses": [], "full_policyengine": {}}
    with pytest.raises(ValueError, match="incomplete full replay"):
        validate(report, spec, found, rows, ax, pe, rows[:-1], pe[:-1])
    full = pe.copy()
    full[0] = Fraction(1, 100)
    validate(report, spec, found, rows, ax, pe, rows, full)
    assert report["comparison"]["status"] == "Formula only"
    assert report["witnesses"][0]["policyengine"] == 0.01
    assert not report["witnesses"][0]["reproduced"]
    report = {"witnesses": [], "full_policyengine": {}}
    full[0] = Fraction(1)
    with pytest.raises(ValueError, match="exceeds"):
        validate(report, spec, found, rows, ax, pe, rows, full)
    assert report["status"] == "Formula only"

    # A second status can fail even though the first one reproduced.
    spec.update(known=[{"issue": "k"}], cases=[1, 2])
    other = SimpleNamespace(axiom=case.axiom, policyengine=case.policyengine, label=2)
    found = [("k", case, {}), ("k", other, {})]
    rows[1] = ("w1", other, {})
    rows.append(("last", case, {}))
    ax.append(ax[0])
    pe.append(pe[0])
    full = pe.copy()
    full[1] = Fraction(1, 100)
    report = {
        "witnesses": [],
        "full_policyengine": {},
        "known": known_regions(spec, []),
    }
    validate(report, spec, found, rows, ax, pe, rows, full)
    assert report["comparison"]["status"] == "Formula only"
    assert [w["size"] for w in report["witnesses"]] == [2]
    assert [c["reproduced"] for c in report["known"][0]["cases"]] == [True, False]


def test_reproducible_threshold_sampling():
    from axiom_oracles.equivalence.rules import Case
    from axiom_oracles.equivalence.sample import full_sample, samples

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
    tests, _ = samples([c], 23)
    full = full_sample(tests)
    assert [env["x"] for _, _, env in full[:100]] == [25] * 50 + [50] * 50
    assert full[100:] == tests[1000:1100]
    with pytest.raises(ValueError, match="incomplete"):
        full_sample(tests[:-1])


@pytest.fixture
def solver():
    if not os.environ.get("AXIOM_REQUIRE_SOLVERS"):
        pytest.importorskip("z3")
        pytest.importorskip("cvc5")
    from axiom_oracles.equivalence import solver

    return solver


def test_two_solver_negative_and_nonvacuity(monkeypatch, solver):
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


def test_solver_witness_and_mutations_at_distinct_sites(solver):
    from axiom_oracles.equivalence.rules import Case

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
    _, found, searches = solver.search({"cases": [1], "gap": 1}, [c], 1500)
    assert found[0][0] == "outside"
    assert (found[0][2]["x"] * 100).denominator == 1
    plants = list(searches[0].plants("axiom"))
    assert len(plants) == 3
    assert [bool(p["why"]) for p in plants] == [True, False, False]


@pytest.mark.parametrize(
    "axis,labels", [("size", [1, 2, 3]), ("filing_status", ["a", "b", "c"])]
)
def test_solver_checks_all_cases_and_known_residuals(solver, axis, labels):
    from axiom_oracles.equivalence.graph import literal
    from axiom_oracles.equivalence.rules import Case
    from axiom_oracles.equivalence.run import known_regions

    x = variable("x")
    spec = {
        "cases": labels,
        "axis": axis,
        "gap": 1,
        "known": [{"issue": "k", "when": ["gte", "x", 2], "reason": "top range"}],
    }
    cases = [
        Case(
            label,
            1,
            {"x": {}},
            {},
            {},
            {"x": x},
            [make("gte", x, 0)],
            {},
            x,
            literal(0),
            {"k": x if i else literal(0)},
        )
        for i, label in enumerate(labels)
    ]
    queries, found, searches = solver.search(spec, cases, 1500)
    assert [c.label for issue, c, _ in found if issue == "outside"] == labels
    assert [issue for issue, _, _ in found if issue != "outside"] == ["k", "residual:k"]
    assert [len(s.additional) for s in searches] == [0, 1, 1]
    (region,) = known_regions(spec, queries)
    assert region["when"] == ["gte", "x", 2]
    assert [c["match"] for c in region["cases"]] == ["sat"] * 3
    assert [c["excess"] for c in region["cases"]] == ["sat", "unsat", "unsat"]
    spec["known"] = [{"issue": "rounding", "max_gap": 1}]
    queries, found, _ = solver.search(spec, cases, 1500)
    (region,) = known_regions(spec, queries)
    assert [c["match"] for c in region["cases"]] == ["sat", "not asked", "not asked"]
    assert [c["excess"] for c in region["cases"]] == ["sat"] * 3
    assert [c.label for issue, c, _ in found if issue == "outside"] == labels


def test_rounding_limit_and_known_region_apply_together(solver):
    from axiom_oracles.equivalence.graph import literal
    from axiom_oracles.equivalence.rules import Case

    # The answers differ by at most $1 below $50 and by $5 from there on.
    x = variable("x")
    gap = make("if", make("gte", x, 50), 5, make("if", make("gte", x, 9), 1, 0))
    scope = [make("gte", x, 0)]
    case = Case(1, 1, {"x": {}}, {}, {}, {"x": x}, scope, {}, gap, literal(0))
    rounding = {"issue": "rounding", "max_gap": 1}
    region = {"issue": "k", "when": ["gte", "x", 50]}
    spec = {"cases": [1], "axis": "size", "gap": 1}

    def outside(*known):
        found = solver.search({**spec, "known": list(known)}, [case], 1500)[1]
        return [env["x"] for issue, _, env in found if issue == "outside"]

    assert outside(rounding, region) == []
    (x,) = outside(rounding)
    assert x >= 50
    (x,) = outside(rounding, {**region, "when": ["gte", "x", 60]})
    assert 50 <= x < 60


def test_example_leaves_room_for_the_replay_limit(monkeypatch, solver):
    from axiom_oracles.equivalence.graph import literal
    from axiom_oracles.equivalence.rules import Case

    x = variable("x")

    def find(ceiling):
        scope = [make("gte", x, 0), make("lte", x, ceiling)]
        c = Case("a", 1, {"x": {}}, {}, {}, {"x": x}, scope, {}, x, literal(0))
        spec = {"cases": ["a"], "gap": 1, "limits": {"axiom": 0, "policyengine": 0.03}}
        queries, ((issue, _, env),), _ = solver.search(spec, [c], 1500)
        assert issue == "outside" and queries[-1]["z3"] == "sat"
        return env["x"]

    # A model may sit exactly at the threshold.
    monkeypatch.setattr(
        solver, "household", lambda c, m, real=solver.household: marginal(c, m, real)
    )
    seen = []

    def marginal(case, model, real):
        env = real(case, model)
        seen.append(env["x"])
        return {"x": 1} if len(seen) == 2 else env

    assert find(500) >= Fraction(103, 100)
    # Without room the marginal household is still reported.
    seen.clear()
    assert 1 <= find(1) < Fraction(103, 100)


def test_cli_requires_both_paths_or_environment(tmp_path, monkeypatch):
    from axiom_oracles.equivalence import run
    from axiom_oracles.equivalence.cli import equivalence

    names = ("--engine", "--artifacts", "--rulespec")
    for name in names:
        monkeypatch.delenv(f"AXIOM_EQUIVALENCE_{name[2:].upper()}", raising=False)
    cmd = ["run", "salt", "-o", str(tmp_path / "report")]
    runner = CliRunner()
    for missing in names:
        given = [x for name in names if name != missing for x in (name, "dummy")]
        result = runner.invoke(equivalence, [*cmd, *given])
        assert result.exit_code == 2 and missing in result.output
    dummies = [x for name in names for x in (name, "dummy")]
    result = runner.invoke(equivalence, [*cmd, *dummies])
    assert result.exit_code == 2 and "full commit" in result.output
    received = []

    def stub(rule, binary, artifacts, rulespec, timeout, *, checkpoint, scoped):
        assert callable(checkpoint) and not scoped
        received.append((binary, artifacts, rulespec))
        return {"ok": True, "status": "Same", "witnesses": []}

    monkeypatch.setattr(run, "run", stub)
    commit = "0" * 40
    env = {"AXIOM_EQUIVALENCE_ENGINE": "bin", "AXIOM_EQUIVALENCE_ARTIFACTS": "art"}
    env["AXIOM_EQUIVALENCE_RULESPEC"] = commit
    assert runner.invoke(equivalence, cmd, env=env).exit_code == 0
    assert received == [(Path("bin"), Path("art"), commit)]


def test_cli_never_reuses_a_previous_success(tmp_path, monkeypatch):
    from axiom_oracles.cli import cli
    from axiom_oracles.equivalence import run

    target = tmp_path / "result.json"
    target.write_text('{"ok":true}')

    def interrupted(*args, **kwargs):
        raise SystemExit(9)

    monkeypatch.setattr(run, "run", interrupted)
    command = [
        "equivalence",
        "run",
        "salt",
        "--engine",
        "bin",
        "--artifacts",
        "art",
        "--rulespec",
        "0" * 40,
        "-o",
        str(target),
    ]
    result = CliRunner().invoke(cli, command)
    assert result.exit_code != 0 and not json.loads(target.read_text())["ok"]
    for ok, status in ((False, "Unknown"), (True, "Same")):
        report = {"status": status, "ok": ok, "witnesses": []}
        monkeypatch.setattr(run, "run", lambda *args, r=report, **kwargs: r)
        result = CliRunner().invoke(cli, command)
        assert result.exit_code == int(not ok)
        assert json.loads(target.read_text()) == report


def test_compare_requires_a_limit_finite_values_and_every_row():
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
    table = SingleAmountTaxScale()
    scale = Parameters(table)
    assert evaluate(scale.calc(x, right=True).node, {"x": 7}) == 10
    assert evaluate(scale.calc(x).node, {"x": 7}) == 20
    table.amounts = [10]
    with pytest.raises(ValueError):
        scale.calc(x)


def test_parameter_check_tracks_row_switch_scale_and_declarative_sum():
    from axiom_oracles.equivalence.policyengine import check_country
    from axiom_oracles.equivalence.recorder import Recorder

    class Tree(dict):
        _children = ()
        __getattr__ = dict.__getitem__

    class SingleAmountTaxScale:
        thresholds = (-float("inf"), 7)
        amounts = (10, 20)

    class Year(str):
        unit = "year"

    year = Year("2026")
    params = Tree(
        enabled=True,
        table=Tree(x=3, other=9),
        scale=SingleAmountTaxScale(),
        names=["x"],
    )
    entity = SimpleNamespace(key="unit")
    variables = {
        "x": SimpleNamespace(entity=entity),
        "sum": SimpleNamespace(
            entity=entity,
            value_type=float,
            definition_period="year",
            get_formula=lambda p: None,
            adds="names",
        ),
    }
    system = SimpleNamespace(parameters={year: params}.__getitem__, variables=variables)
    reads = {}
    r = Recorder(system, year, {"x": variable("x")}, 1, reads, {"enabled": False})
    assert r.params(year).enabled is False
    assert r.params(year).table["x"] == 3
    r.params(year).scale.calc(5)
    r.var("sum")
    assert set(reads) == {("enabled",), ("table", "x"), ("scale",), ("names",)}
    params.table["other"] = 99
    check_country(system, year, reads, {})
    for key, changed in [
        ("table", Tree(x=4)),
        ("table", Tree()),
        ("enabled", 1),
        ("names", ["y"]),
    ]:
        original = params[key]
        params[key] = changed
        with pytest.raises(ValueError, match="table.x" if key == "table" else key):
            check_country(system, year, reads, {})
        params[key] = original
    params.scale.amounts = (11, 20)
    with pytest.raises(ValueError, match="scale"):
        check_country(system, year, reads, {})


def test_formula_check_compares_active_file_and_code(monkeypatch):
    import inspect

    from axiom_oracles.equivalence.policyengine import check_country, formula_at

    def first():
        pass

    def second():
        pass

    selected = {"2026": first, "2025": second}
    v = SimpleNamespace(
        get_formula=selected.__getitem__,
        entity=SimpleNamespace(key="unit"),
        definition_period="year",
        value_type=float,
        adds=None,
        subtracts=None,
        defined_for=None,
    )
    system = SimpleNamespace(variables={"target": v}, parameters=lambda p: {})
    formulas = {"target": formula_at(system, "target", "2026")}
    check_country(system, "2026", {}, formulas)
    with pytest.raises(ValueError, match="formula mismatch.*target"):
        check_country(system, "2025", {}, formulas)
    original = inspect.getsourcefile
    monkeypatch.setattr(
        inspect, "getsourcefile", lambda f: "other.py" if f is first else original(f)
    )
    with pytest.raises(ValueError, match="target"):
        check_country(system, "2026", {}, formulas)
    del system.variables["target"]
    with pytest.raises(ValueError, match="target"):
        check_country(system, "2026", {}, formulas)


def test_monthly_batch_multiplies_yearly_flows_but_not_stocks():
    from axiom_oracles.equivalence.replay import pe_batch

    person = SimpleNamespace(key="person", plural="people", ids=["a_p0"])
    unit = SimpleNamespace(key="unit", plural="units", ids=["a"])

    def yearly(quantity_type):
        return SimpleNamespace(
            entity=unit,
            definition_period="year",
            value_type=float,
            quantity_type=quantity_type,
        )

    system = SimpleNamespace(
        entities=[person, unit],
        variables={"rent": yearly("flow"), "share": yearly("stock")},
    )
    system.variables["answer"] = SimpleNamespace(entity=unit)
    inputs = {"rent": literal(500), "share": literal(1)}
    rows = [("a", SimpleNamespace(size=1, pe=inputs), {})]
    spec = {"period": "2026-02", "axis": "size", "policyengine": "answer"}
    answers = {
        "tax_unit_role_input": SimpleNamespace(decode_to_str=lambda: ["HEAD"]),
        "is_tax_unit_head": [True],
        "is_tax_unit_spouse": [False],
        "answer": [3],
    }

    def simulate(data):
        assert data["units"]["a"]["rent"] == {"2026": 6000}
        assert data["units"]["a"]["share"] == {"2026": 1}
        return SimpleNamespace(
            populations={"person": person, "unit": unit},
            calculate=lambda n, p: answers[n],
        )

    assert pe_batch(spec, system, rows, simulate) == [3]


def test_known_difference_needs_a_reason(monkeypatch, tmp_path):
    import yaml

    from axiom_oracles.equivalence import rules

    spec = yaml.safe_load((rules.ROOT / "salt.yaml").read_text())
    del spec["known"][0]["reason"]
    (tmp_path / "salt.yaml").write_text(yaml.safe_dump(spec))
    monkeypatch.setattr(rules, "ROOT", tmp_path)
    with pytest.raises(ValueError, match="1655: missing reason"):
        rules.load("salt")


def test_full_batch_checks_person_ids_roles_and_audit():
    from axiom_oracles.equivalence.replay import pe_batch

    person = SimpleNamespace(key="person", plural="people", ids=["a_p0"])
    unit = SimpleNamespace(key="unit", plural="units", ids=["a"])
    v = SimpleNamespace(entity=unit)
    system = SimpleNamespace(
        entities=[person, unit], variables={"answer": v, "audit": v}
    )
    spec = {
        "period": "2026",
        "axis": "size",
        "policyengine": "answer",
        "audit": ["audit"],
    }
    rows = [("a", SimpleNamespace(size=1, pe={}), {})]
    answers = {
        "tax_unit_role_input": SimpleNamespace(decode_to_str=lambda: ["HEAD"]),
        "is_tax_unit_head": [True],
        "is_tax_unit_spouse": [False],
        "answer": [3],
        "audit": [3],
    }

    def simulate(data):
        assert list(data["people"]) == ["a_p0"]
        return SimpleNamespace(
            populations={"person": person, "unit": unit},
            calculate=lambda n, p: answers[n],
        )

    assert pe_batch(spec, system, rows, simulate) == [3]
    for key, value in (
        ("audit", [4]),
        ("answer", [float("nan")]),
        ("is_tax_unit_head", [False]),
    ):
        original = answers[key]
        answers[key] = value
        with pytest.raises(ValueError):
            pe_batch(spec, system, rows, simulate)
        answers[key] = original
    person.ids = ["other"]
    with pytest.raises(ValueError, match="person order"):
        pe_batch(spec, system, rows, simulate)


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
