#!/usr/bin/env python3
"""Keep a withheld population's reports out of a CI workflow artifact.

The comparisons workflow (``.github/workflows/comparisons.yml``) uploads each
leg's ``reports/*<suite>*.json`` as a workflow artifact, which a public
repository serves to anyone. A config the record-level rule
(``axiom_oracles/comparison/record_level.py``) withholds never reaches the
matrix, but a report can first be classified as withheld when it runs.

Run just before that upload, this checks every file in ``<directory>`` whose
name matches ``<pattern>``, hidden files included. A file is withheld when
the rule withholds it by its file name, its suite or its content
(``named_report_withholds_records``; a list document by its case rows), or
when it cannot be read as JSON or the rule fails on it, so the rule cannot
clear it. A matching directory is withheld whole (the upload takes every file
below it), and so is any matching symbolic link (the upload follows it): the
link itself is removed, never what it points at. Each withheld entry is
deleted and named in a ``::error::`` annotation, and the script exits 1, so
the leg fails and a withheld population running in CI is visible. Other
files are left on disk.

The upload runs only when this step succeeded
(``steps.record-level-artifacts.outcome == 'success'``), so a leg that
withheld a file uploads nothing, and neither does a leg whose check
crashed, ran out of memory or was killed before it reached every file.

The rule is loaded by path: it imports only the standard library, and so
does this script.

Usage:
    python3 scripts/check_record_level_artifacts.py <directory> <pattern>
"""

from __future__ import annotations

import fnmatch
import importlib.util
import json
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
    """Why ``path`` may not be uploaded, or None when it may.

    Fails closed: any error reading, parsing or classifying the file (a
    ``RecursionError`` from deep nesting, a ``MemoryError``, a shape the rule
    does not expect) withholds it. The reason never carries the error's text,
    which could quote the file.
    """

    try:
        document = json.loads(path.read_bytes())
    except Exception:
        return "it cannot be read as JSON, so the record-level rule cannot clear it"
    try:
        return _classify(rule, path, document)
    except Exception:
        return "the record-level rule could not classify it, so it cannot clear it"


def _classify(rule, path: Path, document: object) -> str | None:
    if isinstance(document, list):
        if any(rule.case_row_withholds_records(row) for row in document):
            return "its case rows belong to a population whose records stay out of public data"
        if rule.population_withholds_records(path.name.removesuffix(".json")):
            return "its name marks a population whose records stay out of public data"
        return None
    if rule.named_report_withholds_records(document, path.name):
        return "it reports on a population whose records stay out of public data"
    return None


def check(directory: Path, pattern: str) -> list[tuple[Path, str]]:
    """Delete each withheld file matching ``pattern``; return what was withheld."""

    rule = _load_rule()
    withheld = []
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
    directory, pattern = Path(args[0]), args[1]
    withheld = check(directory, pattern)
    for path, reason in withheld:
        print(
            f"::error file={path}::removed {path} from the workflow artifact: "
            f"{reason} ({RULE}); a suite over such a population must not run in CI"
        )
    print(
        f"record-level artifact check: {len(withheld)} file(s) withheld from "
        f"{directory}/{pattern}"
    )
    return 1 if withheld else 0


if __name__ == "__main__":
    raise SystemExit(main())
