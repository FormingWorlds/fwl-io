# Use fwl-io data from a non-Python code

Use the [installed command](installation.md) to prepare data for a program in Julia or Fortran. The program itself reads the files. When PROTEUS supplies the paths, skip these steps.

## 1. Find the dataset key

A manifest lists datasets and the models that use them. The command below reads the shared manifest in fwl-io and manifests from installed model packages. It takes no data root option.

```bash
fwl-io list
```

AGNI reads, for example, a SOCRATES spectral file and a stellar spectrum: `atmos_clim.spectral_files.dayspring.48` and `star.spectra.solar`.

## 2. Fetch the dataset

Set [FWL_DATA](../Reference/environment.md) in this shell. Alternatively, pass the same `--data-root` to each fetch and path command.

```bash
fwl-io fetch --key atmos_clim.spectral_files.dayspring.48
fwl-io fetch --key star.spectra.solar
```

The registry gives the expected files and checksums. Both examples have a DataverseNL pin, the identifier of a second copy to try if Zenodo fails. On a cluster, [prepare the files before submission](clusters.md).

To fetch every dataset that lists a model in `required_by`, use `fwl-io fetch <model>`. Neither example above names a model, so fetch both by key.

## 3. Get the path

```bash
fwl-io path atmos_clim.spectral_files.dayspring.48
```

Dots in the key become folder boundaries. The command prints `$FWL_DATA/atmos_clim/spectral_files/dayspring/48/r15721749`. The record number puts each version in its own folder. Check any [separate download script](update_dataset.md#data-that-a-code-also-downloads-with-its-own-script) for a different version.

The command checks the stamp and file presence. It exits with status 1 for an incomplete fetch. To recheck the checksums of these two plain datasets, run `fwl-io cache check --key <key>`. To repair a damaged file, repeat step 2. Extracted archives have [different checks](../Explanations/manifests.md#archive-datasets).

## 4. Pass the paths to the code

Run the following in a shell script. Either failure exits the script. In an interactive shell, omit `|| exit 1` and check each result before you continue.

```bash
SF_DIR="$(fwl-io path atmos_clim.spectral_files.dayspring.48)" || exit 1
STAR_DIR="$(fwl-io path star.spectra.solar)" || exit 1
SF="$SF_DIR/Dayspring.sf"
STAR="$STAR_DIR/sun.txt"
printf '%s\n' "$SF" "$STAR"
```

Copy the printed paths into the AGNI configuration in the same order.

```toml
[files]
    input_sf   = "<value of $SF>"
    input_star = "<value of $STAR>"
```
