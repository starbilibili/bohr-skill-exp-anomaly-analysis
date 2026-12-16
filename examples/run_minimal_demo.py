"""Synthetic replay; the input tree is never modified."""

import sys
from pathlib import Path

S = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(S / "scripts"))
from common import *


def run(root, stdlib=False, source=None, stop=8):
    i = source or S / "examples/minimal_case"
    w = root / "work"
    o = root / "output"
    case = i / "case.json"
    cfg = load(S / "examples/minimal_case_replay.json")
    for k, v in cfg.items():
        write(w / (k + (".md" if k == "draft" else ".json")), v)
    mode = ["--stdlib-only"] if stdlib else []
    commands = [
        ["exp_result_inventory", "--input", i, "--output", o, "--case", case, *mode],
        ["trend_and_anomaly_engine", "--plan", w / "analysis_plan.json", *mode],
        [
            "root_cause_and_followup_verifier",
            "--output",
            o,
            "--plan",
            w / "causal_and_followup_plan.json",
            "--review-overlay",
            w / "review_overlay.json",
            *mode,
        ],
        ["root_cause_and_followup_verifier", "--rollback-verify"],
        ["exp_reconciler", "--payload", w / "reconcile_payload.json"],
        [
            "contract_compiler",
            "--case",
            case,
            "--output",
            o,
            "--draft-report",
            w / "draft.md",
            "--append-missing-claims",
        ],
        ["inspect_exp_materials", "--limit", "1"],
        ["consistency_auditor", "--output", o],
    ]
    for name, *args in commands[:stop]:
        r = subprocess.run(
            [sys.executable, "-B", S / "scripts" / (name + ".py"), "--work", w, *args],
            capture_output=True,
            text=True,
        )
        require(not r.returncode, name + " " + r.stderr[:700])
    if stop < 8:
        return
    gate = load(w / "gate_report.json")
    require(sum(gate["gates"].values()) == 8 and gate["status"] == "complete", "gate")
    f = load(w / "trend_and_anomaly_frozen.json")
    return dict(
        fingerprint=digest(f),
        summary=f["summary"],
        gates=len(gate["gates"]),
        svg_max_error=load(w / "viz_audit.json")["max_error"],
        replay_mismatches=0,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--stdlib-only", action="store_true")
    a = p.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        print(dump(run(Path(tmp).resolve(), a.stdlib_only)))
