# Data governance

This page states who may change the data the ecosystem depends on, and how such a change is reviewed and tested. The mechanism behind this policy is described in [Design decisions](design.md) and [Manifests and registries](manifests.md); this page states the policy that the mechanism enforces.

## What a data change is

A dataset is pinned by two committed files: the Zenodo version DOI in a manifest, and the registry file beside it that lists the dataset's files and their checksums. A data change is a change to those: nothing else changes which dataset version is pinned, because a fetch reads the committed registry, not the live Zenodo record.

A shared record needs acceptance into the `proteus_framework` or `paleos` community on Zenodo. [Add a dataset](../How-to/add_dataset.md#1-bring-the-files-into-the-proteus-framework-community-on-zenodo) states the rule and the routes into the community.

fwl-io provides the manifest for shared datasets. A model's own datasets are declared in that model's manifest, installed with the model through the `fwl_io.manifests` entry point. Ownership follows the manifest: a shared dataset is changed in fwl-io, a model dataset in the model that owns it.

## Who may change data, and how

A data change is a code change and takes the same path. There is no separate data-admin role: anyone who can open a pull request on the owning repository can propose one, and it is reviewed and merged under that repository's normal permissions. On fwl-io, each pull request gets a review request to the team `proteus-maintainer` and needs the approval of a code owner.

To change a dataset (the how-to [Update a dataset or its mirror](../How-to/update_dataset.md) gives the commands, their output and the content of the pull request):

1. Edit the `zenodo` version DOI in the owning manifest, and remove the `dataverse` line of that dataset: the mirror it names is a copy of the previous version.
2. Run `fwl-io sync <manifest>` to regenerate the committed registry from the Zenodo record.
3. Commit the manifest and the registry together, and open a pull request.

The registry diff shows the new file list and checksums, so a reviewer sees exactly which files and hashes change. `fwl-io sync` rejects a concept DOI, so a manifest can pin only a fixed version, and the data cannot change under pinned code without a visible manifest edit.

A mirror copies one Zenodo version. Each new version needs its own mirror and DOI. A maintainer starts the [mirror workflow](../How-to/mirror_dataset.md#running-the-mirror) with credentials from the Dataverse deployment environment. Review the draft and [check its source](../How-to/mirror_dataset.md#publishing-a-reviewed-draft) before publication. Add the DOI to the manifest only for that version.

## How data is tested

- The weekly slow tests compare the shared registries with Zenodo and check community acceptance. Pull requests that change the shared manifest also run the community check.
- The weekly mirror check fails for a wrong pin or if no pin can be checked. It warns if some pins cannot be read and the others pass.
- A separate [weekly report](../How-to/mirror_dataset.md#the-weekly-report-the-draft-and-the-pin) lists missing mirrors and newer records. It changes no pin.
- The daily [PALEOS check](../Reference/cli.md#fwl-io-latest) fails on a newer version, an unavailable pinned record or a complete failure to read records.

For an archive, the registry holds the packed file's name and checksum. The stamp lists extracted members. Comparing the registry with Zenodo cannot reveal damage to a local extracted file.

Each model repository is responsible for checks on its own manifest.
