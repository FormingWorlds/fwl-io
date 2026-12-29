"""Check both live Zenodo tests offline with prescribed replies."""

import ssl
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
import requests
import test_live as live

from fwl_io.sync import ZENODO_COMMUNITIES

pytestmark = [pytest.mark.unit, pytest.mark.timeout(30)]

ACCEPTED = {'metadata': {'communities': [{'id': ZENODO_COMMUNITIES[0]}]}}
OUTSIDE = {'metadata': {'communities': [{'id': 'another'}]}}
TRIES = 4
REGISTRY = {'c.dat': 'md5:' + 'c' * 32, 'd.dat': 'md5:' + 'd' * 32}


def _http_error(status, content_type=None):
    """An HTTP error with this status and content type."""
    response = requests.Response()
    response.status_code = status
    if content_type is not None:
        response.headers['Content-Type'] = content_type
    return requests.HTTPError(f'HTTP {status}', response=response)


REFUSED = _http_error(403, 'text/html; charset=utf-8')


@pytest.fixture
def check(monkeypatch):
    """Run the live check on records with the given answers per record (the last one
    repeats); return the outcome ('passed', 'skipped', 'failed'), its text and the reads."""

    def run(*answers):
        left = {f'10.5281/zenodo.{i}': list(a) for i, a in enumerate(answers, 1)}
        reads = []

        def fetch(doi):
            reads.append(int(doi.rsplit('.', 1)[1]))
            answer = left[doi].pop(0) if len(left[doi]) > 1 else left[doi][0]
            if isinstance(answer, Exception):
                raise answer
            return answer

        pins = [type('Pin', (), {'zenodo': doi})() for doi in left]
        monkeypatch.setattr(live, 'load_manifest', lambda path: pins)
        monkeypatch.setattr(live, 'fetch_zenodo_record', fetch)
        monkeypatch.setattr(live.time, 'sleep', lambda seconds: None)
        try:
            live.test_shared_manifest_records_are_in_a_zenodo_community()
        except pytest.skip.Exception as exc:
            return 'skipped', str(exc), reads
        except AssertionError as exc:
            return 'failed', str(exc), reads
        return 'passed', '', reads

    return run


@pytest.mark.parametrize('count', [1, 3])
def test_accepted_records_pass(check, count):
    """Records of a framework community pass, also a manifest with one record, and each is
    read once."""
    outcome, text, reads = check(*[[ACCEPTED]] * count)
    assert (outcome, text) == ('passed', '')
    assert reads == list(range(1, count + 1))


@pytest.mark.parametrize('content_type', ['text/html; charset=utf-8', 'Text/HTML'])
def test_a_refused_client_skips_and_stops_the_reads(check, content_type):
    """A 403 with an HTML page is about the client: after the attempts on the first refused
    record the check skips and asks for no further record."""
    outcome, text, reads = check([ACCEPTED], [_http_error(403, content_type)], [ACCEPTED])
    assert outcome == 'skipped'
    assert reads == [1] + [2] * TRIES
    assert 'refused' in text and '10.5281/zenodo.2' in text and '1 of 3 records' in text


def test_a_refusal_that_ends_within_the_attempts_passes(check):
    """A record that is served on the second attempt counts as read, and the reads go on."""
    outcome, _, reads = check([ACCEPTED], [REFUSED, ACCEPTED], [ACCEPTED])
    assert outcome == 'passed'
    assert reads == [1, 2, 2, 3]


@pytest.mark.parametrize(
    'defect',
    [
        _http_error(403, 'application/json'),
        _http_error(403),
        _http_error(404, 'text/html'),
        _http_error(410, 'text/html'),
        requests.ConnectionError('no route'),
        ValueError('concept DOI'),
    ],
    ids=['403_json', '403_no_type', '404', '410', 'connection', 'concept_doi'],
)
def test_every_other_failed_read_fails_the_check(check, defect):
    """Also after a refused first attempt; the other records are still read."""
    for answers in ([defect], [REFUSED, defect]):
        outcome, text, reads = check([ACCEPTED], answers, [ACCEPTED])
        assert outcome == 'failed' and reads[-1] == 3
        assert '10.5281/zenodo.2' in text


@pytest.mark.parametrize(
    'fault',
    [_http_error(403, 'application/json'), _http_error(404, 'text/html'), _http_error(410)],
    ids=['403_json', '404', '410'],
)
def test_a_refusal_does_not_hide_a_fault_of_an_earlier_attempt(check, fault):
    """A fault of the record is not tried again, so a later refusal cannot replace it."""
    outcome, text, reads = check([ACCEPTED], [fault, REFUSED], [ACCEPTED])
    assert outcome == 'failed' and '10.5281/zenodo.2' in text
    assert reads == [1, 2, 3]


@pytest.mark.parametrize('error', [requests.Timeout('slow'), _http_error(503)])
def test_a_passing_error_before_a_refusal_skips(check, error):
    """A timeout or a server error is tried again, so the refusal of the last attempt
    decides."""
    outcome, _, reads = check([ACCEPTED], [error, REFUSED], [ACCEPTED])
    assert outcome == 'skipped'
    assert reads == [1] + [2] * TRIES


@pytest.mark.parametrize('defect', [OUTSIDE, _http_error(404)], ids=['outside', 'gone'])
def test_a_refusal_does_not_hide_a_defect_found_before_it(check, defect):
    """A faulty record fails the check, and a refusal of the next record ends the reads but
    does not turn the failure into a skip."""
    outcome, text, reads = check([defect], [REFUSED], [ACCEPTED])
    assert outcome == 'failed' and '10.5281/zenodo.1' in text
    assert 3 not in reads


def test_community_check_retries_a_client_error(check):
    """The pull request check can recover from a temporary client error."""
    outcome, _, reads = check([_http_error(401), ACCEPTED])
    assert (outcome, reads) == ('passed', [1, 1])


def test_a_record_outside_the_communities_fails(check):
    """A record that only another community holds fails the check, and the text names it."""
    outcome, text, reads = check([ACCEPTED], [ACCEPTED], [OUTSIDE])
    assert outcome == 'failed' and '10.5281/zenodo.3' in text
    assert reads == [1, 2, 3]


def _certificate_error():
    """Model a certificate failure inside a requests connection error."""
    return requests.exceptions.SSLError(ssl.SSLCertVerificationError('certificate failed'))


@pytest.mark.parametrize(
    'answers, outcome, attempts',
    [
        ([requests.ReadTimeout(), REGISTRY.copy()], nullcontext(), 2),
        ([_certificate_error(), REGISTRY.copy()], nullcontext(), 2),
        (
            [_certificate_error() for _ in range(TRIES)],
            pytest.raises(AssertionError, match='certificate'),
            TRIES,
        ),
        (
            [requests.ReadTimeout()] * TRIES,
            pytest.raises(AssertionError, match='unanswered'),
            TRIES,
        ),
        ([_http_error(404, 'text/html')], pytest.raises(AssertionError, match='HTTP'), 1),
        ([_http_error(410, 'text/html')], pytest.raises(AssertionError, match='HTTP'), 1),
        ([ValueError('concept DOI')], pytest.raises(AssertionError, match='concept DOI'), 1),
        ([_http_error(403, 'application/json')], pytest.raises(AssertionError, match='HTTP'), 1),
        ([REFUSED] * TRIES, pytest.raises(AssertionError, match='unanswered'), TRIES),
        (
            [{**REGISTRY, 'c.dat': 'md5:' + 'f' * 32}],
            pytest.raises(AssertionError, match='drifted'),
            1,
        ),
        (
            [{**REGISTRY, 'e.dat': 'md5:' + 'e' * 32}],
            pytest.raises(AssertionError, match='drifted'),
            1,
        ),
        ([{'c.dat': REGISTRY['c.dat']}], pytest.raises(AssertionError, match='drifted'), 1),
    ],
    ids=[
        'recover',
        'certificate_recovers',
        'certificate_persists',
        'timeout',
        'missing',
        'withdrawn',
        'concept_doi',
        'restricted',
        'refused',
        'drift',
        'added',
        'lost',
    ],
)
def test_registry_reads(monkeypatch, answers, outcome, attempts):
    """Retry a timeout, stop on a record fault and reuse a successful read."""
    record = {'a.dat': 'md5:' + 'a' * 32, 'b.dat': 'md5:' + 'b' * 32}
    first, second = '10.5281/zenodo.1', '10.5281/zenodo.2'

    def subset(name):
        """Select one file from the first record."""
        return SimpleNamespace(
            zenodo=first, key=name, files=(name,), registry=lambda: {name: record[name]}
        )

    whole = SimpleNamespace(zenodo=second, key='c', files=None, registry=REGISTRY.copy)
    pins = [subset('a.dat'), whole, subset('b.dat')]
    replies = [_reply(2, a) if isinstance(a, dict) else a for a in answers]
    fetch = Mock(side_effect=[_reply(1, record), *replies])
    monkeypatch.delenv('FWL_UNANSWERED', raising=False)
    monkeypatch.delenv('GITHUB_STEP_SUMMARY', raising=False)
    sleep = Mock()
    monkeypatch.setattr(live, 'load_manifest', lambda path: pins)
    monkeypatch.setattr(live, 'fetch_zenodo_record', fetch)
    monkeypatch.setattr(live.time, 'sleep', sleep)
    try:
        with outcome:
            live.test_committed_registries_match_live_zenodo_records()
    except pytest.skip.Exception as exc:
        pytest.fail(f'Unexpected registry skip: {exc}')
    assert fetch.call_args_list == [call(first)] + [call(second)] * attempts
    assert sleep.call_args_list == [call(15)] * (attempts - 1)


def _reply(number, registry, community=ACCEPTED):
    """Return a version record with the requested checksums and community."""
    files = [{'key': key, 'checksum': value} for key, value in registry.items()]
    return {'id': number, 'files': files, **community}


@pytest.mark.parametrize(
    'answer, fault',
    [
        (requests.Timeout('slow'), None),
        (requests.ConnectionError('refused'), None),
        (requests.exceptions.JSONDecodeError('invalid', '<html>', 0), None),
        (_http_error(429), None),
        (_http_error(400), '400'),
        (_http_error(501), '501'),
        (_http_error(505), '505'),
        (_http_error(500), None),
        (REFUSED, None),
        (_reply(2, REGISTRY), None),
        (_reply(2, {**REGISTRY, 'c.dat': 'md5:' + '0' * 32}), 'drifted'),
        (_reply(2, REGISTRY, OUTSIDE), 'community'),
        (_reply(2, {}), 'no files'),
        (_reply(2, {None: REGISTRY['c.dat']}), 'file name'),
        ({'id': 2, 'files': [{'key': 'c.dat'}], **ACCEPTED}, 'checksum'),
        ([], 'zenodo.2'),
        ({'id': 2, 'files': [None], **ACCEPTED}, 'zenodo.2'),
        ({'id': 42}, 'concept DOI'),
        (_certificate_error(), 'certificate'),
        (_http_error(404), '404'),
        (_http_error(401), '401'),
        (_http_error(403, 'application/json'), '403'),
    ],
    ids=[
        'timeout',
        'refused',
        'html_body',
        'rate',
        'bad_request',
        'unsupported',
        'version',
        'server',
        'html',
        'good',
        'checksum',
        'outside',
        'empty',
        'invalid_name',
        'no_checksum',
        'malformed',
        'invalid_file',
        'wrong_record',
        'certificate',
        'gone',
        'unauthorised',
        'restricted',
    ],
)
@pytest.mark.parametrize('policy', ['warn', 'fail'])
def test_record_between_timeouts(monkeypatch, tmp_path, answer, fault, policy, capsys):
    """A fault between timeouts fails either run. Both runs list every unanswered DOI."""
    summary = tmp_path / 'summary'
    summary.write_text('Earlier step\n')
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(summary))
    monkeypatch.setenv('FWL_UNANSWERED', policy)
    pins = [
        SimpleNamespace(
            zenodo=f'10.5281/zenodo.{i}', key=str(i), files=None, registry=REGISTRY.copy
        )
        for i in range(1, 4)
    ]
    monkeypatch.setattr(live, 'load_manifest', lambda path: pins)
    monkeypatch.setattr(live.time, 'sleep', lambda seconds: None)
    reads = []

    def get(url, timeout):
        """Keep the first and last records unavailable on every attempt."""
        number = int(url.rsplit('/', 1)[1])
        reads.append(number)
        if number != 2:
            raise requests.Timeout('slow')
        if isinstance(answer, Exception):
            raise answer
        response = Mock()
        response.json.return_value = answer
        return response

    monkeypatch.setattr(requests, 'get', get)
    outcome = pytest.raises(AssertionError, match=fault or 'unanswered')
    try:
        with outcome if fault or policy == 'fail' else nullcontext() as error:
            live.test_committed_registries_match_live_zenodo_records()
    finally:
        assert 3 in reads, 'a faulty reply must not stop checks of later records'
    if policy == 'fail':
        assert all(pins[i].zenodo in str(error.value) for i in (0, 2))
    # After retries fail, try each later DOI once for that class of error.
    recovered = isinstance(answer, dict) and 'files' in answer
    attempts = TRIES if fault == 'certificate' else 1
    assert reads == [1] * TRIES + [2] * attempts + [3] * (TRIES if recovered else 1)
    assert ('::warning::' in capsys.readouterr().out) == (policy == 'warn')
    text = summary.read_text()
    assert text.startswith('Earlier step\n')
    assert all(f'- {pins[i].zenodo} ' in text for i in (0, 2))
    assert (pins[1].zenodo in text) == (isinstance(answer, Exception) and not fault)


@pytest.mark.parametrize('recovers', [False, True])
def test_certificate_retries_during_an_outage(monkeypatch, recovers):
    """Retry a new certificate failure once per outage, even after timeouts."""
    pins = [
        SimpleNamespace(zenodo=str(i), key=str(i), files=None, registry=REGISTRY.copy)
        for i in range(3)
    ]
    monkeypatch.setenv('FWL_UNANSWERED', 'warn')
    monkeypatch.delenv('GITHUB_STEP_SUMMARY', raising=False)
    monkeypatch.setattr(live, 'load_manifest', lambda path: pins)
    monkeypatch.setattr(live.time, 'sleep', lambda seconds: None)
    replies = [requests.Timeout() for _ in range(TRIES)]
    if recovers:
        replies.extend([_certificate_error(), _reply(1, REGISTRY), _reply(2, REGISTRY)])
    else:
        replies.extend(_certificate_error() for _ in range(TRIES + 1))
    fetch = Mock(side_effect=replies)
    monkeypatch.setattr(live, 'fetch_zenodo_record', fetch)
    outcome = nullcontext() if recovers else pytest.raises(AssertionError, match='certificate')
    with outcome:
        live.test_committed_registries_match_live_zenodo_records()
    assert fetch.call_args_list == [call('0')] * TRIES + [call('1')] * (
        2 if recovers else TRIES
    ) + [call('2')]
    assert not list(fetch.side_effect)


@pytest.mark.parametrize('first, counts', [(_http_error(401), (1, TRIES)), (REFUSED, (TRIES, 1))])
def test_retry_limit_depends_on_first_failure(monkeypatch, first, counts):
    """Only an outage suppresses retries for a later record."""
    pins = [
        SimpleNamespace(zenodo=str(i), key=str(i), files=None, registry=REGISTRY.copy)
        for i in range(2)
    ]
    monkeypatch.delenv('GITHUB_STEP_SUMMARY', raising=False)
    monkeypatch.delenv('FWL_UNANSWERED', raising=False)
    monkeypatch.setattr(live, 'load_manifest', lambda path: pins)
    monkeypatch.setattr(live.time, 'sleep', lambda seconds: None)

    def refuse(doi):
        """Return the chosen error, then a timeout on the second record."""
        raise first if doi == '0' else requests.Timeout()

    fetch = Mock(side_effect=refuse)
    monkeypatch.setattr(live, 'fetch_zenodo_record', fetch)
    with pytest.raises(AssertionError, match='unanswered'):
        live.test_committed_registries_match_live_zenodo_records()
    assert fetch.call_args_list == [call('0')] * counts[0] + [call('1')] * counts[1]


def test_wrong_community_and_file_changes_are_both_reported(monkeypatch):
    """Report only the added and missing files despite a membership failure."""
    pin = SimpleNamespace(zenodo='1', key='demo', files=None, registry=REGISTRY.copy)
    reply = _reply(1, {'c.dat': REGISTRY['c.dat'], 'e.dat': REGISTRY['d.dat']}, OUTSIDE)
    monkeypatch.setattr(live, 'load_manifest', lambda path: [pin])
    monkeypatch.setattr(live, 'fetch_zenodo_record', lambda doi: reply)
    with pytest.raises(AssertionError, match='outside a framework community') as fault:
        live.test_committed_registries_match_live_zenodo_records()
    assert "['d.dat', 'e.dat']" in str(fault.value)
    assert 'c.dat' not in str(fault.value)


def _selections(doi):
    """Select one file per dataset from the same record."""
    return [
        SimpleNamespace(
            zenodo=doi, key=name, files=(name,), registry=Mock(return_value={name: digest})
        )
        for name, digest in REGISTRY.items()
    ]


@pytest.mark.parametrize('bad_registry', [None, ValueError, OSError])
def test_unanswered_shared_record(monkeypatch, tmp_path, bad_registry, capsys):
    """Retry a shared DOI once per attempt and still check each local registry."""
    doi = '10.5281/zenodo.5'
    pins = _selections(doi)
    if bad_registry:
        pins[-1].registry.side_effect = bad_registry('invalid registry')
    summary = tmp_path / 'summary'
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(summary))
    monkeypatch.setenv('FWL_UNANSWERED', 'warn')
    monkeypatch.setattr(live, 'load_manifest', lambda path: pins)
    monkeypatch.setattr(live.time, 'sleep', lambda seconds: None)
    fetch = Mock(side_effect=requests.Timeout())
    monkeypatch.setattr(live, 'fetch_zenodo_record', fetch)
    outcome = pytest.raises(AssertionError, match='invalid registry')
    # With pytest -s, the test path can precede the warning on the same line.
    print('tests/test_live.py ', end='')
    try:
        with outcome if bad_registry else nullcontext():
            live.test_committed_registries_match_live_zenodo_records()
    finally:
        assert summary.exists() and summary.read_text().count(doi) == 1
    assert fetch.call_args_list == [call(doi)] * TRIES
    assert any(
        line.startswith('::warning::1 unanswered') for line in capsys.readouterr().out.splitlines()
    )
    assert all(pin.registry.call_count == 1 for pin in pins)


@pytest.mark.parametrize('missing', [True, False], ids=['missing', 'wrong_checksum'])
def test_second_selection_of_one_doi_must_match(monkeypatch, missing):
    """Check the second subset even when the first subset of the record matched."""
    doi = '10.5281/zenodo.5'
    pins = _selections(doi)
    reply = {'c.dat': REGISTRY['c.dat']}
    if not missing:
        reply['d.dat'] = 'md5:' + '0' * 32
    fetch = Mock(return_value=_reply(5, reply))
    monkeypatch.setenv('FWL_UNANSWERED', 'warn')
    monkeypatch.setattr(live, 'load_manifest', lambda path: pins)
    monkeypatch.setattr(live, 'fetch_zenodo_record', fetch)
    with pytest.raises(AssertionError, match=r'd\.dat') as failure:
        live.test_committed_registries_match_live_zenodo_records()
    assert doi in str(failure.value)
    fetch.assert_called_once_with(doi)
    assert all(pin.registry.call_count == 1 for pin in pins)


@pytest.mark.parametrize('sequence', ['TTTC', 'CCCT', 'TCTC', 'CTCT', 'CCCC', 'TTTT'])
def test_outage_requires_four_errors_of_one_class(monkeypatch, sequence):
    """A mixed sequence leaves the next record its retries. A good record restores both."""
    pins = [
        SimpleNamespace(zenodo=str(i), key=str(i), files=None, registry=REGISTRY.copy)
        for i in range(4)
    ]
    monkeypatch.setenv('FWL_UNANSWERED', 'warn')
    monkeypatch.delenv('GITHUB_STEP_SUMMARY', raising=False)
    monkeypatch.setattr(live, 'load_manifest', lambda path: pins)
    monkeypatch.setattr(live.time, 'sleep', lambda seconds: None)
    replies = [requests.Timeout() if kind == 'T' else _certificate_error() for kind in sequence]
    error = _certificate_error if sequence[-1] == 'C' else requests.Timeout
    replies.append(error())
    mixed = len(set(sequence)) > 1
    if mixed:
        replies.append(_reply(1, REGISTRY))
    replies.extend([_reply(2, REGISTRY), error(), _reply(3, REGISTRY)])
    fetch = Mock(side_effect=replies)
    monkeypatch.setattr(live, 'fetch_zenodo_record', fetch)
    outcome = (
        pytest.raises(AssertionError, match='certificate') if sequence[-1] == 'C' else nullcontext()
    )
    with outcome:
        live.test_committed_registries_match_live_zenodo_records()
    assert fetch.call_args_list == [call('0')] * 4 + [call('1')] * (2 if mixed else 1) + [
        call('2'),
        call('3'),
        call('3'),
    ]
