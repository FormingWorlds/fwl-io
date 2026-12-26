# CLI reference

Run `fwl-io --help` to list the commands. A manifest declares datasets and the models that use them. A registry lists the expected files and checksums for one dataset.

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

Prints the version directory of a dataset, for example `$FWL_DATA/atmos_clim/spectral_files/dayspring/48/r15721749`, when a completed fetch left it in place: a current stamp and every registry file present (every recorded member for an archive dataset). This checks presence. Use `fwl-io cache check --key <dotted.key>` to verify plain files. Otherwise it names the directory and the fetch command on stderr and exits 1. A key that no installed manifest declares, or a data root that does not exist, exits 1 too. Nothing is downloaded or written.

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

If the command cannot complete the comparison, it lists any checksum differences it found under `unresolvable`.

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

A fetch writes a stamp called `.fwl-io.json` in the version directory. It records the record ID and dataset subdirectory. The inventory in the stamp lists the files that belong to the version. For a plain dataset it lists the downloaded files. For an archive it lists the extracted members.

Under each superseded or orphaned directory, the plan lists unknown paths relative to that directory. These include files absent from the inventory and symbolic links, even links with a listed name. Without an inventory, every file except the stamp counts as unknown. The check compares names only. It cannot detect your edits to a listed file or a stamp that already lists your own files. Empty subdirectories disappear with the version and do not appear in the list.

If any selected directory contains unknown files, `--delete` refuses the whole plan unless you pass `--include-unknown-files`. Move files you need to keep outside the version directory. Read the new plan before you confirm. Neither `--yes` nor `--include-orphans` gives permission to delete unknown files.

### When deletion stops

Deletion needs directory handles that exclude symbolic links, directory-relative renames, safe recursive removal and `flock`. On platforms without these facilities, such as Windows, you can still inspect the plan. A lock directory that the platform cannot check causes the dry run to fail.

The following conditions prevent deletion across the tree.

- A manifest fails to load or conflicts with another manifest, or a dataset's version directory cannot be determined. The list of versions in use is incomplete.
- Part of the data root or a referenced version cannot be read. Prune checks inside referenced versions only for deletion, so the dry run can succeed first.
- A fetch holds a lock anywhere on the tree, or a lock cannot be checked. The lock directory must be a plain directory and the entries must be regular files.
- The plan includes a path outside the data root.

### Fetch locks on shared trees

Prune tries a shared, non-blocking lock on each lock file in read-only mode. It repeats the checks before each removal. The cost grows with both the number of lock files and the number of directories to remove.

A warning about write or search access means that a fetch by this user can proceed without a lock. This can happen when a lock file is read-only, the lock directory lacks write or search permission, or the data root is read-only and has no lock directory yet. The warning alone does not stop deletion.

A fetch can also proceed without a lock after a timeout or when locking is unavailable. On a filesystem without `flock`, remove stale files in `.fwl-io-locks` by hand only after all fetches stop. Use filelock 3.29.5 or later in every environment. With older versions, a process can hold a lock on a file whose name has disappeared.

Locks can be local to a host, for example on NFS with `nolock` or `local_lock=flock`, or Lustre with `localflock`. On Linux NFS the check can release the same process's fetch lock. Never run prune and fetch in the same process.

A fetch locks one file at a time, or an archive for the download and extraction. A local read needs no lock. Prune cannot detect a fetch between files or one that starts after the last check.

### Between confirmation and removal

Prune checks the installed manifests again. It removes only directories selected in both the confirmed plan and the new classification. A directory that disappeared is reported as gone. If a selected directory no longer qualifies or the list of unknown paths changes, prune keeps it and can still remove other approved directories.

Each directory must remain inside the root on the same filesystem. It must be a plain directory, separate from referenced versions and free of links into it from those versions, even through a chain of links. Prune rejects mount points but cannot detect a bind mount of the same filesystem inside a version.

Prune checks the stamp and files again, checks the locks and compares the directory and its parent by device and inode. It moves the directory into `.fwl-io-staging` under the data root. There it checks the directory identity and the unknown paths again before removal. If the checks fail, it tries to put the directory back. These checks cannot prevent a concurrent writer from changing the files after the last check.

If removal fails part way or prune cannot return the directory, the report gives its path in staging. Later plans report directories left there. Fetch leaves `prune-*` entries alone. Check each directory for files you need before you remove it by hand.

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

Lists the datasets of the installed manifests whose Dataverse mirror needs work: one without a `dataverse` pin (UNPINNED, with its Zenodo DOI), and one whose Zenodo record has a newer version than the one pinned (STALE: the manifest needs a new pin, and that version a mirror). A dataset can be both. A dataset without a pin whose record is not an accepted record of a Zenodo community of the framework ([the rule](../How-to/add_dataset.md#1-bring-the-files-into-the-proteus-framework-community-on-zenodo)) is also listed as OUTSIDE: no mirror is created for it. The command reads only Zenodo: `<record>/versions/latest` once per record, and the record itself for a dataset without a pin; a record that cannot be read is listed as UNREADABLE. A manifest left out of discovery is a FAIL line, reported as `MANIFEST FAILED TO LOAD` or `MANIFEST NOT USED` as `fwl-io check-mirrors` reports it. Exit is 1 when a manifest is left out or offline mode is active, 5 when a dataset needs work, 3 when the only problem is a record that could not be read, and 0 otherwise.

## fwl-io latest

```bash
fwl-io latest [--prefix PREFIX]
```

Checks that the Zenodo record each dataset pins is the newest version of that record, for every dataset of the installed manifests whose key starts with `PREFIX` (all datasets without it). It reads `<record>/versions/latest` once per pinned record (Zenodo answers it with a redirect to the newest version), with no retry, and nothing else. A dataset with a newer version is a STALE line (the manifest needs a new pin). A record that Zenodo does not serve (HTTP 4xx other than 401, 403, 408 and 429, or a reply without a record id) is a GONE line; any other read failure (a connection fault, a timeout, a cut body, a reply that is not JSON, HTTP 401, 403, 408, 429 or 5xx) is an UNREADABLE line. A key that more than one dataset declares is named `<key> (Zenodo <record>)` on each line, once per declaration. A last line counts the datasets whose pin is the newest version, those with a newer version and those not checked, gone ones included. A prefix that no dataset key starts with exits 1, so a mistyped prefix never passes. Exit is 1 when a manifest is left out of discovery or offline mode is active, 5 when a newer version exists, 4 when a record is gone or no record could be read, 3 when the only problem is a record that could not be read for now, and 0 otherwise. The workflow `latest-paleos.yaml` runs `fwl-io latest --prefix interior.eos.paleos` each day and fails on every exit status other than 0 and 3; on exit 3 it leaves a warning, and the unread datasets were not checked. A Zenodo outage that lasts a day and covers every PALEOS record therefore gives one failed run that day.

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

Writes the pin of a published mirror into the shared manifest. The dataset must be published and name one Zenodo record in the source note; a description that names none, or several, is refused. Every installed dataset of that record is checked against the mirror as `fwl-io check-mirrors` checks a pin; one that the mirror serves gets `dataverse = "<doi>"` written after the `zenodo` line of its table (an edit that would change anything but that pin is refused) when the manifest file declares it (`PINNED`, with the pin it replaces when the dataset had another one), and otherwise a line with the pin to add in the package that declares it. A dataset the mirror does not serve is a `FAIL` line and exit 1; so is a dataset that could not be checked because a server did not answer, and an installed manifest left out of discovery, since its datasets were not seen. Pins are written only when the exit is 0: after a `FAIL`, or when one pin cannot be written, the file stays as it was and each pin that waits is a `NOT PINNED` line. When a pin was written, a later one failed and the file could not be put back, a `FAIL` line says so and each pin is a `CHECK` line, since it can be in the file. It needs no token, makes no Dataverse changes and does not commit: the edit is yours to commit. `--manifest FILE` edits another manifest file in place of the shared one.

## fwl-io check-mirrors

```bash
fwl-io check-mirrors [--dataverse-url URL] [--timeout SECONDS]
```

Checks every dataset with a `dataverse` pin in the installed manifests. The pinned DOI must name a released Dataverse dataset whose description carries the note every mirror has, "Mirror of Zenodo deposit <doi>" with the dataset's Zenodo DOI, and which holds every file of the registry once, unrestricted and with no embargo that ends after today (`dataFile.embargo.dateAvailable`; DataverseNL refuses such a download with HTTP 403; an embargo date that cannot be read counts as one that blocks): with the registry checksum where the server uses the same algorithm, otherwise with the file size of the Zenodo record (DataverseNL stores SHA-1, the registries MD5). A same-size change of content passes this check; the fetch still verifies each downloaded file against the registry. The command reads only published data and needs no token, and it reads each Zenodo record once, also when that read fails. Each pin is read from the Dataverse server of its DOI: the prefix 10.34894 is DataverseNL, and any other DOI is looked up through the doi.org handle API, whose landing page names the server (scheme, host and port); one client serves each server. A DOI that doi.org does not know, or an answer with no landing page, is a FAIL; a doi.org outage leaves the pin UNREACHABLE, and a certificate failure there is retried like the other reads. `--dataverse-url` reads every pin from the one server it names.

The command prints and flushes one line per pin as soon as the check ends. `PASS` means the mirror serves the dataset, `FAIL` names a fault, and `UNREACHABLE` means a transient error prevented the check. The summary gives the counts and lists datasets without a pin. A manifest left out of discovery gets a `FAIL` line with `MANIFEST FAILED TO LOAD` or `MANIFEST NOT USED`.

`--timeout` sets a single time limit for all pin checks in whole seconds (default 1800, or 30 minutes). The timer starts after the manifests load and includes requests and retry waits. When the limit ends before every pin has a result, the command writes a timeout message to stderr, prints `UNCHECKED` for the interrupted pin and each remaining pin, and exits 124. The output retains manifest errors, warnings and datasets without a pin, but has no line with the counts. Exit 124 takes precedence over 1, 3 and 4: a run that printed a `FAIL` line before the limit also exits 124.

A transient reason is, from either server, an HTTP 408, 429 or 5xx other than 501 and 505, a lost connection, a timeout, or a cut body; from DataverseNL also the bot-check page or another HTML page in place of the API answer, and from Zenodo a non-JSON body. A certificate failure on either read is tried again up to twice, 30 s apart: a pin served after such a retry is listed with a WARNING line, and one that fails on every attempt is a FAIL. Once a host has failed every attempt, later reads of it in the same run are tried once, without the waits, and their WARNING line says so. A pin may be written with or without a `doi:` prefix. Any other failure makes the pin a FAIL. Unless the command times out, exit is 1 when a pin is wrong, a manifest is left out, no pin was checked or offline mode is active, 4 when no pin is wrong and none could be read, 3 when no pin is wrong, some could not be read and the rest are served, and 0 when every pin is served. The weekly nightly runs `fwl-io check-mirrors` as its own step: a wrong pin (exit 1), a run in which no pin could be read (exit 4) and a run that timed out (exit 124) fail the job, and pins that could not be read while the rest are served (exit 3) leave a warning on the run and in the step summary while the job passes.

## fwl-io --version

Prints the installed version.
