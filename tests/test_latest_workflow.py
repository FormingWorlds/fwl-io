"""Tests for the shell step of ``latest-paleos.yaml``, run with a fake ``fwl-io`` and ``sleep``."""

import os
import re
import subprocess
import textwrap
from pathlib import Path

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.timeout(30)]

WORKFLOW = Path(__file__).parents[1] / '.github' / 'workflows' / 'latest-paleos.yaml'

# Each call takes the next "<exit code> <output line>" of the plan; a call too many exits 99.
FAKE_FWL_IO = """#!/bin/bash
echo "$*" >> calls
line=$(sed -n "$(wc -l < calls | tr -d ' ')p" plan)
echo "${line#* }"
exit "${line%% *}"
"""
FAKE_SLEEP = '#!/bin/bash\necho "$1" >> sleeps\n'


def _step(tmp_path, *plan, waits=None):
    """Run the last step of the workflow; return its result, the calls, the waits, the summary."""
    text = WORKFLOW.read_text()
    script = textwrap.dedent(text[text.rindex('run: |\n') + len('run: |\n') :])
    if waits is None:
        waits = re.search(r'^ +WAITS: "([\d ]+)"$', text, re.MULTILINE).group(1)
    for name, body in (('fwl-io', FAKE_FWL_IO), ('sleep', FAKE_SLEEP)):
        (tmp_path / name).write_text(body)
        (tmp_path / name).chmod(0o755)
    (tmp_path / 'plan').write_text(''.join(f'{line}\n' for line in (*plan, '99 a call too many')))
    for name in ('calls', 'sleeps', 'summary'):
        (tmp_path / name).touch()
    env = {
        'PATH': f'{tmp_path}:{os.environ["PATH"]}',
        'GITHUB_STEP_SUMMARY': str(tmp_path / 'summary'),
        'WAITS': waits,
    }
    done = subprocess.run(
        ['bash', '--noprofile', '--norc', '-e', '-o', 'pipefail', '-c', script],
        cwd=tmp_path, env=env, capture_output=True, text=True,
    )  # fmt: skip
    calls = (tmp_path / 'calls').read_text().splitlines()
    sleeps = [int(s) for s in (tmp_path / 'sleeps').read_text().split()]
    return done, calls, sleeps, (tmp_path / 'summary').read_text()


REFUSED = '6 UNREADABLE interior.eos.paleos_iron: Zenodo 1: 403 Client Error'


def test_a_good_answer_ends_the_attempts(tmp_path):
    """Two refusals, then every pin is current: two waits, 3 calls, green, all in the summary."""
    done, calls, sleeps, summary = _step(tmp_path, REFUSED, REFUSED, '0 all current')
    assert done.returncode == 0 and '::error' not in done.stdout
    assert calls == ['latest --prefix interior.eos.paleos'] * 3
    assert sleeps == [300, 900]
    assert summary.count('403 Client Error') == 2 and 'all current' in summary
    assert summary.count('```') == 6


def test_a_refusal_of_every_attempt_fails(tmp_path):
    """Zenodo refuses 4 times: waits of 5, 15 and 30 minutes, then red with its own message."""
    done, calls, sleeps, _ = _step(tmp_path, *[REFUSED] * 4)
    assert done.returncode == 1 and len(calls) == 4
    assert sleeps == [300, 900, 1800]
    assert '::error title=Zenodo refused or not reachable::' in done.stdout
    assert 'gone' not in done.stdout


@pytest.mark.parametrize(
    'code, status, message',
    [
        (0, 0, ''),
        (1, 1, ''),
        (3, 0, '::warning title=Zenodo not fully read::'),
        (4, 1, '::error title=PALEOS record gone::'),
        (5, 1, '::error title=Newer PALEOS tables on Zenodo::'),
    ],
)
def test_any_other_exit_code_is_final_at_once(tmp_path, code, status, message):
    """A newer version, a record that is gone and every other result end the step unrepeated."""
    done, calls, sleeps, _ = _step(tmp_path, f'{code} result')
    assert (done.returncode, len(calls), sleeps) == (status, 1, [])
    assert message in done.stdout and done.stdout.count('::') == (2 if message else 0)


def test_a_newer_version_after_a_refusal_fails_without_more_waits(tmp_path):
    """The code of the last attempt decides, not the refusal before it."""
    done, calls, sleeps, _ = _step(tmp_path, REFUSED, '5 STALE')
    assert (done.returncode, len(calls), sleeps) == (1, 2, [300])
    assert 'Newer PALEOS tables' in done.stdout and 'not reachable' not in done.stdout


@pytest.mark.parametrize(
    'asked, wait',
    [('299', 300), ('1200', 1200), ('3600', 3600), ('007', 300)],
)
def test_a_longer_retry_after_sets_the_wait(tmp_path, asked, wait):
    """A Retry-After above the planned wait replaces it for that attempt only."""
    refused = f'{REFUSED} (Retry-After: {asked} s)'
    done, _, sleeps, _ = _step(tmp_path, refused, REFUSED, '0 all current')
    assert done.returncode == 0
    assert sleeps == [wait, 900]


def test_a_retry_after_above_one_hour_ends_the_attempts(tmp_path):
    """Zenodo asks for more than an hour: no earlier request is sent, and the step is red."""
    done, calls, sleeps, _ = _step(tmp_path, f'{REFUSED} (Retry-After: 3601 s)')
    assert (done.returncode, len(calls), sleeps) == (1, 1, [])
    assert '::error title=Zenodo refused or not reachable::' in done.stdout


def test_the_waits_come_from_the_variable(tmp_path):
    """WAITS sets the number of attempts and the wait before each new one."""
    done, calls, sleeps, _ = _step(tmp_path, *[REFUSED] * 3, waits='0 0')
    assert (done.returncode, len(calls), sleeps) == (1, 3, [0, 0])
    assert 'not reachable' in done.stdout
