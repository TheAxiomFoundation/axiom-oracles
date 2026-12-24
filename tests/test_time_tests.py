"""scripts/time_tests.py: opt-in timings, and the partition-against-serial check."""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import time_tests

SCRIPT = Path(time_tests.__file__).resolve()

CONFTEST = """
import time, pytest

@pytest.fixture(scope="session")
def shared():
    time.sleep(0.2)
    return []
"""
SLOW = """
import time, pytest
time.sleep(0.2)

@pytest.fixture(scope="module")
def box():
    time.sleep(0.2)
    yield []
    time.sleep(0.2)

def test_first(box, shared):
    time.sleep(0.2)

def test_second(box):
    pass

@pytest.mark.parametrize("value", ["PARAM-SECRET", "other"])
def test_values(value):
    print("OUTPUT-SECRET")
    if value == "PARAM-SECRET":
        assert value == "ASSERT-SECRET"
"""
OUTCOMES = """
import pytest

@pytest.fixture
def broken():
    raise RuntimeError("ERROR-SECRET")

@pytest.fixture
def leaky():
    yield
    raise RuntimeError("ERROR-SECRET")

def test_setup_error(broken): pass
def test_teardown_error(leaky): pass

@pytest.mark.skip(reason="SKIP-SECRET")
def test_skipped(): pass

@pytest.mark.xfail
def test_xfailed(): assert False

@pytest.mark.xfail
def test_xpassed(): pass

@pytest.mark.xfail(strict=True)
def test_xpassed_strict(): pass
"""
SHARES = """
import importlib.util, pytest

@pytest.fixture(scope="module", params=[1, 2])
def turn(request): return request.param

def test_turn(turn): pass
def test_turn_again(turn): pass

def test_scripts_directory_is_not_importable():
    assert importlib.util.find_spec("time_tests") is None

def test_dynamic(request):
    request.getfixturevalue("shared")

class TestOldStyle:
    @classmethod
    def setup_class(cls): cls.log = []
    def test_one(self, tmp_path): pass
    def test_two(self, tmp_path): pass
"""


@pytest.fixture(scope="module")
def suite(tmp_path_factory):
    """A small committed suite, and a function that times part of it."""
    root = tmp_path_factory.mktemp("suite") / "repo"
    (root / "tests").mkdir(parents=True)
    for name, text in {
        "conftest.py": CONFTEST, "test_slow.py": SLOW,
        "test_outcomes.py": OUTCOMES, "test_shares.py": SHARES,
        "test_absent.py": "import pytest\npytest.importorskip('no_such_module')\n",
    }.items():
        (root / "tests" / name).write_text(text)
    (root / "pytest.ini").write_text("[pytest]\ntestpaths = tests\n")
    (root / ".gitignore").write_text("__pycache__\n.pytest_cache\n")
    for args in (["init", "-q"], ["add", "."],
                 ["-c", "user.name=t", "-c", "user.email=t@example.invalid",
                  "-c", "commit.gpgsign=false", "commit", "-qm", "suite"]):
        subprocess.run(["git", *args], cwd=root, check=True)

    def run(name: str, *selection: str, status: int = 1, **extra: str) -> dict:
        out = root.parent / f"{name}.json"
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST")} | extra
        done = subprocess.run(
            [sys.executable, str(SCRIPT), "run", "--out", str(out), "--", "-q", *selection],
            cwd=root, env=env, capture_output=True, text=True, check=False,
        )
        assert done.returncode == status, done.stdout + done.stderr
        return json.loads(out.read_text())

    run.root = root
    return run


@pytest.fixture(scope="module")
def serial(suite):
    return suite("serial")


@pytest.fixture(scope="module")
def parts(suite):
    return [suite("part-1", "tests/test_slow.py", "tests/test_shares.py"),
            suite("part-2", "tests/test_outcomes.py", "tests/test_absent.py")]


def test_times_each_phase_by_module(serial):
    slow = serial["modules"]["tests/test_slow.py"]
    for phase in ("collection", "fixture_setup", "execution", "teardown"):
        assert 0.2 <= slow[phase] < 0.4, (phase, slow)
    assert slow["tests"] == 4
    # The session fixture is charged once, to test_shares.py, which runs first.
    assert 0.2 <= serial["modules"]["tests/test_shares.py"]["session_setup"] < 0.4
    assert serial["modules"]["tests/test_shares.py"]["execution"] < 0.1
    assert slow["session_setup"] == 0
    timed = sum(m[p] for m in serial["modules"].values() for p in time_tests.PHASES)
    assert timed + serial["unattributed_seconds"] == pytest.approx(serial["wall_seconds"], abs=0.01)


def test_records_every_outcome(serial):
    outcomes = {t["id"].split("::")[1].split("[")[0]: t["outcome"] for t in serial["tests"]
                if "outcomes" in t["id"]}
    assert outcomes == {
        "test_setup_error": "setup-error", "test_teardown_error": "passed+teardown-error",
        "test_skipped": "skipped", "test_xfailed": "xfailed",
        "test_xpassed": "xpassed", "test_xpassed_strict": "xpassed-strict",
    }


def test_report_holds_no_values_or_output(serial):
    assert "SECRET" not in json.dumps(serial)
    ids = [t["id"] for t in serial["tests"] if "test_values" in t["id"]]
    assert len(set(ids)) == 2 and all("[sha256:" in i for i in ids)


def test_matching_partition_is_equivalent(serial, parts):
    assert time_tests.differences(serial, parts) == []


def test_dropped_test_is_caught(suite, serial, parts):
    short = suite("short", "tests/test_slow.py", "tests/test_shares.py",
                  "--deselect", "tests/test_slow.py::test_second")
    assert any("test_second" in d and "0 times" in d
               for d in time_tests.differences(serial, [short, parts[1]]))


def test_duplicated_test_is_caught(suite, serial, parts):
    again = suite("again", "tests/test_slow.py::test_second", status=0)
    assert any("test_second" in d and "2 times" in d
               for d in time_tests.differences(serial, [*parts, again]))


def test_moved_fixture_boundary_is_caught(suite, serial, parts):
    """Every test runs once with its serial outcome, but `box` is set up twice."""
    first = suite("first", "tests/test_slow.py", "tests/test_shares.py",
                  "--deselect", "tests/test_slow.py::test_second")
    second = suite("second", "tests/test_slow.py::test_second", status=0)
    found = time_tests.differences(serial, [first, second, parts[1]])
    assert len(found) == 1 and "box" in found[0], found


def test_split_session_fixture_requested_at_run_time_is_caught(suite, serial, parts):
    one = suite("one", "tests/test_slow.py")
    two = suite("two", "tests/test_shares.py", status=0)
    found = time_tests.differences(serial, [one, two, parts[1]])
    assert len(found) == 1 and "shared" in found[0], found


def test_split_setup_class_is_caught(suite, serial, parts):
    one = "tests/test_shares.py::TestOldStyle::test_one"
    first = suite("class-1", "tests/test_slow.py", "tests/test_shares.py", "--deselect", one)
    second = suite("class-2", one, status=0)
    found = time_tests.differences(serial, [first, second, parts[1]])
    assert len(found) == 1 and "setup_class" in found[0], found


@pytest.mark.parametrize("outcome", ["setup-error", "xpassed", "failed"])
def test_changed_outcome_is_caught(serial, parts, outcome):
    changed = copy.deepcopy(parts)
    test = next(t for t in changed[0]["tests"] if t["outcome"] == "passed")
    test["outcome"] = outcome
    found = time_tests.differences(serial, changed)
    assert len(found) == 1 and outcome in found[0], found


@pytest.mark.parametrize(("field", "value"), [
    ("revision", "0" * 40), ("revision", None), ("clean", False), ("environment", {}),
    ("exit_status", 2), ("schema", 0), ("collected", []),
    ("collection_problems", ["tests/test_new.py: failed"]),
])
def test_unusable_or_mismatched_report_is_refused(serial, parts, field, value):
    changed = copy.deepcopy(parts)
    changed[1][field] = value
    assert time_tests.differences(serial, changed)
    if field in ("revision", "clean", "schema") and not value:
        # Also when both sides agree on the unusable value.
        assert time_tests.differences({**serial, field: value},
                                      [{**p, field: value} for p in parts])


def test_uncommitted_change_marks_the_report(suite):
    extra = suite.root / "tests" / "extra.txt"
    extra.write_text("x")
    try:
        assert suite("dirty", "tests/test_shares.py", status=0)["clean"] is False
    finally:
        extra.unlink()


def test_compare_command_reports_and_exits(tmp_path, serial, parts, capsys):
    paths = []
    for i, report in enumerate([serial, *parts]):
        paths.append(tmp_path / f"{i}.json")
        paths[-1].write_text(json.dumps(report))
    assert time_tests.main(["compare", *map(str, paths)]) == 0
    out = capsys.readouterr().out
    assert "Equivalent" in out and "longest part" in out and "total runner" in out
    assert "not the full suite" not in out
    assert time_tests.main(["compare", *map(str, paths[:2])]) == 1
    paths[0].write_text(json.dumps({**serial, "full_suite": False}))
    assert time_tests.main(["compare", *map(str, paths)]) == 0
    assert "not the full suite" in capsys.readouterr().out


def test_full_suite_means_no_selection(suite, serial, parts):
    assert serial["full_suite"] is True
    assert parts[0]["full_suite"] is False
    assert suite("addopts", PYTEST_ADDOPTS="-k test_dynamic", status=0)["full_suite"] is False


def test_each_setup_of_a_fixture_is_its_own_group(serial):
    groups = time_tests._groups([serial])["module tests/test_shares.py::turn"]
    assert [len(tests) for tests in groups.elements()] == [2, 2]


def test_module_skipped_at_collection_is_recorded(serial):
    assert serial["collection_problems"] == ["tests/test_absent.py: skipped"]
