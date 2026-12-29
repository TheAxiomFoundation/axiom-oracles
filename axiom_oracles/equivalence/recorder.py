"""Run installed formulas on scalar symbols, once per member where needed."""

import inspect
from types import FunctionType

import numpy as np

from .graph import Node, literal, make, round_even, source
from .policyengine import parameter_value


def lift(x):
    if isinstance(x, Symbol):
        return x.node
    if isinstance(x, np.generic):
        x = x.item()
    if not isinstance(x, (Node, bool, int, float)):
        raise TypeError(f"unsupported operand {type(x).__name__}")
    return literal(x)


def numeric(n):
    return make("if", n, 1, 0) if n.kind == "bool" else n


UFUNCS = {
    "add": "add",
    "subtract": "sub",
    "multiply": "mul",
    "divide": "div",
    "true_divide": "div",
    "minimum": "min",
    "maximum": "max",
    "floor": "floor",
    "ceil": "ceil",
    "less": "lt",
    "less_equal": "lte",
    "greater": "gt",
    "greater_equal": "gte",
    "equal": "eq",
    "not_equal": "ne",
    "bitwise_and": "and",
    "bitwise_or": "or",
    "logical_and": "and",
    "logical_or": "or",
    "invert": "not",
    "logical_not": "not",
}


class Symbol(np.lib.mixins.NDArrayOperatorsMixin):
    __array_priority__ = 1000

    def __init__(self, node, enum=None):
        self.node = lift(node)
        self.possible_values = enum

    def __bool__(self):
        raise ValueError("Python branch on a household value")

    def __array__(self, *args, **kwargs):
        raise ValueError("untracked array conversion")

    def __setitem__(self, *args):
        raise ValueError("in-place array write")

    def astype(self, dtype, *args, **kwargs):
        if not args and not kwargs and not self.possible_values:
            if dtype in (bool, np.bool_):
                return Symbol(
                    self.node if self.node.kind == "bool" else make("ne", self.node, 0)
                )
            if dtype in (int, np.int64) and self.node.kind == "bool":
                return Symbol(numeric(self.node))
        raise ValueError(f"unsupported cast to {dtype}")

    def __array_ufunc__(self, ufunc, method, *args, **kwargs):
        name = ufunc.__name__
        if method != "__call__" or kwargs or name not in UFUNCS:
            raise ValueError(f"unsupported numpy {name}.{method} {list(kwargs)}")
        op = UFUNCS[name]
        for i, arg in enumerate(args):
            if isinstance(arg, Symbol) and arg.possible_values:
                other = args[1 - i]
                if op not in {"eq", "ne"} or not isinstance(other, arg.possible_values):
                    raise ValueError(f"unsupported category operation {name}")
                return Symbol(
                    make(op, arg.node, list(arg.possible_values).index(other))
                )
        ns = list(map(lift, args))
        if op in {"mul", "add"} and any(n.kind == "bool" for n in ns):
            if all(n.kind == "bool" for n in ns):
                op = "and" if op == "mul" else "or"
            else:
                ns = list(map(numeric, ns))
        return Symbol(make(op, *ns))

    def __array_function__(self, func, types, args, kwargs):
        if func is np.round and set(kwargs) <= {"decimals"} and 1 <= len(args) <= 2:
            decimals = args[1] if len(args) == 2 else kwargs.get("decimals", 0)
            if (
                type(decimals) is int
                and 0 <= decimals <= 8
                and not (len(args) == 2 and kwargs)
            ):
                return Symbol(round_even(lift(args[0]), decimals))
        if not kwargs:
            if func is np.where and len(args) == 3:
                c, a, b = args
                condition = lift(c)
                if condition.kind != "bool":
                    raise ValueError("nonboolean condition")
                if isinstance(a, str) or isinstance(b, str):
                    if condition.constant is None:
                        raise ValueError("variable string choice")
                    return a if condition.constant else b
                return Symbol(make("if", condition, lift(a), lift(b)))
            if func is np.clip and len(args) == 3:
                return np.minimum(np.maximum(args[0], args[1]), args[2])
            if func is np.isin and len(args) == 2:
                tests = [make("eq", lift(args[0]), lift(x)) for x in args[1]]
                return Symbol(make("or", *tests) if tests else False)
        raise ValueError(f"unsupported numpy {func.__name__} {list(kwargs)}")


class Parameters:
    """Only permit fully determined row selections and supported scales."""

    def __init__(self, value, reads=None, overrides=None, path=()):
        self._value = value
        self._reads = reads if reads is not None else {}
        self._overrides = overrides or {}
        self._path = path

    def _wrap(self, key, value):
        path = (*self._path, key)
        if not hasattr(value, "_children"):
            snapshot = parameter_value(value)
            if self._reads.setdefault(path, snapshot) != snapshot:
                raise ValueError(f"inconsistent parameter {'.'.join(path)}")
            if type(value).__name__ != "SingleAmountTaxScale":
                return self._overrides.get(".".join(path), value)
        return Parameters(value, self._reads, self._overrides, path)

    def __getattr__(self, name):
        return self._wrap(name, getattr(self._value, name))

    def __getitem__(self, index):
        if isinstance(index, Symbol):
            i = index.node.constant
            if i is None or isinstance(i, bool) or i.denominator != 1:
                raise ValueError("parameter index must be fixed and integral")
            index = (
                list(index.possible_values)[int(i)].name
                if index.possible_values
                else str(i)
            )
        return self._wrap(str(index), self._value[str(index)])

    def calc(self, x, *, right=False):
        scale = self._value
        if type(scale).__name__ != "SingleAmountTaxScale":
            raise ValueError(f"unsupported scale {type(scale)}")
        result = literal(0)
        for t, a in zip(scale.thresholds, scale.amounts, strict=True):
            if t == -np.inf:
                result = lift(a)
            else:
                result = make(
                    "if",
                    make("gt" if right else "gte", lift(x), lift(t)),
                    lift(a),
                    result,
                )
        return Symbol(result)


class Entity:
    def __init__(self, rec, key, member=None):
        self.rec, self.key, self.member = rec, key, member

    def __getattr__(self, key):
        if key in {"household", "tax_unit", "spm_unit"}:
            return Entity(self.rec, key)
        raise AttributeError(key)

    def __call__(self, name, period, options=None):
        if options or not self.rec.allowed(name, period):
            raise ValueError(f"{name}: unsupported options or period {period}")
        actual = self.rec.system.variables[name].entity.key
        if actual != self.key:
            raise ValueError(f"{name}: {actual} read from {self.key}")
        return self.rec.var(name, self.member)

    def add(self, period, names):
        if period != self.rec.period:
            raise ValueError(f"sum for wrong period {period}")
        terms = []
        for name in names:
            key = self.rec.system.variables[name].entity.key
            if key == self.key:
                terms.append(numeric(lift(self(name, period))))
            elif key == "person":
                for j in range(self.rec.size):
                    terms.append(numeric(lift(self.rec.var(name, j))))
            else:
                raise ValueError(f"unsupported sum of {name} over {key}")
        return Symbol(make("add", *terms))


class Recorder:
    def __init__(self, system, period, inputs, size, reads=None, overrides=None):
        self.system, self.period, self.inputs, self.size = system, period, inputs, size
        self.memo = {}
        self.parameters = Parameters(system.parameters(period), reads, overrides)

    def allowed(self, name, period):
        return period == self.period or (
            period == self.period.this_year
            and name in self.inputs
            and self.system.variables[name].definition_period == "year"
        )

    def params(self, period):
        if period != self.period:
            raise ValueError(f"unexpected parameter period {period}")
        return self.parameters

    def var(self, name, member=None):
        key = (name, member)
        if key not in self.memo:
            token = source.set(name)
            try:
                self.memo[key] = self._record(name, member)
            except Exception as exc:
                raise ValueError(f"{name}: {exc}") from exc
            finally:
                source.reset(token)
        return self.memo[key]

    def _record(self, name, member):
        v = self.system.variables[name]
        if (v.entity.key == "person") != (member is not None):
            raise ValueError("incorrect member context")
        if name in self.inputs:
            value = self.inputs[name]
            if member is not None:
                value = value[member]
            if isinstance(value, str):
                if v.value_type is not str:
                    raise ValueError("unexpected text")
                return value
            return Symbol(value, getattr(v, "possible_values", None))
        entity = Entity(self, v.entity.key, member)
        formula = v.get_formula(self.period)
        if formula is not None:
            # Give Core's add helper its symbolic analogue only in this call.
            env = formula.__globals__.copy()
            if "add" in env:
                env["add"] = Entity.add
            f = FunctionType(
                formula.__code__,
                env,
                formula.__name__,
                formula.__defaults__,
                formula.__closure__,
            )
            args = [entity, self.period, self.params][
                : len(inspect.signature(f).parameters)
            ]
            result = lift(f(*args))
        elif getattr(v, "adds", None):

            def total(names):
                if isinstance(names, str):
                    p = self.parameters
                    for part in names.split("."):
                        p = getattr(p, part)
                    names = p
                return entity.add(self.period, names).node

            result = total(v.adds)
            if getattr(v, "subtracts", None):
                result = make("sub", result, total(v.subtracts))
        else:
            raise ValueError("no formula or declared input")
        gate = getattr(v, "defined_for", None)
        if gate is not None:
            result = make(
                "if",
                lift(entity(gate, self.period)),
                result,
                False if result.kind == "bool" else 0,
            )
        if (v.value_type is int and result.kind != "int") or (
            (v.value_type is bool) != (result.kind == "bool")
        ):
            raise ValueError("unhandled result cast")
        return Symbol(result)
