"""Fail-closed checksum and clean-tree verification tests for SCOPE #2c.

Covers:
1. ``read_taxsim_csv``: required ``expected_sha256``, equal-length same-name
   swap rejected before CSV parsing, and symlink refusal (``O_NOFOLLOW``).
2. ``_load_dataset_codes`` (ACCESS NYC): required ``expected_sha256``,
   equal-length same-name swap rejected before decoding/JSON parsing for both
   local file and HTTP payload, and symlink refusal.
3. ``scripts/run_comparison.py``:
   - ``_verify_declared_pins`` rejects dirty tracked changes, untracked files,
     invalid hex revisions, and mismatched tree pins at unchanged HEAD.
   - ``_ensure_rulespec_us_checkout`` refuses unpinned default-branch clones
     unless ``allow_unpinned=True``, rejects non-hex revisions (e.g. ``main``),
     and verifies clean detached checkouts at the pinned SHA.
"""

from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
from pathlib import Path

import click
import pytest
import yaml

from axiom_oracles import cli
from axiom_oracles.populations.taxsim_csv import (
    TaxsimCsvIntegrityError,
    read_taxsim_csv,
)

REPO_ROOT = Path(__file__).resolve().parents[1]

_GIT_IDENTITY = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "loader-checksum-test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "loader-checksum-test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}


@pytest.fixture(autouse=True)
def _hermetic_git(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key, raising=False)
    for key, value in _GIT_IDENTITY.items():
        monkeypatch.setenv(key, value)


def _load_run_comparison():
    spec = importlib.util.spec_from_file_location(
        "run_comparison_2c_test",
        REPO_ROOT / "scripts" / "run_comparison.py",
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _init_repo(path: Path, filename: str = "law.yaml", content: str = "rate: 1\n") -> tuple[str, str]:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "--quiet", str(path)], check=True)
    git = ["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@t"]
    (path / filename).write_text(content)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "--quiet", "-m", "init"], check=True)
    head = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    tree = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "HEAD^{tree}"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return head, tree


def test_read_taxsim_csv_rejects_unpinned_swap_and_symlink_before_parse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = b"taxsimid,year,state,mstat,pwages\n101,2024,6,1,50000\n"
    swapped = b"taxsimid,year,state,mstat,pwages\n101,2024,6,1,60000\n"
    assert len(original) == len(swapped)

    csv_path = tmp_path / "cases.csv"
    csv_path.write_bytes(swapped)

    def _boom(*_args, **_kwargs):
        raise AssertionError("csv.reader must not run before SHA-256 verification")

    monkeypatch.setattr(csv, "reader", _boom)

    # 1. Missing expected_sha256 rejected before parsing.
    with pytest.raises(TaxsimCsvIntegrityError, match="requires expected_sha256"):
        read_taxsim_csv(csv_path)

    # 2. Equal-length same-name swap rejected before csv.reader runs.
    with pytest.raises(TaxsimCsvIntegrityError, match="failed its sha256 check"):
        read_taxsim_csv(csv_path, expected_sha256=_sha256(original))

    # 3. Symlink to valid matching file refused via O_NOFOLLOW.
    real_path = tmp_path / "real.csv"
    real_path.write_bytes(original)
    link_path = tmp_path / "link.csv"
    link_path.symlink_to(real_path)
    with pytest.raises(TaxsimCsvIntegrityError, match="symlink"):
        read_taxsim_csv(link_path, expected_sha256=_sha256(original))


def test_load_dataset_codes_file_and_http_reject_unpinned_swap_and_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    orig_text = b"S2R001\nS2R002\n"
    swap_text = b"S2R001\nS2R003\n"
    assert len(orig_text) == len(swap_text)

    codes_file = tmp_path / "codes.txt"
    codes_file.write_bytes(swap_text)

    # Missing pin rejected.
    with pytest.raises(click.ClickException, match="--dataset-codes-sha256"):
        cli._load_dataset_codes("", codes_file)

    # Equal-length swap rejected.
    with pytest.raises(click.ClickException, match="failed sha256 check"):
        cli._load_dataset_codes("", codes_file, expected_sha256=_sha256(orig_text))

    # Matching file succeeds.
    codes_file.write_bytes(orig_text)
    assert cli._load_dataset_codes("", codes_file, expected_sha256=_sha256(orig_text)) == {
        "S2R001",
        "S2R002",
    }

    # Symlink refused even when bytes match pin.
    link_file = tmp_path / "codes-link.txt"
    link_file.symlink_to(codes_file)
    with pytest.raises(click.ClickException, match="symlink"):
        cli._load_dataset_codes("", link_file, expected_sha256=_sha256(orig_text))

    # HTTP payload: equal-length swap rejected BEFORE json.loads.
    orig_json = json.dumps([{"program_code": "S2R001"}]).encode("utf-8")
    swap_json = json.dumps([{"program_code": "S2R002"}]).encode("utf-8")
    assert len(orig_json) == len(swap_json)

    class _FakeResp:
        def __init__(self, content: bytes) -> None:
            self.content = content

        def raise_for_status(self) -> None:
            return None

    import requests

    monkeypatch.setattr(requests, "get", lambda *_a, **_k: _FakeResp(swap_json))
    monkeypatch.setattr(
        cli.json,
        "loads",
        lambda *_a, **_k: (_ for _ in ()).throw(
            AssertionError("json.loads must not run before SHA-256 verification")
        ),
    )
    with pytest.raises(click.ClickException, match="failed sha256 check"):
        cli._load_dataset_codes(
            "https://example.test/codes.json",
            None,
            expected_sha256=_sha256(orig_json),
        )


def test_verify_declared_pins_rejects_dirty_and_untracked_trees_at_unchanged_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AXIOM_RULESPEC_US_ROOT", raising=False)
    rc = _load_run_comparison()
    engine = tmp_path / "axiom-rules-engine"
    rulespec = tmp_path / "rulespec-us"
    engine_head, engine_tree = _init_repo(engine, "Cargo.toml", "v = 1\n")
    rs_head, rs_tree = _init_repo(rulespec, "law.yaml", "rate: 1\n")

    cfg = {
        "runner": {
            "axiom_rules_repo": str(engine),
            "axiom_rules_repo_revision": engine_head,
            "axiom_rules_repo_tree": engine_tree,
            "parameters": {
                "axiom_rulespec_repo_roots": str(rulespec),
                "axiom_rulespec_repo_roots_revision": rs_head,
                "axiom_rulespec_repo_roots_tree": rs_tree,
            },
        }
    }
    # Clean pinned checkouts pass.
    rc._verify_declared_pins(cfg)

    # Tracked modification at unchanged HEAD fails closed.
    (rulespec / "law.yaml").write_text("rate: 2\n")
    with pytest.raises(SystemExit, match="working-tree changes"):
        rc._verify_declared_pins(cfg)
    (rulespec / "law.yaml").write_text("rate: 1\n")

    # Untracked file at unchanged HEAD also fails closed.
    stray = rulespec / "untracked.yaml"
    stray.write_text("extra: true\n")
    with pytest.raises(SystemExit, match="working-tree changes"):
        rc._verify_declared_pins(cfg)
    stray.unlink()

    # Tracked dirty engine checkout fails closed.
    (engine / "Cargo.toml").write_text("v = 2\n")
    with pytest.raises(SystemExit, match="working-tree changes"):
        rc._verify_declared_pins(cfg)
    (engine / "Cargo.toml").write_text("v = 1\n")

    # Wrong tree pin at matching HEAD fails closed.
    bad_tree = "0" * 40 if rs_tree != "0" * 40 else "1" * 40
    cfg_bad_tree = {
        "runner": {
            "parameters": {
                "axiom_rulespec_repo_roots": str(rulespec),
                "axiom_rulespec_repo_roots_revision": rs_head,
                "axiom_rulespec_repo_roots_tree": bad_tree,
            }
        }
    }
    with pytest.raises(SystemExit, match="pinned tree"):
        rc._verify_declared_pins(cfg_bad_tree)


def test_ensure_rulespec_us_checkout_refuses_unpinned_by_default(tmp_path: Path) -> None:
    rc = _load_run_comparison()
    remote = tmp_path / "remote"
    head, _ = _init_repo(remote, "law.yaml", "v1\n")

    # Omitting revision without allow_unpinned=True fails closed before cloning.
    with pytest.raises(SystemExit, match="pinned commit revision"):
        rc._ensure_rulespec_us_checkout(remote.as_uri())

    # Branch name instead of hex commit SHA fails closed.
    with pytest.raises(SystemExit, match="hex commit SHA"):
        rc._ensure_rulespec_us_checkout(remote.as_uri(), "main")

    # Pinned commit SHA succeeds and yields a clean checkout at that exact SHA.
    subprocess.run(
        ["git", "-C", str(remote), "config", "uploadpack.allowAnySHA1InWant", "true"],
        check=True,
    )
    cloned = rc._ensure_rulespec_us_checkout(remote.as_uri(), head)
    assert rc._git_toplevel_head(cloned) == head

    # Explicit opt-in allow_unpinned=True works for intentionally floating suites.
    floating = rc._ensure_rulespec_us_checkout(remote.as_uri(), None, allow_unpinned=True)
    assert rc._git_toplevel_head(floating) == head


def test_verify_declared_pins_catches_skip_worktree_and_override_and_malformed_pins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AXIOM_RULESPEC_US_ROOT", raising=False)
    rc = _load_run_comparison()
    rulespec = tmp_path / "clean-root" / "rulespec-us"
    rs_head, rs_tree = _init_repo(rulespec, "law.yaml", "rate: 1\n")

    cfg = {
        "runner": {
            "parameters": {
                "axiom_rulespec_repo_roots": str(rulespec.parent),
                "axiom_rulespec_repo_roots_revision": rs_head,
                "axiom_rulespec_repo_roots_tree": rs_tree,
            }
        }
    }
    rc._verify_declared_pins(cfg)

    # 1. Tracked edit hidden by skip-worktree still fails via worktree_attestation.
    subprocess.run(
        ["git", "-C", str(rulespec), "update-index", "--skip-worktree", "law.yaml"],
        check=True,
    )
    (rulespec / "law.yaml").write_text("rate: 999\n")
    with pytest.raises(SystemExit, match="clean worktree attestation"):
        rc._verify_declared_pins(cfg)
    (rulespec / "law.yaml").write_text("rate: 1\n")
    subprocess.run(
        ["git", "-C", str(rulespec), "update-index", "--no-skip-worktree", "law.yaml"],
        check=True,
    )

    # 2. AXIOM_RULESPEC_US_ROOT override is verified alongside configured roots.
    override_dir = tmp_path / "override" / "rulespec-us"
    _init_repo(override_dir, "law.yaml", "rate: 2\n")
    monkeypatch.setenv("AXIOM_RULESPEC_US_ROOT", str(override_dir))
    with pytest.raises(SystemExit, match="refusing to run a drifted checkout"):
        rc._verify_declared_pins(cfg)
    monkeypatch.delenv("AXIOM_RULESPEC_US_ROOT", raising=False)

    # 3. Empty revision declaration fails closed instead of silently disabling checks.
    with pytest.raises(SystemExit, match="empty/invalid"):
        rc._verify_declared_pins(
            {
                "runner": {
                    "parameters": {
                        "axiom_rulespec_repo_roots": str(rulespec.parent),
                        "axiom_rulespec_repo_roots_revision": "",
                    }
                }
            }
        )

    # 4. Tree-only declaration without revision fails closed.
    with pytest.raises(SystemExit, match="declared without axiom_rulespec_repo_roots_revision"):
        rc._verify_declared_pins(
            {
                "runner": {
                    "parameters": {
                        "axiom_rulespec_repo_roots": str(rulespec.parent),
                        "axiom_rulespec_repo_roots_tree": "0" * 40,
                    }
                }
            }
        )
    with pytest.raises(SystemExit, match="declared without axiom_rules_repo_revision"):
        rc._verify_declared_pins(
            {
                "runner": {
                    "axiom_rules_repo": str(rulespec),
                    "axiom_rules_repo_tree": "0" * 40,
                }
            }
        )


def test_parse_allow_unpinned_rulespec_requires_literal_bool() -> None:
    rc = _load_run_comparison()
    assert rc._parse_allow_unpinned_rulespec({}, {}) is False
    assert rc._parse_allow_unpinned_rulespec({"allow_unpinned_rulespec": True}, {}) is True
    assert rc._parse_allow_unpinned_rulespec({}, {"allow_unpinned_rulespec": False}) is False

    for bad in ("false", "true", "yes", 1, 0):
        with pytest.raises(SystemExit, match="boolean"):
            rc._parse_allow_unpinned_rulespec({"allow_unpinned_rulespec": bad}, {})

    # Both intentionally floating comparison suites declare a literal boolean opt-in.
    for rel in ("comparisons/fiit-ecps.yaml", "comparisons/us-snap-abawd-grid.yaml"):
        cfg = yaml.safe_load((REPO_ROOT / rel).read_text())
        runner = cfg.get("runner") or {}
        params = runner.get("parameters") or {}
        assert rc._parse_allow_unpinned_rulespec(runner, params) is True


def test_taxsim_csv_cli_args_preserves_symlink_for_nofollow(tmp_path: Path) -> None:
    rc = _load_run_comparison()
    real_csv = tmp_path / "real.csv"
    content = b"taxsimid,year,state,mstat,pwages\n101,2024,6,1,50000\n"
    real_csv.write_bytes(content)
    link_csv = tmp_path / "link.csv"
    link_csv.symlink_to(real_csv)

    digest = _sha256(content)
    args = rc._taxsim_csv_cli_args(
        {"taxsim_csv": {"path": str(link_csv), "sha256": digest}},
        "taxsim-csv",
    )
    passed_path = Path(args[args.index("--taxsim-csv") + 1])
    assert passed_path.is_symlink()
    with pytest.raises(TaxsimCsvIntegrityError, match="symlink"):
        read_taxsim_csv(passed_path, expected_sha256=digest)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="os.mkfifo unavailable")
def test_local_loaders_reject_fifo_without_blocking(tmp_path: Path) -> None:
    fifo_path = tmp_path / "named.fifo"
    os.mkfifo(fifo_path)
    digest = "0" * 64

    with pytest.raises(TaxsimCsvIntegrityError, match="regular file"):
        read_taxsim_csv(fifo_path, expected_sha256=digest)

    with pytest.raises(click.ClickException, match="non-regular"):
        cli._load_dataset_codes("", fifo_path, expected_sha256=digest)


def test_verify_declared_pins_matches_canonical_engine_root_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AXIOM_RULESPEC_US_ROOT", raising=False)
    rc = _load_run_comparison()

    # 1. Lifting a non-canonical rulespec-* path to its parent catches a drifted
    # canonical rulespec-us sibling that the engine actually selects.
    shared = tmp_path / "shared"
    old_checkout = shared / "rulespec-us-old"
    live_checkout = shared / "rulespec-us"
    rev_a, _ = _init_repo(old_checkout, "law.yaml", "rate: 1\n")
    _init_repo(live_checkout, "law.yaml", "rate: 2\n")
    with pytest.raises(SystemExit, match="refusing to run a drifted checkout"):
        rc._verify_declared_pins(
            {
                "runner": {
                    "parameters": {
                        "axiom_rulespec_repo_roots": str(old_checkout),
                        "axiom_rulespec_repo_roots_revision": rev_a,
                    }
                }
            }
        )

    # 2. Conversely, an unrelated non-canonical rulespec-us-old sibling does not
    # block a valid pinned comparison when canonical rulespec-us matches.
    valid = tmp_path / "valid"
    canonical_us = valid / "rulespec-us"
    pinned_rev, _ = _init_repo(canonical_us, "law.yaml", "rate: 1\n")
    _init_repo(valid / "rulespec-us-old", "law.yaml", "rate: 9\n")
    rc._verify_declared_pins(
        {
            "runner": {
                "parameters": {
                    "axiom_rulespec_repo_roots": str(valid),
                    "axiom_rulespec_repo_roots_revision": pinned_rev,
                }
            }
        }
    )

    # 3. An effective canonical rulespec-us directory without .git metadata
    # fails closed instead of being silently skipped.
    nogit = tmp_path / "nogit"
    (nogit / "rulespec-us").mkdir(parents=True)
    (nogit / "rulespec-us" / "law.yaml").write_text("rate: 1\n")
    with pytest.raises(SystemExit, match="is not a git checkout"):
        rc._verify_declared_pins(
            {
                "runner": {
                    "parameters": {
                        "axiom_rulespec_repo_roots": str(nogit),
                        "axiom_rulespec_repo_roots_revision": pinned_rev,
                    }
                }
            }
        )

    # 4. A nested override under a rulespec-* parent (/work/rulespec-snapshot/rulespec-us)
    # lifts to /work just like adapters/axiom/runner.py, catching a drifted /work/rulespec-us.
    nested_work = tmp_path / "nested-work"
    nested_override = nested_work / "rulespec-snapshot" / "rulespec-us"
    nested_rev, _ = _init_repo(nested_override, "law.yaml", "rate: 1\n")
    _init_repo(nested_work / "rulespec-us", "law.yaml", "rate: 2\n")
    clean_base = tmp_path / "nested-base"
    shutil.copytree(nested_override, clean_base / "rulespec-us")
    monkeypatch.setenv("AXIOM_RULESPEC_US_ROOT", str(nested_override))
    with pytest.raises(SystemExit, match="refusing to run a drifted checkout"):
        rc._verify_declared_pins(
            {
                "runner": {
                    "parameters": {
                        "axiom_rulespec_repo_roots": str(clean_base),
                        "axiom_rulespec_repo_roots_revision": nested_rev,
                    }
                }
            }
        )
    monkeypatch.delenv("AXIOM_RULESPEC_US_ROOT", raising=False)

    # 5. A symlink named rulespec-uk pointing to a non-canonical target (rulespec-uk-old)
    # is excluded by canonical engine discovery and does not block a valid pinned run.
    sym_root = tmp_path / "sym-root"
    sym_us = sym_root / "rulespec-us"
    sym_rev, _ = _init_repo(sym_us, "law.yaml", "rate: 1\n")
    drifted_target = tmp_path / "rulespec-uk-old"
    _init_repo(drifted_target, "law.yaml", "rate: 99\n")
    (sym_root / "rulespec-uk").symlink_to(drifted_target)
    rc._verify_declared_pins(
        {
            "runner": {
                "parameters": {
                    "axiom_rulespec_repo_roots": str(sym_root),
                    "axiom_rulespec_repo_roots_revision": sym_rev,
                }
            }
        }
    )

    # 6. Non-canonical AXIOM_RULESPEC_US_ROOT (excluded by canonical engine
    # discovery) does not block a valid pinned comparison when effective roots match.
    unused_override = tmp_path / "unused-override-parent" / "rulespec-us-worktree"
    _init_repo(unused_override, "law.yaml", "rate: 77\n")
    monkeypatch.setenv("AXIOM_RULESPEC_US_ROOT", str(unused_override))
    rc._verify_declared_pins(
        {
            "runner": {
                "parameters": {
                    "axiom_rulespec_repo_roots": str(valid),
                    "axiom_rulespec_repo_roots_revision": pinned_rev,
                }
            }
        }
    )
    monkeypatch.delenv("AXIOM_RULESPEC_US_ROOT", raising=False)

    # 7. Provenance checkout discovery shares the same nested-override lifting.
    monkeypatch.setenv("AXIOM_RULESPEC_US_ROOT", str(nested_override))
    provenance_roots = rc._declared_repo_root_checkouts(
        {"axiom_rulespec_repo_roots": str(clean_base)}
    )
    assert provenance_roots[0] == str((nested_work / "rulespec-us").resolve())
    monkeypatch.delenv("AXIOM_RULESPEC_US_ROOT", raising=False)

    # 8. Composed-suite direct rulespec_roots are verified alongside repo roots.
    drifted_compose = tmp_path / "drifted-compose" / "rulespec-us"
    _init_repo(drifted_compose, "law.yaml", "rate: 55\n")
    with pytest.raises(SystemExit, match="refusing to run a drifted checkout"):
        rc._verify_declared_pins(
            {
                "runner": {
                    "parameters": {
                        "axiom_rulespec_repo_roots": str(valid),
                        "axiom_rulespec_repo_roots_revision": pinned_rev,
                        "rulespec_roots": [str(drifted_compose)],
                    }
                }
            }
        )

    # 9. Runner-level axiom_rulespec_repo_roots is rejected (execution reads only parameters).
    with pytest.raises(SystemExit, match="under runner.parameters"):
        rc._verify_declared_pins(
            {
                "runner": {
                    "axiom_rulespec_repo_roots": str(valid),
                    "axiom_rulespec_repo_roots_revision": pinned_rev,
                }
            }
        )


def test_upstream_rulespec_pin_resolution_rejects_incomplete_and_split_brain() -> None:
    rc = _load_run_comparison()

    # Empty rulespec_upstream_sha fails closed even when allow_unpinned_rulespec=True.
    with pytest.raises(SystemExit, match="empty/invalid"):
        rc._resolve_upstream_rulespec_pin(
            {"allow_unpinned_rulespec": True},
            {"rulespec_upstream_sha": ""},
        )

    # Tree-only declaration fails closed before floating opt-in is considered.
    with pytest.raises(SystemExit, match="without rulespec_upstream_sha"):
        rc._resolve_upstream_rulespec_pin(
            {"allow_unpinned_rulespec": True},
            {"rulespec_upstream_tree": "a" * 40},
        )

    # Runner-level rulespec_upstream_sha is rejected so execution matches affected_map.
    with pytest.raises(SystemExit, match="under runner.parameters"):
        rc._resolve_upstream_rulespec_pin(
            {"rulespec_upstream_sha": "a" * 40},
            {"rulespec_upstream_sha": "b" * 40},
        )

    # _ensure_rulespec_us_checkout itself also rejects empty revision / tree-only even when allow_unpinned=True.
    with pytest.raises(SystemExit, match="empty/invalid"):
        rc._ensure_rulespec_us_checkout("https://example.test/r.git", "", allow_unpinned=True)
    with pytest.raises(SystemExit, match="expected_tree requires a pinned commit revision"):
        rc._ensure_rulespec_us_checkout(
            "https://example.test/r.git",
            None,
            allow_unpinned=True,
            expected_tree="a" * 40,
        )


def test_federal_and_snap_grids_reject_malformed_upstream_pins_with_local_roots(
    tmp_path: Path,
) -> None:
    rc = _load_run_comparison()
    local_root = tmp_path / "rulespec-us"
    _init_repo(local_root, "law.yaml", "rate: 1\n")
    # Commit the ABAWD fixture so SNAP local-root selection actually succeeds.
    abawd_fixture = local_root / rc._ABAWD_FIXTURE_RELPATH
    abawd_fixture.parent.mkdir(parents=True, exist_ok=True)
    abawd_fixture.write_text("cases: []\n")
    subprocess.run(["git", "-C", str(local_root), "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", str(local_root), "commit", "--quiet", "-m", "add abawd fixture"],
        check=True,
    )
    assert rc._rulespec_checkout_unclean_reason(local_root) is None

    base_params = {
        "policyengine_version": "4.18.9",
        "policyengine_us_version": "1.767.3",
        "policyengine_core_version": "3.30.3",
        "rulespec_roots": [str(local_root)],
        "policy": "us/test",
    }

    with pytest.raises(SystemExit, match="empty/invalid"):
        rc._run_federal_tax_liability_grid(
            {"parameters": {**base_params, "rulespec_upstream_sha": ""}},
            tmp_path / "out.json",
        )
    with pytest.raises(SystemExit, match="under runner.parameters"):
        rc._run_federal_tax_liability_grid(
            {"rulespec_upstream_sha": "a" * 40, "parameters": dict(base_params)},
            tmp_path / "out.json",
        )
    with pytest.raises(SystemExit, match="not axiom_rulespec_repo_roots_revision"):
        rc._run_federal_tax_liability_grid(
            {"parameters": {**base_params, "axiom_rulespec_repo_roots_revision": "a" * 40}},
            tmp_path / "out.json",
        )
    with pytest.raises(SystemExit, match="empty/invalid"):
        rc._run_snap_abawd_boundary_grid(
            {"parameters": {**base_params, "rulespec_upstream_sha": ""}},
            tmp_path / "out.json",
        )
    with pytest.raises(SystemExit, match="under runner.parameters"):
        rc._run_snap_abawd_boundary_grid(
            {"rulespec_upstream_sha": "a" * 40, "parameters": dict(base_params)},
            tmp_path / "out.json",
        )
    with pytest.raises(SystemExit, match="not axiom_rulespec_repo_roots_revision"):
        rc._run_snap_abawd_boundary_grid(
            {"parameters": {**base_params, "axiom_rulespec_repo_roots_revision": "a" * 40}},
            tmp_path / "out.json",
        )
