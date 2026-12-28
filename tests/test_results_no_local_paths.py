"""Prevent new home paths outside Markdown. Run this file to print a proposed
baseline and review the diff before listing any republished old results.
"""

import hashlib
import json
import subprocess
from pathlib import Path

from test_docs_no_local_paths import home_path_hits

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "tests/data/files_with_home_paths.json"
RESULTS = (
    "dashboard/public/data/",
    "reports/",
    "reference/",
    "conformance/",
    "comparisons/",
)
COUNT_DIRS = (
    "comparisons/nz-treasury-incomeexplorer/",
    "reference/us-tariff-schedule/",
)
COUNT_FILES = {
    "dashboard/public/data/overview.json",
    "dashboard/public/data/nz-treasury-incomeexplorer.json",
    "conformance/detail/us-tariff-schedule.json",
    "reports/axiom-yale-us-tariff-panel-all-2026-08-03.json",
    "conformance/spines/dk-DK_2025.json",
}


def _result(name):
    return (
        name.endswith(".json")
        and name.startswith(RESULTS)
        and not name.startswith(COUNT_DIRS)
        and name not in COUNT_FILES
    )


def _tracked(root):
    names = subprocess.check_output(["git", "ls-files", "-z"], cwd=root)
    return {
        name for name in names.decode().split("\0") if name and not name.endswith(".md")
    }


def _count(data):
    # Even escaped slashes leave the slash immediately before the root name.
    if b"\0" in data or (b"/home" not in data and b"/Users" not in data):
        return 0
    return sum(
        len(home_path_hits(line.decode(errors="replace")))
        for line in data.split(b"\n")
        if b"/home" in line or b"/Users" in line
    )


def make_baseline(root=ROOT):
    entries = {}
    for name in sorted(_tracked(root)):
        path = root / name
        if path.is_symlink() or not path.is_file():
            continue
        data = path.read_bytes()
        if count := _count(data):
            entries[name] = hashlib.sha256(data).hexdigest() if _result(name) else count
    return entries


def _fields(value, prefix=""):
    if isinstance(value, dict):
        for key, item in value.items():
            field = f"{prefix}.{key}" if prefix else key
            if home_path_hits(key):
                yield prefix or "<key>"
            yield from _fields(item, field)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _fields(item, f"{prefix}[{index}]")
    elif isinstance(value, str) and home_path_hits(value):
        yield prefix or "<root>"


def violations(root, baseline):
    tracked = _tracked(root)
    failures = []
    for name in sorted(baseline.keys() - tracked):
        failures.append(f"{name} is gone. Remove it from the list.")
    for name in sorted(tracked):
        path = root / name
        if path.is_symlink() or not path.is_file():
            if name in baseline:
                failures.append(f"{name} is gone. Remove it from the list.")
            continue
        data = path.read_bytes()
        allowed = baseline.get(name, 0)
        if _result(name):
            if allowed and hashlib.sha256(data).hexdigest() == allowed:
                continue
            allowed = 0
        if _count(data) <= allowed:
            continue
        field = ""
        if name.endswith(".json"):
            try:
                field = next(_fields(json.loads(data)), "")
            except (ValueError, UnicodeError):
                pass
        failures.append(f"{name} {field}".strip())
    return failures


def test_tracked_results():
    failures = violations(ROOT, json.loads(BASELINE.read_text()))
    assert not failures, (
        "Use portable_report for new reports. For an old run only published again, "
        "list the file with its new sha256 from make_baseline().\n"
        + "\n".join(failures)
    )


if __name__ == "__main__":
    print(json.dumps(make_baseline(), indent=2))


def test_home_path_limits(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    name = "reports/example.json"
    result = tmp_path / name
    result.parent.mkdir()
    counted = tmp_path / "notes.txt"
    home = "/" + "home/"
    value = {"provenance": {"dataset_identity": {"path": home + "first/file"}}}
    result.write_text(json.dumps(value).replace("/", r"\/"))
    counted.write_text((home + "first/file\n") * 2)
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    error = name + " provenance.dataset_identity.path"
    assert error in violations(tmp_path, {})
    baseline = make_baseline(tmp_path)
    assert violations(tmp_path, baseline) == []
    result.write_text(result.read_text().replace("first", "second"))
    assert violations(tmp_path, baseline) == [error]
    result.write_text("{}")
    counted.write_text((home + "first/file\n") * 3)
    assert violations(tmp_path, baseline) == ["notes.txt"]
    counted.write_text(home + "first/file")
    assert violations(tmp_path, baseline) == []
    assert "Remove" in violations(tmp_path, {"gone.json": 1, **baseline})[0]


def test_portable_path(tmp_path):
    from axiom_oracles.provenance import portable_path

    assert portable_path(None) is None
    assert portable_path(ROOT / "data/example file") == "data/example file"
    assert portable_path(str(tmp_path / "local file")) == "local file"
    cache = tmp_path / "hub/datasets--owner--name"
    assert portable_path(cache / "data.h5") == "datasets--owner--name/data.h5"
    assert portable_path(tmp_path / "hub/data.h5") == "data.h5"
    link = cache / "snapshots/revision/example file.h5"
    link.parent.mkdir(parents=True)
    blob = tmp_path / "blob"
    blob.write_bytes(b"data")
    link.symlink_to(blob)
    for path in (link, str(link)):
        assert (
            portable_path(path)
            == "datasets--owner--name/snapshots/revision/example file.h5"
        )


def test_portable_report():
    from copy import deepcopy
    from axiom_oracles.provenance import portable_report

    engine = {
        "binary": "/bin/engine",
        "binary_path": "/bin/engine",
        "binary_sha256": "abc",
    }
    taxsim = [{"path": "/bin/taxsim", "sha256": "xyz"}]
    roots = {"sha_toplevel": "/rules", "worktree_toplevel": "/rules"}
    report = {
        "provenance": {
            "rulespecs": [roots],
            "engine": engine,
            "oracle": {"taxsim_binaries": taxsim},
        },
        "engine_identity": {"axiom": engine, "taxsim": {"binaries": taxsim}},
        "runtime_provenance": {"axiom_engine": engine},
        "other": {"binary": "/bin/other"},
    }
    original = deepcopy(report)
    published = portable_report(report)
    assert report == original
    assert portable_report(published) == published
    assert portable_report({"suite": "empty"}) == {"suite": "empty"}
    receipt = {**engine, "binary": "engine", "binary_path": "engine"}
    binaries = [{"path": "taxsim", "sha256": "xyz"}]
    assert published == {
        "provenance": {
            "rulespecs": [{"sha_toplevel": ".", "worktree_toplevel": "."}],
            "engine": receipt,
            "oracle": {"taxsim_binaries": binaries},
        },
        "engine_identity": {"axiom": receipt, "taxsim": {"binaries": binaries}},
        "runtime_provenance": {"axiom_engine": receipt},
        "other": {"binary": "/bin/other"},
    }
