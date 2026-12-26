# Run on clusters

`FWL_DATA` is the writable data root. It has no default. Each job needs a destination even if a read-only cache supplies every file. Make sure a second account can read the group files and traverse their parent folders before you submit the jobs.

## Prepare a Slurm job

1. On a node with internet access, set `FWL_DATA` to the folder you want to populate. Install the packages that supply the model manifests.
2. Run `fwl-io list`. Fetch each model with `fwl-io fetch <model>`. This selects only datasets that name it in `required_by`.
3. Fetch optional data by key. For example, use `fwl-io fetch --key star.spectra.solar` for the solar spectra.
4. Run `fwl-io check <model>` for model data. Use `fwl-io cache check --key star.spectra.solar` for the optional example.

## Offline mode

In the job script, set the writable destination and disable downloads.

```bash
export FWL_DATA="$HOME/fwl_data"
export FWL_IO_OFFLINE=1
```

- A file fetch (`Fetcher.fetch`, `Fetcher.fetch_all`) raises `OfflineDataError` for a missing or corrupt data file instead of a download.
- A model fetch (`fetch_for`, `fwl-io fetch <model>`) reports each failed dataset in one `RuntimeError`.
- A command that needs the network (`sync`, `mirror`, `mirror-publish`, `mirror-sync`, `mirror-pin`, `check-mirrors`, `mirror-status`, `latest`) raises `OfflineModeError` before it connects.

See [Environment variables](../Reference/environment.md) for the Python override.

## Read-only group cache

Point

```bash
export FWL_DATA_CACHE=/projects/shared/fwl_data
```

at a pre-populated, read-only copy of the data tree (a group share). Before any download, fwl-io looks for the file there, verifies its checksum, and copies it into the job's own `FWL_DATA` atomically. The cache is never written to. Combined with offline mode this serves entire array-job campaigns from one shared tree with zero network access.

If the cache directory is absent on a compute node, fwl-io ignores it. Each separate destination needs space for its own copy.

## Concurrent jobs

Use one writer to populate archive datasets before other jobs read them. Give jobs separate destinations if the filesystem cannot coordinate locks.

A fetch normally takes a lock under `.fwl-io-locks` for the file it needs. Other jobs wait and check the result again. If locks fail or the wait exceeds the timeout, the fetcher warns and can continue without a lock. Set `lock_timeout` in Python to change the wait.

Temporary downloads and cache copies use `.fwl-io-staging`. When a fetch prepares this folder, it removes temporary downloads and copies older than a day. It leaves `prune-*` directories for [manual recovery](../Reference/cli.md#between-confirmation-and-removal). A local read alone need not trigger cleanup. Use the data checks above instead of counting files in these internal directories.
