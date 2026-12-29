"""Run the scoped trial and keep validation, search and replay evidence together."""

import multiprocessing
import subprocess
import time
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from fractions import Fraction
from hashlib import sha256
from importlib.metadata import version

from .axiom import Program
from .graph import evaluate, nodes
from .policyengine import formula_at, load_country, model
from .replay import axiom_batch, compare, full_replay, money, pe_batch
from .rules import bind, load
from .sample import COUNT, full_sample, samples

SEED = 20261229
SIDES = ("axiom", "policyengine")


@contextmanager
def stage(report, name):
    start = time.monotonic()
    try:
        yield
    finally:
        report["seconds"][name] = round(time.monotonic() - start, 3)


@contextmanager
def country_worker():
    # Start before the scoped loader installs its package stub. Country
    # initialization can overlap both translation and the local replays.
    with ProcessPoolExecutor(
        max_workers=1, mp_context=multiprocessing.get_context("spawn")
    ) as pool:
        yield pool, pool.submit(load_country)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def known_regions(spec, queries):
    results = {(q["case"], q["ask"]): q["z3"] for q in queries}
    regions = []
    for item in spec.get("known", []):
        issue = item["issue"]
        residual = "outside" if "max_gap" in item else f"residual:{issue}"
        regions.append(
            {
                **item,
                "cases": [
                    {
                        spec["axis"]: label,
                        "match": results.get((label, issue), "not asked"),
                        "excess": results.get((label, residual), "not asked"),
                    }
                    for label in spec["cases"]
                ],
            }
        )
    return regions


def verdict(spec, witnesses, *, full=False):
    expected = {x["issue"] for x in spec.get("known", [])}
    missing = sorted(expected - {w["issue"] for w in witnesses})
    if not full:
        return {"status": "Unknown", "ok": False, "missing": missing}
    status = "Same"
    if witnesses:
        status = (
            "Different" if all(w["reproduced"] for w in witnesses) else "Formula only"
        )
    ok = (
        not missing
        and status != "Formula only"
        and all(w["issue"] in expected for w in witnesses)
    )
    return {"status": status, "ok": ok, "missing": missing}


def validate(report, spec, found, rows, ax, pe, full_rows, full_pe):
    """Check the replayed gap independently of the formula search."""
    by_id = {row[0]: value for row, value in zip(rows, ax, strict=True)}
    full_ax = [by_id[key] for key, _, _ in full_rows]
    if len(full_pe) != len(full_rows) or len(full_rows) < len(found) + 200:
        raise ValueError("incomplete full replay")
    known = {
        (region["issue"], case[spec["axis"]]): case
        for region in report.get("known", [])
        for case in region["cases"]
    }
    examples = {}
    for i, (issue, c, env) in enumerate(found):
        if full_rows[i] != (f"w{i}", c, env):
            raise ValueError("misordered full replay witnesses")
        exact = {side: evaluate(getattr(c, side), env) for side in SIDES}
        gap = full_ax[i] - full_pe[i]
        reproduced = (
            abs(gap) >= spec["gap"]
            and gap * (exact["axiom"] - exact["policyengine"]) > 0
        )
        if (issue, c.label) in known:
            known[issue, c.label]["reproduced"] = reproduced
            # Keep one example per known issue, preferring a failed replay
            # so a later status cannot silently be counted as reproduced.
            if issue in examples:
                if reproduced:
                    continue
                report["witnesses"].remove(examples[issue])
        report["witnesses"].append(
            {
                "issue": issue,
                spec["axis"]: c.label,
                "inputs": {
                    k: money(v) if isinstance(v, Fraction) else v
                    for k, v in env.items()
                },
                "formulas": {k: str(v) for k, v in exact.items()},
                "axiom": float(full_ax[i]),
                "policyengine": float(full_pe[i]),
                "reproduced": reproduced,
            }
        )
        examples[issue] = report["witnesses"][-1]
    result = verdict(spec, report["witnesses"], full=True)
    # Preserve a failed reproduction even when it also violates a translation limit.
    if result["status"] == "Formula only":
        report.update(result)
    report["tests"] = compare(spec, rows, {"axiom": ax, "policyengine": pe})
    report["full_policyengine"]["tests"] = compare(
        spec, full_rows, {"axiom": full_ax, "policyengine": full_pe}
    )["policyengine"]
    for item in spec.get("known", []):
        if "max_gap" in item and any(
            abs(a - b) > item["max_gap"]
            for left, right in ((ax, pe), (full_ax, full_pe))
            for a, b in zip(left, right, strict=True)
        ):
            raise ValueError("sample exceeds inter-engine bound")
    report["comparison"] = result


def run(name, binary, artifacts, timeout=25000):
    report = {
        "rule": name,
        "seconds": {},
        "ok": False,
        "status": "Unknown",
        "witnesses": [],
    }
    try:
        with stage(report, "load"):
            spec = load(name)
            path = artifacts / (spec["artifact"] + ".json")
            program = Program.read(path, spec["interval"])
            from .solver import search

            report.update(
                scope=spec["scope"],
                period=spec["period"],
                gap=spec["gap"],
                seed=SEED,
                timeout_ms=timeout,
                known=known_regions(spec, []),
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
        loading = time.monotonic()
        with country_worker() as (country, ready), model(spec) as system:
            report["seconds"]["policyengine_load"] = round(
                time.monotonic() - loading, 3
            )
            with stage(report, "translation"):
                reads = {}
                cases = [
                    bind(spec, label, system).translate(spec, program, system, reads)
                    for label in spec["cases"]
                ]
                formulas = {
                    name: formula_at(system, name, spec["period"])
                    for name in system.variables
                }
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
                report["known"] = known_regions(spec, report["queries"])
            with stage(report, "sampling"):
                tests, edges = samples(cases, SEED)
                if any(
                    sum(n for k, n in edges.items() if k.startswith(side + "."))
                    != COUNT
                    for side in SIDES
                ):
                    raise ValueError("incomplete translation probe inventory")
                report["thresholds"] = edges
                for s in searches:
                    found.extend(s.additional)
                probes = [(f"w{i}", c, env) for i, (_, c, env) in enumerate(found)]
                probes.extend(
                    (f"p{i}", s.case, s.scope_example) for i, s in enumerate(searches)
                )
                rows = probes + tests
                full_rows = probes + full_sample(tests)
            with stage(report, "axiom"):
                ax = axiom_batch(spec, program, path, binary, rows)
            with stage(report, "policyengine"):
                pe = pe_batch(spec, system, rows)
            with stage(report, "full_policyengine"):
                report["seconds"]["country_load"] = ready.result()
                full_pe = country.submit(
                    full_replay, spec, full_rows, reads, formulas
                ).result()
                report["full_policyengine"] = {
                    "variables": sorted(formulas),
                    "parameters": sorted(".".join(path) for path in reads),
                    "solver": len(probes),
                    "random": 100,
                    "thresholds": 100,
                }
            with stage(report, "validation"):
                validate(report, spec, found, rows, ax, pe, full_rows, full_pe)
        with stage(report, "plants"):
            progress = report["plants"] = {"checked": 0, "detected": 0, "missed": []}
            for s in searches:
                data = [v for _, c, v in tests if c is s.case]
                for side in SIDES:
                    expected = sum(
                        n.op in {"number", "min", "max"}
                        for n in nodes(getattr(s.case, side))
                    )
                    count = 0
                    for plant in s.plants(side, data[:25] + data[-12:]):
                        count += 1
                        progress["checked"] += 1
                        if plant["why"]:
                            progress["missed"].append(plant)
                        else:
                            progress["detected"] += 1
                    if count != expected or not expected:
                        raise ValueError("missing planted error checks")
        report.update(report["comparison"])
    except Exception as exc:  # noqa: BLE001 - preserve failed stage evidence in the CLI report
        report["error"] = f"{type(exc).__name__}: {exc}"
    return report
