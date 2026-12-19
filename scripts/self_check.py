"""Offline release checks. Binary probes live in a disposable directory."""

from contract_compiler import *
import py_compile
from unittest.mock import patch


def workbook(path, n=12):
    with atomic(path) as tmp, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/workbook.xml", '<workbook><workbookPr date1904="1"/></workbook>')
        z.writestr(
            "xl/styles.xml",
            '<styleSheet><numFmts><numFmt numFmtId="165" formatCode="[Red]-#,##0.00"/></numFmts><cellXfs><xf numFmtId="165"/><xf numFmtId="14"/></cellXfs></styleSheet>',
        )
        for j in range(1, n + 1):
            header = "".join(
                '<c t="inlineStr"><is><t>' + v + "</t></is></c>"
                for v in ["x", "y", "date", "year", "text", "error", "blank"]
            )
            rows = "".join(
                f'<row><c><v>{i}</v></c><c s="0"><v>{j+i}</v></c><c s="1"><v>1</v></c><c s="1"><v>2024</v></c><c s="1" t="str"><v>123</v></c><c s="1" t="e"><v>#N/A</v></c><c t="s"><v/></c></row>'
                for i in range(8)
            )
            z.writestr(
                f"xl/worksheets/sheet{j}.xml",
                "<worksheet><sheetData><row>"
                + header
                + "</row>"
                + rows
                + "</sheetData></worksheet>",
            )


def pdf(path, locked=False, cmap=False):
    text = b"BT /F1 12 Tf 40 720 Td (Abstract) Tj 0 -18 Td (2. Materials and Methods) Tj 0 -18 Td (optical read-) Tj 0 -18 Td (out requires matched controls) Tj ET"
    stream = base64.a85encode(text) + b"~>"
    enc = b""
    trailer = b""
    if locked:
        fid = b"0123456789abcdef"
        owner = rc4(md5(PAD)[:5], PAD)
        key = md5(PAD + owner + (-4).to_bytes(4, "little", signed=True) + fid)[:5]
        stream = decrypt_stream(key, 4, 0, stream, len(stream))
        enc = (
            b"6 0 obj << /Filter /Standard /V 1 /R 2 /P -4 /O <"
            + owner.hex().encode()
            + b"> /U <"
            + rc4(key, PAD).hex().encode()
            + b"> >> endobj\n"
        )
        trailer = (
            b"/Encrypt 6 0 R /ID [<" + fid.hex().encode() + b"><" + fid.hex().encode() + b">]"
        )
    page = b"<< /Type /Page /Parent 2 0 R /Resources << /Font << /F1 7 0 R >> >> /Contents 4 0 R >> endobj\n"
    write(
        path,
        b"%PDF-1.4\n1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n2 0 obj << /Type /Pages /Kids [3 0 R 8 0 R] /Count 2 >> endobj\n3 0 obj "
        + page
        + b"4 0 obj << /Length 5 0 R /Filter /ASCII85Decode >>\nstream\n"
        + stream
        + b"\nendstream\nendobj\n5 0 obj "
        + str(len(stream)).encode()
        + b" endobj\n"
        + enc
        + b"7 0 obj << /Type /Font /Subtype /"
        + (b"Type0" if cmap else b"Type1")
        + b" /BaseFont /Helvetica >> endobj\n8 0 obj "
        + page
        + b"trailer << /Root 1 0 R "
        + trailer
        + b" >>\n%%EOF\n"
        + b" " * 1500,
    )


def probes(tmp):
    x = tmp / "probe.xlsx"
    workbook(x)
    sheets = list(xlsx(x))
    require(
        len(sheets) == 12
        and sheets[0][1][1] == ["0", "1", "1904-01-02", "2024", "123", "#N/A", ""],
        "xlsx",
    )
    db = tmp / "probe.sqlite"
    con = sqlite3.connect(db)
    con.execute("create table t(id integer primary key autoincrement,v text)")
    con.close()
    require([t for t, r in sqltables(db)] == ["t"], "sqlite")
    p = tmp / "probe.pdf"
    for locked in [False, True]:
        pdf(p, locked)
        d = extract_pdf(p, True)
        require(
            d["encrypted"] == locked and len(d["pages"]) == 2 and "Methods" in dump(d["pages"]),
            "PDF indirect length",
        )
    pdf(p, True, True)
    with patch(
        "subprocess.run",
        return_value=argparse.Namespace(
            stdout=b"Matched independent reference controls (cid:12) optical channel" * 6
        ),
    ):
        d = extract_pdf(p)
        require(
            "fitz" in d["attempts"] and "partial_glyph_loss" in d["issues"] and d["pages"],
            "missing_cmap cascade",
        )
    os.chmod(p, 0)
    try:
        readable(p)
    except ValueError:
        pass
    else:
        raise ValueError("permissions")
    require(
        "Na" not in RULE["missing"]
        and sm.kruskal([[1] * 4] * 2)["p_raw"] == 1
        and sm.ttest([2] * 3, [2] * 4)["skipped"],
        "ties",
    )
    schema = {
        "type": "object",
        "properties": {"summary": {"type": "string", "minLength": None}},
        "additionalProperties": False,
    }
    require(project({"summary": {}, "x": 1}, schema) == {"summary": "{}"}, "projection")
    require(
        not overclaim_scan(
            "Does not constitute an independent determination of cause, or proven cause"
        )
        and overclaim_scan("not causal, yet proves CH03 caused failure"),
        "disclaimer",
    )
    require(verify_exp_numbers("纳入 99 行记录", {"kept": 0}), "audit")
    require(decode("温度".encode("gb18030"))[0] == "温度", "decode")
    inv = {
        "tables": [
            dict(table_id="T01", asset_id="A1", columns=["v"], first_row=2, rows=[dict(v="ND")])
        ],
        "elements": dict.fromkeys(RULE["elements"], []),
        "trace_cohorts": [],
        "ambiguities_retained": [],
    }
    p0 = dict(
        target_assets=["T01"],
        metric_cols=["v"],
        dimension_cols={},
        controls=[],
        trend_windows=[dict(window=[0, 5], control_ref="first", fitting_method="OLS")],
        element_bindings=dict.fromkeys(RULE["elements"], "missing"),
    )
    require(compute(inv, p0)[0]["blocking_issues"][0].startswith("empty_after_filter"), "empty")
    require(RULE["ordinal"][-3:] == ["Stage I", "Stage II", "Stage III"], "ordinal")
    require(sm.convert("100", "ug/mL", "mg/mL", RULE) == sm.D("0.1"), "conc unit")
    d_med = sm.spread_dec([sm.D("1000000000000000000000000"), sm.D("1000000000000000000000000"), sm.D("1000000000000000000000001"), sm.D("1000000000000000000000050")])["median_dec"]
    require(float(sm.D("1000000000000000000000050") - d_med) > 49.0, "decimal28")
    require(sm.detect_modes([0.098, 0.099, 0.101, 0.102, 0.298, 0.299, 0.301, 0.302], 4) is not None, "bimodal")
    require(sm.detect_modes([0.05, 0.052, 0.055, 0.06, 0.068, 0.085, 0.14, 0.35], 4) is None, "skewed")
    require(not re.search(r"\bdump\(|json\.dumps\(", (ROOT / "scripts/contract_compiler.py").read_text("utf-8")), "zero dump")


def github(root):
    url = readable(root / "GITHUB_URL.txt").read_text().splitlines()[0]
    require(
        re.fullmatch(r"https://github\.com/[\w.-]+/[\w.-]+(?:/tree/[\w./-]+)?/?", url)
        and not re.search("(?i)placeholder|your[-_]|example|<|>", url),
        "invalid GitHub URL",
    )


def package(root, tmp, strict=False):
    items = list(root.rglob("*"))
    files = [p for p in items if p.is_file()]
    require(len(files) == 42 + int((root / "GITHUB_URL.txt").is_file()) and len(files) <= 50, "count")
    require(
        all(
            not p.is_symlink()
            and not p.name.startswith(".")
            and p.name != "__pycache__"
            and stat.S_IMODE(p.stat().st_mode) == (0o755 if p.is_dir() else 0o644)
            for p in items
        ),
        "metadata",
    )
    total = 0
    for i, p in enumerate(files):
        text = p.read_text("utf8")
        size = p.stat().st_size
        total += size
        require(
            size <= 500000
            and "\0" not in text
            and (
                p.suffix in ".md .txt .json .yaml .yml .csv .bib .tex .py".split()
                or p.name == "LICENSE"
            ),
            "file " + p.name,
        )
        require(
            not re.search(
                r"/(?:Users|home|personal)/|[A-Z]:\\(?:Users|Windows)|sk-[\w-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY",
                text,
            ),
            "privacy " + p.name,
        )
        if p.suffix == ".py":
            py_compile.compile(str(p), cfile=str(tmp / (str(i) + ".pyc")), doraise=True)
        if p.suffix in (".json", ".yaml"):
            load(p)
    require(total <= 2000000, "size")
    skill = (root / "SKILL.md").read_text()
    doc = (root / "SUBMISSION.md").read_text()
    estimate = len(re.findall(r"[^\x00-\x7f]|[a-zA-Z0-9]{1,4}|[^\s\w]|\n", skill)) + len(
        re.findall(r"[^\x00-\x7f]", skill)
    )
    core_dir = root / "scripts/harness_core"
    core_names = ["__init__.py", "bootstrap_skeleton.py", "bounded_io.py", "common_schema.py", "error_accumulator.py", "skill_runner.py"]
    require(
        core_dir.is_dir() and all((core_dir / n).is_file() for n in core_names) and (root / "scripts/skill_runner.py").is_file(),
        "harness_core",
    )
    require(
        40 <= len(skill.splitlines()) <= 200
        and len(skill.encode("utf-8")) <= 6800
        and estimate < 3000
        and skill.startswith(
            "---\nname: experimental-result-anomaly-investigation\ndescription: "
        ),
        "skill " + str(len(skill.encode("utf-8"))) + "B/" + str(len(skill.splitlines())) + "L",
    )
    require(
        50 <= len(doc.splitlines()) <= 70
        and re.findall("(?m)^## (.+)$", doc) == ["好任务", "好作品", "好效果"]
        and "本地合成验证，不代表官方测试集得分" in doc,
        "submission",
    )
    if strict or (root / "GITHUB_URL.txt").exists():
        github(root)
    return dict(files=len(files), bytes=total, skill_bytes=len(skill.encode("utf-8")), skill_lines=len(skill.splitlines()), skill_estimate=estimate)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--strict-github", action="store_true")
    p.add_argument("--stdlib-only", action="store_true")
    a = p.parse_args()
    with tempfile.TemporaryDirectory() as name:
        tmp = Path(name).resolve()
        info = package(ROOT, tmp, a.strict_github)
        probes(tmp)
        demos = [
            json.loads(
                subprocess.check_output(
                    [sys.executable, "-B", ROOT / "examples/run_minimal_demo.py", *mode]
                )
            )
            for mode in ([["--stdlib-only"]] if a.stdlib_only else [[], ["--stdlib-only"]])
        ]
        require(demos[0] == demos[-1], "parity")
        print(dump(dict(**info, **demos[0], runs=len(demos))))


if __name__ == "__main__":
    main()
