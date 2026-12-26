# Run on clusters

Compute nodes usually have no internet access, and many jobs share one data tree. Fetch the data on a node with internet access before you submit the jobs. In offline mode, the jobs then use only local files and the group cache.

`FWL_DATA` is the writable data root. It has no default. Each job needs one, even if a read-only cache supplies every file.

## Prepare a Slurm job

1. On a node with internet access, set `FWL_DATA` to the folder you want to populate. Install the packages that supply the model manifests.
2. Run `fwl-io list`. Fetch each model with `fwl-io fetch <model>`. This selects only datasets that name it in `required_by`. For Zalmoxis this is about 2.6 GB (measured on 2026-12-26).
3. Fetch optional data by key. For example, use `fwl-io fetch --key star.spectra.solar` for the solar spectra.
4. Run `fwl-io check <model>` for model data. Use `fwl-io cache check --key star.spectra.solar` for the optional example.

## Offline mode

In the job script, set the folder that you filled in step 1 and disable downloads.

```bash
export FWL_DATA=/path/to/fwl_data
export FWL_IO_OFFLINE=1
```

A missing file then raises an error instead of a download. [Environment variables](../Reference/environment.md#offline-mode) lists the error of each command and the Python override.

## Read-only group cache

Set `FWL_DATA_CACHE` to a pre-populated, read-only copy of the data tree, for example a group share:

```bash
export FWL_DATA_CACHE=/projects/shared/fwl_data
```

Before any download, fwl-io looks for the file there, verifies its checksum, and copies it into the job's own `FWL_DATA` atomically. The cache is never written to. Combined with offline mode this serves entire array-job campaigns from one shared tree with zero network access.

If the cache directory is absent on a compute node, fwl-io ignores it. Each separate destination needs space for its own copy. Make sure a second account can read the group files and traverse their parent folders before you submit the jobs.

## Concurrent jobs

Use one writer to populate archive datasets before other jobs read them. Give jobs separate destinations if the filesystem cannot coordinate locks.

A fetch normally takes a lock under `.fwl-io-locks` for the file it needs. Other jobs wait and check the result again. If locks fail or the wait exceeds the timeout, the fetcher warns and can continue without a lock. The wait is 300 s by default. To change it, pass `lock_timeout` to `create_fetcher`. `fetch_for`, `fetcher_for_key` and the commands use the default.

Temporary downloads and cache copies use `.fwl-io-staging`. When a fetch prepares this folder, it removes temporary downloads and copies older than a day. It leaves `prune-*` directories for [manual recovery](clean_data_tree.md#between-confirmation-and-removal). A local read alone need not trigger cleanup. Use the data checks above instead of counting files in these internal directories.
