#!/usr/bin/env python3
"""Keep a withheld population's reports out of a CI workflow artifact.

The weekly comparisons workflow checks its selected full reports and removes
refused entries. The affected-rerun and SNAP QC workflows check their entire
staged directories, including the packed copies that predate regeneration.
The weekly upload requires ``steps.record-level-artifacts.outcome == 'success'``
even when the comparison fails.

Usage:
    python3 scripts/check_record_level_artifacts.py <directory> <pattern>
    python3 scripts/check_record_level_artifacts.py --bundle <directory>
    python3 scripts/check_record_level_artifacts.py --replay <directory>
"""

from __future__ import annotations

import fnmatch
import importlib.util
import os
import shutil
import sys
from pathlib import Path

RULE_PATH = Path(__file__).resolve().parents[1] / "axiom_oracles" / "comparison" / "record_level.py"
RULE = "axiom_oracles/comparison/record_level.py"


def _load_rule():
    spec = importlib.util.spec_from_file_location("artifact_record_level", RULE_PATH)
    if spec is None or spec.loader is None:
        raise SystemExit(f"::error::cannot load the record-level rule {RULE_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def withheld_reason(rule, path: Path) -> str | None:
    """Classify the exact report file selected by the weekly artifact glob."""
    try:
        problems = rule.staged_publication_problems(
            path.parent, members=[path], full_reports=True
        )
    except Exception:
        return "the record-level rule could not classify it, so it cannot clear it"
    return "; ".join(problems) if problems else None


def check(directory: Path, pattern: str) -> list[tuple[Path, str]]:
    """Delete each withheld file matching ``pattern``; return what was withheld."""

    rule = _load_rule()
    withheld = []
    if directory.is_symlink():
        return [(directory, "the upload directory is a symbolic link")]
    try:
        names = sorted(os.listdir(directory))
    except FileNotFoundError:
        return []
    for name in names:
        path = directory / name
        if not fnmatch.fnmatchcase(name, pattern):
            continue
        if path.is_symlink():
            # Removes the link only: unlink never follows it.
            path.unlink()
            withheld.append((path, "it is a symbolic link, which the upload would follow"))
        elif path.is_dir():
            shutil.rmtree(path)
            withheld.append((path, "it is a directory, and the upload takes every file below it"))
        else:
            reason = withheld_reason(rule, path)
            if reason is not None:
                path.unlink()
                withheld.append((path, reason))
    return withheld


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    if args[0] in ("--bundle", "--replay"):
        rule = _load_rule()
        problems = rule.staged_publication_problems(
            Path(args[1]), dashboard_prefix="files/dashboard/public/data/",
            full_reports=args[0] == "--replay", require_report=args[0] == "--replay",
        )
        for problem in problems:
            print(f"::error::record-level publication refused: {problem} ({RULE})")
        return int(bool(problems))
    directory, pattern = Path(args[0]), args[1]
    withheld = check(directory, pattern)
    for path, reason in withheld:
        print(
            f"::error file={path}::refused {path} in the workflow artifact: "
            f"{reason} ({RULE}); a suite over such a population must not run in CI"
        )
    print(
        f"record-level artifact check: {len(withheld)} file(s) withheld from "
        f"{directory}/{pattern}"
    )
    return 1 if withheld else 0


if __name__ == "__main__":
    raise SystemExit(main())
