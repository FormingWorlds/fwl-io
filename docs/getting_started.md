# Getting started

## Install

Use Python 3.11 or newer in a virtual environment.

```bash
pip install fwl-io
```

The command is `fwl-io`. The Python package is `fwl_io`. See [Installation](How-to/installation.md) for a development environment.

## Configure the data root

A dataset is a group of files from a particular Zenodo record. Its key is the dotted name in a manifest, the list of datasets a package supplies.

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

## Choose another folder

For a single fetch, pass `data_root` to `fetcher_for_key` or use `--data-root` with `fwl-io fetch`. An explicit path takes precedence over `FWL_DATA`. A fetch needs one of these settings.

## Offline machines

Set `FWL_IO_OFFLINE=1` to use local data. An explicit `offline` argument to a fetch takes precedence. Set `FWL_DATA_CACHE` separately to let the fetcher look for files in a read-only group copy before it tries a download.

- A file fetch raises `OfflineDataError` if it cannot supply a required file or archive tree offline.
- `fetch_for` collects failures across the model's datasets and raises `RuntimeError`. The command exits with status 1 on failure.
- Operations that require a connection, such as registry synchronisation, raise `OfflineModeError` in offline mode.

See [Run on clusters](How-to/clusters.md).
