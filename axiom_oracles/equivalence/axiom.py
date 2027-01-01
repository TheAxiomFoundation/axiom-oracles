"""Read a compiled RuleSpec program for a single, fully covered interval."""

import json
from datetime import date
from decimal import Decimal

from .graph import CMP, literal, make, source


def unique(rows):
    result = {}
    for row in rows:
        name = row["name"]
        if name in result:
            raise ValueError(f"duplicate definition {name}")
        result[name] = row
    return result


def version(row, start, end):
    touching = []
    for v in row.get("versions") or [row]:
        lo = (
            date.fromisoformat(v["effective_from"])
            if v.get("effective_from")
            else date.min
        )
        hi = (
            date.fromisoformat(v["effective_to"]) if v.get("effective_to") else date.max
        )
        if lo > hi:
            raise ValueError(f"{row['name']}: inverted interval")
        if lo <= end and hi >= start:
            touching.append((lo, hi, v))
    if len(touching) != 1 or touching[0][0] > start or touching[0][1] < end:
        raise ValueError(
            f"{row['name']}: missing, partial or overlapping versions for {start}..{end}"
        )
    return touching[0][2]


def number(entry):
    kind, value = entry["kind"], entry["value"]
    if kind not in {"bool", "integer", "decimal"} or (kind == "bool") != isinstance(
        value, bool
    ):
        raise ValueError(f"unsupported literal {entry}")
    node = literal(value)
    if kind == "integer" and node.kind != "int":
        raise ValueError(f"fractional integer {value}")
    return node


class Program:
    def __init__(self, program, start, end):
        self.derived = unique(program["derived"])
        self.parameters = unique(program["parameters"])
        self.start, self.end = map(date.fromisoformat, (start, end))
        self.owners = {}
        self.relations = unique(program.get("relations", []))
        self.slots = {}

        def collect(obj, prefix):
            if isinstance(obj, list):
                for item in obj:
                    collect(item, prefix)
            elif isinstance(obj, dict):
                if obj.get("kind") == "input":
                    name = obj["name"]
                    owner = f"{prefix}#input.{name}"
                    self.owners.setdefault(name, set()).add(owner)
                elif obj.get("kind") in {"sum_related", "count_related"}:
                    order = obj["current_slot"], obj["related_slot"]
                    self.slots.setdefault(obj["relation"], set()).add(order)
                for item in obj.values():
                    collect(item, prefix)

        for row in self.derived.values():
            collect(row, row["id"].split("#")[0])

    def member_slot(self, name):
        """A single binary direction must serve every use and every replay."""
        orders = self.slots.get(name, set())
        schema = self.relations.get(name, {})
        if len(orders) != 1 or schema.get("arity", 2) != 2 or schema.get("derivation"):
            raise ValueError(f"missing or conflicting relation slots for {name}")
        ((current, related),) = orders
        if (current, related) not in {(0, 1), (1, 0)}:
            raise ValueError(f"unsupported relation slots for {name}")
        kinds = schema.get("slot_entities")
        if kinds and (len(kinds) != 2 or kinds[related] != "Person"):
            raise ValueError(f"conflicting person slot for {name}")
        return related

    @classmethod
    def read(cls, path, interval):
        artifact = json.loads(path.read_text(), parse_float=Decimal)
        fmt = artifact.get("artifact_format_version", "missing")
        if type(fmt) is not int or fmt != 2:
            raise ValueError(f"{path}: artifact_format_version {fmt!r}, expected 2")
        return cls(artifact["program"], **interval)

    def build(self, output, inputs, *, relations=None, empty=None):
        memo = {}
        active = set()

        def selected(row):
            return version(row, self.start, self.end)

        def derived(name, person=None):
            key = (name, id(person))
            if key in memo:
                return memo[key]
            if key in active:
                raise ValueError(f"cyclic reference to {name}")
            active.add(key)
            token = source.set(name)
            try:
                row = self.derived[name]
                v = selected(row)
                if row.get("rounding") or v.get("rounding"):
                    raise ValueError("unsupported implicit rounding")
                memo[key] = expr(v.get("expr") or row["expr"], person)
                return memo[key]
            except (KeyError, ValueError, TypeError) as e:
                raise ValueError(f"{name}: {e}") from e
            finally:
                source.reset(token)
                active.remove(key)

        def expr(e, person):
            def sub(child):
                return expr(child, person)

            op = e["kind"]
            if op == "literal":
                return number(e["value"])
            if op == "input":
                name = e["name"]
                if person is not None and name in person:
                    return literal(person[name], fixed=True)
                if name not in inputs:
                    raise ValueError(f"missing input {name}")
                return literal(inputs[name], fixed=True)
            if op == "derived":
                return derived(e["name"], person)
            if op == "parameter_lookup":
                name = e["parameter"]
                index = sub(e["index"]).constant
                if index is None or isinstance(index, bool) or index.denominator != 1:
                    raise ValueError(
                        f"{name}: expected fixed integral index, got {index}"
                    )
                table = selected(self.parameters[name])["values"]
                if str(index) not in table:
                    raise ValueError(f"{name}: missing row {index}")
                return number(table[str(index)])
            if op in ("and", "or", "add", "min", "max"):
                return make(op, *map(sub, e["items"]))
            if op in ("sub", "mul", "div", "comparison"):
                if op == "comparison":
                    op = e["op"]
                    if op not in CMP:
                        raise ValueError(f"unsupported comparison {op}")
                return make(op, sub(e["left"]), sub(e["right"]))
            if op in ("floor", "ceil", "not"):
                return make(op, sub(e["item" if op == "not" else "value"]))
            if op == "if":
                cond = sub(e["condition"])
                if cond.constant is not None:
                    if cond.kind != "bool":
                        raise ValueError("nonboolean condition")
                    return sub(e["then_expr" if cond.constant else "else_expr"])
                return make("if", cond, sub(e["then_expr"]), sub(e["else_expr"]))
            if op in ("sum_related", "count_related"):
                name = e["relation"]
                if person is not None:
                    raise ValueError(f"unsupported relation slots for {name}")
                people = (relations or {}).get(name, [])
                if not people:
                    if not (empty or {}).get(name, "").strip():
                        raise ValueError(f"{name}: empty relation needs a reason")
                    return literal(0, fixed=True)
                self.member_slot(name)
                terms = []
                for member in people:
                    where = (
                        expr(e["where"], member) if e.get("where") else literal(True)
                    )
                    amount = 1 if op == "count_related" else expr(e["value"], member)
                    terms.append(make("if", where, amount, 0))
                return make("add", *terms)
            raise ValueError(f"unsupported operator {op}")

        return derived(output)
