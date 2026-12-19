from common import *


def main(a):
    w = a.work
    inv = load(w / "exp_inventory.json")
    ts = inv["tables"]
    if a.logs:
        rows = [x for x in inv["assets"] if x["role"] == "device_or_script_log"]
    elif a.faults:
        rows = inv["blocking_issues"]
    elif a.elements or a.controls:
        rows = [{k: v} for k, v in inv["elements"].items() if not a.controls or k == "controls"]
    elif a.ambiguities:
        rows = inv["ambiguities_retained"]
    elif a.table:
        t = next(t for t in ts if a.table == t["table_id"])
        rows = t["rows"][slice(*(int(x) if x else None for x in (a.rows or ":").split(":")))]
        if a.cols:
            rows = [{k: r[k] for k in a.cols.split(",")} for r in rows]
    elif a.search:
        rows = lines(chunks_path(w))
    elif a.anomalies:
        rows = load(w / "trend_and_anomaly_frozen.json")["anomalies"]
    else:
        ids = next(
            (x["table_ids"] for x in inv["trace_cohorts"] if x["cohort_id"] == a.cohort), []
        )
        rows = [
            {k: v for k, v in t.items() if k != "rows"}
            for t in ts
            if (not a.sheet or a.sheet in (t["sheet"], t["sheet_name"]))
            and (not a.cohort or t["table_id"] in ids)
        ]
    if a.search:
        rows = [
            x
            for x in rows
            if re.search(a.search if a.regex else re.escape(a.search), dump(x), re.I)
        ]
    off = max(0, a.offset)
    print(
        "\n".join(map(dump, rows[off : off + max(0, min(50, a.limit))]))[
            : max(0, min(HARD_MAX_CHARS, max(128, a.max_chars)) - 1)
        ]
    )
    trace(w, "inspect")


def options():
    p = parser()
    for k in "list logs faults controls ambiguities elements regex anomalies".split():
        p.add_argument("--" + k, action="store_true")
    for k in "table rows sheet cols cohort search".split():
        p.add_argument("--" + k)
    for k, v in dict(offset=0, limit=20, max_chars=HARD_MAX_CHARS).items():
        p.add_argument("--" + k.replace("_", "-"), type=int, default=v)
    return p


if __name__ == "__main__":
    cli(options(), main)
