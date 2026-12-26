# Design decisions

A calculation depends on the exact tables it reads. fwl-io separates the choice of a dataset version from the servers that supply its files.

## One shared package, per-model data ownership

fwl-io supplies common datasets. A model package can register its own manifest through `fwl_io.manifests`. A provider that fails to load leaves its list of consumers unknown, so every model check and fetch reports that failure. Conflicts between readable providers affect the models they serve. See [Discovery](manifests.md#discovery).

## Committed registries instead of live API lookups

A registry lists the expected names and checksums. A reviewer can inspect a changed checksum in the same pull request as the manifest. A compute node can check an existing file without a connection.

## Version DOIs only

A concept DOI can refer to a different deposit as authors publish new versions. Each manifest entry pins a version DOI so two installations request the same deposit.

## Zenodo required, Dataverse as mirror

Zenodo supplies the file names and checksums. A Dataverse copy must provide the same bytes. Disable tabular ingest when you create the mirror because conversion can change those bytes.

## FWL_DATA is required

A fetch needs a data root, either an explicit path or `FWL_DATA`. A default in a home folder could fill a user's quota on a cluster.

## Offline-first

A fetch can supply data from the local tree or copy it from `FWL_DATA_CACHE`. Set `FWL_IO_OFFLINE=1` to prevent downloads unless a caller explicitly requests online access.

- A file fetch (`Fetcher.fetch`, `Fetcher.fetch_all`) raises `OfflineDataError` for a missing or corrupt data file instead of a download.
- A model fetch (`fetch_for`, `fwl-io fetch <model>`) reports each failed dataset in one `RuntimeError`.
- A command that needs the network (`sync`, `mirror`, `mirror-publish`, `mirror-sync`, `mirror-pin`, `check-mirrors`, `mirror-status`, `latest`) raises `OfflineModeError` before it connects.

For an archive, the offline error identifies the version folder.

## Inspect data without a fetch

Use `fwl-io check` to inspect a model's data without downloading replacements. A fetch can write files even offline if the group cache supplies them. A check reports unreadable files, missing registries and manifest errors. It also reports a model with no declared data.

An archive member is a file or folder inside an archive. The completion stamp is a small JSON file in the version folder. It records the registry and, for an archive, the extracted file names.

## Atomic placement, distinct failure classes

Every write is staged on the destination filesystem and moved into place with an atomic rename. Network or checksum failures raise a download error listing every mirror attempt; local problems (read-only tree, full disk) raise their own OSError.

*Why*: interrupted jobs must never leave half-written files that later runs trust, and a permissions problem on the data root must not masquerade as a network problem, which sends the user debugging the wrong thing.

## Known limitations

- The fetcher checks the archive against the registry before extraction. It can detect a missing member on reuse, but a change to the bytes of an existing member can go undetected.
- Each new Zenodo version needs a separate mirror. The [weekly report](../How-to/mirror_dataset.md#the-weekly-report-the-draft-and-the-pin) lists missing mirrors and newer records. A maintainer starts the mirror workflow.
- Registries use the checksums Zenodo publishes, usually MD5.
- The mirror command has no download progress bar.
