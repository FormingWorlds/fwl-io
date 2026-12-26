"""Tests for :mod:`fwl_io.relocate`, moving a legacy tree into the current layout.

The contract exercised here is that files move only when they are provably the
files the registry describes, that everything else is reported and left exactly
as it was, and that a command whose whole job is moving data on disk cannot
delete anything the user still has.

No test here touches the network. Every fetcher a check might build is pointed
at a closed port, and the relocation path itself never downloads.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from fwl_io.relocate import (
    _LAYOUT_RESOURCE,
    ABSENT,
    ALREADY_CURRENT,
    INCOMPLETE,
    MISMATCH,
    MOVED,
    READY,
    UNRESOLVABLE,
    Relocation,
    plan_relocations,
    relocate_all,
)

pytestmark = [pytest.mark.unit, pytest.mark.timeout(30)]

# A dataset that really did move, so the legacy path under test is the one the
# shipped table records rather than one invented for the test.
KEY = 'star.tracks.baraffe_2015'
RECID = '15729114'
ZENODO = f'10.5281/zenodo.{RECID}'
LEGACY = 'stellar_evolution_tracks/Baraffe'
TARGET = f'star/tracks/baraffe_2015/r{RECID}'

# Two files of different lengths and contents, so a move that paired a name
# with the wrong digest could not pass by coincidence.
CONTENTS = {'BHAC15_tracks.dat': b'0.1 0.2 0.3\n', 'notes.txt': b'9.87\n'}


def _digests(names=None, contents=None):
    source = CONTENTS if contents is None else contents
    chosen = source if names is None else {n: source[n] for n in names}
    return {n: f'sha256:{hashlib.sha256(b).hexdigest()}' for n, b in chosen.items()}


def _install_manifest(monkeypatch, tmp_path, *, with_registry=True, contents=None):
    """Install a manifest declaring the migrated dataset, and its registry."""
    manifest = tmp_path / 'manifest.toml'
    manifest.write_text(f'[{KEY}]\nzenodo = "{ZENODO}"\nrequired_by = ["mors"]\n')
    if with_registry:
        lines = ''.join(f'{n} {d}\n' for n, d in sorted(_digests(contents=contents).items()))
        (tmp_path / f'{KEY}.registry.txt').write_text(lines)

    class _EP:
        name = 'demoprovider'

        def load(self):
            return lambda: manifest

    monkeypatch.setattr('fwl_io.manifest.entry_points', lambda group: [_EP()])
    return manifest


def _populate(directory, names=None, corrupt=()):
    directory.mkdir(parents=True, exist_ok=True)
    for name in CONTENTS if names is None else names:
        body = b'not the recorded contents\n' if name in corrupt else CONTENTS[name]
        (directory / name).write_bytes(body)


def test_a_verified_legacy_tree_moves_and_leaves_nothing_behind(tmp_path, monkeypatch):
    """Files that match the registry move, and the emptied directories go.

    Tidying the tree is the whole point of the command, so an empty
    ``stellar_evolution_tracks`` left standing afterwards would mean the user
    still has to finish the job by hand.
    """
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / LEGACY)

    report = relocate_all(data_root=root)

    assert [e.state for e in report.entries] == [MOVED]
    for name, body in CONTENTS.items():
        assert (root / TARGET / name).read_bytes() == body, 'contents must survive the move'
    assert not (root / LEGACY).exists()
    assert not (root / 'stellar_evolution_tracks').exists(), 'the emptied parent goes too'
    assert root.is_dir(), 'the data root is not a leftover of the old layout'


def test_a_file_that_differs_from_the_registry_stops_the_move(tmp_path, monkeypatch):
    """A tree that is not what it claims is reported, and nothing is touched.

    Moving first and hashing afterwards would turn a stale copy into a stale
    copy at the location the fetcher now trusts, which is worse than leaving
    it where a reader can still tell it is old.
    """
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / LEGACY, corrupt=['notes.txt'])

    report = relocate_all(data_root=root)

    assert [e.state for e in report.entries] == [MISMATCH]
    assert report.faults, 'a legacy tree that cannot be moved has to fail the run'
    assert (root / LEGACY / 'notes.txt').read_bytes() == b'not the recorded contents\n'
    assert (root / LEGACY / 'BHAC15_tracks.dat').is_file(), 'the sound file stays put as well'
    assert not (root / TARGET).exists(), 'no half-move: the target is not created'


def test_a_legacy_tree_missing_a_file_moves_the_present_one_and_reports_the_rest(
    tmp_path, monkeypatch
):
    """A partial legacy tree moves the file it has and leaves the rest to the fetcher.

    Moving only what is present and verified is the common case for a record
    a model fetches only part of; the fetcher fills in what is absent at the
    new location afterwards, which is what the module docstring describes.
    """
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / LEGACY, names=['BHAC15_tracks.dat'])

    report = relocate_all(data_root=root)

    assert [e.state for e in report.entries] == [MOVED]
    assert '1 of 2 file(s) present and verified' in report.entries[0].detail
    assert '1 absent' in report.entries[0].detail
    assert (root / TARGET / 'BHAC15_tracks.dat').read_bytes() == CONTENTS['BHAC15_tracks.dat']
    assert not (root / TARGET / 'notes.txt').exists()
    assert not (root / LEGACY).exists(), 'the moved file must not leave a half-empty legacy dir'


def test_a_present_file_that_mismatches_still_blocks_a_partial_move(tmp_path, monkeypatch):
    """A present-but-corrupt file blocks the move even though another file is simply absent.

    An absent file must never mask a corrupt one: verifying only the files
    that happen to be present would let a partial, damaged tree move on the
    strength of the files it never had a chance to get wrong.
    """
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / LEGACY, names=['BHAC15_tracks.dat'], corrupt=['BHAC15_tracks.dat'])

    report = relocate_all(data_root=root)

    assert [e.state for e in report.entries] == [MISMATCH]
    assert report.faults
    assert (root / LEGACY / 'BHAC15_tracks.dat').read_bytes() == b'not the recorded contents\n'
    assert not (root / TARGET).exists()


@pytest.mark.parametrize('overlap', [True, False])
def test_repeat_move_with_an_intact_subset_or_unrelated_files(tmp_path, monkeypatch, overlap):
    """Files left on purpose cannot make the second run fail."""
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / LEGACY)
    if overlap:
        _populate(root / TARGET, names=['notes.txt'])
    else:
        (root / LEGACY / 'README').write_bytes(b'keep')

    assert relocate_all(data_root=root).moved
    report = relocate_all(data_root=root)
    assert report.ok and not report.moved
    assert not report.redundant
    assert 'BHAC15_tracks.dat' in report.entries[0].detail
    if not overlap:
        assert 'README' in report.entries[0].detail
        assert (root / LEGACY / 'README').read_bytes() == b'keep'


def test_old_curves_exchanged_beside_complete_target(tmp_path, monkeypatch, capsys):
    """The CLI must name both curves even when the new copy is complete."""
    from fwl_io.cli import main

    curves = {'liquidus.dat': b'2000\n', 'solidus.dat': b'1500\n'}
    _install_manifest(monkeypatch, tmp_path, contents=curves)
    root = tmp_path / 'data'
    for folder in (LEGACY, TARGET):
        (root / folder).mkdir(parents=True)
    for name, old in zip(curves, reversed(curves), strict=True):
        (root / TARGET / name).write_bytes(curves[name])
        (root / LEGACY / name).write_bytes(curves[old])

    report = plan_relocations(data_root=root)
    assert report.redundant == ()
    assert [entry.state for entry in report.entries] == [MISMATCH]
    assert main(['relocate', '--data-root', str(root)]) == 1
    text = capsys.readouterr().out
    assert 'differ' in text and 'redundant' not in text
    for name, old in zip(curves, reversed(curves), strict=True):
        assert name in text
        assert (root / TARGET / name).read_bytes() == curves[name]
        assert (root / LEGACY / name).read_bytes() == curves[old]


@pytest.mark.parametrize('case', ['missing', 'extra', 'file_link', 'directory_link'])
def test_nonidentical_legacy_tree_beside_complete_target(tmp_path, monkeypatch, case):
    """A partial tree or another dataset in a shared folder precludes redundancy."""
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / TARGET)
    _populate(root / LEGACY)
    path = root / LEGACY / 'notes.txt'
    if case == 'missing':
        path.unlink()
    elif case == 'extra':
        path = root / LEGACY / 'other' / 'measurements.txt'
        path.parent.mkdir()
        path.write_bytes(b'keep')
    elif case == 'file_link':
        path.unlink()
        path.symlink_to(root / TARGET / 'notes.txt')
    else:
        path = root / LEGACY / 'other'
        path.symlink_to(root / TARGET, target_is_directory=True)

    report = relocate_all(data_root=root)
    assert report.redundant == ()
    label = {'missing': 'missing', 'file_link': 'symlink'}.get(case, 'extra')
    name = path.relative_to(root / LEGACY).as_posix()
    assert report.entries[0].detail.endswith(f'{label}: {name}; left alone')
    if case == 'file_link':
        assert report.entries[0].state == UNRESOLVABLE
    else:
        assert report.ok and report.entries[0].state == ALREADY_CURRENT
        closing = report.summary().splitlines()[-1]
        assert '1 dataset(s) with other legacy contents' in closing
        assert '0 left in place' not in closing
    assert not report.moved
    assert (root / TARGET / 'notes.txt').read_bytes() == CONTENTS['notes.txt']
    if case == 'extra':
        assert path.read_bytes() == b'keep'
    elif case == 'missing':
        assert not path.exists()
    else:
        assert path.is_symlink()


@pytest.mark.parametrize('name', ['./notes.txt', 'NOTES.TXT'])
def test_redundant_copy_uses_filesystem_spelling(tmp_path, monkeypatch, name):
    """The same registry path can have a different spelling on disk."""
    _install_manifest(monkeypatch, tmp_path, contents={name: CONTENTS['notes.txt']})
    root = tmp_path / 'data'
    _populate(root / TARGET, names=['notes.txt'])
    _populate(root / LEGACY, names=['notes.txt'])
    if not (root / LEGACY / name).is_file():
        pytest.skip('the two spellings name distinct files on this filesystem')
    report = plan_relocations(data_root=root)
    assert report.redundant == report.entries and len(report.redundant) == 1
    assert 'extra' not in report.entries[0].detail


def test_relocate_reports_each_difference_once(tmp_path, monkeypatch):
    """A changed file does not hide a missing file or an unrelated file."""
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / TARGET)
    name = 'BHAC15_tracks.dat'
    _populate(root / LEGACY, names=[name], corrupt=[name])
    (root / LEGACY / 'README').write_bytes(b'keep')
    report = relocate_all(data_root=root)
    assert not report.ok and report.faults == report.entries
    assert report.entries[0].state == MISMATCH
    assert report.entries[0].detail.endswith(
        f'files differ: {name}, missing: notes.txt, extra: README; left alone'
    )
    assert (root / LEGACY / 'README').read_bytes() == b'keep'


def test_relocate_names_a_regular_file_that_blocks_a_directory(tmp_path, monkeypatch):
    """A blocked path need not contain a symlink."""
    _install_manifest(monkeypatch, tmp_path, contents={'grid/data': b'data'})
    root = tmp_path / 'data'
    (root / TARGET / 'grid').mkdir(parents=True)
    (root / TARGET / 'grid/data').write_bytes(b'data')
    (root / LEGACY).mkdir(parents=True)
    (root / LEGACY / 'grid').write_bytes(b'keep')
    report = plan_relocations(data_root=root)
    assert report.entries[0].state == UNRESOLVABLE
    assert 'grid/data' in report.entries[0].detail
    assert 'not a directory' in report.entries[0].detail
    assert 'extra: grid' not in report.entries[0].detail
    assert (root / LEGACY / 'grid').read_bytes() == b'keep'


def test_relocate_does_not_look_behind_a_linked_folder(tmp_path, monkeypatch):
    """A folder missing behind a link is not reported as unreadable."""
    _install_manifest(monkeypatch, tmp_path, contents={'grid/low/data': b'data'})
    root = tmp_path / 'data'
    (root / TARGET / 'grid/low').mkdir(parents=True)
    (root / TARGET / 'grid/low/data').write_bytes(b'data')
    (root / LEGACY).mkdir(parents=True)
    (root / 'empty').mkdir()
    (root / LEGACY / 'grid').symlink_to(root / 'empty', target_is_directory=True)
    (entry,) = plan_relocations(data_root=root).entries
    assert entry.state == UNRESOLVABLE
    assert 'parent is a symlink or not a directory: grid/low/data' in entry.detail
    assert 'unreadable' not in entry.detail


def test_relocate_matches_unicode_only_when_the_names_refer_to_one_file(tmp_path, monkeypatch):
    """The filesystem decides whether two spellings name the same file."""
    name = 'café.txt'
    disk = 'cafe\u0301.txt'
    _install_manifest(monkeypatch, tmp_path, contents={name: b'data'})
    root = tmp_path / 'data'
    for folder, filename in [(LEGACY, disk), (TARGET, name)]:
        (root / folder).mkdir(parents=True)
        (root / folder / filename).write_bytes(b'data')
    report = plan_relocations(data_root=root)
    if (root / LEGACY / name).exists():
        assert report.redundant == report.entries and len(report.redundant) == 1
        os.link(root / LEGACY / disk, root / LEGACY / '000other')
        updated = plan_relocations(data_root=root)
        assert not updated.redundant
        assert updated.entries[0].detail.endswith('extra: 000other; left alone')
    else:
        assert not report.redundant
        assert f'extra: {disk}' in report.entries[0].detail


def test_relocate_counts_a_second_hard_link_as_extra(tmp_path, monkeypatch):
    """A second directory entry remains an extra file even with the same inode."""
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    for folder in (LEGACY, TARGET):
        _populate(root / folder)
    os.link(root / LEGACY / 'notes.txt', root / LEGACY / 'other')
    report = plan_relocations(data_root=root)
    assert not report.redundant and 'extra: other' in report.entries[0].detail


@pytest.mark.parametrize('hard_link', [True, False])
def test_an_extra_file_differs_from_another_spelling(tmp_path, monkeypatch, hard_link):
    """A volume can keep upper and lower case apart but join the two forms of an accent."""
    from fwl_io import relocate

    held, disk, other = 'caf\u00e9', 'cafe\u0301', 'CAF\u00c9'
    (tmp_path / disk).write_bytes(b'data')
    if (tmp_path / other).exists():
        pytest.skip('upper and lower case name one file on this filesystem')
    if hard_link:
        os.link(tmp_path / disk, tmp_path / other)
    else:
        (tmp_path / other).write_bytes(b'other')
    lstat = Path.lstat

    def joined(path):
        """Find the registered spelling under the name on disk."""
        return lstat(path.with_name(disk) if path.name == held else path)

    monkeypatch.setattr(Path, 'lstat', joined)
    extra, unreadable = relocate._extra_files(tmp_path, {held}, set())
    assert len(extra) == 1 and not unreadable
    assert hard_link or extra == {other}


@pytest.mark.parametrize('kind', ['directory', 'fifo'])
def test_relocate_reports_nonregular_entries_once(tmp_path, monkeypatch, kind):
    """Classify a directory or pipe separately from a checksum mismatch."""
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / TARGET)
    _populate(root / LEGACY, names=['BHAC15_tracks.dat'])
    path = root / LEGACY / 'notes.txt'
    if kind == 'directory':
        path.mkdir()
    else:
        os.mkfifo(path)
    report = plan_relocations(data_root=root)
    assert report.entries[0].state == UNRESOLVABLE
    assert report.entries[0].detail.endswith('not a regular file: notes.txt; left alone')
    assert 'files differ' not in report.summary()


def test_relocate_skips_a_linked_parent_of_the_old_folder(tmp_path, monkeypatch):
    """Do not list the contents of an unrelated folder through a link."""
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / TARGET)
    _populate(root / 'elsewhere/Baraffe')
    (root / 'elsewhere/Baraffe/secret-sentinel.txt').touch()
    (root / 'stellar_evolution_tracks').symlink_to(root / 'elsewhere', target_is_directory=True)
    report = plan_relocations(data_root=root)
    assert report.entries[0].state == UNRESOLVABLE
    assert 'secret-sentinel.txt' not in report.summary()
    assert 'parent' in report.entries[0].detail


def test_legacy_comparison_never_walks_a_link(tmp_path):
    """Refuse a linked folder even when the link appears after the initial check."""
    from fwl_io.relocate import _compare_legacy

    folder = tmp_path / 'old'
    elsewhere = tmp_path / 'elsewhere'
    _populate(elsewhere)
    (elsewhere / 'secret-sentinel.txt').touch()
    folder.symlink_to(elsewhere, target_is_directory=True)
    state, detail = _compare_legacy(folder, _digests(), tmp_path)
    assert state == UNRESOLVABLE
    assert 'secret-sentinel.txt' not in detail


def test_relocate_keeps_checksum_differences_when_a_subfolder_is_unreadable(tmp_path, monkeypatch):
    """An incomplete walk must preserve the diagnosis for the registered files."""
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / TARGET)
    _populate(root / LEGACY, corrupt=['notes.txt'])
    from pathlib import Path

    private = root / LEGACY / 'private'
    private.mkdir()
    iterdir = Path.iterdir

    def deny_private(path):
        """Refuse to list just the private directory."""
        if path == private:
            raise PermissionError('cannot list private')
        return iterdir(path)

    monkeypatch.setattr(Path, 'iterdir', deny_private)
    report = plan_relocations(data_root=root)
    assert report.entries[0].state == UNRESOLVABLE
    assert 'files differ: notes.txt' in report.entries[0].detail
    assert 'unreadable: private' in report.entries[0].detail and not report.redundant


def test_a_tree_already_at_its_current_location_is_left_alone(tmp_path, monkeypatch):
    """A dataset that has already moved is not a fault, and the old copy survives.

    The redundant copy is named so the user can remove it, and not removed
    here: deleting data nobody asked to lose is not this command's business.
    """
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / TARGET)
    _populate(root / LEGACY)

    report = relocate_all(data_root=root)

    assert [e.state for e in report.entries] == [ALREADY_CURRENT]
    assert not report.faults, 'an already-tidy tree is a success'
    assert (root / LEGACY / 'notes.txt').is_file(), 'the redundant copy is reported, not deleted'
    assert 'redundant' in report.entries[0].detail
    # The closing line is all some readers see, and on a tree where everything
    # has already been refetched the old copies are the only thing to say.
    assert len(report.redundant) == 1
    assert 'still have an old copy on disk' in report.summary()


def test_a_current_tree_with_no_old_copy_beside_it_reports_nothing_to_reclaim(
    tmp_path, monkeypatch
):
    """Without the old directory there is no disk to reclaim, and none is claimed.

    The discriminating half of the case above: both report ``already-current``,
    so only the count separates a tree that still carries a duplicate from one
    that is genuinely finished.
    """
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / TARGET)

    report = relocate_all(data_root=root)

    assert [e.state for e in report.entries] == [ALREADY_CURRENT]
    assert report.redundant == ()
    assert 'still have an old copy on disk' not in report.summary()
    assert 'redundant' not in report.entries[0].detail


def test_nothing_on_disk_is_reported_absent_rather_than_missing(tmp_path, monkeypatch):
    """A machine that never had the legacy layout has nothing to relocate."""
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'

    report = relocate_all(data_root=root)

    assert [e.state for e in report.entries] == [ABSENT]
    assert not report.faults, 'never having had the old layout is not a fault'
    assert report.moved == () and report.ready == ()
    assert list(root.iterdir()) == [], 'a relocation must not create the tree it inspects'


def test_a_legacy_dir_holding_none_of_the_registry_is_a_fault(tmp_path, monkeypatch):
    """A legacy directory that exists but has none of the dataset's files is flagged, not ignored.

    This is not the same as never having had a legacy copy: something is there,
    and a reader needs to know it did not match rather than have it silently
    counted as nothing to do.
    """
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    (root / LEGACY).mkdir(parents=True)
    (root / LEGACY / 'unrelated_file.txt').write_bytes(b'not a registry file\n')

    report = relocate_all(data_root=root)

    assert [e.state for e in report.entries] == [INCOMPLETE]
    assert report.faults, 'a legacy directory present with none of its files is a fault'
    assert '0 of 2 file(s) present' in report.entries[0].detail
    assert (root / LEGACY / 'unrelated_file.txt').is_file()
    assert not (root / TARGET).exists()


def test_a_dry_run_reports_the_move_without_making_it(tmp_path, monkeypatch):
    """The plan names what would move, and the tree is untouched afterwards."""
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / LEGACY)
    before = {p.name: p.read_bytes() for p in sorted((root / LEGACY).iterdir())}

    report = relocate_all(data_root=root, dry_run=True)

    assert [e.state for e in report.entries] == [READY]
    assert report.ready and not report.moved
    after = {p.name: p.read_bytes() for p in sorted((root / LEGACY).iterdir())}
    assert after == before
    assert not (root / TARGET).exists()

    # Discrimination: the same call without dry_run does move it, so the
    # assertions above pin the flag and not some other refusal.
    assert relocate_all(data_root=root).moved
    assert (root / TARGET / 'notes.txt').is_file()


def test_a_platform_missing_a_safe_move_capability_refuses_that_dataset(tmp_path, monkeypatch):
    """A platform that cannot move directories safely refuses the affected dataset by name.

    The shared platform guard is checked at plan time for every dataset the
    hash check found ready, so a platform without a capability the move needs
    is refused cleanly there, before a move is attempted, rather than crashing
    part way through. A dry run reports the same refusal, so it never
    promises a move the real run cannot make.
    """
    import fwl_io.relocate as module

    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / LEGACY)
    monkeypatch.delattr(module.os, 'O_DIRECTORY', raising=False)

    plan = relocate_all(data_root=root, dry_run=True)
    report = relocate_all(data_root=root)

    for result in (plan, report):
        assert [e.state for e in result.entries] == [UNRESOLVABLE]
        assert 'relocation is not supported on this platform' in result.entries[0].detail
        assert 'O_DIRECTORY' in result.entries[0].detail
        assert not result.ok
        assert result.moved == ()
    assert (root / LEGACY / 'notes.txt').is_file(), 'nothing was touched'


def test_a_tidy_tree_is_not_refused_for_a_platform_capability_it_never_needed(
    tmp_path, monkeypatch
):
    """A platform missing a safe-move capability does not refuse a tree with nothing to move.

    The capability is only probed for a dataset the hash check already found
    ready; a tree where every dataset is absent or already at its current
    location never reaches that probe, so it is not refused over a
    limitation moving it would never actually hit.
    """
    import fwl_io.relocate as module

    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / TARGET)
    monkeypatch.delattr(module.os, 'O_DIRECTORY', raising=False)

    report = relocate_all(data_root=root)

    assert [e.state for e in report.entries] == [ALREADY_CURRENT]
    assert report.ok


LEAF_REASON = 'is a symlink, not a plain directory'
OPEN_REASON = 'cannot be safely opened'


@pytest.mark.parametrize('dry_run', [True, False], ids=['dry-run', 'real-run'])
def test_a_symlinked_legacy_directory_is_refused_at_plan_time(tmp_path, monkeypatch, dry_run):
    """A legacy directory that is itself a symlink is refused at the plan step, not the move.

    A symlinked directory whose target is a real, intact copy of the dataset
    inside the data root would otherwise hash as verified and only fail once
    the move tries to open it with a no-follow directory handle; refusing it
    here means the dry run tells the truth about what will happen.
    """
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    real = root / 'elsewhere'
    _populate(real)
    (root / LEGACY).parent.mkdir(parents=True, exist_ok=True)
    (root / LEGACY).symlink_to(real, target_is_directory=True)

    report = relocate_all(data_root=root, dry_run=dry_run)

    assert [e.state for e in report.entries] == [UNRESOLVABLE]
    assert LEAF_REASON in report.entries[0].detail
    assert not (root / TARGET).exists()
    assert (real / 'notes.txt').is_file()


def test_the_leaf_symlink_check_refuses_on_its_own(tmp_path):
    """``_classify`` refuses a symlinked legacy directory without the plan's open probe.

    The probe would refuse it anyway, so only a call to ``_classify`` alone
    can fail when this check is removed.
    """
    from fwl_io.relocate import _classify

    real = tmp_path / 'real'
    _populate(real)
    link = tmp_path / 'link'
    link.symlink_to(real, target_is_directory=True)

    state, detail, files = _classify(link, tmp_path / 'target', _digests(), True, tmp_path)

    assert state == UNRESOLVABLE
    assert LEAF_REASON in detail
    assert files == ()


@pytest.mark.parametrize('dry_run', [True, False], ids=['dry-run', 'real-run'])
def test_a_symlinked_ancestor_of_the_legacy_directory_is_refused_at_plan_time(
    tmp_path, monkeypatch, dry_run
):
    """A symlink higher up in legacy_dir's path is refused at plan time, not only the leaf.

    ``legacy_dir`` itself not being a symlink is not enough: the leaf check
    passes an intact-looking directory reached through a symlinked parent,
    and the same open the move uses is what refuses it, at plan time as well
    as when the move actually runs.
    """
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    real_parent = root / 'bigdisk'
    _populate(real_parent / 'Baraffe')
    (root / LEGACY).parent.symlink_to(real_parent, target_is_directory=True)

    report = relocate_all(data_root=root, dry_run=dry_run)

    assert [e.state for e in report.entries] == [UNRESOLVABLE]
    assert OPEN_REASON in report.entries[0].detail
    assert LEAF_REASON not in report.entries[0].detail
    assert not (root / TARGET).exists()
    assert (real_parent / 'Baraffe' / 'notes.txt').is_file()


def test_a_symlinked_registry_file_is_refused_rather_than_moved(tmp_path, monkeypatch):
    """A registry file that is a symlink is refused, even when its target's content matches.

    Hashing follows a symlink to its target, so a symlinked file would
    otherwise pass verification. Moving it would move the link itself, not
    the data it points to, and leave the target's real location untouched.
    """
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    legacy = root / LEGACY
    _populate(legacy)
    elsewhere = root / 'elsewhere.dat'
    elsewhere.write_bytes(CONTENTS['notes.txt'])
    (legacy / 'notes.txt').unlink()
    (legacy / 'notes.txt').symlink_to(elsewhere)

    report = relocate_all(data_root=root)

    assert [e.state for e in report.entries] == [UNRESOLVABLE]
    assert 'are symlinks' in report.entries[0].detail
    assert (legacy / 'notes.txt').is_symlink(), 'nothing was touched'
    assert (legacy / 'BHAC15_tracks.dat').is_file()
    assert not (root / TARGET).exists()


def test_a_dataset_whose_registry_is_missing_is_reported_not_moved(tmp_path, monkeypatch):
    """Without a registry there is nothing to verify against, so nothing moves.

    The files may well be the right ones, but a relocation that assumed so
    would be moving on the strength of a directory name.
    """
    _install_manifest(monkeypatch, tmp_path, with_registry=False)
    root = tmp_path / 'data'
    _populate(root / LEGACY)

    report = relocate_all(data_root=root)

    assert [e.state for e in report.entries] == [UNRESOLVABLE]
    assert report.faults
    assert (root / LEGACY / 'notes.txt').is_file(), 'an unverifiable tree stays where it is'
    assert not (root / TARGET).exists()


def test_a_manifest_that_did_not_load_keeps_the_report_from_reading_complete(tmp_path, monkeypatch):
    """An unread manifest may be the one declaring the tree still sitting there.

    Nothing moved and nothing was found, which on its own is exactly what a
    finished tree looks like. The manifest that failed has to be carried, or
    the command reports success over data it never considered.
    """
    manifest = tmp_path / 'manifest.toml'
    manifest.write_text('this is not valid toml [[[\n')

    class _EP:
        name = 'demoprovider'

        def load(self):
            return lambda: manifest

    monkeypatch.setattr('fwl_io.manifest.entry_points', lambda group: [_EP()])
    root = tmp_path / 'data'
    _populate(root / LEGACY)

    report = relocate_all(data_root=root)

    assert report.entries == (), 'no dataset was declared, so none could be considered'
    assert list(report.manifest_errors) == ['demoprovider']
    assert not report.ok, 'a report that looked at nothing must not read as a tidy tree'
    message = report.manifest_errors['demoprovider'].message
    assert f'demoprovider: MANIFEST FAILED TO LOAD, {message}' in report.summary()
    assert '1 manifest(s) left out, so this may be partial' in report.summary()
    assert (root / LEGACY / 'notes.txt').is_file(), 'the tree it could not judge is untouched'


def test_a_dataset_location_conflict_reads_not_used_not_failed_to_load(tmp_path, monkeypatch):
    """A cross-provider conflict is a different fault than an unread manifest, and reads as one.

    Both manifests here read fine; the fault is that two providers claim the
    same dataset location, which relocate must tell apart from a load failure
    in its summary, the same split check.py and the ``list`` command already make.
    """
    text = f'[{KEY}]\nzenodo = "{ZENODO}"\nrequired_by = ["mors"]\n'
    manifest_a = tmp_path / 'a' / 'manifest.toml'
    manifest_a.parent.mkdir(parents=True)
    manifest_a.write_text(text)
    manifest_b = tmp_path / 'b' / 'manifest.toml'
    manifest_b.parent.mkdir(parents=True)
    manifest_b.write_text(text)

    class _EPA:
        name = 'package-a'

        def load(self):
            return lambda: manifest_a

    class _EPB:
        name = 'package-b'

        def load(self):
            return lambda: manifest_b

    monkeypatch.setattr('fwl_io.manifest.entry_points', lambda group: [_EPA(), _EPB()])
    root = tmp_path / 'data'

    report = relocate_all(data_root=root)

    assert report.entries == (), 'both providers were dropped, so no dataset was declared'
    assert set(report.manifest_errors) == {'package-a', 'package-b'}
    assert not report.ok
    assert 'MANIFEST NOT USED' in report.summary()
    assert 'MANIFEST FAILED TO LOAD' not in report.summary()


def test_a_nested_member_leaves_no_husk_behind(tmp_path, monkeypatch):
    """A registry name may nest, and the emptied subdirectory goes too.

    Removing only the directories above the legacy one leaves an empty `sub/`
    inside it, which keeps the whole legacy tree standing and then reads on a
    later run as an old copy still holding data, when it holds nothing.
    """
    from fwl_io.relocate import MOVED, _move_one

    root = tmp_path / 'data'
    legacy = root / LEGACY
    (legacy / 'sub').mkdir(parents=True)
    (legacy / 'sub' / 'nested.dat').write_bytes(CONTENTS['notes.txt'])
    target = root / TARGET
    entry = Relocation(KEY, READY, legacy_dir=legacy, target_dir=target, files=('sub/nested.dat',))

    result = _move_one(entry, root)

    assert result.state == MOVED
    assert (target / 'sub' / 'nested.dat').read_bytes() == CONTENTS['notes.txt']
    assert not legacy.exists(), 'the emptied subdirectory must not keep the tree alive'
    assert not (root / 'stellar_evolution_tracks').exists()


@pytest.mark.parametrize('escape', ['relative', 'absolute'], ids=['dot-dot', 'absolute'])
def test_files_outside_the_data_root_are_never_moved(tmp_path, escape):
    """A legacy path leaving the root is refused rather than followed.

    The table ships with the package, but it still becomes a path that files
    are moved out of, so it gets the same suspicion as a name inside a stamp.
    A symlinked legacy directory escapes the same way and only shows it when
    the path is resolved.
    """
    from fwl_io.relocate import _move_one

    root = tmp_path / 'data'
    root.mkdir()
    outside = tmp_path / 'outside_dataset'
    outside.mkdir()
    (outside / 'a.dat').write_bytes(CONTENTS['notes.txt'])
    legacy = root / '../outside_dataset' if escape == 'relative' else outside
    entry = Relocation(KEY, READY, legacy_dir=legacy, target_dir=root / TARGET, files=('a.dat',))

    result = _move_one(entry, root)

    assert result.state == UNRESOLVABLE
    assert 'outside the data root' in result.detail
    assert (outside / 'a.dat').is_file(), 'the file outside the root is untouched'
    assert not (root / TARGET).exists()


def test_the_shipped_table_is_filtered_at_the_point_it_is_read(monkeypatch):
    """An entry naming a path outside the root is dropped, not merely asserted about.

    A test over the shipped file proves what ships today; this proves the code
    refuses a bad entry, which is what protects a tree if the file ever changes.
    """
    import fwl_io.relocate as module

    table = '[legacy]\n"a.b" = "../escape"\n"c.d" = "/etc"\n"e.f" = "good/place"\n'

    class _Resource:
        def read_text(self):
            return table

    class _Package:
        def joinpath(self, name):
            return _Resource()

    monkeypatch.setattr(module, 'files', lambda package: _Package())

    kept, error = module._legacy_locations()

    assert error is None, 'a readable table reports no error'
    assert kept == {'e.f': 'good/place'}, 'only the contained entry survives'


def test_a_dataset_with_no_legacy_location_is_not_considered(tmp_path, monkeypatch):
    """A dataset created after the migration has no old location to leave.

    Its absence from the report is the point: the command speaks only about
    datasets that predate the layout, so a clean install has nothing to say.
    """
    manifest = tmp_path / 'manifest.toml'
    manifest.write_text('[atmos_chem.networks.demo]\nzenodo = "10.5281/zenodo.1234567"\n')

    class _EP:
        name = 'demoprovider'

        def load(self):
            return lambda: manifest

    monkeypatch.setattr('fwl_io.manifest.entry_points', lambda group: [_EP()])

    report = plan_relocations(data_root=tmp_path / 'data')

    assert report.entries == ()
    assert report.summary() == 'no dataset declares a legacy location'


def test_the_shipped_table_names_only_datasets_and_relative_locations():
    """Every entry is a dotted key and a location inside the data root.

    An absolute path or one climbing out of the root would be joined onto the
    tree and then walked, so the table is held to the same suspicion as any
    other file the package reads.
    """
    from pathlib import Path

    from fwl_io.relocate import _legacy_locations

    table, error = _legacy_locations()

    assert error is None, 'the shipped table has to be readable'

    assert table, 'the table has to declare the datasets that have already moved'
    for key, location in table.items():
        assert '.' in key, f'{key!r} is not a dotted dataset key'
        assert not Path(location).is_absolute(), f'{location!r} is absolute'
        assert '..' not in Path(location).parts, f'{location!r} climbs out of the data root'
        assert location.strip('/') == location, f'{location!r} is not a clean relative path'


DECOY = b'a decoy that must be neither moved nor overwritten\n'


def _decoys(outside):
    """Put a decoy under every registry name in ``outside``, a directory a symlink could reach."""
    outside.mkdir()
    for name in CONTENTS:
        (outside / name).write_bytes(DECOY)


def _assert_decoys_untouched(outside):
    assert sorted(p.name for p in outside.iterdir()) == sorted(CONTENTS)
    for name in CONTENTS:
        assert (outside / name).read_bytes() == DECOY, f'{name} was moved or overwritten'


def test_a_rollback_that_cannot_restore_is_reported_as_a_split_tree(tmp_path, monkeypatch):
    """When the files cannot be put back, say so rather than call it a failure.

    A plain failure means the tree is as it was and a rerun is the remedy. This
    one means the dataset is in two places at once, which no rerun fixes and a
    person has to look at, so it gets a state of its own.
    """
    import fwl_io.relocate as module
    from fwl_io.relocate import SPLIT, _move_one

    root = tmp_path / 'data'
    legacy = root / LEGACY
    _populate(legacy)
    real_replace = module.os.replace
    calls = []

    def failing_replace(src, dst, *, src_dir_fd=None, dst_dir_fd=None):
        calls.append((str(src), str(dst)))
        if len(calls) == 1:
            return real_replace(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)
        raise OSError(28, 'No space left on device')

    monkeypatch.setattr(module.os, 'replace', failing_replace)
    entry = Relocation(
        KEY,
        READY,
        legacy_dir=legacy,
        target_dir=root / TARGET,
        files=tuple(sorted(CONTENTS)),
    )

    result = _move_one(entry, root)

    assert result.state == SPLIT, 'a tree in two places is not the same as an untouched one'
    assert 'split between' in result.detail
    assert result.faulty
    assert len(calls) == 3, 'one move succeeded, one failed, one rollback was attempted'


def test_a_symlink_swapped_into_legacy_dir_during_rollback_is_refused(tmp_path, monkeypatch):
    """A legacy directory swapped for a symlink while rollback is restoring a file is refused.

    The restore goes through the same dir-fd primitive as the forward move, so
    a legacy directory replaced by a symlink between the first file's move and
    the rollback attempt is refused rather than followed: nothing is written
    outside the data root, and the outcome is SPLIT, not a silent FAILED that
    would read as the tree being back to how it started.
    """
    import fwl_io.relocate as module
    from fwl_io.relocate import SPLIT, _move_one

    root = tmp_path / 'data'
    legacy = root / LEGACY
    _populate(legacy)
    outside = tmp_path / 'outside'
    outside.mkdir()
    real_move = module._move_below_root
    calls = []

    def _fail_second_move(root_, src_parent, dst_parent, filename):
        calls.append(filename)
        if len(calls) != 2:
            # Every call but the one that fails goes to the real primitive, so
            # a pass means the real dir-fd guard refused the rollback.
            return real_move(root_, src_parent, dst_parent, filename)
        for entry in list(legacy.iterdir()):
            entry.unlink()
        legacy.rmdir()
        legacy.symlink_to(outside, target_is_directory=True)
        raise OSError(28, 'No space left on device')

    monkeypatch.setattr(module, '_move_below_root', _fail_second_move)
    entry = Relocation(
        KEY, READY, legacy_dir=legacy, target_dir=root / TARGET, files=tuple(sorted(CONTENTS))
    )

    result = _move_one(entry, root)

    assert result.state == SPLIT
    assert list(outside.iterdir()) == [], 'nothing may be written through the swapped-in symlink'
    assert legacy.is_symlink(), 'the swap itself is not undone; only the restore into it is refused'
    assert len(calls) == 3, 'one move succeeded, one failed, one real rollback was attempted'


def test_a_symlink_swapped_into_target_dir_during_rollback_is_refused(tmp_path, monkeypatch):
    """A target directory swapped for a symlink while rollback is reading it back is refused.

    The rollback reads the already-moved file out of target_dir, the same
    open the forward move used to write it; a target_dir replaced by a
    symlink before that read is refused rather than followed, so a swap on
    either side of a partial move is caught the same way.
    """
    import fwl_io.relocate as module
    from fwl_io.relocate import SPLIT, _move_one

    root = tmp_path / 'data'
    legacy = root / LEGACY
    _populate(legacy)
    target = root / TARGET
    outside = tmp_path / 'outside'
    _decoys(outside)
    real_move = module._move_below_root
    calls = []

    def _fail_second_move(root_, src_parent, dst_parent, filename):
        calls.append(filename)
        if len(calls) != 2:
            return real_move(root_, src_parent, dst_parent, filename)
        for entry in list(target.iterdir()):
            entry.unlink()
        target.rmdir()
        target.symlink_to(outside, target_is_directory=True)
        raise OSError(28, 'No space left on device')

    monkeypatch.setattr(module, '_move_below_root', _fail_second_move)
    entry = Relocation(
        KEY, READY, legacy_dir=legacy, target_dir=target, files=tuple(sorted(CONTENTS))
    )

    result = _move_one(entry, root)

    assert result.state == SPLIT
    _assert_decoys_untouched(outside)
    assert all(p.read_bytes() != DECOY for p in legacy.iterdir()), 'a decoy was read out'
    assert target.is_symlink(), (
        'the swap itself is not undone; only the restore out of it is refused'
    )
    assert len(calls) == 3, 'one move succeeded, one failed, one real rollback was attempted'


def test_a_rollback_restores_every_file_moved_before_the_failure(tmp_path, monkeypatch):
    """A move failing on the third of three files rolls every earlier one back, not just the first.

    The rollback loop walks everything already moved; a fix that only
    restored the most recent one would leave earlier files stranded in
    target_dir with no report naming them.
    """
    import fwl_io.relocate as module
    from fwl_io.relocate import FAILED, _move_one

    root = tmp_path / 'data'
    legacy = root / LEGACY
    names = ('a.dat', 'b.dat', 'c.dat')
    legacy.mkdir(parents=True)
    for name in names:
        (legacy / name).write_bytes(name.encode())
    real_move = module._move_below_root
    calls = []

    def _fail_third_move(root_, src_parent, dst_parent, filename):
        calls.append(filename)
        if len(calls) == 3:
            raise OSError(28, 'No space left on device')
        return real_move(root_, src_parent, dst_parent, filename)

    monkeypatch.setattr(module, '_move_below_root', _fail_third_move)
    entry = Relocation(KEY, READY, legacy_dir=legacy, target_dir=root / TARGET, files=names)

    result = _move_one(entry, root)

    assert result.state == FAILED
    for name in ('a.dat', 'b.dat'):
        assert (legacy / name).read_bytes() == name.encode(), f'{name} was not restored'
    assert list((root / TARGET).iterdir()) == [], 'the target holds nothing after a full rollback'


def test_a_registry_file_swapped_for_a_symlink_before_the_move_is_refused(tmp_path):
    """The move checks each entry is a plain file when it runs, not only when it was planned.

    The link points at a file inside the data root, so the containment check
    passes and only the recheck against the open directory handle refuses it.
    Nothing may move, and what moved before it is put back.
    """
    from fwl_io.relocate import FAILED, _move_one

    root = tmp_path / 'data'
    legacy = root / LEGACY
    _populate(legacy)
    elsewhere = root / 'elsewhere.dat'
    elsewhere.write_bytes(CONTENTS['notes.txt'])
    (legacy / 'notes.txt').unlink()
    (legacy / 'notes.txt').symlink_to(elsewhere)
    entry = Relocation(
        KEY, READY, legacy_dir=legacy, target_dir=root / TARGET, files=tuple(sorted(CONTENTS))
    )

    result = _move_one(entry, root)

    assert result.state == FAILED
    assert 'is not a plain file' in result.detail
    assert (legacy / 'notes.txt').is_symlink()
    assert (legacy / 'BHAC15_tracks.dat').read_bytes() == CONTENTS['BHAC15_tracks.dat']
    assert not any((root / TARGET / name).exists() for name in CONTENTS)


def test_a_symlink_swapped_into_legacy_dir_after_the_check_is_refused(tmp_path, monkeypatch):
    """A symlink swapped into legacy_dir between the containment check and the move is refused.

    Simulates the legacy directory being replaced by a symlink out of the
    data root in the window between ``_move_one``'s containment check and the
    directory-fd open that actually performs the move: the move must refuse
    rather than follow the swapped-in symlink, and nothing may land in, or be
    read from, the symlink's target.
    """
    import fwl_io.relocate as module
    from fwl_io.relocate import MOVED, _move_one

    root = tmp_path / 'data'
    legacy = root / LEGACY
    _populate(legacy)
    outside = tmp_path / 'outside'
    _decoys(outside)
    real_open = module._open_dir_below
    swapped = []

    def _swap_then_open(root_, parts):
        if not swapped and parts == tuple(LEGACY.split('/')):
            swapped.append(True)
            for entry in list(legacy.iterdir()):
                entry.unlink()
            legacy.rmdir()
            legacy.symlink_to(outside, target_is_directory=True)
        return real_open(root_, parts)

    monkeypatch.setattr(module, '_open_dir_below', _swap_then_open)
    entry = Relocation(
        KEY, READY, legacy_dir=legacy, target_dir=root / TARGET, files=tuple(sorted(CONTENTS))
    )

    result = _move_one(entry, root)

    assert result.state != MOVED
    _assert_decoys_untouched(outside)
    assert not any((root / TARGET / name).exists() for name in CONTENTS)


def test_a_failed_move_does_not_stop_the_others_from_being_tried(tmp_path, monkeypatch):
    """A dataset that fails to move does not keep the ones behind it from being attempted.

    Each dataset's move is independent of every other one, so a tree somebody
    already has to look at is no reason to leave the rest merely ready when
    they could just as well be moved too.
    """
    import fwl_io.relocate as module
    from fwl_io.relocate import FAILED, MOVED, RelocationReport

    planned = RelocationReport(
        (
            Relocation('a.first', READY, legacy_dir=tmp_path / 'l1', target_dir=tmp_path / 't1'),
            Relocation('b.second', READY, legacy_dir=tmp_path / 'l2', target_dir=tmp_path / 't2'),
        )
    )
    monkeypatch.setattr(module, 'plan_relocations', lambda data_root=None: planned)

    def _fake_move(entry, root):
        if entry.key == 'a.first':
            return Relocation(entry.key, FAILED, detail='disk full')
        return Relocation(entry.key, MOVED)

    monkeypatch.setattr(module, '_move_one', _fake_move)

    report = module.relocate_all(data_root=tmp_path)

    assert [e.state for e in report.entries] == [FAILED, MOVED]
    assert [e.key for e in report.moved] == ['b.second'], 'the second dataset was still attempted'
    assert len(report.faults) == 1


def test_pruning_never_removes_the_data_root(tmp_path):
    """The walk upward stops at the root even when the root is left empty.

    Discriminating on purpose: after a real move the root holds the new tree,
    so it is never a candidate for removal and the guard is never reached. Here
    it is the only thing standing between an emptied chain and the root itself.
    """
    from fwl_io.relocate import _prune

    root = tmp_path / 'data'
    nested = root / 'stellar_evolution_tracks' / 'Baraffe'
    nested.mkdir(parents=True)

    _prune(nested, root)

    assert not (root / 'stellar_evolution_tracks').exists(), 'the emptied chain goes'
    assert root.is_dir(), 'the root is not a leftover of the previous layout'
    assert list(root.iterdir()) == [], 'and it really was left empty, or this proves nothing'


def test_pruning_stops_at_a_parent_that_still_holds_something(tmp_path):
    """A shared parent survives while another dataset still lives under it."""
    from fwl_io.relocate import _prune

    root = tmp_path / 'data'
    legacy = root / 'stellar_evolution_tracks' / 'Baraffe'
    legacy.mkdir(parents=True)
    sibling = root / 'stellar_evolution_tracks' / 'Spada'
    sibling.mkdir()
    (sibling / 'keep.dat').write_bytes(b'x')

    _prune(legacy, root)

    assert not legacy.exists()
    assert (sibling / 'keep.dat').read_bytes() == b'x', 'the neighbour is untouched'
    assert (root / 'stellar_evolution_tracks').is_dir(), 'a parent still in use stays'


def test_two_datasets_sharing_one_legacy_directory_come_apart(tmp_path, monkeypatch):
    """Each dataset moves only the files its own registry names.

    A directory that held more than one dataset is the case where a prune
    keyed on the directory rather than on the files would take a neighbour's
    data with it, so the shared parent may go only once both have moved.
    """
    import fwl_io.relocate as module

    shared = 'stellar_evolution_tracks'
    first, second = 'star.tracks.baraffe_2015', 'star.tracks.spada_2013'
    monkeypatch.setattr(
        module, '_legacy_locations', lambda: ({first: shared, second: shared}, None)
    )

    manifest = tmp_path / 'manifest.toml'
    manifest.write_text(
        f'[{first}]\nzenodo = "10.5281/zenodo.15729114"\n\n'
        f'[{second}]\nzenodo = "10.5281/zenodo.7654321"\n'
    )
    (tmp_path / f'{first}.registry.txt').write_text(
        f'BHAC15_tracks.dat {_digests(["BHAC15_tracks.dat"])["BHAC15_tracks.dat"]}\n'
    )
    (tmp_path / f'{second}.registry.txt').write_text(
        f'notes.txt {_digests(["notes.txt"])["notes.txt"]}\n'
    )

    class _EP:
        name = 'demoprovider'

        def load(self):
            return lambda: manifest

    monkeypatch.setattr('fwl_io.manifest.entry_points', lambda group: [_EP()])
    root = tmp_path / 'data'
    _populate(root / shared)

    report = module.relocate_all(data_root=root)

    assert sorted(e.state for e in report.entries) == [MOVED, MOVED]
    assert (root / TARGET / 'BHAC15_tracks.dat').is_file()
    assert (root / 'star/tracks/spada_2013/r7654321/notes.txt').is_file()
    assert not (root / shared).exists(), 'the shared directory goes once both have moved'


def test_a_nested_name_reaching_outside_the_root_is_refused(tmp_path):
    """A symlinked component inside a member name escapes, and is caught.

    The directory holding it looks perfectly ordinary and passes every check
    on the directories alone, which is why the files are checked too: `rename`
    follows symlinks in the middle of a path, so the file that moves in is one
    from outside the tree and the original is gone.
    """
    from fwl_io.relocate import _move_one

    root = tmp_path / 'data'
    legacy = root / LEGACY
    legacy.mkdir(parents=True)
    outside = tmp_path / 'elsewhere'
    outside.mkdir()
    (outside / 'nested.dat').write_bytes(CONTENTS['notes.txt'])
    (legacy / 'sub').symlink_to(outside, target_is_directory=True)
    entry = Relocation(
        KEY, READY, legacy_dir=legacy, target_dir=root / TARGET, files=('sub/nested.dat',)
    )

    result = _move_one(entry, root)

    assert result.state == UNRESOLVABLE
    assert 'resolves outside the data root' in result.detail
    assert (outside / 'nested.dat').is_file(), 'the file outside the tree is untouched'
    assert not (root / TARGET / 'sub' / 'nested.dat').exists()


def test_a_symlink_in_the_legacy_tree_does_not_abort_the_prune(tmp_path):
    """One entry that cannot be removed must not stop the rest being removed.

    A symlink answers ``is_dir`` for whatever it points at and ``rmdir``
    refuses it, so treating that refusal as the end of the walk would leave
    every emptied directory standing while the command reported success.
    """
    from fwl_io.relocate import _prune

    root = tmp_path / 'data'
    legacy = root / LEGACY
    (legacy / 'aaa_empty_one').mkdir(parents=True)
    (legacy / 'aaa_empty_two').mkdir()
    # Empty on purpose: a symlink to a non-empty directory is skipped by the
    # emptiness test before the removal is ever tried, so it would prove nothing.
    elsewhere = tmp_path / 'elsewhere'
    elsewhere.mkdir()
    # Named to sort first, so the walk meets the symlink before the two empty
    # directories and an abort there would leave both of them standing.
    (legacy / 'zzz_link').symlink_to(elsewhere, target_is_directory=True)

    _prune(legacy, root)

    assert not (legacy / 'aaa_empty_one').exists(), 'the walk carried on past the symlink'
    assert not (legacy / 'aaa_empty_two').exists()
    assert (legacy / 'zzz_link').is_symlink(), 'the symlink itself is not ours to remove'
    assert elsewhere.is_dir(), 'and what it points at is not ours to remove either'


def test_a_table_value_that_is_not_a_path_is_dropped_not_raised(monkeypatch):
    """A non-string entry is refused before anything tries to build a path from it.

    Ordering matters here: constructing the path first raises ``TypeError`` out
    of the command, so the check that is meant to reject the value has to come
    before the value is used.
    """
    import fwl_io.relocate as module

    table = '[legacy]\n"a.b" = 42\n"c.d" = ["x"]\n"e.f" = "good/place"\n'

    class _Resource:
        def read_text(self):
            return table

    class _Package:
        def joinpath(self, name):
            return _Resource()

    monkeypatch.setattr(module, 'files', lambda package: _Package())

    assert module._legacy_locations() == ({'e.f': 'good/place'}, None)


def test_an_empty_registry_does_not_report_an_untouched_tree_as_moved(tmp_path, monkeypatch):
    """A dataset whose registry lists nothing is refused, not declared complete.

    Every comparison this module makes asks whether the tree holds what the
    registry lists, and over an empty registry each one is vacuously true. The
    legacy tree must survive the run for the report to have meant anything.
    """
    manifest = tmp_path / 'manifest.toml'
    manifest.write_text(f'[{KEY}]\nzenodo = "{ZENODO}"\nrequired_by = ["mors"]\n')
    (tmp_path / f'{KEY}.registry.txt').write_text('# no files\n')

    class _EP:
        name = 'demoprovider'

        def load(self):
            return lambda: manifest

    monkeypatch.setattr('fwl_io.manifest.entry_points', lambda group: [_EP()])

    legacy_dir = tmp_path / LEGACY
    _populate(legacy_dir)
    # The precondition the assertions below rest on: real files are present, so
    # a pass cannot come from an empty tree.
    assert (legacy_dir / 'BHAC15_tracks.dat').is_file()

    report = relocate_all(data_root=tmp_path)

    (entry,) = [e for e in report.entries if e.key == KEY]
    assert entry.state == UNRESOLVABLE, f'empty registry reported as {entry.state}'
    assert entry.state not in (MOVED, ALREADY_CURRENT, READY)
    assert 'empty registry' in entry.detail
    assert not report.ok
    for name, body in CONTENTS.items():
        assert (legacy_dir / name).read_bytes() == body
    assert not (tmp_path / TARGET).exists()


def test_an_archive_dataset_is_refused_rather_than_called_incomplete(tmp_path, monkeypatch):
    """An archive dataset's registry pins the archive, which a legacy tree never held.

    Hashing the tree against it would report an intact tree as incomplete, so
    the dataset is refused by name instead, and nothing is moved either way.
    """
    manifest = tmp_path / 'manifest.toml'
    manifest.write_text(f'[{KEY}]\nzenodo = "{ZENODO}"\nrequired_by = ["mors"]\nextract = "tar"\n')
    archive_digest = f'sha256:{hashlib.sha256(b"packed").hexdigest()}'
    (tmp_path / f'{KEY}.registry.txt').write_text(f'bundle.tar.gz {archive_digest}\n')

    class _EP:
        name = 'demoprovider'

        def load(self):
            return lambda: manifest

    monkeypatch.setattr('fwl_io.manifest.entry_points', lambda group: [_EP()])

    legacy_dir = tmp_path / LEGACY
    _populate(legacy_dir)
    # The tree holds the extracted members, exactly as a real legacy tree does,
    # and never the archive the registry names.
    assert (legacy_dir / 'BHAC15_tracks.dat').is_file()
    assert not (legacy_dir / 'bundle.tar.gz').exists()

    report = relocate_all(data_root=tmp_path)

    (entry,) = [e for e in report.entries if e.key == KEY]
    assert entry.state == UNRESOLVABLE, f'archive dataset reported as {entry.state}'
    assert 'archive' in entry.detail
    for name, body in CONTENTS.items():
        assert (legacy_dir / name).read_bytes() == body
    assert not (tmp_path / TARGET).exists()


@pytest.mark.parametrize(
    ('table', 'why'),
    [
        ('[legacy]\n"a.b" = \n', 'unparseable TOML'),
        ('legacy = "not-a-table"\n', 'legacy is a string'),
        ('legacy = [1, 2]\n', 'legacy is an array'),
    ],
)
def test_an_unreadable_layout_table_reports_nothing_rather_than_raising(monkeypatch, table, why):
    """A table that will not load leaves no legacy locations, and no traceback.

    Every other unreadable input this command meets is carried in the report,
    so this one does not get to be the exception that aborts the run.
    """
    import fwl_io.relocate as module

    class _Resource:
        def read_text(self):
            return table

    class _Package:
        def joinpath(self, name):
            return _Resource()

    monkeypatch.setattr(module, 'files', lambda package: _Package())

    locations, error = module._legacy_locations()

    assert locations == {}, why
    assert error is not None, f'{why} was swallowed instead of being carried back'
    assert _LAYOUT_RESOURCE in error


def test_a_layout_table_that_did_not_load_is_not_reported_as_nothing_to_do(tmp_path, monkeypatch):
    """An unreadable table is carried into the report, not just logged.

    Returning no locations makes the run indistinguishable from a tidy tree
    with nothing left to move, which is the overstatement every other unreadable
    input here is refused for.
    """
    import fwl_io.relocate as module

    class _Resource:
        def read_text(self):
            return 'legacy = "not-a-table"\n'

    class _Package:
        def joinpath(self, name):
            return _Resource()

    monkeypatch.setattr(module, 'files', lambda package: _Package())

    report = module.plan_relocations(data_root=tmp_path)

    assert report.entries == (), 'nothing could be planned without the table'
    assert not report.ok, 'a run that read no table cannot report success'
    assert report.layout_error is not None
    summary = report.summary()
    assert 'LEGACY LAYOUT UNREADABLE' in summary
    assert summary != 'no dataset declares a legacy location', (
        'the failure reads exactly like a tree with nothing to do'
    )


def test_an_archive_dataset_with_no_legacy_tree_is_absent_not_a_fault(tmp_path, monkeypatch):
    """A refusal describes a tree that is there, never one that never existed.

    The archive and empty-registry refusals answer "this tree cannot be
    verified". With no legacy directory at all there is no tree to refuse, and
    a machine that never had the old layout must not fail the command forever.
    """
    manifest = tmp_path / 'manifest.toml'
    manifest.write_text(f'[{KEY}]\nzenodo = "{ZENODO}"\nrequired_by = ["mors"]\nextract = "tar"\n')
    archive_digest = f'sha256:{hashlib.sha256(b"packed").hexdigest()}'
    (tmp_path / f'{KEY}.registry.txt').write_text(f'bundle.tar.gz {archive_digest}\n')

    class _EP:
        name = 'demoprovider'

        def load(self):
            return lambda: manifest

    monkeypatch.setattr('fwl_io.manifest.entry_points', lambda group: [_EP()])

    # The precondition: no legacy tree anywhere, which is every machine that
    # installed after the layout changed.
    assert not (tmp_path / LEGACY).exists()

    report = relocate_all(data_root=tmp_path)

    (entry,) = [e for e in report.entries if e.key == KEY]
    assert entry.state == ABSENT, f'no legacy tree reported as {entry.state}'
    assert entry.state != UNRESOLVABLE
    assert report.ok, 'a machine that never had the old layout must not fail'


NESTED = {'x.dat': b'xx\n', 'sub/y.dat': b'yy\n'}


def test_a_second_run_after_a_partial_move_reports_no_fault(tmp_path, monkeypatch):
    """Running the move again after it moved only part of a tree is not a fault.

    The first run moves the one registry file the legacy directory held; a
    file that is not in the registry keeps the directory standing. On the next
    run the legacy directory holds none of the registry, but the target holds
    a verified part of it, so nothing is wrong and nothing is left to move.
    """
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / LEGACY, names=['BHAC15_tracks.dat'])
    (root / LEGACY / 'README').write_bytes(b'not in the registry\n')

    first = relocate_all(data_root=root)
    second = relocate_all(data_root=root)
    third = relocate_all(data_root=root)

    assert [e.state for e in first.entries] == [MOVED]
    for later in (second, third):
        assert [e.state for e in later.entries] == [ABSENT]
        assert later.ok and not later.faults
        assert '1 of 2 file(s) already at' in later.entries[0].detail
    assert (root / LEGACY / 'README').is_file()
    assert (root / TARGET / 'BHAC15_tracks.dat').read_bytes() == CONTENTS['BHAC15_tracks.dat']


def test_a_target_holding_only_a_corrupt_file_and_a_legacy_dir_with_none_is_still_a_fault(
    tmp_path, monkeypatch
):
    """The partial-target exemption needs at least one intact registry file at the target."""
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / TARGET, names=['notes.txt'], corrupt=['notes.txt'])
    (root / LEGACY).mkdir(parents=True)
    (root / LEGACY / 'README').write_bytes(b'not in the registry\n')

    report = relocate_all(data_root=root)

    assert [e.state for e in report.entries] == [INCOMPLETE]
    assert not report.ok
    assert 'notes.txt at' in report.entries[0].detail


@pytest.mark.parametrize('dry_run', [True, False], ids=['dry-run', 'real-run'])
def test_a_symlinked_directory_inside_a_registry_name_is_refused_at_plan_time(
    tmp_path, monkeypatch, dry_run
):
    """A symlinked subdirectory of the legacy tree is refused before the move, not during it.

    The link points at a directory inside the data root, so the containment
    check passes; the no-follow open the move makes refuses it, so the plan
    must too, or the dry run promises a move the real run cannot make.
    """
    _install_manifest(monkeypatch, tmp_path, contents=NESTED)
    root = tmp_path / 'data'
    legacy = root / LEGACY
    legacy.mkdir(parents=True)
    (legacy / 'x.dat').write_bytes(NESTED['x.dat'])
    (root / 'realsub').mkdir()
    (root / 'realsub' / 'y.dat').write_bytes(NESTED['sub/y.dat'])
    (legacy / 'sub').symlink_to(root / 'realsub', target_is_directory=True)

    report = relocate_all(data_root=root, dry_run=dry_run)

    assert [e.state for e in report.entries] == [UNRESOLVABLE]
    assert OPEN_REASON in report.entries[0].detail
    assert f'{legacy / "sub"} is a symlink' in report.entries[0].detail
    assert (legacy / 'x.dat').is_file() and (root / 'realsub' / 'y.dat').is_file()
    assert not (root / TARGET).exists()


@pytest.mark.parametrize('dry_run', [True, False], ids=['dry-run', 'real-run'])
def test_a_symlinked_ancestor_of_the_target_is_refused_at_plan_time(tmp_path, monkeypatch, dry_run):
    """A symlink on the target side, inside the data root, is refused at plan time as well."""
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / LEGACY)
    (root / 'bigdisk_star').mkdir()
    (root / 'star').symlink_to(root / 'bigdisk_star', target_is_directory=True)

    report = relocate_all(data_root=root, dry_run=dry_run)

    assert [e.state for e in report.entries] == [UNRESOLVABLE]
    assert OPEN_REASON in report.entries[0].detail
    assert f'{root / "star"} is a symlink' in report.entries[0].detail
    assert (root / LEGACY / 'notes.txt').is_file()
    assert list((root / 'bigdisk_star').iterdir()) == []


def test_a_target_file_that_differs_from_the_registry_is_never_overwritten(tmp_path, monkeypatch):
    """A file already at the target that is not the registry file blocks the dataset.

    The move replaces by name, so a differing target file would be lost, and a
    rollback after a later failure could not bring it back.
    """
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / LEGACY)
    _populate(root / TARGET, names=['BHAC15_tracks.dat'], corrupt=['BHAC15_tracks.dat'])

    report = relocate_all(data_root=root)

    assert [e.state for e in report.entries] == [MISMATCH]
    assert 'not overwritten' in report.entries[0].detail
    assert (root / TARGET / 'BHAC15_tracks.dat').read_bytes() == b'not the recorded contents\n'
    assert (root / LEGACY / 'BHAC15_tracks.dat').read_bytes() == CONTENTS['BHAC15_tracks.dat']
    assert not (root / TARGET / 'notes.txt').exists()


def test_a_target_file_that_matches_the_registry_is_skipped_not_replaced(tmp_path, monkeypatch):
    """A verified file already at the target counts as present and the rest still moves."""
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / LEGACY)
    _populate(root / TARGET, names=['BHAC15_tracks.dat'])

    plan = relocate_all(data_root=root, dry_run=True)
    report = relocate_all(data_root=root)

    assert plan.entries[0].files == ('notes.txt',)
    assert [e.state for e in report.entries] == [MOVED]
    assert (root / TARGET / 'notes.txt').read_bytes() == CONTENTS['notes.txt']
    assert (root / LEGACY / 'BHAC15_tracks.dat').is_file(), 'the duplicate is left alone'


def test_the_move_itself_refuses_to_overwrite_a_target_file(tmp_path):
    """The move re-checks the target when it runs, so a file that appeared after the plan stays."""
    from fwl_io.relocate import FAILED, _move_one

    root = tmp_path / 'data'
    legacy = root / LEGACY
    _populate(legacy)
    _populate(root / TARGET, names=['notes.txt'], corrupt=['notes.txt'])
    entry = Relocation(
        KEY, READY, legacy_dir=legacy, target_dir=root / TARGET, files=tuple(sorted(CONTENTS))
    )

    result = _move_one(entry, root)

    assert result.state == FAILED
    assert (root / TARGET / 'notes.txt').read_bytes() == b'not the recorded contents\n'
    for name in CONTENTS:
        assert (legacy / name).read_bytes() == CONTENTS[name], f'{name} was not restored'
    assert not (root / TARGET / 'BHAC15_tracks.dat').exists()


@pytest.mark.skipif(not hasattr(os, 'geteuid') or os.geteuid() == 0, reason='needs a non-root user')
def test_an_unreadable_legacy_parent_refuses_that_dataset_and_does_not_raise(tmp_path, monkeypatch):
    """A legacy parent this user cannot search is reported for that dataset, not raised."""
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / LEGACY)
    parent = root / LEGACY.split('/')[0]
    parent.chmod(0)
    try:
        plan = plan_relocations(data_root=root)
        report = relocate_all(data_root=root)
    finally:
        parent.chmod(0o755)

    for result in (plan, report):
        assert [e.state for e in result.entries] == [UNRESOLVABLE]
        assert 'cannot read' in result.entries[0].detail
        assert not result.ok
    assert (root / LEGACY / 'notes.txt').is_file()


def test_a_platform_without_dir_fd_moves_refuses_that_dataset(tmp_path, monkeypatch):
    """A platform that lacks directory-relative rename or mkdir is refused at plan time, by name."""
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / LEGACY)
    monkeypatch.setattr('fwl_io.fs_guard._DIR_FD_OK', False)

    plan = relocate_all(data_root=root, dry_run=True)
    report = relocate_all(data_root=root)

    for result in (plan, report):
        assert [e.state for e in result.entries] == [UNRESOLVABLE]
        assert 'relocation is not supported on this platform' in result.entries[0].detail
        assert 'dir_fd' in result.entries[0].detail
    assert (root / LEGACY / 'notes.txt').is_file(), 'nothing was touched'


@pytest.mark.parametrize(
    ('unsupported_calls', 'state'), [({2}, 'failed'), ({2, 3}, 'split')], ids=['restored', 'split']
)
def test_a_move_primitive_the_platform_lacks_is_a_failure_not_a_crash(
    tmp_path, monkeypatch, unsupported_calls, state
):
    """A NotImplementedError from the move, or from the rollback, is reported like an OSError."""
    import fwl_io.relocate as module
    from fwl_io.relocate import _move_one

    root = tmp_path / 'data'
    legacy = root / LEGACY
    _populate(legacy)
    real_replace = module.os.replace
    calls = []

    def _unsupported(*args, **kwargs):
        calls.append(args)
        if len(calls) in unsupported_calls:
            raise NotImplementedError('dir_fd unavailable on this platform')
        return real_replace(*args, **kwargs)

    monkeypatch.setattr(module.os, 'replace', _unsupported)
    entry = Relocation(
        KEY, READY, legacy_dir=legacy, target_dir=root / TARGET, files=tuple(sorted(CONTENTS))
    )

    result = _move_one(entry, root)

    assert result.state == state
    assert len(calls) == 3, 'one move, one that failed, one rollback'
    restored = state == 'failed'
    assert (legacy / 'BHAC15_tracks.dat').exists() == restored


@pytest.mark.parametrize(
    ('setup', 'state'),
    [
        (lambda root: _populate(root / LEGACY, corrupt=['notes.txt']), MISMATCH),
        (lambda root: (root / LEGACY).mkdir(parents=True), INCOMPLETE),
        (lambda root: _populate(root / TARGET), ALREADY_CURRENT),
        (lambda root: None, ABSENT),
    ],
    ids=['mismatch', 'incomplete', 'already-current', 'absent'],
)
def test_files_is_empty_for_every_state_but_ready(tmp_path, monkeypatch, setup, state):
    """``Relocation.files`` names what a move would move, so it is empty unless one would."""
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    setup(root)

    entry = plan_relocations(data_root=root).entries[0]

    assert entry.state == state
    assert entry.files == ()


def test_files_names_the_verified_subset_for_a_ready_dataset(tmp_path, monkeypatch):
    """A ready dataset lists only the present, verified files, not the whole registry."""
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / LEGACY, names=['notes.txt'])

    entry = plan_relocations(data_root=root).entries[0]

    assert entry.state == READY
    assert entry.files == ('notes.txt',)


def test_a_differing_target_file_the_legacy_tree_does_not_hold_is_named_not_called_absent(
    tmp_path, monkeypatch
):
    """A corrupt file at the target is named with its repair, on the run that moves and after it.

    The legacy tree holds only the other file, so nothing is overwritten and
    the move goes ahead. Once it has moved there is nothing left to do, so
    the next run is not a fault, and the detail never calls the file absent.
    """
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / LEGACY, names=['notes.txt'])
    (root / LEGACY / 'README').write_bytes(b'not in the registry\n')
    _populate(root / TARGET, names=['BHAC15_tracks.dat'], corrupt=['BHAC15_tracks.dat'])

    plan = relocate_all(data_root=root, dry_run=True).entries[0]
    first = relocate_all(data_root=root).entries[0]
    later = relocate_all(data_root=root)
    second = later.entries[0]

    assert (plan.state, first.state, second.state) == (READY, MOVED, ABSENT)
    assert later.ok and not later.faults
    for entry in (plan, first, second):
        assert 'BHAC15_tracks.dat at' in entry.detail
        assert 'differs from the registry' in entry.detail
        assert 'fwl-io check <model>", then "fwl-io fetch <model>' in entry.detail
    assert '0 absent' not in plan.detail and 'absent' not in plan.detail
    assert (root / TARGET / 'BHAC15_tracks.dat').read_bytes() == b'not the recorded contents\n'


@pytest.mark.skipif(not hasattr(os, 'geteuid') or os.geteuid() == 0, reason='needs a non-root user')
def test_an_unsearchable_target_directory_is_refused_not_read_as_empty(tmp_path, monkeypatch):
    """A target directory this user cannot search is reported, not treated as holding nothing."""
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / LEGACY)
    _populate(root / TARGET, names=['notes.txt'], corrupt=['notes.txt'])
    (root / TARGET).chmod(0o644)
    try:
        report = relocate_all(data_root=root, dry_run=True)
    finally:
        (root / TARGET).chmod(0o755)

    assert [e.state for e in report.entries] == [UNRESOLVABLE]
    assert 'cannot read' in report.entries[0].detail


def test_a_digest_algorithm_nobody_supports_refuses_that_dataset_and_does_not_raise(
    tmp_path, monkeypatch
):
    """A registry line with an unknown hash algorithm is reported for its dataset, not raised."""
    _install_manifest(monkeypatch, tmp_path)
    (tmp_path / f'{KEY}.registry.txt').write_text(
        'notes.txt blake9:abc\nBHAC15_tracks.dat blake9:abc\n'
    )
    root = tmp_path / 'data'
    _populate(root / LEGACY)

    report = relocate_all(data_root=root)

    assert [e.state for e in report.entries] == [UNRESOLVABLE]
    assert 'registry cannot be used' in report.entries[0].detail
    assert (root / LEGACY / 'notes.txt').is_file()


def test_the_target_probe_walks_what_exists_and_needs_the_root(tmp_path):
    """The probe stops at the first missing component below the root, but the root must exist."""
    from fwl_io.fs_guard import _probe_dir_below

    (tmp_path / 'a').mkdir()
    (tmp_path / 'b').symlink_to(tmp_path / 'a', target_is_directory=True)

    _probe_dir_below(tmp_path, ('a', 'missing', 'deeper'))
    with pytest.raises(OSError):
        _probe_dir_below(tmp_path, ('b', 'x'))
    with pytest.raises(FileNotFoundError):
        _probe_dir_below(tmp_path / 'no-such-root', ('a',))


def _unreadable_target(kind, target):
    """Make the target directory or one of its files unreadable; return the undo."""
    if kind == 'file':
        path = target / 'notes.txt'
        path.chmod(0)
        return lambda: path.chmod(0o644)
    mode = 0 if kind == 'dir-000' else 0o644
    target.chmod(mode)
    return lambda: target.chmod(0o755)


@pytest.mark.skipif(not hasattr(os, 'geteuid') or os.geteuid() == 0, reason='needs a non-root user')
@pytest.mark.parametrize('kind', ['dir-000', 'dir-644', 'file'])
def test_an_unreadable_target_is_no_fault_when_there_is_no_legacy_directory(
    tmp_path, monkeypatch, kind
):
    """A tree with nothing at the old location is tidy, whatever the target's permissions.

    On a shared data root another user's private dataset directory must not
    make ``fwl-io relocate`` exit 1 on a machine that never had the old
    layout. With an old directory present the same target is still refused,
    because a move cannot be judged safe without reading it.
    """
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / TARGET)
    undo = _unreadable_target(kind, root / TARGET)
    try:
        tidy = relocate_all(data_root=root)
        (root / LEGACY).mkdir(parents=True)
        _populate(root / LEGACY, names=['notes.txt'])
        blocked = relocate_all(data_root=root, dry_run=True)
    finally:
        undo()

    assert [e.state for e in tidy.entries] == [ABSENT]
    assert tidy.ok and not tidy.faults
    assert [e.state for e in blocked.entries] == [UNRESOLVABLE]
    assert not blocked.ok
    assert (root / LEGACY / 'notes.txt').is_file()


def test_a_target_outside_the_root_is_no_fault_when_there_is_no_legacy_directory(
    tmp_path, monkeypatch
):
    """Nothing can move without an old directory, so a target that escapes the root is moot."""
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    root.mkdir()
    elsewhere = tmp_path / 'elsewhere'
    elsewhere.mkdir()
    (root / 'star').symlink_to(elsewhere, target_is_directory=True)

    report = relocate_all(data_root=root)

    assert [e.state for e in report.entries] == [ABSENT]
    assert report.ok


def test_a_target_symlink_into_the_legacy_tree_is_not_counted_as_intact(tmp_path, monkeypatch):
    """A symlink at the target is an entry a move would replace, never a verified file.

    The links point at the legacy copies, which hash correctly, so following
    them reports the dataset as already current and the old copy as
    redundant; deleting it would then break the target.
    """
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / LEGACY)
    (root / TARGET).mkdir(parents=True)
    for name in CONTENTS:
        (root / TARGET / name).symlink_to(root / LEGACY / name)

    report = relocate_all(data_root=root)

    entry = report.entries[0]
    assert entry.state == MISMATCH
    assert 'BHAC15_tracks.dat, notes.txt' in entry.detail
    assert 'fwl-io check <model>' in entry.detail
    assert report.redundant == ()
    assert all((root / TARGET / n).is_symlink() for n in CONTENTS), 'nothing was replaced'
    assert all((root / LEGACY / n).is_file() for n in CONTENTS)


def test_a_target_symlink_to_a_matching_file_elsewhere_blocks_that_file_only(tmp_path, monkeypatch):
    """A symlink to an in-root file with the right contents still blocks the dataset.

    Skipping it as intact would leave the legacy copy orphaned while the
    report says that copy stays.
    """
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / LEGACY)
    (root / TARGET).mkdir(parents=True)
    (root / 'elsewhere.dat').write_bytes(CONTENTS['notes.txt'])
    (root / TARGET / 'notes.txt').symlink_to(root / 'elsewhere.dat')

    entry = relocate_all(data_root=root, dry_run=True).entries[0]

    assert entry.state == MISMATCH
    assert entry.detail.startswith('notes.txt at')
    assert entry.files == ()


def test_a_clash_names_the_blocking_target_file_and_the_repair(tmp_path, monkeypatch):
    """The refusal to overwrite says which target file blocks and how to repair it."""
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / LEGACY)
    _populate(root / TARGET, names=['notes.txt'], corrupt=['notes.txt'])

    entry = relocate_all(data_root=root, dry_run=True).entries[0]

    assert entry.state == MISMATCH
    assert entry.detail.startswith('notes.txt at ')
    assert 'not overwritten' in entry.detail
    assert 'repair with "fwl-io check <model>", then "fwl-io fetch <model>"' in entry.detail


def test_a_corrupt_legacy_copy_of_a_file_the_target_holds_is_named_as_such(tmp_path, monkeypatch):
    """A bad old copy of a file already intact at the target still blocks, and says why.

    Moving the good files past it would leave a stale duplicate behind, so the
    block stays; the detail says the bad file is only a copy.
    """
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / LEGACY, corrupt=['notes.txt'])
    _populate(root / TARGET, names=['notes.txt'])

    entry = relocate_all(data_root=root).entries[0]

    assert entry.state == MISMATCH
    assert 'notes.txt is a copy the target already holds intact' in entry.detail
    assert (root / LEGACY / 'BHAC15_tracks.dat').is_file(), 'nothing moved'


def _open_fds():
    return len(os.listdir('/dev/fd'))


@pytest.mark.parametrize('failing', ['open', 'mkdir'])
def test_the_directory_helpers_close_their_handle_on_any_exception(monkeypatch, tmp_path, failing):
    """A NotImplementedError from a dir_fd primitive must not leak the open directory handle."""
    import fwl_io.fs_guard as guard

    (tmp_path / 'a').mkdir()
    real_open = os.open
    calls = []

    def _open_fails_second(path, flags, *args, **kwargs):
        calls.append(path)
        if len(calls) == 2:
            raise NotImplementedError('dir_fd unavailable')
        return real_open(path, flags, *args, **kwargs)

    def _mkdir_unsupported(*args, **kwargs):
        raise NotImplementedError('dir_fd unavailable')

    if failing == 'open':
        monkeypatch.setattr(guard.os, 'open', _open_fails_second)
        helper, parts = guard._open_dir_below, ('a',)
    else:
        monkeypatch.setattr(guard.os, 'mkdir', _mkdir_unsupported)
        helper, parts = guard._open_or_make_dir_below, ('new',)
    before = _open_fds()

    for _ in range(5):
        calls.clear()
        with pytest.raises(NotImplementedError):
            helper(tmp_path, parts)

    assert _open_fds() == before


def test_relocation_does_not_need_the_capabilities_only_deletion_uses(tmp_path, monkeypatch):
    """A platform without flock or a symlink-safe rmtree can still relocate, not delete.

    A move opens directories with no-follow handles and renames within them;
    it never removes a tree or probes a fetch lock.
    """
    import fwl_io.fs_guard as guard

    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / LEGACY)
    monkeypatch.setattr(guard, '_RMTREE_IS_SAFE', False)
    monkeypatch.setattr(guard, 'fcntl', None)

    report = relocate_all(data_root=root)

    assert [e.state for e in report.entries] == [MOVED]
    refusal = guard._delete_unsupported()
    assert refusal is not None and 'flock' in refusal and 'rmtree' in refusal


SUBTREE = {'sub/a.dat': b'aaa\n', 'b.dat': b'bbbb\n'}


def _nested_legacy(root):
    for name, body in SUBTREE.items():
        path = root / LEGACY / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)


def _link_target_dir(root):
    """Tree A: the target directory is a symlink to the legacy directory."""
    (root / TARGET).parent.mkdir(parents=True)
    (root / TARGET).symlink_to(root / LEGACY, target_is_directory=True)


def _link_target_ancestor(root):
    """Tree C: ``star`` is a symlink, and the leaf directory below it links to legacy."""
    leaf = root / 'elsewhere' / 'tracks' / 'baraffe_2015' / f'r{RECID}'
    leaf.parent.mkdir(parents=True)
    leaf.symlink_to(root / LEGACY, target_is_directory=True)
    (root / 'star').symlink_to(root / 'elsewhere', target_is_directory=True)


def _link_target_subdir(root):
    """Tree N: ``target/sub`` is a symlink to ``legacy/sub``, below a plain target."""
    (root / TARGET).mkdir(parents=True)
    (root / TARGET / 'b.dat').write_bytes(SUBTREE['b.dat'])
    (root / TARGET / 'sub').symlink_to(root / LEGACY / 'sub', target_is_directory=True)


@pytest.mark.parametrize(
    'link',
    [_link_target_dir, _link_target_ancestor, _link_target_subdir],
    ids=['A', 'C', 'N'],
)
@pytest.mark.parametrize('dry_run', [True, False], ids=['dry-run', 'real-run'])
def test_a_symlinked_directory_on_the_target_path_is_never_counted_as_held(
    tmp_path, monkeypatch, link, dry_run
):
    """The target files reached through a symlinked directory are the legacy files themselves.

    Each tree resolves to the legacy copies, which hash correctly, so counting
    them as held reports the dataset as current and the only real copy as
    redundant; deleting it would then break the target.
    """
    _install_manifest(monkeypatch, tmp_path, contents=SUBTREE)
    root = tmp_path / 'data'
    _nested_legacy(root)
    link(root)

    report = relocate_all(data_root=root, dry_run=dry_run)

    [entry] = report.entries
    assert entry.state == UNRESOLVABLE, entry.detail
    assert report.redundant == ()
    assert 'redundant' not in entry.detail
    assert all((root / LEGACY / n).is_file() for n in SUBTREE), 'the real copy is untouched'


@pytest.mark.parametrize('present', [False, True], ids=['target-empty', 'target-files'])
def test_an_unusable_digest_with_no_legacy_directory_is_absent(tmp_path, monkeypatch, present):
    """With nothing to move, a registry digest nobody can hash is not this command's fault.

    ``fetch`` and ``check`` report the registry; failing here on the target
    files would contradict the rule that no legacy directory means no fault.
    """
    _install_manifest(monkeypatch, tmp_path)
    (tmp_path / f'{KEY}.registry.txt').write_text(
        'notes.txt blake9:abc\nBHAC15_tracks.dat blake9:abc\n'
    )
    root = tmp_path / 'data'
    if present:
        _populate(root / TARGET)
    root.mkdir(exist_ok=True)

    report = relocate_all(data_root=root)

    assert [e.state for e in report.entries] == [ABSENT]
    assert report.ok


def test_every_differing_file_is_named_in_sorted_order_and_the_verb_agrees(tmp_path, monkeypatch):
    """Two files in a detail are listed sorted with a plural verb, one with a singular verb."""
    import shutil

    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'

    def detail(legacy=(), target=(), bad_legacy=(), bad_target=()):
        shutil.rmtree(root, ignore_errors=True)
        _populate(root / LEGACY, names=legacy, corrupt=bad_legacy)
        if target:
            _populate(root / TARGET, names=target, corrupt=bad_target)
        return relocate_all(data_root=root, dry_run=True).entries[0].detail

    both = tuple(CONTENTS)
    registry = tmp_path / f'{KEY}.registry.txt'
    registry.write_text(''.join(reversed(registry.read_text().splitlines(keepends=True))))
    corrupt_legacy = detail(legacy=both, bad_legacy=both)
    assert '2 file(s) differ from the registry in ' in corrupt_legacy
    assert corrupt_legacy.endswith(': BHAC15_tracks.dat, notes.txt')

    clash = detail(legacy=both, target=both, bad_target=both)
    assert 'BHAC15_tracks.dat, notes.txt at ' in clash
    assert ' are not the registry files' in clash

    third = {**CONTENTS, 'third.txt': b'3\n'}
    _install_manifest(monkeypatch, tmp_path, contents=third)
    shutil.rmtree(root, ignore_errors=True)
    _populate(root / TARGET)
    for name in both:
        (root / LEGACY).mkdir(parents=True, exist_ok=True)
        (root / LEGACY / name).write_bytes(b'not the recorded contents\n')
    held = relocate_all(data_root=root, dry_run=True).entries[0].detail
    assert 'BHAC15_tracks.dat, notes.txt are copies the target already holds intact' in held

    one = detail(legacy=['notes.txt'], target=['notes.txt'], bad_target=['notes.txt'])
    assert 'notes.txt at ' in one and ' is not the registry file;' in one
    one = detail(legacy=['notes.txt'], target=['notes.txt'], bad_legacy=['notes.txt'])
    assert 'notes.txt is a copy the target already holds intact' in one


def test_a_leftover_directory_beside_two_differing_target_files_names_both(tmp_path, monkeypatch):
    """Differing target files are listed sorted, with a plural verb, beside a legacy leftover."""
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    (root / LEGACY).mkdir(parents=True)
    (root / LEGACY / 'README').write_bytes(b'not in the registry\n')
    _populate(root / TARGET, corrupt=list(CONTENTS))

    entry = relocate_all(data_root=root, dry_run=True).entries[0]

    assert entry.state == INCOMPLETE
    assert 'BHAC15_tracks.dat, notes.txt at ' in entry.detail
    assert ' differ from the registry, left alone' in entry.detail


def test_a_platform_without_a_no_follow_stat_refuses_that_dataset(tmp_path, monkeypatch):
    """The move stats without following a final symlink, so a platform lacking it is refused."""
    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    _populate(root / LEGACY)
    monkeypatch.setattr('fwl_io.fs_guard._NOFOLLOW_STAT_OK', False)

    report = relocate_all(data_root=root)

    assert [e.state for e in report.entries] == [UNRESOLVABLE]
    assert 'a no-follow stat' in report.entries[0].detail
    assert (root / LEGACY / 'notes.txt').is_file(), 'nothing was touched'


def test_a_file_at_the_destination_stops_the_move_and_loses_nothing(tmp_path):
    """A regular file already at a destination name is not replaced, and the move is undone."""
    from fwl_io.relocate import FAILED, _move_one

    root = tmp_path / 'data'
    _populate(root / LEGACY)
    _populate(root / TARGET, names=['notes.txt'], corrupt=['notes.txt'])
    entry = Relocation(
        KEY,
        READY,
        legacy_dir=root / LEGACY,
        target_dir=root / TARGET,
        files=tuple(sorted(CONTENTS)),
    )

    result = _move_one(entry, root)

    assert result.state == FAILED
    assert 'already exists at the destination' in result.detail
    assert (root / TARGET / 'notes.txt').read_bytes() == b'not the recorded contents\n'
    assert all((root / LEGACY / n).read_bytes() == CONTENTS[n] for n in CONTENTS)
    assert not (root / TARGET / 'BHAC15_tracks.dat').exists(), 'the first move was put back'


def _real_target(root, shape):
    """An intact target whose files live behind a symlinked directory, with no legacy tree."""
    elsewhere = root / 'elsewhere'
    if shape == 'A':
        (elsewhere / 'r').mkdir(parents=True)
        for name, body in SUBTREE.items():
            path = elsewhere / 'r' / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)
        (root / TARGET).parent.mkdir(parents=True)
        (root / TARGET).symlink_to(elsewhere / 'r', target_is_directory=True)
    elif shape == 'C':
        leaf = elsewhere / 'tracks' / 'baraffe_2015' / f'r{RECID}'
        for name, body in SUBTREE.items():
            (leaf / name).parent.mkdir(parents=True, exist_ok=True)
            (leaf / name).write_bytes(body)
        (root / 'star').symlink_to(elsewhere, target_is_directory=True)
    else:
        (elsewhere / 'sub').mkdir(parents=True)
        (elsewhere / 'sub' / 'a.dat').write_bytes(SUBTREE['sub/a.dat'])
        (root / TARGET).mkdir(parents=True)
        (root / TARGET / 'b.dat').write_bytes(SUBTREE['b.dat'])
        (root / TARGET / 'sub').symlink_to(elsewhere / 'sub', target_is_directory=True)


@pytest.mark.parametrize('shape', ['A', 'C', 'N'])
def test_an_intact_target_behind_a_symlinked_directory_stays_current_with_no_legacy(
    tmp_path, monkeypatch, shape
):
    """With no legacy tree nothing moves, so an intact target on a second volume stays current."""
    _install_manifest(monkeypatch, tmp_path, contents=SUBTREE)
    root = tmp_path / 'data'
    _real_target(root, shape)

    report = relocate_all(data_root=root)

    assert [e.state for e in report.entries] == [ALREADY_CURRENT]
    assert report.ok and report.redundant == ()


def _link_legacy_dir(root):
    """(a) The legacy directory is a symlink to the intact target directory."""
    (root / LEGACY).parent.mkdir(parents=True)
    (root / LEGACY).symlink_to(root / TARGET, target_is_directory=True)


def _link_legacy_ancestor(root):
    """(b) A legacy ancestor is a symlink to a directory whose leaf links to the target."""
    (root / 'elsewhere').mkdir()
    (root / 'elsewhere' / 'Baraffe').symlink_to(root / TARGET, target_is_directory=True)
    (root / 'stellar_evolution_tracks').symlink_to(root / 'elsewhere', target_is_directory=True)


def _link_legacy_subdir(root):
    """(c) A plain legacy directory whose ``sub`` is a symlink to the target's ``sub``."""
    (root / LEGACY).mkdir(parents=True)
    (root / LEGACY / 'b.dat').write_bytes(SUBTREE['b.dat'])
    (root / LEGACY / 'sub').symlink_to(root / TARGET / 'sub', target_is_directory=True)


@pytest.mark.parametrize(
    'link', [_link_legacy_dir, _link_legacy_ancestor, _link_legacy_subdir], ids=['a', 'b', 'c']
)
@pytest.mark.parametrize('dry_run', [True, False], ids=['dry-run', 'real-run'])
def test_a_legacy_copy_that_leads_back_to_the_target_is_never_called_redundant(
    tmp_path, monkeypatch, link, dry_run
):
    """Deleting a legacy copy that is a symlink into the target would delete the target itself."""
    _install_manifest(monkeypatch, tmp_path, contents=SUBTREE)
    root = tmp_path / 'data'
    for name, body in SUBTREE.items():
        (root / TARGET / name).parent.mkdir(parents=True, exist_ok=True)
        (root / TARGET / name).write_bytes(body)
    link(root)

    report = relocate_all(data_root=root, dry_run=dry_run)

    [entry] = report.entries
    assert entry.state == UNRESOLVABLE, entry.detail
    assert report.redundant == ()
    assert 'redundant' not in entry.detail
    assert all((root / TARGET / n).read_bytes() == b for n, b in SUBTREE.items())


def test_a_name_behind_a_symlinked_target_directory_is_not_counted_absent(tmp_path, monkeypatch):
    """A file not verified because its directory is a symlink is named, not left to be fetched."""
    _install_manifest(monkeypatch, tmp_path, contents=SUBTREE)
    root = tmp_path / 'data'
    (root / LEGACY).mkdir(parents=True)
    (root / LEGACY / 'b.dat').write_bytes(SUBTREE['b.dat'])
    (root / 'elsewhere').mkdir()
    (root / 'elsewhere' / 'a.dat').write_bytes(SUBTREE['sub/a.dat'])
    (root / TARGET).mkdir(parents=True)
    (root / TARGET / 'sub').symlink_to(root / 'elsewhere', target_is_directory=True)

    entry = relocate_all(data_root=root, dry_run=True).entries[0]

    assert entry.state == READY
    assert 'sub/a.dat at ' in entry.detail
    assert ' is behind a symlinked directory, not verified' in entry.detail
    assert 'absent' not in entry.detail


def test_a_registry_name_with_a_nul_byte_is_refused_not_reported_absent(tmp_path, monkeypatch):
    """A name that cannot be a path is a registry fault, whether or not a legacy tree exists."""
    _install_manifest(monkeypatch, tmp_path)
    (tmp_path / f'{KEY}.registry.txt').write_text('a\0b.dat sha256:aa\n')
    root = tmp_path / 'data'
    root.mkdir()

    report = relocate_all(data_root=root)

    assert [e.state for e in report.entries] == [UNRESOLVABLE]
    assert 'NUL byte' in report.entries[0].detail


def test_relocate_counts_a_blocker_under_another_spelling_once(tmp_path, monkeypatch):
    """Only an unrelated name counts as extra when a file blocks a parent."""
    _install_manifest(monkeypatch, tmp_path, contents={'grid/data': b'data'})
    root = tmp_path / 'data'
    (root / TARGET / 'grid').mkdir(parents=True)
    (root / TARGET / 'grid/data').write_bytes(b'data')
    folder = root / LEGACY
    folder.mkdir(parents=True)
    (folder / 'GRID').write_bytes(b'keep')
    (entry,) = plan_relocations(data_root=root).entries
    assert 'grid/data' in entry.detail
    if (folder / 'grid').exists():
        assert entry.state == UNRESOLVABLE
        assert 'extra: GRID' not in entry.detail
    else:
        assert 'extra: GRID' in entry.detail


def test_relocate_keeps_other_differences_if_a_file_disappears(tmp_path, monkeypatch):
    """An entry that vanishes during the scan cannot hide an extra file."""
    from fwl_io import relocate

    _install_manifest(monkeypatch, tmp_path)
    root = tmp_path / 'data'
    for folder in (LEGACY, TARGET):
        _populate(root / folder)
    (root / LEGACY / 'extra').write_bytes(b'keep')
    scan = relocate._extra_files

    def disappear(directory, held, skipped):
        """Remove a file between the checksum and the walk."""
        (directory / 'notes.txt').unlink()
        return scan(directory, held, skipped)

    monkeypatch.setattr(relocate, '_extra_files', disappear)
    (entry,) = plan_relocations(data_root=root).entries
    assert entry.state == UNRESOLVABLE
    assert 'unreadable: notes.txt' in entry.detail
    assert 'extra: extra' in entry.detail
