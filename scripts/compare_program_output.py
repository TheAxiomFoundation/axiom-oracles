"""Check recorded Colorado SNAP arithmetic against a separately pinned plan."""

import argparse
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "co-snap-comparison"
PLAN_SHA256 = "379248c7266a2775c397c6e3d21968fccc0b28420bc636b40d7f9760b96d5d72"
OUTPUT = "us-co:regulations/10-ccr-2506-1/4.207.2#snap_allotment"
PERIOD = {"period_kind": "month", "start": "2026-01-01", "end": "2026-01-31"}
SCOPE = "allotment arithmetic on eligible examples"


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _unique(pairs):
    result = dict(pairs)
    require(len(pairs) == len(result), "duplicate JSON key")
    return result


def _load(raw):
    try:
        return json.loads(raw, object_pairs_hook=_unique)
    except (json.JSONDecodeError, UnicodeError, RecursionError) as exc:
        raise ValueError("invalid JSON") from exc


def _fields(obj, *fields):
    require(isinstance(obj, dict) and obj.keys() == set(fields), "unexpected or missing fields")


def _amount(value):
    require(isinstance(value, str) and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value),
            "expected nonnegative decimal string")
    return Decimal(value)


def _digest(value):
    require(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value), "invalid SHA-256")


def _index(rows):
    require(isinstance(rows, list), "expected case list")
    index = {}
    for row in rows:
        require(isinstance(row, dict), "invalid case")
        name = row.get("id")
        require(isinstance(name, str) and name.strip() and name not in index, "invalid or duplicate case")
        index[name] = row
    return index


def _plan(raw, pin):
    require(sha256(raw).hexdigest() == pin, "comparison plan digest mismatch")
    plan = _load(raw)
    _fields(plan, "schema", "source_plan_sha256", "scope", "reference", "absolute_tolerance",
            "relative_tolerance", "cases", "context")
    require(plan["schema"] == "axiom_oracles.program_output_plan.v1" and plan["scope"] == SCOPE,
            "unexpected comparison scope")
    _digest(plan["source_plan_sha256"])
    require(_amount(plan["absolute_tolerance"]) == _amount(plan["relative_tolerance"]) == 0,
            "only exact comparisons supported")
    ref = plan["reference"]
    _fields(ref, "kind", "version", "path", "sha256")
    require(ref["kind"] == "public companion regression"
            and ref["path"] == "us-co/policies/cdhs/snap/fy-2026-benefit-calculation.test.yaml"
            and isinstance(ref["version"], str) and re.fullmatch("[0-9a-f]{40}", ref["version"]),
            "invalid companion reference")
    _digest(ref["sha256"])
    context = plan["context"]
    hashes = ("inventory_sha256", "effective_sha256", "registry_sha256",
              "executor_sha256", "binding_sha256")
    _fields(context, *hashes, "adapter_sha256", "mapping", "period", "unit")
    for key in hashes:
        _digest(context[key])
    adapters = context["adapter_sha256"]
    require(isinstance(adapters, list) and len(adapters) == 5, "expected five adapters")
    for adapter in adapters:
        _digest(adapter)
    require(context["mapping"] == {"snap_benefit_amount": OUTPUT}
            and context["period"] == PERIOD and context["unit"] == "USD", "wrong output scope")
    cases = _index(plan["cases"])
    for case in cases.values():
        optional = {"exclude_sha256", "classification"} & case.keys()
        require(len(optional) < 2, "conflicting dispositions")
        _fields(case, "id", "request_sha256", "wire_sha256", "proration", "expected", *optional)
        _digest(case["request_sha256"])
        _digest(case["wire_sha256"])
        _amount(case["expected"])
        require(case["proration"] in ("holds", "not_holds"), "invalid proration")
        if "exclude_sha256" in case:
            _digest(case["exclude_sha256"])
        if "classification" in case:
            label = case["classification"]
            _fields(label, "actual", "evidence_sha256")
            _digest(label["evidence_sha256"])
            _amount(label["actual"])
    require({c["proration"] for c in cases.values()} == {"holds", "not_holds"},
            "need both ongoing and prorated cases")
    for key in ("request_sha256", "wire_sha256"):
        require(len({c[key] for c in cases.values()}) == len(cases), f"duplicate {key}")
    return context, cases


def _score(case, row):
    _fields(row, "id", "request_sha256", "wire_sha256", "proration", "outputs")
    for key in ("request_sha256", "wire_sha256", "proration"):
        require(case[key] == row[key], f"{key} mismatch")
    outputs = row["outputs"]
    require(isinstance(outputs, list) and len(outputs) == 1, "expected one output")
    item = outputs[0]
    _fields(item, "id", "kind", "dtype", "unit", "value")
    _fields(item["value"], "kind", "value")
    require(item["id"] == OUTPUT and item["unit"] == "USD" and item["kind"] == "scalar"
            and item["dtype"] == item["value"]["kind"] == "decimal", "wrong typed output")
    actual = _amount(item["value"]["value"])
    if "exclude_sha256" in case:
        return "excluded"
    if actual == _amount(case["expected"]):
        return "raw_match"
    if "classification" in case and actual == _amount(case["classification"]["actual"]):
        return "classified_difference"
    return "open_error"


def _compare(context, cases, pin, attempt):
    require(isinstance(attempt, dict) and attempt.get("plan_sha256") == pin, "wrong plan")
    if attempt.get("status") in ("skipped", "failed"):
        _fields(attempt, "plan_sha256", "status")
        return {"status": attempt["status"]}
    _fields(attempt, "plan_sha256", "status", "context", "rows")
    require(attempt["status"] == "observed", "unrecognized attempt status")
    observed = attempt["context"]
    _fields(observed, *context)
    for key in context:
        require(observed[key] == context[key], f"{key} mismatch")
    rows = _index(attempt["rows"])
    require(cases.keys() == rows.keys(), "case set mismatch")
    outcomes = {name: _score(case, rows[name]) for name, case in cases.items()}
    counts = dict.fromkeys(("raw_match", "classified_difference", "open_error", "excluded"), 0)
    for outcome in outcomes.values():
        counts[outcome] += 1
    status = "success" if counts["raw_match"] == len(cases) else "differences"
    return {"status": status, "denominator": len(cases), "counts": counts, "outcomes": outcomes}


def report(plan: bytes, pin: str, history: Path) -> dict:
    """Replay the durable log in order, deriving both statuses from the observations."""
    context, cases = _plan(plan, pin)
    entries = _load(history.read_bytes())
    require(isinstance(entries, list) and entries, "expected nonempty history")
    last_success = None
    for index, entry in enumerate(entries, 1):
        latest = {"sequence": index}
        try:
            _fields(entry, "file", "sha256")
            name = entry["file"]
            require(isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_-]+\.json", name),
                    "expected observation filename")
            _digest(entry["sha256"])
            path = history.parent / name
            require(not path.is_symlink() and path.is_file(), "missing observation")
            raw = path.read_bytes()
            latest["sha256"] = sha256(raw).hexdigest()
            require(latest["sha256"] == entry["sha256"], "observation digest mismatch")
            latest.update(_compare(context, cases, pin, _load(raw)))
        except OSError:
            latest.update(status="rejected", reason="unreadable observation")
        except ValueError as exc:
            latest.update(status="rejected", reason=str(exc))
        if latest["status"] == "success":
            last_success = latest
    return {"plan_sha256": pin, "scope": SCOPE, "eligibility_claim": False,
            "independent_oracle": False, "latest": latest, "last_success": last_success}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("history", type=Path, help="ordered list of observation files and digests")
    parser.add_argument("--plan", type=Path, default=EXAMPLES / "plan.json")
    parser.add_argument("--plan-sha256", default=PLAN_SHA256)
    args = parser.parse_args(argv)
    try:
        result = report(args.plan.read_bytes(), args.plan_sha256, args.history)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))
    return 0 if result["latest"]["status"] == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
