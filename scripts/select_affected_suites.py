#!/usr/bin/env python3
"""Select which suites the affected-rerun workflow should re-run (O2).

Given the current ``main`` HEAD SHA of each rulespec repo and the committed
reports' provenance, emit the suites whose affected repos have moved past the
SHA their report last ran against — i.e. the reports that are now stale because
the rules underneath them changed. The 6-hourly workflow reruns only these;
the weekly full matrix is a CI signal (it uploads reports as artifacts and never
commits them) for scheduled suites without ``ci:`` routing. A ``ci: manual`` suite's
committed report refreshes only through a supervised run, and a ``ci: <lane>``
suite is run by that lane's workflow.

Inputs:

* ``comparisons/affected_map.json`` — suite → affected rulespec repos, plus
  each entry's ``name``: the ``run_comparison.py`` registry name the rerun
  matrix must dispatch (explicit ``null`` = not CI-runnable: parameter suites
  run only under the manual ``run_parameter_comparisons.py`` lane, and
  registry suites declaring ``ci: manual`` in their YAML run only under a
  supervised ``run_comparison.py`` invocation), and, for a suite declaring
  ``ci: <lane>``, its ``lane``: the CI workflow that runs it instead of the
  bare matrix (``lane_<lane>`` in the ``github`` output).
* ``dashboard/public/data/<report>.json`` — each report's
  ``provenance.rulespecs`` (``[{repo, sha}]``) records the SHA it ran against.
* current HEADs — a JSON map ``{"owner/repo": "<sha>"}`` passed via
  ``--heads-json`` (a path or ``-`` for stdin). The workflow populates it by
  querying each affected repo's default branch through the GitHub API.

A suite with a report eligible for public tracking is selected when, for any
affected repo:

* the report has no provenance at all (never stamped → must run), or
* the report ran against a null/unknown SHA for that repo (can't prove fresh
  → run), or
* the recorded SHA differs from the repo's current HEAD (rules moved → run) —
  unless the map entry pins that repo (``pinned: {repo: sha}``, emitted for
  suites declaring ``rulespec_upstream_sha``): a pinned suite replays one
  reviewed snapshot, so it is judged against the PIN instead and goes stale
  only when the pin itself changes, or
* the report records that the repo's working tree was dirty or unverifiable
  when it ran (``dirty: true`` / ``dirty: null`` on the entry): no commit
  produced those numbers, so no SHA match, pin or unknown HEAD makes them
  fresh. ``run_comparison.py`` publishes such a report only from a manual
  run.

A suite whose every affected repo's HEAD equals what its report already ran
against (or whose pin equals what it ran against, for pinned repos) is fresh
and skipped. ``--force-all`` bypasses the staleness logic. Both modes exclude
suites marked ``scheduled: false`` and suites whose public reports were
intentionally withdrawn. Both apply the same validation and dispatch rules.

Selection is per report suite, but the rerun matrix must dispatch each entry's
``name``. The two often coincide but not always (dashboard suite
``uk-benefit-cap`` runs under registry name ``uk-benefit-cap-ukmod``;
``dk-child-youth-benefit`` under ``dk-child-youth-benefit-euromod``), and
entries with an explicit null ``name`` are excluded from ``lines``/``matrix``/
``github`` output entirely — dispatching either wrong class crashes the leg
with "unknown comparison". A MISSING or malformed ``name`` is a map-schema
error and fails loudly: silently skipping it would let a drifted map empty the
matrix while looking green. The ``json`` format keeps every selected decision,
including non-runnable ones, for diagnostics.

Usage:
    uv run scripts/select_affected_suites.py --heads-json heads.json
    uv run scripts/select_affected_suites.py --force-all --format github
    echo '{"TheAxiomFoundation/rulespec-us":"abc…"}' | \
        uv run scripts/select_affected_suites.py --heads-json - --format json
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterator
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
COMPARISONS_DIR = REPO_ROOT / "comparisons"
DASHBOARD_DATA_DIR = REPO_ROOT / "dashboard" / "public" / "data"
AFFECTED_MAP = COMPARISONS_DIR / "affected_map.json"

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _load_heads(source: str) -> dict[str, str]:
    text = sys.stdin.read() if source == "-" else Path(source).read_text()
    data = json.loads(text or "{}")
    if not isinstance(data, dict):
        raise SystemExit("--heads-json must contain a JSON object {repo: sha}")
    return {str(k): str(v) for k, v in data.items()}


def _registry_name(entry: dict) -> str | None:
    """The entry's validated registry name, or None for an explicit manual entry.

    Only an explicit JSON ``null`` means "not CI-runnable" (the parameter
    suites). A missing key or any other falsey/non-string value is a
    map-schema error — regenerate the map — and fails loudly rather than
    silently shrinking the matrix.
    """
    suite = entry.get("suite", "<unnamed>")
    if "name" not in entry:
        raise SystemExit(
            f"affected map entry {suite!r} lacks the `name` field; "
            "regenerate with `uv run scripts/generate_affected_map.py`"
        )
    name = entry["name"]
    if name is None:
        return None
    if not isinstance(name, str) or not name.strip():
        raise SystemExit(
            f"affected map entry {suite!r} has a malformed registry name "
            f"{name!r}; regenerate with `uv run scripts/generate_affected_map.py`"
        )
    return name


#: The CI lanes the affected rerun has a job for. Mirrors ``CI_LANES`` in
#: generate_affected_map.py (this script runs with only PyYAML, so it cannot
#: import that module; tests/test_affected_map.py couples the two). A lane
#: outside this set would emit an output no job reads, and its suites would
#: silently leave every route.
KNOWN_LANES: tuple[str, ...] = ("snap-qc-replay",)


def _lane(entry: dict, name: str | None) -> str | None:
    """The CI lane that runs this entry instead of the bare matrix, if any.

    A lane entry keeps its registry name (the lane's workflow dispatches it);
    a lane on a null-name entry, or a non-string lane, is a map-schema error.
    """
    if "lane" not in entry:
        return None
    lane = entry["lane"]
    suite = entry.get("suite", "<unnamed>")
    if not isinstance(lane, str) or not lane.strip() or name is None:
        raise SystemExit(
            f"affected map entry {suite!r} has a malformed lane {lane!r}; "
            "regenerate with `uv run scripts/generate_affected_map.py`"
        )
    if lane not in KNOWN_LANES:
        raise SystemExit(
            f"affected map entry {suite!r} names unknown lane {lane!r}; "
            f"expected one of {list(KNOWN_LANES)}"
        )
    return lane


def _decision(entry: dict, name: str | None, reason: str) -> dict:
    decision = {
        "suite": entry["suite"],
        "name": name,
        "reason": reason,
        "repos": entry.get("repos", []),
    }
    lane = _lane(entry, name)
    if lane:
        decision["lane"] = lane
    return decision


def _report_ran_against(report: dict) -> dict[str, str | None]:
    """{repo: sha-or-None} the report's provenance says it ran against."""
    rulespecs = (report.get("provenance") or {}).get("rulespecs") or []
    return {r["repo"]: r.get("sha") for r in rulespecs if r.get("repo")}


def _repository_mismatch(entry: dict) -> bool:
    """Mirror provenance's root-identity predicate without package imports.

    ``"."`` is provenance's ``REPOSITORY_ROOT``: a published report's form for
    two absolute roots that matched when it was written.
    """
    if "sha_toplevel" not in entry and "worktree_toplevel" not in entry:
        return False  # legacy reports did not record repository identities
    sha_root = entry.get("sha_toplevel")
    tree_root = entry.get("worktree_toplevel")
    return not (
        isinstance(sha_root, str)
        and isinstance(tree_root, str)
        and (sha_root == "." or Path(sha_root).is_absolute())
        and sha_root == tree_root
    )


def _report_unclean_trees(report: dict) -> dict[str, str]:
    """{repo: reason} for entries whose SHA the report's numbers did not run.

    Mirrors ``axiom_oracles.provenance.unclean_rulespecs`` (this script runs
    with only PyYAML installed, so it cannot import the package): an entry
    with a ``sha`` and ``dirty: true`` ran uncommitted rules, and one with
    ``dirty: null`` could not show it did not. Either way its SHA cannot prove
    the report fresh, even when it equals HEAD or the pin. Repository roots
    must also identify the same checkout. An entry with neither
    roots nor a ``dirty`` key predates those fields and is judged on its SHA.
    """
    unclean: dict[str, str] = {}
    for entry in (report.get("provenance") or {}).get("rulespecs") or []:
        if not isinstance(entry, dict) or not entry.get("repo"):
            continue
        sha = entry.get("sha")
        if not sha:
            continue
        if _repository_mismatch(entry):
            unclean[entry["repo"]] = (
                f"{entry['repo']}: report has a repository identity mismatch "
                f"at {str(sha)[:12]}"
            )
            continue
        if "dirty" not in entry or entry["dirty"] is False:
            continue
        state = "a dirty" if entry["dirty"] is True else "an unverifiable"
        unclean[entry["repo"]] = (
            f"{entry['repo']}: report ran against {state} working tree "
            f"at {str(sha)[:12]}"
        )
    return unclean


def _selector_report_path(value: object) -> Path | None:
    """Resolve a committed selector report, failing loudly on unsafe paths.

    Legacy map entries contain a bare dashboard filename.  New unified-record
    entries contain a repo-relative ``comparisons/...`` path.  Supporting both
    explicitly avoids overloading dashboard suite keys as registry names (the
    #295 failure mode) or making certificate records masquerade as UI reports.
    """

    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or Path(value).is_absolute():
        raise SystemExit(f"affected map has malformed report path {value!r}")
    relative = Path(value)
    if ".." in relative.parts:
        raise SystemExit(f"affected map report path escapes the repo: {value!r}")
    if len(relative.parts) == 1:
        return DASHBOARD_DATA_DIR / relative
    candidate = (REPO_ROOT / relative).resolve()
    if REPO_ROOT.resolve() not in candidate.parents:
        raise SystemExit(f"affected map report path escapes the repo: {value!r}")
    return candidate


def load_reports(affected_map: dict) -> dict[str, dict]:
    """Load dashboard and explicitly mapped canonical selector records."""

    reports_by_suite: dict[str, dict] = {}
    paths = set(DASHBOARD_DATA_DIR.glob("*.json"))
    for entry in affected_map.get("suites", []):
        if not isinstance(entry, dict):
            raise SystemExit("affected map suite entries must be objects")
        path = _selector_report_path(entry.get("report"))
        if path is not None:
            paths.add(path)
    for path in sorted(paths):
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text())
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and data.get("suite"):
            reports_by_suite[str(data["suite"])] = data
    return reports_by_suite


def include_by_schedule(name: str | None, entry: dict, *, only: str = "") -> bool:
    """Only a named comparisons.yml dispatch can override the schedule.

    CI routing still applies separately. Affected reruns always use the
    unfiltered schedule, even force_all.
    """
    return name == only if only else entry.get("scheduled") is not False


def _tracked_entries(affected_map: dict) -> Iterator[tuple[dict, str | None]]:
    """Validate the map before selecting suites with tracked public reports."""
    from scripts.efrs_publication import WITHDRAWN_EFRS_SUITES

    for entry in affected_map.get("suites", []):
        name = _registry_name(entry)
        _lane(entry, name)
        if not include_by_schedule(name, entry):
            continue
        if entry["suite"] in WITHDRAWN_EFRS_SUITES or not entry.get("repos"):
            continue
        yield entry, name


def select(
    affected_map: dict,
    heads: dict[str, str],
    reports_by_suite: dict[str, dict],
) -> list[dict]:
    """Return per-suite selection decisions (only the selected ones)."""
    selected: list[dict] = []
    for entry, name in _tracked_entries(affected_map):
        report = reports_by_suite.get(entry["suite"])
        if report is None:
            selected.append(_decision(entry, name, "no committed report"))
            continue
        ran_against = _report_ran_against(report)
        if not ran_against:
            selected.append(_decision(entry, name, "report has no provenance"))
            continue
        pinned = entry.get("pinned") or {}
        unclean = _report_unclean_trees(report)
        reasons: list[str] = []
        for repo in entry["repos"]:
            if repo in unclean:
                # Checked before the pin and HEAD: a dirty run is stale
                # whatever SHA it recorded, and an unknown HEAD cannot excuse
                # numbers no commit produces.
                reasons.append(unclean[repo])
                continue
            pin = pinned.get(repo)
            if pin is not None:
                # A pinned suite replays one reviewed snapshot; its report can
                # only ever stamp the pinned SHA, so freshness is judged
                # against the PIN, not the repo's moving HEAD. It goes stale
                # exactly when the pin changes (a deliberate re-pin PR) or the
                # report predates pin stamping.
                recorded = ran_against.get(repo)
                if recorded is None:
                    reasons.append(f"{repo}: report ran against unknown SHA")
                # A roots-revision pin may be a SHA prefix (e.g. ca2d424f);
                # reports always record the full SHA.
                elif not (pin and recorded.startswith(pin)):
                    reasons.append(
                        f"{repo}: {recorded[:12]} → pin {pin[:12]}"
                    )
                continue
            head = heads.get(repo)
            if head is None:
                # HEAD unknown (repo not queried) — cannot prove staleness, so
                # do not force a rerun on missing data; a later sweep that can
                # read the HEAD (or a supervised run) refreshes the report.
                continue
            recorded = ran_against.get(repo)
            if recorded is None:
                reasons.append(f"{repo}: report ran against unknown SHA")
            elif recorded != head:
                reasons.append(
                    f"{repo}: {recorded[:12]} → {head[:12]}"
                )
        if reasons:
            selected.append(_decision(entry, name, "; ".join(reasons)))
    return selected


def force_all_selection(affected_map: dict) -> list[dict]:
    """Every tracked, repo-bearing entry, freshness ignored (force_all).

    Runs the same per-entry validation as ``select`` so the workflow's
    force_all path cannot drift from the normal one.
    """
    return [
        _decision(entry, name, "force_all")
        for entry, name in _tracked_entries(affected_map)
    ]


def runnable_names(selected: list[dict]) -> list[str]:
    """The deduplicated registry names the rerun matrix can dispatch.

    Decisions whose map entry has an explicit null ``name`` (parameter suites
    run by the manual ``run_parameter_comparisons.py`` lane, and ``ci: manual``
    registry suites run only under a supervised ``run_comparison.py``
    invocation) are excluded: dispatching a parameter suite crashes the matrix
    leg with "unknown comparison", and a ci-manual suite is one CI cannot
    execute at all. Decisions carrying a ``lane`` belong to that lane's
    workflow (see ``lane_names``), never the bare matrix. Malformed names
    never reach here — ``_registry_name`` fails loudly during selection. Order
    follows first appearance.
    """
    names: list[str] = []
    for decision in selected:
        name = decision.get("name")
        if name is not None and not decision.get("lane") and name not in names:
            names.append(name)
    return names


def lane_names(selected: list[dict], lane: str) -> list[str]:
    """The deduplicated registry names ``lane``'s workflow must run."""
    names: list[str] = []
    for decision in selected:
        name = decision.get("name")
        if decision.get("lane") == lane and name not in names:
            names.append(name)
    return names


def lanes(affected_map: dict) -> list[str]:
    """Every CI lane the map routes suites to."""
    return sorted({e["lane"] for e in affected_map.get("suites", []) if e.get("lane")})


def manual_suites(selected: list[dict]) -> list[str]:
    """Selected suites with no CI-runnable registry name (manual lane)."""
    return sorted(d["suite"] for d in selected if d.get("name") is None)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--heads-json",
        help="Path to a {repo: sha} JSON map, or - for stdin. Required "
        "unless --force-all.",
    )
    parser.add_argument(
        "--force-all",
        action="store_true",
        help="Select every tracked suite regardless of freshness (the "
        "workflow's force_all input). Dispatch rules are identical.",
    )
    parser.add_argument(
        "--format",
        choices=("lines", "json", "matrix", "github"),
        default="lines",
        help="lines: one registry name per line; json: full decisions "
        "(including non-runnable ones); matrix: GitHub Actions include-list "
        "JSON; github: $GITHUB_OUTPUT lines (matrix, count, manual_count, "
        "manual, and lane_<lane> / lane_<lane>_count per CI lane).",
    )
    args = parser.parse_args()

    if not AFFECTED_MAP.exists():
        raise SystemExit(
            "comparisons/affected_map.json missing; run generate_affected_map.py"
        )
    affected_map = json.loads(AFFECTED_MAP.read_text())

    if args.force_all:
        selected = force_all_selection(affected_map)
    else:
        if not args.heads_json:
            raise SystemExit("--heads-json is required unless --force-all")
        heads = _load_heads(args.heads_json)
        reports_by_suite = load_reports(affected_map)
        selected = select(affected_map, heads, reports_by_suite)

    names = runnable_names(selected)
    manual = manual_suites(selected)
    if manual:
        print(
            f"note: {len(manual)} stale suite(s) have no CI-runnable registry "
            f"name and are left to the manual lane (parameter suites: "
            f"run_parameter_comparisons.py; ci: manual suites: a supervised "
            f"run_comparison.py run): "
            + ", ".join(manual),
            file=sys.stderr,
        )

    for lane in lanes(affected_map):
        lane_suites = lane_names(selected, lane)
        if lane_suites:
            print(
                f"note: {len(lane_suites)} stale suite(s) go to the {lane} lane: "
                + ", ".join(lane_suites),
                file=sys.stderr,
            )

    if args.format == "json":
        print(json.dumps(selected, indent=2))
    elif args.format == "matrix":
        print(json.dumps({"include": [{"name": n} for n in names]}))
    elif args.format == "github":
        # One line per $GITHUB_OUTPUT key; the matrix JSON is single-line.
        print(
            "matrix="
            + json.dumps({"include": [{"name": n} for n in names]})
        )
        print(f"count={len(names)}")
        print(f"manual_count={len(manual)}")
        print("manual=" + " ".join(manual))
        # One JSON list per CI lane the map declares (even when empty), keyed
        # lane_<lane with - as _>, for that lane's workflow call.
        for lane in lanes(affected_map):
            key = "lane_" + lane.replace("-", "_")
            lane_suites = lane_names(selected, lane)
            print(f"{key}=" + json.dumps(lane_suites, separators=(",", ":")))
            print(f"{key}_count={len(lane_suites)}")
    else:
        for name in names:
            print(name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
