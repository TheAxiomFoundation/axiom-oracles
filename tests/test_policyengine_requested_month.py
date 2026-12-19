import pytest

from axiom_oracles.adapters.policyengine import PolicyEngineRunner
from axiom_oracles.core.case import Case, Concepts, Entity


def test_policyengine_runner_uses_requested_month_across_october_snap_cola() -> None:
    pytest.importorskip("policyengine")
    pytest.importorskip("policyengine_us")

    runner = PolicyEngineRunner(batch_size=1)
    expected = {
        "2026-01": {
            "snap_min_allotment": 23.84000015258789,
            "snap_max_allotment": 298.0,
        },
        "2026-10": {
            "snap_min_allotment": 24.3743953704834,
            "snap_max_allotment": 304.6799621582031,
        },
    }
    actual = {}

    for period, period_expected in expected.items():
        case = Case(
            case_id=f"snap-cola-{period}",
            period=period,
            facts={Concepts.STATE_CODE: "MA"},
            entities=(
                Entity(
                    entity_id="head",
                    kind="person",
                    facts={Concepts.PERSON_AGE: 70},
                ),
            ),
        )

        result = runner.run_cases(
            [case],
            variables=[
                "snap_min_allotment",
                "snap_max_allotment",
                "snap_standard_deduction",
            ],
        )[0]
        actual[period] = result.values

        assert result.errors == ()
        assert result.values["snap_min_allotment"] == pytest.approx(
            period_expected["snap_min_allotment"]
        )
        assert result.values["snap_max_allotment"] == pytest.approx(
            period_expected["snap_max_allotment"]
        )
        if period == "2026-01":
            assert result.values["snap_standard_deduction"] == pytest.approx(209.0)

    assert actual["2026-01"] != actual["2026-10"]
    calendar_average = 287.68316650390625 / 12
    assert actual["2026-01"]["snap_min_allotment"] != pytest.approx(calendar_average)
    assert actual["2026-10"]["snap_min_allotment"] != pytest.approx(calendar_average)

    alaska_case = Case(
        case_id="snap-alaska-2026-01",
        period="2026-01",
        facts={Concepts.STATE_CODE: "AK"},
        entities=(
            Entity(
                entity_id="head",
                kind="person",
                facts={Concepts.PERSON_AGE: 70},
            ),
        ),
    )
    alaska_result = runner.run_cases(
        [alaska_case],
        variables=["snap_min_allotment", "snap_max_allotment"],
    )[0]

    assert alaska_result.values["snap_min_allotment"] == pytest.approx(30.8)
    assert alaska_result.values["snap_max_allotment"] == pytest.approx(385.0)


def test_unknown_definition_period_fails_closed(monkeypatch) -> None:
    """An undetermined definition period must never serve the annual value.

    With every lookup unavailable, a numeric variable requested for a month
    previously fell through the != "month" branch and returned the annual
    output-dataset sum (e.g. al_tanf 3,648 instead of 304).
    """
    from axiom_oracles.adapters.policyengine import runner as runner_module

    monkeypatch.setattr(
        runner_module,
        "_policyengine_definition_period",
        lambda pe, variable: "",
    )
    monkeypatch.setattr(
        runner_module,
        "_policyengine_metadata_available",
        lambda pe: True,
    )
    with pytest.raises(RuntimeError, match="definition period"):
        runner_module._normalize_value_for_requested_period(
            object(),
            "al_tanf",
            "2026-01",
            3648.0,
        )
    # A year request never consults the definition period and stays untouched.
    assert (
        runner_module._normalize_value_for_requested_period(
            object(),
            "al_tanf",
            "2026",
            3648.0,
        )
        == 3648.0
    )


def test_metadata_less_stub_engines_stay_year_shaped(monkeypatch) -> None:
    """Without any metadata source, outputs pass through as year-shaped."""
    from axiom_oracles.adapters.policyengine import runner as runner_module

    monkeypatch.setattr(
        runner_module,
        "_policyengine_definition_period",
        lambda pe, variable: "",
    )
    monkeypatch.setattr(
        runner_module,
        "_policyengine_metadata_available",
        lambda pe: False,
    )
    assert (
        runner_module._normalize_value_for_requested_period(
            object(),
            "income_tax",
            "2026-05",
            3820.0,
        )
        == 3820.0
    )


def test_policyengine_runner_reads_arizona_snap_eligibility_for_the_month() -> None:
    """axiom-oracles#441 on the real model: Arizona at 190% of poverty.

    Arizona's SNAP gross income limit (broad-based categorical eligibility)
    is 185% of poverty until 2026-02 and 200% from 2026-03 in
    policyengine-us releases that carry the change. PolicyEngine's own
    January value is ineligible and its March value eligible; the year-level
    read was eligible for both.
    """
    pytest.importorskip("policyengine")
    pytest.importorskip("policyengine_us")
    from policyengine_us import CountryTaxBenefitSystem

    gross = CountryTaxBenefitSystem().parameters.gov.hhs.tanf.non_cash.income_limit
    arizona = getattr(gross.gross, "AZ", None)
    if arizona is None or arizona("2026-03-01") != 2 or arizona("2026-01-01") != 1.85:
        pytest.skip("installed policyengine-us lacks Arizona's 2026-03 200% limit")

    runner = PolicyEngineRunner(batch_size=10)
    monthly_income = round(15_650 / 12 * 1.90, 2)
    values = {}
    for period in ("2026-01", "2026-03"):
        case = Case(
            case_id=f"az-snap-190-{period}",
            period=period,
            facts={Concepts.STATE_CODE: "AZ"},
            entities=(
                Entity(
                    entity_id="head",
                    kind="person",
                    facts={
                        Concepts.PERSON_AGE: 35,
                        Concepts.UNEMPLOYMENT_INSURANCE_INCOME: monthly_income * 12,
                    },
                ),
            ),
        )
        result = runner.run_cases([case], variables=["is_snap_eligible"])[0]
        assert result.errors == ()
        values[period] = result.values["is_snap_eligible"]

    assert values == {"2026-01": False, "2026-03": True}


def test_extra_period_appends_each_case_at_the_extra_month() -> None:
    """``--extra-period`` keeps primary ids and adds ``<id>@<month>`` rows."""
    import click

    from axiom_oracles.cli import _with_extra_periods

    cases = [
        Case(case_id="ecps-1", period="2026-01", metadata={"x": 1}),
        Case(case_id="ecps-2", period="2026-01"),
    ]
    out = _with_extra_periods(cases, "2026-01", ("2026-03",))
    assert [(case.case_id, case.period) for case in out] == [
        ("ecps-1", "2026-01"),
        ("ecps-2", "2026-01"),
        ("ecps-1@2026-03", "2026-03"),
        ("ecps-2@2026-03", "2026-03"),
    ]
    assert out[2].metadata == {"x": 1, "comparison_period": "2026-03"}
    assert _with_extra_periods(cases, "2026-01", ("2026-01",)) == cases
    for bad in ("2027-03", "2026"):
        with pytest.raises(click.ClickException):
            _with_extra_periods(cases, "2026-01", (bad,))


def test_az_snap_ecps_compares_a_month_on_each_side_of_the_200_percent_change() -> None:
    """Arizona's BBCE limit moves 185% -> 200% on 2026-03-01 (#441)."""
    from pathlib import Path

    import yaml

    config = yaml.safe_load(
        (
            Path(__file__).resolve().parents[1] / "comparisons" / "az-snap-ecps.yaml"
        ).read_text()
    )
    parameters = config["runner"]["parameters"]
    assert str(parameters["period"]) < "2026-03"
    assert "2026-03" in [str(month) for month in parameters["additional_periods"]]
