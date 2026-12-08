#!/usr/bin/env python3
"""Classify the differences of a comparison report into cause buckets.

    scripts/classify_differences.py REPORT [REPORT_AFTER] \\
        [--dispositions dispositions/<suite>.yaml] [--suite SUITE] \\
        [--markdown out.md] [--output out.json] [--max-case-ids 5]

With two reports (the same suite on two rulespec-us commits) it also compares
them case by case. ``--dispositions`` defaults to ``dispositions/<suite>.yaml``
of this registry when that file exists; either file is validated as
``axiom_oracles.dispositions.v1`` for the report's suite before use. A local
runner can rename the suite in the report; ``--suite`` then names the
comparison, and the output records it next to the report's own suite. See
``axiom_oracles/difference_classification.py`` for the buckets.

Exit code: 0 every difference explained and no error case; 1 an unexplained
difference or an error case; 2 a mismatch row left unclassified, or the report
could not be classified (no cases, nothing compared, invalid dispositions or
dispositions of another suite).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import yaml  # noqa: E402

from axiom_oracles import difference_classification as dc  # noqa: E402
from axiom_oracles.comparison.dispositions import validate_dispositions  # noqa: E402


#: The local runner stamps ``<suite>-parity-local``; ``--suite`` names <suite>.
LOCAL_SUFFIX = "-parity-local"


def _dispositions(path: Path | None, suite: str | None) -> dict | None:
    """The given file, else ``dispositions/<suite>.yaml`` when it exists.

    ``suite`` is ``--suite`` when given, else the comparison the report was
    run for (:func:`dc.report_suite`). Either file is validated against it: a
    file written for another suite cannot explain this report.
    """
    if not suite:
        raise dc.ClassificationError("no_suite", "the report names no suite")
    if path is None:
        default = REPO_ROOT / "dispositions" / f"{suite}.yaml"
        if not default.exists():
            return None
        path = default
    data = yaml.safe_load(path.read_text())
    errors = validate_dispositions(
        data, path_label=str(path), expected_suite=suite, repo_root=REPO_ROOT
    )
    if errors:
        raise dc.ClassificationError("invalid_dispositions", "; ".join(errors[:5]))
    return data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("reports", nargs="+", type=Path)
    parser.add_argument("--dispositions", type=Path)
    parser.add_argument(
        "--suite",
        help="the comparison suite, when the local runner renamed it in the "
        "report: accepted only for a report of SUITE or SUITE-parity-local; "
        "the dispositions file must be written for SUITE",
    )
    parser.add_argument("--markdown", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--max-case-ids", type=int, default=dc.DEFAULT_MAX_CASE_IDS)
    args = parser.parse_args(argv)
    if len(args.reports) > 2:
        parser.error("give one report, or two of the same suite")
    try:
        results = []
        own_suites = []
        for path in args.reports:
            report = json.loads(path.read_text())
            if not isinstance(report, dict):
                raise dc.ClassificationError(
                    "bad_report", f"{path.name} is not a JSON object"
                )
            own_suites.append(dc.report_suite(report))
            if args.suite and own_suites[-1] not in (
                args.suite,
                f"{args.suite}{LOCAL_SUFFIX}",
            ):
                raise dc.ClassificationError(
                    "suite_override_mismatch",
                    f"--suite {args.suite} fits a report of {args.suite} or "
                    f"{args.suite}{LOCAL_SUFFIX}; this report is of {own_suites[-1]}",
                )
            suite = args.suite or own_suites[-1]
            results.append(
                dc.classify_report(
                    report,
                    _dispositions(args.dispositions, suite),
                    max_case_ids=args.max_case_ids,
                    suite=args.suite,
                )
            )
        if len(results) == 2 and own_suites[0] != own_suites[1]:
            raise dc.ClassificationError(
                "suite_mismatch", "the two reports are of different suites"
            )
    except (
        dc.ClassificationError,
        OSError,
        json.JSONDecodeError,
        AttributeError,
        KeyError,
        TypeError,
        ValueError,
        yaml.YAMLError,
    ) as exc:
        print(f"classification failed: {exc}", file=sys.stderr)
        return 2
    comparison = (
        dc.compare(*results, max_case_ids=args.max_case_ids)
        if len(results) == 2
        else None
    )
    text = dc.render_markdown(results, comparison)
    print(text)
    if args.markdown:
        args.markdown.write_text(text + "\n")
    if args.output:
        slim = [{k: v for k, v in r.items() if k != "case_states"} for r in results]
        args.output.write_text(
            json.dumps(
                {"schema": dc.SCHEMA, "results": slim, "comparison": comparison},
                indent=1,
                default=str,
            )
            + "\n"
        )
    return dc.exit_code(results)


if __name__ == "__main__":
    sys.exit(main())
