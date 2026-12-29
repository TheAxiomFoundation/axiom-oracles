"""Reproducible cent probes computed from live graph breakpoints."""

import math
from collections import Counter
from fractions import Fraction
from random import Random

from .graph import CMP, evaluate

CENT = Fraction(1, 100)
COUNT = 500


def draw(case, rng):
    for _ in range(100):
        row = {}
        for key, item in case.fields.items():
            match item.get("kind", "money"):
                case "bool":
                    row[key] = rng.choice((False, False, True))
                case "int":
                    row[key] = rng.randint(item.get("min", 0), item["max"])
                case "money":
                    row[key] = (
                        rng.randint(item.get("min", 0) * 100, item["sample"] * 100)
                        * CENT
                    )
        if all(evaluate(c, row) for c in case.scope):
            return row
    raise ValueError(f"could not sample {case.label}")


def boundary(root, row, key, offset, rng):
    """Solve a local linear crossing and verify it on the actual graph.

    Slopes are only a proposal. In particular the graph may switch branches
    before reaching that point, or another constraint may exclude it.
    """
    values = {}
    evaluate(root, row, values)
    slopes = {}
    candidates = []
    for n, v in values.items():
        args = n.args
        a = [values[x] for x in args]
        d = [slopes[x] for x in args]
        slope = Fraction(0)
        if n.op == "input" and n.value == key:
            slope = Fraction(1)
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
        if (target * 100).denominator != 1 or target + offset < 0:
            continue

        def delta(at, n=n, level=level):
            data = {**row, key: at}
            left = evaluate(n.args[0], data)
            right = level if level is not None else evaluate(n.args[1], data)
            return left - right

        if delta(target) == 0 and delta(target - CENT) != delta(target + CENT):
            return {**row, key: target + offset}, n.source
    return None


def samples(cases, seed, count=COUNT):
    rng = Random(seed)
    rows = []
    edges = Counter()
    for side in ("axiom", "policyengine"):
        for i in range(count):
            case = cases[i % len(cases)]
            keys = [
                k
                for k, item in case.fields.items()
                if item.get("kind", "money") == "money"
            ]
            offset = (i % 3 - 1) * CENT
            for _ in range(120):
                row = draw(case, rng)
                rng.shuffle(keys)
                hit = next(
                    (
                        r
                        for key in keys
                        if (r := boundary(getattr(case, side), row, key, offset, rng))
                    ),
                    None,
                )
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
        case = cases[i % len(cases)]
        rows.append((f"t{len(rows)}", case, draw(case, rng)))
    return rows, dict(edges)


def full_sample(tests):
    """Take 50 exact hits per graph (offset zero) and 100 seeded random rows."""
    if len(tests) != 3 * COUNT:
        raise ValueError("incomplete full replay sample")
    hits = [tests[start + 1 + 3 * i] for start in (0, COUNT) for i in range(50)]
    return hits + tests[2 * COUNT : 2 * COUNT + 100]
