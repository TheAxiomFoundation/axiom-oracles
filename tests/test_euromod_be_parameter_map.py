"""Validate the checked-in crosswalk without an external RuleSpec checkout."""

from datetime import date
from functools import cache
import json
import os
from pathlib import Path
import re
import subprocess

from scripts import build_euromod_be_parameter_map as builder


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = (
    ROOT / "tests/fixtures/euromod_be_parameter_map/pilot_worker_oracle_pipeline.yaml"
)
UNITS = {
    "EUR",
    "EUR/month",
    "EUR/day",
    "fraction",
    "factor",
    "percent",
    "count",
    "decimal",
}


@cache
def document():
    return json.loads((ROOT / builder.OUTPUT).read_text())


@cache
def committed_lines(path):
    return builder.git(ROOT, "show", f"HEAD:{path}").splitlines()


def evidence_line(reference):
    path, number = reference.rsplit(":", 1)
    lines = committed_lines(path)
    assert 1 <= int(number) <= len(lines), reference
    return lines[int(number) - 1]


def test_exact_in_scope_membership():
    manifest = builder.Snapshot(ROOT).yaml(builder.UNIVERSE)
    expected = {
        policy["id"]: policy for policy in manifest["policies"] if policy["in_scope"]
    }
    crosswalk = document()
    assert len(crosswalk["policies"]) == len(expected) == 23
    assert [policy["id"] for policy in crosswalk["policies"]] == sorted(expected)
    assert re.fullmatch(r"[0-9a-f]{40}", crosswalk["rulespec_be_commit"])
    for key in ("model", "release", "system"):
        assert crosswalk["oracle"][key] == manifest["oracle"][key]
    for policy in crosswalk["policies"]:
        registered = expected[policy["id"]]
        assert policy["policy"] == registered["oracle_policy_name"]
        assert policy["oracle_switch"] == registered["oracle_switch"]
        assert policy["suite"] == registered.get("suite")
        assert evidence_line(policy["evidence"]).strip() == f"- id: {policy['id']}"
        assert policy["rows"]
        if all(row["axiom"] is None for row in policy["rows"]):
            assert len(policy["rows"]) == 1
            assert policy["rows"][0]["status"] == "unbound"


def test_euromod_identifiers_appear_at_the_cited_committed_lines():
    for policy in document()["policies"]:
        for row in policy["rows"]:
            euromod = row["euromod"]
            assert euromod["policy"] == policy["policy"]
            for key, value in document()["oracle"].items():
                assert euromod[key] == value
            assert set(euromod) == {
                "model",
                "release",
                "system",
                "policy",
                "identifier",
                "function",
                "role",
            }
            evidence = row["evidence"]["axiom_oracles"]
            for field in ("identifier", "function"):
                identifier = euromod[field]
                if identifier is None:
                    assert field not in evidence
                    continue
                pattern = rf"(?<![\w$]){re.escape(identifier)}(?![\w$])"
                assert re.search(pattern, evidence_line(evidence[field])), row


def test_rows_are_unique_and_use_valid_dates_units_and_statuses():
    for policy in document()["policies"]:
        rows = policy["rows"]
        assert rows == sorted(rows, key=builder.row_order)
        keys = set()
        for row in rows:
            euromod, axiom = row["euromod"], row["axiom"]
            assert euromod["role"] in {"input", "output", "parameter"}
            assert row["status"] in {"bound", "candidate", "unbound"}
            key = (
                euromod["role"],
                euromod["identifier"],
                euromod["function"],
                axiom["module"] if axiom else None,
                axiom["rule_id"] if axiom else None,
                axiom["effective_from"] if axiom else None,
                axiom.get("input") if axiom else None,
            )
            assert key not in keys, (policy["id"], key)
            keys.add(key)
            if row["status"] == "bound":
                assert row["reason"] is None
            else:
                assert row["reason"]
            if row["status"] != "unbound":
                assert euromod["identifier"] and axiom
                assert row["evidence"]["axiom_oracles"]["identifier"]
            if axiom is None:
                assert row["status"] == "unbound"
                assert row["evidence"]["rulespec_be"] is None
                continue
            assert axiom["unit"] in UNITS
            start = date.fromisoformat(axiom["effective_from"])
            assert start.isoformat() == axiom["effective_from"]
            if axiom["effective_to"] is not None:
                end = date.fromisoformat(axiom["effective_to"])
                assert end.isoformat() == axiom["effective_to"]
                assert start <= end
            path, line = row["evidence"]["rulespec_be"].rsplit(":", 1)
            assert axiom["module"] == path and int(line) > 0
            assert axiom["proof"]
            assert all(proof["corpus_citation_path"] for proof in axiom["proof"])
            if euromod["role"] == "parameter" and "input" not in axiom:
                assert type(axiom["value"]) in (int, float)
            else:
                assert axiom["value"] is None
    assert (ROOT / builder.OUTPUT).read_text() == (
        json.dumps(document(), indent=2, sort_keys=True) + "\n"
    )


def commit_fixture(root, files):
    """Create an isolated Git snapshot with a fixed author and date."""
    root.mkdir()
    for relative, contents in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents, encoding="utf-8")
    builder.git(root, "init", "-q", "--object-format=sha1")
    builder.git(root, "add", ".")
    timestamp = "2025-01-01T00:00:00+00:00"
    subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=Synthetic fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.hooksPath=/dev/null",
            "commit",
            "-qm",
            "Add fixture",
        ],
        env={
            **os.environ,
            "GIT_AUTHOR_DATE": timestamp,
            "GIT_COMMITTER_DATE": timestamp,
        },
        check=True,
    )


def test_regenerating_a_synthetic_rulespec_checkout_is_byte_identical(tmp_path):
    oracle, rulespec = tmp_path / "oracle", tmp_path / "rulespec"
    concept = (
        f"{builder.PIT}#belgium_pit_pilot_article_289ter1_low_wage_work_bonus_credit"
    )
    commit_fixture(
        oracle,
        {
            builder.UNIVERSE: """\
oracle: {model: EUROMOD, release: J2.0, system: BE_2025}
policies:
  - id: be:tinfe_be
    oracle_policy_name: tinfe_be
    oracle_switch: 'on'
    output_vars: [tintcly_s]
    in_scope: true
    note: $tinfe_ChildRed_Amt
""",
            builder.MAPPINGS: f"""\
concepts:
  {concept}:
    targets:
      euromod:
        name: tintcly_s
        scope: {{geoid: BE}}
""",
            builder.ISSUES: '{"identifier": "$tinfe_Red_Rate_LW", "other": "$tinfe_Red_Rate_VLW"}\n',
        },
    )
    module, _ = builder.rule_path(concept)
    commit_fixture(rulespec, {module: FIXTURE.read_text()})

    first, second = tmp_path / "first.json", tmp_path / "second.json"
    builder.write_map(builder.build(oracle, rulespec), first)
    # Uncommitted edits must neither change the generated bytes nor be
    # attributed to the recorded RuleSpec commit.
    (rulespec / module).write_text("uncommitted fixture edit")
    builder.write_map(builder.build(oracle, rulespec), second)
    assert first.read_bytes() == second.read_bytes()

    generated = json.loads(first.read_bytes())
    assert (
        generated["rulespec_be_commit"]
        == builder.git(rulespec, "rev-parse", "HEAD").strip()
    )
    rows = generated["policies"][0]["rows"]
    rates = [
        row["axiom"]
        for row in rows
        if row["euromod"]["identifier"] == "$tinfe_Red_Rate_LW"
    ]
    assert [rate["value"] for rate in rates] == [1 / 7, 2 / 7]
    assert [rate["effective_to"] for rate in rates] == ["2025-06-30", None]
    assert [rate["proof"][0]["article"] for rate in rates] == ["2", "3"]
    assert any(
        row["status"] == "unbound" and row["axiom"] and row["axiom"]["value"] == 10
        for row in rows
    )
