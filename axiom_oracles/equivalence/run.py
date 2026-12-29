"""Run the scoped trial and keep validation, search and replay evidence together."""

import subprocess
import time
from contextlib import contextmanager
from fractions import Fraction
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path

from .axiom import Program
from .graph import evaluate, nodes
from .policyengine import model
from .replay import axiom_batch, compare, money, pe_batch
from .rules import bind, load
from .sample import samples

SEED = 20261229
SIDES = ("axiom", "policyengine")
BINARY = (
    Path.home()
    / "TheAxiomFoundation/_worktrees/snap-gates/bin/axiom-rules-engine-98af0dce"
)
ARTIFACTS = Path.home() / "reviews/formal-identity/work/art-pinned"


@contextmanager
def stage(report, name):
    start = time.monotonic()
    try:
        yield
    finally:
        report["seconds"][name] = round(time.monotonic() - start, 3)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def verdict(spec, witnesses):
    missing = sorted(
        {x["issue"] for x in spec.get("known", [])} - {w["issue"] for w in witnesses}
    )
    status = "Same"
    if witnesses:
        status = (
            "Different" if all(w["reproduced"] for w in witnesses) else "Formula only"
        )
    ok = (
        not missing
        and status != "Formula only"
        and all(w["issue"] != "outside" for w in witnesses)
    )
    return {"status": status, "ok": ok, "missing": missing}


def run(name, binary=BINARY, artifacts=ARTIFACTS, timeout=6000):
    report = {
        "rule": name,
        "seconds": {},
        "ok": False,
        "status": "Unknown",
        "witnesses": [],
    }
    try:
        with stage(report, "load"):
            from .solver import search

            spec = load(name)
            path = artifacts / (spec["artifact"] + ".json")
            report.update(
                scope=spec["scope"],
                period=spec["period"],
                gap=spec["gap"],
                seed=SEED,
                timeout_ms=timeout,
            )
            versions = {
                key: version(key)
                for key in ("policyengine-us", "policyengine-core", "z3-solver", "cvc5")
            }
            versions["axiom"] = subprocess.check_output(
                [binary, "--version"], text=True, timeout=10
            ).strip()
            versions["binary_sha256"] = digest(binary)
            versions["artifact_sha256"] = digest(path)
            report["versions"] = versions
            program = Program.read(path, spec["interval"])
        loading = time.monotonic()
        with model(spec) as system:
            report["seconds"]["policyengine_load"] = round(
                time.monotonic() - loading, 3
            )
            with stage(report, "translation"):
                cases = [
                    bind(spec, label, system).translate(spec, program, system)
                    for label in spec["cases"]
                ]
                report["graphs"] = []
                for c in cases:
                    for side in SIDES:
                        ns = nodes(getattr(c, side))
                        report["graphs"].append(
                            {
                                "case": c.label,
                                "side": side,
                                "nodes": len(ns),
                                "sources": sorted({x.source for x in ns}),
                                "variable_products": [
                                    i for i, n in enumerate(ns) if n.nonlinear
                                ],
                            }
                        )
            with stage(report, "search"):
                report["queries"], found, searches = search(spec, cases, timeout)
            with stage(report, "sampling"):
                tests, edges = samples(cases, SEED)
                if len(tests) != 1500 or any(
                    sum(n for k, n in edges.items() if k.startswith(side + ".")) != 500
                    for side in SIDES
                ):
                    raise ValueError("incomplete translation probe inventory")
                report["thresholds"] = edges
                rows = [
                    (f"w{i}", c, env) for i, (_, c, env) in enumerate(found)
                ] + tests
            with stage(report, "axiom"):
                ax = axiom_batch(spec, program, path, binary, rows)
            with stage(report, "policyengine"):
                pe = pe_batch(spec, system, rows)
            with stage(report, "validation"):
                for i, (issue, c, env) in enumerate(found):
                    exact = {side: evaluate(getattr(c, side), env) for side in SIDES}
                    report["witnesses"].append(
                        {
                            "issue": issue,
                            spec["axis"]: c.label,
                            "inputs": {
                                k: money(v) if isinstance(v, Fraction) else v
                                for k, v in env.items()
                            },
                            "formulas": {k: str(v) for k, v in exact.items()},
                            "axiom": float(ax[i]),
                            "policyengine": float(pe[i]),
                            "reproduced": abs(ax[i] - pe[i]) >= spec["gap"]
                            and (ax[i] - pe[i])
                            * (exact["axiom"] - exact["policyengine"])
                            > 0,
                        }
                    )
                report["tests"] = compare(spec, rows, {"axiom": ax, "policyengine": pe})
                for item in spec.get("known", []):
                    if "max_gap" in item and any(
                        abs(a - b) > item["max_gap"]
                        for a, b in zip(ax, pe, strict=True)
                    ):
                        raise ValueError("sample exceeds inter-engine bound")
        with stage(report, "plants"):
            attempts = 0
            missed = []
            for s in searches:
                data = [v for _, c, v in tests if c is s.case]
                for side in SIDES:
                    expected = sum(
                        n.op in {"number", "min", "max"}
                        for n in nodes(getattr(s.case, side))
                    )
                    plants = list(s.plants(side, data[:25] + data[-12:]))
                    if len(plants) != expected or not expected:
                        raise ValueError("missing planted error checks")
                    attempts += len(plants)
                    missed.extend(p for p in plants if p["why"])
            report["plants"] = {
                "checked": attempts,
                "detected": attempts - len(missed),
                "missed": missed,
            }
        report.update(verdict(spec, report["witnesses"]))
    except Exception as exc:  # noqa: BLE001 - preserve failed stage evidence in the CLI report
        report["error"] = f"{type(exc).__name__}: {exc}"
    return report
