"""Read-only inventory. Never execute case scripts."""

from common import *


def chunks(text, aid, ext=""):
    refs = False
    for p, page in enumerate(text.split("\f"), 1):
        block = []

        def emit(rows, suffix=""):
            return dict(
                anchor=f"{aid}:p{p}:l{rows[0][0]}" + suffix,
                text="\n".join(v for _, v in rows),
                in_references=refs,
            )

        if ext in (".json", ".yaml", ".yml"):
            yield emit([(1, page)])
            continue
        for i, s in enumerate(page.splitlines() + [""], 1):
            title = s.strip().lstrip("# ").strip()
            ref = bool(
                re.fullmatch(r"(?i)(?:\d+\.?\s*)?(references|bibliography|参考文献):?", title)
            )
            reset = leaves_references(title, s)
            if not title or ref or reset or s.startswith("#"):
                if len(block) > 1:
                    yield emit(block, "-l" + str(block[-1][0]))
                block = []
            if not title:
                continue
            if ref:
                refs = True
            elif reset:
                refs = False
            if block:
                yield emit([block[-1], (i, s)], "+")
            block.append((i, s))
            yield emit([(i, s)])


def numeric(s):
    try:
        return math.isfinite(float(s))
    except (ValueError, TypeError):
        return False


def grid(text, ext):
    if ext == ".md":
        body = re.sub(
            r"(?ms)^[ \t]*(?:\x60{3}|~~~).*?^[ \t]*(?:\x60{3}|~~~)",
            lambda m: "\n" * m[0].count("\n"),
            text,
        )
        for m in re.finditer(r"(?m)(?:^[ \t]*\|.*\|[ \t]*(?:\n|$)){3,}", body):
            rows = [l.strip().strip("|").split("|") for l in m[0].strip().splitlines()]
            if re.fullmatch(r"[\s:|-]+", "".join(rows[1])):
                yield "md", ([[]] * (body[: m.start()].count("\n") + 1) + [rows[0]] + rows[2:])
    elif ext in (".txt", ".tsv", ".dat", ".csv"):
        # Keep leading blank lines so table anchors retain physical row numbers.
        lines = text.splitlines(keepends=True)
        for i, line in enumerate(lines):
            if line.lstrip().startswith(("#", "%")):
                lines[i] = "\n"
            elif line.strip():
                break
        sample = [line for line in lines if line.strip()][:64]

        def score(delimiter):
            rows = csv.reader(sample, delimiter=delimiter) if delimiter else map(str.split, sample)
            widths = Counter(len(r) for r in rows if len(r) > 1)
            return max(widths.values(), default=0)

        d = max([",", "\t", ";", "|", None], key=score)
        rows = list(csv.reader(lines, delimiter=d)) if d else [x.split() for x in lines]
        if ext in (".txt", ".dat") and not any(sum(map(numeric, r)) >= 2 for r in rows):
            return
        yield "data", rows


def table(rows, name, asset, j):
    n = Counter(len(r) for r in rows if any(r)).most_common(1)
    if not n:
        return None
    start = next(i for i, r in enumerate(rows) if len(r) >= n[0][0] and any(r))
    rows = rows[start:]
    width = max(map(len, rows))
    noheader = all(numeric(v) for v in rows[0])
    cols = []
    for i, h in enumerate([""] * width if noheader else rows[0] + [""] * (width - len(rows[0]))):
        h = h.strip() or f"c{i+1}"
        while h in cols:
            h += "_"
        cols.append(h)
    vals = [dict(zip(cols, r + [""] * (width - len(r)))) for r in rows[int(not noheader) :]]
    profiles = {}
    for c in cols:
        values = [r[c].strip() for r in vals]
        nums = [float(x) for x in values if numeric(x)]
        levels = set(values)
        profile = dict(
            missing=sum(x in RULE["missing"] for x in values),
            numeric=len(nums),
            sodium=values.count("Na"),
            range=[min(nums), max(nums)] if nums else [],
            mixed=0 < len(nums) < len(values),
            unit_hint=re.findall(r"[\[(]([^)\]]+)", c),
        )
        if len(levels) <= 100:
            order = RULE["ordinal"]
            profile["levels"] = sorted(
                levels,
                key=lambda x: (order.index(x) if x in order else len(order), natural(x), x),
            )
        profiles[c] = profile
    return dict(
        asset_id=asset["asset_id"],
        source=asset["source"],
        sheet=f"s{j:02}",
        sheet_name=name,
        columns=cols,
        profiles=profiles,
        n=len(vals),
        rows=vals,
        first_row=start + 1 + int(not noheader),
    )


def from_records(arr):
    cols = list(dict.fromkeys(k for r in arr for k in r))
    return [cols] + [["" if r.get(k) is None else str(r[k]) for k in cols] for r in arr]


def parse(path, a, stdlib, json_meta=None):
    ext = path.suffix.lower()
    text = ""
    grids = []
    if ext == ".pdf":
        d = extract_pdf(path, stdlib)
        text = "\f".join("\n".join(ls) for _, ls in d.pop("pages"))
        a.update(d)
    elif ext == ".xlsx":
        grids = list(xlsx(path))
    elif ext in (".sqlite", ".db", ".sqlite3"):
        grids = list(sqltables(path))
    elif ext in ".csv .txt .dat .tsv .md .json .jsonl .yaml .yml .m .py .log .tex .html".split():
        text, a["encoding"] = decode(path.read_bytes())
        if ext == ".json":
            obj = json.loads(text)
            if json_meta is not None:
                json_meta.update(as_dict(obj))
        if a["role"] != "control_meta":
            grids = list(grid(text, ext))
            if ext == ".json":
                for k, v in (obj.items() if isinstance(obj, dict) else [("data", obj)]):
                    if isinstance(v, list) and v and all(isinstance(r, dict) for r in v):
                        grids.append((k, from_records(v)))
            if ext in (".m", ".py", ".log", ".jsonl"):
                a["role"] = "device_or_script_log"
                a["parameters"] = dict(
                    re.findall(r"(?m)^\s*([A-Za-z_]\w*)\s*=\s*([-+.\deE]+)", text)
                )
                a["events"] = [
                    dict(line=i, text=l[:320])
                    for i, l in enumerate(text.splitlines(), 1)
                    if re.search(
                        r"(?i)alarm|channel|batch|fault|warning|threshold|采样|阈值|报警|\d\d:\d\d",
                        l,
                    )
                ]
    else:
        a["status"] = "unsupported"
    ts = [t for j, (name, rows) in enumerate(grids, 1) if (t := table(rows, name, a, j))]
    if ts:
        a["role"] = "experimental_data_table"
        if ext in (".db", ".sqlite", ".sqlite3") and any(
            c["mixed"] for t in ts for c in t["profiles"].values()
        ):
            a["issues"].append("sqlite_text_numeric_mix")
        if ext != ".md":
            text = ""
    if ext in (".pdf", ".md"):
        a["availability"] = (
            "abstract_only_insufficient"
            if re.search(r"(?im)^#*\s*abstract\b", text)
            and len(text) < 4000
            and text.count("\f") < 2
            and not any(
                BODY_HEADING.match(l.lstrip("# "))
                and not re.match(r"(?i)(methods|results|conclusions?)\s*[:：]", l.lstrip("# "))
                for l in text.splitlines()
            )
            else "fulltext"
        )
    return ts, text


def files(root, exclude, issues):
    def visit(d):
        try:
            mode = d.stat().st_mode
            require(mode & 0o444 and mode & 0o111, "directory")
            entries = sorted(d.iterdir(), key=lambda x: natural(x.name))
        except (OSError, ValueError):
            issues.append("unreadable directory " + str(d.relative_to(root)))
            return
        for p in entries:
            rel = p.relative_to(root).as_posix()
            if rel in exclude:
                continue
            if p.is_symlink():
                issues.append("symlink " + rel)
            elif p.is_dir():
                yield from visit(p)
            else:
                yield p

    yield from visit(root)


def main(a):
    w = a.work
    root = absolute(a.input)
    require(not (w / "roots.json").is_symlink(), "work boundary")
    require(absolute(a.case).is_relative_to(root), "case outside input")
    assets = []
    tables = []
    blocks = []
    amb = []
    issues = []
    cohorts = []
    elements = {k: [] for k in RULE["elements"]}
    case = {}
    bounds = {}
    declarations = defaultdict(set)
    for i, p in enumerate(files(root, a.exclude or [], issues), 1):
        aid = f"A{i:03}"
        meta = p in [
            absolute(a.case),
            absolute(a.task) if a.task else root / "task.md",
        ] or p.name in ("task.md", "case.json")
        row = dict(
            asset_id=aid,
            source=str(p.relative_to(root)),
            role="control_meta" if meta else "study_document",
            issues=[],
            status="ok",
        )
        assets.append(row)
        try:
            b = readable(p).read_bytes()
            rel = "snapshots/raw/" + aid + "__" + re.sub(r"[^\w.-]", "_", p.name)[-100:]
            snap = safe_boundary(w, rel)
            write(snap, b)
            chmod(snap, 0o444)
            row.update(snapshot=rel, sha256=digest(b))
            ext = p.suffix.lower()
            json_meta = {}
            ts, text = parse(snap, row, a.stdlib_only, json_meta)
            tables.extend(ts)
            if p == absolute(a.case):
                case = json_meta if ext == ".json" else as_dict(json.loads(text))
            if ext == ".json":
                for k, v in as_dict(json_meta.get("parameter_ranges")).items():
                    if k in bounds and bounds[k] != v:
                        amb.append("parameter conflict " + k + " " + dump([bounds[k], v]))
                        bounds[k] = None
                    else:
                        bounds[k] = v
            if not meta:
                for key, value in re.findall(
                    r"(?im)^\s*(threshold|method|unit|阈值|方法|单位)\s*[:=：]\s*([^\r\n]+)", text
                ):
                    declarations[key.lower()].add((aid, value.strip()))
            if row["status"] != "ok":
                issues.append(aid + " " + row["status"])
            for block in chunks(text, aid, ext):
                blocks.append(block)
                if block["in_references"] or meta:
                    continue
                for k, pat in RULE["elements"].items():
                    if re.search(pat, block["text"], re.I):
                        elements[k].append(block["anchor"])
                for line in block["text"].splitlines():
                    if re.search(
                        r"(?i)ambigu|unclear|unknown|saturat|conflict|歧义|不明|未定|饱和|冲突|不足",
                        line,
                    ):
                        amb.append(aid + " " + line.strip())
        except Exception as e:
            row["status"] = "parse_failed" if "snapshot" in row else "unreadable"
            issues.append(aid + " " + row["status"] + " " + type(e).__name__)
    for key, vals in declarations.items():
        if len({v for _, v in vals}) > 1:
            amb.append("conflict " + key + " " + dump(sorted(vals)))
    if not tables:
        for key in ("measurements", "experimental_data", "data"):
            arr = as_list(case.get(key))
            if arr and all(isinstance(r, dict) for r in arr):
                control = next(
                    x for x in assets if x["source"] == str(absolute(a.case).relative_to(root))
                )
                t = table(from_records(arr), key, control, 1)
                if t:
                    tables.append(t)
    groups = defaultdict(list)
    for j, t in enumerate(tables, 1):
        t["table_id"] = f"T{j:02}"
        for c, v in t["profiles"].items():
            if re.search("unit|单位", c, re.I) and (
                len(v.get("levels", [])) != 1 or v["missing"]
            ):
                amb.append(t["table_id"] + " unit_ambiguity " + dump(v.get("levels")))
        if t["n"] < 3:
            amb.append(t["table_id"] + " repeats uncertain")
        if Path(t["source"]).suffix.lower() in (".csv", ".tsv", ".txt", ".dat"):
            groups[str(Path(t["source"]).parent), tuple(t["columns"])].append(t)
    for (folder, cols), ts in groups.items():
        if len(ts) < 2:
            continue
        extrema = [(x, t["table_id"]) for t in ts for x in t["profiles"][cols[-1]]["range"]]
        cohorts.append(
            dict(
                cohort_id=f"COH{len(cohorts)+1:02}",
                folder=folder,
                columns=cols,
                table_ids=[t["table_id"] for t in ts],
                count=len(ts),
                extrema=[min(extrema), max(extrema)] if extrema else [],
                failed=[t["table_id"] for t in ts if not t["n"]],
            )
        )
    inv = dict(
        case_id=case.get("case_id"),
        case_digest=digest(case),
        context_sha256=digest(blocks),
        assets=assets,
        tables=tables,
        elements=elements,
        parameter_ranges=bounds,
        ambiguities_retained=sorted(set(amb)),
        trace_cohorts=cohorts,
        blocking_issues=issues,
        exclude=a.exclude or [],
    )
    write(w / "snapshot_manifest.json", assets)
    write(w / "exp_inventory.json", inv)
    write_lines(w / "context_chunks.jsonl", blocks)
    summary = dict(
        case_id=inv["case_id"],
        assets=len(assets),
        tables=len(tables),
        trace_cohorts=[{k: v for k, v in c.items() if k != "table_ids"} for c in cohorts],
        issues=issues[:8],
    )
    write(
        w / "inventory_digest.md",
        (
            dump(summary)
            + "\n"
            + "\n".join(
                t["table_id"] + " " + t["source"] + " " + t["sheet"] + " " + dump(t["columns"])
                for t in tables[:15]
            )
        )[:1600],
    )
    write(w / "checkpoints/S00_inventory.json", dict(summary, sha256=digest(inv)))
    write(
        a.output / "result.json",
        dict(
            summary,
            status="partial",
            uncertainty=issues + ["inventory only"],
            ambiguities_retained=inv["ambiguities_retained"],
        ),
    )
    trace(w, "exp_inventory", sha256=digest(inv))
    return summary


if __name__ == "__main__":
    p = parser("input", "case", "output", "task?", "stdlib-only")
    p.add_argument("--exclude", nargs="*")
    cli(p, main)
