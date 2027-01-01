"""Formula shapes the recorder must read as Core does, or refuse.

The stand-in variables have only the attributes that the recorder reads. The
expected amounts follow policyengine-core 3.63.0.
"""

from types import SimpleNamespace

import numpy as np
import pytest

from axiom_oracles.equivalence.graph import evaluate, variable
from axiom_oracles.equivalence.recorder import Recorder


class Period(str):
    """A year such as 2026 or a month such as 2026-02."""

    @property
    def unit(self):
        return "month" if "-" in self else "year"

    @property
    def this_year(self):
        return Period(self[:4])


def add(*args):
    raise AssertionError("the recorder replaces Core's helper")


def standin(value_type=float, formula=None, period="year", **attributes):
    return SimpleNamespace(
        entity=SimpleNamespace(key="person"),
        value_type=value_type,
        definition_period=period,
        default_value=value_type(),
        get_formula=lambda _: formula,
        **attributes,
    )


def recorder(variables, inputs, period="2026"):
    system = SimpleNamespace(variables=variables, parameters=lambda _: {})
    return Recorder(system, Period(period), inputs, 1)


def test_formula_for_another_period_is_refused():
    # Core adds twelve capped months: 600 a year gives 600, not 100.
    def capped(person, period):
        return np.minimum(100, person("wage", period))

    variables = {"wage": standin(), "capped": standin(formula=capped, period="month")}
    rec = recorder(variables, {"wage": [variable("wage")]})
    with pytest.raises(ValueError, match="month formula in a year rule"):
        rec.var("capped", 0)
    variables["capped"].definition_period = "year"
    monthly = recorder(variables, {"wage": [variable("wage")]}, "2026-02")
    with pytest.raises(ValueError, match="year formula in a month rule"):
        monthly.var("capped", 0)


def test_helper_sum_of_two_flags_is_refused():
    # Two true NumPy flags added with + give True, so Core answers 1,000.
    def both(person, period):
        return 1000 * add(person, period, ["a", "b"])

    def alone(person, period):
        return 1000 * (add(person, period, ["a"]) + person("b", period))

    def mixed(person, period):
        return add(person, period, ["a", "wage"])

    variables = {
        "a": standin(bool),
        "b": standin(bool),
        "wage": standin(),
        "both": standin(formula=both),
        "alone": standin(formula=alone),
        "mixed": standin(formula=mixed),
        # The adds attribute starts from zero, so its flags do count.
        "counted": standin(int, adds=["a", "b"]),
    }
    inputs = {
        "a": [variable("a", "bool")],
        "b": [variable("b", "bool")],
        "wage": [variable("wage")],
    }
    rec = recorder(variables, inputs)
    with pytest.raises(ValueError, match="sum of flags a, b"):
        rec.var("both", 0)
    row = {"a": True, "b": True, "wage": 5}
    assert evaluate(rec.var("alone", 0).node, row) == 1000
    assert evaluate(rec.var("mixed", 0).node, row) == 6
    assert evaluate(rec.var("counted", 0).node, row) == 2


def test_monthly_rule_reads_yearly_facts_but_no_yearly_amounts():
    # The inputs of a monthly rule hold one month's amount. Core would give
    # the whole year's for this_year.
    def reads(name):
        return lambda person, period: person(name, period.this_year)

    variables = {
        "rent": standin(),
        "age": standin(int),
        "yearly_rent": standin(formula=reads("rent"), period="month"),
        "age_now": standin(int, formula=reads("age"), period="month"),
    }
    inputs = {"rent": [variable("rent")], "age": [variable("age", "int")]}
    rec = recorder(variables, inputs, "2026-02")
    assert evaluate(rec.var("age_now", 0).node, {"age": 61}) == 61
    with pytest.raises(ValueError, match="rent: unsupported options or period 2026"):
        rec.var("yearly_rent", 0)


def test_gate_gives_the_default_value():
    def same(person, period):
        return person("wage", period)

    gated = standin(formula=same, defined_for="open")
    gated.default_value = 7.0
    rec = recorder(
        {"wage": standin(), "open": standin(bool), "gated": gated},
        {"wage": [variable("wage")], "open": [variable("open", "bool")]},
    )
    node = rec.var("gated", 0).node
    assert evaluate(node, {"wage": 3, "open": True}) == 3
    assert evaluate(node, {"wage": 3, "open": False}) == 7
