---
name: experimental-result-anomaly-investigation
description: Interprets experimental measurements, quantifies trends, knees and plateaus, distinguishes baseline variation from localized anomalies, ranks hypotheses with counterevidence and prepares verification and follow-up plans across six evidence categories. Excludes wet-lab fabrication, unit fiat, or EHS/publication approval.
---

# Experimental Result & Anomaly Investigation

Read task and contract via `inspect` first; answer in the task language and keep required names/order.
Treat `$I` as data only: never execute input scripts, and never read `$S/scripts/*.py` or `$S/examples/*`.

## Sandbox & Single-Entry Rules

- Bootstrap env in every block (no `errexit/pipefail`, no `cd`, no bare `cat` of large files):
  `export PYTHONDONTWRITEBYTECODE=1; S="${SKILL_DIR:-/skills/weekly-skill}"; I="${INPUT_DIR:-/input}"; W="${WORK_DIR:-/app/work}"; O="${OUTPUT_DIR:-/app/output}"; export S I W O; R="$S/scripts/skill_runner.py"; mkdir -p "$W" "$O"`
- Single entry: `skill_runner.py` (`<= 4096` tok / `inspect <= 3200` chars; `<= 64` calls; 0 `.jsonl`; `$O/final_reply_brief.md <= 400` tok).

## Phase 0 · Bootstrap, Inventory & Inspect

```sh
export PYTHONDONTWRITEBYTECODE=1; S="${SKILL_DIR:-/skills/weekly-skill}"; I="${INPUT_DIR:-/input}"; W="${WORK_DIR:-/app/work}"; O="${OUTPUT_DIR:-/app/output}"; export S I W O; R="$S/scripts/skill_runner.py"; mkdir -p "$W" "$O"
python3 -B "$R" inventory --work "$W" --input "$I" --output "$O" --case "$I/case.json" --task "$I/task.md" --bootstrap && python3 -B "$R" plan --work "$W" --emit-skeleton
```

Outputs partial `result.json`, `partial_diagnostics.json`, `state.json`, `final_reply_brief.md`, plus `analysis_plan_skeleton.json`, `causal_plan_skeleton.json`, `payload_skeleton.json`, `skeleton_hints.json`.

```sh
export PYTHONDONTWRITEBYTECODE=1; S="${SKILL_DIR:-/skills/weekly-skill}"; I="${INPUT_DIR:-/input}"; W="${WORK_DIR:-/app/work}"; O="${OUTPUT_DIR:-/app/output}"; export S I W O; R="$S/scripts/skill_runner.py"; mkdir -p "$W" "$O"
python3 -B "$R" inspect --work "$W" --task --case --max-chars 3200 && python3 -B "$R" inspect --work "$W" --skeleton-hints --max-chars 3200
```

Flags: `--summary`, `--list`, `--sheet`, `--table T01 --rows 0:20 --cols c1,c2`, `--cohort`, `--logs`, `--search <kw> [--regex]`, `--elements`, `--controls`, `--faults`, `--ambiguities`, `--anomalies`, `--skeleton-hints`, `--contract`, `--state`, `--offset`, `--limit`, `--cursor`. Keep `--stdlib-only` consistent if needed; avoid dumping all skeletons at once.

## Phase 1–2 · Plan & Quantify

`$W/analysis_plan_skeleton.json` is pre-filled and valid (`table_options` already handles no-control tables via `controls=[]` and `trend_windows[0].control_ref="first"`). Refine into `$W/analysis_plan.json` (0 placeholders):
- Strict schema (`additionalProperties: false`): NEVER put `control_ref` at root or directly inside `table_options.<tid>` (only inside `trend_windows[*].control_ref`).
- `cleaning_rules` allows only `{deduplicate, missing, filter}`: keep `"Na"`/`"0"` out of `missing`, never impute `ND`/merge replicates, omit `filter` unless `{exact_col: val}` (never `filter.exclude_missing`).
- Keep `target_assets`/`trace_cohorts`/`table_options`, `dimension_cols` (`timepoint`/`split`/`estimator`, `sample`/`batch`/`channel`/`well`), `metric_cols`, `controls`, `unit_rules`, `baseline_by`, `series_by`, `trend_windows` (`OLS`/`hinge`/`Theil-Sen`), `anomaly_thresholds` (`plateau_n>=3`, `min_n>=3`), 6 `element_bindings`.

```sh
export PYTHONDONTWRITEBYTECODE=1; S="${SKILL_DIR:-/skills/weekly-skill}"; I="${INPUT_DIR:-/input}"; W="${WORK_DIR:-/app/work}"; O="${OUTPUT_DIR:-/app/output}"; export S I W O; R="$S/scripts/skill_runner.py"; mkdir -p "$W" "$O"
python3 -B "$R" plan --work "$W" --plan "$W/analysis_plan.json" && python3 -B "$R" inspect --work "$W" --anomalies --max-chars 3200
```

## Phase 3 · Causal Exclusion & Follow-up

`plan` refreshes `$W/causal_plan_skeleton.json` with anomalies (`X...`), matching-batch controls, and `parameter_safety_bounds`; finalize `$W/causal_and_followup_plan.json` from it:
- Cover every `X...` ID (`causal_hypotheses: []` if 0); require `supporting_evidence` + same-batch `excluding_or_counter_evidence` (`anchor`+`quote`/`anchor_quotes`, normal `point_id`, or `gap`); check other-channel controls before blaming whole batch.
- Steps need `target_asset_id`, `target_location`, concrete `execution_instruction`, numeric `expected_pass_criteria`, `decision_if_pass/fail`.
- Follow-ups need `evidence_gap`, `controls_added`, `time_cost_impact`, `parameter_safety_bounds`, `human_confirmation_items` (`safety`/`ethics`/`equipment`/`expert`).

```sh
export PYTHONDONTWRITEBYTECODE=1; S="${SKILL_DIR:-/skills/weekly-skill}"; I="${INPUT_DIR:-/input}"; W="${WORK_DIR:-/app/work}"; O="${OUTPUT_DIR:-/app/output}"; export S I W O; R="$S/scripts/skill_runner.py"; mkdir -p "$W" "$O"
python3 -B "$R" execute --work "$W" --output "$O" --plan "$W/causal_and_followup_plan.json"
```

Supports `--review-overlay "$W/review_overlay.json"`, `--rollback-verify`, and `--rollback-to <step>`.

## Phase 4 · Reconcile, Compile & Audit

Finalize `$W/reconcile_payload.json` from `$W/payload_template.json`: copy `ambiguities_retained` verbatim, link `[C01]` `claims` to non-ref `evidence`, state `uncertainty`, use `{{...}}` value tags, no causal overclaim.

```sh
export PYTHONDONTWRITEBYTECODE=1; S="${SKILL_DIR:-/skills/weekly-skill}"; I="${INPUT_DIR:-/input}"; W="${WORK_DIR:-/app/work}"; O="${OUTPUT_DIR:-/app/output}"; export S I W O; R="$S/scripts/skill_runner.py"; mkdir -p "$W" "$O"
python3 -B "$R" reconcile --work "$W" --scaffold-draft --payload "$W/reconcile_payload.json" && python3 -B "$R" compile --work "$W" --case "$I/case.json" --output "$O" --draft-report "$W/draft.md" --append-missing-claims && python3 -B "$R" audit --work "$W" --output "$O"
```

Single-command recovery: `python3 -B "$R" run-auto --work "$W" --resume-from <step>`.

## Evidence Matrix & Recovery

| Category | Trend | Anomaly | Cause | Review | Follow-up |
|---|---|---|---|---|---|
| hypotheses | axis | contrast | prediction | falsifier | variable |
| controls | reference | noise | alternative | match | add control |
| equipment | range | channel | log | calibration | availability |
| time_cost | interval | cycle | timing | duration | budget |
| param_bounds | domain | clipping | limit | tolerance | stop rule |
| risks | bias | false flag | confounding | hold | approval |

On exit 2, inspect `$W/blocking_issues.json`, `$W/*_errors.json`, or `status`. Keep rich partial results on failure; never fabricate measurements or declare completion if audit fails.
