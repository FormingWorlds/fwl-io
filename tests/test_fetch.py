import errno
import hashlib
import io
import json
import logging
import socket
import ssl
import tarfile
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pooch
import pytest
import requests

from fwl_io.fetch import DownloadError, OfflineDataError, create_fetcher
from fwl_io.transient import is_transient

pytestmark = pytest.mark.integration

SUBDIR = 'interior_lookup_tables/demo'
RECID = '15729114'
ZENODO = f'10.5281/zenodo.{RECID}'
VERSIONED = f'{SUBDIR}/r{RECID}'


@pytest.fixture()
def dead_url():
    """A URL on a port that is guaranteed closed (bound, then released)."""
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    return f'http://127.0.0.1:{port}/'


def _fetcher(base_url, registry, data_root, **kwargs):
    return create_fetcher(
        subdir=SUBDIR, registry=registry, base_urls=[base_url], data_root=data_root, **kwargs
    )


def test_download_verify_and_place(sample_files, tmp_path):
    base_url, registry = sample_files
    fetcher = _fetcher(base_url, registry, tmp_path)
    path = fetcher.fetch('alpha.dat')
    assert path == tmp_path / SUBDIR / 'alpha.dat'
    assert path.read_bytes() == b'0.1 0.2 0.3\n'
    assert not list(path.parent.glob('tmp*')), 'no temporary files in the dataset dir'
    staging = tmp_path / '.fwl-io-staging'
    assert not any(staging.iterdir()), 'staging is empty after a clean fetch'


def test_a_stale_prune_remnant_in_staging_is_cleaned_before_a_fetch(sample_files, tmp_path):
    """A leftover ``prune-*`` directory in staging ages out like any other stale entry.

    A ``fwl-io prune`` run that fails part way through a removal leaves a
    ``prune-<uuid>`` directory behind in the same staging directory a fetch
    uses. The age-based cleanup in ``_staging_dir`` does not single out its
    own leftovers by name, so an old-enough remnant from prune is removed the
    same way an old-enough remnant of the fetcher's own would be.
    """
    import os
    import time

    from fwl_io.fetch import _STAGING_MAX_AGE_S

    base_url, registry = sample_files
    staging = tmp_path / '.fwl-io-staging'
    staging.mkdir(parents=True)
    remnant = staging / 'prune-deadbeefdeadbeefdeadbeefdeadbeef'
    remnant.mkdir()
    (remnant / 'leftover.dat').write_bytes(b'x')
    old = time.time() - _STAGING_MAX_AGE_S - 1
    os.utime(remnant, (old, old))

    fetcher = _fetcher(base_url, registry, tmp_path)
    fetcher.fetch('alpha.dat')

    assert not remnant.exists()


def test_existing_valid_file_is_not_refetched(sample_files, tmp_path):
    base_url, registry = sample_files
    fetcher = _fetcher(base_url, registry, tmp_path)
    first = fetcher.fetch('alpha.dat')
    stamp = first.stat().st_mtime_ns
    assert fetcher.fetch('alpha.dat').stat().st_mtime_ns == stamp


def test_corrupt_file_is_refetched(sample_files, tmp_path):
    base_url, registry = sample_files
    fetcher = _fetcher(base_url, registry, tmp_path)
    target = fetcher.fetch('alpha.dat')
    target.write_bytes(b'corrupted')
    assert fetcher.fetch('alpha.dat').read_bytes() == b'0.1 0.2 0.3\n'


def test_fetch_proceeds_when_lock_manager_unavailable(sample_files, tmp_path, monkeypatch):
    """A filesystem without a working lock manager (ENOLCK) must not break fetching.

    The lock only suppresses duplicate downloads; a fetch has to succeed even
    where the lock cannot be taken, so the guard degrades to an unguarded fetch.
    """
    from filelock import FileLock

    def enolck(self, *args, **kwargs):
        raise OSError(37, 'No locks available')  # errno 37 == ENOLCK

    monkeypatch.setattr(FileLock, 'acquire', enolck)
    base_url, registry = sample_files
    path = _fetcher(base_url, registry, tmp_path).fetch('alpha.dat')
    assert path.read_bytes() == b'0.1 0.2 0.3\n'


def test_fetch_proceeds_when_lock_times_out(sample_files, tmp_path, monkeypatch):
    """A stalled lock holder must not block a waiter indefinitely: on timeout the
    waiter falls back to fetching unguarded rather than raising."""
    from filelock import FileLock, Timeout

    def times_out(self, *args, **kwargs):
        raise Timeout(self.lock_file)

    monkeypatch.setattr(FileLock, 'acquire', times_out)
    base_url, registry = sample_files
    assert _fetcher(base_url, registry, tmp_path).fetch('beta.dat').is_file()


def test_nested_registry_name_is_placed_below_dataset_dir(http_server, tmp_path):
    import pooch

    base_url, root = http_server
    nested = Path(root) / 'sub' / 'nested.dat'
    nested.parent.mkdir(parents=True)
    nested.write_bytes(b'nested payload\n')
    registry = {'sub/nested.dat': 'sha256:' + pooch.file_hash(str(nested), alg='sha256')}
    fetcher = _fetcher(base_url, registry, tmp_path)
    path = fetcher.fetch('sub/nested.dat')
    assert path == tmp_path / SUBDIR / 'sub' / 'nested.dat'
    assert path.read_bytes() == b'nested payload\n'


def test_traversal_registry_name_rejected(tmp_path):
    with pytest.raises(ValueError, match=r'\.\.'):
        create_fetcher(
            subdir=SUBDIR,
            registry={'../escape.dat': 'sha256:aaa'},
            base_urls=['http://unused/'],
            data_root=tmp_path,
        )


def test_traversal_subdir_rejected(tmp_path):
    with pytest.raises(ValueError, match='escapes the data root'):
        create_fetcher(
            subdir='../outside',
            registry={'a.dat': 'sha256:aaa'},
            base_urls=['http://unused/'],
            data_root=tmp_path,
        )


def test_mirror_fallback_when_first_mirror_dead(sample_files, tmp_path, dead_url):
    base_url, registry = sample_files
    fetcher = create_fetcher(
        subdir=SUBDIR,
        registry=registry,
        base_urls=[dead_url, base_url],
        data_root=tmp_path,
    )
    assert fetcher.fetch('beta.dat').is_file()


def test_dead_mirror_costs_one_attempt(sample_files, tmp_path, dead_url, caplog):
    """The real downloader asks a server with a closed port once for all files."""
    base_url, registry = sample_files
    fetcher = create_fetcher(
        subdir=SUBDIR, registry=registry, base_urls=[dead_url, base_url], data_root=tmp_path
    )
    paths = fetcher.fetch_all()
    assert len(paths) > 1 and all(path.is_file() for path in paths)
    assert caplog.text.count('mirror failed for') == 1


def test_all_mirrors_dead_raises_download_error(sample_files, tmp_path, dead_url, monkeypatch):
    # A refused connection is transient, so the sole mirror would otherwise be
    # retried on the full production schedule; blank it to keep the test fast.
    monkeypatch.setattr('fwl_io.fetch._RETRY_BACKOFF_S', ())
    _, registry = sample_files
    fetcher = create_fetcher(
        subdir=SUBDIR, registry=registry, base_urls=[dead_url], data_root=tmp_path
    )
    with pytest.raises(DownloadError, match='alpha.dat'):
        fetcher.fetch('alpha.dat')


def test_local_placement_failure_is_not_a_mirror_failure(sample_files, tmp_path):
    base_url, registry = sample_files
    fetcher = _fetcher(base_url, registry, tmp_path)
    blocker = tmp_path / 'interior_lookup_tables'
    blocker.mkdir(parents=True)
    blocker.chmod(0o500)  # download succeeds, placement cannot create the dataset dir
    try:
        with pytest.raises(PermissionError):
            fetcher.fetch('alpha.dat')
    finally:
        blocker.chmod(0o755)


def test_offline_mode_blocks_download_but_serves_local(sample_files, tmp_path, monkeypatch):
    base_url, registry = sample_files
    fetcher = _fetcher(base_url, registry, tmp_path)
    fetched = fetcher.fetch('alpha.dat')

    monkeypatch.setenv('FWL_IO_OFFLINE', '1')
    assert fetcher.fetch('alpha.dat') == fetched
    with pytest.raises(OfflineDataError, match=r'beta\.dat'):
        fetcher.fetch('beta.dat')


def test_shared_cache_is_used_before_download(sample_files, tmp_path, monkeypatch):
    base_url, registry = sample_files

    cache_root = tmp_path / 'shared_cache'
    populate = _fetcher(base_url, registry, cache_root)
    populate.fetch_all()

    data_root = tmp_path / 'private'
    monkeypatch.setenv('FWL_DATA_CACHE', str(cache_root))
    monkeypatch.setenv('FWL_IO_OFFLINE', '1')  # proves no network is needed
    fetcher = create_fetcher(
        subdir=SUBDIR, registry=registry, base_urls=['http://unused/'], data_root=data_root
    )
    path = fetcher.fetch('alpha.dat')
    assert path == data_root / SUBDIR / 'alpha.dat'
    assert path.read_bytes() == b'0.1 0.2 0.3\n'


def test_unknown_file_rejected(sample_files, tmp_path):
    base_url, registry = sample_files
    with pytest.raises(KeyError, match='gamma.dat'):
        _fetcher(base_url, registry, tmp_path).fetch('gamma.dat')


@pytest.mark.unit
def test_empty_registry_rejected(tmp_path):
    with pytest.raises(ValueError, match='fwl-io sync'):
        create_fetcher(subdir=SUBDIR, registry={}, base_urls=['http://x/'], data_root=tmp_path)


@pytest.mark.unit
def test_no_source_rejected(tmp_path):
    with pytest.raises(ValueError, match='no data source'):
        create_fetcher(subdir=SUBDIR, registry={'a': 'sha256:x'}, data_root=tmp_path)


def test_provenance_reports_actual_sources(sample_files, tmp_path, monkeypatch):
    base_url, registry = sample_files

    cache_root = tmp_path / 'shared_cache'
    _fetcher(base_url, registry, cache_root).fetch('beta.dat')

    monkeypatch.setenv('FWL_DATA_CACHE', str(cache_root))
    fetcher = _fetcher(base_url, registry, tmp_path / 'private')
    fetcher.fetch('alpha.dat')  # served by the mirror
    fetcher.fetch('beta.dat')  # served by the shared cache

    records = {r['file']: r for r in fetcher.provenance()}
    assert records[f'{SUBDIR}/alpha.dat']['source'] == base_url
    assert records[f'{SUBDIR}/beta.dat']['source'] == f'cache:{cache_root}'


def test_provenance_marks_unfetched_files_as_declared(sample_files, tmp_path):
    base_url, registry = sample_files
    records = {r['file']: r for r in _fetcher(base_url, registry, tmp_path).provenance()}
    assert all(r['source'].startswith('declared:') for r in records.values())
    assert all(r['checksum'].startswith('sha256:') for r in records.values())


def test_zenodo_pin_lands_in_version_directory(sample_files, tmp_path):
    """A dataset with a Zenodo pin resolves into <subdir>/r<record-id>."""
    base_url, registry = sample_files
    fetcher = _fetcher(base_url, registry, tmp_path, zenodo=ZENODO)
    path = fetcher.fetch('alpha.dat')
    assert path == tmp_path / VERSIONED / 'alpha.dat'
    assert path.read_bytes() == b'0.1 0.2 0.3\n'
    # Discrimination: the bare, unversioned path must never be created, or two
    # deposits of the same dataset would collide in one directory.
    assert not (tmp_path / SUBDIR / 'alpha.dat').exists()


def test_doi_whitespace_never_reaches_a_mirror_url(sample_files, tmp_path):
    """A DOI carrying a line break resolves to the same clean mirror and path."""
    base_url, registry = sample_files
    fetcher = _fetcher(
        base_url, registry, tmp_path, zenodo=f'{ZENODO}\n', dataverse=' 10.34894/ABCDEF '
    )
    assert all('\n' not in mirror and ' ' not in mirror for mirror in fetcher.mirrors)
    assert f'doi:{ZENODO}/' in fetcher.mirrors
    # Discrimination: the version directory is the record id alone, so the
    # whitespace cannot leak into the on-disk layout either.
    assert fetcher.rel_dir == VERSIONED


def test_no_zenodo_pin_keeps_bare_subdir(sample_files, tmp_path):
    """Without a Zenodo pin the legacy bare-subdir layout is preserved."""
    base_url, registry = sample_files
    fetcher = _fetcher(base_url, registry, tmp_path)
    path = fetcher.fetch('alpha.dat')
    assert path == tmp_path / SUBDIR / 'alpha.dat'
    # No version directory is invented for an unpinned (base_urls) source.
    assert not list((tmp_path / SUBDIR).glob('r*'))


def test_two_pinned_versions_coexist(sample_files, tmp_path):
    """Two record ids of one dataset occupy separate directories side by side."""
    base_url, registry = sample_files
    other_recid = '15729115'
    first = _fetcher(base_url, registry, tmp_path, zenodo=ZENODO).fetch('alpha.dat')
    second = _fetcher(base_url, registry, tmp_path, zenodo=f'10.5281/zenodo.{other_recid}').fetch(
        'alpha.dat'
    )
    assert first.parent == tmp_path / SUBDIR / f'r{RECID}'
    assert second.parent == tmp_path / SUBDIR / f'r{other_recid}'
    assert first != second
    assert first.read_bytes() == second.read_bytes() == b'0.1 0.2 0.3\n'


def test_stamp_records_doi_checksums_and_date(sample_files, tmp_path):
    """fetch_all writes a .fwl-io.json stamp describing the version directory."""
    base_url, registry = sample_files
    fetcher = _fetcher(base_url, registry, tmp_path, zenodo=ZENODO)
    fetcher.fetch_all()

    stamp_path = tmp_path / VERSIONED / '.fwl-io.json'
    assert stamp_path.is_file()
    stamp = json.loads(stamp_path.read_text())
    assert stamp['schema'] == 1
    assert stamp['zenodo'] == ZENODO
    assert stamp['record_id'] == RECID
    assert stamp['subdir'] == SUBDIR
    # The recorded checksums are the full registry, not an empty placeholder.
    assert stamp['files'] == registry
    # The fetch date is an ISO-8601 instant recorded in UTC, not merely aware.
    fetched = datetime.fromisoformat(stamp['fetched'])
    assert fetched.utcoffset() == timedelta(0)


def test_valid_stamp_is_not_churned_on_refetch(sample_files, tmp_path):
    """A valid stamp for the same record id survives a repeat fetch untouched."""
    base_url, registry = sample_files
    fetcher = _fetcher(base_url, registry, tmp_path, zenodo=ZENODO)
    fetcher.fetch_all()
    stamp_path = tmp_path / VERSIONED / '.fwl-io.json'

    # Add a marker to the (still valid) stamp; a write-once-on-valid policy must
    # preserve it, proving no churn independently of the one-second clock tick.
    stamp = json.loads(stamp_path.read_text())
    stamp['marker'] = 'preserve-me'
    stamp_path.write_text(json.dumps(stamp))
    fetcher.fetch_all()
    assert json.loads(stamp_path.read_text())['marker'] == 'preserve-me'
    # No staging or temp residue is left beside the data.
    assert not list((tmp_path / VERSIONED).glob('.fwl-io-stamp-*'))


def test_single_fetch_does_not_stamp(sample_files, tmp_path):
    """The stamp is a fetch_all side effect; a lone fetch() leaves none."""
    base_url, registry = sample_files
    fetcher = _fetcher(base_url, registry, tmp_path, zenodo=ZENODO)
    path = fetcher.fetch('alpha.dat')
    assert path.is_file()
    assert not (tmp_path / VERSIONED / '.fwl-io.json').exists()


def test_corrupt_stamp_is_healed(sample_files, tmp_path):
    """An unparseable existing stamp is rewritten, not trusted forever."""
    base_url, registry = sample_files
    fetcher = _fetcher(base_url, registry, tmp_path, zenodo=ZENODO)
    fetcher.fetch_all()
    stamp_path = tmp_path / VERSIONED / '.fwl-io.json'
    stamp_path.write_text('not json at all {{{')

    fetcher.fetch_all()
    healed = json.loads(stamp_path.read_text())
    assert healed['record_id'] == RECID
    assert healed['zenodo'] == ZENODO


def test_mismatched_stamp_is_healed(sample_files, tmp_path):
    """A stamp whose record id disagrees with the pin is rewritten."""
    base_url, registry = sample_files
    fetcher = _fetcher(base_url, registry, tmp_path, zenodo=ZENODO)
    fetcher.fetch_all()
    stamp_path = tmp_path / VERSIONED / '.fwl-io.json'
    wrong = json.loads(stamp_path.read_text())
    wrong['record_id'] = '99999999'
    wrong['zenodo'] = '10.5281/zenodo.99999999'
    stamp_path.write_text(json.dumps(wrong))

    fetcher.fetch_all()
    healed = json.loads(stamp_path.read_text())
    assert healed['record_id'] == RECID
    assert healed['zenodo'] == ZENODO


def test_stamp_write_failure_does_not_break_fetch(sample_files, tmp_path):
    """A read-only version dir cannot fail an otherwise complete fetch_all."""
    base_url, registry = sample_files
    # Populate and verify the dataset, then remove the stamp and lock the dir so
    # the stamp write is the only remaining write, and it must fail.
    _fetcher(base_url, registry, tmp_path, zenodo=ZENODO).fetch_all()
    version_dir = tmp_path / VERSIONED
    (version_dir / '.fwl-io.json').unlink()
    version_dir.chmod(0o500)
    try:
        fetcher = _fetcher(base_url, registry, tmp_path, zenodo=ZENODO)
        paths = fetcher.fetch_all(offline=True)  # all files present; no download
        assert sorted(p.name for p in paths) == ['alpha.dat', 'beta.dat']
        assert not (version_dir / '.fwl-io.json').exists()  # write failed, but silently
        assert not list(version_dir.glob('.fwl-io-stamp-*'))  # no temp residue
    finally:
        version_dir.chmod(0o755)


def test_unpinned_dataset_is_not_stamped(sample_files, tmp_path):
    """A source without a Zenodo pin gets no stamp (nothing to describe by DOI)."""
    base_url, registry = sample_files
    _fetcher(base_url, registry, tmp_path).fetch_all()
    assert not list(tmp_path.rglob('.fwl-io.json'))


def test_shared_cache_lookup_uses_version_directory(sample_files, tmp_path, monkeypatch):
    """A pinned dataset is served from the cache at its versioned path."""
    base_url, registry = sample_files
    cache_root = tmp_path / 'shared_cache'
    _fetcher(base_url, registry, cache_root, zenodo=ZENODO).fetch_all()
    assert (cache_root / VERSIONED / 'alpha.dat').is_file()

    data_root = tmp_path / 'private'
    monkeypatch.setenv('FWL_DATA_CACHE', str(cache_root))
    monkeypatch.setenv('FWL_IO_OFFLINE', '1')  # proves the cache, not the network, serves it
    fetcher = create_fetcher(
        subdir=SUBDIR,
        registry=registry,
        base_urls=['http://unused/'],
        zenodo=ZENODO,
        data_root=data_root,
    )
    path = fetcher.fetch('alpha.dat')
    assert path == data_root / VERSIONED / 'alpha.dat'
    assert path.read_bytes() == b'0.1 0.2 0.3\n'


def test_cache_at_bare_subdir_is_ignored_for_pinned_dataset(sample_files, tmp_path, monkeypatch):
    """A cache populated at the legacy bare path is not used by a pinned fetch."""
    base_url, registry = sample_files
    cache_root = tmp_path / 'shared_cache'
    # Populate the cache at the unversioned path only.
    _fetcher(base_url, registry, cache_root).fetch_all()
    assert (cache_root / SUBDIR / 'alpha.dat').is_file()

    monkeypatch.setenv('FWL_DATA_CACHE', str(cache_root))
    monkeypatch.setenv('FWL_IO_OFFLINE', '1')
    fetcher = create_fetcher(
        subdir=SUBDIR,
        registry=registry,
        base_urls=['http://unused/'],
        zenodo=ZENODO,
        data_root=tmp_path / 'private',
    )
    with pytest.raises(OfflineDataError, match=r'alpha\.dat'):
        fetcher.fetch('alpha.dat')


def test_provenance_reports_version_path(sample_files, tmp_path):
    """Provenance records point at the versioned on-disk location."""
    base_url, registry = sample_files
    fetcher = _fetcher(base_url, registry, tmp_path, zenodo=ZENODO)
    fetcher.fetch('alpha.dat')
    record = {r['file']: r for r in fetcher.provenance()}[f'{VERSIONED}/alpha.dat']
    assert record['source'] == base_url
    # Discrimination: the bare-subdir key is absent, so consumers cannot record
    # a path that does not exist on disk.
    assert f'{SUBDIR}/alpha.dat' not in {r['file'] for r in fetcher.provenance()}


@pytest.mark.unit
def test_malformed_zenodo_pin_rejected(tmp_path):
    """A non-Zenodo DOI passed as the pin fails loudly at construction."""
    with pytest.raises(ValueError, match='Zenodo DOI'):
        create_fetcher(
            subdir=SUBDIR,
            registry={'a.dat': 'sha256:aaa'},
            base_urls=['http://unused/'],
            zenodo='10.34894/ABCDEF',
            data_root=tmp_path,
        )


# --- archive extraction -------------------------------------------------------

ARCHIVE_MEMBERS = [('m0p1.txt', b'0.1\n'), ('nested/m1p0.txt', b'1.0\n')]


def _serve_archive(root, name, members, kind, *, compression='gz'):
    """Build a tar/zip archive in the served root; return its {name: sha256} registry."""
    path = Path(root) / name
    if kind == 'tar':
        mode = f'w:{compression}' if compression else 'w'
        with tarfile.open(path, mode) as tf:
            for member, data in members:
                info = tarfile.TarInfo(member)
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
    else:
        with zipfile.ZipFile(path, 'w') as zf:
            for member, data in members:
                zf.writestr(member, data)
    return {name: 'sha256:' + pooch.file_hash(str(path), alg='sha256')}


def _archive_fetcher(base_url, registry, data_root, kind):
    return create_fetcher(
        subdir=SUBDIR,
        registry=registry,
        base_urls=[base_url],
        zenodo=ZENODO,
        data_root=data_root,
        extract=kind,
    )


@pytest.mark.parametrize('kind', ['tar', 'zip'])
def test_fetch_extracts_archive_into_version_dir_and_drops_it(http_server, tmp_path, kind):
    """An archive dataset is extracted into the version dir; the archive is not kept."""
    base_url, root = http_server
    name = f'tracks.{kind}'
    registry = _serve_archive(root, name, ARCHIVE_MEMBERS, kind)
    fetcher = _archive_fetcher(base_url, registry, tmp_path, kind)

    paths = fetcher.fetch_all()

    version_dir = tmp_path / VERSIONED
    got = sorted(p.relative_to(version_dir).as_posix() for p in paths)
    assert got == ['m0p1.txt', 'nested/m1p0.txt']
    assert (version_dir / 'm0p1.txt').read_bytes() == b'0.1\n'
    # A nested member keeps its subdirectory rather than being flattened.
    assert (version_dir / 'nested' / 'm1p0.txt').read_bytes() == b'1.0\n'
    # The archive itself is discarded; only the extracted tree and the stamp remain.
    assert not (version_dir / name).exists()
    stamp = json.loads((version_dir / '.fwl-io.json').read_text())
    assert stamp['extract'] == kind
    assert not any((tmp_path / '.fwl-io-staging').iterdir()), 'staging clean after extraction'


def test_archive_refetch_uses_the_stamp_and_does_not_redownload(http_server, tmp_path):
    """A current stamp short-circuits re-download and re-extraction.

    After a successful fetch the served archive is removed, so any re-download
    would 404; a second fetch_all must still return the extracted tree, proving
    it did not touch the network.
    """
    base_url, root = http_server
    registry = _serve_archive(root, 'tracks.tar', ARCHIVE_MEMBERS, 'tar')
    first = _archive_fetcher(base_url, registry, tmp_path, 'tar').fetch_all()
    (Path(root) / 'tracks.tar').unlink()

    second = _archive_fetcher(base_url, registry, tmp_path, 'tar').fetch_all()
    assert sorted(first) == sorted(second)
    assert (tmp_path / VERSIONED / 'm0p1.txt').read_bytes() == b'0.1\n'


def test_an_archive_tree_stamped_with_other_checksums_is_fetched_again(http_server, tmp_path):
    """A tree extracted from another archive under the same record (a restored cache, a
    re-synced registry) is not current: the new archive is downloaded and extracted."""
    base_url, root = http_server
    old = _serve_archive(root, 'tracks.tar', ARCHIVE_MEMBERS, 'tar')
    _archive_fetcher(base_url, old, tmp_path, 'tar').fetch_all()
    new = _serve_archive(root, 'tracks.tar', [('m0p1.txt', b'0.2\n')], 'tar')
    assert new != old

    _archive_fetcher(base_url, new, tmp_path, 'tar').fetch_all()
    assert (tmp_path / VERSIONED / 'm0p1.txt').read_bytes() == b'0.2\n'
    stamp = json.loads((tmp_path / VERSIONED / '.fwl-io.json').read_text())
    assert stamp['files'] == new


def _stale_archive_tree(http_server, data_root):
    """Extract an archive under registry A into data_root; serve another archive under the
    same name and record, and return its registry B and the base URL."""
    base_url, root = http_server
    old = _serve_archive(root, 'tracks.tar', ARCHIVE_MEMBERS, 'tar')
    _archive_fetcher(base_url, old, data_root, 'tar').fetch_all()
    new = _serve_archive(root, 'tracks.tar', [('m0p1.txt', b'0.2\n')], 'tar')
    assert new != old
    return base_url, new


def test_an_archive_tree_stamped_with_other_checksums_is_not_fetched(http_server, tmp_path):
    """A fetcher for another registry under the same record finds no fetched tree."""
    base_url, new = _stale_archive_tree(http_server, tmp_path)
    assert not _archive_fetcher(base_url, new, tmp_path, 'tar').is_fetched()


def test_the_check_faults_an_archive_tree_stamped_with_other_checksums(http_server, tmp_path):
    """The check reports that tree as missing for the new registry, not as present."""
    from fwl_io.check import check_dataset

    base_url, new = _stale_archive_tree(http_server, tmp_path)
    assert check_dataset(_archive_fetcher(base_url, new, tmp_path, 'tar')).faults


def test_a_cached_archive_tree_with_other_checksums_is_not_copied(
    http_server, tmp_path, monkeypatch
):
    """An archive tree in FWL_DATA_CACHE stamped with another registry is not copied into
    the data root and restamped as current: offline, the fetch fails instead."""
    cache_root = tmp_path / 'cache'
    base_url, new = _stale_archive_tree(http_server, cache_root)
    monkeypatch.setenv('FWL_DATA_CACHE', str(cache_root))
    data_root = tmp_path / 'data'
    with pytest.raises(OfflineDataError):
        _archive_fetcher(base_url, new, data_root, 'tar').fetch_all(offline=True)
    assert not (data_root / VERSIONED / 'm0p1.txt').exists()


def test_archive_offline_serves_extracted_tree_and_errors_when_absent(http_server, tmp_path):
    """Offline mode returns an already-extracted dataset and errors when it is missing."""
    base_url, root = http_server
    registry = _serve_archive(root, 'tracks.tar', ARCHIVE_MEMBERS, 'tar')
    # Not yet extracted and offline -> a clear OfflineDataError, no download attempt.
    with pytest.raises(OfflineDataError):
        _archive_fetcher(base_url, registry, tmp_path, 'tar').fetch_all(offline=True)
    # Extract online, then a subsequent offline call returns the tree.
    _archive_fetcher(base_url, registry, tmp_path, 'tar').fetch_all()
    paths = _archive_fetcher(base_url, registry, tmp_path, 'tar').fetch_all(offline=True)
    assert (tmp_path / VERSIONED / 'm0p1.txt') in paths


def test_corrupt_archive_fails_and_extracts_nothing(http_server, tmp_path, monkeypatch):
    """When every mirror fails the archive download, nothing is extracted.

    pooch.retrieve is stubbed to fail (as a checksum mismatch would) for every
    mirror, so the test is hermetic (no fall-through to the real doi.org
    resolver) and exercises the exhausted-mirrors path for an archive.
    """
    base_url, root = http_server
    registry = _serve_archive(root, 'tracks.tar', ARCHIVE_MEMBERS, 'tar')

    def boom(*args, **kwargs):
        raise ValueError('hash of downloaded file does not match the known hash')

    monkeypatch.setattr('pooch.retrieve', boom)
    fetcher = _archive_fetcher(base_url, registry, tmp_path, 'tar')
    with pytest.raises(DownloadError):
        fetcher.fetch_all()
    assert not (tmp_path / VERSIONED).exists()


def test_archive_heals_a_deleted_member_on_refetch(http_server, tmp_path):
    """A member deleted from the extracted tree is restored on the next fetch.

    The stamp records the member names, so a missing member fails the intact
    check and the archive is re-extracted rather than served incomplete.
    """
    base_url, root = http_server
    registry = _serve_archive(root, 'tracks.tar', ARCHIVE_MEMBERS, 'tar')
    _archive_fetcher(base_url, registry, tmp_path, 'tar').fetch_all()
    victim = tmp_path / VERSIONED / 'nested' / 'm1p0.txt'
    victim.unlink()
    assert not victim.exists()

    paths = _archive_fetcher(base_url, registry, tmp_path, 'tar').fetch_all()
    # The deleted member is back, restored from a re-extraction (not served short).
    assert victim.read_bytes() == b'1.0\n'
    assert victim in paths


def test_a_plain_stamp_does_not_pass_for_an_extracted_tree(http_server, tmp_path):
    """A deposit fetched whole, then declared an archive, is extracted.

    The stamp a per-file fetch leaves behind describes the same record id, so
    only the recorded archive kind tells the two fetches apart.
    """
    base_url, root = http_server
    registry = _serve_archive(root, 'tracks.tar', ARCHIVE_MEMBERS, 'tar')
    plain = create_fetcher(
        subdir=SUBDIR, registry=registry, base_urls=[base_url], zenodo=ZENODO, data_root=tmp_path
    )
    plain.fetch_all()
    version_dir = tmp_path / VERSIONED
    assert (version_dir / 'tracks.tar').is_file(), 'the plain fetch keeps the archive'

    paths = _archive_fetcher(base_url, registry, tmp_path, 'tar').fetch_all()

    assert sorted(p.relative_to(version_dir).as_posix() for p in paths) == [
        'm0p1.txt',
        'nested/m1p0.txt',
    ]
    # The archive is gone and the tree is in its place, so the second fetch did
    # the extraction rather than trusting the stamp of the first.
    assert not (version_dir / 'tracks.tar').exists()


def test_a_stamp_from_a_different_archive_kind_is_not_intact(http_server, tmp_path):
    """Switching the declared archive kind re-extracts rather than serving the old tree.

    Both spellings of the deposit carry the same member names, so only the kind
    recorded in the stamp distinguishes the tree already on disk from the one
    the manifest now asks for.
    """
    base_url, root = http_server
    zip_members = (('m0p1.txt', b'from the zip\n'),)
    tar_members = (('m0p1.txt', b'from the tar\n'),)
    zip_registry = _serve_archive(root, 'tracks.zip', zip_members, 'zip')
    tar_registry = _serve_archive(root, 'tracks.tar', tar_members, 'tar')
    _archive_fetcher(base_url, zip_registry, tmp_path, 'zip').fetch_all()
    member = tmp_path / VERSIONED / 'm0p1.txt'
    assert member.read_bytes() == b'from the zip\n'

    paths = _archive_fetcher(base_url, tar_registry, tmp_path, 'tar').fetch_all()

    assert member.read_bytes() == b'from the tar\n'
    assert paths == [member]


def test_a_stamp_recording_no_members_is_not_intact(http_server, tmp_path):
    """An empty member list describes no tree, so it cannot mark one complete."""
    base_url, root = http_server
    registry = _serve_archive(root, 'tracks.tar', ARCHIVE_MEMBERS, 'tar')
    _archive_fetcher(base_url, registry, tmp_path, 'tar').fetch_all()
    version_dir = tmp_path / VERSIONED
    stamp_path = version_dir / '.fwl-io.json'
    record = json.loads(stamp_path.read_text())
    record['members'] = []
    stamp_path.write_text(json.dumps(record))
    for member in ('m0p1.txt', 'nested/m1p0.txt'):
        (version_dir / member).unlink()

    paths = _archive_fetcher(base_url, registry, tmp_path, 'tar').fetch_all()

    assert len(paths) == 2, 'the emptied tree is re-extracted, not reported complete'
    assert (version_dir / 'm0p1.txt').read_bytes() == b'0.1\n'


def test_archive_member_named_like_the_stamp_belongs_to_the_dataset(http_server, tmp_path):
    """Only the stamp at the top of the version directory is fwl-io's own."""
    base_url, root = http_server
    members = (('m0p1.txt', b'0.1\n'), ('nested/.fwl-io.json', b'{"deposit": true}\n'))
    registry = _serve_archive(root, 'tracks.tar', members, 'tar')

    paths = _archive_fetcher(base_url, registry, tmp_path, 'tar').fetch_all()

    version_dir = tmp_path / VERSIONED
    assert sorted(p.relative_to(version_dir).as_posix() for p in paths) == [
        'm0p1.txt',
        'nested/.fwl-io.json',
    ]
    # The member keeps the deposit's content, and the stamp is written beside it.
    assert (version_dir / 'nested' / '.fwl-io.json').read_bytes() == b'{"deposit": true}\n'
    assert 'record_id' in json.loads((version_dir / '.fwl-io.json').read_text())


def test_shared_cache_serves_an_archive_dataset_offline(http_server, tmp_path, monkeypatch):
    """A cluster node with a populated cache needs no network for an archive."""
    base_url, root = http_server
    registry = _serve_archive(root, 'tracks.tar', ARCHIVE_MEMBERS, 'tar')
    cache_root = tmp_path / 'shared_cache'
    _archive_fetcher(base_url, registry, cache_root, 'tar').fetch_all()
    assert not (cache_root / VERSIONED / 'tracks.tar').exists(), 'the cache holds the tree'

    data_root = tmp_path / 'private'
    monkeypatch.setenv('FWL_DATA_CACHE', str(cache_root))
    fetcher = create_fetcher(
        subdir=SUBDIR,
        registry=registry,
        base_urls=['http://127.0.0.1:1/'],
        zenodo=ZENODO,
        data_root=data_root,
        extract='tar',
    )

    paths = fetcher.fetch_all(offline=True)

    version_dir = data_root / VERSIONED
    assert sorted(p.relative_to(version_dir).as_posix() for p in paths) == [
        'm0p1.txt',
        'nested/m1p0.txt',
    ]
    # Discrimination: the copy is attributed to the cache, not to a mirror, and
    # the same call without the cache is refused offline.
    assert fetcher.provenance()[0]['source'] == f'cache:{cache_root}'
    monkeypatch.delenv('FWL_DATA_CACHE')
    with pytest.raises(OfflineDataError):
        _archive_fetcher(base_url, registry, tmp_path / 'other', 'tar').fetch_all(offline=True)


@pytest.mark.parametrize(
    'stamp_body',
    ['[1, 2, 3]', 'null', '42', '"a string"'],
    ids=['a-json-list', 'json-null', 'a-json-number', 'a-json-string'],
)
def test_a_stamp_that_is_not_an_object_is_healed_not_raised(
    http_server, tmp_path, stamp_body, monkeypatch
):
    """A stamp holding valid JSON that is not an object is rewritten, not fatal.

    Truncating or hand-editing the file is how it happens, and the result still
    parses. Every reader has to treat it as a stamp that says nothing: the fetch
    re-downloads and writes a good one, rather than failing the dataset with an
    error about the shape of a provenance file.
    """
    base_url, root = http_server
    registry = _serve_archive(root, 'tracks.tar', ARCHIVE_MEMBERS, 'tar')
    version_dir = tmp_path / VERSIONED
    version_dir.mkdir(parents=True)
    (version_dir / '.fwl-io.json').write_text(stamp_body)

    paths = _archive_fetcher(base_url, registry, tmp_path, 'tar').fetch_all()

    assert sorted(p.name for p in paths) == ['m0p1.txt', 'm1p0.txt']
    healed = json.loads((version_dir / '.fwl-io.json').read_text())
    assert healed['record_id'] == RECID, 'the unusable stamp is replaced by a real one'
    assert healed['members'] == ['m0p1.txt', 'nested/m1p0.txt']

    # Discrimination: the members are all on disk now, so only the stamp can
    # make the dataset unservable. Pointing this at an empty root instead would
    # raise the same error whatever the stamp reader did.
    (version_dir / '.fwl-io.json').write_text(stamp_body)
    assert (version_dir / 'm0p1.txt').is_file(), 'the tree must be intact, or this proves nothing'
    with pytest.raises(OfflineDataError):
        _archive_fetcher(base_url, registry, tmp_path, 'tar').fetch_all(offline=True)


def test_an_archive_rebuild_takes_the_lock_and_an_intact_tree_does_not(
    http_server, tmp_path, monkeypatch
):
    """Rebuilding is serialised per dataset; serving an intact tree is not.

    A rebuild replaces the whole version directory, so two processes doing it
    at once would move a tree out from under each other. The second half is
    what keeps that from costing anything: the common case, where the data is
    already there, must not queue behind a lock.
    """
    from filelock import FileLock

    taken = []
    acquire = FileLock.acquire

    def spy(self, *args, **kwargs):
        taken.append(self.lock_file)
        return acquire(self, *args, **kwargs)

    monkeypatch.setattr(FileLock, 'acquire', spy)
    base_url, root = http_server
    registry = _serve_archive(root, 'tracks.tar', ARCHIVE_MEMBERS, 'tar')

    _archive_fetcher(base_url, registry, tmp_path, 'tar').fetch_all()
    assert len(taken) == 1, 'the rebuild has to be serialised'

    taken.clear()
    paths = _archive_fetcher(base_url, registry, tmp_path, 'tar').fetch_all()
    assert sorted(p.name for p in paths) == ['m0p1.txt', 'm1p0.txt']
    assert taken == [], 'an intact tree is served without waiting for anything'


def test_a_rebuild_rechecks_the_tree_under_the_lock(http_server, tmp_path, monkeypatch):
    """Whoever waited for the lock serves what the winner built, not a second copy.

    Without the re-check, every process queued behind a rebuild would redo it
    in turn, which is the thundering herd the lock exists to stop rather than
    merely stagger.
    """
    import shutil
    from contextlib import contextmanager

    base_url, root = http_server
    registry = _serve_archive(root, 'tracks.tar', ARCHIVE_MEMBERS, 'tar')
    _archive_fetcher(base_url, registry, tmp_path, 'tar').fetch_all()
    built = tmp_path / VERSIONED

    # A mirror that cannot answer, so anything but the re-check fails loudly.
    fetcher = _archive_fetcher('http://127.0.0.1:1/', registry, tmp_path / 'other', 'tar')

    @contextmanager
    def another_process_finishes_first(fname, target):
        shutil.copytree(built, fetcher.target_dir)
        yield

    monkeypatch.setattr(fetcher, '_fetch_lock', another_process_finishes_first)
    paths = fetcher.fetch_all(offline=True)

    assert sorted(p.name for p in paths) == ['m0p1.txt', 'm1p0.txt']
    assert fetcher.provenance()[0]['source'] == 'local', 'it served the tree, it did not rebuild'


def test_an_archive_fetch_proceeds_when_the_lock_manager_is_unavailable(
    http_server, tmp_path, monkeypatch
):
    """A filesystem without a working lock manager still fetches an archive.

    The lock never carries correctness, only politeness towards the mirrors,
    so an ENOLCK mount degrades to an unguarded fetch exactly as the per-file
    path does rather than failing the dataset.
    """
    from filelock import FileLock

    def enolck(self, *args, **kwargs):
        raise OSError(37, 'No locks available')

    monkeypatch.setattr(FileLock, 'acquire', enolck)
    base_url, root = http_server
    registry = _serve_archive(root, 'tracks.tar', ARCHIVE_MEMBERS, 'tar')

    paths = _archive_fetcher(base_url, registry, tmp_path, 'tar').fetch_all()

    assert sorted(p.name for p in paths) == ['m0p1.txt', 'm1p0.txt']
    assert (tmp_path / VERSIONED / '.fwl-io.json').is_file(), 'the stamp is still written'


def test_a_stamp_at_an_unknown_schema_costs_a_refetch_and_says_so(http_server, tmp_path, caplog):
    """An unreadable schema means the whole dataset comes down again, loudly.

    This is the price of refusing to read a stamp written to rules this
    version does not know, and it is the right price: the alternative is
    reading fields whose meaning may have changed. It is worth naming in the
    log because two versions sharing one data root will pay it on every run,
    and a nightly job redownloading the same tree gives no other clue why.
    """
    base_url, root = http_server
    registry = _serve_archive(root, 'tracks.tar', ARCHIVE_MEMBERS, 'tar')
    _archive_fetcher(base_url, registry, tmp_path, 'tar').fetch_all()
    version_dir = tmp_path / VERSIONED
    stamp_path = version_dir / '.fwl-io.json'
    record = json.loads(stamp_path.read_text())
    assert record['schema'] == 1, 'the fixture must start from a stamp this version wrote'

    # A later version stamps the same intact tree to rules this one lacks.
    stamp_path.write_text(json.dumps(dict(record, schema=2, added_later='meaning-changed')))
    with caplog.at_level(logging.WARNING, logger='fwl.fwl_io.fetch'):
        paths = _archive_fetcher(base_url, registry, tmp_path, 'tar').fetch_all()

    assert sorted(p.name for p in paths) == ['m0p1.txt', 'm1p0.txt']
    healed = json.loads(stamp_path.read_text())
    assert healed['schema'] == 1, 'the tree is restamped to the schema this version writes'
    assert 'added_later' not in healed, 'the unreadable stamp is replaced, not edited'
    assert any('schema 2' in r.getMessage() for r in caplog.records), (
        'the refetch has to name the schema that caused it'
    )

    # Discrimination: with the stamp left alone the same call serves locally,
    # so the refetch above is the schema and not the fetch path in general.
    offline = _archive_fetcher('http://127.0.0.1:1/', registry, tmp_path, 'tar')
    assert sorted(p.name for p in offline.fetch_all(offline=True)) == ['m0p1.txt', 'm1p0.txt']


def test_a_cache_stamp_naming_members_outside_the_cache_is_refused(
    http_server, tmp_path, monkeypatch
):
    """A shared-cache stamp gets the same suspicion as a local one.

    The cache is group-writable by design, so its stamp is no more trustworthy
    than the dataset's own. A stamp whose members resolve outside the cached
    directory describes no tree there, and the copy has to be refused rather
    than accepted because some file somewhere answered to the name.
    """
    base_url, root = http_server
    registry = _serve_archive(root, 'tracks.tar', ARCHIVE_MEMBERS, 'tar')
    cache_root = tmp_path / 'shared_cache'
    _archive_fetcher(base_url, registry, cache_root, 'tar').fetch_all()
    cached_stamp = cache_root / VERSIONED / '.fwl-io.json'
    record = json.loads(cached_stamp.read_text())
    outside = tmp_path / 'planted.txt'
    outside.write_bytes(b'not part of the cached tree\n')

    monkeypatch.setenv('FWL_DATA_CACHE', str(cache_root))
    tampered = dict(record, members=['../../../../planted.txt'])
    cached_stamp.write_text(json.dumps(tampered))
    with pytest.raises(OfflineDataError):
        _archive_fetcher('http://127.0.0.1:1/', registry, tmp_path / 'a', 'tar').fetch_all(
            offline=True
        )

    # A cache stamp that is malformed rather than tampered is refused the same
    # way, by the reader both trees share, rather than raising out of the copy.
    cached_stamp.write_text('[1, 2, 3]')
    with pytest.raises(OfflineDataError):
        _archive_fetcher('http://127.0.0.1:1/', registry, tmp_path / 'c', 'tar').fetch_all(
            offline=True
        )

    # Discrimination: the same cache with its real member list does serve, so
    # the refusal above is the escaping name and not a broken fixture.
    cached_stamp.write_text(json.dumps(record))
    paths = _archive_fetcher('http://127.0.0.1:1/', registry, tmp_path / 'b', 'tar').fetch_all(
        offline=True
    )
    assert sorted(p.name for p in paths) == ['m0p1.txt', 'm1p0.txt']
    assert outside.is_file(), 'the refused name is read only, never touched'


def test_archive_extracts_a_top_level_directory_member(http_server, tmp_path):
    """A tar whose members sit under a top-level directory keeps that structure.

    This is the common real-Zenodo layout (files inside one wrapping folder).
    """
    base_url, root = http_server
    members = [('grid/t0.txt', b'0\n'), ('grid/sub/t1.txt', b'1\n')]
    registry = _serve_archive(root, 'grid.tar', members, 'tar')
    paths = _archive_fetcher(base_url, registry, tmp_path, 'tar').fetch_all()
    version_dir = tmp_path / VERSIONED
    got = sorted(p.relative_to(version_dir).as_posix() for p in paths)
    assert got == ['grid/sub/t1.txt', 'grid/t0.txt']
    assert (version_dir / 'grid' / 't0.txt').read_bytes() == b'0\n'


@pytest.mark.unit
def test_extract_requires_a_zenodo_pin(tmp_path):
    """An archive dataset without a Zenodo pin is refused at construction."""
    with pytest.raises(ValueError, match='requires a Zenodo version DOI'):
        create_fetcher(
            subdir=SUBDIR,
            registry={'a.tar': 'sha256:aaa'},
            base_urls=['http://unused/'],
            data_root=tmp_path,
            extract='tar',
        )


def test_malicious_archive_aborts_with_no_dataset_and_clean_staging(http_server, tmp_path):
    """A traversing member aborts extraction, leaving no dataset dir and clean staging."""
    from fwl_io.archive import ArchiveError

    base_url, root = http_server
    registry = _serve_archive(
        root, 'evil.tar', [('ok.txt', b'ok\n'), ('../evil.txt', b'PWNED\n')], 'tar'
    )
    fetcher = _archive_fetcher(base_url, registry, tmp_path, 'tar')
    with pytest.raises(ArchiveError, match='escapes the destination'):
        fetcher.fetch_all()
    # Aborted before placement: the version dir was never created and the staged
    # work directory was cleaned up, so no half-populated tree is left behind.
    assert not (tmp_path / VERSIONED).exists()
    assert not any((tmp_path / '.fwl-io-staging').iterdir())


@pytest.mark.unit
def test_extract_with_multi_file_registry_rejected(tmp_path):
    """An archive dataset must list exactly one archive; two entries is a config error."""
    with pytest.raises(ValueError, match='exactly one archive'):
        create_fetcher(
            subdir=SUBDIR,
            registry={'a.tar': 'sha256:aaa', 'b.tar': 'sha256:bbb'},
            base_urls=['http://unused/'],
            zenodo=ZENODO,
            data_root=tmp_path,
            extract='tar',
        )


@pytest.mark.unit
def test_extract_unknown_kind_rejected(tmp_path):
    """An unknown extract kind fails at construction, listing the valid kinds."""
    with pytest.raises(ValueError, match='unknown extract kind'):
        create_fetcher(
            subdir=SUBDIR,
            registry={'a.rar': 'sha256:aaa'},
            base_urls=['http://unused/'],
            zenodo=ZENODO,
            data_root=tmp_path,
            extract='rar',
        )


@pytest.mark.unit
def test_transient_failure_is_retried_then_succeeds(tmp_path, monkeypatch):
    """A read timeout on the first attempt is retried and the fetch then succeeds.

    The stubbed download fails once with a transient timeout, so the retry loop
    must call pooch a second time (where it serves the file) rather than failing
    the fetch, sleeping once on the backoff schedule between the two attempts.
    """
    monkeypatch.setattr('fwl_io.fetch._RETRY_BACKOFF_S', (0.01, 0.01))
    sleeps: list[float] = []
    monkeypatch.setattr('time.sleep', lambda s: sleeps.append(s))

    calls = {'n': 0}

    def flaky(*args, **kwargs):
        calls['n'] += 1
        if calls['n'] == 1:
            raise requests.exceptions.ReadTimeout('read timed out')
        served = Path(kwargs['path']) / kwargs['fname']
        served.write_bytes(b'payload\n')
        return str(served)

    monkeypatch.setattr('pooch.retrieve', flaky)
    fetcher = create_fetcher(
        subdir=SUBDIR,
        registry={'alpha.dat': 'sha256:' + '0' * 64},
        base_urls=['http://unused/'],
        data_root=tmp_path,
    )
    path = fetcher.fetch('alpha.dat')
    assert path.read_bytes() == b'payload\n'
    assert calls['n'] == 2, 'exactly one retry after the transient failure'
    # One wait, not zero (no retry) and not two (an extra attempt); the second
    # attempt succeeds so the schedule is not consumed further.
    assert sleeps == [0.01]


@pytest.mark.unit
def test_permanent_failure_is_not_retried(tmp_path, monkeypatch):
    """A checksum mismatch fails at once without consuming the retry budget.

    A permanent failure re-fails identically on a retry, so the loop must not
    sleep or re-attempt; with a non-empty schedule available it still surfaces
    as a DownloadError after a single call.
    """
    monkeypatch.setattr('fwl_io.fetch._RETRY_BACKOFF_S', (0.01, 0.01, 0.01))
    sleeps: list[float] = []
    monkeypatch.setattr('time.sleep', lambda s: sleeps.append(s))

    calls = {'n': 0}

    def permanent(*args, **kwargs):
        calls['n'] += 1
        raise ValueError('hash of downloaded file does not match the known hash')

    monkeypatch.setattr('pooch.retrieve', permanent)
    fetcher = create_fetcher(
        subdir=SUBDIR,
        registry={'alpha.dat': 'sha256:' + '0' * 64},
        base_urls=['http://unused/'],
        data_root=tmp_path,
    )
    with pytest.raises(DownloadError, match='alpha.dat'):
        fetcher.fetch('alpha.dat')
    assert calls['n'] == 1, 'a checksum mismatch is not retried'
    assert sleeps == [], 'no backoff wait for a permanent failure'


@pytest.mark.unit
def test_transient_failure_exhausts_schedule_then_raises(tmp_path, monkeypatch):
    """A mirror that times out on every attempt fails after the whole schedule.

    With two backoff entries the loop makes three attempts and sleeps twice,
    then raises DownloadError; a persistently unreachable mirror is retried a
    bounded number of times, never forever.
    """
    monkeypatch.setattr('fwl_io.fetch._RETRY_BACKOFF_S', (0.01, 0.02))
    sleeps: list[float] = []
    monkeypatch.setattr('time.sleep', lambda s: sleeps.append(s))

    calls = {'n': 0}

    def always_timeout(*args, **kwargs):
        calls['n'] += 1
        raise requests.exceptions.ConnectTimeout('connect timed out')

    monkeypatch.setattr('pooch.retrieve', always_timeout)
    fetcher = create_fetcher(
        subdir=SUBDIR,
        registry={'alpha.dat': 'sha256:' + '0' * 64},
        base_urls=['http://unused/'],
        data_root=tmp_path,
    )
    with pytest.raises(DownloadError):
        fetcher.fetch('alpha.dat')
    assert calls['n'] == 3, 'two backoff entries means three attempts'
    assert sleeps == [0.01, 0.02], 'one wait per retry, in schedule order'


@pytest.mark.unit
def test_downloader_carries_explicit_timeout(tmp_path):
    """Both mirror kinds build a downloader with the bounded request timeout.

    A stalled socket must fail in bounded time on the DOI and the direct-URL
    path alike, so neither may inherit pooch's downloader-specific default, and
    the two mirror kinds must resolve to their distinct downloader classes.
    """
    from fwl_io.fetch import _DOWNLOAD_TIMEOUT_S

    fetcher = create_fetcher(
        subdir=SUBDIR,
        registry={'a.dat': 'sha256:aaa'},
        base_urls=['http://example.invalid/'],
        zenodo=ZENODO,
        data_root=tmp_path,
    )
    http_dl = fetcher._downloader('http://example.invalid/')
    doi_dl = fetcher._downloader(f'doi:{ZENODO}/')
    assert http_dl.kwargs.get('timeout') == _DOWNLOAD_TIMEOUT_S
    assert doi_dl.timeout == _DOWNLOAD_TIMEOUT_S
    assert type(http_dl).__name__ == 'HTTPDownloader'
    assert type(doi_dl).__name__ == 'DOIDownloader'


def test_downloader_carries_progress_flag(tmp_path, monkeypatch):
    """The ``progress`` setting reaches pooch's ``progressbar`` on both mirror kinds.

    The DOI downloader defers its tqdm check, so ``progress=True`` sets its
    ``progressbar`` without tqdm present. The HTTP downloader checks tqdm at
    construction, so the test supplies a stand-in through pooch's module binding
    to reach the same assertion where the optional dependency is not installed.
    """
    import pooch.downloaders

    monkeypatch.setattr(pooch.downloaders, 'tqdm', object())
    on = create_fetcher(
        subdir=SUBDIR,
        registry={'a.dat': 'sha256:aaa'},
        base_urls=['http://example.invalid/'],
        zenodo=ZENODO,
        data_root=tmp_path,
        progress=True,
    )
    assert on._downloader('http://example.invalid/').progressbar is True
    assert on._downloader(f'doi:{ZENODO}/').progressbar is True

    off = create_fetcher(
        subdir=SUBDIR,
        registry={'a.dat': 'sha256:aaa'},
        base_urls=['http://example.invalid/'],
        zenodo=ZENODO,
        data_root=tmp_path,
        progress=False,
    )
    assert off._downloader('http://example.invalid/').progressbar is False
    assert off._downloader(f'doi:{ZENODO}/').progressbar is False


def test_downloader_drops_progress_when_tqdm_absent(tmp_path, monkeypatch):
    """A fetch with ``progress=True`` builds a bar-less downloader when tqdm is gone.

    pooch's HTTP downloader raises at construction when ``progressbar=True`` and
    tqdm is not importable, which would abort a download over a cosmetic bar.
    With tqdm removed through pooch's module binding, both mirror kinds must
    still build, with ``progressbar`` forced off.
    """
    import pooch.downloaders

    monkeypatch.setattr(pooch.downloaders, 'tqdm', None)
    fetcher = create_fetcher(
        subdir=SUBDIR,
        registry={'a.dat': 'sha256:aaa'},
        base_urls=['http://example.invalid/'],
        zenodo=ZENODO,
        data_root=tmp_path,
        progress=True,
    )
    assert fetcher._downloader('http://example.invalid/').progressbar is False
    assert fetcher._downloader(f'doi:{ZENODO}/').progressbar is False


def test_downloader_drops_progress_without_stderr(tmp_path, monkeypatch):
    """With tqdm present but no ``sys.stderr``, both downloaders are built bar-less.

    tqdm draws on stderr, so a bar requested there would fail once pooch starts
    the download instead of degrading.
    """
    import pooch.downloaders

    monkeypatch.setattr(pooch.downloaders, 'tqdm', object())
    monkeypatch.setattr('sys.stderr', None)
    fetcher = create_fetcher(
        subdir=SUBDIR,
        registry={'a.dat': 'sha256:aaa'},
        base_urls=['http://example.invalid/'],
        zenodo=ZENODO,
        data_root=tmp_path,
        progress=True,
    )
    assert fetcher._downloader('http://example.invalid/').progressbar is False
    assert fetcher._downloader(f'doi:{ZENODO}/').progressbar is False


def test_downloader_drops_progress_when_pooch_binding_missing(tmp_path, monkeypatch):
    """A pooch without its private ``tqdm`` binding degrades to no bar, not an error."""
    import pooch.downloaders

    monkeypatch.delattr(pooch.downloaders, 'tqdm', raising=False)
    fetcher = create_fetcher(
        subdir=SUBDIR,
        registry={'a.dat': 'sha256:aaa'},
        base_urls=['http://example.invalid/'],
        zenodo=ZENODO,
        data_root=tmp_path,
        progress=True,
    )
    assert not hasattr(pooch.downloaders, 'tqdm')
    assert fetcher._downloader('http://example.invalid/').progressbar is False
    assert fetcher._downloader(f'doi:{ZENODO}/').progressbar is False


def test_fetch_with_progress_runs_through_real_tqdm(sample_files, tmp_path, capsys):
    """A download with ``progress=True`` completes through the installed tqdm.

    The other progress tests substitute pooch's tqdm binding; this one draws the
    real bar against the local server, so it skips where the ``progress`` extra
    is absent.
    """
    pytest.importorskip('tqdm')
    base_url, registry = sample_files
    fetcher = _fetcher(base_url, registry, tmp_path, progress=True)
    assert fetcher._downloader(base_url).progressbar is True
    path = fetcher.fetch('alpha.dat')
    assert path.read_bytes() == b'0.1 0.2 0.3\n'
    assert '100%' in capsys.readouterr().err


def test_real_server_503_then_200_is_retried_and_served(tmp_path, monkeypatch):
    """A mirror answering 503 once, then 200, is retried through the real stack.

    This exercises pooch and requests rather than a stubbed retrieve, proving a
    5xx from a real socket is classified transient and the second attempt is
    served with the correct bytes.
    """
    import hashlib
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    payload = b'0.5 0.6 0.7\n'
    state = {'hits': 0}

    class _FlakyHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # noqa: D102 -- silence request logging
            pass

        def do_GET(self):  # noqa: N802 -- http.server dispatch name
            state['hits'] += 1
            if state['hits'] == 1:
                self.send_response(503)
                self.end_headers()
                self.wfile.write(b'busy')
                return
            self.send_response(200)
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(('127.0.0.1', 0), _FlakyHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    base_url = f'http://{host}:{port}/'
    try:
        monkeypatch.setattr('fwl_io.fetch._RETRY_BACKOFF_S', (0.01,))
        monkeypatch.setattr('time.sleep', lambda s: None)
        registry = {'gamma.dat': 'sha256:' + hashlib.sha256(payload).hexdigest()}
        fetcher = _fetcher(base_url, registry, tmp_path)
        path = fetcher.fetch('gamma.dat')
        assert path.read_bytes() == payload
        assert state['hits'] == 2, 'one 503 then one served response'
    finally:
        server.shutdown()
        thread.join(timeout=5)


@pytest.mark.unit
def test_mid_stream_drop_is_retried_then_succeeds(tmp_path, monkeypatch):
    """A connection dropped mid-download is transient and is retried.

    requests surfaces a stream truncated part-way through as ChunkedEncodingError,
    which is not a Timeout or ConnectionError subclass and carries no response; it
    must still be retried, matching the documented "dropped connection" contract,
    rather than treated as a permanent failure.
    """
    monkeypatch.setattr('fwl_io.fetch._RETRY_BACKOFF_S', (0.01,))
    sleeps: list[float] = []
    monkeypatch.setattr('time.sleep', lambda s: sleeps.append(s))

    calls = {'n': 0}

    def flaky(*args, **kwargs):
        calls['n'] += 1
        if calls['n'] == 1:
            raise requests.exceptions.ChunkedEncodingError('Connection broken: IncompleteRead')
        served = Path(kwargs['path']) / kwargs['fname']
        served.write_bytes(b'payload\n')
        return str(served)

    monkeypatch.setattr('pooch.retrieve', flaky)
    fetcher = create_fetcher(
        subdir=SUBDIR,
        registry={'alpha.dat': 'sha256:' + '0' * 64},
        base_urls=['http://unused/'],
        data_root=tmp_path,
    )
    assert fetcher.fetch('alpha.dat').read_bytes() == b'payload\n'
    assert calls['n'] == 2, 'the mid-stream drop is retried, not abandoned'
    assert sleeps == [0.01]


@pytest.mark.unit
def test_http_404_is_permanent_and_not_retried(tmp_path, monkeypatch):
    """A 404 is a permanent HTTP error and consumes no retry budget.

    This exercises the status branch of the classifier (a real HTTPError carrying
    a 404 response), distinct from the checksum-mismatch ValueError path, so a
    regression that widened retry to 4xx would be caught here.
    """
    monkeypatch.setattr('fwl_io.fetch._RETRY_BACKOFF_S', (0.01, 0.01, 0.01))
    sleeps: list[float] = []
    monkeypatch.setattr('time.sleep', lambda s: sleeps.append(s))

    calls = {'n': 0}

    def not_found(*args, **kwargs):
        calls['n'] += 1
        response = requests.Response()
        response.status_code = 404
        raise requests.exceptions.HTTPError('404 Client Error', response=response)

    monkeypatch.setattr('pooch.retrieve', not_found)
    fetcher = create_fetcher(
        subdir=SUBDIR,
        registry={'alpha.dat': 'sha256:' + '0' * 64},
        base_urls=['http://unused/'],
        data_root=tmp_path,
    )
    with pytest.raises(DownloadError, match='alpha.dat'):
        fetcher.fetch('alpha.dat')
    assert calls['n'] == 1, 'a 404 is not retried'
    assert sleeps == [], 'no backoff wait for a 404'


def test_healthy_mirror_used_without_waiting_out_backoff(
    sample_files, tmp_path, dead_url, monkeypatch
):
    """A transient failure on the first mirror falls over at once, not after backoff.

    With the full production schedule installed and time.sleep recorded, a dead
    first mirror must hand off to the healthy second mirror within the first
    round, so no backoff wait is spent; per-mirror retry would instead burn the
    whole 100 s schedule on the dead mirror before trying the second.
    """
    base_url, registry = sample_files
    monkeypatch.setattr('fwl_io.fetch._RETRY_BACKOFF_S', (10.0, 30.0, 60.0))
    sleeps: list[float] = []
    monkeypatch.setattr('time.sleep', lambda s: sleeps.append(s))

    fetcher = create_fetcher(
        subdir=SUBDIR,
        registry=registry,
        base_urls=[dead_url, base_url],
        data_root=tmp_path,
    )
    assert fetcher.fetch('beta.dat').read_bytes() == b'columns\n1 2\n3 4\n'
    assert sleeps == [], 'the healthy mirror is reached without waiting out the backoff'


def test_incomplete_read_from_real_server_is_retried_and_served(tmp_path, monkeypatch):
    """A real truncated response is classified transient through the pooch stack.

    The mirror declares more bytes than it sends on the first request, then closes
    the socket, forcing a real ChunkedEncodingError out of requests rather than a
    fabricated one; the retry then downloads the full, checksum-matching file.
    """
    import hashlib
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    payload = b'1.0 2.0 3.0 4.0\n'
    state = {'hits': 0}

    class _TruncatingHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # noqa: D102 -- silence request logging
            pass

        def do_GET(self):  # noqa: N802 -- http.server dispatch name
            state['hits'] += 1
            self.send_response(200)
            if state['hits'] == 1:
                # Promise more than we deliver, then drop the connection.
                self.send_header('Content-Length', str(len(payload) + 64))
                self.end_headers()
                self.wfile.write(payload)
                return
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(('127.0.0.1', 0), _TruncatingHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    base_url = f'http://{host}:{port}/'
    try:
        monkeypatch.setattr('fwl_io.fetch._RETRY_BACKOFF_S', (0.01,))
        monkeypatch.setattr('time.sleep', lambda s: None)
        registry = {'delta.dat': 'sha256:' + hashlib.sha256(payload).hexdigest()}
        fetcher = _fetcher(base_url, registry, tmp_path)
        assert fetcher.fetch('delta.dat').read_bytes() == payload
        assert state['hits'] == 2, 'one truncated response then one complete one'
    finally:
        server.shutdown()
        thread.join(timeout=5)


@pytest.mark.unit
def test_production_retry_and_timeout_constants():
    """Pin the shipped retry schedule and timeout independent of test overrides.

    Every other retry test monkeypatches ``_RETRY_BACKOFF_S`` to a fast local
    value that reverts on teardown, so nothing else asserts the production
    values; without this pin an edit that disabled retry or changed the timeout
    would pass the whole suite unnoticed.
    """
    from fwl_io.fetch import _DOWNLOAD_TIMEOUT_S, _RETRY_BACKOFF_S

    assert _RETRY_BACKOFF_S == (10.0, 30.0, 60.0)
    # (connect, read): a short connect budget fails a dead mirror fast, a longer
    # read budget tolerates a slow but live transfer.
    assert _DOWNLOAD_TIMEOUT_S == (10.0, 60.0)
    assert _DOWNLOAD_TIMEOUT_S[0] < _DOWNLOAD_TIMEOUT_S[1]


def _http_error(status: int) -> requests.exceptions.HTTPError:
    """An HTTPError carrying a response with the given status, as raise_for_status builds it."""
    response = requests.Response()
    response.status_code = status
    return requests.exceptions.HTTPError(str(status), response=response)


@pytest.mark.unit
@pytest.mark.parametrize('status', [408, 429, 500, 502, 503, 504, 520, 599])
def test_retryable_http_status_is_transient(status):
    """Every status in the retryable set is classified transient.

    Pinning the whole set (not just the 503 the real-server test exercises) means
    dropping 429 rate-limiting or a 5xx gateway error from the policy is caught
    here rather than silently making those failures permanent.
    """
    assert is_transient(_http_error(status)) is True


@pytest.mark.unit
@pytest.mark.parametrize('status', [400, 403, 404, 410, 501, 505])
def test_non_retryable_http_status_is_permanent(status):
    """A 4xx other than 408/429, and the permanent 5xx codes, are not retried.

    A regression widening the policy to blanket 4xx (retrying a 404) or to every
    5xx (retrying 501/505) would flip one of these and fail here.
    """
    assert is_transient(_http_error(status)) is False


@pytest.mark.unit
@pytest.mark.parametrize(
    'exc',
    [
        requests.exceptions.ReadTimeout('read timed out'),
        requests.exceptions.ConnectTimeout('connect timed out'),
        requests.exceptions.ConnectionError('connection refused'),
        requests.exceptions.SSLError('ssl read error'),
        requests.exceptions.ChunkedEncodingError('IncompleteRead'),
        requests.exceptions.ContentDecodingError('corrupt gzip body'),
        requests.exceptions.JSONDecodeError('metadata', '', 0),
        ConnectionResetError('reset by peer'),
        TimeoutError('timed out'),
    ],
)
def test_transport_and_metadata_errors_are_transient(exc):
    """Transport-level failures and a malformed DOI-metadata response are retried.

    The last case guards the DOI path: pooch resolves a Zenodo/Dataverse DOI
    through an API call that does not raise for status, so a 5xx there surfaces as
    a JSONDecodeError rather than an HTTPError and must still be treated transient.
    """
    assert is_transient(exc) is True


@pytest.mark.unit
def test_checksum_mismatch_and_responseless_http_error_are_permanent():
    """A checksum ValueError and a response-less HTTPError are not retried.

    pooch signals a hash mismatch with a plain ValueError, which must not be
    confused with the DOI-metadata JSONDecodeError (a ValueError subclass); and an
    HTTPError with no response carries no status to trust, so neither is retried.
    """
    assert is_transient(ValueError('hash of downloaded file does not match')) is False
    assert isinstance(requests.exceptions.JSONDecodeError('m', '', 0), ValueError)  # the trap
    assert is_transient(requests.exceptions.HTTPError('no response attached')) is False


@pytest.mark.unit
@pytest.mark.parametrize(
    'exc',
    [
        requests.exceptions.SSLError(ssl.SSLCertVerificationError(1, 'verify failed')),
        ssl.SSLCertVerificationError(1, 'verify failed'),
    ],
)
def test_a_certificate_failure_is_transient_unless_the_caller_retries_it(exc):
    """A certificate failure is transient by default and permanent with cert_is_transient=False,
    also when it is not wrapped in a requests error."""
    assert is_transient(exc) is True
    assert is_transient(exc, cert_is_transient=False) is False


@pytest.mark.unit
def test_a_certificate_failure_runs_the_retry_schedule(tmp_path, monkeypatch):
    """A download that fails its certificate check on every attempt is retried on the full
    schedule before the fetch gives up."""
    monkeypatch.setattr('fwl_io.fetch._RETRY_BACKOFF_S', (0.01, 0.02))
    sleeps: list[float] = []
    monkeypatch.setattr('time.sleep', sleeps.append)
    exc = requests.exceptions.SSLError(ssl.SSLCertVerificationError(1, 'verify failed'))
    monkeypatch.setattr('pooch.retrieve', Mock(side_effect=exc))
    fetcher = create_fetcher(
        subdir=SUBDIR,
        registry={'alpha.dat': 'sha256:' + '0' * 64},
        base_urls=['http://mirror/'],
        data_root=tmp_path,
    )
    with pytest.raises(DownloadError):
        fetcher.fetch('alpha.dat')
    assert sleeps == [0.01, 0.02]


@pytest.mark.unit
def test_round_with_a_transient_mirror_retries_despite_a_permanent_one(tmp_path, monkeypatch):
    """A round mixing one transient and one permanent mirror still retries.

    The retriable decision is OR-ed over every mirror tried in the round, so a
    transient failure on one mirror keeps the schedule alive even when another
    mirror in the same round fails permanently, and both mirrors are tried every
    round rather than the round being abandoned on the permanent one.
    """
    monkeypatch.setattr('fwl_io.fetch._RETRY_BACKOFF_S', (0.01, 0.02))
    sleeps: list[float] = []
    monkeypatch.setattr('time.sleep', lambda s: sleeps.append(s))

    calls = {'n': 0}

    def mixed(*args, **kwargs):
        calls['n'] += 1
        if 'transient/' in kwargs['url']:
            raise requests.exceptions.ConnectTimeout('connect timed out')
        raise ValueError('hash of downloaded file does not match the known hash')

    monkeypatch.setattr('pooch.retrieve', mixed)
    fetcher = create_fetcher(
        subdir=SUBDIR,
        registry={'alpha.dat': 'sha256:' + '0' * 64},
        base_urls=['http://transient/', 'http://permanent/'],
        data_root=tmp_path,
    )
    with pytest.raises(DownloadError):
        fetcher.fetch('alpha.dat')
    # Two mirrors across three rounds; a per-mirror-overwrite of retriable would
    # abandon after the permanent mirror and give calls == 2, sleeps == [].
    assert calls['n'] == 6, 'two mirrors tried across three rounds'
    assert sleeps == [0.01, 0.02], 'the transient mirror keeps the round retriable'


def test_is_fetched_needs_a_current_stamp_and_every_file(tmp_path, monkeypatch):
    """A plain dataset is fetched once fetch_all stamped it, while the stamp names this record
    and every registry name is a file."""
    monkeypatch.setenv('FWL_IO_OFFLINE', '1')  # the file is pre-seeded; no network
    data = b'data'
    fetcher = create_fetcher(
        subdir=SUBDIR,
        registry={'a.dat': 'sha256:' + hashlib.sha256(data).hexdigest()},
        zenodo=ZENODO,
        data_root=tmp_path,
    )
    fetcher.target_dir.mkdir(parents=True)
    (fetcher.target_dir / 'a.dat').write_bytes(data)
    assert not fetcher.is_fetched(), 'present, but no completed fetch'
    fetcher.fetch_all()
    assert fetcher.is_fetched()
    stamp_path = fetcher.target_dir / '.fwl-io.json'
    stamp = stamp_path.read_text()
    stamp_path.write_text(stamp.replace(f'"{fetcher.record_id}"', '"999"'))
    assert stamp_path.read_text() != stamp, 'the record id was rewritten'
    assert not fetcher.is_fetched(), 'a stamp of another record'
    stamp_path.write_text(stamp)
    (fetcher.target_dir / 'a.dat').unlink()
    (fetcher.target_dir / 'a.dat').mkdir()
    assert not fetcher.is_fetched(), 'a directory in place of a file'


def test_is_fetched_follows_the_extracted_tree_of_an_archive(http_server, tmp_path):
    """An archive dataset is fetched while every member its stamp records is present."""
    base_url, root = http_server
    registry = _serve_archive(root, 'tracks.tar', ARCHIVE_MEMBERS, 'tar')
    fetcher = _archive_fetcher(base_url, registry, tmp_path, 'tar')
    assert not fetcher.is_fetched()
    fetcher.fetch_all()
    assert fetcher.is_fetched()
    (tmp_path / VERSIONED / 'nested' / 'm1p0.txt').unlink()
    assert not fetcher.is_fetched()


@pytest.fixture
def mirrors(monkeypatch, tmp_path):
    """Serve checked bytes through pooch with a clock local to the fetch module."""
    import time
    from types import SimpleNamespace

    fake = SimpleNamespace(now=0, waits=[], calls=[], replies=[], body=b'data')
    fake.monotonic = lambda: fake.now
    fake.sleep = fake.waits.append
    fake.time = time.time
    monkeypatch.setattr('fwl_io.fetch.time', fake)

    def serve(url, output_file, pooch):
        """Return the next response, or a valid file without delay."""
        fake.calls.append(url.rsplit('/', 1)[0])
        delay, answer = fake.replies.pop(0) if fake.replies else (0, None)
        fake.now += delay
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, int):
            response = requests.Response()
            response.status_code = answer
            raise requests.HTTPError(response=response)
        Path(output_file).write_bytes(fake.body if answer is None else answer)

    monkeypatch.setattr('fwl_io.fetch.Fetcher._downloader', lambda self, mirror: serve)

    def make(key='demo', **kwargs):
        """Build a separate dataset that shares the same providers."""
        digest = hashlib.sha256(fake.body).hexdigest()
        return create_fetcher(
            subdir=key,
            data_root=tmp_path,
            registry=dict.fromkeys('abc', 'sha256:' + digest),
            **(kwargs or {'zenodo': ZENODO, 'dataverse': '10.34894/TEST'}),
        )

    fake.make = make
    return fake


PRIMARY = f'doi:{ZENODO}'
SECONDARY = 'doi:10.34894/TEST'


@pytest.mark.parametrize(
    'size,delay,switch', [(65536, 5, True), (65537, 20, False), (10, 4.99, False)]
)
def test_mirror_order_small_files(mirrors, caplog, size, delay, switch):
    """Only a slow small file changes the next choice, with one notice per pair."""
    mirrors.body = b'x' * size
    mirrors.replies = [(delay, None)]
    fetcher = mirrors.make()
    with caplog.at_level(logging.INFO):
        paths = fetcher.fetch_all()
        fetcher.fetch_all(offline=True)
    source = SECONDARY if switch else PRIMARY
    assert mirrors.calls == [PRIMARY, source, source]
    assert all(path.read_bytes() == mirrors.body for path in paths)
    assert fetcher.provenance()[1]['source'] == source + '/'
    assert caplog.text.count('Using DataverseNL because Zenodo was slow.') == int(switch)


@pytest.mark.parametrize(
    'failure',
    [requests.ReadTimeout(), requests.ConnectTimeout(), TimeoutError(), 429, 500, 501, 599],
)
def test_mirror_order_unavailable(mirrors, failure, caplog):
    """An unavailable provider goes last across records, even after a slow fallback."""
    mirrors.replies = [(0, failure), (10, None)]
    with caplog.at_level(logging.INFO):
        mirrors.make().fetch('a')
        mirrors.make('other', zenodo='10.5281/zenodo.123', dataverse='10.34894/B').fetch_all()
    assert mirrors.calls == [PRIMARY, SECONDARY] + ['doi:10.34894/B'] * 3
    assert mirrors.waits == []
    assert caplog.text.count('Using DataverseNL because Zenodo was unavailable.') == 1


@pytest.mark.parametrize('answer', [b'corrupt', 404, 408, requests.ConnectionError()])
def test_mirror_order_ignores_invalid_file(mirrors, answer):
    """A slow invalid response never counts as a successful slow download."""
    mirrors.replies = [(20, answer)]
    assert mirrors.make().fetch('a').read_bytes() == mirrors.body
    mirrors.make().fetch('b')
    assert mirrors.calls == [PRIMARY, SECONDARY, PRIMARY]
    assert mirrors.waits == []


def test_mirror_order_per_attempt_time(mirrors):
    """Time spent on a missing file must not count towards the next server's time."""
    mirrors.replies = [(8, 404), (1, None), (6, None)]
    paths = mirrors.make().fetch_all()
    assert all(path.read_bytes() == mirrors.body for path in paths)
    assert mirrors.calls == [PRIMARY, SECONDARY, PRIMARY, SECONDARY]


def test_mirror_order_both_slow(mirrors):
    """Equal ranks retain the declared order without a probe."""
    mirrors.replies = [(20, None)] * 3
    assert len(mirrors.make().fetch_all()) == 3
    assert mirrors.calls == [PRIMARY, SECONDARY, PRIMARY]


@pytest.mark.parametrize(
    'failure, rounds', [(requests.ReadTimeout(), 4), (429, 4), (501, 1), (b'bad', 1)]
)
def test_mirror_order_both_dead(mirrors, failure, rounds):
    """A source rank never changes the retry budget or permits corrupt placement."""
    mirrors.replies = [(0, failure)] * 8
    fetcher = mirrors.make()
    with pytest.raises(DownloadError):
        fetcher.fetch('a')
    assert mirrors.calls == [PRIMARY, SECONDARY] * rounds
    assert mirrors.waits == ([10, 30, 60] if rounds == 4 else [])
    assert not (fetcher.target_dir / 'a').exists()


def test_mirror_order_single_source_and_archive(mirrors, tmp_path):
    """A sole source remains usable and a later archive inherits its rank."""
    mirrors.replies = [(20, None)]
    mirrors.make(zenodo=ZENODO).fetch_all()
    assert mirrors.calls == [PRIMARY] * 3
    registry = _serve_archive(tmp_path, 'data.zip', ARCHIVE_MEMBERS, 'zip')
    mirrors.body = (tmp_path / 'data.zip').read_bytes()
    archive = create_fetcher(
        subdir='archive',
        registry=registry,
        data_root=tmp_path,
        zenodo=ZENODO,
        dataverse='10.34894/TEST',
        extract='zip',
    )
    assert len(archive.fetch_all()) == 2
    assert mirrors.calls == [PRIMARY] * 3 + [SECONDARY]


@pytest.mark.parametrize('scheme, port', [('http', 80), ('https', 443)])
@pytest.mark.parametrize('alternate', ['b.invalid', 'a.invalid:8443'])
def test_mirror_order_direct_urls(mirrors, caplog, alternate, scheme, port):
    """Use the origin across paths and omit credentials from the switch notice."""
    mirrors.replies = [(0, 503)]
    urls = [f'{scheme}://test:secret@a.invalid:{port}/one', f'{scheme}://{alternate}/data']
    with caplog.at_level(logging.INFO):
        mirrors.make(base_urls=urls).fetch('a')
        mirrors.make('next', base_urls=[f'{scheme}://a.invalid/two', urls[1]]).fetch('b')
    assert mirrors.calls == [*urls, urls[1]]
    notices = [r.message for r in caplog.records if r.message.startswith('Using ')]
    assert len(notices) == 1 and alternate in notices[0]
    assert 'secret' not in notices[0]


def test_mirror_order_distinguishes_schemes(mirrors):
    """A failure on HTTP leaves HTTPS available on the same host and port."""
    mirrors.replies = [(0, 503)]
    sources = ['http://a.invalid:8080', 'https://a.invalid:8080']
    paths = mirrors.make(base_urls=sources).fetch_all()
    assert all(path.read_bytes() == mirrors.body for path in paths)
    assert mirrors.calls == [*sources, sources[1], sources[1]]


def test_mirror_order_stream_timeout(mirrors):
    """Requests can wrap a read timeout while it streams a response body."""
    from urllib3.exceptions import ReadTimeoutError

    failure = requests.ConnectionError()
    failure.__context__ = ReadTimeoutError(None, None, 'read timeout')
    mirrors.replies = [(0, failure)]
    mirrors.make().fetch_all()
    assert mirrors.calls == [PRIMARY, SECONDARY, SECONDARY, SECONDARY]
    assert mirrors.waits == []


def test_mirror_order_alternate_fails(mirrors):
    """A bad copy on the preferred mirror still falls back to the slow primary."""
    mirrors.replies = [(10, None), (0, b'bad')]
    paths = mirrors.make().fetch_all()
    assert mirrors.calls == [PRIMARY, SECONDARY, PRIMARY, SECONDARY]
    assert all(path.read_bytes() == mirrors.body for path in paths)


def test_mirror_order_403_across_rounds(mirrors, caplog):
    """Retry only the second host when the first refused and the second timed out."""
    mirrors.replies = [(0, 403), (0, requests.Timeout())]
    assert mirrors.make().fetch('a').read_bytes() == mirrors.body
    assert mirrors.calls == [PRIMARY, SECONDARY, SECONDARY]
    assert mirrors.waits == [10]
    assert 'host refused' in caplog.text and 'temporary' in caplog.text


HOST = 'https://data.example.org'


@pytest.mark.parametrize(
    'names, replies, calls, waits',
    [
        ('ab', [403], 'ab', []),
        ('ab', [requests.Timeout(), 403], 'aba', [10]),
        ('aa', [requests.Timeout(), 403], 'aa', None),
        ('ab', [403, 403], 'ab', None),
    ],
    ids=['second address', 'retry the first', 'one address twice', 'both refused'],
)
def test_mirror_order_403_per_address(mirrors, names, replies, calls, waits):
    """HTTP 403 excludes one address of a host; with none left the fetch fails without a wait."""
    mirrors.replies = [(0, reply) for reply in replies]
    fetcher = mirrors.make(base_urls=[f'{HOST}/{name}' for name in names])
    if waits is None:
        with pytest.raises(DownloadError, match='host refused'):
            fetcher.fetch('a')
    else:
        assert fetcher.fetch('a').read_bytes() == mirrors.body
    assert mirrors.calls == [f'{HOST}/{name}' for name in calls]
    assert mirrors.waits == (waits or [])


def test_mirror_order_final_error_keeps_403(mirrors):
    """The error after the last round names the refusal of the first round and the timeouts."""
    mirrors.replies = [(0, 403)] + [(0, requests.Timeout('read timed out'))] * 4
    with pytest.raises(DownloadError) as failure:
        mirrors.make().fetch('a')
    assert mirrors.calls == [PRIMARY] + [SECONDARY] * 4
    assert mirrors.waits == [10, 30, 60]
    lines = str(failure.value).splitlines()[1:]
    assert [line.split(': ')[0] for line in lines] == [f'{PRIMARY}/', f'{SECONDARY}/']
    assert 'HTTP 403 host refused' in lines[0] and 'read timed out' in lines[1]


@pytest.mark.parametrize('status', [400, 401, 403, 404, 408, 410, 429, 500, 501, 503, 505, 599])
@pytest.mark.parametrize('body', [b'{}', b'<html>error</html>'], ids=['json', 'html'])
@pytest.mark.parametrize(
    'doi, landing',
    [
        (PRIMARY, f'https://zenodo.org/records/{RECID}'),
        (SECONDARY, 'https://dataverse.nl/dataset.xhtml'),
    ],
)
def test_mirror_order_metadata(monkeypatch, tmp_path, doi, landing, status, body):
    """The real DOI downloader must see an HTTP failure before it parses metadata."""
    urls = []
    metadata = []
    alternate = 'https://other.invalid/'

    def send(self, request, **kwargs):
        """Resolve the DOI, refuse its API request and serve the other mirror."""
        urls.append(request.url)
        response = requests.Response()
        response.status_code = 200
        response.url = request.url
        response.raw = io.BytesIO(b'data')
        if request.url.startswith('https://doi.org/'):
            response.url = landing
        elif '/api/' in request.url:
            response.status_code = status
            response.raw = io.BytesIO(body)
            response.headers['Content-Type'] = (
                'text/html' if body.startswith(b'<') else 'application/json'
            )
            metadata.append(response.raw)
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, 'send', send)
    digest = 'sha256:' + hashlib.sha256(b'data').hexdigest()
    fetcher = create_fetcher(
        subdir=SUBDIR,
        registry=dict.fromkeys('ab', digest),
        base_urls=[doi, alternate],
        data_root=tmp_path,
    )
    fetcher.fetch('a')
    fetcher.fetch('b')
    assert '/api/' in urls[1]
    assert urls[2] == alternate + 'a'
    assert urls[3:] == (urls[:2] if status in (400, 401, 403, 404, 408, 410) else []) + [
        alternate + 'b'
    ]

    waits = []
    monkeypatch.setattr('time.sleep', waits.append)
    only = _fetcher(doi, {'c': digest}, tmp_path)
    urls.clear()
    with pytest.raises(DownloadError, match="could not obtain 'c' from any mirror") as failure:
        only.fetch('c')
    assert waits == ([10, 30, 60] if status in (408, 429, 500, 503, 599) else [])
    assert len(urls) == 2 * (1 + len(waits))
    assert urls == urls[:2] * (1 + len(waits))
    assert f'{status} ' in str(failure.value)
    assert metadata and all(stream.closed for stream in metadata)
    if status == 403:
        assert 'host refused' in str(failure.value) and 'temporary' in str(failure.value)


def test_mirror_order_worst_rank(mirrors):
    """A slow success cannot improve an unavailable server's rank."""
    mirrors.replies = [(0, 503), (10, None), (0, b'bad'), (10, None)]
    mirrors.make().fetch_all()
    assert mirrors.calls == [PRIMARY, SECONDARY, SECONDARY, PRIMARY, SECONDARY]
    assert mirrors.waits == []


def test_mirror_order_failure_after_slow_reply(mirrors):
    """A 503 ranks the first server below the second even when both are slow."""
    mirrors.replies = [(6, None), (0, 404), (0, 503), (7, None)]
    mirrors.make().fetch_all()
    assert mirrors.calls == [PRIMARY, SECONDARY, PRIMARY, SECONDARY, SECONDARY]
    assert mirrors.waits == [10]


def test_mirror_order_retry(mirrors):
    """The next round uses the ranks from the failed round."""
    mirrors.replies = [(0, 429), (0, 408)]
    mirrors.make().fetch('a')
    assert mirrors.calls == [PRIMARY, SECONDARY, SECONDARY]
    assert mirrors.waits == [10]


def test_mirror_order_notice_on_fallback(mirrors, caplog):
    """A checksum fallback to a lower ranked server is not a switch due to speed."""
    mirrors.replies = [(10, None), (0, 503), (0, None), (0, b'bad')]
    mirrors.make().fetch_all()
    assert mirrors.calls == [PRIMARY, SECONDARY, PRIMARY, PRIMARY, SECONDARY]
    assert 'Using DataverseNL' not in caplog.text


def test_mirror_order_doi_prefix(mirrors, caplog):
    """An optional DOI scheme must not merge providers with different prefixes."""
    mirrors.replies = [(0, 503)]
    mirrors.make(zenodo=PRIMARY, dataverse='doi:10.7910/DVN/X').fetch('a')
    mirrors.make('next', zenodo=ZENODO, dataverse='10.34894/B').fetch('b')
    assert mirrors.calls == [PRIMARY, 'doi:10.7910/DVN/X', 'doi:10.34894/B']
    assert 'Using 10.7910 because Zenodo was unavailable.' in caplog.text
    assert caplog.text.count('Using DataverseNL because Zenodo was unavailable.') == 1


def test_mirror_order_notices_for_one_destination(mirrors, caplog):
    """Switches from two different providers each identify the failed source."""
    mirrors.replies = [(0, 503), (0, None), (0, 503)]
    mirrors.make().fetch('a')
    mirrors.make('next', base_urls=['https://other.invalid', SECONDARY]).fetch('b')
    assert mirrors.calls == [PRIMARY, SECONDARY, 'https://other.invalid', SECONDARY]
    notices = [r.message for r in caplog.records if r.message.startswith('Using ')]
    assert notices == [
        'Using DataverseNL because Zenodo was unavailable.',
        'Using DataverseNL because https://other.invalid:443 was unavailable.',
    ]


def test_mirror_order_bad_port(mirrors):
    """An invalid port does not prevent an attempt on the next mirror."""
    mirrors.replies = [(0, ValueError('invalid port'))]
    urls = ['https://a.invalid:bad', 'https://b.invalid']
    try:
        path = mirrors.make(base_urls=urls).fetch('a')
    finally:
        assert mirrors.calls == urls
    assert path.read_bytes() == mirrors.body


def test_mirror_order_dataverse_providers(mirrors):
    """A 503 at another Dataverse installation leaves DataverseNL unmarked."""
    mirrors.replies = [(0, 503), (0, 503), (0, None)]
    mirrors.make(zenodo=ZENODO, dataverse='10.7910/DVN/X').fetch('a')
    mirrors.make('next').fetch('b')
    assert mirrors.calls == [PRIMARY, 'doi:10.7910/DVN/X', PRIMARY, SECONDARY]
    assert mirrors.waits == [10]


def _requests_failure(monkeypatch, case):
    """Return the error that requests raises for one kind of dead server, without a network."""
    refused = OSError(errno.ECONNREFUSED, 'Connection refused')
    unreachable = OSError(errno.ENETUNREACH, 'Network is unreachable')
    v4, v6 = '192.0.2.1', '2001:db8::1'
    addresses, answers = {
        'refused': ([v4], [refused]),
        'unknown name': (socket.gaierror(8, 'Name or service not known'), []),
        'unreachable': ([v6], [unreachable]),
        'silent, then unreachable': ([v4, v6], [TimeoutError('timed out'), unreachable]),
        'silent': ([v4], [TimeoutError('timed out')]),
        'proxy refused': ([v4], [refused]),
    }[case]

    def lookup(*args, **kwargs):
        """Give the addresses of the host, or fail as an unknown name does."""
        if isinstance(addresses, Exception):
            raise addresses
        # An IPv4 socket for every address, so the test runs on a machine without IPv6.
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (ip, 443)) for ip in addresses]

    connect = Mock(side_effect=answers)
    proxies = {'https': 'http://proxy.invalid:3128'} if case == 'proxy refused' else None
    with monkeypatch.context() as patch, requests.Session() as session:
        session.trust_env = False  # a proxy from the environment would hide the error under test
        patch.setattr(socket, 'getaddrinfo', lookup)
        patch.setattr(socket.socket, 'connect', connect)
        with pytest.raises(requests.ConnectionError) as failure:
            session.get('https://store.invalid/file', timeout=1, proxies=proxies)
    assert connect.call_count == len(answers), 'every address was tried'
    return failure.value


NETWORK_NOTE = 'No server could be reached. The network connection of this machine may be down.'
UNREACHED = ['refused', 'unknown name', 'unreachable', 'silent, then unreachable', 'silent']
UNREACHED += ['proxy refused']


@pytest.mark.parametrize('case', UNREACHED)
def test_mirror_order_no_connection(mirrors, monkeypatch, caplog, case):
    """A server that cannot be reached costs one attempt, not one for each file."""
    mirrors.replies = [(32, _requests_failure(monkeypatch, case))]
    with caplog.at_level(logging.INFO):
        mirrors.make().fetch_all()
    assert mirrors.calls == [PRIMARY, SECONDARY, SECONDARY, SECONDARY]
    assert mirrors.waits == []
    assert caplog.text.count('Using DataverseNL because Zenodo was unavailable.') == 1


def test_mirror_order_silent_server(mirrors):
    """A server that accepts the connection and never answers goes last."""
    with socket.socket() as server:
        server.bind(('127.0.0.1', 0))
        server.listen(1)
        with pytest.raises(requests.ReadTimeout) as failure, requests.Session() as session:
            session.trust_env = False
            session.get(f'http://127.0.0.1:{server.getsockname()[1]}/', timeout=0.1)
    mirrors.replies = [(0, failure.value)]
    mirrors.make().fetch_all()
    assert mirrors.calls == [PRIMARY, SECONDARY, SECONDARY, SECONDARY]
    mirrors.replies = [(0, failure.value)] * 8
    with pytest.raises(DownloadError) as error:
        mirrors.make('next').fetch('a')
    assert NETWORK_NOTE not in str(error.value), 'the server accepted the connection'


@pytest.mark.parametrize('case', UNREACHED)
def test_mirror_order_own_network_down(mirrors, monkeypatch, case):
    """An outage of our own network does not put a server behind one that was never asked."""
    mirrors.replies = [(0, _requests_failure(monkeypatch, case))] * 2
    mirrors.make().fetch('a')
    mirrors.make('next', base_urls=[PRIMARY, HOST]).fetch('b')
    mirrors.make('last', base_urls=[SECONDARY, HOST]).fetch('c')
    assert mirrors.calls == [PRIMARY, SECONDARY, PRIMARY, PRIMARY, SECONDARY]
    assert mirrors.waits == [10]


def test_mirror_order_own_network_down_keeps_slow(mirrors, monkeypatch):
    """A slow server stays behind the other one, also after an outage that ends the fetch."""
    failure = _requests_failure(monkeypatch, 'unreachable')
    mirrors.replies = [(10, None)] + [(0, failure)] * 8
    fetcher = mirrors.make()
    fetcher.fetch('a')
    with pytest.raises(DownloadError):
        fetcher.fetch('b')
    fetcher.fetch('b')
    assert mirrors.calls == [PRIMARY] + [SECONDARY, PRIMARY] * 4 + [SECONDARY]
    assert mirrors.waits == [10, 30, 60]


@pytest.mark.parametrize('case', UNREACHED)
def test_mirror_order_sole_server_not_reached(mirrors, monkeypatch, case):
    """One dead server alone does not show that the network is down, so it goes last."""
    mirrors.replies = [(0, _requests_failure(monkeypatch, case))] * 4
    with pytest.raises(DownloadError, match='may be down'):
        mirrors.make(zenodo=ZENODO).fetch('a')
    mirrors.make('next').fetch('b')
    assert mirrors.calls == [PRIMARY] * 4 + [SECONDARY]
    assert mirrors.waits == [10, 30, 60]


def test_mirror_order_two_addresses_of_one_server(mirrors, monkeypatch):
    """Two dead addresses of one server count as one server, so it goes last."""
    monkeypatch.setattr('fwl_io.fetch._RETRY_BACKOFF_S', ())
    mirrors.replies = [(0, _requests_failure(monkeypatch, 'refused'))] * 2
    with pytest.raises(DownloadError) as failure:
        mirrors.make(base_urls=[f'{HOST}/a', f'{HOST}/b']).fetch('a')
    assert str(failure.value).count('Connection refused') == 2
    mirrors.make('next', base_urls=[f'{HOST}/c', 'https://b.invalid']).fetch('b')
    assert mirrors.calls == [f'{HOST}/a', f'{HOST}/b', 'https://b.invalid']


def test_mirror_order_only_remaining_server_not_reached(mirrors, monkeypatch):
    """After HTTP 403 only one server is left in the round; unreached, it goes last."""
    mirrors.replies = [(0, 403), (0, 408), (0, _requests_failure(monkeypatch, 'refused'))]
    mirrors.make().fetch('a')
    mirrors.make('next', base_urls=[SECONDARY, PRIMARY]).fetch('b')
    assert mirrors.calls == [PRIMARY, SECONDARY, SECONDARY, SECONDARY, PRIMARY]
    assert mirrors.waits == [10, 30]


@pytest.mark.parametrize(
    'replies, calls',
    [
        (['dead', 503, 'dead'], [PRIMARY, SECONDARY] * 2 + [SECONDARY] * 2),
        (
            ['dead', None, 429, 'dead', 'dead'],
            [PRIMARY, SECONDARY, SECONDARY, PRIMARY, PRIMARY, SECONDARY, SECONDARY],
        ),
    ],
)
def test_mirror_order_dead_server_after_a_busy_one(mirrors, monkeypatch, replies, calls):
    """One busy reply of the good server does not put the dead server first for good."""
    dead = _requests_failure(monkeypatch, 'unreachable')
    mirrors.replies = [(0, dead if reply == 'dead' else reply) for reply in replies]
    mirrors.make().fetch_all()
    assert mirrors.calls == calls
    assert mirrors.waits == [10]


@pytest.mark.parametrize('sources', [[PRIMARY, SECONDARY], [SECONDARY, PRIMARY]])
def test_mirror_order_same_round_keeps_declared_order(mirrors, sources):
    """Two servers that fail in the same round stay equal, whatever their names."""
    mirrors.replies = [(0, 503)] * 2
    mirrors.make(base_urls=sources).fetch('a')
    mirrors.make('reverse', base_urls=sources[::-1]).fetch('b')
    mirrors.make('new', base_urls=[*sources, HOST]).fetch('c')
    assert mirrors.calls == [*sources, sources[0], sources[1], HOST]
    assert mirrors.waits == [10]


def test_mirror_order_last_failure_of_a_slow_server(mirrors):
    """A slow server that fails goes behind a server that failed before it."""
    mirrors.replies = [(0, 503), (10, None), (0, 503)]
    mirrors.make().fetch('a')
    reverse = {'base_urls': [SECONDARY, PRIMARY]}
    mirrors.make('next', **reverse).fetch('b')
    mirrors.make('last', **reverse).fetch('c')
    assert mirrors.calls == [PRIMARY, SECONDARY, SECONDARY, PRIMARY, PRIMARY]
    assert mirrors.waits == []


def test_mirror_order_server_with_a_bad_and_a_good_address(mirrors, monkeypatch, caplog):
    """A server that serves the file stays before the dead one, though its first address failed."""
    dead = _requests_failure(monkeypatch, 'refused')
    mirrors.replies = [(0, dead), (0, 503), (0, None), (0, 503)]
    urls = ['https://a.invalid', f'{HOST}/bad', f'{HOST}/ok']
    with caplog.at_level(logging.INFO):
        mirrors.make(base_urls=urls).fetch('a')
        mirrors.make('next', base_urls=urls).fetch('b')
    assert mirrors.calls == [*urls, *urls[1:]]
    assert caplog.text.count('because https://a.invalid:443 was unavailable') == 1


def test_error_with_one_address_twice(mirrors, monkeypatch):
    """The second attempt at the same address reached the server, so the network works."""
    monkeypatch.setattr('fwl_io.fetch._RETRY_BACKOFF_S', ())
    mirrors.replies = [(0, _requests_failure(monkeypatch, 'unreachable')), (0, 503)]
    with pytest.raises(DownloadError) as failure:
        mirrors.make(base_urls=[f'{HOST}/a'] * 2).fetch('a')
    assert mirrors.calls == [f'{HOST}/a'] * 2
    assert NETWORK_NOTE not in str(failure.value)


@pytest.mark.parametrize('case', UNREACHED)
def test_error_names_the_network(mirrors, monkeypatch, case):
    """The error names the network when the last round reached no server."""
    mirrors.replies = [(0, 503)] + [(0, _requests_failure(monkeypatch, case))] * 7
    with pytest.raises(DownloadError) as failure:
        mirrors.make().fetch('a')
    assert mirrors.calls == [PRIMARY, SECONDARY] * 4
    assert mirrors.waits == [10, 30, 60]
    assert str(failure.value).splitlines()[-1] == NETWORK_NOTE


@pytest.mark.parametrize(
    'replies, backoff',
    [
        (['dead', 503], []),
        (['dead', b'bad'], []),
        (['dead', requests.ReadTimeout()], []),
        (['dead', 'dead', 'dead', 404], [10]),
        (['dead', 503, 503, 'dead'], [10]),
        (['dead', 403, 'dead'], [10]),
    ],
)
def test_error_omits_the_network_after_an_answer(mirrors, monkeypatch, replies, backoff):
    """An answer in the last round, or HTTP 403 in any round, shows that the network works."""
    monkeypatch.setattr('fwl_io.fetch._RETRY_BACKOFF_S', backoff)
    dead = _requests_failure(monkeypatch, 'unreachable')
    mirrors.replies = [(0, dead if reply == 'dead' else reply) for reply in replies]
    with pytest.raises(DownloadError) as failure:
        mirrors.make().fetch('a')
    assert mirrors.waits == backoff and not mirrors.replies
    assert 'Network is unreachable' in str(failure.value)
    assert NETWORK_NOTE not in str(failure.value)
