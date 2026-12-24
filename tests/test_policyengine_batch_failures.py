import pytest

from axiom_oracles.adapters.policyengine.runner import PolicyEngineRunner
from axiom_oracles.core.case import Case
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
