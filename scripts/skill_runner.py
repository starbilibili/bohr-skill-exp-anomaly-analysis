"""Single-entry CLI state machine for Experimental Result & Anomaly Investigation (Card A)."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from common import (
    BRIEF_MAX_CHARS,
    BRIEF_MAX_TOKENS,
    HARD_MAX_CHARS,
    HC_STEPS,
    ROOT,
    RULE,
    AccumulatedValidationError,
    ErrorAccumulator,
    StateManager,
    absolute,
    as_dict,
    as_list,
    as_str,
    bootstrap_outputs,
    chunks_path,
    compile_final_reply_brief,
    contract,
    digest,
    dump,
    estimate_tokens,
    evidence_map,
    lines,
    load,
    mkdir,
    now,
    paginate_items,
    read_trace,
    readable,
    require,
    separate,
    trace_path,
    validate_against_contract,
    write,
)
from harness_core.skill_runner import normalize_step_name

ENTRY = 'python3 -B "$S/scripts/skill_runner.py"'

STEP_FILES = {
    "bootstrap": ["partial_diagnostics.json"],
    "inventory": ["exp_inventory.json", "snapshot_manifest.json", "context_chunks.json", "data_inventory.json", "plan_skeleton.json", "analysis_plan_skeleton.json", "causal_plan_skeleton.json", "payload_skeleton.json", "skeleton_hints.json"],
    "plan": ["analysis_plan_lock.json", "trend_and_anomaly_frozen.json", "verified_exp_snippet.md", "row_accounting.json", "distribution_shifts.json", "assumptions.json", "plan_errors.json"],
    "execute": ["cause_lock.json", "causal_and_followup_frozen.json", "viz_audit.json", "rollback_verification.json", "payload_template.json", "execute_errors.json"],
    "reconcile": ["reconciled_exp_metrics.json", "reconcile_errors.json", "draft_scaffold.md"],
    "compile": ["candidate.json", "compile_inputs.json"],
    "audit": ["gate_report.json", "gate_state.json"],
}


def _merge_stage_errors(work: Path, acc: ErrorAccumulator, filename: str) -> None:
    p = work / filename
    if not p.is_file():
        return
    try:
        data = load(p)
    except Exception:
        return
    if not isinstance(data, dict):
        return
    if isinstance(data.get("error_details"), list):
        for item in data["error_details"]:
            acc.add(
                item.get("code", "STAGE_ERROR"),
                item.get("message", ""),
                path=item.get("path", "$"),
                fix_hint=item.get("fix_hint", ""),
            )
    else:
        for msg in as_list(data.get("blocking_issues")):
            acc.add("STAGE_BLOCKED", str(msg)[:300], fix_hint="Fix the reported blocker and resume from this step.")


def _run_script(ctx, name: str, argv: list, acc: ErrorAccumulator, err_file: str | None = None):
    clear_err = bool(err_file and err_file.endswith("_errors.json"))
    if clear_err:
        (ctx["w"] / err_file).unlink(missing_ok=True)
    (ctx["w"] / "blocking_issues.json").unlink(missing_ok=True)
    cmd = [sys.executable, "-B", str(SCRIPTS / (name + ".py")), *map(str, argv)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if proc.returncode == 0:
        if clear_err:
            (ctx["w"] / err_file).unlink(missing_ok=True)
    else:
        if err_file and (ctx["w"] / err_file).is_file():
            _merge_stage_errors(ctx["w"], acc, err_file)
        if not acc.has_errors:
            detail = (proc.stderr or proc.stdout).strip()
            acc.add(
                name.upper() + "_FAILED",
                detail[-600:] or f"{name} exited {proc.returncode}",
                path="$." + name,
                fix_hint="Inspect blocking_issues.json / stage error JSON in $W, fix blockers, and resume.",
            )
    return proc


def _resolve_ctx(args, need_io: bool = False) -> dict:
    w = absolute(args.work)
    mkdir(w)
    mgr = StateManager(w)
    st = mgr.load() if mgr.exists() else {}
    roots = load(w / "roots.json") if (w / "roots.json").is_file() else {}
    paths = st.get("paths") or {}

    raw_i = getattr(args, "input", None) or roots.get("I") or paths.get("input") or os.environ.get("I") or ""
    raw_o = getattr(args, "output", None) or roots.get("O") or paths.get("output") or os.environ.get("O") or ""
    if need_io and (not raw_i or not raw_o):
        raise ValueError("Both --input and --output are required (or initialize via bootstrap/inventory first).")

    i_dir = absolute(raw_i) if raw_i else None
    o_dir = absolute(raw_o) if raw_o else None
    if o_dir is not None:
        mkdir(o_dir)
    if i_dir is not None and o_dir is not None:
        separate(i_dir, w, o_dir)
        if not (w / "roots.json").is_file():
            write(w / "roots.json", {"I": str(i_dir), "W": str(w), "O": str(o_dir)})

    raw_case = getattr(args, "case", None)
    if raw_case:
        case_p = absolute(raw_case)
    elif i_dir and (i_dir / "case.json").is_file():
        case_p = i_dir / "case.json"
    else:
        case_p = None

    raw_task = getattr(args, "task", None)
    if raw_task:
        task_p = absolute(raw_task)
    elif i_dir and (i_dir / "task.md").is_file():
        task_p = i_dir / "task.md"
    else:
        task_p = None

    return {
        "w": w,
        "i": i_dir,
        "o": o_dir,
        "case": case_p,
        "task": task_p,
        "mgr": mgr,
    }


def _has_unknown_unit_ambiguity(t: dict) -> bool:
    profiles = t.get("profiles") or {}
    for c in t.get("columns") or []:
        if re.fullmatch(r"unit[s]?|uom|单位", c.lower().strip()):
            levels = [str(lv).strip().lower() for lv in (profiles.get(c) or {}).get("levels") or []]
            if any(lv in ("unknown", "unspecified", "?", "na", "n/a", "") for lv in levels):
                return True
    return False


def _infer_table_mapping(t: dict) -> tuple[dict, list, list, list, tuple[float, float]]:
    cols = t.get("columns") or []
    rows = t.get("rows") or []
    profiles = t.get("profiles") or {}
    dims = {}
    metrics = []
    controls = []
    unit_rules = []
    unit_col = None

    def _num_ratio(col_name: str) -> float:
        pr = profiles.get(col_name) or {}
        non_miss = max(1, len(rows) - int(pr.get("missing", 0)))
        return float(pr.get("numeric", 0)) / non_miss

    for c in cols:
        cl = c.lower().strip()
        if re.fullmatch(r"unit[s]?|uom|单位", cl):
            unit_col = c
        elif "timepoint" not in dims and re.fullmatch(r"time|timepoint|minute|minutes|min|hour|hours|hr|day|days|cycle|cycles|x|t", cl):
            dims["timepoint"] = c
        elif "split" not in dims and re.fullmatch(r"split|fold", cl):
            dims["split"] = c
        elif "estimator" not in dims and re.fullmatch(r"estimator|method|model|algorithm", cl):
            dims["estimator"] = c
        elif "batch" not in dims and re.fullmatch(r"batch|run|lot|批次?", cl):
            dims["batch"] = c
        elif "channel" not in dims and re.fullmatch(r"channel|ch|通道", cl):
            dims["channel"] = c
        elif "well" not in dims and re.fullmatch(r"well|plate_well|孔位?", cl):
            dims["well"] = c
        elif "control_replicate" not in dims and re.fullmatch(r"(?:control_)?replicate|rep[s]?|重复", cl):
            dims["control_replicate"] = c
        elif "sample" not in dims and re.fullmatch(r"sample|sample_id|specimen|subject|id|样本|样品", cl):
            dims["sample"] = c
        elif re.fullmatch(r"control|group|role|对照", cl):
            has_ctrl_label = any(
                re.search(r"(?i)control|blank|positive|negative|treat|case|ctrl|对照|空白|样本", str(r.get(c, "")).strip())
                for r in rows
            )
            if has_ctrl_label or _num_ratio(c) < 0.5:
                kname = "group" if "group" not in dims else ("control" if "control" not in dims else c)
                dims[kname] = c
                seen_ctrl = set()
                for r in rows:
                    val = str(r.get(c, "")).strip()
                    if re.search(r"(?i)control|blank|positive|negative|对照|空白", val) and val not in seen_ctrl:
                        seen_ctrl.add(val)
                        controls.append({kname: val})

    if "timepoint" not in dims and "split" not in dims:
        for c in cols:
            if c not in dims.values() and c != unit_col:
                pr = profiles.get(c) or {}
                if pr.get("numeric", 0) > 0 and not pr.get("mixed"):
                    dims["timepoint"] = c
                    break

    mapped_cols = set(dims.values())
    if unit_col:
        mapped_cols.add(unit_col)
    for c in cols:
        if c in mapped_cols:
            continue
        pr = profiles.get(c) or {}
        if pr.get("numeric", 0) > 0:
            metrics.append(c)
    if not metrics:
        for c in cols:
            if c not in mapped_cols:
                metrics.append(c)
                break
    if not metrics and "timepoint" in dims and len(cols) >= 2:
        for c in cols:
            if c != unit_col and (profiles.get(c) or {}).get("numeric", 0) > 0:
                metrics.append(c)
                break

    if unit_col:
        levels = [lv for lv in ((profiles.get(unit_col) or {}).get("levels") or []) if str(lv).strip().lower() not in ("unknown", "unspecified", "?", "")]
        if len(levels) > 1:
            target_u = levels[-1]
            for fam_units in RULE.get("units", {}).values():
                hits = [u for u in levels if u in fam_units]
                if hits:
                    target_u = hits[-1]
                    break
            for m in metrics:
                unit_rules.append({"column": m, "unit_col": unit_col, "to": target_u})

    x_col = dims.get("timepoint") or dims.get("split")
    x_vals = []
    if x_col:
        for r in rows:
            raw = re.sub(r"(?i)^(?:split|fold|cycle|s)[ _-]*(?=\d)", "", str(r.get(x_col, "")).strip())
            raw = re.sub(r"(?i)\s*min$", "", raw)
            try:
                x_vals.append(float(raw))
            except ValueError:
                pass
    x_win = (min(x_vals), max(x_vals)) if x_vals else [1, max(2, len(rows))]
    x_win = [int(v) if float(v).is_integer() else v for v in x_win]
    return dims, metrics, controls, unit_rules, x_win


def _build_skeletons(ctx: dict) -> dict:
    work = ctx["w"]
    inv = load(work / "exp_inventory.json")
    case_obj = load(ctx["case"]) if ctx["case"] and ctx["case"].is_file() else {}
    schema, _ = contract(case_obj)
    tables = inv.get("tables") or []
    elements = inv.get("elements") or {}
    element_bindings = {k: (v[0] if v else "missing") for k, v in elements.items()}

    cohorts = inv.get("trace_cohorts") or []
    cohort_tids = {tid for c in cohorts for tid in c.get("table_ids", [])}
    non_cohort = [t for t in tables if t["table_id"] not in cohort_tids]
    clean_tables = [t for t in non_cohort if not _has_unknown_unit_ambiguity(t)]
    selected_tables = clean_tables if clean_tables else non_cohort
    selected_tables_sorted = sorted(
        selected_tables,
        key=lambda t: (
            0 if any(re.fullmatch(r"(?i)control|group|role|对照", c) for c in t.get("columns") or []) else 1,
            -int(t.get("n") or 0),
            t.get("table_id", ""),
        ),
    )
    primary = selected_tables_sorted[0] if selected_tables_sorted else (tables[0] if tables else {})
    dims0, metrics0, ctrls0, units0, win0 = _infer_table_mapping(primary) if primary else ({}, [], [], [], [0, 10])

    target_assets = [t["table_id"] for t in selected_tables]
    trace_cohort_ids = [c["cohort_id"] for c in cohorts]
    if not target_assets and not trace_cohort_ids and tables:
        target_assets = [tables[0]["table_id"]]

    all_controls = list(ctrls0)
    table_options = {}
    for t in selected_tables:
        if primary and t["table_id"] == primary.get("table_id"):
            continue
        d, m, c_list, u_list, t_win = _infer_table_mapping(t)
        if d != dims0 or m != metrics0 or u_list != units0 or c_list != ctrls0:
            opts = {}
            if d != dims0 and d:
                opts["dimension_cols"] = d
                opts["baseline_by"] = [k for k in ("timepoint", "group", "batch", "estimator") if k in d]
                opts["series_by"] = [k for k in ("group", "batch", "estimator") if k in d]
            if m != metrics0 and m:
                opts["metric_cols"] = m
            if u_list != units0:
                opts["unit_rules"] = u_list
            if c_list != ctrls0:
                opts["controls"] = c_list
                opts["trend_windows"] = [{"window": t_win, "control_ref": "control" if c_list else "first", "fitting_method": "OLS"}]
            if opts:
                table_options[t["table_id"]] = opts

    baseline_by = [k for k in ("timepoint", "group", "batch", "estimator") if k in dims0]
    series_by = [k for k in ("group", "batch", "estimator") if k in dims0]

    analysis_skel = {
        "target_assets": target_assets,
        "trace_cohorts": trace_cohort_ids,
        "dimension_cols": dims0,
        "metric_cols": metrics0,
        "controls": all_controls,
        "cleaning_rules": {"deduplicate": False, "missing": ["ND"]},
        "trend_windows": [
            {
                "window": win0,
                "control_ref": "control" if all_controls else "first",
                "fitting_method": "hinge",
            }
        ],
        "anomaly_thresholds": {
            "mod_z": RULE["thresholds"]["mod_z"],
            "control_z": RULE["thresholds"]["control_z"],
            "iqr": RULE["thresholds"]["iqr"],
            "min_n": RULE["thresholds"]["min_n"],
            "min_delta": RULE["thresholds"]["min_delta"],
            "plateau_n": RULE["thresholds"]["plateau_n"],
            "rationale": "Default robust MAD/IQR/control-Z screening thresholds from rules config.",
        },
        "element_bindings": element_bindings,
        "unit_rules": units0,
        "table_options": table_options,
        "baseline_by": baseline_by,
        "series_by": series_by,
    }
    write(work / "analysis_plan_skeleton.json", analysis_skel)
    write(work / "plan_skeleton.json", analysis_skel)

    causal_skel = _build_causal_skeleton(work, inv)
    write(work / "causal_plan_skeleton.json", causal_skel)

    payload_skel = _build_payload_skeleton(work, inv, schema)
    write(work / "payload_skeleton.json", payload_skel)

    required_fields = set()
    from common import schema_choices
    for grp in schema_choices(schema, schema):
        for s in grp:
            required_fields.update(s.get("required") or [])

    hints = {
        "case_id": inv.get("case_id"),
        "workflow": {
            "1_plan": "Copy/edit pre-filled analysis_plan_skeleton.json -> $W/analysis_plan.json; run plan (also refreshes causal_plan_skeleton.json).",
            "2_execute": "Edit post-plan causal_plan_skeleton.json -> $W/causal_and_followup_plan.json; run execute (also refreshes payload_template.json).",
            "3_finish": "Edit payload_template.json -> $W/reconcile_payload.json (copy ambiguities_retained verbatim); run reconcile -> compile -> audit.",
        },
        "schema_rules": {
            "analysis_plan_skeleton_valid": True,
            "control_ref": "ONLY inside trend_windows[*].control_ref (NEVER at root or directly under table_options.<tid>; additionalProperties=false).",
            "cleaning_rules": "Keys {deduplicate, missing, filter} only; keep Na/0 out of missing; filter is {exact_col: keep_val} (never filter.exclude_missing).",
        },
        "tables": [
            {
                "table_id": t.get("table_id"),
                "asset_id": t.get("asset_id"),
                "source": t.get("source"),
                "sheet": t.get("sheet"),
                "n": t.get("n"),
                "columns": t.get("columns", []),
                "has_controls": bool(
                    (table_options.get(t.get("table_id"), {}).get("controls") if t.get("table_id") in table_options else all_controls)
                ),
                "sodium_na_cols": [c for c, pr in (t.get("profiles") or {}).items() if pr.get("sodium")],
                "mixed_unit_cols": [c for c, pr in (t.get("profiles") or {}).items() if re.search(r"unit|单位", c, re.I) and len(pr.get("levels") or []) > 1],
            }
            for t in tables
        ],
        "elements": elements,
        "ambiguities_retained": inv.get("ambiguities_retained") or [],
        "parameter_ranges": inv.get("parameter_ranges") or {},
        "required_contract_fields": sorted(required_fields),
        "plan_files": {
            "analysis_plan": "analysis_plan_skeleton.json",
            "causal_plan": "causal_plan_skeleton.json",
            "reconcile_payload": "payload_skeleton.json",
        },
    }
    write(work / "skeleton_hints.json", hints)
    return {
        "skeleton_written": True,
        "analysis_plan_skeleton": "analysis_plan_skeleton.json",
        "causal_plan_skeleton": "causal_plan_skeleton.json",
        "payload_skeleton": "payload_skeleton.json",
        "hints_path": "skeleton_hints.json",
        "tables": [t.get("table_id") for t in tables],
    }


def _first_valid_evidence(work: Path, inv: dict) -> dict:
    ev_map = evidence_map(work)
    for anc, ch in ev_map.items():
        for ln in str(ch.get("text", "")).splitlines():
            s = ln.strip()
            if len(s) >= 4:
                return {"anchor": anc, "quote": s[:120]}
    for t in inv.get("tables") or []:
        if t.get("rows") and t.get("columns"):
            c0 = t["columns"][0]
            val = str(t["rows"][0].get(c0, "")).strip()
            if val:
                return {"anchor": f"{t['table_id']}:r{t['first_row']}:{c0}", "quote": val}
    return {"anchor": "missing", "quote": "no_evidence"}


def _build_causal_skeleton(work: Path, inv: dict) -> dict:
    frozen_p = work / "trend_and_anomaly_frozen.json"
    frozen = load(frozen_p) if frozen_p.is_file() else {}
    anomalies = frozen.get("anomalies") or []
    tables = inv.get("tables") or []
    t0 = tables[0] if tables else {}
    aid0 = t0.get("asset_id") or (inv.get("assets") or [{}])[0].get("asset_id", "A001")
    col0 = (t0.get("columns") or ["signal"])[-1]
    loc0 = f"{t0.get('sheet', 's01')} {col0}"
    pranges = inv.get("parameter_ranges") or {}
    bounds = dict(pranges) if pranges else "hold_pending_confirmation"
    sample_ev = _first_valid_evidence(work, inv)

    causes = []
    steps = []
    follow = []
    if anomalies:
        a0 = anomalies[0]
        a_ids = [a["anomaly_id"] for a in anomalies]
        ranked_anoms = sorted(
            anomalies,
            key=lambda a: (
                -abs(float(a.get("modified_z") if a.get("modified_z") is not None else (a.get("control_z") or 0.0))),
                -abs(float(a.get("deviation") or 0.0)),
                a.get("point_id", ""),
            ),
        )
        sup_ev = [{"point_id": a["point_id"]} for a in ranked_anoms[:16]]
        cnt_ev = [{"gap": "缺少独立设备校准日志，尚待复核对照通道"}]
        t_tables = {a.get("table_id") for a in anomalies if a.get("table_id")}
        t_batches = {(a.get("dimensions") or {}).get("batch") for a in anomalies if (a.get("dimensions") or {}).get("batch")}
        a0_dims = a0.get("dimensions") or {}
        best_ctrl = None
        for b in frozen.get("baseline_noise_assessment") or []:
            if not (b.get("control") and b.get("status") == "normal_baseline_fluctuation"):
                continue
            b_tid = b.get("table_id")
            b_dims = b.get("dimensions") or {}
            b_batch = b_dims.get("batch")
            if t_tables and b_tid and b_tid not in t_tables:
                continue
            if t_batches and b_batch and b_batch not in t_batches:
                continue
            if best_ctrl is None:
                best_ctrl = b["point_id"]
            if b_batch == a0_dims.get("batch") and b_dims.get("channel") != a0_dims.get("channel"):
                best_ctrl = b["point_id"]
                if b.get("x") == a0.get("x"):
                    break
        if best_ctrl:
            cnt_ev.append({"point_id": best_ctrl})
        causes.append({
            "id": "H1",
            "hypothesis": "局部异常可能与通道或孔位条件波动有关，尚不能排除混杂因素",
            "target_anomaly_ids": a_ids,
            "supporting_evidence": sup_ev,
            "excluding_or_counter_evidence": cnt_ev,
        })
        cause_id = "H1"
        t_match = next((t for t in tables if t.get("table_id") == a0.get("table_id")), t0)
        aid0 = t_match.get("asset_id", aid0)
        loc0 = f"{t_match.get('table_id', 'T01')} {t_match.get('sheet', 's01')} {a0.get('metric', col0)}"
        steps.append({
            "cause_id": cause_id,
            "target_asset_id": aid0,
            "target_location": loc0,
            "execution_instruction": f"按原位条件复核 {loc0} 与同批正常对照通道的读数差异",
            "expected_pass_criteria": "|modified Z| <= 3.5 且同批对照维持正常基线",
            "decision_if_pass": "降级为单次局部扰动并继续监测",
            "decision_if_fail": "冻结受影响样本结论并核查仪器日志与试剂批号",
        })
        follow.append({
            "cause_id": cause_id,
            "evidence_gap": "缺少独立仪器日志与盲法交叉孔位复测",
            "controls_added": ["同批交叉孔位阳性/阴性对照"],
            "time_cost_impact": {"time": "预计增加 1 个复核周期，待排期", "cost": "增补对照耗材，待审批"},
            "parameter_safety_bounds": bounds,
            "human_confirmation_items": {
                "safety": "待 EHS 安全确认",
                "equipment": "待设备校准状态确认",
                "ethics": "待适用范围确认",
                "expert": "待实验负责人复核",
            },
        })
    else:
        steps.append({
            "cause_id": "H0",
            "target_asset_id": aid0,
            "target_location": loc0,
            "execution_instruction": f"核对 {loc0} 与匹配对照的基线稳定性与重复一致性",
            "expected_pass_criteria": "|modified Z| <= 3.5 且各组重复数 >= 3",
            "decision_if_pass": "维持基线稳定判定，按常规周期监测",
            "decision_if_fail": "升级复核原始曲线与仪器日志",
        })
        follow.append({
            "cause_id": "H0",
            "evidence_gap": "当前未检出异常，仍缺独立重复批次外部验证",
            "controls_added": ["常规基线匹配对照"],
            "time_cost_impact": {"time": "常规复核 1 个周期", "cost": "无新增耗材"},
            "parameter_safety_bounds": bounds,
            "human_confirmation_items": {
                "safety": "待安全确认",
                "equipment": "待校准确认",
                "ethics": "待适用性确认",
                "expert": "待专家复核",
            },
        })
    return {
        "causal_hypotheses": causes,
        "verification_steps": steps,
        "followup_experiments": follow,
    }


def _pick_nonref_evidence_list(work: Path, inv: dict, limit: int = 3) -> list[dict]:
    ev_map = evidence_map(work)
    picked = []
    seen_q = set()
    for anc, ch in ev_map.items():
        if ch.get("in_references"):
            continue
        for ln in str(ch.get("text", "")).splitlines():
            s = ln.strip()
            if len(s) >= 6 and s not in seen_q:
                seen_q.add(s)
                picked.append({"anchor": anc, "quote": s[:120]})
                break
        if len(picked) >= limit:
            return picked
    for t in inv.get("tables") or []:
        if t.get("rows") and t.get("columns"):
            c0 = t["columns"][-1]
            val = str(t["rows"][0].get(c0, "")).strip()
            if val:
                picked.append({"anchor": f"{t['table_id']}:r{t['first_row']}:{c0}", "quote": val})
                if len(picked) >= limit:
                    return picked
    return picked or ([{"anchor": "missing", "quote": "no_evidence"}])


def _build_payload_skeleton(work: Path, inv: dict, schema: dict) -> dict:
    ev_list = _pick_nonref_evidence_list(work, inv, limit=3)
    ev0 = ev_list[0]
    ev1 = ev_list[1] if len(ev_list) > 1 else ev0
    ev2 = ev_list[2] if len(ev_list) > 2 else ev0
    frozen_p = work / "trend_and_anomaly_frozen.json"
    frozen = load(frozen_p) if frozen_p.is_file() else {}
    trends = frozen.get("result_trends") or []
    anoms = frozen.get("anomalies") or []
    claims = []
    c1_parts = ["保留 {{summary.kept}} 行（输入 {{summary.input_rows}} 行，缺失排除 {{summary.missing_excluded}} 行，无效隔离 {{summary.invalid_quarantined}} 行），拟合 {{summary.curves}} 条曲线，筛查出 {{summary.anomalies}} 个异常点"]
    if trends:
        tr0 = trends[0] if isinstance(trends[0], dict) else {}
        sub_p = ["主曲线斜率 {{result_trends.0.slope}}"]
        if tr0.get("r2") is not None:
            sub_p.append("R²={{result_trends.0.r2}}")
        if tr0.get("control_delta") is not None:
            sub_p.append("对照差值={{result_trends.0.control_delta}}")
        c1_parts.append("（".join([sub_p[0], "，".join(sub_p[1:]) + "）"]) if len(sub_p) > 1 else sub_p[0])
    claims.append({
        "id": "C01",
        "text": "；".join(c1_parts) + "。",
        "evidence": [ev0] if ev0["anchor"] != "missing" else [],
    })
    if anoms:
        claims.append({
            "id": "C02",
            "text": "首异常点读数为 {{anomalies.0.value}}（偏差 {{anomalies.0.deviation}}，Modified Z={{anomalies.0.modified_z}}），仍需核对同批正常对照通道。",
            "evidence": [ev1] if ev1["anchor"] != "missing" else [],
        })
    claims.append({
        "id": "C03",
        "text": "候选归因排序与复核步骤均已绑定安全界限及正反决策分支，相关统计偏离不构成因果证明，仍待独立实验复核。",
        "evidence": [ev2] if ev2["anchor"] != "missing" else [],
    })
    return {
        "claims": claims,
        "uncertainty": list(inv.get("blocking_issues") or []) + ["筛查阈值仅反映统计偏离，不证明因果机制，仍待独立实验复核。"],
        "ambiguities_retained": list(inv.get("ambiguities_retained") or []),
        "contract_values": {},
    }


def do_bootstrap(ctx: dict, args) -> tuple[ErrorAccumulator, dict]:
    acc = ErrorAccumulator("bootstrap")
    work, out = ctx["w"], ctx["o"]
    if out is None:
        acc.add("OUTPUT_MISSING", "Missing --output directory for bootstrap.", path="$.output")
        return acc, {"step": "bootstrap"}
    case_obj = load(ctx["case"]) if ctx["case"] and ctx["case"].is_file() else {}
    schema, _ = contract(case_obj)
    case_id = case_obj.get("case_id", "unassigned")
    ctx["mgr"].init_or_load(skill_dir=ROOT, input_dir=ctx["i"], output_dir=out, case_id=case_id)
    next_cmd = f"{ENTRY} inventory --work \"$W\" --input \"$I\" --output \"$O\" --bootstrap"

    inv_stub = {"case_id": case_id, "assets": [], "tables": []}
    bootstrap_outputs(
        work,
        out,
        inv_stub,
        schema,
        current_step="bootstrap",
        next_cmd=next_cmd,
    )
    if not trace_path(work).exists():
        write(work / "tool_trace.json", [])
    if not (out / "tool_trace.json").exists():
        write(out / "tool_trace.json", read_trace(work))
    ctx["mgr"].record_step_ok("bootstrap", artifacts={"result": "result.json"}, next_cmd=next_cmd, status="bootstrapped", case_id=case_id)
    return acc, {"step": "bootstrap", "case_id": case_id, "next_cmd": next_cmd}


def do_inventory(ctx: dict, args) -> tuple[ErrorAccumulator, dict]:
    acc = ErrorAccumulator("inventory")
    work, out = ctx["w"], ctx["o"]
    if ctx["i"] is None or out is None:
        acc.add("IO_REQUIRED", "inventory requires --input and --output.", path="$.paths")
        return acc, {"step": "inventory"}
    if getattr(args, "bootstrap", False) or not (out / "result.json").exists():
        bacc, _ = do_bootstrap(ctx, args)
        acc.merge(bacc)
        if acc.has_errors:
            return acc, {"step": "inventory"}
    case_p = ctx["case"] or (ctx["i"] / "case.json")
    argv = ["--input", ctx["i"], "--work", work, "--output", out, "--case", case_p]
    if ctx["task"] and ctx["task"].is_file():
        argv += ["--task", ctx["task"]]
    if getattr(args, "exclude", None):
        argv += ["--exclude", *args.exclude]
    if getattr(args, "stdlib_only", False):
        argv.append("--stdlib-only")
    _run_script(ctx, "exp_result_inventory", argv, acc)
    if acc.has_errors:
        return acc, {"step": "inventory"}

    inv = load(work / "exp_inventory.json")
    data_inv = {
        "case_id": inv["case_id"],
        "assets": inv["assets"],
        "tables": [{k: v for k, v in t.items() if k != "rows"} for t in inv.get("tables", [])],
        "trace_cohorts": inv.get("trace_cohorts", []),
        "elements": inv.get("elements", {}),
        "ambiguities_retained": inv.get("ambiguities_retained", []),
        "blocking_issues": inv.get("blocking_issues", []),
    }
    write(work / "data_inventory.json", data_inv)
    if not (work / "analysis_plan_skeleton.json").is_file():
        _build_skeletons(ctx)
    if not (work / "candidate.json").exists():
        brief = compile_final_reply_brief(
            status="partial",
            deliverables=["result.json", "partial_diagnostics.json"],
            findings=[
                f"已完成盘点（case_id={inv.get('case_id')}），共 {len(inv.get('assets', []))} 个资产与 {len(inv.get('tables', []))} 张数据表。",
                "阶段性占位结果已落盘，待规划与执行步骤补齐趋势、异常与复核指标。",
            ],
            warnings_or_gaps=list(inv.get("blocking_issues") or []) + ["仅完成盘点阶段，尚未执行趋势与异常归因计算。"],
            next_cmd=f"{ENTRY} plan --work \"$W\" --emit-skeleton",
        )
        write(out / "final_reply_brief.md", brief)
    next_cmd = f"{ENTRY} plan --work \"$W\" --emit-skeleton"
    ctx["mgr"].record_step_ok("inventory", artifacts={"inventory": "exp_inventory.json"}, next_cmd=next_cmd, case_id=inv.get("case_id"))
    return acc, {
        "step": "inventory",
        "case_id": inv.get("case_id"),
        "assets": len(inv.get("assets", [])),
        "tables": len(inv.get("tables", [])),
        "blocking_issues": len(inv.get("blocking_issues", [])),
        "next_cmd": next_cmd,
    }


def do_inspect(ctx: dict, args) -> dict:
    work = ctx["w"]
    cap = min(HARD_MAX_CHARS, max(128, int(args.max_chars)))
    base = f"{ENTRY} inspect --work \"$W\""

    if args.state:
        st = ctx["mgr"].load() if ctx["mgr"].exists() else {"status": "uninitialized"}
        return paginate_items([st], offset=args.offset, limit=args.limit, max_chars=cap, cursor=args.cursor, cmd_prefix=base + " --state")
    if args.task and args.case:
        txt = ctx["task"].read_text("utf-8-sig") if ctx["task"] and ctx["task"].is_file() else ""
        case_obj = load(ctx["case"]) if ctx["case"] and ctx["case"].is_file() else {}
        sch, notes = contract(case_obj)
        return paginate_items(
            [{"case_id": case_obj.get("case_id"), "task_lines": txt.splitlines(), "schema": sch, "notes": notes}],
            offset=args.offset, limit=args.limit, max_chars=cap, cursor=args.cursor, cmd_prefix=base + " --task --case",
        )
    if args.case:
        case_obj = load(ctx["case"]) if ctx["case"] and ctx["case"].is_file() else {}
        return paginate_items([case_obj], offset=args.offset, limit=args.limit, max_chars=cap, cursor=args.cursor, cmd_prefix=base + " --case")
    if args.contract:
        case_obj = load(ctx["case"]) if ctx["case"] and ctx["case"].is_file() else {}
        sch, notes = contract(case_obj)
        return paginate_items([{"schema": sch, "notes": notes}], offset=args.offset, limit=args.limit, max_chars=cap, cursor=args.cursor, cmd_prefix=base + " --contract")
    if args.task:
        txt = ctx["task"].read_text("utf-8-sig") if ctx["task"] and ctx["task"].is_file() else ""
        return paginate_items(txt.splitlines(), offset=args.offset, limit=args.limit, max_chars=cap, cursor=args.cursor, search=args.search, regex=args.regex, cmd_prefix=base + " --task")
    if args.skeleton_hints:
        hints = load(work / "skeleton_hints.json") if (work / "skeleton_hints.json").is_file() else {}
        if len(dump(hints)) <= max(256, cap - 400):
            return paginate_items([hints], offset=args.offset, limit=args.limit, max_chars=cap, cursor=args.cursor, cmd_prefix=base + " --skeleton-hints")
        sections = [{k: v} for k, v in hints.items()]
        return paginate_items(sections, offset=args.offset, limit=min(args.limit, 4), max_chars=cap, cursor=args.cursor, cmd_prefix=base + " --skeleton-hints")

    inv = load(work / "exp_inventory.json")
    ts = inv.get("tables") or []
    flag_used = "--list"
    if args.summary:
        flag_used = "--summary"
        rows = [{
            "case_id": inv.get("case_id"),
            "assets": len(inv.get("assets", [])),
            "tables": [{k: t.get(k) for k in ("table_id", "source", "sheet", "n", "columns")} for t in ts],
            "trace_cohorts": inv.get("trace_cohorts", []),
            "ambiguities_retained": inv.get("ambiguities_retained", []),
            "blocking_issues": inv.get("blocking_issues", []),
        }]
    elif args.logs:
        flag_used = "--logs"
        rows = [x for x in inv["assets"] if x["role"] == "device_or_script_log"]
    elif args.faults:
        flag_used = "--faults"
        rows = inv.get("blocking_issues", [])
    elif args.elements or args.controls:
        flag_used = "--controls" if args.controls else "--elements"
        rows = [{k: v} for k, v in inv["elements"].items() if not args.controls or k == "controls"]
    elif args.ambiguities:
        flag_used = "--ambiguities"
        rows = inv.get("ambiguities_retained", [])
    elif args.anomalies:
        flag_used = "--anomalies"
        rows = load(work / "trend_and_anomaly_frozen.json").get("anomalies", [])
    elif args.table:
        flag_used = f"--table {args.table}"
        t = next(t for t in ts if args.table == t["table_id"])
        rows = t["rows"][slice(*(int(x) if x else None for x in (args.rows or ":").split(":")))]
        if args.cols:
            cols_sel = args.cols.split(",")
            rows = [{k: r.get(k, "") for k in cols_sel} for r in rows]
    elif args.search:
        flag_used = f"--search {args.search}"
        rows = lines(chunks_path(work))
    else:
        ids = next((x["table_ids"] for x in inv.get("trace_cohorts", []) if x["cohort_id"] == args.cohort), [])
        rows = [
            {k: v for k, v in t.items() if k != "rows"}
            for t in ts
            if (not args.sheet or args.sheet in (t["sheet"], t["sheet_name"]))
            and (not args.cohort or t["table_id"] in ids)
        ]

    return paginate_items(
        rows,
        offset=args.offset,
        limit=args.limit,
        max_chars=cap,
        cursor=args.cursor,
        search=args.search,
        regex=args.regex,
        cmd_prefix=f"{base} {flag_used}",
    )


def do_plan(ctx: dict, args) -> tuple[ErrorAccumulator, dict]:
    acc = ErrorAccumulator("plan")
    work = ctx["w"]
    if getattr(args, "emit_skeleton", False):
        res = _build_skeletons(ctx)
        res["next_cmd"] = f"{ENTRY} plan --work \"$W\" --plan \"$W/analysis_plan.json\""
        return acc, res

    explicit_plan = getattr(args, "plan", None)
    plan_path = Path(explicit_plan) if explicit_plan else (work / "analysis_plan.json")
    if not explicit_plan and not plan_path.is_file():
        if not (work / "analysis_plan_skeleton.json").is_file() and (work / "exp_inventory.json").is_file():
            res = _build_skeletons(ctx)
            res["next_cmd"] = f"{ENTRY} plan --work \"$W\" --plan \"$W/analysis_plan.json\""
            return acc, res
        if (work / "analysis_plan_skeleton.json").is_file():
            plan_path = work / "analysis_plan_skeleton.json"
    if not plan_path.is_file() and getattr(args, "reuse_plan", False) and (work / "analysis_plan_skeleton.json").is_file():
        plan_path = work / "analysis_plan_skeleton.json"
    if not plan_path.is_file():
        acc.add("PLAN_MISSING", "Missing analysis_plan.json. Run plan --emit-skeleton first.", path="$.analysis_plan", fix_hint=f"Run: {ENTRY} plan --work \"$W\" --emit-skeleton")
        return acc, {"step": "plan"}

    argv = ["--work", work, "--plan", plan_path]
    if getattr(args, "stdlib_only", False):
        argv.append("--stdlib-only")
    _run_script(ctx, "trend_and_anomaly_engine", argv, acc, err_file="plan_errors.json")
    if acc.has_errors:
        return acc, {"step": "plan"}

    inv = load(work / "exp_inventory.json")
    causal_skel = _build_causal_skeleton(work, inv)
    write(work / "causal_plan_skeleton.json", causal_skel)
    case_obj = load(ctx["case"]) if ctx["case"] and ctx["case"].is_file() else {}
    schema_p, _ = contract(case_obj)
    write(work / "payload_template.json", _build_payload_skeleton(work, inv, schema_p))
    f = load(work / "trend_and_anomaly_frozen.json")
    next_cmd = f"{ENTRY} execute --work \"$W\" --plan \"$W/causal_and_followup_plan.json\""
    ctx["mgr"].record_step_ok(
        "plan",
        artifacts={
            "analysis_plan": str(plan_path.name),
            "frozen": "trend_and_anomaly_frozen.json",
            "causal_skeleton": "causal_plan_skeleton.json",
        },
        next_cmd=next_cmd,
    )
    return acc, {
        "step": "plan",
        "summary": f.get("summary"),
        "anomalies": len(f.get("anomalies", [])),
        "causal_plan_skeleton": "causal_plan_skeleton.json",
        "next_cmd": next_cmd,
    }


def _clear_downstream(work: Path, from_step: str) -> None:
    idx = HC_STEPS.index(from_step)
    for step in HC_STEPS[idx:]:
        for rel in STEP_FILES.get(step, []):
            p = work / rel
            if p.is_file():
                p.unlink()


def do_execute(ctx: dict, args) -> tuple[ErrorAccumulator, dict]:
    acc = ErrorAccumulator("execute")
    work, out = ctx["w"], ctx["o"]
    if getattr(args, "rollback_to", None):
        target = normalize_step_name(args.rollback_to)
        _clear_downstream(work, target)
        st = ctx["mgr"].rollback_to(target)
        return acc, {"step": "rollback", "rolled_back_to": target, "state": st}

    if getattr(args, "rollback_verify", False) and not getattr(args, "plan", None) and (work / "cause_lock.json").is_file():
        _run_script(ctx, "root_cause_and_followup_verifier", ["--work", work, "--rollback-verify"], acc, err_file="execute_errors.json")
        return acc, {"step": "execute", "rollback_only": True}

    if not (work / "trend_and_anomaly_frozen.json").is_file():
        ap = Path(args.analysis_plan) if getattr(args, "analysis_plan", None) else (work / "analysis_plan.json")
        if ap.is_file():
            pacc, _ = do_plan(ctx, argparse.Namespace(plan=str(ap), emit_skeleton=False, reuse_plan=False, stdlib_only=getattr(args, "stdlib_only", False)))
            acc.merge(pacc)
            if acc.has_errors:
                return acc, {"step": "execute"}

    cplan = Path(args.plan) if getattr(args, "plan", None) else (
        work / "causal_and_followup_plan.json"
        if (work / "causal_and_followup_plan.json").is_file()
        else work / "causal_plan_skeleton.json"
    )
    if not cplan.is_file():
        acc.add("CAUSAL_PLAN_MISSING", "Missing causal_and_followup_plan.json and causal_plan_skeleton.json.", path="$.causal_plan")
        return acc, {"step": "execute"}

    argv = ["--work", work, "--output", out, "--plan", cplan]
    if getattr(args, "review_overlay", None):
        argv += ["--review-overlay", args.review_overlay]
    if getattr(args, "stdlib_only", False):
        argv.append("--stdlib-only")
    _run_script(ctx, "root_cause_and_followup_verifier", argv, acc, err_file="execute_errors.json")
    if acc.has_errors:
        return acc, {"step": "execute"}

    _run_script(ctx, "root_cause_and_followup_verifier", ["--work", work, "--rollback-verify"], acc, err_file="execute_errors.json")
    if acc.has_errors:
        return acc, {"step": "execute"}

    inv = load(work / "exp_inventory.json")
    case_obj = load(ctx["case"]) if ctx["case"] and ctx["case"].is_file() else {}
    schema, _ = contract(case_obj)
    payload_tmpl = _build_payload_skeleton(work, inv, schema)
    write(work / "payload_template.json", payload_tmpl)

    caus = load(work / "causal_and_followup_frozen.json")
    next_cmd = f"{ENTRY} reconcile --work \"$W\" --scaffold-draft"
    ctx["mgr"].record_step_ok(
        "execute",
        artifacts={"causes": "causal_and_followup_frozen.json", "payload_template": "payload_template.json", "rollback": "rollback_verification.json"},
        next_cmd=next_cmd,
    )
    return acc, {
        "step": "execute",
        "causal_hypotheses": len(caus.get("causal_hypotheses", [])),
        "verification_steps": len(caus.get("verification_steps", [])),
        "payload_template": "payload_template.json",
        "next_cmd": next_cmd,
    }


def do_reconcile(ctx: dict, args) -> tuple[ErrorAccumulator, dict]:
    acc = ErrorAccumulator("reconcile")
    work = ctx["w"]
    payload = Path(args.payload) if getattr(args, "payload", None) else (
        work / "reconcile_payload.json"
        if (work / "reconcile_payload.json").is_file()
        else (work / "payload_template.json" if (work / "payload_template.json").is_file() else work / "payload_skeleton.json")
    )
    if getattr(args, "scaffold_draft", False):
        c_tags = ["C01"]
        if payload.is_file():
            try:
                c_tags = [c.get("id") for c in (load(payload).get("claims") or []) if isinstance(c, dict) and c.get("id")] or ["C01"]
            except Exception:
                pass
        lines_d = [
            "# 实验结果与异常复核分析综述",
            "",
            "- [C01] 清洗后保留 {{summary.kept}} / {{summary.input_rows}} 行（曲线 {{summary.curves}} 条，异常 {{summary.anomalies}} 点），结合对照与趋势斜率评估系统偏离。",
        ]
        if "C02" in c_tags:
            lines_d.append("- [C02] 局部异常偏离与同批正常对照通道已配对检验并排序，未作无依据删点或因果外推。")
        if "C03" in c_tags:
            lines_d.append("- [C03] 候选机制、复核指令、安全界限及待人工确认项已全量落盘，尚待独立盲法实验复核。")
        draft_txt = "\n".join(lines_d) + "\n"
        write(work / "draft_scaffold.md", draft_txt)
        if not (work / "draft.md").exists():
            write(work / "draft.md", draft_txt)
    if not payload.is_file():
        acc.add("PAYLOAD_MISSING", "Missing reconcile_payload.json and payload_template.json.", path="$.payload")
        return acc, {"step": "reconcile"}

    _run_script(ctx, "exp_reconciler", ["--work", work, "--payload", payload], acc, err_file="reconcile_errors.json")
    if acc.has_errors:
        return acc, {"step": "reconcile"}
    rec = load(work / "reconciled_exp_metrics.json")
    next_cmd = f"{ENTRY} compile --work \"$W\" --case \"$I/case.json\" --output \"$O\" --append-missing-claims"
    ctx["mgr"].record_step_ok("reconcile", artifacts={"reconciled": "reconciled_exp_metrics.json"}, next_cmd=next_cmd)
    return acc, {"step": "reconcile", "summary": rec.get("summary"), "next_cmd": next_cmd}


def do_compile(ctx: dict, args) -> tuple[ErrorAccumulator, dict]:
    acc = ErrorAccumulator("compile")
    work, out = ctx["w"], ctx["o"]
    case_p = ctx["case"] or (ctx["i"] / "case.json" if ctx["i"] else None)
    if not case_p or not case_p.is_file():
        acc.add("CASE_MISSING", "Missing --case path.", path="$.case")
        return acc, {"step": "compile"}
    argv = ["--work", work, "--case", case_p, "--output", out]
    draft = Path(args.draft_report) if getattr(args, "draft_report", None) else (work / "draft.md")
    if draft.is_file():
        argv += ["--draft-report", draft]
    if getattr(args, "append_missing_claims", False):
        argv.append("--append-missing-claims")
    if getattr(args, "projection", None):
        argv += ["--projection", args.projection]
    _run_script(ctx, "contract_compiler", argv, acc)
    if acc.has_errors:
        return acc, {"step": "compile"}
    next_cmd = f"{ENTRY} audit --work \"$W\" --output \"$O\""
    ctx["mgr"].record_step_ok("compile", artifacts={"candidate": "candidate.json"}, next_cmd=next_cmd)
    return acc, {"step": "compile", "pending_audit": True, "next_cmd": next_cmd}


def _collect_final_metrics(work: Path, out: Path | None, check_repro: bool = False) -> dict:
    res_p = (out / "result.json") if out else None
    res = load(res_p) if res_p and res_p.is_file() else {}
    res_bytes = res_p.stat().st_size if res_p and res_p.is_file() else 0
    brief_p = (out / "final_reply_brief.md") if out else None
    brief_txt = brief_p.read_text("utf-8") if brief_p and brief_p.is_file() else ""
    jsonl_files = sorted(
        ([str(p.relative_to(work)) for p in work.rglob("*.jsonl")] if work.is_dir() else [])
        + ([str(p.relative_to(out)) for p in out.rglob("*.jsonl")] if out and out.is_dir() else [])
    )
    repro_ok = None
    if check_repro and out and (out / "repro_exp_analysis.py").is_file():
        rp = subprocess.run([sys.executable, "-B", str(out / "repro_exp_analysis.py")], capture_output=True, text=True, timeout=60)
        repro_ok = rp.returncode == 0
    return {
        "result_status": res.get("status", "partial"),
        "result_json_bytes": res_bytes,
        "compacted_to_index": bool(out and (out / "_index/result_full.json").is_file()),
        "anomalies_count": len(res.get("anomalies") or []),
        "curves_count": len(res.get("result_trends") or []),
        "jsonl_files": jsonl_files,
        "brief_tokens": estimate_tokens(brief_txt),
        "brief_preview": brief_txt,
        "repro_ok": repro_ok,
    }


def do_audit(ctx: dict, args) -> tuple[ErrorAccumulator, dict]:
    acc = ErrorAccumulator("audit")
    work, out = ctx["w"], ctx["o"]
    argv = ["--work", work, "--output", out]
    if ctx["case"] and ctx["case"].is_file():
        argv += ["--case", ctx["case"]]
    _run_script(ctx, "consistency_auditor", argv, acc, err_file="gate_report.json")
    gate = load(work / "gate_report.json") if (work / "gate_report.json").is_file() else {}
    fm = _collect_final_metrics(work, out, check_repro=True)
    return acc, {
        "step": "audit",
        "gate_status": gate.get("status", "partial"),
        "gates_passed": gate.get("gates_passed", 0),
        "gates_total": gate.get("gates_total", 8),
        "result_status": fm["result_status"],
        "result_json_bytes": fm["result_json_bytes"],
        "compacted_to_index": fm["compacted_to_index"],
        "anomalies_count": fm["anomalies_count"],
        "curves_count": fm["curves_count"],
        "jsonl_files": fm["jsonl_files"],
        "brief_tokens": fm["brief_tokens"],
        "brief_preview": fm["brief_preview"],
        "repro_ok": bool(fm["repro_ok"]),
    }


def do_status(ctx: dict) -> dict:
    work, out = ctx["w"], ctx["o"]
    st = ctx["mgr"].load() if ctx["mgr"].exists() else {"status": "uninitialized"}
    diag = load(work / "partial_diagnostics.json") if (work / "partial_diagnostics.json").is_file() else {}
    gate = load(work / "gate_report.json") if (work / "gate_report.json").is_file() else {}
    fm = _collect_final_metrics(work, out, check_repro=(gate.get("status") == "complete"))
    payload = {
        "case_id": st.get("case_id") or diag.get("case_id"),
        "state_status": st.get("status"),
        "completed_steps": st.get("completed_steps", []),
        "failed_step": st.get("failed_step"),
        "diag_status": diag.get("status"),
        "gate_status": gate.get("status"),
        "gates_passed": gate.get("gates_passed"),
        "gates_total": gate.get("gates_total", 8),
        "result_status": fm["result_status"],
        "result_json_bytes": fm["result_json_bytes"],
        "compacted_to_index": fm["compacted_to_index"],
        "anomalies_count": fm["anomalies_count"],
        "curves_count": fm["curves_count"],
        "jsonl_files": fm["jsonl_files"],
        "brief_tokens": fm["brief_tokens"],
        "brief_preview": fm["brief_preview"],
        "repro_ok": fm["repro_ok"],
        "next_cmd": "" if gate.get("status") == "complete" else (st.get("next_cmd") or diag.get("next_cmd", "")),
        "blocking_issues": st.get("blocking_issues", []),
    }
    raw = json.dumps(payload, ensure_ascii=False, indent=2)
    if len(raw) >= HARD_MAX_CHARS:
        over = len(raw) - (HARD_MAX_CHARS - 32)
        bp = payload["brief_preview"]
        payload["brief_preview"] = bp[: max(0, len(bp) - over)] + "…"
    return payload


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Single-entry Card A skill runner for S22.")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add_common(sp, include_ct=True):
        sp.add_argument("--work", required=True, type=Path)
        sp.add_argument("--input", type=Path)
        sp.add_argument("--output", type=Path)
        if include_ct:
            sp.add_argument("--case", type=Path)
            sp.add_argument("--task", type=Path)

    add_common(sub.add_parser("bootstrap"))

    inv_p = sub.add_parser("inventory")
    add_common(inv_p)
    inv_p.add_argument("--bootstrap", action="store_true")
    inv_p.add_argument("--exclude", nargs="*")
    inv_p.add_argument("--stdlib-only", action="store_true")

    ins_p = sub.add_parser("inspect")
    add_common(ins_p, include_ct=False)
    for k in ("summary", "list", "logs", "faults", "controls", "ambiguities", "elements", "regex", "anomalies", "skeleton-hints", "contract", "state"):
        ins_p.add_argument("--" + k, action="store_true")
    ins_p.add_argument("--case", nargs="?", const="__FLAG__", default=None)
    ins_p.add_argument("--task", nargs="?", const="__FLAG__", default=None)
    for k in ("table", "rows", "sheet", "cols", "cohort", "search", "cursor"):
        ins_p.add_argument("--" + k)
    ins_p.add_argument("--offset", type=int, default=0)
    ins_p.add_argument("--limit", type=int, default=20)
    ins_p.add_argument("--max-chars", type=int, default=HARD_MAX_CHARS)

    plan_p = sub.add_parser("plan")
    add_common(plan_p)
    plan_p.add_argument("--emit-skeleton", action="store_true")
    plan_p.add_argument("--plan", type=Path)
    plan_p.add_argument("--reuse-plan", action="store_true")
    plan_p.add_argument("--stdlib-only", action="store_true")

    exe_p = sub.add_parser("execute")
    add_common(exe_p)
    exe_p.add_argument("--plan", type=Path)
    exe_p.add_argument("--analysis-plan", type=Path)
    exe_p.add_argument("--review-overlay", type=Path)
    exe_p.add_argument("--rollback-verify", action="store_true")
    exe_p.add_argument("--rollback-to")
    exe_p.add_argument("--stdlib-only", action="store_true")

    rec_p = sub.add_parser("reconcile")
    add_common(rec_p)
    rec_p.add_argument("--scaffold-draft", action="store_true")
    rec_p.add_argument("--payload", type=Path)

    cmp_p = sub.add_parser("compile")
    add_common(cmp_p)
    cmp_p.add_argument("--draft-report", type=Path)
    cmp_p.add_argument("--append-missing-claims", action="store_true")
    cmp_p.add_argument("--projection", type=Path)

    aud_p = sub.add_parser("audit")
    add_common(aud_p)

    st_p = sub.add_parser("status")
    add_common(st_p)

    ra_p = sub.add_parser("run-auto")
    add_common(ra_p)
    ra_p.add_argument("--analysis-plan", type=Path)
    ra_p.add_argument("--plan", type=Path)
    ra_p.add_argument("--payload", type=Path)
    ra_p.add_argument("--review-overlay", type=Path)
    ra_p.add_argument("--draft-report", type=Path)
    ra_p.add_argument("--projection", type=Path)
    ra_p.add_argument("--resume-from")
    ra_p.add_argument("--stdlib-only", action="store_true")

    pr_p = sub.add_parser("probe")
    add_common(pr_p)
    pr_p.add_argument("probe_cmd", nargs=argparse.REMAINDER)

    return p


def _handle_result(ctx: dict, step_name: str, acc: ErrorAccumulator, res: dict) -> int:
    if acc.has_errors:
        if ctx["mgr"].exists():
            ctx["mgr"].record_step_fail(step_name, acc, next_cmd=f"{ENTRY} {step_name} --work \"$W\"")
        write(ctx["w"] / "blocking_issues.json", acc.blocking_issues())
        write(ctx["w"] / f"{step_name}_errors.json", acc.to_dict())
        print(acc.to_bounded_text(HARD_MAX_CHARS), file=sys.stderr)
        return 2
    print(json.dumps(res, ensure_ascii=False, indent=2)[:HARD_MAX_CHARS - 1])
    return 0


def main(argv=None) -> int:
    p = build_parser()
    args = p.parse_args(argv)
    cmd = args.cmd
    # Handle --case / --task flags in inspect when passed without value
    if cmd == "inspect":
        args.case_flag = args.case == "__FLAG__"
        args.task_flag = args.task == "__FLAG__"
        if args.case_flag:
            args.case = None
        if args.task_flag:
            args.task = None
    try:
        ctx = _resolve_ctx(args, need_io=cmd in ("bootstrap", "inventory"))
    except Exception as exc:
        print(json.dumps({"blocking_issues": [str(exc)[:400]]}, ensure_ascii=False), file=sys.stderr)
        return 2

    if cmd == "bootstrap":
        acc, res = do_bootstrap(ctx, args)
        return _handle_result(ctx, "bootstrap", acc, res)
    if cmd == "inventory":
        acc, res = do_inventory(ctx, args)
        return _handle_result(ctx, "inventory", acc, res)
    if cmd == "inspect":
        if getattr(args, "case_flag", False):
            args.case = True
        if getattr(args, "task_flag", False):
            args.task = True
        page = do_inspect(ctx, args)
        out_txt = json.dumps(page, ensure_ascii=False, indent=2)
        if len(out_txt) > HARD_MAX_CHARS:
            slim = {k: v for k, v in page.items() if k != "rendered"}
            out_txt = json.dumps(slim, ensure_ascii=False, indent=2)
            if len(out_txt) > HARD_MAX_CHARS:
                out_txt = json.dumps(slim, ensure_ascii=False, separators=(",", ":"))
            if len(out_txt) > HARD_MAX_CHARS:
                slim["items"] = []
                slim["rendered"] = str(page.get("rendered", ""))[: max(0, HARD_MAX_CHARS - 320)]
                out_txt = json.dumps(slim, ensure_ascii=False, separators=(",", ":"))[:HARD_MAX_CHARS]
        print(out_txt)
        return 0
    if cmd == "plan":
        acc, res = do_plan(ctx, args)
        return _handle_result(ctx, "plan", acc, res)
    if cmd == "execute":
        acc, res = do_execute(ctx, args)
        return _handle_result(ctx, "execute", acc, res)
    if cmd == "reconcile":
        acc, res = do_reconcile(ctx, args)
        return _handle_result(ctx, "reconcile", acc, res)
    if cmd == "compile":
        acc, res = do_compile(ctx, args)
        return _handle_result(ctx, "compile", acc, res)
    if cmd == "audit":
        acc, res = do_audit(ctx, args)
        return _handle_result(ctx, "audit", acc, res)
    if cmd == "status":
        print(json.dumps(do_status(ctx), ensure_ascii=False, indent=2))
        return 0
    if cmd == "probe":
        probe_args = [x for x in (args.probe_cmd or []) if x != "--"]
        proc = subprocess.run([sys.executable, "-B", str(SCRIPTS / "tool_runner.py"), "--work", str(ctx["w"]), *probe_args], capture_output=True, text=True, timeout=30)
        if proc.returncode != 0:
            print((proc.stderr or proc.stdout)[:HARD_MAX_CHARS], file=sys.stderr)
            return 2
        print(proc.stdout[:HARD_MAX_CHARS - 1])
        return 0
    if cmd == "run-auto":
        st = ctx["mgr"].load() if ctx["mgr"].exists() else {}
        start_step = normalize_step_name(args.resume_from) if args.resume_from else None
        if start_step is None and st.get("completed_steps"):
            done = set(st["completed_steps"])
            start_step = next((s for s in HC_STEPS if s not in done), "audit")
        start_idx = HC_STEPS.index(start_step) if start_step else 0
        w = ctx["w"]

        def step_ran(s):
            return HC_STEPS.index(s) >= start_idx

        if step_ran("bootstrap"):
            acc, res = do_bootstrap(ctx, args)
            if acc.has_errors:
                return _handle_result(ctx, "bootstrap", acc, res)
        if step_ran("inventory"):
            acc, res = do_inventory(ctx, argparse.Namespace(bootstrap=not step_ran("bootstrap"), exclude=None, stdlib_only=args.stdlib_only))
            if acc.has_errors:
                return _handle_result(ctx, "inventory", acc, res)
        if step_ran("plan"):
            if not (w / "analysis_plan_skeleton.json").is_file():
                do_plan(ctx, argparse.Namespace(emit_skeleton=True, plan=None, reuse_plan=False, stdlib_only=args.stdlib_only))
            ap = args.analysis_plan or (w / "analysis_plan.json" if (w / "analysis_plan.json").is_file() else w / "analysis_plan_skeleton.json")
            acc, res = do_plan(ctx, argparse.Namespace(emit_skeleton=False, plan=ap, reuse_plan=True, stdlib_only=args.stdlib_only))
            if acc.has_errors:
                return _handle_result(ctx, "plan", acc, res)
        if step_ran("execute"):
            cp = args.plan or (w / "causal_and_followup_plan.json" if (w / "causal_and_followup_plan.json").is_file() else w / "causal_plan_skeleton.json")
            acc, res = do_execute(ctx, argparse.Namespace(rollback_to=None, rollback_verify=False, plan=cp, analysis_plan=args.analysis_plan, review_overlay=args.review_overlay, stdlib_only=args.stdlib_only))
            if acc.has_errors:
                return _handle_result(ctx, "execute", acc, res)
        if step_ran("reconcile"):
            pp = args.payload or (w / "reconcile_payload.json" if (w / "reconcile_payload.json").is_file() else w / "payload_template.json")
            acc, res = do_reconcile(ctx, argparse.Namespace(scaffold_draft=True, payload=pp))
            if acc.has_errors:
                return _handle_result(ctx, "reconcile", acc, res)
        if step_ran("compile"):
            acc, res = do_compile(ctx, argparse.Namespace(draft_report=args.draft_report, append_missing_claims=True, projection=args.projection))
            if acc.has_errors:
                return _handle_result(ctx, "compile", acc, res)
        if step_ran("audit"):
            acc, res = do_audit(ctx, args)
            return _handle_result(ctx, "audit", acc, res)
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
