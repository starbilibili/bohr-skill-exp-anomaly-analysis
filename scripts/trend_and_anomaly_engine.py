from common import *
import exp_stats_math as sm


def validate(p, inv):
    errors = validate_against_contract(p, load(ROOT / "schemas/analysis_plan.schema.json"))
    require(not errors, errors)
    c = as_dict(p.get("cleaning_rules"))
    require(
        all(
            str(x) != "Na" and not (re.fullmatch(r"[-+]?0+(?:\.0*)?", str(x)))
            for x in c.get("missing") or []
        ),
        "protected sentinel",
    )
    require(
        set(c) <= set(["deduplicate", "missing", "filter"])
        and "Na" not in (c.get("missing") or [])
        and "0" not in (c.get("missing") or []),
        "unsafe cleaning or fabrication",
    )
    refs = p["element_bindings"]
    require(set(refs) == set(inv["elements"]), "six elements")
    for k, v in refs.items():
        require(
            v and (v in inv["elements"][k] or v == "missing" and not inv["elements"][k]),
            "unverified " + k,
        )
    for window in p["trend_windows"]:
        require(
            window.get("control_ref")
            and window["fitting_method"] in ("OLS", "hinge", "Theil-Sen")
            and len(window["window"]) == 2
            and window["window"][0] <= window["window"][1],
            "window/control/method",
        )
    require(p["trend_windows"], "missing trend")
    require(
        all(
            set(x) <= set(["window", "control_ref", "fitting_method"]) for x in p["trend_windows"]
        ),
        "undeclared trend fields",
    )
    cfg = {**RULE["thresholds"], **as_dict(p.get("anomaly_thresholds"))}
    require(
        cfg["plateau_n"] >= 3
        and cfg["min_n"] >= 3
        and min(cfg["mod_z"], cfg["control_z"], cfg["iqr"]) > 0,
        "threshold",
    )
    return cfg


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


def assess(v, base, cfg, ctrl, bounds):
    d = v - base["median"]
    iqr = base["q3"] - base["q1"]
    mod = 0.67448975 * d / base["mad"] if base["mad"] else None
    low = base["q1"] - cfg["iqr"] * iqr
    high = base["q3"] + cfg["iqr"] * iqr
    cz = (v - ctrl["mean"]) / ctrl["sd"] if ctrl.get("sd") else None
    outside = bool(bounds and not bounds[0] <= v <= bounds[1])
    noise = abs(d) <= cfg["min_delta"]
    enough = base["n"] >= cfg["min_n"]
    signal = abs(mod) > cfg["mod_z"] if mod != None else (v < low or v > high) if iqr else False
    if cz != None and ctrl["n"] >= cfg["min_n"]:
        signal = signal or abs(cz) > cfg["control_z"]
    unknown = not enough or (not base["mad"] and not iqr and not noise and cz == None)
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
    for t in tables:
        tid = t["table_id"]
        q = {**p, **as_dict(as_dict(p.get("table_options")).get(tid))}
        cfg = validate(q, inv)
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

        def xval(r):
            raw = (
                r[dims["timepoint"]]
                if "timepoint" in dims
                else r[dims["split"]] if "split" in dims else str(r["_row"])
            )
            raw = re.sub(r"(?i)^(?:split|fold|cycle|s)[ _-]*(?=\d)", "", raw.strip())
            v = float(re.sub(r"(?i)\s*min$", "", raw))
            require(math.isfinite(v), "x axis")
            return v

        by = q.get("baseline_by")
        if by == None:
            by = [k for k in ["timepoint", "group", "estimator"] if k in dims]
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
        for metric in q["metric_cols"]:

            def value(r):
                return float(r[metric])

            unit = next(
                (x["to"] for x in q.get("unit_rules") or [] if x["column"] == metric),
                "unspecified",
            )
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
            controls_at = bucket([r for r in rows if control(r)], xval)
            control_mean = {x: sm.mean(map(value, g)) for x, g in controls_at.items()}
            assumptions[tag] = dict(
                n=len(rows),
                constant=len(set(map(value, rows))) == 1,
                shapiro=sm.shapiro(list(map(value, rows))),
                independence="unverified; descriptive only",
            )
            residuals = defaultdict(lambda: defaultdict(list))
            for g in bucket(rows, lambda r: key(r, by)).values():
                base = sm.spread(list(map(value, g)))
                ctrl = sm.spread([value(r) for r in g if control(r)])
                for r in g:
                    v = value(r)
                    dim = {k: r[c] for k, c in dims.items()}
                    for k, z in dim.items():
                        residuals[k][z].append(v - base["median"])
                    test = assess(v, base, cfg, ctrl, as_dict(q.get("metric_bounds")).get(metric))
                    points.append(
                        dict(
                            meta,
                            **test,
                            dimensions=dim,
                            row=r["_row"],
                            control=control(r),
                            x=xval(r),
                            baseline_by=by,
                            point_id=f"P{len(points)+1:05}",
                        )
                    )
            parts[tag] = {k: sm.variance_parts(list(g.values())) for k, g in residuals.items()}
            if "split" in dims and "estimator" in dims:
                parts[tag]["fold_means"] = {
                    dump(k): sm.mean(map(value, g))
                    for k, g in bucket(rows, lambda r: key(r, ["split", "estimator"])).items()
                }
            for keys, rs in bucket(rows, lambda r: key(r, series)).items():
                for window in q["trend_windows"]:
                    lo, hi = window["window"]
                    seq = bucket([r for r in rs if lo <= xval(r) <= hi], xval)
                    if not seq:
                        issues.append("empty_after_filter " + tag + " window")
                        continue
                    x = sorted(seq)
                    y = [sm.median(list(map(value, seq[v]))) for v in x]
                    fit = sm.trend(x, y, cfg)
                    ref = control_mean.get(x[-1]) if controls else y[0]
                    delta = y[-1] - ref if ref != None else None
                    for interval in fit["plateau_intervals"]:
                        interval["control_delta"] = (
                            interval["mean"] - ref if ref != None else None
                        )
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
                            saturated=any(r[metric] in ("SAT", "OVER") for r in t["rows"]),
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
            tuple((k, r["dimensions"][k]) for k in r["baseline_by"]),
        ),
    ).values():
        if len({r["table_id"] for r in group}) != len(group) or len(group) < cfg["min_n"]:
            continue
        base = sm.spread([r["value"] for r in group])
        for r in group:
            if not r["out_of_range"]:
                r.update(assess(r["value"], base, cfg, {}, None))
                r["peer_cohort"] = cohort[r["table_id"]]
    for label, ts in bucket(
        [t for t in trends if t["cohort"]],
        lambda t: (t["cohort"], t["metric"], dump(t["series"]), dump(t["window"])),
    ).items():
        base = sm.spread([t["peak"] for t in ts])
        for t in ts:
            t["peak_assessment"] = assess(t["peak"], base, cfg, {}, None)
    for r in points:
        if r["status"] == "true_anomaly":
            r["anomaly_id"] = "X" + r["point_id"][1:]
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
    )
    art.update(
        {
            "row_accounting.json": counts,
            "distribution_shifts.json": shifts,
            "_audit/row_changes.jsonl": "".join(dump(x) + "\n" for x in audit),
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
    lock = dict(plan=digest(p), result=digest(f), inventory=digest(inv))
    write(w / "checkpoints/S01_S02_trend_anomaly.json", lock)
    diffs = []
    if not a.stdlib_only:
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
