# GEOS tuning agent: quick-start runbook

## 1. Purpose and layout

The OpenCode agent proposes physically motivated parameter changes. The Python controller handles resets, Slurm submissions, monitoring, verification and scoring. Five independently compiled model slots are reused; EXP001 is the immutable reference.

Repository: https://github.com/dbarahon/small_quickplot (main, tuning_agent/).

Keep the development checkout and operational scripts separate:

| Location | Purpose |
|---|---|
| small_quickplot/ | Git checkout for development and commits |
| agent_smqp/ | Complete operational copy of small_quickplot; no Git access needed at runtime |
| GEOS_tuning/ | Original experiment, five compiled clones, results and campaign state |

The configured project root is `/gpfsm/dnb34/dbarahon/DEV/tuning/GEOS_tuning`. The five slots are `v1112rc1_c90_t1` through `v1112rc1_c90_t5`. The original experiment is `v1112rc1_c90_tun1`.

## 2. Set up once, before a campaign

Update the development checkout with `git pull` and copy the complete repository to a separate runtime directory (agent_smqp). If updating an existing runtime copy, preserve its local configuration and proposals. Do not change scripts or configuration during an active campaign.

In the runtime `tuning_agent/config.json`:

- Set `scripts_dir` to the absolute path of agent_smqp (the directory containing launch_tuning.py), or leave it null when running the controller from that copy.
- Check project_root, the five slots, baseline_source, baseline_results, reference_template, restart_dir, reset_script, geosutil and verification_root.
- Keep geos_source pointed to the local GEOSmoist_GridComp source. The agent may read, but not edit, that code.
- Confirm max_batches (default 3, or 15 new one-year simulations), observation selection and weights before approval.

The existing reset script copies initial restarts, including cap_restart, once before each candidate. Do not modify CAP.rc or HISTORY.rc. Verification dates are inferred from the actual baseline geosgcm_surf monthly files, not restart dates. A May 10, 2009 start and June 2009-May 2010 verification period are valid; the incomplete May spin-up month is discarded.

Run from the operational tuning_agent folder in the cloudnet311 environment:

```csh
python controller.py preflight
python controller.py baseline
```

A HISTORY.rc difference due solely to experiment names/descriptions is harmless; ensure collections, variables and sampling are otherwise identical. Preflight should show five idle slots and the baseline's monthly period.

## 3. Verify the reference

If EXP001 does not yet have the current diagnostics (including SRB surface radiation and MODIS radii), refresh it before any candidate submissions:

```csh
python controller.py baseline
python controller.py baseline --execute
```

This refreshes the existing results/EXP001 folder in place; it does not rerun or reset the reference model. Wait for all five annual/seasonal plot jobs to finish, then check:

```csh
python controller.py baseline
python controller.py report
```

Proceed only when the baseline score is available. Do not refresh the reference during an active campaign. The reference need not have a score of exactly 1.0 because of the error floors.

## 4. Start the agent in a persistent session

From agent_smqp/tuning_agent:

```csh
tmux new -s tuning
opencode
```

Select Claude Sonnet 5.5 (or a comparably capable, approved reasoning model) for scientific analysis. Haiku can execute commands, but a stronger model is preferred for physical interpretation and experiment selection.

If the OpenCode background service cannot start because its port is occupied:

```csh
pgrep -afu $USER opencode
ss -ltnp | grep 49374
tmux ls
```

On a shared login node, the port may belong to another user. If no own session is active, select an unused port with `opencode service set port 49385` (example) and restart. Do not kill another user's process.

### Initial prompt to paste into OpenCode

```text
Read AGENTS.md, README.md, config.json and tuning_parameters.json.
Use the designated runtime copy for all scripts. Inspect EXP001's
annual and seasonal global biases, spatial distributions and scores.
Read the local GEOS moist physics source to understand candidate
parameters and trace each through the active physics branches.

Propose five physically motivated parameter combinations. Start with
small, distinct perturbations that help isolate sensitivities.
List reference values, proposed values, physical rationale and risks.
Do not submit until I approve the first batch, parameter ranges and
total computational budget.

Keep all parameterization switches fixed. PDFSHAPE=6 does not use
the Slingo RHCRIT parameters: exclude MINRHCRIT, TURNRHCRIT and
TURNRHCRIT_UP for this configuration. Verify every other parameter
is active in the compiled model and confirm reference values.

After approval, use controller.py for reset, submission, monitoring,
verification, scoring and reporting. Delegate routine polling to
the controller to avoid unnecessary model calls. Never manually
reset running slots or change CAP.rc, HISTORY.rc or model source.

Report crashes, missing months and diagnostic failures with job IDs
and log evidence; continue monitoring the other runs. Do not score
failed experiments or launch another batch until failures are reviewed.
After a successful batch, analyze scores, seasonality and maps,
then select the next five within the approved budget. Use EXP001 as
the permanent reference, prioritize physical improvements over
compensating radiative adjustments, and keep reports concise.
```

Important: the registry currently includes some inactive coefficients. In particular, its RHCRIT entries are not yet automatically filtered by PDFSHAPE. A future registry/writer revision should enforce scheme-dependent active_if conditions. Until then, explicitly exclude those coefficients and inspect active call paths. Do not alter MGVERSION, INPARAM, CCNPARAM, WSUB_OPTION, PDFSHAPE, WBF_MODE, USE_CUP_2M_* or other fixed switches.

## 5. Execute and monitor

Normally the agent runs the controller after initial approval. The manual equivalents are:

```csh
python controller.py submit batch.json
python controller.py submit batch.json --execute
python controller.py watch --execute
python controller.py rank
```

The first submit is a dry run. The approved proposal must record approved_ranges_and_budget=true. The controller stores new experiment IDs (EXP002 onward), proposals, configurations, job IDs and campaign state outside the reusable slots.

`watch` polls Slurm every 120 seconds, checks the completed archive and final cap_restart, submits the seasonal diagnostics, scores successful runs and updates the dashboard. `advance --execute` performs one cycle instead. The controller does not choose the next parameters; OpenCode does that after analyzing results.

Python polling and GEOS jobs do not consume AI tokens. Agent reasoning, reading plots/code and preparing new batches do. Long-running tool timeouts can interrupt an agent's monitoring command; the persistent controller state permits recovery.

## 6. Status, dashboard and scoring

```csh
python controller.py status
python controller.py report
python controller.py rank
```

Results are stored under GEOS_tuning/results/EXPxxx, with season-tagged plots in plots/, job logs in logs/, summaries and score.json. The dashboard uses three fixed files under results/dashboard:

- index.html: status and progress; auto-refreshes in the browser.
- scores.png: weighted score history and per-group loss differences from EXP001.
- progress.json: machine-readable campaign status.

Copy the three files to a private FTP directory if desired. FTP alone is not a web server: if HTTP is unavailable, download the files together and open index.html locally. The controller does not upload them automatically. Republish after updates; keep internal job details private.

Weights:

| Diagnostic group | Reference | Weight |
|---|---|---:|
| TOA radiation | CERES EBAF | 30% |
| Surface radiation (RSRS, SLRSF, SLRSFC) | SRB | 20% |
| Cloud fraction (total, high, mid, low) | ISCCP | 17% |
| Precipitation | GPCP | 13% |
| IWP | IIR | 8% |
| LWP | MAC-LWP | 7% |
| Liquid and ice effective radii | MODIS | 5% |

Lower score is better. Loss combines 40% absolute global bias and 60% centered spatial RMSE, normalized to fixed reference scales. Annual results carry 50%; the four seasons carry 12.5% each. Inspect maps, means, and trade-offs rather than optimizing a single number blindly. ERA5/MERRA-2 moisture at 850 hPa is a potential later tuning objective, not part of the current weights.

## 7. Disconnects and recovery

Submitted Slurm jobs survive VPN/SSH disconnects. tmux also normally preserves OpenCode and the controller if the login node and session remain alive. Use the same login node on reconnect.

| Action | Keys/command |
|---|---|
| Detach without stopping the agent | Ctrl+B, then D |
| Reconnect on the same login node | tmux attach -t tuning |
| Scrollback | Ctrl+B, then [ |
| Return to bottom/live terminal | q (exit copy mode) |
| Enable mouse scrolling | Ctrl+B, then : ; enter set -g mouse on |

For future tmux sessions, optionally add `set -g mouse on` and `set -g history-limit 50000` to ~/.tmux.conf.

If the agent or controller stops, enter agent_smqp/tuning_agent and run `python controller.py status`. Reopen OpenCode and ask it to resume the existing campaign, not start a new batch. If needed, restart `python controller.py watch --execute` only after confirming no other controller is monitoring. The state is in tuning_state/campaign.json.

If an experiment is blocked, inspect the relevant Slurm logs, accounting status and missing months. Nonempty files are only a preliminary archive check. Failed diagnostics or invalid coverage must also block scoring. Never delete or hand-edit campaign.json to bypass failure, reset the slot automatically, or submit a duplicate. Reconcile with the scheduler and review recovery before proceeding.

## 8. Quick checklist for an existing campaign

1. Reconnect tmux (same login node), or open a new session if necessary.
2. Check controller.py status and report.
3. Confirm existing jobs and campaign state; do not resubmit.
4. If a batch completed, rank and inspect the maps.
5. If failures occurred, diagnose before approving further work.
6. Keep the approved reference, settings and compute budget unchanged.

