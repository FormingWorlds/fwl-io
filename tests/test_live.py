"""Live checks against the real Zenodo API (nightly tier only).

These tests need network access and are excluded from PR CI by the slow
marker. They exist so drift between a committed registry and its live
Zenodo record is detected by the scheduled run instead of by a user's
failing fetch.
"""

import time

import pytest
import requests

from fwl_io.manifest import load_manifest, shared_manifest_path
from fwl_io.sync import (
    ZENODO_COMMUNITIES,
    fetch_zenodo_record,
    fetch_zenodo_registry,
    in_community,
    select_files,
)

pytestmark = pytest.mark.slow


def test_committed_registries_match_live_zenodo_records():
    datasets = load_manifest(shared_manifest_path())
    assert datasets, 'the shared manifest declares no datasets'
    records = {}
    for ds in datasets:
        if ds.zenodo not in records:
            try:
                records[ds.zenodo] = _record(fetch_zenodo_registry, ds.zenodo)
            except requests.RequestException as exc:
                if _client_refused(exc):
                    pytest.skip(f'Zenodo refused this client at {ds.zenodo} (HTML 403)')
                raise
        live = records[ds.zenodo]
        if ds.files is not None:
            live = select_files(live, ds.files, source=ds.key)
        assert live == ds.registry(), (
            f'{ds.key}: committed registry has drifted from Zenodo record {ds.zenodo}'
        )


def _client_refused(exc):
    """Whether Zenodo refused the client: a 403 with an HTML page. The API answers for a
    restricted record with JSON, so any other 403 is a fault of the record."""
    response = getattr(exc, 'response', None)
    if response is None or response.status_code != 403:
        return False
    return 'html' in response.headers.get('Content-Type', '').lower()


def _record(fetch, doi, tries=4):
    """Retry a Zenodo read unless the record is restricted, missing or withdrawn."""
    for _ in range(tries - 1):
        try:
            return fetch(doi)
        except requests.RequestException as exc:
            status = getattr(exc.response, 'status_code', None)
            if status in (403, 404, 410) and not _client_refused(exc):
                raise
            time.sleep(15)
    return fetch(doi)


def test_shared_manifest_records_are_in_a_zenodo_community():
    """Every record that the shared manifest pins is an accepted record of a community of
    the framework. Every record is read before the test fails, but the reads stop when
    Zenodo refuses the client, and the test then skips unless it found a fault before."""
    records = sorted({ds.zenodo for ds in load_manifest(shared_manifest_path())})
    assert records, 'the shared manifest declares no datasets'
    outside, unread, refused = [], [], None
    for count, doi in enumerate(records):
        try:
            if not in_community(_record(fetch_zenodo_record, doi)):
                outside.append(doi)
        except (requests.RequestException, ValueError, AttributeError) as exc:
            if _client_refused(exc):
                refused = f'{doi} after {count} of {len(records)} records'
                break
            unread.append(f'{doi} ({exc})')
    assert not (outside or unread), (
        f'not in a Zenodo community of {ZENODO_COMMUNITIES}: {outside}; '
        f'not read after the retries: {unread}'
    )
    if refused:
        pytest.skip(f'Zenodo refused this client (HTTP 403 with an HTML page) at {refused}')
