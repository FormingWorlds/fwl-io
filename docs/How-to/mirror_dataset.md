# Mirror a deposit to Dataverse

Zenodo is the primary source of every dataset. DataverseNL is a download mirror: the second link in the fetch fallback chain, so a dataset stays reachable when Zenodo is unavailable. This guide covers mirroring one pinned Zenodo deposit into the Proteus Framework collection. It is written for the maintainer who runs the workflows; a dataset owner who needs a mirror starts at [A mirror for my dataset](update_dataset.md#a-mirror-for-my-dataset).

## When to mirror

Mirror a version of a Zenodo record that a manifest pins, or will pin, when you want a second download source for it. The record must be an accepted record of a community of the framework ([the rule](add_dataset.md#1-bring-the-files-into-the-proteus-framework-community-on-zenodo)); the mirror needs only its version DOI. A dataset that lists only a `zenodo` DOI works, but is single-sourced; adding a `dataverse` DOI makes the fetch chain fall back to the mirror. A mirror is a copy of one Zenodo version: a new version of the record needs a new mirror dataset and a new pin (see [What happens to the mirror](update_dataset.md#what-happens-to-the-mirror)).

## Running the mirror

Mirroring runs from the **Mirror a Zenodo deposit to Dataverse** GitHub Actions workflow, not from a laptop. The Dataverse API token is a secret of the `dataverse` environment that lives only in CI, so no one needs personal upload rights to the collection.

**Approval.** Each workflow that holds the token runs in the `dataverse` environment, and a run waits until a maintainer (a member of the team `proteus-maintainer`) approves it: open the run in the **Actions** tab, select **Review deployments**, tick `dataverse`, and select **Approve and deploy**. A maintainer can approve a run that they started.

A record that is not an accepted record of a community of the framework ([the rule](add_dataset.md#1-bring-the-files-into-the-proteus-framework-community-on-zenodo)) stops the run before a Dataverse write, also in a dry run, with a message that names the two communities.

1. Open the workflow in the Actions tab and run it, supplying the Zenodo version DOI and the target collection alias. To mirror only some files of the deposit, list their names in **files**, separated by spaces (see [Mirroring part of a deposit](#mirroring-part-of-a-deposit)).
2. Leave **publish** unchecked: the run then creates a private draft, which you inspect and publish with the [**Publish an existing Dataverse draft** workflow](#publishing-a-reviewed-draft). Check **publish** only for a deposit that needs no review: the run then publishes the dataset, and its files become downloadable. The first time you mirror a new kind of deposit, run with **dry run** checked to confirm the download and metadata mapping without touching Dataverse.
3. After publication, give the Dataverse DOI to the owner in the dataset request.
4. The owner adds the DOI below the Zenodo pin in the manifest, runs `fwl-io check-mirrors` and checks for `PASS` beside the key. Submit the pin in a pull request. See [Pin the mirror](update_dataset.md#the-dataset-owner-pins-the-mirror).

## When a run fails

### Creation and cleanup

- Creation runs once. If it fails, look for a draft in the collection before you try again. A new request can create a duplicate.
- The run tries to delete its own new draft if no file arrived. Only a 404 response confirms deletion. If cleanup fails, the log identifies the draft for manual removal.
- A draft stays in place if a file arrived or the run cannot rule that out. Check the logged DOI and the contents. Use **into** to [complete that draft](#large-deposits-and-finishing-a-partial-draft).
- After an interruption or an uncertain publication, inspect the dataset state. There need not be a list of missing files.

### File transfers

For a temporary connection error, bot check, HTTP 429 or gateway error, the client can retry uploads, deletions and checks. It makes up to five attempts. The usual waits are 30, 60, 120 and 240 seconds. A 429 can specify a wait of up to 300 seconds.

Before another upload, the client checks whether the file arrived. For a new draft it stops if a file with the same name differs or has an unknown checksum type. It recognises MD5, SHA-1, SHA-256 and SHA-512. It checks each upload and then checks for files outside the deposit.

### Publication

- A bot check with status below 500 or HTTP 429 allows another publication request. If all attempts fail this way, check the dataset by DOI.
- Other client errors in the 400 range mean rejection.
- After success, a server error or no reply, the client checks the state instead of repeating the request. Only `RELEASED` confirms publication. If the five checks do not confirm it, inspect the state yourself.

## Publishing a reviewed draft

A draft created with **publish** unchecked stays private until it is published. Run the **Publish an existing Dataverse draft** GitHub Actions workflow, supplying the draft's persistent id (the DOI printed by the mirror run, with a `doi:` prefix, for example `doi:10.34894/XXXXXX`). It only publishes; it never creates a dataset, so it cannot mint a duplicate one. After publication, add the DOI to the manifest as in [step 4 of Running the mirror](#running-the-mirror). If the dataset is not RELEASED after its publish request, the run stops with an error saying the publish was not confirmed: check the dataset's state on DataverseNL before running it again.

**The check before a publish.** The mirror writes one line into the description of the draft, the source note:

```text
Mirror of Zenodo deposit 10.5281/zenodo.<record-id>. Zenodo is the primary source.
```

Do not edit or remove that line in a draft. Before it publishes, the run reads the description, takes every DOI that follows the words "Mirror of Zenodo deposit", and reads that record from Zenodo. It publishes only when the description names exactly one DOI in this way, Zenodo serves it as a version record, and the record is an accepted record of a community of the framework ([the rule](add_dataset.md#1-bring-the-files-into-the-proteus-framework-community-on-zenodo)). Each other case stops the run with its own message, and nothing is published. Only a draft is published: a dataset that is published already gives "already published" before this check, and a dataset in another state (deaccessioned, or a reply without a state) is refused with the state that was found. The check reads the description of the draft, not its files.

## What the mirror does

The version DOI selects one record. The mirror checks the first download before it creates a draft. It copies the title, authors and description and adds a source note. It disables tabular ingest to preserve the file contents.

### Zip files

Dataverse unpacks a zip upload. The mirror wraps each `.zip` in an uncompressed outer zip so that the original file survives. Reserve temporary space for an extra copy. A zip under another extension has no wrapper. If Dataverse unpacks it, the draft check fails.

### Licence

The record must specify exactly one licence. The mirror matches its URL or SPDX identifier against the server list. It sets the licence just after creation.

If there is no match, ask the author before you supply a different Dataverse licence name. Use **licence** for a new draft only. The draft description records both values. Leave **publish** and **dry_run** unchecked and **into** empty. The command line requires `--no-publish`. A matching licence on the server rules out this override.

## Large deposits and finishing a partial draft

The run downloads, uploads and checks one file at a time, then removes the local copy. Uploads normally start at least 60 seconds apart. A bot check during an upload or its checks extends the wait to 600 seconds. After two such uploads in succession, the run stops before the next upload.

A failed file check triggers removal of that file from the draft. Check the log for missing, differing or unselected files. For an uncertain publication or an already published dataset, check the state first.

### Complete a draft

Choose the same record, server and file selection. Set **into** to the draft DOI. Only a never-published draft with the same source record qualifies. The command requires `DATAVERSE_TOKEN`, even though the draft already exists. It needs no contact email and permits no dry run. The workflow supplies the token.

- The client keeps files with matching names and sizes if the registry and server use different checksum algorithms. If the algorithms match, the checksums must match too.
- It retrieves other files for comparison and uploads missing or differing files. It removes files outside the Zenodo record and logs deletions.
- Before publication, download each retained file and compare it with the registry. A SHA-1 value from DataverseNL cannot verify an MD5 value from Zenodo.

Completion never deletes or publishes the draft. Use [Publish an existing Dataverse draft](#publishing-a-reviewed-draft) after inspection. Runs for the same DOI or draft wait for one another. A new queued run can replace another queued run.

## Mirroring part of a deposit

Specify the selection explicitly. In the workflow, enter the manifest's file names in **files**, separated by spaces. The direct command accepts repeated `--file` options. Without a selection it takes the whole deposit.

## Local dry run

Test the selection without a token or a contact email. This example selects one file from a record with two melting curves.

```bash
fwl-io mirror 10.5281/zenodo.15728072 --collection Proteus_Fr --file solidus.dat --dry-run
```

The command downloads the selected file and prepares the metadata. It makes no Dataverse changes. A real creation requires `DATAVERSE_TOKEN` and `--contact-email`. Use `--no-publish` to leave a draft. Without it, a direct creation normally publishes immediately. See [mirror options](../Reference/cli.md#fwl-io-mirror).

## The weekly report, the draft and the pin

The workflow **Report datasets without a mirror, and create a draft mirror** has two jobs.

**The weekly report.** Every Monday, and on each manual run, the first job runs `fwl-io mirror-status` ([its lines and exit codes](../Reference/cli.md#fwl-io-mirror-status)). It reads Zenodo only, holds no DataverseNL token and needs no approval. A dataset that needs work, or a record that was not read, leaves a warning on the run while the job passes; a manifest that is left out fails it.

**The draft.** A manual run has two inputs: **collection** (default `Proteus_Fr`) and **dry_run** (checked by default). Every manual run waits for an approval ([Approval](#running-the-mirror)), also a dry run, because the second job holds the DataverseNL token. The job runs `fwl-io mirror-sync` ([which record it takes, and how it checks the draft](../Reference/cli.md#fwl-io-mirror-sync)): with **dry_run** checked it says which draft a run would create, and with it unchecked it creates at most one draft, which it never publishes. Review the draft and publish it with the **Publish an existing Dataverse draft** workflow.

**The pin.** For a shared dataset, give **Pin a published Dataverse mirror** the published DOI as **persistent_id**. It needs no Dataverse token. It checks the mirror and pushes the change to `tl/pin-<DOI suffix>`. Open the pull request yourself.

The workflow installs only fwl-io. A record known only to a model package fails the lookup. Install that package locally and [edit its manifest](update_dataset.md#the-dataset-owner-pins-the-mirror). See [mirror-pin](../Reference/cli.md#fwl-io-mirror-pin) for the local command.
