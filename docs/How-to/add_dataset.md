# Add a dataset

A manifest lists the datasets a model uses. Several models can share a dataset through the manifest in fwl-io. A registry lists the expected files and checksums for one dataset.

Start with [Installation](installation.md). The [tutorial](../Tutorials/add_dataset_walkthrough.md) shows how to register a dataset and test it locally. A maintainer can also make a second copy, called a mirror, on DataverseNL. A draft is a copy that awaits publication.

## 1. Bring the files into the PROTEUS Framework community on Zenodo

Choose a route to an accepted record in the [PROTEUS Framework](https://zenodo.org/communities/proteus_framework) or [PALEOS](https://zenodo.org/communities/paleos) community. A curator accepts the submission. Record the version DOI, the identifier of this particular deposit. Wait for publication before you use that identifier in steps 2 and 3.

| Route | For whom | Who uploads | What you do on Zenodo |
| --- | --- | --- | --- |
| A. A maintainer uploads on request | You have the files and no Zenodo record, or you prefer not to upload. | A maintainer | Nothing. |
| B. You upload a new record | You have a Zenodo account and the files. | You | Open the page of the community and select **New upload** there, so that the form shows the community. Add the files and the metadata and select **Submit for review**. The upload stays a draft, which nobody else can read, until a maintainer accepts it; Zenodo then publishes it. |
| C. You make a new version | Your record is in a community of the framework and the data changed. | You | On the page of the record, select **New version**, add the files and publish. Only a person with edit access to the record sees that button. Check on the page of the new version that it shows the community; when it does not, submit it as in route D. |
| D. Your record exists | Your record is published on Zenodo and is not in a community of the framework. | Nobody | On the page of the record, open the communities menu (the cog-wheel icon), select **Submit to community**, and select the PROTEUS Framework community. The record stays public; a maintainer accepts it into the community. |

The Zenodo help has the details: [Submit for review](https://help.zenodo.org/docs/share/submit-for-review/) (route B), [Manage versions](https://help.zenodo.org/docs/deposit/manage-versions/) (route C) and [Submit to community](https://help.zenodo.org/docs/share/submit-to-community/) (route D). When Zenodo does not let you submit to the community, open a dataset request with the route "A maintainer uploads my data" and say so in its notes.

A new version of a record can only be made by a person with edit access to it. A record that a maintainer uploaded for you (route A) is shared with you with that access, so you or a maintainer can make its next version. For a record of your own, you make the version (route C), or you give a maintainer edit access with the **Share** button of the record ([User sharing](https://help.zenodo.org/docs/share/user-sharing/)) and open a dataset request with route A.

### The dataset request

Every route has one [dataset request](https://github.com/FormingWorlds/fwl-io/issues/new?template=dataset_request.yml), an issue form on the fwl-io repository; it needs a GitHub account. For route A it starts the work. For routes B, C and D it tells the maintainers which record waits for them. For all of them it is also the request for the mirror of step 4, and the form has a route for a record that needs a mirror alone. The form says for each field which route needs it. Have this ready:

| Route | Have ready |
| --- | --- |
| Every route | Propose a key. Name the models, the repository that holds the manifest and a contact (GitHub handle or email). In the models field, write `none` for data fetched only by key. |
| A, a maintainer uploads | Give a public download link to a folder with the data and README. For a replacement, include the version DOI of the record it replaces. |
| B, in the form "I upload the record myself and submit it to the community" | the version DOI, in a comment of the issue, when the record is published |
| C, the same route in the form | the version DOI of the new version |
| D, in the form "My record exists on Zenodo; add it to the community", or a mirror alone, "My record is an accepted record; I ask for a mirror" | the version DOI of the record |

For route A, supply these details in the form.

- Give the title, public description and licence.
- List each author with affiliation and ORCID. Give the DOI of the paper to cite.
- Give the name and size of each upload. Include the README in the inventory.

For every route, put a README in the deposit. Describe each file's format, columns, units and source. If fwl-io must extract a tar or zip archive, put the README **inside** it. Upload just that archive. A published deposit without a README needs a new version.

Use relative file names without whitespace, backslashes, NUL or `..` components. Registries allow subdirectories. A Dataverse mirror requires top-level names because it would lose the folder names.

For a subset, enter space-separated names in **Files that the dataset uses**. Wait for a maintainer to confirm the proposed key before you write the manifest.

A dataset request counts as a request for a mirror unless its notes say otherwise. The notes are also the place for what is not part of the record: that you ask a maintainer to do steps 2 to 5 for you, that you are not a developer of the model, or that Zenodo did not let you submit. A maintainer answers in the issue. A request is accepted when the fields of its route are complete and the data fits the community; a request that is refused gets the reason there, and you can correct the request in the same issue.

### Route A in steps, for the requester

1. You put the files and the README into one shared folder, and open the dataset request with the download link. The field Zenodo DOI stays empty for a new dataset; for a new version it takes the DOI of the version that it replaces.
2. A maintainer uploads the files to Zenodo as a record of the community (next section) and writes the version DOI into the issue. The record is then public and accepted.
3. When you have a Zenodo account with a public profile, the maintainer shares the record with you, with edit access. Without a Zenodo account you can still do the steps below.
4. You continue with step 2 below.

### Route A in steps, for the maintainer

You have an issue with a download link. The names in bold are those of the Zenodo pages ([Create new upload](https://help.zenodo.org/docs/deposit/create-new-upload/), [Describe records](https://help.zenodo.org/docs/deposit/describe-records/)).

1. Check the request: the fields of route A are complete, and the key follows the [target layout](../Explanations/manifests.md#the-fwl_data-layout). Confirm the key in a comment, or ask for another one. Download the files of the link (unpack them when the service gives one archive), and compare their names and approximate sizes with the **Files** field of the request. Check that the README is there and describes each file. When something differs, ask in the issue and stop.
2. Sign in to Zenodo with your own account. Open the [page of the community](https://zenodo.org/communities/proteus_framework) and select **New upload**; the header of the form then shows the community.
3. Select **Upload files** and add every file.
4. Copy the following fields from the request into the Zenodo form. Leave the other fields at their defaults.

    - **Resource type** selects Dataset.
    - **Title** takes the title from the request.
    - **Creators** lists each author with family name, given names, ORCID and affiliation. Use the ORCID as the name identifier.
    - **Description** takes the description from the request. Append `Reference: https://doi.org/` followed by the DOI from **Reference to cite** on the last line.
    - **Licenses and rights** takes the requested licence. For CC-BY-4.0, select **Creative Commons Attribution 4.0 International**.

5. Select **Submit for review**. A maintainer accepts the submission, you or another one: on the page of the community open the **Requests** tab and select **Accept and publish** ([Review submissions](https://help.zenodo.org/docs/communities/review-submissions/)). Zenodo then publishes the record. For a new version of a record that you can edit, open the record, select **New version**, select **Import files** or add the files, and select **Publish**.
6. Give edit access, when the record is published: on its page select **Share**, then **Add people**; search the requester (ask in the issue for the Zenodo user name) and every other member of the team `proteus-maintainer` in the **User** field, select **Can edit** under **Access**, and select **Add**. Only a user with a public Zenodo profile can be found; note in the issue who could not be added.
7. Write the version DOI of the record, the DOI that its page shows, into a comment of the issue. Continue with [the mirror](update_dataset.md#a-maintainer-creates-the-mirror) unless the notes say that none is wanted.

### Routes B, C and D in steps

1. Submit the record and open the dataset request. For B, wait for acceptance and publication. Add the version DOI to the request in a comment.
2. For C and D, give the published version DOI in the request. You can prepare the manifest and run sync while community approval is pending.
3. Before you request a mirror or submit the changes, check that the record page shows the community.

!!! warning "Version DOI, not concept DOI"

    A version DOI identifies a specific deposit. A concept DOI follows the latest version. `fwl-io sync` rejects a concept DOI. To change the pin, follow [Update a dataset](update_dataset.md).

## 2. Declare the dataset in a manifest

Clone the repository that holds the manifest (your fork of it when you have no write access), and choose the manifest:

- Data consumed by **several models** goes into the shared manifest in the fwl-io repository (`src/fwl_io/data/shared_manifest.toml`).
- Data consumed by **one model** goes into that model's own manifest, a `manifest.toml` in the source of the model package, in the repository of that model ([Migrate a model](migrate_model.md) shows where it is and how a model without one gets it).

Add a table for the dataset, with the key of the dataset request (the line `manifest_schema` stands once at the top of the file; add it when the manifest has none):

```toml
manifest_schema = 1

[interior.melting_curves.example]
name = "Example melting curves"
zenodo = "10.5281/zenodo.15728072"
required_by = []
```

Replace the example key and DOI with your own, and list the models that use the data in `required_by`. Run `fwl-io list` first: a key that another manifest declares excludes both manifests. The optional root field `manifest_schema` identifies the format of the whole file. An unsupported version prevents loading. Check the [schema table](../Explanations/manifests.md#schema-versions) before you change that field.

The key determines the folder, here `interior/melting_curves/example/r<record-id>`. Follow the [shared layout](../Explanations/manifests.md#the-fwl_data-layout). Its variable names use lowercase ASCII letters, digits and `_`. The parser also accepts uppercase ASCII letters and hyphens, except a leading hyphen. The layout test checks shared paths and relocation entries separately from the parser.

`name` labels the dataset in the listing. `required_by` names the models that fetch it by model name.

- For one archive, set `extract = "tar"` or `extract = "zip"`. See [Archive datasets](../Explanations/manifests.md#archive-datasets).
- For a subset of a deposit, set `files = ["name1", "name2"]`. Omit `extract`. The registry, fetch and check then cover the selected files. Without a selection the registry includes every file, including a separate README.
- For a direct mirror, repeat `--file` for each selected name. The manual workflow also needs the list. Neither reads this selection from the manifest. See [Partial datasets](../Explanations/manifests.md#partial-datasets).

## 3. Generate the registry

```bash
fwl-io sync path/to/manifest.toml
```

This queries the Zenodo record and writes a registry file next to the manifest (`interior.melting_curves.example.registry.txt`, the dotted key) containing every file name and checksum. The command needs network access and no token; run it in the root of your clone. Commit the manifest change and the registry file together; the checksums are then reviewed like any other change.

## 4. Mirror to Dataverse (optional but encouraged)

The dataset request of step 1 is also the request for a mirror of the record on DataverseNL: [A mirror for my dataset](update_dataset.md#a-mirror-for-my-dataset) says what the maintainer runs. The mirror is optional: say in the notes of the request when you want none. When the mirror is published, the maintainer writes its DOI into the issue. Add that DOI to the table of your dataset, below its `zenodo` line:

```toml
dataverse = "10.34894/ABCDEF"
```

The workflow checks each download against the Zenodo checksum and compares the uploaded copy with the original. Run `fwl-io check-mirrors` and look for `PASS` beside your key. See the [options and exit codes](../Reference/cli.md#fwl-io-check-mirrors).

You can submit a separate pull request for the mirror once it is available.

## 5. Ship it

Install the package that supplies your manifest. Set the [data root](../Reference/environment.md). Replace the example key with yours and check the files locally.

```bash
fwl-io fetch --key interior.melting_curves.example
fwl-io cache check --key interior.melting_curves.example
```

- For shared data, commit the manifest and registry in fwl-io. Add any new path pattern to the [layout](../Explanations/manifests.md#the-fwl_data-layout). Run `pytest -m "not slow"` there. Open a pull request for a code owner to review.
- For one model, include the manifest and registries in its package data. Open a pull request in that model's repository. Use a fork if you lack write access.
- Coordinate the reader changes with each model developer. See [Python models](migrate_model.md) and [other codes](non_python_codes.md).
