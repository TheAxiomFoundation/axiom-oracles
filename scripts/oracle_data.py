#!/usr/bin/env python3
"""Publish generated oracle data separately from protected source history.

``prepare`` and ``verify-baseline`` are destructive and require a disposable checkout.
They combine current main source with the latest data before generation/checks.
``materialize`` changes only generated files in a reader's worktree; its
optional ``--baseline`` prepares an unverified detached producer merge so
generation can reconcile reviewed main data with already-published data.
"""

from __future__ import annotations

import argparse
import ast
from fnmatch import fnmatchcase
from functools import cache
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import signal
import stat
import subprocess
import sys
import tempfile

DATA_BRANCH = "oracle-data"
DATA_REF = f"refs/heads/{DATA_BRANCH}"
MAIN_REF = "refs/heads/main"
MANIFEST_PATH = "dashboard/public/data/manifest.json"
SNAPSHOT_PATH = "dashboard/public/data/snapshot.json"
SNAPSHOT_SCHEMA = "axiom.oracle_data_snapshot.v1"
# The checkout this script runs from, whose shared record-level rule it applies.
SOURCE_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DATA = "dashboard/public/data/"
CASES_DATA = f"{DASHBOARD_DATA}cases/"
DISPOSITIONS_DATA = f"{DASHBOARD_DATA}dispositions/"
# Reader scope: only generated outputs of the publication chain. The publisher
# carries full source history, including authored inputs beside these outputs;
# readers must keep those inputs at their own source revision.
DATA_PATHS = (
    "dashboard/public/data/",
    "conformance/scoreboard.json",
    "conformance/detail/",
    "conformance/history/",
    "conformance/exercise-census.json",
    "conformance/de-certificate-census.json",
    "conformance/executable/de-kindergeld-status.json",
    "conformance/executable/nz-treasury-incomeexplorer.json",
    "certificates/",
    "closure/de/summary.json",
    "closure/nz/summary.json",
    "comparisons/de-worker-dual-oracle/axiom-euromod.json",
    "comparisons/de-worker-dual-oracle/axiom-gettsim.json",
    "comparisons/de-worker-dual-oracle/unified-record.json",
    "comparisons/affected_map.json",
    "comparisons/nz-treasury-incomeexplorer/single-person-attestations.json",
    "axiom_oracles/data/euromod_be_coverage.json",
)
PUBLISH_GROUPS = {
    "all": DATA_PATHS,
    "dashboard": ("dashboard/public/data/",),
    "kpi": (
        "dashboard/public/data/rule_verification.json",
        "dashboard/public/data/rule_verification_summary.json",
    ),
}


class DataError(RuntimeError):
    """Publication or materialization cannot proceed safely."""


def _git(
    root: Path,
    *args: str,
    input: bytes | None = None,
    env: dict[str, str] | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess:
    result = subprocess.run(
        ["git", *args], cwd=root, input=input, env=env, capture_output=True
    )
    if check and result.returncode:
        message = result.stderr.decode(errors="replace").strip()
        raise DataError(f"git {args[0]} failed: {message}")
    return result


def _sha(root: Path, ref: str) -> str:
    return _git(root, "rev-parse", "--verify", ref).stdout.decode().strip()


def _repository(root: Path | None) -> Path:
    # Readers such as the dashboard's package scripts run below the root;
    # every publication path remains relative to the repository top level.
    return Path(
        _git(root or Path.cwd(), "rev-parse", "--show-toplevel").stdout.decode().strip()
    )


def _fetch(root: Path, ref: str, *, optional: bool = False) -> str | None:
    """Fetch an exact remote head, distinguishing absence from transport errors."""
    advertised = _git(root, "ls-remote", "--exit-code", "origin", ref, check=False)
    if advertised.returncode == 2 and optional:
        return None
    if advertised.returncode:
        reason = advertised.stderr.decode(errors="replace").strip()
        raise DataError(f"cannot read origin {ref}: {reason or 'ref is absent'}")
    # FETCH_HEAD is read immediately: another fetch must not replace it first.
    _git(root, "fetch", "--no-tags", "origin", ref)
    return _sha(root, "FETCH_HEAD")


def _ancestor(root: Path, older: str, newer: str) -> bool:
    result = _git(root, "merge-base", "--is-ancestor", older, newer, check=False)
    if result.returncode not in (0, 1):
        raise DataError("cannot inspect data branch ancestry")
    return result.returncode == 0


def _declared_output(script: str, name: str) -> str:
    """Read a generator's Path constant without importing its runtime dependencies.

    Output declarations use only REPO_ROOT, string literals and path division.
    Deliberately reject other expressions instead of executing generator code
    in dashboard readers, which otherwise need only Python's standard library.
    """
    scripts = Path(__file__).resolve().parent
    assignments = {
        node.targets[0].id: node.value
        for node in ast.parse((scripts / script).read_text()).body
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
    }

    def path_value(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Name):
            return (
                scripts.parent
                if node.id == "REPO_ROOT"
                else path_value(assignments[node.id])
            )
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            return path_value(node.left) / path_value(node.right)
        raise DataError(f"unsupported output declaration {script}:{name}")

    return path_value(assignments[name]).relative_to(scripts.parent).as_posix()


@cache
def _regenerated_aggregates() -> tuple[str, ...]:
    # One conflict policy for publishers and readers, derived from the same
    # output declarations the generators write. Dynamic families match only
    # JSON outputs; authored conformance inputs and primary reports stay closed.
    return (
        _declared_output("generate_dashboard_overview.py", "OUT"),
        _declared_output("check_vacuous_gate.py", "FRESHNESS_OUTPUT"),
        _declared_output("conformance_scoreboard.py", "SCOREBOARD_PATH"),
        _declared_output("conformance_scoreboard.py", "DASHBOARD_SCOREBOARD_PATH"),
        _declared_output("conformance_scoreboard.py", "DETAIL_DIR") + "/*.json",
        _declared_output("conformance_scoreboard.py", "HISTORY_DIR") + "/*/*.json",
        _declared_output("conformance_scoreboard.py", "DASHBOARD_DATA_DIR")
        + "/conformance_detail_*.json",
        _declared_output("conformance_burndown.py", "OUTPUT_PATH"),
        _declared_output("exercise_census.py", "OUTPUT_PATH"),
        _declared_output("de_certificate_census.py", "OUTPUT_PATH"),
        _declared_output("certify.py", "OUT_DIR") + "/*.json",
        _declared_output("generate_affected_map.py", "OUTPUT_PATH"),
        MANIFEST_PATH,
        SNAPSHOT_PATH,
    )


def _manifest_document(root: Path, identity: dict) -> dict:
    if identity["oid"] is None:
        return {"reports": []}
    if identity["mode"] not in ("100644", "100755"):
        raise DataError(
            "report manifest must be a regular JSON file; checkout unchanged"
        )
    try:
        doc = json.loads(_git(root, "cat-file", "blob", identity["oid"]).stdout)
        if (
            not isinstance(doc, dict)
            or not isinstance(doc.get("reports"), list)
            or any(not isinstance(entry, str) for entry in doc["reports"])
        ):
            raise ValueError("expected a reports list of file names")
    except ValueError as exc:
        raise DataError(
            f"cannot union report manifest: {exc}; checkout unchanged"
        ) from exc
    return doc


def _merge_bases(root: Path, source: str, data: str) -> list[str]:
    result = _git(root, "merge-base", "--all", source, data, check=False)
    if result.returncode not in (0, 1):
        raise DataError("cannot inspect source/data merge bases; checkout unchanged")
    return [line.decode() for line in result.stdout.splitlines() if line]


def _manifest_union(
    root: Path, source: str, data: str, *, prefer_data: bool
) -> bytes | None:
    """Merge the two report manifests three ways against their merge bases.

    A report either side adds is kept, so no addition is lost whichever side
    is preferred. A report that source removed since a merge base stays
    removed: the data side listing it, as it did at that base, does not
    re-list it. Only a data-side addition (a name no merge base lists) can
    bring back a name source does not list. Without a merge base this is the
    plain union.
    """
    identities = [
        _tree_identities(root, ref, [MANIFEST_PATH])[MANIFEST_PATH]
        for ref in (source, data)
    ]
    if identities[0] == identities[1]:
        return None
    documents = [_manifest_document(root, identity) for identity in identities]
    source_reports = set(documents[0]["reports"])
    withdrawn = set()
    for base in _merge_bases(root, source, data):
        base_identity = _tree_identities(root, base, [MANIFEST_PATH])[MANIFEST_PATH]
        withdrawn.update(
            name
            for name in _manifest_document(root, base_identity)["reports"]
            if name not in source_reports
        )
    preferred, other = documents[::-1] if prefer_data else documents
    preferred["reports"] = [
        name
        for name in dict.fromkeys(preferred["reports"] + other["reports"])
        if name not in withdrawn
    ]
    return (json.dumps(preferred, indent=2) + "\n").encode()


def _merge_tree(
    root: Path,
    source: str,
    data: str,
    *,
    prefer_data: bool = False,
    reconcile: bool = False,
) -> str:
    result = _git(root, "merge-tree", "--write-tree", "-z", source, data, check=False)
    if result.returncode not in (0, 1):
        details = (result.stdout + result.stderr).decode(errors="replace").strip()
        raise DataError(f"source/data merge failed; checkout unchanged:\n{details}")
    fields = result.stdout.split(b"\0")
    tree = fields[0].decode()
    conflicts = {}
    if result.returncode:
        for entry in fields[1:]:
            if not entry:
                break
            header, path = entry.split(b"\t", 1)
            mode, oid, stage = header.decode().split()
            conflicts.setdefault(path.decode(), {})[stage] = (mode, oid)
        unresolved = [
            path
            for path, stages in conflicts.items()
            if not (reconcile and _in_scope(path, DATA_PATHS))
            and not any(
                path.count("/") == pattern.count("/") and fnmatchcase(path, pattern)
                for pattern in _regenerated_aggregates()
            )
            or any(mode not in ("100644", "100755") for mode, _ in stages.values())
        ]
        if unresolved or not conflicts:
            raise DataError(
                "source/data merge failed; checkout unchanged; conflicting primary reports or authored inputs: "
                + ", ".join(unresolved)
                + "; keep reviewed main reports and follow "
                "comparisons/README.md#recovering-source-data-conflicts"
            )
    manifest = _manifest_union(root, source, data, prefer_data=prefer_data)
    merged = {
        path: identity
        for path, identity in _tree_identities(root, tree, list(DATA_PATHS)).items()
        if identity["oid"] is not None
    }
    source_files = _tree_identities(root, source, list(merged))
    data_files = _tree_identities(root, data, list(merged))
    synthetic = [
        path
        for path, identity in merged.items()
        if identity not in (source_files[path], data_files[path])
    ]
    unsupported = [
        path
        for path in synthetic
        if not any(
            path.count("/") == pattern.count("/") and fnmatchcase(path, pattern)
            for pattern in _regenerated_aggregates()
        )
    ]
    if unsupported and not reconcile:
        raise DataError(
            "source/data merge failed; checkout unchanged; conflicting primary reports or authored inputs: "
            + ", ".join(unsupported)
            + "; keep reviewed main reports and follow "
            "comparisons/README.md#recovering-source-data-conflicts"
        )
    # Ordinary producers must never regenerate an overview over a synthetic
    # primary report. Disposable aggregates select a whole side until rebuilt.
    preferred_files = data_files if prefer_data else source_files
    reviewed = {path: preferred_files[path] for path in synthetic}
    if reconcile:
        # Enumerate every owned path changed on reviewed main since any merge
        # base, including deletions, modes and files Git merged without a
        # conflict. Generated documents are indivisible: a clean textual merge
        # can silently combine results with unrelated provenance or totals.
        bases = _git(root, "merge-base", "--all", source, data).stdout.splitlines()
        paths = set()
        for base in bases:
            paths.update(
                path.decode()
                for path in _git(
                    root,
                    "diff",
                    "--no-renames",
                    "--name-only",
                    "-z",
                    base.decode(),
                    source,
                    "--",
                    *DATA_PATHS,
                ).stdout.split(b"\0")
                if path
            )
        # Rename detection can carry a main edit into a bot's new destination,
        # which is absent from main's changed-path list. No generated merge
        # result may invent bytes, even at such a destination.
        for path in synthetic:
            if source_files[path]["oid"] is None:
                reviewed[path] = data_files[path]
        reviewed.update(_tree_identities(root, source, sorted(paths)))
    if not conflicts and manifest is None and not reviewed:
        return tree
    # Resolve in a private index: a refused merge never touches HEAD, the real
    # index, or the worktree. Publishers verify after prepare; readers must
    # validate the resulting snapshot binding before applying this tree.
    with tempfile.TemporaryDirectory(prefix="oracle-data-merge-") as directory:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(directory) / "index")}
        _git(root, "read-tree", tree, env=env)
        updates = []
        source_conflicts = _tree_identities(root, source, list(conflicts))
        data_conflicts = _tree_identities(root, data, list(conflicts))
        for path, stages in conflicts.items():
            if _in_scope(path, DATA_PATHS):
                # Conflict stages can also be mapped from another pathname by
                # rename detection. Select only an actual source-path blob.
                identity = (data_conflicts if prefer_data else source_conflicts)[path]
                if reconcile and identity["oid"] is None:
                    identity = data_conflicts[path]
                mode, oid = identity["mode"] or "0", identity["oid"] or "0" * 40
            else:
                mode, oid = stages.get("3" if prefer_data else "2", ("0", "0" * 40))
            updates.append(f"{mode} {oid}\t{path}\0".encode())
        for path, identity in reviewed.items():
            mode, oid = identity["mode"] or "0", identity["oid"] or "0" * 40
            updates.append(f"{mode} {oid}\t{path}\0".encode())
        if manifest is not None:
            # The manifest is freshly assembled metadata, never a line merge;
            # retain report names from both sides for the regeneration chain.
            oid = (
                _git(root, "hash-object", "-w", "--stdin", input=manifest)
                .stdout.decode()
                .strip()
            )
            updates.append(f"100644 {oid}\t{MANIFEST_PATH}\0".encode())
        _git(
            root, "update-index", "-z", "--index-info", input=b"".join(updates), env=env
        )
        return _git(root, "write-tree", env=env).stdout.decode().strip()


def _commit_tree(root: Path, tree: str, *parents: str) -> str:
    # Local environment only: do not change developer or repository identity.
    env = os.environ.copy()
    env.update(
        GIT_AUTHOR_NAME="github-actions[bot]",
        GIT_AUTHOR_EMAIL="41898282+github-actions[bot]@users.noreply.github.com",
        GIT_COMMITTER_NAME="github-actions[bot]",
        GIT_COMMITTER_EMAIL="41898282+github-actions[bot]@users.noreply.github.com",
    )
    parent_args = [arg for parent in parents for arg in ("-p", parent)]
    return (
        _git(
            root,
            "commit-tree",
            tree,
            *parent_args,
            input=b"Merge current source and published oracle data\n",
            env=env,
        )
        .stdout.decode()
        .strip()
    )


def _composite_commit(root: Path, tree: str, source: str, data: str) -> str:
    if tree == _sha(root, f"{source}^{{tree}}") and _ancestor(root, data, source):
        return source
    if tree == _sha(root, f"{data}^{{tree}}") and _ancestor(root, source, data):
        return data
    return _commit_tree(root, tree, source, data)


def _scoped_tree(root: Path, source: str, target: str) -> str:
    """Apply only the publication delta to a private index, then write its tree."""
    fd, index_name = tempfile.mkstemp(prefix="oracle-data-index-")
    os.close(fd)
    os.unlink(index_name)
    env = os.environ.copy()
    env["GIT_INDEX_FILE"] = index_name
    try:
        _git(root, "read-tree", source, env=env)
        patch = _git(root, "diff", "--binary", source, target, "--", *DATA_PATHS).stdout
        if patch:
            _git(root, "apply", "--cached", "--binary", "-", input=patch, env=env)
        return _git(root, "write-tree", env=env).stdout.decode().strip()
    finally:
        Path(index_name).unlink(missing_ok=True)


def _reader_merge_tree(
    root: Path, source: str, data: str, *, producer: bool = False
) -> str:
    # Merge data changes in isolation. Source code carried by the full-history
    # data branch is irrelevant to a reader and can conflict with feature work.
    base = _git(root, "merge-base", source, data).stdout.decode().strip()
    scoped = _scoped_tree(root, base, data)
    data_only = (
        base
        if scoped == _sha(root, f"{base}^{{tree}}")
        else _commit_tree(root, scoped, base)
    )
    return _merge_tree(root, source, data_only, prefer_data=not producer)


def _state_path(root: Path) -> Path:
    location = Path(
        _git(root, "rev-parse", "--git-path", "oracle-data-materialized.json")
        .stdout.decode()
        .strip()
    )
    return location if location.is_absolute() else root / location


def _snapshot_document(root: Path, tree: str) -> dict:
    """Bind the complete generated-file set, including deletions and modes.

    Git blob object IDs hash the file contents (with Git's blob header). This
    records identities, not a claim that the generators or reports are correct.
    Publication runs the freshness gates before recording these identities.
    """
    manifest = _tree_identities(root, tree, [MANIFEST_PATH])[MANIFEST_PATH]
    if manifest["oid"] is not None:
        try:
            document = json.loads(
                _git(root, "cat-file", "blob", manifest["oid"]).stdout
            )
            if not isinstance(document, dict) or not isinstance(
                document.get("reports"), list
            ):
                raise ValueError("expected a reports list")
            if any(
                os.path.normpath(
                    os.path.join(str(root), "dashboard/public/data", name)
                ).casefold()
                == str(root / SNAPSHOT_PATH).casefold()
                for name in document["reports"]
            ):
                raise DataError(
                    "snapshot.json is reserved metadata and cannot be a dashboard report"
                )
            if any(
                not isinstance(name, str)
                or not name
                or name in (".", "..")
                or "\0" in name
                or PurePosixPath(name).name != name
                or "\\" in name
                for name in document["reports"]
            ):
                raise ValueError(
                    "report names must be plain file names inside dashboard/public/data"
                )
        except (ValueError, TypeError, KeyError) as exc:
            raise DataError("invalid report manifest; cannot bind snapshot") from exc
    files = _tree_identities(root, tree, list(DATA_PATHS))
    files = {
        path: identity
        for path, identity in files.items()
        if path != SNAPSHOT_PATH and identity["oid"] is not None
    }
    if any(identity["mode"] not in ("100644", "100755") for identity in files.values()):
        raise DataError(
            "snapshot contains non-regular generated files; checkout unchanged"
        )
    return {"schema": SNAPSHOT_SCHEMA, "files": files}


def _verify_snapshot(root: Path, tree: str) -> list[str]:
    identity = _tree_identities(root, tree, [SNAPSHOT_PATH])[SNAPSHOT_PATH]
    try:
        if identity["mode"] not in ("100644", "100755"):
            raise ValueError("missing regular snapshot.json")
        document = json.loads(_git(root, "cat-file", "blob", identity["oid"]).stdout)
        if document != _snapshot_document(root, tree):
            raise ValueError("generated-file hashes or file set differ")
    except (ValueError, TypeError) as exc:
        raise DataError(
            f"incompatible oracle-data snapshot: {exc}; checkout unchanged; "
            "prepare, regenerate and publish a reconciled snapshot first"
        ) from exc
    return [*document["files"], SNAPSHOT_PATH]


@cache
def _record_level():
    """The shared record-level rule, loaded by path.

    ``axiom_oracles/comparison/record_level.py`` imports only the standard
    library; importing the package would pull in its runtime dependencies,
    which dashboard readers of this script do not install.
    """
    path = SOURCE_ROOT / "axiom_oracles" / "comparison" / "record_level.py"
    spec = importlib.util.spec_from_file_location("oracle_data_record_level", path)
    if spec is None or spec.loader is None:
        raise DataError(f"cannot load the record-level rule {path}; checkout unchanged")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except OSError as exc:
        raise DataError(
            f"cannot load the record-level rule {path}: {exc}; checkout unchanged"
        ) from exc
    return module


#: A blob no JSON reader decodes, even with replacement characters.
_UNREADABLE = object()
#: A blob a JSON reader could decode that this parser cannot (a number past
#: Python's digit limit, nesting past its recursion limit): never cleared.
_UNCLEARED = object()


def _lenient_document(content: bytes) -> object:
    """``content``, which failed a strict parse, decoded as a browser decodes it.

    ``Response.json()`` replaces invalid UTF-8 and drops a byte-order mark
    before it parses, so a blob that parses that way is a document like any
    other: its rows are readable.
    """
    try:
        text = content.decode(json.detect_encoding(content), "replace")
        return json.loads(text.removeprefix("\ufeff"))
    except json.JSONDecodeError:
        return _UNREADABLE
    except (ValueError, RecursionError):
        return _UNCLEARED


def _blob_documents(root: Path, oids: dict[str, str]) -> dict[str, object]:
    """Each path's blob parsed as JSON, read through one ``git cat-file --batch``.

    A blob that fails a strict parse is parsed as a browser decodes it
    (``_lenient_document``): ``_UNREADABLE`` when no JSON reader decodes it,
    ``_UNCLEARED`` when only this parser's limits stop it.
    """
    unique = list(dict.fromkeys(oids.values()))
    if not unique:
        return {}
    output = _git(
        root, "cat-file", "--batch", input=("\n".join(unique) + "\n").encode()
    ).stdout
    contents: dict[str, bytes] = {}
    offset = 0
    for oid in unique:
        end = output.index(b"\n", offset)
        header = output[offset:end].decode().split()
        if len(header) != 3 or header[0] != oid or header[1] != "blob":
            raise DataError(f"cannot read data blob {oid}; checkout unchanged")
        size = int(header[2])
        contents[oid] = output[end + 1 : end + 1 + size]
        offset = end + 1 + size + 1
    documents: dict[str, object] = {}
    parsed: dict[str, object] = {}
    for path, oid in oids.items():
        if oid not in parsed:
            try:
                parsed[oid] = json.loads(contents[oid])
            except (ValueError, RecursionError):
                parsed[oid] = _lenient_document(contents[oid])
        documents[path] = parsed[oid]
    return documents


AFFECTED_MAP_PATH = "comparisons/affected_map.json"


def _affected_config_names(root: Path, tree: str) -> dict[str, list[object]]:
    """suite -> its report file and source config names in ``tree``'s affected map."""
    config_names: dict[str, list[object]] = {}
    listing = _git(
        root, "ls-tree", "-z", "--full-tree", tree, "--", AFFECTED_MAP_PATH
    ).stdout.split(b"\0")
    for entry in listing:
        if entry:
            header, _name = entry.split(b"\t", 1)
            _mode, kind, oid = header.decode().split()
            if kind != "blob":
                continue
            affected = _blob_documents(root, {AFFECTED_MAP_PATH: oid})[AFFECTED_MAP_PATH]
            suites = affected.get("suites") if isinstance(affected, dict) else None
            for item in suites if isinstance(suites, list) else ():
                if isinstance(item, dict) and isinstance(item.get("suite"), str):
                    config_names.setdefault(item["suite"], []).extend(
                        [item.get("report"), item.get("source")]
                    )
    return config_names


def _report_stem(name: object) -> object:
    """A report file name without its directories or ``.json`` suffix."""
    return name.rsplit("/", 1)[-1].removesuffix(".json") if isinstance(name, str) else None


def _withheld_mirror_problems(
    root: Path,
    blobs: dict,
    withheld_suites: set[str],
    config_names: dict[str, list[object]],
) -> list[str]:
    """Disposition mirrors that ship per-case selectors for a withheld suite.

    A mirror (``scripts/emit_disposition_artifacts.py``) for a withheld
    suite may keep its explanations but no ``cases`` selector. The suite is
    withheld when the mirror's file name or ``suite``, a report or case
    artifact of that suite in the tree, the suite's entry in the tree's
    ``comparisons/affected_map.json`` (its report file and source config
    names, ``config_names``), or any case id the mirror selects marks a
    withheld population. The config's other fields are not read here (this
    guard imports only the standard library): the emitter applies the full
    config rule. A mirror that is not a mapping is refused outright when
    this parser cannot clear it (``_UNCLEARED``, whatever its name), or when
    its file name, a report or case artifact of its suite, its affected-map
    entry, or a case id one of its list items selects (``cases``) marks a
    withheld population.
    """
    rule = _record_level()
    paths = sorted(
        path for path in blobs if path.startswith(DISPOSITIONS_DATA) and path.endswith(".json")
    )
    if not paths:
        return []
    mirrors = _blob_documents(root, {path: blobs[path]["oid"] for path in paths})
    problems = []
    for path in paths:
        mirror = mirrors[path]
        stem = path[len(DISPOSITIONS_DATA) :].removesuffix(".json")
        if not isinstance(mirror, dict):
            # A mirror that is no mapping is refused for a suite withheld by
            # its file name (each directory and the file), elsewhere in the
            # tree or by its affected-map report or config, or by a case id
            # a list item's cases select, as a dict mirror would be.
            listed = [
                case_id
                for item in (mirror if isinstance(mirror, list) else ())
                if isinstance(item, dict) and isinstance(item.get("cases"), list)
                for case_id in item["cases"]
            ]
            if (
                mirror is _UNCLEARED
                or rule.named_report_withholds_records({}, stem)
                or stem in withheld_suites
                or rule.named_report_withholds_records({}, *config_names.get(stem, ()))
                or any(rule.case_row_withholds_records({"id": case_id}) for case_id in listed)
            ):
                problems.append(f"{path}: unreadable disposition mirror of a withheld population")
            continue
        suite = mirror.get("suite") if isinstance(mirror.get("suite"), str) else None
        entries = mirror.get("entries")
        selected = [
            entry.get("cases")
            for entry in (entries if isinstance(entries, list) else ())
            if isinstance(entry, dict) and entry.get("cases")
        ]
        case_ids = [
            case_id for cases in selected if isinstance(cases, list) for case_id in cases
        ]
        withheld = (
            rule.named_report_withholds_records({}, stem, suite)
            or bool({stem, suite} & withheld_suites)
            or rule.named_report_withholds_records(
                {}, *config_names.get(suite, ()), *config_names.get(stem, ())
            )
            or any(rule.case_row_withholds_records({"id": case_id}) for case_id in case_ids)
        )
        if withheld and selected:
            problems.append(f"{path}: per-case selectors of a withheld population")
    return problems


def _withheld_record_problems(root: Path, tree: str) -> list[str]:
    """Where ``tree``'s dashboard data would publish a withheld population's records.

    Applies ``axiom_oracles.comparison.record_level`` to the tree's
    ``dashboard/public/data``, parsing every JSON file there with no content
    prefilter:

    * case artifacts under ``cases/``: a directory whose name, index or any
      chunk row marks a withheld population, or whose name, index ``suite``
      or index ``source`` names a suite or report file the rule withholds
      elsewhere in the tree (a report or overview entry, read first), or
      whose suite's ``comparisons/affected_map.json`` entry names a withheld
      report or config, is refused whole;
    * every other JSON file outside ``dispositions/`` (reports, the
      overview, the manifest, generated indexes): each document and each
      overview entry is classified by its payload, its suite and its file
      name (``named_report_withholds_records``) and refused when it is
      withheld and holds rows under any ``RECORD_LEVEL_KEYS`` key; any
      non-empty bare list is refused when one of its rows marks a withheld
      population, as a chunk's rows do, or, whatever its items, when its
      name (each directory and the file) does; unlike a case directory's
      name, its directories are not compared with the suites and report
      files withheld elsewhere in the tree;
    * disposition mirrors under ``dispositions/``
      (``_withheld_mirror_problems``): a withheld suite's mirror may hold no
      per-case selector, and one that is not a mapping is refused when its
      suite is withheld, a case id its list items select marks a withheld
      population, or this parser cannot clear it;
    * the manifest may not list a withheld report the tree does not hold.

    A withheld population (the enhanced FRS) may keep row-free aggregate
    reports. A ``.json`` blob that fails a strict parse is parsed as a
    browser's ``Response.json()`` decodes it (invalid UTF-8 replaced, a
    byte-order mark dropped) and classified like any other; one only this
    parser's limits stop (digits, nesting) is refused whatever its name, its
    case directory with it. A blob no JSON reader decodes even so is refused
    only under a withheld name: the rule cannot read rows from it, nor can
    the dashboard. Files that are not ``.json`` (``run_log_events.jsonl``)
    are not read.
    """
    rule = _record_level()
    listing = _git(
        root, "ls-tree", "-r", "-z", "--full-tree", tree, "--", DASHBOARD_DATA
    ).stdout
    blobs = {}
    for entry in listing.split(b"\0"):
        if entry:
            header, name = entry.split(b"\t", 1)
            mode, kind, oid = header.decode().split()
            if kind == "blob":
                blobs[name.decode()] = {"oid": oid, "mode": mode}
    problems: list[str] = []
    # Suites and report file names (stems) the rule withholds, for the case
    # directories and disposition mirrors below.
    withheld_suites: set[str] = set()
    withheld_reports: set[str] = set()
    report_problems: list[str] = []
    # Every report JSON is parsed: no content prefilter, so a neutral-named
    # report the rule classifies only from its payload (a gb local-override
    # dataset block, say) is read like any other. Disposition mirrors have a
    # check of their own below.
    reports = sorted(
        path
        for path in blobs
        if path.endswith(".json")
        and not path.startswith((CASES_DATA, DISPOSITIONS_DATA))
    )
    documents = _blob_documents(root, {path: blobs[path]["oid"] for path in reports})
    for path in reports:
        document = documents[path]
        name = path[len(DASHBOARD_DATA) :]
        if document is _UNCLEARED:
            report_problems.append(f"{path}: JSON the record-level rule cannot parse to clear")
            continue
        if document is _UNREADABLE:
            # Bytes no JSON reader decodes, even with replacement characters,
            # hold no report the dashboard can read; under a withheld name
            # they fail closed.
            if rule.population_withholds_records(name.removesuffix(".json")):
                report_problems.append(f"{path}: unreadable report of a withheld population")
            continue
        if isinstance(document, list):
            # Any non-empty bare list outside cases/ is refused when one of
            # its rows marks a withheld population (as a chunk's rows do) or,
            # whatever its items, when its name does: each directory and the
            # file (scripts/check_record_level_artifacts.py refuses a list
            # document by its file name too). Its directories are not
            # compared with withheld_suites or withheld_reports, as a case
            # directory's name is.
            if document and (
                rule.named_report_withholds_records({}, name)
                or any(rule.case_row_withholds_records(row) for row in document)
            ):
                report_problems.append(f"{path}: non-empty list of a withheld population")
            continue
        if not isinstance(document, dict):
            continue
        # The overview bundles one entry per report: check each entry too.
        bundled = document.get("reports")
        entries = [document, *(bundled if isinstance(bundled, list) else [])]
        for report in entries:
            if not isinstance(report, dict):
                continue
            if report is document:
                file = name
                label = path
            else:
                file = report.get("file")
                label = f"{path} entry {file}"
            withheld = rule.named_report_withholds_records(report, file)
            if withheld:
                if isinstance(file, str):
                    withheld_reports.add(_report_stem(file))
                if isinstance(report.get("suite"), str):
                    withheld_suites.add(report["suite"])
            rows = [key for key in rule.RECORD_LEVEL_KEYS if report.get(key)]
            if withheld and rows:
                report_problems.append(
                    f"{label}: record-level {', '.join(rows)} of a withheld population"
                )
    # Case chunks and their indexes are read, whatever their directory is
    # called: a directory is withheld when its name, its index (suite,
    # source label, population fields) or any chunk row (case id, metadata,
    # population fields) marks a withheld population; when its name, index
    # suite or index source names a suite or report file withheld above; or
    # when that suite's affected-map report or config is withheld. Then
    # every file in it is refused.
    config_names = _affected_config_names(root, tree)
    case_paths = sorted(path for path in blobs if path.startswith(CASES_DATA))
    case_documents = _blob_documents(
        root, {path: blobs[path]["oid"] for path in case_paths if path.endswith(".json")}
    )
    by_directory: dict[str, list[str]] = {}
    for path in case_paths:
        by_directory.setdefault(path[len(CASES_DATA) :].split("/", 1)[0], []).append(path)
    for directory, paths in sorted(by_directory.items()):
        suites = {directory}
        names: set[object] = {directory}
        withheld = rule.population_withholds_records(directory)
        for path in paths:
            document = case_documents.get(path)
            if isinstance(document, dict):
                suites.add(document.get("suite"))
                names.update([document.get("suite"), _report_stem(document.get("source"))])
                withheld = withheld or rule.named_report_withholds_records(
                    document, document.get("source")
                )
            elif isinstance(document, list):
                withheld = withheld or any(
                    rule.case_row_withholds_records(row) for row in document
                )
            elif document is _UNCLEARED:
                withheld = True
        suites = {suite for suite in suites if isinstance(suite, str)}
        names = {name for name in names if isinstance(name, str)}
        withheld = (
            withheld
            or bool(names & (withheld_suites | withheld_reports))
            or any(
                rule.named_report_withholds_records({}, *config_names.get(suite, ()))
                for suite in suites
            )
        )
        if withheld:
            withheld_suites.update(suites)
            problems.extend(f"{path}: case artifacts of a withheld population" for path in paths)
    problems.extend(report_problems)
    problems.extend(_withheld_mirror_problems(root, blobs, withheld_suites, config_names))
    # A manifest entry naming a withheld report must have a row-free report
    # behind it (checked above): a merge must not re-list a withdrawn one.
    # A malformed manifest is refused by the snapshot binding instead.
    manifest = documents.get(MANIFEST_PATH)
    listed = manifest.get("reports") if isinstance(manifest, dict) else []
    problems.extend(
        f"{MANIFEST_PATH} lists {name}, a withheld population's report the tree does not hold"
        for name in (listed if isinstance(listed, list) else [])
        if isinstance(name, str)
        and rule.population_withholds_records(name.removesuffix(".json"))
        and f"{DASHBOARD_DATA}{name}" not in blobs
    )
    return problems


def _guard_withheld_records(root: Path, tree: str) -> None:
    """Refuse ``tree`` when its dashboard data holds a withheld population's rows.

    Reads what ``_withheld_record_problems`` reads: the ``.json`` blobs under
    ``dashboard/public/data`` in ``tree`` and ``comparisons/affected_map.json``,
    not the other ``DATA_PATHS`` and not the working tree. Callers run it
    before they change checkout files or commit: ``prepare`` and
    ``materialize`` (only when the oracle-data branch exists, so there is
    published data to merge), ``publish`` on its exact candidate, and
    ``write_snapshot`` before it binds one.
    """
    problems = _withheld_record_problems(root, tree)
    if problems:
        raise DataError(
            "the data tree would publish individual records of a population "
            "whose records stay out of public data "
            "(axiom_oracles/comparison/record_level.py); this command changed "
            "no checkout file and published nothing: " + "; ".join(problems)
        )


def write_snapshot(root: Path | None = None) -> None:
    """Record generated identities after the caller's regeneration/check gates.

    Use a private index so this also binds untracked generated files without
    staging unrelated changes. This function itself does not run freshness gates.
    """
    root = _repository(root)
    ignored = _git(root, "check-ignore", "--quiet", "--", SNAPSHOT_PATH, check=False)
    if ignored.returncode == 0:
        raise DataError("snapshot.json is ignored; refusing snapshot binding")
    if ignored.returncode != 1:
        raise DataError(
            "cannot inspect snapshot ignore rules; refusing snapshot binding"
        )
    tree = _publication_tree(root, DATA_PATHS)
    # commit_refreshed_report.sh copies bundle files after prepare and pushes
    # without publish(); its `snapshot` call here is the guard on what it
    # pushes. publish() runs the guard on its own candidate.
    _guard_withheld_records(root, tree)
    document = _snapshot_document(root, tree)
    untracked = _git(root, "ls-files", "--others", "-z", "--", *DATA_PATHS).stdout
    if any(
        path.decode() != SNAPSHOT_PATH and path.decode() not in document["files"]
        for path in untracked.split(b"\0")
        if path
    ):
        raise DataError(
            "generated files are outside the candidate snapshot; refusing snapshot binding"
        )
    paths = list(document["files"])
    _guard_checkout_bytes(root, [*paths, SNAPSHOT_PATH])
    if _worktree_identities(root, paths) != document["files"]:
        raise DataError(
            "generated bytes differ from their staged Git blobs; refusing snapshot binding"
        )
    (root / SNAPSHOT_PATH).write_text(json.dumps(document, sort_keys=True) + "\n")


def _publication_tree(root: Path, scope: tuple[str, ...]) -> str:
    """Build exactly what would be committed, without changing the real index."""
    with tempfile.TemporaryDirectory(prefix="oracle-data-candidate-") as directory:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(directory) / "index")}
        _git(root, "read-tree", "HEAD", env=env)
        tracked = _git(
            root, "ls-tree", "-r", "--name-only", "-z", "HEAD", "--", *scope
        ).stdout.split(b"\0")
        # Optional aggregate families need not exist in every source revision.
        # Keep tracked deletions, but do not pass never-present pathspecs to add.
        selected = [
            path
            for path in scope
            if os.path.lexists(root / path)
            or any(name and _in_scope(name.decode(), (path,)) for name in tracked)
        ]
        if selected:
            _git(root, "add", "-A", "--", *selected, env=env)
        return _git(root, "write-tree", env=env).stdout.decode().strip()


def _bind_publication(root: Path, tree: str) -> None:
    document = _snapshot_document(root, tree)
    # Check every bound path, as write_snapshot does. A published attribute
    # such as `sidecar.json text eol=crlf` would otherwise bind here and then
    # make every later snapshot writer refuse in prepare and reconcile.
    _guard_checkout_bytes(root, [*document["files"], SNAPSHOT_PATH])
    (root / SNAPSHOT_PATH).write_text(json.dumps(document, sort_keys=True) + "\n")
    _git(root, "add", "--", SNAPSHOT_PATH)


def _verify_publication(root: Path, tree: str) -> None:
    """Run all publication gates against the exact candidate, never local edits."""
    runner = _git(
        root, "show", f"{tree}:scripts/commit_refreshed_report.sh", check=False
    )
    if runner.returncode or b"VERIFY_DERIVED_REFRESH" not in runner.stdout:
        raise DataError(
            "publication requires the check-only freshness gate runner; nothing committed"
        )
    with tempfile.TemporaryDirectory(prefix="oracle-data-verify-") as directory:
        checkout = Path(directory) / "checkout"
        _git(
            root,
            "clone",
            "--quiet",
            "--shared",
            "--no-checkout",
            str(root),
            str(checkout),
        )
        candidate = _commit_tree(root, tree, _sha(root, "HEAD"))
        _checkout_baseline(checkout, candidate)
        # A shared clone's origin is the disposable publisher, which need not
        # have a local main branch. NZ ancestor gates must see the actual
        # remote main history rather than silently losing their merge-base.
        main = _fetch(root, MAIN_REF)
        assert main is not None
        _git(checkout, "update-ref", "refs/remotes/origin/main", main)
        env = {
            **os.environ,
            "VERIFY_DERIVED_REFRESH": "1",
            "SIMULATE_DERIVED_REFRESH": "0",
            "PYTHON": sys.executable,
            "PYTHONPATH": str(checkout),
            "AXIOM_ORACLES_DATA_SOURCE": "checkout",
        }
        try:
            process = subprocess.Popen(
                ["bash", "scripts/commit_refreshed_report.sh", "recovery", DATA_BRANCH],
                cwd=checkout,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
        except OSError as exc:
            raise DataError(
                f"publication gate environment failed; nothing committed: {exc}"
            ) from exc
        with process:
            try:
                output, errors = process.communicate(timeout=540)
            except subprocess.TimeoutExpired as exc:
                os.killpg(process.pid, signal.SIGKILL)
                process.communicate()
                raise DataError(
                    "publication freshness gates timed out; nothing committed"
                ) from exc
        if process.returncode:
            diagnostics = output + errors
            if (
                process.returncode in (126, 127)
                or re.search(
                    r"ModuleNotFoundError:|ImportError:|command not found",
                    diagnostics,
                )
                or (
                    "FileNotFoundError:" in diagnostics
                    and (
                        "subprocess.py" in diagnostics
                        or re.search(
                            r"No such file or directory: ['\"](?:git|bash|sh|curl|uv|python[\d.]*)['\"]",
                            diagnostics,
                        )
                    )
                )
            ):
                raise DataError(
                    "publication gate environment failed; install the package and required tools; "
                    f"nothing committed:\n{output}{errors}"
                )
            raise DataError(
                "publication freshness gates failed; prepare and regenerate all affected aggregates; "
                f"nothing committed:\n{output}{errors}"
            )
        expected = {
            path: identity
            for path, identity in _tree_identities(root, tree, list(DATA_PATHS)).items()
            if identity["oid"] is not None
        }
        if (
            _worktree_identities(checkout, list(expected)) != expected
            or _publication_tree(checkout, DATA_PATHS) != tree
        ):
            raise DataError(
                "freshness gates changed candidate generated files; nothing committed"
            )


def _read_state(root: Path) -> dict:
    try:
        state = json.loads(_state_path(root).read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise DataError(f"cannot read previous data materialization: {exc}") from exc
    if not isinstance(state, dict) or any(
        not isinstance(path, str)
        or "\0" in path
        or PurePosixPath(path).is_absolute()
        or ".." in PurePosixPath(path).parts
        or not _in_scope(path, DATA_PATHS)
        or not isinstance(identity, dict)
        or set(identity) != {"oid", "mode"}
        for path, identity in state.items()
    ):
        raise DataError("invalid previous data materialization metadata")
    return state


def _tree_identities(root: Path, tree: str, paths: list[str]) -> dict:
    identities = {path: {"oid": None, "mode": None} for path in paths}
    for start in range(0, len(paths), 200):
        entries = _git(
            root,
            "ls-tree",
            "-r",
            "-z",
            "--full-tree",
            tree,
            "--",
            *paths[start : start + 200],
        ).stdout
        for entry in entries.split(b"\0"):
            if entry:
                header, name = entry.split(b"\t", 1)
                mode, _, oid = header.decode().split()
                identities[name.decode()] = {"oid": oid, "mode": mode}
    return identities


def _worktree_identity(root: Path, path: str) -> dict:
    absolute = root / path
    try:
        mode = absolute.lstat().st_mode
    except FileNotFoundError:
        return {"oid": None, "mode": None}
    if stat.S_ISLNK(mode):
        oid = (
            _git(
                root, "hash-object", "--stdin", input=os.fsencode(os.readlink(absolute))
            )
            .stdout.decode()
            .strip()
        )
        return {"oid": oid, "mode": "120000"}
    if not stat.S_ISREG(mode):
        raise DataError(f"local data path {path} is not a file; checkout unchanged")
    oid = _git(root, "hash-object", "--no-filters", "--", path).stdout.decode().strip()
    return {"oid": oid, "mode": "100755" if mode & 0o111 else "100644"}


def _worktree_identities(root: Path, paths: list[str]) -> dict:
    # One Git process per file makes a bound real-corpus reader take minutes.
    # Hash raw bytes: clean filters must not hide a report/overview mismatch.
    identities, regular = {}, []
    for path in paths:
        try:
            mode = (root / path).lstat().st_mode
        except FileNotFoundError:
            identities[path] = {"oid": None, "mode": None}
            continue
        if stat.S_ISREG(mode):
            identities[path] = {"mode": "100755" if mode & 0o111 else "100644"}
            regular.append(path)
        else:
            identities[path] = _worktree_identity(root, path)
    for start in range(0, len(regular), 200):
        batch = regular[start : start + 200]
        hashes = (
            _git(root, "hash-object", "--no-filters", "--", *batch)
            .stdout.decode()
            .splitlines()
        )
        if len(hashes) != len(batch):
            raise DataError("cannot hash generated files; checkout unchanged")
        for path, oid in zip(batch, hashes, strict=True):
            identities[path]["oid"] = oid
    return identities


def _restore_blobs(root: Path, identities: dict) -> None:
    """Write raw Git blobs, bypassing attributes, encodings and clean/smudge filters."""
    if any(
        identity["oid"] is not None and identity["mode"] not in ("100644", "100755")
        for identity in identities.values()
    ):
        raise DataError("cannot materialize non-regular generated files")
    present = {path: value for path, value in identities.items() if value["oid"]}
    if present:
        # Stream one blob at a time through one Git process, keeping both memory
        # and process counts bounded for full-corpus materializations.
        with subprocess.Popen(
            ["git", "cat-file", "--batch"],
            cwd=root,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ) as process:
            assert process.stdin is not None and process.stdout is not None
            try:
                for path, identity in present.items():
                    process.stdin.write(identity["oid"].encode() + b"\n")
                    process.stdin.flush()
                    header = process.stdout.readline().split()
                    if len(header) != 3 or header[:2] != [
                        identity["oid"].encode(),
                        b"blob",
                    ]:
                        raise DataError(f"cannot read exact generated blob for {path}")
                    remaining = int(header[2])
                    target = root / path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    fd, name = tempfile.mkstemp(
                        prefix=".oracle-data-", dir=target.parent
                    )
                    try:
                        with os.fdopen(fd, "wb") as output:
                            while remaining:
                                chunk = process.stdout.read(min(remaining, 1024 * 1024))
                                if not chunk:
                                    raise DataError(
                                        f"truncated generated blob for {path}"
                                    )
                                output.write(chunk)
                                remaining -= len(chunk)
                        if process.stdout.read(1) != b"\n":
                            raise DataError(
                                f"invalid generated blob framing for {path}"
                            )
                        os.chmod(name, int(identity["mode"], 8) & 0o777)
                        os.replace(name, target)
                    finally:
                        Path(name).unlink(missing_ok=True)
                process.stdin.close()
                if process.wait():
                    raise DataError("cannot materialize exact generated blobs")
            except (OSError, ValueError) as exc:
                raise DataError(
                    f"cannot materialize exact generated bytes: {exc}"
                ) from exc
            finally:
                if process.poll() is None:
                    process.terminate()
    for path, identity in identities.items():
        if identity["oid"] is None:
            (root / path).unlink(missing_ok=True)


def _checkout_transformations(root: Path, paths: list[str]) -> list[str]:
    """Name each Git setting that can rewrite these paths' bytes on checkout."""
    found = []
    for name, safe in (
        ("core.autocrlf", {"false", "no", "off", "0", "input"}),
        ("core.eol", {"lf", "native"}),
    ):
        configured = _git(root, "config", "--get", name, check=False)
        value = configured.stdout.decode().strip().lower()
        if configured.returncode == 0 and value not in safe:
            found.append(f"{name}={value}")
    attributes = _git(
        root,
        "check-attr",
        "-z",
        "--stdin",
        "--all",
        input=b"".join(path.encode() + b"\0" for path in paths),
    ).stdout.split(b"\0")
    for start in range(0, len(attributes) - 1, 3):
        path, attribute, value = attributes[start : start + 3]
        if (attribute == b"eol" and value.lower() == b"crlf") or attribute in (
            b"filter",
            b"working-tree-encoding",
            b"ident",
        ):
            found.append(
                f"{path.decode()}: {attribute.decode()}={value.decode()} attribute"
            )
    return list(dict.fromkeys(found))


def _guard_checkout_bytes(root: Path, paths: list[str]) -> None:
    """Refuse transformations while binding Git-staged producer bytes."""
    if _checkout_transformations(root, paths):
        raise DataError(
            "Git checkout filters can change bound data bytes; checkout unchanged"
        )


def _converted_checkout_error(root: Path, path: str, allowed: list[dict]) -> str | None:
    """Explain a refusal caused by Git's own checkout conversion of a file.

    The raw bytes differ from every allowed blob, but Git's clean conversion
    (``hash-object --path``) maps them back to one: the checkout was converted,
    not edited. Under ``core.autocrlf=true``, the Git for Windows default, every
    JSON file reads this way.
    """
    target = root / path
    if not target.is_file() or target.is_symlink():
        return None
    settings = _checkout_transformations(root, [path])
    if not settings:
        return None
    cleaned = _git(root, "hash-object", "--path", path, "--", str(target), check=False)
    if cleaned.returncode or cleaned.stdout.decode().strip() not in {
        identity["oid"] for identity in allowed if identity["oid"]
    }:
        return None
    return (
        f"Git converted the checkout bytes of {path} ({'; '.join(settings)}), so "
        "they no longer equal the bound blobs; turn that conversion off for this "
        "repository and check the data files out again, or set "
        "AXIOM_ORACLES_DATA_SOURCE=checkout to read the checkout as is; "
        "checkout unchanged"
    )


def _guard_worktree(
    root: Path,
    source: str,
    tree: str,
    paths: list[str],
    previous: dict,
    *,
    baseline: bool = False,
) -> dict:
    # Check every target before restoring even the first one. A final-file
    # identity cannot detect a local directory symlink redirecting a deletion
    # to a matching file outside the checkout. Keep final symlinks in the
    # separate identity check below, where their mode and link bytes matter.
    for path in paths:
        parent = root
        for part in PurePosixPath(path).parts[:-1]:
            parent /= part
            try:
                mode = parent.lstat().st_mode
            except FileNotFoundError:
                break  # Restore may create missing directories.
            if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
                raise DataError(
                    f"local data parent {parent.relative_to(root)} is not a directory; checkout unchanged"
                )
    for start in range(0, len(paths), 200):
        changed = _git(
            root,
            "diff",
            "--cached",
            "--name-only",
            "-z",
            "--",
            *paths[start : start + 200],
        ).stdout
        if changed:
            raise DataError(
                "staged data overlaps published updates; checkout unchanged"
            )
    committed = _tree_identities(root, source, paths)
    desired = _tree_identities(root, tree, paths)
    if any(
        identity["oid"] is not None and identity["mode"] not in ("100644", "100755")
        for identity in desired.values()
    ):
        raise DataError(
            "cannot materialize non-regular generated files; checkout unchanged"
        )
    current_files = _worktree_identities(root, paths)
    for path in paths:
        current = current_files[path]
        allowed = [committed[path], desired[path]]
        if path in previous:
            allowed.append(previous[path])
        if current not in allowed:
            raise DataError(
                _converted_checkout_error(root, path, allowed)
                or f"local data edits overlap published update at {path}; checkout unchanged"
            )
        if (
            baseline
            and committed[path]["oid"] is not None
            and current != committed[path]
        ):
            raise DataError(
                "baseline requires a clean tracked checkout; checkout unchanged"
            )
    return desired


def _write_state(root: Path, state: dict) -> None:
    location = _state_path(root)
    fd, name = tempfile.mkstemp(prefix="oracle-data-materialized-", dir=location.parent)
    try:
        with os.fdopen(fd, "w") as output:
            output.write(json.dumps(state, sort_keys=True) + "\n")
        os.replace(name, location)
    finally:
        Path(name).unlink(missing_ok=True)


def _checkout_baseline(root: Path, commit: str) -> None:
    _git(root, "checkout", "--detach", "--force", commit)
    _git(root, "reset", "--hard", commit)
    generated = {
        path: identity
        for path, identity in _tree_identities(root, commit, list(DATA_PATHS)).items()
        if identity["oid"] is not None
    }
    actual = _worktree_identities(root, list(generated))
    _restore_blobs(
        root,
        {
            path: identity
            for path, identity in generated.items()
            if actual[path] != identity
        },
    )


def prepare(root: Path | None = None, *, reconcile: bool = False) -> str:
    """Prepare a disposable publisher from current remote main and data."""
    root = _repository(root)
    main = _fetch(root, MAIN_REF)
    assert main is not None
    data = _fetch(root, DATA_REF, optional=True)
    baseline = main
    if data is not None:
        # Reconciliation keeps whole reviewed main bytes for changed generated
        # reports. Full regeneration and exact-candidate gates are mandatory
        # before the automated publisher may bind or publish this merge.
        # Authored inputs outside DATA_PATHS always remain fail-closed.
        tree = _merge_tree(root, main, data, reconcile=reconcile)
        _guard_withheld_records(root, tree)
        baseline = _composite_commit(root, tree, main, data)
    _checkout_baseline(root, baseline)
    return baseline


def verify_baseline(root: Path | None = None) -> None:
    """Prepare and check a disposable producer without generating or publishing data."""
    root = _repository(root)
    prepare(root)
    _verify_publication(root, _publication_tree(root, DATA_PATHS))


def materialize(root: Path | None = None, *, baseline: bool = False) -> list[str]:
    """Read bound data, or prepare an unverified producer baseline.

    Producer baselines use the publisher's aggregate conflict policy. They
    deliberately accept an unbound merged tree: generation and candidate
    gates must reconcile it before publication. Consumer reads verify the
    exact published binding before changing any checkout bytes.
    """
    if os.environ.get("AXIOM_ORACLES_DATA_SOURCE") == "checkout":
        return []
    root = _repository(root)
    source = _sha(root, "HEAD")
    data = _fetch(root, DATA_REF, optional=True)
    # A disappeared branch also removes the last overlay. Reconcile recorded
    # paths against HEAD with exactly the same guards as an ordinary refresh.
    tree = (
        source
        if data is None
        else _reader_merge_tree(root, source, data, producer=baseline)
    )
    if data is not None:
        # Before any checkout byte changes: published data must never bring
        # withheld records into a reader or producer checkout.
        _guard_withheld_records(root, tree)
    if (
        not baseline
        and data is not None
        and (
            _tree_identities(root, tree, [SNAPSHOT_PATH])
            != _tree_identities(root, data, [SNAPSHOT_PATH])
        )
    ):
        raise DataError(
            "incompatible oracle-data snapshot: merged binding differs from the published binding; checkout unchanged"
        )
    bound = [] if data is None or baseline else _verify_snapshot(root, tree)
    changed = _git(
        root,
        "diff",
        "--no-renames",
        "--name-only",
        "-z",
        source,
        tree,
        "--",
        *DATA_PATHS,
    ).stdout
    paths = [p.decode() for p in changed.split(b"\0") if p]
    previous = _read_state(root)
    # Include prior materializations that the remote has since reverted
    # to HEAD, otherwise such a revert would leave old data in the reader.
    previous_targets = _tree_identities(root, tree, list(previous))
    paths.extend(
        path
        for path in previous
        if path not in paths and previous[path] != previous_targets[path]
    )
    # Raw local-file guards apply to producers too, independently of snapshot
    # validity. Blob restoration bypasses Git's checkout transformations.
    guarded = bound
    if baseline:
        guarded = [
            path
            for path, identity in _tree_identities(root, tree, list(DATA_PATHS)).items()
            if identity["oid"] is not None
        ]
    targets = list(dict.fromkeys([*paths, *guarded]))
    if bound or baseline:
        if _git(
            root, "diff", "--cached", "--name-only", "-z", "--", *DATA_PATHS
        ).stdout:
            raise DataError(
                "staged data overlaps the bound snapshot; checkout unchanged"
            )
    if bound or baseline:
        untracked = _git(root, "ls-files", "--others", "-z", "--", *DATA_PATHS).stdout
        if any(path.decode() not in targets for path in untracked.split(b"\0") if path):
            raise DataError(
                "local data files are outside the prepared data tree; checkout unchanged"
            )
    desired = (
        _guard_worktree(root, source, tree, targets, previous, baseline=baseline)
        if targets
        else {}
    )
    if (
        baseline
        and _git(
            root,
            "status",
            "--porcelain",
            "--untracked-files=no",
            "--",
            ".",
            *(f":(exclude){path}" for path in DATA_PATHS),
        ).stdout
    ):
        raise DataError(
            "baseline requires a clean tracked checkout; save staged and unstaged edits "
            "and use a clean disposable checkout before materialize --baseline"
        )
    if not paths and not baseline:
        return []
    if baseline:
        # A data branch can contain newer main source. Restrict its merged
        # tree to the publication delta before making the detached baseline.
        # A private index leaves the caller's index untouched until checkout.
        scoped_tree = _scoped_tree(root, source, tree)
        commit = (
            source
            if data is None
            else _composite_commit(root, scoped_tree, source, data)
        )
        # Source paths are unchanged in the scoped tree. Move only HEAD/index;
        # Git checkout would run incoming filters before we could verify bytes.
        _git(root, "read-tree", commit)
        _git(root, "update-ref", "--no-deref", "HEAD", commit)
    _restore_blobs(root, {path: desired[path] for path in paths})
    if _worktree_identities(root, targets) != desired:
        raise DataError("materialized bytes differ from the prepared snapshot binding")
    previous.update(desired)
    _write_state(root, previous)
    return paths


def _in_scope(path: str, scope: tuple[str, ...]) -> bool:
    return any(path.startswith(p) if p.endswith("/") else path == p for p in scope)


def publish(
    root: Path | None = None, *, group: str, message: str, bootstrap: bool = False
) -> bool:
    """Commit prepared generated data and push only the fixed data ref.

    Call prepare before generation. A source or data update after generation
    fails closed; the caller can prepare and recompute rather than overwrite it.
    """
    root = _repository(root)
    scope = PUBLISH_GROUPS[group]
    head = _sha(root, "HEAD")
    branch = _git(root, "symbolic-ref", "--quiet", "HEAD", check=False)
    if branch.returncode == 0 and branch.stdout.decode().strip() != DATA_REF:
        raise DataError(
            "publish requires a detached baseline or the local oracle-data branch"
        )
    main = _fetch(root, MAIN_REF)
    data = _fetch(root, DATA_REF, optional=True)
    if not _ancestor(root, main, head) or (data and not _ancestor(root, data, head)):
        raise DataError(
            "source or data advanced; prepare and regenerate before publishing"
        )
    staged = _git(root, "diff", "--cached", "--name-only", "-z").stdout
    if any(not _in_scope(p.decode(), scope) for p in staged.split(b"\0") if p):
        raise DataError("staged files outside the publication group; nothing committed")
    tree = _publication_tree(root, scope)
    # The exact candidate, including in-place rewrites of committed reports
    # (apply_dispositions.py, the generators): nothing it would publish may
    # carry withheld records. Checked before the gates and the commit.
    _guard_withheld_records(root, tree)
    _verify_publication(root, tree)
    # Verification may take several minutes. Recheck remote ancestry before
    # changing the caller's index or making the publication commit.
    main = _fetch(root, MAIN_REF)
    data = _fetch(root, DATA_REF, optional=True)
    if not _ancestor(root, main, head) or (data and not _ancestor(root, data, head)):
        raise DataError(
            "source or data advanced; prepare and regenerate before publishing"
        )
    if _publication_tree(root, scope) != tree:
        raise DataError(
            "publication files changed during verification; nothing committed"
        )
    _bind_publication(root, tree)
    _git(root, "add", "-A", "--", *scope)
    result = _git(root, "diff", "--cached", "--quiet", check=False)
    if result.returncode == 0:
        if bootstrap and data is None:
            _git(root, "push", "origin", f"HEAD:{DATA_REF}")
            return True
        return False
    if result.returncode != 1:
        raise DataError("cannot inspect staged generated data")
    env = os.environ.copy()
    env.update(
        GIT_AUTHOR_NAME="github-actions[bot]",
        GIT_AUTHOR_EMAIL="41898282+github-actions[bot]@users.noreply.github.com",
        GIT_COMMITTER_NAME="github-actions[bot]",
        GIT_COMMITTER_EMAIL="41898282+github-actions[bot]@users.noreply.github.com",
    )
    _git(root, "commit", "-m", message, env=env)
    try:
        _git(root, "push", "origin", f"HEAD:{DATA_REF}")
    except DataError:
        # Keep the failed publication visible to unattended runs' staged-edit
        # guard. A clean unpublished commit could otherwise be reset away by
        # prepare. Soft reset preserves generated bytes and unrelated edits.
        _git(root, "reset", "--soft", head)
        raise
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prep = commands.add_parser(
        "prepare", help="reset disposable publisher to current source + data"
    )
    prep.add_argument(
        "--reconcile",
        action="store_true",
        help="retain reviewed main data on conflicts; regenerate all data before publishing",
    )
    commands.add_parser(
        "verify-baseline",
        help="prepare a disposable producer and check freshness without publishing",
    )
    commands.add_parser(
        "snapshot",
        help="record generated content identities after freshness gates (does not run gates)",
    )
    read = commands.add_parser(
        "materialize", help="read published data into this checkout"
    )
    read.add_argument(
        "--baseline",
        action="store_true",
        help="prepare an unverified producer baseline (requires a clean tracked checkout)",
    )
    write = commands.add_parser(
        "publish", help="commit prepared data to oracle-data only"
    )
    write.add_argument("--group", choices=PUBLISH_GROUPS, required=True)
    write.add_argument("--message", required=True)
    write.add_argument(
        "--bootstrap",
        action="store_true",
        help="create a missing data branch even without a data diff",
    )
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            print(f"prepared {prepare(reconcile=args.reconcile)}")
        elif args.command == "verify-baseline":
            verify_baseline()
            print("producer baseline freshness gates passed")
        elif args.command == "snapshot":
            write_snapshot()
            print("recorded generated content identities")
        elif args.command == "materialize":
            print(f"materialized {len(materialize(baseline=args.baseline))} data files")
        else:
            print(
                "published oracle-data"
                if publish(
                    group=args.group, message=args.message, bootstrap=args.bootstrap
                )
                else "no data changes"
            )
    except DataError as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
