# Five-slot GEOS tuning campaign

The controller submits, monitors, verifies and scores a batch of five existing, independently compiled GEOS installations. An OpenCode agent selects new parameter combinations; the controller performs deterministic execution. No GitHub or compilation is required at runtime.

## Setup

Keep a clean Git checkout for development and use a separate complete copy of small_quickplot for tuning. In the runtime config.json, set scripts_dir to the absolute path of that copy (the directory containing launch_tuning.py and tuning_agent), or leave it null to use the directory containing the running controller. Start OpenCode inside the copy's tuning_agent directory. The controller refuses to run from a different copy when scripts_dir is set. No Git operations are needed in the runtime copy.

An external config can also be kept outside either repository. Pass it before the action, for example:

```csh
python /path/to/runtime/small_quickplot/tuning_agent/controller.py --config /path/to/config.json preflight
```

From small_quickplot/tuning_agent, with the approved Python environment and Slurm commands available:

```csh
python controller.py preflight
python controller.py baseline
python controller.py baseline --execute
```

Review config.json before the first submission. In particular, confirm the five slot names, exact local physics directory, original EXP001 source, reset script, restart directory, initial cap_restart and CAP.rc END_DATE. The controller discovers verification months from the monthly files in the original EXP001 geosgcm_surf archive. The initial restart and CAP.rc need not fall on calendar-month boundaries. Candidate verification uses the same months as EXP001, ignoring extra months outside that period. CAP.rc END_DATE is checked only for consistent run completion; dates are never edited. The reference template is results/EXP001/AGCM.rc. The existing reset script is sourced only inside an authorized idle slot, and restored restarts and initial cap_restart are checked. It is destructive to prior slot output, so preserve required data outside the slots.

Verification now includes three SRB surface radiation fields; the original EXP001 configuration is reverified in place in results/EXP001 without resetting the baseline. This is a one-time, five-job verification. It requires the original monthly model output and identical baseline AGCM.rc. If these are no longer available, recreate the baseline before submitting candidates. Do not score new trials against the old incomplete baseline. The explicit launcher --refresh validates terminal previous jobs, preserves AGCM/CAP/HISTORY snapshots, archives previous verification metadata in logs/previous_verification.json and replaces the seasonal plots and summaries in the same result directory. Refresh is forbidden after campaign submissions begin. Update tuning_observations.json if needed before baseline submission; the same bytes are required for subsequent runs.

The default computational budget is three batches (15 one-year simulations) after the baseline; explicitly approve the initial parameter ranges and budget before running. The controller refuses batches beyond the authorized limit and changes to the reference template, registry or campaign config once started. The original max_batches in config.json remains fixed; any user-approved extension is recorded separately in campaign.json. The local physics directory is read-only by agent instruction, not enforced by OS permissions; use an approved account/client and do not grant unnecessary write permissions.

## Run

```csh
opencode
```

Start the agent in this directory so it reads AGENTS.md. Ask it to inspect the configuration, baseline and code, select the first five candidates and explain the physical rationale. Do not submit until the range and compute budget are approved. The model and provider settings are those already approved and configured for OpenCode on the HPC system.

Manual/controller commands:

```csh
python controller.py status
python controller.py submit batch.json
python controller.py submit batch.json --execute
python controller.py watch --execute
python controller.py rank
python controller.py report
```

The first submit is a dry run. The watch command sleeps between polls; it may be interrupted and restarted without submitting running jobs a second time. Alternatively use advance --execute periodically. On a scheduler submission crash or incomplete/failed job, the controller records or retains an uncertain/blocked state and stops automatic reuse of the slot; reconcile with the scheduler before retrying. Never manually edit the campaign ledger to assume completion.

## Extend a completed campaign

After all authorized batches are complete, the user may approve additional batches without changing config.json or resetting campaign state:

```csh
python controller.py extend --batches 3
python controller.py extend --batches 3 --execute
python controller.py status
```

The first command is a dry run. The second records authorization for three additional five-experiment batches; it does not submit any jobs. The controller checks that the existing budget is exhausted, experiment records are complete, slots are idle and campaign inputs remain unchanged. Resume OpenCode with the expanded budget shown by status. The agent must not execute extensions without explicit user approval; the user should run the command directly.

Runtime state lives in GEOS_tuning/tuning_state (outside the five reusable slots); persistent experiment IDs start after existing EXP numbers. Proposals, run config snapshots and Slurm IDs are recorded before or immediately after submission. Configurations, seasonal plots, summary metrics and score.json live in results/EXPxxx. Models and verification are never started by merely opening OpenCode or running preflight/status.

## Progress and failure reporting

Status and report print sanitized experiment IDs, batch counts, broad phase, monthly progress, and scores. Use status --internal for private slot names, scheduler job IDs and detailed failure reasons. Missing or duplicate reference months, unsuccessful terminal Slurm accounting, absent final restart, incomplete verification or invalid scores block the experiment. Missing months are listed explicitly; other experiments may finish, but a blocked trial is never scored or automatically reset, and a new batch requires manual review. A nonempty file is only a preliminary archive check: corrupt fields or missing coverage must fail verification.

Report generates results/dashboard/index.html, progress.json and scores.png (once scores exist). The same files are replaced after each executed submission/advance/watch poll, using no additional per-poll files. Public exports are allowlisted and written with mode 0644; raw job IDs, slot names, paths, accounting, errors, configuration and detailed score records are excluded. Publish only these three files if the scientific results are approved for public release; keep all operational logs and campaign state private. The plot shows score history and group loss differences from EXP001; negative group differences are improvements. The dashboard is static, with a two-minute browser refresh. Copy these files to an approved destination; check its access policy before publishing. A plain FTP server transfers files but does not necessarily serve a web page; download and open index.html locally if there is no HTTP access. The controller does not send FTP credentials or upload anything. Republish the files as needed; the remote copy cannot update itself.

## Score

Each variable/season uses 0.4 times absolute area-weighted bias plus 0.6 times centered RMSE. Divide by the baseline value of that loss with a small group-specific physical floor. The equal-weight average within each group avoids weighting groups by their number of fields. Annual mean is 50%, each of the four seasons 12.5%. Group weights follow config.json. Lower is better. An error floor can make the baseline total less than one; improvement is computed relative to the actual baseline score.

A candidate requires all 16 configured comparisons for each season, identical reference periods and paired months, and at least 95% of baseline valid-cell count. This checks coverage but does not enforce identical spatial support; diagnose notable changes in MODIS cloud retrieval coverage before relying on ranks. All observations, relative scoring scales and weights remain fixed for a campaign. The 17 figures per season include the extra GPCP profile, up to 85 PNGs per experiment.

The controller has local unit tests using fake files and mocked scheduler calls. Actual GEOS reset, Slurm job chains, CAP configuration and verification need a first live preflight/run on Discover.


