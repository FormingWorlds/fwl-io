# CLI reference

A manifest declares datasets and the models that use them. A registry lists the expected files and checksums for one dataset. Run `fwl-io --help` to list the commands.

| Task | Commands |
| --- | --- |
| Find and fetch data | `list`, `fetch`, `path` |
| Check local data | `check`, `cache check` |
| Tidy a data folder | `relocate`, `prune` |
| Declare a dataset | `sync` |
| Look for newer Zenodo versions | `latest`, `mirror-status` |
| Create and check mirrors | `mirror`, `mirror-publish`, `mirror-sync`, `mirror-pin`, `check-mirrors` |
| Cache data in GitHub Actions | `cache` |

Success returns 0. Most operation failures return 1. Invalid arguments can return 2. See each command for additional codes. Error messages normally go to standard error. Check commands print reports on standard output.

Set `FWL_IO_OFFLINE` to `1`, `true`, `yes` or `on` to prevent network access. Other values leave downloads enabled. A command that needs the network (`sync`, `mirror`, `mirror-publish`, `mirror-sync`, `mirror-pin`, `check-mirrors`, `mirror-status`, `latest`) exits 1 with the offline message before it connects. See [Environment variables](environment.md).

## fwl-io sync

```bash
fwl-io sync path/to/manifest.toml
```

Queries the Zenodo record of every dataset in the manifest and rewrites the registry file next to the manifest. Rejects concept DOIs. All datasets are attempted; per-dataset failures are collected and reported together at the end, and successfully synced registries are still written.

## fwl-io list

```bash
fwl-io list
```

Lists every dataset from all installed manifests with its key and consumers. When a manifest gives a dataset a human-readable `name` that differs from its key, that label is printed on the next line below the key. Datasets without a committed registry are flagged `[NO REGISTRY]`. Providers whose manifest fails to load are reported on stderr as `FAILED TO LOAD`, and providers left out because they conflict with another installed manifest as `NOT USED`; either sets the exit status to 1.

## fwl-io fetch

```bash
fwl-io fetch <model> [--data-root PATH] [--progress | --no-progress]
fwl-io fetch --key <dotted.key> [--data-root PATH] [--progress | --no-progress]
```

The model name matches `required_by` without regard to case. The command tries all matching datasets and reports failures together. Successful files stay in place. No match gives status 1. A manifest that fails to load affects all models. A conflict affects models that lose a dataset.

Use `--key` for one dataset, including one without consumers. The command stops at the first file failure. It also fails if it cannot confirm the completed fetch from its stamp. On success it prints the file count. Both forms use `--data-root` in preference to `FWL_DATA`.

A download progress bar shows by default when stderr is a terminal; `--progress` forces it on and `--no-progress` off. The bar needs the optional `tqdm` dependency (`pip install "fwl-io[progress]"`); without it, or when there is no stderr to draw on, the fetch runs with no bar.

## fwl-io path

```bash
fwl-io path <dotted.key> [--data-root PATH]
```

Prints the version folder of a dataset, for example `$FWL_DATA/atmos_clim/spectral_files/dayspring/48/r15721749`, when a completed fetch left it in place: a current stamp and every registry file present (every recorded member for an archive dataset). This checks presence. Use `fwl-io cache check --key <dotted.key>` to verify plain files. Otherwise it names the directory and the fetch command on stderr and exits 1. A key that no installed manifest declares, or a data root that does not exist, exits 1 too. Nothing is downloaded or written.

## fwl-io check

```bash
fwl-io check <model> [--data-root PATH]
```

Check the datasets selected by `required_by` without a download. The command can create a missing data root. In contrast, `path`, `prune` and `cache check` require an existing root.

Each dataset line gives the key, `ok` or `FAILED`, the file count and totals for any faults. The Python report gives individual file states.

- Plain files can be `ok`, `missing`, `mismatch` or `unreadable`. Checking reads the full contents to compare checksums.
- For an archive the registry describes the packed file. Extracted members can be `present` without a checksum comparison. The line says `presence only`.

### Failures outside the file checks

| Message | What to check |
| --- | --- |
| `MANIFEST FAILED TO LOAD` | Repair the named provider. Its consumers are unknown, so this affects every model. |
| `MANIFEST NOT USED` | Resolve a conflict that excludes data for this model. Use `fwl-io list` for all conflicts. |
| `NOT CHECKED` | The dataset could not be resolved. Check whether its registry exists. |

Any of these errors, a file fault or no matching dataset gives status 1. Otherwise the command exits 0. The closing line distinguishes `all data present and verified` from `all data present, N dataset(s) by presence only`. In Python, `check_for` returns a report. Its `ok` is false for an empty check. Its `verified` also requires a checksum comparison for every file.

## fwl-io cache

```bash
fwl-io cache key   --prefix PREFIX [--provider NAME ...] [--key DOTTED.KEY ...]
fwl-io cache fetch [--provider NAME ...] [--key DOTTED.KEY ...] [--data-root PATH]
fwl-io cache check [--provider NAME ...] [--key DOTTED.KEY ...] [--data-root PATH]
```

Use these commands with `actions/cache` in GitHub Actions. Select datasets by repeating `--provider` for whole manifests or `--key` for individual keys. The provider name appears in brackets in the listing. An empty selection, duplicate dataset or unknown name gives status 1.

The cache key includes the prefix and a SHA-256 digest. The digest covers the release without its local suffix and each dataset's folder, extraction type and registry checksums in folder order. Selection order does not change it.

Choose 1 to 100 ASCII letters, digits or characters from `._-` for the prefix. Use distinct prefixes so that neither starts with the other. The command writes `key` and `restore-keys` to `GITHUB_OUTPUT` or standard output. It prints the key on standard error.

Manifest datasets use version folders. A prefix restore can therefore supply files from earlier pins alongside the current files. A Python caller can supply a dataset without a version. In that case `cache_key` returns an empty restore prefix and lists the keys in `unversioned`. Only the command prints a warning.

This example uses a key from the shared manifest. Install fwl-io in the job first.

```yaml
- id: cachekey
  run: fwl-io cache key --prefix curves-fwl-data- --key interior.melting_curves.wolf_bower_2018
- uses: actions/cache@v4
  with:
    path: ${{ github.workspace }}/fwl_data
    key: ${{ steps.cachekey.outputs.key }}
    restore-keys: ${{ steps.cachekey.outputs.restore-keys }}
- run: fwl-io cache fetch --key interior.melting_curves.wolf_bower_2018 --data-root ${{ github.workspace }}/fwl_data
- run: fwl-io cache check --key interior.melting_curves.wolf_bower_2018 --data-root ${{ github.workspace }}/fwl_data
```

`actions/cache` saves an entry only on an exact-key miss and never saves over one it hit, so `fetch` runs every time: on a complete tree it downloads nothing, and after a restore from an older entry it completes the tree before the save. A restored tree keeps the version folders of older pins beside the new ones until `fwl-io prune` removes them. `check` then reports each dataset as `<folder>: <found>/<expected> files ok` (`present` for an archive dataset, whose members are checked for presence only, and `faulty` when a file is missing or differs) and exits 1 on any fault; a data root that does not exist exits 1 and is not created.

## fwl-io relocate

```bash
fwl-io relocate [--data-root PATH] [--dry-run]
```

Use `fwl-io relocate` to reuse files in an old data folder after a change of layout. The command checks each dataset against its registry, the list of expected files and checksums. It moves matching files to the version folder without a download.

**Check whether other programs still read the old paths. Stop all writers on the tree before a move.** Relocation does not check the fetch lock. A file created between the destination check and the move can be overwritten.

Run `fwl-io relocate --dry-run` to see the plan. This can create the data root but moves no files. The plan does not test write access or free space.

### What moves and what stays

The command checks installed datasets that have an entry in the table of old locations. For each dataset it checks the registered paths.

- A wrong checksum in the old folder blocks the move for that dataset.
- An intact file in the version folder stays there. Its old copy also stays in place.
- A different file in the version folder blocks a move that would overwrite it. If the old folder lacks that file, other files can still move.
- Missing files do not prevent a partial move. Run `fwl-io fetch <model>` afterwards to fill gaps and write the stamp that records the dataset version.

The command removes folders it empties and stops at the data root. A move can leave other files in the old folder. Check the contents before you remove the folder yourself.

### When the version folder is complete

Both folders stay in place. The command calls the old copy redundant only when every registered file matches and there are no extra files. A hidden file or a file from another dataset in a shared folder counts as extra for this dataset.

| Comparison with the registry | Report |
| --- | --- |
| All files match, or the old folder is absent | `already-current` |
| Only missing or extra files in the old folder | `already-current` with the differences listed |
| A wrong checksum in the old folder | `mismatch` with the names under `files differ` |
| A link, a blocked path or a special file or directory in place of a registered file | `unresolvable` |
| The command cannot read part of the old folder | `unresolvable` |

If the checksum comparison succeeds, the report retains any differences alongside links, blocked paths, special files or unreadable subfolders. If a registered file cannot be read for hashing, the report can stop at that error for the dataset.

### Other states

- `ready` gives the number of files that can move. A successful move gives `moved`.
- `absent` means there is no move to make and the command could not establish that the version folder is complete. A partial move can leave some files there. If the old folder is gone, the report can omit damaged files in the version folder. Run `fwl-io check <model>` to inspect the data.
- `incomplete` means the old folder exists but contains none of the registered files and the version folder has no verified file.
- `mismatch` also covers a move that would overwrite a different file. Inspect both copies before you fetch the dataset again.

### Why a dataset can be unresolvable

- The registry cannot be read, even if the old folder is absent. Check the installed manifest and the registry.
- The old folder exists but the registry is empty. Run `fwl-io sync` with the path to the manifest.
- The old folder holds an archive dataset. Its registry gives the checksum of the packed archive. Fetch the dataset again or move it by hand after you check the extracted files.
- A path leaves the data root, crosses a symbolic link or cannot be read. Check the path and permissions. When the old folder is absent, the check of the version folder alone can follow directory links.
- The system lacks the checks needed for a safe move. These require `O_DIRECTORY`, `O_NOFOLLOW`, directory-relative open, stat, mkdir and rename, and stat without following the last link. A move needs neither flock nor a symlink-safe recursive delete.

### Failures and exit status

A failed move attempts to restore the files and continues to the next dataset. The report says `failed` if no files remain displaced. If it says `split`, inspect both folders because the restore failed.

Exit status 1 means at least one entry is `incomplete`, `mismatch`, `unresolvable`, `failed` or `split`, or the report includes one of these messages.

- `LEGACY LAYOUT UNREADABLE` means the table of old locations could not be read.
- `MANIFEST FAILED TO LOAD` means an installed package could not supply its manifest.
- `MANIFEST NOT USED` means a conflict excluded a manifest.

The command skips the datasets of an excluded manifest. A clean run exits 0.

The Python functions are `fwl_io.plan_relocations` and `fwl_io.relocate_all`. In a plan, `Relocation.files` lists the proposed moves for a ready entry. A result retains that list for moved, failed and split entries.

## fwl-io prune

```bash
fwl-io prune [--data-root PATH] [--delete] [--include-orphans] [--yes] \
    [--allow-empty-reference-set] [--include-unknown-files]
```

A dataset pinned to a Zenodo record lives at `<data-root>/<subdir>/r<record-id>`. When the pin changes, the fetcher puts the new version beside the old one. Run `fwl-io prune` to see which versions the installed manifests no longer use and how much space they occupy. This deletes nothing. Add `--delete` to remove old versions.

**Check all environments that share the data root before you delete anything.** A version that this environment no longer uses can still be essential to another one. Stop all fetches and other changes to the tree on every host before deletion.

### Options

The default is a dry run. It prints a plan with the size of each directory and totals by category. It creates no files. The data root must already exist.

| Option | Effect |
| --- | --- |
| `--data-root PATH` | Inspect this directory instead of the configured data root. |
| `--delete` | Remove superseded directories after confirmation. |
| `--include-orphans` | Also select orphaned directories. |
| `--allow-empty-reference-set` | Allow orphan removal even if the installed manifests declare no datasets. Check the installation first. This option has no effect without `--include-orphans`. |
| `--include-unknown-files` | Permit deletion of the unknown files listed for all selected directories. |
| `--yes` | Skip the confirmation prompt. All other checks still apply. |

### How to read the plan

- **Referenced** means a current pin uses the directory. It stays. All referenced versions together form the reference set.
- **Superseded** means an installed manifest uses the dataset subdirectory but no current pin uses this version.
- **Orphaned** means no installed manifest uses the dataset subdirectory.
- **Unrecognised** means the directory cannot be identified as a separate version that is safe to remove. It stays. Examples include a missing or mismatched stamp, a nested stamp or version, a subdirectory on another filesystem and an incomplete directory scan.

A dry run uses existing directory names to check whether the filesystem ignores case. If none of those names has letters with distinct upper and lower case, the dry run uses exact matches. It can count fewer superseded directories than a deletion run, which can create a temporary file to check.

### Unknown files

A fetch writes a stamp called `.fwl-io.json` in the version folder. It records the record ID and dataset subdirectory. The inventory in the stamp lists the files that belong to the version. For a plain dataset it lists the downloaded files. For an archive it lists the extracted members.

Under each superseded or orphaned directory, the plan lists unknown paths relative to that directory. These include files absent from the inventory and symbolic links, even links with a listed name. Without an inventory, every file except the stamp counts as unknown. The check compares names only. It cannot detect your edits to a listed file or a stamp that already lists your own files. Empty subdirectories disappear with the version and do not appear in the list.

If any selected directory contains unknown files, `--delete` refuses the whole plan unless you pass `--include-unknown-files`. Move files you need to keep outside the version folder. Read the new plan before you confirm. Neither `--yes` nor `--include-orphans` gives permission to delete unknown files.

### When deletion stops

Deletion needs directory handles that exclude symbolic links, directory-relative renames, safe recursive removal and `flock`. On platforms without these facilities, such as Windows, you can still inspect the plan. A lock directory that the platform cannot check causes the dry run to fail.

The following conditions prevent deletion across the tree.

- A manifest fails to load or conflicts with another manifest, or a dataset's version folder cannot be determined. The list of versions in use is incomplete.
- Part of the data root or a referenced version cannot be read. Prune checks inside referenced versions only for deletion, so the dry run can succeed first.
- A fetch holds a lock anywhere on the tree, or a lock cannot be checked. The lock directory must be a plain directory and the entries must be regular files.
- The plan includes a path outside the data root.

### Locks and checks during removal

Prune checks the fetch locks and each directory again before it removes anything. It cannot detect every fetch, so stop all fetches on every host first. [Clean a data tree](../How-to/clean_data_tree.md) explains the limits.

### Exit status and Python functions

A clean plan or successful deletion exits with status 0. Status 1 means an incomplete plan, a lock problem, a refused or failed deletion, a confirmed target that prune had to keep, or a declined confirmation. Refusals include unknown files without permission and orphan removal with an empty reference set without the override.

The command calls `fwl_io.plan_prune` and passes the confirmed plan to `fwl_io.apply_prune`. Use `fwl_io.prune_versions` to plan and optionally delete in one call. Both deletion functions accept `include_unknown_files=True`.

## fwl-io mirror

```bash
fwl-io mirror <zenodo-doi> --collection <alias> \
    [--dataverse-url URL] [--contact-name NAME] [--contact-email EMAIL] [--subject SUBJECT] \
    [--file NAME ...] [--licence NAME] [--into PERSISTENT_ID] [--no-publish] [--dry-run]
```

**A direct creation publishes by default.** Choose `--no-publish` to inspect a private draft first. The [community rule](../How-to/add_dataset.md#1-bring-the-files-into-the-proteus-framework-community-on-zenodo) applies even to a dry run and draft completion.

| Operation | Credentials and effect |
| --- | --- |
| `--dry-run` | Download and map metadata without a token, contact email or Dataverse write. |
| New dataset | Set `DATAVERSE_TOKEN` and supply `--contact-email`. The client checks each download, uploads it with tabular ingest disabled and prints the DOI on success. |
| `--into PERSISTENT_ID` | Set `DATAVERSE_TOKEN`. Complete a never-published draft of this record without a new contact email. This cannot publish or run with `--dry-run`. |

`--dataverse-url` selects the server, by default `https://dataverse.nl`. The default `--contact-name` is `PROTEUS Framework`. The default `--subject` is `Astronomy and Astrophysics`. The server validates the subject on creation.

Repeat `--file NAME` to select files. Without it the command mirrors the full deposit. An unknown name fails. For an author-approved licence override, supply `--licence NAME` with `--no-publish`. This requires one unmatched Zenodo licence and excludes `--into` and `--dry-run`.

See [Mirror a deposit](../How-to/mirror_dataset.md) for transfer checks, file replacement, retry intervals and draft recovery. Check the draft contents before publication, especially when only file sizes could be compared.

## fwl-io mirror-publish

```bash
fwl-io mirror-publish <persistent-id> \
    [--dataverse-url URL] [--version-type VERSION_TYPE]
```

Set `DATAVERSE_TOKEN` to publish a reviewed draft. Pass its persistent identifier, for example `doi:10.34894/EXAMPLE`. The server option `--dataverse-url` defaults to `https://dataverse.nl`. Use `major` (default) or `minor` for `--version-type`.

The command creates no dataset. It exits 1 if the dataset is already published, the draft cannot be found or the [source check](../How-to/mirror_dataset.md#publishing-a-reviewed-draft) fails.

## fwl-io mirror-status

```bash
fwl-io mirror-status
```

Finds datasets in the installed manifests that need a mirror or a new pin. It queries only Zenodo. It reads `<record>/versions/latest` once per record and checks community membership for records without a Dataverse pin.

| Line | Meaning |
| --- | --- |
| `UNPINNED` | No Dataverse pin. The line gives the Zenodo DOI. |
| `STALE` | A newer Zenodo version needs a pin and a mirror. A dataset can also be `UNPINNED`. |
| `OUTSIDE` | The unpinned record fails the [community rule](../How-to/add_dataset.md#1-bring-the-files-into-the-proteus-framework-community-on-zenodo). No mirror is created for it. |
| `UNREADABLE` | The command could not read the Zenodo record. |
| `FAIL` | Discovery excluded a manifest. Look for `MANIFEST FAILED TO LOAD` or `MANIFEST NOT USED`. |

Exit status is 1 for an excluded manifest or offline mode, then 5 for a missing or stale pin. An unreadable record alone gives 3. Otherwise the command exits 0.

## fwl-io latest

```bash
fwl-io latest [--prefix PREFIX]
```

Checks the Zenodo version of each dataset whose key starts with `PREFIX`. Omit the prefix to check every installed dataset. The command reads `<record>/versions/latest` once per record without retries. For a repeated key it names each declaration as `<key> (Zenodo <record>)`.

| Line | Meaning |
| --- | --- |
| `STALE` | A newer version exists. Update the manifest pin. |
| `GONE` | The reply lacks a record ID or Zenodo returned HTTP 4xx other than 401, 403, 408 or 429. |
| `UNREADABLE` | The read failed for another reason, such as a timeout, a truncated response, invalid JSON or a server error. |

The summary counts current pins, stale pins and unchecked records. Unchecked records include those marked `GONE`. The first applicable exit status takes precedence.

- 1 means an excluded manifest, offline mode or a prefix with no matches.
- 5 means a newer version exists.
- 4 means a record is gone or no record could be read.
- 3 means some reads failed but the other pins are current.
- 0 means every selected pin is current.

The daily workflow `latest-paleos.yaml` runs `fwl-io latest --prefix interior.eos.paleos`. Status 3 gives a warning. All other nonzero codes fail the run, including a Zenodo outage that affects every PALEOS record.

## fwl-io mirror-sync

```bash
fwl-io mirror-sync --collection <alias> \
    [--dataverse-url URL] [--contact-name NAME] [--contact-email EMAIL] [--dry-run]
```

This command creates at most one draft and never publishes or edits a manifest. Set `DATAVERSE_TOKEN` even with `--dry-run` so that the listing includes private drafts. Set `--contact-email` for creation. The default server is `https://dataverse.nl` and the default contact name is `PROTEUS Framework`.

If discovery excludes a manifest, the command prints the manifest failures and stops. Otherwise it prints the status report and checks the collection. The search index can lag a recent creation. A listing whose size differs from the server count is an error.

| Line | Meaning |
| --- | --- |
| `SKIPPED` | A newer version exists, the record lacks community acceptance or Zenodo could not be read. |
| `PIN MISSING` | Another pin or the collection identifies a published mirror. Check the suggested pin command. |
| `WAITING` | Inspect an unpublished dataset in the collection. |
| `NOT FILED` | The source note identifies no unique Zenodo record. |

### Draft selection and verification

The first eligible record supplies the files requested by all its datasets. One unrestricted dataset selects the entire deposit. A dry run identifies the record without creating the draft.

The check requires a draft, a licence, one matching source record and exactly the selected files. Each download must match the checksums from Zenodo and Dataverse. A storage redirect receives no token. Other requests with the token do not follow redirects.

### Failure and exit status

A refusal before creation can let another record proceed. A `FAIL draft` line ending in `no draft was created` identifies such a failure. Otherwise inspect the log and collection. The client can remove its own empty draft on failure. If a file arrived it keeps the draft. An incomplete check leaves the draft unverified.

- 0 means no draft was needed, a dry run succeeded or the new draft passed verification.
- 1 means a manifest, listing, creation or verification failed, or offline mode prevented the operation. A later successful draft does not cancel a failure.
- 3 indicates an unreadable Zenodo record with no other failure.

## fwl-io mirror-pin

```bash
fwl-io mirror-pin <persistent-id> [--manifest FILE]
```

Writes the DOI of a published Dataverse mirror into the shared manifest. Use `--manifest FILE` to edit another manifest. The command needs no token, leaves Dataverse unchanged and makes no commit.

The source note must name exactly one Zenodo record. The command checks every installed dataset of that record against the mirror as `check-mirrors` does.

- For a dataset in the selected file, `PINNED` reports the pin and any DOI it replaces. The command writes `dataverse = "<doi>"` after the `zenodo` line and refuses unrelated edits.
- For a dataset in another package, the output gives the pin to add there.
- A missing file, an unsuccessful check or an excluded manifest gives `FAIL` and exit 1.

A successful edit exits 0. On failure, the command leaves the manifest unchanged or restores it and marks pending pins `NOT PINNED`. If restoration fails, it reports `FAIL` and marks each pin `CHECK`. Inspect the file before you commit it.

## fwl-io check-mirrors

```bash
fwl-io check-mirrors [--dataverse-url URL] [--timeout SECONDS]
```

Checks every `dataverse` pin in the installed manifests. The command reads only published data and needs no token. It reads each Zenodo record once, even if the request fails.

The DOI must identify a released dataset with the source note `Mirror of Zenodo deposit <doi>` for the pinned Zenodo DOI. Each registry file must meet these conditions.

- It occurs exactly once and has no access restriction.
- Its embargo ends today or earlier, if present. An unreadable `dataFile.embargo.dateAvailable` blocks the file. DataverseNL refuses an embargoed download with HTTP 403.
- Its checksum matches the registry when the algorithms agree. Otherwise its size must match the Zenodo record. For example, DataverseNL uses SHA-1 and a registry can use MD5.

A change that preserves file size can pass a size check. The fetcher verifies each download against the registry checksum.

The prefix `10.34894` selects DataverseNL. For other DOIs, the doi.org handle API supplies the landing page. Its scheme, host and port select the server. One client serves each server. Use `--dataverse-url` to select one server for all pins.

An unknown DOI or missing landing page gives `FAIL`. A doi.org outage gives `UNREACHABLE`. Certificate failures follow the retry rule below.

The command prints and flushes one line per pin as soon as the check ends. `PASS` means the mirror serves the dataset, `FAIL` names a fault, and `UNREACHABLE` means a transient error prevented the check. The summary gives the counts and lists datasets without a pin. A manifest left out of discovery gets a `FAIL` line with `MANIFEST FAILED TO LOAD` or `MANIFEST NOT USED`.

`--timeout` sets a single time limit for all pin checks in whole seconds (default 1800, or 30 minutes). The timer starts after the manifests load and includes requests and retry waits. When the limit ends before every pin has a result, the command writes a timeout message to stderr, prints `UNCHECKED` for the interrupted pin and each remaining pin, and exits 124. The output retains manifest errors, warnings and datasets without a pin, but has no line with the counts. Exit 124 takes precedence over 1, 3 and 4: a run that printed a `FAIL` line before the limit also exits 124.

The following failures are transient.

- Either server returns HTTP 408, 429 or 5xx except 501 and 505.
- The connection drops, the request times out or the response ends early.
- DataverseNL returns HTML, including a bot check, instead of an API response.
- Zenodo returns a response that is not JSON.

A certificate failure allows two retries, 30 seconds apart. A successful retry gives a `WARNING`. If all attempts fail, the pin gets `FAIL`. Further requests to that host in the same run get one attempt without a wait. The warning records this. Other failures give `FAIL`. A pin can include the `doi:` prefix.

| Exit status | Meaning | Weekly nightly |
| --- | --- | --- |
| 124 | The overall time limit expired. | Fail |
| 1 | A wrong pin, an excluded manifest, no checks or offline mode. | Fail |
| 4 | No pin is wrong but none could be read. | Fail |
| 3 | Some pins could not be read and the rest passed. | Pass with a warning in the run and step summary |
| 0 | All pins passed. | Pass |

## fwl-io --version

Prints the installed version.
