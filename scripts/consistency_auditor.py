from contract_compiler import *
from contract_compiler import _compact_result_to_budget, _json_utf8_bytes


def _refresh_diagnostics_and_state(w, o, inv, status, errors, gates, brief_text=None):
    diag_path = w / "partial_diagnostics.json"
    diag = load(diag_path) if diag_path.exists() else {}
    gates_passed = sum(1 for v in gates.values() if v)
    diag.update(
        case_id=inv.get("case_id") or diag.get("case_id"),
        status=status if not errors else "partial",
        pipeline_status="partial" if errors else "complete",
        blocking_issues=list(errors),
        uncomputed_required_fields=[] if not errors else diag.get("uncomputed_required_fields", []),
        bootstrap_only=False,
        bootstrap_placeholder_only=False,
        gates_passed=gates_passed,
        gates_total=len(gates),
        audit_passed=not errors,
        stage="audit",
        timestamp=now(),
    )
    write(diag_path, diag)

    if brief_text is not None and not errors:
        write(o / BRIEF, brief_text)

    mgr = StateManager(w)
    inp_str = ""
    try:
        inp_str = load(w / "roots.json").get("I", "")
    except Exception:
        pass
    if (w / "state.json").is_file():
        state = mgr.init_or_load(
            skill_dir=ROOT,
            input_dir=Path(inp_str) if inp_str else None,
            output_dir=o,
            case_id=diag.get("case_id"),
        )
    else:
        state = {
            "schema_version": "card_a.v1",
            "case_id": diag.get("case_id"),
            "paths": {
                "skill": str(ROOT.resolve()),
                "input": str(Path(inp_str).resolve()) if inp_str else "",
                "work": str(w.resolve()),
                "output": str(o.resolve()),
            },
            "step_artifacts": {},
            "history": [],
        }
    if not errors:
        state["status"] = "partial" if status == "partial" else "complete"
        state["current_step"] = "audit"
        state["completed_steps"] = list(HC_STEPS)
        state["failed_step"] = None
        state["blocking_issues"] = []
        state["advisory_issues"] = []
        state["resume_from_hint"] = "audit"
        state["next_cmd"] = ""
    else:
        state["status"] = "partial"
        state["current_step"] = "audit"
        state["failed_step"] = "audit"
        state["blocking_issues"] = list(errors)
        state["resume_from_hint"] = "audit"
    state["updated_at"] = now()
    mgr.save(state)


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
    log = read_trace(w)
    history = {x["tool"]: x for x in log}
    lock = history["compile"]
    attempt = old.get("failures", 0) if old.get("candidate") == digest(candidate) else 0
    errors = []
    gates = {}
    dig_cache = {}

    def dg(name, obj):
        if name not in dig_cache:
            dig_cache[name] = digest(obj)
        return dig_cache[name]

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
            dg("candidate", candidate) == lock["candidate"]
            and dg("args", args) == lock["inputs"],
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
            dg("inv", inv) == history["exp_inventory"]["sha256"]
            and inv["assets"] == load(w / "snapshot_manifest.json"),
            "inventory",
        )
        require(
            inv["context_sha256"] == digest(lines(chunks_path(w))), "evidence index"
        )
        require(
            rollback(w, inv, inv_digest=dg("inv", inv)) == load(w / "rollback_verification.json"),
            "rollback",
        )
        require(not inv["blocking_issues"], inv["blocking_issues"])

    def g2():
        require(
            dg("p", p) == history["trend_anomaly"]["plan"]
            and dg("f", f) == history["trend_anomaly"]["result"],
            "analysis lock",
        )
        require(not f["blocking_issues"], "causal binding")
        s03 = optional("checkpoints/S03_verify.json")
        s04 = optional("checkpoints/S04_reconcile.json")
        if (
            s03
            and s04
            and s03.get("inv") == dg("inv", inv)
            and s03.get("f") == dg("f", f)
            and s03.get("lock") == digest(load(w / "cause_lock.json"))
            and s03.get("result") == dg("h", h) == history["verify_causes"]["result"]
            and s04.get("inv") == dg("inv", inv)
            and s04.get("f") == dg("f", f)
            and s04.get("h") == dg("h", h)
            and s04.get("payload") == dg("payload", m.get("payload"))
            and s04.get("result") == dg("m", m) == history["reconcile"]["result"]
        ):
            return
        require(
            verify(w, inv, f, *load(w / "cause_lock.json")) == h
            and dg("h", h) == history["verify_causes"]["result"],
            "causal binding",
        )
        require(
            dg("m", m) == history["reconcile"]["result"]
            and reconcile(w, inv, f, h, m["payload"]) == m,
            "metrics",
        )
        dig_cache.clear()

    def g3():
        require(
            candidate["case_id"] == result.get("case_id", inv["case_id"]) == inv["case_id"],
            "case_id",
        )
        schema_errs = validate_against_contract(result, schema)
        require(not schema_errs, schema_errs)

    expected = {}

    def _s05_fast_expected():
        s05_path = w / "checkpoints/S05_compile.json"
        if not s05_path.is_file():
            return None
        try:
            s05 = load(s05_path)
            if not isinstance(s05, dict):
                return None
            expected_digests = {
                "inv": dg("inv", inv),
                "f": dg("f", f),
                "h": dg("h", h),
                "m": dg("m", m),
                "args": dg("args", args),
                "candidate": dg("candidate", candidate),
                "result": dg("result", result),
            }
            for key, value in expected_digests.items():
                if s05.get(key) != value:
                    return None
            shas = as_dict(s05.get("art_shas"))
            csv_files = sorted(path.name for path in o.glob("*.csv"))
            if not ({REPORT, BRIEF} <= set(shas)):
                return None
            if set(shas) != {REPORT, BRIEF} | set(csv_files):
                return None
            for name, expected_sha in shas.items():
                try:
                    if sha(o / name) != expected_sha:
                        return None
                except (OSError, ValueError):
                    return None
            fast = {}
            for name in [REPORT, BRIEF] + csv_files:
                try:
                    fast[name] = readable(o / name).read_bytes().decode("utf-8")
                except (OSError, UnicodeDecodeError):
                    return None
            return fast
        except (ValueError, OSError, KeyError, TypeError):
            return None

    def g4():
        parity(
            w,
            o,
            inv,
            p,
            f,
            h,
            digs={
                "inv": dg("inv", inv),
                "p": dg("p", p),
                "f": dg("f", f),
                "h": dg("h", h),
            },
        )
        fast = _s05_fast_expected()
        if fast is not None:
            expected.update(fast)
            require(
                readable(w / "verified_exp_snippet.md").read_text() == snippet(f), "snippet drift"
            )
            return
        actual, art, _ = compile_case(w, inv, f, h, m, *args)
        expected.update(art)
        require(result == actual, "backfill")
        require(
            readable(w / "verified_exp_snippet.md").read_text() == snippet(f), "snippet drift"
        )

    def g5():
        for k in ("anomaly_and_trend_audit.csv", "causal_and_verification_matrix.csv"):
            require(readable(o / k).read_bytes() == expected[k].encode(), "CSV drift")
        if (
            readable(o / "repro_exp_analysis.py").read_text()
            == replay_code(w, inv, p, f, f_digest=dg("f", f))
            and history["verify_causes"]["fp"] == dg("f", f)
            and dg("p", p) == history["trend_anomaly"]["plan"]
            and dg("inv", inv) == history["exp_inventory"]["sha256"]
        ):
            return
        replay(w, o, inv, p, f)

    def g6():
        report = readable(o / REPORT).read_text()
        require(report == expected[REPORT], "report drift")
        report_lines = report.splitlines()
        for c in m["payload"]["claims"]:
            anchors = ev_anchors(c["evidence"][0])
            require(
                any(
                    "[" + c["id"] + "]" in ln and any(a in ln for a in anchors)
                    for ln in report_lines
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
    out_doc = downgrade(result, schema, errors) if errors else result
    if _json_utf8_bytes(out_doc) > RESULT_HARD_BYTES:
        out_doc, _, _ = _compact_result_to_budget(out_doc, schema)
    write(path, out_doc)
    record = dict(
        candidate=dg("candidate", candidate),
        failures=failures,
        downgrade_sha256=sha(path) if errors else None,
        gates=gates,
        gates_passed=sum(1 for v in gates.values() if v),
        gates_total=len(gates),
        blocking_issues=errors,
        status="partial" if errors else "complete",
    )
    write(w / "gate_report.json", record)
    write(state, record)
    effective_status = "partial" if (errors or result.get("status") == "partial") else "complete"
    _refresh_diagnostics_and_state(
        w,
        o,
        inv,
        effective_status,
        errors,
        gates,
        brief_text=expected.get(BRIEF) if not errors else None,
    )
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
            try:
                obj = load(o / "result.json")
            except Exception:
                obj = {"status": "partial"}
        try:
            schema = contract(load(w / "compile_inputs.json")[0])[0]
        except Exception:
            schema = load(ROOT / "schemas/result_fallback.schema.json")
        path = o / "result.json"
        errors = ["audit input " + type(exc).__name__]
        deg_doc = downgrade(obj, schema, errors)
        if _json_utf8_bytes(deg_doc) > RESULT_HARD_BYTES:
            deg_doc, _, _ = _compact_result_to_budget(deg_doc, schema)
        write(path, deg_doc)
        write(
            w / "gate_report.json",
            dict(status="partial", blocking_issues=errors, downgrade_sha256=sha(path), gates={"1": False}, gates_passed=0, gates_total=1),
        )
        try:
            inv = load(w / "exp_inventory.json")
        except Exception:
            inv = {}
        _refresh_diagnostics_and_state(w, o, inv, "partial", errors, {"1": False})
        raise


if __name__ == "__main__":
    cli(parser("output", "case?"), main)
