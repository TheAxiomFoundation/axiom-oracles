import importlib
import json

import pytest
from click.testing import CliRunner

from axiom_oracles.adapters.policyengine.runner import (
    PolicyEngineResults,
    PolicyEngineRunner,
    _batch_error_message,
)
from axiom_oracles.comparison.mappings import ProgramMapping
from axiom_oracles.core.case import Case, Entity
from axiom_oracles.core.results import EngineResult


def test_batch_failures_are_reported_per_run(monkeypatch, caplog):
    runner = PolicyEngineRunner(batch_size=2)
    cases = [Case(f"private-{i}", "2026", facts={"marker": "secret"}) for i in range(3)]
    attempts = []

    def fail(batch, variables):
        attempts.append(len(batch))
        raise ValueError(f"bad input {batch[0].case_id} {batch[0].facts['marker']}")

    def single(case, variables):
        return EngineResult("policyengine", case.case_id, {"income_tax": 1})

    monkeypatch.setattr(runner, "_run_case_batch_once", fail)
    monkeypatch.setattr(runner, "run_case", single)
    results = runner.run_cases(cases, ["income_tax"])
    assert attempts == [2, 1, 1, 1]
    assert results == [single(case, []) for case in cases]
    assert len(caplog.messages) == 4
    assert all("ValueError: bad input" in message for message in caplog.messages)
    assert "private-" not in caplog.text and "secret" not in caplog.text
    assert results.batch_failures == 4

    attempts.clear()

    def succeed(batch, variables):
        attempts.append(len(batch))
        return [single(case, variables) for case in batch]

    monkeypatch.setattr(runner, "_run_case_batch_once", succeed)
    assert runner.run_cases(cases, ["income_tax"]).batch_failures == 0
    assert attempts == [2, 1]
    assert runner.run_cases([]).batch_failures == 0
    assert results.batch_failures == 4
    assert type(results)(list(results)).batch_failures == 0


def test_runtime_error_logged_and_propagated(monkeypatch, caplog):
    def fail(batch, variables):
        raise RuntimeError("projection unavailable")

    runner = PolicyEngineRunner()
    monkeypatch.setattr(runner, "_run_case_batch_once", fail)
    with pytest.raises(RuntimeError, match="projection unavailable"):
        runner.run_cases([Case("private", "2026")], ["income_tax"])
    assert len(caplog.messages) == 1
    assert "RuntimeError: projection unavailable" in caplog.text


@pytest.mark.parametrize(
    "facts, message, expected",
    [
        # A short value is hidden as a whole word and leaves other words alone.
        ({"a": 1, "b": "a"}, "shapes (10,1) at a variable", "shapes (10,[redacted]) at [redacted] variable"),
        ({"a": True}, "True is not a period", "True is not a period"),
        # One pass: no value is searched for inside an earlier replacement.
        ({"a": "red", "b": "salary-77"}, "red salary-77", "[redacted] [redacted]"),
        ({"a": 51234}, "bad pay=51234.0", "bad pay=[redacted].0"),
    ],
)
def test_redaction_keeps_the_error_readable(facts, message, expected):
    case = Case("private", "2026", facts=facts)
    assert _batch_error_message(ValueError(message), [case]) == expected


def test_redaction_covers_the_whole_case_and_logs_one_line():
    # Each value begins the next one, so the longest has to be hidden first.
    nested = [("1234567890" * 4)[:length] for length in range(4, 41)]
    case = Case(
        "private",
        "2026",
        facts={"pay": nested},
        metadata={"source": {"row": "row-77"}},
        entities=(Entity("member-9", "person", {"wages": 61234.5}),),
    )
    error = ValueError(f"row-77 member-9 61234.5 {nested[-1]}\nsecond line")
    assert _batch_error_message(error, [case]) == " ".join(["[redacted]"] * 4)


def test_an_unprintable_error_still_falls_back_to_single_cases(monkeypatch, caplog):
    class Unprintable(Exception):
        def __str__(self):
            raise ValueError("no text")

    def fail(batch, variables):
        raise Unprintable

    runner = PolicyEngineRunner()
    result = EngineResult("policyengine", "private", {"income_tax": 1})
    monkeypatch.setattr(runner, "_run_case_batch_once", fail)
    monkeypatch.setattr(runner, "run_case", lambda case, variables: result)
    assert runner.run_cases([Case("private", "2026")], ["income_tax"]) == [result]
    assert "Unprintable: [unavailable]" in caplog.text


def _compare(monkeypatch, tmp_path, failures, *args, silent=()):
    """``compare --output`` with stub engines and one case per batch.

    ``failures`` counts each case's failed batches. Axiom leaves the ``silent``
    cases without a value.
    """
    cli = importlib.import_module("axiom_oracles.cli")
    cases = [Case(i, "2026") for i in range(len(failures))]
    mapping = ProgramMapping(
        standard="us:test#tax", description="Tax", category="tax", comparison="amount",
        tolerance=1, targets={"axiom": "tax", "policyengine": "tax"},
    )

    class Runner:
        def __init__(self, engine):
            self.engine = engine

        def run_cases(self, batch, variables):
            if self.engine == "axiom":
                return [
                    EngineResult(
                        "axiom", c.case_id, {}, undetermined={"tax": "left open"}
                    )
                    if c.case_id in silent
                    else EngineResult("axiom", c.case_id, {"tax": 1.0})
                    for c in batch
                ]
            results = PolicyEngineResults(
                EngineResult(self.engine, c.case_id, {"tax": 1.0}) for c in batch
            )
            results.batch_failures = sum(failures[c.case_id] for c in batch)
            return results

    monkeypatch.setattr(cli, "_load_population_cases", lambda **kwargs: cases)
    monkeypatch.setattr(cli, "_echo_resolved_axiom_composition", lambda *a: None)
    monkeypatch.setattr(cli, "comparable_mappings", lambda *a, **k: [mapping])
    monkeypatch.setattr(cli, "_prepare_cases_for_engines", lambda batch, *a, **k: batch)
    monkeypatch.setattr(cli, "_build_runner", lambda engine, *a, **k: Runner(engine))
    output = tmp_path / "report.json"
    run = CliRunner().invoke(cli.cli, [
        "compare", *args, "--output", str(output), "--comparison-batch-size", "1",
    ])
    assert run.exit_code == 0, run.output
    return json.loads(output.read_text())["summary"], run.output


@pytest.mark.parametrize("engines", [("axiom", "policyengine"), ("policyengine", "axiom")])
def test_the_report_counts_failed_batches_over_the_whole_run(monkeypatch, tmp_path, engines):
    summary, echoed = _compare(monkeypatch, tmp_path, [3, 0, 2], *engines)
    assert summary["batch_failures_by_engine"] == {"policyengine": 5}
    assert "Failed policyengine batches, re-run in smaller pieces: 5" in echoed


def test_a_run_without_failed_batches_keeps_its_report_shape(monkeypatch, tmp_path):
    summary, echoed = _compare(monkeypatch, tmp_path, [0], "axiom", "policyengine")
    assert "batch_failures_by_engine" not in summary
    assert "re-run in smaller pieces" not in echoed


@pytest.mark.parametrize("silent", [{1}, {1, 2}])
def test_failed_batches_and_missing_values_are_both_reported(
    monkeypatch, tmp_path, silent
):
    """Neither count may hide the other, in one run or in merged shards."""
    from scripts.merge_shard_reports import merge

    def report(*args):
        _, echoed = _compare(
            monkeypatch,
            tmp_path,
            [2, 0, 3, 0],
            "axiom",
            "policyengine",
            *args,
            silent=silent,
        )
        return json.loads((tmp_path / "report.json").read_text()), echoed

    whole, echoed = report()
    assert whole["summary"]["batch_failures_by_engine"] == {"policyengine": 5}
    assert whole["summary"]["undetermined_count"] == len(silent)
    assert {row["case_id"] for row in whole["undetermined"]} == silent
    assert (
        "Failed policyengine batches, re-run in smaller pieces: 5\n"
        f"Without a value: {len(silent)} output(s); the mismatch rows say why\n"
        "Mismatches:\n"
    ) in echoed

    # Only the first shard has failed batches; the second always lacks a value.
    shards = [report("--case-shard", f"{index}/2")[0] for index in range(2)]
    assert "batch_failures_by_engine" not in shards[1]["summary"]
    for order in (shards, shards[::-1]):
        merged = merge(order)
        for key in ("batch_failures_by_engine", "undetermined_count", "mismatch_count"):
            assert merged["summary"][key] == whole["summary"][key]
        assert {row["case_id"] for row in merged["undetermined"]} == silent
