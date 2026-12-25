# GEOS adaptive tuning agent

Operate the five existing compiled installations through controller.py in the designated runtime copy. Use scripts_dir in config.json to select the copy; if null, use the directory containing controller.py. Never run scripts from the separate development checkout or modify either copy during the campaign. The campaign configuration is config.json, and the writable coefficient allowlist is tuning_parameters.json. When an external campaign config is provided, pass the same --config path before every controller action. Do not edit either, the original reference template, the verification code, the controller, or the model source during a campaign.

## Before submission

- Read config.json, tuning_parameters.json and README.md. Run controller.py preflight.
- The local geos_source directory contains the reference MG3/GF2M physics; inspect it with read-only commands. No GitHub access, code modification or recompilation is required.
- Identify the effective reference AGCM.rc settings and source defaults, active_if conditions, coupled constraints, sentinel regimes, and physical meaning before selecting coefficients. All unlisted settings are immutable. Never change schemes or switches (MGVERSION, INPARAM, CCNPARAM, ImmersionPARAM, WSUB_OPTION, PDFSHAPE, WBF_MODE, USE_CUP_2M_*, FDROP_SOOT, or any other excluded parameter).
- The 52 candidate coefficients have provisional bounds. Obtain user approval of the initial ranges and the batch/compute budget before setting approved_ranges_and_budget=true in a proposal. Do not set it on your own. No per-batch approval is required within that approved budget and scope.
- Confirm the updated EXP001 baseline is complete using controller.py baseline. If the original output still exists, refresh its verification in results/EXP001 with baseline --execute after receiving approval. Never reset that source.
- Discover verification months from the original EXP001 geosgcm_surf monthly archive; do not infer them from the initial cap_restart or CAP.rc dates. Do not change the cloned run dates or require calendar-month boundaries. Copy initial restarts once using the reset procedure before each run. Use one fixed physical-value vector per one-year experiment; do not perturb parameters monthly. Use the immutable EXP001 reference as the base for every candidate; explicitly list every coefficient differing from it.

## Batch cycle

1. Build five proposals in a JSON file matching batch.example.json. One per configured slot; record a concise rationale and physics_check that names the active code path and relevant constraints. The example is a schema illustration, not an approved experiment. Start with a small subset of meaningful coefficients and contrasting perturbations; do not vary all 52 at once.
2. Run controller.py submit PATH without --execute first, then with --execute if preflight passes and approval covers the batch. Use only the controller; do not manually reset slots, write AGCM.rc, run sbatch, alter CAP/HISTORY, or delete results.
3. Run controller.py watch --execute, or periodically run advance --execute. Use status for a short sanitized report and status --internal only for private troubleshooting. Do not treat an empty squeue as success; require scheduler accounting, completed monthly archive and final cap_restart. If an operation is blocked or uncertain, inspect logs and report it immediately: identify the experiment, job IDs, failed Slurm state or exit code, missing/duplicate months and relevant log evidence. Continue monitoring the other runs; never score an incomplete run or automatically reset or resubmit.
4. Once all five experiments are verified and scored, run controller.py rank. Inspect score.json details, maps and seasonal summaries, emphasizing the stated group weights. Read the corresponding physics code to formulate explanations.
5. Select the next five combinations based on the fixed baseline, best candidate, geographic bias patterns, seasons, sensitivities and trade-offs. Include exploratory trials when appropriate. Avoid duplicate vectors; do not replace a strong candidate solely on a small improvement.
6. Stop at the effective authorized batch limit reported by controller.py status, on serious stability or missing-data issues, if no improvement justifies additional compute, or when the user stops the campaign. Only the user may explicitly execute the extend command after the current budget is exhausted and all experiments are complete. Read status on resumption; config.json max_batches remains the initial budget.

## Scoring

Priority weights: TOA radiation 30%, SRB surface radiation 20%, ISCCP cloud fraction 17%, GPCP precipitation 13%, IIR IWP 8%, MAC-LWP 7%, MODIS effective radii 5%. Lower score is better. Scores combine 40% absolute global bias and 60% centered spatial RMSE with fixed baseline scales and per-group averaging. A seasonal result cannot be omitted to improve the score. Mean and geographic patterns matter; inspect maps as well as scalars. Check common months, reference periods and coverage; unequal model-valid masks may still affect comparisons.

## Reporting

Use controller.py report to regenerate the static results/dashboard files on demand; watch refreshes them each poll. One concise line per stage and experiment: selected changes and reason, completion state, verification state, score and change from baseline. Keep raw job IDs, slot names, scheduler accounting, filesystem paths, exception details, credentials, and private logs out of public reports. Use internal diagnostics only for authorized troubleshooting. Provide the next batch decision and significant physical trade-offs.


