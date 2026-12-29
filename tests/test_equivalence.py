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
