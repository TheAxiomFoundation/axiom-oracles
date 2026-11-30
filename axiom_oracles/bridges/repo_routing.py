"""Helpers for naming RuleSpec checkouts and their jurisdiction directories.

RuleSpec content lives in one checkout per country,
``rulespec-<country>/<prefix>/...``: one repository per country holding a
directory per jurisdiction (``rulespec-us/us/`` for federal content,
``rulespec-us/us-ca/``, ``rulespec-uk/uk-kingston-upon-thames/``, ...). The
country is the jurisdiction prefix up to the first ``-``.

Which checkouts the rules engine may read is decided by
:mod:`axiom_oracles.rulespec_roots`. The helpers here only name checkouts,
enumerate jurisdiction directories, and name the subtrees a walk of each
directory must skip, for coverage reports and output ids. Coverage still
names a per-jurisdiction ``rulespec-<prefix>`` checkout it finds in a
workspace, but no runtime path compiles from one. The legacy
discovery helpers (workspace candidate lists, content-root resolution,
legacy-to-monorepo path rewriting) were removed with the canonical RuleSpec
hard cut; nothing called them.
"""

from __future__ import annotations

import os
import re
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

#: Directory names the RuleSpec module probe never enters: Git metadata, CI
#: configuration, virtual environments, caches, the ``_axiom`` sibling-checkout
#: directory, and build or dependency output. The probe also skips every other
#: directory whose name starts with ``.``.
_PROBE_PRUNED_DIR_NAMES = frozenset(
    {
        ".git",
        ".github",
        ".venv",
        "__pycache__",
        "_axiom",
        "build",
        "dist",
        "node_modules",
        "target",
        "venv",
    }
)

#: How many leading bytes of a YAML file the module probe reads.
_PROBE_READ_BYTES = 256 * 1024

_TOP_LEVEL_RULESPEC_FORMAT = re.compile(
    rb"^format[ \t]*:[ \t]*([\"']?)rulespec/v1\1[ \t]*(?:#[^\r\n]*)?\r?$",
    re.MULTILINE,
)
_TOP_LEVEL_RULES_KEY = re.compile(rb"^rules[ \t]*:", re.MULTILINE)

_ROOT_IS_WRAPPER = "wrapper"
_CHILD_IS_PART = "part"


class JurisdictionContentScan(NamedTuple):
    """One jurisdiction content root and the subtrees a walk of it skips.

    ``prefix`` and ``content_dir`` are what
    :func:`iter_jurisdiction_content_dirs` returns. ``skip_dirs`` are
    directories inside ``content_dir``, each built as
    ``content_dir / <relative path>``, whose files the walk must not read:
    the directories :func:`jurisdiction_subdir_names` finds in
    ``content_dir`` (in a partially migrated checkout, the jurisdiction
    directories routed as content roots of their own), a same-named
    directory that belongs to the checkout, such as a build crate, and every
    other candidate checkout or content root that lies inside
    ``content_dir``.
    """

    prefix: str
    content_dir: Path
    skip_dirs: tuple[Path, ...]


def jurisdiction_country(prefix: str) -> str:
    """Return the country portion of a jurisdiction repo prefix (us-ca -> us)."""
    return prefix.split("-", 1)[0]


def monorepo_checkout_name(prefix: str) -> str:
    """Return the country monorepo repository name for a jurisdiction prefix."""
    return f"rulespec-{jurisdiction_country(prefix)}"


def legacy_checkout_name(prefix: str) -> str:
    """Return the legacy per-jurisdiction repository name for a prefix."""
    return f"rulespec-{prefix}"


def canonical_rulespec_repo_name(path: Path) -> str | None:
    """Return the canonical `rulespec-*` repo name for a checkout when known.

    Temp checkouts resolve through their Git origin (``rulespec-us-clean.abcd``
    with origin ``rulespec-us`` -> ``rulespec-us``). Paths under a first-level
    jurisdiction directory of a country monorepo resolve to that
    jurisdiction's canonical legacy repo name:
    ``<rulespec-us>/us-ca/...`` -> ``rulespec-us-ca``.
    """
    current = Path(path).resolve()
    if current.is_file():
        current = current.parent

    root: Path | None = None
    for candidate in (current, *current.parents):
        if candidate.name.startswith("rulespec-"):
            root = candidate
            break

    base = root if root is not None else current
    origin_name = _git_origin_repo_name(str(base))
    if origin_name and origin_name.startswith("rulespec-"):
        checkout_name = origin_name
    elif base.name.startswith("rulespec-"):
        checkout_name = base.name
    else:
        return None

    if root is not None:
        suffix = checkout_name.removeprefix("rulespec-")
        subdir = _jurisdiction_subdir_under(root, current, suffix=suffix)
        if subdir is not None:
            return f"rulespec-{subdir}"
        if current != root and jurisdiction_subdir_names(root):
            return None
    return checkout_name


def jurisdiction_subdir_names(checkout: Path) -> set[str]:
    """Return the first-level jurisdiction directory names of a checkout.

    Empty for legacy checkouts; for a country monorepo this is the set of
    per-jurisdiction directories (``{"us", "us-ca", ...}``).
    """
    checkout = Path(checkout)
    suffix = _checkout_suffix(checkout)
    if suffix is None or not checkout.is_dir():
        return set()
    return {
        child.name
        for child in checkout.iterdir()
        if child.is_dir() and _is_jurisdiction_dir_name(child.name, suffix)
    }


def iter_jurisdiction_content_dirs(workspace_root: Path) -> list[tuple[str, Path]]:
    """Enumerate ``(prefix, content_root)`` for checkouts under a workspace.

    Legacy checkouts contribute themselves under their name suffix; country
    monorepo checkouts contribute each first-level jurisdiction directory.
    A monorepo whose country content still sits at the repository root (a
    partially migrated checkout) contributes the root under the country
    prefix as well. A caller that walks a content root should use
    :func:`iter_jurisdiction_content_scans`, which also names the subtrees
    each walk must skip.
    """
    return [
        (scan.prefix, scan.content_dir)
        for scan in iter_jurisdiction_content_scans(workspace_root)
    ]


def iter_jurisdiction_content_scans(
    workspace_root: Path,
) -> list[JurisdictionContentScan]:
    """Enumerate content roots under a workspace and the subtrees to skip.

    The candidate checkouts are the workspace root, when
    :func:`_route_workspace_root` finds that it is a checkout, and each
    ``rulespec-*`` directory directly inside it, except a same-named
    directory that belongs to the root checkout. Each candidate contributes
    content roots as :func:`iter_jurisdiction_content_dirs` describes, in the
    same order, and each content root carries the subtrees a walk of it must
    skip (see :class:`JurisdictionContentScan`), so every RuleSpec file is
    read under at most one content root.
    """
    root = Path(workspace_root)
    root_is_checkout, root_parts = _route_workspace_root(root)
    candidate_checkouts = [root] if root_is_checkout else []
    for child in sorted(root.glob("rulespec-*")):
        if child in root_parts:
            continue
        candidate_checkouts.append(child)

    routed: list[tuple[str, Path]] = []
    seen: set[Path] = set()

    def add(prefix: str, content_dir: Path) -> None:
        resolved = content_dir.resolve()
        if resolved not in seen:
            seen.add(resolved)
            routed.append((prefix, content_dir))

    checkouts: list[Path] = []
    for checkout in candidate_checkouts:
        if not checkout.is_dir():
            continue
        suffix = _checkout_suffix(checkout)
        if suffix is None:
            continue
        checkouts.append(checkout)
        subdir_names = jurisdiction_subdir_names(checkout)
        for name in sorted(subdir_names):
            add(name, checkout / name)
        if suffix not in subdir_names:
            add(suffix, checkout)

    nested_candidates = [
        str(path.resolve())
        for path in (
            *checkouts,
            *(content_dir for _, content_dir in routed),
            *root_parts,
        )
    ]
    return [
        JurisdictionContentScan(
            prefix,
            content_dir,
            _content_skip_dirs(content_dir, nested_candidates),
        )
        for prefix, content_dir in routed
    ]


def _content_skip_dirs(
    content_dir: Path,
    nested_candidates: list[str],
) -> tuple[Path, ...]:
    """Return the subtrees of ``content_dir`` that a walk of it must skip.

    These are the directories :func:`jurisdiction_subdir_names` finds in it
    and every path in ``nested_candidates`` (resolved checkouts, content
    roots and same-named parts) that lies strictly inside it. Each is
    returned as ``content_dir / <relative path>``.
    """
    skips = {content_dir / name for name in jurisdiction_subdir_names(content_dir)}
    base = str(content_dir.resolve())
    inside = base.rstrip(os.sep) + os.sep
    for candidate in nested_candidates:
        if candidate.startswith(inside) and candidate != base:
            skips.add(content_dir / candidate[len(inside) :])
    return tuple(sorted(skips))


def _route_workspace_root(root: Path) -> tuple[bool, tuple[Path, ...]]:
    """Decide whether a ``rulespec-*`` workspace root is itself a checkout.

    Returns ``(is_checkout, parts)``. ``parts`` are the same-named
    directories inside the root that belong to the root checkout, so they are
    neither checkouts of their own nor read by a walk of the root. A
    same-named directory is ``<root>/<root name>``, or, when the root is its
    own Git worktree root, ``<root>/<origin name>`` for an origin that names a
    ``rulespec-*`` repository (``rulespec-nz-clean.abcd`` with origin
    ``rulespec-nz`` holds ``rulespec-nz/``).

    A root with no same-named directory is a checkout. Otherwise Git decides
    first. GitHub Actions checks a repository out at ``.../<repo>/<repo>``:
    when the inner directory is its own worktree root and the root is not,
    the root is a wrapper: the inner directory is a checkout and the root is
    not. When the root is its own worktree root and the inner directory lies
    in that worktree (the Rust crate at ``rulespec-nz/rulespec-nz``), the
    inner directory is part of the root checkout. In every other case (no
    Git metadata, both are worktree roots, or both sit in an unrelated
    enclosing worktree) content decides, through
    :func:`_holds_rulespec_module`: the root is the checkout when it holds a
    RuleSpec module outside its ``rulespec-*`` directories; the inner
    directory is the checkout when only it holds one; when neither holds
    one, the root is the checkout only if it has jurisdiction directories.
    """
    if not root.is_dir() or not root.name.startswith("rulespec-"):
        return False, ()
    nested = _same_named_children(root)
    if not nested:
        return True, ()
    verdicts = {_git_nested_verdict(root, child) for child in nested}
    if _ROOT_IS_WRAPPER in verdicts:
        return False, ()
    if _CHILD_IS_PART in verdicts:
        return True, nested
    other_checkout_names = frozenset(child.name for child in root.glob("rulespec-*"))
    if _holds_rulespec_module(root, skip_names=other_checkout_names):
        return True, nested
    if any(_holds_rulespec_module(child) for child in nested):
        return False, ()
    if jurisdiction_subdir_names(root):
        return True, nested
    return False, ()


def _same_named_children(root: Path) -> tuple[Path, ...]:
    """Return the directories inside ``root`` named like the root checkout.

    The name is the root's local name, plus its Git origin's repository name
    when the root is its own worktree root. An origin read from an enclosing
    worktree belongs to that worktree, not to the root, so it is not used.
    """
    child_names = {child.name for child in root.glob("rulespec-*") if child.is_dir()}
    if not child_names:
        return ()
    names = {root.name}
    if _is_own_worktree_root(root):
        origin_name = _git_origin_repo_name(str(root))
        if origin_name and origin_name.startswith("rulespec-"):
            names.add(origin_name)
    return tuple(root / name for name in sorted(names & child_names))


def _git_nested_verdict(root: Path, child: Path) -> str | None:
    """Return what Git worktree identity says about ``child`` inside ``root``.

    ``"wrapper"`` when the child is its own worktree root and the root is not;
    ``"part"`` when the root is its own worktree root and the child lies in
    that worktree; ``None`` otherwise.
    """
    root_resolved = root.resolve()
    child_resolved = child.resolve()
    root_top = _git_worktree_root(str(root))
    child_top = _git_worktree_root(str(child))
    root_is_own = root_top is not None and root_top == root_resolved
    child_is_own = child_top is not None and child_top == child_resolved
    if child_is_own and not root_is_own:
        return _ROOT_IS_WRAPPER
    if root_is_own and not child_is_own and child_top == root_resolved:
        return _CHILD_IS_PART
    return None


def _holds_rulespec_module(
    directory: Path,
    *,
    skip_names: frozenset[str] = frozenset(),
) -> bool:
    """Return whether a directory holds a RuleSpec module, in one pruned walk.

    The walk does not follow symlinked directories. It never enters a
    directory in ``_PROBE_PRUNED_DIR_NAMES``, a directory whose name starts
    with ``.``, or a top-level directory named in ``skip_names``, and it stops
    at the first module. A module is a regular ``.yaml`` or ``.yml`` file,
    other than a ``.test.yaml`` companion, whose first 256 KiB hold top-level
    ``format: rulespec/v1`` and ``rules:`` keys. A directory name is never
    evidence on its own: a jurisdiction-looking directory counts only through
    a module inside it, and a directory called ``config.yaml`` is not a file.
    """
    top = str(directory)
    for dirpath, dirnames, filenames in os.walk(top):
        at_top = dirpath == top
        dirnames[:] = sorted(
            name
            for name in dirnames
            if not _is_pruned_probe_dir(name) and not (at_top and name in skip_names)
        )
        for filename in sorted(filenames):
            if _is_rulespec_module_file(os.path.join(dirpath, filename)):
                return True
    return False


def _is_pruned_probe_dir(name: str) -> bool:
    """Return whether the module probe skips a directory with this name."""
    return name.startswith(".") or name in _PROBE_PRUNED_DIR_NAMES


def _is_rulespec_module_file(path: str) -> bool:
    """Return whether ``path`` is a RuleSpec module, from its leading bytes."""
    name = os.path.basename(path)
    if not name.endswith((".yaml", ".yml")) or name.endswith(".test.yaml"):
        return False
    if not os.path.isfile(path):
        return False
    try:
        with open(path, "rb") as handle:
            head = handle.read(_PROBE_READ_BYTES)
    except OSError:
        return False
    if head.startswith(b"\xef\xbb\xbf"):
        head = head[3:]
    return bool(
        _TOP_LEVEL_RULESPEC_FORMAT.search(head) and _TOP_LEVEL_RULES_KEY.search(head)
    )


def _is_jurisdiction_dir_name(name: str, suffix: str) -> bool:
    """Return whether a directory name is a jurisdiction dir of ``rulespec-<suffix>``."""
    return name == suffix or name.startswith(f"{suffix}-")


def _jurisdiction_subdir_under(
    repo_root: Path,
    descendant: Path,
    *,
    suffix: str | None = None,
) -> str | None:
    """Return the first-level jurisdiction dir of ``repo_root`` holding ``descendant``."""
    if suffix is None:
        suffix = _checkout_suffix(repo_root)
    if not suffix:
        return None
    try:
        parts = Path(descendant).relative_to(repo_root).parts
    except ValueError:
        return None
    if not parts:
        return None
    head = parts[0]
    return head if _is_jurisdiction_dir_name(head, suffix) else None


def _checkout_suffix(checkout: Path) -> str | None:
    """Return a checkout's jurisdiction suffix (Git origin beats dir name)."""
    origin_name = _git_origin_repo_name(str(checkout))
    name = (
        origin_name
        if origin_name and origin_name.startswith("rulespec-")
        else checkout.name
    )
    if not name.startswith("rulespec-"):
        return None
    return name.removeprefix("rulespec-") or None


def _is_own_worktree_root(directory: Path) -> bool:
    """Return whether ``directory`` is the top of its own Git worktree."""
    top = _git_worktree_root(str(directory))
    return top is not None and top == directory.resolve()


@lru_cache(maxsize=256)
def _git_worktree_root(directory: str) -> Path | None:
    """Best-effort resolved top of the Git worktree holding ``directory``.

    ``None`` when Git is missing, times out, or finds no worktree.
    """
    try:
        completed = subprocess.run(
            ["git", "-C", directory, "rev-parse", "--show-toplevel"],
            check=False,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    top = completed.stdout.strip()
    if not top:
        return None
    try:
        return Path(top).resolve()
    except (OSError, RuntimeError):
        return None


@lru_cache(maxsize=256)
def _git_origin_repo_name(root: str) -> str | None:
    """Best-effort repository basename from Git origin."""
    try:
        completed = subprocess.run(
            ["git", "-C", root, "remote", "get-url", "origin"],
            check=False,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    remote = completed.stdout.strip().rstrip("/")
    if not remote:
        return None
    name = remote.rsplit("/", 1)[-1]
    return name.removesuffix(".git") or None
