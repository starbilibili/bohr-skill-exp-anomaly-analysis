from root_cause_and_followup_verifier import *


TABLE_SCOPE = re.compile(r"(?i)(?<![a-z0-9])(t|sheet\s*|s)(\d+)(?![a-z0-9])|主表")
EXTERNAL_LABEL = re.compile(r"(?i)(?:(?<![a-z])(?:Table|Fig\.?|Sample|Split)|样品|样本|步骤)\s*$")
GROUP_SCOPE = re.compile(
    r"(?i)(?:每|各|本|该)(?:个)?(?:组|批次?|折|通道)|(?<![a-z0-9])CH\d+"
    r"|第\s*\d+\s*折|(?:fold|split)\s*\d+|(?<![a-z0-9])batch[_-][a-z0-9]+"
)
COUNT = re.compile(
    r"(总计|共计?|全部|纳入|保留|合计|total)\s*(\d+)\s*"
    r"(行(?:记录)?|条曲线|个异常|条异常|rows|curves|anomalies)", re.I
)


def count_lookup(w, f):
    # Load local evidence only for scoped statements. A row can have multiple metrics.
    tables = {}
    table_ids = set()
    sheets = set()
    kept = set()

    def lookup(candidates, groups, key, prefix):
        if not tables:
            counts = load(w / "row_accounting.json")
            plan = load(w / "analysis_plan_lock.json")
            for t in load(w / "exp_inventory.json")["tables"]:
                tid = t["table_id"]
                table_ids.add(tid)
                sheets.add(t["sheet"])
                if tid in counts:
                    opts = as_dict(as_dict(plan.get("table_options")).get(tid))
                    tables[tid] = (t, opts.get("dimension_cols", plan["dimension_cols"]), counts[tid])
            for point in f["baseline_noise_assessment"] + f["anomalies"]:
                kept.add((point["table_id"], point["row"]))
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

    return lookup


def verify_exp_numbers(text, summary, lookup=None):
    if isinstance(text, dict):
        return [
            e
            for k, v in text.items()
            if k not in AUD["skip_keys"] + ["contract_values", "uncertainty"]
            for e in verify_exp_numbers(v, summary, lookup)
        ]
    if isinstance(text, list):
        return [e for v in text for e in verify_exp_numbers(v, summary, lookup)]
    errors = []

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

    for clause in re.split(r"[。；;，,！!？?\n]|(?<!\bFig)\.(?=\s)", as_str(text), flags=re.I):
        # Keep offsets into the original clause for table and dimension binding.
        masked = clause
        for pattern in AUD["strip"]:
            masked = re.sub(pattern, lambda m: " " * len(m[0]), masked, flags=re.I)
        for m in COUNT.finditer(masked):
            unit = m[3].lower()
            key = (
                "curves" if "曲线" in unit or unit == "curves"
                else "anomalies" if "异常" in unit or unit == "anomalies"
                else "kept" if m[1] in ("纳入", "保留") else "input_rows"
            )
            check(m, key, m[2], clause[:m.start(2)])
        for k in summary:
            for m in re.finditer(r'(?<!\w)' + re.escape(k) + r'["\s]*[:=]\s*(\d+)', clause):
                check(m, k, m[1], clause[:m.start()])
    return errors


def check_text(obj, f, w=None, backfill=True):
    lookup = count_lookup(w, f) if w else None
    require(not verify_exp_numbers(obj, f["summary"], lookup), "unverified number")
    require(not overclaim_scan(obj), "overclaim")

    def check_literals(value):
        if isinstance(value, dict):
            for k, v in value.items():
                if k not in AUD["skip_keys"]:
                    check_literals(v)
        elif isinstance(value, list):
            for v in value:
                check_literals(v)
        else:
            m = re.search(
                r"(?i)(?:实测(?:值)?|measured|读数|测量值|slope|斜率)\s*[为是:=：]?\s*([-+]?\d+(?:\.\d+)?)",
                as_str(value),
            )
            if m:
                raise ValueError("use template_backfill for " + m[0])

    if backfill:
        check_literals(obj)


def claim_tags(text, known):
    return [
        tag for tag in re.findall(r"\[(C\d+)\]", text)
        if tag in known or re.fullmatch(r"C0\d+", tag)
    ]


def parity(w, o):
    inv = load(w / "exp_inventory.json")
    p = load(w / "analysis_plan_lock.json")
    f, art = compute(inv, p)
    require(f == load(w / FROZEN), "frozen mismatch")
    for k, v in art.items():
        for root in ([w, o] if k.startswith("cleaned_tables/") else [w]):
            require(
                readable(root / k).read_bytes()
                == (v if isinstance(v, str) else dump(v) + "\n").encode(),
                "cleaning drift " + k,
            )
    h = verify(w, inv, f, *load(w / "cause_lock.json"))
    require(h == load(w / CAUSE), "causal drift")
    require(charts(w, o, f) == load(w / "viz_audit.json"), "viz audit")
    return inv, p, f, h


def reconcile(w, inv, f, h, payload):
    errors = validate_against_contract(
        payload, load(ROOT / "schemas/reconcile_payload.schema.json")
    )
    require(not errors, errors)
    require(payload.get("ambiguities_retained") == inv["ambiguities_retained"], "ambiguity drift")
    for k in ("causal_hypotheses", "verification_steps", "followup_experiments"):
        if payload.get(k):
            require(payload[k] == h[k], "use frozen " + k)
    for k, values in [
        ("trend_summaries", f["result_trends"]),
        ("anomaly_attributions", f["anomalies"]),
    ]:
        for item in payload.get(k) or []:
            require(item in values, "unaudited " + k)
    known = {c["id"] for c in payload["claims"]}
    seen = set()
    for c in payload["claims"]:
        require(
            re.fullmatch("C[0-9]+", c["id"]) and c["id"] not in seen and c["text"].strip(),
            "claim id",
        )
        seen.add(c["id"])
        require(c.get("evidence"), "claim evidence")
        for ev in c["evidence"]:
            cite(w, ev)
        require(
            set(c) <= set(["id", "text", "evidence", "element_refs"]), "unexpected claim field"
        )
        require(not claim_tags(c["text"], known), "nested claim id")
        c["element_refs"] = f["element_refs"]
    check_text(
        {
            k: v
            for k, v in payload.items()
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
        },
        f,
        w,
    )
    check_text(
        {
            k: v
            for k, v in as_dict(payload.get("contract_values")).items()
            if k not in ("year", "title", "version", "metadata")
        },
        f,
        w,
    )
    require(not verify_exp_numbers(snippet(f), f["summary"]), "snippet self audit")
    return dict(summary=f["summary"], analysis=digest(f), causes=digest(h), payload=payload)


def main(a):
    w = a.work
    inv, p, f, h = parity(w, a.output)
    result = reconcile(w, inv, f, h, load(a.payload))
    write(w / "reconciled_exp_metrics.json", result)
    write(w / "verified_exp_snippet.md", snippet(f))
    trace(w, "reconcile", result=digest(result))
    return result["summary"]


if __name__ == "__main__":
    cli(parser("payload"), main)
