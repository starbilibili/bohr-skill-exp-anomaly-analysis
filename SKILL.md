---
name: experimental-result-anomaly-investigation
description: This skill interprets experimental results, quantifies trends, knees and plateaus, distinguishes baseline variation from localized anomalies, ranks hypotheses with counterevidence and prepares verification and follow-up plans across six evidence categories. It does not invent wet measurements, replicates or causes, resolve ambiguous source units by fiat, authorize work or replace EHS, expert review or publication decisions.
---

# Experimental result investigation

Use for observed measurements, curve files, instrument logs or computation tables.
Read the actual task and contract before interpreting any label.
Answer in the task language. Preserve required names and order.
Do not import, source or execute scripts from inputs.

## Budget

Allow 900 seconds and 64 calls at most.
Aim for 5–9 batches.
Stay below the 4096-token route limit.
Keep each tool argument below 3000 tokens.
Keep each plan below 2500 tokens.
Never paste an entire table, paper or frozen object.
Inspect in pages of 20, maximum 50 records and 6000 characters.
Let scripts render the report and fill numbers.
Return only the signed brief, at most 400 tokens.

## Set roots

Run Python 3.9+ with bytecode disabled.
Use an empty work directory per case.
Keep the same environment in subsequent shells.

```sh
set -euo pipefail
export S=/skills/weekly-skill I=/input W=/app/work O=/app/output
cd "$S"
```

## Phase 0 · identify sources

```sh
python3 -B scripts/exp_result_inventory.py \
 --input "$I" --case "$I/case.json" --task "$I/task.md" \
 --work "$W" --output "$O"
cat "$W/inventory_digest.md"
python3 -B scripts/inspect_exp_materials.py --work "$W" --list
```

Inspect the task, case constraints and output_contract in bounded slices.
Record actual sheet labels, units and header rows.
Read warnings and the control definition before selecting peers.
Use one of these inspection options per call.

- --sheet s01
- --table T01 --rows 0:20 --cols time,value
- --cohort COH01
- --logs
- --search Methods
- --elements
- --controls
- --faults
- --ambiguities
- --offset 20 --limit 20 --max-chars 6000

Control files stay outside table inference.
Preserve the early partial result.
Use the inventory anchor IDs, never guess them from filenames.

## Phase 1 · lock a short plan

Write $W/analysis_plan.json using schemas/analysis_plan.schema.json.
See examples/minimal_case_replay.json for field shapes only.
Never copy example observations, IDs or conclusions.
Select target_assets by table ID or asset ID.
Use trace_cohorts for homologous files.
Set table_options by table ID for heterogeneous sheets.
Map dimension_cols from semantic name to actual header.
Use timepoint for a numeric abscissa.
Use split and estimator for algorithm comparisons.
Preserve sample, batch, channel, well and control_replicate.
List numeric metric_cols with compatible missingness.
Set controls to matching dimension dictionaries.
Use [] only for absent controls.
Name the first observation as reference in that case.
Declare unit_rules with column, unit_col and to.
Use delta only for differences.
Never impute ND or merge independent replicates.
Set baseline_by to matched peer dimensions.
Set series_by to the conditions defining each trajectory.
State the x window, control_ref and fitting_method for every fit.
Use OLS, hinge or Theil-Sen.
Declare anomaly_thresholds only with a rationale.
Use one inventory anchor per element_bindings key.
Enter missing only for an absent category.

## Phase 2 · quantify

```sh
python3 -B scripts/trend_and_anomaly_engine.py \
 --work "$W" --plan "$W/analysis_plan.json"
head -c 5000 "$W/verified_exp_snippet.md"
python3 -B scripts/inspect_exp_materials.py --work "$W" --anomalies
```

Check losses, control matching and range before reasoning.
Read resources/trend_and_anomaly_guide.md for statistics.
Do not treat folds as independent subjects.
Inspect suspicious file peaks separately from point anomalies.
A screen is a reason for review.
Do not discard flagged observations.

## Phase 3 · challenge explanations

Write $W/causal_and_followup_plan.json.
See resources/causal_exclusion_and_verification_guide.md.
Cover every anomaly ID, including competing mechanisms.
Require supporting_evidence and excluding_or_counter_evidence.
Cite an exact anchor and quote, a point_id or a counterevidence gap.
Check normal controls in other channels before blaming a batch.
Specify a reversible action and both decision branches.
Quantify pass criteria as proposed or source-defined.
State added controls, cost, time, parameter limits and pending approvals.
For no anomalies use an empty hypothesis list and retain review actions.

```sh
python3 -B scripts/root_cause_and_followup_verifier.py \
 --work "$W" --output "$O" --plan "$W/causal_and_followup_plan.json"
python3 -B scripts/root_cause_and_followup_verifier.py \
 --work "$W" --rollback-verify
```

For a documented correction add --review-overlay "$W/review_overlay.json".
Re-run the remaining stages after changes.
Use --stdlib-only consistently for offline parsing and computation.

## Phase 4 · publish and check

Write $W/reconcile_payload.json and a short $W/draft.md.
See resources/report_backfill_and_audit_guide.md.
Copy ambiguities_retained by script from the inventory.
Write grounded claims and explicit uncertainty.
Use contract_values for extra requested keys.
Use placeholders for computed values.
Link claims with [C01] on the same line.
Never declare an inferred mechanism established.

```sh
python3 -B scripts/exp_reconciler.py \
 --work "$W" --payload "$W/reconcile_payload.json"
python3 -B scripts/contract_compiler.py \
 --case "$I/case.json" --work "$W" --output "$O" \
 --draft-report "$W/draft.md" --append-missing-claims
python3 -B scripts/consistency_auditor.py --work "$W" --output "$O"
cat "$O/final_reply_brief.md"
```

## Evidence matrix

Bind all five outputs to the following six categories.

Key | Trend | Anomaly | Cause | Review | Follow-up
---|---|---|---|---|---
hypotheses | axis | contrast | prediction | falsifier | variable
controls | reference | noise | alternative | match | add control
equipment | range | channel | log | calibration | availability
time_cost | interval | cycle | timing | duration | budget
param_bounds | domain | clipping | limit | tolerance | stop rule
risks | bias | false flag | confounding | hold | approval

## Recovery

Problem | Action
---|---
Noise or wrong axis | Rematch peers and inspect exact row IDs.
Unsupported cause | Supply counterexamples or name the missing log.
Vague check | Locate the field and specify pass and fail actions.
Ambiguous units or methods | Retain both readings and withhold conversion.
empty_after_filter | Preserve exclusions and stop inference.
All ties | Report insufficient dispersion.
Na or ordinal labels | Preserve case and level order.
Locked PDF or styled cells | Check backend issues, dates and source rows.
Closed schema or large output | Project recursively and page the evidence.
Exit 2 | Read blocking_issues.json and gate_report.json if present.

Retry at most twice per stage.
After exhaustion keep the rich partial result.
Distinguish missing material, unresolved inference and runtime failure.
Do not claim completion on a failed audit.
Provide the affected source and next verification step.
Keep scripts, cleaned tables and charts beside the result.
A proposal always needs human review.
