"""Exercise the mutation audit and CLI with a synthetic comparison."""

import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from axiom_oracles.equivalence import run
from axiom_oracles.equivalence.cli import equivalence
from axiom_oracles.equivalence.graph import evaluate, make, variable
from axiom_oracles.equivalence.rules import Case


def trial(tmp_path, monkeypatch, status, failures, *, stop_before=None, flags=()):
    pytest.importorskip("z3")
    pytest.importorskip("cvc5")
    from axiom_oracles.equivalence import solver

    x = variable("x")
    case = Case(
        "toy",
        1,
        {"x": {"sample": 4}},
        {},
        {},
        {"x": x},
        [make("gte", x, 0)],
        {},
        make("min", x, 1),
        make("min", x, 1 if status == "Same" else 2),
    )
    spec = {
        "artifact": "toy",
        "interval": {},
        "scope": "toy",
        "cases": [case.label],
        "axis": "case",
        "period": "2026",
        "gap": 1,
        "limits": {"axiom": 0, "policyengine": 1},
    }
    monkeypatch.setattr(run, "load", lambda _: spec)
    monkeypatch.setattr(run.Program, "read", lambda *_: None)
    monkeypatch.setattr(run, "digest", lambda _: "toy")
    monkeypatch.setattr(run, "version", lambda _: "toy")
    monkeypatch.setattr(run.subprocess, "check_output", lambda *a, **kw: "toy")
    monkeypatch.setattr(
        run, "model", lambda _: nullcontext(SimpleNamespace(variables={}))
    )
    monkeypatch.setattr(run, "bind", lambda *_: case)
    monkeypatch.setattr(case, "translate", lambda *_: case)

    def answers(rows, graph):
        return [evaluate(graph, env) for _, _, env in rows]

    def submit(fn, spec, rows, reads, formulas):
        if stop_before == "replay":
            raise SystemExit(9)
        graph = case.axiom if status == "Formula only" else case.policyengine
        return SimpleNamespace(result=lambda timeout=None: answers(rows, graph))

    def worker():
        if stop_before == "load":
            raise SystemExit(9)
        return nullcontext(
            (
                SimpleNamespace(submit=submit),
                SimpleNamespace(result=lambda timeout=None: 0),
            )
        )

    monkeypatch.setattr(run, "country_worker", worker)
    monkeypatch.setattr(run, "axiom_batch", lambda *a: answers(a[-1], case.axiom))
    monkeypatch.setattr(run, "pe_batch", lambda *a: answers(a[-1], case.policyengine))

    # The two comparison queries precede the two sites on each side.
    check = solver.check
    calls = []

    def interrupt(expr, timeout):
        calls.append(timeout)
        if len(calls) in failures:
            raise solver.Unknown("timeout")
        return check(expr, timeout)

    monkeypatch.setattr(solver, "check", interrupt)
    path = tmp_path / "report.json"
    cmd = ["run", "toy", "--engine", "toy", "--artifacts", "."]
    cmd += ["--rulespec", "0" * 40, "-o", str(path)]
    result = CliRunner().invoke(equivalence, cmd + ["--timeout-ms", "1000", *flags])
    return json.loads(path.read_text()), result, calls


@pytest.mark.parametrize("status", ["Same", "Different", "Formula only"])
def test_undecided_mutation_keeps_comparison_and_checks_rest(
    tmp_path, monkeypatch, status
):
    # A difference takes one more query, for an example with room to spare.
    more = int(status != "Same")
    failures = {3 + more, 4 + more}
    report, result, calls = trial(tmp_path, monkeypatch, status, failures)
    assert calls == [1000] * (3 + more) + [4000, 1000, 1000, 1000]
    assert report["status"] == report["comparison"]["status"] == status
    assert not report["ok"] and result.exit_code == 1
    assert report["audit"] == {"status": "incomplete", "undecided": 1}
    assert "audit incomplete (1 undecided)" in result.output
    plants = report["plants"]
    assert plants["checked"] == 4 and plants["detected"] == 3
    assert not plants["missed"]
    (site,) = plants["undecided"]
    assert (site["case"], site["side"], site["node"]) == ("toy", "axiom", 1)
    assert site["change"] and site["why"] == "timeout"


def test_successful_retry_completes_audit(tmp_path, monkeypatch):
    report, result, calls = trial(tmp_path, monkeypatch, "Same", {3})
    assert calls == [1000, 1000, 1000, 4000, 1000, 1000, 1000]
    assert report["status"] == "Same" and report["ok"] and result.exit_code == 0
    assert report["audit"] == {"status": "complete", "undecided": 0}
    assert not report["plants"]["undecided"]
    assert report["plants"]["detected"] == report["plants"]["checked"] == 4


def test_comparison_timeout_still_unknown(tmp_path, monkeypatch):
    report, result, calls = trial(tmp_path, monkeypatch, "Same", {2})
    assert calls == [1000, 1000]
    assert report["status"] == "Unknown" and not report["ok"]
    assert "timeout" in report["error"] and result.exit_code == 1
    assert "plants" not in report


@pytest.mark.parametrize("stage", ["load", "replay"])
def test_interruption_preserves_scoped_evidence(tmp_path, monkeypatch, stage):
    report, result, _ = trial(
        tmp_path, monkeypatch, "Different", set(), stop_before=stage
    )
    assert result.exit_code == 9
    assert report["status"] == "Unknown" and not report["ok"]
    assert "comparison" not in report and not report["witnesses"]
    assert report["queries"][-1]["z3"] == "sat"
    assert report["tests"]["axiom"]["count"] == report["tests"]["policyengine"]["count"]
    (example,) = report["scoped"]["witnesses"]
    assert (example["issue"], example["case"]) == ("outside", "toy")
    assert len(example["inputs"]["x"].split(".")[1]) == 2
    for side in run.SIDES:
        assert example[side] == example["formulas"][side]
    assert "reproduced" not in example
    assert ("country_load" in report["seconds"]) == (stage == "replay")


def test_scoped_run_stops_before_the_country_and_never_passes(tmp_path, monkeypatch):
    report, result, _ = trial(
        tmp_path, monkeypatch, "Same", set(), stop_before="load", flags=["--scoped"]
    )
    assert result.exit_code == 1 and not report["ok"]
    assert report["status"] == "Unknown" and "full replay" in report["error"]
    assert report["tests"] and "plants" not in report


def test_counts_only_prints_no_amounts(tmp_path, monkeypatch):
    shown = trial(tmp_path, monkeypatch, "Different", set())
    hidden = trial(tmp_path, monkeypatch, "Different", set(), flags=["--counts-only"])
    assert "$" in shown[1].output and "$" not in hidden[1].output
    assert "outside" in hidden[1].output
    # The solver may pick another household in the second run.
    assert all(report["witnesses"][0]["inputs"] for report, _, _ in (shown, hidden))


def test_counts_only_hides_the_household_in_an_error(tmp_path, monkeypatch):
    def broken(*args):
        raise ValueError("w0 axiom: 987.65 vs 1, {'wages': 4321}")

    monkeypatch.setattr(run, "scoped_comparison", broken)
    shown = trial(tmp_path, monkeypatch, "Same", set())
    hidden = trial(tmp_path, monkeypatch, "Same", set(), flags=["--counts-only"])
    assert "987.65" in shown[1].output and "4321" in shown[1].output
    assert "987.65" not in hidden[1].output and "4321" not in hidden[1].output
    assert "ValueError (scoped_comparison)" in hidden[1].output
    assert "987.65" in hidden[0]["error"] and hidden[0]["rulespec"] == "0" * 40


def test_failed_final_write_keeps_last_checkpoint(tmp_path, monkeypatch):
    path = tmp_path / "report.json"
    pending = {"status": "Unknown", "ok": False}

    def invalid_result(*args, checkpoint, scoped):
        checkpoint(pending)
        return {"ok": True, "invalid": float("nan")}

    monkeypatch.setattr(run, "run", invalid_result)
    cmd = ["run", "toy", "--engine", "toy", "--artifacts", "."]
    cmd += ["--rulespec", "0" * 40, "-o", str(path)]
    result = CliRunner().invoke(equivalence, cmd)
    assert isinstance(result.exception, ValueError)
    assert json.loads(path.read_text()) == pending
    assert list(tmp_path.iterdir()) == [path]


def test_serial_country_session_starts_lazily_and_closes(monkeypatch):
    from contextlib import contextmanager

    events = []

    @contextmanager
    def fresh():
        events.append("open")
        try:
            yield object()
        finally:
            events.append("close")

    monkeypatch.setattr(run, "_fresh_country", fresh)
    with run.country_session():
        assert not events
        with run.country_worker() as first:
            pass
        with run.country_worker() as second:
            assert second is first
        assert events == ["open"]
    assert events == ["open", "close"]
    with run.country_worker() as third:
        assert third is not first
    assert events == ["open", "close"] * 2


def test_country_progress_distinguishes_wait_from_worker_timeout(capsys):
    class Pending:
        count = 0

        def result(self, timeout=None):
            self.count += 1
            if self.count == 1 or timeout is None:
                raise TimeoutError("timeout in worker")
            return self.count

        def done(self):
            return False

    assert run.await_worker(Pending(), "Country load") == 2
    assert "Country load still running" in capsys.readouterr().err
    failed = Pending()
    failed.done = lambda: True
    with pytest.raises(TimeoutError, match="in worker"):
        run.await_worker(failed, "Full replay")
