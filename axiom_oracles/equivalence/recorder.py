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

    def __init__(self, node, enum=None, *, storage=None):
        self.node = lift(node)
        self.possible_values = enum
        self.storage = storage

    @property
    def dtype(self):
        if self.storage != np.float32:
            raise ValueError("unsupported storage dtype")
        return np.dtype(self.storage, metadata={"stored_sum": self.node})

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
            if dtype is float and self.storage == np.float32:
                return Symbol(self.node)
            if isinstance(dtype, np.dtype) and dtype == np.float32:
                # filer_schedule_d_lines in PolicyEngine-US's capital_gains folder
                # casts a recomputed aggregate to its own storage precision.
                # Accept only the same ordered component sum.
                def same_sum(a, b):
                    return a is b or (
                        a.op == b.op == "add"
                        and len(a.args) == len(b.args)
                        and all(
                            same_sum(x, y) for x, y in zip(a.args, b.args, strict=True)
                        )
                    )

                stored = (dtype.metadata or {}).get("stored_sum")
                if (
                    stored is not None
                    and stored.op == "add"
                    and same_sum(stored, self.node)
                ):
                    return Symbol(stored, storage=np.float32)
        raise ValueError(f"unsupported cast to {dtype}")

    def __array_ufunc__(self, ufunc, method, *args, **kwargs):
        name = ufunc.__name__
        if method != "__call__" or kwargs or name not in UFUNCS:
            raise ValueError(f"unsupported numpy {name}.{method} {list(kwargs)}")
        op = UFUNCS[name]
        if op == "add" and type(args[0]) is np.ndarray:
            # tax_unit_non_dep_add in policyengine_us/tools/general.py starts
            # with one zero per tax unit.
            zero, right = args
            if zero.shape == (1,) and zero.dtype == np.float32 and zero[0] == 0:
                return Symbol(make("add", literal(0, fixed=True), lift(right)))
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
                if op == "mul":
                    flag, amount = ns if ns[0].kind == "bool" else reversed(ns)
                    return Symbol(make("if", flag, amount, literal(0, fixed=True)))
                ns = list(map(numeric, ns))
        return Symbol(make(op, *ns))

    def __array_function__(self, func, types, args, kwargs):
        if func is np.select and len(args) == 2 and set(kwargs) <= {"default"}:
            conditions, choices = args
            if not conditions or len(conditions) != len(choices):
                raise ValueError("expected paired select conditions and choices")
            result = lift(kwargs.get("default", 0))
            for condition, choice in zip(
                reversed(conditions), reversed(choices), strict=True
            ):
                result = make("if", lift(condition), lift(choice), result)
            return Symbol(result)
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


class MemberArray(np.lib.mixins.NDArrayOperatorsMixin):
    """A tax unit's person values, in the same order used by replay."""

    def __init__(self, rec, items):
        self.rec = rec
        self.items = tuple(items)
        if len(self.items) != rec.size or not all(
            isinstance(item, Symbol) and not item.possible_values for item in self.items
        ):
            raise ValueError("expected one numeric or boolean symbol per member")

    def __bool__(self):
        raise ValueError("Python branch on member values")

    def __array__(self, *args, **kwargs):
        raise ValueError("untracked member array conversion")

    def __array_ufunc__(self, ufunc, method, *args, **kwargs):
        if (
            method != "__call__"
            or kwargs
            or ufunc
            not in (
                np.logical_not,
                np.invert,
                np.multiply,
                np.maximum,
                np.greater_equal,
                np.bitwise_and,
                np.bitwise_or,
            )
            or any(
                a.rec is not self.rec
                if isinstance(a, MemberArray)
                else not isinstance(a, (int, float))
                for a in args
            )
        ):
            raise ValueError(f"unsupported member operation {ufunc.__name__}.{method}")
        columns = [
            a.items if isinstance(a, MemberArray) else [a] * self.rec.size for a in args
        ]
        return MemberArray(
            self.rec, (ufunc(*row) for row in zip(*columns, strict=True))
        )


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
            if type(value).__name__ not in {
                "SingleAmountTaxScale",
                "MarginalRateTaxScale",
            }:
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

    def calc(self, x, *, right=None):
        scale = self._value
        if type(scale).__name__ == "MarginalRateTaxScale":
            if right is not None or not isinstance(x, MemberArray):
                raise ValueError("expected unrounded member scale")
            thresholds, rates = scale._open_brackets()
            bounds = list(map(lift, thresholds))
            weights = list(map(lift, rates))

            def apply(base):
                # Core's unrounded dot product uses the width in each open bracket.
                terms = []
                for i, (lo, rate) in enumerate(zip(bounds, weights, strict=True)):
                    end = (
                        base
                        if i + 1 == len(bounds)
                        else make("min", base, bounds[i + 1])
                    )
                    width = make("max", make("sub", end, lo), 0)
                    terms.append(make("mul", rate, width))
                return Symbol(make("add", *terms))

            return MemberArray(x.rec, (apply(item.node) for item in x.items))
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

    @property
    def entity(self):
        return next(e for e in self.rec.system.entities if e.key == self.key)

    @property
    def count(self):
        if self.key != "tax_unit":
            raise ValueError("only one tax unit is recorded at a time")
        return 1

    def min(self, *args, **kwargs):
        raise ValueError("unsupported member reduction")

    max = min

    def all(self, values):
        return Symbol(make("and", *self._nodes(values)))

    def any(self, values):
        return Symbol(make("or", *self._nodes(values)))

    def __call__(self, name, period, options=None):
        if options or not self.rec.allowed(name, period):
            raise ValueError(f"{name}: unsupported options or period {period}")
        actual = self.rec.system.variables[name].entity.key
        if actual != self.key:
            raise ValueError(f"{name}: {actual} read from {self.key}")
        return self.rec.var(name, self.member)

    def members(self, name, period, options=None):
        if self.key != "tax_unit":
            raise ValueError(f"unsupported members of {self.key}")
        return MemberArray(
            self.rec,
            (
                Entity(self.rec, "person", i)(name, period, options)
                for i in range(self.rec.size)
            ),
        )

    def _nodes(self, values):
        if (
            self.key != "tax_unit"
            or not isinstance(values, MemberArray)
            or values.rec is not self.rec
        ):
            raise ValueError("expected members of this tax unit")
        return [x.node for x in values.items]

    def sum(self, values):
        return Symbol(make("add", *map(numeric, self._nodes(values))))

    def add(self, period, names):
        """Stand in for the add helper in policyengine_core/commons/formulas.py.

        For another group's variable, Core divides the amount among that group's
        people before adding. The recorder refuses such a variable.
        """
        variables = self.rec.system.variables
        flags = [
            name
            for name in names
            if variables[name].entity.key == self.key
            and variables[name].value_type is bool
        ]
        # Core joins these with +, which means "or" between two boolean arrays.
        if len(flags) > 1:
            raise ValueError(f"unsupported sum of flags {', '.join(flags)}")
        # Core returns a single variable as it is, so a flag stays a flag.
        if flags and len(names) == 1:
            return self(flags[0], period)
        return self.total(period, names)

    def total(self, period, names):
        """Add variables as Core does for adds and subtracts, starting from zero."""
        if period != self.rec.period:
            raise ValueError(f"sum for wrong period {period}")
        terms = []
        for name in names:
            key = self.rec.system.variables[name].entity.key
            if key == self.key:
                terms.append(numeric(lift(self(name, period))))
            elif key == "person" and self.key == "tax_unit":
                terms.append(self.sum(self.members(name, period)).node)
            elif key == "person":
                for j in range(self.rec.size):
                    terms.append(numeric(lift(self.rec.var(name, j))))
            else:
                raise ValueError(f"unsupported sum of {name} over {key}")
        return Symbol(make("add", *terms))


class People:
    """Keep all people together when a person formula reduces over its tax unit."""

    def __init__(self, rec):
        self.tax_unit = ProjectedUnit(rec, "tax_unit")

    def __call__(self, *args, **kwargs):
        return self.tax_unit.members(*args, **kwargs)


class ProjectedUnit(Entity):
    def _project(self, value):
        return MemberArray(self.rec, [value] * self.rec.size)

    def __call__(self, *args, **kwargs):
        return self._project(super().__call__(*args, **kwargs))

    def any(self, values):
        return self._project(super().any(values))


class Recorder:
    def __init__(self, system, period, inputs, size, reads=None, overrides=None):
        self.system, self.period, self.inputs, self.size = system, period, inputs, size
        self.memo = {}
        self.parameters = Parameters(system.parameters(period), reads, overrides)

    def allowed(self, name, period):
        if period == self.period:
            return True
        # A monthly rule can read a yearly fact such as an age. An amount would
        # differ: Core gives the whole year's and the input holds one month's.
        v = self.system.variables[name]
        return (
            period == self.period.this_year
            and name in self.inputs
            and v.definition_period == "year"
            and v.value_type is not float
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
        # Core would run the formula for its own periods and add or divide.
        if v.definition_period != self.period.unit:
            raise ValueError(
                f"{v.definition_period} formula in a {self.period.unit} rule"
            )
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
            # A projected any must see the other filer before we select a row.
            vector = member is not None and "any" in f.__code__.co_names
            args = [People(self) if vector else entity, self.period, self.params][
                : len(inspect.signature(f).parameters)
            ]
            answer = f(*args)
            if vector:
                if not isinstance(answer, MemberArray) or answer.rec is not self:
                    raise ValueError("expected projected person answers")
                answer = answer.items[member]
            result = lift(answer)
        elif getattr(v, "adds", None):

            def total(names):
                if isinstance(names, str):
                    p = self.parameters
                    for part in names.split("."):
                        p = getattr(p, part)
                    names = p
                return entity.total(self.period, names).node

            result = total(v.adds)
            if getattr(v, "subtracts", None):
                result = make("sub", result, total(v.subtracts))
        else:
            raise ValueError("no formula or declared input")
        gate = getattr(v, "defined_for", None)
        if gate is not None:
            result = make(
                "if", lift(entity(gate, self.period)), result, lift(v.default_value)
            )
        if (v.value_type is int and result.kind != "int") or (
            (v.value_type is bool) != (result.kind == "bool")
        ):
            raise ValueError("unhandled result cast")
        return Symbol(result, storage=getattr(v, "dtype", None))
