# Move data to version folders

Read `RelocationReport.entries` together with `manifest_errors` and `layout_error`. Each `Relocation` gives the dataset `key`, `state`, `legacy_dir`, `target_dir`, `legacy_present`, `legacy_redundant`, `files` and `detail`. The file list names the planned or completed moves. An unresolved registry can leave the destination unknown.

| State | Meaning |
|---|---|
| `absent` | No move is available and the check did not establish a complete target. |
| `already-current` | The target is complete. Read `detail` for missing or extra files in the old folder. |
| `ready` | Verified files await a move. |
| `moved` | The move succeeded. |
| `incomplete` | The old folder lacks the expected files. |
| `mismatch` | The comparison found a difference. |
| `unresolvable` | A check could not establish a safe move. |
| `failed` | The move failed without a split. |
| `split` | Rollback left files in both locations. |

Only an exact copy has `legacy_redundant=True`. A folder that contains unrelated files must stay in place.

Import the state constants from `fwl_io.relocate`. Check `ready` as well as `ok` when you inspect a plan.

::: fwl_io.relocate
