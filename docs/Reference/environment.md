# Environment variables

## Data locations

| Variable | Meaning |
|---|---|
| `FWL_DATA` | Writable data root. There is no default. Use `--data-root` on commands that accept it. Most Python functions take `data_root`. The path helpers take `explicit`. |
| `FWL_DATA_CACHE` | Optional read-only, pre-populated copy of the tree (for example a group share on a cluster). Before a download, fwl-io checks the checksum of a plain file or the stamp and listed files of an [extracted archive](../Explanations/manifests.md#archive-datasets). Ignored when the directory does not exist. |

## Offline mode

Set `FWL_IO_OFFLINE` to `1`, `true`, `yes` or `on` to prevent network access. The comparison ignores case. To override the variable for one call, pass `offline=True` or `offline=False` to `Fetcher.fetch` or `Fetcher.fetch_all`. `fetch_for` and the commands follow the variable.

- A file fetch (`Fetcher.fetch`, `Fetcher.fetch_all`) raises `OfflineDataError` for a missing or corrupt data file instead of a download.
- A model fetch (`fetch_for`, `fwl-io fetch <model>`) reports each failed dataset in one `RuntimeError`.
- A command that needs the network (`sync`, `mirror`, `mirror-publish`, `mirror-sync`, `mirror-pin`, `check-mirrors`, `mirror-status`, `latest`) raises `OfflineModeError` before it connects.

For a plain file, the error names the file. For an archive it names the version folder. The model command prints the report and exits with status 1.

## Credentials and workflow output

Keep `DATAVERSE_TOKEN` private. The commands `mirror`, `mirror-publish` and `mirror-sync` use it. A dry run of `mirror` needs no token. Completing a draft with `--into` needs one. Even a dry run of `mirror-sync` needs access to private drafts.

The command `fwl-io cache key` appends `key` and `restore-keys` to the file named by `GITHUB_OUTPUT`. If the variable is absent or empty, it prints them to standard output. See the [CLI reference](cli.md#fwl-io-cache).
