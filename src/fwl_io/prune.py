"""Remove versioned dataset directories that no installed manifest references.

A manifest dataset lives at ``<data_root>/<subdir>/r<record-id>``, where the
record id is the Zenodo version the manifest pins. When a pin advances the
fetcher writes a new ``r<record-id>`` beside the old one, and the old one stays
on disk for as long as the tree exists. This finds those left-behind version
directories and, only when asked, deletes them.

Nothing is deleted on trust. A version directory is removed only when it can be
proven unreferenced: it must carry the fetcher's own stamp naming the record it
holds and the subdir it sits under, it must sit under a subdirectory that a
currently declared dataset uses (an older pin of a known dataset), and the
reference set it is checked against must be complete. If any installed
manifest is left out (it fails to load or conflicts with another), any
dataset's version directory cannot be computed, part of the tree cannot be
read, or a fetch lock is held anywhere on the tree, the run refuses to
delete rather than act on a partial or contested view. An
orphan-including run also refuses when the reference set is empty.

A directory that matches the version-directory name shape but carries no stamp
naming its own record id and location is never a delete target: it is reported
separately as unrecognised, since the name alone is not proof of what it holds.

A version directory under a subdirectory no installed manifest knows is
reported as orphaned rather than removed. On a shared data tree it may be the
pinned version for a manifest installed in another environment, which this
process cannot see, so it is never deleted without an explicit opt-in.

The default is a dry run: the plan is printed and nothing is touched. Deletion
needs an explicit request and, unless suppressed, an interactive confirmation.

A run assumes that no other process renames or replaces directories under the
data root while it deletes. An fwl-io fetch is kept out only while it holds the
fetch lock, which is not the whole of every fetch.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import stat
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath

from fwl_io.fetch import (
    _LOCK_DIRNAME,
    _RESERVED_DIRNAMES,
    _STAGING_DIRNAME,
    _STAMP_FILENAME,
    read_stamp,
)
from fwl_io.fs_guard import (
    _checked_tree,
    _delete_unsupported,
    _dir_size,
    _fs_is_case_insensitive,
    _hop_identities,
    _inside,
    _is_plain_dir,
    _leaf_problem,
    _lock_problem,
    _lock_scan,
    _open_dir_below,
    _referenced_symlink_targets,
    _same_dir,
    _same_entry,
    _symlink_hops,
)
from fwl_io.manifest import ProviderError, _discover_all
from fwl_io.paths import existing_data_root
from fwl_io.relocate import _version_dir

log = logging.getLogger('fwl.' + __name__)

_INCOMPLETE = 'a manifest was left out or a version dir was unresolvable'

#: A version directory is ``r`` followed by the Zenodo record-id digits.
_VERSION_DIR_PATTERN = re.compile(r'r[0-9]+\Z')

# The state of one version directory on disk. Only ``SUPERSEDED`` (and
# ``ORPHANED`` under an explicit opt-in) is ever a delete target; the rest
# record why a directory was kept or what happened when one was removed.
REFERENCED = 'referenced'
SUPERSEDED = 'superseded'
ORPHANED = 'orphaned'
UNRECOGNISED = 'unrecognised'
REMOVED = 'removed'
REMOVE_FAILED = 'remove-failed'
REFUSED = 'refused'
GONE = 'gone'

#: Largest stamp read; a real stamp lists at most one line per archive member.
_MAX_STAMP_BYTES = 32 * 1024 * 1024

#: Printed before any deletion that includes a superseded or orphaned directory.
SHARED_TREE_WARNING = (
    'WARNING: FWL_DATA is often a single tree shared between several Python '
    'environments. A version listed as superseded or orphaned here is only '
    'unreferenced for the manifests installed in THIS environment. It may still '
    'be the pinned version for another environment on this machine, and '
    'deleting it will break that environment. Continue only if you know no '
    'other environment relies on these versions.'
)


@dataclass(frozen=True)
class PruneCandidate:
    """One ``r<record-id>`` directory on disk, and what may be done with it."""

    path: Path
    rel: str
    state: str
    size: int = 0
    detail: str = ''
    size_known: bool = True

    def summary(self) -> str:
        """One line naming the directory, its state, and its size on disk."""
        size = human_bytes(self.size) if self.size_known else 'size unknown'
        line = f'{self.rel}: {self.state}, {size}'
        if self.detail:
            line += f', {self.detail}'
        return line


@dataclass(frozen=True)
class PruneReport:
    """Every version directory found, and the state of the reference set.

    ``manifest_errors`` and ``resolve_error`` are carried because either one
    means the reference set is incomplete. Without them a run that could prove
    nothing unreferenced would read exactly like a tree with nothing to remove.
    """

    candidates: tuple[PruneCandidate, ...] = ()
    manifest_errors: dict[str, ProviderError] = field(default_factory=dict)
    resolve_error: str | None = None
    scan_error: str | None = None
    known_subdirs: frozenset[str] = frozenset()
    lock_problem: str | None = None
    apply_refusal: str | None = None
    lock_warnings: tuple[str, ...] = ()
    staged_remnants: tuple[Path, ...] = ()

    def _in_state(self, *states: str) -> tuple[PruneCandidate, ...]:
        return tuple(c for c in self.candidates if c.state in states)

    @property
    def blocked(self) -> bool:
        """True when the reference set is incomplete, so nothing may be deleted."""
        return bool(self.manifest_errors) or self.resolve_error is not None

    @property
    def empty_reference_set(self) -> bool:
        """True when no installed manifest declares a single dataset."""
        return not self.known_subdirs

    @property
    def referenced(self) -> tuple[PruneCandidate, ...]:
        """Version directories a current pin uses; always kept."""
        return self._in_state(REFERENCED)

    @property
    def superseded(self) -> tuple[PruneCandidate, ...]:
        """Older pins of known datasets; the default delete target."""
        return self._in_state(SUPERSEDED)

    @property
    def orphaned(self) -> tuple[PruneCandidate, ...]:
        """Under a subdir no installed manifest knows; deleted only on opt-in."""
        return self._in_state(ORPHANED)

    @property
    def unrecognised(self) -> tuple[PruneCandidate, ...]:
        """Version-shaped directories with no matching stamp; never deleted."""
        return self._in_state(UNRECOGNISED)

    @property
    def removed(self) -> tuple[PruneCandidate, ...]:
        """Version directories this run deleted."""
        return self._in_state(REMOVED)

    @property
    def problems(self) -> tuple[PruneCandidate, ...]:
        """Delete targets that could not be removed or were refused at act time."""
        return self._in_state(REMOVE_FAILED, REFUSED)

    def reclaimable(self, *states: str) -> int:
        """Total bytes of versions with known sizes in the given states."""
        return sum(c.size for c in self.candidates if c.state in states)

    @property
    def ok(self) -> bool:
        """True when the reference set was complete and no removal failed or was refused."""
        return (
            not self.blocked
            and self.scan_error is None
            and self.lock_problem is None
            and not self.problems
            and self.apply_refusal is None
        )

    def deletion_refusal(
        self, *, include_orphans: bool, allow_empty_reference_set: bool = False
    ) -> str | None:
        """Why deletion may not proceed, or ``None`` if it may.

        Checked in order: an incomplete reference set, an unreadable tree, a
        held or untestable fetch lock, and, only when orphans are in scope, an empty
        reference set without the explicit override. Every one of these makes
        "not referenced" indistinguishable from "not yet proven referenced",
        so each blocks deletion on its own.
        """
        if self.blocked:
            return f'the reference set is incomplete ({_INCOMPLETE})'
        if self.scan_error is not None:
            return f'the data root cannot be fully read ({self.scan_error})'
        if self.lock_problem is not None:
            return self.lock_problem
        if include_orphans and self.empty_reference_set and not allow_empty_reference_set:
            return (
                'no installed manifest declares any dataset; '
                'pass the override to prune orphans anyway'
            )
        return None

    def summary(self) -> str:
        """A short report: one line per version directory plus per-category totals."""
        lines: list[str] = []
        if self.scan_error is not None:
            lines.append(f'DATA ROOT UNREADABLE, {self.scan_error}, nothing was deleted.')
        for c in sorted(self.candidates, key=lambda c: c.rel):
            lines.append(c.summary())
        for provider, error in sorted(self.manifest_errors.items()):
            lines.append(f'{provider}: MANIFEST {error.verdict}, {error.message}')
        if self.resolve_error is not None:
            lines.append(f'VERSION DIR UNRESOLVABLE, {self.resolve_error}')
        kept = len(self.referenced)
        sup, orph, unrec = len(self.superseded), len(self.orphaned), len(self.unrecognised)
        gone, bad = len(self.removed), len(self.problems)
        unknown = any(not c.size_known for c in self.unrecognised)
        unrec_size = 'unknown' if unknown else human_bytes(self.reclaimable(UNRECOGNISED))
        closing = (
            f'{kept} referenced kept; '
            f'{sup} superseded ({human_bytes(self.reclaimable(SUPERSEDED))}); '
            f'{orph} orphaned ({human_bytes(self.reclaimable(ORPHANED))}); '
            f'{unrec} unrecognised ({unrec_size})'
        )
        if self.scan_error is not None and not self.candidates:
            closing = 'versions not counted'
        if gone or bad:
            closing += f'; {gone} removed, {bad} not removed'
        if self.blocked:
            # The reason deletion is refused: a version listed superseded above
            # could be the referenced one whose pin this run failed to read.
            closing += f'; reference set is INCOMPLETE ({_INCOMPLETE}), so nothing can be deleted'
        if self.lock_problem is not None:
            closing += f'; {self.lock_problem}, so nothing can be deleted'
        if self.apply_refusal is not None:
            closing += f'; deletion was refused at apply time ({self.apply_refusal})'
        lines.append(closing)
        lines.extend(f'WARNING: {warning}' for warning in self.lock_warnings)
        if self.staged_remnants:
            lines.append(
                f'{len(self.staged_remnants)} partly deleted version dir(s) left in '
                f'{self.staged_remnants[0].parent} by an earlier prune; delete them by hand'
            )
        return '\n'.join(lines)


def human_bytes(count: int) -> str:
    """Render a byte count as a short human-readable size."""
    size = float(count)
    for unit in ('B', 'KiB', 'MiB', 'GiB', 'TiB'):
        if size < 1024 or unit == 'TiB':
            return f'{size:.0f} {unit}' if unit == 'B' else f'{size:.1f} {unit}'
        size /= 1024
    return f'{count} B'


def _matches_subdir(parent_subdir: str, known_subdirs: set[str], case_insensitive: bool) -> bool:
    """True when ``parent_subdir`` names a subdir a manifest declares."""
    if parent_subdir in known_subdirs:
        return True
    if not case_insensitive:
        return False
    folded = parent_subdir.casefold()
    return any(folded == known.casefold() for known in known_subdirs)


def _shadows_known_subdir(rel: str, known_subdirs: set[str], case_insensitive: bool) -> bool:
    """True when ``rel`` is, or sits above, a subdir a dataset declares.

    A directory matching the version-directory name shape is still a real
    dataset subdir segment, not a version directory, when a declared subdir is
    ``rel`` itself or continues below it. Descending into it lets the actual
    version directory further down be found, rather than hidden behind a
    match on the segment above it.
    """
    if case_insensitive:
        rel = rel.casefold()
        known_subdirs = {k.casefold() for k in known_subdirs}
    if rel in known_subdirs:
        return True
    prefix = rel + '/'
    return any(known.startswith(prefix) for known in known_subdirs)


def _read_stamp_safely(directory: Path) -> dict | None:
    """The fetcher's stamp record in ``directory``, or ``None`` when it cannot vouch.

    Only a regular file up to ``_MAX_STAMP_BYTES`` is read, so a symlinked
    stamp never vouches for the directory it sits in, and JSON nested deeply
    enough to exhaust the parser counts as no stamp rather than raising.
    """
    try:
        st = os.lstat(directory / _STAMP_FILENAME)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_size > _MAX_STAMP_BYTES:
        return None
    try:
        return read_stamp(directory)
    except RecursionError:
        return None


def _has_matching_stamp(path: Path, rel_parent: str, *, case_insensitive: bool) -> bool:
    """True when ``path`` carries the stamp a fetch wrote into this very directory.

    The stamp must name the directory's own record id and, as its subdir,
    ``rel_parent``: the directory's parent relative to the data root. A copy
    of a fetched version elsewhere in the tree keeps its stamp, whose subdir
    then names somewhere else, so the stamp does not vouch for the copy.
    """
    stamp = _read_stamp_safely(path)
    if stamp is None or stamp.get('record_id') != path.name.removeprefix('r'):
        return False
    subdir = stamp.get('subdir')
    if not isinstance(subdir, str):
        return False
    subdir = PurePosixPath(subdir).as_posix()
    if case_insensitive:
        return subdir.casefold() == rel_parent.casefold()
    return subdir == rel_parent


@dataclass(frozen=True)
class _Build:
    """Everything one classification pass computed, kept together for reuse."""

    candidates: tuple[PruneCandidate, ...]
    referenced: set[Path]
    known_subdirs: frozenset[str]
    manifest_errors: dict[str, ProviderError]
    resolve_error: str | None
    scan_error: str | None
    lock_problem: str | None
    lock_warnings: tuple[str, ...]
    referenced_link_ids: frozenset[tuple[int, int]]
    case_insensitive: bool
    staged_remnants: tuple[Path, ...]

    def report(self) -> PruneReport:
        """The plan as a :class:`PruneReport`, without acting on anything."""
        return PruneReport(
            self.candidates,
            self.manifest_errors,
            self.resolve_error,
            self.scan_error,
            self.known_subdirs,
            self.lock_problem,
            staged_remnants=self.staged_remnants,
            lock_warnings=self.lock_warnings,
        )


def _reference_set(
    root: Path,
) -> tuple[set[Path], set[str], dict[str, ProviderError], str | None, set[Path]]:
    """Compute the version directories in use and the subdirs datasets declare.

    Returns
    -------
    tuple
        ``(referenced, known_subdirs, manifest_errors, resolve_error, hops)``.
        ``referenced`` holds the resolved path of every pinned version
        directory. ``known_subdirs`` holds the posix subdir of every dataset,
        pinned or not, used to tell an older pin of a known dataset apart from
        a directory no manifest references. Either error field being set means
        the reference set is incomplete. ``hops`` holds every path passed through
        on the way to ``root``, which can be a link, and to each pin.
    """
    discovery = _discover_all()
    referenced: set[Path] = set()
    known_subdirs: set[str] = set()
    resolve_error: str | None = None
    hops = _symlink_hops(root, str(root))
    for provider_datasets in discovery.found.values():
        for ds in provider_datasets:
            known_subdirs.add(ds.subdir)
            if ds.zenodo is None:
                continue
            try:
                pin = root / _version_dir(ds)
                referenced.add(pin.resolve())
                # A link without a target is an unmounted store, not a version never fetched.
                next(p for p in (pin, *pin.parents) if os.path.lexists(p)).stat()
                hops |= _symlink_hops(pin, str(pin))
            except Exception as exc:  # noqa: BLE001 -- reported as a block, never raised
                # One unresolvable pin makes the whole reference set a subset of
                # the truth, so the run must refuse to delete; record it and stop.
                resolve_error = f'{ds.key}: {exc}'
                return referenced, known_subdirs, dict(discovery.errors), resolve_error, hops
    return referenced, known_subdirs, dict(discovery.errors), resolve_error, hops


def _scan(
    root: Path, known_subdirs: set[str], referenced: set[Path], *, case_insensitive: bool
) -> tuple[list[Path], str | None]:
    """Find every ``r<record-id>`` directory under ``root``, symlinks excluded.

    A reserved fwl-io directory and its contents are never entered, links are
    never traversed, and version directories have their own scans. A directory
    link outside the root stops the scan, unless it leads into one of the
    ``referenced`` versions, which :func:`_build` scans on their own.

    A directory whose name matches the version shape but whose path is itself
    a declared dataset subdir, or sits above one, is a subdir segment, not a
    version directory: a dataset key may end in a segment like ``r1000``, and
    a manifest may declare a subdir two levels below that segment. Such a
    directory is descended into so the real version directory below it is
    found, rather than matched and skipped, which would hide it.

    A directory the walk cannot read (a permission error on a shared tree) is
    recorded as a scan error so the caller refuses to delete, rather than
    reporting a partial tree as clean.
    """
    found: list[Path] = []

    def descend(child: Path) -> bool:
        """Leave each dataset for its own scan."""
        if _VERSION_DIR_PATTERN.fullmatch(child.name) and not _shadows_known_subdir(
            child.relative_to(root).as_posix(), known_subdirs, case_insensitive
        ):
            found.append(child)
            return False
        return True

    try:
        _checked_tree(root, descend=descend, reserved=_RESERVED_DIRNAMES, scanned_apart=referenced)
    except OSError as exc:
        return [], str(exc)
    return found, None


def _staged_remnants(root: Path) -> tuple[Path, ...]:
    """Leftovers of removals that failed part way, which the scan never enters."""
    staging = root / _STAGING_DIRNAME
    try:
        return tuple(sorted(p for p in staging.glob('prune-*') if _is_plain_dir(p)))
    except OSError:
        return ()


def _classify(
    parent_subdir: str,
    is_referenced: bool,
    known_subdirs: set[str],
    blocked: bool,
    *,
    case_insensitive: bool,
) -> str:
    """Decide a version directory's provisional state from the reference set.

    This is provisional: the caller still applies the stamp and nested-content
    checks that can override a non-referenced result to ``UNRECOGNISED``.
    """
    if is_referenced:
        return REFERENCED
    if blocked:
        # The reference set is incomplete, so "not referenced" is not "proven
        # unreferenced". Nothing may be classed superseded off a partial set.
        return ORPHANED
    if _matches_subdir(parent_subdir, known_subdirs, case_insensitive):
        return SUPERSEDED
    return ORPHANED


def _build(data_root: Path, *, for_delete: bool = False) -> _Build:
    """Classify every version directory under ``data_root`` without touching anything.

    A dry run reads each pin once: the pins that the scan of the root lists for
    their size, the others on their own. Deletion also collects the link targets
    that protect other versions.
    """
    root = data_root.resolve()
    referenced, known_subdirs, manifest_errors, resolve_error, hops = _reference_set(data_root)
    blocked = bool(manifest_errors) or resolve_error is not None
    case_insensitive = _fs_is_case_insensitive(root, may_write=for_delete)
    version_dirs, scan_error = _scan(
        root, known_subdirs, referenced, case_insensitive=case_insensitive
    )
    candidates: list[PruneCandidate] = []
    for path in version_dirs:
        rel = path.relative_to(root)
        rel_parent = rel.parent.as_posix()
        is_referenced = any(_same_dir(path, ref) for ref in referenced)
        state = _classify(
            rel_parent,
            is_referenced,
            known_subdirs,
            blocked,
            case_insensitive=case_insensitive,
        )
        detail = ''
        try:
            if not is_referenced and (
                not _has_matching_stamp(path, rel_parent, case_insensitive=case_insensitive)
                or _leaf_problem(
                    path, stamp_filename=_STAMP_FILENAME, version_pattern=_VERSION_DIR_PATTERN
                )
            ):
                state = UNRECOGNISED
            size = _dir_size(path)
        except OSError as exc:
            size = 0
            detail = str(exc)
            if is_referenced:
                scan_error = scan_error or f'a referenced version cannot be fully read: {exc}'
            else:
                state = UNRECOGNISED
                scan_error = scan_error or str(exc)
        candidates.append(
            PruneCandidate(
                path=path,
                rel=rel.as_posix(),
                state=state,
                size=size,
                detail=detail,
                size_known=not detail,
            )
        )
    lock_problem, lock_warnings = _lock_scan(root, lock_dirname=_LOCK_DIRNAME, operation='prune')
    symlink_targets: set[Path] = set()
    pins = referenced if for_delete else referenced.difference(version_dirs)
    if pins:
        symlink_targets, symlink_error = _referenced_symlink_targets(pins)
        if symlink_error is not None:
            scan_error = scan_error or f'a referenced version cannot be fully read: {symlink_error}'
    return _Build(
        candidates=tuple(candidates),
        referenced=referenced,
        known_subdirs=frozenset(known_subdirs),
        manifest_errors=manifest_errors,
        resolve_error=resolve_error,
        scan_error=scan_error,
        lock_problem=lock_problem,
        lock_warnings=lock_warnings,
        referenced_link_ids=_hop_identities(symlink_targets | hops),
        case_insensitive=case_insensitive,
        staged_remnants=_staged_remnants(root),
    )


def plan_prune(data_root: str | Path | None = None) -> PruneReport:
    """Report which version directories would be removed, touching nothing.

    Parameters
    ----------
    data_root : str | Path | None
        Override for the data root; defaults to the resolved FWL_DATA tree.

    Returns
    -------
    PruneReport
        One entry per ``r<record-id>`` directory found, classified against the
        installed manifests, with per-category reclaimable bytes.

    Raises
    ------
    FileNotFoundError
        When the data root does not exist. A plan never creates it.
    """
    return _build(existing_data_root(data_root)).report()


def _remove_one(
    candidate: PruneCandidate,
    root: Path,
    referenced: set[Path],
    referenced_link_ids: frozenset[tuple[int, int]] = frozenset(),
    *,
    case_insensitive: bool = False,
) -> PruneCandidate:
    """Delete one version directory, re-checking every guard at the last moment.

    This refuses a symlink or a path outside the data root, opens the
    candidate's parent from the root without following any symlink, and hands
    over to :func:`_remove_checked`, which repeats the remaining guards and
    does the move and the deletion. ``referenced_link_ids`` holds the identities from
    :func:`_hop_identities` for the paths to the referenced versions and the links inside them.
    """
    path = candidate.path

    def _refuse(detail: str) -> PruneCandidate:
        return replace(candidate, state=REFUSED, detail=detail)

    try:
        if stat.S_ISLNK(os.lstat(path).st_mode):
            return _refuse('is a symlink; not removed')
    except OSError as exc:
        return _refuse(f'cannot be checked ({exc}); not removed')
    if not _inside(path, root):
        return _refuse(f'resolves outside {root}; not removed')
    try:
        rel = path.relative_to(root)
    except ValueError:
        return _refuse(f'is not spelled below {root}; not removed')
    try:
        parent_fd = _open_dir_below(root, rel.parent.parts)
    except OSError as exc:
        return _refuse(f'its parent cannot be opened without symlinks ({exc}); not removed')
    try:
        return _remove_checked(
            candidate,
            root,
            rel,
            parent_fd,
            referenced,
            referenced_link_ids,
            case_insensitive=case_insensitive,
        )
    finally:
        os.close(parent_fd)


def _remove_checked(
    candidate: PruneCandidate,
    root: Path,
    rel: Path,
    parent_fd: int,
    referenced: set[Path],
    referenced_link_ids: frozenset[tuple[int, int]],
    *,
    case_insensitive: bool,
) -> PruneCandidate:
    """Repeat every guard on one candidate, then move it into staging and delete it.

    The filesystem, not-referenced, stamp, leaf, link and fetch-lock checks
    run here rather than being trusted from the plan; the caller checked
    containment and opened ``parent_fd``. Right
    before the move, the candidate and its parent are checked once more to be
    the entries the checks read, and the moved entry is compared by device
    and inode after the move and put back if it differs. The move into the
    staging directory is atomic, so a deletion that fails part way leaves its
    remnant in staging, named in the result, and never a stampless tree at
    the old path.

    This assumes that no other process renames or replaces directories under
    the data root during a run; an fwl-io fetch is kept out only while it holds
    the fetch lock. The re-checks narrow, but cannot close, the window such a
    process would have.
    """
    path = candidate.path
    name = path.name

    def _refuse(detail: str) -> PruneCandidate:
        return replace(candidate, state=REFUSED, detail=detail)

    def _failed(detail: str) -> PruneCandidate:
        return replace(candidate, state=REMOVE_FAILED, detail=detail)

    try:
        before = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        on_other_device = before.st_dev != os.stat(root).st_dev
    except OSError as exc:
        return _refuse(f'cannot be checked ({exc}); not removed')
    if not stat.S_ISDIR(before.st_mode):
        return _refuse('is not a plain directory; not removed')
    if on_other_device or os.path.ismount(path):
        return _refuse('is a mount point or on another filesystem; not removed')
    if any(_same_dir(path, ref) for ref in referenced):
        return _refuse('is a referenced version; not removed')
    if any(_inside(ref, path) for ref in referenced):
        return _refuse('contains a referenced version; not removed')
    if any(_inside(path, ref) for ref in referenced):
        return _refuse('is inside a referenced version; not removed')
    if not _has_matching_stamp(path, rel.parent.as_posix(), case_insensitive=case_insensitive):
        return _refuse('has no matching stamp; not removed')
    try:
        problem = _leaf_problem(
            path, stamp_filename=_STAMP_FILENAME, version_pattern=_VERSION_DIR_PATTERN
        )
    except OSError as exc:
        return _refuse(f'cannot be fully read ({exc}), not removed')
    if problem is not None:
        return _refuse(f'{problem}; not removed')
    if (before.st_dev, before.st_ino) in referenced_link_ids:
        return _refuse('a referenced file symlinks into this directory; not removed')
    lock_problem = _lock_problem(root, lock_dirname=_LOCK_DIRNAME)
    if lock_problem is not None:
        return _refuse(f'{lock_problem}; not removed')
    staging = root / _STAGING_DIRNAME
    staged_name = f'prune-{uuid.uuid4().hex}'
    staged = staging / staged_name
    try:
        root_fd = _open_dir_below(root, ())
        try:
            try:
                os.mkdir(_STAGING_DIRNAME, dir_fd=root_fd)
            except FileExistsError:
                pass
        finally:
            os.close(root_fd)
        staging_fd = _open_dir_below(root, (_STAGING_DIRNAME,))
    except OSError as exc:
        return _refuse(f'{staging} is not a usable plain directory ({exc}); not removed')
    try:
        if not _unchanged(path, before, parent_fd, root, rel.parent.parts):
            return _refuse('changed during prune; not removed')
        try:
            os.rename(name, staged_name, src_dir_fd=parent_fd, dst_dir_fd=staging_fd)
        except OSError as exc:
            return _failed(f'could not move it aside: {exc}')
        try:
            moved = os.stat(staged_name, dir_fd=staging_fd, follow_symlinks=False)
        except OSError as exc:
            return _failed(f'moved to {staged}, then could not be checked ({exc})')
        if (moved.st_dev, moved.st_ino) != (before.st_dev, before.st_ino):
            # A different entry took the name after the checks: put it back.
            try:
                os.rename(staged_name, name, src_dir_fd=staging_fd, dst_dir_fd=parent_fd)
            except OSError as exc:
                return _failed(f'changed during prune; moved to {staged}, not put back ({exc})')
            return _refuse('changed during prune; not removed')
        try:
            shutil.rmtree(staged_name, dir_fd=staging_fd)
        except OSError as exc:
            try:
                os.stat(staged_name, dir_fd=staging_fd, follow_symlinks=False)
            except FileNotFoundError:
                pass
            except OSError as stat_exc:
                return _failed(f'moved to {staged}, deletion not confirmed ({exc}; {stat_exc})')
            else:
                return _failed(
                    f'moved to {staged} but not fully deleted ({exc}); delete it by hand'
                )
    finally:
        os.close(staging_fd)
    log.info('removed unreferenced version directory %s', path)
    tidy_problem = _prune_empty_parents(path.parent, root, referenced_link_ids)
    detail = f'empty parent directories kept ({tidy_problem})' if tidy_problem else ''
    return replace(candidate, state=REMOVED, detail=detail)


def _unchanged(
    path: Path, before: os.stat_result, parent_fd: int, root: Path, parent_parts: tuple[str, ...]
) -> bool:
    """True when ``path`` and its held parent are still the entries the checks read.

    ``path`` must still name the entry ``before`` describes, and a fresh
    no-follow open of the parent from the root must reach the directory
    ``parent_fd`` holds. Anything that cannot be read answers False.
    """
    try:
        now = os.lstat(path)
        fresh_fd = _open_dir_below(root, parent_parts)
    except OSError:
        return False
    try:
        held, fresh = os.fstat(parent_fd), os.fstat(fresh_fd)
    except OSError:
        return False
    finally:
        os.close(fresh_fd)
    return (now.st_dev, now.st_ino) == (before.st_dev, before.st_ino) and (
        held.st_dev,
        held.st_ino,
    ) == (fresh.st_dev, fresh.st_ino)


def _prune_empty_parents(
    directory: Path, root: Path, referenced_link_ids: frozenset[tuple[int, int]] = frozenset()
) -> str | None:
    """Remove now-empty parent directories up to, but never including, the root.

    Only ever removes a directory with nothing left in it, so a sibling version
    directory under the same subdir keeps the subdir standing, and the walk
    stops at the data root or at a directory in ``referenced_link_ids``, which
    the path to a pin or a link inside one passes through. A symlinked parent
    is left alone rather than followed out of the tree. Returns why the walk
    stopped at a parent that is a symlink or cannot be resolved (a loop, a
    permission error), else ``None``; a parent that is already gone is
    skipped. It never raises.
    """
    try:
        root = root.resolve(strict=True)
        while True:
            if directory.is_symlink():
                return f'{directory} is a symlink'
            try:
                resolved = directory.resolve(strict=True)
            except FileNotFoundError:
                directory = directory.parent
                continue
            if resolved == root or not resolved.is_relative_to(root):
                return None
            try:
                info = directory.lstat()
                if any(directory.iterdir()) or (info.st_dev, info.st_ino) in referenced_link_ids:
                    return None
                directory.rmdir()
            except OSError:
                return None
            directory = directory.parent
    except (OSError, RuntimeError) as exc:
        return f'{directory} cannot be resolved: {exc}'
    return None


def _target_states(*, include_orphans: bool) -> frozenset[str]:
    """The candidate states a delete or apply call may act on."""
    return frozenset({SUPERSEDED, ORPHANED}) if include_orphans else frozenset({SUPERSEDED})


def _refused(report: PruneReport, reason: str, **extra: object) -> PruneReport:
    """``report`` with ``apply_refusal`` set to ``reason``, the one place that field is set."""
    return replace(report, apply_refusal=reason, **extra)


def prune_versions(
    data_root: str | Path | None = None,
    *,
    delete: bool = False,
    include_orphans: bool = False,
    allow_empty_reference_set: bool = False,
) -> PruneReport:
    """Plan a prune and, when ``delete`` is set, remove the proven-unreferenced set.

    A superseded version directory is removed by default. An orphaned one is
    removed only when ``include_orphans`` is set, because it cannot be proven
    unreferenced by manifests this environment cannot see. Deletion is refused
    outright on a platform that cannot delete safely (see
    :func:`_delete_unsupported`), when the reference set is incomplete, the
    tree cannot be fully read, a fetch lock is held or cannot be checked, or
    (for an orphan-including run) the reference set is empty and the override
    was not given.

    Parameters
    ----------
    data_root : str | Path | None
        Override for the data root; defaults to the resolved FWL_DATA tree.
    delete : bool
        Remove the target directories. When False this is a dry run.
    include_orphans : bool
        Also remove orphaned version directories. Has no effect without
        ``delete``.
    allow_empty_reference_set : bool
        Permit an orphan-including run to proceed even when no installed
        manifest declares any dataset. Has no effect without ``delete`` and
        ``include_orphans``.

    Returns
    -------
    PruneReport
        The plan, with each removed directory's entry rewritten to say so.

    Raises
    ------
    FileNotFoundError
        When the data root does not exist.
    """
    data_root = existing_data_root(data_root)
    root = data_root.resolve()
    unsupported = _delete_unsupported() if delete else None
    build = _build(data_root, for_delete=delete and unsupported is None)
    report = build.report()
    if unsupported is not None:
        return _refused(report, unsupported)
    if not delete or report.deletion_refusal(
        include_orphans=include_orphans, allow_empty_reference_set=allow_empty_reference_set
    ):
        # A dry run, or a run the reference set will not allow: report, do nothing.
        return report
    targets = _target_states(include_orphans=include_orphans)
    results = [
        _remove_one(
            c,
            root,
            build.referenced,
            build.referenced_link_ids,
            case_insensitive=build.case_insensitive,
        )
        if c.state in targets
        else c
        for c in build.candidates
    ]
    return replace(report, candidates=tuple(results))


def apply_prune(
    report: PruneReport,
    data_root: str | Path | None = None,
    *,
    include_orphans: bool = False,
    allow_empty_reference_set: bool = False,
) -> PruneReport:
    """Delete exactly the version directories a prior plan reported.

    The plan the caller showed and confirmed is the most that is deleted. A
    directory is removed only when the plan listed it as a target (superseded,
    or orphaned when ``include_orphans`` is set) and a fresh classification
    made by this call still does. A directory the plan showed in any other
    state is kept, even when the tree changed so that it now looks like a
    target, and so is a directory a manifest started to use between plan and
    apply. Every removal also re-checks its own guards at the moment it runs.

    An incomplete scan at plan or apply time stops deletion. The plan must
    also permit deletion under the requested options. Deletion is refused
    on a platform that cannot delete safely
    (see :func:`_delete_unsupported`), when the current reference-set state
    no longer permits it, or when the plan lists a directory outside this
    data root.

    Parameters
    ----------
    report : PruneReport
        The plan to act on, as returned by :func:`plan_prune`.
    data_root : str | Path | None
        Override for the data root; defaults to the resolved FWL_DATA tree. Must
        be the same root the plan was built against.
    include_orphans : bool
        Also remove the orphaned version directories in the plan.
    allow_empty_reference_set : bool
        Permit an orphan-including apply to proceed even when the current
        reference set declares no dataset.

    Returns
    -------
    PruneReport
        The plan, with each removed directory's entry rewritten to say so, and
        the reference-set error signals recomputed at apply time. ``ok`` is
        false, and ``apply_refusal`` names why, when the tree changed under
        this call into a state the plan could no longer delete from.

    Raises
    ------
    FileNotFoundError
        When the data root does not exist.
    """
    data_root = existing_data_root(data_root)
    root = data_root.resolve()
    refusal = report.apply_refusal or report.deletion_refusal(
        include_orphans=include_orphans, allow_empty_reference_set=allow_empty_reference_set
    )
    if refusal:
        return _refused(report, refusal)
    unsupported = _delete_unsupported()
    if unsupported is not None:
        return _refused(report, unsupported)
    stray = next((c for c in report.candidates if not c.path.is_relative_to(root)), None)
    if stray is not None:
        return _refused(
            report, f'the plan lists {stray.path}, outside {root}; it was built for another root'
        )
    build = _build(data_root, for_delete=True)
    current = build.report()
    refusal = current.deletion_refusal(
        include_orphans=include_orphans, allow_empty_reference_set=allow_empty_reference_set
    )
    if refusal:
        # The tree changed under us into a state the plan could not delete from.
        if current.scan_error is not None:
            return _refused(current, refusal)
        return _refused(current, refusal, candidates=report.candidates)
    targets = _target_states(include_orphans=include_orphans)
    # A candidate must be a target both in the plan the caller confirmed and
    # in this call's fresh build: the plan bounds what may go, and the fresh
    # state catches a directory that stopped being safe to remove since.
    fresh_by_dir = {fresh.path: fresh for fresh in build.candidates}
    results = []
    for c in report.candidates:
        fresh = fresh_by_dir.get(c.path)
        if fresh is None:
            fresh = next((f for f in build.candidates if _same_entry(f.path, c.path)), None)
        if fresh is None:
            if not os.path.lexists(c.path):
                results.append(replace(c, state=GONE, size=0, detail='no longer on disk'))
            elif c.state in targets:
                detail = 'no longer a version dir; not removed'
                results.append(replace(c, state=REFUSED, detail=detail))
            else:
                results.append(c)
            continue
        if c.state not in targets:
            results.append(fresh)
            continue
        if fresh.state not in targets:
            # Confirmed for deletion but no longer a target: kept, and not a clean run.
            detail = f'now {fresh.state}; not removed'
            results.append(replace(fresh, state=REFUSED, detail=detail))
            continue
        results.append(
            _remove_one(
                fresh,
                root,
                build.referenced,
                build.referenced_link_ids,
                case_insensitive=build.case_insensitive,
            )
        )
    return replace(current, candidates=tuple(results))
