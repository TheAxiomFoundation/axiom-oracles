"""uk-fuel-duty: the primary-source schedule and the committed report built on it.

The schedule's load-bearing identities are reviewed constants here (the
dk-satser pattern): a legitimate refresh updates them in the same diff.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
SCHEDULE = REPO_ROOT / "reference" / "uk-fuel-duty-schedule" / "schedule.yaml"
REPORT = REPO_ROOT / "dashboard" / "public" / "data" / "axiom-policyengine-uk-fuel-duty.json"
DISPOSITIONS = REPO_ROOT / "dispositions" / "uk-fuel-duty.yaml"

STANDING_RATE = 0.5795
EXPECTED_PERIODS = [
    ("2025-01-01", "2025-03-22", 8.63, 0.5295),
    ("2025-03-23", "2026-03-22", 8.63, 0.5295),
    ("2026-03-23", "2026-12-31", 8.63, 0.5295),
    ("2027-01-01", "2027-06-30", 8.63, 0.5295),
    ("2027-07-01", "2029-04-05", 0, 0.5795),
]
# Worked by hand from the law, pounds on 1,000 litres. 2027-28 is 86 days (6
# April to 30 June 2027) at £0.5295 and 280 days at £0.5795.
EXPECTED_AMOUNTS = {
    "2025-26": 529.50,
    "2026-27": 529.50,
    "2027-28": (86 * 529.50 + 280 * 579.50) / 366,
    "2028-29": 579.50,
}
# The first PolicyEngine-UK release on PyPI with SI 2026/1299's extension.
FIRST_RELEASE_WITH_THE_EXTENSION = (2, 170, 2)


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


generator = _load("generate_uk_fuel_duty")


@pytest.fixture(scope="module")
def schedule() -> dict:
    return yaml.safe_load(SCHEDULE.read_text())


@pytest.fixture(scope="module")
def report() -> dict:
    return json.loads(REPORT.read_text())


def test_schedule_matches_the_reviewed_constants(schedule: dict) -> None:
    assert schedule["standing_rate"]["rate"] == STANDING_RATE
    got = [
        (
            p["effective_from"],
            p["effective_to"],
            p["percentage_deduction"],
            p["reference_rate"],
        )
        for p in schedule["periods"]
    ]
    assert got == EXPECTED_PERIODS


def test_report_states_the_law_date_of_its_schedule(report: dict, schedule: dict) -> None:
    reference = report["reference_schedule"]
    assert REPO_ROOT / reference["path"] == SCHEDULE
    assert reference["law_as_at"] == schedule["law_as_at"] == "2026-12-25"
    assert "superseded_by" not in reference
    assert "superseded_by" not in schedule


def test_the_pin_holds_the_order_the_schedule_applies(schedule: dict) -> None:
    # The schedule applies SI 2026/1299, so a pin that predates PolicyEngine's
    # copy of it would show differences that are not about current law.
    assert any(
        i["instrument"].startswith("SI 2026/1299 art. 2")
        for p in schedule["periods"]
        for i in p["instruments"]
    )
    config = yaml.safe_load((REPO_ROOT / "comparisons" / "uk-fuel-duty.yaml").read_text())
    pin = config["runner"]["parameters"]["policyengine_uk_version"]
    assert tuple(int(x) for x in pin.split(".")) >= FIRST_RELEASE_WITH_THE_EXTENSION


def test_the_report_ran_the_pinned_release(report: dict) -> None:
    config = yaml.safe_load((REPO_ROOT / "comparisons" / "uk-fuel-duty.yaml").read_text())
    pin = config["runner"]["parameters"]["policyengine_uk_version"]
    assert report["provenance"]["oracle"]["policyengine_uk"] == pin


def test_axiom_amounts_are_the_ones_worked_by_hand(report: dict) -> None:
    assert {row["fiscal_year"] for row in report["cases"]} == set(EXPECTED_AMOUNTS)
    for row in report["cases"]:
        relief = 50.0 if row["rural"] else 0.0
        assert row["axiom"] == pytest.approx(
            EXPECTED_AMOUNTS[row["fiscal_year"]] - relief, abs=1e-6
        ), row["case_id"]


def test_schedule_is_contiguous_and_covers_every_compared_fiscal_year(schedule: dict) -> None:
    periods = schedule["periods"]
    assert periods[0]["effective_from"] <= f"{generator.FISCAL_YEARS[0]}-04-06"
    assert periods[-1]["effective_to"] >= f"{generator.FISCAL_YEARS[-1] + 1}-04-05"
    for before, after in zip(periods, periods[1:]):
        end = date.fromisoformat(before["effective_to"])
        assert date.fromisoformat(after["effective_from"]) == end + timedelta(days=1)


def test_reference_rates_are_the_orders_column_d_arithmetic(schedule: dict) -> None:
    for period in schedule["periods"]:
        pct = float(period["percentage_deduction"])
        operative = STANDING_RATE * (1 - pct / 100)
        # Column (D) is the operative rate rounded to the hundredth of a penny.
        assert round(operative, 4) == pytest.approx(period["reference_rate"], abs=1e-12)
        assert abs(operative - period["reference_rate"]) < 0.00005
        # Reductions only: no period charges above the standing rate.
        assert period["reference_rate"] <= STANDING_RATE


def test_segments_partition_each_fiscal_year(schedule: dict) -> None:
    for case in generator._grid():
        segments = generator.statutory_segments(schedule, case)
        assert segments[0]["from"] == case.start.isoformat()
        assert segments[-1]["to"] == case.end.isoformat()
        assert sum(s["days"] for s in segments) == case.days
        for before, after in zip(segments, segments[1:]):
            assert date.fromisoformat(after["from"]) == date.fromisoformat(before["to"]) + timedelta(days=1)


def test_every_axiom_row_is_the_day_weighted_schedule_less_supplied_relief(
    report: dict, schedule: dict
) -> None:
    cases = {c.case_id: c for c in generator._grid()}
    assert report["case_count"] == len(report["cases"]) == len(cases)
    for row in report["cases"]:
        case = cases[row["case_id"]]
        reference = generator.day_weighted(lambda d: generator.statutory_rate(schedule, d), case)
        expected = (reference - row["rural_relief"]) * row["litres"]
        assert row["axiom"] == pytest.approx(expected, abs=1e-6), row["case_id"]
        # Each Axiom segment is the engine's full-year amount at that segment's rate.
        for segment in row["axiom_segments"]:
            assert segment["axiom"] == pytest.approx(
                (segment["reference_rate"] - row["rural_relief"]) * row["litres"], abs=1e-6
            )


def test_every_mismatch_is_explained_and_none_precedes_july_2027(report: dict) -> None:
    assert {m["pe_mechanism"] for m in report["mismatches"]} <= {"rpi_indexation_not_enacted"}
    # No day of 2025-26 or 2026-27 has an announced rate, so both must match.
    assert not {"2025-26", "2026-27"} & {m["fiscal_year"] for m in report["mismatches"]}
    for m in report["mismatches"]:
        for segment in m["policyengine_dated_segments"]:
            if segment["to"] < "2027-07-01":
                assert any(
                    s["from"] <= segment["from"] and segment["to"] <= s["to"]
                    and s["reference_rate"] == segment["rate"]
                    for s in m["axiom_segments"]
                ), (m["case_id"], segment)
    dispositioned = report["summary"]["dispositioned"]
    assert dispositioned["unexplained_count"] == 0
    assert dispositioned["expired_entries"] == []
    assert dispositioned["orphaned_entries"] == []


def test_dispositions_file_is_the_builder_output() -> None:
    builder = _load("build_uk_fuel_duty_dispositions")
    rebuilt = builder.HEADER + yaml.safe_dump(
        builder.build(), sort_keys=False, width=100, allow_unicode=True
    )
    assert DISPOSITIONS.read_text() == rebuilt


# --- Attribution must require both sides to reconcile. ---

def _fy(year: int):
    return generator.FDCase(f"t-{year}", year, False, "t")


def _pe_schedule_with_forecast() -> list[tuple[date, float]]:
    return [
        (date(2022, 3, 23), 0.5295),
        (date(2027, 7, 1), 0.6059),
        (date(2028, 4, 1), 0.6321),
        (date(2029, 4, 1), 0.6513),
    ]


@pytest.mark.parametrize("year", [2027, 2028])
def test_forecast_only_difference_is_attributed(schedule: dict, year: int) -> None:
    case = _fy(year)
    pe_schedule = _pe_schedule_with_forecast()
    reference = generator.day_weighted(lambda d: generator.statutory_rate(schedule, d), case)
    pe_rate = generator.day_weighted(lambda d: generator.dated_rate(pe_schedule, d), case)
    axiom = reference * generator.LITRES
    pe = pe_rate * generator.LITRES
    assert abs(axiom - pe) > generator._TOLERANCE
    assert (
        generator.classify_mechanism(case, axiom, pe, schedule, pe_schedule, 0.0)
        == "rpi_indexation_not_enacted"
    )


@pytest.mark.parametrize("error", [0.5, -3.0, 100.0])
def test_an_axiom_error_is_never_attributed_to_policyengine(schedule: dict, error: float) -> None:
    case = _fy(2027)
    pe_schedule = _pe_schedule_with_forecast()
    pe_rate = generator.day_weighted(lambda d: generator.dated_rate(pe_schedule, d), case)
    reference = generator.day_weighted(lambda d: generator.statutory_rate(schedule, d), case)
    wrong_axiom = reference * generator.LITRES + error
    assert (
        generator.classify_mechanism(
            case, wrong_axiom, pe_rate * generator.LITRES, schedule, pe_schedule, 0.0
        )
        == "unreconciled"
    )


@pytest.mark.parametrize("year", [2026, 2027])
@pytest.mark.parametrize(
    "pe_schedule",
    [
        # Calendar-year averages, PolicyEngine-UK's style before 2.109.5.
        [(date(2026, 1, 1), 0.5345), (date(2027, 1, 1), 0.5925)],
        # The steps that SI 2026/1299 removed, as PolicyEngine-UK 2.109.5 had them.
        [
            (date(2022, 3, 23), 0.5295),
            (date(2027, 1, 1), 0.5595),
            (date(2027, 3, 1), 0.5795),
            (date(2027, 4, 1), 0.5975),
            (date(2028, 4, 1), 0.6154),
        ],
    ],
    ids=["calendar-averages", "before-si-2026-1299"],
)
def test_a_schedule_difference_before_july_2027_is_not_attributed(
    schedule: dict, pe_schedule: list, year: int
) -> None:
    case = _fy(year)
    reference = generator.day_weighted(lambda d: generator.statutory_rate(schedule, d), case)
    pe_rate = generator.day_weighted(lambda d: generator.dated_rate(pe_schedule, d), case)
    assert (
        generator.classify_mechanism(
            case, reference * generator.LITRES, pe_rate * generator.LITRES, schedule, pe_schedule, 0.0
        )
        == "unreconciled"
    )


def test_builder_refuses_a_corrupted_row(tmp_path, monkeypatch, report: dict) -> None:
    if not report["mismatches"]:
        pytest.skip("no mismatch at the pin to corrupt")
    builder = _load("build_uk_fuel_duty_dispositions")
    corrupted_report = json.loads(json.dumps(report))
    victim = corrupted_report["mismatches"][-1]
    victim["left"] = float(victim["left"]) + 1.0
    corrupted = tmp_path / "report.json"
    corrupted.write_text(json.dumps(corrupted_report))
    monkeypatch.setattr(builder, "REPORT", corrupted)
    with pytest.raises(SystemExit, match=victim["case_id"]):
        builder.build()


@pytest.mark.parametrize("sha", ["main", "3.23.0", "268bf066", None])
def test_sources_cite_rulespec_uk_only_at_a_full_commit(sha) -> None:
    builder = _load("build_uk_fuel_duty_dispositions")
    report = {"provenance": {"rulespecs": [{"repo": "TheAxiomFoundation/rulespec-uk", "sha": sha}]}}
    with pytest.raises(SystemExit, match="40-hex"):
        builder.sources(report)


def test_sources_cite_the_commit_the_report_ran_against(report: dict) -> None:
    builder = _load("build_uk_fuel_duty_dispositions")
    (sha,) = {
        r["sha"] for r in report["provenance"]["rulespecs"] if r["repo"] == "TheAxiomFoundation/rulespec-uk"
    }
    rulespec_links = [s for s in builder.sources(report) if "rulespec-uk/blob/" in s]
    assert rulespec_links and all(f"/blob/{sha}/uk/" in s for s in rulespec_links)
