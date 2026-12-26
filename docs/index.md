# fwl-io

fwl-io downloads reference data for [PROTEUS](https://proteus-framework.org/) models. The data root, `FWL_DATA`, is the folder that holds the files. Each version of a dataset has its own folder, so models that need different versions can share a data root.

A manifest names the Zenodo record for each dataset. The registry lists file names and checksums. fwl-io checks downloads from Zenodo and Dataverse against the same registry. A group can also supply a read-only cache for machines without internet access.

Package releases use calendar versions (`YY.MM.DD`). Send feedback through [GitHub issues](https://github.com/FormingWorlds/fwl-io/issues).

## Get started

<div class="grid cards" markdown>

-   :material-download: **Install fwl-io**

    Install the package, set the data root, and fetch your first
    dataset.

    [Getting started](getting_started.md){ .md-button .md-button--primary }

-   :material-swap-horizontal: **Migrating a model?**

    The step-by-step guide for maintainers replacing their model's
    download code with fwl-io.

    [Migration guide](How-to/migrate_model.md){ .md-button .md-button--primary }

-   :material-lightbulb-outline: **Reviewing the design?**

    Every design decision with its rationale, one section each, ready
    for your feedback.

    [Design decisions](Explanations/design.md){ .md-button .md-button--primary }

</div>

## Work with data

- [Add a dataset](How-to/add_dataset.md)
- [Follow the tutorial](Tutorials/add_dataset_walkthrough.md)
- [Update a dataset or its mirror](How-to/update_dataset.md)
- [Run on clusters](How-to/clusters.md)
