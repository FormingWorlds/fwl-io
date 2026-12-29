# Run on clusters

Compute nodes on a cluster usually have no internet access, and many jobs share one data tree. fwl-io is built for that situation.

## Offline mode

```bash
export FWL_IO_OFFLINE=1
```

`FWL_IO_OFFLINE=1` puts the command line and model fetches in offline mode. A fetch can still use a valid local file or copy it from `FWL_DATA_CACHE`. The Python methods `Fetcher.fetch` and `Fetcher.fetch_all` follow this setting unless you pass `offline=False` to permit a download. In offline mode, a file fetch (`Fetcher.fetch`, `Fetcher.fetch_all`) raises `OfflineDataError` for a missing or corrupt data file instead of a download, a model fetch (`fetch_for`, `fwl-io fetch <model>`) reports each failed dataset in one `RuntimeError`, and a command that needs the network (`sync`, `mirror`, `mirror-publish`, `mirror-sync`, `mirror-pin`, `check-mirrors`, `mirror-status`, `latest`) raises `OfflineModeError` before it connects. The command line prints these errors to standard error and returns status 1. The `OfflineDataError` message names the missing file and the resolved data root. Populate `FWL_DATA` from a login node or a transfer job before submitting.

## Read-only group cache

Point

```bash
export FWL_DATA_CACHE=/projects/shared/fwl_data
```

at a pre-populated, read-only copy of the data tree (a group share). Before any download, fwl-io looks for the file there, verifies its checksum, and copies it into the job's own `FWL_DATA` atomically. The cache is never written to. Combined with offline mode this serves entire array-job campaigns from one shared tree with zero network access.

## Concurrent jobs

!!! warning "Shared data folders"

    Never run `fwl-io prune --delete` on a shared data folder because another environment can still need the versions it removes.

Many jobs can fetch into one `FWL_DATA` tree at the same time. fwl-io stages files in `<FWL_DATA>/.fwl-io-staging` on the same filesystem and moves them into place with an atomic rename.

When a fetch needs the staging directory, fwl-io tries to remove entries older than a day. A fetch that finds a valid file in the local tree skips this step.

To stop an array job from stampeding the mirrors, each target is also guarded by a per-file inter-process lock under `<FWL_DATA>/.fwl-io-locks`: when many jobs miss the same file at once, one downloads while the rest wait and then reuse the result. The lock is coherent across nodes wherever the shared filesystem supports it (verified on Kapteyn NFS and Hábrók Lustre, which is mounted with `flock`). It is best-effort by design: on a filesystem with no working lock manager, or if a lock holder stalls past `lock_timeout` (five minutes by default), waiters log a warning and fetch unguarded rather than failing or blocking the batch. `.fwl-io-staging` and `.fwl-io-locks` are internal bookkeeping directories; leave them out of `queued`-style completeness checks of the data tree.

## Recommended pattern for SLURM campaigns

1. On a login node: `fwl-io fetch <model>` for every model in the pipeline, into the shared tree. For Zalmoxis this is about 2.2 GB (measured on 2026-10-07).
2. In job scripts: `export FWL_IO_OFFLINE=1` and, if using a group share, `FWL_DATA_CACHE`.
3. A missing dataset then fails fast at job start with a clear message instead of thousands of jobs attempting downloads.
