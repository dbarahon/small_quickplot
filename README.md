# Python QuickPlot

A Python utility for plotting and comparing NASA GEOS model output, including observational verification. No GrADS required.

## Setup

From the repository root, with your Python environment activated:

```csh
python3 -m pip install -r requirements.txt
```

Set `GEOSUTIL` to your GEOS utilities directory. Verification resource files are read from `$GEOSUTIL/plots/VERIFICATION_RCS`; observation data may require an explicit `--verification-root`.

## Run with Slurm (recommended on Discover)

Edit `launch_jja.csh` to set the experiment, seasons, collections, dates, comparison experiments and output options. Then run from the repository root:

```csh
tcsh launch_jja.csh
```

The launcher submits one `gcm_python.j` job per season and collection. Set `seasons = ( JJA DJF )` to plot both seasons separately. Edit these settings:

| Setting | Purpose |
|---|---|
| `experiment`, `compare_experiment` | Model directory and optional comparison run (empty disables comparison). |
| `collections`, `variables` | Collections to plot; empty `variables` plots all available diagnostics. |
| `seasons`, `begdate`, `enddate` | Seasons (e.g. `( JJA DJF )`) and date range (`YYYYMM`). |
| `levels` | Pressure levels in hPa, e.g. `"850,500,250"`. |
| `do_verification`, `do_zonal` | Enable/disable observation comparisons and zonal sections (1/0). |
| `save_fields` | Save plotted arrays to NetCDF (1/0). |
| `dpi` | PNG resolution (default **100**). |
| `difference_percentile` | Difference color-scale range (95 by default; 100 for full range). |
| `special_plots` | Include profiles, QBO, and vortex plots (1/0). |
| `unify_folder` | Collect figures in one folder; empty disables collection. |
| `coastlines` | Optional offline coastline shapefile path. |
| `isccp_*`, `srb_*` | Optional verification date ranges and climatology switches. |
| `extra_options` | Additional CLI arguments. |

The launcher also sets `verification_dir` and `verification_root` for observation data.

## Run directly

```csh
python3 run.py --source /path/to/experiment \
    --collections geosgcm_surf --season JJA \
    --begdate 200906 --enddate 200908 \
    --geosutil "$GEOSUTIL" \
    --verification-root /path/to/VERIFICATION \
    --output /path/to/new_run --execute
```

Use a new `--output` directory for each run. Figures go into `plots/`, with `summary.json` and logs alongside. Omit `--execute` to preview the planned diagnostics.

Useful options:

- `--variables T:DYN precip toa_radz` selects individual variables or diagnostics.
- `--levels 850,500,250` selects pressure levels; `--no-zonal` omits zonal sections.
- `--compare /path/to/other/experiment` adds a model comparison (repeatable).
- `--no-verification` runs without observational verification.
- `--config example_config.json` provides custom input mappings (edit example paths first).
- `--save-fields` saves plotted arrays as NetCDF for inspection.
- `--coastlines /path/to/ne_110m_coastline.shp` enables offline coastlines.

For additional options, run `python3 run.py --help`.

## Tests

`pytest` is optional and is not included in the runtime dependencies:

```csh
python3 -m pip install pytest
python3 -m pytest tests -q
```

## Notes

The code reads GEOS HISTORY metadata and supports standard pressure-level fields. Verification uses the installed VERIFICATION resource catalog, with MERRA-2/ERA5 handling. Unavailable comparisons and errors are reported in `summary.json` and logs. No original GEOS QuickPlot files are modified.

## Tuning experiments

Run after the GEOS experiment and its monthly archive are complete. The tuning launcher runs a restricted model-versus-observation comparison set for one HISTORY collection (default `geosgcm_surf`). The default pairs are defined in `tuning_selection.py`: GPCP precipitation, ISCCP cloud fractions, IIR IWP, MAC-LWP, CERES OLR/OSR and LW/SW cloud forcing, SRB surface radiation, and MODIS effective radii. It does not produce standalone model maps or duplicate reanalysis comparisons. It submits annual and seasonal jobs and archives configuration and Slurm IDs outside the reusable GEOS slot.

The committed `tuning_observations.json` contains the campaign MODIS effective-radius and IIR ice-water-path mappings. For other installations, copy it or `tuning_observations.example.json` to `tuning_observations.local.json`, edit the paths, and pass `--observations tuning_observations.local.json`. The local override is untracked. The mappings assume MODIS radius in micrometers and IIR IWP in g m-2.

Edit the `SETTINGS` block at the top of `launch_tuning.py` (experiment, output, collection, dates and observations), then run from the repository root:

```csh
tcsh launch_tuning.csh --dry-run
tcsh launch_tuning.csh
```

The default dates are both `auto`: the launcher discovers the earliest and latest monthly NetCDF files under `experiment/collection/` and rejects missing months within the selected range. Set either date to `YYYYMM` to limit the range. File names alone do not establish that a month is complete; run verification after the archive finishes.

An agent can override individual settings without changing the launcher:

```csh
tcsh launch_tuning.csh --experiment ../slot2 --output ../results/EXP002 \
    --collection geosgcm_surf --begdate auto --enddate auto --dry-run
```

All settings have matching named options (including `--control` and `--observations`). The original positional interface remains supported.

For total precipitation, include `'TPREC', 'MOIST',` in the selected HISTORY fields before running GEOS. Liquid precipitation exports PLS and PCU are not substituted for TPREC.

Remove `--dry-run` to submit; optionally set `control` or pass `--control /path/to/control`. The original `launch_jja.csh` also accepts these arguments (with no arguments it retains the standard workflow). The output directory must not already exist or be inside the slot, unless explicitly re-verifying the same archived experiment with `--refresh`. Verify all seasonal jobs and summaries before resetting the slot. To regenerate verification in the same experiment results directory, use `tcsh launch_tuning.csh --refresh` (with the same experiment, collection and dates); the launcher confirms previous job termination and preserves archived model configuration.

All seasons share `EXP/plots/` (e.g. `geosgcm_surf_precip_map_vs_GPCP_JJA.png`) and `EXP/logs/` (Slurm output and `job_ids.tsv`). The root retains configuration snapshots and separate `plan_ANN.json`, `summary_ANN.json`, etc. The default set produces at most 17 plots per season (16 comparisons plus the GPCP zonal profile), or 85 for a full year. Explicit controls add comparisons.

To add or override individual variable/dataset pairs, use the optional top-level `tuning_comparisons` mapping in the local observation JSON. For example:

```json
{
  "tuning_comparisons": {
    "Q:MOIST": ["ERA5", "MERRA-2"],
    "RH2:MOIST": ["ERA5"],
    "osrcf": []
  }
}
```

An empty list disables the corresponding default pair. Other defaults remain active. Select the appropriate 3D collection and `--levels 850` (the tuning default) for humidity verification. The regular QuickPlot workflow remains unrestricted. Observation comparisons can fall back to calendar-month climatology, as documented in the summaries.



For a five-slot adaptive tuning campaign, see [tuning_agent/README.md](tuning_agent/README.md).
