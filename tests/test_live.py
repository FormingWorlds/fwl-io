"""Read Zenodo records on schedule and check community membership on pull requests."""

import os
import time

import pytest
import requests

from fwl_io.manifest import load_manifest, shared_manifest_path
from fwl_io.sync import (
    ZENODO_COMMUNITIES,
    _extract_files,
    fetch_zenodo_record,
    in_community,
    select_files,
)
from fwl_io.transient import is_transient

pytestmark = pytest.mark.slow


def test_committed_registries_match_live_zenodo_records():
    """Check all selected files and community membership from one response per DOI."""
    datasets = load_manifest(shared_manifest_path())
    assert datasets, 'the shared manifest declares no datasets'
    records, faults, unanswered = {}, [], []
    for ds in datasets:
        doi = ds.zenodo
        if doi not in records:
            records[doi] = None
            try:
                record = _record(fetch_zenodo_record, doi, transient_only=True)
                if not in_community(record):
                    faults.append(f'{doi} outside a framework community')
                records[doi] = _extract_files(record)
            except requests.RequestException as exc:
                transient = _client_refused(exc) or is_transient(exc, cert_is_transient=False)
                (unanswered if transient else faults).append(f'{doi} ({exc})')
            except (ValueError, AttributeError, KeyError, TypeError) as exc:
                faults.append(f'{doi} ({exc})')
        live = records[doi]
        try:
            expected = ds.registry()
            if live is None:
                continue
            if ds.files is not None:
                live = select_files(live, ds.files, source=ds.key)
            if not live or live != expected:
                faults.append(f'{ds.key} registry has drifted from Zenodo record {doi}')
        except (OSError, ValueError) as exc:
            faults.append(f'{doi} ({exc})')

    if unanswered:
        report = 'Zenodo records unanswered after retries\n' + '\n'.join(
            f'- {item}' for item in unanswered
        )
        if summary := os.environ.get('GITHUB_STEP_SUMMARY'):
            with open(summary, 'a', encoding='utf-8') as stream:
                print(f'### {report}', file=stream)
        if os.environ.get('FWL_UNANSWERED') == 'warn':
            print(f'::warning::{len(unanswered)} unanswered Zenodo records. See the job summary.')
        else:
            faults.append(report)
    assert not faults, '\n'.join(faults)


def _client_refused(exc):
    """Whether Zenodo refused the client: a 403 with an HTML page. The API answers for a
    restricted record with JSON, so any other 403 is a fault of the record."""
    response = getattr(exc, 'response', None)
    if response is None or response.status_code != 403:
        return False
    return 'html' in response.headers.get('Content-Type', '').lower()


def _record(fetch, doi, tries=4, *, transient_only=False):
    """Retry a Zenodo read unless the record is restricted, missing or withdrawn."""
    for _ in range(tries - 1):
        try:
            return fetch(doi)
        except requests.RequestException as exc:
            status = getattr(exc.response, 'status_code', None)
            permanent = transient_only and not is_transient(exc, cert_is_transient=False)
            if (permanent or status in (403, 404, 410)) and not _client_refused(exc):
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
