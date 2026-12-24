#!/usr/bin/env python3
"""Time the test suite by module, and check a partition against the serial run.

    uv run python scripts/time_tests.py run --out /tmp/serial.json -- -q
    uv run python scripts/time_tests.py compare /tmp/serial.json /tmp/part-*.json

Nothing here runs unless this script is called: `uv run pytest` is unchanged.
Reports hold module paths, test names, outcomes, fixture names and seconds.
Parameter ids are hashed, and output, messages and reasons are left out.
See docs/test-timing.md.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
import platform
import re
import subprocess
import sys
import time
from collections import Counter, defaultdict
from contextlib import contextmanager
from pathlib import Path

import pytest

SCHEMA = 1
# What `compare` reads. A list holds one shape, and so does a mapping keyed by `str`.
SHAPE = {
    "schema": int, "revision": str, "clean": bool, "full_suite": bool, "exit_status": int,
    "wall_seconds": float, "collected": [str], "collection_problems": [str],
    "environment": {"python": str, "platform": str, "packages_sha256": str},
    "tests": [{"id": str, "outcome": str, "fixtures": {str: int}}],
}
PHASES = ("collection", "session_setup", "fixture_setup", "other_setup", "execution", "teardown")
SESSION = "(session)"


def public_id(nodeid: str) -> str:
    """The node id with its parameter values replaced by a hash of them."""
    path, sep, rest = nodeid.partition("::")
    name, bracket, values = rest.partition("[")
    if not bracket:
        return nodeid
    return f"{path}{sep}{name}[sha256:{hashlib.sha256(values.encode()).hexdigest()[:16]}]"


class Recorder:
    """A pytest plugin. Nested phases are charged to the inner one only."""

    def __init__(self) -> None:
        self.seconds = defaultdict(lambda: dict.fromkeys(PHASES, 0.0))
        self.collected: list[str] = []
        self.problems: list[str] = []
        self.tests: list[dict] = []
        self._inner: list[float] = []
        self._module = SESSION
        self._setups: Counter = Counter()
        self._instance: dict[pytest.FixtureDef, int] = {}

    @contextmanager
    def _phase(self, module: str, phase: str):
        self._inner.append(0.0)
        start = time.perf_counter()
        try:
            yield
        finally:
            spent = time.perf_counter() - start
            self.seconds[module][phase] += spent - self._inner.pop()
            if self._inner:
                self._inner[-1] += spent

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_collection(self):
        with self._phase(SESSION, "collection"):
            return (yield)

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_make_collect_report(self, collector):
        module = collector.nodeid.split("::")[0]
        with self._phase(module if module.endswith(".py") else SESSION, "collection"):
            return (yield)

    def pytest_collectreport(self, report):
        if report.outcome != "passed":
            self.problems.append(f"{public_id(report.nodeid)}: {report.outcome}")

    @pytest.hookimpl(trylast=True)
    def pytest_collection_finish(self, session):
        self.collected = [public_id(item.nodeid) for item in session.items]

    def pytest_runtest_logstart(self, nodeid):
        self._module = nodeid.split("::")[0]
        self.tests.append({"id": public_id(nodeid), "outcome": "not-run", "fixtures": {}})

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_fixture_setup(self, fixturedef, request):
        # The request's scope: parametrize(..., indirect=True, scope=...) can widen
        # the one the fixture declares.
        key = _key(fixturedef, request)
        self._setups[key] += 1
        self._instance[fixturedef] = self._setups[key]
        phase = "session_setup" if request.scope == "session" else "fixture_setup"
        with self._phase(self._module, phase):
            return (yield)

    def pytest_fixture_post_finalizer(self, fixturedef):
        self._instance.pop(fixturedef, None)

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_setup(self):
        with self._phase(self._module, "other_setup"):
            return (yield)

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_call(self):
        with self._phase(self._module, "execution"):
            return (yield)

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_teardown(self):
        with self._phase(self._module, "teardown"):
            return (yield)

    def watch_fixtures(self) -> None:
        """Note which setup of a shared fixture each test uses.

        No hook reports the use of a fixture that is already set up, so this
        wraps FixtureDef.execute, which pytest calls for every use, for the rest
        of the process.
        """
        execute = pytest.FixtureDef.execute

        def watched(definition, request):
            try:
                return execute(definition, request)
            finally:
                if (definition in self._instance and request.scope != "function"
                        and not _is_builtin(definition)):
                    key = _key(definition, request)
                    self.tests[-1]["fixtures"][key] = self._instance[definition]

        pytest.FixtureDef.execute = watched

    def pytest_runtest_logreport(self, report):
        test, outcome = self.tests[-1], _outcome(report)
        if report.when == "call":
            test["outcome"] = outcome
        elif not report.passed:
            before = test["outcome"] + "+" if report.when == "teardown" else ""
            test["outcome"] = f"{before}{report.when}-{outcome}"


def _outcome(report) -> str:
    if hasattr(report, "wasxfail"):
        return "xpassed" if report.passed else "xfailed"
    if report.failed and str(report.longrepr).startswith("[XPASS(strict)]"):
        return "xpassed-strict-failed"
    return report.outcome


def _key(definition, request) -> str:
    source = getattr(definition.func, "__qualname__", "")
    return f"{request.scope} {definition.baseid}::{definition.argname} ({source})"


def _is_builtin(definition) -> bool:
    """tmp_path_factory and the like. setup_module and setup_class have a base id."""
    module = getattr(definition.func, "__module__", None) or ""
    return not definition.baseid and module.startswith("_pytest.")


def _git(*args: str) -> str | None:
    done = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    return done.stdout.strip() if done.returncode == 0 else None


def _checkout() -> tuple[str | None, bool]:
    """The commit, and whether the checkout holds exactly that."""
    status = _git("status", "--porcelain", "--untracked-files=all")
    return _git("rev-parse", "HEAD"), status == ""


def run(out: Path, args: list[str]) -> int:
    # A run that crashes must not leave an earlier report in its place.
    out.unlink(missing_ok=True)
    checkout = _checkout()
    packages = sorted(f"{d.name}=={d.version}" for d in importlib.metadata.distributions())
    report = {
        "schema": SCHEMA,
        "revision": checkout[0],
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "packages_sha256": hashlib.sha256("\n".join(packages).encode()).hexdigest(),
        },
        "full_suite": (not set(args) - {"-q"} and not os.environ.get("PYTEST_ADDOPTS")
                       and _git("rev-parse", "--show-prefix") == ""),
    }
    # `uv run pytest` does not put scripts/ on the import path, so neither may we.
    here = str(Path(__file__).resolve().parent)
    sys.path[:] = [entry for entry in sys.path if entry != here]
    recorder = Recorder()
    recorder.watch_fixtures()
    start = time.perf_counter()
    status = int(pytest.main(args, plugins=[recorder]))
    wall = time.perf_counter() - start
    count = Counter(t["id"].split("::")[0] for t in recorder.tests)
    timed = sum(sum(phases.values()) for phases in recorder.seconds.values())
    report |= {
        "clean": checkout[1] and _checkout() == checkout,
        "exit_status": status,
        "wall_seconds": round(wall, 4),
        "unattributed_seconds": round(wall - timed, 4),
        "modules": {
            module: {"tests": count[module], **{p: round(s, 4) for p, s in phases.items()}}
            for module, phases in sorted(recorder.seconds.items())
        },
        "collected": recorder.collected,
        "collection_problems": recorder.problems,
        "tests": recorder.tests,
    }
    out.write_text(json.dumps(report, indent=1) + "\n")
    return status


def _invalid(value, shape, where: str = "") -> str | None:
    """The first part of a report that doesn't have its shape."""
    if isinstance(shape, type):
        return None if type(value) is shape else f"{where} is not {shape.__name__}"
    if type(value) is not type(shape):
        return f"{where or 'the report'} is not {type(shape).__name__}"
    if isinstance(shape, list):
        inner = [(item, shape[0], f"{where}[{i}]") for i, item in enumerate(value)]
    elif str in shape:
        inner = [(item, shape[str], f"{where}.{key}") for key, item in value.items()]
    else:
        prefix = f"{where}." if where else ""
        if missing := [key for key in shape if key not in value]:
            return f"{prefix}{missing[0]} is missing"
        inner = [(value[key], part, prefix + key) for key, part in shape.items()]
    return next((bad for item in inner if (bad := _invalid(*item))), None)


def _groups(reports: list[dict]) -> dict[str, Counter]:
    """For each shared fixture, the groups of tests that saw one setup of it."""
    members = defaultdict(list)
    for number, report in enumerate(reports):
        for test in report["tests"]:
            for key, instance in test["fixtures"].items():
                members[key, number, instance].append(test["id"])
    groups: dict[str, Counter] = defaultdict(Counter)
    for (key, _, _), tests in members.items():
        groups[key][tuple(sorted(tests))] += 1
    return groups


def _session_failed(report: dict) -> bool:
    """Whether pytest's status says something its tests and collection don't."""
    failed = any("failed" in re.split("[+-]", t["outcome"]) for t in report["tests"])
    failed |= any(p.endswith(": failed") for p in report["collection_problems"])
    return report["exit_status"] != int(failed)


def differences(serial: dict, parts: list[dict], names: list[str] | None = None) -> list[str]:
    """Why the parts together don't match the serial run. Empty means they do."""
    found = []
    names = names or ["serial", *(f"part {i}" for i in range(1, len(parts) + 1))]
    for name, report in zip(names, [serial, *parts], strict=True):
        if bad := _invalid(report, SHAPE):
            return [f"{name}: {bad}"]
        if report["schema"] != SCHEMA:
            return [f"{name}: not a version {SCHEMA} report"]
        if not report["revision"] or not report["clean"]:
            found.append(f"{name}: not run on a clean commit")
        if report["exit_status"] not in (0, 1):
            found.append(f"{name}: pytest stopped with status {report['exit_status']}")
        if Counter(report["collected"]) != Counter(t["id"] for t in report["tests"]):
            found.append(f"{name}: the tests that ran are not the tests collected")
        if idle := sum(t["outcome"].startswith("not-run") for t in report["tests"]):
            found.append(f"{name}: {idle} tests never ran")
        for field in ("revision", "environment"):
            if report[field] != serial[field]:
                found.append(f"{name}: {field} differs from the serial run")

    ran = Counter(t["id"] for p in parts for t in p["tests"])
    expected = Counter(t["id"] for t in serial["tests"])
    for test in sorted(ran.keys() | expected.keys()):
        if ran[test] != expected[test]:
            found.append(f"{test}: ran {ran[test]} times, {expected[test]} in the serial run")
    outcomes, serial_outcomes = defaultdict(Counter), defaultdict(Counter)
    for target, reports in ((outcomes, parts), (serial_outcomes, [serial])):
        for report in reports:
            for test in report["tests"]:
                target[test["id"]][test["outcome"]] += 1
    for test in sorted(ran.keys() & expected.keys()):
        if ran[test] == expected[test] and outcomes[test] != serial_outcomes[test]:
            found.append(f"{test}: {dict(outcomes[test])}, "
                         f"{dict(serial_outcomes[test])} in the serial run")
    problems = Counter(p for part in parts for p in part["collection_problems"])
    if problems != Counter(serial["collection_problems"]):
        found.append("collection failures or skips differ from the serial run")
    if any(map(_session_failed, parts)) != _session_failed(serial):
        found.append("the session itself failed in only one of the serial run and the parts")
    shared, serial_shared = _groups(parts), _groups([serial])
    for key in sorted(shared.keys() | serial_shared.keys()):
        if shared.get(key) != serial_shared.get(key):
            found.append(f"fixture {key}: its setups are shared by different tests")
    return found


def _load(path: Path):
    try:
        return json.loads(path.read_text())
    except ValueError:
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    timed = commands.add_parser("run", help="run pytest once and write a report")
    timed.add_argument("--out", type=Path, required=True)
    timed.add_argument("args", nargs="*", help="pytest arguments, after --")
    compare = commands.add_parser("compare", help="check parts against the serial run")
    compare.add_argument("serial", type=Path)
    compare.add_argument("parts", type=Path, nargs="+")
    options = parser.parse_args(argv)
    if options.command == "run":
        if not options.out.parent.is_dir():
            parser.error(f"no such directory: {options.out.parent}")
        # Not resolve(): run() must remove a symbolic link, not its target.
        return run(options.out.absolute(), options.args)
    paths = [options.serial, *options.parts]
    serial, *parts = map(_load, paths)
    found = differences(serial, parts, list(map(str, paths)))
    if found:
        print("Not equivalent:", *found, sep="\n  ")
        return 1
    walls = [part["wall_seconds"] for part in parts]
    print(f"Recorded observations match: {len(serial['tests'])} tests in {len(parts)} parts.")
    print("Not compared: environment variables, values behind explicit parameter ids, files "
          "outside the commit, network data, clock and random seeds.")
    if not serial["full_suite"]:
        print("The serial report is not the full suite, so this says nothing about the rest.")
    print(f"Serial {serial['wall_seconds']:.1f} s; longest part {max(walls):.1f} s; "
          f"total runner {sum(walls):.1f} s.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
