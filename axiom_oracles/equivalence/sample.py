"""Reproducible cent probes computed from live graph breakpoints."""

import math
from collections import Counter
from fractions import Fraction
from random import Random

from .graph import CMP, evaluate, make, nodes

CENT = Fraction(1, 100)
COUNT = 500


def _upper_bound(case, field):
    """Read active upper bounds, including a disjunction with a false fixed guard."""
    bounds = []
    for condition in case.scope:
        if condition.op == "or":
            live = [arg for arg in condition.args if arg.constant is not False]
            if len(live) != 1:
                continue
            condition = live[0]
        if condition.op == "lte" and condition.args[0] is field:
            bound = condition.args[1].constant
            if bound is not None:
                bounds.append(bound)
    if not bounds or min(bounds) % CENT:
        raise ValueError(f"expected a whole-cent sampling cap for {field.value}")
    return min(bounds)


def _plan(case):
    """Propose linked rows from input equalities. Every scope check still applies."""
    totals = {}
    partition = {}
    targets = []
    for condition in case.scope:
        if condition.op != "eq":
            continue
        left, right = condition.args
        if left.op == "input" and left.kind == "bool":
            partition[left.value] = right
            continue
        if right.op != "add" or any(
            part.op not in {"input", "fixed"} for part in right.args
        ):
            continue
        if left.op == "input" and left.kind == "money":
            totals[left.value] = right
        elif left.op == "add" and len(left.args) == 2:
            primary, spouse = left.args
            if primary.op == "input" and primary.kind == "money":
                partition[primary.value] = make("sub", right, spouse)
        elif left.op == "sub" and left.args[1].op == "add":
            # The signed input equality splits a sum into nonnegative gain,
            # capped loss and excess. Sample each part of this partition.
            gain, losses = left.args
            allowed, excess = losses.args
            if not all(
                n.op == "input" and n.kind == "money" for n in (gain, allowed, excess)
            ):
                raise ValueError("unsupported signed input partition")
            cap = _upper_bound(case, allowed)
            loss = make("max", 0, make("sub", 0, right))
            partition[gain.value] = make("max", 0, right)
            partition[allowed.value] = make("min", cap, loss)
            partition[excess.value] = make("sub", loss, partition[allowed.value])
            targets.append(
                (
                    right,
                    [
                        (0, case.fields[gain.value]["sample"]),
                        (-cap, -CENT),
                        (-cap - case.fields[excess.value]["sample"], -cap - CENT),
                    ],
                )
            )
    for name, expr in totals.items():
        if any(part.op == "input" and part.value in totals for part in expr.args):
            raise ValueError("dependent sampling totals")
        # Net amounts can be negative while the matched gross amount cannot.
        item = case.fields[name]
        lower = item.get("min", 0)
        minimum = sum(
            case.fields[part.value].get("min", 0) if part.op == "input" else part.value
            for part in expr.args
        )
        if minimum < lower:
            targets.append((expr, [(lower, item["sample"])]))
    return {**partition, **totals}, targets


def _money(rng, lower, upper):
    return CENT * rng.randint(math.ceil(lower * 100), math.floor(upper * 100))


def _spread(row, fields, expr, ranges, rng):
    """Draw a feasible total, then split it in cents among its components."""
    parts = []
    fixed = 0
    for node in expr.args:
        if node.op == "input":
            item = fields[node.value]
            parts.append((node.value, item.get("min", 0), item["sample"]))
        else:
            fixed += node.value
    lower = fixed + sum(lo for _, lo, _ in parts)
    upper = fixed + sum(hi for _, _, hi in parts)
    feasible = [
        (max(lower, lo), min(upper, hi))
        for lo, hi in ranges
        if max(lower, lo) <= min(upper, hi)
    ]
    if not feasible:
        raise ValueError("no feasible sample total")
    target = _money(rng, *rng.choice(feasible))
    rng.shuffle(parts)
    for key, lo, hi in parts:
        lower -= lo
        upper -= hi
        # The remaining components must still be able to reach the target.
        start = max(lo, target - upper)
        stop = min(hi, target - lower)
        row[key] = _money(rng, start, stop)
        target -= row[key]


def _fill(row, totals):
    for name, expr in totals.items():
        row[name] = evaluate(expr, row)
    return row


def _benefits(row, rng):
    """Allocate the spouse's share before balancing the two gross totals."""
    for name in (
        "railroad",
        "veterans",
        "other",
        "excluded_ss",
        "compensation",
        "taxable_ss",
    ):
        if rng.choice((True, False)):
            row[name] = 0
    if row["compensation"]:
        row["taxable_ss"] = 0
    if "spouse_pension" in row:
        excluded = row["railroad"] + row["veterans"] + row["other"]
        row["spouse_pension"] = (
            row["spouse_taxable_pension"]
            + row["spouse_basis"]
            + _money(rng, 0, excluded)
        )
        benefits = row["taxable_ss"] + row["excluded_ss"] + row["compensation"]
        row["spouse_social_security"] = _money(rng, 0, benefits)


def _link_flags(row, scope, rng):
    """Try single flag changes before rejecting a draw with linked booleans."""
    for condition in scope:
        if evaluate(condition, row):
            continue
        keys = [
            n.value for n in nodes(condition) if n.op == "input" and n.kind == "bool"
        ]
        rng.shuffle(keys)
        for key in keys:
            row[key] = not row[key]
            if evaluate(condition, row):
                break
            row[key] = not row[key]


def draw(case, rng, plan=None):
    totals, targets = plan or _plan(case)
    for _ in range(100):
        row = {}
        for key, item in case.fields.items():
            if key in totals:
                continue
            match item.get("kind", "money"):
                case "bool":
                    row[key] = rng.choice((False, False, True))
                case "int":
                    row[key] = rng.randint(item.get("min", 0), item["max"])
                case "money":
                    row[key] = _money(rng, item.get("min", 0), item["sample"])
        for expr, ranges in targets:
            _spread(row, case.fields, expr, ranges, rng)
        if "primary_disabled_retiree" in totals:
            _benefits(row, rng)
            for role in ("primary", "spouse"):
                flag = f"{role}_disabled_retiree"
                if flag in totals and rng.randrange(4) == 0:
                    for key in ("retired", "unable", "medical", "proof"):
                        row[f"{role}_{key}"] = True
                if flag in totals and not evaluate(totals[flag], row):
                    row[f"{role}_disability_income"] = 0
        _fill(row, totals)
        if any(c.op == "eq" and c.args[0].kind == "bool" for c in case.scope):
            for _ in range(6):
                before = row.copy()
                _link_flags(row, case.scope, rng)
                if row == before:
                    break
        if all(evaluate(c, row) for c in case.scope):
            return row
    raise ValueError(f"could not sample {case.label}")


def boundary(root, row, key, offset, rng, totals=None, minimum=0):
    """Solve a local linear crossing and verify it on the actual graph.

    Slopes are only a proposal. In particular the graph may switch branches
    before reaching that point, or another constraint may exclude it.
    """

    def at(value):
        return _fill({**row, key: value}, totals or {})

    # Moving one component moves every total containing it too.
    shifted = at(row[key] + CENT)
    values = {}
    evaluate(root, row, values)
    slopes = {}
    candidates = []
    for n, v in values.items():
        args = n.args
        a = [values[x] for x in args]
        d = [slopes[x] for x in args]
        slope = Fraction(0)
        if n.op == "input" and n.kind == "money":
            slope = (shifted[n.value] - v) / CENT
        elif n.op == "if":
            slope = d[1] if a[0] else d[2]
        elif n.op == "add":
            slope = sum(d)
        elif n.op == "sub":
            slope = d[0] - d[1]
        elif n.op == "mul":
            slope = d[0] * a[1] + d[1] * a[0]
        elif n.op == "div":
            slope = d[0] / a[1]
        elif n.op in ("min", "max"):
            slope = d[a.index(v)]
        slopes[n] = slope
        if n.op in {"min", "max", *CMP} and len(d) == 2 and d[0] != d[1]:
            target = row[key] + (a[1] - a[0]) / (d[0] - d[1])
            candidates.append((n, target, None))
        if n.op in ("floor", "ceil") and d[0]:
            level = math.floor(a[0])
            candidates.append((n, row[key] + (level - a[0]) / d[0], level))
    rng.shuffle(candidates)
    for n, target, level in candidates:
        if (target * 100).denominator != 1 or target + offset < minimum:
            continue

        def delta(value, n=n, level=level):
            data = at(value)
            left = evaluate(n.args[0], data)
            right = level if level is not None else evaluate(n.args[1], data)
            return left - right

        if delta(target) == 0 and delta(target - CENT) != delta(target + CENT):
            return at(target + offset), n.source
    return None


def samples(cases, seed, count=COUNT):
    rng = Random(seed)
    rows = []
    edges = Counter()
    inventory = [(case, _plan(case)) for case in cases]
    for side in ("axiom", "policyengine"):
        for i in range(count):
            case, plan = inventory[i % len(cases)]
            totals, _ = plan
            keys = [
                k
                for k, item in case.fields.items()
                if item.get("kind", "money") == "money" and k not in totals
            ]
            offset = (i % 3 - 1) * CENT
            for _ in range(120):
                row = draw(case, rng, plan)
                rng.shuffle(keys)
                hit = None
                for key in keys:
                    minimum = case.fields[key].get("min", 0)
                    hit = boundary(
                        getattr(case, side), row, key, offset, rng, totals, minimum
                    )
                    if hit:
                        break
                if hit:
                    row, variable = hit
                    if all(evaluate(c, row) for c in case.scope):
                        edges[f"{side}.{variable}"] += 1
                        rows.append((f"t{len(rows)}", case, row))
                        break
            else:
                raise ValueError(
                    f"{side} {case.label}: insufficient verified thresholds"
                )
    for i in range(count):
        case, plan = inventory[i % len(cases)]
        rows.append((f"t{len(rows)}", case, draw(case, rng, plan)))
    return rows, dict(edges)


def full_sample(tests):
    """Take 50 exact hits per graph (offset zero) and 100 seeded random rows."""
    if len(tests) != 3 * COUNT:
        raise ValueError("incomplete full replay sample")
    hits = [tests[start + 1 + 3 * i] for start in (0, COUNT) for i in range(50)]
    return hits + tests[2 * COUNT : 2 * COUNT + 100]
