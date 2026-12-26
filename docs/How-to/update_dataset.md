# Update a dataset or its mirror

This page is for the person who owns a dataset: you uploaded the files to Zenodo, and a model reads them through fwl-io.

A dataset is pinned to one version of a Zenodo record and to a committed list of its files and checksums. Nothing follows Zenodo by itself: a new version on Zenodo changes neither the pin nor the DataverseNL mirror, and a fetch keeps downloading the pinned version. A new version reaches users only through a pull request that changes the pin and the registry. [Data governance](../Explanations/governance.md) gives the reason for this rule.

## Terms

| Term | Meaning |
| --- | --- |
| Manifest | A TOML file in a Python package that declares datasets, one table per dataset. |
| Dataset key | The name of that table, for example `demo.melting_curves`. It is also the place of the files below `FWL_DATA`, with a directory for each part: `demo/melting_curves`. |
| Registry | The file `<dataset key>.registry.txt` beside the manifest, with the name and the checksum of each file. `fwl-io sync` writes it. |
| Pin | A DOI written in the manifest. The `zenodo` line pins one version of a Zenodo record; the `dataverse` line pins one mirror. |
| Entry point | The line in the `pyproject.toml` of a package, in the group `fwl_io.manifests`, through which fwl-io finds the manifest of that package once the package is installed. |
| DataverseNL | The data repository at dataverse.nl that holds the mirrors, the second download source. |
| Collection | The place on DataverseNL that holds the mirror datasets. For the Proteus Framework its name is `Proteus_Fr`. |
| Draft | A dataset on DataverseNL that is not published: only people with access to the collection see it. |
| Shared manifest | The dataset declarations in `src/fwl_io/data/shared_manifest.toml` in fwl-io. |
| Accepted record | A Zenodo record that belongs to `proteus_framework` or `paleos`. |
| Dataset request | The [issue form](https://github.com/FormingWorlds/fwl-io/issues/new?template=dataset_request.yml) for uploads, updates and mirrors. |

## Who does what

| Who | Does | Needs |
| --- | --- | --- |
| User | Runs `fwl-io fetch` and gets the versions that the installed packages pin. Gets a new version by upgrading the package whose manifest declares the dataset. | Nothing |
| Dataset owner | Brings the record, or its new version, into a Zenodo community of the framework ([the rule and the routes](add_dataset.md#1-bring-the-files-into-the-proteus-framework-community-on-zenodo)), alone or through a dataset request. Changes the pin and the registry in a pull request on the repository that holds the manifest. | A GitHub account; a Zenodo account for an own upload; edit access to the record for a new version |
| Maintainer of the repository that holds the manifest | Reviews and merges the pull request, and makes the release that carries it. | Write access to that repository |
| Framework maintainer | Handles requests, uploads on behalf of owners, accepts submissions and runs the mirror workflows. For shared data this team also reviews the manifest and releases fwl-io. | Community curator access for acceptance, repository access for the workflows and releases. |
| The **Nightly** workflow, once a week | Compares the committed registries of the shared manifest with Zenodo, checks that each of its records is in a Zenodo community of the framework, and checks every `dataverse` pin of the shared manifest. Reports a difference; changes nothing. | Nothing |
| The weekly report | Lists the datasets without a mirror and the records with a newer version. Changes nothing. | Nothing |
| The daily PALEOS check (`latest-paleos.yaml`) | Runs `fwl-io latest --prefix interior.eos.paleos`: fails when a PALEOS record has a newer version on Zenodo than its pin, when Zenodo no longer serves a pinned record, or when no PALEOS record could be read; warns when one could not be read for now. Changes nothing. | Nothing |

The shared manifest is `src/fwl_io/data/shared_manifest.toml` in the fwl-io repository; its package is fwl-io. A dataset that one model reads is declared in that model's own manifest, and its pull request goes to that model's repository, where the maintainers of the model review it.

## A record has a new version

The example is the real Zenodo record "atmos_clim/thermo". Its version `10.5281/zenodo.21390786` holds 6 files. Its next version, `10.5281/zenodo.23278603`, holds a changed `gases.zip`, a new `plt.zip` and the same 5 other files. The dataset `doi:10.34894/EHV2DU` on DataverseNL is a mirror of the first of the two. The manifest entry is hypothetical: no fwl-io manifest declares this record (see [Data that a code also downloads with its own script](#data-that-a-code-also-downloads-with-its-own-script)). Assume that a manifest holds this table:

```toml
[atmos_clim.thermo]
zenodo = "10.5281/zenodo.21390786"
dataverse = "10.34894/EHV2DU"
```

After the steps it holds:

```toml
[atmos_clim.thermo]
zenodo = "10.5281/zenodo.23278603"
```

1. Publish the new version of the record on Zenodo, and make sure that it is an accepted record of a community of the framework: [Add a dataset](add_dataset.md#1-bring-the-files-into-the-proteus-framework-community-on-zenodo) has the rule, the routes, and who can make a new version of a record. Open the page of that version. Its address ends in the record id, `https://zenodo.org/records/<record-id>`, and the page shows the same number in its DOI, `10.5281/zenodo.<record-id>`: that is the **version DOI**. The concept DOI of the record has another number, and its address leads to the page of the newest version; a manifest cannot pin it.
2. Run `fwl-io list` and find your key under its provider. For `fwl-io-shared`, clone [fwl-io](https://github.com/FormingWorlds/fwl-io). For a model provider, clone that package's repository. Install the package in editable mode from the root of the clone.

    ```bash
    pip install -e .
    ```

    Print the manifest file of every installed package:

    ```bash
    python -c "
    from importlib.metadata import entry_points
    for e in entry_points(group='fwl_io.manifests'):
        try:
            print(e.name, e.load()())
        except Exception as exc:
            print(e.name, 'FAILED:', exc)
    "
    ```

    Each line gives the provider and its manifest path, or `FAILED:` and a reason. Check that the selected path is inside the clone.

3. Open that manifest and replace the DOI in the `zenodo` line of your dataset with the new version DOI. When the table has a `files` line, it lists the files of the record that the dataset uses: add the name of a new file that the model needs, and remove the name of a file that the new version does not hold.
4. Remove the `dataverse` line of that dataset ([What happens to the mirror](#what-happens-to-the-mirror) gives the reason). When a mirror of the new version is published, put its DOI there in place of the old one.
5. Regenerate the registry. Run the command in the root of the clone, with the path of the manifest from step 2:

    ```bash
    fwl-io sync path/to/manifest.toml
    ```

    The command prints one line per registry file, `wrote path/to/<dataset key>.registry.txt`. It reads the Zenodo record of every dataset in the manifest, so for the shared manifest it takes some minutes.

    On failure the command exits 1. A failure in one dataset can still leave other registries written. A rewrite with identical bytes produces no Git change.

    - For a network timeout, retry later.
    - For a concept DOI, replace it with a version DOI.
    - For a missing file, check the selection against the new record.
    - For an invalid manifest, correct the reported field before you try again.

6. Read `git diff`. Check the file names and checksums. Investigate changes to unrelated registries before you commit.

7. Fetch the dataset. `FWL_DATA` must name the directory that fwl-io downloads into (`export FWL_DATA=/path/to/data`; [Getting started](../getting_started.md)):

    ```bash
    fwl-io fetch --key <dataset key>
    fwl-io path <dataset key>
    ```

    The fetch prints `<dataset key>: N file(s)`. The path ends in `r<record-id>` with the id of the new version: each version has its own directory, and the directory of the previous version stays on disk until `fwl-io prune --delete` removes it ([CLI reference](../Reference/cli.md#fwl-io-prune)).

    If `retrying` precedes a failure, try again later. If the command reports a missing file or wrong checksum, compare the registry with the record before another fetch.

8. Check the selected dataset, including one without a `required_by` entry.

    ```bash
    fwl-io cache check --key <dataset-key>
    ```

    For a model check, fetch all the data it requires first. Then run `fwl-io check <model>`. An unavailable dataset elsewhere in that selection can fail the check. Read your key's line. Extracted members receive a presence check.

9. Commit the manifest and the registry together, and open a pull request in the repository that owns them. It contains the new version DOI and the new registry of this dataset. It contains a `dataverse` line only if you checked a mirror of the new version. If file names or formats change, coordinate a separate change in each affected model repository.
10. A maintainer reviews and merges the pull request. The package release carries the new pin.

### What happens to the mirror

A mirror dataset on DataverseNL is a copy of one Zenodo version. It stays a correct mirror of that version, and it does not become a mirror of the next one. The new version needs a new mirror dataset and a new `dataverse` pin ([next section](#a-mirror-for-my-dataset)). With the old `dataverse` line removed (step 4) and until the new pin is merged, the dataset has no fallback: a fetch downloads from Zenodo, and fails when Zenodo does not answer.

Do not keep the old `dataverse` pin beside the new `zenodo` DOI. `fwl-io check-mirrors` reports such a pin as wrong and exits 1, which fails the weekly job when the dataset is in the shared manifest:

```text
FAIL <dataset key>: doi:10.34894/EHV2DU does not name Zenodo 10.5281/zenodo.23278603 as its source
```

??? note "What a fetch does with an old mirror pin"

    A fetch with such a pin still downloads from Zenodo first. When Zenodo does not answer, it asks the old mirror, and a file is placed only when its checksum is the one in the registry of the new version. With the pins of the example and Zenodo not reachable, the fetch takes the files in the order of their names:

    - A file that is the same in both versions (`DirEOS2019.tar.gz`) is downloaded from the old mirror and placed.
    - The file that changed (`gases.zip`) is downloaded from the old mirror in each of the 4 attempts that a fetch makes (it waits 10, 30 and 60 s between them), and rejected and deleted each time, because its MD5 is not the one in the registry. The fetch stops there with `could not obtain 'gases.zip' from any mirror` and exits 1.
    - The file that is new (`plt.zip`) comes later in the order, so that run does not ask for it. The old mirror does not hold it: a fetch that reaches it ends the same way.

## A mirror for my dataset

A mirror is a second download source, used when Zenodo does not answer. The mirror workflow needs only the version DOI of an accepted record ([the rule](add_dataset.md#1-bring-the-files-into-the-proteus-framework-community-on-zenodo)), so you can ask for a mirror as soon as a maintainer has accepted the version. The usual order is two pull requests: the first with the `zenodo` pin and no `dataverse` line, the second with the `dataverse` pin when the mirror is published. One pull request with both pins is as good when the mirror is published before the review.

### The dataset owner asks

Use the existing request or open a [dataset request](https://github.com/FormingWorlds/fwl-io/issues/new?template=dataset_request.yml) for a mirror. Give the version DOI, dataset key, manifest repository and a contact. Name the models, or enter `none` for data fetched only by key. For a subset, give the file names separated by spaces.

### A maintainer creates the mirror

The mirror workflows are on the **Actions** tab of the fwl-io repository, and each run of a job that holds the DataverseNL token waits for the approval of a maintainer ([Approval](mirror_dataset.md#running-the-mirror)); the weekly report and the pin workflow hold no DataverseNL token and need none. [Mirror a deposit to Dataverse](mirror_dataset.md) has the details of each input and says what to do when a run fails.

1. Run the workflow **Mirror a Zenodo deposit to Dataverse**. The table gives the name of each input, the description that the workflow file gives it, and the value:

    | Input | Description in the workflow | Value |
    | --- | --- | --- |
    | **zenodo_doi** | Zenodo version DOI to mirror (10.5281/zenodo.&lt;record-id&gt;) | the version DOI |
    | **collection** | Dataverse collection alias | `Proteus_Fr` (the default of the form) |
    | **files** | Only these files of the deposit, separated by spaces (empty: the whole deposit) | empty for the whole record; the names from the manifest when the dataset sets `files` (a name must not contain a space) |
    | **licence** | Dataverse license name for a new draft in place of the Zenodo one, only where the author licenses it so; never published (empty: from Zenodo) | empty ([What the mirror does](mirror_dataset.md#what-the-mirror-does) gives the one case for a value) |
    | **into** | Persistent id of an existing draft of this record to complete, never published (empty: create one) | empty |
    | **dry_run** | Download and map metadata only; make no Dataverse changes | unchecked |
    | **publish** | Publish the created dataset (unchecked: leave it a draft to review) | unchecked |

    The run waits for maintainer approval. The `dataverse` environment supplies the token and contact email from its secrets.

    The workflow checks the downloads against Zenodo and verifies the uploaded files. Record the draft DOI from its log.

2. Open the draft on DataverseNL (`https://dataverse.nl/dataset.xhtml?persistentId=doi:10.34894/<id>`, signed in with access to the collection). Compare the title, the authors, the description, the license and the names of the files with the Zenodo record. The maintainer decides: when all of them agree, publish; when one differs, do not publish, and say in the issue what differs. A published dataset is public and has a permanent DOI.
3. Run the workflow **Publish an existing Dataverse draft** with **persistent_id** `doi:10.34894/<id>` and **version_type** `major` (the default of the form). The run checks the source record of the draft first ([The check before a publish](mirror_dataset.md#publishing-a-reviewed-draft)).
4. Write the DOI of the mirror, `10.34894/<id>`, into the issue.

### The dataset owner pins the mirror

For a dataset of the shared manifest, a maintainer can do steps 1 and 2 with the workflow **Pin a published Dataverse mirror**: it checks the pin and pushes a branch with the manifest edit, and a person opens the pull request of step 3 from that branch ([The pin](mirror_dataset.md#the-weekly-report-the-draft-and-the-pin)). By hand:

1. Add the pin to the manifest entry, below its `zenodo` line:

    ```toml
    dataverse = "10.34894/<id>"
    ```

2. Check the pin, with the package that holds the manifest installed in editable mode:

    ```bash
    fwl-io check-mirrors
    ```

    Read the result for your key. `PASS` means the mirror passed the checks. `FAIL` gives the reason to correct the pin or mirror. For `UNREACHABLE`, try again later. Other installed datasets can affect the exit code. See [all verdicts](../Reference/cli.md#fwl-io-check-mirrors).

3. Open a pull request with the manifest change on the repository that holds the manifest. The registry does not change. On fwl-io, a pull request gets a review request to the team `proteus-maintainer` and needs the approval of a code owner.

## Data that a code also downloads with its own script

A code can hold Zenodo record ids outside any manifest. AGNI's `src/get_data.sh` downloads its data with record ids written in the script; `gases.zip` of the example comes from record 21390786 there, and no fwl-io manifest declares that record. A new version of such a record needs the id changed in that script too, in a pull request on that code. fwl-io does not read these ids: `fwl-io check`, `fwl-io check-mirrors` and the weekly job do not see them.

[Use fwl-io data from a non-Python code](non_python_codes.md) shows how such a code reads a dataset through the `fwl-io` command.

## Scheduled and pull request checks

- On Monday, **Nightly** compares the shared registries with Zenodo. Check unexpected changes against the record before you submit a new registry.
- The live tests also check community membership. Pull requests that change the shared manifest, `sync.py`, `test_live.py` or `community.yaml` run the community test too. Distinguish an unreadable record from one outside both communities. For the latter, [submit the record](add_dataset.md) or replace the pin.
- **Nightly** also checks the Dataverse pins. Replace or remove a failed pin. If some pins pass and others are unreachable, the workflow reports a warning.
- The [weekly report](mirror_dataset.md#the-weekly-report-the-draft-and-the-pin) lists missing mirrors and newer records for the shared manifest. Check a model's own manifest in that model's repository.
- The daily PALEOS job runs [latest](../Reference/cli.md#fwl-io-latest) for `interior.eos.paleos`. It can flag a newer version without changing the pin.
