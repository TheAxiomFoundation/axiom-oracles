"""Tests for the compose-spec coverage analyzer."""

from __future__ import annotations

from hypothesis import given, settings, strategies as st

from axiom_oracles.coverage import (
    find_uncovered_eligibility_rules,
    format_coverage_warning,
)


def _rule(name: str, expr: dict | None = None) -> dict:
    return {"name": name, "expr": expr or {}}


def test_reports_unreferenced_eligibility_rules() -> None:
    program = {
        "derived": [
            _rule(
                "snap_eligible",
                {"kind": "derived", "name": "snap_member_eligible"},
            ),
            _rule("snap_member_eligible"),
            _rule("snap_income_eligibility"),  # eligibility-looking, unreferenced
            _rule("snap_asset_limit"),           # eligibility-looking, unreferenced
            _rule("some_unrelated_rule"),        # not eligibility-looking, ignored
        ]
    }
    uncovered = find_uncovered_eligibility_rules(program, target="snap_eligible")
    assert "snap_income_eligibility" in uncovered
    assert "snap_asset_limit" in uncovered
    assert "snap_member_eligible" not in uncovered  # it IS referenced
    assert "some_unrelated_rule" not in uncovered    # not eligibility-looking


def test_transitive_references_are_credited() -> None:
    """A rule reachable through another derived rule counts as covered."""
    program = {
        "derived": [
            _rule(
                "snap_eligible",
                {"kind": "derived", "name": "intermediate"},
            ),
            _rule(
                "intermediate",
                {"kind": "derived", "name": "snap_income_eligibility"},
            ),
            _rule("snap_income_eligibility"),
        ]
    }
    uncovered = find_uncovered_eligibility_rules(program, target="snap_eligible")
    assert uncovered == []


def test_derived_relation_predicates_are_followed() -> None:
    """Predicates inside derivation specs count as references too."""
    program = {
        "derived": [
            _rule("target", {"kind": "derived", "name": "snap_unit_count"}),
            {
                "name": "snap_unit_count",
                "derivation": {
                    "predicate": {"kind": "derived", "name": "snap_member_eligible"},
                },
            },
            _rule("snap_member_eligible"),
            _rule("snap_other_eligible_rule"),  # unreferenced
        ]
    }
    uncovered = find_uncovered_eligibility_rules(program, target="target")
    assert "snap_member_eligible" not in uncovered
    assert "snap_other_eligible_rule" in uncovered


def test_format_warning_returns_empty_when_no_gaps() -> None:
    assert format_coverage_warning("target", []) == ""


def test_format_warning_includes_rule_names() -> None:
    out = format_coverage_warning("snap_eligible", ["snap_income_eligibility", "snap_asset_limit"])
    assert "snap_income_eligibility" in out
    assert "snap_asset_limit" in out
    assert "COVERAGE GAP" in out


@settings(deadline=None)
@given(st.sampled_from(["us:statutes/7/2014/o#snap_eligible", "us:programs/snap#eligible"]),
       st.booleans(), st.booleans())
def test_snap_summary_walks_configured_target(tmp_path_factory, concept, plural, gap):
    import json
    from contextlib import redirect_stdout
    from io import StringIO

    from scripts.run_comparison import _print_coverage_warnings

    program = tmp_path_factory.mktemp("coverage") / "compiled.json"
    rules = [_rule("snap_eligible", {"kind": "derived", "name": "income_limit"}),
             _rule("income_limit")]
    if gap:
        rules.append(_rule("asset_limit"))
    program.write_text(json.dumps({"derived": rules}))
    params = {"concepts": [concept]} if plural else {"concept": concept}
    params["axiom_compiled_program"] = str(program)
    with redirect_stdout(StringIO()) as output:
        _print_coverage_warnings({"runner": {"parameters": params}})
    warning = output.getvalue()
    assert ("asset_limit" in warning) == gap
    assert "income_limit" not in warning
    if not gap:
        assert not warning
