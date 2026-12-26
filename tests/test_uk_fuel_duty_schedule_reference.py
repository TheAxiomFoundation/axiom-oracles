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
# The same by the order's operative percentage, 8.63% off £0.5795: £529.48915 on
# 1,000 litres at the reduced rate.
OPERATIVE_AMOUNTS = {
    "2025-26": 529.48915,
    "2026-27": 529.48915,
    "2027-28": (86 * 529.48915 + 280 * 579.50) / 366,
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
    assert reference["rate_basis"] == generator.RATE_BASIS
    assert "superseded_by" not in reference
    assert "superseded_by" not in schedule


def _report_on(schedule: dict, year: int = 2026) -> dict:
    """The report for one fiscal year in which PolicyEngine applies the schedule."""
    case = _fy(year)
    amounts = [s["reference_rate"] * generator.LITRES for s in generator.statutory_segments(schedule, case)]
    rate = generator.day_weighted(lambda d: generator.statutory_rate(schedule, d), case)
    pe_row = {
        "fuel_duty": rate * generator.LITRES,
        "parameter_at_year_start": rate,
        "parameter_mid_year": rate,
        "rural_relief": 0.05,
    }
    pe_schedule = [(date.fromisoformat(p["effective_from"]), p["reference_rate"]) for p in schedule["periods"]]
    return generator.build_report(
        [case], {case.case_id: pe_row}, {case.case_id: amounts}, schedule, pe_schedule
    )


def test_a_superseded_schedule_says_so_in_the_report(schedule: dict) -> None:
    notice = {"instrument": "SI 2027/1", "supersedes_from": "2027-07-01"}
    assert _report_on({**schedule, "superseded_by": notice})["reference_schedule"]["superseded_by"] == notice


def test_a_current_schedule_has_no_superseded_by_in_the_report(schedule: dict) -> None:
    assert "superseded_by" not in _report_on(schedule)["reference_schedule"]


def test_a_new_report_compares_the_published_rate_and_states_the_operative_amount(schedule: dict) -> None:
    report = _report_on(schedule)
    (row,) = report["cases"]
    assert row["operative_amount"] == pytest.approx(OPERATIVE_AMOUNTS["2026-27"], abs=1e-6)
    assert row["axiom"] == pytest.approx(EXPECTED_AMOUNTS["2026-27"], abs=1e-6)
    assert row["axiom_vs_policyengine"]["match"]
    assert report["mismatches"] == []


# PolicyEngine's amount for 2027-28 worked by hand from its announced rates: 86 days
# at £0.5295, 275 at £0.6059 and 5 at £0.6321.
ANNOUNCED_2027 = (86 * 529.50 + 275 * 605.90 + 5 * 632.10) / 366


def _inputs_2027(schedule: dict) -> tuple:
    """What the two engines give for the ordinary and the rural case of 2027-28."""
    cases = [c for c in generator._grid() if c.fiscal_year == 2027]
    assert [c.case_id for c in cases] == ["fd-fy2027-28", "fd-fy2027-28-rural"]
    pe_rows = {
        c.case_id: {
            "fuel_duty": ANNOUNCED_2027 - (50.0 if c.rural else 0.0),
            "parameter_at_year_start": 0.5295,
            "parameter_mid_year": 0.6059,
            "rural_relief": 0.05,
        }
        for c in cases
    }
    axiom = {"fd-fy2027-28": [529.50, 579.50], "fd-fy2027-28-rural": [479.50, 529.50]}
    return cases, pe_rows, axiom, schedule, _pe_schedule_with_forecast()


def test_a_new_report_records_the_ordinary_and_the_rural_mismatch(schedule: dict) -> None:
    report = generator.build_report(*_inputs_2027(schedule))
    difference = EXPECTED_AMOUNTS["2027-28"] - ANNOUNCED_2027
    assert [(r["case_id"], r["rural"]) for r in report["cases"]] == [
        ("fd-fy2027-28", False),
        ("fd-fy2027-28-rural", True),
    ]
    assert len(report["mismatches"]) == 2
    for row, mismatch, off in zip(report["cases"], report["mismatches"], (0.0, 50.0), strict=True):
        assert row["operative_amount"] == pytest.approx(OPERATIVE_AMOUNTS["2027-28"] - off, abs=1e-6)
        assert row["axiom"] == pytest.approx(EXPECTED_AMOUNTS["2027-28"] - off, abs=1e-6)
        assert row["policyengine"] == pytest.approx(ANNOUNCED_2027 - off, abs=1e-6)
        assert row["rural_relief"] == off / 1000
        assert row["axiom_vs_policyengine"]["match"] is False
        assert row["axiom_vs_policyengine"]["difference"] == pytest.approx(difference, abs=1e-6)
        assert row["pe_mechanism"] == "rpi_indexation_not_enacted"
        _assert_the_mismatch_is_the_case(mismatch, row)
    summary = report["summary"]
    assert (summary["comparison_count"], summary["match_count"], summary["mismatch_count"]) == (2, 0, 2)
    assert summary["policyengine_matches"] == 0
    assert summary["axiom_vs_policyengine_match_rate"] == 0.0
    assert summary["weighted"] == {
        "comparison_weight": 2,
        "match_weight": 0,
        "mismatch_weight": 2,
        "match_rate": 0.0,
    }
    assert summary["mismatches_by_mechanism"] == [{"count": 2, "value": "rpi_indexation_not_enacted"}]
    assert summary["mismatches_by_scenario"] == [
        {"count": 1, "value": "fy2027-28"},
        {"count": 1, "value": "fy2027-28-rural-relief"},
    ]


def test_the_generator_counts_cases(schedule: dict, monkeypatch, tmp_path, capsys) -> None:
    cases, pe_rows, axiom, _, pe_schedule = _inputs_2027(schedule)
    monkeypatch.setattr(generator, "_check_policyengine_version", lambda: None)
    monkeypatch.setattr(generator, "policyengine_dated_schedule", lambda: pe_schedule)
    monkeypatch.setattr(generator, "_grid", lambda: cases)
    monkeypatch.setattr(generator, "_policyengine_rows", lambda _: pe_rows)
    monkeypatch.setattr(generator, "_axiom_segment_values", lambda *_: axiom)
    monkeypatch.setattr(generator, "REPORTS", tmp_path / "reports")
    monkeypatch.setattr(generator, "DASH_PUBLIC", tmp_path / "data")
    assert generator.main() == 0
    assert "(0/2 cases)" in capsys.readouterr().out


def test_a_comparison_of_nothing_is_refused(schedule: dict) -> None:
    with pytest.raises(ValueError, match="no cases"):
        generator.build_report([], {}, {}, schedule, [])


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


def test_the_generator_defaults_to_the_pinned_release(monkeypatch) -> None:
    config = yaml.safe_load((REPO_ROOT / "comparisons" / "uk-fuel-duty.yaml").read_text())
    monkeypatch.delenv("POLICYENGINE_UK_VERSION", raising=False)
    assert (
        _load("generate_uk_fuel_duty").POLICYENGINE_UK_VERSION
        == config["runner"]["parameters"]["policyengine_uk_version"]
    )


def test_the_report_has_each_case_of_the_grid_once(report: dict) -> None:
    grid = generator._grid()
    assert sorted((r["case_id"], r["fiscal_year"], r["rural"]) for r in report["cases"]) == sorted(
        (c.case_id, c.label, c.rural) for c in grid
    )
    # The announced rise falls in 2027-28 and later, so those rows differ and no other.
    assert sorted(m["case_id"] for m in report["mismatches"]) == sorted(
        c.case_id for c in grid if c.end >= date(2027, 7, 1)
    )


def _assert_the_mismatch_is_the_case(mismatch: dict, row: dict) -> None:
    """The mismatch record states what its row in ``cases`` states."""
    compared = row["axiom_vs_policyengine"]
    same = ("case_id", "concept", "scenario", "fiscal_year", "days", "rural", "litres", "rural_relief")
    assert {k: mismatch[k] for k in same} == {k: row[k] for k in same}
    assert (mismatch["left"], mismatch["right"]) == (row["axiom"], row["policyengine"])
    assert mismatch["difference"] == compared["difference"] == row["axiom"] - row["policyengine"]
    assert mismatch["pe_mechanism"] == row["pe_mechanism"]
    assert mismatch["policyengine_dated_segments"] == row["policyengine_dated_segments"]
    assert mismatch["axiom_segments"] == [
        {k: s[k] for k in ("from", "to", "days", "reference_rate")} for s in row["axiom_segments"]
    ]


def test_each_mismatching_case_is_its_mismatch_record(report: dict) -> None:
    differing = [r for r in report["cases"] if not r["axiom_vs_policyengine"]["match"]]
    mismatches = {m["case_id"]: m for m in report["mismatches"]}
    assert len(mismatches) == len(report["mismatches"])
    assert sorted(mismatches) == sorted(r["case_id"] for r in differing)
    for row in differing:
        _assert_the_mismatch_is_the_case(mismatches[row["case_id"]], row)


def test_axiom_amounts_are_the_ones_worked_by_hand(report: dict) -> None:
    for row in report["cases"]:
        relief = 50.0 if row["rural"] else 0.0
        assert row["axiom"] == pytest.approx(
            EXPECTED_AMOUNTS[row["fiscal_year"]] - relief, abs=1e-6
        ), row["case_id"]
        assert row["operative_amount"] == pytest.approx(
            OPERATIVE_AMOUNTS[row["fiscal_year"]] - relief, abs=1e-6
        ), row["case_id"]


def test_the_operative_amount_decides_no_match(report: dict) -> None:
    for row in report["cases"]:
        compared = row["axiom_vs_policyengine"]
        assert compared["difference"] == row["axiom"] - row["policyengine"]
        assert compared["match"] == (abs(compared["difference"]) <= report["tolerance"]["absolute"])
    # The gap is above the tolerance, so on the operative charge these would differ.
    reduced = [r for r in report["cases"] if r["fiscal_year"] in ("2025-26", "2026-27")]
    for row in reduced:
        assert row["axiom_vs_policyengine"]["match"]
        assert abs(row["operative_amount"] - row["policyengine"]) > report["tolerance"]["absolute"]
    # An explanation stands for the compared amounts only.
    assert not any("operative_amount" in m for m in report["mismatches"])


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


def _classify_reconciled(schedule: dict, year: int, pe_schedule: list, pe_error: float = 0.0) -> str:
    """The mechanism when each side is its own schedule, but for ``pe_error``."""
    case = _fy(year)
    reference = generator.day_weighted(lambda d: generator.statutory_rate(schedule, d), case)
    pe_rate = generator.day_weighted(lambda d: generator.dated_rate(pe_schedule, d), case)
    return generator.classify_mechanism(
        case,
        reference * generator.LITRES,
        pe_rate * generator.LITRES + pe_error,
        schedule,
        pe_schedule,
        0.0,
    )


@pytest.mark.parametrize(
    "pe_schedule",
    [
        [(date(2022, 3, 23), 0.5295), (date(2027, 7, 1), 0.70)],
        [(date(2022, 3, 23), 0.5295), (date(2027, 7, 1), 0.6059), (date(2028, 4, 1), 0.70)],
        [(date(2022, 3, 23), 0.5295), (date(2027, 6, 30), 0.6059), (date(2028, 4, 1), 0.6321)],
        [(date(2022, 3, 23), 0.5295), (date(2027, 7, 2), 0.6059), (date(2028, 4, 1), 0.6321)],
        [
            (date(2022, 3, 23), 0.5295),
            (date(2027, 7, 1), 0.5795),
            (date(2027, 8, 1), 0.6059),
            (date(2028, 4, 1), 0.6321),
        ],
        [(date(2022, 3, 23), 0.5295), (date(2027, 7, 1), 0.5595)],
    ],
    ids=["70p", "70p-from-april-2028", "a-day-early", "a-day-late", "a-month-late", "lower"],
)
def test_only_the_announced_rates_on_their_days_are_attributed(schedule: dict, pe_schedule: list) -> None:
    assert _classify_reconciled(schedule, 2027, pe_schedule) == "unreconciled"


def test_a_year_without_an_announced_rate_is_not_attributed(schedule: dict) -> None:
    assert _classify_reconciled(schedule, 2026, _pe_schedule_with_forecast()) == "unreconciled"


def _with_enacted_rate(schedule: dict, rate: float) -> dict:
    *before, last = schedule["periods"]
    assert last["effective_from"] == "2027-07-01"
    return {**schedule, "periods": [*before, {**last, "reference_rate": rate}]}


@pytest.mark.parametrize("rate", [0.6059, 0.62])
def test_a_rise_that_is_law_is_not_attributed(schedule: dict, rate: float) -> None:
    enacted = _with_enacted_rate(schedule, rate)
    assert _classify_reconciled(enacted, 2027, _pe_schedule_with_forecast()) == "unreconciled"


@pytest.mark.parametrize("error", [0.5, -3.0])
def test_an_amount_that_policyengines_file_does_not_give_is_not_attributed(
    schedule: dict, error: float
) -> None:
    pe_schedule = _pe_schedule_with_forecast()
    assert _classify_reconciled(schedule, 2027, pe_schedule, pe_error=error) == "unreconciled"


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


def _build_with(builder, monkeypatch, tmp_path, report: dict) -> dict:
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report))
    monkeypatch.setattr(builder, "REPORT", path)
    return builder.build()


def _case_700(case: dict, mismatch: dict) -> None:
    # The review's example: £700 in the case, £588.31 left in the mismatch.
    case["policyengine"] = 700.0
    case["axiom_vs_policyengine"]["difference"] = case["axiom"] - 700.0


def _case_axiom(case: dict, mismatch: dict) -> None:
    case["axiom"] += 1.0


def _case_difference(case: dict, mismatch: dict) -> None:
    case["axiom_vs_policyengine"]["difference"] *= -1


def _mismatch_difference(case: dict, mismatch: dict) -> None:
    mismatch["difference"] *= -1


def _both_differences(case: dict, mismatch: dict) -> None:
    case["axiom_vs_policyengine"]["difference"] *= -1
    mismatch["difference"] *= -1


def _case_mechanism(case: dict, mismatch: dict) -> None:
    case["pe_mechanism"] = "unreconciled"


def _case_relief(case: dict, mismatch: dict) -> None:
    case["rural_relief"] += 0.01


def _case_axiom_segments(case: dict, mismatch: dict) -> None:
    case["axiom_segments"][0]["days"] -= 1


def _case_policyengine_segments(case: dict, mismatch: dict) -> None:
    case["policyengine_dated_segments"][1]["rate"] = 0.70


@pytest.mark.parametrize("case_id", ["fd-fy2027-28", "fd-fy2027-28-rural"])
@pytest.mark.parametrize(
    ("change", "names"),
    [
        (_case_700, "PolicyEngine amount"),
        (_case_axiom, "Axiom amount"),
        (_case_difference, "difference"),
        (_mismatch_difference, "difference"),
        (_both_differences, "difference"),
        (_case_mechanism, "mechanism"),
        (_case_relief, "rural relief"),
        (_case_axiom_segments, "Axiom segments"),
        (_case_policyengine_segments, "PolicyEngine segments"),
    ],
)
def test_builder_refuses_a_mismatch_that_is_not_its_case(
    tmp_path, monkeypatch, report: dict, case_id: str, change, names: str
) -> None:
    builder = _load("build_uk_fuel_duty_dispositions")
    changed = json.loads(json.dumps(report))
    (case,) = [c for c in changed["cases"] if c["case_id"] == case_id]
    (mismatch,) = [m for m in changed["mismatches"] if m["case_id"] == case_id]
    change(case, mismatch)
    with pytest.raises(SystemExit, match=f"^{case_id}: the mismatch and its case differ in .*{names}"):
        _build_with(builder, monkeypatch, tmp_path, changed)


@pytest.mark.parametrize("copies", [0, 2])
def test_builder_refuses_a_mismatch_without_exactly_one_case(
    tmp_path, monkeypatch, report: dict, copies: int
) -> None:
    builder = _load("build_uk_fuel_duty_dispositions")
    changed = json.loads(json.dumps(report))
    (case,) = [c for c in changed["cases"] if c["case_id"] == "fd-fy2027-28"]
    changed["cases"] = [c for c in changed["cases"] if c is not case] + [case] * copies
    with pytest.raises(SystemExit, match=f"^fd-fy2027-28: {copies} rows in cases"):
        _build_with(builder, monkeypatch, tmp_path, changed)


def _row_2027(report: dict) -> dict:
    (row,) = [m for m in report["mismatches"] if m["case_id"] == "fd-fy2027-28"]
    return json.loads(json.dumps(row))


def _pe_segments(row: dict, *segments: tuple[str, str, int, float]) -> None:
    """Give the row these PolicyEngine segments and the amount that they make."""
    row["policyengine_dated_segments"] = [
        {"from": start, "to": end, "days": days, "rate": rate} for start, end, days, rate in segments
    ]
    if segments:
        row["right"] = sum(s[2] * s[3] for s in segments) / 366 * row["litres"]


APRIL, JULY, STEP = (
    ("2027-04-06", "2027-06-30", 86, 0.5295),
    ("2027-07-01", "2028-03-31", 275, 0.6059),
    ("2028-04-01", "2028-04-05", 5, 0.6321),
)


def test_builder_takes_the_row_as_the_report_has_it(report: dict, schedule: dict) -> None:
    builder = _load("build_uk_fuel_duty_dispositions")
    row = _row_2027(report)
    builder._check_row(row, schedule)
    # The rows below are built the same way, so only their change is refused.
    _pe_segments(row, APRIL, JULY, STEP)
    builder._check_row(row, schedule)


@pytest.mark.parametrize(
    "segments",
    [
        (APRIL, ("2027-07-01", "2028-04-05", 280, 0.70)),
        (("2027-04-06", "2028-03-31", 361, 0.6059), STEP),
        (("2027-04-06", "2027-04-01", 86, 0.5295), JULY, STEP),
        (JULY, APRIL, STEP),
        (APRIL, ("2027-07-02", "2028-03-31", 275, 0.6059), STEP),
        (APRIL, ("2027-07-01", "2028-03-31", 274, 0.6059), STEP),
        (APRIL, JULY),
        (),
    ],
    ids=["70p", "rise-in-april", "ends-before-it-starts", "order", "gap", "days", "short-year", "empty"],
)
def test_builder_refuses_other_policyengine_segments(report: dict, schedule: dict, segments: tuple) -> None:
    builder = _load("build_uk_fuel_duty_dispositions")
    row = _row_2027(report)
    _pe_segments(row, *segments)
    has = "2027-0.*;" if segments else "no segments;"
    said = f"^fd-fy2027-28: PolicyEngine has {has} the announced rise explains 2027-04-06 to"
    with pytest.raises(SystemExit, match=said):
        builder._check_row(row, schedule)


@pytest.mark.parametrize("change", ["empty", "one-rate-all-year", "days"])
def test_builder_refuses_other_axiom_segments(report: dict, schedule: dict, change: str) -> None:
    builder = _load("build_uk_fuel_duty_dispositions")
    row = _row_2027(report)
    first = row["axiom_segments"][0]
    if change == "empty":
        row["axiom_segments"] = []
    elif change == "one-rate-all-year":
        row["axiom_segments"] = [{**first, "to": "2028-04-05", "days": 366}]
        row["left"] = first["reference_rate"] * row["litres"]
    else:
        first["days"] = 85
    with pytest.raises(SystemExit, match="^fd-fy2027-28: Axiom has .*; the reference schedule has 2027-04-06 to"):
        builder._check_row(row, schedule)


def test_builder_refuses_a_policyengine_amount_that_its_rates_do_not_give(
    report: dict, schedule: dict
) -> None:
    builder = _load("build_uk_fuel_duty_dispositions")
    row = _row_2027(report)
    row["right"] += 1.0
    with pytest.raises(SystemExit, match="PolicyEngine .* does not reconcile"):
        builder._check_row(row, schedule)


def test_builder_refuses_a_rise_that_is_law(report: dict, schedule: dict) -> None:
    builder = _load("build_uk_fuel_duty_dispositions")
    row = _row_2027(report)
    enacted = _with_enacted_rate(schedule, 0.62)
    row["axiom_segments"][-1]["reference_rate"] = 0.62
    row["left"] = (86 * 0.5295 + 280 * 0.62) / 366 * row["litres"]
    with pytest.raises(SystemExit, match="the announced rise explains no segments"):
        builder._check_row(row, enacted)


@pytest.mark.parametrize("change", [{"case_id": "fd-fy2030-31"}, {"fiscal_year": "2028-29"}])
def test_builder_refuses_a_row_that_is_not_in_the_grid(report: dict, schedule: dict, change: dict) -> None:
    builder = _load("build_uk_fuel_duty_dispositions")
    with pytest.raises(SystemExit, match="not a case of the grid"):
        builder._check_row({**_row_2027(report), **change}, schedule)


@pytest.mark.parametrize("case_id", ["fd-fy2027-28", "fd-fy2027-28-rural"])
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("days", 365),
        ("rural", None),
        ("concept", "us:other"),
        ("scenario", "fy2028-29"),
        ("litres", 2000.0),
    ],
)
def test_builder_refuses_a_row_that_is_not_the_grids_case(
    report: dict, schedule: dict, case_id: str, field: str, value
) -> None:
    builder = _load("build_uk_fuel_duty_dispositions")
    (row,) = [json.loads(json.dumps(m)) for m in report["mismatches"] if m["case_id"] == case_id]
    builder._check_row(row, schedule)
    row[field] = not row["rural"] if field == "rural" else value
    if field == "litres":
        # The amounts still reconcile, so only the litres are wrong.
        row["left"], row["right"] = 2 * row["left"], 2 * row["right"]
    with pytest.raises(SystemExit, match=f"^{case_id}: {field} is .*; the grid has "):
        builder._check_row(row, schedule)


@pytest.mark.parametrize(("case_id", "relief"), [("fd-fy2027-28", 0.05), ("fd-fy2027-28-rural", 0.0)])
def test_builder_refuses_a_relief_that_does_not_fit_the_rural_flag(
    report: dict, schedule: dict, case_id: str, relief: float
) -> None:
    builder = _load("build_uk_fuel_duty_dispositions")
    (row,) = [json.loads(json.dumps(m)) for m in report["mismatches"] if m["case_id"] == case_id]
    # The amounts still reconcile, so only the relief is wrong.
    off = (relief - row["rural_relief"]) * row["litres"]
    row.update(rural_relief=relief, left=row["left"] - off, right=row["right"] - off)
    with pytest.raises(SystemExit, match=f"^{case_id}: rural_relief is .*; the grid has rural "):
        builder._check_row(row, schedule)


def test_the_explanation_names_the_day_the_law_was_read(schedule: dict) -> None:
    builder = _load("build_uk_fuel_duty_dispositions")
    text = builder._mechanism_text("2027-28", {**schedule, "law_as_at": "2027-02-01"})
    assert "the law as at 1 February 2027" in text
    assert "to £0.6059 a litre" in text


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
