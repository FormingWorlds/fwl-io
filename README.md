# fwl-io

[![CI](https://github.com/FormingWorlds/fwl-io/actions/workflows/ci.yml/badge.svg)](https://github.com/FormingWorlds/fwl-io/actions/workflows/ci.yml)
[![Documentation](https://github.com/FormingWorlds/fwl-io/actions/workflows/docs.yaml/badge.svg)](https://proteus-framework.org/fwl-io/)
[![PyPI](https://img.shields.io/pypi/v/fwl-io)](https://pypi.org/project/fwl-io/)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE.txt)

fwl-io fetches reference data for [PROTEUS](https://github.com/FormingWorlds/PROTEUS) models. Releases use calendar versions (`YY.MM.DD`). See the [documentation](https://proteus-framework.org/fwl-io/) or report a problem in [GitHub issues](https://github.com/FormingWorlds/fwl-io/issues).

## Installation

Use Python 3.11 or newer in a virtual environment.

```bash
pip install fwl-io
```

The command is `fwl-io`. The Python package is `fwl_io`.

## Fetch a dataset

A **manifest** is a TOML file that gives each dataset a key, a Zenodo version DOI and a list of models that need it. A **registry** holds the file names and checksums for one dataset.

The data root is the writable folder where fwl-io stores reference files for PROTEUS models. Set it in the shell that runs the model. The following example uses the melting curves in the shared manifest, so it needs no model package.

```bash
export FWL_DATA="$HOME/fwl_data"
fwl-io list
fwl-io fetch --key interior.melting_curves.monteux_plus_600
fwl-io path interior.melting_curves.monteux_plus_600
```

The last command prints the version folder. In Python, use the same key to obtain the individual paths.

```python
from fwl_io.manifest import fetcher_for_key

curves = fetcher_for_key('interior.melting_curves.monteux_plus_600')
paths = curves.fetch_all()
for path in paths:
    print(path)
records = curves.provenance()
```

Each entry in `records` is a dictionary with the file name, source and checksum.

## How fwl-io finds data

fwl-io reads its shared manifest and those supplied by installed packages through `fwl_io.manifests`. A manifest that fails to load affects every model report. If providers claim the same location, fwl-io excludes the conflicting providers and reports the conflict for models they serve.

The fetcher checks local files first. For a download it tries Zenodo, then the optional Dataverse mirror. It checks the download against the committed registry before installation. For a single tar or zip archive it extracts the contents and discards the archive. A per-file lock limits duplicate downloads where the filesystem supports it.

Set `FWL_IO_OFFLINE=1` to use local data. An explicit `offline` argument to a fetch takes precedence. If you set `FWL_DATA_CACHE`, the fetcher can copy data from that folder even offline. Without a local or cached copy, the following errors apply.

- A file fetch (`Fetcher.fetch`, `Fetcher.fetch_all`) raises `OfflineDataError` for a missing or corrupt data file instead of a download.
- A model fetch (`fetch_for`, `fwl-io fetch <model>`) reports each failed dataset in one `RuntimeError`.
- A command that needs the network (`sync`, `mirror`, `mirror-publish`, `mirror-sync`, `mirror-pin`, `check-mirrors`, `mirror-status`, `latest`) raises `OfflineModeError` before it connects.

## Adding a dataset

1. Upload the files to Zenodo and record the **version** DOI. Obtain acceptance into the `proteus_framework` or `paleos` community.
2. Declare the dataset in the appropriate manifest: the shared manifest in this repository for data consumed by several models, or the consuming model's own manifest for model-specific data. The dotted key sets the path below the data root. A version folder named `r<record-id>` holds the files.
3. Run `fwl-io sync <manifest>` and commit the manifest change together with the generated registry file. Packages that ship their own manifest must include both the manifest and its registry files in their package data, or fetching fails at runtime on the user's machine.
4. Optionally mirror the deposit to Dataverse (byte-identical, tabular ingest disabled) and add the `dataverse` DOI.

## Development

From a checkout, install the development dependencies with `pip install -e ".[develop]"`.

```bash
pytest -m "not slow"
ruff check src tests
ruff format --check src tests
python tools/agents/check_agents_md.py
```

The pull request suite excludes `slow`. It uses a local HTTP server for downloads. Plain `pytest` also runs the live Zenodo checks and needs internet access.
