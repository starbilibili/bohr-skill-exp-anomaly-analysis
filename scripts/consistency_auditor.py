from contract_compiler import *


def inspect_candidate(a):
    w = a.work
    o = a.output
    state = w / "gate_state.json"
    old = load(state) if state.exists() else {}
    candidate = load(w / "candidate.json")

    def optional(file):
        try:
            return load(w / file)
        except (ValueError, OSError):
            return {}

    inv = optional("exp_inventory.json")
    p = optional("analysis_plan_lock.json")
    f = optional(FROZEN)
    h = optional(CAUSE)
    m = optional("reconciled_exp_metrics.json")
    args = load(w / "compile_inputs.json")
    schema = contract(args[0])[0]
    result = candidate["result"]
    path = o / "result.json"
    log = lines(w / "tool_trace.jsonl")
    history = {x["tool"]: x for x in log}
    lock = history["compile"]
    attempt = old.get("failures", 0) if old.get("candidate") == digest(candidate) else 0
    errors = []
    gates = {}

    def test(i, fn):
        try:
            fn()
            gates[i] = True
        except Exception as e:
            errors.append("Gate " + str(i) + " " + (str(e) or type(e).__name__)[:250])
            gates[i] = False

    def g1():
        require(attempt <= 2, "circuit_breaker_max_retries")
        require(
            digest(candidate) == lock["candidate"] and digest(args) == lock["inputs"],
            "compile signature",
        )
        require(
            sha(path)
            in [
                lock["initial"],
                old.get("downgrade_sha256"),
                digest((dump(result) + "\n").encode()),
            ],
            "result signature",
        )
        require(
            digest(inv) == history["exp_inventory"]["sha256"]
            and inv["assets"] == load(w / "snapshot_manifest.json"),
            "inventory",
        )
        require(
            inv["context_sha256"] == digest(lines(w / "context_chunks.jsonl")), "evidence index"
        )
        require(rollback(w, inv) == load(w / "rollback_verification.json"), "rollback")
        require(not inv["blocking_issues"], inv["blocking_issues"])

    def g2():
        require(
            digest(p) == history["trend_anomaly"]["plan"]
            and digest(f) == history["trend_anomaly"]["result"],
            "analysis lock",
        )
        require(
            not f["blocking_issues"]
            and verify(w, inv, f, *load(w / "cause_lock.json")) == h
            and digest(h) == history["verify_causes"]["result"],
            "causal binding",
        )
        require(
            digest(m) == history["reconcile"]["result"]
            and reconcile(w, inv, f, h, m["payload"]) == m,
            "metrics",
        )

    def g3():
        require(
            candidate["case_id"] == result.get("case_id", inv["case_id"]) == inv["case_id"],
            "case_id",
        )
        errors = validate_against_contract(result, schema)
        require(not errors, errors)

    expected = {}

    def g4():
        parity(w, o)
        actual, art, _ = compile_case(w, inv, f, h, m, *args)
        expected.update(art)
        require(result == actual, "backfill")
        require(
            readable(w / "verified_exp_snippet.md").read_text() == snippet(f), "snippet drift"
        )

    def g5():
        for k in ("anomaly_and_trend_audit.csv", "causal_and_verification_matrix.csv"):
            require(readable(o / k).read_bytes() == expected[k].encode(), "CSV drift")
        replay(w, o, inv, p, f)

    def g6():
        report = readable(o / REPORT).read_text()
        require(report == expected[REPORT], "report drift")
        for c in m["payload"]["claims"]:
            require(
                any(
                    "[" + c["id"] + "]" in l and c["evidence"][0]["anchor"] in l
                    for l in report.splitlines()
                ),
                "citation chain",
            )

    def g7():
        exported = load(o / TRACE)
        require(
            exported == log[: len(exported)]
            and exported[-1] == lock
            and set(
                "exp_inventory trend_anomaly verify_causes exp_rollback_verify reconcile compile".split()
            )
            <= {x["tool"] for x in exported},
            "trace prefix",
        )
        for row in exported:
            cmd = row["replay_cmd"]
            require(
                '"$S"' in cmd
                and '"$W"' in cmd
                and not any(r in cmd for r in load(w / "roots.json").values()),
                "trace path",
            )

    def g8():
        s = readable(o / BRIEF).read_text()
        require(
            brief_fits(s) and m["payload"].get("uncertainty"),
            "brief/uncertainty",
        )
        require(s == expected[BRIEF], "brief drift")

    for i, fn in enumerate([g1, g2, g3, g4, g5, g6, g7, g8], 1):
        test(i, fn)
    failures = attempt + 1 if errors else 0
    if failures >= 3:
        errors.append("circuit_breaker_max_retries")
    write(path, downgrade(result, schema, errors) if errors else result)
    record = dict(
        candidate=digest(candidate),
        failures=failures,
        downgrade_sha256=sha(path) if errors else None,
        gates=gates,
        blocking_issues=errors,
        status="partial" if errors else "complete",
    )
    write(w / "gate_report.json", record)
    write(state, record)
    if errors:
        raise AuditFailure(errors)
    return record


class AuditFailure(ValueError):
    pass


def main(a):
    try:
        return inspect_candidate(a)
    except AuditFailure:
        raise
    except Exception as exc:
        w = a.work
        o = a.output
        # A broken audit input must not leave the previous complete signature live.
        try:
            candidate = load(w / "candidate.json")
            obj = candidate["result"]
        except Exception:
            obj = load(o / "result.json")
        try:
            schema = contract(load(w / "compile_inputs.json")[0])[0]
        except Exception:
            schema = {}
        path = o / "result.json"
        errors = ["audit input " + type(exc).__name__]
        write(path, downgrade(obj, schema, errors))
        write(
            w / "gate_report.json",
            dict(status="partial", blocking_issues=errors, downgrade_sha256=sha(path)),
        )
        raise


if __name__ == "__main__":
    cli(parser("output", "case?"), main)
