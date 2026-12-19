from common import *
import exp_stats_math as sm


def _schema_fix_hint(path, msg):
    if "control_ref" in path or "control_ref" in msg:
        return "Place 'control_ref' ONLY inside trend_windows[*].control_ref (e.g. [{'window':[0,60],'control_ref':'first','fitting_method':'OLS'}]); remove 'control_ref' from root or table_options.<tid>."
    if "cleaning_rules" in path or "cleaning_rules" in msg:
        return "cleaning_rules allows only {deduplicate, missing, filter}; keep Na/0 out of missing and use {exact_col: keep_val} for filter."
    if "prohibited" in msg:
        return "Remove undeclared key (additionalProperties=false); keep only schema keys from analysis_plan_skeleton.json."
    return "Inspect skeleton_hints.json or analysis_plan_skeleton.json and fix all flagged fields."


def validate(p, inv):
    acc = ErrorAccumulator("plan")
    schema = load(ROOT / "schemas/analysis_plan.schema.json")
    schema_errs = validate_against_contract(p, schema)
    for err in schema_errs:
        text = str(err)
        epath = text.split(" ", 1)[0] if " " in text else "$"
        acc.add("PLAN_SCHEMA", text, path=epath, fix_hint=_schema_fix_hint(epath, text))
    for tid, opts in as_dict(p.get("table_options")).items():
        if not isinstance(opts, dict):
            acc.add("PLAN_SCHEMA", f"table_options.{tid} must be an object", path=f"$.table_options.{tid}", fix_hint="Set table_options.<tid> to an object of per-table overrides.")
            continue
        merged = {**p, **opts}
        for err in validate_against_contract(merged, schema):
            text = str(err)
            epath = text.split(" ", 1)[0] if " " in text else "$"
            root_key = epath[2:].split(".", 1)[0].split("[", 1)[0] if epath.startswith("$.") else ""
            if root_key in opts:
                full_path = f"$.table_options.{tid}.{epath[2:]}" if epath.startswith("$.") else f"$.table_options.{tid}"
                msg = text.replace(epath, full_path, 1) if epath != "$" else text
                acc.add("PLAN_SCHEMA", msg, path=full_path, fix_hint=_schema_fix_hint(full_path, msg))
    c = as_dict(p.get("cleaning_rules"))
    acc.check(
        all(
            str(x) != "Na" and not (re.fullmatch(r"[-+]?0+(?:\.0*)?", str(x)))
            for x in c.get("missing") or []
        ),
        "PROTECTED_SENTINEL",
        "protected sentinel (Na or 0 cannot be treated as missing)",
        path="$.cleaning_rules.missing",
        fix_hint="Remove Na and 0 from cleaning_rules.missing.",
    )
    acc.check(
        set(c) <= {"deduplicate", "missing", "filter"}
        and "Na" not in (c.get("missing") or [])
        and "0" not in (c.get("missing") or []),
        "UNSAFE_CLEANING",
        "unsafe cleaning or fabrication",
        path="$.cleaning_rules",
        fix_hint="Allow only deduplicate, missing, and filter in cleaning_rules.",
    )
    refs = as_dict(p.get("element_bindings"))
    acc.check(
        set(refs) == set(inv["elements"]),
        "MISSING_ELEMENTS",
        "six elements required in element_bindings",
        path="$.element_bindings",
        fix_hint="Bind all 6 keys: " + ", ".join(sorted(inv["elements"])),
    )
    for k, v in refs.items():
        if k in inv["elements"]:
            acc.check(
                bool(v) and (v in inv["elements"][k] or (v == "missing" and not inv["elements"][k])),
                "UNVERIFIED_ELEMENT",
                "unverified " + k,
                path=f"$.element_bindings.{k}",
                fix_hint="Use an exact inventory anchor from elements." + k + " or missing if empty.",
            )
    tws = as_list(p.get("trend_windows"))
    acc.check(bool(tws), "MISSING_TREND", "missing trend_windows", path="$.trend_windows")
    for idx, window in enumerate(tws):
        w_ok = (
            isinstance(window, dict)
            and bool(window.get("control_ref"))
            and window.get("fitting_method") in ("OLS", "hinge", "Theil-Sen")
            and isinstance(window.get("window"), list)
            and len(window["window"]) == 2
            and window["window"][0] <= window["window"][1]
        )
        acc.check(
            w_ok,
            "INVALID_TREND_WINDOW",
            "window/control/method",
            path=f"$.trend_windows[{idx}]",
            fix_hint="Provide window=[lo, hi], control_ref, and fitting_method in (OLS, hinge, Theil-Sen).",
        )
        if isinstance(window, dict):
            acc.check(
                set(window) <= {"window", "control_ref", "fitting_method"},
                "UNDECLARED_TREND_FIELD",
                "undeclared trend fields",
                path=f"$.trend_windows[{idx}]",
            )
    cfg = {**RULE["thresholds"], **as_dict(p.get("anomaly_thresholds"))}
    acc.check(
        cfg["plateau_n"] >= 3
        and cfg["min_n"] >= 3
        and min(cfg["mod_z"], cfg["control_z"], cfg["iqr"]) > 0,
        "INVALID_THRESHOLD",
        "threshold",
        path="$.anomaly_thresholds",
        fix_hint="Ensure plateau_n >= 3, min_n >= 3, and mod_z/control_z/iqr > 0.",
    )
    acc.raise_if_errors()
    return cfg


def header_unit(metric, profiles):
    fams = RULE["units"]
    hint = next(
        (
            h
            for h in (profiles.get(metric, {}).get("unit_hint") or [])
            if any(h in fam for fam in fams.values())
        ),
        None,
    )
    if hint is None:
        mh = re.search(r"[(\[]([^)\]]+)[)\]]", metric)
        if mh and any(mh[1].strip() in fam for fam in fams.values()):
            hint = mh[1].strip()
    stem = re.sub(r"\s*[(\[][^)\]]*[)\]]", "", metric).strip() or metric
    family = next((name for name, fam in fams.items() if hint in fam), None) if hint else None
    return stem, hint, family


def clean(t, p):
    rules = as_dict(p.get("cleaning_rules"))
    missing = set(RULE["missing"] + (rules.get("missing") or []))
    cols = p["dimension_cols"]
    metrics = p["metric_cols"]
    require(set(cols.values()) | set(metrics) <= set(t["columns"]) and metrics, "column mapping")
    for c in t["columns"]:
        if re.fullmatch("(?i)control|group|role|对照", c) and any(
            re.search("(?i)control|blank|positive|negative|对照|空白", x[c]) for x in t["rows"]
        ):
            require(p.get("controls") and c in cols.values(), "control omission")
    counts = dict.fromkeys(
        ["input_rows", "kept", "missing_excluded", "invalid_quarantined", "dedup_merged"], 0
    )
    audit = []
    kept = []
    seen = set()
    before = defaultdict(list)
    units = {u["column"]: u for u in p.get("unit_rules") or []}
    for name in t["columns"]:
        if re.fullmatch("(?i)unit[s]?|单位", name) and len({r[name] for r in t["rows"]}) > 1:
            require(
                all(units.get(c, {}).get("unit_col") == name for c in metrics),
                "mixed unit mapping required",
            )
    for i, row in enumerate(t["rows"], t["first_row"]):
        counts["input_rows"] += 1
        item = dict(row)
        status = "kept"
        reason = ""
        try:
            for c in metrics:
                raw = row[c].strip()
                if re.fullmatch(
                    r"(?i)(?:sat(?:urated)?|over(?:flow)?|overload|ol|[><]\s*ulod)", raw
                ):
                    status = "missing_excluded"
                    reason = "saturated_censored"
                    break
                if raw in missing or raw.startswith(("<", ">")):
                    status = "missing_excluded"
                    reason = (
                        "censored"
                        if raw.startswith(("<", ">"))
                        else ("non_detect" if raw == "ND" else "sentinel" if raw else "blank")
                    )
                    break
                val = sm.dec(raw)
                rule = units.get(c, {})
                u = row[rule["unit_col"]] if rule.get("unit_col") else rule.get("from")
                if rule.get("to") and not u:
                    u = header_unit(c, t.get("profiles") or {})[1]
                if rule and u != rule["to"]:
                    val = sm.convert(val, u, rule["to"], RULE, rule.get("delta", False))
                require(math.isfinite(float(val)), "nonfinite")
                item[c] = str(val)
                before[c].append(float(val))
            if status == "kept":
                if any(not row[c].strip() or row[c] in missing for c in cols.values()):
                    raise ValueError("missing dimension")
                if any(str(row[k]) != str(v) for k, v in as_dict(rules.get("filter")).items()):
                    status = "invalid_quarantined"
                    reason = "filter"
                elif rules.get("deduplicate") and dump(row) in seen:
                    status = "dedup_merged"
                else:
                    seen.add(dump(row))
                    kept.append(dict(item, _row=i))
        except (ValueError, ArithmeticError) as e:
            status = "invalid_quarantined"
            reason = str(e)
        counts[status] += 1
        audit.append(
            dict(table_id=t["table_id"], row=i, status=status, reason=reason, original=row)
        )
    require(counts["input_rows"] == sum(counts.values()) - counts["input_rows"], "row balance")
    return (
        kept,
        audit,
        counts,
        {
            c: dict(before=sm.spread(before[c]), after=sm.spread([float(r[c]) for r in kept]))
            for c in metrics
        },
    )


def bucket(rows, key):
    groups = defaultdict(list)
    for r in rows:
        groups[key(r)].append(r)
    return groups


def group_inference(rows, dims, ctrl_flag, fval, xval, dim_of, controls, cfg):
    tests = []
    paired_groups = set()
    sig_groups = set()
    non_sig_groups = set()
    ctrl_by_sample = {}
    if "group" not in dims or not controls:
        return tests, paired_groups, sig_groups, non_sig_groups, ctrl_by_sample
    ctrl_rows = [r for r in rows if ctrl_flag[r["_row"]]]
    group_vals = sorted({dim_of[r["_row"]]["group"] for r in rows if not ctrl_flag[r["_row"]]})
    if not group_vals:
        return tests, paired_groups, sig_groups, non_sig_groups, ctrl_by_sample
    csample = defaultdict(list)
    if "sample" in dims:
        for r in ctrl_rows:
            csample[(xval(r), dim_of[r["_row"]]["sample"])].append(fval[r["_row"]])
    ctrl_by_sample = {k: sm.median(v) for k, v in csample.items()}
    cx = bucket(ctrl_rows, xval)
    for gv in group_vals:
        grows = [r for r in rows if not ctrl_flag[r["_row"]] and dim_of[r["_row"]]["group"] == gv]
        for x, grs in bucket(grows, xval).items():
            crs = cx.get(x, [])
            if not crs:
                continue
            shared = []
            if "sample" in dims:
                gs = {dim_of[r["_row"]]["sample"]: r for r in grs}
                cs = {dim_of[r["_row"]]["sample"]: r for r in crs}
                shared = sorted(set(gs) & set(cs))
            if len(shared) >= cfg["min_n"]:
                paired_groups.add(gv)
                diffs = [fval[gs[s]["_row"]] - fval[cs[s]["_row"]] for s in shared]
                gvals = [fval[gs[s]["_row"]] for s in shared]
                sh = sm.shapiro(gvals)
                nonnormal = sh.get("p") is not None and sh["p"] < 0.05
                res = sm.ranktest(diffs) if nonnormal else sm.ttest(diffs)
                method = "wilcoxon_signed_rank" if nonnormal else "ttest_paired"
                tests.append(dict(group=gv, x=x, paired=True, method=method, normality=sh, result=res))
            else:
                gvals = [fval[r["_row"]] for r in grs]
                cvals = [fval[r["_row"]] for r in crs]
                if len(gvals) < 2 or len(cvals) < 2:
                    continue
                sh = sm.shapiro(gvals)
                nonnormal = sh.get("p") is not None and sh["p"] < 0.05
                res = sm.ranktest(gvals, cvals) if nonnormal else sm.ttest(gvals, cvals)
                method = "mann_whitney_u" if nonnormal else "ttest"
                tests.append(dict(group=gv, x=x, paired=False, method=method, normality=sh, result=res))
    valid = [i for i, t in enumerate(tests) if t["result"].get("p_raw") is not None]
    praw = [tests[i]["result"]["p_raw"] for i in valid]
    bh = sm.fdr_bh(praw)
    holm = sm.holm_bonferroni(praw)
    for j, i in enumerate(valid):
        tests[i]["p_adj_fdr_bh"] = bh[j]
        tests[i]["p_adj_holm"] = holm[j]
        if bh[j] <= 0.05 or holm[j] <= 0.05:
            sig_groups.add(tests[i]["group"])
    non_sig_groups = set(group_vals) - sig_groups
    return tests, paired_groups, sig_groups, non_sig_groups, ctrl_by_sample


def batch_shift(rows, dims, fval, xval, dim_of, by, q):
    explicit_by = q.get("baseline_by")
    if "batch" not in dims or (explicit_by is not None and "batch" not in explicit_by):
        return False, None, {}, {}
    batches = sorted({dim_of[r["_row"]]["batch"] for r in rows})
    if len(batches) < 2:
        return False, None, {}, {}
    cellkeys = [k for k in ["timepoint", "group", "estimator"] if k in dims]
    bg = defaultdict(list)
    for g in bucket(rows, lambda r: tuple(dim_of[r["_row"]][k] for k in cellkeys)).values():
        med = sm.median([fval[r["_row"]] for r in g])
        for r in g:
            bg[dim_of[r["_row"]]["batch"]].append(fval[r["_row"]] - med)
    groups = [bg[b] for b in batches if bg[b]]
    if len(groups) < 2 or sum(map(len, groups)) <= len(groups):
        return False, None, {}, {}
    vp = sm.variance_parts(groups)
    offsets = {b: sm.median(bg[b]) for b in batches if bg[b]}
    maxdiff = max(offsets.values()) - min(offsets.values())
    pv = vp.get("p_value")
    kp = vp.get("kruskal_p")
    icc = vp.get("icc")
    triggered = (
        pv is not None
        and pv < 0.01
        and ((kp is not None and kp < 0.01) or (icc is not None and icc > 0.1))
        and maxdiff > 0
    )
    if not triggered:
        return False, None, {}, {}
    info = dict(vp, batch_adjusted=True, batch_offsets=offsets)
    bg_offsets = {}
    bg_timepoints = {}
    if "group" in dims:
        for gv in {dim_of[r["_row"]]["group"] for r in rows}:
            med_by_b = {}
            for b in batches:
                vs = [
                    fval[r["_row"]]
                    for r in rows
                    if dim_of[r["_row"]]["batch"] == b and dim_of[r["_row"]]["group"] == gv
                ]
                if vs:
                    med_by_b[b] = sm.median(vs)
                    bg_timepoints[(b, gv)] = len(
                        {
                            xval(r)
                            for r in rows
                            if dim_of[r["_row"]]["batch"] == b and dim_of[r["_row"]]["group"] == gv
                        }
                    )
            if med_by_b:
                ref = sm.median(list(med_by_b.values()))
                for b, m in med_by_b.items():
                    bg_offsets[(b, gv)] = m - ref
    return True, info, bg_offsets, bg_timepoints


def assess(v, base, cfg, ctrl, bounds, v_dec=None, base_dec=None, ctrl_dec=None):
    if v_dec is not None and base_dec is not None and base_dec.get("median_dec") is not None:
        d = float(v_dec - base_dec["median_dec"])
    else:
        d = v - base["median"]
    iqr = base["q3"] - base["q1"]
    mod = 0.67448975 * d / base["mad"] if base["mad"] else None
    low = base["q1"] - cfg["iqr"] * iqr
    high = base["q3"] + cfg["iqr"] * iqr
    if ctrl_dec is not None and ctrl_dec.get("median_dec") is not None and v_dec is not None and ctrl.get("sd"):
        cz = float(v_dec - ctrl_dec["median_dec"]) / ctrl["sd"]
    else:
        cz = (v - ctrl["mean"]) / ctrl["sd"] if ctrl.get("sd") else None
    outside = bool(bounds and not bounds[0] <= v <= bounds[1])
    noise = abs(d) <= cfg["min_delta"]
    enough = base["n"] >= cfg["min_n"]
    signal = abs(mod) > cfg["mod_z"] if mod != None else (v < low or v > high) if iqr else False
    if cz != None and ctrl["n"] >= cfg["min_n"]:
        signal = signal or abs(cz) > cfg["control_z"]
    if enough and base["mad"] == 0 and iqr == 0 and abs(d) > max(
        cfg["min_delta"], 1e-12 * max(1.0, abs(base["median"]))
    ):
        signal = True
        mod = None
    unknown = not enough or (not base["mad"] and not iqr and not noise and cz == None and not signal)
    flag = (
        "true_anomaly"
        if outside or enough and not noise and signal
        else "missing_or_ambiguous" if unknown else "normal_baseline_fluctuation"
    )
    return dict(
        value=v,
        n=base["n"],
        baseline=base["median"],
        deviation=d,
        modified_z=mod,
        control_z=cz,
        iqr_fence=[low, high],
        threshold=cfg["mod_z"],
        out_of_range=outside,
        status=flag,
    )


def compute(inv, p):
    cfg = validate(p, inv)
    ids = list(p.get("target_assets") or [])
    cohort = {}
    for c in inv["trace_cohorts"]:
        if c["cohort_id"] in (p.get("trace_cohorts") or []):
            ids += c["table_ids"]
            cohort.update(dict.fromkeys(c["table_ids"], c["cohort_id"]))
    tables = [t for t in inv["tables"] if t["table_id"] in ids or t["asset_id"] in ids]
    require(
        tables and set(ids) <= {v for t in tables for v in (t["asset_id"], t["table_id"])},
        "target tables",
    )
    refs = p["element_bindings"]
    trends = []
    points = []
    audit = []
    art = {}
    counts = {}
    shifts = {}
    parts = {}
    assumptions = {}
    issues = []
    advisory = []
    statistical_tests = {}
    multiple_testing = {}
    table_qs = {}
    unit_members = defaultdict(list)
    for t in tables:
        tid = t["table_id"]
        qt = {**p, **as_dict(as_dict(p.get("table_options")).get(tid))}
        table_qs[tid] = qt
        explicit = {u["column"]: u for u in qt.get("unit_rules") or []}
        for metric in qt["metric_cols"]:
            stem, hu, fam = header_unit(metric, t.get("profiles") or {})
            rule = explicit.get(metric)
            eff_u = rule.get("to") if rule else hu
            fam_name = (
                next((name for name, fam in RULE["units"].items() if eff_u in fam), None)
                if eff_u
                else None
            )
            if eff_u and fam_name:
                unit_members[(stem, fam_name)].append(
                    dict(table_id=tid, metric=metric, unit=eff_u, explicit=bool(rule))
                )
    unit_groups = {}
    for (stem, fam_name), members in unit_members.items():
        if len({m["unit"] for m in members}) < 2 or len({m["table_id"] for m in members}) < 2:
            continue
        target = next((m["unit"] for m in members if m["explicit"]), None)
        if target is None:
            m0 = (p.get("metric_cols") or [""])[0]
            hu0 = header_unit(m0, tables[0].get("profiles") or {})[1]
            target = hu0 if hu0 and hu0 in RULE["units"][fam_name] else members[0]["unit"]
        conversions = []
        for m in members:
            if m["explicit"] or m["unit"] == target:
                continue
            qt = table_qs[m["table_id"]]
            qt["unit_rules"] = (qt.get("unit_rules") or []) + [
                {"column": m["metric"], "from": m["unit"], "to": target, "delta": False}
            ]
            conversions.append(
                dict(table_id=m["table_id"], metric=m["metric"], from_unit=m["unit"], to_unit=target)
            )
        unit_groups[(stem, fam_name)] = dict(
            stem=stem,
            family=fam_name,
            target_unit=target,
            members={(m["table_id"], m["metric"]): m for m in members},
            conversions=conversions,
        )
    for t in tables:
        tid = t["table_id"]
        q = table_qs[tid]
        cfg = validate(q, inv)
        flt = as_dict(as_dict(q.get("cleaning_rules")).get("filter"))
        bad_flt = [k for k in flt if k not in set(t["columns"])]
        if bad_flt:
            f_acc = ErrorAccumulator("plan")
            opts_t = as_dict(as_dict(p.get("table_options")).get(tid))
            fpath = f"$.table_options.{tid}.cleaning_rules.filter" if "cleaning_rules" in opts_t else "$.cleaning_rules.filter"
            f_acc.add(
                "INVALID_CLEANING_FILTER",
                f"cleaning_rules.filter key(s) {bad_flt} not in {tid} columns {t['columns']}",
                path=fpath,
                fix_hint="Omit cleaning_rules.filter (missing tokens in cleaning_rules.missing are already excluded) or use {exact_column: keep_value}.",
            )
            f_acc.raise_if_errors()
        rows, changes, counts[tid], shifts[tid] = clean(t, q)
        audit.extend(changes)
        art["cleaned_tables/" + tid + ".csv"] = csv_text(rows, t["columns"] + ["_row"])
        if any(ch["reason"].startswith("dimension mismatch") for ch in changes):
            issues.append("unknown_unit " + tid)
        if not rows:
            issues.append("empty_after_filter " + tid)
            continue
        dims = q["dimension_cols"]

        def key(r, names):
            return tuple(r[dims[k]] for k in names)

        parsed_x = {}
        parsed_dt = {}
        for r in rows:
            raw = (
                r[dims["timepoint"]]
                if "timepoint" in dims
                else r[dims["split"]] if "split" in dims else str(r["_row"])
            )
            raw = re.sub(r"(?i)^(?:split|fold|cycle|s)[ _-]*(?=\d)", "", raw.strip())
            raw = re.sub(r"(?i)\s*min$", "", raw).strip()
            hm = re.fullmatch(r"(\d{1,3}):(\d{2})(?::(\d{2}(?:\.\d+)?))?", raw)
            if hm:
                parsed_x[r["_row"]] = (
                    int(hm[1]) * 60 + int(hm[2]) + (float(hm[3]) if hm[3] else 0.0) / 60.0
                )
                continue
            try:
                parsed_dt[r["_row"]] = datetime.datetime.fromisoformat(raw)
            except ValueError:
                v = float(raw)
                require(math.isfinite(v), "x axis")
                parsed_x[r["_row"]] = v
        if parsed_dt:
            origin = min(parsed_dt.values())
            for rr, dt in parsed_dt.items():
                parsed_x[rr] = (dt - origin).total_seconds() / 60.0

        def xval(r):
            return parsed_x[r["_row"]]

        by = q.get("baseline_by")
        if by == None:
            by = [k for k in ["timepoint", "group", "batch", "estimator"] if k in dims]
        series = q.get("series_by")
        if series == None:
            series = [k for k in ["group", "batch", "estimator"] if k in dims]
        controls = q.get("controls") or []

        def control(r):
            return any(all(r[dims[k]] == v for k, v in spec.items()) for spec in controls)

        for c in t["columns"]:
            if re.fullmatch("(?i)control|group|role|对照", c):
                require(
                    all(
                        control(r)
                        for r in rows
                        if re.fullmatch("(?i)control|blank|positive|negative|对照|空白", r[c])
                    ),
                    "control omission",
                )
        for spec in controls:
            require(
                spec and any(all(r[dims[k]] == v for k, v in spec.items()) for r in rows),
                "missing control",
            )
        sat_keys = set()
        for ch in changes:
            if ch["reason"] == "saturated_censored":
                orig = ch["original"]
                if all(dims[k] in orig for k in series):
                    sat_keys.add(tuple(orig[dims[k]] for k in series))
        if not controls and "group" in dims:
            advisory.append(tid + " control missing / 对照缺失 (controls=[] declared)")
        for metric in q["metric_cols"]:
            dval = {r["_row"]: sm.dec(r[metric]) for r in rows}
            fval = {r["_row"]: float(r[metric]) for r in rows}
            ctrl_flag = {r["_row"]: control(r) for r in rows}
            dim_of = {r["_row"]: {k: r[c] for k, c in dims.items()} for r in rows}

            def value(r):
                return fval[r["_row"]]

            unit = next(
                (x["to"] for x in q.get("unit_rules") or [] if x["column"] == metric),
                None,
            )
            if unit is None:
                unit = header_unit(metric, t["profiles"])[1] or "unspecified"
            meta = dict(
                table_id=tid,
                asset_id=t["asset_id"],
                source=t["source"],
                sheet=t["sheet"],
                metric=metric,
                unit=unit,
                element_refs=refs,
            )
            tag = tid + ":" + metric
            controls_at = bucket([r for r in rows if ctrl_flag[r["_row"]]], xval)
            control_mean = {x: sm.mean([fval[r["_row"]] for r in g]) for x, g in controls_at.items()}
            control_count = {x: len(g) for x, g in controls_at.items()}
            control_med_dec = {
                x: sm.median_dec([dval[r["_row"]] for r in g]) for x, g in controls_at.items()
            }
            control_mean_dec = {}
            for xv, g in controls_at.items():
                with sm.localcontext() as dctx:
                    dctx.prec = max(sm.getcontext().prec, 36)
                    control_mean_dec[xv] = sum(dval[r["_row"]] for r in g) / sm.D(len(g))
            assumptions[tag] = dict(
                n=len(rows),
                constant=len(set(fval.values())) == 1,
                shapiro=sm.shapiro(list(fval.values())),
                independence="unverified; descriptive only",
            )
            if controls:
                sample_xs = {xval(r) for r in rows if not ctrl_flag[r["_row"]]}
                missing_ctrl = sorted(x for x in sample_xs if x not in control_mean)
                if missing_ctrl:
                    assumptions[tag]["control_dropout"] = missing_ctrl
                    advisory.append(
                        f"{tid}: control dropout / control missing at x={missing_ctrl} (对照脱落)"
                    )
                if control_count and max(control_count.values()) < 2:
                    assumptions[tag]["insufficient_control"] = True
            bounds = as_dict(q.get("metric_bounds")).get(metric)
            group_tests, paired_groups, sig_groups, non_sig_groups, ctrl_by_sample = group_inference(
                rows, dims, ctrl_flag, fval, xval, dim_of, controls, cfg
            )
            paired_active = bool(paired_groups) and "group" not in by and "sample" in dims
            diff_of = {}
            if paired_active:
                for r in rows:
                    rr = r["_row"]
                    if ctrl_flag[rr]:
                        diff_of[rr] = 0.0
                    elif (xval(r), dim_of[rr]["sample"]) in ctrl_by_sample:
                        diff_of[rr] = fval[rr] - ctrl_by_sample[(xval(r), dim_of[rr]["sample"])]
            statistical_tests[tag] = group_tests
            multiple_testing[tag] = {
                "fdr_bh": [t.get("p_adj_fdr_bh") for t in group_tests],
                "holm_bonferroni": [t.get("p_adj_holm") for t in group_tests],
                "n_tests": len(group_tests),
                "methods": ["fdr_bh", "holm_bonferroni"],
            }
            if group_tests:
                assumptions[tag]["group_tests"] = {
                    "paired_groups": sorted(paired_groups),
                    "significant_groups": sorted(sig_groups),
                    "non_significant_groups": sorted(non_sig_groups),
                    "nonparametric_available": True,
                    "dispatch_rule": {
                        "non_normal": "ranktest (wilcoxon_signed_rank / mann_whitney_u)",
                        "normal": "ttest",
                    },
                }
            batch_adjust, batch_info, bg_offsets, bg_timepoints = batch_shift(
                rows, dims, fval, xval, dim_of, by, q
            )
            pool_by = [k for k in by if k != "batch"]
            pool_bases = {}
            pool_ctrls = {}
            corr_bases = {}
            if "batch" in by:
                for pk, prs in bucket(rows, lambda r: key(r, pool_by)).items():
                    pool_bases[pk] = sm.spread_dec([dval[r["_row"]] for r in prs])
                    pc = [r for r in prs if ctrl_flag[r["_row"]]]
                    pool_ctrls[pk] = (
                        sm.spread_dec([dval[r["_row"]] for r in pc]) if pc else dict(n=0)
                    )
                    if batch_adjust:
                        corr_bases[pk] = sm.spread_dec(
                            [
                                dval[r["_row"]]
                                - sm.dec(str(bg_offsets.get((dim_of[r["_row"]]["batch"], dim_of[r["_row"]].get("group")), 0.0)))
                                for r in prs
                            ]
                        )
            residuals = defaultdict(lambda: defaultdict(list))
            cells = {}
            aby = by
            if "batch" in by and q.get("baseline_by") is None and not batch_adjust:
                aby = pool_by
            for g in bucket(rows, lambda r: key(r, aby)).values():
                base = sm.spread_dec([dval[r["_row"]] for r in g])
                ctrl_rows = [r for r in g if ctrl_flag[r["_row"]]]
                ctrl = (
                    sm.spread_dec([dval[r["_row"]] for r in ctrl_rows])
                    if ctrl_rows
                    else dict(n=0)
                )
                vals = [fval[r["_row"]] for r in g]
                modes = (
                    None
                    if (batch_adjust or paired_active)
                    else sm.detect_modes(vals, cfg["min_n"])
                )
                if modes:
                    assumptions[tag].setdefault("bimodal_buckets", []).append(list(key(g[0], aby)))
                bcell = {}
                if batch_adjust:
                    for b, brs in bucket(g, lambda r: dim_of[r["_row"]]["batch"]).items():
                        bctrl = [r for r in brs if ctrl_flag[r["_row"]]]
                        bcell[b] = (
                            sm.spread_dec([dval[r["_row"]] for r in brs]),
                            sm.spread_dec([dval[r["_row"]] for r in bctrl]) if bctrl else dict(n=0),
                            len(brs),
                        )
                dbase = None
                gdiff = {}
                if paired_active:
                    dbase = sm.spread_dec([sm.dec(str(diff_of.get(r["_row"], 0.0))) for r in g])
                    for gv in {dim_of[r["_row"]]["group"] for r in g}:
                        gd = [
                            diff_of[r["_row"]]
                            for r in g
                            if dim_of[r["_row"]]["group"] == gv and r["_row"] in diff_of
                        ]
                        if gd:
                            gdiff[gv] = sm.spread_dec([sm.dec(str(x)) for x in gd])
                cells[key(g[0], aby)] = (base, ctrl, ctrl_rows, modes, bcell, dbase, gdiff)
            for g in bucket(rows, lambda r: key(r, pool_by)).values():
                for r in g:
                    base, ctrl, ctrl_rows, modes, bcell, dbase, gdiff = cells[key(r, aby)]
                    rr = r["_row"]
                    v = fval[rr]
                    vd = dval[rr]
                    dim = dim_of[rr]
                    for k, z in dim.items():
                        residuals[k][z].append(v - base["median"])
                    if batch_adjust:
                        b = dim["batch"]
                        bs, bctrl, bn = bcell[b]
                        if bn >= cfg["min_n"]:
                            test = assess(v, bs, cfg, bctrl, bounds, v_dec=vd, base_dec=bs, ctrl_dec=bctrl if bctrl.get("n") else None)
                        else:
                            off = bg_offsets.get((b, dim.get("group")), 0.0)
                            cb = corr_bases.get(key(r, pool_by), bs)
                            vc = v - off
                            test = assess(vc, cb, cfg, dict(n=0), bounds, v_dec=vd - sm.dec(str(off)), base_dec=cb)
                            ciqr = cb["q3"] - cb["q1"]
                            test["value"] = v
                            test["baseline"] = cb["median"] + off
                            test["iqr_fence"] = [cb["q1"] - cfg["iqr"] * ciqr + off, cb["q3"] + cfg["iqr"] * ciqr + off]
                    elif paired_active and rr in diff_of:
                        dv = diff_of[rr]
                        test = assess(dv, dbase, cfg, dict(n=0), bounds, v_dec=sm.dec(str(dv)), base_dec=dbase)
                        test["value"] = v
                        gv = dim["group"]
                        if not ctrl_flag[rr] and gv in non_sig_groups and test["status"] == "true_anomaly":
                            gd = gdiff.get(gv)
                            local = bool(gd and gd.get("mad") and abs(0.67448975 * (dv - gd["median"]) / gd["mad"]) > cfg["mod_z"])
                            if not local:
                                test["status"] = "normal_baseline_fluctuation"
                    elif modes:
                        nearest = min(modes, key=lambda c: abs(v - sm.median(c)))
                        mb = sm.spread_dec([sm.dec(str(x)) for x in nearest])
                        test = assess(v, mb, cfg, dict(n=0), bounds, v_dec=vd, base_dec=mb)
                    else:
                        ubase, uctrl = base, ctrl
                        if base["n"] < cfg["min_n"] and "batch" in by:
                            pb = pool_bases.get(key(r, pool_by))
                            if pb and pb["n"] >= cfg["min_n"]:
                                ubase = pb
                                uctrl = pool_ctrls.get(key(r, pool_by), dict(n=0))
                        test = assess(v, ubase, cfg, uctrl, bounds, v_dec=vd, base_dec=ubase, ctrl_dec=uctrl if uctrl.get("n") else None)
                        if abs(v) > 1e15 and not ctrl_flag[rr] and xval(r) in control_med_dec:
                            cm = control_med_dec[xval(r)]
                            test["deviation"] = float(vd - cm)
                            test["baseline"] = float(cm)
                    points.append(
                        dict(
                            meta,
                            **test,
                            dimensions=dim,
                            row=rr,
                            control=ctrl_flag[rr],
                            x=xval(r),
                            baseline_by=by,
                            point_id=f"P{len(points)+1:05}",
                        )
                    )
            parts[tag] = {k: sm.variance_parts(list(g.values())) for k, g in residuals.items()}
            if batch_info:
                parts[tag]["batch"] = batch_info
            for k, g in residuals.items():
                gl = list(g.values())
                if len(gl) >= 2 and all(len(x) >= 2 for x in gl):
                    lv = sm.levene(gl)
                    parts[tag][k]["levene"] = lv
                    assumptions[tag].setdefault("levene", {})[k] = lv
            if "split" in dims and "estimator" in dims:
                parts[tag]["fold_means"] = {
                    dump(k): sm.mean(map(value, g))
                    for k, g in bucket(rows, lambda r: key(r, ["split", "estimator"])).items()
                }
            for keys, rs in bucket(rows, lambda r: key(r, series)).items():
                xs_all = sorted(xval(r) for r in rs)
                seq_x = [xval(r) for r in rs]
                steps = [xs_all[i + 1] - xs_all[i] for i in range(len(xs_all) - 1) if xs_all[i + 1] > xs_all[i]]
                med_step = sm.median(steps) if steps else 0.0
                ts_diag = dict(
                    duplicate_timestamps=len(xs_all) != len(set(xs_all)),
                    non_monotonic=any(seq_x[i + 1] < seq_x[i] for i in range(len(seq_x) - 1)),
                    gap_jump=bool(med_step > 0 and any(s > 3 * med_step for s in steps)),
                )
                ts_bad = any(ts_diag.values())
                if ts_bad:
                    assumptions[tag].setdefault("timestamp_diagnostics", {})[dump(keys)] = ts_diag
                    advisory.append(f"{tid}: timestamp anomaly {dump(keys)} duplicate/non_monotonic/gap (时间戳跳变)")
                for window in q["trend_windows"]:
                    lo, hi = window["window"]
                    seq = bucket([r for r in rs if lo <= xval(r) <= hi], xval)
                    if not seq:
                        issues.append("empty_after_filter " + tag + " window")
                        continue
                    x = sorted(seq)
                    y_dec = [sm.median_dec([dval[r["_row"]] for r in seq[v]]) for v in x]
                    big_dec = max(abs(v) for v in y_dec) > sm.D("1e15")
                    if big_dec:
                        fit = sm.trend_dec(x, y_dec, cfg)
                        y = [float(v) for v in y_dec]
                    else:
                        y = [sm.median([fval[r["_row"]] for r in seq[v]]) for v in x]
                        fit = sm.trend(x, y, cfg)
                    ref = control_mean.get(x[-1]) if controls else None
                    if big_dec and ref != None and x[-1] in control_mean_dec:
                        delta = float(y_dec[-1] - control_mean_dec[x[-1]])
                    else:
                        delta = y[-1] - ref if ref != None else None
                    sat = keys in sat_keys
                    if sat:
                        fit["plateau_intervals"] = []
                    for interval in fit["plateau_intervals"]:
                        if big_dec and ref != None and x[-1] in control_mean_dec and "_mean_shifted" in interval:
                            with sm.localcontext() as dctx:
                                dctx.prec = max(sm.getcontext().prec, 36)
                                interval["control_delta"] = float(
                                    min(y_dec) + sm.D(str(interval["_mean_shifted"])) - control_mean_dec[x[-1]]
                                )
                        else:
                            interval["control_delta"] = (
                                interval["mean"] - ref if ref != None else None
                            )
                        interval.pop("_mean_shifted", None)
                        interval.pop("_median_shifted", None)
                    trends.append(
                        dict(
                            meta,
                            **window,
                            **fit,
                            series=dict(zip(series, keys)),
                            control_value=ref,
                            control_delta=delta,
                            control_percent=100 * delta / abs(ref) if ref else None,
                            cohort=cohort.get(tid),
                            saturated=sat,
                            timestamp_anomalies=ts_diag if ts_bad else None,
                        )
                    )
    # For aligned traces with one point per abscissa, use only homologous
    # files at the same coordinate, unit and declared peer dimensions.
    trace_points = [r for r in points if r["table_id"] in cohort and r["n"] == 1]
    for group in bucket(
        trace_points,
        lambda r: (
            cohort[r["table_id"]],
            r["metric"],
            r["unit"],
            r["x"],
            tuple((k, r["dimensions"][k]) for k in r["baseline_by"] if k != "batch"),
        ),
    ).values():
        if len({r["table_id"] for r in group}) != len(group) or len(group) < cfg["min_n"]:
            continue
        base = sm.spread_dec([sm.dec(str(r["value"])) for r in group])
        for r in group:
            if not r["out_of_range"]:
                r.update(assess(r["value"], base, cfg, dict(n=0), None, v_dec=sm.dec(str(r["value"])), base_dec=base))
                r["peer_cohort"] = cohort[r["table_id"]]
    for label, ts in bucket(
        [t for t in trends if t["cohort"]],
        lambda t: (t["cohort"], t["metric"], dump(t["series"]), dump(t["window"])),
    ).items():
        base = sm.spread_dec([sm.dec(str(t["peak"])) for t in ts])
        for t in ts:
            t["peak_assessment"] = assess(t["peak"], base, cfg, dict(n=0), None, v_dec=sm.dec(str(t["peak"])), base_dec=base)
    for (stem, fam_name), info in unit_groups.items():
        member_points = [r for r in points if (r["table_id"], r["metric"]) in info["members"]]
        medians = {}
        for (tid, metric), rs in bucket(member_points, lambda r: (r["table_id"], r["metric"])).items():
            medians[tid] = float(sm.median_dec([sm.dec(str(r["value"])) for r in rs]))
        inter_delta = max(medians.values()) - min(medians.values()) if medians else None
        assumptions.setdefault("unit_normalizations", []).append(
            dict(
                stem=stem,
                family=fam_name,
                target_unit=info["target_unit"],
                conversions=info["conversions"],
                table_medians=medians,
            )
        )
        assumptions.setdefault("cross_table_unit_diffs", []).append(
            dict(stem=stem, unit=info["target_unit"], table_medians=medians, inter_table_delta=inter_delta)
        )
        for cell in bucket(
            member_points,
            lambda r: (
                r["unit"],
                r["x"],
                tuple((k, r["dimensions"][k]) for k in r["baseline_by"] if k != "batch"),
            ),
        ).values():
            tids = {r["table_id"] for r in cell}
            if len(tids) < 2:
                continue
            if len(cell) >= cfg["min_n"]:
                base = sm.spread_dec([sm.dec(str(r["value"])) for r in cell])
                for r in cell:
                    if not r["out_of_range"]:
                        r.update(assess(r["value"], base, cfg, dict(n=0), None, v_dec=sm.dec(str(r["value"])), base_dec=base))
            for tid in sorted(tids):
                trs = [r for r in cell if r["table_id"] == tid]
                others = [r for r in cell if r["table_id"] != tid]
                if len(others) < cfg["min_n"]:
                    continue
                ob = sm.spread_dec([sm.dec(str(r["value"])) for r in others])
                tmed = sm.median_dec([sm.dec(str(r["value"])) for r in trs])
                probe = assess(float(tmed), ob, cfg, dict(n=0), None, v_dec=tmed, base_dec=ob)
                if probe["status"] != "true_anomaly":
                    continue
                for r in trs:
                    if not r["out_of_range"]:
                        r.update(assess(r["value"], ob, cfg, dict(n=0), None, v_dec=sm.dec(str(r["value"])), base_dec=ob))
                        r["cross_table_unit_peer"] = True
    for r in points:
        if r["status"] == "true_anomaly":
            r["anomaly_id"] = "X" + r["point_id"][1:]
    assumptions["_advisory_issues"] = advisory
    total = {k: sum(c[k] for c in counts.values()) for k in next(iter(counts.values()))}
    total.update(curves=len(trends), anomalies=sum("anomaly_id" in r for r in points))
    result = dict(
        summary=total,
        anomalies=[r for r in points if "anomaly_id" in r],
        baseline_noise_assessment=[r for r in points if "anomaly_id" not in r],
        result_trends=trends,
        variance_components=parts,
        assumptions=assumptions,
        thresholds=validate(p, inv),
        blocking_issues=issues,
        ambiguities_retained=inv["ambiguities_retained"],
        element_refs=refs,
        statistical_tests=statistical_tests,
        multiple_testing=multiple_testing,
    )
    art.update(
        {
            "row_accounting.json": counts,
            "distribution_shifts.json": shifts,
            "_audit/row_changes.json": audit,
            "assumptions.json": assumptions,
        }
    )
    return strip_private_raw_fields(result), art


def snippet(f):
    return "\n".join(
        [dump(f["summary"])]
        + [
            t["table_id"]
            + " "
            + t["metric"]
            + " "
            + dump(
                {k: t[k] for k in ["series", "slope", "inflection_points", "plateau_intervals"]}
            )
            for t in f["result_trends"][:4]
        ]
        + [r["anomaly_id"] + " " + dump(r["dimensions"]) for r in f["anomalies"][:10]]
    )


def main(a):
    w = a.work
    p = load(a.plan)
    inv = load(w / "exp_inventory.json")
    f, art = compute(inv, p)
    for k, v in art.items():
        write(w / k, v)
        if k.startswith("cleaned_tables/"):
            write(a.output / k, v)
    write(w / "analysis_plan_lock.json", p)
    write(w / "trend_and_anomaly_frozen.json", f)
    write(w / "verified_exp_snippet.md", snippet(f))
    art_shas = {
        k: digest((v if isinstance(v, str) else dump(v) + "\n").encode())
        for k, v in art.items()
    }
    lock = dict(plan=digest(p), result=digest(f), inventory=digest(inv), art_shas=art_shas)
    write(w / "checkpoints/S01_S02_trend_anomaly.json", lock)
    diffs = []
    if not a.stdlib_only and len(f["result_trends"]) <= 60:
        try:
            from scipy.stats import linregress

            for t in f["result_trends"]:
                if t["n"] > 1:
                    diffs.append(abs(linregress(*zip(*t["points"])).slope - t["slope"]))
        except ImportError:
            pass
    write(w / "crosscheck.json", dict(scipy_crosscheck_max_diff=max(diffs, default=None)))
    trace(w, "trend_anomaly", **lock)
    if f["blocking_issues"]:
        write(
            a.output / "result.json",
            dict(f, status="partial", case_id=inv["case_id"], uncertainty=f["blocking_issues"]),
        )
        from root_cause_and_followup_verifier import charts

        charts(w, a.output, f, True)
        raise ValueError(f["blocking_issues"])
    return f["summary"]


if __name__ == "__main__":
    cli(parser("plan", "stdlib-only"), main)
