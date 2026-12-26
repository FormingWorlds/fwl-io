# Installation

## Regular install

Use Python 3.11 or newer in a virtual environment.

```bash
pip install fwl-io
```

The command is `fwl-io`. The Python package is `fwl_io`. The installation includes pooch, requests and filelock. To display download progress, install `pip install "fwl-io[progress]"`, which adds tqdm.

[Set the data root and fetch a dataset](../getting_started.md#configure-the-data-root).

## Development install

```bash
git clone https://github.com/FormingWorlds/fwl-io.git
cd fwl-io
pip install -e ".[develop]"
```

Before a pull request, run the checks in [Contributing](../Community/CONTRIBUTING.md).

## Documentation build

```bash
pip install -e ".[docs]"
zensical build --clean
```
