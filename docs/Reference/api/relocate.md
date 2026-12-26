# Move data to version folders

Read `RelocationReport.entries` together with `manifest_errors` and `layout_error`. Each `Relocation` gives the dataset `key`, `state`, `legacy_dir`, `target_dir`, `legacy_present`, `files` and `detail`. The file list names the planned or completed moves. An unresolved registry can leave the destination unknown.

| State | Meaning |
|---|---|
| `absent` | No old files to move. |
| `already-current` | The target is complete and no old difference needs attention. |
| `ready` | Verified files await a move. |
| `moved` | The move succeeded. |
| `incomplete` | The old folder lacks the expected files. |
| `mismatch` | The comparison found a difference. |
| `unresolvable` | A check could not establish a safe move. |
| `failed` | The move failed without a split. |
| `split` | Rollback left files in both locations. |

Import the state constants from `fwl_io.relocate`. Check `ready` as well as `ok` when you inspect a plan.

::: fwl_io.relocate
