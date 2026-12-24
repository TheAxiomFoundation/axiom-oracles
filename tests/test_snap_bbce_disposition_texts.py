"""Recount published SNAP BBCE rows using only the checked-in dashboard data."""

import json
import re
from functools import cache
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "dashboard/public/data"
STATES = ("nc", "ny", "sc")
YEAR_TITLE = "Likely a year read for a month; the state's 200% rule is in the program"
EARNINGS_TITLE = "The comparison did not say who has earnings; the state's 150% rule is in the program"
SC_TITLE = "The state's 130% rule is in the program; PolicyEngine used 200% for some households"
SC_REFERRAL_TITLE = (
    "The comparison never says who gets the referral service; the state's 130% rule is in the program"
)
YEAR_ROWS = {
    "nc-bbce-gross-band-snap_eligible": 8,
    "nc-bbce-net-waiver-snap_eligible": 1,
    "nc-bbce-tail-2026-08-12-eligibility": 4,
    "ny-bbce-gross-band-snap_eligible": 4,
}
NY_ELIGIBLE = "ny-bbce-tail-2026-07-30-eligibility"
NY_BENEFIT = "ny-bbce-tail-2026-07-30-benefit"


@cache
def entries(state):
    path = ROOT / f"dispositions/{state}-snap-ecps.yaml"
    return {e["id"]: e for e in yaml.safe_load(path.read_text())["entries"]}


@cache
def cases(state):
    return {
        case["id"]: case
        for path in (DATA / f"cases/{state}-snap-ecps").glob("chunk-*.json")
        for case in json.loads(path.read_text())
    }


def rows(state, ids):
    # Select by the applied disposition. Selectors may include cases that agree.
    report = DATA / f"axiom-policyengine-{state}-snap-ecps.json"
    for row in json.loads(report.read_text())["mismatches"]:
        entry_id = (row.get("disposition") or {}).get("id")
        if entry_id in ids and entry_id in entries(state):
            case = cases(state)[row["case_id"]]
            assert any(m["c"] == row["concept"] for m in case["m"])
            yield entry_id, case


def inputs(case):
    return {a["n"].split("#input.")[-1]: a["v"] for a in case["i"]}


def income(case):
    outputs = {a["n"].split("#")[-1]: a["v"] for a in case["o"]}
    gross = outputs["snap_total_gross_income"]
    limit = outputs["snap_net_income_limit_100_percent_fpl_48_states_dc"]
    extra = inputs(case)["household_size"] - 1
    return gross, limit, (15650 + 5500 * extra) / 12, (15960 + 5680 * extra) / 12


def assert_zero_benefit(case):
    assert any(
        v["c"].endswith("#snap_benefit") and v["l"] == v["x"] == 0
        for v in case.get("v", [])
    )


@pytest.mark.parametrize(
    "state, count, bounds", [("nc", 13, (0.2, 2.6)), ("ny", 4, (0.4, 1.4))]
)
def test_year_read_for_month(state, count, bounds):
    active = {k for k in YEAR_ROWS if k.startswith(state) and k in entries(state)}
    excess = []
    for key, case in rows(state, active):
        gross, limit, jan, oct_ = income(case)
        assert gross > 2 * limit
        assert 2 * jan < gross < 2 * oct_
        assert_zero_benefit(case)
        excess.append(round(100 * (gross / (2 * limit) - 1), 1))
    assert len(excess) == sum(YEAR_ROWS[k] for k in active)
    if active == {k for k in YEAR_ROWS if k.startswith(state)}:
        assert len(excess) == count
        assert (min(excess), max(excess)) == bounds
        for key in active:
            text = entries(state)[key]["evidence"]["mechanism"]
            assert f" {count} rows of this kind" in text
            assert f"{bounds[0]}% to {bounds[1]}%" in text


def test_ny_earnings_inputs():
    if {NY_ELIGIBLE, NY_BENEFIT}.isdisjoint(entries("ny")):
        return
    data = [inputs(c) for c in cases("ny").values()]
    assert len(data) == 3187
    assert not any(i.get("household_has_earned_income_budgeted_for_snap") for i in data)
    # 37 more households have a negative amount: a loss is not earned income.
    assert sum(i.get("snap_gross_monthly_earned_income", 0) > 0 for i in data) == 2446
    for key in {NY_ELIGIBLE, NY_BENEFIT} & entries("ny").keys():
        text = entries("ny")[key]["evidence"]["mechanism"]
        assert "none of its 3,187 New York households" in text
        assert "2,446 of them have positive monthly earned income" in text


def test_ny_earnings_rows():
    active = {NY_ELIGIBLE, NY_BENEFIT} & entries("ny").keys()
    households = set()
    within = above = 0
    for key, case in rows("ny", active):
        gross, limit, jan, oct_ = income(case)
        if gross <= 1.5 * limit:
            assert gross > 1.3 * limit
            assert inputs(case)["snap_gross_monthly_earned_income"] > 0
            households.add(case["id"])
            within += 1
        else:
            assert key == NY_ELIGIBLE and case["id"] == "ecps-5219"
            assert 1.5 * jan < gross < 1.5 * oct_
            assert_zero_benefit(case)
            above += 1
    if active:
        assert len(households) == 39
        assert within == 39 * len(active)
        assert above == int(NY_ELIGIBLE in active)


def test_sc_thresholds():
    # January 130–200%, above 200% until October, and at or below 130%.
    expected = {
        "sc-bbce-gross-band-snap_eligible": (18, 1, 0),
        "sc-bbce-gross-band-snap_benefit": (17, 0, 0),
    }
    for concept, suffix in (("eligible", "eligibility"), ("benefit", "benefit")):
        expected[f"sc-bbce-net-waiver-snap_{concept}"] = (1, 0, 1)
        expected[f"sc-bbce-tail-2026-07-30-{suffix}"] = (33, 0, 3)
        expected[f"sc-bbce-tail-2026-08-12-{suffix}"] = (1, 0, 2)
        expected[f"sc-bbce-min-2026-08-12-28842-{suffix}"] = (0, 0, 1)
    counts = {k: [0, 0, 0] for k in expected if k in entries("sc")}
    year_reads, within = set(), set()
    for key, case in rows("sc", counts):
        gross, _, jan, oct_ = income(case)
        if gross > 2 * jan:
            assert gross < 2 * oct_
            assert_zero_benefit(case)
            year_reads.add(case["id"])
            counts[key][1] += 1
        elif gross > 1.3 * jan:
            counts[key][0] += 1
        else:
            within.add(case["id"])
            counts[key][2] += 1
    for key, actual in counts.items():
        assert tuple(actual) == expected[key]
    if counts.keys() == expected.keys():
        assert tuple(map(sum, zip(*counts.values()))) == (105, 1, 14)
        for key in counts:
            text = entries("sc")[key]["evidence"]["mechanism"]
            if "28842" in key:
                # Its one household is at or below 130%: the 200% limit is not the cause.
                assert "This household is at 117% of poverty" in text
                assert "200%" not in text
                continue
            assert "120 rows of this kind, 105" in text
            named, others = text.split("The other 14, from 7 households")
            assert "One (ecps-29428) is over 200%" in named
            assert set(re.findall(r"ecps-\d+", named)) == year_reads
            assert set(re.findall(r"ecps-\d+", others)) == within


@pytest.mark.parametrize("state", STATES)
def test_no_missing_rule_claim(state):
    stale = re.compile(r"not in the composed|missing from the composed", re.I)
    assert not [
        key
        for key, entry in entries(state).items()
        if stale.search(" ".join(entry["evidence"]["mechanism"].split()))
    ]


@pytest.mark.parametrize("state", STATES)
def test_bbce_titles(state):
    for key, entry in entries(state).items():
        if not key.startswith(f"{state}-bbce-"):
            continue
        title = SC_TITLE if state == "sc" else YEAR_TITLE
        if key in (NY_ELIGIBLE, NY_BENEFIT):
            title = EARNINGS_TITLE
        if key.startswith("sc-bbce-min-"):
            title = SC_REFERRAL_TITLE
        assert entry.get("display") == {"title": title}, key
