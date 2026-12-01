"""Exercise data publication against tiny local remotes, without network calls."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

SCRIPT = Path(__file__).parents[1] / "scripts" / "oracle_data.py"
spec = importlib.util.spec_from_file_location("oracle_data", SCRIPT)
data = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(data)

REPORT = "dashboard/public/data/report.json"
KPI = "dashboard/public/data/rule_verification.json"
KPI_SUMMARY = "dashboard/public/data/rule_verification_summary.json"
RATCHET = "conformance/ratchet.yaml"


def _document(label: str) -> str:
    return json.dumps(label) + "\n"


def git(root: Path, *args: str, check: bool = True) -> str:
    result = subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=False
    )
    if check:
        assert result.returncode == 0, result.stderr
    return result.stdout.strip()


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


@pytest.fixture
def repo(tmp_path, monkeypatch):
    # These tiny synthetic files isolate Git transport, merge,
    # and checkout guards. Snapshot bindings and freshness gates are exercised
    # without these substitutions in test_oracle_data_snapshots.py.
    monkeypatch.setattr(data, "_verify_snapshot", lambda *_args: [])
    monkeypatch.setattr(data, "_verify_publication", lambda *_args: None)
    monkeypatch.setattr(data, "_bind_publication", lambda *_args: None)
    # Never inherit developer signing, identity, global hooks or configuration.
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")
    monkeypatch.delenv("AXIOM_ORACLES_DATA_SOURCE", raising=False)
    seed, origin, checkout = (tmp_path / p for p in ("seed", "origin.git", "checkout"))
    seed.mkdir()
    git(seed, "init", "--initial-branch=main")
    main = commit(
        seed,
        {
            "source.py": "original source\n",
            REPORT: _document("original data"),
            KPI: _document("original kpi"),
            KPI_SUMMARY: _document("original summary"),
            RATCHET: "human baseline\n",
        },
    )
    git(tmp_path, "init", "--bare", str(origin))
    git(seed, "remote", "add", "origin", str(origin))
    git(seed, "push", "origin", "HEAD:refs/heads/main")
    git(tmp_path, "clone", "--branch", "main", str(origin), str(checkout))
    return SimpleNamespace(seed=seed, origin=origin, checkout=checkout, main=main)


def seed_data(repo, changes):
    git(repo.seed, "checkout", "-B", "oracle-data", repo.main)
    tip = commit(repo.seed, changes)
    git(repo.seed, "push", "origin", "HEAD:refs/heads/oracle-data")
    git(repo.seed, "checkout", "main")
    return tip


def advance_main(repo, changes):
    git(repo.seed, "checkout", "main")
    tip = commit(repo.seed, changes)
    git(repo.seed, "push", "origin", "HEAD:refs/heads/main")
    return tip


def advance_data(repo, changes):
    git(repo.seed, "checkout", "oracle-data")
    tip = commit(repo.seed, changes)
    git(repo.seed, "push", "origin", "HEAD:refs/heads/oracle-data")
    git(repo.seed, "checkout", "main")
    return tip


def remote_main(repo):
    return git(repo.origin, "rev-parse", "refs/heads/main")


def test_prepare_bootstraps_missing_data_branch_without_moving_main(repo):
    baseline = data.prepare(repo.checkout)
    assert baseline == repo.main
    assert git(repo.checkout, "rev-parse", "HEAD") == repo.main
    assert git(repo.checkout, "symbolic-ref", "-q", "HEAD", check=False) == ""
    assert remote_main(repo) == repo.main
    assert git(repo.origin, "show-ref", "--verify", data.DATA_REF, check=False) == ""


def test_prepare_reuses_data_tip_when_source_has_not_moved(repo):
    tip = seed_data(repo, {REPORT: _document("published data")})
    baseline = data.prepare(repo.checkout)
    assert baseline == tip
    assert (repo.checkout / REPORT).read_text() == _document("published data")
    assert remote_main(repo) == repo.main


def test_prepare_merges_current_main_source_and_human_data_edits(repo):
    tip = seed_data(repo, {REPORT: _document("published data")})
    main = advance_main(
        repo, {"source.py": "current source\n", RATCHET: "human revision\n"}
    )
    baseline = data.prepare(repo.checkout)
    assert git(repo.checkout, "show", "-s", "--format=%P", baseline).split() == [
        main,
        tip,
    ]
    assert (repo.checkout / "source.py").read_text() == "current source\n"
    assert (repo.checkout / RATCHET).read_text() == "human revision\n"
    assert (repo.checkout / REPORT).read_text() == _document("published data")
    assert remote_main(repo) == main


def test_prepare_fetches_latest_main_on_each_attempt(repo):
    seed_data(repo, {REPORT: _document("published data")})
    data.prepare(repo.checkout)
    latest = advance_main(repo, {"source.py": "new main source\n"})
    baseline = data.prepare(repo.checkout)
    assert (repo.checkout / "source.py").read_text() == "new main source\n"
    assert data._ancestor(repo.checkout, latest, baseline)
    assert remote_main(repo) == latest


def test_prepare_conflict_leaves_worktree_and_head_unchanged(repo):
    seed_data(repo, {REPORT: _document("bot revision")})
    advance_main(repo, {REPORT: "human revision\n"})
    (repo.checkout / "source.py").write_text("local changes\n")
    status = git(repo.checkout, "status", "--porcelain")
    with pytest.raises(data.DataError, match="merge failed"):
        data.prepare(repo.checkout)
    assert git(repo.checkout, "rev-parse", "HEAD") == repo.main
    assert git(repo.checkout, "status", "--porcelain") == status
    assert (repo.checkout / "source.py").read_text() == "local changes\n"


def test_materialize_missing_branch_preserves_checkout(repo):
    assert data.materialize(repo.checkout) == []
    assert git(repo.checkout, "status", "--porcelain") == ""
    assert git(repo.checkout, "rev-parse", "HEAD") == repo.main


def test_materialize_updates_only_data_and_preserves_index_source_and_head(repo):
    seed_data(repo, {REPORT: _document("published data"), "source.py": "data branch source\n"})
    (repo.checkout / "source.py").write_text("local source edit\n")
    git(repo.checkout, "add", "source.py")
    before_index = git(repo.checkout, "write-tree")
    assert data.materialize(repo.checkout) == [REPORT]
    assert (repo.checkout / REPORT).read_text() == _document("published data")
    assert (repo.checkout / "source.py").read_text() == "local source edit\n"
    assert git(repo.checkout, "write-tree") == before_index
    assert git(repo.checkout, "rev-parse", "HEAD") == repo.main
    assert remote_main(repo) == repo.main


def test_materialize_does_not_replace_human_main_changes_in_broad_scope(repo):
    seed_data(repo, {REPORT: _document("published data")})
    main = advance_main(repo, {RATCHET: "human revision\n"})
    git(repo.checkout, "fetch", "origin", data.MAIN_REF)
    git(repo.checkout, "reset", "--hard", "FETCH_HEAD")
    assert data.materialize(repo.checkout) == [REPORT]
    assert (repo.checkout / RATCHET).read_text() == "human revision\n"
    assert git(repo.checkout, "rev-parse", "HEAD") == main


def test_materialize_handles_new_paths_and_deletions_without_staging(repo):
    new = "dashboard/public/data/new.json"
    seed_data(repo, {REPORT: None, new: _document("new report")})
    assert set(data.materialize(repo.checkout)) == {REPORT, new}
    assert not (repo.checkout / REPORT).exists()
    assert (repo.checkout / new).read_text() == _document("new report")
    assert git(repo.checkout, "diff", "--cached", "--name-only") == ""


def test_materialize_conflict_leaves_checkout_unchanged(repo):
    seed_data(repo, {REPORT: _document("published data")})
    commit(repo.checkout, {REPORT: _document("human report edit")})
    before_head = git(repo.checkout, "rev-parse", "HEAD")
    with pytest.raises(data.DataError, match="merge failed"):
        data.materialize(repo.checkout)
    assert git(repo.checkout, "rev-parse", "HEAD") == before_head
    assert (repo.checkout / REPORT).read_text() == _document("human report edit")
    assert git(repo.checkout, "status", "--porcelain") == ""


def test_materialize_ignores_committed_source_only_conflict(repo):
    seed_data(repo, {REPORT: _document("published data"), "source.py": "new upstream source\n"})
    source = commit(repo.checkout, {"source.py": "feature source\n"})
    before_index = git(repo.checkout, "write-tree")
    assert data.materialize(repo.checkout) == [REPORT]
    assert (repo.checkout / REPORT).read_text() == _document("published data")
    assert (repo.checkout / "source.py").read_text() == "feature source\n"
    assert git(repo.checkout, "rev-parse", "HEAD") == source
    assert git(repo.checkout, "write-tree") == before_index


@pytest.mark.parametrize("edit", ["modified", "deleted", "mode"])
def test_materialize_refuses_uncommitted_data_edits(repo, edit):
    seed_data(repo, {REPORT: _document("published data")})
    path = repo.checkout / REPORT
    if edit == "modified":
        path.write_text(_document("local generated data"))
    elif edit == "deleted":
        path.unlink()
    else:
        path.chmod(0o755)
    status = git(repo.checkout, "status", "--porcelain")
    with pytest.raises(data.DataError, match="local data edits"):
        data.materialize(repo.checkout)
    assert git(repo.checkout, "status", "--porcelain") == status
    assert git(repo.checkout, "rev-parse", "HEAD") == repo.main
    if edit == "modified":
        assert path.read_text() == _document("local generated data")
    elif edit == "deleted":
        assert not path.exists()
    else:
        assert path.stat().st_mode & 0o111


def test_materialize_refuses_staged_data_even_when_matching_remote(repo):
    seed_data(repo, {REPORT: _document("published data")})
    (repo.checkout / REPORT).write_text(_document("published data"))
    git(repo.checkout, "add", REPORT)
    before_index = git(repo.checkout, "write-tree")
    with pytest.raises(data.DataError, match="staged data"):
        data.materialize(repo.checkout)
    assert git(repo.checkout, "write-tree") == before_index
    assert (repo.checkout / REPORT).read_text() == _document("published data")
    assert git(repo.checkout, "rev-parse", "HEAD") == repo.main


def test_materialize_refuses_untracked_data_collision_before_any_restore(repo):
    new = "dashboard/public/data/new.json"
    seed_data(repo, {REPORT: _document("published data"), new: _document("published addition")})
    (repo.checkout / new).write_text(_document("local generated addition"))
    with pytest.raises(data.DataError, match="local data edits"):
        data.materialize(repo.checkout)
    assert (repo.checkout / new).read_text() == _document("local generated addition")
    assert (repo.checkout / REPORT).read_text() == _document("original data")
    assert git(repo.checkout, "diff", "--cached", "--name-only") == ""


def test_materialize_accepts_matching_target_and_remembers_it_for_next_update(repo):
    seed_data(repo, {REPORT: _document("published data")})
    (repo.checkout / REPORT).write_text(_document("published data"))
    assert data.materialize(repo.checkout) == [REPORT]
    assert data.materialize(repo.checkout) == [REPORT]
    state = json.loads(data._state_path(repo.checkout).read_text())
    assert state[REPORT]["oid"] == git(repo.checkout, "hash-object", REPORT)
    assert state[REPORT]["mode"] == "100644"
    advance_data(repo, {REPORT: _document("new published data")})
    assert data.materialize(repo.checkout) == [REPORT]
    assert (repo.checkout / REPORT).read_text() == _document("new published data")
    assert git(repo.checkout, "rev-parse", "HEAD") == repo.main


def test_materialize_refuses_edits_to_previously_materialized_data(repo):
    seed_data(repo, {REPORT: _document("published data")})
    data.materialize(repo.checkout)
    (repo.checkout / REPORT).write_text(_document("new local generated data"))
    advance_data(repo, {REPORT: _document("new published data")})
    with pytest.raises(data.DataError, match="local data edits"):
        data.materialize(repo.checkout)
    assert (repo.checkout / REPORT).read_text() == _document("new local generated data")


def test_materialize_reverts_prior_materialized_data_to_head(repo):
    seed_data(repo, {REPORT: _document("published data")})
    data.materialize(repo.checkout)
    advance_data(repo, {REPORT: _document("original data")})
    assert data.materialize(repo.checkout) == [REPORT]
    assert (repo.checkout / REPORT).read_text() == _document("original data")
    assert git(repo.checkout, "status", "--porcelain") == ""


def test_materialize_deletes_a_previously_materialized_untracked_addition(repo):
    new = "dashboard/public/data/new.json"
    seed_data(repo, {new: _document("published addition")})
    data.materialize(repo.checkout)
    assert (repo.checkout / new).exists()
    assert git(repo.checkout, "ls-files", new) == ""
    advance_data(repo, {new: None})
    assert data.materialize(repo.checkout) == [new]
    assert not (repo.checkout / new).exists()
    assert git(repo.checkout, "status", "--porcelain") == ""


def test_materialization_metadata_is_local_to_each_worktree(repo):
    seed_data(repo, {REPORT: _document("published data")})
    second = repo.checkout.parent / "second-worktree"
    git(repo.checkout, "worktree", "add", "--detach", str(second), repo.main)
    data.materialize(repo.checkout)
    assert data._state_path(repo.checkout).is_file()
    assert not data._state_path(second).exists()
    data.materialize(second)
    assert data._state_path(second).is_file()
    assert data._state_path(second) != data._state_path(repo.checkout)
    assert (second / REPORT).read_text() == _document("published data")


def test_materialize_baseline_keeps_current_source_and_pins_published_data(repo):
    # New main source has reached the data branch, but this reader is still on
    # an older source commit. A baseline must not silently replace that source.
    latest = advance_main(repo, {"source.py": "newer source\n"})
    git(repo.seed, "checkout", "-B", "oracle-data", latest)
    tip = commit(repo.seed, {REPORT: _document("published data")})
    git(repo.seed, "push", "origin", "HEAD:refs/heads/oracle-data")
    assert data.materialize(repo.checkout, baseline=True) == [REPORT]
    assert (repo.checkout / "source.py").read_text() == "original source\n"
    assert (repo.checkout / REPORT).read_text() == _document("published data")
    assert git(repo.checkout, "status", "--porcelain") == ""
    parents = git(repo.checkout, "show", "-s", "--format=%P", "HEAD").split()
    assert parents == [repo.main, tip]
    assert remote_main(repo) == latest


@pytest.mark.parametrize(
    "published", [False, True], ids=["no-data-delta", "published-data"]
)
@pytest.mark.parametrize("edits", ["unstaged", "staged", "both"])
@settings(
    max_examples=4,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(edit=st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=1, max_size=40))
def test_baseline_refuses_tracked_source_edits_without_changing_checkout(
    repo, published, edits, edit
):
    """A detached baseline must never discard tracked work, staged or unstaged."""
    if published and not git(
        repo.origin, "show-ref", "--verify", data.DATA_REF, check=False
    ):
        seed_data(repo, {REPORT: _document("published data")})
    if edits in ("unstaged", "both"):
        (repo.checkout / "source.py").write_text(edit + "\n")
    if edits in ("staged", "both"):
        (repo.checkout / RATCHET).write_text("staged " + edit + "\n")
        git(repo.checkout, "add", RATCHET)
    before = {
        "head": git(repo.checkout, "rev-parse", "HEAD"),
        "index": git(repo.checkout, "write-tree"),
        "status": git(repo.checkout, "status", "--porcelain"),
        "report": (repo.checkout / REPORT).read_bytes(),
    }

    with pytest.raises(
        data.DataError, match="baseline requires a clean tracked checkout"
    ):
        data.materialize(repo.checkout, baseline=True)

    assert git(repo.checkout, "rev-parse", "HEAD") == before["head"]
    assert git(repo.checkout, "write-tree") == before["index"]
    assert git(repo.checkout, "status", "--porcelain") == before["status"]
    assert (repo.checkout / "source.py").read_text() == (
        edit + "\n" if edits in ("unstaged", "both") else "original source\n"
    )
    assert (repo.checkout / RATCHET).read_text() == (
        "staged " + edit + "\n" if edits in ("staged", "both") else "human baseline\n"
    )
    assert (repo.checkout / REPORT).read_bytes() == before["report"]


def test_baseline_records_published_ancestry_even_without_data_delta(repo):
    tip = seed_data(repo, {"source.py": "newer source carried by data\n"})

    assert data.materialize(repo.checkout, baseline=True) == []

    assert data._ancestor(repo.checkout, tip, git(repo.checkout, "rev-parse", "HEAD"))
    assert (repo.checkout / "source.py").read_text() == "original source\n"
    assert git(repo.checkout, "status", "--porcelain") == ""


def test_materialize_fetches_new_data_after_previous_read(repo):
    seed_data(repo, {REPORT: _document("first data")})
    data.materialize(repo.checkout)
    advance_data(repo, {REPORT: _document("second data")})
    data.materialize(repo.checkout)
    assert (repo.checkout / REPORT).read_text() == _document("second data")
    assert git(repo.checkout, "rev-parse", "HEAD") == repo.main


def test_materialize_cli_from_dashboard_uses_repository_relative_paths(repo):
    tip = seed_data(repo, {REPORT: _document("published data")})
    # This subprocess cannot inherit the fixture's isolated reader verifier.
    # Give its tiny file set a genuine binding instead.
    advance_data(
        repo,
        {
            data.SNAPSHOT_PATH: json.dumps(
                data._snapshot_document(repo.seed, tip), sort_keys=True
            )
            + "\n",
        },
    )
    before_index = git(repo.checkout, "write-tree")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "materialize"],
        cwd=repo.checkout / "dashboard",
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert (repo.checkout / REPORT).read_text() == _document("published data")
    assert git(repo.checkout, "write-tree") == before_index
    assert git(repo.checkout, "rev-parse", "HEAD") == repo.main
    assert not (repo.checkout / "dashboard/dashboard").exists()


@pytest.mark.parametrize("command", [data.prepare, data.materialize])
def test_unavailable_remote_fails_instead_of_claiming_branch_absent(repo, command):
    git(repo.checkout, "remote", "set-url", "origin", str(repo.origin / "missing"))
    with pytest.raises(data.DataError, match="cannot read origin"):
        command(repo.checkout)
    assert git(repo.checkout, "rev-parse", "HEAD") == repo.main
    assert git(repo.checkout, "status", "--porcelain") == ""


def test_checkout_optout_avoids_network_but_does_not_disable_prepare(repo, monkeypatch):
    monkeypatch.setenv("AXIOM_ORACLES_DATA_SOURCE", "checkout")
    git(repo.checkout, "remote", "set-url", "origin", str(repo.origin / "missing"))
    assert data.materialize(repo.checkout) == []
    with pytest.raises(data.DataError, match="cannot read origin"):
        data.prepare(repo.checkout)


def test_publish_bootstraps_data_branch_and_leaves_main_unchanged(repo):
    data.prepare(repo.checkout)
    (repo.checkout / KPI).write_text(_document("refreshed kpi"))
    assert data.publish(repo.checkout, group="kpi", message="data: refresh KPI")
    published = git(repo.origin, "rev-parse", data.DATA_REF)
    assert git(repo.origin, "show", f"{published}:{KPI}") == json.dumps("refreshed kpi")
    assert git(repo.origin, "show", f"{published}:{REPORT}") == json.dumps("original data")
    assert remote_main(repo) == repo.main


def test_publish_noop_makes_no_commit_or_branch(repo):
    data.prepare(repo.checkout)
    assert not data.publish(repo.checkout, group="kpi", message="data: refresh KPI")
    assert git(repo.checkout, "rev-parse", "HEAD") == repo.main
    assert git(repo.origin, "show-ref", "--verify", data.DATA_REF, check=False) == ""
    assert remote_main(repo) == repo.main


def test_publish_scope_preserves_unstaged_source_edits(repo):
    tip = seed_data(repo, {REPORT: _document("first data")})
    data.prepare(repo.checkout)
    (repo.checkout / REPORT).write_text(_document("refreshed data"))
    (repo.checkout / "source.py").write_text("local source edit\n")
    assert data.publish(
        repo.checkout, group="dashboard", message="data: refresh report"
    )
    published = git(repo.origin, "rev-parse", data.DATA_REF)
    assert git(repo.origin, "diff", "--name-only", tip, published) == REPORT
    assert (repo.checkout / "source.py").read_text() == "local source edit\n"
    assert remote_main(repo) == repo.main


def test_publish_rejects_staged_files_outside_scope_without_changing_index(repo):
    data.prepare(repo.checkout)
    (repo.checkout / "source.py").write_text("staged source\n")
    git(repo.checkout, "add", "source.py")
    (repo.checkout / KPI).write_text(_document("refreshed kpi"))
    before_index = git(repo.checkout, "write-tree")
    with pytest.raises(data.DataError, match="outside the publication group"):
        data.publish(repo.checkout, group="kpi", message="data: refresh KPI")
    assert git(repo.checkout, "write-tree") == before_index
    assert git(repo.checkout, "rev-parse", "HEAD") == repo.main
    assert remote_main(repo) == repo.main


@pytest.mark.parametrize("branch", ["main", "oracle-data"])
def test_publish_rejects_advanced_source_or_data_before_staging(repo, branch):
    seed_data(repo, {REPORT: _document("first data")})
    baseline = data.prepare(repo.checkout)
    (repo.checkout / KPI).write_text(_document("refreshed kpi"))
    if branch == "main":
        advance_main(repo, {"source.py": "new source\n"})
    else:
        advance_data(repo, {REPORT: _document("concurrent data")})
    before_main = remote_main(repo)
    with pytest.raises(data.DataError, match="advanced"):
        data.publish(repo.checkout, group="kpi", message="data: refresh KPI")
    assert git(repo.checkout, "rev-parse", "HEAD") == baseline
    assert git(repo.checkout, "diff", "--cached", "--name-only") == ""
    assert remote_main(repo) == before_main


def test_publish_accepts_prepared_local_data_branch(repo):
    data.prepare(repo.checkout)
    git(repo.checkout, "switch", "-C", data.DATA_BRANCH)
    (repo.checkout / REPORT).write_text(_document("refreshed data"))
    assert data.publish(
        repo.checkout, group="dashboard", message="data: refresh report"
    )
    assert git(repo.checkout, "symbolic-ref", "HEAD") == data.DATA_REF
    assert git(repo.origin, "show", f"{data.DATA_REF}:{REPORT}") == json.dumps("refreshed data")
    assert remote_main(repo) == repo.main


@pytest.mark.parametrize("branch", ["main", "master", "review"])
def test_publish_refuses_other_attached_checkout(repo, branch):
    git(repo.checkout, "switch", "-C", branch)
    (repo.checkout / KPI).write_text(_document("refreshed kpi"))
    with pytest.raises(data.DataError, match="detached baseline"):
        data.publish(repo.checkout, group="kpi", message="data: refresh KPI")
    assert git(repo.checkout, "rev-parse", "HEAD") == repo.main
    assert git(repo.checkout, "diff", "--cached", "--name-only") == ""
    assert remote_main(repo) == repo.main


@pytest.mark.parametrize(
    "args",
    [
        ["prepare", "main"],
        ["publish", "--group", "dashboard", "--message", "refresh", "--target", "main"],
    ],
)
def test_cli_rejects_arbitrary_publish_target(repo, args):
    result = subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=repo.checkout,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "unrecognized arguments" in result.stderr
    assert remote_main(repo) == repo.main


@pytest.mark.parametrize(
    "parent", ["dashboard", "dashboard/public", "dashboard/public/data"]
)
@pytest.mark.parametrize("operation", ["replace", "delete"])
@pytest.mark.parametrize("baseline", [False, True], ids=["ordinary", "baseline"])
def test_materialize_rejects_every_parent_symlink_before_any_restore(
    repo, parent, operation, baseline
):
    earlier = "closure/de/summary.json"
    seed_data(
        repo,
        {
            earlier: _document("published closure"),
            REPORT: None if operation == "delete" else _document("published replacement"),
        },
    )
    outside = repo.checkout.parent / "external-directory"
    shutil.move(str(repo.checkout / parent), outside)
    (repo.checkout / parent).symlink_to(outside, target_is_directory=True)
    external_report = outside / Path(REPORT).relative_to(parent)
    before_index = git(repo.checkout, "write-tree")

    with pytest.raises(data.DataError):
        data.materialize(repo.checkout, baseline=baseline)

    assert external_report.read_text() == _document("original data")
    assert (repo.checkout / parent).is_symlink()
    assert not (repo.checkout / earlier).exists(), (
        "a path was restored before parent validation"
    )
    assert git(repo.checkout, "write-tree") == before_index
    assert git(repo.checkout, "rev-parse", "HEAD") == repo.main


def test_materialize_rejects_final_file_symlink_even_with_matching_target_bytes(repo):
    seed_data(repo, {REPORT: None, "closure/de/summary.json": _document("published closure")})
    external_report = repo.checkout.parent / "external-report.json"
    external_report.write_text(_document("original data"))
    (repo.checkout / REPORT).unlink()
    (repo.checkout / REPORT).symlink_to(external_report)

    with pytest.raises(data.DataError, match="local data edits"):
        data.materialize(repo.checkout)

    assert (repo.checkout / REPORT).is_symlink()
    assert external_report.read_text() == _document("original data")
    assert not (repo.checkout / "closure/de/summary.json").exists()


@pytest.mark.parametrize(
    "changed", [False, True], ids=["identical", "similarity-detected"]
)
def test_materialize_removes_old_path_for_report_rename(repo, changed):
    original = json.dumps({f"row-{i}": "original report value" for i in range(30)}, indent=2)
    repo.main = advance_main(repo, {REPORT: original})
    git(repo.checkout, "fetch", "origin", data.MAIN_REF)
    git(repo.checkout, "reset", "--hard", "FETCH_HEAD")
    renamed = "dashboard/public/data/renamed.json"
    git(repo.seed, "checkout", "-B", "oracle-data", repo.main)
    git(repo.seed, "mv", REPORT, renamed)
    expected = original.replace("row-29", "changed-row-29") if changed else original
    tip = commit(repo.seed, {renamed: expected})
    # Verify the fixture exercises Git's rename detection instead of an ordinary
    # addition/deletion; the reader must account for both sides of this record.
    assert git(repo.seed, "diff", "--name-status", "-M", repo.main, tip).startswith("R")
    git(repo.seed, "push", "origin", "HEAD:refs/heads/oracle-data")
    git(repo.seed, "checkout", "main")
    before_index = git(repo.checkout, "write-tree")

    assert set(data.materialize(repo.checkout)) == {REPORT, renamed}

    assert (repo.checkout / renamed).read_text() == expected
    assert not (repo.checkout / REPORT).exists(), (
        "old report survived its published rename"
    )
    assert git(repo.checkout, "write-tree") == before_index
    assert git(repo.checkout, "rev-parse", "HEAD") == repo.main


@pytest.mark.parametrize(
    "authored",
    [
        "conformance/README.md",
        "conformance/executable/de-kindergeld-manifest.json",
        "conformance/ratchet.yaml",
        "comparisons/de-worker-dual-oracle/output-dependencies.json",
    ],
)
@pytest.mark.parametrize("baseline", [False, True], ids=["ordinary", "baseline"])
@pytest.mark.parametrize(
    "feature_edit", [False, True], ids=["old-source", "feature-conflict"]
)
def test_reader_excludes_authored_conformance_inputs(
    repo, authored, baseline, feature_edit
):
    initial = _document("initial authored input")
    repo.main = advance_main(repo, {authored: initial})
    git(repo.checkout, "fetch", "origin", data.MAIN_REF)
    git(repo.checkout, "reset", "--hard", "FETCH_HEAD")
    seed_data(repo, {REPORT: _document("first published data")})
    advance_main(
        repo,
        {
            authored: _document("new reviewed authored input"),
            "source.py": "new reviewed source\n",
        },
    )
    data.prepare(repo.seed)
    commit(repo.seed, {REPORT: _document("latest published data")})
    git(repo.seed, "push", "origin", "HEAD:refs/heads/oracle-data")
    git(repo.seed, "checkout", "main")
    expected = _document("feature authored input") if feature_edit else initial
    if feature_edit:
        commit(repo.checkout, {authored: expected})
    source = git(repo.checkout, "rev-parse", "HEAD")
    before_index = git(repo.checkout, "write-tree")

    assert data.materialize(repo.checkout, baseline=baseline) == [REPORT]

    assert (repo.checkout / REPORT).read_text() == _document("latest published data")
    assert (repo.checkout / authored).read_text() == expected
    assert git(repo.checkout, "show", f":{authored}") == expected.strip()
    assert (repo.checkout / "source.py").read_text() == "original source\n"
    assert git(repo.checkout, "show", "HEAD:source.py") == "original source"
    if baseline:
        assert git(repo.checkout, "status", "--porcelain") == ""
        assert git(repo.checkout, "show", f"HEAD:{authored}") == expected.strip()
    else:
        assert git(repo.checkout, "rev-parse", "HEAD") == source
        assert git(repo.checkout, "write-tree") == before_index


@pytest.mark.parametrize("baseline", [False, True], ids=["ordinary", "baseline"])
def test_reader_still_materializes_generated_conformance_artifacts(repo, baseline):
    paths = [
        "conformance/scoreboard.json",
        "conformance/detail/de.json",
        "conformance/history/de/2026-10-14.json",
        "conformance/exercise-census.json",
        "conformance/de-certificate-census.json",
        "conformance/executable/de-kindergeld-status.json",
        "conformance/executable/nz-treasury-incomeexplorer.json",
    ]
    seed_data(
        repo,
        {path: _document(f"published generated artifact {i}") for i, path in enumerate(paths)},
    )
    before_index = git(repo.checkout, "write-tree")

    assert set(data.materialize(repo.checkout, baseline=baseline)) == set(paths)

    for i, path in enumerate(paths):
        assert (
            repo.checkout / path
        ).read_text() == _document(f"published generated artifact {i}")
    assert (repo.checkout / RATCHET).read_text() == "human baseline\n"
    assert (repo.checkout / "source.py").read_text() == "original source\n"
    if baseline:
        assert git(repo.checkout, "status", "--porcelain") == ""
    else:
        assert git(repo.checkout, "write-tree") == before_index
        assert git(repo.checkout, "rev-parse", "HEAD") == repo.main


@pytest.mark.parametrize("baseline", [False, True], ids=["ordinary", "baseline"])
def test_missing_branch_after_materialization_restores_head_and_removes_additions(
    repo, baseline
):
    new = "dashboard/public/data/new.json"
    seed_data(
        repo,
        {REPORT: _document("previously published data"), KPI: None, new: _document("published addition")},
    )
    data.materialize(repo.checkout)
    git(repo.seed, "push", "origin", ":refs/heads/oracle-data")
    before_index = git(repo.checkout, "write-tree")

    if baseline:
        # Plain materialization is a tracked overlay. Verify the new baseline
        # refusal preserves it, then recover through the ordinary reader.
        before_status = git(repo.checkout, "status", "--porcelain")
        with pytest.raises(
            data.DataError, match="baseline requires a clean tracked checkout"
        ):
            data.materialize(repo.checkout, baseline=True)
        assert git(repo.checkout, "status", "--porcelain") == before_status
        assert (repo.checkout / REPORT).read_text() == _document("previously published data")
        assert (repo.checkout / new).read_text() == _document("published addition")
        assert not (repo.checkout / KPI).exists()
        assert git(repo.checkout, "write-tree") == before_index
        assert git(repo.checkout, "rev-parse", "HEAD") == repo.main
        assert set(data.materialize(repo.checkout)) == {REPORT, KPI, new}
        assert data.materialize(repo.checkout, baseline=True) == []
    else:
        assert set(data.materialize(repo.checkout, baseline=baseline)) == {
            REPORT,
            KPI,
            new,
        }

    assert (repo.checkout / REPORT).read_text() == _document("original data")
    assert (repo.checkout / KPI).read_text() == _document("original kpi")
    assert not (repo.checkout / new).exists()
    assert git(repo.checkout, "write-tree") == before_index
    assert git(repo.checkout, "rev-parse", "HEAD") == repo.main
    assert git(repo.checkout, "status", "--porcelain") == ""
    assert data.materialize(repo.checkout, baseline=baseline) == []


@pytest.mark.parametrize("staged", [False, True], ids=["local-edit", "staged-edit"])
def test_missing_branch_recovery_refuses_local_edits_before_restoring_any_path(
    repo, staged
):
    new = "dashboard/public/data/new.json"
    seed_data(
        repo,
        {REPORT: _document("previously published data"), KPI: None, new: _document("published addition")},
    )
    data.materialize(repo.checkout)
    git(repo.seed, "push", "origin", ":refs/heads/oracle-data")
    (repo.checkout / REPORT).write_text(_document("local generated data"))
    if staged:
        git(repo.checkout, "add", REPORT)
    before_index = git(repo.checkout, "write-tree")
    before_status = git(repo.checkout, "status", "--porcelain")

    with pytest.raises(
        data.DataError, match="staged data" if staged else "local data edits"
    ):
        data.materialize(repo.checkout)

    assert (repo.checkout / REPORT).read_text() == _document("local generated data")
    assert not (repo.checkout / KPI).exists()
    assert (repo.checkout / new).read_text() == _document("published addition")
    assert git(repo.checkout, "write-tree") == before_index
    assert git(repo.checkout, "status", "--porcelain") == before_status
    assert git(repo.checkout, "rev-parse", "HEAD") == repo.main


def test_late_push_rejection_keeps_generated_edits_visible_to_unattended_guard(
    repo, monkeypatch
):
    seed_data(repo, {REPORT: _document("first published data")})
    baseline = data.prepare(repo.checkout)
    git(repo.checkout, "switch", "-C", data.DATA_BRANCH)
    (repo.checkout / KPI).write_text(_document("new generated kpi"))
    (repo.checkout / "source.py").write_text("local source edit\n")
    original_git = data._git
    raced = False

    def git_with_race(root, *args, **kwargs):
        nonlocal raced
        if args and args[0] == "push" and not raced:
            raced = True
            advance_data(repo, {REPORT: _document("concurrent published data")})
        return original_git(root, *args, **kwargs)

    monkeypatch.setattr(data, "_git", git_with_race)
    with pytest.raises(data.DataError, match="git push failed"):
        data.publish(repo.checkout, group="kpi", message="data: late contention probe")

    assert raced
    assert git(repo.checkout, "rev-parse", "HEAD") == baseline
    assert (repo.checkout / KPI).read_text() == _document("new generated kpi")
    assert (repo.checkout / "source.py").read_text() == "local source edit\n"
    assert git(repo.checkout, "diff", "--cached", "--name-only") == KPI
    assert git(repo.checkout, "show", f":{KPI}") == json.dumps("new generated kpi")
    assert git(repo.origin, "show", f"{data.DATA_REF}:{KPI}") == json.dumps("original kpi")
    assert remote_main(repo) == repo.main

    # Run the actual unattended preflight against the retained generated edit.
    # Remove the unrelated source edit so only the failed publication stops it.
    (repo.checkout / "source.py").write_text("original source\n")
    regen = repo.checkout / "scripts/regenerate_all.sh"
    regen.parent.mkdir()
    regen.write_text((SCRIPT.parent / "regenerate_all.sh").read_text())
    result = subprocess.run(
        ["sh", str(regen)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 1
    assert "refusing unattended regen with local tracked changes" in result.stdout


def test_materialize_refuses_withheld_checkout_when_data_branch_is_absent(repo):
    commit(repo.checkout, {REPORT: '{"population":"enhanced-frs","mismatches":[{"id":"1"}]}'})
    with pytest.raises(data.DataError, match="publication refused"):
        data.materialize(repo.checkout)


def test_python_publisher_checks_the_committed_tree_before_attempting_a_push(repo, monkeypatch):
    baseline = data.prepare(repo.checkout)
    (repo.checkout / REPORT).write_text(_document("safe candidate"))
    hook = repo.checkout / ".git/hooks/pre-commit"
    hook.write_text(
        "#!/bin/sh\n"
        f"""printf '%s' '{{"population":"enhanced-frs","mismatches":[{{"id":"1"}}]}}' > {REPORT}\n"""
        f"git add -- {REPORT}\n"
    )
    hook.chmod(0o755)
    real_git = data._git

    def refuse_push(root, *args, **kwargs):
        if args[0] == "push":
            pytest.fail("publisher reached the push with an unchecked commit")
        return real_git(root, *args, **kwargs)

    monkeypatch.setattr(data, "_git", refuse_push)
    with pytest.raises(data.DataError, match="publication refused"):
        data.publish(repo.checkout, group="dashboard", message="fixture")
    assert git(repo.checkout, "rev-parse", "HEAD") == baseline


def test_shell_publisher_staging_paths_are_guarded():
    shell = SCRIPT.with_name("commit_refreshed_report.sh").read_text()
    derived = re.search(r"^derived_paths=\(\n(.*?)^\)", shell, re.MULTILINE | re.DOTALL)
    assert derived
    unguarded = [
        path for path in shlex.split(derived[1], comments=True)
        if not data._in_scope(path, data.PUBLICATION_PATHS)
    ]
    assert not unguarded


def check_tree(root: Path, rev: str, *, script: Path = SCRIPT):
    return subprocess.run(
        [sys.executable, str(script), "check-tree", rev],
        cwd=root, capture_output=True, text=True, check=False,
    )


@pytest.mark.parametrize(
    "path", ["conformance/probe.json", "comparisons/de-worker-dual-oracle/probe.json"]
)
def test_check_tree_refuses_withheld_records_in_shell_staging_paths(repo, path):
    withheld = json.dumps({"population": "enhanced-frs", "mismatches": [{"id": "fixture"}]})
    clean = commit(repo.checkout, {"tests/probe.json": withheld})
    assert check_tree(repo.checkout, clean).returncode == 0

    candidate = commit(repo.checkout, {path: withheld})
    result = check_tree(repo.checkout, candidate)
    assert result.returncode == 1
    assert f"{path}: record-level mismatches of a withheld population" in result.stderr


def test_python_publisher_soft_resets_when_a_hook_adds_a_file_outside_the_group(
    repo, monkeypatch
):
    baseline = data.prepare(repo.checkout)
    (repo.checkout / KPI).write_text(_document("safe candidate"))
    hook = repo.checkout / ".git/hooks/pre-commit"
    hook.write_text(
        "#!/bin/sh\n"
        f"""printf '%s\\n' '{{"fixture":true}}' > {REPORT}\n"""
        f"git add -- {REPORT}\n"
    )
    hook.chmod(0o755)
    real_git = data._git

    def refuse_push(root, *args, **kwargs):
        if args[0] == "push":
            pytest.fail("publisher attempted to push an out-of-scope change")
        return real_git(root, *args, **kwargs)

    monkeypatch.setattr(data, "_git", refuse_push)
    with pytest.raises(data.DataError, match="committed files outside the publication group"):
        data.publish(repo.checkout, group="kpi", message="fixture")
    assert git(repo.checkout, "rev-parse", "HEAD") == baseline
    assert set(git(repo.checkout, "diff", "--cached", "--name-only").splitlines()) == {
        KPI, REPORT,
    }


@pytest.mark.parametrize("literal_suffix", [False, True], ids=["subtree", "literal-suffix"])
def test_check_tree_requires_a_commit(repo, literal_suffix):
    if literal_suffix:
        commit(repo.checkout, {"dashboard^{commit}/fixture.json": "{}\n"})
    result = check_tree(repo.checkout, "HEAD:dashboard")
    assert result.returncode == 1
    assert "FAILED: check-tree requires a commit revision" in result.stderr


def test_check_tree_refuses_a_rule_checked_out_as_link_text(repo):
    script = repo.checkout / "scripts" / SCRIPT.name
    script.parent.mkdir()
    shutil.copy2(SCRIPT, script)
    rule = repo.checkout / "axiom_oracles/comparison/record_level.py"
    rule.parent.mkdir(parents=True)
    rule.symlink_to("../../dashboard/scripts/record_level.py")
    git(repo.checkout, "add", "--", str(rule))
    git(repo.checkout, "config", "core.symlinks", "false")
    rule.unlink()
    git(repo.checkout, "checkout-index", "--", str(rule.relative_to(repo.checkout)))
    assert not rule.is_symlink()

    result = check_tree(repo.checkout, "HEAD", script=script)
    assert result.returncode == 1
    assert "FAILED: cannot load the record-level rule" in result.stderr
    assert "publication refused" in result.stderr


@pytest.mark.skipif(os.name != "posix", reason="requires byte filenames")
def test_check_tree_refuses_non_utf8_publication_paths(repo):
    path = data.DASHBOARD_DATA + os.fsdecode(b"probe-\xff.json")
    candidate = commit(repo.checkout, {path: "{}\n"})
    result = check_tree(repo.checkout, candidate)
    assert result.returncode == 1
    assert "FAILED: cannot decode a publication tree path as UTF-8" in result.stderr
    assert "publication refused" in result.stderr
