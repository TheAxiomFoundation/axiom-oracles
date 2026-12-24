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
PART_1 = ("tests/test_slow.py", "tests/test_shares.py", "tests/test_uses.py")

CONFTEST = """
import time, pytest

def pytest_runtest_setup(item):
    if item.name == "test_second":
        time.sleep(0.2)

@pytest.fixture(scope="session")
def shared():
    time.sleep(0.2)
    return []

@pytest.fixture(scope="module")
def inner(): pass

@pytest.fixture(scope="module")
def wide(inner): pass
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

@pytest.fixture
def skips_late():
    yield
    pytest.skip("SKIP-SECRET")

def test_teardown_skip(skips_late): pass

@pytest.mark.xfail
def test_teardown_xfail(leaky): pass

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
FIXTURES = """
import pytest

@pytest.fixture(scope="module")
def skips(): pytest.skip()

@pytest.fixture(scope="module")
def raises(): raise RuntimeError

@pytest.fixture
def shared(shared): return shared

@pytest.fixture(scope="module", name="twice")
def twice_1(): pass

@pytest.fixture(scope="module", name="twice")
def twice_2(twice): pass

def test_twice(twice): pass

@pytest.fixture(scope="module")
def inner(): pytest.skip()

def test_wide_stopped(wide): pass

@pytest.fixture
def tray(request): return []

in_module = pytest.mark.parametrize("tray", [1], indirect=True, scope="module")

@in_module
def test_tray(tray): tray.append(1)
@in_module
def test_tray_again(tray): pass

def test_skips(skips): pass
def test_skips_again(skips): pass
def test_raises(raises): pass
def test_raises_again(raises): pass
def test_shared(shared): pass
def test_shared_again(shared): pass
"""
SHARES = """
import importlib.util, os, pytest

@pytest.fixture(scope="module", params=[1, 2])
def turn(request): return request.param

def test_wide(wide): pass
def test_turn(turn): pass
def test_turn_again(turn): pass

def test_scripts_directory_is_not_importable():
    assert importlib.util.find_spec("time_tests") is None

def test_dynamic(request):
    if "LEAVE_FILE" in os.environ:
        open(os.environ["LEAVE_FILE"], "w").close()
    if "REMOVE_FILE" in os.environ:
        os.unlink(os.environ["REMOVE_FILE"])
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
        "test_uses.py": FIXTURES,
        "test_absent.py": "import pytest\npytest.importorskip('no_such_module')\n",
    }.items():
        (root / "tests" / name).write_text(text)
    (root / "pytest.ini").write_text("[pytest]\ntestpaths = tests\n")
    (root / ".gitignore").write_text("__pycache__\n.pytest_cache\n")
    for args in (["init", "-q"], ["add", "."],
                 ["-c", "user.name=t", "-c", "user.email=t@example.invalid",
                  "-c", "commit.gpgsign=false", "commit", "-qm", "suite"]):
        subprocess.run(["git", *args], cwd=root, check=True)

    def run(name: str, *selection: str, status: int = 1, cwd: str = ".", **extra: str) -> dict:
        out = root.parent / f"{name}.json"
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST")} | extra
        done = subprocess.run(
            [sys.executable, str(SCRIPT), "run", "--out", str(out), "--", "-q", *selection],
            cwd=root / cwd, env=env, capture_output=True, text=True, check=False,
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
    return [suite("part-1", *PART_1),
            suite("part-2", "tests/test_outcomes.py", "tests/test_absent.py")]


def test_times_each_phase_by_module(serial):
    slow = serial["modules"]["tests/test_slow.py"]
    for phase in ("collection", "fixture_setup", "other_setup", "execution", "teardown"):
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
        "test_setup_error": "setup-failed", "test_teardown_error": "passed+teardown-failed",
        "test_teardown_skip": "passed+teardown-skipped",
        "test_teardown_xfail": "xpassed+teardown-xfailed", "test_skipped": "setup-skipped", "test_xfailed": "xfailed",
        "test_xpassed": "xpassed", "test_xpassed_strict": "xpassed-strict-failed",
    }


def test_report_holds_no_values_or_output(serial):
    assert "SECRET" not in json.dumps(serial)
    ids = [t["id"] for t in serial["tests"] if "test_values" in t["id"]]
    assert len(set(ids)) == 2 and all("[sha256:" in i for i in ids)


def test_matching_partition_is_equivalent(serial, parts):
    assert time_tests.differences(serial, parts) == []


def test_dropped_test_is_caught(suite, serial, parts):
    short = suite("short", *PART_1,
                  "--deselect", "tests/test_slow.py::test_second")
    found = [d for d in time_tests.differences(serial, [short, parts[1]]) if "test_second:" in d]
    assert len(found) == 1 and "0 times" in found[0], found


def test_tests_that_never_ran_are_refused(suite):
    only = suite("setup-only", "--setup-only", "tests/test_outcomes.py::test_xpassed",
                 "tests/test_outcomes.py::test_teardown_error")
    assert "serial: 2 tests never ran" in time_tests.differences(only, [only])


def test_duplicated_test_is_caught(suite, serial, parts):
    again = suite("again", "tests/test_slow.py::test_second", status=0)
    assert any("test_second" in d and "2 times" in d
               for d in time_tests.differences(serial, [*parts, again]))


def test_moved_fixture_boundary_is_caught(suite, serial, parts):
    """Every test runs once with its serial outcome, but `box` is set up twice."""
    first = suite("first", *PART_1,
                  "--deselect", "tests/test_slow.py::test_second")
    second = suite("second", "tests/test_slow.py::test_second", status=0)
    found = time_tests.differences(serial, [first, second, parts[1]])
    assert len(found) == 1 and "box" in found[0], found


def test_split_session_fixture_requested_at_run_time_is_caught(suite, serial, parts):
    one = suite("one", "tests/test_slow.py", "tests/test_uses.py")
    two = suite("two", "tests/test_shares.py", status=0)
    found = time_tests.differences(serial, [one, two, parts[1]])
    assert len(found) == 1 and "shared" in found[0], found


@pytest.mark.parametrize(("name", "status"), [("skips", 0), ("raises", 1), ("shared", 0),
                                              ("tray", 0)])
def test_split_failing_overridden_or_rescoped_fixture_is_caught(suite, serial, parts, name, status):
    again = f"tests/test_uses.py::test_{name}_again"
    first = suite(f"{name}-1", *PART_1, "--deselect", again)
    second = suite(f"{name}-2", again, status=status)
    found = time_tests.differences(serial, [first, second, parts[1]])
    assert len(found) == 1 and f"::{name} " in found[0], found


def test_split_setup_class_is_caught(suite, serial, parts):
    one = "tests/test_shares.py::TestOldStyle::test_one"
    first = suite("class-1", *PART_1, "--deselect", one)
    second = suite("class-2", one, status=0)
    found = time_tests.differences(serial, [first, second, parts[1]])
    assert len(found) == 1 and "setup_class" in found[0], found


@pytest.mark.parametrize("outcome", ["setup-failed", "xpassed", "failed"])
def test_changed_outcome_is_caught(serial, parts, outcome):
    changed = copy.deepcopy(parts)
    test = next(t for t in changed[0]["tests"] if t["outcome"] == "passed")
    test["outcome"] = outcome
    found = time_tests.differences(serial, changed)
    assert len(found) == 1 and outcome in found[0], found


@pytest.mark.parametrize("field", time_tests.SHAPE)
def test_report_without_a_field_is_refused(serial, parts, field):
    short = {k: v for k, v in parts[0].items() if k != field}
    assert time_tests.differences(serial, [short, parts[1]]) == [f"part 1: {field} is missing"]
    assert time_tests.differences(short, parts) == [f"serial: {field} is missing"]


@pytest.mark.parametrize(("change", "field"), [
    ({"environment": None}, "environment"), ({"environment": {"python": "3"}}, "environment.platform"),
    ({"tests": None}, "tests"), ({"tests": [{"outcome": "passed", "fixtures": {}}]}, "tests[0].id"),
    ({"tests": [{"id": "a", "outcome": "passed", "fixtures": {"k": "1"}}]}, "tests[0].fixtures.k"),
    ({"collected": [1]}, "collected[0]"), ({"clean": 1}, "clean"), ({"exit_status": True}, "exit_status"),
    ({"wall_seconds": True}, "wall_seconds"),
])
def test_malformed_report_is_refused_by_file_and_field(tmp_path, serial, change, field, capsys):
    """Also when every report is malformed in the same way."""
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({**serial, **change}))
    assert time_tests.main(["compare", str(bad), str(bad)]) == 1
    assert f"{bad}: {field} is " in capsys.readouterr().out
    bad.write_text("{")
    assert time_tests.main(["compare", str(bad), str(bad)]) == 1
    assert f"{bad}: the report is " in capsys.readouterr().out


def test_session_failure_in_one_part_is_caught(suite, serial, parts):
    """A hook can fail a run whose tests all pass, hidden by another part's failures."""
    first = suite("rest", *PART_1, "--deselect", "tests/test_shares.py")
    shares = suite("shares", "tests/test_shares.py", status=0)
    before = time_tests.differences(serial, [first, shares, parts[1]])
    after = time_tests.differences(serial, [first, {**shares, "exit_status": 1}, parts[1]])
    assert [d for d in after if d not in before] == [
        "the session itself failed in only one of the serial run and the parts"]


def test_collection_failure_explains_the_exit_status():
    report = {"tests": [], "collection_problems": ["tests/test_a.py: failed"], "exit_status": 1}
    assert not time_tests._session_failed(report)
    assert time_tests._session_failed({**report, "collection_problems": []})


@pytest.mark.parametrize(("outcome", "status"), [
    ("xfailed", 0), ("setup-xfailed", 0), ("xpassed+teardown-xfailed", 0), ("failed", 1),
    ("setup-failed", 1), ("failed+teardown-skipped", 1), ("xpassed-strict-failed", 1),
])
def test_only_a_failure_explains_the_exit_status(outcome, status):
    report = {"tests": [{"outcome": outcome}], "collection_problems": [], "exit_status": status}
    assert not time_tests._session_failed(report)
    assert time_tests._session_failed({**report, "exit_status": 1 - status})


def test_repeated_test_must_repeat_every_outcome(serial, parts):
    serial, parts = copy.deepcopy([serial, parts])
    for report, outcomes in ((serial, ["passed", "passed", "failed"]),
                             (parts[0], ["passed", "failed", "failed"])):
        test = next(t for t in report["tests"] if t["id"].endswith("::test_dynamic"))
        report["tests"].remove(test)
        report["tests"] += [{**test, "outcome": o} for o in outcomes]
        report["collected"] += [test["id"]] * 2
    found = time_tests.differences(serial, parts)
    assert len(found) == 1 and "test_dynamic" in found[0], found


def test_crashed_run_leaves_no_earlier_report(suite, tmp_path):
    out = tmp_path / "out.json"
    out.write_text("{}")
    (tmp_path / "test_crash.py").write_text("import os\ndef test_it(): os._exit(0)\n")
    subprocess.run([sys.executable, str(SCRIPT), "run", "--out", str(out)], cwd=tmp_path, check=True)
    assert not out.exists()
    # A symbolic link is replaced; what it points to is left alone.
    (tmp_path / "target").write_text("keep")
    out.symlink_to(tmp_path / "target")
    subprocess.run([sys.executable, str(SCRIPT), "run", "--out", str(out)], cwd=tmp_path, check=True)
    assert (tmp_path / "target").read_text() == "keep" and not out.is_symlink()


def test_missing_output_directory_is_refused_before_the_run(tmp_path, monkeypatch):
    monkeypatch.setattr(pytest, "main", lambda *a, **k: pytest.fail("ran"))
    with pytest.raises(SystemExit):
        time_tests.main(["run", "--out", str(tmp_path / "none" / "out.json")])


@pytest.mark.parametrize(("field", "value"), [
    ("revision", "0" * 40), ("revision", None), ("clean", False), 
    ("environment", {"python": "3", "platform": "other", "packages_sha256": "0"}),
    ("exit_status", 2), ("schema", 0), ("collected", []),
    ("collection_problems", ["tests/test_new.py: failed"]),
])
def test_unusable_or_mismatched_report_is_refused(serial, parts, field, value):
    changed = copy.deepcopy(parts)
    changed[1][field] = value
    assert time_tests.differences(serial, changed)
    if field == "exit_status" or (field in ("revision", "clean", "schema") and not value):
        # Also when both sides agree on the unusable value.
        assert time_tests.differences({**serial, field: value},
                                      [{**p, field: value} for p in parts])


def test_uncommitted_change_marks_the_report(suite):
    extra = suite.root / "tests" / "extra.txt"
    extra.write_text("x")
    # The run removes the file again, so only its start was unclean.
    dirty = suite("dirty", "tests/test_shares.py", status=0, REMOVE_FILE=str(extra))
    assert dirty["clean"] is False and not extra.exists()
    # A file that a test leaves behind counts too.
    left = suite("left", "tests/test_shares.py", status=0, LEAVE_FILE=str(extra))
    extra.unlink()
    assert left["clean"] is False


def test_compare_command_reports_and_exits(tmp_path, serial, parts, capsys):
    paths = []
    for i, report in enumerate([serial, *parts]):
        paths.append(tmp_path / f"{i}.json")
        paths[-1].write_text(json.dumps(report))
    assert time_tests.main(["compare", *map(str, paths)]) == 0
    out = capsys.readouterr().out
    assert "observations match" in out and "Not compared: environment variables" in out
    assert "longest part" in out and "total runner" in out
    assert "not the full suite" not in out
    assert time_tests.main(["compare", *map(str, paths[:2])]) == 1
    paths[0].write_text(json.dumps({**serial, "full_suite": False}))
    assert time_tests.main(["compare", *map(str, paths)]) == 0
    assert "not the full suite" in capsys.readouterr().out


def test_full_suite_means_no_selection(suite, serial, parts):
    assert serial["full_suite"] is True
    assert parts[0]["full_suite"] is False
    assert suite("addopts", PYTEST_ADDOPTS="-k test_dynamic", status=0)["full_suite"] is False
    assert suite("below", cwd="tests")["full_suite"] is False


def test_each_setup_of_a_fixture_is_its_own_group(serial):
    groups = next(
        g for k, g in time_tests._groups([serial]).items() if "::turn " in k)
    assert [len(tests) for tests in groups.elements()] == [2, 2]


def test_fixture_that_never_set_up_is_not_credited(serial):
    """In test_uses.py `wide` stops at its own `inner`, after test_shares.py set `wide` up."""
    used = {t["id"].split("::")[-1]: str(t["fixtures"]) for t in serial["tests"]}
    assert "::wide " in used["test_wide"] and "::inner " in used["test_wide_stopped"]
    assert "::wide " not in used["test_wide_stopped"]
    assert [t["outcome"] for t in serial["tests"] if "test_wide_stopped" in t["id"]] == [
        "setup-skipped"]


def test_only_shared_fixtures_are_recorded_each_by_its_definition(serial):
    used = next(t["fixtures"] for t in serial["tests"] if t["id"].endswith("::test_twice"))
    assert sorted(key.split("::")[1] for key in used) == ["twice (twice_1)", "twice (twice_2)"]
    assert not any(k.startswith("function") for t in serial["tests"] for k in t["fixtures"])


def test_module_skipped_at_collection_is_recorded(serial):
    assert serial["collection_problems"] == ["tests/test_absent.py: skipped"]
