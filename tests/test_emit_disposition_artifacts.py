from __future__ import annotations

import importlib.util
import json
from pathlib import Path


def _load_module():
    path = (
        Path(__file__).parents[1]
        / "scripts"
        / "emit_disposition_artifacts.py"
    )
    spec = importlib.util.spec_from_file_location(
        "emit_disposition_artifacts", path
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _write_disposition(root: Path, suite: str, *, mechanism: str) -> None:
    (root / f"{suite}.yaml").write_text(
        f"""\
schema: axiom_oracles.dispositions.v1
suite: {suite}
updated: "2026-07-27"
entries:
  - id: {suite}-case
    concept: benefit
    kind: amount_difference
    case_selector:
      case_ids: [case-1]
    disposition: bridge_artifact
    evidence:
      mechanism: {mechanism}
      arithmetic:
        - expression: 1 + 1
          equals: 2
"""
    )


def _isolated_module(tmp_path: Path, monkeypatch):
    module = _load_module()
    dispositions = tmp_path / "dispositions"
    output = tmp_path / "served"
    dispositions.mkdir()
    monkeypatch.setattr(module, "DISPOSITIONS", dispositions)
    monkeypatch.setattr(module, "OUT", output)
    return module, dispositions, output


def test_named_emit_and_check_are_targeted_and_exact(
    tmp_path, monkeypatch, capsys
):
    module, dispositions, output = _isolated_module(tmp_path, monkeypatch)
    _write_disposition(dispositions, "suite-a", mechanism="first")
    _write_disposition(dispositions, "suite-b", mechanism="second")

    assert module.main(["suite-a"]) == 0
    target = output / "suite-a.json"
    original = target.read_text()
    assert not (output / "suite-b.json").exists()
    assert json.loads(original) == {
        "suite": "suite-a",
        "updated": "2026-07-27",
        "entries": [
            {
                "id": "suite-a-case",
                "concept": "benefit",
                "kind": "amount_difference",
                "disposition": "bridge_artifact",
                "mechanism": "first",
                "cases": ["case-1"],
                "arithmetic": [{"expression": "1 + 1", "equals": 2}],
                "linked_issue": None,
            }
        ],
    }

    assert module.main(["--check", "suite-a"]) == 0
    assert target.read_text() == original
    assert "exact YAML parity" in capsys.readouterr().out


def test_check_rejects_semantically_equal_but_noncanonical_json(
    tmp_path, monkeypatch, capsys
):
    module, dispositions, output = _isolated_module(tmp_path, monkeypatch)
    _write_disposition(dispositions, "suite-a", mechanism="first")
    assert module.main(["suite-a"]) == 0
    target = output / "suite-a.json"
    target.write_text(json.dumps(json.loads(target.read_text())))
    stale = target.read_text()

    assert module.main(["--check", "suite-a"]) == 1
    assert target.read_text() == stale
    error = capsys.readouterr().err
    assert "suite-a" in error
    assert "is stale" in error


def test_check_fails_closed_for_missing_and_unknown_suites(
    tmp_path, monkeypatch, capsys
):
    module, dispositions, output = _isolated_module(tmp_path, monkeypatch)
    _write_disposition(dispositions, "suite-a", mechanism="first")

    assert module.main(["--check", "suite-a"]) == 1
    assert not output.exists()
    missing_error = capsys.readouterr().err
    assert "suite-a" in missing_error
    assert "is missing" in missing_error

    assert module.main(["--check", "unknown-suite"]) == 1
    unknown_error = capsys.readouterr().err
    assert "unknown-suite: no dispositions/unknown-suite.yaml" in unknown_error


def test_invalid_suite_slug_cannot_escape_dispositions_directory(
    tmp_path, monkeypatch, capsys
):
    module, _, output = _isolated_module(tmp_path, monkeypatch)

    assert module.main(["--check", "../outside"]) == 1
    assert not output.exists()
    assert "invalid suite slug '../outside'" in capsys.readouterr().err


def test_display_block_ships_only_when_the_entry_sets_it(
    tmp_path, monkeypatch
):
    module, dispositions, output = _isolated_module(tmp_path, monkeypatch)
    _write_disposition(dispositions, "suite-a", mechanism="first")
    _write_disposition(dispositions, "suite-b", mechanism="second")
    labelled = dispositions / "suite-b.yaml"
    labelled.write_text(
        labelled.read_text().replace(
            "    disposition: bridge_artifact\n",
            "    disposition: bridge_artifact\n"
            "    display:\n"
            "      title: Plain title\n"
            "      cause: comparison_setup\n",
        )
    )

    assert module.main([]) == 0
    plain = json.loads((output / "suite-a.json").read_text())
    shown = json.loads((output / "suite-b.json").read_text())
    assert "display" not in plain["entries"][0]
    assert shown["entries"][0]["display"] == {
        "title": "Plain title",
        "cause": "comparison_setup",
    }
    assert module.main(["--check"]) == 0


# --- Record-level rule (axiom_oracles/comparison/record_level.py) ----------------


def _cases(output: Path, suite: str) -> list:
    return [entry["cases"] for entry in json.loads((output / f"{suite}.json").read_text())["entries"]]


def test_a_withheld_suites_mirror_ships_no_case_selectors(tmp_path, monkeypatch):
    """Its name, its config or a selected case id marks the suite; aggregates stay."""
    module, dispositions, output = _isolated_module(tmp_path, monkeypatch)
    comparisons = tmp_path / "comparisons"
    comparisons.mkdir()
    monkeypatch.setattr(module, "COMPARISONS", comparisons)
    # A neutral name whose own config runs over the enhanced FRS.
    (comparisons / "probe-config.yaml").write_text(
        "name: probe-config\npopulation: enhanced-frs\nrunner:\n  type: x\n"
    )
    # A config naming the suite through its dashboard block.
    (comparisons / "probe-runner.yaml").write_text(
        "name: probe-runner\nrunner:\n  type: axiom-encode-uk-efrs-compare\n"
        "dashboard:\n  suite: probe-dashboard\n"
    )
    for suite in ("probe-efrs", "probe-config", "probe-dashboard", "probe-ids", "probe-ecps"):
        _write_disposition(dispositions, suite, mechanism="probe")
    ids = dispositions / "probe-ids.yaml"
    ids.write_text(ids.read_text().replace("case_ids: [case-1]", "case_ids: [uk-efrs-person_1]"))

    assert module.main([]) == 0

    for suite in ("probe-efrs", "probe-config", "probe-dashboard", "probe-ids"):
        assert _cases(output, suite) == [[]], suite
        entry = json.loads((output / f"{suite}.json").read_text())["entries"][0]
        assert entry["mechanism"] == "probe"
        assert entry["arithmetic"] == [{"expression": "1 + 1", "equals": 2}]
    assert "uk-efrs-" not in (output / "probe-ids.json").read_text()
    # A published suite keeps its selectors.
    assert _cases(output, "probe-ecps") == [["case-1"]]
    assert module.main(["--check"]) == 0


def test_committed_withheld_mirror_is_emitted_without_selectors():
    module = _load_module()
    assert module.suite_withholds_records("uk-tax-benefits-efrs", [])
    assert not module.suite_withholds_records("al-snap-ecps", [])
