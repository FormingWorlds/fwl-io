# Installation

Use the regular install to fetch data. For work on the source code, use the editable development install.

## Regular install

```bash
pip install fwl-io
```

The distribution and the command are named `fwl-io`; the Python import is `fwl_io`, since Python does not allow hyphens in module names.

fwl-io requires Python 3.11 or newer. The runtime dependencies are `filelock`, [pooch](https://www.fatiando.org/pooch/) and [requests](https://requests.readthedocs.io/).

## Development install

```bash
git clone https://github.com/FormingWorlds/fwl-io.git
cd fwl-io
pip install -e ".[develop]"
```

Run the checks:

```bash
pytest -m "not slow"
ruff check src tests && ruff format --check src tests
```

Plain `pytest` includes tests that contact Zenodo. Use `pytest -m "not slow"` to run the tests offline.

## Documentation build

```bash
pip install -e ".[docs]"
zensical serve        # local preview
zensical build --clean
```
