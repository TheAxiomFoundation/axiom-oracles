#!/usr/bin/env python3
"""Build dispositions/uk-fuel-duty.yaml from the committed fuel duty schedule report.

Each mismatch row in the report carries ``pe_mechanism``
(scripts/generate_uk_fuel_duty.py). This script groups the reconciled rows by
(fiscal year, mechanism) and writes one selector-bound entry per group:

* ``rpi_indexation_not_enacted``: from 1 July 2027 PolicyEngine applies the
  RPI rise announced at Budget 2026, which no enacted instrument provides; the
  statute holds s.6(1A) at £0.5795. ``explained_residual``.
  PolicyEngine models announced policy by design (its parameter file says the
  rise "is policy, not law"), so this is a documented difference of
  convention, not a defect.

Every selected row is checked before it is explained. The Axiom value must be
the reference schedule (re-read from reference/uk-fuel-duty-schedule, not
trusted from the report) day-weighted over the fiscal year; the PolicyEngine
value must be its own dated schedule (as the generator recorded it from
PolicyEngine's parameter file) day-weighted the same way; and the two
schedules must differ only from 1 July 2027, with PolicyEngine higher.
Selector bindings pin the rows' values, so a new pin or rerun that moves them
expires the entries; rerun this script to rebuild them.

    uv run python scripts/build_uk_fuel_duty_dispositions.py [--check]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from axiom_oracles.comparison.dispositions import (  # noqa: E402
    evaluate_arithmetic,
    selected_rows_sha256,
)

SUITE = "uk-fuel-duty"
REPORT = REPO_ROOT / "dashboard" / "public" / "data" / "axiom-policyengine-uk-fuel-duty.json"
OUTPUT = REPO_ROOT / "dispositions" / f"{SUITE}.yaml"

# PolicyEngine's dated rates and its notes on them, as released in 3.23.0 (a
# source must name a full commit). Move it with the pin.
POLICYENGINE_PARAMETER = (
    "https://github.com/PolicyEngine/policyengine-uk/blob/"
    "df7b86a87aa5a6c5848e5464753f21a9076cd83e/"
    "policyengine_uk/parameters/gov/hmrc/fuel_duty/petrol_and_diesel.yaml"
)
AXIOM_ENCODING_ISSUE = "https://github.com/TheAxiomFoundation/rulespec-uk/issues/349"
BUDGET_2026_OOTLAR = (
    "https://www.gov.uk/government/publications/"
    "budget-2026-overview-of-tax-legislation-and-rates-ootlar/"
)
BUDGET_2026_SOURCES = (
    BUDGET_2026_OOTLAR + "budget-2026-overview-of-tax-legislation-and-rates-ootlar",
    BUDGET_2026_OOTLAR + "annex-a-rates-and-allowances",
)
RULESPEC_UK = "TheAxiomFoundation/rulespec-uk"
RULESPEC_SOURCE_PATHS = (
    "policies/govuk/fuel-duty.yaml",
    "policies/govuk/fuel-duty.test.yaml",
)


def sources(report: dict) -> list[str]:
    """Evidence sources, citing rulespec-uk at the commit the report ran against."""

    shas = {
        str(r.get("sha"))
        for r in report["provenance"].get("rulespecs") or []
        if r.get("repo") == RULESPEC_UK
    }
    if len(shas) != 1 or not re.fullmatch(r"[0-9a-f]{40}", next(iter(shas))):
        raise SystemExit(
            f"report provenance must name exactly one 40-hex {RULESPEC_UK} commit; "
            f"got {sorted(shas)}"
        )
    blob = f"https://github.com/{RULESPEC_UK}/blob/{shas.pop()}/uk"
    return [
        "reference/uk-fuel-duty-schedule/schedule.yaml",
        *(f"{blob}/{path}" for path in RULESPEC_SOURCE_PATHS),
        AXIOM_ENCODING_ISSUE,
        *BUDGET_2026_SOURCES,
        POLICYENGINE_PARAMETER,
    ]


TOLERANCE = 0.01

KIND = {"rpi_indexation_not_enacted": "explained_residual"}


def _mechanism_text(fiscal_year: str, schedule: dict) -> str:
    read = date.fromisoformat(schedule["law_as_at"])
    return (
        f"Fiscal year {fiscal_year}: from 1 July 2027 PolicyEngine raises fuel duty with the "
        "Retail Prices Index: to £0.6059 a litre, the rate HM Treasury published at Budget 2026 "
        "(OOTLAR Annex A), then by forecast RPI each 1 April from 2028. The government 'will "
        "also introduce legislation' for that rise (OOTLAR para. 2.18). The reference schedule "
        f"is the law as at {read.day} {read:%B %Y}, when no Finance Act or order provided it: "
        "SI 2026/1299 continues the £0.5295 rate to 30 June 2027, and HODA 1979 s.6(1A) "
        "charges £0.5795 a litre from 1 July 2027. "
        "PolicyEngine models announced policy by design; its parameter file says of the rise "
        "'That is policy, not law'. Both values are the "
        "fiscal year's litres at a day-weighted rate: the Axiom value from the reference "
        "schedule, the PolicyEngine value from its own dated parameter, which differs "
        "only from 1 July 2027."
    )


def _weighted_expression(segments: list[dict], rate_key: str, days: int, relief: float, litres: float) -> str:
    terms = " + ".join(f"{float(s[rate_key])!r} * {int(s['days'])}" for s in segments)
    return f"(({terms}) / {days} - {relief!r}) * {litres!r}"


def _check_row(row: dict, schedule: dict) -> tuple[str, str]:
    """Refuse to disposition a row that does not reconcile on both sides."""

    from generate_uk_fuel_duty import RPI_FORECAST_FROM, statutory_rate

    problems = []
    relief = float(row.get("rural_relief") or 0.0)
    litres = float(row["litres"])
    days = int(row["days"])
    axiom_segments = row["axiom_segments"]
    pe_segments = row["policyengine_dated_segments"]
    if sum(int(s["days"]) for s in axiom_segments) != days:
        problems.append("Axiom segments do not cover the fiscal year")
    if sum(int(s["days"]) for s in pe_segments) != days:
        problems.append("PolicyEngine segments do not cover the fiscal year")
    for segment in axiom_segments:
        statutory = statutory_rate(schedule, date.fromisoformat(segment["from"]))
        if abs(float(segment["reference_rate"]) - statutory) > 1e-12:
            problems.append(f"segment from {segment['from']}: {segment['reference_rate']} != schedule {statutory}")
    differing_days = 0
    for segment in pe_segments:
        day = date.fromisoformat(segment["from"])
        end = date.fromisoformat(segment["to"])
        rate = float(segment["rate"])
        while day <= end:
            statutory = statutory_rate(schedule, day)
            if abs(rate - statutory) > 1e-12:
                differing_days += 1
                if day < RPI_FORECAST_FROM or rate <= statutory:
                    problems.append(
                        f"PolicyEngine rate {rate} on {day} differs from the schedule "
                        f"({statutory}) before {RPI_FORECAST_FROM} or is not above it"
                    )
                    break
            day += timedelta(days=1)
    if not differing_days:
        problems.append("PolicyEngine's dated schedule equals the reference schedule")
    axiom_expr = _weighted_expression(axiom_segments, "reference_rate", days, relief, litres)
    pe_expr = _weighted_expression(pe_segments, "rate", days, relief, litres)
    for label, expression, value in (
        ("Axiom", axiom_expr, row["left"]),
        ("PolicyEngine", pe_expr, row["right"]),
    ):
        got = evaluate_arithmetic(expression)
        if abs(got - float(value)) > TOLERANCE:
            problems.append(f"{label} {value} does not reconcile ({expression} = {got})")
    if row["pe_mechanism"] not in KIND:
        problems.append(f"unknown mechanism {row['pe_mechanism']}")
    if problems:
        raise SystemExit(f"{row['case_id']}: " + "; ".join(problems))
    return axiom_expr, pe_expr


def build() -> dict:
    from generate_uk_fuel_duty import load_schedule

    schedule = load_schedule()
    report = json.loads(REPORT.read_text())
    groups: dict[tuple, list[dict]] = defaultdict(list)
    expressions: dict[str, tuple[str, str]] = {}
    for row in report.get("mismatches") or []:
        if row.get("pe_mechanism") not in KIND:
            continue
        expressions[row["case_id"]] = _check_row(row, schedule)
        groups[(row["fiscal_year"], row["pe_mechanism"], row["concept"])].append(row)

    entries = []
    for (fiscal_year, mechanism, concept), rows in sorted(groups.items()):
        rows = sorted(rows, key=lambda r: str(r["case_id"]))
        rep = rows[0]
        axiom_expr, pe_expr = expressions[rep["case_id"]]
        arithmetic = [
            {"expression": axiom_expr, "equals": round(float(rep["left"]), 6), "tolerance": TOLERANCE},
            {"expression": pe_expr, "equals": round(float(rep["right"]), 6), "tolerance": TOLERANCE},
            {
                "expression": f"({axiom_expr}) - ({pe_expr})",
                "equals": round(float(rep["left"]) - float(rep["right"]), 6),
                "tolerance": 2 * TOLERANCE,
            },
        ]
        entries.append(
            {
                "id": f"fd-fy{fiscal_year}-{mechanism.replace('_', '-')}",
                "concept": concept,
                "case_selector": {"case_ids": [r["case_id"] for r in rows]},
                "selector_binding": {"units": len(rows), "rows_sha256": selected_rows_sha256(rows)},
                "kind": "amount_difference",
                "disposition": KIND[mechanism],
                "evidence": {
                    "mechanism": _mechanism_text(fiscal_year, schedule),
                    "arithmetic": arithmetic,
                    "sources": sources(report),
                },
                "expires_on_source_change": True,
            }
        )
    return {
        "schema": "axiom_oracles.dispositions.v1",
        "suite": SUITE,
        "updated": report["provenance"].get("generated")
        or report["provenance"].get("generated_at", "")[:10],
        "entries": entries,
    }


HEADER = """\
# GENERATED by scripts/build_uk_fuel_duty_dispositions.py from the committed
# report; rerun it after regenerating the report. A row is explained only when
# both values reconcile to their day-weighted schedules and the schedules differ
# only by announced RPI uprating from 1 July 2027. Entries are selector-bound, so a
# rerun or re-pin that moves the rows expires them.
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if the file is stale")
    args = parser.parse_args()
    text = HEADER + yaml.safe_dump(build(), sort_keys=False, width=100, allow_unicode=True)
    if args.check:
        current = OUTPUT.read_text() if OUTPUT.exists() else ""
        if current != text:
            print(f"{OUTPUT.relative_to(REPO_ROOT)} is stale; rerun without --check")
            return 1
        print(f"{OUTPUT.relative_to(REPO_ROOT)} is current")
        return 0
    OUTPUT.write_text(text)
    print(f"Wrote {OUTPUT.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
