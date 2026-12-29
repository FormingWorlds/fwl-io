"""Resolution of the data root, the optional shared cache, and offline mode.

The data root is resolved in this order:

1. An explicit path passed by the caller.
2. The ``FWL_DATA`` environment variable.

There is deliberately no silent fallback: the FWL ecosystem treats
``FWL_DATA`` as required, and inventing a default location would hide
misconfiguration (on clusters it would quietly download gigabytes into a
per-user directory instead of the shared tree). An unset root raises
:class:`MissingDataRootError` with instructions.

``FWL_DATA_CACHE`` may point at a read-only, pre-populated copy of the data
tree (for example a group-shared directory on a cluster). It is searched
before any download is attempted and is never written to.

Set ``FWL_IO_OFFLINE`` to ``1``, ``true``, ``yes`` or ``on`` to enable offline mode
for the command line and model fetches. A fetch can still use a valid local
file or copy it from ``FWL_DATA_CACHE``. The Python methods ``Fetcher.fetch``
and ``Fetcher.fetch_all`` follow this setting unless you pass ``offline=False``
to permit a download. In offline mode, a file
fetch (``Fetcher.fetch``, ``Fetcher.fetch_all``) raises ``OfflineDataError`` for a
missing or corrupt data file instead of a download, a model fetch (``fetch_for``,
``fwl-io fetch <model>``) reports each failed dataset in one ``RuntimeError``, and a
command that needs the network (``sync``, ``mirror``, ``mirror-publish``,
``mirror-sync``, ``mirror-pin``, ``check-mirrors``, ``mirror-status``, ``latest``)
raises ``OfflineModeError`` before it connects. The command line prints these
errors to standard error and returns status 1.
"""

from __future__ import annotations

import os
from pathlib import Path

_TRUTHY = frozenset({'1', 'true', 'yes', 'on'})


class MissingDataRootError(RuntimeError):
    """No data root is configured: FWL_DATA is unset and no path was given."""


class OfflineModeError(RuntimeError):
    """An operation needs the network while offline mode is active."""


def resolve_data_root(explicit: str | Path | None = None, *, create: bool = True) -> Path:
    """Return the writable root of the FWL data tree, creating it if needed.

    Parameters
    ----------
    explicit : str | Path | None
        Caller-supplied override. When None, ``FWL_DATA`` must be set.
    create : bool
        Create the directory when it does not exist. A caller that only reads
        or removes from an existing tree passes False and checks for itself.

    Returns
    -------
    Path
        Absolute path to the data root directory.

    Raises
    ------
    MissingDataRootError
        When neither an explicit path nor ``FWL_DATA`` is available.
    """
    if explicit is not None:
        root = Path(explicit)
    elif os.environ.get('FWL_DATA'):
        root = Path(os.environ['FWL_DATA'])
    else:
        raise MissingDataRootError(
            'no data root configured: set the FWL_DATA environment variable '
            'or pass an explicit data_root path'
        )
    root = root.expanduser().absolute()
    if create:
        root.mkdir(parents=True, exist_ok=True)
    return root


def existing_data_root(explicit: str | Path | None = None) -> Path:
    """Return the data root, which must already exist; this never creates it.

    Raises
    ------
    FileNotFoundError
        When the resolved root is not an existing directory, so a mistyped root fails
        clearly rather than reading as an empty tree.
    """
    root = resolve_data_root(explicit, create=False)
    if not root.is_dir():
        raise FileNotFoundError(f'the data root {root} does not exist or is not a directory')
    return root


def resolve_cache_root() -> Path | None:
    """Return the read-only shared cache root, or None if not configured.

    The cache is configured through the ``FWL_DATA_CACHE`` environment
    variable and is only used when the directory actually exists.
    """
    raw = os.environ.get('FWL_DATA_CACHE')
    if not raw:
        return None
    cache = Path(raw).expanduser().absolute()
    if not cache.is_dir():
        return None
    return cache


def is_offline() -> bool:
    """Return True when ``FWL_IO_OFFLINE`` requests fully offline operation."""
    return os.environ.get('FWL_IO_OFFLINE', '').strip().lower() in _TRUTHY


def require_online(what: str) -> None:
    """Raise :class:`OfflineModeError` naming ``what`` when offline mode is active."""
    if is_offline():
        raise OfflineModeError(
            f'{what} needs the network and offline mode is active; unset FWL_IO_OFFLINE'
        )
