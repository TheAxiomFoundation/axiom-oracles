"""A scalar DAG. Identity matters: two equal literals can be distinct error sites."""

import math
import operator
from contextvars import ContextVar
from dataclasses import dataclass, field
from fractions import Fraction
from functools import lru_cache

source = ContextVar("source", default="input")
CMP = {
    "eq": operator.eq,
    "ne": operator.ne,
    "lt": operator.lt,
    "lte": operator.le,
    "gt": operator.gt,
    "gte": operator.ge,
}
BINARY = {**CMP, "sub": operator.sub, "mul": operator.mul, "div": operator.truediv}
REDUCE = dict(add=sum, min=min, max=max, **{"and": all, "or": any})
BOOLEAN = {"and", "or", "not", *CMP}


@dataclass(frozen=True, eq=False, slots=True)
class Node:
    op: str
    args: tuple["Node", ...] = ()
    value: Fraction | str | bool | None = None
    kind: str = "money"
    source: str = field(default_factory=source.get)

    @property
    def constant(self):
        if self.op in ("number", "bool", "fixed"):
            return self.value
        if self.op == "input":
            return None
        args = [x.constant for x in self.args]
        return None if None in args else calculate(self.op, args)

    @property
    def nonlinear(self):
        return self.op == "mul" and all(x.constant is None for x in self.args)


def literal(value, *, fixed=False):
    if isinstance(value, Node):
        return value
    boolean = isinstance(value, bool)
    v = value if boolean else Fraction(str(value))
    kind = "bool" if boolean else "int" if v.denominator == 1 else "money"
    return Node(
        "fixed" if fixed else "bool" if boolean else "number", value=v, kind=kind
    )


def variable(name, kind="money"):
    if kind not in {"bool", "int", "money"}:
        raise ValueError(f"{name}: unsupported type {kind}")
    return Node("input", value=name, kind=kind)


def make(op, *values):
    args = tuple(map(literal, values))
    size = len(args)
    if (
        op in BINARY
        and size == 2
        or op in REDUCE
        and size
        or op in ("floor", "ceil", "not")
        and size == 1
    ):
        operands = args
    elif op == "if" and size == 3 and args[0].kind == "bool":
        operands = args[1:]
    else:
        raise ValueError(f"{source.get()}: unsupported {op} with {size} arguments")
    types = {x.kind for x in operands}
    if "bool" in types:
        if len(types) != 1 or op not in {"and", "or", "not", "if", "eq", "ne"}:
            raise ValueError(f"{source.get()}: invalid boolean in {op}")
    elif op in {"and", "or", "not"}:
        raise ValueError(f"{source.get()}: expected booleans in {op}")
    if op == "div" and args[1].constant in (None, 0):
        raise ValueError(f"{source.get()}: zero or variable divisor")
    if op in BOOLEAN or types == {"bool"}:
        kind = "bool"
    elif op in ("floor", "ceil") or (types == {"int"} and op != "div"):
        kind = "int"
    else:
        kind = "money"
    return Node(op, args, kind=kind)


def calculate(op, args):
    if op == "round":
        return round(args[0], int(args[1]))
    if op in BINARY:
        return BINARY[op](*args)
    if op in REDUCE:
        return REDUCE[op](args)
    if op == "not":
        return not args[0]
    if op == "if":
        return args[1] if args[0] else args[2]
    if op in ("floor", "ceil"):
        return Fraction(getattr(math, op)(args[0]))
    raise ValueError(f"unknown operation {op}")


@lru_cache(maxsize=1024)
def nodes(root):
    seen = set()

    def visit(x):
        if x not in seen:
            seen.add(x)
            for arg in x.args:
                yield from visit(arg)
            yield x

    return list(visit(root))


def evaluate(root, inputs, trace=None):
    if trace is None and root.op in ("fixed", "bool", "number"):
        return root.value
    values = {} if trace is None else trace
    for n in nodes(root):
        if n.op == "input":
            v = inputs[n.value]
            if (n.kind == "bool") != isinstance(v, bool):
                raise ValueError(f"{n.value}: wrong input type")
            if n.kind != "bool":
                v = v if isinstance(v, Fraction) else Fraction(str(v))
                if n.kind == "int" and v.denominator != 1:
                    raise ValueError(f"{n.value}: not an integer")
        elif n.op in ("number", "bool", "fixed"):
            v = n.value
        else:
            v = calculate(n.op, [values[x] for x in n.args])
        values[n] = v
    return values[root]


def round_even(value, decimals):
    """Preserve the actual NumPy precision argument as a mutation site."""
    return Node(
        "round", (value, literal(decimals)), kind="int" if decimals == 0 else "money"
    )
