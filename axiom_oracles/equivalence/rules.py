"""Declarative input matching shared by both readers and both replays."""

from dataclasses import dataclass, field
from pathlib import Path

import yaml

from ..bridges.tax_populace import FILING_STATUS_CODES
from .graph import literal, make, variable

ROOT = Path(__file__).resolve().parents[2] / "equivalence" / "us"


def load(name):
    if name not in {p.stem for p in ROOT.glob("*.yaml")}:
        raise ValueError(f"unknown equivalence rule {name}")
    spec = yaml.safe_load((ROOT / f"{name}.yaml").read_text())
    if (
        spec["period"] not in {"2026", "2026-02"}
        or not spec["scope"]
        or spec["gap"] <= 0
    ):
        raise ValueError("invalid period, scope or gap")
    spec["interval"] = (
        {"start": "2026-02-01", "end": "2026-02-28"}
        if "-" in spec["period"]
        else {"start": "2026-01-01", "end": "2026-12-31"}
    )
    axis = "size" if "sizes" in spec else "filing_status"
    if axis not in spec["inputs"]:
        raise ValueError(f"missing {axis}")
    spec["axis"] = axis
    if axis == "size":
        lo, hi = spec["sizes"]
        if not 1 <= lo <= hi:
            raise ValueError("empty size range")
        spec["cases"] = list(range(lo, hi + 1))
    else:
        spec["cases"] = list(FILING_STATUS_CODES)
    for inp in spec["inputs"].values():
        if not inp["meaning"].strip():
            raise ValueError("empty input match")
    for item in [
        *spec["fixed"],
        *[spec[k] for k in ("absent_spouse", "members") if k in spec],
    ]:
        if not item["reason"].strip():
            raise ValueError("missing fixed input reason")
    for item in spec.get("known", []):
        if not item.get("reason", "").strip():
            raise ValueError(f"{item['issue']}: missing reason")
    for item in [*spec["inputs"].values(), *spec["fixed"]]:
        spec["variables"].extend(item.get("pe", []))
    spec["variables"].extend(
        [
            spec["policyengine"],
            "tax_unit_role_input",
            "is_tax_unit_head",
            "is_tax_unit_spouse",
        ]
    )
    if len(set(spec["variables"])) != len(spec["variables"]):
        raise ValueError("duplicate PolicyEngine mapping or variable")
    return spec


def predicate(tree, env):
    if isinstance(tree, list):
        op, *args = tree
        return make(op, *(predicate(arg, env) for arg in args))
    if isinstance(tree, str):
        return env[tree]
    return literal(tree, fixed=True)


@dataclass
class Case:
    label: str | int
    size: int
    fields: dict
    ax: dict
    pe: dict
    env: dict
    scope: list
    relations: dict
    axiom: object = None
    policyengine: object = None
    isolated: dict = field(default_factory=dict)
    sampling: dict = field(default_factory=dict)

    def translate(self, spec, program, system, reads):
        from policyengine_core.periods import period

        from .recorder import Recorder

        self.axiom = program.build(
            spec["axiom"], self.ax, relations=self.relations, empty=spec.get("empty")
        )
        when = period(spec["period"])
        rec = Recorder(system, when, self.pe, self.size, reads)
        self.policyengine = rec.var(spec["policyengine"]).node
        self.env.update(axiom=self.axiom, policyengine=self.policyengine)
        for alias, name in spec.get("region_variables", {}).items():
            if any(
                prefix + alias in self.env for prefix in ("", "primary_", "spouse_")
            ):
                raise ValueError(f"duplicate region name {alias}")
            v = system.variables[name]
            if v.entity.key == "tax_unit":
                self.env[alias] = rec.var(name).node
            elif (
                v.entity.key == "person"
                and v.value_type is bool
                and spec["axis"] == "filing_status"
            ):
                for i, role in enumerate(("primary", "spouse")):
                    self.env[f"{role}_{alias}"] = (
                        rec.var(name, i).node
                        if i < self.size
                        else literal(False, fixed=True)
                    )
            else:
                raise ValueError(f"unsupported region variable {name}")
        # Re-record the installed code with just the named issue neutralized.
        # These graphs are for residual queries only, never for live replay.
        for item in spec.get("known", []):
            if change := item.get("isolate"):
                inputs = self.pe.copy()
                for name, keys in change.get("person_inputs", {}).items():
                    if len(inputs[name]) != self.size:
                        raise ValueError(f"invalid person mapping for {name}")
                    inputs[name] = [self.env[key] for key in keys[: self.size]]
                alt = Recorder(
                    system, when, inputs, self.size, reads, change.get("parameters")
                )
                self.isolated[item["issue"]] = alt.var(spec["policyengine"]).node
        return self

    def known(self, item):
        if "max_gap" in item:
            v = item["max_gap"]
            a, b = self.axiom, self.policyengine
            return make(
                "and",
                make("lte", make("sub", a, b), v),
                make("lte", make("sub", b, a), v),
            )
        return predicate(item["when"], self.env)


def bind(spec, label, system):
    tax = spec["axis"] == "filing_status"
    size = (2 if label == "JOINT" else 1) if tax else label
    axis = FILING_STATUS_CODES[label] if tax else size
    roles = ["primary", "spouse"]
    fields, env, ax, pe, relations = {}, {}, {}, {}, {}

    def put(target, key, value):
        if key in target:
            raise ValueError(f"duplicate input {key}")
        target[key] = value

    for name, item in spec["inputs"].items():
        kind = item.get("kind", "money")
        individual = item.get("person", False)
        values = []
        for j, role in enumerate(roles if individual else [""]):
            key = f"{role}_{name}" if role else name
            if name == spec["axis"]:
                node = literal(axis, fixed=True)
            elif j >= size:
                node = literal(spec["absent_spouse"][name], fixed=True)
            else:
                fields[key] = item
                node = variable(key, kind)
            env[key] = node
            values.append(node)
            for target in item.get("axiom", []):
                put(ax, target.format(role=role), node)
        for target in item.get("pe", []):
            v = system.variables[target]
            if individual:
                if v.entity.key != "person":
                    raise ValueError(f"{target} must belong to a person")
                value = values[:size]
            else:
                value = values[0]
                if name == "filing_status" and list(
                    v.possible_values.__members__
                ) != list(FILING_STATUS_CODES):
                    raise ValueError("filing status codes disagree")
                if "enum" in item:
                    no, yes = [
                        list(v.possible_values.__members__).index(x)
                        for x in item["enum"]
                    ]
                    value = make(
                        "if", value, literal(yes, fixed=True), literal(no, fixed=True)
                    )
                if v.entity.key == "person":
                    value = [value] + [literal(0, fixed=True)] * (size - 1)
            put(pe, target, value)
    for item in spec["fixed"]:
        value = item["value"]
        for target in item.get("axiom", []):
            put(ax, target, literal(value, fixed=True))
        for target in item.get("pe", []):
            fixed = value if isinstance(value, str) else literal(value, fixed=True)
            put(
                pe,
                target,
                [fixed] * size
                if system.variables[target].entity.key == "person"
                else fixed,
            )
    for key, role in [("is_tax_unit_head", 0), ("is_tax_unit_spouse", 1)]:
        pe[key] = [
            literal((i == role if tax else role == 0), fixed=True) for i in range(size)
        ]
        if tax:
            for name, flag in zip(roles, pe[key]):
                put(env, f"{name}_{key}", flag)
    if members := spec.get("members"):
        rows = relations[members["relation"]] = []
        for i in range(size):
            facts = {}
            for key, value in members["facts"].items():
                if isinstance(value, str):
                    name = value.format(role=roles[i]) if tax else value
                    if name not in env:
                        raise ValueError(f"{key}: unknown member input {name}")
                    facts[key] = env[name]
                else:
                    facts[key] = literal(value, fixed=True)
            rows.append(facts)
    constraints = [predicate(p, env) for p in spec.get("constraints", [])]
    for name, item in fields.items():
        if item.get("kind") != "bool":
            constraints.append(make("gte", env[name], item.get("min", 0)))
            if "max" in item:
                constraints.append(make("lte", env[name], item["max"]))
    sampling = spec.get("sampling", {})
    named = [
        *sampling.get("often_zero", []),
        *(name for pair in sampling.get("not_both", []) for name in pair),
    ]
    for name, parts in sampling.get("share", {}).items():
        named += [name, *parts.get("own", []), *parts["pool"]]
    for name, item in sampling.get("flags", {}).items():
        named += [name, *item["needs"], item["allows"]]
    if unknown := sorted(set(named) - set(env)):
        raise ValueError(f"unknown sampling input {', '.join(unknown)}")
    return Case(
        label,
        size,
        fields,
        ax,
        pe,
        env,
        constraints,
        relations,
        sampling=sampling,
    )
