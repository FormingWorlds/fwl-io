# Manifests and registries

A model result depends on the exact tables that the model reads. Two committed files fix them for each dataset. The manifest names the Zenodo record. The registry lists the files and their checksums. This page gives the format of both files, the order in which a fetch looks for a file, and the folder layout below `FWL_DATA`.

## Manifest schema

A manifest lists datasets in TOML. Each dataset table contains a Zenodo version DOI. The dots in the table name separate folders. For example, these curves go in `interior/melting_curves/monteux_plus_600/r25570486` below the data root.

```toml
manifest_schema = 1

[interior.melting_curves.monteux_plus_600]
name = "Melting curves, Monteux+600"
zenodo = "10.5281/zenodo.25570486"
```

- Use ASCII letters, digits, `_` and `-` for each segment. A segment cannot start with a hyphen. The shared layout below has narrower naming conventions.
- `name` is an optional non-blank label. The default label is the dotted key.
- `dataverse` is the optional DOI of a mirror of the same version.
- `required_by` lists the models that request the dataset by default. You can also fetch a dataset by key.
- Choose `extract` or `files` only if you need one of the two options below. They cannot appear together.

A group contains other tables. A dataset cannot contain tables. Arrays of tables are invalid. Do not set `subdir` in a manifest. The key already specifies the path. A table named `subdir` can still serve as a folder.

### Schema versions

| Schema | From release | What it means |
|---|---|---|
| 1 | 26.7.22 | The dotted table key gives the location of a dataset. `subdir` is not a field. |

The optional root field `manifest_schema` identifies the format of the manifest. Put it before the first table. The reader accepts the integer `1`. A Boolean, a number below 1 or a different schema fails validation. A newer schema needs a reader that supports it.

An unknown field in a dataset or a misplaced field such as `required_by` in a group raises `ManifestSchemaError`. A table with a misspelt `zenodo` key can instead produce a missing pin error. The reader ignores unrelated scalar settings at the root.

## Archive datasets

For a single tar or zip file set `extract = "tar"` or `extract = "zip"`. An archive member is a file or directory inside that archive. The registry records the name and checksum of the archive. The fetcher checks the download, extracts it in a temporary folder and discards the packed file. Paths outside the folder, links and special files are invalid.

The completion stamp, `.fwl-io.json`, lists the extracted files. On reuse, the fetcher checks the stamp and looks for those files. This presence check cannot detect altered bytes in an existing member.

## Partial datasets

Use `files` to select a non-empty list of unique names from a larger deposit. The names must exist on Zenodo. The generated registry must match the selection. Manifest operations use that selection. A direct `fwl-io mirror` takes a DOI, so repeat `--file` for each selected name. Without that option the direct command takes the whole deposit.

## Registries

Run `fwl-io sync` with the manifest path to generate `<dotted-key>.registry.txt` beside the manifest. Commit both files. Never edit a registry by hand. Each registry line contains a relative file name and its checksum separated by whitespace. Names can include dots, mixed case and forward slashes for nested files. They cannot contain whitespace, backslashes or a parent path component (`..`). Absolute paths are invalid.

## Discovery

Each provider registers a function in `fwl_io.manifests`. It takes no arguments and returns a manifest path. Use `fwl-io list` to see the loaded datasets and missing registries. If a provider fails to load or conflicts with another, the command reports the error on standard error and exits with status 1.

- A load error excludes the whole provider. `discover_manifests` logs a warning and returns the usable providers. Model checks and fetches report the load error for every model.
- Each entry point needs a unique name, even if its datasets have distinct locations. Each dataset location also needs a single owner. Keys that differ only in case conflict.
- A conflict excludes all providers involved. Model checks and fetches report it for the models that depend on those providers. Install a combination of packages that declares each name and location once.

## Fetch resolution order

For a plain file, the fetcher tries the following steps in order.

1. Reuse a local file whose checksum matches.
2. Check a copy in `FWL_DATA_CACHE` and copy it into the data root if it matches.
3. In offline mode, raise a missing data error.
4. Otherwise, try Zenodo and then the configured mirror. Check the download before placing it in the tree.

For extracted trees, see [Archive datasets](#archive-datasets).

## Provenance

`Fetcher.provenance()` returns one record per registry entry with the file path, checksum, and the actual origin of files resolved in the current session (`local`, `cache:<path>`, or the mirror that served the download). Files not yet fetched are marked `declared:` since their true origin is unknown. These records are designed to feed per-run provenance manifests in PROTEUS.

## The FWL_DATA layout

Each physical domain has a folder. Both interior modules use `interior/` for the shared tables. Fetching uses a version folder and ignores a flat copy outside that folder. The relocation command can move verified files from the paths in its layout table when an installed manifest declares the matching key.

Naming rules for dataset directories: all lowercase snake_case; for datasets identified by a publication, author tag first and year second, then any descriptor (`baraffe_2015`, `zeng_2019`, `dk09_1tpa_elec_free`); datasets without a citation use their plain source or product name (`solar`, `phoenix`, `muscles`).

A dataset lives in a version folder named `r<zenodo-record-id>` below its dataset folder. The manifest pin selects the version. Different versions can coexist.

A whole-dataset fetch through `fetch_for` or `Fetcher.fetch_all` writes a completion stamp named `.fwl-io.json`. It records the schema version, pinned DOI, registry checksums and fetch date. The stamp travels with the folder when you copy it to a shared cache.

```
FWL_DATA/
  atmos_clim/                        # the folders of AGNI's res/
    spectral_files/<set>/<bands>/r<recid>/
    surface_albedos/<dataset>/r<recid>/
    scattering/<dataset>/r<recid>/
    thermodynamics/<dataset>/r<recid>/
    parfiles/<dataset>/r<recid>/
    refractive/<dataset>/r<recid>/
  atmos_chem/                        # chemistry networks and cross-sections
  interior/
    eos/dk09_1tpa_elec_free/<set>/r<recid>/
    eos/<dataset>/r<recid>/
    mass_radius/<dataset>/r<recid>/
    melting_curves/<dataset>/r<recid>/
  interior_struct/
    eos/seager_2007/r<recid>/        # the PROTEUS copy of interior/eos/seager_2007
  star/
    tracks/<dataset>/r<recid>/
    spectra/<dataset>/r<recid>/
  observe/
    exoplanet_reference/r<recid>/
    mass_radius/zeng_2019/r<recid>/  # the PROTEUS copy of interior/mass_radius/zeng_2019
  outgas/  escape/  orbit/           # created when their first dataset lands
```

The tree holds **immutable fetched reference data only**: anything generated at runtime (derived tables, interpolation caches, solver caches) belongs in run output or cache directories, never below `FWL_DATA`. This keeps a shared read-only cache trustworthy as a whole.

## Paths recognised by relocation

| Legacy location | Target location |
|---|---|
| `spectral_files/<Set>/<bands>` | `atmos_clim/spectral_files/<set>/<bands>/r<recid>` |
| `surface_albedos/Hammond24` | `atmos_clim/surface_albedos/hammond_2024/r<recid>` |
| `EOS_material_properties/EOS_Seager2007` | `interior_struct/eos/seager_2007/r<recid>` |
| `interior_lookup_tables/1TPa-dK09-elec-free/<set>` | `interior/eos/dk09_1tpa_elec_free/<set>/r<recid>` |
| `interior_lookup_tables/Melting_curves/{Monteux+600,Monteux-600,Wolf_Bower+2018}` | `interior/melting_curves/{monteux_plus_600,monteux_minus_600,wolf_bower_2018}/r<recid>` |
| `zalmoxis_eos/EOS_PALEOS_*` | `interior/eos/paleos_*/r<recid>` |
| `zalmoxis_eos/EOS_{WolfBower2018_1TPa,RTPress_melt_100TPa,Chabrier2021_HHe}` | `interior/eos/{wolf_bower_2018_1tpa,rtpress_melt_100tpa,chabrier_2021_hhe}/r<recid>` |
| `stellar_evolution_tracks/Baraffe` | `star/tracks/baraffe_2015/r<recid>` |
| `stellar_spectra/{solar,PHOENIX,MUSCLES,Named}` | `star/spectra/{solar,phoenix,muscles,named}/r<recid>` |
| `mass_radius/Zeng2019` | `observe/mass_radius/zeng_2019/r<recid>` |
| `planet_reference/Exoplanets` | `observe/exoplanet_reference/r<recid>` |

The shared manifest lists PROTEUS and Zalmoxis as consumers of `interior.eos.seager_2007` and `interior.mass_radius.zeng_2019`. The table maps the corresponding old folders to different keys under `interior_struct` and `observe`. Relocation considers those keys only when a provider declares them. Fetch the shared keys for the shared copies.

The Chabrier archive unpacks with its own top-level directory, so its files sit one level below the version folder, in `interior/eos/chabrier_2021_hhe/r<recid>/EOS_Chabrier2021_HHe/`. The archive also holds macOS `._*` metadata files and a `.DS_Store`, which are extracted with it. When the old folder exists, `fwl-io relocate` reports Chabrier as `unresolvable`. The registry gives the checksum of the archive. It cannot verify the individual files in the old folder.
