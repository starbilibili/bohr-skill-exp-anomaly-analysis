---
name: experimental-result-anomaly-investigation
description: Interprets experimental measurements, quantifies trends, knees and plateaus, distinguishes baseline variation from localized anomalies, ranks hypotheses with counterevidence and prepares verification and follow-up plans across six evidence categories. Excludes wet-lab fabrication, unit fiat, or EHS/publication approval.
---

# Experimental Result & Anomaly Investigation

Use for measurements, curves, plate logs or tables.
Read $I read-only; write $W work, $O outputs.
Answer in task language; keep schema keys and order.
Never import, source or run input scripts.

## Guardrails & Budget

- Entry: python3 -B "$S/scripts/skill_runner.py"
- Cap: <=64 calls, 900s, <=4096 tok/turn, inspect <=3200.
- Never read $S/scripts/*.py, $S/schemas/*, $S/examples/*.
- Forbid cd, set -e, && chains, bare cat/head, heredocs.
- Write only {.json,.md,.csv} (0 .jsonl).
- Reply MUST use status brief_preview (<=400 tok).
- Export task S=, I=, W=, O= before fallback probe.

## Step 1 · Zero-Friction run-auto Primary Path

Probe POSIX ${S:-...} fallback, bootstrap, inventory,
skeletons, bounded inspect, then run run-auto:

```sh
export PYTHONDONTWRITEBYTECODE=1
S="${S:-${SKILL_DIR:-}}" I="${I:-${INPUT_DIR:-}}"
W="${W:-${WORK_DIR:-}}" O="${O:-${OUTPUT_DIR:-}}"
for d in "$S" "$(pwd)" "$(pwd)/skill" /skills/weekly-skill; do
  [ -n "$d" ] && [ -f "$d/SKILL.md" ] && S="$d" && break
done
[ -n "${S:-}" ] || { echo "SKILL_DIR not found" >&2; exit 2; }
[ -z "$I" ] && [ ! -d /input ] && [ -d "$(pwd)/input" ] &&   I="$(pwd)/input" W="${W:-$(pwd)/work}" O="${O:-$(pwd)/output}"
I="${I:-/input}" W="${W:-/app/work}" O="${O:-/app/output}"
export S I W O; mkdir -p "$W" "$O"
R="$S/scripts/skill_runner.py"
python3 -B "$R" bootstrap --work "$W" --input "$I" --output "$O"
python3 -B "$R" inventory --work "$W"
python3 -B "$R" plan --work "$W" --emit-skeleton
python3 -B "$R" inspect --work "$W" --task --case --max-chars 3200
python3 -B "$R" inspect --work "$W" --skeleton-hints --max-chars 3200
python3 -B "$R" run-auto --work "$W" --input "$I" --output "$O"   --resume-from plan
python3 -B "$R" status --work "$W"
```

Once status gives complete, 8/8, repro_ok=true,
jsonl_files=[], result_json_bytes<=72000, reply directly
from brief_preview.
Inspect selectively: --summary, --list, --sheet,
--table T01 --rows 0:20 --cols c1,c2, --cohort,
--logs, --elements, --controls, --faults, --ambiguities,
--anomalies, --contract, --state, --search kw.
Keep --stdlib-only consistent if PDF tools fail.

## Step 2 · Custom Plan & table_options

Edit $W/analysis_plan.json (0 placeholders) if custom
overrides are needed, then run-auto --resume-from plan:
- additionalProperties: false: put control_ref ONLY
  inside trend_windows[*].control_ref (never root or
  directly inside table_options.<tid>).
- target_assets: T../A..; trace_cohorts: COH..
- table_options.<tid>: heterogeneous or mixed-unit tables.
- dimension_cols:
  timepoint (abscissa or row order),
  split/estimator, batch, channel, well,
  sample, control_replicate, group.
- metric_cols: numeric measures (never map numeric
  control to group).
- cleaning_rules allows {deduplicate, missing, filter}:
  keep "Na" (sodium) and "0" out of missing;
  keep Stage I..III order;
  never impute ND/BLOD/SAT/OVER or merge replicates;
  filter is {exact_col: val}.
- controls: matching dicts ([] only if absent,
  with control_ref="first").
- unit_rules: {column, unit_col|from, to, delta}.
- Set baseline_by, series_by, trend_windows
  (OLS/hinge/Theil-Sen), anomaly_thresholds
  (plateau_n>=3, min_n>=3), 6 element_bindings.

## Step 3 · Statistical Routing & Causal Exclusion

- Trends: per-x median OLS (slope, 95% CI, RMSE, R2),
  Theil-Sen (<=120 pts), hinge (>=3+3, BIC gain >2),
  plateau (n>=4, |slope|<=0.01, CV<=0.025, drift<=0.03).
- Assumptions:
  Shapiro-Wilk (p<0.05 or n<8 -> Mann-Whitney/Wilcoxon);
  Levene (p<0.05 -> Welch/robust);
  paired vs independent; BH-FDR / Holm (p_adj).
- Batch & Controls:
  check batch_shift/ICC (baseline_by);
  do not treat shared-sample folds as independent;
  report control_dropout; degrade abstract_only
  without controls as partial.
- Anomalies:
  |modified_z|>3.5 (fallback 1.5*IQR, |control_z|>3),
  SAT/OVER, out_of_range; never discard rows without
  --review-overlay "$W/review_overlay.json".
- Causal & Follow-up ($W/causal_and_followup_plan.json):
  - Cover all X... IDs (causal_hypotheses: [] if 0).
  - Bind supporting_evidence + same-batch
    excluding_or_counter_evidence (anchor+quote,
    normal point_id, or explicit gap).
  - Check other-channel controls before blaming a batch.
  - Steps: target_asset_id, target_location, concrete
    execution_instruction, numeric expected_pass_criteria,
    decision_if_pass, decision_if_fail.
  - Follow-ups: evidence_gap, controls_added,
    time_cost_impact, parameter_safety_bounds (in
    parameter_ranges or "hold_pending_confirmation"),
    4 human_confirmation_items
    (safety, ethics, equipment, expert).

## Step 4 · Reconcile, Report & <= 72 KB Compaction

For bespoke prose write $W/reconcile_payload.json +
$W/draft.md, then run-auto --resume-from reconcile:
- Copy ambiguities_retained verbatim; keep non-empty
  uncertainty; put extra keys in contract_values.
- Link [C01]..[C0N] claims to non-ref anchor+quote;
  bind claim entities to evidence; use {{...}} tags;
  never overclaim causation.
- Report & brief must cite slope, R2, 95% CI, p_adj,
  top anomaly ID/modified_z, control_delta, batch/dropout,
  and verification step.
- Results >72,000 B auto-compact (<=72,000 B, 0 empty
  arrays), full copy in $O/_index/result_full.json.

## Evidence Matrix & 8-Case Boundary Recovery

| Category | Trend | Anomaly | Cause | Review | Follow-up |
|---|---|---|---|---|---|
| hypotheses | axis | contrast | prediction | falsifier | variable |
| controls | ref | noise | alternative | match | add ctrl |
| equipment | range | channel | log | calibrat. | avail. |
| time_cost | interval | cycle | timing | duration | budget |
| param_bounds | domain | clipping | limit | tolerance | stop rule |
| risks | bias | false flag | confound | hold | approval |

| Boundary | Recovery Action |
|---|---|
| Noise/wrong axis | Rematch baseline_by; check row IDs & table_options. |
| Unsupported cause | Add same-batch other-channel point_id or gap. |
| Vague criteria | Cite field/anchor + numeric pass criteria & branches. |
| Ambiguous unit | Isolate mixed-unit aux table; keep both, no fiat. |
| Empty / no ctrl | Keep exclusions, honest partial, halt causal. |
| Ties / Na / ord | Report low dispersion; keep "Na", Stage I..III. |
| Locked PDF/XLSX | Check backend issues, dates, --stdlib-only. |
| >72KB / exit 2 | Check blocking_issues.json; --rollback-to/--resume-from. |
