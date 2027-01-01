"""Batch replay. Bind answers to the requested identities before comparing."""

import json
import subprocess
from decimal import Decimal
from fractions import Fraction
from itertools import batched

from .graph import evaluate, literal
from .policyengine import check_country


def ordered(expected, actual, answers):
    if (
        not expected
        or list(actual) != expected
        or len(expected) != len(answers)
        or len(set(expected)) != len(expected)
    ):
        raise ValueError(
            f"missing, extra, duplicate or misordered answers (expected {len(expected)}, got {len(answers)})"
        )
    result = []
    for key, value in zip(expected, answers, strict=True):
        try:
            result.append(Fraction(str(value)))
        except (ValueError, ZeroDivisionError) as exc:
            raise ValueError(f"{key}: non-finite or nonnumeric answer {value}") from exc
    return result


def money(value):
    cents = Fraction(value) * 100
    if cents.denominator != 1:
        raise ValueError(f"not whole cents: {value}")
    return f"{'-' if cents < 0 else ''}{abs(int(cents)) // 100}.{abs(int(cents)) % 100:02d}"


def wire(v, integer):
    if isinstance(v, bool):
        return {"kind": "bool", "value": v}
    if integer:
        if v != int(v):
            raise ValueError("fractional integer")
        return {"kind": "integer", "value": int(v)}
    return {"kind": "decimal", "value": money(v)}


def axiom_batch(spec, program, path, binary, rows):
    # The explain evaluator searches the dataset for each query. Keep both
    # its working set and its trace output bounded.

    return [
        x
        for batch in batched(rows, 150)
        for x in _batch(spec, program, path, binary, batch)
    ]


def _batch(spec, program, path, binary, rows):
    tax = spec["axis"] == "filing_status"
    interval = spec["interval"]
    period = {"period_kind": "tax_year" if tax else "month", **interval}
    target = program.derived[spec["axiom"]]["id"]
    inputs, relations, queries = [], [], []
    for key, case, values in rows:
        for name, node in case.ax.items():
            inputs.extend(
                {
                    "name": owner,
                    "entity": "TaxUnit" if tax else "Household",
                    "entity_id": key,
                    "interval": interval,
                    "value": wire(
                        evaluate(node, values),
                        (node.kind == "int" and node.op != "fixed")
                        or name in spec.get("integer_inputs", []),
                    ),
                }
                for owner in sorted(program.owners[name])
            )
        for relation, people in case.relations.items():
            slot = program.member_slot(relation)
            for i, facts in enumerate(people):
                person = f"{key}_p{i}"
                pair = [key, person] if slot == 1 else [person, key]
                relations.append(
                    {"name": relation, "tuple": pair, "interval": interval}
                )
                for name, value in facts.items():
                    observed = evaluate(literal(value, fixed=True), values)
                    inputs.extend(
                        {
                            "name": owner,
                            "entity": "Person",
                            "entity_id": person,
                            "interval": interval,
                            "value": wire(
                                observed, name in spec.get("integer_inputs", [])
                            ),
                        }
                        for owner in sorted(program.owners[name])
                    )
        queries.append({"entity_id": key, "period": period, "outputs": [target]})
    payload = {
        "mode": "explain",
        "dataset": {"inputs": inputs, "relations": relations},
        "queries": queries,
    }
    proc = subprocess.run(
        [binary, "run-compiled", "--artifact", path],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        timeout=90,
        check=False,
    )
    if proc.returncode:
        raise ValueError(
            f"Axiom exit {proc.returncode}: {(proc.stderr or proc.stdout)[:800]}"
        )
    results = json.loads(proc.stdout, parse_float=Decimal)["results"]
    if any(list(r["outputs"]) != [target] for r in results):
        raise ValueError(f"missing or extra Axiom output for {target}")
    return ordered(
        [q["entity_id"] for q in queries],
        [r["entity_id"] for r in results],
        [r["outputs"][target]["value"]["value"] for r in results],
    )


def full_replay(spec, rows, reads, formulas):
    from policyengine_us import Simulation

    def simulate(data):
        sim = Simulation(situation=data)
        check_country(sim.tax_benefit_system, spec["period"], reads, formulas)
        return sim

    return pe_batch(
        spec, Simulation.default_tax_benefit_system_instance, rows, simulate
    )


def pe_batch(spec, system, rows, simulate=None):
    if simulate is None:
        from policyengine_core.simulations import Simulation

        def simulate(data):
            return Simulation(tax_benefit_system=system, situation=data)

    return [
        x
        for part in batched(rows, 150)
        for x in _pe_batch(spec, system, part, simulate)
    ]


def _pe_batch(spec, system, rows, simulate):
    tax = spec["axis"] == "filing_status"
    period = spec["period"]
    year = period[:4]
    data = {e.plural: {} for e in system.entities}
    people = data["people"]
    roles = []
    for key, case, values in rows:
        members = [f"{key}_p{i}" for i in range(case.size)]
        for i, pid in enumerate(members):
            role = "SPOUSE" if tax and i else "HEAD"
            roles.append(role)
            people[pid] = {"tax_unit_role_input": {year: role}}
        for plural, units in data.items():
            if plural == "people":
                continue
            if not tax and plural in {"tax_units", "marital_units", "families"}:
                for pid in members:
                    units[pid] = {"members": [pid]}
            else:
                units[key] = {"members": members}
        for name, expr in case.pe.items():
            v = system.variables[name]
            target_period = year if v.definition_period == "year" else period

            def put(
                record, node, v=v, name=name, values=values, target_period=target_period
            ):
                value = node if isinstance(node, str) else evaluate(node, values)
                if enum := getattr(v, "possible_values", None):
                    value = list(enum)[int(value)].name
                elif isinstance(value, Fraction):
                    value = int(value) if v.value_type is int else float(value)
                    # Core divides a yearly flow by twelve and keeps a stock.
                    if v.quantity_type == "flow" and target_period != period:
                        value *= 12
                record[name] = {target_period: value}

            if v.entity.key == "person":
                for pid, node in zip(members, expr, strict=True):
                    put(people[pid], node)
            else:
                put(data[v.entity.plural][key], expr)
    sim = simulate(data)
    ids = [row[0] for row in rows]

    def read(name):
        entity = system.variables[name].entity.key
        return ordered(ids, sim.populations[entity].ids, sim.calculate(name, period))

    if (
        list(sim.populations["person"].ids) != list(people)
        or list(sim.calculate("tax_unit_role_input", year).decode_to_str()) != roles
    ):
        raise ValueError("person order or role changed")
    for name, role in (("is_tax_unit_head", "HEAD"), ("is_tax_unit_spouse", "SPOUSE")):
        if list(sim.calculate(name, year)) != [r == role for r in roles]:
            raise ValueError(f"{name}: role mismatch")
    answers = read(spec["policyengine"])
    for audit in spec.get("audit", []):
        if read(audit) != answers:
            raise ValueError(f"{audit} differs from reported output")
    return answers


def compare(spec, rows, answers):
    if not rows or set(answers) != {"axiom", "policyengine"}:
        raise ValueError("incomplete translation test")
    if len({key for key, _, _ in rows}) != len(rows):
        raise ValueError("duplicate requested household")
    tests = {}
    for side, values in answers.items():
        limit = Fraction(str(spec["limits"][side]))
        errors = []
        for (key, case, env), actual in zip(rows, values, strict=True):
            if not isinstance(actual, Fraction):
                raise TypeError(f"{key}: unvalidated {side} answer")
            expected = evaluate(getattr(case, side), env)
            gap = abs(actual - expected)
            if gap > limit:
                raise ValueError(
                    f"{key} {case.label} {side}: {actual} vs {expected} exceeds {limit}, {env}"
                )
            errors.append(gap)
        tests[side] = {
            "count": len(errors),
            "limit": float(limit),
            "max_error": float(max(errors)),
            "changed": sum(bool(x) for x in errors),
        }
    return tests
