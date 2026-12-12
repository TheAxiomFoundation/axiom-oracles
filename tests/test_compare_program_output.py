"""Negative cases mutate the retained observations. No policy calculations here."""

from hashlib import sha256
import json

import pytest

from scripts import compare_program_output as compare

EXAMPLES = compare.EXAMPLES
PLAN = (EXAMPLES / "plan.json").read_bytes()
PIN = compare.PLAN_SHA256
JANUARY = (EXAMPLES / "january.json").read_bytes()


def history(directory, *attempts):
    entries = []
    for index, attempt in enumerate(attempts):
        raw = attempt if isinstance(attempt, bytes) else json.dumps(attempt).encode()
        path = directory / f"{index}.json"
        path.write_bytes(raw)
        entries.append({"file": path.name, "sha256": sha256(raw).hexdigest()})
    log = directory / "history.json"
    log.write_text(json.dumps(entries))
    return log


def test_retained_history_and_paired_controls(capsys):
    log = EXAMPLES / "history.json"
    assert compare.main([str(log)]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["eligibility_claim"] is result["independent_oracle"] is False
    good = result["last_success"]
    assert good["sequence"] == 1
    assert good["denominator"] == good["counts"]["raw_match"] == 2
    assert result["latest"]["sequence"] == 3
    assert result["latest"]["reason"] == "request_sha256 mismatch"


@pytest.mark.parametrize("file, amounts, reason", [
    ("january.json", ["298", "153"], None),
    ("boundary-control.json", ["298", "158"], "period mismatch"),
    ("query-only-control.json", ["298", "153"], "request_sha256 mismatch"),
])
def test_identity_before_amounts(tmp_path, file, amounts, reason):
    raw = (EXAMPLES / file).read_bytes()
    entry = next(e for e in json.loads((EXAMPLES / "history.json").read_bytes()) if e["file"] == file)
    assert entry["sha256"] == sha256(raw).hexdigest()
    rows = json.loads(raw)["rows"]
    assert [r["outputs"][0]["value"]["value"] for r in rows] == amounts
    assert [r["proration"] for r in rows] == ["not_holds", "holds"]
    result = compare.report(PLAN, PIN, history(tmp_path, raw))
    if reason:
        assert result["latest"]["reason"] == reason
        assert result["last_success"] is None
    else:
        assert result["latest"] == result["last_success"]


@pytest.mark.parametrize("key", ["version", "path", "sha256"])
def test_reference_cannot_follow_candidate(tmp_path, key):
    plan = json.loads(PLAN)
    plan["reference"][key] = "changed"
    with pytest.raises(ValueError, match="plan digest mismatch"):
        compare.report(json.dumps(plan).encode(), PIN, history(tmp_path, JANUARY))


@pytest.mark.parametrize("key", ["absolute_tolerance", "relative_tolerance"])
def test_even_a_new_plan_must_be_exact(tmp_path, key):
    plan = json.loads(PLAN)
    plan[key] = "0.01"
    raw = json.dumps(plan).encode()
    with pytest.raises(ValueError, match="exact comparisons"):
        compare.report(raw, sha256(raw).hexdigest(), history(tmp_path, JANUARY))


@pytest.mark.parametrize("key", list(json.loads(PLAN)["context"]))
def test_each_identity_is_required(tmp_path, key):
    run = json.loads(JANUARY)
    run["context"][key] = "0" * 64
    result = compare.report(PLAN, PIN, history(tmp_path, run))
    assert result["latest"]["reason"] == f"{key} mismatch"


@pytest.mark.parametrize("mutate", [
    lambda a, r, o: a.update(plan_sha256="a" * 64),
    lambda a, r, o: a.update(status="skipped"),
    lambda a, r, o: a.update(eligibility_claim=True),
    lambda a, r, o: a["context"]["adapter_sha256"].reverse(),
    lambda a, r, o: a["rows"].pop(),
    lambda a, r, o: a["rows"].append(r),
    lambda a, r, o: r.update(id="other"),
    lambda a, r, o: r.update(request_sha256="a" * 64),
    lambda a, r, o: r.update(wire_sha256="b" * 64),
    lambda a, r, o: r.update(proration="not_holds"),
    lambda a, r, o: r["outputs"].clear(),
    lambda a, r, o: r["outputs"].append(o),
    lambda a, r, o: o.update(id="snap_benefit_amount"),
    lambda a, r, o: o.update(unit="CAD"),
    lambda a, r, o: o.update(dtype="integer"),
    lambda a, r, o: o.update(kind="array"),
    lambda a, r, o: o["value"].update(kind="integer"),
    lambda a, r, o: o["value"].update(value=True),
    lambda a, r, o: o["value"].update(value=153),
    lambda a, r, o: o["value"].update(value="NaN"),
    lambda a, r, o: o["value"].update(value="Infinity"),
])
def test_reject_even_if_observation_digest_updated(tmp_path, mutate):
    run = json.loads(JANUARY)
    row = run["rows"][1]
    mutate(run, row, row["outputs"][0])
    result = compare.report(PLAN, PIN, history(tmp_path, JANUARY, run))
    assert result["latest"]["status"] == "rejected"
    assert result["last_success"]["sequence"] == 1


def test_exact_decimal_and_durable_history(tmp_path, capsys):
    run = json.loads(JANUARY)
    value = run["rows"][1]["outputs"][0]["value"]
    value["value"] = "153.00"
    log = history(tmp_path, run)
    assert compare.main([str(log)]) == 0
    assert json.loads(capsys.readouterr().out)["latest"]["status"] == "success"
    value["value"] = "153.00000000000000001"
    attempts = [JANUARY, run]
    result = compare.report(PLAN, PIN, history(tmp_path, *attempts))
    assert result["latest"]["counts"]["open_error"] == 1
    for status in ("failed", "skipped"):
        attempts.append({"plan_sha256": PIN, "status": status})
        result = compare.report(PLAN, PIN, history(tmp_path, *attempts))
        assert result["latest"]["status"] == status
        assert result["last_success"]["sequence"] == 1


def test_dispositions_are_bounded_by_new_plan_and_exact_amount(tmp_path):
    plan = json.loads(PLAN)
    plan["cases"][0]["exclude_sha256"] = "a" * 64
    plan["cases"][1]["classification"] = {"actual": "158", "evidence_sha256": "b" * 64}
    raw = json.dumps(plan).encode()
    pin = sha256(raw).hexdigest()
    run = json.loads(JANUARY)
    run["plan_sha256"] = pin
    for amount, label in [("158", "classified_difference"), ("158.01", "open_error")]:
        run["rows"][1]["outputs"][0]["value"]["value"] = amount
        result = compare.report(raw, pin, history(tmp_path, JANUARY, run))
        latest = result["latest"]
        assert latest["status"] == "differences" and result["last_success"] is None
        assert latest["counts"]["excluded"] == latest["counts"][label] == 1
        assert latest["counts"]["raw_match"] == 0


def test_bytes_and_unique_json_keys(tmp_path):
    duplicate = JANUARY.replace(b'"status":', b'"status":"observed","status":')
    log = history(tmp_path, JANUARY, duplicate)
    assert compare.report(PLAN, PIN, log)["latest"]["reason"] == "duplicate JSON key"
    (tmp_path / "1.json").write_bytes(JANUARY)
    result = compare.report(PLAN, PIN, log)
    assert result["latest"]["reason"] == "observation digest mismatch"
    assert result["last_success"]["sequence"] == 1
