#!/usr/bin/env python3
"""Fuel duty dated-schedule grid: rulespec-uk vs PolicyEngine-UK, fiscal years 2025-26 to 2028-29.

Compares the encoded fuel duty module (rulespec-uk
``uk/policies/govuk/fuel-duty.yaml``, Hydrocarbon Oil Duties Act 1979 s.6)
against PolicyEngine-UK's ``fuel_duty`` for 1,000 litres of petrol a year in
each UK fiscal year (6 April to 5 April) from 2025-26 to 2028-29, plus one
rural-relief row a year.

PolicyEngine-UK (from 2.109.5, PolicyEngine-UK#1883) keys
``gov.hmrc.fuel_duty.petrol_and_diesel`` to each rate's effective date and,
with ``fiscal_year_blend``, day-weights that dated schedule across each fiscal
year when parameters are converted to annual values. Its ``fuel_duty`` for
model year Y is therefore the fiscal year's litres times the day-weighted
rate. A month-by-month comparison cannot see the dated schedule through that
conversion, so the grid compares fiscal-year amounts.

The Axiom side takes nothing from PolicyEngine for the main rate:

* The module grounds the HODA s.6(1A) standing rate (£0.5795 a litre).
* The temporary reduction comes from the dated statutory schedule in
  ``reference/uk-fuel-duty-schedule/schedule.yaml``: the Excise Duties
  (Surcharges or Rebates) Act 1979 orders (SI 2022/365 as continued by SI
  2023/329, 2024/300 and 2025/228, SI 2026/164 art. 3 as amended by SI
  2026/555, and SI 2026/1299 art. 2). The encoded fuel duty module still takes
  the reduction as an input (rulespec-uk#349), so the schedule supplies it.
* The engine evaluates the module once for each schedule segment inside the
  fiscal year, at the segment's start date and with its reduction; the harness
  day-weights those Axiom outputs exactly as PolicyEngine weights its rates
  (each day counts from its start; a fiscal year has 365 or 366 days).

Both sides use the rates per litre that HMRC publishes, column (D) of the
orders' tables. The operative charge is the standing rate less the percentage in
column (C), as rulespec-uk's ``uk/regulations/uksi/2022/365/3.yaml`` has it: up to
£0.0000109 a litre less, or £0.01085 on 1,000 litres, which is more than the
tolerance here. Each row in ``cases`` states that amount as ``operative_amount``;
it decides no match and explains no row.

Rural rows add the Rural Fuel Duty Relief, which the module takes as a
supplied input (not encoded). PolicyEngine's relief rate and the relief-area
flag are fed to both engines, so those rows test the main rate under relief,
not the relief itself.

Each mismatch row carries ``pe_mechanism``. A row is attributed only when the
Axiom value is the day-weighted reference schedule and the PolicyEngine value
is the day-weighted schedule from PolicyEngine's own parameter file:

* ``rpi_indexation_not_enacted``: PolicyEngine's dated rates are the reference
  schedule's to 30 June 2027 and exactly ``ANNOUNCED_RATES`` after it, each above
  the reference schedule's: the RPI rise announced at Budget 2026 (PolicyEngine's
  parameter file calls it "policy, not law") that no enacted instrument provides.

Anything else, including another rate or another day, stays ``unreconciled``. The
reference schedule is the law as read on its ``law_as_at`` date, which the report
repeats in ``reference_schedule``.

Run locally (needs the pinned PolicyEngine-UK, a receipted axiom rules engine
and a canonical rulespec-uk checkout)::

    POLICYENGINE_UK_VERSION=3.23.0 RULESPEC_UK_CHECKOUT=/path/to/rulespec-uk \\
      AXIOM_RULES_ENGINE_BINARY=/path/to/axiom-rules-engine \\
      uv run --no-project --isolated --with-editable . \\
      --with policyengine-uk==3.23.0 python scripts/generate_uk_fuel_duty.py
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
REPORTS = REPO_ROOT / "reports"
DASH_PUBLIC = REPO_ROOT / "dashboard" / "public" / "data"
SCHEDULE = REPO_ROOT / "reference" / "uk-fuel-duty-schedule" / "schedule.yaml"

FISCAL_YEARS = (2025, 2026, 2027, 2028)
LITRES = 1000.0
# The rise announced at Budget 2026 "in line with Retail Prices Index (RPI)
# inflation from 1 July 2027" (OOTLAR para. 2.18; policy, not an enacted
# instrument), as PolicyEngine-UK 3.23.0 dates it: the £0.6059 of OOTLAR Annex A,
# then its own forecasts. The explanation of a row stands for these rates and days
# only, here and in build_uk_fuel_duty_dispositions.py, whose
# POLICYENGINE_PARAMETER names the file. Move them with the pin.
ANNOUNCED_RATES = (
    (date(2027, 7, 1), 0.6059),
    (date(2028, 4, 1), 0.6321),
    (date(2029, 4, 1), 0.6513),
)
POLICYENGINE_UK_VERSION = os.environ.get("POLICYENGINE_UK_VERSION", "3.23.0")

RULESPEC_UK = Path(
    os.environ.get("RULESPEC_UK_CHECKOUT")
    or os.path.expanduser("~/TheAxiomFoundation/rulespec-uk")
)

FD_PROGRAM = "uk/policies/govuk/fuel-duty.yaml"
FD_BASE = "uk:policies/govuk/fuel-duty"
FD_OUTPUT = f"{FD_BASE}#fuel_duty_annual_amount"
FD_CONCEPT = FD_OUTPUT

_PETROL = f"{FD_BASE}#input.petrol_litres"
_DIESEL = f"{FD_BASE}#input.diesel_litres"
_REDUCTION = f"{FD_BASE}#input.temporary_fuel_duty_reduction_per_litre"
_AREA = f"{FD_BASE}#input.in_rural_fuel_duty_relief_area"
_RELIEF = f"{FD_BASE}#input.rural_fuel_duty_relief_per_litre"

_PE_FUEL = "fuel_duty"
_PE_PARAMETER_FILE = Path("parameters/gov/hmrc/fuel_duty/petrol_and_diesel.yaml")

# A penny on 1,000 litres: a one-day error in any 2p or larger step moves a
# fiscal year by about 5p, so the tolerance hides no schedule date.
_TOLERANCE = 0.01
_RELATIVE_TOLERANCE = 0.0

RATE_BASIS = (
    "Both engines are compared on the rates per litre that HMRC publishes, column (D) "
    "of the orders' tables. The operative charge is the standing rate less the percentage "
    "in column (C), as rulespec-uk's uk/regulations/uksi/2022/365/3.yaml has it. On 1,000 "
    "litres at the reduced rate that is £0.01085 less, more than this comparison's "
    "tolerance. Each row in cases states that amount as operative_amount; it decides no "
    "match and explains no row."
)

UK_SCOPE = {"type": "country", "geoid": "UK"}


@dataclass(frozen=True)
class FDCase:
    case_id: str
    fiscal_year: int
    rural: bool
    scenario: str

    @property
    def start(self) -> date:
        return date(self.fiscal_year, 4, 6)

    @property
    def end(self) -> date:
        return date(self.fiscal_year + 1, 4, 5)

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    @property
    def label(self) -> str:
        return f"{self.fiscal_year}-{(self.fiscal_year + 1) % 100:02d}"


def load_schedule() -> dict:
    return yaml.safe_load(SCHEDULE.read_text())


def schedule_period(schedule: dict, on: date) -> dict:
    for period in schedule["periods"]:
        start = date.fromisoformat(period["effective_from"])
        end = date.fromisoformat(period["effective_to"])
        if start <= on <= end:
            return period
    raise ValueError(f"no schedule period covers {on}")


def statutory_rate(schedule: dict, on: date) -> float:
    """The published (column D) main rate in force on ``on``."""

    return float(schedule_period(schedule, on)["reference_rate"])


def operative_rate(schedule: dict, on: date) -> float:
    """The standing rate less the operative (column C) percentage in force on ``on``."""

    percentage = float(schedule_period(schedule, on)["percentage_deduction"])
    return float(schedule["standing_rate"]["rate"]) * (1 - percentage / 100)


def statutory_segments(schedule: dict, case: FDCase) -> list[dict]:
    """The schedule periods inside the fiscal year, clipped to it."""

    segments = []
    for period in schedule["periods"]:
        start = max(date.fromisoformat(period["effective_from"]), case.start)
        end = min(date.fromisoformat(period["effective_to"]), case.end)
        if start > end:
            continue
        segments.append(
            {
                "from": start.isoformat(),
                "to": end.isoformat(),
                "days": (end - start).days + 1,
                "reference_rate": float(period["reference_rate"]),
                "schedule_period": period["id"],
            }
        )
    if sum(s["days"] for s in segments) != case.days:
        raise ValueError(f"schedule does not cover fiscal year {case.label}")
    return segments


def day_weighted(rate_on, case: FDCase) -> float:
    """Mean of ``rate_on(day)`` over every day of the fiscal year."""

    total = 0.0
    day = case.start
    while day <= case.end:
        total += rate_on(day)
        day += timedelta(days=1)
    return total / case.days


def _grid() -> list[FDCase]:
    cases: list[FDCase] = []
    for year in FISCAL_YEARS:
        label = f"{year}-{(year + 1) % 100:02d}"
        cases.append(FDCase(f"fd-fy{label}", year, False, f"fy{label}"))
        cases.append(FDCase(f"fd-fy{label}-rural", year, True, f"fy{label}-rural-relief"))
    return cases


# --------------------------------------------------------------------------
# PolicyEngine-UK
# --------------------------------------------------------------------------


def _check_policyengine_version() -> None:
    from importlib.metadata import version

    installed = version("policyengine-uk")
    if installed != POLICYENGINE_UK_VERSION:
        raise SystemExit(
            f"policyengine-uk {installed} is installed but the suite pins "
            f"{POLICYENGINE_UK_VERSION}; run under the pinned version"
        )


def policyengine_dated_schedule() -> list[tuple[date, float]]:
    """PolicyEngine's dated main rate, read from its own parameter file."""

    import policyengine_uk

    path = Path(policyengine_uk.__file__).parent / _PE_PARAMETER_FILE
    values = yaml.safe_load(path.read_text())["values"]
    schedule = []
    for key, entry in values.items():
        value = entry["value"] if isinstance(entry, dict) else entry
        schedule.append((date.fromisoformat(str(key)), float(value)))
    return sorted(schedule)


def dated_rate(schedule: list[tuple[date, float]], on: date) -> float:
    rate = None
    for start, value in schedule:
        if start <= on:
            rate = value
    if rate is None:
        raise ValueError(f"no PolicyEngine rate on {on}")
    return rate


def dated_segments(schedule: list[tuple[date, float]], case: FDCase) -> list[dict]:
    """PolicyEngine's dated rates inside the fiscal year, as contiguous segments."""

    segments: list[dict] = []
    day = case.start
    while day <= case.end:
        rate = dated_rate(schedule, day)
        if segments and segments[-1]["rate"] == rate:
            segments[-1]["to"] = day.isoformat()
            segments[-1]["days"] += 1
        else:
            segments.append({"from": day.isoformat(), "to": day.isoformat(), "days": 1, "rate": rate})
        day += timedelta(days=1)
    return segments


def announced_rise_segments(schedule: dict, case: FDCase) -> list[dict]:
    """PolicyEngine's segments if it applies the law plus ``ANNOUNCED_RATES``, no more.

    Empty when that explains nothing: no announced rate falls in the fiscal year,
    or one isn't above the reference schedule.
    """

    rise_from = ANNOUNCED_RATES[0][0]
    law = [(date.fromisoformat(p["effective_from"]), float(p["reference_rate"])) for p in schedule["periods"]]
    dated = [(start, rate) for start, rate in law if start < rise_from] + list(ANNOUNCED_RATES)
    days = [case.start + timedelta(days=n) for n in range(case.days)]
    announced = [day for day in days if day >= rise_from]
    if not announced or any(dated_rate(dated, d) <= statutory_rate(schedule, d) for d in announced):
        return []
    return dated_segments(dated, case)


def _policyengine_rows(cases: list[FDCase]) -> dict[str, dict]:
    from policyengine_uk import Simulation

    rows: dict[str, dict] = {}
    for case in cases:
        year = case.fiscal_year
        situation = {
            "people": {"p": {"age": {year: 40}}},
            "benunits": {"bu": {"members": ["p"]}},
            "households": {
                "hh": {
                    "members": ["p"],
                    "petrol_litres": {year: LITRES},
                    "diesel_litres": {year: 0.0},
                    "in_rural_fuel_duty_relief_area": {year: case.rural},
                }
            },
        }
        sim = Simulation(situation=situation)
        fd = sim.tax_benefit_system.parameters
        rows[case.case_id] = {
            "fuel_duty": float(sim.calculate_add(_PE_FUEL, year)[0]),
            "parameter_at_year_start": float(fd(f"{year}-01-01").gov.hmrc.fuel_duty.petrol_and_diesel),
            "parameter_mid_year": float(fd(f"{year}-07-01").gov.hmrc.fuel_duty.petrol_and_diesel),
            "rural_relief": float(fd(f"{year}-01-01").gov.hmrc.fuel_duty.rural_fuel_duty_relief),
        }
    return rows


# --------------------------------------------------------------------------
# Axiom
# --------------------------------------------------------------------------


def _axiom_segment_values(cases: list[FDCase], pe_rows: dict, schedule: dict) -> dict:
    import sys

    sys.path.insert(0, str(REPO_ROOT))
    from axiom_oracles.adapters.axiom.runner import AxiomRulesRunner
    from axiom_oracles.core.case import Case

    standing = float(schedule["standing_rate"]["rate"])
    axiom_cases: list[Case] = []
    keys: list[tuple[str, int]] = []
    for case in cases:
        relief = pe_rows[case.case_id]["rural_relief"] if case.rural else 0.0
        for index, segment in enumerate(statutory_segments(schedule, case)):
            reduction = round(standing - segment["reference_rate"], 10)
            case_id = f"{case.case_id}-seg{index}"
            keys.append((case.case_id, index))
            axiom_cases.append(
                Case(
                    case_id=case_id,
                    period=segment["from"],
                    metadata={
                        "axiom_entity": "Household",
                        "axiom_entity_id": "household",
                        "axiom_inputs": {
                            _PETROL: LITRES,
                            _DIESEL: 0.0,
                            _REDUCTION: reduction,
                            _AREA: case.rural,
                            _RELIEF: relief,
                        },
                    },
                    outputs=(FD_OUTPUT,),
                )
            )

    runner = AxiomRulesRunner(
        program_path=RULESPEC_UK / FD_PROGRAM,
        binary_path=os.environ.get("AXIOM_RULES_ENGINE_BINARY"),
        default_entity="Household",
        default_entity_id="household",
        rulespec_repo_roots=(RULESPEC_UK,),
        mode="explain",
    )
    values: dict[str, float] = {}
    for result in runner.run_cases(axiom_cases, [FD_OUTPUT]):
        if result.errors:
            raise RuntimeError(
                f"axiom rules engine failed for {result.household_id}: {result.errors}"
            )
        values[str(result.household_id)] = float(result.values[FD_OUTPUT])
    by_case: dict[str, list[float]] = {}
    for (case_id, index), axiom_case in zip(keys, axiom_cases):
        by_case.setdefault(case_id, []).append(values[axiom_case.case_id])
    return by_case


# --------------------------------------------------------------------------
# Attribution
# --------------------------------------------------------------------------


def classify_mechanism(
    case: FDCase,
    axiom: float,
    pe: float,
    schedule: dict,
    pe_schedule: list[tuple[date, float]],
    relief: float,
) -> str:
    """Name the PolicyEngine behaviour a mismatching fiscal year reconciles to.

    Attribution needs all of: the Axiom value is the day-weighted reference
    schedule (less any supplied relief) on the grid's litres; the PolicyEngine
    value is the day-weighted schedule from PolicyEngine's own parameter file
    (less the same relief); and that file's dated rates are the reference
    schedule's to 30 June 2027 and ``ANNOUNCED_RATES`` after it, day for day.
    """

    reference = day_weighted(lambda d: statutory_rate(schedule, d), case)
    policyengine = day_weighted(lambda d: dated_rate(pe_schedule, d), case)
    if abs(axiom - (reference - relief) * LITRES) > _TOLERANCE:
        return "unreconciled"
    if abs(pe - (policyengine - relief) * LITRES) > _TOLERANCE:
        return "unreconciled"
    explained = announced_rise_segments(schedule, case)
    if explained and dated_segments(pe_schedule, case) == explained:
        return "rpi_indexation_not_enacted"
    return "unreconciled"


# --------------------------------------------------------------------------
# Report
# --------------------------------------------------------------------------


def _match(left: float, right: float) -> bool:
    return abs(left - right) <= _TOLERANCE


def _counts(values: list[str]) -> list[dict]:
    tally: dict[str, int] = {}
    for value in values:
        tally[value] = tally.get(value, 0) + 1
    return [{"count": n, "value": v} for v, n in sorted(tally.items())]


def build_report(
    cases: list[FDCase],
    pe_rows: dict,
    axiom_segments: dict,
    schedule: dict,
    pe_schedule: list[tuple[date, float]],
) -> dict:
    if not cases:
        raise ValueError("nothing to compare: the grid has no cases")
    report_cases: list[dict] = []
    mismatches: list[dict] = []
    for case in cases:
        pe_row = pe_rows[case.case_id]
        relief = pe_row["rural_relief"] if case.rural else 0.0
        segments = statutory_segments(schedule, case)
        for segment, value in zip(segments, axiom_segments[case.case_id]):
            segment["axiom"] = value
        ax_val = sum(s["axiom"] * s["days"] for s in segments) / case.days
        pe_val = pe_row["fuel_duty"]
        reference_rate = day_weighted(lambda d: statutory_rate(schedule, d), case)
        operative = day_weighted(lambda d: operative_rate(schedule, d), case)
        pe_dated_rate = day_weighted(lambda d: dated_rate(pe_schedule, d), case)
        ok = _match(ax_val, pe_val)
        row = {
            "case_id": case.case_id,
            "concept": FD_CONCEPT,
            "scenario": case.scenario,
            "fiscal_year": case.label,
            "days": case.days,
            "rural": case.rural,
            "litres": LITRES,
            "reference_day_weighted_rate": reference_rate,
            "policyengine_dated_day_weighted_rate": pe_dated_rate,
            "policyengine_dated_segments": dated_segments(pe_schedule, case),
            "policyengine_parameter_at_year_start": pe_row["parameter_at_year_start"],
            "policyengine_parameter_mid_year": pe_row["parameter_mid_year"],
            "rural_relief": relief,
            "axiom_segments": segments,
            "axiom": ax_val,
            "operative_day_weighted_rate": operative,
            "operative_amount": (operative - relief) * LITRES,
            "policyengine": pe_val,
            "axiom_vs_policyengine": {"difference": ax_val - pe_val, "match": ok},
        }
        report_cases.append(row)
        if ok:
            continue
        mechanism = classify_mechanism(case, ax_val, pe_val, schedule, pe_schedule, relief)
        row["pe_mechanism"] = mechanism
        mismatches.append(
            {
                "case_id": case.case_id,
                "concept": FD_CONCEPT,
                "kind": "amount_difference",
                "engines": ["axiom", "policyengine"],
                "left_engine": "axiom",
                "right_engine": "policyengine",
                "left": ax_val,
                "right": pe_val,
                "difference": ax_val - pe_val,
                "fiscal_year": case.label,
                "rural": case.rural,
                "scenario": case.scenario,
                "litres": LITRES,
                "rural_relief": relief,
                "reference_day_weighted_rate": reference_rate,
                "policyengine_dated_day_weighted_rate": pe_dated_rate,
                "axiom_segments": [
                    {k: s[k] for k in ("from", "to", "days", "reference_rate")} for s in segments
                ],
                "policyengine_dated_segments": dated_segments(pe_schedule, case),
                "days": case.days,
                "pe_mechanism": mechanism,
            }
        )
    n = len(report_cases)
    mismatch_count = len(mismatches)
    match_count = n - mismatch_count
    match_rate = round(100.0 * match_count / n, 6)
    return {
        "schema_version": "axiom.comparison_report.v2",
        "suite": "uk-fuel-duty",
        "concept": FD_CONCEPT,
        "population": "case-grid",
        "validation_year": FISCAL_YEARS[0],
        "validation_years": list(FISCAL_YEARS),
        "locales": ["UK"],
        "scope": UK_SCOPE,
        "engines": {"axiom": FD_OUTPUT, "policyengine": _PE_FUEL},
        "tolerance": {"absolute": _TOLERANCE, "relative": _RELATIVE_TOLERANCE},
        "reference_schedule": {
            "path": SCHEDULE.relative_to(REPO_ROOT).as_posix(),
            "law_as_at": schedule["law_as_at"],
            "rate_basis": RATE_BASIS,
            # A schedule that a later instrument has overtaken says so in the report.
            **({"superseded_by": schedule["superseded_by"]} if schedule.get("superseded_by") else {}),
        },
        "case_count": n,
        "summary": {
            "comparison_count": n,
            "match_count": match_count,
            "mismatch_count": mismatch_count,
            "axiom_vs_policyengine_match_rate": match_rate,
            "policyengine_matches": match_count,
            "weighted": {
                "comparison_weight": n,
                "match_weight": match_count,
                "mismatch_weight": mismatch_count,
                "match_rate": match_rate,
            },
            "mismatches_by_concept": _counts([m["concept"] for m in mismatches]),
            "mismatches_by_kind": _counts([m["kind"] for m in mismatches]),
            "mismatches_by_scenario": _counts([m["scenario"] for m in mismatches]),
            "mismatches_by_mechanism": _counts([m["pe_mechanism"] for m in mismatches]),
            "error_count": 0,
            "errors_by_engine": [],
        },
        "mismatches": mismatches,
        "errors": [],
        "cases": report_cases,
        "provenance": {
            "generated": datetime.now(timezone.utc).date().isoformat(),
            "generator": "scripts/generate_uk_fuel_duty.py",
            "axiom_engine": f"axiom rules engine over rulespec-uk {FD_PROGRAM}",
            "policyengine_uk": POLICYENGINE_UK_VERSION,
            "schedule": "reference/uk-fuel-duty-schedule/schedule.yaml",
            "commensurability": (
                "1,000 litres of petrol in each UK fiscal year. PolicyEngine-UK's fuel_duty "
                "for model year Y charges the year's litres at its dated "
                "gov.hmrc.fuel_duty.petrol_and_diesel schedule, day-weighted across the "
                "fiscal year (fiscal_year_blend). The Axiom module is evaluated at each "
                "segment of the reference schedule (the HODA 1979 s.6(1A) standing rate "
                "less the Excise Duties (Surcharges or Rebates) Act 1979 order in force, at "
                "the published rates; reference/uk-fuel-duty-schedule, which the module "
                "doesn't read yet: rulespec-uk#349) and day-weighted the same way. Rural rows supply "
                "PolicyEngine's relief rate and area flag to both engines."
            ),
        },
    }


def main() -> int:
    _check_policyengine_version()
    schedule = load_schedule()
    pe_schedule = policyengine_dated_schedule()
    cases = _grid()
    pe_rows = _policyengine_rows(cases)
    axiom_segments = _axiom_segment_values(cases, pe_rows, schedule)
    report = build_report(cases, pe_rows, axiom_segments, schedule, pe_schedule)

    REPORTS.mkdir(exist_ok=True)
    DASH_PUBLIC.mkdir(parents=True, exist_ok=True)
    basename = "axiom-policyengine-uk-fuel-duty"
    stamp = date.today().isoformat()
    text = json.dumps(report, indent=2) + "\n"
    (REPORTS / f"{basename}-{stamp}.json").write_text(text)
    (DASH_PUBLIC / f"{basename}.json").write_text(text)

    summary = report["summary"]
    print(
        f"uk-fuel-duty: PE match {summary['axiom_vs_policyengine_match_rate']}% "
        f"({summary['match_count']}/{report['case_count']} fiscal years); "
        f"mismatches by mechanism: {summary['mismatches_by_mechanism']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
