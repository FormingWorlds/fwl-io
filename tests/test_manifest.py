import io
import json
import pathlib
import re
import tarfile

import pooch
import pytest

from fwl_io import manifest
from fwl_io.fetch import create_fetcher
from fwl_io.manifest import (
    Dataset,
    ManifestSchemaError,
    discover_manifests,
    fetch_for,
    load_manifest,
    shared_manifest_path,
)
from fwl_io.registry import load_registry
from fwl_io.sync import sync_manifest

pytestmark = pytest.mark.unit

GOOD = """
[interior_lookup_tables.demo_eos]
name = "Demo equation of state"
zenodo = "10.5281/zenodo.1234567"
dataverse = "10.34894/ABCDEF"
required_by = ["aragog", "spider"]

[spectral_files.demo_band]
zenodo = "10.5281/zenodo.7654321"
"""


def _write(tmp_path, text):
    path = tmp_path / 'manifest.toml'
    path.write_text(text)
    return path


@pytest.mark.parametrize(
    ('kind', 'verdict'),
    [
        (manifest.ErrorKind.CONFLICT, 'NOT USED'),
        (manifest.ErrorKind.LOAD_FAILURE, 'FAILED TO LOAD'),
    ],
)
def test_a_provider_error_names_its_verdict_by_kind(kind, verdict):
    """A conflict reads ``NOT USED`` and a load failure ``FAILED TO LOAD``, the labels every
    report prints."""
    assert manifest.ProviderError(kind, 'why').verdict == verdict


def test_a_provider_error_prints_as_its_message_and_every_kind_has_a_label():
    """``str()`` and an f-string give the message, as when the reports held strings, and no
    kind lacks a label."""
    error = manifest.ProviderError(manifest.ErrorKind.CONFLICT, 'two claim x')
    assert str(error) == f'{error}' == 'two claim x'
    assert set(manifest._VERDICTS) == set(manifest.ErrorKind)


@pytest.mark.parametrize('report', ['CheckReport', 'RelocationReport', 'PruneReport'])
def test_a_report_labels_a_conflict_and_a_load_failure_each_by_its_kind(report):
    """One summary with both kinds prints each provider under its own label."""
    import fwl_io

    errors = {
        'a': manifest.ProviderError(manifest.ErrorKind.CONFLICT, 'claims x'),
        'b': manifest.ProviderError(manifest.ErrorKind.LOAD_FAILURE, 'no file'),
    }
    lines = getattr(fwl_io, report)(manifest_errors=errors).summary().splitlines()
    assert 'a: MANIFEST NOT USED, claims x' in lines
    assert 'b: MANIFEST FAILED TO LOAD, no file' in lines


def test_the_report_classes_resolve_their_provider_error_type():
    """The reports name ``ProviderError`` in their annotations, importable from the package
    and resolvable at runtime."""
    import typing

    import fwl_io
    from fwl_io.pins import MirrorReport

    for report in (fwl_io.CheckReport, fwl_io.RelocationReport, fwl_io.PruneReport, MirrorReport):
        hints = typing.get_type_hints(report)
        assert hints['manifest_errors'] == dict[str, fwl_io.ProviderError]
    assert fwl_io.ErrorKind.CONFLICT is manifest.ErrorKind.CONFLICT
    assert {'ProviderError', 'ErrorKind'} <= set(fwl_io.__all__)


def _discover():
    """Return discovery as ``(datasets per provider, message per provider left out)``."""
    result = manifest._discover_all()
    return result.found, {name: error.message for name, error in result.errors.items()}


def _load_failure(message):
    return manifest.ProviderError(manifest.ErrorKind.LOAD_FAILURE, message)


def test_nested_tables_load_with_dotted_keys(tmp_path):
    """A dataset table is identified by its Zenodo pin and keyed by its full path."""
    datasets = {ds.key: ds for ds in load_manifest(_write(tmp_path, GOOD))}
    assert set(datasets) == {'interior_lookup_tables.demo_eos', 'spectral_files.demo_band'}
    demo = datasets['interior_lookup_tables.demo_eos']
    assert demo.name == 'Demo equation of state'
    assert demo.required_by == ('aragog', 'spider')
    assert demo.registry_path.name == 'interior_lookup_tables.demo_eos.registry.txt'
    assert datasets['spectral_files.demo_band'].name == 'spectral_files.demo_band'


def test_subdir_is_derived_from_the_dotted_key(tmp_path):
    """The dataset location comes from the key, at the key's own depth."""
    manifest = '[star.tracks.baraffe_2015]\nzenodo = "10.5281/zenodo.15729114"\n'
    ds = load_manifest(_write(tmp_path, manifest))[0]
    assert ds.subdir == 'star/tracks/baraffe_2015'
    # A key of a different depth follows the same rule, so the derivation tracks
    # the key rather than assuming a fixed group/dataset nesting.
    shallow = load_manifest(_write(tmp_path, '[star.demo]\nzenodo = "10.5281/zenodo.1"\n'))[0]
    assert shallow.subdir == 'star/demo'
    assert shallow.registry_path.name == 'star.demo.registry.txt'


def test_explicit_subdir_rejected(tmp_path):
    """A manifest cannot declare a location that could drift from its key."""
    bad = '[g.d]\nsubdir = "somewhere/else"\nzenodo = "10.5281/zenodo.1"\n'
    with pytest.raises(ValueError, match='"subdir" is not a manifest field'):
        load_manifest(_write(tmp_path, bad))
    # The same table without the field loads, so the rejection is the field's doing.
    good = '[g.d]\nzenodo = "10.5281/zenodo.1"\n'
    assert load_manifest(_write(tmp_path, good))[0].subdir == 'g/d'


@pytest.mark.parametrize('value', ['"x"', '1', 'true', '["a", "b"]', '[]'])
def test_any_non_table_subdir_value_rejected(tmp_path, value):
    """Whatever type it is given, a declared location is still a declared location."""
    bad = f'[g.d]\nsubdir = {value}\nzenodo = "10.5281/zenodo.1"\n'
    with pytest.raises(ValueError, match='"subdir" is not a manifest field'):
        load_manifest(_write(tmp_path, bad))
    # Discrimination: dropping the line loads the same dataset at its key path,
    # so the value never quietly decides the location either.
    good = '[g.d]\nzenodo = "10.5281/zenodo.1"\n'
    assert load_manifest(_write(tmp_path, good))[0].subdir == 'g/d'


@pytest.mark.parametrize('value', ['"somewhere/else"', '1', 'true', '["a", "b"]', '[]'])
def test_subdir_at_the_manifest_root_rejected(tmp_path, value):
    """The field is refused outside any table too, where it would be dropped."""
    bad = f'subdir = {value}\n[g.d]\nzenodo = "10.5281/zenodo.1"\n'
    with pytest.raises(ValueError, match='the manifest root') as at_root:
        load_manifest(_write(tmp_path, bad))
    # The root has no key of its own, so it gets the general sentence rather than
    # the derived path a table is told to compare against.
    assert 'derived from its own table key' in str(at_root.value)
    in_table = f'[g.d]\nsubdir = {value}\nzenodo = "10.5281/zenodo.1"\n'
    with pytest.raises(ValueError) as at_table:
        load_manifest(_write(tmp_path, in_table))
    assert 'derived from its own table key' not in str(at_table.value)
    assert "'g/d'" in str(at_table.value)
    # A root-level scalar that is not "subdir" is still fine.
    good = 'schema_version = 1\n[g.d]\nzenodo = "10.5281/zenodo.1"\n'
    assert load_manifest(_write(tmp_path, good))[0].key == 'g.d'


def test_a_table_named_subdir_is_an_ordinary_directory_level(tmp_path):
    """The rejection is about a declared location, not about the word itself."""
    at_root = load_manifest(_write(tmp_path, '[subdir.demo]\nzenodo = "10.5281/zenodo.1"\n'))
    assert at_root[0].subdir == 'subdir/demo'
    nested = load_manifest(_write(tmp_path, '[g.d]\n[g.d.subdir]\nzenodo = "10.5281/zenodo.1"\n'))
    assert nested[0].subdir == 'g/d/subdir'
    # Discrimination: the same word as a field, not a table, is still refused.
    with pytest.raises(ValueError, match='"subdir" is not a manifest field'):
        load_manifest(_write(tmp_path, '[g.d]\nsubdir = "x"\nzenodo = "10.5281/zenodo.1"\n'))


@pytest.mark.parametrize(
    'manifest',
    [
        '[[subdir]]\nzenodo = "10.5281/zenodo.1"\n',
        '[g.d]\n[[g.d.subdir]]\nzenodo = "10.5281/zenodo.1"\n',
    ],
)
def test_array_of_tables_named_subdir_reports_the_structure(tmp_path, manifest):
    """A structural mistake is named as one, whatever the table is called."""
    with pytest.raises(ValueError, match='arrays of tables') as excinfo:
        load_manifest(_write(tmp_path, manifest))
    # Discrimination: the reader is not sent looking for a "subdir" field to
    # delete, since none was declared.
    assert 'not a manifest field' not in str(excinfo.value)


def test_subdir_on_a_grouping_table_rejected(tmp_path):
    """A location lifted up to a group level is refused, not quietly ignored."""
    bad = '[star]\nsubdir = "somewhere/else"\n[star.tracks_x]\nzenodo = "10.5281/zenodo.1"\n'
    with pytest.raises(ValueError, match='"subdir" is not a manifest field'):
        load_manifest(_write(tmp_path, bad))
    # Discrimination: without the stray field the same shape loads at its key path.
    good = '[star]\n[star.tracks_x]\nzenodo = "10.5281/zenodo.1"\n'
    assert load_manifest(_write(tmp_path, good))[0].subdir == 'star/tracks_x'


def test_keys_differing_only_in_case_rejected(tmp_path):
    """Two such keys share one directory and one registry file on macOS."""
    bad = '[g.Demo]\nzenodo = "10.5281/zenodo.1"\n[g.demo]\nzenodo = "10.5281/zenodo.2"\n'
    with pytest.raises(ValueError, match='differ only in case'):
        load_manifest(_write(tmp_path, bad))
    # Discrimination: keys that differ by more than case are independent datasets.
    good = '[g.demo_a]\nzenodo = "10.5281/zenodo.1"\n[g.demo_b]\nzenodo = "10.5281/zenodo.2"\n'
    assert len(load_manifest(_write(tmp_path, good))) == 2


def test_explicit_subdir_rejected_even_when_it_matches_the_key(tmp_path):
    """The field is refused outright, so no manifest can reintroduce the drift."""
    bad = '[g.d]\nsubdir = "g/d"\nzenodo = "10.5281/zenodo.1"\n'
    with pytest.raises(ValueError, match='"subdir" is not a manifest field') as excinfo:
        load_manifest(_write(tmp_path, bad))
    # The message names the derived location, which is what the author should
    # compare against before deleting the line.
    assert "'g/d'" in str(excinfo.value)


@pytest.mark.parametrize(
    ('segment', 'nearest_safe'),
    [
        ('a/b', 'a_b'),
        ('a\\\\b', 'a_b'),
        ('a.b', 'a_b'),
        ('', 'a'),
        (' ', '_'),
        ('a b', 'a_b'),
        ('-lead', '_lead'),
        ('naïve', 'naive'),
        ('demo\\n', 'demo'),
        ('\\ttab', 'tab'),
        ('a+b', 'a-b'),
    ],
)
def test_unsafe_key_segment_rejected(tmp_path, segment, nearest_safe):
    """A key segment that is not a plain directory name never reaches the data root."""
    bad = f'[g."{segment}"]\nzenodo = "10.5281/zenodo.1"\n'
    with pytest.raises(ValueError, match='not a valid directory name'):
        load_manifest(_write(tmp_path, bad))
    # A safe spelling of this very segment loads, so the rule bites on the
    # offending character rather than on the shape of the key around it. An
    # empty segment has no spelling of its own, so a bare letter stands in.
    good = f'[g.{nearest_safe}]\nzenodo = "10.5281/zenodo.1"\n'
    assert load_manifest(_write(tmp_path, good))[0].subdir == f'g/{nearest_safe}'


@pytest.mark.parametrize('segment', ['.', '..'])
def test_relative_path_segment_named_as_such(tmp_path, segment):
    """A path component as a key gets its own diagnosis, not the character rule."""
    bad = f'[g."{segment}"]\nzenodo = "10.5281/zenodo.1"\n'
    with pytest.raises(ValueError, match='relative-path component') as excinfo:
        load_manifest(_write(tmp_path, bad))
    # Discrimination: the generic character message would leave the reader
    # hunting for an illegal character in a segment made only of dots.
    assert 'not a valid directory name' not in str(excinfo.value)


def test_key_segment_rejects_a_trailing_control_character(tmp_path):
    """A newline is not a directory name, however the key spells it."""
    bad = '[g."demo\\n"]\nzenodo = "10.5281/zenodo.1234567"\n'
    with pytest.raises(ValueError, match='not a valid directory name'):
        load_manifest(_write(tmp_path, bad))
    # Discrimination: the same key without the control character loads, so the
    # rejection is about the newline and not about the segment 'demo'.
    good = '[g.demo]\nzenodo = "10.5281/zenodo.1234567"\n'
    assert load_manifest(_write(tmp_path, good))[0].subdir == 'g/demo'


def test_quoted_dotted_segment_does_not_silently_deepen_the_path(tmp_path):
    """A dot inside a quoted key would add a directory level, so it is refused."""
    bad = '[g."a.b"]\nzenodo = "10.5281/zenodo.1"\n'
    with pytest.raises(ValueError, match='not a valid directory name'):
        load_manifest(_write(tmp_path, bad))
    # A directory name carrying a dot has no spelling: the unquoted key below is a
    # different structure, two nested directories rather than one named 'a.b'.
    nested = '[g.a.b]\nzenodo = "10.5281/zenodo.1"\n'
    assert load_manifest(_write(tmp_path, nested))[0].subdir == 'g/a/b'


def test_dataset_without_zenodo_rejected(tmp_path):
    """A mirror alone does not make a dataset: the pin is what identifies one."""
    bad = '[g.d]\ndataverse = "10.34894/XYZ"\n'
    with pytest.raises(ValueError, match='has no "zenodo" key') as excinfo:
        load_manifest(_write(tmp_path, bad))
    # Discrimination: the table is not treated as a dataset with a bad pin, which
    # is what a discriminator keyed on "dataverse" would report instead.
    assert 'is not a Zenodo DOI' not in str(excinfo.value)
    # Adding the pin turns the same table into a dataset.
    good = '[g.d]\ndataverse = "10.34894/XYZ"\nzenodo = "10.5281/zenodo.1"\n'
    assert load_manifest(_write(tmp_path, good))[0].dataverse == '10.34894/XYZ'


def test_empty_zenodo_value_rejected_as_an_empty_pin(tmp_path):
    """An empty pin says the value is empty rather than naming a bad DOI."""
    bad = '[g.d]\nzenodo = ""\n'
    with pytest.raises(ValueError, match='the "zenodo" value is empty') as excinfo:
        load_manifest(_write(tmp_path, bad))
    # Discrimination: the empty value takes neither the malformed-DOI branch nor
    # the missing-key branch, so the message points at the value itself.
    assert 'is not a Zenodo DOI' not in str(excinfo.value)
    assert 'has no "zenodo" key' not in str(excinfo.value)


@pytest.mark.parametrize(
    'value', ['https://zenodo.org/records/1', '10.1234/other.repo', '10.5281/zenodo.abc']
)
def test_non_zenodo_doi_rejected(tmp_path, value):
    """Only a Zenodo version DOI pins a deposit, so nothing else is accepted."""
    bad = f'[g.d]\nzenodo = "{value}"\n'
    with pytest.raises(ValueError, match='not a Zenodo DOI'):
        load_manifest(_write(tmp_path, bad))
    # The well-formed pin of the same shape loads and keeps its record id.
    good = '[g.d]\nzenodo = "10.5281/zenodo.15729114"\n'
    assert load_manifest(_write(tmp_path, good))[0].zenodo.endswith('15729114')


@pytest.mark.parametrize('value', ['15729114', 'false', '0', '["a"]', '1.5'])
def test_non_string_zenodo_rejected(tmp_path, value):
    """A bare number is not a DOI, and must fail as a manifest error."""
    bad = f'[g.d]\nzenodo = {value}\n'
    with pytest.raises(ValueError, match='not a Zenodo DOI'):
        load_manifest(_write(tmp_path, bad))
    # Quoting the same digits as a full DOI is the accepted spelling.
    good = '[g.d]\nzenodo = "10.5281/zenodo.15729114"\n'
    assert load_manifest(_write(tmp_path, good))[0].key == 'g.d'


@pytest.mark.parametrize('value', ['42', 'true', '""', '"   "', '["a"]'])
def test_unusable_name_rejected(tmp_path, value):
    """A dataset label is author-supplied text, checked when the manifest loads."""
    bad = f'[g.d]\nname = {value}\nzenodo = "10.5281/zenodo.1"\n'
    with pytest.raises(ValueError, match='"name" must be non-empty text'):
        load_manifest(_write(tmp_path, bad))
    # An absent name falls back to the key rather than to an empty string, and a
    # name with text in it is kept as written.
    assert load_manifest(_write(tmp_path, '[g.d]\nzenodo = "10.5281/zenodo.1"\n'))[0].name == 'g.d'
    named = '[g.d]\nname = "Demo tracks"\nzenodo = "10.5281/zenodo.1"\n'
    assert load_manifest(_write(tmp_path, named))[0].name == 'Demo tracks'


@pytest.mark.parametrize(
    'value',
    ['"not-a-doi"', 'false', '0', '""', '"10.34894/AB junk"', r'"10.34894/AB\n"'],
)
def test_bad_dataverse_doi_rejected(tmp_path, value):
    """A mirror DOI is checked by type and in full, whitespace and all."""
    bad = f'[g.d]\nzenodo = "10.5281/zenodo.1"\ndataverse = {value}\n'
    with pytest.raises(ValueError, match='is not a DOI'):
        load_manifest(_write(tmp_path, bad))
    # The clean form of the same DOI loads and reaches the dataset unchanged.
    good = '[g.d]\nzenodo = "10.5281/zenodo.1"\ndataverse = "10.34894/ABCDEF"\n'
    assert load_manifest(_write(tmp_path, good))[0].dataverse == '10.34894/ABCDEF'


def test_dataset_without_a_mirror_still_loads(tmp_path):
    """An absent mirror is the normal case and stays absent, not falsified."""
    ds = load_manifest(_write(tmp_path, '[g.d]\nzenodo = "10.5281/zenodo.1"\n'))[0]
    assert ds.dataverse is None
    assert ds.zenodo == '10.5281/zenodo.1'


def test_trailing_newline_in_a_doi_rejected(tmp_path):
    """A DOI carrying a line break is not a DOI, and never reaches the fetcher."""
    bad = '[g.d]\nzenodo = "10.5281/zenodo.1234567\\n"\n'
    with pytest.raises(ValueError, match='not a Zenodo DOI'):
        load_manifest(_write(tmp_path, bad))
    # The same DOI without the break is accepted, so the rule is the whitespace.
    good = '[g.d]\nzenodo = "10.5281/zenodo.1234567"\n'
    assert load_manifest(_write(tmp_path, good))[0].zenodo == '10.5281/zenodo.1234567'


def test_dataset_rejects_positional_construction():
    """Fields are keyword-only, so a stale positional call cannot rebind them."""
    with pytest.raises(TypeError):
        Dataset('g.d', 'demo', '10.5281/zenodo.1')
    # The keyword form is the supported one and derives the location from the key.
    ds = Dataset(key='g.d', name='demo', zenodo='10.5281/zenodo.1')
    assert ds.subdir == 'g/d'


@pytest.mark.parametrize('value', ['"mors"', '[1, 2]', '["ok", 7]', '42'])
def test_bad_required_by_rejected(tmp_path, value):
    """Model names are text in a list: anything else matches no model at load."""
    bad = f'[g.d]\nzenodo = "10.5281/zenodo.1"\nrequired_by = {value}\n'
    with pytest.raises(ValueError, match='must be a list of model names'):
        load_manifest(_write(tmp_path, bad))
    # A well-formed list survives, so the guard is about the shape of the value.
    good = '[g.d]\nzenodo = "10.5281/zenodo.1"\nrequired_by = ["mors"]\n'
    assert load_manifest(_write(tmp_path, good))[0].required_by == ('mors',)


def test_dataset_with_subtable_rejected_not_silently_dropped(tmp_path):
    """A pinned table is a leaf, so nesting below it is a structural mistake."""
    bad = '[g.d]\nzenodo = "10.5281/zenodo.1"\n[g.d.meta]\nauthor = "someone"\n'
    with pytest.raises(ValueError, match='must not contain sub-tables'):
        load_manifest(_write(tmp_path, bad))
    # The same nesting without a pin on the parent is a grouping level.
    good = '[g.d]\n[g.d.meta]\nzenodo = "10.5281/zenodo.1"\n'
    assert load_manifest(_write(tmp_path, good))[0].subdir == 'g/d/meta'


def test_array_of_tables_rejected_not_silently_dropped(tmp_path):
    """An array of tables would hide several datasets behind one key."""
    bad = '[[g.d]]\nzenodo = "10.5281/zenodo.1"\n'
    with pytest.raises(ValueError, match='arrays of tables'):
        load_manifest(_write(tmp_path, bad))
    # The single-table spelling of the same intent is what loads.
    good = '[g.d]\nzenodo = "10.5281/zenodo.1"\n'
    assert load_manifest(_write(tmp_path, good))[0].key == 'g.d'


def test_top_level_array_of_tables_rejected(tmp_path):
    """An array at the outermost level is refused too, not just a nested one."""
    bad = '[[d]]\nzenodo = "10.5281/zenodo.1"\n'
    with pytest.raises(ValueError, match='arrays of tables'):
        load_manifest(_write(tmp_path, bad))
    # The single-table spelling at the same level is what loads.
    good = '[d]\nzenodo = "10.5281/zenodo.1"\n'
    assert load_manifest(_write(tmp_path, good))[0].subdir == 'd'


def test_top_level_scalars_are_ignored(tmp_path):
    """A manifest may carry its own settings beside its dataset tables."""
    manifest = 'schema_version = 1\n[g.d]\nzenodo = "10.5281/zenodo.1"\n'
    datasets = load_manifest(_write(tmp_path, manifest))
    # The scalar is skipped rather than read as a malformed dataset table.
    assert [ds.key for ds in datasets] == ['g.d']
    assert datasets[0].subdir == 'g/d'


def test_unknown_extract_kind_rejected(tmp_path):
    """Only the archive kinds the fetcher can unpack are accepted at load time."""
    bad = '[g.d]\nzenodo = "10.5281/zenodo.1"\nextract = "rar"\n'
    with pytest.raises(ValueError, match='extract value'):
        load_manifest(_write(tmp_path, bad))
    # Discrimination: a supported kind loads and is carried onto the dataset.
    good = '[g.d]\nzenodo = "10.5281/zenodo.1"\nextract = "tar"\n'
    assert load_manifest(_write(tmp_path, good))[0].extract == 'tar'


def test_files_filter_loads_onto_the_dataset(tmp_path):
    """A declared ``files`` list is carried onto the dataset; absent means the whole record."""
    with_files = '[g.d]\nzenodo = "10.5281/zenodo.1"\nfiles = ["a.dat", "b.dat"]\n'
    assert load_manifest(_write(tmp_path, with_files))[0].files == ('a.dat', 'b.dat')
    without = '[g.d]\nzenodo = "10.5281/zenodo.1"\n'
    assert load_manifest(_write(tmp_path, without))[0].files is None


@pytest.mark.parametrize(
    ('files', 'match'),
    [
        ('"a.dat"', 'non-empty list'),
        ('[]', 'non-empty list'),
        ('[1]', 'non-empty list'),
        ('["a.dat", "a.dat"]', 'more than once'),
        ('["../a.dat"]', '"files" entry'),
        ('["/abs.dat"]', '"files" entry'),
        ('["a b.dat"]', 'whitespace'),
    ],
)
def test_malformed_files_list_rejected(tmp_path, files, match):
    """A ``files`` value that is not a clean list of plain names fails at load time."""
    text = f'[g.d]\nzenodo = "10.5281/zenodo.1"\nfiles = {files}\n'
    with pytest.raises(ValueError, match=match):
        load_manifest(_write(tmp_path, text))


def test_files_and_extract_cannot_be_combined(tmp_path):
    """An archive dataset is one file, so a ``files`` list beside ``extract`` is refused."""
    text = '[g.d]\nzenodo = "10.5281/zenodo.1"\nextract = "tar"\nfiles = ["a.tar"]\n'
    with pytest.raises(ValueError, match='cannot be combined'):
        load_manifest(_write(tmp_path, text))


def test_registry_must_match_the_files_list(tmp_path):
    """A registry naming other files than ``files`` is refused, in either direction."""
    ds = load_manifest(_write(tmp_path, '[g.d]\nzenodo = "10.5281/zenodo.1"\nfiles = ["a.dat"]\n'))[
        0
    ]
    ds.registry_path.write_text('a.dat sha256:aa\n')
    assert ds.registry() == {'a.dat': 'sha256:aa'}
    ds.registry_path.write_text('a.dat sha256:aa\nb.dat sha256:bb\n')
    with pytest.raises(ValueError, match=r"in the registry only: \['b.dat'\]"):
        ds.registry()
    ds.registry_path.write_text('b.dat sha256:bb\n')
    with pytest.raises(ValueError, match=r'in "files" only: \[\'a.dat\'\]'):
        ds.registry()


def _serve_record(root, recid, payload):
    api_dir = root / 'api' / 'records'
    api_dir.mkdir(parents=True, exist_ok=True)
    (api_dir / str(recid)).write_text(json.dumps(payload))


def test_fetch_for_fetches_only_the_listed_files(http_server, tmp_path, monkeypatch):
    """A "files" filter drives sync (registry) and fetch (disk), not just an exact-match seed.

    The record carries three files; the manifest declares two. sync_manifest must
    write a registry of only those two (the direct proof the sync-time filter
    works), and fetch_for must then return only those two paths offline, with the
    third file's absence from the registry being what stops it from ever being
    fetched, whether or not it happens to exist on disk.
    """
    base_url, root = http_server
    contents = {'a.dat': b'A\n', 'b.dat': b'BB\n', 'c.dat': b'C\n'}
    checksums = {}
    for name, payload in contents.items():
        source = tmp_path / name
        source.write_bytes(payload)
        checksums[name] = 'sha256:' + pooch.file_hash(str(source), alg='sha256')
    record = {
        'id': 1234567,
        'conceptrecid': '1234566',
        'files': [{'key': name, 'checksum': checksums[name]} for name in contents],
    }
    _serve_record(root, 1234567, record)

    manifest_path = _write(
        tmp_path,
        '[star.tracks.demo]\nzenodo = "10.5281/zenodo.1234567"\n'
        'required_by = ["mymodel"]\nfiles = ["a.dat", "b.dat"]\n',
    )
    written = sync_manifest(manifest_path, api_base=f'{base_url}api/records')
    assert load_registry(written[0]) == {'a.dat': checksums['a.dat'], 'b.dat': checksums['b.dat']}

    ds = load_manifest(manifest_path)[0]
    data_root = tmp_path / 'data'
    version_dir = data_root / ds.subdir / 'r1234567'
    version_dir.mkdir(parents=True)
    (version_dir / 'a.dat').write_bytes(contents['a.dat'])
    (version_dir / 'b.dat').write_bytes(contents['b.dat'])
    (version_dir / 'c.dat').write_bytes(contents['c.dat'])

    monkeypatch.setattr(
        'fwl_io.manifest._discover_all', lambda: manifest._Discovery({'prov': [ds]}, {})
    )
    monkeypatch.setenv('FWL_IO_OFFLINE', '1')

    fetched = fetch_for('mymodel', data_root=data_root)
    assert sorted(p.name for p in fetched[ds.key]) == ['a.dat', 'b.dat']


def test_missing_registry_gives_actionable_error(tmp_path):
    """A dataset whose registry was never generated names the command to run."""
    ds = load_manifest(_write(tmp_path, GOOD))[0]
    with pytest.raises(FileNotFoundError, match='fwl-io sync'):
        ds.registry()
    # Writing the registry beside the manifest is what makes the same dataset
    # resolvable, so the error is about the missing file and nothing else.
    ds.registry_path.write_text('alpha.dat sha256:abc\n')
    assert ds.registry() == {'alpha.dat': 'sha256:abc'}


@pytest.mark.smoke
def test_shared_manifest_ships_and_loads_every_registry():
    """The shared manifest ships with the package and every dataset has a registry.

    Loading resolves each dataset's registry file, so a dataset added without
    running ``fwl-io sync`` fails here instead of at a user's first fetch.
    """
    path = shared_manifest_path()
    assert path.is_file()
    datasets = load_manifest(path)
    assert datasets
    keys = [ds.key for ds in datasets]
    assert len(keys) == len(set(keys))
    for ds in datasets:
        assert ds.registry(), ds.key


def test_shared_manifest_datasets_sharing_a_record_load_apart():
    """Datasets that filter one Zenodo record to different files stay separate."""
    by_key = {ds.key: ds for ds in load_manifest(shared_manifest_path())}
    unified = [
        by_key[k]
        for k in (
            'interior.eos.paleos_iron',
            'interior.eos.paleos_mgsio3_unified',
            'interior.eos.paleos_h2o',
        )
    ]
    assert len({ds.zenodo for ds in unified}) == 1
    assert len({tuple(ds.registry()) for ds in unified}) == 3
    for ds in unified:
        assert tuple(ds.registry()) == ds.files
    assert by_key['interior.eos.chabrier_2021_hhe'].extract == 'tar'


def test_the_paleos_two_phase_dataset_reads_only_its_four_pt_tables():
    """The files list keeps a full fetch of the two-phase record to the four MgSiO3 P-T tables.

    The record holds 18 files, about 10 GB. Without the list, a sync would register all of them.
    """
    by_key = {ds.key: ds for ds in load_manifest(shared_manifest_path())}
    ds = by_key['interior.eos.paleos_mgsio3']
    expected = {
        f'paleos_mgsio3_tables_pt_proteus_{phase}{res}.dat'
        for phase in ('solid', 'liquid')
        for res in ('', '_highres')
    }
    assert set(ds.files) == expected
    assert set(ds.registry()) == expected
    assert not any('_ps_' in name or 'iron' in name for name in ds.registry())


def test_monteux_plus_600_serves_the_solidus_as_solidus_dat():
    """Each file name of the Monteux+600 dataset has the checksum of its own curve.

    Record 25570486 holds the solidus of Monteux et al. (2016) in solidus.dat and the curve 600 K
    above it in liquidus.dat. Record 15728091 holds the same two files with the names exchanged.
    """
    by_key = {ds.key: ds for ds in load_manifest(shared_manifest_path())}
    ds = by_key['interior.melting_curves.monteux_plus_600']
    assert ds.zenodo == '10.5281/zenodo.25570486'
    assert ds.registry() == {
        'liquidus.dat': 'md5:e70660c7ff400609fc3ed442ea0eac84',
        'solidus.dat': 'md5:7d652243d6b167a323ba5886fdde5d21',
    }


def test_legacy_layout_keys_are_declared_or_owned_by_other_manifests():
    """Every legacy-layout key names a shared dataset or one a model manifest declares."""
    from fwl_io.relocate import _legacy_locations

    locations, error = _legacy_locations()
    assert error is None
    declared = {ds.key for ds in load_manifest(shared_manifest_path())}
    assert set(locations) - declared == {
        'observe.exoplanet_reference',
        'observe.mass_radius.zeng_2019',
        'star.tracks.baraffe_2015',
        'atmos_clim.surface_albedos.hammond_2024',
        'interior_struct.eos.seager_2007',
    }


def test_shared_interior_tables_name_the_models_that_fetch_them(tmp_path):
    """`fwl-io fetch zalmoxis` covers every shared table the Zalmoxis setup links, and
    `fwl-io fetch proteus` the shared Seager and Zeng data PROTEUS reads; spectra
    are fetched on demand, and the two shared keys have no legacy location."""
    from fwl_io.check import check_for
    from fwl_io.relocate import _legacy_locations

    shared = load_manifest(shared_manifest_path())
    seager, zeng = 'interior.eos.seager_2007', 'interior.mass_radius.zeng_2019'
    zalmoxis_only = {
        'interior.eos.chabrier_2021_hhe',
        'interior.eos.paleos_h2o',
        'interior.eos.paleos_iron',
        'interior.eos.paleos_mgsio3',
        'interior.eos.paleos_mgsio3_unified',
        'interior.eos.rtpress_melt_100tpa',
        'interior.eos.wolf_bower_2018_1tpa',
        'interior.melting_curves.monteux_minus_600',
    }
    expected = {key: {'zalmoxis'} for key in zalmoxis_only}
    expected.update({seager: {'proteus', 'zalmoxis'}, zeng: {'proteus', 'zalmoxis'}})
    assert {ds.key: set(ds.required_by) for ds in shared if ds.required_by} == expected
    assert not [
        ds.key for ds in shared if ds.key.startswith(('atmos_clim.', 'star.')) and ds.required_by
    ]

    keys = {ds.key for ds in shared}
    for model in ('zalmoxis', 'proteus'):
        report = check_for(model, data_root=tmp_path)
        assert report.manifest_errors == {}
        assert {k for k in report.datasets if k in keys} == {
            k for k, models in expected.items() if model in models
        }

    locations, error = _legacy_locations()
    assert error is None
    assert seager not in locations and zeng not in locations


class _FakeDist:
    def __init__(self, name):
        self.name = name


class _FakeEntryPoint:
    def __init__(self, name, target, dist=None, value=None):
        self.name = name
        self._target = target
        self.dist = _FakeDist(dist) if dist else None
        self.value = value or f'{dist or "pkg"}.{name}:manifest_path'

    def load(self):
        return self._target


def test_discovery_isolates_broken_providers(tmp_path, monkeypatch):
    """One package with a broken manifest cannot hide every other package's data."""
    good_manifest = _write(tmp_path, GOOD)

    def broken():
        raise ImportError('provider package is broken')

    eps = [
        _FakeEntryPoint('good-model', lambda: good_manifest),
        _FakeEntryPoint('broken-model', broken),
    ]
    monkeypatch.setattr('fwl_io.manifest.entry_points', lambda group: eps)

    found = discover_manifests()
    assert set(found) == {'good-model'}
    assert len(found['good-model']) == 2


def _provider_manifest(tmp_path, name, text):
    """Write one provider's manifest under its own directory below tmp_path."""
    path = tmp_path / name / 'manifest.toml'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


_SHARED_EOS = '[interior_lookup_tables.demo_eos]\nzenodo = "10.5281/zenodo.1234567"\n'
_OTHER_EOS = (
    '[interior_lookup_tables.demo_eos]\nzenodo = "10.5281/zenodo.1234567"\n'
    'required_by = ["othermodel"]\n'
)


def _colliding_providers(tmp_path, monkeypatch, text=_OTHER_EOS):
    """Install two providers declaring one location, plus an unrelated third."""
    eps = [
        _FakeEntryPoint('package-a', lambda: _provider_manifest(tmp_path, 'a', text)),
        _FakeEntryPoint('package-b', lambda: _provider_manifest(tmp_path, 'b', text)),
        _FakeEntryPoint(
            'package-c',
            lambda: _provider_manifest(
                tmp_path,
                'c',
                '[star.tracks.baraffe]\nzenodo = "10.5281/zenodo.9"\nrequired_by = ["mors"]\n',
            ),
        ),
    ]
    monkeypatch.setattr('fwl_io.manifest.entry_points', lambda group: eps)


def test_two_providers_claiming_one_location_are_dropped_and_reported(tmp_path, monkeypatch):
    """Providers that declare one location leave discovery; the rest stay loaded."""
    _colliding_providers(tmp_path, monkeypatch)

    found, errors = _discover()
    assert set(found) == {'package-c'}, 'only the provider with no contested location stays'
    assert set(errors) == {'package-a', 'package-b'}, 'one error per dropped provider'
    for provider, message in errors.items():
        # The reader needs the contested location, every claimant and the fix.
        assert 'interior_lookup_tables/demo_eos' in message
        assert 'package-a' in message and 'package-b' in message, provider
        assert 'manifests from different providers' in message
        assert 'Uninstall or pin' in message
    assert 'package-c' not in ''.join(errors.values())


def test_a_load_error_and_a_conflict_error_are_classified_apart(tmp_path, monkeypatch):
    """Each ``errors`` entry carries its kind: a load failure is never a conflict."""

    def broken():
        raise ImportError('provider package is broken')

    eps = [
        _FakeEntryPoint('broken', broken),
        _FakeEntryPoint('package-a', lambda: _provider_manifest(tmp_path, 'a', _OTHER_EOS)),
        _FakeEntryPoint('package-b', lambda: _provider_manifest(tmp_path, 'b', _OTHER_EOS)),
    ]
    monkeypatch.setattr('fwl_io.manifest.entry_points', lambda group: eps)

    discovery = manifest._discover_all()

    assert set(discovery.errors) == {'broken', 'package-a', 'package-b'}
    kinds = {name: error.kind for name, error in discovery.errors.items()}
    assert kinds == {
        'broken': manifest.ErrorKind.LOAD_FAILURE,
        'package-a': manifest.ErrorKind.CONFLICT,
        'package-b': manifest.ErrorKind.CONFLICT,
    }
    assert discovery.errors['broken'].models == frozenset()


def test_a_dataset_location_conflict_logs_a_warning_per_dropped_provider(
    tmp_path, monkeypatch, caplog
):
    """A caller of discover_manifests(), not just list/check, learns of a dropped provider."""
    _colliding_providers(tmp_path, monkeypatch)

    with caplog.at_level('WARNING', logger='fwl.fwl_io.manifest'):
        discover_manifests()

    warnings = [r.message for r in caplog.records if r.levelname == 'WARNING']
    assert any('package-a' in m for m in warnings)
    assert any('package-b' in m for m in warnings)


def test_conflict_does_not_raise_from_discover_manifests(tmp_path, monkeypatch):
    """The public discovery call returns the surviving providers on a conflict."""
    _colliding_providers(tmp_path, monkeypatch)
    assert set(discover_manifests()) == {'package-c'}


def test_case_only_difference_across_providers_conflicts(tmp_path, monkeypatch):
    """Keys differing only in case resolve to one directory and still conflict."""
    lower = '[interior_lookup_tables.demo_eos]\nzenodo = "10.5281/zenodo.1234567"\n'
    upper = '[Interior_Lookup_Tables.Demo_EOS]\nzenodo = "10.5281/zenodo.7654321"\n'
    eps = [
        _FakeEntryPoint('lower-pkg', lambda: _provider_manifest(tmp_path, 'a', lower)),
        _FakeEntryPoint('upper-pkg', lambda: _provider_manifest(tmp_path, 'b', upper)),
    ]
    monkeypatch.setattr('fwl_io.manifest.entry_points', lambda group: eps)

    found, errors = _discover()
    # Without the case fold the two locations would look distinct and both load.
    assert found == {}
    assert set(errors) == {'lower-pkg', 'upper-pkg'}
    assert 'lower-pkg' in errors['upper-pkg'] and 'upper-pkg' in errors['lower-pkg']


def test_three_providers_claiming_one_location_are_all_named(tmp_path, monkeypatch):
    """A three-way location collision drops and names every claimant."""
    eps = [
        _FakeEntryPoint(f'package-{x}', lambda x=x: _provider_manifest(tmp_path, x, _SHARED_EOS))
        for x in 'abc'
    ]
    monkeypatch.setattr('fwl_io.manifest.entry_points', lambda group: eps)

    found, errors = _discover()
    assert found == {}
    assert set(errors) == {'package-a', 'package-b', 'package-c'}
    for message in errors.values():
        assert all(f'package-{x}' in message for x in 'abc')


def test_provider_with_one_contested_location_is_dropped_whole(tmp_path, monkeypatch):
    """A provider is dropped whole, even when only one of its datasets collides."""
    two = _SHARED_EOS + '[star.tracks.baraffe]\nzenodo = "10.5281/zenodo.9"\n'
    eps = [
        _FakeEntryPoint('package-a', lambda: _provider_manifest(tmp_path, 'a', two)),
        _FakeEntryPoint('package-b', lambda: _provider_manifest(tmp_path, 'b', _SHARED_EOS)),
    ]
    monkeypatch.setattr('fwl_io.manifest.entry_points', lambda group: eps)

    found, errors = _discover()
    assert found == {}
    assert set(errors) == {'package-a', 'package-b'}


def test_providers_linked_only_through_a_middle_provider_are_all_dropped(tmp_path, monkeypatch):
    """A shares a location with B and B with C: A and C share none, yet all three go."""
    a = '[star.tracks.baraffe]\nzenodo = "10.5281/zenodo.1"\n'
    b = a + '[interior.eos.demo]\nzenodo = "10.5281/zenodo.2"\n'
    c = '[interior.eos.demo]\nzenodo = "10.5281/zenodo.2"\n'
    eps = [
        _FakeEntryPoint('package-a', lambda: _provider_manifest(tmp_path, 'a', a)),
        _FakeEntryPoint('package-b', lambda: _provider_manifest(tmp_path, 'b', b)),
        _FakeEntryPoint('package-c', lambda: _provider_manifest(tmp_path, 'c', c)),
    ]
    monkeypatch.setattr('fwl_io.manifest.entry_points', lambda group: eps)

    found, errors = _discover()
    assert found == {}
    assert set(errors) == {'package-a', 'package-b', 'package-c'}


def _stub_check_layer(tmp_path, monkeypatch):
    """Stub the fetcher and registry so check_for reaches no network or disk state."""
    from fwl_io.check import DatasetCheck

    monkeypatch.setattr('fwl_io.check.create_fetcher', lambda **kw: object())
    monkeypatch.setattr(
        'fwl_io.check.check_dataset',
        lambda fetcher, key: DatasetCheck(key, key, tmp_path, (), verifiable=True),
    )
    monkeypatch.setattr('fwl_io.manifest.Dataset.registry', lambda self: {'a.dat': 'md5:00'})


def test_check_for_an_uninvolved_model_ignores_the_conflict(tmp_path, monkeypatch):
    """A conflict between packages a model never reads does not fail its check."""
    from fwl_io.check import check_for

    _colliding_providers(tmp_path, monkeypatch)
    _stub_check_layer(tmp_path, monkeypatch)

    report = check_for('mors', data_root=tmp_path / 'data')
    assert report.manifest_errors == {}
    assert set(report.datasets) == {'star.tracks.baraffe'}
    assert report.ok


def test_check_for_a_model_that_needs_a_dropped_dataset_reports_the_conflict(tmp_path, monkeypatch):
    """A conflict that drops a dataset the model reads fails its check."""
    from fwl_io.check import check_for

    _colliding_providers(tmp_path, monkeypatch)
    _stub_check_layer(tmp_path, monkeypatch)

    report = check_for('othermodel', data_root=tmp_path / 'data')
    assert set(report.manifest_errors) == {'package-a', 'package-b'}
    assert 'interior_lookup_tables/demo_eos' in report.manifest_errors['package-a'].message
    assert report.datasets == {}
    assert not report.ok


def test_check_for_reports_a_load_error_unrelated_to_the_model(tmp_path, monkeypatch):
    """A provider that failed to load may have served the model, so it is always reported."""
    from fwl_io.check import check_for

    def broken():
        raise ImportError('provider package is broken')

    good = _provider_manifest(
        tmp_path,
        'good',
        '[star.tracks.baraffe]\nzenodo = "10.5281/zenodo.9"\nrequired_by = ["mors"]\n',
    )
    eps = [_FakeEntryPoint('good', lambda: good), _FakeEntryPoint('broken', broken)]
    monkeypatch.setattr('fwl_io.manifest.entry_points', lambda group: eps)
    _stub_check_layer(tmp_path, monkeypatch)

    report = check_for('mors', data_root=tmp_path / 'data')
    assert set(report.manifest_errors) == {'broken'}
    assert set(report.datasets) == {'star.tracks.baraffe'}
    assert not report.ok


def test_plan_relocations_survives_a_provider_conflict(tmp_path, monkeypatch):
    """plan_relocations keeps its never-raise contract under a conflict."""
    from fwl_io.relocate import plan_relocations

    _colliding_providers(tmp_path, monkeypatch)

    plan = plan_relocations(data_root=tmp_path / 'data')
    assert set(plan.manifest_errors) == {'package-a', 'package-b'}


def test_fetch_for_a_model_that_needs_a_dropped_dataset_names_the_conflict(tmp_path, monkeypatch):
    """A model served by a dropped provider fails with the conflict in the message."""
    _colliding_providers(tmp_path, monkeypatch)

    with pytest.raises(RuntimeError) as excinfo:
        fetch_for('othermodel', data_root=tmp_path / 'data')
    message = str(excinfo.value)
    assert 'manifests from different providers' in message
    assert 'interior_lookup_tables/demo_eos' in message


def test_fetch_for_an_uninvolved_model_ignores_the_conflict(tmp_path, monkeypatch):
    """A model that needs nothing from a dropped provider is not blocked by it."""
    _colliding_providers(tmp_path, monkeypatch)

    # 'mors' is served by the unconflicted provider; its fetch reaches the
    # network layer, so stub the fetcher and check only that no conflict raises.
    class _Fetcher:
        def fetch_all(self):
            return [tmp_path / 'file']

    monkeypatch.setattr('fwl_io.fetch.create_fetcher', lambda **kw: _Fetcher())
    monkeypatch.setattr('fwl_io.manifest.Dataset.registry', lambda self: {'a.dat': 'md5:00'})
    assert fetch_for('mors', data_root=tmp_path / 'data') == {
        'star.tracks.baraffe': [tmp_path / 'file']
    }


def test_distinct_locations_across_providers_load_without_conflict(tmp_path, monkeypatch):
    """Two providers with different locations both survive discovery (no false positive)."""
    eps = [
        _FakeEntryPoint(
            'mors',
            lambda: _provider_manifest(
                tmp_path, 'a', '[star.tracks.baraffe]\nzenodo = "10.5281/zenodo.1"\n'
            ),
        ),
        _FakeEntryPoint(
            'proteus',
            lambda: _provider_manifest(
                tmp_path, 'b', '[interior.eos.demo]\nzenodo = "10.5281/zenodo.2"\n'
            ),
        ),
    ]
    monkeypatch.setattr('fwl_io.manifest.entry_points', lambda group: eps)

    found = discover_manifests()
    assert set(found) == {'mors', 'proteus'}
    assert [ds.key for ds in found['mors']] == ['star.tracks.baraffe']
    assert [ds.key for ds in found['proteus']] == ['interior.eos.demo']


def test_duplicate_entry_point_name_drops_every_provider_with_it(tmp_path, monkeypatch):
    """Packages sharing one entry-point name are all dropped and reported, none raise."""
    eps = [
        _FakeEntryPoint(
            'manifest',
            lambda: _provider_manifest(
                tmp_path, 'a', '[star.tracks.baraffe]\nzenodo = "10.5281/zenodo.1"\n'
            ),
            dist='mors-data',
        ),
        _FakeEntryPoint(
            'manifest',
            lambda: _provider_manifest(
                tmp_path, 'b', '[interior.eos.demo]\nzenodo = "10.5281/zenodo.2"\n'
            ),
            dist='proteus-data',
        ),
        _FakeEntryPoint(
            'other',
            lambda: _provider_manifest(
                tmp_path, 'c', '[spectral_files.demo]\nzenodo = "10.5281/zenodo.3"\n'
            ),
        ),
    ]
    monkeypatch.setattr('fwl_io.manifest.entry_points', lambda group: eps)

    found, errors = _discover()
    assert set(found) == {'other'}
    assert len(errors) == 2, 'one error per dropped provider'
    kinds = {error.kind for error in manifest._discover_all().errors.values()}
    assert kinds == {manifest.ErrorKind.CONFLICT}
    for message in errors.values():
        assert 'mors-data' in message and 'proteus-data' in message
        assert 'uninstall or pin' in message


def test_a_duplicate_entry_point_name_logs_a_warning_per_dropped_provider(
    tmp_path, monkeypatch, caplog
):
    """A caller of discover_manifests() also learns of a name collision through the log."""
    eps = [
        _FakeEntryPoint(
            'manifest',
            lambda: _provider_manifest(
                tmp_path, 'a', '[star.tracks.baraffe]\nzenodo = "10.5281/zenodo.1"\n'
            ),
            dist='mors-data',
        ),
        _FakeEntryPoint(
            'manifest',
            lambda: _provider_manifest(
                tmp_path, 'b', '[interior.eos.demo]\nzenodo = "10.5281/zenodo.2"\n'
            ),
            dist='proteus-data',
        ),
    ]
    monkeypatch.setattr('fwl_io.manifest.entry_points', lambda group: eps)

    with caplog.at_level('WARNING', logger='fwl.fwl_io.manifest'):
        _discover()

    warnings = [r.message for r in caplog.records if r.levelname == 'WARNING']
    assert any('mors-data' in m for m in warnings)
    assert any('proteus-data' in m for m in warnings)


def test_three_entries_with_one_name_are_all_dropped_and_named(tmp_path, monkeypatch):
    """A three-way entry-point name collision drops every entry and names each package."""
    eps = [
        _FakeEntryPoint(
            'manifest',
            lambda x=x, i=i: _provider_manifest(
                tmp_path, x, f'[star.tracks.{x}]\nzenodo = "10.5281/zenodo.{i}"\n'
            ),
            dist=f'data-{x}',
        )
        for i, x in enumerate('abc', start=1)
    ]
    monkeypatch.setattr('fwl_io.manifest.entry_points', lambda group: eps)

    found, errors = _discover()
    assert found == {}
    assert len(errors) == 3, 'one error per dropped entry'
    for message in errors.values():
        assert 'registered 3 times' in message
        assert all(f'data-{x}' in message for x in 'abc')


def test_duplicate_name_without_metadata_still_says_which_entries_collided(tmp_path, monkeypatch):
    """With no distribution metadata the entry-point targets identify the entries."""
    eps = [
        _FakeEntryPoint(
            'manifest',
            lambda: _provider_manifest(
                tmp_path, 'a', '[star.tracks.baraffe]\nzenodo = "10.5281/zenodo.1"\n'
            ),
            value='first_pkg.data:manifest_path',
        ),
        _FakeEntryPoint(
            'manifest',
            lambda: _provider_manifest(
                tmp_path, 'b', '[interior.eos.demo]\nzenodo = "10.5281/zenodo.2"\n'
            ),
            value='second_pkg.data:manifest_path',
        ),
    ]
    monkeypatch.setattr('fwl_io.manifest.entry_points', lambda group: eps)

    found, errors = _discover()
    assert found == {}
    for message in errors.values():
        assert 'first_pkg.data:manifest_path' in message
        assert 'second_pkg.data:manifest_path' in message


def test_one_package_registering_a_name_twice_is_not_called_two_packages(tmp_path, monkeypatch):
    """The message for a same-package duplicate names one package, not two."""
    eps = [
        _FakeEntryPoint(
            'manifest',
            lambda: _provider_manifest(
                tmp_path, 'a', '[star.tracks.baraffe]\nzenodo = "10.5281/zenodo.1"\n'
            ),
            dist='mors-data',
            value='mors_data.a:path',
        ),
        _FakeEntryPoint(
            'manifest',
            lambda: _provider_manifest(
                tmp_path, 'b', '[interior.eos.demo]\nzenodo = "10.5281/zenodo.2"\n'
            ),
            dist='mors-data',
            value='mors_data.b:path',
        ),
    ]
    monkeypatch.setattr('fwl_io.manifest.entry_points', lambda group: eps)

    found, errors = _discover()
    assert found == {}
    assert len(errors) == 2, 'both entries are reported even though they share a package'
    for message in errors.values():
        assert 'two packages' not in message and 'two installed packages' not in message
        assert 'registered 2 times' in message
        assert 'mors_data.a:path' in message and 'mors_data.b:path' in message


def test_duplicate_name_message_does_not_depend_on_entry_point_order(tmp_path, monkeypatch):
    """The claimants are listed in a fixed order, whatever order the environment yields."""
    eps = [
        _FakeEntryPoint(
            'manifest',
            lambda x=x: _provider_manifest(
                tmp_path, x, f'[interior.eos.demo_{x}]\nzenodo = "10.5281/zenodo.1"\n'
            ),
            dist=f'pkg-{x}',
            value=f'pkg_{x}:path',
        )
        for x in ('a', 'b', 'c')
    ]
    messages = []
    for ordered in (eps, eps[::-1]):
        monkeypatch.setattr('fwl_io.manifest.entry_points', lambda group, e=ordered: e)
        _, errors = _discover()
        messages.append(sorted(set(errors.values())))
    assert messages[0] == messages[1]
    assert len(messages[0]) == 1


def test_fetch_for_a_model_that_needs_a_duplicate_name_dataset_fails(tmp_path, monkeypatch):
    """A duplicate entry-point name is a conflict for fetch_for, by the models it served."""
    eps = [
        _FakeEntryPoint(
            'manifest',
            lambda: _provider_manifest(
                tmp_path,
                'a',
                '[star.tracks.baraffe]\nzenodo = "10.5281/zenodo.1"\nrequired_by = ["mors"]\n',
            ),
            dist='mors-data',
        ),
        _FakeEntryPoint(
            'manifest',
            lambda: _provider_manifest(
                tmp_path, 'b', '[interior.eos.demo]\nzenodo = "10.5281/zenodo.2"\n'
            ),
            dist='proteus-data',
        ),
    ]
    monkeypatch.setattr('fwl_io.manifest.entry_points', lambda group: eps)

    with pytest.raises(RuntimeError, match='registered 2 times'):
        fetch_for('mors', data_root=tmp_path / 'data')
    assert fetch_for('unrelated', data_root=tmp_path / 'data') == {}


def test_broken_provider_does_not_block_a_working_namesake(tmp_path, monkeypatch):
    """A broken provider that shares a name does not hide a working namesake's data.

    ``discover_manifests`` and ``check_for`` both still surface the working
    provider's dataset. ``fetch_for`` still refuses for the model the broken
    provider might have served: that is its documented conservative policy for
    an unreadable manifest, not the working namesake's data going missing.
    """
    from fwl_io.check import check_for

    good = _provider_manifest(
        tmp_path,
        'good',
        '[star.tracks.baraffe]\nzenodo = "10.5281/zenodo.1"\nrequired_by = ["mors"]\n',
    )

    def broken():
        raise ImportError('provider package is broken')

    eps = [
        _FakeEntryPoint('manifest', broken),
        _FakeEntryPoint('manifest', lambda: good),
    ]
    monkeypatch.setattr('fwl_io.manifest.entry_points', lambda group: eps)

    # The broken namesake is skipped, not raised on, so the working one survives.
    found = discover_manifests()
    assert set(found) == {'manifest'}
    assert [ds.key for ds in found['manifest']] == ['star.tracks.baraffe']

    _stub_check_layer(tmp_path, monkeypatch)
    report = check_for('mors', data_root=tmp_path / 'data')
    assert set(report.datasets) == {'star.tracks.baraffe'}, 'the working namesake is still checked'
    assert set(report.manifest_errors) == {'manifest'}, 'the broken namesake is still reported'
    assert not report.ok, 'a load failure that may have served the model fails the check'

    monkeypatch.setattr('fwl_io.fetch.create_fetcher', lambda **kw: object())
    with pytest.raises(RuntimeError, match=r'manifest\(s\) not used'):
        fetch_for('mors', data_root=tmp_path / 'data')


def test_two_broken_providers_with_one_name_are_both_reported(tmp_path, monkeypatch):
    """Load failures under one entry-point name keep one error each."""

    def broken(text):
        def load():
            raise ImportError(text)

        return load

    eps = [
        _FakeEntryPoint('manifest', broken('first is broken')),
        _FakeEntryPoint('manifest', broken('second is broken')),
    ]
    monkeypatch.setattr('fwl_io.manifest.entry_points', lambda group: eps)

    found, errors = _discover()
    assert found == {}
    # A shared key would keep only the later message and hide the first failure.
    assert sorted(errors.values()) == ['first is broken', 'second is broken']


def test_fetch_for_prints_a_shared_conflict_message_once(tmp_path, monkeypatch):
    """Entries dropped for one duplicate name share one message, listed under all their labels."""
    eps = [
        _FakeEntryPoint(
            'manifest',
            lambda: _provider_manifest(
                tmp_path,
                'a',
                '[star.tracks.baraffe]\nzenodo = "10.5281/zenodo.1"\nrequired_by = ["mors"]\n',
            ),
            dist='mors-data',
        ),
        _FakeEntryPoint(
            'manifest',
            lambda: _provider_manifest(
                tmp_path,
                'b',
                '[interior.eos.demo]\nzenodo = "10.5281/zenodo.2"\nrequired_by = ["mors"]\n',
            ),
            dist='proteus-data',
        ),
    ]
    monkeypatch.setattr('fwl_io.manifest.entry_points', lambda group: eps)

    with pytest.raises(RuntimeError) as excinfo:
        fetch_for('mors', data_root=tmp_path / 'data')
    message = str(excinfo.value)
    assert message.count('registered 2 times') == 1
    assert 'manifest (mors-data.manifest:manifest_path), manifest (proteus-data.' in message


def test_fetch_for_reports_an_unreadable_manifest_instead_of_nothing(tmp_path, monkeypatch):
    """An empty result while a manifest is unreadable names that manifest."""
    stale = _write(
        tmp_path, '[star.tracks.demo]\nsubdir = "star/tracks/demo"\nzenodo = "10.5281/zenodo.1"\n'
    )
    monkeypatch.setattr(
        'fwl_io.manifest.entry_points',
        lambda group: [_FakeEntryPoint('stale-model', lambda: stale)],
    )
    with pytest.raises(RuntimeError, match='stale-model') as excinfo:
        fetch_for('anymodel', data_root=tmp_path / 'data')
    # The provider's own diagnosis is carried through, not just the provider name.
    assert '"subdir" is not a manifest field' in str(excinfo.value)


def test_fetch_for_reports_an_unreadable_manifest_beside_the_data_it_did_fetch(
    tmp_path, monkeypatch
):
    """A model served by two manifests hears about the one that failed."""
    data_root = tmp_path / 'data'
    _, wanted = _seed_versioned_dataset(
        data_root, 'star/tracks/demo', '111', {'a.dat': b'A\n'}, ('mymodel',)
    )
    monkeypatch.setattr(
        'fwl_io.manifest._discover_all',
        lambda: manifest._Discovery(
            {'shared': [wanted]}, {'mymodel': _load_failure('unreadable manifest')}
        ),
    )
    monkeypatch.setenv('FWL_IO_OFFLINE', '1')  # the file is pre-seeded; no network

    with pytest.raises(RuntimeError, match='unreadable manifest') as excinfo:
        fetch_for('mymodel', data_root=data_root)
    # The partial result is reported too, so the user knows what did arrive.
    assert '1 dataset(s) arrived' in str(excinfo.value)
    # Discrimination: the same call without the broken provider returns the data.
    monkeypatch.setattr(
        'fwl_io.manifest._discover_all', lambda: manifest._Discovery({'shared': [wanted]}, {})
    )
    fetched = fetch_for('mymodel', data_root=data_root)
    assert [p.name for p in fetched[wanted.key]] == ['a.dat']


def test_fetch_for_reports_a_dataset_failure_and_an_unreadable_manifest_together(
    tmp_path, monkeypatch
):
    """Both error classes reach the user in one report, not one per run."""
    _, broken = _seed_versioned_dataset(
        tmp_path / 'data', 'star/tracks/demo', '111', {'a.dat': b'A\n'}, ('mymodel',)
    )
    broken.registry_path.unlink()  # the dataset now fails on its missing registry
    monkeypatch.setattr(
        'fwl_io.manifest._discover_all',
        lambda: manifest._Discovery(
            {'shared': [broken]}, {'mymodel': _load_failure('unreadable manifest')}
        ),
    )
    with pytest.raises(RuntimeError) as excinfo:
        fetch_for('mymodel', data_root=tmp_path / 'data')
    message = str(excinfo.value)
    assert 'no registry file' in message
    assert 'unreadable manifest' in message


def test_fetch_for_resolves_an_archive_dataset_at_the_key_derived_path(
    http_server, tmp_path, monkeypatch
):
    """An extract= dataset lands under the path its manifest key derives."""
    base_url, served = http_server
    archive = pathlib.Path(served) / 'tracks.tar'
    with tarfile.open(archive, 'w') as tf:
        for member, payload in (('m0p1.txt', b'0.1\n'), ('nested/m1p0.txt', b'1.0\n')):
            info = tarfile.TarInfo(member)
            info.size = len(payload)
            tf.addfile(info, io.BytesIO(payload))
    checksum = 'sha256:' + pooch.file_hash(str(archive), alg='sha256')

    manifest = _write(
        tmp_path,
        '[star.tracks.demo]\nzenodo = "10.5281/zenodo.1234567"\n'
        'extract = "tar"\nrequired_by = ["demo"]\n',
    )
    (tmp_path / 'star.tracks.demo.registry.txt').write_text(f'tracks.tar {checksum}\n')
    ds = load_manifest(manifest)[0]
    assert ds.extract == 'tar'

    # Extract once through the low-level API at the derived location, then let
    # fetch_for resolve the same dataset offline: no network, and the paths it
    # returns are the proof that the key alone decided where the tree lives.
    data_root = tmp_path / 'data'
    create_fetcher(
        subdir=ds.subdir,
        registry=ds.registry(),
        base_urls=[base_url],
        zenodo=ds.zenodo,
        data_root=data_root,
        extract='tar',
    ).fetch_all()
    monkeypatch.setattr(
        'fwl_io.manifest.entry_points',
        lambda group: [_FakeEntryPoint('demo-model', lambda: manifest)],
    )
    monkeypatch.setenv('FWL_IO_OFFLINE', '1')

    fetched = fetch_for('demo', data_root=data_root)

    version_dir = data_root / 'star/tracks/demo/r1234567'
    assert sorted(p.relative_to(version_dir).as_posix() for p in fetched['star.tracks.demo']) == [
        'm0p1.txt',
        'nested/m1p0.txt',
    ]
    # The archive itself is not kept, and no unversioned copy is left behind.
    assert not (version_dir / 'tracks.tar').exists()
    assert not (data_root / 'star/tracks/demo/tracks.tar').exists()


def _seed_versioned_dataset(root, subdir, recid, files, required_by):
    """Place files under root/subdir/r<recid>/ and return a matching Dataset."""
    version_dir = root / subdir / f'r{recid}'
    version_dir.mkdir(parents=True)
    registry = {}
    for name, payload in files.items():
        (version_dir / name).write_bytes(payload)
        registry[name] = 'sha256:' + pooch.file_hash(str(version_dir / name), alg='sha256')
    registry_path = root / f'{subdir.replace("/", ".")}.registry.txt'
    registry_path.write_text('\n'.join(f'{n} {h}' for n, h in registry.items()) + '\n')
    return version_dir, Dataset(
        key=subdir.replace('/', '.'),
        name=subdir,
        zenodo=f'10.5281/zenodo.{recid}',
        required_by=required_by,
        registry_path=registry_path,
    )


def test_fetch_for_stamps_each_required_dataset_and_skips_others(tmp_path, monkeypatch):
    """fetch_for fetches and stamps only the datasets a model requires."""
    data_root = tmp_path / 'data'
    wanted_dir, wanted = _seed_versioned_dataset(
        data_root, 'star/tracks/demo', '111', {'a.dat': b'A\n', 'b.dat': b'BB\n'}, ('mymodel',)
    )
    _, other = _seed_versioned_dataset(
        data_root, 'interior/eos/demo', '222', {'c.dat': b'C\n'}, ('someone_else',)
    )

    monkeypatch.setattr(
        'fwl_io.manifest._discover_all',
        lambda: manifest._Discovery({'prov': [wanted, other]}, {}),
    )
    monkeypatch.setenv('FWL_IO_OFFLINE', '1')  # all files pre-seeded; no network

    fetched = fetch_for('mymodel', data_root=data_root)

    # Only the required dataset is returned, at its versioned paths.
    assert set(fetched) == {wanted.key}
    assert sorted(p.name for p in fetched[wanted.key]) == ['a.dat', 'b.dat']
    # The production path writes the stamp for the required dataset only.
    stamp = wanted_dir / '.fwl-io.json'
    assert stamp.is_file()
    assert json.loads(stamp.read_text())['record_id'] == '111'
    assert not (data_root / 'interior/eos/demo/r222/.fwl-io.json').exists()


def test_unknown_dataset_field_reports_both_readings(tmp_path):
    """A field this fwl-io does not know is a schema disagreement, not a
    malformed file, and the error offers both readings of it.

    A model ships its manifest with its own code, so the manifest can be newer
    than the installed fwl-io. Ignoring the field silently would leave the
    manifest asking for something it never gets. The two causes, a misspelt
    field and a newer schema, need different actions, so the message names
    both rather than asserting one.
    """
    bad = '[g.d]\nzenodo = "10.5281/zenodo.1"\nchecksum_algorithm = "sha256"\nmirror_priority = 2\n'

    with pytest.raises(ManifestSchemaError) as excinfo:
        load_manifest(_write(tmp_path, bad))

    message = str(excinfo.value)
    # Every unknown field is named, not just the first one found.
    assert "'checksum_algorithm'" in message
    assert "'mirror_priority'" in message
    # The accepted set is spelled out in full, so the reader can see what was
    # expected rather than a sample of it.
    known = message.split('known fields:')[1]
    for accepted in ('dataverse', 'extract', 'name', 'required_by', 'zenodo'):
        assert accepted in known
    # Both actions are offered, because either cause is plausible.
    assert 'check the spelling' in message
    assert 'upgrade fwl-io' in message
    # Discrimination: the same table without those fields loads, so the error
    # is the fields and not the table.
    good = '[g.d]\nzenodo = "10.5281/zenodo.1"\n'
    assert load_manifest(_write(tmp_path, good))[0].key == 'g.d'


def test_error_reports_the_schema_the_running_code_implements(tmp_path):
    """The message identifies the code doing the reading by its schema number.

    An editable checkout keeps the version recorded at install time, so the
    distribution version can name a release that contains none of the code
    actually running. The schema number lives in the source and travels with
    it, so it cannot go stale that way.
    """
    import fwl_io
    from fwl_io.manifest import _MANIFEST_SCHEMA

    bad = '[g.d]\nzenodo = "10.5281/zenodo.1"\nunknown_field = 1\n'

    with pytest.raises(ManifestSchemaError) as excinfo:
        load_manifest(_write(tmp_path, bad))

    message = str(excinfo.value)
    # The schema number, pinned to a literal so a silent renumber is caught.
    assert _MANIFEST_SCHEMA == 1
    assert 'manifest schema 1' in message
    # The packaging version is reported alongside it and labelled as what it
    # is, so the two are not confused for each other.
    assert f'distribution {fwl_io.__version__}' in message


def test_schema_error_reaches_a_caller_catching_value_error(tmp_path):
    """A caller that already handles a malformed manifest receives the typed
    error unchanged, so a consumer needs no new except clause to keep working.
    """
    bad = '[g.d]\nzenodo = "10.5281/zenodo.1"\nunknown_field = 1\n'

    with pytest.raises(ValueError) as excinfo:
        load_manifest(_write(tmp_path, bad))

    # Caught as ValueError, delivered as the specific type.
    assert isinstance(excinfo.value, ManifestSchemaError)
    assert type(excinfo.value) is not ValueError


def test_every_declared_dataset_field_is_accepted(tmp_path):
    """The accepted set is exactly the model the loader fills in.

    Discrimination: a field dropped from the set makes this manifest fail, and
    a field added to the set without a home on the dataset is caught by the
    comparison against the model rather than by loading.
    """
    import dataclasses

    from fwl_io.manifest import _DATASET_FIELDS

    manifest = (
        '[g.d]\n'
        'name = "Demo"\n'
        'zenodo = "10.5281/zenodo.1234567"\n'
        'dataverse = "10.34894/ABCDEF"\n'
        'required_by = ["mors"]\n'
        'extract = "tar"\n'
    )

    dataset = load_manifest(_write(tmp_path, manifest))[0]

    assert dataset.name == 'Demo'
    assert dataset.zenodo == '10.5281/zenodo.1234567'
    assert dataset.dataverse == '10.34894/ABCDEF'
    assert dataset.required_by == ('mors',)
    assert dataset.extract == 'tar'
    # The set cannot drift open: it is the dataset model minus the two fields
    # the loader derives rather than reads.
    derived = {'key', 'registry_path'}
    assert _DATASET_FIELDS == {f.name for f in dataclasses.fields(Dataset)} - derived
    # The location is derived, so re-admitting it as a field would undo that.
    assert 'subdir' not in _DATASET_FIELDS


def test_declared_subdir_is_reported_as_a_dropped_field(tmp_path):
    """A manifest still declaring `subdir` is the other direction of the same
    disagreement: the manifest is older than the fwl-io reading it, so the
    action is to delete the line, not to upgrade.
    """
    bad = '[g.d]\nzenodo = "10.5281/zenodo.1"\nsubdir = "somewhere/else"\n'

    with pytest.raises(ManifestSchemaError) as excinfo:
        load_manifest(_write(tmp_path, bad))

    message = str(excinfo.value)
    assert 'subdir' in message
    # The location is derived, and the message says where to.
    assert 'g/d' in message
    assert 'remove the line' in message
    # The reading code is named here too, so every branch can be placed
    # against the schema table.
    assert 'manifest schema 1' in message
    # Discrimination: upgrading fwl-io is the wrong action here, and offering
    # it would send the reader in the opposite direction.
    assert 'upgrade fwl-io' not in message


def test_dataset_field_written_one_level_too_high_is_rejected(tmp_path):
    """A dataset field on a grouping table is refused rather than dropped.

    A `required_by` on the grouping table would leave the dataset claiming no
    model needs it, so `fwl-io fetch <model>` would fetch nothing while the
    manifest said otherwise. It is refused instead.
    """
    misplaced = '[star]\nrequired_by = ["mors"]\n[star.tracks]\nzenodo = "10.5281/zenodo.1"\n'

    with pytest.raises(ManifestSchemaError) as excinfo:
        load_manifest(_write(tmp_path, misplaced))

    message = str(excinfo.value)
    assert "'required_by'" in message
    assert "'star'" in message
    # The action is to move the line, since the field is spelled correctly and
    # no fwl-io reads it where it sits.
    assert 'move the line into the dataset table' in message
    assert 'manifest schema 1' in message
    assert 'check the spelling' not in message
    assert 'upgrade fwl-io' not in message
    # Discrimination: the same field inside the dataset table is read, so the
    # rejection is about where it sits, not about the field itself.
    correct = '[star.tracks]\nzenodo = "10.5281/zenodo.1"\nrequired_by = ["mors"]\n'
    assert load_manifest(_write(tmp_path, correct))[0].required_by == ('mors',)


def test_unknown_name_on_a_grouping_level_keeps_the_two_readings(tmp_path):
    """A name that is not a dataset field at all gets the spelling-or-upgrade
    advice wherever it appears, because either cause remains possible.

    Discrimination against the misplaced-field case: that one names an action
    that only applies to a field this fwl-io does read.
    """
    bad = '[star]\nchecksum_algorithm = "sha256"\n[star.tracks]\nzenodo = "10.5281/zenodo.1"\n'

    with pytest.raises(ManifestSchemaError) as excinfo:
        load_manifest(_write(tmp_path, bad))

    message = str(excinfo.value)
    assert "'checksum_algorithm'" in message
    assert 'check the spelling' in message
    assert 'move the line' not in message


def test_dataset_field_at_the_manifest_root_is_rejected(tmp_path):
    """A dataset field at the root is the same misplacement as one on a
    grouping level: for a top-level dataset table, the root is the level above
    it, so a `required_by` there would leave the dataset claiming no model
    needs it.
    """
    misplaced = 'required_by = ["mors"]\n[demo]\nzenodo = "10.5281/zenodo.1"\n'

    with pytest.raises(ManifestSchemaError) as excinfo:
        load_manifest(_write(tmp_path, misplaced))

    message = str(excinfo.value)
    assert "'required_by'" in message
    assert 'move the line into the dataset table' in message
    # Discrimination: a root scalar that names no dataset field is a
    # manifest's own setting and still loads, so the rejection is about the
    # name and not about scalars at the root.
    setting = 'schema_version = 1\n[demo]\nzenodo = "10.5281/zenodo.1"\n'
    assert load_manifest(_write(tmp_path, setting))[0].key == 'demo'


DEMO = '[demo]\nzenodo = "10.5281/zenodo.1"\n'


def test_a_manifest_from_a_newer_schema_says_so(tmp_path):
    """A schema above the implemented one can only mean the reader is too old."""
    with pytest.raises(ManifestSchemaError, match='upgrade fwl-io') as excinfo:
        load_manifest(_write(tmp_path, f'manifest_schema = 99\n{DEMO}'))
    # The spelling reading is dropped: nothing about this file is misspelt.
    assert 'spelling' not in str(excinfo.value)
    # The same file at the implemented schema loads, so the refusal is the
    # number's doing and not the declaration's presence.
    assert load_manifest(_write(tmp_path, f'manifest_schema = 1\n{DEMO}'))[0].key == 'demo'


def test_declaring_the_implemented_schema_makes_an_unknown_field_a_typo(tmp_path):
    """Declaring the schema this code implements rules out the newer-field reading."""
    body = '[demo]\nzenodo = "10.5281/zenodo.1"\nrequired_bye = ["proteus"]\n'
    with pytest.raises(ManifestSchemaError, match='misspelt') as declared:
        load_manifest(_write(tmp_path, f'manifest_schema = 1\n{body}'))
    assert 'upgrade fwl-io' not in str(declared.value)
    # Without the declaration the same file still offers both readings, so the
    # sharper message is attributable to the declaration.
    with pytest.raises(ManifestSchemaError, match='upgrade fwl-io'):
        load_manifest(_write(tmp_path, body))


def test_the_sharper_message_reaches_nested_and_grouping_tables(tmp_path):
    """The declaration sharpens every unknown-field message, at any depth."""
    nested = 'manifest_schema = 1\n[grp.demo]\nzenodo = "10.5281/zenodo.1"\nrequired_bye = ["p"]\n'
    with pytest.raises(ManifestSchemaError, match='misspelt') as deep:
        load_manifest(_write(tmp_path, nested))
    assert 'upgrade fwl-io' not in str(deep.value), (
        'a dataset below a grouping level lost the declaration on the way down'
    )

    grouping = (
        'manifest_schema = 1\n[grp]\nnickname = "x"\n[grp.demo]\nzenodo = "10.5281/zenodo.1"\n'
    )
    with pytest.raises(ManifestSchemaError, match='misspelt') as level:
        load_manifest(_write(tmp_path, grouping))
    assert 'upgrade fwl-io' not in str(level.value), 'a grouping level lost the declaration'


@pytest.mark.parametrize(
    'value',
    ['0', '-1', '"1"', '1.5', 'true'],
    ids=['zero', 'negative', 'text', 'fractional', 'boolean'],
)
def test_the_schema_declaration_must_be_a_schema_number(tmp_path, value):
    """Anything that is not a positive whole number is a mistake, including true."""
    with pytest.raises(ManifestSchemaError, match='whole number') as excinfo:
        load_manifest(_write(tmp_path, f'manifest_schema = {value}\n{DEMO}'))
    assert 'manifest_schema' in str(excinfo.value)


def test_a_table_named_for_the_schema_key_is_an_ordinary_directory(tmp_path):
    """The reserved name applies to the scalar, as with subdir, not to a table."""
    dataset = '[manifest_schema]\nzenodo = "10.5281/zenodo.1"\n'
    assert load_manifest(_write(tmp_path, dataset))[0].key == 'manifest_schema'
    # Also as a grouping level, where the walk has to recurse past it.
    nested = '[manifest_schema.demo]\nzenodo = "10.5281/zenodo.1"\n'
    assert load_manifest(_write(tmp_path, nested))[0].key == 'manifest_schema.demo'


def test_the_schema_key_below_the_root_is_misplaced_rather_than_misspelt(tmp_path):
    """The reserved key inside a table is at the wrong level, not spelt wrong."""
    in_dataset = f'{DEMO}manifest_schema = 1\n'
    with pytest.raises(ManifestSchemaError, match='move the line above the first table'):
        load_manifest(_write(tmp_path, in_dataset))

    in_grouping = (
        'manifest_schema = 1\n[grp]\nmanifest_schema = 1\n[grp.demo]\nzenodo = "10.5281/zenodo.1"\n'
    )
    with pytest.raises(ManifestSchemaError, match='move the line above the first table') as grp:
        load_manifest(_write(tmp_path, in_grouping))
    assert 'misspelt' not in str(grp.value)


def test_a_future_manifest_is_refused_before_this_codes_own_rules(tmp_path):
    """A manifest above this schema cannot be judged by this schema's rules."""
    future = f'manifest_schema = 99\nsubdir = "x"\n{DEMO}'
    with pytest.raises(ManifestSchemaError, match='upgrade fwl-io') as excinfo:
        load_manifest(_write(tmp_path, future))
    # The subdir rule is one of this code's rules, so it must not be the thing
    # reported: schema 99 may well have reinstated the field.
    assert 'subdir' not in str(excinfo.value)


def test_other_root_scalars_stay_a_manifests_own_settings(tmp_path):
    """Reserving one root key leaves the root open to a manifest's own settings."""
    setting = f'schema_version = 1\nowner = "proteus"\n{DEMO}'
    assert [ds.key for ds in load_manifest(_write(tmp_path, setting))] == ['demo']


def test_older_schema_refusal_names_both_numbers(tmp_path, monkeypatch):
    """The refusal names the manifest's schema and the reader's, and where to look."""
    monkeypatch.setattr(manifest, '_MANIFEST_SCHEMA', 3)
    with pytest.raises(ManifestSchemaError) as excinfo:
        load_manifest(_write(tmp_path, f'manifest_schema = 1\n{DEMO}'))
    message = str(excinfo.value)
    assert 'manifest_schema 1' in message, 'the refusal must name the schema the manifest declares'
    assert 'manifest schema 3' in message, 'the refusal must name the schema the reader implements'
    assert 'schema versions table' in message, 'the refusal must say where to look'
    # It is not the upgrade case: the reader is newer, not older.
    assert 'upgrade fwl-io' not in message

    # Discrimination: at the reader's own schema the same file loads, so the
    # refusal is the number's doing.
    assert load_manifest(_write(tmp_path, f'manifest_schema = 3\n{DEMO}'))[0].key == 'demo'


def _fetch_for_progress_probe(tmp_path, monkeypatch):
    """Wire fetch_for onto a fake create_fetcher and return the seen-progress dict."""
    _, ds = _seed_versioned_dataset(
        tmp_path / 'data', 'star/tracks/demo', '111', {'a.dat': b'A\n'}, ('mymodel',)
    )
    monkeypatch.setattr(
        'fwl_io.manifest._discover_all', lambda: manifest._Discovery({'prov': [ds]}, {})
    )

    seen = {}

    def fake_create_fetcher(**kwargs):
        seen['progress'] = kwargs.get('progress')

        class _Fetcher:
            def fetch_all(self):
                return [tmp_path / 'a.dat']

        return _Fetcher()

    monkeypatch.setattr('fwl_io.fetch.create_fetcher', fake_create_fetcher)
    return seen


def test_fetch_for_forwards_progress_to_create_fetcher(tmp_path, monkeypatch):
    """The progress flag reaches create_fetcher, the single point that wires the bar."""
    seen = _fetch_for_progress_probe(tmp_path, monkeypatch)
    # tqdm is an opt-in extra absent from the default CI install, so force it
    # present here: this test is about forwarding, not the degrade path below.
    monkeypatch.setattr('pooch.downloaders.tqdm', object())

    fetch_for('mymodel', data_root=tmp_path / 'data', progress=True)
    assert seen['progress'] is True

    fetch_for('mymodel', data_root=tmp_path / 'data', progress=False)
    assert seen['progress'] is False


def test_fetch_for_soft_degrades_without_tqdm(tmp_path, monkeypatch, caplog):
    """A library caller asking for a bar without tqdm still fetches, bar off."""
    seen = _fetch_for_progress_probe(tmp_path, monkeypatch)
    monkeypatch.setattr('pooch.downloaders.tqdm', None)

    with caplog.at_level('WARNING'):
        fetch_for('mymodel', data_root=tmp_path / 'data', progress=True)

    assert seen['progress'] is False
    assert 'fwl-io[progress]' in caplog.text


def test_fetch_for_drops_progress_without_stderr(tmp_path, monkeypatch, caplog):
    """With tqdm present but no stderr, the bar is dropped without the tqdm hint."""
    seen = _fetch_for_progress_probe(tmp_path, monkeypatch)
    monkeypatch.setattr('pooch.downloaders.tqdm', object())
    monkeypatch.setattr('sys.stderr', None)

    with caplog.at_level('WARNING'):
        fetch_for('mymodel', data_root=tmp_path / 'data', progress=True)

    assert seen['progress'] is False
    assert 'fwl-io[progress]' not in caplog.text


def test_fetch_for_names_tqdm_when_both_tqdm_and_stderr_are_missing(tmp_path, monkeypatch, caplog):
    """Missing tqdm is still named when stderr is also gone; logging never falls back to stdout."""
    seen = _fetch_for_progress_probe(tmp_path, monkeypatch)
    monkeypatch.setattr('pooch.downloaders.tqdm', None)
    monkeypatch.setattr('sys.stderr', None)

    with caplog.at_level('WARNING'):
        fetch_for('mymodel', data_root=tmp_path / 'data', progress=True)

    assert seen['progress'] is False
    assert 'fwl-io[progress]' in caplog.text


def test_fetch_for_does_not_blame_tqdm_when_pooch_binding_is_missing(tmp_path, monkeypatch, caplog):
    """Without pooch's private tqdm binding the bar is dropped, but tqdm is not named."""
    seen = _fetch_for_progress_probe(tmp_path, monkeypatch)
    monkeypatch.delattr('pooch.downloaders.tqdm', raising=False)

    with caplog.at_level('WARNING'):
        fetch_for('mymodel', data_root=tmp_path / 'data', progress=True)

    assert seen['progress'] is False
    assert 'fwl-io[progress]' not in caplog.text


def _layout_patterns() -> list[str]:
    """Return a regex per dataset location in the layout tree of docs/Explanations/manifests.md."""
    docs = pathlib.Path(__file__).parents[1] / 'docs' / 'Explanations'
    text = (docs / 'manifests.md').read_text()
    tree = text.split('```\nFWL_DATA/\n', 1)[1].split('```', 1)[0]
    stack, patterns = [], []
    for line in tree.splitlines():
        entry = line.split('#', 1)[0].rstrip()
        depth = (len(entry) - len(entry.lstrip())) // 2 - 1
        stack[depth:] = [entry.strip().rstrip('/')]
        if entry.endswith('r<recid>/'):
            path = '/'.join(stack).removesuffix('/r<recid>')
            parts = re.split(r'(<\w+>)', path)
            regex = ''.join(
                r'\d+' if p == '<bands>' else '[a-z0-9_]+' if p.startswith('<') else re.escape(p)
                for p in parts
            )
            patterns.append(regex)
    return patterns


def test_every_known_dataset_fits_the_documented_layout():
    """Each shared dataset, and each model dataset that relocate targets, sits at a location
    the layout tree in the docs names."""
    from fwl_io.relocate import _legacy_locations

    patterns = _layout_patterns()
    tops = {'atmos_clim', 'interior', 'interior_struct', 'star', 'observe'}
    assert {p.split('/', 1)[0] for p in patterns} == tops
    assert {r'atmos_clim/scattering/[a-z0-9_]+', 'interior/mass_radius/[a-z0-9_]+'} <= set(patterns)
    locations, error = _legacy_locations()
    assert error is None
    shared = {ds.subdir for ds in load_manifest(shared_manifest_path())}
    moved = {Dataset(key=k, name=k, zenodo=None).subdir for k in locations}
    families = {'/'.join(s.split('/')[:2]) for s in shared}
    assert families >= {'atmos_clim/spectral_files', 'interior/eos', 'star/spectra'}
    assert {'interior_struct/eos/seager_2007', 'observe/mass_radius/zeng_2019'} <= moved
    subdirs = shared | moved
    assert [s for s in sorted(subdirs) if not any(re.fullmatch(p, s) for p in patterns)] == []
