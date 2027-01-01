"""Synthetic graph tests for sampling linked inputs."""

from random import Random
from types import SimpleNamespace

import pytest

from axiom_oracles.equivalence.graph import evaluate, literal, make, variable
from axiom_oracles.equivalence.sample import CENT, _hints, samples


@pytest.mark.parametrize("fixed", [False, True])
def test_linked_draws_and_signed_crossings(fixed):
    x, total = variable("x"), variable("total")
    y = literal(0, fixed=True) if fixed else variable("y")
    fields = {"total": {"min": -2, "sample": 2}, "x": {"min": -1, "sample": 1}}
    if not fixed:
        fields["y"] = {"min": -1, "sample": 1}
    case = SimpleNamespace(
        sampling={},
        fields=fields,
        scope=[
            make("eq", total, make("add", x, y)),
            make("gte", x, -1),
            make("gte", y, -1),
        ],
        label="linked",
        axiom=make("min", total, -CENT),
        policyengine=make("max", make("sub", total, y), -CENT),
    )
    rows, counts = samples([case], seed=17, count=9)
    assert samples([case], seed=17, count=9) == (rows, counts)
    assert sum(counts.values()) == 18
    for i, (_, _, row) in enumerate(rows):
        assert row.keys() == fields.keys()
        assert all(evaluate(c, row) for c in case.scope)
        assert all((v / CENT).denominator == 1 for v in row.values())
        if i < 18:
            assert row["total" if i < 9 else "x"] == (i % 3 - 2) * CENT


def test_crossings_must_respect_input_bounds():
    x = variable("x")
    case = SimpleNamespace(
        sampling={},
        fields={"x": {"sample": 1}},
        scope=[make("gte", x, 0)],
        label="bounded",
        axiom=make("max", x, -CENT),
    )
    with pytest.raises(ValueError, match="insufficient verified thresholds"):
        samples([case], seed=17, count=1)


def test_cyclic_total_is_refused():
    x = variable("x")
    case = SimpleNamespace(scope=[make("eq", x, make("add", x, x))])
    with pytest.raises(ValueError, match="dependent sampling totals"):
        samples([case], seed=17, count=1)


@pytest.mark.parametrize("guard", [False, True])
def test_signed_partition_and_linked_crossings(guard):
    x, y, gain, loss, excess, net, cost, gross, total = map(
        variable, ["x", "y", "gain", "loss", "excess", "net", "cost", "gross", "total"]
    )
    fields = {
        k: {"sample": 4} for k in ("gain", "loss", "excess", "cost", "gross", "total")
    }
    fields.update(x={"min": -4, "sample": 2}, y={"min": -4, "sample": 2})
    # A uniformly drawn signed component would almost never yield valid gross.
    fields["net"] = {"min": -100000, "sample": 1}
    signed = make("add", x, y, literal(0, fixed=True))
    cap = 2 if guard else 1
    scope = [
        make("eq", make("sub", gain, make("add", loss, excess)), signed),
        make("lte", loss, 2),
        make("or", literal(guard, fixed=True), make("lte", loss, 1)),
        make("or", make("eq", excess, 0), make("eq", loss, cap)),
        make("or", make("eq", gain, 0), make("eq", make("add", loss, excess), 0)),
        make("eq", total, make("add", loss, cost)),
        make("eq", gross, make("add", net, cost)),
        make("gte", gross, 0),
        make("gte", x, -4),
        make("gte", y, -4),
    ]
    case = SimpleNamespace(
        sampling={},
        fields=fields,
        scope=scope,
        label="signed",
        axiom=make("max", loss, CENT),
        policyengine=make("min", signed, -cap),
    )
    count = 36
    rows, counts = samples([case], seed=17, count=count)
    assert sum(counts.values()) == 2 * count
    assert len(rows) == 3 * count
    for i, (_, _, row) in enumerate(rows):
        assert row.keys() == fields.keys()
        assert all(evaluate(c, row) for c in case.scope)
        assert all((v / CENT).denominator == 1 for v in row.values())
        if i < count:
            assert row["loss"] == CENT - (i % 3 - 1) * CENT
        elif i < 2 * count:
            assert row["x"] + row["y"] == -cap + (i % 3 - 1) * CENT
    random = [row for _, _, row in rows[2 * count :]]
    assert any(r["gain"] > 0 for r in random)
    assert any(0 < r["loss"] < cap for r in random)
    assert any(r["excess"] > 0 for r in random)

    scope.append(make("lte", loss, CENT / 2))
    with pytest.raises(ValueError, match="whole-cent sampling cap"):
        samples([case], seed=17, count=1)


def test_links_to_an_absent_spouse_are_skipped():
    hints = {
        "often_zero": ["spouse_x"],
        "not_both": [["spouse_x", "spouse_y"]],
        "share": {"y": {"pool": ["spouse_x"]}},
    }
    row = {"y": 3}
    _hints(row, hints, {}, Random(1))
    assert row == {"y": 3}
