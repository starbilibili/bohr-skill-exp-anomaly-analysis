from exp_reconciler import *

RESULT_TRIGGER_BYTES = 72000
RESULT_TARGET_BYTES = 60000
RESULT_HARD_BYTES = 72000
INDEX_MAX_FILES = 200
INDEX_MAX_BYTES = 20 * 1024 * 1024

_CORE_KEEP_KEYS = {
    "case_id",
    "status",
    "summary",
    "conservation_summary",
    "anomalies",
    "causal_hypotheses",
    "verification_steps",
    "followup_experiments",
    "uncertainty",
    "change_records",
    "claims",
    "sources",
    "experiment_plan",
    "confirmation_items",
    "basis_and_risks",
    "result_trends",
    "baseline_noise_assessment",
    "element_refs",
    "ambiguities_retained",
    "resolved_conflicts",
}

REPORT = "exp_analysis_report.md"
BRIEF = "final_reply_brief.md"
TRACE = "tool_trace.json"

BRIEF_TOKEN = re.compile(r"[^\x00-\x7f]|[a-zA-Z0-9]{1,4}|[^\s\w]|\n")
# Keep complete numbers (including exponents) and English words at the cutoff.
BRIEF_UNIT = re.compile(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?|[A-Za-z]+|.", re.S)


def brief_fits(text):
    return bool(text.strip()) and len(text) <= 2500 and len(BRIEF_TOKEN.findall(text)) <= 400


def _fmt_inline(v):
    if isinstance(v, dict):
        return ", ".join(f"{k}={_fmt_inline(val)}" for k, val in sorted(v.items()))
    if isinstance(v, list):
        return ", ".join(_fmt_inline(x) for x in v)
    return str(v)


def ev_anchors(ev):
    out = []
    if ev.get("anchor"):
        out.append(ev["anchor"])
    if ev.get("source_anchor") and ev.get("source_anchor") not in out:
        out.append(ev["source_anchor"])
    for a in as_list(ev.get("anchors")):
        if a and a not in out:
            out.append(a)
    for a in as_dict(ev.get("anchor_quotes")):
        if a and a not in out:
            out.append(a)
    return out


def ev_quotes_text(ev):
    if ev.get("quote"):
        return str(ev["quote"]).replace("\n", " ")
    if ev.get("quotes"):
        return " || ".join(str(x).replace("\n", " ") for x in as_list(ev.get("quotes")))
    if ev.get("anchor_quotes"):
        return " || ".join(f"{a}: {str(q).replace(chr(10), chr(32))}" for a, q in as_dict(ev.get("anchor_quotes")).items())
    return ""


def _fmt_brief_num(v, digits=4):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return str(v)
    if float(v).is_integer() and abs(v) < 1e9:
        return str(int(v))
    return f"{float(v):.{digits}g}"


def make_brief(data):
    head = (str(data["status"]) + " · ") if data.get("status") else ""
    s = as_dict(data.get("summary"))
    if not s and isinstance(data.get("summary"), str):
        try:
            s = json.loads(data["summary"])
        except Exception:
            s = {}
    kept = s.get("kept", 0)
    inp = s.get("input_rows", kept)
    curves = s.get("curves", len(as_list(data.get("result_trends"))))
    anom_n = s.get("anomalies", len(as_list(data.get("anomalies"))))
    trends = as_list(data.get("result_trends"))
    anoms = as_list(data.get("anomalies"))
    steps = as_list(data.get("verification_steps"))
    rich_mode = bool(trends or anoms or steps or s.get("input_rows") is not None)
    if rich_mode:
        prefix = f"{head}保留 {kept}/{inp} 行（曲线 {curves} 条，异常 {anom_n} 点）。"
    else:
        prefix = head + f"保留 {kept} 行，筛查出 {anom_n} 个异常点。"
    facts = []
    if trends:
        t0 = as_dict(max(
            trends,
            key=lambda t: (
                1 if as_dict(as_dict(t).get("series")).get("group") == "sample" else 0,
                abs(float(as_dict(t).get("control_delta") or 0.0)),
                abs(float(as_dict(t).get("slope") or 0.0)),
            ),
        ))
        t_parts = [f"{t0.get('table_id', 'T01')} {t0.get('metric', '')}({t0.get('unit', '')})"]
        if t0.get("slope") is not None:
            t_parts.append(f"斜率={_fmt_brief_num(t0['slope'])}")
        if t0.get("r2") is not None:
            t_parts.append(f"R²={_fmt_brief_num(t0['r2'], 3)}")
        ci = t0.get("ci95")
        if isinstance(ci, list) and len(ci) == 2:
            t_parts.append(f"95%CI[{_fmt_brief_num(ci[0], 3)},{_fmt_brief_num(ci[1], 3)}]")
        if t0.get("control_delta") is not None:
            t_parts.append(f"对照差值={_fmt_brief_num(t0['control_delta'])}")
        facts.append("趋势：" + " ".join(x for x in t_parts if x))
    if anoms:
        a0 = as_dict(anoms[0])
        dims = as_dict(a0.get("dimensions"))
        d_items = [f"{k}={v}" for k, v in sorted(dims.items()) if k in ("batch", "channel", "group", "sample") and str(v).strip()]
        d_txt = ",".join(d_items[:3])
        mz = _fmt_brief_num(a0["modified_z"], 3) if a0.get("modified_z") is not None else "—"
        facts.append(f"首异常 {a0.get('anomaly_id', '')}({d_txt})={_fmt_brief_num(a0.get('value'))}，Z={mz}")
    assump = as_dict(data.get("assumptions"))
    stat_notes = []
    for tag, av in sorted(assump.items()):
        if tag.startswith("_") or not isinstance(av, dict):
            continue
        if av.get("batch_shift") and isinstance(av.get("batch_shift"), dict) and av["batch_shift"].get("batch_adjusted"):
            stat_notes.append("批间偏置已校正")
        gt = as_dict(av.get("group_tests"))
        if gt.get("significant_groups"):
            stat_notes.append(f"显著组={','.join(map(str, gt['significant_groups'][:2]))}")
        if av.get("control_dropout"):
            stat_notes.append("存在对照脱落")
        if stat_notes:
            break
    if stat_notes:
        facts.append("；".join(stat_notes))
    if steps:
        st0 = as_dict(steps[0])
        if st0.get("target_location") and st0.get("expected_pass_criteria"):
            facts.append(f"复核：{st0['target_location']}（{st0['expected_pass_criteria']}）")
    claim_txt = template_backfill(data["claims"][0]["text"], data).strip() if as_list(data.get("claims")) else ""
    body = ("；".join(facts) + "。" if facts else "") + claim_txt
    if rich_mode:
        facts.append("产物：exp_analysis_report.md、anomaly_and_trend_audit.csv、causal_and_verification_matrix.csv、repro_exp_analysis.py")
        suffix = " 相关不代表因果，待独立复核。详见 exp_analysis_report.md 和复核矩阵。"
    else:
        suffix = " 相关不代表因果。详见 exp_analysis_report.md 和复核矩阵。"
    if not brief_fits(prefix + body + suffix):
        budget = 400 - len(BRIEF_TOKEN.findall(prefix + "…" + suffix))
        limit = 2500 - len(prefix + "…" + suffix)
        tokens = list(BRIEF_TOKEN.finditer(body[:limit]))
        if len(tokens) > budget:
            limit = tokens[max(1, budget)].start()
        end = boundary = 0
        for unit in BRIEF_UNIT.finditer(body):
            if unit.end() > limit:
                break
            end = unit.end()
            if unit[0].isspace() or unit[0] in "。！？；，、：.!?;,:)]）】":
                boundary = end
        body = body[: boundary or end].rstrip() + "…"
    return prefix + body + suffix


def template_backfill(text, obj):
    def token(m):
        v = obj
        for k in m[1].split("."):
            v = v[int(k)] if isinstance(v, list) else v[k]
        return v if isinstance(v, str) else _fmt_inline(v)

    return re.sub(r"\{\{([\w.]+)\}\}", token, text)


def project(data, schema, complete=True):
    result = with_status(data, schema, complete)
    for s in property_specs(schema, "summary"):
        if isinstance(result.get("summary"), dict):
            summary_str = canon_dump(result["summary"])
            if validate_against_contract(
                result["summary"], s, root_schema=schema
            ) and not validate_against_contract(summary_str, s, root_schema=schema):
                result["summary"] = summary_str
                break
    return prune_closed(result, schema, schema)


def _fmt_ev_item(ev):
    if not isinstance(ev, dict):
        return str(ev)
    if "gap" in ev:
        return "缺口: " + str(ev["gap"])
    if "point_id" in ev:
        dims = _fmt_inline(ev.get("dimensions", {}))
        return f"点 {ev['point_id']} (value={ev.get('value', '—')}, dev={ev.get('deviation', '—')}, {dims})"
    anchors = ", ".join(ev_anchors(ev)) or "—"
    q = ev_quotes_text(ev)
    return f"[{anchors}] {q}"


def _json_utf8_bytes(obj):
    return len((canon_dump(obj) + "\n").encode("utf-8"))


def _num_or_none(v):
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v) if math.isfinite(v) else None
    try:
        fv = float(v)
        return fv if math.isfinite(fv) else None
    except (TypeError, ValueError):
        return None


def _top_required_keys(schema):
    req = set()
    seen = set()

    def walk(node):
        s = deref(node, schema)
        if not isinstance(s, dict):
            return
        nid = id(s)
        if nid in seen:
            return
        seen.add(nid)
        for k in as_list(s.get("required")):
            if isinstance(k, str):
                req.add(k)
        for reqs in as_dict(s.get("dependentRequired")).values():
            for k in as_list(reqs):
                if isinstance(k, str):
                    req.add(k)
        for branch_key in ("allOf", "anyOf", "oneOf"):
            for sub in as_list(s.get(branch_key)):
                walk(sub)
        for branch_key in ("if", "then", "else"):
            if branch_key in s:
                walk(s[branch_key])
        for sub in as_dict(s.get("dependentSchemas")).values():
            walk(sub)

    walk(schema)
    return req


def _compact_str_list(items, max_per_group=2, max_items=24):
    groups = {}
    order = []
    for idx, item in enumerate(items):
        if isinstance(item, str):
            norm = re.sub(r"\[[^\]]+\]", "[*]", item)
            norm = re.sub(r"\b(?:Batch|CH|S|T)\w*\d+\b", "*", norm)
            key = ("str", norm)
        else:
            key = ("obj", idx)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(item)

    out = []
    for key in order:
        grp = groups[key]
        if key[0] == "obj" or len(grp) <= 3:
            out.extend(grp)
        else:
            out.extend(grp[:max_per_group])
            out.append(
                f"{key[1]} (x{len(grp)}; full list offloaded to _index/result_full.json)"
            )
    if len(out) > max_items:
        head = out[: max(1, max_items - 1)]
        head.append(f"... ({len(out) - len(head)} more entries offloaded to _index/result_full.json)")
        return head
    return out


def _compact_bna_item(x):
    if not isinstance(x, dict):
        return x
    out = {}
    for k in (
        "point_id",
        "table_id",
        "row",
        "x",
        "value",
        "baseline",
        "deviation",
        "control",
        "dimensions",
        "status",
    ):
        if k in x:
            out[k] = x[k]
    for k in ("modified_z", "control_z"):
        if x.get(k) is not None:
            out[k] = x[k]
    if x.get("out_of_range"):
        out["out_of_range"] = True
    return out


def _compact_trend_item(t):
    if not isinstance(t, dict):
        return t
    out = {}
    for k in (
        "table_id",
        "metric",
        "unit",
        "series",
        "window",
        "n",
        "slope",
        "intercept",
        "r2",
        "rmse",
        "start",
        "end",
        "peak",
        "saturated",
        "inflection_points",
        "plateau_intervals",
    ):
        if k in t:
            out[k] = t[k]
    for k in ("control_ref", "control_value", "control_delta", "control_percent", "timestamp_anomalies"):
        if t.get(k) not in (None, []):
            out[k] = t[k]
    return out


def _compact_anom_item(a):
    if not isinstance(a, dict):
        return a
    out = {}
    for k in (
        "anomaly_id",
        "point_id",
        "table_id",
        "row",
        "x",
        "value",
        "baseline",
        "deviation",
        "control",
        "dimensions",
        "metric",
        "unit",
        "status",
    ):
        if k in a:
            out[k] = a[k]
    for k in ("modified_z", "control_z", "out_of_range"):
        if a.get(k) not in (None, False):
            out[k] = a[k]
    return out


def _build_bna_cohort_summary(orig_bna, max_cohorts=36, max_samples=16):
    def group_rows(use_channel):
        buckets = {}
        order = []
        for x in orig_bna:
            if not isinstance(x, dict):
                continue
            dims = as_dict(x.get("dimensions"))
            key = (
                x.get("table_id"),
                x.get("metric"),
                dims.get("channel") if use_channel else None,
                dims.get("group") if use_channel else None,
                x.get("status"),
                bool(x.get("control")),
            )
            if key not in buckets:
                buckets[key] = []
                order.append(key)
            buckets[key].append(x)
        return buckets, order

    buckets, order = group_rows(True)
    if len(order) > max_cohorts:
        buckets, order = group_rows(False)

    summaries = []
    for key in order[:max_cohorts]:
        rows = buckets[key]
        tid, metric, ch, grp, status, ctrl = key
        vals = []
        devs = []
        batches = set()
        pids = []
        for r in rows:
            fv = _num_or_none(r.get("value"))
            if fv is not None:
                vals.append(fv)
            fd = _num_or_none(r.get("deviation"))
            if fd is not None:
                devs.append(abs(fd))
            b = as_dict(r.get("dimensions")).get("batch")
            if b is not None:
                batches.add(str(b))
            if r.get("point_id") and len(pids) < 5:
                pids.append(r["point_id"])
        vals_s = sorted(vals)
        if vals_s:
            mid = len(vals_s) // 2
            vmed = vals_s[mid] if len(vals_s) % 2 == 1 else (vals_s[mid - 1] + vals_s[mid]) / 2.0
            vmin = vals_s[0]
            vmax = vals_s[-1]
        else:
            vmed = vmin = vmax = None
        dims_out = {}
        if ch is not None:
            dims_out["channel"] = ch
        if grp is not None:
            dims_out["group"] = grp
        summaries.append(
            {
                "summary_type": "baseline_noise_cohort_summary",
                "table_id": tid,
                "metric": metric,
                "dimensions": dims_out,
                "status": status,
                "control": ctrl,
                "count": len(rows),
                "batches": len(batches),
                "value_min": vmin,
                "value_median": vmed,
                "value_max": vmax,
                "max_abs_deviation": max(devs) if devs else None,
                "sample_point_ids": pids,
                "offloaded_to": "_index/result_full.json",
            }
        )

    non_normal = [x for x in orig_bna if isinstance(x, dict) and x.get("status") != "normal_baseline_fluctuation"]
    normal = [x for x in orig_bna if isinstance(x, dict) and x.get("status") == "normal_baseline_fluctuation"]
    samples = []
    seen_pids = set()
    if non_normal and max_samples > 0:
        ranked_nn = sorted(
            enumerate(non_normal),
            key=lambda it: (-abs(_num_or_none(it[1].get("deviation")) or 0.0), it[0]),
        )
        for _, x in ranked_nn[: min(12, max_samples)]:
            pid = x.get("point_id")
            if pid not in seen_pids:
                seen_pids.add(pid)
                samples.append(_compact_bna_item(x))
    rem = max_samples - len(samples)
    if normal and rem > 0:
        step = max(1, len(normal) // rem)
        for idx in range(0, len(normal), step):
            if len(samples) >= max_samples:
                break
            x = normal[idx]
            pid = x.get("point_id")
            if pid not in seen_pids:
                seen_pids.add(pid)
                samples.append(_compact_bna_item(x))
    return summaries + samples


def _ultra_compact_bna_item(x):
    if not isinstance(x, dict):
        return x
    out = {}
    for k in ("point_id", "table_id", "row", "x", "value", "deviation", "status"):
        if k in x:
            out[k] = x[k]
    if "dimensions" in x and isinstance(x["dimensions"], dict):
        out["dimensions"] = {k: v for k, v in list(x["dimensions"].items())[:4]}
    return out


def _ultra_compact_anom_item(a):
    if not isinstance(a, dict):
        return a
    out = {}
    for k in ("anomaly_id", "point_id", "table_id", "row", "x", "value", "deviation", "status"):
        if k in a:
            out[k] = a[k]
    if "dimensions" in a and isinstance(a["dimensions"], dict):
        out["dimensions"] = {k: v for k, v in list(a["dimensions"].items())[:4]}
    return out


def _ultra_compact_trend_item(t):
    if not isinstance(t, dict):
        return t
    out = {}
    for k in ("table_id", "metric", "unit", "series", "window", "n", "slope", "r2", "control_delta"):
        if k in t:
            out[k] = t[k]
    return out


def _stratified_pack(pool, cur, key_name, budget_bytes, fits_ok, rank_fn, stratum_fn, min_keep=1):
    if not pool:
        return pool
    base_bytes = _json_utf8_bytes(dict(cur, **{key_name: []}))
    avail = max(0, budget_bytes - base_bytes - 96)
    if _json_utf8_bytes(pool) <= avail:
        return pool

    # Stratified round-robin selection by stratum, ordered by salience inside each stratum.
    buckets = {}
    for idx, item in enumerate(pool):
        st = stratum_fn(item)
        buckets.setdefault(st, []).append((rank_fn(item, idx), idx))
    for st in buckets:
        buckets[st].sort()

    strata_order = sorted(buckets.keys(), key=lambda st: buckets[st][0])
    ordered_idx = []
    pos = {st: 0 for st in strata_order}
    remaining = True
    while remaining:
        remaining = False
        for st in strata_order:
            i = pos[st]
            if i < len(buckets[st]):
                ordered_idx.append(buckets[st][i][1])
                pos[st] = i + 1
                remaining = True

    chosen_idx = []
    used = 2
    for idx in ordered_idx:
        ib = _json_utf8_bytes(pool[idx]) + 1
        if used + ib <= avail:
            chosen_idx.append(idx)
            used += ib
        elif len(chosen_idx) >= min_keep:
            continue
    if not chosen_idx and min_keep > 0 and ordered_idx:
        chosen_idx = [ordered_idx[0]]

    chosen = [pool[i] for i in sorted(chosen_idx)]
    while len(chosen) > min_keep and _json_utf8_bytes(dict(cur, **{key_name: chosen})) > budget_bytes:
        chosen.pop()
    if fits_ok(dict(cur, **{key_name: chosen})):
        return chosen
    if len(chosen) > min_keep:
        head = chosen[:max(1, min_keep)]
        if fits_ok(dict(cur, **{key_name: head})):
            return head
    return chosen


def _compact_bna(orig_bna, cur, schema, fits_ok, budget_bytes=RESULT_TARGET_BYTES):
    if not orig_bna:
        return orig_bna

    def ok(cand_list):
        return bool(cand_list) and fits_ok(dict(cur, baseline_noise_assessment=cand_list))

    non_normal = [x for x in orig_bna if isinstance(x, dict) and x.get("status") != "normal_baseline_fluctuation"]
    well_groups = {}
    for x in orig_bna:
        if not isinstance(x, dict):
            continue
        dims = as_dict(x.get("dimensions"))
        gk = (x.get("table_id"), dims.get("batch"), dims.get("well"), x.get("status"))
        if gk not in well_groups:
            well_groups[gk] = x

    if len(orig_bna) <= 180:
        cand = [_compact_bna_item(x) for x in orig_bna]
        if ok(cand) and _json_utf8_bytes(dict(cur, baseline_noise_assessment=cand)) <= budget_bytes:
            return cand

    if len(well_groups) <= 120:
        cand = []
        seen_pids = set()
        for x in non_normal[:60]:
            pid = x.get("point_id")
            if pid not in seen_pids:
                seen_pids.add(pid)
                cand.append(_compact_bna_item(x))
        for x in well_groups.values():
            if len(cand) >= 120:
                break
            pid = x.get("point_id")
            if pid not in seen_pids:
                seen_pids.add(pid)
                cand.append(_compact_bna_item(x))
        if ok(cand) and _json_utf8_bytes(dict(cur, baseline_noise_assessment=cand)) <= budget_bytes:
            return cand

    for max_coh, max_samp in ((36, 16), (24, 8), (12, 4), (12, 1)):
        cand = _build_bna_cohort_summary(orig_bna, max_cohorts=max_coh, max_samples=max_samp)
        if ok(cand) and _json_utf8_bytes(dict(cur, baseline_noise_assessment=cand)) <= budget_bytes:
            return cand

    for item_fn in (_compact_bna_item, _ultra_compact_bna_item):
        pool = [item_fn(x) for x in orig_bna]
        if not ok(pool[:1]):
            continue
        packed = _stratified_pack(
            pool,
            cur,
            "baseline_noise_assessment",
            budget_bytes,
            fits_ok,
            rank_fn=lambda x, idx: (
                0 if as_dict(x).get("status") != "normal_baseline_fluctuation" else 1,
                -abs(_num_or_none(as_dict(x).get("deviation")) or 0.0),
                idx,
            ),
            stratum_fn=lambda x: (
                as_dict(x).get("table_id"),
                as_dict(as_dict(x).get("dimensions")).get("batch"),
                as_dict(as_dict(x).get("dimensions")).get("channel"),
                as_dict(x).get("status"),
            ),
            min_keep=1,
        )
        if ok(packed):
            return packed

    normal = [x for x in orig_bna if isinstance(x, dict) and x.get("status") == "normal_baseline_fluctuation"]
    for cap in (64, 32, 16, 8, 4, 2, 1):
        cand = list(non_normal[:cap])
        if len(cand) < cap and normal:
            step = max(1, len(normal) // max(1, cap - len(cand)))
            for idx in range(0, len(normal), step):
                if len(cand) >= cap:
                    break
                cand.append(normal[idx])
        if ok(cand):
            return cand
    return orig_bna


def _pack_trends(pool, cur, schema, budget_bytes, fits_ok):
    if not pool:
        return pool
    return _stratified_pack(
        pool,
        cur,
        "result_trends",
        budget_bytes,
        fits_ok,
        rank_fn=lambda t, idx: (
            0 if (as_dict(t).get("saturated") or as_dict(t).get("inflection_points") or as_dict(t).get("plateau_intervals") or as_dict(t).get("timestamp_anomalies")) else 1,
            0 if as_dict(as_dict(t).get("series")).get("group") == "sample" else 1,
            -abs(_num_or_none(as_dict(t).get("control_delta")) or 0.0),
            -abs(_num_or_none(as_dict(t).get("slope")) or 0.0),
            idx,
        ),
        stratum_fn=lambda t: (
            as_dict(t).get("table_id"),
            as_dict(t).get("metric"),
            as_dict(as_dict(t).get("series")).get("group"),
        ),
        min_keep=1,
    )


def _pack_anomalies(pool, cur, schema, budget_bytes, fits_ok):
    if not pool:
        return pool
    return _stratified_pack(
        pool,
        cur,
        "anomalies",
        budget_bytes,
        fits_ok,
        rank_fn=lambda a, idx: (
            0 if as_dict(a).get("status") == "true_anomaly" else 1,
            -abs(_num_or_none(as_dict(a).get("modified_z")) or _num_or_none(as_dict(a).get("control_z")) or 0.0),
            -abs(_num_or_none(as_dict(a).get("deviation")) or 0.0),
            idx,
        ),
        stratum_fn=lambda a: (
            as_dict(a).get("table_id"),
            as_dict(as_dict(a).get("dimensions")).get("batch"),
            as_dict(as_dict(a).get("dimensions")).get("channel"),
            as_dict(a).get("metric"),
        ),
        min_keep=1,
    )


def _truncate_long_strings(obj, max_str_len=240):
    if isinstance(obj, str):
        if len(obj) <= max_str_len:
            return obj
        return obj[: max_str_len - 1].rstrip() + "…"
    if isinstance(obj, list):
        return [_truncate_long_strings(x, max_str_len=max_str_len) for x in obj]
    if isinstance(obj, dict):
        return {k: _truncate_long_strings(v, max_str_len=max_str_len) for k, v in obj.items()}
    return obj


_PROTECTED_ID_KEYS = frozenset({"id", "case_id", "anomaly_id", "point_id", "table_id", "asset_id", "cause_id", "status", "metric", "unit"})


def _sample_list_keep_ends(items, max_items):
    if len(items) <= max_items:
        return list(items)
    if max_items <= 1:
        return [items[0]]
    step = (len(items) - 1) / float(max_items - 1)
    idxs = []
    seen_i = set()
    for j in range(max_items):
        idx = min(len(items) - 1, round(j * step))
        if idx not in seen_i:
            seen_i.add(idx)
            idxs.append(idx)
    return [items[i] for i in idxs]


def _compact_nested_sequences(obj, max_nested_items=8, max_str_len=160, depth=0):
    if isinstance(obj, str):
        if max_str_len is not None and len(obj) > max_str_len:
            return obj[: max(1, max_str_len - 1)].rstrip() + "…"
        return obj
    if isinstance(obj, list):
        items = _sample_list_keep_ends(obj, max_nested_items) if (depth > 0 and max_nested_items is not None and len(obj) > max_nested_items) else list(obj)
        return [_compact_nested_sequences(x, max_nested_items=max_nested_items, max_str_len=max_str_len, depth=depth + 1) for x in items]
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k in _PROTECTED_ID_KEYS and isinstance(v, str):
                out[k] = v
            elif isinstance(v, list):
                cap = max_nested_items
                sub = _sample_list_keep_ends(v, cap) if (cap is not None and len(v) > cap) else list(v)
                out[k] = [_compact_nested_sequences(x, max_nested_items=cap, max_str_len=max_str_len, depth=depth + 1) for x in sub]
            elif isinstance(v, dict):
                out[k] = _compact_nested_sequences(v, max_nested_items=max_nested_items, max_str_len=max_str_len, depth=depth + 1)
            elif isinstance(v, str):
                out[k] = _compact_nested_sequences(v, max_nested_items=max_nested_items, max_str_len=max_str_len, depth=depth + 1)
            else:
                out[k] = v
        return out
    return obj


def _compact_list_field(cur, key, max_items, fits_ok, str_cap=None, nested_cap=None):
    val = cur.get(key)
    if not isinstance(val, list) or not val:
        return cur
    cand = _sample_list_keep_ends(val, max_items) if len(val) > max_items else list(val)
    if nested_cap is not None or str_cap is not None:
        cand = [_compact_nested_sequences(x, max_nested_items=nested_cap, max_str_len=str_cap, depth=1) for x in cand]
    trial = dict(cur, **{key: cand})
    if fits_ok(trial):
        return trial
    if len(cand) > 1:
        head_trial = dict(cur, **{key: cand[:1]})
        if fits_ok(head_trial):
            return head_trial
    return cur


def _compact_result_to_budget(projected, schema, trigger_bytes=RESULT_TRIGGER_BYTES, target_bytes=RESULT_TARGET_BYTES, hard_bytes=RESULT_HARD_BYTES):
    orig_bytes = _json_utf8_bytes(projected)
    if orig_bytes <= trigger_bytes:
        return projected, False, orig_bytes

    base_err_cache = [None]

    def get_base_err_count():
        if base_err_cache[0] is None:
            base_err_cache[0] = len(validate_against_contract(projected, schema))
        return base_err_cache[0]

    cur = dict(projected)
    req_keys = _top_required_keys(schema)
    protected = _CORE_KEEP_KEYS | req_keys

    def fits_ok(trial):
        errs = validate_against_contract(trial, schema)
        if not errs:
            return True
        return len(errs) <= get_base_err_count()

    # Tier 1: Offload/compact noisy auxiliary lists & extra keys first without touching core analytical structures.
    if isinstance(cur.get("uncertainty"), list) and _json_utf8_bytes(cur["uncertainty"]) > 2500:
        cand_unc = _compact_str_list(cur["uncertainty"], max_per_group=2, max_items=20)
        if cand_unc and fits_ok(dict(cur, uncertainty=cand_unc)):
            cur["uncertainty"] = cand_unc
    if isinstance(cur.get("basis_and_risks"), list) and _json_utf8_bytes(cur["basis_and_risks"]) > 3000:
        dicts = [x for x in cur["basis_and_risks"] if isinstance(x, dict)]
        others = [x for x in cur["basis_and_risks"] if not isinstance(x, dict)]
        cand_br = dicts + _compact_str_list(others, max_per_group=2, max_items=20)
        if cand_br and fits_ok(dict(cur, basis_and_risks=cand_br)):
            cur["basis_and_risks"] = cand_br
    if isinstance(cur.get("advisory_issues"), list) and _json_utf8_bytes(cur["advisory_issues"]) > 2000:
        cand_adv = _compact_str_list(cur["advisory_issues"], max_per_group=2, max_items=12)
        if cand_adv and fits_ok(dict(cur, advisory_issues=cand_adv)):
            cur["advisory_issues"] = cand_adv

    if _json_utf8_bytes(cur) > target_bytes:
        if isinstance(cur.get("assumptions"), dict) and "assumptions" not in req_keys and _json_utf8_bytes(cur["assumptions"]) > 2000:
            assump = {}
            for ak, av in cur["assumptions"].items():
                if ak == "_advisory_issues" and isinstance(av, list):
                    assump[ak] = _compact_str_list(av, max_per_group=2, max_items=12)
                elif _json_utf8_bytes(av) > 800:
                    assump[ak] = {
                        "offloaded_to": "_index/result_full.json",
                        "entries": len(av) if isinstance(av, (dict, list)) else 1,
                    }
                else:
                    assump[ak] = av
            if fits_ok(dict(cur, assumptions=assump)):
                cur["assumptions"] = assump

    if _json_utf8_bytes(cur) > target_bytes:
        extra_keys = sorted(
            [k for k in cur if k not in protected],
            key=lambda k: -_json_utf8_bytes(cur[k]),
        )
        for k in extra_keys:
            if _json_utf8_bytes(cur) <= target_bytes:
                break
            if _json_utf8_bytes(cur[k]) <= 600:
                continue
            trial = dict(cur)
            del trial[k]
            if fits_ok(trial):
                cur = trial

    if isinstance(cur.get("change_records"), list):
        note = f"offloaded_full_result:_index/result_full.json (orig_bytes={orig_bytes})"
        if note not in cur["change_records"]:
            trial_cr = cur["change_records"] + [note]
            if fits_ok(dict(cur, change_records=trial_cr)):
                cur["change_records"] = trial_cr

    # Tier 2: Compact baseline_noise_assessment, anomalies, and result_trends safely without zeroing arrays.
    if _json_utf8_bytes(cur) > target_bytes and isinstance(cur.get("baseline_noise_assessment"), list) and cur["baseline_noise_assessment"]:
        cur["baseline_noise_assessment"] = _compact_bna(cur["baseline_noise_assessment"], cur, schema, fits_ok, budget_bytes=max(target_bytes, _json_utf8_bytes(cur) - _json_utf8_bytes(cur["baseline_noise_assessment"]) + 16000))

    if _json_utf8_bytes(cur) > target_bytes and isinstance(cur.get("anomalies"), list) and cur["anomalies"]:
        compact_anom = [_compact_anom_item(a) for a in cur["anomalies"]]
        if fits_ok(dict(cur, anomalies=compact_anom)):
            cur["anomalies"] = compact_anom
        if _json_utf8_bytes(cur) > target_bytes:
            anom_budget = max(target_bytes - 512, _json_utf8_bytes(dict(cur, anomalies=[])) + 12000)
            packed_a = _pack_anomalies(cur["anomalies"], cur, schema, anom_budget, fits_ok)
            if not packed_a or _json_utf8_bytes(dict(cur, anomalies=packed_a)) > anom_budget:
                ultra_a = [_ultra_compact_anom_item(a) for a in cur["anomalies"]]
                if fits_ok(dict(cur, anomalies=ultra_a)):
                    packed_a = _pack_anomalies(ultra_a, cur, schema, anom_budget, fits_ok)
            if packed_a and fits_ok(dict(cur, anomalies=packed_a)):
                cur["anomalies"] = packed_a

    if _json_utf8_bytes(cur) > target_bytes and isinstance(cur.get("result_trends"), list) and cur["result_trends"]:
        orig_trends = cur["result_trends"]
        trimmed = [_compact_trend_item(t) for t in orig_trends]
        pool = trimmed if fits_ok(dict(cur, result_trends=trimmed)) else list(orig_trends)
        trend_budget = max(target_bytes - 512, _json_utf8_bytes(dict(cur, result_trends=[])) + 10000)
        cur["result_trends"] = _pack_trends(pool, cur, schema, trend_budget, fits_ok)

    # Tier 3: If still over target/hard budget (extreme closed-contract or massive auxiliary structures),
    # compress large tables/plans/sources/narratives proportionally and re-pack arrays to fit <= target/hard.
    if _json_utf8_bytes(cur) > target_bytes:
        if isinstance(cur.get("sources"), list) and len(cur["sources"]) > 24 and _json_utf8_bytes(cur["sources"]) > 3000:
            cur = _compact_list_field(cur, "sources", 24, fits_ok)
        if isinstance(cur.get("experiment_plan"), dict) and _json_utf8_bytes(cur["experiment_plan"]) > 4000:
            ep = dict(cur["experiment_plan"])
            if isinstance(ep.get("steps"), list) and len(ep["steps"]) > 12:
                ep["steps"] = ep["steps"][:10]
            if isinstance(ep.get("elements"), dict):
                ep["elements"] = {ek: (ev[:5] if isinstance(ev, list) and len(ev) > 5 else ev) for ek, ev in ep["elements"].items()}
            if isinstance(ep.get("controls"), list) and len(ep["controls"]) > 12:
                ep["controls"] = ep["controls"][:12]
            if fits_ok(dict(cur, experiment_plan=ep)):
                cur["experiment_plan"] = ep
        if isinstance(cur.get("element_refs"), dict) and _json_utf8_bytes(cur["element_refs"]) > 3000:
            er = {ek: (ev[:5] if isinstance(ev, list) and len(ev) > 5 else ev) for ek, ev in cur["element_refs"].items()}
            if fits_ok(dict(cur, element_refs=er)):
                cur["element_refs"] = er
        for lf, max_n, s_cap, n_cap in (
            ("sources", 12, 160, 6),
            ("basis_and_risks", 16, 180, 6),
            ("verification_steps", 8, 200, 6),
            ("followup_experiments", 12, 200, 6),
            ("causal_hypotheses", 12, 220, 8),
            ("confirmation_items", 12, 160, 6),
            ("claims", 12, 240, 6),
            ("ambiguities_retained", 12, 180, 4),
            ("resolved_conflicts", 12, 180, 4),
            ("uncertainty", 12, 180, 4),
            ("change_records", 12, 180, 4),
        ):
            if _json_utf8_bytes(cur) <= target_bytes:
                break
            if isinstance(cur.get(lf), list) and _json_utf8_bytes(cur[lf]) > 1800:
                cur = _compact_list_field(cur, lf, max_n, fits_ok, str_cap=s_cap, nested_cap=n_cap)

    # Re-pack core analytical arrays cleanly under exact remaining budget.
    if _json_utf8_bytes(cur) > target_bytes:
        if isinstance(cur.get("baseline_noise_assessment"), list) and cur["baseline_noise_assessment"]:
            bna_small = _build_bna_cohort_summary(projected.get("baseline_noise_assessment", []), max_cohorts=12, max_samples=4)
            if bna_small and fits_ok(dict(cur, baseline_noise_assessment=bna_small)):
                cur["baseline_noise_assessment"] = bna_small
            else:
                cur["baseline_noise_assessment"] = _compact_bna(cur["baseline_noise_assessment"], cur, schema, fits_ok, budget_bytes=target_bytes - 1024)
        if _json_utf8_bytes(cur) > target_bytes and isinstance(cur.get("anomalies"), list) and cur["anomalies"]:
            ultra_a = [_ultra_compact_anom_item(a) for a in cur["anomalies"]]
            pool_a = ultra_a if fits_ok(dict(cur, anomalies=ultra_a)) else cur["anomalies"]
            cur["anomalies"] = _pack_anomalies(pool_a, cur, schema, target_bytes - 512, fits_ok)
        if _json_utf8_bytes(cur) > target_bytes and isinstance(cur.get("result_trends"), list) and cur["result_trends"]:
            ultra_t = [_ultra_compact_trend_item(t) for t in cur["result_trends"]]
            pool_t = ultra_t if fits_ok(dict(cur, result_trends=ultra_t)) else cur["result_trends"]
            cur["result_trends"] = _pack_trends(pool_t, cur, schema, target_bytes - 256, fits_ok)

    # Tier 4: Absolute hard-limit enforcement <= hard_bytes (72,000 B) without zeroing core non-empty arrays.
    if _json_utf8_bytes(cur) > hard_bytes:
        for k in sorted(
            [k for k in cur if k not in req_keys and k not in {"case_id", "status", "summary", "anomalies", "result_trends", "baseline_noise_assessment", "causal_hypotheses", "followup_experiments", "uncertainty", "change_records"}],
            key=lambda x: -_json_utf8_bytes(cur[x]),
        ):
            if _json_utf8_bytes(cur) <= target_bytes:
                break
            trial = dict(cur)
            del trial[k]
            if fits_ok(trial):
                cur = trial

    if _json_utf8_bytes(cur) > hard_bytes:
        if isinstance(cur.get("summary"), str) and len(cur["summary"]) > 2000:
            trial = dict(cur, summary=cur["summary"][:1800].rstrip() + "…")
            if fits_ok(trial):
                cur = trial
        for lf, min_n in (
            ("sources", 4),
            ("basis_and_risks", 3),
            ("verification_steps", 2),
            ("followup_experiments", 2),
            ("causal_hypotheses", 1),
            ("confirmation_items", 2),
            ("claims", 1),
            ("uncertainty", 2),
            ("change_records", 2),
        ):
            if _json_utf8_bytes(cur) <= target_bytes:
                break
            if isinstance(cur.get(lf), list) and cur[lf]:
                cur = _compact_list_field(cur, lf, min_n, fits_ok, str_cap=120, nested_cap=4)
        if _json_utf8_bytes(cur) > hard_bytes and isinstance(cur.get("experiment_plan"), dict):
            ep = _compact_nested_sequences(cur["experiment_plan"], max_nested_items=2, max_str_len=120, depth=0)
            if fits_ok(dict(cur, experiment_plan=ep)):
                cur["experiment_plan"] = ep
        if _json_utf8_bytes(cur) > hard_bytes and isinstance(cur.get("baseline_noise_assessment"), list) and len(cur["baseline_noise_assessment"]) > 1:
            pool_b = [_ultra_compact_bna_item(x) for x in cur["baseline_noise_assessment"]]
            pool_b = pool_b if fits_ok(dict(cur, baseline_noise_assessment=pool_b[:1])) else cur["baseline_noise_assessment"]
            cur["baseline_noise_assessment"] = _stratified_pack(
                pool_b,
                cur,
                "baseline_noise_assessment",
                hard_bytes - 512,
                fits_ok,
                rank_fn=lambda x, idx: (0 if as_dict(x).get("status") != "normal_baseline_fluctuation" else 1, idx),
                stratum_fn=lambda x: (as_dict(x).get("table_id"), as_dict(x).get("status")),
                min_keep=1,
            )
        if _json_utf8_bytes(cur) > hard_bytes and isinstance(cur.get("anomalies"), list) and len(cur["anomalies"]) > 1:
            pool_a = [_ultra_compact_anom_item(a) for a in cur["anomalies"]]
            pool_a = pool_a if fits_ok(dict(cur, anomalies=pool_a[:1])) else cur["anomalies"]
            cur["anomalies"] = _pack_anomalies(pool_a, cur, schema, hard_bytes - 256, fits_ok)
        if _json_utf8_bytes(cur) > hard_bytes and isinstance(cur.get("result_trends"), list) and len(cur["result_trends"]) > 1:
            pool_t = [_ultra_compact_trend_item(t) for t in cur["result_trends"]]
            pool_t = pool_t if fits_ok(dict(cur, result_trends=pool_t[:1])) else cur["result_trends"]
            cur["result_trends"] = _pack_trends(pool_t, cur, schema, hard_bytes - 128, fits_ok)

    # Tier 5: Emergency progressive fit (never exit 2 on oversized payload, never zero non-empty top-level lists).
    if _json_utf8_bytes(cur) > hard_bytes:
        for n_cap, s_cap, arr_cap in ((3, 96, 8), (2, 64, 4), (1, 48, 2), (1, 32, 1)):
            if _json_utf8_bytes(cur) <= hard_bytes:
                break
            for k in list(cur.keys()):
                if k in ("case_id", "status", "summary"):
                    continue
                v = cur[k]
                if isinstance(v, list) and v:
                    cur = _compact_list_field(cur, k, arr_cap, fits_ok, str_cap=s_cap, nested_cap=n_cap)
                elif isinstance(v, dict):
                    trial_d = _compact_nested_sequences(v, max_nested_items=n_cap, max_str_len=s_cap, depth=0)
                    if fits_ok(dict(cur, **{k: trial_d})):
                        cur[k] = trial_d
        if _json_utf8_bytes(cur) > hard_bytes:
            for k in sorted([k for k in cur if k not in req_keys and k not in {"case_id", "status", "summary", "anomalies", "result_trends", "baseline_noise_assessment", "causal_hypotheses", "followup_experiments"}], key=lambda x: -_json_utf8_bytes(cur[x])):
                if _json_utf8_bytes(cur) <= hard_bytes:
                    break
                trial = dict(cur)
                del trial[k]
                if fits_ok(trial):
                    cur = trial

    # Invariant: never zero any top-level non-empty list
    for k, orig_v in projected.items():
        if isinstance(orig_v, list) and orig_v and (not isinstance(cur.get(k), list) or not cur[k]):
            cand = [_compact_nested_sequences(orig_v[0], max_nested_items=1, max_str_len=64, depth=1)]
            if fits_ok(dict(cur, **{k: cand})):
                cur[k] = cand
            else:
                cur[k] = orig_v[:1]

    if not fits_ok(cur):
        raise ValueError("compacted result violates output_contract")
    return cur, True, orig_bytes


def _compact_result(projected, schema):
    return _compact_result_to_budget(projected, schema)


def compile_case(w, inv, f, h, m, case, draft, append, projection, full_sink=None):
    schema, notes = contract(case)
    require(digest(case) == inv["case_digest"], "case content drift")
    require(case.get("case_id") == inv["case_id"] and inv["case_id"] != None, "case_id")
    p = m["payload"]
    claims = p["claims"]
    advisory = []
    for item in as_list(f.get("advisory_issues")) + as_list(
        as_dict(f.get("assumptions")).get("_advisory_issues")
    ):
        text = str(item)
        if text and text not in advisory:
            advisory.append(text)
    plan_controls = load(w / "analysis_plan_lock.json").get("controls") or []
    points = as_list(f.get("anomalies")) + as_list(f.get("baseline_noise_assessment"))
    abstract_only = any(
        isinstance(a, dict) and a.get("availability") == "abstract_only_insufficient"
        for a in as_list(inv.get("assets"))
    )
    complete = not (
        abstract_only
        and not any(pt.get("control") for pt in points if isinstance(pt, dict))
        and not plan_controls
    )
    uncertainty = (
        (p.get("uncertainty") or [])
        + inv["ambiguities_retained"]
        + inv["blocking_issues"]
        + ["筛查阈值不证明因果，待独立复核。"]
    )
    for item in advisory:
        if item not in uncertainty:
            uncertainty.append(item)
    if not complete:
        uncertainty.append(
            "honest_degradation: missing all controls under abstract_only_insufficient protocol"
        )
    sources = [
        {k: a.get(k) for k in ("asset_id", "source", "sha256", "status")} for a in inv["assets"]
    ]
    data = dict(
        **f,
        **h,
        case_id=inv["case_id"],
        claims=claims,
        sources=sources,
        uncertainty=uncertainty,
        change_records=["SHA-256 inventory", "cleaning and diagnostic replay"],
        advisory_issues=notes,
        experiment_plan=dict(
            elements=f["element_refs"],
            steps=h["verification_steps"],
            parameters=inv["parameter_ranges"],
            controls=plan_controls,
        ),
        basis_and_risks=claims + uncertainty,
        confirmation_items=[x["human_confirmation_items"] for x in h["followup_experiments"]],
    )
    all_quotes = collect_payload_quotes(p)
    check_text(
        {
            k: v
            for k, v in projection.items()
            if k not in ("year", "title", "version", "metadata")
        },
        f,
        w,
        quotes=all_quotes,
    )

    def fill(v):
        if isinstance(v, list):
            return [fill(x) for x in v]
        if isinstance(v, dict):
            return {k: fill(x) for k, x in v.items()}
        if not isinstance(v, str):
            return v
        match = re.fullmatch(r"\{\{([\w.]+)\}\}", v)
        if match:
            value = data
            for name in match[1].split("."):
                value = value[int(name)] if isinstance(value, list) else value[name]
            return value
        return template_backfill(v, data)

    for k, v in {**as_dict(p.get("contract_values")), **projection}.items():
        require(k not in data, "reserved " + k)
        data[k] = fill(v)
    check_text(draft, f, w, quotes=all_quotes)
    known = {c["id"] for c in claims}
    require(
        all(len(claim_tags(line, known)) <= 12 for line in draft.splitlines()),
        "anchor limit",
    )
    require(set(claim_tags(draft, known)) <= known, "unknown claim")
    sections = []

    def section(title):
        sections.append("## " + str(len(sections) + 1) + ". " + title + "\n")

    def add(line):
        if line:
            sections[-1] += "\n" + line + "\n"

    chunk_rows = lines(chunks_path(w))
    chunk_by_anchor = {x["anchor"]: x for x in chunk_rows}

    section("盘点、要素与歧义")
    elem_rows = []
    for k, anchor in f["element_refs"].items():
        block = chunk_by_anchor.get(anchor)
        excerpt = block["text"][:250].replace("\n", " ") if block else "材料缺失"
        elem_rows.append([k, anchor, excerpt])
    add(md_table(["要素类别", "定位锚点", "原文摘录"], elem_rows))
    if uncertainty:
        add(md_bullets([str(x) for x in uncertainty]))

    accounting = load(w / "row_accounting.json")
    for t in inv["tables"]:
        if t["table_id"] not in accounting:
            add(
                "- "
                + t["table_id"]
                + " "
                + t["source"]
                + " "
                + t["sheet"]
                + " 未参与分析 (n="
                + str(t["n"])
                + ")"
            )

    section("数据清洗与行账守恒")
    s_sum = f["summary"]
    add(
        f"总输入 {s_sum['input_rows']} 行 · 保留 {s_sum['kept']} 行 · 缺失排除 {s_sum['missing_excluded']} 行 · "
        f"无效隔离 {s_sum['invalid_quarantined']} 行 · 去重合并 {s_sum['dedup_merged']} 行 · "
        f"拟合曲线 {s_sum['curves']} 条 · 异常点 {s_sum['anomalies']} 个"
    )
    shifts = load(w / "distribution_shifts.json")
    clean_rows = []
    for tid, count in accounting.items():
        sh_str = _fmt_inline(shifts.get(tid, {}))
        clean_rows.append([
            tid,
            count.get("input_rows", 0),
            count.get("kept", 0),
            count.get("missing_excluded", 0),
            count.get("invalid_quarantined", 0),
            count.get("dedup_merged", 0),
            sh_str[:160],
        ])
    add(md_table(["表ID", "输入", "保留", "缺失", "无效", "去重", "分布前后变化"], clean_rows))

    section("统计假设检验与批效应摘要")
    assump = as_dict(f.get("assumptions"))
    stat_rows = []
    for tag, av in sorted(assump.items()):
        if tag.startswith("_") or not isinstance(av, dict):
            continue
        sh = as_dict(av.get("shapiro"))
        w_val = sh.get("stat", sh.get("W", "—"))
        p_val = sh.get("p", "—")
        sh_s = f"W={_fmt_brief_num(w_val, 4) if isinstance(w_val, (int, float)) else w_val}, p={_fmt_brief_num(p_val, 3) if isinstance(p_val, (int, float)) else p_val}" if sh else "—"
        gt = as_dict(av.get("group_tests"))
        gt_s = f"sig={gt.get('significant_groups', [])}; paired={gt.get('paired_groups', [])}" if gt else "—"
        bs = as_dict(av.get("batch_shift"))
        bs_s = f"adjusted={bs.get('batch_adjusted')}, ICC={bs.get('icc', '—')}" if bs else "未触发"
        drop_s = str(av.get("control_dropout")) if av.get("control_dropout") else "无"
        stat_rows.append([tag, av.get("n", "—"), sh_s, gt_s, bs_s, drop_s])
    add(md_table(["对象", "有效N", "Shapiro正态性", "组间检验与多重校正", "批间偏置/ICC", "对照脱落"], stat_rows) if stat_rows else "- 无附加统计假设检验记录")

    section("趋势、平台与对照")
    trend_rows = []
    for t in f["result_trends"]:
        infl_s = "; ".join(f"x={ip.get('x')}, Δslope={ip.get('delta_slope', '—')}" for ip in t["inflection_points"]) or "无"
        plat_s = "; ".join(f"{pl.get('window')} (mean={pl.get('mean', '—')})" for pl in t["plateau_intervals"]) or "无"
        trend_rows.append([
            t["table_id"],
            t["metric"],
            t["unit"],
            _fmt_inline(t["series"]),
            t["slope"],
            infl_s,
            plat_s,
            t["control_delta"] if t["control_delta"] is not None else "—",
        ])
    add(md_table(["表ID", "指标", "单位", "序列", "斜率", "转折点", "平台区间", "对照差值"], trend_rows))

    section("离群与局部异常")
    anom_rows = [
        [
            r["anomaly_id"],
            r["source"],
            r["sheet"],
            r["row"],
            _fmt_inline(r["dimensions"]),
            r["metric"],
            r["deviation"],
            r["modified_z"] if r["modified_z"] is not None else "—",
        ]
        for r in f["anomalies"]
    ]
    add(md_table(["异常ID", "来源", "Sheet", "行号", "维度", "指标", "偏差", "Modified Z"], anom_rows) if anom_rows else "- 未检出局部异常点")

    section("候选原因与反证")
    cause_lines = []
    for c in h["causal_hypotheses"]:
        sup_txt = "; ".join(_fmt_ev_item(e) for e in c["supporting_evidence"])
        cnt_txt = "; ".join(_fmt_ev_item(e) for e in c["excluding_or_counter_evidence"])
        cause_lines.append(
            f"{c['evidence_strength_rank']}. [{c['id']}] {c['hypothesis']} | 支持: {sup_txt} | 反证/缺口: {cnt_txt} | 风险警示: {c['correlation_not_causation_risk']}"
        )
    add(md_bullets(cause_lines) if cause_lines else "- 无候选异常归因假说（异常数为 0）")

    section("复核与下轮建议")
    step_rows = [
        [
            x.get("cause_id", "—"),
            x["target_asset_id"],
            x["target_location"],
            x["execution_instruction"],
            x["expected_pass_criteria"],
            x["decision_if_pass"],
            x["decision_if_fail"],
        ]
        for x in h["verification_steps"]
    ]
    add(md_table(["关联原因", "目标资产", "定位", "复核指令", "通过标准", "通过决策", "失败决策"], step_rows))
    follow_lines = [
        f"cause={x.get('cause_id', '—')} | 缺口={x['evidence_gap']} | 新增对照={_fmt_inline(x['controls_added'])} | "
        f"耗时成本={_fmt_inline(x['time_cost_impact'])} | 安全界限={_fmt_inline(x['parameter_safety_bounds'])} | "
        f"人工确认={_fmt_inline(x['human_confirmation_items'])}"
        for x in h["followup_experiments"]
    ]
    add(md_bullets(follow_lines))

    section("图形审计与复算")
    viz = load(w / "viz_audit.json")
    add(f"SVG 逆算审计：max_error={viz.get('max_error')}，校验点={_fmt_inline(viz.get('counts', {}))}。运行 python3 -B repro_exp_analysis.py 复算。")
    for name in ["trend_inflection_and_plateau", "multidim_anomaly_control_chart"]:
        add("![" + name + "](charts/" + name + ".svg)")
    add(
        "```mermaid\ngraph LR\n A[定位偏离] --> B[匹配对照] --> C[查找反证] --> D[独立复测]\n```"
    )

    section("证据链与版本")
    lookup = count_lookup(w, f)

    def render(text):
        filled = template_backfill(text, data)
        require(not verify_exp_numbers(filled, f["summary"], lookup, quotes=all_quotes), "unverified number")
        return filled

    add(render(draft))
    for c in claims:
        tag = "[" + c["id"] + "]"
        require(append or tag in draft or not draft, "missing claim")
        anchors_all = [a for ev in c["evidence"] for a in ev_anchors(ev)]
        quotes_all = [ev_quotes_text(ev) for ev in c["evidence"][:12] if ev_quotes_text(ev)]
        add(
            tag
            + " "
            + render(c["text"]).replace("\n", " ")
            + " · "
            + compact(anchors_all)
            + " · "
            + " / ".join(quotes_all)
        )
    add(
        md_table(
            ["资产ID", "来源", "SHA-256", "状态"],
            [[x.get("asset_id", "—"), x.get("source", "—"), x.get("sha256", "—"), x.get("status", "—")] for x in sources],
        )
    )
    audit = [
        dict(r, claim_ids=compact(sorted(known)))
        for r in f["result_trends"] + f["anomalies"] + f["baseline_noise_assessment"]
    ]
    matrix = [
        dict(
            c,
            steps=[x for x in h["verification_steps"] if x.get("cause_id") == c.get("id")],
            followup=[x for x in h["followup_experiments"] if x.get("cause_id") == c.get("id")],
        )
        for c in h["causal_hypotheses"] or [{}]
    ]
    brief_data = dict(
        data, status=status_of(schema, complete) or ("complete" if complete else "partial")
    )
    brief = make_brief(brief_data)
    artifacts = {
        REPORT: "\n".join(sections),
        "anomaly_and_trend_audit.csv": csv_text(audit),
        "causal_and_verification_matrix.csv": csv_text(matrix),
        BRIEF: brief,
    }
    projected = project(data, schema, complete)
    if full_sink is not None:
        full_sink["result"] = projected
    compacted_res, was_compacted, orig_bytes = _compact_result(projected, schema)
    if full_sink is not None:
        full_sink["compacted"] = was_compacted
        full_sink["orig_bytes"] = orig_bytes
    return compacted_res, artifacts, schema


def main(a):
    w = a.work
    o = a.output
    digs = {}
    inv, p, f, h = parity(w, o, digs=digs)
    case = json.loads(decode(readable(a.case).read_bytes())[0])
    args = [
        case,
        readable(a.draft_report).read_text() if a.draft_report else "",
        a.append_missing_claims,
        load(a.projection) if a.projection else {},
    ]
    m = load(w / "reconciled_exp_metrics.json")
    require(m == reconcile(w, inv, f, h, m["payload"]), "reconcile stale")
    full_box = {}
    result, art, schema = compile_case(w, inv, f, h, m, *args, full_sink=full_box)
    for k, v in art.items():
        write(o / k, v)
    full_path = o / "_index/result_full.json"
    manifest_path = o / "_index/compaction_manifest.json"
    if full_box.get("compacted"):
        full_obj = full_box["result"]
        require(full_box.get("orig_bytes", 0) <= INDEX_MAX_BYTES, "result_full exceeds 20MB")
        index_dir = o / "_index"
        index_files = (
            sum(1 for fp in index_dir.rglob("*") if fp.is_file() and fp not in (full_path, manifest_path))
            if index_dir.is_dir()
            else 0
        )
        require(index_files + 2 <= INDEX_MAX_FILES, "index file count exceeds 200")
        write(full_path, full_obj)
        write(manifest_path, {
            "compacted": True,
            "orig_bytes": full_box.get("orig_bytes", 0),
            "compacted_bytes": _json_utf8_bytes(result),
            "hard_budget_bytes": RESULT_HARD_BYTES,
            "full_ref": "_index/result_full.json",
            "preserved_nonempty_arrays": sorted(k for k, v in full_obj.items() if isinstance(v, list) and v),
        })
    else:
        for stale_p in (full_path, manifest_path):
            if stale_p.exists():
                stale_p.unlink()
        if (o / "_index").is_dir() and not any((o / "_index").iterdir()):
            (o / "_index").rmdir()
    write(w / "compile_inputs.json", args)
    candidate = dict(case_id=inv["case_id"], result=result)
    write(w / "candidate.json", candidate)
    pending_doc = downgrade(result, schema, ["pending audit"])
    if _json_utf8_bytes(pending_doc) > RESULT_HARD_BYTES:
        pending_doc, _, _ = _compact_result_to_budget(pending_doc, schema)
    write(o / "result.json", pending_doc)
    trace(
        w,
        "compile",
        candidate=digest(candidate),
        initial=sha(o / "result.json"),
        inputs=digest(args),
    )
    write(o / TRACE, read_trace(w))
    art_shas = {}
    for name in [REPORT, BRIEF] + sorted(path.name for path in o.glob("*.csv")):
        art_shas[name] = sha(o / name)
    write(
        w / "checkpoints/S05_compile.json",
        dict(
            inv=digs.get("inv") or digest(inv),
            f=digs.get("f") or digest(f),
            h=digs.get("h") or digest(h),
            m=digest(m),
            args=digest(args),
            candidate=digest(candidate),
            result=digest(result),
            art_shas=art_shas,
        ),
    )
    return dict(pending_audit=True)


if __name__ == "__main__":
    cli(parser("case", "output", "draft-report?", "append-missing-claims", "projection?"), main)
