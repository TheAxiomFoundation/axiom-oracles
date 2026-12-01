"""Validate the checked-in crosswalk without an external RuleSpec checkout."""

from datetime import date
from functools import cache
import json
import os
from pathlib import Path
import re
import subprocess

import pytest
import yaml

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
    assert set(crosswalk["status_definitions"]) == {"bound", "candidate", "unbound"}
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
                assert row["kind"] == "no_rulespec_counterpart"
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
            for proof in axiom["proof"]:
                assert proof["corpus_citation_path"]
                assert proof["citation_scope"] in {"rule", "module"}
            assert (
                row["kind"]
                == {
                    "output": "comparison_output",
                    "input": "supplied_input",
                    "parameter": "supplied_rate"
                    if "input" in axiom
                    else "fixed_parameter",
                }[euromod["role"]]
            )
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
    assert [rate["effective_to"] for rate in rates] == ["2025-06-30", "2025-12-31"]
    assert [rate["proof"][0]["article"] for rate in rates] == ["2", "3"]
    assert any(
        row["status"] == "unbound" and row["axiom"] and row["axiom"]["value"] == 10
        for row in rows
    )


def synthetic_parameter(name, *versions):
    return {
        "name": name,
        "kind": "parameter",
        "dtype": "Count",
        "versions": list(versions),
    }


def synthetic_module(*rules, corpus="be/example/article/1"):
    return yaml.safe_dump(
        {
            "module": {"source_verification": {"corpus_citation_path": corpus}},
            "rules": list(rules),
        },
        sort_keys=False,
    )


def synthetic_parameter_rows(tmp_path, *rules):
    concept = f"be:example#{rules[0]['name']}"
    oracle, rulespec = tmp_path / "oracle", tmp_path / "rulespec"
    commit_fixture(oracle, {builder.ISSUES: '{"identifier": "$synthetic_rate"}\n'})
    path, _ = builder.rule_path(concept)
    commit_fixture(rulespec, {path: synthetic_module(*rules)})
    binding = builder.parameter("synthetic_be", concept, "$synthetic_rate")
    return builder.make_rows(
        builder.Snapshot(oracle), builder.Snapshot(rulespec), binding, {}
    )


def test_publishes_resolved_interval_end(tmp_path):
    rule = synthetic_parameter(
        "rate",
        {"effective_from": "2025-01-01", "formula": "1"},
        {"effective_from": "2025-04-01", "effective_to": "2025-07-15", "formula": "2"},
        {"effective_from": "2025-07-01", "effective_to": "2025-09-10", "formula": "3"},
        {"effective_from": "2025-10-01", "formula": "4"},
    )
    rows = list(synthetic_parameter_rows(tmp_path, rule))
    assert [row["axiom"]["effective_to"] for row in rows] == [
        "2025-03-31",
        "2025-06-30",
        "2025-09-10",
        None,
    ]


def test_articles_belong_to_the_individual_proof_sources(tmp_path):
    sheet = "be/example/guidance/sheet-1"
    law = "be/example/decree/article/147"
    rule = synthetic_parameter("rate", {"effective_from": "2025-01-01", "formula": "1"})
    rule["source"] = (
        "Article 23 income definition, Article 147 calculation, and a published index"
    )
    rule["metadata"] = {
        "proof": {
            "atoms": [
                {
                    "path": "versions[0].formula",
                    "source": {"corpus_citation_path": corpus},
                }
                for corpus in (law, sheet)
            ]
        }
    }
    (row,) = synthetic_parameter_rows(tmp_path, rule)
    assert {
        proof["corpus_citation_path"]: proof["article"]
        for proof in row["axiom"]["proof"]
    } == {sheet: None, law: "147"}


def test_missing_comparison_association_rejected(tmp_path):
    oracle = tmp_path / "oracle"
    commit_fixture(
        oracle,
        {
            builder.MAPPINGS: """\
concepts:
  be:example#different_comparison:
    targets:
      euromod:
        name: tintcly_s
        scope: {geoid: BE}
""",
        },
    )
    policies = {"tinfe_be": {"output_vars": ["tintcly_s"]}}
    with pytest.raises(
        ValueError, match="Missing comparison association: tinfe_be/tintcly_s"
    ):
        list(builder.binding_output_rows(builder.Snapshot(oracle), policies))


def test_mapping_anchor_cannot_be_taken_from_another_concept(tmp_path):
    oracle = tmp_path / "oracle"
    commit_fixture(
        oracle,
        {
            builder.MAPPINGS: """\
concepts:
  be:example#intended:
    targets:
      euromod:
        name: different
  be:example#other:
    targets:
      euromod:
        name: synthetic_s
"""
        },
    )
    binding = builder.Binding(
        "synthetic_be", "output", "be:example#intended", "synthetic_s"
    )
    with pytest.raises(ValueError, match="synthetic_s.*intended"):
        builder.oracle_evidence(builder.Snapshot(oracle), binding)


def test_function_anchor_cannot_be_taken_from_the_next_function(tmp_path):
    binding = next(
        item
        for item in builder.EXTRA_BINDINGS
        if item.policy == "tinna_be" and item.identifier == "yem"
    )
    oracle = tmp_path / "oracle"
    commit_fixture(
        oracle,
        {
            binding.source[0]: """\
def _single_worker_pit_case():
    return {"different": 1}

def _single_worker_forfait_case():
    return {"yem": 2}
""",
        },
    )
    with pytest.raises(ValueError, match="cannot find.*yem"):
        builder.oracle_evidence(builder.Snapshot(oracle), binding)


def test_parameter_refuses_transitive_change_inside_its_interval(tmp_path):
    parent = synthetic_parameter(
        "parent", {"effective_from": "2025-01-01", "formula": "child + 1"}
    )
    child = synthetic_parameter(
        "child", {"effective_from": "2025-01-01", "formula": "grandchild"}
    )
    grandchild = synthetic_parameter(
        "grandchild",
        {"effective_from": "2025-01-01", "formula": "1"},
        {"effective_from": "2025-04-01", "formula": "1"},
        {"effective_from": "2025-07-01", "formula": "2"},
    )
    with pytest.raises(ValueError, match="parent: parameter value changes.*2025-07-01"):
        list(synthetic_parameter_rows(tmp_path, parent, child, grandchild))


def test_bridge_proofs_follow_the_calculation_and_mark_module_fallback(tmp_path):
    unemployment_decree = "be/regulation/arrete/1991/11/25/1991013192/article"
    implementing_decree = "be/regulation/arrete/2000/01/17/2000022082/article/1"
    enabling_statute = "be/statute/loi/1999/12/20/2000022052/article/2"
    unemployment_output = "belgium_unemployment_ordinary_pilot_monthly_payable_amount"
    reference_wage = "belgium_worker_work_bonus_full_year_equal_monthly_reference_annual_remuneration"
    version = {"effective_from": "2025-01-01", "formula": "1"}

    def proof_rule(name, *paths):
        return {
            **synthetic_parameter(name, version),
            "metadata": {
                "proof": {
                    "atoms": [
                        {
                            "path": "versions[0].formula",
                            "source": {"corpus_citation_path": path},
                        }
                        for path in paths
                    ]
                }
            },
        }

    modules = {
        builder.UNEMPLOYMENT_PILOT: synthetic_module(
            synthetic_parameter(unemployment_output, version),
            synthetic_parameter("module_only", version),
            corpus=f"{unemployment_decree}/111",
        ),
        builder.UNEMPLOYMENT: synthetic_module(
            proof_rule(
                "belgium_unemployment_article_114_first_three_months_replacement_rate",
                f"{unemployment_decree}/114",
            )
        ),
        "be:regulations/unemployment/minimum_daily_amounts": synthetic_module(
            proof_rule(
                "belgium_unemployment_minimum_isolated_first_six_months_daily_amount",
                f"{unemployment_decree}/115",
            )
        ),
        builder.WORK_BONUS: synthetic_module(
            synthetic_parameter(reference_wage, version),
            proof_rule(
                "belgium_worker_work_bonus_full_year_equal_monthly_total_reduction",
                implementing_decree,
                "be/example/unrelated/article/3",
            ),
            corpus=enabling_statute,
        ),
    }
    rulespec = tmp_path / "rulespec"
    commit_fixture(
        rulespec,
        {builder.rule_path(ref)[0]: contents for ref, contents in modules.items()},
    )
    snapshot = builder.Snapshot(rulespec)

    def proofs(module, name):
        path, _, rule = builder.get_rule(snapshot, f"{module}#{name}")
        return [
            (item["corpus_citation_path"], item["article"], item.get("citation_scope"))
            for item in builder.legal_proof(snapshot, path, rule, 0, date(2025, 1, 1))
        ]

    assert proofs(builder.UNEMPLOYMENT_PILOT, unemployment_output) == [
        (f"{unemployment_decree}/114", "114", "rule"),
        (f"{unemployment_decree}/115", "115", "rule"),
    ]
    assert proofs(builder.WORK_BONUS, reference_wage) == [
        (implementing_decree, "1", "rule")
    ]
    assert proofs(builder.UNEMPLOYMENT_PILOT, "module_only") == [
        (f"{unemployment_decree}/111", "111", "module")
    ]
