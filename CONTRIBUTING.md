# Contributing

## Giving feedback

- Open a [GitHub issue](https://github.com/FormingWorlds/fwl-io/issues) for any suggestion, from naming to architecture. If it concerns one of the stated [design decisions](https://proteus-framework.org/fwl-io/Explanations/design/), say which one.
- Small fixes are welcome directly as pull requests.

## Development setup

Use a virtual environment with Python 3.11 or newer.

```bash
git clone https://github.com/FormingWorlds/fwl-io.git
cd fwl-io
pip install -e ".[develop]"
```

## Before opening a pull request

```bash
pytest -m "not slow"
ruff check src tests
ruff format --check src tests
python tools/agents/check_agents_md.py
```

The pull request suite excludes `slow`. It uses a local HTTP server for downloads. Plain `pytest` also runs the live Zenodo checks and needs internet access.

Use `unit` for isolated logic, `smoke` for a basic operation and `integration` for components that work together. Reserve `slow` for live checks. For a change in behaviour, add a test that fails without the change.

Start each new test file with one tier marker and a timeout. The test rules are in [tests/AGENTS.md](https://github.com/FormingWorlds/fwl-io/blob/main/tests/AGENTS.md). A pull request that changes the shared manifest also runs a live check that each record is in a Zenodo community.

## Releasing

Tag the release on `main` with its calendar version (`YY.MM.DD`). setuptools-scm reads the tag to set the package version. Publishing a GitHub release starts the PyPI workflow. A maintainer can also start the workflow manually.
