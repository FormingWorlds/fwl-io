"""Hash-verified, mirrored, offline-first file fetching.

The fetch order for every file is:

1. The file already exists under the data root with a matching checksum.
2. The file exists in the read-only shared cache (``FWL_DATA_CACHE``) with a
   matching checksum and is copied into the data root atomically.
3. Offline mode is active: raise ``OfflineDataError``.
4. Try mirrors in order, verify the checksum and place the file atomically.

A fresh interpreter starts in declared order (base URLs, Zenodo, DataverseNL).
A verified file of at most 64 KiB that takes at least 5 seconds puts its
provider behind unmarked providers. Larger downloads have no speed test.
A provider that cannot be reached, times out or returns HTTP 429 or 5xx goes
last, unless a round tries 2 or more and reaches none. Providers that fail in
the same round, and other ties, keep the declared order.

Downloads are performed by pooch, which resolves ``doi:`` URLs for Zenodo
and Dataverse records natively. Files are never written directly to their
final location: every write lands in a staging directory on the same
filesystem (``<data_root>/.fwl-io-staging``) and is moved into place with
``os.replace``, so a crashed download can never leave a corrupt file that
later runs would trust. Stale staging entries are pruned opportunistically.

Mirror failures (network, checksum) and local placement failures (read-only
tree, full disk) are reported as distinct errors: a permission problem on
the data root is never disguised as a download problem.

A transient transport failure (a read or connect timeout, a dropped or reset
connection, HTTP 408, 429 or a transient 5xx) allows a retry. Each mirror is tried
at most once per round. An address that returns HTTP 403 is skipped for this file.
The other mirrors are retried on a short backoff schedule when a
round ends with no success and at least one transient failure. A round whose
failures are all permanent (a 404 or a checksum mismatch) stops the retries at
once. Every request carries an explicit connect and read timeout, so a stalled
mirror socket fails in bounded time instead of hanging the fetch.

Concurrency: a burst of processes (for example many PROTEUS instances started
together) that all miss the same file would otherwise each download it,
hammering the mirrors and risking rate-limiting for the whole collaboration.
:meth:`Fetcher.fetch` serialises fetchers of the *same* file with a per-target
inter-process lock and re-checks the target under it, so only the first process
downloads and the rest reuse the completed file; distinct files still fetch in
parallel. The lock lives on the shared data root and is coherent across nodes
where the filesystem supports it (verified on Kapteyn NFS and Hábrók Lustre).
It is best-effort: if the filesystem has no usable lock manager or a holder
stalls past ``lock_timeout``, waiters log a warning and fetch unguarded rather
than failing or blocking the batch.

A dataset pinned to a Zenodo version DOI resolves into a per-version
directory ``<subdir>/r<record-id>`` so successive deposits coexist, and
``fetch_all`` writes a ``.fwl-io.json`` stamp (DOI, checksums, fetch date)
there so a completed dataset directory or shared cache is self-describing.

A dataset given ``extract="tar"`` or ``"zip"`` ships as a single archive: the
archive is downloaded and checksum-verified like any file, then extracted
(safely, rejecting members that escape the directory) into the version
directory, with the tree moved into place atomically. The archive is not kept.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _pkg_version
from pathlib import Path
from urllib.parse import urlsplit

import pooch
import requests
from filelock import FileLock, Timeout
from urllib3.exceptions import NewConnectionError, ReadTimeoutError

from fwl_io.archive import ARCHIVE_KINDS, extract_archive
from fwl_io.doi import zenodo_record_id
from fwl_io.paths import is_offline, resolve_cache_root, resolve_data_root
from fwl_io.registry import load_registry, validate_entry_name
from fwl_io.transient import is_transient

log = logging.getLogger('fwl.' + __name__)

_LOCK_DIRNAME = '.fwl-io-locks'
# How long a fetcher waits for the per-target download lock before giving up and
# fetching unguarded. Bounds the worst case where one process wins the lock and
# then stalls on a slow mirror: waiters degrade to their own fetch rather than
# blocking a whole batch indefinitely.
_LOCK_TIMEOUT_S = 300.0
_STAGING_DIRNAME = '.fwl-io-staging'
_STAGING_MAX_AGE_S = 24 * 3600
_STAMP_FILENAME = '.fwl-io.json'
# A tree stamped under another schema is fetched again: bump it when extraction changes.
_STAMP_SCHEMA = 1

#: Directories under the data root that fwl-io owns; a walk over the tree never enters
#: these. Defined beside the names themselves so a third one cannot be added here
#: without also being covered there.
_RESERVED_DIRNAMES = frozenset({_LOCK_DIRNAME, _STAGING_DIRNAME})

# Wait before each new round if no mirror succeeded and at least one failure
# was transient. The status rules are in transient.is_transient_status.
_RETRY_BACKOFF_S: tuple[float, ...] = (10.0, 30.0, 60.0)

# (connect, read) limits in seconds for pooch, on DOI and direct URLs alike. The connect
# limit holds for each address of a host in turn, so 3 silent addresses cost 30 s.
_DOWNLOAD_TIMEOUT_S: tuple[float, float] = (10.0, 60.0)

_NETWORK_NOTE = 'No server could be reached. The network connection of this machine may be down.'

_SLOW_SECONDS = 5.0
_SMALL_FILE_BYTES = 64 * 1024
_SLOW = 1  # unavailable providers rank higher, the last one to fail highest
_rank: dict[str, int] = {}
_reported: set[tuple[str, str]] = set()


def _provider(mirror: str) -> str:
    """Identify a DOI provider across records or a direct origin without credentials."""
    if mirror.startswith('doi:'):
        prefix = mirror[4:].partition('/')[0]
        return {'10.5281': 'Zenodo', '10.34894': 'DataverseNL'}.get(prefix, prefix)
    try:
        url = urlsplit(mirror)
        port = url.port or {'http': 80, 'https': 443}.get(url.scheme)
    except ValueError:
        return 'invalid URL'
    return f'{url.scheme}://{url.hostname}:{port}'


def _check_doi_status(response: requests.Response, **kwargs) -> None:
    """Close an HTTP error response and raise before pooch parses its body."""
    if 400 <= response.status_code < 600:
        response.close()
        response.raise_for_status()


def _no_connection(exc: Exception) -> bool:
    """Return whether no connection was made; a read timeout does not count."""
    # A refusal or an unknown or unreachable host is a plain ConnectionError; urllib3 keeps why.
    reason = getattr(exc.args[0] if exc.args else None, 'reason', None)
    return isinstance(reason, NewConnectionError) or isinstance(
        exc, (requests.ConnectTimeout, requests.exceptions.ProxyError)
    )


def _unavailable(exc: Exception) -> bool:
    """Return whether this failure moves the provider behind slow servers."""
    status = getattr(getattr(exc, 'response', None), 'status_code', None)
    if isinstance(status, int):
        return status == 429 or 500 <= status < 600
    if _no_connection(exc) or isinstance(exc, (requests.Timeout, TimeoutError)):
        return True
    # Requests wraps a timeout during a streamed read in ConnectionError.
    return isinstance(exc, requests.ConnectionError) and isinstance(
        exc.__context__, ReadTimeoutError
    )


def _move_last(providers: set[str]) -> None:
    """Rank these providers behind all others, and equal among themselves."""
    _rank.update(dict.fromkeys(providers, max(_rank.values(), default=_SLOW) + 1))


def _report_switch(primary: str, used: str) -> None:
    """Report a successful switch once per provider pair."""
    if _rank.get(used, 0) < _rank.get(primary, 0) and (primary, used) not in _reported:
        _reported.add((primary, used))
        reason = 'slow' if _rank[primary] == _SLOW else 'unavailable'
        log.warning('Using %s because %s was %s.', used, primary, reason)


def _fwl_io_version() -> str:
    """Return the installed fwl-io version, or a fallback for editable trees."""
    try:
        return _pkg_version('fwl-io')
    except PackageNotFoundError:
        return '0.0.0'


class OfflineDataError(RuntimeError):
    """A required file is unavailable locally while offline mode is active."""


class DownloadError(RuntimeError):
    """A file could not be obtained from any configured mirror."""


def _hash_matches(path: Path, known_hash: str) -> bool:
    algorithm = known_hash.split(':', 1)[0] if ':' in known_hash else 'sha256'
    digest = known_hash.split(':', 1)[-1]
    return pooch.file_hash(str(path), alg=algorithm) == digest


def _progressbar_unavailable() -> str | None:
    """Return why pooch cannot render a download progress bar, or ``None``.

    pooch binds tqdm once, at its own import, so ``pooch.downloaders.tqdm`` is
    ``None`` when tqdm is not installed and building a downloader with
    ``progressbar=True`` then raises. Reading that binding is exactly what pooch
    checks, so a missing bar is dropped rather than turned into a download error.

    Returns
    -------
    str | None
        ``'pooch'`` when pooch has no ``tqdm`` binding at all (it is a private
        attribute), ``'tqdm'`` when tqdm is not installed, ``'stderr'`` when there
        is no ``sys.stderr`` for tqdm to draw on (the download would otherwise
        fail once it starts), and ``None`` when a bar can be drawn.
    """
    if not hasattr(pooch.downloaders, 'tqdm'):
        return 'pooch'
    if pooch.downloaders.tqdm is None:
        return 'tqdm'
    if sys.stderr is None:
        return 'stderr'
    return None


def _progressbar_supported() -> bool:
    """Return whether pooch can render a download progress bar."""
    return _progressbar_unavailable() is None


def read_stamp(directory: Path) -> dict | None:
    """The stamp record in ``directory``, or ``None`` if there is no usable one.

    Every reader of a stamp goes through here, so none of them has to
    rediscover that the file may be absent, unreadable, not JSON, JSON that
    is not an object, or an object written to a schema this version does
    not know. The third is the one worth naming: a stamp is an ordinary
    file that can be edited or truncated, and a reader that parsed ``[]``
    and then asked it for a key would raise where it should have decided
    the stamp says nothing.

    The schema is what makes the rest of that safe over time. A stamp
    written by a future version can be well-formed JSON in a shape whose
    fields no longer mean what they did, and the fields this version reads
    would then be trusted while meaning something else; an unrecognised
    schema is treated as no stamp, so the tree is refetched and restamped
    rather than misread.
    """
    try:
        record = json.loads((directory / _STAMP_FILENAME).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict):
        return None
    if record.get('schema') != _STAMP_SCHEMA:
        # Named because the cost is visible and the cause is not: the dataset is
        # refetched in full on every run that shares this tree with the version
        # that wrote the stamp.
        log.warning(
            'stamp in %s is schema %r, not %r, so it cannot be read and the '
            'dataset will be fetched again',
            directory,
            record.get('schema'),
            _STAMP_SCHEMA,
        )
        return None
    return record


class Fetcher:
    """Fetches the files of one dataset below the data root.

    A dataset pinned to a Zenodo version DOI lands in a per-version directory
    ``<data_root>/<subdir>/r<record-id>``, so an updated deposit is placed
    beside its predecessor rather than overwriting it, and :meth:`fetch_all`
    writes a ``.fwl-io.json`` provenance stamp there so the completed
    directory is self-describing. A source given only as ``base_urls`` (no
    Zenodo pin) keeps the bare ``<data_root>/<subdir>``.
    """

    def __init__(
        self,
        subdir: str,
        registry: dict[str, str],
        zenodo: str | None = None,
        dataverse: str | None = None,
        base_urls: list[str] | None = None,
        data_root: str | Path | None = None,
        progress: bool = False,
        extract: str | None = None,
        lock_timeout: float = _LOCK_TIMEOUT_S,
    ):
        if not registry:
            raise ValueError('empty registry: run "fwl-io sync" for this dataset first')
        for name in registry:
            validate_entry_name(name)
        if extract is not None:
            if extract not in ARCHIVE_KINDS:
                raise ValueError(
                    f'unknown extract kind {extract!r}; expected one of {ARCHIVE_KINDS}'
                )
            if len(registry) != 1:
                raise ValueError(
                    f'an archive dataset lists exactly one archive file in its registry, '
                    f'got {len(registry)}: {sorted(registry)}'
                )
            if not zenodo:
                raise ValueError(
                    'an archive dataset requires a Zenodo version DOI: extraction needs a '
                    'version directory to stamp and to detect a deleted member on refetch'
                )
        # A DOI is used both as a mirror URL and as the version-directory key,
        # so surrounding whitespace is trimmed once here rather than reaching a
        # request URL through the string interpolation below.
        zenodo = zenodo.strip() if zenodo else zenodo
        dataverse = dataverse.strip() if dataverse else dataverse
        self.subdir = subdir
        self.zenodo = zenodo
        self.registry = dict(registry)
        self.progress = progress
        self.extract = extract
        self.lock_timeout = lock_timeout
        # A dataset pinned to a Zenodo version DOI resolves into a per-version
        # directory r<record-id> below its subdir, so an updated deposit lands
        # beside its predecessor instead of overwriting it. Sources without a
        # Zenodo pin (direct base_urls) keep the bare subdir.
        self.record_id = zenodo_record_id(zenodo) if zenodo else None
        self.version_dir = f'r{self.record_id}' if self.record_id else None
        self.rel_dir = f'{subdir}/{self.version_dir}' if self.version_dir else subdir
        self.data_root = resolve_data_root(data_root)
        self.target_dir = self.data_root / self.rel_dir
        if not self.target_dir.resolve().is_relative_to(self.data_root.resolve()):
            raise ValueError(
                f'subdir {subdir!r} escapes the data root {self.data_root}; '
                f'it must be a relative path without ".." components'
            )
        self._sources: dict[str, str] = {}
        self._archive_members: list[str] = []

        self.mirrors: list[str] = []
        if base_urls:
            self.mirrors.extend(url if url.endswith('/') else url + '/' for url in base_urls)
        if zenodo:
            self.mirrors.append(f'doi:{zenodo.removeprefix("doi:")}/')
        if dataverse:
            self.mirrors.append(f'doi:{dataverse.removeprefix("doi:")}/')
        if not self.mirrors:
            raise ValueError('no data source: provide zenodo, dataverse, or base_urls')

    def fetch(self, fname: str, offline: bool | None = None) -> Path:
        """Return a verified local path for ``fname``, downloading if needed."""
        if fname not in self.registry:
            raise KeyError(f'{fname!r} is not in the registry for {self.subdir!r}')
        known_hash = self.registry[fname]
        target = self.target_dir / fname

        # Fast path: an already-present, valid file needs no work and no lock,
        # so the common case (data already on disk) pays nothing for the guard.
        if target.is_file() and _hash_matches(target, known_hash):
            self._sources.setdefault(fname, 'local')
            return target

        # Serialise concurrent fetchers of the *same* file across processes: a
        # burst of instances that all miss it would otherwise each hit the
        # mirrors at once and risk getting the collaboration rate-limited. The
        # lock is per-target, so unrelated files still fetch in parallel.
        # Double-checked: re-test the target under the lock, because another
        # process may have completed the download while we waited.
        with self._fetch_lock(fname, target):
            if target.is_file() and _hash_matches(target, known_hash):
                self._sources.setdefault(fname, 'local')
                return target
            if target.is_file():
                log.warning('checksum mismatch for %s; refetching', target)

            cached = self._fetch_from_cache(fname, known_hash, target)
            if cached is not None:
                return cached

            if is_offline() if offline is None else offline:
                raise OfflineDataError(
                    f'{target} is missing or invalid and offline mode is active; '
                    f'populate the data tree at {self.data_root} or unset FWL_IO_OFFLINE'
                )
            return self._download(fname, known_hash, target)

    @contextmanager
    def _fetch_lock(self, fname: str, target: Path):
        """Hold a best-effort inter-process lock guarding one target's download.

        The lock only suppresses the thundering herd; it is never required for
        correctness, since the caller re-checks the target under it and the
        download is atomic. So it degrades instead of failing in the two cases
        that would otherwise turn a working fetch into a stalled or failed one:

        * the filesystem has no usable lock manager (e.g. an NFS mount whose
          lock daemon is down, or a Lustre mount without ``flock``), so
          acquiring raises ``OSError``/``ENOLCK``; or
        * a process that holds the lock stalls on a slow mirror past
          ``lock_timeout``.

        In both cases we log and proceed unlocked -- no worse than having no
        lock at all, which is the pre-lock behaviour. Where the lock works
        (verified cross-node on Kapteyn NFS and Hábrók Lustre) exactly one
        process fetches and the rest reuse its result.
        """
        lock = None
        try:
            lock = FileLock(str(self._lock_path(fname)), timeout=self.lock_timeout)
            lock.acquire()
        except Timeout:
            log.warning(
                'timed out after %ss waiting for the download lock on %s; fetching without it',
                self.lock_timeout,
                target,
            )
            lock = None
        except OSError as exc:
            log.warning(
                'download lock unavailable on this filesystem for %s (%s); fetching without it',
                target,
                exc,
            )
            lock = None
        try:
            yield
        finally:
            if lock is not None and lock.is_locked:
                lock.release()

    def _lock_path(self, fname: str) -> Path:
        """Return the lock file guarding one target, keyed on its on-disk path.

        Locks live in a dedicated directory under the (always writable) data
        root, not beside the target, whose parent may not exist yet or may
        itself be read-only. The name is a hash of the versioned relative path,
        so it is unique per file and free of path separators or length limits.
        """
        lock_dir = self.data_root / _LOCK_DIRNAME
        lock_dir.mkdir(parents=True, exist_ok=True)
        key = hashlib.sha256(f'{self.rel_dir}/{fname}'.encode()).hexdigest()[:32]
        return lock_dir / f'{key}.lock'

    def _staging_dir(self) -> Path:
        """Return the per-tree staging directory, pruning stale leftovers."""
        staging = self.data_root / _STAGING_DIRNAME
        staging.mkdir(parents=True, exist_ok=True)
        cutoff = time.time() - _STAGING_MAX_AGE_S
        for entry in staging.iterdir():
            try:
                if entry.stat().st_mtime < cutoff:
                    shutil.rmtree(entry, ignore_errors=True) if entry.is_dir() else entry.unlink()
            except OSError:  # another process may be pruning concurrently
                continue
        return staging

    def _place(self, staged: Path | str, target: Path) -> None:
        """Move a verified staged file into its final location atomically."""
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staged, target)

    def _fetch_from_cache(self, fname: str, known_hash: str, target: Path) -> Path | None:
        cache_root = resolve_cache_root()
        if cache_root is None:
            return None
        cache_file = cache_root / self.rel_dir / fname
        if not cache_file.is_file() or not _hash_matches(cache_file, known_hash):
            return None
        staging = self._staging_dir()
        with tempfile.NamedTemporaryFile(dir=staging, delete=False) as tmp:
            tmp_path = Path(tmp.name)
        try:
            shutil.copyfile(cache_file, tmp_path)
            self._place(tmp_path, target)
        finally:
            tmp_path.unlink(missing_ok=True)
        log.info('fetched %s from shared cache %s', fname, cache_root)
        self._sources[fname] = f'cache:{cache_root}'
        return target

    def _downloader(self, mirror: str):
        """Build a pooch downloader for one mirror with a bounded request timeout.

        A ``doi:`` mirror is resolved through pooch's DOI downloader; a direct
        base URL uses the plain HTTP downloader. Both use the same explicit
        per-request timeout (``_DOWNLOAD_TIMEOUT_S``), so a stalled socket fails
        in bounded time instead of inheriting pooch's downloader-specific
        default. The progress bar is requested only when it can be drawn (tqdm
        installed and a ``sys.stderr`` present), so a fetch with
        ``progress=True`` otherwise still runs, without a bar.
        """
        progressbar = self.progress and _progressbar_supported()
        if mirror.startswith('doi:'):
            return pooch.DOIDownloader(
                progressbar=progressbar,
                timeout=_DOWNLOAD_TIMEOUT_S,
                hooks={'response': _check_doi_status},
            )
        return pooch.HTTPDownloader(progressbar=progressbar, timeout=_DOWNLOAD_TIMEOUT_S)

    def _retrieve_once(self, mirror: str, fname: str, known_hash: str, into_dir: Path) -> str:
        """Download ``fname`` from a single mirror in one attempt.

        Returns the local path pooch wrote on success and lets pooch's exception
        (a transport error, an HTTP error, or a checksum ``ValueError``)
        propagate so the caller can classify it for retry.
        """
        return pooch.retrieve(
            url=f'{mirror}{fname}',
            known_hash=known_hash,
            fname=fname.replace('/', '_'),
            path=into_dir,
            downloader=self._downloader(mirror),
        )

    def _retrieve_from_mirrors(
        self, fname: str, known_hash: str, into_dir: Path
    ) -> tuple[str, str]:
        """Download and checksum-verify ``fname`` into ``into_dir``.

        Each round tries each mirror at most once in the current order, so a
        transient failure on one mirror falls over to the next at once rather
        than waiting out the backoff. When a round ends with no success and at
        least one transient failure, the loop waits ``_RETRY_BACKOFF_S`` and
        tries again, except at addresses that refused this file with HTTP 403.
        A round with no transient failure at a remaining address stops immediately.
        A round that tries 2 or more providers and reaches none changes no rank,
        since the cause is then most likely the network of this machine. Returns
        ``(local_path, mirror)`` on success and raises :class:`DownloadError`
        when no mirror serves the file.
        """
        providers = {url: _provider(url) for url in self.mirrors}
        errors: dict[str, str] = {}
        refused: set[str] = set()
        rounds = (0.0, *_RETRY_BACKOFF_S)
        for round_idx, delay in enumerate(rounds):
            if delay:
                log.warning(
                    'retrying %s after transient mirror failures; waiting %gs (round %d/%d)',
                    fname,
                    delay,
                    round_idx + 1,
                    len(rounds),
                )
                time.sleep(delay)
            transient: set[str] = set()
            unavailable: set[str] = set()
            reached = False
            for mirror in sorted(self.mirrors, key=lambda url: _rank.get(providers[url], 0)):
                if mirror in refused:
                    continue
                provider = providers[mirror]
                start = time.monotonic()
                try:
                    got = self._retrieve_once(mirror, fname, known_hash, into_dir)
                except Exception as exc:  # noqa: BLE001 -- classified for retry, tried per mirror
                    if _unavailable(exc):
                        unavailable.add(provider)
                    reached = reached or not _no_connection(exc)
                    if getattr(getattr(exc, 'response', None), 'status_code', None) == 403:
                        refused.add(mirror)
                        reason = 'HTTP 403 host refused the request. This can be temporary.'
                    else:
                        reason = str(exc)
                        if is_transient(exc):
                            transient.add(mirror)
                    errors[mirror] = f'{mirror}: {reason}'
                    log.warning('mirror failed for %s: %s', fname, reason)
                    continue
                elapsed = time.monotonic() - start
                _move_last(unavailable - {provider})
                _report_switch(providers[self.mirrors[0]], provider)
                if elapsed >= _SLOW_SECONDS and Path(got).stat().st_size <= _SMALL_FILE_BYTES:
                    _rank.setdefault(provider, _SLOW)
                return got, mirror
            if reached or len(unavailable) == 1:
                _move_last(unavailable)
            if not transient - refused:
                break
        if not reached and not refused:
            errors['network'] = _NETWORK_NOTE
        raise DownloadError(
            f'could not obtain {fname!r} from any mirror:\n' + '\n'.join(errors.values())
        )

    def _download(self, fname: str, known_hash: str, target: Path) -> Path:
        staging = self._staging_dir()
        tmp_dir = Path(tempfile.mkdtemp(dir=staging))
        try:
            got, used_mirror = self._retrieve_from_mirrors(fname, known_hash, tmp_dir)
            # Placement is outside the retrieval: a local failure (read-only
            # tree, full disk) raises its own OSError, never a DownloadError.
            self._place(got, target)
            self._sources[fname] = used_mirror
            return target
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def fetch_all(self, offline: bool | None = None) -> list[Path]:
        """Fetch every registry file, then stamp the version directory.

        The stamp is written here (the whole-dataset operation), not by an
        individual :meth:`fetch`, so a version directory populated one file at
        a time is not stamped until a ``fetch_all`` completes it. A stamp-write
        failure never fails the fetch: the data is already in place. An archive
        dataset is downloaded, verified, and extracted as one operation.
        """
        if self.extract is not None:
            return self._fetch_archive(offline=offline)
        paths = [self.fetch(name, offline=offline) for name in sorted(self.registry)]
        self._write_stamp()
        return paths

    def is_fetched(self) -> bool:
        """Return whether a completed :meth:`fetch_all` left this dataset in place.

        That is a current stamp and every registry file present, or for an archive dataset
        every member the stamp records. Contents are not hashed again; ``fwl-io check``
        does that.
        """
        if self.extract is not None:
            return self._archive_tree_intact()
        return self._stamp_is_current(self.target_dir) and all(
            (self.target_dir / name).is_file() for name in self.registry
        )

    def _extracted_files(self) -> list[Path]:
        """Return the extracted data files under the version directory.

        Only the stamp at the top of the directory is excluded. A deposit is
        free to ship a file of that name further down, and it belongs to the
        dataset like any other member.
        """
        own_stamp = self.target_dir / _STAMP_FILENAME
        return sorted(p for p in self.target_dir.rglob('*') if p.is_file() and p != own_stamp)

    def _place_tree(self, src_dir: Path, target_dir: Path) -> None:
        """Move a fully extracted tree into its final location atomically.

        Any existing tree is removed first; because the staged tree is complete
        before this runs, a crash between the removal and the rename leaves the
        dataset absent (a re-fetch restores it) rather than half-populated.
        """
        target_dir.parent.mkdir(parents=True, exist_ok=True)
        if target_dir.is_dir():
            shutil.rmtree(target_dir)
        elif target_dir.exists():  # a stray file where the dataset directory belongs
            target_dir.unlink()
        os.replace(src_dir, target_dir)

    def file_matches(self, fname: str) -> bool:
        """True when the local file for ``fname`` matches its registry digest.

        Reads the file; it does not fetch, and it does not check that the file
        exists first, so a caller wanting to tell an absent file from a corrupt
        one tests for presence itself. An unreadable file raises ``OSError``
        rather than reporting a mismatch, since a permission problem on the
        tree is a different fault from wrong contents.

        Raises
        ------
        KeyError
            ``fname`` is not declared in this dataset's registry, so there is
            no digest to compare it against.
        OSError
            The file could not be read, whether because it is absent or
            because the tree denies access to it.
        """
        if fname not in self.registry:
            raise KeyError(f'{fname!r} is not in the registry for {self.subdir!r}')
        return _hash_matches(self.target_dir / fname, self.registry[fname])

    def recorded_members(self) -> list[str] | None:
        """Return the extracted members this dataset's stamp records.

        ``None`` when there is no stamp describing this dataset's tree, which
        says the tree is not there to be examined rather than that it is empty.
        Callers must keep those apart: an empty list would read as a complete
        tree of no files.

        A stamp qualifies only when it describes this deposit and this archive
        kind. One left by a different fetch of the same subdirectory, a plain
        fetch or another version, does not describe this tree.

        Members that would resolve outside the dataset directory are dropped.
        A stamp is a file on disk like any other and can be edited or replaced,
        so a name in it is treated with the same suspicion as a name inside an
        archive rather than joined onto the tree unchecked.
        """
        return self._stamp_members(self.target_dir)

    # A thin alias so every internal caller keeps working unchanged: the reader
    # itself is public, in :func:`read_stamp`, since prune.py needs it too.
    _read_stamp = staticmethod(read_stamp)

    def _stamp_members(self, directory: Path) -> list[str] | None:
        """Members recorded by the stamp in ``directory``, or ``None``.

        The single reader for both the dataset's own tree and a copy of it in
        the shared cache. They are held to one standard on purpose: a cache
        stamp is no more trustworthy than a local one, and two readers with
        their own qualifying rules drift apart. The stamp must describe this
        deposit and registry (:meth:`_stamp_describes`, as for
        :meth:`_stamp_is_current`) and this archive kind.
        """
        record = self._read_stamp(directory)
        if not self._stamp_describes(record) or record.get('extract') != self.extract:
            return None
        members = record.get('members')
        if not isinstance(members, list) or not members:
            return None
        root = directory.resolve()
        safe = []
        for member in members:
            if not isinstance(member, str):
                continue
            resolved = (directory / member).resolve()
            if resolved == root or not resolved.is_relative_to(root):
                log.warning('stamp for %s names a member outside it: %r', self.subdir, member)
                continue
            safe.append(member)
        return safe or None

    def _archive_tree_intact(self) -> bool:
        """True when every member the stamp recorded is still present on disk.

        This detects a member deleted after extraction, so the tree is
        re-fetched rather than served incomplete. It does not re-hash contents:
        the archive-only checksum policy records member names, not per-file
        digests, so a truncated member is not detected here.
        """
        members = self.recorded_members()
        if members is None:
            return False
        return all((self.target_dir / m).is_file() for m in members)

    def _fetch_archive(self, offline: bool | None = None) -> list[Path]:
        """Download the single archive, verify it, and extract it into place.

        The archive itself is not kept: the version directory holds the
        extracted tree. A current provenance stamp whose recorded members are
        all still present short-circuits re-download and re-extraction; unlike
        the per-file path it does not re-hash contents (the archive-only
        checksum policy records member names, not per-file digests). Extraction
        is staged and the tree is moved into place atomically.

        Serialised per dataset like the per-file path, and for a sharper
        reason: rebuilding replaces the whole version directory, so two
        processes doing it at once would move a tree in from under each other
        while a third reads it. Unrelated datasets still fetch in parallel.
        """
        archive_name, known_hash = next(iter(self.registry.items()))
        if self._stamp_is_current(self.target_dir) and self._archive_tree_intact():
            self._sources.setdefault(archive_name, 'local')
            return self._extracted_files()

        with self._fetch_lock(archive_name, self.target_dir):
            return self._rebuild_archive(archive_name, known_hash, offline)

    def _rebuild_archive(
        self, archive_name: str, known_hash: str, offline: bool | None
    ) -> list[Path]:
        """Populate the version directory, with the dataset's lock already held."""
        # Re-check under the lock: another process may have finished the whole
        # rebuild while this one waited for it.
        if self._stamp_is_current(self.target_dir) and self._archive_tree_intact():
            self._sources.setdefault(archive_name, 'local')
            return self._extracted_files()

        cached_archive = self._cached_archive(archive_name, known_hash)
        if cached_archive is None and self._copy_cached_tree():
            self._sources[archive_name] = f'cache:{resolve_cache_root()}'
            self._archive_members = [
                p.relative_to(self.target_dir).as_posix() for p in self._extracted_files()
            ]
            self._write_stamp()
            return self._extracted_files()

        if cached_archive is None and (is_offline() if offline is None else offline):
            raise OfflineDataError(
                f'{self.target_dir} is missing or incomplete and offline mode is active; '
                f'populate the data tree at {self.data_root} or unset FWL_IO_OFFLINE'
            )

        staging = self._staging_dir()
        work = Path(tempfile.mkdtemp(dir=staging))
        try:
            if cached_archive is not None:
                got, used_mirror = str(cached_archive), f'cache:{resolve_cache_root()}'
            else:
                got, used_mirror = self._retrieve_from_mirrors(archive_name, known_hash, work)
            extract_dir = work / 'extracted'
            extract_dir.mkdir()
            extract_archive(Path(got), extract_dir, self.extract)
            # Placement is outside the retrieval/extraction: a local failure
            # (read-only tree, full disk) raises its own OSError, never a
            # DownloadError or ArchiveError.
            self._place_tree(extract_dir, self.target_dir)
            self._sources[archive_name] = used_mirror
        finally:
            shutil.rmtree(work, ignore_errors=True)
        # Record the extracted member names so a later fetch can detect a member
        # deleted from the tree and re-extract instead of serving it incomplete.
        self._archive_members = [
            p.relative_to(self.target_dir).as_posix() for p in self._extracted_files()
        ]
        self._write_stamp()
        return self._extracted_files()

    def _cached_archive(self, fname: str, known_hash: str) -> Path | None:
        """Return the archive in the shared cache when its checksum matches."""
        cache_root = resolve_cache_root()
        if cache_root is None:
            return None
        cache_file = cache_root / self.rel_dir / fname
        if not cache_file.is_file() or not _hash_matches(cache_file, known_hash):
            return None
        log.info('extracting %s from shared cache %s', fname, cache_root)
        return cache_file

    def _copy_cached_tree(self) -> bool:
        """Copy an already-extracted dataset out of the shared cache.

        A cache populated by fwl-io holds the extracted tree rather than the
        archive, since the archive is dropped after extraction. The cached
        stamp has to describe this deposit and the same archive kind, and
        every member it names has to be present, which is the same standard
        the local tree is held to, read by the same method.
        """
        cache_root = resolve_cache_root()
        if cache_root is None:
            return False
        cached_dir = cache_root / self.rel_dir
        members = self._stamp_members(cached_dir)
        if members is None:
            return False
        if not all((cached_dir / m).is_file() for m in members):
            return False
        staging = self._staging_dir()
        work = Path(tempfile.mkdtemp(dir=staging))
        try:
            copied = work / 'tree'
            shutil.copytree(cached_dir, copied)
            (copied / _STAMP_FILENAME).unlink(missing_ok=True)
            self._place_tree(copied, self.target_dir)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        log.info('copied dataset from shared cache %s', cache_root)
        return True

    def _stamp_describes(self, record: dict | None) -> bool:
        """True when a stamp record names this record id, DOI and registry checksums."""
        return (
            record is not None
            and record.get('record_id') == self.record_id
            and record.get('zenodo') == self.zenodo
            and record.get('files') == self.registry
        )

    def _stamp_is_current(self, directory: Path) -> bool:
        """True when a valid stamp for this exact record id and registry already exists.

        A missing, unreadable, malformed, or mismatched stamp is not current,
        so it is rewritten (healed) rather than trusted forever. It asks less
        than :meth:`_stamp_members`, which also has to agree about the archive
        kind and the member list; both read the file through
        :meth:`_read_stamp` and test it with :meth:`_stamp_describes`, so they
        agree on the deposit and the registry.
        """
        return self._stamp_describes(self._read_stamp(directory))

    def _write_stamp(self) -> None:
        """Write a self-describing provenance stamp into the version directory.

        The stamp (``.fwl-io.json``) records the pinned DOI, the registry
        checksums, and the fetch date, so a version directory or shared cache
        carries its own provenance. It is written only for datasets that
        resolve into a version directory (those with a Zenodo pin). A valid
        stamp for the same record id is left untouched, so the recorded fetch
        date stays the first-fetch date and a repeat fetch causes no churn; a
        corrupt or mismatched stamp is rewritten.

        A provenance write is metadata, not data: any filesystem error (a
        read-only or full tree) is logged and swallowed, never raised, so it
        cannot fail an otherwise successful fetch.
        """
        if self.version_dir is None:
            return
        stamp = self.target_dir / _STAMP_FILENAME
        if self._stamp_is_current(self.target_dir):
            return
        record = {
            'schema': _STAMP_SCHEMA,
            'subdir': self.subdir,
            'zenodo': self.zenodo,
            'record_id': self.record_id,
            'extract': self.extract,
            'fetched': datetime.now(UTC).isoformat(timespec='seconds'),
            'fwl_io_version': _fwl_io_version(),
            'files': dict(self.registry),
        }
        if self.extract is not None:
            # The extracted member names, so a later fetch can tell whether the
            # tree is still complete without re-hashing every file.
            record['members'] = sorted(self._archive_members)
        payload = json.dumps(record, indent=2, sort_keys=True) + '\n'
        tmp_path: Path | None = None
        try:
            self.target_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                'w', dir=self.target_dir, prefix='.fwl-io-stamp-', suffix='.tmp', delete=False
            ) as fh:
                fh.write(payload)
                tmp_path = Path(fh.name)
            os.replace(tmp_path, stamp)
            tmp_path = None
        except OSError as exc:
            log.warning('could not write provenance stamp %s: %s', stamp, exc)
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)

    def provenance(self) -> list[dict[str, str]]:
        """Return (file, source, checksum) records for run-provenance manifests.

        ``source`` is the actual origin of files resolved by this Fetcher
        instance (``local``, ``cache:<path>``, or the mirror that served the
        download). Files not yet fetched in this session are marked with a
        ``declared:`` prefix on the primary mirror, since their true origin
        is unknown.
        """
        return [
            {
                'file': f'{self.rel_dir}/{name}',
                'source': self._sources.get(name, f'declared:{self.mirrors[0]}'),
                'checksum': digest,
            }
            for name, digest in sorted(self.registry.items())
        ]


def create_fetcher(
    subdir: str,
    zenodo: str | None = None,
    dataverse: str | None = None,
    registry: dict[str, str] | str | Path | None = None,
    base_urls: list[str] | None = None,
    data_root: str | Path | None = None,
    progress: bool = False,
    extract: str | None = None,
    lock_timeout: float = _LOCK_TIMEOUT_S,
) -> Fetcher:
    """Create a :class:`Fetcher` for one dataset.

    Parameters
    ----------
    subdir : str
        Location of the dataset below the data root. When a Zenodo pin is
        given the files land in a version directory ``<subdir>/r<record-id>``
        below it.
    zenodo, dataverse : str | None
        Version DOIs of the primary record and its mirror.
    registry : dict | str | Path | None
        Name-to-hash mapping, or the path of a committed registry file.
    base_urls : list[str] | None
        Direct base URLs, initially ahead of DOI mirrors (used in tests and for
        non-DOI sources).
    data_root : str | Path | None
        Override for the data root; defaults to the resolved FWL_DATA tree.
    progress : bool
        Show a download progress bar; useful for large files. The bar needs
        tqdm and a ``sys.stderr``; if either is missing it is skipped and the
        download runs.
    extract : str | None
        When set (``"tar"`` or ``"zip"``), the single registry entry is a
        downloadable archive; it is verified, then its members are extracted
        into the dataset directory and the archive itself is discarded.
    lock_timeout : float
        Seconds a fetcher waits for the per-target download lock before giving
        up and fetching unguarded (default five minutes). The lock only
        suppresses duplicate concurrent downloads; a waiter that times out (or
        a filesystem without a working lock manager) falls back to its own
        fetch rather than blocking or failing.
    """
    if isinstance(registry, (str, Path)):
        registry = load_registry(registry)
    return Fetcher(
        subdir=subdir,
        registry=registry or {},
        zenodo=zenodo,
        dataverse=dataverse,
        base_urls=base_urls,
        data_root=data_root,
        progress=progress,
        extract=extract,
        lock_timeout=lock_timeout,
    )
