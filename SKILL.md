---
name: experimental-result-anomaly-investigation
description: Interprets experimental measurements, quantifies trends, knees and plateaus, distinguishes baseline variation from localized anomalies, ranks hypotheses with counterevidence and prepares verification and follow-up plans across six evidence categories. Excludes wet-lab fabrication, unit fiat, or EHS/publication approval.
---

# Experimental Result & Anomaly Investigation

Read `$I` as read-only data; write intermediates to `$W` and deliverables to `$O` (never nest dirs, never run input scripts).
Rules: single-entry `python3 -B "$S/scripts/skill_runner.py"` (`inspect <= 3200` chars; `<= 64` calls / 900s; `<= 4096` tok/turn).
NEVER read `$S/scripts/*.py` or `$S/examples/*`. NEVER use `cd`, `set -e`, `&&` chains, bare `cat`/`head`, `python3 -c`, or heredocs to read `$W`/`$O`.
Write only `{.json,.md,.csv}` (**0 `.jsonl`**). Final answer MUST rely solely on `status` `brief_preview` (`<= 400` tok).

## Turn 1 · Path Probe, Bootstrap, Inventory, Skeleton & Inspect

If the task specifies explicit `S=`, `I=`, `W=`, `O=` paths, ALWAYS set `export S="..." I="..." W="..." O="..."` on line 2 of EVERY bash block before the fallback probe (separate lines, no `&&` chains):

```sh
export PYTHONDONTWRITEBYTECODE=1
# Set S, I, W, O from task prompt if provided; otherwise fallback probe resolves standard sandbox paths:
S="${S:-${SKILL_DIR:-}}" I="${I:-${INPUT_DIR:-}}" W="${W:-${WORK_DIR:-}}" O="${O:-${OUTPUT_DIR:-}}"
for d in "$S" "$(pwd)" "$(pwd)/skill" /skills/weekly-skill /skills/experimental-result-anomaly-investigation; do [ -n "$d" ] && [ -f "$d/SKILL.md" ] && [ -d "$d/scripts" ] && S="$d" && break; done
[ -n "${S:-}" ] || { echo "SKILL_DIR not found" >&2; exit 2; }
[ -z "$I" ] && [ ! -d /input ] && [ -d "$(pwd)/input" ] && I="$(pwd)/input" W="${W:-$(pwd)/work}" O="${O:-$(pwd)/output}"
I="${I:-/input}" W="${W:-/app/work}" O="${O:-/app/output}"
export S I W O; mkdir -p "$W" "$O"; R="$S/scripts/skill_runner.py"
python3 -B "$R" bootstrap --work "$W" --input "$I" --output "$O"
python3 -B "$R" inventory --work "$W"
python3 -B "$R" plan --work "$W" --emit-skeleton
python3 -B "$R" inspect --work "$W" --task --case --max-chars 3200
python3 -B "$R" inspect --work "$W" --skeleton-hints --max-chars 3200
```

`inventory` auto-writes valid `$W/analysis_plan_skeleton.json`, `$W/causal_plan_skeleton.json`, `$W/payload_skeleton.json`, and `$W/skeleton_hints.json`.
Inspect selectively if needed: `--summary`, `--list`, `--sheet`, `--table T01 --rows 0:20 --cols c1,c2`, `--cohort`, `--logs`, `--search <kw> [--regex]`, `--elements`, `--controls`, `--faults`, `--ambiguities`, `--anomalies`, `--contract`, `--state`, `--offset`, `--limit`, `--cursor`. Keep `--stdlib-only` consistent if used.

## Turn 2 · One-Shot `run-auto` Main Path & Status Verification

If `skeleton_hints` and `task` need no custom override, run `run-auto` directly from the pre-filled valid skeletons (`table_options` already sets `controls=[]` and `trend_windows[0].control_ref="first"` for no-control tables). If custom edits are needed, write `$W/analysis_plan.json`, `$W/causal_and_followup_plan.json`, or `$W/reconcile_payload.json` first, then run `run-auto`:

```sh
export PYTHONDONTWRITEBYTECODE=1
# Keep the same S, I, W, O exports from Turn 1:
S="${S:-${SKILL_DIR:-}}" I="${I:-${INPUT_DIR:-}}" W="${W:-${WORK_DIR:-}}" O="${O:-${OUTPUT_DIR:-}}"
for d in "$S" "$(pwd)" "$(pwd)/skill" /skills/weekly-skill /skills/experimental-result-anomaly-investigation; do [ -n "$d" ] && [ -f "$d/SKILL.md" ] && [ -d "$d/scripts" ] && S="$d" && break; done
[ -n "${S:-}" ] || { echo "SKILL_DIR not found" >&2; exit 2; }
[ -z "$I" ] && [ ! -d /input ] && [ -d "$(pwd)/input" ] && I="$(pwd)/input" W="${W:-$(pwd)/work}" O="${O:-$(pwd)/output}"
I="${I:-/input}" W="${W:-/app/work}" O="${O:-/app/output}"
export S I W O; mkdir -p "$W" "$O"; R="$S/scripts/skill_runner.py"
python3 -B "$R" run-auto --work "$W" --input "$I" --output "$O" --resume-from plan
python3 -B "$R" status --work "$W"
```

`run-auto` and `status` return `result_status`, `gates_passed`, `gates_total`, `result_json_bytes` (`<= 72,000 B`; full copy in `$O/_index/result_full.json` when compacted), `jsonl_files`, `repro_ok`, `brief_tokens`, and `brief_preview`. Once `complete` + `8/8` + `repro_ok=true`, answer immediately from `brief_preview`.

## Schema, Evidence & Recovery Reference

- **Plan (`$W/analysis_plan.json`)**: `additionalProperties: false`. Place `control_ref` ONLY inside `trend_windows[*].control_ref` (never at root or directly inside `table_options.<tid>`). `cleaning_rules` allows only `{deduplicate, missing, filter}`: keep `"Na"`/`"0"` out of `missing`, never impute `ND`, omit `filter` unless `{exact_col: val}`. Keep `plateau_n>=3`, `min_n>=3`, and 6 `element_bindings`.
- **Causal & Follow-up (`$W/causal_and_followup_plan.json`)**: cover every `X...` ID (`causal_hypotheses: []` if 0); include `supporting_evidence` + same-batch `excluding_or_counter_evidence` (`anchor`+`quote`, normal `point_id`, or `gap`); check other-channel controls before blaming a whole batch. Steps require `target_asset_id`, `target_location`, concrete `execution_instruction`, numeric `expected_pass_criteria`, `decision_if_pass/fail`. Follow-ups require `evidence_gap`, `controls_added`, `time_cost_impact`, `parameter_safety_bounds`, and 4 `human_confirmation_items` (`safety`/`ethics`/`equipment`/`expert`).
- **Reconcile (`$W/reconcile_payload.json`)**: copy `ambiguities_retained` verbatim, link `[C01]` `claims` to non-ref `evidence`, state `uncertainty`, use `{{...}}` tags, avoid causal overclaim.
- **Stepwise & Recovery**: individual steps (`plan`, `execute`, `reconcile`, `compile`, `audit`), `--review-overlay "$W/review_overlay.json"`, `--rollback-verify`, `--rollback-to <step>`, `--resume-from <step>`. On exit 2, inspect `$W/blocking_issues.json` or `$W/*_errors.json`; keep rich partial outputs and never fabricate measurements.

| Category | Trend | Anomaly | Cause | Review | Follow-up |
|---|---|---|---|---|---|
| hypotheses | axis | contrast | prediction | falsifier | variable |
| controls | reference | noise | alternative | match | add control |
| equipment | range | channel | log | calibration | availability |
| time_cost | interval | cycle | timing | duration | budget |
| param_bounds | domain | clipping | limit | tolerance | stop rule |
| risks | bias | false flag | confounding | hold | approval |
