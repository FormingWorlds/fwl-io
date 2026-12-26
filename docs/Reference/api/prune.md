# Remove unreferenced versions

Inspect `plan_prune()` before deletion. Each item in `PruneReport.candidates` gives the full `path`, relative name `rel`, `state`, `size` in bytes, `detail` and `unknown_files`. The latter lists paths outside the stamp inventory.

| State | Meaning |
|---|---|
| `referenced` | An installed manifest uses this version. |
| `superseded` | The dataset is known, but its pin differs. |
| `orphaned` | No installed manifest claims this dataset folder. |
| `unrecognised` | The folder fails the stamp or directory checks. |
| `removed` | Prune deleted the version. |
| `refused` | A check prevented removal of the candidate. |
| `remove-failed` | A removal operation failed. |
| `gone` | The planned version is absent at application time. |

Check `ok` and `apply_refusal` before you use the result. The report lists `known_subdirs`, `manifest_errors`, `resolve_error`, `scan_error`, `lock_problem`, `lock_warnings` and `staged_remnants`. A successful dry run gives no permission to delete. Import the state constants and `human_bytes` from `fwl_io.prune`.

::: fwl_io.prune
