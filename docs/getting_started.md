# Getting started

Fetch the solar spectra with the command line or Python. The package includes the list of files and their checksums. The first download needs internet access.

## Install

```bash
pip install fwl-io
```

The distribution and the command are named `fwl-io`; the Python import is `fwl_io`, since Python does not allow hyphens in module names.

fwl-io requires Python 3.11 or newer. For development installs see [Installation](How-to/installation.md).

## Configure the data root

fwl-io writes into the shared FWL data tree, whose root is resolved from the `FWL_DATA` environment variable:

```bash
export FWL_DATA=~/fwl_data
```

There is no silent default location: if `FWL_DATA` is unset and no explicit path is passed, fwl-io raises an error. This mirrors how the rest of the ecosystem treats the variable and prevents data from quietly landing in the wrong place on shared machines.

## Fetch data

fwl-io includes the manifest and registry for the solar spectra. For a first download, run this command online.

```bash
fwl-io fetch --key star.spectra.solar
```

To fetch the same dataset from Python, use its key.

```python
from fwl_io.manifest import fetcher_for_key

solar = fetcher_for_key('star.spectra.solar')
paths = solar.fetch_all()
```

For a whole model, run `fwl-io list` first. Look for the model name under `required_by` in the installed manifests. For example, `fwl-io fetch zalmoxis` fetches the datasets that list Zalmoxis. In Python, import the model function with `from fwl_io import fetch_for`. If all providers load and no dataset lists the model, `fetch_for(model)` returns `{}` and `fwl-io fetch <model>` exits with status 1.

## Offline machines

`FWL_IO_OFFLINE=1` puts the command line and model fetches in offline mode. A fetch can still use a valid local file or copy it from `FWL_DATA_CACHE`. The Python methods `Fetcher.fetch` and `Fetcher.fetch_all` follow this setting unless you pass `offline=False` to permit a download. In offline mode, a file fetch (`Fetcher.fetch`, `Fetcher.fetch_all`) raises `OfflineDataError` for a missing or corrupt data file instead of a download, a model fetch (`fetch_for`, `fwl-io fetch <model>`) reports each failed dataset in one `RuntimeError`, and a command that needs the network (`sync`, `mirror`, `mirror-publish`, `mirror-sync`, `mirror-pin`, `check-mirrors`, `mirror-status`, `latest`) raises `OfflineModeError` before it connects. The command line prints these errors to standard error and returns status 1. On clusters, point `FWL_DATA_CACHE` at a read-only, pre-populated group share and fwl-io copies from it instead of downloading. See [Run on clusters](How-to/clusters.md).
