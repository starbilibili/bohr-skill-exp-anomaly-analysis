from exp_reconciler import *

REPORT = "exp_analysis_report.md"
BRIEF = "final_reply_brief.md"
TRACE = "tool_trace.json"


BRIEF_TOKEN = re.compile(r"[^\x00-\x7f]|[a-zA-Z0-9]{1,4}|[^\s\w]|\n")
# Keep complete numbers (including exponents) and English words at the cutoff.
BRIEF_UNIT = re.compile(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?|[A-Za-z]+|.", re.S)


def brief_fits(text):
    return bool(text.strip()) and len(text) <= 2500 and len(BRIEF_TOKEN.findall(text)) <= 400


def make_brief(data):
    prefix = template_backfill("保留 {{summary.kept}} 行，筛查出 {{summary.anomalies}} 个异常点。", data)
    suffix = " 相关不代表因果。详见 exp_analysis_report.md 和复核矩阵。"
    body = template_backfill(data["claims"][0]["text"], data)
    if not brief_fits(prefix + body + suffix):
        budget = 400 - len(BRIEF_TOKEN.findall(prefix + "…" + suffix))
        limit = 2500 - len(prefix + "…" + suffix)
        tokens = list(BRIEF_TOKEN.finditer(body[:limit]))
        if len(tokens) > budget:
            limit = tokens[budget].start()
        end = boundary = 0
        for unit in BRIEF_UNIT.finditer(body):
            if unit.end() > limit:
                break
            end = unit.end()
            if unit[0].isspace() or unit[0] in "。！？；，、：.!?;,:)]）】":
                boundary = end
        body = body[:boundary or end].rstrip() + "…"
    return prefix + body + suffix


def template_backfill(text, obj):
    def token(m):
        v = obj
        for k in m[1].split("."):
            v = v[int(k)] if isinstance(v, list) else v[k]
        return v if isinstance(v, str) else dump(v)

    return re.sub(r"\{\{([\w.]+)\}\}", token, text)


def project(data, schema):
    result = with_status(data, schema, True)
    for s in property_specs(schema, "summary"):
        if validate_against_contract(
            result["summary"], s, root_schema=schema
        ) and not validate_against_contract(dump(result["summary"]), s, root_schema=schema):
            result["summary"] = dump(result["summary"])
            break
    return prune_closed(result, schema, schema)


def compile_case(w, inv, f, h, m, case, draft, append, projection):
    schema, notes = contract(case)
    require(digest(case) == inv["case_digest"], "case content drift")
    require(case.get("case_id") == inv["case_id"] and inv["case_id"] != None, "case_id")
    p = m["payload"]
    claims = p["claims"]
    uncertainty = (
        (p.get("uncertainty") or [])
        + inv["ambiguities_retained"]
        + inv["blocking_issues"]
        + ["筛查阈值不证明因果，待独立复核。"]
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
            controls=load(w / "analysis_plan_lock.json")["controls"],
        ),
        basis_and_risks=claims + uncertainty,
        confirmation_items=[x["human_confirmation_items"] for x in h["followup_experiments"]],
    )
    check_text(
        {
            k: v
            for k, v in projection.items()
            if k not in ("year", "title", "version", "metadata")
        },
        f,
        w,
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
    check_text(draft, f, w)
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
        sections[-1] += "\n" + line + "\n"

    section("盘点、要素与歧义")
    add("输入版本见文末。要素定位 " + dump(f["element_refs"]))
    for k, anchor in f["element_refs"].items():
        block = next(
            (x for x in lines(w / "context_chunks.jsonl") if x["anchor"] == anchor), None
        )
        add(k + " · " + anchor + " · " + (block["text"][:250] if block else "材料缺失"))
    for x in uncertainty:
        add("- " + str(x))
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
                + " · 未纳入定量拟合，保留原始口径。"
            )
    section("清洗守恒与分布变化")
    add(dump(f["summary"]))
    for tid, cols in load(w / "distribution_shifts.json").items():
        for k, v in cols.items():
            add(
                f"- {tid} {k} · n {v['before']['n']} → {v['after']['n']} · median {v['before'].get('median')} → {v['after'].get('median')}"
            )
    section("走势与转折")
    add("按横坐标汇总中位数。OLS 区间假设残差独立同方差，重复测量仅作描述。")
    for t in f["result_trends"]:
        add(
            "- "
            + t["source"]
            + " "
            + t["sheet"]
            + " "
            + t["metric"]
            + " "
            + dump(t["series"])
            + " · "
            + dump(
                {
                    k: t[k]
                    for k in [
                        "window",
                        "control_ref",
                        "fitting_method",
                        "slope",
                        "ci95",
                        "r2",
                        "rmse",
                        "theil_sen",
                        "spearman",
                        "inflection_points",
                        "plateau_intervals",
                        "control_delta",
                        "unit",
                    ]
                }
            )
        )
    section("异常与正常波动")
    add("分层筛查参数 " + dump(f["thresholds"]) + "。正常和无法判断的点逐行列于审计表。")
    for r in f["anomalies"]:
        add(
            "- "
            + r["anomaly_id"]
            + " "
            + r["source"]
            + " "
            + r["sheet"]
            + " row "
            + str(r["row"])
            + " "
            + dump(r["dimensions"])
            + " · "
            + r["metric"]
            + " Δ "
            + str(r["deviation"])
            + " Z "
            + str(r["modified_z"])
        )
    section("候选原因与反证")
    for c in h["causal_hypotheses"]:
        add(
            f"{c['evidence_strength_rank']}. {c['hypothesis']} · 支持 {dump(c['supporting_evidence'])} · 反证 {dump(c['excluding_or_counter_evidence'])} · {c['correlation_not_causation_risk']}"
        )
    section("复核与下轮建议")
    for x in h["verification_steps"] + h["followup_experiments"]:
        add("- " + dump({k: v for k, v in x.items() if k != "element_refs"}))
    section("图形审计与复算")
    add(
        "SVG 逆算 "
        + dump(load(w / "viz_audit.json"))
        + "。运行 python3 -B repro_exp_analysis.py 复算。"
    )
    for name in ["trend_inflection_and_plateau", "multidim_anomaly_control_chart"]:
        add("![" + name + "](charts/" + name + ".svg)")
    add(
        "\x60\x60\x60mermaid\ngraph LR\n A[定位偏离] --> B[匹配对照] --> C[查找反证] --> D[独立复测]\n\x60\x60\x60"
    )
    section("证据链与版本")
    lookup = count_lookup(w, f)

    def render(text):
        filled = template_backfill(text, data)
        require(not verify_exp_numbers(filled, f["summary"], lookup), "unverified number")
        return filled

    add(render(draft))
    for c in claims:
        tag = "[" + c["id"] + "]"
        require(append or tag in draft or not draft, "missing claim")
        add(
            tag
            + " "
            + render(c["text"]).replace("\n", " ")
            + " · "
            + compact([e["anchor"] for e in c["evidence"]])
            + " · "
            + " / ".join(e["quote"].replace("\n", " ") for e in c["evidence"][:12])
        )
    for x in sources:
        add("- " + dump(x))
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
    brief = make_brief(data)
    artifacts = {
        REPORT: "\n".join(sections),
        "anomaly_and_trend_audit.csv": csv_text(audit),
        "causal_and_verification_matrix.csv": csv_text(matrix),
        BRIEF: brief,
    }
    return project(data, schema), artifacts, schema


def main(a):
    w = a.work
    o = a.output
    inv, p, f, h = parity(w, o)
    case = json.loads(decode(readable(a.case).read_bytes())[0])
    args = [
        case,
        readable(a.draft_report).read_text() if a.draft_report else "",
        a.append_missing_claims,
        load(a.projection) if a.projection else {},
    ]
    m = load(w / "reconciled_exp_metrics.json")
    require(m == reconcile(w, inv, f, h, m["payload"]), "reconcile stale")
    result, art, schema = compile_case(w, inv, f, h, m, *args)
    for k, v in art.items():
        write(o / k, v)
    write(w / "compile_inputs.json", args)
    candidate = dict(case_id=inv["case_id"], result=result)
    write(w / "candidate.json", candidate)
    write(o / "result.json", downgrade(result, schema, ["pending audit"]))
    trace(
        w,
        "compile",
        candidate=digest(candidate),
        initial=sha(o / "result.json"),
        inputs=digest(args),
    )
    write(o / TRACE, lines(w / "tool_trace.jsonl"))
    return dict(pending_audit=True)


if __name__ == "__main__":
    cli(parser("case", "output", "draft-report?", "append-missing-claims", "projection?"), main)
