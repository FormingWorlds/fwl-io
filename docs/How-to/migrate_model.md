# Migrate a model to fwl-io

This guide is for maintainers of ecosystem models (MORS, Aragog, JANUS, Zalmoxis, SPIDER, PROTEUS) replacing their own download code with fwl-io.

## 1. Add the dependency

In the model's `pyproject.toml`:

```toml
dependencies = [
    "fwl-io",
]
```

The model depends on fwl-io, never on PROTEUS. `zenodo-get` and `osfclient` can be dropped once migration is complete.

## 2. Write the model's manifest

Run `fwl-io list` first. Use the existing key for shared data. Ask the owner to include your model in `required_by` where necessary. If two providers claim the same location, discovery excludes both manifests.

Put model-specific data in `src/mors/data/manifest.toml` for this example. Replace the illustrative key and DOI with your own. Use a published Zenodo **version** DOI. A concept DOI or a link to another service cannot supply the registry.

```toml
[interior.melting_curves.example]
name = "Example melting curves"
zenodo = "10.5281/zenodo.15728072"
required_by = ["mors"]
```

The example uses a small melting curve record to test retrieval. Choose the dataset that your model needs before you run it.

The [layout](../Explanations/manifests.md#the-fwl_data-layout) puts the files in `interior/melting_curves/example/r<record-id>`. For relocation of existing plain files, propose a mapping in `src/fwl_io/data/legacy_layout.toml` and check its path against the documented layout.

## 3. Generate and commit the registries

```bash
fwl-io sync src/mors/data/manifest.toml
```

Commit the registry files next to the manifest.

## 4. Register the manifest entry point

In the model's `pyproject.toml`:

```toml
[project.entry-points."fwl_io.manifests"]
mors = "mors.data:manifest_path"
```

Define the function in `src/mors/data/__init__.py`.

```python
from pathlib import Path

def manifest_path() -> Path:
    return Path(__file__).parent / 'manifest.toml'
```

## 5. Ship the data files with the package

The manifest and registries must be included in the package's data, or fetching fails at runtime on user machines:

```toml
[tool.setuptools.package-data]
mors = ["data/*.toml", "data/*.registry.txt"]
```

Reinstall the package after an entry point change. Run these commands in the model repository.

```bash
pip install -e .
fwl-io list
```

Check for your provider and key. Set [FWL_DATA](../Reference/environment.md) before the fetch.

## 6. Pass the paths to the reader

```python
from fwl_io import fetch_for

datasets = fetch_for('mors')
for path in datasets['interior.melting_curves.example']:
    print(path)
```

The dictionary maps each key to a list of paths. An empty dictionary means no dataset matched. Replace hardcoded paths in your model with these paths. For a single key, load the fetcher from the manifest so the version, mirror and archive settings follow the declaration.

```python
from fwl_io.manifest import fetcher_for_key

paths = fetcher_for_key('interior.melting_curves.example').fetch_all()
```

Remove the model's download code once every reader uses the returned paths.

## 7. Keep tests offline

For an isolated HTTP fixture use `create_fetcher` with a temporary `data_root` and local HTTP URLs in `base_urls`. Omit both repository DOIs to avoid a remote fallback. See `tests/test_fetch.py` in fwl-io.

To test a manifest without network access, populate the version folder below a temporary data root first. Include the stamp for extracted archives. Set `FWL_IO_OFFLINE=1` for the test.
