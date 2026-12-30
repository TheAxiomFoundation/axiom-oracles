"""Provenance blocks for comparison reports (O2).

A checked-in comparison report should record exactly what produced it, so a
reader can answer "is this number stale, and against which rules/engine/data
did it run" without re-deriving anything. :func:`build_provenance` assembles
that block from the pieces the runner already has in hand; it is intentionally
tolerant — every field degrades to ``None``/absent rather than raising, because
a provenance stamp must never be the thing that fails a run.

The block shape (``axiom_oracles.provenance.v1``)::

    provenance:
      schema: axiom_oracles.provenance.v1
      generated_at: 2026-07-05T12:00:00Z
      generated_by: scripts/run_comparison.py::fiit-ecps
      run_kind: weekly | pr-triggered | manual
      rulespecs:                       # the rulespec repos the cases ran against
        - repo: TheAxiomFoundation/rulespec-us
          sha: 9c1f2ab…                 # 40-hex, or None when unresolved
          dirty: false                  # tracked files differ from `sha`?
          sha_toplevel: /path/to/repo    # checkout used to resolve the SHA
          worktree_toplevel: /path/to/repo # checkout used to attest its state
                                        # both "." once repository_relative_paths ran
          diff_sha256: 3f0a…            # only when dirty: identifies the change
      engine:                          # receipt for the executable that ran
        repository: TheAxiomFoundation/axiom-rules-engine
        commit: …                      # full source SHA, absent if unresolved
        binary_sha256: …               # SHA-256 of the executed bytes
        version: …                     # version bound by the build receipt
      oracle:                          # the oracle side it was compared to
        name: policyengine             # or euromod
        policyengine_package: policyengine==4.11.0
        policyengine_us: 1.729.0
        # …or, for EUROMOD:
        euromod_release: J2.0
        euromod_system: BE_2025
        euromod_dataset: BE_2024_c1_2015_03_e2
        # …and, when the NBER TAXSIM binary ran:
        policyengine_taxsim: 2.30.0    # the pinned package version
        taxsim_binaries:               # one entry per executable that ran
          - path: …/taxsimtest/taxsimtest-osx.exe
            sha256: …                  # 64-hex of the bytes executed
            bytes: …
            build: cd2026120313        # NBER stamp embedded in the bytes
            build_observed: null       # no printed build in this CSV header
            release_observed: taxsim_75_0_0  # only when the CSV names a release
            platform: darwin
            machine: arm64
            pinned: true               # sha256 is in taxsim_pins.json
            pinned_key: binaries/<sha256>
            law_years: {first: 1960, last: 2026}
            policyengine_taxsim: 2.30.0  # installed package version
            rows: 5000                 # input rows it was given
      dataset:                         # reuse the pinned-Microcosm identity (#80/#952)
        source: populace-hf
        repo_id: policyengine/populace-us
        filename: populace_us_2024.h5
        revision: populace-us-2024-…
        sha256: 16be6338…              # 12-hex prefix
        built_with: 1.729.0

Only ``schema`` and ``generated_at`` are guaranteed present. ``run_kind`` is a
free-form-but-validated enum (see :data:`RUN_KINDS`) resolved from the
``AXIOM_ORACLES_RUN_KIND`` environment variable, defaulting to ``manual`` so a
local run is never mislabeled as a scheduled one.

A ``sha`` names a commit, but a run reads the working tree, so a modified
checkout could report a commit whose rules it did not run.
Every rulespec entry whose ``sha`` resolved therefore also records ``dirty``
(:func:`worktree_state`): ``false`` when the tracked files match ``sha``,
``true`` plus a ``diff_sha256`` when they do not, and ``null`` when git could
not tell. Entries without a ``sha``, and reports stamped before this field
existed, carry no ``dirty`` key.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

# Shared certificate commit identity. Reject the digit-only forgery shape
# alongside non-string, abbreviated, and uppercase identities at admission.
GIT_SHA = re.compile(r"^(?=[0-9a-f]{40}$)(?=.*[a-f])[0-9a-f]{40}$")

PROVENANCE_SCHEMA_VERSION = "axiom_oracles.provenance.v1"

#: A checkout root written relative to the repository its entry names
#: (:func:`repository_relative_paths`).
REPOSITORY_ROOT = "."

#: Rulespec repos all live under this owner. A bare ``rulespec-*`` directory
#: basename (from a local rsync'd root with no git remote) is canonicalized to
#: ``<OWNER>/<basename>`` so a report's ``rulespecs[].repo`` slug matches the
#: affected-map's keys and ``select_affected_suites.py`` can diff SHAs.
RULESPEC_OWNER = "TheAxiomFoundation"

#: Local checkout directory basenames that differ from the upstream repo name.
_RULESPEC_DIR_ALIASES = {"rulespec-uk-official": "rulespec-uk"}

#: The 50 US states and DC, used to canonicalize US jurisdiction names.
US_STATE_CODES = frozenset(
    "ak al ar az ca co ct dc de fl ga hi ia id il in ks ky la ma md me mi mn mo "
    "ms mt nc nd ne nh nj nm nv ny oh ok or pa ri sc sd tn tx ut va vt wa wi wv "
    "wy".split()
)

#: Dependency aliases for jurisdiction rules read from country monorepos.
#: US state names map to ``rulespec-us`` regardless of whether a standalone
#: repository exists or existed; Kingston maps to ``rulespec-uk``. A frozen
#: standalone checkout's SHA cannot prove freshness against the country
#: repository the harness reads. These aliases describe dependency routing,
#: not archive dates or upstream inventory; actual checkout origins remain
#: unchanged in :func:`rulespec_provenance`.
ABSORBED_RULESPEC_REPOS: dict[str, str] = {
    **{f"rulespec-us-{code}": "rulespec-us" for code in sorted(US_STATE_CODES)},
    "rulespec-uk-kingston-upon-thames": "rulespec-uk",
}

#: Valid ``run_kind`` values. ``weekly`` = the full backstop matrix,
#: ``pr-triggered`` = a PR CI run, ``affected-rerun`` = the 6-hourly
#: stale-suite sweep, ``manual`` = a local/ad-hoc run (the default).
RUN_KINDS = ("weekly", "pr-triggered", "affected-rerun", "manual")

_RUN_KIND_ENV = "AXIOM_ORACLES_RUN_KIND"
_GENERATED_BY_ENV = "AXIOM_ORACLES_GENERATED_BY"


def resolve_run_kind(default: str = "manual") -> str:
    """Return the run kind from the environment, validated against RUN_KINDS."""
    value = (os.environ.get(_RUN_KIND_ENV) or "").strip().lower()
    if value in RUN_KINDS:
        return value
    return default


#: Inherited variables that point git at some other repository or index. Git
#: exports GIT_DIR and GIT_INDEX_FILE to hooks, so a run started from one would
#: otherwise describe the wrong checkout. Every git call here drops them.
_REPO_LOCATING_ENV = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_CEILING_DIRECTORIES",
    "GIT_NAMESPACE",
    "GIT_PREFIX",
)


def _git_env(**overrides: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _REPO_LOCATING_ENV}
    env.update(overrides)
    # Exact commit/tree/blob identities must always describe original objects.
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    return env


def _git_read_env(**overrides: str) -> dict[str, str]:
    """``_git_env`` for provenance reads, which must never fetch objects.

    In a partial (promisor) clone Git fetches a missing promised object on
    demand and stores it in the checkout's object store, even from a private
    git directory, because objects live in the common directory. A read must
    not change the repository it describes, so it sets two guards:

    - ``GIT_NO_LAZY_FETCH=1`` stops the fetch on Git 2.45 and later, and on
      older Git that carries the backport;
    - ``GIT_ALLOW_PROTOCOL=none`` allows no transport, so a fetch that a Git
      without that switch still starts cannot reach any remote. It replaces
      ``protocol.allow`` and every ``protocol.<name>.allow`` setting, and any
      inherited ``GIT_ALLOW_PROTOCOL``.

    A read that needs a missing object then fails, and the caller records
    the tree as unverifiable.
    """
    env = _git_env(**overrides)
    env["GIT_NO_LAZY_FETCH"] = "1"
    env["GIT_ALLOW_PROTOCOL"] = "none"
    return env


def _git_sha(repo: Path) -> str | None:
    """Best-effort 40-hex HEAD SHA of a git checkout; None if unavailable."""
    if repo is None:
        return None
    try:
        result = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
            env=_git_read_env(),
        )
    except (subprocess.CalledProcessError, FileNotFoundError, OSError):
        return None
    sha = result.stdout.strip()
    return sha or None


def _git_toplevel(repo: Path) -> str | None:
    """Resolved checkout root selected by Git, without inherited selectors."""
    try:
        result = _git_output(repo, "rev-parse", "--show-toplevel")
        return str(Path(os.fsdecode(result.strip())).resolve()) if result.strip() else None
    except Exception:  # path resolution and Git lookup are best-effort
        return None


#: First line of the manifest ``diff_sha256`` hashes (:func:`_change_manifest`).
_MANIFEST_HEADER = b"axiom_oracles.worktree_manifest.v1\n"


def _git_output(
    repo: Path,
    *args: str,
    env: dict[str, str] | None = None,
    stdin: bytes | None = None,
) -> bytes:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        input=stdin,
        capture_output=True,
        check=True,
        env=env if env is not None else _git_read_env(),
    ).stdout


def _private_index(toplevel: Path, workdir: Path) -> dict[str, str]:
    """Read indexes in a private git directory, including split-index files.

    Git can update a shared index's mtime even when merely listing its
    entries. ``GIT_INDEX_FILE`` alone leaves that file in the original git
    directory, so copy the per-worktree metadata too. Objects, refs and
    common config are still read from the original common directory.
    Index flags stay intact: raw content comparison ignores hidden flags
    and exempts only absent skip-worktree entries excluded by sparse rules.
    """
    gitdir = Path(
        os.fsdecode(_git_output(toplevel, "rev-parse", "--absolute-git-dir").strip())
    )
    common = os.fsdecode(
        _git_output(
            toplevel, "rev-parse", "--path-format=absolute", "--git-common-dir"
        ).strip()
    )
    # Pin HEAD in the private directory rather than depending on its copied
    # symbolic reference resolving through the original checkout's refs.
    (workdir / "HEAD").write_bytes(_git_output(toplevel, "rev-parse", "HEAD"))
    for relative in ("index", "config.worktree", "info/sparse-checkout"):
        source = gitdir / relative
        if source.exists():
            destination = workdir / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
    for source in gitdir.glob("sharedindex.*"):
        shutil.copy2(source, workdir / source.name)
    if not (workdir / "index").exists():
        raise OSError("checkout index unavailable")
    return _git_read_env(
        GIT_DIR=str(workdir),
        GIT_COMMON_DIR=common,
        GIT_WORK_TREE=str(toplevel),
        GIT_INDEX_FILE=str(workdir / "index"),
    )


def _worktree_entry(
    toplevel: Path, path: bytes, object_format: str
) -> tuple[bytes, bytes]:
    """Git blob identity and raw SHA-256 manifest entry for a tracked path."""
    target = toplevel / os.fsdecode(path)
    try:
        info = os.lstat(target)
    except FileNotFoundError:
        return b"-", b"-"
    if stat.S_ISLNK(info.st_mode):
        content = os.fsencode(os.readlink(target))
        mode = b"120000"
    elif stat.S_ISDIR(info.st_mode):
        return b"040000 -", b"040000 -"
    elif stat.S_ISREG(info.st_mode):
        content = target.read_bytes()
        mode = b"100755" if info.st_mode & 0o111 else b"100644"
    else:
        raise OSError("tracked path is not a regular file, symlink or directory")
    blob = b"blob " + str(len(content)).encode() + b"\0" + content
    oid = hashlib.new(object_format, blob).hexdigest().encode()
    return (
        mode + b" " + oid,
        mode + b" sha256:" + hashlib.sha256(content).hexdigest().encode(),
    )


def _change_manifest(
    paths: set[bytes],
    head: dict[bytes, bytes],
    index: dict[bytes, list[bytes]],
    worktree: dict[bytes, bytes],
) -> bytes:
    """Canonical tracked changes: path, HEAD, index and raw working content.

    Each sorted path contributes a NUL-separated line. HEAD entries contain
    mode/object id; index entries add stage and are joined by semicolons;
    working entries contain mode/raw SHA-256. An initialized submodule's
    working entry contains its HEAD and, when dirty, recursive manifest
    digest. ``-`` marks an absent side. No filters or diff drivers run.
    """
    lines = [
        b"\0".join(
            (
                path,
                head.get(path, b"-"),
                b";".join(sorted(index.get(path, []))) or b"-",
                worktree[path],
            )
        )
        for path in sorted(paths)
    ]
    return _MANIFEST_HEADER + b"".join(line + b"\n" for line in lines)


def _measure_worktree(
    toplevel: Path, ancestors: frozenset[Path], reference: str = "HEAD"
) -> dict[str, Any]:
    """Measure one initialized checkout; child failures propagate to the caller."""
    resolved = toplevel.resolve()
    if resolved in ancestors:
        raise OSError("recursive submodule checkout")
    ancestors = ancestors | {resolved}
    # Resolve once, before reading the index. A later checkout or commit cannot
    # silently change the content against which this attestation is measured.
    tree = os.fsdecode(
        _git_output(toplevel, "rev-parse", "--verify", f"{reference}^{{tree}}").strip()
    )
    object_format = (
        _git_output(toplevel, "rev-parse", "--show-object-format").strip().decode()
    )
    with tempfile.TemporaryDirectory(prefix="axiom-provenance-") as directory:
        env = _private_index(toplevel, Path(directory))
        head: dict[bytes, bytes] = {}
        for record in _git_output(
            toplevel, "ls-tree", "-r", "-z", "--full-tree", tree, env=env
        ).split(b"\0"):
            meta, _, path = record.partition(b"\t")
            if path:
                mode, _type, oid = meta.split(b" ")
                head[path] = mode + b" " + oid
        index: dict[bytes, list[bytes]] = {}
        omitted: set[bytes] = set()
        try:
            sparse = (
                _git_output(
                    toplevel, "config", "--bool", "core.sparseCheckout", env=env
                ).strip()
                == b"true"
            )
        except subprocess.CalledProcessError:  # unset
            sparse = False
        for record in _git_output(
            toplevel, "ls-files", "-s", "-v", "-z", env=env
        ).split(b"\0"):
            tag, entry = record[:1], record[2:]
            meta, _, path = entry.partition(b"\t")
            if path:
                index.setdefault(path, []).append(meta)
                if (
                    sparse
                    and tag in (b"S", b"s")
                    and not os.path.lexists(toplevel / os.fsdecode(path))
                ):
                    omitted.add(path)
        if omitted:
            # A manually set skip-worktree bit can hide an included deletion.
            # Let Git evaluate the effective rules; failure makes the tree
            # unverifiable rather than granting an unproven exemption.
            included = _git_output(
                toplevel,
                "sparse-checkout",
                "check-rules",
                "-z",
                env=env,
                stdin=b"\0".join(sorted(omitted)) + b"\0",
            )
            omitted.difference_update(included.split(b"\0"))
        changed: set[bytes] = set()
        worktree: dict[bytes, bytes] = {}
        for path in head.keys() | index.keys():
            expected = head.get(path, b"-")
            entries = index.get(path, [])
            if entries != ([expected + b" 0"] if path in head else []):
                changed.add(path)
            if path in omitted:
                worktree[path] = b"-"
                continue
            target = toplevel / os.fsdecode(path)
            gitlink = expected.startswith(b"160000 ") or any(
                e.startswith(b"160000 ") for e in entries
            )
            if gitlink and (
                not os.path.lexists(target)
                or target.is_dir()
                and not target.is_symlink()
            ):
                if not os.path.lexists(target / ".git"):
                    # An empty deinitialized submodule retains its index pin.
                    # An absent non-sparse directory is a tracked deletion.
                    if target.exists() and any(target.iterdir()):
                        raise OSError("populated submodule has no git metadata")
                    worktree[path] = b"040000 -" if target.exists() else b"-"
                    if not target.exists():
                        changed.add(path)
                    continue
                child_root = Path(
                    os.fsdecode(
                        _git_output(target, "rev-parse", "--show-toplevel").strip()
                    )
                )
                if child_root.resolve() != target.resolve():
                    raise OSError("submodule resolves to another checkout")
                child_sha = _git_output(target, "rev-parse", "HEAD").strip()
                child = _measure_worktree(target, ancestors, os.fsdecode(child_sha))
                entry = b"160000 " + child_sha
                if child["dirty"]:
                    entry += b" sha256:" + child["diff_sha256"].encode()
                worktree[path] = entry
                if entry != expected:
                    changed.add(path)
            else:
                actual, worktree[path] = _worktree_entry(toplevel, path, object_format)
                if actual != expected:
                    changed.add(path)
        if not changed:
            return {"dirty": False}
        manifest = _change_manifest(changed, head, index, worktree)
    return {"dirty": True, "diff_sha256": hashlib.sha256(manifest).hexdigest()}


def worktree_state(
    repo: Path | str | None, *, reference: str = "HEAD"
) -> dict[str, Any]:
    """Whether tracked index and raw files match the given commit or tree.

    Returns ``{"dirty": False}`` when they match, ``{"dirty": True,
    "diff_sha256": <64-hex>}`` when they do not, and ``{"dirty": None}`` when
    inspection fails. The whole enclosing repository counts, wherever in
    it ``repo`` points, because the recorded SHA names the whole commit.

    Compare raw Git blob identities directly, without clean filters,
    line-ending normalization, stat caches or hidden index flags. Thus even
    normalized/smudged checkout bytes that differ from the commit count as
    dirty. Only absent skip-worktree files excluded by the effective sparse
    patterns are exempt; failed pattern inspection makes the tree unverifiable.
    Initialized submodules are measured recursively, including their index
    and tracked bytes; an unverifiable child makes its parent unverifiable.
    Untracked files do not count, so build output never marks a tree dirty;
    an untracked module a run compiles goes unseen.

    ``diff_sha256`` hashes :func:`_change_manifest`, including each dirty
    child's recursive digest. The same tracked change on the same commit
    hashes the same whatever the checkout path or local Git config. Reads
    use private index/shared-index copies and never write the checkout.
    They never fetch either (:func:`_git_read_env`): in a partial clone a
    tree whose objects are missing locally is unverifiable (``None``), and
    the object store is left as it was.
    Never raises: provenance must annotate a run, never fail one.
    """
    if repo is None:
        return {"dirty": None}
    try:
        toplevel = Path(
            os.fsdecode(
                _git_output(
                    Path(os.path.expandvars(os.path.expanduser(str(repo)))),
                    "rev-parse",
                    "--show-toplevel",
                ).strip()
            )
        )
        return _measure_worktree(toplevel, frozenset(), reference)
    except Exception:  # provenance must annotate, never fail a run
        return {"dirty": None}


def unclean_rulespecs(
    rulespecs: list[dict[str, Any]] | None, *, require_recorded: bool = False
) -> list[dict[str, Any]]:
    """Rulespec entries whose ``sha`` is not shown to be what ran.

    An entry with a ``sha`` is unclean when it records ``dirty: true``, or
    ``dirty: null`` (git could not tell), or its recorded SHA and attestation
    roots disagree or are incomplete. With ``require_recorded`` an entry
    that has a ``sha`` but no ``dirty`` key at all is unclean as well: use it
    for a block this code just built, where every resolved ``sha`` comes with
    a ``dirty`` value, so a missing one means a path skipped the check. Leave
    it off for committed reports, where a missing key only means the report
    predates the field. Entries without a ``sha`` claim no commit and are
    never unclean here; the affected-rerun selector already treats them as
    unproven.
    """
    unclean = []
    for entry in rulespecs or []:
        if not isinstance(entry, dict) or not entry.get("sha"):
            continue
        if _repository_mismatch(entry):
            unclean.append(entry)
        elif "dirty" in entry:
            if entry["dirty"] is not False:
                unclean.append(entry)
        elif require_recorded:
            unclean.append(entry)
    return unclean


def _repository_mismatch(entry: dict[str, Any]) -> bool:
    """New repository attestations must name the same checkout root.

    A run records absolute roots. A published entry may instead hold ``"."``
    for both, which :func:`repository_relative_paths` writes only for roots
    that matched. No other relative path identifies a root.
    """
    if "sha_toplevel" not in entry and "worktree_toplevel" not in entry:
        return False  # reports written before repository identities were recorded
    sha_root = entry.get("sha_toplevel")
    tree_root = entry.get("worktree_toplevel")
    return not (
        isinstance(sha_root, str)
        and isinstance(tree_root, str)
        and (sha_root == REPOSITORY_ROOT or Path(sha_root).is_absolute())
        and sha_root == tree_root
    )


def portable_path(path: str | Path | None) -> str | None:
    """Keep checkout or dataset cache names without dereferencing snapshot links."""
    if path is None:
        return None
    file = Path(os.path.abspath(path))
    root = Path(__file__).resolve().parents[1]
    if file.is_relative_to(root):
        return file.relative_to(root).as_posix()
    for index, part in enumerate(file.parts[:-1]):
        if part.startswith("datasets--"):
            return Path(*file.parts[index:]).as_posix()
    return file.name


def repository_relative_paths(
    block: dict[str, Any], *, engine_root: Path | str | None = None
) -> dict[str, Any]:
    """A copy of a provenance block without the folder layout of its computer.

    Every checkout path becomes relative to the repository its entry names: a
    rulespec checkout's two roots become ``"."`` and the engine's executable
    a path under ``engine_root``. The run's own checks read the absolute
    paths, so call this after them. Roots that do not match stay as recorded,
    so the entry still reads as a mismatch. An executable outside
    ``engine_root`` raises ``ValueError``. Without an ``engine_root`` the
    executable keeps only its file name; its SHA-256 is what identifies it.
    """
    block = dict(block)
    if block.get("rulespecs"):
        block["rulespecs"] = [
            {**entry, "sha_toplevel": REPOSITORY_ROOT, "worktree_toplevel": REPOSITORY_ROOT}
            if entry.get("sha_toplevel") and not _repository_mismatch(entry)
            else entry
            for entry in block["rulespecs"]
        ]
    if block.get("engine"):
        root = None if engine_root is None else Path(engine_root).resolve()

        def relative(value: str) -> str:
            path = Path(value)
            return path.name if root is None else path.relative_to(root).as_posix()

        block["engine"] = {
            key: relative(value)
            if key in ("binary", "binary_path") and value
            else value
            for key, value in block["engine"].items()
        }
    return block


def portable_report(report: dict[str, Any]) -> dict[str, Any]:
    """Copy only the branches being published, leaving live receipts and large case lists alone."""
    result = dict(report)
    if result.get("provenance"):
        result["provenance"] = repository_relative_paths(result["provenance"])

    for section, key in (("engine_identity", "axiom"), ("runtime_provenance", "axiom_engine")):
        engine = (result.get(section) or {}).get(key)
        if engine:
            receipt = repository_relative_paths({"engine": engine})["engine"]
            result[section] = {**result[section], key: receipt}

    for section, key, binaries in (
        ("provenance", "oracle", "taxsim_binaries"),
        ("engine_identity", "taxsim", "binaries"),
    ):
        identity = (result.get(section) or {}).get(key)
        if identity and identity.get(binaries):
            entries = [
                {**entry, "path": Path(entry["path"]).name} if entry.get("path") else entry
                for entry in identity[binaries]
            ]
            result[section] = {**result[section], key: {**identity, binaries: entries}}
    return result


def worktree_attestation(
    repo: Path | str, *, reference: str = "HEAD"
) -> dict[str, Any]:
    """Record the measured root; refuse a root borrowing its parent's identity.

    Unlike the general-purpose ``worktree_state`` subdirectory API, a rulespec
    checkout must be rooted exactly at the requested path. All measurements
    use Git's resolved root and the same sanitized environment as SHA lookup.
    """
    state: dict[str, Any] = {"worktree_toplevel": None, "dirty": None}
    try:
        root = Path(os.path.expandvars(os.path.expanduser(str(repo)))).resolve()
        toplevel = _git_toplevel(root)
        state["worktree_toplevel"] = toplevel
        if toplevel == str(root):
            state.update(_measure_worktree(Path(toplevel), frozenset(), reference))
    except Exception:  # same best-effort contract as worktree_state
        pass
    return state


def describe_rulespec_tree(entry: dict[str, Any]) -> str:
    """``owner/repo@sha12 (state)`` for messages about unclean entries."""
    sha = str(entry.get("sha") or "")[:12] or "unknown"
    if _repository_mismatch(entry):
        state = "SHA and working tree repository mismatch"
    elif entry.get("dirty") is True:
        digest = str(entry.get("diff_sha256") or "")[:12] or "unknown"
        state = f"dirty, diff sha256 {digest}"
    elif "dirty" in entry:
        state = "working tree unverifiable"
    else:
        state = "working tree not recorded"
    return f"{entry.get('repo')}@{sha} ({state})"


def _remote_url(repo: Path) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(repo), "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            check=True,
            env=_git_env(),
        )
    except (subprocess.CalledProcessError, FileNotFoundError, OSError):
        return None
    return result.stdout.strip() or None


#: Schemes a GitHub origin may use, with each one's own port. An explicit
#: port is part of the host, so ``github.com:8443`` is another service.
_GITHUB_SCHEME_PORTS = {"https": 443, "ssh": 22}

#: scp-like ``[user@]host:path``, as git reads it: no ``/`` before the colon,
#: and a path that does not start with ``/``.
_SCP_REMOTE = re.compile(r"(?:[^@/:]+@)?([^/:]+):(?!/)(.+)", re.DOTALL)

RemoteKind = Literal["absent", "github", "other"]


def parse_github_remote(url: str | None) -> tuple[RemoteKind, str | None]:
    """Read a git origin URL into its kind and, for GitHub, its ``owner/repo``.

    Returns ``("absent", None)`` when no origin is configured (``None`` or
    blank), ``("github", slug)`` for a github.com repository and
    ``("other", None)`` for any other configured origin. A github.com
    repository is one of:

    * ``https://`` or ``ssh://`` with host ``github.com`` in any ASCII letter
      case, after any userinfo, and no port or the scheme's own port. The
      query and fragment are not part of the path;
    * scp-like ``[user@]github.com:owner/repo``.

    The path must hold exactly two segments, ``owner/repo``. Before counting
    them, the parser strips leading and trailing ``/``, then one ``.git``
    suffix, and drops empty segments, so ``//owner//repo.git///`` reads as
    ``owner/repo``. The host is read from where the URL puts it, so
    ``github.com`` elsewhere in the URL (a foreign host's path or userinfo)
    is not a GitHub origin.
    """
    if url is None or not url.strip():
        return "absent", None
    url = url.strip()
    if "://" in url:
        try:
            parts = urlsplit(url)
            host = parts.hostname or ""
            port = parts.port
        except ValueError:
            return "other", None
        default_port = _GITHUB_SCHEME_PORTS.get(parts.scheme.lower())
        if default_port is None or port not in (None, default_port):
            return "other", None
        path = parts.path
    else:
        match = _SCP_REMOTE.fullmatch(url)
        if match is None:
            return "other", None
        host, path = match.group(1), match.group(2)
    # ASCII-only, so no Unicode case folding stretches the match to another host.
    if not host.isascii() or host.lower() != "github.com":
        return "other", None
    path = path.strip("/")
    path = path.removesuffix(".git")
    segments = [part for part in path.split("/") if part]
    if len(segments) != 2:
        return "other", None
    return "github", "/".join(segments)


def repo_slug_from_remote(url: str | None) -> str | None:
    """Reduce a git remote URL to its ``owner/repo`` slug.

    Returns the slug only for a github.com repository as
    :func:`parse_github_remote` reads it, and None for anything else.
    """
    return parse_github_remote(url)[1]


def rulespec_provenance(paths: list[Path | str] | None) -> list[dict[str, Any]]:
    """Resolve ``{repo, sha, dirty}`` provenance for each rulespec checkout path.

    ``paths`` are local checkout directories (as the runner resolves them from
    ``rulespec_root`` / ``rulespec_roots``). The ``repo`` slug comes from a
    GitHub origin remote, as :func:`parse_github_remote` reads it. A checkout
    with no origin, and a path that doesn't exist, fall back to the
    canonicalized directory basename. A configured origin that names no
    GitHub repository leaves ``repo`` as None, since this run can't vouch
    for the directory name. Remote slugs are recorded as-is: an archived
    ``rulespec-us-<st>`` checkout retains its own name, so provenance
    completion cannot use it to prove freshness against ``rulespec-us``.
    An entry whose ``sha`` resolved carries the
    checkout's :func:`worktree_attestation` and both resolved repository roots.
    A path resolving to an enclosing checkout is unverifiable. Deduplicated
    on the whole entry, order-stable, so two checkouts of one commit in
    different states both stay.
    """
    entries: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for raw in paths or []:
        path = Path(os.path.expandvars(os.path.expanduser(str(raw))))
        if not path.exists():
            # Record the intended repo even when the checkout is absent, keyed
            # by basename — the affected-rerun map still needs a name to diff.
            repo = canonical_rulespec_slug(path.name) if path.name else None
            sha = None
        else:
            kind, remote_slug = parse_github_remote(_remote_url(path))
            # The directory name stands in only for an absent origin. A
            # configured origin that is not a GitHub repository names no
            # repository this run can vouch for.
            repo = remote_slug if kind != "absent" else canonical_rulespec_slug(path.name)
            sha = _git_sha(path)
        entry: dict[str, Any] = {"repo": repo, "sha": sha}
        if sha:
            entry.update(
                sha_toplevel=_git_toplevel(path),
                **worktree_attestation(path, reference=sha),
            )
            if _repository_mismatch(entry):
                entry["dirty"] = None
                entry.pop("diff_sha256", None)
        key = tuple(entry.get(k) for k in (
            "repo", "sha", "dirty", "diff_sha256", "sha_toplevel", "worktree_toplevel"
        ))
        if key in seen:
            continue
        seen.add(key)
        entries.append(entry)
    return entries


def remote_matches_slug(url: str | None, slug: str) -> bool:
    """Reject a configured origin that is not the GitHub repository ``slug``.

    GitHub identities are case-insensitive. Compare the raw origin identity:
    absorption aliases identify dependencies, not the checkout actually read.
    Without an origin, callers must rely on layout conventions, so an absent
    origin matches. A configured origin that is not a GitHub repository (a
    foreign host, an unsupported scheme or port, a local path) does not.
    :mod:`axiom_oracles.rulespec_roots` uses this same comparison for engine
    roots, and additionally requires an origin to be configured.
    """
    kind, remote_slug = parse_github_remote(url)
    if kind == "absent":
        return True
    return remote_slug is not None and remote_slug.casefold() == slug.casefold()


def checkout_remote_matches_slug(path: Path, slug: str) -> bool:
    """Reject a checkout whose configured origin is not GitHub repository ``slug``.

    See :func:`remote_matches_slug`; this reads the checkout's origin first.
    """
    return remote_matches_slug(_remote_url(path), slug)


def resolve_rulespec_checkout(slug: str) -> Path | None:
    """Locate a local checkout for a rulespec repo slug via layout conventions.

    The comparison harnesses resolve rulespec repos from a small set of
    supervised-layout locations (`~/TheAxiomFoundation/<name>`, a `~/<name>`
    symlink, the `~/.axiom-oracles/roots/<name>` synced-roots dir, and the
    `rulespec-uk-official` alias). This walks the same conventions so a
    report's provenance can record the SHA of the checkout the run actually
    resolved. Git-bearing candidates win over bare directories (an rsync'd
    root without `.git` has no SHA to record); returns None when nothing
    matches. Absorbed repo names (:data:`ABSORBED_RULESPEC_REPOS`) resolve
    through the country name. Candidates with a contradictory GitHub origin
    are rejected even if renamed to that country name, and so are candidates
    whose origin is configured but is no GitHub repository; candidates without
    an origin still rely on the supervised layout conventions.
    """
    slug = canonical_rulespec_slug(slug)
    name = slug.split("/", 1)[-1]
    candidate_names = [name] + [
        alias for alias, target in _RULESPEC_DIR_ALIASES.items() if target == name
    ]
    home = Path.home()
    candidates = []
    # AXIOM_RULESPEC_US_ROOT pins the rulespec-us checkout a comparison runs
    # against (see scripts/run_comparison.py); the recorded SHA must come
    # from the same checkout the run actually resolved, not whatever branch
    # the developer's convention-path checkout happens to be on.
    override = os.environ.get("AXIOM_RULESPEC_US_ROOT")
    if override and name == "rulespec-us":
        pinned = Path(override)
        # An invalid pin still names the checkout the harness read. Falling
        # back would attach an unrelated convention checkout's SHA to it.
        if pinned.exists() and not checkout_remote_matches_slug(pinned, slug):
            return None
        candidates.append(pinned)
    for candidate_name in candidate_names:
        candidates.extend(
            [
                home / "TheAxiomFoundation" / candidate_name,
                home / candidate_name,
                home / ".axiom-oracles" / "roots" / candidate_name,
            ]
        )
    existing = []
    for path in candidates:
        if not path.exists() or not checkout_remote_matches_slug(path, slug):
            continue
        existing.append(path)
        # Once a Git checkout wins, unused convention roots must not affect
        # the pin or trigger reads from another repository.
        if _git_sha(path):
            return path
    return existing[0] if existing else None


def canonical_rulespec_slug(name: str) -> str:
    """Canonicalize a rulespec repo name to its ``<OWNER>/<repo>`` slug.

    The single source of truth for rulespec slug canonicalization, shared by
    the report stamper (this module) and the affected-map generator
    (``scripts/generate_affected_map.py``) so a report's ``rulespecs[].repo``
    and the affected-map's keys are always the *same string* — otherwise the
    rerun selector would silently fail to match a suite to its repo. Accepts a
    bare dir basename (``rulespec-us``), an rsync alias (``rulespec-uk-official``
    → ``rulespec-uk``), an absorbed repo (``rulespec-us-co`` → ``rulespec-us``,
    see :data:`ABSORBED_RULESPEC_REPOS`), or an ``owner/repo`` slug (passthrough,
    except that an absorbed repo under :data:`RULESPEC_OWNER` folds the same
    way, matching the GitHub owner and repository case-insensitively).
    Non-rulespec names pass through unchanged (they are never
    affected-map keys).

    A checkout's git remote is stamped as-is (:func:`rulespec_provenance` never
    folds it), so a run that really read an archived clone still says so.
    """
    owner_prefix = f"{RULESPEC_OWNER}/"
    owner, separator, repo = name.partition("/")
    if separator and owner.casefold() == RULESPEC_OWNER.casefold():
        absorbed = ABSORBED_RULESPEC_REPOS.get(repo.casefold())
        return f"{owner_prefix}{absorbed}" if absorbed else name
    resolved = _RULESPEC_DIR_ALIASES.get(name, name)
    resolved = ABSORBED_RULESPEC_REPOS.get(resolved, resolved)
    if "/" in resolved or not resolved.startswith("rulespec-"):
        return resolved
    return f"{RULESPEC_OWNER}/{resolved}"


def is_real_run_report(report: Any) -> bool:
    """Whether a parsed report came from a real run rather than a re-emission.

    A skip-capable runner that cannot execute re-emits the committed report and
    marks it ``provenance.reemitted_report``. Its numbers are the committed
    ones, so it must never replace a real run's report, whose provenance
    records what the numbers ran against. Unstamped legacy reports count as
    real: nothing marks them re-emitted. Anything that is not a JSON object is
    not a report.
    """
    if not isinstance(report, dict):
        return False
    provenance = report.get("provenance")
    if not isinstance(provenance, dict):
        return True
    return not provenance.get("reemitted_report")


def build_provenance(
    *,
    generated_by: str,
    run_kind: str | None = None,
    rulespecs: list[dict[str, Any]] | None = None,
    engine: dict[str, Any] | None = None,
    oracle: dict[str, Any] | None = None,
    dataset: dict[str, Any] | None = None,
    generated_at: str | None = None,
) -> dict[str, Any]:
    """Assemble a provenance block. Empty sub-blocks are omitted, not null."""
    # The caller's per-suite `generated_by` (e.g. run_comparison.py::<suite>)
    # wins — it carries the suite suffix that makes the field identifying. The
    # env var is only a fallback for callers that pass nothing meaningful, so a
    # one-time `export` can't silently flatten every suite to one label.
    block: dict[str, Any] = {
        "schema": PROVENANCE_SCHEMA_VERSION,
        "generated_at": generated_at
        or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "generated_by": generated_by or os.environ.get(_GENERATED_BY_ENV) or "unknown",
        "run_kind": run_kind or resolve_run_kind(),
    }
    if rulespecs:
        block["rulespecs"] = rulespecs
    if engine:
        # A receipt explicitly records unresolved fields. Preserve the whole
        # observation, including an unknown source commit or version.
        block["engine"] = dict(engine)
    if oracle:
        block["oracle"] = {k: v for k, v in oracle.items() if v is not None}
    if dataset:
        block["dataset"] = {k: v for k, v in dataset.items() if v is not None}
    return block


def engine_provenance(
    axiom_rules_repo: Path | str | None = None,
    *,
    binary_path: Path | str | None = None,
) -> dict[str, Any]:
    """Read an executable receipt; a checkout alone proves no build identity.

    The positional checkout argument remains accepted for older callers. It
    cannot establish which source produced an existing binary, or its version.
    """
    from .engine_identity import engine_receipt

    return engine_receipt(binary_path) if binary_path is not None else {
        "repository": "TheAxiomFoundation/axiom-rules-engine",
        "commit": None,
        "binary_sha256": None,
        "version": None,
        "source_status": "unresolved",
        "axiom_rules_engine_sha": None,
        "axiom_rules_engine_version": None,
    }


def _crate_version(repo: Path) -> str | None:
    """Parse ``version = "…"`` from the engine crate's Cargo.toml (top table)."""
    for candidate in (repo / "Cargo.toml",):
        if not candidate.exists():
            continue
        in_package = False
        try:
            for line in candidate.read_text().splitlines():
                stripped = line.strip()
                if stripped.startswith("["):
                    in_package = stripped == "[package]"
                    continue
                if in_package and stripped.startswith("version"):
                    _, _, rhs = stripped.partition("=")
                    return rhs.strip().strip('"').strip("'") or None
        except OSError:
            return None
    return None


def dataset_provenance_from_identity(identity: dict[str, Any] | None) -> dict[str, Any] | None:
    """Normalize the encode/Microcosm ``dataset_identity`` block into provenance.

    Reuses the pinned-Microcosm identity fields threaded from axiom-encode#952 /
    microcosm#80 (``source``/``repo_id``/``filename``/``revision``/``sha256``/
    ``built_with``). Returns None when identity is absent so the caller can omit
    the sub-block entirely.
    """
    if not identity:
        return None
    keep = ("source", "repo_id", "filename", "revision", "sha256", "built_with", "country")
    out = {k: identity[k] for k in keep if identity.get(k) is not None}
    return out or None
