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

```bash
pytest -m "not slow"
ruff check src tests
ruff format --check src tests
python tools/agents/check_agents_md.py
```

The pull request suite excludes `slow`. It uses a local HTTP server for downloads. Plain `pytest` also runs the live Zenodo checks and needs internet access.

## Documentation build

```bash
pip install -e ".[docs]"
zensical build --clean
```
