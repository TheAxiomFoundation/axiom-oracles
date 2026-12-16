"""Verify the eFRS withdrawal with invented data in a local bare repository."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import oracle_data as data

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = "dashboard/public/data/manifest.json"
OVERVIEW = "dashboard/public/data/overview.json"


def git(root: Path, *args: str) -> str:
    return data._git(root, *args).stdout.decode().strip()


def commit(root: Path, changes: dict[str, str | None]) -> str:
    for name, content in changes.items():
        path = root / name
        if content is None:
            path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
    git(root, "add", "-A")
    git(
        root,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.com",
        "commit",
        "-m",
        "fixture update",
    )
    return git(root, "rev-parse", "HEAD")


def _overview(root: Path, *, check: bool = False) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "scripts/generate_dashboard_overview.py",
            *(["--check"] if check else []),
        ],
        cwd=root,
        text=True,
        capture_output=True,
        timeout=90,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    "reintroduced", [False, True], ids=["diverged", "reintroduced"]
)
def test_reconcile_withdraws_efrs_report_and_case_files(
    tmp_path, monkeypatch, reintroduced
):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")
    monkeypatch.delenv("AXIOM_ORACLES_DATA_SOURCE", raising=False)
    origin, checkout = tmp_path / "origin.git", tmp_path / "checkout"
    checkout.mkdir()
    git(checkout, "init", "--initial-branch=main")
    git(tmp_path, "init", "--bare", str(origin))
    (origin / "objects/info/alternates").write_text(f"{checkout}/.git/objects\n")
    git(checkout, "remote", "add", "origin", str(origin))

    dashboard = "dashboard/public/data"
    report = "axiom-policyengine-uk-tax-benefits-efrs.json"
    shared = "example-public-ecps.json"
    added = "example-data-only.json"
    chunk_dir = f"{dashboard}/cases/uk-tax-benefits-efrs"
    withdrawn = {
        f"{dashboard}/{report}": '{"cases": []}\n',
        f"{chunk_dir}/index.json": '{"chunks": []}\n',
        f"{chunk_dir}/chunk-0.json": '{"cases": []}\n',
    }
    preserved = {
        f"{dashboard}/{shared}": '{"source": "updated published report"}\n',
        f"{dashboard}/{added}": '{"source": "published addition"}\n',
        f"{dashboard}/cases/example-public-ecps/index.json": '{"chunks": []}\n',
    }
    generator = "scripts/generate_dashboard_overview.py"
    common = commit(
        checkout,
        {
            generator: (ROOT / generator).read_text(),
            MANIFEST: json.dumps({"reports": [shared, report]}) + "\n",
            f"{dashboard}/{shared}": '{"source": "common report"}\n',
            **withdrawn,
        },
    )

    def withdraw():
        commit(
            checkout,
            {
                MANIFEST: json.dumps({"reports": [shared]}) + "\n",
                **dict.fromkeys(withdrawn),
            },
        )
        _overview(checkout)
        return commit(checkout, {})

    # In the second case the data branch adds the retired paths after their
    # deletion is already in the merge base, rather than modifying old blobs.
    fork = withdraw() if reintroduced else common
    commit(
        checkout,
        {
            MANIFEST: json.dumps({"reports": [shared, report, added]}) + "\n",
            **{path: '{"fixture": "stale published content"}\n' for path in withdrawn},
            **preserved,
        },
    )
    _overview(checkout)
    data.write_snapshot(checkout)
    old_data = commit(checkout, {})
    git(checkout, "reset", "--hard", fork)
    main = fork if reintroduced else withdraw()
    git(origin, "update-ref", data.MAIN_REF, common)
    git(origin, "update-ref", data.DATA_REF, old_data)
    data.prepare(checkout, reconcile=True)
    assert all((checkout / path).exists() for path in withdrawn)
    assert report in json.loads((checkout / MANIFEST).read_bytes())["reports"]

    git(origin, "update-ref", data.MAIN_REF, main, common)
    data.prepare(checkout, reconcile=True)
    assert all(not (checkout / path).exists() for path in withdrawn)
    assert json.loads((checkout / MANIFEST).read_bytes())["reports"] == [shared, added]
    _overview(checkout)
    _overview(checkout, check=True)
    overview = json.loads((checkout / OVERVIEW).read_bytes())
    assert set(overview["sources"]) == {shared, added}
    assert [entry["file"] for entry in overview["reports"]] == [shared, added]
    data.write_snapshot(checkout)
    candidate = data._publication_tree(checkout, data.DATA_PATHS)
    assert candidate != data._sha(checkout, "HEAD^{tree}")
    data._verify_snapshot(checkout, candidate)
    published = commit(checkout, {})
    # Advance the fixture's bare ref directly. All objects are already shared.
    git(origin, "update-ref", data.DATA_REF, published, old_data)
    assert git(origin, "rev-parse", f"{data.DATA_REF}^{{tree}}") == candidate
    changed = git(origin, "diff", "--name-only", old_data, data.DATA_REF).splitlines()
    assert set(changed) == {*withdrawn, MANIFEST, OVERVIEW, data.SNAPSHOT_PATH}
    for path, expected in preserved.items():
        assert (
            data._git(origin, "show", f"{data.DATA_REF}:{path}").stdout
            == expected.encode()
        )

    git(checkout, "reset", "--hard", main)
    data.materialize(checkout)
    _overview(checkout, check=True)
    assert data.prepare(checkout, reconcile=True) == published
    _overview(checkout)
    data.write_snapshot(checkout)
    assert git(checkout, "status", "--porcelain") == ""
    assert git(origin, "rev-parse", data.DATA_REF) == published
    assert git(origin, "rev-parse", data.MAIN_REF) == main
