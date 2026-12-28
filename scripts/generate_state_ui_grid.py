#!/usr/bin/env python3
"""Evaluate one state's synthetic UI wage histories, one Person per simulation."""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections import Counter, defaultdict
from decimal import Decimal
from importlib.metadata import version
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from axiom_oracles.provenance import (  # noqa: E402
    build_provenance,
    portable_report,
    rulespec_provenance,
)
from scripts import run_comparison as registry  # noqa: E402

INPUTS = (
    "base_period_wages",
    "high_quarter_wages",
    "quarters_with_wages",
    "gross_weekly_earnings",
)
OUTPUTS = {
    "monetarily_eligible": "judgment",
    "weekly_benefit_amount": "amount",
    "max_weeks": "amount",
    "maximum_benefit_amount": "amount",
}


def _cents(value: int | float) -> int:
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError(f"invalid wage amount {value!r}")
    cents = Decimal(str(value)) * 100
    if cents != int(cents):
        raise ValueError(f"wages must be in whole cents, got {value!r}")
    return int(cents)


def _inputs(case: dict) -> dict:
    # Mirror policyengine_us/variables/gov/states/_ui_wage_records.py before
    # simulation. An impossible wage history is never an ineligible test case.
    values = {key: case[key] for key in INPUTS if key in case}
    values.setdefault("gross_weekly_earnings", 0)
    if set(values) != set(INPUTS) or case.keys() - {*INPUTS, "id", "note"}:
        raise ValueError(f"{case['id']}: invalid grid input keys")
    base = _cents(values["base_period_wages"])
    high = _cents(values["high_quarter_wages"])
    _cents(values["gross_weekly_earnings"])
    q = values["quarters_with_wages"]
    if (
        type(q) is not int
        or not 0 <= q <= 4
        or not (
            (q == base == high == 0)
            or (q > 0 and high > 0 and high + q - 1 <= base <= q * high)
        )
    ):
        raise ValueError(f"{case['id']}: impossible four-quarter wage record")
    return values


def validate_config(config: dict, state: str) -> dict:
    """Validate the complete grid before invoking either engine."""
    runner = config["runner"]
    params = runner["parameters"]
    if (
        not re.fullmatch("[A-Z]{2}", state)
        or config["name"] != f"{state.lower()}-ui-grid"
        or runner["type"] != "state-ui-grid"
        or params["state"] != state
        or params["period"] != "2026"
    ):
        raise ValueError(f"expected a {state} state-ui-grid for period 2026")
    registry._state_ui_grid_pins(params)
    outputs = params["outputs"]
    if not outputs or outputs.keys() - OUTPUTS.keys():
        raise ValueError(f"unknown or empty UI outputs: {list(outputs)}")
    # Absolute RuleSpec references also identify the module to compile.
    segment = r"[A-Za-z0-9_][A-Za-z0-9_.-]*"
    module = rf"us-{state.lower()}:{segment}(?:/{segment})*#"
    prefix = f"{state.lower()}_ui_"
    mapped = set()
    for key, entry in outputs.items():
        if entry.keys() - {"policyengine_variable", "axiom_output", "status"}:
            raise ValueError(f"{key}: unknown output mapping key")
        variable = entry.get("policyengine_variable")
        if not isinstance(variable, str) or not re.fullmatch(
            prefix + r"[a-z0-9_]+", variable
        ):
            raise ValueError(f"{key}: invalid PolicyEngine variable for {state}")
        if "axiom_output" not in entry:
            raise ValueError(f"{key}: missing axiom_output")
        legal_id = entry["axiom_output"]
        if legal_id is None:
            if entry.get("status") != "pending-encoding":
                raise ValueError(f"{key}: null axiom_output requires pending-encoding")
        elif (
            not isinstance(legal_id, str)
            or not re.fullmatch(module + r"[A-Za-z0-9_]+", legal_id)
            or entry.get("status", "mapped") != "mapped"
            or legal_id in mapped
        ):
            raise ValueError(f"{key}: invalid or duplicate axiom_output legal id")
        else:
            mapped.add(legal_id)
    diagnostics = params.get("diagnostics", {})
    if set(diagnostics) - {"weekly_payable"} or any(
        not isinstance(v, str) or not re.fullmatch(prefix + r"[a-z0-9_]+", v)
        for v in diagnostics.values()
    ):
        raise ValueError(f"invalid UI diagnostics for {state}")
    variables = [entry["policyengine_variable"] for entry in outputs.values()]
    variables.extend(diagnostics.values())
    if len(set(variables)) != len(variables):
        raise ValueError("duplicate PolicyEngine output variable")
    inputs = params["axiom_inputs"]
    if set(inputs) != set(INPUTS):
        raise ValueError("axiom_inputs must map the four wage inputs")
    for key, slot in inputs.items():
        if slot is None and not mapped:
            continue
        if not isinstance(slot, str) or not re.fullmatch(
            module + r"input\.[A-Za-z0-9_]+", slot
        ):
            raise ValueError(f"{key}: invalid Axiom input legal id")
    if mapped and len(set(inputs.values())) != len(INPUTS):
        raise ValueError("duplicate Axiom input legal id")
    grid = params["grid"]
    if not grid or len({case["id"] for case in grid}) != len(grid):
        raise ValueError("grid requires unique case IDs and at least one case")
    cases = []
    for case in grid:
        if not case.get("id") or not case.get("note"):
            raise ValueError("each case requires an id and a note")
        cases.append({"id": case["id"], "note": case["note"], "inputs": _inputs(case)})
    return {**params, "grid": cases}


def _policyengine_values(params: dict, inputs: dict, simulation_cls) -> dict:
    period, state = params["period"], params["state"]
    person = {
        f"{state.lower()}_ui_{key}": {period: value} for key, value in inputs.items()
    }
    situation = {
        "people": {"claimant": person},
        "tax_units": {"tu": {"members": ["claimant"]}},
        "families": {"f": {"members": ["claimant"]}},
        "spm_units": {"s": {"members": ["claimant"]}},
        "households": {"h": {"members": ["claimant"], "state_code": {period: state}}},
    }
    simulation = simulation_cls(situation=situation)
    variables = {
        key: entry["policyengine_variable"] for key, entry in params["outputs"].items()
    }
    values = {}
    for key, variable in (variables | params.get("diagnostics", {})).items():
        result = simulation.calculate(variable, period)
        (value,) = getattr(result, "values", result)
        value = value.item() if hasattr(value, "item") else value
        if OUTPUTS.get(key) == "judgment":
            valid = isinstance(value, bool)
        else:
            valid = type(value) in (int, float) and math.isfinite(value)
        if not valid:
            raise ValueError(f"{variable}: invalid PolicyEngine value {value!r}")
        values[key] = value
    return values


def _axiom_values(params: dict, mapped: dict, root: Path, binary: Path) -> dict:
    from axiom_oracles.rulespec_fixture_engine import evaluate_fixture_cases

    records = {
        case["id"]: {
            "name": case["id"],
            "period": params["period"],
            "input": {
                params["axiom_inputs"][key]: (
                    value if key == "quarters_with_wages" else Decimal(str(value))
                )
                for key, value in case["inputs"].items()
            },
        }
        for case in params["grid"]
    }
    # Compile each mapped module once. These records deliberately contain
    # only inputs, so the values below must come from run-compiled.
    by_module = defaultdict(dict)
    for key, output in mapped.items():
        by_module[output.split("#")[0]][key] = output
    values = {case_id: {} for case_id in records}
    for module, outputs in by_module.items():
        results = evaluate_fixture_cases(
            binary,
            module,
            [root],
            records,
            lambda _id, _record, ids=outputs: ids.values(),
        )
        for case_id, row in results.items():
            for key, output in outputs.items():
                value = row[output]
                if OUTPUTS[key] == "judgment":
                    if value not in ("holds", "not_holds"):
                        raise ValueError(f"{output}: indeterminate judgment {value!r}")
                    value = value == "holds"
                elif not isinstance(value, Decimal) or not value.is_finite():
                    raise ValueError(f"{output}: invalid engine amount {value!r}")
                else:
                    value = float(value)
                values[case_id][key] = value
    return values


def generate(
    config: dict,
    state: str,
    *,
    simulation_cls=None,
    rulespec_root: Path | None = None,
    engine_binary: Path | None = None,
) -> dict:
    params = validate_config(config, state)
    oracle = registry._state_ui_grid_oracle(params)
    if simulation_cls is None:
        from policyengine_us import Simulation

        for pin in registry._state_ui_grid_pins(params):
            package, expected = pin.split("==")
            if version(package) != expected:
                raise RuntimeError(f"state-ui-grid requires {pin}")
        simulation_cls = Simulation

    outputs = params["outputs"]
    mapped = {
        key: entry["axiom_output"]
        for key, entry in outputs.items()
        if entry["axiom_output"] is not None
    }
    receipt = None
    rulespecs = []
    engines = {"right": "policyengine"}
    axiom = {}
    if mapped:
        from axiom_oracles.engine_identity import engine_receipt

        if rulespec_root is None and engine_binary is None:
            rulespec_root, receipt = registry._state_ui_grid_engine(params)
            engine_binary = Path(receipt["binary_path"])
        elif rulespec_root is None or engine_binary is None:
            raise ValueError("supply both --rulespec-root and --engine-binary")
        else:
            receipt = engine_receipt(engine_binary)
        if not receipt["commit"]:
            raise RuntimeError("state-ui-grid requires a verified engine receipt")
        axiom = _axiom_values(params, mapped, rulespec_root, engine_binary)
        rulespecs = rulespec_provenance([rulespec_root])
        engines["left"] = "axiom"

    report = _build_report(params, mapped, axiom, simulation_cls)
    report["suite"] = config["name"]
    report["engines"] = engines
    report["provenance"] = build_provenance(
        generated_by=f"scripts/generate_state_ui_grid.py::{config['name']}",
        oracle=oracle,
        engine=receipt,
        rulespecs=rulespecs,
    )
    return portable_report(report)


def _build_report(params: dict, mapped: dict, axiom: dict, simulation_cls) -> dict:
    outputs = params["outputs"]
    cases = []
    mismatches = []
    counts = Counter()
    for case in params["grid"]:
        case_id = case["id"]
        inputs = case["inputs"]
        pe = _policyengine_values(params, inputs, simulation_cls)
        observations = {}
        differences = []
        for key in outputs:
            observation = {"policyengine": pe[key]}
            observations[key] = observation
            if key not in mapped:
                observation["axiom_status"] = "not encoded"
                continue
            left, right = axiom[case_id][key], pe[key]
            observation.update(axiom=left, matched=left == right)
            if left != right:
                counts[key] += 1
                difference = {
                    "case_id": case_id,
                    "concept": mapped[key],
                    "kind": f"{OUTPUTS[key]}_difference",
                    "engines": ["axiom", "policyengine"],
                    "left_engine": "axiom",
                    "right_engine": "policyengine",
                    "left": left,
                    "right": right,
                }
                if OUTPUTS[key] == "amount":
                    difference["difference"] = left - right
                differences.append(difference)
        mismatches.extend(differences)
        cases.append(
            {
                "case_id": case_id,
                "description": case["note"],
                "period": params["period"],
                "inputs": {"state_code": params["state"], **inputs},
                "outputs": observations,
                "policyengine_diagnostics": {
                    k: pe[k] for k in params.get("diagnostics", {})
                },
                "mismatches": differences,
            }
        )

    compared = len(mapped) * len(cases)
    return {
        "schema_version": "axiom.comparison_report.v2",
        "population": "case-grid",
        "validation_year": int(params["period"]),
        "validation_period": params["period"],
        "axiom_inputs": params["axiom_inputs"],
        "outputs": outputs,
        "diagnostics": params.get("diagnostics", {}),
        "case_count": len(cases),
        "summary": {
            "output_coverage": f"{len(mapped)} of {len(outputs)} outputs compared",
            "comparison_count": compared,
            "match_count": compared - len(mismatches),
            "mismatch_count": len(mismatches),
        },
        "aggregates": [
            {
                "concept": output,
                "comparison": OUTPUTS[key],
                "comparison_count": len(cases),
                "match_count": len(cases) - counts[key],
                "mismatch_count": counts[key],
            }
            for key, output in mapped.items()
        ],
        "mismatches": mismatches,
        "cases": cases,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, type=str.upper)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--rulespec-root", type=Path)
    parser.add_argument("--engine-binary", type=Path)
    args = parser.parse_args(argv)
    if not re.fullmatch("[A-Z]{2}", args.state):
        parser.error("--state requires a two-letter state code")
    config = registry._load_comparison(f"{args.state.lower()}-ui-grid")
    report = generate(
        config,
        args.state,
        rulespec_root=args.rulespec_root,
        engine_binary=args.engine_binary,
    )
    output = args.output or Path(config["artifacts"]["report_basename"] + ".json")
    output.write_text(json.dumps(report, allow_nan=False, indent=2) + "\n")
    print(f"{config['name']}: {report['summary']['output_coverage']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
