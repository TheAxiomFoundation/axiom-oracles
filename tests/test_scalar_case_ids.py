"""Synthetic scalar comparisons with engine errors on integer and string IDs."""

import pytest
from hypothesis import given, strategies as st

from axiom_oracles.conformance.observations import OutputEvidence
from axiom_oracles.evidence import _case_id


def _report(case_id=2, error_id=2):
    row = {"concept": "amount", "left": 5, "right": 5, "uncompared": True}
    return {
        "cases": [{"case_id": case_id, "mismatches": [row]}],
        "mismatches": [dict(row, case_id=case_id)],
        "errors": [{"case_id": error_id, "concept": "amount"}],
        "summary": {"mismatch_count": 1},
    }


@pytest.mark.parametrize("case_id", [2, "2"])
@pytest.mark.parametrize("error_id", [2, "2"])
def test_uncompared_mismatch_with_matching_error(case_id, error_id):
    report = _report(case_id, error_id)
    evidence = OutputEvidence(report)
    assert not evidence.contradicted_scalar_comparisons
    assert evidence.scalar_verdicts_reconciled
    assert not evidence.execution_valid

    report["summary"]["mismatch_count"] = 0
    assert not OutputEvidence(report).scalar_verdicts_reconciled


def test_mixed_copies_share_an_error_but_keep_their_count_keys():
    report = _report()
    report["mismatches"][0]["case_id"] = "2"
    evidence = OutputEvidence(report)
    assert not evidence.contradicted_scalar_comparisons
    assert not evidence.scalar_verdicts_reconciled

    report["errors"] = []
    evidence = OutputEvidence(report)
    assert evidence.execution_valid
    assert evidence.contradicted_scalar_comparisons == {(2, "amount"), ("2", "amount")}


@pytest.mark.parametrize(
    "case_id, error",
    [
        (1, {"case_id": True}),
        (0, {"case_id": False}),
        ("True", {"case_id": True}),
        ("None", {"case_id": None}),
        ("None", {}),
        ("[]", {"case_id": []}),
        ("2.0", {"case_id": 2.0}),
        (2, {"case_id": ""}),
        (2, {"case_id": "02"}),
        (2, {"case_id": 3}),
        (2, {"case_id": 2, "concept": "Amount"}),
    ],
)
def test_unrelated_or_invalid_error_cannot_exempt_a_row(case_id, error):
    report = _report(case_id)
    report["errors"] = [{"concept": "amount", **error}]
    assert OutputEvidence(report).contradicted_scalar_comparisons == {(case_id, "amount")}


@pytest.mark.parametrize("marker", [False, 1, "true", None])
def test_mismatch_requires_a_true_marker(marker):
    report = _report()
    row = report["mismatches"][0]
    if marker is None:
        del row["uncompared"]
    else:
        row["uncompared"] = marker
    assert OutputEvidence(report).contradicted_scalar_comparisons == {(2, "amount")}


def test_match_gets_no_exemption():
    report = _report()
    case = report["cases"][0]
    case["matches"] = case.pop("mismatches")
    case["matches"][0]["right"] = 6
    del report["mismatches"]
    report["summary"] = {"match_count": 1}
    assert OutputEvidence(report).contradicted_scalar_comparisons == {(2, "amount")}


@pytest.mark.parametrize("invalid", [True, False, "", None])
def test_invalid_retained_id_cannot_supply_execution_evidence(invalid):
    report = _report(invalid)
    del report["errors"]
    assert not OutputEvidence(report).execution_valid


@pytest.mark.parametrize("number", [-1, 0, 2, 2**53 + 1])
@pytest.mark.parametrize("text_id", [True, False])
@pytest.mark.parametrize("error_offset", [0, 1])
@pytest.mark.parametrize("nested", [True, False])
def test_error_lookup_agrees_with_suite_case_ids(number, text_id, error_offset, nested):
    case_id = str(number) if text_id else number
    other = number + error_offset
    error_id = other if text_id else str(other)
    report = _report(case_id, error_id)
    del report["mismatches" if nested else "cases"]
    row = report["cases" if nested else "mismatches"][0]
    options = dict(compact=False, location="", defects=[], suite=None)
    same = _case_id(row, **options) == _case_id(report["errors"][0], **options)
    expected = set() if same else {(case_id, "amount")}
    assert OutputEvidence(report).contradicted_scalar_comparisons == expected


@given(st.one_of(st.none(), st.booleans(), st.floats(), st.lists(st.integers())))
def test_invalid_error_id_cannot_match_its_string_form(invalid):
    report = _report(str(invalid), invalid)
    assert OutputEvidence(report).contradicted_scalar_comparisons == {
        (str(invalid), "amount")
    }
