from bisect import bisect_left
from root_cause_and_followup_verifier import *
from root_cause_and_followup_verifier import (
    _BATCH_COL_RX,
    _CELL_ANCHOR_RX,
    _anchor_entity_sets,
    _evidence_anchors,
    _quote_for_anchor,
)


TABLE_SCOPE = re.compile(r"(?i)(?<![a-z0-9])(t|sheet\s*|s)(\d+)(?![a-z0-9])|主表")
EXTERNAL_LABEL = re.compile(r"(?i)(?:(?<![a-z])(?:Table|Fig\.?|Sample|Split)|样品|样本|步骤)\s*$")
GROUP_SCOPE = re.compile(
    r"(?i)(?:每|各|本|该)(?:个)?(?:组|批次?|折|通道)|(?<![a-z0-9])CH\d+"
    r"|第\s*\d+\s*折|(?:fold|split)\s*\d+|(?<![a-z0-9])batch[_-][a-z0-9]+"
)
COUNT = re.compile(
    r"(?<![A-Za-z])(总计|共计?|全部|all|纳入|保留|合计|total)\s*(\d+)\s*"
    r"(行(?:记录)?|条曲线|个异常|条异常|rows|curves|anomalies)", re.I
)
_EN_ALL_KEPT = re.compile(r"(?i)\ball\s+(\d+)\s+(?:kept|valid|retained|included)\s+(?:rows|records)\b")
_EN_INPUT_ROWS = re.compile(r"(?i)\b(\d+)\s+input\s+(?:rows|records)\b")
_EN_EXCLUDED = re.compile(
    r"(?i)\b(?:excluding|excluded|exclude|after\s+excluding)\s+(\d+)\s+(?:non[- ]?detects?|missing|nd)\b"
)
_EN_INVERTED_COUNT = re.compile(
    r"(?i)\b(anomalies|curves)\s+(?:were|are|was|is|=|:)\s*(\d+)\b"
)
_N_EQ_RX = re.compile(r"(?i)(?<![A-Za-z0-9_])n\s*=\s*(\d+)\b")
_BATCH_COUNT_RX = re.compile(r"(?i)(?<!\d)(\d+)\s*(?:个\s*)?(?:批次|batches?)(?![a-z])")
_CHANNEL_COUNT_RX = re.compile(r"(?i)(?<!\d)(\d+)\s*(?:个\s*)?(?:通道|channels?)(?![a-z])")
_CI95_RX = re.compile(
    r"(?i)95%\s*(?:CI|置信区间)\s*[=:：]?\s*\[\s*"
    r"([-+]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?)\s*[,，]\s*"
    r"([-+]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?)\s*\]"
)
_P_EQ_RX = re.compile(
    r"(?i)(?<![A-Za-z])p\s*=\s*([-+]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?)"
)
_NUMBER_TOKEN_RX = re.compile(r"[-+]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?")
_BACKFILL_LITERAL_RX = re.compile(
    r"(?i)(?:实测(?:值)?|measured|读数|测量值)\s*(?:(?:slope|斜率))?\s*[为是:=：]?\s*"
    r"[-+]?\d+(?:\.\d+)?"
)
_METRIC_LITERAL_RX = re.compile(
    r"(?i)(?:峰面积|peak\s*area|浓度|concentration)\s*[为是:=：]?\s*([-+]?\d+(?:\.\d+)?)"
)
_SLOPE_LITERAL_RX = re.compile(
    r"(?i)(?<!实测)(?:slope|斜率)\s*[为是:=：]?\s*([-+]?\d+(?:\.\d+)?)"
)
_MEASURED_ZH_RX = re.compile(r"测得[^。；;,\n]{0,20}\d")
_STAT_P_THRESHOLDS = {0.05, 0.01, 0.001, 0.1}
_CHANNEL_COL_RX = re.compile(r"(?i)(?:^|[^a-z0-9])channel(?:$|[^a-z0-9])|通道")
_P_VALUE_KEY_RX = re.compile(r"(?i)^(?:p(?:val(?:ue)?|_|$)|.*_p$)")


def _collect_numeric(obj, skip_keys=(), out=None):
    if out is None:
        out = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in skip_keys:
                continue
            _collect_numeric(v, skip_keys, out)
    elif isinstance(obj, list):
        for v in obj:
            _collect_numeric(v, skip_keys, out)
    elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
        value = float(obj)
        if math.isfinite(value):
            out.append(value)
    return out


def _collect_p_values(obj, out=None):
    if out is None:
        out = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str) and _P_VALUE_KEY_RX.match(k):
                _collect_numeric(v, out=out)
            else:
                _collect_p_values(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _collect_p_values(v, out)
    return out


def _collect_statistical_p_values(f):
    out = []
    for key in ("statistical_tests", "multiple_testing", "variance_components"):
        if isinstance(f, dict) and key in f:
            _collect_p_values(f[key], out=out)
    return out


def _prose_context(f, inv=None, row_counts=None, quotes=None, w=None):
    f = as_dict(f)
    summary = as_dict(f.get("summary"))
    counts = {
        v for v in summary.values() if isinstance(v, int) and not isinstance(v, bool)
    }
    points = as_list(f.get("anomalies")) + as_list(f.get("baseline_noise_assessment"))
    group_counts = Counter()
    rep_counts = Counter()
    series_counts = Counter()
    ctrl_x_counts = Counter()
    batches, channels = set(), set()
    observed = []
    for point in points:
        if not isinstance(point, dict):
            continue
        dims = as_dict(point.get("dimensions"))
        if dims.get("batch"):
            batches.add(norm_entity("batches", dims["batch"]))
        if dims.get("channel"):
            channels.add(norm_entity("channels", dims["channel"]))
        group_counts[(point.get("table_id"), point.get("metric"), dump(dims))] += 1
        rep_counts[
            (
                point.get("table_id"),
                point.get("metric"),
                point.get("x"),
                dims.get("batch"),
                dims.get("channel"),
                dims.get("group"),
                dims.get("sample"),
            )
        ] += 1
        series_counts[
            (
                point.get("table_id"),
                point.get("metric"),
                dims.get("batch"),
                dims.get("channel"),
                dims.get("group"),
            )
        ] += 1
        if point.get("control"):
            ctrl_x_counts[(point.get("table_id"), point.get("metric"), point.get("x"))] += 1
        for key in ("value", "baseline", "deviation"):
            value = point.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                observed.append(float(value))
    counts.update(group_counts.values())
    counts.update(rep_counts.values())
    counts.update(series_counts.values())
    counts.update(ctrl_x_counts.values())
    if row_counts:

        def walk(value):
            if isinstance(value, dict):
                for item in value.values():
                    walk(item)
            elif isinstance(value, int) and not isinstance(value, bool):
                counts.add(value)

        walk(row_counts)
    trends = []
    slopes = []
    for trend in as_list(f.get("result_trends")):
        if not isinstance(trend, dict):
            continue
        slope = trend.get("slope")
        ci = trend.get("ci95")
        trends.append(
            dict(
                slope=float(slope) if isinstance(slope, (int, float)) and not isinstance(slope, bool) else None,
                ci95=list(ci) if isinstance(ci, list) and len(ci) == 2 else None,
            )
        )
        if isinstance(slope, (int, float)) and not isinstance(slope, bool):
            slopes.append(float(slope))
            observed.append(float(slope))
        for key in ("intercept", "start", "end", "peak", "control_value", "control_delta"):
            value = trend.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                observed.append(float(value))
        for pair in as_list(trend.get("points")):
            if isinstance(pair, (list, tuple)) and len(pair) >= 2:
                value = pair[1]
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    observed.append(float(value))
        n = trend.get("n")
        if isinstance(n, int) and not isinstance(n, bool):
            counts.add(n)
        pts = trend.get("points")
        if isinstance(pts, list):
            counts.add(len(pts))
    if inv:
        ei = as_dict(inv.get("entity_index"))
        for values in as_dict(ei.get("table_batches")).values():
            for value in as_list(values):
                batches.add(norm_entity("batches", value))
        for values in as_dict(ei.get("table_channels")).values():
            for value in as_list(values):
                channels.add(norm_entity("channels", value))
        for table in as_list(inv.get("tables")):
            if not isinstance(table, dict):
                continue
            if isinstance(table.get("n"), int):
                counts.add(table["n"])
            if isinstance(table.get("rows"), list):
                counts.add(len(table["rows"]))
            bcols = [c for c in as_list(table.get("columns")) if _BATCH_COL_RX.search(str(c))]
            ccols = [c for c in as_list(table.get("columns")) if _CHANNEL_COL_RX.search(str(c))]
            for row in as_list(table.get("rows")):
                if not isinstance(row, dict):
                    continue
                for col in bcols:
                    value = str(row.get(col, "")).strip()
                    if value:
                        batches.add(norm_entity("batches", value))
                for col in ccols:
                    value = str(row.get(col, "")).strip()
                    if value:
                        channels.add(norm_entity("channels", value))
    trace_values = set(_collect_numeric(f))
    if row_counts:
        trace_values.update(_collect_numeric(row_counts))
    quote_values = []
    for quote in as_list(quotes):
        quote_values.extend(float(x) for x in _NUMBER_TOKEN_RX.findall(as_str(quote)))
    trace_values.update(quote_values)
    chunk_values = set()
    if w is not None:
        cp = Path(w) / "context_chunks.json"
        if cp.is_file():
            try:
                for ch in load(cp):
                    if isinstance(ch, dict) and not ch.get("in_references"):
                        for tok in _NUMBER_TOKEN_RX.findall(as_str(ch.get("text"))):
                            try:
                                fv = float(tok)
                                if math.isfinite(fv):
                                    chunk_values.add(fv)
                            except ValueError:
                                pass
            except Exception:
                pass
    tv_sorted = sorted(trace_values)
    cv_sorted = sorted(chunk_values)
    return dict(
        counts=counts,
        batches=batches,
        channels=channels,
        trends=trends,
        slopes=slopes,
        observed=observed,
        p_values=_collect_statistical_p_values(f),
        trace_values=trace_values,
        chunk_values=chunk_values,
        tv_sorted=tv_sorted,
        cv_sorted=cv_sorted,
        quote_values=quote_values,
        inv=inv,
    )


def _has_near_sorted(arr, val, tol):
    if not arr:
        return False
    idx = bisect_left(arr, val - tol)
    return idx < len(arr) and abs(arr[idx] - val) <= tol


def _trace_table_values(ctx, value, unit_hint=None):
    tv = ctx.get("trace_values", set())
    cv = ctx.get("chunk_values", set())
    if value in tv or value in cv:
        return True
    tol = max(1e-9, abs(value) * 1e-6)
    tv_s = ctx.get("tv_sorted")
    cv_s = ctx.get("cv_sorted")
    if tv_s is not None and _has_near_sorted(tv_s, value, tol):
        return True
    if cv_s is not None and _has_near_sorted(cv_s, value, tol):
        return True
    if tv_s is None and (any(abs(value - x) <= tol for x in tv) or any(abs(value - x) <= tol for x in cv)):
        return True
    if unit_hint:
        u_clean = unit_hint.strip()
        for fam in RULE.get("units", {}).values():
            if u_clean in fam:
                src_scale = float(fam[u_clean])
                src_off = float(RULE.get("offset", {}).get(u_clean, 0.0))
                for dst_u, dst_scale in fam.items():
                    dst_off = float(RULE.get("offset", {}).get(dst_u, 0.0))
                    cand = (value * src_scale + src_off - dst_off) / float(dst_scale)
                    ctol = max(1e-9, abs(cand) * 1e-6)
                    if (tv_s is not None and _has_near_sorted(tv_s, cand, ctol)) or (tv_s is None and any(abs(cand - x) <= ctol for x in tv)):
                        return True
                break
    inv = ctx.get("inv")
    if not inv:
        return False
    for table in as_list(inv.get("tables")):
        if not isinstance(table, dict):
            continue
        for row in as_list(table.get("rows")):
            if not isinstance(row, dict):
                continue
            for cell in row.values():
                try:
                    num = float(str(cell).strip())
                except (TypeError, ValueError):
                    continue
                if math.isfinite(num) and abs(value - num) <= tol:
                    return True
    return False


def count_lookup(w, f):
    # Load local evidence only for scoped statements. A row can have multiple metrics.
    tables = {}
    table_ids = set()
    sheets = set()
    kept = set()
    state = {}

    def ensure():
        if state.get("ready"):
            return
        counts = load(w / "row_accounting.json")
        plan = load(w / "analysis_plan_lock.json")
        inv = load(w / "exp_inventory.json")
        for t in inv["tables"]:
            tid = t["table_id"]
            table_ids.add(tid)
            sheets.add(t["sheet"])
            if tid in counts:
                opts = as_dict(as_dict(plan.get("table_options")).get(tid))
                tables[tid] = (t, opts.get("dimension_cols", plan["dimension_cols"]), counts[tid])
        for point in f["baseline_noise_assessment"] + f["anomalies"]:
            kept.add((point["table_id"], point["row"]))
        state.update(ready=True, inv=inv, counts=counts, plan=plan)

    def lookup(candidates, groups, key, prefix):
        ensure()
        # Explicit table IDs stay binding even when unknown. Short aliases must
        # match inventory spelling (no zero-padding of sample or time labels).
        table = None
        for match in candidates:
            if match[0] == "主表" or match[1] == "T" or match[1].lower().startswith("sheet"):
                table = match
            elif table is None and (match[0].upper() in table_ids or match[0].lower() in sheets):
                table = match
        selected = list(tables)
        if table:
            if table[0] == "主表":
                selected = selected[:1]
            elif table[1].lower() == "t":
                selected = [k for k in selected if k == table[0].upper()]
            else:
                sheet = "s" + table[2].zfill(2)
                selected = [k for k in selected if tables[k][0]["sheet"] == sheet]
        if not groups:
            if not table:
                return {f["summary"].get(key)}
            if key in ("curves", "anomalies"):
                items = f["result_trends" if key == "curves" else key]
                totals = Counter(x["table_id"] for x in items)
                return {totals[k] for k in selected}
            return {tables[k][2][key] for k in selected}

        labels = [g[0].lower() for g in groups]
        channel = next((s for s in reversed(labels) if "通道" in s or s.startswith("ch")), None)
        batch_label = next((s for s in reversed(labels) if "批" in s or s.startswith("batch")), None)
        label = channel if channel and batch_label else labels[-1]
        if "组" in label:
            field = "group"
        elif "批" in label or label.startswith("batch"):
            field = "batch"
        elif "通道" in label or label.startswith("ch"):
            field = "channel"
        else:
            field = "split"
        explicit_batch = next((s for s in reversed(labels) if s.startswith("batch")), None)
        totals, by_batch = Counter(), Counter()

        def add(dims, n):
            value = dims.get(field, "").strip().lower()
            if not value or (label.startswith("ch") and value != label):
                return
            if field == "split" and re.search(r"\d", label):
                if re.sub(r"^(split|fold|s)[ _-]*", "", value) != re.search(r"\d+", label)[0]:
                    return
            batch = dims.get("batch", "").strip().lower()
            if explicit_batch and batch != explicit_batch:
                return
            totals[value] += n
            if field == "channel" and batch:
                by_batch[batch, value] += n

        if key in ("curves", "anomalies"):
            for item in f["result_trends" if key == "curves" else key]:
                if item["table_id"] in selected:
                    add(item["series" if key == "curves" else "dimensions"], 1)
        elif key in ("kept", "input_rows"):
            for tid in selected:
                t, dims, _ = tables[tid]
                for i, row in enumerate(t["rows"], t["first_row"]):
                    dimensions = {k: row[c] for k, c in dims.items()}
                    add(dimensions, key == "input_rows" or (tid, i) in kept)

        def measured(counts):
            values = set(counts.values())
            # “Each” requires a common count across all the named levels.
            if any(s.startswith(("每", "各")) for s in (label, batch_label or "")) and len(values) != 1:
                return set()
            return values

        if field == "channel" and batch_label:
            return measured(by_batch)
        values = measured(totals)
        if by_batch and not re.search(r"跨批|总计|合计|全部", prefix):
            values.update(measured(by_batch))
        return values

    def context():
        if "context" not in state:
            ensure()
            state["context"] = _prose_context(
                f, inv=state.get("inv"), row_counts=state.get("counts"), w=w
            )
        return state["context"]

    lookup.context = context
    return lookup


_BRACKET_DEPTH_RX = re.compile(r"\([^()]*\)|\[[^\[\]]*\]")
_CI_STRIP_RX = re.compile(
    r"(?:(?:90|95|99)%\s*(?:CI|PI|置信区间|预测区间)|置信区间|预测区间|IQR|bounds?|window|范围|区间)\s*(?:of|for|is|为)?\s*[=:：]?\s*(?:\[[^\]]*\]|\([^)]*\))",
    re.I,
)
_STATS_EQ_RX = re.compile(
    r"(?<![A-Za-z0-9_])(?:modified[_\s]*z|control[_\s]*z|z[_\s-]*score|mad|iqr|(?:adj\.?\s*|adjusted\s+)?r(?:²|\^?2)|cv|sd|se|sem|rmse|aic|bic|icc|var(?:iance)?|s(?:²|\^2)|σ(?:²|\^2)|sigma(?:\^?2|²)|(?:levene|brown[-\s]*forsythe)(?:['’]?s)?(?:\s*(?:f|stat(?:istic)?|p(?:_val(?:ue)?)?))?|(?:welch|student)(?:['’]?s)?(?:\s*t)?|shapiro(?:[-\s]*wilk)?(?:\s*(?:w|p))?|kruskal(?:[-\s]*wallis)?(?:\s*(?:h|p))?|mann[-\s]*whitney(?:\s*(?:u|p))?|wilcoxon(?:\s*(?:w|v|p))?|f\s*\(\s*\d+\s*,\s*\d+(?:\.\d+)?\s*\)|t\s*\(\s*\d+(?:\.\d+)?\s*\)|[tfwhu]\s*(?=\s*[=<>≤≥:~])|df|p_adj|p_fdr|p_val(?:ue)?|fdr|n|slope|斜率|均值|中位数|median)\s*[=<>≤≥:~]\s*[-+]?(?:\d+(?:\.\d+)?|\.\d+)(?:(?:[eE][+-]?\d+)|(?:\s*[×x*]\s*10\^?[+-]?\d+))?",
    re.I,
)
_P_COMPARE_STRIP_RX = re.compile(
    r"(?<![A-Za-z0-9_])(?:(?:levene|shapiro|welch|kruskal|wilcoxon|mann[-\s]*whitney)(?:['’]?s)?\s+)?(?:p|p_adj|p_fdr|p_value|q|fdr|α|alpha|threshold|阈值)\s*(?:[<>≤≥]\s*[-+]?(?:\d+(?:\.\d+)?|\.\d+)(?:(?:[eE][+-]?\d+)|(?:\s*[×x*]\s*10\^?[+-]?\d+))?|=\s*[-+]?(?:\d+(?:\.\d+)?|\.\d+)(?:(?:[eE][+-]?\d+)|(?:\s*[×x*]\s*10\^?[+-]?\d+)))",
    re.I,
)
_NUM_BULLET_RX = re.compile(r"(?:^|(?<=[;；\s]))\(?\d{1,2}\)[ \t]+")
_UNIT_VAL_RX = re.compile(
    r"(?<!\d)[-+]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?(?:\s*(?:±|\+/-)\s*\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)?\s*(?:mAU/min|AU/min|degC/min|K/min|mAU|AU|min|h|hr|ms|us|μs|µs|ns|sec|s|deg\s*C|degC|°C|℃|°F|K|mg/mL|μg/mL|µg/mL|ug/mL|mg/L|g/L|ug/L|μg/L|µg/L|ng/mL|ng/L|mmol/L|mol/L|umol/L|μmol/L|µmol/L|nmol/L|mM|uM|μM|µM|nM|pM|μL|uL|mL|Hz|kHz|kPa|MPa|nm|mm|cm|rpm|mV|V|kN)(?![A-Za-z0-9_])",
    re.I,
)


def _split_clauses_bracket_safe(text):
    out = []
    buf = []
    depth_p = 0
    depth_b = 0
    s = as_str(text)
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "(":
            depth_p += 1
            buf.append(ch)
        elif ch == ")" and depth_p > 0:
            depth_p -= 1
            buf.append(ch)
        elif ch == "[":
            depth_b += 1
            buf.append(ch)
        elif ch == "]" and depth_b > 0:
            depth_b -= 1
            buf.append(ch)
        elif depth_p == 0 and depth_b == 0 and (
            ch in "。；;，,！!？?\n"
            or (ch == "." and i + 1 < n and s[i + 1].isspace() and not s[max(0, i - 3):i].lower().endswith("fig"))
        ):
            seg = "".join(buf)
            if seg:
                out.append(seg)
            buf = []
        else:
            buf.append(ch)
        i += 1
    if buf:
        out.append("".join(buf))
    return out


def _strip_verified_quotes(text, quotes):
    out = text
    for q in quotes or ():
        qs = as_str(q).strip()
        if qs and not qs.isdigit():
            pat = (r"(?<!\d)" if qs[0].isdigit() else "") + re.escape(qs) + (r"(?!\d)" if qs[-1].isdigit() else "")
            out = re.sub(pat, lambda m: " " * len(m[0]), out)
    return out


def verify_exp_numbers(text, summary, lookup=None, quotes=None, context=None):
    if (
        context is None
        and lookup is not None
        and hasattr(lookup, "context")
        and isinstance(text, (dict, list))
    ):
        cache = {}

        def lazy_context():
            if "value" not in cache:
                cache["value"] = lookup.context()
            return cache["value"]

        context = lazy_context
    if isinstance(text, dict):
        return [
            e
            for k, v in text.items()
            if k not in AUD["skip_keys"]
            and k not in ("quote", "quotes", "anchor_quotes", "source_anchor", "anchors", "anchor")
            and not str(k).endswith("_quote")
            for e in verify_exp_numbers(v, summary, lookup, quotes, context)
        ]
    if isinstance(text, list):
        return [e for v in text for e in verify_exp_numbers(v, summary, lookup, quotes, context)]
    errors = []
    summary_ints = {
        v for v in as_dict(summary).values() if isinstance(v, int) and not isinstance(v, bool)
    }

    def resolve_context():
        if callable(context):
            return context()
        return context

    ctx_holder = []

    def get_ctx():
        if not ctx_holder:
            ctx_holder.append(resolve_context())
        return ctx_holder[0]

    def check(m, key, value, prefix):
        tables = [
            t for t in TABLE_SCOPE.finditer(prefix)
            if t[1] not in ("S", "s", "t") or not EXTERNAL_LABEL.search(prefix, 0, t.start())
        ]
        groups = list(GROUP_SCOPE.finditer(prefix))
        if tables or groups:
            valid = lookup(tables, groups, key, prefix) if lookup else set()
        else:
            valid = {summary.get(key)}
        if int(value) not in valid:
            errors.append(m[0])

    for clause in _split_clauses_bracket_safe(text):
        # Keep offsets into the original clause for table and dimension binding.
        masked = _strip_verified_quotes(clause, quotes)
        no_ci = _CI_STRIP_RX.sub(lambda m: " " * len(m[0]), masked)
        for m in _N_EQ_RX.finditer(no_ci):
            ctx = get_ctx()
            valid_counts = set(summary_ints)
            if isinstance(ctx, dict):
                valid_counts.update(ctx.get("counts") or ())
            if int(m[1]) not in valid_counts:
                errors.append(m[0])
        for extra_rx in (_CI_STRIP_RX, _STATS_EQ_RX, _P_COMPARE_STRIP_RX, _NUM_BULLET_RX, _UNIT_VAL_RX):
            masked = extra_rx.sub(lambda m: " " * len(m[0]), masked)
        for pattern in AUD["strip"]:
            masked = re.sub(pattern, lambda m: " " * len(m[0]), masked, flags=re.I)
        for m in COUNT.finditer(masked):
            unit = m[3].lower()
            if "曲线" in unit or unit == "curves":
                key = "curves"
            elif "异常" in unit or unit == "anomalies":
                key = "anomalies"
            elif m[1] in ("纳入", "保留"):
                key = "kept"
            elif (
                m[1].lower() in ("全部", "all")
                and re.search(r"有效|纳入|保留|kept", clause, re.I)
                and not re.search(r"输入|原始|input", clause, re.I)
            ):
                key = "kept"
            else:
                key = "input_rows"
            check(m, key, m[2], clause[:m.start(2)])
        for m in _EN_ALL_KEPT.finditer(masked):
            check(m, "kept", m[1], clause[:m.start(1)])
        for m in _EN_INPUT_ROWS.finditer(masked):
            check(m, "input_rows", m[1], clause[:m.start(1)])
        for m in _EN_EXCLUDED.finditer(masked):
            check(m, "missing_excluded", m[1], clause[:m.start(1)])
        for m in _EN_INVERTED_COUNT.finditer(masked):
            key = "anomalies" if m[1].lower() == "anomalies" else "curves"
            if int(m[2]) != summary.get(key):
                errors.append(m[0])
        for m in _BATCH_COUNT_RX.finditer(masked):
            ctx = get_ctx()
            if isinstance(ctx, dict) and ctx.get("inv") is not None:
                if int(m[1]) != len(ctx.get("batches") or ()):
                    errors.append(m[0])
        for m in _CHANNEL_COUNT_RX.finditer(masked):
            ctx = get_ctx()
            if isinstance(ctx, dict) and ctx.get("inv") is not None:
                if int(m[1]) != len(ctx.get("channels") or ()):
                    errors.append(m[0])
        for k in summary:
            for m in re.finditer(r"(?<!\w)" + re.escape(k) + r"[\"\s]*[:=]\s*(\d+)", clause):
                check(m, k, m[1], clause[:m.start()])
    return errors


def collect_payload_quotes(obj):
    out = []
    if isinstance(obj, dict):
        if isinstance(obj.get("quote"), str):
            out.append(obj["quote"])
        if isinstance(obj.get("quotes"), list):
            out.extend(x for x in obj["quotes"] if isinstance(x, str))
        if isinstance(obj.get("anchor_quotes"), dict):
            out.extend(x for x in obj["anchor_quotes"].values() if isinstance(x, str))
        for k, v in obj.items():
            if isinstance(v, (dict, list)):
                out.extend(collect_payload_quotes(v))
    elif isinstance(obj, list):
        for v in obj:
            out.extend(collect_payload_quotes(v))
    return out


def check_text(obj, f, w=None, backfill=True, quotes=None):
    lookup = count_lookup(w, f) if w else None
    all_quotes = quotes if quotes is not None else collect_payload_quotes(obj)
    ctx_cache = {}

    def get_ctx():
        if "ctx" not in ctx_cache:
            if lookup is not None and hasattr(lookup, "context"):
                ctx = lookup.context()
            else:
                ctx = _prose_context(f, quotes=all_quotes)
            ctx_cache["ctx"] = ctx
        return ctx_cache["ctx"]

    bad_nums = verify_exp_numbers(
        obj, f["summary"], lookup, quotes=all_quotes, context=get_ctx
    )
    require(not bad_nums, "unverified number: " + ", ".join(bad_nums[:3]))
    bad_claims = overclaim_scan(obj)
    require(not bad_claims, "overclaim: " + ", ".join(bad_claims[:3]))

    def text_fields(value, out):
        if isinstance(value, dict):
            for k, v in value.items():
                if (
                    k not in AUD["skip_keys"]
                    and k not in ("quote", "quotes", "anchor_quotes", "source_anchor", "anchors", "anchor")
                    and not str(k).endswith("_quote")
                ):
                    text_fields(v, out)
        elif isinstance(value, list):
            for v in value:
                text_fields(v, out)
        elif isinstance(value, str):
            out.append(value)
        return out

    def check_stats_hallucination(value):
        for raw in text_fields(value, []):
            for clause in _split_clauses_bracket_safe(raw):
                cleaned = _strip_verified_quotes(clause, all_quotes)
                for m in _CI95_RX.finditer(cleaned):
                    lo, hi = float(m[1]), float(m[2])
                    if lo > hi:
                        raise ValueError("invalid 95% CI: " + m[0])
                    ctx = get_ctx()
                    if re.search(r"斜率|slope", cleaned, re.I) and ctx.get("trends"):
                        matched = False
                        for trend in ctx["trends"]:
                            slope = trend.get("slope")
                            refs = []
                            if slope is not None:
                                refs.append((slope, slope, slope))
                            ci = trend.get("ci95")
                            if isinstance(ci, list) and len(ci) == 2:
                                try:
                                    c0, c1 = float(ci[0]), float(ci[1])
                                    refs.append((min(c0, c1), max(c0, c1), slope if slope is not None else (c0 + c1) / 2.0))
                                except (TypeError, ValueError):
                                    pass
                            for rlo, rhi, center in refs:
                                tol = max(
                                    abs(center or 0.0) * 0.05,
                                    max(abs(rlo), abs(rhi)) * 0.05,
                                    1e-6,
                                )
                                if lo <= rhi + tol and hi >= rlo - tol:
                                    matched = True
                                    break
                            if matched:
                                break
                        if not matched:
                            raise ValueError("unverified 95% CI: " + m[0])
                    else:
                        observed = ctx.get("observed") or []
                        if observed:
                            lo_v, hi_v = min(observed), max(observed)
                            span = max(abs(lo_v), abs(hi_v), 1.0)
                            deltas = [abs(float(tr["control_delta"])) for tr in (ctx.get("trends") or ()) if isinstance(tr, dict) and isinstance(tr.get("control_delta"), (int, float))]
                            max_d = max(deltas) if deltas else 0.0
                            lo_env = min(0.0, lo_v - 0.5 * span, -(hi_v - lo_v) - max_d - 1.0)
                            hi_env = max(1.0, hi_v + 0.5 * span, max_d + 1.0)
                            if not (lo_env <= lo <= hi <= hi_env):
                                raise ValueError("unverified 95% CI: " + m[0])
                for m in _P_EQ_RX.finditer(cleaned):
                    before = cleaned[: m.start()]
                    if re.search(r"(?:参考|reference|threshold|阈值|alpha|α)\s*$", before, re.I):
                        continue
                    if re.search(r"shapiro[^。；;\n]{0,30}$", before, re.I):
                        continue
                    try:
                        value = float(m[1])
                    except ValueError:
                        continue
                    if any(abs(value - t) <= 1e-12 for t in _STAT_P_THRESHOLDS):
                        continue
                    ctx = get_ctx()
                    p_values = ctx.get("p_values") or []
                    if not p_values:
                        continue
                    token = re.sub(r"^[+-]", "", m[1])
                    n_dec = len(token.split(".")[1]) if "." in token and "e" not in token.lower() else 6
                    tol = 0.5 * 10 ** (-n_dec) + 1e-9
                    matched = any(abs(value - p) <= max(tol, abs(p) * 1e-6) for p in p_values)
                    if not matched:
                        quote_vals = []
                        for quote in all_quotes or ():
                            quote_vals.extend(float(x) for x in _NUMBER_TOKEN_RX.findall(as_str(quote)))
                        matched = any(
                            abs(value - q) <= max(tol, abs(q) * 1e-6) for q in quote_vals
                        )
                    if not matched:
                        raise ValueError("unverified p-value: " + m[0])

    check_stats_hallucination(obj)

    def check_literals(value):
        if isinstance(value, dict):
            for k, v in value.items():
                if (
                    k not in AUD["skip_keys"]
                    and k not in ("quote", "quotes", "anchor_quotes", "source_anchor", "anchors", "anchor")
                    and not str(k).endswith("_quote")
                ):
                    check_literals(v)
        elif isinstance(value, list):
            for v in value:
                check_literals(v)
        else:
            cleaned = _strip_verified_quotes(as_str(value), all_quotes)
            m = _BACKFILL_LITERAL_RX.search(cleaned)
            if m:
                raise ValueError("use template_backfill for " + m[0])
            if _MEASURED_ZH_RX.search(cleaned):
                raise ValueError("use template_backfill for measured claim")
            quote_vals = []
            for quote in all_quotes or ():
                quote_vals.extend(float(x) for x in _NUMBER_TOKEN_RX.findall(as_str(quote)))
            for m in _METRIC_LITERAL_RX.finditer(cleaned):
                try:
                    value = float(m[1])
                except ValueError:
                    continue
                tol = max(1e-9, abs(value) * 1e-6)
                if any(abs(value - q) <= tol for q in quote_vals):
                    continue
                ctx = get_ctx()
                tail = cleaned[m.end():m.end()+24]
                um = re.match(r"\s*(mg/mL|μg/mL|µg/mL|ug/mL|mg/L|g/L|ug/L|μg/L|µg/L|ng/mL|ng/L|mmol/L|mol/L|umol/L|μmol/L|µmol/L|nmol/L|mM|uM|μM|µM|nM|pM|mAU|AU|degC|°C|℃|K|ms|us|μs|µs|s|min|h|mV|V|mm|cm|m|N|kN)(?![A-Za-z0-9_])", tail, re.I)
                if not _trace_table_values(ctx, value, unit_hint=um[1] if um else None):
                    raise ValueError("unverified metric literal: " + m[0])
            for m in _SLOPE_LITERAL_RX.finditer(cleaned):
                if cleaned[m.end():m.end()+2].lstrip()[:1] in ("%", "％"):
                    continue
                try:
                    value = float(m[1])
                except ValueError:
                    continue
                token = re.sub(r"^[+-]", "", m[1])
                n_dec = len(token.split(".")[1]) if "." in token and "e" not in token.lower() else 6
                tol = 0.5 * 10 ** (-n_dec) + 1e-9
                slopes = []
                ctx = get_ctx()
                if ctx:
                    slopes = list(ctx.get("slopes") or ())
                if not slopes:
                    slopes = [
                        float(t["slope"])
                        for t in as_list(f.get("result_trends"))
                        if isinstance(t, dict)
                        and isinstance(t.get("slope"), (int, float))
                        and not isinstance(t.get("slope"), bool)
                    ]
                matched_slope = any(abs(value - s) <= tol for s in slopes)
                if not matched_slope:
                    stail = cleaned[m.end():m.end()+24]
                    sm_u = re.match(r"\s*([A-Za-zμµ°℃]+)/([A-Za-z]+)\b", stail)
                    if sm_u:
                        uy, ux = sm_u.group(1), sm_u.group(2)
                        yf = next((fam for fam in RULE.get("units", {}).values() if uy in fam), None)
                        tfam = RULE.get("units", {}).get("time", {})
                        if yf and ux in tfam:
                            for tr in as_list(f.get("result_trends")):
                                if not isinstance(tr, dict) or not isinstance(tr.get("slope"), (int, float)):
                                    continue
                                tu = str(tr.get("unit") or "")
                                if tu in yf:
                                    for xu_base in ("min", "s", "h"):
                                        if xu_base in tfam:
                                            conv_s = value * (float(yf[uy]) / float(yf[tu])) * (float(tfam[xu_base]) / float(tfam[ux]))
                                            if abs(conv_s - float(tr["slope"])) <= max(tol * (abs(conv_s) / (abs(value) or 1.0)), 1e-6):
                                                matched_slope = True
                                                break
                                if matched_slope:
                                    break
                if not matched_slope:
                    raise ValueError("unverified slope literal: " + m[0])

    if backfill:
        check_literals(obj)


def claim_tags(text, known):
    return [
        tag for tag in re.findall(r"\[(C\d+)\]", text)
        if tag in known or re.fullmatch(r"C0\d+", tag)
    ]


def parity(w, o, inv=None, p=None, f=None, h=None, digs=None):
    if inv is None:
        inv = load(w / "exp_inventory.json")
    if p is None:
        p = load(w / "analysis_plan_lock.json")
    if f is None:
        f = load(w / FROZEN)
    if h is None:
        h = load(w / CAUSE)
    if digs is None:
        digs = {}
    for key, obj in (("inv", inv), ("p", p), ("f", f), ("h", h)):
        if key not in digs:
            digs[key] = digest(obj)
    if _parity_cache_ok(w, o, inv, p, f, h, digs):
        return inv, p, f, h
    f2, art = compute(inv, p)
    require(f2 == f, "frozen mismatch")
    for k, v in art.items():
        for root in ([w, o] if k.startswith("cleaned_tables/") else [w]):
            require(
                readable(root / k).read_bytes()
                == (v if isinstance(v, str) else dump(v) + "\n").encode(),
                "cleaning drift " + k,
            )
    h2 = verify(w, inv, f, *load(w / "cause_lock.json"))
    require(h2 == h, "causal drift")
    require(charts(w, o, f) == load(w / "viz_audit.json"), "viz audit")
    return inv, p, f, h


def _parity_cache_ok(w, o, inv, p, f, h, digs=None):
    try:
        digs = digs or {}
        di = digs.get("inv") or digest(inv)
        dp = digs.get("p") or digest(p)
        df = digs.get("f") or digest(f)
        dh = digs.get("h") or digest(h)
        s01 = load(w / "checkpoints/S01_S02_trend_anomaly.json")
        s03 = load(w / "checkpoints/S03_verify.json")
        art_shas = s01.get("art_shas") or {}
        ta = {x["tool"]: x for x in read_trace(w)}.get("trend_anomaly", {})
        if not (
            art_shas
            and s01.get("inventory") == di == ta.get("inventory")
            and s01.get("plan") == dp == ta.get("plan")
            and s01.get("result") == df == ta.get("result")
            and ta.get("art_shas") == art_shas
            and s03.get("inv") == di
            and s03.get("f") == df
            and s03.get("lock") == digest(load(w / "cause_lock.json"))
            and s03.get("result") == dh
            and s03.get("viz_audit") == digest(load(w / "viz_audit.json"))
            and s03.get("repro_sha") == sha(o / "repro_exp_analysis.py")
        ):
            return False
        for k, expected in art_shas.items():
            for root in ([w, o] if k.startswith("cleaned_tables/") else [w]):
                if sha(root / k) != expected:
                    return False
        for kind, expected in (s03.get("chart_shas") or {}).items():
            for root in (w, o):
                if sha(root / "charts" / (kind + ".svg")) != expected:
                    return False
        return True
    except (ValueError, OSError, KeyError, TypeError):
        return False


def _iter_contract_texts(obj, path="$.contract_values"):
    if isinstance(obj, str):
        yield path, obj
    elif isinstance(obj, dict):
        for key, value in obj.items():
            yield from _iter_contract_texts(value, f"{path}.{key}")
    elif isinstance(obj, list):
        for idx, value in enumerate(obj):
            yield from _iter_contract_texts(value, f"{path}[{idx}]")


def _claim_evidence_entities(ev, ei, ev_map, tables_by_id, tables_by_norm):
    found = {"runs": set(), "batches": set(), "channels": set(), "tables": set()}
    if not isinstance(ev, dict):
        return found
    anchors = _evidence_anchors(ev)
    for anchor in anchors:
        cell = _CELL_ANCHOR_RX.fullmatch(str(anchor))
        if cell:
            tid_norm = norm_entity("tables", cell[1])
            found["tables"].add(tid_norm)
            table = tables_by_id.get(cell[1].upper()) or tables_by_norm.get(tid_norm)
            if table:
                ridx = int(cell[2]) - table.get("first_row", 1)
                if 0 <= ridx < len(table.get("rows") or []):
                    row = table["rows"][ridx]
                    for column, value in row.items():
                        if not str(value).strip():
                            continue
                        if _BATCH_COL_RX.search(str(column)):
                            found["batches"].add(norm_entity("batches", value))
                        if _CHANNEL_COL_RX.search(str(column)):
                            found["channels"].add(norm_entity("channels", value))
                        for run in extract_entities(str(value))["runs"]:
                            found["runs"].add(norm_entity("runs", run))
            continue
        bound = _anchor_entity_sets(ev, anchor, ei, ev_map)
        for kind in found:
            found[kind].update(bound.get(kind, ()))
    if not anchors:
        for quote in [ev.get("quote")] + as_list(ev.get("quotes")):
            if not isinstance(quote, str):
                continue
            raw = extract_entities(quote)
            for kind, values in raw.items():
                for value in values:
                    found[kind].add(norm_entity(kind, value))
    return found


def reconcile(w, inv, f, h, payload):
    acc = ErrorAccumulator("reconcile")
    errors = validate_against_contract(
        payload, load(ROOT / "schemas/reconcile_payload.schema.json")
    )
    acc.extend_from_schema_errors(errors, "PAYLOAD_SCHEMA")
    acc.check(
        payload.get("ambiguities_retained") == inv["ambiguities_retained"],
        "AMBIGUITY_DRIFT",
        "ambiguity drift: copy ambiguities_retained verbatim from exp_inventory.json",
        path="$.ambiguities_retained",
    )
    for k in ("causal_hypotheses", "verification_steps", "followup_experiments"):
        if payload.get(k):
            acc.check(payload[k] == h[k], "FROZEN_DRIFT", "use frozen " + k, path="$." + k)
    for k, values in [
        ("trend_summaries", f["result_trends"]),
        ("anomaly_attributions", f["anomalies"]),
    ]:
        value_set = set(map(dump, values))
        for idx, item in enumerate(payload.get(k) or []):
            acc.check(dump(item) in value_set, "UNAUDITED_ITEM", "unaudited " + k, path=f"$.{k}[{idx}]")

    claims_list = as_list(payload.get("claims"))
    known = {c["id"] for c in claims_list if isinstance(c, dict) and isinstance(c.get("id"), str)}
    seen = set()
    tables_by_id = {t["table_id"]: t for t in inv.get("tables", [])}
    tables_by_norm = {norm_entity("tables", k): v for k, v in tables_by_id.items()}
    ei = as_dict(inv.get("entity_index"))
    known_entities = known_entity_keys(inv)
    ev_map = evidence_map(w)
    all_quotes = collect_payload_quotes(payload)

    for cidx, c in enumerate(claims_list):
        cpath = f"$.claims[{cidx}]"
        if not isinstance(c, dict):
            acc.add("CLAIM_FORMAT", "claim must be object", path=cpath)
            continue
        cid = as_str(c.get("id"))
        claim_text = as_str(c.get("text"))
        raw_claim = extract_entities(claim_text)
        claim_sets = {
            kind: {norm_entity(kind, value) for value in values}
            for kind, values in raw_claim.items()
        }
        for kind, values in raw_claim.items():
            for value in values:
                if norm_entity(kind, value) not in known_entities[kind]:
                    acc.add(
                        "FABRICATED_ENTITY",
                        f"fabricated entity in claim: {value}",
                        path=cpath + ".text",
                        fix_hint="Use only entities present in the inventory tables or non-reference evidence.",
                    )
        acc.check(
            bool(re.fullmatch("C[0-9]+", cid)) and cid not in seen and bool(as_str(c.get("text")).strip()),
            "CLAIM_ID_OR_TEXT",
            "claim id/text invalid",
            path=cpath,
        )
        seen.add(cid)
        evs = c.get("evidence")
        acc.check(isinstance(evs, list) and bool(evs), "CLAIM_EVIDENCE_MISSING", "claim evidence", path=cpath + ".evidence")
        ev_sets = {"batches": set(), "tables": set(), "channels": set()}
        for eidx, ev in enumerate(as_list(evs)):
            for cerr in cite_errors(w, ev, tables_by_id=tables_by_id, ev_map=ev_map):
                acc.add("CLAIM_CITE_ERROR", cerr, path=f"{cpath}.evidence[{eidx}]", fix_hint="Provide valid non-reference anchor(s) and verbatim quote(s).")
            found = _claim_evidence_entities(ev, ei, ev_map, tables_by_id, tables_by_norm)
            for kind in ev_sets:
                ev_sets[kind].update(found[kind])
        for kind, label in (("batches", "batch"), ("tables", "table"), ("channels", "channel")):
            if claim_sets[kind] and ev_sets[kind] and not (claim_sets[kind] & ev_sets[kind]):
                acc.add(
                    "CROSS_RECORD_MISMATCH",
                    f"claim {label} conflicts with bound evidence",
                    path=cpath + ".evidence",
                    fix_hint="Bind evidence from the same batch, table, and channel as the claim.",
                )
        acc.check(
            set(c) <= {"id", "text", "evidence", "element_refs"},
            "UNEXPECTED_CLAIM_FIELD",
            "unexpected claim field",
            path=cpath,
        )
        acc.check(
            not claim_tags(as_str(c.get("text")), known),
            "NESTED_CLAIM_ID",
            "nested claim id",
            path=cpath + ".text",
        )
        c["element_refs"] = f["element_refs"]

    for path, text in _iter_contract_texts(as_dict(payload.get("contract_values"))):
        for kind, values in extract_entities(text).items():
            for value in values:
                if norm_entity(kind, value) not in known_entities[kind]:
                    acc.add(
                        "FABRICATED_ENTITY",
                        f"fabricated entity in contract_values: {value}",
                        path=path,
                        fix_hint="Use only entities present in the inventory tables or non-reference evidence.",
                    )

    text_payload = {
        k: v
        for k, v in as_dict(payload).items()
        if k
        not in [
            "contract_values",
            "uncertainty",
            "ambiguities_retained",
            "causal_hypotheses",
            "verification_steps",
            "followup_experiments",
            "trend_summaries",
            "anomaly_attributions",
        ]
    }
    try:
        check_text(text_payload, f, w, quotes=all_quotes)
    except ValueError as exc:
        acc.add("PROSE_AUDIT_FAILED", str(exc), path="$.claims", fix_hint="Fix unverified count/literal or overclaim in claims.")
    try:
        check_text(
            {
                k: v
                for k, v in as_dict(payload.get("contract_values")).items()
                if k not in ("year", "title", "version", "metadata")
            },
            f,
            w,
            quotes=all_quotes,
        )
    except ValueError as exc:
        acc.add("CONTRACT_VALUES_AUDIT_FAILED", str(exc), path="$.contract_values")

    acc.check(
        not verify_exp_numbers(snippet(f), f["summary"]),
        "SNIPPET_SELF_AUDIT",
        "snippet self audit",
        path="$.snippet",
    )
    acc.raise_if_errors()
    adv = as_list(as_dict(f.get("assumptions")).get("_advisory_issues"))
    if adv:
        unc = list(payload.get("uncertainty") or [])
        for a in adv:
            if a not in unc:
                unc.append(a)
        payload["uncertainty"] = unc
    return dict(summary=f["summary"], analysis=digest(f), causes=digest(h), payload=payload)


def main(a):
    w = a.work
    digs = {}
    inv, p, f, h = parity(w, a.output, digs=digs)
    result = reconcile(w, inv, f, h, load(a.payload))
    write(w / "reconciled_exp_metrics.json", result)
    write(w / "verified_exp_snippet.md", snippet(f))
    write(
        w / "checkpoints/S04_reconcile.json",
        dict(
            inv=digs.get("inv") or digest(inv),
            f=digs.get("f") or digest(f),
            h=digs.get("h") or digest(h),
            payload=digest(result["payload"]),
            result=digest(result),
        ),
    )
    trace(w, "reconcile", result=digest(result))
    return result["summary"]


if __name__ == "__main__":
    cli(parser("payload"), main)
