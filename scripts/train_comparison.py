#!/usr/bin/env python3
"""Report-only oracle comparison of a rulespec-us merge train with its base.

For the person who builds a train. It gates nothing and no workflow calls it.

    # run: reach, then every runnable expected suite on base and train
    scripts/train_comparison.py run \\
        --rulespec-repo ~/rulespec-us --base origin/main --candidate train/2026-11-28 \\
        --compose-binary C --engine-binary E --snap-qc-data-dir D \\
        --work-dir W --markdown train-oracle.md --output train-oracle.json

    # render: the same summary from an alignment run that is already there
    scripts/train_comparison.py render \\
        --alignment-report W/alignment.json --suite-runs W/alignment/suite-runs

``run`` first clones this registry at its HEAD commit into the work directory
and runs everything from that clone, so this checkout is only read and its
uncommitted changes (an edited overlay or disposition, for example) are not
part of the run. It then calls ``scripts/alignment_report.py --execute`` (which exports both
commits, derives the reach and the expected suites, and runs each runnable
expected suite on both exports) and then reads the reports that run wrote.
Which suites run is decided by the alignment report, from the coverage
declarations: a train that touches the Georgia SNAP composition runs
``ga-snap-qc``; a train that touches the federal SNAP chain runs every SNAP QC
replay. Manual suites are listed and never run.

The Markdown is a section for the train pull request body. It holds counts
only. The exit code is 0 for every completed summary and 2 when the summary
could not be built; a lower agreement is not a failure of this command.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from axiom_oracles.train_comparison import (  # noqa: E402
    build_summary,
    exit_code,
    render_markdown,
)

#: Set per side by the alignment executor. A value inherited from the caller
#: would point both sides at one tree, so it is never passed on.
PER_SIDE_ENV = ("AXIOM_SNAP_QC_RULESPEC_ROOT",)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def outputs(p: argparse.ArgumentParser) -> None:
        p.add_argument("--output", type=Path, help="write the JSON summary here")
        p.add_argument("--markdown", type=Path, help="write the Markdown section here")
        p.add_argument("--quiet", action="store_true", help="do not print the Markdown")

    run = sub.add_parser("run", help="run the alignment report with --execute, then summarize")
    run.add_argument("--rulespec-repo", type=Path, required=True)
    run.add_argument("--base", required=True, help="base revision (main before the train)")
    run.add_argument("--candidate", required=True, help="train revision")
    run.add_argument("--compose-binary", type=Path, required=True)
    run.add_argument("--engine-binary", type=Path, required=True)
    run.add_argument(
        "--snap-qc-data-dir",
        type=Path,
        help="directory that holds the pinned SNAP QC public-use file "
        "(scripts/snap_qc_replay.py fetch-puf); needed when a SNAP QC suite is expected",
    )
    run.add_argument("--work-dir", type=Path, required=True, help="new directory for this run")
    run.add_argument("--cache-dir", type=Path, help="compiled-artifact cache of the alignment report")
    run.add_argument("--jobs", type=int, default=2)
    run.add_argument(
        "--no-execute",
        action="store_true",
        help="derive reach and expected suites only; run no suite",
    )
    outputs(run)

    render = sub.add_parser("render", help="summarize an alignment run that already exists")
    render.add_argument("--alignment-report", type=Path, required=True)
    render.add_argument(
        "--suite-runs",
        type=Path,
        help="the suite-runs directory of that run's work directory",
    )
    outputs(render)
    return parser


def _git(*args: str) -> str:
    result = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise SystemExit(f"git {args[0]} failed: {result.stderr.strip()[-300:]}")
    return result.stdout.strip()


def _scratch_registry(work_dir: Path) -> Path:
    """A clone of this registry at its HEAD commit, inside the work directory.

    A suite run writes its dashboard copy into the registry it runs from. The
    alignment report runs suites only from a clean registry, so a run from
    this checkout would leave it unable to run again. The suites therefore run
    from a clone, and this checkout is only read. Uncommitted changes of this
    checkout are not in the clone: the run is evidence for the HEAD commit.
    """
    head = _git("-C", str(REPO_ROOT), "rev-parse", "--verify", "HEAD^{commit}")
    if _git("-C", str(REPO_ROOT), "status", "--porcelain"):
        print(
            "warning: this registry checkout has uncommitted or untracked files; "
            f"the run uses commit {head[:12]} without them",
            file=sys.stderr,
        )
    registry = work_dir / "registry"
    _git("clone", "--quiet", "--no-checkout", str(REPO_ROOT), str(registry))
    _git("-C", str(registry), "checkout", "--quiet", "--detach", head)
    return registry


def _run_alignment(args: argparse.Namespace) -> tuple[Path, Path | None]:
    work_dir = args.work_dir.resolve()
    if work_dir.exists() and any(work_dir.iterdir()):
        raise SystemExit(f"--work-dir {work_dir} is not empty; give a new directory")
    work_dir.mkdir(parents=True, exist_ok=True)
    registry = _scratch_registry(work_dir)
    report_path = work_dir / "alignment.json"
    cmd = [
        sys.executable,
        str(registry / "scripts" / "alignment_report.py"),
        "--rulespec-repo",
        str(args.rulespec_repo.resolve()),
        "--base",
        args.base,
        "--candidate",
        args.candidate,
        "--registry-root",
        str(registry),
        "--compose-binary",
        str(args.compose_binary.resolve()),
        "--engine-binary",
        str(args.engine_binary.resolve()),
        "--work-dir",
        str(work_dir / "alignment"),
        "--jobs",
        str(args.jobs),
        "--output",
        str(report_path),
        "--quiet",
    ]
    if args.cache_dir is not None:
        cmd += ["--cache-dir", str(args.cache_dir.resolve())]
    if not args.no_execute:
        cmd.append("--execute")
    env = {k: v for k, v in os.environ.items() if k not in PER_SIDE_ENV}
    env["AXIOM_SNAP_QC_AXIOM_BINARY"] = str(args.engine_binary.resolve())
    if args.snap_qc_data_dir is not None:
        env["AXIOM_SNAP_QC_DATA_DIR"] = str(args.snap_qc_data_dir.resolve())
    # Exit 2 is an error report; the report file still says why.
    subprocess.run(cmd, check=False, cwd=str(registry), env=env)
    if not report_path.is_file():
        raise SystemExit("the alignment report was not written")
    suite_runs = work_dir / "alignment" / "suite-runs"
    return report_path, suite_runs if suite_runs.is_dir() else None


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "run":
        report_path, suite_runs = _run_alignment(args)
    else:
        report_path, suite_runs = args.alignment_report, args.suite_runs
    try:
        alignment = json.loads(report_path.read_text())
    except (OSError, ValueError) as exc:
        print(f"alignment report unreadable: {type(exc).__name__}", file=sys.stderr)
        return 2
    summary = build_summary(alignment, suite_runs)
    markdown = render_markdown(summary)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    if args.markdown is not None:
        args.markdown.parent.mkdir(parents=True, exist_ok=True)
        args.markdown.write_text(markdown)
    if not args.quiet:
        sys.stdout.write(markdown)
    return exit_code(summary)


if __name__ == "__main__":
    raise SystemExit(main())
