"""List assignments with 'python .github/scripts/ci_tests.py plan' at the repo root.

CI passes the job ID instead, or 'collect' to require that every job in the plan
succeeded, no more and no fewer. Only refresh jobs load this file as a pytest
plugin, so the split follows actual collection, including parametrized cases.
"""

import json
import os
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path


REFRESH = "tests/test_commit_refreshed_report.py"
REFRESH_JOBS = ("refresh-1", "refresh-2", "refresh-3", "refresh-4")
SUITE_JOBS = ("suite-1", "suite-2")
WORKERS = 2  # At most two sets of publication clones on a runner.

# Seconds in run 52577054999. Hints affect balance only. Use the mean of the
# remaining files (roughly two seconds including startup) for new ones.
SECONDS = {
    "tests/test_fiit_ecps_eitc_attribution.py": 158,
    "tests/test_oracle_data_snapshot_properties.py": 144,
    "tests/test_case_grids.py": 104,
    "tests/test_investment_income_case_surface.py": 71,
    "tests/test_snap_qc_replay.py": 69,
    "tests/test_de_closure_ledger.py": 48,
    "tests/test_oracle_data_snapshots.py": 44,
    "tests/test_pe_axiom_standard.py": 34,
    "tests/test_dk_comparison_config.py": 34,
    "tests/test_time_tests.py": 30,
    "tests/test_oracle_data_conflicts.py": 28,
    "tests/test_exercise_census.py": 23,
    "tests/test_stale_bundle.py": 20,
    "tests/bridges/test_nc_2026_resident_core_oracle.py": 19,
    "tests/test_snap_program_grid.py": 18,
    "tests/bridges/test_policyengine_coverage.py": 18,
    "tests/bridges/test_state_tax_populace_runner.py": 14,
    "tests/test_dirty_tree_provenance.py": 14,
    "tests/test_affected_map.py": 14,
    "tests/test_reconcile_ca_snap_423_dispositions.py": 14,
    "tests/test_threshold_straddle.py": 13,
}

# Approximate passes over the corpus. A typical publication regenerates,
# verifies and checks the pushed tip (3). Count both legs and rejected pushes.
PASSES = {
    "test_publish_two_bundles_makes_one_commit": 7,
    "test_concurrent_siblings_never_leave_data_branch_stale": 6,
    "test_racing_pusher_converges_when_remote_advances_mid_push": 5,
    "test_rejected_push_retries_by_rebuilding_on_tip": 5,
    "test_publish_retries_after_a_rejected_push": 5,
    "test_first_time_reports_from_racing_legs_merge_manifest": 5,
    "test_first_time_reports_race_when_head_has_no_manifest": 5,
    "test_exhausted_retries_fail_loudly": 4,
    "test_reemission_over_a_reemission_pushes_nothing": 4,
    "test_pack_writes_a_bundle_and_never_touches_git_remotes": 2,
    "test_pack_ratchet_refusal_packs_nothing_and_fails": 2,
    "test_publish_ratchet_refusal_names_every_suite_and_pushes_nothing": 2,
    "test_pack_with_nothing_changed_packs_nothing": 1,
    "test_vacuous_gate_crash_refuses_push": 1,
    # Early refusals, empty bundles and structural checks do no regeneration.
    "test_pack_rejects_new_report_without_resolved_engine": 0.1,
    "test_publish_rejects_unresolved_engine_in_prepacked_bundle": 0.1,
    "test_publish_rejects_a_bundle_path_outside_the_derived_trees": 0.1,
    "test_publish_with_zero_bundles_is_a_noop": 0.1,
    "test_rulespec_fixture_uses_test_temporary_directory": 0.1,
    "test_fixture_clones_materialize_branch_blobs_modes_and_isolated_copies": 0.1,
    "test_de_refresh_chain_is_ordered_checked_and_staged": 0.1,
    "test_reemission_guard_runs_on_every_attempt_before_regeneration": 0.1,
    "test_generic_publication_check_validates_engine_identity": 0.1,
    "test_invalid_publication_target_fails_before_any_git_command": 0.1,
    "test_pack_never_fetches_resets_commits_or_pushes": 0.1,
}


def distribute(names, groups, weight):
    """Assign the largest items first, breaking ties deterministically."""
    assignments = {group: [] for group in groups}
    loads = dict.fromkeys(groups, 0)
    for name in sorted(names, key=lambda name: (-weight(name), name)):
        group = min(loads, key=loads.get)
        assignments[group].append(name)
        loads[group] += weight(name)
    return assignments


def check_partition(names, groups, unit):
    counts = Counter(name for group in groups.values() for name in group)
    missing = set(names) - counts.keys()
    extra = counts.keys() - set(names)
    duplicates = [name for name, count in counts.items() if count > 1]
    if missing or extra or duplicates:
        raise ValueError(f"{missing=}, {extra=}, {duplicates=}")
    print(f"{len(counts)} {unit} in {len(groups)} groups, 0 duplicates, 0 missing", flush=True)


def discover():
    # Both default Python filename patterns under pyproject.toml's testpaths.
    return {
        path.as_posix()
        for path in Path("tests").rglob("*.py")
        if path.is_file() and (path.match("test_*.py") or path.match("*_test.py"))
    }


def file_plan(files):
    # Conformance and mutants edit tracked files. Each gets exclusive use of its
    # checkout, with conformance running after the checks and before uv build.
    groups = {
        "checks": ["tests/test_conformance.py"],
        "mutants": ["tests/test_certification_mutants.py"],
        "refresh": [REFRESH],
    }
    rest = files.difference(*groups.values())
    groups.update(distribute(rest, SUITE_JOBS, lambda path: SECONDS.get(path, 2)))
    check_partition(files, groups, "files")
    return groups


def refresh_plan(names):
    workers = range(len(REFRESH_JOBS) * WORKERS)
    groups = distribute(names, workers, lambda name: PASSES.get(name, 3))
    check_partition(names, groups, "refresh functions")
    return groups


def pytest_collection_modifyitems(config, items):
    """Loaded with -p only for the publication file. Keep all parameters together."""
    names = [item.nodeid.split("::", 1)[1].split("[", 1)[0] for item in items]
    groups = refresh_plan(set(names))
    worker = int(os.environ["REFRESH_WORKER"])
    selected = set(groups[worker])
    keep, other = [], []
    for item, name in zip(items, names, strict=True):
        if name in selected:
            keep.append(item)
        else:
            other.append(item)
    config.hook.pytest_deselected(items=other)
    items[:] = keep


def run_refresh(job):
    # Use the fixture's fingerprinted seed only within this job. Each worker
    # has its own pytest cache, tmp_path tree and pinned-artifact directory.
    with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as root:
        processes = []
        for index in range(WORKERS):
            worker = REFRESH_JOBS.index(job) * WORKERS + index
            tmp = Path(root) / str(worker)
            tmp.mkdir()
            env = dict(
                os.environ,
                AXIOM_ORACLES_PUBLICATION_SEED=f"{root}/seed",
                TMPDIR=str(tmp),
                REFRESH_WORKER=str(worker),
                PYTHONPATH=str(Path(__file__).resolve().parent),
            )
            command = [
                "uv", "run", "pytest", "-q", "-p", "ci_tests", "--durations=0",
                "-o", f"cache_dir={tmp}/cache", REFRESH,
            ]
            processes.append(subprocess.Popen(command, env=env))
        results = [process.wait() for process in processes]
        print(f"{job} pytest exit codes: {results}")
        return int(any(results))


def collect(groups, results):
    """Every job with tests must be among the results, and all must have passed."""
    jobs = {*groups, *REFRESH_JOBS} - {"refresh"}
    for job in sorted(jobs | results.keys()):
        print(job, results.get(job, {}).get("result", "missing"))
    if results.keys() != jobs:
        print(f"The jobs in ci.yml and the plan differ: {sorted(results.keys() ^ jobs)}")
        return 1
    return int(any(part.get("result") != "success" for part in results.values()))


def main(job):
    groups = file_plan(discover())
    if job == "collect":
        return collect(groups, json.loads(os.environ["RESULTS"]))
    if job == "plan":
        for name, paths in groups.items():
            print(f"{name} ({len(paths)})")
            print(*sorted(paths), sep="\n")
        return 0
    if job in REFRESH_JOBS:
        return run_refresh(job)
    return subprocess.call(["uv", "run", "pytest", "-q", *sorted(groups[job])])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
