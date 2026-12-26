# API reference

The public API is exposed at the package top level:

```python
from fwl_io import (
    create_fetcher, Fetcher,            # fetching
    load_manifest, discover_manifests,  # manifests
    fetch_for, Dataset,
    check_for, check_dataset,           # validate-only checking
    relocate_all, plan_relocations,         # moving a legacy tree into the current layout
    plan_prune, apply_prune, prune_versions,  # removing unreferenced version directories
    select_datasets, cache_key, CacheKey,     # actions/cache keys of a data tree
    CheckReport, DatasetCheck, FileCheck,
    RelocationReport, Relocation, PruneReport, PruneCandidate,
    resolve_data_root, resolve_cache_root,
    DownloadError, OfflineDataError, OfflineModeError, MissingDataRootError,
    ManifestSchemaError,
    ProviderError, ErrorKind,           # why a manifest was left out of a report
    __version__,                        # the installed version
)
```

## Manifest errors

A provider is a package that supplies a manifest. Check `manifest_errors` in the report before you rely on the result. Each provider name maps to a `ProviderError` with a `message` and an `ErrorKind` in `kind`.

- A provider that fails to load affects all models because its list of consumers is unknown.
- A conflict excludes the providers that claim the same location. `check_for` reports the conflict for models that depend on those providers.
- Relocation and prune consider the whole installation and report all excluded providers.

## Modules

- [Fetching](fetch.md): `Fetcher`, `create_fetcher`, `DownloadError`, `OfflineDataError`
- [Checking](check.md): `check_for`, `check_dataset`, `CheckReport`, `DatasetCheck`, `FileCheck`
- [Relocating](relocate.md): `relocate_all`, `plan_relocations`, `RelocationReport`, `Relocation`
- [Pruning](prune.md): `plan_prune`, `apply_prune`, `prune_versions`, `PruneReport`, `PruneCandidate`
- [Cache keys](cache.md): `select_datasets`, `cache_key`, `CacheKey`
- [Manifests](manifest.md): `Dataset`, `load_manifest`, `discover_manifests`, `fetch_for`, `ManifestSchemaError`, `ProviderError`, `ErrorKind`
- [Registries](registry.md): registry file reading and writing
- [Sync](sync.md): registry generation from the Zenodo API
- [Paths](paths.md): `resolve_data_root`, `resolve_cache_root`, `MissingDataRootError`, `OfflineModeError`
