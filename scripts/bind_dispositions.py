#!/usr/bin/env python3
"""Compute and stamp a suite's disposition bindings from its FULL report.

Hardened dispositions bind every classification to the evidence it was made
against (see ``axiom_oracles/comparison/dispositions.py``):

* ``selector_binding`` — for ``case_selector`` / ``signatures`` / ``match``
  entries, the selected population's row count plus either a per-row digest
  over identity and exact values (``rows_sha256``; the default) or, for
  ``signatures`` entries, the ``(signature, multiplicity)`` population
  digest (``signature_population_sha256``). An entry that already carries
  a binding keeps its form.
* ``pinned`` — for single-row ``case_id`` entries, the row's exact ``left``
  and ``right`` values.
* ``oracle_binding`` — for TAXSIM lanes (or with ``--oracle-binding``), the
  TAXSIM identity the report records, read per interface contract C1:
  ``taxsim_binary_sha256`` (the binaries that ran on the entry's rows —
  per-row digests when every selected row records one, else the report's
  whole recorded set), else ``policyengine_taxsim``, else
  ``identity_unrecorded: true``. ``--legacy-policyengine-taxsim VERSION``
  adds an explicitly supplied legacy package version (this helper cannot
  verify which version an unrecorded historical run used); the binding then
  also matches a report that records exactly that version and no binary
  digests, and still expires on any report that records binaries.

The merge re-derives all three on every application, so a TAXSIM re-pin, a
moved value, or a grown/shrunk population expires the entry instead of
letting it ride. Run this only after re-verifying the classifications
against the refreshed report, in the same commit as that report.

The report is the suite's committed FULL report: ``--report PATH``, else
the dashboard copy when it stores every mismatch row, else the file its
``summary.dispositioned.source_report`` pointer names. A pointer's path and
SHA256 must verify before its source can supply binding evidence. Selection uses the
merge's own selector (:func:`select_rows`); in a TAXSIM lane a row claimed
by two entries aborts (classification conservation). Entries that select no
row are reported and left untouched.

Edits are textual — each managed block is replaced or inserted after the
entry's ``expires_on_source_change`` line — so hand formatting and comments
elsewhere in the file survive. ``--check`` writes nothing and exits 1 when
any stamped binding differs from what the report yields.

A suite over a population whose individual records stay out of public data
(``axiom_oracles/comparison/record_level.py``) may hold no ``pinned`` values
or per-case selectors (``case_id``, ``case_selector.case_ids`` or
``case_ids_by_output``) in its tracked dispositions file. This helper refuses
such a file, with or without ``--check``, naming only entry ids: before it
reads a report when the suite's name, a comparison config that names it, or
an entry's case id or ``case_id_prefix`` (``uk-efrs-``) marks the suite; and
before it computes a binding when the rule withholds a report of the suite it
read (every dashboard copy of the suite, and the ``--report`` file or the
source a slim copy's pointer names), judged by its payload, its ``suite`` and
its path inside the repository, as given and with symlinks resolved (only
its file name outside it). Dashboard copies are the ``.json`` files the tree
guard in ``scripts/oracle_data.py`` reads as reports (every one under
``dashboard/public/data`` outside ``cases/`` and ``dispositions/``), decoded
as it decodes them: invalid UTF-8 replaced and a byte-order mark dropped. A
file there that no JSON reader decodes, or that cannot be read, may be any
suite's copy, so it counts as withheld.
``case_id_prefix`` selectors, whose bindings are digests, stay allowed.

Usage:
    uv run scripts/bind_dispositions.py <suite> [--report PATH] [--check]
        [--oracle-binding] [--legacy-policyengine-taxsim VERSION]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from axiom_oracles.comparison.dispositions import (  # noqa: E402
    row_binary_sha256,
    report_is_taxsim_lane,
    report_oracle_identity,
    select_rows,
    selection_binding,
    suite_context,
)
from axiom_oracles.comparison.record_level import (  # noqa: E402
    WITHHELD_CASE_ID_PREFIX,
    config_withholds_records,
    named_report_withholds_records,
    population_withholds_records,
)
from scripts.apply_dispositions import _resolve_source_pointer  # noqa: E402
from scripts.emit_disposition_artifacts import (  # noqa: E402
    _config_index,
    _selector_case_ids,
)
from scripts.oracle_data import (  # noqa: E402
    _UNCLEARED,
    _UNREADABLE,
    _lenient_document,
)

DISPOSITIONS_DIR = REPO_ROOT / "dispositions"
DASHBOARD_DATA_DIR = REPO_ROOT / "dashboard" / "public" / "data"
MANAGED_KEYS = ("pinned", "selector_binding", "oracle_binding")
_MULTI_ROW_SELECTORS = ("case_selector", "signatures", "match")


def suite_withholds_records(suite: str, entries: list = ()) -> bool:
    """Whether the record-level rule withholds ``suite`` before any report is read.

    Its name, a comparison config naming it, or a case id or case-id prefix
    one of ``entries`` selects (the enhanced-FRS adapter's ``uk-efrs-``)
    marks it, as ``scripts/emit_disposition_artifacts.py`` reads a mirror.
    """

    if population_withholds_records(suite):
        return True
    if any(
        config_withholds_records(yaml.safe_load(path.read_text()))
        for path in _config_index(REPO_ROOT / "comparisons").get(suite, ())
    ):
        return True
    return any(
        isinstance(case_id, str) and case_id.startswith(WITHHELD_CASE_ID_PREFIX)
        for entry in entries
        if isinstance(entry, dict)
        for case_id in _selector_case_ids(entry)
    )


def bound_report_withholds_records(path: Path, report: object) -> bool:
    """Whether the rule withholds a report this helper reads binding evidence from.

    The payload and its ``suite`` are read, and so is the report's path inside
    the repository (each directory and the file), both as given and with
    symlinks resolved, so a link's own name counts as much as its target's;
    of a path outside the repository only the file name is read, so the
    checkout's own directory name is never read.
    """

    names = [_repository_name(Path(os.path.abspath(path)), Path(os.path.abspath(REPO_ROOT)))]
    try:
        names.append(_repository_name(path.resolve(), REPO_ROOT.resolve()))
    except OSError:
        pass
    return named_report_withholds_records(report, *names)


def _repository_name(path: Path, root: Path) -> str:
    """``path`` relative to ``root``, or its file name when it lies outside."""

    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.name


def _refuse_per_case_entries(ledger: Path, suite: str, per_case: list[str]) -> None:
    raise SystemExit(
        f"{ledger.name}: {suite}'s individual records stay out of public data "
        "(axiom_oracles/comparison/record_level.py), so its tracked dispositions "
        "may hold no pinned values or per-case selectors; entries "
        f"{', '.join(per_case)} hold them: select by case_id_prefix instead"
    )


def per_case_entries(entries: list) -> list[str]:
    """Ids of entries that pin a row's values or select individual cases."""

    found = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        selector = entry.get("case_selector")
        selector = selector if isinstance(selector, dict) else {}
        if (
            entry.get("case_id") is not None
            or entry.get("pinned") is not None
            or selector.get("case_ids")
            or selector.get("case_ids_by_output")
        ):
            found.append(str(entry.get("id")))
    return found


def _is_full(report: dict) -> bool:
    summary = report.get("summary") or {}
    return len(report.get("mismatches") or []) == summary.get("mismatch_count")


def resolve_full_report(suite: str, explicit: Path | None) -> tuple[Path, dict]:
    """The suite's committed FULL report (see module docstring)."""

    path, report, _ = _resolve_full_report(suite, explicit)
    return path, report


def _dashboard_documents() -> list[tuple[Path, object]]:
    """Every dashboard file the tree guard reads as a report, decoded as it does.

    These are the ``.json`` files under the dashboard data directory outside
    ``cases/`` and ``dispositions/``, parsed strictly and, failing that, as a
    browser decodes them (``scripts/oracle_data.py``, ``_lenient_document``:
    invalid UTF-8 replaced, a byte-order mark dropped). A file that cannot be
    read, that no JSON reader decodes, or that only this parser's limits stop
    is ``None``.
    """

    documents: list[tuple[Path, object]] = []
    for path in sorted(DASHBOARD_DATA_DIR.rglob("*.json")):
        parts = path.relative_to(DASHBOARD_DATA_DIR).parts
        if (len(parts) > 1 and parts[0] in ("cases", "dispositions")) or path.is_dir():
            continue
        try:
            content = path.read_bytes()
        except OSError:
            documents.append((path, None))
            continue
        try:
            document = json.loads(content)
        except (ValueError, RecursionError):
            document = _lenient_document(content)
        if document is _UNREADABLE or document is _UNCLEARED:
            document = None
        documents.append((path, document))
    return documents


def _dashboard_copies(suite: str) -> list[tuple[Path, dict | None]]:
    """Every dashboard document whose ``suite`` is ``suite``, and every unreadable one.

    A file this helper cannot read (``None``) may be a copy of any suite, so
    ``main`` counts it as withheld.
    """

    return [
        (path, document)
        for path, document in _dashboard_documents()
        if document is None
        or (isinstance(document, dict) and document.get("suite") == suite)
    ]


def _resolve_full_report(
    suite: str, explicit: Path | None
) -> tuple[Path, dict, list[tuple[Path, dict | None]]]:
    """The FULL report, and every report of the suite read on the way to it.

    Those are every dashboard copy of the suite (with ``None`` for each
    dashboard file this helper cannot read), and the ``--report`` file or the
    source a slim copy's pointer names, at the pointer's path as given and at
    its resolved path.
    """

    copies = _dashboard_copies(suite)
    if explicit is not None:
        path = explicit if explicit.is_absolute() else REPO_ROOT / explicit
        report = json.loads(path.read_text())
        if report.get("suite") != suite:
            raise SystemExit(f"{path} is not a {suite} report")
        if not _is_full(report):
            raise SystemExit(
                f"{path} is not FULL (stored mismatch rows != mismatch_count)"
            )
        return path, report, [(path, report), *copies]
    candidates: list[tuple[Path, dict]] = []
    sources: list[tuple[Path, dict]] = []
    for path, report in copies:
        if report is None:
            continue
        if _is_full(report):
            candidates.append((path, report))
            continue
        block = (report.get("summary") or {}).get("dispositioned") or {}
        pointer = block.get("source_report") if isinstance(block, dict) else None
        if pointer is not None:
            problems: list[str] = []
            source = _resolve_source_pointer(
                path.relative_to(REPO_ROOT),
                suite,
                pointer,
                problems,
                repo_root=REPO_ROOT,
            )
            if source is None:
                raise SystemExit("\n".join(problems))
            candidates.append(source)
            # _resolve_source_pointer returns the resolved path; the pointer's
            # path as given is judged too, so a link under an FRS name to a
            # neutral report (or through such a directory) counts.
            sources.extend([source, (REPO_ROOT / pointer["path"], source[1])])
    if len(candidates) != 1:
        found = ", ".join(str(path.relative_to(REPO_ROOT)) for path, _ in candidates)
        raise SystemExit(
            f"need exactly one FULL {suite} report to bind against; found "
            f"{len(candidates)} ({found or 'none'}). Pass --report PATH."
        )
    return (*candidates[0], [*copies, *sources])


def computed_bindings(
    entries: list[dict],
    report: dict,
    *,
    lane: bool,
    oracle_binding: bool,
    legacy_version: str | None,
) -> tuple[dict[str, dict], list[str]]:
    """``{entry_id: {managed_key: value}}`` plus notes for skipped entries."""

    rows = list(report.get("mismatches") or [])
    # Bind the selector's current rows even when old pins have expired.
    # Keeping the pins here would hide precisely the drift --check must catch.
    selectors = [{key: value for key, value in entry.items() if key != "pinned"}
                 for entry in entries]
    _, selected, _, conflicts = select_rows(selectors, rows, conservation=lane)
    if conflicts:
        details = "; ".join(
            f"{row.get('case_id')}/{row.get('concept')} -> {claimants}"
            for row, claimants in conflicts[:10]
        )
        raise SystemExit(
            f"classification conservation failure: {len(conflicts)} rows are "
            f"claimed by more than one entry ({details})"
        )
    identity = report_oracle_identity(report)
    if identity["malformed"]:
        raise SystemExit("the report's recorded TAXSIM identity is malformed")
    bindings: dict[str, dict] = {}
    notes: list[str] = []
    for entry in entries:
        entry_id = str(entry.get("id"))
        entry_rows = selected[entry_id]
        if not entry_rows:
            notes.append(f"{entry_id}: selects no row in the report; left untouched")
            continue
        values: dict = {}
        if any(entry.get(key) is not None for key in _MULTI_ROW_SELECTORS):
            existing = entry.get("selector_binding")
            signature_form = (
                "signature_population_sha256" in existing
                if isinstance(existing, dict)
                else entry.get("signatures") is not None
            )
            values["selector_binding"] = selection_binding(
                entry_rows, signature=signature_form
            )
        elif entry.get("case_id") is not None:
            if len(entry_rows) != 1:
                raise SystemExit(
                    f"{entry_id}: case_id must select exactly one row; "
                    f"selected {len(entry_rows)}"
                )
            (row,) = entry_rows
            pinned = {"left": row.get("left"), "right": row.get("right")}
            previous = entry.get("pinned")
            previous = previous if isinstance(previous, dict) else {}
            if "difference" in previous:
                pinned["difference"] = row.get("difference")
            values["pinned"] = pinned
        if oracle_binding:
            values["oracle_binding"] = _oracle_binding(
                identity, entry_rows, legacy_version
            )
        bindings[entry_id] = values
    return bindings, notes


def _oracle_binding(
    identity: dict, rows: list[dict], legacy_version: str | None
) -> dict:
    shas = identity["taxsim_binary_sha256"]
    if shas is not None:
        per_row = [row_binary_sha256(row) for row in rows]
        relevant = set(per_row) if per_row and all(per_row) else set(shas)
        if not relevant <= set(shas):
            raise SystemExit("per-row TAXSIM binaries are absent from report identity")
        return {"taxsim_binary_sha256": sorted(relevant)}
    if identity["policyengine_taxsim"] is not None:
        return {"policyengine_taxsim": identity["policyengine_taxsim"]}
    binding: dict = {}
    if legacy_version:
        binding["policyengine_taxsim"] = legacy_version
    binding["identity_unrecorded"] = True
    return binding


def _render_block(key: str, value: object) -> str:
    text = yaml.safe_dump(
        {key: value}, sort_keys=False, default_flow_style=False, width=10**6
    )
    return "".join(f"  {line}\n" for line in text.splitlines())


def stamp(text: str, entry_id: str, updates: dict[str, object]) -> str:
    """Replace or insert managed blocks in one entry's YAML text."""

    entry_pattern = re.compile(
        rf"^- id: [\"']?{re.escape(entry_id)}[\"']?\n(?:.*\n)*?(?=^- id: |\Z)",
        re.M,
    )
    found = entry_pattern.search(text)
    if not found:
        raise SystemExit(f"could not locate the entry block for {entry_id}")
    block = found.group(0)
    for key in updates:
        block = re.sub(
            rf"^  {re.escape(key)}:[^\n]*\n(?:    [^\n]*\n)*", "", block, flags=re.M
        )
    expires = re.search(r"^  expires_on_source_change: .*\n", block, re.M)
    if not expires:
        raise SystemExit(f"{entry_id} lacks an expires_on_source_change line")
    insert = "".join(
        _render_block(key, updates[key]) for key in MANAGED_KEYS if key in updates
    )
    block = block[: expires.end()] + insert + block[expires.end():]
    return text[: found.start()] + block + text[found.end():]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite")
    parser.add_argument("--report", type=Path, default=None)
    parser.add_argument("--check", action="store_true")
    parser.add_argument(
        "--oracle-binding",
        action="store_true",
        help="Stamp oracle_binding even outside a TAXSIM lane.",
    )
    parser.add_argument("--legacy-policyengine-taxsim", default=None)
    args = parser.parse_args(argv)

    path = DISPOSITIONS_DIR / f"{args.suite}.yaml"
    if not path.exists():
        raise SystemExit(f"{path} does not exist")
    text = path.read_text()
    document = yaml.safe_load(text)
    entries = list(document.get("entries") or [])
    per_case = per_case_entries(entries)
    if per_case and suite_withholds_records(args.suite, entries):
        _refuse_per_case_entries(path, args.suite, per_case)
    report_path, report, read = _resolve_full_report(args.suite, args.report)
    # A neutral suite name and config can still front a withheld report: a
    # runtime-withheld --report file, another dashboard copy of the suite,
    # rows the rule recognises, or a dashboard file this helper cannot read,
    # which may be any suite's copy.
    if per_case and any(
        read_report is None or bound_report_withholds_records(read_path, read_report)
        for read_path, read_report in read
    ):
        _refuse_per_case_entries(path, args.suite, per_case)
    lane = (
        suite_context(args.suite, REPO_ROOT).taxsim_lane
        or report_is_taxsim_lane(report)
    )
    bindings, notes = computed_bindings(
        entries,
        report,
        lane=lane,
        oracle_binding=lane or args.oracle_binding,
        legacy_version=args.legacy_policyengine_taxsim,
    )
    for note in notes:
        print(f"note: {note}")

    drift: list[str] = []
    entries_by_id = {str(entry.get("id")): entry for entry in entries}
    for entry_id, values in bindings.items():
        updates = {
            key: value
            for key, value in values.items()
            if entries_by_id[entry_id].get(key) != value
        }
        if not updates:
            continue
        drift.append(f"{entry_id}: {', '.join(sorted(updates))}")
        if not args.check:
            text = stamp(text, entry_id, updates)

    try:
        rel_report = report_path.relative_to(REPO_ROOT)
    except ValueError:
        rel_report = report_path
    if args.check:
        if drift or notes:
            for line in drift:
                print(f"drift: {line}", file=sys.stderr)
            print(
                f"{len(drift)} entr{'y' if len(drift) == 1 else 'ies'} of "
                f"{path.name} are not bound to {rel_report}",
                file=sys.stderr,
            )
            return 1
        print(f"{path.name}: every binding matches {rel_report}")
        return 0
    if drift:
        path.write_text(text)
        if yaml.safe_load(path.read_text()) is None:  # pragma: no cover - defensive
            raise SystemExit(f"{path} no longer parses after stamping")
    print(
        f"stamped {len(drift)} entr{'y' if len(drift) == 1 else 'ies'} of "
        f"{path.name} against {rel_report}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
