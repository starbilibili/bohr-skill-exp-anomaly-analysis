import copy, sys
if __name__ == "__main__" and "--rollback-verify" in sys.argv:
    from common import *
    from exp_result_inventory import files, parse
else:
    from trend_and_anomaly_engine import *
    from exp_result_inventory import extract_entities, files, norm_entity, parse

FROZEN = "trend_and_anomaly_frozen.json"
CAUSE = "causal_and_followup_frozen.json"

_CELL_ANCHOR_RX = re.compile(r"(?i)^(T\d+):r(\d+):(.+)$")
_BATCH_COL_RX = re.compile(r"(?i)(?:^|[^a-z0-9])batch(?:$|[^a-z0-9])|批")
_VAGUE_TREND_RX = re.compile(r"^(?:观察|查看|了解)(?:实验)?数据(?:走势|趋势)$")
_QUANT_PASS_RX = re.compile(
    r"[<>≤≥=±]|<=|>=|%|(?<![A-Za-z])(?:AU|mAU|min|h|°C|K|mg|ug|mV|V|Z|MAD|SD|CV|IQR)(?![A-Za-z])"
    r"|slope|斜率|偏差|diff|p\s*[<≤=]|以内|以下|以上|非零"
)


def known_entity_keys(inv):
    known = {k: set() for k in ("runs", "batches", "channels", "tables")}
    ei = as_dict(inv.get("entity_index"))
    if ei:
        for kind in known:
            for value in as_list(ei.get(kind)):
                known[kind].add(norm_entity(kind, value))
            for value in as_list(as_dict(ei.get("normalized_keys")).get(kind)):
                known[kind].add(norm_entity(kind, value))
        for tid, values in as_dict(ei.get("table_batches")).items():
            known["tables"].add(norm_entity("tables", tid))
            for value in as_list(values):
                known["batches"].add(norm_entity("batches", value))
        for tid, values in as_dict(ei.get("table_channels")).items():
            known["tables"].add(norm_entity("tables", tid))
            for value in as_list(values):
                known["channels"].add(norm_entity("channels", value))
        if known["tables"]:
            return known
    for table in inv.get("tables") or []:
        tid = table.get("table_id")
        if tid:
            known["tables"].add(norm_entity("tables", tid))
        for row in table.get("rows") or []:
            for column, value in row.items():
                for run in extract_entities(str(value))["runs"]:
                    known["runs"].add(norm_entity("runs", run))
                if _BATCH_COL_RX.search(str(column)) and str(value).strip():
                    known["batches"].add(norm_entity("batches", value))
                if re.search(r"(?i)(?:^|[^a-z0-9])channel(?:$|[^a-z0-9])|通道", str(column)) and str(value).strip():
                    known["channels"].add(norm_entity("channels", value))
    return known


def normalized_mentions(text):
    raw = extract_entities(text)
    return raw, {
        kind: {norm_entity(kind, value) for value in values}
        for kind, values in raw.items()
    }


def _evidence_anchors(ev):
    out = []
    for key in ("anchor", "source_anchor"):
        value = ev.get(key)
        if value and value not in out:
            out.append(value)
    for value in as_list(ev.get("anchors")):
        if value and value not in out:
            out.append(value)
    for value in as_dict(ev.get("anchor_quotes")):
        if value and value not in out:
            out.append(value)
    return out


def _quote_for_anchor(ev, anchor, anchors):
    parts = []
    aq = as_dict(ev.get("anchor_quotes"))
    if anchor in aq and isinstance(aq[anchor], str):
        parts.append(aq[anchor])
    primary = ev.get("anchor") or ev.get("source_anchor")
    if anchor == primary and isinstance(ev.get("quote"), str):
        parts.append(ev["quote"])
    quotes = as_list(ev.get("quotes"))
    if quotes and anchor in anchors:
        idx = anchors.index(anchor)
        if idx < len(quotes) and isinstance(quotes[idx], str):
            parts.append(quotes[idx])
    return "\n".join(parts)


def _anchor_entity_sets(ev, anchor, ei, ev_map):
    _, normed = normalized_mentions(str(as_dict(ev_map.get(anchor)).get("text", "")))
    anchored = as_dict(as_dict(ei.get("anchor_entities")).get(anchor))
    for kind in ("batches", "channels", "runs", "tables"):
        for value in as_list(anchored.get(kind)):
            normed[kind].add(norm_entity(kind, value))
    quote = _quote_for_anchor(ev, anchor, _evidence_anchors(ev))
    if quote:
        _, qnorm = normalized_mentions(quote)
        for kind in normed:
            normed[kind].update(qnorm[kind])
    return normed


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
    acc = ErrorAccumulator("execute")
    allowed_h_fields = set(
        "id hypothesis target_anomaly_ids dimensions scope supporting_evidence excluding_or_counter_evidence".split()
    )
    tables_by_id = {t["table_id"]: t for t in inv.get("tables", [])}
    tables_by_norm = {norm_entity("tables", k): v for k, v in tables_by_id.items()}
    ei = as_dict(inv.get("entity_index"))
    known_entities = known_entity_keys(inv)
    ev_map = evidence_map(w)
    normal_controls = defaultdict(list)
    for b in f["baseline_noise_assessment"]:
        if b["control"] and b["status"] == "normal_baseline_fluctuation":
            z = b["dimensions"]
            normal_controls[(b["table_id"], b["metric"], z.get("batch"), b["x"])].append(b)
    points_by_id = {x["point_id"]: x for x in f["baseline_noise_assessment"] + f["anomalies"]}
    chunk_anchors = defaultdict(list)
    for b in lines(chunks_path(w)):
        if not b["in_references"] and ":" in b["anchor"]:
            chunk_anchors[b["anchor"].split(":", 1)[0]].append(b["anchor"])
    for idx, h in enumerate(causes):
        hpath = f"$.causal_hypotheses[{idx}]"
        target = as_list(h.get("target_anomaly_ids"))
        valid_targets = [x for x in target if x in anomalies]
        hyp_text = as_str(h.get("hypothesis"))
        raw_hyp, norm_hyp = normalized_mentions(hyp_text)
        for kind, values in raw_hyp.items():
            for value in values:
                if norm_entity(kind, value) not in known_entities[kind]:
                    acc.add(
                        "FABRICATED_ENTITY",
                        f"fabricated entity in hypothesis: {value}",
                        path=hpath + ".hypothesis",
                        fix_hint="Use only entities present in the inventory tables or non-reference evidence.",
                    )
        target_tables = {
            norm_entity("tables", anomalies[x]["table_id"])
            for x in valid_targets
            if anomalies[x].get("table_id")
        }
        target_batches = {
            norm_entity("batches", anomalies[x].get("dimensions", {}).get("batch"))
            for x in valid_targets
            if anomalies[x].get("dimensions", {}).get("batch")
        }
        target_point_ids = {anomalies[x]["point_id"] for x in valid_targets}
        target_ids = set(valid_targets)
        hyp_batches = norm_hyp["batches"]
        hyp_tables = norm_hyp["tables"]
        acc.check(set(h) <= allowed_h_fields, "UNSUPPORTED_HYP_FIELD", "unsupported hypothesis field", path=hpath)
        acc.check(bool(target) and set(target) <= set(anomalies), "FALSE_ATTRIBUTION", "false attribution", path=hpath + ".target_anomaly_ids")
        covered.update(x for x in target if x in anomalies)
        hid = as_str(h.get("id"))
        acc.check(bool(hid) and hid not in ids and bool(as_str(h.get("hypothesis")).strip()), "CAUSE_ID", "cause id", path=hpath + ".id")
        if hid:
            ids.add(hid)
        sup = h.get("supporting_evidence")
        counter = h.get("excluding_or_counter_evidence")
        ev_list_ok = isinstance(sup, list) and bool(sup) and isinstance(counter, list) and bool(counter)
        acc.check(ev_list_ok, "COUNTER_EVIDENCE_REQUIRED", "counter evidence required", path=hpath, fix_hint="Provide non-empty supporting_evidence and excluding_or_counter_evidence.")
        if not ev_list_ok:
            continue
        cross_seen = set()

        def add_cross(message, path):
            if message not in cross_seen:
                cross_seen.add(message)
                acc.add(
                    "CROSS_RECORD_MISMATCH",
                    message,
                    path=path,
                    fix_hint="Bind evidence from the same table, batch, and channel as the target anomaly and hypothesis.",
                )

        for eidx, ev in enumerate(sup + counter):
            epath = f"{hpath}.evidence[{eidx}]"
            is_counter = eidx >= len(sup)
            is_support = not is_counter
            if not isinstance(ev, dict):
                acc.add("EVIDENCE_FORMAT", "evidence format", path=epath)
                continue
            if "gap" in ev:
                acc.check(ev in counter and len(as_str(ev.get("gap")).strip()) >= 6, "EXPLICIT_GAP_REQUIRED", "explicit gap required", path=epath)
            elif "point_id" in ev:
                if not acc.check(set(ev) == {"point_id"}, "POINT_TRANSCRIPTION", "do not transcribe point values", path=epath):
                    continue
                point = points_by_id.get(ev["point_id"])
                if acc.check(bool(point) and (ev not in sup or point.get("anomaly_id") in target), "UNSUPPORTED_POINT", "unsupported point", path=epath):
                    ev.update(
                        value=point["value"],
                        deviation=point["deviation"],
                        dimensions=point["dimensions"],
                    )
                if point and is_counter:
                    sham = (
                        point.get("status") == "true_anomaly"
                        or point.get("point_id") in target_point_ids
                        or point.get("anomaly_id") in target_ids
                    )
                    acc.check(
                        not sham,
                        "SHAM_COUNTEREVIDENCE",
                        "target/true anomaly cannot serve as counterevidence",
                        path=epath,
                    )
                    point_batch = as_dict(point.get("dimensions")).get("batch")
                    point_batch_norm = norm_entity("batches", point_batch) if point_batch else ""
                    batch_ok = (
                        not target_batches
                        or not point_batch_norm
                        or point_batch_norm in target_batches
                    )
                    if target_tables:
                        same_table = norm_entity("tables", point.get("table_id", "")) in target_tables
                        acc.check(
                            same_table or (bool(point_batch_norm) and batch_ok),
                            "SHAM_COUNTEREVIDENCE",
                            "counterevidence table mismatch",
                            path=epath,
                            fix_hint=f"Use a normal control point_id from table(s) {sorted(target_tables)} / batch(es) {sorted(target_batches)}, or an explicit {{'gap': '...'}} entry.",
                        )
                    if target_batches and point_batch_norm:
                        acc.check(
                            batch_ok,
                            "SHAM_COUNTEREVIDENCE",
                            "counterevidence batch mismatch",
                            path=epath,
                            fix_hint=f"Use a normal control point_id from batch(es) {sorted(target_batches)}, or an explicit {{'gap': '...'}} entry.",
                        )
            else:
                for cerr in cite_errors(w, ev, tables_by_id=tables_by_id, ev_map=ev_map):
                    acc.add("EVIDENCE_CITE_ERROR", cerr, path=epath, fix_hint="Provide exact non-reference anchor(s) and verbatim substring(s).")
                if is_support:
                    for anchor in _evidence_anchors(ev):
                        cell = _CELL_ANCHOR_RX.fullmatch(str(anchor))
                        if cell:
                            tid_norm = norm_entity("tables", cell[1])
                            if target_tables and tid_norm not in target_tables:
                                add_cross(
                                    f"table-cell anchor {cell[1]} is outside target tables",
                                    epath,
                                )
                            table = tables_by_id.get(cell[1].upper()) or tables_by_norm.get(tid_norm)
                            if table:
                                ridx = int(cell[2]) - table["first_row"]
                                if 0 <= ridx < len(table["rows"]):
                                    row = table["rows"][ridx]
                                    for column in table["columns"]:
                                        if not _BATCH_COL_RX.search(str(column)):
                                            continue
                                        row_batch = str(row.get(column, "")).strip()
                                        if not row_batch:
                                            continue
                                        rb_norm = norm_entity("batches", row_batch)
                                        if target_batches and rb_norm not in target_batches:
                                            add_cross(
                                                f"table-cell row batch {row_batch} conflicts with target batch",
                                                epath,
                                            )
                                        if hyp_batches and rb_norm not in hyp_batches:
                                            add_cross(
                                                f"table-cell row batch {row_batch} conflicts with hypothesis batch",
                                                epath,
                                            )
                        else:
                            bound = _anchor_entity_sets(ev, anchor, ei, ev_map)
                            ev_batches = bound["batches"]
                            ev_tables = bound["tables"]
                            expected_batches = hyp_batches or target_batches
                            quote = _quote_for_anchor(ev, anchor, _evidence_anchors(ev))
                            _, quote_norm = normalized_mentions(quote or "")
                            checked_batches = ev_batches if hyp_batches else quote_norm["batches"]
                            if checked_batches and expected_batches and not (checked_batches & expected_batches):
                                add_cross(
                                    f"text anchor {anchor} batch conflicts with hypothesis/target batch",
                                    epath,
                                )
                            if ev_tables:
                                expected_tables = hyp_tables or target_tables
                                if expected_tables and not (ev_tables & expected_tables):
                                    add_cross(
                                        f"text anchor {anchor} table conflicts with hypothesis/target table",
                                        epath,
                                    )
        scope = as_dict(h.get("dimensions"))
        acc.check(
            all(
                all(anomalies[x]["dimensions"].get(k) == v for k, v in scope.items())
                for x in target if x in anomalies
            ),
            "DIMENSION_MISMATCH",
            "dimension mismatch",
            path=hpath + ".dimensions",
        )
        whole = h.get("scope") == "batch" or re.search(
            "(?i)整批|全局|全批|whole batch|batch.wide|global failure", as_str(h.get("hypothesis"))
        )
        conflicts = []
        for x in target:
            if x not in anomalies:
                continue
            r = anomalies[x]
            d = r["dimensions"]
            for b in normal_controls.get(
                (r["table_id"], r["metric"], d.get("batch"), r["x"]), ()
            ):
                if d.get("channel") != b["dimensions"].get("channel"):
                    conflicts.append(b["point_id"])
        if whole and conflicts:
            acc.check(
                any(isinstance(ev, dict) and ev.get("point_id") in conflicts for ev in counter),
                "BATCH_COUNTEREXAMPLE_OMITTED",
                "batch counterexample omitted",
                path=hpath + ".excluding_or_counter_evidence",
                fix_hint=f"Add counterevidence point_id from same-batch normal control(s): {conflicts[:5]}",
            )
        if not acc.has_errors:
            h.update(
                element_refs=refs,
                correlation_not_causation_risk="相关不等于因果，尚需独立对照验证",
                evidence_score=len({dump(e) for e in sup})
                - 2 * bool(whole and conflicts)
                - sum("gap" in e for e in counter),
                deviations=[anomalies[x]["deviation"] for x in target],
            )
    acc.check(covered == set(anomalies), "UNREVIEWED_ANOMALIES", "unreviewed anomalies: " + ", ".join(sorted(set(anomalies) - covered)), path="$.causal_hypotheses", fix_hint="Cover every anomaly ID in target_anomaly_ids (start from post-plan causal_plan_skeleton.json).")
    acc.raise_if_errors()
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
        asset_tables = [t for t in inv.get("tables", []) if t.get("asset_id") == aid]
        dim_names = set()
        try:
            dim_names.update(as_dict(load(w / "analysis_plan_lock.json").get("dimension_cols")))
        except (ValueError, OSError, KeyError):
            pass
        loc_l = as_str(loc).lower()
        has_anchor = any(a in loc for a in chunk_anchors.get(aid, ()))
        has_table_and_column = any(
            any(
                marker and str(marker).lower() in loc_l
                for marker in (t.get("table_id"), t.get("sheet"), t.get("sheet_name"))
            )
            and any(
                column and str(column).lower() in loc_l
                for column in list(t.get("columns") or []) + list(dim_names)
            )
            for t in asset_tables
        )
        instr = as_str(s["execution_instruction"]).strip()
        criteria = as_str(s["expected_pass_criteria"])
        require(
            asset
            and len(loc) >= 3
            and (has_anchor or has_table_and_column),
            "unverified target location",
        )
        require(
            len(instr) >= 6
            and not re.search(RULE["vague"], instr, re.I)
            and not _VAGUE_TREND_RX.fullmatch(instr)
            and bool(_QUANT_PASS_RX.search(criteria)),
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
    esc_attr = lambda v: html.escape(str(v), quote=True)
    esc_txt = lambda v: html.escape(str(v), quote=False)
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="800" height="{240 * max(1, len(panels))}" data-chart-id="{esc_attr(kind)}">'
    ]
    dim_dump_cache = {}

    def _dump_dim(d):
        if not d:
            return "{}"
        did = id(d)
        cached = dim_dump_cache.get(did)
        if cached is None:
            sv = dump(d)
            dim_dump_cache[did] = (sv, d)
            return sv
        return cached[0]

    def add(el, **kw):
        attrs = " ".join(f'{k.replace("_", "-")}="{esc_attr(v)}"' for k, v in kw.items())
        parts.append(f"<{el} {attrs} />")

    def label(x, y, s):
        parts.append(f'<text x="{esc_attr(x)}" y="{esc_attr(y)}" font-size="13" fill="#182936">{esc_txt(s)}</text>')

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
            fill_col = (
                "white"
                if not trend_plot and r["modified_z"] == None
                else accent if bad else dark
            )
            title_txt = _dump_dim(d) + " " + str(r.get("status", ""))
            parts.append(
                f'<circle cx="{X(x)}" cy="{Y(y)}" r="{5 if bad else 2.7}" stroke="{esc_attr(dark)}" fill="{fill_col}" '
                f'data-value="{y}" data-x="{x}" data-zero="{zero}" data-low="{lo}" data-scale="{sy}" '
                f'data-series="{esc_attr(r.get("point_id", t["table_id"]))}" data-threshold="{cutoff}" '
                f'data-batch="{esc_attr(d.get("batch", ""))}" data-channel="{esc_attr(d.get("channel", ""))}" '
                f'data-well="{esc_attr(d.get("well", ""))}" data-unit="{esc_attr(t["unit"] if trend_plot else "Z")}" '
                f'data-n="{r["n"]}"><title>{esc_txt(title_txt)}</title></circle>'
            )
    parts.append("</svg>")
    return "".join(parts)


def charts(w, o, f, generate=False):
    a, b = map(lab, RULE["palette"])
    diff = math.dist(a, b)
    grey = abs(a[0] - b[0])
    require(diff > 25 and grey > 20, "contrast")
    if not generate:
        s03_path = w / "checkpoints/S03_verify.json"
        viz_path = w / "viz_audit.json"
        if s03_path.exists() and viz_path.exists():
            try:
                s03 = load(s03_path)
                viz = load(viz_path)
            except (ValueError, OSError):
                s03 = None
            if (
                s03
                and s03.get("f") == digest(f)
                and s03.get("viz_audit") == digest(viz)
                and s03.get("chart_shas")
            ):
                for kind, expected_sha in s03["chart_shas"].items():
                    for root in (w, o):
                        require(
                            sha(root / "charts" / (kind + ".svg")) == expected_sha,
                            "chart mismatch",
                        )
                return viz
    err = 0
    count = 0
    for kind in ("trend_inflection_and_plateau", "multidim_anomaly_control_chart"):
        expected = render(f, kind)
        for root in (w, o):
            p = root / "charts" / (kind + ".svg")
            if generate:
                write(p, expected)
            require(readable(p).read_text() == expected, "chart mismatch")
        for m_c in re.finditer(
            r'<circle\b[^>]*?\bcy="([^"]+)"[^>]*?\bdata-value="([^"]+)"[^>]*?\bdata-zero="([^"]+)"[^>]*?\bdata-low="([^"]+)"[^>]*?\bdata-scale="([^"]+)"',
            expected,
        ):
            cy, y, z, low, s = map(float, m_c.groups())
            err = max(err, abs(low + (z - cy) / s - y))
            count += 1
    require(err <= 1e-9, "SVG inverse")
    result = dict(max_error=err, points=count, delta_E=diff, delta_L=grey)
    if generate:
        write(w / "viz_audit.json", result)
    return result


def replay_code(w, inv, p, f, f_digest=None):
    paths = [
        "scripts/" + s + ".py" for s in ("common", "exp_stats_math", "trend_and_anomaly_engine")
    ] + [
        "scripts/harness_core/" + n
        for n in ("__init__.py", "bootstrap_skeleton.py", "bounded_io.py", "common_schema.py", "error_accumulator.py", "skill_runner.py")
    ] + [
        "config/analysis_and_anomaly_rules.yaml",
        "config/audit_and_contract_rules.yaml",
        "schemas/analysis_plan.schema.json",
        "schemas/result_fallback.schema.json",
    ]
    pack = {k: (ROOT / k).read_text() for k in paths}
    inputs = {k: inv[k] for k in ("tables", "elements", "trace_cohorts", "ambiguities_retained")}
    pack["data"] = dump([inputs, p, f_digest or digest(f)])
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
  path.parent.mkdir(parents=True,exist_ok=True)
  os.chmod(path.parent,0o755)
  t=path.with_suffix('.tmp')
  t.write_text(text,encoding='utf8')
  os.chmod(t,0o644)
  os.replace(t,path)
 sys.path.insert(0,str(root/'scripts'))
 from trend_and_anomaly_engine import compute,digest
 actual=digest(compute(inv,p)[0])
 if actual!=expected:raise SystemExit('replay mismatch')
 print(actual)
"""
    )


def replay(w, o, inv, p, f, generate=False, f_digest=None):
    expected = f_digest or digest(f)
    code = replay_code(w, inv, p, f, f_digest=expected)
    path = o / "repro_exp_analysis.py"
    if generate:
        write(path, code)
    require(readable(path).read_text() == code, "repro modified")
    result = subprocess.run(
        [sys.executable, "-I", "-B", str(path)], capture_output=True, timeout=120
    )
    require(
        result.returncode == 0 and result.stdout.decode().strip() == expected,
        "replay mismatch " + result.stderr.decode()[-150:],
    )
    return expected


def rollback(w, inv, inv_digest=None):
    root = absolute(load(w / "roots.json")["I"])
    errors = []
    actual = {str(x.relative_to(root)) for x in files(root, inv["exclude"], errors)}
    require(actual == {a["source"] for a in inv["assets"]}, "input file set changed")
    s00_path = w / "checkpoints/S00_inventory.json"
    fast = False
    if s00_path.exists():
        try:
            s00 = load(s00_path)
            if inv_digest is None and s00.get("inv_file_sha256") and sha(w / "exp_inventory.json") == s00["inv_file_sha256"]:
                fast = True
            else:
                fast = (inv_digest or digest(inv)) == s00.get("sha256")
        except (ValueError, OSError):
            fast = False
    with tempfile.TemporaryDirectory() as tmp:
        for a in inv["assets"]:
            if not a.get("snapshot"):
                errors.append("unreadable")
                continue
            src = safe_boundary(root, a["source"])
            snap = safe_boundary(w, a["snapshot"])
            if fast:
                require(sha(src) == sha(snap) == a["sha256"], "input changed")
                continue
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
    fd = digest(f)
    fp = replay(w, o, inv, load(w / "analysis_plan_lock.json"), f, True, f_digest=fd)
    di = digest(inv)
    rh = digest(result)
    lock_d = digest([plan, review])
    chart_shas = {
        kind: sha(o / "charts" / (kind + ".svg"))
        for kind in ("trend_inflection_and_plateau", "multidim_anomaly_control_chart")
    }
    write(
        w / "checkpoints/S03_verify.json",
        dict(
            inv=di,
            f=fd,
            lock=lock_d,
            result=rh,
            viz_audit=digest(load(w / "viz_audit.json")),
            chart_shas=chart_shas,
            repro_sha=sha(o / "repro_exp_analysis.py"),
        ),
    )
    trace(w, "verify_causes", result=rh, fp=fp)
    return dict(fingerprint=fp, replay_mismatches=0)


if __name__ == "__main__":
    cli(parser("plan?", "output?", "review-overlay?", "rollback-verify", "stdlib-only"), main)
