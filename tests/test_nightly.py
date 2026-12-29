"""Exercise the scheduled mirror step with offline command output."""

import os
import subprocess
from pathlib import Path
from textwrap import dedent

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.timeout(30)]
WORKFLOW = (Path(__file__).parents[1] / '.github/workflows/nightly.yml').read_text()
MIRROR_STEP = dedent(WORKFLOW.split('Check the DataverseNL mirror pins')[1].split('run: |')[1])


def test_only_monday_warns():
    """A manual run and the Wednesday schedule both require an answer."""
    assert WORKFLOW.count('- cron:') == 2
    for day in (1, 3):
        assert f"- cron: '17 3 * * {day}'" in WORKFLOW
    policy = (
        "FWL_UNANSWERED: ${{ github.event_name == 'schedule' && "
        "github.event.schedule == '17 3 * * 1' && 'warn' || 'fail' }}"
    )
    assert f'    env:\n      {policy}\n' in WORKFLOW
    assert 'workflow_dispatch:' in WORKFLOW
    assert 'continue-on-error' not in WORKFLOW
    assert (
        'run: pytest -s tests/test_live.py::test_committed_registries_match_live_zenodo_records'
        in WORKFLOW
    )
    assert 'Check the DataverseNL mirror pins\n        if: ${{ !cancelled() }}' in WORKFLOW


@pytest.mark.parametrize('policy', ['warn', 'fail'])
@pytest.mark.parametrize(
    'code, lines',
    [
        (0, ['PASS a']),
        (3, ['PASS a', 'UNREACHABLE b']),
        (4, ['UNREACHABLE a', 'UNREACHABLE b']),
        (124, ['UNREACHABLE a', 'UNCHECKED b']),
        (124, ['UNCHECKED a']),
        (124, ['FAIL a', 'UNCHECKED b']),
        (1, ['UNREACHABLE a', 'FAIL b']),
        (1, ['FAIL a']),
        (1, ['UNREACHABLE a']),
        (137, ['UNREACHABLE a']),
        (2, ['unexpected error']),
    ],
)
def test_mirror_verdict(tmp_path, policy, code, lines):
    """A timeout cannot hide a wrong pin. The summary includes unfinished pins."""
    summary = tmp_path / 'summary'
    summary.write_text('Earlier step\n')

    stub = 'fwl-io() { cat pins.txt; return ' + str(code) + '; }\n'
    (tmp_path / 'pins.txt').write_text('\n'.join(lines) + '\n')
    result = subprocess.run(
        ['bash', '-e', '-c', stub + MIRROR_STEP],
        cwd=tmp_path,
        env={**os.environ, 'FWL_UNANSWERED': policy, 'GITHUB_STEP_SUMMARY': str(summary)},
        capture_output=True,
        text=True,
    )
    transient = code in (3, 4, 124) and 'FAIL a' not in lines
    expected = 0 if transient and policy == 'warn' else code
    assert result.returncode == expected, result.stderr
    assert all(line in result.stdout for line in lines)
    missing = [f'- {line}' for line in lines if line.startswith('UN')]
    heading = ['### Mirror pins without an answer'] if missing else []
    assert summary.read_text().splitlines() == ['Earlier step', *heading, *missing]
    assert ('::warning::' in result.stdout) == (transient and policy == 'warn')


def test_mirror_output_must_be_saved(tmp_path):
    """An error from tee must fail the step even when all pins passed."""
    (tmp_path / 'mirrors.txt').mkdir()
    result = subprocess.run(
        ['bash', '-e', '-c', 'fwl-io() { echo PASS a; }\n' + MIRROR_STEP],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert 'PASS a' in result.stdout
    assert result.returncode == 1
