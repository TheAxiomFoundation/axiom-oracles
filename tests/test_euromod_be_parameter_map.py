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

from axiom_oracles.suites.be_family_benefits import be_family_birth_allowance_cases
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


def test_committed_suites_still_give_the_evidence_in_the_map():
    mapped = [
        row["evidence"]["axiom_oracles"]
        for policy in document()["policies"]
        for row in policy["rows"]
    ]
    oracle = builder.Snapshot(ROOT)
    for binding in builder.EXTRA_BINDINGS:
        assert builder.oracle_evidence(oracle, binding) in mapped, binding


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
            builder.ISSUES: json.dumps(
                {
                    "entries": [
                        {
                            "id": "euromod-be-2025-pit-work-bonus-credit-uncapped-ab",
                            "euromod_xml_observed_formula": {
                                "pit_credit_formula": "$tinfe_Red_Rate_LW + $tinfe_Red_Rate_VLW"
                            },
                        }
                    ]
                },
                indent=2,
            ),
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


def synthetic_parameter_rows(tmp_path, *rules, module="be:example"):
    concept = f"{module}#{rules[0]['name']}"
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


@pytest.mark.parametrize("scope", ["rule", "module"])
def test_slash_article_preserves_corpus_locator(tmp_path, scope):
    locator = "be/statute/loi/1989/01/16/1989021010/article/5-2"
    path, _ = builder.rule_path(builder.REGIONAL_PIT)
    rule = synthetic_parameter("rate", {"effective_from": "2025-01-01", "formula": "1"})
    rule["source"] = "CIR 1992 article 464/1 and special financing law article 5/2"
    if scope == "rule":
        rule["metadata"] = {
            "proof": {
                "atoms": [
                    {
                        "path": "versions[0].formula",
                        "source": {"corpus_citation_path": locator},
                    }
                ]
            }
        }
    module = yaml.safe_load(synthetic_module(rule, corpus=locator))
    module["module"]["summary"] = "Special financing law 16 January 1989 article\n5/2."
    rulespec = tmp_path / "rulespec"
    commit_fixture(rulespec, {path: yaml.safe_dump(module)})

    assert builder.legal_proof(
        builder.Snapshot(rulespec), path, rule, 0, date(2025, 1, 1)
    ) == [{"article": "5/2", "corpus_citation_path": locator, "citation_scope": scope}]
    literal_dash = "be/example/statute/article/5-2"
    assert (
        builder.citation(literal_dash, scope, reference="Article 5-2")["article"]
        == "5-2"
    )


def test_birth_allowance_freeze_articles_belong_to_their_sources_and_rule(tmp_path):
    name = "belgium_family_benefits_birth_allowance_amount"
    freeze = "be-dg/statute/justel/decret-2018-04-23/2018202523/family-benefits-current/block-1"
    amendment = "be-dg/statute/moniteur/decret-2025-12-22/2026001207/program-decree-2025-ii-family-benefits/block-1"
    unknown = "be-dg/example/guidance/block-1"
    rule = synthetic_parameter(name, {"effective_from": "2025-01-01", "formula": "1"})
    rule["metadata"] = {
        "proof": {
            "atoms": [
                {
                    "path": "versions[0].formula",
                    "source": {"corpus_citation_path": corpus},
                }
                for corpus in (amendment, freeze, unknown)
            ]
        }
    }
    (row,) = synthetic_parameter_rows(tmp_path, rule, module=builder.BIRTH)
    assert {
        proof["corpus_citation_path"]: proof["article"]
        for proof in row["axiom"]["proof"]
        if proof["citation_scope"] == "rule"
    } == {freeze: "117.3", amendment: "17", unknown: None}
    for corpus in (freeze, amendment):
        assert builder.citation(corpus, "rule", "unrelated_rule")["article"] is None


def test_birth_allowance_region_conversion_matches_both_suite_routes():
    policy = next(p for p in document()["policies"] if p["policy"] == "bchba_be")
    row = next(r for r in policy["rows"] if r["euromod"]["identifier"] == "drgn1")
    codes = {int(code) for code in re.findall(r"\((\d+)\)", row["conversion"])}
    cases = be_family_birth_allowance_cases()
    euromod_codes = {
        person["drgn1"] for case in cases for person in case.metadata["euromod_inputs"]
    }
    input_name = f"{builder.BIRTH}#input.{row['axiom']['input']}"
    axiom_codes = {case.metadata["axiom_inputs"][input_name] for case in cases}
    assert codes == euromod_codes == axiom_codes


def test_supplied_inputs_record_direction_and_post_uprating_conversion():
    shared = {
        ("bchba_be", "dag"),
        ("bchba_be", "drgn1"),
        ("bed_be", "drgn1"),
        ("tprhm_be", "khooo"),
        ("tscpe_be", "poa"),
    }
    seen_shared = set()
    replacement = {}
    for policy in document()["policies"]:
        for row in policy["rows"]:
            if row["kind"] != "supplied_input":
                assert "input_direction" not in row
                continue
            key = (policy["policy"], row["euromod"]["identifier"])
            if key in shared:
                assert row["input_direction"] == "shared_scenario_input"
                seen_shared.add(key)
            else:
                assert row["input_direction"] == "euromod_readback"
            if key in {("tinna_be", "bun"), ("tinna_be", "bhl")}:
                replacement[key[1]] = row["conversion"]
    assert seen_shared == shared
    assert replacement == {
        "bun": "Use the post-uprating EUROMOD input value, annualized.",
        "bhl": "Use the post-uprating EUROMOD input value, annualized.",
    }


def test_leave_pay_bridges_divide_annualized_employment_input_readback():
    conversions = {
        policy["policy"]: row["conversion"]
        for policy in document()["policies"]
        if policy["policy"] in {"bmact_be", "bpact_be"}
        for row in policy["rows"]
        if row["kind"] == "supplied_input" and row["euromod"]["identifier"] == "yem"
    }
    assert conversions == dict.fromkeys(
        ("bmact_be", "bpact_be"),
        "Divide the annualized EUROMOD input readback by 312 working days.",
    )


def test_multi_article_pages_resolve_by_rule_without_page_defaults():
    page_181 = f"{builder.CIR}/page-181"
    page_687 = f"{builder.CIR}/page-687"
    known = {
        (page_181, "belgium_pit_article_130_first_bracket_rate"): "130",
        (page_181, "belgium_pit_base_tax_free_amount"): "131",
        (page_687, "belgium_pit_local_additions_base_state_plus_regional"): "466",
        (
            page_687,
            "belgium_pit_pilot_article_468_agglomeration_additional_tax_rate_cap",
        ): "468",
    }
    for (path, name), article in known.items():
        assert builder.citation(path, "rule", name)["article"] == article
    for path in (page_181, page_687):
        assert builder.citation(path, "rule", "unrelated_rule")["article"] is None
        assert builder.citation(path, "module")["article"] is None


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


def test_tin_s_requires_registered_owner():
    oracle = builder.Snapshot(ROOT)
    policies = {
        policy["oracle_policy_name"]: policy
        for policy in oracle.yaml(builder.UNIVERSE)["policies"]
        if policy["in_scope"]
    }
    owner = policies["tinna_be"]
    outputs = list(owner["output_vars"])
    outputs.remove("tin_s")
    policies["tinna_be"] = {**owner, "output_vars": outputs}

    with pytest.raises(ValueError, match="Missing registered output: tinna_be/tin_s"):
        list(builder.binding_output_rows(oracle, policies))


@pytest.mark.parametrize(
    "override", ["$synthetic_rate", "$synthetic_rate@group=1"], ids=["bare", "grouped"]
)
def test_study_override_anchors_follow_cli_grammar(tmp_path, override):
    oracle = tmp_path / "oracle"
    path = builder.STUDY_COMPARISON
    commit_fixture(
        oracle,
        {path: f"runner:\n  parameters:\n    euromod_constant_overrides: {override}\n"},
    )
    binding = builder.parameter("bed_be", None, "$synthetic_rate", source=path)

    if "=" in override:
        assert builder.oracle_evidence(builder.Snapshot(oracle), binding) == {
            "identifier": f"{path}:3"
        }
    else:
        with pytest.raises(ValueError, match="must be name=value pairs"):
            builder.oracle_evidence(builder.Snapshot(oracle), binding)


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
            binding.source: """\
def _single_worker_pit_case():
    return {"different": 1}

def _single_worker_forfait_case():
    return {"yem": 2}
""",
        },
    )
    with pytest.raises(ValueError, match="cannot find.*yem"):
        builder.oracle_evidence(builder.Snapshot(oracle), binding)


@pytest.mark.parametrize("decoy", ['# {"yem": 1}', """'{"yem": 1}'"""])
def test_executable_anchor_ignores_comments_and_prose(tmp_path, decoy):
    binding = next(
        item
        for item in builder.EXTRA_BINDINGS
        if item.policy == "tinna_be" and item.identifier == "yem"
    )
    oracle = tmp_path / "oracle"
    commit_fixture(
        oracle,
        {
            "axiom_oracles/suites/be_worker.py": (
                f"def _single_worker_pit_case():\n    {decoy}\n"
                '    return {"yem_copy": 1}\n'
            )
        },
    )
    with pytest.raises(ValueError, match="cannot find.*yem"):
        builder.oracle_evidence(builder.Snapshot(oracle), binding)


@pytest.mark.parametrize(
    ("bridge_entry", "diagnostic"),
    [
        pytest.param("", '    diagnostics = {"yem": None}\n', id="unrelated-dict"),
        pytest.param(
            '                "yem": [WORK_BONUS_REFERENCE_INPUT],\n',
            "",
            id="wrong-destination",
        ),
    ],
)
def test_executable_anchor_requires_bridge_to_rulespec_input(
    tmp_path, bridge_entry, diagnostic
):
    binding = next(
        item
        for item in builder.EXTRA_BINDINGS
        if item.policy == "tinna_be" and item.identifier == "yem"
    )
    snapshot = builder.Snapshot(ROOT)
    lines = snapshot.read(binding.source).splitlines(keepends=True)
    function = snapshot.functions(binding.source)[binding.source_function]
    start, end = function.lineno - 1, function.end_lineno
    worker = "".join(lines[start:end])
    original_entry = '                "yem": [remuneration_input],\n'
    assert worker.count(original_entry) == 1
    mutated_worker = worker.replace(original_entry, bridge_entry)
    lines[start:end] = mutated_worker.splitlines(keepends=True)
    lines.insert(start + 1, diagnostic)
    oracle = tmp_path / "oracle"
    commit_fixture(oracle, {binding.source: "".join(lines)})

    with pytest.raises(ValueError, match="cannot find.*yem"):
        builder.oracle_evidence(builder.Snapshot(oracle), binding)


def synthetic_suite(tmp_path, source, *changes):
    """Commit one suite with passages replaced, in its own Git snapshot."""
    worker = "axiom_oracles/suites/be_worker.py"
    files = {
        path: (ROOT / path).read_text(encoding="utf-8") for path in (worker, source)
    }
    for old, new in changes:
        assert files[source].count(old) == 1
        files[source] = files[source].replace(old, new)
    oracle = tmp_path / "oracle"
    commit_fixture(oracle, files)
    return builder.Snapshot(oracle)


def maternity_binding():
    return next(
        item
        for item in builder.EXTRA_BINDINGS
        if item.policy == "bmact_be" and item.identifier == "yem"
    )


CONDITIONAL_APPEND = """\
    if not apply_daily_cap:
        bridge_inputs.append(capped_daily_input)
"""
MATERNITY_INPUTS = "    bridge_inputs = [uncapped_daily_input]\n" + CONDITIONAL_APPEND


@pytest.mark.parametrize(
    "change",
    [
        "    bridge_inputs[0] = capped_daily_input\n",
        "    bridge_inputs.clear()\n",
        "    if apply_daily_cap:\n        bridge_inputs.clear()\n",
        "    if bridge_inputs.clear():\n        pass\n",
        "    if apply_daily_cap:\n        bridge_inputs = [capped_daily_input]\n",
        "    bridge_inputs.append(bridge_inputs.pop(0) and capped_daily_input)\n",
        "    alias = bridge_inputs\n    alias.clear()\n",
        "    for _ in range(1):\n        bridge_inputs.pop(0)\n",
        "    if apply_daily_cap:\n        return None\n",
        "    match [capped_daily_input]:\n        case bridge_inputs:\n            pass\n",
        "    try:\n        pass\n    except ValueError as bridge_inputs:\n        pass\n",
        "    import os as bridge_inputs\n",
        "    def bridge_inputs(): pass\n",
        "    match 1:\n        case uncapped_daily_input:\n            pass\n",
    ],
    ids=[
        "reassigned-item",
        "cleared",
        "cleared-in-branch",
        "cleared-in-test",
        "replaced-in-branch",
        "popped-in-append",
        "alias",
        "loop",
        "early-return",
        "match-capture",
        "except-as",
        "import-as",
        "def",
        "captured-input-name",
    ],
)
def test_bridge_inputs_overwritten_before_the_return_are_refused(tmp_path, change):
    binding = maternity_binding()
    oracle = synthetic_suite(
        tmp_path, binding.source, (CONDITIONAL_APPEND, CONDITIONAL_APPEND + change)
    )
    with pytest.raises(ValueError, match="cannot find bridge 'yem'"):
        builder.oracle_evidence(oracle, binding)


@pytest.mark.parametrize(
    "inputs",
    [
        # The closure can clear the list without naming it at the call.
        """\
    def clear():
        bridge_inputs.clear()
    bridge_inputs = [uncapped_daily_input]
    clear()
""",
        # The appended name no longer holds the uncapped input.
        """\
    bridge_inputs = []
    if apply_daily_cap:
        uncapped_daily_input = capped_daily_input
        bridge_inputs.append(uncapped_daily_input)
    else:
        bridge_inputs.append(uncapped_daily_input)
""",
        "    bridge_inputs = [uncapped_daily_input]; bridge_inputs = []\n",
        """\
    uncapped_daily_input = uncapped_daily_input
    bridge_inputs = [uncapped_daily_input]
""",
        # Only one branch supplies the uncapped input.
        """\
    bridge_inputs = [capped_daily_input]
    if not apply_daily_cap:
        bridge_inputs.append(uncapped_daily_input)
""",
    ],
    ids=["closure", "rebound-name", "same-line", "self-assigned", "one-branch"],
)
def test_bridge_inputs_that_may_miss_the_destination_are_refused(tmp_path, inputs):
    binding = maternity_binding()
    oracle = synthetic_suite(tmp_path, binding.source, (MATERNITY_INPUTS, inputs))
    with pytest.raises(ValueError, match="cannot find bridge 'yem'"):
        builder.oracle_evidence(oracle, binding)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (
            '                    "inputs": bridge_inputs,\n',
            '                    "inputs": bridge_inputs,\n'
            '                    "cleared": bridge_inputs.clear(),\n',
        ),
        (
            '                    "inputs": bridge_inputs,\n',
            '                    **{"inputs": [capped_daily_input]},\n'
            '                    "input": [uncapped_daily_input],\n',
        ),
        (
            '                    "inputs": bridge_inputs,\n',
            "                    INPUTS: [capped_daily_input],\n"
            '                    "input": [uncapped_daily_input],\n',
        ),
        (
            """\
            EUROMOD_TO_AXIOM_INPUT_BRIDGE: {
                "yem": {
                    "inputs": bridge_inputs,
                    "divide_by": DAILY_WORKING_DAY_DENOMINATOR,
                },
            },
""",
            "            EUROMOD_TO_AXIOM_INPUT_BRIDGE: bridge,\n"
            '            "later": bridge_inputs,\n',
        ),
    ],
    ids=[
        "cleared-in-return",
        "unpacked-inputs",
        "constant-key",
        "captured-before-rebinding",
    ],
)
def test_bridge_inputs_are_read_as_the_return_submits_them(tmp_path, old, new):
    binding = maternity_binding()
    inputs = MATERNITY_INPUTS
    module_start = "from __future__ import annotations\n"
    if "bridge," in new:
        inputs = """\
    bridge_inputs = [capped_daily_input]
    bridge = {"yem": {"inputs": bridge_inputs}}
    bridge_inputs = [uncapped_daily_input]
"""
    oracle = synthetic_suite(
        tmp_path,
        binding.source,
        (old, new),
        (MATERNITY_INPUTS, inputs),
        (module_start, module_start + 'INPUTS = "inputs"\n'),
    )
    with pytest.raises(ValueError, match="cannot find bridge 'yem'"):
        builder.oracle_evidence(oracle, binding)


def test_bridge_inputs_appended_in_every_branch_are_cited(tmp_path):
    binding = maternity_binding()
    inputs = """\
    bridge_inputs = []
    if apply_daily_cap:
        bridge_inputs.append(uncapped_daily_input)
    else:
        bridge_inputs.append(capped_daily_input)
        bridge_inputs.append(uncapped_daily_input)
"""
    oracle = synthetic_suite(tmp_path, binding.source, (MATERNITY_INPUTS, inputs))
    path, number = builder.oracle_evidence(oracle, binding)["identifier"].split(":")
    assert '"yem"' in oracle.read(path).splitlines()[int(number) - 1]


@pytest.mark.parametrize(
    "change",
    [
        '    bridge["moved"] = bridge.pop("bun")\n',
        '    if bridge.pop("bun"):\n        pass\n',
        '    bridge[fixture_name] = "unknown"\n',
        "    if wage:\n        bridge.clear()\n",
        "    if wage:\n        bridge = {**bridge_overrides}\n",
    ],
    ids=[
        "popped-in-assignment",
        "popped-in-test",
        "unknown-key",
        "cleared",
        "unpacked",
    ],
)
def test_bridge_entry_removed_before_the_return_is_refused(tmp_path, change):
    binding = next(
        item
        for item in builder.EXTRA_BINDINGS
        if item.source_function == "_replacement_income_pit_case"
        and item.identifier == "bun"
    )
    branch = """\
        bridge["bhl"] = _person_record_bridge(sickness_input)
        reduction_output = Concepts.BE_REPLACEMENT_SICKNESS_INVALIDITY_REDUCTION
"""
    oracle = synthetic_suite(tmp_path, binding.source, (branch, branch + change))
    with pytest.raises(ValueError, match="cannot find bridge 'bun'"):
        builder.oracle_evidence(oracle, binding)


@pytest.mark.parametrize(
    "replacement",
    [
        '        "diagnostic": {"drgn1": region},\n',
        '        "drgn1": region,\n        **{"drgn1": 0},\n',
    ],
    ids=["nested", "overwritten"],
)
def test_shared_input_must_be_a_key_of_the_submitted_row(tmp_path, replacement):
    binding = next(
        item
        for item in builder.EXTRA_BINDINGS
        if item.policy == "bchba_be" and item.identifier == "drgn1"
    )
    entry = '        "drgn1": region,\n'
    oracle = synthetic_suite(tmp_path, binding.source, (entry, replacement))
    with pytest.raises(ValueError, match="cannot find input 'drgn1'"):
        builder.oracle_evidence(oracle, binding)


@pytest.mark.parametrize(
    "ending",
    [
        '    return [{"diagnostic": row} for row in rows]\n',
        '    for row in rows:\n        row["drgn1"] = 0\n    return rows\n',
        "    build = _euromod_person_row\n    return rows\n",
        '    return [{"other": _euromod_person_row(1)}]\n',
        '    rows.append({"other": _euromod_person_row(1)})\n    return rows\n',
    ],
    ids=["nested", "overwritten", "alias", "nested-call", "nested-append"],
)
def test_built_rows_must_be_returned_as_built(tmp_path, ending):
    binding = next(
        item
        for item in builder.EXTRA_BINDINGS
        if item.policy == "bchba_be" and item.identifier == "drgn1"
    )
    built = "            mother_id=mother_id,\n        )\n    )\n"
    oracle = synthetic_suite(
        tmp_path, binding.source, (built + "    return rows\n", built + ending)
    )
    with pytest.raises(ValueError, match="cannot find input 'drgn1'"):
        builder.oracle_evidence(oracle, binding)


@pytest.mark.parametrize(
    ("caller", "cited"),
    [
        ("    rows = [_euromod_person_row(1)]\n    return [{}]\n", False),
        ("    return []\n", False),
        ("    return [_euromod_person_row(1)]\n", True),
        ("    rows: list = [_euromod_person_row(1)]\n    return rows\n", True),
    ],
    ids=["not-returned", "not-called", "returned-directly", "annotated"],
)
def test_built_rows_must_be_returned_at_least_once(tmp_path, caller, cited):
    binding = next(
        item
        for item in builder.EXTRA_BINDINGS
        if item.policy == "bchba_be" and item.identifier == "drgn1"
    )
    source = 'def _euromod_person_row(region):\n    return {"drgn1": region}\n'
    oracle = tmp_path / "oracle"
    commit_fixture(oracle, {binding.source: f"{source}def rows():\n{caller}"})
    if cited:
        assert builder.oracle_evidence(builder.Snapshot(oracle), binding) == {
            "identifier": f"{binding.source}:2"
        }
    else:
        with pytest.raises(ValueError, match="cannot find input 'drgn1'"):
            builder.oracle_evidence(builder.Snapshot(oracle), binding)


def test_bare_annotation_before_a_named_bridge_is_followed(tmp_path):
    binding = next(
        item
        for item in builder.EXTRA_BINDINGS
        if item.source_function == "_replacement_income_pit_case"
        and item.identifier == "bun"
    )
    old = """\
    bridge: dict[str, object] = {
        "yem": _person_record_bridge(remuneration_input),
        "yemeq_s": _person_record_bridge(WORK_BONUS_REFERENCE_INPUT),
    }
    if unemployment_benefit:
"""
    new = old.replace("] = {", "]\n    bridge = {")
    oracle = synthetic_suite(tmp_path, binding.source, (old, new))
    path, number = builder.oracle_evidence(oracle, binding)["identifier"].split(":")
    assert 'bridge["bun"]' in oracle.read(path).splitlines()[int(number) - 1]


@pytest.mark.parametrize(
    "body",
    [
        'return [{"drgn1": region}, {"other": {"drgn1": region}}]',
        'if region:\n        return {}\n    return {"drgn1": region}',
        'return {"drgn1": region}\n    return {}',
        "return []",
    ],
    ids=["one-row-of-two", "early-return", "two-returns", "no-rows"],
)
def test_shared_input_must_be_in_every_returned_row(tmp_path, body):
    binding = next(
        item
        for item in builder.EXTRA_BINDINGS
        if item.policy == "bed_be" and item.identifier == "drgn1"
    )
    oracle = tmp_path / "oracle"
    source = f"def {binding.source_function}(region):\n    {body}\n"
    commit_fixture(oracle, {binding.source: source})
    with pytest.raises(ValueError, match="cannot find input 'drgn1'"):
        builder.oracle_evidence(builder.Snapshot(oracle), binding)


@pytest.mark.parametrize(
    ("scalar", "line"),
    [
        (">-\n      $other=$synthetic_rate,\n      $synthetic_rate@group=1", 5),
        (">- # $synthetic_rate=0,\n      $synthetic_rate@group=1", 4),
        ("'$other=$synthetic_rate,\n      $synthetic_rate = 1'", 4),
        ("$other=$synthetic_rate,\n      $synthetic_rate@group=1", 4),
        ("$synthetic_rate@a=1,\n      $synthetic_rate@b=1", 3),
    ],
    ids=["folded", "header-comment", "quoted", "plain", "two-groups"],
)
def test_study_override_cites_the_line_of_the_assigned_name(tmp_path, scalar, line):
    oracle = tmp_path / "oracle"
    path = builder.STUDY_COMPARISON
    text = f"runner:\n  parameters:\n    euromod_constant_overrides: {scalar}\n"
    commit_fixture(oracle, {path: text})
    binding = builder.parameter("bed_be", None, "$synthetic_rate", source=path)
    assert builder.oracle_evidence(builder.Snapshot(oracle), binding) == {
        "identifier": f"{path}:{line}"
    }


@pytest.mark.parametrize(
    ("scalar", "message"),
    [
        ('"$other=$synthetic_rate,\\x24synthetic_rate=1"', "cannot locate"),
        ("$other=$synthetic_rate", "missing override"),
        ("$synthetic_rate=1,$synthetic_rate=2", "repeated override"),
        (
            "$synthetic_rate=1\n    euromod_constant_overrides: $synthetic_rate=2",
            "Repeated YAML key",
        ),
    ],
    ids=["escaped-name", "only-a-value", "repeated-name", "repeated-key"],
)
def test_study_override_without_a_readable_name_is_refused(tmp_path, scalar, message):
    oracle = tmp_path / "oracle"
    path = builder.STUDY_COMPARISON
    text = f"runner:\n  parameters:\n    euromod_constant_overrides: {scalar}\n"
    commit_fixture(oracle, {path: text})
    binding = builder.parameter("bed_be", None, "$synthetic_rate", source=path)
    with pytest.raises(ValueError, match=message):
        builder.oracle_evidence(builder.Snapshot(oracle), binding)


def test_issue_anchor_uses_exact_parameter_key_in_the_observed_fields(tmp_path):
    identifier = "tscer_CompLess20_rate"
    binding = builder.parameter("tscer_be", "be:example#rate", identifier)
    oracle = tmp_path / "oracle"
    ledger = json.dumps(
        {
            "entries": [
                {"id": "other", "summary": f"{identifier}_copy"},
                {
                    "id": "euromod-be-2025-employer-ssc-company-closing-fund-rates",
                    "summary": f"A prose reference to {identifier}",
                    "statutory_evidence": {
                        "euromod_xml_observed_parameters": {
                            f"{identifier}_copy": "0%",
                            identifier: "1%",
                        }
                    },
                },
            ]
        },
        indent=2,
    )
    commit_fixture(oracle, {builder.ISSUES: ledger})
    evidence = builder.oracle_evidence(builder.Snapshot(oracle), binding)
    number = int(evidence["identifier"].rsplit(":", 1)[1])
    assert ledger.splitlines()[number - 1].strip() == f'"{identifier}": "1%"'


def test_policy_prose_anchor_records_its_scope(tmp_path):
    identifier = "$tinfe_ChildRed_Amt"
    binding = builder.parameter("tinfe_be", None, identifier, source=builder.UNIVERSE)
    oracle = tmp_path / "oracle"
    commit_fixture(
        oracle,
        {
            builder.UNIVERSE: f"""\
policies:
  - id: be:tinfe_be
    oracle_policy_name: tinfe_be
    unrelated: {identifier}
    note: Synthetic mention of {identifier}
"""
        },
    )
    assert builder.oracle_evidence(builder.Snapshot(oracle), binding) == {
        "identifier": f"{builder.UNIVERSE}:5",
        "identifier_scope": "policy_note",
    }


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
