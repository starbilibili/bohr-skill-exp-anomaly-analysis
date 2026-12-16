import copy
from trend_and_anomaly_engine import *
from exp_result_inventory import files, parse

FROZEN = "trend_and_anomaly_frozen.json"
CAUSE = "causal_and_followup_frozen.json"


def verify(w, inv, f, plan, review=None):
    plan = copy.deepcopy(plan)
    review = copy.deepcopy(review)
    require(
        set(plan) <= {"causal_hypotheses", "verification_steps", "followup_experiments"},
        "unexpected plan field",
    )
    anomalies = {r["anomaly_id"]: r for r in f["anomalies"]}
    resolved = []
    for fix in as_list(as_dict(review).get("changes")):
        cite(w, {k: fix[k] for k in ("anchor", "quote")})
        require(
            fix["field"] in ["causal_hypotheses", "verification_steps", "followup_experiments"],
            "review field",
        )
        items = plan[fix["field"]]
        resolved.append(items[fix["index"]])
        items[fix["index"]] = fix["replacement"]
    from exp_reconciler import check_text

    check_text(plan, f, w, backfill=False)
    refs = f["element_refs"]
    causes = as_list(plan.get("causal_hypotheses"))
    steps = as_list(plan.get("verification_steps"))
    follow = as_list(plan.get("followup_experiments"))
    require((causes or not anomalies) and steps and follow, "missing review actions")
    ids = set()
    covered = set()
    for h in causes:
        target = h["target_anomaly_ids"]
        require(
            set(h)
            <= set(
                "id hypothesis target_anomaly_ids dimensions scope supporting_evidence excluding_or_counter_evidence".split()
            ),
            "unsupported hypothesis field",
        )
        require(target and set(target) <= set(anomalies), "false attribution")
        covered.update(target)
        require(h["id"] not in ids and h["hypothesis"].strip(), "cause id")
        ids.add(h["id"])
        sup = h["supporting_evidence"]
        counter = h["excluding_or_counter_evidence"]
        require(
            isinstance(sup, list) and sup and isinstance(counter, list) and counter,
            "counter evidence required",
        )
        for ev in sup + counter:
            if "gap" in ev:
                require(ev in counter and len(ev["gap"].strip()) >= 6, "explicit gap required")
            elif "point_id" in ev:
                require(set(ev) == {"point_id"}, "do not transcribe point values")
                point = next(
                    (
                        x
                        for x in f["baseline_noise_assessment"] + f["anomalies"]
                        if x["point_id"] == ev["point_id"]
                    ),
                    None,
                )
                require(
                    point and (ev not in sup or point.get("anomaly_id") in target),
                    "unsupported point",
                )
                ev.update(
                    value=point["value"],
                    deviation=point["deviation"],
                    dimensions=point["dimensions"],
                )
            else:
                cite(w, ev)
        scope = as_dict(h.get("dimensions"))
        require(
            all(
                all(anomalies[x]["dimensions"].get(k) == v for k, v in scope.items())
                for x in target
            ),
            "dimension mismatch",
        )
        whole = h.get("scope") == "batch" or re.search(
            "(?i)整批|全局|全批|whole batch|batch.wide|global failure", h["hypothesis"]
        )
        conflicts = []
        for x in target:
            r = anomalies[x]
            d = r["dimensions"]
            for b in f["baseline_noise_assessment"]:
                z = b["dimensions"]
                if (
                    b["control"]
                    and b["status"] == "normal_baseline_fluctuation"
                    and r["table_id"] == b["table_id"]
                    and r["metric"] == b["metric"]
                    and d.get("batch") == z.get("batch")
                    and d.get("channel") != z.get("channel")
                    and b["x"] == r["x"]
                ):
                    conflicts.append(b["point_id"])
        if whole and conflicts:
            require(
                any(ev.get("point_id") in conflicts for ev in counter),
                "batch counterexample omitted",
            )
        h.update(
            element_refs=refs,
            correlation_not_causation_risk="相关不等于因果，尚需独立对照验证",
            evidence_score=len({dump(e) for e in sup})
            - 2 * bool(whole and conflicts)
            - sum("gap" in e for e in counter),
            deviations=[anomalies[x]["deviation"] for x in target],
        )
    require(covered == set(anomalies), "unreviewed anomalies")
    causes.sort(key=lambda h: (-h["evidence_score"], h["id"]))
    for i, h in enumerate(causes, 1):
        h["evidence_strength_rank"] = i
    for items in (steps, follow):
        require(ids <= {s.get("cause_id") for s in items}, "cause coverage")
        for s in items:
            require(not ids or s.get("cause_id") in ids, "unknown cause")
            s.update(element_refs=refs)
    for s in steps:
        for key in [
            "target_asset_id",
            "target_location",
            "execution_instruction",
            "expected_pass_criteria",
            "decision_if_pass",
            "decision_if_fail",
        ]:
            require(as_str(s.get(key)).strip(), "missing " + key)
        loc = s["target_location"]
        aid = s["target_asset_id"]
        asset = next((x for x in inv["assets"] if x["asset_id"] == aid), None)
        require(
            asset
            and len(loc) >= 3
            and (
                any(
                    t["asset_id"] == aid and any(c in loc for c in t["columns"])
                    for t in inv["tables"]
                )
                or any(
                    b["anchor"] in loc
                    and b["anchor"].startswith(aid + ":")
                    and not b["in_references"]
                    for b in lines(w / "context_chunks.jsonl")
                )
            ),
            "unverified target location",
        )
        require(
            len(s["execution_instruction"]) >= 6
            and not re.search(RULE["vague"], s["execution_instruction"], re.I)
            and re.search(r"\d", s["expected_pass_criteria"]),
            "vague verification",
        )
    for s in follow:
        for key in [
            "evidence_gap",
            "time_cost_impact",
            "controls_added",
            "parameter_safety_bounds",
            "human_confirmation_items",
        ]:
            require(s.get(key), "missing " + key)
        require(
            all(s["time_cost_impact"].get(k) is not None for k in ("time", "cost"))
            and all(
                s["human_confirmation_items"].get(k)
                for k in ("safety", "ethics", "equipment", "expert")
            ),
            "confirmation required",
        )
        bounds = s["parameter_safety_bounds"]
        if bounds != "hold_pending_confirmation":
            for k, v in bounds.items():
                low, high = inv["parameter_ranges"][k]
                require(low <= v[0] <= v[1] <= high, "unsafe parameter " + k)
    return dict(
        causal_hypotheses=causes,
        verification_steps=steps,
        followup_experiments=follow,
        resolved_conflicts=resolved,
    )


def lab(color):
    rgb = [int(color[i : i + 2], 16) / 255 for i in [1, 3, 5]]
    r, g, b = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in rgb]
    x, y, z = [
        v ** (1 / 3) if v > 0.008856 else 7.787 * v + 16 / 116
        for v in [
            (0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047,
            0.2126 * r + 0.7152 * g + 0.0722 * b,
            (0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883,
        ]
    ]
    return (116 * y - 16, 500 * (x - y), 200 * (y - z))


def render(f, kind):
    trend_plot = kind.startswith("trend")
    panels = []
    if trend_plot:
        for t in f["result_trends"]:
            panels.append((t, [(x, y, t) for x, y in t["points"]]))
    else:
        for group in bucket(
            f["baseline_noise_assessment"] + f["anomalies"],
            lambda r: (
                r["table_id"],
                r["metric"],
                r["dimensions"].get("channel") or r["dimensions"].get("estimator"),
            ),
        ).values():
            panels.append(
                (
                    group[0],
                    [
                        (r["x"], r["modified_z"] if r["modified_z"] != None else 0, r)
                        for r in group
                    ],
                )
            )
    root = ET.Element(
        "svg",
        xmlns="http://www.w3.org/2000/svg",
        width="800",
        height=str(240 * max(1, len(panels))),
        **{"data-chart-id": kind},
    )

    def add(el, **kw):
        return ET.SubElement(root, el, {k.replace("_", "-"): str(v) for k, v in kw.items()})

    def label(x, y, s):
        add("text", x=x, y=y, font_size=13, fill="#182936").text = s

    if not panels:
        label(45, 90, "No usable observations • empty_after_filter")
    dark, accent = RULE["palette"]
    for j, (t, pts) in enumerate(panels):
        top = j * 240
        zero = top + 200
        cutoff = t.get("threshold", f["thresholds"]["mod_z"])
        xs = [x for x, y, r in pts]
        ys = [y for x, y, r in pts]
        if not trend_plot:
            ys += [cutoff, -cutoff]
        if trend_plot and t["slope"] != None:
            ys.extend(t["intercept"] + xx * t["slope"] for xx in (min(xs), max(xs)))
        if trend_plot and t["control_value"] != None:
            ys.append(t["control_value"])
        lo = min(ys)
        sx = 665 / (max(xs) - min(xs) or 1)
        sy = 145 / (max(ys) - lo or 1)

        def X(x):
            return 90 + (x - min(xs)) * sx

        def Y(y):
            return zero - (y - lo) * sy

        def line(x, y, u, v, col, dash="none"):
            add("line", x1=x, y1=y, x2=u, y2=v, stroke=col, stroke_dasharray=dash)

        label(
            25,
            top + 24,
            t["table_id"]
            + " · "
            + t["metric"]
            + " "
            + (
                t["unit"] + " | OLS / median"
                if trend_plot
                else "modified Z | unavailable at 0 (hollow)"
            )
            + " "
            + dump(t.get("series") or t.get("dimensions"))[:55],
        )
        label(12, top + 60, f"{max(ys):.4g}")
        label(12, zero, f"{lo:.4g}")
        label(85, zero + 20, str(min(xs)))
        label(725, zero + 20, str(max(xs)))
        line(90, top + 55, 90, zero, dark)
        line(90, zero, 755, zero, dark)
        if trend_plot:
            for b in t["plateau_intervals"]:
                a, c = b["window"]
                add("rect", x=X(a), y=top + 55, width=X(c) - X(a), height=145, fill="#dcefe9")
            for p in t["inflection_points"]:
                line(X(p["x"]), top + 55, X(p["x"]), zero, accent, "3 3")
            if t["control_value"] != None:
                line(90, Y(t["control_value"]), 755, Y(t["control_value"]), dark, "2 4")
            if t["slope"] != None:
                a, b = min(xs), max(xs)
                line(
                    X(a),
                    Y(t["intercept"] + a * t["slope"]),
                    X(b),
                    Y(t["intercept"] + b * t["slope"]),
                    dark,
                )
        else:
            for h in [cutoff, -cutoff]:
                line(90, Y(h), 755, Y(h), accent, "6 4")
        for x, y, r in pts:
            d = r.get("dimensions", r.get("series"))
            bad = r.get("status") == "true_anomaly"
            el = add(
                "circle",
                cx=X(x),
                cy=Y(y),
                r=5 if bad else 2.7,
                stroke=dark,
                fill=(
                    "white"
                    if not trend_plot and r["modified_z"] == None
                    else accent if bad else dark
                ),
                data_value=y,
                data_x=x,
                data_zero=zero,
                data_low=lo,
                data_scale=sy,
                data_series=r.get("point_id", t["table_id"]),
                data_threshold=cutoff,
                data_batch=d.get("batch", ""),
                data_channel=d.get("channel", ""),
                data_well=d.get("well", ""),
                data_unit=t["unit"] if trend_plot else "Z",
                data_n=r["n"],
            )
            ET.SubElement(el, "title").text = dump(d) + " " + str(r.get("status", ""))
    return ET.tostring(root, encoding="unicode")


def charts(w, o, f, generate=False):
    a, b = map(lab, RULE["palette"])
    diff = math.dist(a, b)
    grey = abs(a[0] - b[0])
    require(diff > 25 and grey > 20, "contrast")
    err = 0
    count = 0
    for kind in ("trend_inflection_and_plateau", "multidim_anomaly_control_chart"):
        expected = render(f, kind)
        for root in (w, o):
            p = root / "charts" / (kind + ".svg")
            if generate:
                write(p, expected)
            require(readable(p).read_text() == expected, "chart mismatch")
        for el in ET.parse(p).iterfind(".//{*}circle"):
            z, cy, s, low, y = [
                float(el.get(k))
                for k in ("data-zero", "cy", "data-scale", "data-low", "data-value")
            ]
            err = max(err, abs(low + (z - cy) / s - y))
            count += 1
    require(err <= 1e-9, "SVG inverse")
    result = dict(max_error=err, points=count, delta_E=diff, delta_L=grey)
    if generate:
        write(w / "viz_audit.json", result)
    return result


def replay_code(w, inv, p, f):
    paths = [
        "scripts/" + s + ".py" for s in ("common", "exp_stats_math", "trend_and_anomaly_engine")
    ] + [
        "config/analysis_and_anomaly_rules.yaml",
        "config/audit_and_contract_rules.yaml",
        "schemas/analysis_plan.schema.json",
    ]
    pack = {k: (ROOT / k).read_text() for k in paths}
    inputs = {k: inv[k] for k in ("tables", "elements", "trace_cohorts", "ambiguities_retained")}
    pack["data"] = dump([inputs, p, digest(strip_private_raw_fields(f))])
    blob = base64.b64encode(zlib.compress(dump(pack).encode())).decode()
    return (
        """# Run with python3 -B. Original workflow roots "$S" "$I" "$W" "$O" are unnecessary.
import json,sys,tempfile,zlib,base64,os
from pathlib import Path
with tempfile.TemporaryDirectory() as tmp:
 root=Path(tmp).resolve()
 files=json.loads(zlib.decompress(base64.b64decode('"""
        + blob
        + """')))
 inv,p,expected=json.loads(files.pop('data'))
 for k,text in files.items():
  path=root/k
  path.parent.mkdir(exist_ok=True)
  os.chmod(path.parent,0o755)
  t=path.with_suffix('.tmp')
  t.write_text(text,encoding='utf8')
  os.chmod(t,0o644)
  os.replace(t,path)
 sys.path.insert(0,str(root/'scripts'))
 from trend_and_anomaly_engine import compute,digest,strip_private_raw_fields
 actual=digest(strip_private_raw_fields(compute(inv,p)[0]))
 if actual!=expected:raise SystemExit('replay mismatch')
 print(actual)
"""
    )


def replay(w, o, inv, p, f, generate=False):
    code = replay_code(w, inv, p, f)
    path = o / "repro_exp_analysis.py"
    if generate:
        write(path, code)
    require(readable(path).read_text() == code, "repro modified")
    result = subprocess.run(
        [sys.executable, "-I", "-B", str(path)], capture_output=True, timeout=120
    )
    require(
        result.returncode == 0 and result.stdout.decode().strip() == digest(f),
        "replay mismatch " + result.stderr.decode()[-150:],
    )
    return digest(f)


def rollback(w, inv):
    root = absolute(load(w / "roots.json")["I"])
    errors = []
    actual = {str(x.relative_to(root)) for x in files(root, inv["exclude"], errors)}
    require(actual == {a["source"] for a in inv["assets"]}, "input file set changed")
    with tempfile.TemporaryDirectory() as tmp:
        for a in inv["assets"]:
            if not a.get("snapshot"):
                errors.append("unreadable")
                continue
            src = safe_boundary(root, a["source"])
            snap = safe_boundary(w, a["snapshot"])
            dst = safe_boundary(Path(tmp).resolve(), a["source"])
            write(dst, readable(snap).read_bytes())
            require(sha(src) == sha(dst) == a["sha256"], "input changed")
            if a["role"] == "experimental_data_table":
                restored = parse(dst, copy.deepcopy(a), True)[0]
                require(
                    [dict(t, table_id=None) for t in restored]
                    == [
                        dict(t, table_id=None)
                        for t in inv["tables"]
                        if t["asset_id"] == a["asset_id"]
                    ],
                    "snapshot drift",
                )
    require(not errors, errors)
    return dict(verified=True, manifest=digest(inv["assets"]))


def main(a):
    w = a.work
    o = a.output
    inv = load(w / "exp_inventory.json")
    if a.rollback_verify:
        result = rollback(w, inv)
        write(w / "rollback_verification.json", result)
        trace(w, "exp_rollback_verify", **result)
        return result
    f = load(w / FROZEN)
    plan = load(a.plan)
    review = load(a.review_overlay) if a.review_overlay else {}
    result = verify(w, inv, f, plan, review)
    write(w / "cause_lock.json", [plan, review])
    write(w / CAUSE, result)
    charts(w, o, f, True)
    fp = replay(w, o, inv, load(w / "analysis_plan_lock.json"), f, True)
    trace(w, "verify_causes", result=digest(result), fp=fp)
    return dict(fingerprint=fp, replay_mismatches=0)


if __name__ == "__main__":
    cli(parser("plan?", "output?", "review-overlay?", "rollback-verify", "stdlib-only"), main)
